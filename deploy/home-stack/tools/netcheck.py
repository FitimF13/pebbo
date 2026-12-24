"""Isolation probe of the home stack's sandbox container.

Home Assistant and Music Assistant share this container's network. The probe shows, without
sending a single packet, that this network has no route to the internet and that names from
outside the stack are not handed to a resolver. The services start only after it passed.

    netcheck.py           print the report as JSON, exit 0 if the network is sealed, else 1
    netcheck.py --hold    the same, then keep the network alive and keep checking it

While it holds the network, the probe repeats its check every few seconds and ends with exit
code 1 as soon as the network is no longer sealed. The network belongs to this container, so
it is meant to go away with it rather than stay open.
"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

# Addresses reserved for documentation (RFC 5737, RFC 3849). They are routed like any public
# address, and nothing answers on them.
PROBES = ("192.0.2.1", "198.51.100.1", "203.0.113.1", "2001:db8::1")
EMBEDDED_RESOLVER = "127.0.0.11"
RESOLV_CONF = Path("/etc/resolv.conf")
# Seconds between two checks while the network is held.
HOLD_INTERVAL = 5.0


def has_route(address: str) -> bool:
    """Ask the kernel for a route. Connecting a datagram socket sends nothing."""
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.connect((address, 9))
    except OSError:
        return False
    return True


def nameservers(resolv_conf: str) -> list[str]:
    """The resolvers this container asks."""
    return [
        fields[1]
        for line in resolv_conf.splitlines()
        if len(fields := line.split()) >= 2 and fields[0] == "nameserver"
    ]


def forwarders(resolv_conf: str) -> list[str] | None:
    """Where Docker's resolver passes unknown names on, if Docker noted it in the file."""
    match = re.search(r"^#\s*ExtServers:\s*\[(.*)\]\s*$", resolv_conf, re.MULTILINE)
    if match is None:
        return None
    return match.group(1).split()


def _is_loopback(server: str) -> bool:
    try:
        return ipaddress.ip_address(server).is_loopback
    except ValueError:
        return False  # Docker writes a resolver of the host as "host(address)".


def report(resolv_conf: str, route: Callable[[str], bool] = has_route) -> dict[str, Any]:
    """Check routes and name resolution and list what is not sealed."""
    routes = {address: route(address) for address in PROBES}
    servers = nameservers(resolv_conf)
    passed_on = forwarders(resolv_conf)
    problems = [f"There is a route to {address}." for address, found in routes.items() if found]
    problems += [
        f"Names are resolved by {server} instead of Docker's own resolver."
        for server in servers
        if server != EMBEDDED_RESOLVER
    ]
    if not servers:
        problems.append("No resolver is configured, so Docker's own resolver is not in use.")
    problems += [
        f"Unknown names are passed on to {server}." for server in passed_on or [] if not _is_loopback(server)
    ]
    return {
        "sealed": not problems,
        "routes": routes,
        "nameservers": servers,
        "forwarders": passed_on,
        "problems": problems,
    }


def main(
    arguments: Sequence[str],
    resolv_conf: Path = RESOLV_CONF,
    route: Callable[[str], bool] = has_route,
    wait: Callable[[float], bool] | None = None,
) -> int:
    """Print the verdict and return the exit code.

    ``wait`` pauses between two checks of ``--hold`` and returns true to end holding. By
    default nothing ends it but the end of the container.
    """

    def verdict() -> dict[str, Any]:
        try:
            text = resolv_conf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        return report(text, route)

    result = verdict()
    print(json.dumps(result), flush=True)
    if not result["sealed"]:
        return 1
    if "--hold" in arguments:
        wait = wait or threading.Event().wait
        while not wait(HOLD_INTERVAL):
            result = verdict()
            if not result["sealed"]:
                print(json.dumps(result), flush=True)
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
