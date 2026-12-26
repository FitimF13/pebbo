"""Only turns in which a person's own voice was recognised are theirs.

What Pebbo keeps as a person's words, what it tells about them and what it does for them all
need their voice in the turn itself. Audio runs through the real speaker tap and the
identification finishes when the test lets it, before, during or after the turn is handled.
"""

import asyncio
import threading
import time
from collections.abc import Callable, Coroutine, Iterator
from typing import Any

import numpy as np
import pytest
from consents import known_by_voice, pause
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InputAudioRawFrame,
    InterruptionFrame,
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

from pebbo.people.speaker import MIN_SECONDS, SAMPLE_RATE, Identification, best_match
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
from pebbo.voice.assistant import ActionGate, PersonalContext, user_messages, user_texts
from pebbo.voice.session import ConversationState
from pebbo.voice.speaker_tap import SpeakerTap
from pebbo.voice.summary import keep_summary

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

COFFEE = "Ich trinke meinen Kaffee ohne Zucker."
TEA = "Ich trinke am liebsten Pfefferminztee."
TENNIS = "Ich spiele am Montag Tennis."
GUEST = 9
OTHER_GUEST = 8
# What Pebbo keeps about Sara, and what her devices report.
DENTIST = "Hat am Freitag einen Zahnarzttermin"
GIFT = "Geschenk für Alex kaufen"
# What someone says to Pebbo's question whether to forget a fact.
YES = "Ja, vergiss den Eintrag"
SEASIDE = "Sara sagte: «Ich fahre im Juli ans Meer.»"
LIGHT = "Licht Küche: an"
PERSONAL = (DENTIST, GIFT, SEASIDE, LIGHT, "Sara")
REMEMBER = [("remember", {"text": "Trinkt gern Pfefferminztee", "explicit": True})]
Actions = list[tuple[str, dict[str, Any]]]
# Nothing listens here. Every request to a model is answered by the stand-ins below.
NO_SERVER = "http://127.0.0.1:1"
# Made-up words that only ever appear where a test put them: in what Sara said, in what Pebbo
# answered her and in what Pebbo keeps about her.
SAID = "Mein Fahrradschloss hat die Zahlen Quarzlibelle."
ANSWERED = "Dein Zahnarzt ist am Freitag, sagte ich doch: Zimtkolibri."
MARKERS = ("Quarzlibelle", "Zimtkolibri", *PERSONAL)


class Voices:
    """Stands in for the voice model: the loudness of synthetic audio says who speaks."""

    @staticmethod
    def enrol(store: Store, person: Person) -> Person:
        return known_by_voice(store, person, np.eye(16, dtype=np.float32)[person.id])

    def __init__(self) -> None:
        self.unclear: set[int] = set()
        self.waiting: dict[int, threading.Event] = {}
        # One entry for each identification that waits for such an event right now.
        self.held: list[int] = []
        # Whom Pebbo learned from which fingerprint.
        self.learned: list[tuple[int, np.ndarray]] = []

    def identify(self, samples: np.ndarray) -> Identification | None:
        level = round(float(np.median(samples)) * 10)
        if level in self.waiting:
            self.held.append(level)
            try:
                assert self.waiting[level].wait(10)
            finally:
                self.held.remove(level)
        if len(samples) < SAMPLE_RATE * MIN_SECONDS:
            return None
        # Every voice has its own fingerprint, and audio of several voices a mix of them.
        embedding = np.zeros(16, dtype=np.float32)
        levels, amounts = np.unique(np.round(samples * 10).astype(int), return_counts=True)
        embedding[levels] = amounts / len(samples)
        if level in self.unclear:
            return Identification(None, 0.5, embedding)
        # Two voices of equal length sound like neither, not like a person whose number lies between.
        stranger = level in (GUEST, OTHER_GUEST) or level not in levels
        return Identification(None if stranger else level, 0.2 if stranger else 0.9, embedding)

    def learn(self, person: Person, embedding: np.ndarray) -> None:
        self.learned.append((person.id, embedding))


