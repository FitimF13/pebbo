"""Load speech models once per process and share them between conversations."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass, fields
from functools import lru_cache
from typing import Any

import numpy as np
import pipecat.services.pocket_tts.tts as pocket_tts_service
from faster_whisper import WhisperModel
from loguru import logger
from pipecat.frames.frames import (
    CancelFrame,
    EndFrame,
    Frame,
    TranscriptionFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.whisper.stt import WhisperSTTService
from pipecat.utils.time import time_now_iso8601
from pocket_tts import TTSModel

from pebbo.hardware import speech_model as speech_model  # Re-exported for the pipeline.
from pebbo.voice.wake import addresses_pebbo


class FastWhisperModel(WhisperModel):  # type: ignore[misc]
    """Whisper tuned for short spoken turns: greedy decoding and no carried-over context.

    Beam search (the default of five beams) roughly doubles the time per utterance and
    brings little for short, clear sentences.
    """

    def transcribe(self, audio: Any, **kwargs: Any) -> Any:
        kwargs.setdefault("beam_size", 1)
        kwargs.setdefault("condition_on_previous_text", False)
        return super().transcribe(audio, **kwargs)


@lru_cache(maxsize=4)
def whisper_model(name: str, device: str, compute_type: str) -> WhisperModel:
    return FastWhisperModel(name, device=device, compute_type=compute_type)


@lru_cache(maxsize=4)
def _pocket_tts_model(language: str, quantize: bool, temp: float | None) -> Any:
    kwargs: dict[str, Any] = {"language": language, "quantize": quantize}
    if temp is not None:
        kwargs["temp"] = temp
    return TTSModel.load_model(**kwargs)


class _CachedPocketTTSModel:
    """Stands in for ``pocket_tts.TTSModel`` inside Pipecat's service and caches loaded models."""

    @staticmethod
    def load_model(*, language: str, quantize: bool = False, temp: float | None = None) -> Any:
        return _pocket_tts_model(language, quantize, temp)


pocket_tts_service.TTSModel = _CachedPocketTTSModel  # type: ignore[attr-defined]


# A second look for the wake phrase only makes sense for short utterances.
_SECOND_LOOK_MAX_SECONDS = 8
# Whisper's encoder reads 30 seconds at a time: 3000 frames of 10 ms.
_ENCODER_FRAMES = 3000
# The pause between two passes that keep the GPU awake, and how long a sentence is kept up with.
_AWAKE_PAUSE_SECONDS = 0.8
_AWAKE_AT_MOST_SECONDS = 30.0

# The library's Whisper service writes every transcript into its log before anyone has sorted
# it. Its other lines only say that the model is being loaded.
logger.disable("pipecat.services.whisper.stt")


@dataclass(repr=False)
class HeardFrame(TranscriptionFrame):
    """What speech recognition made of a stretch of speech, before the conversation has sorted it.

    The microphone also hears Pebbo's own voice and people Pebbo does not answer. Wherever the
    frame is written out, for example in the pipeline's trace of the frames it passes on, it
    shows no text (decision 123).
    """

    def __str__(self) -> str:
        return f"{self.name}(user: {self.user_id}, language: {self.language}, timestamp: {self.timestamp})"

    __repr__ = __str__

    @classmethod
    def of(cls, frame: TranscriptionFrame) -> HeardFrame:
        """The same transcript, as a frame that does not show its text."""
        return cls(**{field.name: getattr(frame, field.name) for field in fields(frame) if field.init})


def wake_gpu(model: WhisperModel) -> None:
    """Run Whisper's encoder once over silence, so the GPU is at speed for the next sentence.

    A laptop GPU slows down within two seconds without work. On the reference PC the
    transcript of a sentence then took 0.63 s instead of 0.30 s. A shorter pass does not
    bring the GPU up to speed.
    """
    model.encode(np.zeros((model.model.n_mels, _ENCODER_FRAMES), dtype=np.float32))


