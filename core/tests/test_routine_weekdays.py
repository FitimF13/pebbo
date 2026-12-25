"""The days Pebbo reads back in the phone chat and acts on after a separate yes."""

import asyncio
import json
from collections.abc import Callable
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from routine_probe import TURN_ON
from test_routine_chat import TEACH, YES, Home, home, light, mia, sara, store
from test_routines import call

from pebbo import clock
from pebbo.routines.engine import StateChange
from pebbo.routines.model import (
    ACTION_TYPES,
    CLOCK_TRIGGERS,
    CONDITION_TYPES,
    READ_FIELDS,
    ROUTINE_FIELDS,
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


@pytest.mark.parametrize("extra", [{"weekdays": ["Mo"]}, {"days": ["täglich"]}, *UNKNOWN], ids=str)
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
        trigger=CLOCKS[0] | {"weekdays": ["Mo"], "who": "", "entity": "", "conditions": []},
        conditions=[OTHER_CONDITIONS[0] | {"days": [], "who": ""}],
        actions=[
            {"type": "tool", "tool": "list_events", "arguments": {"day": "heute"}},
            {"type": "say", "text": "Montag"},
        ],
        daily_limit=1,
        note="Das ist so gewünscht",
        priority="1",
    )
    assert said == SAVE_QUESTION


def test_the_known_fields_are_those_the_model_is_told_about() -> None:
    told = TEACH_PARAMETERS["properties"]
    assert set(told) == ROUTINE_FIELDS
    for place, kinds in (
        ("trigger", TRIGGER_TYPES),
        ("conditions", CONDITION_TYPES),
        ("actions", ACTION_TYPES),
    ):
        part = told[place].get("items", told[place])
        assert tuple(READ_FIELDS[place]) == kinds
        # A weekday condition also takes the trigger's name for the days.
        alias = {"weekdays"} if place == "conditions" else set()
        assert {"type"}.union(*READ_FIELDS[place].values()) == set(part["properties"]) | alias


def lamp(extra: dict[str, Any]) -> dict[str, Any]:
    """A lamp every day at two, with more arguments than the tool takes."""
    return lamp_with({"name": "Küchenlicht", **extra})


def lamp_with(arguments: object) -> dict[str, Any]:
    return light("14:00", actions=[{"type": "tool", "tool": TURN_ON, "arguments": arguments}])


LOST: list[dict[str, Any]] = [
    light("14:00", weekdays=["Mo"]),
    light(trigger={"type": "time", "at": "14:00", "weekday": ["Mo"]}),
    light(trigger={"type": "time", "at": "14:00", "conditions": [{"type": "weekday", "days": ["Mo"]}]}),
    lamp({"weekdays": ["Mo"]}),
    lamp({"repeat": "jeden Montag"}),
    lamp({"weekday": 0}),
    lamp({"sunday": False}),
    lamp_with('{"name": "Küchenlicht", "weekdays": ["Mo"]}'),
    lamp_with([{"name": "Küchenlicht"}, {"weekdays": ["Mo"]}]),
    light(trigger={"type": "time", "at": "14:00", "from": "Mo", "to": "Fr"}),
]
LOST_WHERE = ["beside", "singular", "inside", "tool", "tool words", "zero", "false", "text", "list", "range"]


@pytest.mark.parametrize("routine", LOST, ids=LOST_WHERE)
def test_days_lost_on_the_way_never_switch_the_lamp(
    home: Home, sara: Person, routine: dict[str, Any]
) -> None:
    phone = home.phone(sara)
    assert phone.says("Montags um zwei das Licht an", TEACH, routine=routine) == WORDS
    assert phone.says("Ja", YES) == NOTHING_OPEN
    assert not home.statuses() and not switched_days(home)


@pytest.mark.parametrize("routine", LOST, ids=LOST_WHERE)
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


