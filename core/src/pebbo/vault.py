"""Encryption at rest for the credentials an instance must be able to use again.

Access tokens of integrations, private calendar addresses, the token for calling another
instance and each person's key for a provider are stored encrypted (decisions 109 and 166).
Tokens that are only checked, such as a phone's, stay hashes and never come here.

- Values are encrypted and authenticated with Fernet from the ``cryptography`` library. Nothing
  here designs cryptography: this module only decides which key a value gets and where keys live.
- Each instance has its own keys in ``keys/keyring.json`` in its data directory, next to but
  outside the database. The directory is created for the instance's user only.
- A stored value says which key sealed it. A missing, wrong or damaged key never yields a value
  and never gets replaced: reading reports the value as locked, and storing is refused as long as
  it could strand what is already stored.
- Values from before this existed stay as they are until ``pebbo secrets migrate`` encrypts them
  after a backup (``pebbo.setup.credentials``). Until then such an instance keeps working as before.
- Whoever stores a secret, encrypts earlier ones or changes the key first takes the write lock of
  the database and reads the key file under it (:meth:`Vault.writing`). The key file only ever
  changes under that lock, so two processes never work with different versions of it.

For backups (:func:`export_keyring`, :func:`install_keyring`, :func:`inspect`): a database is only
complete together with its keyring.

Messages of :class:`VaultError` are safe to show and to share. No function here logs, prints or
puts a secret or a key into an error.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import sqlite3
import stat
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from pebbo import files

KEY_DIR = "keys"
KEY_FILE = "keyring.json"
VERSION = 1
# A sealed value is "sealed-v1:<key id>:<Fernet token>". Anything else is a value from before.
PREFIX = "sealed-v1:"

# Every column with a secret the core must read back. The tables belong to different modules and
# may not exist yet. A new secret column must be added here, so migration, rotation and the
# checks cover it.
SECRET_COLUMNS = (
    ("mcp_servers", "token"),
    ("calendar_sources", "url"),
    ("peers", "outgoing_token"),
    ("provider_consents", "key"),
    ("relay", "key"),
)
# This empty table exists from the moment earlier values are encrypted until the database file was
# rewritten without the places that held them (``pebbo secrets migrate``).
RESIDUE_TABLE = "credentials_cleanup_pending"
# The same for the tokens of Pebbo bodies, which earlier versions stored as they were issued. The next
# start of the core rewrites the file.
BODY_TOKENS_TABLE = "body_tokens_cleanup_pending"
CLEANUP_TABLES = (RESIDUE_TABLE, BODY_TOKENS_TABLE)

# What the control centre says when a secret cannot be stored. Its texts are German.
NOT_STORED = "Zugangsdaten können gerade nicht sicher gespeichert werden. «pebbo doctor» sagt, was fehlt."

_KEY_ID = re.compile(r"[0-9a-f]{16}")

# Seals one secret for storing. Handed out by :meth:`Vault.writing`.
Seal = Callable[[str], str]


class VaultError(Exception):
    """Credentials cannot be stored or read. The message is safe to show and to share."""


class KeyMissing(VaultError):
    def __init__(self) -> None:
        super().__init__("The key for the stored credentials is missing.")


class KeyDamaged(VaultError):
    def __init__(self) -> None:
        super().__init__("The key file for the stored credentials cannot be read.")


class WrongKey(VaultError):
    def __init__(self) -> None:
        super().__init__("Stored credentials were encrypted with a key this instance does not have.")


class DamagedValue(VaultError):
    def __init__(self) -> None:
        super().__init__("A stored credential is damaged or was encrypted with another key.")


@dataclass(frozen=True)
class _Key:
    id: str
    created_at: float
    secret: str = field(repr=False)


@dataclass(frozen=True)
class Keyring:
    """The keys of one instance. The first seals new values, the others only open older ones."""

    keys: tuple[_Key, ...] = field(repr=False)

    @classmethod
    def generate(cls) -> Keyring:
        return cls((_new_key(),))

    @classmethod
    def parse(cls, document: bytes) -> Keyring:
        """Read a keyring file.

        Raises:
            KeyDamaged: It is not a complete keyring of a version this Pebbo knows.
        """
        try:
            content = json.loads(document.decode("utf-8"))
            if content["version"] != VERSION or not content["keys"]:
                raise ValueError
            keys = tuple(
                _Key(str(key["id"]), float(key["created_at"]), str(key["key"])) for key in content["keys"]
            )
            for key in keys:
                if not _KEY_ID.fullmatch(key.id):
                    raise ValueError
                Fernet(key.secret)
            if len({key.id for key in keys}) != len(keys):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError):
            raise KeyDamaged from None
        return cls(keys)

    def document(self) -> bytes:
        keys = [{"id": key.id, "created_at": key.created_at, "key": key.secret} for key in self.keys]
        return (json.dumps({"version": VERSION, "keys": keys}, indent=2) + "\n").encode("utf-8")

    @property
    def primary(self) -> str:
        return self.keys[0].id

    @property
    def ids(self) -> frozenset[str]:
        return frozenset(key.id for key in self.keys)

    def with_new_key(self) -> Keyring:
        """This keyring with a fresh first key. The earlier keys stay, so older values and
        backups of the database can still be read."""
        return Keyring((_new_key(), *self.keys))

    def seal(self, value: str) -> str:
        key = self.keys[0]
        return f"{PREFIX}{key.id}:{Fernet(key.secret).encrypt(value.encode('utf-8')).decode('ascii')}"

    def open(self, stored: str) -> str:
        """Decrypt a sealed value.

        Raises:
            WrongKey: The key that sealed it is not in this keyring.
            DamagedValue: The value was changed, cut off or sealed with another key of that name.
        """
        wanted, _, token = stored[len(PREFIX) :].partition(":")
        key = next((key for key in self.keys if key.id == wanted), None)
        if key is None:
            raise WrongKey
        try:
            return Fernet(key.secret).decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidToken, UnicodeError):
            raise DamagedValue from None


def _new_key() -> _Key:
    return _Key(secrets.token_hex(8), time.time(), Fernet.generate_key().decode("ascii"))


def is_sealed(stored: str) -> bool:
    return stored.startswith(PREFIX)


def sealed_with(stored: str) -> str:
    """The id of the key that sealed a value."""
    return stored[len(PREFIX) :].partition(":")[0]


def open_value(stored: str, keyring: Keyring | None) -> str:
    """A stored value as the core uses it. A value from before encryption is returned as it is.

    Raises:
        VaultError: The value is sealed and cannot be opened.
    """
    if not is_sealed(stored):
        return stored
    if keyring is None:
        raise KeyMissing
    return keyring.open(stored)


def read_value(stored: str, keyring: Keyring | None) -> tuple[str, bool]:
    """A stored value and whether it is locked. A locked value is returned as an empty text."""
    try:
        return open_value(stored, keyring), False
    except VaultError:
        return "", True


# Key files --------------------------------------------------------------------


def default_key_dir(database: Path) -> Path:
    return database.parent / KEY_DIR


def load_keyring(key_dir: Path) -> Keyring | None:
    """The instance's keyring, or ``None`` if it has none yet. Changes nothing.

    Raises:
        KeyDamaged: There is a key file, but it cannot be used.
    """
    try:
        document = (key_dir / KEY_FILE).read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        raise KeyDamaged from None
    return Keyring.parse(document)


def create_keyring(key_dir: Path, wait: files.FileWait | None = None) -> Keyring:
    """Give an instance its first key, unless another process just did. Never replaces a file."""
    return _write_new(key_dir, Keyring.generate(), wait)


def export_keyring(key_dir: Path) -> bytes | None:
    """The keyring as a backup must keep it, checked, or ``None`` if the instance has none yet.

    The result opens every stored credential, so it may only go into an encrypted backup.
    """
    keyring = load_keyring(key_dir)
    return keyring.document() if keyring else None


def install_keyring(key_dir: Path, document: bytes) -> bool:
    """Put a keyring from a backup into a data directory, readable for this user only.

    Return true only if this call created the file. An identical one belongs to its original writer.

    Raises:
        KeyDamaged: The document is not a keyring.
        VaultError: The directory already has a different keyring. It is never replaced.
    """
    wanted = Keyring.parse(document)
    placed = _write_new(key_dir, wanted)
    if placed != wanted:
        raise VaultError("This data directory already has a different key. It was not replaced.")
    return placed is wanted


def replace_keyring(key_dir: Path, keyring: Keyring) -> None:
    """Swap the key file for a newer version of itself in one step. For key rotation only.

    Call it only while holding the write lock of the instance's database, with a keyring that was
    read under that lock. Otherwise two changes at the same time can lose a key.
    """
    target = key_dir / KEY_FILE
    temporary = _temporary(key_dir, keyring)
    try:
        files.replace(temporary, target)
        sync_directory(key_dir)
    except OSError:
        raise _cleaned(VaultError("The new key could not be saved."), temporary) from None
    except BaseException:  # Stopped, for example while it waits.
        _discard(temporary)
        raise


def _discard(path: Path) -> bool:
    """Remove one of this module's own unfinished files. Returns whether it is gone."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return False
    return True


