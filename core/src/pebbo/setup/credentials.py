"""``pebbo secrets``: encrypt credentials an earlier version stored, and change the key.

``migrate`` copies the database into ``backups`` first and checks the copy. Then it encrypts every
credential that is still stored as it was entered, in one database transaction: either all of
them are encrypted afterwards or none. The copy keeps the earlier state, including the
credentials as they were, until the owner deletes it. Last it rewrites the database file, because
SQLite keeps what a row held before in places of the file that are no longer in use. If that step
fails, the database remembers it and the next run does it. In the same transaction as the values it
clears what calendar subscriptions last reported, because earlier versions stored error texts that
can quote the address.

``rotate`` adds a new key and moves every credential to it, again in one transaction. Earlier
keys stay in the keyring, so a backup of the database made before the change can still be read,
and a change that was interrupted is finished by running the command again.

Both commands take the write lock of the database before they look at anything they act on, and
keep it until they are done: the stored values and the key file are read under it, the copy is
made under it, and the key file is changed under it. A running Pebbo stores its credentials under
the same lock (``Vault.writing``), so it waits for a command and a command waits for it, and two
commands at once run one after the other with the key file the first one left.

Both commands can be repeated, also after the process was killed or the power failed. SQLite then
leaves the journal of the unfinished change next to the database, and the first connection that may
write uses it to restore the state from before. So a command opens the database for writing right
away. A dry run and the doctor only read: they cannot do that and say so instead.

The commands contact nothing and never print a credential or a key. The doctor uses :func:`check`.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path

from pebbo import files, restored, vault
from pebbo.setup.install import DATABASE, prepare
from pebbo.setup.report import Item, Report, command, shell_path

BACKUP_DIR = "backups"
# The name of a copy from before the migration contains this. Such a copy holds credentials as entered.
BEFORE_ENCRYPTION = "before-encryption"
# A copy has this ending until it is complete and checked.
UNFINISHED = ".unfinished"
# How long a command waits for a running Pebbo, or another command, to finish its change.
WAIT_SECONDS = 10.0
# What is still true after a command failed.
_KEPT = {"migrate": "Nothing was encrypted.", "rotate": "Every credential can still be read."}
_CLEANUP = "Rewrite the database file, so that places no longer in use hold no credential as it was entered."
_CALENDAR_ERRORS = "earlier error message(s) of calendar subscriptions, which can quote an address."


def interrupted(database: Path) -> tuple[str, str]:
    """What it means that a change to the database was cut off, and what the owner can do."""
    return (
        "An earlier change to the database was interrupted. Its journal is still there, and the "
        "database can be read again once that change was undone.",
        "Start Pebbo once or repeat the interrupted command: either undoes the unfinished change first. "
        f"Until then keep {database.name} and {database.name}-journal together, and do not delete, "
        "replace or copy only one of them.",
    )


def going_back(database: Path) -> str:
    """How to put a copy in the place of the database without mixing it with the journal of another."""
    return (
        f"stop Pebbo, move {database} and every file next to it whose name starts with "
        f"{database.name}- into another directory together, and copy the copy to {database}. A "
        "journal that is left behind would damage the copy."
    )


def check(database: Path, data_dir: Path) -> list[Item]:
    """The doctor's view of the stored credentials and of copies that hold them. Read-only."""
    return [*_check_stored(database, data_dir), *_check_copies(database.parent / BACKUP_DIR)]


def _check_copies(backups: Path) -> list[Item]:
    items = []
    if complete := sorted(backups.glob(f"*-{BEFORE_ENCRYPTION}*.sqlite3")):
        names = ", ".join(path.name for path in complete)
        message = f"Copies of the database from before the encryption hold credentials as entered: {names}."
        fix = f"Delete them in {backups} when Pebbo works and you do not want to go back."
        items.append(Item("credential_copies", "warning", message, fix))
    if unfinished := sorted(backups.glob(f"*{UNFINISHED}*")):
        names = ", ".join(path.name for path in unfinished)
        message = (
            "An interrupted command left an unfinished copy of the database. It is no backup and can "
            f"hold credentials as they were entered: {names}."
        )
        fix = f"Delete it in {backups} when no pebbo command is running."
        items.append(Item("unfinished_copies", "warning", message, fix))
    return items


