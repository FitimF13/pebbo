"""What the owner allowed for one address does not go along to another one.

An address that can be read as more than one server is not taken and not used either.

The addresses here are reserved ones that no server has, and nothing is ever sent to them: the
session is a stand-in that checks the address as the real one does and then counts. The
network guard stays closed for the whole test. What Pebbo would let through is only noted.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from clients import change_entry, change_shown, local_client, remove_shown
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_assist_address import ALL, ASSIST, OTHER_TOKEN, ROUTE, refused, stored
from test_mcp import TOKEN

from pebbo import netguard
from pebbo.integrations_api import (
    CLEARTEXT_NOT_STORED,
    PART_NOT_STORED,
    TOKEN_NOT_NEW,
    TOKEN_STAYS,
    integrations_router,
)
from pebbo.setup import doctor
from pebbo.setup.home import SetupError, assist_url, connect
from pebbo.setup.report import Report
from pebbo.store import McpServer, Store
from pebbo.tools.mcp import (
    NOT_LOCAL,
    UNCLEAR,
    UNREACHABLE,
    McpTools,
    check_address,
    clear_address,
    home_anchor,
    host_name,
    same_host,
    set_home,
)
from pebbo.tools.registry import ToolRegistry

# Not at home for the network guard in every Python 3.12, and nobody's server: the anycast
# address of RFC 7723 and the relay address that RFC 7526 retired. The ranges for documentation
# count as not public, and from Python 3.12.4 on so does the rest of 192.0.0.0/24.
HOST = "192.0.0.9"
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
        return change_shown(self.client, f"{ROUTE}/{entry['id']}", body)


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> Seen:
    seen = Seen()
    # Nothing is let through for real. A test that reads the guard sees it closed.
    monkeypatch.setattr(netguard, "allow", lambda hosts: seen.guard.append(("allow", sorted(hosts))))
    monkeypatch.setattr(netguard, "revoke", lambda hosts: seen.guard.append(("revoke", sorted(hosts))))
    return seen


def started(store: Store, seen: Seen) -> Home:
    """The core's integrations and their API on a database, as after a start."""

    @asynccontextmanager
    async def counted(server: McpServer) -> AsyncIterator[Any]:
        await check_address(server)
        seen.opened.append(server.url)
        raise ConnectionRefusedError("No network in tests.")
        yield  # pragma: no cover

    integrations = McpTools(store, ToolRegistry(), session=counted)
    app = FastAPI()
    app.include_router(integrations_router(store, integrations))
    return Home(store, integrations, local_client(app), seen)


@pytest.fixture
def at_home(seen: Seen) -> Home:
    return started(Store(":memory:"), seen)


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
        change_entry(at_home.store, entry["id"], url=HERE, token=TOKEN, allow_public=True)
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


@pytest.mark.parametrize("address", [f"https://{HOST}/other", f"https://{HOST}:8443/mcp"])
def test_the_same_host_stays_allowed(at_home: Home, address: str) -> None:
    entry = at_home.add(token=TOKEN, allow_public=True)
    at_home.seen.take()
    moved = at_home.change(entry, url=address, token=TOKEN)
    assert moved.status_code == 200 and moved.json()["status"]["message"] == UNREACHABLE
    assert allowed(at_home, entry) == (True, HOST, {HOST})
    assert at_home.seen.take() == ([address], [])


def test_the_same_host_without_https_is_refused(at_home: Home) -> None:
    entry = at_home.add(token=TOKEN, allow_public=True)
    before = stored(at_home.store, entry["id"])
    at_home.seen.take()
    assert refused(at_home.change(entry, url=f"http://{HOST}/mcp", token=OTHER_TOKEN), CLEARTEXT_NOT_STORED)
    assert stored(at_home.store, entry["id"]) == before
    assert allowed(at_home, entry) == (True, HOST, {HOST}) and at_home.seen.take() == ([], [])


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


