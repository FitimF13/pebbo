"""A corrected fact is told apart from a repeated one, however alike the two texts are (decision 148)."""

import asyncio
from pathlib import Path
from typing import Any

import pytest
from clients import local_client
from fastapi.testclient import TestClient

from pebbo import phones
from pebbo.app import create_app
from pebbo.store import Memory, Store
from pebbo.tools import builtin_tools
from pebbo.tools.corrections import same_text, settle
from pebbo.tools.memory import SAME_FACT, memory_text, similarity
from pebbo.tools.registry import GUEST_UNKNOWN, ToolContext, ToolResult
from pebbo.voice import assistant
from pebbo.voice.session import ConversationState

UNRELATED = "Spielt Gitarre"


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "pebbo.sqlite3")


class Runner:
    """Calls ``remember`` through the registry, for one person at a time."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.state = ConversationState(store, recognizer=None)
        self.registry = builtin_tools()

    def remember(self, text: str, replaces: str = "", explicit: bool = True) -> ToolResult:
        arguments: dict[str, Any] = {"text": text, "explicit": explicit}
        if replaces:
            arguments["replaces"] = replaces
        context = ToolContext(self.store, self.state.person, self.state)
        return asyncio.run(self.registry.call("remember", arguments, context))


def texts(store: Store, person_id: int) -> list[str]:
    return sorted(m.text for m in store.facts(person_id))


def as_good_as_identical(first: str, second: str) -> bool:
    """Whether the comparison of decision 49 alone takes the two for the same fact."""
    return similarity(first, second) >= SAME_FACT


def changed(text: str) -> str:
    return f"Alles klar, geändert: {text}."


def stored(text: str) -> str:
    return f"Hab ich mir gemerkt: {text}."


def beside(text: str) -> str:
    """Stored, with the word that no stored fact was changed for it."""
    return (
        f"Hab ich mir gemerkt: {text}. Welcher bisherige Eintrag damit nicht mehr stimmt, "
        "war mir nicht klar. Geändert habe ich keinen."
    )


NAMED_CORRECTIONS = [
    # The reported case: the old fact is named exactly.
    ("Drinks coffee with sugar", "Drinks coffee without sugar", "Drinks coffee with sugar"),
    # Named as the model writes it: with a subject, a full stop or only the part that changed.
    ("Drinks coffee with sugar", "Drinks coffee without sugar", "Die Person drinks coffee with sugar."),
    ("Drinks coffee with sugar", "Drinks coffee without sugar", "coffee with sugar"),
    (
        "Möchte am Wochenende mit der Familie in die Berge fahren",
        "Möchte am Wochenende nicht mit der Familie in die Berge fahren",
        "Möchte am Wochenende mit der Familie in die Berge fahren",
    ),
    (
        "Hat keine Allergie gegen Erdnüsse und Haselnüsse",
        "Hat eine Allergie gegen Erdnüsse und Haselnüsse",
        "Hat keine Allergie gegen Erdnüsse und Haselnüsse",
    ),
    # Almost the same name.
    (
        "Tochter Anna hat am 12. Mai Geburtstag",
        "Tochter Anne hat am 12. Mai Geburtstag",
        "Tochter Anna hat am 12. Mai Geburtstag",
    ),
    (
        "Sister Marta lives in Zurich with her two children",
        "Sister Marla lives in Zurich with her two children",
        "Sister Marta lives in Zurich with her two children",
    ),
    # A day of the week, written out.
    (
        "Plays tennis on Tuesdays with her sister",
        "Plays tennis on Thursdays with her sister",
        "Plays tennis on Tuesdays with her sister",
    ),
]


@pytest.mark.parametrize(("old", "new", "replaces"), NAMED_CORRECTIONS)
def test_a_correction_that_names_the_old_fact_is_not_a_duplicate(
    store: Store, old: str, new: str, replaces: str
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", old)
    store.add_memory(alex.id, "fact", UNRELATED)
    assert as_good_as_identical(old, new)

    result = runner.remember(new, replaces=replaces)

    assert (result.outcome, result.say) == ("stored", changed(new))
    assert texts(store, alex.id) == sorted([new, UNRELATED])


CHANGED_NUMBERS = [
    ("Tochter Mia hat am 12. Mai Geburtstag", "Tochter Mia hat am 13. Mai Geburtstag"),
    ("Dentist appointment on 12 March at 9:15", "Dentist appointment on 13 March at 9:15"),
    ("Dentist appointment on 12 March at 9:15", "Dentist appointment on 12 March at 9:45"),
    ("Takes 20 mg of the medication every morning", "Takes 40 mg of the medication every morning"),
    ("Nimmt jeden Morgen 20mg des Medikaments", "Nimmt jeden Morgen 40mg des Medikaments"),
    ("Was born in Lucerne in 1984", "Was born in Lucerne in 1948"),
    ("Hat zwei Katzen und 3 Hunde zu Hause", "Hat zwei Katzen und 4 Hunde zu Hause"),
    ("Steht unter der Woche um 7 Uhr auf", "Steht unter der Woche um 7:30 Uhr auf"),
]


@pytest.mark.parametrize(("old", "new"), CHANGED_NUMBERS)
@pytest.mark.parametrize("explicit", [True, False])
def test_a_changed_number_is_never_a_duplicate(store: Store, old: str, new: str, explicit: bool) -> None:
    # Small models often leave "replaces" out, and one digit hardly changes how alike two texts are.
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", old)
    store.add_memory(alex.id, "fact", UNRELATED)
    assert as_good_as_identical(old, new)

    result = runner.remember(new, explicit=explicit)

    # Also a change heard in passing is said, so nobody loses a date without hearing of it.
    assert (result.outcome, result.say) == ("stored", changed(new))
    assert texts(store, alex.id) == sorted([new, UNRELATED])


REPETITIONS = [
    # (stored, said again, replaces)
    ("Drinks coffee with sugar", "drinks coffee, with sugar.", ""),
    ("Drinks coffee with sugar", "Drinks coffee with sugar", "Drinks coffee with sugar"),
    ("Trinkt Kaffee mit Zucker", "Die Person trinkt Kaffee mit Zucker.", "Trinkt Kaffee mit Zucker"),
    ("Wohnt an der Hauptstraße 5 in Bern", "Wohnt an der Hauptstrasse 5 in Bern", ""),
    ("Verdient 5'200 Franken im Monat bei der Arbeit", "Verdient 5200 Franken im Monat bei der Arbeit", ""),
    ("Nimmt jeden Morgen 20 mg des Medikaments", "Nimmt jeden Morgen 20mg des Medikaments", ""),
    # Another wording of the same thing, with nothing that says it was meant as a change.
    ("Trinkt gerne Kaffee mit Milch am Morgen", "Trinkt gern Kaffee mit Milch am Morgen", ""),
    ("The spare key is in the drawer of the hallway", "The spare key is in the drawers of the hallway", ""),
]


@pytest.mark.parametrize(("old", "again", "replaces"), REPETITIONS)
def test_a_repetition_stays_a_duplicate(store: Store, old: str, again: str, replaces: str) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    kept = store.add_memory(alex.id, "fact", old)
    assert as_good_as_identical(old, memory_text(again))

    result = runner.remember(again, replaces=replaces)

    assert (result.outcome, result.say) == ("known", "")
    assert store.facts(alex.id) == [kept]


UNCLEAR_REFERENCES = [
    # The model gave the new fact as the old one.
    "Drinks coffee without sugar",
    # Not the part that differs.
    "Drinks coffee",
    # Nothing that is stored.
    "Goes swimming on Fridays",
]


@pytest.mark.parametrize("replaces", UNCLEAR_REFERENCES)
@pytest.mark.parametrize("explicit", [True, False])
def test_a_reference_that_names_no_fact_replaces_none_and_loses_nothing(
    store: Store, replaces: str, explicit: bool
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    before = [
        store.add_memory(alex.id, "fact", "Drinks coffee with sugar"),
        store.add_memory(alex.id, "fact", "Drinks cocoa with sugar"),
    ]
    new = "Drinks coffee without sugar"

    result = runner.remember(new, replaces=replaces, explicit=explicit)

    # The call says that something changed. What it gave is kept, and Pebbo says that nothing else
    # was touched, also when it only heard it in passing.
    assert (result.outcome, result.say) == ("stored", beside(new))
    assert [m for m in store.facts(alex.id) if m.text != new] == before[::-1]
    assert texts(store, alex.id) == sorted([new, *(m.text for m in before)])
    # Said again in the same words, it is known.
    assert runner.remember(new, replaces=replaces, explicit=explicit).outcome == "known"
    assert len(store.facts(alex.id)) == 3


def test_a_reference_that_fits_two_facts_alike_is_not_guessed(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    before = [
        store.add_memory(alex.id, "fact", "Tochter Anna hat am 12. Mai Geburtstag"),
        store.add_memory(alex.id, "fact", "Tochter Anne hat am 12. Mai Geburtstag"),
    ]
    reference = "Tochter Ann hat am 12. Mai Geburtstag"
    assert similarity(reference, before[0].text) == similarity(reference, before[1].text)
    new = "Tochter Anni hat am 12. Mai Geburtstag"

    result = runner.remember(new, replaces=reference)

    assert (result.outcome, result.say) == ("stored", beside(new))
    assert [m for m in store.facts(alex.id) if m.text != new] == before[::-1]
    assert len(store.facts(alex.id)) == 3


EXACTLY_NAMED_BESIDE_A_SIMILAR_FACT = [
    # (the similar fact about someone else, the fact named as outdated, the new fact)
    (
        "Tochter Anna hat am 12. Mai Geburtstag",
        "Tochter Anne hat im Juni Geburtstag",
        "Tochter Anne hat am 12. Mai Geburtstag",
    ),
    (
        "The cat Greta likes to sleep in the sun",
        "The cat Grete likes to sleep in the shade",
        "The cat Grete likes to sleep in the sun",
    ),
    # The new fact has the number of the similar fact and the words of neither.
    (
        "Hat am 12. Mai einen Termin beim Zahnarzt in Bern",
        "Hat am 14. Mai einen Termin beim Hausarzt in Biel",
        "Hat am 19. Mai einen Termin beim Zahnarzt in Bern",
    ),
    # An exactly named fact is the one that goes, whatever else the new fact resembles.
    ("Drinks coffee with sugar", "Drinks cocoa with sugar", "Drinks coffee without sugar"),
]


@pytest.mark.parametrize(("similar", "old", "new"), EXACTLY_NAMED_BESIDE_A_SIMILAR_FACT)
def test_an_exactly_named_fact_is_replaced_beside_one_that_is_more_alike(
    tmp_path: Path, similar: str, old: str, new: str
) -> None:
    store = Store(tmp_path / "pebbo.sqlite3")
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    store.add_memory(sara.id, "fact", old)
    store.add_memory(alex.id, "fact", similar)
    store.add_memory(alex.id, "fact", old)
    assert as_good_as_identical(similar, new) and similarity(similar, new) > similarity(old, new)

    result = runner.remember(new, replaces=old)

    assert (result.outcome, result.say) == ("stored", changed(new))
    restarted = Store(tmp_path / "pebbo.sqlite3")
    assert texts(restarted, alex.id) == sorted([similar, new])
    assert texts(restarted, sara.id) == [old]


def test_a_new_date_is_kept_when_the_reference_fits_two_facts_alike(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    anna = "Tochter Anna hat am 12. Mai Geburtstag"
    anne = "Tochter Anne hat am 13. Mai Geburtstag"
    store.add_memory(alex.id, "fact", anna)
    store.add_memory(alex.id, "fact", anne)
    reference = "Tochter hat am Mai Geburtstag"
    assert similarity(reference, anna) == similarity(reference, anne) >= 0.6

    # One stored fact has these words and the other this number. Neither makes the new date known.
    new = "Tochter Anna hat am 13. Mai Geburtstag"
    result = runner.remember(new, replaces=reference)

    assert (result.outcome, result.say) == ("stored", beside(new))
    assert texts(store, alex.id) == [anna, new, anne]


def test_a_new_date_is_kept_when_two_facts_have_its_words_and_a_third_its_number(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    before = [
        "Hat am 12. Mai einen Termin beim Zahnarzt in Bern",
        "Hat am 19. Mai einen Termin beim Zahnarzt in Bern",
        "Hat am 26. Mai einen Termin beim Zahnarzt in Berg",
    ]
    for text in before:
        store.add_memory(alex.id, "fact", text)
    new = "Hat am 26. Mai einen Termin beim Zahnarzt in Bern"
    assert all(as_good_as_identical(text, new) for text in before)

    result = runner.remember(new)

    assert (result.outcome, result.say) == ("stored", beside(new))
    assert texts(store, alex.id) == sorted([*before, new])


def test_a_named_old_fact_goes_when_the_new_one_is_stored_already(tmp_path: Path) -> None:
    store = Store(tmp_path / "pebbo.sqlite3")
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    old, new = "Drinks coffee with sugar", "Drinks coffee without sugar"
    store.add_memory(alex.id, "fact", new)
    store.add_memory(alex.id, "fact", old)
    store.add_memory(alex.id, "fact", UNRELATED)

    result = runner.remember(new + ".", replaces=old)

    assert (result.outcome, result.say) == ("stored", changed(new))
    assert texts(Store(tmp_path / "pebbo.sqlite3"), alex.id) == sorted([new, UNRELATED])
    assert runner.remember(new, replaces=old).outcome == "known"


CHAINS = [
    # (stored, its correction, a neighbour stored beside it, the neighbour's correction)
    (
        "Trinkt Kaffee mit Zucker",
        "Trinkt Kaffee ohne Zucker",
        "Trinkt Tee ohne Zucker",
        "Trinkt Tee mit Zucker",
    ),
    ("Mag Brot mit Butter", "Mag Brot ohne Butter", "Mag Toast ohne Butter", "Mag Toast mit Butter"),
    ("Drinks coffee with sugar", "Drinks plain coffee", "Drinks tea without sugar", "Drinks tea with sugar"),
]


@pytest.mark.parametrize(("original", "second", "neighbour", "final"), CHAINS)
def test_two_named_corrections_in_a_row_each_change_their_own_fact(
    store: Store, original: str, second: str, neighbour: str, final: str
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    store.add_memory(sara.id, "fact", original)
    store.add_memory(alex.id, "fact", original)
    store.add_memory(alex.id, "fact", neighbour)

    assert runner.remember(second, replaces=original).say == changed(second)
    assert texts(store, alex.id) == sorted([second, neighbour])
    assert runner.remember(final, replaces=neighbour).say == changed(final)
    assert texts(store, alex.id) == sorted([second, final])
    assert texts(store, sara.id) == [original]


def test_a_similar_fact_about_someone_else_is_kept_beside_the_new_one(store: Store) -> None:
    # Another name and another date: nothing says that the fact about Anna was meant.
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    anna = "Tochter Anna hat am 12. Mai Geburtstag"
    anne = "Tochter Anne hat am 13. Mai Geburtstag"
    store.add_memory(alex.id, "fact", anna)
    assert as_good_as_identical(anna, anne)

    result = runner.remember(anne)

    assert (result.outcome, result.say) == ("stored", stored(anne))
    assert texts(store, alex.id) == [anna, anne]

    # A correction that names one of the two changes that one only.
    later = "Tochter Anne hat am 14. Mai Geburtstag"
    assert as_good_as_identical(later, anna) and as_good_as_identical(later, anne)
    assert runner.remember(later, replaces=anne).say == changed(later)
    assert texts(store, alex.id) == [anna, later]

    # And so does a new date for one of them, without a name for the old fact.
    newest = "Tochter Anna hat am 2. Mai Geburtstag"
    assert runner.remember(newest).say == changed(newest)
    assert texts(store, alex.id) == sorted([newest, later])


def test_a_number_that_fits_two_stored_facts_replaces_neither(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    first = "Hat am 12. Mai einen Termin beim Zahnarzt in Bern"
    second = "Hat am 19. Mai einen Termin beim Zahnarzt in Bern"
    third = "Hat am 26. Mai einen Termin beim Zahnarzt in Bern"
    store.add_memory(alex.id, "fact", first)
    store.add_memory(alex.id, "fact", second)
    assert as_good_as_identical(first, third) and as_good_as_identical(second, third)

    result = runner.remember(third)

    assert (result.outcome, result.say) == ("stored", beside(third))
    assert texts(store, alex.id) == [first, second, third]


def test_only_the_speaker_s_own_fact_is_corrected(store: Store) -> None:
    runner = Runner(store)
    alex = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    old, new = "Drinks coffee with sugar", "Drinks coffee without sugar"
    store.add_memory(alex.id, "fact", old)
    of_sara = store.add_memory(sara.id, "fact", old)
    date = store.add_memory(sara.id, "fact", "Tochter Mia hat am 12. Mai Geburtstag")

    runner.state.person = alex
    assert runner.remember(new, replaces=old).say == changed(new)
    assert texts(store, alex.id) == [new]
    assert sorted(store.facts(sara.id), key=lambda m: m.id) == [of_sara, date]

    # Alex has no such fact. Naming Sara's, or changing its number, stores a fact of Alex's own.
    moved = "Tochter Mia hat am 13. Mai Geburtstag"
    assert runner.remember(moved, replaces=date.text).say == stored(moved)
    assert texts(store, alex.id) == sorted([new, moved])
    assert sorted(store.facts(sara.id), key=lambda m: m.id) == [of_sara, date]


def test_a_guest_corrects_nothing(store: Store) -> None:
    runner = Runner(store)
    alex = store.add_person("Alex", "owner")
    old = store.add_memory(alex.id, "fact", "Tochter Mia hat am 12. Mai Geburtstag")

    result = runner.remember("Tochter Mia hat am 13. Mai Geburtstag", replaces=old.text)

    assert not result.ok and result.say == GUEST_UNKNOWN
    assert store.all_memories() == [old]


# The words are the same and so are the digits in their order. What stands between and before the
# digits is all that differs.
CHANGED_WRITING_OF_NUMBERS = [
    ("Trinkt am Tag 1.05 Liter Wasser", "Trinkt am Tag 1.5 Liter Wasser"),
    ("Nimmt 2,09 Liter Wasser mit auf die Tour", "Nimmt 2,9 Liter Wasser mit auf die Tour"),
    ("Takes 5.002 grams of the powder", "Takes 5.02 grams of the powder"),
    ("Lagert die Vorräte bei -5 Grad", "Lagert die Vorräte bei 5 Grad"),
    ("Keeps the cellar at -12 degrees", "Keeps the cellar at +12 degrees"),
    ("Kocht den Reis mit 1/2 Liter Wasser", "Kocht den Reis mit 1,2 Liter Wasser"),
    ("Uses 1/5 litre of milk for the dough", "Uses 1.5 litre of milk for the dough"),
    ("Mischt Sirup und Wasser im Verhältnis 1:2", "Mischt Sirup und Wasser im Verhältnis 1,2"),
    ("Arbeitet in der Woche 5-7 Stunden im Garten", "Arbeitet in der Woche 57 Stunden im Garten"),
    # An en dash before the digits is a minus as well.
    ("Lagert die Vorräte bei 5 Grad", "Lagert die Vorräte bei –5 Grad"),
    # Zeros in front belong to a code, a line or a postcode.
    ("Der Türcode ist 815", "Der Türcode ist 0815"),
    ("Fährt mit der Linie 21 zur Arbeit", "Fährt mit der Linie 021 zur Arbeit"),
    # A comma and a point are not the same everywhere, and a colon is no point.
    ("The roll of wire is 1,250 metres long", "The roll of wire is 1.250 metres long"),
    ("Verdünnt die Farbe im Verhältnis 1:10", "Verdünnt die Farbe im Verhältnis 1,10"),
    # Writings that may well mean the same. The newer one is kept rather than dropped.
    ("Steht unter der Woche um 07:30 Uhr auf", "Steht unter der Woche um 7.30 Uhr auf"),
    ("Nimmt 2,5 Liter Wasser mit auf die Tour", "Nimmt 2.5 Liter Wasser mit auf die Tour"),
    ("Hat am 05. Mai einen Termin beim Zahnarzt", "Hat am 5. Mai einen Termin beim Zahnarzt"),
]


@pytest.mark.parametrize(("old", "new"), CHANGED_WRITING_OF_NUMBERS)
@pytest.mark.parametrize("named", [True, False])
def test_a_sign_a_fraction_or_a_decimal_place_is_a_changed_number(
    store: Store, old: str, new: str, named: bool
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", old)
    store.add_memory(alex.id, "fact", UNRELATED)
    assert as_good_as_identical(old, new)

    result = runner.remember(new, replaces=old if named else "")

    assert (result.outcome, result.say) == ("stored", changed(new))
    assert texts(store, alex.id) == sorted([new, UNRELATED])
    # Said again with the old fact still named, it is known. The new fact is not removed.
    assert runner.remember(new, replaces=old).outcome == "known"
    assert texts(store, alex.id) == sorted([new, UNRELATED])


CHANGED_SIGNS = [
    ("Blood group is A+", "Blood group is A-"),
    ("Hat einen Rabatt von 5 % im Laden", "Hat einen Rabatt von 5 ‰ im Laden"),
    ("Schläft unter der Woche < 6 Stunden", "Schläft unter der Woche > 6 Stunden"),
    ("Pays 5 € for the bus ticket", "Pays 5 $ for the bus ticket"),
]


@pytest.mark.parametrize(("old", "new"), CHANGED_SIGNS)
def test_another_sign_beside_the_same_words_is_a_change_when_the_old_fact_is_named(
    store: Store, old: str, new: str
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    kept = store.add_memory(alex.id, "fact", old)
    assert as_good_as_identical(old, new)

    # Like other words, a sign alone is no change as long as nothing says which fact was meant.
    assert runner.remember(new).outcome == "known"
    assert store.facts(alex.id) == [kept]

    assert runner.remember(new, replaces=old).say == changed(new)
    assert texts(store, alex.id) == [new]


def test_a_very_long_number_is_compared_as_it_is_written(store: Store) -> None:
    # Nothing is converted: a number of any length costs no more than reading it.
    digits = "9" * 5_000
    assert same_text(f"Code {digits}", f"code {digits}.")
    assert not same_text(f"Code {digits}", f"Code {digits}0")
    assert not same_text(f"Code 0{digits}", f"Code {digits}")

    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", f"Der Code ist {digits}1")

    result = runner.remember(f"Der Code ist {digits}2")

    assert result.outcome == "stored" and len(store.facts(alex.id)) == 1


def test_a_number_changes_nothing_when_the_reference_fits_two_facts_alike(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    anna = "Tochter Anna hat am 12. Mai Geburtstag"
    anne = "Tochter Anne hat am 12. Mai Geburtstag"
    store.add_memory(alex.id, "fact", anna)
    store.add_memory(alex.id, "fact", anne)
    reference = "Tochter Ann hat am 12. Mai Geburtstag"
    assert similarity(reference, anna) == similarity(reference, anne)

    # Without the reference this would be a new date for Anna. With it, either daughter may be meant.
    new = "Tochter Anna hat am 13. Mai Geburtstag"
    result = runner.remember(new, replaces=reference)

    assert (result.outcome, result.say) == ("stored", beside(new))
    assert texts(store, alex.id) == [anna, new, anne]


@pytest.mark.parametrize(
    ("old", "new", "replaces"),
    [
        ("Drinks coffee with sugar", "Drinks coffee without sugar", "Drinks coffee with sugar"),
        ("Tochter Mia hat am 12. Mai Geburtstag", "Tochter Mia hat am 13. Mai Geburtstag", ""),
        ("Trinkt Kaffee mit Zucker", "Trinkt Kaffee ohne Zucker", "Trinkt Kaffee mit Zucker"),
        ("Trinkt Kaffee mit Zucker", "Trinkt Kaffee ohne Zucker", ""),
    ],
)
def test_a_fact_that_is_stored_twice_leaves_no_old_text(
    tmp_path: Path, old: str, new: str, replaces: str
) -> None:
    # The control centre stores what it is given. The same text twice is no doubt about what is
    # meant, and after "geändert" none of its entries may come back in a later conversation.
    store = Store(tmp_path / "pebbo.sqlite3")
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    store.add_memory(sara.id, "fact", old)
    store.add_memory(alex.id, "fact", old)
    store.add_memory(alex.id, "fact", UNRELATED)
    store.add_memory(alex.id, "fact", old.lower() + ".")
    store.add_memory(alex.id, "fact", old)

    result = runner.remember(new, replaces=replaces)

    assert (result.outcome, result.say) == ("stored", changed(new))
    restarted = Store(tmp_path / "pebbo.sqlite3")
    assert texts(restarted, alex.id) == sorted([new, UNRELATED])
    assert texts(restarted, sara.id) == [old]


def test_a_less_alike_fact_is_not_replaced_either_when_the_reference_fits_two(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    anna, anne = "Tochter Anna mag Pferde", "Tochter Anne mag Pferde"
    store.add_memory(alex.id, "fact", anna)
    store.add_memory(alex.id, "fact", anne)
    reference = "Tochter Ann mag Pferde"
    assert similarity(reference, anna) == similarity(reference, anne)

    new = "Tochter Ann reitet lieber auf einem Esel"
    assert not as_good_as_identical(anna, new) and not as_good_as_identical(anne, new)
    result = runner.remember(new, replaces=reference)

    assert (result.outcome, result.say) == ("stored", beside(new))
    assert texts(store, alex.id) == sorted([anna, anne, new])


SAME_TEXTS = [
    ("Drinks coffee with sugar", "drinks coffee, with sugar."),
    ("(Mag) Tee!", "mag tee"),
    ("Schreibt gern E-Mails", "Schreibt gern E Mails"),
    ("Wohnt an der Hauptstraße 5", "Wohnt an der Hauptstrasse 5"),
    ("Um 07:30 Uhr", "um 07:30 uhr."),
    ("Verdient 5'200 Franken", "Verdient 5200 Franken"),
    ("Verdient 5’200 Franken", "Verdient 5200 Franken"),
    ("Nimmt 20 mg", "Nimmt 20mg"),
    ("Arbeitet 5–7 Stunden", "Arbeitet 5-7 Stunden"),
    ("Lagert bei −5 Grad", "Lagert bei -5 Grad"),
    ("Lagert bei –5 Grad", "Lagert bei -5 Grad"),
]
OTHER_TEXTS = [
    ("Hat 2 Katzen", "Hat 3 Katzen"),
    ("Hat 2 Katzen und 3 Hunde", "Hat 3 Katzen und 2 Hunde"),
    ("Um 7 Uhr", "Um 7:30 Uhr"),
    ("Wohnt in Zimmer 12", "Wohnt in Zimmer 1 2"),
    ("Kostet 5'20 Franken", "Kostet 520 Franken"),
    ("Misst 5 m²", "Misst 5 m³"),
    ("Tochter Anna", "Tochter Anne"),
    ("Anna mag Tom", "Tom mag Anna"),
    # Digits after a separator keep their zeros, and a separator its meaning.
    ("Trinkt 1.05 Liter", "Trinkt 1.5 Liter"),
    ("Trinkt 2,09 Liter", "Trinkt 2,9 Liter"),
    ("Nimmt 5.002 Gramm", "Nimmt 5.02 Gramm"),
    ("Nimmt 1/2 Liter", "Nimmt 1,2 Liter"),
    ("Mischt 1:2", "Mischt 1,2"),
    ("Arbeitet 5-7 Stunden", "Arbeitet 57 Stunden"),
    ("Arbeitet 5–7 Stunden", "Arbeitet 5,7 Stunden"),
    ("Lagert bei -5 Grad", "Lagert bei 5 Grad"),
    ("Lagert bei -12 Grad", "Lagert bei +12 Grad"),
    ("Fährt mit der Linie 010", "Fährt mit der Linie 011"),
    # Writings that may or may not mean the same are taken for different, so the newer one is kept.
    ("Kommt am 12.05. zurück", "Kommt am 12.5. zurück"),
    ("Zahlt 1.000 Franken", "Zahlt 1000 Franken"),
    ("Lagert bei +5 Grad", "Lagert bei 5 Grad"),
    ("Um 07:30 Uhr", "um 7:30 Uhr"),
    ("Um 7:30 Uhr", "um 7.30 Uhr"),
    ("Mischt 1:10", "Mischt 1,10"),
    ("Am 05. Mai um 07 Uhr", "am 5. Mai um 7 Uhr"),
    ("Nimmt 2,5 Liter mit", "Nimmt 2.5 Liter mit"),
    ("Misst 1,250 Meter", "Misst 1.250 Meter"),
    ("Misst 1,250 Meter", "Misst 1250 Meter"),
    ("Der Code ist 815", "Der Code ist 0815"),
    ("Lagert bei –5 Grad", "Lagert bei 5 Grad"),
    # Signs that are not part of a sentence's punctuation.
    ("Blutgruppe A+", "Blutgruppe A-"),
    ("Rabatt von 5 %", "Rabatt von 5 ‰"),
    ("Schläft < 6 Stunden", "Schläft > 6 Stunden"),
    ("Zahlt 5 €", "Zahlt 5 $"),
]


@pytest.mark.parametrize(("first", "second"), SAME_TEXTS)
def test_writing_alone_makes_no_difference(first: str, second: str) -> None:
    assert same_text(first, second) and same_text(second, first)


@pytest.mark.parametrize(("first", "second"), OTHER_TEXTS)
def test_other_words_and_numbers_do(first: str, second: str) -> None:
    assert not same_text(first, second) and not same_text(second, first)


def fact(number: int, text: str) -> Memory:
    return Memory(number, 1, "fact", text, "said", 0.0)


def test_settling_names_what_is_corrected_or_that_nothing_is() -> None:
    known, kept = (True, None, False), (False, None, False)
    unclear = (False, None, True)

    def corrects(memory: Memory) -> tuple[bool, Memory, bool]:
        return (False, memory, False)

    sugar = fact(1, "Drinks coffee with sugar")
    new = "Drinks coffee without sugar"

    assert settle(new, [sugar]) == known
    assert settle(new, [sugar], named=[sugar], old="coffee with sugar") == corrects(sugar)
    # The reference must hold what the correction changes, and nothing of the new fact. A reference
    # that does not is still the word that something changed, so the new fact is not known.
    assert settle(new, [sugar], named=[sugar], old="Drinks coffee") == unclear
    assert settle(new, [sugar], named=[sugar], old=new) == unclear
    assert settle(new, [sugar], old="Goes swimming") == unclear
    # A fact that is stored in the very same words is known. A named old fact goes all the same.
    twice = fact(2, "drinks coffee without sugar")
    assert settle(new, [sugar, twice]) == known
    assert settle(new, [sugar, twice], named=[twice], old=sugar.text) == known
    assert settle(new, [sugar, twice], named=[sugar], old=sugar.text) == (True, sugar, False)

    # A named fact need not be among the facts that are as alike as a repetition.
    cocoa = fact(8, "Drinks cocoa with sugar")
    assert settle(new, [sugar], named=[cocoa], old=cocoa.text) == corrects(cocoa)
    assert settle(new, [sugar], named=[cocoa], old="cocoa") == unclear
    # It must share something with the new fact, as for facts that are less alike (decision 51).
    guitar = fact(9, "Spielt Gitarre")
    assert settle(new, [sugar], named=[guitar], old=guitar.text) == unclear

    # The same words in another order tell nothing apart. Only the exact old fact names it then.
    bern = fact(3, "Fährt montags nach Bern und dienstags nach Basel")
    swapped = "Fährt dienstags nach Bern und montags nach Basel"
    assert settle(swapped, [bern], named=[bern], old="montags nach Bern") == unclear
    assert settle(swapped, [bern], named=[bern], old=bern.text + ".") == corrects(bern)

    # Numbers: one fact with the same words is corrected, two are not, and other words neither.
    cats = fact(4, "Hat 2 Katzen")
    assert settle("Hat 3 Katzen", [cats]) == corrects(cats)
    assert settle("Hat 3 Katzen", [cats, fact(5, "Hat 4 Katzen")]) == unclear
    assert settle("Hat 3 Kater", [cats]) == kept
    # A stored fact with these numbers makes the new one known, unless another has its words.
    assert settle("Hat 3 Kater", [cats, fact(6, "Hat 3 Katern")]) == known
    assert settle("Hat 3 Katzen", [cats, fact(6, "Hat 3 Katzern")]) == corrects(cats)
    assert settle("Hat 3 Katzen", [cats, fact(5, "Hat 4 Katzen"), fact(6, "Hat 3 Katzern")]) == unclear
    # A reference decides what a changed number belongs to: this fact, or nothing that is known.
    dogs = fact(7, "Hat 2 Hunde")
    assert settle("Hat 3 Katzen", [cats], named=[cats], old="Hat 3 Katzen") == corrects(cats)
    assert settle("Hat 3 Katzen", [cats], named=[dogs], old="Hunde") == unclear
    assert settle("Hat 3 Katzen", [cats], named=[cats, dogs], old="Hat 2") == unclear
    # The same text twice is one fact. Its newest entry stands for it.
    again = fact(10, "hat 2 katzen.")
    assert settle("Hat 3 Katzen", [again, cats]) == corrects(again)


class FakeModel:
    """Stands in for the language model: the answer and the action agent's decision."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.actions: list[list[tuple[str, dict[str, Any]]]] = []
        self.prompts: list[str] = []

        def complete(_base_url: str, _model: str, messages: list[dict[str, Any]]) -> str:
            self.prompts.append("\n".join(str(message["content"]) for message in messages))
            return "[neutral] Gut."

        def choose_actions(*_arguments: Any, **_options: Any) -> list[tuple[str, dict[str, Any]]]:
            return self.actions.pop(0) if self.actions else []

        monkeypatch.setattr("pebbo.chat.complete", complete)
        monkeypatch.setattr(assistant, "choose_actions", choose_actions)

    def says(self, text: str, replaces: str = "") -> None:
        arguments = {"text": text, "explicit": True, "replaces": replaces}
        self.actions.append([("remember", arguments)])


