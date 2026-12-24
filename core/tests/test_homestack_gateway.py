"""The home stack's gateway over HTTP: what it adds to an answer, passes on and refuses.

What a real browser makes of it is in ``test_homestack_browser.py``.
"""

from __future__ import annotations

import asyncio
import gzip
import http.client
import socket
from collections.abc import Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlsplit

import pytest
from home_pages import Answer, StandIn, gateway
from ports import silent_port

from pebbo.homestack import browser, layout
from pebbo.homestack.container import gateway as script
from pebbo.homestack.container.gateway import HOME_ASSISTANT, MUSIC_ASSISTANT, Origins

GUARD = b'<script src="/.pebbo/guard.js"></script>'
DOCUMENT = b"<!doctype html><html><head><title>x</title></head><body>" + b"y" * 200_000 + b"</body></html>"
HTML = {"Content-Type": "text/html; charset=utf-8"}


def _pages(request: BaseHTTPRequestHandler) -> Answer | None:
    path, _, query = request.path.partition("?")
    answers: dict[str, Answer] = {
        "/page": (200, {**HTML, "X-Frame-Options": "SAMEORIGIN", "ETag": "x"}, DOCUMENT),
        "/chunked": (200, {**HTML, "Transfer-Encoding": "chunked"}, DOCUMENT),
        "/packed": (200, {**HTML, "Content-Encoding": "gzip"}, gzip.compress(DOCUMENT)),
        "/redirect": (302, {"Location": query}, b""),
        "/data": (
            200,
            {
                "Content-Type": "application/json",
                "Link": "<https://outside.invalid>; rel=preconnect",
                "Content-Security-Policy": (
                    "report-uri https://outside.invalid/a; sandbox; Report-To outside, "
                    "img-src 'self';report-uri /b https://outside.invalid/c"
                ),
                "Content-Security-Policy-Report-Only": "img-src 'none'; report-uri https://outside.invalid/",
                "Permissions-Policy": "geolocation=*",
            },
            b"{}",
        ),
        "/missing": (404, HTML, b"nothing"),
    }
    return answers.get(path)


@pytest.fixture
def home() -> Iterator[StandIn]:
    service = StandIn(_pages)
    yield service
    service.close()


@pytest.fixture
def origins(home: StandIn) -> Iterator[Origins]:
    with gateway(home.port, home.port) as running:
        yield running


def test_the_gateway_keeps_its_ports_during_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    async def start(self: script.Gateway, host: str, page: int, ports: dict[str, int]) -> None:
        for port in (page, *ports.values()):
            with socket.socket() as second, pytest.raises(OSError):
                second.bind((host, port))
        raise TimeoutError

    monkeypatch.setattr(script.Gateway, "listen", start)
    with pytest.raises(TimeoutError), gateway(silent_port(), silent_port()):
        pytest.fail("the gateway never started")