def test_what_was_allowed_does_not_come_back_after_a_restart(tmp_path: Path, seen: Seen) -> None:
    database = tmp_path / "pebbo.sqlite3"
    home = started(Store(database), seen)
    entry = home.add(token=TOKEN, allow_public=True)
    assert home.change(entry, url=THERE, token=OTHER_TOKEN).status_code == 200
    assert allowed(home, entry) == (False, None, set())
    home.store.close()
    assert seen.take() == ([HERE], [("allow", [HOST]), ("revoke", [HOST])])

    # Started again, the entry is asked nowhere, and the way back opens nothing either.
    home = started(Store(database), seen)
    asyncio.run(home.integrations.refresh())
    assert allowed(home, entry) == (False, None, set()) and seen.take() == ([], [])
    back = home.change(entry, url=HERE, token=TOKEN)
    assert back.status_code == 200 and back.json()["status"]["message"] == NOT_LOCAL
    assert allowed(home, entry) == (False, None, set())
    home.store.close()

    home = started(Store(database), seen)
    asyncio.run(home.integrations.refresh())
    assert allowed(home, entry) == (False, None, set()) and seen.take() == ([], [])
    # Allowed again by the owner, it holds through the next start.
    assert home.change(entry, allow_public=True).status_code == 200
    home.store.close()
    seen.take()
    home = started(Store(database), seen)
    asyncio.run(home.integrations.refresh())
    assert allowed(home, entry) == (True, HOST, {HOST})
    assert seen.take() == ([HERE], [("allow", [HOST])])
    home.store.close()


# Addresses that can be read as more than one server ------------------------------

CLEAR = [
    "http://192.168.1.20:8123/api/mcp/assist",
    "http://homeassistant.local:8123/api/mcp/assist",
    "https://ha.example.org/mcp?set=1#top",
    "http://[::1]:8123/mcp",
    "http://[fd00::20]/mcp",
    "http://someone@127.0.0.1:8123/mcp",
    "http://my_ha-2.lan/mcp",
    "http://localhost:8123//api//mcp",
    "http://127.0.0.1:1/api/%6Dcp",
    "https://xn--bcher-kva.example/mcp",
    f"https://{HOST}/mcp",
]

UNCLEAR_ADDRESSES = [
    # A browser reads the host before the backslash, Python the one after the @.
    f"https://{HOST}\\@{OTHER}/mcp",
    f"https://{HOST}\\mcp",
    f"https://{HOST}/api\\mcp",
    # Numbers a browser and the system read as an IP address, written in an unusual way.
    "http://0x7f.1/mcp",
    "http://2130706433/mcp",
    "http://127.1/mcp",
    "http://010.0.0.1/mcp",
    "http://1.2.3.4.5/mcp",
    # Not an address at all, or one with a part that is read differently.
    "http://[::1/mcp",
    "http://[fe80::1%25eth0]/mcp",
    "http://[::ffff:127.0.0.1]/mcp",
    "http://b\u00fccher.example/mcp",
    "http://host%2e.example/mcp",
    "http://host.example./mcp",
    "http://host..example/mcp",
    "http://host.example:/mcp",
    "http://host.example:99999/mcp",
    "http://host.example:80a/mcp",
    "http:///mcp",
    f"http://one@two@{HOST}/mcp",
    # Everything after the ? or # is an extra part, or the @ in it ends a password.
    f"https://one:2?3@{HOST}/mcp",
    f"https://one#2@{HOST}/mcp",
    "http://host.example\x7f/mcp",
]


@pytest.mark.parametrize("address", CLEAR)
def test_usual_addresses_are_read_in_one_way(address: str) -> None:
    assert clear_address(address) and clear_address(f"  {address} ")


