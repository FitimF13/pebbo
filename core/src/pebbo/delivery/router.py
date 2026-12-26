"""Decide for every due reminder whether Pebbo says it or hands it to the person's phone.

A private reminder is said out loud only when all of this holds at that moment:

- the person allows spoken reminders and has not switched to "away",
- it is not the person's quiet time, or the reminder is urgent,
- the person's own voice was just recognised and no other or unclear voice was heard on any
  Pebbo (``pebbo.delivery.whereabouts``),
- the conversation in which the voice was recognised is still connected. Pebbo speaks only
  there, not on its other bodies.

The conversation checks the same rules once more right before the first word. In every
other case the reminder goes to the person's phone outbox at once.

A reminder counts as said only when the conversation reports that it played to the end
without an interruption. Then it follows into the outbox after the person's waiting time.
If it was cut off, failed, or no report came in time, it goes there at once, and Pebbo does
not start it a second time. Only the phone acknowledges a reminder: Pebbo cannot tell an
answer from anything else a person says. Until then, a reminder of which not a word was
said is said once, the first time the rules above allow it.

Each step is written to the database before it happens. After a restart nothing is said a
second time, and whatever was not finished continues from where it was. Saying a reminder
never holds up the others: the router starts it and looks at the outcome on a later round.

What is being said belongs to one reminder, not to its number, which an earlier version gave
to a later reminder once a person was removed. If its reminder is gone, it is stopped, and
nothing it still reports counts for another one.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal

from loguru import logger

from pebbo.delivery.book import DeliveryBook, DeliverySettings, OpenDelivery
from pebbo.delivery.whereabouts import Assessment
from pebbo.languages import within
from pebbo.reminders import reminder_text
from pebbo.store import Reminder, Store

# What became of a private announcement.
# played: it was played to the end without an interruption.
# withheld: not a word was said, for example because someone began to speak just before.
# lost: it began, or may have begun, and did not surely end.
Said = Literal["played", "withheld", "lost"]
# Asked right before the first word: may this still be said here?
Allowed = Callable[[], bool]
# Says something private in one conversation and reports what became of it.
Announcer = Callable[[str, Allowed], Awaitable[Said]]
# An announcement that has not reported back after this long counts as lost.
SAY_SECONDS = 60.0
# Why a reminder was not said out loud. Kept in memory only, never stored or logged.
Reason = Literal[
    "speech_off",
    "away",
    "quiet_hours",
    "not_near",
    "others_present",
    "unknown",
    "no_body",
    "withdrawn",
    "speech_failed",
    "unacknowledged",
]
StepKind = Literal["spoken", "queued"]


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


@dataclass(eq=False)
class _Saying:
    """A reminder on its way to a loudspeaker."""

    delivery: OpenDelivery = field(repr=False)
    source: object
    since: float
    # Set when the router stops waiting, so that nothing is said after that.
    given_up: bool = False
    task: asyncio.Task[Said] | None = field(default=None, repr=False)


class DeliveryRouter:
    """Carries every due reminder to its person, by voice or through the phone outbox."""

    def __init__(self, store: Store, book: DeliveryBook, assess: Assess, now: Callable[[], float]) -> None:
        self._store = store
        self._book = book
        self._assess = assess
        self._now = now
        # Pebbo ends (pebbo.app). No round begins any more, and what is being said counts as lost.
        self.stopping = False
        # The connected conversations, by the source their voices are reported with.
        self._speakers: dict[object, Announcer] = {}
        self._saying: dict[int, _Saying] = {}
        self._listeners: list[OutboxListener] = []
        self._running = asyncio.Lock()
        # Where the announcements run. Their tasks may be touched only there.
        self._event_loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None

    # Conversations --------------------------------------------------------

    def connect(self, announce: Announcer, source: object | None) -> None:
        """A PC app or body connected. Without a source Pebbo never says anything private there."""
        if source is not None:
            self._speakers[source] = announce

    def disconnect(self, announce: Announcer) -> None:
        """A conversation ended. What it was still saying counts as lost."""
        for source in [source for source, known in self._speakers.items() if known == announce]:
            del self._speakers[source]
            for saying in self._saying.values():
                if saying.source is source:
                    self._give_up(saying)

    # Outbox listeners -----------------------------------------------------

    def subscribe(self, listener: OutboxListener) -> None:
        """Tell a push sender when a reminder enters or leaves an outbox."""
        self._listeners.append(listener)

    def closed(self, deliveries: list[OpenDelivery]) -> None:
        """Deliveries were acknowledged by a phone. May be called from any thread.

        A route of the phone API runs in a worker thread, while the announcement it ends and
        the listeners belong to the router's event loop, so the work is handed over to it.
        Until it gets there nothing new is said either: the acknowledged entry is gone from
        the database, which is asked right before the first word.
        """
        self._hand_over(lambda: self._closed(deliveries))

    def _closed(self, deliveries: list[OpenDelivery]) -> None:
        for delivery in deliveries:
            saying = self._saying.get(delivery.reminder_id)
            if saying is not None and saying.delivery.same_reminder(delivery):
                self._discard(saying)
            if delivery.queued_at is not None:
                self._emit(OutboxEvent("closed", delivery.reminder_id, delivery.person_id, delivery.urgent))

    def person_removed(self) -> None:
        """Someone was removed with their reminders. May be called from any thread.

        What is being said of them stops now and not only on the next round.
        """
        self._hand_over(lambda: self._discard_gone(self._book.open()))

    def _discard_gone(self, deliveries: list[OpenDelivery]) -> None:
        """Stop every announcement whose reminder is not among the open deliveries any more."""
        still_open = {delivery.reminder_id: delivery for delivery in deliveries}
        for saying in list(self._saying.values()):
            delivery = still_open.get(saying.delivery.reminder_id)
            if delivery is None or not saying.delivery.same_reminder(delivery):
                self._discard(saying)

    def _discard(self, saying: _Saying) -> None:
        """Stop an announcement and forget it, so that nothing it still reports counts."""
        self._give_up(saying)
        del self._saying[saying.delivery.reminder_id]

    def _hand_over(self, work: Callable[[], None]) -> None:
        """Do something in the event loop of the announcements, from whatever thread."""
        loop = self._event_loop
        if loop is not None and loop.is_running() and not _in_loop(loop):
            loop.call_soon_threadsafe(work)
        else:
            work()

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
        if reason := settings.silence(delivery.urgent, now):
            return None, reason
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
        """Take the reminders that became due and move every open delivery one step on.

        Nothing here waits for a loudspeaker, so one stuck body never delays the others.
        """
        self._event_loop = asyncio.get_running_loop()
        async with self._running:
            if self.stopping:
                return []
            now = self._now() if now is None else now
            self._book.take_due(now)
            steps: list[Step] = []
            deliveries = self._book.open()
            # Only a round opens deliveries, and rounds never overlap. So from here on a
            # number stands for the same reminder until the round ends, or for none.
            self._discard_gone(deliveries)
            for delivery in deliveries:
                steps += self._advance(delivery, now)
            return steps

    async def settled(self) -> None:
        """Wait until every announcement that is on its way has reported back."""
        tasks = [saying.task for saying in self._saying.values() if saying.task is not None]
        if tasks:
            await asyncio.wait(tasks)

    def _advance(self, delivery: OpenDelivery, now: float) -> list[Step]:
        settings = self._book.settings(delivery.person_id)
        saying = self._saying.get(delivery.reminder_id)
        if saying is not None:
            return self._collect(delivery, saying, now)
        if delivery.spoken_at is None:
            source, reason = self.verdict(delivery, settings, now)
            if source is not None:
                self._say(delivery, source, now)
                return []
            if delivery.queued_at is None and reason is not None:
                return self._queue(delivery, now, reason)
            return []
        if delivery.queued_at is not None:
            return []
        if delivery.played_at is None:
            # Begun before a restart, and nobody knows how far it got.
            return self._queue(delivery, now, "speech_failed")
        if now - delivery.played_at >= settings.escalate_after(delivery.urgent):
            return self._queue(delivery, now, "unacknowledged")
        return []

    def _say(self, delivery: OpenDelivery, source: object, now: float) -> None:
        announce = self._speakers.get(source)
        # Written first: a crash from here on leaves the reminder for the phone, never for a second say.
        if announce is None or not self._book.mark_spoken(delivery.reminder_id, now):
            return
        due = reminder_text(_as_reminder(delivery), self._store.person(delivery.person_id), now)
        text = within(due, self._store.language)
        saying = _Saying(delivery, source, now)

        allowed = self._book.permit(delivery, self._now, lambda: self._still_allowed(saying))
        saying.task = asyncio.create_task(self._announce(announce, text, allowed, delivery.reminder_id))
        self._saying[delivery.reminder_id] = saying

    @staticmethod
    async def _announce(announce: Announcer, text: str, allowed: Allowed, reminder_id: int) -> Said:
        try:
            return await announce(text, allowed)
        except Exception as error:
            logger.warning("Reminder {} could not be said: {}", reminder_id, type(error).__name__)
            return "lost"

    def _still_allowed(self, saying: _Saying) -> bool:
        """Asked by the conversation right before the first word."""
        reminder_id = saying.delivery.reminder_id
        if self.stopping or saying.given_up or self._saying.get(reminder_id) is not saying:
            return False
        delivery = self._book.find(reminder_id)
        if delivery is None or not saying.delivery.same_reminder(delivery):
            return False
        now = self._now()
        source, _ = self.verdict(delivery, self._book.settings(delivery.person_id), now)
        return source is saying.source

    @staticmethod
    def _give_up(saying: _Saying) -> None:
        saying.given_up = True
        if saying.task is not None:
            saying.task.cancel()

    def _collect(self, delivery: OpenDelivery, saying: _Saying, now: float) -> list[Step]:
        """Look at what became of an announcement."""
        task = saying.task
        if task is None or not task.done():
            if not saying.given_up and now - saying.since < SAY_SECONDS:
                return []
            # No word from the body in time. Nothing may be said after this.
            self._give_up(saying)
            said: Said = "lost"
        else:
            said = "lost" if task.cancelled() or saying.given_up else task.result()
        del self._saying[delivery.reminder_id]
        if said == "played":
            if not self._book.mark_played(delivery.reminder_id, now):
                return []
            logger.info("Reminder {} was said", delivery.reminder_id)
            return [Step("spoken", delivery.reminder_id, delivery.person_id)]
        if said == "withheld":
            # Not a word was said, so it may still be said once when that is safe.
            self._book.release_spoken(delivery.reminder_id)
        return self._queue(delivery, now, "withdrawn" if said == "withheld" else "speech_failed")

    def _queue(self, delivery: OpenDelivery, now: float, reason: Reason) -> list[Step]:
        escalated = reason == "unacknowledged"
        if delivery.queued_at is not None or not self._book.queue(
            delivery.reminder_id, now, escalated=escalated
        ):
            return []
        self._emit(OutboxEvent("queued", delivery.reminder_id, delivery.person_id, delivery.urgent))
        # Without the reason, so the log does not say where the person was.
        logger.info("Reminder {} waits in the phone outbox", delivery.reminder_id)
        return [Step("queued", delivery.reminder_id, delivery.person_id, reason)]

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
        for saying in self._saying.values():
            self._give_up(saying)

    async def _loop(self, interval: float) -> None:
        while True:
            try:
                await self.run()
            except Exception as error:
                logger.warning("Reminder delivery failed: {}", type(error).__name__)
            await asyncio.sleep(interval)


def _in_loop(loop: asyncio.AbstractEventLoop) -> bool:
    try:
        return asyncio.get_running_loop() is loop
    except RuntimeError:
        return False


def _as_reminder(delivery: OpenDelivery) -> Reminder:
    return Reminder(
        delivery.reminder_id, delivery.person_id, delivery.text, delivery.due_at, "delivered", 0.0
    )
