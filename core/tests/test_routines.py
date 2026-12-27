"""Routines: teaching through tools, triggers, conditions, actions, limits and the run log."""

import asyncio
import contextlib
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from clients import local_client
from known_presence import everyone_away
from number_reuse import give_numbers_again

from pebbo import clock
from pebbo.app import create_app
from pebbo.presence import PresenceService
from pebbo.reminders import ReminderScheduler
from pebbo.routines.engine import NOT_APPROVED, Firing, RoutineEngine, RoutineScheduler, StateChange
from pebbo.routines.model import RoutineError, describe, parse_weekdays
from pebbo.routines.storage import Routine, RoutineBook, RoutineRun, routine_book
from pebbo.routines.sun import sun_times
from pebbo.store import Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.registry import (
    OWNER_ONLY,
    Consent,
    Preview,
    Tool,
    ToolContext,
    ToolRegistry,
    ToolResult,
)
from pebbo.voice.session import ConversationState

# A Monday.
MONDAY = datetime(2026, 11, 23, tzinfo=clock.timezone())


@pytest.fixture
def store() -> Store:
    return Store(":memory:")


class Speaker:
    def __init__(self) -> None:
        self.said: list[str] = []

    async def __call__(self, text: str, _allowed: Callable[[], bool]) -> bool:
        self.said.append(text)
        return True


class FakeSource:
    """A device state source like a smart home hub."""

    def __init__(self, states: dict[str, str]) -> None:
        self.states = states
        self._listeners: list[Callable[[StateChange], None]] = []

    async def get_state(self, entity: str) -> str | None:
        return self.states.get(entity)

    def subscribe(self, listener: Callable[[StateChange], None]) -> None:
        self._listeners.append(listener)

    def change(self, entity: str, new: str) -> None:
        old = self.states.get(entity)
        self.states[entity] = new
        for listener in self._listeners:
            listener(StateChange(entity, old, new))


