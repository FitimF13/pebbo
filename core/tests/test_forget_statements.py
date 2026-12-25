"""A request to forget a whole statement deletes no fact that says the opposite (decision 167).

"Vergiss, dass ich Kaffee mit Zucker trinke" shares every word but one with "Trinkt Kaffee ohne
Zucker", which is what a correction left in its place. Synthetic data, no model.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from pebbo.store import QUOTED_SUMMARY, Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.memory import ALREADY_REPLACED, NOT_STORED_SO
from pebbo.tools.registry import ToolContext, ToolResult
from pebbo.voice import sentences
from pebbo.voice.forgetting import read_request
from pebbo.voice.session import ConversationState

SWEET, PLAIN, MILK = "Trinkt Kaffee mit Zucker", "Trinkt Kaffee ohne Zucker", "Trinkt Kaffee mit Milch"


class Talk:
    """One person's conversation. Each sentence is decided on after the one before."""

    def __init__(self, *facts: str) -> None:
        self.store = Store(":memory:")
        self.sara: Person = self.store.add_person("Sara", "owner")
        for fact in facts:
            self.store.add_memory(self.sara.id, "fact", fact)
        self.store.add_memory(self.sara.id, "summary", "Sara sagte: «Hallo»", source=QUOTED_SUMMARY)
        self.state = ConversationState(self.store, recognizer=None)
        self.tools = builtin_tools()

    def say(self, text: str, *calls: tuple[str, dict[str, Any]]) -> list[ToolResult]:
        said = sentences.begin(self.state.sentences, text, self.sara.id)
        context = ToolContext(
            self.store, self.sara, self.state, origin="voice", utterance=text, sentence=said
        )
        context.facts_at_decision = self.store.facts(self.sara.id)
        context.remembers = [arguments["text"] for name, arguments in calls if name == "remember"]

        async def run() -> list[ToolResult]:
            return [await self.tools.call(name, arguments, context) for name, arguments in calls]

        results = asyncio.run(run())
        said.settle()
        return results

    def correct(self, new: str, old: str) -> None:
        (result,) = self.say("Das ist jetzt anders.", remember(new, old))
        assert result.outcome == "stored" and old not in self.facts

    def forget(self, text: str, what: str) -> ToolResult:
        (result,) = self.say(text, ("forget", {"what": what}))
        return result

    @property
    def facts(self) -> set[str]:
        return {memory.text for memory in self.store.facts(self.sara.id)}

    @property
    def quoted(self) -> bool:
        return bool(self.store.memories(self.sara.id, kind="summary", source=QUOTED_SUMMARY))


def remember(text: str, replaces: str = "") -> tuple[str, dict[str, Any]]:
    return ("remember", {"text": text, "explicit": True, "replaces": replaces})


