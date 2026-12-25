"""Cancelling a reminder must identify one pending task of the person who asked."""

import asyncio
from collections.abc import Iterator
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fake_ollama import Kind, fake_ollama, tool_calls, verdict, words
from voice_stage import Stage

from pebbo import clock
from pebbo.chat import ChatModel, NotPaired, TextChat
from pebbo.devices import gateway
from pebbo.store import Phone, Store
from pebbo.tools import builtin_tools
from pebbo.tools.registry import (
    GUEST_UNKNOWN,
    TOOL_CHANGED,
    VOICE_UNSURE,
    Consent,
    ToolContext,
    ToolResult,
)
from pebbo.voice.assistant import ActionAgent
from pebbo.voice.honesty import HonestSpeech
from pebbo.voice.session import ConversationState

pytestmark = pytest.mark.usefixtures("only_stand_in_models")


@pytest.fixture(autouse=True)
def local_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    monkeypatch.setattr(clock, "now", lambda: datetime(2027, 1, 12, 9, tzinfo=clock.timezone()))


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with closing(Store(tmp_path / "home.db")) as home:
        yield home


def due(day: int, hour: int = 8) -> float:
    return clock.now().replace(day=day, hour=hour).timestamp()


def cancel(context: ToolContext, **arguments: Any) -> ToolResult:
    return asyncio.run(builtin_tools().call("cancel_reminder", arguments, context))


def pair(store: Store, person_id: int) -> Phone:
    store.create_phone_pairing(person_id, "code", expires_at=100, now=1)
    phone = store.redeem_phone_pairing("code", "Test", "pairing", 3, now=2)
    assert phone is not None
    return phone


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


@pytest.mark.parametrize(
    ("what", "list_task", "other"),
    [("Milch", "Milch, Eier und Brot kaufen", "Milch abholen"), ("milk", "Buy (milk)", "Milk run")],
)
def test_punctuation_does_not_hide_a_second_match(
    store: Store, what: str, list_task: str, other: str
) -> None:
    alex = store.add_person("Alex", "adult")
    first = store.add_reminder(alex.id, list_task, due(13))
    second = store.add_reminder(alex.id, other, due(14))
    context = ToolContext(store, alex)
    assert cancel(context, what=what).outcome == "ambiguous"
    assert store.reminders() == [first, second]
    assert cancel(context, what=what, day="2027-01-13").ok
    assert store.reminders() == [second]


def test_no_task_from_fillers_alone(store: Store) -> None:
    alex = store.add_person("Alex", "adult")
    first = store.add_reminder(alex.id, "Brot und Milch kaufen", due(13))
    second = store.add_reminder(alex.id, "Pick up the parcel", due(14))
    for what in ("und", "the", "!!!", "___"):
        assert not cancel(ToolContext(store, alex), what=what).ok
    assert store.reminders() == [first, second]
    assert cancel(ToolContext(store, alex), what="Brot und Milch").ok
    assert cancel(ToolContext(store, alex), what="the parcel").ok


def test_both_occurrences_of_the_same_local_minute_stay_open(store: Store) -> None:
    alex = store.add_person("Alex", "adult")
    both = [
        store.add_reminder(alex.id, "Tea", datetime.fromisoformat(f"2027-10-31T02:15+0{hour}:00").timestamp())
        for hour in (2, 1)
    ]
    result = cancel(ToolContext(store, alex), what="Tea", day="2027-10-31", time="02:15")
    assert result.outcome == "ambiguous" and store.reminders() == both


@pytest.mark.parametrize(
    "trigger",
    [
        "BEFORE UPDATE OF status ON reminders BEGIN SELECT RAISE(IGNORE); END",
        "AFTER UPDATE OF status ON reminders WHEN NEW.status = 'cancelled' "
        "BEGIN UPDATE reminders SET status = 'pending' WHERE id = NEW.id; END",
    ],
)
def test_no_success_if_the_update_did_not_change_a_row(store: Store, trigger: str) -> None:
    alex = store.add_person("Alex", "adult")
    task = store.add_reminder(alex.id, "Parcel", due(13))
    store.extension("CREATE TRIGGER no_change " + trigger)
    result = cancel(ToolContext(store, alex), what="Parcel")
    assert not result.ok and result.outcome == "changed" and not result.data
    assert store.reminders() == [task]


