"""The address of the home's Home Assistant means the same wherever it is entered.

Two stand-ins on 127.0.0.1 answer as MCP servers under every path and note each request they
get with the token it carried: the home's Home Assistant and a server somewhere else. So a
refusal is shown to have contacted nothing, and a stored token to have gone nowhere else.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from clients import change_entry, change_shown, local_client, remove_shown
from fastapi.testclient import TestClient
from mcp_server import https_url
from starlette.types import ASGIApp, Receive, Scope, Send
from test_mcp import TOKEN, fake_home_assistant

from pebbo import netguard
from pebbo.app import create_app
from pebbo.approvals.service import ASK_OWNER, Approvals
from pebbo.approvals.storage import approval_book
from pebbo.integrations_api import PART_NOT_STORED, TOKEN_STAYS
from pebbo.setup import doctor
from pebbo.setup.home import MCP_PATH, MOVED, SetupError, _name_home, assist_url
from pebbo.setup.report import Report
from pebbo.store import McpServer, Store
from pebbo.tools.mcp import (
    ASSIST_PATH,
    EVERY_ENTITY,
    TOKEN_REFUSED,
    McpTools,
    every_entity,
    held_anchor,
    home_anchor,
    is_home,
    set_home,
)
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
    """The stand-in's address, and the path and the token of every request it has received."""

    base: str
    paths: list[str] = field(default_factory=list)
    bearers: list[str | None] = field(default_factory=list)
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

    def take_bearers(self) -> list[str | None]:
        """The token of each request since the last look. Looks at the paths as well."""
        self.take()
        taken, self.bearers[:] = list(self.bearers), []
        return taken


class Counted:
    """Notes the path and the token of every request, then answers as the MCP server for its token."""

    def __init__(self, app: ASGIApp, stand_in: StandIn, token: str) -> None:
        self._app = app
        self._stand_in = stand_in
        self._token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            sent = dict(scope.get("headers") or []).get(b"authorization")
            bearer = sent.decode().removeprefix("Bearer ") if sent is not None else None
            self._stand_in.paths.append(scope["path"])
            self._stand_in.bearers.append(bearer)
            if bearer != self._token:
                await send({"type": "http.response.start", "status": 401, "headers": []})
                await send({"type": "http.response.body", "body": b""})
                return
            scope = {**scope, "path": "/mcp", "raw_path": b"/mcp"}
        await self._app(scope, receive, send)


@contextmanager
def serve(token: str) -> Iterator[StandIn]:
    """A running stand-in that wants this token, with what one listing takes measured."""
    stand_in = StandIn("")
    inner = fake_home_assistant().streamable_http_app(stateless_http=True, json_response=True)
    # On a port the system chose, with the socket kept: no other test process gets the same one.
    with https_url(Counted(inner, stand_in, token)) as url:
        stand_in.base = url.removesuffix("/mcp")
        # Measured instead of written down, so the count stays exact when the MCP client changes.
        store = Store(":memory:")
        measured = store.add_mcp_server("Measure", stand_in.url("/measure"), token)
        status = asyncio.run(McpTools(store, ToolRegistry()).refresh_server(measured.id))
        assert status.state == "connected", status.message
        stand_in.listing = len(stand_in.take_bearers())
        assert stand_in.listing > 0
        yield stand_in


@pytest.fixture(scope="module")
def stand_ins() -> Iterator[tuple[StandIn, StandIn]]:
    with serve(TOKEN) as first, serve(OTHER_TOKEN) as second:
        yield first, second


@pytest.fixture
def home(stand_ins: tuple[StandIn, StandIn]) -> Iterator[StandIn]:
    """The home's Home Assistant. It wants ``TOKEN``."""
    stand_ins[0].take_bearers()
    yield stand_ins[0]
    stand_ins[0].take_bearers()


@pytest.fixture
def elsewhere(stand_ins: tuple[StandIn, StandIn]) -> Iterator[StandIn]:
    """Another server on another port. It wants ``OTHER_TOKEN`` and must never see ``TOKEN``."""
    stand_ins[1].take_bearers()
    yield stand_ins[1]
    assert TOKEN not in stand_ins[1].take_bearers()


@pytest.fixture
def store() -> Store:
    return Store(":memory:")


