"""The times and numbers Pebbo reads back in the phone chat, stores after a yes and acts on."""

import asyncio
import json
from datetime import UTC, datetime, time, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fake_ollama import Kind, tool_calls
from test_routine_chat import TEACH, YES, Home, home, light, mia, sara, store
from test_routine_weekdays import WORDS, taught

from pebbo import clock
from pebbo.delivery.book import DeliverySettings
from pebbo.routines.engine import RoutineEngine
from pebbo.routines.storage import Routine, routine_book
from pebbo.routines.tools import NEEDS_OWNER, NOTHING_OPEN, SAVE_QUESTION, TEACH_PARAMETERS
from pebbo.store import Person, Store
from pebbo.tools import builtin_tools

__all__ = ["home", "mia", "sara", "store"]
pytestmark = pytest.mark.usefixtures("only_stand_in_models")

ASK_TIME = (
    "Die Uhrzeit habe ich nicht verstanden. Wann genau soll die Routine laufen? "
    "Sag es bitte so: um 14 Uhr 30."
)
ASK_WINDOW = "Von wann bis wann soll das gelten? Sag es bitte so: von 14 Uhr 30 bis 18 Uhr."
ASK_MIDNIGHT = (
    "Meinst du Mitternacht am Anfang oder am Ende des Tages? "
    "Sag mir bitte den Tag mit 0 Uhr, zum Beispiel: Samstag um 0 Uhr."
)


def stop_clock(monkeypatch: pytest.MonkeyPatch, start: datetime) -> None:
    monkeypatch.setattr(clock, "now", lambda: start)
    monkeypatch.setattr("pebbo.routines.storage.time", SimpleNamespace(time=start.timestamp))
    monkeypatch.setattr("pebbo.routines.engine.time", SimpleNamespace(time=start.timestamp))


