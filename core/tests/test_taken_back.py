"""A request to store or forget something is checked against what was said since (decision 176).

The person can take it back until it takes effect. What took effect without being heard is mentioned in
the next answer to the same person. Synthetic audio and a scripted model, compared by the stored records.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fake_ollama import Call
from number_reuse import give_numbers_again
from test_floor import Play
from test_overlapping_turns import Slow, begin, say
from test_turn_speakers import GUEST, Room, scene
from test_turns_on_stage import play
from voice_stage import Stage

from pebbo.store import Store
from pebbo.voice import assistant
from pebbo.voice.assistant import LEFT_UNDONE, told_later

__all__ = ["play"]  # Fixture.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")


@pytest.fixture(autouse=True)
def patient(monkeypatch: pytest.MonkeyPatch) -> None:
    """On a busy computer a scene can outlast the time a decision has."""
    monkeypatch.setattr(assistant, "_DECISION_TIMEOUT_SECONDS", 60.0)
    monkeypatch.setattr(assistant, "_CONSENT_TIMEOUT_SECONDS", 60.0)


COFFEE = "Trinkt Kaffee"
UNCLEAR = 8
REMIND: Call = ("set_reminder", {"text": "Tabletten nehmen", "in_minutes": 75})
KEEP: Call = ("remember", {"text": "Mag Quittenmus", "explicit": True})
FORGET: Call = ("forget", {"what": COFFEE})
# What the sentence asks for, and the call the model makes of it.
REQUESTS: dict[str, Call] = {
    "Erinner mich in 75 Minuten an die Tabletten": REMIND,
    "Remind me about the pills in 75 minutes": REMIND,
    "Merk dir, dass ich Quittenmus mag": KEEP,
    "Vergiss, dass ich Kaffee trinke": FORGET,
}
Rows = dict[str, list[tuple[Any, ...]]]


class Weighing(Slow):
    """Also answers what a later sentence means for the earlier request."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.meaning = "refused"
        super().__init__(monkeypatch)

    def _look_again(self, *args: Any, **options: Any) -> str:
        super()._look_again(*args, **options)
        if self.meaning == "failed":
            raise OSError("The model does not answer")
        return self.meaning


@pytest.fixture
def slow(monkeypatch: pytest.MonkeyPatch) -> Weighing:
    return Weighing(monkeypatch)


