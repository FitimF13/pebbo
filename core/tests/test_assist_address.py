"""The address of the home's Home Assistant means the same wherever it is entered.

A stand-in for Home Assistant on 127.0.0.1 answers as an MCP server under every path and counts
each request it gets, so a refusal is shown to have contacted nothing.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from clients import local_client
from fastapi.testclient import TestClient
from starlette.types import ASGIApp, Receive, Scope, Send
from test_mcp import TOKEN, RequireToken, fake_home_assistant, free_port

from pebbo import netguard
from pebbo.app import create_app
from pebbo.approvals.service import ASK_OWNER, Approvals
from pebbo.approvals.storage import approval_book
from pebbo.setup import doctor
from pebbo.setup.home import MCP_PATH, SetupError, assist_url
from pebbo.setup.report import Report
from pebbo.store import McpServer, Store
from pebbo.tools.mcp import ASSIST_PATH, EVERY_ENTITY, McpTools, every_entity, is_home, set_home
from pebbo.tools.registry import ToolContext, ToolRegistry
from pebbo.voice.session import ConversationState

OTHER_TOKEN = "another-synthetic-token"  # noqa: S105 (a fake token)
ROUTE = "/api/control/integrations"
ALL = "/api/mcp"
ASSIST = ASSIST_PATH
# A path of the owner's own, for example behind a reverse proxy.
CUSTOM = "/proxy/home/api/mcp/assist"

# Other ways to write the address that reaches every entity.
SPELLINGS = ["/api/mcp/", "//api//mcp", "/api/./mcp", "/api/mcp/assist/..", "/api/%6Dcp", "/API/MCP"]


@dataclass
class StandIn:
    """The stand-in's address and the path of every request it has received."""

    base: str
    paths: list[str] = field(default_factory=list)
    # How many requests connecting once and listing the tools takes.
    listing: int = 0

    def url(self, path: str) -> str:
        return self.base + path

    def listed(self, path: str) -> list[str]:
        """The requests of exactly one connection that listed the tools at this path."""
        return [path] * self.listing

    def take(self) -> list[str]:
        """The requests since the last look."""
        taken, self.paths[:] = list(self.paths), []
        return taken


class Counted:
    """Notes the path of every request, then answers as the MCP server whatever the path is."""

    def __init__(self, app: ASGIApp, paths: list[str]) -> None:
        self._app = app
        self._paths = paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            self._paths.append(scope["path"])
            scope = {**scope, "path": "/mcp", "raw_path": b"/mcp"}
        await self._app(scope, receive, send)


@pytest.fixture(scope="module")
def stand_in() -> Iterator[StandIn]:
    port = free_port()
    home = StandIn(f"http://127.0.0.1:{port}")
    inner = fake_home_assistant().streamable_http_app(stateless_http=True, json_response=True)
    app = Counted(RequireToken(inner), home.paths)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started
    # Measured instead of written down, so the count stays exact when the MCP client changes.
    store = Store(":memory:")
    measured = store.add_mcp_server("Measure", home.url("/measure"), TOKEN)
    status = asyncio.run(McpTools(store, ToolRegistry()).refresh_server(measured.id))
    assert status.state == "connected", status.message
    home.listing = len(home.take())
    assert home.listing > 0
    yield home
    server.should_exit = True
    thread.join(5)


@pytest.fixture
def home(stand_in: StandIn) -> Iterator[StandIn]:
    stand_in.take()
    yield stand_in
    stand_in.take()


@pytest.fixture
def store() -> Store:
    return Store(":memory:")


def stored(store: Store, server_id: int) -> tuple[McpServer | None, str]:
    """An entry as it is in the database, with its token and the owner's word for it."""
    return store.mcp_server(server_id), approval_book(store).home(server_id)


def refused(response: Any) -> bool:
    """The answer names the correction and repeats no token."""
    assert TOKEN not in response.text and OTHER_TOKEN not in response.text
    return bool(response.status_code == 400 and response.json()["detail"] == EVERY_ENTITY)


def wait_for_status(client: TestClient) -> list[dict[str, Any]]:
    """The entries once the core has looked at each of them after its start."""
    deadline = time.monotonic() + 10
    while True:
        entries: list[dict[str, Any]] = client.get(ROUTE).json()
        if all(entry["status"]["checked_at"] is not None for entry in entries):
            return entries
        assert time.monotonic() < deadline, entries
        time.sleep(0.05)


# The rule ---------------------------------------------------------------------


@pytest.mark.parametrize("path", [ALL, *SPELLINGS, f"{ALL}?set=all", f"{ALL}#all"])
def test_the_address_for_every_entity_is_known_however_it_is_written(path: str) -> None:
    assert every_entity(f"http://192.168.1.20:8123{path}")


