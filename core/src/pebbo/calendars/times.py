"""One interpretation of local appointment times for the tools and the control centre."""

from datetime import UTC, date, datetime, timedelta, tzinfo

from pebbo import clock
from pebbo.calendars.ics import day_window


def spoken_time(start: datetime) -> str:
    text = start.strftime("%H:%M")
    if clock.is_repeated_time(start):
        text += " nach der Zeitumstellung" if start.fold else " vor der Zeitumstellung"
    return text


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
            finishes = (begins.astimezone(UTC) + timedelta(hours=1)).astimezone(zone)
        else:
            finishes = clock.parse_instant(end, zone)
            if finishes.timestamp() <= begins.timestamp():
                raise ValueError("Das Ende muss nach dem Beginn liegen.")
        return begins, finishes, False
    except (OverflowError, OSError) as error:
        raise ValueError("Datum oder Uhrzeit liegen ausserhalb des gültigen Bereichs.") from error
