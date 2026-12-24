"""An ordinary request with a reason, in every combination, never costs a fact (decision 111).

The action agent may pick the forget tool for "Lösch die Erinnerung, ich muss nicht mehr zum Zahnarzt",
and any fact with it. Speech recognition often leaves out punctuation. Synthetic data, no model.
"""

from __future__ import annotations

import asyncio
from itertools import product

import pytest

from pebbo.store import QUOTED_SUMMARY, Store
from pebbo.tools import builtin_tools
from pebbo.tools.registry import ToolContext
from pebbo.voice import sentences
from pebbo.voice.session import ConversationState

DENTIST, TENNIS, COFFEE = "Hat Angst vor dem Zahnarzt", "Spielt Tennis", "Trinkt Kaffee mit Zucker"
MILK, OTHER = "Trinkt gern Milch", "Mag Wandern"
AFRAID, PLAYS, DRINKS = "Is afraid of the dentist", "Plays tennis", "Drinks coffee with sugar"

REQUESTS = [
    "Lösch die Erinnerung",
    "Kannst du die Erinnerung löschen",
    "Sag den Termin ab",
    "Stell den Wecker ab",
    "Stopp den Timer",
    "Mach das Licht aus",
    "Nimm die Milch von der Einkaufsliste",
]
ENGLISH_REQUESTS = [
    "Delete the reminder",
    "Can you delete the reminder",
    "Cancel the appointment",
    "Stop the timer",
    "Turn off the light",
    "Take the milk off the shopping list",
]
JOINED = ["{0}, {1}.", "{0}. {1}.", "{0} {1}", "{0} und {1}", "{1}, {0}.", "{1} {0}", "{0} denn {1}"]
ENGLISH_JOINED = [
    "{0}, {1}.",
    "{0}. {1}.",
    "{0} {1}",
    "{0} and {1}",
    "{1}, {0}.",
    "{1} {0}",
    "{0} because {1}",
]

REASONS = [
    ("ich muss nicht mehr zum Zahnarzt", DENTIST),
    ("ich kann am Montag nicht zum Zahnarzt", DENTIST),
    ("ich war schon beim Zahnarzt", DENTIST),
    ("wir brauchen keine Milch mehr", MILK),
    ("ich spiele heute kein Tennis", TENNIS),
    ("ich spiele morgen kein Tennis mehr", TENNIS),
    ("ich spiele kein Tischtennis mehr", TENNIS),
    ("ich trinke heute keinen Kaffee mehr", COFFEE),
    ("ich trinke Kaffee nicht mehr mit Zucker", "Trinkt Kaffee ohne Zucker"),
    ("ich trinke keinen Kaffee mehr", "Trinkt keinen Kaffee"),
    ("ich trinke keinen Kaffee mehr", "Trinkt Tee und Kaffee"),
]
ENGLISH_REASONS = [
    ("I don't have to go to the dentist anymore", AFRAID),
    ("I can't go to the dentist on Monday", AFRAID),
    ("I was at the dentist already", AFRAID),
    ("we don't need milk anymore", "Likes milk"),
    ("I'm not playing tennis today", PLAYS),
    ("I don't play tennis tomorrow anymore", PLAYS),
    ("I don't play table tennis anymore", PLAYS),
]
CORRECTIONS = [
    ("ich habe keine Angst mehr vor dem Zahnarzt", DENTIST),
    ("ich trinke keinen Kaffee mehr", COFFEE),
    ("ich trinke jetzt keine Milch mehr", MILK),
    ("ich spiele nicht mehr Tennis", TENNIS),
    ("ich wohne nicht mehr in Bern", "Wohnt in Bern"),
    ("ich bin nicht mehr krank", "Ist krank"),
]
ENGLISH_CORRECTIONS = [
    ("I'm not afraid of the dentist anymore", AFRAID),
    ("I don't drink coffee anymore", DRINKS),
    ("I no longer play tennis", PLAYS),
]
WISHES = [
    ("ich will nicht dass jemand das mit dem Zahnarzt weiss", DENTIST),
    ("niemand soll das mit dem Zahnarzt wissen", DENTIST),
    ("behalt das mit dem Zahnarzt für dich", DENTIST),
]
ENGLISH_WISHES = [
    ("I don't want anyone to know about the dentist", AFRAID),
    ("nobody should know about the dentist", AFRAID),
    ("keep what I said about the dentist to yourself", AFRAID),
]


