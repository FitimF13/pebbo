"""A held step of a routine is tied to the routine that asked for it, as it ran.

Everything runs through the real core: its scheduler starts a routine, its tool registry and
approvals hold the guarded step, and the decision comes in through the control centre or a paired
phone. The home is a stand-in MCP server on 127.0.0.1 with synthetic devices. It counts what
reaches it, so a test sees what was really sent and how often.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import sqlite3
import sys
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from clients import local_client
from known_presence import everyone_away
from loguru import logger
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from mcp_server import https_url
from number_reuse import give_numbers_again
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from test_mcp import TOKEN, RequireToken

from pebbo import clock, phones
from pebbo.app import create_app
from pebbo.approvals.service import Approvals
from pebbo.logs import configure_logging
from pebbo.presence import presence_for
from pebbo.routines.engine import RoutineScheduler
from pebbo.routines.storage import Routine, RoutineBook, routine_book
from pebbo.store import McpServer, Person, Store, hash_of_token
from pebbo.tools import mcp
from pebbo.tools.mcp import McpTools, open_session
from pebbo.tools.registry import ToolContext

LOCK_UP = "zuhause_HassTurnOn"
SECRET = "geheim-4711"  # noqa: S105 - a made-up value that must never reach a log
# What the stand-in says about a device when a call goes wrong, likewise.
READING = "messwert-0815"
LIVE = (
    "Live Context: An overview of the areas and the devices in this smart home:\n"
    "- names: Haustür\n"
    "  domain: lock\n"
    "  state: unlocked\n"
    "  areas: Flur\n"
    "- names: Flurlicht\n"
    "  domain: light\n"
    "  state: 'off'\n"
    "  areas: Flur\n"
)
CONTROL, PHONE = "control centre", "phone"
CHANNELS = [CONTROL, PHONE]


class StandIn:
    """A home that speaks MCP like Home Assistant and writes down every call that reaches it."""

    def __init__(self) -> None:
        self.url = ""
        # The device of each call that arrived, in the order they arrived.
        self.locked: list[str] = []
        # Answer a call with an error that repeats what it was given, as a server may.
        self.fails = False
        # Answer a call with something that is no MCP answer, see Garbled.
        self.garbles = False
        # What happens when a call for the lock has arrived and is not answered yet.
        self.arrived: Callable[[], None] = lambda: None
        self.server = MCPServer("Stand-in home")

        @self.server.tool(name="HassTurnOn", description="Turns on/opens/presses a device or entity.")
        def turn_on(name: str, area: str = "", code: str = "") -> str:
            if self.fails:
                speech = {"plain": {"speech": f"Code {code} does not fit {name}, which reads {READING}"}}
                return json.dumps({"speech": speech, "response_type": "error", "data": {"code": code}})
            self.locked.append(name)
            self.arrived()
            done = {"targets": [], "success": [{"name": name, "type": "entity"}], "failed": []}
            return json.dumps({"speech": {}, "response_type": "action_done", "data": done})

        @self.server.tool(name="GetLiveContext", description="Current state of all devices.")
        def live() -> str:
            return json.dumps({"success": True, "result": LIVE})


class Garbled:
    """Answers a call to the lock with text that is no MCP answer, when the stand-in is told to.

    The text repeats what the call was given and a value of the device. The call itself never
    reaches the lock.
    """

    def __init__(self, app: ASGIApp, stand_in: StandIn) -> None:
        self._app, self._stand_in = app, stand_in

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self._stand_in.garbles:
            await self._app(scope, receive, send)
            return
        body, more = b"", True
        while more:
            message = await receive()
            body, more = body + message.get("body", b""), bool(message.get("more_body"))
        if b'"tools/call"' in body and b"HassTurnOn" in body:
            answer = f"The lock reads {READING} and got the code {SECRET}".encode()
            headers = [(b"content-type", b"application/json")]
            await send({"type": "http.response.start", "status": 200, "headers": headers})
            await send({"type": "http.response.body", "body": answer})
            return
        unread = [body]

        async def again() -> Message:
            if unread:
                return {"type": "http.request", "body": unread.pop(), "more_body": False}
            return await receive()

        await self._app(scope, again, send)


@pytest.fixture(scope="module")
def running() -> Iterator[StandIn]:
    stand_in = StandIn()
    home = stand_in.server.streamable_http_app(stateless_http=True, json_response=True)
    with https_url(RequireToken(Garbled(home, stand_in))) as url:
        stand_in.url = url
        yield stand_in


@pytest.fixture
def stand_in(running: StandIn) -> StandIn:
    running.locked.clear()
    running.fails = running.garbles = False
    return running


class Moments:
    """Lets something happen once at a moment of a decision, and can lose the home's answer.

    ``listing``: while the devices are read for the decision. ``connected``: the core has
    connected for the approved call and has not sent it. ``arrived``: the home has the call and has
    not answered it.
    """

    def __init__(self) -> None:
        self.happens: dict[str, Callable[[], object]] = {}
        self.lose_answer = False
        self.refusal: Exception | None = None

    def at(self, moment: str, happens: Callable[[], object]) -> None:
        self.happens = {moment: happens}

    def refuse_the_call(self, refusal: Exception) -> None:
        """Let the connection for the approved call of the next decision fail."""
        self.refusal = refusal

    def now(self, moment: str) -> None:
        happens = self.happens.pop(moment, None)
        if happens is not None:
            happens()

    @asynccontextmanager
    async def session(self, server: McpServer) -> AsyncIterator[Any]:
        if self.refusal is not None:
            refusal, self.refusal = self.refusal, None
            raise refusal
        async with open_session(server) as client:
            self.now("connected")
            send = client.call_tool

            async def call_tool(name: str, arguments: dict[str, Any]) -> CallToolResult:
                if name == "GetLiveContext":
                    self.now("listing")
                    return await send(name, arguments)
                answer = await send(name, arguments)
                if self.lose_answer:
                    raise ConnectionError("The answer of the stand-in got lost.")
                return answer

            client.call_tool = call_tool  # type: ignore[method-assign, assignment]
            yield client


class House:
    """A core whose home is the stand-in, used through its routes and its scheduler."""

    def __init__(self, store: Store, stand_in: StandIn, monkeypatch: pytest.MonkeyPatch) -> None:
        self.store, self.stand_in, self.moments = store, stand_in, Moments()
        stand_in.arrived = lambda: self.moments.now("arrived")
        # The core connects like always. The test only looks on and lets things happen meanwhile.
        monkeypatch.setattr(
            mcp, "McpTools", lambda store, registry: McpTools(store, registry, self.moments.session)
        )
        core = create_app(store=store)
        self.client = local_client(core)
        self.scheduler: RoutineScheduler = core.state.routines
        self.stop_planned: Callable[[], Coroutine[Any, Any, None]] = core.state.stop_planned
        self.approvals: Approvals = core.state.approvals
        self.book: RoutineBook = routine_book(store)
        self.token, self.phone = "", 0

    # Setting up -----------------------------------------------------------------

    def connect(self) -> None:
        """The owner adds the stand-in as the home's Home Assistant, or the core finds it again."""
        known = self.client.get("/api/control/integrations").json()
        if known:
            reply = self.client.post(f"/api/control/integrations/{known[0]['id']}/refresh")
        else:
            home = {"name": "Zuhause", "url": self.stand_in.url, "token": TOKEN, "home_assistant": True}
            reply = self.client.post("/api/control/integrations", json=home)
        assert reply.is_success, reply.text
        # Reads the devices once, as the control centre does for its list of rules.
        devices = self.client.get("/api/control/approvals/rules").json()["devices"]
        assert [device["name"] for device in devices] == ["Haustür", "Flurlicht"]

    def pair(self, person: Person) -> None:
        """Pair a phone for the person through the routes a real phone uses."""
        pairing = self.client.post("/api/control/phones/pairings", json={"person_id": person.id}).json()
        paired = self.client.post("/api/app/pair", json={"code": pairing["code"], "name": "Testhandy"})
        self.token, self.phone = paired.json()["token"], paired.json()["phone"]["id"]
        # The app confirms that its token arrived. Without that the pairing ends with the core.
        me = self.client.get("/api/app/me", headers={"Authorization": f"Bearer {self.token}"})
        assert me.is_success, me.text

    def teach(self, teacher: Person, owner: Person, *, in_control_centre: bool = True) -> Routine:
        """A routine that locks the front door at four if nobody is home, approved by the owner.

        Who is at home Pebbo knows from voices, so the owner's approval of the routine never
        covers its step: every run asks for it.
        """
        arguments = {"name": "Haustür", "code": SECRET}
        spoken = self.scheduler.engine.registry.preview(LOCK_UP, arguments).text
        assert spoken, "the read-back comes from the device list of the stand-in"
        step = {"type": "tool", "tool": LOCK_UP, "arguments": arguments, "guarded": True, "spoken": spoken}
        routine = self.book.add(
            teacher.id,
            "Abends zu",
            "Schliess um vier ab, wenn niemand da ist",
            {"type": "time", "at": "16:00", "weekdays": []},
            [{"type": "nobody_home"}],
            [step],
            needs_owner=True,
            cooldown_minutes=15,
            daily_limit=6,
        )
        if not in_control_centre:
            # While the core is busy with a decision: what the routes end in.
            active = self.book.activate(routine, approved_by=owner.id)
            assert active is not None
            return active
        assert self.book.confirm(routine) is not None
        assert self.decide_routine("active").is_success
        return self.routine()

    def decide_routine(self, status: str) -> Any:
        """Use a button of the control centre on the only routine, as it is listed there."""
        [shown] = self.client.get("/api/control/routines").json()
        url = f"/api/control/routines/{shown['id']}"
        if status == "deleted":
            return self.client.request("DELETE", url, params={"version": shown["version"]})
        return self.client.post(f"{url}/status", json={"status": status, "version": shown["version"]})

    # What happens ---------------------------------------------------------------

    def routine(self) -> Routine:
        [routine] = self.book.routines()
        return routine

    def four_o_clock(self, day: int = 1, minutes: int = 0) -> None:
        """Let four o'clock of a coming day pass, or some minutes after it."""
        moment = clock.now().replace(hour=16, minute=0, second=0, microsecond=0)
        moment += timedelta(days=day, minutes=minutes)
        everyone_away(self.store, self.scheduler.engine.presence)

        async def passes() -> None:
            await self.scheduler.tick(moment - timedelta(minutes=1))
            await self.scheduler.tick(moment)

        asyncio.run(passes())

    def requests(self) -> list[dict[str, Any]]:
        listed: list[dict[str, Any]] = self.client.get("/api/control/approvals").json()
        return listed

    def held(self, day: int = 1) -> int:
        """The routine starts, its step is held and nothing reaches the home. The request's number."""
        before = {request["id"] for request in self.requests()}
        self.four_o_clock(day)
        [request] = [request for request in self.requests() if request["id"] not in before]
        assert request["status"] == "pending" and request["origin"] == f"routine:{self.routine().id}"
        assert self.book.runs()[0].actions[0]["outcome"] == "held"
        return int(request["id"])

    def decide(self, number: int, via: str, approve: bool = True) -> Any:
        if via == PHONE:
            headers = {"Authorization": f"Bearer {self.token}"}
            return self.client.post(
                f"/api/app/approvals/{number}", json={"approve": approve}, headers=headers
            )
        return self.client.post(f"/api/control/approvals/{number}", json={"approve": approve})

    def request(self, number: int) -> dict[str, Any]:
        [request] = [request for request in self.requests() if request["id"] == number]
        return request

    def log(self, number: int) -> list[tuple[str, str]]:
        """What the log says about a request, oldest first, as the control centre gets it."""
        entries = self.client.get("/api/control/approvals/audit").json()
        return [
            (entry["event"], entry["detail"]) for entry in reversed(entries) if entry["approval_id"] == number
        ]


