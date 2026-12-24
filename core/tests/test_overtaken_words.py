"""Words that were sent as the newest, and are overtaken on their way by newer speech.

Pipecat's voice activity detection, speech recognition and queues run as in a conversation. The
detection is only slower than the audio for a while. Its frames go before transcripts, so someone
can start and even stop speaking before words that were known earlier are handled.
"""

import asyncio
from collections.abc import AsyncGenerator, Callable, Coroutine
from typing import Any

import numpy as np
import pytest
from pipecat.audio.vad.vad_analyzer import VADAnalyzer, VADState
from pipecat.frames.frames import (
    Frame,
    InputAudioRawFrame,
    STTMetadataFrame,
    TranscriptionFrame,
    VADUserStartedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.whisper.stt import WhisperSTTService
from pipecat.workers.runner import WorkerRunner
from test_turn_order import CALLED, HERS, UNLOCK, WINDOW, LiveRoom, Recognition, asks_again
from test_turn_speakers import DENTIST, GUEST, OTHER_GUEST, Decisions, decisions

from pebbo.people.speaker import SAMPLE_RATE
from pebbo.voice import floor, models
from pebbo.voice.models import SharedWhisperSTTService
from pebbo.voice.session import Voice
from pebbo.voice.speech_order import _SPEECH

__all__ = ["decisions"]  # A fixture.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

OPEN_IT = "Mach jetzt bitte die Tür auf"


class Ears(VADAnalyzer):
    """Pipecat's voice activity detection. Only the model that tells speech from silence is a stand-in."""

    def __init__(self) -> None:
        super().__init__(sample_rate=SAMPLE_RATE)
        self.slow = False
        self.look = asyncio.Semaphore(0)

    def num_frames_required(self) -> int:
        return 512

    def voice_confidence(self, buffer: bytes) -> float:
        return 0.0

    async def analyze_audio(self, buffer: bytes) -> VADState:
        if self.slow:
            await self.look.acquire()
        return VADState.SPEAKING if any(buffer) else VADState.QUIET


class SlowRecognition(Recognition):
    """Notes whether each transcript was of the newest speech when it was sent."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[tuple[str, bool]] = []

    async def push_frame(self, frame: Frame, direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
        await super().push_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):
            self.sent.append((frame.text, frame.finalized))


class BusyRoom(LiveRoom):
    """A running pipeline that hears only audio, as from a microphone."""

    def __init__(self, decisions: Decisions) -> None:
        self.recognition, self.ears = SlowRecognition(), Ears()
        super().__init__(decisions, self.recognition, self.ears)

    async def piece(self, who: int, seconds: float) -> None:
        samples = np.full(int(SAMPLE_RATE * seconds), who * 3277, dtype=np.int16)
        await self.worker.queue_frames(
            [InputAudioRawFrame(audio=samples.tobytes(), sample_rate=SAMPLE_RATE, num_channels=1)]
        )
        await asyncio.sleep(0.02)

    async def speaks(self, who: int, seconds: float = 2.0) -> None:
        """Someone speaks, and nothing is in the way."""
        await self.piece(who, 0.1)
        await self.piece(who, seconds)
        await self.piece(0, 0.1)
        await self.calm()

    async def recognised(self, text: str) -> None:
        self.recognition.texts.append(text)
        self.recognition.ready.release()
        await self.calm()

    async def asks(self, who: int, text: str) -> None:
        await self.speaks(who)
        await self.recognised(text)

    async def overtake(self, text: str, who: int, seconds: float = 2.0, *, stops: bool = True) -> None:
        """``text`` is sent as the newest words, and ``who`` speaks before it is handled."""
        turns, self.ears.slow = len(self.state.turns), True
        await self.piece(who, 0.1)
        await self.recognised(text)
        assert self.recognition.sent[-1] == (text, True)
        for level, length in [(who, 0.1), (who, seconds), (0, 0.1), (0, 0.1)][: 4 if stops else 1]:
            await self.piece(level, length)
            self.ears.look.release()
            await self.calm()
        assert len(self.state.turns) == turns and self.state._speaking is not stops
        self.ears.slow = False
        self.ears.look.release()
        await self.calm()


def busy(decisions: Decisions, talk: Callable[[BusyRoom], Coroutine[Any, Any, None]]) -> BusyRoom:
    async def run() -> BusyRoom:
        room = BusyRoom(decisions)
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(room.worker)
        running = asyncio.create_task(runner.run())
        try:
            await room.calm()
            await room.worker.queue_frames([STTMetadataFrame("speech", ttfs_p99_latency=WINDOW)])
            await talk(room)
        finally:
            await runner.cancel()
            await asyncio.wait_for(running, 10)
        return room

    return asyncio.run(asyncio.wait_for(run(), 30))


def everything_was_handled(room: BusyRoom, *texts: str) -> None:
    """All of these words reached a decision, so that nothing happened is not just being early."""
    assert room.decisions is not None
    seen = [text for conversation in room.decisions.seen for text in conversation]
    assert all(any(text in turn for turn in seen) for text in texts)


def is_voice(voice: Voice, who: int) -> bool:
    """Whether this stretch of speech was the voice of ``who``, a known person or a guest."""
    if voice.unknown_print is None:
        return voice.own_person_id == who
    return int(voice.unknown_print.argmax()) == who


def test_words_dropped_late_do_not_hide_the_voice_that_overtook_them(decisions: Decisions) -> None:
    async def talk(room: BusyRoom) -> None:
        room.model.to_the_end = False  # Someone says "mhm" while Pebbo speaks.
        await room.asks(room.sara.id, "Hey Pebbo, erzähl mir etwas")
        await room.speaks(room.sara.id, 0.5)
        decisions.next = list(UNLOCK)
        await room.overtake("Mhm", GUEST)
        await room.speaks(room.sara.id)
        await room.recognised(OPEN_IT)
        await room.recognised(HERS)
        await asyncio.sleep(WINDOW)
        await room.calm()
        assert decisions.seen[-1][-1] == f"{OPEN_IT} {HERS}"
        assert decisions.told[-1] == ("Gast", []) and DENTIST not in room.model.sent[-1][0]
        room.end()

    room = busy(decisions, talk)
    assert room.unlocked == [] and not any(OPEN_IT in quote for quote in room.quotes(room.sara))


def test_a_stop_that_was_overtaken_leaves_a_mark_for_the_words_after_it(decisions: Decisions) -> None:
    async def talk(room: BusyRoom) -> None:
        await room.asks(room.sara.id, "Hey Pebbo, wie geht es dir?")
        await room.speaks(room.sara.id)
        await room.overtake("Stopp", GUEST)
        assert room.wake.asleep and room.state.conversation == 1
        decisions.next = list(UNLOCK)
        await room.speaks(room.sara.id)
        await room.recognised(CALLED)
        await room.recognised(HERS)
        asks_again(room, f"{CALLED} {HERS}")
        room.end()

    room = busy(decisions, talk)
    assert room.unlocked == [] and not any(CALLED in quote for quote in room.quotes(room.sara))


@pytest.mark.parametrize("then", ["Stopp", HERS, "", None])
def test_nothing_is_done_while_a_stop_may_be_on_its_way(
    decisions: Decisions, monkeypatch: pytest.MonkeyPatch, then: str | None
) -> None:
    if not then:
        monkeypatch.setattr(floor, "TRANSCRIPT_SECONDS", 1.0)  # The words never come.

    async def talk(room: BusyRoom) -> None:
        await room.asks(room.sara.id, "Hey Pebbo, wie geht es dir?")
        await room.speaks(room.sara.id)
        decisions.next = [("switch_light", {})]
        await room.overtake("Mach bitte das Licht an", room.sara.id)
        assert room.switched == []
        if then is not None:
            await room.recognised(then)
        await asyncio.sleep(WINDOW if then else 2.0)
        await room.calm()
        assert room.wake.asleep is (then == "Stopp")

    assert busy(decisions, talk).switched == (["Sara"] if then == HERS else [])


@pytest.mark.parametrize("order", ["overtaken", "overtaken by the start", "sent after it"])
@pytest.mark.parametrize(("first", "second"), [("sara", GUEST), (GUEST, "sara"), (GUEST, OTHER_GUEST)])
def test_each_voice_keeps_its_own_words(
    decisions: Decisions, first: int | str, second: int | str, order: str
) -> None:
    async def talk(room: BusyRoom) -> None:
        one, two = (room.sara.id if who == "sara" else int(who) for who in (first, second))
        await room.asks(room.sara.id, "Hey Pebbo, wie geht es dir?")
        await room.speaks(one)
        decisions.next = list(UNLOCK)
        if order == "sent after it":
            await room.speaks(two)
            await room.recognised(OPEN_IT)
            assert room.recognition.sent[-1] == (OPEN_IT, False)
        else:
            await room.overtake(OPEN_IT, two, stops=order == "overtaken")
        if order == "overtaken by the start":
            await room.piece(0, 0.1)
            await room.calm()
        heard = [*room.state._late, *room.state._voices, *(v for t in room.state.turns for v in t.voices)]
        said = {voice.said: voice for voice in heard if voice.said is not None}
        assert is_voice(said[OPEN_IT], one)
        await room.recognised(HERS)
        await asyncio.sleep(WINDOW)
        await room.calm()
        everything_was_handled(room, OPEN_IT, HERS)
        room.end()

    room = busy(decisions, talk)
    assert first == "sara" or room.unlocked == []
    assert not any((HERS if first == "sara" else OPEN_IT) in quote for quote in room.quotes(room.sara))
    assert room.quotes(room.alex) == [] and room.store.voice_claims() == []


def test_a_name_that_was_overtaken_is_not_stored_with_the_next_voice(decisions: Decisions) -> None:
    async def talk(room: BusyRoom) -> None:
        await room.asks(room.sara.id, "Hey Pebbo, wie geht es dir?")
        await room.speaks(GUEST, 3.0)
        decisions.next = [("introduce", {"name": "Tom"})]
        await room.overtake("Ich bin Tom aus Bern", OTHER_GUEST, 3.0)
        await room.recognised(HERS)
        await asyncio.sleep(WINDOW)
        await room.calm()
        everything_was_handled(room, "Ich bin Tom aus Bern", HERS)

    assert busy(decisions, talk).store.voice_claims() == []


def test_pebbos_speech_recognition_says_which_speech_its_words_are_of(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[Frame] = []

    async def push(_self: FrameProcessor, frame: Frame, _direction: FrameDirection) -> None:
        sent.append(frame)

    async def segments(self: SharedWhisperSTTService, _audio: bytes) -> AsyncGenerator[Frame, None]:
        yield TranscriptionFrame(OPEN_IT, "user", "now")

    monkeypatch.setattr(models, "whisper_model", lambda *_arguments: None)
    monkeypatch.setattr(FrameProcessor, "push_frame", push)
    monkeypatch.setattr(WhisperSTTService, "run_stt", segments)

    async def run() -> None:
        stt = SharedWhisperSTTService(settings=SharedWhisperSTTService.Settings(model="stand-in"))
        first, second = VADUserStartedSpeakingFrame(), VADUserStartedSpeakingFrame()
        await stt._handle_user_started_speaking(first)
        await stt._handle_user_started_speaking(second)
        for stt._transcribing_segment in (1, 2):
            await stt._push_segment_frames(b"")
        words = [frame for frame in sent if isinstance(frame, TranscriptionFrame)]
        assert [frame.metadata[_SPEECH] for frame in words] == [first.id, second.id]
        assert [frame.finalized for frame in words] == [False, True]

    asyncio.run(run())
