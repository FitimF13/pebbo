"""A chat message whose answer got lost has its effect once, however often the phone sends it again."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pytest
from clients import local_client
from relay_home import Household, run, until
from test_approvals import DEVICES, ON, FakeHome, set_role
from test_chat_pairing import NO_SERVER, Actions, Home, Model, bearer
from test_relay_channel import opened, reachable

from pebbo import phones
from pebbo.app import create_app
from pebbo.chat import ALREADY_ANSWERED, ChatModel, TextChat
from pebbo.sent_messages import KEPT_ANSWERS, KEPT_IDS, KEPT_SECONDS, TRANSIT_SECONDS, sent_messages_for
from pebbo.store import Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.registry import Tool, ToolContext, ToolResult
from pebbo.tools.reminders import SAME_REMINDER_SECONDS

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

LAMP: Actions = [(ON, {"name": "Küchenlicht"})]
TEA: Actions = [("set_reminder", {"text": "Tee abgiessen", "in_minutes": 5})]
FACT: Actions = [("remember", {"text": "Mag Tee", "explicit": True})]
LIST: Actions = [("add_to_list", {"item": "Milch"})]
CASES = [
    pytest.param("Mach das Küchenlicht an", LAMP, id="device"),
    pytest.param("Erinnere mich in fünf Minuten: Tee abgiessen", TEA, id="reminder"),
    pytest.param("Merk dir, dass ich Tee mag", FACT, id="fact"),
    pytest.param("Setz Milch auf die Liste", LIST, id="list"),
]
FIRST, SECOND = "0b7c9d1e-1111-4a2b-8c3d-000000000001", "0b7c9d1e-2222-4a2b-8c3d-000000000002"


class Effects:
    """A made-up home and shopping list next to Pebbo's own tools, and what happened so far."""

    def __init__(self, store: Store, chat_registry: Any) -> None:
        self.store = store
        self.home = FakeHome(chat_registry, devices=[dict(device) for device in DEVICES])
        self.list: list[str] = []

        async def add(_context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
            self.list.append(arguments["item"])
            return ToolResult(f"{arguments['item']} steht auf der Liste.")

        chat_registry.register(Tool("add_to_list", "Adds to a list.", {"type": "object"}, add, "household"))

    def count(self, person: Person) -> int:
        reminders = len(self.store.reminders(person.id))
        return len(self.home.calls) + len(self.list) + reminders + len(self.store.facts(person.id))

    def time_passes(self) -> None:
        """Until "in five minutes" means a moment that is no longer the same reminder."""
        db, lock = self.store.extension("")
        with lock, db:
            db.execute("UPDATE reminders SET due_at = due_at - ?", (SAME_REMINDER_SECONDS + 1,))


class Stage(Home):
    def __init__(self, path: Path, model: Model) -> None:
        self.path = path
        super().__init__(Store(path), model)
        self.effects = Effects(self.store, self.registry)

    def send(
        self,
        token: str,
        text: str,
        actions: Actions | None = None,
        message_id: str | None = FIRST,
        again: float | None = None,
    ) -> httpx2.Response:
        self.model.actions = list(actions or [])
        body: dict[str, Any] = {"text": text}
        if message_id is not None:
            body["message_id"] = message_id
        if again is not None:
            body["repeated_after"] = again
        return self.client.post("/api/app/chat", json=body, headers=bearer(token))

    def restart(self) -> None:
        """The core starts anew with the same database."""
        self.store.close()
        self.store = Store(self.path)
        self.registry = builtin_tools()
        self.chat = TextChat(self.store, lambda: ChatModel(NO_SERVER, "test", "test"), self.registry)
        self.client = local_client(create_app(store=self.store, chat=self.chat))
        effects = Effects(self.store, self.registry)
        effects.home.calls, effects.list = self.effects.home.calls, self.effects.list
        self.effects = effects

    def rows(self) -> list[dict[str, Any]]:
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT * FROM sent_messages ORDER BY rowid")]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Stage]:
    monkeypatch.setenv("PEBBO_HOST", "0.0.0.0")  # noqa: S104 - only read, nothing binds
    monkeypatch.delenv("PEBBO_APP_ADDRESS", raising=False)
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])
    stage = Stage(tmp_path / "pebbo.sqlite3", Model(monkeypatch))
    yield stage
    assert stage.model.unexpected == 0
    stage.store.close()


