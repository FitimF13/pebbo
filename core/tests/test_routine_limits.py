"""What someone says as a limit of a routine holds, is read back or leads to a question."""

import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from fake_ollama import Kind, tool_calls
from test_routine_chat import TEACH, YES, Home, home, light, mia, sara, store
from test_routine_times import ASK_GAP, ASK_LIMIT, open_draft_in
from test_routine_weekdays import (
    CLOCKS,
    EVENTS,
    MONDAY,
    OTHER_CONDITIONS,
    UNCLEAR_ACTION,
    WORDS,
    Door,
    by_type,
    door,
    lamp,
    monday,
    switched_days,
    taught,
)

from pebbo.routines.storage import RoutineBook, routine_book
from pebbo.routines.tools import NOTHING_OPEN, SAVE_QUESTION
from pebbo.routines.wording import Place, limits_in
from pebbo.store import Person, Store

__all__ = ["door", "home", "mia", "monday", "sara", "store"]
pytestmark = pytest.mark.usefixtures("only_stand_in_models")

NO_INTERVAL = (
    "Abstände wie «jeden zweiten Montag» oder «alle zwei Stunden» kann ich noch nicht. "
    "Feste Wochentage gehen, zum Beispiel jeden Montag. Wann soll die Routine laufen?"
)
NO_EXCEPTION = (
    "Feiertage, Ferien und einzelne Kalendertage kenne ich noch nicht. "
    "Feste Wochentage gehen, zum Beispiel Montag bis Freitag. Wann soll die Routine laufen?"
)
LESS_A_DAY = (
    "Eine Grenze pro Woche kann ich noch nicht. Ein kleineres Tageslimit geht, zum Beispiel einmal am Tag. "
    "Wie oft am Tag soll die Routine höchstens laufen?"
)
UNCLEAR_CONDITION = "Eine Bedingung habe ich nicht verstanden."
ARRIVE: dict[str, Any] = {"type": "arrive", "who": "ich"}
SAY: dict[str, Any] = {"type": "say", "text": "Hallo"}
REMIND: dict[str, Any] = {"type": "remind", "text": "Post"}


# Limits: a daily limit and a gap between runs ---------------------------------


@pytest.mark.parametrize(
    ("said", "stored"),
    [
        *(("einmal", 1), ("Zweimal", 2), ("dreimal", 3), ("einmal am Tag", 1), ("höchstens einmal", 1)),
        *(("maximal zwei Mal pro Tag", 2), ("zwei", 2), ("fünf", 5), ("fuenfmal", 5), ("zwölf", 12)),
        *(("once", 1), ("twice", 2), ("three times", 3), ("at most once a day", 1), ("once daily", 1)),
        *(("one", 1), ("Five times per day", 5), ("1x", 1), ("3 mal", 3), ("2x täglich", 2), ("1-mal", 1)),
    ],
)
def test_common_words_for_a_daily_limit_are_read(home: Home, sara: Person, said: str, stored: int) -> None:
    phone = home.phone(sara)
    reply = phone.says("Mit einer Grenze", TEACH, routine=light("14:00", daily_limit=said))
    assert home.only().daily_limit == stored
    assert f"Sie läuft höchstens {'einmal' if stored == 1 else f'{stored}-mal'} am Tag." in reply
    phone.says("Ja", YES)
    assert home.only().status == "active" and home.only().daily_limit == stored


@pytest.mark.parametrize(
    ("said", "stored"), [("zehn", 10), ("dreissig", 30), ("dreißig", 30), ("five", 5), ("sixty", 60)]
)
def test_common_words_for_a_gap_are_read(store: Store, sara: Person, said: str, stored: int) -> None:
    assert taught(store, sara, trigger=ARRIVE, cooldown_minutes=said) == SAVE_QUESTION
    assert routine_book(store).routines()[0].cooldown_minutes == stored


@pytest.mark.parametrize(
    "said",
    [
        *("mindestens einmal", "einmal oder zweimal", "nicht einmal", "ein paar Mal"),
        *(
            "once or twice",
            "at least once",
            "never",
            "not once",
            "null",
            "none",
            "manchmal",
            "einmal täglich 2",
        ),
    ],
)
def test_other_words_for_a_daily_limit_are_asked_about(home: Home, sara: Person, said: str) -> None:
    phone = home.phone(sara)
    routine = light(trigger=ARRIVE, daily_limit=said)
    assert phone.says("Wenn ich heimkomme", TEACH, routine=routine) == ASK_LIMIT
    assert phone.says("Ja", YES) == NOTHING_OPEN and not home.statuses()


@pytest.mark.parametrize("said", ["zweimal", "eine Stunde", "zwei Stunden", "once", "null", "a while"])
def test_other_words_for_a_gap_are_asked_about(store: Store, sara: Person, said: str) -> None:
    assert taught(store, sara, trigger=ARRIVE, cooldown_minutes=said) == ASK_GAP


@pytest.mark.parametrize(
    ("limits", "spoken"),
    [
        ({"daily_limit": 6}, " Sie läuft höchstens 6-mal am Tag."),
        ({"daily_limit": "sechsmal"}, " Sie läuft höchstens 6-mal am Tag."),
        ({"cooldown_minutes": 15}, " Zwischen zwei Läufen vergehen mindestens 15 Minuten."),
        ({"cooldown_minutes": 1}, " Zwischen zwei Läufen vergeht mindestens eine Minute."),
        ({}, ""),
        ({"cooldown_minutes": None, "daily_limit": ""}, ""),
    ],
    ids=str,
)
def test_a_limit_someone_named_is_read_back_also_when_it_is_the_usual_one(
    home: Home, sara: Person, limits: dict[str, Any], spoken: str
) -> None:
    phone = home.phone(sara)
    whole = f"Jeden Tag, wenn du heimkommst, werde ich Küchenlicht einschalten.{spoken}"
    said = phone.says("Wenn ich heimkomme, Licht an", TEACH, routine=light(trigger=ARRIVE, **limits))
    assert said == f"Ich habe verstanden: {whole} {SAVE_QUESTION}"
    # Every later reading says the same, so the yes still fits what was heard.
    assert phone.says("Ja", YES).startswith("Gespeichert")
    assert whole in phone.says("Welche Routinen habe ich?", ("list_routines", {}))
    assert home.client.get("/api/control/routines").json()[0]["description"] == whole


