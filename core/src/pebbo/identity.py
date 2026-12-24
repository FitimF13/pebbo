"""The identity of an instance for encrypted connections from its phones (decision 143).

Prepared and not in use: nothing in Pebbo listens with it, hands it out or reads it at start.

- **Anchor.** An instance has one self-signed certificate of its own, with a P-256 key. A phone that
  was paired with the instance trusts exactly this certificate, for this instance only, and
  recognises it by :attr:`Identity.fingerprint`. Nothing is added to a trust store of the system or
  of a browser.
- **Server certificates.** For the names and addresses it is reached under, the instance issues
  short-lived certificates below its anchor (:meth:`Identity.issue`), each with a new key that is
  never stored. They are renewed without anyone noticing: a phone keeps the anchor.
- **Standard TLS.** Certificates come from the ``cryptography`` library and connections from
  Python's ``ssl`` module, with TLS 1.3 and the usual check of chain, validity and name. Nothing
  here designs cryptography, and nothing replaces or relaxes that check.
- **One place, never from a backup.** The anchor and its key live in ``identity/`` of the data
  directory, for the instance's user only. The place is fixed: no setting, database entry or backup
  names it. A backup does not contain it, so an instance restored from one has no identity, and the
  identity of before does not come back with a copy.
- **Only the owner changes it.** Nothing creates or replaces an identity on its own, also not a
  missing or damaged one: :func:`load` reports it, and the instance stays without. A new identity
  needs :func:`request_change` and then :func:`confirm_change` with the code that only the request
  returned, for exactly the state the request saw. Every phone must be paired again after it.
- **One change at a time.** Requesting and confirming hold the write lock of the instance's
  database, as every change to its key file does (decision 109). So two of them happen one after
  the other, also from two processes, and what a change checked is still true when it replaces
  the file. Nothing is written to the database.
- **Not before a restored instance is released.** An instance that was restored from a backup and
  waits for the owner's review (decision 120) has no identity and gets none: :func:`load` and
  both steps of a change refuse it, also if someone put an identity into its directory. The same
  holds while nobody can tell, because the database is missing or cannot be read.
- **Only in a directory that is closed to others.** The identity directory is created for the
  instance's user only. One that the file system does not keep that way, or that takes its rights
  over from the directory above, as on Windows after a copy, is neither used nor written to, and
  its rights are never changed here.
- **A failure says what it left.** :class:`ChangeRefused` and other errors of a change mean that
  the identity is as it was. Only :class:`ChangeUnclear` means that the new one is in place and
  the disk did not confirm it. A file that a failed step began is removed again. If that fails
  as well, the error says so (``left_behind``): the file stays in the identity directory, for
  this user only, and the next change that gets the write lock removes it.
- **Only the instance's own files.** The directory is always ``identity`` next to the database.
  A database or a directory that is a link, also a junction on Windows, is refused before
  anything in it is read, used up or cleaned: it could belong to another instance, whose
  database this one has not locked.

Messages of :class:`IdentityError` are safe to show and to share. No function here logs, prints or
puts a key, a certificate, a name or a path into an error.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import ssl
import sys
import tempfile
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from pebbo import netguard, restored, vault

IDENTITY_DIR = "identity"
IDENTITY_FILE = "identity.json"
CHANGE_FILE = "change.json"
VERSION = 1

# How long an anchor lasts. There is no automatic successor: before it ends, the owner changes the
# identity and pairs the phones again.
ANCHOR_LIFETIME = timedelta(days=3650)
# How long a server certificate lasts, and how long before its end the next one is issued. Nothing
# withdraws a single certificate, so this is also how long a copied one stays usable at most.
SERVER_LIFETIME = timedelta(days=30)
RENEW_BEFORE = timedelta(days=10)
# Certificates start a day early, for a phone whose clock is behind the instance's.
BACKDATED = timedelta(days=1)
# How long the code of a requested change can be used, in seconds.
CHANGE_VALID = 600.0
# How long a change waits for the write lock of the database, in seconds.
WAIT_SECONDS = 10.0
# Files that exist only while a change holds that lock. One found at its start is left over.
_OWN_UNFINISHED = (".change-", ".claimed-", ".identity-")
# The file a server certificate is loaded from exists for a moment, without that lock. One that is
# this many seconds old was left over.
_SERVER_FILE = ".server-"
_SERVER_FILE_LEFT = 3600.0
_LINK = "is a link. Only the instance's own files are used, and nothing was read or changed through it."

_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")


class IdentityError(Exception):
    """The identity cannot be read, used or changed. The message is safe to show and to share."""

    # Whether a file that the failed step began could not be removed again and is still in the
    # identity directory. The message says so as well.
    left_behind = False


class IdentityMissing(IdentityError):
    def __init__(self) -> None:
        super().__init__("This instance has no identity for encrypted connections.")


class IdentityDamaged(IdentityError):
    def __init__(self) -> None:
        super().__init__("The identity of this instance cannot be read. It was not replaced.")


class IdentityHeld(IdentityError):
    def __init__(self) -> None:
        super().__init__(
            "This instance was restored from a backup and is not released yet. It has no identity and "
            "gets none before its review."
        )


class IdentityExposed(IdentityError):
    def __init__(self) -> None:
        super().__init__(
            "The identity directory is not closed to other users of this computer. It was not used "
            "and not changed."
        )


class IdentityExpired(IdentityError):
    def __init__(self) -> None:
        super().__init__("The identity of this instance has expired. Only the owner can renew it.")


class ChangeRefused(IdentityError):
    """A change of the identity was not carried out. Nothing was changed."""


class ChangeUnclear(IdentityError):
    """The new identity is in place, but the disk did not confirm that it stays.

    Unlike every other error of a change, this one does not mean that the identity is as it was.
    The earlier one is no longer in its place. After a power failure either can be there, so
    :func:`load` has to say which one it is before a phone is paired.
    """

    def __init__(self, fingerprint: str) -> None:
        super().__init__(
            "The new identity was put in place, but the disk did not confirm it. Check which identity "
            "the instance has before you pair a phone."
        )
        # Of the identity that was put in place.
        self.fingerprint = fingerprint


@dataclass(frozen=True)
class ServerCredentials:
    """A server certificate below an instance's anchor, with its key. Lives in memory only."""

    # The names and addresses the certificate is valid for, sorted.
    names: tuple[str, ...]
    not_before: float
    not_after: float
    # The anchor that issued it, as DER.
    anchor: bytes = field(repr=False)
    _chain: bytes = field(repr=False, compare=False)
    _key: ec.EllipticCurvePrivateKey = field(repr=False, compare=False)

    def due(self, now: float | None = None) -> bool:
        """Whether it is time for the next certificate, if a later one can still be issued."""
        moment = time.time() if now is None else now
        return moment >= self.not_after - RENEW_BEFORE.total_seconds()

    def server_context(self, directory: Path) -> ssl.SSLContext:
        """What a server of this instance answers with: TLS 1.3 only, and no resumed sessions.

        Python's ``ssl`` reads a certificate and its key from a file only. So both are written to
        ``directory``, the instance's identity directory, for the moment of loading, the key
        encrypted with a password that never leaves this call. The file is removed again, and
        one that an earlier call could not remove is removed once it is an hour old.

        Raises:
            IdentityError: The file could not be written or the certificate could not be loaded.
        """
        password = secrets.token_urlsafe(32).encode("ascii")
        key = self._key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(password),
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        # A resumed session would skip the certificate. Python offers no early data.
        context.num_tickets = 0
        path: Path | None = None
        _sweep_server_files(directory)
        try:
            path = _temporary(directory, _SERVER_FILE, self._chain + key)
            context.load_cert_chain(path, password=password)
        except (OSError, ssl.SSLError):
            raise IdentityError("The server certificate could not be loaded.") from None
        finally:
            if path is not None:
                _discard(path)
        return context


