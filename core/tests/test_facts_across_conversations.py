"""Corrections and requests to forget across voices, ways to reach Pebbo, languages and a restart.

Each case ends with what is still kept, because a wrong answer is annoying and a wrong deletion is lost.
"""

from __future__ import annotations

import asyncio
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from test_kept_context import Chat, chat
from test_overlapping_turns import BROKEN, Slow, slow
from test_turn_speakers import DENTIST, GUEST, NO_SERVER, Actions, Decisions, Room, decisions, scene

from pebbo.store import Person, Store
from pebbo.voice.assistant import ActionAgent
from pebbo.voice.session import ConversationState

__all__ = ["chat", "decisions", "slow"]

TEA = "Trinkt gern Pfefferminztee"
SKIING = "Fährt im Winter Ski"


@pytest.mark.parametrize("who", ["alex", "guest", "unsure"])
@pytest.mark.parametrize(
    ("correct", "forget"),
    [
        ("Nein, der Zahnarzttermin ist am Montag.", "Vergiss den Zahnarzttermin am Freitag."),
        ("No, the Zahnarzttermin is on Monday.", "Forget the Zahnarzttermin on Freitag."),
    ],
)
def test_another_voice_changes_nothing_of_the_person_before(
    decisions: Decisions, who: str, correct: str, forget: str
) -> None:
    heard: list[str] = []

    async def play(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", TEA)
        await room.turn(room.sara.id, "Wann muss ich zum Zahnarzt?")
        voice = {"alex": room.alex.id, "guest": GUEST, "unsure": room.sara.id}[who]
        if who == "unsure":
            room.voices.unclear.add(voice)
        new = {"text": "Hat am Montag einen Zahnarzttermin", "replaces": DENTIST}
        heard.extend(await room.ask(voice, correct, [("remember", new)]))
        heard.extend(await room.ask(voice, forget, [("forget", {"what": DENTIST})]))
        assert facts(room.store, room.sara) == {DENTIST, TEA}

    room = scene(play, decisions)
    assert facts(room.store, room.sara) == {DENTIST, TEA}
    # Nobody else hears that there is such a fact.
    assert heard and not any(DENTIST in text for text in heard), heard


@pytest.mark.parametrize("refused_first", [False, True])
@pytest.mark.parametrize(
    "text",
    [
        "Vergiss, dass ich gern Pfefferminztee trinke, und vergiss, dass ich tauche.",
        "Forget that I drink Pfefferminztee, and forget that I go diving.",
    ],
)
def test_two_requests_to_forget_with_one_that_fits_nothing(
    chat: Chat, text: str, refused_first: bool
) -> None:
    for fact in (TEA, SKIING):
        chat.store.add_memory(chat.sara.id, "fact", fact)
    calls = [("forget", {"what": TEA}), ("forget", {"what": "Taucht gern"})]
    chat.answer = ""
    chat.write(text, *(reversed(calls) if refused_first else calls))
    kept = {m.text for m in chat.store.facts(chat.sara.id)}
    assert SKIING in kept
    # What is said is what happened: gone and said once, or still there and asked about.
    assert chat.said.count(f"vergessen: {TEA}") == (TEA not in kept)
    assert chat.said.count(TEA) == 1, chat.said


class Talk:
    """What Sara tells one Pebbo or one phone. Several can go on at the same time over one store."""

    def __init__(self, store: Store, sara: Person, slow: Slow) -> None:
        self._state = ConversationState(store, recognizer=None, person=sara, by_phone=True)
        self._agent = ActionAgent(self._state, NO_SERVER, "test")
        self._sara, self._slow = sara, slow
        self._said: list[dict[str, Any]] = []

    async def says(self, text: str, actions: Actions) -> str:
        """Pebbo's sentences about what it did, with ``actions`` as the model's choice."""
        self._slow.scripts[text] = (actions, None)
        self._said.append({"role": "user", "content": text})
        results = await self._agent.act(self._sara, list(self._said))
        answer = " ".join(result.say for _name, result in results if result.say)
        self._said.append({"role": "assistant", "content": answer})
        return answer


KEEP_BY_VOICE = ("Merk dir, dass ich im Winter Ski fahre.", "Remember that I ski in winter.")
KEEP_BY_PHONE = ("Merk dir, dass ich gern Pfefferminztee trinke.", "Remember that I like Pfefferminztee.")
THAT = ("Vergiss das bitte wieder.", "Forget that, please.")
BOTH_LANGUAGES = pytest.mark.parametrize("n", [0, 1], ids=["de", "en"])


def remember(text: str) -> Actions:
    return [("remember", {"text": text, "explicit": True})]


def forget_it(what: str) -> Actions:
    return [("forget", {"what": what})]


def facts(store: Store, person: Person) -> set[str]:
    return {fact.text for fact in store.facts(person.id)}


@BOTH_LANGUAGES
@pytest.mark.parametrize("what", ["das", "zuletzt", SKIING, TEA, DENTIST])
def test_that_is_never_what_another_conversation_stored(slow: Slow, n: int, what: str) -> None:
    """Sara speaks to Pebbo and writes to it meanwhile. The phone's fact is the newest one."""
    store = Store(":memory:")
    sara = store.add_person("Sara", "owner")
    store.add_memory(sara.id, "fact", DENTIST)

    async def play() -> None:
        room, phone = Talk(store, sara, slow), Talk(store, sara, slow)
        await room.says(KEEP_BY_VOICE[n], remember(SKIING))
        await phone.says(KEEP_BY_PHONE[n], remember(TEA))
        said = await room.says(THAT[n], forget_it(what))
        assert facts(store, sara) - {SKIING} == {DENTIST, TEA}
        # What Pebbo says fits what it did.
        assert (f"vergessen: {SKIING}" in said) == (SKIING not in facts(store, sara)), said
        # An explicit target still counts, from either of them.
        await phone.says("Vergiss, dass ich gern Pfefferminztee trinke.", forget_it(TEA))
        assert facts(store, sara) - {SKIING} == {DENTIST}

    asyncio.run(play())


@pytest.mark.parametrize(
    ("before", "then"),
    [
        (KEEP_BY_VOICE[0], "Forget that I like tea."),
        (KEEP_BY_VOICE[1], "Vergiss, dass ich gern Tee trinke."),
    ],
    ids=["de then en", "en then de"],
)
def test_a_wrong_choice_after_a_change_of_language_costs_no_other_fact(
    slow: Slow, tmp_path: Path, before: str, then: str
) -> None:
    with closing(Store(tmp_path / "home.db")) as store:
        sara = store.add_person("Sara", "owner")
        for fact in (DENTIST, TEA):
            store.add_memory(sara.id, "fact", fact)

        async def play() -> None:
            talk = Talk(store, sara, slow)
            await talk.says(before, remember(SKIING))
            said = await talk.says(then, forget_it(DENTIST))
            assert "vergessen: " not in said

        asyncio.run(play())
        assert facts(store, sara) == {DENTIST, TEA, SKIING}
    with closing(Store(tmp_path / "home.db")) as store:

        async def play_again() -> None:
            # Nothing was said in this conversation yet that "that" could mean.
            for text in THAT:
                said = await Talk(store, sara, slow).says(text, forget_it(DENTIST))
                assert "vergessen: " not in said

        asyncio.run(play_again())
        assert facts(store, sara) == {DENTIST, TEA, SKIING}


@BOTH_LANGUAGES
@pytest.mark.parametrize("what", ["das", "zuletzt", SKIING])
def test_that_is_not_the_fact_before_the_one_that_got_lost(slow: Slow, n: int, what: str) -> None:
    store = Store(":memory:")
    sara = store.add_person("Sara", "owner")

    async def play() -> None:
        talk = Talk(store, sara, slow)
        await talk.says(KEEP_BY_VOICE[n], remember(SKIING))
        await talk.says(KEEP_BY_PHONE[n], BROKEN)
        said = await talk.says(THAT[n], forget_it(what))
        assert facts(store, sara) == {SKIING}
        assert "vergessen: " not in said

    asyncio.run(play())