@pytest.mark.parametrize(
    ("limits", "spoken"),
    [({"daily_limit": 6}, "höchstens 6-mal am Tag"), ({"cooldown_minutes": 15}, "mindestens 15 Minuten")],
    ids=str,
)
def test_a_named_usual_limit_survives_a_change_of_the_draft(
    home: Home, sara: Person, limits: dict[str, Any], spoken: str
) -> None:
    def later(kind: Kind, body: dict[str, Any]) -> dict[str, Any]:
        if kind != "structure":
            return home._think(kind, body)
        draft = open_draft_in(body["messages"][0]["content"])
        assert {name: draft.get(name) for name in ("daily_limit", "cooldown_minutes")} == {
            "daily_limit": None,
            "cooldown_minutes": None,
        } | limits
        draft["trigger"]["at"] = "15:00"
        return tool_calls(("teach_routine", draft))

    phone = home.phone(sara)
    phone.says("Um zwei, mit einer Grenze", TEACH, routine=light("14:00", **limits))
    home.ollama.brain = later
    said = phone.says("Lieber um 15 Uhr", TEACH)
    assert "Jeden Tag um 15:00" in said and spoken in said


def test_a_limit_the_model_forgets_in_a_change_is_not_lost_in_silence(home: Home, sara: Person) -> None:
    """Pebbo cannot know whether the person dropped the limit, so it says which one applies now."""
    phone = home.phone(sara)
    limited = light(trigger=ARRIVE, daily_limit=1, cooldown_minutes=120)
    assert "höchstens einmal am Tag" in phone.says("Höchstens einmal am Tag", TEACH, routine=limited)
    said = phone.says("Lieber wenn ich gehe", TEACH, routine=light(trigger={"type": "leave", "who": "ich"}))
    assert "Sie läuft höchstens 6-mal am Tag." in said and "mindestens 15 Minuten" in said


def test_a_database_from_before_named_limits_were_stored_opens_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.db"
    first = Store(path)
    person = first.add_person("Sara", "owner")
    kept = RoutineBook(first).add(
        person.id, "Alt", "", CLOCKS[0], [], [SAY], cooldown_minutes=15, daily_limit=1, status="active"
    )
    first.close()
    old = sqlite3.connect(path)
    with old:
        if "named_limits" in {row[1] for row in old.execute("PRAGMA table_info(routines)")}:
            old.execute("ALTER TABLE routines DROP COLUMN named_limits")
    old.close()
    again = Store(path)
    [routine] = RoutineBook(again).routines()
    assert (routine.uid, routine.daily_limit, routine.status) == (kept.uid, 1, "active")
    assert routine.named_limits == frozenset()
    again.close()


# The days in the read-back ----------------------------------------------------


@pytest.mark.parametrize(
    ("trigger", "every_day", "on_days"),
    [
        (ARRIVE, "Jeden Tag, wenn du heimkommst, ", "Wenn du heimkommst und es Montag oder Freitag ist, "),
        ({"type": "leave"}, "Jeden Tag, wenn du gehst, ", "Wenn du gehst und es Montag oder Freitag ist, "),
        (
            EVENTS[2],
            "Jeden Tag, wenn binary_sensor.door auf «on» wechselt, ",
            "Wenn binary_sensor.door auf «on» wechselt und es Montag oder Freitag ist, ",
        ),
        (CLOCKS[0], "Jeden Tag um 14:00 ", "Um 14:00, wenn es Montag oder Freitag ist, "),
        (CLOCKS[1], "Jeden Tag bei Sonnenaufgang ", "Bei Sonnenaufgang, wenn es Montag oder Freitag ist, "),
        (
            CLOCKS[2],
            "Jeden Tag 10 Minuten nach Sonnenuntergang ",
            "10 Minuten nach Sonnenuntergang, wenn es Montag oder Freitag ist, ",
        ),
    ],
    ids=["arrive", "leave", "device", "time", "sunrise", "sunset"],
)
def test_every_kind_of_trigger_says_its_days(
    home: Home, door: Door, sara: Person, trigger: dict[str, Any], every_day: str, on_days: str
) -> None:
    phone = home.phone(sara)
    said = phone.says("Licht an", TEACH, routine=light(trigger=trigger))
    assert said.startswith(f"Ich habe verstanden: {every_day}werde ich")
    days = [{"type": "weekday", "days": ["Mo", "Fr"]}]
    said = phone.says("Nur montags und freitags", TEACH, routine=light(trigger=trigger, conditions=days))
    assert said.startswith(f"Ich habe verstanden: {on_days}werde ich")


# Intervals and exceptions -----------------------------------------------------

