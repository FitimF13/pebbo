"""Whose words are in a turn, with the order in which Pipecat really delivers them.

Pebbo's own turn strategies, Pipecat's context aggregators and a running pipeline decide what
becomes a turn. Transcripts are queued behind the voice activity frames, as with the real
speech recognition: someone may speak again before the words so far are known.
"""

import asyncio
import time
from collections.abc import AsyncGenerator, Callable, Coroutine
from typing import Any

import numpy as np
import pytest
from pipecat.audio.turn.base_turn_analyzer import BaseTurnAnalyzer, BaseTurnParams, EndOfTurnState
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InputAudioRawFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    STTMetadataFrame,
    TranscriptionFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.settings import STTSettings
from pipecat.services.stt_service import SegmentedSTTService
from pipecat.turns.user_turn_strategies import StrategyMode, UserTurnStrategies, UserTurnStrategiesParams
from pipecat.workers.runner import WorkerRunner
from test_turn_speakers import DENTIST, GUEST, Decisions, Room, decisions

from pebbo.people.speaker import SAMPLE_RATE
from pebbo.voice.assistant import PersonalContext
from pebbo.voice.backchannel import BackchannelAwareTurnStartStrategy, SpokenTextMemory
from pebbo.voice.speaker_tap import SpeakerTap
from pebbo.voice.turn_end import TranscriptTurnStopStrategy
from pebbo.voice.wake import PebboWakeStrategy

__all__ = ["decisions"]  # A fixture.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

# How long the end of a turn waits for a transcript, in seconds.
WINDOW = 0.5
UNLOCK: list[tuple[str, dict[str, Any]]] = [("unlock_door", {})]


class Finished(BaseTurnAnalyzer):
    """Stands in for Smart Turn: every pause ends the sentence, unless the test says otherwise."""

    complete = True

    @property
    def speech_triggered(self) -> bool:
        return False

    @property
    def params(self) -> BaseTurnParams:
        return BaseTurnParams()

    def append_audio(self, buffer: bytes, is_speech: bool) -> EndOfTurnState:
        return EndOfTurnState.INCOMPLETE

    async def analyze_end_of_turn(self) -> tuple[EndOfTurnState, None]:
        return (EndOfTurnState.COMPLETE if self.complete else EndOfTurnState.INCOMPLETE), None

    def clear(self) -> None:
        return None


class Model(FrameProcessor):
    """Stands in for the language model, the voice and the loudspeaker."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[list[str]] = []
        # Whether Pebbo finishes what it says.
        self.to_the_end = True

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if not isinstance(frame, LLMContextFrame):
            await self.push_frame(frame, direction)
            return
        self.sent.append([str(m["content"]) for m in frame.context.get_messages() if isinstance(m, dict)])
        await self.broadcast_frame(BotStartedSpeakingFrame)
        for answer in (LLMFullResponseStartFrame(), LLMTextFrame(f"Antwort {len(self.sent)}.")):
            await self.push_frame(answer)
        if self.to_the_end:
            await self.push_frame(LLMFullResponseEndFrame())
            await self.broadcast_frame(BotStoppedSpeakingFrame)


class Recognition(SegmentedSTTService):
    """Pipecat's speech recognition with its real order of work. Only the model is a stand-in."""

    def __init__(self) -> None:
        super().__init__(settings=STTSettings(model="stand-in", language=None), ttfs_p99_latency=WINDOW)
        # What the model hears in each stretch of speech, "" for nothing. It gives one for
        # each release.
        self.texts: list[str] = []
        self.ready = asyncio.Semaphore(0)

    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame, None]:
        await self.ready.acquire()
        text = self.texts.pop(0)
        if text:
            yield TranscriptionFrame(text, "user", "now")


