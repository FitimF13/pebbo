"""Cancelling a reminder must identify one pending task of the person who asked."""

import asyncio
from collections.abc import Iterator
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fake_ollama import Kind, fake_ollama, tool_calls, verdict, words

from pebbo import clock
from pebbo.chat import ChatModel, NotPaired, TextChat
from pebbo.store import Store
from pebbo.tools import builtin_tools
from pebbo.tools.registry import GUEST_UNKNOWN, VOICE_UNSURE, Consent, ToolContext, ToolResult
from pebbo.voice.assistant import ActionAgent
from pebbo.voice.session import ConversationState

pytestmark = pytest.mark.usefixtures("only_stand_in_models")


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Store]:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    monkeypatch.setattr(clock, "now", lambda: datetime(2027, 1, 12, 9, tzinfo=clock.timezone()))
    with closing(Store(tmp_path / "home.db")) as home:
        yield home


def due(day: int, hour: int = 8) -> float:
    return clock.now().replace(day=day, hour=hour).timestamp()


def cancel(context: ToolContext, **arguments: Any) -> ToolResult:
    return asyncio.run(builtin_tools().call("cancel_reminder", arguments, context))


def test_no_fallback_to_the_only_task_or_another_person(store: Store, tmp_path: Path) -> None:
    alex = store.add_person("Alex", "owner")
    mia = store.add_person("Mia", "adult")
    own = store.add_reminder(alex.id, "Paket abholen", due(13))
    other = store.add_reminder(mia.id, "Zahnarzt privat", due(14))
    for arguments in (
        {},
        {"what": ""},
        {"what": "  "},
        {"what": None},
        {"what": ["Paket"]},
        {"what": "Zahnarzt"},
        {"what": "Brief abholen"},
        {"what": "Pak"},
        {"what": "Paket", "day": "2027-01-14"},
        {"what": "Paket", "time": "08:01"},
        {"what": "Paket", "day": "2027-01-13T08:00"},
        {"what": "Paket", "time": ""},
        {"what": "Paket", "day": None},
        {"what": "Paket", "id": other.id},
    ):
        result = cancel(ToolContext(store, alex), **arguments)
        assert not result.ok and result.say and not result.data
        assert "privat" not in result.say and "Paket" not in result.say
    assert cancel(ToolContext(store, None), what="Paket").say == GUEST_UNKNOWN
    assert cancel(ToolContext(store, None, unsure=True), what="Paket").say == VOICE_UNSURE
    assert cancel(ToolContext(store, alex, unsure=True), what="Paket").say == VOICE_UNSURE
    with closing(Store(tmp_path / "home.db")) as reopened:
        assert reopened.reminders() == [own, other]


def test_only_one_complete_phrase_and_local_minute_may_match(store: Store) -> None:
    alex = store.add_person("Alex", "adult")
    morning = store.add_reminder(alex.id, "Brief abholen", due(13, 0))
    evening = store.add_reminder(alex.id, "Brief abschicken", due(13, 18))
    later = store.add_reminder(alex.id, "Brief abholen", due(14, 0))
    context = ToolContext(store, alex)
    for args in ({"day": "2027-01-13"}, {"time": "00:00"}, {}):
        result = cancel(context, what="Brief", **args)
        assert not result.ok and result.outcome == "ambiguous" and "Uhrzeit" in result.say
        assert store.reminders() == [morning, evening, later]
    assert not cancel(context, what="Brief abschicken", day="2027-01-14", time="18:00").ok
    assert cancel(context, what="Brief", day="2027-01-13", time="00:00").ok
    assert cancel(context, what="  BRIEF   abschicken ").ok
    assert store.reminders() == [later]


def test_the_day_alone_cannot_choose_between_two_hours(store: Store) -> None:
    alex = store.add_person("Alex", "adult")
    morning = store.add_reminder(alex.id, "Parcel", due(13))
    evening = store.add_reminder(alex.id, "Parcel", due(13, 18))
    context = ToolContext(store, alex)
    assert cancel(context, what="Parcel", day="2027-01-13").outcome == "ambiguous"
    assert store.reminders() == [morning, evening]
    assert cancel(context, what="Parcel", day="2027-01-13", time="18:00").ok
    assert store.reminders() == [morning]