def _cleaned(error: VaultError, temporary: Path) -> VaultError:
    """The error of a step that failed, after removing the file it began.

    A program that has the file open often keeps it from being removed as well. Then the error names it.
    """
    if not _discard(temporary):
        error.args = (f"{error} {_left(temporary)}",)
    return error


def _left(temporary: Path) -> str:
    return (
        f"A file with a key could not be removed: {temporary.parent.name}/{temporary.name} in the data "
        "directory. Delete it once no other program has it open."
    )


def _temporary(key_dir: Path, keyring: Keyring) -> Path:
    private_directory(key_dir)
    try:
        handle, name = tempfile.mkstemp(prefix=".keyring-", dir=key_dir)  # Readable for its owner only.
        with os.fdopen(handle, "wb") as file:
            file.write(keyring.document())
            file.flush()
            os.fsync(file.fileno())
    except OSError:
        raise VaultError("The key could not be saved in the data directory.") from None
    return Path(name)


def _write_new(key_dir: Path, keyring: Keyring, wait: files.FileWait | None = None) -> Keyring:
    """Create the key file completely or not at all. Returns the keyring that is in place then.

    Raises:
        VaultError: The key file could not be created or read. Or it is in place, and only the file
            it was written to is left. The error names that file.
    """
    temporary = _temporary(key_dir, keyring)
    target = key_dir / KEY_FILE
    existing = None
    try:
        files.give_name(temporary, target, wait)
    except FileExistsError:
        try:
            existing = load_keyring(key_dir)
        except VaultError as error:
            raise _cleaned(error, temporary) from None
        if existing is None:
            raise _cleaned(KeyDamaged(), temporary) from None
    except OSError:
        unsaved = VaultError("The key could not be saved in the data directory.")
        raise _cleaned(unsaved, temporary) from None
    except BaseException:  # Stopped, for example while it waits.
        _discard(temporary)
        raise
    if not _discard(temporary):
        raise VaultError(f"A key is in place, and the next attempt uses it. {_left(temporary)}")
    if existing is not None:
        return existing
    try:
        sync_directory(key_dir)
    except OSError:
        raise VaultError("The key could not be saved in the data directory.") from None
    return keyring


