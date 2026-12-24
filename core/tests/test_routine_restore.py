"""What a restored instance does with the planned times of its routines (decisions 120 and 141).

Every instance is a fresh temporary directory with a made-up person, a simulated lamp and a
controlled clock.

Two kinds of tests. Those that take ``cli`` make, restore and release a backup with the real
commands. Such a backup is made now, by the real clock, so it is always older than the simulated
nights. The two tests around the moment of the backup need one made at a chosen second of the
test clock. They take no ``cli`` and use ``copy_of``, which writes the restore's own mark into a
fresh database with the functions of ``pebbo.restored``, and do not run the commands.
"""

from __future__ import annotations

import asyncio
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
from pebbo.routines.tools import dry_run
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
    """Resume the one routine at a moment of the test clock, which the routine tables keep from then on."""
    [paused] = routine_book(store).routines()
    assert (paused.status, paused.approved_by) == ("paused", None)
    monkeypatch.setattr("pebbo.routines.storage.time", SimpleNamespace(time=moment.timestamp))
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
    yesterday = due - timedelta(days=1)
    assert today_routines(store, person, yesterday - timedelta(hours=1)) == []
    tick(scheduler, yesterday - timedelta(seconds=3))
    tick(scheduler, yesterday + timedelta(seconds=2))
    [waiting] = scheduler.book.routines()
    assert (waiting.status, waiting.reserved_start) == ("paused", "")
    assert not lights.calls and scheduler.book.runs() == []

    # Resumed five minutes late, before the next check: that is no start for the time that passed,
    # although the scheduler would still make up for it, only for the next.
    tick(scheduler, due - timedelta(seconds=3))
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


# A repeated time whose first occurrence the copy cannot decide about ----------------------

ROOMS = [{"type": "tool", "tool": "lights_off", "arguments": {"room": room}} for room in ("alt", "neu")]


