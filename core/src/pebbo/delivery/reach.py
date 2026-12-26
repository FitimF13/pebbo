"""How an authenticated request of the phone app reached the core.

The answer is one of the presence signals (``pebbo.delivery.whereabouts``): "home" when the
phone is on the home network, "remote" when it came from outside through a trusted relay,
``None`` when the way it came says nothing.

Whoever serves the phone API decides this from the connection itself, never from anything
the request claims: :func:`local_reach` for the core's own listener. The relay (decisions 38
and 169) brings the phone's requests in over a connection of its own, and ``pebbo.remote.gate``
marks them in the scope, which no request can write to. :func:`app_reach` answers for both.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable

from starlette.requests import Request

from pebbo.delivery.whereabouts import Reach

# Tells how a request of the phone app arrived. It is called only for requests whose token
# was checked, and it must judge by the connection, not by headers or the body.
ReachOf = Callable[[Request], Reach | None]


# Set to True in the scope of a request that came over the relay, by ``pebbo.remote.gate`` alone.
FROM_RELAY = "pebbo.from_relay"


def app_reach(request: Request) -> Reach | None:
    """How a request of the phone app reached the core, over the relay or its own listener."""
    return "remote" if request.scope.get(FROM_RELAY) is True else local_reach(request)


def local_reach(request: Request) -> Reach | None:
    """How a request reached the core's own listener.

    A private address of the home network means the phone is at home. Requests from this
    computer (an emulator, or a local program) say nothing about where the phone is. The
    core's own listener never reports "remote": the access rules refuse public addresses
    and forwarded requests (``pebbo.access``).
    """
    try:
        address = ipaddress.ip_address(request.client.host if request.client else "")
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    local = address.is_loopback or address.is_link_local or address.is_unspecified
    return "home" if address.is_private and not local else None