def sql(store: Store, statement: str, *values: object) -> None:
    db, lock = store.extension("")
    with lock, db:
        db.execute(statement, values)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    store = Store(tmp_path / "pebbo.sqlite3")
    yield store
    store.close()


@pytest.fixture
def sara(store: Store) -> Person:
    return store.add_person("Sara", "owner")


@pytest.fixture
def mia(store: Store) -> Person:
    return store.add_person("Mia", "child")


@pytest.fixture
def house(
    store: Store, stand_in: StandIn, sara: Person, mia: Person, monkeypatch: pytest.MonkeyPatch
) -> House:
    """A home with the owner's phone and a routine a child taught, approved by the owner."""
    monkeypatch.setenv("PEBBO_HOST", "0.0.0.0")  # noqa: S104 - only read, nothing binds
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])
    house = House(store, stand_in, monkeypatch)
    house.connect()
    house.pair(sara)
    house.teach(mia, sara)
    return house


# The routine since the request -------------------------------------------------------


def paused(house: House) -> None:
    assert house.book.set_status(house.routine(), "paused") is not None


def resumed(house: House) -> None:
    waiting = house.book.set_status(house.routine(), "paused")
    assert waiting is not None
    assert house.book.activate(waiting, approved_by=waiting.approved_by) is not None


