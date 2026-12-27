"""Pebbo goes back by itself to a server that was away, over HTTPS only, and catches nothing up.

The clock is staged: a test says when the time until the next attempt has passed.
"""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
import threading
import time
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import Any

import pytest
from clients import local_client
from loguru import logger
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, CallToolResult, ListToolsResult, TextContent
from mcp.types import Tool as McpTool
from test_https_integrations import Home, running
from test_https_integrations import home as real_home
from test_mcp import LIVE, TOKEN, context

from pebbo.app import create_app
from pebbo.approvals.service import ASK_OWNER, Approvals
from pebbo.approvals.storage import approval_book
from pebbo.languages import within
from pebbo.routines.engine import Firing, RoutineEngine
from pebbo.routines.storage import routine_book
from pebbo.store import McpServer, Store
from pebbo.tools import mcp
from pebbo.tools.mcp import (
    BY_HAND,
    REDIRECTED,
    TOKEN_REFUSED,
    UNREACHABLE,
    UNTRUSTED,
    McpTools,
    Redirected,
    TokenRefused,
    set_home,
)
from pebbo.tools.registry import ToolRegistry

__all__ = ["real_home"]

URL = "https://home.example.net:8123/api/mcp/assist"
TURN_ON = "home_assistant_HassTurnOn"
LAMP = {"name": "Stehlampe"}
GONE = "Home Assistant ist gerade nicht erreichbar."


async def settle() -> None:
    for _ in range(60):
        await asyncio.sleep(0)


class Clock:
    def __init__(self) -> None:
        self.asked: list[float] = []
        self._waiting: list[asyncio.Future[None]] = []

    async def sleep(self, seconds: float) -> None:
        self.asked.append(seconds)
        waiting = asyncio.get_running_loop().create_future()
        self._waiting.append(waiting)
        try:
            await waiting
        finally:
            self._waiting.remove(waiting)

    async def passes(self) -> None:
        """Every time someone waits for is over."""
        await settle()
        for waiting in list(self._waiting):
            waiting.set_result(None)
        await settle()

    @property
    def waiting(self) -> int:
        return len(self._waiting)


class Service:
    """Home Assistant as the sessions see it. ``down`` says for which entries it fails, and how."""

    def __init__(self) -> None:
        self.down: dict[int, BaseException] = {}
        self.opened: list[tuple[int, str]] = []
        self.calls: list[str] = []
        self.turned_down: Exception | None = None
        self.hangs = False

    @asynccontextmanager
    async def session(self, server: McpServer) -> AsyncIterator[Service]:
        self.opened.append((server.id, server.url))
        if self.hangs:
            await asyncio.Event().wait()
        if server.id in self.down:
            raise self.down[server.id]
        yield self

    async def list_tools(self, cursor: str | None = None) -> ListToolsResult:
        names = ("HassTurnOn", "GetLiveContext")
        schema = {"type": "object", "properties": {"name": {"type": "string"}}}
        return ListToolsResult(tools=[McpTool(name=n, description=n, input_schema=schema) for n in names])

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        if name == "GetLiveContext":
            text = json.dumps({"success": True, "result": LIVE})
            return CallToolResult(content=[TextContent(type="text", text=text)])
        if self.turned_down is not None:
            raise self.turned_down
        self.calls.append(name)
        return CallToolResult(content=[TextContent(type="text", text="OK")])


class House:
    def __init__(self) -> None:
        self.store, self.registry = Store(":memory:"), ToolRegistry()
        self.clock, self.service = Clock(), Service()
        self.tools = McpTools(self.store, self.registry, self.service.session, self.clock.sleep)
        self.approvals = self.registry.guard = Approvals(self.store, self.registry, self.tools)
        self.server = self.add("Home Assistant", URL)

    def add(self, name: str, url: str, token: str = TOKEN) -> McpServer:
        server = self.store.add_mcp_server(name, url, token)
        set_home(self.store, server, True)
        return server

    def fails(self, error: BaseException | None = None) -> None:
        self.service.down[self.server.id] = error or ConnectionRefusedError("off")

    @property
    def state(self) -> tuple[str, str]:
        status = self.tools.status(self.server.id)
        return status.state, status.message

    @property
    def attempts(self) -> int:
        return len(self.service.opened)

    def run(self, scene: Callable[[], Coroutine[Any, Any, None]]) -> None:
        async def all_of_it() -> None:
            self.tools.start()
            await settle()
            try:
                await scene()
            finally:
                self.tools.stop()
                await settle()

        asyncio.run(all_of_it())


