"""A private reminder in a conversation in which Pebbo answers early and still acts.

The scenes run through the pipeline as the core puts it together (see ``voice_stage``). What a
reminder may say and where it goes is tested in ``test_delivery``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from typing import Any

import pytest
from fake_ollama import Call, Kind, fake_ollama
from loguru import logger
from pipecat.frames.frames import Frame, OutputAudioRawFrame, TranscriptionFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from test_floor import Play, Scene, ask_for_light, question, teach
from test_routine_chat import YES
from voice_stage import LIGHT, Stage

from pebbo.routines.tools import SAVE_QUESTION
from pebbo.tools.mcp import DONE, FAILED
from pebbo.voice import announce, assistant, backchannel
from pebbo.voice.announce import (
    AnnouncementEndFrame,
    AnnouncementHold,
    AnnouncementStartFrame,
    AnnouncementStopFrame,
)
from pebbo.voice.assistant import (
    LEFT_UNDONE,
    NOT_DONE,
    PARTLY_UNDONE,
    WORD_MISSING,
    ActionGate,
    ConfirmationFrame,
    HeardConfirmation,
    PersonalContext,
)
from pebbo.voice.backchannel import Overheard, SpokenTextMemory
from pebbo.voice.turn_end import TranscriptTurnStopStrategy

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

REMINDER = "Sara, ich soll dich erinnern: Quittenmus einkochen."
# A reminder that holds a stop word itself.
WITH_STOP = "Sara, ich soll dich erinnern: Stopp die Quittenmus Maschine."


@pytest.fixture(params=[True, False], ids=["wake phrase", "no wake phrase"])
def play(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Play]:
    with fake_ollama(lambda _kind, _body: {}) as ollama:
        lines: list[str] = []
        own_lines = logger.add(
            lambda line: lines.append(str(line)),
            level="TRACE",
            filter=lambda record: str(record["name"]).startswith("pebbo"),
        )

        async def run(scene: Scene) -> None:
            async with Stage(ollama, wake=request.param).running(monkeypatch) as stage:
                await scene(stage)
                assert not known(stage), "no model and no caption ever holds the reminder"
            assert lines and "Quittenmus" not in str(lines)

        yield lambda scene: asyncio.run(run(scene))
        logger.remove(own_lines)


def known(stage: Stage) -> bool:
    """Whether the reminder reached a model, the conversation, a caption or the PC app."""
    told = str(stage.requests()) + str(stage.seen + stage.played) + str(stage.sent)
    return any(word in told for word in ("Quittenmus", "einkochen"))


async def reminded(stage: Stage, seconds: float = 0.6, text: str = REMINDER) -> asyncio.Future[str]:
    """A reminder is being played."""
    before, usual = stage.announced, stage.sentence_seconds
    stage.sentence_seconds = seconds
    said = stage.remind(text)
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


def test_das_after_a_reminder_is_asked_about(play: Play) -> None:
    """It may mean the reminder, which no model knows of, and not the fact stored before it."""
    fact, forget = "Mag Kaffee", ("forget", {"what": "das"})

    def facts(stage: Stage) -> list[str]:
        return [memory.text for memory in stage.store.facts(stage.sara.id)]

    async def scene(stage: Stage) -> None:
        stage.does(("remember", {"text": fact, "explicit": False}))
        await stage.say(stage.sara.id, "Hey Pebbo, ich mag Kaffee.")
        await stage.silence()
        assert facts(stage) == [fact]
        assert await (await reminded(stage)) == "played"
        await stage.silence()
        stage.does(forget)
        await stage.say(stage.sara.id, "Vergiss das")
        await stage.silence()
        assert facts(stage) == [fact] and stage.played[-1] == f"Soll ich «{fact}» vergessen?"
        stage.does(forget)
        await stage.say(stage.sara.id, "Ja, vergiss den Eintrag")
        await stage.silence()
        assert facts(stage) == [] and stage.played[-1] == f"Okay, vergessen: {fact}."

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


class HeldStop:
    """The stop of an announcement is under way to one part of the pipeline until the test lets it in."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, before: type[FrameProcessor] = ActionGate) -> None:
        self.passes, self.waits = asyncio.Event(), asyncio.Event()
        queue = before.queue_frame

        async def on_its_way(
            part: FrameProcessor,
            frame: Frame,
            direction: FrameDirection = FrameDirection.DOWNSTREAM,
            callback: Any = None,
        ) -> None:
            if isinstance(frame, AnnouncementStopFrame):
                self.waits.set()
                # Whoever passes it on does not wait, so speech can meet it on the way.
                self._under_way = asyncio.create_task(arrives(part, frame, direction))
            else:
                await queue(part, frame, direction, callback)

        async def arrives(part: FrameProcessor, frame: Frame, direction: FrameDirection) -> None:
            await self.passes.wait()
            await queue(part, frame, direction)

        monkeypatch.setattr(before, "queue_frame", on_its_way)


