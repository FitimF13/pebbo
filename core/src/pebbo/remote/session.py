"""The core's side of a protected session with one paired phone over a relay (decision 169).

The relay in between is not trusted. It can read, drop, change, repeat and swap every frame, and it
can send its own. docs/relay.md describes the protocol and why it holds, and the bytes are the ones
of ``packages/contracts/src/relay.ts``. ``packages/contracts/vectors/relay-v1.json`` holds examples
that both sides check.

- **Cryptography from the library only.** HPKE (RFC 9180) as one call per message, ECDSA for the
  offer. Nothing here derives a key or a nonce.
- **Order.** Each side counts its messages and seals the number into HPKE's ``info``. The number is
  never sent, so a frame that is repeated, swapped, missing or from elsewhere does not open.
- **Who sent it.** Anyone can seal for a public key, also the relay. So the phone's first message
  brings a secret, and every later message of both sides repeats it inside the encryption.
- **One mistake ends it.** After a frame that does not fit the session takes and gives nothing more.

A session knows nothing about people. Whether a token is valid, now and before every answer, is for
the caller to check.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.hpke import AEAD, KDF, KEM, Suite

from pebbo.identity import Identity

VERSION = 1
# How long a session takes requests, and how many messages each side may send in it.
SESSION_SECONDS = 600
MESSAGES = 1000
# The largest frames of the phone and of the core.
PHONE_FRAME_BYTES = 65_536
CORE_FRAME_BYTES = 1_048_576
PADDING_BYTES = 256

SUITE = Suite(KEM.P256, KDF.HKDF_SHA256, AEAD.AES_256_GCM)

Sender = Literal["phone", "core"]
EndReason = Literal["unpaired", "expired", "stopped"]
Method = Literal["GET", "POST", "PUT", "DELETE"]

_HELLO, _OFFER, _SEALED = 1, 2, 3
_KEY_BYTES = 65
# What HPKE adds to a plaintext: ``enc`` of the KEM and the tag of AES-GCM.
_SEAL_BYTES = _KEY_BYTES + 16
_METHODS: tuple[Method, ...] = ("GET", "POST", "PUT", "DELETE")
_SECRET = re.compile(r"[A-Za-z0-9_-]{43}")


class SessionBroken(Exception):
    """A frame did not fit, or the session is over. Nothing in the message comes from the frame."""


class SessionExpired(SessionBroken):
    """The time or the messages of the session are used up. The phone may start a new one."""


class AnswerTooLarge(Exception):
    """The answer does not fit into a frame. Nothing was sent, and the session goes on."""


@dataclass(frozen=True)
class Opened:
    """The phone's first message."""

    token: str = field(repr=False)
    # What let the phone in at the relay, as the phone itself says inside the encryption.
    access: str = field(repr=False)


@dataclass(frozen=True)
class Request:
    # Its place among the phone's messages, which the answer refers to.
    number: int
    method: Method
    path: str = field(repr=False)
    body: str | None = field(repr=False)


def public_bytes(key: ec.EllipticCurvePublicKey) -> bytes:
    """An uncompressed point: 0x04, x, y."""
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def hello_key(frame: bytes) -> ec.EllipticCurvePublicKey:
    """The phone's public key for this session, from its first frame."""
    if len(frame) != 2 + _KEY_BYTES or frame[:2] != bytes((VERSION, _HELLO)):
        raise SessionBroken("This is no hello of a phone.")
    try:
        return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), frame[2:])
    except ValueError:
        raise SessionBroken("The phone's key is not valid.") from None


def transcript(fingerprint: bytes, phone_key: bytes, core_key: bytes, valid_seconds: int) -> bytes:
    """What both sides agreed on. Its SHA-256 names the session."""
    return bytes((VERSION,)) + fingerprint + phone_key + core_key + valid_seconds.to_bytes(2, "big")


def signed_content(session: bytes) -> bytes:
    """What the anchor signs, in the form of TLS 1.3 (RFC 8446, section 4.4.3)."""
    return b"\x20" * 64 + b"Pebbo relay v1, core offer\x00" + session


def message_info(sender: Sender, session: bytes, number: int) -> bytes:
    """``info`` of HPKE: ties a message to its direction, its session and its place in it."""
    return f"Pebbo relay v1, {sender}\x00".encode("ascii") + session + number.to_bytes(8, "big")


def padded(message: dict[str, Any]) -> bytes:
    """A message as JSON, filled up with spaces so that its length says less."""
    text = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return text + b" " * (-len(text) % PADDING_BYTES)


def seal(to: ec.EllipticCurvePublicKey, info: bytes, plaintext: bytes) -> bytes:
    return bytes((VERSION, _SEALED)) + SUITE.encrypt(plaintext, to, info)


def unseal(key: ec.EllipticCurvePrivateKey, info: bytes, frame: bytes) -> bytes:
    if len(frame) <= 2 + _SEAL_BYTES or frame[:2] != bytes((VERSION, _SEALED)):
        raise SessionBroken("This is no sealed frame.")
    try:
        return SUITE.decrypt(frame[2:], key, info)
    except InvalidTag:
        raise SessionBroken("A frame does not belong here.") from None


