"""``pebbo backup restore``, ``review`` and ``release``: from a backup file to a usable instance.

``restore`` opens and checks the whole backup in memory first (:func:`pebbo.archive.read`). Still in
memory it takes everything out of the database that must not come back: pairings, open codes,
waiting requests, approvals, open questions and everyone's voice, because a backup cannot know who
has withdrawn their consent since. Only then does it create the directory, which must not exist, for
this user only, and writes the instance into it. Nothing unencrypted is written anywhere else, and no
file is written that was there before. If it fails or is stopped, it removes what it wrote. If
its process is killed, what is left says itself that it is not complete.

The result is held back: :class:`pebbo.store.Store` refuses to open it, so it cannot start (see
:mod:`pebbo.restored`). ``review`` shows what the owner has to look at and a code that is made of
exactly that. ``release`` wants this code, so it cannot be given for something nobody was shown, or
that changed since. It leaves out the entries the owner names and lets the instance go in one
transaction.

None of the three contacts anything, starts anything or prints a credential, a key or a password.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pebbo import __version__, archive, restored, settings, speech_sources, vault
from pebbo.models_router import usable_address
from pebbo.setup import backup, credentials, models, speech
from pebbo.setup.home import MCP_PATH, SetupError
from pebbo.setup.install import DATABASE, replace_unusable
from pebbo.setup.report import Item, Report, command, shell_path

_NOTHING = "Nothing was restored."
_NOT_RELEASED = "Nothing was changed, and the instance is still held back."
# Settings that describe the computer or the network the backup comes from.
_OF_THE_COMPUTER = {
    "host": "decides from where Pebbo can be reached",
    "app_address": "is where phones look for Pebbo",
    "public_url": "is where another instance looks for Pebbo",
    "web_dist": "is a directory of that computer",
    "llm_base_url": "is where everything people say is sent to be understood",
}
# Settings that name a model or a voice to download, or a file or directory of the computer.
_MODELS = ("whisper_model", "whisper_cpu_model", "tts_voice")
_LOOPBACK = "It is on this computer: on another computer than before that can be another program."


# Restoring ----------------------------------------------------------------------


def restore(file: Path, into: Path, password_file: Path | None = None, *, dry_run: bool = False) -> Report:
    """Restore the backup ``file`` into the new directory ``into``, held back for its review.

    Raises:
        SetupError: The directory or the password cannot be used. Nothing was done.
    """
    target = _new_place(into)
    report = Report("backup restore", target, dry_run=dry_run)
    try:
        contents = archive.read(file.expanduser(), backup.read_password(password_file, new=False))
        prepared, ended = _prepared(contents, time.time())
        made = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(contents.created_at))
        if not dry_run:
            _write(target, prepared, contents, report)
            if not report.ok:
                return report
    except (Exception, KeyboardInterrupt) as error:
        problem = _problem(error)
        if problem is None:
            raise
        report.items.append(problem)
        return report
    message = f"Complete. Made by Pebbo {contents.pebbo} on {made}."
    report.items += [Item("backup", "ok", message), *backup.describe(contents, target), *ended]
    where = f"the new directory {target}. It is held back until you have reviewed and released it."
    report.items.append(
        Item("instance", "planned", f"Restore into {where}")
        if dry_run
        else Item("instance", "created", f"Restored into {where}")
    )
    report.notes += [
        f"This is the state of {made}. What was forbidden, removed or changed since then is not in it, "
        "and what was deleted since then is back.",
        "Never run this instance and the one the backup was made of at the same time.",
    ]
    if dry_run:
        report.next.append("Run the same command without --dry-run to apply it.")
    else:
        report.next.append(command("backup review", target))
    return report


def _new_place(into: Path) -> Path:
    """The path of a directory that does not exist yet, in one that does, outside every instance."""
    try:
        into = into.expanduser().absolute()
        target = into.parent.resolve(strict=True) / into.name
        usable = into.name not in ("", "..") and target.parent.is_dir()
    except (OSError, RuntimeError):
        usable = False
    if not usable or restored.is_work_directory(target) or (sys.platform == "win32" and ":" in target.name):
        raise SetupError("Give a new directory in a directory that exists.")
    if os.path.lexists(target):
        raise SetupError(
            "This place exists already. A backup is only restored into a new directory and never over "
            "anything. Choose another name."
        )
    marks = (Path(DATABASE), Path(vault.KEY_DIR) / vault.KEY_FILE)
    if any(os.path.lexists(above / mark) for above in target.parents for mark in marks):
        raise SetupError("This place is inside another instance. Choose one outside of it.")
    return target


def _problem(error: BaseException) -> Item | None:
    """Why nothing was restored, or ``None`` for an error that nobody expected."""
    from pebbo.approvals.storage import NumberUnavailable

    if isinstance(error, NumberUnavailable):
        message = f"No fresh rule number could be drawn. The backup itself can be read. {_NOTHING}"
        return Item("rules", "failed", message, "Run the command again.")
    if isinstance(error, archive.ArchiveError | vault.VaultError):
        return Item("backup", "failed", f"{error} {_NOTHING}")
    if isinstance(error, FileExistsError):
        message = f"Something else took this place in the meantime. It was not changed. {_NOTHING}"
        return Item("instance", "failed", message, "Run the command again with another directory.")
    if isinstance(error, OSError | sqlite3.Error):
        message = f"A file could not be read or written ({type(error).__name__}). {_NOTHING}"
        return Item("instance", "failed", message)
    if isinstance(error, KeyboardInterrupt | EOFError):
        return Item("stopped", "failed", f"The command was stopped. {_NOTHING}")
    return None


# Preparing the database, in memory --------------------------------------------------


def _bring_up_to_date(db: sqlite3.Connection) -> None:
    """Give a database every table and column this Pebbo uses, as starting the core does."""
    from pebbo import (
        briefing,
        lists,
        mcp_names,
        models_router,
        row_ids,
        sent_messages,
        store,
        voice_consent,
    )
    from pebbo.approvals import storage as approvals
    from pebbo.calendars import storage as calendars
    from pebbo.delivery import book as delivery
    from pebbo.instances import peers
    from pebbo.providers import storage as providers
    from pebbo.remote import storage as remote
    from pebbo.routines import storage as routines

    for schema in (
        store.SCHEMA,
        voice_consent.SCHEMA,
        store.INTEGRATIONS_SCHEMA,
        store.PHONE_SCHEMA,
        row_ids.SCHEMA,
        routines.SCHEMA,
        calendars.SCHEMA,
        approvals.SCHEMA,
        delivery.SCHEMA,
        peers.SCHEMA,
        models_router.SCHEMA,
        providers.SCHEMA,
        remote.SCHEMA,
        briefing.SCHEMA,
        lists.SCHEMA,
        sent_messages.SCHEMA,
        restored.SCHEMA,
    ):
        db.executescript(schema)
    store.keep_only_hashes(db)
    routines.add_missing_columns(db)
    mcp_names.add_missing_columns(db)
    voice_consent.add_missing_columns(db)
    models_router.add_missing_columns(db)
    calendars.add_missing_columns(db)
    approvals.add_missing_columns(db)


def _tables(db: sqlite3.Connection) -> dict[str, set[str]]:
    names = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    return {
        name: {row[0] for row in db.execute("SELECT name FROM pragma_table_info(?)", (name,))}
        for name in names
        if not name.startswith("sqlite_")
    }


def _triggers(db: sqlite3.Connection) -> dict[str, str]:
    return dict(db.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'").fetchall())


def _check_schema(db: sqlite3.Connection) -> None:
    """Refuse what this Pebbo does not know: it could neither be reviewed nor taken out."""
    with closing(sqlite3.connect(":memory:")) as empty:
        empty.row_factory = sqlite3.Row
        _bring_up_to_date(empty)
        known = _tables(empty)
        own = _triggers(empty)
    known |= {name: {"since"} for name in vault.CLEANUP_TABLES}
    if any(not columns <= known.get(name, set()) for name, columns in _tables(db).items()):
        raise archive.Unsupported
    # A backup of this version leaves its own triggers out. One of an earlier version that went on with
    # this database holds them (docs/voices.md). They go before anything is written.
    for name, sql in _triggers(db).items():
        if own.get(name) == sql:
            db.execute(f"DROP TRIGGER {name}")
    if db.execute("SELECT 1 FROM sqlite_master WHERE type NOT IN ('table', 'index')").fetchone():
        # Any other one could change what is written after it was reviewed.
        raise archive.ArchiveError("The database in this backup holds parts that are not Pebbo's.")
    _bring_up_to_date(db)
    present = _tables(db)
    if any(
        not columns <= present[name] for name, columns in known.items() if name not in vault.CLEANUP_TABLES
    ):
        raise archive.ArchiveError("The database in this backup is not one this Pebbo can use.")


def _release_of(version: str) -> tuple[int, ...]:
    found = re.match(r"\d+(\.\d+)*", version)
    if found is None:
        raise archive.Damaged
    return tuple(int(number) for number in found[0].split("."))


def _prepared(contents: archive.Contents, now: float) -> tuple[bytes, list[Item]]:
    """The database as it may come back, and what was taken out of it. Works in memory only."""
    if _release_of(contents.pebbo) > _release_of(__version__):
        raise archive.Unsupported
    from pebbo.approvals.storage import NumberUnavailable

    try:
        with closing(archive.open_database(contents.database)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA temp_store = MEMORY")  # Rewriting it below must not use a file.
            db.execute("PRAGMA foreign_keys = ON")
            _check_schema(db)
            with db:
                ended = _take_out(db, contents.created_at, now)
            # What was removed is still in unused parts until the database is built again.
            db.execute("VACUUM")
            for mark in vault.CLEANUP_TABLES:
                db.execute(f"DROP TABLE IF EXISTS {mark}")
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise archive.Damaged
            return db.serialize(), ended
    except NumberUnavailable:
        raise  # A ValueError as well, but it says nothing about the backup.
    except (sqlite3.Error, ValueError, KeyError, TypeError):
        raise archive.Damaged from None


def _take_out(db: sqlite3.Connection, backup_at: float, now: float) -> list[Item]:
    """Remove what must not have an effect any more. What people told Pebbo stays."""
    from pebbo import row_ids
    from pebbo.approvals.storage import void_in
    from pebbo.delivery.book import adopt_earlier_in
    from pebbo.providers.storage import end_all_in
    from pebbo.routines.storage import forget_starts_in, stop_all_in
    from pebbo.store import forget_voices_in

    def ended(statement: str) -> int:
        return db.execute(statement).rowcount

    row_ids.skip_ahead(db)
    adopt_earlier_in(db)  # Looks at the paired phones one last time.
    phones, bodies = ended("DELETE FROM phones"), ended("DELETE FROM devices WHERE status = 'paired'")
    instances = ended("DELETE FROM peers")
    codes = sum(
        ended(statement)
        for statement in (
            "DELETE FROM phone_pairings",
            "DELETE FROM devices",
            "DELETE FROM body_pairings",
            "DELETE FROM peer_invites",
        )
    )
    handoffs = _close_handoffs(db, now)
    voices, questions = forget_voices_in(db)
    homes = _forget_moved_homes(db)
    switched, consents = end_all_in(db)
    relays = ended("DELETE FROM relay")  # Two instances with one place at a relay would push each other out.
    requests = void_in(db, now)
    routines = stop_all_in(db, now)
    if restored.found_in(db) is not None:
        # A copy of a copy. The mark below keeps only the time of this backup, and the first copy
        # could not tell what the instance before it had started (decision 141). What it did
        # start stays taken.
        forget_starts_in(db, now)
    restored.mark_in(db, backup_at, now)
    return [
        Item(
            "pairings",
            "ok",
            f"Ended: {phones} phone(s), {bodies} body or bodies, {instances} other instance(s) and "
            f"{codes} pairing(s) that had only begun. Their tokens are not restored, pair them again.",
        ),
        Item(
            "decisions",
            "ok",
            f"Closed {requests} request(s) or call(s). An interrupted action may already have taken effect. "
            "Check before trying again.",
        ),
        # Never "without an effect": the owner can have approved one after the backup was made.
        Item(
            "handoffs", "ok", _HANDOFFS.format(handoffs) if handoffs else "No handoff was waiting for a yes."
        ),
        Item(
            "voices",
            "ok",
            f"Removed: {voices} voice fingerprint(s) and {questions} question(s) about a voice. Voice "
            "recognition is off for everyone. A backup does not know who has withdrawn their consent "
            "since, so each person decides again.",
        ),
        Item(
            "routines",
            "ok",
            f"Paused: {routines} routine(s) that were active or waited for the owner. What was approved "
            "with a routine is gone. Resume each in the control centre, which approves it as it is then.",
        ),
        *([Item("homes", "ok", _MOVED.format(homes))] if homes else []),
        *([Item("providers", "ok", _PROVIDERS.format(switched, consents))] if switched or consents else []),
        *([Item("relay", "ok", _RELAY)] if relays else []),
    ]


def _close_handoffs(db: sqlite3.Connection, now: float) -> int:
    """Close every handoff that waited for a yes, without its text and recipient, and count them.

    A backup can be older than a rejection, a receipt or the end of a pairing. Said here in full and
    checked, rather than left to a foreign key or to the rules a running core has on its connection.
    Handoffs that were closed before stay as they are, with their delivery identifiers.
    """
    db.execute("DELETE FROM handoff_people")
    closed = db.execute(
        "UPDATE handoffs SET status = 'failed', decided_at = ?, content = '', person_name = '' "
        "WHERE status = 'pending' RETURNING id",
        (now,),
    ).fetchall()
    left = db.execute(
        "SELECT 1 FROM handoffs WHERE status = 'pending' UNION ALL SELECT 1 FROM handoff_people "
        "UNION ALL SELECT 1 FROM peers UNION ALL SELECT 1 FROM peer_invites"
    ).fetchone()
    kept = (
        "SELECT 1 FROM handoffs WHERE id = ? AND (status <> 'failed' OR content <> '' OR person_name <> '')"
    )
    if left or any(db.execute(kept, (row[0],)).fetchone() for row in closed):
        raise archive.ArchiveError("The handoffs and pairings in this backup could not be closed completely.")
    return len(closed)


_HANDOFFS = (
    "Closed as not confirmed: {} handoff(s) that waited for a yes. They may have been delivered after this "
    "backup was made, so check at the other end before preparing one again."
)
_MOVED = (
    "Removed: the word that {} server(s) are the home's Home Assistant. It was said for another address or "
    "for a server that is gone, and must not count again if that address comes back."
)
_RELAY = (
    "Removed: the relay for phones away from home, with its key. Enter its address again in the control "
    "centre and have the operator admit this instance."
)
_PROVIDERS = (
    "Switched off: {} provider(s) outside the home. Removed: {} consent(s) with their keys. A backup does "
    "not know who has withdrawn since, so nothing is asked outside until each person agrees again."
)


def _forget_moved_homes(db: sqlite3.Connection) -> int:
    """Remove the owner's word for a home from every server that is not at the address it was said for.

    Such a word has no effect as it is. It would count again without anyone saying so once the entry
    gets its earlier address back. A word for the address that reaches every entity never counted:
    Pebbo does not ask such an entry, also after the word was taken back. What is left of it in
    that case (:func:`pebbo.tools.mcp.refusal_of`) stays, and a word of this kind is replaced by
    it, so the entry is not asked for every entity either when that address comes back. Returns
    the number of words that were removed.
    """
    from pebbo.store import mcp_server
    from pebbo.tools.mcp import WITHDRAWN, home_anchor, refusal_of

    servers = {row["id"]: mcp_server(row, "", False) for row in db.execute("SELECT * FROM mcp_servers")}
    removed = 0
    for row in db.execute("SELECT * FROM approval_homes").fetchall():
        server, word = servers.get(row["server_id"]), str(row["anchor"])
        if server is not None and word == home_anchor(server):
            continue
        left = refusal_of(word, server) if server is not None else ""
        if left == word:
            continue
        removed += not word.startswith(WITHDRAWN)
        if left:
            db.execute("UPDATE approval_homes SET anchor = ? WHERE server_id = ?", (left, row["server_id"]))
        else:
            db.execute("DELETE FROM approval_homes WHERE server_id = ?", (row["server_id"],))
    return removed


# Writing it ---------------------------------------------------------------------


def _write(target: Path, database: bytes, contents: archive.Contents, report: Report) -> None:
    """Build the private directory under a random name. Never clean up under the requested name."""
    work = restored.work_directory(target)
    vault.new_private_directory(work)
    made = {work: work.lstat()}
    path, keys, stored = work / DATABASE, work / vault.KEY_DIR, work / settings.FILE_NAME
    try:
        if not vault.is_private_directory(work):
            raise archive.ArchiveError(
                "This place does not keep files private, as is usual for USB drives. Choose a directory "
                "on a drive of this computer that knows access rights."
            )
        vault.sync_directory(target.parent)
        # The database goes first. It says that the instance is not complete, so whatever is cut off
        # from here on cannot start.
        _new_file(path, database, made)
        vault.sync_directory(work)
        if contents.keyring is not None:
            vault.new_private_directory(keys)
            made[keys] = keys.lstat()
            if not vault.install_keyring(keys, contents.keyring):
                raise FileExistsError
            key = keys / vault.KEY_FILE
            made[key] = key.lstat()
        if contents.settings is not None:
            _new_file(stored, contents.settings, made)
        vault.sync_directory(work)
        _check_names(work, made)
        _check_written(work, database, contents)
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)) as db, db:
            restored.set_state(db, "review")
        _check_names(work, made)
        try:
            backup.rename_new(work, target)
            vault.sync_directory(target.parent)
        except (OSError, KeyboardInterrupt, archive.ArchiveError):
            # The name could already be visible. Never undo publication or touch a reused name.
            try:
                still_ours = os.path.samestat(made[work], work.lstat())
            except OSError:
                still_ours = False
            if still_ours:
                raise
            message = (
                f"The drive did not confirm the name of the new directory. Check {target} and {work}. "
                "Keep both private. The restored instance is still held back."
            )
            report.items.append(Item("directory", "failed", message, command("backup review", target)))
    except BaseException:
        if not _removed(work, made):
            message = (
                f"Check what is left in {work}. It can hold credentials and memories. "
                "Remove only files of this failed restore and try a new directory."
            )
            report.items.append(Item("unfinished", "failed", message))
        raise


def _new_file(path: Path, content: bytes, made: dict[Path, os.stat_result]) -> None:
    """Write a file for this user only that does not exist yet, also not as a link."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags, 0o600), "wb") as file:
        made[path] = os.fstat(file.fileno())
        file.write(content)
        file.flush()
        os.fsync(file.fileno())