@pytest.mark.parametrize(
    "path",
    ["", "/", ASSIST, f"{ASSIST}/", CUSTOM, "/mcp", "/proxy/api/mcp", "/api/mcp/other", "/api/mcpx", "/api"],
)
def test_the_assist_address_and_paths_of_the_owners_own_are_not_it(path: str) -> None:
    assert not every_entity(f"http://192.168.1.20:8123{path}")


@pytest.mark.parametrize("path", [ALL, *SPELLINGS])
def test_setup_refuses_every_spelling(path: str) -> None:
    with pytest.raises(SetupError, match="every entity"):
        assist_url(f"http://127.0.0.1:8123{path}")


def test_setup_keeps_the_assist_address_and_custom_paths() -> None:
    base = "http://127.0.0.1:8123"
    assert MCP_PATH == ASSIST_PATH
    assert assist_url(base) == assist_url(f"{base}/") == base + ASSIST
    for path in (ASSIST, CUSTOM, "/mcp", "/proxy/api/mcp"):
        assert assist_url(base + path) == base + path


# Creating in the control centre -----------------------------------------------


@pytest.mark.parametrize("path", [ALL, "/api/mcp/", "/api/%6Dcp", f"{ALL}?set=all"])
@pytest.mark.parametrize("enabled", [True, False])
def test_a_named_home_assistant_is_refused_before_anything_is_stored(
    store: Store, home: StandIn, path: str, enabled: bool
) -> None:
    client = local_client(create_app(store=store))
    body = {
        "name": "Home Assistant",
        "url": home.url(path),
        "token": TOKEN,
        "home_assistant": True,
        "enabled": enabled,
    }

    assert refused(client.post(ROUTE, json=body))

    assert store.mcp_servers() == [] and client.get(ROUTE).json() == []
    assert approval_book(store).home(1) == ""
    assert home.take() == []
    # The same request with the address for Assist is stored, named and, if on, connected.
    created = client.post(ROUTE, json={**body, "url": home.url(ASSIST)})
    assert created.status_code == 201 and created.json()["home_assistant"]
    assert home.take() == (home.listed(ASSIST) if enabled else [])


def test_custom_paths_and_generic_servers_work_as_before(store: Store, home: StandIn) -> None:
    client = local_client(create_app(store=store))

    # A path of the owner's own may be named as the home's Home Assistant.
    custom = client.post(
        ROUTE, json={"name": "Haus", "url": home.url(CUSTOM), "token": TOKEN, "home_assistant": True}
    ).json()
    assert custom["home_assistant"] and custom["status"]["state"] == "connected"
    assert home.take() == home.listed(CUSTOM)

    # A server nobody named is no Home Assistant for Pebbo, whatever its path. An old page that
    # does not know the switch adds one like this.
    generic = client.post(ROUTE, json={"name": "Werkstatt", "url": home.url(ALL), "token": TOKEN}).json()
    assert not generic["home_assistant"] and generic["status"]["state"] == "connected"
    assert "werkstatt_HassTurnOn" in generic["status"]["tools"]
    assert home.take() == home.listed(ALL)

    # Naming it is refused before the word is stored, and the server is not asked again.
    path = f"{ROUTE}/{generic['id']}"
    before = stored(store, generic["id"])
    assert refused(client.patch(path, json={"home_assistant": True}))
    assert stored(store, generic["id"]) == before and before[1] == ""
    [_, listed] = client.get(ROUTE).json()
    assert listed["status"] == generic["status"] and not listed["home_assistant"]
    assert home.take() == []

    # With the address for Assist the same word is accepted.
    named = client.patch(path, json={"url": home.url(ASSIST), "home_assistant": True}).json()
    assert named["home_assistant"] and named["status"]["state"] == "connected"
    assert home.take() == home.listed(ASSIST)


def test_a_named_home_assistant_cannot_move_to_every_entity(store: Store, home: StandIn) -> None:
    client = local_client(create_app(store=store))
    body = {"name": "Home Assistant", "url": home.url(ASSIST), "token": TOKEN, "home_assistant": True}
    created = client.post(ROUTE, json=body).json()
    path = f"{ROUTE}/{created['id']}"
    before = stored(store, created["id"])
    home.take()

    for spelling in (ALL, "/api/mcp/", "//api/mcp"):
        change = {"url": home.url(spelling), "home_assistant": True, "token": OTHER_TOKEN}
        assert refused(client.patch(path, json=change))
    assert stored(store, created["id"]) == before
    [listed] = client.get(ROUTE).json()
    assert listed["home_assistant"] and listed["status"] == created["status"]
    assert home.take() == []

    # Without the owner's word a new address is a server nobody named: each call waits.
    moved = client.patch(path, json={"url": home.url(ALL)}).json()
    assert not moved["home_assistant"] and moved["status"]["state"] == "connected"
    assert home.take() == home.listed(ALL)
    assert refused(client.patch(path, json={"home_assistant": True}))
    assert home.take() == []


