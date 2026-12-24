"""``pebbo secrets``: encrypt credentials an earlier version stored, and change the key.

``migrate`` copies the database into ``backups`` first and checks the copy. Then it encrypts every
credential that is still stored as it was entered, in one database transaction: either all of
them are encrypted afterwards or none. The copy keeps the earlier state, including the
credentials as they were, until the owner deletes it. Last it rewrites the database file, because
SQLite keeps what a row held before in places of the file that are no longer in use. If that step
fails, the database remembers it and the next run does it.

``rotate`` adds a new key and moves every credential to it, again in one transaction. Earlier
keys stay in the keyring, so a backup of the database made before the change can still be read,
and a change that was interrupted is finished by running the command again.

Both commands take the write lock of the database before they look at anything they act on, and
keep it until they are done: the stored values and the key file are read under it, the copy is
made under it, and the key file is changed under it. A running Pebbo stores its credentials under
the same lock (``Vault.writing``), so it waits for a command and a command waits for it, and two
commands at once run one after the other with the key file the first one left.

Both commands can be repeated, contact nothing and never print a credential or a key. The doctor
uses :func:`check`.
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

from pebbo import vault
from pebbo.setup.install import DATABASE
from pebbo.setup.report import Item, Report, command, shell_path

BACKUP_DIR = "backups"
# How long a command waits for a running Pebbo, or another command, to finish its change.
WAIT_SECONDS = 10.0
# What is still true after a command failed.
_KEPT = {"migrate": "Nothing was encrypted.", "rotate": "Every credential can still be read."}
_CLEANUP = "Rewrite the database file, so that places no longer in use hold no credential as it was entered."


def check(database: Path, data_dir: Path) -> list[Item]:
    """The doctor's view of the stored credentials. Read-only."""
    if not database.exists():
        return []
    try:
        state = vault.inspect(database)
    except sqlite3.Error:
        return [Item("credentials", "skipped", "The database cannot be read.")]
    key_dir = vault.default_key_dir(database)
    if problem := _blocked(state, key_dir):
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
        report.items.append(
            Item("database", "failed", "There is no database yet.", command("setup", data_dir))
        )
        return report
    try:
        vault.inspect(database)
    except sqlite3.Error:
        fix = command("doctor", data_dir)
        report.items.append(Item("database", "failed", "The database cannot be read.", fix))
        return report
    try:
        (_migrate if action == "migrate" else _rotate)(database, report)
    except vault.VaultError as error:
        report.items.append(Item("credentials", "failed", f"{error} {_KEPT[action]}"))
    except sqlite3.Error:
        message = f"The database could not be changed. {_KEPT[action]}"
        fix = "Stop Pebbo and run the command again."
        report.items.append(Item("credentials", "failed", message, fix))
    if dry_run:
        report.next.append("Run the same command without --dry-run to apply it.")
    else:
        report.next.append(command("doctor", data_dir))
    return report


def _count(number: int) -> str:
    return "1 stored credential is" if number == 1 else f"{number} stored credentials are"


def _blocked(state: vault.Protection, key_dir: Path) -> Item | None:
    """Why stored credentials cannot be read at all, with what the owner can do."""
    lost = "remove the entries that need it in the control centre and add them again"
    if state.key == "damaged":
        message = f"The key file {vault.KEY_FILE} cannot be read, so credentials cannot be used or stored."
        fix = (
            f"Restore {key_dir} from your backup and keep the damaged file. If the key is lost for good, "
            f"move the damaged file away and {lost}."
        )
        return Item("credentials", "error", message, fix)
    if state.locked:
        reason = "the key is missing" if state.key == "none" else "they belong to a key that is not here"
        message = f"{_count(state.locked)} unreadable because {reason}."
        fix = f"Restore {key_dir} from your backup. If the key is lost for good, {lost}."
        return Item("credentials", "error", message, fix)
    return None


@contextlib.contextmanager
def _session(database: Path, dry_run: bool) -> Iterator[sqlite3.Connection]:
    """The database for one command.

    A dry run can only read. Otherwise the connection holds the write lock of the database from
    the start: what the command reads stays true until it is done, and its changes are committed
    together at the end or undone together if anything raises.
    """
    if dry_run:
        with closing(vault.read_only(database)) as db:
            yield db
        return
    with closing(sqlite3.connect(database, timeout=WAIT_SECONDS, isolation_level=None)) as db:
        # Overwrite what a change releases in the file, so a credential does not stay in it as entered.
        db.execute("PRAGMA secure_delete = ON")
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
            db.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                db.execute("ROLLBACK")
            raise