def _check_written(target: Path, database: bytes, contents: archive.Contents) -> None:
    """Compare what is on the disk with what was checked, and who can read it."""
    path, keys, stored = target / DATABASE, target / vault.KEY_DIR, target / settings.FILE_NAME
    keyring = vault.Keyring.parse(contents.keyring).document() if contents.keyring is not None else None
    same = (
        path.read_bytes() == database
        and vault.export_keyring(keys) == keyring
        and (stored.read_bytes() if stored.exists() else None) == contents.settings
        and vault.inspect(path).usable
    )
    if not same:
        raise archive.ArchiveError("What was written could not be read back as it was.")
    written = [found for found in (target, path, keys, keys / vault.KEY_FILE, stored) if found.exists()]
    if any(vault.others_have_access(found) for found in written):
        raise archive.ArchiveError("Other users of this computer could read what was written.")


def _check_names(work: Path, made: dict[Path, os.stat_result]) -> None:
    """No replacement, journal or other file from another writer may join this instance."""
    if any(not os.path.samestat(info, path.lstat()) for path, info in made.items()):
        raise FileExistsError
    present = set(work.iterdir())
    keys = work / vault.KEY_DIR
    if keys in made:
        present.update(keys.iterdir())
    if present != set(made) - {work}:
        raise FileExistsError


