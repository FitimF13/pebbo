"""Where a person is right now, from local signals only and without a history.

Three kinds of signals are combined:

- **Voice:** speaker identification recognised the person's own voice in one whole stretch
  of speech, judged on its own. This is the only signal that can make a person "near", and
  so the only one that lets Pebbo say something private out loud.
- **Phone app:** an authenticated request of the person's paired phone, from the home
  network ("home") or through a trusted relay ("remote").
- **Away switch:** the person said in the app that they are away. It is a setting, kept by
  ``pebbo.delivery.book``, and is passed in here.

Every other signal can only stop Pebbo from speaking. Speech stops it from its first moment
until it is known whose it was, and for the whole near window unless it surely was the
person's own: a guest, another person of the household, a voice too short or too uncertain
to tell, speech that was cut or dropped, and an identification that failed or never finished
all count the same. A later clean sentence of the person does not undo that, because the
other voice may still be in the room.

What a voice said belongs to the stored voice it matched, not to the person's number: an
earlier version gave the number of a removed person to the next one. So it carries the voice epoch
(see ``pebbo.store.Person``), and once that voice was deleted it makes nobody near or home. For
the near window it counts as another voice for everyone, also for whoever has the number now,
because whoever spoke may still be there. Only the time is kept for that, not whose voice it was.

Only the newest signal of each kind is kept, in memory. Nothing is written to the database
or the log, so there is no record of where someone was. After a restart everyone is
"unknown" until a new signal arrives.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Collection, Hashable
from dataclasses import dataclass
from typing import Literal

from loguru import logger

from pebbo.presence import away_after_seconds

# near: the person's voice was just recognised and nobody else was heard.
# home: at home, but not surely alone at a Pebbo. away: not at home. unknown: nothing recent,
# or signals that contradict each other.
Place = Literal["near", "home", "away", "unknown"]
# How a phone reached the core: on the home network, or through a trusted relay.
Reach = Literal["home", "remote"]
SignalSource = Literal["voice", "app_home", "app_remote", "away_switch"]

# How long a request of the phone app says where the phone is.
APP_SECONDS = 10 * 60.0
# A speaker identification that has not finished this long after the speech ended counts as
# an unclear voice.
IDENTIFY_SECONDS = 30.0
# Speech that has not ended after this long is no longer waited for, and counts as unclear.
SPEAKING_SECONDS = 120.0


def near_seconds() -> float:
    """How long a recognised voice counts as near, and another voice as still in the room."""
    try:
        minutes = float(os.environ.get("PEBBO_PRESENCE_NEAR_MINUTES", "10"))
    except ValueError:
        minutes = 10.0
    return max(1.0, minutes) * 60


@dataclass(frozen=True)
class Assessment:
    """Where a person is, and whether Pebbo may speak to them."""

    place: Place
    # The conversation in which the person's voice was recognised. Set only for "near".
    source: object | None = None
    # The person's voice is recent, but another or an unclear voice was heard as well.
    company: bool = False


@dataclass(frozen=True)
class Signal:
    """One signal about a person, for the person's own settings page."""

    source: SignalSource
    seconds_ago: float


@dataclass(frozen=True)
class _Matched:
    at: float
    # The voice epoch of the person at that time.
    epoch: int


@dataclass(frozen=True)
class _Confirmed:
    at: float
    source: object
    epoch: int


@dataclass
class _Speech:
    """A stretch of speech whose speaker is not known yet."""

    source: object
    started_at: float
    # When the speech ended. ``None`` while someone is still speaking.
    ended_at: float | None = None

    def expires_at(self) -> float:
        if self.ended_at is None:
            return self.started_at + SPEAKING_SECONDS
        return self.ended_at + IDENTIFY_SECONDS


