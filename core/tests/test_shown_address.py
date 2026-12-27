"""What the owner decides about an integration counts for the address they saw (decision 198).

An entry keeps its number when its address changes. A page that is still open, or a setup that read the
entry before, must not give the next server a token, rights or the word that it is the home's.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from clients import change_entry, change_shown, local_client, remove_shown
from test_assist_address import (
    ASSIST,
    OTHER_TOKEN,
    ROUTE,
    StandIn,
    elsewhere,
    home,
    stand_ins,
    store,
    stored,
)
from test_mcp import TOKEN

from pebbo.app import create_app
from pebbo.integrations_api import MOVED
from pebbo.setup import home as setup_home
from pebbo.store import AddressChanged, Store

__all__ = ["elsewhere", "home", "stand_ins", "store"]

LATE_TOKEN = "synthetic-token-for-the-first-address"  # noqa: S105 (a fake token)

LATE: list[dict[str, Any]] = [
    {"token": LATE_TOKEN},
    {"token": ""},
    {"permission": "everyone"},
    {"enabled": True},
    {"enabled": False},
    {"home_assistant": True},
    {"allow_public": True},
    {"url": "@", "token": LATE_TOKEN},
    {"name": "Falsch"},
    {},  # Remove the entry.
]


@pytest.mark.parametrize("change", LATE, ids=lambda change: "-".join(change) or "remove")
@pytest.mark.parametrize("page", ["of the first address", "from before this rule", "at the last moment"])
def test_an_open_page_changes_nothing_at_the_next_address(
    store: Store,
    home: StandIn,
    elsewhere: StandIn,
    change: dict[str, Any],
    page: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = local_client(create_app(store=store))
    first = home.url(ASSIST)
    entry = client.post(ROUTE, json={"name": "Zuhause", "url": first, "token": TOKEN, "home_assistant": True})
    path = f"{ROUTE}/{entry.json()['id']}"
    body = {name: first if value == "@" else value for name, value in change.items()}

    def move() -> None:
        change_entry(store, entry.json()["id"], url=elsewhere.url(ASSIST), token=OTHER_TOKEN)

    if page == "at the last moment":
        # The other page is faster: between the check and the write of this one.
        name = "update_mcp_server" if change else "remove_mcp_server"
        write = getattr(store, name)

        def overtaken(*arguments: Any, **options: Any) -> Any:
            monkeypatch.undo()
            move()
            return write(*arguments, **options)

        monkeypatch.setattr(store, name, overtaken)
    else:
        moved = {"url": elsewhere.url(ASSIST), "token": OTHER_TOKEN}
        assert change_shown(client, path, moved).json()["status"]["state"] == "connected"
    before = stored(store, entry.json()["id"])
    home.take_bearers(), elsewhere.take_bearers()

    shown = {} if page == "from before this rule" else {"shown": first}
    # A page from before this rule removes an entry without any body.
    sent = {**shown, **body} or None
    late = client.request("PATCH" if change else "DELETE", path, json=sent)
    assert (late.status_code, late.json()["detail"]) == (409, MOVED)
    after = stored(store, entry.json()["id"])
    if page == "at the last moment":
        server = after[0]
        assert server is not None and (server.url, server.token) == (elsewhere.url(ASSIST), OTHER_TOKEN)
        assert (server.name, server.permission, server.enabled) == ("Zuhause", "household", True)
        assert not server.allow_public
    else:
        assert after == before
    [now] = client.get(ROUTE).json()
    assert not now["home_assistant"]
    # Not a single request, neither to the new address nor to the old one.
    assert elsewhere.take_bearers() == [] and home.take_bearers() == []

    # The page that shows the new address can change it.
    assert change_shown(client, path, {"home_assistant": True}).json()["home_assistant"]
    assert remove_shown(client, path).status_code == 204 and client.get(ROUTE).json() == []
    assert remove_shown(client, path).status_code == 404


@pytest.mark.parametrize("given", [LATE_TOKEN, None])
@pytest.mark.parametrize("meanwhile", ["moved", "removed"])
def test_setup_gives_nothing_to_an_entry_that_changed_meanwhile(
    store: Store, home: StandIn, elsewhere: StandIn, given: str | None, meanwhile: str
) -> None:
    first = home.url(ASSIST)
    server = store.add_mcp_server("Zuhause", first, TOKEN)
    status, _, change = setup_home.connect(store.mcp_servers(), first, given)
    assert status == "changed" and change is not None  # A new token, or only the word.
    if meanwhile == "moved":
        change_entry(store, server.id, url=elsewhere.url(ASSIST), token=OTHER_TOKEN)
    else:
        store.remove_mcp_server(server.id)
    before = stored(store, server.id)
    with pytest.raises(setup_home.SetupError, match="changed or removed"):
        change(store)
    assert stored(store, server.id) == before and before[1] == ""
    assert elsewhere.take_bearers() == [] and home.take_bearers() == []


def test_the_store_compares_in_the_write_itself(store: Store) -> None:
    server = store.add_mcp_server("Zuhause", "https://home.test/mcp", TOKEN)
    for shown in ("https://home.test", "https://HOME.test/mcp", ""):
        with pytest.raises(AddressChanged):
            store.update_mcp_server(server.id, token=LATE_TOKEN, shown=shown)
        with pytest.raises(AddressChanged):
            store.remove_mcp_server(server.id, shown=shown)
    with pytest.raises(AddressChanged):
        store.update_mcp_server(server.id + 1, token=LATE_TOKEN, shown=server.url)
    assert store.mcp_servers() == [server]


def test_a_token_stored_meanwhile_does_not_move_to_another_address(store: Store) -> None:
    """The page saw no token, so it said nothing about one."""
    server = store.add_mcp_server("Zuhause", "https://home.test/mcp", "")
    store.update_mcp_server(server.id, token=LATE_TOKEN, shown=server.url)
    with pytest.raises(AddressChanged):
        store.update_mcp_server(server.id, url="https://other.test/mcp", shown=server.url)
    [entry] = store.mcp_servers()
    assert (entry.url, entry.token) == (server.url, LATE_TOKEN)


@pytest.mark.parametrize("way", ["setup", "page"])
def test_a_new_entry_and_its_word_are_stored_together_or_not_at_all(
    store: Store, home: StandIn, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    client = local_client(create_app(store=store))
    url = home.url(ASSIST)

    def add() -> None:
        if way == "page":
            body = {"name": "Zuhause", "url": url, "token": TOKEN, "home_assistant": True}
            assert client.post(ROUTE, json=body).json()["home_assistant"]
            return
        _, _, change = setup_home.connect(store.mcp_servers(), url, TOKEN)
        assert change is not None
        change(store)

    def busy(*_arguments: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as fails:
        for module in ("pebbo.approvals.storage", "pebbo.integrations_api"):
            fails.setattr(f"{module}.change_home", busy)
        with pytest.raises(sqlite3.OperationalError):
            add()
    assert store.mcp_servers() == []
    add()
    [entry] = store.mcp_servers()
    assert entry.url == url and stored(store, entry.id)[1] != ""


@pytest.mark.parametrize("new", [True, False])
def test_setup_changes_a_database_from_before_the_approvals(tmp_path: Path, new: bool) -> None:
    """Nothing in the test itself creates their tables, as on the first start of a newer Pebbo."""
    path = tmp_path / "pebbo.sqlite3"
    first, second = Store(path), "https://home.test/api/mcp"
    if not new:
        first.add_mcp_server("Home Assistant", second, TOKEN)
    _, _, change = setup_home.connect(first.mcp_servers(), second, OTHER_TOKEN)
    assert change is not None and setup_home.saved_homes(path) == {}
    change(first)
    [entry] = first.mcp_servers()
    first.close()
    assert entry.token == OTHER_TOKEN and list(setup_home.saved_homes(path)) == [entry.id]


def test_setup_stores_the_address_and_the_word_together_or_not_at_all(
    store: Store, home: StandIn, elsewhere: StandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = store.add_mcp_server("Home Assistant", home.url(ASSIST), TOKEN)
    before = stored(store, server.id)

    def move() -> None:
        _, _, change = setup_home.connect(store.mcp_servers(), elsewhere.url(ASSIST), OTHER_TOKEN)
        assert change is not None
        change(store)

    def busy(*_arguments: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as fails:
        fails.setattr("pebbo.approvals.storage.change_home", busy)
        with pytest.raises(sqlite3.OperationalError):
            move()
    assert stored(store, server.id) == before
    move()
    entry, word = stored(store, server.id)
    assert entry is not None and entry.url == elsewhere.url(ASSIST) and word != ""
