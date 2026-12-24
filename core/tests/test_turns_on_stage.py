"""Who may ask for what, in the pipeline as the core puts it together (see ``voice_stage``).

Pebbo answers before its tools have run (decision 100), so more can happen in between: someone
else speaks, the conversation ends, a voice is deleted. The rules themselves are tested in
``test_turn_speakers``, ``test_turn_order`` and ``test_profile_changes`` (decision 160).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import pytest
from fake_ollama import fake_ollama
from test_floor import Play, Scene, ask_for_light
from test_turn_speakers import GUEST
from voice_stage import LIGHT, Stage

from pebbo.tools.mcp import DONE
from pebbo.tools.registry import ToolContext, ToolResult
from pebbo.voice.assistant import LEFT_UNDONE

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