def paired(client: TestClient, person_id: int) -> dict[str, str]:
    pairing = client.post("/api/control/phones/pairings", json={"person_id": person_id}).json()
    reply = client.post("/api/app/pair", json={"code": pairing["code"], "name": "Testhandy"})
    assert reply.status_code == 200, reply.text
    return {"Authorization": f"Bearer {reply.json()['token']}"}


@pytest.mark.parametrize(
    ("old", "new", "question"),
    [
        ("Drinks coffee with sugar", "Drinks coffee without sugar", "How do I drink my coffee?"),
        (
            "Tochter Mia hat am 12. Mai Geburtstag",
            "Tochter Mia hat am 13. Mai Geburtstag",
            "Wann hat Mia Geburtstag?",
        ),
    ],
)
def test_a_correction_in_the_app_chat_survives_a_restart_and_leaves_no_old_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, old: str, new: str, question: str
) -> None:
    monkeypatch.setenv("PEBBO_HOST", "0.0.0.0")  # noqa: S104 - only read, nothing binds
    monkeypatch.delenv("PEBBO_APP_ADDRESS", raising=False)
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])
    model = FakeModel(monkeypatch)
    database = tmp_path / "pebbo.sqlite3"
    store = Store(database)
    alex = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    store.add_memory(alex.id, "fact", old)
    store.add_memory(alex.id, "fact", UNRELATED)
    store.add_memory(sara.id, "fact", old)
    client = local_client(create_app(store=store))
    phone_of_alex, phone_of_sara = paired(client, alex.id), paired(client, sara.id)

    # Sara's phone names the fact in the words Alex's has. Only her own is corrected.
    model.says(new, replaces=old)
    reply = client.post("/api/app/chat", json={"text": "Das stimmt nicht mehr"}, headers=phone_of_sara)
    assert reply.status_code == 200 and reply.json()["actions"] == [changed(new)]
    assert texts(store, alex.id) == sorted([old, UNRELATED]) and texts(store, sara.id) == [new]

    model.says(new, replaces=old)
    reply = client.post("/api/app/chat", json={"text": "Das stimmt nicht mehr"}, headers=phone_of_alex)
    assert reply.status_code == 200 and reply.json()["actions"] == [changed(new)]
    # Said again, it is known and nothing is announced.
    model.says(new, replaces=old)
    again = client.post("/api/app/chat", json={"text": "Das stimmt nicht mehr"}, headers=phone_of_alex)
    assert again.json()["actions"] == []

    restarted = Store(database)
    assert texts(restarted, alex.id) == sorted([new, UNRELATED])
    assert texts(restarted, sara.id) == [new]
    client = local_client(create_app(store=restarted))
    model.prompts.clear()
    client.post("/api/app/chat", json={"text": question}, headers=phone_of_alex)
    assert new in model.prompts[0] and old not in model.prompts[0]