# An entry saved by an earlier version -----------------------------------------


def saved_earlier(
    database: Path, home: StandIn, *, enabled: bool = True, url: str = "", allow_public: bool = False
) -> int:
    """A named Home Assistant with the address for every entity, as an earlier version stored it."""
    store = Store(database)
    server = store.add_mcp_server(
        "Home Assistant", url or home.url(ALL), TOKEN, enabled=enabled, allow_public=allow_public
    )
    set_home(store, server, True)
    assert is_home(store, server)
    store.close()
    return server.id


def test_an_entry_saved_earlier_stays_for_correction_without_any_contact(
    tmp_path: Path, home: StandIn
) -> None:
    database = tmp_path / "pebbo.sqlite3"
    server_id = saved_earlier(database, home)
    path = f"{ROUTE}/{server_id}"
    store = Store(database)
    before = stored(store, server_id)

    with local_client(create_app(store=store)) as client:
        [entry] = wait_for_status(client)
        assert entry["status"]["state"] == "error" and entry["status"]["message"] == EVERY_ENTITY
        assert entry["status"]["tools"] == [] and not entry["status"]["live_context"]
        assert entry["home_assistant"] and entry["enabled"] and entry["has_token"]
        assert entry["url"] == home.url(ALL) and TOKEN not in client.get(ROUTE).text
        again = client.post(f"{path}/refresh").json()
        assert again["status"]["message"] == EVERY_ENTITY

        # Nothing that would use it is accepted: a new token, the word again, switching it on.
        for change in (
            {"token": OTHER_TOKEN},
            {"home_assistant": True},
            {"enabled": True},
            {"url": home.url(ALL)},
            {"url": home.url("/api/mcp/"), "home_assistant": True},
        ):
            assert refused(client.patch(path, json=change)), change
        assert stored(store, server_id) == before

        # Switching it off and other choices of the owner stay possible, and it stays off.
        off = client.patch(path, json={"enabled": False, "permission": "owner"}).json()
        assert (off["enabled"], off["permission"], off["status"]["state"]) == (False, "owner", "disabled")
        assert refused(client.patch(path, json={"enabled": True}))
        assert not client.get(ROUTE).json()[0]["enabled"]
        assert home.take() == []

        # The corrected address is one the owner has not named yet.
        corrected = client.patch(path, json={"url": home.url(ASSIST)}).json()
        assert not corrected["home_assistant"] and corrected["has_token"]
        assert home.take() == []  # It is still switched off.
        on = client.patch(path, json={"enabled": True}).json()
        assert on["status"]["state"] == "connected" and not on["home_assistant"]
        assert home.take() == home.listed(ASSIST)
        named = client.patch(path, json={"home_assistant": True}).json()
        assert named["home_assistant"] and named["status"]["live_context"]
        assert home.take() == home.listed(ASSIST)
    server, _word = stored(store, server_id)
    assert server is not None and (server.token, server.url) == (TOKEN, home.url(ASSIST))
    store.close()

    # After a restart it is connected again, as the home's Home Assistant.
    store = Store(database)
    with local_client(create_app(store=store)) as client:
        [entry] = wait_for_status(client)
        assert entry["status"]["state"] == "connected" and entry["home_assistant"]
        assert "home_assistant_HassTurnOn" in entry["status"]["tools"]
    assert home.take() == home.listed(ASSIST)
    store.close()


def test_an_entry_saved_earlier_and_switched_off_is_not_switched_on(tmp_path: Path, home: StandIn) -> None:
    database = tmp_path / "pebbo.sqlite3"
    server_id = saved_earlier(database, home, enabled=False)
    store = Store(database)
    before = stored(store, server_id)

    with local_client(create_app(store=store)) as client:
        [entry] = wait_for_status(client)
        assert entry["status"]["state"] == "disabled" and entry["home_assistant"]
        # An old page knows no switch for the home's Home Assistant and sends only this.
        assert refused(client.patch(f"{ROUTE}/{server_id}", json={"enabled": True}))
        assert refused(client.patch(f"{ROUTE}/{server_id}", json={"enabled": True, "token": TOKEN}))
        assert client.post(f"{ROUTE}/{server_id}/refresh").json()["status"]["state"] == "disabled"
    assert stored(store, server_id) == before
    assert home.take() == []
    store.close()


