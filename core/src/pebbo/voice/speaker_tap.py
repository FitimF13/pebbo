"""Collect the audio of each utterance and identify who spoke it."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

import numpy as np
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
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
_JOIN_SECONDS = 5.0


class SpeakerTap(FrameProcessor):
    """Passes all frames on and hands the speech of each user turn to speaker identification.

    A turn often arrives in several short segments ("Hey Pebbo" ... "ich bin Sara"). Short
    segments give weak voice fingerprints, so all segments since Pebbo last spoke are
    identified together, as long as no longer silence lies between them. Audio that was too
    short to identify is kept for the next turn. A segment that follows others is also
    identified on its own, so a second voice is not taken for the first.
    """

    def __init__(self, state: ConversationState, clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__()
        self._state = state
        self._clock = clock
        self._chunks: list[np.ndarray] = []
        # The newest stretch of speech on its own.
        self._stretch: list[np.ndarray] = []
        self._pre_roll: deque[np.ndarray] = deque()
        self._rate = SAMPLE_RATE
        self._collecting = False
        # The turn count when the collected audio began.
        self._since = state.turn_count
        # Whether the collected audio holds earlier stretches of speech, and when the last one ended.
        self._joined = False
        self._stopped_at = 0.0

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, BotStartedSpeakingFrame):
            if self._collected() >= self._rate * MIN_SECONDS:
                self._chunks = []
                self._since = self._state.turn_count
                self._joined = False
        elif isinstance(frame, VADUserStartedSpeakingFrame) and not self._collecting:
            self._collecting = True
            if self._chunks and self._clock() - self._stopped_at > _JOIN_SECONDS:
                self._chunks = []
            self._joined = bool(self._chunks)
            if not self._chunks:
                self._since = self._state.turn_count
            self._stretch = list(self._pre_roll)
            self._chunks.extend(self._pre_roll)
            self._pre_roll.clear()
        elif isinstance(frame, VADUserStoppedSpeakingFrame) and self._collecting:
            self._collecting = False
            self._stopped_at = self._clock()
            samples = self._samples(self._chunks)
            if len(samples):
                self._state.identify_in_background(
                    samples,
                    fresh=self._since == self._state.turn_count,
                    alone=self._samples(self._stretch) if self._joined else None,
                )
            self._stretch = []
        elif isinstance(frame, InputAudioRawFrame):
            self._rate = frame.sample_rate
            self._add(np.frombuffer(frame.audio, dtype=np.int16))
        await self.push_frame(frame, direction)

    def _add(self, chunk: np.ndarray) -> None:
        if self._collecting:
            for chunks in (self._chunks, self._stretch):
                chunks.append(chunk)
                while sum(len(c) for c in chunks) > self._rate * _MAX_SECONDS:
                    chunks.pop(0)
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
