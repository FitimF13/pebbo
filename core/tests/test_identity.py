"""The identity of an instance: who a phone accepts, renewal, expiry, change and what a copy holds.

Two made-up instances, each in a fresh temporary directory. Every connection is a real TLS handshake
between Python's ``ssl`` contexts, carried in memory: no socket is opened and nothing listens. What
the TLS library accepts depends on the real clock, so identities and certificates that must be old
are made with an earlier time.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import ssl
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID

from pebbo import archive, identity, restored, settings, vault
from pebbo.setup import backup, restore
from pebbo.store import Store

DAY = 86400.0
# The address both instances have in their own network, and the names of their routes.
ADDRESS, HOME_ROUTE, OFFICE_ROUTE = "192.168.1.20", "route-home.relay.test", "route-office.relay.test"
TOKEN = b"synthetic-phone-token-0001"
ANSWER = b"synthetic answer"
PASSWORD = "synthetic Passwort für Tests"  # noqa: S105 (a made-up password)

# Why OpenSSL refuses a certificate (X509_V_ERR_*).
BAD_SIGNATURE, NOT_YET_VALID, EXPIRED = 7, 9, 10
UNKNOWN_ISSUER = (19, 20)  # A self-signed certificate in the chain, or no issuer found.
OTHER_NAME, OTHER_ADDRESS = 62, 64


def new_instance(data_dir: Path) -> Path:
    """A made-up instance that has run once. Returns its database."""
    database = data_dir / "pebbo.sqlite3"
    Store(database).close()
    return database


def give_identity(database: Path, now: float | None = None) -> identity.Identity:
    """What the owner does: request a new identity and confirm it with the code."""
    change = identity.request_change(database, now=now)
    return identity.confirm_change(database, change.code, now=now)


@dataclass(frozen=True)
class Instance:
    database: Path
    identity: identity.Identity

    @property
    def directory(self) -> Path:
        return identity.default_directory(self.database.parent)

    def serve(self, *names: str, now: float | None = None) -> ssl.SSLContext:
        return self.identity.issue(names or (ADDRESS,), now).server_context(self.directory)

    def phone(self) -> ssl.SSLContext:
        """A phone that was paired with this instance."""
        return identity.client_context(self.identity.anchor)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """A refusal here is meant to last. ``test_open_files.py`` tests the wait for one that passes."""
    monkeypatch.setattr("pebbo.files.WAITS", False)


@pytest.fixture
def home(tmp_path: Path) -> Instance:
    database = new_instance(tmp_path / "Pebbo Zuhause")
    return Instance(database, give_identity(database))


@pytest.fixture
def office(tmp_path: Path) -> Instance:
    database = new_instance(tmp_path / "Pebbo Büro")
    return Instance(database, give_identity(database))


@dataclass(frozen=True)
class Talk:
    """One attempt of a phone to reach a core and send its token."""

    # Why the phone's TLS library ended the handshake, if it did.
    refused: ssl.SSLError | None
    # Whether the core saw the handshake completed.
    accepted: bool
    # What reached the core as application data, and what the phone got back.
    arrived: bytes
    answered: bytes
    version: str | None
    certificate: bytes | None
    session: ssl.SSLSession | None
    resumed: bool


def talk(
    server: ssl.SSLContext, client: ssl.SSLContext, name: str, session: ssl.SSLSession | None = None
) -> Talk:
    """Connect as a phone does, and send the token only once the TLS library accepted the server."""
    to_core, to_phone = ssl.MemoryBIO(), ssl.MemoryBIO()
    phone = client.wrap_bio(to_phone, to_core, server_hostname=name, session=session)
    core = server.wrap_bio(to_core, to_phone, server_side=True)
    ended: dict[ssl.SSLObject, ssl.SSLError | None] = {}
    for _round in range(8):
        for side in (phone, core):
            if side in ended:
                continue
            try:
                side.do_handshake()
            except ssl.SSLWantReadError:
                continue
            except ssl.SSLError as error:
                ended[side] = error
            else:
                ended[side] = None
    assert len(ended) == 2, "The handshake neither completed nor failed."
    connected = ended[phone] is None and ended[core] is None
    arrived = answered = b""
    if connected:
        phone.write(TOKEN)
        arrived = core.read()
        core.write(ANSWER)
        answered = phone.read()
    else:
        # A phone that went on regardless would get nothing out: there are no keys to send with.
        with pytest.raises(ssl.SSLError):
            phone.write(TOKEN)
        try:
            arrived = core.read()
        except ssl.SSLError:
            arrived = b""
    return Talk(
        ended[phone],
        ended[core] is None,
        arrived,
        answered,
        phone.version() if connected else None,
        phone.getpeercert(binary_form=True) if connected else None,
        phone.session if connected else None,
        phone.session_reused or False,
    )


def reason(attempt: Talk) -> int:
    """The TLS library's own reason for refusing the server, after checking that nothing was sent."""
    assert isinstance(attempt.refused, ssl.SSLCertVerificationError)
    assert not attempt.accepted
    assert attempt.arrived == b""
    assert attempt.answered == b""
    return attempt.refused.verify_code


def key_material(document: bytes) -> list[bytes]:
    """The lines of an identity file's key, as they would show up in a copy."""
    key = json.loads(document)["key"].encode("ascii")
    lines = [line for line in key.splitlines() if not line.startswith(b"-----")]
    assert lines
    return lines


def files(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir())


# Who a phone accepts ---------------------------------------------------------


def test_a_paired_phone_reaches_its_instance_and_only_then_sends_its_token(home: Instance) -> None:
    for name in (ADDRESS, HOME_ROUTE):
        attempt = talk(home.serve(ADDRESS, HOME_ROUTE), home.phone(), name)

        assert attempt.refused is None
        assert attempt.accepted
        assert attempt.version == "TLSv1.3"
        assert attempt.arrived == TOKEN
        assert attempt.answered == ANSWER


def test_another_instance_at_the_same_address_gets_nothing(home: Instance, office: Instance) -> None:
    """A phone in a foreign Wi-Fi, where another Pebbo has the address of the one at home."""
    assert home.identity.fingerprint != office.identity.fingerprint

    assert reason(talk(office.serve(ADDRESS), home.phone(), ADDRESS)) in UNKNOWN_ISSUER
    assert reason(talk(home.serve(ADDRESS), office.phone(), ADDRESS)) in UNKNOWN_ISSUER
    # Each phone still reaches its own instance.
    assert talk(home.serve(ADDRESS), home.phone(), ADDRESS).arrived == TOKEN
    assert talk(office.serve(ADDRESS), office.phone(), ADDRESS).arrived == TOKEN


