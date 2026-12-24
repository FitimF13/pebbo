"""Ports of 127.0.0.1 that nobody else can take while a test relies on them."""

from __future__ import annotations

import socket

_silent: list[socket.socket] = []


def silent_port() -> int:
    """A port on which nothing answers. It stays bound without listening until the tests end, so
    no stand-in of another test process can appear there."""
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))
    _silent.append(holder)
    return int(holder.getsockname()[1])
