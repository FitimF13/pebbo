"""The ways a person's stored voice ends, for the tests of what must end with it."""

from pebbo.store import Person, Store

WAYS = ["replaced", "removed", "voice reset", "voice off"]


def end(store: Store, person: Person, how: str) -> Person | None:
    """Remove a person or their voice. Returns who has the number afterwards.

    "replaced" gives the number to someone new, and "off and on", which is not in ``WAYS``,
    switches voice recognition back on right away.
    """
    if how == "voice reset":
        store.reset_voice(person.id)
    elif how in ("voice off", "off and on"):
        store.update_person(person.id, voice_enabled=False)
        if how == "off and on":
            store.update_person(person.id, voice_enabled=True)
    else:
        store.remove_person(person.id)
        if how == "replaced":
            mia = store.add_person("Mia", "adult")
            assert mia.id == person.id, "the database gives the number away again"
    return store.person(person.id)
