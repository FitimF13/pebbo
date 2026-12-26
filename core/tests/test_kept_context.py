"""Conversations of several turns: which quotes Pebbo still uses after ordinary and private requests.

The chat runs with the real requests to a scripted model on 127.0.0.1, the voice conversation with
synthetic audio.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest
from clients import local_client
from fake_ollama import Call, FakeOllama, Kind, fake_ollama, tool_calls, verdict, words
from test_turn_speakers import GUEST, Room, scene

from pebbo.app import create_app
from pebbo.chat import ChatModel, TextChat
from pebbo.store import QUOTED_SUMMARY, WITHDRAWN_SUMMARY, Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.registry import ToolContext
from pebbo.voice.forgetting import content_words
from pebbo.voice.session import ConversationState
from pebbo.voice.summary import keep_summary, summarize

COFFEE = "Ich trinke meinen Kaffee mit viel Zucker."
FOOTBALL = "Mein Bruder Leon spielt Fussball."
SAILING = "I went sailing with my brother Leon."


def user(text: str, **more: Any) -> dict[str, Any]:
    return {"role": "user", "content": text, "confirmed": True, **more}


def quote(store: Store, person: Person, text: str) -> None:
    store.add_memory(person.id, "summary", f"{person.name} sagte: «{text}»", source=QUOTED_SUMMARY)


def used(store: Store, person: Person) -> str:
    return " ".join(m.text for m in store.memories(person.id, kind="summary", source=QUOTED_SUMMARY))


def withdrawn(store: Store, person: Person) -> str:
    return " ".join(m.text for m in store.memories(person.id, kind="summary", source=WITHDRAWN_SUMMARY))


class Chat:
    """Sara's phone chat, with Alex as another person in the household."""

    def __init__(self, ollama: FakeOllama, language: str = "de") -> None:
        self.store = Store(":memory:")
        self.sara = self.store.add_person("Sara", "owner")
        self.alex = self.store.add_person("Alex", "adult")
        self.calls: list[Call] = []
        # What Pebbo answered last, with what it did.
        self.said = ""
        # What the model answers.
        self.answer = "Gern!"
        self.ollama = ollama
        ollama.brain = self._think
        model = ChatModel(f"{ollama.url}/v1", "test", "test")
        text_chat = TextChat(self.store, lambda: model, language=language)
        self.client = local_client(create_app(store=self.store, chat=text_chat))
        pairing = self.client.post("/api/control/phones/pairings", json={"person_id": self.sara.id}).json()
        paired = self.client.post("/api/app/pair", json={"code": pairing["code"], "name": "Test"}).json()
        self.headers = {"Authorization": f"Bearer {paired['token']}"}
        for person in (self.sara, self.alex):
            quote(self.store, person, FOOTBALL)
            quote(self.store, person, SAILING)

    def _think(self, kind: Kind, _body: dict[str, Any]) -> dict[str, Any]:
        if kind == "consent":
            return verdict("zustimmung")
        return tool_calls(*(self.calls or [("nothing", {})])) if kind == "decide" else words(self.answer)

    def write(self, text: str, *calls: Call) -> str:
        """Write a message, let the action agent choose ``calls``, and return what the model knew."""
        self.calls = list(calls)
        reply = self.client.post("/api/app/chat", json={"text": text}, headers=self.headers)
        assert reply.status_code == 200
        self.said = " ".join([reply.json()["answer"], *reply.json()["actions"]])
        return str(self.ollama.asked("answer")[-1]["messages"][0]["content"])

    def agree_to_forget(self, fact: str) -> None:
        """Pebbo has asked whether to forget exactly this fact, and nothing is gone yet. Say yes."""
        assert f"Soll ich «{fact}» vergessen?" in self.said
        assert fact in {m.text for m in self.store.facts(self.sara.id)}
        self.write("Ja", ("forget", {"what": fact}))


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> Iterator[Chat]:
    monkeypatch.setattr("pebbo.phones.local_addresses", lambda: ["192.0.2.20"])
    with fake_ollama(lambda _kind, _body: words("")) as ollama:
        yield Chat(ollama)