def test_a_copy_resumed_between_two_equal_times_leaves_the_second_one_out(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    zurich(monkeypatch)
    store = Store(database)
    person = store.add_person("Alex", "owner")
    trigger = {"type": "time", "at": "02:30"}
    active_routine(store, person, name="Alt", trigger=trigger, actions=[ROOMS[0]])
    store.close()
    # The backup is older than that night. What the instance it was made of did at the first 02:30
    # is not in it: it may have switched the lamp, or have been off.
    copy = brought_back(cli, data_dir, target, into)
    assert release(cli, into)[0] == 0
    zurich(monkeypatch)

    store = Store(copy)
    resume(store, monkeypatch, FIRST + timedelta(minutes=15))
    # A routine taught in the copy after the restore is no one's but the copy's.
    with monkeypatch.context() as wall:
        wall.setattr("pebbo.routines.storage.time", SimpleNamespace(time=lambda: FIRST.timestamp() + 960))
        fresh = routine_book(store).add(
            person.id, "Neu", "", trigger, [], [ROOMS[1]], cooldown_minutes=0, daily_limit=5, status="active"
        )
    lights = Lights()
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    before = (SECOND - timedelta(seconds=3)).astimezone(clock.timezone())
    assert [name for _, name in today_routines(store, person, before)] == ["Neu"]
    tick(scheduler, SECOND - timedelta(seconds=3))
    tick(scheduler, SECOND + timedelta(seconds=2))
    assert [arguments["room"] for _, arguments in lights.calls] == ["neu"]
    kept = {routine.name: routine for routine in scheduler.book.routines()}
    assert kept["Alt"].reserved_start == "" and kept["Neu"].version == fresh.version
    assert [run.routine_id for run in scheduler.book.runs()] == [fresh.id], "nothing is guessed into the log"

    monday = datetime.fromisoformat("2027-11-01T01:30Z")
    tick(scheduler, monday - timedelta(seconds=3))
    tick(scheduler, monday + timedelta(seconds=2))
    assert sorted(arguments["room"] for _, arguments in lights.calls) == ["alt", "neu", "neu"]
    store.close()


def copy_of(file: Path, backup_at: float) -> Store:
    """A released copy as a restore leaves it, of a backup made at a chosen moment of the test clock."""
    store = Store(file)
    db, lock = store.extension(restored.SCHEMA)
    with lock, db:
        restored.mark_in(db, backup_at, backup_at + 60)
        restored.set_state(db, "released", backup_at + 120)
    store.close()
    return Store(file)


FOLDS = [
    ("Europe/Zurich", "02:30", "2027-10-31T00:30Z", "2027-10-31T01:30Z"),
    ("Australia/Lord_Howe", "01:45", "2027-04-03T14:45Z", "2027-04-03T15:15Z"),
]


@pytest.mark.parametrize(("zone", "at", "first", "second"), FOLDS)
@pytest.mark.parametrize(
    ("backup", "created", "resumed", "starts"),
    [
        # The backup was made twenty minutes after the first time: it would know of a start.
        (1200, -86400, 1320, [1]),
        # One second earlier it might not.
        (1199, -86400, 1320, []),
        # Ten minutes after the first time a check that began just in time may still have been
        # about to reserve when the backup copied the database.
        (600, -86400, 720, []),
        (0, -86400, 720, []),
        # The first time came after the backup and before the routine was resumed.
        (-3600, -86400, 720, []),
        # The same for a routine that the copy got only after the backup: it is the copy's own.
        (-3600, -3599, 720, [1]),
        # Resumed before the first time, the copy starts that one itself.
        (-3600, -86400, -60, [0]),
        # A year after the restore the copy still does not know when the earlier instance stopped.
        (-366 * 86400, -367 * 86400, 720, []),
    ],
)
def test_a_copy_starts_a_repeated_time_only_where_it_can_tell(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    zone: str,
    at: str,
    first: str,
    second: str,
    backup: int,
    created: int,
    resumed: int,
    starts: list[int],
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", zone)
    times = [datetime.fromisoformat(first), datetime.fromisoformat(second)]
    wall = SimpleNamespace(time=lambda: times[0].timestamp() + created)
    monkeypatch.setattr("pebbo.routines.storage.time", wall)
    store = copy_of(tmp_path / "home.sqlite3", times[0].timestamp() + backup)
    person = store.add_person("Alex", "owner")
    book = routine_book(store)
    trigger = {"type": "time", "at": at}
    paused = book.add(
        person.id, "Test", "", trigger, [], [LIGHT], cooldown_minutes=0, daily_limit=5, status="paused"
    )
    wall.time = lambda: times[0].timestamp() + resumed
    assert book.activate(paused)
    lights = Lights()
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    for index, due in enumerate(times):
        before = (due - timedelta(seconds=3)).astimezone(clock.timezone())
        shown = [moment.timestamp() for moment, _ in today_routines(store, person, before)]
        expected = [times[starts[0]].timestamp()] if starts and starts[0] >= index else []
        assert shown == expected, "the briefing and the scheduler agree"
        if index:
            monkeypatch.setattr(clock, "now", lambda before=before: before)
            [current] = book.routines()
            tried = asyncio.run(dry_run(scheduler.engine, current))
            said = f"heute um {at} nach der Zeitumstellung" if starts == [1] else f"morgen um {at}"
            assert tried and f"Der nächste Termin ist {said}." in tried[0], "and so does the dry run"
        tick(scheduler, due - timedelta(seconds=3))
        tick(scheduler, due + timedelta(seconds=2))
        assert len(lights.calls) == len([start for start in starts if start <= index])
    tick(scheduler, times[1] + timedelta(days=1, seconds=-3))
    tick(scheduler, times[1] + timedelta(days=1, seconds=2))
    assert len(lights.calls) == len(starts) + 1, "the next day is not held back"
    store.close()


def test_a_copy_where_no_time_repeats_starts_as_usual(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "UTC")
    due = datetime.fromisoformat("2027-10-31T02:30Z")
    wall = SimpleNamespace(time=lambda: due.timestamp() - 86400)
    monkeypatch.setattr("pebbo.routines.storage.time", wall)
    store = copy_of(tmp_path / "home.sqlite3", due.timestamp() - 300)
    person = store.add_person("Alex", "owner")
    book = routine_book(store)
    trigger = {"type": "time", "at": "02:30"}
    paused = book.add(
        person.id, "Test", "", trigger, [], [LIGHT], cooldown_minutes=0, daily_limit=5, status="paused"
    )
    wall.time = lambda: due.timestamp() - 120
    assert book.activate(paused)
    lights = Lights()
    scheduler = RoutineScheduler(store, registry_with_lights(lights))
    for hours in (0, 1, 24):
        tick(scheduler, due + timedelta(hours=hours, seconds=-3))
        tick(scheduler, due + timedelta(hours=hours, seconds=2))
    assert len(lights.calls) == 2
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
