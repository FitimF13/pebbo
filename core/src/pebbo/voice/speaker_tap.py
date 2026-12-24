"""Collect the audio of each utterance and identify who spoke it."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from typing import Any

import numpy as np
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    CancelFrame,
    EndFrame,
    Frame,
    InputAudioRawFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from scipy.signal import resample_poly

from pebbo.people.speaker import MIN_SECONDS, SAMPLE_RATE
from pebbo.voice.session import ConversationState

_MAX_SECONDS = 20
# The voice activity detector reports speech only after it has heard some of it, and its
# frame travels back up the pipeline. Keep the audio just before the start as well.
_PRE_ROLL_SECONDS = 1.0
# Speech after a longer silence is a new utterance. Without this limit, what a person said a
# while ago would be identified together with what someone else says now, and sound like them.
JOIN_SECONDS = 5.0


class SpeakerTap(FrameProcessor):
    """Passes all frames on and hands the speech of each user turn to speaker identification.

    A turn often arrives in several short segments ("Hey Pebbo" ... "ich bin Sara"). Short
    segments give weak voice fingerprints, so all segments since Pebbo last spoke are
    identified together, as long as no longer silence lies between them. Audio that was too
    short to identify is kept for the next turn. That is a guess at who is speaking. A segment
    that follows others is also identified on its own, and only that counts as evidence, so a
    second voice is not taken for the first (decision 160). If it matches a person on its own,
    the guess follows it as well: what came before may be Pebbo's echo or words it dropped.

    Only speech that was heard completely shows who spoke (decision 151). A segment is never
    identified by a part of it: when Pebbo begins to speak in the middle of one, all of it is
    kept until it ends. A segment whose start no longer fits, during which a turn was handled
    or whose audio did not arrive is reported as incomplete.

    Whether Pebbo may say something private is decided per segment as well (``pebbo.delivery``):
    the conversation learns of a segment when it begins, and of how it ended in every case,
    also when the conversation ends in the middle of it.
    """

    def __init__(
        self, state: ConversationState, clock: Callable[[], float] = time.monotonic, **kwargs: Any
    ) -> None:
        super().__init__(**kwargs)
        self._state = state
        self._clock = clock
        self._chunks: list[np.ndarray] = []
        # The newest stretch of speech on its own.
        self._stretch: list[np.ndarray] = []
        # What the conversation gave for the stretch that is being spoken.
        self._ticket: int | None = None
        self._pre_roll: deque[np.ndarray] = deque()
        self._rate = SAMPLE_RATE
        self._collecting = False
        # The turn count when the collected audio and when the newest stretch began.
        self._since = state.turn_count
        self._stretch_since = state.turn_count
        # Whether the collected audio holds earlier stretches of speech, and when the last one ended.
        self._joined = False
        self._stopped_at = 0.0
        # Whether a long silence lies before the newest stretch.
        self._after_silence = False
        # Whether the start of the collected audio or of the newest stretch was dropped, and
        # how many pieces of audio arrived while the newest stretch was spoken.
        self._cut = False
        self._stretch_cut = False
        self._stretch_pieces = 0
        # How much of the newest stretch is speech, in samples, without the audio before its start.
        self._stretch_spoken = 0
        # Pebbo began to speak while someone was speaking.
        self._answered = False

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, VADUserStartedSpeakingFrame):
            self._state.newest_speech = frame.id
        if isinstance(frame, BotStartedSpeakingFrame):
            if self._collecting:
                # Dropping what was said so far would leave only the end of this stretch of
                # speech to be identified, and its start may be someone else's.
                self._answered = True
            else:
                self._start_over()
        elif isinstance(frame, VADUserStartedSpeakingFrame) and not self._collecting:
            self._collecting = True
            self._ticket = self._state.speech_began()
            # Measured, not taken from the collected audio: that is also emptied when Pebbo speaks.
            self._after_silence = self._clock() - self._stopped_at > JOIN_SECONDS
            if self._after_silence:
                self._chunks = []
            self._joined = bool(self._chunks)
            if not self._chunks:
                self._since, self._cut = self._state.turn_count, False
            self._stretch_since, self._stretch_cut, self._stretch_pieces = self._state.turn_count, False, 0
            self._stretch_spoken = 0
            self._stretch = list(self._pre_roll)
            self._chunks.extend(self._pre_roll)
            self._pre_roll.clear()
        elif isinstance(frame, VADUserStoppedSpeakingFrame) and self._collecting:
            self._collecting = False
            self._stopped_at = self._clock()
            turn = self._state.turn_count
            ticket, self._ticket = self._ticket, None
            self._state.identify_in_background(
                self._samples(self._chunks),
                fresh=not self._cut and self._since == turn,
                alone=self._samples(self._stretch) if self._joined else None,
                whole=bool(self._stretch_pieces) and not self._stretch_cut and self._stretch_since == turn,
                seconds=self._stretch_spoken / self._rate,
                after_silence=self._after_silence,
                ticket=ticket,
            )
            self._stretch = []
            if self._answered:
                self._start_over()
        elif isinstance(frame, (EndFrame, CancelFrame)):
            self._drop()
        elif isinstance(frame, InputAudioRawFrame):
            self._rate = frame.sample_rate
            self._add(np.frombuffer(frame.audio, dtype=np.int16))
        await self.push_frame(frame, direction)

    async def cleanup(self) -> None:
        await super().cleanup()
        self._drop()

    def _drop(self) -> None:
        """The conversation ends in the middle of a stretch of speech: nobody learns whose it was."""
        ticket, self._ticket = self._ticket, None
        if ticket is not None:
            self._state.speech_dropped(ticket)

    def _start_over(self) -> None:
        """Pebbo speaks: what was identified until now is not identified with later speech again."""
        self._answered = False
        if self._collected() >= self._rate * MIN_SECONDS:
            self._chunks = []
            self._since, self._cut = self._state.turn_count, False
            self._joined = False

    def _add(self, chunk: np.ndarray) -> None:
        if self._collecting:
            self._stretch_pieces += 1
            self._stretch_spoken += len(chunk)
            self._chunks.append(chunk)
            self._stretch.append(chunk)
            # What no longer fits is dropped from the start, and then the audio is no longer
            # all of what was said.
            while sum(len(c) for c in self._chunks) > self._rate * _MAX_SECONDS:
                self._chunks.pop(0)
                self._cut = True
            while sum(len(c) for c in self._stretch) > self._rate * _MAX_SECONDS:
                self._stretch.pop(0)
                self._stretch_cut = True
            return
        self._pre_roll.append(chunk)
        while sum(len(c) for c in self._pre_roll) > self._rate * _PRE_ROLL_SECONDS:
            self._pre_roll.popleft()

    def _collected(self) -> int:
        return sum(len(chunk) for chunk in self._chunks)

    def _samples(self, chunks: list[np.ndarray]) -> np.ndarray:
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        audio = np.concatenate(chunks).astype(np.float32) / 32768.0
        if self._rate != SAMPLE_RATE:
            audio = resample_poly(audio, SAMPLE_RATE, self._rate)
        return audio.astype(np.float32)
