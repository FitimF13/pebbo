"""The ways a person's stored voice ends, for the tests of what must end with it."""

from consents import agree, pause
from number_reuse import give_numbers_again

from pebbo.store import Person, Store

WAYS = ["replaced", "removed", "voice reset", "voice off", "voice paused"]


def end(store: Store, person: Person, how: str) -> Person | None:
    """Remove a person or their voice. Returns who has the number afterwards.

    "replaced" gives the number to someone new, and "off and on", which is not in ``WAYS``,
    is a person who takes their consent back and agrees again right away.
    """
    if how == "voice reset":
        store.reset_voice(person.id)
    elif how == "voice paused":
        pause(store, person)
    elif how in ("voice off", "off and on"):
        store.withdraw_voice(person.id)
        if how == "off and on":
            agree(store, person)
    else:
        store.remove_person(person.id)
        if how == "replaced":
            give_numbers_again(store)
            mia = store.add_person("Mia", "adult")
            assert mia.id == person.id, "the database gives the number away again"
    return store.person(person.id)