@pytest.fixture
def path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The room keeps its records in this file, so they can be read after a restart."""
    path = tmp_path / "pebbo.db"
    monkeypatch.setattr("test_turn_speakers.Store", lambda _path: Store(path))
    return path


def rows(path: Path) -> Rows:
    """The facts and reminders exactly as they are stored."""
    with sqlite3.connect(path) as db:
        found = {
            "facts": db.execute("SELECT * FROM memories WHERE kind != 'summary' ORDER BY id").fetchall(),
            "reminders": db.execute("SELECT * FROM reminders ORDER BY id").fetchall(),
        }
    db.close()
    return found


def after_restart(room: Room, path: Path) -> Rows:
    before = rows(path)
    room.store.close()
    Store(path).close()
    assert rows(path) == before
    return before


def spoken_over(
    slow: Weighing, path: Path, text: str, then: Callable[[Room], Any]
) -> tuple[Room, Rows, Rows]:
    """Sara asks, ``then`` happens before the decision is in. Her records before that and after a restart."""
    before: Rows = {}

    async def play(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", COFFEE)
        before.update(rows(path))
        deciding = await begin(room, slow, room.sara.id, text, [REQUESTS[text]])
        await then(room)
        deciding.set()
        await room.personal.wait_for_decisions()

    room = scene(play, slow)
    return room, before, after_restart(room, path)


@pytest.mark.parametrize("meaning", ["refused", "change", "given"])
@pytest.mark.parametrize("text", REQUESTS)
def test_what_the_person_took_back_neither_stores_nor_forgets(
    slow: Weighing, path: Path, text: str, meaning: str
) -> None:
    slow.meaning = meaning
    back = "No, don't" if text.startswith("Remind") else "Nein, doch nicht"
    _room, before, after = spoken_over(slow, path, text, lambda room: say(room, room.sara.id, back))
    assert after == before
    assert slow.second_looks == [[text, back]]


@pytest.mark.parametrize("who", ["guest", "alex"])
@pytest.mark.parametrize("text", REQUESTS)
def test_nobody_else_takes_it_back(slow: Weighing, path: Path, text: str, who: str) -> None:
    async def then(room: Room) -> None:
        await say(room, GUEST if who == "guest" else room.alex.id, "Nein, doch nicht")

    _room, before, after = spoken_over(slow, path, text, then)
    assert after != before and slow.second_looks == []


def test_a_voice_that_may_be_hers_takes_it_back(slow: Weighing, path: Path) -> None:
    async def then(room: Room) -> None:
        room.voices.unclear.add(UNCLEAR)
        await say(room, UNCLEAR, "Nein, doch nicht", 1.2)

    _room, before, after = spoken_over(slow, path, next(iter(REQUESTS)), then)
    assert after == before


@pytest.mark.parametrize("meaning", ["unclear", "question", "given"])
@pytest.mark.parametrize("text", REQUESTS)
def test_another_sentence_takes_nothing_back(slow: Weighing, path: Path, text: str, meaning: str) -> None:
    slow.meaning = meaning
    _room, before, after = spoken_over(
        slow, path, text, lambda room: say(room, room.sara.id, "Wie wird das Wetter morgen?")
    )
    assert after != before


@pytest.mark.parametrize("text", REQUESTS)
def test_if_nobody_can_tell_only_a_deletion_waits(slow: Weighing, path: Path, text: str) -> None:
    slow.meaning = "failed"
    _room, before, after = spoken_over(
        slow, path, text, lambda room: say(room, room.sara.id, "Wie wird das Wetter morgen?")
    )
    assert (after == before) is (REQUESTS[text] == FORGET)


@pytest.mark.parametrize("text", REQUESTS)
def test_the_end_of_the_conversation_takes_nothing_back(slow: Weighing, path: Path, text: str) -> None:
    async def then(room: Room) -> None:
        room.end()

    _room, before, after = spoken_over(slow, path, text, then)
    assert after != before and slow.second_looks == []


def test_what_she_did_not_hear_is_said_once_and_only_to_her(slow: Weighing, path: Path) -> None:
    slow.meaning = "unclear"
    said: dict[str, list[str]] = {}

    async def play(room: Room) -> None:
        async def next_answer(who: int, name: str) -> None:
            await say(room, who, "Wie wird das Wetter morgen?")
            said[name] = await room.acted()

        text = "Merk dir, dass ich Quittenmus mag"
        deciding = await begin(room, slow, room.sara.id, text, [KEEP])
        await say(room, room.sara.id, "Wie spät ist es eigentlich?")
        deciding.set()
        await room.personal.wait_for_decisions()
        await next_answer(GUEST, "guest")
        await next_answer(room.alex.id, "alex")
        await next_answer(room.sara.id, "sara")
        await next_answer(room.sara.id, "again")

    scene(play, slow)
    note = told_later(["remembered"])
    assert said == {"guest": [], "alex": [], "sara": [note], "again": []}


@pytest.mark.parametrize("how", ["stays", "voice deleted", "removed"])
def test_what_was_stored_after_the_end_is_said_in_the_next_conversation(
    slow: Weighing, path: Path, how: str
) -> None:
    said: list[str] = []

    async def play(room: Room) -> None:
        deciding = await begin(room, slow, room.sara.id, "Merk dir, dass ich Quittenmus mag", [KEEP])
        room.end()
        room.context.set_messages([])
        deciding.set()
        await room.personal.wait_for_decisions()
        sara = room.sara
        if how == "voice deleted":
            room.store.reset_voice(sara.id)
            room.voices.enrol(room.store, sara)
        elif how == "removed":
            # The youngest person's number is given away again.
            room.store.remove_person(room.alex.id)
            room.store.remove_person(sara.id)
            give_numbers_again(room.store)
            new = room.store.add_person("Mia", "adult")
            assert new.id == sara.id
            room.voices.enrol(room.store, new)
        await say(room, sara.id, "Wie wird das Wetter morgen?")
        said.extend(await room.acted())

    scene(play, slow)
    assert said == ([told_later(["remembered"])] if how == "stays" else [])


# In the real pipeline --------------------------------------------------------


def stored(stage: Stage) -> tuple[list[Any], list[Any]]:
    return stage.store.facts(stage.sara.id), stage.store.reminders(stage.sara.id)


async def asked(stage: Stage, *calls: Call) -> threading.Event:
    """Sara has asked for something, Pebbo has answered, and the model still decides."""
    await stage.begin()
    stage.store.add_memory(stage.sara.id, "fact", COFFEE)
    stage.does(*calls, consent="ablehnung")
    deciding = stage.hold("decide")
    await stage.say(stage.sara.id, "Vergiss, dass ich Kaffee trinke")
    await stage.while_thinking("decide")
    await stage.until(lambda: "Mach ich!" in stage.played and not stage.speaking)
    return deciding


@pytest.mark.parametrize("call", [REMIND, KEEP, FORGET], ids=lambda call: call[0])
@pytest.mark.parametrize("words", ["Nein, doch nicht", "No, please don't do that", "Stopp"])
def test_words_begun_before_the_effect_are_heard_out(play: Play, call: Call, words: str) -> None:
    async def scene(stage: Stage) -> None:
        deciding = await asked(stage, call)
        before = stored(stage)
        # The decision is in while she still speaks.
        await stage.start_speaking()
        deciding.set()
        await stage.settle()
        assert stored(stage) == before
        await stage.stop_speaking(stage.sara.id)
        stage.quiet()
        stage.does(consent="ablehnung")
        await stage.transcript(words)
        await stage.silence()
        assert stored(stage) == before

    play(scene)


@pytest.mark.parametrize("words", ["Danke", "Mhm", "Mach ich"])
def test_thanks_and_echo_take_nothing_back(play: Play, words: str) -> None:
    async def scene(stage: Stage) -> None:
        deciding = await asked(stage, REMIND)
        await stage.say(stage.sara.id, words, 0.4)
        deciding.set()
        await stage.silence()
        assert [r.text for r in stage.store.reminders(stage.sara.id)] == ["Tabletten nehmen"]
        assert "Ich erinnere dich" in stage.played[-1]

    play(scene)


def test_a_confirmation_that_was_cut_off_is_said_with_the_next_answer(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        deciding = await asked(stage, REMIND)
        stage.sentence_seconds = 1.5
        deciding.set()
        await stage.until(lambda: stage.speaking)
        stage.sentence_seconds = 0.12
        stage.quiet()
        await stage.say(stage.sara.id, "Wie wird eigentlich das Wetter morgen?")
        await stage.silence()
        assert len(stage.store.reminders(stage.sara.id)) == 1
        assert LEFT_UNDONE not in " ".join(stage.played)
        assert told_later(["reminder set"]) in " ".join(stage.played)

    play(scene)
