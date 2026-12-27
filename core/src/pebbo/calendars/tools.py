"""Tools for appointments in Pebbo's local calendar."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from pebbo import clock
from pebbo.calendars.ics import day_window
from pebbo.calendars.storage import CalendarBook, CalendarEvent, Occurrence, calendar_book, spoken_occurrence
from pebbo.calendars.times import appointment_times, spoken_day, spoken_time, spoken_when
from pebbo.languages import Phrase, capitalised, listed, reason
from pebbo.store import Person, Store
from pebbo.tools.memory import similarity
from pebbo.tools.registry import Tool, ToolContext, ToolRegistry, ToolResult, speaker, text_argument
from pebbo.voice.honesty import APPOINTMENT_DELETED

ONLY_IN_CONTROL_CENTRE = Phrase(
    "Diesen Termin kannst du nur im Kontrollzentrum löschen.",
    "You can delete that appointment only in the control centre.",
)
NO_SUCH_DAY = Phrase("Den Tag habe ich nicht verstanden.", "I did not understand which day.")
_RELATIVE_DAYS = {
    "heute": 0, "today": 0, "morgen": 1, "tomorrow": 1, "übermorgen": 2, "uebermorgen": 2,
    "day after tomorrow": 2, "the day after tomorrow": 2,
}  # fmt: skip


def parse_day(value: str, reference: datetime | None = None) -> date:
    """A day from "heute", "morgen", "übermorgen", a weekday name or ``JJJJ-MM-TT``, also in English."""
    reference = reference or clock.now()
    word = value.strip().lower()
    if word in _RELATIVE_DAYS or not word:
        return reference.date() + timedelta(days=_RELATIVE_DAYS.get(word, 0))
    for index, names in enumerate(zip(clock.WEEKDAYS, clock.WEEKDAYS_EN, strict=True)):
        if word.startswith(tuple(name.lower() for name in names)):
            ahead = (index - reference.weekday()) % 7
            return reference.date() + timedelta(days=ahead)
    try:
        return date.fromisoformat(word[:10])
    except ValueError as error:
        raise ValueError(NO_SUCH_DAY) from error


def whole_day(value: str, reference: datetime | None = None) -> date:
    """Like :func:`parse_day`, for whatever changes something: the value is a day name or date as a whole.

    "Monday, not Tuesday" is none. Listing also accepts prefixes and defaults to today.
    """
    word = value.strip().lower()
    day = parse_day(word, reference)
    names = (clock.WEEKDAYS[day.weekday()].lower(), clock.WEEKDAYS_EN[day.weekday()].lower())
    if word not in (*_RELATIVE_DAYS, day.isoformat(), *names):
        raise ValueError(NO_SUCH_DAY)
    return day


def day_occurrences(store: Store, person: Person, day: date) -> list[Occurrence]:
    """The person's and the household's appointments on a day."""
    start, end = day_window(day, clock.timezone())
    return calendar_book(store).occurrences(start, end, (person.id, None))


def spoken_list(items: list[Occurrence]) -> Phrase:
    return listed([spoken_occurrence(item) for item in items])


def appointments_sentence(items: list[Occurrence], day_text: str) -> Phrase:
    day = capitalised(day_text)
    if not items:
        return Phrase("{day} hast du keine Termine.", "{day} you have no appointments.").fill(day=day)
    count = (
        Phrase("einen Termin", "one appointment")
        if len(items) == 1
        else Phrase("{count} Termine", "{count} appointments").fill(count=len(items))
    )
    return Phrase("{day} hast du {count}: {items}.", "{day} you have {count}: {items}.").fill(
        day=day, count=count, items=spoken_list(items)
    )


async def add_event(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    person = speaker(context)
    title = text_argument(arguments, "title")
    if not title:
        return ToolResult(ok=False, outcome="empty")
    reference = clock.now()
    try:
        start_text, end_text = arguments.get("start"), arguments.get("end")
        if not isinstance(start_text, str) or (end_text is not None and not isinstance(end_text, str)):
            raise ValueError(
                Phrase("Bitte gib Datum und Uhrzeit als Text an.", "Please give the date and time as text.")
            )
        start, end, all_day = appointment_times(start_text, end_text, reference.tzinfo or clock.timezone())
    except ValueError as error:
        say = Phrase("Den Termin konnte ich nicht eintragen. ", "I could not add that appointment. ")
        return ToolResult(say + reason(error), ok=False, outcome="invalid")
    if start.date() < reference.date():
        past = Phrase("Dieser Tag liegt in der Vergangenheit.", "That day is in the past.")
        return ToolResult(past, ok=False, outcome="invalid")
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
            repeated = not all_day and clock.is_repeated_time(existing)
            when = Phrase(" um ", " at ") + spoken_time(existing) if repeated else ""
            say = Phrase("Den Termin{when} habe ich schon.", "I already have that appointment{when}.")
            return ToolResult(say.fill(when=when), outcome="known")
    try:
        book.add_event(
            owner,
            title,
            start,
            end,
            all_day=all_day,
            asker=person,
            origin=context.origin,
            pairing=context.pairing,
        )
    except LookupError:
        return ToolResult(ok=False, outcome="revoked")
    when = spoken_day(start.date(), reference)
    if not all_day:
        when += Phrase(" um ", " at ") + spoken_time(start)
    whose = Phrase(" für alle", " for everyone") if household else ""
    return ToolResult(
        Phrase("Eingetragen{whose}: {title}, {when}.", "Added{whose}: {title}, {when}.").fill(
            whose=whose, title=title, when=when
        ),
        outcome="added",
        data={"title": title, "start": start.isoformat()},
    )


async def list_events(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    person = speaker(context)
    reference = clock.now()
    try:
        day = parse_day(text_argument(arguments, "day"), reference)
    except ValueError as error:
        return ToolResult(reason(error), ok=False, outcome="invalid")
    items = day_occurrences(context.store, person, day)
    return ToolResult(appointments_sentence(items, spoken_day(day, reference)), outcome="listed")


def _cancel_day(value: str, reference: datetime) -> date:
    day = whole_day(value, reference)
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
            Phrase(
                "Bitte nenne den genauen Titel und einen Tag ab heute, bei Bedarf auch die Startzeit.",
                "Please say the exact title and a day from today on, and the start time if needed.",
            ),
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
            Phrase(
                "Ich kann die Termine nicht sicher prüfen. Bitte wähle den Tag im Kontrollzentrum aus.",
                "I cannot check the appointments reliably. Please choose the day in the control centre.",
            ),
            ok=False,
            outcome="incomplete",
        )
    if context.still_stands is not None and (stopped := context.still_stands()) is not None:
        return stopped
    if not matches:
        return ToolResult(
            Phrase(
                "Ich finde keinen passenden Termin. Bitte prüfe Titel und Tag.",
                "I cannot find a matching appointment. Please check the title and the day.",
            ),
            ok=False,
            outcome="missing",
        )
    if len(matches) > 1:
        return ToolResult(
            Phrase(
                "Mehrere Termine passen. Nenne bitte Tag, Startzeit und ob der Termin für alle ist. "
                "Bei gleichen Einträgen wähle ihn im Kontrollzentrum aus.",
                "Several appointments match. Please say the day, the start time and whether it is for "
                "everyone. If two entries are the same, choose it in the control centre.",
            ),
            ok=False,
            outcome="ambiguous",
        )
    item = matches[0]
    if item.source_id is not None:
        return ToolResult(
            Phrase(
                "Dieser Termin kommt aus einem abonnierten Kalender. Den kann ich nur lesen.",
                "That appointment is from a subscribed calendar. I can only read that one.",
            ),
            ok=False,
            outcome="read-only",
        )
    if item.rrule:
        return ToolResult(
            Phrase(
                "Einzelne Termine einer Serie kann ich nicht löschen.",
                "I cannot delete single appointments of a series.",
            ),
            ok=False,
            outcome="recurring",
        )
    if item.begun(reference):
        begun = Phrase("Dieser Termin hat schon begonnen.", "That appointment has already begun.")
        return ToolResult(begun, ok=False, outcome="invalid")
    try:
        deleted = calendar_book(context.store).cancel_event(
            seen, item, origin=context.origin, pairing=context.pairing
        )
    except LookupError:
        return ToolResult(ok=False, outcome="revoked")
    if not deleted:
        return ToolResult(
            Phrase(
                "Ich konnte diesen Termin nicht löschen. Bitte prüfe ihn noch einmal.",
                "I could not delete that appointment. Please check it again.",
            ),
            ok=False,
            outcome="changed",
        )
    # The day and time let the person notice if it was not the one they meant.
    start = datetime.fromtimestamp(item.starts_at, reference.tzinfo)
    when = spoken_when(start, reference, all_day=item.all_day)
    return ToolResult(
        APPOINTMENT_DELETED + f" {item.title}, " + when + ".", outcome="deleted", data={"title": item.title}
    )


def register_calendar_tools(registry: ToolRegistry) -> None:
    registry.register(
        Tool(
            name="add_event",
            description=Phrase(
                "Trägt einen Termin in Pebbos Kalender ein, wenn die Person einen Termin eintragen möchte "
                "oder einen festen Termin nennt, den Pebbo sich merken soll. Für eine Erinnerung zu einer "
                "Zeit ist set_reminder da.",
                "Adds an appointment to Pebbo's calendar when the person wants to add one or names a fixed "
                "appointment Pebbo should remember. For a reminder at a time there is set_reminder.",
            ),
            parameters={
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": Phrase(
                            "Worum es geht, z. B. 'Zahnarzt'", "What it is about, e.g. 'Dentist'"
                        ),
                    },
                    "start": {
                        "type": "string",
                        "description": Phrase(
                            "Beginn lokal als JJJJ-MM-TTTHH:MM, für ganztägig nur JJJJ-MM-TT. Mit "
                            "UTC-Versatz wie +01:00 nur, wenn es die Uhrzeit bei der Zeitumstellung "
                            "zweimal gibt",
                            "Local start as YYYY-MM-DDTHH:MM, for a whole day only YYYY-MM-DD. With a UTC "
                            "offset such as +01:00 only if the time happens twice when the clocks change",
                        ),
                    },
                    "end": {
                        "type": "string",
                        "description": Phrase(
                            "Ende als JJJJ-MM-TTTHH:MM, sonst weglassen",
                            "End as YYYY-MM-DDTHH:MM, else leave out",
                        ),
                    },
                    "household": {
                        "type": "boolean",
                        "description": Phrase(
                            "true, wenn der Termin für den ganzen Haushalt gilt",
                            "true if the appointment is for the whole household",
                        ),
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
            description=Phrase(
                "Sagt die Termine der Person an einem Tag, wenn sie nach ihren Terminen fragt, z. B. 'Was "
                "habe ich morgen?'.",
                "Says the person's appointments on a day when they ask about them, e.g. 'What do I have "
                "tomorrow?'.",
            ),
            parameters={
                "type": "object",
                "properties": {
                    "day": {
                        "type": "string",
                        "description": Phrase(
                            "'heute', 'morgen', ein Wochentag oder JJJJ-MM-TT",
                            "'today', 'tomorrow', a day of the week or YYYY-MM-DD",
                        ),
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
            description=Phrase(
                "Löscht einen einzelnen Termin aus Pebbos Kalender. Alle genannten Angaben übernehmen. "
                "Fehlende Angaben weglassen, nie raten. Bei einer Uhrzeit ohne Tag nach dem Tag fragen.",
                "Deletes a single appointment from Pebbo's calendar. Pass on every detail that was given. "
                "Leave out missing details, never guess. For a time without a day, ask for the day.",
            ),
            parameters={
                "type": "object",
                "properties": {
                    "what": {
                        "type": "string",
                        "description": Phrase("Genauer Titel des Termins", "Exact title of the appointment"),
                    },
                    "day": {
                        "type": "string",
                        "description": Phrase(
                            "heute, morgen, Wochentag oder JJJJ-MM-TT",
                            "today, tomorrow, a day of the week or YYYY-MM-DD",
                        ),
                    },
                    "time": {
                        "type": "string",
                        "description": Phrase(
                            "Lokale Startzeit HH:MM, nur mit Tag", "Local start time HH:MM, only with a day"
                        ),
                    },
                    "household": {
                        "type": "boolean",
                        "description": Phrase(
                            "true für alle, false für mich", "true for everyone, false for me"
                        ),
                    },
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
