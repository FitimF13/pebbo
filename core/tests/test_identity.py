"""The identity of an instance: who a phone accepts, renewal, expiry, change and what a copy holds.

Two made-up instances, each in a fresh temporary directory. Every connection is a real TLS handshake
between Python's ``ssl`` contexts, carried in memory: no socket is opened and nothing listens. What
the TLS library accepts depends on the real clock, so identities and certificates that must be old
are made with an earlier time.
"""

from __future__ import annotations

import json
import logging
import os
import ssl
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID

from pebbo import archive, identity, settings, vault
from pebbo.setup import backup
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


def give_identity(directory: Path, now: float | None = None) -> identity.Identity:
    """What the owner does: request a new identity and confirm it with the code."""
    change = identity.request_change(directory, now)
    return identity.confirm_change(directory, change.code, now)


@dataclass(frozen=True)
class Instance:
    directory: Path
    identity: identity.Identity

    def serve(self, *names: str, now: float | None = None) -> ssl.SSLContext:
        return self.identity.issue(names or (ADDRESS,), now).server_context(self.directory)

    def phone(self) -> ssl.SSLContext:
        """A phone that was paired with this instance."""
        return identity.client_context(self.identity.anchor)


@pytest.fixture
def home(tmp_path: Path) -> Instance:
    directory = identity.default_directory(tmp_path / "Pebbo Zuhause")
    return Instance(directory, give_identity(directory))


@pytest.fixture
def office(tmp_path: Path) -> Instance:
    directory = identity.default_directory(tmp_path / "Pebbo Büro")
    return Instance(directory, give_identity(directory))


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


def test_names_are_listed_once_and_in_one_order(home: Instance) -> None:
    credentials = home.identity.issue([HOME_ROUTE.upper(), ADDRESS, f" {HOME_ROUTE} ", "fd00::20"])

    assert credentials.names == (ADDRESS, "fd00::20", HOME_ROUTE)


# Renewal and expiry ----------------------------------------------------------


def test_a_renewed_server_certificate_keeps_the_phone_connected(tmp_path: Path) -> None:
    now = time.time()
    directory = tmp_path / "identity"
    own = give_identity(directory, now - 25 * DAY)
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
    assert identity.load(directory) == own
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
    directory = tmp_path / "identity"
    own = give_identity(directory, now - 60 * DAY)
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
    directory = tmp_path / "identity"
    lifetime = identity.ANCHOR_LIFETIME.total_seconds()
    ending = give_identity(directory, now - lifetime + 5 * DAY)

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


def test_an_expired_anchor_is_refused(tmp_path: Path) -> None:
    now = time.time()
    directory = tmp_path / "identity"
    ended = give_identity(directory, now - identity.ANCHOR_LIFETIME.total_seconds() - 2 * DAY)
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
    directory = identity.default_directory(tmp_path / "Pebbo Zuhause")

    with pytest.raises(identity.IdentityMissing):
        identity.load(directory)
    with pytest.raises(identity.ChangeRefused):
        identity.confirm_change(directory, "0000-0000-0000")

    assert not directory.exists()


def test_the_owners_code_gives_the_instance_its_identity_once(tmp_path: Path) -> None:
    directory = identity.default_directory(tmp_path / "Pebbo Zuhause")
    change = identity.request_change(directory)
    assert change.replaces == "none"
    with pytest.raises(identity.IdentityMissing):
        identity.load(directory)

    own = identity.confirm_change(directory, f" {change.code.upper()} ")

    assert identity.load(directory) == own
    assert files(directory) == [identity.IDENTITY_FILE]
    assert not vault.others_have_access(directory)
    assert not vault.others_have_access(directory / identity.IDENTITY_FILE)
    with pytest.raises(identity.ChangeRefused, match="No change"):
        identity.confirm_change(directory, change.code)
    assert identity.load(directory) == own


def test_a_wrong_code_changes_nothing_and_ends_the_request(home: Instance) -> None:
    change = identity.request_change(home.directory)
    assert change.replaces == home.identity.fingerprint

    with pytest.raises(identity.ChangeRefused, match="not the code"):
        identity.confirm_change(home.directory, "0000-0000-0000")
    with pytest.raises(identity.ChangeRefused, match="No change"):
        identity.confirm_change(home.directory, change.code)

    assert identity.load(home.directory) == home.identity
    assert files(home.directory) == [identity.IDENTITY_FILE]


def test_a_request_lasts_ten_minutes_and_ends_with_the_next_one(home: Instance) -> None:
    now = time.time()
    late = identity.request_change(home.directory, now)
    with pytest.raises(identity.ChangeRefused, match="too old"):
        identity.confirm_change(home.directory, late.code, now + identity.CHANGE_VALID)

    earlier = identity.request_change(home.directory, now)
    later = identity.request_change(home.directory, now)
    assert earlier.code != later.code
    with pytest.raises(identity.ChangeRefused, match="not the code"):
        identity.confirm_change(home.directory, earlier.code, now)

    assert identity.load(home.directory) == home.identity


