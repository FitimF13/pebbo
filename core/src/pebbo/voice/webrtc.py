"""Four faults of the libraries under a conversation in the browser, worked around in this process only.

1. asyncio on Windows (Python 3.12): when a datagram went to a port that nobody has any more, the next read
   reports it. If the report comes between two reads, the transport never reads again. A conversation that
   begins just as another page closes then gets no connection.
2. asyncio on Windows: closing a transport while a datagram is still on its way never finishes. aioice waits
   for that without a limit, so the conversation stays in the core.
3. asyncio on Windows: a read that fails never gives its buffer back, and asyncio takes 256 KiB for each.
   Since the port goes on reading (1), a page that is gone costs a buffer for every packet to it. A small
   buffer makes the loss small and does not end it.
4. Pipecat 1.16: a connection that does not come about is closed after a minute, and the closing cancels
   itself. Its UDP port and a task stay until Pebbo ends.

Nothing here connects again, asks another host or changes what the network guard allows.
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any

import aioice.ice
from loguru import logger
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection

# How long one UDP port may take to close, and one connection with all of its ports.
PORT_SECONDS = 0.5
CONNECTION_SECONDS = 5.0

# The longest datagram a port takes whole. It assumes that those of a conversation fit into an Ethernet frame
# (1500 bytes). Windows cuts a longer one, and the port goes on reading.
DATAGRAM_BYTES = 4096

# "Nobody there", as Windows names it for a datagram: connection reset, port unreachable.
_NOBODY_THERE = (10054, 1234)

_connection_made = aioice.ice.StunProtocol.connection_made
_error_received = aioice.ice.StunProtocol.error_received
_close_port = aioice.ice.StunProtocol.close
_close_connection = SmallWebRTCConnection._close
# The event loop itself keeps tasks only weakly.
_closing: set[asyncio.Task[None]] = set()


def keep_connections_sound() -> None:
    """Install the workarounds. Calling it again changes nothing."""
    SmallWebRTCConnection._close = _close_to_the_end  # type: ignore[method-assign]
    if sys.platform == "win32":
        aioice.ice.StunProtocol.connection_made = _read_little  # type: ignore[method-assign]
        aioice.ice.StunProtocol.error_received = _go_on_reading  # type: ignore[method-assign]
        aioice.ice.StunProtocol.close = _close_in_time  # type: ignore[method-assign]


def _read_little(self: Any, transport: Any) -> None:
    _connection_made(self, transport)
    # It comes before the first read. The transport of another event loop has no such limit.
    if hasattr(transport, "max_size"):
        transport.max_size = DATAGRAM_BYTES


def _go_on_reading(self: Any, exc: Exception) -> None:
    _error_received(self, exc)
    if getattr(exc, "winerror", None) in _NOBODY_THERE:
        asyncio.get_running_loop().call_soon(_read_again, self.transport)


def _read_again(transport: Any) -> None:
    # Private names of asyncio. test_webrtc.py fails if a new Python calls them otherwise.
    # The transport of another event loop has none of them, and not the fault either.
    if hasattr(transport, "_read_fut") and transport._read_fut is None and not transport.is_closing():
        transport._loop_reading()


async def _close_in_time(self: Any) -> None:
    # On a closed transport it does nothing. It also comes if whoever waits here is cancelled.
    asyncio.get_running_loop().call_later(PORT_SECONDS, self.transport.abort)
    await _close_port(self)


async def _close_to_the_end(self: SmallWebRTCConnection) -> None:
    task = asyncio.create_task(_close_with_limit(self), name="close a WebRTC connection")
    _closing.add(task)
    task.add_done_callback(_closing.discard)
    await asyncio.shield(task)


async def _close_with_limit(connection: SmallWebRTCConnection) -> None:
    try:
        async with asyncio.timeout(CONNECTION_SECONDS):
            await _close_connection(connection)
    except TimeoutError:
        logger.warning("A WebRTC connection did not close within {} s", CONNECTION_SECONDS)
