"""A chat message whose answer got lost has its effect once, however often the phone sends it again."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import httpx2
import pytest
from clients import local_client
from number_reuse import give_numbers_again
from relay_home import Household, run, until
from test_approvals import DEVICES, ON, FakeHome, set_role
from test_chat_pairing import NO_SERVER, Actions, Home, Model, bearer
from test_relay_channel import opened, reachable

from pebbo import phones
from pebbo.app import create_app
from pebbo.chat import ALREADY_ANSWERED, ChatModel, TextChat
from pebbo.lists import entry_book
from pebbo.routines.storage import routine_book
from pebbo.sent_messages import KEPT_ANSWERS, KEPT_IDS, KEPT_SECONDS, SentMessages, sent_messages_for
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
        again: int | None = None,
    ) -> httpx2.Response:
        self.model.actions = list(actions or [])
        body: dict[str, Any] = {"text": text}
        if message_id is not None:
            body["message_id"] = message_id
        if again is not None:
            body["repeated_after"] = again
        return self.client.post("/api/app/chat", json=body, headers=bearer(token))

    def count(self, token: str) -> int:
        """What the phone hears about its messages."""
        return int(self.client.get("/api/app/me", headers=bearer(token)).json()["chat_count"])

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

    again = home.send(token, text, actions, again=0)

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
                status, answer = await mine.get("POST", "/api/app/chat", {**body, "repeated_after": 0})
            assert status == 200 and effects.count(household.owner) == 1
            # And at home it is the same message too.
            model.actions = list(actions)
            headers = bearer(token)
            repeated = {**body, "repeated_after": 0}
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
            second = post(repeated_after=0)
            await asyncio.sleep(0.1)
            assert not second.done()
            # The phone gave up on the first one. What it asked for goes on all the same.
            first.cancel()
            await asyncio.sleep(0.05)
            third = post(repeated_after=0)
            go_on.set()
            return [await second, await third]

    answers = asyncio.run(test())
    assert [answer.status_code for answer in answers] == [200, 200]
    assert answers[0].json() == answers[1].json()
    assert len(home.effects.home.calls) == 1


def test_a_repeat_that_waited_does_not_get_what_was_deleted_meanwhile(
    home: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only who asked first gets the answer as it was written."""
    _, token = home.pair(home.alex)
    fact = home.store.add_memory(home.alex.id, "fact", "Mag Tee", "told")
    reply, written, waits = home.chat.reply, asyncio.Event(), asyncio.Event()

    found: list[Any] = []

    class Running(dict[Any, Any]):
        def get(self, key: Any, default: Any = None) -> Any:
            if (first := super().get(key, default)) is not None:
                found.append(first)  # The first request finds itself, the second one is the repeat.
                if len(found) == 2:
                    waits.set()  # From here to the wait nothing else runs.
            return first

    monkeypatch.setattr(home.chat, "_running", Running())

    async def slowly(*arguments: Any) -> Any:
        answer = await reply(*arguments)
        await written.wait()
        home.store.delete_memory(fact.id)
        return answer

    monkeypatch.setattr(home.chat, "reply", slowly)

    async def test() -> list[httpx.Response]:
        async with home.mobile() as phone:

            def post(**more: Any) -> asyncio.Task[httpx.Response]:
                body = {"text": "Was weisst du?", "message_id": FIRST, **more}
                return asyncio.create_task(phone.post("/api/app/chat", json=body, headers=bearer(token)))

            first = post()
            await until(lambda: bool(found))
            assert not waits.is_set()
            second = post(repeated_after=0)
            await asyncio.wait_for(waits.wait(), 20)
            assert not first.done() and found[0] is found[1]
            written.set()
            return [await first, await second]

    first, second = asyncio.run(test())
    assert (first.status_code, second.status_code) == (200, 200)
    assert first.json()["answer"] != str(ALREADY_ANSWERED) == second.json()["answer"]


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
        answer = home.send(token, "Licht an", LAMP, again=0)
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
    assert home.send(token, "Licht an", LAMP, again=0).status_code == 409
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