# (what was stored first, what it was corrected to, the request to forget the first)
CORRECTED = [
    (SWEET, PLAIN, "Vergiss, dass ich Kaffee mit Zucker trinke"),
    (SWEET, PLAIN, "Kannst du bitte vergessen, dass ich meinen Kaffee mit Zucker trinke?"),
    (SWEET, PLAIN, "Vergiss das mit dem Kaffee mit Zucker"),
    (PLAIN, SWEET, "Vergiss, dass ich Kaffee ohne Zucker trinke"),
    (PLAIN, SWEET, "Vergiss, was ich über Kaffee ohne Zucker gesagt habe"),
    (
        "Nimmt um 8 Uhr Ibuprofen",
        "Nimmt um 9 Uhr Ibuprofen",
        "Vergiss, dass ich um 8 Uhr Ibuprofen nehme",
    ),
    (
        "Nimmt um 8:30 Uhr Ibuprofen",
        "Nimmt um 8:45 Uhr Ibuprofen",
        "Vergiss, dass ich um 8:30 Uhr Ibuprofen nehme",
    ),
    (
        "Tochter Mia hat am 12. Mai Geburtstag",
        "Tochter Mia hat am 13. Mai Geburtstag",
        "Vergiss, dass meine Tochter Mia am 12. Mai Geburtstag hat",
    ),
    ("Trinkt Kaffee", "Trinkt keinen Kaffee", "Vergiss, dass ich Kaffee trinke"),
    ("Trinkt keinen Kaffee", "Trinkt Kaffee", "Vergiss, dass ich keinen Kaffee trinke"),
    ("Mag Hunde", "Mag Hunde nicht", "Vergiss, dass ich Hunde mag"),
    ("Isst Fleisch", "Isst nie Fleisch", "Vergiss, dass ich Fleisch esse"),
    ("Isst nie Fleisch", "Isst Fleisch", "Vergiss, dass ich nie Fleisch esse"),
    ("Raucht", "Raucht nicht", "Vergiss, dass ich rauche"),
    ("Drinks coffee with sugar", "Drinks coffee without sugar", "Forget that I drink coffee with sugar"),
    ("Drinks coffee without sugar", "Drinks coffee with sugar", "Forget I drink coffee without sugar"),
    ("Takes ibuprofen at 8", "Takes ibuprofen at 9", "Forget that I take ibuprofen at 8"),
    ("Likes dogs", "Does not like dogs", "Please forget that I like dogs"),
    ("Never eats meat", "Eats meat", "Forget that I never eat meat"),
    ("Drinks coffee", "Drinks no coffee", "Forget that I drink coffee"),
]


@pytest.mark.parametrize(("old", "new", "request_text"), CORRECTED)
@pytest.mark.parametrize("named", ["the old fact", "the new fact", "das"])
def test_what_was_corrected_before_is_not_taken_for_what_took_its_place(
    old: str, new: str, request_text: str, named: str
) -> None:
    talk = Talk(old)
    talk.correct(new, old)
    what = {"the old fact": old, "the new fact": new, "das": "das"}[named]

    result = talk.forget(request_text, what)

    assert talk.facts == {new}
    assert (result.ok, result.say) == (False, ALREADY_REPLACED)
    # Whoever asks to forget something hears nothing more of it from an old quote either.
    assert not talk.quoted


@pytest.mark.parametrize(("old", "new", "request_text"), CORRECTED)
@pytest.mark.parametrize("named", ["the old fact", "the new fact"])
def test_a_fact_that_says_the_opposite_stays_without_a_correction_before(
    old: str, new: str, request_text: str, named: str
) -> None:
    # As after a restart: only the new fact is known, and nothing of the conversation.
    talk = Talk(new)

    result = talk.forget(request_text, old if named == "the old fact" else new)

    assert talk.facts == {new}
    assert (result.ok, result.say) == (False, NOT_STORED_SO)
    assert not talk.quoted


@pytest.mark.parametrize(("old", "_new", "request_text"), CORRECTED)
def test_the_statement_itself_is_still_forgotten(old: str, _new: str, request_text: str) -> None:
    talk = Talk(old)
    assert talk.forget(request_text, old).say == f"Okay, vergessen: {old}."
    assert talk.facts == set()


@pytest.mark.parametrize("what", [SWEET, PLAIN, "Kaffee", "das"])
def test_a_similar_fact_does_not_go_instead(what: str) -> None:
    talk = Talk(MILK, SWEET)
    talk.correct(PLAIN, SWEET)
    talk.forget("Vergiss, dass ich Kaffee mit Zucker trinke", what)
    assert talk.facts == {MILK, PLAIN}


@pytest.mark.parametrize(
    ("old", "new", "request_text"),
    [
        ("Wohnt in Bern", "Wohnt in Basel", "Vergiss, dass ich in Bern wohne"),
        ("Mag Tee", "Mag Kakao", "Vergiss das mit dem Tee"),
        ("Lives in Bern", "Lives in Basel", "Forget that I live in Bern"),
    ],
)
@pytest.mark.parametrize("named", ["the old fact", "the new fact"])
def test_other_words_that_were_replaced_in_the_conversation_do_not_mean_the_new_fact(
    old: str, new: str, request_text: str, named: str
) -> None:
    talk = Talk(old)
    talk.correct(new, old)
    result = talk.forget(request_text, old if named == "the old fact" else new)
    assert talk.facts == {new} and result.say == ALREADY_REPLACED