@pytest.mark.parametrize(
    ("turns", "what"),
    [
        (("Welche Erinnerungen habe ich?", "Lösch die Erinnerung an den Zahnarzt."), "Zahnarzt"),
        (("Mach bitte das Licht aus.", "Kannst du auch die Erinnerung an den Zahnarzt löschen?"), "Zahnarzt"),
        (("Vergiss bitte nicht den Müll.", "Vergiss die Erinnerung an den Zahnarzt."), "Zahnarzt"),
        (("Turn off the light, please.", "Can you delete the reminder about the dentist?"), "Zahnarzt"),
        (("Please don't forget the parcel.", "Forget about the dentist reminder."), "Zahnarzt"),
    ],
)
def test_the_chat_keeps_its_context_when_a_reminder_is_cancelled(
    chat: Chat, turns: tuple[str, str], what: str
) -> None:
    chat.store.add_reminder(chat.sara.id, "Zahnarzt", time.time() + 3600)
    first, cancel = turns
    assert FOOTBALL in chat.write(first)
    assert FOOTBALL in chat.write(cancel, ("cancel_reminder", {"what": what}))
    assert chat.store.reminders(chat.sara.id) == []
    context = chat.write("Was macht mein Bruder gern?")
    assert FOOTBALL in context and SAILING in context
    assert withdrawn(chat.store, chat.sara) == ""


@pytest.mark.parametrize(
    "turns",
    [
        ("Ich war heute beim Arzt.", "Wie spät ist es?", "Äh, also, vergiss das mit dem Arzt bitte wieder."),
        ("Kannst du das, was ich gesagt habe? Also das mit dem Arzt, wieder vergessen?",),
        ("Mach das Licht aus und vergiss, was ich gesagt habe.",),
        ("I saw the doctor today.", "What time is it?", "Um, could you, uh, forget what I said?"),
        ("Turn off the light. Oh, and please don't remember that.",),
    ],
)
def test_the_chat_honours_a_request_to_forget_only_for_the_person(chat: Chat, turns: tuple[str, ...]) -> None:
    fact = chat.store.add_memory(chat.sara.id, "fact", "Mag Tee")
    *before, request = turns
    for text in before:
        assert FOOTBALL in chat.write(text)
    # The model answering this very message no longer gets the quotes, whatever the agent decides.
    context = chat.write(request)
    assert FOOTBALL not in context and SAILING not in context and "Mag Tee" in context
    assert FOOTBALL not in chat.write("Was macht mein Bruder gern?")
    # Nothing is deleted, and Alex is not affected.
    assert FOOTBALL in withdrawn(chat.store, chat.sara) and chat.store.memory_by_id(fact.id) is not None
    assert FOOTBALL in used(chat.store, chat.alex) and withdrawn(chat.store, chat.alex) == ""


NOT_FOR_OTHERS = [
    "Das geht niemanden etwas an.",
    "Das mit dem Kaffee soll weg.",
    "Tom darf nichts vom Zahnarzt wissen.",
    "Das soll unter uns bleiben.",
    "Ich will, dass das unter uns bleibt.",
    "That's nobody's business.",
    "What I said about the coffee is not true.",
    "I don't want anyone to know about the dentist.",
]


@pytest.mark.parametrize("text", NOT_FOR_OTHERS)
def test_a_private_wish_counts_without_the_forget_tool(chat: Chat, text: str) -> None:
    fact = chat.store.add_memory(chat.sara.id, "fact", "Mag Kaffee")
    assert FOOTBALL in chat.write("Wie spät ist es?")
    context = chat.write(text)  # The action agent chooses nothing.
    assert FOOTBALL not in context and SAILING not in context
    assert used(chat.store, chat.sara) == "" and chat.store.memory_by_id(fact.id) is not None
    assert FOOTBALL in used(chat.store, chat.alex)


@pytest.mark.parametrize("seconds", [2.0, 0.8])
@pytest.mark.parametrize("text", NOT_FOR_OTHERS)
def test_a_private_wish_counts_by_voice_without_the_forget_tool(text: str, seconds: float) -> None:
    async def play(room: Room) -> None:
        for person in (room.sara, room.alex):
            quote(room.store, person, SAILING)
        await room.turn(room.sara.id, FOOTBALL)
        await room.turn(room.sara.id if seconds > 1 else GUEST, text, seconds)
        assert used(room.store, room.sara) == ""
        await room.turn(room.sara.id, COFFEE)
        room.end()

    room = scene(play)
    # Neither what was said before it nor the wish itself is quoted later. What follows an unclear voice
    # is not quoted either.
    assert room.quotes(room.sara) == ([f"Sara sagte: «{COFFEE}»"] if seconds > 1 else [])
    assert SAILING in withdrawn(room.store, room.sara) and SAILING in used(room.store, room.alex)


@pytest.mark.parametrize(
    "text",
    [
        "Tom weiss nicht, wo der Schlüssel ist.",
        "Merk dir, dass Tom keine Nüsse essen darf.",
        "Im Bad geht kein Licht an.",
        "Tom doesn't know where the key is.",
    ],
)
def test_an_ordinary_sentence_costs_no_context(chat: Chat, text: str) -> None:
    assert FOOTBALL in chat.write(text) and FOOTBALL in chat.write("Danke")
    assert withdrawn(chat.store, chat.sara) == ""


