"""Test-wide network rules that pytest-socket does not cover on its own.

pytest-socket patches ``socket.socket.connect`` for individual tests. Keep the same two
hosts in force from collection through shutdown, including ``connect_ex`` and the Windows
asyncio event loop, which connects and sends datagrams through the IOCP proactor. The names of
other hosts are not looked up either: a query already leaves the computer before any connection.

Loopback is allowed, and a developer's computer may run a real model server there. Tests bring
their own stand-in on another port, so the port a model server listens on by default is refused
for every test, as on a computer without one.
"""

import errno
import ipaddress
import socket
import sys
from collections.abc import Iterator
from typing import Any

import pytest
import pytest_socket
from ports import release_silent_ports  # noqa: F401 - a fixture for every test
from pytest_socket import SocketConnectBlockedError

# Ollama's default port.
LOCAL_MODEL_PORT = 11434
# The hosts on which a test tried that port. A test can check that it never did.
refused_model_connections: list[str] = []


def _loopback_only(address: Any, conn: socket.socket | None = None) -> None:
    if not isinstance(address, tuple) or not address:
        return  # No network host, e.g. a Unix socket.
    host = address[0]
    if host not in ("127.0.0.1", "::1"):
        # Like pytest-socket, close before raising a non-OSError from a socket method.
        if conn is not None:
            conn.close()
        raise SocketConnectBlockedError(["127.0.0.1", "::1"], str(host))


def _check_connection(address: Any, conn: socket.socket | None = None) -> None:
    _loopback_only(address, conn)
    if isinstance(address, tuple) and len(address) >= 2 and address[1] == LOCAL_MODEL_PORT:
        refused_model_connections.append(str(address[0]))
        raise ConnectionRefusedError(
            errno.ECONNREFUSED, "Tests never reach a model server on its default port"
        )


# pytest-socket delegates allowed calls to _true_connect and restores it at teardown,
# even before fixture finalizers run. Both paths must keep the full guard.
_connect = pytest_socket._true_connect
_connect_ex = socket.socket.connect_ex


def _guarded_connect(inst: socket.socket, address: Any) -> None:
    _check_connection(address, inst)
    _connect(inst, address)


def _guarded_connect_ex(inst: socket.socket, address: Any) -> int:
    _check_connection(address, inst)
    return _connect_ex(inst, address)


pytest_socket._true_connect = _guarded_connect  # type: ignore[assignment]
socket.socket.connect = _guarded_connect  # type: ignore[method-assign,assignment]
socket.socket.connect_ex = _guarded_connect_ex  # type: ignore[method-assign,assignment]

# A look-up of a name asks a server outside, and with it says what a test is about. Addresses and
# localhost need none. Python and its libraries look these functions up in the module each time.
_getaddrinfo = socket.getaddrinfo
_gethostbyname = socket.gethostbyname
_gethostbyname_ex = socket.gethostbyname_ex
_gethostbyaddr = socket.gethostbyaddr
_getnameinfo = socket.getnameinfo


def _is_address(host: Any, *, loopback: bool = False) -> bool:
    text = host.decode("ascii", "replace") if isinstance(host, bytes) else host
    if text in (None, "", "localhost"):
        return True
    try:
        ip = ipaddress.ip_address(str(text))
    except ValueError:
        return False
    return ip.is_loopback or not loopback


def _guarded_getaddrinfo(
    host: Any, port: Any, family: int = 0, type: int = 0, proto: int = 0, flags: int = 0
) -> Any:
    if not _is_address(host):
        # The system still reads other spellings of an address, and refuses a name without asking anyone.
        flags |= socket.AI_NUMERICHOST
    return _getaddrinfo(host, port, family, type, proto, flags)


def _refuse_look_up(host: Any, *, loopback: bool = False) -> None:
    if not _is_address(host, loopback=loopback):
        raise socket.gaierror(socket.EAI_NONAME, "Tests never look up the names of other hosts")


def _guarded_gethostbyname(host: Any) -> Any:
    _refuse_look_up(host)
    return _gethostbyname(host)


def _guarded_gethostbyname_ex(host: Any) -> Any:
    _refuse_look_up(host)
    return _gethostbyname_ex(host)


def _guarded_gethostbyaddr(host: Any) -> Any:
    _refuse_look_up(host, loopback=True)
    return _gethostbyaddr(host)


def _guarded_getnameinfo(address: Any, flags: int) -> Any:
    if not flags & socket.NI_NUMERICHOST:
        _refuse_look_up(address[0], loopback=True)
    return _getnameinfo(address, flags)


socket.getaddrinfo = _guarded_getaddrinfo
socket.gethostbyname = _guarded_gethostbyname
socket.gethostbyname_ex = _guarded_gethostbyname_ex
socket.gethostbyaddr = _guarded_gethostbyaddr
socket.getnameinfo = _guarded_getnameinfo


@pytest.fixture
def only_stand_in_models() -> Iterator[None]:
    """A test that reached for a model server instead of its stand-in fails, whatever it asserts.

    Not for tests of commands that look for the model server themselves, such as the doctor:
    they are refused like everyone else, and that is what they expect.
    """
    refused_model_connections.clear()
    yield
    tried = list(refused_model_connections)
    refused_model_connections.clear()
    assert not tried, f"The test tried to reach a model server on this computer: {tried}"


if sys.platform == "win32":
    from asyncio.windows_events import IocpProactor

    _proactor_connect = IocpProactor.connect
    _sendto = IocpProactor.sendto

    def _guarded_proactor_connect(self: Any, conn: Any, address: Any) -> Any:
        _check_connection(address)
        return _proactor_connect(self, conn, address)

    def _guarded_sendto(self: Any, conn: Any, buf: Any, flags: int = 0, addr: Any = None) -> Any:
        _loopback_only(addr)
        return _sendto(self, conn, buf, flags, addr)

    IocpProactor.connect = _guarded_proactor_connect  # type: ignore[method-assign]
    IocpProactor.sendto = _guarded_sendto  # type: ignore[method-assign]
