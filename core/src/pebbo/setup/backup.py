"""``pebbo backup``: write an encrypted backup of an instance, and check one.

``create`` takes the write lock of the database, as the ``secrets`` commands do. Under it, it
reads the database into memory and the keyring from its file, so both are from the same moment
also while Pebbo runs or a key change waits. Where the user may only read the database, SQLite
gives a read lock instead. The two still fit together: the database is read first, and a keyring
only ever gains keys. A preview reads and checks the same things.

Then it lets go of the database, encrypts, writes the file under an unfinished name, reads it back
from the disk, opens it with the password, and only then gives it its name and has the disk confirm
that. From that moment the backup exists: whatever goes wrong later is reported next to it and
never removes it. Without the confirmation the command fails, names both possible paths and removes
nothing. Nothing unencrypted is written anywhere, nothing in the instance is changed, and an
existing file is never replaced.

``verify`` opens a backup in memory and checks that it is complete. It does not look at the
instance and writes nothing. Restoring is in :mod:`pebbo.setup.restore`.

Both commands contact nothing and never print a password, a credential or a key.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import getpass
import os
import sqlite3
import stat
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TextIO

from pebbo import archive, settings, vault
from pebbo.setup import credentials
from pebbo.setup.home import SetupError
from pebbo.setup.install import DATABASE
from pebbo.setup.report import Item, Report, command, shell_path

_NOTHING = "No backup was made."


def create(
    data_dir: Path,
    file: Path,
    environ: Mapping[str, str],
    password_file: Path | None = None,
    *,
    dry_run: bool = False,
) -> Report:
    """Back up the instance in ``data_dir`` to the new file ``file``.

    Raises:
        SetupError: The path or the password cannot be used. Nothing was done.
    """
    report = Report("backup create", data_dir, dry_run=dry_run)
    database = data_dir / DATABASE
    target = _target(file, data_dir)
    if not database.exists():
        fix = command("setup", data_dir)
        report.items.append(Item("database", "failed", f"There is no database yet. {_NOTHING}", fix))
        return report
    try:
        password = "" if dry_run and password_file is None else read_password(password_file, new=True)
        _create(database, target, password, environ, report)
    except (Exception, KeyboardInterrupt) as error:
        if _made(report):
            message = f"The backup is complete. What came after it was cut off ({type(error).__name__})."
            report.items.append(Item("after_backup", "warning", message))
        elif problem := _problem(error, database, report):
            report.items.append(problem)
        else:
            raise
    if dry_run and report.ok:
        report.next.append("Run the same command without --dry-run to apply it.")
    elif _made(report):
        report.next.append(command(f"backup verify {shell_path(target)}", data_dir))
    return report


def verify(data_dir: Path, file: Path, password_file: Path | None = None) -> Report:
    """Check a backup file without changing anything. ``data_dir`` is only named in the report.

    Raises:
        SetupError: The password cannot be read. Nothing was done.
    """
    report = Report("backup verify", data_dir)
    try:
        contents = archive.read(file.expanduser(), read_password(password_file, new=False))
    except (archive.ArchiveError, vault.VaultError) as error:
        report.items.append(Item("backup", "failed", str(error)))
    except OSError as error:
        report.items.append(Item("backup", "failed", f"The file cannot be read ({type(error).__name__})."))
    except (KeyboardInterrupt, EOFError):
        report.items.append(Item("stopped", "failed", "The command was stopped before it was done."))
    else:
        made = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(contents.created_at))
        message = f"Complete. Made by Pebbo {contents.pebbo} on {made}."
        report.items += [Item("backup", "ok", message), *describe(contents, data_dir)]
    return report


def _create(database: Path, target: Path, password: str, environ: Mapping[str, str], report: Report) -> None:
    key_dir = vault.default_key_dir(database)
    settings_file = database.parent / settings.FILE_NAME
    for path in (database, key_dir, key_dir / vault.KEY_FILE, settings_file):
        if path.is_symlink() or path.is_junction():
            raise archive.ArchiveError(
                f"{path.name} is a link. A backup only reads the instance's own files."
            )
    parts = (database, key_dir / vault.KEY_FILE, settings_file)
    if sum(path.stat().st_size for path in parts if path.is_file()) > archive.MAX_CONTENT:
        raise archive.TooLarge
    with credentials.session(database, report.dry_run) as db:
        state = vault.survey(db, key_dir)
        if problem := credentials.blocked(state, key_dir):
            message = f"{problem.message} {_NOTHING}"
            report.items.append(Item("credentials", "failed", message, problem.fix))
            return
        content = _image(db)
        keyring = vault.export_keyring(key_dir)
    stored_settings = settings_file.read_bytes() if settings_file.exists() else None
    if report.dry_run:
        archive.check(content, keyring, stored_settings)
        _notes(state, environ, report)
        report.items.append(Item("backup", "planned", f"Write an encrypted backup to {target}."))
        return
    contents = _write(target, content, keyring, stored_settings, password, report)
    _notes(state, environ, report)
    report.items += describe(contents, report.data_dir)


def _made(report: Report) -> bool:
    """Whether the backup has its name already."""
    return any(item.status == "created" for item in report.items)


def _image(db: sqlite3.Connection) -> bytes:
    """The database file as this connection sees it, without its journal or write-ahead log."""
    content = db.serialize()
    if content[18:20] == b"\x02\x02":
        # Marked as using a write-ahead log. SQLite documents this change for opening it in memory.
        content = content[:18] + b"\x01\x01" + content[20:]
    return content


def _notes(state: vault.Protection, environ: Mapping[str, str], report: Report) -> None:
    report.notes.append(
        "The backup can only be opened with its password. Keep the password somewhere else than the file."
    )
    if state.plain or state.residue:
        report.notes.append(
            "This instance still holds credentials as they were entered. In the backup only the password "
            f"protects them. Encrypt them with {command('secrets migrate', report.data_dir)}"
        )
    if state.retired:
        report.notes.append(
            "An earlier key change is not finished. A backup holds the earlier keys too, so it can be used "
            f"all the same. Finish the change with {command('secrets rotate', report.data_dir)}"
        )
    if used := [item.variable for item in settings.SETTINGS.values() if item.variable in environ]:
        report.notes.append(f"Set in the environment and not in the backup: {', '.join(used)}.")


def describe(contents: archive.Contents, data_dir: Path) -> list[Item]:
    count = f"{contents.sealed + contents.plain} stored credential(s) can be read"
    kept = f", {contents.plain} of them not encrypted by the instance." if contents.plain else "."
    items = [Item("credentials", "ok", count + kept)]
    if contents.settings is None:
        return [*items, Item("settings", "ok", "There was no settings file, so the defaults apply.")]
    try:
        settings.parse(data_dir / settings.FILE_NAME, contents.settings)
    except settings.SettingsError as error:
        # Kept as it is: paths and time zones can be right on one computer and wrong on another.
        message = f"The backup holds the settings, but they do not work on this computer: {error}"
        # Setup reads the file before it changes it, so it cannot repair one it cannot read.
        fix = f"Correct {settings.FILE_NAME} in the restored directory by hand before Pebbo uses it."
        if error.unusable:
            # A value Pebbo does not accept is different: setup replaces or removes the one it is given.
            fix = (
                "In the restored directory, store a value Pebbo accepts with pebbo setup --set NAME=VALUE "
                f"or remove the setting with --unset NAME. Or correct {settings.FILE_NAME} there by hand."
            )
        return [*items, Item("settings", "warning", message, fix)]
    return [*items, Item("settings", "ok", "The settings can be used on this computer.")]


def _problem(error: BaseException, database: Path, report: Report) -> Item | None:
    """Why there is no backup, or why nobody can tell, or ``None`` for an error that nobody expected."""
    if isinstance(error, _Unclear):
        message = (
            f"The backup was written and checked, but the drive did not confirm its name ({error.cause}). It "
            f"may be found as {error.target} or as {error.unfinished}. Keep both. Nothing was removed."
        )
        fix = "When the drive can be read again, check both paths with the backup verify commands below."
        report.next += [
            command(f"backup verify {shell_path(path)}", report.data_dir)
            for path in (error.target, error.unfinished)
        ]
        return Item("backup", "failed", message, fix)
    if isinstance(error, FileExistsError):
        message = f"Another file took the name in the meantime. It was not changed. {_NOTHING}"
        return Item("backup", "failed", message, "Run the command again with another name.")
    if isinstance(error, archive.DamagedDatabase):
        return Item("database", "failed", f"{error} {_NOTHING}", command("doctor", report.data_dir))
    if isinstance(error, archive.ArchiveError | vault.VaultError):
        return Item("backup", "failed", f"{error} {_NOTHING}")
    if isinstance(error, sqlite3.Error):
        return _database_problem(error, database, report)
    if isinstance(error, OSError):
        message = f"A file could not be read or written ({type(error).__name__}). {_NOTHING}"
        return Item("backup", "failed", message)
    if isinstance(error, KeyboardInterrupt | EOFError):
        return Item("stopped", "failed", f"The command was stopped. {_NOTHING}")
    return None


def _database_problem(error: sqlite3.Error, database: Path, report: Report) -> Item:
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    if vault.was_interrupted(error):
        message, fix = credentials.interrupted(database)
    elif code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        message = "Another program kept the database locked for too long."
        fix = "Stop Pebbo and run the command again."
    else:
        message, fix = "The database cannot be read.", command("doctor", report.data_dir)
    return Item("database", "failed", f"{message} {_NOTHING}", fix)


def _target(file: Path, data_dir: Path) -> Path:
    """Where the backup goes: a new file in a directory that exists, outside the data directory."""
    try:
        file = file.expanduser().absolute()
        target = file.parent.resolve(strict=True) / file.name
        usable = bool(file.name) and target.parent.is_dir()
    except (OSError, RuntimeError):
        usable = False
    # On Windows a colon in a name would write into a hidden part of another file.
    if not usable or (sys.platform == "win32" and ":" in target.name):
        raise SetupError("Give a file name in a directory that exists.")
    if target.is_relative_to(data_dir):
        raise SetupError("Choose a place outside the data directory, so the backup is not lost with it.")
    if os.path.lexists(target):
        raise SetupError("The backup file exists already. It is never replaced, choose another name.")
    return target


def read_password(file: Path | None, *, new: bool) -> str:
    """The password from a file or typed in, never from an argument or a variable."""
    if file is not None:
        try:
            lines = file.expanduser().read_text(encoding="utf-8-sig").splitlines()
        except UnicodeDecodeError:
            raise SetupError("The password file is not plain UTF-8 text.") from None
        except OSError as error:
            raise SetupError(f"The password file cannot be read ({type(error).__name__}).") from None
        if len(lines) != 1:
            raise SetupError("The password file must contain the password as its only line.")
        password = lines[0]
    elif not at_terminal(sys.stdin):
        raise SetupError("Run this command in a terminal to type the password, or use --password-file.")
    else:
        password = getpass.getpass("Password for the new backup: " if new else "Password of the backup: ")
    if new:
        try:
            archive.check_password(password)
        except archive.ArchiveError as error:
            raise SetupError(str(error)) from None
        if file is None and getpass.getpass("Repeat the password: ") != password:
            raise SetupError("The two passwords are not the same.")
    return password


def at_terminal(stream: TextIO | None) -> bool:
    """Whether a password can be typed or a private review shown on this stream."""
    if stream is None or not stream.isatty():
        return False
    if sys.platform != "win32":
        return True
    # Windows calls every character device a terminal, also NUL. Only a console has a mode.
    import msvcrt
    from ctypes import wintypes

    read = ctypes.WinDLL("kernel32").GetConsoleMode
    read.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    return bool(read(msvcrt.get_osfhandle(stream.fileno()), ctypes.byref(wintypes.DWORD())))


def _write(
    target: Path,
    database: bytes,
    keyring: bytes | None,
    stored_settings: bytes | None,
    password: str,
    report: Report,
) -> archive.Contents:
    """Write the backup completely or not at all, and return what is in the file on the disk.

    The report says that the backup was created once the disk confirmed its name, whatever happens then.
    """
    done = Item("backup", "created", f"Wrote {target} and checked it with the password.")
    document = archive.pack(database, keyring, stored_settings, password)
    # Readable for this user only where the file system knows access rights. A process that is
    # killed leaves this file behind. It is encrypted, and it does not stand in the way of a new try.
    handle, name = tempfile.mkstemp(
        prefix=f"{target.name}-", suffix=credentials.UNFINISHED, dir=target.parent
    )
    unfinished = Path(name)
    naming, first_name = False, True
    try:
        with os.fdopen(handle, "wb") as output:
            output.write(document)
            output.flush()
            os.fsync(output.fileno())
        contents = archive.read(unfinished, password)
        if (contents.database, contents.keyring, contents.settings) != (database, keyring, stored_settings):
            raise archive.Damaged
        naming = True
        first_name = _give_name(unfinished, target)
        vault.sync_directory(target.parent)
        # The disk has confirmed the name. Only now the backup counts, and only now its first name goes.
        report.items.append(done)
        if first_name:
            unfinished.unlink(missing_ok=True)
    except BaseException as error:
        made = done in report.items
        unnamed = not naming or (first_name and _surely_unnamed(unfinished, target, document))
        if not made and not unnamed:
            # Not tried again: Linux reports a failed write once, and then says that all is well.
            raise _Unclear(target, unfinished, error) from None
        # Only ever the backup's own unfinished file, never the target. After a rename there is none, and
        # a file with that name belongs to someone else.
        if first_name and not _removed(unfinished):
            message = f"Not finished and no backup, delete it: {unfinished}"
            if made:
                message = f"The same backup still has a second name, which is not needed: {unfinished}"
            report.items.append(Item("unfinished", "warning" if made else "failed", message))
        raise
    return contents


def _give_name(unfinished: Path, target: Path) -> bool:
    """Give the finished file its name in one step, which fails if anything has that name.

    Returns whether the file still has its first name as well.
    """
    if sys.platform == "win32":
        rename_new(unfinished, target)
        return False
    return _link(unfinished, target)


def _link(unfinished: Path, target: Path) -> bool:
    try:
        os.link(unfinished, target)
    except OSError as error:
        if error.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS):
            raise
        _rename_without_links(unfinished, target)
        return False
    return True


def _renameat2() -> Callable[..., int] | None:
    """The function of the C library that can rename without replacing. Only Linux has it."""
    libc = ctypes.CDLL(None, use_errno=True) if sys.platform == "linux" else None
    return getattr(libc, "renameat2", None)


def rename_new(unfinished: Path, target: Path) -> None:
    """Publish a directory or a file without hard links. Never replace even an empty directory."""
    if sys.platform == "win32":
        os.rename(unfinished, target)
        return
    _rename_without_links(unfinished, target)


def _rename_without_links(unfinished: Path, target: Path) -> None:
    """Linux can rename without replacing, even on drives without hard links."""
    rename = _renameat2()
    code = errno.ENOSYS
    if rename is not None:
        current_directory, no_replace = -100, 1
        source, goal = os.fsencode(unfinished), os.fsencode(target)
        if rename(current_directory, source, current_directory, goal, no_replace) == 0:
            return
        code = ctypes.get_errno()
    if code in (errno.EINVAL, errno.ENOSYS):
        raise archive.ArchiveError(
            "This place cannot protect existing files. Choose another drive or folder."
        )
    raise OSError(code, os.strerror(code))


class _Unclear(Exception):
    """The disk did not confirm that the backup has its name. Nothing may be deleted or claimed."""

    def __init__(self, target: Path, unfinished: Path, cause: BaseException) -> None:
        super().__init__()
        self.target, self.unfinished, self.cause = target, unfinished, type(cause).__name__


def _surely_unnamed(unfinished: Path, target: Path, document: bytes) -> bool:
    """Whether the backup certainly did not get its name, so that its unfinished file can go.

    That file must still be there, have no second name, and the target must not hold the backup: some
    network drives do not count names. A drive that is gone looks like one without files, so a missing
    file or an error proves nothing.
    """
    try:
        if unfinished.lstat().st_nlink > 1:
            return False
        with contextlib.suppress(FileNotFoundError):
            found = target.lstat()
            alike = stat.S_ISREG(found.st_mode) and found.st_size == len(document)
            return not (alike and target.read_bytes() == document)
        return True
    except (Exception, KeyboardInterrupt):
        return False


def _removed(path: Path) -> bool:
    try:
        path.unlink(missing_ok=True)
    except (OSError, KeyboardInterrupt):
        return False
    return True
