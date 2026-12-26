"""Storage, voice matching, time handling and the reminder scheduler."""

import asyncio
import gc
import time
import weakref
from collections.abc import Callable
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from consents import agree, known_by_voice

from pebbo import clock
from pebbo.delivery import Said, delivery_for
from pebbo.people.speaker import MATCH_THRESHOLD, Identification, best_match, merged, normalise
from pebbo.presence import presence_for
from pebbo.providers.service import providers_for
from pebbo.reminders import ReminderScheduler, reminder_text
from pebbo.routines.engine import state_sources
from pebbo.store import LEGACY_SUMMARY, QUOTED_SUMMARY, Person, Store
from pebbo.voice.session import ConversationState
from pebbo.voice_consent import AGREED_TO

ZURICH = ZoneInfo("Europe/Zurich")


@pytest.fixture
def store() -> Store:
    return Store(":memory:")


def test_people_need_one_owner_and_valid_roles(store: Store) -> None:
    owner = store.add_person("Alex", "owner")
    store.add_person("Sara", "adult")

    with pytest.raises(ValueError, match="owner"):
        store.add_person("Kim", "owner")
    with pytest.raises(ValueError, match="role"):
        store.add_person("Kim", "boss")  # type: ignore[arg-type]
    assert [p.name for p in store.people()] == ["Alex", "Sara"]
    assert store.find_person("sara") is not None
    assert owner.role == "owner"


