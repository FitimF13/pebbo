"""Only turns in which a person's own voice was recognised become their words.

Audio runs through the real speaker tap and the identification finishes when the test lets
it, before, during or after the turn is handled.
"""

import asyncio
import threading
from collections.abc import Callable, Coroutine
from typing import Any

import numpy as np
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    Frame,
    InputAudioRawFrame,
    LLMContextFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection

from pebbo.people.speaker import MIN_SECONDS, SAMPLE_RATE, Identification
from pebbo.store import QUOTED_SUMMARY, Person, Store
from pebbo.voice.assistant import PersonalContext
from pebbo.voice.session import ConversationState
from pebbo.voice.speaker_tap import SpeakerTap
from pebbo.voice.summary import keep_summary

COFFEE = "Ich trinke meinen Kaffee ohne Zucker."
TEA = "Ich trinke am liebsten Pfefferminztee."
TENNIS = "Ich spiele am Montag Tennis."
GUEST = 9


class Voices:
    """Stands in for the voice model: the loudness of synthetic audio says who speaks."""

    def __init__(self) -> None:
        self.unclear: set[int] = set()
        self.waiting: dict[int, threading.Event] = {}

    def identify(self, samples: np.ndarray) -> Identification | None:
        level = round(float(np.median(samples)) * 10)
        if level in self.waiting:
            assert self.waiting[level].wait(10)
        if len(samples) < SAMPLE_RATE * MIN_SECONDS:
            return None
        embedding = np.zeros(4, dtype=np.float32)
        if level in self.unclear:
            return Identification(None, 0.5, embedding)
        return Identification(None if level == GUEST else level, 0.2 if level == GUEST else 0.9, embedding)

    def learn(self, _person_id: int, _embedding: np.ndarray) -> None:
        return None


