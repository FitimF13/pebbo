"""Who may ask for what, in the pipeline as the core puts it together (see ``voice_stage``).

Pebbo answers before its tools have run (decision 100), so more can happen in between: someone
else speaks, the conversation ends, a voice is deleted. The rules themselves are tested in
``test_turn_speakers``, ``test_turn_order`` and ``test_profile_changes`` (decision 160).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fake_ollama import Call, fake_ollama
from loguru import logger
from test_floor import Play, Scene, ask_for_light, question, teach
from test_routine_chat import TEACH, YES, light
from test_turn_speakers import GUEST
from voice_stage import LIGHT, Stage

from pebbo.routines.tools import SAVE_QUESTION
from pebbo.tools.mcp import DONE
from pebbo.tools.registry import ToolContext, ToolResult
from pebbo.voice import assistant, pipeline, wake
from pebbo.voice.assistant import LEFT_UNDONE, NO_YES_ANY_MORE

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

SWITCH_ON = "Mach das Küchenlicht an"
REMINDER = "Sara, ich soll dich erinnern: Quittenmus einkochen."


@pytest.fixture
def play(monkeypatch: pytest.MonkeyPatch) -> Iterator[Play]:
    with fake_ollama(lambda _kind, _body: {}) as ollama:

        async def run(scene: Scene) -> None:
            async with Stage(ollama, wake=True).running(monkeypatch) as stage:
                await scene(stage)

        yield lambda scene: asyncio.run(run(scene))


async def light_goes_on(stage: Stage) -> None:
    """Sara's own clean request is carried out."""
    before = stage.lit()
    stage.does(LIGHT)
    await stage.say(stage.sara.id, f"Hey Pebbo, {SWITCH_ON}")
    await stage.silence()
    assert stage.lit() == before + 1 and stage.played[-1] == DONE