# Whatever the field is called, these limit the days.
LIMITS: list[object] = [
    "montags und freitags",
    "jeden Montag",
    "Mo bis Fr",
    "mo - fr",
    "nur am Montagabend",
    "every monday",
    "täglich ausser Sonntag",
    ["jeden Dienstag"],
    {"Mo": True},
    {"so": True},
    {"rule": {"list": ["Sa"]}},
]


@pytest.mark.parametrize("limit", LIMITS, ids=str)
def test_words_that_name_a_day_are_found_wherever_nothing_reads_them(
    store: Store, sara: Person, door: Door, limit: object
) -> None:
    say = {"type": "say", "text": "Hallo"}
    remind = {"type": "remind", "text": "Post"}
    events = {"type": "tool", "tool": "list_events", "arguments": {"day": "heute", "repeat": limit}}
    assert taught(store, sara, trigger=CLOCKS[0], repeat=limit) == WORDS
    for trigger in (*CLOCKS, *EVENTS):
        assert taught(store, sara, trigger=trigger | {"repeat": limit}) == WORDS
    for condition in (WEEKDAY, *OTHER_CONDITIONS):
        assert taught(store, sara, trigger=CLOCKS[0], conditions=[condition | {"repeat": limit}]) == WORDS
    for action in (say | {"repeat": limit}, remind | {"repeat": limit}, events):
        assert taught(store, sara, trigger=CLOCKS[0], actions=[action]) == WORDS


@pytest.mark.parametrize("extra", [{"from": "Mo", "to": "Fr"}, {"to": "Fr"}, {"who": "montags"}], ids=str)
@pytest.mark.parametrize("trigger", CLOCKS, ids=by_type)
def test_days_in_a_field_of_another_kind_are_never_dropped(
    store: Store, sara: Person, trigger: dict[str, Any], extra: dict[str, Any]
) -> None:
    assert taught(store, sara, trigger=trigger | extra) == WORDS


@pytest.mark.parametrize(
    "extra",
    [
        {"date": "2027-02-01"},
        {"every": "2 weeks"},
        {"interval": 2},
        {"except": "Feiertage"},
        {"once": False},
        {"repeat": "täglich"},
    ],
    ids=str,
)
def test_a_trigger_or_condition_with_an_unknown_field_is_refused(
    store: Store, sara: Person, door: Door, extra: dict[str, Any]
) -> None:
    for trigger in (*CLOCKS, *EVENTS):
        said = taught(store, sara, trigger=trigger | extra)
        assert said == "Eine Angabe zum Start habe ich nicht verstanden. Wann soll die Routine laufen?"
    for condition in (WEEKDAY, *OTHER_CONDITIONS):
        said = taught(store, sara, trigger=CLOCKS[0], conditions=[condition | extra])
        assert said == "Eine Bedingung habe ich nicht verstanden."


@pytest.mark.parametrize("trigger", CLOCKS, ids=by_type)
def test_a_range_on_a_clock_trigger_is_refused(store: Store, sara: Person, trigger: dict[str, Any]) -> None:
    said = taught(store, sara, trigger=trigger | {"from": 1, "to": 5})
    assert said == "Eine Angabe zum Start habe ich nicht verstanden. Wann soll die Routine laufen?"


@pytest.mark.parametrize("extra", [{"date": ""}, {"once": None}, {"rule": {}}, {"who": "ich"}], ids=str)
def test_a_field_that_limits_nothing_needs_no_question(
    store: Store, sara: Person, extra: dict[str, Any]
) -> None:
    assert taught(store, sara, trigger=CLOCKS[0] | extra) == SAVE_QUESTION


