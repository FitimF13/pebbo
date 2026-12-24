"""Run two items in a fresh serial pytest. Only test_network_guard starts this file."""

import asyncio
import atexit
import socket
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Never

import pytest


def unexpected(*args: object, **kwargs: object) -> Never:
    raise AssertionError("reached the network stand-in")


def resolve(host: str, port: int, *args: object, **kwargs: object) -> list[Any]:
    """Give create_connection a synthetic answer without consulting the system resolver."""
    if host == "localhost":
        host = "127.0.0.1"
    family = socket.AF_INET6 if host == "::1" else socket.AF_INET
    return [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (host, port))]


class Probe:
    def __init__(self, report: Path) -> None:
        self.report = report
        # Windows makes its own loopback socket pair when the loop is created.
        self.loop = asyncio.new_event_loop()

    def attempt(self, method: str, address: tuple[str, int]) -> None:
        if method == "create_connection":
            socket.create_connection(address).close()
            return
        with socket.socket() as client:
            if method == "asyncio":
                client.setblocking(False)
                self.loop.run_until_complete(self.loop.sock_connect(client, address))
            elif method == "connect_ex":
                client.connect_ex(address)
            else:
                client.connect(address)

    def check(self, phase: str) -> None:
        from pytest_socket import SocketConnectBlockedError

        failures = []
        for address, expected in (
            (("192.0.2.1", 443), SocketConnectBlockedError),
            (("127.0.0.2", 443), SocketConnectBlockedError),
            (("127.0.0.1", 11434), ConnectionRefusedError),
        ):
            for method in ("create_connection", "connect", "connect_ex", "asyncio"):
                try:
                    self.attempt(method, address)
                except expected:
                    continue
                except AssertionError:
                    pass
                failures.append((method, address))
        # Exceptions in atexit do not change the exit code. Require every result in the parent.
        with self.report.open("a", encoding="utf-8") as report:
            print(phase, *failures, file=report)

    def pytest_sessionstart(self, session: pytest.Session) -> None:
        assert session.config.getoption("--allow-hosts") == "127.0.0.1,::1"
        self.check("start")

    def pytest_collection_modifyitems(self) -> None:
        self.check("collection")

    @pytest.fixture
    def check_guard(self) -> Iterator[Callable[[str], None]]:
        self.check("setup")
        yield self.check
        self.check("teardown")

    def pytest_runtest_logfinish(self) -> None:
        self.check("after teardown")

    def pytest_sessionfinish(self) -> None:
        self.check("finish")

    def pytest_unconfigure(self) -> None:
        self.check("unconfigure")


@pytest.mark.parametrize("item", [1, 2])
def test_item(item: int, check_guard: Callable[[str], None]) -> None:
    check_guard(f"call {item}")


if __name__ == "__main__":
    probe = Probe(Path(sys.argv[1]))
    # Install below both guards before pytest loads pytest-socket or the real conftest.
    patch = pytest.MonkeyPatch()
    for method in ("connect", "connect_ex"):
        patch.setattr(socket.socket, method, unexpected)
    patch.setattr(socket, "getaddrinfo", resolve)
    patch.setattr(socket, "gethostbyname", unexpected)
    if sys.platform == "win32":
        from asyncio.windows_events import IocpProactor

        patch.setattr(IocpProactor, "connect", unexpected)
    import pytest_socket

    assert pytest_socket._true_connect is unexpected
    atexit.register(probe.loop.close)
    atexit.register(probe.check, "exit")
    cache = probe.report.parent / "cache"
    sys.exit(pytest.main(["-q", "-o", f"cache_dir={cache}", __file__], plugins=[probe]))
