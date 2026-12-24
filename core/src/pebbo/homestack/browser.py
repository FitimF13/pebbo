"""Checks from outside that the running gateway limits what a browser requests.

Asks the three loopback ports the way a browser would and compares the policies in the answers
with those this version of Pebbo sends. It shows that the policies arrive, not that a browser
follows them: that is what ``core/tests/test_homestack_browser.py`` is for.
"""

from __future__ import annotations

import http.client

from pebbo.homestack.container.gateway import (
    HOME_ASSISTANT,
    MUSIC_ASSISTANT,
    Origins,
    page_headers,
    service_headers,
)
from pebbo.homestack.layout import LOOPBACK, MUSIC_ASSISTANT_PORT, Settings

POLICIES = ("Content-Security-Policy", "Permissions-Policy")
_LABELS = {HOME_ASSISTANT: "Home Assistant", MUSIC_ASSISTANT: "Music Assistant"}


def _ask(port: int, path: str, place: str) -> tuple[int, http.client.HTTPMessage]:
    """The status and headers for a request as a browser sends it, without following a redirect."""
    connection = http.client.HTTPConnection(LOOPBACK, port, timeout=5.0)
    try:
        connection.request("GET", path, headers={"Sec-Fetch-Dest": place, "Accept": "text/html"})
        answer = connection.getresponse()
        return answer.status, answer.headers
    finally:
        connection.close()


def _lacking(headers: http.client.HTTPMessage, expected: dict[str, str]) -> str:
    """The policies an answer does not carry as expected. A service may add some of its own."""
    return " and ".join(
        name for name in POLICIES if name in expected and expected[name] not in (headers.get_all(name) or [])
    )


def problems(settings: Settings) -> list[str]:
    """What speaks against the protection of the browser. Empty if it is in place."""
    ports = {HOME_ASSISTANT: settings.port, MUSIC_ASSISTANT: MUSIC_ASSISTANT_PORT}
    origins = Origins.of(settings.page_port, *ports.values())
    found = []
    try:
        status, headers = _ask(settings.page_port, "/", "document")
        if status != 200:
            found.append(f"The local page answers with status {status}.")
        if lacking := _lacking(headers, page_headers(origins)):
            found.append(f"The local page does not carry this version's {lacking}.")
        for name, port in ports.items():
            status, headers = _ask(port, "/", "document")
            if status != 303 or not (headers["Location"] or "").startswith(f"{origins.page}/#{name}/"):
                found.append(f"{_LABELS[name]} opens in a browser outside the local page.")
            _, headers = _ask(port, "/", "iframe")
            if lacking := _lacking(headers, service_headers(origins, name)):
                found.append(f"{_LABELS[name]}'s pages do not carry this version's {lacking}.")
    except (OSError, http.client.HTTPException) as error:
        found.append(f"The local page or a service does not answer a browser ({type(error).__name__}).")
    return found
