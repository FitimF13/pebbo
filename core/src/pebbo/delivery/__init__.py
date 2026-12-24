"""Reaching the right person on the right channel (decision 108).

- ``whereabouts``: where a person is, from the voice, the phone app and the away switch.
- ``reach``: how a request of the phone app arrived, on the home network or through a relay.
- ``book``: each person's delivery settings and the reminders that wait for an answer.
- ``router``: says a due reminder or hands it to the person's phone outbox.
- ``api``: the routes of the phone app for the outbox and the person's own settings.

:class:`Delivery` ties them together for one instance. Details: docs/delivery.md.
"""

from __future__ import annotations

import threading
import time
import weakref
from collections.abc import Callable, Collection, Hashable

from starlette.requests import Request

from pebbo.delivery.book import DeliveryBook, DeliverySettings, NotPaired, OpenDelivery
from pebbo.delivery.reach import ReachOf, local_reach
from pebbo.delivery.router import Allowed, Announcer, DeliveryRouter, OutboxEvent, OutboxListener, Said, Step
from pebbo.delivery.whereabouts import Assessment, Place, Reach, Signal, Whereabouts
from pebbo.store import Phone, Store

__all__ = [
    "Allowed",
    "Announcer",
    "Assessment",
    "Delivery",
    "DeliveryBook",
    "DeliveryRouter",
    "DeliverySettings",
    "NotPaired",
    "OpenDelivery",
    "OutboxEvent",
    "OutboxListener",
    "Place",
    "Reach",
    "ReachOf",
    "Said",
    "Signal",
    "Step",
    "Whereabouts",
    "delivery_for",
    "use_delivery",
]


def _pairing(phone: Phone) -> Hashable:
    """Names one pairing of a phone, and not a later phone that gets the same number."""
    return (phone.id, phone.created_at)


class Delivery:
    """Presence, delivery settings and the reminder router of one Pebbo instance."""

    def __init__(
        self,
        store: Store,
        now: Callable[[], float] = time.time,
        whereabouts: Whereabouts | None = None,
        reach_of: ReachOf = local_reach,
    ) -> None:
        # Weak, so the registry below never keeps a closed database alive.
        self.store: Store = weakref.proxy(store)
        self.now = now
        self.book = DeliveryBook(store)
        self.whereabouts = whereabouts or Whereabouts(now)
        self.reach_of = reach_of
        self.router = DeliveryRouter(self.store, self.book, self.assess, now)

    def assess(self, person_id: int, now: float | None = None) -> Assessment:
        """Where a person is. People, phones and settings are read fresh on every call.

        A person who was removed, whose voice was deleted or who switched voice recognition
        off, and a phone that was unpaired, stop counting at once, also before
        :meth:`forget_person` or :meth:`forget_voice` was called.
        """
        now = self.now() if now is None else now
        person = self.store.person(person_id)
        if person is None:
            return Assessment("unknown")
        return self.whereabouts.assess(
            person_id,
            voice=person.voice_enabled,
            epoch=person.voice_epoch,
            phones=self._pairings(person_id),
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
            person_id,
            voice=person.voice_enabled,
            epoch=person.voice_epoch,
            phones=self._pairings(person_id),
            now=now,
        )
        if self.book.settings(person_id).away_at(now):
            found.insert(0, Signal("away_switch", 0.0))
        return found

    def app_seen(self, phone: Phone, request: Request) -> None:
        """An authenticated request of a paired phone arrived.

        Call it only after the phone's token was checked. How the request arrived is asked
        from ``reach_of``, which a relay replaces with its own answer.
        """
        reach = self.reach_of(request)
        if reach is not None:
            self.whereabouts.app_seen(phone.person_id, _pairing(phone), reach)

    def forget_person(self, person_id: int) -> None:
        """A person was removed. Whoever gets their number next inherits nothing."""
        self.whereabouts.forget_person(person_id)
        self.router.person_removed()

    def forget_voice(self, person_id: int) -> None:
        """A person's voice was reset or switched off: what Pebbo heard no longer counts."""
        self.whereabouts.forget_voice(person_id)

    def serve(self, token_hash: str) -> list[OpenDelivery]:
        """The outbox of the pairing's person. The phone may acknowledge what it gets here.

        Raises:
            NotPaired: The pairing no longer stands.
        """
        return self.book.serve(token_hash)

    def acknowledge(self, token_hash: str, ids: Collection[int]) -> list[OpenDelivery]:
        """A phone acknowledges deliveries it was given. They close for every channel.

        Raises:
            NotPaired: The pairing no longer stands.
        """
        closed = self.book.acknowledge_served(token_hash, ids)
        self.router.closed(closed)
        return closed

    def _pairings(self, person_id: int) -> set[Hashable]:
        return {_pairing(phone) for phone in self.store.phones() if phone.person_id == person_id}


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
