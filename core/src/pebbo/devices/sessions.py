"""The open connections of an instance's bodies.

A pairing can end at any moment, and a body can connect again while its earlier connection
is still open. So a connection is never known by the number of its device alone, which an
earlier version gave to a later body once the row was gone. A :class:`BodySession` belongs to one
WebSocket, one pairing (the device row with its token) and one instance (its database), and
everything a body says or hears passes through it:

- Right before each message goes out, and after each one that came in, the session asks the
  database whether exactly its pairing still stands.
- A session that ended never exchanges anything again. What was still waiting to be sent is
  dropped, and whoever sent it learns that the body did not take it.
- The newest connection of a pairing wins and ends the earlier ones. The end of an earlier
  one touches nothing that belongs to a later one.

:class:`BodySessions` holds the sessions of one instance and limits how many conversations
run at the same time. All of this is in memory only: after a restart no session exists, and
each body connects again with its token.
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import threading
import time
import uuid
import weakref
from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import WebSocket
from loguru import logger
from starlette.websockets import WebSocketState

from pebbo.store import Device, Store

# Why a session ended, as the close code of the WebSocket.
NORMAL = 1000
NOT_ALLOWED = 1008  # The body did not keep to the protocol or to a limit.
TOO_BIG = 1009
FAILED = 1011
BUSY = 1013
NOT_PAIRED = 4401
REPLACED = 4409

# One message with sound. 60 ms of Opus take a few hundred bytes, and never more than 4 KB.
MAX_AUDIO_BYTES = 8 * 1024
# One JSON message, in characters.
MAX_TEXT_CHARACTERS = 16 * 1024
# A body that takes no message for this long is gone.
SEND_SECONDS = 5.0
# How long to wait for the closing message to leave.
CLOSE_SECONDS = 2.0
# Conversations at the same time in one instance, with those that are still being stopped.
MAX_CONVERSATIONS = 8
# How long a new connection waits for the body's earlier conversation to stop. The firmware
# waits ten seconds for the core's hello.
HANDOVER_SECONDS = 5.0


class BodySession:
    """One connection of a paired body."""

    def __init__(self, websocket: WebSocket, store: Store, device: Device) -> None:
        self.id = str(uuid.uuid4())
        self.websocket = websocket
        self.device = device
        # The pipeline that runs for this connection.
        self.conversation: asyncio.Task[None] | None = None
        self._store = store
        self._loop = asyncio.get_running_loop()
        self._code: int | None = None
        # Done once the session ended, for whoever waits for that.
        self.over: asyncio.Future[None] = self._loop.create_future()
        # What is being received or sent right now. It stops with the session.
        self._work: set[asyncio.Task[Any]] = set()
        self._sending = asyncio.Lock()
        self._closing: asyncio.Task[None] | None = None

    @property
    def ended(self) -> bool:
        return self._code is not None

    def alive(self) -> bool:
        """Whether this session may exchange anything right now. Asks the database each time."""
        if self._code is not None:
            return False
        try:
            paired = self._store.is_paired(self.device)
        except sqlite3.Error as error:
            logger.warning("The pairing of a body could not be checked: {}", type(error).__name__)
            self.end(FAILED)
            return False
        if not paired:
            self.end(NOT_PAIRED)
        return paired

    def counts(self) -> bool:
        """Whether a sentence that was finished in this session still says who was there.

        It does while the session stands, and also after the body only hung up. It does not once
        the body was removed, a newer connection took over or something failed.
        """
        if self.alive():
            return True
        if self._code != NORMAL:
            return False
        try:
            return self._store.is_paired(self.device)
        except sqlite3.Error:
            return False

    def end(self, code: int = NORMAL) -> None:
        """End the session at once. The first reason counts. May be called from any thread."""
        if self._code is not None:
            return
        self._code = code
        try:
            here = asyncio.get_running_loop() is self._loop
        except RuntimeError:
            here = False
        if here:
            self._stop()
        else:
            with contextlib.suppress(RuntimeError):  # The loop is closed, and the session with it.
                self._loop.call_soon_threadsafe(self._stop)

    def _stop(self) -> None:
        if not self.over.done():
            self.over.set_result(None)
        for task in self._work:
            task.cancel()

    async def receive(self, seconds: float | None = None) -> str | bytes | None:
        """The body's next message, or ``None`` once the session is over.

        A body that sends nothing for ``seconds`` ends the session.
        """
        if not self.alive():
            return None
        message = await self._while_open(self.websocket.receive(), seconds)
        if message is None:
            return None
        if message["type"] == "websocket.disconnect":
            self.end()
            return None
        data: str | bytes | None = message.get("bytes")
        if data is None:
            data = str(message.get("text") or "")
        if len(data) > (MAX_AUDIO_BYTES if isinstance(data, bytes) else MAX_TEXT_CHARACTERS):
            logger.warning("Pebbo body {} sent a message that is too big", self.device.id)
            self.end(TOO_BIG)
            return None
        return data if self.alive() else None

    async def send(self, data: str | bytes, *, allowed: Callable[[], bool] | None = None) -> bool:
        """Send one message. A withdrawn packet is dropped without ending the session."""

        async def deliver() -> bool:
            # Asked here, with nothing in between, because the task may have had to wait.
            if not self.alive():
                return False
            if isinstance(data, bytes):
                if allowed is not None and not allowed():
                    return False
                await self.websocket.send_bytes(data)
            else:
                await self.websocket.send_text(data)
            return True

        async with self._sending:
            return bool(await self._while_open(deliver(), SEND_SECONDS))

    async def _while_open[T](self, work: Coroutine[Any, Any, T], seconds: float | None) -> T | None:
        """The result of ``work``, or ``None`` if the session ended before or the time ran out."""
        if self.ended:
            work.close()
            return None
        task = asyncio.create_task(work)
        self._work.add(task)
        try:
            await asyncio.wait({task}, timeout=seconds)
        finally:
            finished = task.done()
            task.cancel()
            self._work.discard(task)
        if not finished:
            logger.info("Pebbo body {} does not answer", self.device.id)
            self.end(NOT_ALLOWED)
            return None
        if task.cancelled():
            return None
        if (error := task.exception()) is not None:  # The body went away.
            logger.debug("The connection of a body failed: {}", type(error).__name__)
            self.end()
            return None
        return task.result()

    async def close(self) -> None:
        """Tell the body that it is over. Never waits long for a body that is gone."""
        self.end()
        if self._closing is None:
            self._closing = asyncio.create_task(self._close(self._code or NORMAL))
        await asyncio.wait({self._closing}, timeout=CLOSE_SECONDS)

    async def _close(self, code: int) -> None:
        states = (self.websocket.client_state, self.websocket.application_state)
        if states == (WebSocketState.CONNECTED, WebSocketState.CONNECTED):
            with contextlib.suppress(Exception):
                await self.websocket.close(code)

    def leave(self) -> None:
        """Nobody waits for the closing message any more."""
        if self._closing is not None:
            self._closing.cancel()


def _same_pairing(one: Device, other: Device) -> bool:
    """Not just the same number, which an earlier version gave to a later body as well."""
    return (one.id, one.token_hash) == (other.id, other.token_hash)


class BodySessions:
    """The sessions of one instance's bodies."""

    def __init__(self) -> None:
        # Both by device number, each with the newest session only.
        self._greeting: dict[int, BodySession] = {}
        self._talking: dict[int, BodySession] = {}
        # The sessions that take up one of the conversations, also while they are being stopped.
        self._busy: set[BodySession] = set()

    def open(self, websocket: WebSocket, store: Store, device: Device) -> BodySession:
        """A paired body connects. An earlier attempt that never said hello ends."""
        session = BodySession(websocket, store, device)
        earlier = self._greeting.get(device.id)
        self._greeting[device.id] = session
        if earlier is not None:
            earlier.end(REPLACED)
        return session

    async def admit(self, session: BodySession) -> bool:
        """The body said hello. Ends its earlier conversation and makes room for the new one."""
        if not session.alive():
            return False
        number = session.device.id
        if self._greeting.get(number) is session:
            del self._greeting[number]
        earlier = self._talking.get(number)
        self._talking[number] = session
        if earlier is not None:
            earlier.end(REPLACED)
        await self._handover(session)
        if not session.alive():
            return False
        # A conversation that has stopped may still say goodbye to its body. That takes no place.
        running = [each for each in self._busy if each.conversation is None or not each.conversation.done()]
        if len(running) >= MAX_CONVERSATIONS:
            logger.warning("Too many bodies are connected at the same time")
            session.end(BUSY)
            return False
        self._busy.add(session)
        return True

    async def _handover(self, session: BodySession) -> None:
        """Wait a moment for the earlier conversations of this pairing to stop."""
        until = time.monotonic() + HANDOVER_SECONDS
        while not session.ended and (left := until - time.monotonic()) > 0:
            stopping = {
                other.conversation
                for other in self._busy
                if _same_pairing(other.device, session.device)
                and other.conversation is not None
                and not other.conversation.done()
            }
            if not stopping:
                return
            await asyncio.wait({*stopping, session.over}, timeout=left, return_when=asyncio.FIRST_COMPLETED)

    def release(self, session: BodySession) -> None:
        """The connection is over. Its place is free once its conversation has stopped, too."""
        for sessions in (self._greeting, self._talking):
            if sessions.get(session.device.id) is session:
                del sessions[session.device.id]
        if session.conversation is None or session.conversation.done():
            self._busy.discard(session)
        else:
            session.conversation.add_done_callback(lambda _task: self._busy.discard(session))

    def end_unpaired(self) -> None:
        """End every session whose pairing no longer stands. The others notice nothing."""
        for session in [*self._greeting.values(), *self._talking.values()]:
            session.alive()

    def online(self, device: Device) -> bool:
        """Whether a conversation runs with this body, in this pairing."""
        session = self._talking.get(device.id)
        return (
            session is not None
            and session.conversation is not None
            and not session.ended
            and _same_pairing(session.device, device)
        )


_instances: weakref.WeakKeyDictionary[Store, BodySessions] = weakref.WeakKeyDictionary()
_instances_lock = threading.Lock()


def sessions_for(store: Store) -> BodySessions:
    """The body sessions of the Pebbo instance that owns this database."""
    with _instances_lock:
        sessions = _instances.get(store)
        if sessions is None:
            sessions = _instances[store] = BodySessions()
        return sessions
