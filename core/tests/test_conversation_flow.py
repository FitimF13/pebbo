"""How a conversation flows: ending turns, holding on and interruptions."""

import asyncio
import time
from typing import Any

import pytest
from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState
from pipecat.frames.frames import (
    Frame,
    InterruptionFrame,
    LLMContextFrame,
    TranscriptionFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection
from pipecat.utils.asyncio.task_manager import TaskManager

from pebbo.store import Store
from pebbo.voice.assistant import PersonalContext, SpokenAnswer, conversation_messages
from pebbo.voice.backchannel import BackchannelAwareTurnStartStrategy, SpokenTextMemory, is_hold_command
from pebbo.voice.session import ConversationState
from pebbo.voice.turn_end import UNFINISHED_PAUSE_SECONDS, TranscriptTurnStopStrategy


@pytest.mark.parametrize(
    "text",
    [
        "Warte mal",
        "Moment bitte",
        "Warte, warte!",
        "Moment mal kurz",
        "Wait",
        "Wait, wait!",
        "Wait a minute",
        "Wait a second",
        "Hold on a sec",
        "Hold on",
        "Hang on, please",
        "Just a moment",
        "One moment",
    ],
)
def test_hold_on_commands(text: str) -> None:
    assert is_hold_command(text)


@pytest.mark.parametrize(
    "text",
    [
        "Nein",
        "Warte, ich will noch was sagen",
        "Stopp",
        "Einen Moment lang dachte ich",
        "Wait until tomorrow",
        "One minute",
        "The second one",
        "One second",
        "Just one",
        "On",
        "Hold the door",
        "I can wait",
    ],
)
def test_other_sentences_are_no_hold_on_commands(text: str) -> None:
    assert not is_hold_command(text)


def test_hold_on_stops_pebbo_without_an_answer() -> None:
    strategy = BackchannelAwareTurnStartStrategy(spoken=SpokenTextMemory())
    calls: list[str] = []

    async def broadcast(frame_cls: type[Frame], **_kwargs: Any) -> None:
        calls.append(frame_cls.__name__)

    async def reset() -> None:
        calls.append("reset")

    async def started(**_kwargs: Any) -> None:
        calls.append("turn")

    strategy.broadcast_frame = broadcast  # type: ignore[method-assign]
    strategy.trigger_reset_aggregation = reset  # type: ignore[method-assign]
    strategy.report_user_turn_started = started  # type: ignore[method-assign]

    asyncio.run(strategy.process_frame(TranscriptionFrame("Warte mal", "user", "now")))
    assert calls == [InterruptionFrame.__name__, "reset"]
    asyncio.run(strategy.process_frame(TranscriptionFrame("Wie spät ist es?", "user", "now")))
    assert calls[-1] == "turn"


class _Analyzer:
    """Stands in for Smart Turn: it finds every sentence unfinished."""

    async def analyze_end_of_turn(self) -> tuple[EndOfTurnState, None]:
        return EndOfTurnState.INCOMPLETE, None

    def update_vad_start_secs(self, _seconds: float) -> None:
        return None

    def clear(self) -> None:
        return None


def stop_strategy(*, resets: bool = False) -> tuple[TranscriptTurnStopStrategy, list[str]]:
    """The stop strategy on its own. ``resets``: a reported end also ends the turn for the strategy,
    as it does in a conversation."""
    strategy = TranscriptTurnStopStrategy(turn_analyzer=_Analyzer())  # type: ignore[arg-type]
    stopped: list[str] = []

    async def report(**_kwargs: Any) -> None:
        stopped.append("stopped")
        if resets:
            await strategy.handle_user_turn_stopped()  # type: ignore[no-untyped-call]

    strategy.report_user_turn_stopped = report  # type: ignore[method-assign]
    return strategy, stopped


def test_a_turn_started_from_a_finished_sentence_ends_with_its_transcript() -> None:
    strategy, stopped = stop_strategy()
    # Speech already ended and Smart Turn found the sentence complete. The transcript then
    # starts the turn (wake phrase and backchannel strategies decide on transcripts).
    strategy._vad_stopped, strategy._turn_complete = True, True

    async def run() -> None:
        await strategy.handle_user_turn_started()
        await strategy.process_frame(TranscriptionFrame("Wie spät ist es?", "user", "now", finalized=True))

    asyncio.run(run())
    assert stopped == ["stopped"]


def test_an_unfinished_sentence_still_waits_for_more_speech() -> None:
    strategy, stopped = stop_strategy()
    strategy._vad_stopped, strategy._turn_complete = True, False

    async def run() -> None:
        strategy._task_manager = TaskManager(loop=asyncio.get_running_loop())
        await strategy.handle_user_turn_started()
        strategy._stt_timeout = 1.0  # Pipecat's default safety window for the rest of the sentence
        await strategy.process_frame(TranscriptionFrame("Merk dir bitte", "user", "now", finalized=True))
        assert stopped == [] and strategy._timeout_task is not None
        await strategy.task_manager.cancel_task(strategy._timeout_task)

    asyncio.run(run())


@pytest.mark.parametrize(("speech_ended_ago", "longest_wait"), [(0.9, 0.3), (3.0, 0.0)])
def test_the_pause_after_an_unfinished_sentence_counts_from_the_end_of_the_speech(
    speech_ended_ago: float, longest_wait: float
) -> None:
    strategy, stopped = stop_strategy()
    waits: list[float] = []

    async def wait(timeout: float) -> None:
        waits.append(timeout)

    strategy._window = wait  # type: ignore[method-assign]

    async def run() -> None:
        strategy._task_manager = TaskManager(loop=asyncio.get_running_loop())
        strategy._stt_timeout = 1.0
        # Voice activity detection reports the stop after 0.2 s of silence. Smart Turn and
        # speech recognition then take their time, and only the transcript starts the turn.
        reported = time.time() - (speech_ended_ago - 0.2)
        await strategy.process_frame(VADUserStoppedSpeakingFrame(stop_secs=0.2, timestamp=reported))
        await strategy.handle_user_turn_started()
        await strategy.process_frame(TranscriptionFrame("Merk dir bitte", "user", "now", finalized=True))
        await asyncio.sleep(0)

    asyncio.run(run())
    # Pipecat would wait another 0.8 s from the transcript on. The person has already been
    # silent since the end of the speech, so only the rest of the pause is left.
    assert stopped == [] and UNFINISHED_PAUSE_SECONDS == 1.2
    assert max(0.0, longest_wait - 0.25) <= waits[-1] <= longest_wait + 0.01


def test_a_sentence_that_goes_on_does_not_end_the_turn() -> None:
    strategy, stopped = stop_strategy()

    async def run() -> None:
        strategy._task_manager = TaskManager(loop=asyncio.get_running_loop())
        strategy._stt_timeout = 1.0
        await strategy.process_frame(VADUserStoppedSpeakingFrame(stop_secs=0.2, timestamp=time.time() - 0.9))
        await strategy.handle_user_turn_started()
        await strategy.process_frame(TranscriptionFrame("Merk dir bitte", "user", "now", finalized=True))
        assert strategy._timeout_task is not None
        # The person goes on speaking within the pause: the wait is over, the turn stays open.
        await strategy.process_frame(VADUserStartedSpeakingFrame(start_secs=0.2))
        await asyncio.sleep(0.4)

    asyncio.run(run())
    assert stopped == [] and strategy._timeout_task is None


async def cut_off(strategy: TranscriptTurnStopStrategy, frame: Frame) -> None:
    """Let the strategy work on a frame while a stop arrives, as in a conversation.

    Pipecat works on what was heard in a task of its own, and cancels that task when someone cuts
    Pebbo off. The cancellation lands wherever the work waits for something at that moment.
    """
    work = asyncio.create_task(strategy.process_frame(frame))
    await asyncio.sleep(0)  # The work runs until it first waits, or to its end.
    work.cancel()
    await asyncio.gather(work, return_exceptions=True)


def windows(strategy: TranscriptTurnStopStrategy) -> list[str]:
    """The safety windows that still run and were not ended."""
    tasks = strategy.task_manager.current_tasks()
    return [
        task.get_name()
        for task in tasks
        if "_timeout_handler" in task.get_name() and not task.done() and not task.cancelling()
    ]


async def ends_once(strategy: TranscriptTurnStopStrategy, stopped: list[str], within: float = 3.0) -> None:
    """The turn ends, once, and no window is left behind that could end another one."""
    async with asyncio.timeout(within):
        while not stopped or windows(strategy):
            await asyncio.sleep(0.01)
    assert stopped == ["stopped"] and strategy._timeout_task is None


def test_an_unfinished_question_that_cuts_pebbo_off_still_ends_its_turn_once() -> None:
    strategy, stopped = stop_strategy(resets=True)

    async def run() -> None:
        strategy._task_manager = TaskManager(loop=asyncio.get_running_loop())
        # Far longer than the pause: a window counted from the transcript would end the turn too late.
        strategy._stt_timeout = 4.0
        # The question into Pebbo's answer ended 1.1 s ago, so 0.1 s of its pause is left.
        await strategy.process_frame(VADUserStoppedSpeakingFrame(stop_secs=0.2, timestamp=time.time() - 0.9))
        await strategy.handle_user_turn_started()
        said = TranscriptionFrame("Und wie viele Monde hat", "user", "now", finalized=True)
        # Its transcript starts the turn, and the turn stops Pebbo while the transcript is worked on.
        await cut_off(strategy, said)
        assert stopped == [] and len(windows(strategy)) == 1
        await ends_once(strategy, stopped, within=2.0)

    asyncio.run(run())


def test_a_stop_that_arrives_while_the_turn_is_being_ended_does_not_lose_its_end() -> None:
    strategy, stopped = stop_strategy(resets=True)

    async def run() -> None:
        strategy._task_manager = TaskManager(loop=asyncio.get_running_loop())
        strategy._stt_timeout = 1.0
        await strategy.process_frame(VADUserStoppedSpeakingFrame(stop_secs=0.2, timestamp=time.time() - 0.2))
        await strategy.handle_user_turn_started()
        await strategy.process_frame(TranscriptionFrame("Merk dir bitte", "user", "now", finalized=True))
        first = strategy._timeout_task
        assert first is not None and stopped == [] and len(windows(strategy)) == 1
        # The rest of the sentence ends the turn: Pipecat ends the window that runs, then reports
        # the end. A stop arrives right in between.
        await cut_off(strategy, TranscriptionFrame("den Termin", "user", "now", finalized=True))
        await ends_once(strategy, stopped)
        assert first.cancelled()

    asyncio.run(run())


def test_going_on_to_speak_while_a_stop_arrives_leaves_no_window_behind() -> None:
    strategy, stopped = stop_strategy(resets=True)

    async def run() -> None:
        strategy._task_manager = TaskManager(loop=asyncio.get_running_loop())
        strategy._stt_timeout = 0.2
        await strategy.process_frame(VADUserStoppedSpeakingFrame(stop_secs=0.2, timestamp=time.time() - 1.0))
        await strategy.handle_user_turn_started()
        await strategy.process_frame(TranscriptionFrame("Merk dir bitte", "user", "now", finalized=True))
        assert len(windows(strategy)) == 1
        await cut_off(strategy, VADUserStartedSpeakingFrame(start_secs=0.2))
        # Longer than the window would have lasted.
        await asyncio.sleep(0.4)
        assert stopped == [] and windows(strategy) == [] and strategy._timeout_task is None

    asyncio.run(run())


def test_an_overtaken_final_transcript_stays_overtaken_even_if_interrupted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    strategy, stopped = stop_strategy()

    async def complete() -> tuple[EndOfTurnState, None]:
        return EndOfTurnState.COMPLETE, None

    async def run() -> None:
        strategy._task_manager = TaskManager(loop=asyncio.get_running_loop())
        strategy._stt_timeout = 4.0
        await strategy.process_frame(VADUserStartedSpeakingFrame())
        await strategy.process_frame(VADUserStoppedSpeakingFrame())
        await strategy.process_frame(VADUserStartedSpeakingFrame())
        await strategy.handle_user_turn_started()

        # Interrupt handling exactly after Pipecat set the flag for the first piece.
        reached = asyncio.Event()

        async def pause() -> None:
            assert strategy._transcript_finalized
            reached.set()
            await asyncio.Event().wait()

        with monkeypatch.context() as patch:
            patch.setattr(strategy, "_maybe_report_user_turn_stopped", pause)
            first = TranscriptionFrame("Wie viele Monde", "user", "now", finalized=True)
            await cut_off(strategy, first)
            assert reached.is_set()

        monkeypatch.setattr(strategy._turn_analyzer, "analyze_end_of_turn", complete)
        await strategy.process_frame(VADUserStoppedSpeakingFrame())
        assert stopped == [] and len(windows(strategy)) == 1
        await strategy.process_frame(TranscriptionFrame("hat Saturn?", "user", "now", finalized=True))
        await ends_once(strategy, stopped)

    asyncio.run(run())


def test_an_interrupted_answer_stays_in_the_conversation() -> None:
    state = ConversationState(Store(":memory:"), recognizer=None)
    answer = SpokenAnswer()
    processor = PersonalContext(state, answer=answer)

    async def push(_frame: Frame, _direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
        return None

    processor.push_frame = push  # type: ignore[method-assign,assignment]
    context = LLMContext()

    def say(text: str) -> None:
        context.add_message({"role": "user", "content": text})
        asyncio.run(processor._handle_context(LLMContextFrame(context), FrameDirection.DOWNSTREAM))

    say("Was empfiehlst du mir zum Mittagessen?")
    # Pebbo starts to answer and is interrupted before the sentence is played to its end, so
    # Pipecat never adds it to the context.
    answer.add("Eine Rösti mit Spiegelei wäre perfekt.")
    say("Wie spät ist es eigentlich?")

    assert [(m["role"], m["content"]) for m in conversation_messages(context)] == [
        ("user", "Was empfiehlst du mir zum Mittagessen?"),
        ("assistant", "Eine Rösti mit Spiegelei wäre perfekt. …"),
        ("user", "Wie spät ist es eigentlich?"),
    ]

    # A finished answer is already in the context and is not added twice.
    context.add_message({"role": "assistant", "content": "Kurz nach eins."})
    answer.add("Kurz nach eins.")
    say("Danke")
    assert len(conversation_messages(context)) == 5
