"""Where the switch of ``pebbo.providers`` sits: before the model at home, in the chat and when speaking.

Whatever a provider does, a person gets exactly one answer, and tools are chosen at home.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fake_ollama import Call, fake_ollama, tool_calls, verdict, words
from fake_provider import ADDRESS, KEY, MODEL, FakeProvider, fake_provider, trusting
from pipecat.processors.aggregators.llm_context import LLMContext
from test_floor import Scene
from test_turn_speakers import GUEST
from voice_stage import Stage

from pebbo.chat import ChatModel, ChatReply, NotPaired, TextChat
from pebbo.phones import token_hash
from pebbo.providers.service import AT_HOME, NOT_ANSWERED, STAYED, Outside, Providers, providers_for
from pebbo.providers.storage import DAILY_LIMIT
from pebbo.store import Person, Store
from pebbo.voice.local_llm import LocalOllamaLLMService

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

QUESTION = "Frag draussen, warum der Himmel blau ist"
SENT = "Warum der Himmel blau ist?"
OUTSIDE, INSIDE = "Wegen der Streuung.", "Weil er gern blau ist."


@pytest.fixture
def provider() -> Iterator[FakeProvider]:
    with fake_provider() as fake:
        yield fake


def turn_on(store: Store, person: Person, provider: FakeProvider) -> Providers:
    """The person agreed to the stand-in, and it is on."""
    # The one a running conversation already uses.
    providers = providers_for(store)
    providers._resolve, providers._tls = provider.resolve, trusting
    added = providers.book.add("Extern", ADDRESS, MODEL)
    providers.agree(added, person.id, KEY, DAILY_LIMIT)
    providers.switch(added.id, True)
    return providers


# The app's chat ------------------------------------------------------------------------


class Chat:
    """Alex's phone, with a model at home that answers and picks tools."""

    def __init__(self, path: Path, url: str) -> None:
        self.store = Store(path)
        self.alex = self.store.add_person("Alex", "owner")
        self.pairing = token_hash("synthetic-token")
        self.store.create_phone_pairing(self.alex.id, "code", time.time() + 600)
        phone = self.store.redeem_phone_pairing("code", "Testhandy", self.pairing, 5)
        assert phone is not None
        self.phone = phone.id
        self.chat = TextChat(self.store, lambda: ChatModel(f"{url}/v1", "test", "test"))

    def write(self, text: str) -> ChatReply:
        return asyncio.run(self.chat.reply(self.phone, self.alex, text, self.pairing))


@pytest.fixture
def tools() -> list[Call]:
    """The tools the model at home picks for the next messages."""
    return [("nothing", {})]


@pytest.fixture
def chat(tmp_path: Path, tools: list[Call]) -> Iterator[Chat]:
    def brain(kind: str, _body: dict[str, Any]) -> dict[str, Any]:
        if kind == "consent":
            return verdict("zustimmung")
        return tool_calls(*tools) if kind == "decide" else words(INSIDE)

    with fake_ollama(brain) as ollama:
        chat = Chat(tmp_path / "pebbo.sqlite3", ollama.url)
        chat.asked = ollama.asked  # type: ignore[attr-defined]
        yield chat
        chat.store.close()


def at_home(chat: Chat, kind: str) -> int:
    return len(chat.asked(kind))  # type: ignore[attr-defined]


def test_the_chat_stays_at_home_by_default(chat: Chat) -> None:
    assert chat.write(QUESTION) == ChatReply(INSIDE, "neutral", [])


def test_the_chat_says_that_a_private_question_stayed(chat: Chat, provider: FakeProvider) -> None:
    turn_on(chat.store, chat.alex, provider)
    private = "warum man Brustkrebs bekommt"
    assert chat.write(f"Frag draussen, {private}") == ChatReply(INSIDE, "neutral", [STAYED])
    assert chat.write("Warum ist der Himmel blau?") == ChatReply(INSIDE, "neutral", [])  # Nobody asked.
    assert not provider.requests


def test_a_hard_question_in_the_chat_is_answered_outside(chat: Chat, provider: FakeProvider) -> None:
    turn_on(chat.store, chat.alex, provider)
    assert chat.write("Ich mag Quitten.").answer == INSIDE  # This stays, and so does the memory of it.
    assert not provider.requests
    assert chat.write(QUESTION) == ChatReply(OUTSIDE, "neutral", [])
    [request] = provider.requests
    assert "Quitten" not in request.content.decode() and "Alex" not in request.content.decode()
    # Tools were chosen at home, both times. The answer was written at home only the first time.
    assert (at_home(chat, "decide"), at_home(chat, "answer")) == (2, 1)
    assert chat.chat.history(chat.phone)[-1]["content"] == OUTSIDE


