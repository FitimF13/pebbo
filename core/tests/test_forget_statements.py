"""A request to forget a whole statement deletes no fact that says the opposite (decision 167).

"Vergiss, dass ich Kaffee mit Zucker trinke" shares every word but one with "Trinkt Kaffee ohne
Zucker", which is what a correction left in its place. Synthetic data, no model.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from test_kept_context import Chat, chat
from test_turn_speakers import Decisions, Room, decisions, scene

from pebbo.store import QUOTED_SUMMARY, Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.memory import ALREADY_REPLACED, ASK_FIRST, NOT_STORED_SO, ONE_AT_A_TIME
from pebbo.tools.registry import ToolContext, ToolResult
from pebbo.voice import sentences
from pebbo.voice.forgetting import read_request
from pebbo.voice.session import ConversationState

__all__ = ["chat", "decisions"]  # Fixtures.

SWEET, PLAIN, MILK = "Trinkt Kaffee mit Zucker", "Trinkt Kaffee ohne Zucker", "Trinkt Kaffee mit Milch"


class Talk:
    """One person's conversation. Each sentence is decided on after the one before."""

    def __init__(self, *facts: str, path: Path | str = ":memory:") -> None:
        self.store = Store(path)
        self.sara: Person = next(iter(self.store.people()), None) or self.store.add_person("Sara", "owner")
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
        (
            "Trinkt Kaffee mit viel Zucker",
            "Trinkt Kaffee mit wenig Zucker",
            "Vergiss, dass ich Kaffee mit viel Zucker trinke",
        ),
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
        # The fact in its own words, and inflected.
        ("Vergiss, dass ich Kaffee ohne Zucker trinke", PLAIN),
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
        ("Vergiss, dass ich Tee, aber keinen Kaffee trinke", "Trinkt Tee, aber keinen Kaffee", True),
        ("Vergiss, dass ich Kaffee trinke", "Trinkt Tee, aber keinen Kaffee", False),
        ("Vergiss, dass ich Fisch esse", "Isst kein Fleisch oder Fisch", False),
        # Numbers: one of two, none, the same ones of other things, and one of them as a word.
        ("Vergiss, dass ich um 8 und um 20 Uhr Ibuprofen nehme", "Nimmt um 8 und um 20 Uhr Ibuprofen", True),
        ("Vergiss, dass ich um 8 Uhr Ibuprofen nehme", "Nimmt um 8 und um 20 Uhr Ibuprofen", False),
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


