"""Conversations with a core set to English, in the pipeline as the core puts it together.

The stage and its stand-ins are those of ``test_turns_on_stage``. Speech recognition, the models and
the voice are not real, so this shows what Pebbo's own rules and sentences do in English, not how well
an English model or voice does. After each scene everything a model was told and everything that was
played is looked through for German.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable, Iterator

import pytest
from fake_ollama import Call, fake_ollama
from routine_probe import TURN_OFF, TURN_ON
from test_both_languages import GERMAN
from test_floor import Play, Scene
from test_routine_chat import YES
from test_turn_speakers import GUEST
from voice_stage import LIGHT, Stage

from pebbo.approvals.service import ASK_OWNER, ASK_OWNER_YOURSELF
from pebbo.languages import Phrase
from pebbo.lists import entry_book
from pebbo.routines.storage import routine_book
from pebbo.routines.tools import DISCARDED, SAVE_QUESTION
from pebbo.tools.mcp import DONE
from pebbo.tools.registry import GUEST_UNKNOWN
from pebbo.voice.assistant import LEFT_UNDONE, NO_YES_ANY_MORE

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

SWITCH_ON = "Turn on the Küchenlicht"
FACT = "Mag Quittenmus"  # Stored in German before the owner chose English.
REMEMBER: Call = ("remember", {"text": "Likes quince jelly", "explicit": True})
REMIND: Call = ("set_reminder", {"text": "Water the plants", "in_minutes": 75})
CANCEL: Call = ("cancel_reminder", {"what": "Water the plants"})
UNLOCK: Call = (TURN_OFF, {"name": "Haustür"})
TEACH: Call = ("teach_routine", {"text": "Turn on the Küchenlicht every morning at half past six"})
ROUTINE = {
    "name": "Morning light",
    "trigger": {"type": "time", "at": "06:30"},
    "actions": [
        {"type": "tool", "tool": TURN_ON, "arguments": {"name": "Küchenlicht"}, "spoken": "turn on the light"}
    ],
}
# Names in this home, what someone stored, and the values with which the second look answers.
NOT_PEBBOS = re.compile(
    rf"Küchenlicht|Küche|Haustür|Wohnzimmer|{FACT}|\b(?:bitte|zustimmung|frage|aenderung|ablehnung|anderes)\b"
)


def german_in(stage: Stage) -> list[str]:
    """Everything German that a model was told or a person heard."""
    texts = [*stage.played, *stage.seen]
    texts += [json.dumps(body, ensure_ascii=False) for body in stage.requests()]
    found = []
    for text in texts:
        own = NOT_PEBBOS.sub("", text)
        found += [own[max(0, m.start() - 60) : m.end() + 60] for m in GERMAN.finditer(own)]
    return found


@pytest.fixture
def play(monkeypatch: pytest.MonkeyPatch) -> Iterator[Play]:
    with fake_ollama(lambda _kind, _body: {}) as ollama:

        async def run(scene: Scene) -> None:
            stage = Stage(ollama, wake=True, language="en")
            stage.store.add_memory(stage.sara.id, "fact", FACT)
            async with stage.running(monkeypatch):
                await scene(stage)
                assert german_in(stage) == []

        yield lambda scene: asyncio.run(run(scene))


async def ask(stage: Stage, text: str, *calls: Call, who: int | None = None, **script: object) -> None:
    """Someone says one sentence, and everything that follows from it happens."""
    stage.played.clear()
    stage.does(*calls, **script)  # type: ignore[arg-type]
    await stage.say(who or stage.sara.id, text)
    await stage.silence()


def test_waking_acting_and_confirming(play: Play, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scene(stage: Stage) -> None:
        await ask(stage, f"Hey Pebbo, {SWITCH_ON}", LIGHT)
        assert stage.lit() == 1 and stage.played == ["Will do!", DONE.en]
        prompt = stage.seen[-1]
        assert "You are Pebbo" in prompt and "Sara" in prompt
        assert FACT in prompt, "what was stored stays as it was written"

    play(scene)


def test_nothing_happens_before_pebbo_is_called(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scene() -> None:
        with fake_ollama(lambda _kind, _body: {}) as ollama:
            async with Stage(ollama, wake=True, language="en").running(monkeypatch, awake=False) as stage:
                await ask(stage, SWITCH_ON, LIGHT)
                assert stage.lit() == 0 and stage.played == [] and stage.turns() == []
                await ask(stage, f"Hey Pebbo, {SWITCH_ON}", LIGHT)
                assert stage.lit() == 1

    asyncio.run(scene())


async def asked_for_light(stage: Stage) -> Callable[[], None]:
    """Sara asked for the light, and Pebbo still thinks about whether she really wants it."""
    stage.does(LIGHT)
    release = stage.hold("consent")
    await stage.say(stage.sara.id, SWITCH_ON)
    await stage.while_thinking("consent")
    await stage.until(lambda: stage.will_do in stage.played and not stage.speaking)
    return release.set


def test_an_interruption_leaves_the_request_undone_and_says_so(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        release = await asked_for_light(stage)
        stage.quiet()
        stage.answer = "It will be sunny tomorrow."
        await stage.start_speaking()
        release()
        await stage.stop_speaking(stage.sara.id)
        await stage.transcript("What will the weather be like tomorrow?")
        await stage.silence()
        assert stage.lit() == 0
        assert " ".join(stage.played) == f"Will do! It will be sunny tomorrow. {LEFT_UNDONE.en}"

    play(scene)


@pytest.mark.parametrize("word", ["Mhm.", "Okay, thanks!", "Thank you so much, Pebbo", "Right"])
def test_a_short_word_in_between_cancels_nothing(play: Play, word: str) -> None:
    async def scene(stage: Stage) -> None:
        release = await asked_for_light(stage)
        await stage.say(stage.sara.id, word)
        release()
        await stage.silence()
        assert stage.lit() == 1 and stage.played == ["Will do!", DONE.en]

    play(scene)


@pytest.mark.parametrize("word", ["Stop", "Wait", "No, don't", "Never mind", "Cancel that"])
def test_a_stop_comes_before_the_action(play: Play, word: str) -> None:
    async def scene(stage: Stage) -> None:
        release = await asked_for_light(stage)
        stage.quiet()
        stage.answer = "Okay."
        await stage.say(stage.sara.id, word)
        release()
        await stage.silence()
        assert stage.lit() == 0 and DONE.en not in stage.played

    play(scene)


def test_stop_silences_pebbo(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        stage.sentence_seconds = 5.0
        stage.answer = "Once there was a hedgehog."
        await stage.say(stage.sara.id, "Please tell me a long story")
        await stage.until(lambda: stage.speaking)
        stage.sentence_seconds, stage.answer = 0.12, "Okay."
        began = time.monotonic()
        await stage.say(stage.sara.id, "Stop")
        await stage.silence()
        assert time.monotonic() - began < 4 and "Once there was a hedgehog." not in stage.played

    play(scene)


@pytest.mark.parametrize("goodbye", ["goodbye", "bye", "good night"])
def test_a_request_with_a_goodbye_is_done_and_ends_the_conversation(play: Play, goodbye: str) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(LIGHT)
        text = f"{SWITCH_ON}, {goodbye}"
        release = await stage.say_with_goodbye(stage.sara.id, text, "consent")
        conversation = stage.state.conversation
        release()
        await stage.silence()
        assert stage.lit() == 1 and stage.played == ["Goodbye!", DONE.en]
        await stage.until(lambda: stage.state.conversation == conversation + 1)

    play(scene)


def test_a_second_goodbye_drops_what_is_still_open(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(LIGHT)
        release = await stage.say_with_goodbye(stage.sara.id, f"{SWITCH_ON}, goodbye", "consent")
        conversation = stage.state.conversation
        await stage.say(stage.sara.id, "Goodbye")
        assert stage.state.conversation == conversation, "it may be Pebbo's own voice"
        await stage.say(stage.sara.id, "Bye")
        await stage.until(lambda: stage.state.conversation == conversation + 1)
        release()
        await stage.silence()
        assert stage.lit() == 0 and stage.played == ["Goodbye!"]

    play(scene)


@pytest.mark.parametrize("last", ["Bye", "Bye Pebbo", "Goodbye"])
def test_only_an_echo_leaves_a_pending_reminder_alone(play: Play, last: str) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(REMIND, consent="zustimmung")
        release = await stage.say_with_goodbye(stage.sara.id, "Remind me in 75 minutes, bye", "decide")
        conversation = stage.state.conversation
        await stage.say(stage.sara.id, last)
        release()
        await stage.silence()
        await stage.until(lambda: stage.state.conversation == conversation + 1)
        assert len(stage.store.reminders()) == int(last == "Goodbye")

    play(scene)


def test_a_routine_waits_for_a_yes_that_a_goodbye_does_not_give(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        stage.does(TEACH, routine=ROUTINE)
        text = "Turn on the Küchenlicht every morning at half past six, goodbye"
        release = await stage.say_with_goodbye(stage.sara.id, text, "structure")
        release()
        await stage.silence()
        assert " ".join(stage.played) == f"Goodbye! {NO_YES_ANY_MORE.en}"
        assert "active" not in stage.routines()

    play(scene)


def test_another_speaker_gets_nothing_of_the_first(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        thinks = stage.hold("decide")
        await stage.say(stage.sara.id, "How long does my Quarzlibelle course take?")
        await stage.while_thinking("decide")
        stage.does(LIGHT)
        await stage.say(stage.alex.id, SWITCH_ON)
        thinks.set()
        await stage.until(lambda: stage.lit() == 1)
        await stage.silence()
        prompt = stage.seen[-1]
        assert "Alex" in prompt and "Sara" not in prompt
        assert FACT not in prompt and "Quarzlibelle" not in prompt

    play(scene)


def test_a_guest_hears_nothing_personal_and_switches_nothing(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        # Sara's conversation is over, a voice nobody knows begins one.
        await ask(stage, "Goodbye")
        await ask(stage, "Hey Pebbo, please remember that I like quince jelly", REMEMBER, who=GUEST)
        assert stage.played[-1] in GUEST_UNKNOWN.en
        await ask(stage, SWITCH_ON, LIGHT, who=GUEST)
        prompt = stage.seen[-1]
        assert stage.lit() == 0 and DONE.en not in stage.played
        assert "Sara" not in prompt and FACT not in prompt
        assert "talking to a guest" in prompt and "Never promise that you will recognise it soon" in prompt
        assert [memory.text for memory in stage.store.memories(stage.sara.id)] == [FACT]

    play(scene)


async def taught(stage: Stage) -> None:
    await ask(stage, "Turn on the Küchenlicht every morning at half past six", TEACH, routine=ROUTINE)
    said = " ".join(stage.played)
    assert "Every day at 06:30" in said and SAVE_QUESTION.en in said and stage.routines() == ["draft"]


@pytest.mark.parametrize("yes", ["Yes", "Yes, please", "Yeah, save it"])
def test_a_short_yes_saves_the_routine(play: Play, yes: str) -> None:
    async def scene(stage: Stage) -> None:
        await taught(stage)
        await ask(stage, yes, YES)
        assert stage.routines() == ["active"]

    play(scene)


@pytest.mark.parametrize(
    ("no", "meaning"),
    [
        ("No", "ablehnung"),
        ("No, thanks", "ablehnung"),
        ("I don't want that", "ablehnung"),
        ("Not yet", "anderes"),
        ("Maybe", "anderes"),
        ("Yes, but at seven", "aenderung"),
        ("Yes, but when exactly?", "frage"),
    ],
)
def test_a_no_is_never_a_yes(play: Play, no: str, meaning: str) -> None:
    """The first look takes it for a yes. As in German the second look, which reads it again, decides."""

    async def scene(stage: Stage) -> None:
        await taught(stage)
        await ask(stage, no, YES, consent=meaning)
        assert "active" not in stage.routines()
        assert (DISCARDED.en in stage.played) == (meaning == "ablehnung")

    play(scene)


@pytest.mark.parametrize(
    "no", ["Yeah no", "Sure, but not now", "Yes, but not on Sundays", "Yes, unless it rains", "Yes. Wait, no"]
)
def test_a_no_in_a_yes_saves_nothing_even_if_the_model_agrees_twice(play: Play, no: str) -> None:
    async def scene(stage: Stage) -> None:
        await taught(stage)
        await ask(stage, no, YES, consent="zustimmung")
        assert "active" not in stage.routines() and "Saved" not in " ".join(stage.played)

    play(scene)


def test_a_clear_no_discards_the_routine(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        await taught(stage)
        await ask(stage, "No, don't save it", ("discard_routine", {}))
        assert stage.played[-1] == DISCARDED.en and routine_book(stage.store).routines() == []

    play(scene)


@pytest.mark.parametrize(
    ("reply", "accept"), [("Yes, uh, please", True), ("No, I don't", False), ("Interesting", False)]
)
def test_the_offer_needs_a_clear_answer(play: Play, reply: str, accept: bool) -> None:
    async def scene(stage: Stage) -> None:
        stage.answer = "Shall I remind you to water the plants?"
        await ask(stage, "I always forget the plants")
        stage.answer = stage.will_do
        await ask(stage, reply, REMIND)
        assert bool(stage.store.reminders()) is accept

    play(scene)


def test_a_reminder_is_offered_accepted_said_and_cancelled(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        stage.answer = "Shall I remind you to water the plants?"
        await ask(stage, "I always forget the plants")
        stage.answer = stage.will_do
        await ask(stage, "Yes, please", REMIND)
        assert [reminder.text for reminder in stage.store.reminders()] == ["Water the plants"]
        assert "remind" in " ".join(stage.played)
        await ask(stage, "Cancel the reminder about the plants", CANCEL, consent="frage")
        assert len(stage.store.reminders()) == 1, "the second look found no request"
        await ask(stage, "Cancel the reminder about the plants", CANCEL)
        assert stage.store.reminders() == []
        assert "Reminder deleted:" in " ".join(stage.played)

    play(scene)


def test_an_offered_reminder_that_is_declined_is_not_planned(play: Play) -> None:
    async def scene(stage: Stage) -> None:
        stage.answer = "Shall I remind you to water the plants?"
        await ask(stage, "I always forget the plants")
        stage.answer = "All right, I won't."
        await ask(stage, "No, thanks")
        assert stage.store.reminders() == [] and stage.played == ["All right, I won't."]

    play(scene)


@pytest.mark.parametrize(
    "no", ["No, thanks", "Yeah no", "Sure, but not now", "I'm good, thanks, maybe later"]
)
@pytest.mark.parametrize(
    "wrong", [REMIND, REMEMBER, ("start_timer", {"minutes": 5}), LIGHT], ids=lambda call: call[0]
)
def test_a_no_starts_nothing_even_if_the_wrong_tool_is_chosen(play: Play, no: str, wrong: Call) -> None:
    """Both looks of the model take it for a yes."""

    async def scene(stage: Stage) -> None:
        stage.answer = "Shall I take care of that?"
        await ask(stage, "I always forget the plants")
        stage.answer = "All right, I won't."
        await ask(stage, no, wrong)
        assert stage.store.reminders() == [] and stage.lit() == 0
        assert [memory.text for memory in stage.store.memories(stage.sara.id)] == [FACT]
        assert stage.played[0] == "All right, I won't." and "timer" not in " ".join(stage.played).lower()

    play(scene)


@pytest.mark.parametrize("answer", ["Let me see.", "I've noted that."], ids=["said", "dropped"])
def test_what_a_list_holds_is_in_no_later_prompt(play: Play, answer: str) -> None:
    """The entry was written in the app, so only the spoken answer of the tool could tell it."""

    async def scene(stage: Stage) -> None:
        book = entry_book(stage.store)
        book.add(stage.sara, "list", "Shopping", ["Quince cheese"], source="app", origin="", pairing="")
        stage.answer = answer
        await ask(stage, "What is on my shopping list?", ("show_entries", {"list": "Shopping"}))
        assert "Quince cheese" in " ".join(stage.played)
        stage.answer = "Fine, thanks."
        await ask(stage, "How are you today?")
        await ask(stage, "And what do you think about hedgehogs?")
        prompts = [*stage.seen, *(json.dumps(body) for body in stage.requests())]
        assert not [prompt for prompt in prompts if "Quince cheese" in prompt]
        assert "said something from the person's lists" in stage.seen[-1]

    play(scene)


@pytest.mark.parametrize(("who", "says"), [("sara", ASK_OWNER_YOURSELF), ("alex", ASK_OWNER)])
def test_a_lock_waits_for_the_owner(play: Play, who: str, says: Phrase) -> None:
    async def scene(stage: Stage) -> None:
        voice = stage.sara.id if who == "sara" else stage.alex.id
        await ask(stage, "Unlock the Haustür", UNLOCK, who=voice)
        assert says.en in " ".join(stage.played)
        assert ("Haustür", "off") not in stage.home.switched

    play(scene)


@pytest.mark.parametrize(
    "claim", ["I've turned on the light.", "I'll remember that.", "Your reminder is set."]
)
def test_a_claim_of_something_that_did_not_happen_is_not_said(play: Play, claim: str) -> None:
    async def scene(stage: Stage) -> None:
        stage.answer = claim
        await ask(stage, "The light in here is lovely, isn't it?")
        assert claim not in stage.played

    play(scene)
