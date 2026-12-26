"""Local time in German, as Pebbo speaks it."""

from __future__ import annotations

import os
import re
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from datetime import timezone as fixed_timezone
from zoneinfo import ZoneInfo

WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
MONTHS = (
    "Januar", "Februar", "März", "April", "Mai", "Juni",
    "Juli", "August", "September", "Oktober", "November", "Dezember",
)  # fmt: skip
WEEKDAYS_EN = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS_EN = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)  # fmt: skip
MAX_REMINDER_AHEAD = timedelta(days=366)
_NUMERIC_OFFSET = re.compile(
    r"(?P<sign>[+-])[0-9]{2}(?::?(?P<minutes>[0-9]{2})(?::?(?P<seconds>[0-9]{2}))?)?"
    r"(?:[.,](?P<fraction>[0-9]+))?\Z"
)
_ASK_FOR_ANOTHER_TIME = "Nenn mir eine andere Uhrzeit oder sag, in wie vielen Stunden."


def timezone() -> ZoneInfo:
    return ZoneInfo(os.environ.get("PEBBO_TIMEZONE", "Europe/Zurich"))


def now() -> datetime:
    return datetime.now(timezone())


def parse_instant(value: str, zone: tzinfo) -> datetime:
    """An ISO date and time in the supplied zone, independent of any scheduling policy."""
    text = value.strip()
    # Require a clock and check offset minutes before fromisoformat can carry them into hours.
    if not re.fullmatch(
        r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:[.,]\d{1,6})?)?"
        r"(?:Z|[+-]\d\d(?::?[0-5]\d)?)?",
        text,
    ):
        raise ValueError("Bitte gib Datum und Uhrzeit als JJJJ-MM-TTTHH:MM an.")
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as error:
        raise ValueError("Datum oder Uhrzeit stimmen nicht.") from error
    if moment.tzinfo is not None:
        return moment.astimezone(zone)
    local = moment.replace(tzinfo=zone)
    change = _fold_offset_change(local)
    if change > timedelta(0):
        raise ValueError("Diese Uhrzeit gibt es an diesem Tag nicht. Bitte wähle eine andere.")
    if change < timedelta(0):
        raise ValueError(
            "Diese Uhrzeit gibt es zweimal. Bitte gib den UTC-Versatz an oder wähle eine andere."
        )
    # A stored timestamp must be readable again, so the instant has to exist in UTC as well.
    return local.astimezone(UTC).astimezone(zone)


def after(moment: datetime, elapsed: timedelta) -> datetime:
    """The moment when this much time has really passed, in the same zone.

    Adding to a local time moves the hands of the clock instead. If the clocks change in
    between, the elapsed time differs by the change in offset.
    """
    return (moment.astimezone(UTC) + elapsed).astimezone(moment.tzinfo)


def spoken_datetime(moment: datetime, reference: datetime | None = None) -> str:
    """Say a point in time naturally, for example "morgen um 07:30" or "Freitag, 21. November um 18:00"."""
    reference = reference or now()
    moment = moment.astimezone(reference.tzinfo)
    clock = moment.strftime("%H:%M")
    days = (moment.date() - reference.date()).days
    if days == 0:
        return f"heute um {clock}"
    if days == 1:
        return f"morgen um {clock}"
    if days == 2:
        return f"übermorgen um {clock}"
    return f"{WEEKDAYS[moment.weekday()]}, {moment.day}. {MONTHS[moment.month - 1]} um {clock}"


def describe_now(reference: datetime | None = None) -> str:
    reference = reference or now()
    return (
        f"{WEEKDAYS[reference.weekday()]}, {reference.day}. {MONTHS[reference.month - 1]} {reference.year}, "
        f"{reference.strftime('%H:%M')} Uhr ({reference.tzinfo})"
    )


def parse_due(value: str, reference: datetime | None = None) -> datetime:
    """Parse an ISO 8601 reminder date with an explicit clock time and check it is plausible.

    A time with an offset names one instant and is taken as it is. Without one it is local time,
    which the clocks leave out or repeat when they change. Such a time is refused, not guessed.
    The result is in the zone of the reference.
    """
    reference = reference or now()
    value = value.strip()
    # fromisoformat carries excess offset minutes and seconds into the next unit.
    offset = _NUMERIC_OFFSET.search(value)
    if offset and any(int(offset[part] or "0") >= 60 for part in ("minutes", "seconds")):
        raise ValueError(f"Der Zeitversatz hat ungültige Minuten oder Sekunden. {_ASK_FOR_ANOTHER_TIME}")
    try:
        if "\0" in value:
            raise ValueError("NUL inside date or time")
        moment = datetime.fromisoformat(value)
    except (ValueError, OverflowError) as error:
        raise ValueError("Die Zeit muss im Format JJJJ-MM-TTTHH:MM angegeben werden.") from error
    if moment.tzinfo is None:
        if moment.time() == time.min:
            _require_explicit_time(value)
        moment = _only_instant(moment.replace(tzinfo=reference.tzinfo))
    elif offset and offset["fraction"]:
        moment = _preserve_offset_fraction(moment, offset)
    # Times in the same zone are subtracted as the clock shows them, so one side is in UTC.
    ahead = moment - reference.astimezone(UTC)
    if ahead <= timedelta(0):
        raise ValueError("Dieser Zeitpunkt liegt in der Vergangenheit.")
    if ahead > MAX_REMINDER_AHEAD:
        raise ValueError("Erinnerungen gehen höchstens ein Jahr im Voraus.")
    return moment.astimezone(reference.tzinfo)