# (what is stored, a request to forget something else in its place)
OTHER_WORDS = [
    ("Wohnt in Basel", "Vergiss, dass ich in Bern wohne"),
    ("Wohnt in Basel", "Vergiss bitte, dass ich jetzt in Bern wohne."),
    ("Wohnt in Basel", "Vergiss, dass ich in Bern gewohnt habe"),
    ("Wohnt in Basel", "Vergiss, dass ich in Bern wohne, ich wohne jetzt in Basel."),
    ("Wohnt in Basel", "Vergiss, dass ich in Bern wohne. Ich wohne in Basel."),
    ("Schwester heisst Mia", "Vergiss, dass meine Schwester Lea heisst"),
    ("Schwester heisst Mia", "Merk dir nicht, dass meine Schwester Lea heisst"),
    ("Bruder Tom wohnt in Basel", "Vergiss, dass mein Bruder Tim in Basel wohnt"),
    # Words that mean the opposite, and numbers in words.
    ("Hasst Hunde", "Vergiss, dass ich Hunde mag"),
    ("Mag Hunde", "Vergiss, dass ich Hunde hasse"),
    ("Hat einen Hund", "Vergiss, dass ich Hunde mag"),
    ("Mag Hunde", "Vergiss, dass ich einen Hund habe"),
    ("Nimmt um neun Uhr Ibuprofen", "Vergiss, dass ich um acht Uhr Ibuprofen nehme"),
    ("Sohn Tim ist 9", "Vergiss, dass mein Sohn Tim acht ist"),
    ("Fährt im Juli nach Wien", "Vergiss, dass ich im Mai nach Wien fahre"),
    ("Trinkt Kaffee mit Milch", "Vergiss, dass ich Kaffee mit Zucker trinke"),
    ("Lives in Basel", "Forget that I live in Bern"),
    ("Sister is called Mia", "Forget that my sister is called Lea"),
    ("Sister is called Mia", "Forget my sister is called Lea"),
    ("Hates dogs", "Please forget that I like dogs"),
    ("Takes ibuprofen at nine", "Forget that I take ibuprofen at eight"),
    # Only the sentence says more.
    ("Hat einen Hund", "Vergiss, dass ich Angst vor Hunden habe"),
    ("Hat einen Hund", "Vergiss, dass mein Hund krank ist"),
    ("Has a dog", "Forget that I have a fear of dogs"),
    ("Trinkt Kaffee", "Vergiss, dass ich jeden Tag Kaffee trinke"),
    ("Wohnt in Basel", "Vergiss, dass ich in Bern und in Basel wohne"),
    # What stands in a list may depend on what comes before it, or on the verb after it.
    ("Hat eine Katze", "Vergiss, dass ich Angst vor Hunden und Katzen habe"),
    ("Trinkt Milch", "Vergiss, dass ich Kaffee mit Zucker und Milch trinke"),
    ("Mag Hunde", "Vergiss, dass ich Hunde und Katzen hasse"),
    ("Likes milk", "Forget that I drink coffee with sugar and milk"),
    ("Tochter Mia spielt Tennis", "Vergiss, dass meine Tochter Mia und mein Sohn Tim Fussball spielen"),
    ("Bruder wohnt in Basel", "Vergiss, dass mein Bruder, der in Bern wohnt, krank ist"),
    ("Hat Angst vor Hunden", "Vergiss, dass mein Bruder krank ist und Angst vor Hunden hat"),
    ("Brother lives in Basel", "Forget that my brother and my sister live in Bern"),
    ("Wohnt in Basel", "Vergiss, dass ich in Bern wohne, weil ich in Basel wohne"),
    # A word that is only like another one, or a part of it, in both directions.
    ("Bruder heisst Martin", "Vergiss, dass mein Bruder Martina heisst"),
    ("Schwester heisst Martina", "Vergiss, dass meine Schwester Martin heisst"),
    ("Trinkt Kaffee zuckerfrei", "Vergiss, dass ich Kaffee mit Zucker trinke"),
    ("Trinkt Kaffee mit Zucker", "Vergiss, dass ich Kaffee zuckerfrei trinke"),
    ("Mag den Nachbarn", "Vergiss, dass ich die Nachbarin mag"),
    ("Mag die Nachbarin", "Vergiss, dass ich den Nachbarn mag"),
    ("Bruder heisst Martin", "Mein Bruder heisst Martina. Vergiss das."),
    # English without "that".
    ("Tom likes coffee", "Forget Tom likes tea"),
    ("Tom plays football", "Forget Tom plays tennis"),
    ("Tom has a cat", "Forget Tom has a dog"),
    ("Tom lives in Bern", "Forget Tom lives in Bern with Anna"),
    # Names and things that differ in no more than an ending.
    ("Simone trinkt Tee", "Vergiss, dass Simon Tee trinkt"),
    ("Simon trinkt Tee", "Vergiss, dass Simone Tee trinkt"),
    ("Schwester heisst Jane", "Vergiss, dass mein Bruder Jan heisst"),
    ("Freund heisst Jan", "Vergiss, dass mein Freund Jane heisst"),
    ("Julian trinkt Tee", "Vergiss, dass Julia Tee trinkt"),
    ("Andreas mag Tee", "Vergiss, dass Andrea Tee mag"),
    ("Mag Reisen", "Vergiss, dass ich Reis mag"),
    ("Mag Reis", "Vergiss, dass ich Reisen mag"),
    ("Jane likes tea", "Forget that Jan likes tea"),
    ("Hat einen Hund", "Vergiss, dass ich Hunde habe"),
    ("Hat Schmerzen in der Schulter", "Vergiss, dass ich Schmerzen in der Schule habe"),
    ("Mag die neue Küche", "Vergiss, dass ich Kuchen mag"),
    ("Liegt im Spital", "Vergiss, dass ich gelogen habe"),
    # Small words that make another statement of it.
    ("Nimmt die Tabletten nach dem Essen", "Vergiss, dass ich die Tabletten vor dem Essen nehme"),
    ("Takes the pills after lunch", "Forget that I take the pills before lunch"),
    ("Trinkt Kaffee mit wenig Zucker", "Vergiss, dass ich Kaffee mit viel Zucker trinke"),
    ("Ist gegen die Initiative", "Vergiss, dass ich für die Initiative bin"),
    ("Spielt Tennis", "Vergiss, dass ich heute Tennis spiele"),
    ("Spielt Tennis", "Vergiss, dass ich morgen Tennis spiele"),
    ("Plays tennis", "Forget that I play tennis today"),
    ("Trinkt Kaffee mit Zucker", "Vergiss, dass ich gestern Kaffee getrunken habe"),
    ("Trinkt Kaffee", "Vergiss, dass ich Kaffee getrunken habe"),
    ("Wohnt in Bern", "Vergiss, dass ich in Bern gewohnt habe"),
    ("Wohnt in Bern", "Vergiss, dass ich gestern in Bern war"),
    ("Lives in Bern", "Forget that I was in Bern yesterday"),
    # Another verb.
    ("Ist allergisch gegen Ibuprofen", "Vergiss, dass ich Ibuprofen nehme"),
    ("Is allergic to ibuprofen", "Forget that I take ibuprofen"),
    ("Ist allergisch gegen Katzen", "Vergiss, dass ich eine Katze habe"),
    ("Is allergic to cats", "Forget that I have a cat"),
    ("Hat Angst vor Hunden", "Vergiss, dass ich einen Hund habe"),
    ("Lernt Französisch", "Vergiss, dass ich Französisch kann"),
    ("Hat eine Lehrerin", "Vergiss, dass ich Lehrerin bin"),
    ("Tochter ist krank", "Vergiss, dass ich eine Tochter habe"),
    # Somebody else.
    ("Bruder wohnt in Bern", "Vergiss, dass ich in Bern wohne"),
    ("Brother lives in Bern", "Forget that I live in Bern"),
    ("Wohnt in Bern", "Vergiss, dass mein Bruder in Bern wohnt"),
    ("Tochter Mia hat eine Nussallergie", "Vergiss, dass ich eine Nussallergie habe"),
    ("Anna mag Tom", "Vergiss, dass Tom Anna mag"),
    ("Anna likes Tom", "Forget that Tom likes Anna"),
    ("Tom mag Pizza", "Vergiss, dass ich Tom mag"),
    ("Tom likes pizza", "Forget that I like Tom"),
    # One is not two.
    ("Hat zwei Kinder", "Vergiss, dass ich ein Kind habe"),
    ("Hat 2 Katzen", "Vergiss, dass ich eine Katze habe"),
    ("Has two dogs", "Forget that I have a dog"),
    # The fact lists more than what is to be forgotten.
    ("Hat einen Hund und eine Katze", "Vergiss, dass ich einen Hund habe"),
    ("Hat einen Hund und eine Katze", "Vergiss, dass ich eine Katze habe"),
    ("Mag Tee, Kaffee und Milch", "Vergiss, dass ich Tee und Kaffee mag"),
    ("Trinkt Tee sowie Kaffee", "Vergiss, dass ich Tee trinke"),
    ("Has a dog and a cat", "Forget that I have a dog"),
    ("Tom likes tea and coffee", "Forget Tom likes tea"),
]


