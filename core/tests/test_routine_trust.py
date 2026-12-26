"""When a routine must not act: unknown presence, a change during the run, a replaced person and a
corrected clock (decision 181). All people and devices are synthetic, and no model is needed."""

import asyncio
from collections.abc import Callable
from datetime import timedelta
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
    store,
)

from pebbo.presence import PresenceService
from pebbo.routines.engine import Firing, RoutineEngine, RoutineScheduler
from pebbo.routines.storage import Routine, RoutineBook, routine_book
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


@pytest.mark.parametrize("ends", [None, deleted, paused, replaced, paused_and_resumed])
@pytest.mark.parametrize("during", ["words", "tool"])
def test_no_later_step_runs_once_the_routine_ended(store: Store, ends: Ends | None, during: str) -> None:
    mia, book, lights, said = store.add_person("Mia", "owner"), routine_book(store), Lights(), []
    registry = registry_with_lights(lights)

    def happens() -> None:
        if ends is not None and ends_now:
            ends_now.pop()
            ends(book, routine)

    async def slow(_context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        happens()
        return ToolResult("Der Backofen ist aus.")

    async def speak(text: str, _allowed: Callable[[], bool]) -> int:
        said.append(text)
        happens()
        return 1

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
        assert run.result == "partial"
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
