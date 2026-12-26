"""When a routine must not act: unknown presence, a change during the run, a replaced person and a
corrected clock (decision 181). All people and devices are synthetic, and no model is needed."""

import asyncio
from datetime import timedelta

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
from pebbo.routines.engine import RoutineEngine, RoutineScheduler
from pebbo.store import Person, Store
from pebbo.tools import builtin_tools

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