def _removed(work: Path, made: dict[Path, os.stat_result]) -> bool:
    """Try only our own entries, key first. Keep the hold with any remaining settings or key."""
    keys, database = work / vault.KEY_DIR, work / DATABASE
    for path in (keys / vault.KEY_FILE, keys, work / settings.FILE_NAME, database, work):
        if path not in made:
            continue
        with contextlib.suppress(OSError, KeyboardInterrupt):
            if not os.path.samestat(made[work], work.lstat()):
                return False
            if path.parent == keys and not os.path.samestat(made[keys], keys.lstat()):
                continue
            if not os.path.samestat(made[path], path.lstat()):
                continue
            if path == database:
                if any(other != database for other in work.iterdir()):
                    continue
                vault.sync_directory(work)
            if path in (keys, work):
                path.rmdir()
            else:
                path.unlink()
    return not os.path.lexists(work)


# Reviewing ------------------------------------------------------------------------


@dataclass(frozen=True)
class _Entry:
    """Something the owner looks at, and what leaves it out if they do not want it back."""

    item: Item
    without: tuple[tuple[str, tuple[object, ...]], ...] = ()
    # Whether it can be a file or directory of the earlier computer.
    is_path: bool = False


@dataclass(frozen=True)
class _Review:
    entries: list[_Entry]
    # Made of everything that was shown and of this one restore. Not a secret.
    code: str
    settings: bytes | None


