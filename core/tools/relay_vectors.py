"""Write new test vectors for the protected relay connection (docs/relay.md).

    uv run python tools/relay_vectors.py ../packages/contracts/vectors/relay-v1.json

Every key in them is made up here and used nowhere else. The vectors stand for version 1 of the
protocol: they are written anew only if a case is added, never to make a failing test pass.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric import ec

from pebbo.identity import Identity
from pebbo.remote import session as relay

SECRET = "c3ludGhldGljLXNlY3JldC1mb3ItdGhlLXZlY3RvcnM"  # noqa: S105 - made up
OTHER_SECRET = "YW5vdGhlci1zZWNyZXQtdGhlLXJlbGF5LW1hZGUtdXA"  # noqa: S105 - made up
ACCESS = "bWFkZS11cC1hY2Nlc3Mtb2YtYS1tYWRlLXVwLXBob25"
TOKEN = "synthetic-token-of-a-made-up-phone-00000001"  # noqa: S105 - made up


def _raw(key: ec.EllipticCurvePrivateKey) -> str:
    return key.private_numbers().private_value.to_bytes(32, "big").hex()


def _swapped(frame: bytes, at: int) -> bytes:
    """The frame with one changed bit."""
    return frame[:at] + bytes((frame[at] ^ 1,)) + frame[at + 1 :]


class _Session:
    def __init__(self, identity: Identity, valid_seconds: int = 600) -> None:
        self.phone, self.core = (ec.generate_private_key(ec.SECP256R1()) for _ in range(2))
        self.phone_key, self.core_key = (
            relay.public_bytes(key.public_key()) for key in (self.phone, self.core)
        )
        self.fingerprint = hashlib.sha256(identity.anchor).digest()
        self.transcript = relay.transcript(self.fingerprint, self.phone_key, self.core_key, valid_seconds)
        self.name = hashlib.sha256(self.transcript).digest()
        self.signed = relay.signed_content(self.name)
        self.hello = bytes((1, 1)) + self.phone_key
        self.offer = (
            bytes((1, 2)) + valid_seconds.to_bytes(2, "big") + self.core_key + identity.sign(self.signed)
        ) + identity.anchor

    def frame(self, sender: relay.Sender, number: int, message: dict[str, Any]) -> bytes:
        to = self.core if sender == "phone" else self.phone
        return relay.seal(
            to.public_key(), relay.message_info(sender, self.name, number), relay.padded(message)
        )


def _request(method: str, path: str, body: str | None = None, secret: str = SECRET) -> dict[str, Any]:
    return {"type": "request", "secret": secret, "method": method, "path": path, "body": body}


def _answer(to: int, status: int, body: str | None, secret: str = SECRET) -> dict[str, Any]:
    return {"type": "answer", "secret": secret, "to": to, "status": status, "body": body}


def vectors() -> dict[str, Any]:
    home, office = Identity.generate(), Identity.generate()
    ours, later = _Session(home), _Session(home)
    said: list[tuple[relay.Sender, int, dict[str, Any]]] = [
        ("phone", 0, {"type": "open", "secret": SECRET, "token": TOKEN, "access": ACCESS}),
        ("core", 0, {"type": "opened", "secret": SECRET}),
        ("phone", 1, _request("POST", "/api/app/chat", '{"text":"Schöne Grüsse 👋"}')),
        ("phone", 2, _request("GET", "/api/app/notifications")),
        ("core", 1, _answer(2, 200, "[]")),
        ("core", 2, _answer(1, 200, '{"answer":"Hallo Mira!","emotion":"happy","actions":[]}')),
        ("phone", 3, _request("DELETE", "/api/app/reminders/7")),
        ("core", 3, _answer(3, 204, None)),
        ("core", 4, {"type": "ended", "secret": SECRET, "reason": "unpaired"}),
    ]
    sent = {(sender, number): ours.frame(sender, number, message) for sender, number, message in said}
    head, key = 4, 65
    signature = head + key
    offers = [
        ("another instance", _Session(office).offer),
        ("repeated from another connection", later.offer),
        ("another instance's anchor", ours.offer[: signature + 64] + office.anchor),
        ("another instance's signature", ours.offer[:signature] + office.sign(ours.signed) + home.anchor),
        ("a key of the relay", ours.offer[:head] + later.core_key + ours.offer[signature:]),
        ("another lifetime", ours.offer[:2] + (300).to_bytes(2, "big") + ours.offer[head:]),
        ("a changed signature", _swapped(ours.offer, signature + 40)),
        ("a changed anchor", _swapped(ours.offer, len(ours.offer) - 1)),
        ("an unknown version", b"\x02" + ours.offer[1:]),
        ("no anchor", ours.offer[: signature + 64]),
    ]
    frames = [
        ("repeated", "phone", 2, sent["phone", 1]),
        ("ahead of its turn", "phone", 1, sent["phone", 2]),
        ("sent back to the core", "phone", 1, sent["core", 1]),
        ("from another session", "phone", 1, later.frame("phone", 1, said[2][2])),
        ("a changed ciphertext", "phone", 1, _swapped(sent["phone", 1], 90)),
        ("a changed key", "phone", 1, _swapped(sent["phone", 1], 30)),
        ("cut off", "phone", 1, sent["phone", 1][:-1]),
        (
            "made up by the relay",
            "phone",
            1,
            ours.frame("phone", 1, _request("DELETE", "/api/app/me", secret=OTHER_SECRET)),
        ),
        ("repeated", "core", 2, sent["core", 1]),
        ("ahead of its turn", "core", 1, sent["core", 2]),
        ("sent back to the phone", "core", 1, sent["phone", 1]),
        ("from another session", "core", 1, later.frame("core", 1, said[4][2])),
        ("a changed ciphertext", "core", 1, _swapped(sent["core", 1], 90)),
        ("an unknown version", "core", 1, b"\x02" + sent["core", 1][1:]),
        ("made up by the relay", "core", 1, ours.frame("core", 1, _answer(2, 200, "[]", OTHER_SECRET))),
    ]
    return {
        "about": "Fixed examples for docs/relay.md. Every key, token and text is made up. Bytes are hex.",
        "version": relay.VERSION,
        "suite": {"kem": 0x0010, "kdf": 0x0001, "aead": 0x0002},
        "limits": {
            "session_seconds": relay.SESSION_SECONDS,
            "messages": relay.MESSAGES,
            "phone_frame_bytes": relay.PHONE_FRAME_BYTES,
            "core_frame_bytes": relay.CORE_FRAME_BYTES,
            "padding_bytes": relay.PADDING_BYTES,
        },
        "session": {
            "fingerprint": home.fingerprint,
            "anchor": home.anchor,
            "anchor_key": relay.public_bytes(home._key.public_key()),
            "phone_private": _raw(ours.phone),
            "phone_key": ours.phone_key,
            "core_private": _raw(ours.core),
            "core_key": ours.core_key,
            "valid_seconds": 600,
            "transcript": ours.transcript,
            "name": ours.name,
            "signed": ours.signed,
            "hello": ours.hello,
            "offer": ours.offer,
        },
        "messages": [
            {
                "from": sender,
                "number": number,
                "info": relay.message_info(sender, ours.name, number),
                "message": message,
                "plaintext": relay.padded(message),
                "frame": sent[sender, number],
            }
            for sender, number, message in said
        ],
        # The phone of the session above refuses these offers.
        "refused_offers": [{"why": why, "offer": offer} for why, offer in offers],
        # Whoever receives one of these as the message with this number refuses it.
        "refused_frames": [
            {"why": why, "from": sender, "number": number, "frame": frame}
            for why, sender, number, frame in frames
        ],
    }


if __name__ == "__main__":
    text = json.dumps(vectors(), ensure_ascii=False, indent=2, default=bytes.hex)
    Path(sys.argv[1]).write_text(text + "\n", encoding="utf-8", newline="\n")