@pytest.mark.parametrize(
    "change", ["delivered", "duplicate", "replaced", "revoked", "voice off", "voice deleted"]
)
def test_the_original_choice_must_still_stand(store: Store, change: str) -> None:
    alex = store.add_person("Alex", "adult")
    task = store.add_reminder(alex.id, "Parcel", due(13))
    allowed = True

    async def consent(_plan: str) -> Consent:
        nonlocal allowed
        if change == "delivered":
            store.mark_delivered(task.id)
            store.add_reminder(alex.id, task.text, task.due_at)
        elif change == "duplicate":
            store.add_reminder(alex.id, task.text, due(14))
        elif change == "replaced":
            store.remove_person(alex.id)
            mia = store.add_person("Mia", "adult")
            replacement = store.add_reminder(mia.id, task.text, due(14))
            assert (mia.id, replacement.id) == (alex.id, task.id)
        elif change == "revoked":
            allowed = False
        elif change == "voice off":
            store.update_person(alex.id, voice_enabled=False)
        else:
            store.reset_voice(alex.id)
        return "given"

    context = ToolContext(store, alex, origin="voice", consent=consent, allowed=lambda: allowed)
    result = cancel(context, what="Parcel")
    assert not result.ok and result.outcome == (
        "changed" if change in ("delivered", "duplicate") else "revoked"
    )
    assert all(r.status != "cancelled" for r in store.reminders(pending_only=False))


def test_phone_requires_its_own_live_pairing_even_without_a_chat_callback(store: Store) -> None:
    alex = store.add_person("Alex", "adult")
    task = store.add_reminder(alex.id, "Parcel", due(13))
    phone = pair(store, alex.id)
    state = ConversationState(store, recognizer=None, by_phone=True)
    for origin, pairing in [("", ""), ("phone", ""), (f"phone:{phone.id}", ""), ("phone:99", "pairing")]:
        context = ToolContext(store, alex, state, origin=origin, pairing=pairing)
        assert not cancel(context, what="Parcel").ok
        assert store.reminders() == [task]
    store.update_person(alex.id, voice_enabled=False)
    context = ToolContext(store, alex, state, origin=f"phone:{phone.id}", pairing="pairing")
    assert cancel(context, what="Parcel").ok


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
    phone = pair(store, alex.id)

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


