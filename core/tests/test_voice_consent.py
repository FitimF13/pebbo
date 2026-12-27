"""Pebbo recognises a voice only while its person's own consent stands (decision 183).

A new profile starts without it. A person gives it in a conversation, in one sentence with their name,
or on their own paired phone. The owner can give it for their own voice in the control centre, and for
nobody else. All people are made up, every voice is a vector of made-up numbers.
"""

import asyncio
import sqlite3
import time
from pathlib import Path

import numpy as np
import pytest
from clients import local_client
from consents import agree, known_by_voice, pause
from fastapi.testclient import TestClient
from number_reuse import give_numbers_again
from test_phones import bearer, pair
from test_turn_speakers import GUEST, Decisions, Room, decisions, scene
from test_voice_claims import CLAIMS, PEOPLE, confirm, conversation, earlier_database, introduced, voice

from pebbo import phones
from pebbo.app import create_app
from pebbo.people.speaker import SpeakerRecognizer
from pebbo.store import Person, Store, VoiceClaim
from pebbo.store import hash_of_token as phone_hash
from pebbo.tools import builtin_tools
from pebbo.tools.memory import _INTRODUCTIONS
from pebbo.tools.registry import ToolContext, ToolResult
from pebbo.voice.session import ConversationState, SpokenTurn, Voice
from pebbo.voice_consent import AGREED_TO, ChildsVoice, NotAgreed, agreed_name, takes_back

__all__ = ["decisions"]  # A fixture.

VOICE = "/api/app/voice"
# What the page of the owner sends for their own voice.
AGREES: dict[str, object] = {"voice_enabled": True, "agreed_to": AGREED_TO}
ONLY_THEMSELVES = (
    "Nur die Person selbst kann der Stimmerkennung zustimmen, im Gespräch oder an ihrem gekoppelten Handy."
)


