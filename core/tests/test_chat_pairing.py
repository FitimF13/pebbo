"""A phone's chat belongs to its pairing: it ends with it and is never handed to the next one.

The database gives the numbers of removed phones and people away again, so the tests remove
and add them until a number comes back, also while Pebbo is still thinking about a message.
"""

import asyncio
import threading
from collections.abc import Callable, Coroutine, Iterator
from typing import Any

import httpx
import pytest
from clients import local_client
from number_reuse import give_numbers_again

from pebbo import phones
from pebbo.app import create_app
from pebbo.chat import ROLE_CHANGED, ChatModel, ChatReply, NotPaired, TextChat
from pebbo.delivery import delivery_for
from pebbo.routines.storage import routine_book
from pebbo.routines.tools import NOTHING_OPEN, SAVE_QUESTION
from pebbo.store import QUOTED_SUMMARY, WITHDRAWN_SUMMARY, Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.registry import ContextSource, ToolContext
from pebbo.voice import assistant
from pebbo.voice.brevity import shorten

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

Actions = list[tuple[str, dict[str, Any]]]
SURPRISE = "Ich plane eine Überraschung für Alex"
REMEMBER: Actions = [("remember", {"text": "Plant eine Überraschung", "explicit": True})]
TEACH: Actions = [
    (
        "teach_routine",
        {
            "name": "Guten Morgen",
            "trigger": {"type": "time", "at": "7 Uhr", "weekdays": ["werktags"]},
            "actions": [{"type": "say", "text": "Guten Morgen"}],
        },
    )
]
CONFIRM: Actions = [("confirm_routine", {})]
# Nothing listens here. Every request to a model is answered by the stand-in below.
NO_SERVER = "http://127.0.0.1:1/v1"


class Model:
    """Stands in for Ollama: the answer model and the action agent, which can take their time."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.actions: Actions = []
        self.prompts: list[list[dict[str, Any]]] = []
        # Called while the action agent decides, or while the answer is written.
        self.deciding: Callable[[], object] | None = None
        self.answering: Callable[[], object] | None = None

        def complete(_base_url: str, _model: str, messages: list[dict[str, Any]], **_options: Any) -> str:
            self.prompts.append(messages)
            if self.answering is not None:
                self.answering()
            return "[neutral] Gern."

        def choose_actions(
            _base_url: str, _model: str, _tools: Any, *_known: Any, timeout: float = 30.0, **_options: Any
        ) -> Actions:
            if self.deciding is not None:
                self.deciding()
            actions, self.actions = self.actions, []
            return actions

        def check_consent(*_asked: Any, **_options: Any) -> str:
            return "given"

        def unexpected(*_request: Any, **_options: Any) -> bytes:
            self.unexpected += 1
            raise AssertionError("A request to a model that the test does not stand in for")

        self.unexpected = 0
        monkeypatch.setattr("pebbo.chat.complete", complete)
        monkeypatch.setattr(assistant, "choose_actions", choose_actions)
        monkeypatch.setattr(assistant, "check_consent", check_consent)
        monkeypatch.setattr("pebbo.voice.ollama_setup.llm_request", unexpected)
        monkeypatch.setattr("pebbo.voice.actions.llm_request", unexpected)


class Home:
    """A Pebbo with an owner, the control centre and phones that pair with it."""

    def __init__(self, store: Store, model: Model) -> None:
        self.store = store
        self.model = model
        self.alex = store.add_person("Alex", "owner")
        self.registry = builtin_tools()
        self.chat = TextChat(store, lambda: ChatModel(NO_SERVER, "test", "test"), self.registry)
        self.client = local_client(create_app(store=store, chat=self.chat))

    def mobile(self) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=self.client.app, client=("192.168.1.21", 50000))
        return httpx.AsyncClient(transport=transport, base_url="http://192.168.1.20:8100")

    def pair(self, person: Person) -> tuple[int, str]:
        """Pair a phone for the person. Returns the phone's number and its token."""
        code = self.client.post("/api/control/phones/pairings", json={"person_id": person.id}).json()["code"]
        paired = self.client.post("/api/app/pair", json={"code": code, "name": "Testhandy"}).json()
        return int(paired["phone"]["id"]), str(paired["token"])

    def write(self, token: str, text: str, actions: Actions | None = None) -> Any:
        self.model.actions = list(actions or [])
        return self.client.post("/api/app/chat", json={"text": text}, headers=bearer(token))

    def asked(self) -> list[str]:
        """What the answer model got for the last message: Pebbo's context, then the conversation."""
        return [str(message["content"]) for message in self.model.prompts[-1]]

    def facts(self, person: Person) -> list[str]:
        return [memory.text for memory in self.store.facts(person.id)]


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def home(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Home:
    monkeypatch.setenv("PEBBO_HOST", "0.0.0.0")  # noqa: S104 - only read, nothing binds
    monkeypatch.delenv("PEBBO_APP_ADDRESS", raising=False)
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])
    return Home(Store(tmp_path / "pebbo.sqlite3"), Model(monkeypatch))


