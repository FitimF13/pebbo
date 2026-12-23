"""``pebbo secrets``: encrypt credentials an earlier version stored, and change the key.

``migrate`` copies the database into ``backups`` first and checks the copy. Then it encrypts every
credential that is still stored as it was entered, in one database transaction: either all of
them are encrypted afterwards or none. The copy keeps the earlier state, including the
credentials as they were, until the owner deletes it.

``rotate`` adds a new key and moves every credential to it, again in one transaction. Earlier
keys stay in the keyring, so a backup of the database made before the change can still be read,
and a change that was interrupted is finished by running the command again.

Both commands can be repeated, contact nothing and never print a credential or a key. The doctor
uses :func:`check`.
"""

from __future__ import annotations

import os
import sqlite3
import sys
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from pebbo import vault
from pebbo.setup.install import DATABASE
from pebbo.setup.report import Item, Report, command, shell_path

BACKUP_DIR = "backups"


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
        message = "Other users of this computer can read the key for the stored credentials."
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
        state = vault.inspect(database)
    except sqlite3.Error:
        fix = command("doctor", data_dir)
        report.items.append(Item("database", "failed", "The database cannot be read.", fix))
        return report
    if problem := _blocked(state, vault.default_key_dir(database)):
        report.items.append(
            Item("credentials", "failed", f"{problem.message} Nothing was changed.", problem.fix)
        )
    elif action == "migrate":
        _migrate(database, state, report)
    else:
        _rotate(database, state, report)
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


def _migrate(database: Path, state: vault.Protection, report: Report) -> None:
    if not state.plain:
        report.items.append(Item("credentials", "unchanged", "No stored credential needs encrypting."))
        return
    backups = database.parent / BACKUP_DIR
    plan = f"Encrypt {state.plain} stored credential(s) with this instance's key."
    if report.dry_run:
        report.items.append(Item("backup", "planned", f"Copy the database to {backups} and check the copy."))
        report.items.append(Item("credentials", "planned", plan))
        return
    try:
        backup = snapshot(database, "before-encryption")
    except vault.VaultError as error:
        report.items.append(Item("backup", "failed", str(error)))
        return
    report.items.append(Item("backup", "created", f"Copied the database to {backup}."))
    try:
        keyring = vault.load_keyring(vault.default_key_dir(database)) or vault.create_keyring(
            vault.default_key_dir(database)
        )
        count = _rewrite(database, keyring, lambda stored: not vault.is_sealed(stored))
    except vault.VaultError as error:
        report.items.append(Item("credentials", "failed", f"{error} Nothing was encrypted."))
        return
    except sqlite3.Error:
        fix = "Stop Pebbo and run the command again."
        message = "The database could not be changed. Nothing was encrypted."
        report.items.append(Item("credentials", "failed", message, fix))
        return
    report.items.append(Item("credentials", "changed", f"Encrypted {count} stored credential(s)."))
    report.notes += [
        f"From now on, back up {vault.default_key_dir(database)} together with the database. "
        "Without it the stored credentials cannot be read.",
        f"The copy still holds the credentials unencrypted. Delete it when Pebbo works: {backup}",
        f"To go back, stop Pebbo and put the copy in the place of {database}.",
    ]


def _rotate(database: Path, state: vault.Protection, report: Report) -> None:
    key_dir = vault.default_key_dir(database)
    if state.plain:
        message = f"{_count(state.plain)} not encrypted yet. Nothing was changed."
        fix = command("secrets migrate", report.data_dir)
        report.items.append(Item("credentials", "failed", message, fix))
        return
    try:
        keyring = vault.load_keyring(key_dir)
    except vault.VaultError as error:
        report.items.append(Item("key", "failed", str(error)))
        return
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
    plan = f"Encrypt {moving} stored credential(s) with the current key."
    if report.dry_run:
        report.items += [Item("key", "planned", key.message), Item("credentials", "planned", plan)]
        return
    try:
        if not resume:
            keyring = keyring.with_new_key()
            vault.replace_keyring(key_dir, keyring)
        report.items.append(key)
        primary = keyring.primary
        count = _rewrite(database, keyring, lambda stored: vault.sealed_with(stored) != primary)
    except vault.VaultError as error:
        report.items.append(Item("credentials", "failed", f"{error} Every credential can still be read."))
        return
    except sqlite3.Error:
        message = "The database could not be changed. Every credential can still be read."
        fix = "Stop Pebbo and run the command again to finish."
        report.items.append(Item("credentials", "failed", message, fix))
        return
    report.items.append(Item("credentials", "changed", f"Encrypted {count} stored credential(s) again."))
    report.notes.append(f"Back up {key_dir} again. It now holds the new key as well.")


def _rewrite(database: Path, keyring: vault.Keyring, wanted: Callable[[str], bool]) -> int:
    """Seal the wanted values with the keyring's first key. All of them, or on a failure none."""
    with closing(sqlite3.connect(database, isolation_level=None)) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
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
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    return count


def snapshot(database: Path, label: str) -> Path:
    """A consistent, checked copy of the database in ``backups``, for this user only.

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
        with (
            closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as source,
            closing(sqlite3.connect(target)) as copy,
        ):
            source.backup(copy)
            healthy = copy.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            same = list(vault.stored_secrets(copy)) == list(vault.stored_secrets(source))
        if not (healthy and same):
            raise sqlite3.DatabaseError
    except (sqlite3.Error, OSError):
        target.unlink(missing_ok=True)
        raise failed from None
    return target