@pytest.fixture(autouse=True)
def own_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing here may find the data directory or the addresses of a real instance."""
    monkeypatch.setenv("PEBBO_DATA_DIR", str(tmp_path / "instance"))
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])


@pytest.fixture
def store() -> Store:
    return Store(":memory:")


def now(store: Store, person: Person) -> Person:
    found = store.person(person.id)
    assert found is not None
    return found


def rows(store: Store, query: str) -> list[tuple[object, ...]]:
    database, lock = store.extension("")
    with lock:
        return [tuple(row) for row in database.execute(query)]


def says(state: ConversationState, sentence: str, name: str, seed: int | None = 1) -> ToolResult:
    """A voice nobody knows says a sentence, and the action agent takes it for an introduction."""
    revision, _epochs = state.store.voice_snapshot()
    heard = Voice(1, fresh=True, done=True, people_revision=revision)
    heard.unknown_print = None if seed is None else voice(seed)
    state.turns = [SpokenTurn({"role": "user"}, [heard])]
    state.last_utterance = sentence
    context = ToolContext(state.store, None, state)
    return asyncio.run(builtin_tools().call("introduce", {"name": name}, context))


# A new profile --------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["owner", "adult", "child", "colleague"])
def test_a_new_profile_has_voice_recognition_off(store: Store, role: str) -> None:
    person = store.add_person("Sara", role)  # type: ignore[arg-type]
    assert (person.voice_enabled, person.voice_status, person.voice_consent) == (False, "off", None)
    # Neither is a voice kept for it, however it got here.
    assert not store.save_voiceprint(person.id, voice(1), 1)
    with pytest.raises(NotAgreed):
        store.add_voice_claim("Sara", voice(1))
    assert rows(store, "SELECT * FROM voiceprints") == rows(store, "SELECT * FROM voice_claims") == []


def test_the_switch_in_the_database_allows_nothing_on_its_own(store: Store) -> None:
    sara = store.add_person("Sara", "adult")
    database, lock = store.extension("")
    with lock, database:
        database.execute("UPDATE people SET voice_enabled = 1")
        database.execute("INSERT INTO voiceprints VALUES (?, ?, 5, 0)", (sara.id, voice(1).tobytes()))
    assert now(store, sara).voice_status == "ask" and store.voiceprints() == {}
    assert store.voice_snapshot()[1] == {}


# Who can agree ----------------------------------------------------------------------------


def test_the_owner_agrees_for_their_own_voice_and_for_nobody_else(store: Store) -> None:
    client = local_client(create_app(store=store))
    alex, sara, noah = (
        client.post(PEOPLE, json={"name": name, "role": role}).json()["id"]
        for name, role in (("Alex", "owner"), ("Sara", "adult"), ("Noah", "child"))
    )

    def switch(person: int, **change: object) -> tuple[int, str]:
        answer = client.patch(f"{PEOPLE}/{person}", json=change)
        return answer.status_code, answer.json().get("detail", "")

    before = time.time()
    # A page from before the text changed, or before there was one, agrees to nothing.
    changed = "Wozu du zustimmst, hat sich geändert. Lies es noch einmal."
    for other_text in ({}, {"agreed_to": None}, {"agreed_to": "voice-0"}):
        assert switch(alex, voice_enabled=True, **other_text) == (409, changed)
    assert store.voiceprints() == {} and rows(store, "SELECT * FROM voice_consents") == []
    assert switch(alex, **AGREES) == (200, "")
    for other in (sara, noah):
        assert switch(other, **AGREES) == (403, ONLY_THEMSELVES)
        assert switch(other, voice_paused=False) == (403, ONLY_THEMSELVES)
        assert switch(other, voice_paused=True) == (403, ONLY_THEMSELVES)
    ((person, agreed_to, agreed_at, via, paused_at),) = rows(store, "SELECT * FROM voice_consents")
    assert (person, agreed_to, via, paused_at) == (alex, AGREED_TO, "control centre", None)
    assert isinstance(agreed_at, float) and before <= agreed_at <= time.time()
    listed = {entry["name"]: entry for entry in client.get(PEOPLE).json()}
    assert (listed["Alex"]["voice_status"], listed["Alex"]["voice_agreed_via"]) == ("on", "control centre")
    assert listed["Alex"]["voice_agreed_at"] == agreed_at
    assert [listed[name]["voice_status"] for name in ("Sara", "Noah")] == ["off", "off"]

    # What the owner can do for others is to end it.
    known_by_voice(store, Person(sara, "Sara", "adult", False, 0), voice(1))
    assert switch(sara, voice_enabled=False) == (200, "")
    assert store.voiceprints() == {} and rows(store, "SELECT person_id FROM voice_consents") == [(alex,)]


def test_the_owner_pauses_and_resumes_their_own_voice(store: Store) -> None:
    client = local_client(create_app(store=store))
    alex = client.post(PEOPLE, json={"name": "Alex", "role": "owner"}).json()["id"]
    nothing = client.patch(f"{PEOPLE}/{alex}", json={"voice_paused": False})
    assert (nothing.status_code, nothing.json()["detail"]) == (
        409,
        "Dafür fehlt die Zustimmung zur Stimmerkennung.",
    )
    client.patch(f"{PEOPLE}/{alex}", json=AGREES)
    store.save_voiceprint(alex, voice(1), 5)
    for paused, status in ((True, "paused"), (False, "on")):
        shown = client.patch(f"{PEOPLE}/{alex}", json={"voice_paused": paused}).json()
        assert (shown["voice_status"], shown["voice_samples"]) == (status, 5)
    # Switching off deletes the voice, and a pause keeps it. Both at once does neither.
    for paused in (True, False):
        both = client.patch(f"{PEOPLE}/{alex}", json={"voice_enabled": False, "voice_paused": paused})
        assert both.status_code == 422 and set(store.voiceprints()) == {alex}


def test_a_person_agrees_on_their_own_phone(store: Store) -> None:
    client = local_client(create_app(store=store))
    alex, sara = store.add_person("Alex", "owner"), store.add_person("Sara", "adult")
    phone = bearer(pair(client, sara.id)["token"])
    assert client.get(VOICE, headers=phone).json() == {
        "status": "off",
        "samples": 0,
        "agreed_at": None,
        "agreed_via": None,
        "paused_at": None,
        "can_agree": True,
        "asks_for": AGREED_TO,
    }
    assert client.get(VOICE).status_code == 401

    other = client.post(f"{VOICE}/agree", json={"agreed_to": "voice-0"}, headers=phone)
    assert other.status_code == 409 and now(store, sara).voice_status == "off"
    agreed = client.post(f"{VOICE}/agree", json={"agreed_to": AGREED_TO}, headers=phone).json()
    assert (agreed["status"], agreed["agreed_via"]) == ("on", "phone")
    assert now(store, sara).voice_enabled and not now(store, alex).voice_enabled
    # Agreeing twice does not change when it was given.
    again = client.post(f"{VOICE}/agree", json={"agreed_to": AGREED_TO}, headers=phone).json()
    assert again == agreed

    # The name alone keeps nothing. The whole sentence does, and the owner says whose voice it is.
    talk = conversation(store)
    assert says(talk, "Ich bin Sara", "Sara").outcome == "waiting" and store.voice_claims() == []
    assert says(talk, "Ich bin Sara und du darfst dir meine Stimme merken", "Sara").outcome == "claimed"
    [claim] = store.voice_claims()
    assert client.post(f"{CLAIMS}/{claim.id}/confirm", json={"person_id": sara.id}).status_code == 204
    assert client.get(VOICE, headers=phone).json()["samples"] == 1
    assert client.get(PEOPLE).json()[1]["voice_agreed_via"] == "phone"


def test_a_child_agrees_nowhere(store: Store) -> None:
    client = local_client(create_app(store=store))
    store.add_person("Alex", "owner")
    noah = store.add_person("Noah", "child")
    phone = bearer(pair(client, noah.id)["token"])
    assert client.get(VOICE, headers=phone).json()["can_agree"] is False
    refused = client.post(f"{VOICE}/agree", json={"agreed_to": AGREED_TO}, headers=phone)
    assert (refused.status_code, refused.json()["detail"]) == (
        409,
        "Stimmen von Kindern werden nicht gespeichert.",
    )
    with pytest.raises(ChildsVoice):
        introduced(store, "Noah", voice(1))
    # A voice that agreed under another name is not given to a child either.
    kim = introduced(store, "Kim", voice(1))
    assert confirm(store, kim.id, noah.id) == "child"
    said = says(conversation(store), "Ich bin Noah und du darfst dir meine Stimme merken", "Noah")
    assert said.outcome == "refused" and "Kind" not in said.say and store.voice_claims() == [kim]
    assert now(store, noah).voice_status == "off" and rows(store, "SELECT * FROM voice_consents") == []


@pytest.mark.parametrize("action", ["agree", "pause", "resume", "withdraw"])
def test_a_phone_whose_pairing_just_ended_decides_nothing(store: Store, action: str) -> None:
    client = local_client(create_app(store=store))
    sara = known_by_voice(store, store.add_person("Sara", "adult"), voice(1), 4)
    paired = pair(client, sara.id)
    number, token = paired["phone"]["id"], paired["token"]
    if action == "agree":
        store.withdraw_voice(sara.id)
    elif action == "resume":
        store.pause_voice(sara.id, (number, phone_hash(token)))
    before = now(store, sara)
    store.remove_phone(number)

    with pytest.raises(LookupError):
        if action == "agree":
            store.agree_by_phone(sara.id, number, phone_hash(token), AGREED_TO)
        elif action == "pause":
            store.pause_voice(sara.id, (number, phone_hash(token)))
        elif action == "resume":
            store.resume_voice(sara.id, (number, phone_hash(token)))
        else:
            store.withdraw_voice(sara.id, (number, phone_hash(token)))
    assert now(store, sara) == before


def test_a_phone_decides_only_about_its_own_person(store: Store) -> None:
    client = local_client(create_app(store=store))
    alex = known_by_voice(store, store.add_person("Alex", "owner"), voice(1), 4)
    sara = known_by_voice(store, store.add_person("Sara", "adult"), voice(2), 4)
    token = pair(client, alex.id)["token"]
    with pytest.raises(LookupError):
        store.pause_voice(sara.id, (store.phones()[0].id, phone_hash(token)))
    assert client.delete(VOICE, headers=bearer(token)).json()["status"] == "off"
    assert set(store.voiceprints()) == {sara.id}


# Agreeing in a conversation ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sentence", "name"),
    [
        ("Ich bin Sara und du darfst dir meine Stimme merken.", "Sara"),
        ("Hey Pebbo, ja, ich bin Sara, du darfst dir gerne meine Stimme merken!", "Sara"),
        ("Du darfst dir meine Stimme merken, ich bin Sara", "Sara"),
        ("Mein Name ist Anna-Lena. Du darfst meine Stimme erkennen.", "Anna-Lena"),
        ("Ich heiße Sara und bin einverstanden, dass du dir meine Stimme merkst.", "Sara"),
        ("Ich bin die Sara, merk dir bitte meine Stimme", "Sara"),
        ("Ich bin Sara und ich erlaube dir, meine Stimme zu merken, danke", "Sara"),
        ("Hey Pebbo, I'm Sara and you may remember my voice.", "Sara"),
        ("My name is Sara. Yes, you can recognise my voice", "Sara"),
        ("You may remember my voice, I am Sara", "Sara"),
        ("Ich heisse Kim Keller, und du darfst dir meine Stimme merken.", "Kim Keller"),
        ("Ich bin Ruth von Arx und bin einverstanden, dass du dir meine Stimme merkst.", "Ruth von Arx"),
        ("Ich bin Ayşe O’Neill-Yıldız und du darfst dir meine Stimme merken", "Ayşe O'Neill-Yıldız"),
        ("Ich bin einverstanden, dass du dir meine Stimme merkst. Ich bin Sara.", "Sara"),
        ("I agree that you may remember my voice. My name is Kim Keller.", "Kim Keller"),
        ("Ich bin damit einverstanden, dass du dir meine Stimme merkst, ich bin Sara", "Sara"),
        ("Ich bin Sara und damit einverstanden, dass du dir meine Stimme merkst.", "Sara"),
    ],
)
def test_one_whole_sentence_with_the_name_is_a_consent(sentence: str, name: str) -> None:
    assert agreed_name(sentence) == name


@pytest.mark.parametrize(
    "sentence",
    [
        "Ich bin Sara",
        "Ja",
        "Du darfst dir meine Stimme merken",
        "Ich bin Sara und du darfst dir meine Stimme nicht merken",
        "Ich bin nicht Sara und du darfst dir meine Stimme merken",
        "Ich bin Sara, du darfst dir meine Stimme merken?",
        "Ich bin Sara, darfst du dir meine Stimme merken",
        "Ich bin Sara und du darfst dir seine Stimme merken",
        "Ich bin Sara und du darfst dir meine Stimme merken, wenn Alex das will",
        "Alex sagt, ich bin Sara und du darfst dir meine Stimme merken",
        "Ich bin Sara und du darfst dir meine Stimme merken, aber nur heute",
        "Nein, ich bin Sara, du darfst dir meine Stimme merken",
        "I'm Sara and you may not remember my voice",
        "I'm Sara and you may never remember my voice",
        "I'm Sara, may you remember my voice",
        # A refusal, whose first word stands where the name would.
        "Ich bin nicht einverstanden, dass du dir meine Stimme merkst.",
        "Ich bin nie einverstanden, dass du dir meine Stimme merkst",
        "Ich bin kaum einverstanden, dass du dir meine Stimme merkst",
        "Ich bin gar nicht einverstanden dass du dir meine Stimme merkst",
        "ICH BIN NICHT EINVERSTANDEN, DASS DU DIR MEINE STIMME MERKST",
        "Ich bin Nicht einverstanden, dass du dir meine Stimme merkst",
        "Ich bin dagegen, merk dir meine Stimme",
        "Ich bin unsicher, du darfst dir meine Stimme merken",
        "Mein Name ist egal, du darfst dir meine Stimme merken",
        "I am not okay, you may remember my voice",
        "I'm unsure, you may remember my voice",
        "I am never happy and you may remember my voice",
        "I do not agree that you may remember my voice. I am Sara.",
        # Swiss spelling and dialect.
        "Ich heisse Sara und du darfst dir meine Stimme nicht merken",
        "Ich heisse nicht Sara, du darfst dir meine Stimme merken",
        "I heisse Sara und du dörfsch dir mini Stimm nöd merke",
        # Taken back in the same breath or in the next sentence.
        "Ich bin Sara und du darfst dir meine Stimme merken, nein, doch nicht",
        "Ich bin Sara und du darfst dir meine Stimme merken. Nein, doch nicht.",
        "Ich bin Sara, nein, du darfst dir meine Stimme merken",
        "I'm Sara and you may remember my voice. Actually, no.",
        "Ich bin Sara und du darfst dir meine Stimme merken...",
        # A question, a condition, a quote.
        "Ich bin Sara und du darfst dir meine Stimme merken, oder?",
        "Ich bin Sara und du darfst dir meine Stimme merken, falls Alex einverstanden ist",
        "If I am Sara you may remember my voice",
        "«Ich bin Sara und du darfst dir meine Stimme merken»",
        "Sie sagte: „Ich bin Sara und du darfst dir meine Stimme merken“",
        # About somebody else.
        "Das ist Sara und du darfst dir ihre Stimme merken",
        "Hier ist Sara, du darfst dir meine Stimme merken",
        "This is Sara and you may remember my voice",
        "Ich bin der Freund von Sara, du darfst dir meine Stimme merken",
        "Ich bin Sara und Alex darf sich meine Stimme merken",
        "Ich bin damit nicht einverstanden, dass du dir meine Stimme merkst, ich bin Sara",
        # Somebody who belongs to Sara.
        "I'm Sara's Mom and you may remember my voice",
        "I'm Sara’s Mom and you may remember my voice",
        "Ich bin Sara's Mann und du darfst dir meine Stimme merken",
        "Ich bin Thomas' Frau und du darfst dir meine Stimme merken",
    ],
)
def test_anything_else_is_no_consent(sentence: str) -> None:
    assert agreed_name(sentence) is None


@pytest.mark.parametrize(
    "sentence",
    [
        "Ich bin nicht einverstanden, dass du dir meine Stimme merkst.",
        "Ich bin Sara und du darfst dir meine Stimme nicht merken",
        "Ich bin nicht Sara",
        "I'm Sara and you may not remember my voice",
        "",
    ],
)
@pytest.mark.parametrize("stands", [False, True])
def test_a_refusal_stores_no_voice_whatever_name_the_agent_gives(
    store: Store, sentence: str, stands: bool
) -> None:
    sara = store.add_person("Sara", "owner")
    if stands:
        agree(store, sara)
    for name in ("Sara", "Nicht", "Kim"):
        said = says(conversation(store), sentence, name)
        # Whoever just said no is not asked for a yes.
        assert (said.outcome, said.say) == ("ignored", "")
    assert store.voice_claims() == []


@pytest.mark.parametrize(
    ("then", "stays"),
    [
        ("Nein, doch nicht.", False),
        ("Ach nein, lieber nicht", False),
        ("Actually, no", False),
        ("Merk dir meine Stimme doch nicht", False),
        ("Bitte nicht", False),
        ("Warte, nein", False),
        ("I changed my mind", False),
        ("Ich verbiete es", False),
        ("Hör auf", False),
        ("I refuse", False),
        ("Wie wird das Wetter morgen?", True),
        ("Danke, und wie spät ist es?", True),
    ],
)
def test_the_next_sentence_can_take_it_back(decisions: Decisions, then: str, stays: bool) -> None:
    agrees = "Ich bin Mia und du darfst dir meine Stimme merken"

    async def play(room: Room) -> None:
        await room.ask(GUEST, agrees, [("introduce", {"name": "Mia"})], seconds=3.0)
        assert len(room.store.voice_claims()) == 1
        await room.ask(GUEST, then, [], seconds=3.0)
        assert len(room.store.voice_claims()) == stays
        # Later a plain no is about something else, and a no to the voice still counts.
        if not stays:
            await room.ask(GUEST, agrees, [("introduce", {"name": "Mia"})], seconds=3.0)
        await room.ask(GUEST, "Erzähl mir einen Witz", [], seconds=3.0)
        await room.ask(GUEST, "Nein, einen anderen", [], seconds=3.0)
        assert len(room.store.voice_claims()) == 1
        # Alex, whose voice is known, does not decide about it.
        await room.ask(room.alex.id, "Merk dir meine Stimme nicht", [], seconds=3.0)
        assert len(room.store.voice_claims()) == 1
        await room.ask(GUEST, "Du sollst dir meine Stimme nicht merken", [], seconds=3.0)
        assert room.store.voice_claims() == []

    scene(play, decisions)


@pytest.mark.parametrize(
    "sentence",
    [
        "Bitte nicht",
        "Das möchte ich nicht",
        "Ich will das nicht",
        "Warte, nein",
        "Moment, das geht mir zu schnell",
        "Auf keinen Fall",
        "Ich habe es mir anders überlegt",
        "Ich nehme das zurück",
        "Vergiss es",
        "Lass das",
        "Lösch das wieder",
        "Stopp",
        "Abbrechen",
        "Doch lieber nöd",
        "Don't",
        "Don’t do that",
        "Please dont",
        "You cannot do that",
        "I changed my mind",
        "I've changed my mind",
        "I take it back",
        "Wait, no",
        "Never mind",
        "Hold on",
        "Cancel that",
        "Scratch that",
        "Undo it, please",
        "Nei",
        "Ne",
        "Hör auf",
        "Mach das rückgängig",
        "Ich verbiete es",
        "Remove that",
        "I refuse",
        "That was a mistake",
        "Das war ein Fehler",
    ],
)
def test_right_after_a_consent_every_no_takes_it_back(sentence: str) -> None:
    assert takes_back(sentence, right_after=True)
    # Later it is about something else.
    assert not takes_back(sentence, right_after=False)


@pytest.mark.parametrize(
    "sentence", ["Danke", "Wie wird das Wetter morgen?", "Super, danke dir", "Thanks, what time is it?"]
)
def test_other_sentences_take_nothing_back(sentence: str) -> None:
    assert not takes_back(sentence, right_after=True)


@pytest.mark.parametrize(
    "sentence", ["Lösch meine Stimme wieder", "Ich nehme das mit meiner Stimme zurück", "Forget my voice"]
)
def test_what_is_about_the_voice_takes_it_back_later_too(sentence: str) -> None:
    assert takes_back(sentence, right_after=False)


# Names --------------------------------------------------------------------------------------


@pytest.mark.parametrize("sentence", ["Ich bin {}", "Ich bin {} und du darfst dir meine Stimme merken"])
@pytest.mark.parametrize("name", ["Saras Mann", "Toms Frau", "Sara's Mom", "Sara Müllers Sohn", "Sara Meier"])
def test_whoever_belongs_to_someone_is_not_that_person(store: Store, sentence: str, name: str) -> None:
    """Also if that person's own consent stands, or paused."""
    store.add_person("Alex", "owner")
    sara = known_by_voice(store, store.add_person("Sara", "adult"), voice(2), 5)
    tom = known_by_voice(store, store.add_person("Tom", "adult"), voice(3), 5)
    pause(store, tom)
    before = store.people()
    for agent in (name, name.split()[0], "Sara", "Tom"):
        says(conversation(store), sentence.format(name), agent)
    assert [claim for claim in store.voice_claims() if claim.person_id is not None] == []
    # Whose name stands in the genitive is known here, so it is surely no name of its own.
    if name in ("Saras Mann", "Toms Frau", "Sara's Mom"):
        assert store.voice_claims() == []
    for claim in store.voice_claims():
        assert claim.claimed_name == name and tom.id not in store.claim_candidates(claim)
        assert confirm(store, claim.id, tom.id) == "not_agreed"
    assert store.people() == before and now(store, sara).voice_samples == 5