def test_withdrawing_the_word_or_removing_the_entry_stays_possible(tmp_path: Path, home: StandIn) -> None:
    database = tmp_path / "pebbo.sqlite3"
    server_id = saved_earlier(database, home)
    path = f"{ROUTE}/{server_id}"
    store = Store(database)

    with local_client(create_app(store=store)) as client:
        wait_for_status(client)
        assert home.take() == []
        # Without the word it is a server like any other: connected, and each call waits.
        plain = client.patch(path, json={"home_assistant": False}).json()
        assert not plain["home_assistant"] and plain["status"]["state"] == "connected"
        assert home.take() == home.listed(ALL)
        # The word does not come back for this address.
        assert refused(client.patch(path, json={"home_assistant": True}))
        assert not client.get(ROUTE).json()[0]["home_assistant"]
        assert home.take() == []
        assert client.delete(path).status_code == 204
        assert client.get(ROUTE).json() == [] and home.take() == []
    store.close()

    # An entry that is still refused can be removed as well, and leaves no word behind.
    other = tmp_path / "other.sqlite3"
    server_id = saved_earlier(other, home)
    store = Store(other)
    with local_client(create_app(store=store)) as client:
        wait_for_status(client)
        assert client.delete(f"{ROUTE}/{server_id}").status_code == 204
    assert stored(store, server_id) == (None, "")
    assert home.take() == []
    store.close()


# Where a call runs ------------------------------------------------------------


def test_nothing_is_listed_previewed_or_done_while_the_address_is_refused(
    store: Store, home: StandIn
) -> None:
    registry = ToolRegistry()
    integrations = McpTools(store, registry)
    approvals = registry.guard = Approvals(store, registry, integrations)
    server = store.add_mcp_server("Home Assistant", home.url(ALL), TOKEN)
    store.add_person("Sara", "owner")
    member = ToolContext(store, store.add_person("Milo", "adult"), ConversationState(store, recognizer=None))
    source, turn_on, lamp = "mcp:Home Assistant", "home_assistant_HassTurnOn", {"name": "Stehlampe"}

    # As a server nobody named it is connected, and each call waits for the owner.
    assert asyncio.run(integrations.refresh_server(server.id)).state == "connected"
    assert home.take() == home.listed(ALL)
    waiting = asyncio.run(registry.call(turn_on, lamp, member))
    assert (waiting.say, waiting.outcome) == (ASK_OWNER, "held")
    asyncio.run(approvals.decide(waiting.data["approval_id"], False, by=None, via="control centre"))
    assert home.take() == []

    # The word reaches the database another way, for example with a backup of an earlier version,
    # while the tools are still registered. The call is stopped where it would be sent.
    set_home(store, server, True)
    assert asyncio.run(integrations.overview(source, fresh=True)) is None
    assert asyncio.run(integrations.live_context(server.id)) == ""
    with pytest.raises(Exception, match="Assist"):
        asyncio.run(integrations.call(server.id, "HassTurnOn", lamp))
    # Not even the owner's yes sends it: without a device list nothing is judged or done.
    held = asyncio.run(registry.call(turn_on, lamp, member))
    assert (held.say, held.outcome) == (ASK_OWNER, "held")
    decided = asyncio.run(approvals.decide(held.data["approval_id"], True, by=None, via="control centre"))
    assert decided.status == "failed"
    assert home.take() == []

    status = asyncio.run(integrations.refresh_server(server.id))
    assert (status.state, status.message, status.tools) == ("error", EVERY_ENTITY, [])
    assert registry.tools() == [] and integrations.describe(turn_on) is None
    asyncio.run(integrations.refresh())
    assert home.take() == []


def test_a_refused_entry_opens_no_public_host(store: Store) -> None:
    opened: list[str] = []

    @asynccontextmanager
    async def never(server: McpServer) -> AsyncIterator[Any]:
        opened.append(server.url)
        raise ConnectionRefusedError("No network in tests.")
        yield  # pragma: no cover

    integrations = McpTools(store, ToolRegistry(), session=never)
    server = store.add_mcp_server("Home Assistant", "https://8.8.8.8/api/mcp", TOKEN, allow_public=True)
    set_home(store, server, True)
    try:
        status = asyncio.run(integrations.refresh_server(server.id))
        assert (status.state, status.message) == ("error", EVERY_ENTITY)
        assert integrations.public_hosts() == set() and not netguard._host_allowed("8.8.8.8")
        [entry] = local_client(create_app(store=store)).get(ROUTE).json()
        assert entry["public_host"] is None and entry["allow_public"]
        assert opened == []
    finally:
        netguard.revoke(["8.8.8.8"])


def test_doctor_names_the_correction_without_contacting_the_server(tmp_path: Path, home: StandIn) -> None:
    database = tmp_path / "pebbo.sqlite3"
    saved_earlier(database, home)
    store = Store(database)
    store.add_mcp_server("Werkstatt", home.url(ALL), TOKEN)  # Not named: checked as before.
    store.close()

    report = Report("doctor", tmp_path)
    named, generic = doctor._servers(database, report)

    assert named.status == "error" and "every entity" in named.message
    assert ASSIST in named.fix and TOKEN not in named.message + named.fix
    assert generic.status == "ok"
    assert home.take() == home.listed(ALL)  # Only the server nobody named was asked.