class Lights:
    """A fake smart home tool that switches lights off."""

    def __init__(self) -> None:
        self.calls: list[tuple[str | None, dict[str, Any]]] = []

    async def __call__(self, context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
        self.calls.append((context.person.name if context.person else None, arguments))
        return ToolResult("Ich habe drei Lichter ausgeschaltet.", outcome="switched")


def registry_with_lights(lights: Lights) -> ToolRegistry:
    registry = builtin_tools()
    registry.register(Tool("lights_off", "Schaltet Lichter aus.", {"type": "object"}, lights))
    return registry


# One conversation per person and test, as if each person used their own phone.
_conversations: dict[tuple[Store, int | None], ConversationState] = {}


def conversation(store: Store, person: Person | None) -> ConversationState:
    key = (store, person.id if person else None)
    return _conversations.setdefault(
        key, ConversationState(store, recognizer=None, person=person, by_phone=True)
    )


async def agrees(_action: str) -> Consent:
    return "given"


def call(
    registry: ToolRegistry, store: Store, person: Person | None, tool: str, **arguments: Any
) -> ToolResult:
    """Call a tool as the action agent does, for a person who clearly wants it."""
    context = ToolContext(store, person, conversation(store, person), agrees, utterance="Ja, bitte.")
    return asyncio.run(registry.call(tool, arguments, context))


def at(day: datetime, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return day.replace(hour=hour, minute=minute, second=second)


def ran(engine: RoutineEngine, routine: Routine, moment: datetime) -> RoutineRun:
    run = asyncio.run(engine.run(routine, Firing("Test"), moment))
    assert run is not None
    return run


def active_routine(store: Store, person: Person, **overrides: Any) -> Routine:
    fields: dict[str, Any] = {
        "trigger": {"type": "time", "at": "07:00", "weekdays": []},
        "conditions": [],
        "actions": [{"type": "say", "text": "Guten Morgen"}],
        "cooldown_minutes": 0,
        "daily_limit": 5,
        "status": "active",
    }
    fields.update(overrides)
    book = routine_book(store)
    routine = book.add(
        person.id,
        fields.pop("name", "Test"),
        "",
        fields.pop("trigger"),
        fields.pop("conditions"),
        fields.pop("actions"),
        **fields,
    )
    # It is older than the simulated days here. A time before its last change would not start it.
    db, lock = store.extension("")
    with lock, db:
        db.execute("UPDATE routines SET changed_at = 0 WHERE id = ?", (routine.id,))
    return replace(routine, changed_at=0)


def test_teaching_creates_a_draft_that_needs_a_yes(store: Store) -> None:
    registry = builtin_tools()
    alex = store.add_person("Alex", "owner")

    draft = call(
        registry,
        store,
        alex,
        "teach_routine",
        name="Guten Morgen",
        trigger={"type": "time", "at": "7 Uhr", "weekdays": ["werktags"]},
        actions=[{"type": "say", "text": "Guten Morgen"}],
    )

    assert draft.outcome == "draft"
    assert draft.say == (
        "Ich habe verstanden: Montag bis Freitag um 07:00 sage ich «Guten Morgen». "
        "Soll ich die Routine so speichern?"
    )
    book = routine_book(store)
    assert [r.status for r in book.routines()] == ["draft"]

    changed = call(
        registry,
        store,
        alex,
        "teach_routine",
        name="Guten Morgen",
        trigger={"type": "time", "at": "08:00"},
        actions=[{"type": "say", "text": "Guten Morgen"}],
    )
    assert "Jeden Tag um 08:00" in changed.say
    assert len(book.routines()) == 1, "a correction replaces the open draft"

    confirmed = call(registry, store, alex, "confirm_routine")
    assert confirmed.outcome == "active"
    assert [r.status for r in book.routines()] == ["active"]
    assert call(registry, store, alex, "confirm_routine").outcome == "missing"


def test_guests_cannot_teach_and_unclear_routines_ask_back(store: Store) -> None:
    registry = builtin_tools()
    alex = store.add_person("Alex", "owner")

    assert (
        call(registry, store, None, "teach_routine", name="x", trigger={"type": "time"}).outcome == "denied"
    )
    missing_time = call(
        registry, store, alex, "teach_routine", name="x", trigger={"type": "time"}, actions=[]
    )
    assert missing_time.say == "Um welche Uhrzeit soll das passieren?"
    unknown_tool = call(
        registry,
        store,
        alex,
        "teach_routine",
        name="x",
        trigger={"type": "leave", "who": "ich"},
        actions=[{"type": "tool", "tool": "unlock_door"}],
    )
    assert unknown_tool.outcome == "incomplete" and "unlock_door" in unknown_tool.say
    assert routine_book(store).routines() == []


def test_routines_watching_others_or_using_owner_tools_need_the_owner(store: Store) -> None:
    lights = Lights()
    registry = registry_with_lights(lights)
    registry.register(
        Tool(
            "disarm_alarm",
            "Schaltet den Alarm aus.",
            {"type": "object"},
            lights,
            permission="owner",
            preview=lambda _arguments: Preview("den Alarm ausschalten"),
        )
    )
    alex = store.add_person("Alex", "owner")
    mia = store.add_person("Mia", "child")

    draft = call(
        registry,
        store,
        mia,
        "teach_routine",
        name="Alex kommt",
        trigger={"type": "arrive", "who": "Alex"},
        actions=[{"type": "say", "text": "Hallo Alex"}],
    )
    assert "muss sie danach der Besitzer im Kontrollzentrum freigeben" in draft.say
    waiting = call(registry, store, mia, "confirm_routine")
    assert waiting.outcome == "waiting"
    routine = routine_book(store).routines()[0]
    assert routine.status == "draft" and routine.waiting_for_owner

    client = local_client(create_app(store=store))
    shown = client.get("/api/control/routines").json()[0]
    decision = {"status": "active", "version": shown["version"]}
    approved = client.post(f"/api/control/routines/{routine.id}/status", json=decision).json()
    assert approved["status"] == "active"
    assert routine_book(store).routine(routine.id).approved_by == alex.id  # type: ignore[union-attr]

    call(
        registry,
        store,
        alex,
        "teach_routine",
        name="Alarm aus",
        trigger={"type": "arrive", "who": "ich"},
        actions=[{"type": "tool", "tool": "disarm_alarm"}],
    )
    assert call(registry, store, alex, "confirm_routine").outcome == "active", (
        "the owner approves own routines"
    )


def test_time_trigger_fires_once_on_the_right_days(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    active_routine(store, alex, trigger={"type": "time", "at": "07:00", "weekdays": [0, 1, 2, 3, 4]})
    speaker = Speaker()
    scheduler = RoutineScheduler(store, builtin_tools(), speaker, PresenceService())

    async def run() -> list[int]:
        counts = []
        for moment in (
            at(MONDAY, 6, 59, 58),
            at(MONDAY, 7, 0, 3),
            at(MONDAY, 7, 0, 8),
            at(MONDAY + timedelta(days=5), 6, 59),
            at(MONDAY + timedelta(days=5), 7, 1),
        ):
            counts.append(len(await scheduler.tick(moment)))
        return counts

    assert asyncio.run(run()) == [0, 1, 0, 0, 0]
    assert speaker.said == ["Guten Morgen"]
    run_log = routine_book(store).runs()
    assert [(r.result, r.trigger) for r in run_log] == [("done", "Montag bis Freitag um 07:00")]
    assert run_log[0].actions == [{"text": "sage ich «Guten Morgen»", "ok": True, "outcome": "spoken"}]


def test_a_missed_time_after_a_long_sleep_is_skipped(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    active_routine(store, alex)
    scheduler = RoutineScheduler(store, builtin_tools(), Speaker(), PresenceService())

    async def run() -> int:
        await scheduler.tick(at(MONDAY, 5))
        return len(await scheduler.tick(at(MONDAY, 9)))

    assert asyncio.run(run()) == 0


def test_cooldown_and_daily_limit(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    presence = PresenceService(away_after=60)
    active_routine(
        store, alex, trigger={"type": "arrive", "who": "anyone"}, cooldown_minutes=30, daily_limit=2
    )
    scheduler = RoutineScheduler(store, builtin_tools(), Speaker(), presence)
    start = at(MONDAY, 12)

    async def visit(person: Person, moment: datetime) -> list[str]:
        presence.heard(person.id, moment.timestamp())
        runs = await scheduler.tick(moment)
        await scheduler.tick(moment + timedelta(minutes=2))  # nobody heard: they leave again
        return [run.result for run in runs]

    async def run() -> list[list[str]]:
        return [
            await visit(alex, start),
            await visit(sara, start + timedelta(minutes=10)),
            await visit(alex, start + timedelta(minutes=40)),
            await visit(sara, start + timedelta(minutes=80)),
        ]

    assert asyncio.run(run()) == [["done"], ["cooldown"], ["done"], ["limit"]]


def test_conditions_are_checked_and_logged(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    presence = PresenceService(away_after=600)
    source = FakeSource({"light.flur": "on"})
    engine = RoutineEngine(store, builtin_tools(), Speaker(), presence, [source])
    routine = active_routine(
        store,
        alex,
        conditions=[
            {"type": "weekday", "days": [0]},
            {"type": "time_window", "from": "18:00", "to": "23:00"},
            {"type": "nobody_home"},
            {"type": "device_state", "entity": "light.flur", "state": "on"},
        ],
    )
    evening = at(MONDAY, 19)
    everyone_away(store, presence)

    assert ran(engine, routine, evening).result == "done"
    presence.heard(sara.id, evening.timestamp())
    skipped = ran(engine, routine, evening)
    assert skipped.result == "skipped"
    assert skipped.conditions == [
        {"text": "es Montag ist", "ok": True},
        {"text": "es zwischen 18:00 und 23:00 ist", "ok": True},
        {"text": "niemand mehr da ist", "ok": False},
        {"text": "light.flur «on» ist", "ok": True},
    ]
    assert skipped.actions == []
    assert asyncio.run(engine.check({"type": "person_home", "who": sara.id}, evening))
    assert asyncio.run(engine.check({"type": "person_away", "who": alex.id}, evening))
    assert not asyncio.run(
        engine.check({"type": "time_window", "from": "18:00", "to": "23:00"}, at(MONDAY, 9))
    )
    assert asyncio.run(engine.check({"type": "time_window", "from": "22:00", "to": "06:00"}, at(MONDAY, 2)))
    assert not asyncio.run(engine.check({"type": "outside_quiet_hours"}, at(MONDAY, 23)))


def test_actions_call_tools_with_the_runners_permissions_and_report(store: Store) -> None:
    lights = Lights()
    registry = registry_with_lights(lights)
    registry.register(Tool("lock", "Schliesst ab.", {"type": "object"}, lights, permission="owner"))
    alex = store.add_person("Alex", "owner")
    mia = store.add_person("Mia", "child")
    speaker = Speaker()
    engine = RoutineEngine(store, registry, speaker, PresenceService())
    routine = active_routine(
        store,
        mia,
        actions=[
            {"type": "tool", "tool": "lights_off", "arguments": {"area": "alle"}},
            {"type": "remind", "text": "Zähne putzen", "in_minutes": 5},
            {"type": "tool", "tool": "lock", "arguments": {}},
        ],
        report=True,
    )
    noon = at(MONDAY, 12)

    run = ran(engine, routine, noon)

    assert lights.calls == [("Mia", {"area": "alle"})], "an owner-only tool is refused to Mia"
    assert run.result == "partial"
    assert [a["outcome"] for a in run.actions] == ["switched", "planned", "denied"]
    assert run.actions[2]["ok"] is False
    reminder = store.reminders(mia.id)[0]
    assert reminder.text == "Zähne putzen" and reminder.due_at == noon.timestamp() + 300
    assert speaker.said == ["Ich habe drei Lichter ausgeschaltet."]
    assert OWNER_ONLY not in speaker.said

    routine_book(store).activate(routine, approved_by=alex.id)
    approved = routine_book(store).routine(routine.id)
    assert approved is not None
    ran(engine, approved, noon)
    assert lights.calls[-1] == ("Alex", {}), "after the owner's approval it runs with the owner's permissions"


def test_routines_stay_quiet_in_quiet_hours_and_without_a_connected_pebbo(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    routine = active_routine(store, alex)
    speaker = Speaker()

    night = ran(RoutineEngine(store, builtin_tools(), speaker), routine, at(MONDAY, 23))
    alone = ran(RoutineEngine(store, builtin_tools(), None), routine, at(MONDAY, 12))

    assert speaker.said == []
    assert night.actions[0]["outcome"] == "quiet hours" and night.result == "done"
    assert alone.actions[0]["outcome"] == "no Pebbo connected" and alone.result == "failed"


def test_leaving_last_and_device_triggers(store: Store) -> None:
    lights = Lights()
    alex = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    presence = PresenceService(away_after=600)
    scheduler = RoutineScheduler(store, registry_with_lights(lights), Speaker(), presence)
    source = FakeSource({"binary_sensor.door": "off"})
    scheduler.add_state_source(source)
    active_routine(
        store,
        alex,
        name="Lichter aus",
        trigger={"type": "leave", "who": "last"},
        actions=[{"type": "tool", "tool": "lights_off", "arguments": {}}],
    )
    door = active_routine(
        store,
        alex,
        name="Tür",
        trigger={"type": "device", "entity": "binary_sensor.door", "to": "on"},
        actions=[{"type": "say", "text": "Die Tür ist offen"}],
    )
    noon = at(MONDAY, 12)

    async def run() -> list[list[str]]:
        presence.heard(alex.id, noon.timestamp())
        presence.heard(sara.id, (noon + timedelta(minutes=5)).timestamp())
        steps = [
            await scheduler.tick(noon + timedelta(minutes=6)),
            await scheduler.tick(noon + timedelta(minutes=11)),  # Alex leaves, Sara is still there
            await scheduler.tick(noon + timedelta(minutes=16)),  # Sara leaves last
        ]
        source.change("binary_sensor.door", "on")
        steps.append(await scheduler.tick(noon + timedelta(minutes=17)))
        source.change("binary_sensor.door", "off")
        steps.append(await scheduler.tick(noon + timedelta(minutes=18)))
        return [[run.trigger for run in runs] for runs in steps]

    assert asyncio.run(run()) == [[], [], ["Sara geht"], ["binary_sensor.door: off → on"], []]
    assert len(lights.calls) == 1
    assert routine_book(store).runs(door.id)[0].result == "done"


def test_trying_a_routine_only_shows_what_it_would_do(store: Store) -> None:
    registry = builtin_tools()
    alex = store.add_person("Alex", "owner")
    speaker = Speaker()
    call(
        registry,
        store,
        alex,
        "teach_routine",
        name="Feierabend",
        trigger={"type": "time", "at": "18:00"},
        actions=[{"type": "say", "text": "Feierabend!"}, {"type": "remind", "text": "Sport"}],
    )

    tried = call(registry, store, alex, "test_routine")

    assert (
        tried.say
        == "Wenn «Feierabend» jetzt liefe, würde ich «Feierabend!» sagen und dich an «Sport» erinnern. "
        "Noch ist sie nicht gespeichert. Soll ich die Routine so speichern?"
    )
    assert speaker.said == [] and store.reminders() == []
    run = routine_book(store).runs()[0]
    assert run.dry_run and run.result == "test"


def test_list_pause_resume_and_discard_by_voice(store: Store) -> None:
    registry = builtin_tools()
    alex = store.add_person("Alex", "owner")
    active_routine(store, alex, name="Guten Morgen")
    active_routine(store, alex, name="Lichter aus beim Gehen", trigger={"type": "leave", "who": alex.id})

    listing = call(registry, store, alex, "list_routines")
    assert listing.say.startswith("Du hast 2 Routinen.") and "«Lichter aus beim Gehen»" in listing.say
    assert "Jeden Tag, wenn du gehst" in listing.say
    assert call(registry, store, alex, "pause_routine", name="Lichter").outcome == "paused"
    assert "(pausiert)" in call(registry, store, alex, "list_routines").say
    assert call(registry, store, alex, "pause_routine", name="Lichter", resume=True).outcome == "active"
    asked = call(registry, store, alex, "discard_routine", name="Guten Morgen")
    assert asked.outcome == "asked" and asked.say.endswith("Soll ich «Guten Morgen» wirklich löschen?")
    assert len(routine_book(store).routines()) == 2, "deleting cannot be undone, so Pebbo asks first"
    assert call(registry, store, alex, "confirm_routine").outcome == "deleted"
    assert [r.name for r in routine_book(store).routines()] == ["Lichter aus beim Gehen"]


def test_teaching_points_out_a_routine_with_the_same_trigger(store: Store) -> None:
    registry = builtin_tools()
    alex = store.add_person("Alex", "owner")
    active_routine(store, alex, name="Wecker")

    draft = call(
        registry,
        store,
        alex,
        "teach_routine",
        name="Kaffee",
        trigger={"type": "time", "at": "07:00"},
        actions=[{"type": "say", "text": "Kaffee?"}],
    )

    assert "Achtung, «Wecker» startet auch dann." in draft.say


def test_weekdays_and_descriptions(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")

    assert parse_weekdays(["Mo", "Mi", "Fr"]) == [0, 2, 4]
    assert parse_weekdays("werktags") == [0, 1, 2, 3, 4]
    assert parse_weekdays(["Samstag", "Sonntag"]) == [5, 6]
    assert parse_weekdays([1, 7]) == [0, 6]
    assert parse_weekdays("täglich") == []
    with pytest.raises(RoutineError):
        parse_weekdays(["Blumentag"])
    text = describe(
        {"type": "leave", "who": alex.id},
        [{"type": "nobody_home"}, {"type": "person_away", "who": sara.id}],
        [{"type": "say", "text": "Tschüss"}, {"type": "remind", "text": "Schlüssel", "in_minutes": 0}],
        True,
        store,
        alex,
    )
    assert text == (
        "Jeden Tag, wenn du gehst und niemand mehr da ist und Sara weg ist, sage ich «Tschüss» und erinnere "
        "dich an «Schlüssel». Danach sage ich, was ich getan habe."
    )


def test_sun_times_are_plausible_for_zurich() -> None:
    zone = clock.timezone()
    sunrise, sunset = sun_times(datetime(2026, 6, 21).date(), 47.37, 8.54, zone)

    assert sunrise is not None and sunset is not None
    assert abs((sunrise - datetime(2026, 6, 21, 5, 30, tzinfo=zone)).total_seconds()) < 10 * 60
    assert abs((sunset - datetime(2026, 6, 21, 21, 26, tzinfo=zone)).total_seconds()) < 10 * 60


def test_sun_triggers_need_a_location(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    registry = builtin_tools()
    alex = store.add_person("Alex", "owner")
    monkeypatch.delenv("PEBBO_LATITUDE", raising=False)

    refused = call(
        registry,
        store,
        alex,
        "teach_routine",
        name="x",
        trigger={"type": "sunset"},
        actions=[{"type": "say", "text": "x"}],
    )
    assert "Standort" in refused.say

    monkeypatch.setenv("PEBBO_LATITUDE", "47.37")
    monkeypatch.setenv("PEBBO_LONGITUDE", "8.54")
    taught = call(
        registry,
        store,
        alex,
        "teach_routine",
        name="Abend",
        trigger={"type": "sunset", "offset_minutes": -15},
        actions=[{"type": "say", "text": "Die Sonne geht unter"}],
    )
    assert "Jeden Tag 15 Minuten vor Sonnenuntergang sage ich" in taught.say


def test_control_api_lists_tests_and_deletes_routines(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    routine = active_routine(store, alex, name="Guten Morgen")
    client = local_client(create_app(store=store))

    listed = client.get("/api/control/routines").json()
    assert listed[0]["description"] == (
        "Jeden Tag um 07:00 sage ich «Guten Morgen». Sie darf sofort wieder laufen. "
        "Sie läuft höchstens 5-mal am Tag."
    )
    decision = {"status": "paused", "version": listed[0]["version"]}
    paused = client.post(f"/api/control/routines/{routine.id}/status", json=decision).json()
    assert paused["status"] == "paused"
    tested = client.post(f"/api/control/routines/{routine.id}/test").json()
    assert tested["run"]["result"] == "test" and "würde ich «Guten Morgen» sagen" in tested["say"]
    runs = client.get("/api/control/routine-runs", params={"routine_id": routine.id}).json()
    assert [run["result"] for run in runs] == ["test"]
    shown = {"version": paused["version"]}
    assert client.delete(f"/api/control/routines/{routine.id}", params=shown).status_code == 204
    assert client.get("/api/control/routines").json() == []
    assert client.delete(f"/api/control/routines/{routine.id}", params=shown).status_code == 404


def test_the_action_agent_passes_only_words_and_the_structurer_fills_the_routine(store: Store) -> None:
    from pebbo.routines.structure import RoutineRequest

    requests: list[RoutineRequest] = []

    async def structure(request: RoutineRequest, schema: dict[str, Any]) -> dict[str, Any] | None:
        requests.append(request)
        assert schema["name"] == "teach_routine" and "trigger" in schema["parameters"]["properties"]
        if "kaputt" in request.text:
            return None
        hour = "08:00" if request.draft else "07:00"
        return {
            "name": "Guten Morgen",
            "trigger": {"type": "time", "at": hour},
            "actions": [{"type": "tool", "tool": "lights_off", "arguments": {}}],
        }

    registry = builtin_tools(structure)
    registry.register(Tool("lights_off", "Schaltet Lichter aus. Mit Raum.", {"type": "object"}, Lights()))
    alex = store.add_person("Alex", "owner")
    short = next(s for s in registry.schemas() if s["function"]["name"] == "teach_routine")
    assert list(short["function"]["parameters"]["properties"]) == ["text"]

    draft = call(registry, store, alex, "teach_routine", text="Jeden Tag um sieben Licht aus")
    assert draft.outcome == "draft" and "07:00" in draft.say
    assert requests[0].person == "Alex" and requests[0].draft == ""
    assert ("lights_off", "Schaltet Lichter aus") in requests[0].tools
    assert not any(name == "teach_routine" for name, _ in requests[0].tools)

    changed = call(registry, store, alex, "teach_routine", text="lieber um acht")
    assert "08:00" in changed.say and "07:00" in requests[1].draft
    assert len(routine_book(store).routines()) == 1

    failed = call(registry, store, alex, "teach_routine", text="kaputt")
    assert failed.outcome == "incomplete" and not failed.ok


def test_decisions_and_summaries_reach_compute_devices_on_the_home_network() -> None:
    from pytest_socket import SocketConnectBlockedError

    from pebbo.voice.ollama_setup import llm_request

    with pytest.raises(ValueError):
        llm_request("http://8.8.8.8:11434/v1", "/v1/chat/completions", {}, 1)
    with pytest.raises(ValueError):
        llm_request("ftp://192.168.1.30", "/v1/chat/completions", {}, 1)
    # A home network address is accepted; the test network guard then refuses the connection.
    with pytest.raises(SocketConnectBlockedError):
        llm_request("http://192.168.1.30:11434/v1", "/v1/chat/completions", {}, 1)


def test_tool_actions_are_read_back_in_words_without_empty_arguments(store: Store) -> None:
    lights = Lights()
    registry = registry_with_lights(lights)
    alex = store.add_person("Alex", "owner")
    assert call(registry, store, alex, "discard_routine").outcome == "ambiguous"

    draft = call(
        registry,
        store,
        alex,
        "teach_routine",
        name="Licht",
        trigger={"type": "time", "at": "22:00"},
        actions=[
            {
                "type": "tool",
                "tool": "lights_off",
                "arguments": {"area": "", "domain": ["light"]},
                "spoken": "alle Lichter ausschalten",
            },
            {"type": "say", "spoken": "Gute Nacht"},
        ],
    )
    assert "werde ich alle Lichter ausschalten" in draft.say and "«Gute Nacht»" in draft.say
    routine = routine_book(store).routines()[0]
    assert routine.actions[0]["arguments"] == {"domain": ["light"]}


def test_device_routines_get_the_device_list_fitting_arguments_and_proper_german(store: Store) -> None:
    # Seen with the real model: floor "Geschoss", domain "light" instead of a list, and
    # "werde ich Licht in der Küche an" read back, then "würde ich Licht in der Küche an werde".
    from pebbo.routines.structure import RoutineRequest, prompt
    from pebbo.tools.registry import ContextSource

    requests: list[RoutineRequest] = []

    async def structure(request: RoutineRequest, _schema: dict[str, Any]) -> dict[str, Any] | None:
        requests.append(request)
        arguments = {"name": "Küchenlicht", "floor": "Geschoss", "domain": "light", "color": "rot"}
        return {
            "name": "Küche_morgens",
            "trigger": {"type": "time", "at": "07:30"},
            "actions": [
                {"type": "tool", "tool": "turn_on", "arguments": arguments, "spoken": "Licht in der Küche an"}
            ],
        }

    async def devices(_context: Any) -> str:
        return "Geräte im Haus:\n- Bereich Küche:\n  - Küchenlicht: aus"

    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "floor": {"type": "string"},
            "domain": {"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "null"}]},
        },
    }
    registry = builtin_tools(structure)
    registry.register(Tool("turn_on", "Schaltet ein.", schema, Lights()))
    registry.add_context(ContextSource("mcp:Test", devices))
    alex = store.add_person("Alex", "owner")

    draft = call(registry, store, alex, "teach_routine", text="Jeden Morgen um halb acht Küchenlicht an")
    # The model's own words, with the tool and what they leave out of the real call.
    assert (
        "werde ich Licht in der Küche anschalten («turn_on», name: Küchenlicht, floor: Geschoss, "
        "domain: light)." in draft.say
    )
    assert requests[0].devices == ["Geräte im Haus:\n- Bereich Küche:\n  - Küchenlicht: aus"]
    assert "  - Küchenlicht: aus" in prompt(requests[0])
    routine = routine_book(store).routines()[0]
    assert routine.actions[0]["arguments"] == {
        "name": "Küchenlicht",
        "floor": "Geschoss",
        "domain": ["light"],
    }
    assert routine.name == "Küche morgens"
    tested = call(registry, store, alex, "test_routine", name="Küche morgens")
    assert "würde ich Licht in der Küche anschalten («turn_on», name: Küchenlicht" in tested.say


# People who leave during a run -------------------------------------------------------------


def replace_person(store: Store, person: Person) -> Person:
    """Someone new gets the number of a person who was removed."""
    store.remove_person(person.id)
    give_numbers_again(store)
    new = store.add_person("Noah", person.role)
    assert new.id == person.id
    return new


@pytest.mark.parametrize("leaves", ["nobody", "teacher", "approver"])
def test_no_later_step_runs_for_someone_who_got_the_number(store: Store, leaves: str) -> None:
    owner = store.add_person("Sara", "owner") if leaves != "approver" else None
    mia = store.add_person("Mia", "adult")
    owner = owner or store.add_person("Sara", "owner")
    book, said = routine_book(store), []
    routine = active_routine(
        store,
        mia,
        actions=[
            {"type": "say", "text": "Hallo"},
            {"type": "remind", "text": "Geheim"},
            {"type": "say", "text": "Mia hat ein Geheimnis"},
        ],
        needs_owner=leaves == "approver",
        status="draft",
    )
    active = book.activate(routine, owner.id if leaves == "approver" else None)
    assert active is not None

    async def speak(text: str, _allowed: Callable[[], bool]) -> bool:
        said.append(text)
        if len(said) == 1 and leaves != "nobody":
            replace_person(store, mia if leaves == "teacher" else owner)
        return True

    run = asyncio.run(
        RoutineEngine(store, builtin_tools(), speak).run(active, Firing("Test"), at(MONDAY, 12))
    )

    if leaves == "nobody":
        assert said == ["Hallo", "Mia hat ein Geheimnis"] and len(store.reminders(mia.id)) == 1
        return
    assert said == ["Hallo"] and store.reminders() == []
    # The routine goes with the person who taught it, and with it the log of its run.
    assert (run is None) == (leaves == "teacher")
    if run is not None:
        assert [step["outcome"] for step in run.actions] == ["spoken", "no person", "no person"]


@pytest.mark.parametrize("leaves", [False, True])
def test_a_report_ends_with_the_person_it_is_about(store: Store, leaves: bool) -> None:
    mia = store.add_person("Mia", "adult")

    async def read_calendar(_context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        if leaves:
            replace_person(store, mia)
        return ToolResult("Mia hat um neun einen Arzttermin.")

    registry, speaker = ToolRegistry(), Speaker()
    registry.register(Tool("read_calendar", "Liest Termine.", {"type": "object"}, read_calendar))
    steps = [{"type": "tool", "tool": "read_calendar", "arguments": {}}]
    routine = active_routine(store, mia, actions=steps, report=True)

    asyncio.run(RoutineEngine(store, registry, speaker).run(routine, Firing("Test"), at(MONDAY, 12)))

    assert speaker.said == ([] if leaves else ["Mia hat um neun einen Arzttermin."])


def voice_removed(store: Store, person: Person) -> None:
    store.reset_voice(person.id)


def recognition_switched_off(store: Store, person: Person) -> None:
    store.withdraw_voice(person.id)


@pytest.mark.parametrize("ends", [None, replace_person, voice_removed, recognition_switched_off])
@pytest.mark.parametrize("report", [False, True], ids=["words", "report"])
def test_words_are_not_said_in_a_further_conversation_once_their_person_is_gone(
    store: Store, ends: Callable[[Store, Person], object] | None, report: bool
) -> None:
    mia = store.add_person("Mia", "adult")
    announcements, said = ReminderScheduler(store), []

    async def first(text: str) -> bool:
        said.append(("first", text))
        if ends is not None:
            ends(store, mia)
        return True

    async def second(text: str) -> bool:
        said.append(("second", text))
        return True

    async def read_calendar(_context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        return ToolResult("Mia hat um neun einen Arzttermin.")

    announcements.connect(first)
    announcements.connect(second)
    registry = ToolRegistry()
    registry.register(Tool("read_calendar", "Liest Termine.", {"type": "object"}, read_calendar))
    words = "Mia hat um neun einen Arzttermin."
    step: dict[str, Any] = {"type": "say", "text": words}
    if report:
        step = {"type": "tool", "tool": "read_calendar", "arguments": {}}
    routine = active_routine(store, mia, actions=[step], report=report)

    engine = RoutineEngine(store, registry, announcements.announce)
    asyncio.run(engine.run(routine, Firing("Test"), at(MONDAY, 12)))

    assert said == [("first", words), ("second", words)][: 2 if ends is None else 1]


@pytest.mark.parametrize("connected", [False, True], ids=["alone", "connected"])
@pytest.mark.parametrize("ends", [None, voice_removed, recognition_switched_off])
def test_words_nobody_heard_name_why(
    store: Store, ends: Callable[[Store, Person], object] | None, connected: bool
) -> None:
    mia = store.add_person("Mia", "adult")
    announcements, said = ReminderScheduler(store), []

    async def conversation(text: str) -> bool:
        said.append(text)
        return True

    async def speak(text: str, allowed: Callable[[], bool]) -> bool:
        # Another thread can change the person after the step began.
        if ends is not None:
            ends(store, mia)
        return await announcements.announce(text, allowed)

    if connected:
        announcements.connect(conversation)
    routine = active_routine(store, mia, actions=[{"type": "say", "text": "Hallo"}])

    async def play() -> RoutineRun | None:
        run = await RoutineEngine(store, ToolRegistry(), speak).run(routine, Firing("Test"), at(MONDAY, 12))
        await settled()
        return run

    run = asyncio.run(play())

    spoken = ends is None and connected
    assert said == (["Hallo"] if spoken else []) and run is not None
    reason = "no person" if ends is not None else "spoken" if connected else "no Pebbo connected"
    assert (run.actions[0]["ok"], run.actions[0]["outcome"]) == (spoken, reason)


Heard = bool | None | Exception


def saying(
    store: Store, *conversations: Heard, begun: list[str] | None = None
) -> tuple[ReminderScheduler, asyncio.Event]:
    """Conversations that have said something once the event is set: whether it was heard, or an error.
    One that is ``None`` never gets there."""
    announcements, ended = ReminderScheduler(store), asyncio.Event()

    def conversation(heard: Heard) -> Any:
        async def speak(text: str) -> bool:
            if begun is not None:
                begun.append(text)
            await (asyncio.Event() if heard is None else ended).wait()
            if isinstance(heard, Exception):
                raise heard
            return bool(heard)

        return speak

    for heard in conversations:
        announcements.connect(conversation(heard))
    return announcements, ended


def outcomes(book: RoutineBook) -> list[str]:
    return [step["outcome"] for step in book.runs()[0].actions]


async def settled() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


@pytest.mark.parametrize(
    ("heard", "outcome"),
    [
        ([False], "not heard"),
        ([False, False], "not heard"),
        ([False, True], "spoken"),
        # One that never ends says nothing about what was heard elsewhere, and neither does an error.
        ([None, True], "spoken"),
        ([RuntimeError("synthetic failure"), True], "spoken"),
        ([True, RuntimeError("synthetic failure")], "spoken"),
        ([RuntimeError("synthetic failure")], "not heard"),
    ],
    ids=str,
)
def test_the_run_log_says_whether_the_words_were_heard(
    store: Store, heard: list[Heard], outcome: str
) -> None:
    """The words begin before the next step, and the run ends without waiting for them. What became of
    them is filled in later."""
    mia = store.add_person("Mia", "adult")
    tool = {"type": "tool", "tool": "act", "arguments": {}}
    routine = active_routine(store, mia, actions=[{"type": "say", "text": "Hallo"}, tool])
    book, registry = routine_book(store), ToolRegistry()
    begun: list[str] = []

    async def act(_context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        assert len(begun) == len(heard)
        return ToolResult("Gemacht.")

    registry.register(Tool("act", "Tut etwas.", {"type": "object"}, act))

    async def play() -> None:
        announcements, ended = saying(store, *heard, begun=begun)
        engine = RoutineEngine(store, registry, announcements.announce)
        run = await asyncio.wait_for(engine.run(routine, Firing("Test"), at(MONDAY, 12)), 5)
        assert run is not None
        assert outcomes(book) == ["saying", "done"]
        # What the log holds if the core stops now.
        assert outcomes(RoutineBook(store)) == ["interrupted", "done"]
        ended.set()
        await settled()
        for log in (book, RoutineBook(store)):
            assert outcomes(log) == [outcome, "done"]
            assert log.runs()[0].result == ("done" if outcome == "spoken" else "partial")
        await engine.stop()
        await announcements.stop()

    asyncio.run(play())


def test_words_never_hold_up_the_scheduler(store: Store) -> None:
    mia = store.add_person("Mia", "adult")
    noon: dict[str, Any] = {"type": "time", "at": "12:00", "weekdays": []}
    later = {**noon, "at": "12:01"}
    for number in range(11):
        active_routine(store, mia, name=f"Mittag {number}", trigger=noon, report=True)
    after = active_routine(store, mia, name="Danach", trigger=later)
    book = routine_book(store)

    async def play() -> None:
        announcements, _never = saying(store, None)
        scheduler = RoutineScheduler(store, ToolRegistry(), announcements.announce, PresenceService())
        for moment, runs in [(at(MONDAY, 11, 59), 0), (at(MONDAY, 12), 11), (at(MONDAY, 12, 1), 1)]:
            assert len(await asyncio.wait_for(scheduler.tick(moment), 5)) == runs
        [run] = book.runs(after.id)
        assert run.started_at == at(MONDAY, 12, 1).timestamp()
        assert outcomes(book) == ["saying"]
        await asyncio.wait_for(scheduler.stop(), 5)
        await asyncio.wait_for(announcements.stop(), 5)
        assert asyncio.all_tasks() == {asyncio.current_task()}
        for log in (book, RoutineBook(store)):
            assert {step["outcome"] for run in log.runs() for step in run.actions} == {"interrupted"}

    asyncio.run(play())


@pytest.mark.parametrize("early", [True, False], ids=["heard before", "heard after"])
def test_an_error_in_a_later_step_keeps_what_became_of_the_words(
    store: Store, monkeypatch: pytest.MonkeyPatch, early: bool
) -> None:
    mia = store.add_person("Mia", "adult")
    registry = ToolRegistry()

    async def play() -> None:
        announcements, ended = saying(store, True)

        async def breaks(*_call: object) -> ToolResult:
            if early:
                ended.set()
                await settled()
            raise RuntimeError("synthetic failure")

        monkeypatch.setattr(registry, "call", breaks)
        steps = [{"type": "say", "text": "Hallo"}, {"type": "tool", "tool": "act", "arguments": {}}]
        routine = active_routine(store, mia, actions=steps)
        engine = RoutineEngine(store, registry, announcements.announce)
        with pytest.raises(RuntimeError):
            await engine.run(routine, Firing("Test"), at(MONDAY, 12))
        ended.set()
        await settled()
        assert outcomes(routine_book(store)) == ["spoken", "interrupted"]

    asyncio.run(play())


def test_what_became_of_the_words_never_reaches_the_run_of_another_routine(store: Store) -> None:
    """The database gives the numbers of a deleted routine and its runs out again."""
    mia = store.add_person("Mia", "adult")
    book = routine_book(store)

    async def play() -> None:
        announcements, ended = saying(store, True)
        engine = RoutineEngine(store, ToolRegistry(), announcements.announce)
        old = active_routine(store, mia)
        assert await asyncio.wait_for(engine.run(old, Firing("Test"), at(MONDAY, 12)), 5)
        current = book.routine(old.id)
        assert current is not None and book.delete(current)
        new = active_routine(store, mia, actions=[{"type": "say", "text": "Neu"}])
        run = book.record_run(new, "Test", [], [], "skipped", started_at=at(MONDAY, 12).timestamp())
        assert run is not None and (run.id, new.id) == (1, old.id)
        ended.set()
        await settled()
        [kept] = book.runs()
        assert (kept.actions, kept.result) == ([], "skipped")

    asyncio.run(play())


def test_what_became_of_the_words_is_shown_also_if_it_cannot_be_stored(tmp_path: Path) -> None:
    store = Store(tmp_path / "home.sqlite3")
    routine = active_routine(store, store.add_person("Mia", "adult"))
    book = routine_book(store)
    db, _lock = store.extension("")
    db.execute("PRAGMA busy_timeout = 0")

    async def play() -> None:
        announcements, ended = saying(store, True)
        engine = RoutineEngine(store, ToolRegistry(), announcements.announce)
        assert await asyncio.wait_for(engine.run(routine, Firing("Test"), at(MONDAY, 12)), 5)
        with contextlib.closing(sqlite3.connect(tmp_path / "home.sqlite3")) as other:
            other.execute("BEGIN IMMEDIATE")
            ended.set()
            await settled()
        assert outcomes(book) == ["spoken"] and book.runs()[0].result == "done"

    asyncio.run(play())
    store.close()


@pytest.mark.parametrize("leaves", ["teacher", "approver"])
def test_a_number_given_away_while_the_conditions_are_checked_starts_nothing(
    store: Store, leaves: str
) -> None:
    owner = store.add_person("Sara", "owner") if leaves == "teacher" else None
    mia = store.add_person("Mia", "adult")
    owner = owner or store.add_person("Sara", "owner")
    leaving = mia if leaves == "teacher" else owner

    class SlowSource(FakeSource):
        async def get_state(self, entity: str) -> str | None:
            replace_person(store, leaving)
            return await super().get_state(entity)

    routine = active_routine(
        store,
        mia,
        conditions=[{"type": "device_state", "entity": "light.flur", "state": "on"}],
        actions=[{"type": "remind", "text": "Geheim"}, {"type": "say", "text": "Geheim"}],
        needs_owner=True,
        status="draft",
    )
    active = routine_book(store).activate(routine, owner.id)
    assert active is not None
    speaker = Speaker()
    engine = RoutineEngine(store, builtin_tools(), speaker, sources=[SlowSource({"light.flur": "on"})])

    run = asyncio.run(engine.run(active, Firing("Test"), at(MONDAY, 12)))

    assert speaker.said == [] and store.reminders() == []
    if leaves == "teacher":
        assert run is None
    else:
        assert run is not None and run.result == "skipped"
        assert run.conditions[-1] == {"text": NOT_APPROVED, "ok": False}
