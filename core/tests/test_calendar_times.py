"""Local appointments through the control centre, tools and a reopened calendar."""

import asyncio
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from clients import local_client

from pebbo import clock
from pebbo.app import create_app
from pebbo.calendars.ics import IcsEvent, parse_ics
from pebbo.calendars.storage import calendar_book
from pebbo.calendars.sync import sync_source
from pebbo.store import Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.registry import ToolContext, ToolResult

pytestmark = pytest.mark.usefixtures("only_stand_in_models")
EVENTS = "/api/control/calendar/events"
ZONE = "/api/control/calendar/zone"
ZURICH = "Europe/Zurich"
HOWE = "Australia/Lord_Howe"


def freeze(monkeypatch: pytest.MonkeyPatch, zone: str, day: str) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", zone)
    now = datetime.fromisoformat(day).replace(tzinfo=clock.timezone())
    monkeypatch.setattr(clock, "now", lambda: now)


def call(store: Store, person: Person | None, tool: str, **arguments: Any) -> ToolResult:
    return asyncio.run(builtin_tools().call(tool, arguments, ToolContext(store, person, None)))


@pytest.mark.parametrize("channel", ["control", "tool"])
@pytest.mark.parametrize(
    ("zone", "start", "end", "reason"),
    [
        (ZURICH, "2027-03-28T02:30", None, "nicht"),
        (ZURICH, "2027-10-31T02:30", None, "zweimal"),
        (ZURICH, "2027-03-28T01:45", "2027-03-28T02:15", "nicht"),
        (ZURICH, "2027-10-31T01:45", "2027-10-31T02:15", "zweimal"),
        (HOWE, "2027-10-03T02:15", None, "nicht"),
        (HOWE, "2027-04-04T01:45", None, "zweimal"),
        (HOWE, "2027-04-04T01:15", "2027-04-04T01:35", "zweimal"),
        (HOWE, "2027-10-03T01:55", "2027-10-03T02:10", "nicht"),
        (ZURICH, "2027-11-03T14:10", "2027-11-03T14:05", "Ende"),
        (ZURICH, "2027-11-03T14:10", "2027-11-03T13:10Z", "Ende"),
        (ZURICH, "2027-10-31T02:15+01:00", "2027-10-31T02:45+02:00", "Ende"),
        (ZURICH, "2027-11-03T14:10", "2027-11-04", "Uhrzeit"),
        (ZURICH, "2027-11-03", "2027-11-05", "Ende"),
        (ZURICH, "2027-11-03T14:10+00:60", None, "Uhrzeit"),
        # Before the first and after the last instant that a stored timestamp can hold.
        (ZURICH, "0001-01-01T00:00", "0001-01-01T05:00", "Bereich"),
        ("America/New_York", "9999-12-31T20:00", "9999-12-31T21:00", "Bereich"),
    ],
)
def test_invalid_times_leave_no_appointment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    channel: str,
    zone: str,
    start: str,
    end: str | None,
    reason: str,
) -> None:
    freeze(monkeypatch, zone, start[:10])
    path = tmp_path / "calendar.sqlite"
    with closing(Store(path)) as store:
        person = store.add_person("Alex", "owner")
        args = {"title": "Testkurs", "start": start}
        if end is not None:
            args["end"] = end
        if channel == "control":
            response = local_client(create_app(store=store)).post(
                EVENTS, json={"person_id": person.id, **args}
            )
            assert response.status_code == 400
            message = response.json()["detail"]
        else:
            result = call(store, person, "add_event", **args)
            assert not result.ok and result.outcome == "invalid"
            message = result.say
        assert reason in message and "Testkurs" not in message and "2027" not in message
    with closing(Store(path)) as reopened:
        assert calendar_book(reopened).events() == []