def test_chat_binds_the_choice_before_it_waits_for_anything(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    alex = store.add_person("Alex", "adult")
    task = store.add_reminder(alex.id, "Parcel", due(13))
    phone = pair(store, alex.id)

    async def replaced(*_: Any) -> list[str]:
        """Reading the context takes a moment, in which the reminder is delivered and planned again."""
        if store.reminders() == [task]:
            store.mark_delivered(task.id)
            store.add_reminder(alex.id, "Parcel", due(14))
        return []

    def brain(kind: Kind, _body: dict[str, Any]) -> dict[str, Any]:
        if kind == "decide":
            return tool_calls(("cancel_reminder", {"what": "Parcel"}))
        return verdict("bitte") if kind == "consent" else words("Cancelled.")

    monkeypatch.setattr(ActionAgent, "source_context", replaced)
    with fake_ollama(brain) as model:
        chat = TextChat(store, lambda: ChatModel(f"{model.url}/v1", "test", "test"))
        reply = asyncio.run(chat.reply(phone.id, alex, "Cancel my parcel reminder.", "pairing"))
    assert reply.answer == TOOL_CHANGED and not reply.actions
    assert [r.due_at for r in store.reminders()] == [due(14)]


def test_a_call_without_its_selection_cancels_nothing(store: Store) -> None:
    """An approval would run the tool later and directly, with the words alone."""
    alex = store.add_person("Alex", "adult")
    task = store.add_reminder(alex.id, "Parcel", due(13))
    tool = builtin_tools().get("cancel_reminder")
    assert tool is not None
    context = ToolContext(store, alex, origin="approval:1", requester=alex)

    async def approved() -> ToolResult:
        return await tool.run(context, {"what": "Parcel"})

    result = asyncio.run(approved())
    assert not result.ok and result.say == tool.not_approvable and store.reminders() == [task]


@pytest.mark.parametrize("moment", ["never", "decide", "consent"])
def test_a_removed_body_cancels_nothing(monkeypatch: pytest.MonkeyPatch, moment: str) -> None:
    """The real voice pipeline, with the right to act that a body's session hands down."""

    async def scene() -> None:
        stage = Stage(model, wake=False)
        stage.store.request_pairing("02:00:00:00:00:01", "client-1", "box", "000001", 1e12)
        body = gateway.pair(stage.store, "000001")
        assert body is not None
        stage.allowed = lambda: stage.store.is_paired(body)
        async with stage.running(monkeypatch):
            task = stage.store.add_reminder(stage.sara.id, "Tee", due(13))
            stage.does(("cancel_reminder", {"what": "Tee"}), consent="bitte")
            kind: Kind = "consent" if moment == "consent" else "decide"
            go_on = stage.hold(kind)
            await stage.say(stage.sara.id, "Sag die Erinnerung an Tee ab.")
            await stage.while_thinking(kind)
            if moment != "never":
                assert stage.store.remove_device(body.id)
            go_on.set()
            await stage.silence()
            said = " ".join(stage.played)
            if moment == "never":
                assert not stage.store.reminders() and "Erinnerung gelöscht: Tee, morgen um 08:00." in said
            else:
                assert stage.store.reminders() == [task] and "gelöscht" not in said

    with fake_ollama(lambda _kind, _body: {}) as model:
        asyncio.run(scene())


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
    phone = pair(store, mia.id)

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
        assert done.actions == [f"Erinnerung gelöscht: {task}, übermorgen um 08:00."] and not done.answer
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


@pytest.mark.parametrize(
    ("claim", "answer"),
    [("Die Erinnerung ist abgesagt.", "Sie ist morgen fällig."), ("Cancelled.", "It is due tomorrow.")],
)
def test_a_silent_tool_leaves_the_answer_but_no_false_success(store: Store, claim: str, answer: str) -> None:
    alex = store.add_person("Alex", "adult")
    task = store.add_reminder(alex.id, "Parcel", due(13))
    phone = pair(store, alex.id)

    def brain(kind: Kind, _body: dict[str, Any]) -> dict[str, Any]:
        if kind == "decide":
            return tool_calls(("cancel_reminder", {"what": "Parcel"}))
        if kind == "consent":
            return verdict("frage")
        return words(f"{claim} {answer}")

    with fake_ollama(brain) as model:
        chat = TextChat(store, lambda: ChatModel(f"{model.url}/v1", "test", "test"))
        reply = asyncio.run(chat.reply(phone.id, alex, "When is my parcel reminder?", "pairing"))
        assert reply.answer == answer and not reply.actions
    assert store.reminders() == [task]


@pytest.mark.parametrize(
    ("claim", "request_text"),
    [
        ("Die Erinnerung ist abgesagt.", "Sag die Erinnerung an Tee ab."),
        ("Cancelled.", "Cancel my tea reminder."),
    ],
)
def test_voice_only_speaks_the_actual_result(
    monkeypatch: pytest.MonkeyPatch, claim: str, request_text: str
) -> None:
    async def scene() -> None:
        async with Stage(model, wake=False).running(monkeypatch) as stage:
            first = stage.store.add_reminder(stage.sara.id, "Tee", due(13))
            second = stage.store.add_reminder(stage.sara.id, "Tee", due(20))
            stage.answer = claim
            stage.does(("cancel_reminder", {"what": "Tee"}), consent="bitte")
            await stage.say(stage.sara.id, request_text)
            await stage.silence()
            assert stage.store.reminders() == [first, second]
            assert "Welche Erinnerung" in " ".join(stage.played) and claim not in stage.played
            stage.played.clear()
            selector = {"what": "Tee", "day": "2027-01-20"}
            stage.does(("cancel_reminder", selector), consent="bitte")
            await stage.say(stage.sara.id, "Sag die Erinnerung für Tee am zwanzigsten Januar ab.")
            await stage.silence()
            assert stage.store.reminders() == [first]
            assert stage.played == ["Erinnerung gelöscht: Tee, am Mittwoch, 20. Januar um 08:00."]

    with fake_ollama(lambda _kind, _body: {}) as model:
        asyncio.run(scene())


def test_cancellation_claims_and_ordinary_conversation() -> None:
    speech = HonestSpeech()
    for claim in (
        "Die Erinnerung ist abgesagt.",
        "Kein Problem, die Erinnerung an Tee ist abgesagt.",
        "Ich habe die Erinnerung an Tee abgesagt.",
        "Abgesagt!",
        "Erinnerung gelöscht: Tee.",
        "Erinnerung gelöscht: Tee, am Mittwoch, 20. Januar um 08:00.",
        "Canceled.",
        "Cancelled!",
        "I've cancelled your reminder.",
        "Your tea reminder has been deleted.",
        "The reminder is now cancelled.",
        "The reminder for tomorrow has been cancelled.",
        # Pebbo has no source for such news, and in the answer to a request to cancel something they
        # sound like a confirmation. A missing sentence does less harm than a false one (decision 136).
        "Das Konzert ist abgesagt.",
        "Ich habe das Konzert abgesagt.",
        "The train was cancelled.",
    ):
        assert not speech.speak(claim) and not speech.filter(claim), claim
    assert speech.speak("Die Erinnerung ist,")
    assert not speech.speak("wie gewünscht, abgesagt.")
    for answer in (
        "Ich habe gehört, dass du abgesagt hast.",
        "Ist deine Erinnerung abgesagt?",
        "Die Erinnerung ist nicht abgesagt.",
        "Is your reminder cancelled?",
        "I haven't cancelled your reminder.",
        "The reminder has not been cancelled.",
        "Cancelled flights are frustrating.",
    ):
        assert speech.speak(answer) == speech.filter(answer) == answer


@pytest.mark.parametrize(
    ("moment", "when"),
    [
        ("2027-01-12T08:00", "heute um 08:00"),  # Due already, but not said yet.
        ("2027-01-12T18:30", "heute um 18:30"),
        ("2027-01-13T08:00", "morgen um 08:00"),
        ("2027-01-20T08:00", "am Mittwoch, 20. Januar um 08:00"),
        ("2028-01-10T08:00", "am Montag, 10. Januar 2028 um 08:00"),
        ("2027-10-31T02:30:00+01:00", "am Sonntag, 31. Oktober um 02:30 nach der Zeitumstellung"),
    ],
)
def test_the_confirmation_names_the_day_and_time(store: Store, moment: str, when: str) -> None:
    mia = store.add_person("Mia", "adult")
    at = datetime.fromisoformat(moment)
    store.add_reminder(mia.id, "Tee", (at if at.tzinfo else at.replace(tzinfo=clock.timezone())).timestamp())
    context = ToolContext(store, mia)
    assert cancel(context, what="Tee").say == f"Erinnerung gelöscht: Tee, {when}."
    assert store.reminders() == []


@pytest.mark.parametrize(
    "done",
    [
        "Erinnerung gelöscht: Tee, morgen um 08:00.",
        "Erinnerung gelöscht: Tee, am Mittwoch, 20. Januar um 08:00.",
        "Termin gelöscht: Tee, morgen um 09:00.",
    ],
)
def test_a_real_confirmation_cannot_authorise_a_later_guess(done: str) -> None:
    speech = HonestSpeech()
    both = f"Ich erinnere dich morgen um 08:00: Brot. {done}"
    # Reminders that are still to be read out, whatever their tasks are about.
    waiting = [
        "Das Konzert ist abgesagt: Karten zurückgeben.",
        f"Sara, ich soll dich erinnern: {done}",
        f"Sara, du hattest eine Erinnerung für heute um 08:00: {done}",
    ]
    for text in (done, both, *waiting):
        speech.allow(text)
    assert speech.speak(done) == done and speech.speak(both) == both
    speech.allow_claims(False)
    assert not speech.speak(both)
    assert [speech.speak(text) for text in waiting] == waiting

    alone = HonestSpeech()
    alone.allow(done)
    alone.allow_claims(False)
    assert not alone.speak(done) and not alone.filter(done)
