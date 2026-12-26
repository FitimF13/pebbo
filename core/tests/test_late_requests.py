"""Requests about memory that are late: the words, the decision, or both (decisions 111 and 160).

Words left over from a conversation that ended change nothing for whoever speaks next, also if a
number belongs to someone else by then. A request that was surely recognised before the end still
counts, but only for its own person and for what there was then. All people are synthetic, and
the models are stand-ins.
"""

from __future__ import annotations

from typing import Any

import pytest
from number_reuse import give_numbers_again
from pipecat.frames.frames import STTMetadataFrame
from test_overlapping_turns import FORGET_IT, OLD, Slow, agree, begin, forget, remember, say, slow
from test_turn_order import WINDOW, LiveRoom, asks_again, ends, live, patient
from test_turn_speakers import (
    DENTIST,
    GUEST,
    SEASIDE,
    TENNIS,
    Actions,
    Decisions,
    Room,
    decisions,
    scene,
)
from withdrawals import WAYS, end

from pebbo.store import QUOTED_SUMMARY, Memory, Person
from pebbo.tools.memory import NOTHING_FORGOTTEN, ONE_AT_A_TIME
from pebbo.tools.registry import VOICE_UNSURE

__all__ = ["decisions", "patient", "slow"]  # Fixtures.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

COFFEE = "Trinkt Kaffee mit Zucker"
QUOTE = "{} sagte: «Ich trinke Kaffee mit Zucker.»"
NOT_CLEAR = f"{NOTHING_FORGOTTEN} {ONE_AT_A_TIME}"


def back(room: Room, person: Person, how: str) -> Person:
    """Remove a person or their voice, and give the number a voice again. Returns who has it now."""
    give_numbers_again(room.store)
    now = end(room.store, person, how) or room.store.add_person("Mia", "adult")
    assert now.id == person.id
    return room.voices.enrol(room.store, now)


def keep(room: Room, person: Person) -> tuple[list[Memory], list[str]]:
    """Give the person a fact and a quote that the requests below fit. Returns all they have."""
    room.store.add_memory(person.id, "fact", COFFEE)
    room.store.add_memory(person.id, "summary", QUOTE.format(person.name), source=QUOTED_SUMMARY)
    return kept(room, person)


def kept(room: Room, person: Person) -> tuple[list[Memory], list[str]]:
    return room.store.facts(person.id), sorted(room.quotes(person))


# Words left over -------------------------------------------------------------


@pytest.mark.usefixtures("patient")
@pytest.mark.parametrize("change", ["nobody", *WAYS])
@pytest.mark.parametrize("how", ["stop", "sleep", "silence"])
@pytest.mark.parametrize(
    ("late", "actions"),
    [
        ("Hey Pebbo, vergiss das bitte", forget("zuletzt")),
        ("Hey Pebbo, das mit dem Kaffee soll weg", forget(COFFEE)),
        ("Hey Pebbo, ich trinke keinen Kaffee mehr", forget(COFFEE)),
        (
            "Hey Pebbo, nein, ich trinke Kaffee ohne Zucker",
            [("remember", {"text": "Trinkt Kaffee ohne Zucker", "explicit": True, "replaces": COFFEE})],
        ),
    ],
)
def test_late_words_change_nothing_for_whoever_has_the_number_now(
    decisions: Decisions, late: str, actions: Actions, how: str, change: str
) -> None:
    async def talk(room: LiveRoom) -> None:
        await room.worker.queue_frames([STTMetadataFrame("speech", ttfs_p99_latency=WINDOW)])
        await room.says(room.alex.id, "Hey Pebbo, wie geht es dir?")
        await ends(room, how, room.alex.id)
        now = room.alex if change == "nobody" else back(room, room.alex, change)
        before = keep(room, now)
        decisions.next = list(actions)
        await room.hear(now.id, 2.0)
        await room.understand(late, latest=False)
        await room.understand("Sag mal")
        asks_again(room, f"{late} Sag mal")
        assert kept(room, now) == before
        await room.says(now.id, TENNIS, 3.0)
        assert decisions.told[-1][0] == now.name and room.model.sent[-1][1:] == [TENNIS]
        # Nobody had Pebbo remember anything in this conversation, so "das" means nothing.
        decisions.next = forget("zuletzt")
        await room.says(now.id, "Was meinst du, regnet es heute noch?", 3.0)
        room.end()
        facts, quotes = before
        assert kept(room, now) == (facts, sorted([*quotes, *room.quotes(now)[:1]]))
        assert any(TENNIS in quote for quote in room.quotes(now)), "what they said is still kept"

    live(decisions, talk)


