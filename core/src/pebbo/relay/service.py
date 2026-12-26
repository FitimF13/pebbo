"""The relay: who may connect, and passing frames on.

Three kinds of WebSocket reach it. Each says in its first message who it is, as text, so that
nothing secret stands in an address or a header:

- ``/v1/core``: a Pebbo the operator admitted. It names the phones that may come and is told about
  every one that does.
- ``/v1/phone``: a phone that its Pebbo named. It waits until the core comes for it.
- ``/v1/channel``: the core's own connection for exactly one waiting phone.

A phone and its channel are then one pipe, with no other phone in it. Each direction holds one
frame at a time and reads the next only when that one is delivered, so a slow side slows down
its own pipe and nothing else.
"""

import asyncio
import contextlib
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import secrets
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Mapping
from enum import IntEnum
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from pebbo.relay.limits import CORE_FRAME_BYTES, PHONE_FRAME_BYTES, RelayLimits

_log = logging.getLogger("pebbo.relay")

ROUTE = re.compile(r"[A-Za-z0-9_-]{22}")
HASH = re.compile(r"[0-9a-f]{64}")
_CREDENTIAL = re.compile(r"[A-Za-z0-9_-]{43}")
_READY = '{"v":1,"ready":true}'
# On a channel the core sends a frame in pieces, so that nobody can make the relay hold a large
# message before it knows them. The first byte of a piece says whether more follow.
_MORE, _LAST = 0, 1
MESSAGE_BYTES = PHONE_FRAME_BYTES + 1


class Closed(IntEnum):
    """Why the relay closes a connection. The codes of a phone are also in ``relay.ts``."""

    INVALID = 4400
    # Only for a core: the operator did not admit it with this route and key.
    REFUSED = 4401
    UNAVAILABLE = 4404
    VERSION = 4406
    TIMEOUT = 4408
    # Only for a core: a newer connection of the same Pebbo took over.
    REPLACED = 4409
    ENDED = 4410
    TOO_LARGE = 4413
    BUSY = 4429
    FAILED = 1011


class _Over(Exception):
    """This connection ends now, for this reason."""

    def __init__(self, code: Closed) -> None:
        super().__init__(code.name)
        self.code = code


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


class _Bucket:
    """Slows a sender down to a rate, after a burst."""

    def __init__(self, rate: int, burst: int, cost: int, clock: Callable[[], float]) -> None:
        self._rate, self._burst, self._cost, self._clock = rate, burst, cost, clock
        self._left = float(burst)
        self._at = clock()

    async def take(self, size: int) -> None:
        now = self._clock()
        self._left = min(self._burst, self._left + (now - self._at) * self._rate)
        self._at = now
        self._left -= size + self._cost
        if self._left < 0:
            await asyncio.sleep(-self._left / self._rate)


class _Channel:
    """One phone's connection on its way to the core."""

    def __init__(self) -> None:
        loop = asyncio.get_running_loop()
        self.ticket = secrets.token_urlsafe(32)
        self.core: asyncio.Future[WebSocket] = loop.create_future()
        self.over: asyncio.Future[Closed] = loop.create_future()

    def end(self, code: Closed) -> None:
        if not self.over.done():
            self.over.set_result(code)


class _Phone:
    """What the relay keeps about one admitted phone. Every phone has its own."""

    def __init__(self, limits: RelayLimits, clock: Callable[[], float]) -> None:
        self.channels: list[_Channel] = []
        self._joined: deque[float] = deque(maxlen=limits.joins)
        self._window, self._clock = limits.join_window, clock
        self.up = _Bucket(limits.up_rate, limits.up_burst, limits.frame_cost, clock)
        self.down = _Bucket(limits.down_rate, limits.down_burst, limits.frame_cost, clock)

    def may_join(self) -> bool:
        now = self._clock()
        if len(self._joined) == self._joined.maxlen and now - self._joined[0] < self._window:
            return False
        self._joined.append(now)
        return True

    def end(self, code: Closed) -> None:
        for channel in self.channels:
            channel.end(code)