@dataclass(frozen=True)
class Identity:
    """The anchor of one instance and the key that issues its server certificates."""

    # The anchor certificate as DER: what a paired phone trusts.
    anchor: bytes = field(repr=False)
    created_at: float
    _certificate: x509.Certificate = field(repr=False, compare=False)
    _key: ec.EllipticCurvePrivateKey = field(repr=False, compare=False)

    @classmethod
    def generate(cls, now: float | None = None) -> Identity:
        moment = time.time() if now is None else now
        key = ec.generate_private_key(ec.SECP256R1())
        # A random name, so that the anchors of two instances are never mistaken for each other.
        # It says nothing about the instance, its computer or its people.
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Pebbo instance {secrets.token_hex(8)}")])
        certificate = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(_moment(moment) - BACKDATED)
            .not_valid_after(_moment(moment) + ANCHOR_LIFETIME)
            # It may issue server certificates and nothing below them.
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(_key_usage(issues=True), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256())
        )
        return cls(certificate.public_bytes(serialization.Encoding.DER), moment, certificate, key)

    @classmethod
    def parse(cls, document: bytes) -> Identity:
        """Read an identity file.

        Raises:
            IdentityDamaged: It is not a complete identity of a version this Pebbo knows, or the
                certificate and the key in it do not belong together.
        """
        try:
            content = json.loads(document.decode("utf-8"))
            if content["version"] != VERSION:
                raise ValueError
            certificate = x509.load_pem_x509_certificate(str(content["certificate"]).encode("ascii"))
            key = serialization.load_pem_private_key(str(content["key"]).encode("ascii"), password=None)
            if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
                raise ValueError
            if certificate.public_key() != key.public_key():
                raise ValueError
            certificate.verify_directly_issued_by(certificate)
            limits = certificate.extensions.get_extension_for_class(x509.BasicConstraints).value
            if not limits.ca:
                raise ValueError
            created_at = float(content["created_at"])
        except Exception:  # Whatever a changed file makes the parsers raise: it is damaged.
            raise IdentityDamaged from None
        return cls(certificate.public_bytes(serialization.Encoding.DER), created_at, certificate, key)

    def document(self) -> bytes:
        """The identity file. It contains the key, so it belongs nowhere but in the identity directory."""
        key = self._key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        content = {
            "version": VERSION,
            "created_at": self.created_at,
            "certificate": self._certificate.public_bytes(serialization.Encoding.PEM).decode("ascii"),
            "key": key.decode("ascii"),
        }
        return (json.dumps(content, indent=2) + "\n").encode("utf-8")

    @property
    def fingerprint(self) -> str:
        """SHA-256 of the anchor certificate, as a pairing hands it to a phone."""
        return hashlib.sha256(self.anchor).hexdigest()

    @property
    def not_after(self) -> float:
        return self._certificate.not_valid_after_utc.timestamp()

    def issue(self, names: Iterable[str], now: float | None = None) -> ServerCredentials:
        """A new server certificate with a new key for these names and addresses.

        Names are host names without wildcards. Addresses are those a computer at home can have
        (``netguard.is_home_address``, the list of decision 152): this computer, the private and
        link-local ranges and the range of private VPNs. Nothing else, also no reserved,
        documentation or multicast address.

        Raises:
            IdentityExpired: The anchor has ended. Nothing below it would be accepted.
            IdentityError: The clock is earlier than the anchor's beginning.
            ValueError: No name, or one that cannot stand in a certificate. The message does not
                repeat it.
        """
        moment = time.time() if now is None else now
        if moment >= self.not_after:
            raise IdentityExpired
        if _moment(moment) < self._certificate.not_valid_before_utc:
            raise IdentityError("The clock of this computer is earlier than the identity of this instance.")
        listed = _alternative_names(names)
        key = ec.generate_private_key(ec.SECP256R1())
        not_before = max(_moment(moment) - BACKDATED, self._certificate.not_valid_before_utc)
        not_after = min(_moment(moment) + SERVER_LIFETIME, self._certificate.not_valid_after_utc)
        certificate = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Pebbo")]))
            .issuer_name(self._certificate.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(not_before)
            .not_valid_after(not_after)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(_key_usage(issues=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectAlternativeName([entry for _name, entry in listed]), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self._key.public_key()), critical=False
            )
            .sign(self._key, hashes.SHA256())
        )
        chain = certificate.public_bytes(serialization.Encoding.PEM) + self._certificate.public_bytes(
            serialization.Encoding.PEM
        )
        return ServerCredentials(
            tuple(name for name, _entry in listed),
            not_before.timestamp(),
            not_after.timestamp(),
            self.anchor,
            chain,
            key,
        )

    def current(
        self, held: ServerCredentials | None, names: Iterable[str], now: float | None = None
    ) -> ServerCredentials:
        """The credentials to serve with now.

        The held ones, as long as this identity issued them, they are for exactly these names and
        it is not time for the next ones. Otherwise new ones, as :meth:`issue` makes them.

        Held ones that last until the anchor ends are kept until then: nothing later can be
        issued, so in the anchor's last days there is one certificate and not a new one per call.

        Raises:
            IdentityExpired: The anchor has ended.
        """
        moment = time.time() if now is None else now
        wanted = tuple(name for name, _entry in _alternative_names(names))
        if held is not None and held.anchor == self.anchor and held.names == wanted:
            last = held.not_after >= self.not_after and moment < self.not_after
            if last or not held.due(moment):
                return held
        return self.issue(wanted, moment)


