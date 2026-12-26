"""Integrations over HTTPS: who gets the token, and what ends a connection for good.

Each stand-in runs on 127.0.0.1 with a certificate from an authority that exists for one test.
"""

from __future__ import annotations

import asyncio
import json
import ssl
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest
import truststore
from clients import change_entry
from mcp.types import INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND
from mcp_server import mcp_url
from starlette.types import ASGIApp, Receive, Scope, Send
from test_mcp import TOKEN, context, fake_home_assistant
from tls import Authority

from pebbo.setup import doctor
from pebbo.store import McpServer, Store
from pebbo.tools import mcp
from pebbo.tools.mcp import (
    LOST,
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
        assert (asked.ok, asked.say) == (False, LOST[language].format(name="Home Assistant"))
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