def test_an_anchor_of_the_same_name_with_another_key_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name of an anchor is no secret. What a phone trusts is the certificate with its key."""
    directory = tmp_path / "identity"
    vault.private_directory(directory)
    monkeypatch.setattr("secrets.token_hex", lambda _bytes: "0123456789abcdef")
    real, forged = identity.Identity.generate(), identity.Identity.generate()
    monkeypatch.undo()
    assert real.fingerprint != forged.fingerprint
    server = forged.issue([ADDRESS]).server_context(directory)

    assert reason(talk(server, identity.client_context(real.anchor), ADDRESS)) in (
        BAD_SIGNATURE,
        *UNKNOWN_ISSUER,
    )


@pytest.mark.parametrize(
    ("asked", "why"),
    [
        ("192.168.1.21", OTHER_ADDRESS),
        (OFFICE_ROUTE, OTHER_NAME),
        ("relay.test", OTHER_NAME),
        (f"x.{HOME_ROUTE}", OTHER_NAME),
    ],
)
def test_the_right_instance_under_another_name_is_refused(home: Instance, asked: str, why: int) -> None:
    assert reason(talk(home.serve(ADDRESS, HOME_ROUTE), home.phone(), asked)) == why


def test_only_tls_1_3_is_spoken(home: Instance) -> None:
    older = home.phone()
    older.minimum_version = ssl.TLSVersion.TLSv1_2
    older.maximum_version = ssl.TLSVersion.TLSv1_2

    attempt = talk(home.serve(), older, ADDRESS)

    assert attempt.refused is not None
    assert not attempt.accepted
    assert attempt.arrived == b""


def test_a_second_connection_proves_the_instance_again(home: Instance) -> None:
    server, phone = home.serve(), home.phone()
    first = talk(server, phone, ADDRESS)

    second = talk(server, phone, ADDRESS, first.session)

    assert second.arrived == TOKEN
    assert not second.resumed


def test_a_phone_trusts_the_anchor_and_nothing_of_the_system(home: Instance) -> None:
    phone = home.phone()

    assert phone.get_ca_certs(binary_form=True) == [home.identity.anchor]
    assert phone.cert_store_stats() == {"x509": 1, "crl": 0, "x509_ca": 1}
    assert phone.verify_mode == ssl.CERT_REQUIRED
    assert phone.check_hostname
    assert phone.minimum_version == ssl.TLSVersion.TLSv1_3
    assert phone.verify_flags & ssl.VERIFY_X509_STRICT


def test_a_server_certificate_is_what_phones_accept(home: Instance) -> None:
    before = time.time()
    attempt = talk(home.serve(ADDRESS, HOME_ROUTE), home.phone(), ADDRESS)

    assert attempt.certificate is not None
    certificate = x509.load_der_x509_certificate(attempt.certificate)
    key = certificate.public_key()
    assert isinstance(key, ec.EllipticCurvePublicKey)
    assert isinstance(key.curve, ec.SECP256R1)
    assert isinstance(certificate.signature_hash_algorithm, hashes.SHA256)
    lasts = certificate.not_valid_after_utc - certificate.not_valid_before_utc
    assert lasts == identity.SERVER_LIFETIME + identity.BACKDATED
    assert certificate.not_valid_after_utc.timestamp() <= before + 31 * DAY
    names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert names.get_values_for_type(x509.DNSName) == [HOME_ROUTE]
    assert [str(address) for address in names.get_values_for_type(x509.IPAddress)] == [ADDRESS]
    usage = certificate.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert list(usage) == [ExtendedKeyUsageOID.SERVER_AUTH]
    assert not certificate.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    # Nothing in it names the computer, the instance or a person.
    assert certificate.subject.rfc4514_string() == "CN=Pebbo"
    assert certificate.issuer.rfc4514_string().startswith("CN=Pebbo instance ")


@pytest.mark.parametrize(
    "names",
    [[], [""], ["*.relay.test"], ["route_home.relay.test"], ["relay.test."], ["8.8.8.8"], ["0.0.0.0"]],  # noqa: S104
)
def test_a_certificate_is_only_issued_for_host_names_and_addresses_at_home(
    home: Instance, names: list[str]
) -> None:
    with pytest.raises(ValueError, match=r"name|address") as refused:
        home.identity.issue(names)

    assert not any(name and name in str(refused.value) for name in names)


AT_HOME = [
    "127.0.0.1",
    "10.1.2.3",
    "172.16.0.1",
    "172.31.255.254",
    "192.168.1.20",
    "169.254.10.10",
    "100.64.0.1",
    "100.127.255.254",
    "::1",
    "fd00::20",
    "fe80::1",
]
NOT_AT_HOME = [
    "203.0.113.5",  # Documentation ranges are nobody's home network.
    "192.0.2.1",
    "198.51.100.7",
    "2001:db8::1",
    "240.0.0.1",  # Reserved.
    "224.0.0.251",  # Multicast.
    "ff02::1",
    "255.255.255.255",
    "::",
    "11.0.0.1",  # Right next to the private ranges.
    "172.32.0.1",
    "192.169.0.1",
    "100.128.0.1",
    "2606:4700::1",
    "fe80::1%eth0",  # A certificate cannot say which network interface.
]


@pytest.mark.parametrize("address", AT_HOME)
def test_a_certificate_is_issued_for_an_address_a_computer_at_home_can_have(
    home: Instance, address: str
) -> None:
    assert home.identity.issue([address]).names == (address,)


@pytest.mark.parametrize("address", NOT_AT_HOME)
def test_no_certificate_is_issued_for_any_other_address(home: Instance, address: str) -> None:
    with pytest.raises(ValueError, match="not one of a home network") as refused:
        home.identity.issue([ADDRESS, address])

    assert address not in str(refused.value)


def test_names_are_listed_once_and_in_one_order(home: Instance) -> None:
    credentials = home.identity.issue([HOME_ROUTE.upper(), ADDRESS, f" {HOME_ROUTE} ", "fd00::20"])

    assert credentials.names == (ADDRESS, "fd00::20", HOME_ROUTE)


# Renewal and expiry ----------------------------------------------------------


def test_a_renewed_server_certificate_keeps_the_phone_connected(tmp_path: Path) -> None:
    now = time.time()
    database = new_instance(tmp_path / "Pebbo Zuhause")
    directory = identity.default_directory(database.parent)
    own = give_identity(database, now - 25 * DAY)
    phone = identity.client_context(own.anchor)
    first = own.issue([ADDRESS], now - 21 * DAY)

    assert own.current(first, [ADDRESS], now - 2 * DAY) is first
    renewed = own.current(first, [ADDRESS], now)

    assert renewed is not first
    assert renewed.not_after == pytest.approx(now + 30 * DAY, abs=2)
    assert own.current(renewed, [ADDRESS], now + 19 * DAY) is renewed
    served = [talk(each.server_context(directory), phone, ADDRESS) for each in (first, renewed)]
    assert [attempt.arrived for attempt in served] == [TOKEN, TOKEN]
    assert served[0].certificate != served[1].certificate
    # The same anchor is in place, and no server key was stored next to it.
    assert identity.load(database) == own
    assert files(directory) == [identity.IDENTITY_FILE]


def test_other_names_or_another_identity_get_new_credentials(home: Instance, office: Instance) -> None:
    held = home.identity.issue([ADDRESS])

    assert home.identity.current(held, [ADDRESS]) is held
    assert home.identity.current(None, [ADDRESS]).names == (ADDRESS,)
    assert home.identity.current(held, [ADDRESS, HOME_ROUTE]).names == (ADDRESS, HOME_ROUTE)
    theirs = office.identity.current(held, [ADDRESS])
    assert theirs is not held
    assert theirs.anchor == office.identity.anchor


def test_an_expired_server_certificate_is_refused(tmp_path: Path) -> None:
    now = time.time()
    database = new_instance(tmp_path / "Pebbo Zuhause")
    directory = identity.default_directory(database.parent)
    own = give_identity(database, now - 60 * DAY)
    old = own.issue([ADDRESS], now - 31 * DAY)

    assert old.due(now)
    assert (
        reason(talk(old.server_context(directory), identity.client_context(own.anchor), ADDRESS)) == EXPIRED
    )
    with pytest.raises(identity.IdentityError, match="does not pass"):
        identity.check_handshake(old, directory)


def test_a_server_certificate_from_a_clock_that_is_ahead_is_refused(home: Instance) -> None:
    early = home.serve(now=time.time() + 3 * DAY)

    assert reason(talk(early, home.phone(), ADDRESS)) == NOT_YET_VALID


def test_nothing_is_issued_past_the_end_of_the_anchor(tmp_path: Path) -> None:
    now = time.time()
    database = new_instance(tmp_path / "Pebbo Zuhause")
    directory = identity.default_directory(database.parent)
    lifetime = identity.ANCHOR_LIFETIME.total_seconds()
    ending = give_identity(database, now - lifetime + 5 * DAY)

    last = ending.issue([ADDRESS], now)

    assert last.not_after == ending.not_after
    assert last.not_after == pytest.approx(now + 5 * DAY, abs=2)
    assert (
        talk(last.server_context(directory), identity.client_context(ending.anchor), ADDRESS).arrived == TOKEN
    )
    with pytest.raises(identity.IdentityExpired):
        ending.issue([ADDRESS], now + 5 * DAY)
    with pytest.raises(identity.IdentityError, match="clock"):
        ending.issue([ADDRESS], now - lifetime)


def test_the_last_days_of_an_anchor_have_one_certificate_and_not_a_new_one_per_call(tmp_path: Path) -> None:
    now = time.time()
    database = new_instance(tmp_path / "Pebbo Zuhause")
    directory = identity.default_directory(database.parent)
    lifetime = identity.ANCHOR_LIFETIME.total_seconds()
    ending = give_identity(database, now - lifetime + 5 * DAY)

    last = ending.current(None, [ADDRESS], now)

    assert last.not_after == ending.not_after
    assert last.due(now)
    assert ending.current(last, [ADDRESS], now) is last
    assert ending.current(last, [ADDRESS], now + 4 * DAY) is last
    assert (
        talk(last.server_context(directory), identity.client_context(ending.anchor), ADDRESS).arrived == TOKEN
    )
    # Other names still get their own certificate, and the end of the anchor is the end.
    assert ending.current(last, [ADDRESS, HOME_ROUTE], now).names == (ADDRESS, HOME_ROUTE)
    with pytest.raises(identity.IdentityExpired):
        ending.current(last, [ADDRESS], now + 5 * DAY)


def test_a_certificate_that_ends_before_its_anchor_is_still_renewed_near_that_end(tmp_path: Path) -> None:
    now = time.time()
    database = new_instance(tmp_path / "Pebbo Zuhause")
    lifetime = identity.ANCHOR_LIFETIME.total_seconds()
    ending = give_identity(database, now - lifetime + 15 * DAY)
    earlier = ending.issue([ADDRESS], now - 25 * DAY)
    assert earlier.not_after < ending.not_after

    renewed = ending.current(earlier, [ADDRESS], now)

    assert renewed is not earlier
    assert renewed.not_after == ending.not_after
    assert ending.current(renewed, [ADDRESS], now + 14 * DAY) is renewed


def test_an_expired_anchor_is_refused(tmp_path: Path) -> None:
    now = time.time()
    database = new_instance(tmp_path / "Pebbo Zuhause")
    directory = identity.default_directory(database.parent)
    ended = give_identity(database, now - identity.ANCHOR_LIFETIME.total_seconds() - 2 * DAY)
    last = ended.issue([ADDRESS], now - 3 * DAY)

    assert (
        reason(talk(last.server_context(directory), identity.client_context(ended.anchor), ADDRESS))
        == EXPIRED
    )
    with pytest.raises(identity.IdentityExpired):
        ended.issue([ADDRESS], now)


def test_the_check_before_use_is_a_real_handshake_and_leaves_nothing_behind(home: Instance) -> None:
    credentials = home.identity.issue([ADDRESS, HOME_ROUTE])

    identity.check_handshake(credentials, home.directory)

    assert files(home.directory) == [identity.IDENTITY_FILE]


def test_a_server_key_touches_the_disk_only_encrypted_and_only_while_it_is_loaded(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[tuple[Path, bytes]] = []
    write = identity._temporary

    def watched(directory: Path, prefix: str, content: bytes) -> Path:
        path = write(directory, prefix, content)
        written.append((path, content))
        return path

    monkeypatch.setattr(identity, "_temporary", watched)

    server = home.serve()

    [(path, content)] = written
    assert path.parent == home.directory
    assert b"BEGIN ENCRYPTED PRIVATE KEY" in content
    assert b"BEGIN PRIVATE KEY" not in content
    assert not path.exists()
    assert files(home.directory) == [identity.IDENTITY_FILE]
    assert talk(server, home.phone(), ADDRESS).arrived == TOKEN


# Only the owner gives or changes an identity ---------------------------------


def test_an_instance_has_no_identity_until_the_owner_gives_it_one(tmp_path: Path) -> None:
    database = new_instance(tmp_path / "Pebbo Zuhause")
    directory = identity.default_directory(database.parent)

    with pytest.raises(identity.IdentityMissing):
        identity.load(database)
    with pytest.raises(identity.ChangeRefused):
        identity.confirm_change(database, "0000-0000-0000")

    assert not directory.exists()


def test_the_owners_code_gives_the_instance_its_identity_once(tmp_path: Path) -> None:
    database = new_instance(tmp_path / "Pebbo Zuhause")
    directory = identity.default_directory(database.parent)
    change = identity.request_change(database)
    assert change.replaces == "none"
    with pytest.raises(identity.IdentityMissing):
        identity.load(database)

    own = identity.confirm_change(database, f" {change.code.upper()} ")

    assert identity.load(database) == own
    assert files(directory) == [identity.IDENTITY_FILE]
    assert not vault.others_have_access(directory)
    assert not vault.others_have_access(directory / identity.IDENTITY_FILE)
    with pytest.raises(identity.ChangeRefused, match="No change"):
        identity.confirm_change(database, change.code)
    assert identity.load(database) == own


def test_a_wrong_code_changes_nothing_and_ends_the_request(home: Instance) -> None:
    change = identity.request_change(home.database)
    assert change.replaces == home.identity.fingerprint

    with pytest.raises(identity.ChangeRefused, match="not the code"):
        identity.confirm_change(home.database, "0000-0000-0000")
    with pytest.raises(identity.ChangeRefused, match="No change"):
        identity.confirm_change(home.database, change.code)

    assert identity.load(home.database) == home.identity
    assert files(home.directory) == [identity.IDENTITY_FILE]


def test_a_request_lasts_ten_minutes_and_ends_with_the_next_one(home: Instance) -> None:
    now = time.time()
    late = identity.request_change(home.database, now=now)
    with pytest.raises(identity.ChangeRefused, match="too old"):
        identity.confirm_change(home.database, late.code, now=now + identity.CHANGE_VALID)

    earlier = identity.request_change(home.database, now=now)
    later = identity.request_change(home.database, now=now)
    assert earlier.code != later.code
    with pytest.raises(identity.ChangeRefused, match="not the code"):
        identity.confirm_change(home.database, earlier.code, now=now)

    assert identity.load(home.database) == home.identity


def test_a_request_is_only_for_the_identity_it_saw(tmp_path: Path, home: Instance) -> None:
    database = new_instance(tmp_path / "Pebbo Büro")
    directory = identity.default_directory(database.parent)
    for_none = identity.request_change(database)
    placed = identity.Identity.generate()
    (directory / identity.IDENTITY_FILE).write_bytes(placed.document())
    with pytest.raises(identity.ChangeRefused, match="changed after"):
        identity.confirm_change(database, for_none.code)
    assert identity.load(database) == placed

    for_home = identity.request_change(home.database)
    (home.directory / identity.IDENTITY_FILE).write_bytes(placed.document())
    with pytest.raises(identity.ChangeRefused, match="changed after"):
        identity.confirm_change(home.database, for_home.code)
    assert identity.load(home.database) == placed


def damaged(document: bytes, how: str) -> bytes:
    content = json.loads(document)
    other = identity.Identity.generate()
    if how == "cut off":
        return document[: len(document) // 2]
    if how == "empty":
        return b""
    if how == "unknown version":
        content["version"] = identity.VERSION + 1
    elif how == "key of another instance":
        content["key"] = json.loads(other.document())["key"]
    elif how == "certificate of another instance":
        content["certificate"] = json.loads(other.document())["certificate"]
    elif how == "no key":
        del content["key"]
    elif how == "another curve":
        key = ec.generate_private_key(ec.SECP384R1())
        content["key"] = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode("ascii")
    return json.dumps(content).encode("utf-8")


@pytest.mark.parametrize(
    "how",
    [
        "cut off",
        "empty",
        "unknown version",
        "key of another instance",
        "certificate of another instance",
        "no key",
        "another curve",
    ],
)
def test_a_damaged_identity_is_reported_and_only_the_owner_replaces_it(home: Instance, how: str) -> None:
    path = home.directory / identity.IDENTITY_FILE
    broken = damaged(path.read_bytes(), how)
    path.write_bytes(broken)

    with pytest.raises(identity.IdentityDamaged, match="not replaced"):
        identity.load(home.database)
    assert path.read_bytes() == broken

    change = identity.request_change(home.database)
    assert change.replaces == "damaged"
    assert path.read_bytes() == broken
    own = identity.confirm_change(home.database, change.code)

    assert identity.load(home.database) == own
    assert own.fingerprint != home.identity.fingerprint
    assert files(home.directory) == [identity.IDENTITY_FILE]


def test_a_request_for_a_damaged_identity_is_not_for_another_one(home: Instance) -> None:
    path = home.directory / identity.IDENTITY_FILE
    path.write_bytes(b"damaged")
    change = identity.request_change(home.database)
    path.write_bytes(b"damaged otherwise")

    with pytest.raises(identity.ChangeRefused, match="changed after"):
        identity.confirm_change(home.database, change.code)

    assert path.read_bytes() == b"damaged otherwise"


def test_a_changed_identity_ends_the_trust_of_before(home: Instance) -> None:
    """The way to withdraw an identity: phones of before must be paired again, and copies of the
    earlier certificates are worth nothing to a phone that was paired since."""
    before = home.identity
    paired_before = home.phone()
    kept_copy = home.serve()
    earlier_key = key_material((home.directory / identity.IDENTITY_FILE).read_bytes())

    after = give_identity(home.database)
    changed = Instance(home.database, after)

    assert after.fingerprint != before.fingerprint
    assert identity.load(home.database) == after
    assert reason(talk(changed.serve(), paired_before, ADDRESS)) in UNKNOWN_ISSUER
    assert reason(talk(kept_copy, changed.phone(), ADDRESS)) in UNKNOWN_ISSUER
    assert talk(changed.serve(), changed.phone(), ADDRESS).arrived == TOKEN
    # The identity of before is gone from its place, not kept next to the new one.
    assert files(home.directory) == [identity.IDENTITY_FILE]
    stored = (home.directory / identity.IDENTITY_FILE).read_bytes()
    assert not any(line in stored for line in earlier_key)


def link_directory(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))  # Needs no privilege, unlike a link.
    else:
        link.symlink_to(target, target_is_directory=True)


def test_a_link_in_the_place_of_the_identity_is_not_followed(tmp_path: Path, home: Instance) -> None:
    """Otherwise one instance would read, use up and clean what belongs to another, whose database
    it has not locked."""
    change = identity.request_change(home.database)
    never_in_place = identity.Identity.generate().document()
    (home.directory / ".identity-killed").write_bytes(never_in_place)
    theirs = files(home.directory)
    other = new_instance(tmp_path / "Pebbo Büro")
    link_directory(identity.default_directory(other.parent), home.directory)

    with pytest.raises(identity.IdentityError, match="link"):
        identity.load(other)
    with pytest.raises(identity.IdentityError, match="link"):
        identity.request_change(other)
    for code in ("0000-0000-0000", change.code):
        with pytest.raises(identity.IdentityError, match="link") as refused:
            identity.confirm_change(other, code)
        assert not isinstance(refused.value, identity.ChangeRefused)

    # The instance the link leads to has everything it had, and its request still works.
    assert files(home.directory) == theirs
    assert (home.directory / ".identity-killed").read_bytes() == never_in_place
    assert identity.load(home.database) == home.identity
    assert identity.confirm_change(home.database, change.code).fingerprint != home.identity.fingerprint


def test_a_database_that_is_a_link_to_another_instance_is_not_used(tmp_path: Path, home: Instance) -> None:
    """Its write lock and its hold would be those of the other instance."""
    other = tmp_path / "Pebbo Büro" / "pebbo.sqlite3"
    other.parent.mkdir()
    try:
        other.symlink_to(home.database)
    except OSError:
        pytest.skip("This account may not create links to files.")

    for attempt in (
        lambda: identity.load(other),
        lambda: identity.request_change(other),
        lambda: identity.confirm_change(other, "0000-0000-0000"),
    ):
        with pytest.raises(identity.IdentityError, match="link"):
            attempt()

    assert files(other.parent) == ["pebbo.sqlite3"]
    assert files(home.directory) == [identity.IDENTITY_FILE]


def rights(directory: Path) -> str:
    """Who may use a directory, as the system records it."""
    if sys.platform == "win32":
        return vault._access_list(directory)
    return oct(directory.stat().st_mode)


def open_to_others(directory: Path) -> None:
    """A directory as a copy or a file manager makes it: with the rights of the one above, or for all."""
    directory.mkdir()
    if sys.platform != "win32":
        os.chmod(directory, 0o755)  # noqa: S103 (the unsafe rights are what is tested)
    assert not vault.is_private_directory(directory)


def test_a_directory_that_is_not_kept_for_this_user_gets_no_identity_and_keeps_its_rights(
    tmp_path: Path,
) -> None:
    database = new_instance(tmp_path / "Pebbo Zuhause")
    directory = identity.default_directory(database.parent)
    open_to_others(directory)
    before = rights(directory)

    with pytest.raises(identity.IdentityExposed, match="not closed to other users"):
        identity.request_change(database)

    assert files(directory) == []
    assert rights(directory) == before


def test_an_identity_in_a_directory_that_is_not_kept_for_this_user_is_not_used(home: Instance) -> None:
    """As after copying the data directory by hand on Windows, where a copy takes the rights of
    the directory it is put into."""
    change = identity.request_change(home.database)
    kept = home.directory.with_name("identity of before")
    home.directory.rename(kept)
    open_to_others(home.directory)
    for path in kept.iterdir():
        shutil.copy(path, home.directory / path.name)
    before = rights(home.directory)

    with pytest.raises(identity.IdentityExposed):
        identity.load(home.database)
    (home.directory / ".identity-killed").write_bytes(b"synthetic")
    with pytest.raises(identity.IdentityExposed):
        identity.confirm_change(home.database, change.code)
    with pytest.raises(identity.IdentityExposed):
        identity.request_change(home.database)

    # Nothing in it was read, used up or cleaned.
    assert files(home.directory) == [".identity-killed", identity.CHANGE_FILE, identity.IDENTITY_FILE]
    assert rights(home.directory) == before
    # In the directory that was made for it, the same file is the identity again.
    shutil.rmtree(home.directory)
    kept.rename(home.directory)
    assert identity.load(home.database) == home.identity


def test_a_directory_the_file_system_does_not_keep_private_is_not_left_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As on a drive without access rights, which accepts the request for them without a word."""
    database = new_instance(tmp_path / "Pebbo Zuhause")
    monkeypatch.setattr(vault, "is_private_directory", lambda _path: False)

    with pytest.raises(identity.IdentityExposed):
        identity.request_change(database)

    assert files(database.parent) == ["pebbo.sqlite3"]