@pytest.mark.parametrize("address", UNCLEAR_ADDRESSES)
def test_an_address_that_can_be_read_in_two_ways_is_not_taken(at_home: Home, address: str) -> None:
    assert not clear_address(address)
    # What stands before an @ can be a password, so then the owner reads that first.
    why = PART_NOT_STORED if "@" in address else UNCLEAR
    entry = at_home.add(token=TOKEN, allow_public=True)
    before = stored(at_home.store, entry["id"])
    at_home.seen.take()

    for more in ({}, {"token": OTHER_TOKEN}, {"token": "", "allow_public": True, "home_assistant": True}):
        assert refused(at_home.change(entry, url=address, **more), why), more
    new = {"name": "Neu", "url": address, "token": OTHER_TOKEN, "allow_public": True}
    assert refused(at_home.client.post(ROUTE, json=new), why)

    assert stored(at_home.store, entry["id"]) == before and len(at_home.store.mcp_servers()) == 1
    assert allowed(at_home, entry) == (True, HOST, {HOST}) and at_home.seen.take() == ([], [])


# One with an @ is blocked for the part before it, see test_address_keys.
@pytest.mark.parametrize("address", ["http://[::1/mcp", f"https://{HOST}\\{OTHER}/mcp", "http://0x7f.1/mcp"])
def test_an_address_like_this_from_earlier_is_not_used_and_breaks_nothing(
    tmp_path: Path, seen: Seen, address: str
) -> None:
    database = tmp_path / "pebbo.sqlite3"
    store = Store(database)
    store.add_mcp_server("Werkstatt", HERE, TOKEN, allow_public=True)
    old = store.add_mcp_server("Alt", address, TOKEN, allow_public=True)
    path = f"{ROUTE}/{old.id}"

    home = started(store, seen)
    asyncio.run(home.integrations.refresh())
    usual, entry = home.client.get(ROUTE).json()
    assert usual["public_host"] == HOST and home.integrations.public_hosts() == {HOST}
    assert (entry["status"]["state"], entry["status"]["message"]) == ("error", UNCLEAR)
    assert entry["url"] == address and entry["public_host"] is None and entry["has_token"]
    assert seen.take() == ([HERE], [("allow", [HOST])])

    # Nothing that would use it gets through to a server or to the network guard.
    for change in ({"enabled": True}, {"token": OTHER_TOKEN}, {"allow_public": True}, {"url": address}):
        answer = change_shown(home.client, path, change)
        if address == "http://0x7f.1/mcp" and change.keys() & {"token", "url"}:
            assert refused(answer, CLEARTEXT_NOT_STORED)  # Readable enough to see that it is not HTTPS.
            continue
        assert answer.status_code == 200 and answer.json()["status"]["message"] == UNCLEAR, change
    again = home.client.post(f"{path}/refresh").json()
    assert again["status"]["message"] == UNCLEAR and again["public_host"] is None
    assert home.integrations.public_hosts() == {HOST} and seen.take() == ([], [])
    new_name = {"name": "Keller", "permission": "owner", "enabled": False}
    renamed = change_shown(home.client, path, new_name).json()
    assert (renamed["name"], renamed["status"]["state"]) == ("Keller", "disabled")
    store.close()
    assert seen.take() == ([], [("revoke", [HOST])])

    # Doctor says how to write it and contacts nothing. Setup does not take such an address.
    items = doctor._servers(database, Report("doctor", tmp_path))
    assert [item.status for item in items] == ["skipped", "skipped"]
    store = Store(database)
    change_entry(store, old.id, enabled=True, allow_public=False)
    store.close()
    _usual, item = doctor._servers(database, Report("doctor", tmp_path))
    assert item.status == "error" and "http://host:port/path" in item.fix
    assert TOKEN not in item.message + item.fix and seen.take() == ([], [])
    with pytest.raises(SetupError):
        assist_url(address)

    # The owner corrects it, with its token typed again, and removes it.
    store = Store(database)
    home = started(store, seen)
    corrected = change_shown(home.client, path, {"url": THERE, "token": OTHER_TOKEN, "allow_public": True})
    assert corrected.status_code == 200 and corrected.json()["public_host"] == OTHER
    assert remove_shown(home.client, path).status_code == 204
    store.close()


def test_setup_meets_an_earlier_address_it_cannot_read() -> None:
    old = McpServer(1, "Home Assistant", "http://[::1/api/mcp/assist", TOKEN, "household", True, False, 1.5)
    with pytest.raises(SetupError, match="token"):
        connect([old], "http://192.168.1.20:8123/api/mcp/assist", None)


