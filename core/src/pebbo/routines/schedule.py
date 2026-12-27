"""Local calendar dates select routine triggers. Instants order the resulting starts."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from pebbo.clock import FOLD_LABELS
from pebbo.languages import Phrase
from pebbo.routines.model import CLOCK_TRIGGERS
from pebbo.routines.storage import Routine
from pebbo.routines.sun import location, sun_times

CATCH_UP = timedelta(minutes=10)
# How long before a backup a time must lie for the backup to know whether it started a routine:
# the catch-up time, and as much again, because a check reserves some time after it began and a
# backup notes its time after it copied the database.
BACKUP_KNOWS = 2 * CATCH_UP


def fold_label(moment: datetime) -> Phrase:
    """Distinguish a repeated minute when saying its local time."""
    if moment.replace(fold=0).utcoffset() == moment.replace(fold=1).utcoffset():
        return Phrase("", "")
    return FOLD_LABELS[moment.fold]


@dataclass(frozen=True)
class Occurrence:
    moment: datetime
    # The planned time it stands for, which the scheduler reserves. A repeated minute has two
    # occurrences with the same planned time, so only one of them starts the routine.
    start: str
    # Minutes already missed when the clocks jumped forward.
    missed: timedelta = timedelta()
    # For the second occurrence of a repeated minute: when the first one was.
    earlier: float | None = None


def _wall_times(routine: Routine, day: date, zone: tzinfo) -> Iterator[Occurrence]:
    first = datetime.combine(day, time.fromisoformat(routine.trigger["at"]), zone)
    second = first.replace(fold=1)
    start = f"{day.isoformat()} {routine.trigger['at']}"
    # With the same tzinfo Python compares wall times, ignoring fold. In a gap the two
    # hypothetical instants occur in reverse order, and neither is a real start.
    if first.timestamp() <= second.timestamp():
        yield Occurrence(first, start)
        if first.timestamp() < second.timestamp():
            yield Occurrence(second, start, earlier=first.timestamp())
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
        solar_day = day + timedelta(days=distance)
        sunrise, sunset = sun_times(solar_day, *place, zone)
        event = sunrise if trigger["type"] == "sunrise" else sunset
        if event is None or (weekdays and event.weekday() not in weekdays):
            continue
        moment = event.astimezone(UTC) + timedelta(minutes=minutes)
        moment = moment.astimezone(zone).replace(second=0, microsecond=0)
        if moment.date() == day:
            # Named by the sun's day, not by the date of the event. Near the polar circle a sunset
            # just after midnight and the next one just before it share a local date.
            yield Occurrence(moment, f"{solar_day.isoformat()} {trigger['type']} {minutes:+d}")


def next_occurrence(
    routine: Routine, now: datetime, *, backup_at: float | None, days_ahead: int = 0
) -> datetime | None:
    """When the clock next starts the routine, from now on. Only looks, reserves nothing.

    ``backup_at`` has no default, so that no preview differs from the scheduler by leaving it out.
    """
    found = occurrence(routine, now, days_ahead=days_ahead, backup_at=backup_at)
    return found.moment if found is not None else None


def _undecided(routine: Routine, item: Occurrence, backup_at: float | None) -> bool:
    """Whether nobody can tell if the first of two equal times started the routine.

    The backup would hold the reservation of a start made before it. The instance it was made of
    may still have started the routine afterwards: at a first time that came later, or in a late
    check of one that was not yet old enough for the backup to know. Once the routine is resumed
    in the copy, the copy starts it itself. For a first time in between nobody can tell, so the
    second one is left out. A routine the copy got after the backup is its own and is not affected.

    The upper end is the routine's last change and not the release of the copy: the copy never
    learns when the earlier instance was switched off, and both may run side by side for a while.

    The same holds, in any instance, for a first time from when starts were not reserved or were
    not handed on: see ``pebbo.routines.storage.forget_starts_in``.
    """
    if item.earlier is None:
        return False
    unknown = routine.starts_unknown_until
    if unknown is not None and item.earlier <= unknown:
        return True
    if backup_at is None or routine.created_at > backup_at:
        return False
    return backup_at - BACKUP_KNOWS.total_seconds() < item.earlier <= routine.changed_at


def occurrence(
    routine: Routine,
    now: datetime,
    *,
    backup_at: float | None,
    previous: datetime | None = None,
    days_ahead: int = 0,
) -> Occurrence | None:
    """Preview from now, or find a start in (previous, now] for a scheduler pass.

    A planned time that was reserved is left out, so a repeated minute is offered a second time
    only while its first went unused. The scheduler still has to reserve what it finds here.
    ``backup_at`` is when the backup was made that the database was restored from, if it was.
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
            if due <= routine.changed_at or item.start in routine.used_starts:
                continue
            if _undecided(routine, item, backup_at):
                continue
            if after is None:
                if due < stamp:
                    continue
            elif not after < due <= stamp or stamp - due >= (CATCH_UP - item.missed).total_seconds():
                continue
            return item
        day += timedelta(days=1)
    return None