def another_application(directory: Path) -> list[str]:
    """A private directory of some other program, with a file that looks like one left here."""
    vault.private_directory(directory)
    (directory / "notes.txt").write_bytes(b"synthetic")
    left = directory / ".server-left"
    left.write_bytes(b"synthetic")
    long_ago = time.time() - 2 * 3600
    os.utime(left, (long_ago, long_ago))
    return files(directory)


@pytest.mark.parametrize("target", ["another application", "another instance"])
def test_a_server_certificate_is_not_loaded_through_a_link(
    tmp_path: Path, home: Instance, target: str
) -> None:
    """Also when the directory became a link after the identity was read."""
    foreign = tmp_path / "Andere Anwendung" if target == "another application" else home.directory
    if target == "another application":
        another_application(foreign)
    else:
        left = home.directory / ".server-left"
        left.write_bytes(b"synthetic")
        os.utime(left, (time.time() - 2 * 3600,) * 2)
    theirs = files(foreign)
    other = new_instance(tmp_path / "Pebbo Büro")
    linked = identity.default_directory(other.parent)
    link_directory(linked, foreign)
    credentials = identity.Identity.generate().issue([ADDRESS])

    with pytest.raises(identity.IdentityError, match="link"):
        credentials.server_context(linked)
    with pytest.raises(identity.IdentityError, match="link"):
        identity.check_handshake(credentials, linked)

    # Nothing was removed there and nothing was put there.
    assert files(foreign) == theirs


