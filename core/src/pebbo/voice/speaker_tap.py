"""Collect the audio of each utterance and identify who spoke it."""

from __future__ import annotations

from collections import deque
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


class SpeakerTap(FrameProcessor):
    """Passes all frames on and hands the speech of each user turn to speaker identification.

    A turn often arrives in several short segments ("Hey Pebbo" ... "ich bin Sara"). Short
    segments give weak voice fingerprints, so all segments since Pebbo last spoke are
    identified together. Audio that was too short to identify is kept for the next turn.

    Whether Pebbo may say something private is decided per stretch of speech instead
    (``pebbo.delivery``): the conversation learns of a stretch when it begins, and then gets
    the whole stretch on its own, also when Pebbo started to speak in the middle of it.
    """

    def __init__(self, state: ConversationState, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._state = state
        self._chunks: list[np.ndarray] = []
        # The newest stretch of speech alone, from its first sound on.
        self._stretch: list[np.ndarray] = []
        # What the conversation gave for the stretch that is being spoken.
        self._ticket: int | None = None
        # Whether the collected audio is exactly the newest stretch, and whether none of
        # that stretch had to be dropped.
        self._exact = True
        self._whole = True
        self._pre_roll: deque[np.ndarray] = deque()
        self._rate = SAMPLE_RATE
        self._collecting = False
        # The turn count when the collected audio began.
        self._since = state.turn_count

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, BotStartedSpeakingFrame):
            if self._collected() >= self._rate * MIN_SECONDS:
                self._chunks = []
                self._since = self._state.turn_count
                # What is collected from here on lacks the beginning of a running stretch.
                self._exact = False
        elif isinstance(frame, VADUserStartedSpeakingFrame) and not self._collecting:
            self._collecting = True
            self._ticket = self._state.speech_started()
            self._exact = not self._chunks
            self._whole = True
            if not self._chunks:
                self._since = self._state.turn_count
            self._stretch = list(self._pre_roll)
            self._chunks.extend(self._pre_roll)
            self._pre_roll.clear()
        elif isinstance(frame, VADUserStoppedSpeakingFrame) and self._collecting:
            self._collecting = False
            ticket, self._ticket = self._ticket, None
            samples = self._samples(self._chunks)
            if len(samples):
                self._state.identify_in_background(
                    samples,
                    fresh=self._since == self._state.turn_count,
                    ticket=ticket,
                    stretch=None if self._exact else self._samples(self._stretch),
                    whole=self._whole,
                )
            elif ticket is not None:
                self._state.speech_dropped(ticket)
            self._stretch = []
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
        self._collecting = False
        if ticket is not None:
            self._state.speech_dropped(ticket)

    def _add(self, chunk: np.ndarray) -> None:
        if self._collecting:
            self._chunks.append(chunk)
            self._stretch.append(chunk)
            while self._collected() > self._rate * _MAX_SECONDS:
                self._chunks.pop(0)
            while sum(len(part) for part in self._stretch) > self._rate * _MAX_SECONDS:
                self._stretch.pop(0)
                self._whole = False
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