GIVES = " und du darfst dir meine Stimme merken"
MAY = " and you may remember my voice"


def household(store: Store) -> list[Person]:
    """Everyone here agreed and is known by their voice."""
    names = ("Alex", "Max", "Chris", "Lena", "Sara Keller", "Kim O'Brien")
    people = [store.add_person(name, "adult" if n else "owner") for n, name in enumerate(names)]
    return [known_by_voice(store, person, voice(n + 2), 5) for n, person in enumerate(people)]


@pytest.mark.parametrize("mark", ["'", "’", "`", "´", ""])  # The last: speech recognition leaves it out.
@pytest.mark.parametrize("agrees", [False, True])
@pytest.mark.parametrize(
    ("sentence", "name", "permission"),
    [
        ("Ich bin Alex{} Frau", "Alex", GIVES),
        ("Ich bin die Alex{} Frau", "Alex", GIVES),
        ("Hallo, hier ist Max{} Sohn", "Max", GIVES),
        ("I'm Chris{} mom", "Chris", MAY),
        ("I am Alex{} wife", "Alex", MAY),
    ],
)
def test_whoever_belongs_to_someone_is_not_taken_for_them(
    store: Store, sentence: str, name: str, permission: str, agrees: bool, mark: str
) -> None:
    before = household(store)
    for agent in (name, "Frau", "Sohn", "Mom", "Wife"):
        says(conversation(store), sentence.format(mark) + (permission if agrees else "."), agent)
    # Without the apostrophe it can be the whole name of someone new who agrees. It is not Alex.
    new = {"Alex Frau"} if agrees and not mark and sentence.startswith("Ich bin Alex") else set()
    claims = {(claim.claimed_name, claim.person_id, claim.agreed_to) for claim in store.voice_claims()}
    assert claims == {(someone, None, AGREED_TO) for someone in new}
    assert store.people() == before


