"""A request to forget that came too late is mentioned once, to the same person (issue 138, decision 176).

The conversation ends before Pebbo has decided about it, so the fact stays. Pebbo keeps only that this
happened, in memory. Synthetic audio and a scripted model, and the stored records are compared exactly.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fake_ollama import Call
from number_reuse import give_numbers_again
from test_forget_questions import forget
from test_overlapping_turns import begin, say
from test_routine_chat import Home, home, sara, store
from test_taken_back import COFFEE, FORGET, KEEP, UNCLEAR, Weighing, after_restart, path, rows, slow
from test_turn_speakers import GUEST, Room, scene
from withdrawals import end

from pebbo.languages import Phrase, within
from pebbo.store import Person, Store
from pebbo.voice.assistant import FORGOT_TOO_LATE, told_later
from pebbo.voice.untold import Untold, untold_for

__all__ = ["home", "path", "sara", "slow", "store"]  # Fixtures.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

DE, EN = within(FORGOT_TOO_LATE, "de"), within(FORGOT_TOO_LATE, "en")
WEATHER = "Wie wird das Wetter morgen?"
# What is asked, and what the model makes of it. None of them names the fact in full.
VAGUE: list[tuple[str, list[Call]]] = [
    ("Vergiss das", [forget("zuletzt")]),
    ("Vergiss das mit dem Kaffee", [forget("Kaffee")]),
    ("Forget about the coffee", [forget(COFFEE)]),
    ("Forget that", []),
]


async def too_late(room: Room, slow: Weighing, text: str, *calls: Call, who: int = 0) -> None:
    """Sara, or ``who``, asks to forget something, and the conversation ends before the decision is in."""
    deciding = await begin(room, slow, who or room.sara.id, text, list(calls))
    room.end()
    room.context.set_messages([])
    deciding.set()
    await room.personal.wait_for_decisions()


async def answer(room: Room, who: int, text: str = WEATHER) -> list[str]:
    await say(room, who, text)
    return await room.acted()


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize(("text", "calls"), VAGUE)
def test_she_hears_once_that_nothing_was_deleted(
    slow: Weighing, path: Path, text: str, calls: list[Call], language: str
) -> None:
    before: dict[str, list[Any]] = {}
    said: list[list[str]] = []

    async def play(room: Room) -> None:
        room.state.language = language
        room.store.add_memory(room.sara.id, "fact", COFFEE)
        before.update(rows(path))
        await too_late(room, slow, text, *calls)
        said.extend([await answer(room, room.sara.id), await answer(room, room.sara.id)])

    room = scene(play, slow)
    assert said == [[within(FORGOT_TOO_LATE, language)], []]
    assert after_restart(room, path) == before


def test_neither_sentence_names_what_it_was_about() -> None:
    assert isinstance(FORGOT_TOO_LATE, Phrase) and DE and EN and DE != EN and "{" not in DE + EN


def test_nobody_else_hears_it(slow: Weighing) -> None:
    said: dict[str, list[str]] = {}

    async def play(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", COFFEE)
        await too_late(room, slow, *("Vergiss das", forget("zuletzt")))
        for name, who in (("guest", GUEST), ("alex", room.alex.id), ("unclear", UNCLEAR)):
            said[name] = await answer(room, who)
        said["sara"] = await answer(room, room.sara.id)

    scene(play, slow)
    assert said == {"guest": [], "alex": [], "unclear": [], "sara": [DE]}


@pytest.mark.parametrize("who", ["guest", "unclear"])
def test_a_voice_that_was_not_surely_hers_leaves_no_note(slow: Weighing, who: str) -> None:
    async def play(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", COFFEE)
        voice = GUEST if who == "guest" else UNCLEAR
        await too_late(room, slow, "Vergiss das", forget("zuletzt"), who=voice)
        assert await answer(room, room.sara.id) == []

    scene(play, slow)


@pytest.mark.parametrize("how", ["voice deleted", "voice paused", "removed", "number reused"])
def test_the_note_ends_with_the_voice(slow: Weighing, how: str) -> None:
    async def play(room: Room) -> None:
        sara = room.sara
        room.store.add_memory(sara.id, "fact", COFFEE)
        await too_late(room, slow, "Vergiss das", forget("zuletzt"))
        if how == "voice deleted":
            room.store.reset_voice(sara.id)
            room.voices.enrol(room.store, sara)
        elif how == "voice paused":
            end(room.store, sara, how)
            room.voices.enrol(room.store, sara)
        else:
            room.store.remove_person(room.alex.id)
            room.store.remove_person(sara.id)
            if how == "number reused":
                give_numbers_again(room.store)
                new = room.store.add_person("Mia", "adult")
                assert new.id == sara.id
                room.voices.enrol(room.store, new)
        assert await answer(room, sara.id) == []
        assert not untold_for(room.store)._not_done

    scene(play, slow)


@pytest.mark.parametrize("when", ["before the decision", "after it"])
def test_a_new_request_leaves_nothing_to_say_about_the_last(slow: Weighing, when: str) -> None:
    async def play(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", COFFEE)
        slow.scripts["Vergiss das mit dem Kaffee"] = ([forget("Kaffee")], None)
        ask = f"Soll ich «{COFFEE}» vergessen?"
        if when == "after it":
            await too_late(room, slow, "Vergiss das", forget("zuletzt"))
            assert await answer(room, room.sara.id, "Vergiss das mit dem Kaffee") == [ask]
        else:
            deciding = await begin(room, slow, room.sara.id, "Vergiss das", [forget("zuletzt")])
            room.end()
            room.context.set_messages([])
            await say(room, room.sara.id, "Vergiss das mit dem Kaffee")
            deciding.set()
            await room.personal.wait_for_decisions()
            await room.acted()
        assert await answer(room, room.sara.id) == []

    scene(play, slow)


@pytest.mark.parametrize("text", ["Vergiss das mit dem Kaffee", "Wie wird das Wetter?"])
def test_the_chat_drops_it_only_if_she_asks_again(home: Home, sara: Person, text: str) -> None:
    home.store.add_memory(sara.id, "fact", COFFEE)
    untold_for(home.store).not_done(sara, "forgot too late")
    calls = [forget("Kaffee")] if "Vergiss" in text else []
    assert "zu spät" not in home.phone(sara).says(text, *calls)
    assert bool(untold_for(home.store).take_not_done(sara)) is ("Vergiss" not in text)


def test_what_was_still_forgotten_is_said_instead(slow: Weighing) -> None:
    async def play(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", COFFEE)
        await too_late(room, slow, "Vergiss, dass ich Kaffee trinke", FORGET)
        assert COFFEE not in room.facts(room.sara)
        assert await answer(room, room.sara.id) == [told_later(["forgotten"])]

    scene(play, slow)


def test_another_request_leaves_no_note(slow: Weighing) -> None:
    async def play(room: Room) -> None:
        await too_late(room, slow, "Merk dir, dass ich Quittenmus mag", KEEP)
        assert await answer(room, room.sara.id) == [told_later(["remembered"])]

    scene(play, slow)


def test_a_request_she_took_back_leaves_no_note(slow: Weighing) -> None:
    async def play(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", COFFEE)
        text = "Vergiss, dass ich Kaffee trinke"
        deciding = await begin(room, slow, room.sara.id, text, [FORGET])
        await say(room, room.sara.id, "Nein, doch nicht")
        room.end()
        room.context.set_messages([])
        deciding.set()
        await room.personal.wait_for_decisions()
        assert COFFEE in room.facts(room.sara)
        assert await answer(room, room.sara.id) == []

    scene(play, slow)


def test_an_answer_that_was_cut_off_is_said_again(slow: Weighing) -> None:
    async def play(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", COFFEE)
        await too_late(room, slow, "Vergiss das", forget("zuletzt"))
        await say(room, room.sara.id, WEATHER)
        await room.personal.wait_for_decisions()  # Nobody has heard the answer when she goes on.
        assert await answer(room, room.sara.id, "Und wie wird es am Sonntag?") == [DE]
        assert await answer(room, room.sara.id) == []

    scene(play, slow)


def test_it_waits_while_she_is_leaving(slow: Weighing, monkeypatch: pytest.MonkeyPatch) -> None:
    async def play(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", COFFEE)
        await too_late(room, slow, "Vergiss das", forget("zuletzt"))
        with monkeypatch.context() as leaving:
            leaving.setattr(room.personal, "_leaving", lambda: True)
            assert await answer(room, room.sara.id, "Danke, tschüss Pebbo") == []
        assert await answer(room, room.sara.id) == [DE]

    scene(play, slow)


def test_the_note_is_gone_after_a_restart(slow: Weighing, path: Path) -> None:
    async def play(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", COFFEE)
        before = rows(path)
        await too_late(room, slow, "Vergiss das", forget("zuletzt"))
        assert untold_for(room.store)._not_done == {
            (room.sara.id, room.sara.voice_epoch): {"forgot too late"}
        }
        assert rows(path) == before

    room = scene(play, slow)
    after_restart(room, path)
    again = Store(path)
    assert untold_for(again) == Untold()
    again.close()