@pytest.mark.parametrize(("fact", "text"), OTHER_WORDS)
@pytest.mark.parametrize("named", ["the fact", "the request", "das"])
def test_a_fact_that_says_something_else_stays(fact: str, text: str, named: str) -> None:
    talk = Talk()
    talk.say("Merk dir das.", remember(fact))
    result = talk.forget(text, {"the fact": fact, "the request": text, "das": "das"}[named])
    assert talk.facts == {fact}
    assert not result.ok and "vergessen:" not in result.say
    assert not talk.quoted


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize(
    ("old", "new", "text"),
    [
        ("Wohnt in Bern", "Wohnt in Basel", "Vergiss, dass ich in Bern wohne"),
        ("Schwester heisst Lea", "Schwester heisst Mia", "Vergiss, dass meine Schwester Lea heisst"),
        ("Lives in Bern", "Lives in Basel", "Forget that I live in Bern"),
        ("Hat Angst vor Hunden", "Hat einen Hund", "Vergiss, dass ich Angst vor Hunden habe"),
    ],
)
def test_a_correction_from_an_earlier_conversation_stays(
    tmp_path: Path, old: str, new: str, text: str, restart: bool
) -> None:
    talk = Talk(old, path=tmp_path / "pebbo.db")
    talk.correct(new, old)
    if restart:
        talk.store.close()
        talk = Talk(path=tmp_path / "pebbo.db")
    else:
        talk.state.reset()

    result = talk.forget(text, new)

    assert talk.facts == {new} and result.say == f"{NOT_STORED_SO} {ASK_FIRST}"
    # In the words of the stored fact it works.
    assert talk.forget(f"{text.split(' that ')[0].split(',')[0]}: {new}", new).ok
    talk.store.close()


