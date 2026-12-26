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
from number_reuse import give_numbers_again
from pipecat.audio.turn.base_turn_analyzer import BaseTurnAnalyzer, BaseTurnParams, EndOfTurnState
from pipecat.audio.vad.vad_analyzer import VADAnalyzer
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
from pipecat.turns.user_turn_strategies import StrategyMode, UserTurnStrategies, UserTurnStrategiesParams
from pipecat.workers.runner import WorkerRunner
from ports import silent_port
from test_turn_speakers import DENTIST, GUEST, OTHER_GUEST, SEASIDE, TENNIS, Decisions, Room, decisions
from voice_stage import _Marker

from pebbo.people.speaker import SAMPLE_RATE
from pebbo.store import QUOTED_SUMMARY
from pebbo.voice import turn_end
from pebbo.voice.assistant import PersonalContext
from pebbo.voice.backchannel import BackchannelAwareTurnStartStrategy, SpokenTextMemory
from pebbo.voice.floor import Floor
from pebbo.voice.speaker_tap import SpeakerTap
from pebbo.voice.speech_order import SpeechOrder, check_order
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


class End(FrameProcessor):
    """The last of the pipeline. Whatever comes here has passed all others."""

    def __init__(self) -> None:
        super().__init__()
        self.waiting: dict[int, asyncio.Event] = {}

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, _Marker):
            self.waiting.pop(frame.id).set()
        await self.push_frame(frame, direction)


class Recognition(SpeechOrder):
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

    def __init__(
        self, decisions: Decisions, stt: Recognition | None = None, ears: VADAnalyzer | None = None
    ) -> None:
        super().__init__(decisions)
        self.stt = stt
        self.turns = Finished()
        self.model = Model()
        self.sink = End()
        self.done: list[list[str]] = []
        self.floor = Floor()
        self.personal = PersonalContext(
            self.state,
            f"http://127.0.0.1:{silent_port()}",
            "test",
            registry=self._tools(),
            on_history_dropped=self._keep,
            floor=self.floor,
        )
        self.wake = PebboWakeStrategy(
            timeout=60,
            on_dropped=self.state.words_dropped,
            on_end=lambda: self.personal.end_conversation(self.context),  # As in ``run_conversation``.
        )
        user, assistant = LLMContextAggregatorPair(
            self.context,
            user_params=LLMUserAggregatorParams(
                vad_analyzer=ears,
                user_turn_strategies=UserTurnStrategies(
                    start=[
                        self.wake,
                        BackchannelAwareTurnStartStrategy(
                            spoken=SpokenTextMemory(),
                            floor=self.floor,
                            on_words=self.state.words_arrived,
                            on_dropped=self.state.words_dropped,
                        ),
                    ],
                    stop=[TranscriptTurnStopStrategy(turn_analyzer=self.turns)],
                ),
                user_turn_strategies_params=UserTurnStrategiesParams(start_mode=StrategyMode.ALL),
            ),
        )
        check_order(user, self.state)
        self.live_tap = SpeakerTap(self.state, clock=lambda: time.monotonic() + self.silence)
        after = (self.personal, self.model, assistant, self.sink)
        self.worker = PipelineWorker(
            Pipeline([self.live_tap, *([stt] if stt else []), user, *after]),
            enable_rtvi=False,
        )

    async def calm(self) -> None:
        """Let the pipeline work off everything that is queued."""
        for _ in range(4):
            await self.handled()
            await self.state.settled(5)
            await self.personal.wait_for_decisions()

    async def handled(self) -> None:
        """Wait until all processors have handled what was sent so far, however busy the machine is."""
        marker = _Marker()
        arrived = self.sink.waiting[marker.id] = asyncio.Event()
        await self.worker.queue_frames([marker])
        await asyncio.wait_for(arrived.wait(), 15)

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


async def until(done: Callable[[], bool]) -> None:
    async with asyncio.timeout(10):
        while not done():
            await asyncio.sleep(0.005)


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