class SharedWhisperSTTService(WhisperSTTService):
    """Whisper speech recognition that reuses an already loaded model.

    The name "Pebbo" is passed to Whisper as a hotword, which helps in most sentences. When
    the name is said quickly ("Hey Pebbo, merk dir ..."), Whisper sometimes drops it
    together with the greeting because of that same hotword. While Pebbo sleeps, an
    utterance that does not seem to address Pebbo is therefore transcribed a second time
    without the hotword before it is ignored.

    In a conversation the GPU is kept at speed while the person speaks (see :func:`wake_gpu`),
    because the transcript is needed the moment they stop. While Pebbo sleeps it is not, so
    talk in the room that is not meant for Pebbo costs no extra energy.
    """

    asleep: Callable[[], bool] | None = None
    keep_gpu_awake = False
    _awake: asyncio.Task[None] | None = None

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        if isinstance(frame, VADUserStartedSpeakingFrame):
            await self._keep_awake(True)
        elif isinstance(frame, (VADUserStoppedSpeakingFrame, EndFrame, CancelFrame)):
            await self._keep_awake(False)
        await super().process_frame(frame, direction)

    async def _keep_awake(self, speaking: bool) -> None:
        if self._awake is not None:
            await self.cancel_task(self._awake)
            self._awake = None
        in_conversation = self.asleep is None or not self.asleep()
        if speaking and self.keep_gpu_awake and in_conversation and self._model is not None:
            self._awake = self.create_task(self._stay_awake(self._model), "stay_awake")

    async def _stay_awake(self, model: WhisperModel) -> None:
        started = time.monotonic()
        while time.monotonic() - started < _AWAKE_AT_MOST_SECONDS:
            await asyncio.to_thread(wake_gpu, model)
            await asyncio.sleep(_AWAKE_PAUSE_SECONDS)

    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame, None]:
        frames = [frame async for frame in super().run_stt(audio)]
        transcripts = [frame for frame in frames if isinstance(frame, TranscriptionFrame)]
        text = transcripts[0].text if transcripts else ""
        logger.debug("Transcribed {:.1f} s of speech", len(audio) / 32_000)
        if self._needs_second_look(audio, text):
            plain = await asyncio.to_thread(self._transcribe_plain, audio)
            addressed = addresses_pebbo(plain)
            # Never the text: Pebbo sleeps, so whatever was said was not said to it.
            logger.debug("Second look for the wake phrase: {}", "found" if addressed else "not found")
            if addressed:
                if transcripts:
                    transcripts[0].text = plain
                else:
                    frames.append(TranscriptionFrame(plain, self._user_id, time_now_iso8601(), None))
        for frame in frames:
            if isinstance(frame, TranscriptionFrame):
                # Whether this is the transcript of the newest speech is not said here. The speech
                # library marks it where it passes the frame on, and only if no speech began since
                # (``SegmentedSTTService.push_frame``). Such a transcript ends the turn right away
                # instead of after the STT safety timeout (1 s), and ends the comparison with a
                # private announcement (decision 123). Left unmarked, both only take longer.
                frame = HeardFrame.of(frame)
            yield frame

    def _needs_second_look(self, audio: bytes, text: str) -> bool:
        if self.asleep is None or not self.asleep() or self._model is None:
            return False
        return len(audio) <= _SECOND_LOOK_MAX_SECONDS * 16_000 * 2 and not addresses_pebbo(text)

    def _transcribe_plain(self, audio: bytes) -> str:
        samples = np.frombuffer(audio, dtype=np.int16).astype(np.float32) / 32768.0
        segments, _ = self._model.transcribe(samples, language=self._settings.language)  # type: ignore[union-attr,attr-defined]
        return " ".join(segment.text.strip() for segment in segments)

    def _load(self) -> None:
        model_name = str(self._settings.model)  # type: ignore[attr-defined]
        self._model = whisper_model(model_name, self._device, self._compute_type)
        unsupported = self._unsupported_language()
        if unsupported:
            raise ValueError(unsupported)


def preload(whisper_name: str, whisper_device: str, whisper_compute_type: str, tts_language: str) -> None:
    """Load the speech models before the first conversation starts."""
    whisper_model(whisper_name, whisper_device, whisper_compute_type)
    _pocket_tts_model(tts_language, False, None)


def warm_up(speech: tuple[str, str, str], language: str, tts_language: str, voice: str) -> None:
    """Run speech recognition and speech synthesis once, on silence and one word.

    The first run of each is slow: on the reference PC the first transcription took over
    three seconds instead of 0.3, and the first synthesised word 0.8 instead of 0.3.
    """
    segments, _ = whisper_model(*speech).transcribe(np.zeros(16_000, dtype=np.float32), language=language)
    list(segments)  # Transcription is lazy and only runs when its segments are read.
    tts = _pocket_tts_model(tts_language, False, None)
    for _chunk in tts.generate_audio_stream(tts.get_state_for_audio_prompt(voice), "Hallo."):
        pass
