"""Tools for reminders that Pebbo says out loud when they are due."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from decimal import Decimal
from math import isnan
from typing import Any

from pebbo import clock
from pebbo.calendars.times import spoken_when
from pebbo.delivery import delivery_for
from pebbo.store import Reminder
from pebbo.tools.memory import similarity
from pebbo.tools.registry import (
    TOOL_CHANGED,
    VOICE_UNSURE,
    Tool,
    ToolContext,
    ToolRegistry,
    ToolResult,
    flag,
    speaker,
    text_argument,
)
from pebbo.voice.honesty import REMINDER_DELETED

ONLY_IN_A_LIST = "Diese Erinnerung kannst du nur in der App oder im Kontrollzentrum absagen."
# How alike two reminder tasks must be to count as the same (0 to 1).
SAME_TASK = 0.75
# Two reminders for the same task closer than this are the same reminder said twice.
SAME_REMINDER_SECONDS = 10 * 60
_MAX_DELAY_MESSAGE = "Erinnerungen gehen höchstens ein Jahr im Voraus."
_INVALID_MINUTES_MESSAGE = "Die Anzahl Minuten ist keine Zahl."
# The task itself can contain "urgent". Require the person to mark the request,
# independently of the model, before overriding quiet hours.
_URGENT = re.compile(
    r"""^
    (?:(?:(?:hey|hallo|hi|hello|grüss\s+dich)[\s,]+)?pebbo[\s,!:.-]+)?
    (?:(?:bitte|please)[\s,!:.-]+)?
    (?:
        (?:kannst|könntest|koenntest|würdest|wuerdest)\s+du\s+(?:bitte\s+)?
        |(?:can|could|would)\s+you\s+(?:please\s+)?
    )?
    (?:
        dringend[\s,:!.-]++(?:bitte\s+)?(?:erinnere?\s+mich|[^!?]*\berinnern)
        |(?:erinnere?\s+)?mich\s+(?:bitte\s+)?(?:äusserst\s+)?dringend
        |(?:(?:setze?|stelle?|mache?|erstelle?|lege?|trage?|richte?|speichere?|notiere?|plane?|gib
            |ich\s+(?:brauche?|möchte|will|hätte\s+gerne?))\s+)?
            (?:mir\s+)?(?:bitte\s+)?(?:mir\s+)?
            (?:(?:eine\s+)?dringende|dringend\s+eine)\s+erinnerung
        |urgent(?:ly)?[\s,:!.-]+(?:please\s+)?remind\s+me
        |remind\s+me\s+(?:please\s+)?urgently
        |(?:(?:set(?:\s+up)?|create|make|add|schedule|save|give|i\s+(?:need|want|would\s+like)|i['’]d\s+like)
            \s+)?(?:me\s+)?(?:please\s+)?(?:an\s+)?urgent\s+reminder
    )\b""",
    re.VERBOSE,
)
# A denial or a correction, also one after the request. If in doubt it has no priority, and the tool says so.
_NO_PRIORITY = re.compile(
    r"\b(?:nicht (?:(?:als |so |besonders )?dringend|(?:in|während) der ruhezeit)|"
    r"nicht (?:\w+ ){0,6}erinnern|keine dringende erinnerung|ohne (?:vorrang|priorität)|"
    r"not (?:(?:as |that |very )?urgent|(?:in|during) quiet hours)|no (?:priority|rush)|nein|"
    r"(?:doch|lieber|nur|just|rather|actually|make it) (?:(?:eine|an?) )?(?:normale?|regular|ordinary)|"
    r"no,? (?:don['’]?t|do not|wait|normal|regular))\b"
    r"|[,.;!?–-]\s*(?:no|nee|nö)\b|\b(?:don['’]?t|do not|doch nicht)\W*$",
)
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
    return clock.spoken_datetime(moment) + clock.spoken_side(moment)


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
    if context.unsure:
        return ToolResult(VOICE_UNSURE, ok=False, outcome="denied")
    if getattr(context.state, "by_phone", False) and not context.origin.startswith("phone:"):
        return ToolResult(ok=False, outcome="revoked")
    person = speaker(context)
    if context.voice_epoch is not None and context.voice_epoch != person.voice_epoch:
        return ToolResult(ok=False, outcome="revoked")
    try:
        moment = due_moment(arguments)
    except ValueError as error:
        return ToolResult(f"Die Erinnerung konnte ich nicht planen. {error}", ok=False, outcome="invalid")
    task = reminder_task(text_argument(arguments, "text"))
    if not task:
        return ToolResult(ok=False, outcome="empty")
    due_at = moment.timestamp()

    def matches(reminder: Reminder) -> bool:
        return (
            abs(reminder.due_at - due_at) <= SAME_REMINDER_SECONDS
            and similarity(reminder.text, task) >= SAME_TASK
            and not clock.different_occurrences(
                moment, datetime.fromtimestamp(reminder.due_at, moment.tzinfo)
            )
        )

    words = " ".join(context.utterance.casefold().split())
    marked = flag(arguments, "urgent")
    requested = marked and bool(_URGENT.match(words)) and not _NO_PRIORITY.search(words)
    try:
        reminder, known, urgent = delivery_for(context.store).book.plan(
            person,
            task,
            due_at,
            origin=context.origin,
            pairing=context.pairing,
            urgent=requested,
            matches=matches,
        )
    except LookupError:
        return ToolResult(ok=False, outcome="revoked")
    if known:
        existing = datetime.fromtimestamp(reminder.due_at, moment.tzinfo)
        answer = f"Die Erinnerung habe ich schon: {_spoken_due(existing)}."
        if urgent:
            answer = f"Schon als dringend eingetragen für {_spoken_due(existing)}: {reminder.text}."
        elif marked:
            answer += " Sie bleibt ohne Vorrang in der Ruhezeit."
        return ToolResult(answer, outcome="known")
    priority = ""
    if urgent:
        priority = " Als dringend eingetragen, auch für die Ruhezeit."
    elif marked:  # The model's answer may take it for urgent.
        priority = " Sie ist ohne Vorrang in der Ruhezeit."
    return ToolResult(
        f"Ich erinnere dich {_spoken_due(moment)}: {reminder.text}.{priority}",
        outcome="planned",
        data={"text": task, "due": moment.isoformat()},
    )


def _prepare_cancellation(context: ToolContext) -> None:
    # A conversation bound them before it waited for anything. Direct registry calls start here.
    if context.reminders is None and not context.unsure:
        context.reminders = context.store.pending_reminders(speaker(context))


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
    seen = context.reminders
    if seen is None or seen.person.id != person.id:
        # Run without the registry, so nothing says which reminder was meant by these words.
        return ToolResult(ONLY_IN_A_LIST, ok=False, outcome="changed")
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

    found = [r for r in seen.reminders if matches(r)]
    if not found:
        return ToolResult("Diese Erinnerung habe ich nicht gefunden.", ok=False, outcome="missing")
    if len(found) > 1:
        return ToolResult(clarify, ok=False, outcome="ambiguous")
    if context.still_stands is not None and (stopped := context.still_stands()) is not None:
        return stopped
    selected = found[0]
    try:
        cancelled = context.store.cancel_selected_reminder(
            seen, selected, matches, origin=context.origin, pairing=context.pairing
        )
    except LookupError:
        return ToolResult(ok=False, outcome="revoked")
    if not cancelled:
        return ToolResult(TOOL_CHANGED, ok=False, outcome="changed")
    # The day and time let the person notice if it was not the one they meant.
    when = spoken_when(datetime.fromtimestamp(selected.due_at, zone), clock.now())
    return ToolResult(
        f"{REMINDER_DELETED} {selected.text}, {when}.", outcome="deleted", data={"text": selected.text}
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
                        "description": "Für ein Datum mit Uhrzeit: lokal im Format JJJJ-MM-TTTHH:MM",
                    },
                    "urgent": {
                        "type": "boolean",
                        "description": (
                            "Nur bei ausdrücklichem Vorrang wie 'Erinnere mich dringend' oder "
                            "'Urgent, remind me'. Darf auch in der Ruhezeit gesprochen werden."
                        ),
                    },
                },
                "required": ["text"],
            },
            run=set_reminder,
            revocable="undoable",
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
            not_approvable=ONLY_IN_A_LIST,
            run=cancel_reminder,
        )
    )
