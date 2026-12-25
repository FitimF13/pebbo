"""A fact is only deleted if the sentence itself gives a reason to, in every combination (decision 111).

The action agent may pick the forget tool for "Lösch die Erinnerung, ich muss nicht mehr zum Zahnarzt",
and any fact with it. Speech recognition often leaves out punctuation. Synthetic data, no model.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from itertools import product

import pytest

from pebbo.store import QUOTED_SUMMARY, Store
from pebbo.tools import builtin_tools
from pebbo.tools.memory import NOTHING_FORGOTTEN, ONE_AT_A_TIME
from pebbo.tools.registry import Consent, ToolContext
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


_loop: asyncio.Runner


async def agrees(_action: str) -> Consent:
    return "given"


@pytest.fixture(autouse=True, scope="module")
def one_event_loop() -> Iterator[None]:
    """One for all: a new one for each of the many thousand calls uses up the sockets of the computer."""
    global _loop
    with asyncio.Runner() as _loop:
        yield


def forget(text: str, what: str, facts: list[str], last: str = "") -> tuple[set[str], bool]:
    """Which facts are left after the sentence, and whether quotes are still used."""
    left, quoted, _asked = after(text, what, facts, last)
    return left, quoted


def after_a_yes(
    text: str, fact: str, facts: list[str], last: str = "", what: str = ""
) -> tuple[set[str], bool]:
    """The same after a yes. Before it Pebbo has asked about this very fact, and nothing is gone yet."""
    left, _quoted, asked = after(text, what or fact, facts, last)
    assert (left, asked) == (set(facts), f"Soll ich «{fact}» vergessen?"), text
    return after(text, what or fact, facts, last, yes=fact)[:2]


def after(
    text: str, what: str, facts: list[str], last: str = "", *, yes: str = ""
) -> tuple[set[str], bool, str]:
    """What is left after the sentence and a yes to forget ``yes``, whether quotes are still used, and what
    Pebbo asked."""
    store = Store(":memory:")
    sara = store.add_person("Sara", "owner")
    state = ConversationState(store, recognizer=None, person=sara, by_phone=True)
    for fact in facts:
        memory = store.add_memory(sara.id, "fact", fact)
        if fact == last:
            before = sentences.begin(state.sentences, "Merk dir das.", sara.id)
            before.note(memory)
            before.settle()
    store.add_memory(sara.id, "summary", "Sara sagte: «Hallo»", source=QUOTED_SUMMARY)
    context = ToolContext(store, sara, state, utterance=text)
    result = _loop.run(builtin_tools().call("forget", {"what": what}, context))
    if yes:
        context = ToolContext(store, sara, state, utterance="Ja")
        context.consent = agrees
        _loop.run(builtin_tools().call("forget", {"what": yes}, context))
    left = {memory.text for memory in store.facts(sara.id)}
    quoted = bool(store.memories(sara.id, kind="summary", source=QUOTED_SUMMARY))
    return left, quoted, result.say if result.outcome == "asked" else ""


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
        assert after_a_yes(text, fact, facts) == ({OTHER}, False), text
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
        assert after_a_yes(text, fact, facts) == ({DENTIST, OTHER}, False), text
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
        # With a request that is not recognised, two things are said. Then Pebbo asks.
        ("Verschieb den Termin, ich trinke keinen Kaffee mehr.", COFFEE),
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
    ("text", "fact", "at_once"),
    [
        ("Verschieb den Termin und vergiss das mit dem Kaffee.", COFFEE, False),
        ("lösch die erinnerung und vergiss dass ich angst vor dem zahnarzt habe", DENTIST, False),
        ("cancel the reminder and forget that i am afraid of the dentist", AFRAID, False),
        ("Vergiss, dass ich Tennis spiele, und mach das Licht aus.", TENNIS, False),
        ("Lösch den Wecker und merk dir nicht, dass ich Tennis spiele.", TENNIS, False),
        ("Leon spielt keine Musik mehr.", "Leon spielt Musik", True),
        ("Lass das Licht an und vergiss das mit dem Kaffee.", COFFEE, False),
    ],
)
def test_clear_requests_and_corrections_still_delete(text: str, fact: str, at_once: bool) -> None:
    delete = forget if at_once else after_a_yes
    assert delete(text, fact, [fact, OTHER]) == ({OTHER}, False)


@pytest.mark.parametrize(
    ("text", "fact"),
    [
        # A reminder that is no longer needed, in words that need no "lösch".
        ("Ich brauche die Erinnerung an den Zahnarzt nicht mehr", DENTIST),
        ("Die Erinnerung an den Zahnarzt brauche ich nicht mehr", DENTIST),
        ("Ich brauche die Erinnerung an den Zahnarzt nicht mehr, lösch sie bitte", DENTIST),
        ("Erinnere mich nicht mehr an den Zahnarzt", DENTIST),
        ("I don't need the dentist reminder anymore", AFRAID),
        ("Don't remind me about the dentist anymore", AFRAID),
        # An ordinary request without a verb, and a word that asks for nothing.
        ("Licht aus", DENTIST),
        ("Licht aus, ich muss zum Zahnarzt", DENTIST),
        ("Lights off, I have to go to the dentist", AFRAID),
        ("Danke", DENTIST),
        ("Ja", DENTIST),
        ("Ja, lösch sie", DENTIST),
        ("Yes please", AFRAID),
        ("Ich gehe morgen zum Zahnarzt", DENTIST),
        # Something else has to go.
        ("Mach das Licht aus, ich muss mit dem Hund raus", "Hat einen Hund"),
        ("Mach das Licht aus, mein Hund muss raus", "Hat einen Hund"),
        ("Mein Hund ist weg", "Hat einen Hund"),
        ("Lösch den Timer, der Kuchen muss raus", "Backt gern Kuchen"),
        ("Der Kuchen muss raus, lösch den Timer", "Backt gern Kuchen"),
        ("Stop the timer, the cake must be gone by noon", "Bakes cake"),
        ("Soll das mit dem Kaffee weg?", COFFEE),
        ("Das mit dem Kaffee soll nicht weg", COFFEE),
        ("Das mit dem Kaffee stimmt", COFFEE),
        ("Lösch die Erinnerung, das mit dem Zahnarzt stimmt nicht", DENTIST),
        # The verb of a fact alone does not say which fact.
        ("Mach das Licht aus, ich spiele nicht mehr", TENNIS),
        ("Ich spiele nicht mehr, mach das Licht aus", TENNIS),
        ("Ich spiele nicht mehr", TENNIS),
        ("Mach das Licht im Büro aus, ich arbeite nicht mehr", "Arbeitet bei der Post"),
        ("Leon spielt nicht mehr", "Leon spielt Musik"),
        ("Spielt keiner mehr Tennis", TENNIS),
        ("Trinke ich keinen Kaffee mehr", COFFEE),
        ("I don't play anymore, turn off the music", PLAYS),
        ("Turn off the music, I don't play anymore", PLAYS),
        ("Stopp den Timer, ich koche nicht mehr", "Kocht gern"),
        ("Ich arbeite nicht mehr, mach das Licht aus", "Arbeitet viel"),
        ("Turn off the light, I don't read anymore", "Reads a lot"),
        # Neither does a verb after "is", "has" or "can", or "Angst" without of what.
        ("I'm not working anymore, turn off the light", "Is working on a novel"),
        ("Ich kann nicht mehr spielen", "Kann Klavier spielen"),
        ("Mach das Licht aus, ich habe keine Angst mehr", DENTIST),
        ("Turn off the light, I'm not afraid anymore", AFRAID),
        # Someone else forgets it.
        ("Meine Eltern vergessen immer meinen Geburtstag", "Hat am 3. Mai Geburtstag"),
        ("Meine Kinder vergessen immer den Müll, erinnere mich morgen daran", "Hat zwei Kinder"),
        ("My parents forget my birthday every year", "Has a birthday on May 3"),
        ("My kids forget everything", "Has two kids"),
        ("Delete the alarm Monday morning, I go to the dentist", AFRAID),
        ("Remind me about the dentist, Tom will forget it", AFRAID),
        ("Can Tom forget the dentist", AFRAID),
        ("Remind me about the dentist, my mother might even forget it", AFRAID),
        ("Erinnere mich an den Zahnarzt, das wird Tom vergessen", DENTIST),
        ("Delete the alarm Tom set for the dentist", AFRAID),
        ("Delete the reminder call the dentist", AFRAID),
    ],
)
def test_without_a_request_to_forget_nothing_is_lost(text: str, fact: str) -> None:
    """Whatever the agent picks, neither a fact nor a quote is lost without a reason in the sentence."""
    facts = {fact, OTHER}
    for said_as in (text, f"{text}.", text.lower().replace(",", "")):
        for what, last in ((fact, ""), (noun(fact), fact), ("das", fact), ("zuletzt", OTHER), (OTHER, OTHER)):
            assert forget(said_as, what, [fact, OTHER], last) == (facts, True), (said_as, what, last)


@pytest.mark.parametrize(
    ("text", "fact", "at_once"),
    [
        ("Forget my music teacher's phone number", "Music teacher's phone number is 123", False),
        ("Please forget my alarm system access code", "Alarm system access code is on the fridge", False),
        ("Forget what I said about my light bulb allergy", "Has a light bulb allergy", False),
        ("Get rid of my address", "Address is Lake Road 1", False),
        ("Das mit dem Kaffee war gelogen", COFFEE, False),
        ("Das mit dem Kaffee stimmt nicht", COFFEE, False),
        ("What I said about the coffee is not true", DRINKS, False),
        ("Nein, das mit dem Kaffee kann weg", COFFEE, False),
        ("Merk dir das mit dem Kaffee nicht", COFFEE, False),
        ("Ich will, dass du das mit dem Kaffee vergisst", COFFEE, False),
        ("Kannst du das mit dem Kaffee wieder vergessen", COFFEE, False),
        ("Ich spiele kein Tennis mehr", TENNIS, True),
        ("Tennis spiele ich nicht mehr", TENNIS, False),
        ("I don't play tennis anymore", PLAYS, True),
        ("Ich rauche nicht mehr", "Raucht", True),
        ("Ich koche nicht mehr gern", "Kocht gern", False),
        ("Ich singe nicht mehr im Chor", "Singt im Chor", True),
        ("Ich kann nicht mehr Klavier spielen", "Kann Klavier spielen", False),
        ("Ich habe kein Auto mehr", "Hat ein Auto", True),
        ("I'm no longer working on a novel", "Is working on a novel", True),
    ],
)
def test_a_reason_in_the_sentence_deletes_only_the_fact_it_is_about(
    text: str, fact: str, at_once: bool
) -> None:
    # What goes at once is gone without a yes. Of the rest Pebbo has to ask about exactly this fact.
    delete = forget if at_once else after_a_yes
    for said_as in (text, f"{text}.", text.lower().replace(",", "")):
        assert delete(said_as, fact, [fact, OTHER]) == ({OTHER}, False), said_as
        facts = [OTHER, fact]
        if at_once:
            assert forget(said_as, "zuletzt", facts, fact) == ({OTHER}, False), said_as
        else:
            assert after_a_yes(said_as, fact, facts, fact, "zuletzt") == ({OTHER}, False), said_as
        # The agent names another fact, the last one is another, or there is none about this.
        for what, last in ((OTHER, ""), (OTHER, OTHER), ("zuletzt", OTHER)):
            assert forget(said_as, what, [fact, OTHER], last)[0] == {fact, OTHER}, (said_as, what, last)
            assert forget(said_as, what, [OTHER], last)[0] == {OTHER}, (said_as, what, last)


@pytest.mark.parametrize("text", ["Vergiss das", "Vergiss das wieder.", "forget that", "Forget what I said."])
def test_a_bare_request_to_forget_means_the_last_fact(text: str) -> None:
    for what in ("das", "zuletzt", OTHER):
        assert after_a_yes(text, OTHER, [TENNIS, OTHER], OTHER, what) == ({TENNIS}, False)
        assert forget(text, what, [TENNIS, OTHER])[0] == {TENNIS, OTHER}
    assert forget(text, TENNIS, [TENNIS, OTHER], OTHER)[0] == {TENNIS, OTHER}


@pytest.mark.parametrize(
    "text",
    [
        "Lösch die Erinnerung, das geht niemanden etwas an",
        "Lösch die Erinnerung, das ist privat",
        "Behalt das mit dem Zahnarzt für dich",
        "Du sollst das mit dem Zahnarzt nicht mehr wissen",
        "Tom darf nichts vom Zahnarzt wissen",
        "Cancel the reminder, it's nobody's business, don't share that with anyone",
    ],
)
def test_what_is_private_only_costs_the_quotes(text: str) -> None:
    for what in (DENTIST, "das"):
        assert forget(text, what, [DENTIST, OTHER], DENTIST) == ({DENTIST, OTHER}, False)


def test_an_unclear_request_is_answered_with_what_to_say() -> None:
    def answer(text: str) -> str:
        store = Store(":memory:")
        sara = store.add_person("Sara", "owner")
        store.add_memory(sara.id, "fact", DENTIST)
        context = ToolContext(store, sara, ConversationState(store, recognizer=None), utterance=text)
        return _loop.run(builtin_tools().call("forget", {"what": DENTIST}, context)).say

    for text in (
        "Mach das Licht aus und schmeiss das mit dem Zahnarzt weg.",
        "Ja.",
        "Vergiss mein Haustier.",
    ):
        assert answer(text) == f"{NOTHING_FORGOTTEN} {ONE_AT_A_TIME}", text
    for text in ("Lösch die Erinnerung.", "Lösch die Erinnerung, ich war beim Zahnarzt."):
        assert answer(text) == NOTHING_FORGOTTEN, text


def test_a_call_without_a_sentence_is_the_callers_decision() -> None:
    assert forget("", DENTIST, [DENTIST, OTHER]) == ({OTHER}, False)
