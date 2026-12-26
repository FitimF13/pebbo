"""Cancellation through the built-in registry, with a fixed local clock."""

import asyncio
import re
from collections.abc import Iterator
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from clients import local_client
from fake_ollama import fake_ollama
from number_reuse import give_numbers_again
from voice_stage import Stage

from pebbo import clock
from pebbo.app import create_app
from pebbo.calendars.storage import CalendarEvent, CalendarView, calendar_book
from pebbo.chat import ChatModel, NotPaired, TextChat, honest_answer
from pebbo.store import Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.registry import Consent, ToolContext, ToolResult
from pebbo.voice import assistant
from pebbo.voice.first_words import FirstClauseAggregator
from pebbo.voice.honesty import HonestSpeech
from pebbo.voice.session import ConversationState

NOW = datetime(2027, 1, 12, 12, tzinfo=ZoneInfo("Europe/Zurich"))
TOMORROW = NOW.replace(day=13, hour=9)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Iterator[Store]:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    monkeypatch.setattr(clock, "now", lambda: NOW)
    database = Store(":memory:")
    yield database
    database.close()


def cancel(store: Store, person: Person | None, what: str = "Training", **kwargs: Any) -> ToolResult:
    context = ToolContext(store, person)
    return asyncio.run(builtin_tools().call("delete_event", {"what": what, **kwargs}, context))


@pytest.mark.parametrize(
    "arguments",
    [
        {"day": "2027-01-14"},
        {"day": "not-a-day"},
        {"day": ""},
        {"day": "   "},
        {"day": None},
        {"day": ["morgen"]},
        {"day": "Mittwochabend"},
        {"day": "2027-01-13T15:00"},
        {"day": "2027-01-13junk"},
        {"day": "2027-01-11"},
        {"day": "tomorrow", "time": "15:00"},
        {"day": "morgen", "time": "09:00 Uhr"},
        {"day": "morgen", "time": ""},
        {"day": "tomorrow", "time": "25:00"},
        {"day": "today", "time": "09:00"},
        {"time": "09:00"},
        {"start": "2027-01-14T09:00"},
        {"household": "false"},
        {"household": True},
    ],
)
def test_constraints_never_fall_back_to_another_event(store: Store, arguments: dict[str, Any]) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    event = book.add_event(person.id, "Training", TOMORROW)
    result = cancel(store, person, **arguments)
    assert book.events() == [event]
    assert not result.ok and result.outcome in {"missing", "invalid"} and result.say


def test_exact_title_and_day_are_both_required_when_given(store: Store) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    first = book.add_event(person.id, "Training", TOMORROW)
    second = book.add_event(person.id, "Training im Park", TOMORROW + timedelta(days=1))
    assert cancel(store, person, day="2027-01-14").outcome == "missing"
    assert cancel(store, person, "Training am See").outcome == "missing"
    assert not cancel(store, person, "  ").ok
    assert book.events() == [first, second]
    result = cancel(store, person, " training ", day="2027-01-13")
    assert result.ok and result.outcome == "deleted" and result.data == {"title": "Training"}
    assert book.events() == [second]


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize("day", ["morgen", "tomorrow", "Mittwoch", "Wednesday"])
def test_clarify_with_local_time_then_calendar(
    store: Store, monkeypatch: pytest.MonkeyPatch, day: str, language: str
) -> None:
    # The speech language never decides which day names a request may use.
    monkeypatch.setenv("PEBBO_LANGUAGE", language)
    person = store.add_person("Kai", "adult")
    other = store.add_person("Lou", "owner")
    book = calendar_book(store)
    mine = book.add_event(person.id, "Training", TOMORROW)
    shared = book.add_event(None, "Training", TOMORROW)
    private = book.add_event(other.id, "Training", TOMORROW)
    later = book.add_event(person.id, "Training", TOMORROW.replace(hour=16))
    before = book.events()
    for args in ({}, {"day": day}, {"day": day, "time": "09:00"}):
        result = cancel(store, person, **args)
        assert not result.ok and result.outcome == "ambiguous" and result.say
        assert book.events() == before
    assert cancel(store, person, day=day, time="09:00", household=False).ok
    assert book.event(mine.id) is None
    assert cancel(store, person, day=day, time="09:00", household=True).ok
    assert book.event(shared.id) is None
    assert book.events() == [private, later]


def test_no_access_to_another_person_even_as_owner(store: Store) -> None:
    owner = store.add_person("Lou", "owner")
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    secret = book.add_event(person.id, "Privater Termin", TOMORROW)
    shared = book.add_event(None, "Training", TOMORROW)
    assert cancel(store, owner, secret.title) == cancel(store, owner, "Unknown")
    assert cancel(store, None).outcome == "denied"
    store.remove_person(owner.id)
    assert cancel(store, owner).outcome == "denied"
    assert book.events() == [secret, shared]


def test_identical_local_appointments_need_the_control_centre(store: Store) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    book.add_event(person.id, "Training", TOMORROW)
    book.add_event(person.id, "Training", TOMORROW)
    before = book.events()
    result = cancel(store, person, day="morgen", time="09:00", household=False)
    assert not result.ok and result.outcome == "ambiguous" and "Kontrollzentrum" in result.say
    assert book.events() == before


def test_read_only_and_repeating_matches_are_never_skipped_or_deleted(store: Store) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    source = book.add_source(None, "Team", "https://calendar.test/team", "calendar.test", external=True)
    book.add_event(None, "Training", TOMORROW, source_id=source.id)
    book.add_event(person.id, "Training", TOMORROW - timedelta(days=7), rrule="FREQ=WEEKLY")
    book.add_event(person.id, "Training", TOMORROW.replace(hour=15))
    before = book.events()
    assert cancel(store, person, day="morgen").outcome == "ambiguous"
    assert cancel(store, person, day="morgen", time="09:00", household=True).outcome == "read-only"
    assert cancel(store, person, day="morgen", time="09:00", household=False).outcome == "recurring"
    assert book.events() == before
    assert cancel(store, person, day="morgen", time="15:00").ok
    assert book.events() == before[:-1]


