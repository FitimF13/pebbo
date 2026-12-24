"""The days Pebbo reads back in the phone chat and acts on after a separate yes."""

import asyncio
import json
from collections.abc import Callable
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from test_routine_chat import TEACH, YES, Home, home, light, mia, sara, store
from test_routines import call

from pebbo import clock
from pebbo.routines.engine import StateChange
from pebbo.routines.model import (
    CLOCK_TRIGGERS,
    CONDITION_TYPES,
    FORMAT_FIELDS,
    TRIGGER_TYPES,
    RoutineError,
    parse_weekdays,
)
from pebbo.routines.storage import routine_book
from pebbo.routines.structure import RoutineRequest
from pebbo.routines.sun import sun_times
from pebbo.routines.tools import DISCARDED, NEEDS_OWNER, NOTHING_OPEN, SAVE_QUESTION, TEACH_PARAMETERS
from pebbo.store import Person, Store
from pebbo.tools import builtin_tools

__all__ = ["home", "mia", "sara", "store"]
pytestmark = pytest.mark.usefixtures("only_stand_in_models")


@pytest.fixture(autouse=True)
def monday(monkeypatch: pytest.MonkeyPatch) -> None:
    start = datetime(2027, 2, 1, tzinfo=clock.timezone())
    monkeypatch.setattr(clock, "now", lambda: start)
    monkeypatch.setattr("pebbo.routines.storage.time", SimpleNamespace(time=start.timestamp))
    monkeypatch.setattr("pebbo.routines.engine.time", SimpleNamespace(time=start.timestamp))
    monkeypatch.setenv("PEBBO_LATITUDE", "47")
    monkeypatch.setenv("PEBBO_LONGITUDE", "8")


def switched_days(home: Home, trigger: str = "time") -> list[int]:
    days = []
    for day in range(7):
        before = len(home.switched)
        at = "14:00"
        if trigger in ("sunrise", "sunset"):
            date = clock.now().date() + timedelta(days=day)
            rise, setting = sun_times(date, 47, 8, clock.timezone())
            moment = rise if trigger == "sunrise" else setting
            assert moment is not None
            at = moment.strftime("%H:%M")
        home.at(at, day)
        for switch in home.switched[before:]:
            assert switch == ("Küchenlicht", "on")
            days.append(day)
    return days


@pytest.mark.parametrize(
    ("days", "readback", "expected"),
    [
        ([1], "Am Montag", [0]),
        (["1"], "Am Montag", [0]),
        ([7], "Am Sonntag", [6]),
        (["7"], "Am Sonntag", [6]),
        (["Mo", "Fr"], "Am Montag und Freitag", [0, 4]),
        (["werktags"], "Montag bis Freitag", [0, 1, 2, 3, 4]),
        (["weekends"], "Am Wochenende", [5, 6]),
        (["täglich"], "Jeden Tag", []),
        ([], "Jeden Tag", []),
    ],
)
def test_weekdays_in_chat_and_on_the_lamp(
    home: Home, sara: Person, days: list[int | str], readback: str, expected: list[int]
) -> None:
    phone = home.phone(sara)
    routine = light(trigger={"type": "time", "at": "14:00", "weekdays": days})
    said = phone.says("Schalte das Küchenlicht um zwei Uhr nachmittags ein", TEACH, routine=routine)
    assert home.statuses() == ["draft"] and said.endswith(SAVE_QUESTION) and not home.switched
    phone.says("Ja", YES)
    assert home.statuses() == ["active"]
    assert switched_days(home) == (expected or list(range(7)))
    assert home.only().trigger["weekdays"] == expected
    assert f"{readback} um 14:00" in said


@pytest.mark.parametrize(
    ("field", "days"),
    [
        ("trigger", [8]),
        ("trigger", ["8"]),
        ("trigger", [True]),
        ("trigger", ["Mo", 9]),
        ("trigger", ["Monster"]),
        ("trigger", ["täglich ausser Sonntag"]),
        ("condition", [8]),
        ("condition", [False]),
        ("sunrise", ["Mo", 0]),
        ("sunset", ["daily", "Sun"]),
    ],
)
def test_invalid_weekdays_never_switch_the_lamp(
    home: Home, sara: Person, field: str, days: list[object]
) -> None:
    phone = home.phone(sara)
    routine = light("14:00")
    if field == "condition":
        routine["conditions"] = [{"type": "weekday", "days": days}]
    elif field == "trigger":
        routine["trigger"]["weekdays"] = days
    else:
        routine["trigger"] = {"type": field, "weekdays": days}
    said = phone.says("Schalte das Küchenlicht um zwei ein", TEACH, routine=routine)
    drafts = home.statuses()
    reply = phone.says("Ja", YES)
    assert switched_days(home, field) == []
    assert drafts == home.statuses() == []
    assert "Wochentagen" in said and said.endswith("?") and SAVE_QUESTION not in said
    assert reply == NOTHING_OPEN