def _refused(state: vault.Protection, key_dir: Path, report: Report) -> bool:
    problem = _blocked(state, key_dir)
    if problem:
        report.items.append(
            Item("credentials", "failed", f"{problem.message} Nothing was changed.", problem.fix)
        )
    return problem is not None


def _migrate(database: Path, report: Report) -> None:
    key_dir = vault.default_key_dir(database)
    with _session(database, report.dry_run) as db:
        state = vault.survey(db, key_dir)
        if _refused(state, key_dir, report):
            return
        if not state.plain and not state.residue:
            report.items.append(Item("credentials", "unchanged", "No stored credential needs encrypting."))
            return
        if report.dry_run:
            backups = database.parent / BACKUP_DIR
            plan = f"Encrypt {state.plain} stored credential(s) with this instance's key."
            if state.plain:
                report.items += [
                    Item("backup", "planned", f"Copy the database to {backups} and check the copy."),
                    Item("credentials", "planned", plan),
                ]
            report.items.append(Item("cleanup", "planned", _CLEANUP))
            return
        if state.plain:
            try:
                backup = snapshot(database, "before-encryption", db)
            except vault.VaultError as error:
                report.items.append(Item("backup", "failed", str(error)))
                return
            report.items.append(Item("backup", "created", f"Copied the database to {backup}."))
            # Said from here on, so it is not missing if the next step fails.
            report.notes.append(
                f"The copy holds the credentials unencrypted. Delete it when you no longer need it: {backup}"
            )
            keyring = vault.load_keyring(key_dir) or vault.create_keyring(key_dir)
            # In the same transaction: from now on the file is known to need rewriting.
            db.execute(f"CREATE TABLE IF NOT EXISTS {vault.RESIDUE_TABLE} (since REAL)")
            count = _reseal(db, keyring, lambda stored: not vault.is_sealed(stored))
    if state.plain:
        report.items.append(Item("credentials", "changed", f"Encrypted {count} stored credential(s)."))
        report.notes += [
            f"From now on, back up {key_dir} together with the database. "
            "Without it the stored credentials cannot be read.",
            f"To go back, stop Pebbo and put the copy in the place of {database}.",
        ]
    _clean_up(database, report)


def _clean_up(database: Path, report: Report) -> None:
    """Rewrite the database file, so that no part of it still holds a credential as it was entered.

    SQLite leaves earlier contents of rows in places of the file that are no longer in use. ``VACUUM``
    builds the file again from what is in use only. It changes no data and fails as a whole.
    """
    try:
        with closing(sqlite3.connect(database, timeout=WAIT_SECONDS, isolation_level=None)) as db:
            db.execute("PRAGMA secure_delete = ON")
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
    with _session(database, report.dry_run) as db:
        state = vault.survey(db, key_dir)
        if _refused(state, key_dir, report):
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


def snapshot(database: Path, label: str, source: sqlite3.Connection | None = None) -> Path:
    """A consistent, checked copy of the database in ``backups``, for this user only.

    The copy holds what the database holds, so credentials that are not encrypted in the database
    are not encrypted in the copy. The path of the database may be relative.

    ``source`` is a connection that holds the write lock of the database. The copy is then exactly
    the state under that lock, before the connection's own changes.

    Raises:
        VaultError: The copy could not be made or does not match. No copy is left then.
    """
    directory = database.parent / BACKUP_DIR
    vault.private_directory(directory)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    target = None
    for attempt in range(1, 100):
        number = "" if attempt == 1 else f"-{attempt}"
        candidate = directory / f"{database.stem}-{stamp}-{label}{number}{database.suffix}"
        try:
            os.close(os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except FileExistsError:
            continue
        except OSError:
            break
        target = candidate
        break
    failed = vault.VaultError("The database could not be copied. Nothing was changed.")
    if target is None:
        raise failed
    try:
        with closing(vault.read_only(database)) as original, closing(sqlite3.connect(target)) as copy:
            original.backup(copy)
            expected = list(vault.stored_secrets(source or original))
        # Checked as it is on the disk, not as the connection that wrote it remembers it.
        with closing(vault.read_only(target)) as written:
            healthy = written.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            same = list(vault.stored_secrets(written)) == expected
        if not (healthy and same):
            raise sqlite3.DatabaseError
        vault.sync_directory(directory)
    except (sqlite3.Error, OSError):
        target.unlink(missing_ok=True)
        raise failed from None
    return target
