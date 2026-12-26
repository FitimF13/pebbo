"""The request to a provider, and the only code that connects to one.

It goes to exactly the address the owner entered: over https with a checked certificate, to addresses
that were checked and are all on the public internet, without a proxy from the environment.
A redirect is an answer like any other and is never followed. The request carries the question, a fixed
instruction, the model's name and the person's key, and no header that says who or what is asking.
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import socket
import ssl
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from pebbo.local_http import Address, _Connection
from pebbo.netguard import OutboundConnectionBlocked
from pebbo.providers.storage import Provider

INSTRUCTION = (
    "Beantworte diese eine Frage richtig und knapp, in höchstens drei kurzen Sätzen und in der Sprache der "
    "Frage. Schreib nur einfachen Text ohne Formatierung. Wenn du es nicht sicher weisst, sag das."
)
# Together with the longest question this bounds what one request can cost.
MAX_ANSWER_TOKENS = 300
_MAX_ANSWER_BYTES = 256 * 1024
_MAX_ANSWER = 4000

Resolve = Callable[[str, int], list[Address]]


class Declined(Exception):
    """The provider answered, but not with an answer to the question."""


class Empty(Exception):
    """The provider answered with nothing."""


class BadStatus(Exception):
    """Anything but success, a redirect for example. Never carries what the provider wrote."""

    def __init__(self, status: int) -> None:
        super().__init__(f"The provider answered with HTTP status {status}.")
        self.status = status


def content(provider: Provider, question: str) -> bytes:
    """Exactly what is sent, byte for byte. The preview in the control centre shows the same."""
    body = {
        "model": provider.model,
        "messages": [
            {"role": "system", "content": INSTRUCTION},
            {"role": "user", "content": question},
        ],
        "max_tokens": MAX_ANSWER_TOKENS,
        "stream": False,
    }
    return json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8")


def headers(key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def public_addresses(host: str, port: int) -> list[Address]:
    """Every address of a provider's host. All of them must be on the public internet.

    A name that leads to the home network or to this computer is refused, so it cannot be used to
    reach something there.
    """
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except UnicodeError:
        raise OSError("The host name is not valid.") from None
    addresses: list[Address] = []
    for family, _type, _protocol, _name, address in infos:
        ip = ipaddress.ip_address(str(address[0]).split("%", 1)[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_multicast:
            raise OSError("The host of the provider is not on the public internet.")
        if (family, address) not in addresses:
            addresses.append((family, address))
    return addresses


@dataclass
class Call:
    """One request on its way. ``stop`` can be called from any thread and ends it at once."""

    provider: Provider
    # Neither may end up in a log or an error through the text of this object.
    key: str = field(repr=False)
    question: str = field(repr=False)
    allowed: Callable[[], bool]
    stopped: bool = False
    _connection: _Connection | None = None

    def stop(self) -> None:
        # In this order: the connection checks ``stopped`` after it has its socket and before it
        # sends anything, so either it sees this or its socket is closed here.
        self.stopped = True
        sock = self._connection.sock if self._connection is not None else None
        if sock is not None:
            with contextlib.suppress(OSError, ValueError):
                # Not SSLSocket.shutdown: it takes the encryption off first, so the other thread
                # could write the key in the clear before the connection is down.
                socket.socket.shutdown(sock, socket.SHUT_RDWR)

    def _may_go(self) -> bool:
        return not self.stopped and self.allowed()

    def send(self, resolve: Resolve, tls: ssl.SSLContext, timeout: float) -> str:
        """Blocking: call it in a thread. Returns the provider's text.

        Raises:
            PermissionError: The request was stopped or is not allowed any more. Nothing was sent.
            BadStatus, Declined, Empty: The provider answered, but not the question.
            OSError, ValueError: It could not be reached or does not answer as expected.
        """
        if not self._may_go():
            raise PermissionError
        parts = urlsplit(self.provider.url)
        host, port = parts.hostname or "", parts.port or 443
        # Revoking another host clears the guard's address cache. Retry only the connection,
        # before HTTP can write any part of the question. Check every new address as usual.
        for attempt in range(2):
            addresses = resolve(host, port)
            if not self._may_go():
                raise PermissionError
            connection = _Connection(host, port, addresses, timeout, True, self._may_go, tls)
            self._connection = connection
            try:
                connection.connect()
            except OutboundConnectionBlocked:
                connection.close()
                if attempt or not self._may_go():
                    raise
            except BaseException:
                connection.close()
                raise
            else:
                break
        try:
            body = content(self.provider, self.question)
            connection.request("POST", parts.path, body=body, headers=headers(self.key))
            response = connection.getresponse()
            if not 200 <= response.status < 300:
                raise BadStatus(response.status)
            data = response.read(_MAX_ANSWER_BYTES + 1)
        finally:
            connection.close()
        if len(data) > _MAX_ANSWER_BYTES:
            raise ValueError("The answer of the provider is too long.")
        return self._text(json.loads(data))

    def _text(self, reply: Any) -> str:
        try:
            choice = reply["choices"][0]
            message = choice["message"]
            text, refusal = message.get("content"), message.get("refusal")
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ValueError("The provider does not answer as expected.") from None
        if refusal or choice.get("finish_reason") == "content_filter":
            raise Declined
        if not isinstance(text, str) or not text.strip():
            raise Empty
        if self.key in text:
            raise ValueError("The provider repeats the key.")
        shown = "".join(c for c in text if c.isspace() or c.isprintable())
        return shown.strip()[:_MAX_ANSWER]
