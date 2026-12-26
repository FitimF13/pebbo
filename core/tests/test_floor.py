"""Speaking again while Pebbo acts: what counts as a stop, what does not, and what was never heard.

Each scene runs through the pipeline as the core puts it together, with the real start strategy,
action agent, second look, approvals, answer gate, routine tools and output order. Models, audio
and the home are stand-ins (see ``voice_stage``).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Coroutine, Iterator
from functools import partial
from typing import Any

import pytest
from fake_ollama import Call, fake_ollama
from pipecat.services.stt_latency import WHISPER_TTFS_P99
from routine_probe import TURN_OFF
from test_routine_chat import TEACH, YES, light
from test_routine_versions import drop, put, stored
from voice_stage import LIGHT, Stage

from pebbo.approvals.service import ASK_OWNER_YOURSELF
from pebbo.approvals.storage import approval_book
from pebbo.routines.storage import routine_book
from pebbo.routines.talk import OpenQuestion, RoutineTalk
from pebbo.routines.tools import NOTHING_OPEN, SAVE_QUESTION
from pebbo.store import Store
from pebbo.tools.mcp import DONE
from pebbo.tools.registry import LISTEN_FIRST, NOT_HEARD, ToolContext
from pebbo.voice import assistant, backchannel, floor
from pebbo.voice.assistant import LEFT_UNDONE, PARTLY_UNDONE, WORD_MISSING, told_later
from pebbo.voice.backchannel import Utterance, classify
from pebbo.voice.floor import Floor
from pebbo.voice.session import ConversationState
from pebbo.voice.turn_end import UNFINISHED_PAUSE_SECONDS
from pebbo.voice.untold import Done

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

Scene = Callable[[Stage], Coroutine[Any, Any, None]]
Play = Callable[[Scene], None]
UNLOCK = (TURN_OFF, {"name": "Haustür"})


@pytest.fixture(params=[True, False], ids=["wake phrase", "no wake phrase"])
def play(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Play]:
    with fake_ollama(lambda _kind, _body: {}) as ollama:

        async def run(scene: Scene) -> None:
            async with Stage(ollama, wake=request.param).running(monkeypatch) as stage:
                await scene(stage)

        yield lambda scene: asyncio.run(run(scene))


async def ask_for_light(stage: Stage) -> Callable[[], None]:
    """Sara asks for the light. Pebbo has answered and thinks about whether she really wants it."""
    stage.does(LIGHT)
    release = stage.hold("consent")
    await stage.say(stage.sara.id, "Mach das Küchenlicht an")
    await stage.while_thinking("consent")
    await stage.until(lambda: "Mach ich!" in stage.played and not stage.speaking)
    return release.set


def question(stage: Stage) -> bool:
    """Whether the question about the routine was played to its end."""
    return any(SAVE_QUESTION in text for text in stage.played)


# Short words and echo ---------------------------------------------------------


def test_an_ordinary_request_acts_and_confirms(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(LIGHT)
        await stage.say(stage.sara.id, "Mach das Küchenlicht an")
        await stage.silence()
        assert stage.lit() == 1 and stage.played == ["Mach ich!", DONE]
        assert stage.home.fresh_readings == 0, "without a wait a recent reading will do"

    play(scene)


def test_short_words_and_echo_do_not_cancel_what_was_asked_for(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        for text in ("Mhm.", "Okay, danke!", "Mach ich!"):  # The last one is Pebbo's own voice.
            await stage.say(stage.sara.id, text)
        assert stage.lit() == 0
        release()
        await stage.silence()
        assert stage.lit() == 1 and stage.played == ["Mach ich!", DONE]

    play(scene)


@pytest.mark.parametrize("word", ["Danke", "Thank you so much, Pebbo"])
def test_a_short_word_while_the_answer_still_plays_keeps_the_confirmation(play: Play, word: str) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(LIGHT)
        stage.sentence_seconds = 0.6
        await stage.say(stage.sara.id, "Mach das Küchenlicht an")
        await stage.until(lambda: stage.lit() == 1)
        assert stage.speaking and DONE not in stage.played
        await stage.say(stage.sara.id, word)
        await stage.silence()
        assert stage.lit() == 1 and stage.played == ["Mach ich!", DONE]

    play(scene)


# Speech that began before anything was sent -------------------------------------


@pytest.mark.parametrize("said", ["Stopp", "Halt, nicht", "Warte mal", "Falsch!"])
def test_a_stop_that_began_before_the_action_is_waited_for(play: Play, said: str) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        stage.quiet()
        stage.answer = "Okay."
        await stage.start_speaking()
        release()
        await asyncio.sleep(0.2)
        await stage.stop_speaking(stage.sara.id)
        await asyncio.sleep(0.2)
        assert stage.lit() == 0, "nobody knows yet what was said"
        await stage.transcript(said)
        await stage.silence()
        await stage.say(stage.sara.id, "Hey Pebbo, wie spät ist es eigentlich gerade?")
        await stage.silence()
        # A stop is taken without a word about what was not done.
        assert stage.lit() == 0
        assert not any(text in stage.played for text in (DONE, LEFT_UNDONE, NOT_HEARD))

    play(scene)


def test_a_short_word_that_began_before_the_action_only_delays_it(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        await stage.start_speaking()
        release()
        await stage.stop_speaking(stage.sara.id)
        await asyncio.sleep(0.2)
        assert stage.lit() == 0
        await stage.transcript("Mhm")
        await stage.silence()
        assert stage.lit() == 1 and stage.played == ["Mach ich!", DONE]

    play(scene)


def test_words_that_are_never_understood_leave_the_action_undone(
    play: Play, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(floor, "TRANSCRIPT_SECONDS", 0.3)

    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        await stage.start_speaking()
        await stage.stop_speaking(stage.sara.id)
        release()
        await stage.silence()
        assert stage.lit() == 0 and stage.played == ["Mach ich!", NOT_HEARD]

    play(scene)


@pytest.mark.parametrize("order", ["both wait", "the action comes later"])
def test_lost_words_stop_the_action_whoever_gave_up_on_them(
    play: Play, monkeypatch: pytest.MonkeyPatch, order: str
) -> None:
    monkeypatch.setattr(floor, "TRANSCRIPT_SECONDS", 2.0)

    async def scene(stage: Stage) -> None:
        # A question about a routine is ready while Sara speaks, so its confirmation waits for her.
        release = await teach(stage)
        await stage.start_speaking()
        release()
        await stage.until(lambda: stage.routines() == ["draft"])
        await stage.stop_speaking(stage.sara.id)
        await asyncio.sleep(0.1)
        # Before that is understood she speaks again. Her words are a new request, and what she
        # says after them never gets a transcript.
        await stage.start_speaking()
        stage.does(LIGHT)
        consent = stage.hold("consent")
        await stage.transcript("Mach das Küchenlicht an", last=False)
        await stage.stop_speaking(stage.sara.id)
        await stage.while_thinking("consent")
        assert stage.floor.open and stage.floor.lost == 0
        if order == "both wait":
            consent.set()
        await stage.until(lambda: stage.floor.lost == 1)
        await asyncio.sleep(0.1)
        consent.set()
        await stage.silence()
        assert stage.lit() == 0 and stage.played[-1] == NOT_HEARD

        # What is said and understood after that counts again.
        await stage.say(stage.sara.id, "Mach bitte das Küchenlicht an")
        await stage.silence()
        assert stage.lit() == 1

    play(scene)


# A turn with several parts --------------------------------------------------------


# Just less than the end of a turn waits for her to go on, and for the transcript of her last words.
MOMENT = 0.01
LONGEST_PAUSE = UNFINISHED_PAUSE_SECONDS - MOMENT
LONGEST_RECOGNITION = WHISPER_TTFS_P99 - MOMENT


async def teach(stage: Stage) -> Callable[[], None]:
    """Sara teaches a routine. Pebbo has answered and still puts the routine together."""
    stage.does(TEACH, routine=light())
    structure = stage.hold("structure")
    await stage.say(stage.sara.id, "Mach jeden Morgen um halb sieben das Küchenlicht an")
    await stage.while_thinking("structure")
    await stage.until(lambda: "Mach ich!" in stage.played and not stage.speaking)
    return structure.set


async def go_on(stage: Stage, text: str, *, paused: bool, pause: float = 0.0) -> None:
    """Sara begins a new request that is not over yet: after a pause, or as she speaks on."""
    stage.finished = not paused
    if paused:
        await stage.say(stage.sara.id, text)
        if pause:
            await stage.clock.advance(pause)
        await stage.start_speaking()
    else:
        await stage.start_speaking()
        await stage.stop_speaking(stage.sara.id)
        await stage.start_speaking()
        await stage.transcript(text, last=False)
    stage.finished = True


@pytest.mark.parametrize("paused", [True, False], ids=["unfinished sentence", "transcript that is not final"])
@pytest.mark.parametrize("end", ["okay?", "Radio", "Mach ich!"])
def test_a_short_end_does_not_lose_the_request_it_belongs_to(play: Play, end: str, paused: bool) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        stage.does(LIGHT)
        before = len(stage.turns())
        # She takes as long as she may, and so does speech recognition with her last words.
        stage.clock.stop()
        await go_on(stage, "Und am Wochenende erst um acht", paused=paused, pause=LONGEST_PAUSE)
        await stage.stop_speaking(stage.sara.id)
        await stage.clock.advance(LONGEST_RECOGNITION)
        assert stage.floor.owes() and len(stage.turns()) == before, "both are still open"
        await stage.transcript(end)
        await stage.until(lambda: stage.lit() == 1)
        release()
        await stage.silence()
        assert stage.turns()[before:] == [f"Und am Wochenende erst um acht {end}"]
        assert stage.lit() == 1 and "active" not in stage.routines() and not question(stage)

    play(scene)


@pytest.mark.parametrize("too_late", ["she goes on", "her last words are understood"])
@pytest.mark.parametrize("end", ["okay?", "Radio", "Mach ich!"])
def test_a_short_end_that_comes_too_late_changes_nothing(play: Play, end: str, too_late: str) -> None:
    """The request is carried out as it was understood by then, once."""

    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        stage.does(LIGHT)
        before = len(stage.turns())
        request = "Und am Wochenende erst um acht"
        stage.clock.stop()
        if too_late == "she goes on":
            stage.finished = False
            await stage.say(stage.sara.id, request)
            await stage.clock.advance(LONGEST_PAUSE)
            assert len(stage.turns()) == before, "she may still go on"
        else:
            await go_on(stage, request, paused=True)
            await stage.stop_speaking(stage.sara.id)
            await stage.clock.advance(LONGEST_RECOGNITION)
            assert len(stage.turns()) == before, "her last words may still be understood"
        await stage.clock.advance(2 * MOMENT)
        await stage.until(lambda: len(stage.turns()) > before)
        stage.finished = True
        if too_late == "she goes on":
            await stage.until(lambda: stage.lit() == 1)
            await stage.say(stage.sara.id, end)
        else:
            # Pebbo does nothing before it knows that her last words are no "Stopp".
            await stage.settle()
            assert stage.lit() == 0
            await stage.transcript(end)
            await stage.until(lambda: stage.lit() == 1)
        release()
        await stage.silence()
        assert stage.turns()[before:] == [request]
        assert stage.lit() == 1 and "active" not in stage.routines() and not question(stage)

    play(scene)


@pytest.mark.parametrize("end", ["okay?", "Radio", "Mach ich!"])
def test_a_transcript_that_she_overtakes_does_not_end_the_request(play: Play, end: str) -> None:
    """Speech recognition took the words for her last ones. Meanwhile she has gone on."""

    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        stage.does(LIGHT)
        before = len(stage.turns())
        stage.clock.stop()
        await stage.start_speaking()
        await stage.stop_speaking(stage.sara.id)
        await stage.start_speaking()
        await stage.transcript("Und am Wochenende erst um acht", last=True)
        await stage.stop_speaking(stage.sara.id)
        assert stage.floor.owes() and len(stage.turns()) == before, "her last words are still to come"
        await stage.transcript(end)
        await stage.until(lambda: stage.lit() == 1)
        release()
        await stage.silence()
        assert stage.turns()[before:] == [f"Und am Wochenende erst um acht {end}"]
        assert stage.lit() == 1 and "active" not in stage.routines() and not question(stage)

    play(scene)


# A single word before a request ---------------------------------------------------


async def asks_again_then_acts(stage: Stage, before: int) -> None:
    """Sara asks for the light. Pebbo wants to hear the whole sentence first, and then does it."""
    request = "mach das Küchenlicht an"
    stage.does(LIGHT)
    await stage.say(stage.sara.id, request)
    await stage.until(lambda: WORD_MISSING.say in stage.played)
    await stage.silence()
    assert stage.turns()[before:] == [request], "the word itself never reaches a model"
    assert stage.lit() == 0
    await stage.say(stage.sara.id, f"Morgen, {request}")
    await stage.silence()
    assert stage.lit() == 1 and stage.played.count(WORD_MISSING.say) == 1


@pytest.mark.parametrize("between", ["", "Ähm", "Mach ich!"], ids=["nothing", "short word", "echo"])
def test_a_request_after_a_single_word_is_not_carried_out_without_it(play: Play, between: str) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        before = len(stage.turns())
        await stage.say(stage.sara.id, "Später")
        if between:
            await stage.say(stage.sara.id, between)
        assert len(stage.turns()) == before, "a single word alone starts no turn"
        release()
        await asks_again_then_acts(stage, before)

    play(scene)


def test_a_word_of_someone_else_before_pebbo_spoke_does_not_become_part_of_a_request(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        before = len(stage.turns())
        await stage.say(stage.alex.id, "Schlafzimmer")
        release()
        await stage.silence()
        assert question(stage), "Pebbo spoke in between"
        await asks_again_then_acts(stage, before)

    play(scene)


def test_a_word_understood_only_after_the_request_began_counts_as_well(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        before = len(stage.turns())
        await stage.start_speaking()
        await stage.stop_speaking(stage.sara.id)
        await stage.start_speaking()
        release()
        await stage.transcript("Später", last=False)
        stage.does(LIGHT)
        await stage.stop_speaking(stage.sara.id)
        await stage.transcript("mach das Küchenlicht an")
        await stage.silence()
        assert stage.turns()[before:] == ["mach das Küchenlicht an"]
        assert stage.lit() == 0 and WORD_MISSING.say in stage.played

    play(scene)


@pytest.mark.parametrize("said", [["Gern"], ["Passt", "ja"]], ids=["one word", "two words"])
def test_what_was_said_into_a_question_is_no_part_of_the_turn_after_it(play: Play, said: list[str]) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        before = len(stage.turns())
        stage.sentence_seconds = 0.8
        release()
        await stage.until(lambda: stage.speaking)
        for word in said:
            await stage.say(stage.sara.id, word)
        assert not question(stage), "all of it was said before the end of the question"
        await stage.silence()
        assert question(stage)
        stage.sentence_seconds = 0.12
        stage.quiet()
        stage.answer = "Es ist drei Uhr."
        await stage.say(stage.sara.id, "Wie spät ist es?")
        await stage.silence()
        assert stage.turns()[before:] == ["Wie spät ist es?"]
        assert stage.played[-1] == "Es ist drei Uhr." and stage.routines() == ["draft"]

    play(scene)


def test_a_yes_after_a_word_into_the_question_is_asked_for_again(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        stage.sentence_seconds = 0.8
        release()
        await stage.until(lambda: stage.speaking)
        await stage.say(stage.sara.id, "Später")
        await stage.silence()
        stage.sentence_seconds = 0.12
        assert question(stage)
        stage.does(YES)
        await stage.say(stage.sara.id, "Ja")
        await stage.silence()
        assert stage.routines() == ["draft"] and "Zur Sicherheit noch einmal" in " ".join(stage.played)
        await stage.say(stage.sara.id, "Ja")
        await stage.silence()
        assert stage.routines() == ["active"]

    play(scene)


def test_the_echo_of_a_single_word_is_no_part_of_the_next_request(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        stage.sentence_seconds = 0.8
        before = len(stage.turns())
        release()
        await stage.until(lambda: stage.speaking)
        await stage.say(stage.sara.id, DONE)
        stage.sentence_seconds = 0.12
        assert stage.floor.owes() or stage.speaking
        await stage.silence()
        stage.does(LIGHT)
        await stage.say(stage.sara.id, "Mach das Küchenlicht an")
        await stage.silence()
        assert stage.turns()[before:] == ["Mach das Küchenlicht an"]
        assert stage.lit() == 2 and WORD_MISSING.say not in stage.played

    play(scene)


@pytest.mark.parametrize("why", ["long silence", "Stopp", "Warte mal", "only a short word"])
def test_a_word_that_belongs_to_nothing_does_not_hold_up_a_request(
    play: Play, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        before = len(stage.turns())
        if why == "long silence":
            # Counted from the end of the speech, however late its transcript comes.
            monkeypatch.setattr(backchannel, "JOIN_SECONDS", 0.4)
            await stage.start_speaking()
            await stage.stop_speaking(stage.sara.id)
            await asyncio.sleep(0.5)
            await stage.transcript("Später")
        else:
            await stage.say(stage.sara.id, "Mhm" if why == "only a short word" else "Später")
        if why in ("Stopp", "Warte mal"):
            await stage.say(stage.sara.id, why)
        stage.does(LIGHT)
        await stage.say(stage.sara.id, "Hey Pebbo, mach das Küchenlicht an")
        release()
        await stage.until(lambda: stage.lit() == 1 or WORD_MISSING.say in stage.played)
        await stage.silence()
        assert stage.turns()[before:] == ["Hey Pebbo, mach das Küchenlicht an"]
        assert stage.lit() == 1 and WORD_MISSING.say not in stage.played

    play(scene)


@pytest.mark.parametrize("before_it", ["", "Später"], ids=["nothing before", "a word before"])
@pytest.mark.parametrize(
    "word",
    ["Später", "Mhm", "Thank you", "Vielen lieben Dank", "Danke, Pebbo", "Thank you, Pebo", "Danke, später"],
)
def test_only_a_single_word_after_the_stop_counts_in_an_open_turn(
    play: Play, word: str, before_it: str
) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        before = len(stage.turns())
        if before_it:
            await stage.say(stage.sara.id, before_it)
        await go_on(stage, "Und am Wochenende erst um acht", paused=False)
        for text in ("Warte mal", word):
            await stage.stop_speaking(stage.sara.id)
            await stage.start_speaking()
            await stage.transcript(text, last=False)
        stage.does(LIGHT)
        await stage.stop_speaking(stage.sara.id)
        await stage.transcript("mach das Küchenlicht an")
        release()
        await stage.silence()
        assert stage.turns()[before:] == ["mach das Küchenlicht an"]
        assert stage.lit() == int("päter" not in word)
        assert (WORD_MISSING.say in stage.played) == ("päter" in word)

    play(scene)


def test_what_pebbo_would_do_on_its_own_is_left_out_quietly_after_a_single_word(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        await stage.say(stage.sara.id, "Später")
        release()
        await stage.silence()
        stage.does(("remember", {"text": "Sara mag Tee", "explicit": False}))
        await stage.say(stage.sara.id, "Ich trinke jeden Tag Tee")
        await stage.silence()
        assert WORD_MISSING.say not in stage.played and not stage.store.facts(stage.sara.id)

    play(scene)


@pytest.mark.parametrize("word", ["Prima", "Danke, Pebbo", "Thank you, Pebbo"])
def test_a_single_word_does_not_cancel_the_action_before_it(play: Play, word: str) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        await stage.say(stage.sara.id, word)
        release()
        await stage.silence()
        assert stage.lit() == 1 and stage.played == ["Mach ich!", DONE]

    play(scene)


@pytest.mark.parametrize("stop", ["Stopp", "Warte mal", "Wait"])
def test_a_stop_still_clears_a_request_that_was_begun(play: Play, stop: str) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        stage.quiet()
        before = len(stage.turns())
        await go_on(stage, "Und am Wochenende erst um acht", paused=False)
        # The turn stays open, as she makes another sound before the stop is understood.
        await stage.stop_speaking(stage.sara.id)
        await stage.start_speaking()
        await stage.transcript(stop, last=False)
        await stage.stop_speaking(stage.sara.id)
        await stage.transcript("Mhm")
        release()
        await stage.silence()
        assert len(stage.turns()) == before
        assert "active" not in stage.routines() and not question(stage)

    play(scene)


# Honest feedback ----------------------------------------------------------------


@pytest.mark.parametrize("late", [False, True], ids=["decided first", "decided after the next answer"])
def test_the_same_person_hears_that_their_request_was_left_undone(play: Play, late: bool) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        stage.quiet()
        stage.answer = "Morgen wird es schön."
        if late:
            await stage.say(stage.sara.id, "Wie wird morgen eigentlich das Wetter?")
            await stage.until(lambda: "Morgen wird es schön." in stage.played)
            release()
            await stage.until(lambda: LEFT_UNDONE in stage.played)
        else:
            await stage.start_speaking()
            release()
            await stage.stop_speaking(stage.sara.id)
            await stage.transcript("Wie wird morgen eigentlich das Wetter?")
        await stage.silence()
        assert stage.lit() == 0
        assert stage.played == ["Mach ich!", "Morgen wird es schön.", LEFT_UNDONE]

    play(scene)


def test_what_was_asked_for_with_a_goodbye_is_done_and_said(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(LIGHT)
        release = await stage.say_with_goodbye(stage.sara.id, "Mach das Küchenlicht an, tschüss", "consent")
        release()
        await stage.silence()
        assert stage.lit() == 1 and stage.played == ["Tschüss!", DONE]

    play(scene)


TIMER: Call = ("start_timer", {"minutes": 5})
REMIND: Call = ("set_reminder", {"text": "Quittenmus einkochen", "in_minutes": 75})
REMEMBER: Call = ("remember", {"text": "Mag Quittenmus", "explicit": True})


@pytest.mark.parametrize("sooner", ["the first", "the second"])
@pytest.mark.parametrize(
    ("done", "kinds"), [(TIMER, []), (REMIND, ["reminder set"]), (REMEMBER, ["remembered"])]
)
def test_the_same_person_hears_that_only_a_part_was_left_undone(
    play: Play, done: Call, kinds: list[Done], sooner: str
) -> None:
    """What was already done, or runs, is not said to be undone with the rest. ``sooner`` is which of
    her two sentences is decided first. Nobody heard what was stored, so that is said once, with the
    first answer that is decided after it. A timer is heard by itself."""

    async def scene(stage: Stage) -> None:
        stage.does(done, LIGHT)
        release = stage.hold("consent")
        await stage.say(stage.sara.id, "Mach das bitte, und mach das Küchenlicht an")
        await stage.while_thinking("consent")
        stage.quiet()
        stage.answer = "Morgen wird es schön."
        deciding = stage.hold("decide")
        await stage.say(stage.sara.id, "Wie wird morgen eigentlich das Wetter?")
        await stage.while_thinking("decide")
        personal: Any = getattr(stage.floor.owes, "__self__", None)

        def fewer(before: int) -> bool:
            return len(personal._deciding) < before

        for decision in (release, deciding) if sooner == "the first" else (deciding, release):
            open_before = len(personal._deciding)
            decision.set()
            await stage.until(partial(fewer, open_before))
        await stage.silence()
        assert stage.state.timers is not None
        kept = [memory for memory in stage.store.all_memories() if memory.kind == "fact"]
        assert len(stage.state.timers.status()) + len(stage.store.reminders()) + len(kept) == 1
        assert stage.lit() == 0
        assert LEFT_UNDONE not in " ".join(stage.played)
        note = told_later(kinds)
        now = f"{note} {PARTLY_UNDONE}".strip() if sooner == "the first" else PARTLY_UNDONE
        assert stage.played[-1] == now
        stage.does()
        for later in (note if sooner == "the second" else "", ""):
            before = len(stage.played)
            await stage.say(stage.sara.id, "Und wie wird es denn übermorgen?")
            await stage.silence()
            assert stage.played[before:] == [stage.answer, *([later] if later else [])]

    play(scene)


def test_the_same_person_hears_what_was_left_undone_also_after_a_timer(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        stage.does(TIMER)
        await stage.say(stage.sara.id, "Stell einen Timer auf fünf Minuten")
        release()
        await stage.silence()
        assert stage.lit() == 0 and "Timer gestellt: 5 Minuten." in " ".join(stage.played)
        assert LEFT_UNDONE in " ".join(stage.played)

    play(scene)


@pytest.mark.parametrize("who", ["someone else", "an unsure voice"])
def test_nobody_else_hears_that_a_request_was_left_undone(play: Play, who: str) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        stage.quiet()
        stage.answer = "Morgen wird es schön."
        voice, seconds = (stage.alex.id, 2.0) if who == "someone else" else (stage.sara.id, 0.3)
        await stage.say(voice, "Wie wird morgen eigentlich das Wetter?", seconds)
        release()
        await stage.silence()
        await stage.say(stage.sara.id, "Und wie wird es dann am Sonntag?")
        await stage.silence()
        assert stage.lit() == 0
        assert "Morgen wird es schön." in stage.played and LEFT_UNDONE not in stage.played

    play(scene)


# Questions ----------------------------------------------------------------------


@pytest.mark.parametrize("late", [False, True], ids=["before the answer ends", "after the answer ended"])
def test_a_question_that_was_heard_can_be_answered(play: Play, late: bool) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(TEACH, routine=light())
        structure = stage.hold("structure")
        stage.sentence_seconds = 0.12 if late else 0.6
        await stage.say(stage.sara.id, "Mach jeden Morgen um halb sieben das Küchenlicht an")
        await stage.while_thinking("structure")
        await stage.until(
            lambda: not stage.speaking and "Mach ich!" in stage.played if late else stage.speaking
        )
        structure.set()
        await stage.silence()
        assert question(stage) and stage.routines() == ["draft"]
        stage.does(YES)
        await stage.say(stage.sara.id, "Ja")
        await stage.silence()
        assert stage.routines() == ["active"]

    play(scene)


@pytest.mark.parametrize(
    "cut", ["words", "silence of the voice", "yes over it", "someone else", "a new subject"]
)
def test_a_question_nobody_heard_is_not_answered_by_a_yes(
    play: Play, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    if cut == "silence of the voice":
        # Pebbo gives up waiting for the end of what never sounds.
        monkeypatch.setattr(assistant, "_SPOKEN_AT_MOST_SECONDS", 0.3)

    async def scene(stage: Stage) -> None:
        stage.does(TEACH, routine=light())
        if cut == "silence of the voice":
            stage.silent.add(SAVE_QUESTION)
        structure = stage.hold("structure")
        await stage.say(stage.sara.id, "Mach jeden Morgen um halb sieben das Küchenlicht an")
        await stage.while_thinking("structure")
        await stage.until(lambda: "Mach ich!" in stage.played and not stage.speaking)
        stage.sentence_seconds = 0.8
        if cut == "a new subject":
            # Said before the question was even put together.
            stage.quiet()
            await stage.say(stage.sara.id, "Wie wird morgen eigentlich das Wetter?")
            structure.set()
            await stage.silence()
        else:
            structure.set()
            if cut != "silence of the voice":
                await stage.until(lambda: stage.speaking)
        stage.sentence_seconds = 0.12
        if cut == "words":
            stage.quiet()
            await stage.say(stage.sara.id, "Wie wird morgen eigentlich das Wetter?")
            await stage.silence()
        elif cut == "someone else":
            await stage.silence()
            assert question(stage)
        elif cut == "silence of the voice":
            await stage.until(lambda: stage.routines() == ["draft"])
            await stage.silence()
            stage.silent.clear()
        assert question(stage) == (cut == "someone else")

        stage.does(YES)
        await stage.say(stage.alex.id if cut == "someone else" else stage.sara.id, "Ja")
        await stage.silence()
        assert "active" not in stage.routines()

    play(scene)


@pytest.mark.parametrize("ready", ["while she speaks", "before she is understood"])
def test_a_yes_before_the_question_was_asked_is_no_answer_to_it(play: Play, ready: str) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(TEACH, routine=light())
        structure = stage.hold("structure")
        await stage.say(stage.sara.id, "Mach jeden Morgen um halb sieben das Küchenlicht an")
        await stage.while_thinking("structure")
        await stage.until(lambda: "Mach ich!" in stage.played and not stage.speaking)
        # Whenever the question is ready, it waits until Sara was understood.
        await stage.start_speaking()
        if ready == "before she is understood":
            await stage.stop_speaking(stage.sara.id)
        structure.set()
        await stage.until(lambda: stage.routines() == ["draft"])
        if ready == "while she speaks":
            await stage.stop_speaking(stage.sara.id)
        await asyncio.sleep(0.2)
        assert not question(stage) and not stage.speaking
        stage.does(YES)
        await stage.transcript("Ja")
        await stage.silence()
        assert question(stage) and stage.routines() == ["draft"]
        await stage.say(stage.sara.id, "Ja")
        await stage.silence()
        assert stage.routines() == ["active"]

    play(scene)


@pytest.mark.parametrize("whose", ["her own", "someone else's"])
@pytest.mark.parametrize(
    "when", ["before the yes", "late transcript", "second look", "while she is heard out", "cut off"]
)
def test_a_yes_does_nothing_to_the_routine_that_took_the_place_of_the_one_asked_about(
    play: Play, when: str, whose: str
) -> None:
    async def scene(stage: Stage) -> None:
        def replaced() -> None:
            """In the control centre, for example. The new draft gets the number of the old one."""
            [asked] = routine_book(stage.store).routines()
            drop(stage.store, asked.id)
            person = stage.sara if whose == "her own" else stage.alex
            assert put(stage.store, person, "draft", "Neu").id == asked.id

        release = await teach(stage)
        release()
        await stage.silence()
        assert question(stage)
        stage.does(YES)
        if when == "before the yes":
            replaced()
            await stage.say(stage.sara.id, "Ja")
        elif when == "late transcript":
            await stage.start_speaking()
            await stage.stop_speaking(stage.sara.id)
            replaced()
            await stage.transcript("Ja")
        else:
            agreed = stage.hold("consent")
            await stage.say(stage.sara.id, "Ja")
            await stage.while_thinking("consent")
            if when == "second look":
                replaced()
                agreed.set()
            elif when == "while she is heard out":
                await stage.start_speaking()
                agreed.set()
                await asyncio.sleep(0.2)
                replaced()
                await stage.stop_speaking(stage.sara.id)
                await stage.transcript("Mhm")
            else:
                await stage.say(stage.sara.id, "Stopp")
                replaced()
                agreed.set()
                await asyncio.sleep(0.2)
        await stage.silence()
        assert stored(stage.store) == [("Neu", "draft", None)]
        assert not any("Neu" in text or "Gespeichert" in text for text in stage.played)
        assert any(NOTHING_OPEN in text for text in stage.played) is (when != "cut off")

    play(scene)


@pytest.mark.parametrize("said", ["Ja", ""], ids=["yes", "never understood"])
def test_a_yes_begun_before_the_end_of_the_question_does_not_answer_it(
    play: Play, monkeypatch: pytest.MonkeyPatch, said: str
) -> None:
    if not said:
        monkeypatch.setattr(floor, "TRANSCRIPT_SECONDS", 0.3)

    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        stage.sentence_seconds = 0.6
        release()
        await stage.until(lambda: stage.speaking)
        stage.sentence_seconds = 0.12
        stage.does(YES)
        await stage.start_speaking()
        await stage.until(lambda: question(stage) and not stage.speaking)
        await stage.stop_speaking(stage.sara.id)
        if said:
            # The transcript comes when the question is long over.
            await asyncio.sleep(0.3)
            await stage.transcript(said)
        await stage.silence()
        assert stage.routines() == ["draft"]
        await stage.say(stage.sara.id, "Ja")
        await stage.silence()
        if not said:
            # Nobody knows what fell into the question, so Pebbo has read it out again.
            assert stage.routines() == ["draft"] and len([t for t in stage.played if SAVE_QUESTION in t]) == 2
            await stage.say(stage.sara.id, "Ja")
            await stage.silence()
        assert stage.routines() == ["active"]

    play(scene)


# The approvals' look at the devices ---------------------------------------------


@pytest.mark.parametrize("said", ["Stopp", "Mhm"])
def test_speech_during_a_slow_look_at_the_devices_is_heard_out(play: Play, said: str) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(LIGHT)
        stage.home.hold = hold = asyncio.Event()
        await stage.say(stage.sara.id, "Mach das Küchenlicht an")
        await asyncio.wait_for(stage.home.reading.wait(), 10)
        await stage.start_speaking()
        looks = stage.home.readings
        hold.set()
        await stage.stop_speaking(stage.sara.id)
        await asyncio.sleep(0.2)
        assert stage.lit() == 0
        stage.quiet()
        await stage.transcript(said)
        await stage.silence()
        assert stage.lit() == (0 if said == "Stopp" else 1)
        # What was seen before the wait is not relied on after it: the devices are read once more.
        again = 0 if said == "Stopp" else 1
        assert stage.home.readings == looks + again and stage.home.fresh_readings == again

    play(scene)


@pytest.mark.parametrize("said", ["Stopp", "Mhm"])
def test_no_approval_is_asked_for_in_the_name_of_someone_who_said_stop(play: Play, said: str) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(UNLOCK)
        stage.home.hold = hold = asyncio.Event()
        await stage.say(stage.sara.id, "Schliess die Haustür auf")
        await asyncio.wait_for(stage.home.reading.wait(), 10)
        await stage.start_speaking()
        hold.set()
        await stage.stop_speaking(stage.sara.id)
        stage.quiet()
        await stage.transcript(said)
        await stage.silence()
        waiting = len(approval_book(stage.store).approvals())
        assert not stage.home.switched
        assert (ASK_OWNER_YOURSELF in stage.played) == (said == "Mhm") and waiting == (said == "Mhm")

    play(scene)


# Stopping Pebbo's voice -----------------------------------------------------------


def test_stopp_silences_pebbo(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        stage.sentence_seconds = 5.0
        stage.answer = "Es war einmal ein Igel."
        await stage.say(stage.sara.id, "Erzähl mir bitte eine lange Geschichte")
        await stage.until(lambda: stage.speaking)
        stage.sentence_seconds, stage.answer = 0.12, "Okay."
        began = time.monotonic()
        await stage.say(stage.sara.id, "Stopp")
        await stage.silence()
        assert time.monotonic() - began < 4 and "Es war einmal ein Igel." not in stage.played

    play(scene)


# The parts on their own -----------------------------------------------------------


def test_nobody_waits_when_nobody_speaks() -> None:
    async def scene() -> None:
        ground = Floor()
        waiting = ground.understood()
        # Not even one round of the event loop, so nothing can change meanwhile.
        with pytest.raises(StopIteration) as done:
            waiting.send(None)
        assert done.value.value is True and not ground.late

    asyncio.run(scene())


def test_a_late_transcript_is_not_waited_for_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(floor, "TRANSCRIPT_SECONDS", 0.05)

    async def scene() -> None:
        ground = Floor()
        ground.speech_started()
        ground.speech_stopped()
        assert not await ground.understood()
        assert ground.late and not ground.open and await ground.understood()
        ground.transcribed(last=True)
        assert not ground.late

    asyncio.run(scene())


def test_everyone_who_waits_for_lost_words_learns_that_they_are_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(floor, "TRANSCRIPT_SECONDS", 0.1)

    async def scene() -> None:
        ground = Floor()
        began = ground.lost
        ground.speech_started()
        first = asyncio.create_task(ground.understood())
        await asyncio.sleep(0.02)
        ground.speech_stopped()
        second = asyncio.create_task(ground.understood(began))
        assert not await first and not await second
        # Neither a late transcript nor new words make up for it in the same turn.
        assert not await ground.understood(began)
        ground.transcribed(last=True)
        ground.speech_started()
        ground.speech_stopped()
        ground.transcribed(last=True)
        assert not await ground.understood(began)
        # For what begins now, nothing is missing.
        assert await ground.understood(ground.lost)

    asyncio.run(scene())


def test_a_later_transcript_does_not_stand_for_lost_words() -> None:
    ground = Floor()
    for _piece in range(2):
        ground.speech_started()
        ground.speech_stopped()
    # Speech is transcribed in order, so nothing comes for the first piece any more.
    ground.transcribed(last=True)
    assert ground.lost == 1 and not ground.open
    for _piece in range(2):
        ground.speech_started()
        ground.speech_stopped()
    ground.transcribed(last=False)
    ground.transcribed(last=True)
    assert ground.lost == 1 and not ground.open


def test_words_are_waited_for_when_an_earlier_transcript_comes_after_giving_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(floor, "TRANSCRIPT_SECONDS", 0.05)

    async def scene() -> None:
        ground = Floor()
        for _piece in range(2):
            ground.speech_started()
            ground.speech_stopped()
        assert not await ground.understood() and not ground.open
        monkeypatch.setattr(floor, "TRANSCRIPT_SECONDS", 5.0)
        ground.transcribed(last=False)
        assert ground.open, "the second piece may still be a stop"
        waiting = asyncio.create_task(ground.understood())
        await asyncio.sleep(0.02)
        assert not waiting.done()
        ground.transcribed(last=True)
        assert await waiting and not ground.open

    asyncio.run(scene())


def test_a_tool_that_comes_after_lost_words_is_not_started(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(floor, "TRANSCRIPT_SECONDS", 0.05)

    async def scene() -> None:
        ground, store = Floor(), Store(":memory:")
        state = ConversationState(store, recognizer=None)
        first = ToolContext(store, None, state, floor=ground)
        ground.speech_started()
        ground.speech_stopped()
        assert not await ground.understood(), "someone else waits and gives up"
        assert first.interrupted() is LISTEN_FIRST
        halted = await first.halted()
        assert halted is not None and halted.say == NOT_HEARD
        again = await first.halted()
        assert again is not None and again.outcome == "cut off", "nothing else of that turn is started"
        assert await ToolContext(store, None, state, floor=ground).halted() is None

    asyncio.run(scene())


def test_someone_who_keeps_speaking_is_not_waited_for_forever(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(floor, "SPEECH_SECONDS", 0.05)

    async def scene() -> None:
        ground = Floor()
        ground.speech_started()
        assert not await ground.understood()
        assert ground.open, "they still speak, so nothing is sent either"

    asyncio.run(scene())


def test_a_spoken_question_can_be_answered_only_once_it_was_heard() -> None:
    def asked(*, aloud: bool) -> tuple[RoutineTalk, OpenQuestion]:
        talk, new = (
            RoutineTalk(aloud=aloud),
            OpenQuestion("save", 1, 1, "Morgenlicht", "Morgens Licht", "v", "u"),
        )
        talk.ask(new)
        return talk, new

    assert asked(aloud=False)[1].direct, "in the chat the question is there to read"
    talk, new = asked(aloud=True)
    assert not new.direct
    talk.heard()
    assert new.direct
    talk, new = asked(aloud=True)
    talk.cut_off()
    talk.heard()  # What was heard was something else.
    assert not new.direct


def test_only_the_transcript_of_the_last_words_counts() -> None:
    ground = Floor()
    ground.speech_started()
    ground.speech_stopped()
    ground.transcribed(last=False)
    assert ground.open
    ground.speech_started()
    ground.transcribed(last=True)
    assert ground.open, "someone speaks again"
    ground.speech_stopped()
    ground.transcribed(last=True)
    assert not ground.open


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Danke schön", Utterance.BACKCHANNEL),
        ("Okay, dankeschön", Utterance.BACKCHANNEL),
        ("Thank you, Pebbo", Utterance.BACKCHANNEL),
        ("Okay, thank you so much, Pebo", Utterance.BACKCHANNEL),
        ("Vielen lieben Dank dir, Pebbo", Utterance.BACKCHANNEL),
        ("Thank you, Pebbo, louder please", Utterance.CONTENT),
        ("Danke, Pebbo, noch lauter bitte", Utterance.CONTENT),
        ("Nee", Utterance.STOP),
        ("No", Utterance.STOP),
        ("Cancel", Utterance.STOP),
        ("Okay, nope", Utterance.STOP),
        ("There is no milk", Utterance.CONTENT),
        ("Nicht!", Utterance.STOP),
        ("Ja, falsch", Utterance.STOP),
        ("Das ist nicht schlecht", Utterance.CONTENT),
    ],
)
def test_what_a_short_answer_means(text: str, kind: Utterance) -> None:
    assert classify(text) is kind
