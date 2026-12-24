"""What a real browser does with the home stack's policy, with stand-ins for both services.

Runs only when ``PEBBO_TEST_BROWSER`` names a Chromium program, for example the
``chrome-headless-shell`` that Playwright installs. Pebbo downloads none. The browser gets an
empty profile in a temporary folder, resolves no name, and its proxy is a stand-in on
loopback that notes and refuses every request, so nothing it tries can leave the computer.
"""

from __future__ import annotations

import itertools
import json
import os
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import pytest
from home_pages import Answer, Outside, StandIn, gateway
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import ClientConnection, connect

from pebbo.homestack.container.gateway import Origins

PROGRAM = os.environ.get("PEBBO_TEST_BROWSER", "")
pytestmark = pytest.mark.skipif(not PROGRAM, reason="PEBBO_TEST_BROWSER names no browser")

# Each entry makes the browser ask for the host of the same name in one more way.
WAYS: dict[str, str] = {
    "fetch": "fetch(at('fetch'), {mode: 'no-cors'}).catch(() => {})",
    "xhr": "const x = new XMLHttpRequest(); x.open('GET', at('xhr')); x.send()",
    "beacon": "navigator.sendBeacon(at('beacon'), 'x')",
    "eventsource": "new EventSource(at('eventsource'))",
    "websocket": "new WebSocket(at('websocket').replace('http', 'ws'))",
    "image": "new Image().src = at('image')",
    "stylesheet": "add('link', {rel: 'stylesheet', href: at('stylesheet')})",
    "background": "document.body.style.backgroundImage = `url(${at('background')})`",
    "font": "new FontFace('Outside', `url(${at('font')})`).load().catch(() => {})",
    "script": "add('script', {src: at('script')})",
    "module": "import(at('module')).catch(() => {})",
    "worker": "new Worker(URL.createObjectURL(new Blob([`importScripts('${at('worker')}')`])))",
    "worker-fetch": (
        "new Worker(URL.createObjectURL(new Blob([`fetch('${at('worker-fetch')}', {mode: 'no-cors'})`])))"
    ),
    "audio": "new Audio(at('audio')).load()",
    "video": "add('video', {src: at('video'), preload: 'auto'})",
    "frame": "add('iframe', {src: at('frame')})",
    "object": "add('object', {data: at('object')})",
    "embed": "add('embed', {src: at('embed')})",
    "form": (
        "add('iframe', {name: 'target'});"
        "add('form', {action: at('form'), method: 'post', target: 'target'}).submit()"
    ),
    "prefetch": "add('link', {rel: 'prefetch', href: at('prefetch')})",
    "preload": "add('link', {rel: 'preload', as: 'image', href: at('preload')})",
    "redirect": "fetch('/redirect?to=' + at('redirect'), {mode: 'no-cors'}).catch(() => {})",
    "frame-redirect": "add('iframe', {src: '/redirect?to=' + at('frame-redirect')})",
    "refresh": "add('iframe', {src: '/refresh?to=' + at('refresh')})",
    "ping": "add('a', {href: '#', ping: at('ping')}).click()",
    "window": "window.open(at('window'))",
    "link": "add('a', {href: at('link'), target: '_blank'}).click()",
    "bare-window": "add('iframe', {}).contentWindow.open(at('bare-window'))",
    # A service's own policy that wants to hear what it stopped, or would have stopped.
    "report": "add('iframe', {src: '/policy?to=' + at('report')})",
    "report-only": "add('iframe', {src: '/policy-report-only?to=' + at('report-only')})",
}
# Leading the frame itself away. One each, because it ends the page.
DEPARTURES: dict[str, str] = {
    "location": "location.href = at('location')",
    "replace": "location.replace(at('replace'))",
    "own-link": "const a = add('a', {href: at('own-link')}); a.onclick = null; a.click()",
    "own-form": "add('form', {action: at('own-form')}).submit()",
    "top": "try { window.top.location = at('top') } catch {}",
}
HELPERS = """
const at = (name) => `http://${name}.outside.invalid/`;
const add = (tag, values) => {
  const element = Object.assign(document.createElement(tag), values);
  for (const name of ['ping', 'as']) if (values[name]) element.setAttribute(name, values[name]);
  document.body.append(element);
  return element;
};
"""


