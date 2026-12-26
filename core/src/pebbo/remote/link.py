"""The core's connection to the relay (docs/relay.md).

While the owner has it switched on, one connection stays open. The core names the phones there that
may come, and names them anew as soon as one is paired or removed. For every phone that comes, the relay
sends a ticket, and the core opens one more connection for it (:mod:`pebbo.remote.channel`). While it
is off there is no connection, no attempt and no open host in the network guard.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
from collections.abc import AsyncIterator
from typing import Any, Literal

from loguru import logger
from starlette.types import ASGIApp
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from pebbo import identity, netguard
from pebbo.providers.service import hosts_of_others
from pebbo.remote.channel import PhoneChannel
from pebbo.remote.gate import Gate
from pebbo.remote.session import PHONE_FRAME_BYTES, SessionBroken
from pebbo.remote.storage import MAX_PHONES, RelayBook, RelaySetting
from pebbo.store import Store

# "refused": the operator has not admitted this instance. "replaced": another core has its place.
# "outdated": the relay speaks another version. "locked": the key for the relay cannot be read.
State = Literal["off", "connecting", "connected", "unreachable", "refused", "replaced", "outdated", "locked"]

# Close codes of the relay that say why it does not keep the core.
_REASONS: dict[int, State] = {4401: "refused", 4406: "outdated", 4409: "replaced"}
_READY = {"v": 1, "ready": True}
# The relay itself only sends short texts to the core.
_TEXT_BYTES = 4096
_ANSWER_SECONDS = 10.0
_CLOSE_SECONDS = 5.0
# A relay lets each phone have two connections, and a third while it ends the first.
_MOST_CHANNELS = 3 * MAX_PHONES
# How long sessions may take for their last word, and the relay for passing it on.
_LAST_WORD_SECONDS = 6.0
_PASSING_SECONDS = 1.0

# The library writes every frame to its log at the level DEBUG, also the one with the key.
_silent = logging.getLogger("pebbo.remote.websockets")
_silent.setLevel(logging.CRITICAL + 1)


class _Connect(connect):
    """Goes to the owner's host and nowhere else: a relay that redirects is not followed."""

    def process_redirect(self, exc: Exception) -> Exception | str:
        return exc


class NotReady(Exception):
    """The relay did not answer as one."""