def test_both_occurrences_of_the_same_local_minute_stay_open(store: Store) -> None:
    alex = store.add_person("Alex", "adult")
    both = [
        store.add_reminder(alex.id, "Tea", datetime.fromisoformat(f"2027-10-31T02:15+0{hour}:00").timestamp())
        for hour in (2, 1)
    ]
    result = cancel(ToolContext(store, alex), what="Tea", day="2027-10-31", time="02:15")
    assert result.outcome == "ambiguous" and store.reminders() == both


def test_no_success_if_the_update_did_not_change_a_row(store: Store) -> None:
    alex = store.add_person("Alex", "adult")
    task = store.add_reminder(alex.id, "Parcel", due(13))
    store.extension(
        "CREATE TRIGGER no_change BEFORE UPDATE OF status ON reminders BEGIN SELECT RAISE(IGNORE); END;"
    )
    result = cancel(ToolContext(store, alex), what="Parcel")
    assert not result.ok and result.outcome == "changed" and not result.data
    assert store.reminders() == [task]


@pytest.mark.parametrize("change", ["delivered", "duplicate", "replaced", "revoked", "voice off"])
def test_the_original_choice_must_still_stand(store: Store, change: str) -> None:
    alex = store.add_person("Alex", "adult")
    task = store.add_reminder(alex.id, "Parcel", due(13))
    pending = store.reminders(alex.id)
    allowed = True

    async def consent(_plan: str) -> Consent:
        nonlocal allowed
        if change == "delivered":
            store.mark_delivered(task.id)
        elif change == "duplicate":
            store.add_reminder(alex.id, task.text, due(14))
        elif change == "replaced":
            store.remove_person(alex.id)
            mia = store.add_person("Mia", "adult")
            replacement = store.add_reminder(mia.id, task.text, due(14))
            assert (mia.id, replacement.id) == (alex.id, task.id)
        elif change == "revoked":
            allowed = False
        else:
            store.update_person(alex.id, voice_enabled=False)
        return "given"

    context = ToolContext(
        store, alex, origin="voice", consent=consent, pending_reminders=pending, allowed=lambda: allowed
    )
    result = cancel(context, what="Parcel")
    assert not result.ok and result.outcome == ("revoked" if change == "revoked" else "changed")
    assert all(r.status != "cancelled" for r in store.reminders(pending_only=False))


def test_a_replacement_while_the_agent_decides_is_not_its_target(store: Store) -> None:
    alex = store.add_person("Alex", "adult")
    task = store.add_reminder(alex.id, "Parcel", due(13))

    def brain(kind: Kind, _body: dict[str, Any]) -> dict[str, Any]:
        if kind == "consent":
            return verdict("bitte")
        store.mark_delivered(task.id)
        store.add_reminder(alex.id, "Parcel", due(14))
        return tool_calls(("cancel_reminder", {"what": "Parcel"}))

    with fake_ollama(brain) as model:
        state = ConversationState(store, recognizer=None, person=alex)
        agent = ActionAgent(state, f"{model.url}/v1", "test")
        message = {"role": "user", "content": "Cancel my parcel reminder."}
        [(_, result)] = asyncio.run(agent.act(alex, [message]))
        assert not result.ok and result.outcome == "changed"
        assert [r.due_at for r in store.reminders()] == [due(14)]