def stored(store: Store, server_id: int) -> tuple[McpServer | None, str]:
    """An entry as it is in the database, with its token and the owner's word for it."""
    return store.mcp_server(server_id), approval_book(store).home(server_id)


def refused(response: Any, reason: str = EVERY_ENTITY) -> bool:
    """The answer names the correction and repeats no token."""
    assert TOKEN not in response.text and OTHER_TOKEN not in response.text
    return bool(response.status_code == 400 and response.json()["detail"] == reason)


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
    for host in (base, "https://home.example.net:8123"):
        assert assist_url(f"{host}/@scope/mcp") == assist_url(f"{host}/@scope/mcp/") == f"{host}/@scope/mcp"
    for login in ("http://alex@127.0.0.1:8123/mcp", "http://alex:x/y@127.0.0.1:8123/mcp", f"{base}/mcp?a@b"):
        with pytest.raises(SetupError, match="user name, password"):
            assist_url(login)
    assert MCP_PATH == ASSIST_PATH
    assert assist_url(base) == assist_url(f"{base}/") == base + ASSIST
    for path in (ASSIST, CUSTOM, "/mcp", "/proxy/api/mcp"):
        assert assist_url(base + path) == base + path


# Creating in the control centre -----------------------------------------------


@pytest.mark.parametrize("path", [ALL, "/api/mcp/", "/api/%6Dcp"])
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
    assert refused(change_shown(client, path, {"home_assistant": True}))
    assert stored(store, generic["id"]) == before and before[1] == ""
    [_, listed] = client.get(ROUTE).json()
    assert listed["status"] == generic["status"] and not listed["home_assistant"]
    assert home.take() == []

    # With the address for Assist the same word is accepted. Nobody said that this entry is
    # Home Assistant, so its token goes on to another path only when it is given again.
    change = {"url": home.url(ASSIST), "home_assistant": True}
    assert refused(change_shown(client, path, change), TOKEN_STAYS)
    assert stored(store, generic["id"]) == before and home.take() == []
    named = change_shown(client, path, {**change, "token": TOKEN}).json()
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
        assert refused(change_shown(client, path, change))
    assert stored(store, created["id"]) == before
    [listed] = client.get(ROUTE).json()
    assert listed["home_assistant"] and listed["status"] == created["status"]
    assert home.take() == []

    # A new address alone does not turn the home's Home Assistant into a server for every entity.
    assert refused(change_shown(client, path, {"url": home.url(ALL)}))
    assert refused(change_shown(client, path, {"url": home.url(ALL), "token": TOKEN}))
    assert stored(store, created["id"]) == before and home.take() == []

    # The owner can set it up as a server of its own: without the word and with its token given
    # again. Each of its calls then waits, and the word does not come back for this address.
    plain = {"url": home.url(ALL), "home_assistant": False}
    assert refused(change_shown(client, path, plain), TOKEN_STAYS)
    assert stored(store, created["id"]) == before and home.take() == []
    moved = change_shown(client, path, {**plain, "token": TOKEN}).json()
    assert not moved["home_assistant"] and moved["status"]["state"] == "connected"
    assert home.take() == home.listed(ALL)
    assert refused(change_shown(client, path, {"home_assistant": True}))
    assert home.take() == []


# The word and the address it was said for --------------------------------------


