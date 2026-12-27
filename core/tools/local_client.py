"""What the voice test tools share: a connection to Pebbo that never leaves this computer.

The tools talk to a running ``pebbo serve`` like the PC app does. Four things keep them local:

- aiortc asks a public STUN server for this computer's address unless it is given an empty
  list of ICE servers. :func:`peer_connection` always gives it that empty list.
- The core's address must be this computer (:func:`local_url`), and HTTP redirects are not
  followed, so a request cannot be sent on to another host.
- :func:`core_session` does the same for a tool that keeps a session or opens a WebSocket.
- :func:`install_guard` switches on Pebbo's runtime network guard for the tool's process.
"""

from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import urlsplit


class Unreachable(RuntimeError):
    """Nothing answered at the address."""


def local_url(url: str) -> str:
    """The base address of a core on this computer, such as ``http://127.0.0.1:8100``.

    Raises:
        ValueError: The address is not plain HTTP on this computer.
    """
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if parts.scheme != "http" or parts.username or parts.password or not loopback:
        raise ValueError(
            "The test tools only talk to a core on this computer, such as http://127.0.0.1:8100."
        )
    if parts.path.strip("/") or parts.query or parts.fragment:
        raise ValueError("Give only the core's address, without a path.")
    return f"http://{parts.netloc}"


def install_guard() -> None:
    """Block every connection of this process to a public address, like the core does."""
    from pebbo import netguard
    from pebbo.runtime import prepare_environment

    prepare_environment(offline=True)
    netguard.install()


def ice_configuration() -> Any:
    """WebRTC without ICE servers: the tool and the core find each other on this computer."""
    from aiortc import RTCConfiguration

    return RTCConfiguration(iceServers=[])


def peer_connection() -> Any:
    """A WebRTC connection that contacts no STUN or TURN server."""
    from aiortc import RTCPeerConnection

    return RTCPeerConnection(ice_configuration())


def core_session() -> Any:
    """An aiohttp session for a core on this computer: no proxy, and a redirect ends the request.

    Also for a WebSocket, for which aiohttp has no option of its own against redirects.
    """
    import aiohttp

    async def refuse(*_arguments: Any) -> None:
        raise RuntimeError("The core answered with a redirect, which is not followed.")

    trace = aiohttp.TraceConfig()
    trace.on_request_redirect.append(refuse)
    return aiohttp.ClientSession(trust_env=False, trace_configs=[trace])


def conversation_url(url: str, address: str) -> str:
    """The WebSocket address that the core at ``url`` named, if it is one of that same core.

    Raises:
        ValueError: It leads anywhere else.
    """
    core, named = urlsplit(local_url(url)), urlsplit(address)
    if named.scheme != "ws" or (named.hostname, named.port or 80) != (core.hostname, core.port or 80):
        raise ValueError("The core named an address that is not its own.")
    return address


async def request_json(url: str, path: str, method: str = "GET", body: dict[str, Any] | None = None) -> Any:
    """Call the core at ``url`` and return its JSON answer, ``None`` for an empty one.

    Redirects are refused and proxies from the environment are ignored.

    Raises:
        Unreachable: Nothing answered.
        RuntimeError: The core answered with an error or a redirect.
    """
    import aiohttp

    address = f"{local_url(url)}{path}"
    try:
        async with (
            aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=60)) as session,
            session.request(method, address, json=body, allow_redirects=False) as response,
        ):
            if response.status >= 300:
                raise RuntimeError(f"{method} {path}: the core answered {response.status}")
            return None if response.status == 204 else await response.json()
    except (aiohttp.ClientConnectionError, TimeoutError) as error:
        raise Unreachable(f"{method} {path}: no answer ({type(error).__name__})") from None