class Whereabouts:
    """The newest presence signals of every person of one instance."""

    def __init__(
        self,
        now: Callable[[], float] = time.time,
        near_after: float | None = None,
        home_after: float | None = None,
    ) -> None:
        self._now = now
        self.near_after = near_after if near_after is not None else near_seconds()
        self.home_after = max(self.near_after, home_after if home_after is not None else away_after_seconds())
        self._lock = threading.Lock()
        self._open: dict[int, _Speech] = {}
        self._tickets = 0
        # When speech was last heard that was not surely one person's own.
        self._other_at: float | None = None
        # When a voice last matched a person at all, and when it last surely was theirs.
        self._matched: dict[int, _Matched] = {}
        self._confirmed: dict[int, _Confirmed] = {}
        # Speech up to this ticket says nothing about the person any more: they were removed
        # or their voice was reset while it was still being identified.
        self._void: dict[int, int] = {}
        # Person -> pairing -> when and how the phone last reached the core.
        self._app: dict[int, dict[Hashable, tuple[float, Reach]]] = {}
        # Told at once when someone begins to speak at any Pebbo.
        self._listeners: list[Callable[[], None]] = []

    # Voice ----------------------------------------------------------------

    def voice_started(self, source: object) -> int:
        """Someone began to speak in a conversation. From now on Pebbo says nothing private.

        Returns a ticket for :meth:`voice_ended` and then :meth:`voice_recognised` or
        :meth:`voice_unclear`.
        """
        with self._lock:
            self._tickets += 1
            ticket = self._tickets
            self._open[ticket] = _Speech(source, self._now())
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener()
            except Exception as error:
                logger.warning("A listener for speech failed: {}", type(error).__name__)
        return ticket

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Tell ``listener`` the moment someone begins to speak at any Pebbo.

        Whatever private is being said anywhere has to stop then. The listener must not
        block. Returns a function that ends the subscription.
        """
        with self._lock:
            self._listeners.append(listener)

        def unsubscribe() -> None:
            with self._lock:
                if listener in self._listeners:
                    self._listeners.remove(listener)

        return unsubscribe

    def voice_ended(self, ticket: int) -> None:
        """The speech ended. Who it was must be known within ``IDENTIFY_SECONDS``."""
        with self._lock:
            now = self._now()
            self._expire(now)
            speech = self._open.get(ticket)
            if speech is not None and speech.ended_at is None:
                speech.ended_at = now

    def voice_recognised(self, ticket: int, person_id: int, *, clean: bool = True, epoch: int = 0) -> None:
        """The stretch of speech matched a person.

        ``clean`` is false if it proves nothing about who else spoke: the audio was cut, or
        it holds more than this one stretch. ``epoch`` is the person's voice epoch when the
        speech was compared with their stored voice.
        """
        with self._lock:
            at = self._now()
            # An answer that comes too late counts as unclear, also if nobody asked meanwhile.
            self._expire(at)
            speech = self._open.pop(ticket, None)
            if speech is None:
                # Given up on, and counted as unclear, before the answer came.
                return
            if ticket <= self._void.get(person_id, 0):
                self._other(at)
                return
            # The person was heard when they spoke, not when the answer arrived.
            heard_at = at if speech.ended_at is None else min(at, speech.ended_at)
            before = self._matched.get(person_id)
            if before is not None and before.epoch != epoch:
                # The same number, but not the same voice.
                self._other(before.at)
                before = None
            if before is None or before.at <= heard_at:
                self._matched[person_id] = _Matched(heard_at, epoch)
            confirmed = self._confirmed.get(person_id)
            if not clean:
                self._other(at)
            elif confirmed is None or confirmed.epoch != epoch or confirmed.at <= heard_at:
                self._confirmed[person_id] = _Confirmed(heard_at, speech.source, epoch)

    def voice_unclear(self, ticket: int) -> None:
        """Nobody knows for sure whose speech it was.

        A guest, a voice too short or too uncertain to tell, speech that was dropped, or an
        identification that failed: someone else may be listening.
        """
        with self._lock:
            now = self._now()
            self._expire(now)
            if self._open.pop(ticket, None) is not None:
                self._other(now)

    def _other(self, at: float) -> None:
        self._other_at = at if self._other_at is None else max(at, self._other_at)

    def _expire(self, now: float) -> None:
        for ticket, speech in list(self._open.items()):
            if now >= speech.expires_at():
                del self._open[ticket]
                self._other(speech.expires_at())

    def _alone(self, person_id: int, now: float) -> bool:
        """Whether nothing but the person's own voice was heard lately, on any Pebbo."""
        if self._open:
            return False
        if self._other_at is not None and now - self._other_at <= self.near_after:
            return False
        return not any(
            other != person_id and now - matched.at <= self.near_after
            for other, matched in self._matched.items()
        )

    def _heard(self, person_id: int, epoch: int, now: float) -> float | None:
        """When the voice the person has now was last heard, unless that is long ago."""
        matched = self._matched.get(person_id)
        if matched is None or matched.epoch != epoch or now - matched.at > self.home_after:
            return None
        return matched.at

    # Phone app ------------------------------------------------------------

    def app_seen(self, person_id: int, pairing: Hashable, reach: Reach) -> None:
        """An authenticated request of the person's phone arrived. Only the newest one is kept.

        ``pairing`` names this pairing of the phone and no later one that gets its number.
        """
        with self._lock:
            self._app.setdefault(person_id, {})[pairing] = (self._now(), reach)

    def _reaches(self, person_id: int, phones: Collection[Hashable] | None, now: float) -> dict[Reach, float]:
        """The newest request per kind, from phones that are still paired."""
        newest: dict[Reach, float] = {}
        for pairing, (at, reach) in self._app.get(person_id, {}).items():
            if (phones is None or pairing in phones) and now - at <= APP_SECONDS:
                newest[reach] = max(at, newest.get(reach, at))
        return newest

    # Reading --------------------------------------------------------------

    def assess(
        self,
        person_id: int,
        *,
        voice: bool = True,
        epoch: int = 0,
        phones: Collection[Hashable] | None = None,
        away: bool = False,
        now: float | None = None,
    ) -> Assessment:
        """Where the person is.

        Args:
            person_id: Whose signals to read.
            voice: False if the person's voice must not be used, for example because they
                switched voice recognition off.
            epoch: The person's voice epoch right now. What an earlier voice of the same
                number said does not count for them.
            phones: The pairings of the person's phones that stand right now. Requests of
                any other pairing are ignored. ``None`` trusts every phone that was seen.
            away: Whether the person's away switch is on. It beats every other signal.
            now: The time to judge at.
        """
        now = self._now() if now is None else now
        if away:
            return Assessment("away")
        with self._lock:
            self._expire(now)
            reaches = self._reaches(person_id, phones, now)
            confirmed = self._confirmed.get(person_id) if voice else None
            fresh = (
                confirmed is not None and confirmed.epoch == epoch and now - confirmed.at <= self.near_after
            )
            heard = voice and self._heard(person_id, epoch, now) is not None
            if "remote" in reaches and (fresh or "home" in reaches):
                # The phone is away, yet something says home. Pebbo does not guess.
                return Assessment("unknown")
            if fresh and confirmed is not None:
                if self._alone(person_id, now):
                    return Assessment("near", confirmed.source)
                return Assessment("home", company=True)
            if heard or "home" in reaches:
                return Assessment("home")
            if "remote" in reaches:
                return Assessment("away")
            return Assessment("unknown")

    def signals(
        self,
        person_id: int,
        *,
        voice: bool = True,
        epoch: int = 0,
        phones: Collection[Hashable] | None = None,
        now: float | None = None,
    ) -> list[Signal]:
        """The recent signals about one person, newest first."""
        now = self._now() if now is None else now
        found: list[Signal] = []
        with self._lock:
            heard = self._heard(person_id, epoch, now) if voice else None
            if heard is not None:
                found.append(Signal("voice", max(0.0, now - heard)))
            for reach, at in self._reaches(person_id, phones, now).items():
                found.append(Signal("app_home" if reach == "home" else "app_remote", max(0.0, now - at)))
        return sorted(found, key=lambda signal: signal.seconds_ago)

    def forget_voice(self, person_id: int) -> None:
        """Drop what the voice said about a person, for example when their voice is reset.

        Speech that is still being identified can no longer count for them either.
        """
        with self._lock:
            matched = self._matched.pop(person_id, None)
            if matched is not None:
                # Whoever it was may still be in the room.
                self._other(matched.at)
            self._confirmed.pop(person_id, None)
            self._void[person_id] = self._tickets

    def forget_person(self, person_id: int) -> None:
        """Drop every signal about a person, for example when they are removed.

        A later person may get the same number and must not inherit anything.
        """
        self.forget_voice(person_id)
        with self._lock:
            self._app.pop(person_id, None)
