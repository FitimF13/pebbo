"""Tools from MCP servers, tested against a fake Home Assistant MCP server on 127.0.0.1."""

from __future__ import annotations

import asyncio
import json
import socket
import sqlite3
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from clients import change_entry, change_shown, local_client, remove_shown
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, ListToolsResult, TextContent, ToolAnnotations
from mcp.types import Tool as McpTool
from mcp_server import https_url, mcp_url
from ports import silent_port
from starlette.types import ASGIApp, Receive, Scope, Send
from test_approvals import give_phone, set_role

from pebbo import netguard
from pebbo.app import create_app
from pebbo.approvals.policy import PLAYER_PROBLEMS, away, definition
from pebbo.approvals.service import ASK_OWNER, ASK_YOURSELF, Approvals
from pebbo.approvals.storage import Policy
from pebbo.routines.engine import Firing, RoutineEngine
from pebbo.routines.model import normalise_action
from pebbo.routines.storage import Routine, routine_book
from pebbo.store import McpServer, Store
from pebbo.tools import builtin_tools
from pebbo.tools.mcp import (
    AWAY_RULE,
    BY_HAND,
    DONE,
    FAILED,
    LIVE_MAX_CHARS,
    NO_DEVICES,
    NOT_LOCAL,
    TOKEN_REFUSED,
    UNREACHABLE,
    McpTools,
    check_address,
    device_preview,
    is_home,
    live_devices,
    live_summary,
    open_session,
    set_home,
    spoken_result,
    tool_name,
)
from pebbo.tools.registry import (
    GUEST_UNKNOWN,
    NOT_WANTED,
    OWNER_ONLY,
    Consent,
    Preview,
    ToolContext,
    ToolRegistry,
)
from pebbo.voice.assistant import NO_DEVICES_RULE, context_message
from pebbo.voice.floor import Floor
from pebbo.voice.session import ConversationState

TOKEN = "synthetic-test-token"  # noqa: S105 (a fake token for the fake server)

LIVE = (
    "Live Context: An overview of the areas and the devices in this smart home:\n"
    "- names: Stehlampe\n"
    "  domain: light\n"
    "  state: 'on'\n"
    "  areas: Wohnzimmer\n"
    "  attributes:\n"
    "    brightness: '180'\n"
    "- names: Küche Lautsprecher\n"
    "  domain: media_player\n"
    "  state: playing\n"
    "  areas: Küche\n"
    "  attributes:\n"
    "    media_title: Testlied\n"
)


def fake_home_assistant() -> MCPServer:
    """Tools shaped like the ones Home Assistant's MCP server offers, on synthetic devices."""
    server = MCPServer("Fake Home Assistant")
    calls: list[tuple[str, dict[str, Any]]] = []

    @server.tool(name="HassTurnOn", description="Turns on/opens/presses a device or entity.")
    def turn_on(name: str, area: str = "") -> str:
        calls.append(("HassTurnOn", {"name": name, "area": area}))
        response = {
            "speech": {},
            "response_type": "action_done",
            "data": {"targets": [], "success": [{"name": name, "type": "entity"}], "failed": []},
        }
        return json.dumps(response)

    @server.tool(name="HassMediaPause", description="Pauses a media player.")
    def pause(name: str) -> str:
        return json.dumps(
            {"speech": {"plain": {"speech": "Musik pausiert."}}, "response_type": "action_done"}
        )

    @server.tool(name="Greeting", description="Says hello.", annotations=ToolAnnotations(read_only_hint=True))
    def greeting() -> str:
        return "Hallo aus dem Test."

    @server.tool(name="Broken", description="Always fails.")
    def broken() -> str:
        raise RuntimeError("synthetic failure")

    @server.tool(name="GetLiveContext", description="Current state of all devices.")
    def live() -> str:
        return json.dumps({"success": True, "result": LIVE})

    @server.tool(name="assist__GetDateTime", description="Current date and time.")
    def date_time() -> str:
        return json.dumps({"success": True, "result": {"date": "2026-01-01"}})

    server.calls = calls  # type: ignore[attr-defined]
    return server


