"""Stand-ins for the home stack's browser tests, all on this computer's loopback address.

``Service`` plays Home Assistant or Music Assistant, ``Outside`` every host beyond this
computer. A test browser uses ``Outside`` as its proxy, so a request for any other host ends
there: it is recorded and refused, never passed on and never looked up.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import re
import socket
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest.mock import patch

from pebbo.homestack.container.gateway import HOME_ASSISTANT, MUSIC_ASSISTANT, Gateway, Origins, Service

WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
# Status, headers and body for a request, or nothing for "not found".
Answer = tuple[int, dict[str, str], bytes]
Pages = Callable[[BaseHTTPRequestHandler], Answer | None]


class StandIn:
    """A small web server that answers with ``pages`` and greets WebSocket clients."""

    def __init__(self, pages: Pages) -> None:
        self.seen: list[tuple[str, str, dict[str, str], bytes]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _answer(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                headers = {name.lower(): value for name, value in self.headers.items()}
                outer.seen.append((self.command, self.path, headers, body))
                if headers.get("upgrade", "").lower() == "websocket":
                    self._greet(headers["sec-websocket-key"])
                    return
                status, fields, content = pages(self) or (404, {}, b"")
                self.send_response(status)
                for name, value in fields.items():
                    self.send_header(name, value)
                if fields.get("Transfer-Encoding") == "chunked":
                    self.end_headers()
                    for start in range(0, len(content), 7):
                        piece = content[start : start + 7]
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
                    self.wfile.write(b"0\r\n\r\n")
                    return
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(content)

            do_GET = do_POST = do_HEAD = _answer

            def _greet(self, key: str) -> None:
                digest = hashlib.sha1((key + WEBSOCKET_GUID).encode(), usedforsecurity=False).digest()
                self.send_response(101)
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                self.send_header("Sec-WebSocket-Accept", base64.b64encode(digest).decode())
                self.end_headers()
                self.wfile.write(b"\x81\x05hello")
                self.wfile.flush()
                self.connection.settimeout(20)
                with contextlib.suppress(OSError):
                    self.rfile.read(1)  # Until the browser says something, a close for example.
                self.close_connection = True

            def log_message(self, format: str, *args: object) -> None:
                pass

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request: object, client_address: object) -> None:
                pass  # A browser drops connections whenever it likes.

        self.server = Server(("127.0.0.1", 0), Handler)
        self.port: int = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class Outside:
    """Every host beyond this computer. Notes who was asked for and refuses."""

    def __init__(self) -> None:
        self._requests: list[str] = []
        # Also counts a connection that is only opened, which already gives an address away.
        self.connections = 0
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._listener.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                connection, _ = self._listener.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._refuse, args=(connection,), daemon=True).start()

    def _refuse(self, connection: socket.socket) -> None:
        with connection, contextlib.suppress(OSError):
            connection.settimeout(5)
            line = connection.recv(4096).split(b"\r\n")[0].decode("latin-1")
            self._requests.append(line)
            connection.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")

    @property
    def hosts(self) -> set[str]:
        """The hosts asked for so far."""
        found = set()
        for line in list(self._requests):
            if match := re.match(r"[A-Z]+ (?:[a-z]+://)?([^/: ]+)", line):
                found.add(match[1])
        return found

    def close(self) -> None:
        self._listener.close()


@contextlib.contextmanager
def gateway(home_assistant: int, music_assistant: int, *, guard: bool = True) -> Iterator[Origins]:
    """The real gateway in front of two stand-ins, on ports of its own.

    Without ``guard`` the script in front of each page is empty, so only the policies are left.
    """
    with contextlib.ExitStack() as stack:
        held = [stack.enter_context(socket.create_server(("127.0.0.1", 0))) for _ in range(3)]
        listeners = {sock.getsockname()[1]: sock for sock in held}
        page, home, music = listeners
        origins = Origins.of(page, home, music)
        services = [
            Service(HOME_ASSISTANT, home, "127.0.0.1", home_assistant),
            Service(MUSIC_ASSISTANT, music, "127.0.0.1", music_assistant),
        ]
        served = Gateway(origins, services)
        if not guard:
            served.files["guard.js"] = b""
        loop = stack.enter_context(contextlib.closing(asyncio.new_event_loop()))
        create_server = loop.create_server
        servers: list[asyncio.Server] = []

        # Only this gateway's event loop takes over the sockets. There is no gap between
        # choosing the ports for the page's origins and accepting requests on them.
        async def take_listener(factory: Any, host: str, port: int, **options: Any) -> asyncio.Server:
            assert host == "127.0.0.1"
            server = await create_server(factory, sock=listeners.pop(port), **options)
            servers.append(server)
            return server

        async def end() -> None:
            for server in servers:
                server.close()
            # Repeated, because a connection accepted a moment ago starts its task only now.
            while tasks := asyncio.all_tasks() - {asyncio.current_task()}:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

        thread = threading.Thread(target=loop.run_forever, daemon=True)
        thread.start()
        try:
            ports = {HOME_ASSISTANT: home, MUSIC_ASSISTANT: music}
            with patch.object(loop, "create_server", take_listener):
                running = served.listen("127.0.0.1", page, ports)
                asyncio.run_coroutine_threadsafe(running, loop).result(10)
            assert not listeners
            yield origins
        finally:
            try:
                asyncio.run_coroutine_threadsafe(end(), loop).result(10)
            finally:
                loop.call_soon_threadsafe(loop.stop)
                thread.join(10)
                assert not thread.is_alive()