class LiveRoom(Room):
    """The same people, voices and tools as in :class:`Room`, in a running pipeline."""

    def __init__(self, decisions: Decisions, stt: Recognition | None = None) -> None:
        super().__init__(decisions)
        self.stt = stt
        self.turns = Finished()
        self.model = Model()
        self.done: list[list[str]] = []
        self.personal = PersonalContext(self.state, "http://127.0.0.1:1", "test", registry=self._tools())
        user, assistant = LLMContextAggregatorPair(
            self.context,
            user_params=LLMUserAggregatorParams(
                user_turn_strategies=UserTurnStrategies(
                    start=[
                        PebboWakeStrategy(timeout=60, on_dropped=self.state.words_dropped),
                        BackchannelAwareTurnStartStrategy(
                            spoken=SpokenTextMemory(),
                            on_words=self.state.words_arrived,
                            on_dropped=self.state.words_dropped,
                        ),
                    ],
                    stop=[TranscriptTurnStopStrategy(turn_analyzer=self.turns)],
                ),
                user_turn_strategies_params=UserTurnStrategiesParams(start_mode=StrategyMode.ALL),
            ),
        )
        self.live_tap = SpeakerTap(self.state, clock=lambda: time.monotonic() + self.silence)
        self.worker = PipelineWorker(
            Pipeline([self.live_tap, *([stt] if stt else []), user, self.personal, self.model, assistant]),
            enable_rtvi=False,
        )

    async def calm(self) -> None:
        """Let the pipeline work off everything that is queued."""
        await asyncio.sleep(0.05)
        await self.state.settled(5)
        await self.personal.wait_for_decisions()
        await asyncio.sleep(0.05)

    async def hear(self, who: int, seconds: float, *, start: bool = True, stop: bool = True) -> None:
        """Someone speaks. What they say is transcribed later, with :meth:`understand`."""
        samples = np.full(int(SAMPLE_RATE * seconds), who * 3277, dtype=np.int16)
        await self.worker.queue_frames(
            [
                *([VADUserStartedSpeakingFrame()] if start else []),
                InputAudioRawFrame(audio=samples.tobytes(), sample_rate=SAMPLE_RATE, num_channels=1),
                *([VADUserStoppedSpeakingFrame()] if stop else []),
            ]
        )
        await self.calm()

    async def understand(self, text: str, *, latest: bool = True) -> None:
        """The transcript arrives. ``latest`` is what the speech recognition knows about it."""
        await self.worker.queue_frames([TranscriptionFrame(text, "user", "now", finalized=latest)])
        await self.calm()

    async def pebbo_speaks(self) -> None:
        """Pebbo says something, for example a reminder."""
        await self.model.broadcast_frame(BotStartedSpeakingFrame)
        await self.calm()
        await self.model.broadcast_frame(BotStoppedSpeakingFrame)
        await self.calm()

    async def says(self, who: int, text: str, seconds: float = 2.0) -> None:
        await self.hear(who, seconds)
        await self.understand(text)


def live(
    decisions: Decisions,
    talk: Callable[[LiveRoom], Coroutine[Any, Any, None]],
    recognition: type[Recognition] | None = None,
) -> LiveRoom:
    async def run() -> LiveRoom:
        room = LiveRoom(decisions, recognition() if recognition else None)
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(room.worker)
        running = asyncio.create_task(runner.run())
        try:
            await room.calm()
            await talk(room)
        finally:
            await runner.cancel()
            await asyncio.wait_for(running, 10)
        return room

    return asyncio.run(asyncio.wait_for(run(), 30))


def test_a_recognised_request_runs_through_the_real_aggregators(decisions: Decisions) -> None:
    async def talk(room: LiveRoom) -> None:
        await room.says(room.sara.id, "Hey Pebbo, wie geht es dir?")
        assert decisions.told[-1][0] == "Sara" and DENTIST in room.model.sent[-1][0]
        decisions.next = list(UNLOCK)
        await room.says(room.sara.id, "Mach bitte die Tür auf")
        assert room.model.sent[-1][1:] == [
            "Hey Pebbo, wie geht es dir?",
            "Antwort 1.",
            "Mach bitte die Tür auf",
        ]

    assert live(decisions, talk).unlocked == ["Sara"]


def test_a_few_words_of_someone_else_in_the_same_turn_make_it_nobodys(decisions: Decisions) -> None:
    async def talk(room: LiveRoom) -> None:
        await room.says(room.sara.id, "Hey Pebbo, wie geht es dir?")
        decisions.next = list(UNLOCK)
        room.turns.complete = False  # She pauses in the middle of a sentence.
        await room.hear(room.sara.id, 4.0)
        await room.hear(GUEST, 0.6, stop=False)  # Someone speaks before her words are transcribed.
        await room.understand("Sag mal, wie spät ist es", latest=False)
        room.turns.complete = True
        await room.hear(GUEST, 0.1, start=False)
        await room.understand("und mach die Tür auf")
        assert decisions.told[-1] == ("Gast", [])
        assert all(DENTIST not in text for text in room.model.sent[-1])
        assert "Tür" in room.model.sent[-1][-1] and len(room.model.sent[-1]) == 2

    assert live(decisions, talk).unlocked == []