# (what was stored last, a request that means something else, one that means it). The agent names the fact.
OTHER_FACTS = [
    ("Wohnt in Basel", "Vergiss, dass ich in Bern wohne.", "Vergiss, dass ich in Basel wohne."),
    ("Hat einen Hund", "Vergiss, dass ich Angst vor Hunden habe.", "Vergiss, dass ich einen Hund habe."),
    # "Das" is what the sentence itself says.
    ("Hat einen Hund", "Ich habe Angst vor Hunden. Vergiss das.", "Ich habe einen Hund. Vergiss das."),
    ("Hat einen Hund", "Vergiss das, ich habe Angst vor Hunden.", "Vergiss das."),
    ("Wohnt in Bern", "Ich war gestern in Bern. Vergiss das.", "Ich wohne in Bern. Vergiss das."),
    ("Bruder heisst Martin", "Meine Schwester heisst Martina. Vergiss das.", "Vergiss das bitte."),
    (
        "Hat eine Katze",
        "Ich habe Angst vor Hunden und Katzen. Vergiss das.",
        "Ich habe eine Katze. Vergiss das.",
    ),
    ("Has a dog", "I'm afraid of dogs. Forget that.", "I have a dog. Forget that."),
    # What a topic is about stands in front of "vor" or "beim".
    ("Hat einen Hund", "Vergiss meine Angst vor Hunden.", "Vergiss meinen Hund."),
    ("Hat einen Hund", "Vergiss das mit meiner Angst vor Hunden.", "Vergiss das mit den Hunden."),
    ("Hat eine Katze", "Vergiss meine Angst vor Hunden und Katzen.", "Vergiss das mit der Katze."),
    ("Zahnarzt heisst Meier", "Vergiss den Termin beim Zahnarzt.", "Vergiss das mit dem Zahnarzt."),
    ("Trinkt Milch", "Vergiss das mit dem Kaffee mit Milch.", "Vergiss das mit der Milch."),
    (
        "Schwester heisst Mia",
        "Vergiss den Geburtstag meiner Schwester.",
        "Vergiss, wie meine Schwester heisst.",
    ),
    ("Sister is called Mia", "Forget my sister's birthday.", "Forget what my sister is called."),
    ("Hat Schmerzen in der Schulter", "Vergiss das mit der Schule.", "Vergiss das mit der Schulter."),
    ("Chefin heisst Müller", "Vergiss das mit dem Müll.", "Vergiss das mit der Chefin."),
    ("Has a dog", "Forget my fear of dogs.", "Forget my dog."),
    ("Has a dog", "Forget what I said about my fear of dogs.", "Forget what I said about my dog."),
    # Names and things that differ in no more than an ending.
    ("Simone trinkt Tee", "Vergiss, dass Simon Tee trinkt.", "Vergiss, dass Simone Tee trinkt."),
    ("Simone trinkt Tee", "Vergiss das mit Simon.", "Vergiss das mit Simone."),
    ("Jan likes tea", "Forget what I said about Jane.", "Forget what I said about Jan."),
    ("Mag Reisen", "Vergiss, dass ich Reis mag.", "Vergiss, dass ich Reisen mag."),
    ("Tom lives in Bern", "Forget Tom lives in Bern with Anna.", "Forget Tom lives in Bern."),
    # The fact lists more.
    (
        "Hat einen Hund und eine Katze",
        "Vergiss, dass ich einen Hund habe.",
        "Vergiss, dass ich einen Hund und eine Katze habe.",
    ),
    (
        "Hat einen Hund und eine Katze",
        "Vergiss das mit dem Hund.",
        "Vergiss das mit dem Hund und der Katze.",
    ),
    # A small word, another verb, somebody else.
    (
        "Nimmt die Tabletten nach dem Essen",
        "Vergiss, dass ich die Tabletten vor dem Essen nehme.",
        "Vergiss, dass ich die Tabletten nach dem Essen nehme.",
    ),
    (
        "Ist allergisch gegen Ibuprofen",
        "Vergiss, dass ich Ibuprofen nehme.",
        "Vergiss, dass ich allergisch gegen Ibuprofen bin.",
    ),
    (
        "Bruder wohnt in Bern",
        "Vergiss, dass ich in Bern wohne.",
        "Vergiss, dass mein Bruder in Bern wohnt.",
    ),
]