def _pages(request: BaseHTTPRequestHandler) -> Answer | None:
    path, _, query = request.path.partition("?")
    target = query.removeprefix("to=")
    html = {"Content-Type": "text/html"}
    if path == "/redirect":
        return 302, {"Location": target}, b""
    if path == "/refresh":
        return 200, html, f'<meta http-equiv="refresh" content="0; url={target}">'.encode()
    if path in ("/policy", "/policy-report-only"):
        name = "Content-Security-Policy" + ("-Report-Only" if path.endswith("only") else "")
        return 200, {**html, name: f"img-src 'none'; report-uri {target}"}, b'<img src="/image.svg">'
    if path == "/image.svg":
        return 200, {"Content-Type": "image/svg+xml"}, b'<svg xmlns="http://www.w3.org/2000/svg"/>'
    if path == "/module.js":
        return 200, {"Content-Type": "text/javascript"}, b"export const value = 7;"
    if path == "/sound.wav":
        size = 800
        header = b"RIFF" + (36 + size).to_bytes(4, "little") + b"WAVEfmt " + (16).to_bytes(4, "little")
        header += b"\x01\x00\x01\x00\x40\x1f\x00\x00\x40\x1f\x00\x00\x01\x00\x08\x00data"
        return 200, {"Content-Type": "audio/wav"}, header + size.to_bytes(4, "little") + b"\x80" * size
    if path == "/closing":
        return 200, html, b"<script>window.close()</script>"
    if path in ("/", "/page", "/login"):
        body = f"<!doctype html><html><head><title>stand-in</title></head><body>{path}</body></html>"
        return 200, html, body.encode()
    return None