# The answer got lost ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("text", "actions"), CASES)
def test_a_lost_answer_does_not_repeat_the_effect_at_home(home: Stage, text: str, actions: Actions) -> None:
    _, token = home.pair(home.alex)
    lost = home.send(token, text, actions)
    assert lost.status_code == 200 and home.effects.count(home.alex) == 1
    home.effects.time_passes()

    again = home.send(token, text, actions, again=95)

    assert home.effects.count(home.alex) == 1
    assert again.status_code == 200 and again.json() == lost.json(), "the same answer"
    assert len(home.model.prompts) == 1, "no model is asked again"


@pytest.mark.parametrize(("text", "actions"), CASES)
def test_a_lost_answer_does_not_repeat_the_effect_over_the_relay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, actions: Actions
) -> None:
    model = Model(monkeypatch)
    household = Household(tmp_path)
    _, token = household.phone()
    registry = builtin_tools()
    chat = TextChat(household.store, lambda: ChatModel(NO_SERVER, "test", "test"), registry)
    effects = Effects(household.store, registry)
    body = {"text": text, "message_id": FIRST}

    async def test() -> None:
        async with reachable(household, chat=chat) as there:
            model.actions = list(actions)
            async with opened(household, token) as mine:
                await mine.ask("POST", "/api/app/chat", body)
                await until(lambda: effects.count(household.owner) == 1)
            # The connection is gone before the answer. The next attempt comes over a new one.
            effects.time_passes()
            model.actions = list(actions)
            async with opened(household, token) as mine:
                status, answer = await mine.get("POST", "/api/app/chat", {**body, "repeated_after": 20})
            assert status == 200 and effects.count(household.owner) == 1
            # And at home it is the same message too.
            model.actions = list(actions)
            headers = bearer(token)
            repeated = {**body, "repeated_after": 40}
            at_home = await there.client.post("/api/app/chat", json=repeated, headers=headers)
            assert at_home.json() == answer and effects.count(household.owner) == 1

    run(test)


def test_a_repeat_waits_for_the_message_that_still_runs(home: Stage) -> None:
    _, token = home.pair(home.alex)
    thinks, go_on = threading.Event(), threading.Event()

    def deciding() -> None:
        thinks.set()
        assert go_on.wait(20)

    home.model.deciding = deciding
    home.model.actions = list(LAMP)

    async def test() -> list[httpx.Response]:
        async with home.mobile() as phone:

            def post(**more: Any) -> asyncio.Task[httpx.Response]:
                body = {"text": "Licht an", "message_id": FIRST, **more}
                return asyncio.create_task(phone.post("/api/app/chat", json=body, headers=bearer(token)))

            first = post()
            await until(thinks.is_set)
            second = post(repeated_after=90)
            await asyncio.sleep(0.1)
            assert not second.done()
            # The phone gave up on the first one. What it asked for goes on all the same.
            first.cancel()
            await asyncio.sleep(0.05)
            third = post(repeated_after=91)
            go_on.set()
            return [await second, await third]

    answers = asyncio.run(test())
    assert [answer.status_code for answer in answers] == [200, 200]
    assert answers[0].json() == answers[1].json()
    assert len(home.effects.home.calls) == 1


def test_it_is_noted_before_anything_has_an_effect(home: Stage) -> None:
    _, token = home.pair(home.alex)
    noted: list[int] = []
    home.model.deciding = lambda: noted.append(len(home.rows()))  # Another connection sees it.
    home.send(token, "Licht an", LAMP)
    assert noted == [1]


# Nobody knows what became of it ----------------------------------------------------------------------


def test_after_a_restart_nothing_runs_again(home: Stage) -> None:
    _, token = home.pair(home.alex)
    home.send(token, "Licht an", LAMP)
    home.restart()

    for _ in range(2):
        answer = home.send(token, "Licht an", LAMP, again=30)
        assert answer.status_code == 409
        assert "nachsehen" in answer.json()["detail"] or "Schau nach" in answer.json()["detail"]
    assert len(home.effects.home.calls) == 1
    assert home.send(token, "Licht an", LAMP, SECOND).status_code == 200, "written again, it is new"
    assert len(home.effects.home.calls) == 2


