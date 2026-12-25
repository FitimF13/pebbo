"""Tools for appointments in Pebbo's local calendar."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from pebbo import clock
from pebbo.calendars.ics import day_window
from pebbo.calendars.storage import CalendarBook, CalendarEvent, Occurrence, calendar_book, spoken_occurrence
from pebbo.calendars.times import appointment_times, spoken_time
from pebbo.store import Person, Store
from pebbo.tools.memory import similarity
from pebbo.tools.registry import Tool, ToolContext, ToolRegistry, ToolResult, speaker, text_argument
from pebbo.voice.honesty import APPOINTMENT_DELETED

ONLY_IN_CONTROL_CENTRE = "Diesen Termin kannst du nur im Kontrollzentrum löschen."
_RELATIVE_DAYS = {"heute": 0, "today": 0, "morgen": 1, "tomorrow": 1, "übermorgen": 2, "uebermorgen": 2}


def parse_day(value: str, reference: datetime | None = None) -> date:
    """A day from "heute", "morgen", "übermorgen", a weekday name or ``JJJJ-MM-TT``."""
    reference = reference or clock.now()
    word = value.strip().lower()
    if word in _RELATIVE_DAYS or not word:
        return reference.date() + timedelta(days=_RELATIVE_DAYS.get(word, 0))
    for index, name in enumerate(clock.WEEKDAYS):
        if word.startswith(name.lower()):
            ahead = (index - reference.weekday()) % 7
            return reference.date() + timedelta(days=ahead)
    try:
        return date.fromisoformat(word[:10])
    except ValueError as error:
        raise ValueError("Den Tag habe ich nicht verstanden.") from error


def spoken_day(day: date, reference: datetime | None = None) -> str:
    reference = reference or clock.now()
    days = (day - reference.date()).days
    if days in (0, 1, 2):
        return ("heute", "morgen", "übermorgen")[days]
    return f"am {clock.WEEKDAYS[day.weekday()]}, {day.day}. {clock.MONTHS[day.month - 1]}"


def day_occurrences(store: Store, person: Person, day: date) -> list[Occurrence]:
    """The person's and the household's appointments on a day."""
    start, end = day_window(day, clock.timezone())
    return calendar_book(store).occurrences(start, end, (person.id, None))


def spoken_list(items: list[Occurrence]) -> str:
    texts = [spoken_occurrence(item) for item in items]
    return texts[0] if len(texts) == 1 else ", ".join(texts[:-1]) + " und " + texts[-1]


def appointments_sentence(items: list[Occurrence], day_text: str) -> str:
    if not items:
        return f"{day_text[:1].upper() + day_text[1:]} hast du keine Termine."
    count = "einen Termin" if len(items) == 1 else f"{len(items)} Termine"
    return f"{day_text[:1].upper() + day_text[1:]} hast du {count}: {spoken_list(items)}."


async def add_event(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    person = speaker(context)
    title = text_argument(arguments, "title")
    if not title:
        return ToolResult(ok=False, outcome="empty")
    reference = clock.now()
    try:
        start_text, end_text = arguments.get("start"), arguments.get("end")
        if not isinstance(start_text, str) or (end_text is not None and not isinstance(end_text, str)):
            raise ValueError("Bitte gib Datum und Uhrzeit als Text an.")
        start, end, all_day = appointment_times(start_text, end_text, reference.tzinfo or clock.timezone())
    except ValueError as error:
        return ToolResult(f"Den Termin konnte ich nicht eintragen. {error}", ok=False, outcome="invalid")
    if start.date() < reference.date():
        return ToolResult("Dieser Tag liegt in der Vergangenheit.", ok=False, outcome="invalid")
    household = arguments.get("household") is True
    book = calendar_book(context.store)
    owner = None if household else person.id
    instant = start.astimezone(UTC)
    margin = timedelta(minutes=30)
    for item in book.occurrences(instant - margin, instant + margin, (owner,)):
        existing = item.start.astimezone(start.tzinfo)
        if item.all_day != all_day or (all_day and existing.date() != start.date()):
            continue
        if clock.different_occurrences(existing, start):
            continue
        if similarity(item.title, title) >= 0.75:
            when = f" um {spoken_time(existing)}" if not all_day and clock.is_repeated_time(existing) else ""
            return ToolResult(f"Den Termin{when} habe ich schon.", outcome="known")
    book.add_event(owner, title, start, end, all_day=all_day)
    when = spoken_day(start.date(), reference) + ("" if all_day else f" um {spoken_time(start)}")
    whose = " für alle" if household else ""
    return ToolResult(
        f"Eingetragen{whose}: {title}, {when}.",
        outcome="added",
        data={"title": title, "start": start.isoformat()},
    )


async def list_events(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    person = speaker(context)
    reference = clock.now()
    try:
        day = parse_day(text_argument(arguments, "day"), reference)
    except ValueError as error:
        return ToolResult(str(error), ok=False, outcome="invalid")
    items = day_occurrences(context.store, person, day)
    return ToolResult(appointments_sentence(items, spoken_day(day, reference)), outcome="listed")


def _cancel_day(value: str, reference: datetime) -> date:
    """Require a whole day name or date. Listing also accepts prefixes and defaults to today."""
    word = value.strip().lower()
    english = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    if word in english:
        word = clock.WEEKDAYS[english.index(word)].lower()
    day = parse_day(word, reference)
    if word not in _RELATIVE_DAYS and word not in (day.isoformat(), clock.WEEKDAYS[day.weekday()].lower()):
        raise ValueError
    if day < reference.date():
        raise ValueError
    return day


def _prepare_cancellation(context: ToolContext) -> None:
    if context.calendar is None:
        context.calendar = calendar_book(context.store).view(speaker(context))


def _matching_events(
    events: tuple[CalendarEvent, ...], reference: datetime, day: date | None, at: time | None
) -> list[CalendarEvent]:
    if day is None:
        # No horizon can prove a series has no later occurrence. Ask for a date when one competes.
        return list(events)
    zone = reference.tzinfo or clock.timezone()
    now = reference.timestamp()
    matches = []
    for item in CalendarBook.expand(events, *day_window(day, zone), require_complete=True):
        # A series can fall into the hour the clocks leave out. The agenda shows the time it moves to.
        start = item.start.astimezone(UTC).astimezone(zone)
        begins = start.timestamp()
        ends = item.end.timestamp() if item.end is not None else begins
        if not item.event.rrule and item.event.ends_at is not None:
            # The end of a subscribed appointment is counted on the wall clock, which is an hour off if
            # the clocks change in between. The stored instant is exact.
            ends = item.event.ends_at
        if begins < ends <= now:
            continue  # A repetition of a series that is over. The view leaves out single ones.
        if at is not None:
            matching = start.date() == day and not item.all_day and start.time() == at
        else:
            # The day an appointment starts on. What runs now also counts on every day it still covers,
            # such as the night shift from yesterday for "today".
            matching = start.date() == day or begins < now < ends
        if matching:
            matches.append(item.event)
    return matches


async def delete_event(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    person = speaker(context)
    seen = context.calendar
    if seen is None or seen.person.id != person.id:
        # Run without the registry, so nothing says which entry was meant by these words.
        return ToolResult(ONLY_IN_CONTROL_CENTRE, ok=False, outcome="changed")
    reference = seen.reference
    what = arguments.get("what")
    household = arguments.get("household")
    try:
        if arguments.keys() - {"what", "day", "time", "household"}:
            raise ValueError
        if not isinstance(what, str) or not what.strip():
            raise ValueError
        if "household" in arguments and not isinstance(household, bool):
            raise ValueError
        if any(key in arguments and not isinstance(arguments[key], str) for key in ("day", "time")):
            raise ValueError
        day = _cancel_day(arguments["day"], reference) if "day" in arguments else None
        at = None
        if "time" in arguments:
            value = arguments["time"].strip()
            at = time.fromisoformat(value)
            if day is None or len(value) != 5 or value != at.isoformat(timespec="minutes"):
                raise ValueError
    except ValueError:
        return ToolResult(
            "Bitte nenne den genauen Titel und einen Tag ab heute, bei Bedarf auch die Startzeit.",
            ok=False,
            outcome="invalid",
        )

    events = tuple(
        event for event in seen.named(what) if household is None or (event.person_id is None) == household
    )
    try:
        matches = _matching_events(events, reference, day, at)
    except (ValueError, OverflowError):
        return ToolResult(
            "Ich kann die Termine nicht sicher prüfen. Bitte wähle den Tag im Kontrollzentrum aus.",
            ok=False,
            outcome="incomplete",
        )
    if context.still_stands is not None and (stopped := context.still_stands()) is not None:
        return stopped
    if not matches:
        return ToolResult(
            "Ich finde keinen passenden Termin. Bitte prüfe Titel und Tag.",
            ok=False,
            outcome="missing",
        )
    if len(matches) > 1:
        return ToolResult(
            "Mehrere Termine passen. Nenne bitte Tag, Startzeit und ob der Termin für alle ist. "
            "Bei gleichen Einträgen wähle ihn im Kontrollzentrum aus.",
            ok=False,
            outcome="ambiguous",
        )
    item = matches[0]
    if item.source_id is not None:
        return ToolResult(
            "Dieser Termin kommt aus einem abonnierten Kalender. Den kann ich nur lesen.",
            ok=False,
            outcome="read-only",
        )
    if item.rrule:
        return ToolResult(
            "Einzelne Termine einer Serie kann ich nicht löschen.", ok=False, outcome="recurring"
        )
    if item.begun(reference):
        return ToolResult("Dieser Termin hat schon begonnen.", ok=False, outcome="invalid")
    try:
        deleted = calendar_book(context.store).cancel_event(
            seen, item, origin=context.origin, pairing=context.pairing
        )
    except LookupError:
        return ToolResult(ok=False, outcome="revoked")
    if not deleted:
        return ToolResult(
            "Ich konnte diesen Termin nicht löschen. Bitte prüfe ihn noch einmal.",
            ok=False,
            outcome="changed",
        )
    # The day and time let the person notice if it was not the one they meant.
    start = datetime.fromtimestamp(item.starts_at, reference.tzinfo)
    when = spoken_day(start.date(), reference)
    if start.year != reference.year and (start.date() - reference.date()).days > 2:
        when += f" {start.year}"
    if not item.all_day:
        when += f" um {spoken_time(start)}"
    return ToolResult(
        f"{APPOINTMENT_DELETED} {item.title}, {when}.", outcome="deleted", data={"title": item.title}
    )


def register_calendar_tools(registry: ToolRegistry) -> None:
    registry.register(
        Tool(
            name="add_event",
            description=(
                "Trägt einen Termin in Pebbos Kalender ein, wenn die Person einen Termin eintragen möchte "
                "oder einen festen Termin nennt, den Pebbo sich merken soll. Für eine Erinnerung zu einer "
                "Zeit ist set_reminder da."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Worum es geht, z. B. 'Zahnarzt'"},
                    "start": {
                        "type": "string",
                        "description": (
                            "Beginn lokal als JJJJ-MM-TTTHH:MM, für ganztägig nur JJJJ-MM-TT. Mit "
                            "UTC-Versatz wie +01:00 nur, wenn es die Uhrzeit bei der Zeitumstellung "
                            "zweimal gibt"
                        ),
                    },
                    "end": {"type": "string", "description": "Ende als JJJJ-MM-TTTHH:MM, sonst weglassen"},
                    "household": {
                        "type": "boolean",
                        "description": "true, wenn der Termin für den ganzen Haushalt gilt",
                    },
                },
                "required": ["title", "start"],
            },
            run=add_event,
        )
    )
    registry.register(
        Tool(
            name="list_events",
            description=(
                "Sagt die Termine der Person an einem Tag, wenn sie nach ihren Terminen fragt, z. B. 'Was "
                "habe ich morgen?'."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "day": {
                        "type": "string",
                        "description": "'heute', 'morgen', ein Wochentag oder JJJJ-MM-TT",
                    }
                },
                "required": ["day"],
            },
            run=list_events,
        )
    )
    registry.register(
        Tool(
            name="delete_event",
            description=(
                "Löscht einen einzelnen Termin aus Pebbos Kalender. Alle genannten Angaben übernehmen. "
                "Fehlende Angaben weglassen, nie raten. Bei einer Uhrzeit ohne Tag nach dem Tag fragen."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "what": {"type": "string", "description": "Genauer Titel des Termins"},
                    "day": {"type": "string", "description": "heute, morgen, Wochentag oder JJJJ-MM-TT"},
                    "time": {"type": "string", "description": "Lokale Startzeit HH:MM, nur mit Tag"},
                    "household": {"type": "boolean", "description": "true für alle, false für mich"},
                },
                "additionalProperties": False,
                "required": ["what"],
            },
            consent=True,
            prepare=_prepare_cancellation,
            not_approvable=ONLY_IN_CONTROL_CENTRE,
            run=delete_event,
        )
    )
