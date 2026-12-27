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
from pebbo.languages import DEFAULT, Phrase, in_language, joined, within
from pebbo.tools.registry import Consent
from pebbo.voice.ollama_setup import llm_request

# How many earlier lines the decision sees, for "das" or "ja, mach das". More lines confuse small models.
RECENT_LINES = 2
# The name the agent sees for a voice Pebbo does not know.
GUEST = Phrase("Gast", "guest")

DECISION_PROMPT = joined(
    "\n",
    [
        Phrase(
            "Du bist der Teil von Pebbo, der handelt. Pebbo ist ein kleiner Tischroboter, der bei einer "
            "Familie wohnt. Du liest das Ende eines Gesprächs zwischen einer Person und Pebbo und "
            "entscheidest wie ein aufmerksamer Mensch, ob Pebbo jetzt eines seiner Werkzeuge benutzen "
            "soll. Die Nachricht nennt die Zeit, wer spricht und was Pebbo schon weiss.",
            "You are the part of Pebbo that acts. Pebbo is a small desk robot that lives with a family. "
            "You read the end of a conversation between a person and Pebbo and decide, like an attentive "
            "person would, whether Pebbo should use one of its tools now. The message gives the time, who "
            "is speaking and what Pebbo already knows.",
        ),
        "",
        Phrase(
            "So entscheidest du:",
            "This is how you decide:",
        ),
        Phrase(
            "- Es zählt nur die letzte Äusserung der Person. Die Zeilen davor sind Zusammenhang, zum "
            'Beispiel worauf sich "das" bezieht oder was Pebbo gerade angeboten hat.',
            "- Only the person's last utterance counts. The lines before it are context, for example what "
            '"that" refers to or what Pebbo has just offered.',
        ),
        Phrase(
            "- Benutze ein Werkzeug, wenn die Person etwas möchte, das ein Werkzeug erledigt, oder wenn "
            "die Beschreibung eines Werkzeugs auf die Äusserung passt. Mehrere Werkzeuge sind erlaubt.",
            "- Use a tool when the person wants something that a tool does, or when the description of a "
            "tool fits the utterance. Several tools are allowed.",
        ),
        Phrase(
            "- Fragen beantwortet Pebbo selbst aus dem, was oben steht, ausser die Beschreibung eines "
            'Werkzeugs nennt genau diese Frage. "Erinnerst du dich ...?", "Weisst du noch ...?" oder '
            '"Welche Erinnerungen habe ich?" brauchen kein Werkzeug.',
            "- Pebbo answers questions itself from what is written above, unless the description of a tool "
            'names exactly this question. "Do you remember ...?", "Do you still know ...?" or "Which '
            'reminders do I have?" need no tool.',
        ),
        Phrase(
            '- Eine Frage nach einem Gerät, zum Beispiel "Ist die Lampe noch an?" oder "Brennt noch '
            'Licht?", schaltet nichts. Pebbo beantwortet sie aus der Geräteliste.',
            '- A question about a device, for example "Is the lamp still on?" or "Is there still a light '
            'on?", switches nothing. Pebbo answers it from the device list.',
        ),
        Phrase(
            "- Geräte schaltest du mit ihrem Namen aus der Geräteliste. Ist ein Raum gemeint, zum Beispiel "
            '"das Licht im Wohnzimmer", gehört der Raum in den Bereich (area) und nicht in den Namen.',
            '- You switch devices by their name from the device list. If a room is meant, for example "the '
            'light in the living room", the room belongs in the area and not in the name.',
        ),
        Phrase(
            "- Erfinde nichts. Übernimm Inhalte nur aus dem Gespräch.",
            "- Make nothing up. Take content only from the conversation.",
        ),
        Phrase(
            "- Wenn nichts zu tun ist, rufe nothing auf.",
            "- If there is nothing to do, call nothing.",
        ),
    ],
)

NOTHING: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "nothing",
        "description": Phrase("Nichts zu tun.", "Nothing to do."),
        "parameters": {"type": "object", "properties": {}},
    },
}


