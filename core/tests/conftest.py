"""Test-wide network rules that pytest-socket does not cover on its own.

pytest-socket patches ``socket.socket.connect``. On Windows, asyncio's event loop connects
and sends datagrams through the IOCP proactor instead, so those calls are limited to
loopback here as well.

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
from parallel import pytest_configure, pytest_report_header  # noqa: F401 - rules for several processes
from ports import release_silent_ports  # noqa: F401 - a fixture for every test
from pytest_socket import SocketConnectBlockedError

# Ollama's default port.
LOCAL_MODEL_PORT = 11434
# The hosts on which a test tried that port. A test can check that it never did.
refused_model_connections: list[str] = []


def _no_local_model(address: Any) -> None:
    """Refuse the default port of a model server before anything leaves the process."""
    if isinstance(address, tuple) and len(address) >= 2 and address[1] == LOCAL_MODEL_PORT:
        refused_model_connections.append(str(address[0]))
        raise ConnectionRefusedError(
            errno.ECONNREFUSED, "Tests never reach a model server on its default port"
        )


# pytest-socket calls this for every connection it allows, and puts it back after each test.
_connect = pytest_socket._true_connect


def _connect_without_model(inst: socket.socket, *args: Any) -> Any:
    _no_local_model(args[0] if args else None)
    return _connect(inst, *args)


pytest_socket._true_connect = _connect_without_model  # type: ignore[assignment]
socket.socket.connect = _connect_without_model  # type: ignore[method-assign,assignment]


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


def _loopback_only(address: Any) -> None:
    host = address[0] if isinstance(address, tuple) and address else None
    if host is None:
        return
    try:
        if ipaddress.ip_address(str(host).split("%", 1)[0]).is_loopback:
            return
    except ValueError:
        pass
    raise SocketConnectBlockedError(["127.0.0.1", "::1"], str(host))


if sys.platform == "win32":
    from asyncio.windows_events import IocpProactor

    _proactor_connect = IocpProactor.connect
    _sendto = IocpProactor.sendto

    def _guarded_connect(self: Any, conn: Any, address: Any) -> Any:
        _loopback_only(address)
        _no_local_model(address)
        return _proactor_connect(self, conn, address)

    def _guarded_sendto(self: Any, conn: Any, buf: Any, flags: int = 0, addr: Any = None) -> Any:
        _loopback_only(addr)
        return _sendto(self, conn, buf, flags, addr)

    IocpProactor.connect = _guarded_connect  # type: ignore[method-assign]
    IocpProactor.sendto = _guarded_sendto  # type: ignore[method-assign]
