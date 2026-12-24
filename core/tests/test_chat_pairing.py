"""A phone's chat belongs to its pairing: it ends with it and is never handed to the next one.

The database gives the numbers of removed phones and people away again, so the tests remove
and add them until a number comes back, also while Pebbo is still thinking about a message.
"""

import asyncio
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from clients import local_client

from pebbo import phones
from pebbo.app import create_app
from pebbo.chat import ChatModel, NotPaired, TextChat
from pebbo.delivery import delivery_for
from pebbo.routines.storage import routine_book
from pebbo.routines.tools import NOTHING_OPEN, SAVE_QUESTION
from pebbo.store import Person, Store
from pebbo.voice import assistant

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

        def complete(_base_url: str, _model: str, messages: list[dict[str, Any]]) -> str:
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
        self.chat = TextChat(store, lambda: ChatModel(NO_SERVER, "test", "test"))
        self.client = local_client(create_app(store=store, chat=self.chat))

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

    new_phone, new_token = home.pair(home.alex)
    assert new_phone == phone
    home.write(new_token, "Hallo")
    assert home.asked()[1:] == ["Hallo"], "another phone may hold the new token"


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
