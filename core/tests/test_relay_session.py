"""The protected session between a phone and its Pebbo, with a relay in between that cheats.

Two made-up instances, made-up phones, no network. The fixed examples are the ones the app checks.
"""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec
from relay_phone import Refused, SyntheticPhone

from pebbo.identity import Identity
from pebbo.remote import session as relay
from pebbo.remote.session import CoreSession, Opened, Request, SessionBroken, SessionExpired

VECTORS = Path(__file__).parents[2] / "packages" / "contracts" / "vectors" / "relay-v1.json"
KNOWN: dict[str, Any] = json.loads(VECTORS.read_text(encoding="utf-8"))
SESSION = KNOWN["session"]
TOKEN = "synthetic-token-of-a-made-up-phone"  # noqa: S105 - made up
ACCESS = "c3ludGhldGljLWFjY2Vzcy1vZi1hLW1hZGUtdXAtcGg"


def _bytes(name: str) -> bytes:
    return bytes.fromhex(SESSION[name])


def _private(name: str) -> ec.EllipticCurvePrivateKey:
    return ec.derive_private_key(int(SESSION[name], 16), ec.SECP256R1())


@pytest.fixture(scope="module")
def home() -> Identity:
    return Identity.generate()


@pytest.fixture(scope="module")
def office() -> Identity:
    return Identity.generate()


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def connected(identity: Identity, **options: Any) -> tuple[SyntheticPhone, CoreSession]:
    phone = SyntheticPhone(identity.fingerprint)
    core = CoreSession(identity, phone.hello, **options)
    phone.accept(core.offer)
    assert core.receive(phone.open(TOKEN, ACCESS)) == Opened(TOKEN, ACCESS)
    assert phone.read(core.opened()) == {"type": "opened"}
    return phone, core


# The fixed examples ---------------------------------------------------------------------------------


def test_the_limits_and_the_suite_are_the_ones_of_the_app() -> None:
    assert KNOWN["version"] == relay.VERSION
    assert KNOWN["suite"] == {"kem": 0x0010, "kdf": 0x0001, "aead": 0x0002}
    assert KNOWN["limits"] == {
        "session_seconds": relay.SESSION_SECONDS,
        "messages": relay.MESSAGES,
        "phone_frame_bytes": relay.PHONE_FRAME_BYTES,
        "core_frame_bytes": relay.CORE_FRAME_BYTES,
        "padding_bytes": relay.PADDING_BYTES,
    }


def test_the_known_session_has_the_known_bytes() -> None:
    fingerprint = bytes.fromhex(SESSION["fingerprint"])
    known = relay.transcript(fingerprint, _bytes("phone_key"), _bytes("core_key"), SESSION["valid_seconds"])
    assert known == _bytes("transcript")
    assert relay.signed_content(_bytes("name")) == _bytes("signed")
    assert relay.public_bytes(relay.hello_key(_bytes("hello"))) == _bytes("phone_key")
    anchor_key = x509.load_der_x509_certificate(_bytes("anchor")).public_key()
    assert isinstance(anchor_key, ec.EllipticCurvePublicKey)
    assert relay.public_bytes(anchor_key) == _bytes("anchor_key")
    phone = SyntheticPhone(SESSION["fingerprint"], _private("phone_private"))
    phone.accept(_bytes("offer"))
    assert phone.session == _bytes("name")


@pytest.mark.parametrize("known", KNOWN["messages"], ids=lambda known: f"{known['from']}-{known['number']}")
def test_known_messages_open(known: dict[str, Any]) -> None:
    info = relay.message_info(known["from"], _bytes("name"), known["number"])
    assert info.hex() == known["info"]
    key = _private("core_private" if known["from"] == "phone" else "phone_private")
    plaintext = relay.unseal(key, info, bytes.fromhex(known["frame"]))
    assert plaintext.hex() == known["plaintext"]
    assert json.loads(plaintext) == known["message"]
    assert relay.padded(known["message"]) == plaintext


@pytest.mark.parametrize("known", KNOWN["refused_offers"], ids=lambda known: known["why"])
def test_known_bad_offers_are_refused(known: dict[str, Any]) -> None:
    phone = SyntheticPhone(SESSION["fingerprint"], _private("phone_private"))
    with pytest.raises(Refused):
        phone.accept(bytes.fromhex(known["offer"]))
    assert phone.core_key is None  # So it cannot have sent anything.


