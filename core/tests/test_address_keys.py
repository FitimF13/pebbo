"""A part before the ``@`` or after ``?`` or ``#`` can be a key: no request, and nobody sees it."""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import pytest
from clients import local_client
from fastapi.testclient import TestClient
from loguru import logger
from mcp_server import https_url, mcp_url, trusted
from test_assist_address import wait_for_status
from test_backup import clean_process, data_dir, database, password_file, target
from test_encrypted_only import answer_someone, approve, command, read_the_devices, run_the_routine
from test_last_check import House as Household
from test_last_check import Watched, approved_routine, house
from test_mcp import fake_home_assistant
from test_reconnect import Clock, settle
from test_restore import cli, into, release

from pebbo.__main__ import main
from pebbo.app import create_app
from pebbo.integrations_api import MOVED, PART_NOT_STORED, TOKEN_NOT_NEW, TOKEN_STAYS
from pebbo.setup import doctor
from pebbo.store import McpServer, Store
from pebbo.tools import mcp
from pebbo.tools.mcp import CLEARTEXT, PART_BLOCKED, McpTools, corrected, keeps_back, set_home
from pebbo.tools.registry import ToolRegistry

__all__ = ["clean_process", "cli", "data_dir", "database", "house", "into"]
__all__ += ["password_file", "target"]

KEY = "synthetic-key-77"
ROUTE = "/api/control/integrations"
# The name of a key is up to the server, so none of these can be told from a harmless setting.
PARTS = [f"?token={KEY}", f"?api_key={KEY}", f"?view={KEY}", f"?{KEY}", f"#{KEY}", f"?set=1#{KEY}"]
# A user name or a password, also one with a character that cuts the address short.
LOGINS = [f"{KEY}@", f"alex:{KEY}@", f":{KEY}@", f"alex:x@{KEY}@"]
LOGINS += [f"alex:{KEY}{cut}x@" for cut in "/?#\\"] + [f"alex:1{cut}{KEY}@" for cut in "?#"]
ONE_OF_EACH = [f"?token={KEY}", f"alex:{KEY}@"]


def holding(url: str, part: str) -> str:
    """An address with a part that can be a key, at the place where such a part stands."""
    return url.replace("://", f"://{part}", 1) if part.endswith("@") else url + part


def as_shown(url: str, part: str) -> str:
    if part.endswith("@") and ("?" in part or "#" in part):
        return f"{url.partition('://')[0]}://…"  # Nobody can tell where the login ends.
    return holding(url, "…@" if part.endswith("@") else f"{part[0]}…")


class Server:
    """An MCP server that notes each request, and answers ``/mcp`` with a status if it is told to."""

    def __init__(self) -> None:
        self.app = fake_home_assistant().streamable_http_app(stateless_http=True, json_response=True)
        self.status, self.location = 0, ""
        self.requests: list[tuple[str, str]] = []

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            self.requests.append((scope["path"], scope["query_string"].decode()))
            if self.status and scope["path"] == "/mcp":
                headers = [(b"location", f"{self.location}?{self.requests[-1][1]}".encode())]
                await send({"type": "http.response.start", "status": self.status, "headers": headers})
                await send({"type": "http.response.body", "body": b""})
                return
            scope = {**scope, "path": "/mcp", "raw_path": b"/mcp"}
        await self.app(scope, receive, send)


@pytest.fixture
def server() -> Server:
    return Server()


@pytest.fixture
def lines() -> Iterator[list[str]]:
    said: list[str] = []
    number = logger.add(lambda line: said.append(str(line)), level="DEBUG")
    yield said
    logger.remove(number)


def as_earlier(store: Store, server_id: int, url: str) -> None:
    """Give an entry an address as an earlier version stored it: changing it now would move the entry."""
    with store._db as db:
        db.execute("UPDATE mcp_servers SET url = ? WHERE id = ?", (url, server_id))


