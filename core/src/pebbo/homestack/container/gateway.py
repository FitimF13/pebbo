"""The home stack's gateway container: the only way from a browser to the two services.

It accepts connections on the ports Docker publishes on this computer's loopback address. Two
of them lead to Home Assistant and Music Assistant inside the sealed network, the third is
Pebbo's own local page, which shows the two in frames.

A browser is a program of the computer, outside the sealed network, so what a page makes it
request has to be limited in the page itself. The gateway therefore

* adds a policy to every answer of the two services that lets a page load and contact only
  this gateway's own addresses,
* answers under its own address only. ``localhost`` is led to that address, because the
  policies name no other, and a request under any other name is refused,
* gives a page of the two services to a frame of the local page only. Opened by itself, a
  browser is sent to the local page, whose own policy keeps the frames on the two services,
* puts a small script in front of each page, which takes away direct connections (WebRTC) and
  tells the local page about links and refused requests.

``docs/home-stack.md`` says what that covers and what it does not. The gateway opens
connections only to the targets on its command line, resolves no other name, takes no address
from a request, and never writes one to its log: addresses can contain sign-in codes.

    gateway.py --local-page PORT[:PUBLIC] --home-assistant PORT[:PUBLIC]=HOST:PORT
               --music-assistant PORT[:PUBLIC]=HOST:PORT
    gateway.py --probe HOST:PORT [HOST:PORT ...]      exit 0 if every target accepts a connection

``PORT`` is where the gateway listens, ``PUBLIC`` the port a browser uses for it.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import re
import signal
import sys
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

CONNECT_TIMEOUT = 10.0
PROBE_TIMEOUT = 3.0
# How long a client may take to send the head of its request.
HEAD_TIMEOUT = 30.0
CHUNK = 64 * 1024
MAX_HEAD = 64 * 1024
MAX_CONNECTIONS = 256

LOOPBACK = "127.0.0.1"
HOME_ASSISTANT, MUSIC_ASSISTANT = "home-assistant", "music-assistant"
FILES = Path(__file__).with_name("browser")
# Below this path the two services' addresses serve Pebbo's own script.
GUARD_PATH = "/.pebbo/guard.js"
PAGE_FILES = {
    "/": ("page.html", "text/html; charset=utf-8"),
    "/page.css": ("page.css", "text/css; charset=utf-8"),
    "/page.js": ("page.js", "text/javascript; charset=utf-8"),
}
FRAMES = ("iframe", "frame")

_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
# Belong to one connection and are not passed on. The gateway sets its own.
_CONNECTION_HEADERS = {"connection", "keep-alive", "proxy-connection", "proxy-authorization", "te", "upgrade"}
# Answer headers that make a browser contact a host without asking the policy, and the older
# frame rule that the policy replaces.
_REFUSED_HEADERS = {
    "link",
    "report-to",
    "reporting-endpoints",
    "nel",
    "alt-svc",
    "x-frame-options",
    "content-security-policy-report-only",  # Stops nothing, only reports.
}
# Where a policy of a service would have a browser send reports. No policy limits that.
_REPORTING = re.compile(r"(^|[;,])\s*report-(?:uri|to)(?=[\s;,]|$)[^;,]*", re.IGNORECASE)
# Describe the page as the service sent it, not with Pebbo's script in it.
_BODY_HEADERS = {
    "content-length",
    "transfer-encoding",
    "trailer",
    "etag",
    "last-modified",
    "accept-ranges",
    "cache-control",
    "expires",
}

Headers = list[tuple[str, str]]


class Malformed(ValueError):
    """What arrived is not the HTTP the gateway passes on."""


@dataclass(frozen=True)
class Service:
    """One of the two services: the port a browser uses, and where it is in the sealed network."""

    name: str
    public_port: int
    host: str
    port: int


@dataclass(frozen=True)
class Origins:
    """The addresses a browser uses, which are the only ones a page may reach."""

    page: str
    home_assistant: str
    music_assistant: str

    @classmethod
    def of(cls, page: int, home_assistant: int, music_assistant: int) -> Origins:
        return cls(*(f"http://{LOOPBACK}:{port}" for port in (page, home_assistant, music_assistant)))

    @property
    def services(self) -> dict[str, str]:
        return {HOME_ASSISTANT: self.home_assistant, MUSIC_ASSISTANT: self.music_assistant}


def _policy(directives: dict[str, str]) -> str:
    return "; ".join(f"{name} {value}" for name, value in directives.items())


def service_headers(origins: Origins, name: str) -> dict[str, str]:
    """What every answer of a service carries.

    The policy limits where a page's requests go, not which code runs in it: both services use
    inline scripts and compile code. The other service is allowed for pictures, sound and
    frames, because Home Assistant shows covers and a panel of Music Assistant.
    """
    own = origins.services[name]
    (other,) = (origin for service, origin in origins.services.items() if service != name)
    policy = {
        "default-src": "'self' data: blob:",
        "script-src": "'self' 'unsafe-inline' 'unsafe-eval' data: blob:",
        "style-src": "'self' 'unsafe-inline' data: blob:",
        "connect-src": f"'self' {own.replace('http://', 'ws://')} data: blob:",
        "img-src": f"'self' data: blob: {other}",
        "media-src": f"'self' data: blob: {other}",
        "frame-src": f"'self' {other}",
        "worker-src": "'self' blob:",
        "object-src": "'none'",
        "base-uri": "'self'",
        "form-action": "'self'",
        "frame-ancestors": f"'self' {origins.page} {other}",
    }
    return {
        "Content-Security-Policy": _policy(policy),
        # A position would come from the browser maker's service.
        "Permissions-Policy": "geolocation=(), camera=(), microphone=()",
        "X-DNS-Prefetch-Control": "off",
    }


def page_headers(origins: Origins) -> dict[str, str]:
    """What the local page carries. ``frame-src`` also holds for where a frame goes later."""
    policy = {
        "default-src": "'none'",
        "script-src": "'self'",
        "style-src": "'self'",
        "img-src": "data:",
        "frame-src": " ".join(origins.services.values()),
        "base-uri": "'none'",
        "form-action": "'none'",
        "frame-ancestors": "'none'",
    }
    return {
        "Content-Security-Policy": _policy(policy),
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "X-DNS-Prefetch-Control": "off",
        "Cache-Control": "no-store",
    }


def leads_outside(location: str, origins: Origins) -> bool:
    """Whether a redirect target is anything but a path or an address of this gateway."""
    # As a browser reads it: without control characters, and a backslash is a slash.
    target = re.sub(r"[\x00-\x20]", "", location).replace("\\", "/")
    try:
        parts = urlsplit(target)
    except ValueError:
        return True
    if not parts.scheme and not target.startswith("//"):
        return False
    return f"{parts.scheme or 'http'}://{parts.netloc}" not in (
        origins.page,
        *origins.services.values(),
    )


def without_reports(headers: Headers) -> Headers:
    """A service's own policies stay in force, but have nobody to report to."""
    return [
        (name, _REPORTING.sub(r"\1", value) if name.lower() == "content-security-policy" else value)
        for name, value in headers
    ]