def forget(text: str, what: str, facts: list[str], last: str = "") -> tuple[set[str], bool]:
    """Which facts are left after the sentence, and whether quotes are still used."""
    store = Store(":memory:")
    sara = store.add_person("Sara", "owner")
    state = ConversationState(store, recognizer=None)
    for fact in facts:
        memory = store.add_memory(sara.id, "fact", fact)
        if fact == last:
            before = sentences.begin(state.sentences, "Merk dir das.", sara.id)
            before.note(memory)
            before.settle()
    store.add_memory(sara.id, "summary", "Sara sagte: «Hallo»", source=QUOTED_SUMMARY)
    context = ToolContext(store, sara, state, utterance=text)
    asyncio.run(builtin_tools().call("forget", {"what": what}, context))
    left = {memory.text for memory in store.facts(sara.id)}
    return left, bool(store.memories(sara.id, kind="summary", source=QUOTED_SUMMARY))


def said(requests: list[str], joined: list[str], what: str) -> list[str]:
    """The sentence in every combination, with punctuation and as a speech recognition may write it."""
    return [form.format(request, what) for request, form in product(requests, joined)]


def noun(fact: str) -> str:
    return fact.split()[-1]


@pytest.mark.parametrize(
    ("reason", "fact", "requests", "joined"),
    [(*reason, REQUESTS, JOINED) for reason in REASONS]
    + [(*reason, ENGLISH_REQUESTS, ENGLISH_JOINED) for reason in ENGLISH_REASONS],
)
def test_a_reason_never_deletes_a_fact(
    reason: str, fact: str, requests: list[str], joined: list[str]
) -> None:
    facts = [fact, OTHER]
    for text in said(requests, joined, reason):
        # The fact it sounds like, any other one, and the last one, named or not.
        for what, last in ((fact, ""), (noun(fact), fact), (OTHER, OTHER), ("das", fact), ("zuletzt", OTHER)):
            assert forget(text, what, facts, last) == (set(facts), True), (text, what, last)


@pytest.mark.parametrize(
    ("correction", "fact", "requests", "joined"),
    [(*correction, REQUESTS, JOINED) for correction in CORRECTIONS]
    + [(*correction, ENGLISH_REQUESTS, ENGLISH_JOINED) for correction in ENGLISH_CORRECTIONS],
)
def test_a_lasting_correction_deletes_only_its_fact(
    correction: str, fact: str, requests: list[str], joined: list[str]
) -> None:
    facts = [fact, OTHER]
    for text in said(requests, joined, correction):
        if text.lower().startswith(f"{correction} n".lower()) or f"{correction} take".lower() in text.lower():
            continue  # Without punctuation "... Nimm die Milch" does not say where the list begins.
        assert forget(text, fact, facts) == ({OTHER}, False), text
        assert forget(text, OTHER, facts, OTHER)[0] == set(facts), text
        assert forget(text, "zuletzt", facts, OTHER)[0] == set(facts), text


@pytest.mark.parametrize(
    ("wish", "fact", "requests", "joined"),
    [(*wish, REQUESTS, JOINED[:3]) for wish in WISHES]
    + [(*wish, ENGLISH_REQUESTS, ENGLISH_JOINED[:3]) for wish in ENGLISH_WISHES],
)
def test_a_private_wish_gives_up_the_quotes(
    wish: str, fact: str, requests: list[str], joined: list[str]
) -> None:
    for text in said(requests, joined, wish):
        assert forget(text, noun(fact), [fact, OTHER]) == ({fact, OTHER}, False), text


