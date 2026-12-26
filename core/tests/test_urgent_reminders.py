"""Urgent requests through paired chat and the spoken conversation, with synthetic models."""

import asyncio
from datetime import datetime
from pathlib import Path

import pytest
from bodies import pair_body, token_of
from test_delivery import Phones, settings
from test_floor import Play
from test_phones import FakeModel
from test_reminder_time import Household
from test_turns_on_stage import play
from voice_stage import Stage

from pebbo import clock
from pebbo.delivery import delivery_for
from pebbo.phones import token_hash
from pebbo.store import Reminder, hash_of_token
from pebbo.tools import builtin_tools
from pebbo.tools.registry import ToolContext
from pebbo.voice.honesty import HonestSpeech

__all__ = ["play", "settings"]
pytestmark = pytest.mark.usefixtures("only_stand_in_models")

REQUEST = "Erinnere mich dringend in zwei Minuten an Tee."
ARGS = {"text": "Tee", "in_minutes": 2, "urgent": True}


def test_paired_chat_reads_back_urgency_once_and_quiet_hours_still_protect_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = FakeModel(monkeypatch)
    house = Household(tmp_path, monkeypatch, "2027-01-13T22:15+01:00")
    home = house.home
    api = Phones(home)
    _, phone = api.pair(home.sara)
    _, other = api.pair(home.alex)
    for _ in range(2):
        model.answers.append("[happy] Gut.")
        model.actions.append([("set_reminder", ARGS)])
        reply = api.wifi.post("/api/app/chat", json={"text": REQUEST}, headers=phone)
        assert reply.status_code == 200
        (confirmation,) = reply.json()["actions"]
        assert all(word in confirmation for word in ("Tee", "22:17", "dringend"))
    (reminder,) = home.store.reminders()
    assert home.delivery.book.urgent() == {reminder.id}
    home.hear(home.desk(), home.sara)
    home.remind(home.sara, "Paket", after=120)
    home.remind(home.alex, "Kaffee", after=120, urgent=True)
    house.time.advance(120)
    assert api.notifications(other) == []  # At home, with no evidence of being near a speaker.
    assert sorted(home.run()) == [("queued", "not_near"), ("queued", "quiet_hours"), ("spoken", None)]
    assert len(home.said) == 1 and "Tee" in home.said[0][1]
    assert home.outbox(home.sara) == ["Paket"] and home.outbox(home.alex) == ["Kaffee"]
    house.time.advance(60)
    assert home.run() == [("queued", "unacknowledged")]
    assert [n["text"] for n in api.notifications(other)] == ["Kaffee"]
    assert api.acknowledge(other, [reminder.id]) == 204
    assert [(n["text"], n["spoken"], n["urgent"]) for n in api.notifications(phone)] == [
        ("Tee", True, True),
        ("Paket", False, False),
    ]
    assert api.acknowledge(phone, [reminder.id]) == 204
    assert home.outbox(home.sara) == ["Paket"]


def test_spoken_urgency_is_read_back_also_on_a_repeat(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        for _ in range(2):
            before = len(stage.played)
            stage.does(("set_reminder", ARGS))
            await stage.say(stage.sara.id, "Hey Pebbo, " + REQUEST)
            await stage.silence()
            (reminder,) = stage.store.reminders()
            assert delivery_for(stage.store).book.urgent() == {reminder.id}
            said = " ".join(stage.played[before:])
            due = datetime.fromtimestamp(reminder.due_at, clock.timezone()).strftime("%H:%M")
            assert all(word in said for word in ("Tee", "dringend", due))

    play(scene)


@pytest.mark.parametrize("origin", ["phone", "voice", "body"])
def test_withdrawal_during_the_duplicate_check_leaves_neither_reminder_nor_urgency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, origin: str
) -> None:
    home = Household(tmp_path, monkeypatch, "2027-01-13T22:15+01:00").home
    store = home.store
    phone, headers = Phones(home).pair(home.sara)
    token = token_hash(headers["Authorization"].removeprefix("Bearer "))
    context = ToolContext(store, home.sara, utterance=REQUEST, origin="voice")
    if origin == "phone":
        context = ToolContext(store, home.sara, utterance=REQUEST, origin=f"phone:{phone}", pairing=token)
    if origin == "body":
        device = pair_body(store)
        context = ToolContext(
            store, home.sara, utterance=REQUEST, origin="voice", pairing=hash_of_token(token_of(device))
        )
    read = store.reminders

    def revoke(person_id: int) -> list[Reminder]:
        found = read(person_id)
        if origin == "phone":
            assert store.remove_phone(phone)
        elif origin == "body":
            assert store.remove_device(device.id)
        else:
            store.reset_voice(person_id)
        return found

    monkeypatch.setattr(store, "reminders", revoke)
    result = asyncio.run(builtin_tools().call("set_reminder", ARGS, context))
    assert (result.outcome, result.say) == ("revoked", "")
    assert read() == [] and home.delivery.book.urgent() == set()


