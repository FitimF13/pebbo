"""Words nobody can place, said before a request takes effect (issues 137 and 138, decision 176).

Each scene runs in the real pipeline: over a private reminder, from somebody else whose voice is known
only after the decision is in, and with a mere yes that came too late. The stored records are compared.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest
from fake_ollama import Call
from test_floor import Play
from test_overlapping_turns import begin, say
from test_private_speech import reminded
from test_taken_back import COFFEE, FORGET, KEEP, REMIND, Weighing, asked, patient, slow, stored
from test_turn_speakers import GUEST, Room
from test_turn_speakers import scene as in_room
from test_turns_on_stage import play
from voice_stage import Stage

from pebbo.routines import talk
from pebbo.voice import assistant
from pebbo.voice.assistant import FORGOT_TOO_LATE, LEFT_UNDONE_BEFORE, told_later
from pebbo.voice.untold import Done

__all__ = ["patient", "play", "slow"]  # Fixtures.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

UNCLEAR_WORDS = "Quittenmus einkochen, lass den Eintrag doch stehen"
ECHO = "Quittenmus einkochen"
NO_THANKS = "Nein, das mag ich heute nicht"
WEATHER = "Wie wird eigentlich das Wetter morgen?"
UNDONE = LEFT_UNDONE_BEFORE["de"]
DONE: dict[str, Done] = {"set_reminder": "reminder set", "remember": "remembered", "forget": "forgotten"}


async def over_a_reminder(stage: Stage, words: str) -> None:
    """Sara speaks while a private reminder is played, and the microphone hears both."""
    said = await reminded(stage)
    await stage.start_speaking()
    await stage.stop_speaking(stage.sara.id)
    await stage.transcript(words)
    await said


async def next_answer(stage: Stage, who: int) -> str:
    """What Pebbo says to a question of this person about something else."""
    stage.quiet()
    stage.does(consent="anderes")
    before = len(stage.played)
    await stage.say(who, WEATHER)
    await stage.silence()
    return " ".join(stage.played[before:])


async def ask(stage: Stage, *calls: Call) -> tuple[threading.Event, tuple[list[Any], list[Any]]]:
    """Sara has asked for something that is still being decided. Also returns what she has stored."""
    deciding = await asked(stage, *calls)
    return deciding, stored(stage)


# Over a private announcement ---------------------------------------------------


@pytest.mark.parametrize("when", ["before the decision", "during the second look", "it takes too long"])
def test_unclear_words_over_a_reminder_keep_the_fact(
    play: Play, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    monkeypatch.setattr(assistant, "_CONSENT_TIMEOUT_SECONDS", 1.0 if when == "it takes too long" else 60.0)

    async def scene(stage: Stage) -> None:
        deciding, before = await ask(stage, FORGET)
        if when != "before the decision":
            stage.does(FORGET, consent="anderes")
            await stage.say(stage.sara.id, "Und wie spät ist es eigentlich?")
            looking = stage.hold("consent")
            deciding.set()
            await stage.while_thinking("consent")
            await over_a_reminder(stage, UNCLEAR_WORDS)
            looking.set()
        else:
            await over_a_reminder(stage, UNCLEAR_WORDS)
            deciding.set()
        await stage.silence()
        assert stored(stage) == before
        assert UNDONE not in await next_answer(stage, stage.alex.id)
        assert UNDONE in await next_answer(stage, stage.sara.id)
        assert UNDONE not in await next_answer(stage, stage.sara.id)

    play(scene)


@pytest.mark.parametrize("call", [REMIND, KEEP], ids=lambda call: call[0])
def test_in_the_same_doubt_a_fact_and_a_reminder_are_stored(play: Play, call: Call) -> None:
    async def scene(stage: Stage) -> None:
        deciding, before = await ask(stage, call)
        await over_a_reminder(stage, UNCLEAR_WORDS)
        deciding.set()
        await stage.silence()
        assert sum(map(len, stored(stage))) == sum(map(len, before)) + 1

    play(scene)


def test_the_echo_of_a_reminder_alone_drops_nothing(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        deciding, _before = await ask(stage, FORGET)
        await over_a_reminder(stage, ECHO)
        deciding.set()
        await stage.silence()
        assert COFFEE not in [fact.text for fact in stored(stage)[0]]

    play(scene)


# Somebody else -----------------------------------------------------------------


@pytest.mark.parametrize("who", ["alex", "guest"])
@pytest.mark.parametrize("call", [REMIND, KEEP, FORGET], ids=lambda call: call[0])
def test_somebody_else_who_is_still_speaking_takes_nothing_back(play: Play, call: Call, who: str) -> None:
    async def scene(stage: Stage) -> None:
        deciding, before = await ask(stage, call)
        await stage.start_speaking()
        deciding.set()  # The decision is in while they speak.
        await stage.settle()
        assert stored(stage) == before
        await stage.stop_speaking(stage.alex.id if who == "alex" else GUEST)
        stage.does(consent="ablehnung")
        await stage.transcript(NO_THANKS)
        await stage.silence()
        assert stored(stage) != before
        assert told_later([DONE[call[0]]]) in await next_answer(stage, stage.sara.id)

    play(scene)


@pytest.mark.parametrize("call", [REMIND, KEEP, FORGET], ids=lambda call: call[0])
def test_if_nobody_ever_knows_who_it_was_she_hears_that_it_was_not_done(
    play: Play, call: Call, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(talk, "SPEAKER_SECONDS", 0.2)

    async def scene(stage: Stage) -> None:
        deciding, before = await ask(stage, call)
        await stage.start_speaking()
        deciding.set()
        await stage.settle()
        await stage.stop_speaking(stage.alex.id, 0.4)  # Too short for anyone to be sure.
        stage.does(consent="ablehnung")
        await stage.transcript(NO_THANKS)
        await stage.silence()
        assert stored(stage) == before
        assert UNDONE not in await next_answer(stage, stage.alex.id)
        assert UNDONE in await next_answer(stage, stage.sara.id)
        assert UNDONE not in await next_answer(stage, stage.sara.id)

    play(scene)


def test_waiting_for_the_speaker_ends_after_a_moment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(talk, "SPEAKER_SECONDS", 0.05)

    async def scene() -> None:
        talking = talk.RoutineTalk()
        said = talking.cut_off(NO_THANKS)
        assert said is not None
        await asyncio.wait_for(talking.speakers_known(0), 2)
        assert said.speaker is None
        monkeypatch.setattr(talk, "SPEAKER_SECONDS", 60)
        waiting = asyncio.create_task(talking.speakers_known(0))
        await asyncio.sleep(0)
        talking.said_by(said, 7)
        await asyncio.wait_for(waiting, 2)
        waiting = asyncio.create_task(talking.speakers_known(0))
        talking.cut_off("Und noch etwas")
        await asyncio.sleep(0)
        talking.end()
        await asyncio.wait_for(waiting, 2)

    asyncio.run(scene())


# Speech that was lost before -----------------------------------------------------


def test_a_no_after_lost_speech_is_still_heard_out(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        deciding, before = await ask(stage, REMIND)
        stage.floor.lost += 1  # A cough that never got a transcript.
        await stage.start_speaking()
        deciding.set()
        await stage.settle()
        assert stored(stage) == before, "she is still speaking"
        await stage.stop_speaking(stage.sara.id)
        stage.does(consent="ablehnung")
        await stage.transcript("Nein, doch nicht")
        await stage.silence()
        assert stored(stage) == before

    play(scene)


# A yes that came too late ----------------------------------------------------------


def test_a_yes_before_the_end_that_deleted_nothing_is_mentioned(slow: Weighing) -> None:
    async def yes(room: Room, *calls: Call) -> None:
        deciding = await begin(room, slow, room.sara.id, "Ja", list(calls), 4.0)
        room.end()
        room.context.set_messages([])
        deciding.set()
        await room.personal.wait_for_decisions()

    async def talking(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", COFFEE)
        before = room.store.facts(room.sara.id)
        slow.scripts["Vergiss das mit dem Kaffee"] = ([("forget", {"what": "Kaffee"})], None)
        await say(room, room.sara.id, "Vergiss das mit dem Kaffee")
        assert await room.acted() == [f"Soll ich «{COFFEE}» vergessen?"]
        room.gate.heard(room.gate._turn)
        await yes(room, ("forget", {"what": "zuletzt"}))
        assert room.store.facts(room.sara.id) == before
        said = []
        for who in (room.alex.id, room.sara.id, room.sara.id):
            await say(room, who, WEATHER)
            said.append(await room.acted())
        assert said == [[], [FORGOT_TOO_LATE["de"]], []]
        await yes(room)  # To nothing, so nothing is left to say.
        await say(room, room.sara.id, WEATHER)
        assert await room.acted() == []

    in_room(talking, slow)
