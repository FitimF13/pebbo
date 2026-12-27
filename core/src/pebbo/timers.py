"""Short timers of one connected PC app or body (decision 146).

A timer is no reminder. It belongs to nobody, holds no text and is never stored: it lives in
the memory of the core, in the conversation of the PC app or body at which someone asked for
it, and ends with that connection. Anyone who speaks there may start, ask about and cancel it,
also a guest. Nobody reaches it from anywhere else.

When a timer is over, :meth:`LocalTimers.run` says one fixed sentence through the announcer of
that conversation and of no other (``pebbo.voice.announce``), which reports what became of it:

- played: that was it.
- lost: it began, or may have begun, and was cut off. It is not said a second time.
- withheld: not a word was heard. It is tried again a few seconds later, for one minute after
  the timer ended. After that the timer is dropped without a sound.

"Stopp den Timer" is a stop word and a request at once. :func:`stop_asked` knows the few whole
sentences that mean a timer, and ``pebbo.voice.timer_stop`` acts on them after the stop, for the
timers that ran when it was said.

Time comes from a clock that is handed in, so nothing here waits for real time to pass, except
:meth:`LocalTimers.watch`, which looks at the timers a few times a second while there are any,
and the short pause between two tries of :meth:`LocalTimers.tell`.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from loguru import logger

from pebbo.delivery import Announcer, Said
from pebbo.languages import Phrase, within

# The shortest and the longest timer, in seconds.
MIN_SECONDS = 5
MAX_SECONDS = 2 * 60 * 60
# How many timers one PC app or body holds at once, counting those whose end is still to be said.
MAX_TIMERS = 3
# How long after its end a timer may still be said. Later it would only confuse.
SAY_WITHIN_SECONDS = 60.0
# How long Pebbo waits before it tries again to say an end of which not a word was heard.
RETRY_SECONDS = 5.0
# How often Pebbo tries to say a sentence about the timers of which not a word was heard, and how
# long it waits in between. The stop that asked for it is still on its way through the
# conversation at first, and takes with it whatever was not played yet.
TELL_TRIES = 6
TELL_RETRY_SECONDS = 0.3
# An announcement that has not reported back after this long counts as lost and is stopped.
ANNOUNCE_SECONDS = 60.0
# How long Pebbo gives an announcement to stop once it was told to.
_STOP_SECONDS = 1.0
# From this much remaining time on, Pebbo says whole minutes.
_WHOLE_MINUTES_FROM_SECONDS = 10 * 60

Language = Literal["de", "en"]
# started: a new timer runs. changed: it replaced another one. known: one of this length already
# runs. too short, too long: outside the limits. full: no room for another one. ended: the
# connection is over.
Started = Literal["started", "changed", "known", "too short", "too long", "full", "ended"]
# cancelled: the timers that were cancelled are returned. none: there is no timer. missing: none
# of this length. which: several run and none was named, they are returned. ended: as above.
Cancelled = Literal["cancelled", "none", "missing", "which", "ended"]
# What became of the end of a timer: as the announcer reports it, or expired when the time to
# say it had passed before Pebbo got to it.
Fate = Literal["played", "withheld", "lost", "expired"]
# Which timers a spoken stop asks to cancel: the one that runs, or all of them.
StopWish = Literal["one", "all"]

# The only sentences in which a stop word means a timer, without the words that are only polite.
# Each is a whole request with nothing else in it. Anything longer, shorter or different stays what
# it was: a stop word that ends the conversation (decisions 39 and 146).
_STOP_ONE = frozenset(
    {
        ("stopp", "den", "timer"),
        ("stop", "den", "timer"),
        ("stopp", "timer"),
        ("stop", "timer"),
        ("timer", "stopp"),
        ("timer", "stop"),
        ("stop", "the", "timer"),
    }
)
_STOP_ALL = frozenset(
    {
        ("stopp", "alle", "timer"),
        ("stop", "alle", "timer"),
        ("alle", "timer", "stopp"),
        ("alle", "timer", "stop"),
        ("stop", "all", "timers"),
        ("stop", "all", "the", "timers"),
    }
)
_POLITE = frozenset({"bitte", "please"})
_WORD = re.compile(r"[^\W_]+")


def stop_asked(text: str) -> StopWish | None:
    """Whether a transcript is a whole, explicit request to stop the timer, or all timers.

    "Stopp den Timer" and "Stop the timer" are, with or without "bitte" or "please". A sentence
    that only holds these words is not, and neither is one that names a length, a place or
    anything else to stop.
    """
    said = tuple(word for word in _WORD.findall(text.lower()) if word not in _POLITE)
    if said in _STOP_ONE:
        return "one"
    return "all" if said in _STOP_ALL else None


_UNITS: dict[Language, tuple[tuple[str, str], ...]] = {
    "de": (("eine Stunde", "Stunden"), ("eine Minute", "Minuten"), ("eine Sekunde", "Sekunden")),
    "en": (("1 hour", "hours"), ("1 minute", "minutes"), ("1 second", "seconds")),
}
_AND: dict[Language, str] = {"de": "und", "en": "and"}
_ENDED = Phrase("Der Timer über {length} ist abgelaufen.", "The timer for {length} is done.")


def language_of(code: str) -> Language:
    """The language timers are spoken in for a speech language of the core. German unless English."""
    return "en" if code.strip().lower().startswith("en") else "de"


def listed(parts: list[str], language: str) -> str:
    """Parts as one list, for example "5 Minuten, 10 Minuten und 15 Minuten"."""
    if len(parts) < 2:
        return "".join(parts)
    return f"{', '.join(parts[:-1])} {_AND[language_of(language)]} {parts[-1]}"


def spoken_length(seconds: int, language: str) -> str:
    """A length as it is spoken, for example "eine Minute und 30 Sekunden" or "2 hours"."""
    chosen = language_of(language)
    amounts = (seconds // 3600, seconds % 3600 // 60, seconds % 60)
    parts = [
        one if amount == 1 else f"{amount} {many}"
        for amount, (one, many) in zip(amounts, _UNITS[chosen], strict=True)
        if amount
    ]
    return listed(parts, chosen) if parts else f"0 {_UNITS[chosen][2][1]}"


def spoken_rest(left: float, language: str) -> str:
    """How long a timer still runs, rounded up so that Pebbo never says less than is left."""
    seconds = max(1, math.ceil(left))
    if seconds >= _WHOLE_MINUTES_FROM_SECONDS:
        seconds = math.ceil(seconds / 60) * 60
    return spoken_length(seconds, language)


def ended_text(seconds: int, language: str) -> str:
    """The one sentence Pebbo says when a timer is over. It names its length and nothing else."""
    chosen = language_of(language)
    return within(_ENDED.fill(length=spoken_length(seconds, chosen)), chosen)


@dataclass(eq=False)
class Timer:
    """One running timer. Two timers are never the same one, whatever their length."""

    # Its length, which is also what people call it by.
    seconds: int
    # When it was started and when it is over, on the clock of its timers.
    started: float
    due: float
    # Not before this moment Pebbo tries to say its end.
    try_at: float
    # Its place among the timers of its Pebbo, counted from one as they were started. A later
    # one has a higher number.
    number: int = 0


@dataclass(frozen=True)
class Ended:
    """What became of the end of a timer in one round, for callers and tests."""

    seconds: int
    said: Fate


class LocalTimers:
    """The timers of one connected PC app or body, in memory only."""

    def __init__(
        self,
        announce: Announcer,
        *,
        language: str = "de",
        now: Callable[[], float] = time.monotonic,
        hear_out: Callable[[], Awaitable[object]] | None = None,
        stopping: Callable[[], bool] = lambda: False,
    ) -> None:
        """
        Args:
            announce: Says something in the conversation these timers belong to, and in no
                other, and reports what became of it.
            language: The language that conversation is spoken in.
            now: The clock the timers go by, in seconds. It must never go back.
            hear_out: Waits, for a limited time, until whoever is speaking there is understood,
                so that Pebbo does not start to talk over them.
            stopping: Whether Pebbo ends. Then no end of a timer is said any more.
        """
        self.language: Language = language_of(language)
        self._announce = announce
        self._now = now
        self._hear_out = hear_out
        self._stopping = stopping
        # In the order they were started.
        self._timers: list[Timer] = []
        self._started = 0
        self._closed = False
        # The lengths Pebbo named when it last asked which timer to cancel, in that order.
        self.asked_about: list[int] = []
        # The lengths that ran when the sentence came that is carried out now. The model may call once for
        # each timer, and "the second" stays the same one after the first is gone.
        self.at_sentence: tuple[object, list[int]] = (None, [])
        self._round = asyncio.Lock()
        # What is on its way to the loudspeaker: the end of a timer, or a sentence about them all.
        self._saying: tuple[Timer | None, asyncio.Future[Said]] | None = None
        self._interval: float | None = None
        self._watch: asyncio.Task[None] | None = None

    # What the tools do ---------------------------------------------------------

    @property
    def closed(self) -> bool:
        """Whether the connection these timers belonged to is over."""
        return self._closed

    @property
    def running(self) -> bool:
        """Whether there is a timer here, also one whose end is still to be said."""
        return bool(self._timers) and not self._closed

    @property
    def newest(self) -> int:
        """The number of the timer that was started last here. See :meth:`cancel`."""
        return self._started

    def left(self, timer: Timer) -> float:
        """How long a timer still runs, in seconds. Nothing once it is over."""
        return max(0.0, timer.due - self._now())

    def start(self, seconds: int, *, replace: bool = False) -> tuple[Started, Timer | None]:
        """Start a timer of ``seconds``. Returns what happened and the timer it is about.

        A second timer of a length that already runs is not started: asking twice is one timer.
        With ``replace`` the person corrects themselves: the running timer of this length starts
        over, or else the one that was started last gives way to the new one. A timer of this
        length that is over makes room for the new one, and its end is not said any more: there
        is one timer per length, and that sentence would now sound like the new one's.
        """
        if self._closed:
            return "ended", None
        if seconds < MIN_SECONDS:
            return "too short", None
        if seconds > MAX_SECONDS:
            return "too long", None
        now = self._now()
        running = [timer for timer in self._timers if timer.due > now]
        same = next((timer for timer in running if timer.seconds == seconds), None)
        if same is not None and not replace:
            return "known", same
        replaced = None
        if replace:
            # The last in the list, not the latest by the clock: two calls of one sentence can
            # fall into the same tick of it.
            replaced = same or (running[-1] if running else None)
        over = [timer for timer in self._timers if timer.seconds == seconds and timer.due <= now]
        if replaced is None and len(self._timers) - len(over) >= MAX_TIMERS:
            return "full", None
        for gone in (*over, replaced):
            if gone is not None:
                self._timers.remove(gone)
        self._stop_saying_what_is_gone()
        self._started += 1
        timer = Timer(seconds, now, now + seconds, now + seconds, self._started)
        self._timers.append(timer)
        self._keep_watch()
        return ("changed" if replaced is not None else "started"), timer

    def status(self) -> list[tuple[int, float]]:
        """Every timer as its length and how long it still runs, the next one to end first.

        One with nothing left is over, and its end is still to be said.
        """
        now = self._now()
        return [(timer.seconds, max(0.0, timer.due - now)) for timer in self._by_end()]

    def cancel(
        self, seconds: int | None = None, *, everything: bool = False, until: int | None = None
    ) -> tuple[Cancelled, list[Timer]]:
        """Cancel the timer of this length, the only one there is, or all of them.

        With ``until`` only timers up to that number count (:attr:`newest` at the moment someone
        asked). A timer that was started after that is neither cancelled nor counted.
        """
        if self._closed:
            return "ended", []
        timers = [timer for timer in self._by_end() if until is None or timer.number <= until]
        if not timers:
            return "none", []
        if everything:
            gone = timers
        elif seconds is not None:
            gone = [timer for timer in timers if timer.seconds == seconds]
            if not gone:
                return "missing", []
        elif len(timers) == 1:
            gone = timers
        else:
            return "which", timers
        for timer in gone:
            self._timers.remove(timer)
        self._stop_saying_what_is_gone()
        return "cancelled", gone

    def _by_end(self) -> list[Timer]:
        return sorted(self._timers, key=lambda timer: timer.due)

    # Saying the end ------------------------------------------------------------

    async def run(self) -> list[Ended]:
        """Say the end of every timer that is over, one after the other.

        Returns what became of each end that was dealt with in this round.
        """
        ended: list[Ended] = []
        async with self._round:
            while (timer := self._next_over()) is not None:
                if self._now() - timer.due > SAY_WITHIN_SECONDS:
                    self._timers.remove(timer)
                    ended.append(Ended(timer.seconds, "expired"))
                    continue
                said = await self._say(timer)
                if timer in self._timers:
                    now = self._now()
                    if said == "withheld" and now - timer.due < SAY_WITHIN_SECONDS:
                        timer.try_at = now + RETRY_SECONDS
                    else:
                        self._timers.remove(timer)
                ended.append(Ended(timer.seconds, said))
        if ended:
            # Without lengths: they would say what someone at that Pebbo is doing.
            logger.info("Timers: {}", ", ".join(sorted({entry.said for entry in ended})))
        return ended

    def _next_over(self) -> Timer | None:
        if self._closed or self._stopping():
            return None
        now = self._now()
        over = [timer for timer in self._timers if timer.due <= now and timer.try_at <= now]
        return min(over, key=lambda timer: timer.due, default=None)

    def _may_say(self, timer: Timer) -> bool:
        """Asked right before the first word: is this still the timer, and is it not too late?"""
        gone = self._closed or self._stopping() or timer not in self._timers
        return not gone and self._now() - timer.due <= SAY_WITHIN_SECONDS

    async def _say(self, timer: Timer) -> Said:
        return await self._speak(
            ended_text(timer.seconds, self.language), lambda: self._may_say(timer), timer
        )

    async def tell(self, text: str) -> Said:
        """Say one sentence about the timers here, after whoever is speaking and after an end that
        is being said.

        It is heard once at most: only while not a word of it was heard it is tried again, a few
        times and for a moment. Nothing is said once the connection is over.
        """
        async with self._round:
            for last in [False] * (TELL_TRIES - 1) + [True]:
                said = await self._speak(text, lambda: not self._closed, None)
                if said != "withheld" or last or self._closed:
                    break
                await asyncio.sleep(TELL_RETRY_SECONDS)
            return said

    async def _speak(self, text: str, may: Callable[[], bool], timer: Timer | None) -> Said:
        """Hand ``text`` to the conversation. ``may`` is asked again right before the first word."""
        if self._hear_out is not None and may():
            try:
                await self._hear_out()
            except Exception as error:
                logger.warning("Could not wait for whoever is speaking: {}", type(error).__name__)
        if not may():
            return "withheld"
        saying: asyncio.Future[Said] = asyncio.ensure_future(self._announce(text, may))
        self._saying = (timer, saying)
        try:
            await asyncio.wait({saying}, timeout=ANNOUNCE_SECONDS)
            if not saying.done() or saying.cancelled():
                return "lost"
            failure = saying.exception()
            if failure is not None:
                # Only its type: the message of a speech error may repeat what was to be said.
                logger.warning("A sentence about a timer could not be said: {}", type(failure).__name__)
                return "lost"
            said = saying.result()
            return said if said in ("played", "withheld", "lost") else "lost"
        finally:
            self._saying = None
            if not saying.done():
                # Nobody waits any more, so nothing may be heard after this. The conversation cuts
                # the audio when it is told, which takes it a moment.
                saying.cancel()
                await asyncio.wait({saying}, timeout=_STOP_SECONDS)

    def _stop_saying_what_is_gone(self) -> None:
        if self._saying is None:
            return
        timer, saying = self._saying
        # The end of a timer goes with its timer. Anything else is said as long as the connection is.
        gone = self._closed if timer is None else timer not in self._timers
        if gone:
            saying.cancel()

    # Keeping watch --------------------------------------------------------------

    def watch(self, interval: float = 0.25) -> None:
        """From now on say the ends without being asked, looking every ``interval`` seconds.

        Nothing runs while there is no timer.
        """
        self._interval = interval
        self._keep_watch()

    @property
    def watching(self) -> bool:
        return self._watch is not None and not self._watch.done()

    def _keep_watch(self) -> None:
        if self._interval is None or self._closed or not self._timers or self.watching:
            return
        self._watch = asyncio.create_task(self._look(self._interval))

    async def _look(self, interval: float) -> None:
        while self._timers and not self._closed:
            await asyncio.sleep(interval)
            try:
                await self.run()
            except Exception as error:
                logger.warning("Timers could not be looked at: {}", type(error).__name__)

    async def close(self) -> None:
        """The connection is over. Its timers are gone, and nothing of them is said any more."""
        self._closed = True
        self._timers.clear()
        self._stop_saying_what_is_gone()
        watch, self._watch = self._watch, None
        if watch is not None and not watch.done():
            watch.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watch
