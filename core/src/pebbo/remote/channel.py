"""One phone's connection over the relay, from its hello to its end.

The phone's frames are read in order. Its requests are carried out side by side, and each answer goes
out when it is ready. Before every single answer the pairing is looked up again. When it ends, the
session ends at once with ``unpaired``, also while a request is under way: what that request still
does follows its own checks, as at home, and its answer goes to nobody. If a part of an answer is out
already, no further part follows, and the connection ends without a word.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from typing import Any

from loguru import logger
from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosed

from pebbo.identity import Identity
from pebbo.remote.gate import Gate
from pebbo.remote.session import (
    SESSION_SECONDS,
    VERSION,
    AnswerTooLarge,
    CoreSession,
    EndReason,
    Opened,
    Request,
    SessionBroken,
    SessionExpired,
)

# The relay's code for a phone that speaks another version (docs/relay.md).
_OTHER_VERSION = 4406
# How long the phone may take for its hello, and then for its first message.
_FIRST_SECONDS = 10.0
# How long answers that are under way get after the session's time is up.
_LATE_SECONDS = 120.0
# How long the relay may take for one frame.
_SEND_SECONDS = 30.0
# How long the last frame may take.
_LAST_SECONDS = 5.0
# A frame goes to the relay in pieces, each after a byte that says whether more follow.
_PIECE_BYTES = 65_536
_MORE, _LAST = b"\x00", b"\x01"

TOO_LARGE = '{"detail":"Diese Antwort ist zu gross für unterwegs."}'


async def _first(one: asyncio.Future[Any], other: asyncio.Future[Any], seconds: float) -> None:
    """Wait until one of the two is done, or the time is up."""
    await asyncio.wait({one, other}, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)


class PhoneChannel:
    def __init__(
        self,
        socket: ClientConnection,
        gate: Gate,
        identity: Identity,
        running: set[asyncio.Task[None]],
        *,
        seconds: int = SESSION_SECONDS,
    ) -> None:
        self._socket = socket
        self._gate = gate
        self._identity = identity
        # Requests that are carried out. They outlive the connection, as at home.
        self._running = running
        self._seconds = seconds
        self._token = ""
        self._own: set[asyncio.Task[None]] = set()
        self._sending = asyncio.Lock()
        # Whether a part of a frame is out and the rest is not. The phone can read nothing after it.
        self._torn = False
        self._over = False
        # Why the session has to end, once something outside of it says so.
        self._ending: asyncio.Future[EndReason] = asyncio.get_running_loop().create_future()

    # From outside -------------------------------------------------------------

    @property
    def opened(self) -> bool:
        """Whether the phone has said who it is, so that it can be told why the session ends."""
        return self._token != ""

    def look(self) -> bool:
        """End the session if its pairing is gone. Returns whether it is ending."""
        if self._token and not self._gate.holds(self._token):
            self._end("unpaired")
        return self._ending.done()

    def stop(self) -> None:
        self._end("stopped")

    def _end(self, reason: EndReason) -> None:
        if not self._ending.done():
            self._ending.set_result(reason)

    # The session --------------------------------------------------------------

    async def run(self) -> None:
        """Serve the phone until one side ends it.

        Raises:
            ConnectionClosed, SessionBroken, TimeoutError: It ended because of the other side.
        """
        try:
            await self._serve()
        except BaseException:
            if self._sending.locked():
                # A proper close would wait behind what the relay does not take.
                self._socket.transport.abort()
            raise

    async def _serve(self) -> None:
        async with asyncio.timeout(_FIRST_SECONDS):
            hello = await self._frame()
        if hello[:1] != bytes((VERSION,)):
            await self._socket.close(_OTHER_VERSION)
            return
        session = CoreSession(self._identity, hello, valid_seconds=self._seconds)
        ends_at = time.monotonic() + self._seconds
        await self._send(session.offer)
        async with asyncio.timeout(_FIRST_SECONDS):
            opened = session.receive(await self._frame())
        if not isinstance(opened, Opened):
            raise SessionBroken("The first message does not open the session.")
        self._token = opened.token
        if not self.look():
            if not self._gate.belongs(opened.token, opened.access):
                raise SessionBroken("The access is not the one of this phone.")
            await self._say(session, session.opened)
            reading = asyncio.create_task(self._read(session))
            try:
                left = ends_at - time.monotonic()
                await _first(reading, self._ending, left)
                if reading.done() and not self._ending.done():
                    with contextlib.suppress(SessionExpired):
                        reading.result()
            finally:
                reading.cancel()
                await asyncio.gather(reading, return_exceptions=True)
            if not self._ending.done() and self._own:
                # Accepted in time, so these are still answered.
                late = asyncio.ensure_future(asyncio.wait(set(self._own)))
                await _first(late, self._ending, _LATE_SECONDS)
                late.cancel()
        await self._last_word(session, self._ending.result() if self._ending.done() else "expired")

    async def _read(self, session: CoreSession) -> None:
        slots = self._gate.slots(self._token)
        while True:
            asked = session.receive(await self._frame())
            if not isinstance(asked, Request):
                raise SessionBroken("A session is opened once.")
            # Whoever asks for more at once waits here, and only the phone itself notices.
            await slots.acquire()
            task = asyncio.create_task(self._answer(session, asked, slots))
            for tasks in (self._own, self._running):
                tasks.add(task)
                task.add_done_callback(tasks.discard)

    async def _answer(self, session: CoreSession, asked: Request, slots: asyncio.Semaphore) -> None:
        try:
            if self.look():
                return
            status, body = await self._gate.carry_out(self._token, asked)
            try:
                await self._say(session, lambda: session.answer(asked.number, status, body))
            except AnswerTooLarge:
                await self._say(session, lambda: session.answer(asked.number, 500, TOO_LARGE))
        except TimeoutError:
            self._end("expired")  # The phone may start a new session.
        except (ConnectionClosed, SessionBroken):
            pass  # Nobody is there any more to hear it.
        except Exception as error:
            logger.error("An answer over the relay failed: {}", type(error).__name__)
        finally:
            # Only now: an answer that waits for the relay takes up memory.
            slots.release()

    # Frames -------------------------------------------------------------------

    async def _say(self, session: CoreSession, seal: Callable[[], bytes]) -> None:
        """Send one message, if the pairing stands at this moment."""
        async with self._sending:  # The order of sealing is the order of sending.
            if self._over or self.look():
                return
            await self._send(seal())

    async def _last_word(self, session: CoreSession, reason: EndReason) -> None:
        self._over = True
        if not self._torn:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(_LAST_SECONDS), self._sending:
                    await self._send(session.ended(reason))
                    return
        # A proper close would wait behind what the relay does not take.
        self._socket.transport.abort()

    async def _frame(self) -> bytes:
        frame = await self._socket.recv()
        if not isinstance(frame, bytes):
            raise SessionBroken("A frame is text.")
        return frame

    async def _send(self, frame: bytes) -> None:
        async with asyncio.timeout(_SEND_SECONDS):
            for start in range(0, len(frame), _PIECE_BYTES):
                if start and self.look():
                    raise SessionBroken("The session ended within a frame.")
                self._torn = start + _PIECE_BYTES < len(frame)
                piece = frame[start : start + _PIECE_BYTES]
                await self._socket.send((_MORE if self._torn else _LAST) + piece)