@pytest.mark.parametrize("channel", ["control", "tool"])
@pytest.mark.parametrize(
    ("zone", "day", "start", "end", "local_start", "local_end"),
    [
        (ZURICH, "2027-11-03", "14:10", None, "14:10+01:00", "15:10+01:00"),
        # Small models send an empty text for what they should leave out.
        (ZURICH, "2027-11-03", "14:10", "", "14:10+01:00", "15:10+01:00"),
        (ZURICH, "2027-11-03", "", " ", "00:00+01:00", "00:00+01:00"),
        (ZURICH, "2027-03-28", "01:45", None, "01:45+01:00", "03:45+02:00"),
        (ZURICH, "2027-03-28", "02:15+01", None, "03:15+02:00", "04:15+02:00"),
        (ZURICH, "2027-10-31", "02:30+02:00", None, "02:30+02:00", "02:30+01:00"),
        (ZURICH, "2027-10-31", "02:30+01:00", None, "02:30+01:00", "03:30+01:00"),
        (ZURICH, "2027-10-31", "02:45+02:00", "02:15+01:00", "02:45+02:00", "02:15+01:00"),
        (HOWE, "2027-04-04", "01:50+11:00", "01:40+10:30", "01:50+11:00", "01:40+10:30"),
        (HOWE, "2027-04-04", "01:45+11:00", None, "01:45+11:00", "02:15+10:30"),
        (HOWE, "2027-10-03", "01:55", None, "01:55+10:30", "03:25+11:00"),
        (ZURICH, "2027-03-28", "", None, "00:00+01:00", "00:00+02:00"),
        (ZURICH, "2027-10-31", "", None, "00:00+02:00", "00:00+01:00"),
    ],
)
def test_control_and_tool_preserve_both_instants_after_reopening(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    channel: str,
    zone: str,
    day: str,
    start: str,
    end: str | None,
    local_start: str,
    local_end: str,
) -> None:
    freeze(monkeypatch, zone, day)
    path = tmp_path / "calendar.sqlite"
    args = {"title": "Testkurs", "start": f"{day}T{start}" if start else day}
    if end is not None:
        args["end"] = f"{day}T{end}" if end.strip() else end
    expected_start = datetime.fromisoformat(f"{day}T{local_start}").timestamp()
    end_day = day if start else clock.now().date() + timedelta(days=1)
    expected_end = datetime.fromisoformat(f"{end_day}T{local_end}").timestamp()
    with closing(Store(path)) as store:
        person = store.add_person("Alex", "owner")
        if channel == "control":
            response = local_client(create_app(store=store)).post(
                EVENTS, json={"person_id": person.id, **args}
            )
            assert response.status_code == 201
            assert (response.json()["start"], response.json()["end"]) == (expected_start, expected_end)
        else:
            added = call(store, person, "add_event", **args)
            assert added.outcome == "added"
            assert datetime.fromisoformat(added.data["start"]).timestamp() == expected_start
    with closing(Store(path)) as reopened:
        (event,) = calendar_book(reopened).events()
        assert (event.starts_at, event.ends_at) == (expected_start, expected_end)
        client = local_client(create_app(store=reopened))
        (item,) = client.get(EVENTS, params={"days": 1}).json()
        assert (item["start"], item["end"]) == (expected_start, expected_end)
        assert item["all_day"] == (not start)
        assert item["event_id"] == event.id
        assert client.get(ZONE).json() == {"time_zone": zone}
        if channel == "tool":
            assert ("ganztägig" if not start else local_start[:5]) in call(
                reopened, person, "list_events", day="heute"
            ).say
            if start:
                assert f"heute um {local_start[:5]}" in added.say
        book = calendar_book(reopened)
        before = datetime.fromtimestamp(expected_end - 60, clock.timezone())
        boundary = datetime.fromtimestamp(expected_end, clock.timezone())
        after = datetime.fromtimestamp(expected_end + 60, clock.timezone())
        assert book.occurrences(before, boundary)
        assert not book.occurrences(boundary, after)


def test_same_whole_day_is_known_but_the_next_date_is_separate(monkeypatch: pytest.MonkeyPatch) -> None:
    freeze(monkeypatch, ZURICH, "2027-03-28")
    with closing(Store(":memory:")) as store:
        person = store.add_person("Alex", "owner")
        for day in ("2027-03-28", "2027-03-29"):
            assert call(store, person, "add_event", title="Ausflug", start=day).outcome == "added"
            assert call(store, person, "add_event", title="Ausflug", start=day).outcome == "known"