class Browser:
    """A headless Chromium, driven over its DevTools connection on loopback."""

    def __init__(self, connection: ClientConnection) -> None:
        self._connection = connection
        self._numbers = itertools.count(1)
        self.sessions: dict[str, tuple[str, str]] = {}
        self.contexts: dict[tuple[str, str], int] = {}
        self("Target.setDiscoverTargets", discover=True)

    def __call__(self, method: str, session: str = "", **parameters: Any) -> dict[str, Any]:
        number = next(self._numbers)
        message = {"id": number, "method": method, "params": parameters}
        self._connection.send(json.dumps({**message, **({"sessionId": session} if session else {})}))
        while True:
            answer = json.loads(self._connection.recv(20))
            if answer.get("id") == number:
                if "error" in answer:
                    raise RuntimeError(f"{method}: {answer['error']['message']}")
                result: dict[str, Any] = answer["result"]
                return result

    def open(self, address: str) -> str:
        target = self("Target.createTarget", url="about:blank")["targetId"]
        session: str = self("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
        self("Page.enable", session)
        self("Page.navigate", session, url=address)
        return session

    def windows(self) -> int:
        return sum(info["type"] == "page" for info in self("Target.getTargets")["targetInfos"])

    def frames(self, session: str) -> list[dict[str, Any]]:
        """Every frame of a window, the window first."""
        found, waiting = [], [self("Page.getFrameTree", session)["frameTree"]]
        while waiting:
            tree = waiting.pop(0)
            found.append(tree["frame"])
            waiting += tree.get("childFrames", [])
        return found

    def run(self, session: str, script: str, frame: str = "") -> Any:
        """Run a script in a window, or in the page's own world of one of its frames."""
        extra: dict[str, Any] = {}
        if frame:
            # The page's own world, not an isolated one: the script stands in for the page's code.
            owner = self("DOM.getFrameOwner", session, frameId=frame)
            document = self("DOM.describeNode", session, backendNodeId=owner["backendNodeId"], pierce=True)
            node = document["node"]["contentDocument"]["backendNodeId"]
            object_id = self("DOM.resolveNode", session, backendNodeId=node)["object"]["objectId"]
            answer = self(
                "Runtime.callFunctionOn",
                session,
                objectId=object_id,
                functionDeclaration=f"async function() {{ {script} }}",
                awaitPromise=True,
                returnByValue=True,
                userGesture=True,
            )
        else:
            extra = {"awaitPromise": True, "returnByValue": True, "userGesture": True}
            answer = self("Runtime.evaluate", session, expression=f"(async () => {{ {script} }})()", **extra)
        if "exceptionDetails" in answer:
            raise RuntimeError(json.dumps(answer["exceptionDetails"])[:600])
        return answer["result"].get("value")


def until[Value](look: Callable[[], Value], seconds: float = 10) -> Value:
    """Wait for something that a browser does in its own time. Returns the last look."""
    end = time.monotonic() + seconds
    while not (found := look()) and time.monotonic() < end:
        time.sleep(0.05)
    return found


def _noted(note: Path) -> list[str]:
    """Where the browser listens for its driver, once it has written both lines."""
    try:
        lines = note.read_text(encoding="utf-8").splitlines()
    except OSError:  # Not there yet, or still being written.
        return []
    return lines if len(lines) == 2 else []


@contextmanager
def _browser(folder: Path, outside: Outside) -> Iterator[Browser]:
    command = [
        PROGRAM,
        "--headless",
        "--remote-debugging-port=0",
        f"--user-data-dir={folder}",
        # Every name ends at the stand-in, and none is looked up.
        f"--proxy-server=http://127.0.0.1:{outside.port}",
        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-default-apps",
        "--disable-domain-reliability",
        "--disable-sync",
        "--metrics-recording-only",
        "--no-first-run",
        # One process per page, so that a frame can be reached through its window.
        "--disable-site-isolation-trials",
        "--disable-features=IsolateOrigins,site-per-process",
        "--lang=en",
        "about:blank",
    ]
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
    try:
        port, path = until(lambda: _noted(folder / "DevToolsActivePort"), 30)
        with connect(f"ws://127.0.0.1:{port}{path}", proxy=None, max_size=None) as connection:
            running = Browser(connection)
            try:
                yield running
            finally:
                with suppress(ConnectionClosed):  # It may be gone before it answers.
                    running("Browser.close")
                with suppress(subprocess.TimeoutExpired):
                    process.wait(20)
    finally:
        process.kill()  # Does nothing if it has ended.
        process.wait(20)


@pytest.fixture
def outside() -> Iterator[Outside]:
    recorder = Outside()
    yield recorder
    recorder.close()


@pytest.fixture
def browser(tmp_path: Path, outside: Outside) -> Iterator[Browser]:
    with _browser(tmp_path / "profile", outside) as running:
        yield running


@pytest.fixture
def stand_ins() -> Iterator[tuple[StandIn, StandIn]]:
    both = StandIn(_pages), StandIn(_pages)
    yield both
    for service in both:
        service.close()


@pytest.fixture
def origins(stand_ins: tuple[StandIn, StandIn]) -> Iterator[Origins]:
    with gateway(stand_ins[0].port, stand_ins[1].port) as running:
        yield running


def _hosts(names: Any) -> set[str]:
    return {f"{name}.outside.invalid" for name in names}


def _framed(browser: Browser, session: str, origin: str) -> str:
    """The frame of the local page that shows a service, once it has loaded."""

    def look() -> str:
        for frame in browser.frames(session)[1:]:
            if frame["url"].startswith(origin):
                ready = "return document.readyState === 'complete' && !!document.body"
                if browser.run(session, ready, frame["id"]):
                    return str(frame["id"])
        return ""

    found = until(look)
    assert found, browser.frames(session)
    return found


def test_without_the_gateway_every_way_out_is_noticed(
    browser: Browser, outside: Outside, stand_ins: tuple[StandIn, StandIn]
) -> None:
    """The control: the same page without the policy. A way that is not seen here proves nothing below."""
    address = f"http://127.0.0.1:{stand_ins[0].port}/page"
    session = browser.open(address)
    until(lambda: browser.run(session, "return document.title") == "stand-in")
    for script in WAYS.values():
        browser.run(session, HELPERS + script)
    for script in DEPARTURES.values():
        other = browser.open(address)
        until(lambda other=other: browser.run(other, "return document.title") == "stand-in")  # type: ignore[misc]
        browser.run(other, HELPERS + script)
    until(lambda: outside.hosts >= _hosts([*WAYS, *DEPARTURES]))
    assert _hosts([*WAYS, *DEPARTURES]) - outside.hosts == set()


@pytest.mark.parametrize("guard", [True, False], ids=["complete", "policies-alone"])
def test_a_page_in_the_local_page_reaches_nothing_outside(
    browser: Browser, outside: Outside, stand_ins: tuple[StandIn, StandIn], guard: bool
) -> None:
    with gateway(stand_ins[0].port, stand_ins[1].port, guard=guard) as origins:
        _try_everything(browser, origins, guard)
    assert (outside.connections, outside.hosts) == (0, set())


def _try_everything(browser: Browser, origins: Origins, guard: bool) -> None:
    for origin in origins.services.values():
        # Opened by itself, as a bookmark or a typed address would.
        session = browser.open(f"{origin}/page")
        frame = _framed(browser, session, origin)
        assert browser.frames(session)[0]["url"] == f"{origins.page}/"
        windows = browser.windows()
        for script in WAYS.values():
            browser.run(session, HELPERS + script, frame)
        for script in DEPARTURES.values():
            other = browser.open(f"{origin}/page")
            windows += 1
            browser.run(other, HELPERS + script, _framed(browser, other, origin))
        time.sleep(2)  # As long as the control needs for all of them, and more.
        assert browser.windows() == windows
        # The local page itself is still there and says what was stopped.
        listed = browser.run(
            session, "return [...document.querySelectorAll('#hosts li')].map((item) => item.textContent)"
        )
        if guard:
            assert _hosts({"fetch", "websocket", "image", "script", "frame"}) <= set(listed)


def test_what_the_services_need_still_works(browser: Browser, origins: Origins) -> None:
    session = browser.open(f"{origins.home_assistant}/page?view=1")
    frame = _framed(browser, session, origins.home_assistant)
    result = browser.run(
        session,
        f"const other = '{origins.music_assistant}';"
        """
        const loaded = (element, event) => new Promise((resolve) => {
          element.addEventListener(event, () => resolve(true));
          element.addEventListener('error', () => resolve(false));
        });
        const image = (src) => { const it = new Image(); it.src = src; return loaded(it, 'load'); };
        const socket = new WebSocket(location.origin.replace('http', 'ws') + '/api/websocket');
        const sound = new Audio('/sound.wav');
        const add = (tag, values) => document.body.append(Object.assign(document.createElement(tag), values));
        add('style', {textContent: 'body { margin: 7px }'});
        add('script', {textContent: 'window.inline = true'});
        localStorage.setItem('token', 'synthetic');
        return {
          address: location.pathname + location.search,
          socket: await new Promise((resolve) => {
            socket.onmessage = (event) => resolve(event.data);
            socket.onerror = () => resolve('failed');
          }),
          fetched: (await fetch('/page')).status,
          posted: (await fetch('/page', {method: 'POST', body: 'x'.repeat(200000)})).status,
          module: (await import('/module.js')).value,
          image: await image('/image.svg'),
          cover: await image(other + '/image.svg'),
          sound: await loaded(sound, 'canplaythrough'),
          played: await sound.play().then(() => true, () => false),
          style: getComputedStyle(document.body).marginTop,
          inline: window.inline,
          compiled: new Function('return 7')(),
          worker: await new Promise((resolve) => {
            const worker = new Worker(URL.createObjectURL(new Blob(['postMessage(7)'])));
            worker.onmessage = (event) => resolve(event.data);
          }),
          stored: localStorage.getItem('token'),
          direct: typeof RTCPeerConnection,
        };
        """,
        frame,
    )
    assert result == {
        "address": "/page?view=1",
        "socket": "hello",
        "fetched": 200,
        "posted": 200,
        "module": 7,
        "image": True,
        "cover": True,
        "sound": True,
        "played": True,
        "style": "7px",
        "inline": True,
        "compiled": 7,
        "worker": 7,
        "stored": "synthetic",
        "direct": "undefined",
    }
    assert browser.run(session, "return document.getElementById('count').textContent") == "0"


def test_linking_goes_to_the_other_service_and_back(browser: Browser, origins: Origins) -> None:
    """Home Assistant opens Music Assistant's sign-in in a window, which ends at Home Assistant."""
    session = browser.open(origins.home_assistant)
    home = _framed(browser, session, origins.home_assistant)
    shown = "return [...document.querySelectorAll('iframe')].find((frame) => !frame.hidden).id"
    assert browser.run(session, shown) == "home-assistant"
    browser.run(session, "window.kept = 7", home)
    browser.run(session, f"window.open('{origins.music_assistant}/login?return_url=x')", home)
    music = _framed(browser, session, f"{origins.music_assistant}/login")
    assert browser.run(session, shown) == "music-assistant"
    browser.run(session, f"location.href = '{origins.home_assistant}/closing?code=x'", music)
    assert until(lambda: browser.run(session, shown) == "home-assistant")
    # The page that waits for the result was never left.
    assert browser.run(session, "return window.kept", home) == 7
    _framed(browser, session, f"{origins.music_assistant}/")
    assert "code=x" not in browser.frames(session)[0]["url"]
    assert browser.windows() == 2


@pytest.mark.parametrize("modifiers", [0, 2])  # None, and the control key for a new window.
@pytest.mark.parametrize("button", ["left", "middle"])
def test_a_link_that_leads_outside_is_named_and_not_followed(
    browser: Browser, outside: Outside, origins: Origins, button: str, modifiers: int
) -> None:
    session = browser.open(origins.home_assistant)
    frame = _framed(browser, session, origins.home_assistant)
    script = "add('a', {href: at('typed'), textContent: 'x', style: 'position:fixed;inset:0;font-size:40em'})"
    browser.run(session, HELPERS + script, frame)
    windows = browser.windows()
    for kind in ("mousePressed", "mouseReleased"):
        place = {"x": 300, "y": 300, "button": button, "clickCount": 1, "modifiers": modifiers}
        browser("Input.dispatchMouseEvent", session, type=kind, **place)
    notice = "return document.getElementById('notice').textContent"
    assert until(lambda: browser.run(session, notice)).endswith("not opened: typed.outside.invalid")
    time.sleep(0.5)
    assert browser.windows() == windows
    assert (outside.connections, outside.hosts) == (0, set())


def test_the_local_page_can_be_used_without_seeing_it(browser: Browser, origins: Origins) -> None:
    session = browser.open(origins.page)
    _framed(browser, session, origins.home_assistant)
    browser("Accessibility.enable", session)
    nodes = browser("Accessibility.getFullAXTree", session)["nodes"]
    found = {
        (node["role"]["value"], node.get("name", {}).get("value", "")) for node in nodes if "role" in node
    }
    assert {
        ("heading", "Home administration"),
        ("navigation", "Services"),
        ("button", "Home Assistant"),
        ("button", "Music Assistant"),
        ("button", "Back to its start page"),
        ("Iframe", "Home Assistant"),
    } <= found
    # By keyboard: the second button, and the frame behind it.
    browser.run(session, "document.querySelector('[data-show=music-assistant]').focus()")
    for kind in ("keyDown", "keyUp"):
        browser(
            "Input.dispatchKeyEvent",
            session,
            type=kind,
            key="Enter",
            code="Enter",
            text="\r",
            windowsVirtualKeyCode=13,
        )
    _framed(browser, session, origins.music_assistant)
    current = "return document.querySelector('[aria-current]').textContent"
    assert browser.run(session, current) == "Music Assistant"