def test_words_of_someone_else_in_her_turn_switch_nothing(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(LIGHT)
        stage.finished = False
        await stage.say(stage.sara.id, "Sag mal Pebbo, wie wird morgen")
        stage.finished = True
        await stage.say(GUEST, SWITCH_ON)
        await stage.silence()
        assert SWITCH_ON in stage.turns()[-1] and stage.lit() == 0
        await light_goes_on(stage)

    play(scene)


async def alex_cuts_in(stage: Stage, *calls: Call, text: str) -> None:
    """Sara asks something, and Alex speaks before Pebbo has answered her."""
    thinks = stage.hold("decide")
    await stage.say(stage.sara.id, "Wie lange dauert mein Quarzlibellenkurs noch?")
    await stage.while_thinking("decide")
    stage.does(*calls)
    await stage.say(stage.alex.id, text)
    thinks.set()


def test_a_direct_change_of_speaker_acts_for_the_second_person_only(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        await alex_cuts_in(stage, LIGHT, text="Mach das Küchenlicht an")
        await stage.until(lambda: stage.lit() == 1)
        await stage.silence()
        assert stage.lit() == 1 and stage.played[-1] == DONE
        prompt = stage.seen[-1]
        assert "Du sprichst gerade mit Alex" in prompt and "Mach das Küchenlicht an" in prompt
        assert "Quarzlibellen" not in prompt and "Sara" not in prompt

    play(scene)


@pytest.mark.parametrize("between", [False, True], ids=["at once", "after another sentence of hers"])
def test_the_yes_of_the_second_person_answers_no_question_of_the_first(play: Play, between: bool) -> None:
    async def scene(stage: Stage) -> None:
        yes = "Ja, speichere die Routine"  # Said while Pebbo is busy, "Ja" alone starts no turn.
        release = await teach(stage)
        release()
        await stage.until(lambda: question(stage) and not stage.speaking)
        await stage.silence()
        if between:
            await alex_cuts_in(stage, YES, text=yes)
        else:
            stage.does(YES)
            await stage.say(stage.alex.id, yes)
        await stage.silence()
        assert stage.routines() == ["draft"] and yes in stage.seen[-1]
        assert "Quarzlibellen" not in stage.seen[-1] and SAVE_QUESTION not in stage.seen[-1]

    play(scene)


@pytest.mark.parametrize("during", ["the action", "a reminder"])
def test_words_pebbo_drops_do_not_make_her_next_request_unsure(play: Play, during: str) -> None:
    async def scene(stage: Stage) -> None:
        if during == "the action":
            release = await ask_for_light(stage)
            await stage.say(GUEST, "Mhm")
            release()
        else:
            stage.sentence_seconds = 0.6
            said = stage.remind(REMINDER)
            await stage.until(lambda: stage.announced == 1 and stage.speaking)
            await stage.start_speaking()
            assert await said == "lost"
            # The microphone also hears Pebbo, whose voice is nobody's.
            await stage.stop_speaking(GUEST)
            await stage.transcript("Quittenmus einkochen")
            stage.sentence_seconds = 0.12
        await stage.silence()
        await light_goes_on(stage)

    play(scene)


@pytest.mark.parametrize("who", ["a guest", "Alex"])
@pytest.mark.parametrize("order", ["Pebbo first", "the person first"])
@pytest.mark.parametrize("over", ["a reminder", "an answer"])
def test_dropped_words_over_pebbos_voice_do_not_hide_who_speaks_next(
    play: Play, over: str, order: str, who: str
) -> None:
    """The voice of words Pebbo drops is still in the audio that is identified with the next sentence.

    The speaker tap learns that Pebbo speaks before or after someone speaks over it. Only in the
    second case does it let go of that audio by itself."""

    async def scene(stage: Stage) -> None:
        voice = GUEST if who == "a guest" else stage.alex.id
        stage.late_start = order == "the person first"
        if over == "a reminder":
            stage.sentence_seconds = 5.0
            said = stage.remind(REMINDER)
            await stage.until(lambda: stage.announced == 1 and stage.playing)
        else:
            stage.quiet()
            stage.answer = "Es war einmal ein Igel."
            told = stage.slow[stage.answer] = asyncio.Event()
            await stage.say(stage.sara.id, "Erzähl mir bitte eine lange Geschichte")
            await stage.until(lambda: stage.playing)
        # Either the tap knows, or the news has come as far as the tap and waits there.
        await stage.until(lambda: stage.speaking if order == "Pebbo first" else not stage.late_start)
        assert stage.speaking == (order == "Pebbo first")
        turns = len(stage.turns())
        await stage.start_speaking()
        await stage.stop_speaking(voice)
        if over == "a reminder":
            assert await said == "lost"
            await stage.transcript("Quittenmus einkochen")
        else:
            assert stage.playing
            await stage.transcript("Mhm")
            told.set()
        stage.sentence_seconds, stage.answer = 0.12, "Mach ich!"
        await stage.silence()
        assert len(stage.turns()) == turns, "the words were dropped"
        await light_goes_on(stage)

    play(scene)


def test_words_from_before_a_stop_do_not_pass_with_her_voice(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        turns = len(stage.turns())
        await stage.start_speaking()
        await stage.stop_speaking(stage.sara.id)
        await stage.start_speaking()
        await stage.stop_speaking(GUEST)
        await stage.transcript("Stopp", last=False)  # The conversation is over.
        stage.does(LIGHT)
        await stage.start_speaking()
        await stage.stop_speaking(stage.sara.id)
        await stage.transcript(f"Hey Pebbo, {SWITCH_ON}", last=False)
        await stage.transcript("Wie wird morgen eigentlich das Wetter?")
        await stage.silence()
        assert len(stage.turns()) > turns and stage.lit() == 0
        await light_goes_on(stage)

    play(scene)


def test_nothing_is_sent_for_a_voice_deleted_while_pebbo_listens_first(
    play: Play, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scene(stage: Stage) -> None:
        listening = asyncio.Event()
        halted = ToolContext.halted

        async def noted(context: ToolContext) -> ToolResult | None:
            if context.floor is stage.floor and stage.floor.open:
                listening.set()
            return await halted(context)

        release = await ask_for_light(stage)
        await stage.start_speaking()
        monkeypatch.setattr(ToolContext, "halted", noted)
        release()
        await asyncio.wait_for(listening.wait(), 10)  # The tool now waits for what is being said.
        stage.store.reset_voice(stage.sara.id)
        await stage.stop_speaking(stage.alex.id)
        await stage.transcript("Mhm")
        await stage.silence()
        assert stage.lit() == 0 and stage.played == ["Mach ich!"]

    play(scene)


def test_what_was_left_undone_is_not_said_after_the_voice_was_deleted(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await ask_for_light(stage)
        stage.quiet()
        stage.answer = "Morgen wird es schön."
        await stage.start_speaking()
        release()
        await stage.stop_speaking(stage.sara.id)
        decide = stage.hold("decide")
        await stage.transcript("Wie wird morgen eigentlich das Wetter?")
        await stage.while_thinking("decide")
        stage.store.reset_voice(stage.sara.id)
        decide.set()
        await stage.silence()
        assert stage.lit() == 0
        assert "Morgen wird es schön." in stage.played and LEFT_UNDONE not in stage.played

    play(scene)


# After a goodbye (decision 161) ------------------------------------------------------------


async def light_and_goodbye(stage: Stage) -> Callable[[], None]:
    """Sara asks for the light and says goodbye. Pebbo has answered and still thinks about the light."""
    stage.does(LIGHT)
    return await stage.say_with_goodbye(stage.sara.id, f"{SWITCH_ON}, tschüss", "consent")


@pytest.fixture
def strategies(monkeypatch: pytest.MonkeyPatch) -> list[wake.PebboWakeStrategy]:
    """The wake strategy of the scene, for what a body does without a word."""
    made: list[wake.PebboWakeStrategy] = []

    def strategy(**options: Any) -> wake.PebboWakeStrategy:
        made.append(wake.PebboWakeStrategy(**options))
        return made[-1]

    monkeypatch.setattr(pipeline, "PebboWakeStrategy", strategy)
    return made


@pytest.mark.parametrize("caller", ["Sara", "Alex"])
def test_a_new_call_after_the_goodbye_counts_with_its_own_voice(play: Play, caller: str) -> None:
    async def scene(stage: Stage) -> None:
        release = await light_and_goodbye(stage)
        conversation = stage.state.conversation
        voice = stage.sara.id if caller == "Sara" else stage.alex.id
        await stage.say(voice, f"Hey Pebbo, {SWITCH_ON}")
        release()
        await stage.silence()
        # The light of the new sentence, asked for by whoever called. The one from before is not done.
        assert stage.lit() == 1 and stage.played == ["Tschüss!", "Mach ich!", DONE]
        assert stage.state.conversation == conversation + 1 and len(stage.state.turns) == 1
        assert stage.state.person is not None and stage.state.person.name == caller
        assert stage.state.surely(voice)

    play(scene)


def test_a_call_that_began_before_the_conversation_ended_counts_as_well(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await light_and_goodbye(stage)
        conversation = stage.state.conversation
        await stage.start_speaking()
        stage.clock.stop()
        await stage.clock.advance(10.1)  # Pebbo waits no longer.
        await stage.handled()
        await stage.until(lambda: stage.state.conversation == conversation + 1)
        await stage.stop_speaking(stage.alex.id)
        await stage.transcript(f"Hey Pebbo, {SWITCH_ON}")
        release()
        await stage.silence()
        assert stage.lit() == 1 and stage.state.surely(stage.alex.id)

    play(scene)


def test_pebbo_waits_ten_seconds_from_the_end_of_its_goodbye(
    play: Play, strategies: list[wake.PebboWakeStrategy], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not from the end of the person's goodbye and not from the start of its own."""
    # The model's time runs in real time. It is not what this scene is about.
    monkeypatch.setattr(assistant, "_CONSENT_TIMEOUT_SECONDS", 60.0)

    async def scene(stage: Stage) -> None:
        stage.does(LIGHT)
        stage.answer = "Tschüss!"
        goodbye = stage.slow["Tschüss!"] = asyncio.Event()
        consent = stage.hold("consent")
        await stage.say(stage.sara.id, f"{SWITCH_ON}, tschüss")
        await stage.while_thinking("consent")
        await stage.until(lambda: strategies[0]._goodbye is wake._Goodbye.ANSWERING)
        conversation = stage.state.conversation
        stage.clock.stop()
        await stage.clock.advance(6)
        goodbye.set()
        await stage.until(lambda: strategies[0]._goodbye is wake._Goodbye.ANSWERED)
        await stage.clock.advance(9.9)
        await stage.handled()
        assert strategies[0].leaving and stage.state.conversation == conversation
        await stage.clock.advance(0.2)
        await stage.handled()
        await stage.until(lambda: stage.state.conversation == conversation + 1)
        consent.set()
        await stage.silence()
        assert stage.lit() == 0 and stage.played == ["Tschüss!"]

    play(scene)


def test_words_from_before_the_goodbye_was_said_do_not_pass_with_the_next_call(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(LIGHT)
        stage.answer = "Tschüss!"
        stage.sentence_seconds = 0.6
        consent = stage.hold("consent")
        await stage.say(stage.sara.id, f"{SWITCH_ON}, tschüss")
        await stage.while_thinking("consent")
        await stage.until(lambda: stage.speaking)
        # Someone speaks while Pebbo says goodbye. What they said is not understood in time.
        await stage.start_speaking()
        await stage.stop_speaking(GUEST)
        await stage.until(lambda: not stage.speaking)
        await stage.start_speaking()
        await stage.stop_speaking(stage.sara.id)
        await stage.transcript(f"Hey Pebbo, {SWITCH_ON}", last=False)
        await stage.transcript("Und wie wird morgen eigentlich das Wetter?")
        consent.set()
        await stage.silence()
        assert stage.lit() == 0
        await light_goes_on(stage)

    play(scene)


@pytest.mark.parametrize(
    "more", ["Danke", "Mhm", "Danke, tschüss", "Tschüss!", "Vielen lieben Dank", "Thank you"]
)
def test_thanks_and_echo_after_the_goodbye_change_nothing(play: Play, more: str) -> None:
    async def scene(stage: Stage) -> None:
        release = await light_and_goodbye(stage)
        conversation, turns = stage.state.conversation, len(stage.turns())
        await stage.say(GUEST if more == "Tschüss!" else stage.sara.id, more)
        assert stage.state.conversation == conversation
        release()
        await stage.silence()
        await stage.until(lambda: stage.state.conversation == conversation + 1)
        assert stage.lit() == 1 and stage.played == ["Tschüss!", DONE] and len(stage.turns()) == turns

    play(scene)


@pytest.mark.parametrize(
    "more",
    [
        "Nein",
        "Stopp",
        "Lass das Licht bitte aus",
        # A goodbye in another word than Pebbo's is no echo.
        "Ciao",
        "Danke, ciao",
        "Bye",
        # Pebbo's name at the end is no call.
        "Tschüss Pebbo",
        "Gute Nacht, Pebbo",
        "Doch nicht, Pebbo",
        "Nein danke, Pebbo",
        "Good night, Pebbo",
        "Never mind, Pebbo",
        "No thanks, Pebbo",
    ],
)
def test_a_stop_or_a_sentence_after_the_goodbye_ends_the_conversation(play: Play, more: str) -> None:
    async def scene(stage: Stage) -> None:
        release = await light_and_goodbye(stage)
        conversation, turns = stage.state.conversation, len(stage.turns())
        await stage.say(stage.sara.id, more)
        await stage.until(lambda: stage.state.conversation == conversation + 1)
        release()
        await stage.silence()
        assert stage.lit() == 0 and stage.played == ["Tschüss!"] and len(stage.turns()) == turns
        await light_goes_on(stage)

    play(scene)


def test_a_body_that_wakes_pebbo_after_the_goodbye_begins_a_new_conversation(
    play: Play, strategies: list[wake.PebboWakeStrategy]
) -> None:
    async def scene(stage: Stage) -> None:
        release = await light_and_goodbye(stage)
        conversation = stage.state.conversation
        strategies[0].wake_up()
        release()
        await stage.silence()
        assert stage.state.conversation == conversation + 1 and stage.lit() == 0
        # Without the wake phrase.
        await stage.say(stage.sara.id, SWITCH_ON)
        await stage.silence()
        assert stage.state.conversation == conversation + 1 and stage.lit() == 1

    play(scene)


def test_a_body_wakes_pebbo_when_a_short_silence_ended_the_conversation(
    play: Play, strategies: list[wake.PebboWakeStrategy]
) -> None:
    """The conversation ends by itself while Pebbo still waits after the goodbye."""

    async def scene(stage: Stage) -> None:
        release = await light_and_goodbye(stage)
        conversation, asleep = stage.state.conversation, strategies[0]
        patient, asleep._timeout = asleep._timeout, 0.05
        asleep._timeout_event.set()
        await stage.until(lambda: stage.state.conversation == conversation + 1)
        asleep._timeout = patient
        asleep.wake_up()
        release()
        await stage.silence()
        await stage.say(stage.sara.id, SWITCH_ON)
        await stage.silence()
        assert stage.state.conversation == conversation + 1 and stage.lit() == 1

    play(scene)


def test_pebbo_still_falls_asleep_after_the_end_of_a_conversation_went_wrong(
    play: Play, strategies: list[wake.PebboWakeStrategy], monkeypatch: pytest.MonkeyPatch
) -> None:
    lines: list[str] = []
    end = assistant.PersonalContext._with_speakers

    async def scene(stage: Stage) -> None:
        own_lines = logger.add(lambda line: lines.append(str(line)), level="TRACE")
        strategy = strategies[0]
        strategy._timeout = 5.0
        strategy._timeout_event.set()
        await stage.silence()

        def breaks(*_arguments: Any) -> Any:
            monkeypatch.setattr(assistant.PersonalContext, "_with_speakers", end)
            raise RuntimeError("Quittenmus")

        monkeypatch.setattr(assistant.PersonalContext, "_with_speakers", breaks)
        conversation = stage.state.conversation
        stage.clock.stop()
        await stage.clock.advance(5.1)
        assert strategy.asleep and stage.state.conversation == conversation + 1
        # Nothing of hers is left for whoever speaks next.
        assert stage.state.person is None and stage.state.turns == []
        await stage.say(GUEST, "Hey Pebbo, wie wird morgen das Wetter?")
        await stage.silence()
        assert not strategy.asleep and "wie geht es dir heute" not in stage.seen[-1]
        await stage.clock.advance(5.1)
        assert strategy.asleep, "the next silence ends the next conversation"
        logger.remove(own_lines)
        assert "RuntimeError" in str(lines) and "Quittenmus" not in str(lines)

    play(scene)


def test_a_goodbye_that_ended_the_conversation_is_no_half_of_a_call(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await light_and_goodbye(stage)
        turns = len(stage.turns())
        stage.clock.stop()  # Two halves of a call belong together for a few seconds.
        await stage.say(stage.sara.id, "Gute Nacht, Pebbo")
        await stage.say(stage.sara.id, "Gute Nacht")
        release()
        await stage.silence()
        assert stage.played == ["Tschüss!"] and len(stage.turns()) == turns

    play(scene)


@pytest.mark.parametrize(
    "said",
    [
        ["Okay, tschüss Pebbo"],
        ["Gute Nacht Pebbo, schlaf gut"],
        ["Danke, Pebbo", "Bis morgen"],
        ["Okay", "Danke, Pebbo"],
        ["Good night, Pebbo", "See you tomorrow"],
        ["Okay, thank you Pebbo"],
        ["Tschüss Pebbo, bis heute Abend"],
        ["Danke Pebbo", "sehr nett"],
    ],
    ids=" / ".join,
)
@pytest.mark.parametrize("late", [False, True], ids=["Pebbo still at work", "asleep"])
def test_a_goodbye_with_the_name_never_wakes_pebbo(
    play: Play, strategies: list[wake.PebboWakeStrategy], said: list[str], late: bool
) -> None:
    async def scene(stage: Stage) -> None:
        release = await light_and_goodbye(stage)
        if late:
            release()
            await stage.silence()
            assert strategies[0].asleep
        turns, conversation = len(stage.turns()), stage.state.conversation
        stage.clock.stop()  # Two halves of a call belong together for a few seconds.
        for text in said:
            await stage.say(stage.sara.id, text)
        release()
        await stage.silence()
        assert strategies[0].asleep and len(stage.turns()) == turns
        assert stage.state.conversation == conversation + (not late)
        # A request behind it is one, also after a pause.
        stage.does(LIGHT)
        lit = stage.lit()
        await stage.clock.advance(5)
        await stage.say(stage.sara.id, "Gute Nacht, Pebbo")
        await stage.say(stage.sara.id, SWITCH_ON)
        await stage.silence()
        assert not strategies[0].asleep and stage.lit() == lit + 1

    play(scene)


@pytest.mark.parametrize("remark", ["Danke Pebbo, das war's", "Tschüss Pebbo, bis morgen", "Danke Pebbo"])
@pytest.mark.parametrize(
    "more", [[SWITCH_ON], ["Licht aus"], ["Danke", "Licht aus"], ["Bis morgen"], []], ids=str
)
def test_a_request_after_a_remark_and_a_pause_is_heard(
    play: Play, strategies: list[wake.PebboWakeStrategy], remark: str, more: list[str]
) -> None:
    """What follows is judged as if it stood in the same sentence."""

    async def scene(stage: Stage) -> None:
        strategies[0].go_to_sleep()
        stage.clock.stop()
        for text in [remark, *more]:
            assert strategies[0].asleep
            await stage.clock.advance(1)
            await stage.say(stage.sara.id, text)
        await stage.handled()
        assert strategies[0].asleep is (more in ([], ["Bis morgen"]))

    play(scene)


@pytest.mark.parametrize("call", ["a body", "Hey Pebbo"])
@pytest.mark.parametrize("late", [False, True], ids=["Pebbo still at work", "asleep"])
def test_a_new_call_after_the_goodbye_has_the_full_time(
    play: Play, strategies: list[wake.PebboWakeStrategy], call: str, late: bool
) -> None:
    async def scene(stage: Stage) -> None:
        release = await light_and_goodbye(stage)
        strategy = strategies[0]
        strategy._timeout = 5.0
        strategy._timeout_event.set()
        await stage.settle()
        if late:
            release()
            await stage.silence()
        stage.clock.stop()
        await stage.clock.advance(4.9)
        assert strategy.asleep is late
        stage.quiet()
        if call == "a body":
            strategy.wake_up()
        else:
            await stage.say(stage.sara.id, call)
        release()
        await stage.silence()
        await stage.clock.advance(4.9)
        await stage.handled()
        assert not strategy.asleep
        await stage.clock.advance(0.2)
        await stage.handled()
        assert strategy.asleep

    play(scene)


def test_a_greeting_from_before_the_end_is_no_half_of_a_call_but_one_after_it_is(
    play: Play, strategies: list[wake.PebboWakeStrategy]
) -> None:
    async def scene(stage: Stage) -> None:
        release = await light_and_goodbye(stage)
        conversation, turns = stage.state.conversation, len(stage.turns())
        stage.clock.stop()  # The two halves belong together for a few seconds.
        await stage.say(stage.sara.id, "Hey")
        release()
        await stage.until(lambda: stage.state.conversation == conversation + 1)
        await stage.say(stage.sara.id, "Pebbo")
        await stage.silence()
        assert stage.lit() == 1 and len(stage.turns()) == turns
        await stage.clock.advance(20)  # Nothing said before belongs to it any more.
        await stage.say(stage.sara.id, "Hey")
        await stage.clock.advance(4.1)
        await stage.say(stage.sara.id, "Pebbo")
        assert strategies[0].asleep, "too far apart"
        await stage.clock.advance(20)
        stage.quiet()
        await stage.say(stage.sara.id, "Hey")
        await stage.clock.advance(3.9)
        assert strategies[0].asleep
        await stage.say(stage.sara.id, "Pebbo")
        assert not strategies[0].asleep
        await stage.silence()
        # Without the wake phrase.
        stage.does(LIGHT)
        await stage.say(stage.sara.id, SWITCH_ON)
        await stage.silence()
        assert stage.lit() == 2

    play(scene)


@pytest.mark.parametrize(
    ("request_text", "last"),
    [
        ("Erinner mich in 75 Minuten, tschüss", "Ciao"),
        ("Remind me in 75 minutes, goodbye", "Bye"),
        ("Erinner mich in 75 Minuten, tschüss", "Gute Nacht"),
        ("Erinner mich in 75 Minuten, tschüss", "Auf Wiedersehen"),
        ("Remind me in 75 minutes, goodbye", "Good night"),
    ],
)
def test_a_second_goodbye_before_pebbo_speaks_takes_the_request_back(
    play: Play, strategies: list[wake.PebboWakeStrategy], request_text: str, last: str
) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(("set_reminder", {"in_minutes": 75, "text": "Zoo"}), consent="zustimmung")
        stage.answer = ""
        decide = stage.hold("decide")
        await stage.say(stage.sara.id, request_text)
        await stage.while_thinking("decide")
        assert strategies[0]._goodbye is wake._Goodbye.HEARD
        turns = len(stage.turns())
        await stage.say(stage.sara.id, last)
        decide.set()
        await stage.silence()
        assert not stage.store.reminders() and len(stage.turns()) == turns

    play(scene)


def test_a_second_goodbye_into_pebbos_own_changes_nothing(
    play: Play, strategies: list[wake.PebboWakeStrategy]
) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(LIGHT)
        stage.answer = "Tschüss!"
        goodbye = stage.slow["Tschüss!"] = asyncio.Event()
        consent = stage.hold("consent")
        await stage.say(stage.sara.id, f"{SWITCH_ON}, tschüss")
        await stage.while_thinking("consent")
        await stage.until(lambda: strategies[0]._goodbye is wake._Goodbye.ANSWERING)
        conversation, turns = stage.state.conversation, len(stage.turns())
        await stage.say(stage.sara.id, "Tschüss")
        goodbye.set()
        await stage.until(lambda: "Tschüss!" in stage.played and not stage.speaking)
        await stage.handled()
        # Pebbo has said goodbye, so a sentence without a call reaches nobody.
        await stage.say(stage.sara.id, "Wie wird morgen eigentlich das Wetter?")
        await stage.until(lambda: stage.state.conversation == conversation + 1)
        consent.set()
        await stage.silence()
        assert stage.lit() == 0 and stage.played == ["Tschüss!"] and len(stage.turns()) == turns

    play(scene)


def test_another_goodbye_into_pebbos_own_drops_what_is_still_open(
    play: Play, strategies: list[wake.PebboWakeStrategy]
) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(LIGHT)
        stage.answer = "Tschüss!"
        goodbye = stage.slow["Tschüss!"] = asyncio.Event()
        consent = stage.hold("consent")
        await stage.say(stage.sara.id, f"{SWITCH_ON}, tschüss")
        await stage.while_thinking("consent")
        await stage.until(lambda: strategies[0]._goodbye is wake._Goodbye.ANSWERING)
        conversation, turns = stage.state.conversation, len(stage.turns())
        await stage.say(stage.sara.id, "Ciao")
        goodbye.set()
        consent.set()
        await stage.until(lambda: stage.state.conversation == conversation + 1)
        await stage.silence()
        assert stage.lit() == 0 and stage.played == ["Tschüss!"] and len(stage.turns()) == turns

    play(scene)


@pytest.mark.parametrize("since", ["", "Danke"], ids=["", "someone speaks"])
def test_an_introduction_with_a_goodbye_is_taken_up_with_the_voice_of_its_sentence(
    play: Play, since: str
) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(("introduce", {"name": "Tom"}))
        release = await stage.say_with_goodbye(
            GUEST, "Hey Pebbo, ich bin Tom, du darfst dir meine Stimme merken, tschüss", "decide"
        )
        if since:
            await stage.say(stage.sara.id, since)
        release()
        await stage.silence()
        claims = stage.store.voice_claims()
        # Any new speech withdraws a name, with a goodbye and without one (decision 160).
        assert [claim.claimed_name for claim in claims] == ([] if since else ["Tom"])
        assert len(stage.played) == (1 if since else 2)

    play(scene)


def test_facts_and_reminders_asked_for_with_a_goodbye_are_kept(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(
            ("remember", {"text": "Mag Quittenmus", "explicit": True}),
            ("set_reminder", {"text": "Quittenmus einkochen", "in_minutes": 75}),
        )
        release = await stage.say_with_goodbye(
            stage.sara.id,
            "Merk dir das, und erinner mich ans Einkochen, tschüss",
            "decide",
        )
        release()
        await stage.silence()
        assert "Mag Quittenmus" in [fact.text for fact in stage.store.memories(stage.sara.id)]
        assert [reminder.text for reminder in stage.store.reminders()] == ["Quittenmus einkochen"]
        assert stage.played[0] == "Tschüss!" and len(stage.played) > 1

    play(scene)


def test_no_question_about_a_routine_is_asked_after_a_goodbye(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(TEACH, routine=light())
        release = await stage.say_with_goodbye(
            stage.sara.id, "Mach jeden Morgen um halb sieben das Küchenlicht an, tschüss", "structure"
        )
        release()
        await stage.silence()
        assert " ".join(stage.played) == f"Tschüss! {NO_YES_ANY_MORE}"
        assert "active" not in stage.routines()

    play(scene)


@pytest.mark.parametrize("text", ["Erstelle eine Gute-Nacht-Routine", "Create a good night routine"])
def test_the_name_of_a_routine_is_no_goodbye(
    play: Play, strategies: list[wake.PebboWakeStrategy], text: str
) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(TEACH, routine=light())
        await stage.say(stage.sara.id, f"Hey Pebbo, {text}")
        await stage.silence()
        assert question(stage) and NO_YES_ANY_MORE not in " ".join(stage.played)
        assert not strategies[0].asleep and not strategies[0].leaving
        stage.does(YES)
        await stage.say(stage.sara.id, "Ja, speichere die Routine")
        await stage.silence()
        assert "active" in stage.routines()

    play(scene)


@pytest.mark.parametrize("text", [f"{SWITCH_ON} tschüss", f"{SWITCH_ON}, bis morgen"])
def test_a_request_with_a_clear_goodbye_is_done_and_ends_the_conversation(
    play: Play, strategies: list[wake.PebboWakeStrategy], text: str
) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(LIGHT)
        conversation = stage.state.conversation
        release = await stage.say_with_goodbye(stage.sara.id, text, "consent")
        release()
        await stage.silence()
        assert stage.lit() == 1 and stage.played == ["Tschüss!", DONE]
        assert strategies[0].asleep and stage.state.conversation == conversation + 1

    play(scene)


@pytest.mark.parametrize(
    "text",
    [
        "Erstelle eine Routine «Tschüss», die das Küchenlicht anmacht",
        "Create a routine called bye",
        "Every time I say, good night, turn on the kitchen light",
        "Mach das Küchenlicht jeden Morgen an, aber nur bis morgen",
    ],
)
def test_a_quoted_goodbye_or_a_time_keeps_the_question(
    play: Play, strategies: list[wake.PebboWakeStrategy], text: str
) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(TEACH, routine=light())
        await stage.say(stage.sara.id, text)
        await stage.silence()
        assert question(stage) and NO_YES_ANY_MORE not in " ".join(stage.played)
        assert not strategies[0].asleep and not strategies[0].leaving
        stage.does(YES)
        await stage.say(stage.sara.id, "Ja, speichere die Routine")
        await stage.silence()
        assert "active" in stage.routines()

    play(scene)


@pytest.mark.parametrize("who", ["Alex", "a guest"])
@pytest.mark.parametrize("wants", ["the yes", "the light"])
@pytest.mark.parametrize("missed", ["Erstelle eine neue Routine, gute Nacht", "Sag Anna, tschüss"])
def test_after_a_missed_goodbye_the_next_person_speaks_only_for_themselves(
    play: Play, strategies: list[wake.PebboWakeStrategy], missed: str, who: str, wants: str
) -> None:
    """Pebbo takes the goodbye for a name or a message and goes on listening. The next sentence comes
    without a wake word, while a question of the first person is still open."""

    async def scene(stage: Stage) -> None:
        await stage.say(stage.sara.id, "Mein Quarzlibellenkurs dauert noch drei Wochen")
        await stage.silence()
        stage.does(TEACH, routine=light())
        if missed == "Sag Anna, tschüss":
            await stage.say(stage.sara.id, "Mach jeden Morgen um halb sieben das Küchenlicht an")
            await stage.silence()
            stage.quiet()
        await stage.say(stage.sara.id, missed)
        await stage.silence()
        assert "Quarzlibellen" in stage.seen[-1]
        assert question(stage) and stage.routines() == ["draft"]
        assert not strategies[0].asleep and not strategies[0].leaving, "the goodbye was missed"

        seen = len(stage.seen)
        text = "Ja, speichere die Routine" if wants == "the yes" else SWITCH_ON
        stage.does(YES if wants == "the yes" else LIGHT)
        await stage.say(stage.alex.id if who == "Alex" else GUEST, text)
        await stage.silence()

        assert stage.routines() == ["draft"], "nobody else answers her question"
        assert len(stage.seen) > seen and text in stage.seen[-1]
        requests = [body for body in stage.requests() if text in str(body["messages"])]
        assert requests, "the action agent was asked as well"
        for prompt in [*stage.seen[seen:], *map(str, requests)]:
            assert "Quarzlibellen" not in prompt and "Anna" not in prompt
        # The descriptions of the tools have "Sara" as an example and quote the question.
        for prompt in [*stage.seen[seen:], *(str(body["messages"]) for body in requests)]:
            assert "Sara" not in prompt and SAVE_QUESTION not in prompt
        person = stage.state.person
        if who == "Alex":
            assert person is not None and person.name == "Alex"
            assert stage.lit() == (wants == "the light"), "their own request, with their own rights"
        else:
            assert person is None and stage.lit() == 0

    play(scene)
