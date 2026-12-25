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
from pebbo.routines.model import RoutineError

NOT_REACHED = (
    "Das konnte ich gerade nicht verarbeiten, deshalb habe ich nichts gespeichert. Sag es mir bitte "
    "gleich noch einmal."
)
SEVERAL = "Das sind mehrere Routinen auf einmal. Sag sie mir bitte einzeln, eine nach der anderen."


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


# Returns the arguments of ``teach_routine`` in the full format, or ``None`` if the model did not
# fill them in. Raises :class:`RoutineError` when there is something better to tell the person.
Structurer = Callable[[RoutineRequest, dict[str, Any]], Awaitable[dict[str, Any] | None]]
# The language model to use right now: base URL and model name.
Endpoint = Callable[[], tuple[str, str]]

PROMPT = "\n".join(
    [
        "Du wandelst eine Routine, die {person} Pebbo beibringen will, in genau einen Aufruf von "
        "teach_routine um. Pebbo ist ein kleiner Tischroboter bei einer Familie. Jetzt ist {now}, {weekday}.",
        "{draft}",
        "{said}",
        "{refused}",
        "Werkzeuge, die eine Aktion vom Typ tool benutzen kann:",
        "{tools}",
        "{devices}",
        "Benutze nur diese Werkzeugnamen und ihre Argumente. Ein Gerät gibst du mit name an, einen Raum "
        "mit area, und sonst keine Argumente. Geräte und Räume schreibst du genau so wie in der "
        "Geräteliste. Übernimm Uhrzeiten, Tage und Personen genau so, wie sie gesagt wurden: 'jeden Tag' "
        "und 'jeden Abend' heisst ohne weekdays, 'abends um zehn' ist 22:00. "
        "Ein Abstand wie 'jeden zweiten Montag' oder eine Ausnahme wie 'nicht an Feiertagen' passt in kein "
        "Feld: schreib sie wörtlich in not_possible. "
        "'ich' ist {person}. Füge nichts hinzu, was nicht gesagt wurde: keine weiteren Aktionen, report nur "
        "true, wenn die Person eine Rückmeldung möchte. Rufe teach_routine immer auf, auch wenn etwas "
        "unklar ist.",
    ]
)


def prompt(request: RoutineRequest) -> str:
    moment = clock.now()
    draft = (
        f"Gerade offen ist dieser Entwurf: {request.draft} Will {request.person} ihn ändern, übernimm "
        f"alles unverändert und ändere nur, was gesagt wird. Beschreibt {request.person} eine andere "
        "Routine, baue nur die neue."
        if request.draft
        else ""
    )
    said = (
        f"Wörtlich gesagt hat {request.person}: «{request.said}» Weicht die Nachricht davon ab, gilt das."
        if request.said and request.said != request.text
        else ""
    )
    refused = (
        f"Dein letzter Aufruf war nicht brauchbar, Pebbo musste fragen: «{request.refused}» Benutze nur die "
        "Felder von teach_routine. Eine Uhrzeit ist genau eine Zeit als HH:MM ohne Tag, und Minuten und "
        "daily_limit sind ganze Zahlen ohne Einheit. Was nicht gesagt wurde, bleibt leer statt 0. "
        "Wochentage stehen nur in weekdays des Auslösers time, sunrise oder sunset oder in "
        "einer Bedingung weekday, und arguments ist ein Objekt."
        if request.refused
        else ""
    )
    tools = "\n".join(f"- {name}: {description}" for name, description in request.tools) or "- (keine)"
    return PROMPT.format(
        person=request.person,
        now=moment.strftime("%Y-%m-%d %H:%M"),
        weekday=clock.WEEKDAYS[moment.weekday()],
        draft=draft,
        said=said,
        refused=refused,
        tools=tools,
        devices="\n".join(block for block in request.devices if block),
    )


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