async def light_that_fails(stage: Stage) -> Callable[[], None]:
    release = await ask_for_light(stage)
    stage.home.targets = lambda arguments: []  # type: ignore[method-assign]
    return release


async def undecided(stage: Stage) -> Callable[[], None]:
    """The model's decision is of no use, so nothing is done although Pebbo promised it."""
    stage.does(LIGHT)
    think = stage._ollama.brain

    def fails(kind: Kind, body: dict[str, Any]) -> dict[str, Any]:
        reply = think(kind, body)
        assert kind != "decide", "the model breaks down"
        return reply

    stage._ollama.brain = fails
    release = stage.hold("decide")
    await stage.say(stage.sara.id, "Mach das Küchenlicht an")
    await stage.while_thinking("decide")
    await stage.until(lambda: "Mach ich!" in stage.played and not stage.speaking)
    return release.set


async def went_on(stage: Stage, *calls: Call) -> Callable[[], None]:
    """Sara went on speaking before the light was switched on, and Pebbo still thinks about that."""
    stage.does(*calls, LIGHT)
    consent = stage.hold("consent")
    await stage.say(stage.sara.id, "Mach das bitte, und mach das Küchenlicht an")
    await stage.while_thinking("consent")
    await stage.until(lambda: "Mach ich!" in stage.played and not stage.speaking)
    stage.quiet()
    release = stage.hold("decide")
    await stage.say(stage.sara.id, "Wie wird morgen eigentlich das Wetter?")
    await stage.while_thinking("decide")
    await stage.until(lambda: stage.played.count("Mach ich!") == 2 and not stage.speaking)
    consent.set()
    await stage.handled()
    return release.set


async def left_undone(stage: Stage) -> Callable[[], None]:
    return await went_on(stage)


async def partly_undone(stage: Stage) -> Callable[[], None]:
    return await went_on(stage, ("start_timer", {"minutes": 5}))


BEFORE, MEANWHILE, BETWEEN, AFTER = "before", "before, synthesised meanwhile", "between", "after"


@pytest.mark.parametrize("handed_over", [BEFORE, MEANWHILE, BETWEEN, AFTER])
@pytest.mark.parametrize(
    ("asks", "says", "lit"),
    [
        (ask_for_light, DONE, 1),
        (light_that_fails, FAILED, 0),
        (undecided, NOT_DONE, 0),
        (left_undone, LEFT_UNDONE, 0),
        (partly_undone, PARTLY_UNDONE, 0),
    ],
    ids=["done", "failed", "undecided", "left undone", "partly undone"],
)
def test_what_pebbo_did_is_said_once_whenever_a_reminder_is_stopped(
    play: Play,
    monkeypatch: pytest.MonkeyPatch,
    asks: Callable[[Stage], Awaitable[Callable[[], None]]],
    says: str,
    lit: int,
    handed_over: str,
) -> None:
    """Pebbo hands over what it says before the stop, while the stop is on its way or after it."""

    async def scene(stage: Stage) -> None:
        monkeypatch.setattr(assistant, "_DECISION_TIMEOUT_SECONDS", 60.0)
        release = await asks(stage)
        stage.clock.stop()  # From here on only the order of events decides.
        voice = type(stage.voice)
        stop = HeldStop(monkeypatch, voice if handed_over == MEANWHILE else ActionGate)
        # Neither the reminder nor what is said about the request ends before the test lets it.
        synthesised, resume = asyncio.Event(), asyncio.Event()
        stage.slow[says] = synthesised
        write = stage._output.write_audio_frame

        async def play_part(frame: OutputAudioRawFrame) -> bool:
            if any(frame.audio):
                await resume.wait()
            return await write(frame)

        monkeypatch.setattr(stage._output, "write_audio_frame", play_part)
        reminder = stage.remind(REMINDER)
        await stage.until(lambda: stage.playing)
        if handed_over in (BEFORE, MEANWHILE):
            release()
            await stage.until(lambda: says in stage.started)
        stage.hush()  # Someone speaks at another Pebbo.
        assert await reminder == "lost"
        await asyncio.wait_for(stop.waits.wait(), 8)
        if handed_over == MEANWHILE:
            synthesised.set()
            await stage.until(lambda: says in stage.finished_speech)
            await stage.settle()
        elif handed_over == BETWEEN:
            release()
            await stage.until(lambda: stage.gate.owes)
            await stage.settle()
        stop.passes.set()
        if handed_over == AFTER:
            await stage.settle()
            release()
        resume.set()
        synthesised.set()
        await stage.until(lambda: says in stage.played)
        await stage.silence()
        assert stage.played.count(says) == 1 and stage.played[-1] == says
        assert stage.lit() == lit and len(stage.home.switched) == lit

    play(scene)