@pytest.mark.parametrize(
    "words",
    [
        "Erinnere mich an Tee.",
        "Erinnere mich an den dringenden Brief.",
        "Kannst du mich bitte nicht dringend an Tee erinnern?",
        "Bitte setz keine dringende Erinnerung für Tee.",
        "Please don't set an urgent reminder about tea.",
        "Remind me about the urgent letter.",
        "Erinnere mich dringend an Tee, aber bitte ohne Vorrang.",
        "Dringend: Bitte nicht an Tee erinnern.",
        "Erinnere mich dringend an Tee, doch nicht so dringend.",
        "Set an urgent reminder about tea, but not during quiet hours.",
        "Nicht dringend, erinnere mich an Tee.",
        "Remind me to buy tea, it is not urgent.",
        "Erinnere mich dringend an Tee, aber nicht in der Ruhezeit.",
        "Urgent, remind me about tea. Actually, not urgent.",
        "Erinnere mich dringend an Tee, nein doch normal.",
        "Erinnere mich dringend an Tee, lieber eine normale Erinnerung.",
        "Stell mir eine dringende Erinnerung für Tee, doch nicht.",
        "Stell bitte keine dringende Erinnerung für Tee.",
        "Remind me urgently, no don't.",
        "Remind me urgently about tea no don’t",
        "Set an urgent reminder for tea, actually make it a normal one.",
        "Stell eine Erinnerung für den dringenden Brief.",
    ],
)
def test_a_model_alone_cannot_override_quiet_hours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, words: str
) -> None:
    home = Household(tmp_path, monkeypatch, "2027-01-13T22:15+01:00").home
    context = ToolContext(home.store, home.sara, utterance=words, origin="voice")
    result = asyncio.run(builtin_tools().call("set_reminder", ARGS, context))
    assert "dringend" not in result.say and not home.delivery.book.urgent()
    # The model took it for urgent, so its answer may say so. The tool says what was saved.
    assert result.outcome == "planned" and "ohne Vorrang" in result.say


@pytest.mark.parametrize(
    "words",
    [
        "Dringend: In zwei Minuten an Tee erinnern.",
        "Hey Pebbo, bitte dringend an Tee erinnern!",
        "Pebbo, erinner mich bitte dringend an Tee.",
        "Kannst du mich dringend an Tee erinnern?",
        "Hallo Pebbo, kannst du mich bitte dringend an Tee erinnern?",
        "Setz eine dringende Erinnerung für Tee.",
        "Bitte setze mir eine dringende Erinnerung für Tee.",
        "Hey Pebbo, bitte erinnere mich dringend ans Giessen.",
        "Grüss dich, Pebbo, erinnere mich äusserst dringend an Tee.",
        "Grüß dich, Pebbo, erinnere mich äußerst dringend an Tee.",
        "Set an urgent reminder for tea.",
        "Hey Pebbo, please remind me urgently about tea.",
        "Could you please set an urgent reminder about tea?",
        "Please, urgently remind me about tea.",
        "Stell eine dringende Erinnerung für Tee.",
        "Stelle mir bitte eine dringende Erinnerung für Tee.",
        "Mach mir eine dringende Erinnerung für Tee.",
        "Erstelle eine dringende Erinnerung für Tee.",
        "Stell mir bitte dringend eine Erinnerung für Tee.",
        "Hey Pebbo, leg mir eine dringende Erinnerung für Tee an.",
        "Trag bitte eine dringende Erinnerung für Tee ein.",
        "Kannst du mir eine dringende Erinnerung für Tee stellen?",
        "Ich brauche eine dringende Erinnerung für Tee.",
        "Create an urgent reminder for tea.",
        "Make me an urgent reminder for tea.",
        "Can you please add an urgent reminder for tea?",
        "I need an urgent reminder for tea.",
    ],
)
def test_ordinary_ways_to_ask_for_priority_still_need_the_tool_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, words: str
) -> None:
    home = Household(tmp_path, monkeypatch, "2027-01-13T22:15+01:00").home
    registry = builtin_tools()
    for person, flag in [(home.sara, True), (home.alex, False)]:
        context = ToolContext(home.store, person, utterance=words, origin="voice")
        result = asyncio.run(registry.call("set_reminder", {**ARGS, "urgent": flag}, context))
        (reminder,) = home.store.reminders(person.id)
        assert (reminder.id in home.delivery.book.urgent()) == flag
        assert ("dringend" in result.say) == flag
        assert "ohne Vorrang" not in result.say