def test_when_the_provider_fails_the_chat_answers_once_with_one_short_note(
    chat: Chat, provider: FakeProvider
) -> None:
    turn_on(chat.store, chat.alex, provider)
    provider.status = 503
    assert chat.write(QUESTION) == ChatReply(INSIDE, "neutral", [NOT_ANSWERED])
    assert len(provider.requests) == 1 and at_home(chat, "answer") == 1


def test_a_provider_cannot_claim_that_something_was_done(chat: Chat, provider: FakeProvider) -> None:
    turn_on(chat.store, chat.alex, provider)
    provider.reply["choices"][0]["message"]["content"] = f"{OUTSIDE} Ich habe es mir gemerkt."
    assert chat.write(QUESTION).answer == OUTSIDE


def test_a_yes_to_an_answer_from_outside_is_no_sentence_that_was_lost(
    chat: Chat, tools: list[Call], provider: FakeProvider
) -> None:
    turn_on(chat.store, chat.alex, provider)
    tools[:] = [("remember", {"text": "Mag Quitten", "explicit": True})]
    chat.write("Merk dir, dass ich Quitten mag.")
    tools[:] = [("nothing", {})]
    assert chat.write(QUESTION).answer == OUTSIDE
    chat.write("Ja")
    tools[:] = [("forget", {"what": "das"})]
    # Nothing is still open between the fact and "das", so Pebbo knows which fact to ask about.
    assert chat.write("Vergiss das").answer == "Soll ich «Mag Quitten» vergessen?"
    tools[:] = [("forget", {"what": "Mag Quitten"})]
    assert chat.write("Ja").actions == ["Okay, vergessen: Mag Quitten."]
    assert chat.store.facts(chat.alex.id) == []


def test_unpairing_the_phone_ends_a_question_under_way(chat: Chat, provider: FakeProvider) -> None:
    turn_on(chat.store, chat.alex, provider)
    provider.before = lambda: chat.store.remove_phone(chat.phone)
    with pytest.raises(NotPaired):
        chat.write(QUESTION)


@pytest.mark.parametrize(("text", "gone"), [("Ja, mach das", False), ("Sag die Erinnerung an Tee ab", True)])
def test_a_yes_to_an_answer_from_outside_cancels_no_reminder(
    chat: Chat, provider: FakeProvider, tools: list[Call], text: str, gone: bool
) -> None:
    turn_on(chat.store, chat.alex, provider)
    provider.reply["choices"][0]["message"]["content"] = f"{OUTSIDE} Möglich wäre auch, den Tee zu streichen."
    reminder = chat.store.add_reminder(chat.alex.id, "Tee", time.time() + 3600)
    assert chat.write(QUESTION).answer.startswith(OUTSIDE)
    # Whatever the model at home makes of it.
    tools[:] = [("cancel_reminder", {"what": "Tee"})]
    actions = chat.write(text).actions
    assert chat.store.reminders() == ([] if gone else [reminder])
    assert any(action.startswith("Erinnerung gelöscht: Tee, ") for action in actions) is gone


# Speaking ------------------------------------------------------------------------------


