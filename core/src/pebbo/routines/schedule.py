"""Local calendar dates select routine triggers. Instants order the resulting starts."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from pebbo.routines.model import CLOCK_TRIGGERS
from pebbo.routines.storage import Routine
from pebbo.routines.sun import location, sun_times

CATCH_UP = timedelta(minutes=10)


def fold_label(moment: datetime) -> str:
    """Distinguish a repeated minute when saying its local time."""
    if moment.replace(fold=0).utcoffset() == moment.replace(fold=1).utcoffset():
        return ""
    return " nach der Zeitumstellung" if moment.fold else " vor der Zeitumstellung"


@dataclass(frozen=True)
class Occurrence:
    moment: datetime
    # The planned time it stands for, which the scheduler reserves. A repeated minute has two
    # occurrences with the same planned time, so only one of them starts the routine.
    start: str
    # Minutes already missed when the clocks jumped forward.
    missed: timedelta = timedelta()


def _wall_times(routine: Routine, day: date, zone: tzinfo) -> Iterator[Occurrence]:
    first = datetime.combine(day, time.fromisoformat(routine.trigger["at"]), zone)
    second = first.replace(fold=1)
    start = f"{day.isoformat()} {routine.trigger['at']}"
    # With the same tzinfo Python compares wall times, ignoring fold. In a gap the two
    # hypothetical instants occur in reverse order, and neither is a real start.
    if first.timestamp() <= second.timestamp():
        yield Occurrence(first, start)
        if first.timestamp() < second.timestamp():
            yield Occurrence(second, start)
        return
    if routine.needs_owner or any(action["type"] != "say" for action in routine.actions):
        return
    # Only a simple announcement may catch up at the first real minute, within the
    # original budget. Do not assume the jump lasts a whole hour.
    minute = first + timedelta(minutes=1)
    while minute - first < CATCH_UP and minute.date() == day:
        if datetime.fromtimestamp(minute.timestamp(), zone) == minute:
            yield Occurrence(minute, start, minute - first)
            return
        minute += timedelta(minutes=1)


def _on_day(routine: Routine, day: date, zone: tzinfo) -> Iterator[Occurrence]:
    trigger = routine.trigger
    weekdays = trigger.get("weekdays")
    if trigger["type"] == "time":
        if not weekdays or day.weekday() in weekdays:
            yield from _wall_times(routine, day, zone)
        return
    if trigger["type"] not in ("sunrise", "sunset"):
        return
    place = location()
    if place is None:
        return
    minutes = int(trigger.get("offset_minutes", 0))
    # Offsets are at most twelve hours. A neighbouring day's event can fire today.
    for distance in (-1, 0, 1):
        sunrise, sunset = sun_times(day + timedelta(days=distance), *place, zone)
        event = sunrise if trigger["type"] == "sunrise" else sunset
        if event is None or (weekdays and event.weekday() not in weekdays):
            continue
        moment = event.astimezone(UTC) + timedelta(minutes=minutes)
        moment = moment.astimezone(zone).replace(second=0, microsecond=0)
        if moment.date() == day:
            yield Occurrence(moment, f"{event.date().isoformat()} {trigger['type']} {minutes:+d}")


def scheduled_today(routine: Routine, reference: datetime) -> datetime | None:
    """The day's scheduled time, even for a paused routine or a time already past."""
    if reference.tzinfo is None:
        return None
    return next((item.moment for item in _on_day(routine, reference.date(), reference.tzinfo)), None)


def next_occurrence(routine: Routine, now: datetime, *, days_ahead: int = 0) -> datetime | None:
    """When the clock next starts the routine, from now on. Only looks, reserves nothing."""
    found = occurrence(routine, now, days_ahead=days_ahead)
    return found.moment if found is not None else None


def occurrence(
    routine: Routine,
    now: datetime,
    *,
    previous: datetime | None = None,
    days_ahead: int = 0,
) -> Occurrence | None:
    """Preview from now, or find a start in (previous, now] for a scheduler pass.

    A planned time that was reserved is left out, so a repeated minute is offered a second time
    only while its first went unused. The scheduler still has to reserve what it finds here.
    """
    zone = now.tzinfo
    if zone is None or routine.trigger["type"] not in CLOCK_TRIGGERS:
        return None
    stamp = now.timestamp()
    day = now.date()
    through = day + timedelta(days=days_ahead)
    after = previous.timestamp() if previous is not None else None
    if after is not None:
        earliest = max(after, stamp - CATCH_UP.total_seconds())
        day = datetime.fromtimestamp(earliest, zone).date()
    while day <= through:
        for item in _on_day(routine, day, zone):
            due = item.moment.timestamp()
            if due <= routine.changed_at or item.start == routine.reserved_start:
                continue
            if after is None:
                if due < stamp:
                    continue
            elif not after < due <= stamp or stamp - due >= (CATCH_UP - item.missed).total_seconds():
                continue
            return item
        day += timedelta(days=1)
    return None
