"""A corrected fact is told apart from a repeated one, however alike the two texts are (decision 148)."""

import asyncio
from pathlib import Path
from typing import Any

import pytest
from clients import local_client
from fastapi.testclient import TestClient
from number_reuse import give_numbers_again

from pebbo import phones
from pebbo.app import create_app
from pebbo.store import Memory, MemoryChanged, Store
from pebbo.tools import builtin_tools
from pebbo.tools.corrections import only_numbers_differ, same_text
from pebbo.tools.memory import ALMOST_SAME, Settled, memory_text, same_fact, settle, similarity
from pebbo.tools.registry import GUEST_UNKNOWN, Consent, ToolContext, ToolResult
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
        return self.call("remember", **arguments)

    def call(self, tool: str, said: str | None = None, **arguments: Any) -> ToolResult:
        context = ToolContext(self.store, self.state.person, self.state, utterance=said or "")
        return asyncio.run(self.registry.call(tool, arguments, context))

    def created(self) -> list[Memory]:
        """What the conversation stored and did not remove again, oldest first."""
        standing: list[Memory] = []
        for change in self.state.memory_changes:
            standing = [memory for memory in standing if memory not in (change.removed, change.stored)]
            standing += [change.stored] if change.stored is not None else []
        return standing


class Decision:
    """One decision of the action agent. Its calls build on the facts as they stood when it was
    made, and on what the conversation changed itself since (decision 160)."""

    def __init__(self, runner: Runner, said: str = "") -> None:
        assert runner.state.person is not None
        self.registry = runner.registry
        self.context = ToolContext(
            runner.store, runner.state.person, runner.state, origin="voice", utterance=said
        )
        self.context.facts_at_decision = runner.store.facts(runner.state.person.id)

    def remember(self, text: str, replaces: str = "", explicit: bool = True) -> ToolResult:
        arguments: dict[str, Any] = {"text": text, "explicit": explicit}
        if replaces:
            arguments["replaces"] = replaces
        return asyncio.run(self.registry.call("remember", arguments, self.context))

    def forget(self, what: str) -> ToolResult:
        return asyncio.run(self.registry.call("forget", {"what": what}, self.context))


def agree_to_forget(runner: Runner, fact: str) -> ToolResult:
    """Say yes after Pebbo has asked to its end whether to forget this fact, in a sentence of its own."""

    async def given(_action: str) -> Consent:
        return "given"

    person, state = runner.state.person, runner.state
    assert person is not None and [m.text for m in runner.store.facts(person.id)].count(fact) == 1
    state.routines.heard()
    state.by_phone = True  # Nobody else can be speaking.
    context = ToolContext(runner.store, person, state, utterance="Ja, vergiss den Eintrag", consent=given)
    return asyncio.run(runner.registry.call("forget", {"what": fact}, context))


def asked(fact: str) -> str:
    return f"Soll ich «{fact}» vergessen?"


def texts(store: Store, person_id: int) -> list[str]:
    return sorted(m.text for m in store.facts(person_id))


def almost_same(first: str, second: str) -> bool:
    """Whether the two are as alike as a typing error leaves them (decision 148)."""
    return similarity(first, second) >= ALMOST_SAME


def changed(text: str, unnamed: str = "") -> str:
    """A change, with the fact that went for it if nobody had named that one (issue 139)."""
    return f"Alles klar, geändert: {text}." + (f" Dafür habe ich «{unnamed}» gelöscht." if unnamed else "")


def stored(text: str) -> str:
    return f"Hab ich mir gemerkt: {text}."


def beside(text: str) -> str:
    """Stored, with the word that no stored fact was changed for it."""
    return f"Hab ich mir gemerkt: {text}. Dafür habe ich keinen bisherigen Eintrag geändert."