@pytest.mark.parametrize("kind", ["sunrise", "sunset"])
def test_sun_trigger_and_weekday_condition_both_limit_the_run(home: Home, sara: Person, kind: str) -> None:
    phone = home.phone(sara)
    routine = light(
        trigger={"type": kind, "weekdays": ["5", "Sa"]},
        conditions=[{"type": "weekday", "days": [6, "7"]}],
    )
    said = phone.says("Nur am Wochenende", TEACH, routine=routine)
    assert "Am Freitag und Samstag" in said and "wenn Wochenende ist" in said
    assert said.endswith(SAVE_QUESTION)
    phone.says("Ja", YES)
    assert home.only().trigger["weekdays"] == [4, 5]
    assert home.only().conditions == [{"type": "weekday", "days": [5, 6]}]
    assert switched_days(home, kind) == [5]


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"days": []},
        {"days": ""},
        {"days": None},
        {"days": ["daily"]},
        {"days": False, "weekdays": ["Mo"]},
        {"days": ["Fr"], "weekdays": ["Mo"]},
    ],
)
def test_a_weekday_condition_needs_unambiguous_days(home: Home, sara: Person, fields: dict[str, Any]) -> None:
    phone = home.phone(sara)
    routine = light("14:00", conditions=[{"type": "weekday", **fields}])
    said = phone.says("Nur an bestimmten Tagen", TEACH, routine=routine)
    assert "Wochentagen" in said
    assert not home.statuses()


@pytest.mark.parametrize(
    "routine",
    [
        light(trigger={"type": "time", "at": "14:00", "days": ["Mo"]}),
        light(trigger={"type": "sunrise", "days": ["Mo"]}),
        light(trigger={"type": "sunset", "days": ["Mo"]}),
        light(trigger={"type": "sunset", "weekdays": [], "days": [8]}),
        light(
            trigger={"type": "time", "at": "14:00", "weekdays": ["Mo"]},
            conditions=[{"type": "weekday", "days": ["So"]}],
        ),
        light(conditions=[{"type": "weekday", "days": ["Sa"]}, {"type": "weekday", "days": ["So"]}]),
    ],
)
def test_misplaced_or_conflicting_days_need_clarification(
    home: Home, sara: Person, routine: dict[str, Any]
) -> None:
    said = home.phone(sara).says("Nur an bestimmten Tagen", TEACH, routine=routine)
    assert "Wochentagen" in said and not home.statuses()


@pytest.mark.parametrize(
    "value",
    [
        0,
        "0",
        -1,
        8,
        "8",
        1.0,
        True,
        False,
        None,
        "",
        " ",
        {},
        [0, 1],
        [1, 2, 3, 4, 5, 6, 7, 8],
        ["Mo", ""],
        ["1", False],
        ["Sunshine"],
        ["werktags ausser Freitag"],
        ["daily except Sunday"],
        ["Mo", "täglich"],
        ["daily", 8],
        ["Mo", "Tux"],
        ["Monday", "not Sunday"],
        ["1.0"],
        ["1s"],
        ["²"],
        ["Mo", ["Di"]],
    ],
)
def test_a_bad_day_invalidates_the_whole_selection(value: object) -> None:
    with pytest.raises(RoutineError, match="Wochentagen"):
        parse_weekdays(value)