def _check_stored(database: Path, data_dir: Path) -> list[Item]:
    if not database.exists():
        return []
    try:
        state = vault.inspect(database)
    except sqlite3.Error:
        return [Item("credentials", "skipped", "The database cannot be read.")]
    key_dir = vault.default_key_dir(database)
    if problem := blocked(state, key_dir, held=restored.standing(database) == "held"):
        items = [Item("credentials", "error", problem.message, problem.fix)]
    elif state.plain:
        message = f"{_count(state.plain)} not encrypted yet."
        items = [Item("credentials", "warning", message, command("secrets migrate", data_dir))]
    elif state.residue:
        message = (
            "The stored credentials are encrypted, but the database file can still hold them as they "
            "were entered, in places that are no longer in use."
        )
        items = [Item("credentials", "warning", message, command("secrets migrate", data_dir))]
    elif state.retired:
        message = f"{_count(state.retired)} still encrypted with an earlier key."
        items = [Item("credentials", "warning", message, command("secrets rotate", data_dir))]
    elif state.current:
        items = [Item("credentials", "ok", f"{_count(state.current)} encrypted with this instance's key.")]
    else:
        items = [Item("credentials", "ok", "No credentials are stored.")]
    if state.exposed:
        fix = (
            f"Remove the access of other users in the properties of {key_dir}, tab Security."
            if sys.platform == "win32"
            else f"chmod -R go-rwx {shell_path(key_dir)}"
        )
        message = "The access rights of the key for the stored credentials let other users read it."
        items.append(Item("key_access", "warning", message, fix))
    return items


def run(action: str, data_dir: Path, *, dry_run: bool = False) -> Report:
    """Run ``pebbo secrets migrate`` or ``pebbo secrets rotate`` and say what happened."""
    report = Report(f"secrets {action}", data_dir, dry_run=dry_run)
    database = data_dir / DATABASE
    if not database.exists():
        report.items.append(Item("database", "failed", "There is no database yet.", prepare(data_dir)))
        return report
    try:
        (_migrate if action == "migrate" else _rotate)(database, report)
    except vault.VaultError as error:
        report.items.append(Item("credentials", "failed", f"{error} {_KEPT[action]}"))
    except sqlite3.OperationalError as error:
        if vault.was_interrupted(error):  # Only in a dry run: otherwise SQLite has undone the change.
            message, fix = interrupted(database)
            report.items.append(Item("database", "failed", f"{message} A preview cannot do that.", fix))
        else:
            message = f"The database could not be {'read' if dry_run else 'changed'}. {_KEPT[action]}"
            fix = "Stop Pebbo and run the command again."
            report.items.append(Item("credentials", "failed", message, fix))
    except sqlite3.Error:
        message = "The database cannot be read. No credential was changed."
        report.items.append(Item("database", "failed", message, command("doctor", data_dir)))
        return report
    except KeyboardInterrupt:
        # Reported instead of raised, so it is not lost where a copy with credentials is.
        message = "The command was stopped before it was done. No credential was lost."
        fix = f"Run it again to finish: {command(f'secrets {action}', data_dir)}"
        report.items.append(Item("stopped", "failed", message, fix))
    if dry_run:
        report.next.append("Run the same command without --dry-run to apply it.")
    else:
        report.next.append(command("doctor", data_dir))
    return report


def _count(number: int) -> str:
    return "1 stored credential is" if number == 1 else f"{number} stored credentials are"


