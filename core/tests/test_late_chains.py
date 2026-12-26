"""Several requests about one fact whose decisions outlast their conversation (decisions 111, 160).

What was surely asked before the end still counts, for the person who asked, with the facts and
quotes of then and with what that conversation itself changed since. The next conversation keeps
what is its own. All people are synthetic, and the models are stand-ins.
"""

from __future__ import annotations

import pytest
from test_change_chains import LITTLE, MUCH, NAMING, PLAYS, SPICED, corrections, shown
from test_late_requests import COFFEE, QUOTE, back, keep, kept
from test_overlapping_turns import FORGET_IT, Slow, agree, begin, decided, forget, remember, say, slow
from test_profile_changes import CINNAMON, HONEY, MILK, NO_CINNAMON, PLAIN, SWEET, fact
from test_turn_speakers import DENTIST, SEASIDE, TENNIS, Actions, Room, scene
from withdrawals import WAYS

from pebbo.store import QUOTED_SUMMARY, WITHDRAWN_SUMMARY
from pebbo.voice.assistant import FORGOT_TOO_LATE

__all__ = ["slow"]  # Fixture.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

LATER = QUOTE.format("Sara").replace("Ich trinke", "Auch heute trinke ich")
CAKE = "Mag Kaffeekuchen"


def next_conversation(room: Room) -> None:
    """What Sara gets after the end: it belongs to a conversation of its own."""
    room.store.add_memory(room.sara.id, "summary", LATER, source=QUOTED_SUMMARY)
    room.store.add_memory(room.sara.id, "fact", CAKE)


@pytest.mark.parametrize("first", ["after the end", "before the end"])
@pytest.mark.parametrize("then", ["alex", "the same person"])
@pytest.mark.parametrize("naming", NAMING)
def test_three_corrections_from_before_the_end_leave_one_fact(
    slow: Slow, naming: str, then: str, first: str
) -> None:
    async def talk(room: Room) -> None:
        keep(room, room.sara)
        alex = keep(room, room.alex)
        steps = corrections(naming)
        gates = [await begin(room, slow, room.sara.id, text, actions) for text, actions in steps]
        if first == "before the end":
            await decided(slow, gates.pop(0))
        room.end()
        speaks = room.alex if then == "alex" else room.sara
        await say(room, speaks.id, TENNIS)
        next_conversation(room)
        for gate in gates:
            await decided(slow, gate)
        await room.personal.wait_for_decisions()
        turn = room.state.turns[-1]
        assert not turn.forgets and not turn.corrected, "the turn of the next conversation"
        assert set(room.facts(room.sara)) == {DENTIST, CAKE, MUCH}
        # Only the quote that repeats the old fact is no longer used. It is still shown.
        assert set(room.quotes(room.sara)) == {LATER, SEASIDE}
        _facts, quotes = shown(room, room.sara)
        assert (QUOTE.format("Sara"), WITHDRAWN_SUMMARY) in quotes
        assert kept(room, room.alex) == alex
        room.end()
        assert f"{speaks.name} sagte: «{TENNIS}»" in room.quotes(speaks)

    scene(talk, slow)


def test_a_forgotten_fact_stays_protected_also_after_the_end(slow: Slow) -> None:
    """Without the cinnamon, forget the honey, with milk, all asked before the end and decided after
    it. The milk is still about the honey, so the sugar stays (see ``test_change_chains``)."""

    async def talk(room: Room) -> None:
        for text in (CINNAMON, HONEY, SWEET):
            room.store.add_memory(room.sara.id, "fact", text)
        gates = [await begin(room, slow, room.sara.id, text, actions) for text, actions in SPICED]
        room.end()
        await say(room, room.alex.id, TENNIS)
        next_conversation(room)
        for gate in gates:
            await decided(slow, gate)
        await room.personal.wait_for_decisions()
        assert set(room.facts(room.sara)) == {DENTIST, CAKE, NO_CINNAMON, SWEET, MILK}
        assert room.facts(room.alex) == [] and not room.state.turns[-1].forgets

    scene(talk, slow)


@pytest.mark.parametrize("order", ["as said", "correction first"])
def test_a_fact_and_its_correction_from_before_the_end_leave_the_correction(slow: Slow, order: str) -> None:
    """What was said first is overtaken. It never stays in place of its correction."""

    async def talk(room: Room) -> None:
        first = await begin(room, slow, room.sara.id, "Ich trinke meinen Kaffee mit Zucker", [fact(SWEET)])
        second = await begin(room, slow, room.sara.id, "Nein, ohne Zucker", [fact(PLAIN, SWEET)])
        room.end()
        await say(room, room.alex.id, TENNIS)
        for gate in (first, second) if order == "as said" else (second, first):
            await decided(slow, gate)
        await room.personal.wait_for_decisions()
        assert set(room.facts(room.sara)) == {DENTIST, PLAIN}
        assert room.facts(room.alex) == []

    scene(talk, slow)