class _Core:
    """The connection of one Pebbo, with the phones it named."""

    def __init__(self, websocket: WebSocket) -> None:
        self.websocket = websocket
        self.phones: dict[str, _Phone] = {}
        self.over: asyncio.Future[Closed] = asyncio.get_running_loop().create_future()

    def end(self, code: Closed) -> None:
        if not self.over.done():
            self.over.set_result(code)


class _Visitors:
    """Places for connections that have not said yet who they are.

    When all are taken, a newcomer gets the place of an address that holds more of them than the
    newcomer's own. So whoever fills them up loses them again, and one connection of someone else
    is never the one that has to go.
    """

    def __init__(self, limits: RelayLimits) -> None:
        self._limits = limits
        self._waiting: dict[str, list[asyncio.Future[None]]] = {}

    @contextlib.contextmanager
    def place(self, address: str) -> Any:
        own = self._waiting.get(address, [])
        if len(own) >= self._limits.max_visitors_per_address:
            raise _Over(Closed.BUSY)
        if sum(map(len, self._waiting.values())) >= self._limits.max_visitors:
            crowd = max(self._waiting.values(), key=len)
            if len(crowd) <= len(own) + 1:
                raise _Over(Closed.BUSY)
            evicted = crowd.pop(0)
            if not evicted.done():
                evicted.set_result(None)
        gone: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._waiting.setdefault(address, []).append(gone)
        try:
            yield gone
        finally:
            left = self._waiting.get(address, [])
            if gone in left:
                left.remove(gone)
            if not left:
                self._waiting.pop(address, None)


def _address(websocket: WebSocket) -> str:
    """Whoever has one IPv6 address usually has the whole /64, so that counts as one."""
    host = websocket.client.host if websocket.client else ""
    try:
        address = ipaddress.ip_address(host.partition("%")[0])
    except ValueError:
        return ""
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        return str(ipaddress.ip_network((address, 64), strict=False))
    return str(address)


