"""Pebbo names the fact it replaced on its own, and leaves both when a name changed (issue 139, decision 176).

The stored records are compared exactly, before and after a restart. A fact goes without a word for it
only by the guess of decision 51 or for a changed number.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from clients import local_client
from fake_ollama import Call
from test_fact_corrections import Runner, beside, changed
from test_routine_chat import Home, home, sara, store
from test_turn_speakers import GUEST, Decisions, Room, decisions, scene

from pebbo.app import create_app
from pebbo.config import VoiceConfig
from pebbo.store import Person, Store
from pebbo.tools.corrections import names_differ
from pebbo.voice.pipeline import VoiceServices

__all__ = ["decisions", "home", "sara", "store"]  # Fixtures.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

SWEET, PLAIN = "Trinkt Kaffee mit Zucker", "Trinkt Kaffee ohne Zucker"
MIA, LEO = "Hat eine Katze Mia", "Hat eine Katze Leo"

# (what is stored, the new fact, the one that goes)
GUESSES = [
    ([SWEET], PLAIN, SWEET),
    (["Eats meat"], "Eats no meat", "Eats meat"),
    (["Trinkt Tee mit Zucker", SWEET, "Trinkt Kakao mit Zucker"], PLAIN, SWEET),
    (["Eats meat", "Eats fish"], "Eats no fish", "Eats fish"),
    # A guess that may be wrong: she could like both.
    (["Enjoys swimming in winter"], "Enjoys swimming in summer", "Enjoys swimming in winter"),
    (["Isst gern Fisch"], "Isst nicht gern Fisch", "Isst gern Fisch"),
    (["Isst gern Fisch", "Isst gern Fleisch"], "Isst nicht gern Fisch", "Isst gern Fisch"),
    (["Holt jeden Samstag 6 Eier"], "Holt jeden Samstag 12 Eier", "Holt jeden Samstag 6 Eier"),
    (
        ["Holt jeden Samstag 6 Eier", "Holt jeden Samstag 12 Brote"],
        "Holt jeden Samstag 12 Eier",
        "Holt jeden Samstag 6 Eier",
    ),
]
# (what is stored, a new fact with another name)
NAMES = [
    ([MIA], LEO),
    ([MIA, "Hat eine Katze Tom"], LEO),
    (["Has a cat called Mia"], "Has a cat called Leo"),
    (["Has a cat called Mia", "Has a dog called Rex"], "Has a cat called Leo"),
    (["Ist mit Jonas befreundet"], "Ist mit Miriam befreundet"),
    # In German a noun looks like a name, and both facts may hold.
    (["Trinkt Kaffee mit Zucker"], "Trinkt Kaffee mit Milch"),
    # No less alike neighbour goes in the place of the one with the other name.
    ([MIA, "Hat eine alte Katze"], LEO),
]


def guessed(new: str, old: str, language: str = "de") -> str:
    if language == "en":
        return f"Got it, changed: {new}. I deleted «{old}» for it."
    return f"Alles klar, geändert: {new}. Dafür habe ich «{old}» gelöscht."


class Kept(Runner):
    """Sara's conversation over a database in a file, whose rows are compared."""

    def __init__(self, path: Path, *facts: str, language: str = "de") -> None:
        self.path = path
        super().__init__(Store(path))
        self.sara, self.alex = (self.store.add_person(name, "adult") for name in ("Sara", "Alex"))
        for fact in facts:
            self.store.add_memory(self.sara.id, "fact", fact)
        self.state.person, self.state.language = self.sara, language

    def rows(self) -> list[tuple[Any, ...]]:
        with sqlite3.connect(self.path) as db:
            found = db.execute("SELECT * FROM memories ORDER BY id").fetchall()
        db.close()
        return found

    def after_restart(self) -> list[tuple[Any, ...]]:
        before = self.rows()
        self.store.close()
        self.store = Store(self.path)
        assert self.rows() == before
        return before

    def texts(self) -> list[str]:
        return sorted(memory.text for memory in self.store.facts(self.sara.id))


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "pebbo.sqlite3"


