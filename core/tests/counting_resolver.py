"""A resolver of the tests' own that counts, in the place of the system's.

Install it below a guard: it then sees exactly the look-ups the guard lets through, and answers
them itself, so nothing leaves the computer even if the guard is broken. The system also looks up
a name that is given to a socket, so those functions have a stand-in here as well.
"""

import asyncio
import http.client
import ipaddress
import socket
from collections.abc import Callable
from typing import Any

import pytest
from pytest_socket import SocketConnectBlockedError

from pebbo import netguard

# Nobody entered this name.
STRANGER = "telemetry.example"


def _is_name(host: Any) -> bool:
    text = bytes(host).decode() if isinstance(host, bytes | bytearray) else host
    if text in (None, ""):
        return False
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return True
    return False


def _is_here(host: Any) -> bool:
    """Whether an address stays on this computer, so a broken guard still sends nothing out."""
    text = bytes(host).decode() if isinstance(host, bytes | bytearray) else host
    if text in (None, ""):
        return True  # Any address of this computer, for bind.
    address = ipaddress.ip_address(text)
    return address.is_loopback or address.is_unspecified


class Resolver:
    """``answers`` says where names lead. ``asked`` are the look-ups that would have left."""

    def __init__(self, answers: dict[str, str] | None = None) -> None:
        self.answers = dict(answers or {})
        self.asked: list[str] = []

    def _find(self, host: Any) -> str:
        name = host.decode() if isinstance(host, bytes) else host
        if not _is_name(name):
            return str(name or "127.0.0.1")
        self.asked.append(name)
        if name not in self.answers:
            raise socket.gaierror(socket.EAI_NONAME, "synthetic")
        return self.answers[name]

    def getaddrinfo(
        self, host: Any, port: Any, family: int = 0, type: int = 0, proto: int = 0, flags: int = 0
    ) -> list[Any]:
        if flags & socket.AI_NUMERICHOST and _is_name(host):
            raise socket.gaierror(socket.EAI_NONAME, "synthetic")  # As the system: nobody is asked.
        address = self._find(host)
        kind = socket.AF_INET6 if ":" in address else socket.AF_INET
        return [(kind, type or socket.SOCK_STREAM, proto, "", (address, int(port or 0)))]

    def gethostbyname(self, host: Any) -> str:
        return self._find(host)

    def gethostbyname_ex(self, host: Any) -> tuple[str, list[str], list[str]]:
        return str(host), [], [self._find(host)]

    def gethostbyaddr(self, host: Any) -> tuple[str, list[str], list[str]]:
        self.asked.append(f"reverse {host}")
        return "synthetic.example", [], [str(host)]

    def getnameinfo(self, address: Any, flags: int) -> tuple[str, str]:
        if _is_name(address[0]):
            raise socket.gaierror(socket.EAI_NONAME, "synthetic")  # As the system: nobody is asked.
        if flags & socket.NI_NUMERICHOST:
            return str(address[0]), str(address[1])
        self.asked.append(f"reverse {address[0]}")
        return "synthetic.example", str(address[1])

    def _below(self, method: Callable[..., Any]) -> Callable[..., Any]:
        """A socket method that only gets addresses, and of those only the ones of this computer."""

        def stand_in(own: socket.socket, *arguments: Any) -> Any:
            address = arguments[-1]
            if isinstance(address, tuple) and _is_name(address[0]):
                self._find(address[0])
                raise AssertionError("a name was given to a socket")
            if isinstance(address, tuple) and not _is_here(address[0]):
                raise AssertionError("an address of another computer was given to a socket")
            return method(own, *arguments)

        return stand_in

    def install(self, patch: pytest.MonkeyPatch) -> None:
        for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
            patch.setattr(socket, name, getattr(self, name))
        for name in ("connect", "connect_ex", "bind", "sendto", "sendmsg"):
            if hasattr(socket.socket, name):
                patch.setattr(socket.socket, name, self._below(getattr(socket.socket, name)))


async def _open() -> None:
    await asyncio.open_connection(STRANGER, 443)


async def _look_up() -> None:
    await asyncio.get_running_loop().getaddrinfo(STRANGER, 443)


async def _reverse() -> None:
    await asyncio.get_running_loop().getnameinfo(("192.0.2.1", 443))


async def _sock_connect() -> None:
    with socket.socket() as client:
        client.setblocking(False)
        await asyncio.get_running_loop().sock_connect(client, (STRANGER, 443))


def with_socket(action: Callable[[socket.socket], object], kind: int = socket.SOCK_STREAM) -> object:
    with socket.socket(socket.AF_INET, kind) as own:
        return action(own)


