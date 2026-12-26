"""The identity of an instance for encrypted connections from its phones (decision 143).

Its key signs the offers of relay sessions (``pebbo.remote``, decision 169), and the QR code for
pairing contains its fingerprint. Its server certificates are prepared and not in use: nothing in
Pebbo listens with them.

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
  the identity is as it was. Only :class:`ChangeInPlace` means that the new one is in place:
  as :class:`ChangeUnclear` if the disk did not confirm it. A file that a failed step began is
  removed again. If that fails as well, the error says so (``left_behind``): the file stays in
  the identity directory, for this user only. That also holds after a change that put the new
  identity in place, where the file is a second name of the identity file. Every later request
  or confirmation that gets the write lock tries to remove it before anything else, also a
  confirmation that finds no request. As long as that fails, for example while another program
  keeps the file open, the attempt ends there, changes nothing and says so again: a file that
  is still there is never passed off as removed.
- **One request at most.** A new request first withdraws the one before it, under the lock, so
  that one has ended whatever becomes of the new one. A request whose file cannot be removed
  or taken is never passed off as ended or missing: the error says that its code can still be
  used (``request_open``), also where nobody can tell whether there is one.
- **What a power failure can undo.** After what a request or a confirmation wrote or removed,
  the disk is asked to confirm it, where the system can do that: Windows cannot for a
  directory, and the file a server certificate was loaded from is not confirmed. So a request
  that was withdrawn or used up shortly before a power failure can be open again afterwards,
  until its ten minutes are over, and a file that was removed can be back until the next
  change removes it. Where the disk refused to confirm a withdrawal the error says so. Which
  identity is in place after a power failure during a change is what :func:`load` says, never
  something in between.
- **Only the instance's own files.** The directory is always ``identity`` next to the database.
  A database or a directory that is a link, also a junction on Windows, is refused before
  anything in it is read, used up, written or cleaned: it could belong to another instance,
  whose database this one has not locked, or to another program. One check stands before every
  use of the directory, also before the file a server certificate is loaded from
  (:func:`_own_and_closed`). A link in the place of the identity file is not read either.

Messages of :class:`IdentityError` are safe to show and to share. No function here logs, prints or
puts a key, a certificate, a name or a path into an error.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import secrets
import sqlite3
import ssl
import stat
import tempfile
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from pebbo import files, netguard, restored, vault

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
_UNSEEN = "The data directory of this instance cannot be looked at. Nothing was read or changed."
# Times that every system can convert and that leave room for the ten years of an anchor, in
# seconds: from 1970 until about 2920. Windows converts none after the year 3000.
_LATEST = 3.0e10
_SECOND_NAME = (
    "The file it was written to could not be removed. It is a second name of the identity file, so "
    "it leads to the key of this identity. It stays in the identity directory, for this user only, "
    "until the next request or confirmation removes it."
)

_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")


class IdentityError(Exception):
    """The identity cannot be read, used or changed. The message is safe to show and to share."""

    # Whether a file that the failed step began could not be removed again and is still in the
    # identity directory. The message says so as well.
    left_behind = False
    # Whether a request that was open before the failed step could neither be withdrawn nor taken,
    # so that its code can still be used, also where nobody can tell whether there is one. The
    # message says so as well. Only an error that comes after the write lock is held and the
    # directory is checked sets it. An attempt that ended earlier looked for no request: its error
    # leaves this ``False``, and a request that was open before is still open.
    request_open = False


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


class ChangeInPlace(IdentityError):
    """The new identity is in place, but the change did not end as it should.

    Unlike every other error of a change, this one does not mean that the identity is as it was:
    the earlier one is no longer in its place. Raised as it is when the disk confirmed the new
    identity and only the file it was written to could not be removed.
    """

    _said = "The new identity is in place."

    def __init__(self, fingerprint: str, *, second_name_left: bool = False) -> None:
        super().__init__(f"{self._said} {_SECOND_NAME}" if second_name_left else self._said)
        # Of the identity that was put in place.
        self.fingerprint = fingerprint
        self.left_behind = second_name_left


class ChangeUnclear(ChangeInPlace):
    """The new identity is in place, but the disk did not confirm that it stays.

    After a power failure either identity can be there, so :func:`load` has to say which one it
    is before a phone is paired.
    """

    _said = (
        "The new identity was put in place, but the disk did not confirm it. Check which identity "
        "the instance has before you pair a phone."
    )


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
        moment = _now(now)
        return moment >= self.not_after - RENEW_BEFORE.total_seconds()

    def server_context(self, directory: Path) -> ssl.SSLContext:
        """What a server of this instance answers with: TLS 1.3 only, and no resumed sessions.

        Python's ``ssl`` reads a certificate and its key from a file only. So both are written to
        ``directory``, the instance's identity directory, for the moment of loading, the key
        encrypted with a password that never leaves this call. The file is removed again. If the
        system refuses that, for example while another program has the file open, the
        certificate is used all the same and the file stays: nobody can read its key, because
        the password no longer exists. Every later loading tries to remove it once it is an
        hour old.

        The directory is checked like before a change, each time: nothing is written or removed
        through a link, in a directory that is open to others, or in one that is not there.

        Raises:
            IdentityMissing: There is no identity directory. None is made here.
            IdentityExposed: The directory is not closed to other users.
            IdentityError: The directory is a link, the file could not be written, or the
                certificate could not be loaded.
        """
        if not _own_and_closed(directory):
            raise IdentityMissing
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
                # One that stays is not reported: its key is of no use without the password.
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
        moment = _now(now)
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
            if not math.isfinite(created_at):
                raise ValueError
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

    def sign(self, content: bytes) -> bytes:
        """An ECDSA signature with SHA-256 by the anchor's key, as r and s with 32 bytes each.

        ``content`` has to begin with a text that names its purpose, as in TLS 1.3 (RFC 8446,
        section 4.4.3), so that it is never mistaken for a certificate or for another purpose.
        """
        r, s = utils.decode_dss_signature(self._key.sign(content, ec.ECDSA(hashes.SHA256())))
        return r.to_bytes(32, "big") + s.to_bytes(32, "big")

    def issue(self, names: Iterable[str], now: float | None = None) -> ServerCredentials:
        """A new server certificate with a new key for these names and addresses.

        Names are host names without wildcards. Addresses are those a computer at home can have
        (``netguard.is_home_address``, the list of decision 152): this computer, the private and
        link-local ranges and the range of private VPNs. Nothing else, also no reserved,
        documentation or multicast address.

        Raises:
            IdentityExpired: The anchor has ended. Nothing below it would be accepted.
            IdentityError: The clock is earlier than the anchor's beginning, or ``now`` is not a
                point in time.
            ValueError: No name, or one that cannot stand in a certificate. The message does not
                repeat it.
        """
        moment = _now(now)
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
        moment = _now(now)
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
    ``directory`` is the instance's identity directory, checked as :meth:`server_context` does.

    Raises:
        IdentityMissing: There is no identity directory.
        IdentityExposed: The directory is not closed to other users.
        IdentityError: The directory is a link, or a client that trusts the anchor would not
            accept these credentials now, for example because they have expired or this
            computer's clock is wrong.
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


def _now(now: float | None) -> float:
    """The time to work with: the clock's, or the one that was given.

    Raises:
        IdentityError: What was given is not a point in time that a certificate can hold. With
            it, a comparison would say that nothing ever ends.
    """
    moment = time.time() if now is None else now
    try:
        if not (math.isfinite(moment) and 0 <= moment <= _LATEST):
            raise ValueError
        _moment(moment)  # What this system's own conversion makes of it.
    except (ValueError, OverflowError, OSError):
        raise IdentityError(
            "The time is not one that a certificate can hold. Nothing was changed or issued."
        ) from None
    return moment


def _moment(seconds: float) -> datetime:
    """A point in time as certificates hold it: in whole seconds."""
    return datetime.fromtimestamp(int(seconds), UTC)


def _key_usage(*, issues: bool) -> x509.KeyUsage:
    return x509.KeyUsage(
        # The anchor signs more than certificates (Identity.sign), a server certificate its handshakes.
        digital_signature=True,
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
        IdentityDamaged: There is an identity file, but it cannot be used, or it is a link.
        IdentityExposed: The directory of the identity is not closed to other users. Nothing in
            it was read.
        IdentityError: The directory is a link, or the database is missing, a link or cannot be
            read, so nobody can tell whether the instance may use an identity.
    """
    database = database.absolute()
    directory = default_directory(database.parent)
    if _is_link(database):
        raise IdentityError(f"The database of this instance {_LINK}")
    if not _is_there(database):
        raise IdentityError("The database of this instance cannot be opened.")
    found = restored.standing(database)
    if found == "held":
        raise IdentityHeld
    if found != "free":
        raise IdentityError(
            "The database of this instance cannot be read, so Pebbo cannot tell whether it may use an "
            "identity."
        )
    if not _own_and_closed(directory):
        raise IdentityMissing
    return _stored(directory)


