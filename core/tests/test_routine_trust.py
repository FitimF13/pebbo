"""When a routine must not act: unknown presence, a change during the run, a replaced person and a
corrected clock (decision 181). All people and devices are synthetic, and no model is needed."""

import asyncio
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_routines import (
    MONDAY,
    Lights,
    Speaker,
    active_routine,
    at,
    ran,
    registry_with_lights,
    replace_person,
    store,
)

from pebbo import clock
from pebbo.presence import PresenceService
from pebbo.routines.engine import Firing, RoutineEngine, RoutineScheduler
from pebbo.routines.storage import Routine, RoutineBook, routine_book
from pebbo.routines.tools import dry_run, routine_text
from pebbo.store import Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.registry import Tool, ToolContext, ToolResult

__all__ = ["store"]  # A fixture.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

NOON = at(MONDAY, 12)
HOUR = 3600.0
LIGHT = {"type": "tool", "tool": "lights_off", "arguments": {}}


def presence_of(store: Store) -> PresenceService:
    return PresenceService(away_after=HOUR, epoch_of=store.voice_epoch)


def left(presence: PresenceService, *people: Person) -> None:
    """They were heard and then not for longer than an hour."""
    for person in people:
        presence.heard(person.id, NOON.timestamp() - 2 * HOUR)
    presence.update(NOON.timestamp())


# Unknown presence -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "near", "away", "unknown"),
    [
        ("person_home", True, False, False),
        ("person_away", False, True, False),
        ("someone_home", True, False, False),
        ("nobody_home", False, True, False),
    ],
)
def test_unknown_presence_meets_no_condition(
    store: Store, kind: str, near: bool, away: bool, unknown: bool
) -> None:
    mia, presence = store.add_person("Mia", "owner"), presence_of(store)
    speaker = Speaker()
    engine = RoutineEngine(store, builtin_tools(), speaker, presence, [])
    condition = {"type": kind} | ({"who": mia.id} if kind.startswith("person") else {})
    routine = active_routine(store, mia, conditions=[condition])

    run = ran(engine, routine, NOON)
    assert (run.result == "done") is unknown and speaker.said == []
    assert "ob du da bist, weiss ich gerade nicht" in run.conditions[0]["text"]

    left(presence, mia)
    run = ran(engine, routine, NOON)
    assert (run.result == "done") is away and "weiss ich" not in run.conditions[0]["text"]

    presence.heard(mia.id, NOON.timestamp())
    run = ran(engine, routine, NOON)
    assert (run.result == "done") is near and "weiss ich" not in run.conditions[0]["text"]


def test_nobody_is_home_only_if_everyone_is_known_to_be_away(store: Store) -> None:
    mia, noah = store.add_person("Mia", "owner"), store.add_person("Noah", "child")
    presence, speaker = presence_of(store), Speaker()
    engine = RoutineEngine(store, builtin_tools(), speaker, presence, [])
    routine = active_routine(store, mia, conditions=[{"type": "nobody_home"}])
    left(presence, mia)

    run = ran(engine, routine, NOON)
    assert run.result == "skipped" and speaker.said == []
    assert run.conditions[0]["text"] == "niemand mehr da ist (ob Noah da ist, weiss ich gerade nicht)"

    left(presence, noah)
    assert ran(engine, routine, NOON).result == "done"
    # A deleted voice makes the person unknown again.
    store.reset_voice(noah.id)
    assert ran(engine, routine, NOON).result == "skipped"


@pytest.mark.parametrize("known", [True, False])
def test_the_last_person_left_only_if_nobody_is_unknown(store: Store, known: bool) -> None:
    mia, noah = store.add_person("Mia", "owner"), store.add_person("Noah", "child")
    presence, lights = presence_of(store), Lights()
    active_routine(store, mia, trigger={"type": "leave", "who": "last"}, actions=[LIGHT])
    scheduler = RoutineScheduler(store, registry_with_lights(lights), Speaker(), presence)
    if known:
        presence.heard(noah.id, NOON.timestamp() - 3 * HOUR)
        presence.update(NOON.timestamp() - HOUR)
        asyncio.run(scheduler.tick(NOON - timedelta(hours=1)))
    presence.heard(mia.id, NOON.timestamp() - HOUR)

    [run] = asyncio.run(scheduler.tick(NOON + timedelta(seconds=1)))[-1:]

    assert run.trigger == "Mia geht" and len(lights.calls) == (1 if known else 0)
    if not known:
        assert run.result == "skipped" and "ob Noah da ist" in run.conditions[0]["text"]


