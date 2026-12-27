"""Where a request may come from: the real address, the Host, the Origin and WebSockets."""

import asyncio
import signal
import socket
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
import uvicorn
from clients import LOCAL_ADDRESS, local_client
from fastapi import BackgroundTasks, FastAPI, WebSocket
from fastapi.testclient import TestClient
from sse_starlette.sse import AppStatus
from starlette.types import Receive, Scope, Send
from starlette.websockets import WebSocketDisconnect

from pebbo.access import RELAY_HEADERS, SERVER_OPTIONS, allowed
from pebbo.app import create_app
from pebbo.delivery import delivery_for
from pebbo.serving import Server
from pebbo.store import Store
from pebbo.tools.registry import Guard, Tool, ToolContext, ToolRegistry, ToolResult
from pebbo.voice.session import ConversationState

HOST = "127.0.0.1:8100"
PAGE = f"http://{HOST}"
# The test client opens WebSockets under its own host name unless the address is complete.
LIVE = f"ws://{HOST}/api/live"
PHONE = ("192.168.1.40", 50000)
# A public address, standing in for the internet. Nothing connects to it.
PUBLIC = ("8.8.8.8", 50000)


def scope(
    path: str = "/api/control/people", client: Any = LOCAL_ADDRESS, kind: str = "http", **headers: str | None
) -> dict[str, Any]:
    """A request to the control centre from this computer, unless told otherwise."""
    named = {"host": HOST, **headers}
    raw = [
        (key.replace("_", "-").encode(), value.encode()) for key, value in named.items() if value is not None
    ]
    return {"type": kind, "method": "GET", "client": client, "path": path, "headers": raw}


def twice(name: bytes, first: str, second: str) -> dict[str, Any]:
    request = scope()
    request["headers"] = [*request["headers"], (name, first.encode()), (name, second.encode())]
    return request


def test_a_request_without_a_network_address_is_refused() -> None:
    for client in (None, (), ("testclient", 50000), ("", 0), ("localhost", 50000)):
        assert not allowed(scope(client=client))
        assert not allowed(scope("/health", client=client))
        assert not allowed(scope("/api/app/me", client=client))
        assert not allowed(scope("/xiaozhi/v1/", client=client, kind="websocket"))

    in_process = TestClient(create_app())
    assert in_process.get("/health").status_code == 403


def test_the_host_must_name_this_computer() -> None:
    for host in (
        "127.0.0.1:8100",
        "localhost:8100",
        "LOCALHOST:8100",
        "[::1]:8100",
        "localhost",
        "127.0.0.1",
    ):
        assert allowed(scope(host=host)), host
    for other in (
        None,
        "",
        "pebbo.example:8100",
        "192.168.1.10:8100",
        "127.0.0.1.pebbo.example",
        "localhost.pebbo.example:8100",
        "localhost:8100@pebbo.example",
        "pebbo.example@localhost:8100",
        "localhost:8100/pebbo.example",
        "127.0.0.1:8100:1",
        "localhost:port",
        "::1",
    ):
        assert not allowed(scope(host=other)), other
    # Two Host headers do not say which one the browser meant.
    assert not allowed(twice(b"host", HOST, HOST))


def test_an_origin_must_be_the_page_itself() -> None:
    assert allowed(scope(origin=PAGE))
    assert allowed(scope(origin=f"https://{HOST}"))
    # The development server passes on the Host of its own page (apps/web/vite.config.ts).
    assert allowed(scope(host="localhost:5173", origin="http://localhost:5173"))
    assert allowed({**scope(host="localhost:5173", origin="http://localhost:5173"), "method": "POST"})
    # A proxy that replaces the Host with the core's leaves an Origin that no longer matches.
    assert not allowed(scope(host=HOST, origin="http://localhost:5173"))
    for origin in (
        "https://pebbo.example",
        "http://127.0.0.1:5173",  # another program's page on this computer
        "http://localhost:8100",  # another name than the page was opened under
        f"{PAGE}.pebbo.example",
        f"http://pebbo.example@{HOST}",
        f"ftp://{HOST}",
        f"{PAGE}/",
        "null",
        "",
    ):
        assert not allowed(scope(origin=origin)), origin
    assert not allowed(twice(b"origin", PAGE, PAGE))


