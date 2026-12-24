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

Time comes from a clock that is handed in, so nothing here waits for real time to pass, except
:meth:`LocalTimers.watch`, which looks at the timers a few times a second while there are any.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from loguru import logger

from pebbo.delivery import Announcer, Said

# The shortest and the longest timer, in seconds.
MIN_SECONDS = 5
MAX_SECONDS = 2 * 60 * 60
# How many timers one PC app or body holds at once, counting those whose end is still to be said.
MAX_TIMERS = 3
# How long after its end a timer may still be said. Later it would only confuse.
SAY_WITHIN_SECONDS = 60.0
# How long Pebbo waits before it tries again to say an end of which not a word was heard.
RETRY_SECONDS = 5.0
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

_UNITS: dict[Language, tuple[tuple[str, str], ...]] = {
    "de": (("eine Stunde", "Stunden"), ("eine Minute", "Minuten"), ("eine Sekunde", "Sekunden")),
    "en": (("1 hour", "hours"), ("1 minute", "minutes"), ("1 second", "seconds")),
}
_AND: dict[Language, str] = {"de": "und", "en": "and"}
_ENDED: dict[Language, str] = {
    "de": "Der Timer über {length} ist abgelaufen.",
    "en": "The timer for {length} is done.",
}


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
    return _ENDED[chosen].format(length=spoken_length(seconds, chosen))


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


@dataclass(frozen=True)
class Rang:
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
    ) -> None:
        """
        Args:
            announce: Says something in the conversation these timers belong to, and in no
                other, and reports what became of it.
            language: The language that conversation is spoken in.
            now: The clock the timers go by, in seconds. It must never go back.
            hear_out: Waits, for a limited time, until whoever is speaking there is understood,
                so that Pebbo does not start to talk over them.
        """
        self.language: Language = language_of(language)
        self._announce = announce
        self._now = now
        self._hear_out = hear_out
        self._timers: list[Timer] = []
        self._closed = False
        self._round = asyncio.Lock()
        # The end that is on its way to the loudspeaker.
        self._saying: tuple[Timer, asyncio.Future[Said]] | None = None
        self._interval: float | None = None
        self._watch: asyncio.Task[None] | None = None

    # What the tools do ---------------------------------------------------------

    @property
    def closed(self) -> bool:
        """Whether the connection these timers belonged to is over."""
        return self._closed

    def start(self, seconds: int, *, replace: bool = False) -> tuple[Started, Timer | None]:
        """Start a timer of ``seconds``. Returns what happened and the timer it is about.

        A second timer of a length that already runs is not started: asking twice is one timer.
        With ``replace`` the person corrects themselves: the running timer of this length starts
        over, or else the one that was started last gives way to the new one.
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
            replaced = same or max(running, key=lambda timer: timer.started, default=None)
        if replaced is None and len(self._timers) >= MAX_TIMERS:
            return "full", None
        if replaced is not None:
            self._timers.remove(replaced)
        timer = Timer(seconds, now, now + seconds, now + seconds)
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
        self, seconds: int | None = None, *, everything: bool = False
    ) -> tuple[Cancelled, list[Timer]]:
        """Cancel the timer of this length, the only one there is, or all of them."""
        if self._closed:
            return "ended", []
        timers = self._by_end()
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

    async def run(self) -> list[Rang]:
        """Say the end of every timer that is over, one after the other.

        Returns what became of each end that was dealt with in this round.
        """
        rang: list[Rang] = []
        async with self._round:
            while (timer := self._next_over()) is not None:
                if self._now() - timer.due > SAY_WITHIN_SECONDS:
                    self._timers.remove(timer)
                    rang.append(Rang(timer.seconds, "expired"))
                    continue
                said = await self._say(timer)
                if timer in self._timers:
                    now = self._now()
                    if said == "withheld" and now - timer.due < SAY_WITHIN_SECONDS:
                        timer.try_at = now + RETRY_SECONDS
                    else:
                        self._timers.remove(timer)
                rang.append(Rang(timer.seconds, said))
        if rang:
            # Without lengths: they would say what someone at that Pebbo is doing.
            logger.info("Timers: {}", ", ".join(sorted({entry.said for entry in rang})))
        return rang

    def _next_over(self) -> Timer | None:
        if self._closed:
            return None
        now = self._now()
        over = [timer for timer in self._timers if timer.due <= now and timer.try_at <= now]
        return min(over, key=lambda timer: timer.due, default=None)

    def _may_say(self, timer: Timer) -> bool:
        """Asked right before the first word: is this still the timer, and is it not too late?"""
        return not self._closed and timer in self._timers and self._now() - timer.due <= SAY_WITHIN_SECONDS

    async def _say(self, timer: Timer) -> Said:
        if self._hear_out is not None:
            try:
                await self._hear_out()
            except Exception as error:
                logger.warning("Could not wait for whoever is speaking: {}", type(error).__name__)
        if not self._may_say(timer):
            return "withheld"

        def allowed() -> bool:
            return self._may_say(timer)

        text = ended_text(timer.seconds, self.language)
        saying: asyncio.Future[Said] = asyncio.ensure_future(self._announce(text, allowed))
        self._saying = (timer, saying)
        try:
            await asyncio.wait({saying}, timeout=ANNOUNCE_SECONDS)
            if not saying.done() or saying.cancelled():
                return "lost"
            failure = saying.exception()
            if failure is not None:
                # Only its type: the message of a speech error may repeat what was to be said.
                logger.warning("The end of a timer could not be said: {}", type(failure).__name__)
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
        if self._saying is not None and self._saying[0] not in self._timers:
            self._saying[1].cancel()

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