@pytest.mark.parametrize(
    "extra",
    [
        {"percentage": 50},
        {"voltage": "230"},
        {"stage": 1},
        {"tags": ["licht"]},
        {"birthday": "1. Mai"},
        {"weekdays": []},
        {"note": "so wie immer, do it"},
    ],
    ids=str,
)
def test_an_argument_the_tool_does_not_take_is_left_out_if_it_names_no_day(
    home: Home, sara: Person, extra: dict[str, Any]
) -> None:
    phone = home.phone(sara)
    assert phone.says("Um zwei das Licht an", TEACH, routine=lamp(extra)).endswith(SAVE_QUESTION)
    assert home.only().actions[0]["arguments"] == {"name": "Küchenlicht"}
    phone.says("Ja", YES)
    assert switched_days(home) == list(range(7))


@pytest.mark.parametrize("day", ["heute", "Montag"])
def test_the_day_a_tool_asks_for_reaches_the_tool_through_the_chat(
    home: Home, sara: Person, day: str
) -> None:
    action = {"type": "tool", "tool": "list_events", "arguments": {"day": day}}
    said = home.phone(sara).says(
        "Sag mir um zwei die Termine", TEACH, routine=light("14:00", actions=[action])
    )
    assert said.endswith(SAVE_QUESTION)
    assert home.only().actions[0]["arguments"] == {"day": day}


UNCLEAR_ACTION = "Was genau ich dann tun soll, habe ich nicht verstanden. Sag es bitte noch einmal."


@pytest.mark.parametrize(
    "arguments",
    ['{"name": "Küchenlicht"}', [{"name": "Küchenlicht"}], ["Küchenlicht"], "Küchenlicht", 0, False],
)
def test_arguments_that_are_no_object_never_reach_every_device(
    home: Home, sara: Person, arguments: object
) -> None:
    phone = home.phone(sara)
    assert phone.says("Um zwei das Küchenlicht an", TEACH, routine=lamp_with(arguments)) == UNCLEAR_ACTION
    assert phone.says("Ja", YES) == NOTHING_OPEN
    assert not home.statuses() and not switched_days(home)


@pytest.mark.parametrize(
    "part",
    [
        {"trigger": 1},
        {"trigger": ["time", "14:00"]},
        {"trigger": '{"type": "time", "at": "14:00"}'},
        {"conditions": 0},
        {"conditions": False},
        {"conditions": '[{"type": "quiet_hours"}]'},
        {"conditions": [{}]},
        {"conditions": [None]},
        {"conditions": [[{"type": "quiet_hours"}]]},
        {"actions": 0},
        {"actions": '[{"type": "say", "text": "Hallo"}]'},
        {"actions": [{"type": "say", "text": "Hallo"}, None]},
        {"actions": [{"type": "say", "text": "Hallo"}, {}]},
        {"actions": [[{"type": "say", "text": "Hallo"}]]},
    ],
    ids=str,
)
def test_a_part_of_the_wrong_kind_is_never_taken_for_an_empty_one(
    store: Store, sara: Person, part: dict[str, Any]
) -> None:
    assert taught(store, sara, **({"trigger": CLOCKS[0]} | part)) != SAVE_QUESTION
    assert not routine_book(store).routines()


# The same days in the fields a model mixes up. Nothing is lost there, wherever they stand.
SAME_FIELDS: list[dict[str, Any]] = [
    {"day": "Mo"},
    {"days": ["Mo"]},
    {"weekday": [1]},
    {"weekdays": "montags"},
]
SAME_WORDS = [
    "Jeden Montag um zwei",
    "Am Montag um 14:00 Uhr.",
    "montags",
    "Jeden Mo. um 14 Uhr",
    "Montag, 14:00",
]
MONDAY: dict[str, Any] = {"type": "time", "at": "14:00", "weekdays": ["Mo"]}


@pytest.mark.parametrize("extra", [*SAME_FIELDS, *({"description": words} for words in SAME_WORDS)], ids=str)
def test_days_that_were_understood_already_need_no_question(
    home: Home, sara: Person, extra: dict[str, Any]
) -> None:
    phone = home.phone(sara)
    routines = [light(trigger=MONDAY, **extra), lamp(extra) | {"trigger": MONDAY}]
    if "description" not in extra:
        window = {"type": "time_window", "from": "13:00", "to": "15:00"}
        routines += [light(trigger=extra | MONDAY), light(trigger=MONDAY, conditions=[window | extra])]
    for routine in routines:
        said = phone.says("Jeden Montag um zwei das Licht an", TEACH, routine=routine)
        assert "Am Montag um 14:00" in said and said.endswith(SAVE_QUESTION)
    phone.says("Ja", YES)
    assert switched_days(home) == [0]


