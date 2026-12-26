"""Pebbo no longer gives a number to a second person, memory or reminder (decision 203). A database from
an earlier version did, and what guards against that must keep working without the count."""

from pebbo.store import Store


def give_numbers_again(store: Store, kind: str = "", number: int = 0) -> None:
    """Forget the count, so the number of the last deleted entry goes to the next one.

    With ``kind`` and ``number`` that number is the next one, if no entry has a higher one. An earlier
    version also gave it to an entry that was stored right after another one was replaced.
    """
    with store._lock, store._db:
        store._db.execute("DELETE FROM used_numbers")
        if kind:
            store._db.execute("INSERT INTO used_numbers (kind, highest) VALUES (?, ?)", (kind, number - 1))