@pytest.fixture(autouse=True)
def only_the_stand_in(home: Home) -> Iterator[None]:
    yield
    assert home.model.unexpected == 0


@pytest.mark.parametrize("ending", ["app", "control centre", "person removed"])
def test_a_chat_ends_with_its_pairing(home: Home, ending: str) -> None:
    sara = home.store.add_person("Sara", "adult")
    phone, token = home.pair(sara)
    assert home.write(token, SURPRISE).status_code == 200
    assert len(home.chat.history(phone)) == 2

    if ending == "app":
        assert home.client.delete("/api/app/me", headers=bearer(token)).status_code == 204
    elif ending == "control centre":
        assert home.client.delete(f"/api/control/phones/{phone}").status_code == 204
    else:
        assert home.client.delete(f"/api/control/people/{sara.id}").status_code == 204

    assert home.chat.history(phone) == [], "what was written is dropped at once"
    assert home.write(token, "Was plane ich?", REMEMBER).status_code == 401
    assert len(home.model.prompts) == 1, "the model is not asked for a phone that is not paired"
    assert home.chat.history(phone) == []


@pytest.mark.parametrize("removed", ["in the control centre", "in the database"])
def test_reused_numbers_do_not_inherit_a_chat(home: Home, removed: str) -> None:
    sara = home.store.add_person("Sara", "adult")
    phone, token = home.pair(sara)
    home.write(token, SURPRISE)

    if removed == "in the control centre":
        home.client.delete(f"/api/control/people/{sara.id}")
    else:
        home.store.remove_person(sara.id)  # However a person and their phones went away.
    give_numbers_again(home.store)
    mia = home.store.add_person("Mia", "adult")
    new_phone, new_token = home.pair(mia)
    assert (mia.id, new_phone) == (sara.id, phone), "the database gave both numbers away again"

    assert home.write(new_token, "Hallo").status_code == 200
    context, *conversation = home.asked()
    assert conversation == ["Hallo"]
    assert "Mia" in context and "Sara" not in context
    assert home.write(token, "Was plane ich?").status_code == 401
    assert home.chat.history(new_phone) == [
        {"role": "user", "content": "Hallo"},
        {"role": "assistant", "content": "Gern."},
    ]


def test_pairing_again_starts_an_empty_chat(home: Home) -> None:
    phone, token = home.pair(home.alex)
    home.write(token, SURPRISE)
    home.store.remove_phone(phone)
    give_numbers_again(home.store)

    new_phone, new_token = home.pair(home.alex)
    assert new_phone == phone
    home.write(new_token, "Hallo")
    assert home.asked()[1:] == ["Hallo"], "another phone may hold the new token"