@pytest.mark.parametrize("known", [True, False])
def test_the_first_person_came_only_if_nobody_is_unknown(store: Store, known: bool) -> None:
    mia, noah = store.add_person("Mia", "owner"), store.add_person("Noah", "child")
    presence, lights = presence_of(store), Lights()
    active_routine(store, mia, trigger={"type": "arrive", "who": "first"}, actions=[LIGHT])
    scheduler = RoutineScheduler(store, registry_with_lights(lights), Speaker(), presence)
    if known:
        left(presence, noah)
        assert asyncio.run(scheduler.tick(NOON)) == []
    presence.heard(mia.id, NOON.timestamp())

    [run] = asyncio.run(scheduler.tick(NOON + timedelta(seconds=1)))

    assert run.trigger == "Mia kommt" and len(lights.calls) == (1 if known else 0)
    assert run.conditions == [
        {
            "text": "sonst niemand da ist" + ("" if known else " (ob Noah da ist, weiss ich gerade nicht)"),
            "ok": known,
        }
    ]


@pytest.mark.parametrize(
    ("trigger", "text"),
    [
        ({"type": "leave", "who": "last"}, "niemand mehr da ist (ob Noah da ist, weiss ich gerade nicht)"),
        ({"type": "arrive", "who": "first"}, "sonst niemand da ist (ob Noah da ist, weiss ich gerade nicht)"),
    ],
)
def test_a_dry_run_shows_what_the_first_and_the_last_person_need(
    store: Store, trigger: dict[str, Any], text: str
) -> None:
    mia, noah = store.add_person("Mia", "owner"), store.add_person("Noah", "child")
    presence = presence_of(store)
    left(presence, mia)
    engine = RoutineEngine(store, builtin_tools(), Speaker(), presence, [])
    routine = active_routine(store, mia, trigger=trigger)

    tried = asyncio.run(dry_run(engine, routine))
    assert tried is not None and tried[1].conditions == [{"text": text, "ok": False}]
    assert text in tried[0]
    left(presence, noah)
    tried = asyncio.run(dry_run(engine, routine))
    assert tried is not None and [step["ok"] for step in tried[1].conditions] == [True]


# A change during the run ----------------------------------------------------------------

Ends = Callable[[RoutineBook, Routine], object]


def deleted(book: RoutineBook, routine: Routine) -> None:
    assert book.delete(routine)


def paused(book: RoutineBook, routine: Routine) -> None:
    assert book.set_status(routine, "paused")


def replaced(book: RoutineBook, routine: Routine) -> None:
    deleted(book, routine)
    new = book.add(
        routine.person_id,
        "Neu",
        "",
        routine.trigger,
        [],
        routine.actions,
        status="active",
        cooldown_minutes=0,
        daily_limit=5,
    )
    assert new.id == routine.id


def paused_and_resumed(book: RoutineBook, routine: Routine) -> None:
    waiting = book.set_status(routine, "paused")
    assert waiting and book.set_status(waiting, "active")


def pebbo_stops(_book: RoutineBook, _routine: Routine) -> None:
    """Ctrl+C. The step that already ran keeps its result, and none begins after it."""