@pytest.mark.parametrize(
    "known", KNOWN["refused_frames"], ids=lambda known: f"{known['from']}-{known['why']}"
)
def test_known_bad_frames_are_refused(known: dict[str, Any], home: Identity) -> None:
    frame = bytes.fromhex(known["frame"])
    secret = KNOWN["messages"][0]["message"]["secret"]
    if known["from"] == "core":
        phone = SyntheticPhone(SESSION["fingerprint"], _private("phone_private"))
        phone.accept(_bytes("offer"))
        phone.secret, phone.received = secret, known["number"]
        with pytest.raises(Refused):
            phone.read(frame)
        return
    core = CoreSession(home, _bytes("hello"))
    # The known session, as if its first messages had arrived.
    core._key, core._session = _private("core_private"), _bytes("name")
    core._secret, core._received = secret, known["number"]
    with pytest.raises(SessionBroken):
        core.receive(frame)


# A session --------------------------------------------------------------------------------------------


def test_requests_and_answers_may_cross(home: Identity) -> None:
    phone, core = connected(home)
    slow = core.receive(phone.request("POST", "/api/app/chat", '{"text":"Grüezi 👋"}'))
    quick = core.receive(phone.request("GET", "/api/app/notifications"))
    assert slow == Request(1, "POST", "/api/app/chat", '{"text":"Grüezi 👋"}')
    assert quick == Request(2, "GET", "/api/app/notifications", None)
    assert phone.read(core.answer(2, 200, "[]")) == {"type": "answer", "to": 2, "status": 200, "body": "[]"}
    assert phone.read(core.answer(1, 204, None))["to"] == 1
    assert phone.read(core.ended("unpaired")) == {"type": "ended", "reason": "unpaired"}


def test_a_phone_sends_nothing_to_another_instance(home: Identity, office: Identity) -> None:
    phone = SyntheticPhone(home.fingerprint)
    with pytest.raises(Refused, match="another instance"):
        phone.accept(CoreSession(office, phone.hello).offer)
    assert phone.core_key is None


def test_a_relay_cannot_put_its_own_key_in_between(home: Identity) -> None:
    phone, relay_itself = SyntheticPhone(home.fingerprint), SyntheticPhone(home.fingerprint)
    # The relay asks the core with its own key and passes the genuine offer on.
    offer = CoreSession(home, relay_itself.hello).offer
    with pytest.raises(Refused, match="not signed"):
        phone.accept(offer)


def test_a_request_made_up_by_the_relay_is_refused(home: Identity) -> None:
    """The relay knows the core's public key and the session, so it can seal. It has no secret."""
    phone, core = connected(home)
    intruder = SyntheticPhone(home.fingerprint)
    intruder.core_key, intruder.session, intruder.sent = phone.core_key, phone.session, phone.sent
    with pytest.raises(SessionBroken, match="not from this phone"):
        core.receive(intruder.request("DELETE", "/api/app/me"))


def test_an_answer_made_up_by_the_relay_is_refused(home: Identity) -> None:
    phone, _core = connected(home)
    message = relay.padded({"type": "ended", "secret": secrets.token_urlsafe(32), "reason": "unpaired"})
    forged = relay.seal(phone.key.public_key(), relay.message_info("core", phone.session, 1), message)
    with pytest.raises(Refused, match="not from the core"):
        phone.read(forged)


@pytest.mark.parametrize("cheat", ["repeated", "swapped", "left out", "changed", "from another phone"])
def test_one_wrong_frame_ends_the_session(home: Identity, cheat: str) -> None:
    phone, core = connected(home)
    other, _ = connected(home)
    first, second = phone.request("GET", "/api/app/me"), phone.request("GET", "/api/app/reminders")
    if cheat == "repeated":
        core.receive(first)
        wrong = first
    elif cheat == "changed":
        wrong = first[:-1] + bytes((first[-1] ^ 1,))
    elif cheat == "from another phone":
        wrong = other.request("GET", "/api/app/me")
    else:
        wrong = second
    with pytest.raises(SessionBroken):
        core.receive(wrong)
    # Also the right frame does not bring it back, and nothing is answered any more.
    with pytest.raises(SessionBroken):
        core.receive(second if cheat == "repeated" else first)
    with pytest.raises(SessionBroken):
        core.answer(1, 200, "[]")


def test_a_recorded_opening_does_not_work_again(home: Identity) -> None:
    phone = SyntheticPhone(home.fingerprint)
    core = CoreSession(home, phone.hello)
    phone.accept(core.offer)
    opening = phone.open(TOKEN, ACCESS)
    core.receive(opening)
    with pytest.raises(SessionBroken):
        CoreSession(home, phone.hello).receive(opening)


def test_a_session_ends_by_time_and_still_answers_what_it_accepted(home: Identity) -> None:
    clock = Clock()
    phone, core = connected(home, valid_seconds=60, clock=clock)
    clock.now += 59.9
    core.receive(phone.request("POST", "/api/app/chat", "{}"))
    clock.now += 0.1
    with pytest.raises(SessionExpired):
        core.receive(phone.request("GET", "/api/app/me"))
    assert phone.read(core.answer(1, 200, "{}"))["to"] == 1
    assert phone.read(core.ended("expired"))["reason"] == "expired"
    with pytest.raises(SessionBroken):
        core.answer(1, 200, "{}")


