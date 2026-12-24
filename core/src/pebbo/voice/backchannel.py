"""Tell interruptions from backchannels while Pebbo is speaking or still acting.

People say "mhm", "ja" or "genau" while listening. Those must not stop Pebbo. A stop word
or real content must stop it at once. Pebbo's own voice leaking into the microphone must be
ignored as well. "Warte mal" or "Moment" on its own stops Pebbo and lets the person go on,
without an answer.

Pebbo can have finished its answer while its tools still run or their confirmation is still to
come (decision 100). A "mhm" or "danke" then must not cancel what the person just asked for, so
until that is done it is told apart in the same way.
"""

from __future__ import annotations

import enum
import re
import time
from collections import deque

from loguru import logger
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InterimTranscriptionFrame,
    InterruptionFrame,
    TranscriptionFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.turns.user_start.base_user_turn_start_strategy import BaseUserTurnStartStrategy

from pebbo.voice.floor import Floor
from pebbo.voice.speaker_tap import JOIN_SECONDS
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
        "danke",
        "dankeschön",
        "dank",
    }
)
STOP_WORDS = frozenset(
    {"stopp", "stop", "halt", "warte", "moment", "ruhe", "still", "aufhören", "pause", "nein"}
)
# These stop Pebbo when nothing else is said: "Falsch!" is a stop, "Das ist nicht schlecht" is not.
LONE_STOP_WORDS = frozenset({"nicht", "falsch", "abbrechen", "abbruch", "nee", "nö", "lass"})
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
    if all(token in LONE_STOP_WORDS for token in content):
        return Utterance.STOP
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
    starts speaking or after ``reply_wait_seconds``. It also is while the last turn's tools
    still run or their confirmation was not spoken yet (``Floor.owes``). A plain "ja" outside
    that window is a real answer, for example to a question Pebbo asked.

    The strategy is the first to see speech and to know what was said, so it keeps the
    :class:`Floor` up to date.

    A person's turn can have several parts, each with its own transcript. Once it holds something
    they said, a short word or echo after it no longer clears it: what was said before belongs to
    it, also while the turn before is still being worked on. "Stopp" and "Warte mal" still do.

    A single other word such as "Morgen", said while Pebbo is busy, starts no turn and does not cut
    Pebbo off. Its text is dropped: it may be someone else's, or about something Pebbo had not asked
    yet. But it may also change what comes next ("Morgen ... mach das Küchenlicht an"). So the turn
    after it is marked as missing a word (``Floor.word_missing``), and nothing is done for it. The mark
    ends with a stop, or with a silence after which speech is a new utterance (``JOIN_SECONDS``).

    ``ends_speech`` is for a conversation without the wake phrase:
    the wake strategy, which otherwise interrupts Pebbo on "Stopp", is not there.
    """

    def __init__(
        self,
        *,
        spoken: SpokenTextMemory,
        reply_wait_seconds: float = 8.0,
        floor: Floor | None = None,
        ends_speech: bool = False,
        **kwargs: object,
    ) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self._spoken = spoken
        self._floor = floor or Floor()
        self._ends_speech = ends_speech
        self._reply_wait = reply_wait_seconds
        self._bot_speaking = False
        self._awaiting_reply_until = 0.0
        # Whether a turn is open, and whether something the person said in it is kept.
        self._turn_open = self._turn_has_words = False
        # Whether a single word was dropped that may belong to what is said next, and when the
        # last speech ended.
        self._word_dropped = False
        self._speech_ended = 0.0

    @property
    def busy(self) -> bool:
        return (
            self._bot_speaking
            or time.monotonic() < self._awaiting_reply_until
            or self._floor.owes()
            or self._floor.late
        )

    async def handle_user_turn_started(self) -> None:
        self._bot_speaking, self._turn_open = False, True
        self._floor.word_missing, self._word_dropped = self._word_dropped, False

    async def handle_user_turn_stopped(self) -> None:
        self._turn_open = self._turn_has_words = False
        self._awaiting_reply_until = time.monotonic() + self._reply_wait

    async def process_frame(self, frame: Frame) -> None:
        if isinstance(frame, BotStartedSpeakingFrame):
            self._bot_speaking, self._awaiting_reply_until = True, 0.0
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self._bot_speaking = False
        elif isinstance(frame, VADUserStartedSpeakingFrame):
            if time.monotonic() - self._speech_ended > JOIN_SECONDS:
                self._word_dropped = False
            self._floor.speech_started()
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self._speech_ended = time.monotonic()
            self._floor.speech_stopped()
        elif isinstance(frame, TranscriptionFrame) and not isinstance(frame, InterimTranscriptionFrame):
            try:
                await self._handle_transcription(frame.text)
            finally:
                # Only now: whoever waits for these words goes on as soon as they are understood.
                self._floor.transcribed(last=frame.finalized)

    async def _handle_transcription(self, text: str) -> None:
        if is_sleep_command(text):
            self._floor.cut(stop=True)
            if self._ends_speech:
                await self.broadcast_frame(InterruptionFrame)
            await self._start_afresh()  # PebboWakeStrategy ends the conversation.
            return
        if is_hold_command(text):
            # Pebbo stops talking or thinking and listens. Answering "Ich warte" would be odd.
            logger.debug("Hold on: Pebbo stops and listens")
            self._floor.cut(stop=True)
            await self.broadcast_frame(InterruptionFrame)
            await self._start_afresh()
            return
        if not self.busy:
            if words(text):
                await self._keep_words()
            return
        spoken = self._spoken.recent_words()
        kind = classify(text, spoken)
        logger.debug("Heard while busy: {}", kind.value)
        if kind in (Utterance.STOP, Utterance.CONTENT):
            self._floor.cut(stop=kind is Utterance.STOP)
            await self._keep_words()
        elif not self._turn_has_words:
            if kind is Utterance.BACKCHANNEL and not BACKCHANNELS.union(spoken).issuperset(words(text)):
                self._word_dropped = True
            await self.trigger_reset_aggregation()

    async def _keep_words(self) -> None:
        """Start a turn with what was said, or go on with the one that is open."""
        await self.report_user_turn_started()
        self._turn_has_words = self._turn_open
        if self._turn_open and self._word_dropped:
            # Dropped after a stop had emptied the turn that is still open.
            self._floor.word_missing, self._word_dropped = True, False

    async def _start_afresh(self) -> None:
        """The person wants Pebbo to stop, so nothing said before belongs to what comes next."""
        self._turn_has_words = self._word_dropped = False
        if self._turn_open:
            self._floor.word_missing = False
        await self.trigger_reset_aggregation()