def blocked(state: vault.Protection, key_dir: Path, *, held: bool) -> Item | None:
    """Why stored credentials cannot be read at all, with what the owner can do.

    An instance that is ``held`` back starts no control centre and is not released without its key.
    """
    again = "Restore the backup again into another new directory."
    lost = "remove the entries that need it in the control centre and add them again"
    if state.key == "damaged":
        message = f"The key file {vault.KEY_FILE} cannot be read, so credentials cannot be used or stored."
        fix = (
            f"Restore {key_dir} from your backup and keep the damaged file. If the key is lost for good, "
            f"move the damaged file away and {lost}."
        )
        return Item("credentials", "error", message, again if held else fix)
    if state.locked:
        reason = "the key is missing" if state.key == "none" else "they belong to a key that is not here"
        message = f"{_count(state.locked)} unreadable because {reason}."
        fix = f"Restore {key_dir} from your backup. If the key is lost for good, {lost}."
        return Item("credentials", "error", message, again if held else fix)
    return None


@contextlib.contextmanager
def session(database: Path, dry_run: bool) -> Iterator[sqlite3.Connection]:
    """The database for one command.

    A dry run can only read. Otherwise the connection holds the write lock of the database from
    the start: what the command reads stays true until it is done, and its changes are committed
    together at the end or undone together if anything raises.
    """
    if dry_run:
        with closing(vault.read_only(database)) as db:
            yield db
        return
    with closing(_open(database)) as db:
        # Also undoes a change that an earlier process did not finish, before anything is read.
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
            db.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                db.execute("ROLLBACK")
            raise


def _open(database: Path) -> sqlite3.Connection:
    """The database for writing. It is never created."""
    uri = f"{database.absolute().as_uri()}?mode=rw"
    db = sqlite3.connect(uri, uri=True, timeout=WAIT_SECONDS, isolation_level=None)
    try:
        # Overwrite what a change releases in the file, so a credential does not stay in it as entered.
        db.execute("PRAGMA secure_delete = ON")
    except BaseException:
        db.close()
        raise
    return db


def _calendar_errors(db: sqlite3.Connection) -> int:
    """How many calendar subscriptions have a stored error message."""
    if not vault.has_table(db, "calendar_sources"):
        return 0
    query = "SELECT count(*) FROM calendar_sources WHERE last_error IS NOT NULL"
    return int(db.execute(query).fetchone()[0])


def _refused(db: sqlite3.Connection, state: vault.Protection, key_dir: Path, report: Report) -> bool:
    problem = blocked(state, key_dir, held=restored.waits(db))
    if problem:
        report.items.append(
            Item("credentials", "failed", f"{problem.message} Nothing was changed.", problem.fix)
        )
    return problem is not None


def _migrate(database: Path, report: Report) -> None:
    key_dir = vault.default_key_dir(database)
    with session(database, report.dry_run) as db:
        state = vault.survey(db, key_dir)
        if _refused(db, state, key_dir, report):
            return
        if not state.plain and not state.residue:
            message = "No stored credential needs encrypting. The database file was not rewritten."
            report.items.append(Item("credentials", "unchanged", message))
            return
        errors = _calendar_errors(db) if state.plain else 0
        if report.dry_run:
            backups = database.parent / BACKUP_DIR
            plan = f"Encrypt {state.plain} stored credential(s) with this instance's key."
            if state.plain:
                report.items += [
                    Item("backup", "planned", f"Copy the database to {backups} and check the copy."),
                    Item("credentials", "planned", plan),
                ]
            if errors:
                report.items.append(Item("calendar_errors", "planned", f"Clear {errors} {_CALENDAR_ERRORS}"))
            report.items.append(Item("cleanup", "planned", _CLEANUP))
            return
        if state.plain:
            try:
                wait = files.FileWait()  # One for the copy and the key: the database is locked.
                backup = snapshot(database, BEFORE_ENCRYPTION, db, wait)
            except vault.VaultError as error:
                report.items.append(Item("backup", "failed", str(error)))
                return
            report.items.append(Item("backup", "created", f"Copied the database to {backup}."))
            if os.path.lexists(second := _first_name(backup)):
                message = f"The same copy still has a second name. Delete it together with the copy: {second}"
                report.items.append(Item("unfinished", "warning", message))
            # Said from here on, so it is not missing if the next step fails.
            report.notes.append(
                f"The copy holds the credentials unencrypted. Delete it when you no longer need it: {backup}"
            )
            keyring = vault.load_keyring(key_dir) or vault.create_keyring(key_dir, wait)
            # In the same transaction: from now on the file is known to need rewriting.
            db.execute(f"CREATE TABLE IF NOT EXISTS {vault.RESIDUE_TABLE} (since REAL)")
            count = _reseal(db, keyring, lambda stored: not vault.is_sealed(stored))
            if errors:  # The next sync reports anew what is wrong, in words without the address.
                db.execute("UPDATE calendar_sources SET last_error = NULL WHERE last_error IS NOT NULL")
    if state.plain:
        report.items.append(Item("credentials", "changed", f"Encrypted {count} stored credential(s)."))
        if errors:
            report.items.append(Item("calendar_errors", "changed", f"Cleared {errors} {_CALENDAR_ERRORS}"))
        report.notes += [
            f"From now on, back up {key_dir} together with the database. "
            "Without it the stored credentials cannot be read.",
            f"To go back, {going_back(database)}",
        ]
    _clean_up(database, report)


