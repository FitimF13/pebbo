"""Scheduled effects and previews on both sides of a clock or date change."""

import asyncio
import sqlite3
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_routine_chat import TEACH, YES, Home, home, sara, store, unlocking
from test_routines import Lights, active_routine, registry_with_lights

from pebbo import clock
from pebbo.briefing import briefing_text, today_routines
from pebbo.routines.engine import RoutineScheduler
from pebbo.routines.storage import forget_starts_in, routine_book
from pebbo.routines.sun import sun_times
from pebbo.routines.tools import dry_run
from pebbo.store import Person, Store
from pebbo.tools.registry import Tool, ToolContext, ToolResult

__all__ = ["home", "sara", "store"]

pytestmark = pytest.mark.usefixtures("only_stand_in_models")
LIGHT = {"type": "tool", "tool": "lights_off", "arguments": {}}
FOLDS = [
    ("Europe/Zurich", "02:30", "2027-10-31T00:30Z", "2027-10-31T01:30Z"),
    ("Australia/Lord_Howe", "01:45", "2027-04-03T14:45Z", "2027-04-03T15:15Z"),
]


def tick(scheduler: RoutineScheduler, instant: datetime) -> None:
    asyncio.run(scheduler.tick(instant.astimezone(clock.timezone())))


@pytest.mark.parametrize(("zone", "at", "first", "second"), FOLDS)
@pytest.mark.parametrize("restart", [False, True])
def test_repeated_time_has_one_effect(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    zone: str,
    at: str,
    first: str,
    second: str,
    restart: bool,
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", zone)
    file = tmp_path / "home.sqlite3"
    database = Store(file)
    person = database.add_person("Alex", "owner")
    active_routine(database, person, trigger={"type": "time", "at": at}, actions=[LIGHT], cooldown_minutes=15)
    lights = Lights()
    scheduler = RoutineScheduler(database, registry_with_lights(lights))
    for index, instant in enumerate([datetime.fromisoformat(first), datetime.fromisoformat(second)]):
        if index and restart:
            database.close()
            database = Store(file)
            scheduler = RoutineScheduler(database, registry_with_lights(lights))
        before = (instant - timedelta(seconds=3)).astimezone(clock.timezone())
        if index:
            assert today_routines(database, person, before) == []
        else:
            assert f"um {at} vor der Zeitumstellung" in briefing_text(database, person, before)
        tick(scheduler, instant - timedelta(seconds=3))
        tick(scheduler, instant + timedelta(seconds=2))
        assert len(lights.calls) == 1
        assert [r.result for r in routine_book(database).runs()] == ["done"]
    database.close()


@pytest.mark.parametrize(("zone", "at", "first", "second"), FOLDS)
@pytest.mark.parametrize("seconds", [-1, 0, 1])
def test_activation_in_the_repeated_hour(
    store: Store, monkeypatch: pytest.MonkeyPatch, zone: str, at: str, first: str, second: str, seconds: int
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", zone)
    person = store.add_person("Alex", "owner")
    routine = active_routine(
        store, person, status="paused", trigger={"type": "time", "at": at}, actions=[LIGHT]
    )
    lights = Lights()
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    due = datetime.fromisoformat(second)
    tick(scheduler, datetime.fromisoformat(first) + timedelta(seconds=1))
    changed = due + timedelta(seconds=seconds)
    monkeypatch.setattr("pebbo.routines.storage.time", SimpleNamespace(time=changed.timestamp))
    assert scheduler.book.activate(routine)
    preview = today_routines(store, person, changed.astimezone(clock.timezone()))
    assert [moment.timestamp() for moment, _ in preview] == ([due.timestamp()] if seconds < 0 else [])
    if seconds < 0:
        assert f"um {at} nach der Zeitumstellung" in briefing_text(
            store, person, changed.astimezone(clock.timezone())
        )
    tick(scheduler, due + timedelta(minutes=4))
    assert len(lights.calls) == int(seconds < 0)


@pytest.mark.parametrize(
    ("zone", "at", "jump"),
    [
        ("Europe/Zurich", "02:55", "2027-03-28T01:00Z"),
        ("Australia/Lord_Howe", "02:27", "2027-10-02T15:30Z"),
    ],
)
@pytest.mark.parametrize("tool", [True, False])
def test_missing_time(
    store: Store, monkeypatch: pytest.MonkeyPatch, zone: str, at: str, jump: str, tool: bool
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", zone)
    person = store.add_person("Alex", "owner")
    actions: list[dict[str, Any]] = [{"type": "say", "text": "Hallo"}]
    if tool:
        actions.append(LIGHT)
    active_routine(store, person, trigger={"type": "time", "at": at}, actions=actions)
    lights = Lights()
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    instant = datetime.fromisoformat(jump)
    before = (instant - timedelta(seconds=3)).astimezone(clock.timezone())
    preview = today_routines(store, person, before)
    tick(scheduler, before)
    tick(scheduler, instant + timedelta(seconds=2))
    assert not lights.calls
    assert [r.result for r in scheduler.book.runs()] == ([] if tool else ["done"])
    assert [moment.timestamp() for moment, _ in preview] == ([] if tool else [instant.timestamp()])


@pytest.mark.parametrize(("checked", "expected"), [(299, 1), (300, 0), (360, 0)])
@pytest.mark.parametrize("restart", [False, True])
def test_missing_minutes_count_towards_the_catch_up_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checked: int, expected: int, restart: bool
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    jump = datetime.fromisoformat("2027-03-28T01:00Z")
    file = tmp_path / "home.sqlite3"
    database = Store(file)
    person = database.add_person("Alex", "owner")
    routine = active_routine(database, person, trigger={"type": "time", "at": "02:55"}, status="paused")
    changed = jump - timedelta(seconds=2)
    monkeypatch.setattr("pebbo.routines.storage.time", SimpleNamespace(time=changed.timestamp))
    assert routine_book(database).activate(routine)
    if restart:
        database.close()
        database = Store(file)
    scheduler = RoutineScheduler(database, registry_with_lights(Lights()))
    tick(scheduler, jump - timedelta(seconds=1))
    tick(scheduler, jump + timedelta(seconds=checked))
    tick(scheduler, jump + timedelta(seconds=checked + 1))
    assert len(scheduler.book.runs()) == expected
    database.close()


@pytest.mark.parametrize("earlier", ["missed", "skipped", "ran"])
def test_a_second_chance_only_if_the_first_was_unused(
    store: Store, monkeypatch: pytest.MonkeyPatch, earlier: str
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    person = store.add_person("Alex", "owner")
    first = datetime.fromisoformat("2027-10-31T00:30Z")
    second = datetime.fromisoformat("2027-10-31T01:30Z")
    routine = active_routine(
        store,
        person,
        trigger={"type": "time", "at": "02:30"},
        actions=[LIGHT],
        conditions=[{"type": "weekday", "days": [0]}] if earlier == "skipped" else [],
    )
    lights = Lights()
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    if earlier != "missed":
        tick(scheduler, first - timedelta(seconds=1))
        tick(scheduler, first + timedelta(minutes=4))
        changed = first + timedelta(minutes=10)
        monkeypatch.setattr("pebbo.routines.storage.time", SimpleNamespace(time=changed.timestamp))
        assert scheduler.book.activate(routine)
    before = (second - timedelta(seconds=3)).astimezone(clock.timezone())
    monkeypatch.setattr(clock, "now", lambda: before)
    [current] = scheduler.book.routines()
    tried = asyncio.run(dry_run(scheduler.engine, current))
    assert (
        tried
        and ("heute um 02:30 nach der Zeitumstellung" if earlier == "missed" else "morgen um 02:30")
        in tried[0]
    )
    tick(scheduler, before)
    tick(scheduler, second + timedelta(seconds=1))
    assert len(lights.calls) == int(earlier != "skipped")
    [attempt] = [run for run in scheduler.book.runs() if not run.dry_run]
    assert attempt.result == ("skipped" if earlier == "skipped" else "done")


def test_a_late_check_across_the_rollback_still_finds_the_first_occurrence(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    person = store.add_person("Alex", "owner")
    active_routine(store, person, trigger={"type": "time", "at": "02:58"}, actions=[LIGHT])
    lights = Lights()
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    tick(scheduler, datetime.fromisoformat("2027-10-31T00:57Z"))
    tick(scheduler, datetime.fromisoformat("2027-10-31T01:02Z"))
    assert len(lights.calls) == 1
    tick(scheduler, datetime.fromisoformat("2027-10-31T01:58Z"))
    assert len(lights.calls) == 1


@pytest.mark.parametrize(("kind", "offset"), [("sunrise", -420), ("sunset", 240)])
@pytest.mark.parametrize("delay", [1, 240])
@pytest.mark.parametrize("activated", [-1, 0, 1])
def test_solar_weekday_and_actual_day(
    store: Store, monkeypatch: pytest.MonkeyPatch, kind: str, offset: int, delay: int, activated: int
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    monkeypatch.setenv("PEBBO_LATITUDE", "47")
    monkeypatch.setenv("PEBBO_LONGITUDE", "8")
    monday = date(2027, 7, 5)
    sunrise, sunset = sun_times(monday, 47, 8, clock.timezone())
    event = sunrise if kind == "sunrise" else sunset
    assert event is not None
    due = event.replace(second=0, microsecond=0) + timedelta(minutes=offset)
    person = store.add_person("Alex", "owner")
    routine = active_routine(
        store,
        person,
        trigger={"type": kind, "weekdays": [0], "offset_minutes": offset},
        actions=[LIGHT],
        cooldown_minutes=15,
        status="paused",
    )
    lights = Lights()
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    before = due - timedelta(seconds=3)
    tick(scheduler, before)
    changed = due + timedelta(seconds=activated)
    monkeypatch.setattr("pebbo.routines.storage.time", SimpleNamespace(time=changed.timestamp))
    active = scheduler.book.activate(routine)
    assert active is not None
    monkeypatch.setattr(clock, "now", lambda: changed)
    assert today_routines(store, person, event.replace(hour=0, minute=0)) == []
    assert (f"um {due:%H:%M} «Test»" in briefing_text(store, person)) == (activated < 0)
    tried = asyncio.run(dry_run(scheduler.engine, active))
    assert tried and (f"heute um {due:%H:%M}" in tried[0]) == (activated < 0)
    assert not lights.calls
    tick(scheduler, due + timedelta(seconds=delay))
    assert len(lights.calls) == int(activated < 0)
    assert [r.result for r in scheduler.book.runs()] == (["done", "test"] if activated < 0 else ["test"])


def test_a_solar_offset_measures_elapsed_minutes_across_the_clock_change(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    monkeypatch.setenv("PEBBO_LATITUDE", "47")
    monkeypatch.setenv("PEBBO_LONGITUDE", "8")
    person = store.add_person("Alex", "owner")
    sunrise, _ = sun_times(date(2027, 10, 31), 47, 8, clock.timezone())
    assert sunrise is not None
    first = datetime.fromisoformat("2027-10-31T00:30Z")
    offset = int((first - sunrise.replace(second=0, microsecond=0)).total_seconds() / 60)
    active_routine(store, person, trigger={"type": "sunrise", "offset_minutes": offset}, actions=[LIGHT])
    lights = Lights()
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    before = (first - timedelta(minutes=1)).astimezone(clock.timezone())
    assert "02:30 vor der Zeitumstellung" in briefing_text(store, person, before)
    tick(scheduler, before)
    tick(scheduler, first)
    assert len(lights.calls) == 1
    tick(scheduler, first + timedelta(hours=1))
    assert len(lights.calls) == 1


def test_an_approved_lock_waits_for_a_real_time(
    home: Home, sara: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    jump = datetime.fromisoformat("2027-03-28T01:00Z")
    before = (jump - timedelta(seconds=3)).astimezone(clock.timezone())
    monkeypatch.setattr("pebbo.routines.storage.time", SimpleNamespace(time=before.timestamp))
    monkeypatch.setattr(clock, "now", lambda: before)
    phone = home.phone(sara)
    draft = unlocking()
    draft["trigger"]["at"] = "02:55"
    phone.says("Schliess jeden Tag um 02:55 die Haustür auf", TEACH, routine=draft)
    assert phone.says("Ja", YES).startswith("Gespeichert und freigegeben:")
    assert home.only().approved_by == sara.id
    assert "morgen um 02:55" in phone.says("Probier sie aus", ("test_routine", {}))
    assert today_routines(home.store, sara, before) == []
    tick(home.scheduler, before)
    tick(home.scheduler, jump + timedelta(seconds=1))
    tick(home.scheduler, jump + timedelta(minutes=55))
    assert not home.switched and all(r.dry_run for r in home.book.runs())
    tomorrow = datetime.fromisoformat("2027-03-29T00:55Z")
    tick(home.scheduler, tomorrow - timedelta(seconds=3))
    tick(home.scheduler, tomorrow + timedelta(seconds=1))
    assert home.switched == [("Haustür", "unlocked")]


# One start for a planned time, whatever became of it -------------------------------------


class Killed(BaseException):
    """The core stops in the middle of a run and can no longer write anything."""


def refuse(*_: Any, **__: Any) -> None:
    raise sqlite3.OperationalError("synthetic")


@pytest.mark.parametrize("issue", ["error", "cancelled", "killed", "none"])
@pytest.mark.parametrize("restart", [False, True])
def test_an_interrupted_run_is_not_repeated_in_the_second_hour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, issue: str, restart: bool
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    monkeypatch.setattr(clock, "in_quiet_hours", lambda moment: False)
    file = tmp_path / "home.sqlite3"
    database = Store(file)
    person = database.add_person("Alex", "owner")
    last = {"type": "tool", "tool": "last", "arguments": {}}
    actions = [LIGHT, {"type": "say", "text": "Fertig."}, last]
    active_routine(
        database, person, trigger={"type": "time", "at": "02:30"}, actions=actions, cooldown_minutes=15
    )
    lights = Lights()
    said: list[str] = []
    raised = {"cancelled": asyncio.CancelledError, "killed": Killed}

    async def speak(text: str, _allowed: Callable[[], bool]) -> bool:
        said.append(text)
        if len(said) == 1 and issue == "error":
            raise RuntimeError("synthetic")
        return True

    async def last_step(_context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        # The run does not wait for its words, so only a step can still be cut off.
        if len(said) == 1 and issue in raised:
            raise raised[issue]("synthetic")
        return ToolResult("Gemacht.")

    registry = registry_with_lights(lights)
    registry.register(Tool("last", "Tut etwas.", {"type": "object"}, last_step))

    def results() -> list[tuple[str, list[str]]]:
        return [(r.result, [a["outcome"] for a in r.actions]) for r in routine_book(database).runs()]

    scheduler = RoutineScheduler(database, registry, speak)
    first, second = (datetime.fromisoformat(text) for text in FOLDS[0][2:])
    tick(scheduler, first - timedelta(seconds=3))
    with monkeypatch.context() as patch:
        if issue == "killed":
            patch.setattr(scheduler.book, "record_run", refuse)
        if issue in raised:
            with pytest.raises(raised[issue]):
                tick(scheduler, first + timedelta(seconds=2))
        else:
            tick(scheduler, first + timedelta(seconds=2))
    assert len(lights.calls) == len(said) == 1
    # What became of the lamp and of the words is known. What became of the step cut off is not.
    logged: dict[str, list[tuple[str, list[str]]]] = {
        "error": [("partial", ["switched", "interrupted", "done"])],
        "cancelled": [("partial", ["switched", "spoken", "interrupted"])],
        "killed": [],
        "none": [("done", ["switched", "spoken", "done"])],
    }
    assert results() == logged[issue]
    before = (second - timedelta(seconds=3)).astimezone(clock.timezone())
    assert today_routines(database, person, before) == []

    if restart:
        database.close()
        database = Store(file)
        scheduler = RoutineScheduler(database, registry, speak)
    tick(scheduler, second - timedelta(seconds=3))
    tick(scheduler, second + timedelta(seconds=2))
    assert len(lights.calls) == len(said) == 1, "the second 02:30 repeated the first"

    monday = datetime.fromisoformat("2027-11-01T01:30Z")
    tick(scheduler, monday - timedelta(seconds=3))
    tick(scheduler, monday + timedelta(seconds=2))
    assert len(lights.calls) == len(said) == 2, "the next day has its own start"
    assert results()[0] == ("done", ["switched", "spoken", "done"])
    database.close()


class Sensor:
    state = "off"

    async def get_state(self, entity: str) -> str | None:
        return self.state

    def subscribe(self, listener: Any) -> None:
        pass


def test_dry_runs_that_displace_the_log_do_not_reopen_the_repeated_time(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    person = store.add_person("Alex", "owner")
    door = {"type": "device_state", "entity": "binary_sensor.door", "state": "on"}
    routine = active_routine(
        store, person, trigger={"type": "time", "at": "02:30"}, actions=[LIGHT], conditions=[door]
    )
    lights, sensor = Lights(), Sensor()
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    scheduler.add_state_source(sensor)
    first, second = (datetime.fromisoformat(text) for text in FOLDS[0][2:])
    tick(scheduler, first - timedelta(seconds=3))
    tick(scheduler, first + timedelta(seconds=2))
    assert [r.result for r in scheduler.book.runs()] == ["skipped"]

    for number in range(200):
        stamp = first.timestamp() + 60 + number
        scheduler.book.record_run(routine, "Probelauf", [], [], "test", started_at=stamp, dry_run=True)
    assert {r.result for r in scheduler.book.runs(limit=500)} == {"test"}
    sensor.state = "on"
    tick(scheduler, second - timedelta(seconds=3))
    tick(scheduler, second + timedelta(seconds=2))
    assert not lights.calls

    monday = datetime.fromisoformat("2027-11-01T01:30Z")
    tick(scheduler, monday - timedelta(seconds=3))
    tick(scheduler, monday + timedelta(seconds=2))
    assert len(lights.calls) == 1


class SlowLights(Lights):
    async def __call__(self, context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
        result = await super().__call__(context, arguments)
        await asyncio.sleep(0.01)
        return result


@pytest.mark.parametrize("kind", ["time", "sunset"])
def test_overlapping_checks_start_a_time_once(
    store: Store, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    monkeypatch.setenv("PEBBO_LATITUDE", "47")
    monkeypatch.setenv("PEBBO_LONGITUDE", "8")
    zone = clock.timezone()
    _, sunset = sun_times(date(2027, 7, 5), 47, 8, zone)
    assert sunset is not None
    due = (
        sunset.replace(second=0, microsecond=0)
        if kind == "sunset"
        else datetime(2027, 7, 5, 7, 0, tzinfo=zone)
    )
    person = store.add_person("Alex", "owner")
    active_routine(store, person, trigger={"type": kind, "at": "07:00"}, actions=[LIGHT], cooldown_minutes=15)
    lights = SlowLights()
    # Two checks that do not know of each other, as when one core is still stopping.
    schedulers = [RoutineScheduler(store, registry_with_lights(lights)) for _ in range(2)]

    async def check() -> None:
        for scheduler in schedulers:
            await scheduler.tick(due - timedelta(seconds=3))
        await asyncio.gather(*(scheduler.tick(due + timedelta(seconds=2)) for scheduler in schedulers))
        await asyncio.gather(*(scheduler.tick(due + timedelta(seconds=7)) for scheduler in schedulers))

    asyncio.run(check())
    assert len(lights.calls) == 1
    assert [r.result for r in routine_book(store).runs()] == ["done"]


def test_a_preview_takes_no_start_and_a_start_is_no_change(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    person = store.add_person("Alex", "owner")
    routine = active_routine(store, person, trigger={"type": "time", "at": "07:00"}, actions=[LIGHT])
    lights = Lights()
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    due = datetime(2027, 7, 5, 7, 0, tzinfo=clock.timezone())
    before = due - timedelta(seconds=3)
    monkeypatch.setattr(clock, "now", lambda: before)
    for _ in range(2):
        assert "um 07:00 «Test»" in briefing_text(store, person, before)
        tried = asyncio.run(dry_run(scheduler.engine, routine))
        assert tried and "heute um 07:00" in tried[0]
    assert not lights.calls
    tick(scheduler, before)
    tick(scheduler, due + timedelta(seconds=2))
    assert len(lights.calls) == 1
    # Whoever was shown the routine before it ran can still decide about it.
    wall = SimpleNamespace(time=lambda: due.timestamp() + 5)
    monkeypatch.setattr("pebbo.routines.storage.time", wall)
    [current] = scheduler.book.routines()
    assert current.version == routine.version and scheduler.book.set_status(routine, "paused")
    # Paused and resumed after its time: today's start stays taken, tomorrow's is free.
    [paused] = scheduler.book.routines()
    # Neither the routine as it was nor a paused one takes a start.
    assert not scheduler.book.reserve(routine, "x") and not scheduler.book.reserve(paused, "x")
    assert scheduler.book.activate(paused)
    tick(scheduler, due + timedelta(seconds=7))
    tick(scheduler, due + timedelta(days=1, seconds=2))
    assert len(lights.calls) == 2


def test_a_database_from_before_starts_were_reserved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    file = tmp_path / "home.sqlite3"
    database = Store(file)
    person = database.add_person("Alex", "owner")
    routine = active_routine(database, person, trigger={"type": "time", "at": "02:30"}, actions=[LIGHT])
    first, second = (datetime.fromisoformat(text) for text in FOLDS[0][2:])
    yesterday = first.timestamp() - 86400
    routine_book(database).record_run(routine, "Jeden Tag um 02:30", [], [], "done", started_at=yesterday)
    database.close()
    # As an earlier version left it, and as a backup from then holds it.
    with sqlite3.connect(file) as old:
        old.execute("ALTER TABLE routines DROP COLUMN reserved_start")
    old.close()

    lights = Lights()
    for index, instant in enumerate([first, second, datetime.fromisoformat("2027-11-01T01:30Z")]):
        database = Store(file)
        scheduler = RoutineScheduler(database, registry_with_lights(lights))
        [kept] = scheduler.book.routines()
        assert (kept.uid, kept.last_run_at) == (
            routine.uid,
            yesterday if index == 0 else first.timestamp() + 2,
        )
        tick(scheduler, instant - timedelta(seconds=3))
        tick(scheduler, instant + timedelta(seconds=2))
        assert len(lights.calls) == (1, 1, 2)[index]
        database.close()


def test_an_update_between_two_equal_times_does_not_repeat_what_the_earlier_version_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    file = tmp_path / "home.sqlite3"
    database = Store(file)
    person = database.add_person("Alex", "owner")
    active_routine(database, person, trigger={"type": "time", "at": "02:30"}, actions=[LIGHT])
    database.close()
    first, second = (datetime.fromisoformat(text) for text in FOLDS[0][2:])
    with sqlite3.connect(file) as old:
        old.execute("ALTER TABLE routines DROP COLUMN reserved_start")
    old.close()

    # The earlier version ran until a quarter past the first 02:30 and may have started the routine.
    # Nothing in its database says so, and an empty value would say that it did not.
    updated = first.timestamp() + 900
    monkeypatch.setattr("pebbo.routines.storage.time", SimpleNamespace(time=lambda: updated))
    database = Store(file)
    lights = Lights()
    scheduler = RoutineScheduler(database, registry_with_lights(lights))
    [kept] = scheduler.book.routines()
    assert kept.starts_unknown_until == updated
    before = (second - timedelta(seconds=3)).astimezone(clock.timezone())
    assert today_routines(database, person, before) == []
    tick(scheduler, second - timedelta(seconds=3))
    tick(scheduler, second + timedelta(seconds=2))
    assert not lights.calls and scheduler.book.runs() == []
    monday = datetime.fromisoformat("2027-11-01T01:30Z")
    tick(scheduler, monday - timedelta(seconds=3))
    tick(scheduler, monday + timedelta(seconds=2))
    assert len(lights.calls) == 1
    database.close()


@pytest.mark.parametrize(
    "stop", [Killed(), sqlite3.OperationalError("database is locked")], ids=["killed", "locked"]
)
def test_an_update_cut_off_before_the_note_is_written_leaves_no_column_without_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop: BaseException
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    file = tmp_path / "home.sqlite3"
    database = Store(file)
    person = database.add_person("Alex", "owner")
    active_routine(database, person, trigger={"type": "time", "at": "02:30"}, actions=[LIGHT])
    database.close()
    first, second = (datetime.fromisoformat(text) for text in FOLDS[0][2:])
    with sqlite3.connect(file) as old:
        old.execute("ALTER TABLE routines DROP COLUMN reserved_start")
    old.close()
    updated = first.timestamp() + 900
    monkeypatch.setattr("pebbo.routines.storage.time", SimpleNamespace(time=lambda: updated))

    def cut_off(*_: Any) -> None:
        raise stop

    # The core stops between adding the column and writing the note, and is started again.
    with monkeypatch.context() as broken:
        broken.setattr("pebbo.routines.storage.forget_starts_in", cut_off)
        database = Store(file)
        with pytest.raises(type(stop)):
            routine_book(database)
        database.close()
    database = Store(file)
    lights = Lights()
    scheduler = RoutineScheduler(database, registry_with_lights(lights))
    before = (second - timedelta(seconds=3)).astimezone(clock.timezone())
    assert today_routines(database, person, before) == []
    tick(scheduler, second - timedelta(seconds=3))
    tick(scheduler, second + timedelta(seconds=2))
    assert not lights.calls and scheduler.book.runs() == []
    [kept] = scheduler.book.routines()
    assert kept.starts_unknown_until == updated
    database.close()


def test_a_note_keeps_the_start_that_is_known(store: Store) -> None:
    person = store.add_person("Alex", "owner")
    routine = active_routine(store, person, trigger={"type": "time", "at": "07:00"}, actions=[LIGHT])
    book = routine_book(store)
    assert book.reserve(routine, "2027-07-05 07:00")
    db, lock = store.extension("")
    # Noted twice, as in a copy of a copy of a copy.
    for moment in (100.5, 200.5):
        with lock, db:
            forget_starts_in(db, moment)
    [noted] = book.routines()
    assert (noted.starts_unknown_until, noted.last_start) == (200.5, "2027-07-05 07:00")
    assert not book.reserve(noted, "2027-07-05 07:00"), "the known start stays taken"
    assert book.reserve(noted, "2027-07-06 07:00")
    [started] = book.routines()
    assert (started.starts_unknown_until, started.last_start) == (None, "2027-07-06 07:00")


# Where the calendar day runs ahead of the sun's day in UTC -------------------------------


def solar_event(kind: str, day: date, latitude: float, longitude: float) -> datetime:
    """Sunrise or sunset on a local day, whichever day the calculation names it by."""
    for distance in (-1, 0, 1):
        events = sun_times(day + timedelta(days=distance), latitude, longitude, clock.timezone())
        event = events[kind == "sunset"]
        if event is not None and event.date() == day:
            return event
    raise AssertionError


@pytest.mark.parametrize(
    ("zone", "latitude", "longitude"),
    [("Pacific/Kiritimati", 1.87, -157.4), ("Pacific/Tongatapu", -21.14, -175.2)],
)
@pytest.mark.parametrize(("kind", "offset"), [("sunset", 420), ("sunset", 0), ("sunrise", -480)])
def test_solar_offsets_east_of_the_date_line(
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
    zone: str,
    latitude: float,
    longitude: float,
    kind: str,
    offset: int,
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", zone)
    monkeypatch.setenv("PEBBO_LATITUDE", str(latitude))
    monkeypatch.setenv("PEBBO_LONGITUDE", str(longitude))
    monday = date(2027, 7, 5)
    event = solar_event(kind, monday, latitude, longitude)
    due = event.replace(second=0, microsecond=0) + timedelta(minutes=offset)
    assert (due.date() - monday).days == (offset > 0) - (offset < 0)
    person = store.add_person("Alex", "owner")
    trigger = {"type": kind, "weekdays": [0], "offset_minutes": offset}
    active_routine(store, person, trigger=trigger, actions=[LIGHT], cooldown_minutes=15)
    lights = Lights()
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    for day in (-1, 0, 1):
        morning = (due + timedelta(days=day)).replace(hour=0, minute=0)
        found = [moment.timestamp() for moment, _ in today_routines(store, person, morning)]
        assert found == ([due.timestamp()] if day == 0 else [])
        tick(scheduler, due + timedelta(days=day, seconds=-3))
        tick(scheduler, due + timedelta(days=day, seconds=1))
        assert len(lights.calls) == int(day >= 0)


def test_two_sunsets_on_one_local_date_both_start(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    """Near the polar circle the sunset moves from just after midnight to just before it."""
    monkeypatch.setenv("PEBBO_TIMEZONE", "Atlantic/Reykjavik")
    monkeypatch.setenv("PEBBO_LATITUDE", "64.15")
    monkeypatch.setenv("PEBBO_LONGITUDE", "-21.94")
    zone = clock.timezone()
    sunsets = [sun_times(date(2027, 6, 30) + timedelta(days=day), 64.15, -21.94, zone)[1] for day in range(3)]
    early, late, next_day = (event.replace(second=0, microsecond=0) for event in sunsets if event)
    assert (early.date(), late.date(), next_day.date()) == (
        date(2027, 7, 1),
        date(2027, 7, 1),
        date(2027, 7, 2),
    )
    assert (early.hour, late.hour) == (0, 23)
    person = store.add_person("Alex", "owner")
    active_routine(store, person, trigger={"type": "sunset"}, actions=[LIGHT], cooldown_minutes=15)
    lights = Lights()
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    for count, due in enumerate([early, late, next_day], start=1):
        # Asked at its own minute, because the first one is the first minute of the day.
        assert [moment for moment, _ in today_routines(store, person, due)] == [due]
        tick(scheduler, due - timedelta(seconds=3))
        tick(scheduler, due + timedelta(seconds=2))
        assert len(lights.calls) == count
    assert [r.result for r in scheduler.book.runs()] == ["done", "done", "done"]


@pytest.mark.parametrize("failure", ["once", "written", "lasting"])
def test_a_start_that_cannot_be_reserved_does_not_keep_the_others_from_starting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    file = tmp_path / "home.sqlite3"
    database = Store(file)
    person = database.add_person("Alex", "owner")
    trigger = {"type": "time", "at": "07:00"}
    rooms = [{"type": "tool", "tool": "lights_off", "arguments": {"room": room}} for room in ("A", "B")]
    locked = active_routine(database, person, name="A", trigger=trigger, actions=[rooms[0]])
    active_routine(database, person, name="B", trigger=trigger, actions=[rooms[1]])
    lights = Lights()
    scheduler = RoutineScheduler(database, registry_with_lights(lights))
    reserve, failing = scheduler.book.reserve, [True]

    def unreliable(routine: Any, start: str) -> bool:
        if routine.id != locked.id or not failing[0]:
            return reserve(routine, start)
        failing[0] = failure == "lasting"
        if failure == "written":
            # The reservation was stored, but its answer never arrived.
            assert reserve(routine, start)
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(scheduler.book, "reserve", unreliable)

    def switched() -> list[str]:
        return [arguments["room"] for _, arguments in lights.calls]

    due = datetime(2027, 7, 5, 7, 0, tzinfo=clock.timezone())
    tick(scheduler, due - timedelta(seconds=3))
    tick(scheduler, due + timedelta(seconds=2))
    assert switched() == ["B"], "the routine after the one that failed still starts"
    # The next checks try again while the time is not older than ten minutes, and start it once.
    for seconds in (7, 12, 598, 603, 608):
        tick(scheduler, due + timedelta(seconds=seconds))
    assert switched() == (["B", "A"] if failure == "once" else ["B"])
    failing[0] = False
    tick(scheduler, due + timedelta(seconds=613))

    database.close()
    database = Store(file)
    scheduler = RoutineScheduler(database, registry_with_lights(lights))
    tick(scheduler, due + timedelta(seconds=620))
    tick(scheduler, due + timedelta(seconds=625))
    assert switched() == (["B", "A"] if failure == "once" else ["B"])
    tick(scheduler, due + timedelta(days=1, seconds=-3))
    tick(scheduler, due + timedelta(days=1, seconds=2))
    assert sorted(switched()[-2:]) == ["A", "B"] and len(switched()) == (4 if failure == "once" else 3)
    database.close()


@pytest.mark.parametrize("kind", ["time", "sunrise"])
def test_trying_a_reservation_again_goes_on_when_the_clock_goes_back(
    store: Store, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    monkeypatch.setenv("PEBBO_LATITUDE", "47")
    monkeypatch.setenv("PEBBO_LONGITUDE", "8")
    # 02:55 in the first of the two hours. Five minutes later the clock shows 02:00 again.
    due = datetime.fromisoformat("2027-10-31T00:55Z")
    sunrise, _ = sun_times(date(2027, 10, 31), 47, 8, clock.timezone())
    assert sunrise is not None
    offset = int((due - sunrise.replace(second=0, microsecond=0)).total_seconds() / 60)
    trigger = {"type": "time", "at": "02:55"} if kind == "time" else {"type": kind, "offset_minutes": offset}
    person = store.add_person("Alex", "owner")
    active_routine(store, person, trigger=trigger, actions=[LIGHT], cooldown_minutes=15)
    lights = Lights()
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    reserve, locked = scheduler.book.reserve, [True]

    def unreliable(routine: Any, start: str) -> bool:
        if locked[0]:
            raise sqlite3.OperationalError("database is locked")
        return reserve(routine, start)

    monkeypatch.setattr(scheduler.book, "reserve", unreliable)
    for seconds in (-3, 2, 298, 303):
        tick(scheduler, due + timedelta(seconds=seconds))
    assert not lights.calls
    locked[0] = False
    # The clock shows 02:00:08, which is five minutes after 02:55 and not fifty-five before it.
    tick(scheduler, due + timedelta(seconds=308))
    assert len(lights.calls) == 1
    tick(scheduler, due + timedelta(hours=1, seconds=-3))
    tick(scheduler, due + timedelta(hours=1, seconds=2))
    assert len(lights.calls) == 1
