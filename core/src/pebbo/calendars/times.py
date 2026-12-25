"""One interpretation of local appointment times for the tools and the control centre."""

from datetime import date, datetime, timedelta, tzinfo

from pebbo import clock
from pebbo.calendars.ics import day_window


def spoken_time(start: datetime) -> str:
    return start.strftime("%H:%M") + clock.spoken_side(start)


def spoken_day(day: date, reference: datetime | None = None) -> str:
    reference = reference or clock.now()
    days = (day - reference.date()).days
    if days in (0, 1, 2):
        return ("heute", "morgen", "übermorgen")[days]
    return f"am {clock.WEEKDAYS[day.weekday()]}, {day.day}. {clock.MONTHS[day.month - 1]}"


def spoken_when(start: datetime, reference: datetime, *, all_day: bool = False) -> str:
    """The day and time of an entry that was cancelled, with the year if it is another one."""
    when = spoken_day(start.date(), reference)
    if start.year != reference.year and (start.date() - reference.date()).days > 2:
        when += f" {start.year}"
    return when if all_day else f"{when} um {spoken_time(start)}"


def appointment_times(start: str, end: str | None, zone: tzinfo) -> tuple[datetime, datetime, bool]:
    """Return the local start, exclusive end and whether this is a whole day.

    An empty end counts as omitted.
    """
    if end is not None and not end.strip():
        end = None
    try:
        if len(start.strip()) == 10:
            try:
                day = date.fromisoformat(start.strip())
            except ValueError as error:
                raise ValueError("Das Datum stimmt nicht.") from error
            begins, finishes = day_window(day, zone)
            if end is not None and end.strip() != finishes.date().isoformat():
                raise ValueError("Für einen ganzen Tag ist das Ende der Beginn des nächsten Tages.")
            if finishes.timestamp() <= begins.timestamp():
                raise ValueError("Diesen Tag gibt es in dieser Zeitzone nicht.")
            return begins, finishes, True

        begins = clock.parse_instant(start, zone)
        if end is None:
            finishes = clock.after(begins, timedelta(hours=1))
        else:
            finishes = clock.parse_instant(end, zone)
            if finishes.timestamp() <= begins.timestamp():
                raise ValueError("Das Ende muss nach dem Beginn liegen.")
        return begins, finishes, False
    except (OverflowError, OSError) as error:
        raise ValueError("Datum oder Uhrzeit liegen ausserhalb des gültigen Bereichs.") from error