def with_guard(document: bytes) -> bytes:
    """Put Pebbo's script in front of everything a page runs."""
    script = f'<script src="{GUARD_PATH}"></script>'.encode()
    for pattern in (rb"<head(?:\s[^>]*)?>", rb"^\s*<!doctype[^>]*>"):
        if found := re.search(pattern, document, re.IGNORECASE):
            return document[: found.end()] + script + document[found.end() :]
    return script + document


# --- HTTP, as much as a gateway for two known services needs ---


@dataclass(frozen=True)
class Head:
    """The first line and the headers of a request or an answer."""

    first: tuple[str, str, str]
    headers: Headers

    def get(self, name: str) -> str:
        """The value of a header, joined if it came more than once."""
        return ", ".join(value for key, value in self.headers if key.lower() == name)

    def without(self, names: set[str]) -> Headers:
        """The headers, except these and those the sender declared to be for one connection."""
        named = {name.strip().lower() for name in self.get("connection").split(",")}
        dropped = names | _CONNECTION_HEADERS | (named - {"content-length", "transfer-encoding"})
        return [(key, value) for key, value in self.headers if key.lower() not in dropped]


async def _read_head(reader: asyncio.StreamReader) -> Head | None:
    """Read up to the empty line. ``None`` if the connection ended before anything came."""
    try:
        raw = await reader.readuntil(b"\r\n\r\n")
    except asyncio.IncompleteReadError as error:
        if not error.partial:
            return None
        raise Malformed("an incomplete head") from None
    except asyncio.LimitOverrunError:
        raise Malformed("a head that is too long") from None
    first, *lines = raw[:-4].decode("latin-1").split("\r\n")
    words = first.split(" ", 2)
    if len(words) == 2:
        words.append("")  # An answer without a reason phrase.
    headers = []
    for line in lines:
        name, separator, value = line.partition(":")
        if not separator or not _TOKEN.fullmatch(name) or re.search(r"[\x00\r\n]", value):
            raise Malformed("a header that cannot be read")
        headers.append((name, value.strip(" \t")))
    if len(words) != 3:
        raise Malformed("a first line that cannot be read")
    head = Head((words[0], words[1], words[2]), headers)
    lengths = head.get("content-length")
    # Two statements about where the body ends would let the two sides disagree.
    if lengths and (not re.fullmatch(r"[0-9]{1,18}", lengths) or head.get("transfer-encoding")):
        raise Malformed("an unclear length")
    return head


