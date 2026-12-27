"""Test clients that connect like real ones: from an address, under a host name.

The access rules (``pebbo.access``) have no exception for clients inside the process, so a
test names the address it comes from.
"""

from typing import Any

from fastapi.testclient import TestClient
from starlette.types import ASGIApp

from pebbo.store import Store

# The control centre and the PC app, opened in a browser on the computer the core runs on.
LOCAL_URL = "http://127.0.0.1:8100"
LOCAL_ADDRESS = ("127.0.0.1", 50000)


def local_client(app: ASGIApp, *, raise_server_exceptions: bool = True) -> TestClient:
    """A client on this computer, as the owner's browser or a local tool is."""
    return TestClient(
        app, base_url=LOCAL_URL, client=LOCAL_ADDRESS, raise_server_exceptions=raise_server_exceptions
    )


def change_shown(client: TestClient, path: str, change: dict[str, Any], **options: Any) -> Any:
    """Change an integration like a page that was just loaded: with the address it shows."""
    route, number = path.rsplit("/", 1)
    entries = client.get(route, **options).json()
    shown = next((entry["url"] for entry in entries if entry["id"] == int(number)), "gone")
    return client.patch(path, json={"shown": shown, **change}, **options)


def remove_shown(client: TestClient, path: str) -> Any:
    """Remove an integration like a page that was just loaded."""
    route, number = path.rsplit("/", 1)
    shown = next((entry["url"] for entry in client.get(route).json() if entry["id"] == int(number)), "gone")
    return client.request("DELETE", path, json={"shown": shown})


def change_entry(store: Store, server_id: int, **change: Any) -> None:
    """Change an integration in the store as it is now."""
    server = store.mcp_server(server_id)
    assert server is not None
    seen = bool(server.token or server.locked)
    store.update_mcp_server(server_id, shown=server.url, had_token=seen, **change)