INTERVALS: list[dict[str, Any]] = [
    {"every": 2},
    {"every": "2"},
    {"every": "zwei"},
    {"every": "2 weeks"},
    {"every": "other Monday"},
    {"every": "month"},
    {"every_other_week": True},
    {"interval": 2},
    {"interval": [2]},
    {"interval": "14 Tage"},
    {"interval_weeks": 2},
    {"intervalWeeks": 2},
    {"interval_days": 2},
    {"repeat": "alle zwei Wochen"},
    {"repeat": "jeden zweiten Montag"},
    {"repeat": "every second Monday"},
    {"frequency": "biweekly"},
    {"frequency": "monthly"},
    {"recurrence": {"freq": "WEEKLY", "interval": 2, "byday": "MO"}},
    {"rrule": "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO"},
    {"schedule": {"days": ["Mo"], "every": "2 weeks"}},
    {"day_of_month": 1},
    {"note": "Nur jede zweite Woche"},
    {"note": "Jeden 1. Montag im Monat"},
    {"note": "am letzten Freitag des Monats"},
    {"note": "nur in geraden Wochen"},
    {"description": "Every other week"},
    {"description": "14-täglich"},
    {"note": "Jeden zweiten Montag-Abend"},
]
EXCEPTIONS: list[dict[str, Any]] = [
    {"except": "Feiertage"},
    {"except": ["public holidays"]},
    {"except_holidays": True},
    {"except": ["2027-12-24"]},
    {"exclude_dates": ["2027-12-24"]},
    {"exceptions": [{"type": "holiday"}]},
    {"skip_holidays": True},
    {"holidays": False},
    {"run_on_holidays": "no"},
    {"not_on": "Feiertagen"},
    {"ausser": "in den Ferien"},
    {"ausnahmen": "August"},
    {"note": "Nicht an Feiertagen"},
    {"note": "nicht an Sonn- und Feiertagen"},
    {"note": "ausser in den Schulferien"},
    {"description": "not on public holidays"},
    {"description": "every day except bank holidays"},
    # Single days.
    {"date": "2027-12-24"},
    {"date": "24. Dezember"},
    {"start_date": "2027-12-24T08:00"},
    {"until": "31.12.2027"},
    {"on": "December 24th"},
    {"note": "nicht am 24. Dezember"},
    {"note": "ausser am 1. August"},
    {"note": "nur am 24.12."},
    {"note": "not on 24 December"},
    {"note": "am ersten August nicht"},
    {"note": "am 24. Dezember"},
    # Periods.
    {"note": "nur im August"},
    {"note": "nur im Winter"},
    {"note": "only in summer"},
    {"note": "bis Ende Oktober"},
    {"note": "from June to August"},
    {"note": "in den Ferien"},
    {"months": [6, 7, 8]},
    {"season": "winter"},
    # Free days.
    {"note": "nicht in den Sportferien"},
    {"note": "nicht am Nationalfeiertag"},
    {"note": "ausser Heiligabend"},
    {"note": "nicht an Pfingsten"},
    {"note": "Kein Licht an Feiertagen"},
    {"note": "Do not run on holidays"},
    {"note": "nicht Weihnachten-Neujahr"},
    {"note": "nicht-feiertage"},
    {"note": "kein-licht-an-feiertagen"},
    {"note": "kein-wecker-im-urlaub"},
    {"note": "kein-wecker-wenn-ferien"},
    {"note": "nur Juni-August"},
    {"note": "nicht im Jan."},
    {"note": "only in May"},
    {"note": "not on 5 May"},
    {"month": "May"},
    {"note": "ausser wenn Ferien sind"},
    {"note": "wenn kein Feiertag ist"},
    {"note": "nicht in den Oster-Ferien"},
    {"note": "nicht in den oster-ferien"},
    {"note": "ausser in den schul-ferien"},
    {"note": "nicht am Oster-Montag"},
    {"note": "unless it's a holiday"},
    {"note": "if it's not a holiday"},
    {"note": "unless today is a holiday"},
    {"note": "Kein Wecker, wenn Ferien sind"},
    {"note": "nicht Weihnachten-März"},
    # "May" with a day, after a word for a time or a limit, and as the whole text.
    {"note": "from 1 May to 30 September"},
    {"note": "not on 5 May at 7"},
    {"note": "1 May at 14:00"},
    {"note": "not on May 5"},
    {"note": "not during May"},
    {"note": "only May"},
    {"note": "except May"},
    {"note": "between May and August"},
    {"note": "from March to May"},
    {"until": "May"},
    # Also before another month, and at the start of a field that says when.
    {"until": "May 2027"},
    {"until": "May next year"},
    {"months": "May to Aug"},
    {"months": "May, Jun, Jul"},
    {"note": "May – September"},
    {"note": "skip May to August"},
    # The number in front makes it a date, although it may be the verb.
    {"note": "Only 2 may stay on"},
    # Short months.
    {"month": "Jan"},
    {"months": ["Jun", "Jul"]},
    {"months": "Jun,Jul,Aug"},
    {"note": "only in Dec"},
]


def places(extra: dict[str, Any], trigger: dict[str, Any]) -> list[dict[str, Any]]:
    """A routine with something extra in each place where a model could put it."""
    tool = {"type": "tool", "tool": "list_events", "arguments": {"day": "heute"}}
    inside = tool | {"arguments": {"day": "heute"} | extra}
    return [
        {"trigger": trigger, **extra},
        {"trigger": trigger, "limits": extra},
        {"trigger": trigger | extra},
        *({"trigger": trigger, "conditions": [part | extra]} for part in OTHER_CONDITIONS[:2]),
        *({"trigger": trigger, "actions": [action | extra]} for action in (SAY, REMIND, tool)),
        {"trigger": trigger, "actions": [inside]},
    ]


@pytest.mark.parametrize("trigger", [MONDAY, ARRIVE], ids=by_type)
@pytest.mark.parametrize(
    ("extra", "question"),
    [*((extra, NO_INTERVAL) for extra in INTERVALS), *((extra, NO_EXCEPTION) for extra in EXCEPTIONS)],
    ids=str,
)
def test_an_interval_or_exception_is_named_wherever_the_model_puts_it(
    store: Store, sara: Person, trigger: dict[str, Any], extra: dict[str, Any], question: str
) -> None:
    for routine in places(extra, trigger):
        assert taught(store, sara, **routine) == question, routine


