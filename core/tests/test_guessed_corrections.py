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


BERN, BASEL = "Wohnt in Bern", "Wohnt in Basel"
LIVED, LIVES = "Lives in Bern", "Lives in Basel"
COFFEE, PLAIN_COFFEE = "Drinks coffee with sugar", "Drinks plain coffee"
MAY_12, MAY_13 = "Hat am 12. Mai Geburtstag", "Hat am 13. Mai Geburtstag"
AT_8, AT_9 = "Trainiert um 8.30 Uhr", "Trainiert um 9.30 Uhr"
# (the old fact, the new one, what she says)
OWN = [
    (BERN, BASEL, "Ich wohne nicht mehr in Bern, sondern in Basel."),
    (BERN, BASEL, "Ich wohne jetzt in Basel"),
    (BERN, BASEL, "Ja. Ich wohne jetzt in Basel, nicht mehr in Bern."),
    (BERN, BASEL, "Jetzt wohne ich in Basel."),
    (BERN, BASEL, "Also ich wohne jetzt in Basel."),
    (BERN, BASEL, "Seit Montag wohne ich in Basel."),
    (BERN, BASEL, "Merk dir bitte, dass ich jetzt in Basel wohne."),
    (BERN, BASEL, "Weisst du es schon? Ich wohne jetzt in Basel."),
    (BERN, BASEL, "Alex kommt heute vorbei. Ich wohne jetzt in Basel."),
    (BERN, BASEL, "In Basel wohne ich jetzt."),
    (SWEET, PLAIN, "Kaffee trinke ich jetzt ohne Zucker."),
    (BERN, BASEL, "Nein, in Basel."),
    (BERN, BASEL, "Ich wohne jetzt in Basel statt in Bern."),
    (BERN, BASEL, "Vergiss das mit Bern, ich wohne jetzt in Basel."),
    (LIVED, LIVES, "Forget that I live in Bern. I live in Basel now."),
    ("Tochter Mia ist 7", "Tochter Mia ist 8", "Meine Tochter Mia ist jetzt 8."),
    (LIVED, LIVES, "I don't live in Bern any more, I live in Basel."),
    (LIVED, LIVES, "Actually, I live in Basel now."),
    (LIVED, LIVES, "Please remember that I live in Basel now."),
    (MAY_12, MAY_13, "Ich habe am 13. Mai Geburtstag."),
    (MAY_12, MAY_13, "Mein Geburtstag ist am 13. Mai, nicht am 12."),
    ("Has a birthday on 12 May", "Has a birthday on 13 May", "No, my birthday is on 13 May."),
    (AT_8, AT_9, "Ich trainiere jetzt um 9.30 Uhr."),
    (SWEET, PLAIN, "Nein, ohne Zucker"),
    (SWEET, PLAIN, "Ich trinke Kaffee nicht mehr mit, sondern ohne Zucker."),
    ("Isst gern Fisch", "Isst nicht gern Fisch", "Ich esse nicht gern Fisch"),
    ("Raucht", "Raucht nicht", "Ich rauche nicht mehr."),
    ("Isst nie Fleisch", "Isst Fleisch", "Ich esse jetzt Fleisch."),
    ("Likes dogs", "Does not like dogs", "I don't like dogs."),
    ("Likes dogs", "Doesn't like dogs", "I do not like dogs any more."),
    ("Eats meat", "Never eats meat", "I never eat meat."),
    # Words that only say that something is wrong come first, also without their comma.
    (SWEET, PLAIN, "Korrigiere das bitte, ich trinke meinen Kaffee jetzt ohne Zucker."),
    (SWEET, PLAIN, "Hey Pebbo, ändere das bitte, ich trinke Kaffee ohne Zucker."),
    (SWEET, PLAIN, "Korrigiere das bitte ich trinke Kaffee jetzt ohne Zucker"),
    (SWEET, PLAIN, "Das ist falsch, ohne Zucker."),
    (BERN, BASEL, "Das ist falsch, ich wohne in Basel."),
    (BERN, BASEL, "Das stimmt nicht mehr, ich wohne jetzt in Basel."),
    (BERN, BASEL, "Nein, das stimmt leider nicht, ich wohne in Basel, nicht in Bern."),
    ("Trinkt keinen Kaffee", "Trinkt Kaffee", "Das stimmt nicht mehr, ich trinke Kaffee."),
    ("Raucht", "Raucht nicht", "Das stimmt nicht mehr, ich rauche nicht."),
    (LIVED, LIVES, "Please correct that, I live in Basel now."),
    (LIVED, LIVES, "That's wrong, I live in Basel."),
    (LIVED, LIVES, "That isn't true any more, I live in Basel now."),
    ("Does not like dogs", "Likes dogs", "That's not right, I like dogs."),
    (SWEET, PLAIN, "Korrigiere das bitte: ich trinke Kaffee ohne Zucker."),
    (BERN, BASEL, "Das stimmt nicht mehr – ich wohne in Basel."),
    (BERN, BASEL, "Das stimmt doch nicht, ich wohne in Basel."),
    (LIVED, LIVES, "That's wrong - I live in Basel."),
]
IN_DOUBT = [
    # Somebody else.
    (BERN, BASEL, "Alex wohnt nicht mehr in Bern, sondern in Basel. Ich wohne auch in Basel."),
    (BERN, BASEL, "Ich wohne auch in Basel. Alex wohnt nicht mehr in Bern."),
    (BERN, BASEL, "Er wohnt nicht mehr in Bern, sondern in Basel."),
    (BERN, BASEL, "Mein Bruder wohnt jetzt in Basel."),
    (BERN, BASEL, "Ich habe einen Bruder in Basel."),
    (BERN, BASEL, "Ich glaube Alex wohnt jetzt in Basel"),
    (BERN, BASEL, "Nein, Alex in Basel."),
    (BERN, BASEL, "Ich wohne in Bern und Alex in Basel."),
    (BERN, BASEL, "Vergiss nicht, dass Alex in Basel wohnt."),
    (LIVED, LIVES, "I live in Bern and Alex in Basel."),
    (SWEET, PLAIN, "Ich trinke Kaffee mit Zucker und Alex ohne Zucker."),
    (SWEET, PLAIN, "Ich trinke Kaffee mit Zucker Alex ohne Zucker"),
    (LIVED, LIVES, "Alex lives in Basel now. I live in Basel too."),
    (LIVED, LIVES, "My brother doesn't live in Bern any more, I live in Basel"),
    (LIVED, LIVES, "I think Alex lives in Basel now"),
    # Both at once.
    (BERN, BASEL, "Ich wohne auch in Basel."),
    (SWEET, PLAIN, "Nein, auch ohne Zucker."),
    (LIVED, LIVES, "I also live in Basel."),
    (LIVED, LIVES, "I live in Basel too."),
    (LIVED, LIVES, "I live in Basel as well."),
    (LIVED, LIVES, "Also, I live in Basel."),
    (LIVED, LIVES, "Also I live in Basel."),
    (LIVED, LIVES, "I sometimes live in Basel."),
    (BERN, BASEL, "Ich wohne ausserdem in Basel."),
    (BERN, BASEL, "Ich wohne manchmal in Basel."),
    # A quote, or what somebody says.
    (BERN, BASEL, "«Ich wohne nicht mehr in Bern, sondern in Basel»"),
    (BERN, BASEL, "Alex sagt: Ich wohne jetzt in Basel."),
    (BERN, BASEL, "Alex sagt, ich wohne jetzt in Basel."),
    (BERN, BASEL, "Alex sagt ich wohne jetzt in Basel"),
    (BERN, BASEL, "Ich wohne jetzt in Basel, sagt Alex."),
    (LIVED, LIVES, 'Alex said "I live in Basel now"'),
    (LIVED, LIVES, "Alex says I live in Basel now."),
    # A question, also next to a statement and without its mark.
    (BERN, BASEL, "Ich wohne nicht mehr in Bern, sondern in Basel?"),
    (BERN, BASEL, "Wohne ich jetzt in Basel"),
    (BERN, BASEL, "Wo in Basel wohne ich"),
    (SWEET, PLAIN, "Welchen Kaffee trinke ich ohne Zucker"),
    (BERN, BASEL, "Alex wohnt in Basel. Wohne ich auch in Basel?"),
    (BERN, BASEL, "Ich wohne gern hier. Wohne ich jetzt in Basel?"),
    (BERN, BASEL, "Ich wohne jetzt in Basel. Oder?"),
    (BERN, BASEL, "Kannst du dir merken, dass ich jetzt in Basel wohne?"),
    (LIVED, LIVES, "Alex lives in Basel. Do I live in Basel too?"),
    (LIVED, LIVES, "I live in Basel now, right?"),
    # A point that ends no sentence.
    (MAY_12, MAY_13, "Ist mein Geburtstag am 13. Mai?"),
    (MAY_12, MAY_13, "Habe ich Geburtstag am 13. Mai?"),
    (MAY_12, MAY_13, "Ich habe am 13. Mai Geburtstag?"),
    (AT_8, AT_9, "Trainiere ich um 9.30 Uhr?"),
    (AT_8, AT_9, "Ich trainiere ca. um 9.30 Uhr, z. B. Montag?"),
    ("Arbeitet bei Dr. Meier", "Arbeitet bei Dr. Huber", "Arbeite ich bei Dr. Huber?"),
    # No plain statement that the new fact holds.
    (BERN, BASEL, "Wenn ich in Basel wohne, wird alles besser."),
    (BERN, BASEL, "Ich möchte in Basel wohnen."),
    (BERN, BASEL, "Ich wohne nicht in Basel."),
    (BERN, BASEL, "Ich wohne in Bern statt in Basel."),
    (BERN, BASEL, "Ich wohne in Basel und in Bern."),
    (BERN, BASEL, "Ich wohne gern hier."),
    (SWEET, PLAIN, "Ich trinke Kaffee mit Zucker."),
    (SWEET, PLAIN, "Ich trinke Kaffee nicht ohne Zucker."),
    ("Trinkt keinen Kaffee", "Trinkt Kaffee", "Ich trinke keinen Kaffee."),
    ("Raucht nicht", "Raucht", "Ich rauche nicht."),
    ("Raucht", "Raucht nicht", "Ich rauche gern."),
    ("Never eats meat", "Eats meat", "I never eat meat."),
    (BERN, BASEL, "Das stimmt nicht mehr."),
    # What is wrong is that very statement, or it is somebody else's.
    (SWEET, PLAIN, "Das stimmt nicht, dass ich Kaffee ohne Zucker trinke."),
    (BERN, BASEL, "Es stimmt nicht dass ich in Basel wohne"),
    (BERN, BASEL, "Das ist falsch: Ich wohne in Basel."),
    (BERN, BASEL, "Das ist falsch, ich wohne nicht in Basel."),
    (BERN, BASEL, "Das ist falsch, Alex wohnt in Basel."),
    (BERN, BASEL, "Das ist falsch, sagt Alex, ich wohne in Basel."),
    (BERN, BASEL, "Korrigiere das bitte nicht, ich wohne in Basel."),
    (BERN, BASEL, "Korrigiere das bitte, wohne ich in Basel?"),
    (LIVED, LIVES, "That's wrong, that I live in Basel."),
    (LIVED, LIVES, "That's wrong - that I live in Basel."),
    (LIVED, LIVES, "It's not true I live in Basel."),
    (LIVED, LIVES, "Please correct that I live in Basel."),
    ("Does not like dogs", "Likes dogs", "It's not true I like dogs."),
    (BERN, BASEL, "Das stimmt nicht - dass ich in Basel wohne."),
    (BERN, BASEL, "Das ist falsch – dass ich in Basel wohne."),
    (BERN, BASEL, "Das stimmt nicht, Pebbo, dass ich in Basel wohne."),
    (BERN, BASEL, "Das ist falsch, also dass ich in Basel wohne."),
    (BERN, BASEL, "Das stimmt nicht, Pebbo – dass ich in Basel wohne."),
    (LIVED, LIVES, "It's not true, Pebbo - that I live in Basel."),
    (BERN, BASEL, "Korrigiere das ich in Basel wohne"),
    (LIVED, LIVES, "Please correct that, Alex lives in Basel now."),
    (LIVED, LIVES, "That's wrong, I live in Bern."),
    (LIVED, LIVES, "I want to live in Basel."),
    (LIVED, LIVES, "If I live in Basel, I need a boat."),
]


