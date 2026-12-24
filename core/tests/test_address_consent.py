"""What the owner allowed for one address does not go along to another one.

The addresses here are reserved ones that no server has, and nothing is ever sent to them: the
session is a stand-in that checks the address as the real one does and then counts. The
network guard stays closed for the whole test. What Pebbo would let through is only noted.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest
from clients import local_client
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_assist_address import ALL, ASSIST, OTHER_TOKEN, ROUTE, refused, stored
from test_mcp import TOKEN

from pebbo import netguard
from pebbo.integrations_api import TOKEN_STAYS, integrations_router
from pebbo.store import McpServer, Store
from pebbo.tools.mcp import NOT_LOCAL, UNREACHABLE, McpTools, check_address, home_anchor
from pebbo.tools.registry import ToolRegistry

# Not at home for the network guard, and nobody's: the dummy address of RFC 7600 and the relay
# address that RFC 7526 retired. The ranges for documentation count as not public.
HOST = "192.0.0.8"
OTHER = "192.88.99.1"
HERE = f"https://{HOST}/mcp"
THERE = f"https://{OTHER}/mcp"


@dataclass
class Seen:
    """The sessions that got past the address check, and what the network guard was asked."""

    opened: list[str] = field(default_factory=list)
    guard: list[tuple[str, list[str]]] = field(default_factory=list)

    def take(self) -> tuple[list[str], list[tuple[str, list[str]]]]:
        taken = (list(self.opened), list(self.guard))
        self.opened.clear()
        self.guard.clear()
        return taken


@dataclass
class Home:
    store: Store
    integrations: McpTools
    client: TestClient
    seen: Seen

    def add(self, **body: Any) -> dict[str, Any]:
        created = self.client.post(ROUTE, json={"name": "Werkstatt", "url": HERE, **body})
        assert created.status_code == 201, created.text
        entry: dict[str, Any] = created.json()
        return entry

    def change(self, entry: dict[str, Any], **body: Any) -> Any:
        return self.client.patch(f"{ROUTE}/{entry['id']}", json=body)


@pytest.fixture
def at_home(monkeypatch: pytest.MonkeyPatch) -> Home:
    seen = Seen()
    # Nothing is let through for real. A test that reads the guard sees it closed.
    monkeypatch.setattr(netguard, "allow", lambda hosts: seen.guard.append(("allow", sorted(hosts))))
    monkeypatch.setattr(netguard, "revoke", lambda hosts: seen.guard.append(("revoke", sorted(hosts))))

    @asynccontextmanager
    async def counted(server: McpServer) -> AsyncIterator[Any]:
        await check_address(server)
        seen.opened.append(server.url)
        raise ConnectionRefusedError("No network in tests.")
        yield  # pragma: no cover

    store = Store(":memory:")
    integrations = McpTools(store, ToolRegistry(), session=counted)
    app = FastAPI()
    app.include_router(integrations_router(store, integrations))
    return Home(store, integrations, local_client(app), seen)


def allowed(home: Home, entry: dict[str, Any]) -> tuple[bool, str | None, set[str]]:
    """Whether a public address is allowed for an entry, as stored, as shown and as Pebbo uses it."""
    server = home.store.mcp_server(entry["id"])
    assert server is not None
    [shown] = [one for one in home.client.get(ROUTE).json() if one["id"] == entry["id"]]
    assert shown["allow_public"] == server.allow_public
    return server.allow_public, shown["public_host"], home.integrations.public_hosts()


def test_the_owner_allows_one_public_host(at_home: Home) -> None:
    entry = at_home.add(token=TOKEN, allow_public=True)
    assert entry["status"]["message"] == UNREACHABLE
    assert allowed(at_home, entry) == (True, HOST, {HOST})
    assert at_home.seen.take() == ([HERE], [("allow", [HOST])])
    assert not netguard._host_allowed(HOST)


@pytest.mark.parametrize(
    "change",
    [
        {"token": OTHER_TOKEN},
        {"token": ""},  # The token is removed. That says nothing about the host.
        {"token": OTHER_TOKEN, "enabled": True, "name": "Neu", "permission": "owner"},
        {"token": OTHER_TOKEN, "allow_public": False},
    ],
)
def test_another_host_is_not_allowed_by_what_was_said_for_the_first(
    at_home: Home, change: dict[str, Any]
) -> None:
    entry = at_home.add(token=TOKEN, allow_public=True)
    before = stored(at_home.store, entry["id"])
    at_home.seen.take()

    # An old page, and the address field of a new one, send the address alone. The stored token
    # stays, and so do the address and what was allowed for it.
    assert refused(at_home.change(entry, url=THERE), TOKEN_STAYS)
    assert stored(at_home.store, entry["id"]) == before
    assert allowed(at_home, entry) == (True, HOST, {HOST}) and at_home.seen.take() == ([], [])

    moved = at_home.change(entry, url=THERE, **change)
    assert moved.status_code == 200 and TOKEN not in moved.text and OTHER_TOKEN not in moved.text
    assert moved.json()["url"] == THERE and moved.json()["status"]["message"] == NOT_LOCAL
    assert allowed(at_home, entry) == (False, None, set())
    # The first host is closed again, the other one was never opened and never asked.
    assert at_home.seen.take() == ([], [("revoke", [HOST])])

    # The way back does not bring it back either.
    back = at_home.change(entry, url=HERE, token=TOKEN)
    assert back.status_code == 200 and back.json()["status"]["message"] == NOT_LOCAL
    assert allowed(at_home, entry) == (False, None, set()) and at_home.seen.take() == ([], [])
    # Only the owner's word for the address the entry has now does.
    again = at_home.change(entry, allow_public=True)
    assert again.status_code == 200 and allowed(at_home, entry) == (True, HOST, {HOST})
    assert at_home.seen.take() == ([HERE], [("allow", [HOST])])


def test_an_entry_without_a_token_does_not_take_it_along_either(at_home: Home) -> None:
    entry = at_home.add(allow_public=True)
    at_home.seen.take()
    moved = at_home.change(entry, url=THERE)
    assert moved.status_code == 200 and moved.json()["status"]["message"] == NOT_LOCAL
    assert allowed(at_home, entry) == (False, None, set())
    assert at_home.seen.take() == ([], [("revoke", [HOST])])


def test_an_entry_that_is_switched_off_does_not_keep_it_for_later(at_home: Home) -> None:
    entry = at_home.add(token=TOKEN, allow_public=True, enabled=False)
    assert at_home.seen.take() == ([], [])
    for change in ({"token": OTHER_TOKEN}, {"token": ""}):
        moved = at_home.change(entry, url=THERE, **change)
        assert moved.status_code == 200 and moved.json()["status"]["state"] == "disabled"
        assert allowed(at_home, entry) == (False, None, set())
        at_home.store.update_mcp_server(entry["id"], url=HERE, token=TOKEN, allow_public=True)
    at_home.change(entry, url=THERE, token=OTHER_TOKEN)
    on = at_home.change(entry, enabled=True)
    assert on.json()["status"]["message"] == NOT_LOCAL and allowed(at_home, entry) == (False, None, set())
    assert at_home.seen.take() == ([], [])


def test_the_owner_can_allow_the_other_host_with_the_change(at_home: Home) -> None:
    entry = at_home.add(token=TOKEN, allow_public=True)
    at_home.seen.take()
    moved = at_home.change(entry, url=THERE, token=OTHER_TOKEN, allow_public=True)
    assert moved.status_code == 200 and moved.json()["status"]["message"] == UNREACHABLE
    assert allowed(at_home, entry) == (True, OTHER, {OTHER})
    opened, guard = at_home.seen.take()
    assert opened == [THERE] and sorted(guard) == [("allow", [OTHER]), ("revoke", [HOST])]


@pytest.mark.parametrize(
    "address", [f"https://{HOST}/other", f"https://{HOST}:8443/mcp", f"http://{HOST}/mcp"]
)
def test_the_same_host_stays_allowed(at_home: Home, address: str) -> None:
    entry = at_home.add(token=TOKEN, allow_public=True)
    at_home.seen.take()
    moved = at_home.change(entry, url=address, token=TOKEN)
    assert moved.status_code == 200 and moved.json()["status"]["message"] == UNREACHABLE
    assert allowed(at_home, entry) == (True, HOST, {HOST})
    assert at_home.seen.take() == ([address], [])


def test_a_refused_change_leaves_address_token_and_permission_together(at_home: Home) -> None:
    entry = at_home.add(
        name="Home Assistant",
        url=f"https://{HOST}{ASSIST}",
        token=TOKEN,
        allow_public=True,
        home_assistant=True,
    )
    at_home.add(name="Musik", url="http://192.168.1.30/mcp", enabled=False)
    before = stored(at_home.store, entry["id"])
    assert before[0] is not None and before[1] == home_anchor(before[0])
    at_home.seen.take()

    wide = f"https://{OTHER}{ALL}"
    for change in (
        # The address for every entity, for the home's Home Assistant.
        {"url": wide, "token": OTHER_TOKEN, "allow_public": True},
        {"url": wide, "token": "", "allow_public": False, "home_assistant": True},
        # A name that is taken.
        {"url": THERE, "token": OTHER_TOKEN, "allow_public": True, "name": "Musik"},
        # No word about the token.
        {"url": THERE, "allow_public": True, "home_assistant": False},
    ):
        response = at_home.change(entry, **change)
        assert response.status_code == 400 and TOKEN not in response.text, change
        assert OTHER_TOKEN not in response.text
        assert stored(at_home.store, entry["id"]) == before, change
        assert allowed(at_home, entry) == (True, HOST, {HOST})
    assert at_home.seen.take() == ([], [])