class Relay:
    """The relay for the instances an operator admitted: route -> SHA-256 of the instance's key."""

    def __init__(
        self,
        instances: Mapping[str, str],
        limits: RelayLimits | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        for route, key_hash in instances.items():
            if not ROUTE.fullmatch(route) or not HASH.fullmatch(key_hash):
                raise ValueError("An instance needs a route and the SHA-256 of its key")
        self.limits = limits or RelayLimits()
        self._instances = dict(instances)
        self._clock = clock
        self._visitors = _Visitors(self.limits)
        self._cores: dict[str, _Core] = {}
        self._waiting: dict[str, _Channel] = {}

    # Connections -----------------------------------------------------------

    async def core(self, websocket: WebSocket) -> None:
        async with self._connection(websocket, "core"):
            first = await self._first(websocket, {"v", "route", "key"})
            known = self._instances.get(str(first["route"]), "")
            key = str(first["key"])
            given = _hash(key) if _CREDENTIAL.fullmatch(key) else ""
            if not known or not hmac.compare_digest(known, given):
                raise _Over(Closed.REFUSED)
            await self._serve_core(str(first["route"]), _Core(websocket))

    async def _serve_core(self, route: str, core: _Core) -> None:
        earlier = self._cores.get(route)
        self._cores[route] = core
        if earlier is not None:
            earlier.end(Closed.REPLACED)
            _end_phones(earlier)
        _log.info("relay event=core_connected")
        try:
            await self._send(websocket=core.websocket, data=_READY)
            raise _Over(await _first_of(core.over, self._phones_of(core)))
        finally:
            if self._cores.get(route) is core:
                del self._cores[route]
            _end_phones(core)
            _log.info("relay event=core_gone")

    async def _phones_of(self, core: _Core) -> Closed:
        """Take the core's lists of phones. Each one replaces the one before, at once."""
        limits = self.limits
        pace = _Bucket(limits.up_rate, limits.up_burst, limits.frame_cost, self._clock)
        while True:
            text = await _text(core.websocket)
            await pace.take(len(text))
            named = self._object(text, {"phones"})["phones"]
            if not isinstance(named, list) or len(named) > limits.max_phones:
                return Closed.INVALID
            if not all(isinstance(phone, str) and HASH.fullmatch(phone) for phone in named):
                return Closed.INVALID
            for phone, kept in list(core.phones.items()):
                if phone not in named:
                    del core.phones[phone]
                    kept.end(Closed.ENDED)
            for phone in named:
                if phone not in core.phones:
                    core.phones[phone] = _Phone(limits, self._clock)

    async def phone(self, websocket: WebSocket) -> None:
        async with self._connection(websocket, "phone"):
            first = await self._first(websocket, {"v", "route", "access"})
            core = self._cores.get(str(first["route"]))
            access = str(first["access"])
            phone = core.phones.get(_hash(access)) if core and _CREDENTIAL.fullmatch(access) else None
            if core is None or phone is None:
                raise _Over(Closed.UNAVAILABLE)
            if not phone.may_join():
                raise _Over(Closed.BUSY)
            await self._serve_phone(websocket, core, phone)

    async def _serve_phone(self, websocket: WebSocket, core: _Core, phone: _Phone) -> None:
        channel = _Channel()
        while len(phone.channels) >= self.limits.max_channels_per_phone:
            phone.channels.pop(0).end(Closed.ENDED)
        phone.channels.append(channel)
        self._waiting[channel.ticket] = channel
        try:
            raise _Over(await _first_of(channel.over, self._pipe(websocket, core, phone, channel)))
        except _Over as over:
            channel.end(over.code)  # The core's connection ends for the same reason.
            raise
        finally:
            channel.end(Closed.ENDED)
            self._waiting.pop(channel.ticket, None)
            if channel in phone.channels:
                phone.channels.remove(channel)

    async def channel(self, websocket: WebSocket) -> None:
        async with self._connection(websocket, "channel"):
            first = await self._first(websocket, {"v", "ticket"})
            channel = self._waiting.pop(str(first["ticket"]), None)
            if channel is None or channel.core.done():
                raise _Over(Closed.UNAVAILABLE)
            await self._send(websocket, _READY)
            if not channel.core.done():  # Cancelled if the phone went meanwhile.
                channel.core.set_result(websocket)
            # The phone's side reads from this connection. Here only its end is waited for.
            raise _Over(await asyncio.shield(channel.over))

    # Passing on ------------------------------------------------------------

    async def _pipe(self, phone_side: WebSocket, core: _Core, phone: _Phone, channel: _Channel) -> Closed:
        limits = self.limits
        try:
            async with asyncio.timeout(limits.core_timeout):
                await self._send(core.websocket, json.dumps({"open": channel.ticket}))
                core_side = await channel.core
        except (TimeoutError, _Over):
            return Closed.UNAVAILABLE
        await self._send(phone_side, _READY)
        up = asyncio.create_task(self._up(phone_side, core_side, phone.up))
        down = asyncio.create_task(self._down(core_side, phone_side, phone.down))
        try:
            done, _ = await asyncio.wait(
                {up, down}, timeout=limits.max_channel_seconds, return_when=asyncio.FIRST_COMPLETED
            )
            return next(iter(done)).result() if done else Closed.TIMEOUT
        finally:
            up.cancel()
            down.cancel()
            await asyncio.gather(up, down, return_exceptions=True)

    async def _up(self, phone: WebSocket, core: WebSocket, pace: _Bucket) -> Closed:
        while True:
            try:
                frame = await _bytes(phone)
            except WebSocketDisconnect:
                return Closed.ENDED
            if len(frame) > PHONE_FRAME_BYTES:
                return Closed.TOO_LARGE
            await pace.take(len(frame))
            await self._send(core, frame)

    async def _down(self, core: WebSocket, phone: WebSocket, pace: _Bucket) -> Closed:
        while True:
            frame = bytearray()
            last = False
            while not last:
                try:
                    piece = await _bytes(core)
                except WebSocketDisconnect as gone:
                    # A core may say that it does not know the phone's version of the protocol.
                    return Closed.VERSION if gone.code == Closed.VERSION else Closed.ENDED
                if len(piece) < 2 or piece[0] not in (_MORE, _LAST):
                    return Closed.INVALID
                if len(frame) + len(piece) - 1 > CORE_FRAME_BYTES:
                    return Closed.TOO_LARGE
                frame += piece[1:]
                last = piece[0] == _LAST
            await pace.take(len(frame))
            await self._send(phone, bytes(frame))

    async def _send(self, websocket: WebSocket, data: str | bytes) -> None:
        try:
            async with asyncio.timeout(self.limits.send_timeout):
                if isinstance(data, bytes):
                    await websocket.send_bytes(data)
                else:
                    await websocket.send_text(data)
        except TimeoutError:
            raise _Over(Closed.TIMEOUT) from None
        except (WebSocketDisconnect, RuntimeError):  # It went away, or was closed meanwhile.
            raise _Over(Closed.ENDED) from None

    # First messages --------------------------------------------------------

    @contextlib.asynccontextmanager
    async def _connection(self, websocket: WebSocket, kind: str) -> AsyncIterator[None]:
        """Close the connection with its reason. No reason ever repeats what someone sent."""
        code = Closed.FAILED
        try:
            yield
        except _Over as over:
            code = over.code
        except WebSocketDisconnect:
            code = Closed.ENDED
        except Exception as error:
            _log.error("relay event=failed kind=%s type=%s", kind, type(error).__name__)
        with contextlib.suppress(Exception):
            async with asyncio.timeout(self.limits.send_timeout):
                await websocket.close(code)
        _log.debug("relay event=closed kind=%s reason=%s", kind, code.name)

    async def _first(self, websocket: WebSocket, keys: set[str]) -> dict[str, Any]:
        """The first message, for which a stranger gets one of the few places and little time."""

        async def read() -> dict[str, Any]:
            await websocket.accept()
            return self._object(await _text(websocket), keys)

        with self._visitors.place(_address(websocket)) as gone:
            reading = asyncio.create_task(read())
            try:
                await asyncio.wait(
                    {reading, gone}, timeout=self.limits.join_timeout, return_when=asyncio.FIRST_COMPLETED
                )
                if not reading.done():
                    raise _Over(Closed.BUSY if gone.done() else Closed.TIMEOUT)
                first = reading.result()
            finally:
                reading.cancel()
        if first["v"] != 1 or isinstance(first["v"], bool):
            raise _Over(Closed.VERSION)
        return first

    def _object(self, text: str, keys: set[str]) -> dict[str, Any]:
        if len(text) > self.limits.max_text_chars:
            raise _Over(Closed.TOO_LARGE)
        try:
            message = json.loads(text)
        except (ValueError, RecursionError):
            raise _Over(Closed.INVALID) from None
        if not isinstance(message, dict) or set(message) != keys:
            raise _Over(Closed.INVALID)
        return message


def _end_phones(core: _Core) -> None:
    for phone in core.phones.values():
        phone.end(Closed.UNAVAILABLE)


async def _first_of(over: "asyncio.Future[Closed]", work: Any) -> Closed:
    """Run ``work`` until it is done or ``over`` is, and give the reason."""
    task = asyncio.ensure_future(work)
    try:
        await asyncio.wait({over, task}, return_when=asyncio.FIRST_COMPLETED)
        return over.result() if over.done() else task.result()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _text(websocket: WebSocket) -> str:
    message = await _message(websocket)
    text = message.get("text")
    if not isinstance(text, str):
        raise _Over(Closed.INVALID)
    return text


async def _bytes(websocket: WebSocket) -> bytes:
    data = (await _message(websocket)).get("bytes")
    if not isinstance(data, bytes):
        raise _Over(Closed.INVALID)
    return data


async def _message(websocket: WebSocket) -> Any:
    message = await websocket.receive()
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message.get("code") or 1000)
    return message


def relay_app(relay: Relay) -> Starlette:
    """The ASGI application of one relay. ``python -m pebbo.relay`` serves it."""

    async def health(_request: Request) -> Response:
        # That it answers, and nothing about who is connected.
        return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})

    app = Starlette(
        routes=[
            Route("/v1/health", health, methods=["GET"]),
            WebSocketRoute("/v1/core", relay.core),
            WebSocketRoute("/v1/phone", relay.phone),
            WebSocketRoute("/v1/channel", relay.channel),
        ]
    )
    app.router.redirect_slashes = False
    return app
