"""Tell interruptions from backchannels while Pebbo is speaking.

People say "mhm", "ja" or "genau" while listening. Those must not stop Pebbo. A stop word
or real content must stop it at once. Pebbo's own voice leaking into the microphone must be
ignored as well. "Warte mal" or "Moment" on its own stops Pebbo and lets the person go on,
without an answer.
"""

from __future__ import annotations

import enum
import re
import time
from collections import deque
from collections.abc import Callable

from loguru import logger
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InterimTranscriptionFrame,
    InterruptionFrame,
    TranscriptionFrame,
)
from pipecat.turns.user_start.base_user_turn_start_strategy import BaseUserTurnStartStrategy

from pebbo.voice.wake import is_sleep_command

BACKCHANNELS = frozenset(
    {
        "mhm",
        "mh",
        "hm",
        "hmm",
        "mm",
        "aha",
        "ah",
        "oh",
        "ja",
        "jaja",
        "jo",
        "genau",
        "okay",
        "ok",
        "klar",
        "stimmt",
        "richtig",
        "achso",
        "ach",
        "so",
        "cool",
        "super",
        "gut",
        "nice",
        "wow",
        "echt",
        "krass",
        "voll",
        "jep",
        "yes",
        "yeah",
        "mhmh",
        "uh",
        "äh",
        "ähm",
        "hmhm",
        "na",
    }
)
STOP_WORDS = frozenset(
    {"stopp", "stop", "halt", "warte", "moment", "ruhe", "still", "aufhören", "pause", "nein"}
)
# "Warte mal", "Moment bitte": Pebbo stops and listens. "Nein" is an answer, not a hold.
HOLD_WORDS = frozenset({"warte", "wart", "moment", "momentchen", "sekunde"})
_HOLD_FILLERS = frozenset({"mal", "bitte", "kurz", "eine", "einen", "ganz", "doch", "noch", "pebbo"})
_HOLD_MAX_WORDS = 4

_WORD = re.compile(r"[\wäöüß]+", re.IGNORECASE)


class Utterance(enum.Enum):
    """How a transcript heard while Pebbo speaks should be treated."""

    BACKCHANNEL = "backchannel"
    STOP = "stop"
    CONTENT = "content"
    ECHO = "echo"


def words(text: str) -> list[str]:
    """Split a transcript into lower-case words."""
    return [word.lower() for word in _WORD.findall(text)]


def is_hold_command(text: str) -> bool:
    """Whether a transcript only asks Pebbo to hold on, for example "Warte mal" or "Moment bitte"."""
    tokens = words(text)
    return (
        0 < len(tokens) <= _HOLD_MAX_WORDS
        and any(token in HOLD_WORDS for token in tokens)
        and all(token in HOLD_WORDS or token in _HOLD_FILLERS for token in tokens)
    )


def classify(text: str, recent_bot_words: set[str] | None = None) -> Utterance:
    """Classify a transcript that arrived while Pebbo was speaking.

    Args:
        text: The transcript.
        recent_bot_words: Words Pebbo spoke in the last seconds, to detect its own echo.
    """
    tokens = words(text)
    if not tokens:
        return Utterance.BACKCHANNEL
    if any(token in STOP_WORDS for token in tokens):
        return Utterance.STOP
    content = [token for token in tokens if token not in BACKCHANNELS]
    if not content:
        return Utterance.BACKCHANNEL
    if recent_bot_words and len(content) >= 2:
        overlap = sum(token in recent_bot_words for token in content) / len(content)
        if overlap >= 0.7:
            return Utterance.ECHO
    if len(content) >= 2:
        return Utterance.CONTENT
    return Utterance.BACKCHANNEL


class SpokenTextMemory:
    """Remembers what Pebbo said recently, to recognise its own voice as echo."""

    def __init__(self, window_seconds: float = 8.0) -> None:
        self._window = window_seconds
        self._entries: deque[tuple[float, str]] = deque()

    def add(self, text: str) -> None:
        now = time.monotonic()
        self._entries.append((now, text))
        self._forget(now)

    def recent_words(self) -> set[str]:
        self._forget(time.monotonic())
        return {word for _, text in self._entries for word in words(text)}

    def _forget(self, now: float) -> None:
        while self._entries and now - self._entries[0][0] > self._window:
            self._entries.popleft()


class BackchannelAwareTurnStartStrategy(BaseUserTurnStartStrategy):
    """Start a user turn from transcripts, ignoring backchannels and echo while Pebbo is busy.

    Pebbo counts as busy while it speaks and while it prepares a reply, which ends when it
    starts speaking or after ``reply_wait_seconds``. A plain "ja" outside that window is a
    real answer, for example to a question Pebbo asked.

    ``on_words`` runs for every transcript with its text, and ``on_dropped`` when its words are
    ignored. Both get whether it is of the latest speech, or someone has spoken again since.
    """

    def __init__(
        self,
        *,
        spoken: SpokenTextMemory,
        reply_wait_seconds: float = 8.0,
        on_words: Callable[[str, bool], None] | None = None,
        on_dropped: Callable[[bool], None] | None = None,
        **kwargs: object,
    ) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self._spoken = spoken
        self._reply_wait = reply_wait_seconds
        self._bot_speaking = False
        self._awaiting_reply_until = 0.0
        self._on_words = on_words
        self._on_dropped = on_dropped
        self._latest = False

    @property
    def busy(self) -> bool:
        return self._bot_speaking or time.monotonic() < self._awaiting_reply_until

    async def handle_user_turn_started(self) -> None:
        self._bot_speaking = False

    async def handle_user_turn_stopped(self) -> None:
        self._awaiting_reply_until = time.monotonic() + self._reply_wait

    async def process_frame(self, frame: Frame) -> None:
        if isinstance(frame, BotStartedSpeakingFrame):
            self._bot_speaking, self._awaiting_reply_until = True, 0.0
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self._bot_speaking = False
        elif isinstance(frame, TranscriptionFrame) and not isinstance(frame, InterimTranscriptionFrame):
            self._latest = frame.finalized
            if self._on_words is not None:
                self._on_words(frame.text, self._latest)
            await self._handle_transcription(frame.text)

    async def _drop(self) -> None:
        await self.trigger_reset_aggregation()
        if self._on_dropped is not None:
            self._on_dropped(self._latest)

    async def _handle_transcription(self, text: str) -> None:
        if is_sleep_command(text):
            await self._drop()  # PebboWakeStrategy ends the conversation.
            return
        if is_hold_command(text):
            # Pebbo stops talking or thinking and listens. Answering "Ich warte" would be odd.
            logger.debug("Hold on: Pebbo stops and listens")
            await self.broadcast_frame(InterruptionFrame)
            await self._drop()
            return
        if not self.busy:
            if words(text):
                await self.report_user_turn_started()
            return
        kind = classify(text, self._spoken.recent_words())
        logger.debug("Heard while busy: {}", kind.value)
        if kind in (Utterance.STOP, Utterance.CONTENT):
            await self.report_user_turn_started()
        else:
            await self._drop()