@pytest.mark.parametrize(
    ("routine", "question"),
    [
        ({"trigger": MONDAY | {"weekdays": ["jeden zweiten Montag"]}}, NO_INTERVAL),
        ({"trigger": MONDAY | {"weekdays": "Montag, nicht an Feiertagen"}}, NO_EXCEPTION),
        ({"trigger": MONDAY | {"at": "14:00 every 2 weeks"}}, NO_INTERVAL),
        ({"trigger": {"type": "interval", "minutes": 30}}, NO_INTERVAL),
        ({"trigger": "alle zwei Wochen"}, NO_INTERVAL),
        ({"trigger": MONDAY | {"description": "Montag um Ostern"}}, NO_EXCEPTION),
        ({"trigger": MONDAY, "conditions": [{"type": "not_holiday"}]}, NO_EXCEPTION),
        ({"trigger": MONDAY, "conditions": ["nicht an Feiertagen"]}, NO_EXCEPTION),
        ({"trigger": MONDAY, "conditions": [{"type": "weekday", "days": ["jeder 2. Montag"]}]}, NO_INTERVAL),
        ({"trigger": MONDAY, "name": "Jeden zweiten Montag lüften"}, NO_INTERVAL),
        ({"trigger": MONDAY, "daily_limit": "einmal alle zwei Wochen"}, NO_INTERVAL),
        ({"trigger": MONDAY, "not_possible": "jeden zweiten Montag"}, NO_INTERVAL),
        ({"trigger": MONDAY, "not_possible": "Feiertage"}, NO_EXCEPTION),
        ({"trigger": MONDAY, "not_possible": "nicht am 24. Dezember"}, NO_EXCEPTION),
        ({"trigger": MONDAY, "not_possible": "ausser am 1. August"}, NO_EXCEPTION),
        ({"trigger": MONDAY, "not_possible": "24. 12."}, NO_EXCEPTION),
        ({"trigger": MONDAY, "not_possible": "Sportferien"}, NO_EXCEPTION),
        ({"trigger": MONDAY, "not_possible": "nur im August"}, NO_EXCEPTION),
        ({"trigger": MONDAY, "not_possible": "nur Juni-August"}, NO_EXCEPTION),
        ({"trigger": MONDAY, "not_possible": "nur Jun-Aug"}, NO_EXCEPTION),
        ({"trigger": MONDAY, "not_possible": "May"}, NO_EXCEPTION),
        ({"trigger": MONDAY, "not_possible": "May to Aug"}, NO_EXCEPTION),
        ({"trigger": MONDAY, "not_possible": "May - Aug"}, NO_EXCEPTION),
        ({"trigger": MONDAY, "not_possible": "Oct-May"}, NO_EXCEPTION),
        ({"trigger": MONDAY, "not_possible": "Oct-May only"}, NO_EXCEPTION),
        ({"trigger": MONDAY, "not_possible": "only Oct to May evenings"}, NO_EXCEPTION),
        ({"trigger": MONDAY, "not_possible": "nur an Sommer-Abenden"}, NO_EXCEPTION),
        ({"trigger": MONDAY, "name": "Jeden zweiten Montag-Abend lüften"}, NO_INTERVAL),
        ({"trigger": MONDAY, "name": "Storen hoch ausser am Kar-Freitag"}, NO_EXCEPTION),
        ({"trigger": MONDAY, "not_possible": "only from Sept-May"}, NO_EXCEPTION),
        ({"trigger": MONDAY, "not_possible": "monthly runs"}, NO_INTERVAL),
        (
            {
                "trigger": MONDAY,
                "actions": [
                    {"type": "tool", "tool": "list_events", "spoken": "jeden zweiten Montag Termine"}
                ],
            },
            NO_INTERVAL,
        ),
    ],
    ids=str,
)
def test_an_interval_or_exception_in_a_field_of_the_format_is_named_too(
    store: Store, sara: Person, routine: dict[str, Any], question: str
) -> None:
    assert taught(store, sara, **routine) == question


@pytest.mark.parametrize(
    ("trigger", "extra", "question"),
    [
        # What starts with an event can keep a gap, so Pebbo asks for it instead of saying it cannot.
        (ARRIVE, {"note": "höchstens alle zwei Stunden"}, ASK_GAP),
        (ARRIVE, {"interval_minutes": 120}, ASK_GAP),
        (ARRIVE, {"min_interval": 60}, ASK_GAP),
        (ARRIVE, {"cooldown": 60}, ASK_GAP),
        (MONDAY, {"cooldown": 60}, ASK_GAP),
        (MONDAY, {"every": "2 hours"}, NO_INTERVAL),
        (MONDAY, {"note": "alle 30 Minuten"}, NO_INTERVAL),
        (ARRIVE, {"max_per_day": 1}, ASK_LIMIT),
        (ARRIVE, {"once_per_day": True}, ASK_LIMIT),
        (ARRIVE, {"limit_per_day": "einmal"}, ASK_LIMIT),
        (ARRIVE, {"note": "höchstens einmal am Tag"}, ASK_LIMIT),
        (ARRIVE, {"note": "at most once a day"}, ASK_LIMIT),
        (MONDAY, {"max_runs_per_day": 2}, ASK_LIMIT),
        (MONDAY, {"tageslimit": 3}, ASK_LIMIT),
        (ARRIVE, {"cooldown_seconds": 900}, ASK_GAP),
    ],
    ids=str,
)
def test_a_limit_in_the_wrong_place_is_asked_about(
    store: Store, sara: Person, trigger: dict[str, Any], extra: dict[str, Any], question: str
) -> None:
    for routine in places(extra, trigger):
        assert taught(store, sara, **routine) == question, routine