def private_directory(path: Path) -> None:
    """Create a directory that only this user and the system's administrators can use.

    An existing directory stays as it is. ``pebbo doctor`` reports one that others can read.
    """
    if path.is_dir():
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileExistsError):
            new_private_directory(path)
        sync_directory(path.parent)
    except OSError:
        raise VaultError("A private directory could not be created in the data directory.") from None


def new_private_directory(path: Path) -> None:
    """Create a directory for this user only, or fail if anything has that name, also a link.

    Raises:
        FileExistsError: The name is taken. Nothing was changed.
        OSError: The directory could not be created.
    """
    if sys.platform == "win32":
        _create_private_directory(path)
    else:
        os.mkdir(path, 0o700)


def is_private_directory(path: Path) -> bool:
    """Whether the file system really keeps a directory made by :func:`new_private_directory` private.

    Some know no access rights, such as FAT on a USB drive, and accept the request without a word.
    """
    if sys.platform == "win32":
        # "P": nothing is taken over from above. A file system without rights has no list at all.
        return _access_list(path).startswith("D:P") and not others_have_access(path)
    found = path.lstat()
    return stat.S_ISDIR(found.st_mode) and found.st_uid == os.geteuid() and not others_have_access(path)


def sync_directory(path: Path) -> None:
    """Make a new or renamed file in a directory survive a power failure.

    Windows offers no way to do that for a directory, so there this does nothing.

    Raises:
        OSError: The directory could not be written to the disk.
    """
    if sys.platform == "win32":
        return
    handle = os.open(path, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def read_only(database: Path) -> sqlite3.Connection:
    """Open a database without being able to change or create it. The path may be relative.

    If a process died while it was writing to the database, reading fails until a connection that
    may write has undone the unfinished change, see :func:`was_interrupted`.
    """
    return sqlite3.connect(f"{database.absolute().as_uri()}?mode=ro", uri=True)


def was_interrupted(error: sqlite3.Error) -> bool:
    """Whether reading failed only because an earlier change to the database was cut off.

    SQLite then finds the journal of that change next to the database. The first connection that may
    write uses it to restore the state from before. Without the journal the database is damaged.
    """
    code = getattr(error, "sqlite_errorcode", None)
    return code in (sqlite3.SQLITE_READONLY_ROLLBACK, sqlite3.SQLITE_READONLY_RECOVERY)


def others_have_access(path: Path) -> bool:
    """Whether the access rights of a file or directory let other users of this computer read it.

    On Linux these are the rights for the group and for everyone. On Windows these are the groups
    that stand for many accounts, such as Everyone and Users. Access that was given to one other
    named account, or through a list of extended rights on Linux, is not recognised.
    """
    if sys.platform == "win32":
        return bool(_BROAD_ACCESS.search(_access_list(path)))
    return bool(stat.S_IMODE(path.stat().st_mode) & 0o077)


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    # The access list Python itself applies for os.mkdir(mode=0o700) since 3.12.4: the system,
    # administrators and the owner, inherited by the files inside, nothing from the parent.
    _PRIVATE_ACCESS = "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)"
    # Allow entries for everyone, authenticated, ordinary, interactive, network, anonymous,
    # guest and domain users.
    _BROAD_ACCESS = re.compile(r"\(A;[^;)]*;[^;)]*;[^;)]*;[^;)]*;(WD|AU|BU|IU|NU|AN|BG|LG|DU|DG)\)")
    _SDDL_REVISION = 1
    _SE_FILE_OBJECT = 1
    _DACL = 4

    class _SecurityAttributes(ctypes.Structure):
        _fields_ = (
            ("length", wintypes.DWORD),
            ("descriptor", wintypes.LPVOID),
            ("inherit_handle", wintypes.BOOL),
        )

    def _free(pointer: Any) -> None:
        free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
        free.argtypes = (wintypes.HLOCAL,)
        free.restype = wintypes.HLOCAL
        free(pointer)

    def _create_private_directory(path: Path) -> None:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        convert = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
        convert.argtypes = (
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.LPVOID),
            wintypes.LPVOID,
        )
        convert.restype = wintypes.BOOL
        create = kernel32.CreateDirectoryW
        create.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(_SecurityAttributes))
        create.restype = wintypes.BOOL
        descriptor = wintypes.LPVOID()
        if not convert(_PRIVATE_ACCESS, _SDDL_REVISION, ctypes.byref(descriptor), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
            if not create(str(path), ctypes.byref(attributes)):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            _free(descriptor)

    def _access_list(path: Path) -> str:
        """Who may access a path, in Windows' own text form (SDDL)."""
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        read = advapi32.GetNamedSecurityInfoW
        read.argtypes = (
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.LPVOID,
            ctypes.POINTER(wintypes.LPVOID),
        )
        read.restype = wintypes.DWORD
        convert = advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW
        convert.argtypes = (
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.LPWSTR),
            wintypes.LPVOID,
        )
        convert.restype = wintypes.BOOL
        descriptor = wintypes.LPVOID()
        failed = read(str(path), _SE_FILE_OBJECT, _DACL, None, None, None, None, ctypes.byref(descriptor))
        if failed:
            raise ctypes.WinError(failed)
        try:
            text = wintypes.LPWSTR()
            if not convert(descriptor, _SDDL_REVISION, _DACL, ctypes.byref(text), None):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                return text.value or ""
            finally:
                _free(text)
        finally:
            _free(descriptor)


