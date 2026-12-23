"""Keep everyday answers to one or two sentences (decision 101).

The persona asks for short answers, but a small model still rambles now and then. This
filter ends an everyday answer after two sentences, in the voice conversation and in the
app chat. It leaves an answer whole when

- the person asked for more: a story, a recipe, an explanation, a list or what Pebbo knows,
- the question or the answer is about safety, such as fire, poison or an emergency.

It only sees what the language model writes. What tools read back and what Pebbo says on
its own, such as reminders, never passes through it. When in doubt it lets an answer run
long: a missing warning is worse than a sentence too many.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Any

from pipecat.frames.frames import (
    Frame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

MAX_SENTENCES = 2
# "Hoi!" or "Klar, gern!" opens an answer and does not count as one of its sentences.
_MIN_SENTENCE_WORDS = 3

_DETAIL = re.compile(
    r"ausführlich|\bdetail|\bgenauer\b|erklär|erläuter|beschreib|erzähl|geschichte|märchen|\bwitz|gedicht"
    r"|\blied|rezept|zutaten|anleitung|\bschritt|\bwie\s+(?:funktioniert|geht\s+das|macht\s+man)"
    r"|\bliste|aufzähl|\bzähl\b|\balle\b|\balles\s+(?:über|was|zu)\b|\bwelche"
    r"|\bwas\s+(?:weisst|weißt)\s+du\b|\btermine\b|\berinnerungen\b|zusammenfass|\bfass\b|\blies\b|vorles"
    r"|unterschied|vergleich|\btipps\b|\bideen\b|vorschläge|\bmehr\s+(?:dazu|darüber|davon|über|wissen|infos?)\b"
    r"|^\W*(?:und\s+|mach\s+|red\s+)?weiter\b|^\W*mehr\b",
    re.IGNORECASE,
)
_BRIEF = re.compile(
    r"\bin\s+(?:einem|zwei)\s+(?:satz|sätzen)\b|\bnicht\s+so\s+(?:ausführlich|lang)|\bkeine\s+details\b"
    r"|\b(?:nur|ganz|dich)\s+kurz\b|\bkurz\s+und\s+knapp\b",
    re.IGNORECASE,
)
# "Ja, bitte" after "Soll ich dir mehr dazu erzählen?" asks for the longer answer.
_AGREES = re.compile(r"^\W*(?:ja|gern|gerne|klar|bitte|unbedingt|okay|ok|sicher)\b", re.IGNORECASE)
_MAX_AGREEMENT_WORDS = 4
_SAFETY = re.compile(
    r"\bnotruf|\bnotfall|\bnotarzt|\brettung|feuer|\bbrenn|\bbrand|\brauch|\bpolizei|\bgift|vergift"
    r"|gefahr|gefähr|\bachtung\b|\bvorsicht|\bwarnung|\bgas\b|gasgeruch|kohlenmonoxid|\bstromschlag|explo"
    r"|erstick|atemnot|\bkeine\s+luft\b|bewusstlos|ohnmächtig|herzinfarkt|schlaganfall|allergi|verletz"
    r"|\bblut|verbrannt|verbrenn|verbrüh|verätz|suizid|selbstmord|\bumbringen\b|überdosis|medikament|tablette"
    r"|\bdosis\b|\barzt|\bärzt|\bspital|krankenhaus|\b(?:112|117|118|143|144|145)\b",
    re.IGNORECASE,
)
# The morning's offer of an overview of the day closes an answer (see ``pebbo.briefing``).
_KEEP_ENDING = re.compile(rf"{_SAFETY.pattern}|\büberblick", re.IGNORECASE)
_WORD = re.compile(r"\w+")
_CLOSING = "\"'»«“”)]*"
# A full stop after these does not end a sentence: "3. Januar", "z. B.", "Dr. Meier".
_ABBREVIATION = re.compile(
    r"(?:.*\d|\W*[a-zäöü]|dr|nr|st|bzw|ca|evtl|inkl|std|min|z\.b|d\.h|u\.a)\.", re.IGNORECASE
)


def ends_sentence(text: str) -> bool:
    """Whether ``text``, up to a space, is a finished sentence."""
    text = text.rstrip().rstrip(_CLOSING)
    if text.endswith(("!", "?", "…")):
        return True
    last = text.split()[-1:] or [""]
    return text.endswith(".") and not _ABBREVIATION.fullmatch(last[0])


def split_sentences(text: str) -> list[str]:
    """The sentences of a text, without cutting dates and abbreviations apart."""
    sentences: list[str] = []
    current: list[str] = []
    for word in text.split():
        current.append(word)
        if ends_sentence(word):
            sentences.append(" ".join(current))
            current = []
    return [*sentences, " ".join(current)] if current else sentences


def needs_full_answer(messages: Sequence[dict[str, Any]]) -> bool:
    """Whether the person's last message asks for more than a short answer, or is about safety."""
    turns = [
        m for m in messages if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)
    ]
    if not turns or turns[-1]["role"] != "user":
        return False
    said = turns[-1]["content"]
    if _SAFETY.search(said):
        return True
    if _BRIEF.search(said):
        return False
    if _DETAIL.search(said):
        return True
    offered = turns[-2]["content"] if len(turns) > 1 and turns[-2]["role"] == "assistant" else ""
    agrees = _AGREES.match(said) and len(_WORD.findall(said)) <= _MAX_AGREEMENT_WORDS
    last_offer = split_sentences(offered)[-1:] or [""]
    return bool(agrees and last_offer[0].endswith("?") and _DETAIL.search(last_offer[0]))


