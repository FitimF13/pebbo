"""What a client is told about a conversation: accepted turns, Pebbo's sentences and states.

The scenes run through the pipeline as the core puts it together (see ``voice_stage``) and read
the data messages the pipeline hands to the PC app's connection. Two synthetic markers tell a
private announcement from an ordinary turn: the first must never leave the core as text, the
second must arrive where a turn belongs. ``test_caption_client.py`` repeats the main cases over a
real connection on this computer.
"""

from __future__ import annotations

import asyncio
import json
import math
import statistics
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from fake_ollama import fake_ollama
from loguru import logger
from pipecat.frames.frames import (
    ErrorFrame,
    Frame,
    InterimTranscriptionFrame,
    LLMContextFrame,
    LLMMessagesAppendFrame,
    OutputTransportMessageUrgentFrame,
    TranscriptionFrame,
    TTSTextFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection
from pipecat.processors.frameworks.rtvi import models as rtvi
from pydantic import BaseModel
from test_floor import Play, Scene, ask_for_light
from test_turn_speakers import GUEST
from voice_stage import LIGHT, Stage

from pebbo.delivery import delivery_for
from pebbo.devices.gateway import XiaozhiSerializer
from pebbo.tools.mcp import DONE
from pebbo.voice import assistant, backchannel, captions, models
from pebbo.voice.assistant import WORD_MISSING
from pebbo.voice.backchannel import PRIVATE_GONE_SECONDS, Overheard, SpokenTextMemory
from pebbo.voice.captions import (
    CONVERSATION_FAILED,
    NOT_TAKEN,
    PHASES,
    STATE_MESSAGES,
    ClientMessages,
    HeardCaptions,
    SaidCaptions,
)
from pebbo.voice.elsewhere import PrivateSpeech, private_speech_for
from pebbo.voice.models import HeardFrame, SharedWhisperSTTService
from pebbo.voice.speaker_tap import JOIN_SECONDS

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

# Said to one person. None of its telling words may ever leave the core as text.
PRIVATE = "Sara, ich soll dich erinnern: Zimtstern Vorrat auffüllen."
PRIVATE_MARKS = ("Zimtstern", "Vorrat", "auffüllen")
# Said to someone else, at the same time or right after it.
OTHER = "Alex, ich soll dich erinnern: Kardamom Kapseln mahlen."
MARKS = (*PRIVATE_MARKS, "Kardamom", "Kapseln", "mahlen")
# An ordinary request and its answer. Both belong on the screen.
ASKED = "Wie viele Saturnringe gibt es eigentlich?"
ANSWER = "Sieben Hauptringe, soweit ich weiss!"
# The same request with a telling word of the announcement in it.
WITH_ITS_WORD = "Wie viel Vorrat an Saturnringen gibt es?"
# A request Pebbo has to do something for, with that word in it.
LIGHT_BY_ITS_WORD = "Mach das Küchenlicht beim Vorrat an"
# What Pebbo's own messages may be about.
OWN_MESSAGES = {"wake", "emotion", "heard", "says", "phase"}
# The log of the scene that is being played, from the lowest level of every module.
LOG: list[str] = []
# Words of the announcement a person said themselves later in the scene, after its echo had faded.
THEIRS: set[str] = set()


def captions_of(stage: Stage, since: int = 0) -> list[tuple[str, str]]:
    """The captions the PC app was sent, in order."""
    own = [m["data"] for m in stage.sent[since:] if m.get("type") == "server-message"]
    return [(data["type"], data["text"]) for data in own if data.get("type") in ("heard", "says")]


def kinds(stage: Stage) -> set[str]:
    return {str(message.get("type")) for message in stage.sent}


def without_captions(stage: Stage) -> str:
    """Everything the PC app was sent besides the text of the captions."""
    rest = [m for m in stage.sent if m.get("data", {}).get("type") not in ("heard", "says")]
    return json.dumps(rest, ensure_ascii=False)


def only_what_a_client_may_know(stage: Stage) -> None:
    """Every message is a state of the library's or one of Pebbo's own, and words are in captions only."""
    for message in stage.sent:
        kind, data = message.get("type"), message.get("data") or {}
        assert kind in STATE_MESSAGES | {"server-message", "error", "error-response"}, message
        if kind == "server-message":
            assert data.get("type") in OWN_MESSAGES, message
            assert set(data) <= {"type", "state", "emotion", "phase", "text"}, message
            assert ("text" in data) == (data["type"] in ("heard", "says")), message
        elif kind in ("error", "error-response"):
            assert set(data) <= {"error", "fatal"}, message
        elif kind != "bot-ready":
            assert not data, message


def private_anywhere(stage: Stage) -> list[str]:
    """Where a telling word of the private announcement turned up."""
    places = {
        "PC app": json.dumps(stage.sent, ensure_ascii=False),
        "body": str(stage.events),
        "models": str(stage.requests()),
        "conversation": str(stage.seen),
        "captions": str(stage.played),
        "database": "\n".join(stage.store._db.iterdump()),
    }
    marks = [mark for mark in MARKS if mark not in THEIRS]
    return [place for place, held in places.items() if any(mark in held for mark in marks)]


def private_in_the_log() -> list[str]:
    """The log lines with a telling word of a private announcement in them."""
    marks = [mark for mark in MARKS if mark not in THEIRS]
    return [line for line in LOG if any(mark in line for mark in marks)]


def nothing_private_so_far(*stages: Stage, theirs: tuple[str, ...] = ()) -> None:
    """Nothing of the announcement has left the core. From here on a person says ``theirs`` themselves."""
    for stage in stages:
        assert private_anywhere(stage) == []
    assert private_in_the_log() == []
    THEIRS.update(theirs)


def wakes(stage: Stage, since: int = 0) -> list[str]:
    """What the PC app was told about Pebbo waking up or going to sleep."""
    own = [m["data"] for m in stage.sent[since:] if m.get("type") == "server-message"]
    return [data["state"] for data in own if data.get("type") == "wake"]


def _conversation(monkeypatch: pytest.MonkeyPatch, *, wake: bool, awake: bool = True) -> Iterator[Play]:
    with fake_ollama(lambda _kind, _body: {}) as ollama:
        LOG.clear()
        THEIRS.clear()
        sink = logger.add(lambda line: LOG.append(str(line)), level="TRACE", format="{name} {message}")

        async def run(scene: Scene) -> None:
            async with Stage(ollama, wake=wake).running(monkeypatch, awake=awake) as stage:
                await scene(stage)
                only_what_a_client_may_know(stage)
            # After the conversation ended, with its summary written.
            assert private_anywhere(stage) == []
            assert LOG and private_in_the_log() == []

        yield lambda scene: asyncio.run(run(scene))
        logger.remove(sink)


@pytest.fixture(params=[True, False], ids=["wake phrase", "no wake phrase"])
def play(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Play]:
    """A conversation at the PC app. Its log is read at the lowest level, from every module."""
    yield from _conversation(monkeypatch, wake=request.param)


@pytest.fixture
def nap(monkeypatch: pytest.MonkeyPatch) -> Iterator[Play]:
    """A conversation at the PC app in which nobody has woken Pebbo yet."""
    yield from _conversation(monkeypatch, wake=True, awake=False)


async def reminded(stage: Stage, seconds: float = 0.6, text: str = PRIVATE) -> asyncio.Future[str]:
    """The private announcement is being played."""
    before, usual = stage.announced, stage.sentence_seconds
    stage.sentence_seconds = seconds
    said = stage.remind(text)
    await stage.until(lambda: stage.announced > before and stage.speaking)
    stage.sentence_seconds = usual
    await asyncio.sleep(0.1)
    return said  # type: ignore[return-value]


async def asks(stage: Stage, who: int | None = None, text: str = ASKED) -> None:
    """Someone asks the ordinary question and Pebbo answers it."""
    stage.quiet()
    stage.answer = ANSWER
    stage.played.clear()
    await stage.say(stage.sara.id if who is None else who, text)
    await stage.until(lambda: ANSWER in stage.played)
    await stage.silence()


# Ordinary turns ----------------------------------------------------------------


def test_an_ordinary_request_is_shown_once_pebbo_takes_it_up_and_answers(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        assert captions_of(stage)[0] == ("heard", "Hey Pebbo, wie geht es dir heute?")
        since = len(stage.sent)
        await asks(stage)
        assert captions_of(stage, since) == [("heard", ASKED), ("says", ANSWER)]
        # The model answered exactly what the screen shows.
        assert ASKED in stage.seen[-1] and "Saturnringe" in str(stage.requests())
        # The states the face and the screen reader's status follow are still reported.
        states = [m["type"] for m in stage.sent[since:] if m["type"] != "server-message"]
        for state in ("user-started-speaking", "user-stopped-speaking", "bot-llm-started"):
            assert state in states
        assert states.index("bot-llm-started") < states.index("bot-started-speaking")
        assert states[-1] == "bot-stopped-speaking"
        # The moment of the transcript and of the model's first text, without their words.
        phases = [m["data"] for m in stage.sent[since:] if m.get("data", {}).get("type") == "phase"]
        assert phases == [{"type": "phase", "phase": "transcript"}, {"type": "phase", "phase": "llm-text"}]

    play(scene)


def test_a_turn_in_two_parts_is_shown_as_the_turn_pebbo_answers(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        since = len(stage.sent)
        stage.answer = ANSWER
        # A pause in the middle of the sentence: two stretches of speech, the first transcript late.
        stage.finished = False
        await stage.start_speaking()
        await stage.stop_speaking(stage.sara.id)
        await stage.start_speaking()
        await stage.transcript("Wie viele Saturnringe", last=False)
        assert captions_of(stage, since) == [], "nothing is shown while the turn is open"
        stage.finished = True
        await stage.stop_speaking(stage.sara.id)
        await stage.transcript("gibt es eigentlich?")
        await stage.until(lambda: ANSWER in stage.played)
        await stage.silence()
        assert captions_of(stage, since) == [("heard", ASKED), ("says", ANSWER)]

    play(scene)


def test_a_new_sentence_into_an_answer_replaces_it_on_the_screen(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        since = len(stage.sent)
        stage.answer, stage.sentence_seconds = "Das dauert jetzt eine ganze Weile.", 1.5
        await stage.say(stage.sara.id, "Erzähl mir etwas über Kometen")
        await stage.until(lambda: stage.speaking)
        await asyncio.sleep(0.2)
        stage.sentence_seconds = 0.12
        await asks(stage, stage.alex.id)
        shown = captions_of(stage, since)
        # The answer that was cut off was never played to its end, so it has no caption.
        assert shown == [("heard", "Erzähl mir etwas über Kometen"), ("heard", ASKED), ("says", ANSWER)]
        assert "bot-interrupted" in kinds(stage)

    play(scene)


def test_an_unfinished_question_into_an_answer_is_answered_once_after_its_pause(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        since, answered = len(stage.sent), len(stage.seen)
        stage.answer, stage.sentence_seconds = "Das dauert jetzt eine ganze Weile.", 3.0
        await stage.say(stage.sara.id, "Erzähl mir etwas über Kometen")
        await stage.until(lambda: stage.speaking)
        stage.answer, stage.sentence_seconds = ANSWER, 0.12
        # Smart Turn finds the question into the answer unfinished: the person may go on.
        stage.finished = False
        await stage.start_speaking()
        await stage.stop_speaking(stage.alex.id, 1.0)
        asked = time.monotonic()
        await stage.transcript("Und wie viele Saturnringe")
        await stage.until(lambda: ANSWER in stage.played)
        # It ends with its pause, long before the conversation gives an open turn up (5 s).
        assert time.monotonic() - asked < 3.5
        await stage.silence()
        assert captions_of(stage, since) == [
            ("heard", "Erzähl mir etwas über Kometen"),
            ("heard", "Und wie viele Saturnringe"),
            ("says", ANSWER),
        ]
        assert len(stage.seen) == answered + 2
        # The stop was not lost on the way either: nothing stood still waiting for it.
        assert "timed out waiting for task to cancel" not in "".join(LOG)

    play(scene)


def test_a_hold_into_an_answer_leaves_no_turn_open_and_the_next_request_is_answered_once(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        stage.answer, stage.sentence_seconds = "Das dauert jetzt eine ganze Weile.", 3.0
        await stage.say(stage.sara.id, "Erzähl mir etwas über Kometen")
        await stage.until(lambda: stage.speaking)
        stage.sentence_seconds = 0.12
        stage.finished = False
        await stage.say(stage.sara.id, "Warte mal")
        await stage.until(lambda: not stage.speaking)
        await stage.silence()
        since, answered = len(stage.sent), len(stage.seen)
        stage.finished = True
        await asks(stage)
        assert captions_of(stage, since) == [("heard", ASKED), ("says", ANSWER)]
        assert len(stage.seen) == answered + 1
        assert "timed out waiting for task to cancel" not in "".join(LOG)

    play(scene)


# What the microphone hears and Pebbo does not take up ---------------------------


def test_results_that_are_not_final_and_sounds_into_an_answer_are_never_shown(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        since = len(stage.sent)
        await stage._hears(InterimTranscriptionFrame("Wie viele Saturn", "", "now"))
        await stage._hears(InterimTranscriptionFrame("Wie viele Saturnringe gibt", "", "now"))
        await stage.settle()
        assert "Saturn" not in json.dumps(stage.sent[since:])
        stage.answer, stage.sentence_seconds = ANSWER, 0.8
        await stage.say(stage.sara.id, ASKED)
        await stage.until(lambda: stage.speaking)
        await asyncio.sleep(0.1)
        # A sound of agreement, and Pebbo's own voice from the loudspeaker.
        await stage.say(stage.sara.id, "Mhm, genau")
        await stage.say(GUEST, "Sieben Hauptringe soweit ich weiss")
        await stage.silence()
        assert captions_of(stage, since) == [("heard", ASKED), ("says", ANSWER)]
        assert "Mhm" not in json.dumps(stage.sent) and stage.seen[-1].count("Hauptringe") == 0

    play(scene)


def test_talk_in_the_room_while_pebbo_sleeps_is_never_shown(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        if not stage.wake:
            return  # Without the wake phrase Pebbo answers everyone.
        await stage.say(stage.sara.id, "Stopp")
        await stage.until(lambda: {"type": "wake", "state": "asleep"} in [m.get("data") for m in stage.sent])
        since = len(stage.sent)
        await stage.say(GUEST, "Die Mondkrater sieht man heute besonders gut.")
        await stage.say(stage.alex.id, "Stimmt, die Mondkrater sind toll.")
        await asyncio.sleep(0.3)
        assert captions_of(stage, since) == [] and "Mondkrater" not in json.dumps(stage.sent)
        # What nobody said to Pebbo reaches no model and no log line, at any level.
        assert "Mondkrater" not in str(stage.requests()) + str(stage.seen) + "".join(LOG)

    play(scene)


# A private announcement -----------------------------------------------------------


def test_a_private_announcement_and_its_echo_in_late_pieces_never_become_text(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        since = len(stage.sent)
        said = await reminded(stage)
        # The microphone hears the loudspeaker. Speech stops the announcement.
        await stage.start_speaking()
        assert await said == "lost"
        await stage.stop_speaking(GUEST, 0.6)
        # A second piece before the first one is understood, then a cough that is never understood.
        await stage.start_speaking()
        await stage.stop_speaking(GUEST, 0.5)
        await stage.transcript("Sara, ich soll dich erinnern Zimtstern", last=False)
        await stage.start_speaking()
        await stage.stop_speaking(stage.alex.id, 0.3)
        await stage.transcript("Vorrat auffüllen", last=False)
        await stage.settle()
        assert captions_of(stage, since) == [] and len(stage.seen) == 1
        # Someone else speaks next, with the cough still not understood.
        await asks(stage, GUEST)
        assert captions_of(stage, since) == [("heard", ASKED), ("says", ANSWER)]
        assert ASKED in stage.seen[-1]

    play(scene)


def test_a_piece_of_the_announcement_mixed_with_other_words_is_dropped_whoever_speaks(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        since = len(stage.sent)
        said = await reminded(stage)
        await stage.start_speaking()
        assert await said == "lost"
        await stage.stop_speaking(GUEST)
        # A guest talks into it. Speech recognition got a part of the announcement and their words.
        await stage.transcript("Zimtstern Vor was sagt er da gerade")
        await stage.settle()
        assert captions_of(stage, since) == [] and len(stage.seen) == 1
        # The guest's own words are dropped with it, and are in no log line either.
        assert "sagt er da" not in json.dumps(stage.sent, ensure_ascii=False) + "".join(LOG)
        # A request right after it may lack its beginning: Pebbo answers, but does nothing.
        await asks(stage, GUEST)
        assert captions_of(stage, since)[0] == ("heard", ASKED)

    play(scene)


def test_the_end_of_an_announcement_that_is_heard_late_is_not_shown(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        since = len(stage.sent)
        stage.clock.stop()
        said = await reminded(stage, 0.3)
        assert await said == "played"
        # The loudspeaker plays later than the core handed the audio over, after a pause in the text.
        await stage.clock.advance(0.5)
        await stage.say(GUEST, "Vorrat auffüllen")
        await stage.settle()
        assert captions_of(stage, since) == [] and len(stage.seen) == 1
        # Its words are a person's again once its echo has faded.
        await stage.clock.advance(PRIVATE_GONE_SECONDS)
        assert not stage.spoken.private
        nothing_private_so_far(stage, theirs=("Vorrat",))
        await asks(stage, stage.sara.id, WITH_ITS_WORD)
        assert captions_of(stage, since) == [("heard", WITH_ITS_WORD), ("says", ANSWER)]

    play(scene)


def test_a_piece_that_was_understood_keeps_the_rest_of_a_late_echo_out(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        since = len(stage.sent)
        stage.clock.stop()
        said = await reminded(stage, 0.3)
        assert await said == "played"
        # The loudspeaker plays far behind. A piece of the announcement is heard after its end.
        await stage.clock.advance(0.6)
        await stage.say(GUEST, "Zimtstern Vorrat")
        # The rest follows when speech would no longer be compared with the announcement, had
        # that piece not shown that the microphone still hears it.
        await stage.settle()
        await stage.clock.advance(backchannel._PRIVATE_FADES_SECONDS - 0.5)
        assert stage.spoken.private
        await stage.say(GUEST, "auffüllen")
        await stage.settle()
        assert captions_of(stage, since) == [] and len(stage.seen) == 1
        # Nothing is left of it once that has faded as well.
        await stage.clock.advance(PRIVATE_GONE_SECONDS)
        assert not stage.spoken.private
        await asks(stage, GUEST)
        assert captions_of(stage, since) == [("heard", ASKED), ("says", ANSWER)]

    play(scene)


@pytest.mark.parametrize("silence", [JOIN_SECONDS - 0.1, JOIN_SECONDS + 0.1])
def test_an_echo_whose_transcript_comes_after_a_long_silence_never_becomes_text(
    play: Play, silence: float
) -> None:
    async def scene(stage: Stage) -> None:
        since = len(stage.sent)
        stage.clock.stop()
        said = await reminded(stage, 0.3)
        assert await said == "played"
        await stage.clock.advance(0.5)
        echo = await stage.start_speaking()
        await stage.stop_speaking(GUEST)
        # Speech recognition is slow. Someone speaks again before it is done with the echo.
        await stage.clock.advance(silence)
        request = await stage.start_speaking()
        await stage.transcript("Zimtstern Vorrat auffüllen", last=False, of=echo)
        await stage.settle()
        nothing_private_so_far(stage)
        assert captions_of(stage, since) == [] and len(stage.seen) == 1 and stage.played == []
        # What they say is an ordinary request.
        stage.answer = ANSWER
        await stage.stop_speaking(stage.sara.id)
        await stage.transcript(ASKED, of=request)
        await stage.until(lambda: ANSWER in stage.played)
        await stage.silence()
        assert captions_of(stage, since) == [("heard", ASKED), ("says", ANSWER)]

    play(scene)


def test_what_someone_says_over_an_announcement_without_its_words_is_an_ordinary_turn(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        since = len(stage.sent)
        said = await reminded(stage)
        stage.answer = ANSWER
        await stage.start_speaking()
        assert await said == "lost"
        await stage.stop_speaking(stage.alex.id)
        await stage.transcript(ASKED)
        await stage.until(lambda: ANSWER in stage.played)
        await stage.silence()
        assert captions_of(stage, since) == [("heard", ASKED), ("says", ANSWER)]

    play(scene)


def test_a_stop_over_an_announcement_gives_up_the_action_and_confirms_nothing(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        since = len(stage.sent)
        release = await ask_for_light(stage)
        said = await reminded(stage)
        await stage.start_speaking()
        assert await said == "lost"
        await stage.stop_speaking(stage.sara.id)
        release()
        # The stop word arrives together with a piece of the announcement.
        await stage.transcript("Zimtstern stopp")
        await stage.silence()
        assert stage.lit() == 0 and DONE not in stage.played
        # The stop is no turn, so nothing but the request and its answer was shown.
        assert captions_of(stage, since) == [("heard", "Mach das Küchenlicht an"), ("says", "Mach ich!")]

    play(scene)


def test_unclear_words_over_an_announcement_never_start_the_action_they_overlap(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        said = await reminded(stage)
        await stage.start_speaking()
        assert await said == "lost"
        await stage.stop_speaking(stage.sara.id)
        # Nobody knows who said what: the action that was not sent yet is given up.
        await stage.transcript("Zimtstern lieber doch")
        release()
        await stage.silence()
        assert stage.lit() == 0 and DONE not in stage.played

    play(scene)


# A sleeping Pebbo ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "heard",
    [
        "Zimtstern Hey Pebbo, wie spät ist es",
        "Hey Pebbo, wie spät ist es Zimtstern Vorrat",
        "Zimtstern Vorrat auffüllen",
    ],
)
def test_a_call_in_one_transcript_with_the_echo_does_not_wake_a_sleeping_pebbo(nap: Play, heard: str) -> None:
    async def scene(stage: Stage) -> None:
        since = len(stage.sent)
        # A reminder is due while Pebbo sleeps. Its microphone hears it, and someone calls Pebbo.
        said = await reminded(stage)
        await stage.start_speaking()
        assert await said == "lost"
        await stage.stop_speaking(GUEST)
        await stage.transcript(heard)
        await stage.silence()
        # Nobody knows who said the name: Pebbo stays asleep, and nothing of it goes anywhere.
        assert "awake" not in wakes(stage) and captions_of(stage, since) == []
        assert stage.seen == [] and stage.turns() == [] and stage.played == []
        # Once the echo has faded, a call wakes Pebbo as ever, also with a word of the announcement.
        await stage.faded()
        nothing_private_so_far(stage, theirs=("Vorrat",))
        await asks(stage, stage.sara.id, f"Hey Pebbo, {WITH_ITS_WORD}")
        assert wakes(stage) == ["asleep", "awake"]
        assert captions_of(stage, since) == [("heard", f"Hey Pebbo, {WITH_ITS_WORD}"), ("says", ANSWER)]

    nap(scene)


def test_a_call_over_an_announcement_without_its_words_wakes_pebbo_and_is_answered(nap: Play) -> None:
    async def scene(stage: Stage) -> None:
        since = len(stage.sent)
        said = await reminded(stage)
        stage.answer = ANSWER
        await stage.start_speaking()
        assert await said == "lost"
        await stage.stop_speaking(stage.alex.id)
        await stage.transcript(f"Hey Pebbo, {ASKED}")
        await stage.until(lambda: ANSWER in stage.played)
        await stage.silence()
        assert wakes(stage) == ["asleep", "awake"]
        assert captions_of(stage, since) == [("heard", f"Hey Pebbo, {ASKED}"), ("says", ANSWER)]

    nap(scene)


# A second conversation in the same room ---------------------------------------------


def _two_conversations(monkeypatch: pytest.MonkeyPatch, *, wake: bool, awake: bool = True) -> Iterator[Any]:
    def play(scene: Any) -> None:
        async def run() -> None:
            with fake_ollama(lambda _kind, _body: {}) as ollama:
                desk = Stage(ollama, wake=wake)
                async with desk.running(monkeypatch):
                    kitchen = Stage(ollama, wake=wake, beside=desk)
                    async with kitchen.running(monkeypatch, awake=awake):
                        await scene(desk, kitchen)
                        only_what_a_client_may_know(kitchen)
                assert private_anywhere(desk) == [] and private_anywhere(kitchen) == []
                assert LOG and private_in_the_log() == []

        asyncio.run(run())

    LOG.clear()
    THEIRS.clear()
    sink = logger.add(lambda line: LOG.append(str(line)), level="TRACE", format="{name} {message}")
    yield play
    logger.remove(sink)


@pytest.fixture(params=[True, False], ids=["wake phrase", "no wake phrase"])
def rooms(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Two conversations of one Pebbo: the desk, and a second PC app that hears the desk."""
    yield from _two_conversations(monkeypatch, wake=request.param)


@pytest.fixture
def sleeping_room(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The desk, and a second PC app that hears it and where nobody has woken Pebbo yet."""
    yield from _two_conversations(monkeypatch, wake=True, awake=False)


def test_a_second_device_that_hears_the_announcement_shows_and_answers_none_of_it(rooms: Any) -> None:
    async def scene(desk: Stage, kitchen: Stage) -> None:
        since, answered = len(kitchen.sent), len(kitchen.seen)
        desk.clock.stop()
        said = await reminded(desk)
        # The kitchen's microphone hears the desk's loudspeaker, which stops the announcement.
        await kitchen.start_speaking()
        assert await said == "lost"
        await kitchen.stop_speaking(GUEST, 0.6)
        await kitchen.start_speaking()
        await kitchen.stop_speaking(GUEST, 0.4)
        # Both transcripts arrive after the echo window at both devices.
        await desk.clock.advance(PRIVATE_GONE_SECONDS + 0.01)
        assert not desk.spoken.private and not kitchen.spoken.private
        await kitchen.transcript("Sara ich soll dich erinnern", last=False)
        await kitchen.transcript("Zimtstern Vor")
        await kitchen.settle()
        assert captions_of(kitchen, since) == [] and len(kitchen.seen) == answered
        # An ordinary request there is answered as before.
        await kitchen.faded()
        await asks(kitchen, kitchen.alex.id)
        assert captions_of(kitchen, since) == [("heard", ASKED), ("says", ANSWER)]

    rooms(scene)


def test_a_sleeping_second_device_is_not_woken_by_a_call_mixed_with_the_echo(sleeping_room: Any) -> None:
    async def scene(desk: Stage, kitchen: Stage) -> None:
        since = len(kitchen.sent)
        said = await reminded(desk)
        # The kitchen's microphone hears the desk's loudspeaker while someone there calls Pebbo.
        await kitchen.start_speaking()
        assert await said == "lost"
        await kitchen.stop_speaking(GUEST)
        await kitchen.transcript("Zimtstern Hey Pebbo, wie spät ist es")
        await kitchen.silence()
        assert "awake" not in wakes(kitchen) and captions_of(kitchen, since) == []
        assert kitchen.seen == [] and kitchen.played == []
        # A call without a word of it wakes the kitchen right away, with the echo still possible.
        assert kitchen.spoken.private
        await asks(kitchen, kitchen.alex.id, f"Hey Pebbo, {ASKED}")
        assert wakes(kitchen) == ["asleep", "awake"]
        assert captions_of(kitchen, since) == [("heard", f"Hey Pebbo, {ASKED}"), ("says", ANSWER)]

    sleeping_room(scene)


def test_speech_at_a_second_device_that_goes_on_into_an_announcement_is_sorted_like_speech_over_it(
    rooms: Any,
) -> None:
    async def scene(desk: Stage, kitchen: Stage) -> None:
        since, answered = len(kitchen.sent), len(kitchen.seen)
        # Someone in the kitchen is already speaking when the desk begins its announcement.
        await kitchen.start_speaking()
        said = await reminded(desk, 0.3)
        assert await said == "played"
        await kitchen.stop_speaking(GUEST)
        # Speech recognition is slow: the transcript comes after the announcement's echo has faded.
        await kitchen.faded()
        await kitchen.transcript("Zimtstern Vor was sagt er da gerade")
        await kitchen.silence()
        assert captions_of(kitchen, since) == [] and len(kitchen.seen) == answered
        assert "sagt er da" not in json.dumps(kitchen.sent, ensure_ascii=False) + "".join(LOG)

    rooms(scene)


def test_the_echo_of_one_announcement_is_still_known_when_the_next_one_begins(rooms: Any) -> None:
    async def scene(desk: Stage, kitchen: Stage) -> None:
        since, answered = len(kitchen.sent), len(kitchen.seen)
        said = await reminded(desk, 0.3)
        assert await said == "played"
        # The kitchen hears the end of it. Speech recognition takes its time.
        await kitchen.start_speaking()
        await kitchen.stop_speaking(GUEST, 0.5)
        # Its echo has faded when the desk says the next one, to someone else.
        await kitchen.faded()
        other = await reminded(desk, 0.3, OTHER)
        await kitchen.transcript("Zimtstern Vorrat")
        assert await other == "played"
        await kitchen.say(GUEST, "Kardamom Kapseln")
        await kitchen.silence()
        assert captions_of(kitchen, since) == [] and len(kitchen.seen) == answered
        await kitchen.faded()
        await asks(kitchen, kitchen.alex.id)
        assert captions_of(kitchen, since) == [("heard", ASKED), ("says", ANSWER)]

    rooms(scene)


@pytest.mark.parametrize("wake", [True, False], ids=["wake phrase", "no wake phrase"])
def test_a_conversation_that_begins_during_an_announcement_shows_none_of_it(
    monkeypatch: pytest.MonkeyPatch, wake: bool
) -> None:
    async def run() -> None:
        with fake_ollama(lambda _kind, _body: {}) as ollama:
            desk = Stage(ollama, wake=wake)
            async with desk.running(monkeypatch):
                said = await reminded(desk, 6.0)
                # The PC app in the same room connects while the desk is saying it.
                kitchen = Stage(ollama, wake=wake, beside=desk)
                async with kitchen.running(monkeypatch, awake=False):
                    assert kitchen.spoken.private and kitchen.spoken._private_until == math.inf
                    await kitchen.start_speaking()
                    assert await said == "lost"
                    await kitchen.stop_speaking(GUEST)
                    await kitchen.transcript("Zimtstern Vorrat auffüllen")
                    await kitchen.silence()
                    assert captions_of(kitchen) == [] and kitchen.seen == [] and kitchen.played == []
                    assert wakes(kitchen) == ["asleep" if wake else "awake"]
                    await kitchen.faded()
                    asked = f"Hey Pebbo, {ASKED}" if wake else ASKED
                    await asks(kitchen, kitchen.alex.id, asked)
                    assert captions_of(kitchen) == [("heard", asked), ("says", ANSWER)]
                    only_what_a_client_may_know(kitchen)
            assert private_anywhere(desk) == [] and private_anywhere(kitchen) == []

    THEIRS.clear()
    asyncio.run(run())


@pytest.mark.parametrize("wake", [True, False], ids=["wake phrase", "no wake phrase"])
def test_an_announcement_that_ends_with_its_conversation_fades_for_the_other_one(
    monkeypatch: pytest.MonkeyPatch, wake: bool
) -> None:
    async def run() -> None:
        with fake_ollama(lambda _kind, _body: {}) as ollama:
            kitchen = Stage(ollama, wake=wake)
            async with kitchen.running(monkeypatch):
                since = len(kitchen.sent)
                desk = Stage(ollama, wake=wake, beside=kitchen)
                async with desk.running(monkeypatch):
                    said = await reminded(desk, 6.0)
                    assert kitchen.spoken._private_until == math.inf
                # The desk lost its connection in the middle of the sentence.
                assert kitchen.spoken._private_until < math.inf
                assert await said in ("lost", "withheld")
                await kitchen.faded()
                assert private_anywhere(kitchen) == []
                THEIRS.add("Vorrat")
                await asks(kitchen, kitchen.sara.id, WITH_ITS_WORD)
                assert captions_of(kitchen, since) == [("heard", WITH_ITS_WORD), ("says", ANSWER)]
            assert private_anywhere(desk) == [] and private_anywhere(kitchen) == []

    THEIRS.clear()
    asyncio.run(run())


@pytest.mark.parametrize("step", ["end_conversation", "unsubscribe"])
def test_an_announcement_fades_for_the_other_conversation_even_if_ending_its_own_fails(
    monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    def fail(*_arguments: object) -> None:
        raise RuntimeError("a synthetic failure")

    async def run() -> None:
        with fake_ollama(lambda _kind, _body: {}) as ollama:
            kitchen = Stage(ollama, wake=False)
            async with kitchen.running(monkeypatch):
                desk = Stage(ollama, wake=False, beside=kitchen)
                with monkeypatch.context() as patch, pytest.raises(RuntimeError, match="synthetic"):
                    if step == "unsubscribe":
                        patch.setattr(
                            delivery_for(kitchen.store).whereabouts, "subscribe", lambda _hush: fail
                        )
                    async with desk.running(monkeypatch):
                        await reminded(desk, 6.0)
                        assert kitchen.spoken._private_until == math.inf
                        if step == "end_conversation":
                            patch.setattr(assistant.PersonalContext, "end_conversation", fail)
                # The desk's conversation has ended all the same, and the announcement with it.
                await kitchen.until(lambda: kitchen.spoken._private_until < math.inf)
                others = private_speech_for(kitchen.store)
                await kitchen.until(lambda: list(others._listening) == [kitchen.spoken])
                await kitchen.faded()

    asyncio.run(run())


def test_an_announcement_fades_for_the_other_conversation_if_its_own_is_cancelled_and_ending_it_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nobody saw the client disconnect, so the conversation ends itself and only there it fails."""

    def fail(*_arguments: object) -> None:
        raise RuntimeError("a synthetic failure")

    async def run() -> None:
        with fake_ollama(lambda _kind, _body: {}) as ollama:
            kitchen = Stage(ollama, wake=False)
            async with kitchen.running(monkeypatch):
                desk = Stage(ollama, wake=False, beside=kitchen)
                async with desk.running(monkeypatch):
                    await reminded(desk, 6.0)
                    assert kitchen.spoken._private_until == math.inf
                    with monkeypatch.context() as patch:
                        patch.setattr(assistant.PersonalContext, "end_conversation", fail)
                        assert desk.conversing is not None
                        desk.conversing.cancel()
                        await asyncio.wait({desk.conversing}, timeout=10)
                        assert desk.conversing.done()
                        with pytest.raises(RuntimeError, match="synthetic"):
                            desk.conversing.result()
                    # The announcement ends by itself. That the conversation has left the others
                    # is what would be missing if leaving waited for the step that failed.
                    assert kitchen.spoken._private_until < math.inf
                    assert list(private_speech_for(kitchen.store)._listening) == [kitchen.spoken]

    asyncio.run(run())


def test_a_stop_at_a_second_device_over_the_announcement_still_gives_up_its_action(rooms: Any) -> None:
    async def scene(desk: Stage, kitchen: Stage) -> None:
        release = await ask_for_light(kitchen)
        said = await reminded(desk)
        await kitchen.start_speaking()
        assert await said == "lost"
        await kitchen.stop_speaking(kitchen.sara.id)
        release()
        await kitchen.transcript("Zimtstern Vorrat halt stopp")
        await kitchen.silence()
        assert kitchen.lit() == 0 and DONE not in kitchen.played

    rooms(scene)


def test_two_announcements_at_two_devices_are_both_known_at_each_until_the_last_one_ends() -> None:
    desk, kitchen, shared = SpokenTextMemory(), SpokenTextMemory(), PrivateSpeech()
    leave_desk, leave_kitchen = shared.join(desk), shared.join(kitchen)
    other = "Alex, ich soll dich erinnern: Kardamom Kapseln mahlen."
    shared.began(desk, PRIVATE)
    shared.began(kitchen, other)
    for memory in (desk, kitchen):
        assert memory.overheard("Zimtstern Vorrat") is Overheard.ECHO
        assert memory.overheard("Kardamom Kapseln mahlen") is Overheard.ECHO
        assert memory.overheard("Zimtstern und morgen das Radio") is Overheard.UNCLEAR
    # The first one ended. Speech can still be the echo of the other, at either device.
    shared.over(desk)
    assert desk.private and kitchen.private and desk._private_until == math.inf
    # A conversation that ends in the middle of its announcement no longer plays it.
    leave_kitchen()
    assert desk.private and desk._private_until < math.inf
    assert kitchen._private_until < math.inf
    leave_desk()
    # The next announcement is compared on its own again once the others have faded.
    desk._private_until = 0.0
    desk.add_private(other)
    assert desk.overheard("Zimtstern Vorrat") is None


def test_conversations_of_another_pebbo_do_not_share_what_is_said(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        with fake_ollama(lambda _kind, _body: {}) as ollama:
            first, second = Stage(ollama, wake=False), Stage(ollama, wake=False)
            assert private_speech_for(first.store) is not private_speech_for(second.store)
            private_speech_for(first.store).join(first.spoken)
            private_speech_for(second.store).join(second.spoken)
            private_speech_for(first.store).began(first.spoken, PRIVATE)
            assert first.spoken.private and not second.spoken.private

    asyncio.run(run())


# A body ----------------------------------------------------------------------------


def test_a_body_gets_its_face_and_no_words(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        with fake_ollama(lambda _kind, _body: {}) as ollama:
            async with Stage(ollama, wake=True, body=True).running(monkeypatch) as stage:
                await asks(stage)
                assert await (await reminded(stage)) == "played"
                assert stage.events and {key for event in stage.events for key in event} <= {
                    "type",
                    "state",
                    "emotion",
                }
                assert {event["type"] for event in stage.events} <= {"wake", "emotion"}
                assert captions_of(stage) == []
                # What the library still reports goes nowhere: the body's connection sends no such message.
                serializer = XiaozhiSerializer(lambda _message: asyncio.sleep(0))
                for message in stage.sent:
                    assert (
                        await serializer.serialize(OutputTransportMessageUrgentFrame(message=message)) is None
                    )
                only_what_a_client_may_know(stage)
            assert private_anywhere(stage) == []

    asyncio.run(run())


# Failures --------------------------------------------------------------------------


def test_a_failure_tells_the_client_its_type_and_never_what_was_said(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        since = len(stage.sent)

        def errors() -> list[str]:
            return [m["data"]["error"] for m in stage.sent[since:] if m["type"] == "error"]

        # Speech synthesis fails with an error that quotes the sentence.
        stage.broken.add("Saturnfehler")
        stage.answer = "Der Saturnfehler ist da."
        await stage.say(stage.sara.id, ASKED)
        await stage.until(lambda: len(errors()) == 1)
        # Other parts of the pipeline fail with errors that quote what they worked on.
        await stage._microphone.push_error("no Kometenfehler here", exception=ValueError("Kometenfehler"))
        await stage.until(lambda: len(errors()) == 2)
        await stage._microphone.push_error("Kometenfehler again")
        await stage.until(lambda: len(errors()) == 3)
        assert errors() == [
            "Speech synthesis failed (RuntimeError)",
            f"{CONVERSATION_FAILED} (ValueError)",
            CONVERSATION_FAILED,
        ]
        told = json.dumps(stage.sent, ensure_ascii=False)
        assert "Saturnfehler" not in told and "Kometenfehler" not in told
        stage.broken.clear()
        # The conversation goes on.
        await asks(stage)
        assert captions_of(stage, since)[-2:] == [("heard", ASKED), ("says", ANSWER)]

    play(scene)


class _Messages(ClientMessages):
    """The real processor, without a pipeline around it: what it would send is kept."""

    def __init__(self) -> None:
        super().__init__()
        self.pushed: list[Frame] = []

    async def push_frame(self, frame: Frame, direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
        self.pushed.append(frame)

    def sent(self) -> list[dict[str, Any]]:
        return [f.message for f in self.pushed if isinstance(f, OutputTransportMessageUrgentFrame)]


def _library_messages() -> list[type[BaseModel]]:
    """Every message the speech library can send to a client."""
    found = [
        model
        for model in vars(rtvi).values()
        if isinstance(model, type) and issubclass(model, BaseModel) and "type" in model.model_fields
    ]
    return [model for model in found if isinstance(model.model_fields["type"].default, str)]


def test_of_the_librarys_messages_only_states_pass_and_none_with_words() -> None:
    messages = _library_messages()
    kinds = {str(model.model_fields["type"].default) for model in messages}
    # The library knows the states Pebbo passes on, and many messages with words in them.
    assert kinds >= STATE_MESSAGES and len(kinds) > 40
    assert {"user-transcription", "user-input", "stt-raw-text", "user-llm-text", "bot-output"} <= kinds
    assert {"bot-llm-text", "bot-transcription", "bot-tts-text", "llm-raw-text", "metrics"} <= kinds

    async def run() -> None:
        for model in messages:
            kind = str(model.model_fields["type"].default)
            processor = _Messages()
            data = SimpleNamespace(text="Zimtstern", final=True, error="Zimtstern", content="Zimtstern")
            await processor.push_transport_message(model.model_construct(data=data))
            sent = processor.sent()
            if kind in STATE_MESSAGES or kind == "server-message":
                assert len(sent) == 1
                # A state has no place for words. Pebbo's own messages are made by Pebbo.
                data_fields = model.model_fields.get("data")
                assert kind in ("bot-ready", "server-message") or data_fields is None, kind
            elif kind in PHASES:
                assert [m["data"] for m in sent] == [{"type": "phase", "phase": PHASES[kind]}]
            else:
                assert sent == [], kind
            assert "Zimtstern" not in str(sent) or kind == "server-message"

    asyncio.run(run())


def test_only_the_first_text_of_an_answer_and_final_transcripts_are_reported_as_moments() -> None:
    async def run() -> None:
        processor = _Messages()
        text = rtvi.BotLLMTextMessage(data=rtvi.TextMessageData(text="Zimtstern"))
        heard = rtvi.UserTranscriptionMessageData(text="Zimtstern", user_id="", timestamp="now", final=False)
        await processor.push_transport_message(rtvi.UserTranscriptionMessage(data=heard))
        assert processor.sent() == []
        for _ in range(3):
            await processor.push_transport_message(text)
        await processor.push_transport_message(rtvi.BotLLMStartedMessage())
        await processor.push_transport_message(text)
        kinds = [m.get("data", {}).get("phase", m["type"]) for m in processor.sent()]
        assert kinds == ["llm-text", "bot-llm-started", "llm-text"]
        assert "Zimtstern" not in str(processor.sent())

    asyncio.run(run())


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        ("send-text", {"content": "Zimtstern Vorrat", "options": {"run_immediately": True}}),
        ("send-text", {"content": 7}),
        (
            "llm-function-call-result",
            {"function_name": "x", "tool_call_id": "1", "arguments": {}, "result": 1},
        ),
        ("raw-audio", {"base64Audio": "AAAA", "sampleRate": 16000, "numChannels": 1}),
        ("disconnect-bot", None),
        ("client-message", {"t": "Zimtstern", "d": {}}),
        ("made-up", {"text": "Zimtstern"}),
    ],
)
def test_a_client_cannot_put_anything_into_the_conversation(kind: str, data: Any) -> None:
    async def run() -> None:
        processor = _Messages()
        await processor._handle_message(rtvi.Message(type=kind, id="7", data=data))
        # Nothing reached the pipeline, and the answer repeats nothing of the message.
        assert not [f for f in processor.pushed if not isinstance(f, OutputTransportMessageUrgentFrame)]
        assert not any(isinstance(f, LLMMessagesAppendFrame) for f in processor.pushed)
        assert processor.sent() == [
            {"label": "rtvi-ai", "type": "error-response", "id": "7", "data": {"error": NOT_TAKEN}}
        ]

    asyncio.run(run())


def test_captions_are_made_of_turns_and_played_sentences_only() -> None:
    async def run() -> None:
        sent: list[dict[str, str]] = []

        async def send(data: dict[str, str]) -> None:
            sent.append(data)

        heard, said = HeardCaptions(send), SaidCaptions(send)
        for processor in (heard, said):
            processor.push_frame = lambda _frame, _direction=None: asyncio.sleep(0)  # type: ignore[method-assign,assignment]
        down = FrameDirection.DOWNSTREAM
        turn = {"role": "user", "content": " Wie viele Saturnringe? "}
        context = LLMContext([{"role": "system", "content": "Zimtstern"}, turn])  # type: ignore[list-item]
        # A guess at a turn that is not over, the turn itself, and the same turn passing again.
        await heard.process_frame(LLMContextFrame(context, speculation=True), down)
        assert sent == []
        await heard.process_frame(LLMContextFrame(context), down)
        await heard.process_frame(LLMContextFrame(LLMContext([turn])), down)  # type: ignore[list-item]
        assert sent == [captions.heard("Wie viele Saturnringe?")]
        # Without a turn, or with Pebbo's own sentence last, there is nothing a person said.
        own = {"role": "assistant", "content": "Zimtstern"}
        await heard.process_frame(LLMContextFrame(LLMContext([turn, own])), down)  # type: ignore[list-item]
        await heard.process_frame(LLMContextFrame(LLMContext([])), down)
        await heard.process_frame(LLMContextFrame(LLMContext([turn])), FrameDirection.UPSTREAM)  # type: ignore[list-item]
        assert len(sent) == 1
        await said.process_frame(TTSTextFrame("Sieben!", text_type="sentence"), down)
        await said.process_frame(TTSTextFrame("  ", text_type="sentence"), down)
        assert sent[1:] == [captions.says("Sieben!")]

    asyncio.run(run())


# Speech recognition and its log --------------------------------------------------------


class _Whisper:
    """Stands in for the Whisper model: it hears the private announcement from the loudspeaker."""

    def __init__(self) -> None:
        self.calls = 0

    def transcribe(self, _audio: Any, **_options: Any) -> tuple[list[Any], None]:
        self.calls += 1
        return [SimpleNamespace(text=" Zimtstern Vorrat auffüllen", no_speech_prob=0.0)], None


@pytest.mark.parametrize("asleep", [False, True], ids=["awake", "asleep"])
def test_speech_recognition_writes_no_transcript_into_any_log(
    monkeypatch: pytest.MonkeyPatch, asleep: bool
) -> None:
    model = _Whisper()
    monkeypatch.setattr(models, "whisper_model", lambda *_options: model)
    lines: list[str] = []
    sink = logger.add(lambda line: lines.append(str(line)), level="TRACE", format="{name} {message}")

    async def run() -> list[Frame]:
        stt = SharedWhisperSTTService(
            device="cpu",
            compute_type="int8",
            settings=SharedWhisperSTTService.Settings(model="stand-in", language="de", hotwords="Pebbo"),
        )
        stt.asleep = lambda: asleep
        monkeypatch.setattr(stt, "start_processing_metrics", lambda: asyncio.sleep(0))
        monkeypatch.setattr(stt, "stop_processing_metrics", lambda: asyncio.sleep(0))
        audio = np.zeros(16_000, dtype=np.int16).tobytes()
        frames = [frame async for frame in stt.run_stt(audio)]
        for frame in frames:
            # As the pipeline writes a frame it passes on, at its lowest log level.
            logger.trace(f"Pushing {frame} downstream, {frame!r}")
        return frames

    try:
        frames = asyncio.run(run())
    finally:
        logger.remove(sink)
    assert model.calls == (2 if asleep else 1)
    assert [type(frame) for frame in frames] == [HeardFrame]
    heard = frames[0]
    assert isinstance(heard, TranscriptionFrame) and "Zimtstern Vorrat auffüllen" in heard.text
    # Which transcript is that of the newest speech is said where the frame is passed on, not here.
    assert not heard.finalized
    written = "\n".join(lines)
    assert "Pushing HeardFrame" in written and ("Second look" in written) == asleep
    assert not any(mark in written for mark in PRIVATE_MARKS)


def test_an_error_frame_of_speech_synthesis_keeps_its_reduced_text() -> None:
    async def run() -> None:
        processor = _Messages()
        await processor._send_error_frame(ErrorFrame("Speech synthesis failed"))
        await processor._send_error_frame(ErrorFrame("Speech synthesis failed (Zimtstern Vorrat)"))
        await processor._send_error_frame(ErrorFrame("Speech synthesis failed: Zimtstern"))
        assert [m["data"]["error"] for m in processor.sent()] == [
            "Speech synthesis failed",
            CONVERSATION_FAILED,
            CONVERSATION_FAILED,
        ]

    asyncio.run(run())


# What caution costs ------------------------------------------------------------------


@pytest.mark.parametrize("patience", [2.0, 1.0])
def test_what_an_overlap_costs_an_ordinary_request(monkeypatch: pytest.MonkeyPatch, patience: float) -> None:
    """A simulated measurement: how often a request has to be said, and when its answer starts.

    The clock starts when speech recognition delivers the last transcript of a request. A person
    who gets no answer says the sentence again after ``patience`` seconds. That wait passes on the
    stage's clock, so a busy computer does not change how often the request is said. What the
    pipeline takes is measured. Saying it takes as long as the sentence, which the stand-ins do
    not play and the numbers leave out, so the sentences follow each other faster here than a
    person can say them.
    ``test_private_window.py`` has the exact numbers for sentences of a given length.
    Run with ``-s`` to see the numbers.
    """
    rounds = 5

    async def attempt(stage: Stage, text: str, *, over: bool) -> tuple[int, float, float, float]:
        """How often the request was said, the seconds from its last transcript to its caption and
        to Pebbo's first sound, and that sound's delay with all the waits before it."""
        stage.quiet()
        stage.answer = ANSWER
        said, waited = 0, 0.0
        while True:
            said += 1
            if over and said == 1:
                # Long enough to be interrupted also on a busy computer.
                playing = await reminded(stage, 6.0)
                await stage.start_speaking()
                assert await playing == "lost"
            else:
                await stage.start_speaking()
            await stage.stop_speaking(stage.sara.id)
            await stage.until(lambda: not stage.speaking)
            since, started = len(stage.sent), time.perf_counter()
            await stage.transcript(text)
            await stage.silence()
            shown = spoke = None
            for index, message in enumerate(stage.sent[since:], since):
                if shown is None and message.get("data", {}).get("type") == "heard":
                    shown = stage.sent_at[index] - started
                if spoke is None and message.get("type") == "bot-started-speaking":
                    spoke = stage.sent_at[index] - started
            if shown is not None and spoke is not None:
                return said, shown, spoke, waited + spoke
            assert shown is None and spoke is None and said < 12, "the request was never taken up"
            await stage.clock.advance(patience)
            waited += patience

    async def run() -> dict[str, list[tuple[int, float, float, float]]]:
        results: dict[str, list[tuple[int, float, float, float]]] = {}
        with fake_ollama(lambda _kind, _body: {}) as ollama:
            async with Stage(ollama, wake=False).running(monkeypatch) as stage:
                stage.clock.stop()
                cases = {
                    "no announcement": (ASKED, False),
                    "over an announcement, other words": (ASKED, True),
                    "over an announcement, one of its words": (WITH_ITS_WORD, True),
                }
                for name, (text, over) in cases.items():
                    results[name] = []
                    for _ in range(rounds):
                        results[name].append(await attempt(stage, text, over=over))
                        # The next round is a new moment: nothing of this one is still open.
                        await stage.clock.advance(PRIVATE_GONE_SECONDS)
                        assert not stage.spoken.private
        return results

    results = asyncio.run(run())

    def median(name: str, column: int) -> float:
        return statistics.median(run[column] for run in results[name])

    print(f"\nsaid again after {patience} s                   said  caption ms  first sound ms  in all s")
    for name in results:
        said, shown, spoke = median(name, 0), median(name, 1) * 1000, median(name, 2) * 1000
        print(f"{name:40} {said:4.0f}  {shown:10.0f}  {spoke:14.0f}  {median(name, 3):8.2f}")
    assert [run[0] for run in results["no announcement"]] == [1] * rounds
    assert [run[0] for run in results["over an announcement, other words"]] == [1] * rounds
    for name in results:
        # The caption is made when the turn goes to the model, and holds nothing up.
        assert median(name, 1) <= median(name, 2) < median("no announcement", 2) + 0.5
    with_its_word = results["over an announcement, one of its words"]
    if patience > backchannel._PRIVATE_FADES_SECONDS:
        # A patient person says it twice, and is answered one wait and one sentence later.
        assert [run[0] for run in with_its_word] == [2] * rounds
        assert patience < median("over an announcement, one of its words", 3) < patience + 1.5
    else:
        # An impatient one says it more often, but is heard as soon as the announcement's echo
        # can last no longer.
        assert [run[0] for run in with_its_word] == [1 + PRIVATE_GONE_SECONDS / patience] * rounds
        assert all(run[3] < PRIVATE_GONE_SECONDS + patience + 1.5 for run in with_its_word)


@pytest.mark.parametrize("pause", [False, True], ids=["said again at once", "said again after a pause"])
def test_a_request_for_an_action_with_a_word_of_the_announcement_costs_one_more_saying(
    play: Play, pause: bool
) -> None:
    """The table above counts until the request is shown and answered. A request Pebbo has to do
    something for takes one more saying, or a pause after which speech is a new utterance."""

    async def scene(stage: Stage) -> None:
        since = len(stage.sent)
        stage.clock.stop()
        said = await reminded(stage)
        await stage.start_speaking()
        assert await said == "lost"
        stage.does(LIGHT)
        await stage.stop_speaking(stage.sara.id)
        await stage.transcript(LIGHT_BY_ITS_WORD)
        await stage.silence()
        # It holds a word of the announcement, so it is dropped: no caption, and nothing is done.
        assert captions_of(stage, since) == [] and stage.lit() == 0 and stage.turns()[1:] == []
        await stage.clock.advance(JOIN_SECONDS + 0.01 if pause else PRIVATE_GONE_SECONDS)
        assert not stage.spoken.private
        nothing_private_so_far(stage, theirs=("Vorrat",))
        if not pause:
            # Said again, it is shown and answered. But a part of it may have gone with the first
            # saying, so Pebbo does nothing and asks for the whole sentence.
            stage.played.clear()
            await stage.say(stage.sara.id, LIGHT_BY_ITS_WORD)
            await stage.until(lambda: WORD_MISSING.say in stage.played)
            await stage.silence()
            assert captions_of(stage, since)[0] == ("heard", LIGHT_BY_ITS_WORD)
            assert stage.lit() == 0
        stage.played.clear()
        await stage.say(stage.sara.id, LIGHT_BY_ITS_WORD)
        await stage.until(lambda: stage.lit() == 1)
        await stage.silence()
        assert stage.lit() == 1 and WORD_MISSING.say not in stage.played
        heard = [text for kind, text in captions_of(stage, since) if kind == "heard"]
        assert heard == [LIGHT_BY_ITS_WORD] * (1 if pause else 2)

    play(scene)
