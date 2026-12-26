"""Who may reach the core over the network.

The control centre and the PC app have no sign-in, so they answer only on this computer.
Pebbo bodies and paired phones authenticate with their own token and may connect from the
home network, never from a public address. A paired second instance (the office Pebbo) may
deliver handoffs from the home network or a private VPN. This lets the core listen on the
local network (``PEBBO_HOST=0.0.0.0``) without opening the control centre to it.

Where a request comes from is the address of its network connection and nothing else. The
core therefore runs without proxy header support (``SERVER_OPTIONS``), and a request that
carries the forwarding headers of a proxy, or that has no network address at all, is refused.
A proxy that adds no such headers cannot be recognised: behind it every request looks local,
so the core must not run behind a reverse proxy (decision 106).
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pebbo.netguard import is_local_address

# How uvicorn must serve the core for these rules to hold. Proxy headers stay off, so the
# rules see the address of the real connection and never one that a request claims for
# itself. There is no access log, which would repeat paths and queries, and uvicorn's errors
# go through Pebbo's own log (see pebbo.logs) instead of a log configuration of its own.
# Only bodies use WebSockets: their messages are small (see pebbo.devices.sessions), and one
# that no longer answers, for example after its power was cut, is noticed within 40 seconds.
SERVER_OPTIONS: dict[str, Any] = {
    "proxy_headers": False,
    "server_header": False,
    "access_log": False,
    "log_config": None,
    "log_level": "warning",
    "ws_max_size": 64 * 1024,
    "ws_ping_interval": 20.0,
    "ws_ping_timeout": 20.0,
    # A conversation runs as long as its page is open. Ctrl+C must end Pebbo without waiting for that:
    # until then it would listen, remind and run routines although the owner stopped it.
    "timeout_graceful_shutdown": 3,
}

# Paths a body on the home network may use.
BODY_PATHS = ("/xiaozhi/",)
# Paths another paired Pebbo instance may use, also over a private VPN such as Headscale.
PEER_PATHS = ("/api/peer/",)
# Paths a paired phone on the home network may use. Every route except pairing needs the
# phone's token (see pebbo.phones).
APP_PATHS = ("/api/app/",)
# Paths of devices with their own token. They are not browsers, so requests with an Origin
# header are refused there.
TOKEN_PATHS = BODY_PATHS + PEER_PATHS + APP_PATHS

# Headers a proxy adds when it passes on a request for someone else. The address of such a
# connection is the proxy's, so it says nothing about where the request comes from.
RELAY_HEADERS = (b"forwarded", b"x-forwarded-for", b"x-forwarded-host", b"x-real-ip")

# A Host header under which the control centre and the PC app are opened on this computer.
_LOCAL_HOST = re.compile(r"(localhost|127\.0\.0\.1|\[::1\])(:[0-9]{1,5})?")

# What a refused request gets as its answer, with status 403. ``pebbo doctor`` knows a running
# core by it when the core listens on a network address and so refuses doctor's own request.
REFUSAL = b"Not available from this address."

# Headers for every answer: no other site may frame a page of Pebbo, load its answers as a
# resource, guess their type or learn its addresses from a link.
_ANSWER_HEADERS = (
    (b"x-frame-options", b"SAMEORIGIN"),
    (b"content-security-policy", b"frame-ancestors 'self'"),
    (b"cross-origin-resource-policy", b"same-origin"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"same-origin"),
)


def _address(scope: Scope) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    client = scope.get("client")
    if not client:
        return None
    try:
        address = ipaddress.ip_address(client[0])
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def _headers(scope: Scope, name: bytes) -> list[str]:
    """Every value of a header, in lower case."""
    return [
        bytes(value).decode("latin-1").strip().lower()
        for key, value in scope.get("headers", [])
        if key.lower() == name
    ]


def _from_this_computer(scope: Scope) -> bool:
    """Whether a loopback request really comes from a page of Pebbo on this computer.

    A web page on any other site, open in the owner's browser, can also send requests to
    127.0.0.1. Browsers mark them with their Origin and their fetch metadata, and DNS
    rebinding shows up as a foreign Host header. So the Host must name this computer, an
    Origin must be that same host, and another site may only open a page, as a link does.
    """
    hosts = _headers(scope, b"host")
    if len(hosts) != 1 or _LOCAL_HOST.fullmatch(hosts[0]) is None:
        return False
    origins = _headers(scope, b"origin")
    if origins and origins not in ([f"http://{hosts[0]}"], [f"https://{hosts[0]}"]):
        return False
    sites = _headers(scope, b"sec-fetch-site")
    if all(site in ("same-origin", "none") for site in sites):
        return True
    mode, destination = _headers(scope, b"sec-fetch-mode"), _headers(scope, b"sec-fetch-dest")
    return scope.get("method") == "GET" and mode == ["navigate"] and destination == ["document"]


def _clean(path: str) -> bool:
    """Whether a path has no tricks like ``/api/app/../control/``."""
    return "\\" not in path and not any(part in (".", "..") for part in path.split("/"))


def allowed(scope: Scope) -> bool:
    """Whether a request may reach this path from where it comes from."""
    address = _address(scope)
    if address is None or any(_headers(scope, name) for name in RELAY_HEADERS):
        # Without the address of a network connection, or with the forwarding headers of a
        # proxy, nobody knows where a request comes from. There is no exception for clients
        # inside the process.
        return False
    path = str(scope.get("path", ""))
    if path.startswith(TOKEN_PATHS) and (_headers(scope, b"origin") or not _clean(path)):
        # Bodies, phones and other instances are not browsers; a browser page must not speak for them.
        return False
    if address.is_loopback:
        return path.startswith(TOKEN_PATHS) or _from_this_computer(scope)
    if path.startswith(PEER_PATHS):
        return is_local_address(str(address)) and not address.is_link_local and not address.is_multicast
    return path.startswith(BODY_PATHS + APP_PATHS) and address.is_private and not address.is_link_local


class LocalAccess:
    """ASGI middleware that refuses requests and WebSockets from where they are not allowed."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._app(scope, receive, send)
            return
        if not allowed(scope):
            await self._refuse(scope, send)
            return
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        async def answer(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", []), *_ANSWER_HEADERS]}
            await send(message)

        await self._app(scope, receive, answer)

    @staticmethod
    async def _refuse(scope: Scope, send: Send) -> None:
        if scope["type"] == "websocket":
            # Closing before accepting answers the handshake with 403.
            await send({"type": "websocket.close", "code": 4403})
            return
        if scope["type"] != "http":
            return
        headers = [
            (b"content-type", b"text/plain"),
            (b"content-length", str(len(REFUSAL)).encode()),
            *_ANSWER_HEADERS,
        ]
        await send({"type": "http.response.start", "status": 403, "headers": headers})
        await send({"type": "http.response.body", "body": REFUSAL})