class RequireToken:
    """Refuses requests without the fake token, as Home Assistant does."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            if headers.get(b"authorization") != f"Bearer {TOKEN}".encode():
                await send({"type": "http.response.start", "status": 401, "headers": []})
                await send({"type": "http.response.body", "body": b""})
                return
        await self._app(scope, receive, send)


@pytest.fixture(scope="module")
def server_url() -> Iterator[str]:
    mcp_server = fake_home_assistant()
    app = RequireToken(mcp_server.streamable_http_app(stateless_http=True, json_response=True))
    with https_url(app) as url:
        yield url


def test_a_failed_start_releases_the_listener(monkeypatch: pytest.MonkeyPatch) -> None:
    class Stalled:
        should_exit = False
        listener: socket.socket

        def run(self, sockets: list[socket.socket]) -> None:
            self.listener = sockets[0]

        @property
        def started(self) -> bool:
            raise TimeoutError

    server = Stalled()
    monkeypatch.setattr(uvicorn, "Server", lambda config: server)
    with pytest.raises(TimeoutError), mcp_url(RequireToken(fake_home_assistant().streamable_http_app())):
        pytest.fail("the server never started")
    assert server.should_exit and server.listener.fileno() == -1


@pytest.fixture
def store() -> Store:
    return Store(":memory:")


def context(store: Store, role: str | None) -> ToolContext:
    person = None
    if role is not None:
        person = store.add_person(f"Person {len(store.people())}", role)  # type: ignore[arg-type]
    return ToolContext(store, person, ConversationState(store, recognizer=None))


def test_tools_are_listed_with_prefixes_and_permissions(store: Store, server_url: str) -> None:
    registry = ToolRegistry()
    integrations = McpTools(store, registry)
    server = store.add_mcp_server("Home Assistant", server_url, TOKEN)

    status = asyncio.run(integrations.refresh_server(server.id))

    assert status.state == "connected", status.message
    assert sorted(status.tools) == [
        "home_assistant_Broken",
        "home_assistant_Greeting",
        "home_assistant_HassMediaPause",
        "home_assistant_HassTurnOn",
    ]
    assert status.live_context
    tool = registry.get("home_assistant_HassTurnOn")
    assert tool is not None
    assert tool.source == "mcp:Home Assistant" and tool.permission == "household"
    assert tool.description.startswith("Home Assistant: Turns on")
    assert tool.parameters["type"] == "object" and "name" in tool.parameters["properties"]
    # The live context is put into Pebbo's context instead of being an action.
    assert registry.get("home_assistant_GetLiveContext") is None
    assert registry.get("home_assistant_assist__GetDateTime") is None


@pytest.mark.parametrize("pair", [("Room.Light", "Room_Light"), ("a" * 64 + "b", "a" * 64 + "c")])
def test_ambiguous_names_are_skipped_and_other_tools_stay(store: Store, pair: tuple[str, str]) -> None:
    server = store.add_mcp_server("List", "http://127.0.0.1/mcp", "")
    names = [*pair, "Weather", "events"]

    class Session:
        async def list_tools(self, cursor: str | None = None) -> ListToolsResult:
            tools = [McpTool(name=name, input_schema={"type": "object"}) for name in names]
            return ListToolsResult(tools=tools)

    @asynccontextmanager
    async def session(_server: McpServer) -> AsyncIterator[Session]:
        yield Session()

    registry = builtin_tools()
    original = registry.get("list_events")
    assert original
    integrations = McpTools(store, registry, session)
    status = asyncio.run(integrations.refresh_server(server.id))
    assert registry.get("list_events") is original
    assert registry.get(tool_name("List", pair[0])) is None
    assert status.tools == ["list_Weather"] and registry.get("list_Weather")
    assert status.state == "connected" and "Namen" in status.message
    names[:] = [pair[0], "Weather"]
    status = asyncio.run(integrations.refresh_server(server.id))
    assert not status.message and registry.get(tool_name("List", pair[0]))


class Listing:
    def __init__(self) -> None:
        self.name = "Room.Light__Toggle"
        self.offline: int | None = None
        self.calls: list[str] = []

    @asynccontextmanager
    async def session(self, server: McpServer) -> AsyncIterator[Listing]:
        if server.id == self.offline:
            raise ConnectionRefusedError
        yield self

    async def list_tools(self, cursor: str | None = None) -> ListToolsResult:
        return ListToolsResult(
            tools=[McpTool(name=self.name, description="Light", input_schema={"type": "object"})]
        )

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        self.calls.append(name)
        return CallToolResult(content=[TextContent(type="text", text="OK")])


def test_an_offline_server_keeps_its_name_across_restart_until_removed(tmp_path: Path) -> None:
    path = tmp_path / "owners.sqlite3"
    listing = Listing()
    with closing(Store(path)) as store:
        first = store.add_mcp_server("My Home", "http://127.0.0.1/first", "")
        second = store.add_mcp_server("My.Home", "http://127.0.0.1/second", "")
        tools = McpTools(store, ToolRegistry(), listing.session)
        assert asyncio.run(tools.refresh_server(first.id)).tools == ["my_home_Room_Light__Toggle"]
    with closing(Store(path)) as store:
        registry = ToolRegistry()
        tools = McpTools(store, registry, listing.session)
        listing.offline = first.id
        asyncio.run(tools.refresh())
        assert registry.get("my_home_Room_Light__Toggle") is None and tools.status(second.id).message
        store.remove_mcp_server(first.id)
        tools.forget(first.id)
        assert asyncio.run(tools.refresh_server(second.id)).tools == ["my_home_Room_Light__Toggle"]


@pytest.mark.parametrize("kind", ["rule", "routine", "pending", "teaching"])
def test_a_different_original_name_cannot_inherit_authority(store: Store, kind: str) -> None:
    owner = store.add_person("Alex", "owner")
    listing = Listing()
    store.add_mcp_server("My Home", "http://127.0.0.1/first", "")
    registry = ToolRegistry()
    tools = McpTools(store, registry, listing.session)
    approvals = registry.guard = Approvals(store, registry, tools)
    asyncio.run(tools.refresh())
    name = "my_home_Room_Light__Toggle"
    engine = RoutineEngine(store, registry)
    action = {"type": "tool", "tool": name, "arguments": {}}
    if kind == "teaching":
        action = normalise_action(action, registry.preview)
        # Teaching may wait for device states between previewing and saving.
        listing.name = "Room_Light__Toggle"
        asyncio.run(tools.refresh())
    routine = engine.book.add(
        owner.id,
        "Light",
        "Light",
        {"type": "time", "at": "18:00"},
        [],
        [action],
        cooldown_minutes=1,
        daily_limit=5,
        status="active",
    )
    if kind == "rule":
        asyncio.run(approvals.set_rule(name, "", "allow"))
    elif kind == "pending":
        request = asyncio.run(registry.call(name, {}, ToolContext(store, owner, None)))
        assert request.outcome == "held"
    listing.name = "Room_Light__Toggle"
    asyncio.run(tools.refresh())
    assert registry.get(name)
    if kind == "rule":
        assert asyncio.run(registry.call(name, {}, ToolContext(store, owner, None))).outcome == "held"
    elif kind == "pending":
        decided = asyncio.run(
            approvals.decide(request.data["approval_id"], True, by=None, via="control centre")
        )
        assert decided.status == "invalid"
    else:
        asyncio.run(approvals.set_rule(name, "", "allow"))
        run = asyncio.run(engine.run(routine, Firing("Clock", by_clock=True)))
        assert run and run.result == "skipped"
    assert not listing.calls
    if kind == "routine":
        listing.name = "Room.Light__Toggle"
        asyncio.run(tools.refresh())
        asyncio.run(approvals.set_rule(name, "", "allow"))
        asyncio.run(engine.run(routine, Firing("Clock", by_clock=True)))
        assert listing.calls == [listing.name]


def older_routine(store: Store, name: str = "my_home_Room_Light__Toggle") -> Routine:
    owner = store.add_person("Alex", "owner")
    return routine_book(store).add(
        owner.id,
        "Light",
        "Light",
        {"type": "time", "at": "18:00"},
        [],
        [{"type": "tool", "tool": name, "arguments": {}}],
        cooldown_minutes=1,
        daily_limit=5,
        status="active",
    )


def test_an_older_routine_waits_for_its_first_listing_then_remembers_it(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite3"
    listing = Listing()
    with closing(Store(path)) as store:
        server = store.add_mcp_server("My Home", "http://127.0.0.1/first", "")
        original = older_routine(store)
        listing.offline = server.id
        registry = ToolRegistry()
        tools = McpTools(store, registry, listing.session)
        engine = RoutineEngine(store, registry)
        asyncio.run(tools.refresh())
        run = asyncio.run(engine.run(original, Firing("Clock", by_clock=True)))
        assert run and run.actions[0]["outcome"] == "unknown"
        offline = engine.book.routine(original.id)
        assert offline and replace(offline, last_run_at=None) == original
        listing.offline = None
        asyncio.run(tools.refresh())
        bound = engine.book.routine(original.id)
        assert bound and bound.actions[0].get("binding")
        assert replace(bound, actions=original.actions) == offline
        run = asyncio.run(engine.run(original, Firing("Clock", by_clock=True)))
        assert run and run.result == "done"
    for remote, expected in [("Room.Light__Toggle", "done"), ("Room_Light__Toggle", "skipped")]:
        with closing(Store(path)) as store:
            listing.name = remote
            registry = ToolRegistry()
            tools = McpTools(store, registry, listing.session)
            asyncio.run(tools.refresh())
            engine = RoutineEngine(store, registry)
            current = engine.book.routine(original.id)
            assert current and current.actions == bound.actions
            run = asyncio.run(engine.run(current, Firing("Clock", by_clock=True)))
            assert run and run.result == expected
    assert listing.calls == ["Room.Light__Toggle"] * 2


@pytest.mark.parametrize("conflict", ["disabled", "offline", "younger"])
def test_a_legacy_step_does_not_guess_its_server(store: Store, conflict: str) -> None:
    listing = Listing()
    if conflict != "younger":
        other = store.add_mcp_server(
            "My.Home",
            "http://127.0.0.1/other",
            "",
            enabled=conflict != "disabled",
        )
        listing.offline = other.id
        store.add_mcp_server("My Home", "http://127.0.0.1/main", "")
    old = older_routine(store)
    if conflict == "younger":
        # Independent of the resolution of the platform clock.
        with store._lock, store._db:
            store._db.execute("UPDATE routines SET created_at = created_at - 10")
        saved = routine_book(store).routine(old.id)
        assert saved
        old = saved
        store.add_mcp_server("My Home", "http://127.0.0.1/new", "")
    registry = ToolRegistry()
    tools = McpTools(store, registry, listing.session)
    asyncio.run(tools.refresh())
    engine = RoutineEngine(store, registry)
    run = asyncio.run(engine.run(old, Firing("Clock", by_clock=True)))
    assert run and run.result == "skipped" and not listing.calls
    assert ("neuer" if conflict == "younger" else "eindeutig") in run.conditions[-1]["text"]
    assert engine.book.routine(old.id) == old


@pytest.mark.parametrize(
    ("other", "main", "first", "unknown"),
    [
        ("Musik", "Musik Küche", True, False),
        ("Home", "Home 2", False, False),
        ("My", "My Home", True, True),
        ("My.Home", "My Home", True, False),
        ("My.Home", "My Home", False, False),
    ],
)
def test_old_steps_use_listed_names_and_the_longest_unknown_prefix(
    store: Store, other: str, main: str, first: bool, unknown: bool
) -> None:
    listing = Listing()
    server = store.add_mcp_server(main, "http://127.0.0.1/main", "")
    second = store.add_mcp_server(other, "http://127.0.0.1/other", "")
    name = tool_name(main, "Play")
    old = older_routine(store, name)
    registry = ToolRegistry()
    tools = McpTools(store, registry, listing.session)
    order = [(server.id, "Play"), (second.id, "Stop")]
    for number, remote in order if first else reversed(order):
        listing.name = remote
        listing.offline = second.id if unknown else None
        asyncio.run(tools.refresh_server(number))
    engine = RoutineEngine(store, registry)
    bound = engine.book.routine(old.id)
    assert bound and bound.actions[0].get("binding")
    listing.name = "Play"  # Both servers share one stand-in, and the call goes to the first.
    run = asyncio.run(engine.run(old, Firing("Clock", by_clock=True)))
    assert run and run.result == "done" and listing.calls == ["Play"]


@pytest.mark.parametrize("order", ["long-first", "short-first", "added"])
def test_initial_refresh_does_not_bind_before_all_servers_answer(store: Store, order: str) -> None:
    def add_short() -> None:
        store.add_mcp_server("Musik", "http://127.0.0.1/short", "")

    if order == "short-first":
        add_short()
    store.add_mcp_server("Musik Küche", "http://127.0.0.1/long", "")
    if order == "long-first":
        add_short()
    old = older_routine(store, "musik_kueche_play")
    listing = Listing()

    @asynccontextmanager
    async def session(server: McpServer) -> AsyncIterator[Listing]:
        if order == "added" and server.name == "Musik Küche":
            add_short()
        listing.name = "play" if server.name == "Musik Küche" else "kueche_play"
        yield listing

    registry = ToolRegistry()
    tools = McpTools(store, registry, session)
    asyncio.run(tools.refresh())
    assert routine_book(store).routine(old.id) == old
    if order == "added":
        short = store.mcp_servers()[-1]
        asyncio.run(tools.refresh_server(short.id))
    run = asyncio.run(RoutineEngine(store, registry).run(old, Firing("Clock", by_clock=True)))
    assert run and run.result == "skipped" and not listing.calls
    assert routine_book(store).routine(old.id) == old


@pytest.mark.parametrize("cancel", [False, True])
def test_only_a_finished_attempt_can_rule_out_an_unknown_shorter_prefix(store: Store, cancel: bool) -> None:
    long = store.add_mcp_server("Home 2", "http://127.0.0.1/long", "")
    short = store.add_mcp_server("Home", "http://127.0.0.1/short", "")
    old = older_routine(store, "home_2_Play")
    listing = Listing()
    listing.name = "Play"
    started = asyncio.Event()

    @asynccontextmanager
    async def session(server: McpServer) -> AsyncIterator[Listing]:
        if server.id == short.id:
            if cancel and not started.is_set():
                started.set()
                await asyncio.Event().wait()
            raise ConnectionRefusedError
        yield listing

    tools = McpTools(store, ToolRegistry(), session)

    async def check() -> None:
        await tools.refresh_server(long.id)
        assert routine_book(store).routine(old.id) == old
        if cancel:
            task = asyncio.create_task(tools.refresh_server(short.id))
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert routine_book(store).routine(old.id) == old
        assert (await tools.refresh_server(short.id)).state == "error"
        saved = routine_book(store).routine(old.id)
        assert saved and saved.actions[0].get("binding")

    asyncio.run(check())


def test_public_permission_closes_while_the_next_listing_waits(store: Store) -> None:
    host = "192.0.0.9"
    server = store.add_mcp_server("Radio", f"https://{host}/mcp", "", allow_public=True)
    started, finish = asyncio.Event(), asyncio.Event()

    @asynccontextmanager
    async def session(_server: McpServer) -> AsyncIterator[Listing]:
        started.set()
        await finish.wait()
        yield Listing()

    tools = McpTools(store, ToolRegistry(), session)

    async def check() -> None:
        first = asyncio.create_task(tools.refresh_server(server.id))
        await started.wait()
        assert host in netguard._allowed_hosts
        change_entry(store, server.id, allow_public=False)
        second = asyncio.create_task(tools.refresh_server(server.id))
        try:
            await asyncio.sleep(0)
            assert not second.done() and host not in netguard._allowed_hosts
        finally:
            finish.set()
            await asyncio.gather(first, second)

    asyncio.run(check())


def test_a_later_listing_can_disambiguate_the_shorter_prefix(store: Store) -> None:
    listing = Listing()
    home = store.add_mcp_server("Home", "http://127.0.0.1/main", "")
    studio = store.add_mcp_server("Home 2", "http://127.0.0.1/studio", "")
    old = older_routine(store, "home_2_Play")
    tools = McpTools(store, ToolRegistry(), listing.session)
    listing.name = "2_Play"
    asyncio.run(tools.refresh_server(home.id))
    assert routine_book(store).routine(old.id) == old
    listing.name = "Stop"
    asyncio.run(tools.refresh_server(studio.id))
    bound = routine_book(store).routine(old.id)
    assert bound and bound.actions[0].get("binding")


def test_an_unregistered_collision_counts_until_a_new_listing_rules_it_out(store: Store) -> None:
    class Other(Listing):
        async def list_tools(self, cursor: str | None = None) -> ListToolsResult:
            return ListToolsResult(
                tools=[McpTool(name=name, input_schema={"type": "object"}) for name in self.name.split()]
            )

    listing = Other()
    first = store.add_mcp_server("My Home", "http://127.0.0.1/main", "")
    second = store.add_mcp_server("My.Home", "http://127.0.0.1/other", "")
    old = older_routine(store, "my_home_Play")
    tools = McpTools(store, ToolRegistry(), listing.session)
    listing.name = "Play"
    asyncio.run(tools.refresh_server(first.id))
    listing.name = "Play Stop"
    status = asyncio.run(tools.refresh_server(second.id))
    assert status.message and status.tools == ["my_home_Stop"]
    assert routine_book(store).routine(old.id) == old
    listing.name = ""
    asyncio.run(tools.refresh_server(second.id))
    current = routine_book(store).routine(old.id)
    assert current and current.actions[0].get("binding")


@pytest.mark.parametrize("history", ["listing", "reservations", "earlier"])
def test_even_an_offline_server_has_a_known_list_after_restart(tmp_path: Path, history: str) -> None:
    path = tmp_path / "listed.sqlite3"
    listing = Listing()
    with closing(Store(path)) as store:
        store.add_mcp_server("My Home", "http://127.0.0.1/main", "")
        other = store.add_mcp_server("My.Home", "http://127.0.0.1/other", "")
        old = older_routine(store, "my_home_Play")
        listing.name = "Stop"
        asyncio.run(McpTools(store, ToolRegistry(), listing.session).refresh_server(other.id))
        with store._lock, store._db:
            if history == "earlier":
                store._db.execute("ALTER TABLE mcp_servers DROP COLUMN listed_tools")
            elif history == "reservations":
                store._db.execute("UPDATE mcp_servers SET listed_tools = NULL")
    with closing(Store(path)) as store:
        listing.offline = other.id
        listing.name = "Play"
        asyncio.run(McpTools(store, ToolRegistry(), listing.session).refresh())
        current = routine_book(store).routine(old.id)
        assert current and current.actions[0].get("binding")


def test_overlapping_refreshes_of_one_server_keep_its_tools(store: Store) -> None:
    class SlowListing(Listing):
        active = peak = 0

        async def list_tools(self, cursor: str | None = None) -> ListToolsResult:
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0)
            self.active -= 1
            return await super().list_tools(cursor)

    listing = SlowListing()
    server = store.add_mcp_server("Home", "http://127.0.0.1/main", "")
    registry = ToolRegistry()
    tools = McpTools(store, registry, listing.session)
    name = tool_name(server.name, listing.name)

    async def overlap() -> None:
        results = await asyncio.gather(tools.refresh_server(server.id), tools.refresh_server(server.id))
        assert all(result.tools == [name] and not result.message for result in results)
        assert listing.peak == 1
        assert tools.status(server.id).tools == [name] and registry.get(name)

    asyncio.run(overlap())
    asyncio.run(overlap())


def test_routine_identity_survives_an_edit_but_a_missing_name_is_unavailable(store: Store) -> None:
    listing = Listing()
    server = store.add_mcp_server("My Home", "http://127.0.0.1/first", "")
    registry = ToolRegistry()
    tools = McpTools(store, registry, listing.session)
    asyncio.run(tools.refresh())
    routine = older_routine(store)
    assert routine.actions[0].get("binding")
    engine = RoutineEngine(store, registry)
    change_entry(store, server.id, name="My.Home", token=TOKEN, permission="owner")
    asyncio.run(tools.refresh())
    run = asyncio.run(engine.run(routine, Firing("Clock", by_clock=True)))
    assert run and run.result == "done" and listing.calls == [listing.name]
    # Another address is another server: the step stays tied to the entry but waits for the owner.
    change_entry(store, server.id, url="http://127.0.0.1/moved")
    asyncio.run(tools.refresh())
    assert asyncio.run(engine.run(routine, Firing("Clock", by_clock=True))) is None
    waits = routine_book(store).routine(routine.id)
    assert waits and waits.waiting_for_owner and waits.actions == routine.actions
    assert listing.calls == [listing.name]
    owner = next(person for person in store.people() if person.role == "owner")
    approved = routine_book(store).activate(waits, owner.id)
    assert approved
    run = asyncio.run(engine.run(approved, Firing("Clock", by_clock=True)))
    assert run and run.result == "done" and listing.calls == [listing.name] * 2
    change_entry(store, server.id, name="Workshop")
    asyncio.run(tools.refresh())
    run = asyncio.run(engine.run(approved, Firing("Clock", by_clock=True)))
    assert run and run.actions[0]["outcome"] == "unknown"
    assert listing.calls == [listing.name] * 2


def previous_tool_rule(path: Path, policy: Policy = "allow") -> tuple[str, int]:
    """A tool, a pending call, an owner rule and a routine from before bindings."""
    with closing(Store(path)) as store:
        server = store.add_mcp_server("My Home", "http://127.0.0.1/main", "")
        registry = ToolRegistry()
        tools = McpTools(store, registry, Listing().session)
        approvals = registry.guard = Approvals(store, registry, tools)
        asyncio.run(tools.refresh())
        old = older_routine(store)
        action = dict(old.actions[0])
        action.pop("binding")
        name = action["tool"]
        info = tools.describe(name)
        assert info
        previous = json.dumps([server.id, server.name, server.url, server.permission, server.allow_public])
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(tools, "describe", lambda _: replace(info, config=previous))
            pending = asyncio.run(registry.call(name, {}, ToolContext(store, store.person(old.person_id))))
            assert pending.outcome == "held"
            rule = asyncio.run(approvals.set_rule(name, "", policy))
        with store._lock, store._db:
            store._db.execute("UPDATE routines SET actions = ?", (json.dumps([action]),))
            store._db.execute("DROP TABLE mcp_tool_names")
            store._db.execute("ALTER TABLE mcp_servers DROP COLUMN listed_tools")
            store._db.execute("ALTER TABLE approval_rules DROP COLUMN previous_definition")
        return rule.definition, int(pending.data["approval_id"])


def test_previous_allow_rule_and_routine_survive_but_the_pending_call_does_not(tmp_path: Path) -> None:
    path = tmp_path / "before.sqlite3"
    previous, pending = previous_tool_rule(path)
    listing = Listing()
    for opening in range(3):
        with closing(Store(path)) as store:
            registry = ToolRegistry()
            tools = McpTools(store, registry, listing.session)
            approvals = registry.guard = Approvals(store, registry, tools)
            if opening == 2:
                listing.name = "Room_Light__Toggle"
            asyncio.run(tools.refresh())
            waiting = approvals.book.approval(pending)
            assert waiting and (waiting.status, waiting.outcome) == ("invalid", "restart")
            [rule] = approvals.book.rules()
            [routine] = routine_book(store).routines()
            owner = store.person(routine.person_id)
            direct = asyncio.run(registry.call(rule.tool, {}, ToolContext(store, owner)))
            run = asyncio.run(RoutineEngine(store, registry).run(routine, Firing("Clock", by_clock=True)))
            if opening < 2:
                assert direct.ok and run and run.result == "done"
                tool = registry.get(rule.tool)
                assert tool and previous != rule.definition == definition(tool, tools.describe(rule.tool))
                migrated = rule.definition
            else:
                assert direct.outcome == "held" and run and run.result == "skipped"
                assert rule.definition == migrated
    assert listing.calls == ["Room.Light__Toggle"] * 4


@pytest.mark.parametrize("change", ["address", "ambiguous"])
def test_a_previous_rule_never_relaxes_a_different_or_ambiguous_tool(tmp_path: Path, change: str) -> None:
    path = tmp_path / "before.sqlite3"
    previous, _ = previous_tool_rule(path)
    with closing(Store(path)) as store:
        [server] = store.mcp_servers()
        if change == "address":
            change_entry(store, server.id, url="http://127.0.0.1/new")
        else:
            store.add_mcp_server("My.Home", "http://127.0.0.1/other", "")
        registry = ToolRegistry()
        listing = Listing()
        tools = McpTools(store, registry, listing.session)
        approvals = registry.guard = Approvals(store, registry, tools)
        asyncio.run(tools.refresh())
        [rule] = approvals.book.rules()
        assert rule.definition == previous
        assert (
            asyncio.run(registry.call(rule.tool, {}, ToolContext(store, store.people()[0]))).outcome == "held"
        )
        assert not listing.calls


@pytest.mark.parametrize("policy", ["confirm", "refuse"])
def test_stricter_rules_hold_before_and_after_the_last_listing(tmp_path: Path, policy: Policy) -> None:
    path = tmp_path / "before.sqlite3"
    previous, _ = previous_tool_rule(path, policy)
    with closing(Store(path)) as store:
        [first] = store.mcp_servers()
        other = store.add_mcp_server("Office", "http://127.0.0.1/other", "")
        registry = ToolRegistry()
        listing = Listing()
        tools = McpTools(store, registry, listing.session)
        approvals = registry.guard = Approvals(store, registry, tools)
        for server in (first, other):
            asyncio.run(tools.refresh_server(server.id))
            [rule] = approvals.book.rules()
            assert (rule.definition == previous, rule.policy) == (server is first, policy)
            result = asyncio.run(registry.call(rule.tool, {}, ToolContext(store, store.people()[0])))
            assert result.outcome == ("held" if policy == "confirm" else "refused")
        assert not listing.calls


def test_adults_can_still_confirm_a_tool_themselves_after_the_update(tmp_path: Path) -> None:
    path = tmp_path / "before.sqlite3"
    previous_tool_rule(path, "confirm")
    with closing(Store(path)) as store:
        registry = ToolRegistry()
        tools = McpTools(store, registry, Listing().session)
        approvals = registry.guard = Approvals(store, registry, tools)
        asyncio.run(tools.refresh())
        [rule] = approvals.book.rules()
        adult = store.add_person("Kim", "adult")
        give_phone(store, adult)  # Without one there is nothing to confirm on.
        waiting = asyncio.run(registry.call(rule.tool, {}, ToolContext(store, adult)))
        assert (waiting.say, waiting.outcome) == (ASK_YOURSELF, "held")


def test_a_locked_database_only_postpones_the_match(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "before.sqlite3"
    previous, _ = previous_tool_rule(path)
    with closing(Store(path)) as store:
        registry = ToolRegistry()
        tools = McpTools(store, registry, Listing().session)
        approvals = registry.guard = Approvals(store, registry, tools)
        [server] = store.mcp_servers()

        def locked(*_: object) -> None:
            raise sqlite3.OperationalError("database is locked")

        with monkeypatch.context() as patch:
            patch.setattr(type(approvals.book), "bind_previous_tools", locked)
            status = asyncio.run(tools.refresh_server(server.id))
        assert status.state == "connected" and approvals.book.rules()[0].definition == previous
        asyncio.run(tools.refresh_server(server.id))
        assert approvals.book.rules()[0].definition != previous


class House(Listing):
    async def list_tools(self, cursor: str | None = None) -> ListToolsResult:
        return ListToolsResult(
            tools=[
                McpTool(name=name, description="House", input_schema={"type": "object"})
                for name in ("GetLiveContext", "HassTurnOn")
            ]
        )

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        if name == "GetLiveContext":
            text = LIVE + "- names: Haustür\n  domain: lock\n  state: locked\n  areas: Flur\n"
            return CallToolResult(content=[TextContent(type="text", text=text)])
        return await super().call_tool(name, arguments)


@pytest.mark.parametrize("policy", ["allow", "confirm"])
@pytest.mark.parametrize("granted", [False, True])
def test_binding_preserves_exactly_the_previous_routine_approval(
    tmp_path: Path, granted: bool, policy: Policy
) -> None:
    path = tmp_path / "house.sqlite3"
    house = House()
    name, arguments = "house_HassTurnOn", {"name": "Haustür"}
    with closing(Store(path)) as store:
        owner = store.add_person("Alex", "owner")
        server = store.add_mcp_server("House", "http://127.0.0.1/house", "")
        set_home(store, server, True)
        registry = ToolRegistry()
        tools = McpTools(store, registry, house.session)
        approvals = registry.guard = Approvals(store, registry, tools)
        asyncio.run(tools.refresh())
        asyncio.run(tools.overview("mcp:House"))
        plan = registry.preview(name, arguments)
        assert plan.needs_owner and plan.text
        action = {"type": "tool", "tool": name, "arguments": arguments, "guarded": True, "spoken": plan.text}
        book = routine_book(store)
        routine = book.add(
            owner.id,
            "Door",
            "",
            {"type": "time", "at": "18:00"},
            [],
            [action],
            cooldown_minutes=1,
            daily_limit=5,
            needs_owner=True,
        )
        # Reproduce the previous release's config and stored action.
        info = tools.describe(name)
        assert info
        previous = json.dumps([server.id, server.name, server.url, server.permission, server.allow_public])
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(tools, "describe", lambda _: replace(info, config=previous))
            old_rule = asyncio.run(approvals.set_rule(name, "Haustür", policy))
            active = (
                asyncio.run(approvals.approve_routine(routine, lambda: owner))
                if granted
                else book.activate(routine)
            )
        assert active
        digests = approvals.book.granted(routine.id, owner.id)
        assert bool(digests) == granted
        with store._lock, store._db:
            store._db.execute("UPDATE routines SET actions = ?", (json.dumps([action]),))
            store._db.execute("DROP TABLE mcp_tool_names")
    for _ in range(2):
        with closing(Store(path)) as store:
            registry = ToolRegistry()
            tools = McpTools(store, registry, house.session)
            approvals = registry.guard = Approvals(store, registry, tools)
            engine = RoutineEngine(store, registry)
            # Opening the book invalidates old displays. A listing in this session must not.
            before = engine.book.routine(routine.id)
            assert before and before.uid == active.uid
            asyncio.run(tools.refresh())
            current = engine.book.routine(routine.id)
            assert current and current.actions[0].get("binding")
            assert current.needs_owner and current.approved_by == active.approved_by
            assert (
                current.version == before.version and approvals.book.granted(routine.id, owner.id) == digests
            )
            run = asyncio.run(engine.run(before, Firing("Clock", by_clock=True)))
            assert run and run.result == ("done" if granted else "skipped")
            [rule] = approvals.book.rules()
            assert rule.definition != old_rule.definition
    assert house.calls == (["HassTurnOn"] * 2 if granted else [])


def test_another_server_cannot_replace_a_registered_tool(store: Store, server_url: str) -> None:
    registry = ToolRegistry()
    integrations = McpTools(store, registry)
    first = store.add_mcp_server("My Home", server_url, TOKEN, permission="owner")
    second = store.add_mcp_server("My.Home", server_url, TOKEN)
    asyncio.run(integrations.refresh_server(first.id))
    original = registry.get("my_home_Greeting")
    assert original
    status = asyncio.run(integrations.refresh_server(second.id))
    assert status.message and not status.tools
    assert registry.get("my_home_Greeting") is original
    integrations.forget(second.id)
    assert registry.get("my_home_Greeting") is original


def test_calls_speak_short_german_results(store: Store, server_url: str) -> None:
    registry = ToolRegistry()
    integrations = McpTools(store, registry)
    server = store.add_mcp_server("Home Assistant", server_url, TOKEN)
    asyncio.run(integrations.refresh_server(server.id))
    member = context(store, "owner")

    async def call(tool: str, **arguments: Any) -> tuple[str, bool]:
        result = await registry.call(f"home_assistant_{tool}", arguments, member)
        return result.say, result.ok

    assert asyncio.run(call("HassTurnOn", name="Stehlampe")) == (DONE, True)
    assert asyncio.run(call("HassMediaPause", name="Küche")) == ("Musik pausiert.", True)
    assert asyncio.run(call("Greeting")) == ("Hallo aus dem Test.", True)
    assert asyncio.run(call("Broken")) == (FAILED, False)


def test_a_tool_runs_in_a_conversation_only_when_the_person_wants_it(store: Store, server_url: str) -> None:
    registry = ToolRegistry()
    integrations = McpTools(store, registry)
    server = store.add_mcp_server("Home Assistant", server_url, TOKEN)
    asyncio.run(integrations.refresh_server(server.id))
    member = context(store, "owner")
    plans: list[str] = []
    answer: Consent = "question"

    async def consent(plan: str) -> Consent:
        plans.append(plan)
        return answer

    async def call(tool: str, **arguments: Any) -> tuple[str, str]:
        await registry.context(member)  # The device list, as before every decision.
        result = await registry.call(f"home_assistant_{tool}", arguments, member)
        return result.say, result.outcome

    member.consent = consent
    assert asyncio.run(call("HassTurnOn", name="Stehlampe")) == ("", "unwanted")
    answer = "unclear"
    assert asyncio.run(call("HassMediaPause", name="Küche")) == (NOT_WANTED, "unwanted")
    # The person is asked about the call itself, not about the model's description of it.
    assert plans == [
        "Stehlampe einschalten",
        "das Werkzeug «Home Assistant: Pauses a media player.» benutzen, name: Küche",
    ]
    answer = "given"
    assert asyncio.run(call("HassTurnOn", name="Stehlampe"))[0] == DONE
    # A tool the server marks as read-only changes nothing, so it needs no second look.
    assert asyncio.run(call("Greeting"))[0] == "Hallo aus dem Test." and len(plans) == 3


@pytest.mark.parametrize("said", ["stop", "mhm"])
def test_speech_that_begins_while_connecting_is_heard_out_before_the_call(
    store: Store, server_url: str, said: str
) -> None:
    floor, member = Floor(), context(store, "owner")
    sent: list[str] = []
    speaking: list[asyncio.Task[None]] = []

    async def speak() -> None:
        await asyncio.sleep(0.05)
        assert not sent
        floor.speech_stopped()
        await asyncio.sleep(0.05)
        if said == "stop":
            member.talk.cut_off()
        floor.transcribed(last=True)

    @asynccontextmanager
    async def session(server: McpServer) -> AsyncIterator[Any]:
        async with open_session(server) as client:
            if member.consent is not None and not speaking:
                floor.speech_started()
                speaking.append(asyncio.create_task(speak()))
            send = client.call_tool

            async def call_tool(name: str, arguments: dict[str, Any]) -> CallToolResult:
                sent.append(name)
                return await send(name, arguments)

            client.call_tool = call_tool  # type: ignore[method-assign, assignment]
            yield client

    async def given(_plan: str) -> Consent:
        return "given"

    async def scene() -> str:
        registry = ToolRegistry()
        integrations = McpTools(store, registry, session)
        server = store.add_mcp_server("Home Assistant", server_url, TOKEN)
        await integrations.refresh_server(server.id)
        sent.clear()
        member.consent, member.floor, member.lost = given, floor, floor.lost
        return (await registry.call("home_assistant_HassTurnOn", {"name": "Stehlampe"}, member)).outcome

    outcome = asyncio.run(scene())
    assert speaking
    assert (outcome, sent.count("HassTurnOn")) == (("cut off", 0) if said == "stop" else ("done", 1))


@pytest.mark.parametrize("change", ["nothing", "role", "removed", "phone", "tool", "switched off"])
def test_what_changes_while_connecting_counts_before_the_call(
    store: Store, server_url: str, change: str
) -> None:
    member = context(store, "owner")
    assert member.person is not None
    person = member.person
    registry = ToolRegistry()
    sent: list[str] = []
    ready = False
    paired = ["the phone the sentence came from"]
    member.allowed = lambda: bool(paired)

    @asynccontextmanager
    async def session(server: McpServer) -> AsyncIterator[Any]:
        async with open_session(server) as client:
            if ready and change == "role":
                set_role(store, person, "adult")
            elif ready and change == "removed":
                store.remove_person(person.id)
            elif ready and change == "phone":
                paired.clear()
            elif ready and change == "tool":
                tool = registry.get(turn_on)
                assert tool is not None
                registry.register(replace(tool, description="Does something else."))
            elif ready and change == "switched off":
                registry.unregister_source("mcp:Home Assistant")
            send = client.call_tool

            async def call_tool(name: str, arguments: dict[str, Any]) -> CallToolResult:
                sent.append(name)
                return await send(name, arguments)

            client.call_tool = call_tool  # type: ignore[method-assign, assignment]
            yield client

    turn_on = "home_assistant_HassTurnOn"
    integrations = McpTools(store, registry, session)
    server = store.add_mcp_server("Home Assistant", server_url, TOKEN, permission="owner")
    asyncio.run(integrations.refresh_server(server.id))
    ready = True
    outcome = asyncio.run(registry.call(turn_on, {"name": "Stehlampe"}, member)).outcome
    expected = {"nothing": "done", "role": "denied", "removed": "denied", "phone": "revoked"}
    assert outcome == expected.get(change, "changed") and sent == (
        ["HassTurnOn"] if change == "nothing" else []
    )


def test_guests_and_non_owners_are_refused_by_the_registry(store: Store, server_url: str) -> None:
    registry = ToolRegistry()
    integrations = McpTools(store, registry)
    household = store.add_mcp_server("Home Assistant", server_url, TOKEN)
    private = store.add_mcp_server("Garage", server_url, TOKEN, "owner")
    asyncio.run(integrations.refresh_server(household.id))
    asyncio.run(integrations.refresh_server(private.id))

    guest = context(store, None)
    result = asyncio.run(registry.call("home_assistant_HassTurnOn", {"name": "Stehlampe"}, guest))
    assert result.say == GUEST_UNKNOWN and result.outcome == "denied"
    child = context(store, "child")
    assert asyncio.run(registry.call("garage_Greeting", {}, child)).say == OWNER_ONLY
    assert asyncio.run(registry.call("home_assistant_Greeting", {}, child)).ok
    # Device states of an owner-only server reach only the owner.
    assert len(asyncio.run(registry.context(child))) == 1
    assert len(asyncio.run(registry.context(context(store, "owner")))) == 2
    # Guests never get the device states, even from a server everyone may use.
    change_entry(store, household.id, permission="everyone")
    asyncio.run(integrations.refresh_server(household.id))
    assert asyncio.run(registry.context(guest)) == []


def test_device_states_go_into_the_context_of_household_members(store: Store, server_url: str) -> None:
    registry = ToolRegistry()
    integrations = McpTools(store, registry)
    server = store.add_mcp_server("Home Assistant", server_url, TOKEN)
    asyncio.run(integrations.refresh_server(server.id))
    member = context(store, "adult")

    texts = asyncio.run(registry.context(member))

    assert len(texts) == 1
    # Grouped by room, so the action agent passes the room as the area and the bare device name.
    assert "- Bereich Wohnzimmer:\n  - Stehlampe: an" in texts[0]
    assert "- Bereich Küche:\n  - Küche Lautsprecher: spielt, media_title Testlied" in texts[0]
    state = ConversationState(store, recognizer=None)
    state.person = member.person
    assert "  - Stehlampe: an" in context_message(state, extra=texts)
    # Pebbo says honestly that it cannot switch devices only when no integration lists any.
    assert NO_DEVICES_RULE not in context_message(state, extra=texts)
    assert NO_DEVICES_RULE in context_message(state)
    state.person = None
    assert "Stehlampe" not in context_message(state, extra=texts)


def test_a_dead_or_refusing_server_never_raises(store: Store, server_url: str) -> None:
    registry = ToolRegistry()
    integrations = McpTools(store, registry)
    dead = store.add_mcp_server("Tot", f"http://127.0.0.1:{silent_port()}/mcp", "")
    wrong = store.add_mcp_server("Falsch", server_url, "wrong-token")

    assert asyncio.run(integrations.refresh_server(dead.id)).message == f"{UNREACHABLE} {BY_HAND}"
    assert asyncio.run(integrations.refresh_server(wrong.id)).message == TOKEN_REFUSED
    assert registry.tools() == []
    asyncio.run(integrations.refresh())

    # A server that goes away after listing answers with a short sentence that names it.
    good = store.add_mcp_server("Home Assistant", server_url, TOKEN)
    asyncio.run(integrations.refresh_server(good.id))
    change_entry(store, good.id, url=f"https://127.0.0.1:{silent_port()}/mcp")
    result = asyncio.run(registry.call("home_assistant_Greeting", {}, context(store, "owner")))
    assert (result.say, result.ok) == (away("Home Assistant", nothing_done=True), False)


def test_the_model_hears_in_its_language_that_a_server_is_away(store: Store) -> None:
    registry = ToolRegistry()
    server = store.add_mcp_server("Home Assistant", f"http://127.0.0.1:{silent_port()}/mcp", "")
    asyncio.run(McpTools(store, registry).refresh_server(server.id))

    owner = context(store, "owner")

    store.language = "en"
    (english,) = asyncio.run(registry.context(owner))
    assert english == f"{away('Home Assistant', 'en')} {AWAY_RULE.en}"

    store.language = "de"
    (german,) = asyncio.run(registry.context(owner))
    assert german == f"{away('Home Assistant')} {AWAY_RULE}"


def test_approvals_judge_calls_by_a_current_device_overview(store: Store, server_url: str) -> None:
    down: list[bool] = []

    @asynccontextmanager
    async def session(server: McpServer) -> AsyncIterator[Any]:
        if down:
            raise ConnectionRefusedError("The fake server is switched off.")
        async with open_session(server) as client:
            yield client

    registry = ToolRegistry()
    integrations = McpTools(store, registry, session)
    approvals = registry.guard = Approvals(store, registry, integrations)
    server = store.add_mcp_server("Home Assistant", server_url, TOKEN)
    asyncio.run(integrations.refresh_server(server.id))
    owner, member = context(store, "owner"), context(store, "adult")
    source, turn_on, lamp = "mcp:Home Assistant", "home_assistant_HassTurnOn", {"name": "Stehlampe"}

    # Home Assistant's tool names, its name and a device list earn a server nothing. Until the
    # owner says that this is the home's Home Assistant, each of its calls waits.
    info = integrations.describe(turn_on)
    assert info is not None and (info.intent, info.judged) == ("hassturnon", False)
    assert asyncio.run(integrations.overview(source)) is None
    waiting = asyncio.run(registry.call(turn_on, lamp, member))
    assert (waiting.say, waiting.outcome) == (ASK_OWNER, "held")
    assert approvals.visible(None)[0].reason == "unknown source"

    set_home(store, server, True)
    info = integrations.describe(turn_on)
    assert info is not None and info.judged and is_home(store, server)
    assert server_url in info.config and TOKEN not in info.config
    assert integrations.describe("remember") is None
    devices = asyncio.run(integrations.overview(source))
    assert devices is not None and [device["names"] for device in devices] == [
        "Stehlampe",
        "Küche Lautsprecher",
    ]
    assert asyncio.run(integrations.overview("mcp:999")) is None

    # A lamp of the overview is switched at once. A device that is not in it is not passed on.
    assert asyncio.run(registry.call(turn_on, lamp, member)).ok
    missing = asyncio.run(registry.call(turn_on, {"name": "Kellerlicht"}, member))
    assert (missing.say, missing.outcome) == (PLAYER_PROBLEMS["unknown target"], "refused")
    # A tool Pebbo does not know is held, whatever its server says about it.
    for name in ("home_assistant_Greeting", "home_assistant_Broken"):
        assert asyncio.run(registry.call(name, {}, member)).outcome == "held"

    # The server stops answering. What it listed before is no ground for an approval any more,
    # so even the lamp now waits for the owner.
    down.append(True)
    assert asyncio.run(integrations.overview(source, fresh=True)) is None
    assert asyncio.run(integrations.overview(source)) is None
    waiting = asyncio.run(registry.call(turn_on, {**lamp, "area": "Wohnzimmer"}, member))
    assert (waiting.say, waiting.outcome) == (f"{away(server.name)} {ASK_OWNER}", "held")
    last = approvals.visible(None)[0]
    assert (last.reason, last.targets) == ("no overview", [])
    assert owner.person is not None
    assert asyncio.run(approvals.decide(last.id, True, by=None, via="control centre")).status == "failed"

    # The owner's word is for this entry at this address. At another address it is not given,
    # and the settings of the server belong to what an approval is bound to.
    down.clear()
    change_entry(store, server.id, url=server_url.replace("127.0.0.1", "localhost"))
    moved = store.mcp_server(server.id)
    changed = integrations.describe(turn_on)
    assert moved is not None and not is_home(store, moved)
    assert changed is not None and not changed.judged and changed.config != info.config


def test_no_rule_opens_a_door_at_a_home_assistant_that_lists_no_devices(
    store: Store, server_url: str
) -> None:
    class WithoutDevices:
        """The fake server's session without the tool that lists the devices."""

        def __init__(self, client: Any) -> None:
            self.client = client

        async def list_tools(self, cursor: str | None = None) -> Any:
            page = await self.client.list_tools(cursor=cursor)
            page.tools = [tool for tool in page.tools if tool.name != "GetLiveContext"]
            return page

        async def call_tool(self, *arguments: Any, **options: Any) -> Any:
            return await self.client.call_tool(*arguments, **options)

    @asynccontextmanager
    async def session(server: McpServer) -> AsyncIterator[Any]:
        async with open_session(server) as client:
            yield WithoutDevices(client)

    registry = ToolRegistry()
    integrations = McpTools(store, registry, session)
    approvals = registry.guard = Approvals(store, registry, integrations)
    server = store.add_mcp_server("Home Assistant", server_url, TOKEN)
    asyncio.run(integrations.refresh_server(server.id))
    owner, member = context(store, "owner"), context(store, "adult")
    turn_on, greeting = "home_assistant_HassTurnOn", "home_assistant_Greeting"

    # First as an integration the owner has not named yet, then as the home's Home Assistant.
    for named in (False, True):
        set_home(store, server, named)
        for tool in (turn_on, greeting):
            asyncio.run(approvals.set_rule(tool, "", "allow"))
        for who in (owner, member):
            result = asyncio.run(registry.call(turn_on, {"name": "Haustür"}, who))
            assert result.outcome == "held"
            asyncio.run(approvals.decide(result.data["approval_id"], False, by=None, via="control centre"))
        # A tool that is no device action stays the owner's to allow.
        assert asyncio.run(registry.call(greeting, {}, member)).ok


