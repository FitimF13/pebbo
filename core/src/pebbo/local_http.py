"""HTTP requests to services at home, such as Ollama or another Pebbo, that can never take a detour.

What people say goes to the language model, so these requests use no proxy, follow no redirect
and carry no credentials in the address. The address is looked up once, every result must be an
address at home (``pebbo.netguard.is_home_address``), and the connection goes to exactly the
addresses that were checked: a name that answers differently a moment later cannot lead the
request elsewhere, and a host the owner allowed for something else is no target here. The
runtime network guard lets this one name be looked up for this request only (decision 201), and
checks the connection as well.

An answer is held in memory, so every caller says how much of one it reads, and it has to be
complete within a fixed time (decision 207).

The streamed answers of a voice conversation follow the same rules, see
``pebbo.voice.local_llm``.
"""

from __future__ import annotations

import http.client
import io
import json
import socket
import ssl
import time
from collections.abc import Buffer, Callable
from functools import partial
from typing import Any, cast
from urllib.parse import urlsplit

from pebbo.netguard import is_home_address, looking_up

# A socket family and the address to connect to, as ``socket.getaddrinfo`` gives them.
Address = tuple[socket.AddressFamily, Any]

# For an answer of the language model in one piece. The longest are lists of tool calls without a
# limit of tokens, for which the model has two minutes at most. Even 1000 tokens a second, far more
# than a computer at home writes, make about 1 MiB in that time.
MODEL_ANSWER = 4 * 1024 * 1024
# For a few fixed fields, such as a token and a name. They stay far below 4 KiB.
SHORT_ANSWER = 64 * 1024
# Read on top of an answer and its size once more, for its headers and the marks between its pieces.
_AROUND = 256 * 1024


class NotLocalError(ValueError):
    """The address leads outside this computer and the home network."""


class StatusError(OSError):
    """The service answered with something other than success, a redirect for example."""

    def __init__(self, status: int) -> None:
        super().__init__(f"The service answered with HTTP status {status}.")
        self.status = status


class TooLongError(OSError):
    """The service sent more than the caller reads. The rest was not read."""

    def __init__(self) -> None:
        super().__init__("The answer of the service is too long.")


def _refuse_credentials(url: str) -> None:
    # Before the address is taken apart: an unescaped password can look like a host or a port,
    # and libraries quote those in their errors.
    if "@" in url:
        raise ValueError("The address must not contain a user name or password.")


def server_url(base_url: str) -> str:
    """The address without its path. Raises ``ValueError`` if it contains credentials."""
    _refuse_credentials(base_url)
    parts = urlsplit(base_url)
    return f"{parts.scheme}://{parts.netloc}"


def local_addresses(url: str) -> list[Address]:
    """Where a request to ``url`` may connect: every address of its host, all of them at home.

    Raises:
        NotLocalError: The host is, or resolves to, an address that is not at home.
        ValueError: The address is not a valid http(s) address or contains credentials.
        OSError: The host name cannot be resolved.
    """
    _refuse_credentials(url)
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:  # Raised without the address, which may be mistyped credentials.
        raise ValueError("The address is not a valid http:// or https:// address.") from None
    if parts.scheme not in ("http", "https") or not host:
        raise ValueError("The address must start with http:// or https://.")
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    try:
        # An IP address resolves to itself, so a public one is refused here as well.
        with looking_up(host):
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except UnicodeError:  # A host name that cannot be written as one.
        raise ValueError("The address is not a valid http:// or https:// address.") from None
    addresses: list[Address] = []
    for family, _type, _protocol, _name, address in infos:
        if not is_home_address(str(address[0])):
            raise NotLocalError("Pebbo only sends this request to this computer or the home network.")
        if (family, address) not in addresses:
            addresses.append((family, address))
    if not addresses:
        raise NotLocalError("Pebbo only sends this request to this computer or the home network.")
    return addresses


def check_local(url: str) -> None:
    """Refuse an address unless everything it resolves to is at home. See :func:`local_addresses`."""
    local_addresses(url)


def _connect(addresses: list[Address], timeout: float | None) -> socket.socket:
    """Connect to the first of the checked addresses that answers, and to nothing else."""
    failure: OSError = OSError("There is no address to connect to.")
    for family, address in addresses:
        connection = socket.socket(family, socket.SOCK_STREAM)
        try:
            connection.settimeout(timeout)
            connection.connect(address)
        except OSError as error:
            connection.close()
            failure = error
        else:
            return connection
    raise failure


