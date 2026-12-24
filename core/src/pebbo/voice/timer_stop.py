"""A stop word that also means the timer of this conversation: "Stopp den Timer" (decision 146).

A stop word ends the conversation at once and without an answer (decision 39), and no model ever
sees the sentence. That stays so. But someone who says "Stopp den Timer" at a Pebbo where a timer
runs means that timer, and nothing else would tell Pebbo.

So the conversation hands every sentence that stopped it to :meth:`TimerStop.heard`, after it has
stopped. If the sentence is one of the few whole requests in :func:`pebbo.timers.stop_asked` and a
timer runs here, the timer is cancelled through the tool everyone may use, as a guest's call, and
one fixed sentence says what happened. No model decides anything, so none can pick another action,
another device or another timer. With several timers the tool cancels none, and Pebbo names them.

Speech recognition hands over what was said piece by piece, and a short pause ends a piece. "Stopp
den Timer", a breath, "nicht" is one sentence in two pieces, and it is no request to stop a timer.
The stop itself never waits, but the timer does: Pebbo gives the person the pause an unfinished
sentence gets, and waits for words that were begun by then. If anything was said after the stop
sentence, or may have been, the timer stays. What is cancelled after that wait are the timers that
ran when the stop was heard, never one that was started since.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from loguru import logger

from pebbo.store import Store
from pebbo.timers import LocalTimers, stop_asked
from pebbo.tools.registry import ToolContext, ToolRegistry
from pebbo.tools.timers import VOICE, kept_sentence
from pebbo.voice.floor import Floor
from pebbo.voice.turn_end import UNFINISHED_PAUSE_SECONDS

CANCEL = "cancel_timer"
# How long after a stop sentence the person may go on with it, as after any unfinished sentence.
GO_ON_SECONDS = UNFINISHED_PAUSE_SECONDS


class TimerStop:
    """Cancels the timers of one conversation when a stop word asked for exactly that."""

    def __init__(
        self,
        timers: LocalTimers,
        registry: ToolRegistry,
        store: Store,
        state: Any,
        *,
        own_voice: Callable[[str], bool] = lambda _text: False,
        floor: Floor | None = None,
    ) -> None:
        """
        Args:
            timers: The timers of this conversation.
            registry: The tools, with their permissions and approvals.
            store: The database the tools run on.
            state: The state of this conversation, which is how the tool finds its timers.
            own_voice: Whether a transcript may hold Pebbo's own voice. Then nobody can tell
                what the person said, and it stays a stop and nothing more.
            floor: What is being said in this conversation. With it, a stop sentence the person
                goes on with is no request any more. Without it nobody can go on.
        """
        self._timers, self._registry, self._store, self._state = timers, registry, store, state
        self._own_voice = own_voice
        self._floor = floor
        self._work: set[asyncio.Task[None]] = set()

    def heard(self, text: str) -> bool:
        """A stop word ended the listening with ``text``. Whether that may also stop a timer here.

        Call it only for a conversation that was awake, after it was stopped and before the floor
        is told of this transcript. It never raises: whatever goes wrong here, the stop has happened.
        """
        try:
            wanted = stop_asked(text)
            if wanted is None or not self._timers.running or self._own_voice(text):
                return False
            # What the request is about, and what was said so far: both as they are right now.
            until = self._timers.newest
            said = (self._floor.transcripts, self._floor.lost) if self._floor is not None else None
        except Exception as error:
            logger.warning("A stop could not be checked for a timer: {}", type(error).__name__)
            return False
        task = asyncio.create_task(self._cancel(wanted == "all", until, said))
        self._work.add(task)
        task.add_done_callback(self._work.discard)
        return True

    async def _whole(self, said: tuple[int, int] | None) -> bool:
        """Wait for what the person may add. Whether the stop sentence stayed all they said."""
        if self._floor is None or said is None:
            return True
        transcripts, lost = said
        await asyncio.sleep(GO_ON_SECONDS)
        # Words that were begun are waited for. Words that were never understood may have been "nicht".
        if not await self._floor.understood(lost):
            return False
        # The stop sentence itself is the one transcript that was still to be counted.
        return self._floor.transcripts <= transcripts + 1

    async def _cancel(self, everything: bool, until: int, said: tuple[int, int] | None) -> None:
        try:
            if not await self._whole(said):
                logger.info("Stop word for a timer: the sentence went on")
                return
            # A guest's call: whoever speaks here may do this, so nobody has to be recognised.
            context = ToolContext(self._store, None, self._state, origin=VOICE)
            arguments = {"all": True, "until": until} if everything else {"until": until}
            result = await self._registry.call(CANCEL, arguments, context)
            logger.info("Stop word for a timer: {}", result.outcome)
            if result.outcome == "cancelled":
                await self._timers.tell(result.say)
            elif result.outcome == "which":
                # No question: the conversation has ended, so nobody may be listening for an answer.
                await self._timers.tell(kept_sentence(self._timers, result.data["seconds"]))
        except Exception as error:
            # Only its type: the message of a speech error may repeat what was to be said.
            logger.warning("A timer could not be stopped by word: {}", type(error).__name__)

    async def settled(self) -> None:
        """Wait until what was asked for so far is done and said."""
        while self._work:
            await asyncio.gather(*self._work, return_exceptions=True)

    async def close(self) -> None:
        """The conversation is over. Nothing that still waits is done or said."""
        for task in list(self._work):
            task.cancel()
        await self.settled()