@pytest.mark.parametrize(
    ("zone", "day", "first", "second"),
    [
        (ZURICH, "2027-10-31", "02:45+02:00", "02:15+01:00"),
        (HOWE, "2027-04-04", "01:45+11:00", "01:45+10:30"),
    ],
)
def test_repeated_hour_is_distinct_in_duplicates_lists_and_briefing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    zone: str,
    day: str,
    first: str,
    second: str,
) -> None:
    freeze(monkeypatch, zone, day)
    path = tmp_path / "calendar.sqlite"
    with closing(Store(path)) as store:
        person = store.add_person("Alex", "owner")
        other = store.add_person("Robin", "adult")
        for value, side in ((first, "vor"), (second, "nach")):
            args = {"title": "Testkurs", "start": f"{day}T{value}"}
            added = call(store, person, "add_event", **args)
            assert added.outcome == "added"
            assert f"heute um {value[:5]} {side} der Zeitumstellung" in added.say
            known = call(store, person, "add_event", **args)
            assert known.outcome == "known" and f"{side} der Zeitumstellung" in known.say
        assert call(store, None, "add_event", **args).outcome == "denied"
        assert call(store, person, "add_event", title="Ausflug", start=day, household=True).ok
    with closing(Store(path)) as reopened:
        assert len(calendar_book(reopened).events()) == 3
        client = local_client(create_app(store=reopened))
        events = client.get(EVENTS).json()
        assert [item["start_offset"] for item in events] == [None, first[5:], second[5:]]
        for tool in ("list_events", "daily_briefing"):
            spoken = call(reopened, person, tool).say
            assert "ganztägig Ausflug" in spoken
            assert spoken.index(f"{first[:5]} vor der Zeitumstellung Testkurs") < spoken.index(
                f"{second[:5]} nach der Zeitumstellung Testkurs"
            )
            shared = call(reopened, other, tool).say
            assert "Ausflug" in shared and "Testkurs" not in shared
            assert call(reopened, None, tool).outcome == "denied"


@pytest.mark.parametrize(
    ("day", "dates", "hours"),
    [
        ("2027-03-27", ("20270327", "20270328", "20270329"), [9, 10, 12]),
        ("2027-10-30", ("20271030", "20271031", "20271101"), [10, 9, 12]),
    ],
)
@pytest.mark.parametrize("basis", ["utc", "named", "floating"])
def test_subscribed_series_keep_their_time_basis_after_a_clock_change(
    monkeypatch: pytest.MonkeyPatch, day: str, dates: tuple[str, str, str], hours: list[int], basis: str
) -> None:
    freeze(monkeypatch, ZURICH, day)
    field = ";TZID=Europe/London" if basis == "named" else ""
    suffix = "Z" if basis == "utc" else ""
    feed = f"""BEGIN:VEVENT
UID:meeting
DTSTART{field}:{dates[0]}T080000{suffix}
RRULE:FREQ=DAILY;COUNT=3
END:VEVENT
BEGIN:VEVENT
UID:meeting
RECURRENCE-ID{field}:{dates[2]}T080000{suffix}
DTSTART:{dates[2]}T120000
END:VEVENT"""
    with closing(Store(":memory:")) as store:
        book = calendar_book(store)
        source = book.add_source(None, "Club", "http://127.0.0.1/feed", "127.0.0.1", external=False)
        sync_source(store, source, lambda _: feed)
        agenda = book.occurrences(clock.now(), clock.now() + timedelta(days=3))
        expected = {"utc": hours, "named": [9, 9, 12], "floating": [8, 8, 12]}
        assert [o.start.hour for o in agenda] == expected[basis]


@pytest.mark.parametrize(("day", "elapsed_end"), [("2027-03-27", 19), ("2027-10-30", 17)])
@pytest.mark.parametrize("duration", ["P1D", "PT24H"])
def test_nominal_days_keep_the_same_local_end_hour(
    monkeypatch: pytest.MonkeyPatch, day: str, elapsed_end: int, duration: str
) -> None:
    freeze(monkeypatch, ZURICH, day)
    feed = f"""BEGIN:VEVENT
DTSTART:{clock.now():%Y%m%d}T180000
DURATION:{duration}
RRULE:FREQ=DAILY;COUNT=2
END:VEVENT"""
    with closing(Store(":memory:")) as store:
        book = calendar_book(store)
        source = book.add_source(None, "Club", "http://127.0.0.1/feed", "127.0.0.1", external=False)
        sync_source(store, source, lambda _: feed)
        agenda = book.occurrences(clock.now(), clock.now() + timedelta(days=3))
        assert [o.end.hour for o in agenda if o.end] == [18 if duration == "P1D" else elapsed_end, 18]