NAMED_CORRECTIONS = [
    # The reported case: the old fact is named exactly.
    ("Drinks coffee with sugar", "Drinks coffee without sugar", "Drinks coffee with sugar"),
    # Named as the model writes it: with a subject, a full stop, other case or wider spaces.
    ("Drinks coffee with sugar", "Drinks coffee without sugar", "Die Person drinks coffee with sugar."),
    ("Drinks coffee with sugar", "Drinks coffee without sugar", "DRINKS  coffee with sugar"),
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
    assert almost_same(old, new)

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
    assert almost_same(old, new)

    result = runner.remember(new, explicit=explicit)

    # Also a change heard in passing is said, so nobody loses a date without hearing of it.
    assert (result.outcome, result.say) == ("stored", changed(new, old))
    assert texts(store, alex.id) == sorted([new, UNRELATED])


REPETITIONS = [
    # (stored, said again, replaces)
    ("Drinks coffee with sugar", "drinks  coffee with sugar.", ""),
    ("Drinks coffee with sugar", "Drinks coffee with sugar", "Drinks coffee with sugar"),
    ("Trinkt Kaffee mit Zucker", "Die Person trinkt Kaffee mit Zucker.", "Trinkt Kaffee mit Zucker"),
    ("Wohnt an der Hauptstraße 5 in Bern", "Wohnt an der Hauptstrasse 5 in Bern", ""),
]


@pytest.mark.parametrize(("old", "again", "replaces"), REPETITIONS)
def test_a_repetition_stays_a_duplicate(store: Store, old: str, again: str, replaces: str) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    kept = store.add_memory(alex.id, "fact", old)
    assert almost_same(old, memory_text(again))

    result = runner.remember(again, replaces=replaces)

    assert (result.outcome, result.say) == ("known", "")
    assert store.facts(alex.id) == [kept]


ALMOST_THE_SAME = [
    # Without words of any language, a changed meaning looks like a typing error or another ending.
    (
        "Trinkt am Morgen vor der Arbeit Kaffee mit Zucker",
        "Trinkt am Morgen vor der Arbeit Kaffee ohne Zucker",
    ),
    ("Drinks tea without sugar", "Drinks tea with sugar"),
    ("Tochter Anna mag Pferde", "Tochter Anne mag Pferde"),
    ("Sister Anna lives in Bern", "Sister Anne lives in Bern"),
    # Another name and another date.
    ("Tochter Anna hat am 12. Mai Geburtstag", "Tochter Anne hat am 13. Mai Geburtstag"),
    # Typing errors, endings and characters. They cost a second entry.
    ("Wohnt in Winterthur nahe am Bahnhof", "Wohnt in Wintertur nahe am Bahnhof"),
    ("Works at the library in Bern", "Works at the libary in Bern"),
    ("Trinkt gerne Kaffee mit Milch am Morgen", "Trinkt gern Kaffee mit Milch am Morgen"),
    ("The spare key is in the drawer of the hallway", "The spare key is in the drawers of the hallway"),
    ("Nimmt jeden Morgen 20 mg des Medikaments", "Nimmt jeden Morgen 20mg des Medikaments"),
    ("Drinks coffee with sugar", "Drinks coffee, with sugar"),
]


@pytest.mark.parametrize(("old", "new"), ALMOST_THE_SAME)
@pytest.mark.parametrize("explicit", [True, False])
def test_a_fact_that_is_almost_a_stored_one_is_kept_beside_it(
    tmp_path: Path, old: str, new: str, explicit: bool
) -> None:
    store = Store(tmp_path / "pebbo.sqlite3")
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    store.add_memory(sara.id, "fact", old)
    kept = store.add_memory(alex.id, "fact", old)
    assert almost_same(old, new)

    result = runner.remember(new, explicit=explicit)

    # Nobody asked for a change in passing, and both facts are kept. A remark after every such
    # sentence would only disturb.
    assert (result.outcome, result.say) == ("stored", beside(new) if explicit else "")
    assert [m for m in store.facts(alex.id) if m.text != new] == [kept]
    # Said again, either of them is known. There is one more entry, however often it is said.
    for again in (new, old, new):
        repeated = runner.remember(again, explicit=explicit)
        assert (repeated.outcome, repeated.say) == ("known", "")
    restarted = Store(tmp_path / "pebbo.sqlite3")
    assert texts(restarted, alex.id) == sorted([old, new])
    assert texts(restarted, sara.id) == [old]


@pytest.mark.parametrize(
    ("before", "new"),
    [
        (["Tochter Anna mag Pferde", "Tochter Anne mag Pferde"], "Tochter Anni mag Pferde"),
        (["Sister Anna lives in Bern", "Sister Anne lives in Bern"], "Sister Anni lives in Bern"),
        # The coffee alone would be replaced as a variant (decision 51). The tea is closer.
        (["Drinks coffee without sugar", "Drinks tea with sugar"], "Drinks tea without sugar"),
    ],
)
def test_a_fact_that_is_almost_one_of_several_replaces_none(
    store: Store, before: list[str], new: str
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    for text in before:
        store.add_memory(alex.id, "fact", text)

    result = runner.remember(new)

    assert (result.outcome, result.say) == ("stored", beside(new))
    assert texts(store, alex.id) == sorted([*before, new])


@pytest.mark.parametrize(
    ("standing", "forgotten", "new", "still_there"),
    [
        ("Drinks coffee without sugar", "Drinks tea with sugar", "Drinks tea without sugar", False),
        ("Tochter Lena mag Pferde", "Tochter Anna mag Pferde", "Tochter Anne mag Pferde", True),
        # Less alike than the one that stands, but with these very words and another number.
        ("Holt 12 Bier", "Holt 6 Eier", "Holt 12 Eier", True),
        ("Buys 12 kegs", "Buys 6 eggs", "Buys 12 eggs", False),
    ],
)
def test_a_fact_that_is_almost_a_forgotten_one_replaces_no_other(
    store: Store, standing: str, forgotten: str, new: str, still_there: bool
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", standing)
    store.add_memory(alex.id, "fact", forgotten)
    assert almost_same(forgotten, new) or only_numbers_differ(forgotten, new)
    assert 0.8 <= similarity(standing, new) < ALMOST_SAME

    decision = Decision(runner, f"Vergiss «{forgotten}»")
    assert decision.forget(forgotten).outcome == "deleted"
    # The new fact is about the one that was just forgotten (decision 160).
    result = decision.remember(new)

    # With another name in the one that stands, Pebbo says that it is still there.
    say = beside(new) if still_there else stored(new)
    assert (result.outcome, result.say) == ("stored", say)
    assert texts(store, alex.id) == sorted([standing, new])


UNCLEAR_REFERENCES = [
    # The model gave the new fact as the old one.
    "Drinks coffee without sugar",
    # A part of the stored fact, with or without what changed. Other facts may hold it too.
    "Drinks coffee",
    "coffee with sugar",
    # Nothing that is stored.
    "Goes swimming on Fridays",
    # More than the stored fact says: it may be about something else.
    "Drinks hot coffee with sugar",
    # Another character than the stored fact has.
    "Drinks coffee, with sugar",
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
    assert almost_same(similar, new) and similarity(similar, new) > similarity(old, new)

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
    assert all(almost_same(text, new) for text in before)

    result = runner.remember(new)

    assert (result.outcome, result.say) == ("stored", beside(new))
    assert texts(store, alex.id) == sorted([*before, new])


@pytest.mark.parametrize("replaces", ["", "Drinks coffee", "Drinks coffee without sugar", UNRELATED])
def test_a_fact_that_is_stored_already_is_known_unless_the_old_one_is_named(
    store: Store, replaces: str
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    old, new = "Drinks coffee with sugar", "Drinks coffee without sugar"
    before = [store.add_memory(alex.id, "fact", text) for text in (new, old, UNRELATED)]

    result = runner.remember(new + ".", replaces=replaces)

    # Nothing is stored, so nothing is said to have changed either.
    assert (result.outcome, result.say) == ("known", "")
    assert store.facts(alex.id) == before[::-1]


def test_a_correction_that_is_repeated_leaves_the_neighbour_alone(tmp_path: Path) -> None:
    store = Store(tmp_path / "pebbo.sqlite3")
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    may_12 = "Hat am 12. Mai einen Termin beim Zahnarzt"
    may_13 = "Hat am 13. Mai einen Termin beim Zahnarzt"
    june_13 = "Hat am 13. Juni einen Termin beim Zahnarzt"
    store.add_memory(alex.id, "fact", may_12)
    store.add_memory(alex.id, "fact", may_13)

    assert runner.remember(june_13, replaces=may_12).say == changed(june_13)
    assert texts(store, alex.id) == sorted([may_13, june_13])

    # The same call once more, after a restart: its words for the old fact now fit the 13th of May
    # best, which they never meant.
    runner = Runner(Store(tmp_path / "pebbo.sqlite3"))
    runner.state.person = alex
    assert runner.remember(june_13, replaces=may_12).outcome == "known"
    assert texts(runner.store, alex.id) == sorted([may_13, june_13])

    # Another screen changed the new fact meanwhile. The outdated words still name nothing.
    edited = "Hat am 20. Juni einen Termin beim Zahnarzt"
    runner.store.update_memory(next(m.id for m in runner.store.facts(alex.id) if m.text == june_13), edited)
    result = runner.remember(june_13, replaces=may_12)
    assert (result.outcome, result.say) == ("stored", beside(june_13))
    assert texts(runner.store, alex.id) == sorted([may_13, edited, june_13])


@pytest.mark.parametrize(
    ("old", "new", "outdated"),
    [
        # A variant that decision 51 would replace. But the words given for the old fact are the text
        # of none, so no rule replaces anything.
        ("Trinkt Tee ohne Zucker", "Trinkt Tee mit Zucker", "Trinkt Kaffee ohne Zucker"),
        ("Drinks tea in the morning", "Drinks tea in the evening", "Drinks cocoa in the morning"),
    ],
)
def test_outdated_words_for_the_old_fact_replace_no_less_alike_fact(
    store: Store, old: str, new: str, outdated: str
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    kept = store.add_memory(alex.id, "fact", old)
    assert 0.8 <= similarity(old, new) < ALMOST_SAME and similarity(old, outdated) >= 0.6

    result = runner.remember(new, replaces=outdated)

    assert (result.outcome, result.say) == ("stored", beside(new))
    assert kept in store.facts(alex.id) and len(store.facts(alex.id)) == 2


def test_a_quite_different_fact_replaces_the_one_named_in_its_own_words_only(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    old, new = "Fährt jeden Morgen mit dem Velo zur Arbeit", "Nimmt jetzt den Bus zur Arbeit"
    kept = store.add_memory(alex.id, "fact", old)
    assert similarity(old, new) < 0.8

    # Words that only resemble the stored fact leave it, and the answer says so.
    result = runner.remember(new, replaces="Fährt mit dem Velo zur Arbeit")
    assert (result.outcome, result.say) == ("stored", beside(new))
    assert store.facts(alex.id)[1:] == [kept]

    later = "Nimmt jetzt das Tram zur Arbeit"
    assert runner.remember(later, replaces=old).say == changed(later)
    assert texts(store, alex.id) == sorted([new, later])


def test_a_named_fact_older_than_the_newest_two_hundred_is_replaced(tmp_path: Path) -> None:
    store = Store(tmp_path / "pebbo.sqlite3")
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    old, new = "Der Schlüssel liegt am Ort 12", "Der Schlüssel liegt am Ort 13"
    store.add_memory(alex.id, "fact", old)
    others = [f"Im Garten steht der Apfelbaum mit der Nummer {number}" for number in range(100, 304)]
    for text in others:
        store.add_memory(alex.id, "fact", text)
    store.add_memory(alex.id, "fact", old)

    result = runner.remember(new, replaces=old)

    assert (result.outcome, result.say) == ("stored", changed(new))
    kept = [m.text for m in Store(tmp_path / "pebbo.sqlite3").all_memories() if m.person_id == alex.id]
    assert sorted(kept) == sorted([*others, new])


def blocked(store: Store, event: str, condition: str = "") -> None:
    """Let the database refuse what the tool is about to write."""
    store._db.execute(
        f"CREATE TEMP TRIGGER refuse BEFORE {event} ON memories {condition} "
        "BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END"
    )


@pytest.mark.parametrize("failing", ["the new fact", "the second entry of the old fact"])
def test_a_correction_that_cannot_be_written_changes_nothing(tmp_path: Path, failing: str) -> None:
    store = Store(tmp_path / "pebbo.sqlite3")
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    old, new = "Tochter Mia hat am 12. Mai Geburtstag", "Tochter Mia hat am 13. Mai Geburtstag"
    first = store.add_memory(alex.id, "fact", old)
    store.add_memory(alex.id, "fact", UNRELATED)
    store.add_memory(alex.id, "fact", old)
    before = store.all_memories()
    if failing == "the new fact":
        blocked(store, "INSERT")
    else:
        blocked(store, "DELETE", f"WHEN OLD.id = {first.id}")

    result = runner.remember(new, replaces=old)

    # The old date is not lost for a new one that was never stored.
    assert not result.ok and result.outcome != "stored"
    assert store.all_memories() == before
    restarted = Store(tmp_path / "pebbo.sqlite3").all_memories()
    assert [(m.id, m.person_id, m.text) for m in restarted] == [(m.id, m.person_id, m.text) for m in before]
    assert runner.created() == [] and all(not sentence.memories for sentence in runner.state.sentences)


def test_a_fact_that_another_screen_just_changed_is_not_replaced(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    old, new = "Tochter Mia hat am 12. Mai Geburtstag", "Tochter Mia hat am 13. Mai Geburtstag"
    edited = "Tochter Mia hat am 21. Mai Geburtstag"
    stored_fact = store.add_memory(alex.id, "fact", old)
    read = store.facts

    def facts_then_edit(person_id: int | None, *arguments: Any, **options: Any) -> list[Memory]:
        # The control centre saves its edit right after the tool read the facts.
        found = read(person_id, *arguments, **options)
        store.update_memory(stored_fact.id, edited)
        return found

    monkeypatch.setattr(store, "facts", facts_then_edit)
    result = runner.remember(new, replaces=old)
    monkeypatch.undo()

    # Nothing is written and nothing is confirmed (decision 160).
    assert (result.ok, result.outcome, result.say) == (False, "changed", "")
    assert texts(store, alex.id) == [edited]


def test_the_store_replaces_all_or_nothing_and_only_what_was_read(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    of_alex = store.add_memory(alex.id, "fact", "Mag Tee")
    of_sara = store.add_memory(sara.id, "fact", "Mag Tee")
    before = store.all_memories()

    # Another person's fact, a fact that was edited, and a fact that is gone are all refused whole.
    for old in (
        [of_alex, of_sara],
        [of_alex, Memory(of_alex.id, alex.id, "fact", "Mag Kaffee", "said", 0.0)],
    ):
        with pytest.raises(MemoryChanged):
            store.add_memory(alex.id, "fact", "Mag Kakao", replaces=old[0], duplicates=old[1:])
        assert store.all_memories() == before
    with pytest.raises(ValueError, match="needs text"):
        store.add_memory(alex.id, "fact", "  ", replaces=of_alex)
    assert store.all_memories() == before

    new = store.add_memory(alex.id, "fact", "Mag  Kakao", source="learned", replaces=of_alex)
    assert (new.text, new.source, new.person_id) == ("Mag Kakao", "learned", alex.id)
    assert store.facts(alex.id) == [new] and store.facts(sara.id) == [of_sara]
    with pytest.raises(MemoryChanged):
        store.add_memory(alex.id, "fact", "Mag Milch", replaces=of_alex)


def test_forgetting_the_last_fact_after_a_correction_spares_what_came_later(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    runner.remember("Mag Tee")
    runner.remember("Tochter Mia hat am 12. Mai Geburtstag")
    assert runner.remember("Tochter Mia hat am 13. Mai Geburtstag").outcome == "stored"
    # The number of the replaced fact is not kept: the database may give it to the next fact.
    created = runner.created()
    assert len(created) == 2 and sorted(created, key=lambda m: m.id) == store.facts(alex.id)[::-1]

    assert runner.call("forget", "Vergiss das", what="zuletzt").outcome == "asked"
    assert agree_to_forget(runner, "Tochter Mia hat am 13. Mai Geburtstag").outcome == "deleted"
    later = store.add_memory(alex.id, "fact", UNRELATED, source="control centre")
    assert runner.call("forget", "Vergiss das", what="zuletzt").outcome != "asked"

    assert later in store.facts(alex.id)


def dentist(day: int) -> str:
    return f"Hat am {day}. Mai einen Termin beim Zahnarzt"


@pytest.mark.parametrize(
    ("standing", "outdated", "new"),
    [
        # The control centre deleted the 12th of May while the model decided.
        ([19], 12, 26),
        ([13], 12, 20),
        # Or it moved the 12th of May to another day.
        ([21], 12, 13),
        ([19, 21], 12, 26),
    ],
)
def test_a_named_fact_that_is_gone_lets_no_other_rule_replace_a_neighbour(
    store: Store, standing: list[int], outdated: int, new: int
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    before = [store.add_memory(alex.id, "fact", dentist(day)) for day in standing]
    assert all(almost_same(memory.text, dentist(new)) for memory in before)

    result = runner.remember(dentist(new), replaces=dentist(outdated))

    assert (result.outcome, result.say) == ("stored", beside(dentist(new)))
    assert [m for m in store.facts(alex.id) if m.text != dentist(new)] == before[::-1]


def test_a_number_that_fits_two_short_facts_replaces_neither(store: Store) -> None:
    # Short texts differ more for one digit: only one of the two is almost the same.
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    first, second, third = "Termin am 12. Mai", "Termin am 19. Mai", "Termin am 26. Mai"
    before = [store.add_memory(alex.id, "fact", first), store.add_memory(alex.id, "fact", second)]
    assert almost_same(first, third) and not almost_same(second, third)

    result = runner.remember(third)

    assert (result.outcome, result.say) == ("stored", beside(third))
    assert [m for m in store.facts(alex.id) if m.text != third] == before[::-1]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Ist erreichbar unter anna.muster@example.org", "Ist erreichbar unter anna-muster@example.org"),
        ("Ist erreichbar unter anna.muster@example.org", "Ist erreichbar unter anna_muster@example.org"),
        ("Lagert die Vorräte bei 5 Grad", "Lagert die Vorräte bei - 5 Grad"),
        ("Der Bildschirm im Büro misst 6'", 'Der Bildschirm im Büro misst 6"'),
        ("Mag Tee, am liebsten grün", "Mag Tee - am liebsten grün"),
    ],
)
def test_any_changed_character_is_a_change_when_the_old_fact_is_named(
    store: Store, old: str, new: str
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", old)

    result = runner.remember(new, replaces=old)

    assert (result.outcome, result.say) == ("stored", changed(new))
    assert texts(store, alex.id) == [new]


def test_the_old_fact_goes_once_it_is_named_exactly(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    old, new = "Drinks coffee with sugar", "Drinks coffee without sugar"
    store.add_memory(alex.id, "fact", old)
    store.add_memory(alex.id, "fact", UNRELATED)
    assert runner.remember(new, replaces="coffee with sugar").say == beside(new)
    assert texts(store, alex.id) == sorted([old, new, UNRELATED])

    # The new fact is stored by now. The old one still goes when the call names it.
    result = runner.remember(new, replaces=old)

    assert (result.outcome, result.say) == ("stored", changed(new))
    assert texts(store, alex.id) == sorted([new, UNRELATED])
    assert runner.created() == [m for m in store.facts(alex.id) if m.text == new]
    assert runner.remember(new, replaces=old).outcome == "known"
    assert texts(store, alex.id) == sorted([new, UNRELATED])


def test_a_named_correction_spares_a_guess_that_took_the_place_of_the_old_fact(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    cinnamon, milk, new = (
        f"Drinks coffee {how}" for how in ("with cinnamon", "with milk", "without cinnamon")
    )
    store.add_memory(alex.id, "fact", cinnamon)
    # Without words for an old fact the milk is taken for a variant of the cinnamon (decision 51).
    assert runner.remember(milk).say == changed(milk, cinnamon)

    # The cinnamon is gone by now. The call names it, not what was just said about milk.
    result = runner.remember(new, replaces=cinnamon)

    assert (result.outcome, result.say) == ("stored", beside(new))
    assert texts(store, alex.id) == sorted([milk, new])


SWEET, PLAIN = "Trinkt Kaffee mit Zucker", "Trinkt Kaffee ohne Zucker"
MILK = "Trinkt Kaffee mit Milch"
LIKES_SWEET, NOT_SWEET = "Trinkt Kaffee gern süss", "Trinkt Kaffee nicht gern süss"
LIKES_STRONG = "Trinkt Kaffee gern stark"


@pytest.mark.parametrize("decisions", [1, 2])
def test_a_correction_that_names_the_first_version_ends_with_one_entry_for_the_next_sentence(
    store: Store, decisions: int
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", SWEET)
    store.add_memory(alex.id, "fact", UNRELATED)
    begun = [Decision(runner) for _ in range(decisions)]
    # Without words for an old fact, the coffee without sugar is taken for a variant (decision 51).
    assert begun[0].remember(PLAIN).say == changed(PLAIN, SWEET)

    # The sugar is gone. What took its place was a guess, but the new fact is a variant of it too.
    newest = "Trinkt Kaffee ganz ohne Zucker"
    result = begun[-1].remember(newest, replaces=SWEET)

    if decisions == 2:
        assert (result.outcome, result.say) == ("stored", changed(newest, PLAIN))
        assert texts(store, alex.id) == sorted([newest, UNRELATED])
    else:
        # One decision remembers both and does not say that the first no longer holds.
        assert (result.outcome, result.say) == ("stored", stored(newest))
        assert texts(store, alex.id) == sorted([PLAIN, newest, UNRELATED])


@pytest.mark.parametrize("first", ["the guess", "the correction"])
def test_a_named_correction_does_not_follow_a_guess_to_another_fact(store: Store, first: str) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", LIKES_SWEET)
    decision = Decision(runner)
    assert similarity(LIKES_STRONG, LIKES_SWEET) >= 0.8 > similarity(LIKES_STRONG, NOT_SWEET)

    if first == "the guess":
        # "Strong" is taken for a variant of "sweet". The correction then names "sweet", which is
        # gone, and says nothing about "strong" that was just stored.
        assert decision.remember(LIKES_STRONG).say == changed(LIKES_STRONG, LIKES_SWEET)
        assert decision.remember(NOT_SWEET, replaces=LIKES_SWEET).say == stored(NOT_SWEET)
    else:
        assert decision.remember(NOT_SWEET, replaces=LIKES_SWEET).say == changed(NOT_SWEET)
        assert decision.remember(LIKES_STRONG).say == stored(LIKES_STRONG)

    assert texts(store, alex.id) == sorted([LIKES_STRONG, NOT_SWEET])


@pytest.mark.parametrize(
    ("old", "guess", "corrected"),
    [
        ("Holt am Samstag 6 Eier", "Holt am Samstag 12 Bier", "Holt am Samstag 12 Eier"),
        ("Buys 6 eggs on Saturday", "Buys 12 kegs on Saturday", "Buys 12 eggs on Saturday"),
    ],
)
@pytest.mark.parametrize("first", ["the guess", "the correction"])
@pytest.mark.parametrize("decisions", [1, 2])
def test_a_named_correction_spares_a_guess_that_is_almost_the_same_text(
    store: Store, old: str, guess: str, corrected: str, first: str, decisions: int
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", old)
    assert almost_same(guess, corrected) and 0.8 <= similarity(old, guess) < ALMOST_SAME

    # Both decisions are begun before either stores something, as for two sentences in a row.
    begun = [Decision(runner) for _ in range(decisions)]
    calls = [(guess, ""), (corrected, old)]
    for number, (text, replaces) in enumerate(calls if first == "the guess" else calls[::-1]):
        assert begun[number % decisions].remember(text, replaces=replaces).outcome == "stored"

    assert texts(store, alex.id) == sorted([guess, corrected])


TOLD_TOGETHER = [
    # Another number, almost the same text and a variant.
    ("Nimmt um 8 Uhr Ibuprofen", "Nimmt um 20 Uhr Ibuprofen"),
    ("Takes ibuprofen at 8 in the morning", "Takes ibuprofen at 9 in the morning"),
    ("Tochter Anna mag Pferde", "Tochter Anne mag Pferde"),
    ("Trinkt Kaffee mit Zimt", "Trinkt Kaffee mit Milch"),
    ("Drinks coffee with milk", "Drinks coffee with honey"),
]


@pytest.mark.parametrize("pair", TOLD_TOGETHER)
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("explicit", [True, False])
def test_two_facts_of_one_decision_are_both_kept(
    store: Store, pair: tuple[str, str], reverse: bool, explicit: bool
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    first, second = pair[::-1] if reverse else pair

    decision = Decision(runner)
    for text in (first, second):
        result = decision.remember(text, explicit=explicit)
        assert (result.outcome, result.say) == ("stored", stored(text) if explicit else "")
    # The same text is still a repetition.
    assert decision.remember(first, explicit=explicit).outcome == "known"

    assert texts(store, alex.id) == sorted(pair)


@pytest.mark.parametrize("pair", TOLD_TOGETHER)
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("explicit", [True, False])
def test_a_fact_that_the_same_decision_confirmed_is_not_replaced_either(
    store: Store, pair: tuple[str, str], reverse: bool, explicit: bool
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    kept, new = pair[::-1] if reverse else pair
    before = store.add_memory(alex.id, "fact", kept)

    decision = Decision(runner)
    assert decision.remember(kept, explicit=explicit).outcome == "known"
    result = decision.remember(new, explicit=explicit)

    assert (result.outcome, result.say) == ("stored", stored(new) if explicit else "")
    assert before in store.facts(alex.id) and texts(store, alex.id) == sorted(pair)
    # Its text still says that it no longer holds, as in every decision.
    assert decision.remember(new, replaces=kept).say == changed(new)
    assert texts(store, alex.id) == [new]


def test_two_numbers_of_one_decision_replace_the_one_stored_before(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    noon, morning, evening = (f"Nimmt um {hour} Uhr Ibuprofen" for hour in (12, 8, 20))
    store.add_memory(alex.id, "fact", noon)

    decision = Decision(runner)
    assert decision.remember(morning).say == changed(morning, noon)
    assert decision.remember(evening).say == stored(evening)

    assert texts(store, alex.id) == sorted([morning, evening])


def test_a_decision_corrects_what_it_stored_only_by_its_text(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    morning, evening = "Nimmt um 8 Uhr Ibuprofen", "Nimmt um 20 Uhr Ibuprofen"

    decision = Decision(runner)
    assert decision.remember(morning).say == stored(morning)
    assert decision.remember(evening, replaces=morning).say == changed(evening)
    assert texts(store, alex.id) == [evening]


@pytest.mark.parametrize("names", ["the first fact", "nothing"])
@pytest.mark.parametrize("decisions", [1, 2])
def test_a_fact_that_someone_deletes_and_stores_again_stops_only_the_next_decision(
    store: Store, decisions: int, names: str
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    noon, morning, evening = TIMES
    store.add_memory(alex.id, "fact", noon)
    begun = [Decision(runner) for _ in range(decisions)]
    give_numbers_again(store)
    assert begun[0].remember(morning, replaces=noon).say == changed(morning)
    [own] = store.facts(alex.id)
    assert store.delete_memory(own.id)
    give_numbers_again(store)
    again = store.add_memory(alex.id, "fact", morning)
    assert again.id == own.id

    result = begun[-1].remember(evening, replaces=noon if names == "the first fact" else "")

    if decisions == 1:
        # Said together, the first was never to be replaced, whoever stored it last.
        assert (result.outcome, result.say) == ("stored", stored(evening))
        assert texts(store, alex.id) == sorted([morning, evening])
    else:
        assert (result.ok, result.outcome, result.say) == (False, "changed", "")
        assert texts(store, alex.id) == [morning]
    assert again in store.facts(alex.id)


def test_the_next_decision_corrects_the_number_of_the_one_before(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    morning, evening = "Nimmt um 8 Uhr Ibuprofen", "Nimmt um 20 Uhr Ibuprofen"

    # "No, at 20" was begun before the sentence it corrects was stored.
    first, second = Decision(runner), Decision(runner)
    assert first.remember(morning).say == stored(morning)
    assert second.remember(evening).say == changed(evening, morning)
    assert texts(store, alex.id) == [evening]


REFERENCES = ["none", "stored", "other"]
TIMES = ("Nimmt um 12 Uhr Ibuprofen", "Nimmt um 8 Uhr Ibuprofen", "Nimmt um 20 Uhr Ibuprofen")
TIMES_IN_ENGLISH = (
    "Takes ibuprofen at 12 every day",
    "Takes ibuprofen at 8 every day",
    "Takes ibuprofen at 20 every day",
)
THREE_TIMES = [
    # (stored, the two facts of one decision, a stored neighbour that nobody mentions)
    (*TIMES, ""),
    (*TIMES_IN_ENGLISH, ""),
    # The neighbour has the same words, so a new time may be about it as well.
    (*TIMES, "Nimmt um 19 Uhr Ibuprofen"),
    (*TIMES_IN_ENGLISH, "Takes ibuprofen at 19 every day"),
    # The neighbour is a variant of the last time and would go if the others did not count.
    (*TIMES, "Nimmt um 12 Uhr Ibumetin"),
    (*TIMES_IN_ENGLISH, "Takes ibuprofen at noon every day"),
    # Variants by decision 51 instead of numbers.
    ("Trinkt Kaffee gern süss", LIKES_STRONG, "Trinkt Kaffee gern kalt", "Trinkt Tee am Abend"),
    ("Drinks coffee with rum", "Drinks coffee with honey", "Drinks coffee with cream", "Drinks tea at night"),
]


@pytest.mark.parametrize(("old", "one", "two", "neighbour"), THREE_TIMES)
@pytest.mark.parametrize("prepared", [True, False])
@pytest.mark.parametrize("reference_of_one", REFERENCES)
@pytest.mark.parametrize("reference_of_two", REFERENCES)
def test_a_fact_of_one_decision_goes_only_when_another_call_gives_its_text(
    old: str,
    one: str,
    two: str,
    neighbour: str,
    prepared: bool,
    reference_of_one: str,
    reference_of_two: str,
) -> None:
    """ "Not at 12 any more, but at 8 and at 20". A fact the decision remembers goes only when the
    other call gives its very text, and the neighbour never does. ``prepared`` is a decision that knows
    all its calls beforehand."""
    same_words = bool(neighbour) and only_numbers_differ(neighbour, old)
    replaces = {
        one: {"none": "", "stored": old, "other": two}[reference_of_one],
        two: {"none": "", "stored": old, "other": one}[reference_of_two],
    }
    ends: list[list[str]] = []
    for order in ((one, two), (two, one)):
        store = Store(":memory:")
        runner = Runner(store)
        alex = runner.state.person = store.add_person("Alex", "owner")
        for text in filter(None, (old, neighbour)):
            store.add_memory(alex.id, "fact", text)
        decision = Decision(runner)
        if prepared:
            decision.context.remembers = list(order)
        for text in order:
            before = texts(store, alex.id)
            result = decision.remember(text, replaces=replaces[text])
            gone = set(before) - set(texts(store, alex.id))
            # What Pebbo says is what happened: "geändert" only when a fact went.
            assert result.outcome == "stored" and text in texts(store, alex.id)
            if gone:
                assert result.say == changed(text, "" if replaces[text] in gone else gone.pop())
            else:
                # The remark comes when a fact that this decision does not say may be outdated: the
                # neighbour, or the old time that still stands beside the other new one.
                both = {old, one, two} - {text} <= set(before) and only_numbers_differ(old, text)
                in_doubt = replaces[text] not in (old, *before) if replaces[text] else same_words or both
                assert result.say == (beside(text) if in_doubt else stored(text))
            # No other fact of the decision goes unless this call gave its text.
            assert gone <= {old, replaces[text]}
        ends.append(texts(store, alex.id))
        assert not neighbour or neighbour in ends[-1]
    if "other" not in (reference_of_one, reference_of_two):
        # With the neighbour in doubt, the old time stays as well unless a call names it.
        doubt = [old] if same_words and "stored" not in (reference_of_one, reference_of_two) else []
        assert ends == [sorted(filter(None, [one, two, neighbour, *doubt]))] * 2


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("prepared", [True, False])
@pytest.mark.parametrize(
    ("said_again", "neighbour", "new"),
    [
        ("Termin am 12. Mai", "Termin am 19. Mai", "Termin am 26. Mai"),
        ("Dentist appointment on 12 May", "Dentist appointment on 19 May", "Dentist appointment on 26 May"),
        ("Tochter Anna mag Pferde", "Tochter Mia mag Pferde", "Tochter Anne mag Pferde"),
        ("Daughter Anna likes horses", "Daughter Mia likes horses", "Daughter Anne likes horses"),
    ],
)
def test_a_fact_said_again_beside_a_new_one_costs_no_neighbour(
    store: Store, said_again: str, neighbour: str, new: str, prepared: bool, reverse: bool
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    before = [store.add_memory(alex.id, "fact", text) for text in (said_again, neighbour)]
    calls = [new, said_again] if reverse else [said_again, new]

    decision = Decision(runner)
    if prepared:
        decision.context.remembers = list(calls)
    say = {text: decision.remember(text).say for text in calls}

    assert say == {said_again: "", new: beside(new)}
    assert [m for m in store.facts(alex.id) if m.text != new] == before[::-1]
    assert texts(store, alex.id) == sorted([said_again, neighbour, new])


@pytest.mark.parametrize("said_again", [True, False])
def test_a_fact_said_again_is_not_the_successor_that_a_name_leads_to(store: Store, said_again: bool) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    noon, morning, evening = (f"Nimmt um {hour} Uhr Ibuprofen" for hour in (12, 8, 20))
    store.add_memory(alex.id, "fact", noon)
    earlier, later = Decision(runner), Decision(runner)
    assert earlier.remember(morning, replaces=noon).say == changed(morning)

    # The later decision was shown only the 12.
    if said_again:
        assert later.remember(morning).outcome == "known"
        assert later.remember(evening, replaces=noon).say == stored(evening)
        assert texts(store, alex.id) == sorted([morning, evening])
    else:
        assert later.remember(evening, replaces=noon).say == changed(evening, morning)
        assert texts(store, alex.id) == [evening]


@pytest.mark.parametrize("decisions", [1, 2])
def test_a_correction_follows_named_corrections_to_what_another_sentence_put_in_place(
    store: Store, decisions: int
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", SWEET)
    begun = [Decision(runner) for _ in range(decisions)]
    assert begun[0].remember(PLAIN, replaces=SWEET).say == changed(PLAIN)
    assert similarity(MILK, PLAIN) < 0.8

    # The call names the fact as the model was shown it. Each step from there named its fact.
    result = begun[-1].remember(MILK, replaces=SWEET)

    assert result.say == (changed(MILK, PLAIN) if decisions == 2 else stored(MILK))
    assert texts(store, alex.id) == ([MILK] if decisions == 2 else sorted([MILK, PLAIN]))


@pytest.mark.parametrize("meanwhile", ["deleted", "edited"])
def test_a_named_fact_that_someone_else_changed_during_the_decision_is_not_replaced(
    store: Store, meanwhile: str
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    twelfth = store.add_memory(alex.id, "fact", dentist(12))
    store.add_memory(alex.id, "fact", dentist(19))
    decision = Decision(runner)
    if meanwhile == "deleted":
        store.delete_memory(twelfth.id)
    else:
        store.update_memory(twelfth.id, dentist(21))
    before = store.facts(alex.id)

    result = decision.remember(dentist(26), replaces=dentist(12))

    # The decision knew the 12th of May. It is not there any more, so nothing is written.
    assert (result.ok, result.outcome, result.say) == (False, "changed", "")
    assert store.facts(alex.id) == before


def test_a_part_of_a_fact_names_nothing_for_a_decision_either(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", SWEET)

    result = Decision(runner).remember(PLAIN, replaces="Kaffee mit Zucker")

    assert (result.outcome, result.say) == ("stored", beside(PLAIN))
    assert texts(store, alex.id) == sorted([SWEET, PLAIN])


NEIGHBOURS = [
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


@pytest.mark.parametrize("decisions", [1, 2])
@pytest.mark.parametrize("named", [True, False])
@pytest.mark.parametrize(
    ("old", "new", "neighbour", "corrected"), NEIGHBOURS, ids=["tea", "toast", "english"]
)
def test_a_correction_of_a_neighbour_loses_nothing_and_changes_no_other(
    store: Store, old: str, new: str, neighbour: str, corrected: str, named: bool, decisions: int
) -> None:
    """The corrected neighbour resembles the fact that just went. Without a name it replaces the
    neighbour as a variant (decision 51), but in English the two are almost the same text. Then
    only a name says that the neighbour no longer holds."""
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    kim = store.add_person("Kim", "adult")
    store.add_memory(kim.id, "fact", old)
    store.add_memory(alex.id, "fact", old)
    store.add_memory(alex.id, "fact", neighbour)
    assert almost_same(corrected, neighbour) == (old == NEIGHBOURS[2][0])

    decision = Decision(runner)
    assert decision.remember(new, replaces=old).say == changed(new)
    if decisions == 2:
        decision = Decision(runner)
    result = decision.remember(corrected, replaces=neighbour if named else "")

    if named or not almost_same(corrected, neighbour):
        assert result.say == changed(corrected, "" if named else neighbour)
        assert texts(store, alex.id) == sorted([new, corrected])
    else:
        assert result.say == beside(corrected)
        assert texts(store, alex.id) == sorted([new, neighbour, corrected])
    assert texts(store, kim.id) == [old]


def test_an_exactly_named_fact_is_told_from_one_with_another_sign(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    cellar, freezer = "Lagert die Vorräte bei 5 Grad", "Lagert die Vorräte bei -5 Grad"
    store.add_memory(alex.id, "fact", cellar)
    store.add_memory(alex.id, "fact", freezer)
    new = "Lagert die Vorräte bei 7 Grad"

    assert runner.remember(new, replaces=cellar).say == changed(new)
    assert texts(store, alex.id) == sorted([freezer, new])


def test_a_fact_the_control_centre_stored_in_another_spelling_is_known(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    kept = store.add_memory(alex.id, "fact", "Mag Süßes", source="control centre")
    assert not almost_same(kept.text, "Mag Süsses")

    assert runner.remember("Mag Süsses").outcome == "known"
    assert store.facts(alex.id) == [kept]


CHANGED_NUMBER_BESIDE_A_NEIGHBOUR = [
    # (the fact with these words and another number, a neighbour as alike or more, the new fact)
    # Both are less alike than almost the same text.
    ("Holt 6 Eier", "Holt 12 Bier", "Holt 12 Eier"),
    ("Buys 6 eggs", "Buys 12 kegs", "Buys 12 eggs"),
    ("Holt am Samstag 6 Eier", "Holt am Samstag 12 Bier", "Holt am Samstag 12 Eier"),
    ("On Saturday buys 6 eggs", "On Saturday buys 12 kegs", "On Saturday buys 12 eggs"),
    (
        "Hat am 12. Mai einen Termin beim Zahnarzt in Bern",
        "Hat am 26. Mai einen Termin beim Zahnarzt in Berg",
        "Hat am 26. Mai einen Termin beim Zahnarzt in Bern",
    ),
    (
        "Has a dentist appointment in Bern on 12 May",
        "Has a dentist appointment in Berg on 26 May",
        "Has a dentist appointment in Bern on 26 May",
    ),
]


@pytest.mark.parametrize(("moved", "neighbour", "new"), CHANGED_NUMBER_BESIDE_A_NEIGHBOUR)
@pytest.mark.parametrize("neighbour_first", [True, False])
@pytest.mark.parametrize("explicit", [True, False])
def test_a_changed_number_replaces_the_fact_with_its_words_and_no_neighbour(
    store: Store, moved: str, neighbour: str, new: str, neighbour_first: bool, explicit: bool
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    for text in (neighbour, moved) if neighbour_first else (moved, neighbour):
        store.add_memory(alex.id, "fact", text)
    assert 0.8 <= similarity(moved, new) <= similarity(neighbour, new)

    result = runner.remember(new, explicit=explicit)

    assert (result.outcome, result.say) == ("stored", changed(new, moved))
    assert texts(store, alex.id) == sorted([neighbour, new])


@pytest.mark.parametrize(
    ("stored_facts", "new"),
    [
        (["Code 1234"], "Code 9876"),
        (["PIN 1234"], "PIN 9876"),
        # The neighbour alone would be replaced as a variant (decision 51).
        (["Code 1234", "Code 9876 A"], "Code 9876"),
        (["PIN 9876 B", "PIN 1234"], "PIN 9876"),
    ],
)
@pytest.mark.parametrize("explicit", [True, False])
def test_a_number_that_is_most_of_a_short_fact_replaces_nothing(
    store: Store, stored_facts: list[str], new: str, explicit: bool
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    for text in stored_facts:
        store.add_memory(alex.id, "fact", text)

    result = runner.remember(new, explicit=explicit)

    assert (result.outcome, result.say) == ("stored", beside(new) if explicit else "")
    assert texts(store, alex.id) == sorted([*stored_facts, new])


@pytest.mark.parametrize(
    ("anna", "anne", "new"),
    [
        (
            "Anna hat am 12.05.2015 Geburtstag",
            "Anne hat am 03.11.2018 Geburtstag",
            "Anna hat am 03.11.2018 Geburtstag",
        ),
        (
            "Tochter Anna hat am 12.05.2015 Geburtstag",
            "Tochter Anne hat am 03.11.2018 Geburtstag",
            "Tochter Anna hat am 03.11.2018 Geburtstag",
        ),
    ],
)
def test_a_neighbour_with_the_same_numbers_does_not_make_a_changed_number_known(
    store: Store, anna: str, anne: str, new: str
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", anna)
    store.add_memory(alex.id, "fact", anne)
    # The fact with these words is less alike than the neighbour with these numbers.
    assert not almost_same(anna, new) and almost_same(anne, new)

    result = runner.remember(new)

    # It is Anna's date that changed, as it would be if nothing were stored about Anne.
    assert (result.outcome, result.say) == ("stored", changed(new, anna))
    assert texts(store, alex.id) == sorted([anne, new])


@pytest.mark.parametrize(
    ("kept", "new"),
    [
        ("Die Person trinkt Kaffee mit Zucker", "Trinkt Kaffee ohne Zucker"),
        ("Der Nutzer trinkt Kaffee mit Zucker.", "Trinkt Kaffee ohne Zucker"),
        ("Trinkt Kaffee mit Zucker...", "Trinkt Kaffee ohne Zucker"),
        ("Wohnt an der Hauptstraße 5 in Bern", "Wohnt an der Hauptstrasse 7 in Bern"),
    ],
)
def test_a_fact_stored_as_the_control_centre_got_it_is_named_by_its_own_words(
    store: Store, kept: str, new: str
) -> None:
    # The control centre stores a text as it is typed. The tool writes both the same way.
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", kept, source="control centre")
    store.add_memory(alex.id, "fact", UNRELATED)

    assert runner.remember(memory_text(kept)).outcome == "known"
    result = runner.remember(new, replaces=kept)

    assert (result.outcome, result.say) == ("stored", changed(new))
    assert texts(store, alex.id) == sorted([new, UNRELATED])


@pytest.mark.parametrize(("original", "second", "neighbour", "final"), NEIGHBOURS)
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
    assert almost_same(anna, anne)

    result = runner.remember(anne)

    assert (result.outcome, result.say) == ("stored", beside(anne))
    assert texts(store, alex.id) == [anna, anne]

    # A correction that names one of the two changes that one only.
    later = "Tochter Anne hat am 14. Mai Geburtstag"
    assert almost_same(later, anna) and almost_same(later, anne)
    assert runner.remember(later, replaces=anne).say == changed(later)
    assert texts(store, alex.id) == [anna, later]

    # And so does a new date for one of them, without a name for the old fact.
    newest = "Tochter Anna hat am 2. Mai Geburtstag"
    assert runner.remember(newest).say == changed(newest, anna)
    assert texts(store, alex.id) == sorted([newest, later])


@pytest.mark.parametrize("explicit", [True, False])
def test_a_number_that_fits_two_stored_facts_replaces_neither(store: Store, explicit: bool) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    first = "Hat am 12. Mai einen Termin beim Zahnarzt in Bern"
    second = "Hat am 19. Mai einen Termin beim Zahnarzt in Bern"
    third = "Hat am 26. Mai einen Termin beim Zahnarzt in Bern"
    store.add_memory(alex.id, "fact", first)
    store.add_memory(alex.id, "fact", second)
    assert almost_same(first, third) and almost_same(second, third)

    result = runner.remember(third, explicit=explicit)

    assert (result.outcome, result.say) == ("stored", beside(third) if explicit else "")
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
    assert runner.remember(moved, replaces=date.text).say == beside(moved)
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
    # An en dash before the digits belongs to the number as well.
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
    ("Verdient 5'200 Franken im Monat bei der Arbeit", "Verdient 5200 Franken im Monat bei der Arbeit"),
    ("Lagert die Vorräte im Keller bei –5 Grad", "Lagert die Vorräte im Keller bei -5 Grad"),
    # A point or a comma before the digits is a tenth of what the digits alone say.
    ("Takes .5 mg of the medication every morning", "Takes 5 mg of the medication every morning"),
    ("Takes 5 mg of the medication every morning", "Takes .5 mg of the medication every morning"),
    ("Die Schnur am Drachen ist ,5 Meter lang", "Die Schnur am Drachen ist 5 Meter lang"),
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
    assert almost_same(old, new)

    result = runner.remember(new, replaces=old if named else "")

    assert (result.outcome, result.say) == ("stored", changed(new, "" if named else old))
    assert texts(store, alex.id) == sorted([new, UNRELATED])
    # Said again with the old fact still named, it is known. The new fact is not removed.
    assert runner.remember(new, replaces=old).outcome == "known"
    assert texts(store, alex.id) == sorted([new, UNRELATED])


CHANGED_SIGNS = [
    ("Blood group is A+", "Blood group is A-"),
    ("Hat einen Rabatt von 5 % im Laden", "Hat einen Rabatt von 5 ‰ im Laden"),
    ("Schläft unter der Woche < 6 Stunden", "Schläft unter der Woche > 6 Stunden"),
    ("Pays 5 € for the bus ticket", "Pays 5 $ for the bus ticket"),
    ("Account balance is $50", "Account balance is -$50"),
    ("Blood group is A", "Blood group is A-"),
    ("Ist erreichbar unter anna.muster@example.org", "Ist erreichbar unter anna_muster@example.org"),
    ("Lagert die Vorräte bei 5 Grad", "Lagert die Vorräte bei - 5 Grad"),
]


@pytest.mark.parametrize(("old", "new"), CHANGED_SIGNS)
def test_another_sign_beside_the_same_words_is_a_change_when_the_old_fact_is_named(
    store: Store, old: str, new: str
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", old)
    assert almost_same(old, new)

    # Like other words, a sign alone replaces nothing as long as the call does not name the old fact.
    assert runner.remember(new).say == beside(new)
    assert texts(store, alex.id) == sorted([old, new])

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
        ("Termin am 19. Mai", "Termin am 26. Mai", ""),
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

    assert (result.outcome, result.say) == ("stored", changed(new, "" if replaces else old))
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
    assert not almost_same(anna, new) and not almost_same(anne, new)
    result = runner.remember(new, replaces=reference)

    assert (result.outcome, result.say) == ("stored", beside(new))
    assert texts(store, alex.id) == sorted([anna, anne, new])


SAME_TEXTS = [
    ("Drinks coffee with sugar", "drinks  coffee with sugar."),
    ("Mag Tee", " mag\tTee "),
    ("Wohnt an der Hauptstraße 5", "Wohnt an der Hauptstrasse 5"),
    ("Um 07:30 Uhr", "um 07:30 uhr."),
    ("Steht in Halle 12.", "steht in Halle 12"),
]
# The same but for their numbers, which are compared as they are written.
OTHER_NUMBERS = [
    ("Hat 2 Katzen", "Hat 3 Katzen"),
    ("Hat 2 Katzen und 3 Hunde", "Hat 3 Katzen und 2 Hunde"),
    ("Um 7 Uhr", "Um 7:30 Uhr"),
    ("Kostet 5'20 Franken", "Kostet 520 Franken"),
    # Digits after a separator keep their zeros, and a separator its meaning.
    ("Trinkt 1.05 Liter", "Trinkt 1.5 Liter"),
    ("Trinkt 2,09 Liter", "Trinkt 2,9 Liter"),
    ("Nimmt 5.002 Gramm", "Nimmt 5.02 Gramm"),
    ("Nimmt 1/2 Liter", "Nimmt 1,2 Liter"),
    ("Mischt 1:2", "Mischt 1,2"),
    ("Arbeitet 5-7 Stunden", "Arbeitet 57 Stunden"),
    ("Arbeitet 5–7 Stunden", "Arbeitet 5,7 Stunden"),
    ("Lagert bei -5 Grad", "Lagert bei 5 Grad"),
    ("Lagert bei –5 Grad", "Lagert bei 5 Grad"),
    ("Lagert bei -12 Grad", "Lagert bei +12 Grad"),
    ("Fährt mit der Linie 010", "Fährt mit der Linie 011"),
    ("Nimmt .5 mg", "Nimmt 5 mg"),
    ("Nimmt ,5 mg", "Nimmt 5 mg"),
    ("Nimmt .5 mg", "Nimmt 0.5 mg"),
    # Writings that may or may not mean the same are taken for different, so the newer one is kept.
    ("Kommt am 12.05. zurück", "Kommt am 12.5. zurück"),
    ("Zahlt 1.000 Franken", "Zahlt 1000 Franken"),
    ("Verdient 5'200 Franken", "Verdient 5200 Franken"),
    ("Verdient 5’200 Franken", "Verdient 5'200 Franken"),
    ("Lagert bei +5 Grad", "Lagert bei 5 Grad"),
    ("Lagert bei −5 Grad", "Lagert bei -5 Grad"),
    ("Arbeitet 5–7 Stunden", "Arbeitet 5-7 Stunden"),
    ("Um 07:30 Uhr", "um 7:30 Uhr"),
    ("Um 7:30 Uhr", "um 7.30 Uhr"),
    ("Mischt 1:10", "Mischt 1,10"),
    ("Am 05. Mai um 07 Uhr", "am 5. Mai um 7 Uhr"),
    ("Nimmt 2,5 Liter mit", "Nimmt 2.5 Liter mit"),
    ("Misst 1,250 Meter", "Misst 1.250 Meter"),
    ("Misst 1,250 Meter", "Misst 1250 Meter"),
    ("Der Code ist 815", "Der Code ist 0815"),
]
# Any other character may carry meaning, also where the numbers are the same.
OTHER_TEXTS = [
    ("Tochter Anna", "Tochter Anne"),
    ("Anna mag Tom", "Tom mag Anna"),
    ("Drinks coffee with sugar", "Drinks coffee, with sugar"),
    ("(Mag) Tee!", "mag tee"),
    ("Mag Tee - am liebsten grün", "Mag Tee, am liebsten grün"),
    ("Schreibt gern E-Mails", "Schreibt gern E Mails"),
    ("anna.muster@example.org", "anna-muster@example.org"),
    ("anna.muster@example.org", "anna_muster@example.org"),
    ("Nimmt 20 mg", "Nimmt 20mg"),
    ("Wohnt in Zimmer 12", "Wohnt in Zimmer 1 2"),
    ("Misst 5 m²", "Misst 5 m³"),
    ("Misst 6'", 'Misst 6"'),
    ("Lagert bei 5 Grad", "Lagert bei - 5 Grad"),
    ("Kontostand $50", "Kontostand -$50"),
    ("Blutgruppe A", "Blutgruppe A-"),
    ("Blutgruppe A+", "Blutgruppe A-"),
    ("Rabatt von 5 %", "Rabatt von 5 ‰"),
    ("Schläft < 6 Stunden", "Schläft > 6 Stunden"),
    ("Zahlt 5 €", "Zahlt 5 $"),
]


@pytest.mark.parametrize(("first", "second"), SAME_TEXTS)
def test_case_spaces_and_a_last_full_stop_make_no_difference(first: str, second: str) -> None:
    assert same_text(first, second) and same_text(second, first)
    assert not only_numbers_differ(first, second)


@pytest.mark.parametrize(("first", "second"), OTHER_NUMBERS)
def test_numbers_are_compared_as_they_are_written(first: str, second: str) -> None:
    assert only_numbers_differ(first, second) and only_numbers_differ(second, first)
    assert not same_text(first, second)


@pytest.mark.parametrize(("first", "second"), OTHER_TEXTS)
def test_any_other_character_makes_another_text(first: str, second: str) -> None:
    assert not same_text(first, second) and not same_text(second, first)
    assert not only_numbers_differ(first, second) and not only_numbers_differ(second, first)


def fact(number: int, text: str) -> Memory:
    return Memory(number, 1, "fact", text, "said", 0.0)


def test_settling_names_what_is_corrected_or_that_nothing_is() -> None:
    known, own, unclear = Settled(known=True), Settled(), Settled(unclear=True)

    def corrects(memory: Memory) -> Settled:
        return Settled(replaced=memory)

    sugar = fact(1, "Drinks coffee with sugar")
    guitar = fact(2, "Spielt Gitarre")
    new = "Drinks coffee without sugar"

    # Almost the same text and nothing that says which fact changed: both are kept.
    assert settle([sugar], new) == unclear
    # Only the stored fact itself names it. Then it goes, whatever else the new fact resembles.
    assert settle([sugar], new, "drinks  coffee with sugar.") == corrects(sugar)
    cocoa = fact(3, "Drinks cocoa with sugar")
    assert settle([sugar, cocoa], new, cocoa.text) == corrects(cocoa)
    # Any other words name nothing. They still say that something changed, so the new fact is not known.
    for words in (
        "coffee with sugar",
        "Drinks coffee",
        "Drinks iced coffee with sugar",
        new,
        "Goes swimming",
    ):
        assert settle([sugar, guitar], new, words) == unclear
    # A named fact that shares nothing with the new one still holds (decision 51).
    assert settle([sugar, guitar], new, guitar.text) == own

    # The new fact is stored already: it is known, unless the call names the old one. That one goes.
    twice = fact(4, "drinks coffee without sugar")
    assert settle([sugar, twice], new) == known
    assert settle([sugar, twice], new, "Drinks coffee") == known
    assert settle([sugar, twice], new, new) == known
    assert settle([sugar, twice], new, guitar.text) == known
    assert settle([sugar, twice], new, sugar.text) == corrects(sugar)

    # Numbers, without words for an old fact: one fact with the same words is corrected, two are not.
    cats = fact(5, "Hat zu Hause im grossen Garten 2 Katzen")
    more = "Hat zu Hause im grossen Garten 3 Katzen"
    assert settle([cats], more) == corrects(cats)
    assert settle([cats, fact(6, "Hat zu Hause im grossen Garten 4 Katzen")], more) == unclear
    # The same text twice is one fact. Its newest entry stands for it.
    again = fact(7, "hat zu hause im grossen garten 2 katzen.")
    assert settle([again, cats], more) == corrects(again)
    # Other words are kept beside a fact that is almost the same, whatever their numbers, unless
    # another fact has these very words with other numbers.
    tomcats = "Hat zu Hause im grossen Garten 3 Kater"
    assert similarity(cats.text, tomcats) >= ALMOST_SAME
    assert settle([cats], tomcats) == unclear
    assert settle([cats, fact(8, "Hat zu Hause im grossen Garten 3 Katern")], tomcats) == unclear
    assert settle([cats, fact(8, "Hat zu Hause im grossen Garten 3 Katzern")], more) == corrects(cats)

    # Words for an old fact that name none switch every other rule off.
    assert settle([cats], more, more) == unclear
    assert settle([cats], more, "Hat zu Hause im grossen Garten 5 Katzen") == unclear
    assert settle([cats], more, "Hat 2 Katzen") == unclear

    # Facts with the same words are counted among all facts, not only those that are almost the
    # same. A single one that is less alike goes if decision 51 would replace it, and nothing else does.
    twelfth, nineteenth = fact(9, "Termin am 12. Mai"), fact(10, "Termin am 19. Mai")
    assert similarity(nineteenth.text, "Termin am 26. Mai") < ALMOST_SAME
    assert settle([twelfth, nineteenth], "Termin am 26. Mai") == unclear
    assert settle([nineteenth], "Termin am 26. Mai") == corrects(nineteenth)
    assert settle([fact(11, "Code 1234")], "Code 9876") == unclear


# A correction and a request to forget in one decision -------------------------------------------

# (language, the old fact, the new one, a similar one that nobody mentions, what is said)
FORGET_AND_CORRECT = [
    (SWEET, PLAIN, MILK, "Vergiss, dass ich Kaffee mit Zucker trinke. Ich trinke ihn ohne Zucker."),
    (SWEET, PLAIN, MILK, "Vergiss das mit dem Kaffee, ich trinke ihn jetzt ohne Zucker"),
    (
        "Drinks coffee with sugar",
        "Drinks coffee without sugar",
        "Drinks coffee with milk",
        "Forget that I drink coffee with sugar. I drink it without sugar.",
    ),
    (
        "Drinks coffee with sugar",
        "Drinks coffee without sugar",
        "Drinks coffee with milk",
        "Forget about the coffee, I drink it without sugar now",
    ),
]


def in_order(decision: Decision, calls: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, ToolResult]]:
    """Run the calls of one decision as the action agent does, which knows all of them before."""
    decision.context.remembers = [arguments["text"] for name, arguments in calls if name == "remember"]
    return [
        (name, asyncio.run(decision.registry.call(name, arguments, decision.context)))
        for name, arguments in calls
    ]


@pytest.mark.parametrize(("old", "new", "neighbour", "said"), FORGET_AND_CORRECT)
@pytest.mark.parametrize("first", ["remember", "forget"])
@pytest.mark.parametrize("named", [True, False], ids=["names the old fact", "names none"])
@pytest.mark.parametrize("newest", ["old", "neighbour"])
def test_forgetting_what_the_same_decision_corrects_never_deletes_the_new_fact(
    store: Store, old: str, new: str, neighbour: str, said: str, first: str, named: bool, newest: str
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    for text in (neighbour, old) if newest == "old" else (old, neighbour):
        store.add_memory(alex.id, "fact", text)
    remember = {"text": new, "explicit": True, "replaces": old if named else ""}
    calls: list[tuple[str, dict[str, Any]]] = [("remember", remember), ("forget", {"what": old})]

    results = in_order(Decision(runner, said), calls if first == "remember" else calls[::-1])

    results = assistant.still_asked(results, runner.state.routines.question)
    if not named and almost_same(old, new):
        # Without a name for it, a fact that is almost the same stays (decision 148) until a yes.
        assert texts(store, alex.id) == sorted([neighbour, old, new])
        assert sorted(assistant.confirmation_sentences(results)) == sorted([beside(new), asked(old)])
        assert agree_to_forget(runner, old).say == f"Okay, vergessen: {old}."
    else:
        # Pebbo says what happened as one change. Whether to forget the old fact is no question any more.
        assert assistant.confirmation_sentences(results) == [changed(new, "" if named else old)]
    assert texts(store, alex.id) == sorted([neighbour, new])
    assert runner.state.routines.question is None


@pytest.mark.parametrize(("old", "new", "neighbour", "said"), FORGET_AND_CORRECT)
@pytest.mark.parametrize("first", ["remember", "forget"])
@pytest.mark.parametrize("known", [True, False])
def test_forgetting_what_was_never_stored_takes_neither_the_new_fact_nor_its_neighbour(
    store: Store, old: str, new: str, neighbour: str, said: str, first: str, known: bool
) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    # The new fact was known before, or this decision stores it.
    before = [neighbour, new] if known else [neighbour]
    for text in before:
        store.add_memory(alex.id, "fact", text)
    calls: list[tuple[str, dict[str, Any]]] = [
        ("remember", {"text": new, "explicit": True, "replaces": old}),
        ("forget", {"what": old}),
    ]

    results = in_order(Decision(runner, said), calls if first == "remember" else calls[::-1])

    assert texts(store, alex.id) == sorted([neighbour, new])
    assert not any(result.outcome == "deleted" for _name, result in results)


@pytest.mark.parametrize(
    "what", [PLAIN, "Die Person trinkt Kaffee ohne Zucker.", SWEET, "Kaffee ohne Zucker"]
)
def test_only_its_very_text_forgets_a_fact_of_the_same_decision(store: Store, what: str) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", MILK)
    decision = Decision(runner, "Vergiss das mit dem Kaffee ohne Zucker")

    calls: list[tuple[str, dict[str, Any]]] = [
        ("remember", {"text": PLAIN, "explicit": True, "replaces": SWEET}),
        ("forget", {"what": what}),
    ]
    _stored, (_name, result) = in_order(decision, calls)

    exact = same_fact(what, PLAIN)
    # Whatever Pebbo asks about, nothing is gone, and what was just remembered is no guess.
    assert result.say == asked(PLAIN if exact else MILK)
    assert texts(store, alex.id) == sorted([MILK, PLAIN])
    if exact:
        assert agree_to_forget(runner, PLAIN).outcome == "deleted"
        assert texts(store, alex.id) == [MILK]


@pytest.mark.parametrize("what", ["das", "zuletzt"])
def test_forgetting_the_last_fact_that_the_same_decision_corrected_is_done(store: Store, what: str) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", MILK)
    assert runner.remember("Mag Tee").outcome == "stored"
    decision = Decision(runner, "Vergiss das. Ich mag Kakao.")

    calls: list[tuple[str, dict[str, Any]]] = [
        ("remember", {"text": "Mag Kakao", "explicit": True, "replaces": "Mag Tee"}),
        ("forget", {"what": what}),
    ]
    results = in_order(decision, calls)

    assert texts(store, alex.id) == sorted([MILK, "Mag Kakao"])
    assert assistant.confirmation_sentences(results) == [changed("Mag Kakao")]


def test_another_request_to_forget_beside_a_correction_is_still_carried_out(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    for text in (SWEET, MILK, UNRELATED):
        store.add_memory(alex.id, "fact", text)
    decision = Decision(runner, "Ich trinke Kaffee ohne Zucker. Vergiss das mit der Gitarre.")

    calls: list[tuple[str, dict[str, Any]]] = [
        ("remember", {"text": PLAIN, "explicit": True, "replaces": SWEET}),
        ("forget", {"what": UNRELATED}),
    ]
    results = in_order(decision, calls)

    assert assistant.confirmation_sentences(results) == [changed(PLAIN), asked(UNRELATED)]
    assert texts(store, alex.id) == sorted([PLAIN, MILK, UNRELATED])
    assert agree_to_forget(runner, UNRELATED).say == f"Okay, vergessen: {UNRELATED}."
    assert texts(store, alex.id) == sorted([PLAIN, MILK])


def test_an_old_fact_that_someone_stored_again_is_not_taken_for_gone(store: Store) -> None:
    runner = Runner(store)
    alex = runner.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", SWEET)
    first = Decision(runner)
    assert first.remember(PLAIN, replaces=SWEET).outcome == "stored"
    again = store.add_memory(alex.id, "fact", SWEET, source="control centre")

    # This decision corrected nothing itself. What stands is what it goes by.
    result = Decision(runner, "Vergiss, dass ich Kaffee mit Zucker trinke").forget(SWEET)

    assert result.outcome == "deleted" and again not in store.facts(alex.id)
    assert texts(store, alex.id) == [PLAIN]


class FakeModel:
    """Stands in for the language model: the answer and the action agent's decision."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.actions: list[list[tuple[str, dict[str, Any]]]] = []
        self.prompts: list[str] = []

        def complete(_base_url: str, _model: str, messages: list[dict[str, Any]], **_options: Any) -> str:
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


def test_the_app_chat_names_each_effect_as_it_happened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PEBBO_HOST", "0.0.0.0")  # noqa: S104 - only read, nothing binds
    monkeypatch.delenv("PEBBO_APP_ADDRESS", raising=False)
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])
    model = FakeModel(monkeypatch)
    store = Store(tmp_path / "pebbo.sqlite3")
    alex = store.add_person("Alex", "owner")
    old, new = "Trinkt Kaffee mit Zucker", "Trinkt Kaffee ohne Zucker"
    store.add_memory(alex.id, "fact", old)
    store.add_memory(alex.id, "fact", UNRELATED)
    client = local_client(create_app(store=store))
    phone = paired(client, alex.id)

    # Only a part of the old fact is given, and another fact is forgotten in the same turn.
    model.actions.append(
        [
            ("remember", {"text": new, "explicit": True, "replaces": "Kaffee mit Zucker"}),
            ("forget", {"what": UNRELATED}),
        ]
    )
    reply = client.post("/api/app/chat", json={"text": "Ohne Zucker, und vergiss die Gitarre"}, headers=phone)

    assert reply.status_code == 200
    assert reply.json()["actions"] == [beside(new)] and reply.json()["answer"] == asked(UNRELATED)
    assert texts(store, alex.id) == sorted([old, new, UNRELATED])

    monkeypatch.setattr(assistant, "check_consent", lambda *_arguments, **_options: "given")
    model.actions.append([("forget", {"what": UNRELATED})])
    reply = client.post("/api/app/chat", json={"text": "Ja"}, headers=phone)

    assert reply.json()["actions"] == [f"Okay, vergessen: {UNRELATED}."]
    assert texts(store, alex.id) == sorted([old, new])


@pytest.mark.parametrize(
    ("old", "new", "said", "question"),
    [
        (
            "Drinks coffee with sugar",
            "Drinks coffee without sugar",
            "I drink my coffee without sugar now",
            "How do I drink my coffee?",
        ),
        (
            "Tochter Mia hat am 12. Mai Geburtstag",
            "Tochter Mia hat am 13. Mai Geburtstag",
            "Meine Tochter Mia hat am 13. Mai Geburtstag",
            "Wann hat Mia Geburtstag?",
        ),
    ],
)
def test_a_correction_in_the_app_chat_survives_a_restart_and_leaves_no_old_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, old: str, new: str, said: str, question: str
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
    reply = client.post("/api/app/chat", json={"text": said}, headers=phone_of_sara)
    assert reply.status_code == 200 and reply.json()["actions"] == [changed(new)]
    assert texts(store, alex.id) == sorted([old, UNRELATED]) and texts(store, sara.id) == [new]

    model.says(new, replaces=old)
    reply = client.post("/api/app/chat", json={"text": said}, headers=phone_of_alex)
    assert reply.status_code == 200 and reply.json()["actions"] == [changed(new)]
    # Said again, it is known and nothing is announced.
    model.says(new, replaces=old)
    again = client.post("/api/app/chat", json={"text": said}, headers=phone_of_alex)
    assert again.json()["actions"] == []

    restarted = Store(database)
    assert texts(restarted, alex.id) == sorted([new, UNRELATED])
    assert texts(restarted, sara.id) == [new]
    client = local_client(create_app(store=restarted))
    model.prompts.clear()
    client.post("/api/app/chat", json={"text": question}, headers=phone_of_alex)
    assert new in model.prompts[0] and old not in model.prompts[0]
