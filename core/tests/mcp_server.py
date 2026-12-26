"""Serve a synthetic MCP app on its own loopback socket."""

import socket
import ssl
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from unittest import mock

import uvicorn
from starlette.types import ASGIApp
from tls import Authority

from pebbo.tools import mcp


@contextmanager
def mcp_url(app: ASGIApp, tls: ssl.SSLContext | None = None) -> Iterator[str]:
    """The address of the running app, over HTTPS if ``tls`` holds a certificate."""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        config = uvicorn.Config(app, log_level="warning")
        if tls is not None:
            config.load()
            config.ssl = tls
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, args=([listener],), daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.05)
            assert server.started
            yield f"{'http' if tls is None else 'https'}://127.0.0.1:{port}/mcp"
        finally:
            server.should_exit = True
            thread.join(5)
            assert not thread.is_alive()


@lru_cache(maxsize=1)
def authority() -> Authority:
    return Authority()


@contextmanager
def trusted() -> Iterator[None]:
    """Pebbo trusts the authority of the stand-ins, and only that one, with the usual checks."""
    with mock.patch.object(mcp, "local_anchors", authority().trusted):
        yield


@contextmanager
def https_url(app: ASGIApp) -> Iterator[str]:
    """Like :func:`mcp_url` for a stand-in that wants a token: Pebbo sends one over HTTPS only."""
    with trusted(), mcp_url(app, authority().server("127.0.0.1", "localhost")) as url:
        yield url