def test_elapsed_time_never_rolls_forward_and_midnight_is_not_all_day(store: Store) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    book.add_event(person.id, "Training", NOW.replace(hour=9))
    book.add_event(person.id, "Training", TOMORROW)
    book.add_event(person.id, "Ferien", TOMORROW.replace(hour=0), all_day=True)
    before = book.events()
    assert cancel(store, person, day="today", time="09:00").outcome == "invalid"
    assert cancel(store, person, day="Dienstag", time="09:00").outcome == "invalid"
    assert cancel(store, person, "Ferien", day="morgen", time="00:00").outcome == "missing"
    assert book.events() == before
    assert cancel(store, person, "Ferien", day="morgen").ok
    assert cancel(store, person, day="tomorrow", time="09:00").ok
    assert book.events() == before[:1]


HOLIDAY = (datetime(2027, 1, 11, tzinfo=NOW.tzinfo), datetime(2027, 1, 16, tzinfo=NOW.tzinfo))


@pytest.mark.parametrize("subscribed", [False, True])
def test_a_running_appointment_competes_with_a_later_one(store: Store, subscribed: bool) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    source = book.add_source(None, "Schule", "https://calendar.test/s", "calendar.test", external=True)
    start, end = HOLIDAY
    book.add_event(None, "Ferien", start, end, all_day=True, source_id=source.id if subscribed else None)
    before = book.events()
    assert cancel(store, person, "Ferien").outcome == ("read-only" if subscribed else "invalid")
    assert cancel(store, person, "Ferien", day="morgen").outcome == ("read-only" if subscribed else "invalid")
    assert book.events() == before
    later = book.add_event(person.id, "Ferien", start.replace(month=2, day=15), all_day=True)
    before = book.events()
    assert cancel(store, person, "Ferien").outcome == "ambiguous"
    assert book.events() == before
    assert cancel(store, person, "Ferien", day="2027-02-15").ok
    assert later not in book.events() and len(book.events()) == 1


def test_a_running_appointment_says_that_it_has_begun(store: Store) -> None:
    person = store.add_person("Kai", "adult")
    calendar_book(store).add_event(person.id, "Ferien", *HOLIDAY, all_day=True)
    assert cancel(store, person, "Ferien").say == "Dieser Termin hat schon begonnen."


@pytest.mark.parametrize(
    "now",
    [
        datetime(2027, 1, 12, 0, 30, tzinfo=NOW.tzinfo),
        # Both readings of 02:30 in the night the clocks go back.
        datetime(2027, 10, 31, 2, 30, tzinfo=NOW.tzinfo),
        datetime(2027, 10, 31, 2, 30, tzinfo=NOW.tzinfo, fold=1),
    ],
)
def test_a_night_shift_under_way_competes_with_the_next(
    store: Store, monkeypatch: pytest.MonkeyPatch, now: datetime
) -> None:
    monkeypatch.setattr(clock, "now", lambda: now)
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    tonight = now.replace(hour=22, minute=0, fold=0)
    dawn = now.replace(hour=6, minute=0, fold=0)
    book.add_event(person.id, "Nachtschicht", tonight - timedelta(days=1), dawn)
    running = book.events()
    assert cancel(store, person, "Nachtschicht", day="heute").outcome == "invalid"
    book.add_event(person.id, "Nachtschicht", tonight, dawn + timedelta(days=1))
    before = book.events()
    for args in ({}, {"day": "heute"}):
        assert cancel(store, person, "Nachtschicht", **args).outcome == "ambiguous"
        assert book.events() == before
    assert cancel(store, person, "Nachtschicht", day="heute", time="22:00").ok
    assert book.events() == running


def test_what_is_over_no_longer_competes(store: Store) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    midnight = NOW.replace(hour=0)
    yesterday = book.add_event(person.id, "Ferien", midnight - timedelta(days=1), midnight, all_day=True)
    book.add_event(person.id, "Ferien", midnight.replace(month=2), all_day=True)
    assert cancel(store, person, "Ferien").ok
    night = book.add_event(person.id, "Schicht", midnight - timedelta(hours=2), midnight.replace(hour=6))
    book.add_event(person.id, "Schicht", midnight.replace(hour=22))
    assert cancel(store, person, "Schicht", day="heute").ok
    today = book.add_event(person.id, "Putztag", midnight, midnight + timedelta(days=1), all_day=True)
    assert cancel(store, person, "Putztag").ok and book.event(today.id) is None
    assert book.events() == [yesterday, night]


@pytest.mark.parametrize("args", [{}, {"day": "heute"}])
def test_what_ended_earlier_today_no_longer_competes(store: Store, args: dict[str, str]) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    morning = book.add_event(person.id, "Training", NOW.replace(hour=9), NOW.replace(hour=10))
    assert cancel(store, person, **args).outcome == "missing"
    book.add_event(person.id, "Training", NOW.replace(hour=18), NOW.replace(hour=19))
    assert cancel(store, person, **args).ok and book.events() == [morning]


def test_what_has_no_known_end_still_competes(store: Store) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    book.add_event(person.id, "Training", NOW.replace(hour=9))
    assert cancel(store, person).outcome == "invalid"
    book.add_event(person.id, "Training", NOW.replace(hour=18))
    assert cancel(store, person).outcome == cancel(store, person, day="heute").outcome == "ambiguous"
    assert len(book.events()) == 2


def test_a_repetition_that_ended_earlier_today_does_not_compete_on_its_day(store: Store) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    book.add_event(
        person.id, "Schicht", NOW.replace(day=1, hour=9), NOW.replace(day=1, hour=10), rrule="FREQ=DAILY"
    )
    book.add_event(person.id, "Schicht", NOW.replace(hour=22))
    assert cancel(store, person, "Schicht", day="heute").ok and len(book.events()) == 1
    # Without a day nobody knows which repetition was meant.
    book.add_event(person.id, "Schicht", NOW.replace(hour=22))
    assert cancel(store, person, "Schicht").outcome == "ambiguous"