def ask(
    address: str,
    path: str,
    headers: dict[str, str] | None = None,
    method: str = "GET",
    body: bytes | None = None,
) -> tuple[int, http.client.HTTPMessage, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", urlsplit(address).port or 0, timeout=10)
    try:
        connection.request(method, path, body, headers or {})
        answer = connection.getresponse()
        return answer.status, answer.headers, answer.read()
    finally:
        connection.close()


def raw(address: str, data: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", urlsplit(address).port or 0), 10) as connection:
        connection.sendall(data)
        received = b""
        while piece := connection.recv(65536):
            received += piece
        return received


def policy(headers: http.client.HTTPMessage) -> dict[str, str]:
    (text,) = headers.get_all("Content-Security-Policy") or []
    return {name: value for name, _, value in (part.partition(" ") for part in text.split("; "))}


def test_every_answer_of_a_service_limits_a_page_to_this_gateway(origins: Origins) -> None:
    local = {"'self'", "'none'", "'unsafe-inline'", "'unsafe-eval'", "data:", "blob:"}
    for name, address in origins.services.items():
        (other,) = set(origins.services.values()) - {address}
        for path in ("/page", "/missing", "/redirect?/page", "/.pebbo/guard.js"):
            _, headers, _ = ask(address, path, {"Sec-Fetch-Dest": "iframe"})
            sources = policy(headers)
            assert sources["default-src"] == "'self' data: blob:", (name, path)
            assert sources["connect-src"] == f"'self' {address.replace('http', 'ws')} data: blob:"
            assert sources["frame-ancestors"] == f"'self' {origins.page} {other}"
            named = {source for value in sources.values() for source in value.split()} - local
            assert named == {address.replace("http", "ws"), origins.page, other}
            assert "geolocation=()" in headers["Permissions-Policy"]
            assert headers["X-Frame-Options"] is None


def test_the_local_page_holds_its_frames_to_the_two_services(origins: Origins) -> None:
    status, headers, body = ask(origins.page, "/")
    assert status == 200
    assert policy(headers) == {
        "default-src": "'none'",
        "script-src": "'self'",
        "style-src": "'self'",
        "img-src": "data:",
        "frame-src": f"{origins.home_assistant} {origins.music_assistant}",
        "base-uri": "'none'",
        "form-action": "'none'",
        "frame-ancestors": "'none'",
    }
    assert body.count(b"<iframe") == body.count(b'sandbox="allow-scripts allow-same-origin') == 2
    assert b"allow-popups" not in body.replace(b"No allow-popups", b"")
    assert b"allow-top-navigation" not in body.replace(b"no allow-top-navigation", b"")
    for path in ("/page.js", "/page.css"):
        status, headers, body = ask(origins.page, path)
        assert (status, b"__" in body) == (200, False)
        assert policy(headers)["default-src"] == "'none'"
    assert ask(origins.page, "/other")[0] == 404
    assert ask(origins.page, "/../gateway.py")[0] == 404
    assert ask(origins.page, "/", method="POST")[0] == 405


@pytest.mark.parametrize("headers", [{"Sec-Fetch-Dest": "document"}, {"Accept": "text/html,*/*"}])
def test_a_browser_that_opens_a_service_is_sent_to_the_local_page(
    home: StandIn, origins: Origins, headers: dict[str, str]
) -> None:
    for name, address in origins.services.items():
        status, answer, _ = ask(address, "/page?code=1", headers)
        assert (status, answer["Location"]) == (303, f"{origins.page}/#{name}/page?code=1")
    assert home.seen == []


@pytest.mark.parametrize("path", ["/page", "/chunked"])
def test_a_framed_page_gets_the_script_before_anything_else(
    home: StandIn, origins: Origins, path: str
) -> None:
    asked = {"Sec-Fetch-Dest": "iframe", "Accept-Encoding": "gzip, br", "If-None-Match": "x"}
    status, headers, body = ask(origins.home_assistant, path, asked)
    assert (status, body) == (200, DOCUMENT.replace(b"<head>", b"<head>" + GUARD))
    assert (headers["ETag"], headers["Cache-Control"]) == (None, "no-store")
    _, _, seen, _ = home.seen[-1]
    assert (seen["accept-encoding"], seen.get("if-none-match")) == ("identity", None)
    script_text = ask(origins.home_assistant, "/.pebbo/guard.js")[2]
    assert origins.page.encode() in script_text and b"__" not in script_text


def test_a_page_the_gateway_cannot_read_is_not_shown(origins: Origins) -> None:
    status, _, body = ask(origins.home_assistant, "/packed", {"Sec-Fetch-Dest": "iframe"})
    assert (status, body) == (502, b"This page came in a form Pebbo cannot check.")


def test_programs_get_the_answer_as_the_service_sent_it(home: StandIn, origins: Origins) -> None:
    status, headers, body = ask(origins.home_assistant, "/packed", {"Authorization": "Bearer synthetic"})
    assert (status, gzip.decompress(body), headers["Content-Encoding"]) == (200, DOCUMENT, "gzip")
    assert home.seen[-1][2]["authorization"] == "Bearer synthetic"
    sent = b"z" * 300_000
    assert ask(origins.home_assistant, "/data", method="POST", body=sent)[0] == 200
    assert (home.seen[-1][0], home.seen[-1][3]) == ("POST", sent)
    assert ask(origins.home_assistant, "/page", method="HEAD")[2] == b""
    _, headers, _ = ask(origins.home_assistant, "/data")
    # A policy of the service stays and applies as well. What would contact a host does not.
    assert (headers.get_all("Content-Security-Policy") or [])[0] == "; sandbox;, img-src 'self';"
    assert headers["Content-Security-Policy-Report-Only"] is None
    assert "outside" not in str(headers)
    assert len(headers.get_all("Content-Security-Policy") or []) == 2
    assert headers["Link"] is None
    assert "geolocation=()" in (headers["Permissions-Policy"] or "")


def test_a_websocket_is_passed_through(home: StandIn, origins: Origins) -> None:
    host = urlsplit(origins.home_assistant).netloc
    head = (
        f"GET /api/websocket HTTP/1.1\r\nHost: {host}\r\n"
        "Connection: keep-alive, Upgrade\r\nUpgrade: websocket\r\n"
        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\nx"
    )
    answer = raw(origins.home_assistant, head.encode())
    assert answer.startswith(b"HTTP/1.1 101 ") and answer.endswith(b"\r\n\r\n\x81\x05hello")
    assert b"Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n" in answer
    assert home.seen[-1][2]["connection"] == "Upgrade"


@pytest.mark.parametrize(
    ("location", "outside"),
    [
        ("/page", False),
        ("setup?return_url=https://outside.invalid", False),
        ("?x=1", False),
        ("{home}/page", False),
        ("{music}/login", False),
        ("https://outside.invalid/", True),
        ("//outside.invalid/", True),
        ("\\\\outside.invalid/", True),
        ("/\t/outside.invalid/", True),
        ("http://127.0.0.1/", True),
        ("http://127.0.0.1:1@outside.invalid/", True),
        ("{home}@outside.invalid/", True),
        ("{home}.outside.invalid/", True),
        ("app://open", True),
        ("http://[", True),
    ],
)
def test_only_redirects_within_the_gateway_are_passed_on(
    origins: Origins, location: str, outside: bool
) -> None:
    location = location.format(home=origins.home_assistant, music=origins.music_assistant)
    assert script.leads_outside(location, origins) is outside
    if "\t" not in location:
        status, headers, _ = ask(origins.home_assistant, f"/redirect?{location}")
        assert (status, headers["Location"]) == ((403, None) if outside else (302, location))


def test_localhost_is_led_to_the_one_address_the_policies_name(home: StandIn, origins: Origins) -> None:
    by_name = {"Host": origins.page.removeprefix("http://").replace("127.0.0.1", "LocalHost")}
    for method in ("GET", "HEAD"):
        status, headers, _ = ask(origins.page, "/?x=1", by_name, method)
        assert (status, headers["Location"]) == (303, f"{origins.page}/?x=1")
        assert policy(headers)["frame-ancestors"] == "'none'"
    assert ask(origins.page, "/", by_name, "POST")[0] == 405
    # A service opened by that name leads to the same page. A program may use the name.
    by_name = {"Host": origins.home_assistant.removeprefix("http://").replace("127.0.0.1", "localhost")}
    status, headers, _ = ask(origins.home_assistant, "/page", {**by_name, "Sec-Fetch-Dest": "document"})
    assert (status, headers["Location"]) == (303, f"{origins.page}/#home-assistant/page")
    assert home.seen == []
    assert ask(origins.home_assistant, "/data", by_name)[0] == 200


@pytest.mark.parametrize(
    "host", ["outside.invalid:{port}", "localhost.outside.invalid:{port}", "127.0.0.1", "127.0.0.1:1", ""]
)
def test_no_other_name_is_answered(home: StandIn, origins: Origins, host: str) -> None:
    for address in (origins.page, *origins.services.values()):
        named = {"Host": host.format(port=urlsplit(address).port)}
        for place in ("document", "iframe", "empty"):
            status, headers, body = ask(address, "/page", {**named, "Sec-Fetch-Dest": place})
            assert (status, headers["Location"]) == (421, None)
            assert body == f"Pebbo answers here only as {address}.".encode()
    assert raw(origins.home_assistant, b"GET /page HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 421 ")
    assert home.seen == []


def test_no_service_worker_takes_over_a_page(home: StandIn, origins: Origins) -> None:
    status, _, _ = ask(origins.music_assistant, "/sw.js", {"Service-Worker": "script"})
    assert (status, home.seen) == (403, [])


@pytest.mark.parametrize(
    "request_text",
    [
        "GET http://outside.invalid/ HTTP/1.1\r\nHost: x\r\n\r\n",
        "CONNECT outside.invalid:443 HTTP/1.1\r\n\r\n",
        "GET /page HTTP/2.0\r\n\r\n",
        "GET /page\r\n\r\n",
        "nonsense\r\n\r\n",
        "POST /data HTTP/1.1\r\nContent-Length: 1\r\nContent-Length: 2\r\n\r\nxx",
        "POST /data HTTP/1.1\r\nContent-Length: 1\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
        "GET /page HTTP/1.1\r\nBad Name: x\r\n\r\n",
        "GET /page HTTP/1.1\r\nX: " + "x" * 70_000 + "\r\n\r\n",
    ],
)
def test_it_is_no_proxy_and_passes_on_nothing_unclear(
    home: StandIn, origins: Origins, request_text: str
) -> None:
    try:
        answer = raw(origins.home_assistant, request_text.encode())
    except ConnectionError:
        answer = b"HTTP/1.1 400 "  # Closed before everything was read, which Windows calls a reset.
    assert answer.startswith(b"HTTP/1.1 400 ")
    assert home.seen == []


def test_a_service_that_does_not_answer_is_named() -> None:
    port = silent_port()
    with gateway(port, port) as origins:
        status, headers, body = ask(origins.home_assistant, "/page", {"Sec-Fetch-Dest": "iframe"})
        assert (status, body) == (502, b"This service does not answer.")
        assert policy(headers)["default-src"] == "'self' data: blob:"


def test_the_script_goes_in_front_whatever_a_page_looks_like() -> None:
    assert (
        script.with_guard(b'<HTML><Head lang="de"><script>')
        == b'<HTML><Head lang="de">' + GUARD + b"<script>"
    )
    assert script.with_guard(b"<!DOCTYPE html><p>") == b"<!DOCTYPE html>" + GUARD + b"<p>"
    assert script.with_guard(b"<header>") == GUARD + b"<header>"
    assert script.with_guard(b"") == GUARD


def test_the_command_line(capsys: pytest.CaptureFixture[str]) -> None:
    assert script.parse_listener("8124:18124") == (8124, 18124)
    assert script.parse_service(HOME_ASSISTANT, "8123:18123=sandbox:8123") == (
        8123,
        script.Service(HOME_ASSISTANT, 18123, "sandbox", 8123),
    )
    assert script.parse_service(MUSIC_ASSISTANT, "8095=sandbox:8095")[1].public_port == 8095
    complete = ["--local-page", "8124", "--home-assistant", "8123=a:1", "--music-assistant", "8095=a:1"]
    for wrong in (
        [],
        complete[:4],
        ["--probe"],
        ["--probe", "x"],
        [*complete, "extra"],
        [*complete[:3], "8123", *complete[4:]],
        [*complete[:3], "0=a:1", *complete[4:]],
        [*complete[:3], "8123=:1", *complete[4:]],
    ):
        assert script.main(wrong) == 2, wrong
    assert "gateway.py:" in capsys.readouterr().err


def test_the_probe_wants_every_port(home: StandIn) -> None:
    async def scenario() -> tuple[bool, bool]:
        open_port = ("127.0.0.1", home.port)
        port = silent_port()
        return await script.probe([open_port]), await script.probe([open_port, ("127.0.0.1", port)])

    assert asyncio.run(scenario()) == (True, False)


# --- the check for pebbo doctor ---


def _settings(monkeypatch: pytest.MonkeyPatch, page: str, home: str, music: str) -> layout.Settings:
    ports = [urlsplit(address).port or 0 for address in (page, home, music)]
    monkeypatch.setattr(browser, "MUSIC_ASSISTANT_PORT", ports[2])
    return layout.Settings(port=ports[1], page_port=ports[0])


def test_the_check_finds_the_policy_of_a_running_gateway(
    monkeypatch: pytest.MonkeyPatch, origins: Origins
) -> None:
    settings = _settings(monkeypatch, origins.page, origins.home_assistant, origins.music_assistant)
    assert browser.problems(settings) == []


def test_the_check_notices_a_policy_of_another_version(
    monkeypatch: pytest.MonkeyPatch, origins: Origins
) -> None:
    settings = _settings(monkeypatch, origins.page, origins.home_assistant, origins.music_assistant)
    current = script.service_headers
    monkeypatch.setattr(
        browser, "service_headers", lambda *known: {**current(*known), "Permissions-Policy": "geolocation=()"}
    )
    assert browser.problems(settings) == [
        "Home Assistant's pages do not carry this version's Permissions-Policy.",
        "Music Assistant's pages do not carry this version's Permissions-Policy.",
    ]


def test_the_check_notices_services_without_the_gateway(
    monkeypatch: pytest.MonkeyPatch, home: StandIn
) -> None:
    with gateway(home.port, home.port) as origins:
        direct = f"http://127.0.0.1:{home.port}"
        settings = _settings(monkeypatch, origins.page, direct, origins.music_assistant)
        found = browser.problems(settings)
    # The two others name another address for Home Assistant than the one that was asked.
    assert "Home Assistant opens in a browser outside the local page." in found
    lacking = "this version's Content-Security-Policy and Permissions-Policy."
    assert f"Home Assistant's pages do not carry {lacking}" in found
    (gone,) = browser.problems(replace(settings, page_port=silent_port()))
    assert gone.startswith("The local page or a service does not answer a browser (")