class Decisions:
    """Stands in for the action agent's model: scripted actions, and what the model was told."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.next: Actions = []
        self.told: list[tuple[str, list[str]]] = []
        # The conversation the agent's model was sent for each decision, and for each second look.
        self.seen: list[list[str]] = []
        self.second_looks: list[list[str]] = []
        self.questions: list[str] = []
        self.waiting: threading.Event | None = None
        # Requests to a model that nothing here stands in for.
        self.unexpected = 0
        monkeypatch.setattr(assistant, "choose_actions", self._choose)
        monkeypatch.setattr(assistant, "check_consent", self._look_again)
        monkeypatch.setattr("pebbo.voice.ollama_setup.llm_request", self._unexpected)
        monkeypatch.setattr("pebbo.voice.actions.llm_request", self._unexpected)

    def _choose(
        self,
        _url: str,
        _model: str,
        _tools: Any,
        messages: Any,
        name: str,
        facts: Any = (),
        reminders: Any = (),
        devices: Any = (),
        question: str = "",
        timeout: float = 30.0,
        *,
        language: str = "de",
        allowed: Callable[[], bool] | None = None,
    ) -> Actions:
        # Taken before the test can see this decision: a later one must not get what this one is
        # meant to do, and the test may already prepare the wait of the next.
        waiting = self.waiting
        actions, self.next = self.next, []
        self.seen.append([str(message["content"]) for message in messages])
        self.questions.append(question)
        self.told.append((name, [*facts, *reminders, *devices]))
        if waiting is not None:
            assert waiting.wait(10)
        return actions

    def _look_again(
        self, _url: str, _model: str, messages: Any, _name: str, _action: str, **_options: Any
    ) -> str:
        self.second_looks.append([str(message["content"]) for message in messages])
        return "given"

    def _unexpected(self, *_request: Any, **_options: Any) -> bytes:
        self.unexpected += 1
        raise AssertionError("A request to a model that the test does not stand in for")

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
        self.sara = Voices.enrol(self.store, self.store.add_person("Sara", "owner"))
        self.alex = Voices.enrol(self.store, self.store.add_person("Alex", "adult"))
        self.voices = Voices()
        self.state = ConversationState(self.store, self.voices)  # type: ignore[arg-type]
        self._settled = self.state.settled
        self.state.settled = self._heard  # type: ignore[method-assign]
        # Seconds of silence the test lets pass.
        self.silence = 0.0
        self.tap = SpeakerTap(self.state, clock=lambda: time.monotonic() + self.silence)
        self.context = LLMContext()
        self.decisions = decisions
        self.gate = ActionGate()
        self.frames: list[Frame] = []
        # What the language model was sent, newest last.
        self.sent: list[LLMContext] = []
        self.unlocked: list[str | None] = []
        self.switched: list[str | None] = []
        if decisions is None:
            self.personal = PersonalContext(self.state, on_history_dropped=self._keep)
        else:
            self.store.add_memory(self.sara.id, "fact", DENTIST)
            self.store.add_memory(self.sara.id, "summary", SEASIDE, source=QUOTED_SUMMARY)
            self.store.add_reminder(self.sara.id, GIFT, time.time() + 3600)
            self.personal = PersonalContext(
                self.state,
                NO_SERVER,
                "test",
                registry=self._tools(),
                gate=self.gate,
                on_history_dropped=self._keep,
            )

        async def push(_frame: Frame, _direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
            return None

        async def speak(frame: Frame, _direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
            self.frames.append(frame)

        self.tap.push_frame = push  # type: ignore[method-assign,assignment]
        self.personal.push_frame = self._send  # type: ignore[method-assign,assignment]
        self.gate.push_frame = speak  # type: ignore[method-assign,assignment]

    async def _heard(self, timeout: float = 0.6) -> None:
        """Where Pebbo waits for the identification, only one the test holds back can be too late.

        On a busy computer even the stand-in can take longer than the 0.6 s. A turn that has nothing
        to do with this would then come from someone unknown.
        """

        async def others() -> None:
            while sum(not task.done() for task in self.state._identifying) > len(self.voices.held):
                await asyncio.sleep(0.02)

        await asyncio.wait_for(others(), 10)
        await self._settled(timeout)

    async def _send(self, frame: Frame, _direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
        if isinstance(frame, LLMContextFrame):
            self.sent.append(frame.context)

    def _tools(self) -> ToolRegistry:
        async def unlock(context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
            self.unlocked.append(context.person.name if context.person else None)
            return ToolResult("Die Tür ist offen.", outcome="unlocked")

        async def devices(_context: ToolContext) -> str:
            return LIGHT

        async def switch(context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
            self.switched.append(context.person.name if context.person else None)
            return ToolResult("Das Licht ist an.", outcome="switched")

        registry = builtin_tools()
        registry.register(Tool("unlock_door", "Öffnet die Haustür.", {"type": "object"}, unlock, "owner"))
        # Like a device of the home: the sentence is read a second time before it is switched.
        registry.register(
            Tool("switch_light", "Schaltet das Licht ein.", {"type": "object"}, switch, consent=True)
        )
        registry.add_context(ContextSource("home", devices))
        return registry

    def _keep(self, person: Person, messages: list[dict[str, Any]]) -> None:
        keep_summary(self.store, person, messages)

    async def speak(self, who: int, seconds: float = 2.0) -> None:
        await self.start_speaking()
        await self.audio(who, seconds)
        await self.stop_speaking()

    async def start_speaking(self) -> None:
        await self.tap.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)

    async def audio(self, who: int, seconds: float) -> None:
        samples = np.full(int(SAMPLE_RATE * seconds), who * 3277, dtype=np.int16)
        frame = InputAudioRawFrame(audio=samples.tobytes(), sample_rate=SAMPLE_RATE, num_channels=1)
        await self.tap.process_frame(frame, FrameDirection.DOWNSTREAM)

    async def stop_speaking(self) -> None:
        await self.tap.process_frame(VADUserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)

    def write(self, text: str) -> None:
        """All that was said until now is transcribed, and Pipecat writes it into the context."""
        self.state.words_arrived(text, True)
        self.context.add_message({"role": "user", "content": text})

    async def say(self, *stretches: tuple[int, float, str]) -> str:
        """One turn of several stretches of speech, each with its own transcript."""
        for who, seconds, words in stretches:
            await self.speak(who, seconds)
            self.state.words_arrived(words, True)
        text = " ".join(words for _who, _seconds, words in stretches)
        self.context.add_message({"role": "user", "content": text})
        return text

    async def handle(self) -> None:
        await self.personal._handle_context(LLMContextFrame(self.context), FrameDirection.DOWNSTREAM)

    async def answer(self, text: str = "Schön!") -> None:
        """Pebbo says its answer to the end, and Pipecat writes it into the context."""
        await self.begin_answer()
        self.context.add_message({"role": "assistant", "content": text})
        await self.personal.process_frame(BotStoppedSpeakingFrame(), FrameDirection.UPSTREAM)

    async def begin_answer(self) -> None:
        for processor in (self.tap, self.personal):
            await processor.process_frame(BotStartedSpeakingFrame(), FrameDirection.UPSTREAM)

    async def turn(self, who: int, text: str, seconds: float = 2.0) -> None:
        await self.speak(who, seconds)
        self.write(text)
        await self.handle()
        await self.answer()

    async def agree_to_forget(self, who: int, fact: str) -> list[str]:
        """Say yes after Pebbo has asked to its end whether to forget this fact."""
        await self.answer(f"Soll ich «{fact}» vergessen?")
        self.gate.heard(self.gate._turn)
        return await self.ask(who, YES, [("forget", {"what": fact})])

    async def ask(
        self, who: int, text: str, actions: Actions, seconds: float = 2.0, answer: str = "Schön!"
    ) -> list[str]:
        """A turn the action agent answers with ``actions``. Returns what Pebbo says it did."""
        assert self.decisions is not None
        self.decisions.next = list(actions)
        await self.speak(who, seconds)
        self.write(text)
        await self.handle()
        said = await self.acted()
        await self.answer(answer)
        return said

    async def acted(self) -> list[str]:
        """Let the answer pass and return what Pebbo says after it about what it did."""
        for frame in (LLMFullResponseStartFrame(), LLMTextFrame("Gern!"), LLMFullResponseEndFrame()):
            await self.gate.process_frame(frame, FrameDirection.DOWNSTREAM)
        await self.personal.wait_for_decisions()
        said = [frame.text for frame in self.frames if isinstance(frame, TTSSpeakFrame)]
        if said:
            self.gate.on_played()  # Nobody cut it off.
        self.frames.clear()
        return said

    def told(self) -> str:
        """What the language model was told for the last turn, without the conversation itself."""
        first = self.sent[-1].get_messages()[0]
        assert isinstance(first, dict) and first["role"] == "system"
        return str(first["content"])

    def heard(self) -> list[str]:
        """The turns the language model was sent for the last turn."""
        return user_texts(self.sent[-1])

    def conversation(self) -> list[str]:
        """Everything the language model was sent for the last turn after Pebbo's own context."""
        return [str(m["content"]) for m in self.sent[-1].get_messages()[1:] if isinstance(m, dict)]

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
        while self.state._identifying:
            await asyncio.gather(*self.state._identifying)

    def end(self) -> None:
        self.personal.end_conversation(self.context)

    def quotes(self, person: Person) -> list[str]:
        return [m.text for m in self.store.memories(person.id, kind="summary", source=QUOTED_SUMMARY)]


def scene(play: Callable[[Room], Coroutine[Any, Any, None]], decisions: Decisions | None = None) -> Room:
    room = Room(decisions)
    asyncio.run(play(room))
    return room


@pytest.fixture
def decisions(monkeypatch: pytest.MonkeyPatch) -> Iterator[Decisions]:
    decisions = Decisions(monkeypatch)
    yield decisions
    assert decisions.unexpected == 0


def nothing_personal(room: Room) -> None:
    """The last turn was handled without anything Pebbo keeps about Sara."""
    assert room.decisions is not None
    assert not any(text in room.told() for text in PERSONAL), room.told()
    assert room.decisions.told[-1] == ("Gast", [])


def stands_alone(room: Room, text: str) -> None:
    """Both models got the last turn alone: nothing said, answered or kept before it."""
    assert room.decisions is not None
    assert room.conversation() == [text]
    assert room.decisions.seen[-1] == [text]
    assert room.decisions.told[-1] == ("Gast", [])
    sent = " ".join(str(m["content"]) for m in room.sent[-1].get_messages() if isinstance(m, dict))
    assert not any(marker in sent for marker in MARKERS), sent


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