class _Connection(http.client.HTTPConnection):
    """A connection to checked addresses. It never looks the host up again and knows no proxy."""

    def __init__(
        self,
        host: str,
        port: int,
        addresses: list[Address],
        timeout: float,
        secure: bool,
        allowed: Callable[[], bool] | None,
        tls: ssl.SSLContext | None = None,
    ) -> None:
        """``tls`` checks the certificate instead of the computer's usual list, if ``secure``."""
        super().__init__(host, port, timeout=timeout)
        self._allowed = allowed
        self._addresses = addresses
        self._tls = (tls or ssl.create_default_context()) if secure else None
        if secure:
            self.default_port = 443  # Only decides whether the Host header names the port.

    def connect(self) -> None:
        connection = _connect(self._addresses, self.timeout)
        connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if self._tls is not None:
            try:
                connection = self._tls.wrap_socket(connection, server_hostname=self.host)
            except BaseException:
                connection.close()
                raise
        self.sock = connection
        # HTTPConnection.send connects on the first write, before sending even the headers.
        # The request's finally block closes this socket also if the check fails.
        if self._allowed is not None and not self._allowed():
            raise PermissionError("The request is no longer authorised.")


class _Bounded(io.RawIOBase):
    """What a service sends, until the time or the number of bytes for it is used up.

    It sits below ``http.client``, so it also ends a status line, headers or marks between the pieces
    of an answer that never end.
    """

    def __init__(self, source: Any, sock: socket.socket, timeout: float, until: float, most: int) -> None:
        self._source, self._sock = source, sock
        self._timeout, self._until, self._left = timeout, until, most

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Buffer, /) -> int:
        remaining = self._until - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("The answer of the service takes too long.")
        if self._left <= 0:
            raise TooLongError
        self._sock.settimeout(min(self._timeout, remaining))
        count = int(self._source.readinto1(buffer))  # Waits for the service once at most.
        self._left -= count
        return count

    def close(self) -> None:
        self._source.close()
        super().close()


class _Response(http.client.HTTPResponse):
    """An answer that ends the request once it is too long or takes too long."""

    def __init__(self, sock: socket.socket, *, timeout: float, until: float, limit: int, method: str) -> None:
        super().__init__(sock, method=method)
        self._limit = limit
        self.fp = io.BufferedReader(_Bounded(self.fp, sock, timeout, until, 2 * limit + _AROUND))

    def whole(self) -> bytes:
        """Raises :class:`TooLongError` instead of returning a part."""
        if self.length is not None:
            if self.length > self._limit:
                raise TooLongError
            return self.read()
        answer = self.read(self._limit + 1)
        if len(answer) > self._limit:
            raise TooLongError
        return answer


def request(
    url: str,
    body: dict[str, Any] | None = None,
    *,
    timeout: float,
    limit: int,
    headers: dict[str, str] | None = None,
    allowed: Callable[[], bool] | None = None,
) -> tuple[int, bytes]:
    """GET ``url``, or POST ``body`` as JSON to it. Returns the status and the answer.

    A redirect is an answer like any other and is never followed. Raises ``OSError`` or
    ``ValueError`` when the address is refused or nothing answers there with HTTP.

    ``timeout`` is for connecting and for each wait after that: a model may think or be loaded that
    long without a word. An answer with more than ``limit`` bytes, whatever its status, raises
    :class:`TooLongError`. From the connection to the end of the answer there is twice the
    ``timeout``: once for the longest silence before the answer, which stays as long as it was, and
    once for the answer itself. Either way the connection is closed.

    If ``allowed`` returns false after connection and any TLS handshake, raises
    ``PermissionError`` before sending any HTTP headers or body.
    """
    addresses = local_addresses(url)
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    sent = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        sent["Content-Type"] = "application/json"
    connection: _Connection | None = None
    response: _Response | None = None
    try:
        connection = _Connection(
            parts.hostname or "", port, addresses, timeout, parts.scheme == "https", allowed
        )
        connection.connect()
        until = time.monotonic() + 2 * timeout
        connection.response_class = partial(  # type: ignore[assignment]
            _Response, timeout=timeout, until=until, limit=limit
        )
        connection.request("GET" if data is None else "POST", path, body=data, headers=sent)
        response = cast(_Response, connection.getresponse())
        return response.status, response.whole()
    except http.client.HTTPException as error:
        raise OSError("The service does not answer with valid HTTP.") from error
    finally:
        # The answer first: it can hold the socket when the connection has already let go of it.
        if response is not None:
            response.close()
        if connection is not None:
            connection.close()


def fetch(
    url: str,
    body: dict[str, Any] | None = None,
    *,
    timeout: float,
    limit: int,
    headers: dict[str, str] | None = None,
    allowed: Callable[[], bool] | None = None,
) -> bytes:
    """Like :func:`request`, but only success counts: any other status raises :class:`StatusError`."""
    status, answer = request(url, body, timeout=timeout, limit=limit, headers=headers, allowed=allowed)
    if not 200 <= status < 300:
        raise StatusError(status)
    return answer
