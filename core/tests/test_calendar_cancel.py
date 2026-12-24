"""Cancellation through the built-in registry, with a fixed local clock."""

import asyncio
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from pebbo import clock
from pebbo.calendars.storage import CalendarEvent, CancellationCandidates, calendar_book
from pebbo.store import Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.registry import ToolContext, ToolResult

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


@pytest.mark.parametrize("day", ["morgen", "tomorrow", "Mittwoch", "Wednesday"])
def test_clarify_with_local_time_then_calendar(store: Store, day: str) -> None:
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

    def change_first(seen: CancellationCandidates, selected: CalendarEvent) -> bool:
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
            assert store.add_person("Lou", "adult").id == person.id
        expected.extend(book.events())
        return execute(seen, selected)

    monkeypatch.setattr(book, "cancel_event", change_first)
    result = cancel(store, person, day="morgen")
    assert not result.ok and result.outcome == "changed" and not result.data
    assert book.events() == expected


def test_permission_withdrawn_after_selection(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    person = store.add_person("Kai", "adult")
    book = calendar_book(store)
    event = book.add_event(None, "Training", TOMORROW)
    context = ToolContext(store, person, allowed=lambda: True)
    select = book.cancellation_candidates

    def revoke(person_id: int, title: str) -> CancellationCandidates | None:
        seen = select(person_id, title)
        context.allowed = lambda: False
        return seen

    monkeypatch.setattr(book, "cancellation_candidates", revoke)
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