@pytest.mark.parametrize("ends", [None, deleted, paused, replaced, paused_and_resumed, pebbo_stops])
@pytest.mark.parametrize("during", ["words", "tool"])
def test_no_later_step_runs_once_the_routine_ended(store: Store, ends: Ends | None, during: str) -> None:
    mia, book, lights, said = store.add_person("Mia", "owner"), routine_book(store), Lights(), []
    registry = registry_with_lights(lights)

    def happens() -> None:
        if ends is not None and ends_now:
            ends_now.pop()
            registry.stopping = ends is pebbo_stops
            ends(book, routine)

    async def slow(_context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        happens()
        return ToolResult("Der Backofen ist aus.")

    async def speak(text: str, _allowed: Callable[[], bool]) -> bool:
        said.append(text)
        happens()
        return True

    registry.register(Tool("slow", "Dauert.", {"type": "object"}, slow))
    first = {"type": "say", "text": "Los"} if during == "words" else {**LIGHT, "tool": "slow"}
    later: list[dict[str, Any]] = [
        LIGHT,
        {"type": "remind", "text": "Fenster"},
        {"type": "say", "text": "Fertig"},
    ]
    routine = active_routine(store, mia, actions=[first, *later], report=True)
    ends_now = [True]

    run = asyncio.run(RoutineEngine(store, registry, speak).run(routine, Firing("Test"), NOON))

    begun = ["Los"] if during == "words" else []
    if ends is None:
        assert run is not None and run.result == "done"
        assert len(lights.calls) == 1 and len(store.reminders()) == 1 and "Fertig" in said
        return
    assert said == begun and lights.calls == [] and store.reminders() == []
    # A routine that is still there says in its log what was left out. One that got its number does not.
    assert (run is None) == (ends in (deleted, replaced))
    assert len(book.runs()) == (0 if run is None else 1)
    if run is not None:
        assert run.result == "partial" and run.actions[0]["ok"]
        assert [step["outcome"] for step in run.actions][1:] == ["stopped"] * 3


def test_a_tool_that_still_waits_does_not_begin_for_a_paused_routine(store: Store) -> None:
    mia, book, lights = store.add_person("Mia", "owner"), routine_book(store), Lights()
    registry = registry_with_lights(lights)
    routine = active_routine(store, mia, actions=[LIGHT])

    class Waits:
        async def check(self, *_: Any) -> None:
            paused(book, routine)

    registry.guard = Waits()  # type: ignore[assignment]
    run = asyncio.run(RoutineEngine(store, registry).run(routine, Firing("Test"), NOON))

    assert lights.calls == [] and run is not None and run.actions[0]["outcome"] == "stopped"


def test_words_that_a_pause_kept_back_say_so_in_the_log(store: Store) -> None:
    mia, book = store.add_person("Mia", "owner"), routine_book(store)
    routine = active_routine(store, mia)

    async def speak(_text: str, allowed: Callable[[], bool]) -> bool:
        # Another conversation speaks first, and the run is logged meanwhile.
        await asyncio.sleep(0)
        paused(book, routine)
        return allowed()

    async def runs() -> None:
        engine = RoutineEngine(store, builtin_tools(), speak)
        await engine.run(routine, Firing("Test"), NOON)
        await asyncio.gather(*engine._saying)

    asyncio.run(runs())
    assert [step["outcome"] for step in book.runs()[0].actions] == ["stopped"]


# A person who was replaced --------------------------------------------------------------


def watching(store: Store, teacher: Person, watched: Person, kind: str) -> Routine:
    """A routine that says something because of one person."""
    if kind in ("arrive", "leave"):
        return active_routine(store, teacher, trigger={"type": kind, "who": watched.id})
    return active_routine(store, teacher, conditions=[{"type": kind, "who": watched.id}])


@pytest.mark.parametrize("kind", ["arrive", "leave", "person_home", "person_away"])
@pytest.mark.parametrize("restart", [False, True])
def test_a_rule_about_someone_never_counts_for_who_got_the_number(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, restart: bool
) -> None:
    monkeypatch.setenv("PEBBO_QUIET_HOURS", "00:00-00:01")
    file = tmp_path / "home.sqlite3"
    database = Store(file)
    mia, jonas = database.add_person("Mia", "owner"), database.add_person("Jonas", "adult")
    routine = watching(database, mia, jonas, kind)
    noah = replace_person(database, jonas)
    if restart:
        # The voice epochs of a running core are gone then.
        database.close()
        database = Store(file)
    presence = PresenceService(
        away_after=60 if kind == "person_away" else HOUR, epoch_of=database.voice_epoch
    )
    scheduler = RoutineScheduler(database, builtin_tools(), presence=presence)

    async def day() -> list[str]:
        speaker = Speaker()
        scheduler.engine.speak = speaker
        await scheduler.tick(at(MONDAY, 5, 59))
        presence.heard(noah.id, at(MONDAY, 6, 30).timestamp())
        for hour, minute in ((6, 31), (6, 59), (7, 0), (8, 0)):
            await scheduler.tick(at(MONDAY, hour, minute))
        return speaker.said

    assert asyncio.run(day()) == []
    [kept] = routine_book(database).routines()
    assert kept.uid == routine.uid
    # Nobody reads that the rule is about the one who has the number now.
    text = routine_text(kept, database, mia)
    assert "Noah" not in text and "eine gelöschte Person" in text
    runs = routine_book(database).runs()
    if kind.startswith("person"):
        assert runs[0].result == "skipped" and "eine gelöschte Person" in runs[0].conditions[0]["text"]
    else:
        assert runs == []
    database.close()


@pytest.mark.parametrize("kind", ["arrive", "leave", "person_home", "person_away"])
@pytest.mark.parametrize("earlier", [False, True])
def test_a_rule_about_someone_who_is_still_there_goes_on_after_an_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, earlier: bool
) -> None:
    monkeypatch.setenv("PEBBO_QUIET_HOURS", "00:00-00:01")
    file = tmp_path / "home.sqlite3"
    database = Store(file)
    mia, jonas = database.add_person("Mia", "owner"), database.add_person("Jonas", "adult")
    routine = watching(database, mia, jonas, kind)
    database.close()
    if earlier:
        db = sqlite3.connect(file)
        db.execute("DROP TABLE IF EXISTS routine_people")
        db.commit()
        db.close()
    database = Store(file)
    # A voice that is deleted and enrolled again is still the same person's.
    database.reset_voice(jonas.id)
    database.update_person(jonas.id, name="Jon")
    presence = PresenceService(
        away_after=60 if kind == "person_away" else HOUR, epoch_of=database.voice_epoch
    )
    speaker = Speaker()
    scheduler = RoutineScheduler(database, builtin_tools(), speaker, presence)

    async def day() -> None:
        await scheduler.tick(at(MONDAY, 5, 59))
        presence.heard(jonas.id, at(MONDAY, 6, 30).timestamp())
        for hour, minute in ((6, 31), (6, 59), (7, 0), (8, 0)):
            await scheduler.tick(at(MONDAY, hour, minute))

    asyncio.run(day())
    assert speaker.said == ["Guten Morgen"]
    [kept] = routine_book(database).routines()
    assert (kept.uid, kept.status) == (routine.uid, "active") and "Jon " in routine_text(kept, database, mia)
    database.close()


