"""The encrypted backup file of an instance: how it is written and how it is read.

A backup holds the database, the keyring that opens the credentials in it, and ``settings.json``.
Nothing else: no models, no earlier copies, no other file of the data directory.

The file is text with four lines (decision 117, documented in ``docs/backup.md``)::

    pebbo-backup-1
    <salt: 16 random bytes, URL-safe Base64>
    <SHA-256 of the salt line and the token line without line ends, hexadecimal>
    <Fernet token>

The Fernet key is derived from the password with Argon2id. Both come from the ``cryptography``
library. Nothing here designs cryptography, and version 1 has fixed parameters, so a file can
neither weaken them nor make the reader use up the memory. The checksum protects nothing: it only
tells a damaged file from a wrong password. What protects the content is the token.

Inside the token is a ZIP archive with the members of :data:`MEMBERS`. It is only read in memory
and only by these names, so no name in it can reach a path.

:func:`read` is the interface for restoring. It returns only content that is complete and fits
together. It writes nothing, and nothing here starts an instance.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import os
import sqlite3
import time
import unicodedata
import zipfile
import zlib
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

from pebbo import __version__, vault

MAGIC = b"pebbo-backup-"
VERSION = b"1"
# Argon2id as in the second choice of RFC 9106 (3 passes, 4 lanes), with 256 MiB instead of 64.
ITERATIONS, LANES, MEMORY_KIB = 3, 4, 256 * 1024
SALT_BYTES = 16
MIN_PASSWORD = 12

MANIFEST, DATABASE, KEYRING, SETTINGS = "manifest.json", "pebbo.sqlite3", "keyring.json", "settings.json"
MEMBERS = frozenset({MANIFEST, DATABASE, KEYRING, SETTINGS})
# Everything is handled in memory, so nothing unencrypted reaches a disk. This keeps that possible.
MAX_CONTENT = 256 * 1024 * 1024
MAX_FILE = 2 * MAX_CONTENT
# The year 3000 in seconds, the last moment every system can turn into a date.
MAX_TIME = 32_503_680_000


class ArchiveError(Exception):
    """A backup cannot be made or read. The message is safe to show and to share."""


class Unsupported(ArchiveError):
    def __init__(self) -> None:
        super().__init__("This backup was made by a newer Pebbo. Update Pebbo first.")


class Damaged(ArchiveError):
    def __init__(self) -> None:
        super().__init__("The backup is damaged or incomplete.")


class TooLarge(ArchiveError):
    def __init__(self) -> None:
        super().__init__(f"The instance is larger than {MAX_CONTENT >> 20} MiB, too large for a backup.")


class DamagedDatabase(ArchiveError):
    """The database of the instance itself, before it is in any backup."""

    def __init__(self) -> None:
        super().__init__("The database of this instance is damaged or is not Pebbo's.")


class WrongPassword(ArchiveError):
    def __init__(self) -> None:
        super().__init__("The password does not open this backup.")


@dataclass(frozen=True)
class Contents:
    """What a backup holds, checked. All of it is as secret as the instance itself."""

    database: bytes = field(repr=False)
    # None if the instance had no key, which is only possible without an encrypted credential.
    keyring: bytes | None = field(repr=False)
    # As the owner left it, also with entries this Pebbo does not know. None if there was no file.
    settings: bytes | None = field(repr=False)
    pebbo: str
    created_at: float
    # Stored credentials that are encrypted with the keyring, and those from before encryption.
    sealed: int
    plain: int


def pack(database: bytes, keyring: bytes | None, settings: bytes | None, password: str) -> bytes:
    """The backup file for an instance's parts.

    Raises:
        ArchiveError: The password cannot be used, or see :func:`check`.
        VaultError: See :func:`check`.
    """
    check_password(password)
    present = check(database, keyring, settings)
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as inner:
        for name, content in present.items():
            inner.writestr(name, content)
    salt = os.urandom(SALT_BYTES)
    token = Fernet(_key(password, salt)).encrypt(packed.getvalue())
    encoded = base64.urlsafe_b64encode(salt)
    return b"\n".join((MAGIC + VERSION, encoded, _checksum(encoded, token), token, b""))


def check(database: bytes, keyring: bytes | None, settings: bytes | None) -> dict[str, bytes]:
    """Whether a backup of these parts could be read again. Returns its members. Writes nothing.

    Raises:
        ArchiveError: The clock is so wrong that the backup could not say when it was made.
        TooLarge: The parts are too large together.
        DamagedDatabase: The database is damaged.
        VaultError: A stored credential cannot be opened with the keyring.
    """
    now = time.time()
    if not 0 <= now < MAX_TIME:
        raise ArchiveError("The clock of this computer shows an impossible date. Set it first.")
    manifest = json.dumps({"pebbo": __version__, "created_at": now}).encode()
    parts = {MANIFEST: manifest, DATABASE: database, KEYRING: keyring, SETTINGS: settings}
    present = {name: content for name, content in parts.items() if content is not None}
    if sum(map(len, present.values())) > MAX_CONTENT:
        raise TooLarge
    _credentials(database, keyring)
    return present


def unpack(document: bytes, password: str) -> Contents:
    """Open and check a backup file. Works in memory only.

    Raises:
        ArchiveError: See :class:`Unsupported`, :class:`Damaged` and :class:`WrongPassword`. Also if
            the password is no text.
        VaultError: The backup is genuine, but a credential in it cannot be opened with its keyring.
    """
    lines = document.split(b"\n", 5)  # One part more than a backup has, however many lines a file has.
    if not lines[0].startswith(MAGIC):
        raise ArchiveError("This file is not a Pebbo backup.")
    if lines[0] != MAGIC + VERSION:
        raise Unsupported if lines[0][len(MAGIC) :].isdigit() else Damaged
    if len(lines) != 5 or lines[4] or lines[2] != _checksum(lines[1], lines[3]):
        raise Damaged
    try:
        salt = base64.b64decode(lines[1], altchars=b"-_", validate=True)
        if len(salt) != SALT_BYTES:
            raise Damaged
        packed = Fernet(_key(password, salt)).decrypt(lines[3])
    except binascii.Error:
        raise Damaged from None
    except InvalidToken:
        raise WrongPassword from None
    return _contents(_members(packed))


def read(path: Path, password: str) -> Contents:
    """Open and check the backup file at ``path``. Changes nothing, there or anywhere else.

    Raises:
        ArchiveError: The file is no backup, is damaged, is from a newer Pebbo or needs another password.
        VaultError: A credential in the backup cannot be opened with the keyring in it.
        OSError: The file cannot be read.
    """
    if not path.is_file():
        raise ArchiveError("There is no backup file at this path.")
    with path.open("rb") as file:
        document = file.read(MAX_FILE + 1)
    if len(document) > MAX_FILE:
        raise ArchiveError("This file is too large for a Pebbo backup.")
    return unpack(document, password)


def check_password(password: str) -> None:
    """Refuse a password for a new backup that protects too little or could not be typed again."""
    if not password.isprintable():
        raise ArchiveError(
            "The password contains a character that is not visible, such as an arrow key or a special "
            "space. Use letters, digits, punctuation and ordinary spaces."
        )
    if len(_normalised(password)) < MIN_PASSWORD:
        raise ArchiveError(f"The password must have at least {MIN_PASSWORD} characters.")


def open_database(content: bytes) -> sqlite3.Connection:
    """A database from its bytes, in memory. Nothing done with it reaches a file."""
    db = sqlite3.connect(":memory:")
    try:
        db.deserialize(content)
    except BaseException:
        db.close()
        raise
    return db


def _normalised(password: str) -> str:
    # The same password can arrive as different characters from another keyboard or system.
    return unicodedata.normalize("NFC", password)


def _key(password: str, salt: bytes) -> bytes:
    derived = Argon2id(salt=salt, length=32, iterations=ITERATIONS, lanes=LANES, memory_cost=MEMORY_KIB)
    try:
        text = _normalised(password).encode("utf-8")
    except UnicodeEncodeError:
        raise ArchiveError("The password contains a character that is no text. Type it again.") from None
    return base64.urlsafe_b64encode(derived.derive(text))


def _checksum(salt: bytes, token: bytes) -> bytes:
    return hashlib.sha256(salt + token).hexdigest().encode("ascii")


def _members(packed: bytes) -> dict[str, bytes]:
    try:
        with zipfile.ZipFile(io.BytesIO(packed)) as inner:
            entries = inner.infolist()
            names = [entry.filename for entry in entries]
            if len(set(names)) != len(names) or sum(entry.file_size for entry in entries) > MAX_CONTENT:
                raise Damaged
            if not MEMBERS.issuperset(names):
                raise Unsupported  # Never skip a part silently that a restore would then miss.
            return {name: inner.read(name) for name in names}
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError):
        raise Damaged from None


def _contents(parts: dict[str, bytes]) -> Contents:
    """Check that the parts are complete and belong together."""
    try:
        manifest = json.loads(parts[MANIFEST])
        pebbo, created_at = manifest["pebbo"], float(manifest["created_at"])
        # Both are shown. A comparison with a time that is no number is false.
        if not (pebbo.isprintable() and len(pebbo) <= 40 and 0 <= created_at < MAX_TIME):
            raise Damaged
        database, keyring = parts[DATABASE], parts.get(KEYRING)
        sealed, plain = _credentials(database, keyring)
    except (
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        OverflowError,
        RecursionError,
        DamagedDatabase,
    ):
        raise Damaged from None
    return Contents(database, keyring, parts.get(SETTINGS), pebbo, created_at, sealed=sealed, plain=plain)


def _credentials(database: bytes, document: bytes | None) -> tuple[int, int]:
    """How many credentials are stored encrypted and unencrypted, after checking that all can be read."""
    keyring = vault.Keyring.parse(document) if document is not None else None
    sealed = plain = 0
    try:
        with closing(open_database(database)) as db:
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok" or not vault.has_table(db, "people"):
                raise DamagedDatabase
            for _table, _column, _row, stored in vault.stored_secrets(db):
                vault.open_value(stored, keyring)
                sealed += vault.is_sealed(stored)
                plain += not vault.is_sealed(stored)
    except sqlite3.Error:
        raise DamagedDatabase from None
    return sealed, plain