@pytest.fixture
def play(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    with fake_ollama(lambda _kind, _body: {}) as ollama:

        async def run(scene: Scene) -> None:
            async with Stage(ollama, wake=True).running(monkeypatch) as stage:
                stage.answer = INSIDE
                await scene(stage)

        yield lambda scene: asyncio.run(run(scene))


def test_only_a_recognised_persons_question_is_asked_outside(play: Any, provider: FakeProvider) -> None:
    async def scene(stage: Stage) -> None:
        turn_on(stage.store, stage.sara, provider)
        at_home = len(stage.seen)
        await stage.say(GUEST, f"Hey Pebbo, {QUESTION}")
        await stage.silence()
        assert stage.played == [INSIDE] and not provider.requests

        await stage.say(stage.sara.id, f"Hey Pebbo, {QUESTION}")
        await stage.silence()
        assert stage.played == [INSIDE, OUTSIDE] and len(stage.seen) == at_home + 1
        [request] = provider.requests
        assert request.body["messages"][-1]["content"] == SENT

        # Pebbo knows afterwards what was said, at home.
        await stage.say(stage.sara.id, "Pebbo, das klingt ja wirklich spannend")
        await stage.silence()
        assert OUTSIDE in stage.seen[-1] and len(provider.requests) == 1

    play(scene)


def test_when_the_provider_fails_pebbo_answers_itself_once(play: Any, provider: FakeProvider) -> None:
    async def scene(stage: Stage) -> None:
        turn_on(stage.store, stage.sara, provider)
        provider.status = 500
        await stage.say(stage.sara.id, f"Hey Pebbo, {QUESTION}")
        await stage.silence()
        assert " ".join(stage.played) == f"{INSIDE} {NOT_ANSWERED}" and len(provider.requests) == 1

        await stage.say(stage.sara.id, "Pebbo, frag draussen, warum man Brustkrebs bekommt")
        await stage.silence()
        assert " ".join(stage.played).endswith(f"{INSIDE} {STAYED}") and len(provider.requests) == 1

    play(scene)


def test_deleting_the_voice_ends_a_spoken_question(play: Any, provider: FakeProvider) -> None:
    async def scene(stage: Stage) -> None:
        turn_on(stage.store, stage.sara, provider)
        provider.before = lambda: stage.store.reset_voice(stage.sara.id)
        await stage.say(stage.sara.id, f"Hey Pebbo, {QUESTION}")
        await stage.silence()
        assert OUTSIDE not in stage.played

    play(scene)


def test_a_question_from_a_removed_body_is_not_sent(play: Any, provider: FakeProvider) -> None:
    async def scene(stage: Stage) -> None:
        turn_on(stage.store, stage.sara, provider)
        there = [True]
        stage.state.allowed = lambda: there[0]
        provider.looking_up = lambda: there.__setitem__(0, False)
        await stage.say(stage.sara.id, f"Hey Pebbo, {QUESTION}")
        await stage.silence()
        assert not there[0] and not provider.requests

    play(scene)


def test_a_spoken_yes_to_an_answer_from_outside_cancels_no_reminder(
    play: Any, provider: FakeProvider
) -> None:
    async def scene(stage: Stage) -> None:
        turn_on(stage.store, stage.sara, provider)
        reminder = stage.store.add_reminder(stage.sara.id, "Tee", time.time() + 3600)
        await stage.say(stage.sara.id, f"Hey Pebbo, {QUESTION}")
        await stage.silence()
        assert stage.played == [OUTSIDE]
        stage.does(("cancel_reminder", {"what": "Tee"}), consent="bitte")
        await stage.say(stage.sara.id, "Pebbo, ja, mach das bitte")
        await stage.silence()
        assert stage.store.reminders() == [reminder]
        await stage.say(stage.sara.id, "Pebbo, sag die Erinnerung an Tee ab")
        await stage.silence()
        assert not stage.store.reminders()

    play(scene)


def test_speaking_again_drops_the_question_under_way(play: Any, provider: FakeProvider) -> None:
    async def scene(stage: Stage) -> None:
        providers = turn_on(stage.store, stage.sara, provider)
        arrived, done = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()

        def hold() -> None:
            loop.call_soon_threadsafe(arrived.set)
            done.wait(20)

        provider.before = hold
        try:
            await stage.say(stage.sara.id, f"Hey Pebbo, {QUESTION}")
            await asyncio.wait_for(arrived.wait(), 10)
            await stage.say(stage.sara.id, "Pebbo, vergiss das bitte wieder und erzähl einen Witz")
            await stage.silence()
        finally:
            done.set()
        assert stage.played == [INSIDE] and len(provider.requests) == 1
        assert [request.outcome for request in providers.book.requests()] == ["stopped"]

    play(scene)


@pytest.mark.parametrize(
    ("asked", "expected"),
    [
        (Outside(answer=OUTSIDE), [OUTSIDE]),
        (AT_HOME, [INSIDE]),
        (Outside(note=STAYED), [INSIDE, f" {STAYED}"]),
    ],
)
def test_the_language_model_service_says_the_answer_from_outside_instead(
    monkeypatch: pytest.MonkeyPatch, asked: Outside, expected: list[str]
) -> None:
    said: list[str] = []

    async def scene() -> None:
        context = LLMContext()

        async def outside(given: LLMContext) -> Outside:
            assert given is context
            return asked

        async def at_home(_self: Any, _context: LLMContext) -> None:
            said.append(INSIDE)

        async def push(text: str) -> None:
            said.append(text)

        monkeypatch.setattr(LocalOllamaLLMService.__mro__[1], "_process_context", at_home, raising=False)
        service = LocalOllamaLLMService(
            base_url="http://127.0.0.1:1/v1",
            settings=LocalOllamaLLMService.Settings(model="test"),
            outside=outside,
        )
        monkeypatch.setattr(service, "_push_llm_text", push)
        await service._process_context(context)
        await service._client.close()

    asyncio.run(scene())
    assert said == expected
