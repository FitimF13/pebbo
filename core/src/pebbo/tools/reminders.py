"""Tools for reminders that Pebbo says out loud when they are due."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from math import isnan
from typing import Any

from pebbo import clock
from pebbo.calendars.times import spoken_when
from pebbo.delivery import delivery_for
from pebbo.languages import Phrase, reason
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
from pebbo.voice.refusals import accepts_reminder

ONLY_IN_A_LIST = Phrase(
    "Diese Erinnerung kannst du nur in der App oder im Kontrollzentrum absagen.",
    "You can cancel that reminder only in the app or in the control centre.",
)
# How alike two reminder tasks must be to count as the same (0 to 1).
SAME_TASK = 0.75
# Two reminders for the same task closer than this are the same reminder said twice.
SAME_REMINDER_SECONDS = 10 * 60
_MAX_DELAY_MESSAGE = clock.TOO_FAR_AHEAD
_INVALID_MINUTES_MESSAGE = Phrase(
    "Die Anzahl Minuten ist keine Zahl.", "The number of minutes is not a number."
)
_TWO_TIMES_MESSAGE = Phrase(
    "Ich habe zwei verschiedene Zeiten verstanden. Sag mir bitte noch einmal, wann.",
    "I understood two different times. Please tell me again when.",
)
_CLARIFY = Phrase(
    "Welche Erinnerung meinst du? Nenne bitte die Aufgabe, den Tag und die Uhrzeit.",
    "Which reminder do you mean? Please say the task, the day and the time.",
)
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


def _spoken_due(moment: datetime) -> Phrase:
    return clock.spoken_datetime(moment) + clock.spoken_side(moment)


def due_moment(arguments: dict[str, Any]) -> datetime:
    """When a reminder is due: in a number of minutes from now, or at a local date and time.

    Relative times are short for the model to write and leave no room for arithmetic errors.
    They are real elapsed time, also when the clocks change in between.
    If both are given, they have to mean the same moment.
    """
    minutes, due = arguments.get("in_minutes"), text_argument(arguments, "due")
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
                reference = clock.now()
                moment = clock.after(reference, elapsed)
                if due and not _means(due, moment, reference):
                    raise ValueError(_TWO_TIMES_MESSAGE)
                return moment
        raise ValueError(_MAX_DELAY_MESSAGE)
    return clock.parse_due(due)


def _means(due: str, moment: datetime, reference: datetime) -> bool:
    """Compare just the digits given, on the same side of any clock change."""
    try:
        stated = clock.parse_due(due, reference)
    except ValueError:
        return False
    # Leave the offset out when counting digits. An explicit :00 counts as seconds too.
    time = re.search(r"[Tt ]\d\d:?\d\d(?::?(\d\d)(?:[.,](\d+))?)?", due)
    if time is None:
        return False
    precision = timedelta(minutes=1)
    if time[1]:
        digits = min(6, len(time[2] or ""))
        precision = timedelta(microseconds=10 ** (6 - digits))
    return timedelta(0) <= moment.astimezone(UTC) - stated.astimezone(UTC) < precision


async def set_reminder(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    if context.unsure:
        return ToolResult(VOICE_UNSURE, ok=False, outcome="denied")
    if getattr(context.state, "by_phone", False) and not context.origin.startswith("phone:"):
        return ToolResult(ok=False, outcome="revoked")
    person = speaker(context)
    if context.voice_epoch is not None and context.voice_epoch != person.voice_epoch:
        return ToolResult(ok=False, outcome="revoked")
    if not accepts_reminder(context.previous_reply, context.utterance):
        return ToolResult(
            Phrase("Soll ich dich erinnern?", "Shall I remind you?"), ok=False, outcome="unclear"
        )
    try:
        moment = due_moment(arguments)
    except ValueError as error:
        say = Phrase("Die Erinnerung konnte ich nicht planen. ", "I could not set that reminder. ")
        return ToolResult(say + reason(error), ok=False, outcome="invalid")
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
        answer = Phrase("Die Erinnerung habe ich schon: {when}.", "I already have that reminder: {when}.")
        if urgent:
            answer = Phrase(
                "Schon als dringend eingetragen für {when}: {text}.",
                "Already marked as urgent for {when}: {text}.",
            )
        elif marked:
            answer += Phrase(
                " Sie bleibt ohne Vorrang in der Ruhezeit.", " It still has no priority in quiet hours."
            )
        answer = answer.fill(when=_spoken_due(existing), text=reminder.text)
        return ToolResult(answer, outcome="known")
    priority = ""
    if urgent:
        priority = Phrase(
            " Als dringend eingetragen, auch für die Ruhezeit.", " Marked as urgent, also for quiet hours."
        )
    elif marked:  # The model's answer may take it for urgent.
        priority = Phrase(" Sie ist ohne Vorrang in der Ruhezeit.", " It has no priority in quiet hours.")
    return ToolResult(
        Phrase(
            "Ich erinnere dich {when}: {text}.{priority}", "I will remind you {when}: {text}.{priority}"
        ).fill(when=_spoken_due(moment), text=reminder.text, priority=priority),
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
    if not isinstance(what, str) or not set(re.findall(r"[^\W_]+", what.casefold())) - _UNSPECIFIC:
        return ToolResult(_CLARIFY, ok=False, outcome="empty")
    if arguments.keys() - {"what", "day", "time"}:
        return ToolResult(_CLARIFY, ok=False, outcome="invalid")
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
        say = Phrase("Diese Erinnerung habe ich nicht gefunden.", "I did not find that reminder.")
        return ToolResult(say, ok=False, outcome="missing")
    if len(found) > 1:
        return ToolResult(_CLARIFY, ok=False, outcome="ambiguous")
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
        REMINDER_DELETED + f" {selected.text}, " + when + ".",
        outcome="deleted",
        data={"text": selected.text},
    )


def register_reminder_tools(registry: ToolRegistry) -> None:
    registry.register(
        Tool(
            name="set_reminder",
            description=Phrase(
                "Plant eine Erinnerung, die Pebbo zur Zeit laut ansagt. Nur wenn die Person selbst "
                "erinnert werden möchte oder ein Angebot von Pebbo dazu annimmt, nie für Fragen. Ungenaue "
                "Zeiten: 'morgen früh' ist 07:30, 'mittags' 12:00, 'heute Abend' 19:00.",
                "Sets a reminder that Pebbo says out loud at its time. Only when the person wants to be "
                "reminded or accepts an offer of Pebbo's to do so, never for questions. Vague times: "
                "'tomorrow morning' is 07:30, 'at noon' 12:00, 'this evening' or 'tonight' 19:00. "
                "'Half seven' is half past seven, 'quarter to seven' is 06:45 or 18:45.",
            ),
            parameters={
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": Phrase(
                            "Nur die Sache, z. B. 'Tee' oder 'Paket mitnehmen'",
                            "Only the task, e.g. 'Tea' or 'Take the parcel'",
                        ),
                    },
                    "in_minutes": {
                        "type": "number",
                        "description": Phrase(
                            "Für 'in X Minuten/Stunden': Minuten ab jetzt. Sonst weglassen.",
                            "For 'in X minutes/hours': minutes from now. Otherwise leave out.",
                        ),
                    },
                    "due": {
                        "type": "string",
                        "description": Phrase(
                            "Für ein Datum mit Uhrzeit: lokal im Format JJJJ-MM-TTTHH:MM",
                            "For a date with a time: local, as YYYY-MM-DDTHH:MM",
                        ),
                    },
                    "urgent": {
                        "type": "boolean",
                        "description": Phrase(
                            "Nur bei ausdrücklichem Vorrang wie 'Erinnere mich dringend' oder "
                            "'Urgent, remind me'. Darf auch in der Ruhezeit gesprochen werden.",
                            "Only for explicit priority such as 'Urgent, remind me' or 'Set an urgent "
                            "reminder'. May also be spoken during quiet hours.",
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
            description=Phrase(
                "Sagt eine eigene offene Erinnerung auf ausdrücklichen Wunsch ab. Nur die genannten "
                "Angaben übernehmen, auch Tag und Uhrzeit, nie selbst eine Erinnerung auswählen.",
                "Cancels one of the person's own open reminders when they explicitly ask for it. Pass on "
                "only the details that were given, also the day and time, and never choose a reminder.",
            ),
            parameters={
                "type": "object",
                "properties": {
                    "what": {
                        "type": "string",
                        "description": Phrase(
                            "Genannte Aufgabe, sonst leer", "The task that was named, else empty"
                        ),
                    },
                    "day": {
                        "type": "string",
                        "description": Phrase(
                            "Genannter Tag, lokal als JJJJ-MM-TT",
                            "The day that was named, local as YYYY-MM-DD",
                        ),
                    },
                    "time": {
                        "type": "string",
                        "description": Phrase(
                            "Genannte Uhrzeit, lokal als HH:MM", "The time that was named, local as HH:MM"
                        ),
                    },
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