CLAIMS = [
    "Als dringend eingetragen.",
    "I've marked your reminder as urgent.",
    "Ich habe dir eine dringende Erinnerung für Tee eingetragen.",
    "Your urgent reminder has been set.",
]


@pytest.mark.parametrize("claim", CLAIMS)
def test_chat_does_not_promise_priority_the_tool_did_not_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, claim: str
) -> None:
    model = FakeModel(monkeypatch)
    home = Household(tmp_path, monkeypatch, "2027-01-13T22:15+01:00").home
    api = Phones(home)
    _, phone = api.pair(home.sara)
    model.answers.append(f"[happy] {claim} Der Tee ist grün.")
    model.actions.append([("set_reminder", ARGS)])
    reply = api.wifi.post("/api/app/chat", json={"text": "Erinnere mich an Tee."}, headers=phone)
    assert reply.status_code == 200
    assert not home.delivery.book.urgent() and "Tee" in reply.json()["actions"][0]
    assert reply.json()["answer"] == "Der Tee ist grün."


@pytest.mark.parametrize("claim", CLAIMS)
def test_voice_does_not_promise_priority_the_tool_did_not_set(play: Play, claim: str) -> None:
    async def scene(stage: Stage) -> None:
        stage.answer = claim
        stage.does(("set_reminder", ARGS))
        await stage.say(stage.sara.id, "Hey Pebbo, erinnere mich an Tee.")
        await stage.silence()
        assert not delivery_for(stage.store).book.urgent()
        assert "Tee" in " ".join(stage.played)
        assert claim not in " ".join(stage.played)

    play(scene)


def test_priority_claims_do_not_survive_the_turn_or_hide_questions() -> None:
    speech = HonestSpeech()
    actual = "Als dringend eingetragen, auch für die Ruhezeit."
    speech.allow(actual)
    assert speech.speak(actual) == actual
    speech.allow_claims(True)
    for claim in [
        actual,
        "Marked as urgent.",
        "Die Erinnerung ist jetzt dringend.",
        "Die Erinnerung für Tee ist dringend.",
        "Die Erinnerung ist mit Vorrang gespeichert.",
        "Deine dringende Erinnerung für Tee um 18:30 ist gestellt.",
        "Eine dringende Erinnerung habe ich dir gemacht.",
        "Ich stelle dir eine dringende Erinnerung für Tee.",
        "Ich erinnere dich dringend an Tee.",
        "Urgent reminder set.",
        "Your urgent reminder is set.",
        "Your urgent reminder for tea at six is all set.",
        "I'll create an urgent reminder for tea.",
        "I've created an urgent reminder for you.",
        "I'll remind you urgently about tea.",
        "The reminder about tea is now urgent.",
    ]:
        assert not speech.speak(claim), claim
    for other in [
        "Ist das als dringend eingetragen?",
        "Das ist nicht als dringend eingetragen.",
        "Was it marked as urgent?",
        "It's not marked as urgent.",
        "Der Brief ist dringend.",
        "Ich habe keine dringende Erinnerung für Tee eingetragen.",
        "Ist deine dringende Erinnerung schon eingetragen?",
        "Eine dringende Erinnerung kann auch nachts gesetzt werden.",
        "Die Erinnerung ist ohne Vorrang gespeichert.",
        "Ich erinnere dich an den dringenden Brief.",
        "Your urgent reminder has not been set.",
        "Is your urgent reminder set?",
    ]:
        assert speech.speak(other) == other


def test_an_urgent_repeat_cannot_upgrade_an_ordinary_reminder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = Household(tmp_path, monkeypatch, "2027-01-13T22:15+01:00").home
    home.remind(home.sara, "Tee", after=120)
    context = ToolContext(home.store, home.sara, utterance="Urgent, remind me about tea.", origin="voice")
    result = asyncio.run(builtin_tools().call("set_reminder", ARGS, context))
    assert result.outcome == "known" and "ohne Vorrang" in result.say
    assert len(home.store.reminders()) == 1 and not home.delivery.book.urgent()
