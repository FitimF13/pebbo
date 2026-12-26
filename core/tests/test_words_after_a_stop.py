"""Words that arrive right behind a stop word, while the stop still makes its way through the pipeline.

A stop word interrupts Pebbo. The interruption passes the part that sorts what was said as well, where
the next words may already wait or be sorted. Each scene forces that order in the pipeline as the core
puts it together (see ``voice_stage``).
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pipecat.frames.frames import Frame, InterruptionFrame, TranscriptionFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from routine_probe import TURN_OFF
from test_floor import Play, ask_for_light, play
from voice_stage import Stage

from pebbo.tools.mcp import DONE
from pebbo.tools.registry import VOICE_UNSURE
from pebbo.voice import pipeline
from pebbo.voice.models import HeardFrame
from pebbo.voice.speech_order import _SPEECH, check_order

__all__ = ["play"]  # A fixture.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

HALLWAY = (TURN_OFF, {"name": "Flurlicht"})
BEHIND, SORTED = "wait behind the stop word", "are being sorted when the interruption comes"


class Overlap:
    """The next words are there before the interruption by the stop word was handled."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, order: str) -> None:
        self._order = order
        self.stop = self.words = ""
        self._sorting, self._interrupted = asyncio.Event(), asyncio.Event()
        self.met = False

        def watch(user_aggregator: FrameProcessor, *parts: Any) -> None:
            check_order(user_aggregator, *parts)
            self._aggregator, self._queue = user_aggregator, user_aggregator.queue_frame
            user_aggregator.add_event_handler("on_before_process_frame", self._before)
            user_aggregator.add_event_handler("on_after_process_frame", self._after)
            monkeypatch.setattr(user_aggregator, "queue_frame", self._queued)

        monkeypatch.setattr(pipeline, "check_order", watch)

    async def _before(self, _aggregator: FrameProcessor, frame: Frame) -> None:
        if not isinstance(frame, TranscriptionFrame) or not self.stop:
            return
        if frame.text == self.stop:
            while not self._aggregator.has_queued_frame(HeardFrame):
                await asyncio.sleep(0)
            self.met = self._order == BEHIND
        elif frame.text == self.words and self._order == SORTED:
            self._sorting.set()
            self.met = True
            await self._interrupted.wait()

    async def _after(self, _aggregator: FrameProcessor, frame: Frame) -> None:
        if isinstance(frame, InterruptionFrame) and self._sorting.is_set():
            self._interrupted.set()

    async def _queued(
        self, frame: Frame, direction: FrameDirection = FrameDirection.DOWNSTREAM, callback: Any = None
    ) -> None:
        if isinstance(frame, InterruptionFrame) and self.stop and self._order == SORTED:
            self._late = asyncio.create_task(self._comes_late(frame, direction))
            return
        await self._queue(frame, direction, callback)

    async def _comes_late(self, frame: Frame, direction: FrameDirection) -> None:
        await self._sorting.wait()
        await self._queue(frame, direction)


@pytest.mark.parametrize("order", [BEHIND, SORTED])
@pytest.mark.parametrize(
    ("stop", "words", "ends"),
    [
        ("Stopp", "mach das Flurlicht aus", True),
        ("Ruhe bitte", "mach das Flurlicht aus", True),
        ("Stop", "switch off the hallway light please", True),
        ("Warte mal", "mach das Flurlicht aus", False),
        ("Moment", "switch off the hallway light please", False),
        ("Wait", "switch off the hallway light please", False),
        ("Hold on", "switch off the hallway light please", False),
    ],
)
@pytest.mark.parametrize("speaker", ["the same person", "someone else"])
def test_words_right_behind_a_stop_word_are_not_lost(
    play: Play,
    monkeypatch: pytest.MonkeyPatch,
    speaker: str,
    stop: str,
    words: str,
    ends: bool,
    order: str,
) -> None:
    overlap = Overlap(monkeypatch, order)

    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        # With the wake phrase a stop word ends the conversation. The next request calls Pebbo again.
        said = f"Hey Pebbo, {words}" if stage.wake and ends else words
        next_one = stage.sara if speaker == "the same person" else stage.alex
        stage.does(HALLWAY)
        speech = []
        for person in (stage.sara, next_one):
            speech.append(await stage.start_speaking())
            await stage.stop_speaking(person.id)
        overlap.stop, overlap.words = stop, said
        for text, of in zip((stop, said), speech, strict=True):
            frame = HeardFrame(text, "", "now", finalized=of == speech[-1])
            frame.metadata[_SPEECH] = of
            await stage._microphone.queue_frame(frame)
        await stage.until(lambda: overlap.met)
        release()
        await stage.until(lambda: said in stage.turns())
        await stage.silence()
        # What the stop was meant for is never done.
        assert stage.lit() == 0 and stage.turns().count(said) == 1
        if speaker == "the same person" and not (stage.wake and ends):
            assert stage.home.switched == [("Flurlicht", "off")] and stage.played[-1] == DONE
        else:
            # Two voices since Pebbo last listened, or words from before the conversation ended
            # (decision 160): Pebbo asks to hear the request again.
            assert stage.home.switched == [] and stage.played[-1] == VOICE_UNSURE

    play(scene)
