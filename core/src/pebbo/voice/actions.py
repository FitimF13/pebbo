"""The action agent: after every sentence, decide which of Pebbo's tools to use.

Pebbo has no list of command words. After each sentence a separate, focused call to the
local model reads the end of the conversation, what Pebbo already knows and the descriptions
of all registered tools (see ``pebbo.tools``), and chooses the actions itself, like an
attentive person would. Small local models call tools reliably in such a short, focused
request, but rarely while chatting, so the conversation model itself has no tools. It runs
in the background while Pebbo answers.

The system prompt and the tool list never change between turns, so the model server keeps
them in its cache. :func:`warm_up` fills that cache before the first conversation.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any

from pebbo import clock
from pebbo.tools.registry import Consent
from pebbo.voice.ollama_setup import llm_request

# How many earlier lines the decision sees, for "das" or "ja, mach das". More lines confuse small models.
RECENT_LINES = 2
# The name the agent sees for a voice Pebbo does not know.
GUEST = "Gast"

DECISION_PROMPT = "\n".join(
    [
        "Du bist der Teil von Pebbo, der handelt. Pebbo ist ein kleiner Tischroboter, der bei einer Familie "
        "wohnt. Du liest das Ende eines Gesprächs zwischen einer Person und Pebbo und entscheidest wie ein "
        "aufmerksamer Mensch, ob Pebbo jetzt eines seiner Werkzeuge benutzen soll. Die Nachricht nennt die "
        "Zeit, wer spricht und was Pebbo schon weiss.",
        "",
        "So entscheidest du:",
        "- Es zählt nur die letzte Äusserung der Person. Die Zeilen davor sind Zusammenhang, zum Beispiel "
        'worauf sich "das" bezieht oder was Pebbo gerade angeboten hat.',
        "- Benutze ein Werkzeug, wenn die Person etwas möchte, das ein Werkzeug erledigt, oder wenn die "
        "Beschreibung eines Werkzeugs auf die Äusserung passt. Mehrere Werkzeuge sind erlaubt.",
        "- Fragen beantwortet Pebbo selbst aus dem, was oben steht, ausser die Beschreibung eines Werkzeugs "
        'nennt genau diese Frage. "Erinnerst du dich ...?", '
        '"Weisst du noch ...?" oder "Welche Erinnerungen habe ich?" brauchen kein Werkzeug.',
        '- Eine Frage nach einem Gerät, zum Beispiel "Ist die Lampe noch an?" oder "Brennt noch Licht?", '
        "schaltet nichts. Pebbo beantwortet sie aus der Geräteliste.",
        "- Geräte schaltest du mit ihrem Namen aus der Geräteliste. Ist ein Raum gemeint, zum Beispiel "
        '"das Licht im Wohnzimmer", gehört der Raum in den Bereich (area) und nicht in den Namen.',
        "- Erfinde nichts. Übernimm Inhalte nur aus dem Gespräch.",
        "- Wenn nichts zu tun ist, rufe nothing auf.",
    ]
)

NOTHING: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "nothing",
        "description": "Nichts zu tun.",
        "parameters": {"type": "object", "properties": {}},
    },
}


# The second look at a sentence before something happens in the home or a routine is saved. It is a
# separate short request, because the decision above already made up its mind when it erred.
CONSENT_PROMPT = "\n".join(
    [
        "Du bist eine Sicherheitsprüfung. Pebbo, ein kleiner Tischroboter, will gleich etwas tun. Du liest, "
        "was die Person zuletzt gesagt hat, und prüfst, ob sie genau das jetzt möchte.",
        "",
        "meaning ist, was die letzte Äusserung ist:",
        "- bitte: Die Person bittet Pebbo, genau das jetzt zu tun, auch höflich wie 'Kannst du das Licht "
        "anmachen?'.",
        "- zustimmung: Die Person sagt ohne Änderung Ja zu dem, was Pebbo gerade gefragt hat.",
        "- frage: Die Person will etwas wissen, zum Beispiel ob ein Gerät an ist oder wann etwas passiert.",
        "- aenderung: Die Person will es anders, zum Beispiel zu einer anderen Zeit oder mit einem anderen "
        "Gerät, auch wenn sie mit Ja beginnt.",
        "- ablehnung: Die Person will es nicht.",
        "- anderes: Alles andere, zum Beispiel wenn sie nur erzählt, Pebbo später etwas tun soll oder ihr Ja "
        "zu einer anderen Frage gehört.",
        "wanted ist nur dann true, wenn die Person genau das jetzt möchte. Im Zweifel false.",
    ]
)
_MEANINGS: dict[str, Consent] = {
    "bitte": "given",
    "zustimmung": "given",
    "frage": "question",
    "aenderung": "change",
    "ablehnung": "refused",
    "anderes": "unclear",
}
CONSENT_FORMAT: dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {
        "name": "consent",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "meaning": {"type": "string", "enum": list(_MEANINGS)},
                "wanted": {"type": "boolean"},
            },
            "required": ["meaning", "wanted"],
            "additionalProperties": False,
        },
    },
}


def known_block(name: str, facts: Sequence[str], reminders: Sequence[str]) -> str:
    """What Pebbo already knows, so the decision can avoid duplicates and resolve corrections."""
    if name == GUEST:
        return "Die Stimme ist unbekannt, es spricht ein Gast. Für Gäste speichert Pebbo nichts."
    lines = [f"Was Pebbo schon über {name} weiss:"]
    lines += [f"- {fact}" for fact in facts] or ["- noch nichts"]
    if reminders:
        lines.append("Offene Erinnerungen:")
        lines += [f"- {reminder}" for reminder in reminders]
    return "\n".join(lines)


def recent_lines(messages: Sequence[dict[str, Any]], name: str) -> str:
    """The person's last sentence, with the two lines before it as context."""
    lines = []
    for message in messages:
        role, content = message.get("role"), message.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            lines.append((role, f"{name if role == 'user' else 'Pebbo'}: {content.strip()}"))
    if not lines or lines[-1][0] != "user":
        return "\n".join(line for _, line in lines[-RECENT_LINES:])
    before = [line for _, line in lines[-RECENT_LINES - 1 : -1]]
    last = lines[-1][1].split(": ", 1)[1]
    parts = ["Davor im Gespräch:", *before, ""] if before else []
    return "\n".join([*parts, f"Letzte Äusserung von {name}, nur darum geht es:", last])