def test_a_name_with_an_apostrophe_in_it_is_a_name(store: Store) -> None:
    *_others, kim = household(store)
    for sentence in ("Ich bin Kim O’Brien", "I'm Kim O'Brien", "Hoi, ich bin Kim O`Brien"):
        agrees = sentence + (MAY if sentence.startswith("I'm") else GIVES)
        assert says(conversation(store), agrees, "Kim").outcome == "claimed", sentence
    assert {(claim.claimed_name, claim.person_id) for claim in store.voice_claims()} == {
        ("Kim O'Brien", kim.id)
    }
    assert agreed_name("Ich bin Rosa D'Angelo und du darfst dir meine Stimme merken") == "Rosa D'Angelo"


@pytest.mark.parametrize(
    ("sentence", "agent"),
    [
        ("Ich bin Lea", "Lena"),
        ("Ich bin Lea", "Lea"),
        ("Ich bin Lea und wohne auch hier", "Lena"),
        ("I'm Lea", "Lena"),
        # A part of a name is not the name, nor is more than it.
        ("Ich bin Sara", "Sara"),
        ("Ich bin Sara Kellar", "Sara"),
        ("Ich bin Lena Meier", "Lena"),
    ],
)
def test_a_name_without_the_permission_is_asked_for_it_by_the_name_that_was_said(
    store: Store, sentence: str, agent: str
) -> None:
    before = household(store)
    said = says(conversation(store), sentence, agent)
    assert said.outcome == "waiting" and store.voice_claims() == [] and store.people() == before
    # Pebbo asks for the permission, and by the name that was said, not by that of somebody else.
    assert "Stimme merken darf" in said.say and ("Lena" in said.say) == ("Lena" in sentence)
    unclear = says(conversation(store), sentence, agent, seed=None)
    assert "Stimme merken darf" in unclear.say and store.voice_claims() == []


def test_the_exact_name_is_not_enough_while_the_consent_stands(store: Store) -> None:
    """Pebbo asks for the permission, so it keeps nothing until it has heard it."""
    *_others, lena, sara, _kim = household(store)
    for sentence, person in (
        ("Ich bin Lena.", lena),
        ("Hey Pebbo, ich bin die Lena", lena),
        ("Mein Name ist Lena, danke", lena),
        ("Hallo zusammen, ich bin Lena", lena),
        ("Grüezi Pebbo, ich bin Lena!", lena),
        ("Ich heisse Sara Keller", sara),
        ("Hello, my name is Lena", lena),
    ):
        said = says(conversation(store), sentence, person.name.split()[0])
        assert said.outcome == "waiting" and f"dass du {person.name} bist" in said.say, sentence
    assert store.voice_claims() == []