class CoreSession:
    """One session, from the phone's hello until its end. Its key exists only in here.

    :attr:`offer` is the answer to the hello. Then :meth:`receive` takes the phone's frames in the
    order of their arrival, first :class:`Opened`, then requests.
    """

    def __init__(
        self,
        identity: Identity,
        hello: bytes,
        *,
        valid_seconds: int = SESSION_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not 1 <= valid_seconds <= SESSION_SECONDS:
            raise ValueError("A session cannot last that long.")
        self._phone_key = hello_key(hello)
        self._key = ec.generate_private_key(ec.SECP256R1())
        own = public_bytes(self._key.public_key())
        fingerprint = hashlib.sha256(identity.anchor).digest()
        self._session = hashlib.sha256(transcript(fingerprint, hello[2:], own, valid_seconds)).digest()
        self.offer = (
            bytes((VERSION, _OFFER))
            + valid_seconds.to_bytes(2, "big")
            + own
            + identity.sign(signed_content(self._session))
            + identity.anchor
        )
        self._clock = clock
        self._ends_at = clock() + valid_seconds
        self._received = 0
        self._sent = 0
        self._secret = ""
        self._over = False

    def receive(self, frame: bytes) -> Opened | Request:
        """Open the phone's next frame.

        Raises:
            SessionExpired: The session takes nothing more. What it accepted can still be answered.
            SessionBroken: The frame does not fit. Whoever sent it, the session is over.
        """
        if self._over:
            raise SessionBroken("The session is over.")
        if self._clock() >= self._ends_at or self._received >= MESSAGES:
            raise SessionExpired("The session is used up.")
        try:
            return self._read(frame)
        except SessionBroken:
            self._over = True
            raise

    def _read(self, frame: bytes) -> Opened | Request:
        if len(frame) > PHONE_FRAME_BYTES:
            raise SessionBroken("A frame is too large.")
        number = self._received
        plaintext = unseal(self._key, message_info("phone", self._session, number), frame)
        self._received += 1
        try:
            message = json.loads(plaintext.decode("utf-8"))
        except (ValueError, RecursionError):
            raise SessionBroken("A message is not readable.") from None
        if not isinstance(message, dict) or not isinstance(message.get("secret"), str):
            raise SessionBroken("A message is not complete.")
        if number == 0:
            return self._open(message)
        if not hmac.compare_digest(
            message["secret"].encode("utf-8", "replace"), self._secret.encode("ascii")
        ):
            raise SessionBroken("A message is not from this phone.")
        return _request(number, message)

    def _open(self, message: dict[str, Any]) -> Opened:
        secret, token, access = message["secret"], message.get("token"), message.get("access")
        if set(message) != {"type", "secret", "token", "access"} or message["type"] != "open":
            raise SessionBroken("The first message does not open the session.")
        if not _SECRET.fullmatch(secret) or not isinstance(token, str) or not token or not token.isascii():
            raise SessionBroken("The first message is not complete.")
        if not isinstance(access, str) or not _SECRET.fullmatch(access):
            raise SessionBroken("The first message names no access.")
        self._secret = secret
        return Opened(token, access)

    def opened(self) -> bytes:
        """Say that the token is valid and the access belongs to it."""
        return self._seal({"type": "opened"})

    def answer(self, to: int, status: int, body: str | None) -> bytes:
        """Answer the request with this number, also after the session takes no more requests."""
        return self._seal({"type": "answer", "to": to, "status": status, "body": body})

    def ended(self, reason: EndReason) -> bytes:
        """The last frame: say why the session ends, in a way the relay cannot make up."""
        frame = self._seal({"type": "ended", "reason": reason})
        self._over = True
        return frame

    def _seal(self, message: dict[str, Any]) -> bytes:
        if self._over or not self._secret:
            raise SessionBroken("The session is not open.")
        if self._sent >= MESSAGES:
            raise SessionExpired("The session is used up.")
        plaintext = padded({**message, "secret": self._secret})
        if 2 + _SEAL_BYTES + len(plaintext) > CORE_FRAME_BYTES:
            raise AnswerTooLarge
        frame = seal(self._phone_key, message_info("core", self._session, self._sent), plaintext)
        self._sent += 1
        return frame


def _request(number: int, message: dict[str, Any]) -> Request:
    if set(message) != {"type", "secret", "method", "path", "body"} or message["type"] != "request":
        raise SessionBroken("A message is no request.")
    method, path, body = message["method"], message["path"], message["body"]
    known = next((name for name in _METHODS if name == method), None)
    if known is None or not isinstance(path, str) or not path.isascii() or not isinstance(body, str | None):
        raise SessionBroken("A request is not complete.")
    try:
        (body or "").encode("utf-8")
    except UnicodeEncodeError:  # JSON can hold half a character, and nothing after this can.
        raise SessionBroken("A request is not readable.") from None
    return Request(number, known, path, body)
