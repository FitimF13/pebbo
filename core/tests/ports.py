"""Ports of 127.0.0.1 that nobody else can take while a test relies on them."""

import socket
from collections.abc import Iterator

import pytest

_silent: list[socket.socket] = []


def silent_port() -> int:
    """A port on which nothing answers. It stays bound without listening until the test ends, so
    no stand-in of another test process can appear there."""
    holder = socket.socket()
    _silent.append(holder)
    holder.bind(("127.0.0.1", 0))
    return int(holder.getsockname()[1])


@pytest.fixture(autouse=True)
def release_silent_ports() -> Iterator[None]:
    yield
    while _silent:
        _silent.pop().close()