NEWS = "Die Waschmaschine ist fertig."
DURING = "while the reminder is played"


def tell(stage: Stage, text: str = NEWS) -> asyncio.Future[bool]:
    """A routine tells everyone something. The result is whether it takes it for spoken."""
    assert stage.speak is not None
    return asyncio.ensure_future(stage.speak(text))


@pytest.mark.parametrize("handed_over", [DURING, MEANWHILE, BETWEEN])
@pytest.mark.parametrize("acts", [False, True], ids=["alone", "with a confirmation"])
@pytest.mark.parametrize("twice", [False, True], ids=["one stop", "two stops"])
def test_what_everyone_is_told_is_heard_once_when_a_reminder_before_it_is_stopped(
    play: Play, monkeypatch: pytest.MonkeyPatch, twice: bool, acts: bool, handed_over: str
) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage) if acts else None
        said = list(stage.played)
        stage.clock.stop()  # From here on only the order of events decides.
        stop = HeldStop(monkeypatch, type(stage.voice) if handed_over == MEANWHILE else ActionGate)
        synthesised, resume = asyncio.Event(), asyncio.Event()
        stage.slow[NEWS] = synthesised
        write = stage._output.write_audio_frame

        async def play_part(frame: OutputAudioRawFrame) -> bool:
            if any(frame.audio):
                await resume.wait()
            return await write(frame)

        monkeypatch.setattr(stage._output, "write_audio_frame", play_part)
        reminder = stage.remind(REMINDER)
        await stage.until(lambda: stage.playing)
        if release is not None:
            stage.slow[DONE] = asyncio.Event()
            stage.slow[DONE].set()
            release()
            await stage.until(lambda: DONE in stage.finished_speech)
        more = "Der Trockner auch."
        if handed_over != BETWEEN:
            told = [tell(stage), tell(stage, more)]
            await stage.settle()
        stage.hush()  # Someone speaks at another Pebbo.
        if twice:
            assert stage.gate._announcements.cutter is not None
            stage.gate._announcements.cutter()
        assert await reminder == "lost"
        await asyncio.wait_for(stop.waits.wait(), 8)
        if handed_over == BETWEEN:
            told = [tell(stage), tell(stage, more)]
            await stage.settle()
        elif handed_over == MEANWHILE:
            synthesised.set()
            await stage.settle()
        stop.passes.set()
        resume.set()
        synthesised.set()
        assert await asyncio.wait_for(asyncio.gather(*told), 15) == [True, True]
        await stage.until(lambda: not acts or DONE in stage.played)
        await stage.silence()
        assert [text for text in stage.played if text in (NEWS, more)] == [NEWS, more]
        assert sorted(stage.played) == sorted([*said, NEWS, more, *([DONE] if acts else [])])
        assert stage.announced == 1, "the stopped reminder stays stopped"

    play(scene)