def test_the_word_does_not_come_back_with_the_address_it_was_said_for(store: Store, home: StandIn) -> None:
    client = local_client(create_app(store=store))
    first, second = home.url(ASSIST), home.url(CUSTOM)
    body = {"name": "Home Assistant", "url": first, "token": TOKEN, "home_assistant": True}
    created = client.post(ROUTE, json=body).json()
    path = f"{ROUTE}/{created['id']}"
    named, word = stored(store, created["id"])
    assert named is not None and word == home_anchor(named) and created["home_assistant"]
    home.take()

    def moved(url: str, **more: Any) -> dict[str, Any]:
        """The entry after a change of its address, with the token typed again."""
        answer = change_shown(client, path, {"url": url, "token": TOKEN, **more})
        assert answer.status_code == 200 and TOKEN not in answer.text
        entry: dict[str, Any] = answer.json()
        asked = url.removeprefix(home.base)
        assert entry["status"]["state"] == "connected" and set(home.take()) == {asked}
        server, _word = stored(store, created["id"])
        assert server is not None and entry["home_assistant"] == is_home(store, server)
        return entry

    # Another address is a server the owner has not named, and the word is gone with it.
    assert not moved(second)["home_assistant"]
    assert stored(store, created["id"])[1] == ""
    # So it is not there again when the first address comes back. Every action waits.
    assert not moved(first)["home_assistant"]
    assert stored(store, created["id"]) == (named, "")
    assert not change_shown(client, path, {"name": "Haus"}).json()["home_assistant"]
    # Only the owner says it again.
    again = change_shown(client, path, {"home_assistant": True, "name": "Home Assistant"}).json()
    assert again["home_assistant"]
    assert stored(store, created["id"]) == (named, word)
    home.take()

    # Said together with the change, it holds for the new address, there and back.
    assert moved(second, home_assistant=True)["home_assistant"]
    assert moved(first, home_assistant=True)["home_assistant"]
    assert stored(store, created["id"]) == (named, word)
    # The same address written with a slash at its end is no other address.
    assert moved(f"{first}/")["home_assistant"]
    assert moved(first)["home_assistant"]

    # A word that an earlier version left behind when the address changed does not count
    # where the entry is now, and does not come back with its address either.
    assert not moved(second)["home_assistant"]
    approval_book(store).set_home(created["id"], word)
    assert not client.get(ROUTE).json()[0]["home_assistant"]
    assert not moved(first)["home_assistant"]
    assert stored(store, created["id"]) == (named, "")


def test_the_word_does_not_come_back_after_a_restart_either(tmp_path: Path, home: StandIn) -> None:
    database = tmp_path / "pebbo.sqlite3"
    first, second = home.url(ASSIST), home.url(CUSTOM)

    def restarted(change: dict[str, Any] | None = None) -> tuple[dict[str, Any], str]:
        """Start on the database, change the entry if asked, and stop: the entry and its word."""
        store = Store(database)
        with local_client(create_app(store=store)) as client:
            if not store.mcp_servers():
                body = {"name": "Home Assistant", "url": first, "token": TOKEN, "home_assistant": True}
                assert client.post(ROUTE, json=body).status_code == 201
            [entry] = wait_for_status(client)
            if change is not None:
                answer = change_shown(client, f"{ROUTE}/{entry['id']}", change)
                assert answer.status_code == 200 and TOKEN not in answer.text
                entry = answer.json()
            assert entry["status"]["state"] == "connected"
            server, word = stored(store, entry["id"])
            assert server is not None and entry["home_assistant"] == is_home(store, server)
        store.close()
        return entry, word

    named, word = restarted()
    assert named["home_assistant"] and word
    # There, a restart, and back: the entry is at its first address and nobody named it.
    there, left = restarted({"url": second, "token": TOKEN})
    assert not there["home_assistant"] and left == ""
    back, left = restarted({"url": first, "token": TOKEN})
    assert not back["home_assistant"] and left == ""
    home.take()
    still, left = restarted()
    assert not still["home_assistant"] and left == "" and home.take() == home.listed(ASSIST)
    # Named again by the owner, it holds through the next start.
    again, said = restarted({"home_assistant": True})
    assert again["home_assistant"] and said == word
    after, said = restarted()
    assert after["home_assistant"] and said == word