# Every way in Python to have a name nobody entered looked up.
WAYS: dict[str, Callable[[], object]] = {
    "getaddrinfo": lambda: socket.getaddrinfo(STRANGER, 443),
    "getaddrinfo, named": lambda: socket.getaddrinfo(host=STRANGER, port=443),
    "getaddrinfo, bytes": lambda: socket.getaddrinfo(STRANGER.encode(), 443),
    "getaddrinfo, full stop": lambda: socket.getaddrinfo(f"{STRANGER}.", 443),
    "getaddrinfo, below localhost": lambda: socket.getaddrinfo("telemetry.localhost", 443),
    "getaddrinfo, like an address": lambda: socket.getaddrinfo(f"127.0.0.1%{STRANGER}", 443),
    "gethostbyname": lambda: socket.gethostbyname(STRANGER),
    "gethostbyname_ex": lambda: socket.gethostbyname_ex(STRANGER),
    "gethostbyaddr, name": lambda: socket.gethostbyaddr(STRANGER),
    "gethostbyaddr, address": lambda: socket.gethostbyaddr("192.0.2.1"),
    "getnameinfo": lambda: socket.getnameinfo(("192.0.2.1", 443), 0),
    "getnameinfo, name": lambda: socket.getnameinfo((STRANGER, 443), 0),
    "getnameinfo, only numbers": lambda: socket.getnameinfo((STRANGER, 443), socket.NI_NUMERICHOST),
    "create_connection": lambda: socket.create_connection((STRANGER, 443), timeout=1),
    "connect": lambda: with_socket(lambda own: own.connect((STRANGER, 443))),
    "connect, bytes": lambda: with_socket(lambda own: own.connect((STRANGER.encode(), 443))),
    "connect, like an address": lambda: with_socket(lambda own: own.connect((f"127.0.0.1%{STRANGER}", 1))),
    "connect_ex": lambda: with_socket(lambda own: own.connect_ex((STRANGER, 443))),
    "sendto": lambda: with_socket(lambda own: own.sendto(b"x", (STRANGER, 9)), socket.SOCK_DGRAM),
    "sendto, bytes": lambda: with_socket(
        lambda own: own.sendto(b"x", (STRANGER.encode(), 9)), socket.SOCK_DGRAM
    ),
    "bind": lambda: with_socket(lambda own: own.bind((STRANGER, 0))),
    "http.client": lambda: http.client.HTTPSConnection(STRANGER, timeout=1).connect(),
    "asyncio getaddrinfo": lambda: asyncio.run(_look_up()),
    "asyncio getnameinfo": lambda: asyncio.run(_reverse()),
    "asyncio open_connection": lambda: asyncio.run(_open()),
    "asyncio sock_connect": lambda: asyncio.run(_sock_connect()),
}
# The test guard checks look-ups and connections. It does not cover these, see docs/development.md.
BEYOND_THE_TEST_GUARD = ("sendto", "sendto, bytes", "bind")
PUBLIC = "8.8.8.8"


async def _sock_connect_to_an_address() -> None:
    with socket.socket() as client:
        client.setblocking(False)
        await asyncio.get_running_loop().sock_connect(client, (PUBLIC, 443))


CONNECTIONS: dict[str, Callable[[], object]] = {
    "connect": lambda: with_socket(lambda own: own.connect((PUBLIC, 443))),
    "connect_ex": lambda: with_socket(lambda own: own.connect_ex((PUBLIC, 443))),
    "sendto": lambda: with_socket(lambda own: own.sendto(b"x", (PUBLIC, 9)), socket.SOCK_DGRAM),
    "asyncio": lambda: asyncio.run(_sock_connect_to_an_address()),
}


def _refused(ways: dict[str, Callable[[], object]], *errors: type[BaseException]) -> str:
    refused = 0
    for way in ways.values():
        try:
            way()
        except errors:
            refused += 1
        except Exception:  # noqa: S110 - it was stopped by something else, so it does not count
            pass
    return f"{refused} of {len(ways)} refused"


def both_guards(resolver: Resolver) -> list[str]:
    """What this very process refuses: with the test guard alone, then with the core's above it.

    The resolver must be below both. The last line shows that it counts at all.
    """
    resolver.asked.clear()
    covered = {name: way for name, way in WAYS.items() if name not in BEYOND_THE_TEST_GUARD}
    names = _refused(covered, socket.gaierror, SocketConnectBlockedError)
    report = [f"test guard: names {names}, {len(resolver.asked)} asked"]
    blocked = netguard.OutboundConnectionBlocked
    netguard.install()
    try:
        entries = len(netguard._allowed_hosts | netguard._allowed_ips | netguard._home_names)
        report += [
            f"core guard: names {_refused(WAYS, blocked)}, {len(resolver.asked)} asked",
            f"core guard: connections {_refused(CONNECTIONS, blocked)}, {entries} exceptions",
        ]
        netguard.allow(["", ".", "*"])
        netguard.allow_names(["", ".", "*", ".example"])
        report.append(
            f"empty and general entries: names {_refused(WAYS, blocked)}, {len(resolver.asked)} asked"
        )
    finally:
        netguard.uninstall()
    with pytest.raises(socket.gaierror):
        resolver.gethostbyname(STRANGER)
    report.append(f"without a guard: {len(resolver.asked)} asked")
    return report