@pytest.mark.parametrize("text", ["Sag bitte die Erinnerung ab.", "Cancel the reminder, please."])
def test_a_wrongly_chosen_forget_tool_does_not_cost_the_context(chat: Chat, text: str) -> None:
    forget: Call = ("forget", {"what": "die Erinnerung"})
    chat.store.add_memory(chat.sara.id, "fact", "Mag die Berge")  # Shares only "die" with it.
    assert FOOTBALL in chat.write(text, forget)
    assert FOOTBALL in chat.write("Danke")
    assert [m.text for m in chat.store.facts(chat.sara.id)] == ["Mag die Berge"]
    # In any other wording the tool still speaks for the person.
    chat.write("Das von meinem Bruder soll weg", forget)
    assert FOOTBALL not in chat.write("Danke")


DENTIST = "Hat Angst vor dem Zahnarzt"
DENTIST_REMINDER: Call = ("forget", {"what": "Erinnerung an den Zahnarzt"})


@pytest.mark.parametrize(
    ("text", "what"),
    [
        ("Sag die Erinnerung an den Zahnarzt ab.", "Erinnerung an den Zahnarzt"),
        ("Nein, sag bitte die Erinnerung ab.", "Angst vor dem Zahnarzt"),
        ("Lösch die Erinnerung, ich war schon beim Zahnarzt.", "Zahnarzt"),
        ("Lösch den Kalendereintrag beim Zahnarzt.", "Zahnarzt"),
        ("Vergiss nicht, dass ich Angst vor dem Zahnarzt habe!", "Hat Angst vor dem Zahnarzt"),
        ("Lösch nichts!", "Angst vor dem Zahnarzt"),
        ("Entferne die Erinnerung an den Zahnarzt.", "Hat Angst vor dem Zahnarzt"),
        ("Nimm die Milch vom Einkaufszettel.", "Hat Angst vor dem Zahnarzt"),
        ("Take milk off the shopping list.", "Hat Angst vor dem Zahnarzt"),
        ("Du darfst nicht alles vergessen.", "Hat Angst vor dem Zahnarzt"),
        ("Cancel the reminder about the Zahnarzt, please.", "Angst vor dem Zahnarzt"),
        ("Please don't forget that I am afraid of the dentist.", "Hat Angst vor dem Zahnarzt"),
        ("Don't delete anything!", "Hat Angst vor dem Zahnarzt"),
    ],
)
def test_a_wrongly_chosen_forget_tool_deletes_no_fact(chat: Chat, text: str, what: str) -> None:
    for person in (chat.sara, chat.alex):
        chat.store.add_memory(person.id, "fact", DENTIST)
    assert FOOTBALL in chat.write(text, ("forget", {"what": what}))
    context = chat.write("Danke")
    assert FOOTBALL in context and DENTIST in context and withdrawn(chat.store, chat.sara) == ""
    assert [m.text for m in chat.store.facts(chat.sara.id)] == [DENTIST]
    assert [m.text for m in chat.store.facts(chat.alex.id)] == [DENTIST]


@pytest.mark.parametrize(
    "text",
    [
        "Lösch die Erinnerung an den Zahnarzt und vergiss das mit dem Kaffee.",
        "Vergiss das mit dem Kaffee, aber nicht das mit dem Zahnarzt.",
        "Delete the reminder about the Zahnarzt and forget what I said about the Kaffee.",
    ],
)
def test_of_two_requests_only_the_one_to_forget_deletes_a_fact(chat: Chat, text: str) -> None:
    coffee = "Trinkt Kaffee mit Zucker"
    for person in (chat.sara, chat.alex):
        chat.store.add_memory(person.id, "fact", DENTIST)
        chat.store.add_memory(person.id, "fact", coffee)
    chat.write(text, DENTIST_REMINDER, ("forget", {"what": "das mit dem Kaffee"}))
    chat.agree_to_forget(coffee)
    assert [m.text for m in chat.store.facts(chat.sara.id)] == [DENTIST]
    assert {m.text for m in chat.store.facts(chat.alex.id)} == {DENTIST, coffee}
    assert used(chat.store, chat.sara) == "" and FOOTBALL in used(chat.store, chat.alex)


