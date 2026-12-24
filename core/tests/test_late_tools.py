"""Handoffs and routine drafts in a turn that is nobody's for sure, and after the conversation ended.

Both tools write something that outlasts the conversation, for the person who asked. So they go by
the voice of the very sentence, like the memory tools (decisions 111, 137 and 160). The other core
is a stand-in that only answers the pairing: nothing is sent anywhere. All people are synthetic.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from test_overlapping_turns import Slow, begin, say, slow
from test_profile_changes import WAYS, end
from test_turn_speakers import GUEST, TENNIS, Actions, Decisions, Room, decisions, scene

from pebbo.instances.api import register_handoff_tool
from pebbo.instances.peers import Peers
from pebbo.routines.storage import routine_book
from pebbo.store import Store
from pebbo.tools.registry import GUEST_UNKNOWN, VOICE_UNSURE, ToolContext, ToolRegistry

__all__ = ["decisions", "slow"]  # Fixtures.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

HOME = "http://192.168.51.10:8100"
WORK = "http://192.168.51.11:8100"
NOTE = "Morgen die Unterlagen für den Verein mitnehmen"
HANDOFF: Actions = [("prepare_handoff", {"to": "Home", "content": NOTE})]
ROUTINE: Actions = [
    (
        "teach_routine",
        {
            "name": "Morgen",
            "trigger": {"type": "time", "at": "07:00"},
            "actions": [{"type": "say", "text": "Heute Tennis"}],
        },
    )
]
ASKS = {
    "handoff": ("Gib das bitte nach Hause weiter", HANDOFF),
    "routine": ("Sag mir das jeden Morgen", ROUTINE),
}
PREPARED = "Die Übergabe an Home ist vorbereitet. Gib sie im Kontrollzentrum frei, dann schicke ich sie."


def the_other_core(url: str, body: dict[str, Any], token: str) -> dict[str, Any]:
    """Answers the pairing. A handoff is only prepared in these tests, so nothing else is sent."""
    assert url == f"{HOME}/api/peer/v2/pair" and not token and body["name"] == "Work"
    return {"token": "synthetic-token-of-the-other-core", "name": "Home"}


@pytest.fixture
def paired(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[Store, Peers]]:
    """Every room is a core that is paired with another one, so Pebbo can prepare handoffs."""
    pairings: dict[Store, Peers] = {}
    tools = Room._tools

    def with_handoffs(room: Room) -> ToolRegistry:
        registry = tools(room)
        if room.store not in pairings:
            pairings[room.store] = Peers(room.store, "Work", WORK, transport=the_other_core)
            pairings[room.store].connect(HOME, "synthetic-code")
        register_handoff_tool(registry, pairings[room.store])
        return registry

    monkeypatch.setattr(Room, "_tools", with_handoffs)
    yield pairings


def written(room: Room, paired: dict[Store, Peers]) -> tuple[list[tuple[str, str]], list[tuple[int, str]]]:
    """The handoffs and routines there are, with whom each is for."""
    handoffs = [(handoff.person_name, handoff.content) for handoff in paired[room.store].handoffs()]
    return handoffs, [(routine.person_id, routine.name) for routine in routine_book(room.store).routines()]


@pytest.mark.parametrize("what", ASKS)
def test_a_recognised_person_gets_their_handoff_and_their_draft(
    decisions: Decisions, paired: dict[Store, Peers], what: str
) -> None:
    async def talk(room: Room) -> None:
        text, actions = ASKS[what]
        said = await room.ask(room.alex.id, text, actions)
        handoffs, routines = written(room, paired)
        if what == "handoff":
            assert said == [PREPARED]
            assert (handoffs, routines) == ([("Alex", NOTE)], [])
        else:
            assert len(said) == 1 and said[0].startswith("Ich habe verstanden:")
            assert (handoffs, routines) == ([], [(room.alex.id, "Morgen")])

    scene(talk, decisions)


@pytest.mark.parametrize("why", ["too short", "unclear"])
@pytest.mark.parametrize("what", ASKS)
def test_a_turn_that_is_nobodys_for_sure_prepares_nothing(
    decisions: Decisions, paired: dict[Store, Peers], what: str, why: str
) -> None:
    """Pebbo still assumes that Sara speaks. Her voice was not surely heard in this sentence, so
    nothing is written for her, and Pebbo asks to hear it again."""

    async def talk(room: Room) -> None:
        text, actions = ASKS[what]
        await room.ask(room.sara.id, "Hallo Pebbo", [])
        if why == "unclear":
            room.voices.unclear.add(GUEST)
        seconds = 0.8 if why == "too short" else 1.5
        assert await room.ask(GUEST, text, actions, seconds=seconds) == [VOICE_UNSURE]
        assert room.state.person == room.sara and decisions.told[-1] == ("Gast", [])
        assert written(room, paired) == ([], []) and room.state.routines.question is None
        # Said again in a whole sentence, it is hers.
        room.silence += 6
        assert await room.ask(room.sara.id, text, actions, seconds=3.0)
        handoffs, routines = written(room, paired)
        assert [*handoffs, *routines] == [("Sara", NOTE) if what == "handoff" else (room.sara.id, "Morgen")]

    scene(talk, decisions)


@pytest.mark.parametrize("unsure", [True, False])
@pytest.mark.parametrize("what", ASKS)
def test_the_tools_themselves_refuse_a_voice_that_is_nobodys(
    decisions: Decisions, paired: dict[Store, Peers], what: str, unsure: bool
) -> None:
    """Without a conversation around it: the registry refuses before the tool runs, with the
    sentence for an unsure voice or the one for a guest."""
    room = Room(decisions)
    registry = room._tools()
    [(name, arguments)] = ASKS[what][1]
    context = ToolContext(room.store, None, room.state, unsure=unsure, origin="voice")
    result = asyncio.run(registry.call(name, arguments, context))
    assert (result.ok, result.outcome) == (False, "denied")
    assert result.say == (VOICE_UNSURE if unsure else GUEST_UNKNOWN)
    assert written(room, paired) == ([], [])


@pytest.mark.parametrize("then", ["alex", "the same person"])
def test_a_handoff_asked_for_before_the_end_is_prepared_for_the_person_who_asked(
    slow: Slow, paired: dict[Store, Peers], then: str
) -> None:
    """It was surely hers when she asked. It stays a draft that only the owner can release, it is
    hers alone, and nothing about it is said into the next conversation."""

    async def talk(room: Room) -> None:
        text, actions = ASKS["handoff"]
        deciding = await begin(room, slow, room.sara.id, text, actions)
        room.end()
        speaks = room.alex if then == "alex" else room.sara
        await say(room, speaks.id, TENNIS)
        room.frames.clear()
        deciding.set()
        assert await room.acted() == []
        assert written(room, paired) == ([("Sara", NOTE)], [])
        assert [handoff.status for handoff in paired[room.store].handoffs()] == ["pending"]

    scene(talk, slow)


@pytest.mark.parametrize("then", ["alex", "the same person"])
def test_a_routine_asked_for_before_the_end_is_not_drafted(
    slow: Slow, paired: dict[Store, Peers], then: str
) -> None:
    """A draft needs a yes in the same conversation. After the end nobody could give it, and the
    question must not reach whoever speaks next."""

    async def talk(room: Room) -> None:
        text, actions = ASKS["routine"]
        deciding = await begin(room, slow, room.sara.id, text, actions)
        [sentence] = room.state.sentences
        room.end()
        speaks = room.alex if then == "alex" else room.sara
        await say(room, speaks.id, TENNIS)
        room.frames.clear()
        deciding.set()
        assert await room.acted() == []
        assert written(room, paired) == ([], []) and room.state.routines.question is None
        assert sentence.settled is not None

    scene(talk, slow)


@pytest.mark.parametrize("ends_too", [False, True])
@pytest.mark.parametrize("how", WAYS)
@pytest.mark.parametrize("what", ASKS)
def test_nothing_is_prepared_for_a_voice_that_ended_while_pebbo_decided(
    slow: Slow, paired: dict[Store, Peers], what: str, how: str, ends_too: bool
) -> None:
    async def talk(room: Room) -> None:
        text, actions = ASKS[what]
        deciding = await begin(room, slow, room.alex.id, text, actions)
        if ends_too:
            room.end()
        end(room.store, room.alex, how)
        deciding.set()
        assert await room.acted() == []
        assert written(room, paired) == ([], []) and room.state.routines.question is None

    scene(talk, slow)