def _stored(directory: Path) -> Identity:
    """What the identity file holds, in a directory that was checked."""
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
    """What stands in the place of the identity right now, as a requested change is bound to it.

    A link in that place is not followed: what it leads to is not this instance's to read.
    """
    try:
        return _stored(directory).fingerprint
    except IdentityMissing:
        return "none"
    except IdentityDamaged:
        pass
    path = directory / IDENTITY_FILE
    try:
        if path.is_symlink() or path.is_junction():
            try:
                leads_to = os.fsencode(os.readlink(path))
            except OSError:
                leads_to = b""
            return f"damaged:link:{hashlib.sha256(leads_to).hexdigest()}"
        content = path.read_bytes()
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

    The request is for what is in place now: no identity, a damaged one, or the present one.
    ``database`` is the instance's database, whose write lock is held meanwhile. The identity
    directory is always ``identity`` next to it.

    An earlier request ends first, as soon as the lock is held and the directory is known to be
    the instance's own and closed to others. So it has ended also if the new one cannot be stored.

    Raises:
        IdentityHeld: The instance was restored from a backup and is not released yet.
        IdentityExposed: The identity directory is not closed to other users.
        IdentityError: The database is in use, missing or a link, the directory is a link, the
            earlier request could not be withdrawn, or the request could not be stored for this
            user only.

    The identity is as it was after each of them. An earlier request is still open if the attempt
    ended before it got the write lock and a directory it may use (database in use, missing or
    a link, instance not released, directory a link or open to others): nothing was read or
    written then, and such an error says nothing about a request, so its ``request_open`` stays
    ``False``. It is also still open if a file that an earlier change left could not be removed,
    and if its own file could not be removed: those errors say so (``request_open``), and no
    new request is made. After a failure to store the new request, no request is open. If the
    disk did not confirm the withdrawal either, the error adds that the earlier request can be
    open again after a power failure.
    """
    moment = _now(now)
    database = database.absolute()
    directory = default_directory(database.parent)
    with _write_lock(database):
        _private(directory)
        _sweep(directory)
        target = directory / CHANGE_FILE
        earlier = _open_request(directory) is not False
        # Before anything else, so that the earlier code is worth nothing whatever happens next.
        if not _discard(target):
            blocked = IdentityError(
                "The earlier request could not be withdrawn, because its file cannot be removed. Its "
                "code can still be used until it is ten minutes old. No new request was made, and "
                "the identity is as it was."
            )
            blocked.request_open = True
            raise blocked
        seen = _seen(directory)
        code = f"{secrets.token_hex(2)}-{secrets.token_hex(2)}-{secrets.token_hex(2)}"
        content = {
            "version": VERSION,
            "code": _hashed(code),
            "seen": seen,
            "expires_at": moment + CHANGE_VALID,
        }
        unstored = IdentityError("The request could not be stored in the data directory. No request is open.")
        try:
            try:
                temporary = _temporary(directory, ".change-", (json.dumps(content) + "\n").encode("utf-8"))
            except IdentityError as unwritten:
                raise _adding(unwritten, "No request is open.") from None
            try:
                files.replace(temporary, target)
            except OSError:
                raise (unstored if _discard(temporary) else _left(unstored)) from None
            except BaseException:  # Stopped, for example while it waits.
                _discard(temporary)
                raise
            try:
                vault.sync_directory(directory)
            except OSError:
                if _discard(target):
                    raise unstored from None
                unusable = IdentityError(
                    "The request could not be stored in the data directory. Its file could not be "
                    "removed, but its code was not given out, so nobody can confirm it. The next "
                    "request replaces it."
                )
                unusable.left_behind = True
                raise unusable from None
        except IdentityError as failed:
            # So that the earlier request stays withdrawn as well, as far as the disk allows.
            try:
                vault.sync_directory(directory)
            except OSError:
                if earlier:
                    raise _adding(
                        failed,
                        "The disk did not confirm that the earlier request is withdrawn: after a power "
                        "failure it can be open again until it is ten minutes old.",
                    ) from None
            raise
    return Change(code, seen.partition(":")[0], moment + CHANGE_VALID)


def confirm_change(database: Path, code: str, now: float | None = None) -> Identity:
    """Give the instance a new identity, if ``code`` is the one of the request that is open.

    The identity of before, also a damaged one, is replaced in one step and not kept. Phones that
    trusted it must be paired again. The write lock of ``database`` is held from reading the
    request until the new identity is in place, so what was checked cannot change in between.

    Nothing is read, used up or cleaned before the lock is held and the identity directory is
    known to be the instance's own and closed to others. An attempt that ends before that leaves
    an open request as it is. From then on what an earlier change left is removed first, also if
    no request is open. If that fails, the attempt ends there and says so, and a request stays
    open. Otherwise the request is used up by the attempt, whatever its result, except one whose
    file cannot be taken out of the directory. Each error from then on says whether a request
    stays open (``request_open``) and whether a file was left (``left_behind``). An error of
    before (database in use, missing or a link, instance not released, directory a link or open
    to others) looked for no request and leaves ``request_open`` ``False``. A request that was
    used up shortly before a power failure can be open again afterwards, until it is ten minutes
    old.

    Raises:
        ChangeRefused: No request is open, the code is not its code, it is too old, or the
            identity is no longer what the request saw. Nothing was changed.
        ChangeInPlace: The new identity is in place, but the file it was written to could not
            be removed. As :class:`ChangeUnclear` if the disk did not confirm the new identity.
        IdentityHeld: The instance was restored from a backup and is not released yet.
        IdentityExposed: The identity directory is not closed to other users.
        IdentityError: The database is in use, missing or a link, the directory is a link, the
            request could not be taken, or the new identity could not be stored for this user
            only. The identity is as it was. If the file that was begun could not be removed
            either, the error says so.
    """
    moment = _now(now)
    database = database.absolute()
    directory = default_directory(database.parent)
    with _write_lock(database):
        if not _own_and_closed(directory):
            raise ChangeRefused("No change of the identity was requested.")
        # Before the request is looked for: a repeated attempt finds none and still has to remove
        # the key that the first one could not remove, or say that it is still there.
        _sweep(directory)
        # One for both steps, because the database stays locked meanwhile.
        wait = files.FileWait()
        request = _claim(directory, wait)
        try:
            expected, seen = str(request["code"]), str(request["seen"])
            expires_at = float(request["expires_at"])
            # A changed file can hold a time that never passes.
            if request["version"] != VERSION or not math.isfinite(expires_at):
                raise ValueError
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ChangeRefused("The request cannot be read. Request the change again.") from None
        # As bytes: a changed file can hold any text in place of the hash, also half a character.
        if not hmac.compare_digest(_hashed(code).encode("ascii"), expected.encode("utf-8", "surrogatepass")):
            raise ChangeRefused("This is not the code of the request. Request the change again.")
        if moment >= expires_at:
            raise ChangeRefused("The request is too old. Request the change again.")
        if expires_at > moment + CHANGE_VALID:
            # Also after the clock was set back: no request made now would last that long.
            raise ChangeRefused(
                "The request ends later than a request can by the clock of this computer. Request "
                "the change again."
            )
        if _seen(directory) != seen:
            raise ChangeRefused("The identity changed after the request. Request the change again.")
        identity = Identity.generate(moment)
        target = directory / IDENTITY_FILE
        try:
            temporary = _temporary(directory, ".identity-", identity.document())
            failed: IdentityError | None = None
            try:
                if seen != "none":
                    files.replace(temporary, target, wait)
                else:
                    files.give_name(temporary, target, wait)
            except FileExistsError:
                failed = ChangeRefused("The identity changed after the request. Request the change again.")
            except OSError:
                failed = IdentityError(
                    "The new identity could not be stored in the data directory. The identity is as it was."
                )
            except BaseException:  # Stopped, for example while it waits. The file can hold a key.
                _discard(temporary)
                raise
            # Still there after a failure, and as a second name after a link.
            removed = _discard(temporary)
            if failed is not None:
                # What replacing could not move, removing often cannot remove either, for example
                # while another program has the file open. Then the key of an identity that never
                # came into use is still there, and saying nothing would pass it off as cleaned up.
                raise failed if removed else _left(failed, key=True)
        except IdentityError:
            # The identity is as it was. So that what was removed again stays removed.
            with contextlib.suppress(OSError):
                vault.sync_directory(directory)
            raise
        # From here on the new identity is the one in place: a failure no longer means "as it was",
        # and a first name that stays leads to the key that is in use.
        try:
            vault.sync_directory(directory)
        except OSError:
            raise ChangeUnclear(identity.fingerprint, second_name_left=not removed) from None
        if not removed:
            raise ChangeInPlace(identity.fingerprint, second_name_left=True)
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
    if _is_link(database):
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
    # Whatever was typed gets a hash, also text that cannot be written as UTF-8.
    return hashlib.sha256(code.strip().lower().encode("utf-8", "surrogatepass")).hexdigest()


def _claim(directory: Path, wait: files.FileWait) -> dict[str, Any]:
    """Take the open request out of the directory, so that it can be used by one attempt only.

    Raises:
        ChangeRefused: There is no request.
        IdentityError: There is one, but its file cannot be taken, for example while another
            program has it open. It stays open, and the error says so. Or it was taken and the
            file cannot be removed: then it is used up, and the error says that a file was left.
    """
    claimed = directory / f".claimed-{secrets.token_hex(8)}"
    try:
        files.rename(directory / CHANGE_FILE, claimed, wait)
    except FileNotFoundError:
        raise ChangeRefused("No change of the identity was requested.") from None
    except OSError:
        blocked = IdentityError(
            "The request could not be read, because its file cannot be taken out of the identity "
            "directory. It stays open until it is ten minutes old. Nothing was changed."
        )
        blocked.request_open = True
        raise blocked from None
    content = None
    try:
        if not (claimed.is_symlink() or claimed.is_junction()):
            content = json.loads(claimed.read_bytes().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        pass
    removed = _discard(claimed)
    # So that it stays used up over a power failure, as far as the disk allows.
    with contextlib.suppress(OSError):
        vault.sync_directory(directory)
    if not removed:
        used = IdentityError(
            "The request was used up, but its file could not be removed. It holds no key and not the "
            "code. It stays in the identity directory, for this user only, until a later attempt "
            "removes it. The identity is as it was. Request the change again."
        )
        used.left_behind = True
        raise used
    return content if isinstance(content, dict) else {}


def _own_and_closed(directory: Path) -> bool:
    """The one check before anything in the identity directory is read, written or removed.

    Returns whether there is such a directory. Creates and changes nothing. Through a link,
    reading, using up and cleaning would happen in a directory of another instance, whose
    database is not locked, or of another program.

    Raises:
        IdentityError: It is a link, also a junction on Windows, or nobody can tell what it is.
        IdentityExposed: The directory is not kept for this user only.
    """
    if _is_link(directory):
        raise IdentityError(f"The identity directory {_LINK}")
    if not _is_there(directory):
        return False
    if not _is_private(directory):
        raise IdentityExposed
    return True


def _private(directory: Path) -> None:
    """Make sure the identity directory is there, the instance's own and really closed to others.

    A directory that exists is taken as it is: its rights are checked and never changed. One that
    was created here and that the file system does not keep private is removed again.

    Raises:
        IdentityExposed: The directory is not kept for this user only.
        IdentityError: It is a link, or it could not be created.
    """
    if _own_and_closed(directory):
        return
    try:
        vault.new_private_directory(directory)
        vault.sync_directory(directory.parent)
    except FileExistsError:
        # Made by someone else in this moment: checked like any directory that was there.
        if not _own_and_closed(directory):
            raise IdentityError("The identity directory could not be created for this user only.") from None
        return
    except OSError:
        raise IdentityError("The identity directory could not be created for this user only.") from None
    if not _is_private(directory):
        with contextlib.suppress(OSError):
            directory.rmdir()
        raise IdentityExposed


def _is_link(path: Path) -> bool:
    """Whether a link stands in this place, also a junction on Windows.

    Raises:
        IdentityError: Nobody can tell, for example because this user may not enter a directory
            above it. The system's own error would name the place.
    """
    try:
        return path.is_symlink() or path.is_junction()
    except OSError:
        raise IdentityError(_UNSEEN) from None


def _is_there(path: Path) -> bool:
    """Whether something stands in this place.

    Raises:
        IdentityError: Nobody can tell.
    """
    try:
        return path.exists()
    except OSError:
        raise IdentityError(_UNSEEN) from None


def _is_private(directory: Path) -> bool:
    """Whether the directory is kept for this user only. One that cannot be asked is not."""
    try:
        return vault.is_private_directory(directory)
    except OSError:
        return False


def _sweep(directory: Path) -> None:
    """Remove what an earlier change left. Only while holding the write lock, in a directory that
    was checked to be the instance's own, and before anything is withdrawn, used up or written.

    Such a file can hold the key of an identity that never was in place: a change was killed, or
    it could not remove the file and said so. The files a server certificate is loaded from are
    not touched here, because they are written without the lock.

    Raises:
        IdentityError: Such a file is still there, or the directory cannot be listed. Nothing
            else was done, and the error says whether a request stays open.
    """
    try:
        left = [
            path
            for path in directory.iterdir()
            if path.name.startswith(_OWN_UNFINISHED) and _plain_file(path)
        ]
    except OSError:
        raise _stopped(directory, "The identity directory cannot be read.") from None
    held = [path for path in left if not _discard(path)]
    if len(held) < len(left):
        # So that what was removed stays removed, as far as the disk allows.
        with contextlib.suppress(OSError):
            vault.sync_directory(directory)
    if held:
        about = (
            "It can hold the key of an identity: one that never came into use, or the one in place "
            "under a second name."
            if any(path.name.startswith(".identity-") for path in held)
            else "It holds no key."
        )
        still_there = _stopped(
            directory,
            f"A file that an earlier change left could not be removed. {about} It stays in the identity "
            "directory, for this user only, and the next attempt tries again.",
        )
        still_there.left_behind = True
        raise still_there


def _stopped(directory: Path, why: str) -> IdentityError:
    """The error of a change that ended before it withdrew, used up or wrote anything."""
    stopped = IdentityError(f"{why} Nothing was changed.")
    found = _open_request(directory)
    if found is not False:
        unknown = "" if found else "Whether a request is open cannot be told. "
        stopped = _adding(stopped, f"{unknown}A request that is open stays open until it is ten minutes old.")
        stopped.request_open = True
    return stopped


def _open_request(directory: Path) -> bool | None:
    """Whether a request file is there. ``None`` if nobody can tell.

    Only a place that is known to be empty counts as no request: one that cannot be looked at
    may hold a request whose code still works.
    """
    try:
        (directory / CHANGE_FILE).lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return None
    return True


def _sweep_server_files(directory: Path) -> None:
    """Try to remove files a server certificate was loaded from that an earlier call left.

    Only in a directory that was checked. Loading takes a moment, so one that is an hour old is
    in nobody's use. Its key is encrypted with a password that no longer exists, so one that
    cannot be removed now either is left for the next call.
    """
    limit = time.time() - _SERVER_FILE_LEFT
    with contextlib.suppress(OSError):
        for path in directory.iterdir():
            if path.name.startswith(_SERVER_FILE) and _plain_file(path) and path.lstat().st_mtime < limit:
                _discard(path)


def _plain_file(path: Path) -> bool:
    """Whether this is a file as this module writes them: no link and no directory.

    Raises:
        OSError: Nobody can tell.
    """
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except FileNotFoundError:
        return False


def _adding(error: IdentityError, sentence: str) -> IdentityError:
    """The same error with one more sentence, whatever its kind takes to be made."""
    told = type(error).__new__(type(error))
    told.__dict__.update(error.__dict__)  # What it carries: a fingerprint, what was left, what is open.
    told.args = (f"{error} {sentence}",)
    return told


def _left(error: IdentityError, *, key: bool = False) -> IdentityError:
    """The same error for a step that could not remove the file it began either."""
    what = "A file with the key of an identity that never came into use" if key else "An unfinished file"
    told = _adding(
        error,
        f"{what} could not be removed. It stays in the identity directory, for this user only, until a "
        "later attempt removes it.",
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