def without(rows: list[tuple[Any, ...]], text: str) -> list[tuple[Any, ...]]:
    return [row for row in rows if text not in row]


@pytest.mark.parametrize("explicit", [True, False], ids=["asked", "in-passing"])
@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize(("facts", "new", "old"), GUESSES)
def test_a_fact_that_went_without_being_named_is_named_in_the_answer(
    path: Path, facts: list[str], new: str, old: str, language: str, explicit: bool
) -> None:
    kept = Kept(path, *facts, language=language)
    before = kept.rows()
    assert kept.remember(new, explicit=explicit).say == guessed(new, old, language)
    after = kept.after_restart()
    assert without(after, new) == without(before, old) and len(after) == len(before)
    assert kept.texts() == sorted([*(fact for fact in facts if fact != old), new])


def test_a_named_correction_is_said_as_before(path: Path) -> None:
    kept = Kept(path, SWEET, MIA)
    assert kept.remember(PLAIN, replaces=SWEET).say == changed(PLAIN)
    assert kept.remember(LEO, replaces=MIA).say == changed(LEO)
    kept.after_restart()
    assert kept.texts() == sorted([PLAIN, LEO])


@pytest.mark.parametrize("explicit", [True, False], ids=["asked", "in-passing"])
@pytest.mark.parametrize(("facts", "new"), NAMES)
def test_another_name_keeps_both(path: Path, facts: list[str], new: str, explicit: bool) -> None:
    kept = Kept(path, *facts)
    before = kept.rows()
    assert kept.remember(new, explicit=explicit).say == (beside(new) if explicit else "")
    assert without(kept.after_restart(), new) == before
    assert kept.texts() == sorted([*facts, new])


@pytest.mark.parametrize(("facts", "new", "old"), GUESSES)
def test_put_it_back_restores_the_old_fact(path: Path, facts: list[str], new: str, old: str) -> None:
    kept = Kept(path, *facts)
    kept.remember(new)
    assert kept.remember(old, replaces=new).say == changed(old)
    kept.after_restart()
    assert kept.texts() == sorted(facts)


@pytest.mark.parametrize("explicit", [True, False], ids=["asked", "in-passing"])
@pytest.mark.parametrize(("facts", "new", "old"), GUESSES)
def test_the_old_fact_said_again_costs_no_other(
    path: Path, facts: list[str], new: str, old: str, explicit: bool
) -> None:
    kept = Kept(path, *facts)
    kept.remember(new)
    before = kept.rows()
    assert kept.remember(old, explicit=explicit).say == (beside(old) if explicit else "")
    assert without(kept.after_restart(), old) == before
    assert kept.texts() == sorted([*facts, new])


def test_someone_else_s_guess_does_not_count(path: Path) -> None:
    """What Pebbo replaced for Sara says nothing about the same words from Alex."""
    kept = Kept(path, SWEET)
    kept.remember(PLAIN)
    kept.store.add_memory(kept.alex.id, "fact", PLAIN)
    kept.state.person = kept.alex
    assert kept.remember(SWEET).say == guessed(SWEET, PLAIN)
    kept.after_restart()
    assert kept.texts() == [PLAIN]
    assert [memory.text for memory in kept.store.facts(kept.alex.id)] == [SWEET]


@pytest.mark.parametrize(
    ("first", "second", "differ"),
    [
        (MIA, LEO, True),
        ("Has a cat called Mia", "Has a cat called Leo", True),
        (SWEET, PLAIN, False),
        (SWEET, "Trinkt Kaffee mit Zucker und Milch", False),
        ("Mag Hunde", "Mag den Hund", False),
        ("Mia ist die Katze", "Leo ist die Katze", False),  # The first word is always written so.
        ("mag tee", "mag kaffee", False),
    ],
)
def test_what_counts_as_another_name(first: str, second: str, differ: bool) -> None:
    assert names_differ(first, second) is names_differ(second, first) is differ


