"""A service on 127.0.0.1 that sends exactly the bytes a test gives it, and notes who let go."""

from __future__ import annotations

import contextlib
import socket
import ssl
import threading
from collections.abc import Callable, Iterable, Iterator

# The bytes of an answer, piece by piece. It may never end: it stops when the caller has gone.
Script = Callable[[], Iterable[bytes]]


class RawService:
    def __init__(self, tls: ssl.SSLContext | None = None) -> None:
        self.answer: Script = lambda: [b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"]
        # Close the connection after the answer, instead of waiting for the caller to do it.
        self.hang_up = False
        self.requests: list[bytes] = []
        # Set once a caller has closed its connection.
        self.closed = threading.Event()
        self._tls = tls
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = int(self._listener.getsockname()[1])
        self.url = f"{'https' if tls else 'http'}://127.0.0.1:{self.port}"
        self._threads: list[threading.Thread] = []
        self._start(self._accept)

    def _start(self, work: Callable[..., None], *arguments: socket.socket) -> None:
        thread = threading.Thread(target=work, args=arguments, daemon=True)
        self._threads.append(thread)
        thread.start()

    def _accept(self) -> None:
        with contextlib.suppress(OSError):  # The test is over.
            while True:
                self._start(self._serve, self._listener.accept()[0])

    def _serve(self, connection: socket.socket) -> None:
        connection.settimeout(20)
        try:
            if self._tls is not None:
                connection = self._tls.wrap_socket(connection, server_side=True)
            head, _, body = self._until_blank_line(connection).partition(b"\r\n\r\n")
            length = next(
                (int(line[15:]) for line in head.splitlines() if line.lower().startswith(b"content-length:")),
                0,
            )
            while len(body) < length:
                body += connection.recv(1 << 16)
            self.requests.append(head + b"\r\n\r\n" + body)
            for piece in self.answer():
                connection.sendall(piece)
            while not self.hang_up and connection.recv(1 << 16):
                pass
            self.closed.set()
        except TimeoutError:
            pass  # The caller kept its connection, so ``closed`` stays unset.
        except OSError:
            self.closed.set()
        finally:
            connection.close()

    @staticmethod
    def _until_blank_line(connection: socket.socket) -> bytes:
        received = b""
        while b"\r\n\r\n" not in received:
            if not (part := connection.recv(1 << 16)):
                raise ConnectionError
            received += part
        return received

    def close(self) -> None:
        self._listener.close()
        for thread in self._threads:
            thread.join(5)


@contextlib.contextmanager
def raw_service(tls: ssl.SSLContext | None = None) -> Iterator[RawService]:
    service = RawService(tls)
    try:
        yield service
    finally:
        service.close()