def edited(house: House) -> None:
    # No route changes a routine in place yet. Whatever does draws a new version with the change.
    sql(
        house.store,
        "UPDATE routines SET name = 'Anders', version = ? WHERE id = ?",
        secrets.token_hex(16),
        house.routine().id,
    )


def deleted(house: House) -> None:
    assert house.book.delete(house.routine())


def replaced(house: House) -> None:
    old = house.routine()
    teacher, owner = house.store.person(old.person_id), house.store.person(old.approved_by or 0)
    assert teacher is not None and owner is not None and house.book.delete(old)
    new = house.teach(teacher, owner, in_control_centre=False)
    # The same step at the same time, under the number the database gave out again.
    assert (new.id, new.actions, new.status) == (old.id, old.actions, "active")


CHANGES = [paused, resumed, edited, deleted, replaced]
Change = Callable[[House], None]


def nothing_ran(house: House, number: int, via: str) -> None:
    """The request is closed as invalid, nothing reached the home, and no later yes changes that."""
    request = house.request(number)
    assert (request["status"], request["outcome"]) == ("invalid", "routine")
    assert (request["arguments"], request["can_approve"]) == ({}, False)
    assert house.decide(number, via).status_code == 409
    assert house.decide(number, CONTROL if via == PHONE else PHONE).status_code == 409
    assert house.stand_in.locked == []


@pytest.mark.parametrize("via", CHANNELS)
@pytest.mark.parametrize("change", CHANGES)
def test_a_yes_after_the_routine_changed_runs_nothing(house: House, change: Change, via: str) -> None:
    number = house.held()
    change(house)

    reply = house.decide(number, via)

    assert reply.status_code == 409, reply.text
    assert house.log(number) == [("requested", "guarded device"), ("invalid", "routine")]
    nothing_ran(house, number, via)


@pytest.mark.parametrize("via", CHANNELS)
@pytest.mark.parametrize("change", CHANGES)
def test_a_change_while_the_devices_are_read_makes_the_yes_invalid(
    house: House, change: Change, via: str
) -> None:
    number = house.held()
    house.moments.at("listing", lambda: change(house))

    reply = house.decide(number, via)

    assert reply.status_code == 200
    assert (reply.json()["status"], reply.json()["outcome"]) == ("invalid", "routine")
    assert house.log(number) == [("requested", "guarded device"), ("approved", ""), ("invalid", "routine")]
    nothing_ran(house, number, via)


@pytest.mark.parametrize("via", CHANNELS)
@pytest.mark.parametrize("change", CHANGES)
def test_a_change_while_connecting_keeps_the_approved_call_from_being_sent(
    house: House, change: Change, via: str
) -> None:
    number = house.held()
    house.moments.at("connected", lambda: change(house))

    reply = house.decide(number, via)

    # The yes was valid when it came. What it approved was never sent, and the answer says why.
    assert reply.status_code == 200
    assert (reply.json()["status"], reply.json()["outcome"]) == ("invalid", "routine")
    assert house.log(number) == [("requested", "guarded device"), ("approved", ""), ("invalid", "routine")]
    nothing_ran(house, number, via)


