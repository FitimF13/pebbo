"""Local time as Pebbo speaks it, in German and English."""

from __future__ import annotations

import os
import re
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from datetime import timezone as fixed_timezone
from zoneinfo import ZoneInfo

from pebbo.languages import Phrase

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
TOO_FAR_AHEAD = Phrase(
    "Erinnerungen gehen höchstens ein Jahr im Voraus.",
    "Reminders can be at most a year ahead.",
)
# Today, tomorrow and the day after.
RELATIVE_DAYS = (
    Phrase("heute", "today"),
    Phrase("morgen", "tomorrow"),
    Phrase("übermorgen", "the day after tomorrow"),
)
# Which of two equal times is meant when the clocks go back.
FOLD_LABELS = (
    Phrase(" vor der Zeitumstellung", " before the clocks change"),
    Phrase(" nach der Zeitumstellung", " after the clocks change"),
)
_ASK_FOR_ANOTHER_TIME = Phrase(
    "Nenn mir eine andere Uhrzeit oder sag, in wie vielen Stunden.",
    "Tell me another time, or say in how many hours.",
)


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
        raise ValueError(
            Phrase(
                "Bitte gib Datum und Uhrzeit als JJJJ-MM-TTTHH:MM an.",
                "Please give the date and time as YYYY-MM-DDTHH:MM.",
            )
        )
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as error:
        raise ValueError(
            Phrase("Datum oder Uhrzeit stimmen nicht.", "The date or the time is not right.")
        ) from error
    if moment.tzinfo is not None:
        return moment.astimezone(zone)
    local = moment.replace(tzinfo=zone)
    change = _fold_offset_change(local)
    if change > timedelta(0):
        raise ValueError(
            Phrase(
                "Diese Uhrzeit gibt es an diesem Tag nicht. Bitte wähle eine andere.",
                "That time does not exist on that day. Please choose another one.",
            )
        )
    if change < timedelta(0):
        raise ValueError(
            Phrase(
                "Diese Uhrzeit gibt es zweimal. Bitte gib den UTC-Versatz an oder wähle eine andere.",
                "That time happens twice. Please give the UTC offset or choose another one.",
            )
        )
    # A stored timestamp must be readable again, so the instant has to exist in UTC as well.
    return local.astimezone(UTC).astimezone(zone)


def after(moment: datetime, elapsed: timedelta) -> datetime:
    """The moment when this much time has really passed, in the same zone.

    Adding to a local time moves the hands of the clock instead. If the clocks change in
    between, the elapsed time differs by the change in offset.
    """
    return (moment.astimezone(UTC) + elapsed).astimezone(moment.tzinfo)


def spoken_date(day: date) -> Phrase:
    """A day with its weekday, for example "Freitag, 21. November" or "Friday, 21 November"."""
    return Phrase(
        f"{WEEKDAYS[day.weekday()]}, {day.day}. {MONTHS[day.month - 1]}",
        f"{WEEKDAYS_EN[day.weekday()]}, {day.day} {MONTHS_EN[day.month - 1]}",
    )


def spoken_weekday(day: int) -> Phrase:
    """A day of the week, counted from Monday as 0."""
    return Phrase(WEEKDAYS[day], WEEKDAYS_EN[day])


def spoken_datetime(moment: datetime, reference: datetime | None = None) -> Phrase:
    """Say a point in time naturally, for example "morgen um 07:30" or "Freitag, 21. November um 18:00"."""
    reference = reference or now()
    moment = moment.astimezone(reference.tzinfo)
    clock = moment.strftime("%H:%M")
    days = (moment.date() - reference.date()).days
    day = RELATIVE_DAYS[days] if days in (0, 1, 2) else spoken_date(moment.date())
    return Phrase("{day} um {clock}", "{day} at {clock}").fill(day=day, clock=clock)


def describe_now(reference: datetime | None = None) -> Phrase:
    reference = reference or now()
    return Phrase("{day} {year}, {clock} Uhr ({zone})", "{day} {year}, {clock} ({zone})").fill(
        day=spoken_date(reference.date()),
        year=reference.year,
        clock=reference.strftime("%H:%M"),
        zone=reference.tzinfo,
    )