@pytest.mark.parametrize("corrected", [True, False])
@pytest.mark.parametrize(
    ("text", "what"),
    [
        # Only what it is about, not what is true of it.
        ("Vergiss das mit dem Kaffee", "Kaffee"),
        ("Vergiss das mit dem Kaffee", PLAIN),
        ("Vergiss das mit dem Zucker", "Zucker"),
        ("Vergiss, was ich über Zucker gesagt habe", "Zucker"),
        ("Vergiss, was ich über den Kaffee gesagt habe", PLAIN),
        ("Forget what I said about the Kaffee", PLAIN),
        # The fact in its own words, inflected, and as speech recognition may write it.
        ("Vergiss, dass ich Kaffee ohne Zucker trinke", PLAIN),
        ("Vergiss, dass ich den Kaffee immer ohne Zucker getrunken habe", PLAIN),
        ("Vergiss dass ich Kaffe ohne Zuker trinke", PLAIN),
        # Less than the fact says, and no more.
        ("Vergiss, dass ich Kaffee trinke", PLAIN),
    ],
)
def test_what_does_not_say_the_opposite_is_still_forgotten(text: str, what: str, corrected: bool) -> None:
    talk = Talk(SWEET if corrected else PLAIN)
    if corrected:
        talk.correct(PLAIN, SWEET)
    assert talk.forget(text, what).say == f"Okay, vergessen: {PLAIN}."
    assert talk.facts == set()


@pytest.mark.parametrize("text", ["Vergiss das", "Vergiss das bitte wieder.", "Forget that"])
@pytest.mark.parametrize("what", ["das", PLAIN])
def test_das_right_after_a_correction_means_the_new_fact(text: str, what: str) -> None:
    talk = Talk(SWEET)
    talk.correct(PLAIN, SWEET)
    assert talk.forget(text, what).say == f"Okay, vergessen: {PLAIN}."


@pytest.mark.parametrize("first", ["remember", "forget"])
def test_a_correction_in_the_same_sentence_still_works(first: str) -> None:
    talk = Talk(MILK, SWEET)
    calls = [remember(PLAIN, SWEET), ("forget", {"what": SWEET})]
    talk.say(
        "Vergiss, dass ich Kaffee mit Zucker trinke, ich trinke ihn ohne Zucker.",
        *(calls if first == "remember" else calls[::-1]),
    )
    assert talk.facts == {MILK, PLAIN}


ASKED = [
    "vergiss dass ich kaffee mit zucker trinke",
    "Vergiss meinen Kaffee mit Zucker",
    "Das mit dem Kaffee mit Zucker soll weg",
    "Dass ich Kaffee mit Zucker trinke, kannst du vergessen",
    "Lösch bitte, dass ich Kaffee mit Zucker trinke",
    "Merk dir nicht, dass ich Kaffee mit Zucker trinke",
    "Ich will, dass du vergisst, dass ich Kaffee mit Zucker trinke",
    "Ich trinke Kaffee mit Zucker, das kannst du vergessen",
]


