"""Pebbo decides after every sentence which tools to use while it answers, and confirms after."""

import asyncio
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from loguru import logger
from pipecat.frames.frames import (
    BotStoppedSpeakingFrame,
    Frame,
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

from pebbo import clock
from pebbo.store import Store
from pebbo.tools.memory import UNCLEAR_OLD_FACT
from pebbo.tools.registry import GUEST_UNKNOWN, ContextSource, Tool, ToolContext, ToolResult
from pebbo.voice import assistant
from pebbo.voice.actions import decision_message, known_block, parse_tool_calls, recent_lines
from pebbo.voice.assistant import ActionGate, ConfirmationFrame, PersonalContext, confirmation
from pebbo.voice.honesty import HonestSpeech
from pebbo.voice.session import ConversationState, Voice

Decision = list[tuple[str, dict[str, Any]]]


@pytest.fixture
def store() -> Store:
    return Store(":memory:")


def capture(processor: Any, into: list[Frame]) -> None:
    async def push(frame: Frame, _direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
        into.append(frame)

    async def no_tasks_to_cancel() -> None:
        return None

    processor.push_frame = push
    # An interruption cancels the processor's own task, which only exists in a running pipeline.
    processor._start_interruption = no_tasks_to_cancel


class Conversation:
    """Runs PersonalContext and the ActionGate with a scripted decision instead of the model."""

    def __init__(self, store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
        self.state = ConversationState(store, recognizer=None)
        self.speech = HonestSpeech()
        self.gate = ActionGate()
        self.processor = PersonalContext(
            self.state, "http://127.0.0.1:11434", "test", speech=self.speech, gate=self.gate
        )
        self.context = LLMContext()
        self.pushed: list[Frame] = []
        self.through_gate: list[Frame] = []
        self.decision: Decision = []
        self.seen: list[dict[str, Any]] = []
        self.decision_takes = 0.0

        def decide(
            _url: str,
            _model: str,
            _tools: Any,
            messages: Any,
            name: str,
            facts: Any,
            reminders: Any,
            devices: Any = (),
            *_more: Any,
            timeout: float = 30.0,
            **_options: Any,
        ) -> Decision:
            self.seen.append(
                {
                    "lines": recent_lines(messages, name),
                    "facts": list(facts),
                    "devices": list(devices),
                    "timeout": timeout,
                }
            )
            decision = self.decision
            time.sleep(self.decision_takes)
            return decision

        capture(self.processor, self.pushed)
        capture(self.gate, self.through_gate)
        monkeypatch.setattr(assistant, "choose_actions", decide)

    def say(self, text: str, decision: Decision, answer: str = "Gern!") -> list[str]:
        """Say a sentence, let the model answer ``answer``, and return what Pebbo speaks after it."""
        self.decision = decision
        if self.state.person is not None:
            # What speaker identification finds when the person the test set speaks this turn.
            self.state._voices.append(Voice(0, fresh=True, done=True, own_person_id=self.state.person.id))
        self.context.add_message({"role": "user", "content": text})
        self.through_gate.clear()

        async def run() -> None:
            await self.processor._handle_context(LLMContextFrame(self.context), FrameDirection.DOWNSTREAM)
            for frame in (LLMFullResponseStartFrame(), LLMTextFrame(answer), LLMFullResponseEndFrame()):
                await self.gate.process_frame(frame, FrameDirection.DOWNSTREAM)
            await self.processor.wait_for_decisions()

        asyncio.run(run())
        return [frame.text for frame in self.through_gate if isinstance(frame, TTSSpeakFrame)]

    def heard(self) -> None:
        """Pebbo has spoken to its end, also what it said after its answer."""
        asyncio.run(self.processor.process_frame(BotStoppedSpeakingFrame(), FrameDirection.UPSTREAM))
        self.gate.heard(self.gate._turn)

    def handle(self) -> None:
        asyncio.run(self.processor._handle_context(LLMContextFrame(self.context), FrameDirection.DOWNSTREAM))

    async def hear(self, text: str, decision: Decision) -> None:
        """A sentence arrives and the answer model is asked. Its answer is up to the test."""
        self.decision = decision
        if self.state.person is not None:
            self.state._voices.append(Voice(0, fresh=True, done=True, own_person_id=self.state.person.id))
        self.context.add_message({"role": "user", "content": text})
        await self.processor._handle_context(LLMContextFrame(self.context), FrameDirection.DOWNSTREAM)

    async def answer(self, *frames: Frame) -> None:
        for frame in frames:
            await self.gate.process_frame(frame, FrameDirection.DOWNSTREAM)

    def spoken_after(self) -> list[str]:
        return [frame.text for frame in self.through_gate if isinstance(frame, TTSSpeakFrame)]


def test_facts_mentioned_in_passing_are_learned_quietly(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = Conversation(store, monkeypatch)
    conversation.state.person = store.add_person("Alex", "owner")

    spoken = conversation.say(
        "Mein Bruder Leon kommt am Wochenende",
        [("remember", {"text": "Bruder heisst Leon", "explicit": False})],
    )

    memories = store.memories(conversation.state.person.id)
    assert [(m.text, m.source) for m in memories] == [("Bruder heisst Leon", "learned")]
    assert spoken == [] and conversation.speech.filter("Gemerkt!") == ""


def test_the_confirmation_follows_the_answer(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    conversation = Conversation(store, monkeypatch)
    alex = conversation.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", "Trinkt Kaffee mit Zucker")

    spoken = conversation.say(
        "Ich trinke meinen Kaffee jetzt ohne Zucker",
        [
            (
                "remember",
                {
                    "text": "Trinkt Kaffee ohne Zucker",
                    "explicit": True,
                    "replaces": "Trinkt Kaffee mit Zucker",
                },
            )
        ],
    )

    assert [m.text for m in store.memories(alex.id)] == ["Trinkt Kaffee ohne Zucker"]
    assert spoken == ["Alles klar, geändert: Trinkt Kaffee ohne Zucker."]
    kinds = [type(frame).__name__ for frame in conversation.through_gate]
    assert kinds.index("TTSSpeakFrame") > kinds.index("LLMFullResponseEndFrame")
    assert conversation.seen[0]["facts"] == ["Trinkt Kaffee mit Zucker"]
    assert any(isinstance(frame, LLMContextFrame) for frame in conversation.pushed)


def test_the_confirmation_names_each_effect_as_it_happened(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = Conversation(store, monkeypatch)
    alex = conversation.state.person = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", "Trinkt Kaffee mit Zucker")
    store.add_memory(alex.id, "fact", "Spielt Gitarre")

    spoken = conversation.say(
        "Ich trinke meinen Kaffee jetzt ohne Zucker, und vergiss das mit der Gitarre",
        [
            (
                "remember",
                {"text": "Trinkt Kaffee ohne Zucker", "explicit": True, "replaces": "Kaffee mit Zucker"},
            ),
            ("forget", {"what": "Spielt Gitarre"}),
        ],
    )

    # Only a part of the old fact was given, so no entry was changed. The guitar goes after a yes.
    asked = "Soll ich «Spielt Gitarre» vergessen?"
    assert spoken == [f"Hab ich mir gemerkt: Trinkt Kaffee ohne Zucker. {UNCLEAR_OLD_FACT} {asked}"]
    assert "Spielt Gitarre" in {m.text for m in store.memories(alex.id)}
    conversation.heard()
    monkeypatch.setattr(assistant, "check_consent", lambda *_a, **_k: "given")
    spoken = conversation.say("Ja, bitte", [("forget", {"what": "Spielt Gitarre"})])
    assert spoken == ["Okay, vergessen: Spielt Gitarre."]
    assert sorted(m.text for m in store.memories(alex.id)) == [
        "Trinkt Kaffee mit Zucker",
        "Trinkt Kaffee ohne Zucker",
    ]


@pytest.mark.parametrize("known_first", [True, False])
@pytest.mark.parametrize(
    ("known", "new"),
    [
        ("Nimmt um 8 Uhr Ibuprofen", "Nimmt um 20 Uhr Ibuprofen"),
        ("Takes ibuprofen at 8 in the morning", "Takes ibuprofen at 9 in the morning"),
        ("Trinkt Kaffee mit Zimt", "Trinkt Kaffee mit Milch"),
    ],
)
def test_a_fact_said_again_beside_a_new_one_stays_and_nothing_is_called_changed(
    store: Store, monkeypatch: pytest.MonkeyPatch, known: str, new: str, known_first: bool
) -> None:
    conversation = Conversation(store, monkeypatch)
    alex = conversation.state.person = store.add_person("Alex", "owner")
    before = store.add_memory(alex.id, "fact", known)
    calls = [("remember", {"text": text, "explicit": True}) for text in (known, new)]

    spoken = conversation.say("Merk dir bitte beides", calls if known_first else calls[::-1])

    assert spoken == [f"Hab ich mir gemerkt: {new}."]
    assert before in store.facts(alex.id)
    assert sorted(m.text for m in store.facts(alex.id)) == sorted([known, new])


def test_another_voice_does_not_see_what_the_person_before_said(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = Conversation(store, monkeypatch)
    dropped: list[tuple[str, list[str]]] = []
    conversation.processor.on_history_dropped = lambda person, messages: dropped.append(
        (person.name, [m["content"] for m in messages])
    )
    sara = conversation.state.person = store.add_person("Sara", "owner")
    conversation.say("Merk dir, dass ich Kaffee ohne Zucker trinke", [])
    conversation.context.add_message({"role": "assistant", "content": "Gemerkt: Kaffee ohne Zucker."})
    conversation.say("Und erinnere mich an den Tee", [])
    conversation.context.add_message({"role": "assistant", "content": "Mach ich!"})
    assert dropped == []

    conversation.state.person = None  # A guest speaks now.
    conversation.say("Wie trinkt Sara ihren Kaffee?", [])

    spoken = [m["content"] for m in assistant.conversation_messages(conversation.context)]
    assert spoken == ["Wie trinkt Sara ihren Kaffee?"]
    assert "Kaffee ohne Zucker" not in conversation.seen[-1]["lines"]
    assert dropped == [
        (
            "Sara",
            [
                "Merk dir, dass ich Kaffee ohne Zucker trinke",
                "Gemerkt: Kaffee ohne Zucker.",
                "Und erinnere mich an den Tee",
                "Mach ich!",
            ],
        )
    ]
    assert conversation.state.history_owner is None and conversation.state.history_guest

    # When Sara speaks again, the guest's turns go too: they must not end up in her summary
    # (the test summarised a guest's "Ich trinke gern Pfefferminztee" as Sara's preference).
    conversation.context.add_message({"role": "assistant", "content": "Das weiss ich nicht."})
    conversation.state.person = sara
    conversation.say("Danke Pebbo", [])
    assert [m["content"] for m in assistant.conversation_messages(conversation.context)] == ["Danke Pebbo"]
    assert conversation.state.history_owner == sara.id and len(dropped) == 1


def gate_and_frames() -> tuple[ActionGate, list[Frame]]:
    gate = ActionGate()
    passed: list[Frame] = []
    capture(gate, passed)
    return gate, passed


def names(frames: list[Frame]) -> list[str]:
    """The frames in order, without the marks around a confirmation."""
    return [type(frame).__name__ for frame in frames if not isinstance(frame, ConfirmationFrame)]


def last_spoken(frames: list[Frame]) -> str:
    """The text of the confirmation if it is the last thing that passed."""
    last = [frame for frame in frames if not isinstance(frame, ConfirmationFrame)][-1]
    return last.text if isinstance(last, TTSSpeakFrame) else ""


def test_the_gate_lets_the_answer_through_before_the_decision() -> None:
    gate, passed = gate_and_frames()

    async def run() -> None:
        turn = gate.begin()
        await gate.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
        await gate.process_frame(LLMTextFrame("Hoi!"), FrameDirection.DOWNSTREAM)
        # The answer is not held back while the action agent still decides.
        assert names(passed) == ["LLMFullResponseStartFrame", "LLMTextFrame"]
        # What the tools did is never spoken into the middle of the answer.
        await gate.confirm(turn, "Hab ich mir gemerkt: Mag Tee.")
        assert names(passed) == ["LLMFullResponseStartFrame", "LLMTextFrame"]
        await gate.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)
        assert names(passed)[-2:] == ["LLMFullResponseEndFrame", "TTSSpeakFrame"]
        assert last_spoken(passed) == "Hab ich mir gemerkt: Mag Tee."

    asyncio.run(run())


def test_a_confirmation_after_the_answer_has_ended_is_spoken_at_once() -> None:
    gate, passed = gate_and_frames()

    async def run() -> None:
        turn = gate.begin()
        for frame in (LLMFullResponseStartFrame(), LLMTextFrame("Gern!"), LLMFullResponseEndFrame()):
            await gate.process_frame(frame, FrameDirection.DOWNSTREAM)
        assert not any(isinstance(frame, TTSSpeakFrame) for frame in passed)
        await gate.confirm(turn, "Ich erinnere dich morgen um 07:30: Training.")
        assert last_spoken(passed) == "Ich erinnere dich morgen um 07:30: Training."
        # Without anything to say nothing is spoken: there is no filler.
        await gate.confirm(turn, "")
        assert sum(isinstance(frame, TTSSpeakFrame) for frame in passed) == 1

    asyncio.run(run())


@pytest.mark.parametrize("decided", ["before the interruption", "after the interruption"])
def test_an_interrupted_answer_gets_no_confirmation(decided: str) -> None:
    gate, passed = gate_and_frames()

    async def run() -> None:
        turn = gate.begin()
        await gate.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
        await gate.process_frame(LLMTextFrame("Gern, ich"), FrameDirection.DOWNSTREAM)
        if decided == "before the interruption":
            await gate.confirm(turn, "Hab ich mir gemerkt: Mag Tee.")
        await gate.process_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)
        if decided == "after the interruption":
            await gate.confirm(turn, "Hab ich mir gemerkt: Mag Tee.")
        await gate.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)
        assert not any(isinstance(frame, TTSSpeakFrame) for frame in passed)

    asyncio.run(run())


def test_the_interruption_that_starts_a_turn_keeps_its_confirmation() -> None:
    gate, passed = gate_and_frames()

    async def run() -> None:
        # The person speaks into the answer before. That interruption can pass the gate after
        # the new turn began, but before the new answer: it belongs to the old answer.
        turn = gate.begin()
        await gate.process_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)
        for frame in (LLMFullResponseStartFrame(), LLMTextFrame("Gern!"), LLMFullResponseEndFrame()):
            await gate.process_frame(frame, FrameDirection.DOWNSTREAM)
        await gate.confirm(turn, "Hab ich mir gemerkt: Mag Tee.")
        assert last_spoken(passed) == "Hab ich mir gemerkt: Mag Tee."

    asyncio.run(run())


def test_a_late_confirmation_of_an_earlier_turn_is_dropped() -> None:
    gate, passed = gate_and_frames()

    async def run() -> None:
        earlier = gate.begin()
        gate.begin()
        for frame in (LLMFullResponseStartFrame(), LLMTextFrame("Hoi!"), LLMFullResponseEndFrame()):
            await gate.process_frame(frame, FrameDirection.DOWNSTREAM)
        await gate.confirm(earlier, "zu spät")
        assert not any(isinstance(frame, TTSSpeakFrame) for frame in passed)

    asyncio.run(run())


def test_pebbo_does_not_start_a_confirmation_while_the_person_speaks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(assistant, "_CONFIRMATION_PAUSE_SECONDS", 0.03)
    gate, passed = gate_and_frames()

    def confirmations() -> list[str]:
        return [frame.text for frame in passed if isinstance(frame, TTSSpeakFrame)]

    async def answer() -> int:
        turn = gate.begin()
        for frame in (LLMFullResponseStartFrame(), LLMTextFrame("Mach ich!"), LLMFullResponseEndFrame()):
            await gate.process_frame(frame, FrameDirection.DOWNSTREAM)
        return turn

    async def run() -> None:
        # The short answer is over and the tools are still running when the person speaks again.
        turn = await answer()
        await gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await gate.confirm(turn, "Ich erinnere dich um 07:30: Training.")
        assert confirmations() == []
        # Nothing cut Pebbo off (what "mhm" does is decided by the start strategy, see
        # test_floor.py): after the pause the confirmation is spoken.
        await gate.process_frame(VADUserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        assert confirmations() == []
        await asyncio.sleep(0.1)
        assert confirmations() == ["Ich erinnere dich um 07:30: Training."]

        # It was a new sentence: its turn begins within the pause and the confirmation is dropped.
        turn = await answer()
        await gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await gate.confirm(turn, "Hab ich mir gemerkt: Mag Tee.")
        await gate.process_frame(VADUserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await answer()
        await asyncio.sleep(0.1)
        assert len(confirmations()) == 1

        # It was "Stopp" or "Warte mal": that interrupts Pebbo, and the confirmation is dropped.
        turn = await answer()
        await gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await gate.confirm(turn, "Hab ich mir gemerkt: Mag Kaffee.")
        await gate.process_frame(VADUserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await gate.process_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)
        await asyncio.sleep(0.1)
        assert len(confirmations()) == 1

        # The person speaks during a long answer and stops: the confirmation follows the answer.
        turn = gate.begin()
        await gate.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
        await gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await gate.confirm(turn, "Hab ich mir gemerkt: Mag Saft.")
        await gate.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)
        assert len(confirmations()) == 1
        await gate.process_frame(VADUserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await asyncio.sleep(0.1)
        assert confirmations()[1:] == ["Hab ich mir gemerkt: Mag Saft."]

    asyncio.run(run())


def test_the_answer_is_spoken_while_the_decision_is_still_open(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = Conversation(store, monkeypatch)
    conversation.state.person = store.add_person("Alex", "owner")
    conversation.decision_takes = 0.2

    async def run() -> None:
        await conversation.hear("Merk dir, dass ich Tee mag", [("remember", {"text": "Mag Tee"})])
        await asyncio.sleep(0.05)
        assert len(conversation.seen) == 1  # The decision started with the answer and is under way.
        await conversation.answer(LLMFullResponseStartFrame(), LLMTextFrame("Gern!"))
        assert names(conversation.through_gate) == ["LLMFullResponseStartFrame", "LLMTextFrame"]
        await conversation.answer(LLMFullResponseEndFrame())
        assert conversation.spoken_after() == []  # The tool has not run yet: nothing is promised.
        assert store.memories(conversation.state.person.id) == []  # type: ignore[union-attr]
        await conversation.processor.wait_for_decisions()

    asyncio.run(run())
    assert conversation.spoken_after() == ["Hab ich mir gemerkt: Mag Tee."]
    assert names(conversation.through_gate)[-2:] == ["LLMFullResponseEndFrame", "TTSSpeakFrame"]
    assert conversation.speech.filter("Hab ich mir gemerkt: Mag Tee.") != ""


def test_a_decision_that_is_ready_first_is_confirmed_after_the_answer(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = Conversation(store, monkeypatch)
    conversation.state.person = store.add_person("Alex", "owner")

    async def run() -> None:
        await conversation.hear("Merk dir, dass ich Tee mag", [("remember", {"text": "Mag Tee"})])
        await conversation.processor.wait_for_decisions()
        assert len(conversation.seen) == 1 and conversation.spoken_after() == []
        await conversation.answer(
            LLMFullResponseStartFrame(), LLMTextFrame("Gern!"), LLMFullResponseEndFrame()
        )

    asyncio.run(run())
    assert conversation.spoken_after() == ["Hab ich mir gemerkt: Mag Tee."]


def test_a_decision_that_takes_too_long_is_given_up(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    conversation = Conversation(store, monkeypatch)
    alex = conversation.state.person = store.add_person("Alex", "owner")
    monkeypatch.setattr(assistant, "_DECISION_TIMEOUT_SECONDS", 0.05)
    conversation.decision_takes = 0.3

    spoken = conversation.say("Merk dir, dass ich Tee mag", [("remember", {"text": "Mag Tee"})])

    # The answer is spoken and nothing is stored. It promised something, so Pebbo takes that back.
    assert spoken == [assistant.NOT_DONE] and store.memories(alex.id) == []
    assert any(isinstance(frame, LLMTextFrame) for frame in conversation.through_gate)
    # The request to the model ends with the wait, so the abandoned decision frees the model.
    assert conversation.seen[0]["timeout"] == 0.05


def test_a_failed_tool_says_so_after_the_answer(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    conversation = Conversation(store, monkeypatch)
    conversation.state.person = store.add_person("Alex", "owner")

    async def broken(_context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        raise OSError("device offline")

    conversation.processor._agent._registry.register(Tool("lamp_on", "Switches the lamp on.", {}, broken))
    spoken = conversation.say("Mach die Lampe an", [("lamp_on", {})], answer="Mach ich!")

    assert spoken == ["Das hat leider nicht geklappt."]
    assert names(conversation.through_gate)[-2:] == ["LLMFullResponseEndFrame", "TTSSpeakFrame"]


def test_a_confirmation_for_one_person_is_not_spoken_to_the_next(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = Conversation(store, monkeypatch)
    sara = conversation.state.person = store.add_person("Sara", "owner")
    conversation.decision_takes = 0.2

    async def run() -> None:
        await conversation.hear("Merk dir, dass ich Tee mag", [("remember", {"text": "Mag Tee"})])
        await conversation.answer(LLMFullResponseStartFrame(), LLMTextFrame("Gern!"))
        await asyncio.sleep(0.05)  # Sara's decision is on its way.
        conversation.state.person = None  # A guest speaks into the answer.
        await conversation.answer(InterruptionFrame())
        await conversation.hear("Was trinkt Sara gern?", [])
        await conversation.answer(
            LLMFullResponseStartFrame(), LLMTextFrame("Das weiss ich nicht."), LLMFullResponseEndFrame()
        )
        await conversation.processor.wait_for_decisions()

    asyncio.run(run())
    # Sara's fact is stored for her, but its confirmation is not read out to the guest.
    assert [memory.text for memory in store.memories(sara.id)] == ["Mag Tee"]
    assert conversation.spoken_after() == []
    assert "Tee" not in conversation.seen[-1]["lines"]


def test_each_sentence_is_decided_once_with_the_lines_before(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = Conversation(store, monkeypatch)
    conversation.state.person = store.add_person("Alex", "owner")

    conversation.say("Hallo Pebbo", [])
    conversation.context.add_message({"role": "assistant", "content": "Hoi Alex!"})
    conversation.say("Vergiss das wieder", [])
    conversation.handle()

    assert len(conversation.seen) == 2
    assert conversation.seen[1]["lines"] == (
        "Davor im Gespräch:\nAlex: Hallo Pebbo\nPebbo: Hoi Alex!\n\n"
        "Letzte Äusserung von Alex, nur darum geht es:\nVergiss das wieder"
    )


def test_guests_hear_why_nothing_is_stored(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    conversation = Conversation(store, monkeypatch)

    assert conversation.say("Ich mag Tee", [("remember", {"text": "Mag Tee", "explicit": False})]) == []
    request: Decision = [("remember", {"text": "Mag Tee", "explicit": True})]
    assert conversation.say("Merk dir, dass ich Tee mag", request) == [GUEST_UNKNOWN]
    assert conversation.say("Merk dir, dass ich Tee mag", request) == [GUEST_UNKNOWN]
    assert store.all_memories() == []


def test_model_replies_are_parsed_defensively() -> None:
    reply = {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {"function": {"name": "nothing", "arguments": "{}"}},
                        {"function": {"name": "forget", "arguments": '{"what": "zuletzt"}'}},
                        {"function": {"name": "remember", "arguments": "{kaputt"}},
                    ]
                }
            }
        ]
    }
    assert parse_tool_calls(reply) == [("forget", {"what": "zuletzt"})]
    # Before acting, a damaged call counts for all: forgetting without remembering loses a fact.
    with pytest.raises(ValueError):
        parse_tool_calls(reply, strict=True)
    replies: list[Any] = [{}, {"choices": []}, {"choices": [{"message": None}]}, []]
    for damaged in replies:
        with pytest.raises(ValueError):
            parse_tool_calls(damaged)
    odd = {"choices": [{"message": {"tool_calls": [{"function": {"name": "forget", "arguments": {}}}]}}]}
    assert parse_tool_calls(odd, strict=True) == [("forget", {})]
    assert "noch nichts" in known_block("Alex", [], [])


def test_a_correction_is_confirmed_as_one_change() -> None:
    deleted = ToolResult("Okay, vergessen: Mag Tee.", outcome="deleted", data={"text": "Mag Tee"})
    stored = ToolResult("Hab ich mir gemerkt: Mag Kaffee.", outcome="stored", data={"text": "Mag Kaffee"})
    assert confirmation([("forget", deleted), ("remember", stored)]) == "Alles klar, geändert: Mag Kaffee."
    assert confirmation([("forget", deleted)]) == "Okay, vergessen: Mag Tee."
    quiet = ToolResult("", outcome="stored")
    assert confirmation([("remember", quiet), ("remember", stored), ("remember", stored)]) == stored.say

    # Only a fact that was simply stored, and shares a word with the forgotten one, took its place.
    other = ToolResult("Okay, vergessen: Spielt Gitarre.", outcome="deleted", data={"text": "Spielt Gitarre"})
    assert confirmation([("forget", other), ("remember", stored)]) == f"{other.say} {stored.say}"
    assert confirmation([("forget", deleted), ("forget", other), ("remember", stored)]) == (
        f"{other.say} Alles klar, geändert: Mag Kaffee."
    )
    # A remember that replaced a fact itself, or that could not tell which, says so in its own words.
    replaced = ToolResult(
        "Alles klar, geändert: Mag Kaffee.", outcome="stored", data={"text": "Mag Kaffee", "replaced": True}
    )
    assert confirmation([("forget", deleted), ("remember", replaced)]) == f"{deleted.say} {replaced.say}"
    unclear = ToolResult(
        f"Hab ich mir gemerkt: Mag Kaffee. {UNCLEAR_OLD_FACT}",
        outcome="stored",
        data={"text": "Mag Kaffee", "unclear": True},
    )
    assert confirmation([("forget", deleted), ("remember", unclear)]) == f"{deleted.say} {unclear.say}"


def test_an_answer_that_is_dropped_whole_does_not_leave_silence(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = Conversation(store, monkeypatch)
    conversation.state.person = store.add_person("Alex", "owner")
    claim = "[happy] Ich habe das Training abgesagt! Der Termin ist gelöscht."

    assert conversation.say("Sag das Training ab", [], answer=claim) == [assistant.EMPTY_ANSWER]
    # The voice says nothing of these either, so there is one sentence and not two, and no silence.
    for answer in ("Got it—cancelled!", "Okay... abgesagt!"):
        assert not HonestSpeech().speak(answer)
        assert conversation.say("Sag das Training ab", [], answer=answer) == [assistant.EMPTY_ANSWER]
    # Something of the answer is said, or the model had nothing to say, for example after a stop.
    for answer in (f"Schade! {claim}", "", "[neutral]", "..."):
        assert conversation.say("Sag das Training ab", [], answer=answer) == []
    # What a tool did is the answer.
    remember: Decision = [("remember", {"text": "Mag Tee"})]
    assert conversation.say("Ich mag Tee", remember, answer=claim) == ["Hab ich mir gemerkt: Mag Tee."]
    # A guest gets no more than before.
    conversation.state.person = None
    assert conversation.say("Sag das Training ab", [], answer=claim) == []


def test_a_dropped_answer_after_a_failed_decision_says_that_nothing_was_done(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = Conversation(store, monkeypatch)
    conversation.state.person = store.add_person("Alex", "owner")
    monkeypatch.setattr(assistant, "_DECISION_TIMEOUT_SECONDS", 0.05)
    conversation.decision_takes = 0.3
    claim = "Ich habe das Training abgesagt."
    assert conversation.say("Sag das Training ab", [], answer=claim) == [assistant.NOT_DONE]
    # A guest gets no more than before.
    conversation.state.person = None
    assert conversation.say("Sag das Training ab", [], answer=claim) == []


def test_nothing_replaces_a_dropped_answer_the_person_spoke_into(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = Conversation(store, monkeypatch)
    conversation.state.person = store.add_person("Alex", "owner")

    async def run() -> None:
        await conversation.hear("Sag das Training ab", [])
        await conversation.answer(
            LLMFullResponseStartFrame(), LLMTextFrame("Das Training ist abgesagt."), InterruptionFrame()
        )
        await conversation.answer(LLMFullResponseEndFrame())
        await conversation.processor.wait_for_decisions()

    asyncio.run(run())
    assert conversation.spoken_after() == []


def test_a_failing_decision_still_lets_the_answer_through(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = Conversation(store, monkeypatch)
    conversation.state.person = store.add_person("Alex", "owner")

    def broken(*_args: Any, **_options: Any) -> Decision:
        raise OSError("model offline: Merk dir, dass ich Tee mag")

    monkeypatch.setattr(assistant, "choose_actions", broken)
    logged: list[str] = []
    sink = logger.add(lambda message: logged.append(str(message)), level="WARNING")
    try:
        assert conversation.say("Merk dir, dass ich Tee mag", []) == [assistant.NOT_DONE]
        # An answer that promised nothing has nothing to take back.
        assert conversation.say("Wie geht es dir?", [], answer="Gut, danke.") == []
    finally:
        logger.remove(sink)
    assert any(isinstance(frame, LLMTextFrame) for frame in conversation.through_gate)
    # The log names the kind of error only: the request holds what the person said.
    assert any("OSError" in line for line in logged) and not any("Tee" in line for line in logged)


def test_the_decision_sees_the_devices_of_household_members_only(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without the device names and rooms the agent called HassTurnOn(name="Wohnzimmer").
    conversation = Conversation(store, monkeypatch)

    async def devices(_context: Any) -> str:
        return "Geräte im Haus:\n- Bereich Wohnzimmer:\n  - Stehlampe: an"

    conversation.processor._agent._registry.add_context(ContextSource("mcp:Test", devices))
    conversation.say("Mach das Licht aus", [])
    assert conversation.seen[-1]["devices"] == []
    conversation.state.person = store.add_person("Alex", "owner")
    conversation.say("Mach das Licht aus", [])
    assert conversation.seen[-1]["devices"] == ["Geräte im Haus:\n- Bereich Wohnzimmer:\n  - Stehlampe: an"]
    message = decision_message([{"role": "user", "content": "x"}], "Alex", devices=["- Stehlampe: an"])
    assert "- noch nichts\n\n- Stehlampe: an\n\nLetzte Äusserung" in message


@pytest.mark.parametrize("name", ["Alex", "Gast"])
def test_the_decision_knows_the_date_for_everyone(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # "morgen um acht" needs today's date. Without it the model guessed a date in the past.
    moment = datetime(2026, 11, 21, 12, 58, tzinfo=ZoneInfo("Europe/Zurich"))
    monkeypatch.setattr(clock, "now", lambda: moment)
    message = decision_message([{"role": "user", "content": "Erinnere mich morgen um acht"}], name)
    assert message.startswith("Jetzt ist 2026-11-21T12:58+01:00, Samstag.")
    assert ("Es spricht Alex." in message) == (name == "Alex")
