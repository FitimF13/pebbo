"""What a person still has to hear, because nobody was listening when Pebbo would have said it.

A reminder or a fact can be stored while its confirmation is cut off, or after the conversation has
ended. The next answer to the same person mentions it (decision 176). The same holds for a request to
forget that could not be carried out any more, because the conversation was over. The notes live in
memory only.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import date

from pebbo import clock
from pebbo.store import Person, Store

# The person and their voice epoch. The number alone may be someone else's by now.
_Who = tuple[int, int]


def _who(person: Person) -> _Who:
    return person.id, person.voice_epoch


@dataclass
class Untold:
    # What took effect, in the tools' own words, and the day they were made for: they say "morgen".
    _done: dict[_Who, tuple[date, str]] = field(default_factory=dict)
    # Whose request to forget deleted nothing, because their conversation had ended by then.
    _too_late: set[_Who] = field(default_factory=set)

    def done(self, person: Person, say: str) -> None:
        """Something took effect for the person, and they did not hear so."""
        self._done[_who(person)] = (clock.now().date(), f"{self.take(person)} {say}".strip())

    def take(self, person: Person) -> str:
        """What the person did not hear yet, once."""
        day, say = self._done.pop(_who(person), (None, ""))
        return say if day == clock.now().date() else ""

    def too_late(self, person: Person) -> None:
        """The person's request to forget something came too late. Not a word of it is kept."""
        self._too_late.add(_who(person))

    def take_too_late(self, person: Person) -> bool:
        """Whether such a request is still to be mentioned, once."""
        waits = _who(person) in self._too_late
        self._too_late.discard(_who(person))
        return waits

    def keep_only(self, valid: set[_Who]) -> None:
        """Whoever was removed or whose voice was deleted hears nothing any more."""
        self._done = {who: note for who, note in self._done.items() if who in valid}
        self._too_late &= valid


_SERVICE = "untold"
_services_lock = threading.Lock()


def untold_for(store: Store) -> Untold:
    """The notes of the Pebbo instance that owns this database, for all its bodies."""
    with _services_lock:
        service = store.services.get(_SERVICE)
        if not isinstance(service, Untold):
            service = store.services[_SERVICE] = Untold()
        return service