# The secrets in a database ----------------------------------------------------


def has_table(db: sqlite3.Connection, name: str) -> bool:
    known = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,))
    return known.fetchone() is not None


def stored_secrets(db: sqlite3.Connection) -> Iterator[tuple[str, str, int, str]]:
    """Every stored secret as (table, column, row id, stored value). Empty values are skipped."""
    for table, column in SECRET_COLUMNS:
        if not has_table(db, table):
            continue
        query = f"SELECT rowid, {column} FROM {table} WHERE {column} != '' ORDER BY rowid"  # noqa: S608
        for row_id, value in db.execute(query).fetchall():
            yield table, column, int(row_id), str(value)


@dataclass(frozen=True)
class Protection:
    """How the stored credentials of an instance are protected right now."""

    # "ready", "none" (no key yet) or "damaged".
    key: str
    # Stored without encryption, from before it existed.
    plain: int = 0
    # Sealed with the key for new values.
    current: int = 0
    # Sealed with an older key that is still in the keyring.
    retired: int = 0
    # Sealed, but no key opens them.
    locked: int = 0
    # The access rights let other users of this computer read the key (see ``others_have_access``).
    exposed: bool = False
    # Every value is encrypted, but parts of the database file that are no longer in use can still
    # hold values as they were entered: the migration did not get to rewrite the file.
    residue: bool = False

    @property
    def usable(self) -> bool:
        """Whether every stored credential can be read."""
        return self.key != "damaged" and not self.locked


