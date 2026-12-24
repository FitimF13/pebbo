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
import weakref
from collections.abc import Callable

from pebbo.store import Store
from pebbo.voice.backchannel import SpokenTextMemory


class PrivateSpeech:
    """The conversations of one instance that can hear each other's private announcements."""

    def __init__(self) -> None:
        # Weak, so a conversation that ended without leaving is not kept.
        self._listening: weakref.WeakSet[SpokenTextMemory] = weakref.WeakSet()
        # The conversations that play a private announcement right now.
        self._playing: weakref.WeakSet[SpokenTextMemory] = weakref.WeakSet()

    def join(self, memory: SpokenTextMemory) -> Callable[[], None]:
        """Take part with a conversation's memory of what Pebbo said. Returns how to leave."""
        self._listening.add(memory)

        def leave() -> None:
            # A conversation that ends takes what it was playing with it.
            self.over(memory)
            self._listening.discard(memory)

        return leave

    def began(self, memory: SpokenTextMemory, text: str) -> None:
        """This conversation let a private announcement go to its loudspeaker."""
        self._playing.add(memory)
        for listening in list(self._listening):
            listening.add_private(text)

    def over(self, memory: SpokenTextMemory) -> None:
        """This conversation's announcement was played or stopped."""
        self._playing.discard(memory)
        if not self._playing:
            # While another one plays, speech anywhere can still be the echo of either.
            for listening in list(self._listening):
                listening.private_over()


_instances: weakref.WeakKeyDictionary[Store, PrivateSpeech] = weakref.WeakKeyDictionary()
_instances_lock = threading.Lock()


def private_speech_for(store: Store) -> PrivateSpeech:
    """What the conversations of the instance that owns this database share."""
    with _instances_lock:
        shared = _instances.get(store)
        if shared is None:
            shared = _instances[store] = PrivateSpeech()
        return shared