def test_an_older_calendar_keeps_its_rows_and_picks_up_day_lengths_on_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    freeze(monkeypatch, ZURICH, "2027-03-27")
    path = tmp_path / "earlier.sqlite3"
    start = clock.now().replace(hour=18)
    with closing(Store(path)) as store:
        book = calendar_book(store)
        source = book.add_source(None, "Club", "http://127.0.0.1/feed", "127.0.0.1", external=False)
        old = book.add_event(None, "Club", start, start + timedelta(hours=1), source_id=source.id)
        # This was the schema before subscriptions distinguished days from elapsed hours.
        with store._lock, store._db:
            store._db.execute("ALTER TABLE calendar_events DROP COLUMN nominal_days")
    with closing(Store(path)) as store:
        book = calendar_book(store)
        assert book.event(old.id) == old
        feed = "BEGIN:VEVENT\nDTSTART:20270327T180000\nDURATION:P1D\nRRULE:FREQ=DAILY;COUNT=2\nEND:VEVENT"
        sync_source(store, source, lambda _: feed)
    with closing(Store(path)) as store:
        agenda = calendar_book(store).occurrences(clock.now(), clock.now() + timedelta(days=3))
        assert [event.end.hour for event in agenda if event.end] == [18, 18]


def test_an_unreadable_recurrence_id_keeps_the_valid_appointment() -> None:
    feed = "BEGIN:VEVENT\nUID:meeting\nRECURRENCE-ID:broken\nDTSTART:20270330T100000\nEND:VEVENT"
    [event] = parse_ics(feed, clock.timezone())
    assert event.start.hour == 10


@pytest.mark.parametrize("finish", ["DTEND:20271031T011500Z", "DURATION:PT30M"])
def test_subscribed_times_follow_elapsed_minutes_across_the_fold(
    monkeypatch: pytest.MonkeyPatch, finish: str
) -> None:
    freeze(monkeypatch, ZURICH, "2027-10-31")
    with closing(Store(":memory:")) as store:
        book = calendar_book(store)
        source = book.add_source(None, "Club", "http://127.0.0.1/feed", "127.0.0.1", external=False)
        feed = f"BEGIN:VEVENT\nDTSTART:20271031T004500Z\n{finish}\nEND:VEVENT"
        sync_source(store, source, lambda _: feed)
        start = clock.now()
        [event] = book.occurrences(start, start + timedelta(days=1))
        assert event.end and event.end.isoformat() == "2027-10-31T02:15:00+01:00"
        assert not book.occurrences(event.end, start + timedelta(days=1))


def test_a_subscribed_whole_day_after_a_short_day_still_ends_at_midnight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    freeze(monkeypatch, ZURICH, "2027-03-29")
    with closing(Store(":memory:")) as store:
        book = calendar_book(store)
        source = book.add_source(None, "Club", "http://127.0.0.1/feed", "127.0.0.1", external=False)
        feed = "BEGIN:VEVENT\nDTSTART;VALUE=DATE:20270328\nRRULE:FREQ=DAILY;COUNT=2\nEND:VEVENT"
        sync_source(store, source, lambda _: feed)
        [event] = book.occurrences(clock.now(), clock.now() + timedelta(days=1))
        assert event.end and event.end.isoformat() == "2027-03-30T00:00:00+02:00"


