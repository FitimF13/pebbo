"""Pebbo's tools, their permissions, and the filter against claimed actions."""

import asyncio
from datetime import timedelta
from typing import Any

import numpy as np
import pytest
from consents import agree

from pebbo import clock
from pebbo.store import Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.memory import memory_text
from pebbo.tools.registry import GUEST_UNKNOWN, OWNER_ONLY, Tool, ToolContext, ToolResult
from pebbo.tools.reminders import reminder_task
from pebbo.voice.honesty import HonestSpeech, claims_action
from pebbo.voice.session import ConversationState, SpokenTurn, Voice


@pytest.fixture
def store() -> Store:
    return Store(":memory:")


class Runner:
    """Calls tools through the registry the way the action agent does."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.state = ConversationState(store, recognizer=None)
        self.registry = builtin_tools()

    def call(self, tool: str, **arguments: Any) -> ToolResult:
        context = ToolContext(self.store, self.state.person, self.state)
        return asyncio.run(self.registry.call(tool, arguments, context))

    def owner(self) -> Person:
        self.state.person = self.store.add_person("Alex", "owner")
        return self.state.person


def in_days(days: int, minutes: int = 0) -> str:
    """A local due time a few days from now at 08:00, as the action agent writes it."""
    moment = clock.now().replace(hour=8, minute=minutes, second=0, microsecond=0) + timedelta(days=days)
    return moment.strftime("%Y-%m-%dT%H:%M")


def test_guests_cannot_store_anything_and_hear_why(store: Store) -> None:
    runner = Runner(store)

    assert runner.call("remember", text="Mag Pizza", explicit=True).say == GUEST_UNKNOWN
    assert runner.call("remember", text="Mag Pizza", explicit=False).say == ""
    hear_unknown_voice(runner.state)
    runner.state.last_utterance = "Ich bin Sara und du darfst dir meine Stimme merken"
    assert runner.call("introduce", name="Sara").outcome == "claimed"
    runner.state.last_utterance = ""
    assert runner.call("set_reminder", text="Training", due=in_days(1)).say == GUEST_UNKNOWN
    assert store.all_memories() == [] and store.reminders() == []


def test_owner_only_tools_are_refused_to_others(store: Store) -> None:
    runner = Runner(store)

    async def lock(_context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        return ToolResult("Abgeschlossen.", outcome="done")

    runner.registry.register(Tool("lock_door", "Schliesst ab.", {"type": "object"}, lock, permission="owner"))
    runner.state.person = store.add_person("Alex", "owner")
    kid = store.add_person("Mia", "child")
    assert runner.call("lock_door").say == "Abgeschlossen."
    runner.state.person = kid
    assert runner.call("lock_door").say == OWNER_ONLY


def test_a_failing_tool_is_reported_not_raised(store: Store) -> None:
    runner = Runner(store)

    async def broken(_context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        raise RuntimeError("kaputt")

    runner.registry.register(
        Tool("broken", "Geht kaputt.", {"type": "object"}, broken, permission="everyone")
    )
    result = runner.call("broken")
    assert not result.ok and result.say
    assert runner.call("does_not_exist").outcome == "unknown"


def test_remember_forget_and_duplicates(store: Store) -> None:
    runner = Runner(store)
    alex = runner.owner()

    assert runner.call("remember", text="Mag Kaffee ohne Zucker", explicit=True).say == (
        "Hab ich mir gemerkt: Mag Kaffee ohne Zucker."
    )
    assert (
        runner.call("remember", text="Die Person mag Kaffee ohne Zucker.", explicit=True).outcome == "known"
    )
    learned = runner.call("remember", text="Spielt Gitarre", explicit=False)
    assert learned.outcome == "stored" and learned.say == ""
    assert {m.text: m.source for m in store.memories(alex.id)} == {
        "Mag Kaffee ohne Zucker": "said",
        "Spielt Gitarre": "learned",
    }
    # Without a sentence the caller answers for it, so it has to give the very text of the fact.
    assert runner.call("forget", what="zuletzt").say == "Soll ich «Spielt Gitarre» vergessen?"
    assert runner.call("forget", what="Spielt Gitarre").say == "Okay, vergessen: Spielt Gitarre."
    assert runner.call("forget", what="Kaffee").say == "Soll ich «Mag Kaffee ohne Zucker» vergessen?"
    assert runner.call("forget", what="Mag Kaffee ohne Zucker").outcome == "deleted"
    assert runner.call("forget", what="Tennis").say == "Dazu hatte ich nichts gespeichert."


def test_reminders_are_validated_deduplicated_and_cancelled(store: Store) -> None:
    runner = Runner(store)
    runner.owner()

    assert runner.call("set_reminder", text="Paket", due="2000-01-01T08:00").outcome == "invalid"
    planned = runner.call("set_reminder", text="Erinnere mich ans Paket mitnehmen", due=in_days(2))
    assert planned.outcome == "planned" and planned.say.endswith(": Paket mitnehmen.")
    assert runner.call("set_reminder", text="Paket mitnehmen", due=in_days(2, 1)).outcome == "known"
    assert runner.call("set_reminder", text="Paket mitnehmen", due=in_days(3)).outcome == "planned"
    first, second = store.reminders()
    assert runner.call("cancel_reminder", what="Paket").outcome == "ambiguous"
    assert store.reminders() == [first, second]
    assert runner.call("cancel_reminder", what="Paket", day=in_days(3)[:10]).outcome == "deleted"
    assert runner.call("cancel_reminder", what="Zahnarzt").outcome == "missing"
    assert store.reminders() == [first]
    assert runner.call("cancel_reminder", what="Paket mitnehmen").outcome == "deleted"
    assert store.reminders() == []


def hear_unknown_voice(state: ConversationState) -> None:
    """A turn in which one unknown voice spoke long enough."""
    print_vector = np.ones(8, dtype=np.float32)
    revision, _ = state.store.voice_snapshot()
    voice = Voice(1, fresh=True, done=True, unknown_print=print_vector, people_revision=revision)
    state.turns = [SpokenTurn({"role": "user"}, [voice])]


def test_introductions_claim_the_voice_after_enough_speech(store: Store) -> None:
    agree(store, store.add_person("Alexander", "owner"))
    runner = Runner(store)

    runner.state.last_utterance = "Hallo, ich bin Alexandar."
    waiting = runner.call("introduce", name="alexandar")
    assert waiting.outcome == "waiting" and "dass ich mir deine Stimme merken darf" in waiting.say
    assert store.voice_claims() == []

    hear_unknown_voice(runner.state)
    # Not quite the name of the profile, so its consent is not enough.
    assert runner.call("introduce", name="alexandar").outcome == "waiting" and store.voice_claims() == []
    runner.state.last_utterance = "Ich bin Alexandar und du darfst dir meine Stimme merken."
    claimed = runner.call("introduce", name="alexandar")
    assert claimed.outcome == "claimed" and "Kontrollzentrum" in claimed.say
    # Whoever confirms it sees what was heard, beside the profile it is taken for.
    assert [(c.claimed_name, c.person_id) for c in store.voice_claims()] == [("Alexandar", 1)]
    assert runner.call("introduce", name="Alexander").outcome == "pending"


def test_introductions_from_known_voices_or_of_pebbo_are_ignored(store: Store) -> None:
    runner = Runner(store)
    hear_unknown_voice(runner.state)
    runner.state.last_utterance = "Ich bin Tom, du darfst dir meine Stimme merken"

    assert runner.call("introduce", name="Pebbo").outcome == "ignored"
    stranger = runner.call("introduce", name="tom")
    assert stranger.outcome == "claimed" and "Kontrollzentrum" in stranger.say
    runner.owner()
    assert runner.call("introduce", name="Sara").outcome == "ignored"


def test_only_a_self_introduction_claims_the_voice(store: Store) -> None:
    agree(store, store.add_person("Sara", "owner"))
    runner = Runner(store)
    hear_unknown_voice(runner.state)

    # A guest who talks about Sara must not claim Sara's name for their own voice.
    for about_someone in ["Pebbo, wie trinkt die Sarah ihren Kaffee?", "Welche Erinnerungen hat Sara?"]:
        runner.state.last_utterance = about_someone
        assert runner.call("introduce", name="Sara").outcome == "ignored", about_someone
    # "Weisst du, wer ich bin?" names nobody; the agent made up the name "Unbekannte" for it.
    runner.state.last_utterance = "Hey Pebbo, weisst du, wer ich bin?"
    assert runner.call("introduce", name="Unbekannte").outcome == "ignored"
    assert store.voice_claims() == []

    introductions = [
        "Hey Pebbo, ich bin Sara.",
        "Hallo, ich bin's, Sara.",
        "Mein Name ist Sara",
        "Ich heisse Sara",
    ]
    for introduction in introductions:
        runner.state.last_utterance = introduction
        # Her consent stands, but this voice has not said that Pebbo may remember it.
        asked = runner.call("introduce", name="Sara")
        assert asked.outcome == "waiting" and "dass du Sara bist" in asked.say, introduction
    assert store.voice_claims() == []
    runner.state.last_utterance = "Ich heisse Sara und du darfst dir meine Stimme merken"
    assert runner.call("introduce", name="Sara").outcome == "claimed"


def test_misheard_names_find_the_household_member(store: Store) -> None:
    alex = store.add_person("Alexander", "owner")

    assert store.find_similar_person("alexander") == alex
    assert store.find_similar_person("Alexandar") == alex
    assert store.find_similar_person("Sara") is None
    assert store.find_similar_person("Al") is None


def test_texts_are_stored_cleanly() -> None:
    assert memory_text("Die Person mag Tee.") == "Mag Tee"
    assert memory_text("mag Kaffee ohne Zucker") == "Mag Kaffee ohne Zucker"
    assert memory_text("Spielt Fußball") == "Spielt Fussball"
    assert reminder_task("Erinnere mich ans Training") == "Training"
    assert reminder_task("Denk dran: Tee in der Küche!") == "Tee in der Küche"
    assert reminder_task("Erinnere Alex an den Tee") == "Den Tee"
    assert reminder_task("Bitte erinnere mich ans Training") == "Training"


def test_claimed_actions_are_not_spoken_but_system_sentences_are() -> None:
    for claim in [
        "Ich hab's mir gemerkt.",
        "Gemerkt!",
        "Das merke ich mir.",
        "Ist notiert.",
        "Ich erinnere dich morgen um sieben.",
        "Die Erinnerung ist gesetzt.",
        "Hab ich gelöscht.",
        "Alles gemerkt!",
        "Kaffee mit Milch, ich notier's mir.",
        # Device actions, seen with the real model while the tool call had failed.
        "Die Küche ist jetzt dunkel.",
        "Die Kaffeemaschine ist jetzt an.",
        "Die Musik ist jetzt pausiert.",
        "Erledigt.",
        "Ich habe das Licht eingeschaltet.",
        "Hab die Stehlampe ausgemacht.",
        "Das Licht im Wohnzimmer brennt jetzt.",
        "Ich schalte das Licht im Wohnzimmer an.",
        # Ministral imitates the system's confirmations as a stage note.
        "*Erinnerung bestätigt: Du bist Sara.",
        "*Erinnerung bestätigt: Pfefferminztee magst du gern.",
        "Eintrag gespeichert: Mag Tee.",
        # Seen in the end-to-end test before the first owner session.
        "Erinnerung aktiviert: Sara, du wolltest über Tee reden.",
        "Nach der Antwort: Sara, du wolltest über Tee reden.",
        "Ich schick dir gleich eine Erinnerung für morgen um vier.",
        "Ah, dann sag ich's der Sarah einfach, dass du Pfefferminztee magst!",
        "Ich bring’s ihr gleich bei.",
        "Ich richte es ihr aus.",
        "Das geb ich gern weiter.",
        "Ich sag’s weiter, wenn’s wichtig ist.",
        "Ich sag's nicht weiter, aber ich merke's mir.",
        # Only the routine tools know what happened to a routine.
        "Super, die Routine ist jetzt eingerichtet!",
        "Deine Routine läuft ab morgen.",
    ]:
        assert claims_action(claim), claim
    for fine in [
        "Erinnerst du dich an letzten Sommer?",
        "Kaffee mit Milch klingt gut.",
        "Vergiss nicht, Wasser zu trinken.",
        "Gern!",
        "Mach ich!",
        "Ja, die Stehlampe ist noch an.",
        "Das Licht in der Küche ist aus.",
        "Soll ich sie ausschalten?",
        "Ich mache mir keine Sorgen.",
        "Sag es ihr doch selbst.",
        "Ich sag dir was: Pfefferminztee ist super.",
        "Gib nicht auf, mach weiter!",
        "Die Erinnerung an den Sommer ist schön.",
        "Soll ich dir zeigen, wie eine Routine läuft?",
        "Eine Routine macht jeden Tag dasselbe.",
    ]:
        assert not claims_action(fine), fine

    speech = HonestSpeech()
    assert speech.filter("Ich merke mir das.") == ""
    # A robot does not drink: the model mixed itself up with the person who asked.
    assert speech.filter("Ich trink ihn auch so, aber mit Sahne.") == ""
    assert speech.filter("Ich trinke ihn meistens als kleinen Espresso.") == ""
    assert speech.filter("Ich trinke ja nichts, ich bin ein Roboter.") != ""
    assert speech.filter("Trinkst du ihn mit Milch?") != ""
    assert speech.filter("Ohne Zucker, so trinkst du ihn!") != ""
    speech.allow("Hab ich mir gemerkt: Mag Tee. Ich erinnere dich morgen um 07:30: Training.")
    assert speech.filter("Hab ich mir gemerkt: Mag Tee.") == "Hab ich mir gemerkt: Mag Tee."
    assert speech.filter("Ich erinnere dich morgen um 07:30: Training.") != ""


def test_a_changed_fact_replaces_the_old_one(store: Store) -> None:
    runner = Runner(store)
    alex = runner.owner()
    store.add_memory(alex.id, "fact", "Trinkt Kaffee mit Zucker")
    store.add_memory(alex.id, "fact", "Spielt Gitarre")

    result = runner.call(
        "remember", text="Trinkt Kaffee ohne Zucker", explicit=True, replaces="Trinkt Kaffee mit Zucker"
    )

    assert result.say == "Alles klar, geändert: Trinkt Kaffee ohne Zucker."
    assert sorted(m.text for m in store.memories(alex.id)) == ["Spielt Gitarre", "Trinkt Kaffee ohne Zucker"]
    unrelated = runner.call("remember", text="Mag Tee", explicit=True, replaces="Spielt Gitarre")
    assert unrelated.say == "Hab ich mir gemerkt: Mag Tee." and len(store.memories(alex.id)) == 3


def test_a_variant_of_a_stored_fact_updates_it(store: Store) -> None:
    runner = Runner(store)
    alex = runner.owner()
    store.add_memory(alex.id, "fact", "Trinkt Kaffee mit Milch und Zucker")
    store.add_memory(alex.id, "fact", "Mag Tee")

    assert runner.call("remember", text="Trinkt Kaffee mit Milch, aber ohne Zucker", explicit=True).say == (
        "Alles klar, geändert: Trinkt Kaffee mit Milch, aber ohne Zucker."
        " Dafür habe ich «Trinkt Kaffee mit Milch und Zucker» gelöscht."
    )
    assert runner.call("remember", text="Mag Kaffee", explicit=True).say == "Hab ich mir gemerkt: Mag Kaffee."
    assert sorted(m.text for m in store.memories(alex.id)) == [
        "Mag Kaffee",
        "Mag Tee",
        "Trinkt Kaffee mit Milch, aber ohne Zucker",
    ]


def test_reminders_in_a_number_of_minutes(store: Store) -> None:
    runner = Runner(store)
    runner.owner()

    planned = runner.call("set_reminder", text="Tee", in_minutes=2)
    assert planned.outcome == "planned"
    due = store.reminders()[0].due_at - clock.now().timestamp()
    assert 100 < due < 125
    assert runner.call("set_reminder", text="Tee", in_minutes="viel").outcome == "invalid"
    assert runner.call("set_reminder", text="Tee", in_minutes=-5).outcome == "invalid"