def test_a_dot_after_the_host_is_no_other_host() -> None:
    assert same_host("https://ha.example/mcp", "https://HA.example./other")
    assert not same_host("https://ha.example/mcp", "https://ha.example.org/mcp")
    assert not same_host("http://[::1/mcp", "http://[::1/mcp")


# An address from earlier in which a browser and the core read two hosts ----------

# Stored earlier, and corrected: the core reads the same host in both. A browser reads another
# one in the first, so the page shows the switch off. The names are never looked up: those
# entries are switched off.
EARLIER = [
    (f"https://{HOST}./x", f"https://{HOST}/x", True),
    (f"https://{OTHER}\\@{HOST}/mcp", f"https://{HOST}/mcp", True),
    ("https://mcp.example.com./x", "https://mcp.example.com/x", False),
    ("https://a.example\\@b.example/mcp", "https://b.example/mcp", False),
]


@pytest.mark.parametrize(("earlier", "corrected", "enabled"), EARLIER)
@pytest.mark.parametrize("more", [{}, {"token": OTHER_TOKEN}, {"token": ""}, {"name": "Neu"}])
def test_what_was_allowed_for_an_unclear_address_ends_with_it(
    seen: Seen, earlier: str, corrected: str, enabled: bool, more: dict[str, Any]
) -> None:
    assert same_host(earlier, corrected) and not clear_address(earlier) and clear_address(corrected)
    store = Store(":memory:")
    old = store.add_mcp_server("Alt", earlier, "", enabled=enabled, allow_public=True)
    home = started(store, seen)
    entry = {"id": old.id}
    assert allowed(home, entry) == (True, None, set())

    # An old page sends no word about it, and neither does a new one that shows the switch off.
    moved = home.change(entry, url=corrected, **more)
    assert moved.status_code == 200 and moved.json()["url"] == corrected
    assert moved.json()["status"]["message"] == (NOT_LOCAL if enabled else "Ausgeschaltet.")
    assert allowed(home, entry) == (False, None, set())
    assert seen.take() == ([], [])

    # Only the owner's word for the corrected address allows it.
    change_entry(store, old.id, url=earlier, allow_public=True)
    again = home.change(entry, url=corrected, allow_public=True, **more)
    if "@" in earlier and more.get("token"):
        # Blocked like an address with a key, so the token it has by now does not go along.
        assert refused(again, TOKEN_NOT_NEW)
        again = home.change(entry, url=corrected, allow_public=True, token="synthetic-third")  # noqa: S106
    assert again.status_code == 200
    if enabled:
        assert allowed(home, entry) == (True, HOST, {HOST})
        assert seen.take() == ([corrected], [("allow", [HOST])])
    else:
        assert allowed(home, entry) == (True, None, set()) and seen.take() == ([], [])


# What is stored, and what is let through right now --------------------------------


def told(home: Home, entry: dict[str, Any]) -> tuple[str | None, str | None]:
    """The host a public address is allowed for as stored, and the one that is let through now."""
    [shown] = [one for one in home.client.get(ROUTE).json() if one["id"] == entry["id"]]
    return shown["allowed_host"], shown["public_host"]


def test_what_is_stored_is_told_apart_from_what_is_let_through(at_home: Home) -> None:
    entry = at_home.add(token=TOKEN, allow_public=True)
    assert told(at_home, entry) == (HOST, HOST)
    at_home.seen.take()

    # Switched off, nothing is let through, and what the owner allowed for this host is still said.
    assert at_home.change(entry, enabled=False).status_code == 200
    assert told(at_home, entry) == (HOST, None) and at_home.integrations.public_hosts() == set()
    # Another path or port on the same host keeps it, also while the entry is off.
    for address in (f"https://{HOST}/other", f"https://{HOST}:8443/other"):
        assert at_home.change(entry, url=address, token="").status_code == 200
        assert allowed(at_home, entry) == (True, None, set()) and told(at_home, entry) == (HOST, None)
    assert at_home.change(entry, enabled=True).status_code == 200
    assert told(at_home, entry) == (HOST, HOST)
    # Another host ends it, and nothing is said for that host.
    assert at_home.change(entry, url=THERE).status_code == 200
    assert told(at_home, entry) == (None, None)

    # Nothing allowed, or an address that names no host clearly: nothing is said.
    plain = at_home.add(name="Zuhause", url="http://192.168.1.30/mcp", enabled=False)
    assert told(at_home, plain) == (None, None)
    old = at_home.store.add_mcp_server("Alt", f"https://{HOST}./x", "", allow_public=True)
    assert told(at_home, {"id": old.id}) == (None, None)