ONCE_A_WEEK: list[dict[str, Any]] = [
    {"not_possible": "höchstens einmal pro Woche"},
    {"note": "einmal in der Woche"},
    {"note": "once a week"},
    {"note": "jede Woche"},
    {"note": "wöchentlich"},
    {"frequency": "weekly"},
    {"every": "week"},
    {"every": "1 week"},
    {"once_per_week": True},
    {"max_per_week": 1},
]


@pytest.mark.parametrize("extra", ONCE_A_WEEK, ids=str)
def test_once_a_week_needs_a_day_of_the_week(store: Store, sara: Person, extra: dict[str, Any]) -> None:
    for trigger in (CLOCKS[0], ARRIVE):
        assert taught(store, sara, trigger=trigger, **extra) == NO_INTERVAL
    assert taught(store, sara, trigger=MONDAY, **extra) == SAVE_QUESTION


def test_a_number_of_runs_a_week_has_to_fit_the_days(store: Store, sara: Person) -> None:
    two = MONDAY | {"weekdays": ["Mo", "Do"]}
    assert taught(store, sara, trigger=two, note="einmal pro Woche") == NO_INTERVAL
    # Someone can come home several times on that day.
    monday = [{"type": "weekday", "days": ["Mo"]}]
    once = {"trigger": ARRIVE, "conditions": monday, "note": "höchstens einmal pro Woche"}
    assert taught(store, sara, **once) == ASK_LIMIT
    for fits in (
        {"trigger": two, "note": "zweimal pro Woche"},
        {"trigger": two, "frequency": "weekly"},
        once | {"daily_limit": 1},
    ):
        assert taught(store, sara, **fits) == SAVE_QUESTION
        for draft in routine_book(store).routines():
            assert routine_book(store).delete(draft)


def test_a_number_of_days_a_week_is_no_number_of_runs(store: Store, sara: Person) -> None:
    """How often someone comes home on these days is another matter, so nobody is asked about it."""
    workdays = [{"type": "weekday", "days": ["Mo-Fr"]}]
    five = {"trigger": ARRIVE, "note": "fünf Tage die Woche"}
    assert taught(store, sara, **five) == WORDS
    assert taught(store, sara, trigger=MONDAY, note="fünf Tage die Woche") == WORDS
    assert taught(store, sara, trigger=CLOCKS[0], note="ein Tag pro Woche") == WORDS
    assert taught(store, sara, trigger=CLOCKS[0], days_per_week=5) == WORDS
    assert taught(store, sara, trigger=MONDAY, days_per_week=5) == WORDS
    assert taught(store, sara, trigger=MONDAY, limits={"days_per_week": 5}) == WORDS
    assert taught(store, sara, trigger=MONDAY, days_per_week=["Fr"]) == WORDS
    for fits in (
        five | {"conditions": workdays},
        five | {"conditions": workdays, "note": "5 days a week"},
        {"trigger": ARRIVE, "conditions": workdays, "days_per_week": 5},
        {"trigger": MONDAY | {"weekdays": ["Mo-Fr"], "days_per_week": "fünf"}},
        {"trigger": MONDAY, "max_days_per_week": 3},
        {"trigger": MONDAY | {"weekdays": ["Mo-Fr"]}, "limits": {"days_per_week": 5}},
        five | {"note": "sieben Tage die Woche"},
        five | {"trigger": CLOCKS[0], "note": "seven days a week"},
    ):
        assert taught(store, sara, **fits) == SAVE_QUESTION
        for draft in routine_book(store).routines():
            assert routine_book(store).delete(draft)


def test_every_limit_in_a_text_counts(store: Store, sara: Person) -> None:
    workdays = [{"type": "weekday", "days": ["Mo-Fr"]}]
    for words in (
        "once a day, five days a week",
        "höchstens einmal am Tag, fünf Tage die Woche",
        "fünf Tage die Woche, höchstens einmal am Tag",
    ):
        both = {"trigger": ARRIVE, "conditions": workdays, "note": words}
        assert taught(store, sara, **both) == ASK_LIMIT
        assert taught(store, sara, **both, daily_limit=1) == SAVE_QUESTION
        for draft in routine_book(store).routines():
            assert routine_book(store).delete(draft)
    several = {"trigger": ARRIVE, "daily_limit": 1}
    assert taught(store, sara, **several, note="einmal am Tag, alle zwei Stunden") == ASK_GAP
    assert taught(store, sara, **several, note="einmal am Tag, nicht an Feiertagen") == NO_EXCEPTION
    assert taught(store, sara, **several, note="einmal am Tag, jede Woche") == NO_INTERVAL


def test_the_question_about_the_daily_limit_does_not_come_back_after_its_answer(
    store: Store, sara: Person
) -> None:
    ten = {
        "trigger": ARRIVE,
        "conditions": [{"type": "weekday", "days": ["Mo-Fr"]}],
        "note": "höchstens zehnmal pro Woche",
    }
    assert taught(store, sara, **ten) == ASK_LIMIT
    # Three times on five days can be more than ten. Every Monday to Friday is said already.
    assert taught(store, sara, **ten, daily_limit=3) == LESS_A_DAY
    assert taught(store, sara, **ten, daily_limit=2) == SAVE_QUESTION


@pytest.mark.parametrize("place", ["when", "field", "speech"])
def test_a_long_text_does_not_block_the_core(place: Place) -> None:
    for words in ("mo fr ", "an den ", "nicht an ", "1. und 2. ", "a", "max ", "jeden 2. und ", "ab dem 1. "):
        for times in (20, 1000):
            started = time.perf_counter()
            list(limits_in("note", f"nicht {words * times}", place))
            list(limits_in(f"max {words * times}", "x", place))
            assert time.perf_counter() - started < 2, (words, times)