def stored(url: str, token: str = "") -> tuple[Store, TestClient]:
    """An entry as an earlier version stored it, and the control centre's API."""
    store = Store(":memory:")
    store.add_mcp_server("Werkstatt", url, token)
    return store, local_client(create_app(store=store))


@contextmanager
def serving(server: Any, scheme: str) -> Iterator[str]:
    with trusted(), (mcp_url if scheme == "http" else https_url)(server) as url:
        yield url


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("part", PARTS + LOGINS)
def test_an_earlier_entry_gets_no_request(
    server: Server, lines: list[str], monkeypatch: pytest.MonkeyPatch, scheme: str, part: str
) -> None:
    """Not at the start, after a restart, by hand, from doctor or after another change to it."""
    looked_up: list[Any] = []
    with serving(server, scheme) as url:
        store, client = stored(holding(url, part))
        [before] = store.mcp_servers()
        monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **_: looked_up.append(args))
        said = []
        for _start in range(2):
            with local_client(create_app(store=store)) as started:
                [entry] = wait_for_status(started)
            said.append(json.dumps(entry, ensure_ascii=False))
            assert (entry["status"]["state"], entry["status"]["message"]) == ("error", PART_BLOCKED)
            assert entry["url"] == as_shown(url, part) and entry["public_host"] is None
        said.append(client.post(f"{ROUTE}/1/refresh").text)
        item = asyncio.run(doctor._server(before))
        assert item.status == "error" and "is blocked" in item.message and "access token" in item.fix
        assert store.mcp_servers() == [before]
        said.append(client.patch(f"{ROUTE}/1", json={"shown": entry["url"], "allow_public": True}).text)
        [public] = store.mcp_servers()
        assert public.allow_public and mcp.public_host(public) is None and mcp.home_name(public) is None
        said.append(asyncio.run(doctor._server(public)).message)
    assert server.requests == [] and looked_up == []
    assert KEY not in "".join([*said, item.message, item.fix, *lines])


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("part", ONE_OF_EACH)
@pytest.mark.parametrize("way", [read_the_devices, answer_someone, command, approve, run_the_routine])
def test_nothing_that_uses_its_tools_reaches_it(
    house: Household, way: Callable[[Household], None], part: str, scheme: str
) -> None:
    """Its tools are even listed, so each way is tried as far as it goes."""
    if way is approve:
        house.held()
    elif way is run_the_routine:
        approved_routine(house)
    there = Watched(fake_home_assistant().streamable_http_app(stateless_http=True, json_response=True))
    with serving(there, scheme) as url:
        as_earlier(house.store, house.server.id, holding(url, part))
        way(house)
    assert there.requests == 0 and house.stored().url == holding(url, part)


def test_the_rule_is_the_same_for_every_scheme_and_name() -> None:
    for part in PARTS + LOGINS:
        for scheme in ("http", "https"):
            assert keeps_back(holding(f"{scheme}://home.example.net/mcp", part), False)
            assert KEY not in mcp.shown_address(holding(f"{scheme}://home.example.net/mcp", part))
    # A key behind an ``@`` in an address nobody can read, with and without a scheme.
    for where in ("host", "ho_st", "host:x", "host:8123", "alex:x"):
        for cut in ("?token=abc", "#abc", "?a=b#c"):
            for scheme in ("https://", " https://", "HTTP://", ""):
                broken = f"{scheme}{where}{cut}@{KEY}"
                assert keeps_back(broken, False) and KEY not in mcp.shown_address(broken), broken
    # The path is the owner's own: nothing tells a key in it from a name.
    for plain in ("", "?", "#", "?#", "/@scope/server", "/alex@home", f"/{KEY}"):
        assert not keeps_back(f"https://home.example.net/mcp{plain}", True)