@pytest.fixture
def house() -> House:
    return House()


@contextmanager
def lines() -> Iterator[list[str]]:
    said: list[str] = []
    number = logger.add(lambda line: said.append(str(line)), level="INFO", format="{level} {message}")
    try:
        yield said
    finally:
        logger.remove(number)


def test_a_server_that_is_off_at_the_start_is_found_later(house: House) -> None:
    house.fails()

    async def scene() -> None:
        assert house.state == ("error", UNREACHABLE) and house.registry.tools() == []
        for _ in range(8):
            await house.clock.passes()
        assert house.clock.asked == [5, 10, 20, 40, 80, 160, 300, 300, 300]
        assert house.attempts == 9
        [text] = await house.registry.context(context(house.store, "adult"))
        assert text.startswith(GONE)

        house.service.down.clear()
        await house.clock.passes()
        assert house.state == ("connected", "") and house.registry.get(TURN_ON) is not None
        assert house.clock.waiting == 0
        # Only connecting was tried. A new command works, and once.
        assert house.service.calls == []
        assert (await house.registry.call(TURN_ON, LAMP, context(house.store, "adult"))).ok
        assert house.service.calls == ["HassTurnOn"]

    with lines() as said:
        house.run(scene)
    about = [line for line in said if "MCP server 1 " in line]
    assert [line.split()[0] for line in about] == ["WARNING", "INFO"], about  # One line each.
    assert TOKEN not in "".join(said) and "home.example.net" not in "".join(said)


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (TokenRefused(401), TOKEN_REFUSED),
        (ssl.SSLCertVerificationError("wrong name"), UNTRUSTED),
        (Redirected(307), REDIRECTED),
    ],
)
def test_a_server_that_refuses_is_left_alone(house: House, error: Exception, message: str) -> None:
    house.fails()

    async def scene() -> None:
        house.fails(error)
        await house.clock.passes()
        assert house.state == ("error", message) and house.attempts == 2
        assert house.clock.waiting == 0
        await house.clock.passes()
        assert house.attempts == 2
        house.service.down.clear()  # The owner chooses «Neu verbinden».
        assert (await house.tools.refresh_server(house.server.id)).state == "connected"

    house.run(scene)


def switch_off(house: House) -> None:
    house.store.update_mcp_server(house.server.id, shown=URL, enabled=False)


def remove(house: House) -> None:
    house.store.remove_mcp_server(house.server.id, shown=URL)


def to_plain_http(house: House) -> None:
    house.store.update_mcp_server(house.server.id, shown=URL, url=URL.replace("https", "http"), token="")


@pytest.mark.parametrize("change", [switch_off, remove, to_plain_http])
@pytest.mark.parametrize("under_way", [False, True], ids=["waiting", "during an attempt"])
def test_what_the_owner_changes_counts_at_once(
    house: House, change: Callable[[House], None], under_way: bool
) -> None:
    house.fails()

    async def scene() -> None:
        if under_way:
            house.service.hangs = True
            await house.clock.passes()
            house.service.hangs = False
        change(house)
        if change is remove:
            house.tools.forget(house.server.id)
        else:
            await house.tools.refresh_server(house.server.id)
        before = house.attempts
        await house.clock.passes()
        assert house.attempts == before and house.clock.waiting == 0

    house.run(scene)


def test_a_change_from_elsewhere_counts_before_the_next_attempt(house: House) -> None:
    """For example by setup, which writes to the database while Pebbo runs."""
    house.fails()

    async def scene() -> None:
        to_plain_http(house)
        await house.clock.passes()
        assert house.attempts == 1 and house.clock.waiting == 0

    house.run(scene)


def test_a_new_address_is_tried_and_not_the_old_one(house: House) -> None:
    house.fails()
    other = URL.replace("home.", "new.")

    async def scene() -> None:
        house.store.update_mcp_server(house.server.id, shown=URL, url=other, token=TOKEN)
        await house.tools.refresh_server(house.server.id)
        await house.clock.passes()
        assert [url for _id, url in house.service.opened] == [URL, other, other]
        assert house.clock.asked == [5, 5, 10]

    house.run(scene)


def test_shutting_down_ends_an_attempt_under_way(house: House) -> None:
    house.fails()

    async def scene() -> None:
        house.service.hangs = True
        await house.clock.passes()
        assert house.attempts == 2
        house.tools.stop()
        await settle()
        assert not house.tools._tasks
        house.service.hangs = False
        await house.clock.passes()
        assert house.attempts == 2 and house.clock.waiting == 0

    house.run(scene)