COFFEE_FACT = "Trinkt Kaffee mit Zucker"
ENGLISH_DENTIST = "Is afraid of the dentist"
ENGLISH_COFFEE = "Drinks coffee with sugar"
NO_DENTIST = "ich muss nicht mehr zum Zahnarzt"
REASONS = [
    (f"Lösch die Erinnerung, {NO_DENTIST}.", DENTIST),
    ("Ich gehe nicht mehr zum Zahnarzt, stell bitte den Wecker ab.", DENTIST),
    ("Sag den Termin ab. Ich will heute nicht zum Zahnarzt.", DENTIST),
    ("Stopp den Timer, wir brauchen keinen Zahnarzt mehr.", DENTIST),
    ("Lösch die Erinnerung, ich kann am Montag doch nicht zum Zahnarzt.", DENTIST),
    ("Lösch die Erinnerung, ich brauche keinen Kaffee mehr.", "Mag Kaffee"),
    ("Sag den Zahnarzttermin ab, ich muss nicht hin.", DENTIST),
    ("Delete the reminder, I don't have to go to the dentist anymore.", ENGLISH_DENTIST),
    ("I no longer need to see the dentist, cancel the appointment.", ENGLISH_DENTIST),
    ("Cancel the alarm, we're not going to the dentist.", ENGLISH_DENTIST),
    ("Stop the timer, I can't make it to the dentist.", ENGLISH_DENTIST),
]


@pytest.mark.parametrize(("text", "fact"), REASONS)
def test_a_negated_reason_next_to_a_reminder_costs_nothing(chat: Chat, text: str, fact: str) -> None:
    chat.store.add_memory(chat.sara.id, "fact", fact)
    for what in (fact, content_words(fact).pop(), "das gerade"):
        chat.write(text, ("forget", {"what": what}))
        assert [m.text for m in chat.store.facts(chat.sara.id)] == [fact]
    assert FOOTBALL in used(chat.store, chat.sara) and withdrawn(chat.store, chat.sara) == ""


@pytest.mark.parametrize(
    ("text", "fact"),
    [
        # A correction next to a reminder says all of the fact.
        ("Lösch die Erinnerung, ich habe keine Angst mehr vor dem Zahnarzt.", DENTIST),
        ("Lösch die Erinnerung, ich mag keinen Kaffee mehr.", "Mag Kaffee"),
        ("Cancel the reminder, I'm not afraid of the dentist anymore.", ENGLISH_DENTIST),
        ("Lösch die Erinnerung. Das mit dem Zahnarzt soll weg.", DENTIST),
        # Elsewhere a word of it is enough.
        ("Mach das Licht aus, ich trinke keinen Kaffee mehr.", COFFEE_FACT),
        ("Turn off the light, I don't drink coffee anymore.", ENGLISH_COFFEE),
        ("Ich trinke keinen Kaffee mehr.", COFFEE_FACT),
        (f"Lösch die Erinnerung, {NO_DENTIST}, und vergiss das mit dem Zahnarzt.", DENTIST),
    ],
)
def test_a_correction_still_deletes_the_fact(chat: Chat, text: str, fact: str) -> None:
    chat.store.add_memory(chat.sara.id, "fact", fact)
    chat.write(text, ("forget", {"what": fact}))
    chat.agree_to_forget(fact)
    assert chat.store.facts(chat.sara.id) == [] and used(chat.store, chat.sara) == ""


@pytest.mark.parametrize(
    "text",
    [
        "Lösch die Erinnerung, meine Adresse soll nicht gespeichert bleiben.",
        "Lösch die Erinnerung, ich will nicht, dass du meine Adresse kennst.",
        "Delete the reminder, I don't want you to know my address.",
    ],
)
def test_a_wish_about_what_pebbo_knows_is_no_reason(chat: Chat, text: str) -> None:
    chat.write(text, ("forget", {"what": "die Adresse"}))
    assert used(chat.store, chat.sara) == ""


@pytest.mark.parametrize("what", ["", "das", "das gerade", "eben", "zuletzt", "Das gerade eben.", "es"])
@pytest.mark.parametrize("text", ["Vergiss das bitte.", "Vergiss das mit dem Spanisch.", "Forget it."])
def test_nothing_remembered_before_means_nothing_to_delete(chat: Chat, text: str, what: str) -> None:
    facts = {"Lernt gerade Spanisch", "Mag das Eben"}
    for fact in sorted(facts):
        chat.store.add_memory(chat.sara.id, "fact", fact)
    chat.write(text, ("forget", {"what": what}))
    assert {m.text for m in chat.store.facts(chat.sara.id)} == facts


