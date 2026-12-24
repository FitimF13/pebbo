"""Tools for reminders that Pebbo says out loud when they are due."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from pebbo import clock
from pebbo.store import Reminder
from pebbo.tools.memory import similarity
from pebbo.tools.registry import (
    TOOL_CHANGED,
    VOICE_UNSURE,
    Tool,
    ToolContext,
    ToolRegistry,
    ToolResult,
    speaker,
    text_argument,
)

# How alike two reminder tasks must be to count as the same (0 to 1).
SAME_TASK = 0.75
# Two reminders for the same task closer than this are the same reminder said twice.
SAME_REMINDER_SECONDS = 10 * 60
_LEAD = re.compile(
    r"^\s*(?:(?:bitte\s+)?erinnere?\s+(?:mich|dich|[A-ZÄÖÜ][\wäöüß-]*)\s+(?:bitte\s+)?(?:daran,?\s*|an\s+|ans\s+)?"
    r"|denk\s+dran:?\s*|nicht\s+vergessen:?\s*)",
    re.IGNORECASE,
)


def reminder_task(text: str) -> str:
    """Keep only the task of a reminder, for example "Training" from "Erinnere mich ans Training"."""
    task = _LEAD.sub("", text.replace("ß", "ss")).strip().rstrip("!.")
    return task[:1].upper() + task[1:] if task else text.strip()


def spoken(timestamp: float) -> str:
    return clock.spoken_datetime(datetime.fromtimestamp(timestamp, clock.timezone()))


def due_moment(arguments: dict[str, Any]) -> datetime:
    """When a reminder is due: in a number of minutes from now, or at a local date and time.

    Relative times are short for the model to write and leave no room for arithmetic errors.
    """
    minutes = arguments.get("in_minutes")
    if minutes not in (None, ""):
        try:
            value = float(minutes)
        except (TypeError, ValueError) as error:
            raise ValueError("Die Anzahl Minuten ist keine Zahl.") from error
        if not 0 < value <= 366 * 24 * 60:
            raise ValueError("Erinnerungen gehen höchstens ein Jahr im Voraus.")
        return clock.now() + timedelta(minutes=value)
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
    same = next(
        (
            r
            for r in store.reminders(person.id)
            if abs(r.due_at - moment.timestamp()) <= SAME_REMINDER_SECONDS
            and similarity(r.text, task) >= SAME_TASK
        ),
        None,
    )
    if same is not None:
        return ToolResult(f"Die Erinnerung habe ich schon: {spoken(same.due_at)}.", outcome="known")
    store.add_reminder(person.id, task, moment.timestamp())
    return ToolResult(
        f"Ich erinnere dich {clock.spoken_datetime(moment)}: {task}.",
        outcome="planned",
        data={"text": task, "due": moment.isoformat()},
    )


def _prepare_cancellation(context: ToolContext) -> None:
    # The action agent kept what it saw before deciding. Direct registry calls start here.
    if context.pending_reminders is None and not context.unsure:
        context.pending_reminders = context.store.reminders(speaker(context).id)


# A fragment made up only of these words does not name a task. Never remove them from
# a longer phrase: "milk and bread" must still match as a whole.
_UNSPECIFIC = {
    "der", "die", "das", "den", "dem", "des", "ein", "eine", "einen", "einer", "mein", "meine", "diese",
    "dieser", "es", "sie", "an", "am", "in", "im", "um", "auf", "mit", "von", "für", "und", "oder",
    "bitte", "erinnerung", "erinnerungen", "a", "the", "my", "this", "that", "one", "it", "them",
    "to", "at", "on", "of", "for", "with", "and", "or", "please", "reminder", "reminders",
}  # fmt: skip


async def cancel_reminder(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    if context.unsure:
        return ToolResult(VOICE_UNSURE, ok=False, outcome="denied")
    if getattr(context.state, "by_phone", False) and not context.origin.startswith("phone:"):
        return ToolResult(ok=False, outcome="revoked")
    person = speaker(context)
    what = arguments.get("what")
    clarify = "Welche Erinnerung meinst du? Nenne bitte die Aufgabe, den Tag und die Uhrzeit."
    if not isinstance(what, str) or not set(re.findall(r"[^\W_]+", what.casefold())) - _UNSPECIFIC:
        return ToolResult(clarify, ok=False, outcome="empty")
    if arguments.keys() - {"what", "day", "time"}:
        return ToolResult(clarify, ok=False, outcome="invalid")
    phrase = re.escape(" ".join(what.casefold().split()))
    pattern = re.compile(rf"(?<!\w){phrase}(?!\w)")
    zone = clock.timezone()

    def matches(reminder: Reminder) -> bool:
        # Require the entire phrase, never just a shared word or part of a word.
        if reminder.person_id != person.id or not pattern.search(reminder.text.casefold()):
            return False
        due = datetime.fromtimestamp(reminder.due_at, zone)
        return ("day" not in arguments or arguments["day"] == due.date().isoformat()) and (
            "time" not in arguments or arguments["time"] == due.strftime("%H:%M")
        )

    pending = context.pending_reminders
    if pending is None:
        return ToolResult(TOOL_CHANGED, ok=False, outcome="changed")
    found = [r for r in pending if matches(r)]
    if not found:
        return ToolResult("Diese Erinnerung habe ich nicht gefunden.", ok=False, outcome="missing")
    if len(found) > 1:
        return ToolResult(clarify, ok=False, outcome="ambiguous")
    if context.still_stands is not None and (stopped := context.still_stands()) is not None:
        return stopped
    selected = found[0]
    if not context.store.cancel_selected_reminder(
        selected, matches, origin=context.origin, pairing=context.pairing
    ):
        return ToolResult(TOOL_CHANGED, ok=False, outcome="changed")
    return ToolResult(
        f"Erinnerung gelöscht: {selected.text}.", outcome="deleted", data={"text": selected.text}
    )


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
                        "description": "Für eine Uhrzeit oder einen Tag: lokal im Format JJJJ-MM-TTTHH:MM",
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
            description=(
                "Sagt eine eigene offene Erinnerung auf ausdrücklichen Wunsch ab. Nur die genannten "
                "Angaben übernehmen, auch Tag und Uhrzeit, nie selbst eine Erinnerung auswählen."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "what": {"type": "string", "description": "Genannte Aufgabe, sonst leer"},
                    "day": {"type": "string", "description": "Genannter Tag, lokal als JJJJ-MM-TT"},
                    "time": {"type": "string", "description": "Genannte Uhrzeit, lokal als HH:MM"},
                },
                "required": ["what"],
                "additionalProperties": False,
            },
            consent=True,
            prepare=_prepare_cancellation,
            run=cancel_reminder,
        )
    )
