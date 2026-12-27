"""A person or their voice is removed while Pebbo talks with them (decision 160).

The database gives the numbers of removed people away again. Whoever gets one must inherit
nothing: no sentence, no open question, no running action and no summary. All people and
voices are synthetic, and the models are stand-ins.
"""

import asyncio
import socket
import ssl
import threading
from collections.abc import Callable, Coroutine, Iterator
from datetime import datetime
from itertools import permutations
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import numpy as np
import pytest
from clients import local_client
from consents import known_by_voice
from number_reuse import give_numbers_again
from pipecat.frames.frames import (
    Frame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSSpeakFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection
from test_approvals import give_phone, pairing_of
from test_fact_corrections import beside, changed
from test_reminder_time import LORD_HOWE, Household
from test_routine_chat import TEACH, YES, light
from test_routine_voice import VoiceRoom, play
from test_turn_speakers import (
    ANSWERED,
    COFFEE,
    LIGHT,
    REMEMBER,
    SAID,
    TENNIS,
    Actions,
    Decisions,
    Room,
    decisions,
    scene,
)
from withdrawals import WAYS, end

from pebbo import local_http
from pebbo.app import create_app
from pebbo.people.speaker import SpeakerRecognizer
from pebbo.routines.storage import Routine, routine_book
from pebbo.routines.structure import RoutineRequest, llm_structurer
from pebbo.routines.tools import NOTHING_OPEN
from pebbo.store import QUOTED_SUMMARY, Memory, Person, Reminder, Store
from pebbo.tools import builtin_tools
from pebbo.tools.memory import SAME_TOPIC, similarity
from pebbo.tools.registry import (
    GUEST_UNKNOWN,
    VOICE_UNSURE,
    ContextSource,
    Tool,
    ToolContext,
    ToolRegistry,
    ToolResult,
)
from pebbo.voice import assistant, sentences, summary
from pebbo.voice.assistant import FROM_BEFORE, WHERE_TO_LOOK
from pebbo.voice.summary import keep_summary
from pebbo.voice_consent import AGREED_TO

__all__ = ["decisions", "play"]  # Fixtures.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")


def everything(room: Room) -> str:
    """All that both models got for the last turn."""
    assert room.decisions is not None
    sent = [str(m["content"]) for m in room.sent[-1].get_messages() if isinstance(m, dict)]
    return " ".join([*sent, *room.decisions.seen[-1], *room.decisions.told[-1][1]])


@pytest.mark.parametrize("how", WAYS)
def test_the_next_turn_knows_nothing_of_whoever_had_the_number(decisions: Decisions, how: str) -> None:
    async def talk(room: Room) -> None:
        await room.ask(room.alex.id, SAID, [], answer=ANSWERED)
        now = end(room.store, room.alex, how)
        # The voice that has the number now, or a voice nobody has.
        if how == "replaced" and now is not None:
            room.voices.enrol(room.store, now)
        who = room.alex.id if how == "replaced" else 9
        said = await room.ask(who, TENNIS, [("switch_light", {})], seconds=4.0)
        assert room.conversation() == [TENNIS] and decisions.seen[-1] == [TENNIS]
        assert not any(word in everything(room) for word in ("Quarzlibelle", "Zimtkolibri", "Alex"))
        assert SAID not in str(room.context.get_messages()), "it is gone, not only hidden"
        assert decisions.told[-1][0] == ("Mia" if how == "replaced" else "Gast")
        assert said == (["Das Licht ist an."] if how == "replaced" else [GUEST_UNKNOWN])
        room.end()
        if now is not None:
            assert room.quotes(now) == ([f"Mia sagte: «{TENNIS}»"] if how == "replaced" else [])

    room = scene(talk, decisions)
    assert not any("Quarzlibelle" in memory.text for memory in room.store.all_memories())


@pytest.mark.parametrize("how", WAYS)
def test_nothing_in_the_conversation_stays_tied_to_the_number(how: str) -> None:
    async def talk(room: Room) -> None:
        await room.turn(room.alex.id, COFFEE)
        state = room.state
        assert state.history_owner == room.alex.id and state.surely(room.alex.id)
        question = state.routines
        end(room.store, room.alex, how)
        state.drop_ended()
        assert state.history_owner is None and state.history_person() is None
        assert state.person is None and state.people_in_conversation == set()
        assert not state.surely(room.alex.id) and state.routines is not question
        assert [voice.own_person_id for turn in state.turns for voice in turn.voices] == [None]

    scene(talk)


@pytest.mark.parametrize("how", WAYS)
def test_a_conversation_that_ends_afterwards_is_summarised_for_nobody(how: str) -> None:
    async def talk(room: Room) -> None:
        await room.turn(room.alex.id, COFFEE)
        end(room.store, room.alex, how)
        room.end()

    assert scene(talk).store.all_memories() == []


def test_a_summary_being_written_does_not_reach_the_next_person(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(":memory:")
    store.add_person("Sara", "owner")
    alex = store.add_person("Alex", "adult")

    def summarize(*_conversation: Any) -> str:
        end(store, alex, "replaced")
        return "Alex sagte: «…»"

    monkeypatch.setattr(summary, "summarize", summarize)
    keep_summary(store, alex, [])
    assert store.all_memories() == []


@pytest.mark.parametrize("switch", [True, False])
def test_the_owner_of_the_history_changes_just_as_the_summary_is_handed_over(
    monkeypatch: pytest.MonkeyPatch, switch: bool
) -> None:
    async def talk(room: Room) -> None:
        await room.turn(room.alex.id, TENNIS)
        await room.personal.wait_for_decisions()
        person = room.store.person
        replaced = False

        def read(person_id: int) -> Person | None:
            nonlocal replaced
            if person_id == room.alex.id and not replaced:
                replaced = True
                end(room.store, room.alex, "replaced")
            return person(person_id)

        monkeypatch.setattr(room.store, "person", read)
        if switch:
            await room.turn(room.sara.id, COFFEE)
        room.end()
        assert replaced and room.quotes(room.alex) == []
        if switch:
            assert room.quotes(room.sara) == [f"Sara sagte: «{COFFEE}»"]

    scene(talk)


@pytest.mark.parametrize("when", ["in the turn", "at the end", "after saving"])
def test_an_old_conversation_cannot_withdraw_or_prune_the_next_persons_quotes(
    monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    store = Store(":memory:")
    alex = store.add_person("Alex", "adult")
    add = store.add_memory
    quotes: list[Memory] = []

    def replace() -> None:
        mia = end(store, alex, "replaced")
        assert mia is not None
        for n in range(21):  # More than the twenty quotes kept when a conversation ends.
            quotes.append(add(mia.id, "summary", f"Mia sagte: «Satz {n}.»", source=QUOTED_SUMMARY))

    def save(*args: Any, **kwargs: Any) -> Memory:
        saved = add(*args, **kwargs)
        replace()
        return saved

    if when == "after saving":
        monkeypatch.setattr(store, "add_memory", save)
        keep_summary(store, alex, [{"role": "user", "content": TENNIS, "confirmed": True}])
    else:
        replace()
        if when == "in the turn":
            summary.withdraw_if_asked(store, alex, "Vergiss das")
        else:
            keep_summary(store, alex, [{"role": "user", "content": "Vergiss das"}])
    assert store.memories(alex.id, source=QUOTED_SUMMARY) == quotes[::-1]


def test_removing_someone_else_changes_nothing_for_the_person_who_speaks(decisions: Decisions) -> None:
    async def talk(room: Room) -> None:
        await room.ask(room.alex.id, TENNIS, [])
        await room.ask(room.sara.id, COFFEE, [])
        question = room.state.routines
        end(room.store, room.alex, "replaced")
        assert await room.ask(room.sara.id, "Mach das Licht an", [("switch_light", {})]) == [
            "Das Licht ist an."
        ]
        assert room.conversation() == [COFFEE, "Schön!", "Mach das Licht an"]
        assert room.state.routines is question
        room.end()

    room = scene(talk, decisions)
    assert any(COFFEE in quote for quote in room.quotes(room.sara))


@pytest.mark.parametrize("how", WAYS)
def test_a_voice_being_identified_while_its_person_is_removed_is_nobodys(
    decisions: Decisions, how: str
) -> None:
    async def talk(room: Room) -> None:
        running = room.hold(room.alex.id)
        await room.speak(room.alex.id, 4.0)
        await asyncio.sleep(0)  # The identification has begun, with the voices of that moment.
        end(room.store, room.alex, how)
        await room.finish(running)
        assert room.state.person is None and room.state.people_in_conversation == set()
        decisions.next = [("switch_light", {})]
        room.write(SAID)
        await room.handle()
        assert await room.acted() == [VOICE_UNSURE]
        assert decisions.told[-1] == ("Gast", [])
        room.end()

    room = scene(talk, decisions)
    assert room.switched == [] and room.quotes(room.alex) == []


@pytest.mark.parametrize("how", WAYS)
def test_a_late_identification_does_not_quote_the_next_person(how: str) -> None:
    async def talk(room: Room) -> None:
        running = room.hold(room.alex.id)
        await room.turn(room.alex.id, COFFEE)  # Handled before the voice is known.
        end(room.store, room.alex, how)
        await room.finish(running)
        # Whoever has the number now speaks as well.
        await room.turn(room.alex.id, "Danke Pebbo")
        room.end()

    assert not any("Kaffee" in memory.text for memory in scene(talk).store.all_memories())


@pytest.mark.parametrize("queued", [False, True])
def test_a_voice_replaced_before_identification_starts_cannot_authorise_old_audio(
    decisions: Decisions, queued: bool
) -> None:
    async def talk(room: Room) -> None:
        await room.start_speaking()
        await room.audio(room.alex.id, 2.0)
        if queued:
            await room.stop_speaking()  # Recognition is queued but has not run yet.
        end(room.store, room.alex, "replaced")
        if not queued:
            await room.stop_speaking()
        await room.state.settled()
        decisions.next = [("switch_light", {})]
        room.write(SAID)
        await room.handle()
        await room.acted()
        assert decisions.told[-1] == ("Gast", []) and room.switched == []
        assert room.voices.learned == []
        room.end()
        assert room.quotes(room.alex) == []

    scene(talk, decisions)


@pytest.mark.parametrize("how", WAYS)
def test_removing_the_person_while_pebbo_decides_stops_the_action(decisions: Decisions, how: str) -> None:
    async def talk(room: Room) -> None:
        deciding = decisions.hold()
        decisions.next = [*REMEMBER, ("switch_light", {})]
        await room.speak(room.alex.id)
        room.write("Merk dir, ich trinke gern Pfefferminztee, und mach das Licht an")
        await room.handle()
        end(room.store, room.alex, how)
        deciding.set()
        assert await room.acted() == [], "there is nobody left to tell"

    room = scene(talk, decisions)
    assert room.switched == [] and room.facts(room.alex) == []


@pytest.mark.parametrize("how", WAYS)
def test_removing_the_person_during_the_second_look_stops_the_action(
    decisions: Decisions, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    async def talk(room: Room) -> None:
        looks: list[str] = []

        def look_again(*asked: Any, **_options: Any) -> str:
            looks.append(asked[-1])
            end(room.store, room.alex, how)
            return "given"

        monkeypatch.setattr("pebbo.voice.assistant.check_consent", look_again)
        assert await room.ask(room.alex.id, "Mach das Licht an", [("switch_light", {})]) == []
        assert len(looks) == 1

    assert scene(talk, decisions).switched == []


def test_removing_the_person_while_the_context_is_put_together(decisions: Decisions) -> None:
    async def talk(room: Room) -> None:
        async def devices(_context: ToolContext) -> str:
            end(room.store, room.alex, "replaced")
            room.store.add_memory(room.alex.id, "fact", "Mag Nelkenfalter")
            return LIGHT

        await room.ask(room.alex.id, SAID, [], answer=ANSWERED)
        # Removed when the devices are read for the answer. The action agent reads them later.
        room.personal._agent._registry.add_context(ContextSource("home", devices))
        assert await room.ask(room.alex.id, "Was weisst du?", [("switch_light", {})]) == []
        assert room.conversation() == ["Was weisst du?"]
        told = room.told()
        assert not any(word in told for word in ("Nelkenfalter", "Mia", "Alex", LIGHT))

    assert scene(talk, decisions).switched == []


@pytest.mark.parametrize("when", ["devices", "dispatch"])
def test_the_decision_model_gets_nothing_if_preparation_outlasts_the_voice(
    decisions: Decisions, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    async def talk(room: Room) -> None:
        async def devices(_context: ToolContext) -> str:
            if when == "devices":
                room.store.reset_voice(room.alex.id)
            return LIGHT

        agent = room.personal._agent
        schemas = agent._registry.schemas

        def tools(*language: str) -> list[dict[str, Any]]:
            if when == "dispatch":
                room.store.reset_voice(room.alex.id)
            return schemas(*language)

        monkeypatch.setattr(agent._registry, "schemas", tools)
        agent._registry.add_context(ContextSource("home", devices))
        room.store.add_memory(room.alex.id, "fact", "Mag Nelkenfalter")
        assert await agent.act(room.alex, [{"role": "user", "content": SAID}]) == []
        assert room.store.voice_epoch(room.alex.id) != room.alex.voice_epoch
        assert decisions.told == []

    scene(talk, decisions)


@pytest.mark.parametrize("revoked", [True, False])
def test_a_routine_uses_only_the_original_words_if_still_allowed_after_devices_load(revoked: bool) -> None:
    room = Room()
    sent: list[RoutineRequest] = []

    async def devices(_context: ToolContext) -> str:
        if revoked:
            room.store.reset_voice(room.sara.id)
        return LIGHT

    async def structure(request: RoutineRequest, _schema: dict[str, Any]) -> None:
        sent.append(request)

    registry = builtin_tools(structure)
    registry.add_context(ContextSource("home", devices))
    room.state.last_utterance = "Mach jeden Morgen Licht"
    context = ToolContext(
        room.store,
        room.sara,
        room.state,
        origin="voice",
        allowed=lambda: room.state.still(room.sara) is not None,
    )
    room.state.last_utterance = TENNIS
    result = asyncio.run(registry.call("teach_routine", {"text": "Jeden Morgen Licht"}, context))
    assert context.stands() is not revoked and not result.ok
    assert [request.said for request in sent] == ([] if revoked else ["Mach jeden Morgen Licht"])


@pytest.mark.parametrize("step", ["decision", "consent", "routine"])
@pytest.mark.parametrize("when", ["lookup", "connect", "tls", "unpair", "never"])
def test_no_model_request_starts_after_revocation(
    monkeypatch: pytest.MonkeyPatch, step: str, when: str
) -> None:
    room = Room()
    room.store.add_memory(room.sara.id, "fact", "Mag Nelkenfalter")
    events: list[str] = []
    connection = Mock(spec=socket.socket)
    phone = give_phone(room.store, room.sara) if when == "unpair" else None

    def reached(point: str) -> None:
        events.append(point)
        if point == when:
            room.store.reset_voice(room.sara.id)

    def lookup(*_args: Any, **_options: Any) -> Any:
        reached("lookup")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]

    def connect(addresses: list[local_http.Address], _timeout: float) -> Any:
        assert addresses == [(socket.AF_INET, ("127.0.0.1", 443))]
        reached("connect")
        if phone is not None:
            assert room.store.remove_phone(phone)
        return connection

    def wrap(sock: socket.socket, *, server_hostname: str) -> socket.socket:
        assert server_hostname == "worker.test"
        reached("tls")
        return sock

    tls = Mock()
    tls.wrap_socket.side_effect = wrap
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(local_http, "_connect", connect)
    monkeypatch.setattr(ssl, "create_default_context", lambda: tls)
    connection.sendall.side_effect = OSError("stop at the first byte")
    registry = room._tools()
    if step == "routine":
        url = "http://worker.test:443" if phone is not None else "https://worker.test"
        registry = builtin_tools(llm_structurer(lambda: (url, "test")))
        monkeypatch.setattr(
            assistant,
            "choose_actions",
            lambda *args, **kwargs: [("teach_routine", {"text": "Jeden Morgen Licht"})],
        )
    if step == "consent":
        monkeypatch.setattr(assistant, "choose_actions", lambda *args, **kwargs: [("switch_light", {})])
    if phone is not None:
        room.state.by_phone = True
        agent = assistant.ActionAgent(
            room.state,
            "http://worker.test:443",
            "test",
            registry,
            origin=f"phone:{phone}",
            pairing=pairing_of(room.sara),
            allowed=lambda: room.store.phone_by_token_hash(pairing_of(room.sara)) is not None,
        )
    else:
        agent = assistant.ActionAgent(room.state, "https://worker.test", "test", registry)
    asyncio.run(agent.act(room.sara, [{"role": "user", "content": "Mach das Licht an"}]))
    assert events == (["lookup", "connect"] if phone is not None else ["lookup", "connect", "tls"])
    assert connection.sendall.called is (when == "never")
    assert connection.close.called and not room.switched


def test_a_tool_runs_only_if_the_right_to_it_outlasts_the_second_look() -> None:
    store, ran = Store(":memory:"), []
    alex = store.add_person("Alex", "owner")
    standing = True

    async def switch(_context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        ran.append("switched")
        return ToolResult("Erledigt.")

    async def consent(_action: str) -> Any:
        nonlocal standing
        standing = False  # For example a phone that is unpaired at this moment.
        return "given"

    registry = ToolRegistry()
    registry.register(Tool("switch", "Schaltet.", {"type": "object"}, switch, consent=True))
    context = ToolContext(store, alex, consent=consent, allowed=lambda: standing)
    result = asyncio.run(registry.call("switch", {}, context))
    assert (result.outcome, result.say, ran) == ("revoked", "", [])


@pytest.mark.parametrize("tool", ["set_reminder", "cancel_reminder"])
def test_a_reminder_cannot_follow_a_reused_number(monkeypatch: pytest.MonkeyPatch, tool: str) -> None:
    room = Room()
    store = room.store
    old = store.add_reminder(room.alex.id, "Tennis", 100)
    reminders = store.reminders
    new: list[Reminder] = []

    def read(person_id: int) -> list[Reminder]:
        found = reminders(person_id)
        end(store, room.alex, "replaced")
        new.append(store.add_reminder(person_id, "Kaffee", 200))
        return found

    monkeypatch.setattr(store, "reminders", read)
    context = ToolContext(store, room.alex, room.state, origin="voice")
    arguments = {"text": "Training", "in_minutes": 5} if tool == "set_reminder" else {"what": "Tennis"}
    result = asyncio.run(builtin_tools().call(tool, arguments, context))
    assert old.id == new[0].id
    assert reminders(room.alex.id) == new
    assert not result.ok and not result.say


def while_reading_reminders(
    monkeypatch: pytest.MonkeyPatch, store: Store, person: Person, how: str
) -> Callable[[], None]:
    """The person or their voice goes while a reminder is planned, after the registry's last check.

    Returns what puts the store back.
    """
    reminders = store.reminders
    ended: list[str] = []

    def read(person_id: int | None = None, *, pending_only: bool = True) -> list[Reminder]:
        found = reminders(person_id, pending_only=pending_only)
        if how != "nothing" and not ended:
            ended.append(how)
            end(store, person, how)
        return found

    monkeypatch.setattr(store, "reminders", read)
    return lambda: monkeypatch.setattr(store, "reminders", reminders)


@pytest.mark.parametrize("how", ["nothing", *WAYS])
def test_a_delay_across_the_clock_change_is_only_planned_for_the_voice_that_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """Decisions 133 and 160 together: the instant is real elapsed time, and the write needs the voice."""
    house = Household(tmp_path, monkeypatch, "2027-10-31T01:55+02:00")
    store, alex = house.home.store, house.home.alex
    context = ToolContext(store, alex, house.runner.state, origin="voice")
    restore = while_reading_reminders(monkeypatch, store, alex, how)
    planned = asyncio.run(
        house.runner.registry.call("set_reminder", {"text": "Tee", "in_minutes": 75}, context)
    )
    restore()
    # The hour from 02:00 to 03:00 happens twice. The reminder is due in the second one.
    early, due = "2027-10-31T02:10+02:00", "2027-10-31T02:10+01:00"
    if how == "nothing":
        assert planned.say == "Ich erinnere dich heute um 02:10 nach der Zeitumstellung: Tee."
        assert house.due() == [datetime.fromisoformat(due).timestamp()]
    else:
        assert (planned.ok, planned.outcome, planned.say) == (False, "revoked", "")
        assert store.reminders(pending_only=False) == [], "nothing for whoever has the number now"
    house.at(early)
    assert house.home.run() == []
    house.at(due)
    assert len(house.home.run()) == (how == "nothing")
    assert house.home.run() == []
    if store.person(alex.id) is not None:
        assert house.home.outbox(alex) == (["Tee"] if how == "nothing" else [])


@pytest.mark.parametrize("how", ["nothing", *WAYS])
def test_cancelling_in_the_repeated_hour_needs_the_voice_that_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    house = Household(tmp_path, monkeypatch, "2027-04-04T01:50+11:00", LORD_HOWE)
    store, alex, registry = house.home.store, house.home.alex, house.runner.registry
    first, second = "2027-04-04T01:57+11:00", "2027-04-04T01:32+10:30"
    # Five minutes apart, on either side of the clock change: two reminders, not one said twice.
    for due in (first, second):
        asking = ToolContext(store, alex, house.runner.state, origin="voice")
        assert (
            asyncio.run(registry.call("set_reminder", {"text": "Tee", "due": due}, asking)).outcome
            == "planned"
        )
    both = store.reminders(alex.id)
    assert [reminder.due_at for reminder in both] == [
        datetime.fromisoformat(due).timestamp() for due in (first, second)
    ]
    context = ToolContext(store, alex, house.runner.state, origin="voice")
    cancel = store.cancel_selected_reminder

    def end_first(*args: Any, **kwargs: Any) -> bool:
        """The person or their voice goes after the registry's last check."""
        if how != "nothing":
            end(store, alex, how)
        return cancel(*args, **kwargs)

    monkeypatch.setattr(store, "cancel_selected_reminder", end_first)
    result = asyncio.run(registry.call("cancel_reminder", {"what": "Tee", "time": "01:57"}, context))
    if how == "nothing":
        assert result.say == "Erinnerung gelöscht: Tee, heute um 01:57 vor der Zeitumstellung."
        assert store.reminders(alex.id) == both[1:]
        house.at(first)
        assert house.home.run() == []
        house.at(second)
        assert len(house.home.run()) == 1 and house.home.outbox(alex) == ["Tee"]
    else:
        assert (result.ok, result.outcome, result.say) == (False, "revoked", "")
        assert all(reminder.status == "pending" for reminder in store.reminders(pending_only=False))


@pytest.mark.parametrize("tool", ["remember", "replace", "forget"])
def test_a_person_replaced_while_a_fact_is_written_leaves_the_next_one_alone(
    monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    """The control centre works in other threads, so this can happen between two steps of a tool."""
    store = Store(":memory:")
    alex = store.add_person("Alex", "adult")
    coffee = store.add_memory(alex.id, "fact", "Trinkt Kaffee mit Zucker")
    facts = store.facts
    replaced: list[Person] = []

    def read(person_id: int | None) -> list[Memory]:
        found = facts(person_id)
        if not replaced:
            store.remove_person(alex.id)
            give_numbers_again(store)
            replaced.append(store.add_person("Mia", "adult"))
            assert replaced[0].id == alex.id
            assert store.add_memory(alex.id, "fact", coffee.text).id == coffee.id
            store.add_memory(alex.id, "summary", "Mia sagte: «Hallo.»", source=QUOTED_SUMMARY)
        return found

    monkeypatch.setattr(store, "facts", read)
    call: dict[str, tuple[str, dict[str, Any]]] = {
        "remember": ("remember", {"text": "Spielt Tennis", "explicit": True}),
        "replace": ("remember", {"text": "Trinkt Kaffee ohne Zucker", "explicit": True}),
        "forget": ("forget", {"what": "Kaffee"}),
    }
    name, arguments = call[tool]
    context = ToolContext(store, alex, allowed=lambda: not replaced)
    result = asyncio.run(builtin_tools().call(name, arguments, context))
    assert (result.outcome, result.say) == ("revoked", "")
    assert [memory.text for memory in facts(alex.id)] == [coffee.text]
    assert len(store.memories(alex.id, source=QUOTED_SUMMARY)) == 1


def test_a_number_given_away_while_the_right_is_checked_is_not_the_person_who_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(":memory:")
    alex = store.add_person("Alex", "adult")
    person, reads = store.person, 0

    def read(person_id: int) -> Person | None:
        nonlocal reads
        reads += 1
        if reads == 2:  # Directly before the tool runs.
            store.remove_person(alex.id)
            give_numbers_again(store)
            assert store.add_person("Mia", "adult").id == alex.id
        return person(person_id)

    monkeypatch.setattr(store, "person", read)
    context = ToolContext(store, alex, allowed=lambda: store.voice_epoch(alex.id) == alex.voice_epoch)
    arguments = {"text": "Spielt Tennis", "explicit": True}
    result = asyncio.run(builtin_tools().call("remember", arguments, context))
    assert result.outcome == "revoked" and store.facts(alex.id) == []


@pytest.mark.parametrize("change", ["none", "deleted", "edited", "reused"])
def test_a_correction_in_two_calls_belongs_to_one_decision(decisions: Decisions, change: str) -> None:
    async def talk(room: Room) -> None:
        old = room.store.add_memory(room.alex.id, "fact", "Trinkt Kaffee mit Zucker")
        deciding = decisions.hold()
        decisions.next = [
            ("forget", {"what": "Kaffee"}),
            ("remember", {"text": "Trinkt Kaffee ohne Zucker", "explicit": True}),
        ]
        await room.speak(room.alex.id)
        room.write("Ich trinke den Kaffee jetzt ohne Zucker")
        await room.handle()
        async with asyncio.timeout(5):
            while not decisions.told:
                await asyncio.sleep(0.01)
        assert old.text in decisions.told[-1][1]
        if change == "edited":
            room.store.update_memory(old.id, "Trinkt Kaffee mit Milch")
        elif change in ("deleted", "reused"):
            assert room.store.delete_memory(old.id)
            if change == "reused":
                give_numbers_again(room.store)
                assert room.store.add_memory(room.alex.id, "fact", old.text).id == old.id
        before = room.store.facts(room.alex.id)
        deciding.set()
        said = await room.acted()
        if change == "none":
            assert room.facts(room.alex) == ["Trinkt Kaffee ohne Zucker"]
            assert said == [changed("Trinkt Kaffee ohne Zucker", old.text)]
        else:
            assert room.store.facts(room.alex.id) == before
            assert not any("geändert:" in text or "vergessen:" in text for text in said)

    scene(talk, decisions)


@pytest.mark.parametrize("change", ["deleted", "edited", "reused"])
def test_a_correction_requires_the_selected_fact_at_write_time(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    room = Room()
    store = room.store
    monkeypatch.setattr("pebbo.store.time", Mock(time=lambda: 100.0))
    old = store.add_memory(room.alex.id, "fact", "Trinkt Kaffee mit Zucker")
    add = store.add_memory
    before: list[Memory] = []

    def write(*args: Any, **kwargs: Any) -> Memory:
        assert kwargs["replaces"] == old
        if change == "edited":
            store.update_memory(old.id, "Trinkt Tee")
        else:
            assert store.delete_memory(old.id)
            if change == "reused":
                give_numbers_again(store)
                assert add(room.alex.id, "fact", old.text).id == old.id
        before.extend(store.facts(room.alex.id))
        return add(*args, **kwargs)

    monkeypatch.setattr(store, "add_memory", write)
    context = ToolContext(store, room.alex, room.state, origin="voice")
    arguments = {"text": "Trinkt Kaffee ohne Zucker", "explicit": True}
    result = asyncio.run(builtin_tools().call("remember", arguments, context))
    assert store.facts(room.alex.id) == before
    assert not result.ok and result.outcome == "changed" and not result.say


def test_a_replaced_fact_is_only_deleted_if_it_is_still_the_same() -> None:
    store = Store(":memory:")
    alex = store.add_person("Alex", "adult")
    old = store.add_memory(alex.id, "fact", "Trinkt Kaffee mit Zucker")
    store.update_memory(old.id, "Trinkt Tee")  # In the control centre, at this moment.
    with pytest.raises(LookupError):
        store.add_memory(alex.id, "fact", "Trinkt Kaffee ohne Zucker", replaces=old)
    assert [memory.text for memory in store.facts(alex.id)] == ["Trinkt Tee"]
    assert not store.forget_memory(old, epoch=alex.voice_epoch)


def test_forget_does_not_report_a_deletion_when_the_fact_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(":memory:")
    alex = store.add_person("Alex", "adult")
    old = store.add_memory(alex.id, "fact", "Trinkt Kaffee")
    facts = store.facts

    def read(person_id: int | None) -> list[Memory]:
        found = facts(person_id)
        store.update_memory(old.id, "Trinkt Tee")
        return found

    monkeypatch.setattr(store, "facts", read)
    context = ToolContext(store, alex)
    result = asyncio.run(builtin_tools().call("forget", {"what": "Trinkt Kaffee"}, context))
    assert not result.ok and result.outcome != "deleted" and old.text not in result.say
    assert [memory.text for memory in facts(alex.id)] == ["Trinkt Tee"]


SWEET = "Trinkt Kaffee mit Zucker"
PLAIN = "Trinkt Kaffee ohne Zucker"
SWEET_TEA = "Trinkt Tee mit Zucker"


def fact(text: str, replaces: str = "") -> tuple[str, dict[str, Any]]:
    arguments: dict[str, Any] = {"text": text, "explicit": True}
    return ("remember", arguments | {"replaces": replaces} if replaces else arguments)


async def overtaken(
    room: Room,
    decisions: Decisions,
    first: Actions,
    second: Actions,
    *,
    words: tuple[str, str] = (
        "Ich trinke meinen Kaffee mit Zucker",
        "Nein, das mit dem Kaffee stimmt so nicht",
    ),
    speakers: tuple[int, int] | None = None,
    between: Callable[[], None] | None = None,
) -> list[str]:
    """Two sentences. What the first asked for is only done after Pebbo began to decide on the second.

    A fact is only replaced if ``words`` plainly say so. ``first`` must change
    the first speaker's facts. ``between`` runs once it did, before the second decision is made.
    Returns what Pebbo says about the second sentence.
    """
    one, two = speakers or (room.alex.id, room.alex.id)
    before, decided = room.store.facts(one), len(decisions.told)
    earlier = decisions.hold()
    decisions.next = list(first)
    await room.speak(one)
    room.write(words[0])
    await room.handle()
    async with asyncio.timeout(5):
        while len(decisions.told) == decided:
            await asyncio.sleep(0.01)
    later = decisions.hold()
    decisions.next = list(second)
    if one != two:
        room.silence += 6
    await room.speak(two)
    room.write(words[1])
    await room.handle()
    async with asyncio.timeout(5):
        while len(decisions.told) == decided + 1:
            await asyncio.sleep(0.01)
    earlier.set()
    async with asyncio.timeout(5):
        while room.store.facts(one) == before:
            await asyncio.sleep(0.01)
    if between is not None:
        between()
    room.frames.clear()
    later.set()
    said = " ".join(await room.acted())
    # What Pebbo did for the first sentence was not heard. Whoever said it hears so now, without what it
    # was (decision 176), and nobody else does.
    note, found, rest = said.partition(WHERE_TO_LOOK["de"])
    assert note.startswith(FROM_BEFORE["de"]) if one == two else not found, said
    return [text for text in [(rest if found else said).strip()] if text]


@pytest.mark.parametrize("named", [False, True])
def test_two_facts_of_one_decision_correct_each_other_only_by_name(decisions: Decisions, named: bool) -> None:
    """Said together, both may be true. Only the text of the first says that it no longer holds."""

    async def talk(room: Room) -> None:
        both = [fact(SWEET), fact(PLAIN, SWEET if named else "")]
        said = await room.ask(room.alex.id, "Ich trinke Kaffee mit Zucker. Nein, ohne Zucker.", both)
        assert sorted(room.facts(room.alex)) == ([PLAIN] if named else [SWEET, PLAIN])
        effect = "Alles klar, geändert" if named else "Hab ich mir gemerkt"
        assert said and said[-1].endswith(f"{effect}: {PLAIN}.")

    scene(talk, decisions)


@pytest.mark.parametrize("named", [False, True])
@pytest.mark.parametrize("change", ["edited", "deleted", "reused"])
def test_a_fact_the_decision_stored_is_only_its_own_while_nobody_else_changed_it(
    change: str, named: bool
) -> None:
    room = Room()
    store, registry = room.store, builtin_tools()
    context = ToolContext(store, room.alex, room.state, origin="voice")
    context.facts_at_decision = store.facts(room.alex.id)
    assert asyncio.run(registry.call(*fact(SWEET), context)).ok
    [own] = store.facts(room.alex.id)
    if change == "edited":
        store.update_memory(own.id, "Trinkt Kaffee mit Milch")
    else:
        assert store.delete_memory(own.id)
        if change == "reused":
            give_numbers_again(store)
            assert store.add_memory(room.alex.id, "fact", SWEET).id == own.id
    before = store.facts(room.alex.id)
    result = asyncio.run(registry.call(*fact(PLAIN, SWEET if named else ""), context))
    if named:
        assert (result.ok, result.outcome, result.say) == (False, "changed", "")
        assert store.facts(room.alex.id) == before
    else:
        # Without a name it does not depend on what the decision stored, and replaces nothing.
        assert (result.outcome, result.say) == ("stored", f"Hab ich mir gemerkt: {PLAIN}.")
        assert [memory for memory in store.facts(room.alex.id) if memory.text != PLAIN] == before


@pytest.mark.parametrize("named", [False, True])
def test_a_correction_after_forgetting_leaves_a_similar_fact_alone(decisions: Decisions, named: bool) -> None:
    """The fact the correction names is the one this decision just removed. No other one is meant."""

    async def talk(room: Room) -> None:
        for text in (SWEET_TEA, SWEET):
            room.store.add_memory(room.alex.id, "fact", text)
        both = [("forget", {"what": "Kaffee"}), fact(PLAIN, SWEET if named else "")]
        said = await room.ask(room.alex.id, "Vergiss den Kaffee mit Zucker, ich trinke ihn ohne.", both)
        assert sorted(room.facts(room.alex)) == [PLAIN, SWEET_TEA]
        assert said == [changed(PLAIN, "" if named else SWEET)]

    scene(talk, decisions)


def test_a_fact_someone_else_deleted_is_no_reason_to_replace_a_similar_one() -> None:
    room = Room()
    store = room.store
    store.add_memory(room.alex.id, "fact", SWEET_TEA)
    coffee = store.add_memory(room.alex.id, "fact", SWEET)
    context = ToolContext(store, room.alex, room.state, origin="voice")
    context.facts_at_decision = store.facts(room.alex.id)
    assert store.delete_memory(coffee.id)  # In the control centre, while the model decides.
    result = asyncio.run(builtin_tools().call(*fact(PLAIN, SWEET), context))
    assert (result.ok, result.outcome, result.say) == (False, "changed", "")
    assert room.facts(room.alex) == [SWEET_TEA]


@pytest.mark.parametrize("named", [False, True])
@pytest.mark.parametrize("change", ["none", "edited", "deleted", "reused"])
def test_a_sentence_corrects_what_the_one_before_it_stored_meanwhile(
    decisions: Decisions, change: str, named: bool
) -> None:
    """Each sentence is decided on its own, so the first fact can be stored after the second
    decision was begun. It is the speaker's own, unless someone else changed it since."""

    async def talk(room: Room) -> None:
        store = room.store
        before: list[Memory] = []

        def someone_else() -> None:
            [own] = store.facts(room.alex.id)
            if change == "edited":
                store.update_memory(own.id, "Trinkt Kaffee mit Milch")
            elif change != "none":
                assert store.delete_memory(own.id)
                if change == "reused":
                    give_numbers_again(store, "memories", own.id)
                    assert store.add_memory(room.alex.id, "fact", SWEET).id == own.id
            before.extend(store.facts(room.alex.id))

        correction = [fact(PLAIN, SWEET if named else "")]
        words = ("Ich trinke Kaffee mit Zucker", "Nein, Kaffee trinke ich ohne Zucker")
        said = await overtaken(room, decisions, [fact(SWEET)], correction, words=words, between=someone_else)
        name, known = decisions.told[-1]
        assert name == "Alex" and SWEET not in known, "decided before the first fact was stored"
        if change == "none":
            assert room.facts(room.alex) == [PLAIN]
            assert said == [changed(PLAIN, "" if named else SWEET)]
        else:
            assert store.facts(room.alex.id) == before
            assert not any("geändert:" in text or "gemerkt:" in text for text in said)

    scene(talk, decisions)


# In lower case, or decision 176 would take them for names and keep both beside each other.
MILK = "Trinkt Kaffee mit milch"
HONEY = "Trinkt Kaffee mit honig"
# A close variant of the coffee without sugar itself, which decision 51 takes for its next version.
PLAIN_WITH_MILK = "Trinkt Kaffee ohne Zucker, mit milch"
# What a further correction says it replaces, after the coffee with sugar became coffee without.
NAMES = {"the first fact": SWEET, "its successor": PLAIN, "nothing": ""}
# A fact, what it is corrected to, and a third that is close to the first but not to the second.
NEIGHBOURS = {
    "tea": (SWEET, PLAIN, SWEET_TEA),
    "milk": (SWEET, PLAIN, MILK),
    "tea in English": ("Drinks coffee with sugar", "Drinks plain coffee", "Drinks tea with sugar"),
    "toast": ("Mag Brot mit Butter", "Mag Brot ohne Butter", "Mag Toast mit Butter"),
}


# What is said for the second and the third of them.
NEIGHBOURS_SAID = {
    "tea": ("Kaffee trinke ich jetzt ohne Zucker", "Tee trinke ich aber mit Zucker"),
    "tea in English": ("I drink plain coffee now", "I drink tea with sugar"),
    "toast": ("Brot mag ich jetzt ohne Butter", "Toast mag ich aber mit Butter"),
}
WITHOUT_THEN_MILK = ("Kaffee trinke ich jetzt ohne Zucker", "Nein, Kaffee trinke ich mit Milch")


def further(names: str) -> tuple[str, dict[str, Any]]:
    """The next version of the coffee. Without a name, only a variant of what stands is one."""
    return fact(MILK, NAMES[names]) if NAMES[names] else fact(PLAIN_WITH_MILK)


def corrected_once(room: Room) -> tuple[ToolContext, Memory]:
    """Alex has two facts, and the decision on one sentence made the coffee with sugar coffee without.

    Returns the context of the next sentence, whose decision was begun before that and was shown the
    first fact, and the fact that took its place.
    """
    store = room.store
    for text in (SWEET_TEA, SWEET):
        store.add_memory(room.alex.id, "fact", text)
    first, context = (
        ToolContext(
            store,
            room.alex,
            room.state,
            origin="voice",
            allowed=lambda: store.voice_epoch(room.alex.id) == room.alex.voice_epoch,
        )
        for _ in range(2)
    )
    first.facts_at_decision = context.facts_at_decision = store.facts(room.alex.id)
    assert asyncio.run(builtin_tools().call(*fact(PLAIN, SWEET), first)).ok
    assert sorted(room.facts(room.alex)) == [PLAIN, SWEET_TEA]
    return context, next(memory for memory in store.facts(room.alex.id) if memory.text == PLAIN)


@pytest.mark.parametrize("names", NAMES)
def test_a_further_correction_replaces_what_took_the_place_of_the_fact_it_names(names: str) -> None:
    room = Room()
    context, _successor = corrected_once(room)
    tool, arguments = further(names)
    result = asyncio.run(builtin_tools().call(tool, arguments, context))
    unnamed = "" if names == "its successor" else PLAIN
    assert (result.outcome, result.say) == ("stored", changed(arguments["text"], unnamed))
    assert sorted(room.facts(room.alex)) == sorted([arguments["text"], SWEET_TEA])


@pytest.mark.parametrize("named", [False, True])
@pytest.mark.parametrize("sentences", [1, 2])
@pytest.mark.parametrize("case", NEIGHBOURS)
def test_a_fact_that_only_resembles_the_replaced_one_is_stored_next_to_its_successor(
    case: str, sentences: int, named: bool
) -> None:
    """ "Kaffee jetzt ohne Zucker, aber Tee mit Zucker": the tea is close to the coffee with sugar,
    which is gone, and not to the coffee without. Only a name leads from the old fact to the new, and
    only to one that another sentence put there."""
    first, second, third = NEIGHBOURS[case]
    assert similarity(third, first) >= SAME_TOPIC > similarity(third, second)
    room = Room()
    store, registry = room.store, builtin_tools()
    store.add_memory(room.alex.id, "fact", first)
    begun = [ToolContext(store, room.alex, room.state, origin="voice") for _ in range(sentences)]
    for context in begun:
        context.facts_at_decision = store.facts(room.alex.id)
    said = asyncio.run(registry.call(*fact(second, first), begun[0])).say
    assert said == f"Alles klar, geändert: {second}."
    result = asyncio.run(registry.call(*fact(third, first if named else ""), begun[-1]))
    if named and sentences == 2:
        assert (result.outcome, result.say) == ("stored", changed(third, second))
        assert room.facts(room.alex) == [third]
    else:
        assert (result.outcome, result.say) == ("stored", f"Hab ich mir gemerkt: {third}.")
        assert sorted(room.facts(room.alex)) == sorted([second, third])


@pytest.mark.parametrize("language", ["German", "English"])
@pytest.mark.parametrize("order", ["one decision", "overlapping", "one after the other"])
def test_coffee_and_tea_in_any_order_of_the_decisions_are_both_kept(
    decisions: Decisions, order: str, language: str
) -> None:
    case = "tea" if language == "German" else "tea in English"
    (first, second, third), words = NEIGHBOURS[case], NEIGHBOURS_SAID[case]

    async def talk(room: Room) -> None:
        room.store.add_memory(room.alex.id, "fact", first)
        coffee, tea = [fact(second, first)], [fact(third)]
        if order == "one decision":
            said = await room.ask(room.alex.id, f"{words[0]}. {words[1]}.", coffee + tea)
            assert said == [f"Alles klar, geändert: {second}. Hab ich mir gemerkt: {third}."]
        elif order == "overlapping":
            said = await overtaken(room, decisions, coffee, tea, words=words)
            name, known = decisions.told[-1]
            assert name == "Alex" and first in known and second not in known, "decided before the correction"
        else:
            await room.ask(room.alex.id, words[0], coffee)
            said = await room.ask(room.alex.id, words[1], tea)
            name, known = decisions.told[-1]
            assert name == "Alex" and second in known and first not in known, "decided after the correction"
        assert sorted(room.facts(room.alex)) == sorted([second, third])
        assert said[-1].endswith(f"Hab ich mir gemerkt: {third}.")

    scene(talk, decisions)


@pytest.mark.parametrize("order", ["one decision", "overlapping", "one after the other"])
def test_sugar_then_none_then_milk_ends_the_same_in_any_order_of_the_decisions(
    decisions: Decisions, order: str
) -> None:
    """Without a name, coffee without sugar and coffee with milk both hold."""

    async def talk(room: Room) -> None:
        room.store.add_memory(room.alex.id, "fact", SWEET)
        if order == "one decision":
            both = [fact(PLAIN, SWEET), fact(MILK)]
            await room.ask(room.alex.id, "Kaffee trinke ich jetzt ohne Zucker, aber mit Milch.", both)
        elif order == "overlapping":
            words = ("Kaffee trinke ich jetzt ohne Zucker", "Und mit Milch")
            await overtaken(room, decisions, [fact(PLAIN, SWEET)], [fact(MILK)], words=words)
        else:
            await room.ask(room.alex.id, "Kaffee trinke ich jetzt ohne Zucker.", [fact(PLAIN, SWEET)])
            await room.ask(room.alex.id, "Und mit Milch.", [fact(MILK)])
        assert sorted(room.facts(room.alex)) == [MILK, PLAIN]

    scene(talk, decisions)


def test_a_variant_of_both_the_replaced_fact_and_its_successor_replaces_the_successor() -> None:
    """The new fact is closest to the fact that is gone, and what stands in its place is a close
    variant as well. That is decision 51 for the successor itself, stored for the sentence before."""
    much, little = "Trinkt Kaffee mit viel Zucker", "Trinkt Kaffee mit wenig Zucker"
    assert similarity(little, SWEET) > similarity(little, much) >= SAME_TOPIC
    room = Room()
    store, registry = room.store, builtin_tools()
    store.add_memory(room.alex.id, "fact", SWEET)
    # Both decisions are begun before the first one stores anything.
    begun = [ToolContext(store, room.alex, room.state, origin="voice") for _ in range(2)]
    for context in begun:
        context.facts_at_decision = store.facts(room.alex.id)
    for text, old, context in zip((much, little), (SWEET, much), begun, strict=True):
        assert asyncio.run(registry.call(*fact(text), context)).say == changed(text, old)
    assert room.facts(room.alex) == [little]


@pytest.mark.parametrize("meanwhile", ["edited", "deleted", "reused"])
def test_a_fact_stored_next_to_the_successor_never_overwrites_a_later_change(meanwhile: str) -> None:
    """The milk replaces nothing, so it does not depend on the successor. Edited to a fact the milk
    is a variant of, the entry is one the conversation never knew, and the milk is not stored."""
    room = Room()
    store = room.store
    context, successor = corrected_once(room)
    if meanwhile == "edited":
        store.update_memory(successor.id, HONEY)
    else:
        assert store.delete_memory(successor.id)
        if meanwhile == "reused":
            give_numbers_again(store, "memories", successor.id)
            assert store.add_memory(room.alex.id, "fact", PLAIN).id == successor.id
    before = store.facts(room.alex.id)
    result = asyncio.run(builtin_tools().call(*fact(MILK), context))
    if meanwhile == "edited":
        assert (result.ok, result.outcome, result.say) == (False, "changed", "")
        assert store.facts(room.alex.id) == before
    else:
        assert (result.outcome, result.say) == ("stored", f"Hab ich mir gemerkt: {MILK}.")
        assert [memory for memory in store.facts(room.alex.id) if memory.text != MILK] == before


@pytest.mark.parametrize("names", NAMES)
@pytest.mark.parametrize("meanwhile", ["edited", "deleted", "reused", "voice reset"])
def test_a_further_correction_needs_the_successor_as_the_conversation_stored_it(
    meanwhile: str, names: str
) -> None:
    room = Room()
    store = room.store
    context, successor = corrected_once(room)
    if meanwhile == "edited":
        store.update_memory(successor.id, HONEY)
    elif meanwhile == "voice reset":
        store.reset_voice(room.alex.id)
    else:
        assert store.delete_memory(successor.id)
        if meanwhile == "reused":
            give_numbers_again(store, "memories", successor.id)
            assert store.add_memory(room.alex.id, "fact", PLAIN).id == successor.id
    before = store.facts(room.alex.id)
    result = asyncio.run(builtin_tools().call(*further(names), context))
    outcome = "revoked" if meanwhile == "voice reset" else "changed"
    assert (result.ok, result.outcome, result.say) == (False, outcome, "")
    assert store.facts(room.alex.id) == before


@pytest.mark.parametrize("names", ["the first fact", "nothing"])
@pytest.mark.parametrize("removed", ["replaced", "forgotten"])
def test_a_fact_someone_else_stores_under_the_same_words_makes_the_correction_unclear(
    removed: str, names: str
) -> None:
    """The conversation removed the fact itself. The one stored now is not the one it knew."""
    room = Room()
    store, registry = room.store, builtin_tools()
    if removed == "replaced":
        context, _successor = corrected_once(room)
    else:
        store.add_memory(room.alex.id, "fact", SWEET)
        context = ToolContext(store, room.alex, room.state, origin="voice")
        context.facts_at_decision = store.facts(room.alex.id)
        assert asyncio.run(registry.call("forget", {"what": SWEET}, context)).ok
    store.add_memory(room.alex.id, "fact", SWEET)  # In the control centre, right afterwards.
    before = store.facts(room.alex.id)
    result = asyncio.run(registry.call(*fact(MILK, NAMES[names]), context))
    assert (result.ok, result.outcome, result.say) == (False, "changed", "")
    assert store.facts(room.alex.id) == before


def test_an_unrelated_fact_after_a_correction_is_stored_next_to_it() -> None:
    room = Room()
    context, _successor = corrected_once(room)
    result = asyncio.run(builtin_tools().call(*fact("Spielt Tennis"), context))
    assert (result.outcome, result.say) == ("stored", "Hab ich mir gemerkt: Spielt Tennis.")
    assert sorted(room.facts(room.alex)) == ["Spielt Tennis", PLAIN, SWEET_TEA]


# A fact, what it is corrected to, another fact that stands, and what corrects that one.
STANDING = {
    "tea": (SWEET, PLAIN, "Trinkt Tee ohne Zucker", SWEET_TEA),
    "toast": ("Mag Brot mit Butter", "Mag Brot ohne Butter", "Mag Toast ohne Butter", "Mag Toast mit Butter"),
    # "With" and "without" are too alike in English to count as a change, so the tea has "no sugar".
    "tea in English": (
        "Drinks coffee with sugar",
        "Drinks plain coffee",
        "Drinks tea, no sugar",
        "Drinks tea with sugar",
    ),
}
NO_HONEY = "Trinkt Kaffee ohne honig"


@pytest.mark.parametrize("named", [False, True])
@pytest.mark.parametrize("order", ["one decision", "overlapping", "one after the other"])
@pytest.mark.parametrize("case", STANDING)
def test_a_variant_of_a_fact_that_stands_corrects_it_in_any_order_of_the_decisions(
    decisions: Decisions, case: str, order: str, named: bool
) -> None:
    """ "Kaffee trinke ich jetzt ohne Zucker, Tee aber mit Zucker", and the tea was stored without sugar.

    In German the tea with sugar is even closer to the coffee with sugar. That one was replaced, so
    it is out of the question, and decision 51 holds for the tea that stands."""
    (first, second, neighbour, last), words = STANDING[case], NEIGHBOURS_SAID[case]
    assert similarity(last, neighbour) >= SAME_TOPIC > similarity(last, second)
    assert "English" in case or similarity(last, first) > similarity(last, neighbour)

    async def talk(room: Room) -> None:
        for text in (first, neighbour):
            room.store.add_memory(room.alex.id, "fact", text)
        coffee, tea = [fact(second, first)], [fact(last, neighbour if named else "")]
        if order == "one decision":
            said = await room.ask(room.alex.id, f"{words[0]}. {words[1]}.", coffee + tea)
        elif order == "overlapping":
            said = await overtaken(room, decisions, coffee, tea, words=words)
            name, known = decisions.told[-1]
            assert name == "Alex" and first in known and second not in known, "decided before the correction"
        else:
            await room.ask(room.alex.id, words[0], coffee)
            said = await room.ask(room.alex.id, words[1], tea)
            name, known = decisions.told[-1]
            assert name == "Alex" and second in known and first not in known, "decided after the correction"
        assert sorted(room.facts(room.alex)) == sorted([second, last])
        assert said[-1].endswith(changed(last, "" if named else neighbour))

    scene(talk, decisions)


@pytest.mark.parametrize("order", ["one decision", "overlapping", "one after the other"])
def test_milk_after_honey_was_replaced_ends_the_same_in_any_order_of_the_decisions(
    decisions: Decisions, order: str
) -> None:
    """The milk is close to the sugar that stands, so decision 51 makes it the sugar's next version.
    That the honey was closer still does not matter once it is replaced: no decision made after
    the replacement would know it, and the result must not depend on when Pebbo decided."""
    assert similarity(MILK, HONEY) > similarity(MILK, SWEET) >= SAME_TOPIC > similarity(MILK, NO_HONEY)

    async def talk(room: Room) -> None:
        for text in (SWEET, HONEY):
            room.store.add_memory(room.alex.id, "fact", text)
        honey, milk = [fact(NO_HONEY, HONEY)], [fact(MILK)]
        words = ("Kaffee trinke ich jetzt ohne Honig", "Ich trinke Kaffee mit Milch")
        if order == "one decision":
            said = await room.ask(room.alex.id, f"{words[0]}. {words[1]}.", honey + milk)
        elif order == "overlapping":
            said = await overtaken(room, decisions, honey, milk, words=words)
        else:
            await room.ask(room.alex.id, words[0], honey)
            said = await room.ask(room.alex.id, words[1], milk)
        assert sorted(room.facts(room.alex)) == [MILK, NO_HONEY]
        assert said[-1].endswith(changed(MILK, SWEET))

    scene(talk, decisions)


@pytest.mark.parametrize("named", [False, True])
@pytest.mark.parametrize("sentences", [1, 2])
@pytest.mark.parametrize("removed", ["replaced", "forgotten"])
def test_only_a_forgotten_fact_keeps_a_similar_one_from_being_replaced(
    removed: str, sentences: int, named: bool
) -> None:
    """The milk resembles the honey, which is gone, more than the sugar that still stands.

    "Vergiss den Honig, ich trinke Kaffee mit Milch" is about the honey, and the sugar is not
    replaced in its place. A replaced honey has a successor instead: a name leads there if another
    sentence put it there, and without one decision 51 holds for the sugar that stands."""
    room = Room()
    store, registry = room.store, builtin_tools()
    for text in (SWEET, HONEY):
        store.add_memory(room.alex.id, "fact", text)
    begun = [ToolContext(store, room.alex, room.state, origin="voice") for _ in range(sentences)]
    for context in begun:
        context.facts_at_decision = store.facts(room.alex.id)
    assert similarity(MILK, HONEY) > similarity(MILK, SWEET) >= SAME_TOPIC
    if removed == "replaced":
        assert asyncio.run(registry.call(*fact(NO_HONEY, HONEY), begun[0])).ok
    else:
        assert asyncio.run(registry.call("forget", {"what": HONEY}, begun[0])).ok
    result = asyncio.run(registry.call(*fact(MILK, HONEY if named else ""), begun[-1]))
    assert result.outcome == "stored"
    if removed == "forgotten":
        assert result.say == f"Hab ich mir gemerkt: {MILK}."
        assert sorted(room.facts(room.alex)) == sorted([MILK, SWEET])
    elif named and sentences == 1:
        assert result.say == f"Hab ich mir gemerkt: {MILK}."
        assert sorted(room.facts(room.alex)) == sorted([MILK, SWEET, NO_HONEY])
    else:
        assert result.say == changed(MILK, NO_HONEY if named else SWEET)
        assert sorted(room.facts(room.alex)) == sorted([MILK, SWEET] if named else [MILK, NO_HONEY])


CINNAMON, NO_CINNAMON = "Trinkt Kaffee mit zimt", "Trinkt Kaffee ohne zimt"
# Three things one decision does: correct the cinnamon, forget the honey, and store the milk.
THREE_CALLS = {
    "correct": fact(NO_CINNAMON, CINNAMON),
    "forget": ("forget", {"what": HONEY}),
    "milk": fact(MILK),
}


@pytest.mark.parametrize("order", list(permutations(THREE_CALLS)), ids=" ".join)
def test_a_replaced_fact_does_not_lift_the_protection_by_a_forgotten_one(order: tuple[str, ...]) -> None:
    """The milk is closest to the cinnamon, then to the honey, then to the sugar that stands.

    Once the cinnamon is replaced it does not count at all. The honey that was forgotten is then
    closest, so the milk is about the honey and the sugar stays. If the milk comes before the
    correction, it is a variant of the cinnamon that still stands and replaces it (decision 51).
    That was a guess: the correction that names the cinnamon is no variant of the milk, so it does
    not follow the cinnamon there, and what was just said about milk stays (decision 148)."""
    assert similarity(MILK, CINNAMON) > similarity(MILK, HONEY) > similarity(MILK, SWEET) >= SAME_TOPIC
    assert similarity(MILK, NO_CINNAMON) < SAME_TOPIC
    room = Room()
    store, registry = room.store, builtin_tools()
    for text in (CINNAMON, HONEY, SWEET):
        store.add_memory(room.alex.id, "fact", text)
    context = ToolContext(store, room.alex, room.state, origin="voice")
    context.facts_at_decision = store.facts(room.alex.id)
    for call in order:
        asyncio.run(registry.call(*THREE_CALLS[call], context))
    assert sorted(room.facts(room.alex)) == sorted([NO_CINNAMON, SWEET, MILK])


def test_a_fact_the_conversation_forgot_has_no_successor() -> None:
    """Forgetting is no correction. What is said about the forgotten fact later is a new fact, and
    neither the fact stored after it nor a similar one is replaced."""
    room = Room()
    store, registry = room.store, builtin_tools()
    for text in (SWEET_TEA, SWEET):
        store.add_memory(room.alex.id, "fact", text)
    context = ToolContext(store, room.alex, room.state, origin="voice")
    context.facts_at_decision = store.facts(room.alex.id)
    assert asyncio.run(registry.call("forget", {"what": SWEET}, context)).ok
    for text in (PLAIN, MILK):
        assert asyncio.run(registry.call(*fact(text, SWEET), context)).outcome == "stored"
    assert sorted(room.facts(room.alex)) == [MILK, PLAIN, SWEET_TEA]


@pytest.mark.parametrize("names", NAMES)
@pytest.mark.parametrize("order", ["one decision", "overlapping"])
def test_three_versions_of_a_fact_leave_the_last_unless_one_decision_gives_two(
    decisions: Decisions, order: str, names: str
) -> None:
    """What the same sentence says holds beside the rest of it, also if a call names it as outdated."""

    async def talk(room: Room) -> None:
        for text in (SWEET_TEA, SWEET):
            room.store.add_memory(room.alex.id, "fact", text)
        tool, arguments = further(names)
        both = [fact(PLAIN, SWEET), (tool, arguments)]
        if order == "one decision":
            said = await room.ask(room.alex.id, "Kaffee trinke ich jetzt ohne Zucker, aber mit Milch.", both)
        else:
            said = await overtaken(room, decisions, both[:1], both[1:], words=WITHOUT_THEN_MILK)
        text = arguments["text"]
        kept, say = [text, SWEET_TEA], changed(text, "" if names == "its successor" else PLAIN)
        if order == "one decision":
            kept.append(PLAIN)
            say = beside(text) if names == "its successor" else f"Hab ich mir gemerkt: {text}."
        assert sorted(room.facts(room.alex)) == sorted(kept)
        assert said and said[-1].endswith(say)

    scene(talk, decisions)


@pytest.mark.parametrize("names", ["the first fact", "nothing"])
@pytest.mark.parametrize("change", ["none", "edited", "deleted", "reused"])
def test_a_sentence_corrects_what_the_one_before_it_put_in_place_meanwhile(
    decisions: Decisions, change: str, names: str
) -> None:
    """The second decision was shown the first fact, which the first decision replaced only then."""

    async def talk(room: Room) -> None:
        store = room.store
        store.add_memory(room.alex.id, "fact", SWEET)
        before: list[Memory] = []

        def someone_else() -> None:
            [successor] = store.facts(room.alex.id)
            assert successor.text == PLAIN
            if change == "edited":
                store.update_memory(successor.id, HONEY)
            elif change != "none":
                assert store.delete_memory(successor.id)
                if change == "reused":
                    give_numbers_again(store, "memories", successor.id)
                    assert store.add_memory(room.alex.id, "fact", PLAIN).id == successor.id
            before.extend(store.facts(room.alex.id))

        tool, arguments = further(names)
        said = await overtaken(
            room,
            decisions,
            [fact(PLAIN, SWEET)],
            [(tool, arguments)],
            words=WITHOUT_THEN_MILK,
            between=someone_else,
        )
        name, known = decisions.told[-1]
        assert name == "Alex" and SWEET in known and PLAIN not in known, "decided before the first correction"
        if change == "none":
            assert room.facts(room.alex) == [arguments["text"]]
            assert said == [changed(arguments["text"], PLAIN)]
        else:
            assert store.facts(room.alex.id) == before
            assert not any("geändert:" in text or "gemerkt:" in text for text in said)

    scene(talk, decisions)


@pytest.mark.parametrize("what", ["Kaffee", "zuletzt"])
def test_a_sentence_forgets_what_the_one_before_it_stored_meanwhile(decisions: Decisions, what: str) -> None:
    async def talk(room: Room) -> None:
        await room.ask(room.alex.id, TENNIS, [fact("Spielt Tennis")])
        said = await overtaken(room, decisions, [fact(SWEET)], [("forget", {"what": what})])
        name, known = decisions.told[-1]
        assert name == "Alex" and SWEET not in known, "decided before the coffee was stored"
        assert said == [f"Soll ich «{SWEET}» vergessen?"]
        assert await room.agree_to_forget(room.alex.id, SWEET) == [f"Okay, vergessen: {SWEET}."]
        assert room.facts(room.alex) == ["Spielt Tennis"], "said before the coffee, and not meant"

    scene(talk, decisions)


@pytest.mark.parametrize("what", ["Kaffee", "zuletzt"])
def test_a_slow_request_to_forget_leaves_alone_what_was_said_after_it(
    decisions: Decisions, what: str
) -> None:
    async def talk(room: Room) -> None:
        deciding = decisions.hold()
        decisions.next = [("forget", {"what": what})]
        await room.speak(room.alex.id)
        room.write("Vergiss das mit dem Kaffee")
        await room.handle()
        async with asyncio.timeout(5):
            while not decisions.told:
                await asyncio.sleep(0.01)
        decisions.waiting, decisions.next = None, [fact(SWEET)]
        await room.speak(room.alex.id)
        room.write("Ich trinke meinen Kaffee mit Zucker")
        await room.handle()
        async with asyncio.timeout(5):
            while not room.facts(room.alex):
                await asyncio.sleep(0.01)
        deciding.set()
        await room.personal.wait_for_decisions()
        assert room.facts(room.alex) == [SWEET]

    scene(talk, decisions)


def test_what_someone_else_stored_meanwhile_is_not_the_speakers_to_forget(decisions: Decisions) -> None:
    async def talk(room: Room) -> None:
        both = (room.sara.id, room.alex.id)
        said = await overtaken(
            room, decisions, [fact(SWEET)], [("forget", {"what": "Kaffee"})], speakers=both
        )
        assert decisions.told[-1][0] == "Alex" and SWEET in room.facts(room.sara)
        assert said == ["Dazu hatte ich nichts gespeichert."]

    scene(talk, decisions)


Play = Callable[[Callable[[VoiceRoom], Coroutine[Any, Any, None]]], None]


@pytest.mark.parametrize("how", [*WAYS, "another voice"])
def test_a_routine_draft_needs_the_original_voice_at_insert(
    monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    room = Room()
    book = routine_book(room.store)
    add = book.add

    def write(*args: Any, **kwargs: Any) -> Routine:
        if how == "another voice":
            room.store.reset_voice(room.sara.id)
        else:
            end(room.store, room.alex, how)
        return add(*args, **kwargs)

    monkeypatch.setattr(book, "add", write)
    context = ToolContext(room.store, room.alex, room.state, origin="voice")
    arguments = {
        "name": "Morgen",
        "trigger": {"type": "time", "at": "07:00"},
        "actions": [{"type": "say", "text": "Heute Tennis"}],
    }
    result = asyncio.run(builtin_tools().call("teach_routine", arguments, context))
    if how == "another voice":
        assert result.outcome == "draft" and len(book.routines(room.alex.id)) == 1
    else:
        assert room.store.voice_epoch(room.alex.id) != room.alex.voice_epoch
        assert result.outcome == "revoked" and not result.say
        assert book.routines() == [] and room.state.routines.question is None


@pytest.mark.parametrize("how", WAYS)
def test_an_open_question_about_a_routine_ends_with_the_person_it_was_for(play: Play, how: str) -> None:
    async def talk(room: VoiceRoom) -> None:
        await room.says(room.alex.id, "Mach jeden Morgen Licht", TEACH, routine=light())
        assert room.statuses() == ["draft"]
        now = end(room.store, room.alex, how)
        # Recognised under the same number again: the next person, or the voice introduced anew.
        if now is not None:
            room.voices.enrol(room.store, now)
            assert await room.says(room.alex.id, "Ja, speichere die Routine", YES) == NOTHING_OPEN
        assert "active" not in room.statuses()

    play(talk)


@pytest.mark.parametrize("how", WAYS)
@pytest.mark.parametrize("consent", ["zustimmung", "ablehnung"])
def test_removing_the_person_while_their_yes_is_checked(play: Play, how: str, consent: str) -> None:
    async def talk(room: VoiceRoom) -> None:
        await room.says(room.alex.id, "Mach jeden Morgen Licht", TEACH, routine=light())
        before = room.statuses()

        async def remove() -> None:
            end(room.store, room.alex, how)

        checked = room.meanwhile["consent"] = threading.Event()
        await room.hear(room.alex.id, "Ja, speichere die Routine", YES, consent=consent)
        await room.while_thinking("consent", remove)
        checked.set()
        assert await room.reply() == ""
        # A draft goes with its person, and otherwise stays as it was.
        assert room.statuses() == ([] if how in ("replaced", "removed") else before)

    play(talk)


@pytest.mark.parametrize("how", ["nothing", *WAYS])
def test_a_confirmation_that_waits_for_a_pause_ends_with_the_voice(
    decisions: Decisions, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    monkeypatch.setattr(assistant, "_CONFIRMATION_PAUSE_SECONDS", 0.0)

    async def talk(room: Room) -> None:
        async def gate(*frames: Frame) -> None:
            for frame in frames:
                await room.gate.process_frame(frame, FrameDirection.DOWNSTREAM)

        deciding = decisions.hold()
        decisions.next = list(REMEMBER)
        await room.speak(room.alex.id)
        room.write(TENNIS)
        await room.handle()
        await gate(LLMFullResponseStartFrame(), LLMTextFrame("Gern!"), LLMFullResponseEndFrame())
        # Someone makes a sound, so Pebbo does not say yet what it did.
        await gate(VADUserStartedSpeakingFrame())
        deciding.set()
        await room.personal.wait_for_decisions()
        assert room.facts(room.alex) and room.gate.owes
        if how != "nothing":
            end(room.store, room.alex, how)
        await gate(VADUserStoppedSpeakingFrame())
        await asyncio.gather(*room.gate._pauses)  # What Pebbo says after the pause, if anything.
        said = [frame.text for frame in room.frames if isinstance(frame, TTSSpeakFrame)]
        assert said == (["Hab ich mir gemerkt: Trinkt gern Pfefferminztee."] if how == "nothing" else [])
        assert room.gate.owes == (how == "nothing")

    scene(talk, decisions)


def test_a_deleted_voice_can_be_introduced_again_in_the_same_conversation(decisions: Decisions) -> None:
    async def talk(room: Room) -> None:
        introduce = [("introduce", {"name": "Alex"})]
        agrees = "Ich bin Alex und du darfst dir meine Stimme merken"
        await room.ask(9, agrees, introduce, seconds=4.0)
        [claim] = room.store.voice_claims()
        assert room.store.reject_voice_claim(claim.id)
        await room.ask(room.alex.id, TENNIS, [])
        room.store.reset_voice(room.alex.id)
        await room.ask(9, agrees, introduce, seconds=4.0)
        assert [claim.claimed_name for claim in room.store.voice_claims()] == ["Alex"]

    scene(talk, decisions)


VOICE = np.array([1.0, 0.0], dtype=np.float32)


@pytest.fixture
def store() -> Iterator[Store]:
    store = Store(":memory:")
    store.add_person("Sara", "owner")
    yield store
    store.close()


@pytest.mark.parametrize("how", WAYS)
def test_learning_from_a_sentence_does_not_bring_a_deleted_voice_back(store: Store, how: str) -> None:
    alex = store.add_person("Alex", "adult")
    alex = known_by_voice(store, alex, VOICE, 3)
    recognizer = SpeakerRecognizer.__new__(SpeakerRecognizer)  # Without the model.
    recognizer._store = store
    recognizer.learn(alex, VOICE)
    assert store.voiceprints()[alex.id][1] == 4
    end(store, alex, how)
    recognizer.learn(alex, VOICE)
    assert not store.save_voiceprint(alex.id, VOICE, 5, epoch=alex.voice_epoch)
    assert store.voiceprints() == {}
    if how == "replaced":
        known_by_voice(store, alex, VOICE[::-1], 3)
        recognizer.learn(alex, VOICE)
        vector, samples = store.voiceprints()[alex.id]
        assert samples == 3 and np.array_equal(vector, VOICE[::-1])


def test_confirming_a_voice_for_a_person_who_is_removed_at_that_moment(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    alex = store.add_person("Alex", "adult")
    claim = store.add_voice_claim("Alex", VOICE, agreed_to=AGREED_TO)
    decide = store.confirm_voice_claim

    def replace_and_decide(*decision: Any) -> Any:
        end(store, alex, "replaced")
        return decide(*decision)

    monkeypatch.setattr(store, "confirm_voice_claim", replace_and_decide)
    client = local_client(create_app(store=store))
    url = f"/api/control/voice-claims/{claim.id}/confirm"
    assert client.post(url, json={"person_id": alex.id}).status_code == 404
    assert store.voiceprints() == {}


INTRODUCED = "Ich bin Tom und du darfst dir meine Stimme merken"
TOM = [("introduce", {"name": "Tom"})]


def claims(room: Room) -> dict[str, int]:
    """The names voices were stored under, with whose voice it is."""
    database, lock = room.store.extension("")
    with lock, database:
        rows = database.execute("SELECT claimed_name, embedding FROM voice_claims").fetchall()
        database.execute("DELETE FROM voice_claims")
    stored = {row["claimed_name"]: np.frombuffer(row["embedding"], dtype=np.float32) for row in rows}
    assert all(np.count_nonzero(vector) == 1 for vector in stored.values()), "never a mix of two voices"
    return {name: int(np.argmax(vector)) for name, vector in stored.items()}


def test_a_name_is_stored_with_the_voice_that_said_it(decisions: Decisions) -> None:
    async def talk(room: Room) -> None:
        await room.ask(8, "Wir sind heute zu zweit hier", [], seconds=4.0)
        await room.ask(9, INTRODUCED, TOM, seconds=4.0)
        await room.ask(
            8, "Ich bin Lea, du darfst dir meine Stimme merken", [("introduce", {"name": "Lea"})], seconds=4.0
        )
        assert claims(room) == {"Tom": 9, "Lea": 8}

    scene(talk, decisions)


@pytest.mark.parametrize("when", ["during speech", "during identification", "before transcript", "new voice"])
def test_an_introduction_needs_the_same_person_from_speech_start(decisions: Decisions, when: str) -> None:
    async def talk(room: Room) -> None:
        if when == "new voice":
            room.store.reset_voice(room.alex.id)

        def replace() -> None:
            room.store.remove_person(room.alex.id)
            give_numbers_again(room.store, "people", room.alex.id)
            assert room.store.add_person("Alex", "adult").id == room.alex.id

        held = room.hold(9)
        await room.start_speaking()
        if when == "during speech":
            replace()
        await room.audio(9, 4.0)
        await room.stop_speaking()
        if when == "during identification":
            replace()
        await room.finish(held)
        if when == "before transcript":
            replace()
        elif when == "new voice":
            assert room.store.save_voiceprint(room.alex.id, VOICE, 1)
        decisions.next = [("introduce", {"name": "Alex"})]
        room.write("Ich bin Alex und du darfst dir meine Stimme merken")
        await room.handle()
        said = await room.acted()
        assert decisions.seen and not room.store.voice_claims() and not room.state.voice_requests._made
        assert len(said) == 1 and "noch einmal in einem ganzen Satz" in said[0]

    scene(talk, decisions)


def test_a_first_voiceprint_during_recognition_cannot_authorise_the_sentence(
    decisions: Decisions, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def talk(room: Room) -> None:
        room.store.reset_voice(room.alex.id)
        recognizer = SpeakerRecognizer.__new__(SpeakerRecognizer)
        recognizer._store = room.store
        room.state.recognizer = recognizer
        vector: np.ndarray = np.eye(16, dtype=np.float32)[room.alex.id]

        def embed(_samples: np.ndarray) -> np.ndarray:
            if room.alex.id not in room.store.voiceprints():
                room.store.save_voiceprint(room.alex.id, vector, 1)
            return vector

        monkeypatch.setattr(recognizer, "embed", embed)
        await room.ask(room.alex.id, TENNIS, [("switch_light", {})])
        assert room.alex.id in room.store.voiceprints()
        assert decisions.told[-1] == ("Gast", []) and not room.switched
        room.end()
        assert not room.quotes(room.alex)
        await room.ask(room.alex.id, "Mach das Licht an", [("switch_light", {})])
        assert room.switched == ["Alex"]

    scene(talk, decisions)


@pytest.mark.parametrize("seconds", [2.0, 4.0])
def test_an_unclear_stretch_needs_a_clear_introduction(decisions: Decisions, seconds: float) -> None:
    async def talk(room: Room) -> None:
        room.voices.unclear.add(9)
        said = await room.ask(9, INTRODUCED, TOM, seconds=seconds)
        assert not room.store.voice_claims() and not room.state.voice_requests._made
        assert len(said) == 1 and "noch einmal in einem ganzen Satz" in said[0]
        room.voices.unclear.clear()
        await room.ask(9, INTRODUCED, TOM, seconds=4.0)
        assert claims(room) == {"Tom": 9}

    scene(talk, decisions)


def test_two_unknown_voices_that_both_match_the_last_do_not_share_a_name(decisions: Decisions) -> None:
    async def talk(room: Room) -> None:
        await room.speak(8, 2.0)
        await room.speak(9, 2.0)
        await room.start_speaking()
        await room.audio(8, 1.0)
        await room.audio(9, 1.0)
        await room.stop_speaking()
        decisions.next = list(TOM)
        room.write(INTRODUCED)
        await room.handle()
        said = await room.acted()
        assert decisions.seen and not room.store.voice_claims() and not room.state.voice_requests._made
        assert len(said) == 1 and "noch einmal in einem ganzen Satz" in said[0]

    scene(talk, decisions)


@pytest.mark.parametrize("others", [[(8, 2.0)], [(8, 0.5)], [(1, 2.0)]])
def test_a_name_said_while_two_voices_speak_is_stored_for_nobody(
    decisions: Decisions, others: list[tuple[int, float]]
) -> None:
    async def talk(room: Room) -> None:
        for who, seconds in others:
            await room.speak(who, seconds)
        said = await room.ask(9, INTRODUCED, TOM, seconds=4.0)
        assert claims(room) == {} and len(said) == 1 and "noch einmal in einem ganzen Satz" in said[0]
        # The same voice in several stretches is fine.
        await room.speak(9, 2.0)
        await room.ask(9, INTRODUCED, TOM, seconds=2.0)
        assert claims(room) == {"Tom": 9}

    scene(talk, decisions)


@pytest.mark.parametrize("ends", [True, False])
def test_an_introduction_overtaken_by_someone_else_is_stored_for_nobody(
    decisions: Decisions, ends: bool
) -> None:
    async def talk(room: Room) -> None:
        deciding = decisions.hold()
        decisions.next = list(TOM)
        await room.speak(9, 4.0)
        room.write(INTRODUCED)
        await room.handle()
        while not decisions.told:  # The decision has begun.
            await asyncio.sleep(0.01)
        if ends:
            room.end()
        await room.speak(8, 4.0)
        room.write("Ich bin auch Tom, wie lustig")
        decisions.waiting = None
        await room.handle()
        deciding.set()
        await room.personal.wait_for_decisions()
        assert claims(room) == {} and not room.state.voice_requests._made

    scene(talk, decisions)


@pytest.mark.parametrize("change", ["speaking", "waiting for words", "same name", "closer match", "reset"])
def test_an_introduction_can_expire_even_before_the_next_turn(decisions: Decisions, change: str) -> None:
    async def talk(room: Room) -> None:
        deciding = decisions.hold()
        name = "Alexa" if change == "closer match" else "Alex"
        decisions.next = [("introduce", {"name": name})]
        await room.speak(9, 4.0)
        room.write(f"Ich bin {name} und du darfst dir meine Stimme merken")
        await room.handle()
        while not decisions.told:
            await asyncio.sleep(0.01)
        if change == "speaking":
            await room.start_speaking()
        elif change == "waiting for words":
            await room.speak(8, 4.0)
        elif change == "same name":
            room.store.remove_person(room.alex.id)
            give_numbers_again(room.store, "people", room.alex.id)
            assert room.store.add_person("Alex", "adult").id == room.alex.id
        elif change == "closer match":
            assert room.store.find_similar_person(name) == room.alex
            room.store.add_person(name, "adult")
        else:
            room.store.reset_voice(room.alex.id)
        deciding.set()
        await room.personal.wait_for_decisions()
        assert claims(room) == {} and not room.state.voice_requests._made

    scene(talk, decisions)


def test_a_decision_that_has_not_started_cannot_borrow_the_next_conversation(
    decisions: Decisions, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def talk(room: Room) -> None:
        async def end_before_task_starts(_person: Person | None) -> list[str]:
            if not room.state.conversation:
                room.end()
                room.store.add_memory(room.sara.id, "fact", "Mag Nelkenfalter")
            return []

        agent = room.personal._agent
        monkeypatch.setattr(agent, "source_context", end_before_task_starts)
        decisions.next = [("forget", {"what": "Nelkenfalter"})]
        await room.speak(room.sara.id)
        room.write("Vergiss die Nelkenfalter")
        await room.handle()
        await room.personal.wait_for_decisions()
        assert decisions.told == [] and "Mag Nelkenfalter" in room.facts(room.sara)

    scene(talk, decisions)


@pytest.mark.parametrize("explicit", [False, True])
def test_a_late_correction_does_not_bring_back_a_deleted_fact(decisions: Decisions, explicit: bool) -> None:
    async def talk(room: Room) -> None:
        old = room.store.add_memory(room.sara.id, "fact", "Trinkt Kaffee mit Zucker")
        deciding = decisions.hold()
        arguments: dict[str, Any] = {"text": "Trinkt Kaffee ohne Zucker", "explicit": True}
        if explicit:
            arguments["replaces"] = old.text
        decisions.next = [("remember", arguments)]
        await room.speak(room.sara.id)
        room.write("Ich trinke den Kaffee jetzt ohne Zucker")
        await room.handle()
        while not decisions.told:
            await asyncio.sleep(0.01)
        assert old.text in decisions.told[-1][1]
        room.end()
        room.state.begin_turn({"role": "user", "content": "Vergiss den Kaffee"})
        assert room.store.delete_memory(old.id)
        before = room.facts(room.sara)
        deciding.set()
        await room.personal.wait_for_decisions()
        assert room.facts(room.sara) == before

    scene(talk, decisions)


@pytest.mark.parametrize("change", ["forget", "replace"])
def test_an_old_decision_cannot_change_a_later_fact_or_quote(decisions: Decisions, change: str) -> None:
    async def talk(room: Room) -> None:
        deciding = decisions.hold()
        decisions.next = (
            [("forget", {"what": "Kaffee"})]
            if change == "forget"
            else [("remember", {"text": "Trinkt Kaffee ohne Zucker", "explicit": True})]
        )
        await room.speak(room.sara.id)
        room.write("Vergiss den Kaffee" if change == "forget" else "Ich trinke Kaffee ohne Zucker")
        await room.handle()
        while not decisions.told:
            await asyncio.sleep(0.01)
        room.end()
        room.state.begin_turn({"role": "user", "content": TENNIS})
        room.store.add_memory(room.sara.id, "fact", "Trinkt Kaffee mit Zucker")
        room.store.add_memory(room.sara.id, "summary", f"Sara sagte: «{TENNIS}»", source=QUOTED_SUMMARY)
        before = room.facts(room.sara), room.quotes(room.sara)
        deciding.set()
        await room.personal.wait_for_decisions()
        assert (room.facts(room.sara), room.quotes(room.sara)) == before

    scene(talk, decisions)


def test_a_delayed_forget_marks_the_sentence_that_asked(decisions: Decisions) -> None:
    async def talk(room: Room) -> None:
        deciding = decisions.hold()
        decisions.next = [("forget", {"what": "Kaffee"})]
        await room.speak(room.sara.id)
        room.write("Das mit dem Kaffee kannst du streichen")
        await room.handle()
        while not decisions.told:
            await asyncio.sleep(0.01)
        first = room.state.turns[-1]
        decisions.waiting = None
        room.silence += 6
        await room.turn(room.alex.id, TENNIS)
        second = room.state.turns[-1]
        deciding.set()
        await room.personal.wait_for_decisions()
        assert first.forgets and not second.forgets
        room.end()
        assert room.quotes(room.alex) == [f"Alex sagte: «{TENNIS}»"]

    scene(talk, decisions)


@pytest.mark.parametrize("change", ["edited before", "edited after", "reused"])
def test_forget_the_last_one_respects_edits_before_the_request(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    room = Room()
    registry = builtin_tools()
    store = room.store
    monkeypatch.setattr("pebbo.store.time", Mock(time=lambda: 100.0))
    args = {"text": "Mag Kaffee", "explicit": True}
    assert asyncio.run(registry.call("remember", args, ToolContext(store, room.alex, room.state))).ok
    [old] = store.facts(room.alex.id)
    if change == "edited before":
        store.update_memory(old.id, "Mag Tee")
    elif change == "reused":
        assert store.delete_memory(old.id)
        give_numbers_again(store)
        assert store.add_memory(room.alex.id, "fact", old.text).id == old.id
    asking = ToolContext(store, room.alex, room.state)
    if change == "edited after":
        store.update_memory(old.id, "Mag Tee")
    before = store.facts(room.alex.id)
    result = asyncio.run(registry.call("forget", {"what": "zuletzt"}, asking))
    if change == "edited before":
        assert result.say == "Soll ich «Mag Tee» vergessen?"
    else:
        assert not result.ok and result.outcome != "asked"
    assert store.facts(room.alex.id) == before


@pytest.mark.parametrize("deleted", [False, True])
def test_forget_the_last_one_cannot_take_a_newer_fact(deleted: bool) -> None:
    room = Room()
    registry = builtin_tools()

    def remember(text: str) -> Memory:
        context = ToolContext(room.store, room.sara, room.state)
        assert asyncio.run(registry.call("remember", {"text": text, "explicit": True}, context)).ok
        return room.store.facts(room.sara.id)[0]

    old = remember("Mag Kaffee")
    asking = ToolContext(room.store, room.sara, room.state)
    if deleted:
        assert room.store.delete_memory(old.id)
        give_numbers_again(room.store)
    new = remember("Spielt Tennis")
    assert (old.id == new.id) is deleted
    result = asyncio.run(registry.call("forget", {"what": "zuletzt"}, asking))
    if deleted:
        assert not result.ok and result.outcome != "asked"
    else:
        assert result.say == "Soll ich «Mag Kaffee» vergessen?"
    assert room.store.facts(room.sara.id) == ([new] if deleted else [new, old])


def test_removing_someone_else_keeps_the_last_fact_to_forget(decisions: Decisions) -> None:
    async def talk(room: Room) -> None:
        await room.ask(room.alex.id, TENNIS, [])
        await room.ask(room.sara.id, "Merk dir, ich trinke gern Pfefferminztee", REMEMBER)
        assert "Trinkt gern Pfefferminztee" in room.facts(room.sara)
        room.store.remove_person(room.alex.id)
        said = await room.ask(room.sara.id, "Vergiss das bitte wieder", [("forget", {"what": "zuletzt"})])
        assert said == ["Soll ich «Trinkt gern Pfefferminztee» vergessen?"]
        await room.agree_to_forget(room.sara.id, "Trinkt gern Pfefferminztee")
        assert "Trinkt gern Pfefferminztee" not in room.facts(room.sara)

    scene(talk, decisions)


def test_a_decision_of_an_ended_conversation_leaves_the_facts_of_the_next_one_alone(
    decisions: Decisions,
) -> None:
    async def talk(room: Room) -> None:
        deciding = decisions.hold()
        decisions.next = [("forget", {"what": "zuletzt"}), *REMEMBER]
        await room.speak(room.sara.id)
        room.write("Vergiss das, und ich trinke gern Pfefferminztee")
        await room.handle()
        while not decisions.told:
            await asyncio.sleep(0.01)
        room.end()
        # The next conversation has a fact and a sentence of its own.
        fact = room.store.add_memory(room.sara.id, "fact", "Mag Nelkenfalter")
        said = sentences.begin(room.state.sentences, "Merk dir das", room.sara.id)
        said.note(fact)
        said.settle()
        turn = room.state.begin_turn({"role": "user", "content": TENNIS})
        deciding.set()
        await room.personal.wait_for_decisions()
        assert "Mag Nelkenfalter" in room.facts(room.sara), "not the last thing they meant"
        assert "Trinkt gern Pfefferminztee" in room.facts(room.sara), "asked for before the end"
        assert said.memories == [fact] and not turn.forgets

    scene(talk, decisions)


def test_several_sentences_from_before_the_end_belong_to_nobody(decisions: Decisions) -> None:
    async def talk(room: Room) -> None:
        await room.turn(room.sara.id, COFFEE)
        for _ in range(2):
            await room.speak(room.sara.id)
        room.end()  # Neither sentence is transcribed yet.
        room.silence += 6  # So the voice itself is surely a guest's.
        await room.speak(8)
        # Each becomes a turn of its own, while someone else is the last one who spoke.
        for text in (TENNIS, SAID):
            room.state.words_arrived(text, False)
            room.context.add_message({"role": "user", "content": text})
            await room.handle()
            await room.answer()
            assert room.conversation() == [text] and "nicht sicher erkannt" in room.told()
        room.write("Wer hat hier gesprochen?")
        await room.handle()
        await room.answer()
        await room.turn(8, "Was wurde hier gesagt?")
        assert room.conversation() == ["Was wurde hier gesagt?"]
        await room.personal.wait_for_decisions()
        room.silence += 6
        await room.ask(room.sara.id, "Mach das Licht an", [("switch_light", {})])
        assert decisions.told[-1][0] == "Sara" and room.conversation() == ["Mach das Licht an"]

    assert scene(talk, decisions).switched == ["Sara"]