class RelayLink:
    def __init__(self, store: Store, *, delays: tuple[float, float] = (1.0, 60.0)) -> None:
        self.book = RelayBook(store)
        self.state: State = "off"
        self._store = store
        # How long to wait before the next attempt, at first and at most.
        self._delays = delays
        self._loop: asyncio.AbstractEventLoop | None = None
        self._changing = asyncio.Lock()
        self._phones_changed = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._host = ""
        # Whether phones may come in. Not any more from the moment the connection is to end.
        self._open = False
        self._gate: Gate | None = None
        # The connections for single phones, each with its session once there is one.
        self._channels: dict[asyncio.Task[None], PhoneChannel | None] = {}
        # Requests that are carried out. They may outlive the connection they came over.
        self._running: set[asyncio.Task[None]] = set()
        store.when_phones_change(self._wake)

    def serve(self, phone_api: ASGIApp) -> None:
        """Answer phones from this application, which must have the phone API and nothing else."""
        self._gate = Gate(self._store, phone_api)

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        # They belong to the loop they are first waited for in.
        self._changing, self._phones_changed = asyncio.Lock(), asyncio.Event()
        await self.apply()

    async def stop(self) -> None:
        async with self._changing:
            await self._end()
            self._loop = None
            for request in self._running:
                request.cancel()
            await asyncio.gather(*self._running, return_exceptions=True)

    async def apply(self) -> None:
        """Do what is stored now. When this returns, nothing of the earlier setting is connected."""
        if self._loop is None:
            return
        async with self._changing:
            await self._end()
            if self._loop is None:  # Stopped while this waited.
                return
            setting = await asyncio.to_thread(self.book.setting)
            if setting is None or not setting.enabled:
                return
            if not setting.key:
                self._now("locked")
                return
            self._now("connecting")
            self._host = setting.host
            self._open = True
            self._task = asyncio.create_task(self._stay(setting))

    async def _end(self) -> None:
        # From here on nobody new: the connection to the relay still stands while the sessions end.
        self._open = False
        # First the phones hear it. After the core's own connection the relay cuts them off.
        for task, channel in list(self._channels.items()):
            if channel is not None and channel.opened:
                channel.stop()
            else:
                task.cancel()
        if self._channels:
            await asyncio.wait(set(self._channels), timeout=_LAST_WORD_SECONDS)
        for task in list(self._channels):
            task.cancel()
        await asyncio.gather(*self._channels, return_exceptions=True)
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self._host:
            hosts = {self._host} - await asyncio.to_thread(hosts_of_others, self._store)
            self._host = ""
            if hosts:
                netguard.revoke(hosts)
        self._now("off")

    def _wake(self) -> None:
        """A phone came or went. Called from any thread, with the store's lock held."""
        loop = self._loop
        if loop is not None:
            with contextlib.suppress(RuntimeError):  # The loop ended meanwhile.
                loop.call_soon_threadsafe(self._look)

    def _look(self) -> None:
        for channel in self._channels.values():
            if channel is not None:
                channel.look()
        self._phones_changed.set()

    def _now(self, state: State) -> None:
        if state != self.state:
            logger.info("Relay: {}", state)
        self.state = state

    # Staying connected --------------------------------------------------------

    async def _stay(self, setting: RelaySetting) -> None:
        first, longest = self._delays
        delay = first
        loop = asyncio.get_running_loop()
        while True:
            began = loop.time()
            reason: State = "unreachable"
            try:
                await self._serve(setting)
            except ConnectionClosed as closed:
                reason = _REASONS.get(closed.rcvd.code if closed.rcvd else 0, reason)
            except (OSError, WebSocketException, NotReady):
                pass
            except Exception as error:
                logger.error("The connection to the relay failed: {}", type(error).__name__)
            self._now(reason)
            if reason != "unreachable":
                delay = longest  # Only a person can change that.
            elif loop.time() - began > longest:
                delay = first
            await asyncio.sleep(delay * random.uniform(0.5, 1.0))  # noqa: S311 - only spreads attempts
            delay = min(2 * delay, longest)

    async def _serve(self, setting: RelaySetting) -> None:
        """One connection, from its beginning to its end. It never returns, only raises."""
        first = {"v": 1, "route": setting.route, "key": setting.key}
        async with self._connected(setting, "/v1/core", first, _TEXT_BYTES) as relay:
            self._now("connected")
            naming = asyncio.create_task(self._name_phones(relay, setting))
            try:
                while True:
                    self._come_for(setting, await relay.recv())
            finally:
                naming.cancel()
                await asyncio.gather(naming, return_exceptions=True)

    async def _name_phones(self, relay: ClientConnection, setting: RelaySetting) -> None:
        named: list[str] | None = None
        try:
            while True:
                self._phones_changed.clear()
                await self._let_go()
                phones = await asyncio.to_thread(self.book.phones, setting)
                if phones != named:
                    await relay.send(json.dumps({"phones": phones}))
                    named = phones
                await self._phones_changed.wait()
        except ConnectionClosed:
            pass
        except Exception as error:
            # Rather no connection than one that still lets a removed phone through.
            logger.error("The phones could not be named to the relay: {}", type(error).__name__)
            await relay.close()

    async def _let_go(self) -> None:
        """Wait until phones that were removed heard it. The relay cuts off whom the core stops naming."""
        ending = {task for task, channel in self._channels.items() if channel is not None and channel.look()}
        if ending:
            await asyncio.wait(ending, timeout=_LAST_WORD_SECONDS)
            await asyncio.sleep(_PASSING_SECONDS)

    # Phones -------------------------------------------------------------------

    def _come_for(self, setting: RelaySetting, message: str | bytes) -> None:
        """The relay says that a phone waits. Anything else it says means nothing here."""
        try:
            said = json.loads(message)
        except (ValueError, RecursionError):
            return
        ticket = said.get("open") if isinstance(said, dict) else None
        if not isinstance(ticket, str) or self._gate is None:
            return
        if not self._open or len(self._channels) >= _MOST_CHANNELS:
            return
        task = asyncio.create_task(self._channel(setting, ticket, self._gate))
        self._channels[task] = None
        task.add_done_callback(lambda done: self._channels.pop(done, None))

    async def _channel(self, setting: RelaySetting, ticket: str, gate: Gate) -> None:
        this = asyncio.current_task()
        assert this is not None and self._store.path is not None  # noqa: S101 - for the type checker
        try:
            own = await asyncio.to_thread(identity.load, self._store.path)
            first = {"v": 1, "ticket": ticket}
            async with self._connected(setting, "/v1/channel", first, PHONE_FRAME_BYTES) as socket:
                channel = self._channels[this] = PhoneChannel(socket, gate, own, self._running)
                await channel.run()
        except identity.IdentityError as error:
            logger.warning("No phone can come over the relay: {}", type(error).__name__)
        except (OSError, WebSocketException, NotReady, SessionBroken) as error:
            logger.debug("A phone's connection over the relay ended: {}", type(error).__name__)
        except Exception as error:
            logger.error("A phone's connection over the relay failed: {}", type(error).__name__)

    @contextlib.asynccontextmanager
    async def _connected(
        self, setting: RelaySetting, path: str, first: dict[str, Any], max_size: int
    ) -> AsyncIterator[ClientConnection]:
        """A connection to the relay after both said their first word."""
        # Each time, because whoever else used this host may have closed it for everyone.
        netguard.allow((setting.host,))
        async with _Connect(
            setting.address + path,
            proxy=None,
            compression=None,
            user_agent_header=None,
            max_size=max_size,
            open_timeout=_ANSWER_SECONDS,
            close_timeout=_CLOSE_SECONDS,
            logger=_silent,
        ) as relay:
            await relay.send(json.dumps(first))
            async with asyncio.timeout(_ANSWER_SECONDS):
                answer = await relay.recv()
            try:
                ready = isinstance(answer, str) and json.loads(answer) == _READY
            except (ValueError, RecursionError):
                ready = False
            if not ready:
                raise NotReady
            yield relay
