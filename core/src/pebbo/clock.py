"""Local time in German, as Pebbo speaks it."""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo

WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
MONTHS = (
    "Januar", "Februar", "März", "April", "Mai", "Juni",
    "Juli", "August", "September", "Oktober", "November", "Dezember",
)  # fmt: skip
MAX_REMINDER_AHEAD = timedelta(days=366)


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
    if local.astimezone(UTC).astimezone(zone) != local:
        raise ValueError("Diese Uhrzeit gibt es an diesem Tag nicht. Bitte wähle eine andere.")
    if is_repeated_time(local):
        raise ValueError(
            "Diese Uhrzeit gibt es zweimal. Bitte gib den UTC-Versatz an oder wähle eine andere."
        )
    return local


def is_repeated_time(local: datetime) -> bool:
    """The second occurrence of a repeated wall time is later on the UTC timeline."""
    return local.replace(fold=1).timestamp() > local.replace(fold=0).timestamp()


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
    """Parse a reminder time the model gives as local ISO 8601 and check it is plausible."""
    reference = reference or now()
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError as error:
        raise ValueError("Die Zeit muss im Format JJJJ-MM-TTTHH:MM angegeben werden.") from error
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=reference.tzinfo)
    if moment <= reference:
        raise ValueError("Dieser Zeitpunkt liegt in der Vergangenheit.")
    if moment - reference > MAX_REMINDER_AHEAD:
        raise ValueError("Erinnerungen gehen höchstens ein Jahr im Voraus.")
    return moment


def parse_clock_time(value: str) -> tuple[int, int]:
    """Read a time of day such as "07:30", "7 Uhr" or "2026-11-22T07:30" as ``(hour, minute)``."""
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