def test_equivalent_weekday_spellings() -> None:
    for index in range(7):
        for day in (index + 1, str(index + 1), clock.WEEKDAYS[index]):
            assert parse_weekdays(day) == parse_weekdays([day]) == [index]
    assert parse_weekdays("Mo., Mittwochs und Fr.") == [0, 2, 4]
    assert parse_weekdays("Mon/Tue; WEDS and Thurs.") == [0, 1, 2, 3]
    assert parse_weekdays(["Sundays", "Sonntag", "SAT", "Fridays"]) == [4, 5, 6]
    assert parse_weekdays("Mo-Fr") == parse_weekdays("weekdays") == [0, 1, 2, 3, 4]
    assert parse_weekdays("werktags.") == parse_weekdays("Montag bis Freitag")
    assert parse_weekdays("weekend") == parse_weekdays("Wochenende") == [5, 6]
    assert parse_weekdays("jeden Tag") == parse_weekdays("daily") == parse_weekdays("täglich.") == []
    assert parse_weekdays([1, "2", 3, "4", 5, "6", 7]) == []


def test_an_invalid_correction_cannot_activate_either_version(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    phone.says("Jeden Tag um zwei das Licht an", TEACH, routine=light("14:00"))
    before = home.only()
    change = light(trigger={"type": "time", "at": "14:00", "weekdays": ["täglich ausser Sonntag"]})
    said = phone.says("Ja, aber nicht am Sonntag", YES, consent="aenderung", routine=change)
    assert "Wochentagen" in said and SAVE_QUESTION not in said
    assert home.only() == before
    again = phone.says("Ja", YES)
    assert "Jeden Tag um 14:00" in again and again.endswith(SAVE_QUESTION)
    assert home.only() == before and not switched_days(home)


def test_copying_the_draft_to_change_only_the_time_keeps_the_days(store: Store, sara: Person) -> None:
    async def change_time(request: RoutineRequest, _schema: dict[str, Any]) -> dict[str, Any]:
        draft: dict[str, Any] = json.loads(request.draft)
        draft["trigger"]["at"] = "15:00"
        return draft

    registry = builtin_tools(change_time)
    first = call(
        registry,
        store,
        sara,
        "teach_routine",
        trigger={"type": "time", "at": "14:00", "weekdays": ["Mo", "Fr", "So"]},
        conditions=[{"type": "weekday", "weekdays": ["Fr", "So"]}],
        actions=[{"type": "say", "text": "Hallo"}],
    )
    assert first.outcome == "draft"
    changed = call(registry, store, sara, "teach_routine", text="Lieber um drei")
    assert changed.outcome == "draft"
    assert "Am Montag, Freitag und Sonntag um 15:00, wenn es Freitag oder Sonntag ist" in changed.say
    [saved] = routine_book(store).routines()
    assert saved.trigger["weekdays"] == [0, 4, 6]
    assert saved.conditions == [{"type": "weekday", "days": [4, 6]}]


def test_valid_days_do_not_replace_owner_approval(home: Home, mia: Person) -> None:
    routine = light(affects_others=True, trigger={"type": "time", "at": "14:00", "weekdays": ["Mo"]})
    phone = home.phone(mia)
    said = phone.says("Montags für alle das Licht an", TEACH, routine=routine)
    assert NEEDS_OWNER in said
    phone.says("Ja", YES)
    assert home.only().waiting_for_owner and not switched_days(home)


EVENTS: list[dict[str, Any]] = [
    {"type": "arrive", "who": "ich"},
    {"type": "leave", "who": "ich"},
    {"type": "device", "entity": "binary_sensor.door", "to": "on"},
]
OTHER_CONDITIONS: list[dict[str, Any]] = [
    {"type": "time_window", "from": "13:00", "to": "15:00"},
    {"type": "quiet_hours"},
    {"type": "outside_quiet_hours"},
    {"type": "person_home", "who": "ich"},
    {"type": "person_away", "who": "ich"},
    {"type": "nobody_home"},
    {"type": "someone_home"},
    {"type": "device_state", "entity": "binary_sensor.door", "state": "on"},
]
MISPLACED: list[dict[str, Any]] = [
    {"weekdays": ["Mo"]},
    {"days": ["Mo"]},
    {"weekdays": "Sa"},
    {"days": [1]},
    {"weekdays": [8]},
    {"days": ["Monster"]},
    {"weekdays": False},
    {"days": None},
    {"weekdays": [], "days": ["Mo"]},
    {"weekdays": ["Mo"], "days": []},
]


def test_every_kind_of_trigger_and_condition_is_covered_here() -> None:
    """A new kind has to use days or ask about them, too."""
    assert {part["type"] for part in EVENTS} == set(TRIGGER_TYPES) - CLOCK_TRIGGERS
    assert {part["type"] for part in OTHER_CONDITIONS} == set(CONDITION_TYPES) - {"weekday"}


def by_type(part: dict[str, Any]) -> str:
    return str(part.get("type", part))


class Door:
    """A stand-in door whose state routines can watch."""

    opens: Callable[[], None]

    async def get_state(self, _entity: str) -> str | None:
        return "on"

    def subscribe(self, listener: Callable[[StateChange], None]) -> None:
        self.opens = lambda: listener(StateChange("binary_sensor.door", "off", "on"))


@pytest.fixture
def door(home: Home) -> Door:
    door = Door()
    home.scheduler.add_state_source(door)
    return door


def event_days(home: Home, door: Door, person: Person) -> list[int]:
    """The days the lamp switches when the person comes, the door opens and the person goes each day."""
    presence = home.scheduler.engine.presence
    days = []
    for day in range(7):
        noon = clock.now() + timedelta(days=day, hours=14)
        before = len(home.switched)
        presence.heard(person.id, noon.timestamp())
        door.opens()
        asyncio.run(home.scheduler.tick(noon))
        asyncio.run(home.scheduler.tick(noon + timedelta(hours=2)))
        days += [day] * (len(home.switched) - before)
    return days


@pytest.mark.parametrize("days", MISPLACED, ids=str)
@pytest.mark.parametrize("trigger", EVENTS, ids=by_type)
def test_days_on_an_event_trigger_are_never_dropped(
    home: Home, door: Door, sara: Person, trigger: dict[str, Any], days: dict[str, Any]
) -> None:
    phone = home.phone(sara)
    said = phone.says("Montags das Licht an", TEACH, routine=light(trigger=trigger | days))
    drafts = home.statuses()
    reply = phone.says("Ja", YES)
    assert event_days(home, door, sara) == []
    assert drafts == home.statuses() == []
    assert "Wochentagen" in said and said.endswith("?") and SAVE_QUESTION not in said
    assert reply == NOTHING_OPEN


@pytest.mark.parametrize("days", MISPLACED, ids=str)
@pytest.mark.parametrize("condition", OTHER_CONDITIONS, ids=by_type)
def test_days_on_another_condition_are_never_dropped(
    home: Home, door: Door, sara: Person, condition: dict[str, Any], days: dict[str, Any]
) -> None:
    phone = home.phone(sara)
    said = phone.says("Montags um zwei", TEACH, routine=light("14:00", conditions=[condition | days]))
    drafts = home.statuses()
    reply = phone.says("Ja", YES)
    assert switched_days(home) == []
    assert drafts == home.statuses() == []
    assert "Wochentagen" in said and said.endswith("?") and SAVE_QUESTION not in said
    assert reply == NOTHING_OPEN


@pytest.mark.parametrize("field", ["days", "weekdays"])
@pytest.mark.parametrize(
    ("first", "change"),
    [
        *((light(trigger=event), {"trigger": event}) for event in EVENTS),
        (light("14:00", conditions=[OTHER_CONDITIONS[0]]), {"conditions": [OTHER_CONDITIONS[0]]}),
    ],
    ids=["arrive", "leave", "device", "time_window"],
)
def test_a_correction_with_misplaced_days_cannot_activate_either_version(
    home: Home, door: Door, sara: Person, first: dict[str, Any], change: dict[str, Any], field: str
) -> None:
    phone = home.phone(sara)
    assert phone.says("Mach das Licht an", TEACH, routine=first).endswith(SAVE_QUESTION)
    before = home.only()
    if "trigger" in change:
        changed = first | {"trigger": change["trigger"] | {field: ["Mo"]}}
    else:
        changed = first | {"conditions": [change["conditions"][0] | {field: ["Mo"]}]}
    said = phone.says("Ja, aber nur am Montag", YES, consent="aenderung", routine=changed)
    assert "Wochentagen" in said and SAVE_QUESTION not in said
    assert home.only() == before
    again = phone.says("Ja", YES)
    assert again.endswith(SAVE_QUESTION)
    assert home.only() == before
    assert not event_days(home, door, sara) and not switched_days(home)


@pytest.mark.parametrize("trigger", EVENTS, ids=by_type)
def test_a_weekday_condition_limits_an_event_trigger(
    home: Home, door: Door, sara: Person, trigger: dict[str, Any]
) -> None:
    phone = home.phone(sara)
    routine = light(trigger=trigger, conditions=[{"type": "weekday", "days": ["Mo", "Sa"]}])
    said = phone.says("Nur montags und samstags", TEACH, routine=routine)
    assert "und es Montag oder Samstag ist" in said and said.endswith(SAVE_QUESTION)
    phone.says("Ja", YES)
    assert event_days(home, door, sara) == [0, 5]


@pytest.mark.parametrize("days", [{"weekdays": []}, {"days": []}, {"weekdays": ["täglich"]}], ids=str)
@pytest.mark.parametrize("trigger", EVENTS, ids=by_type)
def test_every_day_on_an_event_trigger_restricts_nothing(
    home: Home, door: Door, sara: Person, trigger: dict[str, Any], days: dict[str, Any]
) -> None:
    phone = home.phone(sara)
    routine = light(
        trigger=trigger | days, conditions=[{"type": "time_window", "from": "13:00", "to": "17:00"} | days]
    )
    assert phone.says("Jeden Tag", TEACH, routine=routine).endswith(SAVE_QUESTION)
    phone.says("Ja", YES)
    assert not {"days", "weekdays"} & {*home.only().trigger, *home.only().conditions[0]}
    assert event_days(home, door, sara) == list(range(7))


CLOCKS: list[dict[str, Any]] = [
    {"type": "time", "at": "14:00"},
    {"type": "sunrise"},
    {"type": "sunset", "offset_minutes": 10},
]
WEEKDAY: dict[str, Any] = {"type": "weekday", "days": ["Mo", "Fr"]}
# Fields the format does not have, as a model may still name them.
UNKNOWN: list[dict[str, Any]] = [
    {"weekday": ["Mo"]},
    {"day": "Montag"},
    {"Weekdays": ["Mo"]},
    {"wochentage": "werktags"},
    {"days_of_week": [1]},
    {"monday": True},
    {"weekday": [8]},
    {"repeat": "montags"},
    {"on": ["Mo", "Fr"]},
    {"schedule": {"days": ["Mo"]}},
    {"filters": [{"type": "weekday", "day": "Mo"}]},
]
WORDS = "An welchen Wochentagen soll die Routine laufen?"


def taught(store: Store, person: Person, **routine: Any) -> str:
    """What Pebbo says to a routine as the model fills it in. Without a draft there is nothing to confirm."""
    routine = {"name": "Licht", "actions": [{"type": "say", "text": "Hallo"}], **routine}
    result = call(builtin_tools(), store, person, "teach_routine", **routine)
    drafts = routine_book(store).routines()
    assert len(drafts) == (result.outcome == "draft")
    return result.say if not drafts else SAVE_QUESTION


@pytest.mark.parametrize(
    "extra", [{"weekdays": ["Mo"]}, {"days": []}, {"days": ["täglich"]}, *UNKNOWN], ids=str
)
@pytest.mark.parametrize("trigger", [*CLOCKS, *EVENTS], ids=by_type)
def test_days_beside_the_trigger_are_never_dropped(
    store: Store, sara: Person, door: Door, trigger: dict[str, Any], extra: dict[str, Any]
) -> None:
    assert taught(store, sara, trigger=trigger, **extra) == WORDS


@pytest.mark.parametrize("extra", UNKNOWN, ids=str)
@pytest.mark.parametrize("trigger", [*CLOCKS, *EVENTS], ids=by_type)
def test_days_in_an_unknown_field_of_a_trigger_are_never_dropped(
    store: Store, sara: Person, door: Door, trigger: dict[str, Any], extra: dict[str, Any]
) -> None:
    assert taught(store, sara, trigger=trigger | extra) == WORDS


@pytest.mark.parametrize("extra", UNKNOWN, ids=str)
@pytest.mark.parametrize("condition", [WEEKDAY, *OTHER_CONDITIONS], ids=by_type)
def test_days_in_an_unknown_field_of_a_condition_are_never_dropped(
    store: Store, sara: Person, door: Door, condition: dict[str, Any], extra: dict[str, Any]
) -> None:
    assert taught(store, sara, trigger=CLOCKS[0], conditions=[condition | extra]) == WORDS


@pytest.mark.parametrize("field", ["conditions", "condition"])
@pytest.mark.parametrize("condition", [WEEKDAY, *OTHER_CONDITIONS], ids=by_type)
@pytest.mark.parametrize("trigger", [*CLOCKS, *EVENTS], ids=by_type)
def test_a_condition_inside_the_trigger_is_never_dropped(
    store: Store, sara: Person, door: Door, trigger: dict[str, Any], condition: dict[str, Any], field: str
) -> None:
    expected = WORDS if condition is WEEKDAY else "Eine Bedingung habe ich nicht verstanden."
    assert taught(store, sara, trigger=trigger | {field: [condition]}) == expected
    assert taught(store, sara, trigger=trigger | {field: condition}) == expected


@pytest.mark.parametrize("extra", [{"weekdays": ["Mo"]}, {"days": ["Mo"]}, *UNKNOWN], ids=str)
@pytest.mark.parametrize(
    "action",
    [
        {"type": "say", "text": "Hallo"},
        {"type": "remind", "text": "Post"},
        {"type": "tool", "tool": "list_events", "arguments": {"day": "heute"}},
    ],
    ids=by_type,
)
def test_days_on_an_action_are_never_dropped(
    store: Store, sara: Person, action: dict[str, Any], extra: dict[str, Any]
) -> None:
    if action["type"] == "tool":
        # A day the tool asks for is the tool's. Any other one would be lost there, too.
        inside = action | {"arguments": extra | action["arguments"]}
        expected = SAVE_QUESTION if "day" in extra else WORDS
        assert taught(store, sara, trigger=CLOCKS[0], actions=[inside]) == expected
        for draft in routine_book(store).routines():
            assert routine_book(store).delete(draft)
    assert taught(store, sara, trigger=CLOCKS[0], actions=[action | extra]) == WORDS


def test_what_names_no_day_or_belongs_to_a_tool_needs_no_question(store: Store, sara: Person) -> None:
    said = taught(
        store,
        sara,
        name="Montag",
        text="Montags um zwei",
        trigger=CLOCKS[0] | {"weekdays": ["Mo"], "who": "", "entity": "", "conditions": [], "priority": "1"},
        conditions=[OTHER_CONDITIONS[0] | {"days": [], "who": ""}],
        actions=[
            {"type": "tool", "tool": "list_events", "arguments": {"day": "heute"}},
            {"type": "say", "text": "Montag"},
        ],
        daily_limit=1,
        note="Das ist so gewünscht",
    )
    assert said == SAVE_QUESTION


def test_the_known_fields_are_those_the_model_is_told_about() -> None:
    def names(schema: dict[str, Any]) -> set[str]:
        inner = schema.get("properties", {})
        found = set(inner).union(*(names(part) for part in inner.values()))
        return found | names(schema["items"]) if "items" in schema else found

    assert names(TEACH_PARAMETERS) == FORMAT_FIELDS


LOST: list[dict[str, Any]] = [
    light("14:00", weekdays=["Mo"]),
    light(trigger={"type": "time", "at": "14:00", "weekday": ["Mo"]}),
    light(trigger={"type": "time", "at": "14:00", "conditions": [{"type": "weekday", "days": ["Mo"]}]}),
]


@pytest.mark.parametrize("routine", LOST, ids=["beside", "singular", "inside"])
def test_days_lost_on_the_way_never_switch_the_lamp(
    home: Home, sara: Person, routine: dict[str, Any]
) -> None:
    phone = home.phone(sara)
    assert phone.says("Montags um zwei das Licht an", TEACH, routine=routine) == WORDS
    assert phone.says("Ja", YES) == NOTHING_OPEN
    assert not home.statuses() and not switched_days(home)


@pytest.mark.parametrize("routine", LOST, ids=["beside", "singular", "inside"])
def test_a_no_after_a_failed_correction_discards_the_old_draft(
    home: Home, sara: Person, routine: dict[str, Any]
) -> None:
    phone = home.phone(sara)
    phone.says("Jeden Tag um zwei das Licht an", TEACH, routine=light("14:00"))
    before = home.only()
    assert phone.says("Ja, aber nur montags", YES, consent="aenderung", routine=routine) == WORDS
    assert home.only() == before
    said = phone.says("Nein, dann lass es", ("discard_routine", {}), consent="bitte")
    assert said == DISCARDED and not home.statuses()
    assert phone.says("Ja", YES) == NOTHING_OPEN
    assert not home.statuses() and not switched_days(home)