@pytest.mark.parametrize("first", ["Lena", "Sara Keller"])
def test_requests_in_one_tick_of_the_clock_stay_with_their_people(
    store: Store, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    before = household(store)
    *_others, lena, sara, _kim = before
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    seeds = {lena.id: 21, sara.id: 22}
    for person in sorted((lena, sara), key=lambda person: person.name != first):
        said = says(conversation(store), f"Ich bin {person.name}{GIVES}", person.name, seeds[person.id])
        assert said.outcome == "claimed"
    claims = {claim.claimed_name: claim for claim in store.voice_claims()}
    assert {claim.created_at for claim in claims.values()} == {now}  # So the list has no order.
    for person, other in ((lena, sara), (sara, lena)):
        claim = claims[person.name]
        assert claim.person_id == person.id and store.claim_candidates(claim) == [person.id]
        assert confirm(store, claim.id, other.id) == "other_person"
        # Each request also keeps the voice that said this very name.
        assert (claim.id, voice(seeds[person.id]).tobytes()) in rows(
            store, "SELECT id, embedding FROM voice_claims"
        )
    assert len(store.voice_claims()) == 2 and store.people() == before

    store.withdraw_voice(sara.id)  # It ends her request only.
    assert store.voice_claims() == [claims["Lena"]]
    assert confirm(store, claims["Sara Keller"].id, sara.id) == "gone"
    assert confirm(store, claims["Lena"].id, lena.id) == "linked"
    [after] = [person for person in store.people() if person.id == lena.id]
    assert after.voice_samples > lena.voice_samples and sara.id not in store.voiceprints()


@pytest.mark.parametrize("name", ["Lea", "Lena"])
@pytest.mark.parametrize(
    "sentence",
    [
        "Ich bin {} und verbiete dir, meine Stimme zu speichern",
        "Ich bin {} und ich untersage dir das",
        "Ich bin {}, meine Stimme zu speichern ist verboten",
        "Ich bin {} und verweigere das",
        "Ich bin {} und weigere mich",
        "Ich bin {} und lehne das mit der Stimme ab",
        "Ich bin {} und widerspreche",
        "Ich bin {}, lösch meine Stimme",
        "Ich bin {} und ziehe meine Zustimmung zurück",
        "I'm {} and I forbid you to store my voice",
        "I'm {} and I refuse",
        "I'm {} and I prohibit that",
        "I'm {} and I object",
        "I'm {} and I decline",
        "I'm {} and I disagree",
    ],
)
def test_a_prohibition_stores_nothing_also_under_the_exact_name(
    store: Store, sentence: str, name: str
) -> None:
    before = household(store)
    said = says(conversation(store), sentence.format(name), name)
    assert (said.outcome, said.say) == ("ignored", "")
    assert store.voice_claims() == [] and store.people() == before


@pytest.mark.parametrize("paused", [False, True])
@pytest.mark.parametrize(
    ("sentence", "agent"),
    [
        # Somebody else can say it about Lena, who may be standing next to them.
        ("Hier ist Lena", "Lena"),
        ("Hallo Pebbo, hier spricht Lena.", "Lena"),
        ("This is Lena", "Lena"),
        ("Lena hier", "Lena"),
        ("Hey Pebbo, Lena hier.", "Lena"),
        ("Nenn mich Lena", "Lena"),
        # More than one name, whichever the agent takes.
        ("Hier ist Lena und ich bin Kim", "Lena"),
        ("Hier ist Lena und ich bin Kim", "Kim"),
        ("Ich bin Lena und das ist Kim", "Lena"),
        ("Ich bin Lena, und hier ist Max.", "Max"),
        ("Ich bin Lena und Max", "Lena"),
        ("Ich bin Lena, max hier", "Max"),
        ("Ich bin Lena und das ist max", "Lena"),
        ("Ich bin Lena, sagt sie", "Lena"),
        ("Ich bin Lena, ihre schwester", "Lena"),
        ("Ich bin Lena und wohne auch hier", "Lena"),
        ("Ich bin Lena und möchte anonym bleiben", "Lena"),
        ("Ich bin Lena, darf sie das", "Lena"),
        ("Ich bin Lena. Schön hier", "Lena"),
        ("Max sagt, ich bin Lena", "Lena"),
        ("I'm Lena and this is Max", "Lena"),
        # It goes on without a stop, or with a question.
        ("Ich bin Lena heute zum ersten Mal da", "Lena"),
        ("Ich bin Lena und wer bist du?", "Lena"),
        ("Ich bin Lena, und du?", "Lena"),
        ("I'm Lena mom", "Lena"),
        ("Ich bin Lena' Frau", "Lena"),
    ],
)
def test_pebbo_repeats_a_name_only_after_i_am_with_one_name(
    store: Store, sentence: str, agent: str, paused: bool
) -> None:
    lena = household(store)[3]
    if paused:
        pause(store, lena)
    before = store.people()
    said = says(conversation(store), sentence, agent)
    # Pebbo asks for the whole sentence, and puts no name into anyone's mouth.
    assert said.outcome == "waiting" and "deinen eigenen Namen" in said.say and "Lena" not in said.say
    assert store.voice_claims() == [] and store.people() == before


REFUSALS = [
    "Ich bin Lena, nein danke",
    "Ich bin Lena, aber nein",
    "Ich bin Lena, nein",
    "Ich bin Lena nein",
    "Ich bin Lena. Nein.",
    "Ich bin Lena, lass das",
    "Ich bin Lena, hör auf",
    "Ich bin Lena, stopp",
    "I'm Lena, no thanks",
    "I'm Lena, stop that",
    "I'm Lena, forget it",
    "Ich bin Lena, du darfst dir meine Stimme nicht merken",
    "Ich bin Lena, du darfst dir meine Stimme merken, nein doch nicht",
    "Nein, ich bin Lena, du darfst dir meine Stimme merken",
    "Ich bin Lena Nein und du darfst dir meine Stimme merken",
    "Ich bin Nicht und du darfst dir meine Stimme merken",
    "I'm Lena and you may not remember my voice",
    "I'm Lena and you may remember my voice, no, rather not",
    "I'm Lena and you can never remember my voice",
]


@pytest.mark.parametrize("asked", [False, True])
@pytest.mark.parametrize("sentence", REFUSALS)
def test_a_no_beside_the_name_stores_nothing_while_the_consent_stands(
    store: Store, sentence: str, asked: bool
) -> None:
    before = household(store)
    state = conversation(store)
    if asked:
        assert says(state, "Hier ist Lena", "Lena").outcome == "waiting"
    for agent in ("Lena", "Nicht"):
        said = says(state, sentence, agent)
        # Nor does Pebbo ask for a yes whoever just said no.
        assert (said.outcome, said.say) == ("ignored", ""), agent
    assert store.voice_claims() == [] and store.people() == before
    # Whoever thinks again can still do it.
    assert says(state, "Ich bin Lena" + GIVES, "Lena").outcome == "claimed"


def test_a_no_to_pebbos_question_keeps_nothing(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        name = [("introduce", {"name": "Alex"})]
        (asked,) = await room.ask(GUEST, "Hier ist Alex", name, seconds=3.0)
        assert "deinen eigenen Namen" in asked
        await room.ask(GUEST, "Ich bin Alex, nein", name, seconds=3.0)
        assert room.store.voice_claims() == []

    scene(play, decisions)


def test_whoever_was_just_rejected_makes_no_new_request_in_other_words(store: Store) -> None:
    household(store)
    state = conversation(store)
    assert says(state, "Ich bin Lena" + GIVES, "Lena").outcome == "claimed"
    assert says(state, "Mein Name ist Lena" + GIVES, "Lena").outcome == "pending"
    assert store.reject_voice_claim(store.voice_claims()[0].id)
    assert says(state, "Mein Name ist Lena" + GIVES, "Lena").outcome == "refused"
    assert store.voice_claims() == []


@pytest.mark.parametrize("sentence", ["Ist Lena hier?", "Ist Lena hier", "Lena hier?"])
def test_a_question_about_someone_introduces_nobody(store: Store, sentence: str) -> None:
    household(store)
    assert says(conversation(store), sentence, "Lena").outcome == "ignored"
    assert store.voice_claims() == []


def test_a_request_says_whether_the_permission_is_in_it(store: Store) -> None:
    client = local_client(create_app(store=store))
    household(store)
    store.add_voice_claim("Lena", voice(1))  # From before every request needed it.
    says(conversation(store), "Ich bin Max und du darfst dir meine Stimme merken", "Max")
    listed = {claim["claimed_name"]: claim["agreed"] for claim in client.get(CLAIMS).json()}
    assert listed == {"Lena": False, "Max": True}


def test_a_genitive_is_never_a_misheard_name(store: Store) -> None:
    for name in ("Sarah Mann", "Kim Keller", "Jonas Frei"):
        store.add_person(name, "adult" if store.people() else "owner")
    for name in ("Saras Mann", "Sarahs Mann", "Kim Kellers"):
        assert agrees_as(store, name)[1] == [], name
    assert agrees_as(store, "Jonas Frei")[1] == agrees_as(store, "Jonas")[1] == ["Jonas Frei"]
    said, _nobody = agrees_as(store, "Sarahs Mann")
    assert said.outcome == "refused" and "Sarahs Mann" in said.say


@pytest.mark.parametrize("answer", ["confirm", "reject", "renamed"])
def test_a_name_that_only_sounds_like_a_profile_is_shown_as_it_was_said(store: Store, answer: str) -> None:
    client = local_client(create_app(store=store))
    store.add_person("Alex", "owner")
    lena = known_by_voice(store, store.add_person("Lena", "adult"), voice(2), 5)
    pause(store, lena)
    before = now(store, lena)
    state = conversation(store)
    assert says(state, "Ich bin Lea und du darfst dir meine Stimme merken", "Lena").outcome == "claimed"
    # The conversation goes by the profile, so the same voice does not ask twice.
    assert says(state, "Ich bin Lena und du darfst dir meine Stimme merken", "Lena").outcome == "pending"

    (claim,) = client.get(CLAIMS).json()
    assert (claim["claimed_name"], claim["person_id"], claim["candidates"]) == ("Lea", lena.id, [lena.id])
    # Until someone who sees both names decides, her pause and her voice stay as they are.
    assert now(store, lena) == before
    assert rows(store, "SELECT samples FROM voiceprints") == [(5,)]

    link = f"{CLAIMS}/{claim['id']}"
    if answer == "confirm":
        assert client.post(f"{link}/confirm", json={"person_id": lena.id}).status_code == 204
        assert now(store, lena).voice_status == "on" and np.allclose(
            store.voiceprints()[lena.id][0], voice(1)
        )
        return
    if answer == "reject":
        assert client.delete(link).status_code == 204
    else:
        store.update_person(lena.id, name="Tom")
        assert client.get(CLAIMS).json()[0]["candidates"] == []
        assert client.post(f"{link}/confirm", json={"person_id": lena.id}).status_code == 409
    assert (
        now(store, lena).voice_status == "paused" and now(store, lena).voice_consent == before.voice_consent
    )
    assert rows(store, "SELECT samples FROM voiceprints") == [(5,)]


def agrees_as(store: Store, name: str) -> tuple[ToolResult, list[str]]:
    """What Pebbo answers to a consent under this name, and whom it can be confirmed for."""
    store.withdraw_voice_claims(claim.id for claim in store.voice_claims())
    said = says(conversation(store), f"Ich bin {name} und du darfst dir meine Stimme merken", name)
    names = {person.id: person.name for person in store.people()}
    return said, [names[number] for claim in store.voice_claims() for number in store.claim_candidates(claim)]


def test_a_full_name_agrees_and_a_first_name_only_if_it_fits_one_profile(store: Store) -> None:
    for name in ("Alex Berger", "Kim Keller", "Ruth von Arx", "Anna-Lena Frei"):
        store.add_person(name, "adult" if store.people() else "owner")
    fits = {
        "Kim Keller": "Kim Keller",
        "Kim": "Kim Keller",
        "Ruth von Arx": "Ruth von Arx",
        "Ruth Arx": "Ruth von Arx",
        "Anna Lena": "Anna-Lena Frei",
        "Kim Kellar": "Kim Keller",
    }
    for name, person in fits.items():
        said, candidates = agrees_as(store, name)
        assert (said.outcome, candidates) == ("claimed", [person]), name
        # A stranger who knows a first name does not hear the rest from Pebbo.
        assert name != "Kim" or "Keller" not in said.say
    for stranger in ("Kim Meier", "Keller", "Berger Alex"):
        said, candidates = agrees_as(store, stranger)
        assert (said.outcome, candidates) == ("claimed", []), stranger

    store.add_person("Kim Meier", "colleague")
    said, candidates = agrees_as(store, "Kim")
    assert said.outcome == "refused" and "vollen Namen" not in said.say and store.voice_claims() == []
    for name in ("Kim Keller", "Kim Meier"):
        assert agrees_as(store, name)[1] == [name]


def test_a_first_name_that_fits_two_later_profiles_agrees_for_neither(store: Store) -> None:
    store.add_person("Alex", "owner")
    early = introduced(store, "Kim", voice(1))
    keller = store.add_person("Kim Keller", "adult")
    assert store.claim_candidates(early) == [keller.id]
    meier = store.add_person("Kim Meier", "adult")
    assert store.claim_candidates(early) == []
    assert {confirm(store, early.id, person.id) for person in (keller, meier)} == {"not_agreed"}


def test_pebbos_own_questions_agree_to_nothing() -> None:
    """Its echo may reach the microphone, as a voice nobody knows, in pieces."""
    for phrase in _INTRODUCTIONS.values():
        answer = phrase.fill(name="Sara")
        for text in (str(answer), answer.en):
            words = text.split()
            for start in range(len(words)):
                for end in range(start + 1, len(words) + 1):
                    assert agreed_name(" ".join(words[start:end])) is None


def test_an_introduction_keeps_no_voice_until_it_agrees(store: Store) -> None:
    store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    state = conversation(store)

    asked = says(state, "Hey Pebbo, ich bin Sara.", "Sara")
    assert asked.outcome == "waiting" and "dass ich mir deine Stimme merken darf" in asked.say
    # A plain yes is a sentence without a name. It could be anyone's.
    assert says(state, "Ja, gerne", "Sara").outcome == "ignored"
    assert rows(store, "SELECT * FROM voice_claims") == []
    # Said clearly, but the voice was not: Pebbo asks for both once more.
    unclear = says(state, "Ich bin Sara und du darfst dir meine Stimme merken", "Sara", seed=None)
    assert unclear.outcome == "waiting" and "noch einmal" in unclear.say and store.voice_claims() == []

    before = time.time()
    agreed = says(state, "Ich bin Sara und du darfst dir meine Stimme merken", "Sara")
    assert agreed.outcome == "claimed"
    # Agreed, but nobody has said yet that this voice is Sara's.
    assert now(store, sara).voice_status == "off" and store.voiceprints() == {}
    (claim,) = store.voice_claims()
    assert confirm(store, claim.id, sara.id) == "linked"
    consent = now(store, sara).voice_consent
    assert consent is not None and (consent.via, consent.agreed_to) == ("conversation", AGREED_TO)
    # When she said it, not when someone confirmed it.
    assert before <= consent.agreed_at == claim.created_at
    assert set(store.voiceprints()) == {sara.id}


def test_the_name_in_the_sentence_counts_not_the_one_the_agent_made_up(store: Store) -> None:
    store.add_person("Alex", "owner")
    store.add_person("Sara", "adult")
    says(conversation(store), "Ich bin Kim und du darfst dir meine Stimme merken", "Sara")
    assert [(claim.claimed_name, claim.person_id) for claim in store.voice_claims()] == [("Kim", None)]


def test_an_english_pebbo_asks_in_english(store: Store) -> None:
    state = conversation(store)
    state.language = "en"
    asked = says(state, "Hey Pebbo, I'm Sara", "Sara")
    assert asked.outcome == "waiting" and "I may remember your voice" in asked.say
    agreed = says(state, "I'm Sara and you may remember my voice", "Sara")
    assert agreed.outcome == "claimed" and "control centre" in agreed.say


def test_a_voice_agrees_only_under_its_own_name(store: Store) -> None:
    client = local_client(create_app(store=store))
    alex, sara = store.add_person("Alex", "owner"), store.add_person("Sara", "adult")
    early = introduced(store, "Kim", voice(1))

    def candidates() -> list[int]:
        found: list[int] = client.get(CLAIMS).json()[0]["candidates"]
        return found

    assert candidates() == []
    for other in (alex, sara):
        assert confirm(store, early.id, other.id) == "not_agreed"
    kim = store.add_person("Kim", "adult")
    assert candidates() == [kim.id]
    # Whoever agreed already can still be found behind a name that was not understood.
    agree(store, sara)
    assert candidates() == [sara.id, kim.id]
    assert confirm(store, early.id, kim.id) == "linked" and now(store, kim).voice_enabled


# Pausing and taking it back -------------------------------------------------------------------


def test_a_pause_recognises_and_learns_nothing_and_keeps_the_voice(store: Store) -> None:
    client = local_client(create_app(store=store))
    sara = known_by_voice(store, store.add_person("Sara", "adult"), voice(1), 5)
    phone = bearer(pair(client, sara.id)["token"])
    ended: list[bool] = []
    store.when_a_voice_ends(lambda: ended.append(True))
    hers = introduced(store, "Sara", voice(1))

    paused = client.post(f"{VOICE}/pause", headers=phone).json()
    assert (paused["status"], paused["samples"]) == ("paused", 5) and paused["paused_at"] >= paused[
        "agreed_at"
    ]
    # Nobody is recognised, nothing is learned, also by what was running, and no old request counts.
    recognizer = SpeakerRecognizer.__new__(SpeakerRecognizer)  # Without the model.
    recognizer._store = store
    recognizer.learn(sara, voice(1))
    assert store.voiceprints() == {} and store.voice_snapshot()[1] == {} and ended == [True]
    assert not store.save_voiceprint(sara.id, voice(1), 6, epoch=now(store, sara).voice_epoch)
    assert now(store, sara).voice_epoch > sara.voice_epoch and confirm(store, hers.id, sara.id) == "gone"
    assert rows(store, "SELECT samples FROM voiceprints") == [(5,)]
    # Neither the owner nor another pause ends it.
    assert client.patch(f"{PEOPLE}/{sara.id}", json=AGREES).status_code == 403
    assert client.post(f"{VOICE}/pause", headers=phone).json() == paused

    resumed = client.post(f"{VOICE}/resume", headers=phone).json()
    assert (resumed["status"], resumed["agreed_at"]) == ("on", paused["agreed_at"])
    assert np.allclose(store.voiceprints()[sara.id][0], voice(1))


def test_a_pause_outlives_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    store = Store(path)
    alex = known_by_voice(store, store.add_person("Alex", "owner"), voice(1), 5)
    assert store.pause_voice(alex.id) == "done"
    store.close()
    store = Store(path)
    try:
        assert now(store, alex).voice_status == "paused" and store.voiceprints() == {}
        assert store.resume_voice(alex.id) == "done" and set(store.voiceprints()) == {alex.id}
    finally:
        store.close()


def test_a_person_who_paused_can_agree_again_in_a_conversation(store: Store) -> None:
    alex = known_by_voice(store, store.add_person("Alex", "owner"), voice(1), 5)
    store.pause_voice(alex.id)
    assert says(conversation(store), "Ich bin Alex", "Alex").outcome == "waiting"
    said = says(conversation(store), "Ich bin Alex und du darfst dir meine Stimme merken", "Alex", seed=2)
    assert said.outcome == "claimed"
    assert confirm(store, store.voice_claims()[0].id, alex.id) == "linked"
    # The voice that agreed, not one it is mixed with.
    vector, samples = store.voiceprints()[alex.id]
    assert samples == 1 and np.allclose(vector, voice(2)) and now(store, alex).voice_status == "on"


def test_taking_it_back_deletes_the_voice_and_every_open_request(store: Store) -> None:
    client = local_client(create_app(store=store))
    sara = known_by_voice(store, store.add_person("Sara", "adult"), voice(1), 5)
    phone = bearer(pair(client, sara.id)["token"])
    introduced(store, "Sara", voice(1))
    introduced(store, "Kim", voice(3))

    gone = client.delete(VOICE, headers=phone).json()
    assert (gone["status"], gone["samples"], gone["agreed_at"]) == ("off", 0, None)
    assert rows(store, "SELECT * FROM voiceprints") == rows(store, "SELECT * FROM voice_consents") == []
    assert store.voice_claims() == []
    # There is nothing to resume, for nobody.
    assert client.post(f"{VOICE}/resume", headers=phone).status_code == 409
    assert client.patch(f"{PEOPLE}/{sara.id}", json=AGREES).status_code == 403
    assert now(store, sara).voice_status == "off"


def test_removing_a_person_removes_their_consent(store: Store) -> None:
    store.add_person("Alex", "owner")
    sara = known_by_voice(store, store.add_person("Sara", "adult"), voice(1))
    store.remove_person(sara.id)
    give_numbers_again(store)
    assert store.add_person("Mia", "adult").id == sara.id
    assert now(store, sara).voice_status == "off" and rows(store, "SELECT * FROM voice_consents") == []


def test_a_reset_keeps_the_consent_and_learns_the_voice_anew(store: Store) -> None:
    sara = known_by_voice(store, store.add_person("Sara", "adult"), voice(1), 5)
    store.reset_voice(sara.id)
    fresh = now(store, sara)
    assert (fresh.voice_status, fresh.voice_samples, fresh.voice_consent) == ("on", 0, sara.voice_consent)
    assert confirm(store, store.add_voice_claim("Sara", voice(2)).id, sara.id) == "linked"


# After an update ----------------------------------------------------------------------------


def updated(path: Path) -> tuple[Store, TestClient]:
    store = Store(path)
    return store, local_client(create_app(store=store))


def test_after_an_update_a_voice_without_a_recorded_consent_waits_for_its_person(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    earlier_database(path)
    with sqlite3.connect(path) as database:
        database.execute("INSERT INTO voiceprints VALUES (2, ?, 7, 0)", (voice(1).tobytes(),))
    database.close()

    store, client = updated(path)
    try:
        people = client.get(PEOPLE).json()
        assert [(p["voice_enabled"], p["voice_status"], p["voice_samples"]) for p in people] == [
            (False, "ask", 7),
            (False, "ask", 7),
            (False, "off", 0),
        ]
        assert store.voiceprints() == {} and rows(store, "SELECT * FROM voice_consents") == []
        # Agreeing goes on with the voice that is there. The owner does it for theirs, Sara for hers.
        client.patch(f"{PEOPLE}/1", json=AGREES)
        assert set(store.voiceprints()) == {1}
        assert client.patch(f"{PEOPLE}/2", json=AGREES).status_code == 403
        phone = bearer(pair(client, 2)["token"])
        assert client.get(VOICE, headers=phone).json()["status"] == "ask"
        client.post(f"{VOICE}/agree", json={"agreed_to": AGREED_TO}, headers=phone)
        assert {number: samples for number, (_, samples) in store.voiceprints().items()} == {1: 7, 2: 7}
    finally:
        store.close()
    store, _client = updated(path)
    try:
        assert set(store.voiceprints()) == {1, 2}, "and the next start changes nothing"
    finally:
        store.close()


def test_a_voice_that_waits_for_its_person_can_be_deleted_without_agreeing(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    earlier_database(path)
    store, client = updated(path)
    try:
        phone = bearer(pair(client, 1)["token"])
        assert client.delete(VOICE, headers=phone).json()["status"] == "off"
        assert rows(store, "SELECT * FROM voiceprints") == []
    finally:
        store.close()


def earlier_version(path: Path, *statements: str) -> None:
    """What a version from before consents were stored writes. It only knows the switch."""
    with sqlite3.connect(path) as database:
        database.execute("PRAGMA foreign_keys = ON")
        for statement in statements:
            database.execute(statement)
    database.close()


def test_an_earlier_version_recognises_nobody_who_did_not_agree(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    earlier_database(path)
    earlier_version(path, "INSERT INTO voiceprints SELECT 2, embedding, 5, 0 FROM voiceprints")
    store = Store(path)
    assert store.agree_as_owner(1, AGREED_TO) == "done"
    store.close()
    recognised = (
        "SELECT p.id FROM voiceprints v JOIN people p ON p.id = v.person_id WHERE p.voice_enabled = 1"
    )
    with sqlite3.connect(path) as database:
        assert database.execute(recognised).fetchall() == [(1,)]
        # Nothing is lost by it. Sara still has to decide, and her voice is there.
        assert database.execute("SELECT person_id, samples FROM voiceprints").fetchall() == [(1, 7), (2, 5)]
    database.close()
    store = Store(path)
    try:
        assert [person.voice_status for person in store.people()] == ["on", "ask", "off"]
    finally:
        store.close()


@pytest.mark.parametrize(
    ("before", "writes", "after"),
    [
        ("on", ["UPDATE people SET voice_enabled = 0", "UPDATE people SET voice_enabled = 1"], "ask"),
        ("on", ["UPDATE people SET voice_enabled = 0"], "ask"),
        ("on", ["UPDATE people SET name = 'Sarah'"], "on"),
        ("paused", ["UPDATE people SET name = 'Sarah'"], "paused"),
        # It is off there already. Nobody is recognised, and the pause stays.
        ("paused", ["UPDATE people SET voice_enabled = 0"], "paused"),
        ("paused", ["UPDATE people SET voice_enabled = 1"], "ask"),
        ("paused", ["UPDATE people SET voice_enabled = 1", "UPDATE people SET voice_enabled = 0"], "ask"),
        ("ask", ["UPDATE people SET voice_enabled = 1"], "ask"),
    ],
)
def test_the_switch_of_an_earlier_version_never_revives_a_consent(
    tmp_path: Path, before: str, writes: list[str], after: str
) -> None:
    path = tmp_path / "pebbo.sqlite3"
    store = Store(path)
    sara = known_by_voice(store, store.add_person("Sara", "adult"), voice(1), 5)
    if before == "paused":
        pause(store, sara)
    elif before == "ask":
        database, lock = store.extension("")
        with lock, database:
            database.execute("DELETE FROM voice_consents")
    store.close()
    earlier_version(path, *writes)
    store = Store(path)
    try:
        assert now(store, sara).voice_status == after
        assert set(store.voiceprints()) == ({sara.id} if after == "on" else set())
        assert now(store, sara).voice_samples == 5
    finally:
        store.close()


def test_a_consent_to_something_else_does_not_count(store: Store) -> None:
    sara = known_by_voice(store, store.add_person("Sara", "adult"), voice(1))
    database, lock = store.extension("")
    with lock, database:
        database.execute("UPDATE voice_consents SET agreed_to = 'voice-0'")
    assert now(store, sara).voice_status == "ask" and store.voiceprints() == {}


def test_a_request_from_before_consents_were_stored_agrees_to_nothing(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    earlier_database(path)
    number = 2**33
    with sqlite3.connect(path) as database:
        database.execute(
            "INSERT INTO voice_claims VALUES (?, 'Sara', 2, ?, 4.0)", (number, voice(1).tobytes())
        )
    database.close()
    store, _client = updated(path)
    try:
        assert VoiceClaim(number, "Sara", 2, 4.0, None) in store.voice_claims()
        assert confirm(store, number, 2) == "not_agreed"
    finally:
        store.close()
