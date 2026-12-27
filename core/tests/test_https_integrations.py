"""Integrations over HTTPS: who gets the token, and what ends a connection for good.

Each stand-in runs on 127.0.0.1 with a certificate from an authority that exists for one test.
"""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from typing import Any

import httpcore2
import pytest
import truststore
from clients import change_entry
from mcp import Client
from mcp.types import INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND
from mcp_server import mcp_url
from starlette.types import ASGIApp, Receive, Scope, Send
from test_mcp import TOKEN, context, fake_home_assistant
from tls import Authority

from pebbo.setup import doctor
from pebbo.store import McpServer, Store
from pebbo.tools import mcp
from pebbo.tools.mcp import (
    NOT_LOCAL,
    REDIRECTED,
    TOKEN_REFUSED,
    UNTRUSTED,
    McpTools,
    local_anchors,
)
from pebbo.tools.registry import ToolRegistry, ToolResult

GREETING = "home_assistant_Greeting"


class StandIn:
    """Answers as Home Assistant and notes the token of every request it receives."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app
        self.tokens: list[str] = []
        self.status = 0
        self.location = ""
        self.error = 0  # The code of the JSON-RPC error that comes with the status.

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            self.tokens.append(headers.get(b"authorization", b"").decode())
            if self.status:
                location = [(b"location", self.location.encode())] if self.location else []
                answer, kind = b"", []
                if self.error:
                    asked = json.loads((await receive())["body"])
                    refusal = {"code": self.error, "message": "refused"}
                    answer = json.dumps({"jsonrpc": "2.0", "id": asked.get("id"), "error": refusal}).encode()
                    kind = [(b"content-type", b"application/json")]
                await send({"type": "http.response.start", "status": self.status, "headers": location + kind})
                await send({"type": "http.response.body", "body": answer})
                return
            scope = {**scope, "path": "/mcp", "raw_path": b"/mcp"}
        await self._app(scope, receive, send)


@dataclass
class Home:
    authority: Authority = field(default_factory=Authority)
    store: Store = field(default_factory=lambda: Store(":memory:"))
    registry: ToolRegistry = field(default_factory=ToolRegistry)

    def __post_init__(self) -> None:
        self.integrations = McpTools(self.store, self.registry)
        # What the stand-in proves itself with. Another certificate counts from its next connection on.
        self.tls = self.authority.server("127.0.0.1")
        self.asking = context(self.store, "owner")
        self.stand_in = StandIn(fake_home_assistant().streamable_http_app(stateless_http=True))

    def connect(self, url: str, token: str = TOKEN) -> McpServer:
        server = self.store.add_mcp_server("Home Assistant", url, token)
        asyncio.run(self.integrations.refresh_server(server.id))
        return server

    def state(self, server: McpServer) -> tuple[str, str]:
        status = self.integrations.status(server.id)
        return status.state, status.message

    def greet(self) -> bool:
        return self.ask().ok

    def ask(self) -> ToolResult:
        return asyncio.run(self.registry.call(GREETING, {}, self.asking))


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch) -> Home:
    home = Home()
    monkeypatch.setattr(mcp, "local_anchors", home.authority.trusted)
    return home


@contextmanager
def running(home: Home) -> Iterator[str]:
    with mcp_url(home.stand_in, home.tls) as url:
        yield url


def test_certificates_are_checked_by_openssl_with_what_this_computer_has() -> None:
    """What Pebbo uses outside the tests. ``truststore`` would let the system fetch certificates."""
    anchors = local_anchors()
    assert type(anchors) is ssl.SSLContext  # Not a class of ``truststore``, which derives from it.
    assert anchors.verify_mode is ssl.CERT_REQUIRED and anchors.check_hostname


@pytest.mark.parametrize("scheme", ["https", "http"])
def test_no_session_uses_truststore(home: Home, monkeypatch: pytest.MonkeyPatch, scheme: str) -> None:
    def never(*_given: Any, **_named: Any) -> None:
        pytest.fail("the system was asked to check a certificate")

    monkeypatch.setattr(truststore.SSLContext, "__new__", never)
    monkeypatch.setattr(truststore.SSLContext, "__init__", never)
    with mcp_url(home.stand_in, home.tls if scheme == "https" else None) as url:
        assert url.startswith(f"{scheme}://")
        server = home.connect(url, TOKEN if scheme == "https" else "")
        assert home.state(server) == ("connected", "") and home.greet()


def test_a_server_that_proves_its_name_is_connected(home: Home) -> None:
    with running(home) as url:
        server = home.connect(url)
        assert home.state(server) == ("connected", "")
        assert home.greet()
    assert set(home.stand_in.tokens) == {f"Bearer {TOKEN}"}


@pytest.mark.parametrize("wrong", ["name", "authority", "expired"])
def test_nothing_is_sent_to_a_server_that_does_not_prove_itself(home: Home, wrong: str) -> None:
    issuer = Authority("Another authority") if wrong == "authority" else home.authority
    issuer.certify(
        home.tls,
        "other.home.example" if wrong == "name" else "127.0.0.1",
        expired=wrong == "expired",
    )
    with running(home) as url:
        server = home.connect(url)
    assert home.state(server) == ("error", UNTRUSTED)
    assert home.stand_in.tokens == [] and home.registry.tools() == []


def test_a_name_does_not_vouch_for_the_ip_address_behind_it(home: Home) -> None:
    home.authority.certify(home.tls, "localhost")
    with running(home) as url:
        server = home.connect(url)
        assert home.state(server) == ("error", UNTRUSTED) and home.stand_in.tokens == []
        change_entry(home.store, server.id, url=url.replace("127.0.0.1", "localhost"))
        asyncio.run(home.integrations.refresh_server(server.id))
        assert home.state(server) == ("connected", "")


@pytest.mark.parametrize("scheme", ["https", "http"])
def test_a_name_that_moves_after_the_check_does_not_take_the_connection_along(
    home: Home, monkeypatch: pytest.MonkeyPatch, scheme: str
) -> None:
    """Pebbo connects to the address it checked, not to what a second lookup would find."""
    asked: list[str] = []
    look_up = socket.getaddrinfo

    def moving(host: Any, *args: Any, **named: Any) -> Any:
        name = host.decode() if isinstance(host, bytes) else host
        if name != "localhost":
            return look_up(host, *args, **named)
        asked.append(name)
        at = "127.0.0.1" if len(asked) == 1 else "8.8.8.8"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (at, args[0] if args else 0))]

    home.authority.certify(home.tls, "localhost")
    with mcp_url(home.stand_in, home.tls if scheme == "https" else None) as url:
        monkeypatch.setattr(socket, "getaddrinfo", moving)
        token = TOKEN if scheme == "https" else ""
        server = home.connect(url.replace("127.0.0.1", "localhost"), token)
        assert home.state(server) == ("connected", "") and asked == ["localhost"]
    assert set(home.stand_in.tokens) == {f"Bearer {token}" if token else ""}


def test_a_name_that_leads_to_this_home_still_has_to_be_proven(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The certificate stands for the address that Pebbo connects to, but not for the name."""
    look_up = socket.getaddrinfo

    def found(host: Any, *args: Any, **named: Any) -> Any:
        return look_up("127.0.0.1" if host in ("localhost", b"localhost") else host, *args, **named)

    monkeypatch.setattr(socket, "getaddrinfo", found)
    with running(home) as url:
        server = home.connect(url.replace("127.0.0.1", "localhost"))
        assert home.state(server) == ("error", UNTRUSTED) and home.stand_in.tokens == []


