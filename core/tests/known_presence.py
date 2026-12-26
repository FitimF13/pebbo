"""Lets tests begin with people of whom Pebbo knows that they are away, not only that it never heard them."""

from pebbo.presence import PresenceService
from pebbo.store import Store


def everyone_away(store: Store, presence: PresenceService) -> None:
    """Whoever is unknown was heard long ago and left since. Reports neither an arrival nor a departure."""
    with presence._lock:
        presence._drop_ended()
    for person in store.people():
        if presence.status(person.id) == "unknown":
            presence._epochs[person.id] = presence._epoch_of(person.id)
            presence._last_heard[person.id] = 0.0
