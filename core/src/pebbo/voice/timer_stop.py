"""A stop word that also means the timer of this conversation: "Stopp den Timer" (decision 146).

A stop word ends the conversation at once and without an answer (decision 39), and no model ever
sees the sentence. That stays so. But someone who says "Stopp den Timer" at a Pebbo where a timer
runs means that timer, and nothing else would tell Pebbo.

So the conversation hands every sentence that stopped it to :meth:`TimerStop.heard`, after it has
stopped. If the sentence is one of the few whole requests in :func:`pebbo.timers.stop_asked` and a
timer runs here, the timer is cancelled through the tool everyone may use, as a guest's call, and
the tool's own sentence says what happened. No model decides anything, so none can pick another
action, another device or another timer. With several timers the tool cancels none and names them.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from loguru import logger

from pebbo.store import Store
from pebbo.timers import LocalTimers, stop_asked
from pebbo.tools.registry import ToolContext, ToolRegistry

CANCEL = "cancel_timer"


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
    ) -> None:
        """
        Args:
            timers: The timers of this conversation.
            registry: The tools, with their permissions and approvals.
            store: The database the tools run on.
            state: The state of this conversation, which is how the tool finds its timers.
            own_voice: Whether a transcript may hold Pebbo's own voice. Then nobody can tell
                what the person said, and it stays a stop and nothing more.
        """
        self._timers, self._registry, self._store, self._state = timers, registry, store, state
        self._own_voice = own_voice
        self._work: set[asyncio.Task[None]] = set()

    def heard(self, text: str) -> bool:
        """A stop word ended the listening with ``text``. Whether that also stops a timer here.

        Call it only for a conversation that was awake, and after it was stopped. It never raises:
        whatever goes wrong here, the stop has happened.
        """
        try:
            wanted = stop_asked(text)
            if wanted is None or not self._timers.running or self._own_voice(text):
                return False
        except Exception as error:
            logger.warning("A stop could not be checked for a timer: {}", type(error).__name__)
            return False
        task = asyncio.create_task(self._cancel(everything=wanted == "all"))
        self._work.add(task)
        task.add_done_callback(self._work.discard)
        return True

    async def _cancel(self, *, everything: bool) -> None:
        # A guest's call: whoever speaks here may do this, so nobody has to be recognised.
        context = ToolContext(self._store, None, self._state, origin="voice")
        try:
            result = await self._registry.call(CANCEL, {"all": True} if everything else {}, context)
            logger.info("Stop word for a timer: {}", result.outcome)
            if result.say:
                await self._timers.tell(result.say)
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
