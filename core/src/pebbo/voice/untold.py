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
from pebbo.voice.sentences import next_moment

# The person and their voice epoch. The number alone may be someone else's by now.
_Who = tuple[int, int]
# What did not happen, without a word of what it was: a request to forget that came too late, because
# its conversation was over, and a request that was dropped because of words nobody could place.
NotDone = Literal["forgot too late", "left undone"]
# What took effect, without a word of what it was either.
Done = Literal["remembered", "changed", "forgotten", "reminder set", "listed"]


def _who(person: Person) -> _Who:
    return person.id, person.voice_epoch


@dataclass
class Untold:
    # What took effect, and the day it did: "von vorhin" is no longer true on the next.
    _done: dict[_Who, tuple[date, list[Done]]] = field(default_factory=dict)
    _not_done: dict[_Who, set[NotDone]] = field(default_factory=dict)
    # When the person last asked to forget something, in the order of ``pebbo.voice.sentences``.
    _asked: dict[_Who, int] = field(default_factory=dict)

    def done(self, person: Person, *what: Done) -> None:
        """Something took effect for the person, and they did not hear so."""
        if what:
            self._done[_who(person)] = (clock.now().date(), [*self.take(person), *what])

    def take(self, person: Person) -> list[Done]:
        """What the person did not hear yet, once."""
        day, what = self._done.pop(_who(person), (None, []))
        return what if day == clock.now().date() else []

    def not_done(self, person: Person, *what: NotDone, since: int | None = None) -> bool:
        """The person asked for something that did not happen, and does not know. Whether they are told.

        If they asked to forget something again after the moment ``since`` (:func:`next_moment`), nothing
        is left to say about the time before.
        """
        again = since is not None and self._asked.get(_who(person), 0) > since
        left = {each for each in what if not (again and each == "forgot too late")}
        if left:
            self._not_done.setdefault(_who(person), set()).update(left)
        return bool(left)

    def take_not_done(self, person: Person) -> list[NotDone]:
        """What is still to be mentioned, once."""
        return sorted(self._not_done.pop(_who(person), ()))

    def asked_again(self, person: Person) -> None:
        """The person asks to forget something, by voice or in the app, so nothing is left to say about
        the last time."""
        self._asked[_who(person)] = next_moment()
        self._not_done.get(_who(person), set()).discard("forgot too late")

    def keep_only(self, valid: set[_Who]) -> None:
        """Whoever was removed or whose voice was deleted hears nothing any more."""
        self._done = {who: note for who, note in self._done.items() if who in valid}
        self._not_done = {who: what for who, what in self._not_done.items() if who in valid}
        self._asked = {who: at for who, at in self._asked.items() if who in valid}


_SERVICE = "untold"
_services_lock = threading.Lock()


def untold_for(store: Store) -> Untold:
    """The notes of the Pebbo instance that owns this database, for all its bodies."""
    with _services_lock:
        service = store.services.get(_SERVICE)
        if not isinstance(service, Untold):
            service = store.services[_SERVICE] = Untold()
        return service