@pytest.mark.parametrize("order", ["as said", "request first"])
def test_an_explicit_request_and_a_correction_from_before_the_end(slow: Slow, order: str) -> None:
    """ "Ohne Zucker" and then "Vergiss, dass ich Kaffee ohne Zucker trinke". In the order they were said
    the coffee is gone. The other way round the request cannot know what the open sentence stores, so it
    stays. Either way the quotes of then are given up, and those of the next conversation stay."""

    async def talk(room: Room) -> None:
        keep(room, room.sara)
        text, actions = corrections("what it was shown")[0]
        correction = await begin(room, slow, room.sara.id, text, actions)
        text = "Vergiss, dass ich Kaffee ohne Zucker trinke"
        request = await begin(room, slow, room.sara.id, text, forget(COFFEE))
        room.end()
        await say(room, room.alex.id, TENNIS)
        next_conversation(room)
        for gate in (correction, request) if order == "as said" else (request, correction):
            await decided(slow, gate)
        await room.personal.wait_for_decisions()
        coffee = [] if order == "as said" else [PLAIN]
        assert set(room.facts(room.sara)) == {DENTIST, CAKE, *coffee}
        assert room.quotes(room.sara) == [LATER]
        _facts, quotes = shown(room, room.sara)
        assert {source for _text, source in quotes} == {QUOTED_SUMMARY, WITHDRAWN_SUMMARY}
        assert not room.state.turns[-1].forgets

    scene(talk, slow)


def test_the_last_one_from_before_the_end_deletes_nothing(slow: Slow) -> None:
    """Whether "das" still means the same after the end is not sure. Nothing older, nothing of the
    same conversation and nothing newer goes. A request that names the fact in full does work."""

    async def talk(room: Room) -> None:
        await remember(room, slow, room.sara.id, PLAYS)
        coffee = await begin(room, slow, room.sara.id, "Ich trinke meinen Kaffee mit Zucker", [fact(SWEET)])
        request = await begin(room, slow, room.sara.id, FORGET_IT, forget("zuletzt"))
        text = "Vergiss, dass ich Kaffee mit Zucker trinke"
        named = await begin(room, slow, room.sara.id, text, forget(SWEET))
        room.end()
        await say(room, room.alex.id, TENNIS)
        next_conversation(room)
        room.frames.clear()
        for gate in (coffee, request):
            await decided(slow, gate)
        assert set(room.facts(room.sara)) == {DENTIST, PLAYS, SWEET, CAKE}
        await decided(slow, named)
        # Nothing about it is said into the next conversation.
        assert await room.acted() == []
        assert set(room.facts(room.sara)) == {DENTIST, PLAYS, CAKE}

    scene(talk, slow)


@pytest.mark.parametrize("then", ["alex", "the same person"])
def test_a_bare_request_decided_after_the_end_keeps_the_fact_and_only_she_hears_so(
    slow: Slow, then: str
) -> None:
    """The fact was stored before, only the request was still open. It stays, and only she is told
    that nothing was deleted (docs/forgetting.md). The quotes of then are given up all the same. Named,
    it can go later."""

    async def talk(room: Room) -> None:
        await remember(room, slow, room.sara.id, "Mag Tee")
        assert SEASIDE in room.quotes(room.sara)
        request = await begin(room, slow, room.sara.id, FORGET_IT, forget("zuletzt"))
        room.end()
        speaks = room.alex if then == "alex" else room.sara
        await say(room, speaks.id, TENNIS)
        room.frames.clear()
        await decided(slow, request)
        # Which answer is the first one after the late decision depends on the timing. It is said once.
        said = await room.acted()
        await say(room, speaks.id, "Wie wird das Wetter morgen?")
        said += await room.acted()
        assert said == ([] if then == "alex" else [FORGOT_TOO_LATE["de"]])
        assert set(room.facts(room.sara)) == {DENTIST, "Mag Tee"}
        assert SEASIDE not in room.quotes(room.sara)
        slow.scripts["Vergiss das mit dem Tee"] = (forget("Mag Tee"), None)
        await say(room, room.sara.id, "Vergiss das mit dem Tee", 4.0)
        assert await room.acted() == ["Soll ich «Mag Tee» vergessen?"]
        assert await agree(room, slow, "Mag Tee") == ["Okay, vergessen: Mag Tee."]
        assert room.facts(room.sara) == [DENTIST]

    scene(talk, slow)


@pytest.mark.parametrize("ends_too", [False, True])
@pytest.mark.parametrize("how", WAYS)
def test_a_chain_ends_with_its_voice_after_the_conversation_too(slow: Slow, how: str, ends_too: bool) -> None:
    async def talk(room: Room) -> None:
        keep(room, room.alex)
        steps: list[tuple[str, Actions]] = [
            *corrections("what it was shown")[:2],
            ("Vergiss das mit dem Kaffee", forget(COFFEE)),
        ]
        gates = [await begin(room, slow, room.alex.id, text, actions) for text, actions in steps]
        await decided(slow, gates[0])
        assert room.facts(room.alex) == [PLAIN]
        if ends_too:
            room.end()
        now = back(room, room.alex, how)
        before = keep(room, now)
        was_shown = shown(room, now)
        for gate in gates[1:]:
            await decided(slow, gate)
        assert await room.acted() == []
        assert kept(room, now) == before and shown(room, now) == was_shown
        assert LITTLE not in room.facts(now)

    scene(talk, slow)
