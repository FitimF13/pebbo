"""The test suite must never reach the network beyond loopback."""

import asyncio
import os
import socket
from collections.abc import Callable
from pathlib import Path

import pytest
from loguru import logger
from pytest_socket import SocketConnectBlockedError

from pebbo import netguard, runtime
from pebbo.__main__ import main


def test_outbound_connections_are_blocked() -> None:
    with (
        pytest.raises(SocketConnectBlockedError),
        socket.create_connection(("192.0.2.1", 443), timeout=1),
    ):
        pass


def test_asyncio_connections_are_blocked_too() -> None:
    async def connect() -> None:
        await asyncio.open_connection("192.0.2.1", 443)

    with pytest.raises(SocketConnectBlockedError):
        asyncio.run(connect())


# TEST-NET-1 is reserved for documentation. It is no public address to the runtime guard, just
# like the home network, so only the test guard can stop these connections.
def _attempts() -> list[str]:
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
        attempt(lambda: asyncio.run(connect())),
    ]


@pytest.mark.parametrize("command", ["setup", "doctor", "serve", "download-models"])
def test_the_test_guard_stays_in_force_while_a_command_runs(
    command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    during: list[str] = []
    guard_installed: list[bool] = []

    def probe(*_args: object, **_options: object) -> None:
        guard_installed.append(netguard._installed)
        during.extend(_attempts())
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
        assert during == ["SocketConnectBlockedError"] * 2
        assert _attempts() == ["SocketConnectBlockedError"] * 2
    finally:
        netguard.uninstall()
        logger.remove()  # A command may have added this test's own standard error.

    assert socket.socket.connect is before
    assert _attempts() == ["SocketConnectBlockedError"] * 2