class Room:
    """A conversation with audio, identification, turns and its end, without models."""

    def __init__(self) -> None:
        self.store = Store(":memory:")
        self.sara = self.store.add_person("Sara", "owner")
        self.alex = self.store.add_person("Alex", "adult")
        self.voices = Voices()
        self.state = ConversationState(self.store, self.voices)  # type: ignore[arg-type]
        self.tap = SpeakerTap(self.state)
        self.context = LLMContext()
        self.personal = PersonalContext(self.state, on_history_dropped=self._keep)

        async def push(_frame: Frame, _direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
            return None

        self.tap.push_frame = push  # type: ignore[method-assign,assignment]
        self.personal.push_frame = push  # type: ignore[method-assign,assignment]

    def _keep(self, person: Person, messages: list[dict[str, Any]]) -> None:
        keep_summary(self.store, person, messages)

    async def speak(self, who: int, seconds: float = 2.0) -> None:
        samples = np.full(int(SAMPLE_RATE * seconds), who * 3277, dtype=np.int16)
        for frame in (
            VADUserStartedSpeakingFrame(),
            InputAudioRawFrame(audio=samples.tobytes(), sample_rate=SAMPLE_RATE, num_channels=1),
            VADUserStoppedSpeakingFrame(),
        ):
            await self.tap.process_frame(frame, FrameDirection.DOWNSTREAM)

    def write(self, text: str) -> None:
        self.context.add_message({"role": "user", "content": text})

    async def handle(self) -> None:
        await self.personal._handle_context(LLMContextFrame(self.context), FrameDirection.DOWNSTREAM)

    async def answer(self, text: str = "Schön!") -> None:
        await self.tap.process_frame(BotStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        self.context.add_message({"role": "assistant", "content": text})

    async def turn(self, who: int, text: str, seconds: float = 2.0) -> None:
        await self.speak(who, seconds)
        self.write(text)
        await self.handle()
        await self.answer()

    def hold(self, who: int) -> threading.Event:
        """The identification of this voice takes until the event is set."""
        self.voices.waiting[who] = threading.Event()
        return self.voices.waiting[who]

    async def finish(self, event: threading.Event) -> None:
        event.set()
        assert self.state._pending is not None
        await self.state._pending

    def end(self) -> None:
        self.personal.end_conversation(self.context)

    def quotes(self, person: Person) -> list[str]:
        return [m.text for m in self.store.memories(person.id, kind="summary", source=QUOTED_SUMMARY)]


def scene(play: Callable[[Room], Coroutine[Any, Any, None]]) -> Room:
    room = Room()
    asyncio.run(play(room))
    return room


def only_coffee(room: Room) -> None:
    assert room.quotes(room.sara) == [f"Sara sagte: «{COFFEE}»"]
    assert room.quotes(room.alex) == []


def test_each_speaker_gets_only_their_own_words() -> None:
    async def play(room: Room) -> None:
        await room.turn(room.sara.id, COFFEE)
        await room.turn(GUEST, TEA)
        await room.turn(room.alex.id, TENNIS)
        await room.turn(room.sara.id, "Danke Pebbo")
        room.end()

    room = scene(play)
    assert room.quotes(room.sara) == [f"Sara sagte: «{COFFEE}»"]
    assert room.quotes(room.alex) == [f"Alex sagte: «{TENNIS}»"]
    assert not any("Pfefferminz" in m.text or "Schön" in m.text for m in room.store.all_memories())


def test_a_voice_identified_after_its_turn_was_handled_is_not_the_person_before() -> None:
    async def play(room: Room) -> None:
        await room.turn(room.sara.id, COFFEE)
        late = room.hold(GUEST)
        await room.turn(GUEST, TEA)  # Waits 0.6 s, then goes on as if Sara still spoke.
        assert room.state.person == room.sara and room.state.history_owner == room.sara.id
        await room.finish(late)
        assert room.state.person is None
        room.end()

    only_coffee(scene(play))


def test_a_late_voice_is_not_the_person_before_when_the_next_one_speaks() -> None:
    async def play(room: Room) -> None:
        await room.turn(room.sara.id, COFFEE)
        late = room.hold(room.alex.id)
        await room.turn(room.alex.id, TENNIS)
        await room.finish(late)
        await room.turn(room.alex.id, "Danke Pebbo")  # Now Sara's history is set aside.

    only_coffee(scene(play))


def test_a_late_identification_of_the_same_person_still_counts() -> None:
    async def play(room: Room) -> None:
        await room.turn(room.sara.id, "Hallo Pebbo")
        late = room.hold(room.sara.id)
        await room.turn(room.sara.id, COFFEE)
        await room.finish(late)
        room.end()

    only_coffee(scene(play))


def test_disconnecting_while_a_new_voice_is_identified_keeps_only_sure_turns() -> None:
    async def play(room: Room) -> None:
        await room.turn(room.sara.id, COFFEE)
        late = room.hold(GUEST)
        await room.speak(GUEST)
        room.write(TEA)
        handling = asyncio.create_task(room.handle())
        await asyncio.sleep(0.1)  # Pebbo waits for the identification when the client leaves.
        assert not handling.done()
        room.end()
        await room.finish(late)
        await handling
        # The late result says nothing about the next conversation.
        assert room.state.person is None and room.state.unknown_embedding is None

    only_coffee(scene(play))


def test_disconnecting_before_a_turn_is_handled_does_not_keep_it() -> None:
    async def play(room: Room) -> None:
        await room.turn(room.sara.id, COFFEE)
        await room.speak(GUEST)
        room.write(TEA)
        room.end()

    only_coffee(scene(play))


def test_short_and_unclear_turns_carry_the_person_but_are_not_quoted() -> None:
    async def play(room: Room) -> None:
        await room.turn(room.sara.id, COFFEE)
        await room.turn(GUEST, TEA, seconds=0.8)  # Too short to identify.
        assert room.state.person == room.sara
        await room.answer()

        room.voices.unclear.add(GUEST)
        await room.turn(GUEST, TENNIS, seconds=1.5)
        assert room.state.person == room.sara
        room.end()

    only_coffee(scene(play))


def test_mixed_audio_is_nobodys_turn() -> None:
    async def play(room: Room) -> None:
        await room.turn(room.sara.id, COFFEE)
        # Two voices in one turn.
        await room.speak(GUEST)
        await room.speak(room.sara.id, 5.0)
        room.write(TEA)
        await room.handle()
        # Pebbo stays quiet, so the next voice is identified together with Sara's audio.
        await room.speak(room.alex.id, 1.0)
        room.write(TENNIS)
        await room.handle()
        assert room.state.person == room.sara
        room.end()

    only_coffee(scene(play))


def test_an_older_identification_does_not_replace_a_newer_one() -> None:
    async def play(room: Room) -> None:
        late = room.hold(GUEST)
        await room.speak(GUEST)
        older = room.state._pending
        await room.answer()
        await room.speak(room.sara.id)
        await room.state.settled()
        assert room.state.person == room.sara
        late.set()
        assert older is not None
        await older
        assert room.state.person == room.sara

    scene(play)