@asynccontextmanager
async def no_network(server: McpServer) -> AsyncIterator[Any]:
    """Checks the address like a real session, then fails without opening any connection.

    The guards do not see asyncio connections on Windows, so tests with public addresses must
    never reach a real session.
    """
    await check_address(server)
    raise ConnectionRefusedError("No network in tests.")
    yield  # pragma: no cover


def test_public_addresses_need_the_owners_permission(store: Store) -> None:
    registry = ToolRegistry()
    integrations = McpTools(store, registry, session=no_network)
    server = store.add_mcp_server("Cloud", "https://8.8.8.8/api/mcp", TOKEN)

    status = asyncio.run(integrations.refresh_server(server.id))
    assert status.state == "error" and status.message == NOT_LOCAL
    assert integrations.public_hosts() == set()

    change_entry(store, server.id, allow_public=True)
    try:
        status = asyncio.run(integrations.refresh_server(server.id))
        assert status.state == "error" and status.message == UNREACHABLE
        assert integrations.public_hosts() == {"8.8.8.8"}
        assert netguard._host_allowed("8.8.8.8")
        change_entry(store, server.id, enabled=False)
        assert asyncio.run(integrations.refresh_server(server.id)).state == "disabled"
        assert integrations.public_hosts() == set()
        assert not netguard._host_allowed("8.8.8.8")
    finally:
        netguard.revoke(["8.8.8.8"])


