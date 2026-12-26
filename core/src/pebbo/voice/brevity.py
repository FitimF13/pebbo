"""Leave out the pleasantries a small model likes to add to its answers (decision 101).

How long an answer gets is up to the persona. Code cannot tell whether a third sentence is
chatter or the warning that matters, so nothing is cut by length or topic. Only a few known
closing phrases such as "Wie kann ich dir helfen?" are dropped, and only at the very end of
an answer that already has two sentences. Everything else is always spoken and shown.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from pipecat.frames.frames import (
    Frame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

SENTENCES = 2
# "Hoi!" or "Klar, gern!" opens an answer and does not count as one of its sentences.
_MIN_SENTENCE_WORDS = 3
# Whole sentences only. A sentence with anything else in it is not a pleasantry.
_PLEASANTRY = re.compile(
    r"(?:(?:und|and|so)\s+)?(?:"
    r"(?:wie|womit|wobei)\s+kann\s+ich\s+(?:dir|euch)\s+(?:heute\s+|sonst\s+|noch\s+)*(?:weiter)?helfen"
    r"|was\s+kann\s+ich\s+(?:heute\s+|sonst\s+|noch\s+)*für\s+(?:dich|euch)\s+tun"
    r"|kann\s+ich\s+(?:dir|euch)\s+sonst\s+noch\s+(?:bei\s+)?(?:etwas\s+|was\s+|irgendwie\s+)?helfen"
    r"|kann\s+ich\s+sonst\s+noch\s+(?:etwas|was)\s+für\s+(?:dich|euch)\s+tun"
    r"|sonst\s+noch\s+(?:etwas|was)|was\s+gibt(?:['’]s|\s+es)\s+(?:sonst\s+)?neues"
    r"|sag\s+(?:mir\s+)?(?:einfach\s+)?bescheid|ich\s+bin\s+(?:immer\s+)?für\s+(?:dich|euch)\s+da"
    r"|(?:how|what)\s+(?:else\s+)?can\s+i\s+(?:help(?:\s+you)?(?:\s+with)?|do\s+for\s+you)(?:\s+today)?"
    r"|(?:is\s+there\s+)?any\s?thing\s+else(?:\s+i\s+can\s+(?:help(?:\s+you)?(?:\s+with)?|do\s+for\s+you))?"
    r"|(?:just\s+)?let\s+me\s+know(?:\s+if\s+you\s+need\s+(?:any\s?thing(?:\s+else)?|(?:any\s+)?(?:more\s+)?help))?"
    r"|(?:feel\s+free\s+to|just)\s+ask(?:\s+me)?|i['’]m\s+(?:always\s+)?here\s+(?:for\s+you|to\s+help)|what['’]s\s+new"
    r")\s*[.!?…]*",
    re.IGNORECASE,
)
_WORD = re.compile(r"\w+")
_CLOSING = "\"'»«“”)]*"
# A full stop after these does not end a sentence: "3. Januar", "z. B.", "Dr. Meier".
_ABBREVIATION = re.compile(
    r"(?:.*\d|\W*[a-zäöü]|dr|nr|st|bzw|ca|evtl|inkl|std|min|z\.b|d\.h|u\.a|mrs?|ms|prof|approx|e\.g|i\.e|[ap]\.m)\.",
    re.IGNORECASE,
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


class ShortAnswer:
    """Drops closing pleasantries from one answer that arrives in pieces.

    After the second sentence each sentence is held until it is complete, which is also when
    speech synthesis would start on it. A pleasantry stays held until something else follows.
    ``spoken`` returns what the honesty filter leaves of a sentence: a sentence that is
    dropped there does not count as one of the two.
    """

    def __init__(self, spoken: Callable[[str], str] = lambda sentence: sentence) -> None:
        self._spoken = spoken
        self.start()

    def start(self) -> None:
        """Begin a new answer."""
        self._count = 0
        self._sentence = ""
        self._pleasantries = ""

    def feed(self, text: str) -> str:
        """The part of ``text`` that belongs to the answer, as far as it can be decided yet."""
        out: list[str] = []
        for char in text:
            holding = self._count >= SENTENCES
            self._sentence += char
            if not holding:
                out.append(char)
            if char.isspace() and (char == "\n" or ends_sentence(self._sentence)):
                sentence, self._sentence = self._sentence, ""
                if holding:
                    out.append(self._release(sentence))
                elif len(_WORD.findall(self._spoken(sentence.strip()))) >= _MIN_SENTENCE_WORDS:
                    self._count += 1
        return "".join(out)

    def flush(self) -> str:
        """The end of the answer: held pleasantries are dropped, anything else passes."""
        rest = self._release(self._sentence) if self._count >= SENTENCES else ""
        self.start()
        return rest

    def _release(self, sentence: str) -> str:
        if not sentence.strip() or _PLEASANTRY.fullmatch(sentence.strip()):
            self._pleasantries += sentence
            return ""
        held, self._pleasantries = self._pleasantries, ""
        return held + sentence


def shorten(answer: str) -> str:
    """A whole answer without closing pleasantries, as :class:`ShortAnswer` does for a streamed one."""
    short = ShortAnswer()
    return (short.feed(answer) + short.flush()).strip()


class ShortAnswerFilter(FrameProcessor):
    """Drops closing pleasantries from the language model's streamed answer before it is spoken.

    Sits before speech synthesis. Text the system says itself (``TTSSpeakFrame``), such as
    a tool's read-back or a reminder, passes unchanged.
    """

    def __init__(self, spoken: Callable[[str], str] = lambda sentence: sentence) -> None:
        super().__init__()
        self._short = ShortAnswer(spoken)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, (LLMFullResponseStartFrame, InterruptionFrame)):
            self._short.start()
        elif isinstance(frame, LLMFullResponseEndFrame):
            rest = self._short.flush()
            if rest:
                await self.push_frame(LLMTextFrame(rest), direction)
        elif isinstance(frame, LLMTextFrame) and direction == FrameDirection.DOWNSTREAM:
            frame.text = self._short.feed(frame.text)
            if not frame.text:
                return
        await self.push_frame(frame, direction)
