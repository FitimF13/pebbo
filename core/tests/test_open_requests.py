"""A request that still waits while others are already answered (issues 137 and 138, decision 176).

Several decisions can be open at once. What is said reaches each of them that is from the same person,
also when it is mixed with another voice or when speech before it was lost. Scenes with an order run in
the real pipeline, and the stored records are compared.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Coroutine
from types import SimpleNamespace
from typing import Any

import pytest
from fake_ollama import Call, tool_calls, verdict
from pipecat.frames.frames import LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMTextFrame
from pipecat.processors.frame_processor import FrameDirection
from test_doubtful_words import UNDONE, next_answer
from test_floor import LONGEST_PAUSE, Play
from test_overlapping_turns import begin, say
from test_routine_chat import Home, home, store
from test_taken_back import COFFEE, FORGET, KEEP, REMIND, Weighing, asked, slow, stored
from test_turn_speakers import GUEST, Room
from test_turn_speakers import scene as in_room
from test_turns_on_stage import play
from voice_stage import Stage

from pebbo.routines import talk
from pebbo.store import Store
from pebbo.tools import builtin_tools
from pebbo.tools.registry import ToolContext
from pebbo.voice import assistant
from pebbo.voice.assistant import FORGOT_TOO_LATE
from pebbo.voice.session import ConversationState
from pebbo.voice.untold import untold_for

__all__ = ["home", "play", "slow", "store"]  # Fixtures.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

TIME = "Und wie spät ist es eigentlich?"
CALLS = pytest.mark.parametrize("call", [FORGET, REMIND, KEEP], ids=lambda call: call[0])


@pytest.fixture(autouse=True)
def patient(monkeypatch: pytest.MonkeyPatch) -> None:
    """On a busy computer a scene can outlast the time a decision has."""
    monkeypatch.setattr(assistant, "_DECISION_TIMEOUT_SECONDS", 60.0)
    monkeypatch.setattr(assistant, "_CONSENT_TIMEOUT_SECONDS", 60.0)


def only_a_no_counts(stage: Stage, otherwise: str = "anderes") -> None:
    """The second look refuses if she said no, and finds nothing in any other sentence."""
    think = stage._ollama.brain

    def brain(kind: Any, body: dict[str, Any]) -> dict[str, Any]:
        reply = think(kind, body)
        if kind != "consent":
            return reply
        return verdict("ablehnung" if "Nein" in str(body["messages"]) else otherwise)

    stage._ollama.brain = brain


async def decided(stage: Stage) -> None:
    """Wait for every decision, also for one that is older than the last answer."""
    personal: Any = getattr(stage.floor.owes, "__self__", None)
    await asyncio.wait_for(personal.wait_for_decisions(), 15)
    await stage.silence()


async def open_request(stage: Stage, call: Call, who: str = "sara") -> threading.Event:
    """Sara's request is still being decided. Someone's later question was answered to its end."""
    deciding = await asked(stage, call)
    only_a_no_counts(stage)
    stage.quiet()
    await stage.say(stage.sara.id if who == "sara" else stage.alex.id, TIME)
    await stage.silence()
    assert not stage.floor.owes()
    return deciding


# Several open decisions ----------------------------------------------------------


@CALLS
@pytest.mark.parametrize("who", ["sara", "alex"])
@pytest.mark.parametrize("words", ["Nein", "Nein, doch nicht", "Warte mal", "Stopp"])
def test_a_no_reaches_a_request_from_before_the_last_answer(
    play: Play, call: Call, who: str, words: str
) -> None:
    async def scene(stage: Stage) -> None:
        deciding = await open_request(stage, call, who)
        before = stored(stage)
        await stage.say(stage.sara.id, words)
        await stage.silence()
        deciding.set()
        await decided(stage)
        assert stored(stage) == before

    play(scene)


@CALLS
@pytest.mark.parametrize("words", ["No", "No.", "Nope", "No, thanks", "Nah", "Nein", "Nö", "Nee", "Stop"])
@pytest.mark.parametrize("when", ["while Pebbo answers", "after the answer"])
def test_a_short_no_counts_while_the_request_is_decided(
    play: Play, call: Call, words: str, when: str
) -> None:
    async def scene(stage: Stage) -> None:
        stage.store.add_memory(stage.sara.id, "fact", COFFEE)
        before = stored(stage)
        stage.does(call, consent="ablehnung")
        deciding = stage.hold("decide")
        spoken = stage.slow["Mach ich!"] = asyncio.Event()
        await stage.say(stage.sara.id, "Vergiss, dass ich Kaffee trinke")
        await stage.while_thinking("decide")
        if when == "while Pebbo answers":
            await stage.until(lambda: stage.speaking)
        else:
            spoken.set()
            await stage.until(lambda: "Mach ich!" in stage.played and not stage.speaking)
        stage.quiet()
        stage.script["consent"] = verdict("ablehnung")
        await stage.say(stage.sara.id, words)
        spoken.set()
        deciding.set()
        await decided(stage)
        assert stored(stage) == before

    play(scene)


async def surely(stage: Stage, who: int, words: str) -> None:
    """Someone speaks, and their voice is recognised by the time their words are understood."""
    await stage.start_speaking()
    await stage.stop_speaking(who)
    await stage.state.settled()
    await stage.transcript(words)


@CALLS
@pytest.mark.parametrize("words", ["Nein, doch nicht", "Nein", "Warte mal", "Stopp"])
def test_a_no_after_the_goodbye_reaches_what_was_asked_for_with_it(
    play: Play, call: Call, words: str
) -> None:
    """The words end the conversation, and still count for it (decisions 161 and 177)."""

    async def scene(stage: Stage) -> None:
        await stage.begin()
        stage.store.add_memory(stage.sara.id, "fact", COFFEE)
        before = stored(stage)
        stage.does(call)
        only_a_no_counts(stage)
        release = await stage.say_with_goodbye(
            stage.sara.id, "Vergiss, dass ich Kaffee trinke, tschüss", "decide"
        )
        conversation = stage.state.conversation
        await surely(stage, stage.sara.id, words)
        if stage.wake:
            await stage.until(lambda: stage.state.conversation == conversation + 1)
        release()
        await decided(stage)
        assert stored(stage) == before

    play(scene)


@pytest.mark.parametrize("call", [REMIND, KEEP], ids=lambda call: call[0])
@pytest.mark.parametrize("words", ["Nein, doch nicht", "Warte mal", "Stopp"])
@pytest.mark.parametrize("goodbye", [False, True], ids=["in the conversation", "after the goodbye"])
@pytest.mark.parametrize("who", ["alex", "guest"])
def test_what_somebody_else_surely_says_takes_nothing_of_hers_back(
    play: Play, call: Call, words: str, goodbye: bool, who: str
) -> None:
    async def scene(stage: Stage) -> None:
        if goodbye:
            await stage.begin()
            stage.does(call)
            only_a_no_counts(stage)
            release = await stage.say_with_goodbye(stage.sara.id, "Merk dir das bitte, tschüss", "decide")
        else:
            release = (await open_request(stage, call)).set
        before = stored(stage)
        await surely(stage, stage.alex.id if who == "alex" else GUEST, words)
        await stage.handled()
        release()
        await decided(stage)
        assert stored(stage) != before

    play(scene)


@CALLS
def test_a_no_leaves_the_open_request_of_somebody_else_alone(play: Play, call: Call) -> None:
    async def scene(stage: Stage) -> None:
        deciding = await open_request(stage, call)
        before = stored(stage)
        await stage.say(stage.alex.id, "Nein, doch nicht")
        await stage.silence()
        deciding.set()
        await decided(stage)
        assert stored(stage) != before

    play(scene)


@CALLS
def test_a_no_counts_before_its_turn_is_over(play: Play, call: Call) -> None:
    async def scene(stage: Stage) -> None:
        deciding = await open_request(stage, call)
        before = stored(stage)
        stage.finished = False
        await stage.say(stage.sara.id, "Nein, lass das")
        deciding.set()  # She may still go on.
        await asyncio.sleep(0.5)
        assert stored(stage) == before
        stage.finished = True
        await stage.say(stage.sara.id, "bitte bleiben")
        await decided(stage)
        assert stored(stage) == before

    play(scene)


def test_a_yes_still_answers_the_last_question_while_an_older_request_waits(slow: Weighing) -> None:
    slow.meaning = "given"

    async def talking(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", COFFEE)
        deciding = await begin(room, slow, room.sara.id, "Merk dir, dass ich Quittenmus mag", [KEEP])
        slow.scripts["Vergiss das mit dem Kaffee"] = ([("forget", {"what": "Kaffee"})], None)
        room.silence += 6
        await room.speak(room.sara.id)
        room.write("Vergiss das mit dem Kaffee")
        await room.handle()
        async with asyncio.timeout(10):
            while "Vergiss das mit dem Kaffee" not in slow.done:
                await asyncio.sleep(0.01)
        for frame in (LLMFullResponseStartFrame(), LLMTextFrame("Gern!"), LLMFullResponseEndFrame()):
            await room.gate.process_frame(frame, FrameDirection.DOWNSTREAM)
        await room.answer(f"Soll ich «{COFFEE}» vergessen?")
        room.gate.heard(room.gate._turn)
        slow.scripts["Ja"] = ([("forget", {"what": "zuletzt"})], None)
        room.silence += 6
        await room.speak(room.sara.id, 4.0)
        room.write("Ja")
        await room.handle()
        async with asyncio.timeout(10):
            while "Ja" not in slow.done:
                await asyncio.sleep(0.01)
        assert COFFEE not in room.facts(room.sara)
        deciding.set()
        await room.personal.wait_for_decisions()

    in_room(talking, slow)


ASKS = ("forget", {"what": "Kaffee"})
QUESTION = f"Soll ich «{COFFEE}» vergessen?"
GONE = f"Okay, vergessen: {COFFEE}."


def knows_coffee(stage: Stage) -> bool:
    return any(fact.text == COFFEE for fact in stage.store.facts(stage.sara.id))


async def say_yes(stage: Stage, consent: str = "zustimmung") -> None:
    stage.does(FORGET, consent=consent)
    await stage.say(stage.sara.id, "Ja")


@pytest.mark.parametrize("when", ["while Pebbo asks", "before the yes"])
@pytest.mark.parametrize("how", ["done", "asks as well", "never understood"])
def test_an_older_decision_leaves_the_question_pebbo_asked_since(play: Play, when: str, how: str) -> None:
    # Not about coffee, or Pebbo would not know which of the two she means.
    older: tuple[str, Call] = ("Vergiss das mit den Quitten", ("forget", {"what": "Quitten"}))
    if how == "done":
        older = (
            "Merk dir, dass ich Handball spiele",
            ("remember", {"text": "Spielt Handball", "explicit": True}),
        )

    async def scene(stage: Stage) -> None:
        for fact in (COFFEE, "Mag Quitten und Birnen"):
            stage.store.add_memory(stage.sara.id, "fact", fact)
        text, call = older
        stage.does(call)
        deciding = stage.hold("decide")
        await stage.say(stage.sara.id, text)
        await stage.while_thinking("decide")
        await stage.until(lambda: "Mach ich!" in stage.played and not stage.speaking)
        if how == "never understood":
            await stage.start_speaking()
            await stage.stop_speaking(stage.sara.id)  # Never transcribed, so the older request is dropped.
        spoken = stage.slow["Soll ich"] = asyncio.Event()
        stage.does(ASKS)
        await stage.say(stage.sara.id, "Vergiss das mit dem Kaffee")
        await stage.until(lambda: "Soll ich" in stage.started)
        personal: Any = getattr(stage.floor.owes, "__self__", None)
        if when == "while Pebbo asks":
            deciding.set()
            await stage.until(lambda: len(personal._deciding) < 2)
        spoken.set()
        await stage.until(lambda: QUESTION in stage.played)
        await stage.silence()
        deciding.set()
        await decided(stage)
        assert knows_coffee(stage)
        await say_yes(stage)
        await decided(stage)
        assert not knows_coffee(stage) and GONE in " ".join(stage.played)

    play(scene)


# Someone speaks after the yes ------------------------------------------------------


@pytest.mark.parametrize("thinking", ["consent", "decide"])
@pytest.mark.parametrize(
    ("who", "words", "goes"),
    [
        ("alex", TIME, True),
        ("alex", "Nein, doch nicht", True),
        ("sara", "Nein, doch nicht", False),
        ("guest", "Nein, doch nicht", False),
        ("unclear", "Nein, doch nicht", False),
        ("alex", "", False),
    ],
    ids=["alex", "alex says no", "she says no", "a guest", "nobody knows who", "never understood"],
)
def test_only_someone_else_who_is_surely_known_leaves_her_yes_alone(
    play: Play, thinking: Any, who: str, words: str, goes: bool
) -> None:
    async def scene(stage: Stage) -> None:
        stage.store.add_memory(stage.sara.id, "fact", COFFEE)
        stage.does(ASKS)
        await stage.say(stage.sara.id, "Vergiss das mit dem Kaffee")
        await stage.silence()
        assert QUESTION in stage.played
        stage.does(FORGET)
        looking = stage.hold(thinking)
        await stage.say(stage.sara.id, "Ja")
        await stage.while_thinking(thinking)
        if thinking == "decide":
            only_a_no_counts(stage, otherwise="zustimmung")
        stage.script["decide"] = tool_calls(("nothing", {}))
        voices = {"sara": stage.sara.id, "alex": stage.alex.id, "guest": GUEST}
        if words:
            # Two voices of the same length are nobody's for sure.
            if who == "unclear":
                stage.finished = False
                stage.clock.stop()
                await stage.say(stage.alex.id, "Also")
                stage.finished = True
            await stage.say(voices.get(who, stage.sara.id), words)
        else:
            await stage.start_speaking()
            await stage.stop_speaking(stage.alex.id)
            await stage.say(stage.alex.id, "Danke")
        await stage.until(lambda: not stage.speaking)
        looking.set()
        await decided(stage)
        assert knows_coffee(stage) is not goes

    play(scene)


# Lost speech ---------------------------------------------------------------------


@pytest.mark.parametrize("who", ["sara", "alex"])
def test_speech_lost_during_the_second_look_keeps_the_fact(play: Play, who: str) -> None:
    async def scene(stage: Stage) -> None:
        deciding = await asked(stage, FORGET)
        before = stored(stage)
        stage.does(FORGET, consent="anderes")
        await stage.say(stage.sara.id, TIME)
        looking = stage.hold("consent")
        deciding.set()
        await stage.while_thinking("consent")
        lost = stage.floor.lost
        await stage.start_speaking()
        speaker = stage.sara.id if who == "sara" else stage.alex.id
        await stage.stop_speaking(speaker)  # Never transcribed.
        await stage.say(speaker, "Danke")
        assert stage.floor.lost > lost and not stage.floor.open
        looking.set()
        await decided(stage)
        assert stored(stage) == before

    play(scene)


# The wait for the speaker -----------------------------------------------------------


def test_all_tools_of_a_decision_share_the_wait_for_the_speaker(monkeypatch: pytest.MonkeyPatch) -> None:
    now, waits = 0.0, []

    async def wait_for(waiting: Coroutine[Any, Any, Any], seconds: float) -> None:
        """Whoever waits here waits to the end, without any time passing for the test."""
        nonlocal now
        waiting.close()
        waits.append(seconds)
        now += seconds
        raise TimeoutError

    monkeypatch.setattr(talk, "asyncio", SimpleNamespace(wait_for=wait_for))
    monkeypatch.setattr(talk, "time", SimpleNamespace(monotonic=lambda: now, time=time.time))
    store = Store(":memory:")
    state = ConversationState(store, None)
    context = ToolContext(store, store.add_person("Sara", "owner"), state, origin="voice")

    async def goes_on(_action: str, _words: str) -> Any:
        return "unclear"

    context.second_thoughts = goes_on
    state.routines.cut_off("Und noch etwas")  # Nobody ever finds out who said it.
    tools = builtin_tools()

    async def scene() -> None:
        for text in ("Mag Tee", "Spielt Handball", "Hat ein Fahrrad", "Wohnt in Bern"):
            assert (await tools.call("remember", {"text": text}, context)).ok

    asyncio.run(scene())
    assert waits == [talk.SPEAKER_SECONDS, 0.0, 0.0, 0.0]


# Several voices in one sentence --------------------------------------------------------


@CALLS
@pytest.mark.parametrize("first", ["sara", "guest", "alex"])
@pytest.mark.parametrize("earlier", [False, True], ids=["at once", "after a sentence of hers"])
def test_a_no_in_a_sentence_of_several_voices_counts_and_she_hears_of_it(
    play: Play, call: Call, first: str, earlier: bool
) -> None:
    async def scene(stage: Stage) -> None:
        deciding = await asked(stage, call)
        before = stored(stage)
        only_a_no_counts(stage)
        stage.quiet()
        if earlier:
            await stage.say(stage.sara.id, TIME)
        other = stage.alex.id if first == "alex" else GUEST
        voices = [stage.sara.id, other] if first == "sara" else [other, stage.sara.id]
        stage.finished = False
        stage.clock.stop()  # She pauses as long as she may, however busy the computer is.
        await stage.say(voices[0], "Nein, das soll")
        await stage.clock.advance(LONGEST_PAUSE)
        stage.finished = True
        await stage.say(voices[1], "bitte doch so bleiben")
        deciding.set()
        await decided(stage)
        assert stored(stage) == before
        assert UNDONE not in await next_answer(stage, stage.alex.id)
        assert UNDONE in await next_answer(stage, stage.sara.id)
        assert UNDONE not in await next_answer(stage, stage.sara.id)

    play(scene)


# Asked again in the app -----------------------------------------------------------------


@pytest.mark.parametrize("again", [True, False])
def test_what_she_asked_again_in_the_app_is_no_longer_too_late(
    slow: Weighing, home: Home, monkeypatch: pytest.MonkeyPatch, again: bool
) -> None:
    monkeypatch.setattr("test_turn_speakers.Store", lambda _path: home.store)

    async def talking(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", COFFEE)
        deciding = await begin(room, slow, room.sara.id, "Vergiss das", [("forget", {"what": "zuletzt"})])
        room.end()
        room.context.set_messages([])
        text = "Vergiss das mit dem Kaffee" if again else "Wie geht es dir?"
        phone = await asyncio.to_thread(home.phone, room.sara)
        await asyncio.to_thread(phone.says, text)
        deciding.set()
        await room.personal.wait_for_decisions()
        assert untold_for(room.store).take_not_done(room.sara) == ([] if again else ["forgot too late"])

    in_room(talking, slow)


@pytest.mark.parametrize("again", [True, False])
def test_asked_again_while_pebbo_says_it_was_too_late(
    slow: Weighing, home: Home, monkeypatch: pytest.MonkeyPatch, again: bool
) -> None:
    monkeypatch.setattr("test_turn_speakers.Store", lambda _path: home.store)

    async def talking(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", COFFEE)
        deciding = await begin(room, slow, room.sara.id, "Vergiss das", [("forget", {"what": "zuletzt"})])
        room.end()
        room.context.set_messages([])
        deciding.set()
        await room.personal.wait_for_decisions()
        phone = await asyncio.to_thread(home.phone, room.sara)
        await say(room, room.sara.id, TIME)
        await room.personal.wait_for_decisions()  # Pebbo is about to say it, and nobody has heard it yet.
        text = "Vergiss das mit dem Kaffee" if again else "Wie geht es dir?"
        await asyncio.to_thread(phone.says, text)
        await say(room, room.sara.id, "Und wie wird das Wetter?")
        assert (FORGOT_TOO_LATE["de"] in " ".join(await room.acted())) is not again

    in_room(talking, slow)


# What is said later -------------------------------------------------------------------------


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize("how", ["she went on", "the conversation ended", "cut off"])
@pytest.mark.parametrize(
    "call",
    [
        KEEP,
        ("remember", {"text": "Trinkt Tee", "replaces": COFFEE, "explicit": True}),
        ("remember", {"text": "Trinkt Kaffee nie", "explicit": True}),
        REMIND,
        FORGET,
    ],
    ids=["remember", "change", "guess", "reminder", "forget"],
)
def test_what_is_said_later_names_nothing(slow: Weighing, call: Call, how: str, language: str) -> None:
    slow.meaning = "unclear"

    async def talking(room: Room) -> None:
        room.state.language = language
        room.store.add_memory(room.sara.id, "fact", COFFEE)
        before = room.facts(room.sara), len(room.store.reminders(room.sara.id))
        text = "Vergiss, dass ich Kaffee trinke"
        deciding = await begin(room, slow, room.sara.id, text, [call])
        if how == "she went on":
            await say(room, room.sara.id, TIME)
        elif how == "the conversation ended":
            room.end()
            room.context.set_messages([])
        deciding.set()
        await room.personal.wait_for_decisions()
        assert (room.facts(room.sara), len(room.store.reminders(room.sara.id))) != before
        # Meanwhile she removes everything in the control centre.
        for fact in room.store.facts(room.sara.id):
            room.store.delete_memory(fact.id)
        room.frames.clear()
        said = []
        for who in (room.alex.id, room.sara.id, room.sara.id):
            await say(room, who, "Wie wird das Wetter morgen?")
            said.append(" ".join(await room.acted()))
        assert said[0] == said[2] == ""
        start, place = (
            ("Von vorhin:", "Kontrollzentrum") if language == "de" else ("From earlier:", "control")
        )
        assert said[1].startswith(start) and place in said[1]
        assert not any(word in said[1] for word in ("Kaffee", "Tee", "Quittenmus", "Tabletten", "Uhr", "um "))

    in_room(talking, slow)
