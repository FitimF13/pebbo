"""Test clients that connect like real ones: from an address, under a host name.

The access rules (``pebbo.access``) have no exception for clients inside the process, so a
test names the address it comes from.
"""

from fastapi.testclient import TestClient
from starlette.types import ASGIApp

# The control centre and the PC app, opened in a browser on the computer the core runs on.
LOCAL_URL = "http://127.0.0.1:8100"
LOCAL_ADDRESS = ("127.0.0.1", 50000)


def local_client(app: ASGIApp, *, raise_server_exceptions: bool = True) -> TestClient:
    """A client on this computer, as the owner's browser or a local tool is."""
    return TestClient(
        app, base_url=LOCAL_URL, client=LOCAL_ADDRESS, raise_server_exceptions=raise_server_exceptions
    )
