"""Conversations in the browser begin and end although another page closes at the same moment.

On real UDP ports of this computer. Without ``pebbo.voice.webrtc``, Python 3.12 on Windows fails the tests of
the ports, except the one with the packet that is too long, and Pipecat 1.16 the next one on every system.
"""

from __future__ import annotations

import asyncio
import gc
import socket
import sys
import time
import tracemalloc
from collections.abc import Iterator

import aioice.ice
import pytest
from aiortc import RTCConfiguration, RTCPeerConnection
from aiortc.mediastreams import AudioStreamTrack
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection

from pebbo.voice import webrtc

only_windows = pytest.mark.skipif(sys.platform != "win32", reason="a fault of asyncio on Windows")


class Receiver:
    """In the place of aioice's connection: counts what arrives at a port and whether it was closed."""

    def __init__(self) -> None:
        self.got = 0
        self.lost = 0

    def data_received(self, data: bytes, component: int) -> None:
        self.got += 1

    def protocol_lost(self, protocol: object) -> None:
        self.lost += 1


@pytest.fixture(autouse=True)
def sound(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for owner, name in (
        (aioice.ice.StunProtocol, "connection_made"),
        (aioice.ice.StunProtocol, "error_received"),
        (aioice.ice.StunProtocol, "close"),
        (SmallWebRTCConnection, "_close"),
    ):
        monkeypatch.setattr(owner, name, getattr(owner, name))  # Put back afterwards.
    monkeypatch.setattr(aioice.ice, "get_host_addresses", lambda **_which: ["127.0.0.1"])
    webrtc.keep_connections_sound()
    webrtc.keep_connections_sound()
    yield


async def port() -> tuple[Receiver, aioice.ice.StunProtocol]:
    receiver = Receiver()
    _, protocol = await asyncio.get_running_loop().create_datagram_endpoint(
        lambda: aioice.ice.StunProtocol(receiver),  # type: ignore[arg-type]
        local_addr=("127.0.0.1", 0),
    )
    protocol.local_candidate = aioice.Candidate("x", 1, "udp", 1, "127.0.0.1", 1, "host")
    return receiver, protocol


@only_windows
def test_a_port_goes_on_reading_after_a_page_closed() -> None:
    async def play() -> int:
        receiver, protocol = await port()
        here = protocol.transport.get_extra_info("sockname")
        with (
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other,
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as gone,
        ):
            gone.bind(("127.0.0.1", 0))
            nobody = gone.getsockname()
            gone.close()
            # A packet comes in, and "nobody there" for one of ours before the next read begins.
            other.sendto(b"\xffdata", here)
            await protocol.send_data(b"check", nobody)
            time.sleep(0.005)
            await asyncio.sleep(0.03)
            for _ in range(3):
                other.sendto(b"\xffdata", here)
                await asyncio.sleep(0.02)
        await protocol.close()
        return receiver.got

    async def often() -> list[int]:
        return [await play() for _ in range(10)]

    assert asyncio.run(often()) == [4] * 10


@only_windows
def test_packets_to_a_page_that_is_gone_keep_no_memory() -> None:
    """asyncio keeps the buffer of a read that fails. 200 of them would be 50 MB."""

    async def play() -> int:
        receiver, protocol = await port()
        here = protocol.transport.get_extra_info("sockname")
        with (
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other,
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as gone,
        ):
            gone.bind(("127.0.0.1", 0))
            nobody = gone.getsockname()
            gone.close()
            gc.collect()
            before = tracemalloc.get_traced_memory()[0]
            for _ in range(200):
                await protocol.send_data(b"check", nobody)
                await asyncio.sleep(0.001)
            gc.collect()
            kept = tracemalloc.get_traced_memory()[0] - before
            other.sendto(b"\xffdata", here)
            await asyncio.sleep(0.05)
        await protocol.close()
        assert receiver.got == 1
        return kept

    tracemalloc.start()
    try:
        kept = asyncio.run(play())
    finally:
        tracemalloc.stop()
    assert kept < 1_700_000  # Two buffers of 4 KiB each, whatever the core is set to.


@only_windows
def test_a_port_goes_on_reading_after_a_packet_that_is_too_long() -> None:
    """Windows cuts such a packet. The next ones arrive whole."""

    async def play() -> int:
        receiver, protocol = await port()
        here = protocol.transport.get_extra_info("sockname")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other:
            for size in (webrtc.DATAGRAM_BYTES + 1, 60_000, webrtc.DATAGRAM_BYTES, 1_500):
                other.sendto(b"\xff" * size, here)
                await asyncio.sleep(0.02)
        await protocol.close()
        return receiver.got

    assert asyncio.run(play()) == 4


@only_windows
def test_a_port_closes_while_a_packet_is_on_its_way() -> None:
    async def play() -> int:
        receiver, protocol = await port()
        await protocol.send_data(b"bye", protocol.transport.get_extra_info("sockname"))
        await asyncio.wait_for(protocol.close(), webrtc.PORT_SECONDS + 1)
        return receiver.lost

    async def often() -> list[int]:
        return await asyncio.gather(*(play() for _ in range(10)))

    assert asyncio.run(often()) == [1] * 10


def count_ports(monkeypatch: pytest.MonkeyPatch) -> set[object]:
    ports: set[object] = set()
    made, lost = aioice.ice.StunProtocol.connection_made, aioice.ice.StunProtocol.connection_lost

    def opened(self: aioice.ice.StunProtocol, transport: asyncio.DatagramTransport) -> None:
        ports.add(id(self))
        made(self, transport)

    def closed(self: aioice.ice.StunProtocol, exc: Exception | None) -> None:
        ports.discard(id(self))
        lost(self, exc)

    monkeypatch.setattr(aioice.ice.StunProtocol, "connection_made", opened)
    monkeypatch.setattr(aioice.ice.StunProtocol, "connection_lost", closed)
    return ports


async def asked_for_a_connection_and_gone() -> SmallWebRTCConnection:
    page = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    page.addTrack(AudioStreamTrack())
    page.createDataChannel("pipecat")
    await page.setLocalDescription(await page.createOffer())
    connection = SmallWebRTCConnection([], connection_timeout_secs=0.4)  # type: ignore[arg-type]
    await connection.initialize(sdp=page.localDescription.sdp, type="offer")
    await page.close()
    return connection


def test_nothing_stays_open_of_pages_that_were_gone_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    ports = count_ports(monkeypatch)

    async def play() -> None:
        before = asyncio.all_tasks()
        for _ in range(3):
            await asked_for_a_connection_and_gone()
        async with asyncio.timeout(20):
            while ports or asyncio.all_tasks() - before:
                await asyncio.sleep(0.05)

    asyncio.run(play())


def test_closing_has_a_limit_and_outlives_whoever_asked_for_it(monkeypatch: pytest.MonkeyPatch) -> None:
    begun, ended = [], []

    async def slow(connection: object) -> None:
        begun.append(connection)
        await asyncio.sleep(0.1 if len(begun) == 1 else 60)
        ended.append(connection)

    monkeypatch.setattr(webrtc, "_close_connection", slow)
    monkeypatch.setattr(webrtc, "CONNECTION_SECONDS", 0.3)

    async def play() -> None:
        connection = SmallWebRTCConnection([])
        asked = asyncio.create_task(connection._close())  # type: ignore[no-untyped-call]
        await asyncio.sleep(0.02)
        asked.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asked
        await asyncio.sleep(0.2)
        assert ended == [connection]
        started = time.monotonic()
        # Does not raise, as nobody could do anything about it.
        await connection._close()  # type: ignore[no-untyped-call]
        assert time.monotonic() - started < 2 and len(ended) == 1 and not webrtc._closing

    asyncio.run(play())