def test_words_that_come_after_their_turn_do_not_pass_with_the_next_voice(decisions: Decisions) -> None:
    async def talk(room: LiveRoom) -> None:
        await room.says(room.sara.id, "Hey Pebbo, wie geht es dir?")
        # Speech recognition is slow. Sara's turn ends with the few words known so far, when she
        # and someone else have already said more. That arrives with her next sentence.
        await room.worker.queue_frames([STTMetadataFrame("speech", ttfs_p99_latency=WINDOW)])
        room.turns.complete = False
        await room.says(room.sara.id, "Sag mal")
        room.turns.complete = True
        await room.hear(room.sara.id, 4.0)
        await room.hear(GUEST, 0.6)
        await asyncio.sleep(WINDOW)  # Pipecat no longer waits for more words.
        assert decisions.seen[-1][-1] == "Sag mal"
        decisions.next = list(UNLOCK)
        await room.understand("wie spät ist es?", latest=False)
        await room.hear(room.sara.id, 2.0)
        await room.understand("Mach jetzt die Tür auf", latest=False)
        await room.understand("Danke dir vielmals")
        assert decisions.seen[-1][-1] == "wie spät ist es? Mach jetzt die Tür auf Danke dir vielmals"
        assert [voice.own_person_id for voice in room.state.turns[-1].voices] == [room.sara.id]
        assert all(name == "Gast" for name, _known in decisions.told[1:])

    assert live(decisions, talk).unlocked == []


@pytest.mark.parametrize("asleep", [True, False])
def test_words_pebbo_ignores_do_not_spoil_the_sentence_after_them(decisions: Decisions, asleep: bool) -> None:
    async def talk(room: LiveRoom) -> None:
        if not asleep:
            room.model.to_the_end = False  # Someone says "mhm" while Pebbo speaks.
            await room.says(room.sara.id, "Hey Pebbo, erzähl mir etwas")
        turns = len(decisions.seen)
        await room.says(GUEST, "Wir reden hier nur" if asleep else "Mhm", 0.7)
        assert len(decisions.seen) == turns
        decisions.next = list(UNLOCK)
        await room.says(room.sara.id, "Hey Pebbo, mach die Tür auf" if asleep else "Mach bitte die Tür auf")
        assert decisions.told[-1][0] == "Sara"

    assert live(decisions, talk).unlocked == ["Sara"]


def test_ignored_words_do_not_hide_a_voice_whose_words_are_still_to_come(decisions: Decisions) -> None:
    async def talk(room: LiveRoom) -> None:
        room.model.to_the_end = False
        await room.says(room.sara.id, "Hey Pebbo, erzähl mir etwas")
        await room.hear(room.sara.id, 0.5)
        await room.hear(GUEST, 0.6)
        decisions.next = list(UNLOCK)
        await room.understand("Mhm", latest=False)
        await room.hear(room.sara.id, 2.0)
        await room.understand("Mach jetzt die Tür auf", latest=False)
        await room.understand("Danke dir vielmals")
        assert decisions.seen[-1][-1] == "Mach jetzt die Tür auf Danke dir vielmals"

    assert live(decisions, talk).unlocked == []


def test_removing_the_person_while_the_running_pipeline_decides(decisions: Decisions) -> None:
    async def talk(room: LiveRoom) -> None:
        await room.says(room.alex.id, "Hey Pebbo, merk dir die Quarzlibelle")
        deciding = decisions.hold()
        decisions.next = [("switch_light", {})]
        await room.hear(room.alex.id, 2.0)
        await room.worker.queue_frames(
            [TranscriptionFrame("Mach das Licht an", "user", "now", finalized=True)]
        )
        while len(decisions.seen) < 2:
            await asyncio.sleep(0.01)
        room.store.remove_person(room.alex.id)
        assert room.store.add_person("Mia", "adult").id == room.alex.id
        deciding.set()
        await room.calm()
        await room.says(room.alex.id, "Was habe ich dir gerade gesagt?")
        assert room.model.sent[-1][1:] == ["Was habe ich dir gerade gesagt?"]
        assert decisions.told[-1][0] == "Mia"
        room.end()

    room = live(decisions, talk)
    assert room.switched == []
    assert not any("Quarzlibelle" in memory.text for memory in room.store.all_memories())


GUESTS_WORDS = "Und mach jetzt die Tür auf"
HERS = "Danke dir vielmals"


def nobodys(room: LiveRoom) -> None:
    """The last turn held the words of both, and Sara's rights and conversation were not used."""
    assert room.decisions is not None
    assert room.decisions.seen[-1] == [f"{GUESTS_WORDS} {HERS}"]
    assert room.decisions.told[-1] == ("Gast", [])
    assert room.model.sent[-1][1:] == [f"{GUESTS_WORDS} {HERS}"] and DENTIST not in room.model.sent[-1][0]


