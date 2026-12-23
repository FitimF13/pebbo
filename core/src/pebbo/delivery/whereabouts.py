"""Where a person is right now, from local signals only and without a history.

Three kinds of signals are combined:

- **Voice:** speaker identification recognised the person's own voice in audio that holds
  nothing from an earlier turn. This is the only signal that can make a person "near", and so
  the only one that lets Pebbo say something private out loud.
- **Phone app:** an authenticated request of the person's paired phone, from the home
  network ("home") or through a trusted relay ("remote").
- **Away switch:** the person said in the app that they are away. It is a setting, kept by
  ``pebbo.delivery.book``, and is passed in here.

Every other signal can only stop Pebbo from speaking: a voice Pebbo could not attribute, a
guest, another household member, a phone seen away from home or the away switch.

Only the newest signal of each kind is kept, in memory. Nothing is written to the database
or the log, so there is no record of where someone was. After a restart everyone is
"unknown" until a new signal arrives.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Literal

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
# A speaker identification that has not finished after this long counts as an unclear voice.
IDENTIFY_SECONDS = 30.0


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
class _Confirmed:
    ticket: int
    at: float
    source: object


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
        # Stretches of speech whose speaker is not known yet: ticket -> when it was heard.
        self._open: dict[int, float] = {}
        self._tickets = 0
        # The newest stretch of speech that nobody could be told from.
        self._unclear = 0
        self._guest_at: float | None = None
        # When a voice last matched a person at all, and when it last surely was theirs.
        self._matched: dict[int, float] = {}
        self._confirmed: dict[int, _Confirmed] = {}
        self._sources: dict[int, object] = {}
        # Person -> phone -> when and how the phone last reached the core.
        self._app: dict[int, dict[int, tuple[float, Reach]]] = {}

    # Voice ----------------------------------------------------------------

    def voice_started(self, source: object) -> int:
        """Someone spoke in a conversation. Until it is known who, Pebbo says nothing private.

        Returns a ticket for :meth:`voice_recognised`, :meth:`voice_guest` or
        :meth:`voice_unclear`.
        """
        with self._lock:
            self._tickets += 1
            self._open[self._tickets] = self._now()
            self._sources[self._tickets] = source
            return self._tickets

    def voice_recognised(self, ticket: int, person_id: int, *, fresh: bool = True) -> None:
        """The speech matched a person. ``fresh`` is false if it may hold an earlier turn."""
        with self._lock:
            at, source = self._close(ticket)
            self._matched[person_id] = max(at, self._matched.get(person_id, at))
            if not fresh:
                # Someone else's words may be in it, so it proves nothing about being alone.
                self._unclear = max(self._unclear, ticket)
                return
            known = self._confirmed.get(person_id)
            if known is None or known.ticket < ticket:
                self._confirmed[person_id] = _Confirmed(ticket, at, source)

    def voice_guest(self, ticket: int) -> None:
        """The speech was long enough to tell and matched nobody: a guest, or too uncertain."""
        with self._lock:
            at, _ = self._close(ticket)
            self._guest_at = at if self._guest_at is None else max(at, self._guest_at)

    def voice_unclear(self, ticket: int) -> None:
        """The speech was too short to tell who spoke, or the identification failed."""
        with self._lock:
            self._close(ticket)
            self._unclear = max(self._unclear, ticket)

    def _close(self, ticket: int) -> tuple[float, object | None]:
        return self._open.pop(ticket, self._now()), self._sources.pop(ticket, None)

    def _expire(self, now: float) -> None:
        for ticket in [t for t, at in self._open.items() if now - at > IDENTIFY_SECONDS]:
            del self._open[ticket]
            self._sources.pop(ticket, None)
            self._unclear = max(self._unclear, ticket)

    def _alone(self, person_id: int, confirmed: _Confirmed, now: float) -> bool:
        """Whether nothing but the person's own voice was heard lately, on any Pebbo."""
        if self._open or self._unclear > confirmed.ticket:
            return False
        if self._guest_at is not None and now - self._guest_at <= self.near_after:
            return False
        return not any(
            other != person_id and now - at <= self.near_after for other, at in self._matched.items()
        )

    def answered(self, person_id: int, source: object, after: float, until: float) -> bool:
        """Whether the person's own voice was recognised in this conversation in ``(after, until]``."""
        with self._lock:
            confirmed = self._confirmed.get(person_id)
        return confirmed is not None and confirmed.source is source and after < confirmed.at <= until

    # Phone app ------------------------------------------------------------

    def app_seen(self, person_id: int, phone_id: int, reach: Reach) -> None:
        """An authenticated request of the person's phone arrived. Only the newest one is kept."""
        with self._lock:
            self._app.setdefault(person_id, {})[phone_id] = (self._now(), reach)

    def _reaches(self, person_id: int, phones: Collection[int] | None, now: float) -> dict[Reach, float]:
        """The newest request per kind, from phones that are still paired."""
        newest: dict[Reach, float] = {}
        for phone_id, (at, reach) in self._app.get(person_id, {}).items():
            if (phones is None or phone_id in phones) and now - at <= APP_SECONDS:
                newest[reach] = max(at, newest.get(reach, at))
        return newest

    # Reading --------------------------------------------------------------

    def assess(
        self,
        person_id: int,
        *,
        voice: bool = True,
        phones: Collection[int] | None = None,
        away: bool = False,
        now: float | None = None,
    ) -> Assessment:
        """Where the person is.

        Args:
            person_id: Whose signals to read.
            voice: False if the person's voice must not be used, for example because they
                switched voice recognition off.
            phones: The phones that are paired with the person right now. Requests of any
                other phone are ignored. ``None`` trusts every phone that was seen.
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
            fresh = confirmed is not None and now - confirmed.at <= self.near_after
            heard = voice and person_id in self._matched and now - self._matched[person_id] <= self.home_after
            if "remote" in reaches and (fresh or "home" in reaches):
                # The phone is away, yet something says home. Pebbo does not guess.
                return Assessment("unknown")
            if fresh and confirmed is not None:
                if self._alone(person_id, confirmed, now):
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
        phones: Collection[int] | None = None,
        now: float | None = None,
    ) -> list[Signal]:
        """The recent signals about one person, newest first."""
        now = self._now() if now is None else now
        found: list[Signal] = []
        with self._lock:
            heard = self._matched.get(person_id) if voice else None
            if heard is not None and now - heard <= self.home_after:
                found.append(Signal("voice", max(0.0, now - heard)))
            for reach, at in self._reaches(person_id, phones, now).items():
                found.append(Signal("app_home" if reach == "home" else "app_remote", max(0.0, now - at)))
        return sorted(found, key=lambda signal: signal.seconds_ago)

    def forget_person(self, person_id: int) -> None:
        """Drop every signal about a person, for example when they are removed."""
        with self._lock:
            self._matched.pop(person_id, None)
            self._confirmed.pop(person_id, None)
            self._app.pop(person_id, None)