@pytest.mark.parametrize(("fact", "other", "same"), OTHER_FACTS)
def test_a_spoken_request_about_something_else_deletes_nothing(
    decisions: Decisions, fact: str, other: str, same: str
) -> None:
    async def play(room: Room) -> None:
        await room.ask(room.sara.id, "Merk dir das.", [remember(fact)])
        calls = [("forget", {"what": fact})]
        (said,) = await room.ask(room.sara.id, other, calls)
        assert said.endswith((ASK_FIRST, ONE_AT_A_TIME)) and fact in room.facts(room.sara)
        await room.ask(room.sara.id, "Merk dir das.", [remember(fact)])
        assert await room.ask(room.sara.id, same, calls) == [f"Okay, vergessen: {fact}."]

    scene(play, decisions)


@pytest.mark.parametrize(("fact", "other", "same"), OTHER_FACTS)
def test_a_written_request_about_something_else_deletes_nothing(
    chat: Chat, fact: str, other: str, same: str
) -> None:
    def facts() -> list[str]:
        return [m.text for m in chat.store.facts(chat.sara.id)]

    call = ("forget", {"what": fact})
    chat.write("Merk dir das.", remember(fact))
    chat.write(other, call)
    assert facts() == [fact]
    chat.write("Merk dir das.", remember(fact))
    chat.write(same, call)
    assert facts() == []


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize(("fact", "other", "_same"), OTHER_FACTS)
def test_nothing_else_is_deleted_in_a_later_conversation(
    tmp_path: Path, fact: str, other: str, _same: str, restart: bool
) -> None:
    talk = Talk(path=tmp_path / "pebbo.db")
    talk.say("Merk dir das.", remember(fact))
    if restart:
        talk.store.close()
        talk = Talk(path=tmp_path / "pebbo.db")
    else:
        talk.state.reset()
    assert not talk.forget(other, fact).ok and not talk.forget(other, "das").ok
    assert talk.facts == {fact}
    talk.store.close()