def test_once_a_week_as_the_daily_limit_is_not_possible(store: Store, sara: Person) -> None:
    assert taught(store, sara, trigger=ARRIVE, daily_limit="einmal pro Woche") == NO_INTERVAL


@pytest.mark.parametrize("trigger", CLOCKS, ids=by_type)
@pytest.mark.parametrize(
    "extra",
    [
        {"not_possible": "alle zwei Stunden", "cooldown_minutes": 120},
        {"note": "every two hours", "cooldown_minutes": 120},
        {"interval_hours": 2, "cooldown_minutes": 120},
        {"not_possible": "dreimal am Tag"},
        {"note": "3x täglich", "daily_limit": 3},
        {"note": "three times a day"},
        {"times_per_day": 3},
    ],
    ids=str,
)
def test_the_clock_starts_a_routine_once_a_day_and_says_so(
    store: Store, sara: Person, trigger: dict[str, Any], extra: dict[str, Any]
) -> None:
    """A gap or a daily limit that is given as well makes it run no more often."""
    assert taught(store, sara, trigger=trigger, **extra) == NO_INTERVAL


@pytest.mark.parametrize(
    "extra",
    [{"note": "einmal am Tag"}, {"note": "höchstens dreimal am Tag"}, {"once_per_day": True}],
    ids=str,
)
def test_the_clock_keeps_a_daily_limit_by_itself(store: Store, sara: Person, extra: dict[str, Any]) -> None:
    assert taught(store, sara, trigger=CLOCKS[0], **extra) == SAVE_QUESTION


@pytest.mark.parametrize(
    "routine",
    [
        {"trigger": MONDAY | {"to": "nicht an Feiertagen"}},
        {"trigger": MONDAY | {"entity": "nicht an Feiertagen"}},
        {"trigger": ARRIVE | {"state": "nicht an Feiertagen"}},
        {"trigger": MONDAY, "conditions": [{"type": "nobody_home", "state": "nicht an Feiertagen"}]},
        {"trigger": MONDAY, "conditions": [{"type": "time_window", "from": "8:00", "to": "nicht an Ostern"}]},
        {"trigger": MONDAY, "actions": [REMIND | {"arguments": {"skip_holidays": True}}]},
        {"trigger": MONDAY, "actions": [SAY | {"arguments": ["nicht an Feiertagen"]}]},
        {"trigger": MONDAY, "actions": [SAY | {"tool": "nicht an Feiertagen"}]},
        {
            "trigger": MONDAY,
            "actions": [{"type": "tool", "tool": "list_events", "text": "nicht an Feiertagen"}],
        },
    ],
    ids=str,
)
def test_a_field_of_another_kind_is_searched_too(store: Store, sara: Person, routine: dict[str, Any]) -> None:
    assert taught(store, sara, **routine) == NO_EXCEPTION


def test_a_limit_on_an_action_is_not_dropped(store: Store, sara: Person) -> None:
    for name, question in (("daily_limit", ASK_LIMIT), ("cooldown_minutes", ASK_GAP)):
        for part in (SAY | {name: 1}, {"type": "tool", "tool": "list_events", "arguments": {name: 1}}):
            assert taught(store, sara, trigger=ARRIVE, actions=[part]) == question


@pytest.mark.parametrize(
    ("extra", "limits"),
    [
        ({"note": "höchstens einmal am Tag"}, {"daily_limit": 1}),
        ({"max_per_day": 1}, {"daily_limit": 1}),
        ({"max_per_day": "einmal"}, {"daily_limit": "1"}),
        ({"note": "höchstens alle zwei Stunden"}, {"cooldown_minutes": 120}),
        ({"cooldown": 120}, {"cooldown_minutes": 120}),
        ({"interval_hours": 2}, {"cooldown_minutes": 120}),
        ({"cooldown_seconds": 900}, {"cooldown_minutes": 15}),
        ({"note": "mindestens 900 Sekunden Abstand"}, {"cooldown_minutes": 15}),
        ({"tageslimit": 3}, {"daily_limit": 3}),
        ({"note": "jede halbe Stunde"}, {"cooldown_minutes": "30"}),
    ],
    ids=str,
)
def test_repeating_a_limit_that_is_understood_needs_no_question(
    store: Store, sara: Person, extra: dict[str, Any], limits: dict[str, Any]
) -> None:
    said = taught(store, sara, trigger=ARRIVE, actions=[SAY | extra], **limits, **extra)
    assert said == SAVE_QUESTION


def test_another_number_is_another_limit(store: Store, sara: Person) -> None:
    for extra in (
        {"interval_hours": 2},
        {"note": "höchstens alle zwei Stunden"},
        {"cooldown_seconds": 900},
        {"note": "mindestens 900 Sekunden Abstand"},
    ):
        assert taught(store, sara, trigger=ARRIVE, cooldown_minutes=60, **extra) == ASK_GAP
    twice = {"note": "höchstens zweimal am Tag"}
    assert taught(store, sara, trigger=ARRIVE, daily_limit=3, **twice) == ASK_LIMIT


