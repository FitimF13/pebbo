"""The next sentence comes while the action agent still decides about the one before.

Every tool must go by the sentence it was chosen for, whoever speaks in the meantime and also when the
conversation is over by then. Synthetic audio and scripted decisions, no model.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest
from number_reuse import give_numbers_again
from test_turn_speakers import (
    COFFEE,
    DENTIST,
    GUEST,
    NO_SERVER,
    SEASIDE,
    TEA,
    YES,
    Actions,
    Decisions,
    Room,
    scene,
)

from pebbo.routines.storage import routine_book
from pebbo.routines.structure import RoutineRequest
from pebbo.routines.talk import READ_AGAIN
from pebbo.routines.tools import question_about, routine_text
from pebbo.store import WITHDRAWN_SUMMARY, Person
from pebbo.tools import builtin_tools
from pebbo.tools.memory import ALREADY_REPLACED, ASK_FIRST, NOTHING_FORGOTTEN, ONE_AT_A_TIME
from pebbo.tools.registry import Consent, ToolContext
from pebbo.voice import sentences
from pebbo.voice.assistant import WHERE_TO_LOOK, ActionAgent
from pebbo.voice.session import ConversationState

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

AFRAID = "Hat Angst vor dem Zahnarzt"
FORGET: Actions = [("forget", {"what": AFRAID})]
UNCLEAR = 8
# Decisions that fail.
BROKEN: Actions = [("broken", {})]
KEEP_TEA = "Merk dir, dass ich Tee mag."
TEA_FACT: Actions = [("remember", {"text": "Mag Tee", "explicit": True})]
FORGET_IT = "Vergiss das bitte wieder."
OLD = "Mag Kaffee"


class Slow(Decisions):
    """Decides about each sentence on its own, some only once the test lets it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        self.scripts: dict[str, tuple[Actions, threading.Event | None]] = {}
        self.asked: list[str] = []
        # The sentences that were decided on, with all that followed from it.
        self.done: list[str] = []
        act = ActionAgent.act

        async def noted(agent: ActionAgent, person: Any, messages: Any, *args: Any, **options: Any) -> Any:
            text = str(messages[-1]["content"])
            try:
                return await act(agent, person, messages, *args, **options)
            finally:
                self.done.append(text)

        monkeypatch.setattr(ActionAgent, "act", noted)

    def _choose(self, _url: str, _model: str, _tools: Any, messages: Any, *_known: Any, **_: Any) -> Actions:
        actions, event = self.scripts.get(str(messages[-1]["content"]), ([], None))
        self.asked.append(str(messages[-1]["content"]))
        if event is not None:
            assert event.wait(10)
        if actions is BROKEN:
            raise OSError("The model does not answer")
        return actions


@pytest.fixture
def slow(monkeypatch: pytest.MonkeyPatch) -> Slow:
    return Slow(monkeypatch)


async def say(room: Room, who: int, text: str, seconds: float = 2.0) -> None:
    """A turn that is handled, whether or not the decision about it is in."""
    room.silence += 6  # So it is not identified together with the turn before.
    await room.speak(who, seconds)
    room.write(text)
    await room.handle()


async def begin(
    room: Room, slow: Slow, who: int, text: str, actions: Actions, seconds: float = 2.0
) -> threading.Event:
    """A turn whose decision waits until the event is set."""
    deciding = threading.Event()
    slow.scripts[text] = (actions, deciding)
    await say(room, who, text, seconds)
    async with asyncio.timeout(10):
        while text not in slow.asked:
            await asyncio.sleep(0.001)
    return deciding


async def agree(room: Room, slow: Slow, fact: str, who: Person | None = None) -> list[str]:
    """Sara, or ``who``, says yes after Pebbo has asked to its end whether to forget this fact."""
    slow.scripts[YES] = (forget(fact), None)
    await room.acted()
    await room.answer(f"Soll ich «{fact}» vergessen?")
    room.gate.heard(room.gate._turn)
    await say(room, (who or room.sara).id, YES, 4.0)
    return await room.acted()


def without_note(said: list[str]) -> list[str]:
    """What Pebbo says, without what it stored earlier while nobody heard it (decision 176)."""
    return [text.rpartition(WHERE_TO_LOOK["de"])[2].strip() for text in said]


async def agree_in_the_end(room: Room, slow: Slow, fact: str) -> None:
    """The same if something else was said since. Pebbo may not have got to its question then, and asks
    once more before a yes counts."""
    said = without_note(await agree(room, slow, fact))
    if said == [f"{READ_AGAIN} Soll ich «{fact}» vergessen?"]:
        assert fact in room.facts(room.sara)
        said = await agree(room, slow, fact)
    assert said == [f"Okay, vergessen: {fact}."]


