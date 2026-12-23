"""Reaching the right person on the right channel (decision 108).

- ``whereabouts``: where a person is, from the voice, the phone app and the away switch.
- ``book``: each person's delivery settings and the reminders that wait for an answer.
- ``router``: says a due reminder or hands it to the person's phone outbox.
- ``api``: the routes of the phone app for the outbox and the person's own settings.

:class:`Delivery` ties them together for one instance. Details: docs/delivery.md.
"""

from __future__ import annotations

import threading
import time
import weakref
from collections.abc import Callable

from pebbo.delivery.book import DeliveryBook, DeliverySettings, OpenDelivery
from pebbo.delivery.router import DeliveryRouter, OutboxEvent, OutboxListener, Step
from pebbo.delivery.whereabouts import Assessment, Place, Reach, Signal, Whereabouts
from pebbo.store import Phone, Store

__all__ = [
    "Assessment",
    "Delivery",
    "DeliveryBook",
    "DeliveryRouter",
    "DeliverySettings",
    "OpenDelivery",
    "OutboxEvent",
    "OutboxListener",
    "Place",
    "Reach",
    "Signal",
    "Step",
    "Whereabouts",
    "delivery_for",
    "use_delivery",
]


class Delivery:
    """Presence, delivery settings and the reminder router of one Pebbo instance."""

    def __init__(
        self,
        store: Store,
        now: Callable[[], float] = time.time,
        whereabouts: Whereabouts | None = None,
    ) -> None:
        # Weak, so the registry below never keeps a closed database alive.
        self.store: Store = weakref.proxy(store)
        self.now = now
        self.book = DeliveryBook(store)
        self.whereabouts = whereabouts or Whereabouts(now)
        self.router = DeliveryRouter(self.store, self.book, self.assess, self.whereabouts.answered, now)

    def assess(self, person_id: int, now: float | None = None) -> Assessment:
        """Where a person is. People, phones and settings are read fresh on every call.

        A person who was removed or switched voice recognition off, and a phone that was
        unpaired, stop counting at once.
        """
        now = self.now() if now is None else now
        person = self.store.person(person_id)
        if person is None:
            return Assessment("unknown")
        return self.whereabouts.assess(
            person_id,
            voice=person.voice_enabled,
            phones=self._phones(person_id),
            away=self.book.settings(person_id).away_at(now),
            now=now,
        )

    def signals(self, person_id: int, now: float | None = None) -> list[Signal]:
        """The recent signals about one person, for that person's own settings page."""
        now = self.now() if now is None else now
        person = self.store.person(person_id)
        if person is None:
            return []
        found = self.whereabouts.signals(
            person_id, voice=person.voice_enabled, phones=self._phones(person_id), now=now
        )
        if self.book.settings(person_id).away_at(now):
            found.insert(0, Signal("away_switch", 0.0))
        return found

    def app_seen(self, phone: Phone, reach: Reach | None) -> None:
        """An authenticated request of a paired phone arrived."""
        if reach is not None:
            self.whereabouts.app_seen(phone.person_id, phone.id, reach)

    def forget_person(self, person_id: int) -> None:
        self.whereabouts.forget_person(person_id)

    def serve(self, phone: Phone) -> list[OpenDelivery]:
        """The outbox of the phone's person. The phone may acknowledge what it gets here."""
        return self.book.serve(phone.id)

    def acknowledge(
        self, phone: Phone, *, ids: list[int] | None = None, until: float | None = None
    ) -> list[OpenDelivery]:
        """A phone acknowledges deliveries it was given. They close for every channel."""
        closed = self.book.acknowledge_served(phone.id, ids=ids, until=until)
        self.router.closed(closed)
        return closed

    def _phones(self, person_id: int) -> set[int]:
        return {phone.id for phone in self.store.phones() if phone.person_id == person_id}


_instances: weakref.WeakKeyDictionary[Store, Delivery] = weakref.WeakKeyDictionary()
_instances_lock = threading.Lock()


def delivery_for(store: Store) -> Delivery:
    """The delivery service of the Pebbo instance that owns this database.

    Conversations, the phone API and the scheduler all ask here, so they share one view of
    who is where.
    """
    with _instances_lock:
        delivery = _instances.get(store)
        if delivery is None:
            delivery = _instances[store] = Delivery(store)
        return delivery


def use_delivery(store: Store, delivery: Delivery) -> Delivery:
    """Make ``delivery`` the service of this database, for example one with its own clock."""
    with _instances_lock:
        _instances[store] = delivery
    return delivery