def test_an_entry_pebbo_does_not_connect_to_keeps_what_was_allowed_for_its_host(at_home: Home) -> None:
    # As an earlier version stored it: the home's Home Assistant with the address for every entity.
    earlier = at_home.store.add_mcp_server("Home Assistant", f"https://{HOST}{ALL}", TOKEN, allow_public=True)
    set_home(at_home.store, earlier, True)
    entry = {"id": earlier.id}
    assert told(at_home, entry) == (HOST, None)

    # The correction on the same host keeps it, as it keeps the token.
    corrected = at_home.change(entry, url=f"https://{HOST}{ASSIST}")
    assert corrected.status_code == 200 and corrected.json()["status"]["message"] == UNREACHABLE
    assert allowed(at_home, entry) == (True, HOST, {HOST}) and told(at_home, entry) == (HOST, HOST)
    assert at_home.seen.take() == ([f"https://{HOST}{ASSIST}"], [("allow", [HOST])])


LONG, SHORT = "2001:db8:0:0:0:0:0:1", "2001:db8::1"


@pytest.mark.parametrize(
    ("written", "one"),
    [
        ("Mcp.Example.COM.", "mcp.example.com"),
        (HOST, HOST),
        (f"[{LONG}]", SHORT),
        ("2001:0DB8:0000::0001", SHORT),
        ("0:0:0:0:0:0:0:0", "::"),
        ("0:0:0:0:0:0:0:1", "::1"),
        ("1:0:0:0:0:0:0:0", "1::"),
        # The first of the longest runs, and never a single group, as a browser writes it.
        ("2001:db8:0:0:1:0:0:1", "2001:db8::1:0:0:1"),
        ("2001:0:0:1:0:0:0:1", "2001:0:0:1::1"),
        ("2001:db8:0:1:1:1:1:1", "2001:db8:0:1:1:1:1:1"),
        # Never in the notation with an IPv4 address in it, whatever the Python version prefers.
        ("::ffff:102:304", "::ffff:102:304"),
        ("fe80::1%eth0", "fe80::1%eth0"),
    ],
)
def test_a_host_has_one_spelling(written: str, one: str) -> None:
    assert host_name(written) == one


@pytest.mark.parametrize("enabled", [True, False])
def test_an_ipv6_host_is_the_same_however_it_is_written(at_home: Home, enabled: bool) -> None:
    assert same_host(f"https://[{LONG}]/mcp", f"https://[{SHORT.upper()}]:8443/other")
    assert not same_host(f"https://[{LONG}]/mcp", "https://[2001:db8::2]/mcp")
    entry = at_home.add(url=f"https://[{LONG}]/mcp", allow_public=True, enabled=enabled)
    # Said the way a browser writes it, so a page can compare it with what is typed.
    assert told(at_home, entry)[0] == SHORT

    for address in (
        f"https://[{SHORT}]/other",
        f"https://[{LONG}]:8443/mcp",
        f"https://[{SHORT.upper()}]/mcp",
    ):
        assert at_home.change(entry, url=address).status_code == 200
        assert at_home.store.mcp_server(entry["id"]).allow_public and told(at_home, entry)[0] == SHORT  # type: ignore[union-attr]
    assert at_home.change(entry, url="https://[2001:db8::2]/mcp").status_code == 200
    assert not at_home.store.mcp_server(entry["id"]).allow_public  # type: ignore[union-attr]
    assert told(at_home, entry) == (None, None)