def test_a_moved_or_cancelled_occurrence_replaces_only_its_original(monkeypatch: pytest.MonkeyPatch) -> None:
    freeze(monkeypatch, ZURICH, "2027-03-28")
    feed = """BEGIN:VCALENDAR
BEGIN:VEVENT
UID:club
RECURRENCE-ID;TZID=Europe/Zurich:20270329T090000
DTSTART;TZID=Europe/Zurich:20270329T110000
END:VEVENT
BEGIN:VEVENT
UID:club
DTSTART;TZID=Europe/Zurich:20270328T090000
RRULE:FREQ=DAILY;COUNT=4
END:VEVENT
BEGIN:VEVENT
UID:club
RECURRENCE-ID:20270330T070000Z
STATUS:CANCELLED
END:VEVENT
END:VCALENDAR"""
    with closing(Store(":memory:")) as store:
        book = calendar_book(store)
        source = book.add_source(None, "Club", "http://127.0.0.1/feed", "127.0.0.1", external=False)
        sync_source(store, source, lambda _: feed)
        agenda = book.occurrences(clock.now(), clock.now() + timedelta(days=4))
        assert [(o.start.day, o.start.hour) for o in agenda] == [(28, 9), (29, 11), (31, 9)]


def test_subscribed_appointments_tell_a_repeated_hour_apart_too(monkeypatch: pytest.MonkeyPatch) -> None:
    freeze(monkeypatch, ZURICH, "2027-10-31")
    with closing(Store(":memory:")) as store:
        person = store.add_person("Alex", "owner")
        book = calendar_book(store)
        source = book.add_source(None, "Schule", "http://127.0.0.1/feed.ics", "127.0.0.1", external=False)
        starts = [datetime.fromisoformat(f"2027-10-31T0{hour}:30Z") for hour in (0, 1, 2)]
        book.replace_source_events(
            source,
            [IcsEvent(str(start), "Testkurs", start, None, all_day=False) for start in starts],
        )
        events = local_client(create_app(store=store)).get(EVENTS).json()
        assert [item["start_offset"] for item in events] == ["+02:00", "+01:00", None]
        assert [item["start"] for item in events] == [start.timestamp() for start in starts]
        spoken = call(store, person, "list_events", day="heute").say
        assert "um 02:30 vor der Zeitumstellung Testkurs, um 02:30 nach der Zeitumstellung Testkurs" in spoken
        assert "um 03:30 Testkurs" in spoken


def test_offset_is_confirmed_on_the_household_day(monkeypatch: pytest.MonkeyPatch) -> None:
    freeze(monkeypatch, ZURICH, "2027-11-03")
    with closing(Store(":memory:")) as store:
        person = store.add_person("Alex", "owner")
        result = call(store, person, "add_event", title="Testkurs", start="2027-11-02T23:15Z")
        assert result.say == "Eingetragen: Testkurs, heute um 00:15."
        assert result.data["start"] == "2027-11-03T00:15:00+01:00"
        assert call(store, person, "add_event", title="Testkurs", start="2027-11-03T00:15").outcome == "known"
        assert "00:15 Testkurs" in call(store, person, "list_events", day="heute").say


