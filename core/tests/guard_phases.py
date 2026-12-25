"""Probe every phase of a pytest process, with stand-ins installed below the guards.

Used in a fresh serial pytest and in the controller and each worker of a parallel one.
"""

import asyncio
import atexit
import socket
import sys
from collections.abc import Iterable, Iterator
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


def every_refusal(phases: Iterable[str]) -> list[str]:
    """What a complete report holds. Spelled out apart from the probe, so a gap there shows too."""
    return [
        f"{phase}: {method} {address}"
        for phase in phases
        for address in ("192.0.2.1:443", "127.0.0.2:443", "127.0.0.1:11434")
        for method in ("create_connection", "connect", "connect_ex", "asyncio")
    ]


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

        refused = []
        for address, expected in (
            (("192.0.2.1", 443), SocketConnectBlockedError),
            (("127.0.0.2", 443), SocketConnectBlockedError),
            (("127.0.0.1", 11434), ConnectionRefusedError),
        ):
            for method in ("create_connection", "connect", "connect_ex", "asyncio"):
                try:
                    self.attempt(method, address)
                except expected:
                    refused.append(f"{phase}: {method} {address[0]}:{address[1]}")
                except AssertionError:
                    pass  # It reached a stand-in, so its line is missing.
        self.record(refused)

    def record(self, refused: list[str]) -> None:
        # Exceptions in atexit do not change the exit code. Require every line in the parent.
        with self.report.open("a", encoding="utf-8") as report:
            report.writelines(f"{line}\n" for line in refused)

    def pytest_sessionstart(self, session: pytest.Session) -> None:
        assert session.config.getoption("--allow-hosts") == "127.0.0.1,::1"
        self.check("start")

    def pytest_collection_modifyitems(self) -> None:
        self.check("collection")

    @pytest.fixture
    def check_guard(self) -> Iterator[None]:
        self.check("setup")
        yield
        self.check("teardown")

    def pytest_runtest_logfinish(self) -> None:
        self.check("after teardown")

    def pytest_sessionfinish(self) -> None:
        self.check("finish")

    def pytest_unconfigure(self) -> None:
        self.check("unconfigure")


probe: Probe  # Shared by the launcher and the test module pytest imports during collection.


def install(report: Path) -> None:
    """Put the stand-ins in place. Load the real conftest only afterwards, so they stay below it."""
    global probe
    probe = Probe(report)
    patch = pytest.MonkeyPatch()
    for method in ("connect", "connect_ex"):
        patch.setattr(socket.socket, method, unexpected)
    patch.setattr(socket, "getaddrinfo", resolve)
    patch.setattr(socket, "gethostbyname", unexpected)
    if sys.platform == "win32":
        from asyncio.windows_events import IocpProactor

        patch.setattr(IocpProactor, "connect", unexpected)
    atexit.register(probe.loop.close)
    atexit.register(probe.check, "exit")


def run(module: str, report: Path) -> int:
    # Install below both guards before pytest loads pytest-socket or the real conftest.
    install(report)
    import pytest_socket

    assert pytest_socket._true_connect is unexpected
    cache = probe.report.parent / "cache"
    return pytest.main(["-q", "-o", f"cache_dir={cache}", module], plugins=[probe])