@pytest.mark.parametrize(
    ("text", "wrong"),
    [
        # The full text of the protected fact, which is also its most similar match.
        ("Vergiss das mit dem Kaffee, aber nicht das mit dem Zahnarzt.", DENTIST),
        ("Lösch die Erinnerung an den Zahnarzt und vergiss das mit dem Kaffee.", DENTIST),
        ("Vergiss nicht, dass ich Angst vor dem Zahnarzt habe, aber vergiss das mit dem Kaffee.", DENTIST),
        ("Lösch den Termin beim Zahnarzt und vergiss meine Kaffeevorliebe.", DENTIST),
        ("Vergiss alles ausser das mit dem Zahnarzt.", DENTIST),
        ("Vergiss alles über meinen Kaffee, nur nicht die Angst vor dem Zahnarzt.", DENTIST),
        # A reason is not what is to be forgotten.
        ("Lösch die Erinnerung, ich war schon beim Zahnarzt, und vergiss das mit dem Kaffee.", DENTIST),
        ("Ich war schon beim Zahnarzt, lösch die Erinnerung und vergiss das mit dem Kaffee.", DENTIST),
        ("Lösch die Erinnerung, ich war schon beim Zahnarzt, und vergiss das.", DENTIST),
        ("Vergiss das mit dem Kaffee, ich war heute beim Zahnarzt.", DENTIST),
        ("Delete the reminder, I was at the dentist already, and forget the coffee.", ENGLISH_DENTIST),
        (f"Lösch die Erinnerung, {NO_DENTIST}, und vergiss das mit dem Kaffee.", DENTIST),
        (f"Vergiss das mit dem Kaffee und sag den Termin ab, {NO_DENTIST}.", DENTIST),
        ("Delete the reminder, I'm not going to the dentist, and forget the coffee.", ENGLISH_DENTIST),
        # Only "das": the agent may have picked any fact for it.
        ("Vergiss das bitte wieder.", COFFEE_FACT),
        ("Turn off the light and forget what I said.", COFFEE_FACT),
        ("Vergiss das von heute morgen.", COFFEE_FACT),
        ("Ich war heute beim Zahnarzt. Vergiss das bitte.", DENTIST),
        ("Vergiss das, ich war schon beim Zahnarzt.", DENTIST),
        # A word of the fact that the sentence does not have.
        ("Vergiss das mit dem Kaffee, aber nicht das mit dem Zahnarzt.", "Angst"),
        ("Lösch die Erinnerung an den Zahnarzt und vergiss das mit dem Kaffee.", "die Angst"),
        # Another sentence for it, more than was asked for, and nothing but the wrong fact.
        ("Vergiss das mit dem Kaffee, aber nicht das mit dem Zahnarzt.", "Angst vor dem Zahnarzttermin"),
        ("Lösch die Erinnerung und vergiss das mit dem Kaffee.", DENTIST),
        ("Vergiss das mit dem Kaffee.", DENTIST),
        ("Delete the reminder about the dentist and forget what I said about the Kaffee.", DENTIST),
        ("Forget the coffee, but not the dentist.", ENGLISH_DENTIST),
        ("Forget the coffee, but not the dentist.", "afraid"),
        ("Cancel the dentist reminder and forget what I said about coffee.", ENGLISH_DENTIST),
        ("Don't forget that I am afraid of the dentist, but forget the coffee.", ENGLISH_DENTIST),
        ("Delete everything except what I said about the dentist.", ENGLISH_DENTIST),
        # The fact is German, the sentence English: no shared word protects it, but none asks for it either.
        ("Forget the coffee, but not the dentist.", DENTIST),
    ],
)
def test_the_fact_itself_must_be_what_the_sentence_asks_to_forget(chat: Chat, text: str, wrong: str) -> None:
    facts = [DENTIST, COFFEE_FACT, ENGLISH_DENTIST, ENGLISH_COFFEE, "Hat Angst vor Hunden"]
    for fact in facts:
        chat.store.add_memory(chat.sara.id, "fact", fact)
    chat.write(text, ("forget", {"what": wrong}))
    assert {m.text for m in chat.store.facts(chat.sara.id)} == set(facts)
    # The request to forget still counts for the quotes.
    assert used(chat.store, chat.sara) == ""