def test_a_silent_effect_without_an_answer_is_unclear_at_once(home: Stage) -> None:
    """The answer model is down and the tool says nothing. A 503 would sound as if nothing had happened."""
    _, token = home.pair(home.alex)
    home.effects.home.result = ToolResult()

    def down() -> None:
        raise ConnectionRefusedError

    home.model.answering = down
    assert home.send(token, "Licht an", LAMP).status_code == 409
    assert home.send(token, "Licht an", LAMP, again=0).status_code == 409
    assert len(home.effects.home.calls) == 1


# Forgotten ids (addendum a) --------------------------------------------------------------------------


def clock_of_the_core(monkeypatch: pytest.MonkeyPatch, shows: list[float]) -> None:
    """What the clock says when a message is noted. Its first entry may change later."""
    monkeypatch.setattr("pebbo.sent_messages.time", SimpleNamespace(time=lambda: shows[0]))


def later_messages(home: Stage, phone: int, token: str, number: int) -> None:
    sent = sent_messages_for(home.store)
    for which in range(number):
        name = f"later-message-{which:04d}"
        assert sent.take(phone, home.alex.id, phones.token_hash(token), name, "Hoi", None)


def test_the_phone_hears_how_many_messages_it_sent(home: Stage) -> None:
    _, token = home.pair(home.alex)
    _, other = home.pair(home.alex)
    assert home.count(token) == 0
    assert home.send(token, "Hallo").json()["chat_count"] == 1
    assert home.send(token, "Hallo", again=0).json()["chat_count"] == 1, "the same message"
    assert home.send(token, "Hallo", message_id=SECOND).json()["chat_count"] == 2
    assert (home.count(token), home.count(other)) == (2, 0)


def test_a_repeat_the_core_never_got_is_carried_out(home: Stage) -> None:
    """Also after so many messages that earlier ones were dropped."""
    phone, token = home.pair(home.alex)
    assert home.send(token, "Licht an", LAMP, again=0).status_code == 200
    later_messages(home, phone, token, KEPT_IDS * 2)
    known = home.count(token)
    assert known == KEPT_IDS * 2 + 1 and len(home.rows()) == KEPT_IDS
    assert home.send(token, "Licht an", LAMP, SECOND, again=known).status_code == 200
    assert len(home.effects.home.calls) == 2


@pytest.mark.parametrize("how", ["many", "old"])
@pytest.mark.parametrize("restarted", [False, True])
def test_a_forgotten_id_is_never_taken_for_a_new_message(
    home: Stage, monkeypatch: pytest.MonkeyPatch, how: str, restarted: bool
) -> None:
    phone, token = home.pair(home.alex)
    home.send(token, "Licht an", LAMP)
    if how == "old":
        clock_of_the_core(monkeypatch, [time.time() + KEPT_SECONDS + 60])
    later_messages(home, phone, token, KEPT_IDS if how == "many" else 1)
    assert len(home.rows()) == (KEPT_IDS if how == "many" else 1), "bounded in number and time"
    if restarted:
        home.restart()
    rows = home.rows()

    assert home.send(token, "Licht an", LAMP, again=0).status_code == 409
    assert len(home.effects.home.calls) == 1 and home.rows() == rows


@pytest.mark.parametrize("days", [-400, -1, 1, 400])
@pytest.mark.parametrize("back", [False, True])
def test_a_clock_that_jumps_brings_no_message_back(
    home: Stage, monkeypatch: pytest.MonkeyPatch, days: int, back: bool
) -> None:
    """The clock of the core jumps after the effect, and perhaps back again before the repeat."""
    phone, token = home.pair(home.alex)
    later_messages(home, phone, token, 3)
    known = home.count(token)
    home.send(token, "Licht an", LAMP)
    clock = [time.time() + days * 86400]
    clock_of_the_core(monkeypatch, clock)
    counted = home.count(token)
    for number in range(3):
        name = f"message-with-another-clock-{number}"
        assert home.send(token, "Hallo", message_id=name).json()["chat_count"] == counted + number + 1
        if back:
            clock[0] -= days * 86400
    numbers = [row["number"] for row in home.rows()]
    assert numbers == list(range(numbers[0], counted + 4)), "no gap, and never back"

    # Known or dropped: either way it does not count again.
    assert home.send(token, "Licht an", LAMP, again=known).status_code in (200, 409)
    assert len(home.effects.home.calls) == 1