def test_one_server_away_does_not_hold_up_the_other(house: House) -> None:
    other = house.add("Werkstatt", "https://workshop.example.net/mcp")
    house.fails()

    async def scene() -> None:
        await house.clock.passes()
        assert house.tools.status(other.id).state == "connected" and house.state[0] == "error"
        assert [number for number, _url in house.service.opened] == [
            house.server.id,
            other.id,
            house.server.id,
        ]

    house.run(scene)


def test_over_plain_http_only_the_owner_connects_again(house: House) -> None:
    house.store.update_mcp_server(house.server.id, shown=URL, url="http://127.0.0.1/mcp", token="")
    house.fails()

    async def scene() -> None:
        assert house.state == ("error", f"{UNREACHABLE} {BY_HAND}") and house.clock.asked == []
        house.service.down.clear()
        assert (await house.tools.refresh_server(house.server.id)).state == "connected"
        house.fails()
        assert not (await house.registry.call(TURN_ON, LAMP, context(house.store, "adult"))).ok
        await settle()
        assert house.clock.asked == []

    house.run(scene)


@pytest.mark.parametrize("language", ["de", "en"])
def test_an_outage_is_named_and_nothing_is_caught_up(house: House, language: str) -> None:
    adult = context(house.store, "adult")
    adult.language = language
    house.store.add_person("Sara", "owner")
    spoken = "Stehlampe"
    step = {"type": "tool", "tool": TURN_ON, "arguments": LAMP, "guarded": False, "spoken": spoken}

    async def scene() -> None:
        assert adult.person is not None
        trigger = {"type": "time", "at": "18:00"}
        limits: Any = {"cooldown_minutes": 0, "daily_limit": 9, "status": "active"}
        routine = routine_book(house.store).add(adult.person.id, "Licht", "", trigger, [], [step], **limits)
        house.fails()
        held = await house.registry.call(TURN_ON, LAMP, adult)
        gone = GONE if language == "de" else "Home Assistant cannot be reached right now."
        # Without a readable list of the devices it still takes the owner (docs/approvals.md).
        assert (held.say, held.outcome) == (f"{gone} {within(ASK_OWNER, language)}", "held")
        engine = RoutineEngine(house.store, house.registry)
        run = await engine.run(routine, Firing("18:00", by_clock=True))
        assert run is not None and run.result != "done"
        assert house.state[0] == "error" and house.registry.get(TURN_ON) is not None
        [text] = await house.registry.context(adult)
        assert text.startswith(GONE)

        house.service.down.clear()
        await house.clock.passes()
        assert house.state == ("connected", "") and house.service.calls == []
        waiting = approval_book(house.store).approval(held.data["approval_id"])
        assert waiting is not None and waiting.status == "pending"
        assert (await house.registry.call(TURN_ON, LAMP, adult)).ok
        assert house.service.calls == ["HassTurnOn"]

    house.run(scene)


def test_a_command_that_is_answered_ends_the_outage_too(house: House) -> None:
    adult = context(house.store, "adult")

    async def scene() -> None:
        house.fails()
        await house.tools.overview("mcp:Home Assistant", fresh=True)
        assert house.state[0] == "error" and house.clock.asked == [5]
        house.service.down.clear()
        assert (await house.registry.call(TURN_ON, LAMP, adult)).ok
        assert house.state == ("connected", "") and house.service.calls == ["HassTurnOn"]
        await settle()
        assert house.clock.waiting == 0

    house.run(scene)


def test_a_server_that_turns_one_request_down_is_not_away(house: House) -> None:
    async def scene() -> None:
        house.service.turned_down = MCPError(INVALID_PARAMS, "synthetic")
        assert not (await house.registry.call(TURN_ON, LAMP, context(house.store, "adult"))).ok
        assert house.state == ("connected", "") and house.clock.asked == []

    house.run(scene)