@pytest.mark.parametrize(
    ("text", "what", "gone", "at_once"),
    [
        ("Vergiss das mit dem Kaffee, aber nicht das mit dem Zahnarzt.", COFFEE_FACT, COFFEE_FACT, False),
        (
            "Lösch die Erinnerung an den Zahnarzt und vergiss das mit dem Kaffee.",
            "Trinkt Kaffee, hat Angst vor dem Zahnarzt",
            COFFEE_FACT,
            False,
        ),
        ("Mach das Licht aus und vergiss meine Kaffeevorliebe.", COFFEE_FACT, COFFEE_FACT, False),
        (
            "Lösch die Erinnerung, ich war schon beim Zahnarzt, und vergiss das mit dem Kaffee.",
            COFFEE_FACT,
            COFFEE_FACT,
            False,
        ),
        ("Ich habe Angst vor dem Zahnarzt. Vergiss das bitte wieder.", DENTIST, DENTIST, False),
        ("Vergiss, dass ich krank bin und Angst vor dem Zahnarzt habe.", DENTIST, DENTIST, False),
        ("Forget the coffee, but not the dentist.", ENGLISH_COFFEE, ENGLISH_COFFEE, False),
        (
            "Turn off the light and forget that I drink coffee with sugar.",
            ENGLISH_COFFEE,
            ENGLISH_COFFEE,
            False,
        ),
        ("Turn off the light and forget what I said about the Kaffee.", COFFEE_FACT, COFFEE_FACT, False),
        ("Lösch den Timer und vergiss meine Zahnarztangst.", DENTIST, DENTIST, False),
        ("Delete the timer and forget my coffees.", ENGLISH_COFFEE, ENGLISH_COFFEE, False),
        ("Vergiss, dass ich Angst vor dem Zahnarzt habe.", DENTIST, DENTIST, True),
        ("Das von heute morgen mit dem Kaffee soll weg.", COFFEE_FACT, COFFEE_FACT, False),
    ],
)
def test_what_is_asked_for_is_forgotten_next_to_other_requests(
    chat: Chat, text: str, what: str, gone: str, at_once: bool
) -> None:
    facts = {DENTIST, COFFEE_FACT, ENGLISH_DENTIST}
    if gone == ENGLISH_COFFEE:
        facts.add(ENGLISH_COFFEE)
    for fact in sorted(facts):
        chat.store.add_memory(chat.sara.id, "fact", fact)
    chat.write(text, ("forget", {"what": what}))
    if not at_once:
        chat.agree_to_forget(gone)
    assert {m.text for m in chat.store.facts(chat.sara.id)} == facts - {gone}


@pytest.mark.parametrize(
    ("text", "gone"),
    [
        ("Vergiss das bitte wieder.", True),
        ("Mach das Licht aus und vergiss das wieder.", True),
        ("Vergiss das mit dem Kaffee.", True),
        ("Vergiss das mit dem Zahnarzt.", False),
        ("Vergiss das mit dem Zahnarzt, aber nicht das mit dem Kaffee.", False),
        ("Lösch die Erinnerung an den Kaffee und vergiss das andere.", False),
        ("Forget what I said, but not the Kaffee.", False),
    ],
)
def test_the_last_memory_goes_only_if_the_sentence_means_it(chat: Chat, text: str, gone: bool) -> None:
    chat.store.add_memory(chat.sara.id, "fact", DENTIST)
    chat.write("Merk dir das.", ("remember", {"text": COFFEE_FACT, "explicit": True}))
    chat.write(text, ("forget", {"what": "zuletzt"}))
    if gone:
        chat.agree_to_forget(COFFEE_FACT)
    assert {m.text for m in chat.store.facts(chat.sara.id)} == {DENTIST} | (set() if gone else {COFFEE_FACT})


def test_a_fact_that_only_partly_fits_is_not_deleted(chat: Chat) -> None:
    partly = ["Hat Angst vor dem Zahnarzt", "Trinkt nach dem Zahnarzt Kaffee"]
    for fact in partly:
        chat.store.add_memory(chat.sara.id, "fact", fact)
    # It is also about what is to be kept.
    text = "Vergiss das mit dem Kaffee, aber nicht das mit dem Zahnarzt."
    chat.write(text, ("forget", {"what": partly[1]}))
    # Another fact fits the sentence better.
    dogs = chat.store.add_memory(chat.sara.id, "fact", "Hat Angst vor Hunden")
    text = "Vergiss, dass ich Angst vor Hunden habe."
    # It says that fact in full, so that one goes, and not the one the agent chose.
    chat.write(text, ("forget", {"what": partly[0]}))
    assert {m.text for m in chat.store.facts(chat.sara.id)} == set(partly)
    chat.store.add_memory(chat.sara.id, "fact", dogs.text)
    chat.write(text, ("forget", {"what": "Angst vor Hunden"}))
    assert {m.text for m in chat.store.facts(chat.sara.id)} == set(partly)


