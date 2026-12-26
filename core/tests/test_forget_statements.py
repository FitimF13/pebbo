"""Pebbo forgets a fact at once only if the request itself names it in full (decision 167).

Everything else is a question about the one fact that fits best, and only a yes to it deletes that fact
(``test_forget_questions``). Synthetic data, no model.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest
from test_kept_context import Chat, chat
from test_turn_speakers import Decisions, Room, decisions, scene

from pebbo.store import QUOTED_SUMMARY, Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.memory import ALREADY_REPLACED
from pebbo.tools.registry import Consent, ToolContext, ToolResult
from pebbo.voice import sentences
from pebbo.voice.named_fact import says_exactly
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
        # What the second look at the next sentence finds, and what it was asked about.
        self.consent: Consent = "given"
        self.looked_at: list[str] = []

    async def _look_again(self, action: str) -> Consent:
        self.looked_at.append(action)
        return self.consent

    def say(self, text: str, *calls: tuple[str, dict[str, Any]]) -> list[ToolResult]:
        said = sentences.begin(self.state.sentences, text, self.sara.id)
        self.state.person, self.state.by_phone = self.sara, True
        asked = self.state.routines.question
        context = ToolContext(
            self.store, self.sara, self.state, origin="voice", utterance=text, sentence=said
        )
        context.consent = self._look_again
        context.facts_at_decision = self.store.facts(self.sara.id)
        context.remembers = [arguments["text"] for name, arguments in calls if name == "remember"]

        async def run() -> list[ToolResult]:
            return [await self.tools.call(name, arguments, context) for name, arguments in calls]

        results = asyncio.run(run())
        said.settle()
        self.state.routines.moved_on(asked)
        return results

    def correct(self, new: str, old: str) -> None:
        (result,) = self.say(SAID_FOR[new], remember(new, old))
        assert result.outcome == "stored" and old not in self.facts

    def forget(self, text: str, what: str) -> ToolResult:
        (result,) = self.say(text, ("forget", {"what": what}))
        return result

    def yes(self, fact: str) -> ToolResult:
        return self.forget("Ja", fact)

    @property
    def facts(self) -> set[str]:
        return {memory.text for memory in self.store.facts(self.sara.id)}

    @property
    def quoted(self) -> bool:
        return bool(self.store.memories(self.sara.id, kind="summary", source=QUOTED_SUMMARY))


def ask(fact: str) -> str:
    return f"Soll ich «{fact}» vergessen?"


def remember(text: str, replaces: str = "") -> tuple[str, dict[str, Any]]:
    return ("remember", {"text": text, "explicit": True, "replaces": replaces})


# How somebody says of themselves what takes the place of the old fact below. Nothing less replaces it.
SAID_FOR = {
    PLAIN: "Ich trinke Kaffee ohne Zucker.",
    SWEET: "Ich trinke Kaffee mit Zucker.",
    "Nimmt um 9 Uhr Ibuprofen": "Ich nehme um 9 Uhr Ibuprofen.",
    "Nimmt um 8:45 Uhr Ibuprofen": "Ich nehme um 8:45 Uhr Ibuprofen.",
    "Tochter Mia hat am 13. Mai Geburtstag": "Meine Tochter Mia hat am 13. Mai Geburtstag.",
    "Trinkt keinen Kaffee": "Ich trinke keinen Kaffee mehr.",
    "Trinkt Kaffee": "Ich trinke jetzt Kaffee.",
    "Mag Hunde nicht": "Ich mag Hunde nicht.",
    "Isst nie Fleisch": "Ich esse nie Fleisch.",
    "Isst Fleisch": "Ich esse jetzt Fleisch.",
    "Raucht nicht": "Ich rauche nicht mehr.",
    "Drinks coffee without sugar": "I drink coffee without sugar.",
    "Drinks coffee with sugar": "I drink coffee with sugar.",
    "Takes ibuprofen at 9": "I take ibuprofen at 9.",
    "Does not like dogs": "I don't like dogs.",
    "Eats meat": "I eat meat now.",
    "Drinks no coffee": "I drink no coffee.",
}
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

# Ways to ask for the same.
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

# What happens to the fact: it goes at once, Pebbo asks about it, or it asks only as long as the conversation
# lasts, because nothing but "das" says which one is meant.
AT_ONCE, ASKED_FIRST, ONLY_DAS = "at once", "asked first", "only das"
# (what was stored last, a request that means something else, one that means it, what becomes of it then)
OTHER_FACTS = [
    ("Wohnt in Basel", "Vergiss, dass ich in Bern wohne.", "Vergiss, dass ich in Basel wohne.", AT_ONCE),
    (
        "Hat einen Hund",
        "Vergiss, dass ich Angst vor Hunden habe.",
        "Vergiss, dass ich einen Hund habe.",
        AT_ONCE,
    ),
    # "Das" is what the sentence itself says.
    (
        "Hat einen Hund",
        "Ich habe Angst vor Hunden. Vergiss das.",
        "Ich habe einen Hund. Vergiss das.",
        ASKED_FIRST,
    ),
    ("Hat einen Hund", "Vergiss das, ich habe Angst vor Hunden.", "Vergiss das.", ONLY_DAS),
    (
        "Wohnt in Bern",
        "Ich war gestern in Bern. Vergiss das.",
        "Ich wohne in Bern. Vergiss das.",
        ASKED_FIRST,
    ),
    ("Bruder heisst Martin", "Meine Schwester heisst Martina. Vergiss das.", "Vergiss das bitte.", ONLY_DAS),
    (
        "Hat eine Katze",
        "Ich habe Angst vor Hunden und Katzen. Vergiss das.",
        "Ich habe eine Katze. Vergiss das.",
        ASKED_FIRST,
    ),
    ("Has a dog", "I'm afraid of dogs. Forget that.", "I have a dog. Forget that.", ASKED_FIRST),
    # What a topic is about stands in front of "vor" or "beim".
    ("Hat einen Hund", "Vergiss meine Angst vor Hunden.", "Vergiss meinen Hund.", ASKED_FIRST),
    (
        "Hat einen Hund",
        "Vergiss das mit meiner Angst vor Hunden.",
        "Vergiss das mit den Hunden.",
        ASKED_FIRST,
    ),
    (
        "Hat eine Katze",
        "Vergiss meine Angst vor Hunden und Katzen.",
        "Vergiss das mit der Katze.",
        ASKED_FIRST,
    ),
    (
        "Zahnarzt heisst Meier",
        "Vergiss den Termin beim Zahnarzt.",
        "Vergiss das mit dem Zahnarzt.",
        ASKED_FIRST,
    ),
    ("Trinkt Milch", "Vergiss das mit dem Kaffee mit Milch.", "Vergiss das mit der Milch.", ASKED_FIRST),
    (
        "Schwester heisst Mia",
        "Vergiss den Geburtstag meiner Schwester.",
        "Vergiss, wie meine Schwester heisst.",
        ASKED_FIRST,
    ),
    ("Sister is called Mia", "Forget my sister's birthday.", "Forget what my sister is called.", ONLY_DAS),
    (
        "Hat Schmerzen in der Schulter",
        "Vergiss das mit der Schule.",
        "Vergiss das mit der Schulter.",
        ASKED_FIRST,
    ),
    ("Chefin heisst Müller", "Vergiss das mit dem Müll.", "Vergiss das mit der Chefin.", ASKED_FIRST),
    ("Has a dog", "Forget my fear of dogs.", "Forget my dog.", ASKED_FIRST),
    (
        "Has a dog",
        "Forget what I said about my fear of dogs.",
        "Forget what I said about my dog.",
        ASKED_FIRST,
    ),
    # Names and things that differ in no more than an ending.
    ("Simone trinkt Tee", "Vergiss, dass Simon Tee trinkt.", "Vergiss, dass Simone Tee trinkt.", AT_ONCE),
    ("Simone trinkt Tee", "Vergiss das mit Simon.", "Vergiss das mit Simone.", ASKED_FIRST),
    ("Jan likes tea", "Forget what I said about Jane.", "Forget what I said about Jan.", ASKED_FIRST),
    ("Mag Reisen", "Vergiss, dass ich Reis mag.", "Vergiss, dass ich Reisen mag.", AT_ONCE),
    ("Tom lives in Bern", "Forget Tom lives in Bern with Anna.", "Forget Tom lives in Bern.", AT_ONCE),
    # The fact lists more.
    (
        "Hat einen Hund und eine Katze",
        "Vergiss, dass ich einen Hund habe.",
        "Vergiss, dass ich einen Hund und eine Katze habe.",
        AT_ONCE,
    ),
    (
        "Hat einen Hund und eine Katze",
        "Vergiss das mit dem Hund.",
        "Vergiss das mit dem Hund und der Katze.",
        ASKED_FIRST,
    ),
    # A small word, another verb, somebody else.
    (
        "Nimmt die Tabletten nach dem Essen",
        "Vergiss, dass ich die Tabletten vor dem Essen nehme.",
        "Vergiss, dass ich die Tabletten nach dem Essen nehme.",
        ASKED_FIRST,
    ),
    (
        "Ist allergisch gegen Ibuprofen",
        "Vergiss, dass ich Ibuprofen nehme.",
        "Vergiss, dass ich allergisch gegen Ibuprofen bin.",
        AT_ONCE,
    ),
    (
        "Bruder wohnt in Bern",
        "Vergiss, dass ich in Bern wohne.",
        "Vergiss, dass mein Bruder in Bern wohnt.",
        AT_ONCE,
    ),
]

# (what is stored, a request that means it in other words, only names a topic, or means something else)
NOT_IN_FULL = [
    ("Trinkt Kaffee mit Zucker", "Vergiss, dass ich Kaffee trinke"),
    ("Hat einen Hund namens Rex", "Vergiss, dass ich einen Hund habe"),
    ("Wohnt in Basel", "Vergiss, dass ich in Basel wohne, ich ziehe nämlich um"),
    ("Plays tennis", "Forget that I play tennis and turn off the light"),
    ("Isst gern Fisch am Freitag", "Vergiss, dass ich gern Fisch esse"),
    ("Fährt mit dem Zug zur Arbeit", "Vergiss, dass ich mit dem Zug fahre"),
    ("Liest abends Krimis", "Vergiss, dass ich Krimis lese"),
    ("Trinkt morgens Tee", "Vergiss, dass ich Tee trinke"),
    ("Sammelt alte Briefmarken", "Vergiss, dass ich Briefmarken sammle"),
    ("Fürchtet sich vor Hunden", "Vergiss, dass ich mich vor Hunden fürchte"),
    ("Hilft Tom im Garten", "Vergiss, dass ich Tom helfe"),
    ("Trägt eine Brille zum Lesen", "Vergiss, dass ich eine Brille trage"),
    ("Hat einen Hund", "Vergiss, dass ich einen Hund und eine Katze habe"),
    ("Hat eine Katze", "Vergiss, dass ich einen Hund und eine Katze habe"),
    ("Trinkt Tee", "Vergiss, dass ich Kaffee, Tee und Milch trinke"),
    ("Hat Angst vor Hunden", "Vergiss, dass ich krank bin und Angst vor Hunden habe"),
    ("Isst gern Nüsse", "Vergiss, dass ich gern Nüsse esse"),
    ("Nimmt um 8 Uhr Ibuprofen", "Vergiss, dass ich um 8 Uhr Ibuprofen nehme"),
    ("Has a peanut allergy", "Forget my peanut allergy"),
    ("Hat einen Hund und eine Katze", "Vergiss, dass ich eine Katze habe und dass ich einen Hund habe"),
    ("Hat Angst vor grossen Hunden", "Vergiss, dass ich vor Hunden Angst habe"),
    ("Geburtstag ist am 12. Mai", "Vergiss, dass ich am 12. Mai Geburtstag habe"),
    ("War in den Ferien", "Vergiss, dass wir in den Ferien waren"),
    ("Alarm code is 4711", "Forget my alarm code"),
    ("Tom likes black tea", "Forget Tom likes tea"),
    ("Trinkt Kaffee mit Zucker", "Hey Pebbo, vergiss, dass ich Kaffee trinke"),
    # Pebbo is who they are about.
    ("Raucht", "Pebbo raucht nicht mehr."),
    ("Wohnt in Bern", "Pebbo wohnt nicht mehr in Bern."),
    ("Schwester heisst Mia", "Vergiss, wie meine Schwester heisst"),
    ("Schwester heisst Mia", "Vergiss das mit meiner Schwester und Lea"),
    ("Trinkt Kaffee ohne Zucker", "Vergiss, dass ich dir von meinem Kaffee erzählt habe"),
    ("Trinkt Kaffee ohne Zucker", "Forget that I told you about the Kaffee"),
    ("Mag Tennis", "Vergiss, dass ich gern Tennis spiele"),
    ("Loves dogs", "Forget that I like dogs"),
    ("Trinkt Kaffee ohne Zucker", "Vergiss, dass ich jeden Tag Kaffee trinke"),
    ("Trinkt Kaffee", "Vergiss, dass ich Kaffee mit Zucker trinke"),
    ("Tochter Mia spielt Fussball", "Vergiss, dass meine Tochter Mia und mein Sohn Tim Fussball spielen"),
    ("Wohnt in Bern", "Vergiss, dass ich in Bern, Basel und Wien wohne"),
    ("Spielt Fussball", "Vergiss, dass ich gern Fussball spiele"),
    ("Isst gern Nüsse", "Vergiss, dass ich gern eine Nuss esse"),
    ("Mag Kaffee ohne Zucker", "Vergiss, dass ich Kaffee ohne Zucker trinke"),
    ("Trinkt Kaffee ohne Zucker", "Vergiss dass ich Kaffe ohne Zuker trinke"),
    ("Ist allergisch gegen Nüsse", "Vergiss, dass ich eine Allergie gegen Nüsse habe"),
    ("Bruder heisst Martin", "Vergiss das mit Martina"),
    ("Schwester heisst Martina", "Vergiss das mit Martin"),
    ("Mag den Nachbarn", "Vergiss das mit der Nachbarin"),
    ("Bruder heisst Martin", "Vergiss das mit Martin"),
    ("Mag den Nachbarn", "Vergiss das mit den Nachbarn"),
    ("Spielt Fussball", "Vergiss das mit dem Fussballtraining"),
    ("Hat am Dienstag Fussballtraining", "Vergiss das mit dem Fussball"),
    ("Schwester heisst Simone", "Vergiss das mit Simon"),
    ("Bruder heisst Jan", "Forget what I said about Jane"),
    ("Mag Reisen", "Vergiss das mit Reis"),
    ("Hat am Dienstag Fussballtraining", "Vergiss das mit Fussball"),
    ("Hat einen Hund", "Vergiss das mit den Hunden"),
    ("Hat einen Hund", "Vergiss das mit dem kleinen Hund"),
    ("Hat einen Hund", "Vergiss meine Angst vor Hunden"),
    ("Hat eine Katze", "Vergiss meine Angst vor dem Hund und der Katze"),
    ("Zahnarzt heisst Meier", "Vergiss den Termin beim Zahnarzt"),
    ("Mag Milch", "Vergiss das mit dem Kaffee mit Milch"),
    ("Trinkt Kaffee", "Vergiss das mit dem Kaffee mit Milch"),
    ("Hat Angst vor Hunden", "Vergiss meine Angst vor Hunden"),
    ("Hat am Montag einen Termin beim Zahnarzt", "Vergiss den Termin beim Zahnarzt"),
    ("Hat eine Katze", "Vergiss das mit dem Hund und der Katze"),
    ("Schwester heisst Mia", "Vergiss den Geburtstag meiner Schwester"),
    ("Schwester hat am 3. Mai Geburtstag", "Vergiss den Geburtstag meiner Schwester"),
    ("Sister is called Mia", "Forget my sister's birthday"),
    ("Sister's birthday is on May 3", "Forget my sister's birthday"),
    ("Hat Schmerzen in der Schulter", "Vergiss das mit der Schule"),
    ("Chefin heisst Müller", "Vergiss das mit dem Müll"),
    ("Raucht", "Vergiss das mit dem Rauchen"),
    ("Hat einen Hund und eine Katze", "Vergiss das mit dem Hund"),
    ("Has a dog and a cat", "Forget about my dog"),
    ("Hat einen Hund und eine Katze", "Vergiss das mit dem Hund und der Katze"),
    ("Trinkt Tee und Kaffee", "Vergiss das mit dem Tee und dem Kaffee"),
    ("Adresse ist Seeweg 1, 3000 Bern", "Vergiss meine Adresse"),
    ("Tom's address is Seeweg 1, Bern", "Forget Tom's address"),
    ("Hund ist alt und Katze ist jung", "Vergiss das mit dem Hund"),
    ("Hund und Katze sind alt", "Vergiss das mit der Katze"),
    ("Mag keine laute Musik", "Vergiss meine Abneigung gegen laute Musik"),
    ("Telefonnummer ist 4711", "Vergiss meine Adresse in Bern und meine Telefonnummer"),
    ("Hat einen Hund", "Vergiss alles über meinen Hund"),
    ("Hat einen Hund", "Vergiss die Sache mit dem Hund"),
    ("Trinkt Kaffee mit Zucker", "Vergiss das mit dem Kaffee, ich trinke ihn ohne Zucker."),
    ("Trinkt Kaffee ohne Zucker", "Ich trinke Kaffee mit Zucker. Vergiss das."),
    ("Trinkt Tee ohne Zucker", "Vergiss, dass ich Kaffee mit Zucker und Tee ohne Zucker trinke"),
    ("Trinkt Kaffee ohne Zucker", "Vergiss, dass ich Kaffee mit Zucker und Tee ohne Zucker trinke"),
    ("Trinkt keinen Kaffee", "Vergiss, dass ich nie Kaffee trinke"),
    ("Trinkt Kaffee ohne Zucker", "Vergiss, dass ich Kaffee nicht mit Zucker trinke"),
    ("Trinkt Tee", "Vergiss, dass ich nicht nur Tee trinke"),
    ("Does not like dogs", "Forget that I don't like dogs"),
    ("Drinks coffee without sugar", "Forget that I drink coffee with no sugar"),
    ("Trinkt Tee, aber keinen Kaffee", "Vergiss, dass ich Kaffee trinke"),
    ("Isst kein Fleisch oder Fisch", "Vergiss, dass ich Fisch esse"),
    ("Nimmt um 8 und um 20 Uhr Ibuprofen", "Vergiss, dass ich um 8 und um 20 Uhr Ibuprofen nehme"),
    ("Nimmt um 8 und um 20 Uhr Ibuprofen", "Vergiss, dass ich um 8 Uhr Ibuprofen nehme"),
    ("Nimmt um 8 Uhr Ibuprofen", "Vergiss, dass ich Ibuprofen nehme"),
    ("Nimmt um 2 Uhr 8 Tabletten", "Vergiss, dass ich um 8 Uhr 2 Tabletten nehme"),
    ("Nimmt um 8 Uhr Ibuprofen", "Vergiss, dass ich um neun Uhr Ibuprofen nehme"),
    ("Nimmt um acht Uhr Ibuprofen", "Vergiss, dass ich um 9 Uhr Ibuprofen nehme"),
    ("Hat 2 Katzen", "Vergiss, dass ich Katzen habe"),
    ("Hat um 9 Uhr einen Termin", "Vergiss das mit dem Termin um 8 Uhr"),
    ("Der Keller hat 5 Grad", "Vergiss, dass es im Keller -5 Grad hat"),
    ("Sohn Tim ist 9 Jahre alt", "Vergiss, dass mein Sohn 8 Jahre alt ist"),
    ("Fährt am 12. Mai in die Ferien", "Vergiss, dass wir am 12. Mai in die Ferien fahren"),
    ("Fährt am 14. Mai in die Ferien", "Vergiss, dass wir am 12. Mai in die Ferien fahren"),
    ("Trinkt Kaffee mit Zucker", "Ich habe Ferien bis am 12. Vergiss das mit dem Kaffee."),
    ("Trinkt Kaffee mit Zucker", "Vergiss meinen Kaffee mit Zucker"),
    ("Trinkt Kaffee mit Zucker", "Das mit dem Kaffee mit Zucker soll weg"),
    ("Trinkt Kaffee mit Zucker", "Dass ich Kaffee mit Zucker trinke, kannst du vergessen"),
    ("Trinkt Kaffee mit Zucker", "Merk dir nicht, dass ich Kaffee mit Zucker trinke"),
    ("Trinkt Kaffee mit Zucker", "Ich will, dass du vergisst, dass ich Kaffee mit Zucker trinke"),
    ("Trinkt Kaffee mit Zucker", "Ich trinke Kaffee mit Zucker, das kannst du vergessen"),
    ("Trinkt Kaffee ohne Zucker", "vergiss dass ich kaffee mit zucker trinke"),
    ("Trinkt Kaffee ohne Zucker", "Vergiss meinen Kaffee mit Zucker"),
    ("Trinkt Kaffee ohne Zucker", "Das mit dem Kaffee mit Zucker soll weg"),
    ("Trinkt Kaffee ohne Zucker", "Dass ich Kaffee mit Zucker trinke, kannst du vergessen"),
    ("Trinkt Kaffee ohne Zucker", "Lösch bitte, dass ich Kaffee mit Zucker trinke"),
    ("Trinkt Kaffee ohne Zucker", "Merk dir nicht, dass ich Kaffee mit Zucker trinke"),
    ("Trinkt Kaffee ohne Zucker", "Ich will, dass du vergisst, dass ich Kaffee mit Zucker trinke"),
    ("Trinkt Kaffee ohne Zucker", "Ich trinke Kaffee mit Zucker, das kannst du vergessen"),
    ("Tom drinks coffee without sugar", "Forget that Tom drinks coffee with sugar"),
    ("Drinks coffee without sugar", "Forget what I said about coffee with sugar"),
    ("Plays tennis", "Don't remember that I play tennis"),
    ("Does not play tennis", "Don't remember that I play tennis"),
    ("Hat keinen Hund", "Vergiss das mit der Katze und mit dem Hund"),
    ("Wohnt nicht in Bern", "Vergiss, dass ich in Bern wohne"),
    ("Trinkt Kaffee ohne Zucker", "Vergiss das mit dem Kaffee"),
    ("Trinkt Kaffee ohne Zucker", "Vergiss das mit dem Zucker"),
    ("Trinkt Kaffee ohne Zucker", "Vergiss, was ich über Zucker gesagt habe"),
    ("Trinkt Kaffee ohne Zucker", "Vergiss, was ich über den Kaffee gesagt habe"),
    ("Trinkt Kaffee ohne Zucker", "Forget what I said about the Kaffee"),
    ("Trinkt Kaffee ohne Zucker", "Vergiss, dass ich Kaffee trinke"),
    ("Hat einen Hund", "Nein, falsch. Vergiss das."),
    ("Hat einen Hund", "Tut mir leid, vergiss das."),
    ("Hat einen Hund", "Das stimmt nicht. Vergiss das."),
    ("Hat einen Hund", "Das war ein Witz. Vergiss das."),
    ("Hat einen Hund", "Es war gelogen, vergiss das."),
    ("Hat einen Hund", "Das ist falsch, vergiss das bitte."),
    ("Hat einen Hund", "Vergiss das, das war ein Witz."),
    ("Hat einen Hund", "Vergiss das, ich habe mich versprochen."),
    ("Hat einen Hund", "Ich habe mich versprochen. Vergiss das."),
    ("Hat einen Hund", "Vergiss das, ich war müde."),
    ("Hat einen Hund", "That was a joke. Forget that."),
    ("Hat einen Hund", "It's wrong, forget that."),
    ("Hat einen Hund", "Forget that, I was wrong."),
]

# (what is stored, a sentence that names it in full)
IN_FULL = [
    ("Arbeitet als Lehrer", "Vergiss, dass ich als Lehrer arbeite"),
    ("Hat einen Hund und eine Katze", "Vergiss, dass ich einen Hund und eine Katze habe"),
    ("Arbeitet im Garten", "Vergiss, dass ich im Garten arbeite"),
    ("Simone trinkt Tee", "Vergiss, dass Simone Tee trinkt"),
    ("Watches crime series", "Forget that I watch crime series"),
    ("Studies law", "Forget that I study law"),
    ("Trinkt Tee, aber keinen Kaffee", "Vergiss, dass ich Tee, aber keinen Kaffee trinke"),
    ("Trinkt Kaffee mit Zucker", "vergiss dass ich kaffee mit zucker trinke"),
    ("Trinkt Kaffee mit Zucker", "Lösch bitte, dass ich Kaffee mit Zucker trinke"),
    ("Trinkt Kaffee ohne Zucker", "Vergiss, dass ich Kaffee ohne Zucker trinke"),
    ("Hat einen Hund", "Vergiss: Hat einen Hund."),
    ("Trinkt Kaffee", "Vergiss, dass ich Kaffee trinke"),
    ("Trinkt Kaffee", "Ich trinke keinen Kaffee mehr."),
    ("Trinkt keinen Kaffee", "Vergiss, dass ich keinen Kaffee trinke"),
    ("Trinkt um 8:30 Uhr Tee", "Vergiss, dass ich um 8:30 Uhr Tee trinke"),
    ("Hat eine Katze", "Ich habe keine Katze mehr"),
    ("Wohnt in Bern", "Ich wohne nicht mehr in Bern."),
    ("Schwester heisst Mia", "Vergiss, dass meine Schwester Mia heisst"),
    ("Ist allergisch gegen Nüsse", "Kannst du bitte vergessen, dass ich allergisch gegen Nüsse bin?"),
    ("Drinks coffee", "Forget that I drink coffee"),
    ("Drinks coffee", "I don't drink coffee anymore"),
    ("Lives in Bern", "I no longer live in Bern."),
    ("Is vegan", "I'm not vegan any more."),
    ("Tom lives in Bern", "Forget Tom lives in Bern."),
    ("Trinkt Kaffee mit Zucker", "Hey Pebbo, vergiss, dass ich Kaffee mit Zucker trinke."),
    ("Trinkt Kaffee", "Hallo Pebbo vergiss dass ich Kaffee trinke"),
    ("Drinks coffee", "Okay Pebbo, forget that I drink coffee."),
]

# (what is stored, a sentence that names it in full, though the request itself only says "das" or "es")
THEN_DAS = [
    ("Trinkt Kaffee mit Zucker", "Ich trinke Kaffee mit Zucker. Vergiss das."),
    ("Hat einen Hund", "Ich habe einen Hund. Vergiss das."),
    ("Trinkt Kaffee", "Ich trinke Kaffee. Vergiss das bitte wieder."),
    ("Bruder heisst Tim", "Mein Bruder heisst Tim. Vergiss das wieder."),
    ("Drinks coffee", "I drink coffee. Forget that."),
    ("Trinkt Kaffee", "Ich trinke Kaffee, vergiss es!"),
    ("Drinks coffee", "I drink coffee, please forget it."),
]

# (what is stored, a sentence with nearly the same words that means something else or may do so)
NEARLY = [
    ("Mag Katzen lieber als Hunde", "Vergiss, dass ich Hunde lieber als Katzen mag"),
    ("Hat einen Hund verloren", "Vergiss, dass ich einen Hund habe"),
    ("Spielt Tennis", "Vergiss, dass ich gleich Tennis spiele"),
    ("Spielt Tennis", "Vergiss, dass ich jetzt Tennis spiele"),
    ("Spielt Tennis", "Vergiss, dass ich wieder Tennis spiele"),
    ("Tom mag Tee", "Vergiss Toms Geburtstag"),
    ("Simone mag Tee", "Vergiss das mit dem Simon"),
    ("Jens mag Tee", "Vergiss das mit Jen"),
    ("Hat einen Hund", "Ich mag Tee. Vergiss das."),
    ("Mag die See", "Vergiss, dass ich den See mag"),
    ("Mag Tom", "Vergiss, dass Tom mag"),
    ("Mag Tee nicht, Kaffee", "Vergiss, dass ich Tee, nicht Kaffee mag"),
    ("Trinkt keinen Kaffee", "Ich trinke keinen Kaffee mehr"),
    ("Trinkt Kaffee", "Ich trinke nicht mehr Kaffee"),
    ("Trinkt Kaffee", "Ich trinke heute keinen Kaffee mehr"),
    ("Trinkt Kaffee", "Trinke ich Kaffee? Vergiss das."),
    ("Trinkt Kaffee", "Ich trinke Kaffee"),
    ("Trinkt Kaffee", "Vergiss nicht, dass ich Kaffee trinke"),
    ("Drinks coffee", "I don't drink any more coffee"),
    ("Wohnt in Bern", "Wir wohnen in Bern. Vergiss das."),
    ("Arbeitet als Lehrer", "Ich arbeite nicht mehr als Lehrer"),
    # No more than small words, and still more than "das".
    ("Hat einen Hund", "Vergiss das mit ihm"),
    ("Hat einen Hund", "Vergiss das von gestern"),
    ("Hat einen Hund", "Vergiss, dass ich nie da bin"),
    ("Hat einen Hund", "Vergiss alles"),
    ("Hat einen Hund", "Vergiss alles über Tom"),
    ("Hat einen Hund", "Vergiss das, das wäre alles."),
]

NEVER_AT_ONCE = list(
    dict.fromkeys(
        [
            *((new, text) for _old, new, text in CORRECTED),
            *((fact, text) for fact in (MILK, PLAIN) for text in ASKED),
            *OTHER_WORDS,
            *((fact, other) for fact, other, _same, _how in OTHER_FACTS),
            *NOT_IN_FULL,
            *THEN_DAS,
            *NEARLY,
        ]
    )
)


@pytest.mark.parametrize(("fact", "text"), NEVER_AT_ONCE)
@pytest.mark.parametrize("named", ["the fact", "the request", "das"])
@pytest.mark.parametrize("just_stored", [True, False])
def test_nothing_goes_at_once_unless_the_sentence_names_it_in_full(
    fact: str, text: str, named: str, just_stored: bool
) -> None:
    talk = Talk() if just_stored else Talk(fact)
    if just_stored:
        talk.say("Merk dir das.", remember(fact))
    result = talk.forget(text, {"the fact": fact, "the request": text, "das": "das"}[named])
    assert talk.facts == {fact} and not talk.looked_at
    assert not result.ok and "Okay, vergessen" not in result.say
    if result.outcome == "asked":
        # The question names the entry as it is stored, and a yes means exactly that one.
        assert result.say == ask(fact)
        assert talk.yes(fact).say == f"Okay, vergessen: {fact}."
        assert talk.looked_at == [f"den Eintrag «{fact}» für immer vergessen"] and talk.facts == set()


NO_LONGER = re.compile(r"\b(?:mehr|anymore|any more|no longer)\b", re.IGNORECASE)


@pytest.mark.parametrize(("fact", "text"), IN_FULL)
@pytest.mark.parametrize("named", ["the fact", "the request", "another fact", "das"])
def test_a_fact_that_is_named_in_full_goes_at_once(fact: str, text: str, named: str) -> None:
    other = "Spielt am Montag Geige"
    talk = Talk(fact, other)
    what = {"the fact": fact, "the request": text, "another fact": other, "das": "das"}[named]
    if named == "another fact" and NO_LONGER.search(text):
        # This is no request, and the agent took it for one about something else. One of them is wrong.
        assert talk.forget(text, what).say == ask(fact) and talk.facts == {fact, other}
        return
    assert talk.forget(text, what).say == f"Okay, vergessen: {fact}."
    assert talk.facts == {other} and not talk.looked_at


@pytest.mark.parametrize(("fact", "text"), THEN_DAS)
@pytest.mark.parametrize("named", ["the fact", "another fact", "das"])
def test_a_fact_that_is_named_before_das_is_asked_about(fact: str, text: str, named: str) -> None:
    other = "Spielt am Montag Geige"
    talk = Talk(fact, other)
    said = talk.forget(text, {"the fact": fact, "another fact": other, "das": "das"}[named]).say
    assert said == ask(fact) and talk.facts == {fact, other}
    assert talk.yes(fact).ok and talk.facts == {other}


@pytest.mark.parametrize(
    ("fact", "text"), [*IN_FULL, *THEN_DAS, *((fact, same) for fact, _other, same, _how in OTHER_FACTS)]
)
def test_what_names_one_fact_in_full_names_no_other(fact: str, text: str) -> None:
    others = {f for f, _text in (*NEVER_AT_ONCE, *IN_FULL)} - {fact}
    assert not [other for other in others if says_exactly(text, other)]


@pytest.mark.parametrize(
    "text", ["Vergiss das", "Vergiss das bitte wieder.", "Forget that", "Nein, vergiss das."]
)
@pytest.mark.parametrize("what", ["das", PLAIN])
def test_das_alone_means_what_was_stored_last(text: str, what: str) -> None:
    talk = Talk(SWEET, MILK)
    talk.correct(PLAIN, SWEET)
    assert talk.forget(text, what).say == ask(PLAIN) and talk.facts == {MILK, PLAIN}
    assert talk.yes(PLAIN).ok and talk.facts == {MILK}


NO_SUGAR = "Drinks coffee without sugar"
# (what Pebbo is told to remember, the fact it stores, what is said before the request, the request)
SAID_BETWEEN = [
    ("Merk dir, ich trinke Kaffee ohne Zucker.", PLAIN, "Wie wird das Wetter?", "Vergiss das."),
    (
        "Merk dir, ich trinke Kaffee ohne Zucker.",
        PLAIN,
        "Ich fahre morgen nach Bern.",
        "Vergiss das bitte wieder.",
    ),
    ("Remember that I drink coffee without sugar.", NO_SUGAR, "What's the weather like?", "Forget that."),
    ("Remember that I drink coffee without sugar.", NO_SUGAR, "Tell me a joke.", "Forget what I said."),
    ("Merk dir, ich trinke Kaffee ohne Zucker.", PLAIN, "Okay", "Vergiss das."),
]


@pytest.mark.parametrize(("told", "fact", "between", "text"), SAID_BETWEEN)
@pytest.mark.parametrize("what", ["das", ""])
@pytest.mark.parametrize("in_one_turn", [False, True])
def test_after_something_else_was_said_das_is_asked_about(
    told: str, fact: str, between: str, text: str, what: str, in_one_turn: bool
) -> None:
    talk = Talk(MILK)
    if in_one_turn and between != "Okay":
        talk.say(f"{told} {between}", remember(fact))
    else:
        talk.say(told, remember(fact))
        talk.say(between)
    result = talk.forget(text, what or fact)
    assert talk.facts == {MILK, fact} and result.say == ask(fact)
    assert talk.yes(fact).ok and talk.facts == {MILK}


@pytest.mark.parametrize(("told", "fact", "between", "text"), SAID_BETWEEN)
@pytest.mark.parametrize("directly", [True, False])
def test_a_spoken_das_is_asked_about_right_after_it_and_later(
    decisions: Decisions, told: str, fact: str, between: str, text: str, directly: bool
) -> None:
    async def play(room: Room) -> None:
        await room.ask(room.sara.id, told, [remember(fact)])
        if not directly:
            await room.ask(room.sara.id, between, [])
        (said,) = await room.ask(room.sara.id, text, [("forget", {"what": "das"})])
        assert said == ask(fact) and fact in room.facts(room.sara)
        await room.agree_to_forget(room.sara.id, fact)
        assert fact not in room.facts(room.sara)

    scene(play, decisions)


@pytest.mark.parametrize(("told", "fact", "between", "text"), SAID_BETWEEN)
@pytest.mark.parametrize("directly", [True, False])
def test_a_written_das_is_asked_about_right_after_it_and_later(
    chat: Chat, told: str, fact: str, between: str, text: str, directly: bool
) -> None:
    chat.write(told, remember(fact))
    if not directly:
        chat.write(between)
    chat.write(text, ("forget", {"what": "das"}))
    chat.agree_to_forget(fact)
    assert f"Okay, vergessen: {fact}." in chat.said
    assert fact not in [m.text for m in chat.store.facts(chat.sara.id)]


OFFER = "Soll ich dir einen Timer stellen?"
# (what is known, what is said, what is remembered of it, what Pebbo says then, the request, the entry)
# "Das" and "es" may mean what Pebbo just said, or only a part of the entry. So it never goes at once.
NOT_SURE_WHAT_DAS_IS = [
    ([], "Ich mag Kaffee.", ("Mag Kaffee", ""), OFFER, "Nein danke, vergiss es.", "Mag Kaffee"),
    (
        [],
        "Ich mag Kaffee.",
        ("Mag Kaffee", ""),
        "Um drei musst du zum Zahnarzt.",
        "Vergiss das",
        "Mag Kaffee",
    ),
    (
        [],
        "Merk dir, ich mag Kaffee was habe ich morgen",
        ("Mag Kaffee", ""),
        "Morgen hast du nichts vor.",
        "Vergiss das",
        "Mag Kaffee",
    ),
    (
        ["Hat zwei Kinder"],
        "Ich habe zwei Kinder, Lea und Ben.",
        ("Hat zwei Kinder, Lea und Ben", "Hat zwei Kinder"),
        "Schön!",
        "Vergiss das",
        "Hat zwei Kinder, Lea und Ben",
    ),
    (
        ["Trinkt Kaffee"],
        "Was soll ich trinken?",
        None,
        "Wie wäre es mit Tee?",
        "Ich trinke Kaffee, vergiss es!",
        "Trinkt Kaffee",
    ),
    (
        ["Trinkt Kaffee"],
        "Was soll ich trinken?",
        None,
        "Wie wäre es mit Tee?",
        "Vergiss das ich trinke Kaffee",
        "Trinkt Kaffee",
    ),
    (
        ["Simone trinkt Tee"],
        "Was soll ich kochen?",
        None,
        "Wie wäre es mit Kaffee für Simone?",
        "Vergiss das Simone trinkt Tee",
        "Simone trinkt Tee",
    ),
    (
        ["Trinkt Kaffee"],
        "Was soll ich trinken?",
        None,
        "Wie wäre es mit einem Tee?",
        "Vergiss den ich trinke Kaffee",
        "Trinkt Kaffee",
    ),
    (
        ["Trinkt Milch"],
        "Was soll ich trinken?",
        None,
        "Wie wäre es mit einer Limo?",
        "Vergiss die ich trinke Milch",
        "Trinkt Milch",
    ),
    (
        ["Simone trinkt Tee"],
        "Was soll ich kochen?",
        None,
        "Wie wäre es mit Kaffee für Simone?",
        "Vergiss dass Simone trinkt Tee",
        "Simone trinkt Tee",
    ),
    (
        [],
        "I like coffee.",
        ("Likes coffee", ""),
        "Shall I set a timer?",
        "No thanks, forget it.",
        "Likes coffee",
    ),
]


def _quietly(remembered: tuple[str, str] | None) -> list[tuple[str, dict[str, Any]]]:
    """Remembered without having been asked to."""
    if remembered is None:
        return []
    return [("remember", {"text": remembered[0], "explicit": False, "replaces": remembered[1]})]


@pytest.mark.parametrize(("known", "told", "remembered", "answer", "text", "fact"), NOT_SURE_WHAT_DAS_IS)
@pytest.mark.parametrize("named", ["das", "the fact"])
def test_a_spoken_das_never_goes_at_once(
    decisions: Decisions,
    known: list[str],
    told: str,
    remembered: tuple[str, str] | None,
    answer: str,
    text: str,
    fact: str,
    named: str,
) -> None:
    async def play(room: Room) -> None:
        for old in known:
            room.store.add_memory(room.sara.id, "fact", old)
        await room.ask(room.sara.id, told, _quietly(remembered), answer=answer)
        before = room.facts(room.sara)
        assert fact in before
        (said,) = await room.ask(
            room.sara.id, text, [("forget", {"what": fact if named == "the fact" else named})]
        )
        assert said == ask(fact) and room.facts(room.sara) == before
        await room.agree_to_forget(room.sara.id, fact)
        assert set(room.facts(room.sara)) == set(before) - {fact}

    scene(play, decisions)


@pytest.mark.parametrize(("known", "told", "remembered", "answer", "text", "fact"), NOT_SURE_WHAT_DAS_IS)
@pytest.mark.parametrize("named", ["das", "the fact"])
def test_a_written_das_never_goes_at_once(
    chat: Chat,
    known: list[str],
    told: str,
    remembered: tuple[str, str] | None,
    answer: str,
    text: str,
    fact: str,
    named: str,
) -> None:
    for old in known:
        chat.store.add_memory(chat.sara.id, "fact", old)
    chat.answer = answer
    chat.write(told, *_quietly(remembered))
    assert answer in chat.said
    chat.write(text, ("forget", {"what": fact if named == "the fact" else named}))
    chat.agree_to_forget(fact)
    assert chat.store.facts(chat.sara.id) == []


@pytest.mark.parametrize("what", ["das", PLAIN])
def test_das_alone_means_nothing_if_nothing_was_stored_before(what: str) -> None:
    talk = Talk(PLAIN)
    assert not talk.forget("Vergiss das", what).ok
    assert talk.facts == {PLAIN} and talk.state.routines.question is None


@pytest.mark.parametrize("text", ["Vergiss alles über mich.", "Forget everything you know about me."])
def test_everything_goes_one_after_the_other(text: str) -> None:
    talk = Talk(PLAIN, "Hat einen Hund")
    results = talk.say(text, ("forget", {"what": PLAIN}), ("forget", {"what": "Hat einen Hund"}))
    assert [result.outcome for result in results] == ["deleted", "deleted"] and talk.facts == set()


@pytest.mark.parametrize(("old", "new", "text"), CORRECTED)
@pytest.mark.parametrize("named", ["the old fact", "the new fact", "das"])
def test_what_was_corrected_before_is_not_taken_for_what_took_its_place(
    old: str, new: str, text: str, named: str
) -> None:
    talk = Talk(old)
    talk.correct(new, old)
    result = talk.forget(text, {"the old fact": old, "the new fact": new, "das": "das"}[named])
    assert talk.facts == {new} and not result.ok
    if says_exactly(text, old):
        assert result.say == ALREADY_REPLACED
    # Whoever asks to forget something hears nothing more of it from an old quote either.
    assert not talk.quoted


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize(("fact", "other", "same", "how"), OTHER_FACTS)
def test_it_is_the_same_in_a_later_conversation(
    tmp_path: Path, fact: str, other: str, same: str, how: str, restart: bool
) -> None:
    talk = Talk(path=tmp_path / "pebbo.db")
    talk.say("Merk dir das.", remember(fact))
    if restart:
        talk.store.close()
        talk = Talk(path=tmp_path / "pebbo.db")
    else:
        talk.state.reset()
    assert not talk.forget(other, fact).ok and not talk.forget(other, "das").ok
    # "Das" alone means nothing any more. The words of the fact still do.
    result = talk.forget(same, fact)
    assert result.outcome == {AT_ONCE: "deleted", ASKED_FIRST: "asked", ONLY_DAS: "missing"}[how]
    assert talk.facts == (set() if how == AT_ONCE else {fact})
    talk.store.close()


@pytest.mark.parametrize("first", ["remember", "forget"])
def test_a_correction_in_the_same_sentence_still_works(first: str) -> None:
    talk = Talk(MILK, SWEET)
    calls = [remember(PLAIN, SWEET), ("forget", {"what": SWEET})]
    talk.say(
        "Vergiss, dass ich Kaffee mit Zucker trinke, ich trinke ihn ohne Zucker.",
        *(calls if first == "remember" else calls[::-1]),
    )
    assert talk.facts == {MILK, PLAIN}
    # There is nothing left to ask about.
    assert talk.state.routines.question is None


def test_the_best_fact_is_named_whatever_the_agent_chose() -> None:
    talk = Talk("Wohnt in Basel", "Wohnt in Bern", "Hat einen Hund")
    assert talk.forget("Vergiss, dass ich gern in Bern wohne", "Wohnt in Basel").say == ask("Wohnt in Bern")
    assert talk.forget("Vergiss das mit meinem Hund", "Wohnt in Basel").say == ask("Hat einen Hund")
    assert talk.forget("Vergiss, dass ich in Bern wohne", "Wohnt in Basel").ok
    assert talk.facts == {"Wohnt in Basel", "Hat einen Hund"}


@pytest.mark.parametrize(("fact", "other", "same", "how"), OTHER_FACTS)
def test_a_spoken_request_goes_at_once_or_is_asked_about(
    decisions: Decisions, fact: str, other: str, same: str, how: str
) -> None:
    async def play(room: Room) -> None:
        await room.ask(room.sara.id, "Merk dir das.", [remember(fact)])
        calls = [("forget", {"what": fact})]
        (said,) = await room.ask(room.sara.id, other, calls)
        assert "Okay, vergessen" not in said and fact in room.facts(room.sara)
        await room.ask(room.sara.id, "Merk dir das.", [remember(fact)])
        (said,) = await room.ask(room.sara.id, same, calls)
        assert said == (f"Okay, vergessen: {fact}." if how == AT_ONCE else ask(fact))
        assert (fact in room.facts(room.sara)) is (how != AT_ONCE)

    scene(play, decisions)


@pytest.mark.parametrize(("fact", "other", "same", "how"), OTHER_FACTS)
def test_a_written_request_goes_at_once_or_is_asked_about(
    chat: Chat, fact: str, other: str, same: str, how: str
) -> None:
    def facts() -> list[str]:
        return [m.text for m in chat.store.facts(chat.sara.id)]

    call = ("forget", {"what": fact})
    chat.write("Merk dir das.", remember(fact))
    chat.write(other, call)
    assert facts() == [fact]
    chat.write("Merk dir das.", remember(fact))
    chat.write(same, call)
    if how != AT_ONCE:
        chat.agree_to_forget(fact)
    assert f"Okay, vergessen: {fact}." in chat.said and facts() == []
