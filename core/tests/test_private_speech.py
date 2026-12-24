"""A private reminder in a conversation in which Pebbo answers early and still acts.

The scenes run through the pipeline as the core puts it together (see ``voice_stage``). What a
reminder may say and where it goes is tested in ``test_delivery``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import pytest
from fake_ollama import fake_ollama
from loguru import logger
from pipecat.frames.frames import Frame, OutputAudioRawFrame
from pipecat.processors.frame_processor import FrameDirection
from test_floor import Play, Scene, ask_for_light, question, teach
from test_routine_chat import YES
from voice_stage import LIGHT, Stage

from pebbo.routines.tools import SAVE_QUESTION
from pebbo.tools.mcp import DONE
from pebbo.voice import backchannel
from pebbo.voice.announce import AnnouncementEndFrame, AnnouncementStartFrame
from pebbo.voice.assistant import ActionGate, ConfirmationFrame, HeardConfirmation

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

REMINDER = "Sara, ich soll dich erinnern: Quittenmus einkochen."


@pytest.fixture(params=[True, False], ids=["wake phrase", "no wake phrase"])
def play(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Play]:
    with fake_ollama(lambda _kind, _body: {}) as ollama:

        async def run(scene: Scene) -> None:
            async with Stage(ollama, wake=request.param).running(monkeypatch) as stage:
                await scene(stage)
                assert not known(stage), "no model and no caption ever holds the reminder"

        yield lambda scene: asyncio.run(run(scene))


def known(stage: Stage) -> bool:
    """Whether the reminder reached a model, the conversation or a caption."""
    requests = str(stage.requests())
    return any(word in requests + str(stage.seen + stage.played) for word in ("Quittenmus", "einkochen"))


async def reminded(stage: Stage, seconds: float = 0.6) -> asyncio.Future[str]:
    """A reminder is being played."""
    before, usual = stage.announced, stage.sentence_seconds
    stage.sentence_seconds = seconds
    said = stage.remind(REMINDER)
    await stage.until(lambda: stage.announced > before and stage.speaking)
    stage.sentence_seconds = usual
    return said  # type: ignore[return-value]


def test_a_reminder_while_pebbo_acts_is_played_whole_and_delays_nothing_else(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        said = await reminded(stage)
        release()
        assert await said == "played"
        await stage.silence()
        assert stage.lit() == 1 and stage.played == ["Mach ich!", DONE]
        stage.quiet()
        await stage.say(stage.alex.id, "Wie spät ist es eigentlich?")
        await stage.silence()

    play(scene)


def test_a_reminder_waits_for_an_answer_and_is_asked_about_again_before_its_first_sound(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(LIGHT)
        stage.sentence_seconds = 0.8
        asked: list[bool] = []

        def allowed() -> bool:
            # Somebody walks in while the answer is played.
            asked.append(stage.speaking)
            return len(asked) == 1

        await stage.say(stage.sara.id, "Mach das Küchenlicht an")
        await stage.until(lambda: stage.speaking)
        # The interruption that began her turn has left the pipeline by then.
        await asyncio.sleep(0.2)
        assert await stage.remind(REMINDER, allowed) == "withheld"
        await stage.silence()
        assert len(asked) == 2 and stage.announced == 0
        assert stage.lit() == 1 and stage.played == ["Mach ich!", DONE]

    play(scene)


@pytest.mark.parametrize("said", ["Mhm", "Quittenmus"], ids=["short word", "echo"])
def test_a_sound_over_a_reminder_stops_only_the_reminder(play: Play, said: str) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        reminder = await reminded(stage)
        await stage.start_speaking()
        assert await reminder == "lost"
        await stage.stop_speaking(stage.sara.id)
        release()
        await stage.transcript(said)
        await stage.until(lambda: DONE in stage.played)
        await stage.silence()
        assert stage.lit() == 1 and stage.played == ["Mach ich!", DONE]

    play(scene)


def test_a_stop_over_a_reminder_still_stops_the_action(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        reminder = await reminded(stage)
        await stage.start_speaking()
        await stage.stop_speaking(stage.sara.id)
        release()
        await stage.transcript("Stopp")
        assert await reminder == "lost"
        await stage.silence()
        assert stage.lit() == 0 and stage.played == ["Mach ich!"]

    play(scene)


def test_a_question_behind_a_stopped_reminder_is_asked_and_can_be_answered(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        reminder = await reminded(stage, 1.5)
        release()
        await stage.until(lambda: stage.routines() == ["draft"])
        await asyncio.sleep(0.3)
        assert not question(stage), "it waits behind the reminder"
        # Someone speaks at another Pebbo.
        stage.hush()
        assert await reminder == "lost"
        await stage.until(lambda: question(stage) and not stage.speaking)
        await stage.silence()
        stage.does(YES)
        await stage.say(stage.sara.id, "Ja")
        await stage.silence()
        assert stage.routines() == ["active"]

    play(scene)


def test_a_yes_after_a_reminder_does_not_answer_the_question_before_it(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        release()
        await stage.silence()
        assert question(stage)
        assert await (await reminded(stage)) == "played"
        await stage.silence()
        stage.does(YES)
        await stage.say(stage.sara.id, "Ja")
        await stage.silence()
        assert stage.routines() == ["draft"] and str(stage.played).count(SAVE_QUESTION) == 2
        await stage.say(stage.sara.id, "Ja")
        await stage.silence()
        assert stage.routines() == ["active"]

    play(scene)


@pytest.mark.parametrize("echo", ["Quittenmus einkochen", "Quittenmus.", "Erinnern Quittenmus einkochen, ja"])
@pytest.mark.parametrize("remembered", [8.0, 0.0], ids=["", "long reminder"])
def test_the_echo_of_a_reminder_never_becomes_a_turn(
    play: Play, monkeypatch: pytest.MonkeyPatch, echo: str, remembered: float
) -> None:
    async def scene(stage: Stage) -> None:
        before = len(stage.turns())
        # What Pebbo said is remembered for a while. A reminder can be longer than that.
        stage.memory_seconds(remembered)
        reminder = await reminded(stage)
        await stage.start_speaking()
        assert await reminder == "lost"
        await stage.stop_speaking(9)
        await stage.until(lambda: not stage.speaking)
        await asyncio.sleep(0.4)
        await stage.transcript(echo)
        await stage.silence()
        assert len(stage.turns()) == before
        # The same words count again once the reminder is over.
        stage.does(LIGHT)
        await stage.say(stage.sara.id, "Soll ich dich erinnern?")
        await stage.until(lambda: stage.lit() == 1)
        await stage.silence()
        assert stage.turns()[before:] == ["Soll ich dich erinnern?"]

    play(scene)


def test_what_someone_else_says_over_a_reminder_is_their_own_turn(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        before = len(stage.turns())
        stage.answer = "Es ist drei Uhr."
        reminder = await reminded(stage)
        await stage.say(stage.alex.id, "Wie spät ist es eigentlich?")
        assert await reminder == "lost"
        await stage.until(lambda: "Es ist drei Uhr." in stage.played)
        await stage.silence()
        assert stage.turns()[before:] == ["Wie spät ist es eigentlich?"]

    play(scene)


def test_a_reminder_the_voice_cannot_say_leaves_no_text_and_no_silence_behind(play: Play) -> None:
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="TRACE", format="{message}")

    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        stage.broken.add("Quittenmus")
        assert await stage.remind(REMINDER) == "lost"
        release()
        await stage.silence()
        assert stage.lit() == 1 and stage.played == ["Mach ich!", DONE] and stage.announced == 0

    try:
        play(scene)
    finally:
        logger.remove(sink)
    written = "\n".join(lines)
    assert "Speech synthesis failed" in written
    assert "Quittenmus" not in written and "einkochen" not in written


def test_a_reminder_is_not_the_sound_of_a_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scene() -> None:
        gate = ActionGate()
        turn = gate.begin()
        heard: list[int] = []
        monkeypatch.setattr(gate, "heard", heard.append)
        after = HeardConfirmation(gate)

        async def passes(*frames: Frame) -> None:
            for frame in frames:
                await after.process_frame(frame, FrameDirection.DOWNSTREAM)

        async def push(_frame: Frame, _direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
            return None

        monkeypatch.setattr(after, "push_frame", push)
        audio = OutputAudioRawFrame(b"\0\0" * 160, 16_000, 1)
        reminder = AnnouncementStartFrame(1), audio, AnnouncementEndFrame(1)
        # Speech synthesis made nothing of the confirmation.
        await passes(ConfirmationFrame(turn), *reminder, ConfirmationFrame(turn, ends=True))
        assert heard == []
        await passes(ConfirmationFrame(turn), *reminder, audio, ConfirmationFrame(turn, ends=True))
        assert heard == [turn]

    asyncio.run(scene())


def test_words_of_a_reminder_count_again_once_it_was_played() -> None:
    memory = backchannel.SpokenTextMemory()
    memory.add_private(REMINDER)
    assert memory.echoes_private("Quittenmus") and memory.echoes_private("Das Quittenmus einkochen, erinnern")
    assert not memory.echoes_private("Ja") and not memory.echoes_private("Stopp")
    assert not memory.echoes_private("Koch morgen bitte noch Quittenmus")
    memory.spoke_to_the_end()
    assert memory.private, "that was the end of the answer before it"
    memory._private_since -= 2
    memory.spoke_to_the_end()
    assert not memory.private and not memory.echoes_private("Quittenmus")