@pytest.mark.parametrize("removed", [False, True])
def test_cached_overview_outside_the_event_loop(store: Store, server_url: str, removed: bool) -> None:
    registry = ToolRegistry()
    integrations = McpTools(store, registry)
    server = store.add_mcp_server("Home Assistant", server_url, TOKEN)
    asyncio.run(integrations.refresh_server(server.id))
    tool = "home_assistant_HassTurnOn"
    assert registry.get(tool)
    if removed:
        integrations.forget(server.id)
    assert integrations.cached_overview(tool) is None


def test_disabling_and_removing_a_server_removes_its_tools(store: Store, server_url: str) -> None:
    registry = ToolRegistry()
    integrations = McpTools(store, registry)
    server = store.add_mcp_server("Home Assistant", server_url, TOKEN)
    asyncio.run(integrations.refresh_server(server.id))
    assert registry.tools()

    change_entry(store, server.id, enabled=False)
    assert asyncio.run(integrations.refresh_server(server.id)).state == "disabled"
    assert registry.tools() == []
    change_entry(store, server.id, enabled=True)
    asyncio.run(integrations.refresh_server(server.id))
    store.remove_mcp_server(server.id)
    integrations.forget(server.id)
    assert registry.tools() == []


def test_control_api_never_returns_the_token(store: Store, server_url: str) -> None:
    client = local_client(create_app(store=store))

    created = client.post(
        "/api/control/integrations",
        json={"name": "Home Assistant", "url": server_url, "token": TOKEN},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["has_token"] and body["permission"] == "household" and body["enabled"]
    assert body["status"]["state"] == "connected"
    assert "home_assistant_HassTurnOn" in body["status"]["tools"]
    assert (
        client.post(
            "/api/control/integrations", json={"name": "home assistant", "url": server_url}
        ).status_code
        == 400
    )
    assert client.post("/api/control/integrations", json={"name": "X", "url": "ftp://x"}).status_code == 422

    server_id = body["id"]
    patched = change_shown(client, f"/api/control/integrations/{server_id}", {"permission": "owner"})
    assert patched.json()["permission"] == "owner" and patched.json()["has_token"]
    listed = client.get("/api/control/integrations")
    assert TOKEN not in listed.text and TOKEN not in created.text and TOKEN not in patched.text
    assert client.post(f"/api/control/integrations/{server_id}/refresh").json()["status"]["state"] == (
        "connected"
    )
    cleared = change_shown(client, f"/api/control/integrations/{server_id}", {"token": ""}).json()
    assert not cleared["has_token"] and cleared["status"]["message"] == TOKEN_REFUSED
    assert remove_shown(client, f"/api/control/integrations/{server_id}").status_code == 204
    assert client.get("/api/control/integrations").json() == []
    assert remove_shown(client, f"/api/control/integrations/{server_id}").status_code == 404


def test_only_the_owners_word_makes_a_server_the_homes_home_assistant(store: Store, server_url: str) -> None:
    client = local_client(create_app(store=store))
    route = "/api/control/integrations"

    plain = client.post(route, json={"name": "Home Assistant", "url": server_url, "token": TOKEN}).json()
    assert plain["status"]["state"] == "connected" and not plain["home_assistant"]
    path = f"{route}/{plain['id']}"
    assert change_shown(client, path, {"home_assistant": True}).json()["home_assistant"]
    # Other changes leave the owner's word alone, a new address does not inherit it.
    assert change_shown(client, path, {"permission": "owner"}).json()["home_assistant"]
    other = {"url": server_url.replace("/mcp", "/other"), "token": TOKEN}
    assert not change_shown(client, path, other).json()["home_assistant"]
    back = {"url": server_url, "token": TOKEN, "home_assistant": True}
    assert change_shown(client, path, back).json()["home_assistant"]
    assert not change_shown(client, path, {"home_assistant": False}).json()["home_assistant"]

    # A removed entry leaves no word behind for one that gets its number later.
    change_shown(client, path, {"home_assistant": True})
    assert remove_shown(client, path).status_code == 204
    again = client.post(route, json={"name": "Haus", "url": server_url, "token": TOKEN}).json()
    assert not again["home_assistant"]
    assert remove_shown(client, f"{route}/{again['id']}").status_code == 204
    named = client.post(
        route, json={"name": "Haus", "url": server_url, "token": TOKEN, "home_assistant": True}
    ).json()
    assert named["home_assistant"] and named["status"]["state"] == "connected"


def test_tool_names_are_valid_and_unique_per_server() -> None:
    assert tool_name("Home Assistant", "HassTurnOn") == "home_assistant_HassTurnOn"
    assert tool_name("Küche & Bad", "Turn on.") == "kueche_bad_Turn_on_"
    assert len(tool_name("x" * 50, "y" * 50)) <= 64


def test_results_without_text_or_with_long_text() -> None:
    long_text = CallToolResult(content=[TextContent(type="text", text="Wort " * 100)])
    query = CallToolResult(content=[TextContent(type="text", text='{"response_type": "query_answer"}')])
    failed = CallToolResult(content=[TextContent(type="text", text='{"response_type": "error"}')])
    assert spoken_result(long_text).say == DONE
    assert spoken_result(query).say == "" and spoken_result(query).ok
    assert spoken_result(failed).say == FAILED
    assert spoken_result(CallToolResult(content=[], is_error=True)).say == FAILED


def test_live_summary_is_capped() -> None:
    many = "Live Context:\n" + "".join(f"- names: Lampe {i}\n  state: 'off'\n" for i in range(200))
    summary = live_summary("Home Assistant", many)
    assert len(summary) <= LIVE_MAX_CHARS
    assert summary.endswith("- …") and "- Lampe 0: aus" in summary


def test_live_summary_groups_devices_by_room() -> None:
    raw = (
        "Live Context:\n- names: Flurlicht\n  state: 'on'\n"
        "- names: Deckenlicht\n  state: 'off'\n  areas: Wohnzimmer\n"
        "- names: Herd\n  state: 'off'\n  areas: Küche\n"
        "- names: Stehlampe\n  state: 'on'\n  areas: Wohnzimmer\n"
    )
    assert live_summary("HA", raw).splitlines()[1:] == [
        "- Flurlicht: an",
        "- Bereich Wohnzimmer:",
        "  - Deckenlicht: aus",
        "  - Stehlampe: an",
        "- Bereich Küche:",
        "  - Herd: aus",
    ]


HOME = (
    "Live Context:\n"
    "- names: Stehlampe, Leselampe\n  domain: light\n  state: 'on'\n  areas: Wohnzimmer\n"
    "- names: Haustür\n  domain: lock\n  state: locked\n  areas: Flur\n"
    "- names: Flurlicht\n  domain: light\n  state: 'off'\n  areas: Flur\n"
    "- names: Storen\n  domain: cover\n  state: open\n  areas: Wohnzimmer\n"
    "  attributes:\n    device_class: shutter\n"
    "- names: Garagentor\n  domain: cover\n  state: closed\n  areas: Garage\n"
    "  attributes:\n    device_class: garage\n"
)


@pytest.mark.parametrize(
    ("intent", "arguments", "expected"),
    [
        ("hassturnon", {"name": "Leselampe"}, Preview("Leselampe einschalten")),
        (
            "hassturnoff",
            {"area": "wohnzimmer", "domain": ["light"]},
            Preview("alle Lichter im Bereich wohnzimmer ausschalten"),
        ),
        (
            "hasslightset",
            {"name": "Stehlampe", "brightness": 0},
            Preview("Stehlampe einstellen (brightness: 0)"),
        ),
        # Turning a lock "off" opens it. The person hears that, and the owner has to agree.
        ("hassturnoff", {"name": "Haustür"}, Preview("Haustür aufschliessen", needs_owner=True)),
        ("hassturnon", {"name": "Garagentor"}, Preview("Garagentor öffnen", needs_owner=True)),
        ("hassturnoff", {"name": "Storen"}, Preview("Storen schliessen")),
        # Switching a room off unlocks its door, and the person hears exactly that.
        (
            "hassturnoff",
            {"area": "Flur"},
            Preview("alles im Bereich Flur ausschalten (auch Haustür aufschliessen)", needs_owner=True),
        ),
        (
            "hassturnon",
            {"area": "Flur"},
            Preview("alles im Bereich Flur einschalten (auch Haustür abschliessen)", needs_owner=True),
        ),
        # Each protected device has its own effect. The storen are not among them.
        (
            "hassturnoff",
            {"domain": ["lock", "cover"]},
            Preview(
                "alle Schlösser und alle Storen und Tore ausschalten "
                "(auch Haustür aufschliessen und Garagentor schliessen)",
                needs_owner=True,
            ),
        ),
        (
            "hassturnoff",
            {"domain": "lock"},
            Preview("alle Schlösser aufschliessen (Haustür aufschliessen)", needs_owner=True),
        ),
        # Setting the brightness of a room does nothing to its lock.
        (
            "hasslightset",
            {"area": "Flur", "brightness": 10},
            Preview("alles im Bereich Flur einstellen (brightness: 10)"),
        ),
        (
            "hassturnon",
            {"name": "Dachlicht"},
            Preview(problem="Das Gerät «Dachlicht» finde ich im Haus nicht."),
        ),
        (
            "hassturnon",
            {"name": "Stehlampe", "area": "Küche"},
            Preview(problem="Das Gerät «Stehlampe» finde ich im Bereich «Küche» nicht."),
        ),
        ("hassturnon", {"domain": "fan"}, Preview(problem="Ein passendes Gerät finde ich im Haus nicht.")),
        ("hassmediapause", {"name": "Küche"}, Preview()),
    ],
)
def test_previews_say_what_a_device_call_does(
    intent: str, arguments: dict[str, Any], expected: Preview
) -> None:
    raw = json.dumps({"success": True, "result": HOME})
    assert device_preview(intent, arguments, live_devices(raw)) == expected


def test_a_name_that_several_devices_share_hides_no_lock() -> None:
    devices = [{"names": "Eingang", "domain": domain} for domain in ("light", "lock")]
    assert device_preview("hassturnoff", {"name": "Eingang"}, devices) == Preview(
        "Eingang ausschalten (auch Eingang aufschliessen)", needs_owner=True
    )


def test_without_a_device_list_nobody_can_say_what_a_call_does() -> None:
    assert device_preview("hassturnoff", {"name": "Haustür"}, []) == Preview(
        "Haustür ausschalten", NO_DEVICES, needs_owner=True
    )