def test_a_server_certificate_is_not_loaded_in_a_directory_that_is_open_to_others(
    tmp_path: Path, home: Instance
) -> None:
    credentials = home.identity.issue([ADDRESS])
    kept = home.directory.with_name("identity of before")
    home.directory.rename(kept)
    open_to_others(home.directory)
    shutil.copy(kept / identity.IDENTITY_FILE, home.directory / identity.IDENTITY_FILE)
    left = home.directory / ".server-left"
    left.write_bytes(b"synthetic")
    os.utime(left, (time.time() - 2 * 3600,) * 2)
    before = rights(home.directory)

    with pytest.raises(identity.IdentityExposed):
        credentials.server_context(home.directory)
    with pytest.raises(identity.IdentityExposed):
        identity.check_handshake(credentials, home.directory)

    assert files(home.directory) == [".server-left", identity.IDENTITY_FILE]
    assert rights(home.directory) == before
    # Where there is no identity directory, none is made for a server certificate.
    nowhere = tmp_path / "Pebbo Büro" / "identity"
    with pytest.raises(identity.IdentityMissing):
        credentials.server_context(nowhere)
    assert not nowhere.parent.exists()


def test_a_link_in_the_place_of_the_identity_file_is_not_read_for_a_request(
    tmp_path: Path, home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request is bound to what stands in the place: for a link that is the link, not its target."""
    theirs = tmp_path / "Andere Anwendung" / "theirs.bin"
    theirs.parent.mkdir()
    theirs.write_bytes(b"of another application")
    path = home.directory / identity.IDENTITY_FILE
    path.unlink()
    try:
        path.symlink_to(theirs)
    except OSError:
        # This account may not create links to files: a file that every check takes for one.
        path.write_bytes(theirs.read_bytes())
        is_link = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda self: self == path or is_link(self))

    change = identity.request_change(home.database)

    assert change.replaces == "damaged"
    seen = json.loads((home.directory / identity.CHANGE_FILE).read_bytes())["seen"]
    assert seen != f"damaged:{hashlib.sha256(theirs.read_bytes()).hexdigest()}"
    own = identity.confirm_change(home.database, change.code)
    monkeypatch.undo()
    assert theirs.read_bytes() == b"of another application"
    assert identity.load(home.database) == own


# A restored instance ---------------------------------------------------------


def hold(database: Path, state: str) -> None:
    """Mark a database as restored from a backup, as ``pebbo.setup.restore`` does."""
    with closing(sqlite3.connect(database)) as db, db:
        db.executescript(restored.SCHEMA)
        restored.mark_in(db, time.time() - DAY, time.time())
        restored.set_state(db, state, time.time() if state == "released" else None)  # type: ignore[arg-type]


@pytest.mark.parametrize("state", ["unfinished", "review"])
def test_an_instance_that_waits_for_its_release_neither_uses_nor_gets_an_identity(
    home: Instance, state: str
) -> None:
    """Also not the one somebody put into its directory: the trust of before does not come back
    before the owner has reviewed what was restored."""
    change = identity.request_change(home.database)
    hold(home.database, state)

    with pytest.raises(identity.IdentityHeld, match="not released"):
        identity.load(home.database)
    with pytest.raises(identity.IdentityHeld):
        identity.request_change(home.database)
    with pytest.raises(identity.IdentityHeld):
        identity.confirm_change(home.database, change.code)

    # Nothing was touched: the file is as it was, and so is the request.
    assert files(home.directory) == [identity.CHANGE_FILE, identity.IDENTITY_FILE]
    hold(home.database, "released")
    assert identity.load(home.database) == home.identity


def test_an_unfinished_restore_is_held_by_its_directory_alone(tmp_path: Path) -> None:
    work = restored.work_directory(tmp_path / "Pebbo Kopie")
    database = new_unchecked_instance(work)
    assert restored.is_work_directory(work)

    with pytest.raises(identity.IdentityHeld):
        identity.load(database)
    with pytest.raises(identity.IdentityHeld):
        identity.request_change(database)
    with pytest.raises(identity.IdentityHeld):
        identity.confirm_change(database, "0000-0000-0000")

    assert files(work) == ["pebbo.sqlite3"]


def test_a_relative_path_into_an_unfinished_restore_is_held_as_well(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = restored.work_directory(tmp_path / "Pebbo Kopie")
    new_unchecked_instance(work)
    monkeypatch.chdir(work)

    with pytest.raises(identity.IdentityHeld):
        identity.load(Path("pebbo.sqlite3"))
    with pytest.raises(identity.IdentityHeld):
        identity.request_change(Path("pebbo.sqlite3"))

    assert files(work) == ["pebbo.sqlite3"]


def new_unchecked_instance(data_dir: Path) -> Path:
    """A database where ``Store`` itself refuses to make one."""
    data_dir.mkdir(parents=True)
    database = data_dir / "pebbo.sqlite3"
    sqlite3.connect(database).close()
    return database


def test_a_restored_backup_brings_no_identity_and_gets_a_new_one_only_after_its_release(
    tmp_path: Path, home: Instance
) -> None:
    """The real path: ``pebbo backup create``, ``restore``, ``review`` and ``release``."""
    password_file, target = tmp_path / "password.txt", tmp_path / "usb" / "pebbo.backup"
    password_file.write_text(PASSWORD + "\n", encoding="utf-8")
    target.parent.mkdir()
    assert backup.create(home.database.parent, target, {}, password_file).ok
    into = tmp_path / "Pebbo Kopie"

    assert restore.restore(target, into, password_file).ok

    copy = into / "pebbo.sqlite3"
    directory = identity.default_directory(into)
    assert not directory.exists()
    with pytest.raises(identity.IdentityHeld):
        identity.load(copy)
    with pytest.raises(identity.IdentityHeld):
        identity.request_change(copy)
    assert not directory.exists()
    # Putting the identity of before next to it does not bring it back either.
    shutil.copytree(home.directory, directory)
    with pytest.raises(identity.IdentityHeld):
        identity.load(copy)
    shutil.rmtree(directory)

    review = restore.review(into, {})
    code = re.search(r"--reviewed (\S+)", review.next[0])
    assert code
    assert restore.release(into, code[1]).ok

    with pytest.raises(identity.IdentityMissing):
        identity.load(copy)
    restored_instance = Instance(copy, give_identity(copy))
    assert restored_instance.identity.fingerprint != home.identity.fingerprint
    assert reason(talk(restored_instance.serve(), home.phone(), ADDRESS)) in UNKNOWN_ISSUER
    assert talk(restored_instance.serve(), restored_instance.phone(), ADDRESS).arrived == TOKEN


def test_a_database_that_is_missing_or_cannot_be_read_gives_no_identity(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody can tell then whether the instance waits for its release."""
    moved = home.database.with_name("moved.sqlite3")
    home.database.rename(moved)
    with pytest.raises(identity.IdentityError, match="cannot be opened"):
        identity.load(home.database)
    assert files(home.database.parent) == [identity.IDENTITY_DIR, "moved.sqlite3"]
    moved.rename(home.database)

    def impatient(database: Path) -> sqlite3.Connection:
        return sqlite3.connect(f"{database.absolute().as_uri()}?mode=ro", uri=True, timeout=0.1)

    monkeypatch.setattr(vault, "read_only", impatient)
    with closing(sqlite3.connect(home.database, isolation_level=None)) as db:
        db.execute("BEGIN EXCLUSIVE")
        with pytest.raises(identity.IdentityError, match="cannot be read") as unknown:
            identity.load(home.database)
        db.execute("ROLLBACK")
    assert not isinstance(unknown.value, identity.IdentityMissing | identity.IdentityHeld)

    home.database.write_bytes(b"not a database, " * 64)
    with pytest.raises(identity.IdentityError, match="cannot be read"):
        identity.load(home.database)
    with pytest.raises(identity.IdentityError, match="cannot be"):
        identity.request_change(home.database)
    assert files(home.directory) == [identity.IDENTITY_FILE]


# One change at a time -------------------------------------------------------


@contextmanager
def write_lock(database: Path) -> Iterator[None]:
    """What another process does while it changes the instance: it holds the database's write lock."""
    with closing(sqlite3.connect(database, isolation_level=None)) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            yield
        finally:
            db.execute("ROLLBACK")


def in_background(work: Callable[[], Any]) -> tuple[threading.Thread, list[Any]]:
    """Run ``work`` in a thread. The list gets its result, or the error it raised."""
    outcome: list[Any] = []

    def run() -> None:
        try:
            outcome.append(work())
        except Exception as error:
            outcome.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, outcome


def test_a_change_waits_for_the_write_lock_of_the_database(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(identity, "WAIT_SECONDS", 0.2)
    with write_lock(home.database), pytest.raises(identity.IdentityError, match="in use"):
        identity.request_change(home.database)
    assert files(home.directory) == [identity.IDENTITY_FILE]

    change = identity.request_change(home.database)
    with write_lock(home.database), pytest.raises(identity.IdentityError, match="in use"):
        identity.confirm_change(home.database, change.code)

    # Nothing was changed: the identity is in place, and so is the request, which still works.
    assert identity.load(home.database) == home.identity
    assert files(home.directory) == [identity.CHANGE_FILE, identity.IDENTITY_FILE]
    assert identity.confirm_change(home.database, change.code).fingerprint != home.identity.fingerprint


# What a second process runs while it changes the instance: it takes the write lock of the database
# named as its argument, says so, and keeps the lock until its input ends.
OTHER_PROCESS = """
import sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute("BEGIN IMMEDIATE")
print("locked", flush=True)
sys.stdin.read()
db.execute("ROLLBACK")
"""


def test_a_change_waits_for_another_process_as_well(home: Instance, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lock is the database's own, so it also holds between two processes of one instance."""
    monkeypatch.setattr(identity, "WAIT_SECONDS", 0.2)
    change = identity.request_change(home.database)
    other = subprocess.Popen(  # noqa: S603
        [sys.executable, "-I", "-c", OTHER_PROCESS, str(home.database)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert other.stdout is not None
        assert other.stdout.readline().strip() == "locked"
        with pytest.raises(identity.IdentityError, match="in use"):
            identity.request_change(home.database)
        with pytest.raises(identity.IdentityError, match="in use"):
            identity.confirm_change(home.database, change.code)
        assert files(home.directory) == [identity.CHANGE_FILE, identity.IDENTITY_FILE]
    finally:
        other.communicate(timeout=30)
    assert other.returncode == 0

    # The request of before the other process is still the one that is open.
    assert identity.confirm_change(home.database, change.code).fingerprint != home.identity.fingerprint


def test_a_request_during_a_change_sees_its_result_and_not_the_identity_of_before(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise both would replace the same identity, and each would report its own as the one."""
    first = identity.request_change(home.database)
    generate = identity.Identity.generate
    replacing, go_on = threading.Event(), threading.Event()

    def paused(now: float | None = None) -> identity.Identity:
        if not replacing.is_set():
            replacing.set()  # The first change has taken its request and checked the identity.
            assert go_on.wait(30)
        return generate(now)

    monkeypatch.setattr(identity.Identity, "generate", paused)
    confirming, confirmed = in_background(lambda: identity.confirm_change(home.database, first.code))
    assert replacing.wait(30)

    requesting, requested = in_background(lambda: identity.request_change(home.database))
    requesting.join(0.3)
    assert requesting.is_alive(), "The request did not wait for the change."
    assert files(home.directory) == [identity.IDENTITY_FILE]
    go_on.set()
    confirming.join(30)
    requesting.join(30)

    [after_first], [second] = confirmed, requested
    assert isinstance(after_first, identity.Identity)
    assert isinstance(second, identity.Change)
    assert second.replaces == after_first.fingerprint
    assert identity.load(home.database) == after_first
    after_second = identity.confirm_change(home.database, second.code)
    assert identity.load(home.database) == after_second
    assert files(home.directory) == [identity.IDENTITY_FILE]


def test_one_code_gives_one_identity_also_when_it_is_used_twice_at_once(home: Instance) -> None:
    change = identity.request_change(home.database)
    together = threading.Barrier(2)

    def confirm() -> identity.Identity:
        together.wait(30)
        return identity.confirm_change(home.database, change.code)

    attempts = [in_background(confirm) for _attempt in range(2)]
    for thread, _outcome in attempts:
        thread.join(30)

    outcomes = [outcome[0] for _thread, outcome in attempts]
    [given] = [outcome for outcome in outcomes if isinstance(outcome, identity.Identity)]
    [refused] = [outcome for outcome in outcomes if not isinstance(outcome, identity.Identity)]
    assert isinstance(refused, identity.ChangeRefused)
    assert identity.load(home.database) == given
    assert files(home.directory) == [identity.IDENTITY_FILE]


def test_a_change_needs_the_database_of_the_instance_and_writes_nothing_to_it(
    tmp_path: Path, home: Instance
) -> None:
    nowhere = tmp_path / "Pebbo Nirgends" / "pebbo.sqlite3"
    with pytest.raises(identity.IdentityError, match="cannot be opened"):
        identity.request_change(nowhere)
    with pytest.raises(identity.IdentityError, match="cannot be opened"):
        identity.confirm_change(nowhere, "0000-0000-0000")
    assert not nowhere.parent.exists()

    before = home.database.read_bytes()
    give_identity(home.database)

    assert home.database.read_bytes() == before
    assert files(home.database.parent) == [identity.IDENTITY_DIR, "pebbo.sqlite3"]


# Failures while writing ------------------------------------------------------


def disk_full(*_arguments: Any, **_options: Any) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


def drive_gone(*_arguments: Any, **_options: Any) -> None:
    raise OSError(errno.EIO, "Input/output error")


def no_room_for_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """A file cannot be written completely. Directories are confirmed as before.

    Where a directory is confirmed with the same call as a file, as on Linux, failing every such
    call would be another case: the one of :func:`nothing_reaches_the_disk`.
    """
    confirm = os.fsync

    def full(handle: int) -> None:
        if stat.S_ISDIR(os.fstat(handle).st_mode):
            return confirm(handle)
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)


def nothing_reaches_the_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither a file nor a directory is confirmed, on every system."""
    monkeypatch.setattr(os, "fsync", disk_full)
    monkeypatch.setattr(vault, "sync_directory", drive_gone)


def test_a_new_identity_that_could_not_be_written_leaves_no_key_behind(
    tmp_path: Path, home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    fresh = new_instance(tmp_path / "Pebbo Büro")
    first, change = identity.request_change(fresh), identity.request_change(home.database)
    no_room_for_files(monkeypatch)

    with pytest.raises(identity.IdentityError, match="could not be written") as failed:
        identity.confirm_change(fresh, first.code)
    assert not failed.value.left_behind
    with pytest.raises(identity.IdentityError, match="could not be written"):
        identity.confirm_change(home.database, change.code)

    assert files(identity.default_directory(fresh.parent)) == []
    assert files(home.directory) == [identity.IDENTITY_FILE]
    assert identity.load(home.database) == home.identity


def test_a_request_or_a_server_certificate_that_could_not_be_written_leaves_nothing_behind(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    credentials = home.identity.issue([ADDRESS])
    no_room_for_files(monkeypatch)

    with pytest.raises(identity.IdentityError, match="could not be written"):
        identity.request_change(home.database)
    with pytest.raises(identity.IdentityError, match="could not be written"):
        credentials.server_context(home.directory)

    assert files(home.directory) == [identity.IDENTITY_FILE]
    with pytest.raises(identity.ChangeRefused, match="No change"):
        identity.confirm_change(home.database, "0000-0000-0000")


def held_open(prefix: str) -> Callable[[Path], bool]:
    """Files with this prefix cannot be removed, as while a virus scanner has them open."""
    discard = identity._discard
    return lambda path: False if path.name.startswith(prefix) and path.exists() else discard(path)


def in_use(_source: Any, _target: Any) -> None:
    raise PermissionError(errno.EACCES, "The file is in use")


def test_a_file_that_could_not_be_removed_either_is_named_as_left_behind(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_room_for_files(monkeypatch)
    monkeypatch.setattr(identity, "_discard", held_open(".change-"))

    with pytest.raises(identity.IdentityError, match="could not be removed") as failed:
        identity.request_change(home.database)

    assert failed.value.left_behind
    monkeypatch.undo()
    with pytest.raises(identity.IdentityError) as clean:
        identity.confirm_change(home.database, "0000-0000-0000")
    assert not clean.value.left_behind


def test_a_key_that_can_neither_take_its_place_nor_be_removed_is_reported_and_removed_next_time(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both fail together while another program has the new file open."""
    change = identity.request_change(home.database)
    monkeypatch.setattr(os, "replace", in_use)
    monkeypatch.setattr(identity, "_discard", held_open(".identity-"))

    with pytest.raises(identity.IdentityError, match="as it was") as failed:
        identity.confirm_change(home.database, change.code)

    # Not reported as cleaned up: a key that never came into use is still there, for this user only.
    assert failed.value.left_behind
    assert "could not be removed" in str(failed.value)
    assert "key" in str(failed.value)
    [left] = [path for path in home.directory.iterdir() if path.name.startswith(".identity-")]
    assert not vault.others_have_access(left)
    assert str(left) not in str(failed.value) and left.name not in str(failed.value)
    assert identity.load(home.database) == home.identity
    # The next change that gets the write lock removes it.
    monkeypatch.undo()
    later = identity.request_change(home.database)
    assert files(home.directory) == [identity.CHANGE_FILE, identity.IDENTITY_FILE]
    assert identity.confirm_change(home.database, later.code).fingerprint != home.identity.fingerprint


def test_a_request_that_can_neither_be_stored_nor_removed_is_reported_as_left(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "replace", in_use)
    monkeypatch.setattr(identity, "_discard", held_open(".change-"))
    with pytest.raises(identity.IdentityError, match="could not be removed") as unstored:
        identity.request_change(home.database)
    assert unstored.value.left_behind
    monkeypatch.undo()

    # Stored, but the disk did not confirm it, and it cannot be taken back.
    monkeypatch.setattr(vault, "sync_directory", drive_gone)
    monkeypatch.setattr(identity, "_discard", held_open(identity.CHANGE_FILE))
    with pytest.raises(identity.IdentityError, match="could not be removed") as unconfirmed:
        identity.request_change(home.database)
    assert unconfirmed.value.left_behind
    assert "nobody can confirm it" in str(unconfirmed.value)
    assert not unconfirmed.value.request_open
    monkeypatch.undo()

    # Nobody has its code. The next request replaces it and cleans up.
    assert identity.request_change(home.database).replaces == home.identity.fingerprint
    assert files(home.directory) == [identity.CHANGE_FILE, identity.IDENTITY_FILE]


@pytest.mark.parametrize(
    "failing", ["written", "put in place", "confirmed by the disk", "written or confirmed"]
)
def test_a_request_that_could_not_be_stored_ends_the_one_before_it(
    home: Instance, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """Otherwise the owner is told that the request failed, and the code of the earlier one still
    changes the identity."""
    earlier = identity.request_change(home.database)
    if failing == "written":
        no_room_for_files(monkeypatch)
    elif failing == "put in place":
        monkeypatch.setattr(os, "replace", in_use)
    elif failing == "confirmed by the disk":
        monkeypatch.setattr(vault, "sync_directory", drive_gone)
    else:
        nothing_reaches_the_disk(monkeypatch)

    with pytest.raises(identity.IdentityError) as failed:
        identity.request_change(home.database)

    monkeypatch.undo()
    assert files(home.directory) == [identity.IDENTITY_FILE]
    with pytest.raises(identity.ChangeRefused, match="No change"):
        identity.confirm_change(home.database, earlier.code)
    assert identity.load(home.database) == home.identity
    assert not failed.value.left_behind
    assert not failed.value.request_open
    assert "No request is open" in str(failed.value)
    # Only a disk that confirmed the withdrawal keeps it over a power failure.
    unconfirmed = failing in ("confirmed by the disk", "written or confirmed")
    assert ("power failure" in str(failed.value)) == unconfirmed


def test_an_earlier_request_that_cannot_be_withdrawn_is_reported_as_still_valid(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As while another program has its file open. Saying nothing would pass it off as ended."""
    earlier = identity.request_change(home.database)
    monkeypatch.setattr(identity, "_discard", held_open(identity.CHANGE_FILE))

    with pytest.raises(identity.IdentityError, match="could not be withdrawn") as failed:
        identity.request_change(home.database)

    assert failed.value.request_open
    assert "still be used" in str(failed.value)
    assert not failed.value.left_behind
    monkeypatch.undo()
    # No second request was made next to it, and what the message says is true.
    assert files(home.directory) == [identity.CHANGE_FILE, identity.IDENTITY_FILE]
    assert identity.confirm_change(home.database, earlier.code).fingerprint != home.identity.fingerprint


def test_a_repeated_confirmation_removes_the_key_the_first_one_could_not_remove(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    change = identity.request_change(home.database)
    monkeypatch.setattr(os, "replace", in_use)
    monkeypatch.setattr(identity, "_discard", held_open(".identity-"))
    with pytest.raises(identity.IdentityError, match="could not be removed") as failed:
        identity.confirm_change(home.database, change.code)
    assert failed.value.left_behind
    monkeypatch.undo()
    assert [name for name in files(home.directory) if name.startswith(".identity-")]

    # The owner tries the same code again. The request is used up, and the key is removed.
    with pytest.raises(identity.ChangeRefused, match="No change") as again:
        identity.confirm_change(home.database, change.code)

    assert not again.value.left_behind
    assert files(home.directory) == [identity.IDENTITY_FILE]
    assert identity.load(home.database) == home.identity


def test_a_request_whose_file_cannot_be_taken_is_not_reported_as_missing(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    change = identity.request_change(home.database)
    monkeypatch.setattr(os, "rename", in_use)

    with pytest.raises(identity.IdentityError, match="could not be read") as failed:
        identity.confirm_change(home.database, change.code)

    assert "No change" not in str(failed.value)
    assert failed.value.request_open
    monkeypatch.undo()
    assert identity.load(home.database) == home.identity
    assert identity.confirm_change(home.database, change.code).fingerprint != home.identity.fingerprint


def test_a_key_that_stays_held_stops_every_later_change_and_is_named_each_time(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another program keeps the file open for longer than one attempt."""
    change = identity.request_change(home.database)
    monkeypatch.setattr(identity, "_discard", held_open(".identity-"))
    with monkeypatch.context() as first:
        first.setattr(os, "replace", in_use)
        with pytest.raises(identity.IdentityError, match="could not be removed"):
            identity.confirm_change(home.database, change.code)
    [left] = [path for path in home.directory.iterdir() if path.name.startswith(".identity-")]

    for attempt in (
        lambda: identity.confirm_change(home.database, change.code),
        lambda: identity.request_change(home.database),
        lambda: identity.confirm_change(home.database, "0000-0000-0000"),
    ):
        with pytest.raises(identity.IdentityError, match="could not be removed") as stopped:
            attempt()
        # Not passed off as removed, and not as an ordinary refusal either.
        assert stopped.value.left_behind
        assert not isinstance(stopped.value, identity.ChangeRefused)
        assert "key" in str(stopped.value)
        assert left.name not in str(stopped.value) and str(home.directory.parent) not in str(stopped.value)
        # Nothing new was begun next to it.
        assert files(home.directory) == [left.name, identity.IDENTITY_FILE]
        assert identity.load(home.database) == home.identity

    # Once the other program lets go, the next request removes it.
    monkeypatch.undo()
    later = identity.request_change(home.database)
    assert files(home.directory) == [identity.CHANGE_FILE, identity.IDENTITY_FILE]
    assert identity.confirm_change(home.database, later.code).fingerprint != home.identity.fingerprint


@pytest.mark.parametrize("confirmed", [True, False])
def test_a_first_identity_whose_second_name_stays_is_reported_as_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, confirmed: bool
) -> None:
    """Where a first identity takes its place under a second name, as on Linux, the first name
    can stay. It leads to the key of the identity that is in use."""
    database = new_instance(tmp_path / "Pebbo Büro")
    directory = identity.default_directory(database.parent)
    change = identity.request_change(database)
    try:
        os.link(database, tmp_path / "second name")
    except OSError:
        pytest.skip("This file system gives a file no second name.")
    monkeypatch.setattr("pebbo.files.sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(identity, "_discard", held_open(".identity-"))
    if not confirmed:
        monkeypatch.setattr(vault, "sync_directory", drive_gone)

    try:
        identity.confirm_change(database, change.code)
    except identity.IdentityError as error:
        done = error
    else:
        pytest.fail("The file that stayed was not reported.")

    assert done.left_behind
    assert isinstance(done, identity.ChangeInPlace)
    assert isinstance(done, identity.ChangeUnclear) == (not confirmed)
    assert not isinstance(done, identity.ChangeRefused)
    assert "in place" in str(done) and "as it was" not in str(done)
    assert "second name" in str(done)
    in_place = identity.load(database)
    assert done.fingerprint == in_place.fingerprint
    [left] = [path for path in directory.iterdir() if path.name.startswith(".identity-")]
    assert left.read_bytes() == (directory / identity.IDENTITY_FILE).read_bytes()
    assert left.name not in str(done) and str(tmp_path) not in str(done)
    # While it stays, the next attempt does not call it the key of an identity that never was used.
    with pytest.raises(identity.IdentityError, match="could not be removed") as stopped:
        identity.request_change(database)
    assert stopped.value.left_behind
    assert "the one in place" in str(stopped.value)

    monkeypatch.undo()
    identity.request_change(database)
    assert files(directory) == [identity.CHANGE_FILE, identity.IDENTITY_FILE]
    assert identity.load(database) == in_place


def test_a_request_that_cannot_be_looked_at_is_reported_as_possibly_open(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As in a directory this user may list but not look into: nobody can tell whether a request
    is open, so it is not reported as none."""
    change = identity.request_change(home.database)
    (home.directory / ".identity-killed").write_bytes(identity.Identity.generate().document())
    monkeypatch.setattr(identity, "_discard", held_open(".identity-"))
    for name in ("stat", "lstat"):
        look = getattr(os, name)

        def closed(path: Any, *arguments: Any, look: Any = look, **options: Any) -> Any:
            if isinstance(path, str | os.PathLike) and Path(path).name == identity.CHANGE_FILE:
                raise PermissionError(errno.EACCES, "Permission denied", str(path))
            return look(path, *arguments, **options)

        monkeypatch.setattr(os, name, closed)

    for attempt in (
        lambda: identity.request_change(home.database),
        lambda: identity.confirm_change(home.database, change.code),
    ):
        with pytest.raises(identity.IdentityError, match="could not be removed") as stopped:
            attempt()
        assert stopped.value.request_open
        assert "cannot be told" in str(stopped.value)
        assert str(home.directory.parent) not in str(stopped.value)

    monkeypatch.undo()
    assert identity.confirm_change(home.database, change.code).fingerprint != home.identity.fingerprint


def test_a_leftover_that_a_repeated_confirmation_removes_is_confirmed_by_the_disk(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when the attempt then ends because no request is open."""
    (home.directory / ".identity-killed").write_bytes(identity.Identity.generate().document())
    confirmed: list[Path] = []
    monkeypatch.setattr(vault, "sync_directory", confirmed.append)

    with pytest.raises(identity.ChangeRefused, match="No change"):
        identity.confirm_change(home.database, "0000-0000-0000")

    assert files(home.directory) == [identity.IDENTITY_FILE]
    assert confirmed == [home.directory]


def test_a_sentence_is_added_to_an_error_of_any_kind() -> None:
    """Also to one that is not made from a message."""
    in_place = identity.ChangeInPlace("0" * 64, second_name_left=True)
    for error in (identity.IdentityExposed(), in_place, identity.ChangeRefused("Refused.")):
        told = identity._adding(error, "One more sentence.")
        assert type(told) is type(error)
        assert str(told) == f"{error} One more sentence."
        assert (told.left_behind, told.request_open) == (error.left_behind, error.request_open)
    assert identity._adding(in_place, "One more sentence.").fingerprint == "0" * 64  # type: ignore[attr-defined]


def test_a_request_that_is_open_next_to_a_held_file_is_reported_as_open(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    earlier = identity.request_change(home.database)
    (home.directory / ".identity-killed").write_bytes(identity.Identity.generate().document())
    monkeypatch.setattr(identity, "_discard", held_open(".identity-"))

    for attempt in (
        lambda: identity.request_change(home.database),
        lambda: identity.confirm_change(home.database, earlier.code),
    ):
        with pytest.raises(identity.IdentityError, match="could not be removed") as stopped:
            attempt()
        assert stopped.value.left_behind
        assert stopped.value.request_open
        assert "stays open" in str(stopped.value)

    monkeypatch.undo()
    assert files(home.directory) == [".identity-killed", identity.CHANGE_FILE, identity.IDENTITY_FILE]
    assert identity.confirm_change(home.database, earlier.code).fingerprint != home.identity.fingerprint
    assert files(home.directory) == [identity.IDENTITY_FILE]


def test_a_used_request_whose_file_stays_held_is_not_reported_as_removed(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    change = identity.request_change(home.database)
    monkeypatch.setattr(identity, "_discard", held_open(".claimed-"))

    with pytest.raises(identity.IdentityError, match="used up") as used:
        identity.confirm_change(home.database, change.code)
    assert used.value.left_behind
    assert not used.value.request_open
    assert identity.load(home.database) == home.identity
    # It holds a hash and no key, and the message of the next attempt says which of the two.
    with pytest.raises(identity.IdentityError, match="could not be removed") as stopped:
        identity.request_change(home.database)
    assert stopped.value.left_behind
    assert "holds no key" in str(stopped.value)
    [left] = [name for name in files(home.directory) if name != identity.IDENTITY_FILE]
    assert left.startswith(".claimed-")

    monkeypatch.undo()
    with pytest.raises(identity.ChangeRefused, match="No change"):
        identity.confirm_change(home.database, change.code)
    assert files(home.directory) == [identity.IDENTITY_FILE]


def test_only_files_this_module_writes_are_removed_as_leftovers(tmp_path: Path, home: Instance) -> None:
    """A directory or a link with such a name was put there by someone else."""
    foreign = tmp_path / "Andere Anwendung"
    theirs = another_application(foreign)
    folder = home.directory / ".identity-folder"
    folder.mkdir()
    (folder / "notes.txt").write_bytes(b"synthetic")
    link_directory(home.directory / ".claimed-link", foreign)
    here = files(home.directory)

    own = give_identity(home.database)

    assert files(home.directory) == here
    assert files(folder) == ["notes.txt"]
    assert files(foreign) == theirs
    assert identity.load(home.database) == own


def test_a_directory_that_cannot_be_listed_stops_a_change_without_naming_it(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    change = identity.request_change(home.database)
    listing = Path.iterdir

    def closed(self: Path) -> Iterator[Path]:
        if self == home.directory:
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return listing(self)

    with monkeypatch.context() as unreadable:
        unreadable.setattr(Path, "iterdir", closed)
        for attempt in (
            lambda: identity.request_change(home.database),
            lambda: identity.confirm_change(home.database, change.code),
        ):
            with pytest.raises(identity.IdentityError, match="cannot be read") as stopped:
                attempt()
            assert str(home.directory.parent) not in str(stopped.value)
            assert stopped.value.request_open

    assert identity.confirm_change(home.database, change.code).fingerprint != home.identity.fingerprint


def test_a_place_that_cannot_be_looked_at_is_reported_without_its_path(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As a data directory that this user may not enter: the system's error names the path."""
    credentials = home.identity.issue([ADDRESS])
    is_link = Path.is_symlink

    def closed(self: Path) -> bool:
        if home.database.parent in (self, *self.parents):
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return is_link(self)

    monkeypatch.setattr(Path, "is_symlink", closed)
    for attempt in (
        lambda: identity.load(home.database),
        lambda: identity.request_change(home.database),
        lambda: identity.confirm_change(home.database, "0000-0000-0000"),
        lambda: credentials.server_context(home.directory),
        lambda: identity.check_handshake(credentials, home.directory),
    ):
        with pytest.raises(identity.IdentityError) as stopped:
            attempt()
        assert str(home.database.parent) not in str(stopped.value)
    monkeypatch.undo()

    assert files(home.directory) == [identity.IDENTITY_FILE]
    assert identity.load(home.database) == home.identity


# The last two are times that only some systems can convert.
NO_POINT_IN_TIME = [math.nan, math.inf, -math.inf, 1e300, -1e300, -1.0, 5e10, 9e10]


@pytest.mark.parametrize("moment", NO_POINT_IN_TIME)
def test_a_time_that_is_no_point_in_time_changes_and_issues_nothing(home: Instance, moment: float) -> None:
    change = identity.request_change(home.database)
    for attempt in (
        lambda: identity.request_change(home.database, now=moment),
        lambda: identity.confirm_change(home.database, change.code, now=moment),
        lambda: identity.Identity.generate(moment),
        lambda: home.identity.issue([ADDRESS], moment),
        lambda: home.identity.current(None, [ADDRESS], moment),
    ):
        with pytest.raises(identity.IdentityError):
            attempt()

    # Nothing was used up or withdrawn by it.
    assert files(home.directory) == [identity.CHANGE_FILE, identity.IDENTITY_FILE]
    assert identity.confirm_change(home.database, change.code).fingerprint != home.identity.fingerprint


@pytest.mark.parametrize("expires", ["NaN", "Infinity", "-Infinity", "1e999", "1" + "0" * 400, "later"])
def test_a_request_file_with_an_end_that_is_no_end_is_refused(home: Instance, expires: str) -> None:
    """A changed file must not make a code last for ever."""
    now = time.time()
    change = identity.request_change(home.database, now=now)
    path = home.directory / identity.CHANGE_FILE
    content = json.loads(path.read_bytes())
    written = repr(now + 3600) if expires == "later" else expires
    path.write_text(json.dumps(content | {"expires_at": "@"}).replace('"@"', written), encoding="ascii")

    with pytest.raises(identity.ChangeRefused):
        identity.confirm_change(home.database, change.code, now=now + 1)

    assert identity.load(home.database) == home.identity
    assert files(home.directory) == [identity.IDENTITY_FILE]


def test_an_identity_file_with_a_time_that_is_no_point_in_time_is_damaged(home: Instance) -> None:
    path = home.directory / identity.IDENTITY_FILE
    content = json.loads(path.read_bytes())
    path.write_text(json.dumps(content | {"created_at": math.nan}), encoding="ascii")

    with pytest.raises(identity.IdentityDamaged):
        identity.load(home.database)


def test_a_server_file_that_stays_held_holds_no_readable_key_and_is_removed_later(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(identity, "_discard", held_open(".server-"))

    served = [home.serve(), home.serve()]

    assert all(talk(server, home.phone(), ADDRESS).arrived == TOKEN for server in served)
    left = [path for path in home.directory.iterdir() if path.name.startswith(".server-")]
    assert len(left) == 2
    for path in left:
        assert b"BEGIN ENCRYPTED PRIVATE KEY" in path.read_bytes()
        assert b"BEGIN PRIVATE KEY" not in path.read_bytes()
        os.utime(path, (time.time() - 2 * 3600,) * 2)
    # Still held: the next loading cannot remove them either and works all the same.
    assert talk(home.serve(), home.phone(), ADDRESS).arrived == TOKEN
    assert len(files(home.directory)) == 4
    monkeypatch.undo()
    for path in home.directory.iterdir():
        if path.name.startswith(".server-"):
            os.utime(path, (time.time() - 2 * 3600,) * 2)
    home.serve()
    assert files(home.directory) == [identity.IDENTITY_FILE]


@pytest.mark.parametrize(
    ("stored", "given"),
    [("kein Schlüssel für Bär", "0000-0000-0000"), ("\ud800", "0000-0000-0000"), ("0" * 64, "\ud800")],
)
def test_a_request_file_with_text_that_is_no_code_is_refused_like_a_wrong_code(
    home: Instance, stored: str, given: str
) -> None:
    """Also half a character, which a file can hold and which cannot be written as text."""
    identity.request_change(home.database)
    path = home.directory / identity.CHANGE_FILE
    content = json.loads(path.read_bytes())
    path.write_text(json.dumps(content | {"code": stored}), encoding="ascii")

    with pytest.raises(identity.ChangeRefused, match="not the code"):
        identity.confirm_change(home.database, given)

    assert identity.load(home.database) == home.identity
    assert files(home.directory) == [identity.IDENTITY_FILE]


def test_a_server_file_that_was_left_long_ago_is_removed_and_one_in_use_is_not(home: Instance) -> None:
    left, loading = home.directory / ".server-left", home.directory / ".server-loading"
    for path in (left, loading):
        path.write_bytes(b"synthetic")
    long_ago = time.time() - 2 * 3600
    os.utime(left, (long_ago, long_ago))

    home.serve()

    assert files(home.directory) == [".server-loading", identity.IDENTITY_FILE]


def test_an_identity_that_could_not_take_its_place_leaves_the_one_of_before(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    change = identity.request_change(home.database)
    monkeypatch.setattr(os, "replace", in_use)

    with pytest.raises(identity.IdentityError, match="as it was") as failed:
        identity.confirm_change(home.database, change.code)

    assert not isinstance(failed.value, identity.ChangeUnclear | identity.ChangeRefused)
    assert identity.load(home.database) == home.identity
    assert files(home.directory) == [identity.IDENTITY_FILE]


@pytest.mark.parametrize("had_one", [True, False])
def test_an_unconfirmed_disk_after_the_change_is_not_reported_as_nothing_changed(
    tmp_path: Path, had_one: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The earlier identity is gone by then. Saying "as it was" would keep phones on one that is not."""
    database = new_instance(tmp_path / "Pebbo Zuhause")
    directory = identity.default_directory(database.parent)
    before = give_identity(database) if had_one else None
    change = identity.request_change(database)
    monkeypatch.setattr(vault, "sync_directory", drive_gone)

    with pytest.raises(identity.ChangeUnclear, match="did not confirm") as unclear:
        identity.confirm_change(database, change.code)

    assert not isinstance(unclear.value, identity.ChangeRefused)
    assert "as it was" not in str(unclear.value)
    in_place = identity.load(database)
    assert in_place.fingerprint == unclear.value.fingerprint
    assert before is None or in_place.fingerprint != before.fingerprint
    assert files(directory) == [identity.IDENTITY_FILE]
    # The identity that is in place works, and the one of before does not come back.
    monkeypatch.undo()
    served = in_place.issue([ADDRESS]).server_context(directory)
    assert talk(served, identity.client_context(in_place.anchor), ADDRESS).arrived == TOKEN
    if before is not None:
        assert reason(talk(served, identity.client_context(before.anchor), ADDRESS)) in UNKNOWN_ISSUER


def test_a_request_the_disk_did_not_confirm_is_not_left_open(
    home: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vault, "sync_directory", drive_gone)

    with pytest.raises(identity.IdentityError, match="request could not be stored") as failed:
        identity.request_change(home.database)

    assert not isinstance(failed.value, identity.ChangeUnclear)
    assert files(home.directory) == [identity.IDENTITY_FILE]
    assert identity.load(home.database) == home.identity


def test_what_a_killed_change_left_is_removed_by_the_next_one(home: Instance) -> None:
    never_in_place = identity.Identity.generate().document()
    (home.directory / ".identity-killed").write_bytes(never_in_place)
    (home.directory / ".change-killed").write_bytes(b"{}")
    (home.directory / ".claimed-killed").write_bytes(b"{}")
    # Written without the lock, by a core that may be loading it right now.
    (home.directory / ".server-loading").write_bytes(b"synthetic")

    change = identity.request_change(home.database)

    assert files(home.directory) == [".server-loading", identity.CHANGE_FILE, identity.IDENTITY_FILE]
    (home.directory / ".identity-killed").write_bytes(never_in_place)
    identity.confirm_change(home.database, change.code)
    assert files(home.directory) == [".server-loading", identity.IDENTITY_FILE]


# What is shown, logged and copied --------------------------------------------


def test_no_key_and_no_code_is_shown_or_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    database = new_instance(tmp_path / "Pebbo Zuhause")
    directory = identity.default_directory(database.parent)
    change = identity.request_change(database)
    request_file = (directory / identity.CHANGE_FILE).read_bytes()
    own = identity.confirm_change(database, change.code)
    credentials = own.issue([ADDRESS, HOME_ROUTE])
    credentials.server_context(directory)
    identity.check_handshake(credentials, directory)
    errors = [identity.IdentityMissing(), identity.IdentityDamaged(), identity.IdentityExpired()]
    with pytest.raises(identity.ChangeRefused) as refused:
        identity.confirm_change(database, change.code)

    shown = "\n".join(
        [
            repr(change),
            repr(own),
            repr(credentials),
            *map(str, errors),
            str(refused.value),
            *capsys.readouterr(),
        ]
    )
    secret = [*(line.decode("ascii") for line in key_material(own.document())), change.code]
    assert not any(part in shown for part in secret)
    assert "PRIVATE KEY" not in shown
    assert str(tmp_path) not in shown
    assert change.code.encode("ascii") not in request_file
    assert caplog.records == []


def test_a_backup_holds_no_identity_and_a_copy_made_from_it_has_none(tmp_path: Path, home: Instance) -> None:
    """What ``pebbo backup`` writes is all a restore builds a new data directory from."""
    data_dir = home.database.parent
    (data_dir / settings.FILE_NAME).write_text('{"name": "Pebbo Zuhause"}\n', encoding="utf-8")
    password_file, target = tmp_path / "password.txt", tmp_path / "usb" / "pebbo.backup"
    password_file.write_text(PASSWORD + "\n", encoding="utf-8")
    target.parent.mkdir()

    report = backup.create(data_dir, target, {}, password_file)

    assert report.ok
    contents = archive.read(target, PASSWORD)
    parts = [contents.database, contents.keyring or b"", contents.settings or b""]
    secret = [*key_material(home.identity.document()), home.identity.fingerprint.encode("ascii")]
    assert not any(line in part for line in secret for part in parts)
    copy = tmp_path / "Pebbo Kopie"
    copy.mkdir()
    (copy / "pebbo.sqlite3").write_bytes(contents.database)
    assert contents.settings is not None
    (copy / settings.FILE_NAME).write_bytes(contents.settings)
    with pytest.raises(identity.IdentityMissing):
        identity.load(copy / "pebbo.sqlite3")
    # No setting can point an instance at an identity somewhere else.
    assert not any("identity" in name for name in settings.SETTINGS)
