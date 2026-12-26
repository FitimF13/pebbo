"""Pebbo no longer gives a number to a second person, memory or reminder (decision 203). A database from
an earlier version did, and what guards against that must keep working without the count."""

from pebbo.store import Store


def give_numbers_again(store: Store) -> None:
    """Forget the count, so the number of the last deleted entry goes to the next one."""
    with store._lock, store._db:
        store._db.execute("DELETE FROM used_numbers")