@pytest.mark.parametrize("why", ["Stopp", "the stop of a reminder", "no sound", "an error", "hang up"])
def test_what_nobody_heard_to_its_end_is_not_taken_for_spoken(play: Play, why: str) -> None:
    """Once some of it was heard it is not repeated either."""

    async def scene(stage: Stage) -> None:
        played = len(stage.played)
        if why in ("no sound", "an error"):
            (stage.silent if why == "no sound" else stage.broken).add(NEWS)
            assert not await asyncio.wait_for(tell(stage), 10)
            return
        stage.sentence_seconds = 5.0
        more = "Der Trockner auch."
        told = tell(stage)
        await stage.until(lambda: stage.playing)
        stage.sentence_seconds = 0.1
        next_one = tell(stage, more)
        if why == "hang up":
            assert stage.conversing is not None
            stage.conversing.cancel()
            assert not any(await asyncio.wait_for(asyncio.gather(told, next_one), 10))
            assert not await tell(stage)
            return
        if why == "Stopp":
            await stage.say(stage.sara.id, "Stopp")
        else:
            cut = stage.gate._announcements.cutter
            assert cut is not None
            cut()
        assert not await asyncio.wait_for(told, 10)
        heard = await asyncio.wait_for(next_one, 10)
        await stage.silence()
        assert stage.played[played:].count(NEWS) <= 1
        assert stage.played[played:].count(more) == heard
        assert heard or why == "Stopp"
        assert stage.gate._announcements._waiting == {}

    play(scene)