def test_a_corrected_address_does_not_go_back_to_every_entity(tmp_path: Path, home: StandIn) -> None:
    database = tmp_path / "pebbo.sqlite3"
    server_id = saved_earlier(database, home)
    path = f"{ROUTE}/{server_id}"
    store = Store(database)
    earlier, _word = stored(store, server_id)
    assert earlier is not None

    def back(client: TestClient) -> None:
        """Every way back to the address for every entity is refused, and nothing is stored."""
        before = stored(store, server_id)
        shown = client.get(ROUTE).json()
        for change in (
            {"url": home.url(ALL)},
            {"url": home.url(ALL), "token": TOKEN},
            {"url": home.url(ALL), "token": OTHER_TOKEN},
            {"url": home.url(ALL), "token": ""},
            {"url": home.url("//api/mcp"), "token": TOKEN},
            {"url": home.url("/API/MCP/"), "token": TOKEN, "enabled": True, "name": "Neu"},
            {"url": home.url(ALL), "token": TOKEN, "home_assistant": True},
            {"url": home.url(ALL), "token": TOKEN, "home_assistant": False},
        ):
            assert refused(change_shown(client, path, change)), change
            assert stored(store, server_id) == before, change
        assert client.get(ROUTE).json() == shown
        assert home.take() == []

    with local_client(create_app(store=store)) as client:
        wait_for_status(client)
        # The correction Pebbo asks for. The entry is not named there, and what stays of the
        # word for the earlier address can only refuse.
        corrected = change_shown(client, path, {"url": home.url(ASSIST)}).json()
        assert corrected["status"]["state"] == "connected" and not corrected["home_assistant"]
        assert stored(store, server_id)[1] == held_anchor(earlier)
        assert home.take() == home.listed(ASSIST)
        back(client)
        # Another address without the word, and from there: the same.
        usual = change_shown(client, path, {"url": home.url(CUSTOM), "token": TOKEN}).json()
        assert usual["status"]["state"] == "connected" and not usual["home_assistant"]
        assert stored(store, server_id)[1] == held_anchor(earlier)
        assert home.take() == home.listed(CUSTOM)
        back(client)
    store.close()

    # Also after a restart. Naming the corrected address works as before.
    store = Store(database)
    with local_client(create_app(store=store)) as client:
        [entry] = wait_for_status(client)
        assert entry["status"]["state"] == "connected" and not entry["home_assistant"]
        assert home.take() == home.listed(CUSTOM)
        back(client)
        named = change_shown(client, path, {"url": home.url(ASSIST), "token": TOKEN, "home_assistant": True})
        assert named.json()["home_assistant"] and named.json()["status"]["state"] == "connected"
        assert home.take() == home.listed(ASSIST)
        # Named, it cannot go there either unless the owner says in the same request that it
        # is a server of its own now.
        for change in (
            {"url": home.url(ALL), "token": TOKEN},
            {"url": home.url(ALL), "token": TOKEN, "home_assistant": True},
        ):
            assert refused(change_shown(client, path, change)), change
        assert home.take() == []
    store.close()


def test_a_word_left_for_every_entity_by_an_earlier_version_refuses_the_way_back(
    store: Store, home: StandIn
) -> None:
    # As an earlier version left it: corrected, and the word for the earlier address still there.
    earlier = store.add_mcp_server("Home Assistant", home.url(ALL), TOKEN)
    set_home(store, earlier, True)
    change_entry(store, earlier.id, url=home.url(ASSIST))
    before = stored(store, earlier.id)
    assert before[1] == home_anchor(earlier)
    client = local_client(create_app(store=store))
    path = f"{ROUTE}/{earlier.id}"

    for change in ({"url": home.url(ALL), "token": TOKEN}, {"url": home.url("/api/mcp/"), "token": ""}):
        assert refused(change_shown(client, path, change)), change
    assert stored(store, earlier.id) == before and home.take() == []
    [entry] = client.get(ROUTE).json()
    assert not entry["home_assistant"]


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
    tmp_path: Path, home: StandIn, elsewhere: StandIn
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
            {"url": home.url("//api/mcp"), "token": OTHER_TOKEN},
            {"url": elsewhere.url(ALL), "token": OTHER_TOKEN},
        ):
            assert refused(change_shown(client, path, change)), change
        # Its token stays with its address: only the path for Assist on the same server keeps it.
        for target in (
            elsewhere.url(ASSIST),
            home.url(CUSTOM),
            home.url(ASSIST).replace("127.0.0.1", "localhost"),
            home.url(ASSIST).replace("https://", "http://"),
        ):
            assert refused(change_shown(client, path, {"url": target}), TOKEN_STAYS), target
        # A part that can be a key is named first.
        assert refused(change_shown(client, path, {"url": home.url(f"{ALL}?set=all")}), PART_NOT_STORED)
        assert stored(store, server_id) == before

        # Switching it off and other choices of the owner stay possible, and it stays off.
        off = change_shown(client, path, {"enabled": False, "permission": "owner"}).json()
        assert (off["enabled"], off["permission"], off["status"]["state"]) == (False, "owner", "disabled")
        assert refused(change_shown(client, path, {"enabled": True}))
        assert not client.get(ROUTE).json()[0]["enabled"]
        assert home.take() == []

        # The corrected address is one the owner has not named yet.
        corrected = change_shown(client, path, {"url": home.url(ASSIST)}).json()
        assert not corrected["home_assistant"] and corrected["has_token"]
        assert home.take() == []  # It is still switched off.
        on = change_shown(client, path, {"enabled": True}).json()
        assert on["status"]["state"] == "connected" and not on["home_assistant"]
        assert home.take() == home.listed(ASSIST)
        named = change_shown(client, path, {"home_assistant": True}).json()
        assert named["home_assistant"] and named["status"]["live_context"]
        assert home.take_bearers() == [TOKEN] * (2 * home.listing)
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
        # Only the switch, or the switch with the token.
        assert refused(change_shown(client, f"{ROUTE}/{server_id}", {"enabled": True}))
        assert refused(change_shown(client, f"{ROUTE}/{server_id}", {"enabled": True, "token": TOKEN}))
        assert client.post(f"{ROUTE}/{server_id}/refresh").json()["status"]["state"] == "disabled"
    assert stored(store, server_id) == before
    assert home.take() == []
    store.close()


