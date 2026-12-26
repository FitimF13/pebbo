"""How ``pebbo serve`` ends: planned work first, then the open pages, all within a few seconds."""

import contextlib
import socket
import sys
from typing import Any

import uvicorn
from fastapi import FastAPI
from loguru import logger
from uvicorn.config import STARTUP_FAILURE


class Server(uvicorn.Server):
    """uvicorn waits for open pages before it tells the app to stop. Until then reminders and routines
    would go on although the owner stopped Pebbo, so they end before that."""

    def __init__(self, app: FastAPI, **options: Any) -> None:
        super().__init__(uvicorn.Config(app, **options))
        self._app = app

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        try:
            await self._app.state.stop_planned()
        except Exception as error:
            logger.error("Could not stop everything Pebbo had planned: {}", type(error).__name__)
        await super().shutdown(sockets)


def run(app: FastAPI, **options: Any) -> None:
    """Serve the core until Ctrl+C. Ends the process with an error if it could not start."""
    server = Server(app, **options)
    with contextlib.suppress(KeyboardInterrupt):
        server.run()
    if not server.started:
        sys.exit(STARTUP_FAILURE)
