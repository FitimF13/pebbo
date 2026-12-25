"""What a person still has to hear, because nobody was listening when Pebbo would have said it.

A reminder or a fact can be stored while its confirmation is cut off, or after the conversation has
ended. The next answer to the same person mentions it (decision 176). The same holds for a request that
was not carried out while nobody could say so. The notes live in memory only.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from pebbo import clock
from pebbo.store import Person, Store

# The person and their voice epoch. The number alone may be someone else's by now.
_Who = tuple[int, int]
# What did not happen, without a word of what it was: a request to forget that came too late, because
# its conversation was over, and a request that was dropped because of words nobody could place.
NotDone = Literal["forgot too late", "left undone"]


def _who(person: Person) -> _Who:
    return person.id, person.voice_epoch


@dataclass
class Untold:
    # What took effect, in the tools' own words, and the day they were made for: they say "morgen".
    _done: dict[_Who, tuple[date, str]] = field(default_factory=dict)
    _not_done: dict[_Who, set[NotDone]] = field(default_factory=dict)

    def done(self, person: Person, say: str) -> None:
        """Something took effect for the person, and they did not hear so."""
        self._done[_who(person)] = (clock.now().date(), f"{self.take(person)} {say}".strip())

    def take(self, person: Person) -> str:
        """What the person did not hear yet, once."""
        day, say = self._done.pop(_who(person), (None, ""))
        return say if day == clock.now().date() else ""

    def not_done(self, person: Person, *what: NotDone) -> None:
        """The person asked for something that did not happen, and does not know."""
        if what:
            self._not_done.setdefault(_who(person), set()).update(what)

    def take_not_done(self, person: Person) -> list[NotDone]:
        """What is still to be mentioned, once."""
        return sorted(self._not_done.pop(_who(person), ()))

    def asked_again(self, person: Person) -> None:
        """The person asks to forget something, so nothing is left to say about the last time."""
        self._not_done.get(_who(person), set()).discard("forgot too late")

    def keep_only(self, valid: set[_Who]) -> None:
        """Whoever was removed or whose voice was deleted hears nothing any more."""
        self._done = {who: note for who, note in self._done.items() if who in valid}
        self._not_done = {who: what for who, what in self._not_done.items() if who in valid}


_SERVICE = "untold"
_services_lock = threading.Lock()


def untold_for(store: Store) -> Untold:
    """The notes of the Pebbo instance that owns this database, for all its bodies."""
    with _services_lock:
        service = store.services.get(_SERVICE)
        if not isinstance(service, Untold):
            service = store.services[_SERVICE] = Untold()
        return service