def test_a_token_in_its_field_keeps_its_own_message(server: Server) -> None:
    with mcp_url(server) as url:
        _store, client = stored(url, "synthetic-token")
        assert client.post(f"{ROUTE}/1/refresh").json()["status"]["message"] == CLEARTEXT
        _store, client = stored(f"{url}?")  # Nothing after it, so nothing to hide.
        shown = client.post(f"{ROUTE}/1/refresh").json()
        assert (shown["status"]["state"], shown["url"]) == ("connected", f"{url}?")


@pytest.mark.parametrize("part", ["?token=x", "#x", "x@", "alex:x@"])
def test_an_earlier_refusal_or_outage_brings_no_attempt(server: Server, part: str) -> None:
    """The status is the one from before the update, the entry the one that was refused then."""
    clock, store = Clock(), Store(":memory:")
    with serving(server, "https") as url:
        entry = store.add_mcp_server("Werkstatt", holding(url, part), "")
        tools = McpTools(store, ToolRegistry(), sleep=clock.sleep)

        async def scene() -> None:
            tools._status[entry.id] = mcp.ServerStatus("error", mcp.UNREACHABLE, away=True)
            tools._running = True
            tools._retry_later(entry.id)
            await settle()
            await clock.passes()
            await settle()
            assert tools.status(entry.id).message == PART_BLOCKED and clock.waiting == 0
            tools.stop()

        asyncio.run(scene())
    assert server.requests == []


@pytest.mark.parametrize("part", ONE_OF_EACH)
def test_correcting_the_address_takes_nothing_along(part: str) -> None:
    """No token, no key, no word for the home, and no path that counts as the same server."""
    every, assist = "https://127.0.0.1:9/api/mcp", "https://127.0.0.1:9/api/mcp/assist"
    assert corrected(every, assist) and not corrected(holding(every, part), assist)
    store, client = stored(holding(every, part), "synthetic-token")
    set_home(store, store.mcp_servers()[0], True)
    shown = client.get(ROUTE).json()[0]["url"]

    def move(**body: Any) -> Any:
        return client.patch(f"{ROUTE}/1", json={"shown": shown, "url": assist, **body})

    assert (move().status_code, move().json()["detail"]) == (400, TOKEN_STAYS)
    for old in ("synthetic-token", KEY):
        assert (move(token=old).status_code, move(token=old).json()["detail"]) == (400, TOKEN_NOT_NEW)
    assert store.mcp_servers()[0].url == holding(every, part)

    moved = move(token="synthetic-new")  # noqa: S106
    assert moved.status_code == 200 and not moved.json()["home_assistant"]
    [entry] = store.mcp_servers()
    assert (entry.url, entry.token) == (assist, "synthetic-new")


