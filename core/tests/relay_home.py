"""A whole core and a relay in one event loop, both only on this computer's loopback address."""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from clients import LOCAL_ADDRESS, LOCAL_URL
from fastapi import FastAPI

from pebbo import identity
from pebbo.phones import token_hash
from pebbo.relay import Relay, RelayLimits, relay_app
from pebbo.relay.__main__ import SERVER_OPTIONS
from pebbo.store import Phone, Store


@contextlib.asynccontextmanager
async def relay_server(
    limits: RelayLimits | None = None, port: int = 0, tls: dict[str, Any] | None = None
) -> AsyncIterator[tuple[Relay, int]]:
    """A relay that admits nobody yet, and its port. Admit with :func:`admit`."""
    relay = Relay({}, limits)
    server = uvicorn.Server(uvicorn.Config(relay_app(relay), **SERVER_OPTIONS, **(tls or {}), lifespan="off"))
    with socket.create_server(("127.0.0.1", port)) as listener:
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        while not server.started:
            await asyncio.sleep(0.01)
        try:
            yield relay, listener.getsockname()[1]
        finally:
            server.should_exit = True
            await serving


def admit(relay: Relay, admission: str) -> None:
    route, _, key_hash = admission.partition(":")
    relay._instances[route] = key_hash


class Household:
    """An instance with a made-up owner, its app, and the owner's browser on the same computer."""

    def __init__(self, directory: Path, name: str = "Alex") -> None:
        self.store = Store(directory / "pebbo.sqlite3")
        self.owner = self.store.add_person(name, "owner")
        self.fingerprint = ""

    def phone(self, person_id: int | None = None, name: str = "Testhandy") -> tuple[Phone, str]:
        """A phone that has used its token at home once."""
        token, code = secrets.token_urlsafe(32), secrets.token_hex(8)
        self.store.create_phone_pairing(person_id or self.owner.id, token_hash(code), 9e12)
        phone = self.store.redeem_phone_pairing(token_hash(code), name, token_hash(token), 5)
        assert phone is not None and self.store.touch_phone(phone.id)
        return phone, token

    def give_identity(self) -> str:
        assert self.store.path is not None
        code = identity.request_change(self.store.path).code
        self.fingerprint = identity.confirm_change(self.store.path, code).fingerprint
        return self.fingerprint


@contextlib.asynccontextmanager
async def running(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """The app with its services started, and the control centre's client."""
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app, client=LOCAL_ADDRESS)
        async with httpx.AsyncClient(transport=transport, base_url=LOCAL_URL, timeout=20) as client:
            yield client


async def until(check: Callable[[], Any], seconds: float = 10) -> None:
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(0.01)


def run(test: Callable[[], Awaitable[None]], seconds: float = 40) -> None:
    async def bounded() -> None:
        async with asyncio.timeout(seconds):
            await test()

    asyncio.run(bounded())


__all__ = ["Household", "admit", "relay_server", "run", "running", "until"]
