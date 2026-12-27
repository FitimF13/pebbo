"""Routines, appointments, reminders and quiet hours together, on both days the clocks change.

A home runs for three days in steps of real time, so each day has 23, 24 or 25 hours. What is
planned by the clock on the wall stays there and is never turned into a fixed number of hours.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from itertools import pairwise

import pytest
from test_delivery import HOUR, ZONE, Home
from test_routines import Lights, active_routine, registry_with_lights

from pebbo import clock
from pebbo.briefing import briefing_text
from pebbo.calendars.storage import calendar_book
from pebbo.languages import within
from pebbo.routines.engine import RoutineScheduler
from pebbo.tools import builtin_tools
from pebbo.tools.registry import ToolContext

pytestmark = pytest.mark.usefixtures("only_stand_in_models")
STEP = 10 * 60


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=ZONE)


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize(
    ("change", "hours"), [(date(2027, 3, 28), 23), (date(2027, 10, 31), 25)], ids=["spring", "autumn"]
)
def test_a_home_across_a_clock_change(
    monkeypatch: pytest.MonkeyPatch, change: date, hours: int, language: str
) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    days = [change + timedelta(days=offset) for offset in (-1, 0, 1)]
    home = Home(at=at(days[0], 0).timestamp())
    store, sara = home.store, home.sara
    store.language = language
    monkeypatch.setattr(clock, "now", lambda: datetime.fromtimestamp(home.clock(), clock.timezone()))
    lights = Lights()
    registry = registry_with_lights(lights)
    scheduler = RoutineScheduler(store, registry)
    off = [{"type": "tool", "tool": "lights_off", "arguments": {}}]
    active_routine(store, sara, name="Dawn", trigger={"type": "time", "at": "06:50"}, actions=off)
    for day in days:
        event = {"title": "Yoga", "start": f"{day.isoformat()}T09:00"}
        added = asyncio.run(builtin_tools().call("add_event", event, ToolContext(store, sara, None)))
        assert added.outcome == "added"
        # One is due in the last minutes of the quiet hours (22:00 to 07:00), one right after them.
        store.add_reminder(sara.id, "Early", at(day, 6, 40).timestamp())
        store.add_reminder(sara.id, "Late", at(day, 7, 10).timestamp())
    desk = home.desk()

    ran: list[datetime] = []
    quiet: dict[date, int] = dict.fromkeys(days, 0)
    said: list[tuple[datetime, str]] = []
    while (now := clock.now()).date() in quiet:
        before = len(lights.calls), len(home.said)
        asyncio.run(scheduler.tick(now))
        if len(lights.calls) > before[0]:
            ran.append(now)
        home.hear(desk, sara)
        home.run()
        said += [(now, text) for _desk, text in home.said[before[1] :]]
        quiet[now.date()] += home.delivery.book.settings(sara.id).quiet_at(now.timestamp())
        if (now.hour, now.minute) == (8, 0):
            text = within(briefing_text(store, sara, now), language)
            assert ("at 09:00" if language == "en" else "um 09:00") in text and "Yoga" in text
        home.clock.advance(STEP)

    # The routine: once each day at the same time on the wall, so not always 24 hours apart.
    assert [(run.date(), run.hour, run.minute) for run in ran] == [(day, 6, 50) for day in days]
    instants = [run.timestamp() for run in ran]
    assert [(later - earlier) / HOUR for earlier, later in pairwise(instants)] == [
        hours,
        24,
    ]
    # The night: seven hours of the morning and two of the evening, less or more what the change took.
    assert [quiet[day] * STEP / HOUR for day in days] == [9, 9 + hours - 24, 9]
    # Nothing is said at night. What was due then waits for the end of the quiet hours.
    assert said and all(7 <= moment.hour < 22 for moment, _text in said)
    assert sorted({moment.date() for moment, _text in said}) == days
    assert sum("Early" in text for _moment, text in said) == 3
    assert sum("Late" in text for _moment, text in said) == 3
    # The appointments: on their own dates, at nine by the clock on the wall.
    found = [calendar_book(store).occurrences(at(day, 0), at(day, 23, 59)) for day in days]
    assert [[one.start.astimezone(ZONE).hour for one in day] for day in found] == [[9]] * 3