def test_withdrawing_the_word_does_not_turn_it_into_a_server_for_every_entity(
    tmp_path: Path, home: StandIn
) -> None:
    database = tmp_path / "pebbo.sqlite3"
    server_id = saved_earlier(database, home)
    path = f"{ROUTE}/{server_id}"
    store = Store(database)
    server, _word = stored(store, server_id)
    assert server is not None

    with local_client(create_app(store=store)) as client:
        wait_for_status(client)
        # The owner takes the word back. Nobody set this entry up as a server of its own, so
        # Pebbo does not start to ask it for every entity.
        plain = change_shown(client, path, {"home_assistant": False})
        assert plain.status_code == 200 and TOKEN not in plain.text
        assert not plain.json()["home_assistant"] and plain.json()["enabled"]
        assert plain.json()["status"]["state"] == "error"
        assert plain.json()["status"]["message"] == EVERY_ENTITY
        assert stored(store, server_id) == (server, held_anchor(server))
        again = client.post(f"{path}/refresh").json()
        assert again["status"]["message"] == EVERY_ENTITY and again["status"]["tools"] == []
        # Saying it twice changes nothing, and nothing that would use the entry is accepted.
        assert change_shown(client, path, {"home_assistant": False}).status_code == 200
        for change in (
            {"home_assistant": True},
            {"enabled": True},
            {"token": OTHER_TOKEN},
            {"url": home.url(ALL)},
            {"url": home.url("//api/mcp"), "token": TOKEN},
            {"home_assistant": False, "enabled": True},
        ):
            assert refused(change_shown(client, path, change)), change
        assert stored(store, server_id) == (server, held_anchor(server))
        assert home.take() == []
    store.close()

    # Also after a restart, and with the owner's other choices for it.
    store = Store(database)
    with local_client(create_app(store=store)) as client:
        [entry] = wait_for_status(client)
        assert entry["status"]["message"] == EVERY_ENTITY and not entry["home_assistant"]
        renamed = change_shown(client, path, {"name": "Haus", "permission": "owner"}).json()
        assert (renamed["name"], renamed["permission"]) == ("Haus", "owner")
        assert renamed["status"]["message"] == EVERY_ENTITY
        off = change_shown(client, path, {"enabled": False}).json()
        assert off["status"]["state"] == "disabled"
        assert refused(change_shown(client, path, {"enabled": True}))
        assert home.take() == []

        # The address for Assist on the same server keeps the token. The owner names it again.
        corrected = change_shown(client, path, {"url": home.url(ASSIST), "enabled": True}).json()
        assert corrected["status"]["state"] == "connected" and not corrected["home_assistant"]
        assert home.take() == home.listed(ASSIST)
        named = change_shown(client, path, {"home_assistant": True}).json()
        assert named["home_assistant"] and home.take() == home.listed(ASSIST)
    store.close()


def test_a_refused_entry_can_be_removed_and_leaves_no_word(tmp_path: Path, home: StandIn) -> None:
    for withdrawn in (False, True):
        database = tmp_path / f"pebbo-{withdrawn}.sqlite3"
        server_id = saved_earlier(database, home)
        store = Store(database)
        with local_client(create_app(store=store)) as client:
            wait_for_status(client)
            if withdrawn:
                assert (
                    change_shown(client, f"{ROUTE}/{server_id}", {"home_assistant": False}).status_code == 200
                )
            assert remove_shown(client, f"{ROUTE}/{server_id}").status_code == 204
            assert client.get(ROUTE).json() == []
        assert stored(store, server_id) == (None, "")
        store.close()
    assert home.take() == []


