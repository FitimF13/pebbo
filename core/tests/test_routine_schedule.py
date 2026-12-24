"""Scheduled effects and previews on both sides of a clock or date change."""

import asyncio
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
from pebbo.routines.storage import routine_book
from pebbo.routines.sun import sun_times
from pebbo.routines.tools import dry_run
from pebbo.store import Person, Store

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