@pytest.mark.parametrize("ends", ["paused", "taken back", "no consent recorded"])
def test_without_a_consent_a_stored_voice_is_a_guests_and_nobody_elses(
    monkeypatch: pytest.MonkeyPatch, decisions: Decisions, ends: str
) -> None:
    """Compared as the real recogniser does, with the voices the store hands out (decision 183)."""
    embed = Voices.identify

    async def play(room: Room) -> None:
        def identify(voices: Voices, samples: np.ndarray) -> Identification | None:
            heard = embed(voices, samples)
            return heard and Identification(
                *best_match(heard.embedding, room.store.voiceprints()), heard.embedding
            )

        monkeypatch.setattr(Voices, "identify", identify)
        sara, alex = room.sara, room.alex
        await room.ask(sara.id, COFFEE, [])
        assert room.state.person is not None and room.state.person.id == sara.id
        await room.ask(alex.id, TENNIS, [])
        kept = room.facts(sara)
        if ends == "paused":
            pause(room.store, sara)
        elif ends == "taken back":
            room.store.withdraw_voice(sara.id)
        else:
            # As after an update: the switch and the voice are there, but nobody agreed.
            database, _lock = room.store.extension("")
            database.execute("DELETE FROM voice_consents WHERE person_id = ?", (sara.id,))

        assert await room.ask(sara.id, TEA, REMEMBER) == [GUEST_UNKNOWN]
        stands_alone(room, TEA)
        turn = room.state.turns[-1]
        assert room.state.person is None and turn.by_guests() and not turn.doubtful
        assert (turn.acts_for, turn.surely_from) == (None, None)
        assert room.facts(sara) == kept and room.facts(alex) == []
        # Alex is still recognised, and gets nothing of what the unknown voice said.
        await room.ask(alex.id, "Danke Pebbo", [])
        assert room.state.person is not None and room.state.person.id == alex.id
        assert not any(TEA in text for text in room.conversation())

    scene(play, decisions)


def test_a_busy_computer_makes_nobody_a_guest_here(monkeypatch: pytest.MonkeyPatch) -> None:
    """An identification slower than the 0.6 s Pebbo waits only matters where a test holds it back."""
    identify = Voices.identify

    def slowly(voices: Voices, samples: np.ndarray) -> Identification | None:
        time.sleep(0.8)
        return identify(voices, samples)

    monkeypatch.setattr(Voices, "identify", slowly)

    async def play(room: Room) -> None:
        await room.speak(room.sara.id)
        room.write(COFFEE)
        await room.handle()
        assert room.state.person == room.sara and room.state.turns[-1].acts_for == room.sara.id

    scene(play)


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
        assert room.state.person is None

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
        # Pebbo stays quiet, so the next voice is also identified together with Sara's audio. Alone
        # it is clearly Alex, whom Pebbo now takes to be speaking, but the audio holds more than that voice.
        await room.speak(room.alex.id, 1.0)
        room.write(TENNIS)
        await room.handle()
        assert room.state.person == room.alex and not room.state.surely(room.alex.id)
        room.end()

    only_coffee(scene(play))


@pytest.mark.parametrize("call", [[], [(0.7, "Hey Pebbo.")]], ids=["at once", "after a call"])
@pytest.mark.parametrize("order", ["Pebbo first", "the person first"])
@pytest.mark.parametrize("other", ["guest", "alex"])
def test_a_clear_sentence_is_hers_after_the_dropped_words_of_someone_else(
    decisions: Decisions, other: str, order: str, call: list[tuple[float, str]]
) -> None:
    """Whether Pebbo began to speak before or after the voice whose words are dropped."""

    async def play(room: Room) -> None:
        who = GUEST if other == "guest" else room.alex.id
        await room.ask(room.sara.id, "Hallo Pebbo", [])
        if order == "Pebbo first":
            await room.begin_answer()
            await room.start_speaking()
        else:
            await room.start_speaking()
            await room.begin_answer()
        await room.audio(who, 4.0)
        await room.stop_speaking()
        room.state.words_arrived("Mhm", True)
        room.state.words_dropped(True)
        await room.state.settled()
        decisions.next = [("unlock_door", {})]
        await room.say(*((room.sara.id, *each) for each in [*call, (2.0, "Mach bitte die Tür auf")]))
        await room.handle()
        assert room.state.person == room.sara and await room.acted() == ["Die Tür ist offen."]
        # Learned from her sentence alone, never from the audio of both.
        for person_id, embedding in room.voices.learned:
            assert np.flatnonzero(embedding).tolist() == [person_id]

    assert scene(play, decisions).unlocked == ["Sara"]


@pytest.mark.parametrize(
    ("stretches", "guess"),
    [
        # Nobody's words were dropped here, so all of them are in the turn.
        ([("guest", 4.0), ("sara", 2.0)], "sara"),
        ([("alex", 4.0), ("sara", 2.0)], "sara"),
        ([("sara", 2.0), ("alex", 4.0)], "alex"),
        ([("sara", 2.0), ("guest", 4.0)], None),
        # Alone the last stretch says nothing for sure. Then what all of it sounds like counts.
        ([("guest", 4.0), ("sara", 0.6)], None),
        ([("guest", 4.0), ("unclear", 2.0)], None),
        ([("sara", 4.0), ("unclear", 2.0)], "sara"),
        ([("sara", 4.0), ("guest", 2.0)], "sara"),
    ],
)
def test_a_guess_at_who_speaks_never_makes_a_turn_of_two_voices_anyones(
    decisions: Decisions, stretches: list[tuple[str, float]], guess: str | None
) -> None:
    async def play(room: Room) -> None:
        room.voices.unclear.add(OTHER_GUEST)
        await sara_and_pebbo_talk(room)
        decisions.next = [("unlock_door", {}), ("forget", {"what": "Zahnarzt"})]
        who = {"sara": room.sara.id, "alex": room.alex.id, "guest": GUEST, "unclear": OTHER_GUEST}
        text = await room.say(*((who[name], seconds, "Mach die Tür auf") for name, seconds in stretches))
        await room.handle()
        person = room.state.person
        assert (person.name.lower() if person else None) == guess
        assert not any(room.state.surely(each.id) for each in (room.sara, room.alex))
        # One stretch that was surely hers makes it nobody's turn, not a guest's.
        hers = ("sara", 2.0) in stretches
        assert await room.acted() == ([VOICE_UNSURE] if guess or hers else [GUEST_UNKNOWN])
        nothing_personal(room)
        if guess or hers:
            stands_alone(room, text)

    room = scene(play, decisions)
    assert room.unlocked == [] and room.facts(room.sara) == [DENTIST]
    for person_id, embedding in room.voices.learned:
        assert np.flatnonzero(embedding).tolist() == [person_id]


@pytest.mark.parametrize("late", [False, True], ids=["in order", "the request is recognised last"])
@pytest.mark.parametrize(
    ("request_", "word"), [("Mach bitte die Tür auf", "bitte"), ("Open the door", "please")]
)
def test_a_short_word_after_a_clear_request_makes_nobody_a_guest(
    decisions: Decisions, request_: str, word: str, late: bool
) -> None:
    """Pebbo's echo, a clear request and a short word sound like a guest together."""

    async def play(room: Room) -> None:
        await room.ask(room.sara.id, COFFEE, [])
        await room.speak(GUEST, 4.0)
        room.state.words_arrived("Schön", True)
        room.state.words_dropped(True)
        await room.state.settled()
        decisions.next = [("unlock_door", {})]
        held = room.hold(room.sara.id) if late else None
        await room.speak(room.sara.id, 2.0)
        request = room.state._pending
        room.state.words_arrived(request_, True)
        await room.speak(OTHER_GUEST, 0.6)  # Too short to tell whose voice it is.
        if held is not None:
            # Together the audio sounds like the echo, so it is identified before the request is.
            assert room.state._pending is not None
            await room.state._pending
            held.set()
            assert request is not None
            await request
        room.state.words_arrived(word, True)
        text = f"{request_} {word}"
        room.context.add_message({"role": "user", "content": text})
        await room.handle()
        assert await room.acted() == [VOICE_UNSURE]
        nothing_personal(room)
        stands_alone(room, text)
        await room.answer()
        # Her part of the conversation goes on, also with a word that is too short to tell.
        assert room.state.person == room.sara
        assert await room.ask(room.sara.id, "Ja gern", [], seconds=0.8) == []
        stands_alone(room, "Ja gern")
        assert await room.ask(room.sara.id, request_, [("unlock_door", {})]) == ["Die Tür ist offen."]
        assert room.conversation() == [COFFEE, "Schön!", request_]
        # A guest who comes next hears nothing of it.
        await room.ask(GUEST, "Hallo, wer bist du?", [])
        assert room.conversation() == ["Hallo, wer bist du?"]

    assert scene(play, decisions).unlocked == ["Sara"]