def _require_explicit_time(value: str) -> None:
    # fromisoformat treats a bare date as midnight. The date parser recognises the same date forms.
    try:
        date.fromisoformat(value)
    except ValueError:
        return
    raise ValueError("Zu diesem Datum fehlt eine Uhrzeit. Nenn mir bitte die Uhrzeit.")


def _preserve_offset_fraction(moment: datetime, offset: re.Match[str]) -> datetime:
    fraction = offset["fraction"]
    if len(fraction.rstrip("0")) > 6:
        raise ValueError(f"Der Zeitversatz ist feiner als eine Mikrosekunde. {_ASK_FOR_ANOTHER_TIME}")
    if moment.utcoffset():
        return moment
    # fromisoformat treats an offset with zero whole seconds as UTC, even with a fraction.
    elapsed = timedelta(microseconds=int(fraction[:6].ljust(6, "0")))
    return moment.replace(tzinfo=fixed_timezone(-elapsed if offset["sign"] == "-" else elapsed))


def _only_instant(local: datetime) -> datetime:
    """A local time that happens exactly once. Raises ``ValueError`` for any other."""
    change = _fold_offset_change(local)
    if not change:
        return local
    happens = (
        "nicht, weil die Uhr vorgestellt" if change > timedelta(0) else "zweimal, weil die Uhr zurückgestellt"
    )
    raise ValueError(f"Diese Uhrzeit gibt es an diesem Tag {happens} wird. {_ASK_FOR_ANOTHER_TIME}")


def is_repeated_time(local: datetime) -> bool:
    """Whether this local clock reading occurs twice when the clocks go back."""
    return _fold_offset_change(local) < timedelta(0)


def different_occurrences(first: datetime, second: datetime) -> bool:
    """Whether two moments of one zone lie on opposite sides of a repeated clock reading."""
    return first.fold != second.fold and is_repeated_time(first) and is_repeated_time(second)


def spoken_side(moment: datetime) -> str:
    """What to say after a repeated clock reading to tell which one is meant, otherwise nothing."""
    if not is_repeated_time(moment):
        return ""
    return " nach der Zeitumstellung" if moment.fold else " vor der Zeitumstellung"


def _fold_offset_change(local: datetime) -> timedelta:
    # PEP 495 gives both offsets in a gap or a fold. Else the offsets are equal.
    first, second = (local.replace(fold=fold).utcoffset() or timedelta(0) for fold in (0, 1))
    return second - first


def parse_clock_time(value: str) -> tuple[int, int]:
    """Read a time of day such as "07:30", "7 Uhr" or "2026-11-22T07:30" as ``(hour, minute)``.

    For the quiet hours in the settings, whose format is HH:MM. It takes the first digits it finds,
    so what a person or a model says goes through ``pebbo.routines.model.parse_time_of_day``.
    """
    text = value.strip()
    if "T" in text:
        text = text.split("T", 1)[1]
    match = re.search(r"(\d{1,2})(?:[:.h](\d{2}))?", text)
    if not match:
        raise ValueError("Die Uhrzeit muss im Format HH:MM angegeben werden.")
    hour, minute = int(match.group(1)), int(match.group(2) or 0)
    if hour == 24 and minute == 0:
        hour = 0
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError("Diese Uhrzeit gibt es nicht.")
    return hour, minute


def quiet_hours() -> tuple[time, time]:
    """The household's quiet hours from ``PEBBO_QUIET_HOURS`` ("22:00-07:00" by default)."""
    value = os.environ.get("PEBBO_QUIET_HOURS", "22:00-07:00")
    start, _, end = value.partition("-")
    try:
        return time(*parse_clock_time(start)), time(*parse_clock_time(end))
    except ValueError:
        return time(22, 0), time(7, 0)


def in_window(moment: datetime, start: time, end: time) -> bool:
    """Whether a local time lies in a daily window, which may run past midnight."""
    current = moment.timetz().replace(tzinfo=None, second=0, microsecond=0)
    if start <= end:
        return start <= current < end
    return current >= start or current < end


def in_quiet_hours(moment: datetime | None = None) -> bool:
    start, end = quiet_hours()
    return in_window(moment or now(), start, end)