async def meanwhile(room: Room, what: str) -> None:
    """What happens before the decision about Sara's sentence is in."""
    if what == "thanks":
        await say(room, room.sara.id, "Danke dir, das ist nett von dir.")
    elif what == "light":
        await say(room, room.sara.id, "Mach bitte das Licht in der Küche aus.")
    elif what == "forget":
        await say(room, room.sara.id, "Vergiss bitte, dass ich Angst vor dem Zahnarzt habe.")
    elif what == "alex":
        await say(room, room.alex.id, "Ich habe Angst vor dem Zahnarzt, vergiss das bitte wieder.")
    elif what == "guest":
        await say(room, GUEST, "Vergiss das mit dem Zahnarzt bitte wieder.")
    elif what == "unclear":
        room.voices.unclear.add(UNCLEAR)
        await say(room, UNCLEAR, "Ja, mach das so.", 1.2)
    else:
        room.end()
        if what == "next conversation":
            await say(room, room.alex.id, "Vergiss das mit dem Zahnarzt bitte wieder.")


MEANWHILE = ["thanks", "light", "forget", "alex", "guest", "unclear", "end", "next conversation"]


def withdrawn(room: Room) -> list[str]:
    return [m.text for m in room.store.memories(room.sara.id, kind="summary", source=WITHDRAWN_SUMMARY)]


@pytest.mark.parametrize("then", MEANWHILE)
@pytest.mark.parametrize(
    "text",
    [
        "Sag die Erinnerung an den Zahnarzt ab.",
        "Vergiss nicht, dass ich Angst vor dem Zahnarzt habe.",
        "Cancel the reminder about the dentist, please.",
    ],
)
def test_what_is_said_next_does_not_let_an_earlier_mistake_delete_a_fact(
    slow: Slow, text: str, then: str
) -> None:
    async def play(room: Room) -> None:
        for person in (room.sara, room.alex):
            room.store.add_memory(person.id, "fact", AFRAID)
        deciding = await begin(room, slow, room.sara.id, text, FORGET)
        await meanwhile(room, then)
        deciding.set()
        await room.personal.wait_for_decisions()

    room = scene(play, slow)
    assert AFRAID in room.facts(room.sara) and AFRAID in room.facts(room.alex)
    if then != "forget":  # That sentence itself withdraws Sara's quotes.
        assert withdrawn(room) == [] and SEASIDE in room.quotes(room.sara)


@pytest.mark.parametrize("then", MEANWHILE)
@pytest.mark.parametrize(
    "text",
    [
        "Vergiss, dass ich Angst vor dem Zahnarzt habe.",
        "Das mit dem Zahnarzt soll weg.",
        "Forget what I said about the Zahnarzt.",
    ],
)
def test_what_is_said_next_does_not_stop_a_request_to_forget(slow: Slow, text: str, then: str) -> None:
    async def play(room: Room) -> None:
        for person in (room.sara, room.alex):
            room.store.add_memory(person.id, "fact", AFRAID)
        deciding = await begin(room, slow, room.sara.id, text, FORGET)
        await meanwhile(room, then)
        deciding.set()
        await room.personal.wait_for_decisions()

        # Only the first sentence names the fact in full. After the others Pebbo asks, if it still can.
        question = room.state.routines.question
        asks_first, over = not text.startswith("Vergiss, dass"), then in ("end", "next conversation")
        assert (AFRAID in room.facts(room.sara)) is asks_first and (question is None) is (
            not asks_first or over
        )
        if question is not None:
            await agree_in_the_end(room, slow, AFRAID)
        assert (AFRAID in room.facts(room.sara)) is (asks_first and over)

    room = scene(play, slow)
    assert AFRAID in room.facts(room.alex) and SEASIDE in withdrawn(room)


