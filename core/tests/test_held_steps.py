"""A held step of a routine is tied to the routine that asked for it, as it ran.

Everything runs through the real core: its scheduler starts a routine, its tool registry and
approvals hold the guarded step, and the decision comes in through the control centre or a paired
phone. The home is a stand-in MCP server on 127.0.0.1 with synthetic devices. It counts what
reaches it, so a test sees what was really sent and how often.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from clients import local_client
from loguru import logger
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from test_mcp import TOKEN, RequireToken, free_port

from pebbo import clock, phones
from pebbo.app import create_app
from pebbo.approvals.service import Approvals
from pebbo.routines.engine import RoutineScheduler
from pebbo.routines.storage import Routine, RoutineBook, routine_book
from pebbo.store import McpServer, Person, Store
from pebbo.tools import mcp
from pebbo.tools.mcp import McpTools, open_session

LOCK_UP = "zuhause_HassTurnOn"
SECRET = "geheim-4711"  # noqa: S105 - a made-up value that must never reach a log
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
        self.server = MCPServer("Stand-in home")

        @self.server.tool(name="HassTurnOn", description="Turns on/opens/presses a device or entity.")
        def turn_on(name: str, area: str = "", code: str = "") -> str:
            self.locked.append(name)
            done = {"targets": [], "success": [{"name": name, "type": "entity"}], "failed": []}
            return json.dumps({"speech": {}, "response_type": "action_done", "data": done})

        @self.server.tool(name="GetLiveContext", description="Current state of all devices.")
        def live() -> str:
            return json.dumps({"success": True, "result": LIVE})


@pytest.fixture(scope="module")
def running() -> Iterator[StandIn]:
    stand_in = StandIn()
    port = free_port()
    app = RequireToken(stand_in.server.streamable_http_app(stateless_http=True, json_response=True))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started
    stand_in.url = f"http://127.0.0.1:{port}/mcp"
    yield stand_in
    server.should_exit = True
    thread.join(5)


@pytest.fixture
def stand_in(running: StandIn) -> StandIn:
    running.locked.clear()
    return running


class Moments:
    """Lets something happen once at a moment of a decision, and can lose the home's answer.

    ``listing``: while the devices are read for the decision. ``connected``: the core has
    connected for the approved call and has not sent it. ``sending``: the call is on its way.
    """

    def __init__(self) -> None:
        self.happens: dict[str, Callable[[], object]] = {}
        self.listed = False
        self.lose_answer = False

    def at(self, moment: str, happens: Callable[[], object]) -> None:
        self.happens, self.listed = {moment: happens}, False

    def _now(self, moment: str) -> None:
        happens = self.happens.pop(moment, None)
        if happens is not None:
            happens()

    @asynccontextmanager
    async def session(self, server: McpServer) -> AsyncIterator[Any]:
        async with open_session(server) as client:
            if self.listed:
                # The devices were read for this decision, so this connection is for the call.
                self._now("connected")
            send = client.call_tool

            async def call_tool(name: str, arguments: dict[str, Any]) -> CallToolResult:
                if name == "GetLiveContext":
                    self._now("listing")
                    devices = await send(name, arguments)
                    self.listed = True
                    return devices
                self._now("sending")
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
        # The core connects like always. The test only looks on and lets things happen meanwhile.
        monkeypatch.setattr(
            mcp, "McpTools", lambda store, registry: McpTools(store, registry, self.moments.session)
        )
        core = create_app(store=store)
        self.client = local_client(core)
        self.scheduler: RoutineScheduler = core.state.routines
        self.approvals: Approvals = core.state.approvals
        self.book: RoutineBook = routine_book(store)
        self.token = ""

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
        self.token = paired.json()["token"]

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
    assert (request["status"], request["arguments"], request["can_approve"]) == ("invalid", {}, False)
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

    assert reply.status_code == 200 and (reply.json()["status"], reply.json()["outcome"]) == ("invalid", "")
    assert house.log(number) == [("requested", "guarded device"), ("invalid", "routine")]
    nothing_ran(house, number, via)


@pytest.mark.parametrize("via", CHANNELS)
@pytest.mark.parametrize("change", CHANGES)
def test_a_change_while_connecting_keeps_the_approved_call_from_being_sent(
    house: House, change: Change, via: str
) -> None:
    number = house.held()
    house.moments.at("connected", lambda: change(house))

    reply = house.decide(number, via)

    # The yes was valid when it came. What it approved was never sent, and the log says so.
    assert reply.status_code == 200
    assert (reply.json()["status"], reply.json()["outcome"]) == ("invalid", "not sent")
    assert house.log(number) == [("requested", "guarded device"), ("approved", ""), ("invalid", "routine")]
    nothing_ran(house, number, via)


@pytest.mark.parametrize("via", CHANNELS)
def test_an_unchanged_request_runs_its_step_exactly_once(house: House, via: str) -> None:
    number = house.held()

    reply = house.decide(number, via)

    assert reply.status_code == 200 and reply.json()["status"] == "done"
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
    house.moments.at("sending", lambda: change(house))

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
    assert (reply.json()["status"], reply.json()["outcome"]) == ("failed", "failed")
    assert house.log(number)[-1] == ("failed", "failed")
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


def restarted(house: House, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[House]:
    """The core stops and starts again on the same database."""
    house.store.close()
    store = Store(tmp_path / "pebbo.sqlite3")
    try:
        after = House(store, house.stand_in, monkeypatch)
        after.token = house.token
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
        assert (after.request(old)["status"], after.request(old)["outcome"]) == ("invalid", "restart")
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
        assert "routine" not in [row[1] for row in before.execute("PRAGMA table_info(approvals)")]
        assert before.execute("SELECT status FROM approvals").fetchall() == [("pending",)]

    for after in restarted(house, tmp_path, monkeypatch):
        db, lock = after.store.extension("")
        with lock:
            assert [row["routine"] for row in db.execute("SELECT routine FROM approvals")] == [""]
        assert after.request(old)["status"] == "invalid"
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


# What is written down ----------------------------------------------------------------


@pytest.mark.parametrize("moment", ["listing", "connected"])
def test_neither_the_log_nor_the_core_repeats_what_the_step_was_given(house: House, moment: str) -> None:
    messages: list[str] = []
    # The level the core logs at. DEBUG is the owner's choice to see more.
    sink = logger.add(lambda message: messages.append(str(message)), level="INFO")
    try:
        number = house.held()
        assert SECRET in json.dumps(house.request(number)["arguments"]), "the waiting call is kept exactly"
        house.moments.at(moment, lambda: paused(house))
        assert house.decide(number, CONTROL).json()["status"] == "invalid"
    finally:
        logger.remove(sink)

    assert any(f"Approval {number}" in message for message in messages)
    assert SECRET not in "".join(messages)
    assert SECRET not in house.client.get("/api/control/approvals/audit").text
    assert SECRET not in house.client.get("/api/control/approvals").text
    db, lock = house.store.extension("")
    with lock:
        kept = [tuple(row) for row in db.execute("SELECT * FROM approvals")]
        kept += [tuple(row) for row in db.execute("SELECT * FROM approval_audit")]
    assert SECRET not in repr(kept)
