"""What Pebbo says to one person, for every conversation whose microphone may hear it.

A private announcement is played in one conversation, but a second body or the PC app in the
same room hears the loudspeaker too. Its speech recognition writes down what it heard, and
without knowing the announcement its conversation would take that for something a person
said: a turn, a caption and a sentence for the language model (decision 123).

So the conversations of one Pebbo instance tell each other when a private announcement begins
and when it is over. Each of them then sorts what its own microphone heard meanwhile as it
sorts the echo of an announcement of its own (``pebbo.voice.backchannel``).
"""

from __future__ import annotations

import threading
import time
import weakref
from collections.abc import Callable

from pebbo.store import Store
from pebbo.voice.backchannel import PRIVATE_GONE_SECONDS, SpokenTextMemory


class PrivateSpeech:
    """The conversations of one instance that can hear each other's private announcements."""

    def __init__(self) -> None:
        # Weak, so a conversation that ended without leaving is not kept.
        self._listening: weakref.WeakSet[SpokenTextMemory] = weakref.WeakSet()
        # The conversations that play a private announcement right now.
        self._playing: weakref.WeakSet[SpokenTextMemory] = weakref.WeakSet()
        # What is being said, or was until a moment ago, and when the last of it was over. A
        # conversation that begins meanwhile hears the rest of it like every other one.
        self._texts: list[str] = []
        self._ended = 0.0

    def join(self, memory: SpokenTextMemory) -> Callable[[], None]:
        """Take part with a conversation's memory of what Pebbo said. Returns how to leave."""
        self._listening.add(memory)
        for text in self._heard_still():
            memory.add_private(text)
        if self._texts and not self._playing:
            memory.private_over(self._ended)

        def leave() -> None:
            # A conversation that ends takes what it was playing with it.
            self.over(memory)
            self._listening.discard(memory)

        return leave

    def began(self, memory: SpokenTextMemory, text: str) -> None:
        """This conversation lets a private announcement go to its loudspeaker."""
        self._texts = [*self._heard_still(), text]
        self._playing.add(memory)
        for listening in list(self._listening):
            listening.add_private(text)

    def over(self, memory: SpokenTextMemory) -> None:
        """This conversation's announcement was played or stopped."""
        if memory in self._playing:
            self._playing.discard(memory)
            self._ended = time.monotonic()
        if not self._playing:
            # While another one plays, speech anywhere can still be the echo of either.
            for listening in list(self._listening):
                listening.private_over()

    def _heard_still(self) -> list[str]:
        """What a microphone can still hear: what is being said, or was a moment ago."""
        if not self._playing and time.monotonic() >= self._ended + PRIVATE_GONE_SECONDS:
            self._texts = []
        return self._texts


# Under this name an instance keeps it in ``Store.services``.
_SERVICE = "private speech"
_instances_lock = threading.Lock()


def private_speech_for(store: Store) -> PrivateSpeech:
    """What the conversations of the instance that owns this database share."""
    with _instances_lock:
        shared = store.services.get(_SERVICE)
        if not isinstance(shared, PrivateSpeech):
            shared = store.services[_SERVICE] = PrivateSpeech()
        return shared
