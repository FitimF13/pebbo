"""Only turns in which a person's own voice was recognised are theirs.

What Pebbo keeps as a person's words, what it tells about them and what it does for them all
need their voice in the turn itself. Audio runs through the real speaker tap and the
identification finishes when the test lets it, before, during or after the turn is handled.
"""

import asyncio
import threading
import time
from collections.abc import Callable, Coroutine
from typing import Any

import numpy as np
import pytest
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    Frame,
    InputAudioRawFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSSpeakFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection

from pebbo.people.speaker import MIN_SECONDS, SAMPLE_RATE, Identification
from pebbo.store import QUOTED_SUMMARY, WITHDRAWN_SUMMARY, Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.registry import (
    GUEST_UNKNOWN,
    VOICE_UNSURE,
    ContextSource,
    Tool,
    ToolContext,
    ToolRegistry,
    ToolResult,
)
from pebbo.voice import assistant
from pebbo.voice.assistant import ActionGate, PersonalContext, user_texts
from pebbo.voice.session import ConversationState
from pebbo.voice.speaker_tap import SpeakerTap
from pebbo.voice.summary import keep_summary

COFFEE = "Ich trinke meinen Kaffee ohne Zucker."
TEA = "Ich trinke am liebsten Pfefferminztee."
TENNIS = "Ich spiele am Montag Tennis."
GUEST = 9
# What Pebbo keeps about Sara, and what her devices report.
DENTIST = "Hat am Freitag einen Zahnarzttermin"
GIFT = "Geschenk für Alex kaufen"
SEASIDE = "Sara sagte: «Ich fahre im Juli ans Meer.»"
LIGHT = "Licht Küche: an"
PERSONAL = (DENTIST, GIFT, SEASIDE, LIGHT, "Sara")
REMEMBER = [("remember", {"text": "Trinkt gern Pfefferminztee", "explicit": True})]
Actions = list[tuple[str, dict[str, Any]]]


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


class Decisions:
    """Stands in for the action agent's model: scripted actions, and what the model was told."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.next: Actions = []
        self.told: list[tuple[str, list[str]]] = []
        self.waiting: threading.Event | None = None
        monkeypatch.setattr(assistant, "choose_actions", self._choose)

    def _choose(
        self,
        _url: str,
        _model: str,
        _tools: Any,
        _messages: Any,
        name: str,
        facts: Any = (),
        reminders: Any = (),
        devices: Any = (),
    ) -> Actions:
        self.told.append((name, [*facts, *reminders, *devices]))
        if self.waiting is not None:
            assert self.waiting.wait(10)
        actions, self.next = self.next, []
        return actions

    def hold(self) -> threading.Event:
        """The model takes until the event is set to decide."""
        self.waiting = threading.Event()
        return self.waiting


class Room:
    """A conversation with audio, identification, turns and its end, without models.

    With ``decisions`` Pebbo also acts: Sara has things Pebbo knows about her, and there is a
    device state and a tool only the owner may use.
    """

    def __init__(self, decisions: Decisions | None = None) -> None:
        self.store = Store(":memory:")
        self.sara = self.store.add_person("Sara", "owner")
        self.alex = self.store.add_person("Alex", "adult")
        self.voices = Voices()
        self.state = ConversationState(self.store, self.voices)  # type: ignore[arg-type]
        # Seconds of silence the test lets pass.
        self.silence = 0.0
        self.tap = SpeakerTap(self.state, clock=lambda: time.monotonic() + self.silence)
        self.context = LLMContext()
        self.decisions = decisions
        self.gate = ActionGate()
        self.spoken: list[Frame] = []
        self.unlocked: list[str | None] = []
        if decisions is None:
            self.personal = PersonalContext(self.state, on_history_dropped=self._keep)
        else:
            self.store.add_memory(self.sara.id, "fact", DENTIST)
            self.store.add_memory(self.sara.id, "summary", SEASIDE, source=QUOTED_SUMMARY)
            self.store.add_reminder(self.sara.id, GIFT, time.time() + 3600)
            self.personal = PersonalContext(
                self.state,
                "http://127.0.0.1:11434",
                "test",
                registry=self._tools(),
                gate=self.gate,
                on_history_dropped=self._keep,
            )

        async def push(_frame: Frame, _direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
            return None

        async def speak(frame: Frame, _direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
            self.spoken.append(frame)

        self.tap.push_frame = push  # type: ignore[method-assign,assignment]
        self.personal.push_frame = push  # type: ignore[method-assign,assignment]
        self.gate.push_frame = speak  # type: ignore[method-assign,assignment]

    def _tools(self) -> ToolRegistry:
        async def unlock(context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
            self.unlocked.append(context.person.name if context.person else None)
            return ToolResult("Die Tür ist offen.", outcome="unlocked")

        async def devices(_context: ToolContext) -> str:
            return LIGHT

        registry = builtin_tools()
        registry.register(Tool("unlock_door", "Öffnet die Haustür.", {"type": "object"}, unlock, "owner"))
        registry.add_context(ContextSource("home", devices))
        return registry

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

    async def ask(self, who: int, text: str, actions: Actions, seconds: float = 2.0) -> list[str]:
        """A turn the action agent answers with ``actions``. Returns what Pebbo says it did."""
        assert self.decisions is not None
        self.decisions.next = list(actions)
        await self.speak(who, seconds)
        self.write(text)
        await self.handle()
        said = await self.acted()
        await self.answer()
        return said

    async def acted(self) -> list[str]:
        """Let the answer pass and return what Pebbo says after it about what it did."""
        for frame in (LLMFullResponseStartFrame(), LLMTextFrame("Gern!"), LLMFullResponseEndFrame()):
            await self.gate.process_frame(frame, FrameDirection.DOWNSTREAM)
        await self.personal.wait_for_decisions()
        said = [frame.text for frame in self.spoken if isinstance(frame, TTSSpeakFrame)]
        self.spoken.clear()
        return said

    def told(self) -> str:
        """What the language model was told for the last turn, without the conversation itself."""
        first = self.context.get_messages()[0]
        assert isinstance(first, dict) and first["role"] == "system"
        return str(first["content"])

    def heard(self) -> list[str]:
        """The turns in the language model's context."""
        return user_texts(self.context)

    def facts(self, person: Person) -> list[str]:
        return [m.text for m in self.store.facts(person.id)]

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