# The second look at a sentence before something happens in the home or a routine is saved. It is a
# separate short request, because the decision above already made up its mind when it erred.
# The values are the same in both languages, so one table reads the answer.
CONSENT_PROMPT = joined(
    "\n",
    [
        Phrase(
            "Du bist eine Sicherheitsprüfung. Pebbo, ein kleiner Tischroboter, will gleich etwas tun. Du "
            "liest, was die Person zuletzt gesagt hat, und prüfst, ob sie genau das jetzt möchte.",
            "You are a safety check. Pebbo, a small desk robot, is about to do something. You read what "
            "the person said last and check whether they want exactly that now.",
        ),
        "",
        Phrase(
            "meaning ist, was die letzte Äusserung ist:",
            "meaning is what the last utterance is:",
        ),
        Phrase(
            "- bitte: Die Person bittet Pebbo, genau das jetzt zu tun, auch höflich wie 'Kannst du das "
            "Licht anmachen?'.",
            "- bitte (request): The person asks Pebbo to do exactly that now, also politely like 'Can you "
            "turn on the light?'.",
        ),
        Phrase(
            "- zustimmung: Die Person sagt ohne Änderung Ja zu dem, was Pebbo gerade gefragt hat.",
            "- zustimmung (agreement): The person says yes, without a change, to what Pebbo has just asked.",
        ),
        Phrase(
            "- frage: Die Person will etwas wissen, zum Beispiel ob ein Gerät an ist oder wann etwas "
            "passiert.",
            "- frage (question): The person wants to know something, for example whether a device is on or "
            "when something happens.",
        ),
        Phrase(
            "- aenderung: Die Person will es anders, zum Beispiel zu einer anderen Zeit oder mit einem "
            "anderen Gerät, auch wenn sie mit Ja beginnt.",
            "- aenderung (change): The person wants it differently, for example at another time or with "
            "another device, even if they begin with yes.",
        ),
        Phrase(
            "- ablehnung: Die Person will es nicht.",
            "- ablehnung (refusal): The person does not want it.",
        ),
        Phrase(
            "- anderes: Alles andere, zum Beispiel wenn sie nur erzählt, Pebbo später etwas tun soll oder "
            "ihr Ja zu einer anderen Frage gehört.",
            "- anderes (other): Everything else, for example when they are only telling something, when "
            "Pebbo should do something later or when their yes belongs to another question.",
        ),
        Phrase(
            "wanted ist nur dann true, wenn die Person genau das jetzt möchte. Im Zweifel false.",
            "wanted is true only if the person wants exactly that now. In doubt false.",
        ),
    ],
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


_GUEST_SPEAKS = Phrase(
    "Die Stimme ist unbekannt, es spricht ein Gast. Für Gäste speichert Pebbo nichts.",
    "The voice is unknown, a guest is speaking. Pebbo stores nothing for guests.",
)
_NOW = Phrase("Jetzt ist {now}, {weekday}. {speaker}", "It is now {now}, {weekday}. {speaker}")


def known_block(name: str, facts: Sequence[str], reminders: Sequence[str], language: str = DEFAULT) -> str:
    """What Pebbo already knows, so the decision can avoid duplicates and resolve corrections."""
    if name == GUEST:
        return within(_GUEST_SPEAKS, language)
    known = Phrase("Was Pebbo schon über {name} weiss:", "What Pebbo already knows about {name}:")
    lines: list[str] = [known.fill(name=name)]
    lines += [f"- {fact}" for fact in facts] or [Phrase("- noch nichts", "- nothing yet")]
    if reminders:
        lines.append(Phrase("Offene Erinnerungen:", "Open reminders:"))
        lines += [f"- {reminder}" for reminder in reminders]
    return within(joined("\n", lines), language)


def recent_lines(messages: Sequence[dict[str, Any]], name: str, language: str = DEFAULT) -> str:
    """The person's last sentence, with the two lines before it as context."""
    lines, name = [], within(name, language)
    for message in messages:
        role, content = message.get("role"), message.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            lines.append((role, f"{name if role == 'user' else 'Pebbo'}: {content.strip()}"))
    if not lines or lines[-1][0] != "user":
        return "\n".join(line for _, line in lines[-RECENT_LINES:])
    before = [line for _, line in lines[-RECENT_LINES - 1 : -1]]
    last = lines[-1][1].split(": ", 1)[1]
    earlier = Phrase("Davor im Gespräch:", "Before that in the conversation:")
    newest = Phrase(
        "Letzte Äusserung von {name}, nur darum geht es:", "Last utterance of {name}, only this matters:"
    )
    parts: list[str] = [earlier, *before, ""] if before else []
    return within(joined("\n", [*parts, newest.fill(name=name), last]), language)


def decision_message(
    messages: Sequence[dict[str, Any]],
    name: str,
    facts: Sequence[str] = (),
    reminders: Sequence[str] = (),
    devices: Sequence[str] = (),
    open_question: str = "",
    language: str = DEFAULT,
) -> str:
    """Everything that changes between turns: the time, who speaks, what Pebbo knows, the lines.

    ``devices`` are the device lists of the integrations (see ``pebbo.tools.mcp``), so the agent
    knows the names and rooms of the devices. They are never given for guests. ``open_question``
    says what Pebbo waits for an answer to (see ``pebbo.routines.talk``).
    """
    moment = clock.now()
    speaker = Phrase("Es spricht {name}.", "{name} is speaking.").fill(name=name)
    if name == GUEST:
        speaker = Phrase(
            "Es spricht ein Gast mit unbekannter Stimme.", "A guest with an unknown voice is speaking."
        )
    # Everyone needs the date: "morgen um acht" is a date the model writes out.
    now = _NOW.fill(
        now=moment.isoformat(timespec="minutes"),
        weekday=clock.spoken_weekday(moment.weekday()),
        speaker=speaker,
    )
    return "\n".join(
        [
            within(now, language),
            "",
            known_block(name, facts, reminders, language),
            "",
            *[f"{block}\n" for block in (*devices, open_question) if block],
            recent_lines(messages, name, language),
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
    language: str = DEFAULT,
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
        "tools": [*tools, in_language(NOTHING, language)],
        "messages": [
            # The system prompt and the tools stay the same from turn to turn, so Ollama reuses
            # them from its cache and only reads the short message (0.2 instead of 1.1 seconds).
            {"role": "system", "content": within(DECISION_PROMPT, language)},
            {
                "role": "user",
                "content": decision_message(
                    messages, name, facts, reminders, devices, open_question, language
                ),
            },
        ],
    }
    reply = json.loads(llm_request(base_url, "/v1/chat/completions", body, timeout=timeout, allowed=allowed))
    return parse_tool_calls(reply, strict=True)


def warm_up(base_url: str, model: str, tools: Sequence[dict[str, Any]], language: str = DEFAULT) -> None:
    """Let the model read the action agent's prompt and tools once, before anyone speaks.

    Reading them the first time takes several seconds, longer than Pebbo waits for a decision.
    """
    greeting = [{"role": "user", "content": within(Phrase("Hallo", "Hello"), language)}]
    choose_actions(base_url, model, tools, greeting, GUEST, timeout=120, language=language)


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
    language: str = DEFAULT,
    allowed: Callable[[], bool] | None = None,
) -> Consent:
    """Read the person's last sentence again: do they want ``action`` now?

    Both answers of the model have to agree before something counts as wanted. Raises an error if
    the model does not answer in the format.
    """
    about_to = within(Phrase("Pebbo will jetzt: {action}", "Pebbo now wants to: {action}"), language).format(
        action=within(action, language)
    )
    body = {
        "model": model,
        "stream": False,
        "temperature": 0,
        "max_tokens": 60,
        "response_format": CONSENT_FORMAT,
        "messages": [
            {"role": "system", "content": within(CONSENT_PROMPT, language)},
            {"role": "user", "content": f"{recent_lines(messages, name, language)}\n\n{about_to}"},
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