@pytest.mark.parametrize(
    "text",
    [
        "Vergiss das.",
        "Forget that.",
        "Nein, falsch. Vergiss das.",
        "Tut mir leid, vergiss das.",
        # What is said about it, or why, is not what is to be forgotten.
        "Das stimmt nicht. Vergiss das.",
        "Das war ein Witz. Vergiss das.",
        "Es war gelogen, vergiss das.",
        "Das ist falsch, vergiss das bitte.",
        "Vergiss das, das war ein Witz.",
        "Vergiss das, ich habe mich versprochen.",
        "Ich habe mich versprochen. Vergiss das.",
        "Vergiss das, ich war müde.",
        "That was a joke. Forget that.",
        "It's wrong, forget that.",
        "Forget that, I was wrong.",
        # The fact itself.
        "Ich habe einen Hund. Vergiss das.",
        "Vergiss: Hat einen Hund.",
    ],
)
@pytest.mark.parametrize("what", ["das", "Hat einen Hund"])
def test_das_still_means_what_was_stored_last(text: str, what: str) -> None:
    talk = Talk()
    talk.say("Ich habe einen Hund.", remember("Hat einen Hund"))
    assert talk.forget(text, what).say == "Okay, vergessen: Hat einen Hund."


@pytest.mark.parametrize(
    ("fact", "text"),
    [
        # Only the fact says more.
        ("Trinkt Kaffee mit Zucker", "Vergiss, dass ich Kaffee trinke"),
        ("Hat einen Hund namens Rex", "Vergiss, dass ich einen Hund habe"),
        ("Wohnt in Basel", "Vergiss, dass ich in Basel wohne, ich ziehe nämlich um"),
        # What goes on after it is another request.
        ("Plays tennis", "Forget that I play tennis and turn off the light"),
        # The same words in another form, also of verbs that change their vowel.
        ("Isst gern Fisch am Freitag", "Vergiss, dass ich gern Fisch esse"),
        ("Fährt mit dem Zug zur Arbeit", "Vergiss, dass ich mit dem Zug fahre"),
        ("Liest abends Krimis", "Vergiss, dass ich Krimis lese"),
        ("Trinkt morgens Tee", "Vergiss, dass ich Tee trinke"),
        ("Arbeitet als Lehrer", "Vergiss, dass ich als Lehrer arbeite"),
        ("Sammelt alte Briefmarken", "Vergiss, dass ich Briefmarken sammle"),
        ("Fürchtet sich vor Hunden", "Vergiss, dass ich mich vor Hunden fürchte"),
        ("Hilft Tom im Garten", "Vergiss, dass ich Tom helfe"),
        ("Trägt eine Brille zum Lesen", "Vergiss, dass ich eine Brille trage"),
        # Several things at once.
        ("Hat einen Hund", "Vergiss, dass ich einen Hund und eine Katze habe"),
        ("Hat eine Katze", "Vergiss, dass ich einen Hund und eine Katze habe"),
        ("Trinkt Tee", "Vergiss, dass ich Kaffee, Tee und Milch trinke"),
        ("Hat Angst vor Hunden", "Vergiss, dass ich krank bin und Angst vor Hunden habe"),
        ("Isst gern Nüsse", "Vergiss, dass ich gern Nüsse esse"),
        ("Nimmt um 8 Uhr Ibuprofen", "Vergiss, dass ich um 8 Uhr Ibuprofen nehme"),
        ("Has a peanut allergy", "Forget my peanut allergy"),
        ("Hat einen Hund und eine Katze", "Vergiss, dass ich einen Hund und eine Katze habe"),
        ("Hat einen Hund und eine Katze", "Vergiss, dass ich eine Katze habe und dass ich einen Hund habe"),
        ("Hat Angst vor grossen Hunden", "Vergiss, dass ich vor Hunden Angst habe"),
        ("Arbeitet im Garten", "Vergiss, dass ich im Garten arbeite"),
        ("Simone trinkt Tee", "Vergiss, dass Simone Tee trinkt"),
        ("Watches crime series", "Forget that I watch crime series"),
        ("Geburtstag ist am 12. Mai", "Vergiss, dass ich am 12. Mai Geburtstag habe"),
        ("Studies law", "Forget that I study law"),
        ("War in den Ferien", "Vergiss, dass wir in den Ferien waren"),
        ("Alarm code is 4711", "Forget my alarm code"),
        ("Tom likes black tea", "Forget Tom likes tea"),
        # A subject is no statement.
        ("Schwester heisst Mia", "Vergiss, wie meine Schwester heisst"),
        ("Schwester heisst Mia", "Vergiss das mit meiner Schwester und Lea"),
        ("Trinkt Kaffee ohne Zucker", "Vergiss, dass ich dir von meinem Kaffee erzählt habe"),
        ("Trinkt Kaffee ohne Zucker", "Forget that I told you about the Kaffee"),
    ],
)
def test_a_statement_about_the_same_is_still_forgotten(fact: str, text: str) -> None:
    talk = Talk(fact)
    assert talk.forget(text, fact).say == f"Okay, vergessen: {fact}."


