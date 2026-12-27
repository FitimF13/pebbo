"""The test suite must never reach the network beyond loopback."""

import asyncio
import errno
import os
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import conftest
import pytest
import pytest_socket
from conftest import LOCAL_MODEL_PORT, refused_model_connections
from guard_phases import every_refusal, resolve, unexpected
from loguru import logger
from pytest_socket import SocketConnectBlockedError

from pebbo import netguard, runtime
from pebbo.__main__ import main
from pebbo.local_http import fetch


def test_guard_covers_the_whole_pytest_process(tmp_path: Path) -> None:
    report = tmp_path / "phases"
    # The stand-ins live in this child only. Never inherit a request to start workers.
    environment = {**os.environ, "PEBBO_DATA_DIR": str(tmp_path / "instance")}
    environment.pop("PYTEST_ADDOPTS", None)
    result = subprocess.run(  # noqa: S603 - fixed script and interpreter
        [sys.executable, str(Path(__file__).with_name("guard_items.py")), str(report)],
        cwd=Path(__file__).parents[1],
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    phases = [
        "start",
        "module import",
        "collection",
        "setup",
        "call 1",
        "teardown",
        "after teardown",
        "setup",
        "call 2",
        "teardown",
        "after teardown",
        "finish",
        "unconfigure",
        "exit",
    ]
    assert report.read_text(encoding="utf-8").splitlines() == every_refusal(phases)


@pytest.mark.parametrize(("family", "host"), [(socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")])
def test_guard_allows_our_own_listener(family: socket.AddressFamily, host: str) -> None:
    try:
        listener = socket.create_server((host, 0), family=family)
    except OSError as error:
        if family == socket.AF_INET6 and error.errno in {
            errno.EAFNOSUPPORT,
            errno.EPROTONOSUPPORT,
            errno.EADDRNOTAVAIL,
        }:
            pytest.skip("IPv6 loopback unavailable")
        raise
    with listener:
        listener.settimeout(2)
        address = listener.getsockname()
        assert address[1] != LOCAL_MODEL_PORT
        for method in ("connect", "connect_ex", "asyncio"):
            with socket.socket(family) as client:
                client.settimeout(2)
                if method == "connect":
                    client.connect(address)
                elif method == "connect_ex":
                    assert client.connect_ex(address) == 0
                else:
                    client.setblocking(False)
                    with asyncio.Runner() as runner:
                        loop = runner.get_loop()
                        runner.run(asyncio.wait_for(loop.sock_connect(client, address), 2))
                peer, _ = listener.accept()
                with peer:
                    assert peer.getpeername() == client.getsockname()


@pytest.fixture
def offline(monkeypatch: pytest.MonkeyPatch) -> Iterator[asyncio.Runner]:
    """Keep even a failing negative test away from DNS and real services."""

    # Fail before opening a client if a registration is missing. Replacing only the
    # delegates below would leave an unwrapped socket method free to contact a service.
    assert socket.socket.connect.__module__ == pytest_socket.__name__
    assert pytest_socket._true_connect is conftest._guarded_connect
    assert socket.socket.connect_ex is conftest._guarded_connect_ex
    if sys.platform == "win32":
        from asyncio.windows_events import IocpProactor

        assert IocpProactor.connect is conftest._guarded_proactor_connect
        assert IocpProactor.sendto is conftest._guarded_sendto

    with asyncio.Runner() as runner:
        # The runner has made its own socket pair before we replace the underlying methods.
        monkeypatch.setattr(socket, "getaddrinfo", resolve)
        monkeypatch.setattr(socket, "gethostbyname", unexpected)
        monkeypatch.setattr("conftest._connect", unexpected)
        monkeypatch.setattr("conftest._connect_ex", unexpected)
        if sys.platform == "win32":
            monkeypatch.setattr("conftest._proactor_connect", unexpected)
            monkeypatch.setattr("conftest._sendto", unexpected)
        yield runner


def test_names_of_other_hosts_are_never_looked_up(monkeypatch: pytest.MonkeyPatch) -> None:
    # The stand-ins sit below the guard, so even a broken guard asks nobody here.
    asked: list[tuple[str, int]] = []

    def below(host: str, port: int, family: int, kind: int, proto: int, flags: int) -> list[Any]:
        if not flags & socket.AI_NUMERICHOST:
            asked.append((host, port))
            return resolve(host, port)
        raise socket.gaierror(socket.EAI_NONAME, "synthetic")

    names = ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo")
    for name in names:
        assert getattr(socket, name) is getattr(conftest, f"_guarded_{name}")
        monkeypatch.setattr(f"conftest._{name}", below if name == "getaddrinfo" else unexpected)

    async def look_up() -> None:
        await asyncio.get_running_loop().getaddrinfo("provider.example", 443)

    for attempt in (
        lambda: socket.getaddrinfo("provider.example", 443),
        lambda: socket.create_connection(("provider.example", 443)),
        lambda: asyncio.run(look_up()),
        lambda: socket.gethostbyname("provider.example"),
        lambda: socket.gethostbyname_ex("provider.example"),
        lambda: socket.gethostbyaddr("provider.example"),
        lambda: socket.gethostbyaddr("192.0.2.1"),
        lambda: socket.getnameinfo(("192.0.2.1", 443), 0),
    ):
        with pytest.raises(socket.gaierror):
            attempt()
    assert not asked
    # What needs no server still works.
    for host in ("localhost", "127.0.0.1", "192.0.2.1", "::1"):
        assert socket.getaddrinfo(host, 443) == resolve(host, 443)
    assert len(asked) == 4


def test_outbound_connections_are_blocked(offline: asyncio.Runner) -> None:
    with (
        pytest.raises(SocketConnectBlockedError),
        socket.create_connection(("192.0.2.1", 443), timeout=1),
    ):
        pass


def test_asyncio_connections_are_blocked_too(offline: asyncio.Runner) -> None:
    async def connect() -> None:
        await asyncio.open_connection("192.0.2.1", 443)

    with pytest.raises(SocketConnectBlockedError):
        offline.run(connect())


def test_proactor_blocks_datagrams(offline: asyncio.Runner) -> None:
    if sys.platform != "win32":
        pytest.skip("Windows IOCP only")
    assert isinstance(offline.get_loop(), asyncio.ProactorEventLoop)
    with socket.socket(type=socket.SOCK_DGRAM) as client, pytest.raises(SocketConnectBlockedError):
        client.setblocking(False)
        offline.run(offline.get_loop().sock_sendto(client, b"test", ("192.0.2.1", 443)))


def test_no_test_reaches_a_model_server_on_this_computer(offline: asyncio.Runner) -> None:
    # A developer's computer may run Ollama. Whether it does must not change a test.
    async def connect() -> None:
        await asyncio.open_connection("127.0.0.1", LOCAL_MODEL_PORT)

    refused_model_connections.clear()
    for host in ("127.0.0.1", "localhost"):
        with (
            pytest.raises(ConnectionRefusedError, match="Tests never reach"),
            socket.create_connection((host, LOCAL_MODEL_PORT), timeout=1),
        ):
            pass
    with pytest.raises(ConnectionRefusedError, match="Tests never reach"):
        offline.run(connect())
    with pytest.raises(OSError, match="Tests never reach"):
        fetch(f"http://127.0.0.1:{LOCAL_MODEL_PORT}/v1/chat/completions", {}, timeout=1, limit=100)
    assert len(refused_model_connections) >= 4
    refused_model_connections.clear()
    with socket.socket() as client, pytest.raises(ConnectionRefusedError, match="Tests never reach"):
        client.connect_ex(("127.0.0.1", LOCAL_MODEL_PORT))
    assert refused_model_connections == ["127.0.0.1"]
    refused_model_connections.clear()


def test_ipv6_model_port_is_refused(offline: asyncio.Runner) -> None:
    refused_model_connections.clear()
    try:
        with (
            pytest.raises(ConnectionRefusedError, match="Tests never reach"),
            socket.create_connection(("::1", LOCAL_MODEL_PORT), timeout=1),
        ):
            pass
    except OSError as error:
        if error.errno in {errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT}:
            pytest.skip("IPv6 sockets unavailable")
        raise
    assert refused_model_connections == ["::1"]
    refused_model_connections.clear()


# TEST-NET-1 is reserved for documentation. It is no public address to the runtime guard, just
# like the home network, so only the test guard can stop these connections.
def _attempts(offline: asyncio.Runner) -> list[str]:
    def connect_ex() -> int:
        with socket.socket() as client:
            return client.connect_ex(("192.0.2.1", 443))

    async def connect() -> None:
        await asyncio.open_connection("192.0.2.1", 443)

    def attempt(action: Callable[[], object]) -> str:
        try:
            action()
        except Exception as error:
            return type(error).__name__
        return "connected"

    return [
        attempt(lambda: socket.create_connection(("192.0.2.1", 443), timeout=1)),
        attempt(connect_ex),
        attempt(lambda: offline.run(connect())),
    ]


@pytest.mark.parametrize("command", ["setup", "doctor", "serve", "download-models"])
def test_the_test_guard_stays_in_force_while_a_command_runs(
    command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offline: asyncio.Runner
) -> None:
    during: list[str] = []
    guard_installed: list[bool] = []

    def probe(*_args: object, **_options: object) -> None:
        guard_installed.append(netguard._installed)
        during.extend(_attempts(offline))
        raise RuntimeError("stop here")

    for name in [name for name in os.environ if name.startswith("PEBBO_")]:
        monkeypatch.delenv(name)
    for name in ("PATH", *runtime._PRIVACY_ENVIRONMENT, "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"):
        monkeypatch.setenv(name, os.environ.get(name, ""))  # Restored after the command changed them.
    monkeypatch.setenv("PEBBO_DATA_DIR", str(tmp_path / "instance"))
    monkeypatch.setenv("PEBBO_WHISPER_DEVICE", "cpu")
    monkeypatch.setattr("pebbo.setup.install.run_setup", probe)
    monkeypatch.setattr("pebbo.setup.doctor.run_doctor", probe)
    monkeypatch.setattr("pebbo.voice.models.preload", probe)
    before = socket.socket.connect
    try:
        assert main([command]) == 1
        assert guard_installed == [True]
        assert during == ["SocketConnectBlockedError"] * 3
        assert _attempts(offline) == ["SocketConnectBlockedError"] * 3
    finally:
        netguard.uninstall()
        logger.remove()  # A command may have added this test's own standard error.

    assert socket.socket.connect is before
    assert _attempts(offline) == ["SocketConnectBlockedError"] * 3