@pytest.mark.parametrize("words", ["Vergiss das bitte", "Please forget that"])
@pytest.mark.parametrize("second", ["alex", "guest", "short"])
def test_a_request_to_forget_with_two_voices_withdraws_the_quotes_of_both(
    decisions: Decisions, words: str, second: str
) -> None:
    async def play(room: Room) -> None:
        mia = Voices.enrol(room.store, room.store.add_person("Mia", "adult"))
        for person in (room.alex, mia):
            room.store.add_memory(
                person.id, "summary", f"{person.name} sagte: «Hallo»", source=QUOTED_SUMMARY
            )
        await room.ask(mia.id, "Hallo Pebbo", [])  # The conversation belongs to her.
        who, seconds = {"alex": (room.alex.id, 2.0), "guest": (GUEST, 4.0), "short": (room.sara.id, 0.6)}[
            second
        ]
        await room.say((room.sara.id, 2.0, words), (who, seconds, "und den Rest"))
        await room.handle()
        assert room.quotes(room.sara) == [] and room.quotes(mia) == []
        assert room.quotes(room.alex) == ([] if second == "alex" else ["Alex sagte: «Hallo»"])
        assert DENTIST in room.facts(room.sara)

    scene(play, decisions)


def test_a_sure_request_to_forget_leaves_the_quotes_of_the_person_before(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await room.ask(room.sara.id, "Hallo Pebbo", [])
        await room.ask(room.alex.id, "Vergiss das bitte", [])
        assert room.quotes(room.sara) != []

    scene(play, decisions)


def test_a_direct_change_of_speaker_acts_for_the_second_and_shows_nothing_of_the_first(
    decisions: Decisions,
) -> None:
    async def play(room: Room) -> None:
        await room.ask(room.sara.id, SAID, [], answer=ANSWERED)
        # Sara asks for something, and Alex speaks before Pebbo has answered her.
        deciding = decisions.hold()
        decisions.next = []
        await room.speak(room.sara.id)
        room.write("Wie wird das Wetter?")
        await room.handle()
        decisions.waiting = None
        decisions.next = [("switch_light", {})]
        await room.speak(room.alex.id)
        room.write("Mach das Licht an")
        await room.handle()
        deciding.set()
        assert await room.acted() == ["Das Licht ist an."]
        assert room.switched == ["Alex"]
        assert room.conversation() == ["Mach das Licht an"]
        sent = " ".join(str(m["content"]) for m in room.sent[-1].get_messages() if isinstance(m, dict))
        # The state of the devices is for everyone in the household.
        assert not any(marker in sent for marker in MARKERS if marker != LIGHT), sent
        assert decisions.told[-1][0] == "Alex" and decisions.seen[-1] == ["Mach das Licht an"]

    scene(play, decisions)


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


ROUTINE = [("teach_routine", {"text": "Jeden Morgen Licht"})]


FIRST_REQUESTS = pytest.mark.parametrize(
    ("request_", "actions"),
    [
        ("Merk dir, ich trinke gern Pfefferminztee", REMEMBER),
        ("Remember that I like peppermint tea", REMEMBER),
        ("Mach jeden Morgen Licht", ROUTINE),
        ("Switch the light on every morning", ROUTINE),
        ("Mach das Licht an", [("switch_light", {})]),
        ("Switch the light on", [("switch_light", {})]),
    ],
)


@FIRST_REQUESTS
@pytest.mark.parametrize("who", ["sara", "guest", "still speaking"])
def test_a_first_sentence_whose_voice_is_not_recognised_yet_is_not_called_a_guests(
    decisions: Decisions, request_: str, actions: Actions, who: str
) -> None:
    async def play(room: Room) -> None:
        voice = GUEST if who == "guest" else room.sara.id
        if who == "still speaking":
            # The words are there before the speaker tap has heard the end of the speech.
            decisions.next = list(actions)
            await room.start_speaking()
            await room.audio(voice, 2.0)
            room.write(request_)
            await room.handle()
            said = await room.acted()
            await room.stop_speaking()
            late = threading.Event()
        else:
            late = room.hold(voice)
            said = await room.ask(voice, request_, actions)
        assert said == [VOICE_UNSURE]
        assert "mit einem Gast" not in room.told()
        nothing_personal(room)
        stands_alone(room, request_)
        assert not room.facts(room.alex) and room.facts(room.sara) == [DENTIST] and not room.switched
        if who == "still speaking":
            return  # The rest of that speech reaches into the next turn, which is nobody's as well.
        await room.finish(late)
        # Said again, it counts for whoever it is.
        said = await room.ask(voice, request_, actions)
        if who == "guest":
            assert said == [GUEST_UNKNOWN] and room.state.person is None
            nothing_personal(room)
        else:
            assert GUEST_UNKNOWN not in said and VOICE_UNSURE not in said
            assert DENTIST in room.told() and decisions.told[-1][0] == "Sara"
            assert room.switched == (["Sara"] if actions[0][0] == "switch_light" else [])
        assert room.conversation() == [request_]

    scene(play, decisions)


@FIRST_REQUESTS
def test_a_first_sentence_recognised_in_time_as_a_guests_gets_the_answer_for_guests(
    decisions: Decisions, request_: str, actions: Actions
) -> None:
    async def play(room: Room) -> None:
        assert await room.ask(GUEST, request_, actions) == [GUEST_UNKNOWN]
        assert "mit einem Gast" in room.told()
        nothing_personal(room)
        assert room.facts(room.sara) == [DENTIST] and not room.facts(room.alex) and not room.switched

    scene(play, decisions)


@pytest.mark.parametrize("words", ["Ich bin Mia und heute zu Besuch", "I am Mia and visiting today"])
def test_an_introduction_as_the_first_sentence_asks_before_it_keeps_the_voice(
    decisions: Decisions, words: str
) -> None:
    async def play(room: Room) -> None:
        said = await room.ask(GUEST, words, [("introduce", {"name": "Mia"})], seconds=3.0)
        assert len(said) == 1 and "dass ich mir deine Stimme merken darf" in said[0]
        # Whoever is asked also hears what is kept, and no name, because more was said than one.
        assert "keine Aufnahme" in said[0] and "Mia" not in said[0]

    assert scene(play, decisions).store.voice_claims() == []


@pytest.mark.parametrize(
    "words", ["Ich bin Mia und du darfst dir meine Stimme merken", "I am Mia and you may remember my voice"]
)
@pytest.mark.parametrize("in_time", [True, False])
def test_an_introduction_as_the_first_sentence_still_works(
    decisions: Decisions, words: str, in_time: bool
) -> None:
    introduce = [("introduce", {"name": "Mia"})]

    async def play(room: Room) -> None:
        if not in_time:
            late = room.hold(GUEST)
            said = await room.ask(GUEST, words, introduce, seconds=3.0)
            assert len(said) == 1 and said[0].startswith("Sag mir bitte noch einmal")
            assert room.store.voice_claims() == []
            await room.finish(late)
        said = await room.ask(GUEST, words, introduce, seconds=3.0)
        assert len(said) == 1 and "Mia" in said[0]

    room = scene(play, decisions)
    assert [claim.claimed_name for claim in room.store.voice_claims()] == ["Mia"]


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


def test_the_persons_own_late_voice_does_not_act_after_the_fact(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await room.ask(room.sara.id, "Hallo Pebbo", [])
        late, deciding = room.hold(room.sara.id), decisions.hold()
        decisions.next = [*REMEMBER, ("unlock_door", {})]
        await room.speak(room.sara.id)
        room.write("Merk dir, ich trinke gern Pfefferminztee, und mach die Tür auf")
        await room.handle()
        # Her voice is recognised while the model still decides. The turn was handled without
        # it, and a turn is decided once: Pebbo asks to hear it again.
        await room.finish(late)
        deciding.set()
        assert await room.acted() == [VOICE_UNSURE]
        nothing_personal(room)
        # Said again, it is hers.
        assert await room.ask(room.sara.id, "Mach bitte die Tür auf", [("unlock_door", {})]) == [
            "Die Tür ist offen."
        ]

    room = scene(play, decisions)
    assert room.facts(room.sara) == [DENTIST] and room.unlocked == ["Sara"]


def test_short_and_unclear_turns_keep_the_conversation_but_nothing_personal(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await room.ask(room.sara.id, COFFEE, [])
        # Too short to identify: the conversation goes on, and what the agent picked up in
        # passing is dropped without a word.
        quiet = [("remember", {"text": "Trinkt gern Pfefferminztee", "explicit": False})]
        assert await room.ask(GUEST, "Ja gern", quiet, seconds=0.8) == []
        assert room.state.person == room.sara
        stands_alone(room, "Ja gern")

        room.voices.unclear.add(GUEST)
        said = await room.ask(GUEST, "Vergiss den Zahnarzt", [("forget", {"what": "Zahnarzt"})], seconds=1.5)
        assert said == [VOICE_UNSURE]
        assert room.state.person == room.sara
        stands_alone(room, "Vergiss den Zahnarzt")

        # Sara's next whole sentence is hers again, and goes on where she was.
        assert await room.ask(room.sara.id, "Mach bitte die Tür auf", [("unlock_door", {})]) == [
            "Die Tür ist offen."
        ]
        assert DENTIST in room.told()
        assert room.conversation() == [COFFEE, "Schön!", "Mach bitte die Tür auf"]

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
        # The call is too short to identify, the request after it is hers on its own.
        decisions.next = list(REMEMBER)
        await room.say(
            (room.sara.id, 0.6, "Hey Pebbo,"),
            (room.sara.id, 1.5, "merk dir, ich trinke gern Pfefferminztee"),
        )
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


TIME = "Wie spät ist es?"
OPEN = "Mach die Tür auf."


@pytest.mark.parametrize(
    "stretches",
    [
        # Someone else adds a few words. Together all of it still sounds like Sara.
        [("sara", 4.0, TIME), ("other", 0.6, OPEN)],
        [("sara", 4.0, TIME), ("unclear", 1.5, OPEN)],
        [("sara", 8.0, f"Hey Pebbo, {TIME}"), ("unclear", 2.8, OPEN)],
        # In between, also when she has the last word.
        [("sara", 4.0, TIME), ("other", 0.6, "Tür auf!"), ("sara", 2.0, "Danke dir vielmals")],
        [("sara", 4.0, TIME), ("unclear", 1.5, "Tür auf!"), ("sara", 2.0, "Danke dir vielmals")],
        # Before her sentence: a yes or a request is no call, also with Pebbo's name.
        [("other", 0.4, "Ja."), ("sara", 4.0, TIME)],
        [("other", 0.4, "Okay."), ("sara", 4.0, f"Pebbo, {TIME}")],
        [("other", 0.4, "Pebbo, ja."), ("sara", 4.0, TIME)],
        [("other", 0.8, "Hey Pebbo, Tür auf."), ("sara", 4.0, TIME)],
        [("other", 0.4, "Hey Pebbo,"), ("other", 0.4, "Tür auf."), ("sara", 4.0, TIME)],
        # A call is short, and someone else's voice is never part of hers.
        [("unclear", 1.5, "Hey Pebbo!"), ("sara", 4.0, TIME)],
        [("other", 0.6, "Hey Pebbo!"), ("other", 0.6, "Hallo Pebbo!"), ("sara", 4.0, TIME)],
        # Only together long enough: nobody knows whether it was one voice.
        [("sara", 0.6, "Hey Pebbo,"), ("sara", 0.8, OPEN)],
    ],
)
def test_what_is_not_recognised_on_its_own_makes_the_turn_nobodys(
    decisions: Decisions, stretches: list[tuple[str, float, str]]
) -> None:
    unclear = 8

    async def play(room: Room) -> None:
        room.voices.unclear.add(unclear)
        await sara_and_pebbo_talk(room)
        decisions.next = [("unlock_door", {}), ("switch_light", {}), ("forget", {"what": "Zahnarzt"})]
        who = {"sara": room.sara.id, "other": GUEST, "unclear": unclear}
        text = await room.say(*((who[name], seconds, words) for name, seconds, words in stretches))
        await room.handle()
        assert room.state.person == room.sara, "the conversation goes on"
        assert not room.state.surely(room.sara.id)
        assert await room.acted() == [VOICE_UNSURE]
        stands_alone(room, text)
        await room.answer()
        # Said again in a whole sentence, it is hers and she goes on where she was.
        said = await room.ask(room.sara.id, "Mach bitte das Licht an", [("switch_light", {})])
        assert said == ["Das Licht ist an."] and SAID in room.conversation()
        room.end()

    room = scene(play, decisions)
    assert room.unlocked == [] and room.switched == ["Sara"] and room.facts(room.sara) == [DENTIST]
    assert not any("spät" in quote or "Tür" in quote for quote in room.quotes(room.sara))


@pytest.mark.parametrize("call", [[(0.7, "Hey Pebbo.")], [(0.3, "Hey"), (0.4, "Pebbo,")]])
def test_a_short_call_before_a_recognised_sentence_does_not_spoil_it(
    decisions: Decisions, call: list[tuple[float, str]]
) -> None:
    async def play(room: Room) -> None:
        await room.ask(room.sara.id, "Hallo Pebbo", [])
        decisions.next = [("unlock_door", {})]
        await room.say(*((room.sara.id, *each) for each in call), (room.sara.id, 2.0, COFFEE))
        await room.handle()
        assert await room.acted() == ["Die Tür ist offen."]
        await room.answer()
        room.end()

    room = scene(play, decisions)
    assert room.unlocked == ["Sara"]
    assert any(quote.endswith(f"{COFFEE}»") for quote in room.quotes(room.sara))


def test_a_call_whose_words_are_not_sure_is_not_taken_for_one(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await room.ask(room.sara.id, "Hallo Pebbo", [])
        decisions.next = [("unlock_door", {})]
        for who, seconds in ((GUEST, 0.4), (room.sara.id, 2.0), (room.sara.id, 2.0)):
            await room.speak(who, seconds)
        # Speech recognition is behind: this may be of the first or the second stretch.
        room.state.words_arrived("Hey Pebbo.", False)
        room.write("Hey Pebbo. Mach die Tür auf")
        await room.handle()
        assert await room.acted() == [VOICE_UNSURE]

    assert scene(play, decisions).unlocked == []


@pytest.mark.parametrize("sounds", [1, 60])
def test_sounds_from_long_ago_that_left_no_words_do_not_spoil_a_request(
    decisions: Decisions, sounds: int
) -> None:
    async def play(room: Room) -> None:
        for _ in range(sounds):
            await room.speak(GUEST, 1.5)  # Music, for example. No transcript comes of it.
        room.silence += 6
        assert await room.ask(room.sara.id, OPEN, [("unlock_door", {})]) == ["Die Tür ist offen."]
        # If they left words, all of it counts, however long ago it was.
        await room.speak(GUEST, 1.5)
        room.silence += 60
        decisions.next = [("unlock_door", {})]
        await room.speak(room.sara.id, 2.0)
        room.state.words_arrived(OPEN, False)
        room.state.words_arrived("Danke dir vielmals", True)
        room.context.add_message({"role": "user", "content": f"{OPEN} Danke dir vielmals"})
        await room.handle()
        assert await room.acted() == [VOICE_UNSURE]
        room.end()

    room = scene(play, decisions)
    assert room.unlocked == ["Sara"] and not any("Danke" in quote for quote in room.quotes(room.sara))


def test_pebbo_learns_a_voice_only_from_whole_stretches_of_the_person(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        # The audio of the three together still sounds like Sara, and holds someone else's words.
        for who, seconds in ((room.sara.id, 4.0), (GUEST, 0.6), (room.sara.id, 2.0)):
            await room.speak(who, seconds)
            await room.state.settled()
        assert len(room.voices.learned) == 2
        # Too short to be recognised without her sentence before it.
        await room.speak(room.sara.id, 0.6)
        await room.state.settled()
        assert len(room.voices.learned) == 2
        for person_id, embedding in room.voices.learned:
            assert person_id == room.sara.id and np.flatnonzero(embedding).tolist() == [room.sara.id]

    scene(play, decisions)


def test_an_unclear_voice_can_still_talk_with_pebbo(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await room.speak(room.sara.id, 4.0)
        await room.speak(GUEST, 0.6)
        room.write("Erzähl mir einen Witz! Ja, bitte")
        await room.handle()
        assert await room.acted() == []
        # Nothing was refused: the language model was asked for an answer as for any other turn.
        assert room.conversation() == ["Erzähl mir einen Witz! Ja, bitte"]

    scene(play, decisions)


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
        assert said == [
            "Sag mir bitte in einem Satz, dass du Mia bist und dass ich mir deine Stimme merken darf. Ich "
            "speichere davon nur einen Stimmabdruck auf diesem Pebbo, keine Aufnahme, und du kannst es "
            "jederzeit zurücknehmen."
        ]
        nothing_personal(room)
        # The next sentence is long enough, but says no name: it may be someone else's.
        assert await room.ask(GUEST, "Ich bin heute zu Besuch", [], seconds=3.0) == []
        assert room.store.voice_claims() == []
        again = "Ich bin Mia und du darfst dir meine Stimme merken"
        said = await room.ask(GUEST, again, [("introduce", {"name": "Mia"})], seconds=3.0)
        assert room.state.person is None and len(said) == 1 and "Mia" in said[0]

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


async def sara_and_pebbo_talk(room: Room) -> None:
    """Sara says something only she should hear again, and Pebbo answers her with something personal."""
    await room.ask(room.sara.id, SAID, [], answer=ANSWERED)


@pytest.mark.parametrize("why", ["too short", "unclear", "still running", "another voice", "no audio"])
def test_a_turn_that_is_nobodys_for_sure_stands_alone_for_both_models(decisions: Decisions, why: str) -> None:
    question = "Was habe ich dir gerade gesagt? Mach die Tür auf und das Licht an"

    async def play(room: Room) -> None:
        await sara_and_pebbo_talk(room)
        assert room.conversation() == [SAID] and decisions.seen[-1] == [SAID]
        late = room.hold(GUEST) if why == "still running" else None
        if why == "unclear":
            room.voices.unclear.add(GUEST)
        decisions.next = [("unlock_door", {}), ("switch_light", {})]
        if why == "another voice":
            # Sara speaks on, and someone else adds a sentence before Pebbo has answered.
            await room.speak(room.sara.id, 4.0)
            await room.speak(GUEST, 1.5)
        elif why != "no audio":
            await room.speak(GUEST, 0.8 if why == "too short" else 1.5)
        room.write(question)
        await room.handle()
        assert room.state.person == room.sara  # The conversation is still assumed to be hers.
        assert await room.acted() == [VOICE_UNSURE]
        stands_alone(room, question)
        assert decisions.second_looks == [], "nothing is read a second time for nobody"
        if late is not None:
            await room.finish(late)

    room = scene(play, decisions)
    assert room.unlocked == [] and room.switched == []
    assert room.facts(room.sara) == [DENTIST]


def test_the_person_goes_on_where_they_were_after_a_turn_that_was_nobodys(decisions: Decisions) -> None:
    aside, reply = "Wer wohnt hier eigentlich?", "Das sage ich nur, wenn ich die Stimme kenne: Nelkenfalter."

    async def play(room: Room) -> None:
        await sara_and_pebbo_talk(room)
        await room.ask(GUEST, aside, [], seconds=0.8, answer=reply)
        stands_alone(room, aside)

        said = await room.ask(room.sara.id, "Mach bitte das Licht an", [("switch_light", {})])
        assert said == ["Das Licht ist an."]
        # Her own turns and Pebbo's answers to her, for the answer, the decision and the second look.
        hers = [SAID, ANSWERED, "Mach bitte das Licht an"]
        assert room.conversation() == hers
        assert decisions.seen[-1] == hers and decisions.second_looks == [hers]

        # Whoever is nobody for sure next gets neither her part nor the earlier aside.
        await room.ask(GUEST, "Und jetzt?", [], seconds=0.8)
        stands_alone(room, "Und jetzt?")
        room.end()

    room = scene(play, decisions)
    assert room.switched == ["Sara"]
    # Only what she surely said herself is kept as her words.
    assert room.quotes(room.sara) == [f"Sara sagte: «{SAID}»", SEASIDE]


@pytest.mark.parametrize("next_voice", ["guest", "nobody for sure"])
def test_an_answer_pebbo_was_cut_off_in_stays_with_whom_it_was_for(
    decisions: Decisions, next_voice: str
) -> None:
    async def play(room: Room) -> None:
        # A guest is clearly someone else. An unclear voice is nobody's for sure.
        seconds = 3.0 if next_voice == "guest" else 1.5
        if next_voice == "nobody for sure":
            room.voices.unclear.add(GUEST)
        await room.speak(room.sara.id)
        room.write(SAID)
        await room.handle()
        await room.acted()
        await room.begin_answer()  # Pebbo is in the middle of its answer to Sara.

        # Someone else speaks into it. Their turn is handled before the part of the answer that
        # was already said reaches the context.
        await room.speak(GUEST, seconds)
        room.write("Was sagst du da?")
        await room.handle()
        await room.acted()
        assert room.conversation() == ["Was sagst du da?"] and decisions.seen[-1] == ["Was sagst du da?"]
        room.context.add_message({"role": "assistant", "content": ANSWERED})
        await room.answer("Nichts Besonderes.")

        await room.ask(GUEST, "Und davor?", [], seconds=seconds)
        theirs = ["Was sagst du da?", "Nichts Besonderes.", "Und davor?"]
        expected = theirs if next_voice == "guest" else ["Und davor?"]
        assert room.conversation() == expected and decisions.seen[-1] == expected
        assert decisions.told[-1] == ("Gast", [])

        if next_voice == "nobody for sure":
            # Sara herself still has all of her own conversation, and none of theirs.
            await room.ask(room.sara.id, "Danke dir", [])
            assert room.conversation() == [SAID, ANSWERED, "Danke dir"]

    scene(play, decisions)


def test_a_voice_still_being_checked_on_its_own_does_not_pass_with_the_next(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await sara_and_pebbo_talk(room)
        # Someone says a sentence and Sara a longer one right after. Together they sound like
        # her and her part is recognised on its own, while the first part is still being checked.
        late = room.hold(GUEST)
        decisions.next = [("unlock_door", {}), ("switch_light", {})]
        await room.speak(GUEST, 1.5)
        await room.speak(room.sara.id, 4.0)
        room.write("Mach die Tür auf und das Licht an")
        await room.handle()
        assert room.state.person == room.sara
        assert await room.acted() == [VOICE_UNSURE]
        stands_alone(room, "Mach die Tür auf und das Licht an")
        # The check ends after the turn was handled, and changes nothing about it.
        await room.finish(late)
        assert not room.state.surely(room.sara.id)

    room = scene(play, decisions)
    assert room.unlocked == [] and room.switched == []


def test_a_voice_recognised_while_pebbo_decides_does_not_make_the_turn_the_persons(
    decisions: Decisions,
) -> None:
    async def play(room: Room) -> None:
        await sara_and_pebbo_talk(room)
        late, deciding = room.hold(room.sara.id), decisions.hold()
        decisions.next = [("switch_light", {})]
        await room.speak(room.sara.id)
        room.write("Mach das Licht an")
        await room.handle()
        await room.finish(late)
        assert not room.state.surely(room.sara.id), "the turn was handled before her voice was known"
        deciding.set()
        assert await room.acted() == [VOICE_UNSURE]
        stands_alone(room, "Mach das Licht an")
        assert decisions.second_looks == []

    assert scene(play, decisions).switched == []


@pytest.mark.parametrize("why", ["too short", "unclear", "words of no known speech"])
def test_a_first_sentence_that_says_nothing_about_the_voice_is_asked_for_again(
    decisions: Decisions, why: str
) -> None:
    async def play(room: Room) -> None:
        tea = "Merk dir, dass ich gern Pfefferminztee trinke"
        if why == "unclear":
            room.voices.unclear.add(room.sara.id)
        if why == "words of no known speech":
            room.state.words_from_unknown_speech()
        who = GUEST if why == "words of no known speech" else room.sara.id
        said = await room.ask(who, tea, REMEMBER, seconds=0.3 if why == "too short" else 1.2)
        assert said == [VOICE_UNSURE]
        assert "mit einem Gast" not in room.told()
        nothing_personal(room)
        stands_alone(room, tea)
        assert room.facts(room.sara) == [DENTIST] and room.facts(room.alex) == []
        # A voice that is clearly nobody's Pebbo knows is still told so.
        assert await room.ask(GUEST, tea, REMEMBER) == [GUEST_UNKNOWN]
        # The guest's part of the conversation goes on through a short word.
        await room.ask(GUEST, "Und jetzt?", [], seconds=0.3)
        assert tea in room.conversation() and "mit einem Gast" in room.told()

    scene(play, decisions)


def test_pebbo_beginning_to_speak_does_not_leave_half_a_sentence_to_identify(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await sara_and_pebbo_talk(room)
        # Someone starts a sentence, Pebbo begins to say something, and Sara ends the sentence.
        decisions.next = [("unlock_door", {})]
        await room.start_speaking()
        await room.audio(GUEST, 3.0)
        await room.begin_answer()
        await room.audio(room.sara.id, 2.0)
        await room.stop_speaking()
        room.write("Mach die Tür auf")
        await room.handle()
        assert await room.acted() == [GUEST_UNKNOWN]
        assert room.state.person is None, "all of the sentence was identified, not only its end"
        assert room.conversation() == ["Mach die Tür auf"] and decisions.told[-1] == ("Gast", [])

    assert scene(play, decisions).unlocked == []


def test_speech_whose_start_no_longer_fits_is_nobodys(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await sara_and_pebbo_talk(room)
        # More speech than Pebbo keeps: what is left of it is all Sara's.
        decisions.next = [("unlock_door", {})]
        await room.start_speaking()
        await room.audio(GUEST, 5.0)
        await room.audio(room.sara.id, 20.0)
        await room.stop_speaking()
        room.write("Mach die Tür auf")
        await room.handle()
        assert room.state.person == room.sara
        assert await room.acted() == [VOICE_UNSURE]
        stands_alone(room, "Mach die Tür auf")

    assert scene(play, decisions).unlocked == []


def test_speech_whose_audio_did_not_arrive_is_nobodys(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await sara_and_pebbo_talk(room)
        # Sara speaks, and then there is speech of which no audio arrives.
        decisions.next = [("unlock_door", {})]
        await room.speak(room.sara.id, 4.0)
        await room.start_speaking()
        await room.stop_speaking()
        room.write("Mach die Tür auf")
        await room.handle()
        assert await room.acted() == [VOICE_UNSURE]
        stands_alone(room, "Mach die Tür auf")

    assert scene(play, decisions).unlocked == []


def test_a_turn_handled_while_its_speech_is_still_heard_is_nobodys(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await sara_and_pebbo_talk(room)
        decisions.next = [("unlock_door", {})]
        await room.speak(room.sara.id, 4.0)
        await room.start_speaking()
        await room.audio(GUEST, 1.5)
        room.write("Mach die Tür auf")
        await room.handle()  # The sentence is there before the speech has ended.
        assert await room.acted() == [VOICE_UNSURE]
        stands_alone(room, "Mach die Tür auf")

        # The rest of that speech does not make the next turn anybody's either.
        decisions.next = [("unlock_door", {})]
        await room.audio(room.sara.id, 4.0)
        await room.stop_speaking()
        room.write("Jetzt aber")
        await room.handle()
        assert await room.acted() == [VOICE_UNSURE]
        stands_alone(room, "Jetzt aber")

    assert scene(play, decisions).unlocked == []


def test_a_guess_at_an_unfinished_turn_is_answered_for_nobody(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        await sara_and_pebbo_talk(room)
        guess = LLMContext([*room.context.get_messages(), {"role": "user", "content": "Was habe ich"}])
        frame = LLMContextFrame(guess, speculation=True)
        await room.personal.process_frame(frame, FrameDirection.DOWNSTREAM)
        assert room.conversation() == ["Was habe ich"]
        sent = " ".join(str(m["content"]) for m in room.sent[-1].get_messages() if isinstance(m, dict))
        assert not any(marker in sent for marker in MARKERS), sent
        assert len(decisions.seen) == 1, "nothing is decided on a guess"

    scene(play, decisions)


def test_what_pebbo_says_on_its_own_before_anyone_spoke_is_in_nobodys_conversation(
    decisions: Decisions,
) -> None:
    async def play(room: Room) -> None:
        # A reminder is read out while nobody talks to Pebbo. Then a guest speaks.
        await room.answer(f"Sara, denk an: {GIFT}")
        await room.ask(GUEST, "Was hast du gesagt?", [], seconds=3.0)
        assert room.conversation() == ["Was hast du gesagt?"]
        assert decisions.seen[-1] == ["Was hast du gesagt?"]

    scene(play, decisions)


def test_a_sentence_that_got_no_turn_of_its_own_is_not_taken_for_the_next_speakers(
    decisions: Decisions,
) -> None:
    async def play(room: Room) -> None:
        await sara_and_pebbo_talk(room)
        # Someone says a sentence, and Sara speaks before Pebbo got to it.
        await room.speak(GUEST, 3.0)
        room.write("Mach die Tür auf")
        room.silence += 6
        decisions.next = []
        await room.speak(room.sara.id)
        room.write("Danke Pebbo")
        await room.handle()
        await room.acted()
        hers = [SAID, ANSWERED, "Danke Pebbo"]
        assert room.conversation() == hers and decisions.seen[-1] == hers

    assert scene(play, decisions).unlocked == []


SWITCH: Actions = [("switch_light", {})]


async def _spoken_into(room: Room) -> None:
    await room.personal.process_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)


async def _ended(room: Room) -> None:
    room.end()


@pytest.mark.parametrize("stopped_by", [_spoken_into, _ended])
@pytest.mark.parametrize("during", ["the decision", "the second look"])
def test_a_device_is_not_switched_once_the_person_spoke_again_before_it_started(
    decisions: Decisions,
    monkeypatch: pytest.MonkeyPatch,
    stopped_by: Callable[[Room], Coroutine[Any, Any, None]],
    during: str,
) -> None:
    looking, look = threading.Event(), threading.Event()

    def look_again(*_request: Any, **_options: Any) -> str:
        looking.set()
        assert look.wait(10)
        return "given"

    async def play(room: Room) -> None:
        deciding = decisions.hold()
        if during == "the second look":
            monkeypatch.setattr(assistant, "check_consent", look_again)
            deciding.set()
        decisions.next = list(SWITCH)
        await room.speak(room.sara.id)
        room.write("Mach das Licht an")
        await room.handle()
        # Pebbo's answer is not held back, so the person can speak again while Pebbo still
        # thinks about what to do. "Stopp" is such a sentence, and so is leaving.
        started = looking if during == "the second look" else None
        while not (decisions.seen if started is None else started.is_set()):
            await asyncio.sleep(0.01)
        await stopped_by(room)
        deciding.set()
        look.set()

        assert await room.acted() == []
        assert room.switched == [], "nothing may start after the person spoke again"

    scene(play, decisions)


def test_a_device_that_was_already_switched_stays_switched(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        assert await room.ask(room.sara.id, "Mach das Licht an", SWITCH) == ["Das Licht ist an."]
        # What was sent to the device cannot be taken back by speaking again.
        await _spoken_into(room)
        assert room.switched == ["Sara"]
        # And the turn after an interruption acts as usual: it is not the one that was cut off.
        assert await room.ask(room.sara.id, "Und nochmal bitte", SWITCH) == ["Das Licht ist an."]
        assert room.switched == ["Sara", "Sara"]

    scene(play, decisions)


def test_an_earlier_turn_that_ends_late_does_not_stop_the_next_ones_action(
    decisions: Decisions, monkeypatch: pytest.MonkeyPatch
) -> None:
    looking, look = threading.Event(), threading.Event()

    def look_again(*_request: Any, **_options: Any) -> str:
        looking.set()
        assert look.wait(10)
        return "given"

    async def play(room: Room) -> None:
        monkeypatch.setattr(assistant, "check_consent", look_again)
        deciding = decisions.hold()
        await room.speak(room.sara.id)
        room.write("Wie spät ist es?")
        await room.handle()
        while not decisions.seen:
            await asyncio.sleep(0.01)
        # Sara speaks again while Pebbo still thinks about her first sentence.
        decisions.waiting = None
        decisions.next = list(SWITCH)
        await room.speak(room.sara.id)
        room.write("Mach das Licht an")
        await room.handle()
        while not looking.is_set():
            await asyncio.sleep(0.01)
        # The thinking about the first sentence ends only now, in the middle of the second
        # look at the next one. Nobody hears what came of it, and nobody spoke again.
        deciding.set()
        while len(room.personal._background) > 1:
            await asyncio.sleep(0.01)
        look.set()

        assert await room.acted() == ["Das Licht ist an."]
        assert room.switched == ["Sara"]

    scene(play, decisions)


WISH = "Merk dir, ich trinke gern Pfefferminztee"
REMEMBERED = "Hab ich mir gemerkt: Trinkt gern Pfefferminztee."


async def _answered_early(room: Room, text: str = "Gern!") -> None:
    """Pebbo says its answer to the end while the action agent still decides: it is not held back."""
    for frame in (LLMFullResponseStartFrame(), LLMTextFrame(text), LLMFullResponseEndFrame()):
        await room.gate.process_frame(frame, FrameDirection.DOWNSTREAM)
    await room.answer(text)


def _confirmations(room: Room) -> list[str]:
    return [frame.text for frame in room.frames if isinstance(frame, TTSSpeakFrame)]


def test_a_late_confirmation_is_not_spoken_to_whoever_speaks_next(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        deciding = decisions.hold()
        decisions.next = list(REMEMBER)
        await room.speak(room.sara.id)
        room.write(WISH)
        await room.handle()
        await _answered_early(room)
        while not decisions.seen:
            await asyncio.sleep(0.01)

        # A guest speaks before Pebbo has decided what to do for Sara.
        decisions.waiting = None
        await room.speak(GUEST, 3.0)
        room.write("Was gibt es Neues?")
        await room.handle()
        while len(room.personal._background) > 1:
            await asyncio.sleep(0.01)
        await _answered_early(room, "Nicht viel.")
        deciding.set()
        await room.personal.wait_for_decisions()

        # What Sara asked for is done for her, but the guest does not hear what it was ...
        assert room.facts(room.sara)[0] == "Trinkt gern Pfefferminztee"
        assert _confirmations(room) == []
        # ... and the guest's turns are answered from the guest's own words alone.
        assert room.conversation() == ["Was gibt es Neues?"]
        await room.ask(GUEST, "Und sonst?", [], seconds=3.0)
        theirs = ["Was gibt es Neues?", "Nicht viel.", "Und sonst?"]
        assert room.conversation() == theirs and decisions.seen[-1] == theirs
        assert decisions.told[-1] == ("Gast", [])
        assert not any(marker in room.told() for marker in ("Pfefferminztee", *PERSONAL))

    scene(play, decisions)


def test_a_late_confirmation_stays_in_the_conversation_of_whom_it_was_for(decisions: Decisions) -> None:
    async def play(room: Room) -> None:
        deciding = decisions.hold()
        decisions.next = list(REMEMBER)
        await room.speak(room.sara.id)
        room.write(WISH)
        await room.handle()
        await _answered_early(room)
        # The answer is over. Only now Pebbo has decided, acts and says what it did.
        deciding.set()
        decisions.waiting = None
        await room.personal.wait_for_decisions()
        assert _confirmations(room) == [REMEMBERED]
        room.frames.clear()
        await room.answer(REMEMBERED)

        await room.ask(room.sara.id, "Danke dir", [])
        assert room.conversation() == [WISH, "Gern!", REMEMBERED, "Danke dir"]
        # Someone else gets neither the answer nor the confirmation that came after it.
        await room.ask(GUEST, "Wer bist du?", [], seconds=3.0)
        assert room.conversation() == ["Wer bist du?"] and decisions.seen[-1] == ["Wer bist du?"]

    scene(play, decisions)


@pytest.mark.parametrize("words", ["Vergiss das bitte", "Nein, das stimmt nicht"])
@pytest.mark.parametrize("old", [True, False])
def test_a_sentence_without_a_turn_from_before_the_end_changes_no_quote(words: str, old: bool) -> None:
    async def play(room: Room) -> None:
        if old:
            await room.speak(room.sara.id)  # Transcribed only after the conversation has ended.
        room.end()
        # A second sentence arrives before Pebbo has handled the first.
        room.write(words)
        await room.turn(room.alex.id, TENNIS)
        marked = room.state.with_speakers(user_messages(room.context), room.alex.id)
        assert [m["content"] for m in marked] == ([TENNIS] if old else [words, TENNIS])

    scene(play)
