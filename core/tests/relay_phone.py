"""A made-up phone at the other end of a relay session. The app has its own in TypeScript."""

from __future__ import annotations

import hashlib
import json
import secrets
from typing import Any

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils

from pebbo.remote import session as relay


class Refused(Exception):
    """The phone does not go on with this session."""


class SyntheticPhone:
    """Knows its instance by the fingerprint only, like a phone that was paired at home."""

    def __init__(self, fingerprint: str, key: ec.EllipticCurvePrivateKey | None = None) -> None:
        self.fingerprint = fingerprint
        self.key = key or ec.generate_private_key(ec.SECP256R1())
        self.public = relay.public_bytes(self.key.public_key())
        self.hello = bytes((1, 1)) + self.public
        self.secret = secrets.token_urlsafe(32)
        self.session = b""
        self.core_key: ec.EllipticCurvePublicKey | None = None
        self.sent = 0
        self.received = 0

    def accept(self, offer: bytes) -> None:
        """Check the offer in the order of docs/relay.md. Only then may anything be sent."""
        if len(offer) <= 133 or offer[:2] != bytes((1, 2)):
            raise Refused("no offer")
        seconds, core_key = int.from_bytes(offer[2:4], "big"), offer[4:69]
        signature, anchor = offer[69:133], offer[133:]
        if hashlib.sha256(anchor).hexdigest() != self.fingerprint:
            raise Refused("another instance")
        anchor_key = x509.load_der_x509_certificate(anchor).public_key()
        assert isinstance(anchor_key, ec.EllipticCurvePublicKey)
        known = relay.transcript(hashlib.sha256(anchor).digest(), self.public, core_key, seconds)
        session = hashlib.sha256(known).digest()
        r, s = (int.from_bytes(part, "big") for part in (signature[:32], signature[32:]))
        try:
            anchor_key.verify(
                utils.encode_dss_signature(r, s), relay.signed_content(session), ec.ECDSA(hashes.SHA256())
            )
        except InvalidSignature:
            raise Refused("not signed by this instance") from None
        self.session = session
        self.core_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), core_key)

    def seal(self, message: dict[str, Any]) -> bytes:
        assert self.core_key is not None, "nothing is sent before the offer was checked"
        info = relay.message_info("phone", self.session, self.sent)
        self.sent += 1
        return relay.seal(self.core_key, info, relay.padded(message))

    def open(self, token: str, access: str) -> bytes:
        return self.seal({"type": "open", "secret": self.secret, "token": token, "access": access})

    def request(self, method: str, path: str, body: str | None = None) -> bytes:
        return self.seal(
            {"type": "request", "secret": self.secret, "method": method, "path": path, "body": body}
        )

    def read(self, frame: bytes) -> dict[str, Any]:
        try:
            plaintext = relay.unseal(self.key, relay.message_info("core", self.session, self.received), frame)
        except relay.SessionBroken:
            raise Refused("a frame that does not belong here") from None
        self.received += 1
        message: dict[str, Any] = json.loads(plaintext)
        if message.pop("secret") != self.secret:
            raise Refused("not from the core")
        return message