@pytest.mark.parametrize("fails", ["a refused rest", "a synthesis that never ends", "an error"])
def test_only_what_the_output_took_whole_was_spoken(
    play: Play, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    """And what goes wrong with one announcement says nothing about the next one."""

    async def scene(stage: Stage) -> None:
        stage.sentence_seconds = 1.0
        write, pieces = stage._output.write_audio_frame, 0

        async def takes_the_beginning(frame: OutputAudioRawFrame) -> bool:
            nonlocal pieces
            pieces += any(frame.audio)
            return await write(frame) and (pieces < 3 or fails != "a refused rest")

        monkeypatch.setattr(stage._output, "write_audio_frame", takes_the_beginning)
        more = "Der Trockner auch."
        if fails == "a synthesis that never ends":
            monkeypatch.setattr(announce, "TOLD_WITHIN_SECONDS", 1.0)
            synthesise = stage.voice.run_tts

            async def breaks_off(text: str, context_id: str) -> AsyncGenerator[Frame | None, None]:
                async for frame in synthesise(text, context_id):
                    yield frame
                await asyncio.Event().wait()

            monkeypatch.setattr(stage.voice, "run_tts", breaks_off)
        elif fails == "an error":
            stage.broken.add(NEWS)
        told = tell(stage), tell(stage, more)
        first, second = await asyncio.wait_for(asyncio.gather(*told), 15)
        assert (first, second) == (False, fails == "an error")
        if fails != "a refused rest":
            assert NEWS not in stage.played and (pieces > 0) == second

    play(scene)


def held_output(stage: Stage, monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, asyncio.Event]:
    """The output stops at the first sound, which sets the first event, until the second is set."""
    write, begun, resume = stage._output.write_audio_frame, asyncio.Event(), asyncio.Event()

    async def waits(frame: OutputAudioRawFrame) -> bool:
        if any(frame.audio):
            begun.set()
            await resume.wait()
        return await write(frame)

    monkeypatch.setattr(stage._output, "write_audio_frame", waits)
    return begun, resume


@pytest.mark.parametrize("begins", [True, False])
def test_what_everyone_is_told_begins_within_a_minute_or_never(
    play: Play, monkeypatch: pytest.MonkeyPatch, begins: bool
) -> None:
    async def scene(stage: Stage) -> None:
        begun, resume = held_output(stage, monkeypatch)
        synthesised = stage.slow[NEWS] = asyncio.Event()
        stage.clock.stop()
        told = tell(stage)
        await stage.until(lambda: NEWS in stage.started)
        await stage.clock.advance(59)
        if begins:
            synthesised.set()
            await asyncio.wait_for(begun.wait(), 10)
        await stage.clock.advance(2)
        assert told.done() is not begins
        synthesised.set()
        resume.set()
        assert await asyncio.wait_for(told, 10) is begins
        await stage.until(lambda: NEWS in stage.finished_speech)
        await stage.silence()
        assert stage.played.count(NEWS) == begins

    play(scene)


@pytest.mark.parametrize("stops", ["the body", "someone at another Pebbo"])
def test_what_everyone_is_told_is_not_heard_once_the_body_stopped_playing(
    play: Play, monkeypatch: pytest.MonkeyPatch, stops: str
) -> None:
    """The next one is still said. Speech elsewhere stops only what is private."""

    async def scene(stage: Stage) -> None:
        begun, resume = held_output(stage, monkeypatch)
        more = "Der Trockner auch."
        told = tell(stage), tell(stage, more)
        await asyncio.wait_for(begun.wait(), 10)
        (stage.abort if stops == "the body" else stage.hush)()
        await stage.settle()
        resume.set()
        first, second = await asyncio.wait_for(asyncio.gather(*told), 15)
        assert (first, second) == (stops != "the body", True)
        await stage.silence()
        assert stage.played[-2:] == [NEWS, more] if first else stage.played[-1:] == [more]
        assert stage.played.count(NEWS) == first

    play(scene)


def test_a_stop_while_the_next_reminder_is_synthesised_swallows_nothing_after_it(
    play: Play, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its end mark is lost with the rest of its audio."""

    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        stop = HeldStop(monkeypatch, type(stage.voice))
        reminder = await reminded(stage)
        stage.hush()  # Someone speaks at another Pebbo.
        assert await reminder == "lost"
        await asyncio.wait_for(stop.waits.wait(), 8)
        # The stop has passed the output, but not speech synthesis yet.
        later = "Sara, ich soll dich erinnern: Quittenmus abfüllen."
        stage.slow[later] = asyncio.Event()
        collects = asyncio.Event()
        collect = AnnouncementHold.process_frame

        async def notes(part: AnnouncementHold, frame: Frame, direction: FrameDirection) -> None:
            await collect(part, frame, direction)
            if part._collecting and part._frames:
                collects.set()

        monkeypatch.setattr(AnnouncementHold, "process_frame", notes)
        next_one = stage.remind(later)
        await asyncio.wait_for(collects.wait(), 8)
        stop.passes.set()
        assert await asyncio.wait_for(next_one, 8) == "withheld"
        await stage.handled(5)
        release()
        await stage.until(lambda: DONE in stage.played)
        await stage.silence()
        assert stage.played.count(DONE) == 1 and stage.announced == 1

    play(scene)


def test_what_the_output_has_begun_with_is_never_said_twice(
    play: Play, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stop of a reminder comes while the output still hands over the first piece."""

    async def scene(stage: Stage) -> None:
        write, resume, begun = stage._output.write_audio_frame, asyncio.Event(), 0

        async def waits(frame: OutputAudioRawFrame) -> bool:
            nonlocal begun
            if any(frame.audio):
                begun += 1
                await resume.wait()
            return await write(frame)

        monkeypatch.setattr(stage._output, "write_audio_frame", waits)
        told = tell(stage)
        await stage.until(lambda: begun == 1)
        assert stage.gate._announcements.cutter is not None
        stage.gate._announcements.cutter()
        await stage.settle()
        resume.set()
        assert not await asyncio.wait_for(told, 10)
        await stage.silence()
        assert begun == 1

    play(scene)


@pytest.mark.parametrize("handed_over", [BEFORE, BETWEEN, AFTER])
def test_nothing_is_said_about_an_action_that_was_stopped_over_a_reminder(
    play: Play, monkeypatch: pytest.MonkeyPatch, handed_over: str
) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        stop = HeldStop(monkeypatch)
        if handed_over == AFTER:
            stop.passes.set()
        await reminded(stage)
        await stage.start_speaking()
        await stage.stop_speaking(stage.sara.id)
        await asyncio.wait_for(stop.waits.wait(), 8)
        if handed_over == BEFORE:
            release()
        await stage.transcript("Stopp")
        if handed_over != BEFORE:
            release()
        await stage.settle()
        stop.passes.set()
        await stage.silence()
        assert stage.lit() == 0 and stage.played == ["Mach ich!"]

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


async def spoken_over(stage: Stage, reminder: str, *, late: bool) -> None:
    """Someone spoke while the reminder played. ``late``: long over when the transcript comes."""
    said = await reminded(stage, text=reminder)
    await stage.start_speaking()
    assert await said == "lost"
    await stage.stop_speaking(stage.sara.id)
    await stage.until(lambda: not stage.speaking)
    if late:
        await asyncio.sleep(0.8)


@pytest.mark.parametrize("late", [False, True], ids=["", "late transcript"])
@pytest.mark.parametrize(
    ("reminder", "said"),
    [
        (REMINDER, "Quittenmus einkochen, nein"),
        (REMINDER, "Quittenmus einkochen, warte"),
        (REMINDER, "Moment, Quittenmus"),
        (REMINDER, "Quittenmus einkochen, nicht"),
        (REMINDER, "Ich soll dich erinnern Quittenmus einkochen stopp lass das Licht bitte aus"),
        (WITH_STOP, "Stopp"),
        (WITH_STOP, "Stopp die Quittenmus Maschine, nein"),
    ],
)
def test_a_stop_mixed_with_the_echo_of_a_reminder_stops_the_action(
    play: Play, reminder: str, said: str, late: bool
) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        before = len(stage.turns())
        await spoken_over(stage, reminder, late=late)
        await stage.transcript(said)
        release()
        await stage.silence()
        assert stage.lit() == 0 and stage.played == ["Mach ich!"]
        assert len(stage.turns()) == before

    play(scene)


@pytest.mark.parametrize("late", [False, True], ids=["", "late transcript"])
@pytest.mark.parametrize(
    "echo", ["Stopp die Quittenmus Maschine", "Ich soll dich erinnern: Stopp die Quittenmus Maschine."]
)
def test_the_stop_word_of_a_reminder_stops_nothing(play: Play, echo: str, late: bool) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        await spoken_over(stage, WITH_STOP, late=late)
        await stage.transcript(echo)
        release()
        await stage.until(lambda: DONE in stage.played)
        await stage.silence()
        assert stage.lit() == 1 and stage.played == ["Mach ich!", DONE]
        # The conversation goes on without the wake phrase.
        stage.does(LIGHT)
        await stage.say(stage.sara.id, "Mach das Küchenlicht an")
        await stage.until(lambda: stage.lit() == 2)
        await stage.silence()

    play(scene)


def test_an_echo_with_other_words_does_nothing_and_neither_does_the_next_request(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        before = len(stage.turns())
        await spoken_over(stage, REMINDER, late=False)
        await stage.transcript("Quittenmus einkochen und morgen das Radio")
        release()
        await stage.silence()
        assert stage.lit() == 0 and len(stage.turns()) == before
        stage.does(LIGHT)
        await stage.say(stage.sara.id, "Mach das Küchenlicht an")
        await stage.until(lambda: any(WORD_MISSING.say in text for text in stage.played))
        await stage.silence()
        assert stage.lit() == 0
        await stage.say(stage.sara.id, "Mach das Küchenlicht an")
        await stage.until(lambda: stage.lit() == 1)
        await stage.silence()

    play(scene)


@pytest.mark.parametrize("said", ["Ja, Quittenmus einkochen", "Ja, Quittenmus einkochen und Zwetschgen"])
def test_a_yes_in_the_echo_of_a_reminder_is_no_consent(play: Play, said: str) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        release()
        await stage.silence()
        assert question(stage)
        stage.does(YES)
        await spoken_over(stage, REMINDER, late=False)
        await stage.transcript(said)
        await stage.silence()
        assert stage.routines() == ["draft"]

    play(scene)


def pending_save(stage: Stage, *, direct: bool, unspoken: bool = False) -> None:
    talk = stage.state.routines
    pending = talk.question
    assert pending is not None and pending.kind == "save" and pending.person_id == stage.sara.id
    assert pending.direct is direct and talk.unspoken is (pending if unspoken else None)


async def answer_once(stage: Stage, *, ask_again: bool = False) -> None:
    """One yes reaches the agent once. It either saves one draft or repeats the question."""
    assert stage.routines() == ["draft"] and question(stage)
    pending_save(stage, direct=not ask_again)
    before, questions = len(stage.turns()), str(stage.played).count(SAVE_QUESTION)
    stage.does(YES)
    await stage.say(stage.sara.id, "Ja")
    await stage.silence()
    assert stage.turns()[before:] == ["Ja"]
    assert str(stage.played).count(SAVE_QUESTION) == questions + int(ask_again)
    assert stage.routines() == (["draft"] if ask_again else ["active"])
    if ask_again:
        pending_save(stage, direct=True)
    else:
        assert stage.state.routines.question is None
    assert stage.lit() == 0


@pytest.mark.parametrize("end", ["played", "lost"])
def test_words_understood_after_a_reminder_do_not_reopen_the_question_before_it(play: Play, end: str) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        stage.sentence_seconds = 0.6
        release()
        await stage.until(lambda: stage.speaking)
        await stage.start_speaking()
        await stage.stop_speaking(stage.sara.id)
        await stage.until(lambda: question(stage) and not stage.speaking)
        stage.sentence_seconds = 0.12
        reminder = await reminded(stage)
        if end == "lost":
            stage.hush()
        assert await reminder == end
        await stage.handled()
        await stage.transcript("Ja, genau, okay")
        await stage.silence()
        assert str(stage.played).count(SAVE_QUESTION) == 1, "it was played, so it is not said again"
        await answer_once(stage, ask_again=True)
        await answer_once(stage)

    play(scene)


def test_a_question_heard_after_a_reminder_can_be_answered(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        reminder = await reminded(stage, 1.0)
        release()
        assert await reminder == "played"
        await stage.until(lambda: question(stage) and not stage.speaking)
        await stage.silence()
        await answer_once(stage)

    play(scene)


def test_a_question_that_waited_behind_a_reminder_can_be_answered(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        # The question is ready while speech synthesis still works on the reminder before it.
        said, asked = asyncio.Event(), asyncio.Event()
        stage.slow = {"Quittenmus": said, SAVE_QUESTION: asked}
        reminder = stage.remind(REMINDER)
        await stage.until(lambda: "Quittenmus" in stage.started)
        release()
        await stage.until(lambda: SAVE_QUESTION in stage.queued)
        assert stage.announced == 0 and SAVE_QUESTION not in stage.started
        pending_save(stage, direct=False, unspoken=True)
        said.set()
        assert await reminder == "played" and not question(stage)
        await stage.until(lambda: SAVE_QUESTION in stage.started)
        pending_save(stage, direct=False, unspoken=True)
        asked.set()
        await stage.until(lambda: question(stage) and not stage.speaking)
        await stage.silence()
        await answer_once(stage)

    play(scene)


def test_a_cough_over_a_reminder_does_not_make_later_words_its_echo(
    play: Play, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scene(stage: Stage) -> None:
        before = len(stage.turns())
        await spoken_over(stage, REMINDER, late=False)
        # No transcript ever comes. Later speech is a new utterance, once the reminder has faded.
        monkeypatch.setattr(backchannel, "JOIN_SECONDS", 0.6)
        await stage.faded()
        await stage.say(stage.sara.id, "Soll ich dich erinnern?")
        await stage.silence()
        assert stage.turns()[before:] == ["Soll ich dich erinnern?"]
        assert not stage.spoken._private, "nothing can be its echo any more"

    play(scene)


def test_a_question_behind_a_stopped_reminder_is_asked_and_can_be_answered(
    play: Play, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        # Hold the loudspeaker mid-reminder however long it takes to prepare the question.
        paused, resume = asyncio.Event(), asyncio.Event()
        write = stage._output.write_audio_frame
        began = False

        async def play_part(frame: OutputAudioRawFrame) -> bool:
            nonlocal began
            if any(frame.audio):
                if began:
                    paused.set()
                    await resume.wait()
                began = True
            return await write(frame)

        monkeypatch.setattr(stage._output, "write_audio_frame", play_part)
        stage.slow[SAVE_QUESTION] = resume
        reminder = stage.remind(REMINDER)
        try:
            await stage.until(lambda: paused.is_set() and stage.announced == 1 and stage.speaking)
            release()
            await stage.until(lambda: SAVE_QUESTION in stage.queued)
            pending_save(stage, direct=False, unspoken=True)
            assert not question(stage) and not reminder.done()
            stage.hush()  # Someone speaks at another Pebbo.
        finally:
            resume.set()
        assert await reminder == "lost"
        await stage.until(lambda: question(stage) and not stage.speaking)
        await stage.silence()
        await answer_once(stage)

    play(scene)


def test_a_yes_after_a_reminder_does_not_answer_the_question_before_it(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await teach(stage)
        release()
        await stage.silence()
        assert question(stage)
        assert await (await reminded(stage)) == "played"
        await stage.silence()
        assert str(stage.played).count(SAVE_QUESTION) == 1
        await answer_once(stage, ask_again=True)
        await answer_once(stage)

    play(scene)


@pytest.mark.parametrize("echo", ["Quittenmus einkochen", "Quittenmus.", "Erinnern Quittenmus einkochen, ja"])
@pytest.mark.parametrize("remembered", [8.0, 0.0], ids=["", "long reminder"])
def test_the_echo_of_a_reminder_never_becomes_a_turn(play: Play, echo: str, remembered: float) -> None:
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
        # The same words count again once the reminder is over and its echo has faded.
        await stage.faded()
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


class LateStops:
    """On a busy computer the stop of an announcement is still on its way back when the words are
    already being sorted."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.stops: list[tuple[PersonalContext, Frame, FrameDirection]] = []
        self._monkeypatch = monkeypatch
        self._queue = queue = PersonalContext.queue_frame

        async def on_its_way(
            context: PersonalContext,
            frame: Frame,
            direction: FrameDirection = FrameDirection.DOWNSTREAM,
            callback: Any = None,
        ) -> None:
            if isinstance(frame, AnnouncementStopFrame):
                self.stops.append((context, frame, direction))
            else:
                await queue(context, frame, direction, callback)

        monkeypatch.setattr(PersonalContext, "queue_frame", on_its_way)

    def meet_the_words(self) -> None:
        """The stops arrive while the next words are handled."""
        handle = TranscriptTurnStopStrategy._handle_transcription

        async def meets(strategy: TranscriptTurnStopStrategy, frame: TranscriptionFrame) -> None:
            stops, self.stops = self.stops, []
            for context, stop, direction in stops:
                await self._queue(context, stop, direction)
                await asyncio.sleep(0.1)
            await handle(strategy, frame)

        self._monkeypatch.setattr(TranscriptTurnStopStrategy, "_handle_transcription", meets)


@pytest.mark.parametrize(
    "said", ["Wie spät ist es eigentlich?", "Quittenmus einkochen"], ids=["turn", "echo"]
)
def test_a_late_stop_of_a_reminder_loses_nothing_that_was_said(
    play: Play, monkeypatch: pytest.MonkeyPatch, said: str
) -> None:
    late = LateStops(monkeypatch)

    async def scene(stage: Stage) -> None:
        before = len(stage.turns())
        await spoken_over(stage, REMINDER, late=False)
        await stage.until(lambda: len(late.stops) == 1)
        late.meet_the_words()
        await stage.transcript(said)
        await stage.silence()
        assert late.stops == []
        assert stage.turns()[before:] == ([] if "Quittenmus" in said else [said])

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


@pytest.mark.parametrize(
    ("reminder", "said", "expected"),
    [
        (REMINDER, "Quittenmus", Overheard.ECHO),
        (REMINDER, "Das Quittenmus einkochen, erinnern, ja", Overheard.ECHO),
        (REMINDER, "Ich soll dich", Overheard.ECHO),
        (REMINDER, "Ja", None),
        (REMINDER, "Stopp", None),
        (REMINDER, "Warte mal", None),
        (REMINDER, "Wait", None),
        (REMINDER, "Sara, wie spät ist es?", None),
        (REMINDER, "Nein, ich will das nicht", None),
        (REMINDER, "Quittenmus, Schluss", Overheard.STOP),
        (REMINDER, "Koch morgen bitte noch Quittenmus", Overheard.UNCLEAR),
        (REMINDER, "Wait until the Quittenmus is done", Overheard.UNCLEAR),
        (REMINDER, "Hold on to the Quittenmus", Overheard.UNCLEAR),
        (WITH_STOP, "Stopp die Quittenmus", Overheard.ECHO),
        (WITH_STOP, "Stopp, stopp die Quittenmus Maschine", Overheard.STOP),
        (WITH_STOP, "Quittenmus Maschine stopp", Overheard.STOP),
        (WITH_STOP, "Stopp die", Overheard.STOP),
        ("Halt mal die Leiter.", "Halt mal", Overheard.STOP),
        ("Warte mal auf Alex.", "Warte mal", None),
    ],
)
def test_what_is_heard_over_a_reminder(reminder: str, said: str, expected: Overheard | None) -> None:
    memory = SpokenTextMemory()
    memory.add_private(reminder)
    assert memory.overheard(said) is expected


def test_words_of_a_reminder_count_again_once_it_was_played(monkeypatch: pytest.MonkeyPatch) -> None:
    memory = SpokenTextMemory()
    memory.private_over()
    memory.add_private(REMINDER)
    memory.forget_private()
    assert memory.private and memory.overheard("Quittenmus"), "it is still being played"
    memory.private_over()
    assert memory.private, "the room and the voice detection lag behind"
    monkeypatch.setattr(backchannel, "_PRIVATE_FADES_SECONDS", -1.0)
    memory.private_over()
    memory.forget_private()
    assert not memory.private and memory.overheard("Quittenmus") is None