# A stored token and its address -----------------------------------------------


def test_a_stored_token_does_not_follow_an_entry_to_another_address(
    store: Store, home: StandIn, elsewhere: StandIn
) -> None:
    client = local_client(create_app(store=store))
    created = client.post(ROUTE, json={"name": "Werkstatt", "url": home.url("/mcp"), "token": TOKEN}).json()
    assert created["status"]["state"] == "connected"
    path = f"{ROUTE}/{created['id']}"
    before = stored(store, created["id"])
    home.take_bearers()
    port = home.base.rsplit(":", 1)[1]

    # The address field sends nothing but the address.
    for target in (
        elsewhere.url("/mcp"),  # another port
        f"https://localhost:{port}/mcp",  # another host name
        f"https://127.0.0.2:{port}/mcp",  # another host
        f"http://127.0.0.1:{port}/mcp",  # another scheme
        home.url("/other"),  # another path on the same server
        home.url("/mcp/"),
    ):
        assert refused(change_shown(client, path, {"url": target}), TOKEN_STAYS), target
        assert refused(
            change_shown(client, path, {"url": target, "enabled": True, "name": "Neu"}), TOKEN_STAYS
        )
    assert stored(store, created["id"]) == before
    assert client.get(ROUTE).json()[0]["status"] == created["status"]
    assert home.take_bearers() == [] and elsewhere.take_bearers() == []
    # The address it has is no other address.
    assert change_shown(client, path, {"url": home.url("/mcp")}).status_code == 200
    assert home.take_bearers() == [TOKEN] * home.listing

    # With a token of its own the other server is asked, and only with that one.
    moved = change_shown(client, path, {"url": elsewhere.url("/mcp"), "token": OTHER_TOKEN}).json()
    assert moved["status"]["state"] == "connected" and moved["has_token"]
    assert elsewhere.take_bearers() == [OTHER_TOKEN] * elsewhere.listing
    assert home.take_bearers() == []

    # Removing the token is the other way to say that it must not go along.
    bare = change_shown(client, path, {"url": home.url("/mcp"), "token": ""}).json()
    assert not bare["has_token"] and bare["status"]["message"] == TOKEN_REFUSED
    sent = home.take_bearers()
    assert sent and set(sent) == {None}
    # Without a stored token there is nothing to pass on.
    assert change_shown(client, path, {"url": home.url("/other")}).status_code == 200
    assert set(home.take_bearers()) == {None} and elsewhere.take_bearers() == []


def test_a_token_that_cannot_be_read_stays_with_its_address_too(
    tmp_path: Path, home: StandIn, elsewhere: StandIn
) -> None:
    database = tmp_path / "pebbo.sqlite3"
    store = Store(database)
    server = store.add_mcp_server("Werkstatt", home.url("/mcp"), TOKEN)
    store.close()
    (tmp_path / "keys").rename(tmp_path / "keys set aside")
    store = Store(database)
    locked = store.mcp_server(server.id)
    assert locked is not None and (locked.token, locked.locked) == ("", True)

    client = local_client(create_app(store=store))
    assert refused(change_shown(client, f"{ROUTE}/{server.id}", {"url": elsewhere.url("/mcp")}), TOKEN_STAYS)
    assert stored(store, server.id) == (locked, "")
    assert home.take_bearers() == [] and elsewhere.take_bearers() == []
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
    assert home.take() == []

    # The word reaches the database another way, for example with a backup of an earlier version,
    # while the tools are still registered. The call is stopped where it would be sent.
    set_home(store, server, True)
    assert asyncio.run(integrations.overview(source, fresh=True)) is None
    assert asyncio.run(integrations.live_context(server.id)) == ""
    with pytest.raises(Exception, match="Assist"):
        asyncio.run(integrations.call(server.id, "HassTurnOn", lamp))
    # The first refusal takes the tools away, so nobody is asked about a new call.
    shown = integrations.status(server.id)
    assert (shown.state, shown.message, registry.tools()) == ("error", EVERY_ENTITY, [])
    again = asyncio.run(registry.call(turn_on, lamp, member))
    assert (again.ok, again.outcome) == (False, "unknown")
    # Not even the owner's yes to the one that waits sends it.
    decided = asyncio.run(approvals.decide(waiting.data["approval_id"], True, by=None, via="control centre"))
    assert (decided.status, decided.outcome) == ("invalid", "tool")
    assert home.take() == []

    status = asyncio.run(integrations.refresh_server(server.id))
    assert (status.state, status.message, status.tools) == ("error", EVERY_ENTITY, [])
    assert registry.tools() == [] and integrations.describe(turn_on) is None
    asyncio.run(integrations.refresh())
    assert home.take() == []

    # Taking the word back does not make it a server for every entity again.
    set_home(store, server, False)
    assert not is_home(store, server)
    status = asyncio.run(McpTools(store, ToolRegistry()).refresh_server(server.id))
    assert (status.state, status.message) == ("error", EVERY_ENTITY)
    with pytest.raises(Exception, match="Assist"):
        asyncio.run(integrations.call(server.id, "HassTurnOn", lamp))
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


