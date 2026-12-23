"""HTTP requests to services at home, such as Ollama, that can never take a detour.

What people say goes to the language model, so these requests ignore proxies from the
environment and the system settings, refuse every address that is not local and do not follow
redirects. The runtime network guard checks the connection as well.
"""

from __future__ import annotations

import http.client
import json
import socket
import urllib.request
from typing import Any
from urllib.parse import urlsplit

from pebbo.netguard import is_local_address


class NotLocalError(ValueError):
    """The address leads outside this computer and the home network."""


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None  # urllib then raises HTTPError with the redirect's status.


def _refuse_credentials(url: str) -> None:
    # Before the address is taken apart: an unescaped password can look like a host or a port,
    # and libraries quote those in their errors.
    if "@" in url:
        raise ValueError("The address must not contain a user name or password.")


def server_url(base_url: str) -> str:
    """The address without its path. Raises ``ValueError`` if it contains credentials."""
    _refuse_credentials(base_url)
    parts = urlsplit(base_url)
    return f"{parts.scheme}://{parts.netloc}"


def check_local(url: str) -> None:
    """Refuse an address unless everything it resolves to is local.

    Raises:
        NotLocalError: The host is, or resolves to, a public address.
        ValueError: The address is not a valid http(s) address or contains credentials.
        OSError: The host name cannot be resolved.
    """
    _refuse_credentials(url)
    parts = urlsplit(url)
    host = parts.hostname
    if parts.scheme not in ("http", "https") or not host:
        raise ValueError("The address must start with http:// or https://.")
    if is_local_address(host):
        return
    port = parts.port or (443 if parts.scheme == "https" else 80)
    # A public IP address resolves to itself and is refused here as well.
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not infos or not all(is_local_address(str(info[4][0])) for info in infos):
        raise NotLocalError("Pebbo only sends this request to this computer or the home network.")


def fetch(url: str, body: dict[str, Any] | None = None, *, timeout: float) -> bytes:
    """GET ``url``, or POST ``body`` as JSON to it. Raises ``OSError`` or ``ValueError``."""
    check_local(url)
    request = urllib.request.Request(  # noqa: S310 - the scheme is checked above
        url,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"} if body is not None else {},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects())
    try:
        with opener.open(request, timeout=timeout) as response:
            return bytes(response.read())
    except http.client.HTTPException as error:
        raise OSError("The service does not answer with valid HTTP.") from error