def _clean_up(database: Path, report: Report) -> None:
    """Rewrite the database file, so that no part of it still holds a credential as it was entered.

    SQLite leaves earlier contents of rows in places of the file that are no longer in use. ``VACUUM``
    builds the file again from what is in use only. It changes no data and fails as a whole.
    """
    try:
        with closing(_open(database)) as db:
            db.execute("VACUUM")
            db.execute(f"DROP TABLE IF EXISTS {vault.RESIDUE_TABLE}")
    except sqlite3.Error:
        message = (
            "The database file could not be rewritten. Every credential is encrypted, but places of "
            "the file that are no longer in use can still hold credentials as they were entered."
        )
        fix = "Stop Pebbo, make sure the disk has free space and run the command again."
        report.items.append(Item("cleanup", "failed", message, fix))
        return
    report.items.append(Item("cleanup", "changed", "Rewrote the database file without its unused places."))
    report.notes.append(
        "Copies of the database from before, and places of the disk that the database once used, can "
        "still hold the credentials as they were entered. If someone else may have had access to "
        "them, replace the credentials at their services."
    )


def _rotate(database: Path, report: Report) -> None:
    key_dir = vault.default_key_dir(database)
    with session(database, report.dry_run) as db:
        state = vault.survey(db, key_dir)
        if _refused(db, state, key_dir, report):
            return
        if state.plain:
            message = f"{_count(state.plain)} not encrypted yet. Nothing was changed."
            fix = command("secrets migrate", report.data_dir)
            report.items.append(Item("credentials", "failed", message, fix))
            return
        # Read under the lock: a change of the key by another command is complete by now.
        keyring = vault.load_keyring(key_dir)
        if keyring is None:
            message = "This instance has no key yet. It gets one with its first credential."
            report.items.append(Item("key", "unchanged", message))
            return
        # Values under an earlier key mean a change that did not finish. Finish it instead of adding a key.
        resume = state.retired > 0
        key = (
            Item("key", "unchanged", "Keep the current key and finish the earlier change.")
            if resume
            else Item("key", "created", "Add a new key. Earlier keys stay for backups of the database.")
        )
        moving = state.retired if resume else state.current
        if report.dry_run:
            plan = f"Encrypt {moving} stored credential(s) with the current key."
            report.items += [Item("key", "planned", key.message), Item("credentials", "planned", plan)]
            return
        if not resume:
            keyring = keyring.with_new_key()
            # Saved before any value needs it. If the rest fails, the next run finishes the change.
            vault.replace_keyring(key_dir, keyring)
        report.items.append(key)
        primary = keyring.primary
        count = _reseal(db, keyring, lambda stored: vault.sealed_with(stored) != primary)
    report.items.append(Item("credentials", "changed", f"Encrypted {count} stored credential(s) again."))
    report.notes.append(f"Back up {key_dir} again. It now holds the new key as well.")