def review(data_dir: Path, environ: Mapping[str, str]) -> Report:
    """Show what the owner has to look at before a restored instance may be used. Changes nothing."""
    report = Report("backup review", data_dir)

    def look() -> None:
        with closing(vault.read_only(data_dir / DATABASE)) as db:
            db.row_factory = sqlite3.Row
            found = _waiting(db, data_dir, report)
            if found is None:
                return
            seen = _review(db, data_dir, found.mark)
        report.items += [entry.item for entry in seen.entries]
        made = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(found.backup_at))
        report.notes += [
            f"All of this is the state of {made}. What was forbidden, removed or changed since then is "
            "missing here.",
            "Leave out what should not come back with --without <entry>, for example --without rule-1. It "
            "can be repeated. Entries for people are changed in the control centre afterwards.",
            "This report names people, devices and addresses of the household. Keep it and the release "
            "code in your own terminal. Never paste either into a chat or give them to an agent.",
        ]
        if used := [item.variable for item in settings.SETTINGS.values() if item.variable in environ]:
            report.notes.append(f"Set in the environment, which wins over the settings: {', '.join(used)}.")
        report.next.append(command(f"backup release --reviewed {seen.code}", data_dir))

    _guarded(look, data_dir, report)
    return report


def release(data_dir: Path, reviewed: str, without: Sequence[str] = ()) -> Report:
    """Let a restored instance be used, if ``reviewed`` is the code of what is in it now.

    Raises:
        SetupError: ``without`` names an entry that cannot be left out. Nothing was changed.
    """
    report = Report("backup release", data_dir)

    def let_go() -> None:
        from pebbo.delivery.book import keep_silent_in
        from pebbo.store import forget_voices_in

        with credentials.session(data_dir / DATABASE, False) as db:
            db.row_factory = sqlite3.Row
            found = _waiting(db, data_dir, report)
            if found is None:
                return
            seen = _review(db, data_dir, found.mark)
            if reviewed.strip().lower() != seen.code:
                message = f"This code does not belong to what is in the instance now. {_NOT_RELEASED}"
                report.items.append(Item("review", "failed", message, command("backup review", data_dir)))
                return
            left_out = {entry.item.id: entry.without for entry in seen.entries if entry.without}
            if unknown := [name for name in without if name not in left_out]:
                raise SetupError(
                    f"Cannot leave out {', '.join(map(_shown, unknown))}. Use the names in the review of "
                    f"rules, integrations, homes, calendars and computers. {_NOT_RELEASED}"
                )
            for name in dict.fromkeys(without):
                for statement, values in left_out[name]:
                    db.execute(statement, values)
            # As the review says, whatever happened to the copy since the restore.
            forget_voices_in(db)
            _forget_moved_homes(db)
            # A reminder may have become due while waiting for the write lock or checking the review.
            now = time.time()
            silent = keep_silent_in(db, now)
            restored.set_state(db, "released", now)
            # Setup takes the same lock. Also catch edits made outside Pebbo during the transaction.
            if _read_settings(data_dir / settings.FILE_NAME) != seen.settings:
                raise SetupError("The settings changed during release. Run 'pebbo backup review' again.")
        report.items += [Item(name, "changed", "Left out.") for name in dict.fromkeys(without)]
        if silent:
            message = (
                f"{silent} reminder(s) were already due. Pebbo may have said them since the backup, so it "
                "does not say them again. They wait for the phone of their person."
            )
            report.items.append(Item("reminders", "changed", message))
        report.items.append(Item("release", "done", "The instance can be used now."))
        report.notes += [
            "Never run it and the instance the backup was made of at the same time.",
            "Reload pages of the control centre that are still open. Pebbo refuses their changes.",
            "Pair phones, bodies and other instances again, and resume the routines you still want.",
            "Voice recognition is off for everyone. Each person agrees again for themselves, on their own "
            "paired phone or when they introduce themselves to Pebbo, and then the new voice is confirmed.",
        ]
        if paths := [entry.item.id.removeprefix("setting-") for entry in seen.entries if entry.is_path]:
            report.notes.append(
                f"Look at {', '.join(paths)} before you download models. If that file or directory is not on "
                f"this computer, go back to the default: {command(f'setup --unset {paths[0]}', data_dir)}"
            )
        report.next += [command("doctor", data_dir), command("serve", data_dir)]

    _guarded(let_go, data_dir, report)
    return report


