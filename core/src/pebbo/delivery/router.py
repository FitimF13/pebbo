"""Decide for every due reminder whether Pebbo says it or hands it to the person's phone.

A private reminder is said out loud only when all of this holds at that moment:

- the person allows spoken reminders and has not switched to "away",
- it is not the person's quiet time, or the reminder is urgent,
- the person's own voice was just recognised and no other or unclear voice was heard on any
  Pebbo (``pebbo.delivery.whereabouts``),
- the conversation in which the voice was recognised is still connected. Pebbo speaks only
  there, not on its other bodies.

In every other case the reminder goes to the person's phone outbox at once. A reminder that
was said and not answered follows after the person's escalation time. Until someone
acknowledges it, a reminder that was never said is said once, the first time the rules
above allow it, so a person without a phone still hears it.

Each step is written to the database before it happens. After a restart nothing is said a
second time, and whatever was not finished continues from where it was.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from loguru import logger

from pebbo.delivery.book import DeliveryBook, DeliverySettings, OpenDelivery
from pebbo.delivery.whereabouts import Assessment
from pebbo.reminders import reminder_text
from pebbo.store import Reminder, Store

Speaker = Callable[[str], Awaitable[None]]
# Why a reminder was not said out loud. Kept in memory only, never stored or logged.
Reason = Literal[
    "speech_off",
    "away",
    "quiet_hours",
    "not_near",
    "others_present",
    "unknown",
    "no_body",
    "speech_failed",
    "unacknowledged",
]
StepKind = Literal["spoken", "queued", "acknowledged"]
# Pebbo speaks about this many characters per second. An answer counts as an acknowledgement
# only if it starts after the reminder was most likely said in full.
_CHARACTERS_PER_SECOND = 12.0


@dataclass(frozen=True)
class Step:
    """One thing the router did, for callers and tests."""

    kind: StepKind
    reminder_id: int
    person_id: int
    reason: Reason | None = None


@dataclass(frozen=True)
class OutboxEvent:
    """A reminder entered or left a person's phone outbox.

    This is all a push sender learns: it carries no text. The phone reads the text itself
    with its own token.
    """

    kind: Literal["queued", "closed"]
    reminder_id: int
    person_id: int
    urgent: bool


OutboxListener = Callable[[OutboxEvent], None]
Assess = Callable[[int, float], Assessment]


class DeliveryRouter:
    """Carries every due reminder to its person, by voice or through the phone outbox."""

    def __init__(
        self,
        store: Store,
        book: DeliveryBook,
        assess: Assess,
        answered: Callable[[int, object, float, float], bool],
        now: Callable[[], float],
    ) -> None:
        self._store = store
        self._book = book
        self._assess = assess
        self._answered = answered
        self._now = now
        # The connected conversations, by the source their voices are reported with.
        self._speakers: dict[object, Speaker] = {}
        # Where each reminder was said, to hear the answer there. Lost on a restart, after
        # which only the phone can acknowledge.
        self._spoken_in: dict[int, tuple[object, float]] = {}
        self._listeners: list[OutboxListener] = []
        self._running = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None

    # Conversations --------------------------------------------------------

    def connect(self, speaker: Speaker, source: object | None) -> None:
        """A PC app or body connected. Without a source Pebbo never says anything private there."""
        if source is not None:
            self._speakers[source] = speaker

    def disconnect(self, speaker: Speaker) -> None:
        for source in [source for source, known in self._speakers.items() if known is speaker]:
            del self._speakers[source]

    # Outbox listeners -----------------------------------------------------

    def subscribe(self, listener: OutboxListener) -> None:
        """Tell a push sender when a reminder enters or leaves an outbox."""
        self._listeners.append(listener)

    def closed(self, deliveries: list[OpenDelivery]) -> None:
        """Deliveries were acknowledged, for example by a phone."""
        for delivery in deliveries:
            self._spoken_in.pop(delivery.reminder_id, None)
            if delivery.queued_at is not None:
                self._emit(OutboxEvent("closed", delivery.reminder_id, delivery.person_id, delivery.urgent))

    def _emit(self, event: OutboxEvent) -> None:
        for listener in list(self._listeners):
            try:
                listener(event)
            except Exception as error:
                # A failing push sender never keeps a reminder from its outbox.
                logger.warning("An outbox listener failed: {}", type(error).__name__)

    # Routing --------------------------------------------------------------

    def verdict(
        self, delivery: OpenDelivery, settings: DeliverySettings, now: float
    ) -> tuple[object | None, Reason | None]:
        """The conversation to say a reminder in, or why it must not be said."""
        if not settings.speak:
            return None, "speech_off"
        if settings.away_at(now):
            return None, "away"
        if settings.quiet_at(now) and not delivery.urgent:
            return None, "quiet_hours"
        assessment = self._assess(delivery.person_id, now)
        if assessment.place == "away":
            return None, "away"
        if assessment.place == "unknown":
            return None, "unknown"
        if assessment.place != "near" or assessment.source is None:
            return None, "others_present" if assessment.company else "not_near"
        if assessment.source not in self._speakers:
            return None, "no_body"
        return assessment.source, None

    async def run(self, now: float | None = None) -> list[Step]:
        """Take the reminders that became due and move every open delivery one step on."""
        async with self._running:
            now = self._now() if now is None else now
            self._book.take_due(now)
            steps: list[Step] = []
            for delivery in self._book.open():
                steps += await self._advance(delivery, now)
            return steps

    async def _advance(self, delivery: OpenDelivery, now: float) -> list[Step]:
        settings = self._book.settings(delivery.person_id)
        wait = settings.escalate_after(delivery.urgent)
        if delivery.spoken_at is None:
            source, reason = self.verdict(delivery, settings, now)
            if source is not None:
                return await self._speak(delivery, source, now)
            if delivery.queued_at is None and reason is not None:
                return self._queue(delivery, now, reason)
            return []
        if self._heard_answer(delivery, wait):
            if self._book.acknowledge(delivery.reminder_id):
                self.closed([delivery])
                logger.info("Reminder {} was answered", delivery.reminder_id)
                return [Step("acknowledged", delivery.reminder_id, delivery.person_id)]
            return []
        if delivery.queued_at is None and now - delivery.spoken_at >= wait:
            return self._queue(delivery, now, "unacknowledged")
        return []

    async def _speak(self, delivery: OpenDelivery, source: object, now: float) -> list[Step]:
        speak = self._speakers.get(source)
        # Written first: a crash from here on leaves the reminder for the phone, never for a second say.
        if speak is None or not self._book.mark_spoken(delivery.reminder_id, now):
            return []
        text = reminder_text(_as_reminder(delivery), self._store.person(delivery.person_id), now)
        try:
            await speak(text)
        except Exception as error:
            logger.warning("Reminder {} could not be said: {}", delivery.reminder_id, type(error).__name__)
            return self._queue(delivery, now, "speech_failed")
        self._spoken_in[delivery.reminder_id] = (source, now + len(text) / _CHARACTERS_PER_SECOND)
        logger.info("Reminder {} was said", delivery.reminder_id)
        return [Step("spoken", delivery.reminder_id, delivery.person_id)]

    def _queue(self, delivery: OpenDelivery, now: float, reason: Reason) -> list[Step]:
        escalated = reason == "unacknowledged"
        if not self._book.queue(delivery.reminder_id, now, escalated=escalated):
            return []
        self._emit(OutboxEvent("queued", delivery.reminder_id, delivery.person_id, delivery.urgent))
        # Without the reason, so the log does not say where the person was.
        logger.info("Reminder {} waits in the phone outbox", delivery.reminder_id)
        return [Step("queued", delivery.reminder_id, delivery.person_id, reason)]

    def _heard_answer(self, delivery: OpenDelivery, wait: float) -> bool:
        """Whether the person spoke, with their voice recognised, after Pebbo said the reminder."""
        said = self._spoken_in.get(delivery.reminder_id)
        if said is None or delivery.spoken_at is None:
            return False
        source, finished = said
        return self._answered(delivery.person_id, source, finished, delivery.spoken_at + wait)

    # Loop -----------------------------------------------------------------

    def start(self, interval: float = 1.0) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(interval))

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self, interval: float) -> None:
        while True:
            try:
                await self.run()
            except Exception as error:
                logger.warning("Reminder delivery failed: {}", type(error).__name__)
            await asyncio.sleep(interval)


def _as_reminder(delivery: OpenDelivery) -> Reminder:
    return Reminder(
        delivery.reminder_id, delivery.person_id, delivery.text, delivery.due_at, "delivered", 0.0
    )
