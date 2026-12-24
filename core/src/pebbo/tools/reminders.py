"""Tools for reminders that Pebbo says out loud when they are due."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from decimal import Decimal
from math import isnan
from typing import Any

from pebbo import clock
from pebbo.tools.memory import overlap, similarity
from pebbo.tools.registry import Tool, ToolContext, ToolRegistry, ToolResult, speaker, text_argument

# How alike two reminder tasks must be to count as the same (0 to 1).
SAME_TASK = 0.75
# Two reminders for the same task closer than this are the same reminder said twice.
SAME_REMINDER_SECONDS = 10 * 60
_MAX_DELAY_MESSAGE = "Erinnerungen gehen höchstens ein Jahr im Voraus."
_INVALID_MINUTES_MESSAGE = "Die Anzahl Minuten ist keine Zahl."
_LEAD = re.compile(
    r"^\s*(?:(?:bitte\s+)?erinnere?\s+(?:mich|dich|[A-ZÄÖÜ][\wäöüß-]*)\s+(?:bitte\s+)?(?:daran,?\s*|an\s+|ans\s+)?"
    r"|denk\s+dran:?\s*|nicht\s+vergessen:?\s*)",
    re.IGNORECASE,
)


def reminder_task(text: str) -> str:
    """Keep only the task of a reminder, for example "Training" from "Erinnere mich ans Training"."""
    task = _LEAD.sub("", text.replace("ß", "ss")).strip().rstrip("!.")
    return task[:1].upper() + task[1:] if task else text.strip()


def _spoken_due(moment: datetime) -> str:
    wording = clock.spoken_datetime(moment)
    if clock.is_repeated_time(moment):
        side = "nach" if moment.fold else "vor"
        return f"{wording} {side} der Zeitumstellung"
    return wording


def _different_occurrences(first: datetime, second: datetime) -> bool:
    return first.fold != second.fold and clock.is_repeated_time(first) and clock.is_repeated_time(second)


def due_moment(arguments: dict[str, Any]) -> datetime:
    """When a reminder is due: in a number of minutes from now, or at a local date and time.

    Relative times are short for the model to write and leave no room for arithmetic errors.
    They are real elapsed time, also when the clocks change in between.
    """
    minutes = arguments.get("in_minutes")
    if minutes not in (None, ""):
        try:
            value = float(minutes)
        except OverflowError as error:
            raise ValueError(_MAX_DELAY_MESSAGE) from error
        except (TypeError, ValueError) as error:
            raise ValueError(_INVALID_MINUTES_MESSAGE) from error
        if isinstance(minutes, bool) or isnan(value):
            raise ValueError(_INVALID_MINUTES_MESSAGE)
        limit = clock.MAX_REMINDER_AHEAD // timedelta(minutes=1)
        # Only at the limit can float rounding hide that a decimal string exceeds it.
        if value == limit and isinstance(minutes, str) and Decimal(minutes) > limit:
            raise ValueError(_MAX_DELAY_MESSAGE)
        if 0 < value <= limit:
            elapsed = timedelta(minutes=value)
            if elapsed:
                return clock.after(clock.now(), elapsed)
        raise ValueError(_MAX_DELAY_MESSAGE)
    return clock.parse_due(text_argument(arguments, "due"))


async def set_reminder(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    person = speaker(context)
    try:
        moment = due_moment(arguments)
    except ValueError as error:
        return ToolResult(f"Die Erinnerung konnte ich nicht planen. {error}", ok=False, outcome="invalid")
    task = reminder_task(text_argument(arguments, "text"))
    if not task:
        return ToolResult(ok=False, outcome="empty")
    store = context.store
    due_at = moment.timestamp()
    same = next(
        (
            r
            for r in store.reminders(person.id)
            if abs(r.due_at - due_at) <= SAME_REMINDER_SECONDS
            and similarity(r.text, task) >= SAME_TASK
            and not _different_occurrences(moment, datetime.fromtimestamp(r.due_at, moment.tzinfo))
        ),
        None,
    )
    if same is not None:
        existing = datetime.fromtimestamp(same.due_at, moment.tzinfo)
        return ToolResult(f"Die Erinnerung habe ich schon: {_spoken_due(existing)}.", outcome="known")
    try:
        store.add_reminder(person.id, task, due_at, epoch=person.voice_epoch)
    except LookupError:
        return ToolResult(ok=False, outcome="revoked")
    return ToolResult(
        f"Ich erinnere dich {_spoken_due(moment)}: {task}.",
        outcome="planned",
        data={"text": task, "due": moment.isoformat()},
    )


async def cancel_reminder(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    person = speaker(context)
    what = text_argument(arguments, "what")
    reminders = context.store.reminders(person.id)
    best = max(reminders, key=lambda r: (overlap(r.text, what), similarity(r.text, what)), default=None)
    if best is None or (overlap(best.text, what) == 0 and len(reminders) > 1):
        return ToolResult("Diese Erinnerung habe ich nicht gefunden.", ok=False, outcome="missing")
    try:
        if not context.store.cancel_reminder(best.id, for_person=person):
            return ToolResult(ok=False, outcome="changed")
    except LookupError:
        return ToolResult(ok=False, outcome="revoked")
    return ToolResult(f"Erinnerung gelöscht: {best.text}.", outcome="deleted", data={"text": best.text})


def register_reminder_tools(registry: ToolRegistry) -> None:
    registry.register(
        Tool(
            name="set_reminder",
            description=(
                "Plant eine Erinnerung, die Pebbo zur Zeit laut ansagt. Nur wenn die Person selbst "
                "erinnert werden möchte oder ein Angebot von Pebbo dazu annimmt, nie für Fragen. Ungenaue "
                "Zeiten: 'morgen früh' ist 07:30, 'mittags' 12:00, 'heute Abend' 19:00."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "Nur die Sache, z. B. 'Tee' oder 'Paket mitnehmen'",
                    },
                    "in_minutes": {
                        "type": "number",
                        "description": "Für 'in X Minuten/Stunden': Minuten ab jetzt. Sonst weglassen.",
                    },
                    "due": {
                        "type": "string",
                        "description": "Für ein Datum mit Uhrzeit: lokal im Format JJJJ-MM-TTTHH:MM",
                    },
                },
                "required": ["text"],
            },
            run=set_reminder,
        )
    )
    registry.register(
        Tool(
            name="cancel_reminder",
            description="Sagt eine offene Erinnerung der Person ab, wenn sie das möchte.",
            parameters={
                "type": "object",
                "properties": {"what": {"type": "string", "description": "Woran sie erinnern sollte"}},
                "required": ["what"],
            },
            run=cancel_reminder,
        )
    )
