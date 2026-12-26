"""The core's connection to the relay (docs/relay.md).

While the owner has it switched on, one connection stays open. The core names the phones there that
may come, and names them anew as soon as one is paired or removed. While it is off there is no
connection, no attempt and no open host in the network guard.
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
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from pebbo import netguard
from pebbo.providers.service import hosts_of_others
from pebbo.remote.storage import RelayBook, RelaySetting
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
        store.when_phones_change(self._wake)

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        # They belong to the loop they are first waited for in.
        self._changing, self._phones_changed = asyncio.Lock(), asyncio.Event()
        await self.apply()

    async def stop(self) -> None:
        async with self._changing:
            await self._end()
            self._loop = None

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
            self._task = asyncio.create_task(self._stay(setting))

    async def _end(self) -> None:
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
                loop.call_soon_threadsafe(self._phones_changed.set)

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
                    await relay.recv()
            finally:
                naming.cancel()
                await asyncio.gather(naming, return_exceptions=True)

    async def _name_phones(self, relay: ClientConnection, setting: RelaySetting) -> None:
        named: list[str] | None = None
        try:
            while True:
                self._phones_changed.clear()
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