def inspect(database: Path, key_dir: Path | None = None) -> Protection:
    """Check the credentials of an instance without changing anything.

    A backup uses it to verify that a database and a keyring belong together before they go live.
    The path of the database may be relative.

    Raises:
        sqlite3.Error: The database cannot be read, or not before an interrupted change to it was
            undone (:func:`was_interrupted`).
    """
    key_dir = key_dir or default_key_dir(database)
    if not database.exists():
        return survey(None, key_dir)
    with closing(read_only(database)) as db:
        return survey(db, key_dir)


def survey(db: sqlite3.Connection | None, key_dir: Path) -> Protection:
    """What :func:`inspect` reports, for a database that is already open. Changes nothing.

    While the connection holds the write lock of the database, the result stays true until the
    lock is released.
    """
    try:
        keyring, key = load_keyring(key_dir), "ready"
    except KeyDamaged:
        keyring, key = None, "damaged"
    if keyring is None and key == "ready":
        key = "none"
    counts = {"plain": 0, "current": 0, "retired": 0, "locked": 0}
    residue = False
    if db is not None:
        for _table, _column, _row, stored in stored_secrets(db):
            counts[_state(stored, keyring)] += 1
        residue = has_table(db, RESIDUE_TABLE)
    exposed = False
    with contextlib.suppress(OSError):
        exposed = any(others_have_access(path) for path in (key_dir, key_dir / KEY_FILE) if path.exists())
    return Protection(key, exposed=exposed, residue=residue, **counts)