def test_another_site_may_open_a_page_but_not_fetch_from_it() -> None:
    def fetch(site: str, mode: str, dest: str, method: str = "GET") -> dict[str, Any]:
        request = scope("/", sec_fetch_site=site, sec_fetch_mode=mode, sec_fetch_dest=dest)
        return {**request, "method": method}

    assert allowed(fetch("same-origin", "cors", "empty", "POST"))
    assert allowed(fetch("none", "navigate", "document"))
    assert allowed(fetch("cross-site", "navigate", "document"))
    assert allowed(fetch("same-site", "navigate", "document"))
    assert not allowed(fetch("cross-site", "navigate", "document", "POST"))
    assert not allowed(fetch("cross-site", "navigate", "iframe"))
    assert not allowed(fetch("cross-site", "no-cors", "image"))
    assert not allowed(fetch("cross-site", "no-cors", "script"))
    assert not allowed(fetch("same-site", "cors", "empty"))
    assert not allowed(fetch("unknown", "cors", "empty"))


def test_a_request_passed_on_by_a_proxy_is_refused() -> None:
    for name in RELAY_HEADERS:
        relayed = {name.decode(): "127.0.0.1"}
        assert not allowed(scope(**relayed)), name
        assert not allowed(scope("/api/app/me", **relayed)), name
        assert not allowed(scope("/api/app/me", client=PHONE, host="192.168.1.10:8100", **relayed)), name
        assert not allowed(scope("/xiaozhi/ota/", client=PHONE, host="192.168.1.10:8100", **relayed)), name
        assert not allowed(scope("/api/peer/v2/handoff", client=("10.0.0.5", 50000), **relayed)), name


def test_websockets_follow_the_same_rules() -> None:
    def socket(path: str = "/api/live", **details: Any) -> dict[str, Any]:
        return scope(path, kind="websocket", **details)

    assert allowed(socket())
    assert allowed(socket(origin=PAGE))
    assert not allowed(socket(origin="https://pebbo.example"))
    assert not allowed(socket(origin="http://127.0.0.1:5173"))
    assert not allowed(socket(host="pebbo.example:8100"))
    assert not allowed(socket(client=PHONE))
    assert not allowed(socket(client=PUBLIC))
    # A body connects from the home network with its token, and never as a browser page.
    assert allowed(socket("/xiaozhi/v1/", client=PHONE, host="192.168.1.10:8100"))
    assert not allowed(socket("/xiaozhi/v1/", client=PHONE, host="192.168.1.10:8100", origin=PAGE))
    assert not allowed(socket("/xiaozhi/v1/", client=PUBLIC, host="192.168.1.10:8100"))