def test_a_finished_decision_does_not_block_the_loop_before_its_callback_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def run() -> None:
        personal = Room().personal
        finished = asyncio.create_task(asyncio.sleep(0))
        await finished
        personal._background.add(finished)
        finished.add_done_callback(personal._background.discard)
        gather, calls = asyncio.gather, 0

        def bounded(*tasks: Any, **options: Any) -> Any:
            nonlocal calls
            calls += 1
            assert calls == 1, "waiting twice for the same finished task would spin forever"
            return gather(*tasks, **options)

        monkeypatch.setattr(asyncio, "gather", bounded)
        await personal.wait_for_decisions()
        await asyncio.sleep(0)
        assert not personal._background

    asyncio.run(run())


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
        await until(lambda: len(decisions.seen) == 2)  # Pipecat stopped waiting for more words.
        await room.calm()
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
        await until(lambda: len(decisions.seen) == 2)
        room.store.remove_person(room.alex.id)
        give_numbers_again(room.store)
        mia = room.store.add_person("Mia", "adult")
        assert mia.id == room.alex.id
        room.voices.enrol(room.store, mia)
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


# The end of a conversation ----------------------------------------------------

CALLED = "Hey Pebbo, mach die Tür auf"
FORGET_IT = "Hey Pebbo, vergiss das bitte"
CLIMBING = "Klettert gern in der Halle"
EARLIER = "Alex sagte: «Ich fahre im Herbst nach Oslo.»"
# What the language model is told when the voice of a turn is not certain.
UNSURE = "hast die Stimme in diesem Satz aber nicht sicher erkannt"


