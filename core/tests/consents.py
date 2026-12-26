"""People who agreed that Pebbo may recognise their voice, for tests about something else."""

import time
from unittest.mock import patch

import numpy as np

from pebbo.store import Person, Store
from pebbo.voice_consent import AGREED_TO


def agree(store: Store, person: Person) -> Person:
    """Store the person's consent as if they had just given it, and return them with it.

    ``test_voice_consent.py`` tests the ways in which a person really gives it.
    """
    with store._writing():
        assert store._agree(person.id, AGREED_TO, "conversation", time.time()) == "done"
    now = store.person(person.id)
    assert now is not None and now.voice_enabled
    return now


def pause(store: Store, person: Person) -> None:
    """The person agreed, and pauses their voice as if they had just done so on their phone."""
    agree(store, person)
    with patch.object(store, "_not_own_voice", return_value=None):
        assert store.pause_voice(person.id) == "done"


def known_by_voice(store: Store, person: Person, voice: np.ndarray, samples: int = 1) -> Person:
    """The person agreed, and Pebbo has stored this voice for them."""
    agree(store, person)
    assert store.save_voiceprint(person.id, voice, samples)
    now = store.person(person.id)
    assert now is not None
    return now
