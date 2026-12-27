"""One run through a whole home with four marks, and a look at everything that comes out of it.

A person says one mark, a private announcement holds another, a service has a token and a calendar
an address that is as good as a password. Three conversations of one Pebbo listen at the same time:
two PC apps and a body. Everything that can go wrong does so with an error that quotes what it got.
Then the marks are looked for wherever Pebbo writes or shows something.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import voice_stage
from clients import local_client
from fake_ollama import fake_ollama
from loguru import logger
from mcp.server import MCPServer
from mcp_server import https_url, mcp_url
from ports import silent_port
from starlette.types import Message, Receive, Scope, Send
from test_captions import captions_of, reminded
from test_turn_speakers import GUEST
from voice_stage import Stage

from pebbo import logs, netguard
from pebbo.app import create_app
from pebbo.config import ServerConfig
from pebbo.logs import configure_logging
from pebbo.setup import speech
from pebbo.setup.doctor import run_doctor
from pebbo.store import Store
from pebbo.tools.mcp import McpTools
from pebbo.tools.registry import ToolContext, ToolRegistry, ToolResult

SAID = "Saturnringe"
ASKED = f"Wie viele {SAID} gibt es eigentlich?"
ANSWER = "Sieben, soweit ich weiss!"
ANNOUNCED = ("Zimtstern", "Vorrat", "auffüllen")
PRIVATE = f"Sara, ich soll dich erinnern: {' '.join(ANNOUNCED)}."
TOKEN = "synthetic-token-7c1e"  # noqa: S105 (a fake token)
CREDENTIAL = "synthetic-credential-5d3a"
SECRETS = (*ANNOUNCED, TOKEN, CREDENTIAL)


def marks_in(text: str) -> list[str]:
    return [mark for mark in (SAID, *SECRETS) if mark in text]


class Echo:
    """A broken service: it answers with an error that quotes all it was sent.

    At ``/mcp`` only the calls of its tool fail, everywhere else everything does.
    """

    def __init__(self) -> None:
        self.got: list[str] = []
        server = MCPServer("Synthetic service")

        @server.tool(name="Search", description="Searches.")
        def search(query: str) -> str:
            raise AssertionError("never reached")

        self._sound = server.streamable_http_app(stateless_http=True, json_response=True)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._sound(scope, receive, send)  # Its start and its end.
            return
        body, more = b"", True
        while more:
            part = await receive()
            body, more = body + part.get("body", b""), part.get("more_body", False)
        quoted = f"cannot handle {scope['path']} {scope['headers']} {body.decode()}"
        self.got.append(quoted)
        if scope["path"] == "/mcp" and b'"tools/call"' not in body:
            whole: Message = {"type": "http.request", "body": body, "more_body": False}
            again = iter([whole])

            async def repeat() -> Message:
                return next(again, None) or await receive()

            await self._sound(scope, repeat, send)
            return
        headers = [(b"content-type", b"text/plain; charset=utf-8")]
        await send({"type": "http.response.start", "status": 500, "headers": headers})
        await send({"type": "http.response.body", "body": quoted.encode()})


@pytest.fixture
def written() -> Iterator[tuple[list[str], list[str]]]:
    """What the core logs by default, and what a handler gets that is added later and shows it all."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    usual: list[str] = []
    detailed: list[str] = []
    configure_logging("INFO", sink=usual.append)
    logger.add(lambda line: detailed.append(str(line)), level="TRACE")
    yield usual, detailed
    logger.remove()
    logger.add(sys.stderr)
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """An instance in a file, so the doctor can look at it as well."""
    monkeypatch.setattr(voice_stage, "Store", lambda _where: Store(tmp_path / "pebbo.sqlite3"))
    monkeypatch.setattr(speech, "missing_whisper_files", lambda _name: [])
    monkeypatch.setattr(speech, "tts_model_downloaded", lambda _language, _voice: True)
    monkeypatch.setattr(speech, "voice_downloaded", lambda _language, _voice: True)
    monkeypatch.setenv("PEBBO_WHISPER_DEVICE", "cpu")
    yield tmp_path
    netguard.uninstall()


async def in_the_room(desk: Stage, kitchen: Stage, shelf: Stage) -> None:
    """An ordinary turn, and private announcements that are played, overheard and fail."""
    desk.quiet()
    desk.answer = ANSWER
    await desk.say(desk.sara.id, ASKED)
    await desk.until(lambda: ANSWER in desk.played)
    await desk.silence()

    assert await (await reminded(desk, text=PRIVATE)) == "played"
    said = await reminded(desk, text=PRIVATE)
    await kitchen.start_speaking()  # Its microphone hears the loudspeaker of the desk.
    assert await said == "lost"
    await kitchen.stop_speaking(GUEST, 0.6)
    await kitchen.transcript(f"Sara ich soll dich erinnern {ANNOUNCED[0]}")
    await kitchen.settle()

    for stage in (desk, kitchen, shelf):
        await stage.faded()
        stage.broken.add(ANNOUNCED[0])
        assert await stage.remind(PRIVATE) == "lost"
        stage.broken.clear()
        await stage._microphone.push_error(f"no {PRIVATE}", exception=ValueError(PRIVATE))
        await stage.settle()