def test_an_update_does_not_bind_a_rule_to_someone_who_came_after_it(tmp_path: Path) -> None:
    file = tmp_path / "home.sqlite3"
    database = Store(file)
    mia, jonas = database.add_person("Mia", "owner"), database.add_person("Jonas", "adult")
    watching(database, mia, jonas, "arrive")
    database.close()
    # The earlier version kept only the number, and somebody new got it.
    db = sqlite3.connect(file)
    db.execute("DROP TABLE IF EXISTS routine_people")
    db.execute("UPDATE people SET name = 'Noah', created_at = created_at + 60 WHERE id = ?", (jonas.id,))
    db.commit()
    db.close()
    database = Store(file)
    presence, speaker = PresenceService(away_after=HOUR), Speaker()
    scheduler = RoutineScheduler(database, builtin_tools(), speaker, presence)
    presence.heard(jonas.id, NOON.timestamp())

    assert asyncio.run(scheduler.tick(NOON)) == [] and speaker.said == []
    database.close()


# A corrected clock ----------------------------------------------------------------------


class Corrected:
    """A core whose clock is set by the test, also across restarts, with a lamp as the effect."""

    def __init__(self, file: Path, monkeypatch: pytest.MonkeyPatch, **routine: Any) -> None:
        self.file, self.stamp = file, 0.0
        monkeypatch.setattr("pebbo.routines.storage.time", SimpleNamespace(time=lambda: self.stamp))
        monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
        self.lights = Lights()
        self.store = Store(file)
        person = self.store.add_person("Mia", "owner")
        fields = {"actions": [LIGHT], "cooldown_minutes": 15, **routine}
        self.number = active_routine(self.store, person, **fields).id
        self.start()

    def start(self) -> None:
        self.presence = PresenceService(away_after=60)
        self.scheduler = RoutineScheduler(
            self.store, registry_with_lights(self.lights), presence=self.presence
        )

    def restart(self) -> None:
        self.store.close()
        self.store = Store(self.file)
        self.start()

    def tick(self, moment: datetime) -> list[str]:
        self.stamp = moment.timestamp()
        return [run.result for run in asyncio.run(self.scheduler.tick(moment))]

    def around(self, moment: datetime) -> list[str]:
        """The checks right before and after a moment."""
        return self.tick(moment - timedelta(seconds=3)) + self.tick(moment + timedelta(seconds=2))

    def comes_home(self, moment: datetime) -> list[str]:
        self.presence.update(moment.timestamp() + 1e9)
        self.scheduler._events.clear()
        self.presence = self.scheduler.engine.presence = PresenceService(away_after=60)
        self.presence.subscribe(self.scheduler._queue)
        self.presence.heard(1, moment.timestamp())
        return self.tick(moment)