def test_a_certificate_that_changes_later_ends_the_connection_until_the_owner_acts(home: Home) -> None:
    with running(home) as url:
        server = home.connect(url)
        home.stand_in.tokens.clear()
        Authority("Another authority").certify(home.tls, "127.0.0.1")

        assert not home.greet()
        assert home.state(server) == ("error", UNTRUSTED)
        # The right certificate alone changes nothing: no command goes out before the owner acts.
        home.authority.certify(home.tls, "127.0.0.1")
        assert not home.greet()
        assert home.stand_in.tokens == []

        asyncio.run(home.integrations.refresh_server(server.id))
        assert home.state(server) == ("connected", "") and home.greet()


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("target", ["same host", "http", "other host"])
def test_no_redirect_is_followed(home: Home, status: int, target: str) -> None:
    other = StandIn(fake_home_assistant().streamable_http_app(stateless_http=True))
    tls = home.authority.server("127.0.0.1", "localhost")
    with running(home) as url, mcp_url(other, None if target == "http" else tls) as away:
        server = home.connect(url)
        home.stand_in.tokens.clear()
        home.stand_in.status = status
        home.stand_in.location = "/moved" if target == "same host" else away.replace("127.0.0.1", "localhost")

        assert not home.greet()

        # One request, answered with the redirect. The next command is not sent at all.
        assert home.state(server) == ("error", REDIRECTED)
        assert len(home.stand_in.tokens) == 1 and not home.greet()
        assert len(home.stand_in.tokens) == 1 and other.tokens == []

        asyncio.run(home.integrations.refresh_server(server.id))
        assert home.state(server) == ("error", REDIRECTED)
        assert len(home.stand_in.tokens) == 2 and other.tokens == []


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("error", [0, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS])
def test_a_token_refused_during_a_call_shows_at_once_and_is_not_sent_again(
    home: Home, status: int, error: int, language: str
) -> None:
    """Whether or not the server explains it with an error like the one for a single request."""
    home.asking.language = language
    with running(home) as url:
        server = home.connect(url)
        home.stand_in.tokens.clear()
        home.stand_in.status, home.stand_in.error = status, error

        asked = home.ask()
        expected = (
            "Home Assistant ist nicht mehr verbunden. Warum, steht im Kontrollzentrum."
            if language == "de"
            else "Home Assistant is no longer connected. The control centre says why."
        )
        assert (asked.ok, asked.say) == (False, expected)
        assert home.state(server) == ("error", TOKEN_REFUSED)
        sent = len(home.stand_in.tokens)
        assert not home.greet() and len(home.stand_in.tokens) == sent