def test_an_unexpected_failure_leaves_it_unclear(home: Stage, monkeypatch: pytest.MonkeyPatch) -> None:
    _, token = home.pair(home.alex)
    home.client = local_client(home.client.app, raise_server_exceptions=False)

    def broken(*_args: Any) -> str:
        raise RuntimeError("made up")

    with monkeypatch.context() as patched:
        patched.setattr("pebbo.chat.shorten", broken)  # After the tools ran.
        assert home.send(token, "Licht an", LAMP).status_code == 500
    assert home.send(token, "Licht an", LAMP, again=1).status_code == 409
    assert len(home.effects.home.calls) == 1


def test_a_message_that_did_nothing_can_be_sent_again(home: Stage) -> None:
    """The language model was not running. Once it is, the same message counts."""
    _, token = home.pair(home.alex)

    def down() -> None:
        raise ConnectionRefusedError

    home.model.answering = home.model.deciding = down
    assert home.send(token, "Licht an", LAMP).status_code == 503
    home.model.answering = home.model.deciding = None
    for _ in range(2):
        assert home.send(token, "Licht an", LAMP).status_code == 200
    assert len(home.effects.home.calls) == 1


def test_a_silent_effect_without_an_answer_is_not_repeated(home: Stage) -> None:
    """The answer model is down and the tool says nothing, so the phone hears only that it failed."""
    _, token = home.pair(home.alex)
    home.effects.home.result = ToolResult()

    def down() -> None:
        raise ConnectionRefusedError

    home.model.answering = down
    assert home.send(token, "Licht an", LAMP).status_code == 503
    assert home.send(token, "Licht an", LAMP).status_code == 409
    assert len(home.effects.home.calls) == 1


# Forgotten ids (addendum a) --------------------------------------------------------------------------


def test_a_repeat_the_core_never_got_is_carried_out(home: Stage) -> None:
    _, token = home.pair(home.alex)
    assert home.send(token, "Licht an", LAMP, again=300).status_code == 200, "nothing was ever forgotten"
    db, lock = home.store.extension("")
    with lock, db:
        db.execute("UPDATE sent_messages SET sent_at = ?", (time.time() - 3600,))
    assert home.send(token, "Licht an", LAMP, SECOND, again=300).status_code == 200
    assert len(home.effects.home.calls) == 2


@pytest.mark.parametrize("how", ["many", "old"])
def test_a_forgotten_id_is_never_taken_for_a_new_message(home: Stage, how: str) -> None:
    phone, token = home.pair(home.alex)
    home.send(token, "Licht an", LAMP)
    sent = sent_messages_for(home.store)
    pairing = phones.token_hash(token)
    db, lock = home.store.extension("")
    age = 60.0 if how == "many" else KEPT_SECONDS + 60
    with lock, db:
        db.execute("UPDATE sent_messages SET sent_at = ?", (time.time() - age,))
    for number in range(KEPT_IDS if how == "many" else 1):
        assert sent.take(phone, home.alex.id, pairing, f"later-message-{number:04d}", "Hoi", None)
    rows = home.rows()
    assert len(rows) == (KEPT_IDS if how == "many" else 1), "bounded in number and time"

    assert home.send(token, "Licht an", LAMP, again=age).status_code == 409
    assert len(home.effects.home.calls) == 1 and home.rows() == rows


def test_the_way_of_the_repeat_does_not_make_a_message_look_later(home: Stage) -> None:
    """The phone counts from its first attempt, the core from the moment the repeat arrives."""
    phone, token = home.pair(home.alex)
    pairing = phones.token_hash(token)
    sent_messages_for(home.store).take(phone, home.alex.id, pairing, SECOND, "Hoi", None)
    db, lock = home.store.extension("")
    with lock, db:
        db.execute("UPDATE sent_messages SET sent_at = ?", (time.time() - 100,))
    assert home.send(token, "Licht an", LAMP, again=100 - TRANSIT_SECONDS / 2).status_code == 409
    assert home.effects.home.calls == []