def test_a_session_ends_by_messages(home: Identity, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(relay, "MESSAGES", 3)
    phone, core = connected(home)
    for number in (1, 2):
        core.receive(phone.request("GET", "/api/app/me"))
        core.answer(number, 200, "{}")
    with pytest.raises(SessionExpired):
        core.receive(phone.request("GET", "/api/app/me"))
    with pytest.raises(SessionExpired):
        core.answer(3, 200, "{}")


@pytest.mark.parametrize(
    "message",
    [
        {"type": "request", "method": "GET", "path": "/api/app/me", "body": None},
        {"type": "open", "token": "", "access": ACCESS},
        {"type": "open", "token": TOKEN, "access": ACCESS, "more": 1},
        {"type": "open", "token": "ü", "access": ACCESS},
        {"type": "open", "token": TOKEN, "access": ACCESS, "secret": "short"},
        {"type": "open", "token": TOKEN, "access": ACCESS, "secret": 7},
        {"type": "open", "token": TOKEN},
        {"type": "open", "token": TOKEN, "access": "short"},
        {"type": "open", "token": TOKEN, "access": 7},
    ],
)
def test_nothing_comes_before_a_complete_opening(home: Identity, message: dict[str, Any]) -> None:
    phone = SyntheticPhone(home.fingerprint)
    core = CoreSession(home, phone.hello)
    phone.accept(core.offer)
    with pytest.raises(SessionBroken):
        core.receive(phone.seal({"secret": phone.secret, **message}))
    with pytest.raises(SessionBroken):
        core.opened()


@pytest.mark.parametrize(
    "change",
    [
        {"method": "PATCH"},
        {"method": ["GET"]},
        {"path": None},
        {"path": "/api/app/ü"},
        {"body": {}},
        {"body": "\ud800"},
        {"type": "open"},
        {"more": 1},
    ],
)
def test_incomplete_requests_end_the_session(home: Identity, change: dict[str, Any]) -> None:
    phone, core = connected(home)
    message = {
        "type": "request",
        "secret": phone.secret,
        "method": "GET",
        "path": "/api/app/me",
        "body": None,
    }
    text = json.dumps({**message, **change}).encode("ascii")
    assert phone.core_key is not None
    with pytest.raises(SessionBroken):
        core.receive(relay.seal(phone.core_key, relay.message_info("phone", phone.session, 1), text))


@pytest.mark.parametrize("text", [b" " * 20, b"[]", b"\xff" * 20, b"[" * 60_000])
def test_unreadable_messages_end_the_session(home: Identity, text: bytes) -> None:
    phone, core = connected(home)
    assert phone.core_key is not None
    with pytest.raises(SessionBroken):
        core.receive(relay.seal(phone.core_key, relay.message_info("phone", phone.session, 1), text))


@pytest.mark.parametrize(
    "hello", [b"", b"\x01\x01", bytes((1, 1, 4)) + b"\x01" * 64, bytes((2, 1)) + b"\x04" * 65]
)
def test_a_hello_without_a_valid_key_is_refused(home: Identity, hello: bytes) -> None:
    with pytest.raises(SessionBroken):
        CoreSession(home, hello)


def test_frames_have_a_largest_size(home: Identity) -> None:
    phone, core = connected(home)
    with pytest.raises(relay.AnswerTooLarge):
        core.answer(1, 200, "x" * relay.CORE_FRAME_BYTES)
    # Nothing was sent, so the next answer has the right number.
    assert phone.read(core.answer(1, 200, "x" * 1000))["status"] == 200
    with pytest.raises(SessionBroken, match="too large"):
        core.receive(phone.request("POST", "/api/app/chat", "x" * relay.PHONE_FRAME_BYTES))


def test_the_length_tells_little(home: Identity) -> None:
    phone, core = connected(home)
    assert len(core.answer(1, 200, "[]")) == len(core.answer(1, 200, '{"approve":true}'))
    assert (len(phone.request("GET", "/api/app/me")) - 2 - 65 - 16) % relay.PADDING_BYTES == 0


def test_nothing_secret_is_shown_or_sent_in_the_clear(home: Identity) -> None:
    phone, core = connected(home)
    opening, request = (
        Opened(TOKEN, ACCESS),
        core.receive(phone.request("POST", "/api/app/chat", "Tante Mira")),
    )
    shown = repr((opening, request, core)) + str(core.offer) + str(core.answer(1, 200, "Tante Mira"))
    for secret in (TOKEN, phone.secret, "Tante Mira", "/api/app/chat"):
        assert secret not in shown