def _guarded(work: Callable[[], None], data_dir: Path, report: Report) -> None:
    database = data_dir / DATABASE
    try:
        if restored.is_work_directory(data_dir):
            report.items.append(_unfinished(data_dir))
            return
        if not database.exists():
            report.items.append(Item("database", "failed", "There is no instance in this directory."))
            return
        work()
    except settings.SettingsError as error:
        message = f"The settings cannot be used, so they cannot be reviewed: {error} {_NOT_RELEASED}"
        by_hand = f"Correct {data_dir / settings.FILE_NAME}."
        fix = f"{replace_unusable(error, data_dir, 'held', by_hand)} Then repeat the command."
        report.items.append(Item("settings", "failed", message, fix))
    except OSError as error:
        message = f"A file of this instance could not be read ({type(error).__name__}). Nothing was changed."
        fix = f"Let your user read {shell_path(data_dir)} and the files in it. Then repeat the command."
        report.items.append(Item("instance", "failed", message, fix))
    except sqlite3.Error as error:
        if vault.was_interrupted(error):
            message = (
                "An earlier change to the database was cut off, so it cannot be read. Nothing was changed."
            )
            fix = (
                f"{command('serve', data_dir)} undoes the unfinished change first, and does not start an "
                "instance that is held back. Then review again. Until then keep "
                f"{DATABASE} and {DATABASE}-journal together."
            )
        else:
            message, fix = "The database could not be used. Nothing was changed.", command("doctor", data_dir)
        report.items.append(Item("database", "failed", message, fix))
    except KeyboardInterrupt:
        message = "The command was stopped. The review says whether the instance is still held back."
        report.items.append(Item("stopped", "failed", message, command("backup review", data_dir)))


