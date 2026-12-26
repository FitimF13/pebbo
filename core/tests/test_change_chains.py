"""Several corrections of one fact, "the last one" and a voice that ends in between (decisions 111, 160).

Each sentence is decided on its own, so the corrections can overtake each other. Whatever the order,
one fact is left, a similar fact of the person stays, and nothing is done for a voice that is gone.
Only helpers that both sides have are used, so the file also runs without the sentences of a
conversation. All people are synthetic, and the models are stand-ins.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Sequence
from typing import Any

import pytest
from number_reuse import give_numbers_again
from test_fact_corrections import changed
from test_profile_changes import (
    CINNAMON,
    HONEY,
    MILK,
    NO_CINNAMON,
    PLAIN,
    SWEET,
    SWEET_TEA,
    fact,
)
from test_turn_speakers import TENNIS, Actions, Decisions, Room, decisions, scene
from withdrawals import WAYS, end

from pebbo.store import QUOTED_SUMMARY, Memory, Person
from pebbo.tools import builtin_tools
from pebbo.tools.memory import UNCLEAR_OLD_FACT
from pebbo.tools.registry import ToolContext
from pebbo.voice.assistant import ActionAgent, told_later

__all__ = ["decisions"]  # Fixture.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

LITTLE = "Trinkt Kaffee mit wenig Zucker"
MUCH = "Trinkt Kaffee mit viel Zucker"
PLAYS = "Spielt Tennis"
SAID = ("Ich trinke meinen Kaffee ohne Zucker", "Nein, mit wenig Zucker", "Doch lieber mit viel Zucker")
FORGET_IT = "Vergiss das bitte wieder."
# What the action agent names as the fact a correction replaces. It was shown the facts from before
# the sentence, so in decisions that overtake each other that is the first fact every time.
NAMING = ["what is stored", "what it was shown", "nothing"]
QUOTE = "Alex sagte: «Ich trinke Kaffee mit Zucker.»"


def corrections(naming: str) -> list[tuple[str, Actions]]:
    """Three sentences that each correct the coffee, with what the agent does for each."""
    before = (SWEET, PLAIN, LITTLE)
    names = {"what is stored": before, "what it was shown": (SWEET,) * 3, "nothing": ("",) * 3}[naming]
    new = (PLAIN, LITTLE, MUCH)
    return [(said, [fact(text, old)]) for said, text, old in zip(SAID, new, names, strict=True)]


@pytest.fixture
def done(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """One entry for each decision that is in, with all that followed from it."""
    finished: list[int] = []
    act = ActionAgent.act

    async def counted(agent: ActionAgent, *args: Any, **options: Any) -> Any:
        try:
            return await act(agent, *args, **options)
        finally:
            finished.append(1)

    monkeypatch.setattr(ActionAgent, "act", counted)
    return finished


async def taken_up(
    room: Room, decisions: Decisions, who: int, steps: Sequence[tuple[str, Actions]]
) -> list[threading.Event]:
    """Sentences said one after the other. Pebbo begins to decide on each and does nothing yet."""
    gates = []
    for text, actions in steps:
        told = len(decisions.told)
        gates.append(decisions.hold())
        decisions.next = list(actions)
        await room.speak(who)
        room.write(text)
        await room.handle()
        async with asyncio.timeout(5):
            while len(decisions.told) == told:
                await asyncio.sleep(0.01)
    return gates


async def carried_out(gate: threading.Event, done: list[int]) -> None:
    """Let one decision come in, and what follows from it happen, while others still wait."""
    count = len(done)
    gate.set()
    async with asyncio.timeout(5):
        while len(done) == count:
            await asyncio.sleep(0.01)


def coffee_and_tea(room: Room) -> None:
    for text in (SWEET_TEA, SWEET):
        room.store.add_memory(room.alex.id, "fact", text)


def shown(room: Room, person: Person) -> tuple[list[Memory], list[tuple[str, str]]]:
    """What the control centre shows of a number: the facts, and every quote with how it is used."""
    quotes = room.store.memories(person.id, kind="summary", limit=1000)
    return room.store.facts(person.id), sorted((quote.text, quote.source) for quote in quotes)


def nothing_changed_is_said(said: list[str]) -> bool:
    return not any("geändert:" in text or "gemerkt:" in text or "vergessen:" in text for text in said)


# Three corrections ---------------------------------------------------------------


@pytest.mark.parametrize("naming", ["what is stored", "nothing"])
def test_three_corrections_in_three_sentences_leave_one_fact(decisions: Decisions, naming: str) -> None:
    async def talk(room: Room) -> None:
        coffee_and_tea(room)
        steps = zip(corrections(naming), (SWEET, PLAIN, LITTLE), (PLAIN, LITTLE, MUCH), strict=True)
        for (text, actions), old, new in steps:
            say = changed(new, old if naming == "nothing" else "")
            assert await room.ask(room.alex.id, text, actions) == [say]
        assert sorted(room.facts(room.alex)) == sorted([MUCH, SWEET_TEA])

    scene(talk, decisions)


@pytest.mark.parametrize("naming", NAMING)
def test_three_corrections_in_one_decision_leave_what_it_does_not_call_outdated(
    decisions: Decisions, naming: str
) -> None:
    """What one decision remembers may all be true. A fact of its own goes only for a call that gives
    its very text (decision 148). The first fact and nothing else goes in every case."""

    async def talk(room: Room) -> None:
        coffee_and_tea(room)
        all_three = [action for _said, actions in corrections(naming) for action in actions]
        said = await room.ask(room.alex.id, " ".join(SAID), all_three)
        if naming == "what is stored":
            assert sorted(room.facts(room.alex)) == sorted([MUCH, SWEET_TEA])
            assert said and said[-1].endswith(f"Alles klar, geändert: {MUCH}.")
        else:
            assert sorted(room.facts(room.alex)) == sorted([PLAIN, LITTLE, MUCH, SWEET_TEA])
            told = [changed(PLAIN, SWEET if naming == "nothing" else "")]
            assert said == [" ".join(told + [f"Hab ich mir gemerkt: {text}." for text in (LITTLE, MUCH)])]

    scene(talk, decisions)


@pytest.mark.parametrize("naming", NAMING)
def test_three_corrections_that_overtake_each_other_leave_one_fact(
    decisions: Decisions, done: list[int], naming: str
) -> None:
    """Every decision is begun before anything is done for the first, as with a slow model."""

    async def talk(room: Room) -> None:
        coffee_and_tea(room)
        gates = await taken_up(room, decisions, room.alex.id, corrections(naming))
        for name, known in decisions.told:
            assert name == "Alex" and SWEET in known and PLAIN not in known, "shown the first fact only"
        for gate, new in zip(gates, (PLAIN, LITTLE, MUCH), strict=True):
            await carried_out(gate, done)
            assert sorted(room.facts(room.alex)) == sorted([new, SWEET_TEA])
        assert any(MUCH in text for text in await room.acted())

    scene(talk, decisions)


@pytest.mark.parametrize("naming", NAMING)
@pytest.mark.parametrize("change", ["edited", "deleted", "reused"])
def test_a_chain_ends_where_someone_else_changed_the_fact(
    decisions: Decisions, done: list[int], change: str, naming: str
) -> None:
    """The first correction is the conversation's own. What the control centre makes of it is not,
    and neither that nor the similar fact next to it is replaced. A name that no fact ever had
    changes nothing: that new fact is kept beside the others (decision 148)."""

    async def talk(room: Room) -> None:
        store = room.store
        coffee_and_tea(room)
        gates = await taken_up(room, decisions, room.alex.id, corrections(naming))
        await carried_out(gates[0], done)
        own = store.facts(room.alex.id)[0]
        assert own.text == PLAIN
        if change == "edited":
            store.update_memory(own.id, MILK)
        else:
            assert store.delete_memory(own.id)
            if change == "reused":
                give_numbers_again(store, "memories", own.id)
                assert store.add_memory(room.alex.id, "fact", SWEET).id == own.id
        before = store.facts(room.alex.id)
        await carried_out(gates[1], done)
        assert store.facts(room.alex.id) == before
        await carried_out(gates[2], done)
        note = f"{told_later(['changed'])} "  # Of the first, which nobody heard.
        said = [text.removeprefix(note) for text in await room.acted()]
        said = [text for text in said if PLAIN not in text]
        if naming == "what is stored":
            # The third correction names what the second one never got to store.
            beside, *others = store.facts(room.alex.id)
            assert beside.text == MUCH and others == before
            assert said == [f"Hab ich mir gemerkt: {MUCH}. {UNCLEAR_OLD_FACT}"]
        else:
            assert store.facts(room.alex.id) == before
            assert nothing_changed_is_said(said)

    scene(talk, decisions)


@pytest.mark.parametrize("naming", NAMING)
@pytest.mark.parametrize("how", ["removed", "voice reset", "voice off", "voice paused"])
def test_a_chain_goes_on_when_someone_else_is_removed(
    decisions: Decisions, done: list[int], how: str, naming: str
) -> None:
    async def talk(room: Room) -> None:
        coffee_and_tea(room)
        steps = corrections(naming)
        await room.ask(room.sara.id, TENNIS, [])  # She takes part, so Pebbo notices that she is gone.
        room.silence += 6
        gates = await taken_up(room, decisions, room.alex.id, steps[:1])
        end(room.store, room.sara, how)
        gates += await taken_up(room, decisions, room.alex.id, steps[1:])
        for gate in gates:
            await carried_out(gate, done)
        assert sorted(room.facts(room.alex)) == sorted([MUCH, SWEET_TEA])

    scene(talk, decisions)


# A fact that was forgotten ---------------------------------------------------------

SPICED: list[tuple[str, Actions]] = [
    ("Ich trinke meinen Kaffee ohne Zimt", [fact(NO_CINNAMON, CINNAMON)]),
    ("Vergiss das mit dem Honig", [("forget", {"what": "Honig"})]),
    ("Ich trinke Kaffee mit Milch", [fact(MILK)]),
]


@pytest.mark.parametrize("how", ["one decision", "overtaking each other"])
def test_a_forgotten_fact_stays_protected_after_another_one_was_replaced(
    decisions: Decisions, done: list[int], how: str
) -> None:
    """Cinnamon, honey and sugar. Without the cinnamon, forget the honey, with milk. The milk is
    about the honey that was forgotten, so the sugar stays, and the replaced cinnamon is out of the
    question. The sentences of the conversation and its list of changes say the same."""

    async def talk(room: Room) -> None:
        for text in (CINNAMON, HONEY, SWEET):
            room.store.add_memory(room.alex.id, "fact", text)
        if how == "one decision":
            said = ". ".join(text for text, _actions in SPICED)
            await room.ask(room.alex.id, said, [action for _text, actions in SPICED for action in actions])
        else:
            gates = await taken_up(room, decisions, room.alex.id, SPICED)
            for _name, known in decisions.told:
                assert {CINNAMON, HONEY, SWEET} <= set(known), "each was shown the first three facts"
            for gate in gates:
                await carried_out(gate, done)
            await room.acted()
        assert sorted(room.facts(room.alex)) == sorted([NO_CINNAMON, SWEET, MILK])
        stored = [change.stored for change in room.state.memory_changes if change.stored is not None]
        noted = [memory for sentence in room.state.sentences for memory in sentence.memories]
        assert noted == stored and [memory.text for memory in stored] == [NO_CINNAMON, MILK]
        gone = [change.removed.text for change in room.state.memory_changes if change.removed is not None]
        assert gone == [CINNAMON, HONEY]
        # So both agree on what "the last one" is.
        again = await room.ask(room.alex.id, FORGET_IT, [("forget", {"what": "zuletzt"})])
        assert again == [f"Soll ich «{MILK}» vergessen?"]
        await room.agree_to_forget(room.alex.id, MILK)
        assert sorted(room.facts(room.alex)) == sorted([NO_CINNAMON, SWEET])

    scene(talk, decisions)


# "The last one" ------------------------------------------------------------------


@pytest.mark.parametrize("order", ["as said", "request first"])
def test_the_last_one_after_a_correction_is_the_corrected_fact_or_nothing(
    decisions: Decisions, done: list[int], order: str
) -> None:
    """Said in this order: tennis, coffee with sugar, no, without sugar, forget that again. The
    request means the coffee. While the coffee is still being decided on, nothing older is meant."""

    async def talk(room: Room) -> None:
        await room.ask(room.alex.id, TENNIS, [fact(PLAYS)])
        steps: list[tuple[str, Actions]] = [
            ("Ich trinke meinen Kaffee mit Zucker", [fact(SWEET)]),
            ("Nein, ohne Zucker", [fact(PLAIN, SWEET)]),
            (FORGET_IT, [("forget", {"what": "zuletzt"})]),
        ]
        coffee, correction, request = await taken_up(room, decisions, room.alex.id, steps)
        if order == "as said":
            for gate in (coffee, correction, request):
                await carried_out(gate, done)
            assert (await room.acted())[-1].endswith(f"Soll ich «{PLAIN}» vergessen?")
            assert room.facts(room.alex) == [PLAIN, PLAYS]
            await room.agree_to_forget(room.alex.id, PLAIN)
            assert room.facts(room.alex) == [PLAYS]
        else:
            await carried_out(request, done)
            assert room.facts(room.alex) == [PLAYS], "said before the coffee, and not meant"
            for gate in (coffee, correction):
                await carried_out(gate, done)
            assert room.facts(room.alex) == [PLAIN, PLAYS]
            assert not any("vergessen:" in text for text in await room.acted())

    scene(talk, decisions)


# A voice that ends in between ------------------------------------------------------


@pytest.mark.parametrize("naming", NAMING)
@pytest.mark.parametrize("how", WAYS)
def test_a_chain_ends_with_the_voice_that_began_it(
    decisions: Decisions, done: list[int], how: str, naming: str
) -> None:
    async def talk(room: Room) -> None:
        store = room.store
        coffee_and_tea(room)
        store.add_memory(room.alex.id, "summary", QUOTE, source=QUOTED_SUMMARY)
        gates = await taken_up(room, decisions, room.alex.id, corrections(naming))
        await carried_out(gates[0], done)
        now = end(store, room.alex, how)
        if how == "replaced":
            assert now is not None
            coffee_and_tea(room)  # The same number and the same words, but someone else's.
            store.add_memory(now.id, "summary", QUOTE, source=QUOTED_SUMMARY)
        # Ending the right changes nothing that is shown: the facts stay as they were corrected.
        before = shown(room, room.alex)
        if how not in ("replaced", "removed"):
            assert [memory.text for memory in before[0]] == [PLAIN, SWEET_TEA]
        for gate in gates[1:]:
            await carried_out(gate, done)
            assert shown(room, room.alex) == before
        assert nothing_changed_is_said([text for text in await room.acted() if PLAIN not in text])

    scene(talk, decisions)


@pytest.mark.parametrize("named", [False, True])
@pytest.mark.parametrize("how", WAYS)
def test_the_right_and_what_is_shown_are_checked_apart(how: str, named: bool) -> None:
    """Without a conversation around it: the tool itself refuses once the voice is gone, says
    nothing, and leaves what the control centre shows as it is."""
    room = Room()
    store, registry = room.store, builtin_tools()
    coffee_and_tea(room)
    store.add_memory(room.alex.id, "summary", QUOTE, source=QUOTED_SUMMARY)
    alex = room.alex

    def allowed() -> bool:
        return store.voice_epoch(alex.id) == alex.voice_epoch

    context = ToolContext(store, alex, room.state, origin="voice", allowed=allowed)
    context.facts_at_decision = store.facts(alex.id)
    assert asyncio.run(registry.call(*fact(PLAIN, SWEET), context)).ok
    end(store, alex, how)
    before = shown(room, alex)
    calls: Actions = [fact(LITTLE, SWEET if named else ""), ("forget", {"what": "Kaffee"})]
    for name, arguments in calls:
        result = asyncio.run(registry.call(name, arguments, context))
        assert (result.ok, result.say) == (False, "") and not context.stands()
        assert shown(room, alex) == before