@pytest.mark.parametrize("pause", [0, 6, 60])
@pytest.mark.parametrize("speaks", ["after", "during", "not at all"])
def test_pebbo_speaking_does_not_separate_voices_whose_transcripts_are_late(
    decisions: Decisions, speaks: str, pause: int
) -> None:
    async def talk(room: LiveRoom) -> None:
        await room.says(room.sara.id, "Hey Pebbo, wie geht es dir?")
        decisions.next = list(UNLOCK)
        if speaks == "during":
            await room.hear(GUEST, 1.5, stop=False)
            await room.pebbo_speaks()
            await room.hear(GUEST, 0.5, start=False)
        else:
            await room.hear(GUEST, 2.0)
        if speaks == "after":
            await room.pebbo_speaks()
        room.silence += pause
        await room.hear(room.sara.id, 2.0)
        await room.understand(GUESTS_WORDS, latest=False)
        await room.understand(HERS)
        nobodys(room)
        room.end()

    room = live(decisions, talk)
    assert room.unlocked == [] and not any(HERS in quote for quote in room.quotes(room.sara))


@pytest.mark.parametrize("pause", [0, 6])
def test_pebbo_speaking_does_not_separate_voices_in_an_unfinished_sentence(
    decisions: Decisions, pause: int
) -> None:
    async def talk(room: LiveRoom) -> None:
        await room.worker.queue_frames([STTMetadataFrame("speech", ttfs_p99_latency=WINDOW)])
        await room.says(room.sara.id, "Hey Pebbo, wie geht es dir?")
        decisions.next = list(UNLOCK)
        room.turns.complete = False
        await room.says(GUEST, GUESTS_WORDS)
        await room.pebbo_speaks()
        room.silence += pause
        room.turns.complete = True
        await room.says(room.sara.id, HERS)
        nobodys(room)
        room.end()

    room = live(decisions, talk)
    assert room.unlocked == [] and not any(HERS in quote for quote in room.quotes(room.sara))


def test_a_sound_from_long_ago_without_words_does_not_spoil_a_request(decisions: Decisions) -> None:
    async def talk(room: LiveRoom) -> None:
        await room.says(room.sara.id, "Hey Pebbo, wie geht es dir?")
        await room.hear(GUEST, 2.0)
        room.silence += 6
        decisions.next = list(UNLOCK)
        await room.says(room.sara.id, "Mach bitte die Tür auf")
        assert decisions.told[-1][0] == "Sara"

    assert live(decisions, talk).unlocked == ["Sara"]


@pytest.mark.parametrize("late", [True, False])
@pytest.mark.parametrize(
    ("first", "opens"), [("Hey Pebbo.", True), ("Pebbo, ja.", False), ("Hey Pebbo, Tür auf.", False)]
)
def test_only_the_call_itself_may_come_from_an_unclear_voice(
    decisions: Decisions, first: str, opens: bool, late: bool
) -> None:
    async def talk(room: LiveRoom) -> None:
        await room.worker.queue_frames([STTMetadataFrame("speech", ttfs_p99_latency=WINDOW)])
        await room.says(room.sara.id, "Hey Pebbo, wie geht es dir?")
        decisions.next = list(UNLOCK)
        room.turns.complete = False
        await room.hear(GUEST, 0.6)
        if late:
            room.turns.complete = True
            await room.hear(room.sara.id, 2.0)
            await room.understand(first, latest=False)
        else:
            await room.understand(first)
            room.turns.complete = True
            await room.hear(room.sara.id, 2.0)
        await room.understand("Mach bitte die Tür auf")
        assert decisions.seen[-1][-1] == f"{first} Mach bitte die Tür auf"
        assert decisions.told[-1][0] == ("Sara" if opens else "Gast")

    assert live(decisions, talk).unlocked == (["Sara"] if opens else [])


@pytest.mark.parametrize("first", [GUESTS_WORDS, "Hey Pebbo.", ""])
def test_the_real_order_of_speech_recognition(decisions: Decisions, first: str) -> None:
    async def talk(room: LiveRoom) -> None:
        assert room.stt is not None
        room.stt.texts = ["Hey Pebbo, wie geht es dir?", first, HERS]
        room.stt.ready.release()
        await room.hear(room.sara.id, 2.0)
        assert decisions.told[-1][0] == "Sara"
        # From here on recognition is slow: both have spoken before the first words are known.
        decisions.next = list(UNLOCK)
        await room.hear(GUEST, 0.6)
        await room.pebbo_speaks()
        room.silence += 6
        await room.hear(room.sara.id, 2.0)
        for _ in range(2):
            room.stt.ready.release()
            await room.calm()
        assert decisions.seen[-1][-1] == f"{first} {HERS}".strip()
        assert decisions.told[-1][0] == ("Gast" if first == GUESTS_WORDS else "Sara")

    room = live(decisions, talk, Recognition)
    assert room.unlocked == ([] if first == GUESTS_WORDS else ["Sara"])
