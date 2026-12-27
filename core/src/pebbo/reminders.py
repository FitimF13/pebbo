"""Reminders in connected conversations.

Whether a due reminder is said out loud or goes to the person's phone is decided by the
delivery router (``pebbo.delivery``, decision 108). The scheduler connects the conversations
of the PC app and the bodies to it and runs it every second.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import datetime
from typing import TYPE_CHECKING, Any

from loguru import logger

from pebbo import clock
from pebbo.languages import Phrase
from pebbo.store import Person, Reminder, Store

if TYPE_CHECKING:
    from pebbo.delivery import Announcer, Delivery

# Whether what it said was heard to its end.
Speaker = Callable[[str], Coroutine[Any, Any, bool]]


class NotHeardError(Exception):
    """An announcement was said, but nowhere to its end."""


async def _heard(speak: Speaker, text: str) -> bool:
    """An error in one conversation says nothing about the others."""
    try:
        return await speak(text)
    except Exception as error:
        logger.error("An announcement failed in a conversation: {}", type(error).__name__)
        return False


LATE_AFTER_SECONDS = 120


def reminder_text(reminder: Reminder, person: Person | None, now: float) -> Phrase:
    """What Pebbo says for a due reminder."""
    name = f"{person.name}, " if person else ""
    if now - reminder.due_at > LATE_AFTER_SECONDS:
        due = datetime.fromtimestamp(reminder.due_at, clock.timezone())
        return Phrase(
            "{name}du hattest eine Erinnerung für {when}: {text}.",
            "{name}you had a reminder for {when}: {text}.",
        ).fill(name=name, when=clock.spoken_datetime(due), text=reminder.text)
    return Phrase("{name}ich soll dich erinnern: {text}.", "{name}I am to remind you: {text}.").fill(
        name=name, text=reminder.text
    )


class ReminderScheduler:
    """Hands due reminders to the delivery router and speaks announcements of routines."""

    def __init__(self, store: Store, interval: float = 1.0) -> None:
        from pebbo.delivery import delivery_for

        self._delivery: Delivery = delivery_for(store)
        self._interval = interval
        self._speakers: dict[Speaker, Announcer | None] = {}
        self._saying: set[asyncio.Task[bool]] = set()

    def connect(
        self, speaker: Speaker, source: object | None = None, private: Announcer | None = None
    ) -> None:
        """A conversation connected.

        ``speaker`` says announcements for everyone, such as those of routines. ``private``
        says a reminder and reports whether it was played to the end, and ``source`` is what
        the conversation reports its voices with: Pebbo says a private reminder only in the
        conversation in which it just recognised the person's voice. A conversation without
        both only hears announcements.
        """
        self._speakers[speaker] = private
        if private is not None:
            self._delivery.router.connect(private, source)

    def disconnect(self, speaker: Speaker) -> None:
        private = self._speakers.pop(speaker, None)
        if private is not None:
            self._delivery.router.disconnect(private)

    def start(self) -> None:
        self._delivery.router.start(self._interval)

    async def stop(self) -> None:
        saying = list(self._saying)
        for task in saying:
            task.cancel()
        await asyncio.gather(*saying, return_exceptions=True)
        await self._delivery.router.stop()

    async def announce(self, text: str, allowed: Callable[[], bool] = lambda: True) -> bool:
        """Say something in every connected conversation, for example for a routine.

        They do not wait for each other, and ``allowed`` is asked before each. Returns ``True`` as soon
        as one of them has said all of it. The others go on. ``False``: it was said nowhere, for example
        because no PC app or body is connected.

        Raises:
            NotHeardError: It was said, but nobody can have heard all of it.
        """
        saying: list[asyncio.Task[bool]] = []
        for speak in list(self._speakers):
            if self._delivery.router.stopping or not allowed():
                break
            # It begins now, not after the next question.
            task = asyncio.Task(_heard(speak, text), loop=asyncio.get_running_loop(), eager_start=True)
            self._saying.add(task)
            task.add_done_callback(self._saying.discard)
            saying.append(task)
        for said in asyncio.as_completed(saying):
            if await said:
                return True
        if saying:
            raise NotHeardError
        return False

    async def deliver_due(self, now: float | None = None) -> None:
        """Route every due reminder now, without waiting for the next round."""
        await self._delivery.router.run(now)
