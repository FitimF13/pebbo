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
sentence, or may have been, the timer stays. What was said or heard before it changes nothing. What
is cancelled after that wait are the timers that ran when the stop was heard, never one that was
started since.

The same request said once more in that pause is no other sentence: the pause begins anew, and the
request stays the one it was. Where Pebbo needs the wake phrase it sleeps by then, and the second
time wakes it as little as anything else. It only keeps what was asked of an awake Pebbo.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from loguru import logger

from pebbo.store import Store
from pebbo.timers import LocalTimers, StopWish, stop_asked
from pebbo.tools.registry import ToolContext, ToolRegistry
from pebbo.tools.timers import VOICE, kept_sentence
from pebbo.voice.floor import Floor
from pebbo.voice.turn_end import UNFINISHED_PAUSE_SECONDS

CANCEL = "cancel_timer"
# How long after a stop sentence the person may go on with it, as after any unfinished sentence.
GO_ON_SECONDS = UNFINISHED_PAUSE_SECONDS


@dataclass(frozen=True, eq=False)
class _Request:
    """A stop of timers as one sentence asked for it."""

    wanted: StopWish
    # The newest timer that ran when it was asked for first. A later one is not meant.
    until: int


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
        allowed: Callable[[], bool] | None = None,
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
            allowed: Whether the client may still have something done, see :class:`ToolContext`.
        """
        self._timers, self._registry, self._store, self._state = timers, registry, store, state
        self._own_voice = own_voice
        self._floor = floor
        self._allowed = allowed
        self._work: set[asyncio.Task[None]] = set()
        # What was asked for last, as long as Pebbo waits whether that sentence goes on.
        self._open: _Request | None = None

    def heard(self, text: str) -> bool:
        """A stop word ended the listening with ``text``. Whether that may also stop a timer here.

        Call it only for a conversation that was awake, after it was stopped and before the floor
        is told of this transcript. It never raises: whatever goes wrong here, the stop has happened.
        """
        try:
            wanted = stop_asked(text)
            if wanted is None or not self._timers.running or self._own_voice(text):
                return False
            if self.again(text):
                return True
            # What the request is about: the timers that run right now.
            self._wait(_Request(wanted, self._timers.newest))
        except Exception as error:
            logger.warning("A stop could not be checked for a timer: {}", type(error).__name__)
            return False
        return True

    def again(self, text: str) -> bool:
        """A stop word was heard with ``text``. Whether it repeats what Pebbo still waits on.

        For a stop word said to a Pebbo that sleeps, and like :meth:`heard` before the floor is told
        of this transcript. It asks for nothing new: without a request from an awake conversation
        whose pause still runs it does nothing. With one, the person gets the pause once more.
        It never raises.
        """
        try:
            asked = self._open
            if asked is None or stop_asked(text) != asked.wanted or self._own_voice(text):
                return False
            # The wait for the first time ends by itself: this sentence came after that one.
            self._wait(_Request(asked.wanted, asked.until))
        except Exception as error:
            logger.warning("A repeated stop could not be checked for a timer: {}", type(error).__name__)
            return False
        return True

    def _wait(self, asked: _Request) -> None:
        """Carry ``asked`` out once the sentence that was just heard has stayed all that was said."""
        sentence = self._floor.being_sorted if self._floor is not None else 0
        self._open = asked
        task = asyncio.create_task(self._cancel(asked, sentence))
        self._work.add(task)
        task.add_done_callback(self._work.discard)

    async def _whole(self, sentence: int) -> bool:
        """Wait for what the person may add. Whether the stop sentence stayed all they said."""
        if self._floor is None:
            return True
        await asyncio.sleep(GO_ON_SECONDS)
        # Words that were never understood may have been "nicht".
        return await self._floor.nothing_after(sentence)

    async def _cancel(self, asked: _Request, sentence: int) -> None:
        try:
            try:
                whole = await self._whole(sentence)
            finally:
                # Whatever is said from here on is no repetition any more.
                if self._open is asked:
                    self._open = None
            if not whole:
                logger.info("Stop word for a timer: more was said after it")
                return
            # A guest's call: whoever speaks here may do this, so nobody has to be recognised.
            context = ToolContext(
                self._store,
                None,
                self._state,
                allowed=self._allowed,
                origin=VOICE,
                timers_until=asked.until,
            )
            arguments = {"all": True} if asked.wanted == "all" else {}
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
