"""The real phone app away from home: its own code against two whole cores and a real relay.

This side makes up two households, serves them and a relay on this computer's loopback address, and
lets the app's test ``apps/mobile/src/App.stage.test.tsx`` play the phone and the owner's browser. It
needs Node and the installed app, so it does not run where only the core is set up.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import socket
import time
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import uvicorn
from relay_home import Household, admit, relay_server, run
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send
from test_approvals import LOCK, OFF, FakeHome

from pebbo import phones
from pebbo.app import create_app
from pebbo.chat import ChatModel, TextChat
from pebbo.delivery import delivery_for
from pebbo.remote.link import RelayLink
from pebbo.remote.storage import RelayBook
from pebbo.store import Person
from pebbo.tools.registry import ToolContext

APP = Path(__file__).resolve().parents[2] / "apps" / "mobile"
VITEST = APP / "node_modules" / "vitest" / "vitest.mjs"
NODE = shutil.which("node")
SECONDS = 240


class HomeNetwork:
    """Lets the phone's direct requests come from an address of the home network, as they do at home.

    Over loopback they would say nothing about where the phone is. ``/stage/state`` is only for the
    test: where Pebbo thinks the owner is and what waits for them, without a request of the phone.
    """

    def __init__(self, app: ASGIApp, household: Household) -> None:
        self._app, self._household = app, household

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] == "/stage/state":
            delivery = delivery_for(self._household.store)
            owner = self._household.owner.id
            place = delivery.assess(owner, delivery.now()).place
            waiting = [reminder.text for reminder in delivery.book.outbox(owner)]
            return await JSONResponse({"place": place, "waiting": waiting})(scope, receive, send)
        if scope["type"] == "http" and scope["path"].startswith("/api/app/"):
            scope = {**scope, "client": ("192.168.1.40", 50000)}
        await self._app(scope, receive, send)


def talking(household: Household) -> tuple[TextChat, list[Any]]:
    """A chat without a model. It repeats what it was told, unlocks the door and reminds of the tea."""
    registries: list[Any] = []

    async def reply(phone_id: int, person: Person, text: str, pairing: str) -> Any:
        if "aufschliessen" in text:
            context = ToolContext(
                household.store, person, origin=f"phone:{phone_id}", requester=person, pairing=pairing
            )
            await registries[0].call(OFF, LOCK, context)
        if "Tee" in text:
            household.store.add_reminder(person.id, "Tee abgiessen", time.time())
        answer = f"{household.owner.name} hat gehört: {text}"
        return SimpleNamespace(answer=answer, emotion="happy", actions=[])

    chat = TextChat(household.store, lambda: ChatModel("http://127.0.0.1:9", "none", "none"))
    chat.reply = reply  # type: ignore[method-assign]
    return chat, registries


@contextlib.asynccontextmanager
async def served(household: Household) -> AsyncIterator[dict[str, Any]]:
    """This household's core on a port of its own, and what the app's test needs to know of it."""
    chat, registries = talking(household)
    app = create_app(store=household.store, chat=chat)
    registries.append(app.state.approvals.registry)
    app.state.approvals.add_source(FakeHome(app.state.approvals.registry))
    server = uvicorn.Server(uvicorn.Config(HomeNetwork(app, household), log_config=None, access_log=False))
    with socket.create_server(("127.0.0.1", 0)) as listener:
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        while not server.started:
            await asyncio.sleep(0.01)
        try:
            yield {
                "address": f"http://127.0.0.1:{listener.getsockname()[1]}",
                "owner": household.owner.id,
                "name": household.owner.name,
            }
        finally:
            server.should_exit = True
            await serving


@pytest.mark.skipif(NODE is None or not VITEST.exists(), reason="needs Node and the installed app")
def test_the_app_uses_two_pebbos_over_a_relay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])
    monkeypatch.setattr(RelayLink.__init__, "__kwdefaults__", {"delays": (0.05, 0.2)})
    households = []
    for name in ("Alex", "Robin"):
        (tmp_path / name).mkdir()
        household = Household(tmp_path / name, name)
        household.give_identity()
        household.store.add_reminder(household.owner.id, f"Blumen von {name}", time.time() + 86_400)
        household.store.add_memory(household.owner.id, "fact", f"{name} mag Tee")
        households.append(household)

    async def test() -> None:
        async with relay_server() as (relay, port), contextlib.AsyncExitStack() as stack:
            address = f"ws://127.0.0.1:{port}"
            homes = []
            for household in households:
                book = RelayBook(household.store)
                book.save(address, True, shown="")
                setting = book.setting()
                assert setting is not None
                admit(relay, setting.admission)
                homes.append(await stack.enter_async_context(served(household)))
            stage = json.dumps({"relay": address, "homes": homes})
            assert NODE is not None
            app = await asyncio.create_subprocess_exec(
                NODE,
                str(VITEST),
                "run",
                "src/App.stage.test.tsx",
                cwd=APP,
                env={**os.environ, "PEBBO_STAGE": stage, "NO_COLOR": "1"},
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            try:
                said, _ = await app.communicate()
            finally:
                if app.returncode is None:
                    app.kill()
                    await app.wait()
            report = said.decode("utf-8", "replace")
            assert app.returncode == 0, report
            assert "skipped" not in report, report

    run(test, SECONDS)