@pytest.mark.parametrize("named", [True, False])
@pytest.mark.parametrize("change", [{"name": "Neu"}, {"url": "https://127.0.0.1:9/mcp/other"}])
def test_a_word_said_while_another_change_is_stored_is_kept(
    store: Store, monkeypatch: pytest.MonkeyPatch, change: dict[str, Any], named: bool
) -> None:
    """Setup may name the home, or the owner on another page take it back, in between."""
    server = store.add_mcp_server("Home Assistant", "https://127.0.0.1:9/mcp", "")
    set_home(store, server, not named)
    client, update = local_client(create_app(store=store)), Store.update_mcp_server

    def said_meanwhile(self: Store, *args: Any, **given: Any) -> None:
        assert set_home(store, server, named)
        update(self, *args, **given)

    monkeypatch.setattr(Store, "update_mcp_server", said_meanwhile)
    answer = client.patch(f"{ROUTE}/{server.id}", json={"shown": server.url, **change})
    # A new address is a server nobody named.
    assert answer.status_code == 200 and answer.json()["home_assistant"] is (named and "url" not in change)
    assert (approval_book(store).home(server.id) != "") is (named and "url" not in change)


def test_a_word_is_not_stored_for_an_address_the_entry_no_longer_has(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = store.add_mcp_server("Home Assistant", "https://127.0.0.1:9/mcp", "")
    store.update_mcp_server(server.id, shown=server.url, url="https://127.0.0.1:9/other")
    assert not set_home(store, server, True) and approval_book(store).home(server.id) == ""
    # Setup looked at the entry right before it moved.
    monkeypatch.setattr(store, "mcp_server", lambda _id: server)
    with pytest.raises(SetupError) as stopped:
        _name_home(store, server.id, server.url)
    assert str(stopped.value) == MOVED and approval_book(store).home(server.id) == ""


def test_a_key_in_an_address_is_named_before_anything_else(store: Store) -> None:
    client = local_client(create_app(store=store))
    server = store.add_mcp_server("Home Assistant", "http://192.168.1.20:8123/mcp", "")
    body = {"name": "Home Assistant", "url": f"http://192.168.1.20:8123{ALL}?key=synthetic", "token": TOKEN}
    for extra in ({}, {"home_assistant": True}, {"allow_public": True}):
        assert refused(client.post(ROUTE, json={**body, **extra}), PART_NOT_STORED)
        changed = client.patch(f"{ROUTE}/{server.id}", json={"shown": server.url, **body, **extra})
        assert refused(changed, PART_NOT_STORED)
    assert store.mcp_servers() == [server]


def test_doctor_names_the_correction_without_contacting_the_server(tmp_path: Path, home: StandIn) -> None:
    database = tmp_path / "pebbo.sqlite3"
    saved_earlier(database, home)
    store = Store(database)
    store.add_mcp_server("Werkstatt", home.url(ALL), TOKEN)  # Not named: checked as before.
    withdrawn = store.add_mcp_server("Früher", home.url(ALL), TOKEN)
    set_home(store, withdrawn, True)
    set_home(store, withdrawn, False)
    store.close()

    report = Report("doctor", tmp_path)
    named, generic, held = doctor._servers(database, report)

    for item in (named, held):
        assert item.status == "error" and "every entity" in item.message
        assert ASSIST in item.fix and TOKEN not in item.message + item.fix
    assert generic.status == "ok"
    assert home.take() == home.listed(ALL)  # Only the server nobody named was asked.