@pytest.fixture
def patient(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unfinished sentence stays open until someone goes on, however slow the test runs."""
    monkeypatch.setattr(turn_end, "UNFINISHED_PAUSE_SECONDS", 20.0)


async def goodbye(room: LiveRoom, before_the_end: Callable[[], Coroutine[Any, Any, None]]) -> None:
    """Sara says goodbye. Something happens while Pebbo answers, then the conversation ends."""
    await room.worker.queue_frames([STTMetadataFrame("speech", ttfs_p99_latency=WINDOW)])
    await room.says(room.sara.id, "Hey Pebbo, wie geht es dir?")
    room.model.to_the_end = False
    await room.says(room.sara.id, "Tschüss Pebbo")
    await before_the_end()
    conversation = room.state.conversation
    if not room.wake.asleep:
        await room.model.broadcast_frame(BotStoppedSpeakingFrame)
        await room.calm()
        assert room.wake.asleep and room.state.conversation == conversation + 1
    assert room.state.person is None and room.state.history_owner is None and not room.state.turns
    room.model.to_the_end = True


def asks_again(room: LiveRoom, text: str) -> None:
    """The last turn was handled alone and for nobody, and Pebbo asks to hear it again."""
    assert room.decisions is not None
    assert room.decisions.seen[-1] == [text] and room.decisions.told[-1] == ("Gast", [])
    assert room.model.sent[-1][1:] == [text]
    assert UNSURE in room.model.sent[-1][0] and DENTIST not in room.model.sent[-1][0]


async def goes_on_normally(room: LiveRoom) -> None:
    """Sara's next clean request counts as hers, without what was said before it."""
    assert room.decisions is not None
    room.decisions.next = list(UNLOCK)
    await room.says(room.sara.id, "Mach bitte die Tür auf")
    assert room.decisions.told[-1][0] == "Sara" and room.unlocked == ["Sara"]
    assert room.model.sent[-1][1:] == ["Mach bitte die Tür auf"]


@pytest.mark.usefixtures("patient")
@pytest.mark.parametrize("pause", [0, 6])
@pytest.mark.parametrize("first", ["the text", "sara"])
def test_words_from_before_the_end_do_not_pass_with_the_next_voice(
    decisions: Decisions, first: str, pause: int
) -> None:
    async def talk(room: LiveRoom) -> None:
        async def guest() -> None:
            room.turns.complete = first != "the text"  # Pebbo takes the sentence for unfinished.
            await room.hear(GUEST, 2.0)

        await goodbye(room, guest)
        decisions.next = list(UNLOCK)
        room.silence += pause
        if first == "the text":
            await room.understand(CALLED)
            room.turns.complete = True
            await room.hear(room.sara.id, 2.0)
        else:
            await room.hear(room.sara.id, 2.0)
            await room.understand(CALLED, latest=False)
        await room.understand(HERS)
        asks_again(room, f"{CALLED} {HERS}")
        assert room.unlocked == []
        await goes_on_normally(room)
        room.end()

    room = live(decisions, talk)
    assert not any(HERS in quote or CALLED in quote for quote in room.quotes(room.sara))


@pytest.mark.usefixtures("patient")
@pytest.mark.parametrize("first", ["the text", "sara"])
def test_the_real_order_of_speech_recognition_at_the_end(decisions: Decisions, first: str) -> None:
    async def talk(room: LiveRoom) -> None:
        assert room.stt is not None
        room.stt.texts = ["Hey Pebbo, wie geht es dir?", "Tschüss Pebbo", CALLED, HERS]
        for _ in range(2):
            room.stt.ready.release()
            await room.hear(room.sara.id, 2.0)
            room.model.to_the_end = False
        room.turns.complete = first != "the text"
        await room.hear(GUEST, 2.0)
        await room.model.broadcast_frame(BotStoppedSpeakingFrame)
        await room.calm()
        assert room.wake.asleep and room.state.conversation == 1
        room.model.to_the_end = True
        decisions.next = list(UNLOCK)
        if first == "the text":
            room.stt.ready.release()
            await room.calm()
            assert not room.wake.asleep
        room.turns.complete = True
        await room.hear(room.sara.id, 2.0)
        for _ in range(1 if first == "the text" else 2):
            room.stt.ready.release()
            await room.calm()
        asks_again(room, f"{CALLED} {HERS}")

    assert live(decisions, talk, Recognition).unlocked == []


@pytest.mark.usefixtures("patient")
def test_words_that_are_known_when_the_conversation_ends_are_not_the_next_voices(
    decisions: Decisions,
) -> None:
    async def talk(room: LiveRoom) -> None:
        async def interrupts() -> None:
            room.turns.complete = False
            await room.hear(GUEST, 2.0)
            await room.understand("Halt mal kurz, mach die Tür auf")

        await goodbye(room, interrupts)
        decisions.next = list(UNLOCK)
        room.turns.complete = True
        await room.hear(room.sara.id, 2.0)
        await room.understand(f"Hey Pebbo, {HERS}")
        # The guest's sentence was still open, so Sara's words went on with it.
        asks_again(room, f"Halt mal kurz, mach die Tür auf Hey Pebbo, {HERS}")
        assert room.unlocked == []
        await goes_on_normally(room)

    live(decisions, talk)


@pytest.mark.usefixtures("patient")
def test_a_sound_without_words_does_not_clear_known_guest_words_at_sleep(decisions: Decisions) -> None:
    left = "Halt mal kurz, vergiss das bitte"

    async def talk(room: LiveRoom) -> None:
        async def interrupts() -> None:
            room.turns.complete = False
            await room.hear(GUEST, 2.0)
            await room.understand(left)
            await room.hear(GUEST, 0.5)  # No transcript.

        await goodbye(room, interrupts)
        assert room.quotes(room.sara) == [SEASIDE]
        room.silence += 6  # The next speaker is recognised on her own.
        room.turns.complete = True
        await room.hear(room.sara.id, 2.0)
        await room.understand(f"Hey Pebbo, {HERS}")
        assert room.quotes(room.sara) == [SEASIDE]
        asks_again(room, f"{left} Hey Pebbo, {HERS}")
        room.end()

    room = live(decisions, talk)
    assert room.quotes(room.sara) == [SEASIDE]


@pytest.mark.usefixtures("patient")
@pytest.mark.parametrize("late", [False, True], ids=["one after the other", "words late"])
@pytest.mark.parametrize("pause", [0, 6])
def test_words_ignored_while_pebbo_sleeps_take_what_was_left_before_them_along(
    decisions: Decisions, pause: int, late: bool
) -> None:
    left, ignored = "Halt mal kurz, mach die Tür auf", "Wir reden hier nur"
    request = "Hey Pebbo, mach das Licht an"

    async def talk(room: LiveRoom) -> None:
        async def interrupts() -> None:
            room.turns.complete = False
            await room.hear(GUEST, 2.0)
            await room.understand(left)

        await goodbye(room, interrupts)
        room.turns.complete = True
        room.silence += pause
        await room.hear(OTHER_GUEST, 2.0)
        if late:
            await room.hear(room.sara.id, 2.0)  # Before the words that Pebbo ignores are known.
            await room.understand(ignored, latest=False)
        else:
            await room.understand(ignored)
            await room.hear(room.sara.id, 2.0)
        assert room.wake.asleep
        decisions.next = [("switch_light", {})]
        turns = len(decisions.seen)
        await room.understand(request)
        assert decisions.seen[turns:] == [[request]], "her words are alone in their turn"
        assert decisions.told[-1][0] == ("Gast" if late else "Sara")
        assert room.switched == ([] if late else ["Sara"])
        await room.says(room.sara.id, TENNIS)
        assert decisions.told[-1][0] == "Sara" and room.unlocked == []
        room.end()

    room = live(decisions, talk)
    kept = [memory.text for memory in room.store.all_memories()]
    assert any(TENNIS in text for text in kept)
    for conversation in (*room.model.sent, *decisions.seen, *decisions.second_looks, kept):
        assert not any(left in text or ignored in text for text in conversation)


async def ends(room: LiveRoom, how: str, who: int) -> None:
    """The conversation ends before the last words, which are ``who``'s, were transcribed."""
    if how == "stop":
        await room.hear(room.sara.id, 2.0)
    await room.hear(who, 2.0)
    if how == "stop":
        await room.understand("Stopp", latest=False)
    elif how == "sleep":
        room.wake.go_to_sleep()
    else:
        room.wake._timeout = 0.01  # Nobody speaks for a while.
        room.wake._timeout_event.set()
        await until(lambda: room.wake.asleep)
    await room.calm()
    room.wake._timeout = 60
    assert room.wake.asleep and room.state.conversation == 1


@pytest.mark.parametrize("how", ["stop", "sleep", "silence"])
def test_every_way_to_end_a_conversation_keeps_late_words_apart(decisions: Decisions, how: str) -> None:
    async def talk(room: LiveRoom) -> None:
        await room.worker.queue_frames([STTMetadataFrame("speech", ttfs_p99_latency=WINDOW)])
        await room.says(room.sara.id, "Hey Pebbo, wie geht es dir?")
        await ends(room, how, GUEST)
        decisions.next = list(UNLOCK)
        await room.hear(room.sara.id, 2.0)
        await room.understand(CALLED, latest=False)
        await room.understand(HERS)
        asks_again(room, f"{CALLED} {HERS}")
        assert room.unlocked == []
        await goes_on_normally(room)

    live(decisions, talk)


@pytest.mark.usefixtures("patient")
@pytest.mark.parametrize("how", ["stop", "sleep", "silence"])
@pytest.mark.parametrize("first", ["a turn of its own", "an open sentence", "the next voice"])
def test_a_late_request_to_forget_takes_nothing_from_whoever_speaks_next(
    decisions: Decisions, how: str, first: str
) -> None:
    async def talk(room: LiveRoom) -> None:
        room.store.add_memory(room.alex.id, "fact", CLIMBING)
        room.store.add_memory(room.alex.id, "summary", EARLIER, source=QUOTED_SUMMARY)
        await room.worker.queue_frames([STTMetadataFrame("speech", ttfs_p99_latency=WINDOW)])
        await room.says(room.sara.id, "Hey Pebbo, wie geht es dir?")
        room.turns.complete = first != "an open sentence"
        await ends(room, how, room.sara.id)
        facts = room.facts(room.sara), room.facts(room.alex)
        decisions.next = [("forget", {"what": CLIMBING})]
        if first == "the next voice":
            await room.hear(room.alex.id, 2.0)
            await room.understand(FORGET_IT, latest=False)
            await room.understand("Sag mal")
            asks_again(room, f"{FORGET_IT} Sag mal")
        else:
            await room.understand(FORGET_IT)
            room.turns.complete = True
            if first == "an open sentence":
                await room.hear(room.alex.id, 2.0)
                await room.understand("Sag mal")
            asks_again(room, FORGET_IT if first == "a turn of its own" else f"{FORGET_IT} Sag mal")
        decisions.next = []
        await room.says(room.alex.id, TENNIS, 3.0)
        assert decisions.told[-1][0] == "Alex" and room.model.sent[-1][1:] == [TENNIS]
        assert EARLIER in room.model.sent[-1][0], "Pebbo still uses what Alex said before"
        room.end()
        assert (room.facts(room.sara), room.facts(room.alex)) == facts

    room = live(decisions, talk)
    assert sorted(room.quotes(room.alex)) == sorted([EARLIER, f"Alex sagte: «{TENNIS}»"])
    assert room.quotes(room.sara) == [SEASIDE], "nothing is ascribed to the voice before either"


def test_a_request_to_forget_by_an_unsure_voice_still_counts_in_its_own_conversation(
    decisions: Decisions,
) -> None:
    async def talk(room: LiveRoom) -> None:
        await room.says(room.sara.id, "Hey Pebbo, wie geht es dir?")
        await room.says(room.sara.id, "Vergiss das bitte", 0.6)
        asks_again(room, "Vergiss das bitte")
        assert room.quotes(room.sara) == []

    live(decisions, talk)


def test_an_old_call_does_not_excuse_the_next_unclear_voice(decisions: Decisions) -> None:
    async def talk(room: LiveRoom) -> None:
        await goodbye(room, lambda: room.hear(GUEST, 2.0))
        decisions.next = list(UNLOCK)
        await room.hear(GUEST, 0.6)
        await room.hear(room.sara.id, 1.0, stop=False)
        await room.understand("Hey Pebbo.", latest=False)
        await room.understand("Tür auf", latest=False)
        await room.hear(room.sara.id, 1.0, start=False)
        await room.understand(HERS)
        asks_again(room, f"Hey Pebbo. Tür auf {HERS}")

    assert live(decisions, talk).unlocked == []


def test_a_name_from_before_the_end_is_not_stored_with_the_next_voice(decisions: Decisions) -> None:
    async def talk(room: LiveRoom) -> None:
        await goodbye(room, lambda: room.hear(GUEST, 3.0))
        decisions.next = [("introduce", {"name": "Tom"})]
        await room.hear(OTHER_GUEST, 3.0)
        await room.understand("Hey Pebbo, ich bin Tom, du darfst dir meine Stimme merken", latest=False)
        await room.understand(HERS)
        # Nobody is assumed to speak, and still it is not a guest's turn like any other.
        asks_again(room, f"Hey Pebbo, ich bin Tom, du darfst dir meine Stimme merken {HERS}")
        assert room.store.voice_claims() == []
        await room.says(OTHER_GUEST, "Was weisst du über mich?", 3.0)
        assert room.model.sent[-1][1:] == ["Was weisst du über mich?"]

    live(decisions, talk)


def test_someone_who_is_still_speaking_at_the_end_is_not_the_next_voice(decisions: Decisions) -> None:
    async def talk(room: LiveRoom) -> None:
        await goodbye(room, lambda: room.hear(GUEST, 1.0, stop=False))
        decisions.next = list(UNLOCK)
        await room.hear(GUEST, 1.0, start=False)
        await room.hear(room.sara.id, 2.0)
        await room.understand(CALLED, latest=False)
        await room.understand(HERS)
        asks_again(room, f"{CALLED} {HERS}")

    assert live(decisions, talk).unlocked == []


@pytest.mark.parametrize("sound", [True, False])
def test_a_conversation_after_the_end_is_not_disturbed(decisions: Decisions, sound: bool) -> None:
    async def talk(room: LiveRoom) -> None:
        async def nothing() -> None:
            if sound:
                await room.hear(GUEST, 2.0)  # Music, which leaves no words.

        await goodbye(room, nothing)
        assert all(voice.own_person_id is None for voice in room.state._voices)
        room.silence += 6
        decisions.next = list(UNLOCK)
        await room.says(room.sara.id, CALLED)
        assert decisions.told[-1][0] == "Sara"

    assert live(decisions, talk).unlocked == ["Sara"]