@pytest.mark.parametrize("words", [*SAME_WORDS, "Mo"])
@pytest.mark.parametrize("field", ["description", "repeat", "wochentage", "Weekdays", "days_of_week"])
def test_a_trigger_or_condition_repeats_days_only_in_a_day_field(
    store: Store, sara: Person, field: str, words: str
) -> None:
    assert taught(store, sara, trigger=MONDAY | {field: words}) == WORDS
    for condition in (WEEKDAY, *OTHER_CONDITIONS[:4]):
        assert taught(store, sara, trigger=MONDAY, conditions=[condition | {field: words}]) == WORDS


def test_days_understood_in_a_condition_need_no_question_either(store: Store, sara: Person) -> None:
    said = taught(
        store,
        sara,
        trigger=EVENTS[0],
        conditions=[{"type": "weekday", "days": ["Mo"]}],
        description="Am Montag",
    )
    assert said == SAVE_QUESTION


@pytest.mark.parametrize(
    "words",
    [
        "Jeden Dienstag um zwei",
        "Montag und Freitag um zwei",
        "Täglich ausser Montag",
        "Nicht am Montag",
        "Jeden zweiten Montag",
        "Jeden 1. Montag im Monat",
        "werktags um zwei",
        "alle zwei Wochen am Montag",
        "every 2 weeks on Monday",
        "einmalig am Montag",
        "nächsten Montag",
        "Montag um Ostern",
        "Am 1 Montag",
        "Montag 2",
        "so und mo",
        "Schaltet am Montag das Küchenlicht ein",
    ],
)
def test_days_that_differ_from_the_understood_ones_still_need_a_question(
    store: Store, sara: Person, words: str
) -> None:
    say = {"type": "say", "text": "Hallo", "description": words}
    events = {"type": "tool", "tool": "list_events", "arguments": {"day": "heute", "description": words}}
    assert taught(store, sara, trigger=MONDAY, description=words) == WORDS
    assert taught(store, sara, trigger=MONDAY | {"description": words}) == WORDS
    assert taught(store, sara, trigger=MONDAY, actions=[say]) == WORDS
    assert taught(store, sara, trigger=MONDAY, actions=[events]) == WORDS


@pytest.mark.parametrize("extra", [{"every": 2}, {"every": "2"}, {"interval": [2]}], ids=str)
def test_a_number_beside_the_days_is_not_taken_for_one(
    store: Store, sara: Person, extra: dict[str, Any]
) -> None:
    trigger = CLOCKS[0] | {"weekdays": ["Di"]} | extra
    assert taught(store, sara, trigger=trigger).startswith("Eine Angabe zum Start")


@pytest.mark.parametrize("extra", [{"friday": 1}, {"onFriday": "Mo"}, {"weekend": [1]}], ids=str)
def test_a_field_named_after_another_day_does_not_repeat_the_days(
    store: Store, sara: Person, extra: dict[str, Any]
) -> None:
    trigger = CLOCKS[0] | {"weekdays": ["Mo"]}
    assert taught(store, sara, trigger=trigger | extra) == WORDS
    assert taught(store, sara, trigger=trigger, **extra) == WORDS


@pytest.mark.parametrize(
    "extra",
    [{"day_of_month": 1}, {"interval_days": 1}, {"days_between": 1}, {"weekday_of_month": "Mo"}],
    ids=str,
)
def test_a_longer_field_name_does_not_repeat_the_days(
    store: Store, sara: Person, extra: dict[str, Any]
) -> None:
    assert taught(store, sara, trigger=MONDAY | extra) == WORDS
    assert taught(store, sara, trigger=MONDAY, conditions=[OTHER_CONDITIONS[0] | extra]) == WORDS
    assert taught(store, sara, trigger=MONDAY, **extra) == WORDS