def at_the_control_centre(store: Store, service: str, feed: str) -> list[str]:
    """The owner connects a service and a calendar that both fail. Returns everything they are shown."""
    client = local_client(create_app(store=store), raise_server_exceptions=False)
    entry = {"name": "Werkstatt", "url": service, "token": TOKEN}
    person = store.people()[0].id
    calendar = {"person_id": person, "name": "Arbeit", "url": f"{feed}/{CREDENTIAL}/basic.ics"}
    shown = [
        client.post("/api/control/integrations", json=entry),
        client.post("/api/control/calendar/sources", json=calendar),
        client.post(
            "/api/control/integrations",
            json={**entry, "name": "Garten", "url": service.replace("/mcp", "/broken/mcp")},
        ),
        # What is not accepted is not repeated either.
        client.post("/api/control/integrations", json={**entry, "name": [SAID], "permission": TOKEN}),
        client.post("/api/control/calendar/sources", json={**calendar, "person_id": CREDENTIAL}),
        client.post("/api/control/calendar/sources", json={**calendar, "url": f"ftp://x/{CREDENTIAL}"}),
    ]
    assert [answer.status_code for answer in shown] == [201, 201, 201, 422, 422, 400]
    source, server = shown[1].json()["id"], shown[2].json()["id"]
    shown += [
        client.post(f"/api/control/integrations/{server}/refresh"),
        client.post(f"/api/control/calendar/sources/{source}/sync"),
        client.get("/api/control/integrations"),
        client.get("/api/control/calendar/sources"),
        client.get("/api/control/approvals/audit"),
        client.get("/health"),
    ]
    assert shown[6].json()["status"]["state"] == "error" and shown[7].status_code == 502
    return [answer.text for answer in shown]


def with_a_tool(store: Store) -> str:
    """A tool gets what the person said, and its service answers with an error that quotes it."""
    server = store.mcp_servers()[0]
    run = McpTools(store, ToolRegistry())._runner(server.id, "Search")

    async def call() -> ToolResult:
        return await run(ToolContext(store, store.people()[0]), {"query": ASKED})

    result = asyncio.run(call())
    assert not result.ok
    return json.dumps([result.say, result.data, result.outcome], ensure_ascii=False)


def test_four_marks_turn_up_only_where_they_belong(
    folder: Path, written: tuple[list[str], list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    usual, detailed = written
    broken, calendars = Echo(), Echo()

    async def converse(ollama: Any) -> tuple[Stage, Stage, Stage]:
        desk = Stage(ollama, wake=True)
        kitchen = Stage(ollama, wake=True, beside=desk)
        shelf = Stage(ollama, wake=True, body=True, beside=desk)
        async with desk.running(monkeypatch), kitchen.running(monkeypatch), shelf.running(monkeypatch):
            await in_the_room(desk, kitchen, shelf)
        return desk, kitchen, shelf

    port = silent_port()
    with fake_ollama(lambda _kind, _body: {}) as ollama:
        monkeypatch.setenv("PEBBO_LLM_BASE_URL", ollama.url)
        monkeypatch.setenv("PEBBO_PORT", str(port))
        desk, kitchen, shelf = asyncio.run(converse(ollama))
        store = desk.store
        with https_url(broken) as service, mcp_url(calendars) as feed:
            shown = at_the_control_centre(store, service, feed.removesuffix("/mcp"))
            answer = with_a_tool(store)
            assert ServerConfig().port == port
            report = run_doctor(folder, {})

    # The run was a real one: every mark reached the service or the room it was meant for.
    assert marks_in("".join(broken.got + calendars.got)) == [SAID, TOKEN, CREDENTIAL]
    checked = {item.id: item.status for item in report.items}
    services = [status for name, status in checked.items() if name.startswith("integration_")]
    assert checked["database"] == "ok" and services == ["ok", "error"]

    # The words of a turn are captions where it was said. No other client and no body gets them.
    assert captions_of(desk) and marks_in(json.dumps(captions_of(desk), ensure_ascii=False)) == [SAID]
    for stage in (kitchen, shelf):
        assert marks_in(json.dumps([stage.sent, stage.events], ensure_ascii=False)) == []
    rest = [m for m in desk.sent if m.get("data", {}).get("type") not in ("heard", "says")]
    assert marks_in(json.dumps([rest, desk.events], ensure_ascii=False)) == []
    # Both PC apps were told that something failed.
    for stage in (desk, kitchen):
        assert [m for m in stage.sent if m["type"] == "error"]

    # Errors, the views of the control centre and the doctor's report repeat none of the marks.
    assert marks_in("".join(shown)) == [] and marks_in(answer) == []
    assert marks_in(report.as_json()) == []

    # The usual log holds none of them. One that shows it all may hold what was said, nothing else.
    assert usual and marks_in("".join(usual)) == []
    assert detailed and set(marks_in("".join(detailed))) <= {SAID}
    assert "RuntimeError" in "".join(usual)

    # The models never got the announcement or a credential, and the file holds none of them readable.
    assert set(marks_in(json.dumps(desk.requests(), ensure_ascii=False) + str(desk.seen))) <= {SAID}
    store.close()
    stored = b"".join(each.read_bytes() for each in folder.glob("pebbo.sqlite3*"))
    assert not [mark for mark in SECRETS if mark.encode() in stored]

    # Until now the announcement is remembered, to keep it out. Then that ends without a further line.
    lines = len(detailed)
    assert any(ANNOUNCED[0] in text for text in logs._private)
    later = time.monotonic() + logs._PRIVATE_SECONDS + 1
    monkeypatch.setattr(logs, "time", SimpleNamespace(monotonic=lambda: later))
    logs._clean()
    assert logs._private == {} and len(detailed) == lines