@pytest.mark.parametrize(
    ("text", "what", "fact", "at_once"),
    [
        ("Lösch den Timer, die Erinnerung und alles über mich.", "Zahnarzt", DENTIST, False),
        (
            "Lösch die Erinnerung und die Adresse von Tom.",
            "Adresse von Tom",
            "Tom hat die Adresse Seeweg 1",
            False,
        ),
        ("Vergiss meine Abneigung gegen laute Musik.", "laute Musik", "Mag keine laute Musik", False),
        ("Forget my alarm code.", "alarm code", "The alarm code is on the fridge", False),
        ("Vergiss, dass ich Angst vor dem Zahnarzt habe.", "Angst vor dem Zahnarzt", DENTIST, True),
    ],
)
def test_an_explicit_request_to_forget_still_deletes_the_fact(
    chat: Chat, text: str, what: str, fact: str, at_once: bool
) -> None:
    for person in (chat.sara, chat.alex):
        chat.store.add_memory(person.id, "fact", fact)
    assert FOOTBALL not in chat.write(text, ("forget", {"what": what}))
    if not at_once:
        chat.agree_to_forget(fact)
    assert chat.store.facts(chat.sara.id) == []
    assert [m.text for m in chat.store.facts(chat.alex.id)] == [fact]
    # The quotes are only marked, and no longer used, also without the tool.
    assert FOOTBALL in withdrawn(chat.store, chat.sara) and FOOTBALL in used(chat.store, chat.alex)


@pytest.mark.parametrize(
    "text", ["Nein, mach das Licht aus.", "No, turn off the lamp.", "Nein, lösch Milch vom Einkaufszettel."]
)
def test_an_everyday_no_after_an_answer_keeps_what_was_said(text: str) -> None:
    answer = {"role": "assistant", "content": "Soll ich noch etwas tun?"}
    said = [user(FOOTBALL), user(COFFEE), answer]
    assert summarize([*said, user(text)], "Sara") == f"Sara sagte: «{FOOTBALL}» «{COFFEE}»"
    assert summarize([*said, user("Nein, mit der Lampe meinte ich Leon.")], "Sara") is None


def test_a_corrected_fact_replaces_what_older_quotes_say(chat: Chat) -> None:
    store, sara, alex = chat.store, chat.sara, chat.alex
    store.add_memory(sara.id, "fact", "Trinkt Kaffee mit Zucker")
    quote(store, sara, COFFEE)
    quote(store, alex, COFFEE)
    assert COFFEE in chat.write("Hallo")
    new = {"text": "Trinkt Kaffee ohne Zucker", "explicit": True, "replaces": "Trinkt Kaffee mit Zucker"}
    chat.write("Ich trinke ihn jetzt ohne Zucker.", ("remember", new))

    context = chat.write("Wie trinke ich meinen Kaffee?")
    assert "Trinkt Kaffee ohne Zucker" in context and COFFEE not in context
    # The other quotes stay. If one still contradicts a fact, the model is told what counts.
    assert FOOTBALL in context and context.index("Trinkt Kaffee ohne") < context.index(
        "gilt nur das von oben"
    )
    assert COFFEE in withdrawn(store, sara) and COFFEE in used(store, alex)


def test_correcting_a_fact_through_the_control_api_also_replaces_old_quotes(chat: Chat) -> None:
    store, sara = chat.store, chat.sara
    fact = store.add_memory(sara.id, "fact", "Trinkt Kaffee mit Zucker")
    household = store.add_memory(None, "fact", "Der Kaffee steht im Schrank")
    quote(store, sara, COFFEE)
    for memory, text in ((fact, fact.text), (household, "Der Kaffee mit Zucker ist im Regal")):
        patch = {"text": text, "version": memory.version}
        assert chat.client.patch(f"/api/control/memories/{memory.id}", json=patch).status_code == 204
    assert COFFEE in used(store, sara)
    patch = {"text": "Trinkt Kaffee ohne Zucker", "version": fact.version}
    assert chat.client.patch(f"/api/control/memories/{fact.id}", json=patch).status_code == 204
    assert COFFEE in withdrawn(store, sara) and FOOTBALL in used(store, sara)


def test_ordinary_requests_do_not_push_statements_out_of_a_summary() -> None:
    requests = ["Lösch die Erinnerung an den Zahnarzt.", "Mach bitte das Licht im Wohnzimmer aus."]
    assert summarize([user(FOOTBALL), user(COFFEE), *map(user, requests)], "Sara") == (
        f"Sara sagte: «{FOOTBALL}» «{COFFEE}»"
    )
    english = ["Delete the reminder about the dentist.", "Can you turn off the light in the kitchen?"]
    assert summarize([user(SAILING), *map(user, english)], "Sara") == (
        f"Sara sagte: «{SAILING}» «{english[-1]}»"
    )


@pytest.mark.parametrize("request_text", ["Um, forget what I said, please.", "Keep that to yourself."])
def test_an_english_request_gives_up_what_was_said_before(request_text: str) -> None:
    store = Store(":memory:")
    sara = store.add_person("Sara", "owner")
    quote(store, sara, FOOTBALL)
    keep_summary(store, sara, [user(SAILING), user("What time is it?"), user(request_text), user(COFFEE)])
    assert used(store, sara) == f"Sara sagte: «{COFFEE}»" and FOOTBALL in withdrawn(store, sara)