PLACES = [
    ("Wohnt in Bern", "Wohnt in Basel", "Ich wohne nicht mehr in Bern, sondern in Basel"),
    ("Lives in Bern", "Lives in Basel", "I don't live in Bern any more, I live in Basel"),
]


@pytest.mark.parametrize("named", [True, False], ids=["the model names it", "only she says so"])
@pytest.mark.parametrize(("old", "new", "said"), PLACES)
def test_what_she_says_is_outdated_is_replaced(
    home: Home, sara: Person, old: str, new: str, said: str, named: bool
) -> None:
    for fact in (old, "Mag Tee"):
        home.store.add_memory(sara.id, "fact", fact)
    call = remember(new)
    if named:
        call[1]["replaces"] = old
    assert home.phone(sara).says(said, call).endswith(changed(new))
    assert sorted(memory.text for memory in home.store.facts(sara.id)) == sorted([new, "Mag Tee"])


@pytest.mark.parametrize(
    "said",
    [
        "Alex wohnt nicht mehr in Bern, sondern in Basel. Ich wohne auch in Basel.",
        "Ich wohne in Basel. Alex wohnt nicht mehr in Bern, sondern in Basel.",
        "Ich wohne nicht mehr in Bern, sondern in Basel?",
        "Wohne ich nicht mehr in Bern, sondern in Basel?",
        "«Ich wohne nicht mehr in Bern, sondern in Basel»",
        "Alex sagt: Ich wohne nicht mehr in Bern, sondern in Basel.",
        "Alex sagt, ich wohne nicht mehr in Bern, sondern in Basel.",
        "Wenn ich nicht mehr in Bern wohne, sondern in Basel, wird alles besser.",
        "Er wohnt nicht mehr in Bern, sondern in Basel, und ich wohne in Basel.",
        "My brother doesn't live in Bern any more, I live in Basel",
        "I don't live in Bern any more, I live in Basel?",
        "Ich wohne nicht mehr in Bern, sondern in Basel, sagt Alex",
    ],
)
def test_only_what_she_says_of_herself_is_a_correction(home: Home, sara: Person, said: str) -> None:
    old, new = (
        ("Lives in Bern", "Lives in Basel") if " live " in said else ("Wohnt in Bern", "Wohnt in Basel")
    )
    home.store.add_memory(sara.id, "fact", old)
    assert home.phone(sara).says(said, remember(new)).endswith(beside(new))
    assert sorted(memory.text for memory in home.store.facts(sara.id)) == sorted([old, new])


@pytest.mark.parametrize(
    ("said", "goes"),
    [
        ("Ich wohne nicht mehr in Bern, sondern in Basel?", False),
        ("Wohne ich jetzt in Basel?", False),
        ("Ich wohne gern hier. Wohne ich jetzt in Basel?", False),
        ("Ich wohne jetzt in Basel. Wie wird dort das Wetter?", True),
        ("Weisst du es schon? Ich wohne jetzt in Basel.", True),
    ],
)
def test_nothing_goes_for_a_question_even_if_the_model_names_it(
    home: Home, sara: Person, said: str, goes: bool
) -> None:
    old, new = "Wohnt in Bern", "Wohnt in Basel"
    home.store.add_memory(sara.id, "fact", old)
    call = remember(new)
    call[1]["replaces"] = old
    answer = home.phone(sara).says(said, call)
    assert answer.endswith(changed(new) if goes else beside(new))
    # Asked once more, the new fact is known and still takes nothing away.
    home.phone(sara).says(said, call)
    assert sorted(memory.text for memory in home.store.facts(sara.id)) == ([new] if goes else [new, old])


def test_nothing_goes_by_a_guess_for_a_question(home: Home, sara: Person) -> None:
    home.store.add_memory(sara.id, "fact", SWEET)
    assert home.phone(sara).says("Trinke ich Kaffee ohne Zucker?", remember(PLAIN)).endswith(beside(PLAIN))
    assert sorted(memory.text for memory in home.store.facts(sara.id)) == [SWEET, PLAIN]


