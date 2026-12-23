"""Reminders in connected conversations.

Whether a due reminder is said out loud or goes to the person's phone is decided by the
delivery router (``pebbo.delivery``, decision 108). The scheduler connects the conversations
of the PC app and the bodies to it and runs it every second.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import TYPE_CHECKING

from pebbo import clock
from pebbo.store import Person, Reminder, Store

if TYPE_CHECKING:
    from pebbo.delivery import Delivery

Speaker = Callable[[str], Awaitable[None]]
LATE_AFTER_SECONDS = 120


def reminder_text(reminder: Reminder, person: Person | None, now: float) -> str:
    """What Pebbo says for a due reminder."""
    name = f"{person.name}, " if person else ""
    if now - reminder.due_at > LATE_AFTER_SECONDS:
        due = datetime.fromtimestamp(reminder.due_at, clock.timezone())
        return f"{name}du hattest eine Erinnerung für {clock.spoken_datetime(due)}: {reminder.text}."
    return f"{name}ich soll dich erinnern: {reminder.text}."


class ReminderScheduler:
    """Hands due reminders to the delivery router and speaks announcements of routines."""

    def __init__(self, store: Store, interval: float = 1.0) -> None:
        from pebbo.delivery import delivery_for

        self._delivery: Delivery = delivery_for(store)
        self._interval = interval
        self._speakers: set[Speaker] = set()

    def connect(self, speaker: Speaker, source: object | None = None) -> None:
        """A conversation connected.

        ``source`` is what the conversation reports its voices with. Pebbo says a private
        reminder only in the conversation in which it just recognised the person's voice,
        so a conversation without a source only hears announcements.
        """
        self._speakers.add(speaker)
        self._delivery.router.connect(speaker, source)

    def disconnect(self, speaker: Speaker) -> None:
        self._speakers.discard(speaker)
        self._delivery.router.disconnect(speaker)

    def start(self) -> None:
        self._delivery.router.start(self._interval)

    async def stop(self) -> None:
        await self._delivery.router.stop()

    async def announce(self, text: str) -> int:
        """Say something in every connected conversation, for example for a routine.

        Returns in how many conversations it was said, 0 when no PC app or body is connected.
        """
        speakers = list(self._speakers)
        for speak in speakers:
            await speak(text)
        return len(speakers)

    async def deliver_due(self, now: float | None = None) -> int:
        """Route every due reminder. Returns how many were said out loud."""
        steps = await self._delivery.router.run(now)
        return sum(1 for step in steps if step.kind == "spoken")
