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

Speech that never got a transcript may have been "Stopp". That holds for everyone who asks about
it, also for whoever asks after somebody else has given up waiting. So the floor counts such speech
(``lost``), and who started something compares the count with the one from when it began.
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
        # Called when the person cut Pebbo off, with whether they want it to stop, and with their
        # words if these begin or continue a turn.
        self.on_cut: Callable[[bool, str], None] = lambda _stop, _text: None
        # How often speech was never understood. Only grows.
        self.lost = 0
        # How many transcripts were heard and sorted. Only grows.
        self.transcripts = 0
        # What ``lost`` was once the newest transcript was sorted. Speech that was lost before
        # those words is counted by then, so whatever is lost after that came after them.
        self.lost_by_then = 0
        # Whether a word right before the newest turn was dropped that may have belonged to it.
        self.word_missing = False
        self._speaking = False
        # How many pieces of speech have ended without a transcript so far, and when the last did.
        self._unread = 0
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
            self._unread += 1
            self._changed.set()

    def transcribed(self, *, last: bool) -> None:
        """A transcript was heard and sorted. ``last`` is false if more speech came after it.

        Speech is transcribed piece by piece and in order. Once the last piece has its transcript,
        an earlier one without any never gets it.
        """
        self._given_up = False
        self.transcripts += 1
        self._unread = max(0, self._unread - 1)
        if last and not self._speaking:
            self.lost += int(self._unread > 0)
            self._unread, self._unread_since = 0, None
        elif not last and not self._speaking and self._unread == 0:
            # Nobody counted the piece that is still to come, because someone had given up on it.
            self._unread, self._unread_since = 1, time.monotonic()
        self.lost_by_then = self.lost
        self._changed.set()

    @property
    def being_sorted(self) -> int:
        """The number of the transcript that is being sorted. The floor counts it only after that."""
        return self.transcripts + 1

    async def nothing_after(self, transcript: int) -> bool:
        """Wait for words that were begun. Whether nothing was said after ``transcript``, which must
        have been sorted by now, or may have been: speech that was never understood counts, but only
        if it was lost after that transcript."""
        return await self.understood(self.lost_by_then) and self.transcripts == transcript

    def _give_up(self) -> None:
        """No transcript came. Whoever else waits for it has to know as well."""
        self.lost += 1
        self._unread, self._unread_since, self._given_up = 0, None, True
        self._changed.set()

    def cut(self, *, stop: bool, text: str = "") -> None:
        """The person spoke again. ``stop`` if they want Pebbo to stop rather than something else.
        ``text`` is what they said, unless it is dropped. Without either, nobody knows what they said."""
        self.on_cut(stop, text)

    async def understood(self, since: int | None = None) -> bool:
        """Wait until everything begun to be said is understood. False if that took too long.

        ``since`` is what ``lost`` was when the caller's turn began, by default now. If any speech
        was lost after that, the answer is False, whoever gave up on it and whatever came later.
        Returns at once when nobody is speaking and no transcript is missing.
        """
        since = self.lost if since is None else since
        started = time.monotonic()
        while self.lost == since:
            if not self.open:
                return True
            until = started + SPEECH_SECONDS
            if not self._speaking and self._unread_since is not None:
                until = min(until, self._unread_since + TRANSCRIPT_SECONDS)
            left = until - time.monotonic()
            if left <= 0:
                if not self._speaking:
                    self._give_up()
                return False
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), left)
            except TimeoutError:
                continue
        return False