def client_context(anchor: bytes) -> ssl.SSLContext:
    """How a client must check a server of the instance with this anchor (DER).

    It trusts this one certificate and nothing of the system, requires TLS 1.3, and leaves the
    check of the chain, its validity and the name to the TLS library, with nothing switched off.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # Requires a certificate and checks the name.
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.verify_flags |= ssl.VERIFY_X509_STRICT
    context.load_verify_locations(cadata=anchor)
    return context


def check_handshake(credentials: ServerCredentials, directory: Path) -> None:
    """Prove the credentials with a real TLS handshake for each of their names, in memory.

    Both sides are the contexts that are used for real connections. No socket is opened.

    Raises:
        IdentityError: A client that trusts the anchor would not accept these credentials now, for
            example because they have expired or this computer's clock is wrong.
    """
    server, client = credentials.server_context(directory), client_context(credentials.anchor)
    if not all(_completes(server, client, name) for name in credentials.names):
        raise IdentityError("The server certificate does not pass the check a phone makes.")


def _completes(server: ssl.SSLContext, client: ssl.SSLContext, name: str) -> bool:
    """Whether a TLS handshake between the two, for this name, ends with both sides satisfied."""
    to_server, to_client = ssl.MemoryBIO(), ssl.MemoryBIO()
    waiting = [
        client.wrap_bio(to_client, to_server, server_hostname=name),
        server.wrap_bio(to_server, to_client, server_side=True),
    ]
    try:
        for _round in range(8):
            for side in list(waiting):
                try:
                    side.do_handshake()
                except ssl.SSLWantReadError:
                    continue
                waiting.remove(side)
            if not waiting:
                return True
    except ssl.SSLError:
        pass
    return False


def _moment(seconds: float) -> datetime:
    """A point in time as certificates hold it: in whole seconds."""
    return datetime.fromtimestamp(int(seconds), UTC)


def _key_usage(*, issues: bool) -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=not issues,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=issues,
        crl_sign=False,
        encipher_only=False,
        decipher_only=False,
    )


def _alternative_names(names: Iterable[str]) -> list[tuple[str, x509.GeneralName]]:
    """Names and addresses as a certificate lists them, sorted and each once."""
    listed: dict[str, x509.GeneralName] = {}
    for given in names:
        name = given.strip().lower()
        try:
            address = ipaddress.ip_address(name)
        except ValueError:
            labels = name.split(".")
            if (
                len(name) > 253
                or not all(_LABEL.fullmatch(label) for label in labels)
                or labels[-1].isdigit()
            ):
                raise ValueError("A name cannot stand in a server certificate.") from None
            listed[name] = x509.DNSName(name)
        else:
            scoped = isinstance(address, ipaddress.IPv6Address) and address.scope_id is not None
            if scoped or not netguard.is_home_address(str(address)):
                raise ValueError("An address is not one of a home network.")
            listed[str(address)] = x509.IPAddress(address)
    if not listed:
        raise ValueError("A server certificate needs at least one name or address.")
    return sorted(listed.items())


# The identity file -------------------------------------------------------------


def default_directory(data_dir: Path) -> Path:
    """Where an instance keeps its identity. The only place: nothing stored anywhere names another."""
    return data_dir / IDENTITY_DIR


def load(database: Path) -> Identity:
    """The identity of the instance with this database. Changes nothing, whatever it finds.

    The identity directory is always ``identity`` next to the database.

    Raises:
        IdentityHeld: The instance was restored from a backup and is not released yet.
        IdentityMissing: The instance has none, as before the owner gave it one and after a restore.
        IdentityDamaged: There is an identity file, but it cannot be used, or it or its directory
            is a link.
        IdentityExposed: The directory of the identity is not closed to other users.
        IdentityError: The database is missing, a link or cannot be read, so nobody can tell
            whether the instance may use an identity.
    """
    database = database.absolute()
    directory = default_directory(database.parent)
    if database.is_symlink():
        raise IdentityError(f"The database of this instance {_LINK}")
    if not database.exists():
        raise IdentityError("The database of this instance cannot be opened.")
    found = restored.standing(database)
    if found == "held":
        raise IdentityHeld
    if found != "free":
        raise IdentityError(
            "The database of this instance cannot be read, so Pebbo cannot tell whether it may use an "
            "identity."
        )
    document = _read(directory, IDENTITY_FILE)
    if document is None:
        raise IdentityMissing
    if not _is_private(directory):
        raise IdentityExposed
    return Identity.parse(document)


def _stored(directory: Path) -> Identity:
    """What the identity file holds, for a change that already holds the write lock."""
    document = _read(directory, IDENTITY_FILE)
    if document is None:
        raise IdentityMissing
    return Identity.parse(document)


def _read(directory: Path, name: str) -> bytes | None:
    """A file of the identity directory, or ``None`` if there is none. Links are not followed.

    Raises:
        IdentityDamaged: Something is there, but it cannot be read as the instance's own file.
    """
    path = directory / name
    try:
        for part in (directory, path):
            if part.is_symlink() or part.is_junction():
                raise IdentityDamaged
        return path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        raise IdentityDamaged from None


def _seen(directory: Path) -> str:
    """What stands in the place of the identity right now, as a requested change is bound to it."""
    try:
        return _stored(directory).fingerprint
    except IdentityMissing:
        return "none"
    except IdentityDamaged:
        pass
    try:
        content = (directory / IDENTITY_FILE).read_bytes()
    except OSError:
        content = b""
    return f"damaged:{hashlib.sha256(content).hexdigest()}"


# Changing the identity ---------------------------------------------------------


@dataclass(frozen=True)
class Change:
    """A requested change of the identity, as only the owner at this computer gets to see it."""

    # Shown once, in the owner's own terminal. Never stored: the directory keeps its hash.
    code: str = field(repr=False)
    # "none", "damaged" or the fingerprint of the identity that the change ends.
    replaces: str
    expires_at: float


def request_change(database: Path, now: float | None = None) -> Change:
    """Prepare a new identity for the owner to confirm. The identity itself stays as it is.

    The request is for what is in place now: no identity, a damaged one, or the present one. An
    earlier request ends with this one. ``database`` is the instance's database, whose write lock
    is held meanwhile. The identity directory is always ``identity`` next to it.

    Raises:
        IdentityHeld: The instance was restored from a backup and is not released yet.
        IdentityExposed: The identity directory is not closed to other users.
        IdentityError: The database is in use, missing or a link, the directory is a link, or the
            request could not be stored for this user only.

    The identity is as it was after each of them. A request that was open before is still open if
    the attempt ended before it got the write lock and a directory it may use: nothing was read
    or written then. After a failure to store the new request, no request is open, unless the
    error says that a file was left behind.
    """
    moment = time.time() if now is None else now
    database = database.absolute()
    directory = default_directory(database.parent)
    with _write_lock(database):
        _private(directory)
        _sweep(directory)
        seen = _seen(directory)
        code = f"{secrets.token_hex(2)}-{secrets.token_hex(2)}-{secrets.token_hex(2)}"
        content = {
            "version": VERSION,
            "code": _hashed(code),
            "seen": seen,
            "expires_at": moment + CHANGE_VALID,
        }
        temporary = _temporary(directory, ".change-", (json.dumps(content) + "\n").encode("utf-8"))
        target = directory / CHANGE_FILE
        unstored = IdentityError("The request could not be stored in the data directory.")
        try:
            os.replace(temporary, target)
        except OSError:
            raise (unstored if _discard(temporary) else _left(unstored)) from None
        try:
            vault.sync_directory(directory)
        except OSError:
            # Nobody has its code, so it could only stand in the way.
            raise (unstored if _discard(target) else _left(unstored)) from None
    return Change(code, seen.partition(":")[0], moment + CHANGE_VALID)


def confirm_change(database: Path, code: str, now: float | None = None) -> Identity:
    """Give the instance a new identity, if ``code`` is the one of the request that is open.

    The identity of before, also a damaged one, is replaced in one step and not kept. Phones that
    trusted it must be paired again. The write lock of ``database`` is held from reading the
    request until the new identity is in place, so what was checked cannot change in between.

    Nothing is read, used up or cleaned before the lock is held and the identity directory is
    known to be the instance's own and closed to others. An attempt that ends before that leaves
    an open request as it is. From then on the request is used up by the attempt, whatever its
    result.

    Raises:
        ChangeRefused: No request is open, the code is not its code, it is too old, or the
            identity is no longer what the request saw. Nothing was changed.
        ChangeUnclear: The new identity is in place, but the disk did not confirm it.
        IdentityHeld: The instance was restored from a backup and is not released yet.
        IdentityExposed: The identity directory is not closed to other users.
        IdentityError: The database is in use, missing or a link, the directory is a link, or the
            new identity could not be stored for this user only. The identity is as it was. If
            the file that was begun could not be removed either, the error says so.
    """
    moment = time.time() if now is None else now
    database = database.absolute()
    directory = default_directory(database.parent)
    with _write_lock(database):
        _own_and_closed(directory)
        request = _claim(directory)
        _sweep(directory)
        try:
            expected, seen = str(request["code"]), str(request["seen"])
            expires_at = float(request["expires_at"])
            if request["version"] != VERSION:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise ChangeRefused("The request cannot be read. Request the change again.") from None
        # As bytes: a changed file can hold any text in place of the hash.
        if not hmac.compare_digest(_hashed(code).encode("ascii"), expected.encode("utf-8")):
            raise ChangeRefused("This is not the code of the request. Request the change again.")
        if moment >= expires_at:
            raise ChangeRefused("The request is too old. Request the change again.")
        if _seen(directory) != seen:
            raise ChangeRefused("The identity changed after the request. Request the change again.")
        identity = Identity.generate(moment)
        temporary = _temporary(directory, ".identity-", identity.document())
        target = directory / IDENTITY_FILE
        failed: IdentityError | None = None
        try:
            if seen != "none":
                os.replace(temporary, target)
            elif sys.platform == "win32":
                os.rename(temporary, target)  # Fails on Windows if the target exists.
            else:
                os.link(temporary, target)  # A rename would silently replace the target here.
        except FileExistsError:
            failed = ChangeRefused("The identity changed after the request. Request the change again.")
        except OSError:
            failed = IdentityError(
                "The new identity could not be stored in the data directory. The identity is as it was."
            )
        # Still there after a failure, and as a second name after a link.
        removed = _discard(temporary)
        if failed is not None:
            # What replacing could not move, removing often cannot remove either, for example while
            # another program has the file open. Then the key of an identity that never came into
            # use is still there, and saying nothing would pass it off as cleaned up.
            raise failed if removed else _left(failed, key=True)
        # From here on the new identity is the one in place: a failure no longer means "as it was".
        try:
            vault.sync_directory(directory)
        except OSError:
            raise ChangeUnclear(identity.fingerprint) from None
    return identity


@contextlib.contextmanager
def _write_lock(database: Path) -> Iterator[None]:
    """Hold the write lock of the instance's database without changing it. It is never created.

    The lock every change to the instance's key file takes as well, instead of one of our own.

    Raises:
        IdentityHeld: The instance was restored from a backup and is not released yet.
        IdentityError: There is no such database, it is a link, or it stayed locked for too long.
    """
    database = database.absolute()
    if database.is_symlink():
        raise IdentityError(f"The database of this instance {_LINK}")
    if restored.is_work_directory(database.parent):
        raise IdentityHeld
    try:
        uri = f"{database.as_uri()}?mode=rw"
        db = sqlite3.connect(uri, uri=True, timeout=WAIT_SECONDS, isolation_level=None)
    except (sqlite3.Error, OSError, ValueError):
        raise IdentityError("The database of this instance cannot be opened. Nothing was changed.") from None
    try:
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.Error:
            raise IdentityError(
                "The database of this instance is in use or cannot be opened. Nothing was changed."
            ) from None
        try:
            try:
                found = restored.found_in(db)
            except sqlite3.Error:
                raise IdentityError(
                    "The database of this instance cannot be read. Nothing was changed."
                ) from None
            if found is not None and found.state != "released":
                raise IdentityHeld
            yield
        finally:
            with contextlib.suppress(sqlite3.Error):
                db.execute("ROLLBACK")
    finally:
        db.close()


def _hashed(code: str) -> str:
    return hashlib.sha256(code.strip().lower().encode("utf-8")).hexdigest()


def _claim(directory: Path) -> dict[str, Any]:
    """Take the open request out of the directory, so that it can be used by one attempt only."""
    claimed = directory / f".claimed-{secrets.token_hex(8)}"
    try:
        os.rename(directory / CHANGE_FILE, claimed)
    except OSError:
        raise ChangeRefused("No change of the identity was requested.") from None
    content = None
    try:
        if not (claimed.is_symlink() or claimed.is_junction()):
            content = json.loads(claimed.read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        pass
    finally:
        _discard(claimed)
    return content if isinstance(content, dict) else {}


def _private(directory: Path) -> None:
    """Make sure the identity directory is there, the instance's own and really closed to others.

    A directory that exists is taken as it is: its rights are checked and never changed. One that
    was created here and that the file system does not keep private is removed again.

    Raises:
        IdentityExposed: The directory is not kept for this user only.
        IdentityError: It is a link, or it could not be created.
    """
    if directory.is_symlink() or directory.is_junction():
        raise IdentityError(f"The identity directory {_LINK}")
    created = False
    try:
        with contextlib.suppress(FileExistsError):
            vault.new_private_directory(directory)
            created = True
            vault.sync_directory(directory.parent)
    except OSError:
        raise IdentityError("The identity directory could not be created for this user only.") from None
    if not _is_private(directory):
        if created:
            with contextlib.suppress(OSError):
                directory.rmdir()
        raise IdentityExposed


def _own_and_closed(directory: Path) -> None:
    """Check that the identity directory may be used, without creating or changing anything.

    Before a request is taken out of it or anything in it is removed: through a link, that
    would happen to another instance, whose database is not locked.

    Raises:
        ChangeRefused: There is no such directory, so no change was requested either.
        IdentityExposed: The directory is not kept for this user only.
        IdentityError: It is a link.
    """
    if directory.is_symlink() or directory.is_junction():
        raise IdentityError(f"The identity directory {_LINK}")
    if not directory.exists():
        raise ChangeRefused("No change of the identity was requested.")
    if not _is_private(directory):
        raise IdentityExposed


def _is_private(directory: Path) -> bool:
    """Whether the directory is kept for this user only. One that cannot be asked is not."""
    try:
        return vault.is_private_directory(directory)
    except OSError:
        return False


def _sweep(directory: Path) -> None:
    """Remove what an earlier change left. Only while holding the write lock, in a directory that
    was checked to be the instance's own.

    Such a file can hold the key of an identity that never was in place: a change was killed, or
    it could not remove the file and said so. The files a server certificate is loaded from are
    not touched here, because they are written without the lock.
    """
    with contextlib.suppress(OSError):
        for path in directory.iterdir():
            if path.name.startswith(_OWN_UNFINISHED):
                _discard(path)


def _sweep_server_files(directory: Path) -> None:
    """Remove files a server certificate was loaded from that an earlier call could not remove.

    Loading takes a moment, so one that is an hour old is in nobody's use. Its key is encrypted
    with a password that no longer exists.
    """
    limit = time.time() - _SERVER_FILE_LEFT
    with contextlib.suppress(OSError):
        for path in directory.iterdir():
            if path.name.startswith(_SERVER_FILE):
                with contextlib.suppress(OSError):
                    if path.lstat().st_mtime < limit:
                        _discard(path)


def _left(error: IdentityError, *, key: bool = False) -> IdentityError:
    """The same error for a step that could not remove the file it began either."""
    what = "A file with the key of an identity that never came into use" if key else "An unfinished file"
    told = type(error)(
        f"{error} {what} could not be removed. It stays in the identity directory, for this user only, "
        "until a later attempt removes it."
    )
    told.left_behind = True
    return told


def _discard(path: Path) -> bool:
    """Remove one of this module's own files. Returns whether it is gone."""
    try:
        path.unlink()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def _temporary(directory: Path, prefix: str, content: bytes) -> Path:
    """Write a complete file under a new name in the identity directory, for its owner only.

    Raises:
        IdentityError: It could not be written completely. What was begun is removed again, and
            the error says so if that failed as well.
    """
    try:
        handle, name = tempfile.mkstemp(prefix=prefix, dir=directory)
    except OSError:
        raise IdentityError("A file could not be written in the identity directory.") from None
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
    except OSError:
        unwritten = IdentityError("A file could not be written in the identity directory.")
        if _discard(Path(name)):
            raise unwritten from None
        raise _left(unwritten, key=prefix == ".identity-") from None
    return Path(name)