def test_after_a_late_text_of_someone_else_das_is_not_certain(decisions: Decisions) -> None:
    async def talk(room: Room) -> None:
        store: Actions = [("remember", {"text": OLD, "explicit": True})]
        await room.ask(room.sara.id, "Merk dir, dass ich Kaffee mag", store)
        assert OLD in room.facts(room.sara)
        await room.speak(GUEST)
        await room.speak(room.sara.id)  # Before the guest's words are known.
        room.state.words_arrived(TENNIS, False)
        room.context.add_message({"role": "user", "content": TENNIS})
        await room.handle()
        await room.acted()
        await room.answer()
        # Her own voice is the guess, but the words may be the guest's.
        for expected in (VOICE_UNSURE, NOT_CLEAR):
            decisions.next = forget("zuletzt")
            if expected is NOT_CLEAR:  # Said again, it is surely hers. Still a guest spoke in between.
                room.silence += 6
                await room.speak(room.sara.id)
            room.write(FORGET_IT)
            await room.handle()
            assert await room.acted() == [expected]
            await room.answer()
        assert set(room.facts(room.sara)) == {DENTIST, OLD}

    scene(talk, decisions)


# What "das" means once a voice is gone ----------------------------------------


@pytest.mark.parametrize("what", ["zuletzt", OLD])
@pytest.mark.parametrize("how", WAYS)
def test_das_does_not_reach_back_beyond_a_deleted_voice(decisions: Decisions, how: str, what: str) -> None:
    async def talk(room: Room) -> None:
        store: Actions = [("remember", {"text": OLD, "explicit": True})]
        await room.ask(room.sara.id, "Merk dir, dass ich Kaffee mag", store)
        await room.ask(room.alex.id, "Merk dir, dass ich Kaffee mag", store)
        now = back(room, room.alex, how)
        if how in ("replaced", "removed"):
            # The same number, words and perhaps even the number of the fact.
            room.store.add_memory(now.id, "fact", OLD)
        before = room.store.facts(now.id)
        assert await room.ask(now.id, FORGET_IT, forget(what), 4.0) == [NOT_CLEAR]
        assert room.store.facts(now.id) == before and OLD in room.facts(room.sara)
        # Named in a new sentence, it is a request of its own.
        said = await room.ask(now.id, "Vergiss das mit dem Kaffee", forget(OLD), 4.0)
        assert said == [f"Soll ich «{OLD}» vergessen?"]
        await room.agree_to_forget(now.id, OLD)
        assert room.facts(now) == [] and OLD in room.facts(room.sara)

    scene(talk, decisions)


@pytest.mark.parametrize("deleted", ["before the end", "after the end"])
@pytest.mark.parametrize("how", WAYS)
def test_an_open_sentence_of_a_deleted_voice_is_nobodys_in_the_next_conversation(
    slow: Slow, how: str, deleted: str
) -> None:
    async def talk(room: Room) -> None:
        tea = await begin(
            room, slow, room.alex.id, "Merk dir Tee", [("remember", {"text": "Mag Tee", "explicit": True})]
        )
        if deleted == "after the end":
            room.end()
        now = back(room, room.alex, how)
        await say(room, room.sara.id, TENNIS)  # Pebbo notices here at the latest.
        if deleted == "before the end":
            room.end()
        assert all(sentence.person_id != now.id for sentence in room.state.sentences)
        await remember(room, slow, now.id, OLD)
        # Nothing of the old voice stands between: this is surely the last thing they said.
        slow.scripts[FORGET_IT] = (forget("zuletzt"), None)
        await say(room, now.id, FORGET_IT)
        tea.set()
        await room.personal.wait_for_decisions()
        assert room.facts(now) == [OLD] and f"Soll ich «{OLD}» vergessen?" in await room.acted()
        await agree(room, slow, OLD, now)
        assert room.facts(now) == []

    scene(talk, slow)


# Decisions that outlast their conversation -------------------------------------


NEW = "Trinkt Kaffee ohne Zucker"
ONLY_A_TOPIC = "Vergiss das mit dem Kaffee"
CORRECT: Actions = [("remember", {"text": NEW, "explicit": True, "replaces": COFFEE})]


@pytest.mark.parametrize("then", ["alex", "the same person"])
@pytest.mark.parametrize(
    ("text", "actions"),
    [
        ("Vergiss, dass ich Kaffee mit Zucker trinke", forget(COFFEE)),
        # Pebbo would ask which fact is meant, but nobody is there to say yes.
        (ONLY_A_TOPIC, forget(COFFEE)),
        ("Ich trinke Kaffee jetzt ohne Zucker", CORRECT),
    ],
)
def test_a_request_from_before_the_end_counts_only_for_its_person_and_what_there_was(
    slow: Slow, text: str, actions: Actions, then: str
) -> None:
    async def talk(room: Room) -> None:
        keep(room, room.sara)
        alex = keep(room, room.alex)
        deciding = await begin(room, slow, room.sara.id, text, actions)
        room.end()
        speaks = room.alex if then == "alex" else room.sara
        await say(room, speaks.id, TENNIS)
        # Stored after the end, in a conversation of its own.
        later = QUOTE.format("Sara").replace("Ich trinke", "Auch heute trinke ich")
        room.store.add_memory(room.sara.id, "summary", later, source=QUOTED_SUMMARY)
        tea = room.store.add_memory(room.sara.id, "fact", "Mag Kaffeekuchen")
        deciding.set()
        await room.personal.wait_for_decisions()
        turn = room.state.turns[-1]
        assert not turn.forgets and not turn.corrected
        left = [NEW] if actions is CORRECT else [COFFEE] if text == ONLY_A_TOPIC else []
        assert set(room.facts(room.sara)) == {DENTIST, tea.text, *left}
        assert room.state.routines.question is None
        # A correction takes only the quotes along that repeat the old fact.
        assert set(room.quotes(room.sara)) == {later, *([SEASIDE] if actions is CORRECT else [])}
        assert kept(room, room.alex) == alex
        room.end()
        assert f"{speaks.name} sagte: «{TENNIS}»" in room.quotes(speaks)

    scene(talk, slow)