class ShortAnswer:
    """Ends one answer, arriving in pieces, after two sentences.

    The first two sentences pass at once, so nothing is spoken later than before. What
    follows is held back. If it turns out to be about safety, or to offer the morning's
    overview, all of it is let through.
    ``spoken`` returns what the honesty filter leaves of a sentence: a sentence that is
    dropped there does not use up one of the two.
    """

    def __init__(self, spoken: Callable[[str], str] = lambda sentence: sentence) -> None:
        self._spoken = spoken
        self.start(full=False)

    def start(self, *, full: bool) -> None:
        """Begin a new answer. A ``full`` answer passes unchanged."""
        self._full = full
        self._sentence = ""
        self._count = 0
        self._held = ""

    def feed(self, text: str) -> str:
        """The part of ``text`` that belongs to the answer, as far as it can be decided yet."""
        out: list[str] = []
        for char in text:
            if self._full:
                out.append(char)
            elif self._count >= MAX_SENTENCES:
                self._held += char
                if not char.isalnum():
                    out.append(self._release_if_needed())
            else:
                out.append(char)
                self._sentence += char
                if char.isspace():
                    self._end_of_word(newline=char == "\n")
        return "".join(out)

    def flush(self) -> str:
        """The end of the answer: a held warning or offer passes, everything else held is dropped."""
        rest = self._release_if_needed()
        self.start(full=False)
        return rest

    def _release_if_needed(self) -> str:
        if not _KEEP_ENDING.search(self._held):
            return ""
        held, self._held, self._full = self._held, "", True
        return held

    def _end_of_word(self, *, newline: bool) -> None:
        if _SAFETY.search(self._sentence):
            self._full = True
        elif newline or ends_sentence(self._sentence):
            sentence, self._sentence = self._sentence.strip(), ""
            if len(_WORD.findall(self._spoken(sentence))) >= _MIN_SENTENCE_WORDS:
                self._count += 1


def shorten(answer: str, messages: Sequence[dict[str, Any]]) -> str:
    """A whole answer to the last of ``messages``, as :class:`ShortAnswer` does for a streamed one."""
    short = ShortAnswer()
    short.start(full=needs_full_answer(messages))
    return (short.feed(answer) + short.flush()).strip()


class ShortAnswerFilter(FrameProcessor):
    """Keeps the language model's streamed answer short before it is spoken.

    Sits before speech synthesis. Text the system says itself (``TTSSpeakFrame``), such as
    a tool's read-back or a reminder, passes unchanged.
    """

    def __init__(
        self,
        conversation: Callable[[], Sequence[dict[str, Any]]],
        spoken: Callable[[str], str] = lambda sentence: sentence,
    ) -> None:
        super().__init__()
        self._conversation = conversation
        self._short = ShortAnswer(spoken)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMFullResponseStartFrame):
            self._short.start(full=needs_full_answer(self._conversation()))
        elif isinstance(frame, InterruptionFrame):
            self._short.start(full=False)
        elif isinstance(frame, LLMFullResponseEndFrame):
            rest = self._short.flush()
            if rest:
                await self.push_frame(LLMTextFrame(rest), direction)
        elif isinstance(frame, LLMTextFrame) and direction == FrameDirection.DOWNSTREAM:
            frame.text = self._short.feed(frame.text)
            if not frame.text:
                return
        await self.push_frame(frame, direction)
