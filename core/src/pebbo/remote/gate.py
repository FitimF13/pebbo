"""Which requests of a phone may come over the relay, and carrying them out.

A phone away from home may do what it may do at home with its own token, and nothing else: only the
phone API, never pairing and never the way to the relay itself. The application behind this gate has
no other routes, so the control centre is not merely refused here, it does not exist.

The token is checked right before a request is carried out, by the API itself as at home, and by the
session again right before every answer (:meth:`Gate.holds`).
"""

from __future__ import annotations

import asyncio
import hmac
import re
import weakref
from typing import Any

from loguru import logger
from starlette.types import ASGIApp, Message

from pebbo.delivery.reach import FROM_RELAY
from pebbo.remote.session import Request
from pebbo.remote.storage import RelayBook
from pebbo.store import Store, hash_of_token

# A path in its only form: no dots, no escapes, no empty parts, no query. The app uses no other.
_PATH = re.compile(r"/api/app(?:/[A-Za-z0-9_-]+)+")
# These two hand out what a phone must have got at home.
_ONLY_AT_HOME = ("/api/app/pair", "/api/app/relay")
# How many requests of one phone are carried out at the same time, over all its connections.
REQUESTS_AT_ONCE = 4

NOT_FROM_OUTSIDE = '{"detail":"Das geht nur zu Hause."}'
FAILED = '{"detail":"Internal Server Error"}'


def may_pass(path: str) -> bool:
    return _PATH.fullmatch(path) is not None and path not in _ONLY_AT_HOME


class Gate:
    """``app`` is an application with the phone API and nothing else."""

    def __init__(self, store: Store, app: ASGIApp) -> None:
        self._store = store
        self._book = RelayBook(store)
        self._app = app
        self._slots: weakref.WeakValueDictionary[str, asyncio.Semaphore] = weakref.WeakValueDictionary()

    def holds(self, token: str) -> bool:
        """Whether this token belongs to a paired phone of someone who is still here."""
        phone = self._store.phone_by_token_hash(hash_of_token(token))
        return phone is not None and self._store.person(phone.person_id) is not None

    def belongs(self, token: str, access: str) -> bool:
        """Whether this is the access that was made for this token. The relay is not asked."""
        own = self._book.access(hash_of_token(token))
        return own is not None and hmac.compare_digest(own.access, access)

    def slots(self, token: str) -> asyncio.Semaphore:
        """The places for requests of this phone. Whoever holds the object keeps it alive."""
        return self._slots.setdefault(hash_of_token(token), asyncio.Semaphore(REQUESTS_AT_ONCE))

    async def carry_out(self, token: str, asked: Request) -> tuple[int, str | None]:
        """The status and the body of the answer, as the phone would get them at home."""
        if not may_pass(asked.path):
            return 403, NOT_FROM_OUTSIDE
        body = (asked.body or "").encode("utf-8")
        headers = [(b"host", b"pebbo"), (b"authorization", b"Bearer " + token.encode("ascii"))]
        if asked.body is not None:
            headers += [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ]
        scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": asked.method,
            "scheme": "https",
            "path": asked.path,
            "raw_path": asked.path.encode("ascii"),
            "query_string": b"",
            "root_path": "",
            "headers": headers,
            "client": None,
            "server": None,
            FROM_RELAY: True,
        }
        given = False
        status, answer = 500, bytearray()

        async def receive() -> Message:
            nonlocal given
            if given:
                await asyncio.Event().wait()  # Nobody hangs up in here.
            given = True
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            elif message["type"] == "http.response.body":
                answer.extend(message.get("body", b""))

        try:
            await self._app(scope, receive, send)
            return status, answer.decode("utf-8") or None
        except Exception as error:
            logger.error("A request over the relay failed: {}", type(error).__name__)
            return 500, FAILED