ORDINARY: list[dict[str, Any]] = [
    {"note": "Das ist so gewünscht"},
    {"note": "jedes Mal, wenn ich heimkomme"},
    {"note": "every time I come home"},
    {"note": "Alle zwei Lampen einschalten"},
    {"note": "Zwei Wochen lang war es dunkel"},
    {"note": "Licht für die Feiertage"},
    {"note": "Schöne Ferien!"},
    {"note": "Wenn alle ausser Haus sind"},
    {"note": "Nicht zu laut, bitte"},
    {"note": "Die zweite Lampe im Flur"},
    {"note": "monatliche Rechnung"},
    {"note": "jeden Tag"},
    {"repeat": "täglich"},
    {"repeat": True},
    {"frequency": "daily"},
    {"every": "day"},
    {"every": 1},
    {"interval": 1},
    {"interval": 0},
    {"interval": None},
    {"interval": "none"},
    {"exceptions": []},
    {"exceptions": "keine"},
    {"except": False},
    {"skip_holidays": False},
    {"holidays": True},
    {"skip": True},
    {"cooldown": ""},
    {"max_per_day": None},
    {"priority": 2},
    {"brightness": 50},
    {"tags": ["zweite Lampe", "Flur"]},
    # Household, work and family.
    {"note": "Alle Lichter ausser dem Weihnachtsbaum"},
    {"note": "Everything except the Christmas tree"},
    {"note": "Nur die Lampe im Wintergarten"},
    {"note": "Seit Weihnachten ist die Lampe neu"},
    {"note": "Noch zehn Tage bis Weihnachten"},
    {"note": "Der Urlaubsantrag liegt im Büro"},
    {"note": "Fotos vom August"},
    {"note": "Send the monthly report"},
    {"note": "Weekly team meeting"},
    {"note": "Rechnungen für Dezember"},
    {"note": "Nicht vergessen: Oma ruft an"},
    {"note": "Only for the kids' room"},
    {"note": "Drei Lampen, zwei Zimmer"},
    {"room": "Ferienzimmer"},
    {"tags": ["Weihnachten", "Familie"]},
    {"label": "Sommerfest"},
    {"device": "Winter lamp"},
    {"date": None},
    {"month": ""},
    {"note": "The light may not be too bright"},
    {"note": "Guests may only use the lamp in the hall"},
    {"note": "The dog may never be alone in the garden"},
    {"note": "Only two may stay on"},
    {"note": "Only 40 may enter"},
    {"note": "May not be too bright"},
    {"note": "May only be used by adults"},
    {"note": "On the terrace it may rain"},
    {"note": "Nobody in the room may be woken"},
    {"note": "Only in Jan's room"},
    {"note": "Nur in Jan's Zimmer"},
    {"note": "Nicht im Winter-Garten"},
    {"note": "Jan soll nicht geweckt werden"},
    {"note": "Unless Mia may stay up"},
    {"note": "Nur Jan wecken"},
    {"note": "Nicht die Januar-Rechnung"},
    {"note": "Licht um halb acht täglich"},
    {"note": "um 14 Uhr 30 täglich"},
    {"note": "zwischen acht und neun täglich"},
    {"note": "Not a holiday photo"},
]
# What a routine is called and what it says about a tool is speech. Only a whole phrase limits there.
ORDINARY_SPEECH = [
    *("15 Minuten Pause", "Urlaubsantrag nicht vergessen", "Ferienzimmer", "Licht nur im Ferienzimmer"),
    *("Alle Lichter ausser dem Weihnachtsbaum ausschalten", "Alles aus ausser Kühlschrank"),
    *("Turn off all lights except the Christmas tree", "Holiday lights on", "Monthly report"),
    *(
        "Weekly team meeting",
        "Take a 10 minute break",
        "Steuererklärung bis 31. März",
        "Winterreifen wechseln",
    ),
    *("Geburtstag am 24. Dezember", "Countdown bis Weihnachten", "Ferien planen", "August anrufen"),
    *("Geschenke an Weihnachten nicht vergessen", "Don't forget the milk", "Nicht zu spät ins Bett"),
    *("Fotos nicht in den Ferien-Ordner legen", "Alle Termine ausser Ferien vorlesen", "Nur Mia wecken"),
    *("Kalender ohne Feiertage anzeigen", "Alle Termine ausser Feiertage und Ferien vorlesen"),
    *("Fotos nicht in den August-Ordner legen", "Only in Jan's room", "May only be used by adults"),
    *("The dog may not come in", "Licht um halb acht täglich", "Licht um 14 Uhr 30 täglich"),
    *("Wenn Mia heimkommt, Ferien-Ordner öffnen", "Feiertage vorlesen", "Nur Jan wecken"),
    *("Lohnabrechnung Dezember", "Homework for the holidays", "Every lamp in the hall", "Schulferien Mia"),
]


@pytest.mark.parametrize("extra", ORDINARY, ids=str)
def test_ordinary_text_needs_no_question(
    home: Home, store: Store, sara: Person, extra: dict[str, Any]
) -> None:
    for trigger in (CLOCKS[0], ARRIVE):
        for action in (SAY | extra, REMIND | extra):
            assert taught(store, sara, trigger=trigger, actions=[action], **extra) == SAVE_QUESTION
            for draft in routine_book(store).routines():
                assert routine_book(store).delete(draft)
    phone = home.phone(sara)
    assert phone.says("Um zwei das Licht an", TEACH, routine=lamp(extra)).endswith(SAVE_QUESTION)


@pytest.mark.parametrize("words", ORDINARY_SPEECH)
def test_an_ordinary_name_or_description_needs_no_question(store: Store, sara: Person, words: str) -> None:
    """Such a question comes back in circles: the answer changes neither the name nor what is switched."""
    tool = {"type": "tool", "tool": "list_events", "arguments": {"day": "heute"}, "spoken": words}
    for trigger in (CLOCKS[0], ARRIVE):
        for routine in ({"name": words}, {"actions": [tool]}):
            assert taught(store, sara, trigger=trigger, **routine) == SAVE_QUESTION
            for draft in routine_book(store).routines():
                assert routine_book(store).delete(draft)