def test_a_late_decision_counts_for_its_own_turn_in_the_summary(slow: Slow) -> None:
    async def forgets(room: Room) -> None:
        await say(room, room.sara.id, COFFEE)
        deciding = await begin(room, slow, room.sara.id, "Das mit dem Zahnarzt soll weg.", FORGET)
        await say(room, room.sara.id, TEA)
        deciding.set()
        await room.personal.wait_for_decisions()
        room.end()

    async def corrects(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", "Trinkt Tee mit Zucker")
        await say(room, room.sara.id, "Ich trinke meinen Tee mit viel Zucker.")
        new = {"text": "Trinkt Tee ohne Zucker", "explicit": True, "replaces": "Trinkt Tee mit Zucker"}
        text = "Den Zucker lasse ich jetzt weg."
        deciding = await begin(room, slow, room.sara.id, text, [("remember", new)])
        await say(room, room.sara.id, "Tee ohne Zucker schmeckt mir gut.")
        deciding.set()
        await room.personal.wait_for_decisions()
        room.end()

    room = scene(forgets, slow)
    assert room.quotes(room.sara) == [f"Sara sagte: «{TEA}»"]
    room = scene(corrects, slow)
    quotes = " ".join(room.quotes(room.sara))
    assert "Tee ohne Zucker schmeckt mir gut." in quotes and "mit viel Zucker" not in quotes


def test_a_late_decision_leaves_the_next_conversation_alone(slow: Slow) -> None:
    async def play(room: Room) -> None:
        deciding = await begin(room, slow, room.sara.id, "Das mit dem Zahnarzt soll weg.", FORGET)
        room.end()
        room.context.set_messages([])
        await say(room, room.alex.id, TEA)
        deciding.set()
        await room.personal.wait_for_decisions()
        room.end()

    room = scene(play, slow)
    assert room.quotes(room.alex) == [f"Alex sagte: «{TEA}»"]


def test_the_last_memory_is_the_last_one_before_the_sentence(slow: Slow) -> None:
    async def play(room: Room) -> None:
        coffee, tea = "Merk dir, dass ich Kaffee mag.", "Merk dir, dass ich Tee mag."
        slow.scripts[coffee] = ([("remember", {"text": "Mag Kaffee", "explicit": True})], None)
        slow.scripts[tea] = ([("remember", {"text": "Mag Tee", "explicit": True})], None)
        await say(room, room.sara.id, coffee)
        await room.personal.wait_for_decisions()
        last: Actions = [("forget", {"what": "zuletzt"})]
        deciding = await begin(room, slow, room.sara.id, "Vergiss das bitte wieder.", last)
        await say(room, room.sara.id, tea)
        while "Mag Tee" not in room.facts(room.sara):
            await asyncio.sleep(0.01)
        deciding.set()
        await room.personal.wait_for_decisions()
        question = room.state.routines.question
        assert question is not None and question.text == "Mag Kaffee"
        assert {"Mag Tee", "Mag Kaffee"} <= set(room.facts(room.sara))
        await agree_in_the_end(room, slow, "Mag Kaffee")

    room = scene(play, slow)
    assert "Mag Tee" in room.facts(room.sara) and "Mag Kaffee" not in room.facts(room.sara)


def forget(what: str) -> Actions:
    return [("forget", {"what": what})]


async def remember(room: Room, slow: Slow, who: int, fact: str, said: str | None = None) -> None:
    text = said or f"Merk dir bitte: {fact}."
    slow.scripts[text] = ([("remember", {"text": fact, "explicit": True})], None)
    await say(room, who, text)
    await room.acted()  # Said to its end, so nothing of it is still to be told.


async def decided(slow: Slow, event: threading.Event) -> None:
    """Let one decision come in, and what follows from it happen, while others still wait."""
    # Another sentence without a wait of its own may be done meanwhile. It does not count.
    (text,) = [text for text, (_actions, waits) in slow.scripts.items() if waits is event]
    done = slow.done.count(text)
    event.set()
    async with asyncio.timeout(10):
        while slow.done.count(text) == done:
            await asyncio.sleep(0.001)


@pytest.mark.parametrize("older", [True, False])
@pytest.mark.parametrize("first", ["remember", "forget"])
@pytest.mark.parametrize("what", ["zuletzt", "das", OLD])
def test_what_is_still_being_remembered_never_costs_an_older_memory(
    slow: Slow, what: str, first: str, older: bool
) -> None:
    said: list[str] = []

    async def play(room: Room) -> None:
        if older:
            await remember(room, slow, room.sara.id, OLD)
        tea = await begin(room, slow, room.sara.id, KEEP_TEA, TEA_FACT)
        last = await begin(room, slow, room.sara.id, FORGET_IT, forget(what))
        for event in (tea, last) if first == "remember" else (last, tea):
            await decided(slow, event)
        noted = await room.acted()
        said.extend(without_note(noted))
        # The second sentence kept Pebbo from saying what the first one did.
        assert (noted != said) is (first == "remember")
        if clear:
            assert said == ["Soll ich «Mag Tee» vergessen?"] and "Mag Tee" in room.facts(room.sara)
            said[:] = await agree(room, slow, "Mag Tee")

    # Named by the agent, the older fact is all it could see. The sentence only says "das".
    clear = first == "remember" and what != OLD
    room = scene(play, slow)
    assert set(room.facts(room.sara)) == {DENTIST, *([OLD] if older else []), *([] if clear else ["Mag Tee"])}
    if clear:
        assert said == ["Okay, vergessen: Mag Tee."]
    elif older or what != OLD:
        assert said == [f"{NOTHING_FORGOTTEN} {ONE_AT_A_TIME}"]


@pytest.mark.parametrize("what", ["zuletzt", OLD])
@pytest.mark.parametrize("fails", ["the decision", "storing"])
def test_what_could_not_be_remembered_is_not_replaced_by_an_older_memory(
    slow: Slow, what: str, fails: str
) -> None:
    async def play(room: Room) -> None:
        await remember(room, slow, room.sara.id, OLD)
        empty: Actions = [("remember", {"text": "", "explicit": True})]
        slow.scripts[KEEP_TEA] = (BROKEN if fails == "the decision" else empty, None)
        await say(room, room.sara.id, KEEP_TEA)
        await room.personal.wait_for_decisions()
        slow.scripts[FORGET_IT] = (forget(what), None)
        await say(room, room.sara.id, FORGET_IT)
        await room.personal.wait_for_decisions()
        assert OLD in room.facts(room.sara)
        # Said with its name, it is clear again.
        text = "Vergiss, dass ich Kaffee mag."
        slow.scripts[text] = (forget(OLD), None)
        await say(room, room.sara.id, text)
        await room.personal.wait_for_decisions()

    assert OLD not in (room := scene(play, slow)).facts(room.sara)


def test_a_named_fact_is_forgotten_while_something_else_is_remembered(slow: Slow) -> None:
    async def play(room: Room) -> None:
        await remember(room, slow, room.sara.id, OLD)
        tea = await begin(room, slow, room.sara.id, KEEP_TEA, TEA_FACT)
        text = "Vergiss das mit dem Kaffee."
        await decided(slow, await begin(room, slow, room.sara.id, text, forget(OLD)))
        question = room.state.routines.question
        assert question is not None and question.text == OLD, "it waits for nothing"
        await decided(slow, tea)
        await agree_in_the_end(room, slow, OLD)
        assert OLD not in room.facts(room.sara)
        # The same words also fit what is being remembered: then it is not clear.
        milk = "Merk dir, dass ich Tee mit Milch trinke."
        stored: Actions = [("remember", {"text": "Trinkt Tee mit Milch", "explicit": True})]
        milky = await begin(room, slow, room.sara.id, milk, stored)
        text = "Vergiss das mit dem Tee."
        await decided(slow, await begin(room, slow, room.sara.id, text, forget("Mag Tee")))
        await decided(slow, milky)

    room = scene(play, slow)
    assert set(room.facts(room.sara)) == {DENTIST, "Mag Tee", "Trinkt Tee mit Milch"}


# What names the fact itself in full, or everything, so Pebbo forgets it without asking.
NAMED = ("Vergiss, dass ich Kaffee mag.", "Ich mag keinen Kaffee mehr.", "Vergiss alles über mich.")


@pytest.mark.parametrize(
    ("text", "what", "gone"),
    [
        # Only "das", and everything is stored: the last one, or nothing.
        (FORGET_IT, OLD, None),
        (FORGET_IT, "Kaffee", None),
        ("Forget it again, please.", OLD, None),
        ("Kannst du das komplett aus deinem Gedächtnis löschen?", OLD, None),
        ("Vergiss, was ich dir gerade gesagt habe.", OLD, None),
        ("Vergiss das, ich trinke gerade Kaffee.", OLD, None),
        ("Das stimmt nicht mehr.", OLD, None),
        (FORGET_IT, "Mag Tee", "Mag Tee"),
        (FORGET_IT, "das gerade eben", "Mag Tee"),
        # Named, an older one goes as well.
        ("Vergiss das mit dem Kaffee.", OLD, OLD),
        ("Vergiss, dass ich Kaffee mag.", OLD, OLD),
        ("Ich mag Kaffee. Vergiss das bitte.", OLD, OLD),
        ("Ich mag keinen Kaffee mehr.", OLD, OLD),
        ("Forget what I said about the Kaffee.", OLD, OLD),
        # In another language or in other words only the agent says that this fact is meant.
        ("Forget that I like coffee.", OLD, None),
        ("Vergiss mein Lieblingsgetränk.", OLD, None),
        ("Vergiss alles über mich.", OLD, OLD),
        ("Vergiss alles, was ich gesagt habe.", OLD, None),
    ],
)
def test_a_bare_request_to_forget_never_costs_an_older_memory(
    slow: Slow, text: str, what: str, gone: str | None
) -> None:
    said: list[str] = []

    async def play(room: Room) -> None:
        await remember(room, slow, room.sara.id, OLD)
        await remember(room, slow, room.sara.id, "Mag Tee")
        await room.acted()
        slow.scripts[text] = (forget(what), None)
        await say(room, room.sara.id, text)
        said.extend(await room.acted())
        if gone and text not in NAMED:
            assert said == [f"Soll ich «{gone}» vergessen?"] and gone in room.facts(room.sara)
            said[:] = await agree(room, slow, gone)

    room = scene(play, slow)
    assert set(room.facts(room.sara)) == {DENTIST, OLD, "Mag Tee"} - {gone}
    assert said == [f"Okay, vergessen: {gone}." if gone else f"{NOTHING_FORGOTTEN} {ONE_AT_A_TIME}"]


@pytest.mark.parametrize(
    ("missed", "gone"),
    [(TEA_FACT, set()), ([("weather", {})], {OLD}), ([], {OLD})],
)
def test_a_sentence_without_its_beginning_counts_only_if_it_was_to_be_remembered(
    slow: Slow, missed: Actions, gone: set[str]
) -> None:
    """Pebbo does nothing when a word before the sentence is missing (decision 100)."""
    room = Room()
    state = ConversationState(room.store, recognizer=None, person=room.sara, by_phone=True)
    agent = ActionAgent(state, NO_SERVER, "test")

    async def hear(text: str, actions: Actions, word_missing: bool = False) -> None:
        slow.scripts[text] = (actions, None)
        await agent.act(room.sara, [{"role": "user", "content": text}], word_missing=word_missing)

    async def play() -> None:
        await hear("Merk dir, dass ich Kaffee mag.", [("remember", {"text": OLD, "explicit": True})])
        await hear(KEEP_TEA, missed, word_missing=True)
        await hear(FORGET_IT, forget("das"))
        # Something was said in between, so Pebbo asks, if it is clear at all what "das" was.
        question = state.routines.question
        assert OLD in room.facts(room.sara) and (question is not None) is bool(gone)
        await hear(YES, forget(OLD))

    asyncio.run(play())
    assert set(room.facts(room.sara)) == {OLD} - gone


@pytest.mark.parametrize("stored_since", [False, True])
@pytest.mark.parametrize("what", ["das", "zuletzt", OLD])
def test_what_could_not_be_remembered_counts_until_something_else_is(
    slow: Slow, what: str, stored_since: bool
) -> None:
    async def play(room: Room) -> None:
        await remember(room, slow, room.sara.id, OLD)
        slow.scripts[KEEP_TEA] = (BROKEN, None)
        await say(room, room.sara.id, KEEP_TEA)
        await room.personal.wait_for_decisions()
        await say(room, room.sara.id, "Danke dir, das ist nett von dir.")
        if stored_since:
            await remember(room, slow, room.sara.id, "Mag Wandern")
        # It says a subject in other words, so it is not bare. Still the tea may be meant.
        for text in (FORGET_IT, "Vergiss mein Lieblingsgetränk."):
            slow.scripts[text] = (forget(what), None)
            await say(room, room.sara.id, text)
            await room.personal.wait_for_decisions()
            if not stored_since or text == FORGET_IT:
                assert OLD in room.facts(room.sara)
        slow.scripts["Vergiss das mit dem Kaffee."] = (forget(OLD), None)
        await say(room, room.sara.id, "Vergiss das mit dem Kaffee.")
        await room.personal.wait_for_decisions()
        assert OLD in room.facts(room.sara)
        await agree(room, slow, OLD)

    room = scene(play, slow)
    assert OLD not in room.facts(room.sara)


MILKY = "Merk dir, dass ich Kaffee mit Milch mag."
ABOUT_COFFEE = "Vergiss das mit dem Kaffee."


async def fails(room: Room, slow: Slow, who: int, text: str, seconds: float = 2.0) -> None:
    """A turn whose decision ran into the time limit, or was refused for an unsure voice."""
    slow.scripts[text] = (BROKEN if seconds > 1 else [("remember", {"text": "Mag Kaffee mit Milch"})], None)
    await say(room, who, text, seconds)
    await room.personal.wait_for_decisions()
    assert room.state.sentences[-1].failed
    room.frames.clear()


async def asks(room: Room, slow: Slow, text: str, what: str) -> list[str]:
    slow.scripts[text] = (forget(what), None)
    await say(room, room.sara.id, text, 4.0)
    return await room.acted()


async def forgets(room: Room, slow: Slow, text: str, fact: str) -> list[str]:
    """The same, with a yes if Pebbo asks whether this fact is meant."""
    said = await asks(room, slow, text, fact)
    if said == [f"Soll ich «{fact}» vergessen?"]:
        assert fact in room.facts(room.sara)
        said = await agree(room, slow, fact)
    return said


@pytest.mark.parametrize("who", ["sara", "alex", "unsure"])
@pytest.mark.parametrize(
    ("text", "gone"),
    [
        (ABOUT_COFFEE, True),
        ("Ich mag keinen Kaffee mehr.", True),
        ("Vergiss alles über mich.", True),
        (FORGET_IT, False),
        ("Vergiss mein Lieblingsgetränk.", False),
    ],
)
def test_a_named_fact_is_forgotten_after_something_similar_could_not_be_remembered(
    slow: Slow, text: str, gone: bool, who: str
) -> None:
    """Naming the fact is the way out that Pebbo asks for (docs/running.md), so it has to work. A
    bare "das" may still mean what was not stored."""

    async def play(room: Room) -> None:
        await remember(room, slow, room.sara.id, OLD)
        await fails(
            room,
            slow,
            room.alex.id if who == "alex" else room.sara.id,
            MILKY,
            0.8 if who == "unsure" else 2.0,
        )
        said = await forgets(room, slow, text, OLD)
        assert said == [f"Okay, vergessen: {OLD}." if gone else f"{NOTHING_FORGOTTEN} {ONE_AT_A_TIME}"]
        assert (OLD in room.facts(room.sara)) is not gone

    scene(play, slow)


def test_of_two_facts_that_fit_the_named_one_is_forgotten_after_a_failure(slow: Slow) -> None:
    black = "Trinkt Kaffee schwarz"

    async def play(room: Room) -> None:
        for fact in (OLD, black):
            await remember(room, slow, room.sara.id, fact)
        await fails(room, slow, room.sara.id, MILKY)
        assert await forgets(room, slow, "Vergiss das mit dem schwarzen Kaffee.", black) == [
            f"Okay, vergessen: {black}."
        ]
        assert OLD in room.facts(room.sara)

    scene(play, slow)


def test_what_was_lost_is_not_replaced_by_a_fact_that_fits_less(slow: Slow) -> None:
    """They name the coffee with milk, which was never stored. The coffee alone is not that."""

    async def play(room: Room) -> None:
        await remember(room, slow, room.sara.id, OLD)
        await fails(room, slow, room.sara.id, MILKY)
        said = await asks(room, slow, "Vergiss das mit dem Kaffee mit Milch.", OLD)
        assert said == [f"{NOTHING_FORGOTTEN} {ASK_FIRST}"] and OLD in room.facts(room.sara)
        assert await forgets(room, slow, ABOUT_COFFEE, OLD) == [f"Okay, vergessen: {OLD}."]

    scene(play, slow)


@pytest.mark.parametrize(
    ("fact", "lost", "text", "gone"),
    [
        # They name what was lost. The fact only shares a part of that word.
        (
            "Spielt Fussball",
            "Merk dir, dass mein Fussballtraining am Dienstag ist.",
            "Vergiss das mit dem Fussballtraining.",
            False,
        ),
        (
            "Hat Angst vor dem Zahnarzt",
            "Merk dir meinen Zahnarzttermin.",
            "Vergiss das mit dem Zahnarzttermin.",
            False,
        ),
        (OLD, "Merk dir, dass die Kaffeemaschine kaputt ist.", "Vergiss das mit der Kaffeemaschine.", False),
        (OLD, "Die Kaffeemaschine geht nicht mehr.", "Vergiss das mit der Kaffeemaschine.", False),
        # One word fits what was lost, another one the fact, so nobody can tell.
        (OLD, "Merk dir, dass ich Tee mag.", "Vergiss das mit dem Tee und dem Kaffee.", False),
        # Neither of them has the word of the request, only one like it.
        (
            "Hat Angst vor dem Zahnarzt",
            "Merk dir meine Zahnarzttermine.",
            "Vergiss das mit dem Zahnarzttermin.",
            False,
        ),
        (
            "Hat Angst vor dem Zahnarzt",
            "Merk dir meinen Zahnarzttermin.",
            "Vergiss das mit den Zahnarztterminen.",
            False,
        ),
        (
            "Spielt Fussball",
            "Merk dir, dass mein Fussballtrainer Leon heisst.",
            "Vergiss das mit dem Fussballtraining.",
            False,
        ),
        (
            "Spielt Fussball",
            "Merk dir mein Fussballtraining.",
            "Vergiss das mit dem Fussballtrainer.",
            False,
        ),
        ("Hates secretarial work", "Remember my two secretaries.", "Forget about the secretary.", False),
        ("Hates secretarial work", "Remember my secretary.", "Forget about the secretaries.", False),
        ("Enjoys photography", "Remember my photographing trip.", "Forget about the photographer.", False),
        # The fact has the word itself, in the singular or the plural.
        ("Hat einen Zahnarzttermin", "Merk dir meine Zahnarzttermine.", "Vergiss die Zahnarzttermine.", True),
        ("Hates secretaries", "Remember my secretarial work.", "Forget about the secretaries.", True),
        # They name the fact, and what was lost only has a longer word for it.
        (OLD, "Merk dir, dass die Kaffeemaschine kaputt ist.", ABOUT_COFFEE, True),
        ("Spielt Fussball", "Merk dir mein Fussballtraining.", "Vergiss das mit dem Fussball.", True),
        ("Mag Hunde", "Merk dir, dass ich Angst vor Hunden habe.", "Vergiss das mit den Hunden.", True),
        # A correction that failed repeats the words of the fact. It did not lose another one.
        ("Trinkt Kaffee", "Ich trinke keinen Kaffee mehr.", "Vergiss, dass ich Kaffee trinke.", True),
        (OLD, "Ich trinke keinen Kaffee mehr.", ABOUT_COFFEE, True),
        # A limit: "trinke" is only in what was lost (docs/forgetting.md).
        (OLD, "Ich trinke keinen Kaffee mehr.", "Vergiss, dass ich Kaffee trinke.", False),
        # Taking the correction back is not a request to forget the fact.
        ("Trinkt Kaffee", "Ich trinke keinen Kaffee mehr.", "Vergiss, dass ich keinen Kaffee trinke.", False),
        # Of a sentence that also asked to forget something, only the rest was lost.
        (
            OLD,
            "Vergiss den Tee und merk dir, dass ich Kaffee mit Milch trinke.",
            "Vergiss das mit dem Kaffee mit Milch.",
            False,
        ),
        (
            "Mag Tee",
            "Vergiss den Tee und merk dir, dass ich Kaffee mit Milch trinke.",
            "Vergiss den Tee.",
            True,
        ),
    ],
)
def test_after_a_failure_the_words_of_the_request_decide_which_one_is_meant(
    slow: Slow, fact: str, lost: str, text: str, gone: bool
) -> None:
    async def play(room: Room) -> None:
        for known in room.store.facts(room.sara.id):  # The room starts with one about the dentist.
            room.store.forget_memory(known, epoch=room.sara.voice_epoch)
        await remember(room, slow, room.sara.id, fact)
        await fails(room, slow, room.sara.id, lost)
        for _ in range(1 if gone else 2):  # Repeating it makes nothing clearer.
            said = await forgets(room, slow, text, fact)
            assert said == [f"Okay, vergessen: {fact}." if gone else f"{NOTHING_FORGOTTEN} {ASK_FIRST}"]
        assert (fact in room.facts(room.sara)) is not gone

    scene(play, slow)


@pytest.mark.parametrize("corrected", [False, True])
def test_a_statement_still_being_stored_is_not_said_to_be_missing(slow: Slow, corrected: bool) -> None:
    """What is known says the opposite, and what the request means is only about to be stored."""
    sweet, plain = "Trinkt Kaffee mit Zucker", "Trinkt Kaffee ohne Zucker"

    async def play(room: Room) -> None:
        if corrected:
            await remember(room, slow, room.sara.id, sweet)
        await remember(room, slow, room.sara.id, plain, "Ich trinke Kaffee ohne Zucker.")
        assert plain in room.facts(room.sara) and sweet not in room.facts(room.sara)
        actions: Actions = [("remember", {"text": sweet, "explicit": True})]
        storing = await begin(room, slow, room.sara.id, "Ich trinke Kaffee wieder mit Zucker.", actions)
        deciding = await begin(
            room, slow, room.sara.id, "Vergiss, dass ich Kaffee mit Zucker trinke.", forget(plain), 4.0
        )
        room.frames.clear()
        await decided(slow, deciding)
        assert plain in room.facts(room.sara)
        storing.set()
        said = await room.acted()
        assert f"{NOTHING_FORGOTTEN} {ASK_FIRST}" in said
        assert ALREADY_REPLACED not in said

    scene(play, slow)


def test_what_was_lost_counts_until_something_else_was_stored(slow: Slow) -> None:
    text = "Vergiss das mit dem Fussballtraining."

    async def play(room: Room) -> None:
        await remember(room, slow, room.sara.id, "Spielt Fussball")
        await fails(room, slow, room.sara.id, "Merk dir, dass mein Fussballtraining am Dienstag ist.")
        assert await asks(room, slow, text, "Spielt Fussball") == [f"{NOTHING_FORGOTTEN} {ASK_FIRST}"]
        await remember(room, slow, room.sara.id, "Mag Tee")
        assert await forgets(room, slow, text, "Spielt Fussball") == ["Okay, vergessen: Spielt Fussball."]

    scene(play, slow)


def test_the_answer_after_a_failure_names_a_way_that_works(slow: Slow) -> None:
    """Saying the same again does not help. The words of the stored fact do."""

    async def play(room: Room) -> None:
        await remember(room, slow, room.sara.id, OLD)
        await fails(room, slow, room.sara.id, "Ich trinke keinen Kaffee mehr.")
        [said] = await asks(room, slow, "Vergiss, dass ich Kaffee trinke.", OLD)
        assert said == f"{NOTHING_FORGOTTEN} {ASK_FIRST}" and "Kaffee" not in said
        assert await asks(room, slow, "Vergiss, dass ich Kaffee mag.", OLD) == [f"Okay, vergessen: {OLD}."]

    scene(play, slow)


def test_a_request_to_forget_that_failed_can_be_repeated(slow: Slow) -> None:
    text = "Vergiss das mit dem Kaffee und dem Tee."

    async def play(room: Room) -> None:
        for fact in (OLD, "Mag Tee"):
            await remember(room, slow, room.sara.id, fact)
        await fails(room, slow, room.sara.id, text)
        assert await forgets(room, slow, text, OLD) == [f"Okay, vergessen: {OLD}."]

    scene(play, slow)


@pytest.mark.parametrize("seen", [True, False])
def test_a_sentence_that_failed_after_storing_something_still_counts(slow: Slow, seen: bool) -> None:
    """It stored the coffee with milk and lost the rest. If that was in before the request, the agent
    could choose from it. If not, the older coffee is only the closest it could see."""
    milk = "Trinkt Kaffee mit Milch"
    both: Actions = [
        ("remember", {"text": milk, "explicit": True}),
        ("remember", {"text": "", "explicit": True}),
    ]

    async def play(room: Room) -> None:
        await remember(room, slow, room.sara.id, OLD)
        storing = await begin(room, slow, room.sara.id, MILKY, both)
        if seen:
            await decided(slow, storing)
        request = await begin(room, slow, room.sara.id, ABOUT_COFFEE, forget(OLD), 4.0)
        if not seen:
            await decided(slow, storing)
        assert milk in room.facts(room.sara) and room.state.sentences[-2].failed
        await decided(slow, request)
        assert set(room.facts(room.sara)) == {DENTIST, milk, OLD}
        assert (room.state.routines.question is not None) is seen
        if seen:
            await agree(room, slow, OLD)
            assert set(room.facts(room.sara)) == {DENTIST, milk}

    scene(play, slow)


@pytest.mark.parametrize("reverse", [False, True])
def test_two_quick_requests_to_forget_delete_one_memory(slow: Slow, reverse: bool) -> None:
    async def play(room: Room) -> None:
        await remember(room, slow, room.sara.id, OLD)
        await remember(room, slow, room.sara.id, "Mag Tee")
        again = "Ja, vergiss das bitte."
        events = [
            await begin(room, slow, room.sara.id, FORGET_IT, forget("zuletzt")),
            await begin(room, slow, room.sara.id, again, forget("das")),
        ]
        for event in reversed(events) if reverse else events:
            await decided(slow, event)
        # Both are about the last fact. The second one came too early to be a yes to the question.
        await room.personal.wait_for_decisions()
        assert {OLD, "Mag Tee"} <= set(room.facts(room.sara))
        await agree_in_the_end(room, slow, "Mag Tee")

    room = scene(play, slow)
    assert OLD in room.facts(room.sara) and "Mag Tee" not in room.facts(room.sara)


@pytest.mark.parametrize("what", ["zuletzt", OLD])
@pytest.mark.parametrize("between", ["alex", "alex while open", "guest", "next conversation", "alex next"])
def test_another_person_or_conversation_does_not_move_what_is_meant(
    slow: Slow, between: str, what: str
) -> None:
    async def play(room: Room) -> None:
        for person in (room.sara, room.alex):
            await remember(room, slow, person.id, OLD)
        tea = await begin(room, slow, room.sara.id, KEEP_TEA, TEA_FACT)
        if between == "guest":
            await say(room, GUEST, "Hallo zusammen, wie geht es euch?")
        elif between.startswith("alex") and between != "alex next":
            if between == "alex":
                await decided(slow, tea)
            await say(room, room.alex.id, "Ich gehe heute noch in die Berge.")
        else:
            room.end()
        who = room.alex.id if between == "alex next" else room.sara.id
        last = await begin(room, slow, who, FORGET_IT, forget(what))
        await decided(slow, last)
        tea.set()
        await room.personal.wait_for_decisions()

    room = scene(play, slow)
    assert {OLD, "Mag Tee"} <= set(room.facts(room.sara)) and OLD in room.facts(room.alex)


def test_a_reused_number_is_not_the_same_memory(slow: Slow) -> None:
    async def play(room: Room) -> None:
        await remember(room, slow, room.sara.id, OLD)
        old = room.store.facts(room.sara.id)[0]
        last = await begin(room, slow, room.sara.id, FORGET_IT, forget("zuletzt"))
        # Deleted in the control centre, and the number goes to something else.
        room.store.delete_memory(old.id)
        give_numbers_again(room.store)
        new = room.store.add_memory(room.sara.id, "fact", "Mag Wandern")
        assert new.id == old.id
        await decided(slow, last)

    assert "Mag Wandern" in (room := scene(play, slow)).facts(room.sara)


def test_the_log_stays_short_and_forgets_what_never_finished() -> None:
    state = Room().state
    stuck = sentences.begin(state.sentences, "Merk dir das.", 1)
    state.reset()
    assert state.sentences == [stuck]
    state.reset()
    assert state.sentences == []
    for _ in range(200):
        last = sentences.begin(state.sentences, "Hallo", 1)
    assert len(state.sentences) == 50 and state.sentences[-1] is last


@pytest.mark.parametrize(
    ("text", "then", "claimed"),
    [
        (
            "Mein Freund Tom kommt heute noch vorbei.",
            "Hallo Pebbo, ich bin Tom, du darfst dir meine Stimme merken.",
            False,
        ),
        # Its own sentence would do, but not once someone goes on speaking (decision 160).
        (
            "Hallo Pebbo, ich bin Tom, du darfst dir meine Stimme merken.",
            "Mein Freund kommt heute noch vorbei.",
            False,
        ),
        ("Hallo Pebbo, ich bin Tom, du darfst dir meine Stimme merken.", "", True),
        ("Mein Freund Tom kommt heute noch vorbei.", "", False),
    ],
)
def test_a_name_counts_only_if_its_own_sentence_introduces_the_speaker(
    slow: Slow, text: str, then: str, claimed: bool
) -> None:
    async def play(room: Room) -> None:
        room.store.add_person("Tom", "adult")
        introduce: Actions = [("introduce", {"name": "Tom"})]
        deciding = await begin(room, slow, GUEST, text, introduce, seconds=4.0)
        if then:
            await say(room, GUEST, then)
        deciding.set()
        await room.personal.wait_for_decisions()

    room = scene(play, slow)
    assert bool(room.store.voice_claims()) is claimed


@pytest.mark.parametrize(
    ("said", "then", "saved"),
    [("Ja, gibst du sie frei?", "Danke", False), ("Ja, speichere sie.", "Wie spät ist es?", True)],
)
def test_an_approval_goes_by_the_sentence_with_the_yes(said: str, then: str, saved: bool) -> None:
    room = Room()
    state = ConversationState(room.store, recognizer=None, person=room.sara, by_phone=True)
    book = routine_book(room.store)
    action = {"type": "say", "text": "Guten Morgen"}
    trigger = {"type": "time", "at": "07:00", "weekdays": []}
    routine = book.add(
        room.sara.id,
        "Morgen",
        "Jeden Morgen",
        trigger,
        [],
        [action],
        needs_owner=True,
        cooldown_minutes=0,
        daily_limit=5,
    )
    # Pebbo read out this version of the routine, and the yes is for it.
    text = routine_text(routine, room.store, room.sara)
    state.routines.ask(question_about("save", routine, room.sara, text, approves=True))
    state.last_utterance = said

    async def agrees(_action: str) -> Consent:
        state.last_utterance = then  # Someone speaks while the model takes its second look.
        return "given"

    context = ToolContext(room.store, room.sara, state, agrees)
    result = asyncio.run(builtin_tools().call("confirm_routine", {}, context))
    assert (result.outcome == "active") is saved


def test_a_routine_is_made_from_the_sentence_that_taught_it() -> None:
    room = Room()
    asked: list[RoutineRequest] = []

    async def structure(request: RoutineRequest, *_schema: Any) -> None:
        asked.append(request)

    state = ConversationState(room.store, recognizer=None, person=room.sara, by_phone=True)
    state.last_utterance = "Sag mir jeden Morgen um sieben guten Morgen."
    context = ToolContext(room.store, room.sara, state)
    state.last_utterance = "Mach die Tür auf."
    asyncio.run(builtin_tools(structure).call("teach_routine", {"text": ""}, context))
    assert [request.text for request in asked] == ["Sag mir jeden Morgen um sieben guten Morgen."]
    assert "Tür" not in str(asked)