def _unfinished(data_dir: Path) -> Item:
    message = "The restore is not complete. It cannot be released."
    fix = f"Keep {shell_path(data_dir)} private. Restore into a new directory. Remove only your own files."
    return Item("instance", "failed", message, fix)


def _waiting(db: sqlite3.Connection, data_dir: Path, report: Report) -> restored.Restored | None:
    """The restore that waits for its review, or ``None`` after saying why there is nothing to do."""
    found = restored.found_in(db)
    if found is None or found.state == "released":
        report.items.append(Item("review", "unchanged", "This instance is not held back."))
        return None
    if found.state == "unfinished":
        report.items.append(_unfinished(data_dir))
        return None
    key_dir = vault.default_key_dir(data_dir / DATABASE)
    if problem := credentials.blocked(vault.survey(db, key_dir), key_dir, held=True):
        message = f"{problem.message} {_NOT_RELEASED}"
        report.items.append(Item("credentials", "failed", message, problem.fix))
        return None
    return found


# What the code is made of. Credentials are not part of it: a changed key seals them anew.
_REVIEWED = (
    "people",
    "approval_rules",
    "approval_homes",
    "mcp_servers",
    "mcp_tool_names",
    "calendar_sources",
    "compute_devices",
    "providers",
)


def _read_settings(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise settings.unreadable(path, error) from None


def _review(db: sqlite3.Connection, data_dir: Path, mark: str) -> _Review:
    path = data_dir / settings.FILE_NAME
    content = _read_settings(path)
    # An instance already awaiting review at upgrade time can predate name reservations.
    has_names = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'mcp_tool_names'").fetchone() is not None
    entries = [
        *_people(db),
        *_rules(db),
        *_integrations(db, has_names),
        *_calendars(db),
        *_computers(db),
        *_providers(db),
        *_settings(path, content, data_dir),
    ]
    secret = set(vault.SECRET_COLUMNS)
    rows = {
        table: [
            {column: row[column] for column in row.keys() if (table, column) not in secret}  # noqa: SIM118
            for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")  # noqa: S608 (fixed names)
        ]
        for table in _REVIEWED
        if has_names or table != "mcp_tool_names"
    }
    shown = [[entry.item.id, entry.item.status, entry.item.message] for entry in entries]
    text = json.dumps([mark, shown, rows, content.hex() if content is not None else None], default=str)
    digest = hashlib.sha256(text.encode("utf-8", "backslashreplace")).hexdigest()
    return _Review(entries, "-".join((digest[:4], digest[4:8], digest[8:12])), content)


def _shown(text: Any) -> str:
    """Text from the backup for a terminal. It cannot move the cursor or hide what stands next to it."""
    return "".join(
        character if character.isprintable() else "\N{REPLACEMENT CHARACTER}" for character in str(text)
    )


def _address(url: str) -> tuple[str, bool]:
    """An address without parts that can be secret, and whether it is on this computer."""
    where = _shown(models.address(url))
    try:
        parts = urlsplit(url)
    except ValueError:
        return where, False
    if parts.path.rstrip("/") == MCP_PATH and not parts.query:
        where += MCP_PATH
    elif parts.path.strip("/") or parts.query or parts.fragment:
        where += " (and a path that is not shown, because it can hold a secret)"
    return where, (parts.hostname or "") in models.LOOPBACK


def _people(db: sqlite3.Connection) -> list[_Entry]:
    rows = db.execute("SELECT name, role FROM people ORDER BY id").fetchall()
    if not rows:
        return [_Entry(Item("people", "ok", "Nobody is stored."))]
    message = (
        "Pebbo recognises nobody by voice after the release, so everyone is a guest when they speak. Your "
        "release is no consent for others: each person has to agree again and teach Pebbo their voice anew."
    )
    return [
        *(
            _Entry(
                Item(
                    f"person-{number}",
                    "ok",
                    f"{_shown(row['name'])}, role {row['role']}. Voice recognition is off for this person.",
                )
            )
            for number, row in enumerate(rows, 1)
        ),
        _Entry(Item("voices", "warning", message)),
    ]


def _rules(db: sqlite3.Connection) -> list[_Entry]:
    rows = db.execute("SELECT * FROM approval_rules ORDER BY seq").fetchall()
    if not rows:
        message = "There are no rules of the owner. What needs an approval is decided by Pebbo's defaults."
        return [_Entry(Item("rules", "ok", message))]
    meaning = {
        "allow": "runs without asking",
        "confirm": "is confirmed by whoever asked",
        "owner": "needs the owner",
        "refuse": "never runs",
    }
    entries = []
    for number, row in enumerate(rows, 1):
        tool = f'the tool "{_shown(row["tool"])}"' if row["tool"] else "every tool"
        device = f' on the device "{_shown(row["device"])}"' if row["device"] else ""
        message = f"{tool}{device} {meaning[row['policy']]}."
        status = "warning" if row["policy"] in ("allow", "confirm") else "ok"
        delete = ("DELETE FROM approval_rules WHERE seq = ?", (row["seq"],))
        entries.append(_Entry(Item(f"rule-{number}", status, message[0].upper() + message[1:]), (delete,)))
    return entries


_NOT_ASKED = (
    "Pebbo does not connect to it: it is or was named as the home's Home Assistant with the address that "
    "reaches every entity. Correct its address in the control centre after the release."
)


_UNCLEAR = (
    "Pebbo does not connect to it: its address can be read as more than one server. Correct its "
    "address in the control centre after the release."
)


_BLOCKED = (
    "Pebbo does not connect to it: its credentials would go over http://. After the release, enter its "
    "https:// address with a new access token in the control centre and delete the old token on the server."
)


_BLOCKED_PART = (
    "Pebbo does not connect to it: its address has a part before the @ or after ? or # that can be a key. "
    "After the release, enter its https:// address without that part and a new key as the access token "
    "in the control centre, and delete the old key on the server."
)


def _integrations(db: sqlite3.Connection, has_names: bool) -> list[_Entry]:
    from pebbo import mcp_names
    from pebbo.store import mcp_server
    from pebbo.tools.mcp import (
        clear_address,
        every_entity,
        hidden_part,
        home_anchor,
        keeps_back,
        refused_word,
    )

    homes = {row["server_id"]: str(row["anchor"]) for row in db.execute("SELECT * FROM approval_homes")}
    rows = db.execute("SELECT * FROM mcp_servers ORDER BY id").fetchall()
    servers = [mcp_server(row, "", False) for row in rows]
    with_token = {row["id"] for row in rows if row["token"]}
    used_by = {"everyone": "everyone, also guests", "household": "the household", "owner": "the owner"}
    entries, named = [], []
    for number, server in enumerate(servers, 1):
        where, here = _address(server.url)
        message = f'"{_shown(server.name)}" at {where}, for {used_by[server.permission]}.'
        if not server.enabled:
            message += " It is switched off."
        if server.allow_public:
            message += " It may be outside the home network."
        if here:
            message += f" {_LOOPBACK}"
        if hidden_part(server.url):
            message += f" {_BLOCKED_PART}"
        elif refused_word(homes.get(server.id, ""), server):
            message += f" {_NOT_ASKED}"
        elif not clear_address(server.url):
            message += f" {_UNCLEAR}"
        elif keeps_back(server.url, server.id in with_token):
            message += f" {_BLOCKED}"
        forget = ("DELETE FROM approval_homes WHERE server_id = ?", (server.id,))
        names = ("DELETE FROM mcp_tool_names WHERE server_id = ?", (server.id,))
        remove = ("DELETE FROM mcp_servers WHERE id = ?", (server.id,))
        status = "warning" if server.enabled and (here or server.allow_public) else "ok"
        rules = mcp_names.tightening(server.name)
        without = (forget, rules, names, remove) if has_names else (forget, rules, remove)
        entries.append(_Entry(Item(f"integration-{number}", status, message), without))
        # With the address for every entity the word does not count, and leaving it out must not
        # turn the entry into a server that is asked for every entity. The whole entry can go.
        if homes.get(server.id) == home_anchor(server) and not every_entity(server.url):
            message = (
                f'"{_shown(server.name)}" at {where} counts as the home\'s Home Assistant: its lights, '
                "switches and other harmless devices are used without an approval."
            )
            named.append(_Entry(Item(f"home-{number}", "warning", message), (forget,)))
    if not named:
        message = "No server is named as the home's Home Assistant, so every device action needs the owner."
        named.append(_Entry(Item("home", "ok", message)))
    if not entries:
        entries.append(_Entry(Item("integrations", "ok", "There are none.")))
    return [*named, *entries]


def _calendars(db: sqlite3.Connection) -> list[_Entry]:
    entries = []
    for number, row in enumerate(db.execute("SELECT * FROM calendar_sources ORDER BY id").fetchall(), 1):
        message = f'"{_shown(row["name"])}" is read from {_shown(row["host"])}.'
        if row["external"]:
            allowed = "The owner allowed" if row["allow_external"] else "Nobody allowed"
            message += f" {allowed} this host outside the home network."
        remove = (
            ("DELETE FROM calendar_events WHERE source_id = ?", (row["id"],)),
            ("DELETE FROM calendar_sources WHERE id = ?", (row["id"],)),
        )
        status = "warning" if row["external"] and row["allow_external"] else "ok"
        entries.append(_Entry(Item(f"calendar-{number}", status, message), remove))
    return entries or [_Entry(Item("calendars", "ok", "No calendar is subscribed."))]


def _computers(db: sqlite3.Connection) -> list[_Entry]:
    entries = []
    rows = db.execute("SELECT * FROM compute_devices ORDER BY position, id").fetchall()
    for number, row in enumerate(rows, 1):
        if usable_address(row["base_url"]) is None:
            # Pebbo does not use, contact or repeat such an address (decision 147).
            message = (
                f'"{_shown(row["name"])}" has an address from before that Pebbo no longer accepts and '
                "does not show. It gets nothing until you enter its address again in the control centre."
            )
        else:
            where, here = _address(row["base_url"])
            message = f'"{_shown(row["name"])}" at {where} thinks for Pebbo and gets what people say.'
            message += f" {_LOOPBACK}" if here else ""
        remove = ("DELETE FROM compute_devices WHERE id = ?", (row["id"],))
        entries.append(_Entry(Item(f"computer-{number}", "warning", message), (remove,)))
    return entries or [_Entry(Item("computers", "ok", "No other computer thinks for Pebbo."))]


def _providers(db: sqlite3.Connection) -> list[_Entry]:
    """Providers outside the home. The restore switched them off and removed every consent and key."""
    entries = []
    for number, row in enumerate(db.execute("SELECT * FROM providers ORDER BY id").fetchall(), 1):
        where, _here = _address(row["base_url"])
        message = (
            f'"{_shown(row["name"])}" at {where} is a provider outside the home. It is switched off and '
            "nobody has agreed to it. It gets nothing until someone agrees again in the control centre."
        )
        remove = ("DELETE FROM providers WHERE id = ?", (row["id"],))
        entries.append(_Entry(Item(f"provider-{number}", "ok", message), (remove,)))
    return entries


def _can_be_a_path(value: str) -> bool:
    """Whether a model or voice is more than a plain name such as ``large-v3-turbo`` or ``vera``.

    Decided by the text alone. Whether such a path exists here is not looked up: it was written for
    another computer, and one that is missing is no reason to download anything.
    """
    return re.fullmatch(r"\w[\w.-]*", value) is None or value.lower().endswith(
        (".wav", ".mp3", ".flac", ".ogg", ".m4a", ".safetensors", ".bin")
    )


def _named_voices() -> frozenset[str] | None:
    """The voices Pocket TTS brings itself. Every other voice is a file. ``None`` if nobody can tell."""
    try:
        return speech.catalogue()
    except (OSError, ImportError):
        return None


def _settings(path: Path, content: bytes | None, data_dir: Path) -> list[_Entry]:
    if content is None:
        return [_Entry(Item("settings", "ok", "There is no settings file, so the defaults apply."))]
    stored = settings.parse(path, content)
    entries, others = [], []
    voices = _named_voices()
    for name, value in stored.values.items():
        if name in _OF_THE_COMPUTER:
            shown = (
                _address(value)[0] if name in ("llm_base_url", "app_address", "public_url") else _shown(value)
            )
            message = f"{name}={shown} comes from the earlier computer. It {_OF_THE_COMPUTER[name]}."
            fix = f"If it is not right here: {command(f'setup --unset {name}', data_dir)}, then review again."
            entries.append(_Entry(Item(f"setting-{name}", "warning", message, fix)))
        elif name == "tts_voice" and voices is not None and value not in voices:
            # A name such as "vera" comes with Pocket TTS in every language, so it is never a file.
            message = (
                f"{name}={_shown(value)} is not a voice that Pocket TTS brings itself. So it is a file of "
                "the earlier computer. Pebbo has not looked for it."
            )
            unset = command(f"setup --unset {name}", data_dir)
            fix = f"To use the default voice instead: {unset}, then review again."
            entries.append(_Entry(Item(f"setting-{name}", "warning", message, fix), is_path=True))
        elif name != "tts_voice" and name in _MODELS and speech_sources.repository(str(value)):
            # The only notation that makes the download ask a server for a model of the owner's choice.
            message = (
                f"{name}={_shown(value)} names a repository on huggingface.co. Downloading the models "
                "asks that server for it."
            )
            unset = command(f"setup --unset {name}", data_dir)
            fix = f"To use the default instead: {unset}, then review again."
            entries.append(_Entry(Item(f"setting-{name}", "warning", message, fix)))
        elif name in _MODELS and (name != "tts_voice" or voices is None) and _can_be_a_path(str(value)):
            message = (
                f"{name}={_shown(value)} is not a plain name. It can be a file or directory of the earlier "
                "computer. Pebbo has not looked for it and never downloads it under this name."
            )
            unset = command(f"setup --unset {name}", data_dir)
            fix = f"To use the default instead: {unset}, then review again."
            entries.append(_Entry(Item(f"setting-{name}", "warning", message, fix), is_path=True))
        else:
            private = settings.SETTINGS[name].private
            others.append(f"{name}=<hidden>" if private else f"{name}={_shown(value)}")
    message = f"{', '.join(others)}." if others else "Nothing else is set."
    if stored.unknown:
        message += f" Not known to this Pebbo and ignored: {', '.join(map(_shown, stored.unknown))}."
    return [*entries, _Entry(Item("settings", "ok", message))]