def _reseal(db: sqlite3.Connection, keyring: vault.Keyring, wanted: Callable[[str], bool]) -> int:
    """Seal the wanted values with the keyring's first key, inside the transaction of ``db``."""
    count = 0
    for table, column, row, stored in list(vault.stored_secrets(db)):
        if not wanted(stored):
            continue
        value = vault.open_value(stored, keyring)
        sealed = keyring.seal(value)
        if keyring.open(sealed) != value:
            raise vault.DamagedValue
        db.execute(f"UPDATE {table} SET {column} = ? WHERE rowid = ?", (sealed, row))  # noqa: S608
        count += 1
    return count


def snapshot(
    database: Path,
    label: str,
    source: sqlite3.Connection | None = None,
    wait: files.FileWait | None = None,
) -> Path:
    """A consistent, checked copy of the database in ``backups``, for this user only.

    The copy holds what the database holds, so credentials that are not encrypted in the database
    are not encrypted in the copy. The path of the database may be relative.

    While it is written the copy has the ending ``.unfinished``, so a file without that ending is
    always complete and checked. A process that is killed can leave an unfinished one behind, which
    the doctor reports. Outside Windows the finished copy has both names for a moment. If the first
    one cannot be removed, it stays (:func:`_first_name`), and the copy is complete all the same.

    ``source`` is a connection that holds the write lock of the database. The copy is then exactly
    the state under that lock, before the connection's own changes. Without it, a database with an
    interrupted change (``vault.was_interrupted``) must be opened for writing first.

    Raises:
        VaultError: The copy could not be made or does not match. It says so if a part of it is left.
    """
    directory = database.parent / BACKUP_DIR
    vault.private_directory(directory)
    try:
        target, unfinished = _reserve(directory, database, label)
    except OSError:
        raise vault.VaultError("The database could not be copied. Nothing was changed.") from None
    named = False
    try:
        with closing(vault.read_only(database)) as original, closing(sqlite3.connect(unfinished)) as copy:
            # No journal: a copy that is not finished is thrown away, and nothing else may be left of it.
            copy.execute("PRAGMA journal_mode = OFF")
            original.backup(copy)
            expected = list(vault.stored_secrets(source or original))
        # Checked as it is on the disk, not as the connection that wrote it remembers it.
        with closing(vault.read_only(unfinished)) as written:
            healthy = written.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            same = list(vault.stored_secrets(written)) == expected
        if not (healthy and same):
            raise sqlite3.DatabaseError
        files.give_name(unfinished, target, wait)
        named = True
        vault.sync_directory(directory)
        with contextlib.suppress(OSError):
            unfinished.unlink(missing_ok=True)
    except BaseException as error:
        failed = "The database could not be copied. Nothing was changed."
        left = []
        # Without ``named`` a file with the final name belongs to someone else.
        for name in (unfinished, target) if named else (unfinished,):
            try:
                name.unlink(missing_ok=True)
            except OSError:
                left.append(str(name))
        if left:
            failed += f" Delete what is left of the copy, it can hold credentials: {', '.join(left)}"
        if isinstance(error, sqlite3.Error | OSError):
            raise vault.VaultError(failed) from None
        raise
    return target


def _first_name(copy: Path) -> Path:
    """The name a copy has while it is written."""
    return copy.with_name(copy.name + UNFINISHED)


def _reserve(directory: Path, database: Path, label: str) -> tuple[Path, Path]:
    """A free name for a copy, and the empty file for this user only in which it is written."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    for attempt in range(1, 100):
        number = "" if attempt == 1 else f"-{attempt}"
        target = directory / f"{database.stem}-{stamp}-{label}{number}{database.suffix}"
        unfinished = _first_name(target)
        try:
            os.close(os.open(unfinished, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except FileExistsError:
            continue
        # Looked up after the name was reserved, so no other process can still take it.
        if not target.exists():
            return target, unfinished
        unfinished.unlink()
    raise FileExistsError
