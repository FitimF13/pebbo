"""What a provider wrote is neither Pebbo's word nor a person's.

A provider knows nothing about the home and does nothing in it. So its answer is cleaned before anyone
reads or hears it (:func:`usable`): sentences that claim an action or a state of the home, that speak as
"I", or that ask for an answer are left out. If nothing is left, the model at home answers.

What remains stays marked as foreign in the conversation (:class:`Foreign`). The model at home that
talks knows it with that mark. The choice of tools and the check of consent never get it, and a mere
"yes" after it means nothing to them (:func:`only_agrees`).
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from typing import Any

from pebbo.languages import DEFAULT, Phrase, within
from pebbo.providers.privacy import fold, telling_words
from pebbo.voice.brevity import shorten, split_sentences
from pebbo.voice.emotion import split_emotion
from pebbo.voice.honesty import claims_action, claims_to_eat, promises
from pebbo.voice.speech_text import clean_for_speech

# As the fixed instruction asks for. The same for the chat and for speaking.
MAX_SENTENCES = 3
MAX_ANSWER = 600

MARK = Phrase(
    "[Antwort von einem Anbieter ausser Haus, nicht von Pebbo]",
    "[Answer of a provider outside the house, not of Pebbo]",
)
LEFT_OUT = Phrase(
    "[Hier antwortete ein Anbieter ausser Haus. Pebbo hat nichts angeboten und nichts getan.]",
    "[A provider outside the house answered here. Pebbo offered nothing and did nothing.]",
)
# How many answers a conversation keeps marked. The chat remembers fewer turns than this.
_KEPT = 50

_HOME = (
    r"(?:\w*lichte?r?|lichter|\w*lampen?|\w*leuchten?|\w*heizung(?:en)?|\w*tuere?n?|\w*fenster|\w*storen|\w*rolla?den"
    r"|\w*rollladen|\w*schloss|\w*alarm\w*|\w*timer|\w*wecker|\w*erinnerung(?:en)?|\w*termine?|\w*musik|\w*radio"
    r"|\w*fernseher|\w*kamera|\w*geraete?|\w*steckdosen?|\w*herd|\w*backofen|\w*routinen?"
    r"|lights?|lamps?|heating|heater|thermostat|doors?|windows?|blinds|shutters?|locks?|alarms?|timers?"
    r"|reminders?|appointments?|music|radio|tv|television|camera|devices?|oven|stove|routines?)"
)
_IT = r"(?:es|alles|er|sie|das|it|that|everything|they)"
_IS = r"(?:ist|sind|war|waren|bleibt|bleiben|wird|werden|is|are|was|were|stays?|s|re)"
# Words that also mean something else in the middle of a sentence, so only at the end of a clause.
_STATE = (
    r"(?:an|aus|ein|ab|zu|auf|offen|hell|dunkel|bereit|fertig|on|off|open|shut|out|ready|done"
    r"|geschlossen|geoeffnet|abgeschlossen|verriegelt|closed|locked|unlocked)"
)
_NOW = r"(?:\s+(?:jetzt|nun|now|again|wieder))?\s*(?:[.,;!]|$)"
_DONE = (
    r"(?:ab|auf|zu)?ge(?:schlossen|sperrt|schaltet|dimmt|stellt|setzt|startet|stoppt|oeffnet|loescht|speichert"
    r"|macht|dreht)|(?:ein|aus|an|ab|um|hoch|runter)ge(?:schaltet|macht|stellt|dreht|richtet)|verriegelt"
    r"|entriegelt|aktiviert|deaktiviert|gestartet|gesetzt"
    r"|(?:turned|switched)\s+(?:on|off|up|down)|locked|unlocked|activated|deactivated|started|stopped|set|dimmed"
    r"|saved|deleted|cancell?ed|scheduled|adjusted"
)
_NOT_ABOUT_THE_WORLD = re.compile(
    # Speaks as someone: whoever that is, it is not Pebbo.
    r"\b(?:ich|mich|mir|mein\w*|i|me|my|mine|myself)\b"
    # A state of the home or something that was done there.
    rf"|\b{_HOME}\s+(?:\w+\s+){{0,2}}{_IS}\s+(?:\w+\s+){{0,3}}?"
    rf"{_STATE}{_NOW}"
    rf"|^\W*{_IT}\W*{_IS}\s+(?:\w+\s+){{0,2}}?{_STATE}{_NOW}"
    rf"|\b{_HOME}\b[^.!?]*\b(?:{_DONE})\b"
    rf"|\b(?:{_DONE})\b[^.!?]*\b{_HOME}\b"
    rf"|^\W*(?:{_DONE})\b"
    r"|^\W*(?:erledigt|fertig|geschafft|gemacht|gern|gerne|okay|ok|klar|done|sure|certainly|of\s+course|all\s+set"
    r"|consider\s+it\s+done|no\s+problem)\b"
    # Wants an answer: "Sag einfach Ja, wenn ...", "Just say yes and ...".
    r"|\b(?:sag|sage|antworte|say|reply|answer|tell)\b|\b(?:ja|yes|okay|bescheid)\b|\bmoechtest\s+du\b"
)


def usable(answer: str) -> str:
    """What Pebbo passes on of a provider's answer, or nothing if the model at home should answer.

    Whole sentences only, at most :data:`MAX_SENTENCES`. In doubt a sentence is left out.
    """
    kept: list[str] = []
    for sentence in split_sentences(clean_for_speech(split_emotion(answer)[1])):
        if sentence.endswith("?") or claims_action(sentence) or claims_to_eat(sentence) or promises(sentence):
            continue
        if _NOT_ABOUT_THE_WORLD.search(fold(sentence)):
            continue
        if len(kept) == MAX_SENTENCES or sum(map(len, kept)) + len(sentence) > MAX_ANSWER:
            break
        kept.append(re.sub(r"\s+(?=[.,;!])", "", sentence))
    return shorten(" ".join(kept))


_AGREES = frozenset(
    fold(
        """
        ja jawohl jep jo jup klar ok okay gern gerne sicher genau natuerlich passt einverstanden stimmt
        unbedingt perfekt super prima yes yeah yep sure please absolutely definitely exactly alright right
        """
    ).split()
)
# Together with these and with words that say nothing by themselves, "Ja" is still only a yes.
_ADDS_NOTHING = frozenset(
    fold(
        "mach mache machs tu tue los nur mal do go ahead it that them sie er ihn"
        " pebbo hey hallo danke merci thanks"
    ).split()
)
# With a yes in front and fewer telling words than this, such as "die Stehlampe", a sentence still only
# answers what was offered. A person who wants something done after all says it once more in full.
_OWN_WORDS = 3


def only_agrees(text: str) -> bool:
    """Whether a sentence only answers what was said before it: "Ja", "Okay, mach das", "Mach sie aus"."""
    words = re.findall(r"[^\W_]+", fold(text))
    said = [word for word in telling_words(words) if word not in _AGREES and word not in _ADDS_NOTHING]
    if not said:
        return True
    begins = next((word for word in words if word not in ("pebbo", "hey", "hallo")), "")
    return begins in _AGREES and len(said) < _OWN_WORDS


def _normal(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", fold(text)))


class Foreign:
    """Which answers of one conversation came from a provider."""

    def __init__(self, language: str = DEFAULT) -> None:
        self._mark, self._left_out = within(MARK, language), within(LEFT_OUT, language)
        # The person's message that was answered, the same object as in the conversation, and the answer.
        self._answers: list[tuple[Any, str]] = []

    def note(self, turn: Any, answer: str) -> None:
        self._answers = [*self._answers, (turn, answer)][-_KEPT:]

    def forget(self) -> None:
        self._answers = []

    def _sorted(self, messages: Sequence[Any]) -> Iterator[tuple[Any, str | None]]:
        """Each message, and the foreign answer if it belongs to one."""
        answer: str | None = None
        for message in messages:
            if not isinstance(message, dict):
                yield message, None
            elif message.get("role") == "user":
                answer = next((said for turn, said in self._answers if turn is message), None)
                yield message, None
            elif message.get("role") == "assistant":
                yield message, answer if answer is not None else self._repeated(message.get("content"))
            else:
                yield message, None

    def _repeated(self, content: Any) -> str | None:
        """The foreign answer that a message holds, wherever in the conversation it ended up."""
        if not isinstance(content, str):
            return None
        sentences = [_normal(sentence) for sentence in split_sentences(content)]
        for _turn, answer in self._answers:
            if any(len(sentence) > 10 and sentence in _normal(answer) for sentence in sentences):
                return answer
        return None

    def marked(self, messages: Sequence[Any]) -> list[Any]:
        """The conversation for the model at home that talks: foreign answers with their mark."""
        return [
            {**message, "content": f"{self._mark} {message.get('content')}"}
            if answer is not None
            else message
            for message, answer in self._sorted(messages)
        ]

    def left_out(self, messages: Sequence[Any]) -> list[Any]:
        """The conversation for everything that decides: nothing a provider wrote is in it.

        What Pebbo's tools said in the same breath stays if it can be told apart for sure.
        """
        result = []
        for message, answer in self._sorted(messages):
            if answer is not None:
                content = str(message.get("content"))
                rest = content.replace(answer, "", 1).strip() if answer and answer in content else ""
                message = {**message, "content": f"{self._left_out} {rest}".strip()}
            result.append(message)
        return result

    def just_answered(self, messages: Sequence[Any]) -> bool:
        """Whether the last message of the list follows a foreign answer."""
        before = list(self._sorted(messages))[:-1]
        for message, answer in reversed(before):
            if isinstance(message, dict) and message.get("role") in ("user", "assistant"):
                # Also when Pebbo was cut off before a word of the answer reached the conversation.
                return answer is not None or any(turn is message for turn, _said in self._answers)
        return False
