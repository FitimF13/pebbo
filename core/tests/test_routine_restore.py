"""What a restored instance does with the planned times of its routines (decisions 120 and 141).

Every instance is a fresh temporary directory with a made-up person, a simulated lamp and a
controlled clock. The backup is made, restored and released with the real commands.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_backup import clean_process, data_dir, database, password_file, target
from test_restore import Cli, cli, home_network, into, release
from test_routine_schedule import LIGHT, tick
from test_routines import Lights, active_routine, registry_with_lights

from pebbo import clock, restored
from pebbo.briefing import today_routines
from pebbo.routines.engine import RoutineScheduler
from pebbo.routines.storage import routine_book
from pebbo.store import Store

# The fixtures of the backup and restore tests.
__all__ = ["clean_process", "cli", "data_dir", "database", "home_network", "into", "password_file", "target"]

pytestmark = pytest.mark.usefixtures("only_stand_in_models")
FIRST = datetime.fromisoformat("2027-10-31T00:30Z")
SECOND = datetime.fromisoformat("2027-10-31T01:30Z")


def zurich(monkeypatch: pytest.MonkeyPatch) -> None:
    """The commands tidy the environment, so the household's zone is set again after each."""
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    assert str(clock.timezone()) == "Europe/Zurich"


def brought_back(cli: Cli, data_dir: Path, target: Path, into: Path) -> Path:
    """Back the instance up and restore it. The copy waits for its review and starts nothing."""
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    assert cli("restore", target, "--into", into)[0] == 0
    with pytest.raises(restored.NotReleased):
        Store(into / "pebbo.sqlite3")
    return into / "pebbo.sqlite3"


def resume(store: Store, monkeypatch: pytest.MonkeyPatch, moment: datetime) -> None:
    [paused] = routine_book(store).routines()
    assert (paused.status, paused.approved_by) == ("paused", None)
    with monkeypatch.context() as wall:
        wall.setattr("pebbo.routines.storage.time", SimpleNamespace(time=moment.timestamp))
        assert routine_book(store).activate(paused)


def test_nothing_planned_starts_from_a_restored_instance_until_someone_resumes_it(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    zurich(monkeypatch)
    store = Store(database)
    person = store.add_person("Alex", "owner")
    active_routine(store, person, trigger={"type": "time", "at": "07:00"}, actions=[LIGHT])
    store.close()
    copy = brought_back(cli, data_dir, target, into)
    assert release(cli, into)[0] == 0
    zurich(monkeypatch)

    store = Store(copy)
    lights = Lights()
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    due = datetime(2027, 7, 5, 7, 0, tzinfo=clock.timezone())
    # Released, but nobody resumed the routine: its time passes without a start or a reservation.
    assert today_routines(store, person, due - timedelta(hours=1)) == []
    tick(scheduler, due - timedelta(seconds=3))
    tick(scheduler, due + timedelta(seconds=2))
    [waiting] = scheduler.book.routines()
    assert (waiting.status, waiting.reserved_start) == ("paused", "")
    assert not lights.calls and scheduler.book.runs() == []

    # Resumed five minutes late: that is no start for the time that passed, only for the next.
    resume(store, monkeypatch, due + timedelta(minutes=5))
    tick(scheduler, due + timedelta(minutes=5, seconds=2))
    tick(scheduler, due + timedelta(minutes=9))
    assert not lights.calls
    tick(scheduler, due + timedelta(days=1, seconds=-3))
    tick(scheduler, due + timedelta(days=1, seconds=2))
    assert len(lights.calls) == 1
    store.close()


def test_resuming_a_restored_routine_does_not_repeat_the_start_the_backup_knows(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    zurich(monkeypatch)
    store = Store(database)
    person = store.add_person("Alex", "owner")
    active_routine(store, person, trigger={"type": "time", "at": "02:30"}, actions=[LIGHT])
    lights = Lights()
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    tick(scheduler, FIRST - timedelta(seconds=3))
    tick(scheduler, FIRST + timedelta(seconds=2))
    assert len(lights.calls) == 1
    store.close()
    copy = brought_back(cli, data_dir, target, into)
    assert release(cli, into)[0] == 0
    zurich(monkeypatch)

    # Restored, released and resumed between the two 02:30 of that night.
    store = Store(copy)
    [kept] = routine_book(store).routines()
    assert kept.reserved_start == "2027-10-31 02:30"
    resume(store, monkeypatch, FIRST + timedelta(minutes=15))
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    before = (SECOND - timedelta(seconds=3)).astimezone(clock.timezone())
    assert today_routines(store, person, before) == []
    tick(scheduler, SECOND - timedelta(seconds=3))
    tick(scheduler, SECOND + timedelta(seconds=2))
    assert len(lights.calls) == 1, "resuming repeated the first 02:30"

    monday = datetime.fromisoformat("2027-11-01T01:30Z")
    tick(scheduler, monday - timedelta(seconds=3))
    tick(scheduler, monday + timedelta(seconds=2))
    assert len(lights.calls) == 2
    store.close()


def test_a_restored_device_routine_still_skips_a_time_the_clock_leaves_out(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    zurich(monkeypatch)
    store = Store(database)
    person = store.add_person("Alex", "owner")
    active_routine(store, person, trigger={"type": "time", "at": "02:55"}, actions=[LIGHT])
    store.close()
    copy = brought_back(cli, data_dir, target, into)
    assert release(cli, into)[0] == 0
    zurich(monkeypatch)

    store = Store(copy)
    jump = datetime.fromisoformat("2027-03-28T01:00Z")
    resume(store, monkeypatch, jump - timedelta(minutes=10))
    lights = Lights()
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    tick(scheduler, jump - timedelta(seconds=3))
    tick(scheduler, jump + timedelta(seconds=2))
    tick(scheduler, jump + timedelta(minutes=55))
    assert not lights.calls and scheduler.book.runs() == []
    tomorrow = datetime.fromisoformat("2027-03-29T00:55Z")
    tick(scheduler, tomorrow - timedelta(seconds=3))
    tick(scheduler, tomorrow + timedelta(seconds=2))
    assert len(lights.calls) == 1
    store.close()


def test_a_backup_from_before_starts_were_reserved_is_restored(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    zurich(monkeypatch)
    store = Store(database)
    person = store.add_person("Alex", "owner")
    routine = active_routine(store, person, trigger={"type": "time", "at": "07:00"}, actions=[LIGHT])
    store.close()
    with closing(sqlite3.connect(database)) as old, old:
        old.execute("ALTER TABLE routines DROP COLUMN reserved_start")
        assert "reserved_start" not in {row[1] for row in old.execute("PRAGMA table_info(routines)")}

    copy = brought_back(cli, data_dir, target, into)
    assert release(cli, into)[0] == 0
    zurich(monkeypatch)
    # The instance the backup was made of is untouched, the copy has the column.
    with closing(sqlite3.connect(database)) as old:
        assert "reserved_start" not in {row[1] for row in old.execute("PRAGMA table_info(routines)")}
    store = Store(copy)
    [found] = routine_book(store).routines()
    assert (found.uid, found.status, found.reserved_start) == (routine.uid, "paused", "")
    store.close()