@pytest.mark.parametrize(
    ("fact", "text"),
    [
        ("Mag Tennis", "Vergiss, dass ich gern Tennis spiele"),
        ("Loves dogs", "Forget that I like dogs"),
        ("Trinkt Kaffee ohne Zucker", "Vergiss, dass ich jeden Tag Kaffee trinke"),
        ("Trinkt Kaffee", "Vergiss, dass ich Kaffee mit Zucker trinke"),
        # What several people or places have in common may be more than what one of them does.
        ("Tochter Mia spielt Fussball", "Vergiss, dass meine Tochter Mia und mein Sohn Tim Fussball spielen"),
        ("Wohnt in Bern", "Vergiss, dass ich in Bern, Basel und Wien wohne"),
        ("Spielt Fussball", "Vergiss, dass ich gern Fussball spiele"),
        ("Isst gern Nüsse", "Vergiss, dass ich gern eine Nuss esse"),
        ("Mag Kaffee ohne Zucker", "Vergiss, dass ich Kaffee ohne Zucker trinke"),
        # As speech recognition may write it: that could be another word or name just as well.
        ("Trinkt Kaffee ohne Zucker", "Vergiss dass ich Kaffe ohne Zuker trinke"),
        ("Ist allergisch gegen Nüsse", "Vergiss, dass ich eine Allergie gegen Nüsse habe"),
    ],
)
def test_a_paraphrase_is_asked_about(fact: str, text: str) -> None:
    """The price of the rule: whether other words mean the same is not known."""
    talk = Talk(fact)
    assert talk.forget(text, fact).say == f"{NOT_STORED_SO} {ASK_FIRST}"
    assert talk.facts == {fact}


def test_a_wrongly_named_fact_does_not_lead_to_a_wrong_answer() -> None:
    talk = Talk("Wohnt in Basel", "Wohnt in Bern")
    result = talk.forget("Vergiss, dass ich in Bern wohne", "Wohnt in Basel")
    # What was meant is stored, so Pebbo does not say that it is not. It asks to hear it again.
    assert talk.facts == {"Wohnt in Basel", "Wohnt in Bern"} and NOT_STORED_SO not in result.say
    assert talk.forget("Vergiss, dass ich in Bern wohne", "Wohnort Bern").ok
    assert talk.facts == {"Wohnt in Basel"}