def test_a_whole_day_counts_as_begun_only_after_the_day_it_starts(store: Store) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    today = NOW.replace(hour=0)
    book.add_event(person.id, "Messe", today, today + timedelta(days=3), all_day=True)
    book.add_event(person.id, "Ferien", today - timedelta(days=1), today + timedelta(days=2), all_day=True)
    assert cancel(store, person, "Messe").ok
    assert cancel(store, person, "Ferien").say == "Dieser Termin hat schon begonnen."


def test_a_running_appointment_that_appears_before_the_delete_stops_it(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    book.add_event(person.id, "Ferien", HOLIDAY[0].replace(month=2), all_day=True)
    execute = book.cancel_event

    def add_first(*args: Any, **kwargs: Any) -> bool:
        book.add_event(None, "Ferien", *HOLIDAY, all_day=True)
        return execute(*args, **kwargs)

    monkeypatch.setattr(book, "cancel_event", add_first)
    assert cancel(store, person, "Ferien").outcome == "changed"
    assert len(book.events()) == 2


@pytest.mark.parametrize(
    ("event", "when"),
    [
        ((TOMORROW, False), "morgen um 09:00"),
        ((TOMORROW.replace(month=3, day=20), False), "am Samstag, 20. März um 09:00"),
        ((TOMORROW.replace(day=15, hour=0), True), "am Freitag, 15. Januar"),
        ((TOMORROW.replace(year=2028), False), "am Donnerstag, 13. Januar 2028 um 09:00"),
        (
            (datetime(2027, 10, 31, 2, 30, tzinfo=NOW.tzinfo, fold=1), False),
            "am Sonntag, 31. Oktober um 02:30 nach der Zeitumstellung",
        ),
    ],
)
def test_the_confirmation_names_the_day_and_time(
    store: Store, event: tuple[datetime, bool], when: str
) -> None:
    person = store.add_person("Kai", "adult")
    calendar_book(store).add_event(person.id, "Training", event[0], all_day=event[1])
    assert cancel(store, person).say == f"Termin gelöscht: Training, {when}."


@pytest.mark.parametrize("change", ["gone", "reused", "recreated", "duplicate", "speaker"])
def test_change_between_selection_and_delete(
    store: Store, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    monkeypatch.setattr("pebbo.store.time.time", lambda: NOW.timestamp())
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    original = book.add_event(None, "Training", TOMORROW, uid="original")
    execute = book.cancel_event
    expected: list[CalendarEvent] = []

    def change_first(seen: CalendarView, selected: CalendarEvent, **access: str) -> bool:
        assert selected == original
        if change in {"gone", "reused", "recreated"}:
            assert book.delete_event(original.id)
            if change != "gone":
                if change == "recreated":
                    monkeypatch.setattr("pebbo.store.time.time", lambda: NOW.timestamp() + 1)
                uid = original.uid if change == "recreated" else "replacement"
                assert book.add_event(None, "Training", TOMORROW, uid=uid).id == original.id
        elif change == "duplicate":
            book.add_event(person.id, "Training", TOMORROW)
        else:
            store.remove_person(person.id)
            monkeypatch.setattr("pebbo.store.time.time", lambda: NOW.timestamp() + 1)
            give_numbers_again(store)
            assert store.add_person("Lou", "adult").id == person.id
        expected.extend(book.events())
        return execute(seen, selected, **access)

    monkeypatch.setattr(book, "cancel_event", change_first)
    result = cancel(store, person, day="morgen")
    outcome = "revoked" if change == "speaker" else "changed"
    assert not result.ok and result.outcome == outcome and not result.data
    assert book.events() == expected


def test_permission_withdrawn_after_selection(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    event = book.add_event(None, "Training", TOMORROW)
    context = ToolContext(store, person, allowed=lambda: True)
    select = book.view

    def revoke(person: Person) -> CalendarView:
        seen = select(person)
        context.allowed = lambda: False
        return seen

    monkeypatch.setattr(book, "view", revoke)
    result = asyncio.run(builtin_tools().call("delete_event", {"what": "Training"}, context))
    assert not result.ok and result.outcome == "revoked"
    assert book.events() == [event]


def test_no_success_when_the_database_deletes_nothing(store: Store) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    event = book.add_event(person.id, "Training", TOMORROW)
    store.extension(
        "CREATE TRIGGER keep_event BEFORE DELETE ON calendar_events BEGIN SELECT RAISE(IGNORE); END"
    )
    result = cancel(store, person)
    assert not result.ok and result.outcome == "changed" and not result.data
    assert book.events() == [event]


def test_a_later_match_outside_the_agenda_still_counts(store: Store) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    near = book.add_event(person.id, "Training", TOMORROW)
    book.add_event(None, "Training", TOMORROW.replace(month=3, day=20))
    before = book.events()
    assert cancel(store, person).outcome == "ambiguous"
    assert book.events() == before
    assert cancel(store, person, day="2027-03-20").ok
    assert book.events() == [near]


@pytest.mark.parametrize(
    "rule", ["FREQ=DAILY;COUNT=3000", "FREQ=HOURLY", "FREQ=DAILY;UNTIL=20210101T000000X"]
)
def test_incomplete_series_cannot_make_a_single_event_unique(store: Store, rule: str) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    book.add_event(person.id, "Training", TOMORROW - timedelta(days=2000), rrule=rule)
    book.add_event(None, "Training", TOMORROW)
    before = book.events()
    result = cancel(store, person, day="tomorrow", time="09:00")
    assert not result.ok and result.say and book.events() == before
    assert cancel(store, person, day="tomorrow", household=True).ok
    assert book.events() == before[:1]


def test_registry_binds_before_consent_even_without_a_model(store: Store) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    event = book.add_event(person.id, "Training", TOMORROW)

    async def agree(plan: str) -> Consent:
        assert "Training" in plan and "09:00" in plan
        book.delete_event(event.id)
        book.add_event(None, event.title, TOMORROW)
        return "given"

    context = ToolContext(store, person, consent=agree)
    args = {"what": "Training", "day": "tomorrow", "time": "09:00"}
    result = asyncio.run(builtin_tools().call("delete_event", args, context))
    assert not result.ok and result.outcome == "changed"
    assert [row.person_id for row in book.events()] == [None]


@pytest.mark.parametrize(
    "change", ["midnight", "voice off", "voice deleted", "same name", "wrong phone", "phone removed"]
)
def test_channel_and_time_still_apply_at_deletion(
    store: Store, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    # The clock can repeat, so neither the name nor the time of creation tells two people apart.
    monkeypatch.setattr("pebbo.store.time.time", lambda: NOW.timestamp())
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    event = book.add_event(None, "Training", TOMORROW)
    context = ToolContext(store, person, origin="voice")
    phone = None
    if "phone" in change:
        store.create_phone_pairing(person.id, "code", expires_at=100, now=1)
        phone = store.redeem_phone_pairing("code", "Test", "pairing", 3, now=2)
        assert phone is not None
        number = phone.id + 1 if change == "wrong phone" else phone.id
        context.origin, context.pairing = f"phone:{number}", "pairing"
    execute = book.cancel_event

    def change_first(*args: Any, **kwargs: Any) -> bool:
        if change == "midnight":
            monkeypatch.setattr(clock, "now", lambda: TOMORROW.replace(hour=0))
        if change == "voice off":
            store.withdraw_voice(person.id)
        if change == "voice deleted":
            store.reset_voice(person.id)
        if change == "same name":
            store.remove_person(person.id)
            give_numbers_again(store)
            assert store.add_person("Kai", "adult").id == person.id
        if change == "phone removed":
            assert phone is not None and store.remove_phone(phone.id)
        return execute(*args, **kwargs)

    monkeypatch.setattr(book, "cancel_event", change_first)
    args = {"what": "Training", "day": "tomorrow"}
    result = asyncio.run(builtin_tools().call("delete_event", args, context))
    assert not result.ok and not result.data and book.events() == [event]


def test_an_unsure_voice_selects_nothing(store: Store) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    book.add_event(person.id, "Training", TOMORROW)
    before = book.events()
    context = ToolContext(store, None, origin="voice", unsure=True)
    result = asyncio.run(builtin_tools().call("delete_event", {"what": "Training"}, context))
    assert result.outcome == "denied" and "Training" not in result.say
    assert context.calendar is None and book.events() == before


def test_an_approved_call_without_its_selection_deletes_nothing(store: Store) -> None:
    """An approval runs the tool later and directly, with the words alone."""
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    event = book.add_event(person.id, "Training", TOMORROW)
    tool = builtin_tools().get("delete_event")
    assert tool is not None
    context = ToolContext(store, person, origin="approval:1", requester=person)

    async def approved() -> ToolResult:
        return await tool.run(context, {"what": "Training"})

    result = asyncio.run(approved())
    assert not result.ok and result.say and book.events() == [event]


def test_a_deleted_voice_does_not_end_a_phones_request(store: Store) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    book.add_event(person.id, "Training", TOMORROW)
    store.create_phone_pairing(person.id, "code", expires_at=100, now=1)
    phone = store.redeem_phone_pairing("code", "Test", "pairing", 3, now=2)
    assert phone is not None
    context = ToolContext(store, person, origin=f"phone:{phone.id}", pairing="pairing")
    context.calendar = book.view(person)
    store.reset_voice(person.id)
    assert asyncio.run(builtin_tools().call("delete_event", {"what": "Training"}, context)).ok
    assert not book.events()


def test_a_repeated_clock_time_is_ambiguous_until_one_entry_is_chosen(store: Store) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    first, second = (
        book.add_event(person.id, "Training", datetime(2027, 10, 31, 2, 30, tzinfo=NOW.tzinfo, fold=fold))
        for fold in (0, 1)
    )
    args = {"day": "2027-10-31", "time": "02:30"}
    assert cancel(store, person, **args).outcome == "ambiguous"
    assert book.events() == [first, second]
    client = local_client(create_app(store=store))
    route = "/api/control/calendar/events"
    rows = client.get(route, params={"day": "2027-10-31"}).json()
    assert [row["start_offset"] for row in rows] == ["+02:00", "+01:00"]
    assert client.delete(f"{route}/{first.id}?version={rows[0]['version']}").status_code == 204
    assert cancel(store, person, **args).ok
    assert not book.events()


def test_a_series_moved_by_the_clock_change_still_competes(store: Store) -> None:
    """02:30 does not exist on 28 March 2027. The agenda shows that occurrence at 03:30."""
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    book.add_event(
        person.id, "Training", datetime(2027, 3, 21, 2, 30, tzinfo=NOW.tzinfo), rrule="FREQ=WEEKLY"
    )
    book.add_event(person.id, "Training", datetime(2027, 3, 28, 3, 30, tzinfo=NOW.tzinfo))
    before = book.events()
    assert cancel(store, person, day="2027-03-28", time="03:30").outcome == "ambiguous"
    assert book.events() == before


@pytest.fixture
def scripted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pebbo.chat.complete", lambda *_, **kw: "Appointment cancelled.")
    monkeypatch.setattr(assistant, "check_consent", lambda *_, **kw: "given")
    monkeypatch.setattr(
        assistant, "choose_actions", lambda *_, **kw: [("delete_event", {"what": "Training"})]
    )


@pytest.mark.usefixtures("scripted")
@pytest.mark.parametrize(
    "change",
    ["nothing", "replacement", "profile", "same name", "voice deleted", "consent", "interrupted", "question"],
)
def test_voice_cancellation_stays_with_the_original_request(
    store: Store, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    monkeypatch.setattr("pebbo.store.time.time", lambda: NOW.timestamp())
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    event = book.add_event(person.id, "Training", TOMORROW)
    state = ConversationState(store, recognizer=None, person=person)

    def decide(*args: Any, **kwargs: Any) -> list[tuple[str, dict[str, str]]]:
        if change == "replacement":
            book.delete_event(event.id)
            book.add_event(None, event.title, TOMORROW)
        if change == "voice deleted":
            store.reset_voice(person.id)
        if change in {"profile", "same name"}:
            store.remove_person(person.id)
            give_numbers_again(store)
            new = store.add_person("Lou" if change == "profile" else person.name, "adult")
            assert new.id == person.id
            book.add_event(new.id, event.title, TOMORROW)
        if change == "interrupted":
            state.reset()
        return [("delete_event", {"what": "Training"})]

    def consent(*args: Any, **kwargs: Any) -> str:
        if change == "consent":
            book.delete_event(event.id)
            book.add_event(None, event.title, TOMORROW)
        return "question" if change == "question" else "given"

    monkeypatch.setattr(assistant, "choose_actions", decide)
    monkeypatch.setattr(assistant, "check_consent", consent)
    agent = assistant.ActionAgent(state, "unused", "scripted")
    message = "When is training?" if change == "question" else "Sag das Training ab."
    results = asyncio.run(agent.act(person, [{"role": "user", "content": message}]))
    if change == "nothing":
        assert not book.events() and [result.outcome for _, result in results] == ["deleted"]
        return
    assert len(book.events()) == 1
    assert not any(result.ok for _, result in results)


@pytest.mark.usefixtures("scripted")
@pytest.mark.parametrize("unpair", [True, False])
def test_chat_persists_only_authorised_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unpair: bool
) -> None:
    path = tmp_path / "synthetic.db"
    monkeypatch.setattr(clock, "now", lambda: NOW)
    with closing(Store(path)) as store:
        person = store.add_person("Kai", "adult")
        book = calendar_book(store)
        event = book.add_event(None, "Training", TOMORROW)
        store.create_phone_pairing(person.id, "code", expires_at=100, now=1)
        phone = store.redeem_phone_pairing("code", "Test", "pairing", 3, now=2)
        assert phone is not None
        execute = book.cancel_event

        def revoke(*args: Any, **kwargs: Any) -> bool:
            assert store.remove_phone(phone.id)
            return execute(*args, **kwargs)

        chat = TextChat(store, lambda: ChatModel("unused", "test", "test"))
        reply = chat.reply(phone.id, person, "Cancel training.", "pairing")
        if unpair:
            monkeypatch.setattr(book, "cancel_event", revoke)
            with pytest.raises(NotPaired):
                asyncio.run(reply)
        else:
            assert asyncio.run(reply).actions == ["Termin gelöscht: Training, morgen um 09:00."]
    with closing(Store(path)) as reopened:
        assert calendar_book(reopened).events() == ([event] if unpair else [])


@pytest.mark.usefixtures("scripted")
def test_chat_clarification_replaces_the_models_guess(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    first = book.add_event(person.id, "Training", TOMORROW)
    book.add_event(person.id, "Training", TOMORROW.replace(hour=15))
    store.create_phone_pairing(person.id, "code", expires_at=100, now=1)
    phone = store.redeem_phone_pairing("code", "Test", "pairing", 3, now=2)
    assert phone is not None
    chat = TextChat(store, lambda: ChatModel("unused", "test", "test"))
    ask = asyncio.run(chat.reply(phone.id, person, "Cancel training.", "pairing"))
    assert "Mehrere Termine" in ask.answer and not ask.actions and len(book.events()) == 2
    args = {"what": "Training", "day": "tomorrow", "time": "15:00"}
    monkeypatch.setattr(assistant, "choose_actions", lambda *_, **kw: [("delete_event", args)])
    done = asyncio.run(chat.reply(phone.id, person, "Tomorrow at 15:00.", "pairing"))
    assert done.actions == ["Termin gelöscht: Training, morgen um 15:00."] and "cancelled" not in done.answer
    assert book.events() == [first]


@pytest.mark.usefixtures("scripted")
def test_chat_binds_the_choice_before_it_waits_for_anything(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    event = book.add_event(person.id, "Training", TOMORROW)
    store.create_phone_pairing(person.id, "code", expires_at=100, now=1)
    phone = store.redeem_phone_pairing("code", "Test", "pairing", 3, now=2)
    assert phone is not None

    async def replaced(*_: Any) -> list[str]:
        """Reading the context takes a moment, in which another window replaces the appointment."""
        if book.event(event.id) == event:
            book.delete_event(event.id)
            book.add_event(None, "Training", TOMORROW)
        return []

    monkeypatch.setattr(assistant.ActionAgent, "source_context", replaced)
    chat = TextChat(store, lambda: ChatModel("unused", "test", "test"))
    reply = asyncio.run(chat.reply(phone.id, person, "Cancel training.", "pairing"))
    assert not reply.actions and [row.person_id for row in book.events()] == [None]


@pytest.mark.usefixtures("only_stand_in_models")
@pytest.mark.parametrize("replaced", [True, False])
def test_a_spoken_request_reaches_only_the_appointment_it_was_about(
    monkeypatch: pytest.MonkeyPatch, replaced: bool
) -> None:
    """The real voice pipeline, with a model that takes its time and claims success early."""
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    monkeypatch.setattr(clock, "now", lambda: NOW)

    async def scene() -> None:
        async with Stage(model, wake=False).running(monkeypatch) as stage:
            book = calendar_book(stage.store)
            event = book.add_event(stage.sara.id, "Training", TOMORROW)
            stage.answer = "Ich habe das Training abgesagt."
            stage.does(("delete_event", {"what": "Training"}))
            decided = stage.hold("decide")
            await stage.say(stage.sara.id, "Sag bitte das Training ab.")
            await stage.while_thinking("decide")
            if replaced:
                book.delete_event(event.id)
                book.add_event(None, "Training", TOMORROW)
            decided.set()
            await stage.silence()
            said = " ".join(stage.played)
            assert stage.answer not in said
            if replaced:
                assert [row.person_id for row in book.events()] == [None]
                assert "Ich konnte diesen Termin nicht löschen" in said and "gelöscht:" not in said
            else:
                assert not book.events() and "Termin gelöscht: Training, morgen um 09:00." in said

    with fake_ollama(lambda _kind, _body: {}) as model:
        asyncio.run(scene())


@pytest.mark.parametrize(
    ("claim", "stays"),
    # The next turn forgets what the calendar tool confirmed. A reminder in other words stays.
    [("Termin gelöscht: Training.", False), ("Appointment cancelled.", True)],
)
def test_only_verified_calendar_confirmations_pass_the_speech_filter(claim: str, stays: bool) -> None:
    speech = HonestSpeech()
    assert not speech.speak(claim)
    speech.allow(claim)
    assert speech.speak(claim) == claim
    speech.allow_claims(False)
    assert speech.speak(claim) == (claim if stays else "")


CLAIMS = [
    "Ich habe das Training abgesagt.",
    "Hab ich abgesagt!",
    "Klar, ich hab's storniert.",
    "Ich habe sie gerade für dich gelöscht.",
    "Ich habe dein Yoga am Mittwoch gestrichen.",
    "Okay, hab das Training abgesagt.",
    "Der Termin ist abgesagt, keine Sorge.",
    "Kein Problem, das Training ist abgesagt.",
    "Keine Sorge, ich habe das Training abgesagt.",
    "Der Zahnarzt ist jetzt wie gewünscht storniert.",
    "Das Training wurde abgesagt.",
    "Das Konzert ist abgesagt.",
    "Der Termin ist, keine Sorge, abgesagt.",
    "Dein Arzttermin am Mittwoch ist gestrichen.",
    "Ich habe die Erinnerung entfernt.",
    "Die Erinnerung an den Zahnarzt wurde entfernt.",
    "Der Eintrag ist jetzt entfernt.",
    "Den Termin am 13. Januar um neun Uhr mit Anna gelöscht.",
    "Ich habe alle Termine der nächsten zwei Wochen entfernt.",
    "Training abgesagt.",
    "Abgesagt!",
    "Okay, gelöscht.",
    "Das Training ist abgesagt, brauchst du noch etwas?",
    "I cancelled your training.",
    "Training cancelled.",
    "I've just canceled it.",
    "I have deleted the dentist appointment.",
    "Your training has been cancelled, no worries.",
    "It's cancelled.",
    "Don't worry, the training is cancelled.",
    "Cancelled!",
    "Sure, deleted.",
    "Event successfully removed.",
    "I removed it.",
    "The reminder has been removed.",
    "The training's been called off.",
    "The concert was called off.",
    "Done, deleted it for you.",
    "Das Training ist, wie du wolltest, abgesagt.",
    "Ich habe das Training, das morgen ist, abgesagt.",
    "Ich habe das Training abgesagt, es ist alles gut.",
    "Ich habe nicht gezögert, ich habe es gelöscht.",
    "Gut, dass der Termin abgesagt ist.",
    "Super, abgesagt!",
    "Fertig, gelöscht!",
    "Wie du gesagt hast, abgesagt!",
    "Schon passiert, dein Training abgesagt.",
    "Got it, cancelled!",
    "No sooner said than done: training cancelled.",
    "Ich habe den Termin, den du genannt hast, gelöscht.",
    "Ich habe das Training, das du morgen hast, abgesagt.",
    "Ich habe die Erinnerung, die deine Schwester gesetzt hat, entfernt.",
    "Das Training ist, falls du das meinst, abgesagt.",
    # The model's own punctuation, as the voice gets it.
    "Got it—cancelled!",
    "Done—training cancelled!",
    "Klar—abgesagt!",
    "Klar –abgesagt!",
    "Okay, „Training“ abgesagt.",
    "Okay, *Training* abgesagt.",
    "Okay... abgesagt!",
    "Okay… abgesagt!",
    "Okay… Abgesagt!",
    "Super, Training um 18:30 abgesagt.",
    "Super, Training am 13. Januar um 18.30 Uhr abgesagt.",
    "Done, training at 6:30 pm cancelled.",
    # The time of an appointment is not a distance.
    "Ich habe den Termin in 30 Minuten entfernt.",
    "Ich habe den Termin in 30 Minuten mit Anna entfernt.",
    "Ich habe den Termin in 30 Minuten vom Kalender entfernt.",
    "Ich habe den Termin vom Kalender entfernt.",
    "Der Termin in 30 Minuten ist vom Kalender entfernt.",
    "Dein Termin ist seit zwei Minuten entfernt.",
    # What someone has is not what someone did.
    "Du hast recht, abgesagt!",
    "Du hast morgen einen freien Abend, Training abgesagt!",
    "You have a free evening, training cancelled!",
    # The dot of a date or an abbreviation ends no sentence.
    "Ich habe den Termin am 13. Januar entfernt.",
    "Ich habe das Training am 13. Januar gestrichen.",
    "Ich habe den Termin am 13. Januar um neun Uhr mit Anna und Tom gelöscht.",
    "Ich habe den Termin am 13. Januar mit Anna im Café an der Ecke gelöscht.",
    "Erledigt, Training am 13. Januar mit Anna im Café an der Ecke gelöscht.",
    "Ich habe den Termin am 13. gelöscht.",
    "Ich habe den Termin bei Dr. Meier gelöscht.",
    "Ich habe den Termin bei Dr. Meier entfernt.",
    "Ich habe das Training bei Prof. Dr. Meier am 13. Januar gestrichen.",
    "Okay, Training mit Hr. Meier abgesagt.",
    "Ich habe z. B. das Training abgesagt.",
    # Here the number does end one, which excuses nothing in the next.
    "Das kostet 13. Der Termin ist gelöscht.",
    "Das kostet nicht 13. Der Termin ist gelöscht.",
    "Ich habe das Training abgesagt am 13. Soll ich noch etwas tun?",
    "Okay. abgesagt!",
]
NO_CLAIMS = [
    "Ist das Training abgesagt?",
    "Wurde das Training abgesagt, oder findet es statt?",
    "Das Training ist abgesagt, oder?",
    "Soll der Termin abgesagt werden?",
    "Hast du den Termin abgesagt?",
    "Das Training ist nicht abgesagt.",
    "Der Termin ist noch nicht abgesagt.",
    "Ich habe das Training nicht abgesagt.",
    "Ich habe keinen Termin abgesagt.",
    "Ich habe nichts gelöscht.",
    "Kein Termin wurde abgesagt.",
    "Ich weiss nicht, ob der Termin abgesagt ist.",
    "Wenn der Termin abgesagt ist, hast du frei.",
    "Du hast das Training abgesagt.",
    "Ich habe gehört, dass du abgesagt hast.",
    "Hat deine Schwester abgesagt?",
    "Schade, dass dein Bruder abgesagt hat.",
    "Is the training cancelled?",
    "Did you mean the appointment you cancelled?",
    "The training is not cancelled.",
    "The training hasn't been cancelled.",
    "I haven't cancelled anything.",
    "I have not deleted the appointment.",
    "No appointment was cancelled.",
    "I don't know if it was cancelled.",
    "You cancelled the training.",
    "Cancelled flights are frustrating.",
    "Nenne mir den Termin, dann schaue ich nach.",
    "Er sagt, er habe den Termin abgesagt.",
    "Du hast den Termin abgesagt.",
    "Deine Schwester hat den Termin abgesagt.",
    "Kai hat die Erinnerung entfernt.",
    "Wurde der Termin gestrichen?",
    "Ich glaube nicht, dass der Termin abgesagt ist.",
    "Nein, nicht abgesagt.",
    "Super, abgesagt?",
    "Deine Schwester hat, soweit ich weiss, abgesagt.",
    "Du hast das Training, glaube ich, abgesagt.",
    "Anna hat angerufen, dann abgesagt.",
    "Ich habe mit Anna gesprochen, sie hat das Training abgesagt.",
    "Ich habe den Termin, den du genannt hast, nicht gelöscht.",
    "Ich habe den Termin nicht, wie gewünscht, gelöscht.",
    "Your sister has, as far as I know, cancelled.",
    "Anna has cancelled.",
    "Du hast den Termin am 13. Januar abgesagt.",
    "Deine Schwester hat bei Dr. Meier abgesagt.",
    "Ich habe den Termin bei Dr. Meier am 13. Januar nicht gelöscht.",
    "Dein Termin ist am 13. Der Bahnhof ist 500 Meter entfernt.",
    "She's cancelled her trip.",
    "Your sister cancelled.",
    "The appointment your sister cancelled was on Monday.",
]
# Everyday facts with the same words. Unlike news of a cancellation, they cannot be mistaken for
# something Pebbo did to an appointment, an entry or a reminder.
EVERYDAY = [
    "Der Bahnhof ist etwa 500 Meter entfernt.",
    "Der Bahnhof liegt 500 Meter entfernt.",
    "Der Mond ist im Schnitt 384.400 Kilometer von der Erde entfernt.",
    "Bern und Zürich sind gut 120 km voneinander entfernt.",
    "Ich habe nachgesehen, der Bahnhof ist 500 Meter entfernt.",
    "Ich habe einen Laden gefunden, nur 500 Meter entfernt.",
    "Dein Termin ist noch zwei Wochen entfernt.",
    "Die Praxis für deinen Termin ist zehn Minuten entfernt.",
    "Die Kerne sind schon entfernt.",
    "Der Fleck wurde mit Essig entfernt.",
    "Das Wohnzimmer ist frisch gestrichen.",
    "Die Wand wurde weiss gestrichen.",
    "Ich habe gehört, das Wohnzimmer ist frisch gestrichen.",
    "Zwei Teelöffel Zucker, gestrichen.",
    "Zwei Teelöffel gestrichen.",
    "Das Feuer ist gelöscht.",
    "Der Waldbrand wurde nach drei Tagen gelöscht.",
    "Mit Wasser ist der Durst schnell gelöscht.",
    "Die Kerze ist gelöscht.",
    "Dein Termin ist nur einen Tag entfernt.",
    "Ich habe nachgesehen, der Bahnhof liegt 500 Meter von hier entfernt.",
    "Dein Zahnarzttermin ist zehn Minuten zu Fuss entfernt.",
    "Dein Termin ist zehn Minuten mit dem Velo entfernt.",
    "Dein Termin ist in Bern, zwanzig Minuten entfernt.",
    "That is far removed from the truth.",
    "The event was far removed from everyday life.",
    "The seeds are removed first.",
    "The stain was removed with vinegar.",
    "The two forces are cancelled out.",
    "There is a deleted scene at the end.",
]


def spoken(answer: str) -> str:
    """What the voice says of an answer that arrives letter by letter, cut as Pipecat cuts it."""

    async def scene() -> str:
        speech, aggregator = HonestSpeech(), FirstClauseAggregator(language="de")
        pieces = [piece.text async for piece in aggregator.aggregate(answer)]
        if rest := await aggregator.flush():
            pieces.append(rest.text)
        return " ".join(filter(None, map(speech.speak, pieces)))

    return asyncio.run(scene())


@pytest.mark.parametrize("claim", CLAIMS)
def test_the_models_own_confirmation_of_a_cancellation_is_dropped(claim: str) -> None:
    speech = HonestSpeech()
    # An action that did run confirms only itself.
    speech.allow_claims(True)
    assert not speech.filter(claim) and not speech.speak(claim)
    # The gate that replaces a dropped answer sees it the same way.
    assert speech.drops_all(claim)
    # The chat shows nothing of it. The voice may have begun the sentence, but never says the claim.
    assert not honest_answer(claim, [])
    assert not re.search(
        r"abgesagt|storniert|gelöscht|gestrichen|entfernt|cancell?ed|deleted|removed|called off",
        spoken(claim),
        re.I,
    )


@pytest.mark.parametrize("sentence", NO_CLAIMS)
def test_questions_and_denials_about_a_cancellation_are_said(sentence: str) -> None:
    speech = HonestSpeech()
    assert speech.filter(sentence) == speech.speak(sentence) == sentence
    assert not speech.drops_all(sentence)
    assert honest_answer(sentence, []) == sentence


@pytest.mark.parametrize("sentence", EVERYDAY)
def test_everyday_sentences_with_the_same_words_are_said(sentence: str) -> None:
    speech = HonestSpeech()
    assert speech.filter(sentence) == speech.speak(sentence) == sentence
    assert not speech.drops_all(sentence)
    assert honest_answer(sentence, []) == spoken(sentence) == sentence


def test_the_voice_says_what_goes_on_after_a_date_unless_it_is_a_claim() -> None:
    for sentence in (
        "Du hast den Termin am 13. Januar abgesagt.",
        "Ich habe den Termin bei Dr. Meier am 13. Januar nicht gelöscht.",
        "Dein Termin ist am 13. Januar um neun. Bis dann!",
    ):
        assert spoken(sentence) == sentence
    assert (
        spoken("Ich habe den Termin am 13. Januar entfernt. Bis dann!")
        == "Ich habe den Termin am 13. Bis dann!"
    )


@pytest.mark.parametrize("claim", ["Gemerkt!", "Notiert!", "Erledigt."])
@pytest.mark.parametrize(
    "before", ["Dein Geburtstag ist am 13.", "Du hast Hausnummer 12.", "Das Essen ist um 18.30."]
)
def test_a_number_before_it_does_not_hide_that_nothing_was_done(before: str, claim: str) -> None:
    assert claim not in honest_answer(f"{before} {claim}", [])
    assert claim not in spoken(f"{before} {claim}")
    # After an action that ran, it is true.
    speech = HonestSpeech()
    speech.allow_claims(True)
    assert speech.filter(f"{before} {claim}")


def test_a_claim_in_two_halves_and_a_reminder_registered_before_the_turn() -> None:
    speech = HonestSpeech()
    assert speech.speak("Das Training ist,")
    assert not speech.speak("wie gewünscht, abgesagt.")
    assert speech.speak("Alles klar für dich —")
    assert not speech.speak("Training abgesagt!")
    reminder = "Das Konzert ist abgesagt: Karten zurückgeben."
    speech.allow(reminder)
    speech.allow("Termin gelöscht: Nicht vergessen, morgen um 09:00.")
    speech.allow_claims(False)
    assert speech.speak(reminder) == reminder
    assert not speech.speak("Termin gelöscht: Nicht vergessen, morgen um 09:00.")


@pytest.mark.parametrize(
    ("day", "status"),
    [
        ("0001-01-01", 400),
        ("0001-01-02", 200),
        ("0002-02-13", 200),
        ("9998-12-31", 200),
        ("9999-12-30", 400),
        ("9999-12-31", 400),
    ],
)
def test_a_day_at_the_edge_of_the_calendar(store: Store, day: str, status: int) -> None:
    calendar_book(store).add_event(None, "Putztag", NOW.replace(hour=0), all_day=True, rrule="FREQ=WEEKLY")
    client = local_client(create_app(store=store))
    route = "/api/control/calendar/events"
    answer = client.get(route, params={"day": day})
    assert answer.status_code == status
    if status == 400:
        assert answer.json()["detail"] == "Dieses Datum kann ich nicht anzeigen."


def test_control_centre_can_select_one_of_two_identical_later_events(store: Store) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    later = NOW + timedelta(days=20)
    first = book.add_event(person.id, "Training", later)
    second = book.add_event(person.id, "Training", later)
    client = local_client(create_app(store=store))
    route = "/api/control/calendar/events"
    assert not client.get(route).json()
    rows = client.get(route, params={"day": later.date().isoformat()}).json()
    assert [row["event_id"] for row in rows] == [first.id, second.id]
    chosen = f"{route}/{second.id}?version={rows[1]['version']}"
    assert client.delete(chosen).status_code == 204
    assert book.events() == [first]
    replacement = book.add_event(None, "Training", later)
    assert replacement.id == second.id
    assert client.delete(chosen).status_code == 409
    assert book.events() == [first, replacement]


def test_a_late_deletion_without_a_version_leaves_the_new_appointment(store: Store) -> None:
    """A page from before the versions sends the number alone, once more or late."""
    book = calendar_book(store)
    old = book.add_event(None, "Training", TOMORROW)
    client = local_client(create_app(store=store))
    route = f"/api/control/calendar/events/{old.id}"
    assert client.delete(route).status_code == 409
    assert book.events() == [old]
    assert client.delete(f"{route}?version={old.version}").status_code == 204
    replacement = book.add_event(None, "Zahnarzt", TOMORROW)
    assert replacement.id == old.id
    assert client.delete(route).status_code == 409
    assert client.delete(f"{route}?entire_series=true").status_code == 409
    assert book.events() == [replacement]
    assert book.delete_event(replacement.id, version=replacement.version)
    series = book.add_event(None, "Yoga", TOMORROW, rrule="FREQ=WEEKLY")
    assert series.id == old.id
    assert client.delete(route).status_code == 400
    assert client.delete(f"{route}?entire_series=true").status_code == 409
    assert book.events() == [series]


def test_control_centre_needs_an_explicit_whole_series_confirmation(store: Store) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    series = book.add_event(person.id, "Training", TOMORROW, rrule="FREQ=WEEKLY")
    client = local_client(create_app(store=store))
    route = f"/api/control/calendar/events/{series.id}?version={series.version}"
    assert client.delete(route).status_code == 400
    assert book.events() == [series]
    assert client.delete(f"{route}&entire_series=true").status_code == 204
    assert not book.events()