def day(number: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 5, number, hour, minute, tzinfo=clock.timezone())


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("ahead", [1, 2, 400])
def test_a_run_from_a_clock_that_was_ahead_does_not_block_the_next_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: bool, ahead: int
) -> None:
    core = Corrected(tmp_path / "home.sqlite3", monkeypatch, daily_limit=1)
    wrong = day(3, 7) + timedelta(days=ahead)
    assert core.around(wrong) == ["done"]
    # The clock is set right on 3 May at ten, so today's seven o'clock has passed.
    core.tick(day(3, 10))
    if restart:
        core.restart()
        core.tick(day(3, 10, 1))
    ran_on = [number for number in range(4, 9) if core.around(day(number, 7)) == ["done"]]

    # The time that already started it does not start it again. Every other one does.
    assert ran_on == [number for number in range(4, 9) if number != 3 + ahead]
    assert len(core.lights.calls) == 1 + len(ran_on)
    runs = routine_book(core.store).runs()
    assert [run.result for run in runs] == ["done"] * len(core.lights.calls)
    # The log keeps what the clock showed.
    assert runs[-1].started_at == wrong.timestamp() + 2
    core.store.close()


@pytest.mark.parametrize("restart", [False, True])
def test_a_clock_set_back_a_little_repeats_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: bool
) -> None:
    core = Corrected(tmp_path / "home.sqlite3", monkeypatch, cooldown_minutes=0)
    assert core.around(day(3, 7)) == ["done"]
    core.tick(day(3, 6, 50))
    if restart:
        core.restart()
        core.tick(day(3, 6, 51))
    assert core.around(day(3, 7)) == [] and len(core.lights.calls) == 1
    assert core.around(day(4, 7)) == ["done"]
    core.store.close()


def test_a_clock_set_forward_and_back_starts_each_time_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core = Corrected(tmp_path / "home.sqlite3", monkeypatch, cooldown_minutes=0)
    core.tick(day(3, 6))
    # Three days ahead for a moment: what lies in between is not made up for.
    assert core.tick(day(6, 6)) == [] and core.around(day(6, 7)) == ["done"]
    core.tick(day(3, 6, 1))
    assert [core.around(day(number, 7)) for number in range(3, 8)] == [["done"]] * 3 + [[], ["done"]]
    core.store.close()


@pytest.mark.parametrize("restart", [False, True])
def test_the_gap_and_the_daily_limit_hold_after_a_correction_and_then_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: bool
) -> None:
    core = Corrected(
        tmp_path / "home.sqlite3",
        monkeypatch,
        trigger={"type": "arrive", "who": "anyone"},
        cooldown_minutes=30,
        daily_limit=2,
    )
    assert core.comes_home(day(20, 12)) == ["done"]
    core.tick(day(3, 10))
    if restart:
        core.restart()
    # How long ago the run really was nobody knows, so its gap begins at the correction.
    assert core.comes_home(day(3, 10, 20)) == ["cooldown"]
    assert core.comes_home(day(3, 10, 31)) == ["done"]
    assert core.comes_home(day(3, 12)) == ["limit"]
    assert core.comes_home(day(4, 9)) == ["done"]
    core.store.close()


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("limits", [{"cooldown_minutes": 60}, {"cooldown_minutes": 0, "daily_limit": 1}])
def test_a_clock_that_was_wrong_for_a_moment_does_not_forget_a_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limits: dict[str, int], restart: bool
) -> None:
    refused = "cooldown" if limits["cooldown_minutes"] else "limit"
    trigger = {"type": "arrive", "who": "anyone"}
    core = Corrected(tmp_path / "home.sqlite3", monkeypatch, trigger=trigger, **limits)
    assert core.comes_home(day(20, 12)) == ["done"]
    # The clock is 17 days behind for five minutes.
    core.tick(day(3, 12, 1))
    if restart:
        core.restart()
    assert core.comes_home(day(3, 12, 2)) == [refused]
    core.tick(day(3, 12, 6))

    assert core.comes_home(day(20, 12, 10)) == [refused]
    [ran] = [run for run in core.scheduler.book.runs() if run.result == "done"]
    assert ran.started_at == day(20, 12).timestamp()
    assert core.scheduler.book.routines()[0].last_run_at == day(20, 12).timestamp()
    assert core.comes_home(day(21, 13)) == ["done"] and len(core.lights.calls) == 2
    core.store.close()


