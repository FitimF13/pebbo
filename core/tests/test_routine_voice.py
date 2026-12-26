"""Confirming routines by voice: who spoke, what was heard and what was cut off.

Synthetic audio runs through the real speaker tap, and the sentences through the real voice
context, action agent, second look and answer gate. The model is a scripted stand-in on 127.0.0.1.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Coroutine, Iterator
from typing import Any

import pytest
from fake_ollama import Call, FakeOllama, Kind, fake_ollama, tool_calls, verdict
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSSpeakFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from routine_probe import TURN_OFF, SimulatedHome
from test_routine_chat import TEACH, YES, Script, light
from test_turn_speakers import GUEST, Room

from pebbo.approvals.service import Approvals
from pebbo.routines.storage import routine_book
from pebbo.routines.structure import llm_structurer
from pebbo.routines.tools import DISCARDED, NEEDS_YOU, NOTHING_OPEN, SAVE_QUESTION, UNSURE
from pebbo.tools import builtin_tools
from pebbo.voice.assistant import ActionGate, PersonalContext

AGAIN = "Zur Sicherheit noch einmal:"
SAVED = "Gespeichert: «Morgenlicht» gilt ab jetzt."


class VoiceRoom(Room):
    """A spoken conversation with a scripted model, from the microphone to Pebbo's sentences."""

    def __init__(self, ollama: FakeOllama) -> None:
        super().__init__()
        self.script = Script()
        # Lets a test do something while the model thinks about this kind of request.
        self.meanwhile: dict[Kind, threading.Event] = {}
        self.asked = asyncio.Event()
        ollama.brain = self._think
        registry = builtin_tools(llm_structurer(lambda: (ollama.url, "test")))
        self.registry = registry
        SimulatedHome().register(registry)
        self.gate = ActionGate()
        self.personal = PersonalContext(self.state, ollama.url, "test", registry=registry, gate=self.gate)
        self.spoken: list[str] = []
        self._loop = asyncio.get_running_loop()

        async def push(_frame: Frame, _direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
            return None

        async def speak(frame: Frame, _direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
            if isinstance(frame, TTSSpeakFrame):
                self.spoken.append(frame.text)

        self.personal.push_frame = push  # type: ignore[method-assign,assignment]
        self.gate.push_frame = speak  # type: ignore[method-assign,assignment]

    def _think(self, kind: Kind, _body: dict[str, Any]) -> dict[str, Any]:
        value = getattr(self.script, kind)
        if kind in self.meanwhile:
            waiting = self.meanwhile.pop(kind)
            self._loop.call_soon_threadsafe(self.asked.set)
            assert waiting.wait(10)
        if isinstance(value, Exception):
            raise value
        assert isinstance(value, dict)
        return value

    def statuses(self) -> list[str]:
        return [routine.status for routine in routine_book(self.store).routines()]

    async def _everywhere(self, frame: Frame) -> None:
        processors: tuple[FrameProcessor, ...] = (self.tap, self.personal, self.gate)
        for processor in processors:
            await processor.process_frame(frame, FrameDirection.DOWNSTREAM)

    async def interrupt(self) -> None:
        await self._everywhere(InterruptionFrame())

    async def hear(
        self,
        who: int,
        text: str,
        *calls: Call,
        consent: str = "zustimmung",
        routine: dict[str, Any] | None = None,
        seconds: float = 2.0,
        **script: Any,
    ) -> None:
        """Someone speaks. Pipecat sends an interruption whenever a person starts to."""
        self.script = Script(consent=verdict(consent), **script)
        if calls:
            self.script.decide = tool_calls(*calls)
        if routine is not None:
            self.script.structure = tool_calls(("teach_routine", routine))
        self.spoken.clear()
        await self.interrupt()
        await self.speak(who, seconds)
        self.write(text)
        await self.handle()
        for frame in (LLMFullResponseStartFrame(), LLMTextFrame("Gut."), LLMFullResponseEndFrame()):
            await self.gate.process_frame(frame, FrameDirection.DOWNSTREAM)

    async def reply(self, *, to_the_end: bool = True) -> str:
        """Let Pebbo think and speak. Returns what it says after the model's answer."""
        await self.personal.wait_for_decisions()
        await self._everywhere(BotStartedSpeakingFrame())
        if to_the_end:
            await self._everywhere(BotStoppedSpeakingFrame())
            self.gate.heard(self.gate._turn)
        return " ".join(self.spoken)

    async def says(self, who: int, text: str, *calls: Call, **more: Any) -> str:
        await self.hear(who, text, *calls, **more)
        return await self.reply()

    async def teach(self) -> None:
        said = await self.says(self.sara.id, "Mach jeden Morgen Licht", TEACH, routine=light())
        assert said.endswith(SAVE_QUESTION) and self.statuses() == ["draft"]

    async def while_thinking(self, kind: Kind, do: Callable[[], Coroutine[Any, Any, None]]) -> None:
        """Do something as soon as the model works on this kind of request."""
        await asyncio.wait_for(self.asked.wait(), 10)
        self.asked.clear()
        await do()


Scene = Callable[[VoiceRoom], Coroutine[Any, Any, None]]


@pytest.fixture
def play() -> Iterator[Callable[[Scene], None]]:
    with fake_ollama(lambda _kind, _body: {}) as ollama:

        async def run(scene: Scene) -> None:
            await scene(VoiceRoom(ollama))

        yield lambda scene: asyncio.run(run(scene))


def test_a_recognised_yes_saves_the_routine(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        await room.teach()
        assert await room.says(room.sara.id, "Ja, speichere die Routine", YES) == SAVED
        assert room.statuses() == ["active"]

    play(scene)


@pytest.mark.parametrize("why", ["too short", "unclear", "still running"])
def test_a_yes_nobody_can_be_recognised_by_does_not_count(play: Callable[[Scene], None], why: str) -> None:
    async def scene(room: VoiceRoom) -> None:
        await room.teach()
        held = room.hold(room.sara.id) if why == "still running" else None
        if why == "unclear":
            room.voices.unclear.add(room.sara.id)
        said = await room.says(room.sara.id, "Ja", YES, seconds=0.5 if why == "too short" else 2.0)
        assert said == f"{UNSURE} Sag bitte im ganzen Satz: Ja, speichere die Routine."
        assert room.statuses() == ["draft"] and room.state.person == room.sara
        if held is not None:
            await room.finish(held)

    play(scene)


def test_after_an_unsure_yes_a_whole_sentence_is_enough(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        await room.teach()
        room.voices.unclear.add(room.sara.id)
        await room.says(room.sara.id, "Ja", YES)
        room.voices.unclear.clear()
        assert await room.says(room.sara.id, "Ja, speichere die Routine", YES) == SAVED

    play(scene)


def test_a_yes_after_someone_else_spoke_reads_the_routine_again(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        for other in (room.alex.id, GUEST):
            await room.teach()
            said = await room.says(other, "Ja, speichere die Routine", YES)
            assert "Gespeichert" not in said and room.statuses() == ["draft"]
            assert (await room.says(room.sara.id, "Ja, bitte", YES)).startswith(AGAIN)
            assert room.statuses() == ["draft"]
            assert await room.says(room.sara.id, "Nein danke", ("discard_routine", {})) == DISCARDED

    play(scene)


def test_a_yes_after_a_failed_decision_reads_the_routine_again(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        await room.teach()
        assert await room.says(room.sara.id, "Ja, bitte", decide=RuntimeError("synthetic failure")) == ""
        assert (await room.says(room.sara.id, "Ja, bitte", YES)).startswith(AGAIN)
        assert room.statuses() == ["draft"]
        assert await room.says(room.sara.id, "Ja, bitte", YES) == SAVED

    play(scene)


def test_a_yes_to_a_question_that_was_cut_off_reads_it_again(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        await room.hear(room.sara.id, "Mach jeden Morgen Licht", TEACH, routine=light())
        await room.reply(to_the_end=False)
        # The person speaks into the read-back, so nobody knows what they heard.
        assert (await room.says(room.sara.id, "Ja, bitte", YES)).startswith(AGAIN)
        assert room.statuses() == ["draft"]

    play(scene)


def test_a_question_that_was_never_spoken_cannot_be_answered(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        done = room.meanwhile["structure"] = threading.Event()
        await room.hear(room.sara.id, "Mach jeden Morgen Licht", TEACH, routine=light())
        await room.while_thinking("structure", room.interrupt)
        done.set()
        assert await room.reply() == "" and room.statuses() == ["draft"]
        assert (await room.says(room.sara.id, "Ja, bitte", YES)).startswith(AGAIN)
        assert room.statuses() == ["draft"]

    play(scene)


@pytest.mark.parametrize("how", ["speaks again", "conversation ends"])
def test_a_yes_cut_off_during_the_second_look_saves_nothing(play: Callable[[Scene], None], how: str) -> None:
    async def scene(room: VoiceRoom) -> None:
        async def end() -> None:
            room.end()

        await room.teach()
        done = room.meanwhile["consent"] = threading.Event()
        await room.hear(room.sara.id, "Ja, bitte", YES)
        await room.while_thinking("consent", room.interrupt if how == "speaks again" else end)
        done.set()
        await room.personal.wait_for_decisions()
        assert room.statuses() == ["draft"]
        said = await room.says(room.sara.id, "Ja, bitte", YES)
        assert said.startswith(AGAIN) if how == "speaks again" else said == NOTHING_OPEN
        assert room.statuses() == ["draft"]

    play(scene)


async def _answer_spoken(room: VoiceRoom) -> None:
    """Pebbo has said its answer. It is not held back, so the tools can still be running."""
    for frame in (BotStartedSpeakingFrame(), BotStoppedSpeakingFrame()):
        await room._everywhere(frame)


def test_a_yes_cut_off_after_the_answer_was_spoken_saves_nothing(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        await room.teach()
        done = room.meanwhile["consent"] = threading.Event()
        await room.hear(room.sara.id, "Ja, bitte", YES)
        await _answer_spoken(room)
        # Pebbo is silent again, but still takes the second look when the person speaks.
        await room.while_thinking("consent", room.interrupt)
        done.set()
        await room.personal.wait_for_decisions()
        assert room.statuses() == ["draft"]
        assert (await room.says(room.sara.id, "Ja, bitte", YES)).startswith(AGAIN)
        assert room.statuses() == ["draft"]

    play(scene)


def test_a_question_that_waited_for_a_pause_and_was_dropped_cannot_be_answered(
    play: Callable[[Scene], None],
) -> None:
    async def scene(room: VoiceRoom) -> None:
        async def murmur() -> None:
            # "Mhm" does not interrupt Pebbo, but Pebbo does not start a sentence into it either.
            await room.gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)

        done = room.meanwhile["structure"] = threading.Event()
        await room.hear(room.sara.id, "Mach jeden Morgen Licht", TEACH, routine=light())
        await _answer_spoken(room)
        await room.while_thinking("structure", murmur)
        done.set()
        await room.personal.wait_for_decisions()
        assert room.spoken == [] and room.statuses() == ["draft"]
        # The murmur becomes a sentence: the question that waited is never spoken.
        await room.interrupt()
        await room.gate.process_frame(VADUserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        assert (await room.says(room.sara.id, "Ja, bitte", YES)).startswith(AGAIN)
        assert room.statuses() == ["draft"]

    play(scene)


async def _end(room: VoiceRoom) -> None:
    room.end()


async def _nothing_left(room: VoiceRoom) -> None:
    """The next conversation knows of no question, and nobody hears one."""
    assert await room.reply() == ""
    talk = room.state.routines
    assert talk.question is None and talk.last is None and not talk.ended
    assert await room.says(room.sara.id, "Ja, bitte", YES) == NOTHING_OPEN


@pytest.mark.parametrize("step", ["decide", "structure"])
def test_a_conversation_that_ends_while_pebbo_learns_leaves_no_question(
    play: Callable[[Scene], None], step: Kind
) -> None:
    async def scene(room: VoiceRoom) -> None:
        done = room.meanwhile[step] = threading.Event()
        await room.hear(room.sara.id, "Mach jeden Morgen Licht", TEACH, routine=light())
        await room.while_thinking(step, lambda: _end(room))
        done.set()
        await _nothing_left(room)
        assert room.statuses() == [], "there is nobody left to say yes to a draft"

    play(scene)


@pytest.mark.parametrize("consent", ["anderes", "aenderung", "ablehnung", "zustimmung", "", "broken"])
def test_a_conversation_that_ends_during_the_second_look_leaves_no_question(
    play: Callable[[Scene], None], consent: str
) -> None:
    async def scene(room: VoiceRoom) -> None:
        await room.teach()
        done = room.meanwhile["consent"] = threading.Event()
        # An empty meaning is no usable answer, "broken" is none at all.
        await room.hear(room.sara.id, "Ja, also", YES, consent=consent, routine=light("08:00"))
        if consent == "broken":
            room.script.consent = RuntimeError("synthetic failure")
        await room.while_thinking("consent", lambda: _end(room))
        done.set()
        await _nothing_left(room)
        assert room.statuses() == ["draft"]

    play(scene)


def test_a_spoken_no_discards_the_draft(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        await room.teach()
        assert await room.says(room.sara.id, "Nein, lass das", YES, consent="ablehnung") == DISCARDED
        assert room.statuses() == []

    play(scene)


def test_the_owners_voice_alone_never_approves(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        unlock = light("16:00", name="Haustür auf")
        unlock["actions"][0] |= {"tool": TURN_OFF, "arguments": {"name": "Haustür"}}
        said = await room.says(room.sara.id, "Schliess um vier die Haustür auf", TEACH, routine=unlock)
        assert NEEDS_YOU in said and said.endswith(SAVE_QUESTION)
        said = await room.says(room.sara.id, "Ja, speichere die Routine", YES)
        assert said == "Danke! «Haustür auf» gilt, sobald du sie im Kontrollzentrum freigibst."
        book = routine_book(room.store)
        [routine] = book.routines()
        assert routine.waiting_for_owner and routine.approved_by is None

        # Nor does it renew an approval that is missing.
        assert book.set_status(routine, "paused")
        resume: Call = ("pause_routine", {"name": "Haustür auf", "resume": True})
        said = await room.says(room.sara.id, "Lass die Routine wieder laufen", resume, consent="bitte")
        assert said == "«Haustür auf» muss zuerst der Besitzer im Kontrollzentrum freigeben."
        assert room.statuses() == ["paused"]

        # A valid approval does not make the voice enough either.
        [routine] = book.routines()
        active = book.activate(routine, approved_by=room.sara.id)
        assert active is not None and book.set_status(active, "paused")
        said = await room.says(room.sara.id, "Lass die Routine wieder laufen", resume, consent="bitte")
        assert said.startswith("«Haustür auf» darf nur der Besitzer wieder laufen lassen")
        assert room.statuses() == ["paused"]

    play(scene)


def test_voice_can_resume_an_older_routine_with_a_missing_tool(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        room.registry.guard = Approvals(room.store, room.registry)
        routine_book(room.store).add(
            room.sara.id,
            "Abends",
            "",
            {"type": "time", "at": "16:00"},
            [],
            [{"type": "tool", "tool": "missing", "arguments": {}}],
            cooldown_minutes=5,
            daily_limit=3,
            status="paused",
        )
        resume: Call = ("pause_routine", {"name": "Abends", "resume": True})
        said = await room.says(room.sara.id, "Lass Abends wieder laufen", resume, consent="bitte")
        assert "läuft wieder" in said and room.statuses() == ["active"]

    play(scene)


def test_only_a_recognised_voice_pauses_a_routine(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        await room.teach()
        await room.says(room.sara.id, "Ja, speichere die Routine", YES)
        pause: Call = ("pause_routine", {"name": "Morgenlicht"})
        assert await room.says(room.sara.id, "Pausier sie", pause, consent="bitte", seconds=0.5) == UNSURE
        assert room.statuses() == ["active"]
        room.tap._chunks = []  # The real tap also hears the silence before a sentence.
        said = await room.says(room.sara.id, "Pausier das Morgenlicht bitte", pause, consent="bitte")
        assert said == "«Morgenlicht» ist pausiert." and room.statuses() == ["paused"]

    play(scene)