@pytest.mark.parametrize(
    ("fact", "text", "gone"),
    [
        # Only alike.
        ("Bruder heisst Martin", "Vergiss das mit Martina", False),
        ("Schwester heisst Martina", "Vergiss das mit Martin", False),
        ("Mag den Nachbarn", "Vergiss das mit der Nachbarin", False),
        # The word itself, inflected or as a part of another one.
        ("Bruder heisst Martin", "Vergiss das mit Martin", True),
        ("Mag den Nachbarn", "Vergiss das mit den Nachbarn", True),
        ("Spielt Fussball", "Vergiss das mit dem Fussballtraining", True),
        ("Hat am Dienstag Fussballtraining", "Vergiss das mit dem Fussball", True),
        # Without "der" or "mein" it may be a name, and only the same word counts.
        ("Schwester heisst Simone", "Vergiss das mit Simon", False),
        ("Bruder heisst Jan", "Forget what I said about Jane", False),
        ("Mag Reisen", "Vergiss das mit Reis", False),
        ("Hat am Dienstag Fussballtraining", "Vergiss das mit Fussball", True),
        ("Hat einen Hund", "Vergiss das mit den Hunden", True),
        ("Hat einen Hund", "Vergiss das mit dem kleinen Hund", True),
        # What it is about, and not what comes after "vor" or "beim".
        ("Hat einen Hund", "Vergiss meine Angst vor Hunden", False),
        ("Hat eine Katze", "Vergiss meine Angst vor dem Hund und der Katze", False),
        ("Zahnarzt heisst Meier", "Vergiss den Termin beim Zahnarzt", False),
        ("Mag Milch", "Vergiss das mit dem Kaffee mit Milch", False),
        ("Trinkt Kaffee", "Vergiss das mit dem Kaffee mit Milch", True),
        ("Hat Angst vor Hunden", "Vergiss meine Angst vor Hunden", True),
        ("Hat am Montag einen Termin beim Zahnarzt", "Vergiss den Termin beim Zahnarzt", True),
        ("Hat eine Katze", "Vergiss das mit dem Hund und der Katze", True),
        ("Schwester heisst Mia", "Vergiss den Geburtstag meiner Schwester", False),
        ("Schwester hat am 3. Mai Geburtstag", "Vergiss den Geburtstag meiner Schwester", True),
        ("Sister is called Mia", "Forget my sister's birthday", False),
        ("Sister's birthday is on May 3", "Forget my sister's birthday", True),
        # The whole word, not what is left of it without its ending.
        ("Hat Schmerzen in der Schulter", "Vergiss das mit der Schule", False),
        ("Chefin heisst Müller", "Vergiss das mit dem Müll", False),
        ("Raucht", "Vergiss das mit dem Rauchen", True),
        # The fact lists more than the topic, unless it is all about that.
        ("Hat einen Hund und eine Katze", "Vergiss das mit dem Hund", False),
        ("Has a dog and a cat", "Forget about my dog", False),
        ("Hat einen Hund und eine Katze", "Vergiss das mit dem Hund und der Katze", True),
        ("Trinkt Tee und Kaffee", "Vergiss das mit dem Tee und dem Kaffee", True),
        ("Adresse ist Seeweg 1, 3000 Bern", "Vergiss meine Adresse", True),
        ("Tom's address is Seeweg 1, Bern", "Forget Tom's address", True),
        ("Hund ist alt und Katze ist jung", "Vergiss das mit dem Hund", False),
        ("Hund und Katze sind alt", "Vergiss das mit der Katze", False),
        # A topic that only comes with a feeling about it is another topic.
        ("Mag keine laute Musik", "Vergiss meine Abneigung gegen laute Musik", False),
        ("Telefonnummer ist 4711", "Vergiss meine Adresse in Bern und meine Telefonnummer", True),
        ("Hat einen Hund", "Vergiss alles über meinen Hund", True),
        ("Hat einen Hund", "Vergiss die Sache mit dem Hund", True),
    ],
)
def test_a_topic_needs_more_than_a_similar_word(fact: str, text: str, gone: bool) -> None:
    talk = Talk(fact)
    result = talk.forget(text, fact)
    assert result.ok is gone and (gone or ASK_FIRST in result.say)
    assert talk.facts == (set() if gone else {fact})