@pytest.mark.parametrize(
    ("text", "fact", "gone"),
    [
        # What is said besides is what holds now, not what is to be forgotten.
        ("Vergiss das mit dem Kaffee, ich trinke ihn ohne Zucker.", SWEET, True),
        ("Ich trinke Kaffee mit Zucker. Vergiss das.", SWEET, True),
        ("Ich trinke Kaffee mit Zucker. Vergiss das.", PLAIN, False),
        # Each part of a list is about its own fact.
        ("Vergiss, dass ich Kaffee mit Zucker und Tee ohne Zucker trinke", "Trinkt Tee ohne Zucker", True),
        ("Vergiss, dass ich Kaffee mit Zucker und Tee ohne Zucker trinke", PLAIN, False),
        # The same thing said in another way.
        ("Vergiss, dass ich nie Kaffee trinke", "Trinkt keinen Kaffee", True),
        ("Vergiss, dass ich Kaffee nicht mit Zucker trinke", PLAIN, True),
        ("Vergiss, dass ich nicht nur Tee trinke", "Trinkt Tee", True),
        ("Forget that I don't like dogs", "Does not like dogs", True),
        ("Forget that I drink coffee with no sugar", "Drinks coffee without sugar", True),
        # A "nicht" of one half does not reach the other, but one before "oder" does.
        ("Vergiss, dass ich Tee trinke", "Trinkt Tee, aber keinen Kaffee", True),
        ("Vergiss, dass ich Kaffee trinke", "Trinkt Tee, aber keinen Kaffee", False),
        ("Vergiss, dass ich Fisch esse", "Isst kein Fleisch oder Fisch", False),
        # Numbers: one of two, none, the same ones of other things, and one of them as a word.
        ("Vergiss, dass ich um 8 Uhr Ibuprofen nehme", "Nimmt um 8 und um 20 Uhr Ibuprofen", True),
        ("Vergiss, dass ich Ibuprofen nehme", "Nimmt um 8 Uhr Ibuprofen", True),
        ("Vergiss, dass ich um 8 Uhr 2 Tabletten nehme", "Nimmt um 2 Uhr 8 Tabletten", False),
        ("Vergiss, dass ich um neun Uhr Ibuprofen nehme", "Nimmt um 8 Uhr Ibuprofen", False),
        ("Vergiss, dass ich um 9 Uhr Ibuprofen nehme", "Nimmt um acht Uhr Ibuprofen", False),
        ("Vergiss, dass ich Katzen habe", "Hat 2 Katzen", True),
        ("Vergiss das mit dem Termin um 8 Uhr", "Hat um 9 Uhr einen Termin", False),
        ("Vergiss, dass es im Keller -5 Grad hat", "Der Keller hat 5 Grad", False),
        ("Vergiss, dass mein Sohn 8 Jahre alt ist", "Sohn Tim ist 9 Jahre alt", False),
        ("Vergiss, dass wir am 12. Mai in die Ferien fahren", "Fährt am 12. Mai in die Ferien", True),
        ("Vergiss, dass wir am 12. Mai in die Ferien fahren", "Fährt am 14. Mai in die Ferien", False),
        ("Ich habe Ferien bis am 12. Vergiss das mit dem Kaffee.", SWEET, True),
        # Other ways to ask, also without punctuation.
        *((text, fact, fact == SWEET) for fact in (SWEET, PLAIN) for text in ASKED),
        ("Forget that Tom drinks coffee with sugar", "Tom drinks coffee without sugar", False),
        ("Forget what I said about coffee with sugar", "Drinks coffee without sugar", False),
        ("Don't remember that I play tennis", "Plays tennis", True),
        ("Don't remember that I play tennis", "Does not play tennis", False),
        ("Vergiss das mit der Katze und mit dem Hund", "Hat keinen Hund", True),
        ("Vergiss, dass ich in Bern wohne", "Wohnt nicht in Bern", False),
    ],
)
def test_which_statements_contradict_a_fact(text: str, fact: str, gone: bool) -> None:
    talk = Talk(fact)
    talk.forget(text, fact)
    assert talk.facts == (set() if gone else {fact})


@pytest.mark.parametrize("text", ["", "Vergiss alles über mich", "Vergiss das mit dem Kaffee"])
def test_a_request_without_a_statement_contradicts_nothing(text: str) -> None:
    request = read_request(text)
    assert not any(request.contradicts(fact) for fact in (SWEET, PLAIN, "Trinkt keinen Kaffee"))