@pytest.fixture(autouse=True)
def monday(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    stop_clock(monkeypatch, datetime(2027, 2, 1, tzinfo=clock.timezone()))


def switched_at(home: Home, start: datetime, end: datetime) -> list[datetime]:
    """When the lamp switches between two moments, with a check every five real minutes."""

    async def watch() -> list[datetime]:
        found, moment = [], start.astimezone(UTC)
        while moment < end.astimezone(UTC):
            before = len(home.switched)
            await home.scheduler.tick(moment.astimezone(clock.timezone()))
            found += [moment.astimezone(clock.timezone())] * (len(home.switched) - before)
            moment += timedelta(minutes=5)
        return found

    return asyncio.run(watch())


def tuesday(home: Home) -> list[str]:
    midnight = datetime(2027, 2, 2, tzinfo=clock.timezone())
    found = switched_at(home, midnight - timedelta(minutes=5), midnight + timedelta(days=1))
    return [moment.strftime("%H:%M") for moment in found]


# Every form Pebbo reads, with the time it stores.
READ: list[tuple[object, str]] = [
    ("14:30", "14:30"),
    ("07:30", "07:30"),
    ("7:30", "07:30"),
    ("0:00", "00:00"),
    ("23:55", "23:55"),
    ("14:30:00", "14:30"),
    ("14.30", "14:30"),
    ("14h30", "14:30"),
    ("14:30 Uhr", "14:30"),
    ("um 14.30 Uhr", "14:30"),
    ("14 Uhr", "14:00"),
    ("7 Uhr", "07:00"),
    ("0 Uhr", "00:00"),
    ("14 Uhr 30", "14:30"),
    ("14 UHR 5", "14:05"),
    ("14h", "14:00"),
    ("14", "14:00"),
    (14, "14:00"),
    ("0", "00:00"),
    (0, "00:00"),
    (["14:30"], "14:30"),
    (" 14:30\n", "14:30"),
    ("7:30 PM", "19:30"),
    ("7:30\u202fPM", "19:30"),
    ("7:30 am", "07:30"),
    ("7.30 p.m.", "19:30"),
    ("at 2pm", "14:00"),
    ("12 am", "00:00"),
    ("12:30 AM", "00:30"),
    ("12 pm", "12:00"),
    ("12:30 pm", "12:30"),
    ("noon", "12:00"),
    ("at noon", "12:00"),
    ("Mittag", "12:00"),
    ("midnight", "00:00"),
    ("um Mitternacht", "00:00"),
    ("24:00", "00:00"),
    ("24 Uhr", "00:00"),
]


@pytest.mark.parametrize(("at", "stored"), READ, ids=str)
def test_the_time_read_back_is_the_one_confirmed_and_switched(
    home: Home, sara: Person, at: object, stored: str
) -> None:
    phone = home.phone(sara)
    said = phone.says("Mach das Licht an", TEACH, routine=light(trigger={"type": "time", "at": at}))
    assert f"Jeden Tag um {stored} werde ich" in said and said.endswith(SAVE_QUESTION)
    assert home.statuses() == ["draft"]
    phone.says("Ja", YES)
    assert home.only().status == "active" and home.only().trigger["at"] == stored
    assert tuesday(home) == [stored]


# What has no single reading, or would lose a part of what was said.
UNCLEAR: list[object] = [
    # Not a time.
    *("25:00", "24:30", "14:60", "19:30:71", "19:30:45", "7:5", "730", "0730", "1430", "-7:30", "+7:30"),
    *("14:30 Uh", "vierzen Uhr", "fourteen", "1４:30", " ", "HH:MM", "Uhr", ":30", "14:", "14::30"),
    *(1430, -7, 14.0, 14.3, True, {"hour": 14, "minute": 30}, [14, 30]),
    # Contradicts itself.
    *("19:30 pm", "14:00 am", "0 pm", "13 pm", "12 noon pm", "14 Uhr 30 pm"),
    # Said not to be the time, or only roughly.
    *("not at 19:30", "nicht um 19:30", "19:30 nicht", "ausser 14:00", "gegen 14:30", "ca. 14:30"),
    # More than one time.
    *("14:00-16:00", "14-16", "14:00 bis 16:00", "14:00 oder 15:00", "14:00, 18:00", ["14:00", "18:00"]),
    *("zwischen 14 und 16 Uhr", "at 2 pm and 4 pm", "14:00/18:00"),
    # Names two times of the day.
    *("um zwei", "zwei Uhr", "halb drei", "viertel nach zwei", "half past two", "7 o'clock"),
    *("half seven", "quarter to seven", "quarter past six"),
    # Pebbo does not read the part of the day, so it would be lost.
    *("7 Uhr abends", "um 7 Uhr morgens", "2:30 in the afternoon", "12 Uhr nachts"),
    # A date, a repetition or another time zone would be lost.
    *("2027-02-03T07:30", "2027-02-03 07:30", "T07:30", "morgen um 7", "heute 14:00"),
    *("14:00Z", "14:00+02:00", "14:00 UTC", "14:00 CET"),
]


@pytest.mark.parametrize("at", UNCLEAR, ids=str)
def test_an_unclear_time_is_asked_about(store: Store, sara: Person, at: object) -> None:
    assert taught(store, sara, trigger={"type": "time", "at": at}) == ASK_TIME


@pytest.mark.parametrize(
    "at", ["19:30:71", "not at 19:30", "19:30 pm", "14:00 oder 15:00", "7 Uhr abends", "2027-02-02T07:30"]
)
def test_a_yes_after_an_unclear_time_switches_nothing(home: Home, sara: Person, at: str) -> None:
    phone = home.phone(sara)
    said = phone.says("Mach das Licht an", TEACH, routine=light(at))
    drafts = home.statuses()
    reply = phone.says("Ja", YES)
    assert tuesday(home) == []
    assert said == ASK_TIME and drafts == home.statuses() == []
    assert reply == NOTHING_OPEN


@pytest.mark.parametrize("at", [None, "", [], {}], ids=str)
def test_a_missing_time_is_asked_for(store: Store, sara: Person, at: object) -> None:
    said = taught(store, sara, trigger={"type": "time", "at": at})
    assert said == "Um welche Uhrzeit soll das passieren?"


@pytest.mark.parametrize(("at", "stored"), READ, ids=str)
def test_a_window_reads_the_same_forms(store: Store, sara: Person, at: object, stored: str) -> None:
    for window in ({"from": at, "to": "03:15"}, {"from": "03:15", "to": at}):
        condition = {"type": "time_window", **window}
        assert taught(store, sara, trigger={"type": "arrive"}, conditions=[condition]) == SAVE_QUESTION
        [draft] = routine_book(store).routines()
        expected = {name: stored if value is at else value for name, value in window.items()}
        assert draft.conditions == [{"type": "time_window", **expected}]
        routine_book(store).delete(draft)


@pytest.mark.parametrize("at", [*UNCLEAR, None, "", [], {}], ids=str)
def test_an_unclear_end_of_a_window_is_asked_about(store: Store, sara: Person, at: object) -> None:
    for window in ({"from": at, "to": "03:15"}, {"from": "03:15", "to": at}):
        condition = {"type": "time_window", **window}
        assert taught(store, sara, trigger={"type": "arrive"}, conditions=[condition]) == ASK_WINDOW


@pytest.mark.parametrize("window", [("14:00", "2 pm"), ("00:00", "24:00"), ("noon", "12 Uhr")], ids=str)
def test_a_window_without_a_length_is_asked_about(
    store: Store, sara: Person, window: tuple[str, str]
) -> None:
    """It would never be open, so the routine would never run."""
    condition = {"type": "time_window", "from": window[0], "to": window[1]}
    assert taught(store, sara, trigger={"type": "arrive"}, conditions=[condition]) == ASK_WINDOW


DAYS = [
    *("montags 14:00", "Montag, 14 Uhr", "Mo 14:00", "14:00 am Freitag", "werktags um 7", "so um 14:00"),
    *("Mondays at 2 pm", "2 pm on weekends", "täglich ausser Sonntag 14:00", "nicht montags um 14:00"),
    *(["Mo", "14:00"], {"Mo": "14:00"}),
]


@pytest.mark.parametrize("days", [[], ["Mo"]], ids=str)
@pytest.mark.parametrize("at", DAYS, ids=str)
def test_a_day_inside_the_time_is_never_dropped(
    home: Home, sara: Person, at: object, days: list[str]
) -> None:
    phone = home.phone(sara)
    routine = light(trigger={"type": "time", "at": at, "weekdays": days})
    assert phone.says("Montags um zwei das Licht an", TEACH, routine=routine) == WORDS
    assert phone.says("Ja", YES) == NOTHING_OPEN
    assert not home.statuses() and tuesday(home) == []


@pytest.mark.parametrize("at", DAYS, ids=str)
@pytest.mark.parametrize("field", ["from", "to"])
def test_a_day_inside_a_window_is_never_dropped(store: Store, sara: Person, field: str, at: object) -> None:
    condition = {"type": "time_window", "from": "13:00", "to": "15:00", field: at}
    assert taught(store, sara, trigger={"type": "arrive"}, conditions=[condition]) == WORDS


def test_a_device_may_change_to_a_state_that_reads_like_a_day(home: Home, sara: Person) -> None:
    """``to`` holds a time only in a window. Here the question is about the device, not the days."""
    routine = light(trigger={"type": "device", "entity": "sensor.kalender", "to": "Montag"})
    said = home.phone(sara).says("Wenn der Kalender auf Montag springt", TEACH, routine=routine)
    assert said != WORDS and "Geräten" in said


@pytest.mark.parametrize("at", ["24:00", "24 Uhr", "24", 24, "Mitternacht", "um Mitternacht", "midnight"])
def test_midnight_on_certain_days_could_be_either_end_of_the_day(
    store: Store, sara: Person, at: object
) -> None:
    friday = {"type": "weekday", "days": ["Fr"]}
    window = {"type": "time_window", "from": at, "to": "02:00"}
    midnight = {"type": "time", "at": at}
    assert taught(store, sara, trigger=midnight | {"weekdays": ["Fr"]}) == ASK_MIDNIGHT
    assert taught(store, sara, trigger=midnight, conditions=[friday]) == ASK_MIDNIGHT
    assert taught(store, sara, trigger={"type": "arrive"}, conditions=[friday, window]) == ASK_MIDNIGHT
    # The end of a window has only one reading.
    until = {"type": "time_window", "from": "22:00", "to": at}
    assert taught(store, sara, trigger={"type": "arrive"}, conditions=[friday, until]) == SAVE_QUESTION


@pytest.mark.parametrize("at", ["00:00", "0 Uhr", "12 am"])
def test_the_start_of_a_day_needs_no_question(home: Home, sara: Person, at: str) -> None:
    phone = home.phone(sara)
    routine = light(trigger={"type": "time", "at": at, "weekdays": ["Di"]})
    assert "Am Dienstag um 00:00" in phone.says("Dienstags um 0 Uhr", TEACH, routine=routine)
    phone.says("Ja", YES)
    assert tuesday(home) == ["00:00"]


@pytest.mark.parametrize("at", ["not at 19:30", "halb drei", "19:30:71", "montags 15:00", "24:30"])
def test_an_unclear_correction_activates_neither_version(home: Home, sara: Person, at: str) -> None:
    phone = home.phone(sara)
    phone.says("Um zwei das Licht an", TEACH, routine=light("14:00"))
    before = home.only()
    change = light(trigger={"type": "time", "at": at})
    said = phone.says("Ja, aber zu einer anderen Zeit", YES, consent="aenderung", routine=change)
    assert said == (WORDS if "montags" in at else ASK_TIME)
    assert home.only() == before and before.status == "draft"
    again = phone.says("Ja", YES)
    assert "Jeden Tag um 14:00" in again and again.endswith(SAVE_QUESTION)
    assert home.only() == before and tuesday(home) == []
    said = phone.says("Um 19 Uhr 30", TEACH, routine=light("7:30 PM"))
    assert "Jeden Tag um 19:30" in said
    phone.says("Ja", YES)
    assert home.only().status == "active" and tuesday(home) == ["19:30"]


def test_a_time_in_another_form_does_not_replace_owner_approval(home: Home, mia: Person) -> None:
    phone = home.phone(mia)
    said = phone.says("Für alle das Licht an", TEACH, routine=light("7:30 PM", affects_others=True))
    assert "um 19:30" in said and NEEDS_OWNER in said
    phone.says("Ja", YES)
    assert home.only().waiting_for_owner and tuesday(home) == []


ASK_OFFSET = "Wie viele Minuten vor oder nach {} soll die Routine laufen? Höchstens 720."
ASK_DELAY = "Wie viele Minuten später soll ich dich erinnern? Höchstens 1440."
ASK_GAP = (
    "Wie viele Minuten sollen zwischen zwei Läufen mindestens vergehen? Höchstens 10080, das ist eine Woche."
)
ASK_LIMIT = "Wie oft am Tag soll die Routine höchstens laufen? Möglich ist 1- bis 100-mal."


def numbered(field: str, value: object) -> tuple[dict[str, Any], str]:
    """A routine with a number in one field, and what Pebbo asks if it cannot read the number."""
    remind = {"type": "remind", "text": "Post"}
    if field == "in_minutes":
        return {"trigger": {"type": "arrive"}, "actions": [remind | {field: value}]}, ASK_DELAY
    if field in ("sunrise", "sunset"):
        question = ASK_OFFSET.format("Sonnenaufgang" if field == "sunrise" else "Sonnenuntergang")
        return {"trigger": {"type": field, "offset_minutes": value}}, question
    return {"trigger": {"type": "arrive"}, field: value}, ASK_GAP if "cooldown" in field else ASK_LIMIT


def number_in(draft: Routine, field: str) -> object:
    if field == "in_minutes":
        return draft.actions[0][field]
    if field in ("sunrise", "sunset"):
        return draft.trigger["offset_minutes"]
    return getattr(draft, field)


# Each field with what it is if nothing is given, and the smallest and largest number it takes.
NUMBERS = [
    ("sunrise", 0, -720, 720),
    ("sunset", 0, -720, 720),
    ("in_minutes", 0, 0, 1440),
    ("cooldown_minutes", 15, 0, 10080),
    ("daily_limit", 6, 1, 100),
]


@pytest.fixture
def place(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PEBBO_LATITUDE", "47")
    monkeypatch.setenv("PEBBO_LONGITUDE", "8")


@pytest.mark.usefixtures("place")
@pytest.mark.parametrize(("field", "usual", "low", "high"), NUMBERS)
def test_a_number_is_stored_as_given(
    store: Store, sara: Person, field: str, usual: int, low: int, high: int
) -> None:
    given: list[tuple[object, int]] = [(None, usual), ("", usual), ([], usual), ({}, usual)]
    for number in (low, 1, 30, high):
        given += [
            (number, number),
            (float(number), number),
            (str(number), number),
            (f" {number:+d} ", number),
        ]
    for value, expected in given:
        routine, _question = numbered(field, value)
        assert taught(store, sara, **routine) == SAVE_QUESTION, value
        [draft] = routine_book(store).routines()
        assert number_in(draft, field) == expected, value
        routine_book(store).delete(draft)


@pytest.mark.usefixtures("place")
@pytest.mark.parametrize(
    "value",
    [
        *("-2 Stunden", "-30 Minuten", "eine Stunde", "30 min", "1 h", "zwei", "1.5", "1e2", "30.0", "3٠"),
        *(" ", "-", "--5", "+-5", "5-10", "9" * 5000, 10**400, 30.5, float("inf"), float("nan"), True, False),
        *([30], {"hours": 1}, 20000, "20000", -900, "-900"),
    ],
    ids=lambda value: str(type(value)) if len(repr(value)[:50]) == 50 else repr(value),
)
@pytest.mark.parametrize("field", [field for field, *_ in NUMBERS])
def test_an_unclear_number_is_asked_about(store: Store, sara: Person, field: str, value: object) -> None:
    routine, question = numbered(field, value)
    if value == "zwei" and field in ("cooldown_minutes", "daily_limit"):
        question = SAVE_QUESTION  # Limits are often said as a word (decision 165).
    assert taught(store, sara, **routine) == question


@pytest.mark.usefixtures("place")
@pytest.mark.parametrize(("field", "usual", "low", "high"), NUMBERS)
def test_a_number_out_of_range_is_not_moved_into_it(
    store: Store, sara: Person, field: str, usual: int, low: int, high: int
) -> None:
    for value in (low - 1, high + 1, str(high + 1)):
        routine, question = numbered(field, value)
        assert taught(store, sara, **routine) == question


@pytest.mark.parametrize(("field", "_usual", "low", "high"), NUMBERS)
def test_the_model_is_told_the_range_of_each_number(field: str, _usual: int, low: int, high: int) -> None:
    told = TEACH_PARAMETERS["properties"]
    if field in ("sunrise", "sunset"):
        told, field = told["trigger"]["properties"], "offset_minutes"
    elif field == "in_minutes":
        told = told["actions"]["items"]["properties"]
    assert f"{low} bis {high}" in told[field]["description"] and "leer" in told[field]["description"]


@pytest.mark.usefixtures("place")
def test_an_unclear_offset_switches_nothing_and_keeps_the_old_draft(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    question = ASK_OFFSET.format("Sonnenuntergang")
    unclear = light(trigger={"type": "sunset", "offset_minutes": "-2 Stunden"})
    assert phone.says("Zwei Stunden vor Sonnenuntergang", TEACH, routine=unclear) == question
    assert phone.says("Ja", YES) == NOTHING_OPEN
    assert not home.statuses() and tuesday(home) == []

    clear = light(trigger={"type": "sunset", "offset_minutes": "-120"})
    assert "120 Minuten vor Sonnenuntergang" in phone.says("120 Minuten vorher", TEACH, routine=clear)
    before = home.only()
    assert phone.says("Lieber zwei Stunden", YES, consent="aenderung", routine=unclear) == question
    assert home.only() == before
    assert phone.says("Ja", YES).endswith(SAVE_QUESTION)
    phone.says("Ja", YES)
    assert home.only().status == "active" and len(tuesday(home)) == 1


@pytest.mark.usefixtures("place")
@pytest.mark.parametrize(
    ("routine", "question"),
    [
        (light("halb drei"), ASK_TIME),
        (light(conditions=[{"type": "time_window", "from": "zwei", "to": "vier"}]), ASK_WINDOW),
        (light("24:00", conditions=[{"type": "weekday", "days": ["Fr"]}]), ASK_MIDNIGHT),
        (light(trigger={"type": "sunset", "offset_minutes": "1 h"}), ASK_OFFSET.format("Sonnenuntergang")),
        (light(actions=[{"type": "remind", "text": "Post", "in_minutes": "1 h"}]), ASK_DELAY),
        (light(cooldown_minutes="1 h"), ASK_GAP),
        (light(daily_limit=0), ASK_LIMIT),
    ],
    ids=["time", "window", "midnight", "offset", "delay", "gap", "limit"],
)
def test_the_next_attempt_learns_which_field_was_unusable(
    home: Home, sara: Person, routine: dict[str, Any], question: str
) -> None:
    def asked() -> str:
        return str(home.ollama.asked("structure")[-1]["messages"][0]["content"])

    phone = home.phone(sara)
    assert phone.says("Mach das Licht an", TEACH, routine=routine) == question
    assert question not in asked()
    said = phone.says("Um 14 Uhr 30", TEACH, routine=light("14:30"))
    assert f"«{question}»" in asked() and "HH:MM" in asked() and said.endswith(SAVE_QUESTION)
    phone.says("Lieber um 15 Uhr", TEACH, routine=light("15:00"))
    assert question not in asked()


@pytest.mark.parametrize(
    ("routine", "name"),
    [
        (light(conditions=[{"type": "person_home", "who": "Quirin"}]), "Quirin"),
        (light(device="Geisterlampe"), "Geisterlampe"),
    ],
    ids=["person", "device"],
)
def test_a_question_that_quotes_a_name_is_not_passed_on(
    home: Home, sara: Person, routine: dict[str, Any], name: str
) -> None:
    phone = home.phone(sara)
    assert name in phone.says("Mach das Licht an", TEACH, routine=routine) and not home.statuses()
    phone.says("Um 14 Uhr 30", TEACH, routine=light("14:30"))
    prompt = str(home.ollama.asked("structure")[-1]["messages"][0]["content"])
    assert name not in prompt and "nicht brauchbar" not in prompt


def open_draft_in(prompt: str) -> dict[str, Any]:
    """The draft as the model finds it in its prompt."""
    before = "Gerade offen ist dieser Entwurf: "
    draft: dict[str, Any]
    draft, _end = json.JSONDecoder().raw_decode(prompt, prompt.index(before) + len(before))
    return draft


@pytest.mark.parametrize(
    ("limits", "spoken"),
    [
        ({"daily_limit": 1}, "Sie läuft höchstens einmal am Tag."),
        ({"cooldown_minutes": 0}, "Sie darf sofort wieder laufen."),
        ({"cooldown_minutes": 120}, "Zwischen zwei Läufen vergehen mindestens 120 Minuten."),
    ],
    ids=str,
)
def test_changing_only_the_time_keeps_the_agreed_limits(
    home: Home, sara: Person, limits: dict[str, Any], spoken: str
) -> None:
    def later(kind: Kind, body: dict[str, Any]) -> dict[str, Any]:
        if kind != "structure":
            return home._think(kind, body)
        draft = open_draft_in(body["messages"][0]["content"])
        draft["trigger"]["at"] = "15:00"
        return tool_calls(("teach_routine", draft))

    phone = home.phone(sara)
    assert spoken in phone.says("Um zwei, mit einer Grenze", TEACH, routine=light("14:00", **limits))
    home.ollama.brain = later
    said = phone.says("Lieber um 15 Uhr", TEACH)
    assert "Jeden Tag um 15:00" in said and spoken in said and said.endswith(SAVE_QUESTION)
    phone.says("Ja", YES)
    kept = home.only()
    assert kept.status == "active"
    assert {"cooldown_minutes": 15, "daily_limit": 6} | limits == {
        "cooldown_minutes": kept.cooldown_minutes,
        "daily_limit": kept.daily_limit,
    }


def test_limits_nobody_named_are_no_part_of_the_draft_the_model_changes(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    phone.says("Um zwei das Licht an", TEACH, routine=light("14:00"))
    phone.says("Lieber um 15 Uhr", TEACH, routine=light("15:00"))
    draft = open_draft_in(home.ollama.asked("structure")[-1]["messages"][0]["content"])
    assert not {"cooldown_minutes", "daily_limit"} & set(draft)


# The clocks in Zurich change on 28 March and 31 October 2027.
CHANGES = [
    # The missing 02:30 is left out, the repeated one starts the routine once, the first time.
    ("2:30 am", (2027, 3, 27), ["27 02:30 +0100", "29 02:30 +0200"]),
    ("2 Uhr 30", (2027, 10, 30), ["30 02:30 +0200", "31 02:30 +0200", "01 02:30 +0100"]),
    # Any other time keeps its place on the clock and does not move by an hour.
    ("7:30 PM", (2027, 3, 27), ["27 19:30 +0100", "28 19:30 +0200", "29 19:30 +0200"]),
    ("7:30 PM", (2027, 10, 30), ["30 19:30 +0200", "31 19:30 +0100", "01 19:30 +0100"]),
    ("midnight", (2027, 10, 30), ["31 00:00 +0200", "01 00:00 +0100"]),
]


@pytest.mark.parametrize(("at", "first", "expected"), CHANGES, ids=str)
def test_a_confirmed_time_keeps_its_place_on_the_clock_when_the_clocks_change(
    home: Home,
    sara: Person,
    monkeypatch: pytest.MonkeyPatch,
    at: str,
    first: tuple[int, int, int],
    expected: list[str],
) -> None:
    start = datetime(*first, tzinfo=clock.timezone())
    stop_clock(monkeypatch, start)
    phone = home.phone(sara)
    phone.says("Mach das Licht an", TEACH, routine=light(at))
    phone.says("Ja", YES)
    found = switched_at(home, start, start + timedelta(days=3))
    assert [moment.strftime("%d %H:%M %z") for moment in found] == expected


@pytest.mark.parametrize(
    ("instant", "in_window", "quiet"),
    [
        ("2027-03-28T00:55Z", False, True),  # 01:55, the last minutes before the jump to 03:00
        ("2027-03-28T01:00Z", False, True),  # 03:00
        ("2027-03-28T04:59Z", False, True),  # 06:59
        ("2027-03-28T05:00Z", False, False),  # 07:00
        ("2027-10-31T00:30Z", True, True),  # 02:30, first time
        ("2027-10-31T01:30Z", True, True),  # 02:30, second time
        ("2027-10-31T02:00Z", False, True),  # 03:00
        ("2027-10-31T05:59Z", False, True),  # 06:59
        ("2027-10-31T06:00Z", False, False),  # 07:00
    ],
)
def test_windows_and_quiet_hours_follow_the_clock_on_the_wall(
    store: Store, sara: Person, monkeypatch: pytest.MonkeyPatch, instant: str, in_window: bool, quiet: bool
) -> None:
    monkeypatch.setenv("PEBBO_QUIET_HOURS", "22:00-07:00")
    condition = {"type": "time_window", "from": "2 am", "to": "3 Uhr"}
    assert taught(store, sara, trigger={"type": "arrive"}, conditions=[condition]) == SAVE_QUESTION
    [draft] = routine_book(store).routines()
    moment = datetime.fromisoformat(instant).astimezone(clock.timezone())
    engine = RoutineEngine(store, builtin_tools())
    assert asyncio.run(engine.check(draft.conditions[0], moment)) == in_window
    assert asyncio.run(engine.check({"type": "quiet_hours"}, moment)) == quiet
    assert (
        DeliverySettings(quiet_mode="own", quiet_start="22:00", quiet_end="07:00").quiet_at(
            moment.timestamp()
        )
        == quiet
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("21:30-06:15", (time(21, 30), time(6, 15))),
        ("21:30 - 06:15", (time(21, 30), time(6, 15))),
        ("7:00-9:00", (time(7), time(9))),
        ("22:00-24:00", (time(22), time(0))),
        # Without a time that exists on both sides the usual hours apply, never half of the setting.
        # Other spellings are no documented format, and "10 pm-7 am" is still read as 10:00 to 07:00.
        *((bad, (time(22), time(7))) for bad in ("", "21:30", "25:00-06:00", "21:30-06:60", "noon-midnight")),
    ],
)
def test_the_format_of_the_quiet_hours_stays(
    monkeypatch: pytest.MonkeyPatch, value: str, expected: tuple[time, time]
) -> None:
    monkeypatch.setenv("PEBBO_QUIET_HOURS", value)
    assert clock.quiet_hours() == expected
    # A person's own hours are read the same way, and without usable ones the household's apply.
    start, _, end = value.partition("-")
    monkeypatch.setenv("PEBBO_QUIET_HOURS", "22:00-07:00")
    own = DeliverySettings(quiet_mode="own", quiet_start=start, quiet_end=end)
    assert own.quiet_window() == expected


@pytest.mark.parametrize(
    ("value", "expected"), [("07:30", (7, 30)), ("7 Uhr", (7, 0)), ("2026-11-22T07:30", (7, 30))]
)
def test_the_reader_of_the_settings_keeps_its_forms(value: str, expected: tuple[int, int]) -> None:
    assert clock.parse_clock_time(value) == expected