@pytest.mark.parametrize("via", CHANNELS)
def test_an_unchanged_request_runs_its_step_exactly_once(house: House, via: str) -> None:
    number = house.held()

    reply = house.decide(number, via)

    assert reply.status_code == 200 and reply.json()["status"] == "done"
    assert reply.json()["dispatch"] == "completed"
    assert house.stand_in.locked == ["Haustür"]
    assert house.log(number) == [("requested", "guarded device"), ("approved", ""), ("executed", "done")]
    # Neither a second yes nor the scheduler's next looks send it again.
    assert house.decide(number, via).status_code == 409
    house.four_o_clock(minutes=5)
    assert house.stand_in.locked == ["Haustür"] and len(house.requests()) == 1


@pytest.mark.parametrize("via", CHANNELS)
@pytest.mark.parametrize("change", [paused, deleted, replaced])
def test_a_call_that_is_on_its_way_stays_sent(house: House, change: Change, via: str) -> None:
    number = house.held()
    house.moments.at("arrived", lambda: change(house))

    reply = house.decide(number, via)

    # It took effect, and nothing says that it did not.
    assert house.stand_in.locked == ["Haustür"]
    assert reply.status_code == 200 and reply.json()["status"] == "done"
    assert house.log(number)[-1] == ("executed", "done")


@pytest.mark.parametrize("via", CHANNELS)
def test_a_lost_answer_is_neither_a_call_that_was_not_sent_nor_sent_again(house: House, via: str) -> None:
    number = house.held()
    house.moments.lose_answer = True

    reply = house.decide(number, via)

    # The home did it, but the core never heard so. Nobody may take that for "nothing happened".
    assert house.stand_in.locked == ["Haustür"]
    assert reply.status_code == 200
    assert (reply.json()["status"], reply.json()["dispatch"]) == ("failed", "unknown")
    assert house.log(number)[-1] == ("failed", "unknown")
    house.moments.lose_answer = False
    assert house.decide(number, via).status_code == 409
    house.four_o_clock(minutes=5)
    assert house.stand_in.locked == ["Haustür"]


def test_pausing_and_resuming_in_the_control_centre_ends_the_request_and_the_next_run_asks_again(
    house: House,
) -> None:
    old = house.held()

    assert house.decide_routine("paused").is_success
    # The list no longer offers it, without anyone having to turn it down.
    assert (house.request(old)["status"], house.request(old)["can_approve"]) == ("invalid", False)
    assert house.decide_routine("active").is_success
    assert house.decide(old, PHONE).status_code == 409 and house.stand_in.locked == []

    # The routine as it is now asks for itself, and that request is as good as any.
    new = house.held(day=2)
    assert new != old
    assert house.decide(new, PHONE).json()["status"] == "done"
    assert house.stand_in.locked == ["Haustür"]


def test_a_request_for_a_deleted_routine_is_no_request_of_the_one_with_its_number(
    house: House, sara: Person, mia: Person
) -> None:
    old = house.held()
    number = house.routine().id

    assert house.decide_routine("deleted").is_success
    again = house.teach(mia, sara)
    assert again.id == number, "SQLite gives the number out again"

    assert house.decide(old, CONTROL).status_code == 409 and house.stand_in.locked == []
    # Its own request names the same number, and is the only one that counts.
    new = house.held(day=2)
    assert (house.request(new)["origin"], house.request(old)["origin"]) == (f"routine:{number}",) * 2
    assert house.decide(new, CONTROL).json()["status"] == "done"
    assert house.stand_in.locked == ["Haustür"]


# Another core, older data --------------------------------------------------------------