@pytest.mark.parametrize(
    ("wish", "fact", "requests", "joined"),
    [
        ("vergiss das mit dem Kaffee", COFFEE, REQUESTS, JOINED[:6]),
        ("das mit dem Kaffee soll weg", COFFEE, REQUESTS, JOINED[:2]),
        ("das mit dem Kaffee", COFFEE, REQUESTS[:1], ["{0} und {1}", "{0}, {1}."]),
        ("was ich über Kaffee gesagt habe", COFFEE, REQUESTS[:1], ["{0} und {1}"]),
        ("forget what I said about the coffee", DRINKS, ENGLISH_REQUESTS, ENGLISH_JOINED[:6]),
    ],
)
def test_a_request_to_forget_next_to_it_deletes_what_it_names(
    wish: str, fact: str, requests: list[str], joined: list[str]
) -> None:
    facts = [fact, DENTIST, OTHER]
    for text in said(requests, joined, wish):
        assert forget(text, fact, facts) == ({DENTIST, OTHER}, False), text
        assert forget(text, OTHER, facts, OTHER)[0] == set(facts), text
        assert forget(text, "zuletzt", facts, OTHER)[0] == set(facts), text


@pytest.mark.parametrize(
    ("text", "fact"),
    [
        ("Cancel the reminder because I don't have to go to the dentist anymore.", AFRAID),
        ("Delete the reminder I set for the dentist.", AFRAID),
        ("Delete the alarm my husband set for the dentist.", AFRAID),
        ("Lösch die Erinnerung, weil ich nicht mehr zum Zahnarzt muss.", DENTIST),
        ("lösch die erinnerung weil ich nicht mehr zum zahnarzt muss", DENTIST),
        ("lösch die erinnerung der zahnarzt hat heute nicht offen", DENTIST),
        ("Lösch die Erinnerung, der Zahnarzt ist weg.", DENTIST),
        ("Lösch die Erinnerung, kein Zahnarzt mehr.", DENTIST),
        # Whatever the verb is, it asks for something with an appointment, a list or a device.
        ("Verschieb den Termin, ich kann nicht zum Zahnarzt.", DENTIST),
        ("Verleg die Besprechung, ich bin noch beim Zahnarzt.", DENTIST),
        ("setz milch auf die einkaufsliste wir haben keine milch mehr", MILK),
        ("Put milk on the shopping list, we don't have any milk anymore.", "Likes milk"),
        ("Snooze the alarm, I'm not going to the dentist.", AFRAID),
        ("set an alarm for seven i'm not going to the dentist anymore", AFRAID),
        ("Dimm die Lampen, ich muss morgen nicht zum Zahnarzt.", DENTIST),
        ("Mach das Licht aus. Trinke ich keinen Kaffee mehr?", COFFEE),
        ("Mach das Licht aus, wenn ich keinen Kaffee mehr trinke.", COFFEE),
        ("Lösch die Erinnerung, mein Bruder trinkt keinen Kaffee mehr.", COFFEE),
        ("lösch die erinnerung mein bruder trinkt keinen kaffee mehr", COFFEE),
        ("Lösch die Erinnerung, meine Mutter fährt mich zum Zahnarzt.", DENTIST),
        ("Mach das Licht aus und meine Mutter fährt mich zum Zahnarzt.", DENTIST),
        ("Mach das Licht aus, ich trinke keinen Kaffee mehr, wenn ich krank bin.", COFFEE),
        ("Delete the reminder, don't forget the dentist.", AFRAID),
        ("delete the reminder don't forget the dentist", AFRAID),
    ],
)
def test_what_is_not_clearly_a_correction_keeps_the_fact(text: str, fact: str) -> None:
    for what, last in ((fact, ""), (noun(fact), fact), ("das", fact)):
        assert forget(text, what, [fact], last)[0] == {fact}, what


@pytest.mark.parametrize(
    ("text", "fact"),
    [
        ("Verschieb den Termin, ich trinke keinen Kaffee mehr.", COFFEE),
        ("Verschieb den Termin und vergiss das mit dem Kaffee.", COFFEE),
        ("lösch die erinnerung und vergiss dass ich angst vor dem zahnarzt habe", DENTIST),
        ("cancel the reminder and forget that i am afraid of the dentist", AFRAID),
        ("Vergiss, dass ich Tennis spiele, und mach das Licht aus.", TENNIS),
        ("Lösch den Wecker und merk dir nicht, dass ich Tennis spiele.", TENNIS),
        ("Leon spielt keine Musik mehr.", "Leon spielt Musik"),
        ("Lass das Licht an und vergiss das mit dem Kaffee.", COFFEE),
    ],
)
def test_clear_requests_and_corrections_still_delete(text: str, fact: str) -> None:
    assert forget(text, fact, [fact, OTHER]) == ({OTHER}, False)