@pytest.mark.parametrize(("old", "new", "said"), OWN)
def test_a_fact_goes_for_what_she_plainly_says_of_herself(
    home: Home, sara: Person, old: str, new: str, said: str
) -> None:
    home.store.add_memory(sara.id, "fact", old)
    call = remember(new)
    call[1]["replaces"] = old
    assert home.phone(sara).says(said, call).endswith(changed(new))
    assert [memory.text for memory in home.store.facts(sara.id)] == [new]


@pytest.mark.parametrize("named", [True, False], ids=["the model names it", "the model does not"])
@pytest.mark.parametrize(("old", "new", "said"), IN_DOUBT)
def test_in_doubt_both_stay_even_if_the_model_names_the_old_one(
    home: Home, sara: Person, old: str, new: str, said: str, named: bool
) -> None:
    home.store.add_memory(sara.id, "fact", old)
    call = remember(new)
    if named:
        call[1]["replaces"] = old
    for _ in range(2):  # Said once more, the new fact is known and still takes nothing away.
        home.phone(sara).says(said, call)
        assert sorted(memory.text for memory in home.store.facts(sara.id)) == sorted([old, new])


@pytest.mark.parametrize(
    ("said", "old", "new", "other", "plain"),
    [
        (
            "Kaffee trinke ich jetzt ohne Zucker, aber Tee mit Zucker.",
            SWEET,
            PLAIN,
            "Trinkt Tee mit Zucker",
            True,
        ),
        (
            "I drink plain coffee now, but tea with sugar.",
            COFFEE,
            PLAIN_COFFEE,
            "Drinks tea with sugar",
            True,
        ),
        ("Alex wohnt in Bern. Ich wohne jetzt in Basel.", BERN, BASEL, "Alex wohnt in Bern", False),
        ("Ich wohne in Bern und Alex in Basel.", BERN, BASEL, "Alex wohnt in Basel", False),
        ("Ich wohne gern hier, Alex in Basel.", BERN, BASEL, "Alex wohnt in Basel", False),
        ("Ich trinke gern Kaffee, Alex ohne Zucker.", SWEET, PLAIN, "Alex trinkt Kaffee ohne Zucker", False),
        ("I live here, and Alex in Basel.", LIVED, LIVES, "Alex lives in Basel", False),
    ],
)
def test_another_fact_of_the_same_words_neither_helps_nor_hinders(
    home: Home, sara: Person, said: str, old: str, new: str, other: str, plain: bool
) -> None:
    home.store.add_memory(sara.id, "fact", old)
    call = remember(new)
    call[1]["replaces"] = old
    home.phone(sara).says(said, call, remember(other))
    facts = [memory.text for memory in home.store.facts(sara.id)]
    assert (new in facts, old in facts) == (True, not plain)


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