def test_unpairing_during_consent_stops_the_chat_and_the_cancellation(store: Store) -> None:
    alex = store.add_person("Alex", "adult")
    task = store.add_reminder(alex.id, "Parcel", due(13))
    store.create_phone_pairing(alex.id, "code", expires_at=100, now=1)
    phone = store.redeem_phone_pairing("code", "Test", "pairing", 3, now=2)
    assert phone is not None

    def brain(kind: Kind, _body: dict[str, Any]) -> dict[str, Any]:
        if kind == "consent":
            store.remove_phone(phone.id)
            return verdict("bitte")
        if kind == "decide":
            return tool_calls(("cancel_reminder", {"what": "Parcel"}))
        return words("Cancelled.")

    with fake_ollama(brain) as model:
        chat = TextChat(store, lambda: ChatModel(f"{model.url}/v1", "test", "test"))
        with pytest.raises(NotPaired):
            asyncio.run(chat.reply(phone.id, alex, "Cancel my parcel reminder.", "pairing"))
    assert store.reminders() == [task]
    # Even a caller that missed the revocation cannot write under the old pairing.
    stale = ToolContext(store, alex, origin=f"phone:{phone.id}", pairing="pairing")
    assert not cancel(stale, what="Parcel").ok and store.reminders() == [task]


@pytest.mark.parametrize(
    ("task", "first", "second"),
    [
        ("Paket", "Sag die Erinnerung ans Paket ab.", "Sag die für das Paket am 14. Januar ab."),
        ("Parcel", "Cancel my parcel reminder.", "Cancel the parcel reminder for January 14."),
    ],
)
def test_chat_asks_then_cancels_the_named_day_only(
    store: Store, tmp_path: Path, task: str, first: str, second: str
) -> None:
    mia = store.add_person("Mia", "adult")
    alex = store.add_person("Alex", "adult")
    earlier = store.add_reminder(mia.id, task, due(13))
    chosen = store.add_reminder(mia.id, task, due(14))
    other = store.add_reminder(alex.id, task, due(14))
    store.create_phone_pairing(mia.id, "code", expires_at=100, now=1)
    phone = store.redeem_phone_pairing("code", "Test", "pairing", 3, now=2)
    assert phone is not None

    def brain(kind: Kind, body: dict[str, Any]) -> dict[str, Any]:
        if kind == "decide":
            args = {"what": task}
            if second in body["messages"][-1]["content"]:
                args["day"] = "2027-01-14"
            return tool_calls(("cancel_reminder", args))
        if kind == "consent":
            return verdict("bitte")
        return words("Cancelled.")

    with fake_ollama(brain) as model:
        chat = TextChat(store, lambda: ChatModel(f"{model.url}/v1", "test", "test"))
        ask = asyncio.run(chat.reply(phone.id, mia, first, "pairing"))
        assert "Welche Erinnerung" in ask.answer and "Cancelled" not in ask.answer and not ask.actions
        assert store.reminders(mia.id) == [earlier, chosen]
        done = asyncio.run(chat.reply(phone.id, mia, second, "pairing"))
        assert done.answer == f"Erinnerung gelöscht: {task}."
        assert "2027-01-14" in model.asked("consent")[-1]["messages"][-1]["content"]
    with closing(Store(tmp_path / "home.db")) as reopened:
        assert reopened.reminders() == [earlier, other]
        cancelled = reopened.reminder_by_id(chosen.id)
        assert cancelled is not None and cancelled.status == "cancelled"


@pytest.mark.parametrize("question", ["Wann ist die Erinnerung an Tee?", "When is the tea reminder?"])
def test_voice_decision_alone_cannot_cancel(store: Store, question: str) -> None:
    alex = store.add_person("Alex", "adult")
    task = store.add_reminder(alex.id, "Tee", due(13))

    def brain(kind: Kind, _body: dict[str, Any]) -> dict[str, Any]:
        if kind == "consent":
            return verdict("frage")
        return tool_calls(("cancel_reminder", {"what": "Tee"}))

    with fake_ollama(brain) as model:
        state = ConversationState(store, recognizer=None, person=alex)
        agent = ActionAgent(state, f"{model.url}/v1", "test")
        [(_, result)] = asyncio.run(agent.act(alex, [{"role": "user", "content": question}]))
        assert not result.ok and result.outcome == "unwanted"
        assert store.reminders() == [task]