def test_the_running_core_connects_again_and_ends_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    service, store = Service(), Store(":memory:")
    monkeypatch.setattr(mcp, "RETRY_SECONDS", 0.01)
    monkeypatch.setattr(McpTools.__init__, "__defaults__", (service.session, asyncio.sleep))
    server = store.add_mcp_server("Home Assistant", URL, TOKEN)
    service.down[server.id] = ConnectionRefusedError("off")
    app = create_app(store=store)
    with local_client(app) as client:

        def state() -> str:
            return str(client.get("/api/control/integrations").json()[0]["status"]["state"])

        for _ in range(500):
            if len(service.opened) > 2:
                break
            state()
        assert len(service.opened) > 2 and state() == "error"
        service.down.clear()
        assert any(state() == "connected" for _ in range(500))
        service.down[server.id] = ConnectionRefusedError("off")
        client.post(f"/api/control/integrations/{server.id}/refresh")
        assert (
            client.request(
                "DELETE", f"/api/control/integrations/{server.id}", json={"shown": server.url}
            ).status_code
            == 204
        )
        after = len(service.opened)
        for _ in range(20):
            client.get("/health")
        assert len(service.opened) == after


@pytest.mark.parametrize("stop", ["begin_nothing", "stop_planned"])
def test_no_attempt_begins_once_pebbo_stops(monkeypatch: pytest.MonkeyPatch, stop: str) -> None:
    """Not from the signal on, and not while the server waits for open pages."""
    clock, service, store = Clock(), Service(), Store(":memory:")
    monkeypatch.setattr(McpTools.__init__, "__defaults__", (service.session, clock.sleep))
    server = store.add_mcp_server("Home Assistant", URL, TOKEN)
    service.down[server.id] = ConnectionRefusedError("off")
    app = create_app(store=store)
    with local_client(app) as client:
        assert client.portal is not None
        client.portal.call(settle)
        client.portal.call(clock.passes)
        assert len(service.opened) == 2 and clock.waiting == 1
        client.portal.call(getattr(app.state, stop))
        service.down.clear()
        client.portal.call(clock.passes)
        client.portal.call(settle)
        assert len(service.opened) == 2 and clock.waiting == 0


def test_a_stop_during_the_first_connection_of_a_start_begins_no_second(house: House) -> None:
    house.add("Werkstatt", "https://workshop.example.net/mcp")
    session = house.service.session

    @asynccontextmanager
    async def stopped_meanwhile(server: McpServer) -> AsyncIterator[Service]:
        house.registry.stopping = True
        async with session(server) as service:
            yield service

    house.tools._session = stopped_meanwhile

    async def scene() -> None:
        assert house.service.opened == [(house.server.id, URL)]

    house.run(scene)


def test_a_resolver_that_does_not_answer_holds_up_no_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody can interrupt the system's look-up, so nothing may wait for it: here it takes a minute."""
    store, asked, answers = Store(":memory:"), threading.Event(), threading.Event()
    server = store.add_mcp_server("Home Assistant", URL, TOKEN)

    def silent(*_asked: Any, **_named: Any) -> list[Any]:
        asked.set()
        answers.wait(60)
        return []

    async def scene() -> None:
        attempt = asyncio.create_task(McpTools(store, ToolRegistry()).refresh_server(server.id))
        while not asked.is_set():
            await asyncio.sleep(0.01)
        attempt.cancel()
        with pytest.raises(asyncio.CancelledError):
            await attempt

    monkeypatch.setattr(socket, "getaddrinfo", silent)
    began = time.monotonic()
    try:
        asyncio.run(scene())
        assert time.monotonic() - began < 20
    finally:
        answers.set()


def test_each_attempt_checks_the_certificate_before_the_token_goes(real_home: Home) -> None:
    """With the real client: away behind its proxy, then with a certificate for another name."""
    clock = Clock()
    tools = real_home.integrations = McpTools(real_home.store, real_home.registry, sleep=clock.sleep)

    async def until(done: Callable[[], bool]) -> None:
        async with asyncio.timeout(20):
            while not done():
                await asyncio.sleep(0.02)

    async def scene(server: McpServer) -> None:
        real_home.stand_in.status = 503
        tools.start()
        await until(lambda: len(clock.asked) == 1)
        assert real_home.state(server) == ("error", UNREACHABLE)
        real_home.stand_in.status = 0
        real_home.authority.certify(real_home.tls, "other.example.net")
        seen = len(real_home.stand_in.tokens)
        await clock.passes()
        await until(lambda: real_home.state(server) == ("error", UNTRUSTED))
        await settle()
        assert clock.waiting == 0 and len(real_home.stand_in.tokens) == seen
        real_home.authority.certify(real_home.tls, "127.0.0.1")
        assert (await tools.refresh_server(server.id)).state == "connected"
        tools.stop()
        await until(lambda: not tools._tasks)

    with running(real_home) as url:
        asyncio.run(scene(real_home.store.add_mcp_server("Home Assistant", url, TOKEN)))