@pytest.mark.parametrize("restart", [False, True])
def test_a_clock_set_back_over_several_days_repeats_none_of_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: bool
) -> None:
    core = Corrected(tmp_path / "home.sqlite3", monkeypatch, cooldown_minutes=0)
    assert [core.around(day(number, 7)) for number in (4, 5, 6)] == [["done"]] * 3
    for _ in range(2):
        core.tick(day(3, 6))
        if restart:
            core.restart()
            core.tick(day(3, 6, 1))
    assert [core.around(day(number, 7)) for number in range(3, 8)] == [["done"], [], [], [], ["done"]]
    core.store.close()


def test_a_used_time_is_kept_much_longer_than_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core = Corrected(tmp_path / "home.sqlite3", monkeypatch)
    [routine] = core.scheduler.book.routines()
    starts = [f"{day(1, 7) + timedelta(days=number):%Y-%m-%d %H:%M}" for number in range(400)]
    assert all(core.scheduler.book.reserve(routine, start) for start in starts)
    core.restart()
    book = core.scheduler.book
    [routine] = book.routines()
    assert not any(book.reserve(routine, start) for start in starts)
    # There is an end to it. What was used longest ago goes first.
    monkeypatch.setattr("pebbo.routines.storage.KEEP_STARTS", 400)
    assert book.reserve(routine, "2030-01-01 07:00")
    assert not any(book.reserve(routine, start) for start in starts[1:])
    assert book.reserve(routine, starts[0])
    core.store.close()


def test_an_update_keeps_the_start_and_the_run_that_were_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core = Corrected(tmp_path / "home.sqlite3", monkeypatch, cooldown_minutes=0)
    assert core.around(day(4, 7)) == ["done"]
    core.store.close()
    # As an earlier version left it.
    db = sqlite3.connect(core.file)
    db.execute("DROP TABLE IF EXISTS routine_starts")
    if "counted_at" in {row[1] for row in db.execute("PRAGMA table_info(routine_runs)")}:
        db.execute("ALTER TABLE routine_runs DROP COLUMN counted_at")
    db.commit()
    db.close()
    core.store = Store(core.file)
    core.start()
    core.tick(day(3, 8))
    assert core.around(day(4, 7)) == [] and core.around(day(5, 7)) == ["done"]
    core.store.close()


def test_a_full_log_does_not_reopen_the_daily_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    trigger = {"type": "arrive", "who": "anyone"}
    core = Corrected(tmp_path / "home.sqlite3", monkeypatch, trigger=trigger, daily_limit=1)
    assert core.comes_home(day(3, 12)) == ["done"]
    book = core.scheduler.book
    [routine] = book.routines()
    for number in range(250):
        stamp = day(3, 12, 1).timestamp() + number
        book.record_run(routine, "Test", [], [], "skipped", started_at=stamp)
    assert core.comes_home(day(3, 14)) == ["limit"]
    # Once it counts for nothing any more, it goes like every other entry.
    late = day(28, 12).timestamp()
    for number in range(250):
        book.record_run(routine, "Test", [], [], "skipped", started_at=late + number)
    assert {run.result for run in book.runs(limit=1000)} == {"skipped"} and len(book.runs(limit=1000)) == 200
    core.store.close()


@pytest.mark.parametrize("restart", [False, True])
def test_a_correction_in_the_night_the_clock_goes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: bool
) -> None:
    trigger = {"type": "time", "at": "02:30", "weekdays": []}
    core = Corrected(tmp_path / "home.sqlite3", monkeypatch, trigger=trigger)

    def local(text: str) -> datetime:
        return datetime.fromisoformat(text).astimezone(clock.timezone())

    # The clock is an hour ahead and shows the second 02:30 when it is the first one.
    assert core.around(local("2027-10-31T01:30Z")) == ["done"]
    core.tick(local("2027-10-31T00:20Z"))
    if restart:
        core.restart()
        core.tick(local("2027-10-31T00:21Z"))
    assert core.around(local("2027-10-31T00:30Z")) == []
    assert core.around(local("2027-10-31T01:30Z")) == []
    assert core.around(local("2027-11-01T01:30Z")) == ["done"]
    core.store.close()