def test_a_message_from_before_the_update_counts_as_unknown(home: Stage) -> None:
    """An earlier core carried it out without noting it. The next version must not do so again."""
    _, token = home.pair(home.alex)
    home.send(token, "Licht an", LAMP, message_id=None)
    db, lock = home.store.extension("")
    with lock, db:
        db.execute("DROP TABLE sent_messages")
    home.restart()

    assert home.send(token, "Licht an", LAMP, again=30).status_code == 409
    assert len(home.effects.home.calls) == 1
    assert home.send(token, "Licht an", LAMP, SECOND).status_code == 200


# What an id is good for ------------------------------------------------------------------------------


def test_the_same_words_written_again_are_a_new_message(home: Stage) -> None:
    _, token = home.pair(home.alex)
    for message_id in (FIRST, SECOND):
        assert home.send(token, "Licht an", LAMP, message_id).status_code == 200
    assert len(home.effects.home.calls) == 2


@pytest.mark.parametrize("restarted", [False, True])
def test_an_id_with_other_words_is_refused(home: Stage, restarted: bool) -> None:
    _, token = home.pair(home.alex)
    home.send(token, "Licht an", LAMP)
    if restarted:
        home.restart()
    answer = home.send(token, "Tür auf", LAMP)
    assert answer.status_code == 422 and "Licht" not in answer.text
    assert len(home.effects.home.calls) == 1


@pytest.mark.parametrize("who", ["another person", "the same person"])
def test_another_pairing_neither_learns_nor_prevents_anything(home: Stage, who: str) -> None:
    sara = home.store.add_person("Sara", "adult") if who == "another person" else home.alex
    _, mine = home.pair(home.alex)
    _, other = home.pair(sara)
    home.model.answering = None
    first = home.send(mine, "Merk dir, dass ich Tee mag", FACT)
    assert first.json()["actions"]
    theirs = home.send(other, "Hallo", [], again=5)
    assert theirs.status_code == 200 and theirs.json()["actions"] == []
    assert len(home.model.prompts) == 2


def test_another_pebbo_knows_nothing_of_an_id(
    home: Stage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "office").mkdir()
    office = Stage(tmp_path / "office" / "pebbo.sqlite3", home.model)
    tokens = [stage.pair(stage.alex)[1] for stage in (home, office)]
    for stage, token in zip((home, office), tokens, strict=True):
        assert stage.send(token, "Licht an", LAMP).status_code == 200
        assert len(stage.effects.home.calls) == 1
    office.store.close()


def test_unpairing_ends_the_ids_and_the_kept_answers(home: Stage) -> None:
    phone, token = home.pair(home.alex)
    home.send(token, "Merk dir, dass ich Tee mag", FACT)
    home.client.delete(f"/api/control/phones/{phone}")
    assert home.rows() == [] and kept(home) == []
    assert home.send(token, "Merk dir, dass ich Tee mag", FACT, again=5).status_code == 401
    new_phone, new_token = home.pair(home.alex)
    assert new_phone == phone, "the database gave the number away again"
    assert home.send(new_token, "Hallo").json()["actions"] == []


def test_no_words_are_stored(home: Stage) -> None:
    _, token = home.pair(home.alex)
    home.send(token, "Nadelbaum", LAMP)
    [row] = home.rows()
    assert set(row) == {"phone_id", "name", "words", "sent_at", "nothing_done"}
    assert "Nadelbaum" not in str(row) and FIRST not in str(row)
    assert FIRST.encode() not in home.path.read_bytes()


# A kept answer that must not be shown any more (addendum c) ------------------------------------------


def kept(home: Stage) -> list[str]:
    """The answers that are still in memory."""
    return [reply.answer for reply in sent_messages_for(home.store).answers.values() if reply is not None]