@pytest.mark.parametrize("change", ["role", "voice"])
def test_a_queued_message_uses_the_current_role_and_voice(
    home: Home, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from test_approvals import set_role

    _, token = home.pair(home.alex)
    home.store.add_memory(home.alex.id, "summary", SURPRISE, source=QUOTED_SUMMARY)
    started, queued, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    reply = home.chat.reply
    question = "Vergiss das" if change == "voice" else "Was ist eingeschaltet?"

    async def observe(phone_id: int, person: Person, text: str, pairing: str) -> ChatReply:
        # The route has authenticated the second message. It now waits for the first.
        if text == question:
            queued.set()
        return await reply(phone_id, person, text, pairing)

    async def devices(_context: ToolContext) -> str:
        started.set()
        await release.wait()
        return "Schreibtischlampe"

    async def write() -> None:
        async with home.mobile() as mobile:

            async def send(text: str) -> httpx.Response:
                return await mobile.post("/api/app/chat", headers=bearer(token), json={"text": text})

            first = asyncio.create_task(send("Hallo"))
            await asyncio.wait_for(started.wait(), 5)
            second = asyncio.create_task(send(question))
            try:
                await asyncio.wait_for(queued.wait(), 5)
                if change == "role":
                    set_role(home.store, home.alex, "adult")
                else:
                    assert home.client.delete(f"/api/control/people/{home.alex.id}/voice").status_code == 204
            finally:
                release.set()
            assert (await first).status_code == 200
            assert (await second).status_code == 200

    home.registry.add_context(ContextSource("devices", devices, permission="owner"))
    monkeypatch.setattr(home.chat, "reply", observe)
    asyncio.run(write())
    assert home.asked()[-1] == question
    if change == "role":
        # The first message was still reading devices when the role changed.
        assert "Schreibtischlampe" not in home.model.prompts[0][0]["content"]
        assert "Schreibtischlampe" not in home.asked()[0]
        assert "Alex (erwachsen)" in home.asked()[0]
    else:
        assert SURPRISE not in home.asked()[0]
        assert home.store.memories(home.alex.id, kind="summary")[0].source == WITHDRAWN_SUMMARY


def test_a_role_change_during_the_decision_lookup_blocks_its_owner_context(home: Home) -> None:
    from test_approvals import set_role

    phone, token = home.pair(home.alex)
    lookups = 0
    decisions: list[bool] = []
    home.model.deciding = lambda: decisions.append(True)

    async def devices(_context: ToolContext) -> str:
        nonlocal lookups
        lookups += 1
        if lookups == 2:
            set_role(home.store, home.alex, "adult")
        return "Schreibtischlampe"

    home.registry.add_context(ContextSource("devices", devices, permission="owner"))
    reply = home.write(token, "Was ist eingeschaltet?")
    assert reply.status_code == 200 and "Rolle" in reply.json()["answer"]
    assert home.chat.history(phone) == []
    assert lookups == 2
    assert decisions == []
    assert home.write(token, "Hallo").status_code == 200
    assert "Schreibtischlampe" not in home.asked()[0]


@pytest.mark.parametrize("change", ["role", "pairing"])
def test_what_ends_while_the_answer_is_prepared_leaves_nothing_in_the_chat(
    home: Home, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from test_approvals import set_role

    phone, token = home.pair(home.alex)

    def change_then_shorten(text: str) -> str:
        # The first look after the models is over. Another request can still change something.
        if change == "role":
            set_role(home.store, home.alex, "adult")
        else:
            home.store.remove_phone(phone)
        return shorten(text)

    monkeypatch.setattr("pebbo.chat.shorten", change_then_shorten)
    reply = home.write(token, SURPRISE)

    assert "Gern" not in reply.text and home.chat.history(phone) == []
    if change == "role":
        assert reply.status_code == 200 and reply.json()["answer"] == ROLE_CHANGED
    else:
        assert reply.status_code == 401


@pytest.mark.parametrize("remove_person", [False, True], ids=["phone", "person"])
def test_unpairing_during_context_starts_neither_model(home: Home, remove_person: bool) -> None:
    sara = home.store.add_person("Sara", "adult")
    _, other = home.pair(home.alex if remove_person else sara)
    phone, token = home.pair(sara)
    home.store.add_memory(sara.id, "fact", SURPRISE)
    started, release = asyncio.Event(), asyncio.Event()
    decisions: list[bool] = []
    home.model.deciding = lambda: decisions.append(True)

    async def devices(_context: ToolContext) -> str:
        started.set()
        await release.wait()
        return "Lampe"

    async def revoke() -> str:
        home.registry.add_context(ContextSource("devices", devices))
        async with home.mobile() as mobile:
            pending = asyncio.create_task(
                mobile.post("/api/app/chat", headers=bearer(token), json={"text": "Was plane ich?"})
            )
            await asyncio.wait_for(started.wait(), 5)
            try:
                if remove_person:
                    assert home.client.delete(f"/api/control/people/{sara.id}").status_code == 204
                    give_numbers_again(home.store)
                    person = home.store.add_person("Mia", "adult")
                    assert person.id == sara.id
                else:
                    assert home.client.delete(f"/api/control/phones/{phone}").status_code == 204
                    give_numbers_again(home.store)
                    person = sara
                new_phone, new_token = home.pair(person)
                assert new_phone == phone
            finally:
                release.set()
            assert (await pending).status_code == 401
            return new_token

    new_token = asyncio.run(revoke())
    assert (len(home.model.prompts), len(decisions)) == (0, 0)
    assert home.chat.history(phone) == []
    assert home.write(new_token, "Hallo").status_code == 200
    assert home.asked()[1:] == ["Hallo"]
    assert home.write(other, "Hallo").status_code == 200
    if remove_person:
        assert SURPRISE not in home.asked()[0]
    else:
        assert SURPRISE in home.asked()[0]


def test_unpairing_one_phone_leaves_the_other_pending_message_alone(home: Home) -> None:
    first, token = home.pair(home.alex)
    second, other = home.pair(home.alex)
    ready, release = asyncio.Event(), asyncio.Event()
    waiting = 0

    async def devices(_context: ToolContext) -> str:
        nonlocal waiting
        waiting += 1
        if waiting == 2:
            ready.set()
        await release.wait()
        return "Lampe"

    async def write() -> None:
        async with home.mobile() as mobile:
            one = asyncio.create_task(
                mobile.post("/api/app/chat", headers=bearer(token), json={"text": SURPRISE})
            )
            two = asyncio.create_task(
                mobile.post("/api/app/chat", headers=bearer(other), json={"text": "Hallo"})
            )
            try:
                await asyncio.wait_for(ready.wait(), 5)
                assert home.client.delete(f"/api/control/phones/{first}").status_code == 204
            finally:
                release.set()
            assert (await one).status_code == 401
            assert (await two).status_code == 200

    home.registry.add_context(ContextSource("devices", devices))
    asyncio.run(write())
    assert len(home.model.prompts) == 1 and home.asked()[1:] == ["Hallo"]
    assert home.chat.history(first) == []
    assert [message["content"] for message in home.chat.history(second)] == ["Hallo", "Gern."]


def test_queued_answer_checks_the_database_when_its_worker_starts(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    phone, token = home.pair(home.alex)
    assert home.write(token, "Hallo").status_code == 200
    home.model.prompts.clear()
    to_thread = asyncio.to_thread
    revoked = threading.Event()
    resumed = threading.Event()

    def queue_answer(job: Callable[..., Any], *args: Any, **kwargs: Any) -> Coroutine[Any, Any, Any]:
        # Only the answer waits for a worker. The decision must be free to start in parallel.
        monkeypatch.setattr(asyncio, "to_thread", to_thread)

        def start_late() -> Any:
            if not revoked.wait(5):
                raise TimeoutError
            resumed.set()
            return job(*args, **kwargs)

        return to_thread(start_late)

    def revoke() -> None:
        home.store.remove_phone(phone)  # No notification to the chat.
        revoked.set()

    monkeypatch.setattr(asyncio, "to_thread", queue_answer)
    home.model.deciding = revoke
    assert home.write(token, SURPRISE, REMEMBER).status_code == 401
    assert resumed.is_set()
    assert home.model.prompts == []
    assert home.facts(home.alex) == []
    assert home.chat.history(phone) == []


@pytest.mark.parametrize("revoked", ["phone removed", "person removed", "person replaced"])
def test_ending_a_pairing_while_pebbo_decides_stops_the_action(home: Home, revoked: str) -> None:
    sara = home.store.add_person("Sara", "adult")
    phone, token = home.pair(sara)
    home.write(token, "Hallo")

    def revoke() -> None:
        if revoked == "phone removed":
            home.store.remove_phone(phone)
            return
        home.store.remove_person(sara.id)
        if revoked == "person replaced":
            # Someone new gets both numbers while the answer for Sara is still in the making.
            give_numbers_again(home.store)
            assert home.store.add_person("Mia", "adult").id == sara.id
            assert home.pair(sara)[0] == phone

    home.model.deciding = revoke
    reply = home.write(token, f"Merk dir: {SURPRISE}", REMEMBER)

    assert reply.status_code == 401 and "Gern" not in reply.text
    assert home.store.all_memories() == [], "nothing is kept for whoever has the number now"
    assert home.chat.history(phone) == []


def test_ending_a_pairing_while_pebbo_answers_keeps_and_sends_nothing(home: Home) -> None:
    phone, token = home.pair(home.alex)
    home.write(token, "Hallo")

    home.model.answering = lambda: home.store.remove_phone(phone)
    reply = home.write(token, SURPRISE)

    assert reply.status_code == 401 and "Gern" not in reply.text
    assert home.chat.history(phone) == []


@pytest.mark.parametrize("failed", [False, True], ids=["answer", "model error"])
def test_a_late_result_leaves_the_replacement_chat_alone(home: Home, failed: bool) -> None:
    phone, token = home.pair(home.alex)
    started = threading.Barrier(2, timeout=5)
    replaced = threading.Event()
    decided = threading.Event()

    def decide() -> None:
        started.wait()
        if replaced.wait(5):
            home.model.actions = list(REMEMBER)
            decided.set()

    def answer() -> None:
        started.wait()
        home.model.answering = home.model.deciding = None
        assert home.client.delete(f"/api/control/phones/{phone}").status_code == 204
        give_numbers_again(home.store)
        new_phone, new_token = home.pair(home.alex)
        assert new_phone == phone
        assert home.write(new_token, "Hallo").status_code == 200
        replaced.set()
        if failed:
            raise OSError("No answer")

    home.model.answering, home.model.deciding = answer, decide
    assert home.write(token, SURPRISE).status_code == 401
    assert replaced.is_set()
    assert decided.is_set() and home.model.actions == []
    assert home.facts(home.alex) == []
    assert home.asked()[1:] == ["Hallo"]
    assert [message["content"] for message in home.chat.history(phone)] == ["Hallo", "Gern."]


def test_a_routine_draft_is_not_confirmed_once_the_pairing_ended(home: Home) -> None:
    phone, token = home.pair(home.alex)
    draft = home.write(token, "Sag werktags um sieben Guten Morgen", TEACH).json()
    assert SAVE_QUESTION in draft["answer"]

    home.model.deciding = lambda: home.store.remove_phone(phone)
    assert home.write(token, "Ja", CONFIRM).status_code == 401
    assert [routine.status for routine in routine_book(home.store).routines()] == ["draft"]


def test_a_routine_draft_is_gone_with_its_person(home: Home) -> None:
    sara = home.store.add_person("Sara", "adult")
    _phone, token = home.pair(sara)
    home.write(token, "Sag werktags um sieben Guten Morgen", TEACH)
    assert len(routine_book(home.store).routines()) == 1

    home.client.delete(f"/api/control/people/{sara.id}")
    give_numbers_again(home.store)
    mia = home.store.add_person("Mia", "adult")
    assert mia.id == sara.id
    _phone, new_token = home.pair(mia)

    reply = home.write(new_token, "Ja", CONFIRM).json()
    assert reply["answer"] == NOTHING_OPEN
    assert routine_book(home.store).routines() == []


def test_the_chat_itself_checks_the_pairing(home: Home) -> None:
    sara = home.store.add_person("Sara", "adult")
    phone, token = home.pair(home.alex)
    other_phone, other_token = home.pair(sara)
    pairing, other_pairing = phones.token_hash(token), phones.token_hash(other_token)

    for phone_id, person, hashed in (
        (phone, sara, pairing),  # Another person than the phone's.
        (phone, home.alex, other_pairing),  # Another phone's token.
        (other_phone, home.alex, pairing),  # Another phone's number.
        (phone, home.alex, ""),
        (phone, home.alex, token),  # The token itself is never stored and names nothing.
    ):
        with pytest.raises(NotPaired):
            asyncio.run(home.chat.reply(phone_id, person, f"Merk dir: {SURPRISE}", hashed))
    assert home.model.prompts == [] and home.store.all_memories() == []
    assert home.chat.history(phone) == [] and home.chat.history(other_phone) == []

    reply = asyncio.run(home.chat.reply(phone, home.alex, "Hallo", pairing))
    assert reply.answer == "Gern."


def test_invalid_tokens_and_input_are_refused_without_a_trace(home: Home) -> None:
    phone, token = home.pair(home.alex)
    due = home.store.phones()[0].created_at + 0.001
    reminder = home.store.add_reminder(home.alex.id, "Geschenk kaufen", due)
    json_body = {**bearer(token), "Content-Type": "application/json"}

    for authorization in (
        "",
        "Bearer",
        "Bearer ",
        f"Basic {token}",
        f"Bearer {token}x",
        "Bearer " + "x" * 5000,
    ):
        refused = home.client.post(
            "/api/app/chat", json={"text": SURPRISE}, headers={"Authorization": authorization}
        )
        assert refused.status_code == 401, authorization[:20]
    for text in ("", "   \n\t ", "x" * 1001, 5, None, ["Hallo"]):
        assert home.write(token, text).status_code == 422, repr(text)[:20]  # type: ignore[arg-type]
    assert home.model.prompts == [] and home.chat.history(phone) == []

    # Numbers no database row can have, and reminder numbers that are none.
    for path in ("/api/app/reminders/{}", "/api/app/memories/{}", "/api/control/phones/{}"):
        for number in (10**30, 0, -1):
            assert home.client.delete(path.format(number), headers=bearer(token)).status_code == 422, path
    pairing = home.client.post("/api/control/phones/pairings", json={"person_id": 10**30})
    assert pairing.status_code == 422
    for ids in ("[NaN]", "[Infinity]", '["soon"]', "[0]", f"[{10**30}]", '"all"'):
        acknowledged = home.client.post(
            "/api/app/notifications/ack", content=f'{{"ids": {ids}}}', headers=json_body
        )
        assert acknowledged.status_code == 422, ids
    asyncio.run(delivery_for(home.store).router.run())  # Nobody is near: it goes to the phone.
    notifications = home.client.get("/api/app/notifications", headers=bearer(token)).json()
    assert [notification["id"] for notification in notifications] == [reminder.id]
    assert home.client.get("/api/app/me", headers=bearer(token)).status_code == 200