@pytest.mark.parametrize("words", ["Mo bis Fr um zwei", "Mo - Fr um zwei", "Montag bis Freitag", "Mo-Fr"])
def test_a_range_is_not_its_two_ends(store: Store, sara: Person, words: str) -> None:
    trigger = CLOCKS[0] | {"weekdays": ["Mo", "Fr"]}
    assert taught(store, sara, trigger=trigger, description=words) == WORDS


@pytest.mark.parametrize("words", ["So wie immer", "so wie immer, do it", "das ist so"])
def test_ordinary_words_are_no_days(store: Store, sara: Person, words: str) -> None:
    assert taught(store, sara, trigger=CLOCKS[0], note=words) == SAVE_QUESTION


@pytest.mark.parametrize("words", ["So um zwei", "So", "Mo wie immer", "Alle Montage", "Montage", "Dıenstag"])
def test_a_short_day_is_still_one(store: Store, sara: Person, words: str) -> None:
    assert taught(store, sara, trigger=CLOCKS[0], note=words) == WORDS


def test_the_next_attempt_knows_why_the_last_one_was_refused(home: Home, sara: Person) -> None:
    def asked() -> str:
        return str(home.ollama.asked("structure")[-1]["messages"][0]["content"])

    phone = home.phone(sara)
    phone.says("Montags um zwei das Licht an", TEACH, routine=LOST[0])
    assert WORDS not in asked()
    said = phone.says("Am Montag", TEACH, routine=light(trigger=CLOCKS[0] | {"weekdays": ["Mo"]}))
    assert WORDS in asked() and said.endswith(SAVE_QUESTION)
    phone.says("Lieber um drei", TEACH, routine=light("15:00"))
    assert WORDS not in asked()


@pytest.mark.parametrize(
    "words",
    [
        *("jeden do", "jeden so", "nur do", "nur so.", "am do", "immer am so", "do um zwei", "so um 14:00"),
        *("Licht am do an", "jeden  do, bitte", "das licht und so"),
    ],
)
def test_a_small_do_or_so_is_a_day_where_a_day_belongs(home: Home, sara: Person, words: str) -> None:
    phone = home.phone(sara)
    for routine in (light("14:00", repeat=words), lamp({"repeat": words})):
        assert phone.says("Um zwei das Licht an", TEACH, routine=routine) == WORDS
        assert phone.says("Ja", YES) == NOTHING_OPEN
    assert not home.statuses() and not switched_days(home)


@pytest.mark.parametrize("blank", [None, "", [], {}], ids=str)
@pytest.mark.parametrize(
    "field", ["day", "days", "weekday", "day_of_month", "wochentage", "monday", "repeat"]
)
def test_a_blank_field_is_passed_over_everywhere(
    store: Store, sara: Person, door: Door, field: str, blank: object
) -> None:
    extra = {field: blank}
    say, tool = {"type": "say", "text": "Hallo"}, {"type": "tool", "tool": "list_events"}
    routines: list[dict[str, Any]] = [
        {"trigger": CLOCKS[0], **extra},
        *({"trigger": trigger | extra} for trigger in (*CLOCKS, *EVENTS)),
        *({"trigger": CLOCKS[0], "conditions": [extra | part]} for part in (WEEKDAY, *OTHER_CONDITIONS)),
        {"trigger": CLOCKS[0], "actions": [say | extra]},
        {"trigger": CLOCKS[0], "actions": [tool | {"arguments": extra | {"day": "heute"}}]},
    ]
    for routine in routines:
        assert taught(store, sara, **routine) == SAVE_QUESTION
        for draft in routine_book(store).routines():
            assert routine_book(store).delete(draft)