@pytest.mark.parametrize(
    ("words", "question"),
    [
        ("Jeden zweiten Montag lüften", NO_INTERVAL),
        ("Water the plants every two weeks", NO_INTERVAL),
        ("Einmal pro Woche giessen", NO_INTERVAL),
        ("Water the plants monthly", NO_INTERVAL),
        ("Kein Wecker an Feiertagen", NO_EXCEPTION),
        ("Nicht wecken in den Schulferien", NO_EXCEPTION),
        ("No alarm on public holidays", NO_EXCEPTION),
        ("Licht täglich ausser Feiertage", NO_EXCEPTION),
        ("Nur im Winter heizen", NO_EXCEPTION),
        ("Nur am 24. Dezember", NO_EXCEPTION),
        ("Im August nicht giessen", NO_EXCEPTION),
        ("Licht täglich ausser Feiertage und Ferien", NO_EXCEPTION),
        ("Wecker Montag bis Freitag, Feiertage ausgenommen", NO_EXCEPTION),
        ("Wecker ohne Feiertage", NO_EXCEPTION),
        ("Wecker, wenn kein Feiertag ist", NO_EXCEPTION),
        ("Alarm if it's not a holiday", NO_EXCEPTION),
        ("Alarm unless it's a holiday", NO_EXCEPTION),
        ("Kein Wecker, wenn Ferien sind", NO_EXCEPTION),
        ("Alarm unless today is a holiday", NO_EXCEPTION),
        ("No alarm during May", NO_EXCEPTION),
    ],
)
def test_a_whole_phrase_in_a_name_or_description_is_a_limit(
    store: Store, sara: Person, words: str, question: str
) -> None:
    tool = {"type": "tool", "tool": "list_events", "arguments": {"day": "heute"}, "spoken": words}
    for trigger in (CLOCKS[0], ARRIVE):
        assert taught(store, sara, trigger=trigger, name=words) == question
        assert taught(store, sara, trigger=trigger, actions=[tool]) == question


def test_what_a_routine_says_or_waits_for_may_sound_like_a_limit(
    store: Store, sara: Person, door: Door
) -> None:
    words = "Jeden zweiten Montag kommt der Müll, nicht an Feiertagen, höchstens einmal am Tag"
    event = {"type": "tool", "tool": "add_event", "arguments": {"title": words, "start": "morgen"}}
    watch = EVENTS[2] | {"entity": "binary_sensor.nicht_an_feiertagen"}
    for routine in (
        {"trigger": ARRIVE, "actions": [{"type": "say", "text": words}]},
        {"trigger": ARRIVE, "actions": [{"type": "remind", "text": words, "spoken": words}]},
        {"trigger": ARRIVE, "actions": [event]},
        {"trigger": watch},
        # The person's own words. The chat puts them there, not the model.
        {"trigger": ARRIVE, "text": words},
    ):
        assert taught(store, sara, **routine) == SAVE_QUESTION
        for draft in routine_book(store).routines():
            assert routine_book(store).delete(draft)


@pytest.mark.parametrize(
    ("extra", "question"),
    [
        ({"except": ["Sonntag"]}, WORDS),
        ({"note": "täglich ausser Sonntag"}, WORDS),
        ({"unless": "Sara ist da"}, UNCLEAR_CONDITION),
    ],
    ids=str,
)
def test_an_exception_the_format_can_hold_is_asked_about_as_before(
    store: Store, sara: Person, extra: dict[str, Any], question: str
) -> None:
    assert taught(store, sara, trigger=CLOCKS[0], **extra) == question
    assert taught(store, sara, trigger=CLOCKS[0] | extra) == question


def test_an_exception_for_a_device_never_switches_it(home: Home, sara: Person) -> None:
    """The tool does not take it, so without it the lamp that was left out would be switched, too."""
    phone = home.phone(sara)
    routine = lamp({"exclude": "Flurlicht"})
    assert phone.says("Um zwei alles ausser dem Flurlicht", TEACH, routine=routine) == UNCLEAR_ACTION
    assert phone.says("Ja", YES) == NOTHING_OPEN and not switched_days(home)


def test_every_second_monday_offers_every_monday_and_saves_only_that(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    unclear = light(trigger=MONDAY, interval_weeks=2)
    assert phone.says("Jeden zweiten Montag um zwei Licht an", TEACH, routine=unclear) == NO_INTERVAL
    assert phone.says("Ja", YES) == NOTHING_OPEN and not home.statuses() and not switched_days(home)

    said = phone.says("Dann jeden Montag", TEACH, routine=light(trigger=MONDAY))
    assert NO_INTERVAL in str(home.ollama.asked("structure")[-1]["messages"][0]["content"])
    assert "Am Montag um 14:00" in said and said.endswith(SAVE_QUESTION)
    before = home.only()
    # As a correction, the old draft stays as it was and a yes does not save it unheard.
    change = light(trigger=MONDAY, note="nicht an Feiertagen")
    assert phone.says("Aber nicht an Feiertagen", YES, consent="aenderung", routine=change) == NO_EXCEPTION
    assert home.only() == before
    assert phone.says("Ja", YES).endswith(SAVE_QUESTION) and home.only() == before
    phone.says("Ja", YES)
    assert switched_days(home) == [0]


def test_the_model_is_told_where_to_put_what_does_not_fit(home: Home, sara: Person) -> None:
    home.phone(sara).says("Jeden zweiten Montag", TEACH, routine=light(trigger=MONDAY))
    asked = home.ollama.asked("structure")[-1]
    fields = asked["tools"][0]["function"]["parameters"]["properties"]
    assert "jeden zweiten Montag" in fields["not_possible"]["description"]
    assert "not_possible" in asked["messages"][0]["content"]
