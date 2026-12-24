"""TCP forwarder of the home stack's gateway container.

The gateway is the only container with a published port. It accepts connections on the
ports Docker publishes on this computer's loopback address and relays them, byte for byte,
to Home Assistant and Music Assistant inside the sealed network. It opens connections only
to the targets named on its command line and never resolves any other name.

    forward.py PORT=HOST:PORT [PORT=HOST:PORT ...]    relay each local port to its target
    forward.py --probe HOST:PORT [HOST:PORT ...]      exit 0 if every target accepts a connection
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
import sys
from collections.abc import Sequence
from dataclasses import dataclass

CONNECT_TIMEOUT = 10.0
PROBE_TIMEOUT = 3.0
CHUNK = 64 * 1024
MAX_CONNECTIONS = 256


@dataclass(frozen=True)
class Route:
    """One published port and the service it leads to."""

    listen_port: int
    host: str
    port: int


def _port(text: str) -> int:
    port = int(text)
    if not 0 < port < 65536:
        raise ValueError(f"not a port: {text}")
    return port


def parse_target(text: str) -> tuple[str, int]:
    """Split ``host:port``."""
    host, separator, port = text.rpartition(":")
    if not separator or not host:
        raise ValueError(f"expected HOST:PORT, got {text!r}")
    return host, _port(port)


def parse_route(text: str) -> Route:
    """Split ``port=host:port``."""
    listen, separator, target = text.partition("=")
    if not separator:
        raise ValueError(f"expected PORT=HOST:PORT, got {text!r}")
    host, port = parse_target(target)
    return Route(_port(listen), host, port)


async def _close(writer: asyncio.StreamWriter) -> None:
    writer.close()
    with contextlib.suppress(OSError, asyncio.CancelledError):
        await writer.wait_closed()


async def _pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Copy one direction until its sender is done, then pass the end of the stream on."""
    try:
        while data := await reader.read(CHUNK):
            writer.write(data)
            await writer.drain()
    except OSError:
        return
    with contextlib.suppress(OSError, RuntimeError):
        if writer.can_write_eof():
            writer.write_eof()


async def relay(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    route: Route,
    slots: asyncio.Semaphore,
) -> None:
    """Relay one accepted connection to the route's target."""
    if slots.locked():
        await _close(client_writer)
        return
    async with slots:
        try:
            target_reader, target_writer = await asyncio.wait_for(
                asyncio.open_connection(route.host, route.port), CONNECT_TIMEOUT
            )
        except (OSError, TimeoutError):
            await _close(client_writer)
            return
        try:
            await asyncio.gather(_pump(client_reader, target_writer), _pump(target_reader, client_writer))
        finally:
            await _close(target_writer)
            await _close(client_writer)


async def serve(routes: Sequence[Route], bind: str) -> list[asyncio.Server]:
    """Start one listener per route."""
    slots = asyncio.Semaphore(MAX_CONNECTIONS)
    servers = []
    for route in routes:

        async def accept(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter, route: Route = route
        ) -> None:
            await relay(reader, writer, route, slots)

        servers.append(await asyncio.start_server(accept, bind, route.listen_port))
    return servers


async def probe(targets: Sequence[tuple[str, int]]) -> bool:
    """Return whether every target accepts a connection."""
    for host, port in targets:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), PROBE_TIMEOUT)
        except (OSError, TimeoutError):
            return False
        await _close(writer)
    return True


async def _run(routes: Sequence[Route]) -> None:
    stop = asyncio.Event()
    with contextlib.suppress(NotImplementedError):
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    # Inside the container. Docker publishes these ports on the computer's loopback address only.
    servers = await serve(routes, "0.0.0.0")  # noqa: S104
    for route in routes:
        print(f"forwarding port {route.listen_port} to {route.host}:{route.port}", flush=True)
    await stop.wait()
    for server in servers:
        server.close()


def main(arguments: Sequence[str]) -> int:
    try:
        if arguments and arguments[0] == "--probe":
            targets = [parse_target(text) for text in arguments[1:]]
            if not targets:
                raise ValueError("--probe needs at least one HOST:PORT")
            return 0 if asyncio.run(probe(targets)) else 1
        routes = [parse_route(text) for text in arguments]
        if not routes:
            raise ValueError("no routes given")
    except ValueError as error:
        print(f"forward.py: {error}", file=sys.stderr)
        return 2
    asyncio.run(_run(routes))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