@pytest.mark.parametrize(
    ("old", "new"),
    [("Wohnt in Bern", "Wohnt in Basel"), ("Hat am 12. Mai Geburtstag", "Hat am 12. Juni Geburtstag")],
)
def test_another_place_or_month_alone_keeps_both(home: Home, sara: Person, old: str, new: str) -> None:
    home.store.add_memory(sara.id, "fact", old)
    assert home.phone(sara).says(f"Merk dir: {new}", remember(new)).endswith(beside(new))
    assert sorted(memory.text for memory in home.store.facts(sara.id)) == sorted([old, new])


@pytest.mark.parametrize("language", ["de", "en"])
def test_the_chat_speaks_the_language_of_the_core(home: Home, sara: Person, language: str) -> None:
    config = VoiceConfig(language=language, llm_base_url=f"{home.ollama.url}/v1", llm_model="test")
    services = VoiceServices(config, home.store, Mock(), registry=home.registry)
    home.client = local_client(create_app(voice=services))
    home.store.add_memory(sara.id, "fact", SWEET)
    said = home.phone(sara).says("Ich trinke Kaffee ohne Zucker", remember(PLAIN))
    assert said.endswith(guessed(PLAIN, SWEET, language))


def remember(text: str) -> Call:
    return ("remember", {"text": text, "explicit": True})


def test_in_speech_only_the_person_hears_what_went(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", SWEET)
        said = await room.ask(room.sara.id, "Ich trinke Kaffee ohne Zucker", [remember(PLAIN)], 4.0)
        assert said == [guessed(PLAIN, SWEET)]
        for who in (GUEST, room.alex.id):
            said = await room.ask(who, "Und ich trinke Kaffee mit Milch", [], 4.0)
            assert not any(SWEET in text for text in said)

    scene(play, decisions)


@pytest.mark.parametrize("conversations", [1, 2])
def test_the_old_fact_said_again_later_does_not_cost_the_new_one(
    decisions: Decisions, conversations: int
) -> None:
    async def play(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", SWEET)
        said = await room.ask(room.sara.id, "Ich trinke Kaffee ohne Zucker", [remember(PLAIN)], 4.0)
        assert said == [guessed(PLAIN, SWEET)]
        for _ in range(conversations):
            room.end()
            room.context.set_messages([])
        said = await room.ask(room.sara.id, "Ich trinke Kaffee mit Zucker", [remember(SWEET)], 4.0)
        assert said == [beside(SWEET)]
        assert {SWEET, PLAIN} <= set(room.facts(room.sara))

    scene(play, decisions)


@pytest.mark.parametrize("how", ["removed", "voice deleted"])
def test_what_was_replaced_is_forgotten_with_the_person(decisions: Decisions, how: str) -> None:
    async def play(room: Room) -> None:
        room.store.add_memory(room.alex.id, "fact", SWEET)
        await room.ask(room.alex.id, "Ich trinke Kaffee ohne Zucker", [remember(PLAIN)], 4.0)
        room.end()
        room.context.set_messages([])
        assert any(room.state.earlier_changes)
        if how == "removed":
            room.store.remove_person(room.alex.id)
        else:
            room.store.reset_voice(room.alex.id)
        await room.ask(room.sara.id, "Wie geht es dir?", [], 4.0)
        assert not any(room.state.earlier_changes)

    scene(play, decisions)


def test_in_the_chat_as_well(home: Home, sara: Person) -> None:
    home.store.add_memory(sara.id, "fact", SWEET)
    said = home.phone(sara).says("Ich trinke Kaffee ohne Zucker", remember(PLAIN))
    assert said.endswith(guessed(PLAIN, SWEET))
    assert [memory.text for memory in home.store.facts(sara.id)] == [PLAIN]