def test_local_series_keep_civil_starts_exceptions_and_whole_days(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    freeze(monkeypatch, ZURICH, "2027-10-31")
    day = clock.now()
    week = timedelta(weeks=1)
    path = tmp_path / "calendar.sqlite"
    with closing(Store(path)) as store:
        book = calendar_book(store)
        book.add_event(
            None, "Ausflug", day, day + timedelta(days=1), all_day=True, rrule="FREQ=WEEKLY;COUNT=2"
        )
        meeting = day.replace(hour=1, minute=45)
        book.add_event(
            None,
            "Testkurs",
            meeting - week,
            meeting.replace(hour=2) - week,
            rrule="FREQ=WEEKLY;COUNT=4",
            exdates=(meeting + week,),
        )
    with closing(Store(path)) as reopened:
        book = calendar_book(reopened)
        items = book.occurrences(day, day + 3 * week)
        assert [item.start.isoformat() for item in items] == [
            "2027-10-31T00:00:00+02:00",
            "2027-11-07T00:00:00+01:00",
            "2027-10-31T01:45:00+02:00",
            "2027-11-14T01:45:00+01:00",
        ]
        assert [item.end.isoformat() for item in items if item.end] == [
            "2027-11-01T00:00:00+01:00",
            "2027-11-08T00:00:00+01:00",
            "2027-10-31T02:45:00+02:00",
            "2027-11-14T02:45:00+01:00",
        ]
        repeated = book.occurrences(day.replace(hour=2, minute=30, fold=1), day.replace(hour=3))
        assert [item.title for item in repeated] == ["Ausflug"]
        following = day + timedelta(days=1)
        assert not book.occurrences(following, following + timedelta(hours=1))


# The local day before each change and the day of the change itself.
CHANGES = [
    (ZURICH, "2027-03-27", "2027-03-28"),
    (ZURICH, "2027-10-30", "2027-10-31"),
    (HOWE, "2027-10-02", "2027-10-03"),
    (HOWE, "2027-04-03", "2027-04-04"),
]


@pytest.mark.parametrize(("zone", "before", "day"), CHANGES)
def test_reminders_and_appointments_read_every_clock_time_alike(
    monkeypatch: pytest.MonkeyPatch, zone: str, before: str, day: str
) -> None:
    freeze(monkeypatch, zone, before)

    def read(parse: Any, text: str) -> float | str:
        try:
            return float(parse(text).timestamp())
        except ValueError as error:
            message = str(error)
            assert text[11:16] not in message and day not in message
            return "twice" if "zweimal" in message else "never" if "nicht" in message else message

    seen = set()
    for minute in range(5 * 60):
        for offset in ("", "Z", "+02:00", "-0930"):
            text = f"{day}T{minute // 60:02}:{minute % 60:02}{offset}"
            appointment = read(lambda value: clock.parse_instant(value, clock.timezone()), text)
            assert read(clock.parse_due, text) == appointment
            if not offset:
                seen.add(appointment if isinstance(appointment, str) else "once")
            else:
                assert appointment == datetime.fromisoformat(text).timestamp()
    assert seen == {"once", "never" if (zone, before) in (CHANGES[0][:2], CHANGES[2][:2]) else "twice"}


@pytest.mark.parametrize(
    ("zone", "before", "day", "first", "second"),
    [
        (ZURICH, "2027-10-30", "2027-10-31", "02:30+02:00", "02:30+01:00"),
        # Only five minutes apart, within the window for duplicates of both tools.
        (HOWE, "2027-04-03", "2027-04-04", "01:57+11:00", "01:32+10:30"),
    ],
)
def test_a_reminder_and_an_appointment_share_both_sides_of_a_repeated_hour(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    zone: str,
    before: str,
    day: str,
    first: str,
    second: str,
) -> None:
    freeze(monkeypatch, zone, before)
    path = tmp_path / "calendar.sqlite"
    instants = [datetime.fromisoformat(f"{day}T{value}").timestamp() for value in (first, second)]
    with closing(Store(path)) as store:
        person = store.add_person("Alex", "owner")
        for value, side in ((first, "vor"), (second, "nach")):
            moment, said = f"{day}T{value}", f"morgen um {value[:5]} {side} der Zeitumstellung"
            planned = call(store, person, "set_reminder", text="Testkurs", due=moment)
            added = call(store, person, "add_event", title="Testkurs", start=moment)
            assert (planned.outcome, added.outcome) == ("planned", "added")
            assert planned.data["due"] == added.data["start"]
            assert said in planned.say and said in added.say
    with closing(Store(path)) as reopened:
        for value, side in ((first, "vor"), (second, "nach")):
            known = f"um {value[:5]} {side} der Zeitumstellung"
            for tool, arguments in (
                ("set_reminder", {"text": "Testkurs", "due": f"{day}T{value}"}),
                ("add_event", {"title": "Testkurs", "start": f"{day}T{value}"}),
            ):
                again = call(reopened, person, tool, **arguments)
                assert again.outcome == "known" and known in again.say
        # A clock reading alone names neither, and nothing but the reason is said.
        for tool, arguments in (
            ("set_reminder", {"text": "Geheim", "due": f"{day}T{first[:5]}"}),
            ("add_event", {"title": "Geheim", "start": f"{day}T{first[:5]}"}),
        ):
            refused = call(reopened, person, tool, **arguments)
            assert refused.outcome == "invalid" and "zweimal" in refused.say
            assert not any(word in refused.say for word in ("Geheim", "Alex", first[:5], day))
        assert [reminder.due_at for reminder in reopened.reminders(person.id)] == instants
        assert [event.starts_at for event in calendar_book(reopened).events()] == instants
        assert [event.ends_at for event in calendar_book(reopened).events()] == [at + 3600 for at in instants]