def test_a_request_is_only_for_the_identity_it_saw(tmp_path: Path, home: Instance) -> None:
    directory = identity.default_directory(tmp_path / "Pebbo Büro")
    for_none = identity.request_change(directory)
    placed = identity.Identity.generate()
    (directory / identity.IDENTITY_FILE).write_bytes(placed.document())
    with pytest.raises(identity.ChangeRefused, match="changed after"):
        identity.confirm_change(directory, for_none.code)
    assert identity.load(directory) == placed

    for_home = identity.request_change(home.directory)
    (home.directory / identity.IDENTITY_FILE).write_bytes(placed.document())
    with pytest.raises(identity.ChangeRefused, match="changed after"):
        identity.confirm_change(home.directory, for_home.code)
    assert identity.load(home.directory) == placed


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
        identity.load(home.directory)
    assert path.read_bytes() == broken

    change = identity.request_change(home.directory)
    assert change.replaces == "damaged"
    assert path.read_bytes() == broken
    own = identity.confirm_change(home.directory, change.code)

    assert identity.load(home.directory) == own
    assert own.fingerprint != home.identity.fingerprint
    assert files(home.directory) == [identity.IDENTITY_FILE]


def test_a_request_for_a_damaged_identity_is_not_for_another_one(home: Instance) -> None:
    path = home.directory / identity.IDENTITY_FILE
    path.write_bytes(b"damaged")
    change = identity.request_change(home.directory)
    path.write_bytes(b"damaged otherwise")

    with pytest.raises(identity.ChangeRefused, match="changed after"):
        identity.confirm_change(home.directory, change.code)

    assert path.read_bytes() == b"damaged otherwise"


def test_a_changed_identity_ends_the_trust_of_before(home: Instance) -> None:
    """The way to withdraw an identity: phones of before must be paired again, and copies of the
    earlier certificates are worth nothing to a phone that was paired since."""
    before = home.identity
    paired_before = home.phone()
    kept_copy = home.serve()
    earlier_key = key_material((home.directory / identity.IDENTITY_FILE).read_bytes())

    after = give_identity(home.directory)
    changed = Instance(home.directory, after)

    assert after.fingerprint != before.fingerprint
    assert identity.load(home.directory) == after
    assert reason(talk(changed.serve(), paired_before, ADDRESS)) in UNKNOWN_ISSUER
    assert reason(talk(kept_copy, changed.phone(), ADDRESS)) in UNKNOWN_ISSUER
    assert talk(changed.serve(), changed.phone(), ADDRESS).arrived == TOKEN
    # The identity of before is gone from its place, not kept next to the new one.
    assert files(home.directory) == [identity.IDENTITY_FILE]
    stored = (home.directory / identity.IDENTITY_FILE).read_bytes()
    assert not any(line in stored for line in earlier_key)


def test_a_link_in_the_place_of_the_identity_is_not_followed(tmp_path: Path, home: Instance) -> None:
    elsewhere = identity.default_directory(tmp_path / "Pebbo Büro")
    elsewhere.parent.mkdir()
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(home.directory), str(elsewhere))  # Needs no privilege, unlike a link.
    else:
        elsewhere.symlink_to(home.directory, target_is_directory=True)

    with pytest.raises(identity.IdentityDamaged):
        identity.load(elsewhere)
    with pytest.raises(identity.IdentityError, match="link"):
        identity.request_change(elsewhere)

    assert files(home.directory) == [identity.IDENTITY_FILE]
    assert identity.load(home.directory) == home.identity


@pytest.mark.skipif(sys.platform == "win32", reason="Access rights by mode exist on POSIX only.")
def test_a_directory_others_can_read_gets_no_identity(tmp_path: Path) -> None:
    directory = identity.default_directory(tmp_path / "Pebbo Zuhause")
    directory.mkdir(parents=True)
    os.chmod(directory, 0o755)  # noqa: S103 (the unsafe rights are what is tested)

    with pytest.raises(identity.IdentityError, match="Other users"):
        identity.request_change(directory)

    assert files(directory) == []


# What is shown, logged and copied --------------------------------------------


def test_no_key_and_no_code_is_shown_or_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    directory = identity.default_directory(tmp_path / "Pebbo Zuhause")
    change = identity.request_change(directory)
    request_file = (directory / identity.CHANGE_FILE).read_bytes()
    own = identity.confirm_change(directory, change.code)
    credentials = own.issue([ADDRESS, HOME_ROUTE])
    credentials.server_context(directory)
    identity.check_handshake(credentials, directory)
    errors = [identity.IdentityMissing(), identity.IdentityDamaged(), identity.IdentityExpired()]
    with pytest.raises(identity.ChangeRefused) as refused:
        identity.confirm_change(directory, change.code)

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
    data_dir = home.directory.parent
    Store(data_dir / "pebbo.sqlite3").close()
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
        identity.load(identity.default_directory(copy))
    # No setting can point an instance at an identity somewhere else.
    assert not any("identity" in name for name in settings.SETTINGS)