@pytest.mark.parametrize(
    "change", ["fact", "fact text", "reminder", "role", "integration", "routine", "appointment", "forgot"]
)
def test_an_answer_goes_with_what_it_may_be_about(home: Stage, change: str) -> None:
    sara = home.store.add_person("Sara", "adult")
    _, token = home.pair(sara)
    memory = home.store.add_memory(sara.id, "fact", "Mag Tee", "told")
    reminder = home.store.add_reminder(sara.id, "Geheimnis", time.time() + 900)
    server = home.store.add_mcp_server("Zuhause", "http://192.168.1.50:8123/api/mcp/assist", "")
    db, lock = home.store.extension("")
    with lock, db:
        db.execute(
            "INSERT INTO routines (person_id, name, text, trigger, conditions, actions, status, "
            "cooldown_minutes, daily_limit, created_at) VALUES (?, 'Tee', '', '{}', '[]', '[]', 'paused', "
            "15, 6, 0)",
            (sara.id,),
        )
        db.execute(
            "INSERT INTO calendar_events (person_id, uid, title, starts_at, created_at) "
            "VALUES (?, 'u', 'Arzt', 0, 0)",
            (sara.id,),
        )
    home.send(token, "Was weisst du?", LAMP)
    assert kept(home)

    def sql(statement: str) -> None:
        with lock, db:
            db.execute(statement)

    if change == "fact":
        home.store.delete_memory(memory.id)
    elif change == "fact text":
        sql("UPDATE memories SET text = 'Mag Kaffee'")
    elif change == "reminder":
        home.store.cancel_reminder(reminder.id)
    elif change == "role":
        set_role(home.store, sara, "child")
    elif change == "integration":
        home.store.remove_mcp_server(server.id)
    elif change == "routine":
        sql("DELETE FROM routines")
    elif change == "appointment":
        sql("DELETE FROM calendar_events")
    else:
        home.send(token, "Vergiss, dass ich Tee mag", [("forget", {"what": "Mag Tee"})], SECOND)
        assert home.store.facts(sara.id) == []

    if change != "forgot":
        assert kept(home) == [], "gone at once, not only when someone asks"
    again = home.send(token, "Was weisst du?", LAMP, again=30)
    assert again.status_code == 200
    assert again.json() == {"answer": ALREADY_ANSWERED["de"], "emotion": "neutral", "actions": []}
    assert len(home.effects.home.calls) == 1


def test_what_someone_else_deletes_leaves_my_answer(home: Stage) -> None:
    sara = home.store.add_person("Sara", "adult")
    _, token = home.pair(home.alex)
    memory = home.store.add_memory(sara.id, "fact", "Mag Tee", "told")
    first = home.send(token, "Hallo")
    home.store.delete_memory(memory.id)
    assert home.send(token, "Hallo", again=3).json() == first.json()


def test_no_more_answers_are_kept_than_the_chat_remembers(home: Stage) -> None:
    _, token = home.pair(home.alex)
    for number in range(KEPT_ANSWERS):
        home.send(token, f"Hallo {number}", message_id=f"message-number-{number:04d}")
    assert home.send(token, "Hallo 0", message_id="message-number-0000", again=9).status_code == 200
    home.send(token, "Hallo 5", message_id="message-number-0005")
    assert len(kept(home)) == KEPT_ANSWERS == 5
    assert home.send(token, "Hallo 0", message_id="message-number-0000", again=9).status_code == 409


# Older apps ------------------------------------------------------------------------------------------


def test_an_app_without_ids_works_as_before(home: Stage) -> None:
    _, token = home.pair(home.alex)
    for _ in range(2):
        assert home.send(token, "Licht an", LAMP, message_id=None).status_code == 200
    assert len(home.effects.home.calls) == 2 and home.rows() == []


def test_the_core_tells_that_it_carries_out_a_message_once(home: Stage) -> None:
    _, token = home.pair(home.alex)
    assert home.client.get("/api/app/me", headers=bearer(token)).json()["chat_once"] is True


@pytest.mark.parametrize("message_id", ["", "short", "x" * 65, "with spaces in the id"])
def test_an_id_that_is_none_is_refused(home: Stage, message_id: str) -> None:
    _, token = home.pair(home.alex)
    assert home.send(token, "Licht an", LAMP, message_id).status_code == 422
    assert home.effects.home.calls == []