def scene(play: Callable[[Room], Coroutine[Any, Any, None]], decisions: Decisions | None = None) -> Room:
    room = Room(decisions)
    asyncio.run(play(room))
    return room


@pytest.fixture
def decisions(monkeypatch: pytest.MonkeyPatch) -> Decisions:
    return Decisions(monkeypatch)


def nothing_personal(room: Room) -> None:
    """The last turn was handled without anything Pebbo keeps about Sara."""
    assert room.decisions is not None
    assert not any(text in room.told() for text in PERSONAL), room.told()
    assert room.decisions.told[-1] == ("Gast", [])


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


def test_a_recognised_turn_is_answered_with_what_pebbo_knows_and_acted_on(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        assert await room.ask(room.sara.id, "Merk dir, ich trinke gern Pfefferminztee", REMEMBER) == [
            "Hab ich mir gemerkt: Trinkt gern Pfefferminztee."
        ]
        assert all(text in room.told() for text in PERSONAL)
        assert decisions.told[-1] == ("Sara", [DENTIST, GIFT, LIGHT])
        assert await room.ask(room.sara.id, "Mach bitte die Tür auf", [("unlock_door", {})]) == [
            "Die Tür ist offen."
        ]

    room = scene(play, decisions)
    assert room.facts(room.sara) == ["Trinkt gern Pfefferminztee", DENTIST]
    assert room.unlocked == ["Sara"]


def test_a_voice_still_being_identified_gets_nothing_of_the_person_before(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await room.ask(room.sara.id, "Hallo Pebbo", [])
        late = room.hold(GUEST)
        said = await room.ask(
            GUEST,
            "Was weisst du über mich? Merk dir, ich trinke gern Pfefferminztee, vergiss den Zahnarzt "
            "und mach die Tür auf",
            [*REMEMBER, ("forget", {"what": "Zahnarzt"}), ("unlock_door", {})],
        )
        assert room.state.person == room.sara  # Pebbo answers on, the conversation flows.
        nothing_personal(room)
        assert said == [VOICE_UNSURE]
        await room.finish(late)
        assert room.state.person is None

    room = scene(play, decisions)
    assert room.facts(room.sara) == [DENTIST] and room.facts(room.alex) == []
    assert room.unlocked == []


def test_another_persons_late_voice_acts_for_neither(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await room.ask(room.sara.id, "Hallo Pebbo", [])
        late, deciding = room.hold(room.alex.id), decisions.hold()
        decisions.next = [*REMEMBER, ("unlock_door", {})]
        await room.speak(room.alex.id)
        room.write("Merk dir, ich trinke gern Pfefferminztee, und mach die Tür auf")
        await room.handle()
        # The voice is recognised as Alex while the model still decides. The turn was handled
        # as Sara's, so it is nobody's.
        await room.finish(late)
        deciding.set()
        assert await room.acted() == [VOICE_UNSURE]
        nothing_personal(room)

    room = scene(play, decisions)
    assert room.facts(room.sara) == [DENTIST] and room.facts(room.alex) == []
    assert room.unlocked == []


def test_the_persons_own_late_voice_still_lets_pebbo_act(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await room.ask(room.sara.id, "Hallo Pebbo", [])
        late, deciding = room.hold(room.sara.id), decisions.hold()
        decisions.next = list(REMEMBER)
        await room.speak(room.sara.id)
        room.write("Merk dir, ich trinke gern Pfefferminztee")
        await room.handle()
        await room.finish(late)
        deciding.set()
        assert await room.acted() == ["Hab ich mir gemerkt: Trinkt gern Pfefferminztee."]
        nothing_personal(room)  # Neither the answer nor the decision waited for the voice.

    room = scene(play, decisions)
    assert room.facts(room.sara) == ["Trinkt gern Pfefferminztee", DENTIST]


def test_short_and_unclear_turns_keep_the_conversation_but_nothing_personal(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await room.ask(room.sara.id, COFFEE, [])
        # Too short to identify: the conversation goes on, and what the agent picked up in
        # passing is dropped without a word.
        quiet = [("remember", {"text": "Trinkt gern Pfefferminztee", "explicit": False})]
        assert await room.ask(GUEST, "Ja gern", quiet, seconds=0.8) == []
        assert room.state.person == room.sara and room.heard() == [COFFEE, "Ja gern"]
        nothing_personal(room)

        room.voices.unclear.add(GUEST)
        said = await room.ask(GUEST, "Vergiss den Zahnarzt", [("forget", {"what": "Zahnarzt"})], seconds=1.5)
        assert said == [VOICE_UNSURE]
        assert room.state.person == room.sara and len(room.heard()) == 3
        nothing_personal(room)

        # Sara's next whole sentence is hers again, whatever was heard in between.
        assert await room.ask(room.sara.id, "Mach bitte die Tür auf", [("unlock_door", {})]) == [
            "Die Tür ist offen."
        ]
        assert DENTIST in room.told()

    room = scene(play, decisions)
    assert room.facts(room.sara) == [DENTIST] and room.unlocked == ["Sara"]


def test_a_turn_without_any_voice_is_nobodys(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await room.ask(room.sara.id, "Hallo Pebbo", [])
        decisions.next = [*REMEMBER, ("unlock_door", {})]
        room.write("Merk dir, ich trinke gern Pfefferminztee, und mach die Tür auf")
        await room.handle()  # A sentence arrives, but no audio was heard for it.
        assert await room.acted() == [VOICE_UNSURE]
        nothing_personal(room)

    room = scene(play, decisions)
    assert room.facts(room.sara) == [DENTIST] and room.unlocked == []


@pytest.mark.parametrize("first", ["person", "guest"])
def test_two_voices_in_one_turn_are_nobodys(decisions: Decisions, first: str) -> None:
    async def play(room: Room) -> None:
        await room.ask(room.sara.id, "Hallo Pebbo", [])
        decisions.next = [("forget", {"what": "Zahnarzt"}), ("unlock_door", {})]
        # Together the audio sounds like Sara, who spoke longer.
        if first == "person":
            await room.speak(room.sara.id, 4.0)
            await room.speak(GUEST, 1.5)
        else:
            await room.speak(GUEST, 1.5)
            await room.speak(room.sara.id, 4.0)
        room.write("Wie spät ist es? Vergiss den Zahnarzt und mach die Tür auf")
        await room.handle()
        assert room.state.person == room.sara
        assert await room.acted() == [VOICE_UNSURE]
        nothing_personal(room)
        room.end()

    room = scene(play, decisions)
    assert room.facts(room.sara) == [DENTIST] and room.unlocked == []
    assert not any("Zahnarzt und" in quote for quote in room.quotes(room.sara))


def test_a_request_said_with_pauses_is_still_the_persons(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        # The wake word and the request, each too short to identify alone.
        decisions.next = list(REMEMBER)
        await room.speak(room.sara.id, 0.6)
        await room.speak(room.sara.id, 0.8)
        room.write("Hey Pebbo, merk dir, ich trinke gern Pfefferminztee")
        await room.handle()
        assert DENTIST in room.told()
        assert await room.acted() == ["Hab ich mir gemerkt: Trinkt gern Pfefferminztee."]

        # Sara goes on before Pebbo has answered: the audio also holds her turn before, but
        # what she says now is long enough to be recognised on its own.
        decisions.next = [("unlock_door", {})]
        await room.speak(room.sara.id, 1.5)
        room.write("und mach bitte die Tür auf")
        await room.handle()
        assert DENTIST in room.told()
        assert await room.acted() == ["Die Tür ist offen."]

    room = scene(play, decisions)
    assert room.unlocked == ["Sara"]


def test_a_voice_right_after_the_persons_turn_is_not_taken_for_the_person(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await room.speak(room.sara.id, 4.0)
        room.write("Hallo Pebbo")
        await room.handle()
        await room.acted()
        # Pebbo has not spoken yet, so the audio still holds Sara's turn and sounds like her.
        decisions.next = [("unlock_door", {})]
        await room.speak(GUEST, 1.5)
        room.write("Mach die Tür auf")
        await room.handle()
        assert room.state.person == room.sara
        assert await room.acted() == [VOICE_UNSURE]
        nothing_personal(room)

    assert scene(play, decisions).unlocked == []


def test_speech_from_before_a_longer_silence_is_not_identified_with_the_next(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        # Sara talks in the room while Pebbo sleeps. A minute later someone wakes Pebbo with
        # a short sentence, which together with her audio would sound like her.
        await room.speak(room.sara.id, 4.0)
        await room.state.settled()
        room.silence += 60
        said = await room.ask(GUEST, "Pebbo, Tür auf", [("unlock_door", {})], seconds=0.8)
        assert said == [VOICE_UNSURE]
        nothing_personal(room)
        # A whole sentence is identified without her audio, too.
        assert await room.ask(GUEST, "Mach bitte die Tür auf", [("unlock_door", {})]) == [GUEST_UNKNOWN]
        assert room.state.person is None

    assert scene(play, decisions).unlocked == []


def test_an_introduction_in_an_unsure_turn_still_works(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await room.ask(room.sara.id, "Hallo Pebbo", [])
        said = await room.ask(GUEST, "Ich bin Mia", [("introduce", {"name": "Mia"})], seconds=0.8)
        assert said == ["Sag mir bitte noch einen Satz, Mia, damit ich mir deine Stimme merken kann."]
        nothing_personal(room)
        # The next sentence is long enough: Mia is a guest now, and her voice is kept for her name.
        said = await room.ask(GUEST, "Ich bin heute zu Besuch und bleibe bis morgen", [], seconds=3.0)
        assert room.state.person is None and room.heard() == ["Ich bin heute zu Besuch und bleibe bis morgen"]
        assert len(said) == 1 and "Mia" in said[0]

    room = scene(play, decisions)
    assert [claim.claimed_name for claim in room.store.voice_claims()] == ["Mia"]


def test_asking_to_forget_in_an_unsure_turn_only_stops_the_use_of_quotes(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await room.ask(room.sara.id, "Hallo Pebbo", [])
        assert await room.ask(GUEST, "Vergiss das bitte", [("forget", {"what": "das"})], seconds=0.8) == [
            VOICE_UNSURE
        ]

    room = scene(play, decisions)
    # Nothing is deleted. The quote stays visible, Pebbo only stops using it.
    assert room.facts(room.sara) == [DENTIST]
    kept = room.store.memories(room.sara.id, kind="summary", source=WITHDRAWN_SUMMARY)
    assert [m.text for m in kept] == [SEASIDE]