def _state(stored: str, keyring: Keyring | None) -> str:
    if not is_sealed(stored):
        return "plain"
    try:
        open_value(stored, keyring)
    except VaultError:
        return "locked"
    return "current" if keyring and sealed_with(stored) == keyring.primary else "retired"


class Vault:
    """Seals and opens the secrets of one open instance database."""

    def __init__(self, key_dir: Path | None, db: sqlite3.Connection, lock: threading.Lock) -> None:
        """``key_dir`` is ``None`` for a database in memory, whose key lives in memory as well."""
        self._key_dir = key_dir
        self._db = db
        self._db_lock = lock
        self._keyring = Keyring.generate() if key_dir is None else None

    def _load(self) -> Keyring | None:
        if self._key_dir is not None:
            # Another process may have created or rotated the key since this one last looked.
            self._keyring = load_keyring(self._key_dir)
        return self._keyring

    def _for_writing(self) -> Keyring | None:
        """The keyring that seals a new value, or ``None`` while this instance stores values as before.

        Only inside :meth:`writing`: what it reads from the key file and from the database then
        stays true until the change is committed.
        """
        keyring = self._load()
        stored = [value for _table, _column, _row, value in stored_secrets(self._db)]
        sealed = {sealed_with(value) for value in stored if is_sealed(value)}
        if keyring is None:
            if sealed:
                raise KeyMissing
            if stored:
                return None  # Unencrypted values from before: encrypted together by an explicit migration.
            assert self._key_dir is not None  # noqa: S101 - a database in memory always has a keyring
            # Not a moment of waiting for a program that has the new file open: this holds the lock of
            # the store, which the event loop needs as well. The owner can store the value again.
            keyring = self._keyring = create_keyring(self._key_dir, files.FileWait(0))
        elif not sealed <= keyring.ids:
            # A new value under this key would be lost once the right key is back.
            raise WrongKey
        return keyring

    def _seal(self, value: str) -> str:
        if not value:
            return ""
        keyring = self._for_writing()
        if keyring is not None:
            return keyring.seal(value)
        if is_sealed(value):
            raise VaultError("This value cannot be stored before the stored credentials are encrypted.")
        return value

    @contextlib.contextmanager
    def writing(self) -> Iterator[Seal]:
        """One change to the database that may store secrets.

        Run the statements of the change inside the block, with the store's connection and without
        taking the store's lock again. The block gets the function that turns a secret into what
        is stored: an empty value stays empty, and it raises :class:`VaultError` if storing the
        value could strand it or values that are already stored. The change is committed when the
        block ends and undone completely if anything in it raises.

        The block holds the write lock of the database, and the key file is read under it. So a
        migration or a key change by another process happens completely before or completely
        after this change, and a value is never stored with a key or in a form that just went
        out of use. Keep the block short and do not wait for anything in it.

        Raises:
            sqlite3.OperationalError: Another process kept the database locked for too long.
        """
        with self._db_lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._seal
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise

    def ensure_writable(self) -> None:
        """Raise :class:`VaultError` now if a secret could not be stored. May create the first key."""
        with self.writing():
            self._for_writing()

    def open(self, stored: str) -> str:
        """A stored secret as the core uses it.

        Raises:
            VaultError: The value is sealed and cannot be opened. Nothing is changed.
        """
        if not is_sealed(stored):
            return stored
        keyring = self._keyring
        if keyring is None or sealed_with(stored) not in keyring.ids:
            keyring = self._load()
        return open_value(stored, keyring)

    def read(self, stored: str) -> tuple[str, bool]:
        """A stored secret and whether it is locked. A locked secret is returned as an empty text."""
        try:
            return self.open(stored), False
        except VaultError:
            return "", True