@pytest.mark.parametrize("part", ONE_OF_EACH)
def test_a_corrected_entry_without_a_token_has_none(server: Server, part: str) -> None:
    with serving(server, "https") as url:
        store, client = stored(holding(url, part))
        moved = client.patch(f"{ROUTE}/1", json={"shown": as_shown(url, part), "url": url}).json()
    assert moved["status"]["state"] == "connected" and not moved["has_token"]
    assert store.mcp_servers()[0].token == "" and {query for _path, query in server.requests} == {""}


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("part", PARTS + LOGINS)
def test_no_new_address_of_this_kind_is_stored(server: Server, scheme: str, part: str) -> None:
    address = f"{scheme}://127.0.0.1:9/mcp"
    store, client = stored(address)
    for body in ({}, {"token": "synthetic-token"}, {"allow_public": True}, {"home_assistant": True}):
        added = client.post(ROUTE, json={"name": "Neu", "url": holding(address, part), **body})
        changed = client.patch(f"{ROUTE}/1", json={"shown": address, "url": holding(address, part), **body})
        for answer in (added, changed):
            assert (answer.status_code, answer.json()["detail"]) == (400, PART_NOT_STORED)
            assert KEY not in answer.text
    assert [(entry.url, entry.token) for entry in store.mcp_servers()] == [(address, "")]


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("part", ONE_OF_EACH)
def test_an_earlier_entry_can_be_changed_without_its_hidden_part(part: str, scheme: str) -> None:
    address = f"{scheme}://127.0.0.1:9/mcp"
    store, client = stored(holding(address, part), "synthetic-token")
    [shown] = [entry["url"] for entry in client.get(ROUTE).json()]
    assert shown == as_shown(address, part)

    def change(**body: Any) -> McpServer:
        answer = client.patch(f"{ROUTE}/1", json={"shown": shown, **body})
        assert answer.status_code == 200 and KEY not in answer.text, answer.text
        return store.mcp_servers()[0]

    assert change(name="Garage").name == "Garage"
    assert change(permission="owner").permission == "owner"
    assert change(enabled=False).enabled is False
    # The address field as the page shows it is no new address, also beside another change.
    assert change(url=shown, allow_public=True).allow_public is True
    assert change(token="").token == ""
    again = client.patch(f"{ROUTE}/1", json={"shown": shown, "token": "synthetic-new"})
    assert (again.status_code, again.json()["detail"]) == (400, PART_NOT_STORED)
    assert store.mcp_servers()[0].url == holding(address, part)

    for seen in (None, address, f"{address}?token=other", holding(address, "alex:other@")):
        answer = client.patch(f"{ROUTE}/1", json={"shown": seen, "name": "Neu"})
        assert (answer.status_code, answer.json()["detail"]) == (409, MOVED)
        assert client.request("DELETE", f"{ROUTE}/1", json={"shown": seen}).status_code == 409

    assert change(url="https://127.0.0.1:9/mcp", token="synthetic-new").url == "https://127.0.0.1:9/mcp"  # noqa: S106
    store.update_mcp_server(1, shown="https://127.0.0.1:9/mcp", url=holding(address, part), had_token=True)
    assert client.request("DELETE", f"{ROUTE}/1", json={"shown": shown}).status_code == 204
    assert store.mcp_servers() == []


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("part", [*ONE_OF_EACH, f"alex:{KEY}/x@"])
def test_reports_and_a_restore_do_not_repeat_it(
    server: Server,
    database: Path,
    data_dir: Path,
    target: Path,
    into: Path,
    cli: Any,
    capsys: Any,
    part: str,
    scheme: str,
) -> None:
    said: list[str] = []
    with serving(server, scheme) as url:
        address = holding(url, part)
        with closing(Store(database)) as store:
            store.add_person("Sam", "owner")
            store.add_mcp_server("Home Assistant", address, "")
        for extra in ([], ["--json"]):
            main(["doctor", *extra, "--data-dir", str(data_dir)])
            printed = capsys.readouterr()
            said += [printed.out, printed.err]
        for given in (address, "https://127.0.0.1:9/api/mcp/assist"):
            assert main(["setup", "--data-dir", str(data_dir), "--home-assistant-url", given]) == 2
            printed = capsys.readouterr()
            said += [printed.out, printed.err]
        assert "is blocked" in said[-1] + said[-2]
        said.append(json.dumps(cli("create", target, "--data-dir", data_dir)))
        said.append(json.dumps(cli("restore", target, "--into", into)))
        _code, review = cli("review", "--data-dir", into)
        said.append(json.dumps(review))
        [message] = [item["message"] for item in review["items"] if item["id"] == "integration-1"]
        assert "does not connect to it: its address has a part before the @ or after ? or #" in message
        said.append(json.dumps(release(cli, into)))
        for _start in range(2):
            with (
                closing(Store(into / "pebbo.sqlite3")) as restored,
                local_client(create_app(store=restored)) as client,
            ):
                [entry] = wait_for_status(client)
                assert restored.mcp_servers()[0].url == address
            assert (entry["status"]["state"], entry["status"]["message"]) == ("error", PART_BLOCKED)
            said.append(json.dumps(entry))
    assert server.requests == []
    assert [text for text in said if KEY in text] == []