@pytest.mark.parametrize("ends_too", [False, True])
@pytest.mark.parametrize("how", WAYS)
@pytest.mark.parametrize("actions", [forget(COFFEE), CORRECT])
def test_a_request_ends_with_the_voice_that_made_it(
    slow: Slow, actions: Actions, how: str, ends_too: bool
) -> None:
    async def talk(room: Room) -> None:
        keep(room, room.alex)
        deciding = await begin(room, slow, room.alex.id, "Vergiss das mit dem Kaffee", actions)
        [sentence] = room.state.sentences
        if ends_too:
            room.end()
        now = back(room, room.alex, how)
        before = keep(room, now)
        deciding.set()
        assert await room.acted() == []
        assert kept(room, now) == before
        assert sentence.settled is not None and sentence.failed

    scene(talk, slow)


def test_a_right_that_ended_before_the_decision_leaves_no_open_sentence(decisions: Decisions) -> None:
    async def talk(room: Room) -> None:
        decisions.next = forget(COFFEE)
        keep(room, room.alex)
        await room.speak(room.alex.id)
        room.write("Vergiss das mit dem Kaffee")
        await room.handle()  # The task has not run yet.
        [sentence] = room.state.sentences
        room.store.reset_voice(room.alex.id)
        assert await room.acted() == [] and decisions.told == []
        assert sentence.settled is not None and sentence.failed
        assert COFFEE in room.facts(room.alex)

    scene(talk, decisions)


def test_a_conversation_that_ended_before_the_decision_leaves_no_open_sentence(
    decisions: Decisions, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def talk(room: Room) -> None:
        source_context = room.personal._agent.source_context

        async def end_first(person: Person | None) -> list[str]:
            if not room.state.conversation:
                room.end()
            return await source_context(person)

        monkeypatch.setattr(room.personal._agent, "source_context", end_first)
        await room.speak(room.sara.id)
        room.write("Merk dir, dass ich Kaffee mag")
        await room.handle()
        [sentence] = room.state.sentences
        await room.personal.wait_for_decisions()
        assert decisions.told == [] and sentence.settled is not None and sentence.failed

    scene(talk, decisions)


# Two calls for one correction --------------------------------------------------


@pytest.mark.parametrize(
    ("text", "say"),
    [
        # Nobody asked to delete it. The fact is replaced, and Pebbo says only that.
        ("Ich trinke den Kaffee jetzt ohne Zucker", f"Alles klar, geändert: {NEW}."),
        ("Vergiss das mit dem Kaffee, ich trinke ihn ohne Zucker", f"Alles klar, geändert: {NEW}."),
    ],
)
def test_a_correction_in_two_calls_is_said_as_one(decisions: Decisions, text: str, say: str) -> None:
    async def talk(room: Room) -> None:
        keep(room, room.alex)
        calls: list[tuple[str, dict[str, Any]]] = [*forget("Kaffee"), ("remember", CORRECT[0][1])]
        assert await room.ask(room.alex.id, text, calls) == [say]
        assert room.facts(room.alex) == [NEW] and room.quotes(room.alex) == []

    scene(talk, decisions)


def test_a_refusal_about_something_else_is_still_said(decisions: Decisions) -> None:
    async def talk(room: Room) -> None:
        keep(room, room.alex)
        room.store.add_memory(room.alex.id, "fact", "Spielt Tennis")
        said = await room.ask(
            room.alex.id, "Ich trinke den Kaffee jetzt ohne Zucker", [*forget("Tennis"), *CORRECT]
        )
        assert len(said) == 1 and NOTHING_FORGOTTEN in said[0] and NEW in said[0]
        assert set(room.facts(room.alex)) == {NEW, "Spielt Tennis"}

    scene(talk, decisions)


def test_a_quote_that_got_the_number_of_an_old_one_is_not_withdrawn() -> None:
    room = Room()
    store = room.store
    old = store.add_memory(room.alex.id, "summary", QUOTE.format("Alex"), source=QUOTED_SUMMARY)
    assert store.delete_memory(old.id)
    give_numbers_again(store)
    new = store.add_memory(room.alex.id, "summary", old.text, source=QUOTED_SUMMARY)
    assert new.id == old.id
    store.withdraw_summaries(room.alex.id, [old])
    assert room.quotes(room.alex) == [new.text]
    with pytest.raises(LookupError):
        store.withdraw_summaries(room.alex.id, [new], epoch=room.alex.voice_epoch + 1)
    store.withdraw_summaries(room.alex.id, [new], epoch=room.alex.voice_epoch)
    assert room.quotes(room.alex) == []