@pytest.mark.parametrize("via", CHANNELS)
@pytest.mark.parametrize("moment", ["", "listing", "connected"])
def test_a_yes_opens_nothing_once_pebbo_stops(
    house: House, moment: str, via: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The web server still answers for a moment after Ctrl+C, and the yes may have come just before."""
    number = house.held()

    def stop() -> None:
        house.approvals.registry.stopping = True

    if moment:
        house.moments.at(moment, stop)
    else:
        asyncio.run(house.stop_planned())

    reply = house.decide(number, via)

    assert (reply.json()["status"], reply.json()["outcome"]) == ("failed", "restart")
    assert house.stand_in.locked == [] and house.log(number)[-1] == ("invalid", "restart")
    for after in restarted(house, tmp_path, monkeypatch):
        assert after.decide(number, via).status_code == 409 and after.stand_in.locked == []


def test_nobody_is_asked_for_a_yes_once_pebbo_stops(house: House, monkeypatch: pytest.MonkeyPatch) -> None:
    """The routine began before, and its devices are still being read."""
    # What was read while the house was set up may be recent enough, and then nothing is read now.
    monkeypatch.setattr("pebbo.tools.mcp.LIVE_SECONDS", 0)

    def stop() -> None:
        house.approvals.registry.stopping = True

    house.moments.at("listing", stop)
    house.four_o_clock()

    assert house.approvals.registry.stopping and house.requests() == []
    assert [action["outcome"] for action in house.book.runs()[0].actions] == ["stopped"]
    assert house.stand_in.locked == []


@pytest.mark.parametrize("via", CHANNELS)
def test_a_call_on_its_way_when_pebbo_stops_counts_as_done(house: House, via: str) -> None:
    number = house.held()

    def stop() -> None:
        house.approvals.registry.stopping = True

    house.moments.at("arrived", stop)

    assert house.decide(number, via).json()["status"] == "done"
    assert house.stand_in.locked == ["Haustür"]


def restarted(house: House, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[House]:
    """The core stops and starts again on the same database."""
    house.store.close()
    store = Store(tmp_path / "pebbo.sqlite3")
    try:
        after = House(store, house.stand_in, monkeypatch)
        after.token, after.phone = house.token, house.phone
        after.connect()
        yield after
    finally:
        store.close()


@pytest.mark.parametrize("via", CHANNELS)
def test_a_request_does_not_outlive_the_core_that_made_it(
    house: House, via: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = house.held()

    for after in restarted(house, tmp_path, monkeypatch):
        assert (after.request(old)["status"], after.request(old)["outcome"]) == ("failed", "restart")
        assert after.decide(old, via).status_code == 409 and after.stand_in.locked == []

        # The routine is still active. Its next run asks, and that request can be approved.
        new = after.held(day=2)
        assert after.decide(new, via).json()["status"] == "done"
        assert after.stand_in.locked == ["Haustür"]


def test_a_request_from_before_versions_were_stored_approves_nothing(
    house: House, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = house.held()
    house.store.close()
    # A database as the release before this one left it, with a request still waiting.
    with sqlite3.connect(tmp_path / "pebbo.sqlite3") as before:
        before.execute("ALTER TABLE approvals DROP COLUMN routine")
        before.execute("ALTER TABLE approvals DROP COLUMN voices")
        assert "routine" not in [row[1] for row in before.execute("PRAGMA table_info(approvals)")]
        assert before.execute("SELECT status FROM approvals").fetchall() == [("pending",)]

    for after in restarted(house, tmp_path, monkeypatch):
        db, lock = after.store.extension("")
        with lock:
            assert [row["routine"] for row in db.execute("SELECT routine FROM approvals")] == [""]
        assert after.request(old)["status"] == "failed"
        assert after.decide(old, CONTROL).status_code == 409 and after.stand_in.locked == []


@pytest.mark.parametrize("version", ["", "0" * 32])
@pytest.mark.parametrize("via", CHANNELS)
def test_a_request_that_cannot_name_the_version_that_ran_approves_nothing(
    house: House, via: str, version: str
) -> None:
    # However such a row got there, for example written by an older program on the same database.
    number = house.held()
    sql(house.store, "UPDATE approvals SET routine = ? WHERE id = ?", version, number)

    assert house.decide(number, via).status_code == 409
    assert house.log(number)[-1] == ("invalid", "routine")
    nothing_ran(house, number, via)


# Who decided -----------------------------------------------------------------------


def phone_removed(house: House) -> None:
    assert house.store.remove_phone(house.phone)


def owner_replaced(house: House) -> None:
    jonas = house.store.add_person("Jonas", "adult")
    sql(house.store, "UPDATE people SET role = 'adult' WHERE role = 'owner'")
    sql(house.store, "UPDATE people SET role = 'owner' WHERE id = ?", jonas.id)


@pytest.mark.parametrize(
    ("via", "change", "why"),
    [
        (PHONE, phone_removed, "approver"),
        # The control centre now acts for the new owner, but the request was meant for the old one.
        (CONTROL, owner_replaced, "changed"),
        (PHONE, owner_replaced, "approver"),
    ],
)
def test_whoever_said_yes_must_still_be_allowed_to_when_the_call_is_sent(
    house: House, via: str, change: Change, why: str
) -> None:
    number = house.held()
    house.moments.at("connected", lambda: change(house))

    reply = house.decide(number, via)

    # The phone the yes came from, or the owner the control centre acts for, is checked as it is
    # after connecting, not only whoever asked. Nothing was sent yet, so nothing is.
    assert reply.status_code == 200
    assert (reply.json()["status"], reply.json()["outcome"]) == ("invalid", why)
    assert house.log(number)[-2:] == [("approved", ""), ("invalid", why)]
    assert house.decide(number, CONTROL).status_code == 409 and house.stand_in.locked == []


@pytest.mark.parametrize(("via", "change"), [(PHONE, phone_removed), (CONTROL, owner_replaced)])
def test_a_right_that_ends_after_the_call_left_takes_nothing_back(
    house: House, via: str, change: Change
) -> None:
    number = house.held()
    house.moments.at("arrived", lambda: change(house))

    reply = house.decide(number, via)

    assert house.stand_in.locked == ["Haustür"]
    assert reply.status_code == 200 and reply.json()["status"] == "done"
    assert house.log(number)[-1] == ("executed", "done")


# The voice that asked ----------------------------------------------------------------


@pytest.fixture
def jonas(store: Store) -> Person:
    return store.add_person("Jonas", "adult")


def asks(house: House, person: Person, origin: str = "voice", pairing: str = "") -> int:
    """The person asks for the lock in a conversation. The number of the request."""
    context = ToolContext(house.store, person, origin=origin, pairing=pairing)
    registry = house.scheduler.engine.registry
    result = asyncio.run(registry.call(LOCK_UP, {"name": "Haustür", "code": SECRET}, context))
    assert result.outcome == "held", result
    return int(result.data["approval_id"])


@pytest.mark.parametrize("via", CHANNELS)
def test_a_profile_reusing_the_number_after_dispatch_inherits_no_request_or_audit_identity(
    house: House, jonas: Person, via: str
) -> None:
    number = asks(house, jonas)

    def replace_requester() -> None:
        house.store.remove_person(jonas.id)
        give_numbers_again(house.store)
        assert house.store.add_person("Robin", "adult").id == jonas.id

    house.moments.at("arrived", replace_requester)
    reply = house.decide(number, via)
    assert reply.status_code == 404 and SECRET not in reply.text
    assert house.stand_in.locked == ["Haustür"]
    assert house.decide(number, via).status_code == 404 and not house.requests()
    log = house.client.get("/api/control/approvals/audit")
    entries = [row for row in reversed(log.json()) if row["approval_id"] == number]
    assert [row["event"] for row in entries] == ["requested", "approved", "executed"]
    assert SECRET not in log.text and "Robin" not in log.text
    replacement = house.store.person(jonas.id)
    assert replacement is not None and replacement.name == "Robin"
    house.pair(replacement)
    listed = house.client.get("/api/app/approvals", headers={"Authorization": f"Bearer {house.token}"})
    assert listed.status_code == 200 and listed.json() == []
    assert house.decide(number, PHONE).status_code == 404 and house.stand_in.locked == ["Haustür"]
    assert all(row["person_id"] != replacement.id for row in entries)


def starts_with(house: House, trigger: dict[str, Any], conditions: list[dict[str, Any]]) -> None:
    """The routine of the house now starts in another way, approved by the owner like before."""
    old = house.routine()
    assert house.book.delete(old) and old.person_id is not None
    limits: dict[str, Any] = {"needs_owner": True, "cooldown_minutes": 0, "daily_limit": 6}
    new = house.book.add(old.person_id, "Ankunft", "", trigger, conditions, old.actions, **limits)
    assert house.book.activate(new, approved_by=old.approved_by) is not None


def comes_home(house: House, person: Person) -> int:
    """The person is heard, which starts a routine someone else taught and approved."""
    starts_with(house, {"type": "arrive", "who": person.id}, [])
    presence_for(house.store).heard(person.id)
    asyncio.run(house.scheduler.tick())
    [request] = [request for request in house.requests() if request["status"] == "pending"]
    return int(request["id"])


def is_home_at_four(house: House, person: Person, condition: dict[str, Any] | None = None) -> int:
    """The clock starts the routine, but it only runs because the person was heard."""
    at_home = condition or {"type": "person_home", "who": person.id}
    starts_with(house, {"type": "time", "at": "16:00", "weekdays": []}, [at_home])
    presence = presence_for(house.store)
    presence.heard(person.id, clock.now().timestamp() + 3 * 24 * 3600)
    return house.held()


def someone_is_home_at_four(house: House, person: Person) -> int:
    return is_home_at_four(house, person, {"type": "someone_home"})


def voice_reset(house: House, person: Person) -> None:
    assert house.client.delete(f"/api/control/people/{person.id}/voice").is_success


def recognition_off(house: House, person: Person) -> None:
    url = f"/api/control/people/{person.id}"
    assert house.client.patch(url, json={"voice_enabled": False}).is_success


def profile_removed(house: House, person: Person) -> None:
    """The person is removed, and someone new gets their number."""
    assert house.client.delete(f"/api/control/people/{person.id}").is_success
    give_numbers_again(house.store)
    assert house.store.add_person("Tom", "adult").id == person.id


Asked = Callable[[House, Person], int]
Ends = Callable[[House, Person], None]
BY_VOICE = pytest.mark.parametrize("asked", [asks, comes_home, is_home_at_four, someone_is_home_at_four])
VOICE_ENDS = pytest.mark.parametrize("ends", [voice_reset, recognition_off, profile_removed])


@BY_VOICE
@VOICE_ENDS
def test_a_request_ends_in_the_same_step_as_the_voice_that_caused_it(
    house: House, jonas: Person, asked: Asked, ends: Ends
) -> None:
    number = asked(house, jonas)

    ends(house, jonas)

    # Stored as ended before anyone looks at the requests again.
    stored = house.approvals.book.approval(number)
    if asked is asks and ends is profile_removed:
        assert stored is None, "their own requests go with the person"
    else:
        assert stored is not None
        assert (stored.status, stored.outcome, stored.arguments) == ("invalid", "voice", {})
    assert house.log(number) == [("requested", "guarded device"), ("invalid", "voice")]
    entry = house.approvals.audit(1)[0]
    assert (entry.approval_id, entry.person_id, entry.targets) == (number, None, "Haustür")
    for via in CHANNELS:
        assert house.decide(number, via).status_code == (404 if stored is None else 409)
    assert house.stand_in.locked == []


@BY_VOICE
@VOICE_ENDS
def test_an_approved_call_is_not_sent_once_the_voice_that_caused_it_is_gone(
    house: House, jonas: Person, asked: Asked, ends: Ends
) -> None:
    number = asked(house, jonas)
    house.moments.at("connected", lambda: ends(house, jonas))

    reply = house.decide(number, PHONE)

    if asked is asks and ends is profile_removed:
        assert reply.status_code == 404 and house.log(number)[-1] == ("invalid", "person")
    else:
        assert (reply.json()["status"], reply.json()["outcome"]) == ("invalid", "voice")
        assert house.log(number)[-2:] == [("approved", ""), ("invalid", "voice")]
    assert house.stand_in.locked == []


@BY_VOICE
def test_a_voice_that_ends_after_the_call_left_takes_nothing_back(
    house: House, jonas: Person, asked: Asked
) -> None:
    number = asked(house, jonas)
    house.moments.at("arrived", lambda: voice_reset(house, jonas))

    assert house.decide(number, PHONE).json()["status"] == "done"
    assert house.stand_in.locked == ["Haustür"] and house.log(number)[-1] == ("executed", "done")


@pytest.mark.parametrize("moment", ["", "connected"])
@pytest.mark.parametrize("asked", ["phone chat", "clock", "someone else's voice"])
def test_a_request_that_did_not_come_from_that_voice_stays_valid(
    house: House, sara: Person, mia: Person, jonas: Person, asked: str, moment: str
) -> None:
    if asked == "phone chat":
        number = asks(house, sara, f"phone:{house.phone}", hash_of_token(house.token))
    else:
        number = house.held() if asked == "clock" else asks(house, jonas)

    def end() -> None:
        for person in (sara, mia):
            voice_reset(house, person)

    if moment:
        house.moments.at(moment, end)
    else:
        end()

    assert house.decide(number, PHONE).json()["status"] == "done"
    assert house.stand_in.locked == ["Haustür"]


@pytest.mark.parametrize("asked", [asks, comes_home])
def test_a_voice_request_does_not_outlive_the_core_either(
    house: House, jonas: Person, asked: Asked, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    number = asked(house, jonas)

    for after in restarted(house, tmp_path, monkeypatch):
        voice_reset(after, jonas)
        ended = after.request(number)
        assert (ended["status"], ended["outcome"]) == ("failed", "restart")
        assert after.log(number) == [("requested", "guarded device"), ("invalid", "restart")]
        assert after.decide(number, PHONE).status_code == 409 and after.stand_in.locked == []


def held_with(house: House, conditions: list[dict[str, Any]], *near: Person) -> int:
    """The clock starts the routine while these people are at home, and its step is held."""
    starts_with(house, {"type": "time", "at": "16:00", "weekdays": []}, conditions)
    for person in near:
        presence_for(house.store).heard(person.id, clock.now().timestamp() + 3 * 24 * 3600)
    return house.held()


SOMEONE = {"type": "someone_home"}


@pytest.mark.parametrize("moment", ["", "connected"])
@pytest.mark.parametrize("gone", [0, 1])
@VOICE_ENDS
def test_someone_at_home_stays_true_while_one_of_the_voices_heard_then_is_left(
    house: House, jonas: Person, ends: Ends, gone: int, moment: str
) -> None:
    lena = house.store.add_person("Lena", "adult")
    number = held_with(house, [SOMEONE], jonas, lena)
    # The highest number is the one a new person gets, see ``profile_removed``.
    person = [lena, jonas][gone]
    if ends is profile_removed and person is jonas:
        ends = voice_reset
    if moment:
        house.moments.at(moment, lambda: ends(house, person))
    else:
        ends(house, person)
        assert house.request(number)["status"] == "pending"

    assert house.decide(number, PHONE).json()["status"] == "done"
    assert house.stand_in.locked == ["Haustür"]


@pytest.mark.parametrize("via", CHANNELS)
def test_someone_at_home_ends_with_the_last_voice_heard_then(house: House, jonas: Person, via: str) -> None:
    lena = house.store.add_person("Lena", "adult")
    number = held_with(house, [SOMEONE], jonas, lena)
    # Whoever comes home later had no part in it.
    tom = house.store.add_person("Tom", "adult")
    presence_for(house.store).heard(tom.id)

    voice_reset(house, lena)
    # A voice that is heard again is a new one.
    presence_for(house.store).heard(lena.id)
    voice_reset(house, jonas)

    stored = house.approvals.book.approval(number)
    assert stored is not None and (stored.status, stored.outcome) == ("invalid", "voice")
    entry = house.approvals.audit(1)[0]
    assert (entry.approval_id, entry.detail, entry.person_id) == (number, "voice", None)
    assert house.decide(number, via).status_code == 409 and house.stand_in.locked == []


@pytest.mark.parametrize("before", [False, True])
def test_an_approved_call_is_not_sent_once_everyone_heard_then_is_gone(
    house: House, jonas: Person, before: bool
) -> None:
    lena = house.store.add_person("Lena", "adult")
    number = held_with(house, [SOMEONE], jonas, lena)
    if before:
        voice_reset(house, lena)

    def end() -> None:
        voice_reset(house, lena)
        voice_reset(house, jonas)

    house.moments.at("connected", end)

    reply = house.decide(number, PHONE).json()

    assert (reply["status"], reply["outcome"]) == ("invalid", "voice")
    assert house.log(number)[-2:] == [("approved", ""), ("invalid", "voice")]
    assert house.stand_in.locked == []


@pytest.mark.parametrize("moment", ["", "connected"])
@pytest.mark.parametrize(("gone", "ends"), [("Jonas", True), ("Lena", False)])
def test_each_condition_needs_a_voice_of_its_own(
    house: House, jonas: Person, gone: str, ends: bool, moment: str
) -> None:
    lena = house.store.add_person("Lena", "adult")
    # Lena alone still makes "someone is at home" true, but not that Jonas is.
    number = held_with(house, [SOMEONE, {"type": "person_home", "who": jonas.id}], jonas, lena)
    person = {"Jonas": jonas, "Lena": lena}[gone]
    if moment:
        house.moments.at(moment, lambda: voice_reset(house, person))
    else:
        voice_reset(house, person)

    reply = house.decide(number, PHONE)

    request = house.request(number)
    assert (request["status"], request["outcome"]) == (("invalid", "voice") if ends else ("done", "done"))
    assert reply.status_code == (409 if ends and not moment else 200)
    assert house.stand_in.locked == ([] if ends else ["Haustür"])


def test_a_request_of_several_voices_does_not_outlive_the_core(
    house: House, jonas: Person, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lena = house.store.add_person("Lena", "adult")
    number = held_with(house, [SOMEONE], jonas, lena)
    voice_reset(house, lena)

    for after in restarted(house, tmp_path, monkeypatch):
        assert (after.request(number)["status"], after.request(number)["outcome"]) == ("failed", "restart")
        voice_reset(after, jonas)
        assert after.log(number) == [("requested", "guarded device"), ("invalid", "restart")]
        assert after.decide(number, PHONE).status_code == 409 and after.stand_in.locked == []


@pytest.mark.parametrize(
    "voices", ["", "?", "{}", "3", "[3]", "[{}]", '[{"x": 0}]', '[{"3": "0"}]', "[null]"]
)
def test_voices_nobody_can_read_count_as_gone(house: House, jonas: Person, voices: str) -> None:
    number = held_with(house, [SOMEONE], jonas)
    sql(house.store, "UPDATE approvals SET voices = ? WHERE id = ?", voices, number)

    reply = house.decide(number, PHONE).json()

    assert (reply["status"], reply["outcome"]) == ("invalid", "voice") and house.stand_in.locked == []


@pytest.mark.parametrize("voices", ["[]", '[{"1": 0}]'])
def test_a_request_is_bound_to_the_voices_it_was_made_with(house: House, jonas: Person, voices: str) -> None:
    number = held_with(house, [SOMEONE], jonas)
    sql(house.store, "UPDATE approvals SET voices = ? WHERE id = ?", voices, number)

    reply = house.decide(number, PHONE).json()

    assert (reply["status"], reply["outcome"]) == ("invalid", "changed") and house.stand_in.locked == []


def test_a_voice_that_ends_while_its_routine_runs_leaves_no_request(
    house: House, jonas: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    starts_with(house, {"type": "arrive", "who": jonas.id}, [])
    monkeypatch.setattr(mcp, "LIVE_SECONDS", 0)
    house.moments.at("listing", lambda: voice_reset(house, jonas))
    presence_for(house.store).heard(jonas.id)
    asyncio.run(house.scheduler.tick())

    # The history says that a person of the routine or their voice was removed.
    assert not house.moments.happens
    assert house.book.runs()[0].actions[0]["outcome"] == "no person"
    assert house.requests() == [] and house.stand_in.locked == []


# What is written down ----------------------------------------------------------------


@pytest.fixture
def details() -> Iterator[list[str]]:
    """The lines of a core whose owner asked for details, written through its own log setup."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    lines: list[str] = []
    configure_logging("DEBUG", sink=lines.append)
    yield lines
    logger.remove()
    logger.add(sys.stderr)
    root.handlers[:] = handlers
    root.setLevel(level)


def goes_through(_house: House) -> None:
    pass


def connection_refused(house: House) -> None:
    house.moments.refuse_the_call(ConnectionRefusedError(f"No way in with {SECRET} for {READING}"))


def stopped_before_sending(house: House) -> None:
    house.moments.at("connected", lambda: paused(house))


def error_from_the_home(house: House) -> None:
    house.stand_in.fails = True


def answer_nobody_can_read(house: House) -> None:
    house.stand_in.garbles = True


ENDINGS: list[tuple[Change, tuple[str, str], list[str]]] = [
    (goes_through, ("done", "done"), ["Haustür"]),
    (connection_refused, ("failed", "not_sent"), []),
    (stopped_before_sending, ("invalid", "routine"), []),
    (error_from_the_home, ("failed", "rejected"), []),
    (answer_nobody_can_read, ("failed", "unknown"), []),
]


@pytest.mark.parametrize("via", CHANNELS)
@pytest.mark.parametrize(("happens", "ends", "locked"), ENDINGS)
def test_details_for_troubleshooting_never_repeat_what_a_call_was_given_or_answered(
    details: list[str], house: House, happens: Change, ends: tuple[str, str], locked: list[str], via: str
) -> None:
    number = house.held()
    assert SECRET in json.dumps(house.request(number)["arguments"]), "the waiting call is kept exactly"
    happens(house)

    reply = house.decide(number, via)

    assert reply.status_code == 200 and (reply.json()["status"], reply.json()["outcome"]) == ends
    if ends[0] == "failed":
        assert reply.json()["dispatch"] == house.request(number)["dispatch"] == ends[1]
        assert house.log(number)[-1] == ends
        assert house.decide(number, via).status_code == 409
    assert house.stand_in.locked == locked
    written = "".join(details)
    # The call has its line at DEBUG, which says that it was made and nothing else.
    [called] = [line for line in details if "is called" in line and "HassTurnOn" in line]
    assert "DEBUG" in called and called.rstrip().endswith("tool HassTurnOn is called")
    assert f"Approval {number} given" in written
    if happens is answer_nobody_can_read:
        # The library's own line stays, with the kind of error and where it happened.
        assert "Error parsing JSON response" in written and "ValidationError" in written
    assert SECRET not in written and READING not in written
    assert SECRET not in reply.text and READING not in reply.text
    for kept in ("/api/control/approvals/audit", "/api/control/approvals"):
        text = house.client.get(kept).text
        assert SECRET not in text and READING not in text
    db, lock = house.store.extension("")
    with lock:
        rows = [tuple(row) for row in db.execute("SELECT * FROM approvals")]
        rows += [tuple(row) for row in db.execute("SELECT * FROM approval_audit")]
    assert SECRET not in repr(rows) and READING not in repr(rows)
