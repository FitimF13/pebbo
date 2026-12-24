"""Who has the floor: what the person began to say, and what Pebbo still owes them.

Pebbo answers before its tools have run (decision 100), so the person can speak again while an
action or its confirmation is still to come. Three parts of the pipeline have to agree on
what that means, and frames reach them at different moments. They share this object:

- The turn start strategy (``pebbo.voice.backchannel``) sees speech and transcripts first. It
  notes them here and says at once when the person cut Pebbo off.
- A tool that needs consent waits in :meth:`understood` right before its call is sent. Words
  that were begun but not understood yet may be "Stopp".
- The answer gate waits there before it speaks a confirmation, so that Pebbo does not talk over
  words it has not understood.

Nobody waits unless someone is speaking or a transcript is missing.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

# How long after the end of someone's speech its transcript may take. Noise never gets one.
TRANSCRIPT_SECONDS = 4.0
# How long Pebbo waits in all for someone who keeps speaking.
SPEECH_SECONDS = 10.0


class Floor:
    """What was begun to be said and is not understood yet, and whether Pebbo still owes something."""

    def __init__(self) -> None:
        # Whether Pebbo still thinks, acts or has something to say about the last turn.
        self.owes: Callable[[], bool] = lambda: False
        # Called when the person cut Pebbo off, with whether they want it to stop.
        self.on_cut: Callable[[bool], None] = lambda _stop: None
        self._speaking = False
        self._unread_since: float | None = None
        self._given_up = False
        self._changed = asyncio.Event()

    @property
    def open(self) -> bool:
        """Whether someone is speaking or has said something Pebbo has not understood yet."""
        return self._speaking or self._unread_since is not None

    @property
    def late(self) -> bool:
        """Whether Pebbo went on without the transcript of the last speech. If it still comes, it
        is about what was before, not an answer to what Pebbo said meanwhile."""
        return self._given_up

    def speech_started(self) -> None:
        self._speaking, self._given_up = True, False
        self._changed.set()

    def speech_stopped(self) -> None:
        if self._speaking:
            self._speaking, self._unread_since = False, time.monotonic()
            self._changed.set()

    def transcribed(self, *, last: bool) -> None:
        """A transcript was heard and sorted. ``last`` is false if more speech came after it."""
        self._given_up = False
        if last and not self._speaking:
            self._unread_since = None
        self._changed.set()

    def cut(self, *, stop: bool) -> None:
        """The person spoke again. ``stop`` if they want Pebbo to stop rather than something else."""
        self.on_cut(stop)

    async def understood(self) -> bool:
        """Wait until everything begun to be said is understood. False if that took too long.

        Returns at once when nobody is speaking and no transcript is missing.
        """
        started = time.monotonic()
        while self.open:
            until = started + SPEECH_SECONDS
            if not self._speaking and self._unread_since is not None:
                until = min(until, self._unread_since + TRANSCRIPT_SECONDS)
            left = until - time.monotonic()
            if left <= 0:
                if not self._speaking:
                    self._unread_since, self._given_up = None, True
                return False
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), left)
            except TimeoutError:
                continue
        return True