def test_the_count_goes_on_when_all_ids_are_old(home: Stage, monkeypatch: pytest.MonkeyPatch) -> None:
    phone, token = home.pair(home.alex)
    assert home.count(token) == 0  # The first request confirms the pairing, so it survives a restart.
    later_messages(home, phone, token, 4)
    clock_of_the_core(monkeypatch, [time.time() + 2 * KEPT_SECONDS])
    home.restart()
    assert home.count(token) == 4
    assert home.send(token, "Hallo").json()["chat_count"] == 5
    assert [row["number"] for row in home.rows()] == [5]


def test_a_phone_that_knows_of_more_messages_than_the_core_is_not_believed(home: Stage) -> None:
    _, token = home.pair(home.alex)
    home.send(token, "Hallo", message_id=SECOND)
    assert home.send(token, "Licht an", LAMP, again=7).status_code == 409
    assert home.effects.home.calls == []


def test_a_message_from_before_the_update_counts_as_unknown(home: Stage) -> None:
    """An earlier core carried it out without noting it. The next version must not do so again."""
    _, token = home.pair(home.alex)
    home.send(token, "Licht an", LAMP, message_id=None)
    db, lock = home.store.extension("")
    with lock, db:
        db.execute("DROP TABLE sent_messages")
    home.restart()

    assert home.send(token, "Licht an", LAMP, again=0).status_code == 409
    assert len(home.effects.home.calls) == 1
    known = home.count(token)
    assert home.send(token, "Licht an", LAMP, SECOND, again=known).status_code == 200, "never arrived"


