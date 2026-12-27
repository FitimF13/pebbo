"""Forgetting next to a goodbye and to the timers, in the real pipeline (decisions 111 and 161).

A conversation that ends with "tschüss" lasts until what the sentence asked for is done. What it
still forgets is about that conversation and what there was before, and nothing the next one says.
All people are synthetic, and the models are stand-ins.
"""

from __future__ import annotations

import pytest
from test_private_speech import LateStops
from test_timers import (
    START,
    Noted,
    Play,
    Time,
    acted,
    play,
    play_with_wake_phrase,
    reached_a_model_or_caption,
    spoken,
)
from voice_stage import Stage

from pebbo.store import QUOTED_SUMMARY, Person
from pebbo.voice.assistant import NOT_FORGOTTEN_ANY_MORE

__all__ = ["play", "play_with_wake_phrase"]  # Fixtures.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

COFFEE, MILK = "Trinkt Kaffee mit Zucker", "Trinkt Kaffee mit Milch"
QUOTE = "Sara sagte: «Ich trinke Kaffee mit Zucker.»"
FORGET = ("forget", {"what": COFFEE})
BYE = "Vergiss, dass ich Kaffee mit Zucker trinke, tschüss"


def known(stage: Stage) -> None:
    for text in (MILK, COFFEE):
        stage.store.add_memory(stage.sara.id, "fact", text)
    stage.store.add_memory(stage.sara.id, "summary", QUOTE, source=QUOTED_SUMMARY)


def facts(stage: Stage) -> set[str]:
    return {memory.text for memory in stage.store.facts(stage.sara.id)}


def quotes(stage: Stage, person: Person) -> list[str]:
    """What Pebbo still uses. A withdrawn quote stays visible in the control centre."""
    stored = stage.store.memories(person.id, kind="summary", source=QUOTED_SUMMARY)
    return [memory.text for memory in stored]


@pytest.mark.parametrize("last", ["Ciao", "Bis bald, Pebbo", "Tschüss"])
def test_a_second_goodbye_takes_back_a_reminder(play_with_wake_phrase: Play, last: str) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        stage.does(("set_reminder", {"in_minutes": 75, "text": "Blumen giessen"}), consent="zustimmung")
        release = await stage.say_with_goodbye(
            stage.sara.id, "Hey Pebbo, erinner mich in 75 Minuten, tschüss", "decide"
        )
        conversation = stage.state.conversation
        await stage.say(stage.sara.id, last)
        release()
        await acted(stage)
        await stage.until(lambda: stage.state.conversation == conversation + 1)
        assert len(stage.store.reminders()) == int(last == "Tschüss")

    play_with_wake_phrase(scene)


def test_who_has_said_goodbye_hears_that_nothing_is_forgotten_without_a_yes(
    play_with_wake_phrase: Play,
) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        known(stage)
        stage.does(FORGET, START)
        release = await stage.say_with_goodbye(stage.sara.id, BYE, "decide")
        conversation = stage.state.conversation
        assert facts(stage) == {MILK, COFFEE}, "still being decided"
        release()
        await acted(stage)
        await stage.until(lambda: stage.state.conversation == conversation + 1)
        # The sentence says more than the fact, so Pebbo would ask, but nobody is there to say yes.
        assert facts(stage) == {MILK, COFFEE} and quotes(stage, stage.sara) == []
        assert spoken(stage) == f"Tschüss! {NOT_FORGOTTEN_ANY_MORE} Timer gestellt: 5 Minuten."
        assert stage.state.routines.question is None
        # Nothing of that conversation is still open in the next one.
        assert stage.state.sentences == [] and local.status() == [(300, 300.0)]

    play_with_wake_phrase(scene)


def test_forgetting_that_outlasts_the_goodbye_leaves_the_next_conversation_alone(
    play_with_wake_phrase: Play,
) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        known(stage)
        stage.does(FORGET)
        release = await stage.say_with_goodbye(stage.sara.id, BYE, "decide")
        conversation = stage.state.conversation
        stage.clock.stop()
        await stage.clock.advance(10.1)
        await stage.handled()
        await stage.until(lambda: stage.state.conversation == conversation + 1)
        # Pebbo waits no longer. The request stays open, with the quotes there were at the end.
        (still_open,) = stage.state.sentences
        assert still_open.over and still_open.settled is None
        later = "Sara sagte: «Ich gehe morgen wandern.»"
        stage.store.add_memory(stage.sara.id, "summary", later, source=QUOTED_SUMMARY)
        release()
        await acted(stage)
        # It was surely hers, so it counts, but only for the quotes there were then. Whether to forget the
        # fact Pebbo would have to ask, and nobody is left (test_late_requests has one named in full).
        assert facts(stage) == {MILK, COFFEE} and quotes(stage, stage.sara) == [later]
        assert stage.state.routines.question is None
        assert still_open.settled is not None and spoken(stage) == "Tschüss!"

    play_with_wake_phrase(scene)


@pytest.mark.parametrize(
    "said", ["Wie spät ist es eigentlich?", "Der Timer ist abgelaufen"], ids=["turn", "echo"]
)
def test_a_late_stop_of_the_end_of_a_timer_loses_nothing_that_was_said(
    play: Play, monkeypatch: pytest.MonkeyPatch, said: str
) -> None:
    """The end of a timer is private speech like a reminder, and stops the same way."""
    late = LateStops(monkeypatch)

    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        stage.does(START)
        await stage.say(stage.sara.id, "Stell einen Timer auf fünf Minuten")
        await stage.silence()
        stage.quiet()
        stage.sentence_seconds = 1.5
        time.passes(300)
        await stage.until(lambda: stage.announced == 1 and stage.speaking)
        before = len(stage.turns())
        await stage.start_speaking()
        await stage.until(lambda: len(late.stops) == 1 and not local.status())
        await stage.stop_speaking(stage.sara.id)
        stage.sentence_seconds = 0.12
        late.meet_the_words()
        await stage.transcript(said)
        await stage.silence()
        assert stage.turns()[before:] == ([] if "abgelaufen" in said else [said])
        assert late.stops == [] and not reached_a_model_or_caption(stage)

    play(scene)