def parse_due(value: str, reference: datetime | None = None) -> datetime:
    """Check that an absolute reminder time is ahead and return it in the reference zone."""
    reference = reference or now()
    moment = read_due(value, reference)
    # Times in the same zone are subtracted as the clock shows them, so one side is in UTC.
    ahead = moment - reference.astimezone(UTC)
    if ahead <= timedelta(0):
        raise ValueError(Phrase("Dieser Zeitpunkt liegt in der Vergangenheit.", "That time is in the past."))
    if ahead > MAX_REMINDER_AHEAD:
        raise ValueError(TOO_FAR_AHEAD)
    return moment.astimezone(reference.tzinfo)


def read_due(value: str, reference: datetime) -> datetime:
    """Read an ISO 8601 reminder date with an explicit clock time.

    A time with an offset names one instant and is taken as it is. Without one it is local time,
    which the clocks leave out or repeat when they change. Such a time is refused, not guessed.
    This may be the start of the minute in which a delay ends, even the current minute.
    """
    value = value.strip()
    # fromisoformat carries excess offset minutes and seconds into the next unit.
    offset = _NUMERIC_OFFSET.search(value)
    if offset and any(int(offset[part] or "0") >= 60 for part in ("minutes", "seconds")):
        raise ValueError(
            Phrase(
                "Der Zeitversatz hat ungültige Minuten oder Sekunden. ",
                "The time offset has invalid minutes or seconds. ",
            )
            + _ASK_FOR_ANOTHER_TIME
        )
    try:
        if "\0" in value:
            raise ValueError("NUL inside date or time")
        moment = datetime.fromisoformat(value)
    except (ValueError, OverflowError) as error:
        raise ValueError(
            Phrase(
                "Die Zeit muss im Format JJJJ-MM-TTTHH:MM angegeben werden.",
                "The time has to be given as YYYY-MM-DDTHH:MM.",
            )
        ) from error
    if moment.tzinfo is None:
        if moment.time() == time.min:
            _require_explicit_time(value)
        moment = _only_instant(moment.replace(tzinfo=reference.tzinfo))
    elif offset and offset["fraction"]:
        moment = _preserve_offset_fraction(moment, offset)
    return moment


def _require_explicit_time(value: str) -> None:
    # fromisoformat treats a bare date as midnight. The date parser recognises the same date forms.
    try:
        date.fromisoformat(value)
    except ValueError:
        return
    raise ValueError(
        Phrase(
            "Zu diesem Datum fehlt eine Uhrzeit. Nenn mir bitte die Uhrzeit.",
            "That date has no time. Please tell me the time.",
        )
    )


def _preserve_offset_fraction(moment: datetime, offset: re.Match[str]) -> datetime:
    fraction = offset["fraction"]
    if len(fraction.rstrip("0")) > 6:
        raise ValueError(
            Phrase(
                "Der Zeitversatz ist feiner als eine Mikrosekunde. ",
                "The time offset is finer than a microsecond. ",
            )
            + _ASK_FOR_ANOTHER_TIME
        )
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
    why = Phrase(
        "Diese Uhrzeit gibt es an diesem Tag nicht, weil die Uhr vorgestellt wird. ",
        "That time does not exist on that day, because the clocks go forward. ",
    )
    if change < timedelta(0):
        why = Phrase(
            "Diese Uhrzeit gibt es an diesem Tag zweimal, weil die Uhr zurückgestellt wird. ",
            "That time happens twice on that day, because the clocks go back. ",
        )
    raise ValueError(why + _ASK_FOR_ANOTHER_TIME)


def is_repeated_time(local: datetime) -> bool:
    """Whether this local clock reading occurs twice when the clocks go back."""
    return _fold_offset_change(local) < timedelta(0)


def different_occurrences(first: datetime, second: datetime) -> bool:
    """Whether two moments of one zone lie on opposite sides of a repeated clock reading."""
    return first.fold != second.fold and is_repeated_time(first) and is_repeated_time(second)


def spoken_side(moment: datetime) -> Phrase:
    """What to say after a repeated clock reading to tell which one is meant, otherwise nothing."""
    if not is_repeated_time(moment):
        return Phrase("", "")
    return FOLD_LABELS[moment.fold]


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
        raise ValueError(
            Phrase("Die Uhrzeit muss im Format HH:MM angegeben werden.", "The time has to be given as HH:MM.")
        )
    hour, minute = int(match.group(1)), int(match.group(2) or 0)
    if hour == 24 and minute == 0:
        hour = 0
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError(Phrase("Diese Uhrzeit gibt es nicht.", "There is no such time."))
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