def test_memories_are_separated_per_person_and_cascade(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    store.add_memory(alex.id, "fact", "Mag Kaffee ohne Zucker")
    store.add_memory(sara.id, "fact", "Spielt Tennis")
    store.add_memory(None, "fact", "Der Ersatzschlüssel liegt in der Schublade")

    assert [m.text for m in store.memories(alex.id)] == ["Mag Kaffee ohne Zucker"]
    assert [m.text for m in store.memories(None)] == ["Der Ersatzschlüssel liegt in der Schublade"]
    store.remove_person(sara.id)
    assert all(m.person_id != sara.id for m in store.all_memories())


def test_old_summaries_are_pruned(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    for index in range(25):
        store.add_memory(alex.id, "summary", f"Alt {index}", source=LEGACY_SUMMARY)
    for index in range(25):
        store.add_memory(alex.id, "summary", f"Gespräch {index}", source=QUOTED_SUMMARY)

    store.prune_summaries(alex.id, keep=20)

    quoted = store.memories(alex.id, kind="summary", source=QUOTED_SUMMARY)
    assert [m.text for m in quoted] == [f"Gespräch {index}" for index in range(24, 4, -1)]
    # Summaries the model wrote before decision 101 are history and stay until someone deletes them.
    assert len(store.memories(alex.id, kind="summary", source=LEGACY_SUMMARY)) == 25


def test_reminders_become_due_and_can_be_cancelled(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    soon = store.add_reminder(alex.id, "Paket mitnehmen", time.time() - 1)
    later = store.add_reminder(alex.id, "Training", time.time() + 3600)

    assert [r.id for r in store.due_reminders(time.time())] == [soon.id]
    assert store.cancel_reminder(later.id)
    assert not store.cancel_reminder(later.id)
    store.mark_delivered(soon.id)
    assert store.reminders(alex.id) == []


def test_voice_matching_uses_thresholds() -> None:
    rng = np.random.default_rng(1)
    alex, sara = normalise(rng.normal(size=192)), normalise(rng.normal(size=192))
    prints = {1: (alex, 5), 2: (sara, 5)}

    assert best_match(normalise(alex + 0.2 * rng.normal(size=192) / 14), prints)[0] == 1
    assert best_match(normalise(rng.normal(size=192)), prints)[0] is None
    assert MATCH_THRESHOLD > 0.43


def test_merged_fingerprint_stays_normalised() -> None:
    vector, samples = merged(None, 0, np.array([3.0, 4.0]))
    vector, samples = merged(vector, samples, np.array([0.0, 1.0]))

    assert samples == 2
    assert abs(float(np.linalg.norm(vector)) - 1.0) < 1e-6


def test_voice_claims_link_known_names(store: Store) -> None:
    sara = store.add_person("Sara", "adult")
    claim = store.add_voice_claim("sara", np.ones(4, dtype=np.float32), agreed_to=AGREED_TO)
    stranger = store.add_voice_claim("Kim", np.ones(4, dtype=np.float32), agreed_to=AGREED_TO)

    assert claim.person_id == sara.id
    assert stranger.person_id is None
    assert store.reject_voice_claim(claim.id) and not store.reject_voice_claim(claim.id)
    assert [c.id for c in store.voice_claims()] == [stranger.id]


def test_conversation_state_switches_to_guest_and_back(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    state = ConversationState(store, recognizer=None)
    embedding = normalise(np.ones(8, dtype=np.float32))

    state.apply(Identification(None, 0.2, embedding))
    assert state.is_guest
    state.apply(Identification(alex.id, 0.6, embedding))
    assert state.person == store.person(alex.id)
    state.reset()
    assert state.is_guest and not state.people_in_conversation


def test_a_clearly_different_voice_becomes_a_guest_even_in_a_short_turn(store: Store) -> None:
    sara = store.add_person("Sara", "owner")
    state = ConversationState(store, recognizer=None)
    embedding = normalise(np.ones(8, dtype=np.float32))
    state.apply(Identification(sara.id, 0.7, embedding), seconds=3.5)

    # An uncertain short turn keeps Sara, so she does not lose her context mid-sentence.
    state.apply(Identification(None, 0.5, embedding), seconds=2.0)
    assert state.person is not None and state.person.id == sara.id
    # A short turn that clearly sounds like someone else is a guest (measured: 0.18 to 0.28).
    state.apply(Identification(None, 0.23, embedding), seconds=2.7)
    assert state.is_guest


def test_the_conversation_history_belongs_to_the_recognised_person(store: Store) -> None:
    sara = store.add_person("Sara", "owner")
    state = ConversationState(store, recognizer=None)
    state.people_in_conversation.add(sara.id)
    assert state.history_person() is None  # Only guests spoke so far.
    state.person = sara
    state.drop_ended()
    state.history_owner = sara.id
    assert state.history_person() == sara
    state.reset()
    assert state.history_owner is None


def test_spoken_datetimes() -> None:
    reference = datetime(2026, 11, 19, 17, 0, tzinfo=ZURICH)

    assert clock.spoken_datetime(datetime(2026, 11, 19, 19, 0, tzinfo=ZURICH), reference) == "heute um 19:00"
    assert clock.spoken_datetime(datetime(2026, 11, 20, 7, 30, tzinfo=ZURICH), reference) == "morgen um 07:30"
    assert clock.spoken_datetime(datetime(2026, 11, 24, 8, 0, tzinfo=ZURICH), reference) == (
        "Dienstag, 24. November um 08:00"
    )
    assert "Donnerstag, 19. November 2026, 17:00" in clock.describe_now(reference)


def test_due_times_must_be_plausible() -> None:
    reference = datetime(2026, 11, 19, 17, 0, tzinfo=ZURICH)

    assert clock.parse_due("2026-11-20T07:30", reference).hour == 7
    with pytest.raises(ValueError, match="Vergangenheit"):
        clock.parse_due("2026-11-19T08:00", reference)
    with pytest.raises(ValueError, match="Jahr"):
        clock.parse_due("2028-01-01T08:00", reference)
    with pytest.raises(ValueError, match="Format"):
        clock.parse_due("morgen früh", reference)


def test_reminder_wording_mentions_late_delivery(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    reminder = store.add_reminder(alex.id, "Paket mitnehmen", time.time() - 600)

    assert (
        reminder_text(reminder, alex, reminder.due_at + 5) == "Alex, ich soll dich erinnern: Paket mitnehmen."
    )
    assert "du hattest eine Erinnerung" in reminder_text(reminder, alex, reminder.due_at + 600)


def test_scheduler_says_a_reminder_only_to_a_recognised_voice(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PEBBO_QUIET_HOURS", "12:00-12:00")  # the test may run at night
    alex = agree(store, store.add_person("Alex", "owner"))
    store.add_reminder(alex.id, "Paket mitnehmen", time.time() - 1)
    scheduler = ReminderScheduler(store)
    delivery = delivery_for(store)
    desk = object()
    spoken: list[str] = []

    async def speak(text: str) -> bool:
        spoken.append(text)
        return True

    async def private(text: str, allowed: Callable[[], bool]) -> Said:
        if not allowed():
            return "withheld"
        spoken.append(text)
        return "played"

    async def play() -> None:
        await scheduler.deliver_due()
        scheduler.connect(speak, desk, private)
        await scheduler.deliver_due()
        assert spoken == []  # connected, but nobody was recognised
        ticket = delivery.whereabouts.voice_started(desk)
        delivery.whereabouts.voice_ended(ticket)
        delivery.whereabouts.voice_recognised(ticket, alex.id)
        for _ in range(2):
            await scheduler.deliver_due()
            await delivery.router.settled()

    asyncio.run(play())
    assert spoken == ["Alex, ich soll dich erinnern: Paket mitnehmen."]
    assert [item.played_at is not None for item in delivery.book.outbox(alex.id)] == [True]


class LearningRecorder:
    """Stands in for the speaker recognizer and records what it learns."""

    def __init__(self) -> None:
        self.learned: list[int] = []

    def identify(self, _samples: np.ndarray) -> Identification:
        return Identification(1, 0.6, normalise(np.ones(8, dtype=np.float32)))

    def learn(self, person: Person, _embedding: np.ndarray) -> None:
        self.learned.append(person.id)


async def say_something(state: ConversationState) -> None:
    state.identify_in_background(np.zeros(32_000, dtype=np.float32))
    await state.settled(10)


def test_young_voiceprints_learn_from_every_matching_turn(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    recorder = LearningRecorder()
    state = ConversationState(store, recognizer=recorder)  # type: ignore[arg-type]
    embedding = normalise(np.ones(8, dtype=np.float32))

    known_by_voice(store, alex, embedding)
    asyncio.run(say_something(state))
    assert recorder.learned == [alex.id]

    store.save_voiceprint(alex.id, embedding, 20)
    asyncio.run(say_something(state))
    assert recorder.learned == [alex.id]


def _knows_the_home(store: Store, integrations: Any) -> None:
    providers_for(store).home = integrations


HOLDERS: list[Callable[[Store, Any], None]] = [
    _knows_the_home,
    lambda store, integrations: state_sources(store).append(integrations),
    lambda store, scheduler: presence_for(store).subscribe(lambda _event: scheduler.queue()),
]


@pytest.mark.parametrize("hold", HOLDERS, ids=["providers", "state sources", "presence"])
def test_an_instance_that_nobody_uses_any_more_is_let_go(hold: Callable[[Store, Any], None]) -> None:
    """Its services know who uses them, and those know the database. Were it kept for that, every
    instance of a test run would stay, until clearing the memory takes longer than a model may."""
    store = Store(":memory:")
    hold(store, SimpleNamespace(store=store))
    left = weakref.ref(store)
    del store
    gc.collect()
    assert left() is None