def _write_head(first: str, headers: Headers) -> bytes:
    lines = [first, *(f"{name}: {value}" for name, value in headers)]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")


async def _body(reader: asyncio.StreamReader, head: Head) -> AsyncIterator[bytes]:
    """The body of an answer, without the framing it was sent in. Ends the connection if it is unclear."""
    if coding := head.get("transfer-encoding").lower():
        if coding != "chunked":
            raise EOFError("an unknown transfer coding")
        while size := int((await reader.readuntil(b"\r\n")).split(b";")[0].strip(), 16):
            yield await reader.readexactly(size)
            await reader.readexactly(2)
        return
    left = int(head.get("content-length") or -1)
    while left and (data := await reader.read(CHUNK if left < 0 else min(CHUNK, left))):
        left -= len(data) if left > 0 else 0
        yield data
    if left > 0:
        raise EOFError("a body that ended early")


async def _close(writer: asyncio.StreamWriter) -> None:
    writer.close()
    with contextlib.suppress(OSError, asyncio.CancelledError):
        await writer.wait_closed()


async def _pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Copy one direction until its sender is done, then pass the end of the stream on."""
    while True:
        try:
            data = await reader.read(CHUNK)
        except OSError:
            # The sender is gone without a word. Without this the other side would wait for it.
            writer.close()
            return
        if not data:
            break
        try:
            writer.write(data)
            await writer.drain()
        except OSError:
            return  # What the other side already answered may still be on its way.
    with contextlib.suppress(OSError, RuntimeError):
        if writer.can_write_eof():
            writer.write_eof()


class Gateway:
    """The three listeners and what they answer."""

    def __init__(self, origins: Origins, services: Sequence[Service], files: Path = FILES) -> None:
        self.origins = origins
        self.services = {service.name: service for service in services}
        self._slots = asyncio.Semaphore(MAX_CONNECTIONS)
        # The event loop does not keep a task alive. Without this, one that waits for a slow
        # answer can be cleaned away in the middle.
        self._running: set[asyncio.Task[None] | None] = set()
        places = {"__PAGE__": origins.page, "__SERVICES__": json.dumps(origins.services)}
        self.files = {
            name: self._filled(files / name, places)
            for name in ("guard.js", *(file for file, _ in PAGE_FILES.values()))
        }

    @staticmethod
    def _filled(path: Path, places: dict[str, str]) -> bytes:
        text = path.read_text(encoding="utf-8")
        for place, value in places.items():
            text = text.replace(place, value)
        return text.encode("utf-8")

    async def listen(self, bind: str, page_port: int, ports: dict[str, int]) -> list[asyncio.Server]:
        """Start a listener for the local page and one for each service."""

        def accept(name: str) -> object:
            async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                task = asyncio.current_task()
                self._running.add(task)
                try:
                    await self._accept(name, reader, writer)
                finally:
                    self._running.discard(task)

            return handle

        return [
            await asyncio.start_server(accept(name), bind, port, limit=MAX_HEAD)  # type: ignore[arg-type]
            for name, port in {"": page_port, **ports}.items()
        ]

    async def _accept(self, name: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Answer the one request of a connection. ``name`` is empty for the local page."""
        if self._slots.locked():
            await _close(writer)
            return
        async with self._slots:
            fixed = service_headers(self.origins, name) if name else page_headers(self.origins)
            try:
                head = await asyncio.wait_for(_read_head(reader), HEAD_TIMEOUT)
                if head is not None:
                    method, target, version = head.first
                    # Only paths. An address as the target would make this a proxy.
                    if version not in ("HTTP/1.1", "HTTP/1.0") or not re.fullmatch(r"/[\x21-\xff]*", target):
                        raise Malformed("a request for something else than a path")
                    own = self.origins.services[name] if name else self.origins.page
                    address = own.removeprefix("http://")
                    by_name = address.replace(LOOPBACK, "localhost")
                    host = head.get("host").lower()
                    if host not in (address, by_name):
                        # A website whose name leads here would otherwise be let in as this address.
                        message = f"Pebbo answers here only as {own}.".encode()
                        self._answer(writer, "421 Misdirected Request", fixed, message)
                    elif name:
                        await self._service(self.services[name], head, reader, writer)
                    elif host == by_name and method in ("GET", "HEAD"):
                        # The policies name one address, so the frames would stay empty here.
                        self._answer(writer, "303 See Other", {**fixed, "Location": own + target})
                    else:
                        self._page(method, target, writer)
            except Malformed as error:
                self._answer(writer, "400 Bad Request", fixed, f"Refused: {error}.".encode())
            except (OSError, TimeoutError, EOFError, ValueError):
                pass  # One side is gone. There is nobody to tell.
            finally:
                with contextlib.suppress(OSError):
                    await writer.drain()
                await _close(writer)

    def _answer(
        self,
        writer: asyncio.StreamWriter,
        status: str,
        headers: dict[str, str],
        body: bytes = b"",
        kind: str = "text/plain; charset=utf-8",
        *,
        head_only: bool = False,
    ) -> None:
        own = {
            "Cache-Control": "no-store",
            "Content-Type": kind,
            "Content-Length": str(len(body)),
            "Connection": "close",
        }
        writer.write(_write_head(f"HTTP/1.1 {status}", list({**own, **headers}.items())))
        if not head_only:
            writer.write(body)

    def _page(self, method: str, target: str, writer: asyncio.StreamWriter) -> None:
        headers = page_headers(self.origins)
        name, kind = PAGE_FILES.get(target.partition("?")[0], ("", ""))
        if method not in ("GET", "HEAD"):
            self._answer(writer, "405 Method Not Allowed", headers)
        elif not name:
            self._answer(writer, "404 Not Found", headers, b"Not found.")
        else:
            self._answer(writer, "200 OK", headers, self.files[name], kind, head_only=method == "HEAD")

    async def _service(
        self,
        service: Service,
        head: Head,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        target = head.first[1]
        fixed = service_headers(self.origins, service.name)
        if target.partition("?")[0] == GUARD_PATH:
            self._answer(writer, "200 OK", fixed, self.files["guard.js"], "text/javascript; charset=utf-8")
            return
        if head.get("service-worker"):
            # A service worker would answer later requests of a page without this gateway.
            self._answer(writer, "403 Forbidden", fixed, b"Pebbo allows no service worker here.")
            return
        place = head.get("sec-fetch-dest").lower()
        # Browsers name the place a page is for. One that does not is treated like a window.
        if place == "document" or (not place and "text/html" in head.get("accept").lower()):
            location = f"{self.origins.page}/#{service.name}{target}"
            self._answer(writer, "303 See Other", {**fixed, "Location": location})
            return
        try:
            upstream = await asyncio.wait_for(
                asyncio.open_connection(service.host, service.port, limit=MAX_HEAD), CONNECT_TIMEOUT
            )
        except (OSError, TimeoutError):
            self._answer(writer, "502 Bad Gateway", fixed, b"This service does not answer.")
            return
        try:
            await self._relay(head, place in FRAMES, fixed, (reader, writer), upstream)
        finally:
            await _close(upstream[1])

    async def _relay(
        self,
        head: Head,
        framed: bool,
        fixed: dict[str, str],
        client: tuple[asyncio.StreamReader, asyncio.StreamWriter],
        upstream: tuple[asyncio.StreamReader, asyncio.StreamWriter],
    ) -> None:
        """Pass one request on and its answer back, with the policy added."""
        socket = head.get("upgrade").lower() == "websocket"
        own = [("Connection", "Upgrade"), ("Upgrade", "websocket")] if socket else [("Connection", "close")]
        changed = {"expect"}
        if framed:
            # The page is read here, so it has to come whole and readable.
            changed |= {"accept-encoding", "if-none-match", "if-modified-since", "range", "if-range"}
            own.append(("Accept-Encoding", "identity"))
        method, target, _ = head.first
        upstream[1].write(_write_head(f"{method} {target} HTTP/1.1", [*head.without(changed), *own]))
        sending = asyncio.create_task(_pump(client[0], upstream[1]))
        try:
            try:
                answer = await _read_head(upstream[0])
                while answer is not None and re.fullmatch(r"1(?!01)\d\d", answer.first[1]):
                    answer = await _read_head(upstream[0])  # Only announces the real answer.
                if answer is None or not re.fullmatch(r"HTTP/1\.[01]", answer.first[0]):
                    raise Malformed("no answer")
            except (Malformed, OSError):
                self._answer(client[1], "502 Bad Gateway", fixed, b"This service gave no usable answer.")
                return
            await self._pass_back(method, answer, framed, fixed, upstream[0], client[1])
            if answer.first[1] == "101":
                await sending
        finally:
            sending.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sending

    async def _pass_back(
        self,
        method: str,
        answer: Head,
        framed: bool,
        fixed: dict[str, str],
        source: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        _, status, reason = answer.first
        first = f"HTTP/1.1 {status} {reason}"
        if status == "101":
            own = [("Connection", "Upgrade"), ("Upgrade", "websocket")]
            writer.write(_write_head(first, [*answer.without(set()), *own]))
            await _pump(source, writer)
            return
        if any(
            leads_outside(value, self.origins) for key, value in answer.headers if key.lower() == "location"
        ):
            message = b"Pebbo stopped a redirect to another address. / Pebbo hat eine Weiterleitung gestoppt."
            self._answer(writer, "403 Forbidden", fixed, message)
            return
        # The service's own policy stays: a browser applies both.
        answer = Head(answer.first, without_reports(answer.headers))
        replaced = _REFUSED_HEADERS | {name.lower() for name in fixed if name != "Content-Security-Policy"}
        added = [*fixed.items(), ("Connection", "close")]
        html = answer.get("content-type").partition(";")[0].strip().lower() in (
            "text/html",
            "application/xhtml+xml",
        )
        if not (framed and html) or method == "HEAD" or status in ("204", "304"):
            writer.write(_write_head(first, [*answer.without(replaced), *added]))
            await _pump(source, writer)
            return
        if answer.get("content-encoding").lower() not in ("", "identity"):
            self._answer(writer, "502 Bad Gateway", fixed, b"This page came in a form Pebbo cannot check.")
            return
        body = _body(source, answer)
        start = b""
        async for data in body:
            start += data
            if len(start) >= CHUNK or re.search(rb"<head(?:\s[^>]*)?>", start, re.IGNORECASE):
                break
        headers = [*answer.without(replaced | _BODY_HEADERS), *added, ("Cache-Control", "no-store")]
        writer.write(_write_head(first, headers))
        writer.write(with_guard(start))
        async for data in body:
            writer.write(data)
            await writer.drain()


async def probe(targets: Sequence[tuple[str, int]]) -> bool:
    """Return whether every target accepts a connection."""
    for host, port in targets:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), PROBE_TIMEOUT)
        except (OSError, TimeoutError):
            return False
        await _close(writer)
    return True