@pytest.mark.parametrize("correction", ["No, on Saturday.", "Sorry, I meant Saturday."])
def test_an_english_correction_stays_with_its_statement(correction: str) -> None:
    cinema = "I am going to the cinema on Friday."
    assert summarize([user(cinema), user(correction)], "Sara") == f"Sara sagte: «{cinema}» «{correction}»"
    answer = {"role": "assistant", "content": "Schön!"}
    assert summarize([user(cinema), answer, user(correction)], "Sara") is None
    assert summarize([user(cinema), answer, user("No thank you.")], "Sara") == f"Sara sagte: «{cinema}»"


async def correct(room: Room) -> None:
    """The action agent corrects Sara's fact in the turn just handled."""
    context = ToolContext(room.store, room.store.person(room.sara.id), room.state)
    new = {"text": "Trinkt Kaffee ohne Zucker", "explicit": True, "replaces": "Trinkt Kaffee mit Zucker"}
    assert (await builtin_tools().call("remember", new, context)).outcome == "stored"


@pytest.mark.parametrize(("seconds", "quoted"), [(2.0, " «Jetzt ohne Zucker.»"), (0.8, "")])
def test_a_correction_counts_in_the_same_conversation_even_if_it_is_not_quoted(
    seconds: float, quoted: str
) -> None:
    async def play(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", "Trinkt Kaffee mit Zucker")
        await room.turn(room.sara.id, FOOTBALL)
        await room.turn(room.sara.id, COFFEE)
        await room.turn(room.sara.id, "Jetzt ohne Zucker.", seconds)
        await correct(room)
        room.end()

    room = scene(play)
    assert room.quotes(room.sara) == [f"Sara sagte: «{FOOTBALL}»{quoted}"]


def test_unclear_and_mixed_voices_never_reach_a_summary_and_cost_no_context() -> None:
    async def play(room: Room) -> None:
        quote(room.store, room.sara, SAILING)
        await room.turn(room.sara.id, FOOTBALL)
        await room.turn(GUEST, "Lösch die Erinnerung an den Zahnarzt.", seconds=0.8)  # Too short to identify.
        await room.speak(GUEST)
        await room.speak(room.sara.id, 5.0)
        room.write("Ich gehe morgen allein in die Berge.")  # Two voices in one turn.
        await room.handle()
        room.end()

    room = scene(play)
    assert set(room.quotes(room.sara)) == {f"Sara sagte: «{SAILING}»", f"Sara sagte: «{FOOTBALL}»"}
    assert room.quotes(room.alex) == [] and withdrawn(room.store, room.sara) == ""


def test_a_request_to_forget_counts_for_the_person_who_speaks() -> None:
    async def play(room: Room) -> None:
        for person in (room.sara, room.alex):
            quote(room.store, person, SAILING)
        await room.turn(room.sara.id, FOOTBALL)
        await room.turn(GUEST, "Vergiss das bitte wieder.")  # A guest withdraws nothing of Sara's.
        assert SAILING in used(room.store, room.sara)
        await room.turn(room.alex.id, "Also, vergiss das bitte wieder.")
        room.end()

    room = scene(play)
    assert SAILING in used(room.store, room.sara) and FOOTBALL in used(room.store, room.sara)
    assert room.quotes(room.alex) == [] and SAILING in withdrawn(room.store, room.alex)


def test_an_unclear_voice_can_only_stop_the_use_of_quotes() -> None:
    async def play(room: Room) -> None:
        quote(room.store, room.sara, SAILING)
        room.store.add_memory(room.sara.id, "fact", "Mag Tee")
        await room.turn(room.sara.id, FOOTBALL)
        await room.turn(GUEST, "Vergiss das bitte wieder.", seconds=0.8)
        room.end()

    room = scene(play)
    assert room.quotes(room.sara) == [] and SAILING in withdrawn(room.store, room.sara)
    assert [m.text for m in room.store.facts(room.sara.id)] == ["Mag Tee"]


def test_forgetting_needs_more_than_a_filler_word_in_common() -> None:
    async def play(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", "Geht mit dem Hund in den Wald")
        context = ToolContext(room.store, room.sara, ConversationState(room.store, recognizer=None))
        tools = builtin_tools()
        for what in ("das mit dem Auto", "das", "den Termin"):
            assert (await tools.call("forget", {"what": what}, context)).outcome == "missing"
        # The caller has to name the very fact if there is no sentence and nobody to ask.
        assert (await tools.call("forget", {"what": "das mit dem Hund"}, context)).outcome == "asked"
        what = "Geht mit dem Hund in den Wald"
        assert (await tools.call("forget", {"what": what}, context)).outcome == "deleted"

    scene(play)
