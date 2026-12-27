"""How ``pebbo serve`` ends: planned work first, then the open conversations, all within a few seconds."""

import asyncio
import contextlib
import socket
import sys
from types import FrameType
from typing import Any

import uvicorn
from fastapi import FastAPI
from loguru import logger
from uvicorn.config import STARTUP_FAILURE

# How long an open conversation may go on with what it had begun. The server would break it off a second
# later (``timeout_graceful_shutdown``) and write that into its window like a crash.
CONVERSATION_SECONDS = 2.0


class Server(uvicorn.Server):
    """uvicorn waits for open pages before it tells the app to stop. Until then reminders and routines
    would go on although the owner stopped Pebbo, so they end before that."""

    def __init__(self, app: FastAPI, **options: Any) -> None:
        super().__init__(uvicorn.Config(app, **options))
        self._app = app

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        # The server looks for the signal only a moment later. A handler may only set flags.
        self._app.state.begin_nothing()
        super().handle_exit(sig, frame)

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        # Side by side: a tool that takes long to end must not keep the open pages waiting.
        # The core itself waits for all that was planned before it closes (pebbo.app).
        planned = asyncio.create_task(self._stop_planned())
        ending = asyncio.create_task(self._end_conversations())
        try:
            await super().shutdown(sockets)
        finally:
            ending.cancel()
            await planned

    async def _stop_planned(self) -> None:
        try:
            await self._app.state.stop_planned()
        except Exception as error:
            logger.error("Could not stop everything Pebbo had planned: {}", type(error).__name__)

    async def _end_conversations(self) -> None:
        await asyncio.sleep(CONVERSATION_SECONDS)
        try:
            await self._app.state.end_conversations()
        except Exception as error:
            logger.error("Could not end every open conversation: {}", type(error).__name__)


def run(app: FastAPI, **options: Any) -> None:
    """Serve the core until Ctrl+C. Ends the process with an error if it could not start."""
    server = Server(app, **options)
    with contextlib.suppress(KeyboardInterrupt):
        server.run()
    if not server.started:
        sys.exit(STARTUP_FAILURE)