def test_a_public_address_needs_the_owner_also_over_https(home: Home) -> None:
    server = home.connect("https://8.8.8.8/mcp")
    assert home.state(server) == ("error", NOT_LOCAL)


def test_doctor_names_a_certificate_and_a_redirect(home: Home) -> None:
    with running(home) as url:
        server = home.connect(url)
        assert asyncio.run(doctor._server(server)).status == "ok"
        home.stand_in.status, home.stand_in.location = 307, "/moved"
        assert "redirects to another address" in asyncio.run(doctor._server(server)).message
        home.stand_in.tokens.clear()
        home.authority.certify(home.tls, "other.home.example")
        item = asyncio.run(doctor._server(server))
    assert (item.status, home.stand_in.tokens) == ("error", [])
    assert "does not prove with its certificate" in item.message and "was not sent" in item.message


class Keeping(StandIn):
    """A server that keeps a session, which the MCP client ends with a ``DELETE``."""

    def __init__(self) -> None:
        super().__init__(fake_home_assistant().streamable_http_app())
        self.methods: list[str] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            self.methods.append(scope["method"])
        await super().__call__(scope, receive, send)


@pytest.mark.parametrize("status", [0, 401, 403])
def test_a_server_that_refuses_the_token_does_not_get_it_again(
    home: Home, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """Not even with the goodbye of the MCP client, which would carry it too."""
    server_side = home.stand_in = Keeping()
    list_tools = McpTools._list

    async def refused_now(client: Any, **named: Any) -> Any:
        server_side.status = status
        return await list_tools(client, **named)

    monkeypatch.setattr(McpTools, "_list", staticmethod(refused_now))
    with running(home) as url:
        server = home.connect(url)
        expected = ("error", TOKEN_REFUSED) if status else ("connected", "")
        assert home.state(server)[0] == expected[0] and (not status or home.state(server) == expected)
        assert ("DELETE" in server_side.methods) == (status == 0)


def test_a_wrong_certificate_counts_whatever_the_next_address_does(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Else Pebbo would take the server for one that is only away, and try again by itself."""
    with running(home) as url:
        port = int(url.split(":")[2].split("/")[0])
        leads_to(monkeypatch, ("127.0.0.1", port), ("::1", port, 0, 0))  # Nobody listens at the second.
        server = home.connect(url.replace("127.0.0.1", "localhost"))
        assert home.state(server) == ("error", UNTRUSTED) and home.stand_in.tokens == []


def leads_to(monkeypatch: pytest.MonkeyPatch, *found: tuple[Any, ...]) -> None:
    """The name ``localhost`` has these addresses."""
    look_up = socket.getaddrinfo

    def answer(host: Any, *args: Any, **named: Any) -> Any:
        if host not in ("localhost", b"localhost"):
            return look_up(host, *args, **named)
        families = [socket.AF_INET6 if ":" in address[0] else socket.AF_INET for address in found]
        return [
            (family, socket.SOCK_STREAM, 6, "", address)
            for family, address in zip(families, found, strict=True)
        ]

    monkeypatch.setattr(socket, "getaddrinfo", answer)


@pytest.mark.parametrize("first", ["hangs", "refuses"])
def test_another_address_of_the_same_name_is_tried_beside_one_that_does_not_answer(
    home: Home, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    connect, tried = httpcore2.AnyIOBackend.connect_tcp, []

    async def slow(self: Any, host: str, *args: Any, **named: Any) -> Any:
        tried.append(host)
        if host == "127.0.0.1":
            return await connect(self, host, *args, **named)
        if first == "hangs":
            await asyncio.Event().wait()
        raise httpcore2.ConnectError("refused")

    home.authority.certify(home.tls, "localhost")
    with running(home) as url:
        port = int(url.split(":")[2].split("/")[0])
        leads_to(monkeypatch, ("192.168.1.30", port), ("127.0.0.1", port))
        monkeypatch.setattr(httpcore2.AnyIOBackend, "connect_tcp", slow)
        started = time.monotonic()
        server = home.connect(url.replace("127.0.0.1", "localhost"))
        assert home.state(server) == ("connected", "") and time.monotonic() - started < 10
    assert tried[:2] == ["192.168.1.30", "127.0.0.1"]


class Stream(httpcore2.AsyncNetworkStream):
    closed = False

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.parametrize("cancelled", [False, True])
def test_no_connection_stays_open_that_nobody_uses(monkeypatch: pytest.MonkeyPatch, cancelled: bool) -> None:
    """Also if the caller gives up after one was chosen, while the others still end."""
    streams = {"10.0.0.1": Stream(), "10.0.0.2": Stream()}
    opened: list[str] = []

    async def connects(_self: Any, host: str, *_args: Any, **_named: Any) -> Any:
        if host == "10.0.0.1":  # Hangs, and is there after all when it should end.
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await asyncio.sleep(0.3)
        opened.append(host)
        return streams[host]

    async def connect() -> None:
        backend = mcp._AtHome("localhost", list(streams))
        connecting = asyncio.create_task(backend.connect_tcp("localhost", 443, 5))
        await asyncio.sleep(mcp._NEXT_ADDRESS_AFTER + 0.1)
        if cancelled:
            connecting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await connecting
            await asyncio.sleep(0.5)
        else:
            assert await connecting is streams["10.0.0.2"]

    monkeypatch.setattr(httpcore2.AnyIOBackend, "connect_tcp", connects)
    asyncio.run(connect())
    still_open = [host for host in opened if not streams[host].closed]
    assert "10.0.0.2" in opened and still_open == ([] if cancelled else ["10.0.0.2"])


@pytest.mark.parametrize("public", [False, True])
def test_a_session_given_up_during_the_handshake_leaves_no_connection(home: Home, public: bool) -> None:
    server = home.store.add_mcp_server("Stumm", "https://127.0.0.1:9/mcp", TOKEN, allow_public=public)

    async def give_up(port: int) -> None:
        async def attempt() -> None:
            async with mcp.open_session(replace(server, url=f"https://127.0.0.1:{port}/mcp")):
                pytest.fail("a session with a server that says nothing")

        attempting = asyncio.create_task(attempt())
        accepted, _ = await asyncio.to_thread(silent.accept)
        with accepted:
            accepted.settimeout(5)
            assert await asyncio.to_thread(accepted.recv, 1 << 16)  # The handshake has begun.
            attempting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await attempting
            with suppress(ConnectionResetError):
                assert await asyncio.to_thread(accepted.recv, 1) == b""

    with socket.create_server(("127.0.0.1", 0)) as silent:
        silent.settimeout(10)
        asyncio.run(give_up(silent.getsockname()[1]))


def test_an_address_keeps_the_network_interface_it_was_found_with(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    tried: list[str] = []

    async def refuses(_self: Any, host: str, *_args: Any, **_named: Any) -> Any:
        tried.append(host)
        raise httpcore2.ConnectError("refused")

    leads_to(monkeypatch, ("fe80::1", 443, 0, 7), ("192.168.1.30", 443))
    monkeypatch.setattr(httpcore2.AnyIOBackend, "connect_tcp", refuses)
    server = home.connect("https://localhost/mcp")
    assert home.state(server)[0] == "error"
    assert tried == ["192.168.1.30", "fe80::1%7"]


def test_an_entry_that_changed_before_the_start_is_not_even_looked_up(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[Any] = []

    async def look_up(host: str, port: int) -> list[Any]:
        asked.append(host)
        return []

    async def attempt(server: McpServer) -> None:
        with mcp.only_while(lambda: False):
            async with mcp.open_session(server):
                pytest.fail("a session with an entry that is gone")

    monkeypatch.setattr(mcp, "_look_up", look_up)
    with pytest.raises(mcp.EntryChanged):
        asyncio.run(attempt(home.store.add_mcp_server("Weg", "https://localhost/mcp", TOKEN)))
    assert asked == []


@pytest.mark.parametrize("after", ["list", "call"])
def test_a_replaced_token_does_not_say_goodbye(
    home: Home, monkeypatch: pytest.MonkeyPatch, after: str
) -> None:
    """The MCP client ends its session with a request of its own, which would carry the earlier one."""
    server_side = home.stand_in = Keeping()

    def replace_it() -> None:
        [entry] = home.store.mcp_servers()
        home.store.update_mcp_server(entry.id, shown=entry.url, token="synthetic-new")  # noqa: S106
        server_side.tokens.clear()

    with running(home) as url:
        if after == "call":
            home.connect(url)
            call_tool = Client.call_tool

            async def called(client: Any, *given: Any, **named: Any) -> Any:
                result = await call_tool(client, *given, **named)
                replace_it()
                return result

            monkeypatch.setattr(Client, "call_tool", called)
            server_side.methods.clear()
            assert home.greet()  # What had arrived still counts.
        else:
            list_tools = McpTools._list

            async def listed(client: Any, **named: Any) -> Any:
                found = await list_tools(client, **named)
                replace_it()
                return found

            monkeypatch.setattr(McpTools, "_list", staticmethod(listed))
            home.connect(url)
        assert "POST" in server_side.methods and "DELETE" not in server_side.methods
        assert server_side.tokens == []


@pytest.mark.parametrize("moment", ["look-up", "certificate"])
def test_a_token_changed_on_the_way_is_not_sent_any_more(
    home: Home, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    """Setup is a program of its own and may store another one while Pebbo connects."""
    changed: list[str] = []

    def change() -> None:
        if not changed:
            [entry] = home.store.mcp_servers()
            changed.append(entry.url)
            home.store.update_mcp_server(entry.id, shown=entry.url, token="synthetic-new")  # noqa: S106

    look_up = socket.getaddrinfo

    def found(*args: Any, **named: Any) -> Any:
        change()
        return look_up(*args, **named)

    if moment == "look-up":
        monkeypatch.setattr(socket, "getaddrinfo", found)
    else:
        home.tls.sni_callback = lambda *_shown: change()
    with running(home) as url:
        server = home.connect(url)
        assert changed == [url] and home.stand_in.tokens == []
        assert home.integrations.status(server.id).away  # So Pebbo comes back by itself.
        assert asyncio.run(home.integrations.refresh_server(server.id)).state == "connected"
        assert set(home.stand_in.tokens) == {"Bearer synthetic-new"}