# --- command line ---


def _port(text: str) -> int:
    port = int(text)
    if not 0 < port < 65536:
        raise ValueError(f"not a port: {text}")
    return port


def parse_target(text: str) -> tuple[str, int]:
    """Split ``host:port``."""
    host, separator, port = text.rpartition(":")
    if not separator or not host:
        raise ValueError(f"expected HOST:PORT, got {text!r}")
    return host, _port(port)


def parse_listener(text: str) -> tuple[int, int]:
    """Split ``port`` or ``port:public`` into the port to listen on and the one a browser uses."""
    listen, _, public = text.partition(":")
    return _port(listen), _port(public or listen)


def parse_service(name: str, text: str) -> tuple[int, Service]:
    """Split ``port:public=host:port``."""
    listener, separator, target = text.partition("=")
    if not separator:
        raise ValueError(f"expected PORT[:PUBLIC]=HOST:PORT, got {text!r}")
    listen, public = parse_listener(listener)
    return listen, Service(name, public, *parse_target(target))


async def _run(page: tuple[int, int], services: Sequence[tuple[int, Service]]) -> None:
    stop = asyncio.Event()
    with contextlib.suppress(NotImplementedError):
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    found = [service for _, service in services]
    origins = Origins.of(page[1], *(service.public_port for service in found))
    gateway = Gateway(origins, found)
    # Inside the container. Docker publishes these ports on the computer's loopback address only.
    ports = {service.name: listen for listen, service in services}
    servers = await gateway.listen("0.0.0.0", page[0], ports)  # noqa: S104
    print(f"local page on {origins.page}", flush=True)
    for service in found:
        address = origins.services[service.name]
        print(f"{service.name} on {address} from {service.host}:{service.port}", flush=True)
    await stop.wait()
    for server in servers:
        server.close()


def main(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="gateway.py", exit_on_error=False)
    parser.add_argument("--probe", nargs="+", metavar="HOST:PORT")
    parser.add_argument("--local-page")
    parser.add_argument("--home-assistant")
    parser.add_argument("--music-assistant")
    try:
        options, unknown = parser.parse_known_args(arguments)
        if unknown:
            raise ValueError(f"unknown: {' '.join(unknown)}")
        if options.probe:
            targets = [parse_target(text) for text in options.probe]
            return 0 if asyncio.run(probe(targets)) else 1
        if not (options.local_page and options.home_assistant and options.music_assistant):
            raise ValueError("the local page and both services are needed")
        page = parse_listener(options.local_page)
        services = [
            parse_service(HOME_ASSISTANT, options.home_assistant),
            parse_service(MUSIC_ASSISTANT, options.music_assistant),
        ]
    except (ValueError, argparse.ArgumentError) as error:
        print(f"gateway.py: {error}", file=sys.stderr)
        return 2
    asyncio.run(_run(page, services))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
