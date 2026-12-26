"""Turn a routine described in plain words into Pebbo's routine format.

The action agent sees every tool on every sentence, so its tool list must stay small. It
only passes the person's words to ``teach_routine``. This second, focused call to the
language model then fills in the trigger, conditions and actions, with the full routine
format and the tools a routine may use. Teaching a routine is rare, so the extra second
is spent only then.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from pebbo import clock
from pebbo.languages import DEFAULT, Phrase, joined, within
from pebbo.routines.model import RoutineError

NOT_REACHED = Phrase(
    "Das konnte ich gerade nicht verarbeiten, deshalb habe ich nichts gespeichert. Sag es mir bitte "
    "gleich noch einmal.",
    "I couldn't process that just now, so I saved nothing. Please tell me again in a moment.",
)
SEVERAL = Phrase(
    "Das sind mehrere Routinen auf einmal. Sag sie mir bitte einzeln, eine nach der anderen.",
    "Those are several routines at once. Please tell me them one by one.",
)


@dataclass(frozen=True)
class RoutineRequest:
    """What the person said, with what is needed to turn it into a routine."""

    text: str
    person: str
    # The person's sentence word for word, when ``text`` is the action agent's version of it.
    said: str = ""
    # The routine Pebbo just read back, as JSON in the routine format, when the person changes it.
    draft: str = ""
    # What Pebbo had to ask because the fields of the last attempt were not usable.
    refused: str = ""
    # Name and short description of each tool a routine action may use.
    tools: Sequence[tuple[str, str]] = ()
    # The device lists of the integrations, so tool actions name real devices and rooms.
    devices: Sequence[str] = ()
    allowed: Callable[[], bool] | None = field(default=None, repr=False, compare=False)
    language: str = DEFAULT


# Returns the arguments of ``teach_routine`` in the full format, or ``None`` if the model did not
# fill them in. Raises :class:`RoutineError` when there is something better to tell the person.
Structurer = Callable[[RoutineRequest, dict[str, Any]], Awaitable[dict[str, Any] | None]]
# The language model to use right now: base URL and model name.
Endpoint = Callable[[], tuple[str, str]]

PROMPT = joined(
    "\n",
    [
        Phrase(
            "Du wandelst eine Routine, die {person} Pebbo beibringen will, in genau einen Aufruf von "
            "teach_routine um. Pebbo ist ein kleiner Tischroboter bei einer Familie. Jetzt ist {now}, "
            "{weekday}.",
            "You turn a routine that {person} wants to teach Pebbo into exactly one call of teach_routine. "
            "Pebbo is a small desk robot in a family. It is now {now}, {weekday}.",
        ),
        "{draft}",
        "{said}",
        "{refused}",
        Phrase(
            "Werkzeuge, die eine Aktion vom Typ tool benutzen kann:",
            "Tools that an action of the type tool can use:",
        ),
        "{tools}",
        "{devices}",
        Phrase(
            "Benutze nur diese Werkzeugnamen und ihre Argumente. Ein Gerät gibst du mit name an, einen Raum "
            "mit area, und sonst keine Argumente. Geräte und Räume schreibst du genau so wie in der "
            "Geräteliste. Übernimm Uhrzeiten, Tage und Personen genau so, wie sie gesagt wurden: 'jeden Tag' "
            "und 'jeden Abend' heisst ohne weekdays, 'abends um zehn' ist 22:00. "
            "Ein Abstand wie 'jeden zweiten Montag' oder eine Ausnahme wie 'nicht an Feiertagen' passt in "
            "kein Feld: schreib sie wörtlich in not_possible. "
            "'ich' ist {person}. Füge nichts hinzu, was nicht gesagt wurde: keine weiteren Aktionen, report "
            "nur true, wenn die Person eine Rückmeldung möchte. Rufe teach_routine immer auf, auch wenn "
            "etwas unklar ist.",
            "Use only these tool names and their arguments. You give a device with name, a room with area, "
            "and no other arguments. Write devices and rooms exactly as in the device list. Take over times, "
            "days and people exactly as they were said: 'every day' and 'every evening' means without "
            "weekdays, 'at ten in the evening' is 22:00. "
            "An interval such as 'every other Monday' or an exception such as 'not on public holidays' fits "
            "into no field: write it word for word into not_possible. "
            "'I' is {person}. Add nothing that was not said: no further actions, report only true if the "
            "person wants to hear back. Always call teach_routine, even if something is unclear.",
        ),
    ],
)
_DRAFT = Phrase(
    "Gerade offen ist dieser Entwurf: {draft} Will {person} ihn ändern, übernimm "
    "alles unverändert und ändere nur, was gesagt wird. Beschreibt {person} eine andere "
    "Routine, baue nur die neue.",
    "This draft is open right now: {draft} If {person} wants to change it, take over "
    "everything unchanged and change only what is said. If {person} describes another "
    "routine, build only the new one.",
)
_SAID = Phrase(
    "Wörtlich gesagt hat {person}: «{said}» Weicht die Nachricht davon ab, gilt das.",
    "What {person} said word for word: «{said}» If the message differs from it, this counts.",
)
_REFUSED = Phrase(
    "Dein letzter Aufruf war nicht brauchbar, Pebbo musste fragen: «{refused}» Benutze nur die "
    "Felder von teach_routine. Eine Uhrzeit ist genau eine Zeit als HH:MM ohne Tag, und Minuten und "
    "daily_limit sind ganze Zahlen ohne Einheit. Was nicht gesagt wurde, bleibt leer statt 0. "
    "Wochentage stehen nur in weekdays des Auslösers time, sunrise oder sunset oder in "
    "einer Bedingung weekday, und arguments ist ein Objekt.",
    "Your last call was not usable, Pebbo had to ask: «{refused}» Use only the "
    "fields of teach_routine. A time of day is exactly one time as HH:MM without a day, and minutes and "
    "daily_limit are whole numbers without a unit. What was not said stays empty instead of 0. "
    "Days of the week are only in weekdays of the trigger time, sunrise or sunset or in "
    "a condition weekday, and arguments is an object.",
)


def prompt(request: RoutineRequest) -> str:
    moment = clock.now()
    person = request.person
    draft = _DRAFT.fill(draft=request.draft, person=person) if request.draft else ""
    said = _SAID.fill(person=person, said=request.said) if request.said not in ("", request.text) else ""
    refused = _REFUSED.fill(refused=request.refused) if request.refused else ""
    tools = "\n".join(f"- {name}: {description}" for name, description in request.tools)
    filled = PROMPT.fill(
        person=person,
        now=moment.strftime("%Y-%m-%d %H:%M"),
        weekday=clock.spoken_weekday(moment.weekday()),
        draft=draft,
        said=said,
        refused=refused,
        tools=tools or Phrase("- (keine)", "- (none)"),
        devices="\n".join(block for block in request.devices if block),
    )
    return within(filled, request.language)


def llm_structurer(endpoint: Endpoint, timeout: float = 20.0) -> Structurer:
    """A structurer that asks the language model currently in use."""
    from pebbo.voice.actions import parse_tool_calls
    from pebbo.voice.ollama_setup import llm_request

    async def structure(request: RoutineRequest, schema: dict[str, Any]) -> dict[str, Any] | None:
        base_url, model = endpoint()
        body = {
            "model": model,
            "stream": False,
            "temperature": 0,
            "tools": [{"type": "function", "function": schema}],
            "messages": [
                {"role": "system", "content": prompt(request)},
                {"role": "user", "content": request.text},
            ],
        }
        # Small models now and then answer in words instead of calling the tool; one retry fixes that.
        for _attempt in range(2):
            try:
                if request.allowed is not None and not request.allowed():
                    return None
                raw = await asyncio.to_thread(
                    llm_request, base_url, "/v1/chat/completions", body, timeout, allowed=request.allowed
                )
                calls = parse_tool_calls(json.loads(raw))
            except OSError as error:
                logger.warning("Routine could not be structured: {}", type(error).__name__)
                raise RoutineError(NOT_REACHED) from error
            except ValueError as error:
                logger.warning("The routine came back unreadable: {}", type(error).__name__)
                calls = []
            found: list[dict[str, Any]] = []
            for name, arguments in calls:
                if name == schema["name"] and arguments not in found:
                    found.append(arguments)
            if len(found) > 1:
                # Taking the first would drop the others without a word.
                raise RoutineError(SEVERAL)
            if found:
                return found[0]
            body["temperature"] = 0.4  # The same request would give the same answer again.
        return None

    return structure