def test_the_rules_hold_for_real_requests_and_websockets() -> None:
    app = create_app(store=Store(":memory:"))

    @app.websocket("/api/live")
    async def live(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text("connected")
        await websocket.close()

    local = local_client(app)
    assert local.get("/health").status_code == 200
    assert local.get("/api/control/people", headers={"origin": PAGE}).status_code == 200
    assert (
        TestClient(app, base_url="http://[::1]:8100", client=("::1", 50000)).get("/health").status_code == 200
    )
    with local.websocket_connect(LIVE, headers={"origin": PAGE}) as websocket:
        assert websocket.receive_text() == "connected"

    for headers in (
        {"host": "pebbo.example:8100"},
        {"origin": "https://pebbo.example"},
        {"origin": "http://127.0.0.1:5173"},
        {"x-forwarded-for": "127.0.0.1"},
        {"sec-fetch-site": "cross-site", "sec-fetch-mode": "no-cors", "sec-fetch-dest": "image"},
    ):
        assert local.get("/api/control/people", headers=headers).status_code == 403, headers
        assert local.post("/api/control/people", json={}, headers=headers).status_code == 403, headers
        with (
            pytest.raises(WebSocketDisconnect) as refused,
            local.websocket_connect(LIVE, headers=headers),
        ):
            pass
        assert refused.value.code == 4403

    # On the home network only bodies and phones get through, and only to their own paths.
    home = TestClient(app, base_url="http://192.168.1.10:8100", client=PHONE)
    assert home.get("/health").status_code == 403
    assert home.get("/api/control/people").status_code == 403
    assert home.post("/xiaozhi/ota/", json={}).status_code == 400  # Reached the route, which asks who it is.
    assert home.get("/api/app/me").status_code == 401
    with pytest.raises(WebSocketDisconnect), home.websocket_connect("ws://192.168.1.10:8100/api/live"):
        pass
    internet = TestClient(app, base_url="http://192.168.1.10:8100", client=PUBLIC)
    assert internet.post("/xiaozhi/ota/", json={}).status_code == 403
    assert internet.get("/api/app/me").status_code == 403


def test_answers_cannot_be_framed_or_loaded_by_other_sites() -> None:
    local = local_client(create_app())
    for response in (local.get("/health"), local.get("/health", headers={"origin": "https://pebbo.example"})):
        assert response.headers["x-frame-options"] == "SAMEORIGIN"
        assert response.headers["content-security-policy"] == "frame-ancestors 'self'"
        assert response.headers["cross-origin-resource-policy"] == "same-origin"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert "server" not in response.headers


def test_the_server_takes_the_address_from_the_connection_not_from_headers() -> None:
    seen: list[Any] = []

    async def record(scope: Scope, receive: Receive, send: Send) -> None:
        seen.append(scope["client"])

    async def unused(*_arguments: Any) -> Any:
        raise AssertionError("The recorder neither reads nor answers.")

    config = uvicorn.Config(record, **SERVER_OPTIONS)
    config.load()
    claimed = [(b"x-forwarded-for", b"192.168.1.40"), (b"forwarded", b"for=192.168.1.40")]
    request = {"type": "http", "client": LOCAL_ADDRESS, "server": ("127.0.0.1", 8100), "headers": claimed}
    asyncio.run(config.loaded_app(request, unused, unused))

    assert seen == [LOCAL_ADDRESS]
    assert config.proxy_headers is False and config.access_log is False and config.server_header is False


@pytest.mark.parametrize("answers", [True, False])
def test_pebbo_stops_although_a_conversation_is_open(
    answers: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A conversation is what a request goes on with after its answer, for as long as the page is open.
    What Pebbo planned ends first, then the conversation, and then the rest of the core. Only a
    conversation that does not end when it is asked to is broken off by the server, with an error."""
    monkeypatch.setattr("pebbo.serving.CONVERSATION_SECONDS", 0.2)
    told: list[str] = []
    page_closed, ended = asyncio.Event(), asyncio.Event()

    async def talk() -> None:
        told.append("talks")
        try:
            await page_closed.wait()
            told.append("said goodbye")
        finally:
            told.append("conversation ended")
            ended.set()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> Any:
        yield
        told.append("core stopped")

    async def stop_planned() -> None:
        """A tool that takes long to end keeps no page waiting: here it ends only after the page."""
        told.append("nothing planned begins")
        await asyncio.wait_for(ended.wait(), 10)
        told.append("all planned ended")

    app = FastAPI(lifespan=lifespan)

    async def end_conversations() -> None:
        if answers:
            page_closed.set()

    app.state.stop_planned = stop_planned
    app.state.end_conversations = end_conversations

    @app.post("/talk")
    async def offer(background: BackgroundTasks) -> None:
        background.add_task(talk)

    async def scene(listening: socket.socket) -> float:
        server = Server(app, **SERVER_OPTIONS)
        serving = asyncio.create_task(server.serve([listening]))
        async with httpx.AsyncClient(trust_env=False, timeout=10) as page:
            while not server.started:
                await asyncio.sleep(0.01)
            await page.post(f"http://127.0.0.1:{listening.getsockname()[1]}/talk")
            while not told:
                await asyncio.sleep(0.01)
            began = time.monotonic()
            server.should_exit = True  # What Ctrl+C sets.
            await asyncio.wait_for(serving, 20)
            return time.monotonic() - began

    with socket.socket() as listening:
        listening.bind(("127.0.0.1", 0))
        took = asyncio.run(scene(listening))
    assert told[:2] == ["talks", "nothing planned begins"] and took < 15
    errors = [record.getMessage() for record in caplog.records if record.levelname == "ERROR"]
    if answers:
        assert told[2:] == ["said goodbye", "conversation ended", "all planned ended", "core stopped"]
        assert not errors
    else:
        assert sorted(told[2:]) == ["all planned ended", "conversation ended", "core stopped"] and errors


def test_no_tool_begins_once_pebbo_stops_and_a_running_one_acts_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Also over a conversation that is still open. After the next start everything works again."""
    registry = ToolRegistry()
    monkeypatch.setattr("pebbo.app._registry", lambda: registry)
    store = Store(":memory:")
    app = create_app(store=store)
    context = ToolContext(store, None, ConversationState(store, recognizer=None))
    began: list[str] = []
    done: list[str] = []

    async def switch(_context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
        began.append(arguments["lamp"])
        await asyncio.sleep(0.05)
        done.append(arguments["lamp"])
        return ToolResult("Erledigt.")

    registry.register(Tool("switch", "Schaltet.", {"type": "object"}, switch, permission="everyone"))

    async def stopped_meanwhile() -> tuple[ToolResult, ToolResult]:
        running = asyncio.create_task(registry.call("switch", {"lamp": "before"}, context))
        while not began:
            await asyncio.sleep(0)
        # What the signal handler does, before the server even notices the signal.
        app.state.begin_nothing()
        after = await registry.call("switch", {"lamp": "after"}, context)
        await app.state.stop_planned()
        await app.state.stop_planned()
        return await running, after

    for start in (1, 2):
        began.clear()
        with local_client(app) as page:
            assert page.portal is not None
            before, after = page.portal.call(stopped_meanwhile)
        assert before.ok and before.say == "Erledigt."
        assert not after.ok and "Erledigt" not in after.say
        assert began == ["before"] and done == ["before"] * start


def test_a_call_that_still_waits_for_its_checks_is_not_sent_once_pebbo_stops() -> None:
    registry = ToolRegistry()
    store = Store(":memory:")
    began: list[str] = []

    async def check(*_: object) -> None:
        registry.stopping = True  # Ctrl+C, while the devices are read.

    async def switch(_context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        began.append("switch")
        return ToolResult("Erledigt.")

    registry.guard = cast(Guard, SimpleNamespace(check=check))
    registry.register(Tool("switch", "Schaltet.", {"type": "object"}, switch, permission="everyone"))
    context = ToolContext(store, None, ConversationState(store, recognizer=None))
    result = asyncio.run(registry.call("switch", {}, context))
    assert (result.ok, result.outcome, began) == (False, "failed", [])


def test_a_relay_that_does_not_answer_keeps_no_planned_work_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    """Saying goodbye to the relay can take seconds. By then all that Pebbo planned has ended."""
    told: list[str] = []

    async def silent_relay(_link: object) -> None:
        told.append("relay")

    async def planned(_scheduler: object) -> None:
        told.append("planned")

    monkeypatch.setattr("pebbo.remote.link.RelayLink.stop", silent_relay)
    monkeypatch.setattr("pebbo.routines.engine.RoutineScheduler.stop", planned)
    app = create_app(store=Store(":memory:"))
    with local_client(app) as page:
        assert page.portal is not None
        page.portal.call(app.state.stop_planned)
        # The server only now begins to wait for open pages, for two and three seconds.
        assert told == ["planned"]
    assert told == ["planned", "relay"]


def test_the_signal_itself_ends_all_that_begins_by_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    """The server looks for the signal a moment later, and a tool or a reminder could begin until then."""
    # The signal also ends the event streams of this process for good, and later tests need them.
    monkeypatch.setattr(AppStatus, "should_exit", False)
    registry = ToolRegistry()
    monkeypatch.setattr("pebbo.app._registry", lambda: registry)
    store = Store(":memory:")
    app = create_app(store=store)
    router = delivery_for(store).router
    server = Server(app, **SERVER_OPTIONS)
    assert not registry.stopping and not router.stopping
    server.handle_exit(signal.SIGINT, None)
    assert registry.stopping and router.stopping and server.should_exit
    with local_client(app):  # The next start.
        assert not registry.stopping and not router.stopping


def test_all_that_is_planned_ends_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """A routine whose tool takes long to end must not leave the reminders running meanwhile. The core
    still waits for it before it closes, and an error in one of them stops none of the others."""
    told: list[str] = []
    store = Store(":memory:")
    router = delivery_for(store).router

    async def slow(_scheduler: object) -> None:
        for _ in range(20):
            await asyncio.sleep(0)
        told.append("reminders ended" if router._task is None else "reminders go on")

    async def broken(_calendars: object) -> None:
        raise OSError("synthetic")

    monkeypatch.setattr("pebbo.routines.engine.RoutineScheduler.stop", slow)
    monkeypatch.setattr("pebbo.calendars.sync.CalendarSync.stop", broken)
    with local_client(create_app(store=store)) as page:
        assert page.portal is not None and router._task is not None
    assert told == ["reminders ended"]
