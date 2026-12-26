"""``python -m pebbo.relay``: serve a relay with settings from the environment (docs/relay.md)."""

import ipaddress
import logging
import os
import sys
from collections.abc import Mapping
from typing import Any

from pebbo.relay.service import HASH, MESSAGE_BYTES, ROUTE, Relay, relay_app

# No access log: it would repeat addresses. Compression would let a small message grow large, and
# sealed bytes do not get smaller. A side that no longer answers is noticed within 40 seconds.
SERVER_OPTIONS: dict[str, Any] = {
    "access_log": False,
    "log_config": None,
    "log_level": "warning",
    "server_header": False,
    "ws": "websockets-sansio",
    "ws_max_size": MESSAGE_BYTES,
    "ws_per_message_deflate": False,
    "ws_ping_interval": 20.0,
    "ws_ping_timeout": 20.0,
}


class SettingsError(ValueError):
    """A setting is missing or cannot be used. The message never repeats its value."""


def settings(environ: Mapping[str, str]) -> tuple[dict[str, str], dict[str, Any]]:
    """The admitted instances and the options of the server."""
    instances: dict[str, str] = {}
    for entry in environ.get("PEBBO_RELAY_INSTANCES", "").split():
        route, _, key_hash = entry.partition(":")
        if not ROUTE.fullmatch(route) or not HASH.fullmatch(key_hash) or route in instances:
            raise SettingsError("PEBBO_RELAY_INSTANCES needs route:hash entries, one per instance.")
        instances[route] = key_hash
    if not instances:
        raise SettingsError("PEBBO_RELAY_INSTANCES is empty, so no Pebbo could use this relay.")
    host = environ.get("PEBBO_RELAY_HOST", "127.0.0.1")
    port = environ.get("PEBBO_RELAY_PORT", "8443")
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        raise SettingsError("PEBBO_RELAY_HOST must be an IP address of this computer.") from None
    if not (port.isascii() and port.isdigit()) or not 1 <= int(port) <= 65535:
        raise SettingsError("PEBBO_RELAY_PORT must be a port number.")
    options: dict[str, Any] = {**SERVER_OPTIONS, "host": host, "port": int(port), "proxy_headers": False}
    certificate, key = environ.get("PEBBO_RELAY_CERTIFICATE", ""), environ.get("PEBBO_RELAY_KEY", "")
    proxy = environ.get("PEBBO_RELAY_PROXY", "")
    if bool(certificate) != bool(key):
        raise SettingsError("PEBBO_RELAY_CERTIFICATE and PEBBO_RELAY_KEY belong together.")
    if certificate:
        options |= {"ssl_certfile": certificate, "ssl_keyfile": key}
    if proxy:
        # Only then a header may say where a connection comes from, and only from this address.
        try:
            trusted = str(ipaddress.ip_address(proxy))
        except ValueError:
            raise SettingsError("PEBBO_RELAY_PROXY must be the IP address of the proxy.") from None
        options |= {"proxy_headers": True, "forwarded_allow_ips": trusted}
    if not certificate and not loopback and not proxy:
        raise SettingsError(
            "Without a certificate the relay answers only on this computer or behind PEBBO_RELAY_PROXY."
        )
    return instances, options


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        instances, options = settings(os.environ)
    except SettingsError as error:
        print(error, file=sys.stderr)
        return 2

    import uvicorn

    uvicorn.run(relay_app(Relay(instances)), **options)
    return 0


if __name__ == "__main__":
    sys.exit(main())