def decision_message(
    messages: Sequence[dict[str, Any]],
    name: str,
    facts: Sequence[str] = (),
    reminders: Sequence[str] = (),
    devices: Sequence[str] = (),
    open_question: str = "",
) -> str:
    """Everything that changes between turns: the time, who speaks, what Pebbo knows, the lines.

    ``devices`` are the device lists of the integrations (see ``pebbo.tools.mcp``), so the agent
    knows the names and rooms of the devices. They are never given for guests. ``open_question``
    says what Pebbo waits for an answer to (see ``pebbo.routines.talk``).
    """
    moment = clock.now()
    speaker = "Es spricht ein Gast mit unbekannter Stimme." if name == GUEST else f"Es spricht {name}."
    return "\n".join(
        [
            # Everyone needs the date: "morgen um acht" is a date the model writes out.
            f"Jetzt ist {moment.isoformat(timespec='minutes')}, {clock.WEEKDAYS[moment.weekday()]}. "
            + speaker,
            "",
            known_block(name, facts, reminders),
            "",
            *[f"{block}\n" for block in (*devices, open_question) if block],
            recent_lines(messages, name),
        ]
    )


def choose_actions(
    base_url: str,
    model: str,
    tools: Sequence[dict[str, Any]],
    messages: Sequence[dict[str, Any]],
    name: str,
    facts: Sequence[str] = (),
    reminders: Sequence[str] = (),
    devices: Sequence[str] = (),
    open_question: str = "",
    timeout: float = 30.0,
    *,
    allowed: Callable[[], bool] | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    """Ask the model what to do after the person's last sentence. Returns ``(name, arguments)`` pairs.

    Raises ``ValueError`` if the reply is damaged, also in part: half of a correction, such as
    forgetting the old fact without storing the new one, is worse than doing nothing.

    The request ends after ``timeout`` seconds. The model server then stops working on it, so
    a decision nobody waits for any more does not keep the model busy.
    """
    body = {
        "model": model,
        "stream": False,
        "temperature": 0,
        "tools": [*tools, NOTHING],
        "messages": [
            # The system prompt and the tools stay the same from turn to turn, so Ollama reuses
            # them from its cache and only reads the short message (0.2 instead of 1.1 seconds).
            {"role": "system", "content": DECISION_PROMPT},
            {
                "role": "user",
                "content": decision_message(messages, name, facts, reminders, devices, open_question),
            },
        ],
    }
    reply = json.loads(llm_request(base_url, "/v1/chat/completions", body, timeout=timeout, allowed=allowed))
    return parse_tool_calls(reply, strict=True)


def warm_up(base_url: str, model: str, tools: Sequence[dict[str, Any]]) -> None:
    """Let the model read the action agent's prompt and tools once, before anyone speaks.

    Reading them the first time takes several seconds, longer than Pebbo waits for a decision.
    """
    choose_actions(base_url, model, tools, [{"role": "user", "content": "Hallo"}], GUEST, timeout=120)


def _message(reply: Any) -> dict[str, Any]:
    """The model's message in a chat completion. Raises ``ValueError`` if there is none."""
    try:
        message = reply["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError("The model's reply has no message.") from error
    if not isinstance(message, dict):
        raise ValueError("The model's reply has no message.")
    return message


def parse_tool_calls(reply: Any, *, strict: bool = False) -> list[tuple[str, dict[str, Any]]]:
    """The tool calls in a chat completion. Damaged calls are left out, or an error if ``strict``."""
    actions = []
    calls = _message(reply).get("tool_calls") or []
    for call in calls if isinstance(calls, list) else []:
        function = call.get("function") if isinstance(call, dict) else None
        name = function.get("name") if isinstance(function, dict) else None
        if name == "nothing":
            continue
        arguments = function.get("arguments") if isinstance(function, dict) else None
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments or "{}")
            except json.JSONDecodeError:
                arguments = name = None
        elif arguments is None:
            arguments = {}
        if isinstance(name, str) and name and isinstance(arguments, dict):
            actions.append((name, arguments))
        elif strict:
            raise ValueError("The model's reply has a damaged tool call.")
    return actions


def check_consent(
    base_url: str,
    model: str,
    messages: Sequence[dict[str, Any]],
    name: str,
    action: str,
    *,
    allowed: Callable[[], bool] | None = None,
) -> Consent:
    """Read the person's last sentence again: do they want ``action`` now?

    Both answers of the model have to agree before something counts as wanted. Raises an error if
    the model does not answer in the format.
    """
    body = {
        "model": model,
        "stream": False,
        "temperature": 0,
        "max_tokens": 60,
        "response_format": CONSENT_FORMAT,
        "messages": [
            {"role": "system", "content": CONSENT_PROMPT},
            {"role": "user", "content": f"{recent_lines(messages, name)}\n\nPebbo will jetzt: {action}"},
        ],
    }
    reply = json.loads(llm_request(base_url, "/v1/chat/completions", body, timeout=10, allowed=allowed))
    answer = json.loads(str(_message(reply).get("content") or ""))
    if not isinstance(answer, dict) or str(answer.get("meaning")) not in _MEANINGS:
        raise ValueError("The second look has no usable answer")
    meaning = _MEANINGS[str(answer["meaning"])]
    if meaning == "given" and answer.get("wanted") is not True:
        return "unclear"
    return meaning