def test_the_note_about_earlier_messages_comes_with_the_table_or_not_at_all(
    home: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The computer goes off in the middle of the update. The next start must still know of them."""
    _, token = home.pair(home.alex)
    home.send(token, "Licht an", LAMP, message_id=None)
    db, lock = home.store.extension("")
    with lock, db:
        db.execute("DROP TABLE sent_messages")
    with monkeypatch.context() as cut:
        cut.setattr("pebbo.sent_messages._FROM_BEFORE", "SELECT ? FROM no_such_table")
        store = Store(home.path)
        with pytest.raises(sqlite3.OperationalError):
            SentMessages(store)
        store.close()
    home.restart()
    assert home.send(token, "Licht an", LAMP, again=0).status_code == 409
    assert len(home.effects.home.calls) == 1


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
    theirs = home.send(other, "Hallo", [], again=0)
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
    sent = sent_messages_for(home.store)
    assert home.rows() == [] and sent.answers == {} and sent._people == {}, "not even the empty places"
    assert home.send(token, "Merk dir, dass ich Tee mag", FACT, again=0).status_code == 401
    give_numbers_again(home.store)
    new_phone, new_token = home.pair(home.alex)
    assert new_phone == phone, "the database gave the number away again"
    assert home.send(new_token, "Hallo").json()["actions"] == []


def test_no_words_are_stored(home: Stage) -> None:
    _, token = home.pair(home.alex)
    home.send(token, "Nadelbaum", LAMP)
    [row] = home.rows()
    assert set(row) == {"phone_id", "name", "words", "number", "sent_at", "nothing_done"}
    assert "Nadelbaum" not in str(row) and FIRST not in str(row)
    assert FIRST.encode() not in home.path.read_bytes()


# A kept answer that must not be shown any more (addendum c) ------------------------------------------


def without_count(answer: httpx2.Response) -> dict[str, Any]:
    body: dict[str, Any] = answer.json()
    del body["chat_count"]
    return body


def kept(home: Stage) -> list[str]:
    """The answers that are still in memory."""
    return [reply.answer for reply in sent_messages_for(home.store).answers.values() if reply is not None]


@pytest.mark.parametrize(
    "change",
    [
        "fact",
        "fact text",
        "reminder",
        "role",
        "integration",
        "integration address",
        "routine",
        "routine name",
        "appointment",
        "forgot",
    ],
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
    elif change == "integration address":
        home.store.update_mcp_server(server.id, shown=server.url, url="http://192.168.1.51:8123/mcp")
    elif change == "routine":
        sql("DELETE FROM routines")
    elif change == "routine name":
        [routine] = routine_book(home.store).routines()
        assert routine_book(home.store).set_status(routine, "active") is not None
    elif change == "appointment":
        sql("DELETE FROM calendar_events")
    else:
        home.send(token, "Vergiss, dass ich Tee mag", [("forget", {"what": "Mag Tee"})], SECOND)
        assert home.store.facts(sara.id) == []

    if change != "forgot":
        assert kept(home) == [], "gone at once, not only when someone asks"
    again = home.send(token, "Was weisst du?", LAMP, again=0)
    assert again.status_code == 200
    assert without_count(again) == {"answer": str(ALREADY_ANSWERED), "emotion": "neutral", "actions": []}
    assert len(home.effects.home.calls) == 1


@pytest.mark.parametrize("change", ["fact", "role", "role and back", "integration", "unpaired"])
def test_what_changes_while_the_answer_is_written_is_not_repeated(
    home: Stage, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """The answer was already written with it, but is not kept yet."""
    sara = home.store.add_person("Sara", "adult")
    phone, token = home.pair(sara)
    memory = home.store.add_memory(sara.id, "fact", "Mag Tee", "told")
    server = home.store.add_mcp_server("Zuhause", "http://192.168.1.50:8123/api/mcp/assist", "")
    reply = home.chat.reply

    async def written(*arguments: Any) -> Any:
        answer = await reply(*arguments)
        if change == "fact":
            home.store.delete_memory(memory.id)
        elif change == "integration":
            home.store.remove_mcp_server(server.id)
        elif change == "unpaired":
            home.store.remove_phone(phone)
        else:
            set_role(home.store, sara, "child")
            if change == "role and back":
                set_role(home.store, sara, "adult")
        return answer

    monkeypatch.setattr(home.chat, "reply", written)
    home.send(token, "Was weisst du?", LAMP)
    sent = sent_messages_for(home.store)
    if change == "unpaired":
        assert sent.answers == {} and sent._people == {}
        return
    assert kept(home) == []
    again = home.send(token, "Was weisst du?", LAMP, again=0)
    assert again.status_code == 200 and again.json()["answer"] == str(ALREADY_ANSWERED)
    assert len(home.effects.home.calls) == 1


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize("change", ["remove", "edit", "finish"])
def test_a_repeat_never_reads_an_old_list_entry(home: Stage, language: str, change: str) -> None:
    home.chat._language = language
    _, token = home.pair(home.alex)
    book = entry_book(home.store)
    [entry], _ = book.add(home.alex, "list", "Garden", ["Quarzlibelle"], source="app", origin="", pairing="")
    text = "Was steht auf meinen Listen?" if language == "de" else "What is on my lists?"
    show: Actions = [("show_entries", {})]
    answer = home.send(token, text, show)
    assert "Quarzlibelle" in answer.text
    assert without_count(home.send(token, text, show, again=0)) == without_count(answer)
    if change == "remove":
        book.remove(home.alex, entry, origin="", pairing="")
    elif change == "edit":
        book.change(home.alex, entry, text="Butterfly", origin="", pairing="")
    else:
        book.change(home.alex, entry, done=True, origin="", pairing="")
    again = home.send(token, text, show, again=0)
    expected = str(ALREADY_ANSWERED) if language == "de" else ALREADY_ANSWERED.en
    assert without_count(again) == {"answer": expected, "emotion": "neutral", "actions": []}


def test_a_repeat_whose_answer_is_gone_hears_that_in_english(home: Stage) -> None:
    home.chat._language = "en"
    _, token = home.pair(home.alex)
    memory = home.store.add_memory(home.alex.id, "fact", "Mag Tee", "told")
    home.send(token, "What do you know?", LAMP)
    home.store.delete_memory(memory.id)
    again = home.send(token, "What do you know?", LAMP, again=0)
    assert again.status_code == 200
    assert without_count(again) == {"answer": ALREADY_ANSWERED.en, "emotion": "neutral", "actions": []}
    assert len(home.effects.home.calls) == 1


def test_no_phone_is_unpaired_between_the_check_and_what_it_stores(
    home: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another process has the same database open, for example a command of ``pebbo``."""
    phone, token = home.pair(home.alex)
    check = home.store.check_pairing_locked
    tried: list[str] = []

    def meanwhile(*arguments: Any) -> None:
        check(*arguments)
        with closing(sqlite3.connect(home.path, timeout=0)) as other, pytest.raises(sqlite3.OperationalError):
            other.execute("DELETE FROM phones WHERE id = ?", (phone,))
        tried.append("unpair")

    monkeypatch.setattr(home.store, "check_pairing_locked", meanwhile)
    pairing = phones.token_hash(token)
    kept = home.store.add_memory(home.alex.id, "fact", "Mag Tee", origin=f"phone:{phone}", pairing=pairing)
    assert tried == ["unpair"] and home.store.facts(home.alex.id) == [kept]


def test_the_answers_of_another_phone_stay_when_one_is_unpaired(home: Stage) -> None:
    lost, first = home.pair(home.alex)
    _, second = home.pair(home.alex)
    for token in (first, second):
        home.send(token, "Hallo")
    home.store.remove_phone(lost)
    assert len(kept(home)) == 1
    assert home.send(second, "Hallo", again=0).json()["answer"] == kept(home)[0]


def test_what_someone_else_deletes_leaves_my_answer(home: Stage) -> None:
    sara = home.store.add_person("Sara", "adult")
    _, token = home.pair(home.alex)
    memory = home.store.add_memory(sara.id, "fact", "Mag Tee", "told")
    first = home.send(token, "Hallo")
    home.store.delete_memory(memory.id)
    assert home.send(token, "Hallo", again=0).json() == first.json()


def test_no_more_answers_are_kept_than_the_chat_remembers(home: Stage) -> None:
    _, token = home.pair(home.alex)
    for number in range(KEPT_ANSWERS):
        home.send(token, f"Hallo {number}", message_id=f"message-number-{number:04d}")
    assert home.send(token, "Hallo 0", message_id="message-number-0000", again=0).status_code == 200
    home.send(token, "Hallo 5", message_id="message-number-0005")
    assert len(kept(home)) == KEPT_ANSWERS == 5
    assert home.send(token, "Hallo 0", message_id="message-number-0000", again=0).status_code == 409


# Older apps ------------------------------------------------------------------------------------------


def test_an_app_without_ids_works_as_before(home: Stage) -> None:
    _, token = home.pair(home.alex)
    for _ in range(2):
        assert home.send(token, "Licht an", LAMP, message_id=None).status_code == 200
    assert len(home.effects.home.calls) == 2 and home.rows() == []


@pytest.mark.parametrize("message_id", ["", "short", "x" * 65, "with spaces in the id"])
def test_an_id_that_is_none_is_refused(home: Stage, message_id: str) -> None:
    _, token = home.pair(home.alex)
    assert home.send(token, "Licht an", LAMP, message_id).status_code == 422
    assert home.effects.home.calls == []
