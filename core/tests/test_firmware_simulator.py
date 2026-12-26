"""Pebbo's body against the real core: the firmware's own code, simulated on this computer.

Skipped unless PEBBO_BODY_SIMULATOR names the simulator, because building it needs the
firmware's sources (docs/development.md). The core's gateway, its transport and Opus are real;
only the speech and language models behind them are replaced. All sound is silence or a tone.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import socket
import sqlite3
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest
import uvicorn
import websockets
from body_simulator import PROGRAM, Body, hue, light
from fastapi import FastAPI, WebSocket
from pipecat.frames.frames import Frame, InputAudioRawFrame, OutputAudioRawFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.workers.runner import WorkerRunner
from starlette.responses import Response
from starlette.routing import WebSocketRoute
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from websockets.sync.client import connect

from pebbo import restored
from pebbo.access import SERVER_OPTIONS
from pebbo.app import create_app
from pebbo.devices import gateway, sessions
from pebbo.store import Store, hash_of_token
from pebbo.voice import pipeline

pytestmark = [
    pytest.mark.skipif(not PROGRAM, reason="needs PEBBO_BODY_SIMULATOR"),
    pytest.mark.usefixtures("only_stand_in_models"),
]

EMBER, RED = 0x0C0501, 0x180000
# For each request to the control centre. Longer than any of them takes on a busy computer, so
# that only a core that hangs fails a test here, not one that has to wait for the disk.
PATIENCE = 60


class Ears(FrameProcessor):
    """Stands where speech recognition would be, and only measures what arrives."""

    def __init__(self) -> None:
        super().__init__()
        self.samples = 0
        self.loudest = 0

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, InputAudioRawFrame):
            sound = np.frombuffer(frame.audio, dtype=np.int16)
            self.samples += len(sound)
            self.loudest = max(self.loudest, int(np.abs(sound.astype(np.int32)).max()))
            return
        await self.push_frame(frame, direction)


class Conversation:
    """One connection of the body, driven from the test's thread."""

    def __init__(
        self, transport: gateway.BodyTransport, events: Callable[[dict[str, str]], Awaitable[None]]
    ) -> None:
        self.transport = transport
        self.device_id = transport._websocket.headers["device-id"]
        self.events = events
        self.ears = Ears()
        self.loop = asyncio.get_running_loop()
        self.worker = PipelineWorker(
            Pipeline([transport.input(), self.ears, transport.output()]), params=PipelineParams()
        )
        self.over = threading.Event()

    def _run(self, work: Awaitable[Any]) -> None:
        async def wait() -> None:
            await work

        asyncio.run_coroutine_threadsafe(wait(), self.loop).result(10)

    def show(self, **event: str) -> None:
        self._run(self.events(event))

    def send(self, message: dict[str, Any]) -> None:
        self._run(self.transport.send_json(message))

    def hang_up(self) -> None:
        """The core ends the conversation, as if it had a newer one with this body."""
        self.loop.call_soon_threadsafe(self.transport._client._session.end, sessions.REPLACED)

    def late(self, message: dict[str, Any]) -> Exception | None:
        """Send past the conversation, which is over. What the connection says to that."""
        try:
            self._run(self.transport._websocket.send_text(json.dumps(message)))
        except Exception as error:
            return error
        return None

    def send_raw(self, data: str | bytes) -> None:
        self._run(self.transport._client.send(data))

    def play_tone(self, seconds: float) -> None:
        moments = np.arange(int(seconds * gateway.OUTPUT_RATE)) / gateway.OUTPUT_RATE
        tone = (np.sin(moments * 2 * np.pi * 440) * 9000).astype(np.int16).tobytes()
        frame = OutputAudioRawFrame(audio=tone, sample_rate=gateway.OUTPUT_RATE, num_channels=1)
        self._run(self.worker.queue_frames([frame]))


def bound_socket(port: int = 0) -> socket.socket:
    """Holds a port of 127.0.0.1. Nothing answers there until a server listens on it."""
    holder = socket.socket()
    if sys.platform != "win32":  # On Windows this would let others take the port as well.
        holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("127.0.0.1", port))
    return holder


class Core:
    """The real core on a loopback port of its own. It can be stopped and started again.

    It keeps the port while it is off, so no server of another test process can appear there.
    """

    def __init__(self, store: Store) -> None:
        self.store = store
        self.conversations: list[Conversation] = []
        self.requests: list[tuple[str, dict[str, str]]] = []  # Path and headers, as they arrived.
        self.said: list[dict[str, Any]] = []  # Messages of the bodies, without the sound.
        self.answers = threading.Event()  # Until then nobody who opens a conversation is answered.
        self.answers.set()
        self.voice = True  # Without its voice the core knows its bodies but talks to none.
        # How paired bodies are turned away, one after the other, and how many were.
        self.turn_away: list[str] = []
        self.turned_away = 0
        self.closed: list[int] = []  # The codes with which it closed the connections of bodies.
        self._socket = bound_socket()
        self.port = int(self._socket.getsockname()[1])
        self.url = f"http://127.0.0.1:{self.port}"
        self._server: uvicorn.Server | None = None

    def start(self, app: FastAPI | None = None) -> None:
        if app is None:
            app = create_app(store=self.store)
            voice: Any = SimpleNamespace(store=self.store, converse=self.converse)

            async def body(websocket: WebSocket) -> None:
                while not self.answers.is_set():
                    await asyncio.sleep(0.02)
                if self.turn_away:
                    self.turned_away += 1
                    await turn_away(websocket, self.turn_away.pop(0))
                else:
                    await gateway.serve_body(websocket, self.store, voice)

            if self.voice:  # In front of the core's own route, which has no voice here.
                app.router.routes.insert(0, WebSocketRoute("/xiaozhi/v1/", body))

        options: dict[str, Any] = {**SERVER_OPTIONS, "log_level": "warning", "timeout_graceful_shutdown": 1}
        config = uvicorn.Config(self._recorded(app), host="127.0.0.1", port=self.port, **options)
        self._server = uvicorn.Server(config)
        listener = {"sockets": [self._socket]}
        self._thread = threading.Thread(target=self._server.run, kwargs=listener, daemon=True)
        self._thread.start()
        wait_for(lambda: self._server is not None and self._server.started, "the core started")

    def _recorded(self, app: ASGIApp) -> ASGIApp:
        async def recorder(scope: Scope, receive: Receive, send: Send) -> None:
            async def heard() -> Message:
                message = await receive()
                if message["type"] == "websocket.receive" and message.get("text"):
                    self.said.append(json.loads(message["text"]))
                return message

            async def sent(message: Message) -> None:
                if message["type"] == "websocket.close":
                    self.closed.append(message["code"])
                await send(message)

            if scope["type"] in ("http", "websocket"):
                headers = {name.decode(): value.decode() for name, value in scope["headers"]}
                self.requests.append((scope["path"], headers))
            await app(scope, heard, sent)

        return recorder

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
            self._thread.join(15)
            assert not self._thread.is_alive(), "The core did not stop."
            self._server = None
            # The server closed its socket. If somebody took the port just now, this fails.
            self._socket = bound_socket(self.port)

    def close(self) -> None:
        self.stop()
        self._socket.close()
        self.store.close()

    async def converse(self, transport: Any, *, events: Any, **_handlers: Any) -> None:
        """Takes the place of ``run_conversation``, which needs the models."""
        conversation = Conversation(transport, events)
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(conversation.worker)

        @transport.event_handler("on_client_connected")  # type: ignore[untyped-decorator]
        async def connected(_transport: object, _client: object) -> None:
            await events({"type": "wake", "state": "asleep"})
            self.conversations.append(conversation)

        @transport.event_handler("on_client_disconnected")  # type: ignore[untyped-decorator]
        async def disconnected(_transport: object, _client: object) -> None:
            await runner.cancel()

        try:
            await runner.run()
        finally:
            conversation.over.set()

    # -- the control centre

    def page(self) -> dict[str, str]:
        """What a freshly loaded control centre sends along: the mark of a restored core, if any."""
        answer = httpx.get(f"{self.url}/api/control/devices", trust_env=False, timeout=PATIENCE)
        return {name: answer.headers[name] for name in (restored.HEADER,) if name in answer.headers}

    def pair(self, code: str) -> int:
        address = f"{self.url}/api/control/devices/pair"
        reply = httpx.post(
            address, json={"code": code}, headers=self.page(), trust_env=False, timeout=PATIENCE
        )
        assert reply.status_code == 200
        return int(reply.json()["id"])

    def remove(self, device_id: int) -> None:
        address = f"{self.url}/api/control/devices/{device_id}"
        assert httpx.delete(address, trust_env=False, timeout=PATIENCE).status_code == 204

    def conversation(self, number: int, seconds: float = 20) -> Conversation:
        """The connection with this number, counted from 1."""
        wait_for(lambda: len(self.conversations) >= number, f"conversation {number}", seconds)
        return self.conversations[number - 1]

    def conversation_with(self, body: Body) -> Conversation:
        """The latest connection of this body."""

        def found() -> list[Conversation]:
            return [each for each in self.conversations if each.device_id == body.device_id]

        wait_for(lambda: bool(found()), f"a conversation with {body.device_id}")
        return found()[-1]


async def turn_away(websocket: WebSocket, how: str) -> None:
    """A core that does not talk to the body now, or refuses it."""
    if how in ("401", "403"):  # The only answers that say something about the pairing.
        await websocket.send_denial_response(Response(status_code=int(how)))
        return
    if how == "no answer":
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(websocket.receive(), 0.1)  # The request itself.
        await asyncio.sleep(12)  # The body waits ten seconds.
        return
    await websocket.accept()
    if how == "no greeting":
        with contextlib.suppress(RuntimeError):  # It has hung up.
            while True:
                await websocket.receive()
        return
    if how == "no hello":
        await websocket.close()
        return
    assert json.loads(await websocket.receive_text())["type"] == "hello"
    # The codes of a core that is full, and of a newer connection of the same body.
    await websocket.close({"busy": sessions.BUSY, "replaced": sessions.REPLACED}[how])


def wait_for(done: Callable[[], bool], what: str, seconds: float = 20) -> None:
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, f"Never happened: {what}"
        time.sleep(0.02)


def lasting(body: Body) -> None:
    """Wait for half a minute of conversation. Then the body starts with its shortest wait again."""
    wait_for(lambda: body.logged("The conversation lasts") >= 1, "a conversation that lasts", 60)


def serve_time(monkeypatch: pytest.MonkeyPatch, clock: str) -> None:
    moment = datetime.fromisoformat(f"2026-06-15T{clock}+00:00") - timedelta(hours=2)
    answer = {"timestamp": int(moment.timestamp() * 1000), "timezone_offset": 120}
    monkeypatch.setattr(gateway, "_server_time", lambda: answer)


async def converse(transport: Any, voice: Any, **options: Any) -> None:
    """Each core has conversations of its own."""
    await voice.converse(transport, **options)


@pytest.fixture
def make_core(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Callable[[], Core]]:
    monkeypatch.setenv("PEBBO_DATA_DIR", str(tmp_path))
    serve_time(monkeypatch, "12:00:00")
    monkeypatch.setattr(pipeline, "run_conversation", converse)
    cores: list[Core] = []

    def make() -> Core:
        core = Core(Store(tmp_path / f"synthetic-{len(cores)}.db"))
        cores.append(core)
        core.start()
        return core

    yield make
    for core in cores:
        core.close()


@pytest.fixture
def core(make_core: Callable[[], Core]) -> Core:
    return make_core()


@pytest.fixture
def make_body(core: Core, tmp_path: Path) -> Iterator[Callable[..., Body]]:
    bodies: list[Body] = []

    def make(flash: str = "", **options: Any) -> Body:
        number = len(bodies) + 1
        file = tmp_path / f"flash-{number}.txt"
        file.write_text(flash, encoding="utf-8")
        body = Body(f"{core.url}/xiaozhi/ota/", file, number=number, **options)
        bodies.append(body)
        body.start()
        return body

    yield make
    for body in bodies:
        body.unplug()
        # Whatever a test did: the body only ever connected to the core it was built for.
        assert not body.strangers()
        assert not [event for event in body.events if event["event"] in ("panic", "update", "unknown")]
        exits = {event["code"] for event in body.events if event["event"] == "exit"}
        assert exits <= {0, 1, 42, -9}, body.story()


def quiet(body: Body) -> int:
    """Wait until the body has played everything, and return how much that was."""
    played = [-1]

    def done(seen: dict[str, Any]) -> bool:
        played.append(seen["played"])
        time.sleep(0.3)
        return played[-1] == played[-2]

    body.until(done, "a quiet body")
    return played[-1]


def shown_code(body: Body, seconds: float = 20) -> str:
    seen = body.until(
        lambda seen: re.fullmatch(r"Code \d{6}", seen["status"]) is not None, "a pairing code", seconds
    )
    return str(seen["status"]).removeprefix("Code ")


def token_of(body: Body) -> str:
    """The hash of the token that the body saved, as the core keeps it, or nothing."""
    token = body.setting("websocket", "token")
    return hash_of_token(token) if token else ""


@pytest.fixture
def paired(core: Core, make_body: Callable[..., Body]) -> Callable[..., Body]:
    """A body that was paired and is listening."""

    def make(**options: Any) -> Body:
        body = make_body(**options)
        core.pair(shown_code(body))
        body.until_state("listening")
        core.conversation_with(body)
        return body

    return make


def test_a_new_body_shows_its_code_and_talks_after_pairing(
    core: Core, make_body: Callable[..., Body]
) -> None:
    body = make_body()
    code = shown_code(body)
    assert [each.code for each in core.store.waiting_bodies()] == [code]
    seen = body.until(lambda seen: seen["played"] > 0, "the code is read out")
    assert code in seen["message"]
    assert seen["state"] == "activating"
    assert not seen["microphone"]
    assert not core.conversations

    core.pair(code)
    seen = body.until_state("listening")
    core.conversation(1)
    seen = body.until(lambda seen: light(seen) == {EMBER}, "the light")
    assert seen["microphone"]
    assert seen["panel"]
    assert token_of(body) == core.store.devices()[0].token_hash
    # The core names itself with its port, so the next start recognises the pairing as its own.
    assert body.setting("websocket", "url") == f"ws://127.0.0.1:{core.port}/xiaozhi/v1/"
    # The body never says a code twice, and it asks for the result instead of waiting a long time.
    assert body.logged("Alert [link]") == 1


def test_sound_goes_both_ways_as_opus(core: Core, paired: Callable[..., Body]) -> None:
    body = paired()
    conversation = core.conversation(1)
    wait_for(lambda: conversation.ears.samples > 16_000, "a second of silence arrives")
    assert conversation.ears.loudest < 50

    body.tell("tone on")
    wait_for(lambda: conversation.ears.loudest > 6000, "the tone arrives")
    body.tell("tone off")

    before = body.until(lambda seen: not seen["peak"], "a quiet body")
    conversation.play_tone(4)
    body.until_state("speaking")
    body.until(lambda seen: max(hue(seen)) > 12, "the brighter light")
    seen = body.until(lambda seen: seen["peak"] > 6000, "the tone is played")
    # Pebbo can be interrupted: the microphone stays on while it speaks.
    heard = conversation.ears.samples
    wait_for(lambda: conversation.ears.samples > heard + 8000, "the microphone goes on")
    seen = body.until_state("listening")
    assert 0.9 < (seen["played"] - before["played"]) / (4 * gateway.OUTPUT_RATE) < 1.4
    seen = body.until(lambda seen: light(seen) == {EMBER}, "the light")


def test_the_core_wakes_pebbo_and_changes_its_face(core: Core, paired: Callable[..., Body]) -> None:
    body = paired()
    conversation = core.conversation(1)
    body.until(lambda seen: seen["face"] == "sleepy", "asleep")
    conversation.show(state="awake")
    body.until(lambda seen: seen["face"] == "happy", "awake")
    for emotion, face in gateway.FACES.items():
        conversation.show(emotion=emotion)
        body.until(lambda seen, face=face: seen["face"] == face, face)  # type: ignore[misc]


def test_a_pause_is_silent_visible_and_lasts(core: Core, paired: Callable[..., Body]) -> None:
    body = paired()
    first = core.conversation(1)
    body.tell("tone on")
    wait_for(lambda: first.ears.loudest > 6000, "the tone arrives")

    # Also while Pebbo speaks.
    first.play_tone(3)
    body.until_state("speaking")
    body.press()
    assert first.over.wait(10)
    seen = body.until(
        lambda seen: seen["state"] == "idle" and not seen["microphone"], "the microphone is off"
    )
    seen = body.until(lambda seen: light(seen) == {RED}, "the light")
    assert seen["face"] == "sleepy"
    assert seen["message"].startswith("Pause.")
    samples, heard, played = first.ears.samples, seen["heard"], seen["played"]
    connections = len(body.connections())
    time.sleep(3)  # Half a minute for the body.
    seen = body.look()
    assert (first.ears.samples, seen["heard"], seen["played"]) == (samples, heard, played)
    assert len(body.connections()) == connections
    assert len(core.conversations) == 1

    # A power cut does not end the pause.
    body.unplug()
    body.plug_in()
    seen = body.until(lambda seen: seen["state"] == "idle" and light(seen) == {RED}, "still paused")
    time.sleep(1)
    assert len(core.conversations) == 1
    assert body.look()["message"].startswith("Pause.")

    body.press()
    seen = body.until_state("listening")
    core.conversation(2)
    seen = body.until(lambda seen: light(seen) == {EMBER}, "the light")
    assert seen["message"] == ""


@pytest.mark.parametrize(("click", "opened"), [("", 2), ("with", 1), ("after", 2)])
def test_a_click_in_the_moment_the_body_connects(
    core: Core, paired: Callable[..., Body], click: str, opened: int
) -> None:
    """The click arrives together with the turn to connect, or when the body has just decided to.

    Without a click the same turn does open the conversation, so the two really meet.
    """
    body = paired()
    first = core.conversation(1)
    lasting(body)
    body.tell("tone on")
    body.tell("pulses off")
    body.look()  # The command before it has been carried out.
    first.hang_up()
    assert first.over.wait(10)
    body.until_state("idle")

    def pulse(click: str = "") -> None:
        after = len(body.events)
        body.tell(f"pulse {click}")
        body.event("pulse", after, 30)

    pulse()
    assert body.logged("Opening the conversation") == 1
    pulse(click)
    # Only the later click finds the body already decided, and the channel still stays shut.
    assert body.logged("Opening the conversation") == opened
    body.tell("pulses on")
    if not click:
        second = core.conversation(2)
        wait_for(lambda: second.ears.loudest > 6000, "the tone arrives")
        return
    time.sleep(2)  # Twenty seconds for the body.
    # What the core heard since the pause began.
    assert [each.ears.samples for each in core.conversations[1:]] == []
    seen = body.until(lambda seen: seen["state"] == "idle" and not seen["microphone"], "the pause")
    assert light(seen) == {RED}
    assert seen["message"].startswith("Pause.")

    body.press()
    second = core.conversation(2)
    wait_for(lambda: second.ears.loudest > 6000, "the tone arrives again")


def paused_while_connecting(core: Core, body: Body) -> None:
    """Someone presses the button while the body waits for a slow core."""
    first = core.conversation(1)
    body.press()
    assert first.over.wait(10)
    body.until(lambda seen: seen["message"].startswith("Pause."), "paused")
    core.answers.clear()
    body.tell("tone on")
    body.press()
    body.until_state("connecting")
    # The light answers every click, although the body can do nothing else in the meantime.
    for paused in (True, False, True):
        body.press()
        seen = body.until(lambda seen: (light(seen) == {RED}) == paused, "the light", 5)  # noqa: B023
        assert seen["state"] == "connecting"


def test_a_pause_counts_while_the_core_still_answers(core: Core, paired: Callable[..., Body]) -> None:
    body = paired()
    paused_while_connecting(core, body)
    core.answers.set()
    second = core.conversation(2)
    assert second.over.wait(10)
    body.until(lambda seen: seen["state"] == "idle" and light(seen) == {RED}, "paused again")
    assert second.ears.loudest == 0
    time.sleep(1)
    assert len(core.conversations) == 2


def test_a_pause_survives_a_power_cut_right_after_the_click(core: Core, paired: Callable[..., Body]) -> None:
    """The body had no time to do anything but keep it: it was still waiting for the core."""
    body = paired()
    paused_while_connecting(core, body)
    body.unplug()
    assert body.setting("pebbo", "paused") == "1"
    core.answers.set()
    body.plug_in()
    seen = body.until(lambda seen: seen["state"] == "idle" and light(seen) == {RED}, "still paused")
    assert seen["message"].startswith("Pause.")


def test_a_pause_survives_a_restart_right_after_the_click(core: Core, paired: Callable[..., Body]) -> None:
    """The last moment before the restart of a body that was removed."""
    body = paired(speed=20)
    first = core.conversation(1)
    body.tell("click-before-restart")
    core.remove(core.store.devices()[0].id)
    assert first.over.wait(10)
    code = shown_code(body)
    assert body.starts == 2
    core.pair(code)
    seen = body.until(lambda seen: seen["state"] == "idle" and light(seen) == {RED}, "still paused")
    assert seen["message"].startswith("Pause.")
    assert len(core.conversations) == 1


def test_sound_that_waits_during_a_pause_is_not_sent_afterwards(
    core: Core, paired: Callable[..., Body]
) -> None:
    """A pause that begins and ends while the body cannot send what it has recorded."""
    body = paired()
    first = core.conversation(1)
    body.tell("tone on")
    wait_for(lambda: first.ears.loudest > 6000, "the tone arrives")
    after = len(body.events)
    body.tell("stall on")
    body.event("stalled", after, 20)
    heard = body.look()["heard"]
    body.until(lambda seen: seen["heard"] > heard + 32_000, "two seconds of sound wait")
    samples = first.ears.samples
    body.press()
    body.press()
    body.tell("stall off")
    assert first.over.wait(10)
    # Only the packet that was on its way when the button was pressed: 60 ms at 16 kHz.
    assert first.ears.samples - samples <= 960
    second = core.conversation(2)
    wait_for(lambda: second.ears.loudest > 6000, "the tone arrives again")


def test_the_body_comes_back_when_the_core_was_off(core: Core, paired: Callable[..., Body]) -> None:
    body = paired(speed=20)
    core.conversation(1)
    played = quiet(body)
    core.stop()
    seen = body.until(lambda seen: seen["state"] == "idle" and seen["message"] != "", "the error")
    seen = body.until(lambda seen: hue(seen)[2] > hue(seen)[0], "the light without a connection")
    # Long enough that a body that was refused would have restarted.
    seen = body.until(lambda seen: seen["uptime"] > 180, "three minutes", 30)
    assert "127.0.0.1" in seen["message"]
    assert seen["played"] == played  # No beeping while the core is off.
    assert body.starts == 1  # A core that is off is no reason to pair again.
    assert body.logged("The core refuses this body") == 0

    core.start()
    seen = body.until_state("listening")
    core.conversation(2)
    seen = body.until(lambda seen: light(seen) == {EMBER}, "the light")


def test_a_core_that_turns_a_body_away_for_now_stays_its_core(
    core: Core, paired: Callable[..., Body]
) -> None:
    """Busy, replaced, silent or cut off is not "unpaired": the body waits longer each time."""
    body = paired(speed=50)
    first = core.conversation(1)
    token = body.setting("websocket", "token")
    lasting(body)
    kinds = ["busy", "replaced", "no hello", "no answer", "busy", "busy", "replaced", "busy"]
    core.turn_away = [*kinds]
    first.hang_up()
    seen = body.until(
        lambda _seen: core.turned_away == len(kinds) or body.starts > 1, "every kind of refusal", 90
    )
    assert body.starts == 1, body.story()
    assert seen["uptime"] > 180  # Seconds of the body: it could have restarted.

    # There is room again.
    body.until_state("listening", 60)
    core.conversation(2)
    assert body.starts == 1
    assert body.logged("The core refuses this body") == 0
    assert body.setting("websocket", "token") == token
    waits = [int(text.split()[-2]) for text in body.log("Asking the core again in")]
    assert waits == [4, 8, 16, 30, 30, 30, 30, 30]


def test_a_core_that_never_greets_does_not_disturb_the_next_attempt(
    core: Core, paired: Callable[..., Body]
) -> None:
    """The body gives up after ten seconds, and the core keeps that connection open."""
    body = paired()
    first = core.conversation(1)
    lasting(body)
    core.turn_away = ["no greeting"]
    first.hang_up()
    second = core.conversation(2, 60)
    wait_for(lambda: second.ears.samples > 16_000, "the body listens")
    assert not second.over.is_set()
    assert body.look()["state"] == "listening"
    assert body.logged("Opening the conversation") == 3


def test_a_core_without_its_voice_does_not_restart_a_body(core: Core, paired: Callable[..., Body]) -> None:
    """The real core lets a paired body in and asks it to come back later."""
    body = paired(speed=50)
    token = body.setting("websocket", "token")
    core.stop()
    core.voice = False
    core.closed.clear()
    core.start()
    # Twice as many as a body that is refused needs for its restart, and long after its start.
    body.until(
        lambda seen: (len(core.closed) >= 6 and seen["uptime"] > 180) or body.starts > 1, "six answers", 90
    )
    assert body.starts == 1, body.story()
    assert set(core.closed) == {sessions.BUSY}
    assert body.logged("The core refuses this body") == 0
    assert body.setting("websocket", "token") == token
    body.until(lambda seen: hue(seen)[2] > hue(seen)[0], "the light without a connection")
    core.stop()
    core.voice = True
    core.start()
    body.until_state("listening", 60)
    core.conversation(2)
    assert body.starts == 1


def test_only_the_newest_connection_of_a_body_counts(core: Core, paired: Callable[..., Body]) -> None:
    """Somebody else connects with the pairing of the body, and then the body comes back."""
    body = paired()
    first = core.conversation(1)
    token = body.setting("websocket", "token")
    lasting(body)
    names = {
        "Authorization": f"Bearer {token}",
        "Device-Id": body.device_id,
        "Client-Id": str(body.setting("board", "uuid")),
    }
    address = f"ws://127.0.0.1:{core.port}/xiaozhi/v1/"
    with connect(address, additional_headers=names, proxy=None) as other:
        other.send(json.dumps({"type": "hello"}))
        assert json.loads(other.recv(10))["type"] == "hello"
        assert first.over.wait(10)
        assert core.closed == [sessions.REPLACED]

        # The body takes that for no refusal. Its next connection counts, and the other one ends.
        third = core.conversation(3, 60)
        with pytest.raises(websockets.ConnectionClosed) as closed:
            while True:
                other.recv(10)
        assert closed.value.rcvd is not None and closed.value.rcvd.code == sessions.REPLACED
    wait_for(lambda: third.ears.samples > 16_000, "the body listens")
    assert not third.over.is_set()
    assert core.closed == [sessions.REPLACED, sessions.REPLACED]
    assert body.starts == 1
    assert body.logged("The core refuses this body") == 0
    assert body.setting("websocket", "token") == token


@pytest.mark.parametrize("answer", ["401", "403"])
def test_a_core_that_refuses_a_paired_body_does_not_restart_it_forever(
    core: Core, paired: Callable[..., Body], answer: str
) -> None:
    """It refuses every conversation but says after the restart that the body is still paired."""
    body = paired(speed=50)
    token = body.setting("websocket", "token")
    core.turn_away = [answer] * 1000
    core.conversation(1).hang_up()
    wait_for(lambda: body.starts == 2, "the body asks whether it is still paired", 60)
    body.until(lambda seen: seen["state"] == "idle" and seen["uptime"] > 300, "five minutes", 60)
    assert body.starts == 2
    assert body.setting("websocket", "token") == token
    core.turn_away = []
    body.until_state("listening", 60)
    core.conversation(2)


def test_the_body_comes_back_after_a_wifi_failure(core: Core, paired: Callable[..., Body]) -> None:
    body = paired()
    first = core.conversation(1)
    body.tell("wifi off")
    body.until_state("idle")
    assert first.over.wait(10)
    body.tell("wifi on")
    body.until_state("listening")
    core.conversation(2)


def test_two_bodies_share_nothing(core: Core, paired: Callable[..., Body]) -> None:
    first, second = paired(), paired()
    one, two = core.conversation_with(first), core.conversation_with(second)
    tokens = {first.setting("websocket", "token"), second.setting("websocket", "token")}
    assert len(tokens) == 2
    quiet(first)
    silent = quiet(second)

    # Sound, faces and texts reach the one body they are meant for.
    first.tell("tone on")
    wait_for(lambda: one.ears.loudest > 6000, "the tone of the first body")
    one.show(emotion="surprised")
    one.send({"type": "tts", "state": "sentence_start", "text": "synthetic words"})
    one.play_tone(1)
    first.until(lambda seen: seen["peak"] > 6000, "the answer")
    first.until(lambda seen: seen["face"] == "surprised", "the face")
    first.until_state("listening")
    seen = second.look()
    assert (seen["played"], seen["state"], seen["message"]) == (silent, "listening", "")
    assert seen["face"] != "surprised"
    heard = two.ears.samples
    wait_for(lambda: two.ears.samples > heard + 8000, "the second body listens")
    assert two.ears.loudest < 50

    # Removing one of them ends only its own conversation.
    device = core.store.device(first.device_id, str(first.setting("board", "uuid")))
    assert device is not None
    core.remove(device.id)
    assert one.over.wait(10)
    first.until_state("idle")
    heard = two.ears.samples
    wait_for(lambda: two.ears.samples > heard + 8000, "the second body still listens")
    two.play_tone(0.5)
    second.until(lambda seen: seen["peak"] > 6000, "the second body still speaks")
    assert not two.over.is_set()


def test_a_late_answer_does_not_reach_a_removed_body(core: Core, paired: Callable[..., Body]) -> None:
    body = paired()
    conversation = core.conversation(1)
    before = quiet(body)
    # The body is removed in the middle of an answer. Its first part did arrive.
    conversation.play_tone(8)
    body.until(lambda seen: seen["peak"] > 6000, "the answer begins")
    core.remove(core.store.devices()[0].id)
    assert conversation.over.wait(10)
    body.until_state("idle")
    played = quiet(body)
    assert 0 < played - before < 7 * gateway.OUTPUT_RATE
    # And this was only being prepared.
    conversation.play_tone(1)
    late = conversation.late({"type": "tts", "state": "sentence_start", "text": "synthetic words"})
    assert isinstance(late, Exception)
    samples = conversation.ears.samples
    time.sleep(1)
    seen = body.look()
    assert seen["played"] == played
    assert "synthetic words" not in seen["message"]
    assert conversation.ears.samples == samples


def test_a_body_that_was_removed_while_it_was_off(core: Core, paired: Callable[..., Body]) -> None:
    body = paired()
    device = core.store.devices()[0]
    body.unplug()
    core.remove(device.id)
    body.plug_in()
    code = shown_code(body)
    assert len(core.conversations) == 1
    core.pair(code)
    body.until_state("listening")
    core.conversation(2)
    assert token_of(body) not in ("", device.token_hash)


def test_a_removed_body_goes_quiet_and_asks_to_be_paired(core: Core, paired: Callable[..., Body]) -> None:
    body = paired(speed=20)
    first = core.conversation(1)
    device = core.store.devices()[0]
    core.remove(device.id)
    assert first.over.wait(10)
    body.until_state("idle")
    code = shown_code(body)
    assert body.starts == 2
    assert body.logged("The core refuses this body") == 1
    assert len(core.conversations) == 1

    core.pair(code)
    body.until_state("listening")
    core.conversation(2)
    assert token_of(body) not in ("", device.token_hash)


def test_a_body_is_paired_again_after_a_restore(
    core: Core, paired: Callable[..., Body], tmp_path: Path
) -> None:
    body = paired(speed=20)
    device = core.store.devices()[0]
    core.stop()
    # What a released restore leaves behind for bodies: no pairing, and a mark for the control centre.
    core.store.remove_device(device.id)
    core.store.close()
    file = tmp_path / "synthetic-0.db"
    with contextlib.closing(sqlite3.connect(file)) as db, db:
        db.executescript(restored.SCHEMA)
        restored.mark_in(db, 0, 1)
        restored.set_state(db, "released", 2)
    core.store = Store(file)
    core.start()

    code = shown_code(body)
    assert body.starts == 2
    old_page = httpx.post(
        f"{core.url}/api/control/devices/pair", json={"code": code}, trust_env=False, timeout=PATIENCE
    )
    assert old_page.status_code == 409
    assert body.look()["status"] == f"Code {code}"
    core.pair(code)
    body.until_state("listening")
    core.conversation(2)
    assert token_of(body) not in ("", device.token_hash)


@pytest.mark.parametrize(
    ("clock", "night"), [("21:58:00", False), ("22:01:00", True), ("06:58:00", True), ("07:01:00", False)]
)
def test_light_and_screen_are_dim_at_night(
    monkeypatch: pytest.MonkeyPatch, paired: Callable[..., Body], clock: str, night: bool
) -> None:
    serve_time(monkeypatch, clock)
    body = paired()
    body.until(lambda seen: seen["backlight"] == (102 if night else 767), "the backlight")
    body.until(lambda seen: light(seen) == {0x030201 if night else EMBER}, "the light")
    # Dim is not off, and a pause can still be told by its colour.
    body.press()
    body.until(lambda seen: light(seen) == {0x060000 if night else RED}, "the pause")


def test_the_morning_comes_while_it_runs(
    monkeypatch: pytest.MonkeyPatch, core: Core, make_body: Callable[..., Body]
) -> None:
    serve_time(monkeypatch, "06:59:45")
    body = make_body()
    body.until(lambda seen: seen["backlight"] == 102, "night")
    core.pair(shown_code(body))
    body.until(lambda seen: seen["backlight"] == 767, "morning", 40)
    body.until(lambda seen: light(seen) == {EMBER}, "the light")


def test_a_tap_makes_pebbo_laugh_and_nothing_else(core: Core, paired: Callable[..., Body]) -> None:
    body = paired(speed=2)  # So that a laugh lasts a second.
    conversation = core.conversation(1)
    conversation.show(emotion="proud")
    body.until(lambda seen: seen["face"] == "confident", "proud")
    for _ in range(2):
        body.tell("tap")
        seen = body.until(lambda seen: seen["face"] == "laughing", "laughing")
        assert seen["state"] == "listening"
        body.until(lambda seen: seen["face"] == "confident", "proud again")
    assert len(core.conversations) == 1
    assert not conversation.over.is_set()


def test_a_body_works_without_its_touch_panel(core: Core, paired: Callable[..., Body]) -> None:
    body = paired(touch_panel=False)
    wait_for(lambda: body.logged("going on without it") == 1, "the panel is given up")
    core.conversation(1).show(emotion="proud")
    body.until(lambda seen: seen["face"] == "confident", "proud")
    body.tell("tap")
    time.sleep(0.5)
    assert body.look()["face"] == "confident"


def test_a_body_without_wifi_explains_the_setup(make_body: Callable[..., Body]) -> None:
    body = make_body(wifi_known=False)
    seen = body.until(lambda seen: "192.168.4.1" in seen["message"], "the setup address")
    assert seen["state"] == "wifi_configuring"
    assert "Xiaozhi-" in seen["message"]
    assert body.connections() == []


def test_a_body_that_does_not_find_its_wifi_opens_the_setup(make_body: Callable[..., Body]) -> None:
    body = make_body(speed=50, wifi_off=True)
    body.until(lambda seen: seen["state"] == "wifi_configuring", "the setup after a minute")
    assert body.logged("WiFi connection timeout") == 1
    # It does not look for the saved network again until it is restarted (docs/devices.md).
    body.tell("wifi on")
    time.sleep(1)
    assert body.look()["state"] == "wifi_configuring"
    assert body.connections() == []


def test_a_paired_body_without_its_wifi_at_start_stays_paired(
    core: Core, paired: Callable[..., Body]
) -> None:
    body = paired(speed=4)
    token = body.setting("websocket", "token")
    body.unplug()
    body.options.append("--wifi-off")
    # The Wi-Fi is back within the first minute.
    body.plug_in()
    body.until(lambda seen: seen["uptime"] > 5, "a while without Wi-Fi")
    assert len(core.conversations) == 1
    body.tell("wifi on")
    body.until_state("listening")
    core.conversation(2)
    body.unplug()
    # It comes back too late: the body has to be switched off and on.
    body.plug_in()
    body.until_state("wifi_configuring", 60)
    body.unplug()
    body.options.remove("--wifi-off")
    body.plug_in()
    body.until_state("listening")
    core.conversation(3)
    assert body.setting("websocket", "token") == token
    assert len(core.store.devices()) == 1


def test_a_click_during_the_setup_changes_nothing(core: Core, make_body: Callable[..., Body]) -> None:
    def click() -> None:
        """One at a time: a second click would take back what the first one did."""
        body.press()
        assert body.look()["state"] == state
        assert body.setting("pebbo", "paused") in (None, "0")

    body = make_body(wifi_known=False)
    state = body.until_state("wifi_configuring")["state"]
    click()
    body.tell("setup http://192.168.1.60:8100/xiaozhi/ota/")
    code = shown_code(body)
    state = "activating"
    click()
    assert code in body.look()["message"]
    core.pair(code)
    body.until_state("listening")
    core.conversation(1)


def test_a_click_while_it_starts_opens_no_setup(core: Core, paired: Callable[..., Body]) -> None:
    """A paired body would stay in the open hotspot until somebody switches it off."""
    body = paired(speed=4)
    body.unplug()
    body.options.append("--wifi-off")
    body.plug_in()
    body.until_state("starting")
    body.press()
    assert body.look()["state"] == "starting"
    body.tell("wifi on")
    body.until_state("listening")
    core.conversation(2)
    assert body.setting("pebbo", "paused") in (None, "0")


@pytest.mark.parametrize("moment", ["it starts", "it listens", "it is paused", "the core is off"])
def test_holding_the_button_opens_the_setup(core: Core, paired: Callable[..., Body], moment: str) -> None:
    body = paired(speed=4)
    token = body.setting("websocket", "token")
    if moment == "it starts":
        body.unplug()
        body.options.append("--wifi-off")
        body.plug_in()
        body.until_state("starting")
        body.options.remove("--wifi-off")
    elif moment == "it is paused":
        body.press()
        body.until_state("idle")
    elif moment == "the core is off":
        body.unplug()
        core.stop()
        body.plug_in()
        body.until_state("activating")
    starts = body.starts
    body.press("hold")
    body.until(lambda seen: "192.168.4.1" in seen["message"], "the setup address")
    assert body.starts == starts + 1
    assert body.look()["state"] == "wifi_configuring"
    if moment == "the core is off":
        core.start()
    # Whoever did not mean it switches the body off and on again. It is still paired.
    body.unplug()
    body.plug_in()
    body.until_state("idle" if moment == "it is paused" else "listening", 40)
    assert body.setting("websocket", "token") == token
    assert body.setting("pebbo", "paused") == ("1" if moment == "it is paused" else None)


def test_a_body_that_starts_before_the_core_waits_for_it(core: Core, make_body: Callable[..., Body]) -> None:
    core.stop()
    body = make_body(speed=100)
    wait_for(lambda: body.logged("Check new version failed") >= 12, "a dozen attempts", 60)
    assert body.logged("Check new version failed, retry in 60 seconds") > 5
    seen = body.look()
    assert seen["state"] == "activating"
    assert seen["face"] == "cloud_off"
    played = quiet(body)
    assert played > 0
    wait_for(lambda: body.logged("Check new version failed") >= 14, "more attempts")
    assert body.look()["played"] == played  # One sound, not one for every attempt.
    core.start()
    core.pair(shown_code(body))
    body.until_state("listening")


FOREIGN_FLASH = (
    "wifi\tota_url\ts\thttps://api.example.com/xiaozhi/ota/\n"
    "mqtt\tendpoint\ts\tbroker.example.com\n"
    "mqtt\tclient_id\ts\tsynthetic\n"
    "assets\tdownload_url\ts\thttp://203.0.113.7/assets.bin\n"
    "websocket\turl\ts\tws://203.0.113.7/xiaozhi/v1/\n"
    "websocket\ttoken\ts\tsynthetic\n"
)


def test_servers_of_another_firmware_are_forgotten(core: Core, make_body: Callable[..., Body]) -> None:
    body = make_body(flash=FOREIGN_FLASH)
    core.pair(shown_code(body))
    body.until_state("listening")
    kept = body.flash.read_text(encoding="utf-8")
    assert "example.com" not in kept
    assert "203.0.113.7" not in kept
    # The token of the other server was not shown to the core either.
    assert not any("synthetic" in headers.get("authorization", "") for _, headers in core.requests)


def test_a_pairing_stays_with_its_core(
    make_core: Callable[[], Core], core: Core, paired: Callable[..., Body]
) -> None:
    """An image for another core on the same flash: neither core gets what belongs to the other."""
    body = paired()
    token = body.setting("websocket", "token")
    assert token
    body.unplug()
    requests = len(core.requests)

    other = make_core()
    body.core_url = f"{other.url}/xiaozhi/ota/"
    body.plug_in()
    code = shown_code(body)
    assert body.setting("websocket", "token") is None
    other.pair(code)
    body.until_state("listening")
    other.conversation(1)
    other_token = body.setting("websocket", "token")
    assert other_token not in (None, token)
    assert body.setting("websocket", "url") == f"ws://127.0.0.1:{other.port}/xiaozhi/v1/"
    body.unplug()
    assert len(core.requests) == requests
    assert token not in str(other.requests)

    # Back at the first core. It still knows this body, but gives nobody its token a second time.
    body.core_url = f"{core.url}/xiaozhi/ota/"
    body.plug_in()
    core.pair(shown_code(body))
    body.until_state("listening")
    core.conversation(2)
    assert len(core.store.devices()) == 1
    assert token_of(body) == core.store.devices()[0].token_hash != hash_of_token(token)
    assert str(other_token) not in str(core.requests)


def ask_as(core: Core, body: Body, **headers: str) -> tuple[str, str]:
    """Someone else on the network who calls itself like this body. Gives the token and code it gets."""
    names = {"Device-Id": body.device_id, "Client-Id": str(body.setting("board", "uuid")), **headers}
    reply = httpx.post(f"{core.url}/xiaozhi/ota/", json={}, headers=names, trust_env=False, timeout=PATIENCE)
    found = reply.json()
    return found.get("websocket", {}).get("token", ""), found.get("activation", {}).get("code", "")


def test_only_the_body_that_showed_the_code_gets_the_token(
    core: Core, make_body: Callable[..., Body]
) -> None:
    body = make_body()
    code = shown_code(body)
    secret = body.setting("pebbo", "pairing")
    assert secret and re.fullmatch("[0-9a-f]{64}", secret)
    core.answers.clear()  # The conversation waits, the pairing does not.
    strangers = [{}, {"Pairing-Secret": "5a" * 32}]
    assert ask_as(core, body) == ("", "")
    token, other_code = ask_as(core, body, **strangers[1])
    assert not token and other_code != code
    core.pair(code)
    for headers in strangers * 3:
        assert ask_as(core, body, **headers)[0] == ""
    core.answers.set()
    body.until_state("listening")
    token = body.setting("websocket", "token") or ""
    assert hash_of_token(token) == core.store.devices()[0].token_hash
    assert body.setting("pebbo", "pairing") is None
    # Not even the secret helps once the token is with the body.
    for headers in [*strangers, {"Pairing-Secret": secret}]:
        assert ask_as(core, body, **headers)[0] == ""
    for private in (token, secret, code):
        assert not body.logged(private)


def test_a_body_that_restarts_after_its_code_was_entered(core: Core, make_body: Callable[..., Body]) -> None:
    body = make_body()
    code = shown_code(body)
    secret = body.setting("pebbo", "pairing")
    body.unplug()
    core.pair(code)
    core.stop()  # And the core restarts, too.
    core.start()
    body.plug_in()
    body.until_state("listening")
    core.conversation(1)
    assert body.logged("Alert [link]") == 1
    assert secret and body.setting("pebbo", "pairing") is None
    assert token_of(body) == core.store.devices()[0].token_hash


def test_a_body_whose_token_got_lost_shows_a_new_code(core: Core, make_body: Callable[..., Body]) -> None:
    """The core gave the token away, but the answer never arrived."""
    body = make_body()
    code = shown_code(body)
    secret = str(body.setting("pebbo", "pairing"))
    body.unplug()
    core.pair(code)
    lost, _ = ask_as(core, body, **{"Pairing-Secret": secret})
    assert lost
    body.plug_in()
    again = shown_code(body)
    assert again != code and not core.conversations
    core.pair(again)
    body.until_state("listening")
    core.conversation(1)
    assert len(core.store.devices()) == 1
    assert token_of(body) == core.store.devices()[0].token_hash != hash_of_token(lost)


def test_a_body_that_was_flashed_again_replaces_itself(core: Core, paired: Callable[..., Body]) -> None:
    body = paired()
    token, name = str(body.setting("websocket", "token")), body.setting("board", "uuid")
    before = core.store.devices()[0]
    core.store.rename_device(before.id, "Küche")
    body.unplug()
    body.flash.write_text("", encoding="utf-8")
    body.plug_in()
    code = shown_code(body)
    assert body.setting("board", "uuid") not in (None, name)
    assert core.store.device_by_token(token) is not None  # Until the owner enters the new code.
    core.pair(code)
    body.until_state("listening")
    core.conversation(2)
    [after] = core.store.devices()
    assert (after.id, after.name, after.token_hash) == (before.id, "Küche", token_of(body))
    assert core.store.device_by_token(token) is None


def older_core(core: Core, answer: dict[str, Any]) -> list[tuple[str, float]]:
    """Puts a core in its place that knows no secret and gives this answer. Notes each question and when."""
    asked: list[tuple[str, float]] = []
    app = FastAPI()

    @app.post("/xiaozhi/ota/")
    async def ota() -> dict[str, Any]:
        asked.append(("settings", time.monotonic()))
        return answer

    @app.post("/xiaozhi/ota/activate")
    async def activate() -> dict[str, str]:
        asked.append(("activate", time.monotonic()))
        return {}

    core.stop()
    core.start(app)
    return asked


def test_an_older_core_cannot_pair_this_firmware(core: Core, make_body: Callable[..., Body]) -> None:
    address = f"ws://127.0.0.1:{core.port}/xiaozhi/v1/"
    asked = older_core(core, {"websocket": {"url": address, "token": "synthetic", "version": 1}})
    body = make_body(speed=20)
    seen = body.until(lambda seen: "Core ist zu alt" in seen["message"], "why it cannot be paired")
    assert seen["state"] == "activating" and "synthetic" not in body.flash.read_text(encoding="utf-8")
    # It asks again after a hundred of its seconds, not in a loop. A busy computer only makes that later.
    wait_for(lambda: len(asked) >= 2, "the next question", 120)
    [(first, asked_at), (second, again_at)] = asked[:2]
    assert (first, second) == ("settings", "settings") and (again_at - asked_at) * 20 > 90
    core.stop()
    core.start()
    core.pair(shown_code(body, 120))
    body.until_state("listening")


def test_an_older_core_keeps_a_paired_body(core: Core, paired: Callable[..., Body]) -> None:
    body = paired()
    token = body.setting("websocket", "token")
    body.unplug()
    address = f"ws://127.0.0.1:{core.port}/xiaozhi/v1/"
    asked = older_core(core, {"websocket": {"url": address, "token": token, "version": 1}})
    body.plug_in()
    body.until_state("idle")
    assert [question for question, _ in asked] == ["settings"]
    assert body.setting("websocket", "token") == token


def test_a_restart_keeps_the_pairing_without_asking_the_core(core: Core, paired: Callable[..., Body]) -> None:
    body = paired()
    token = body.setting("websocket", "token")
    body.unplug()
    core.stop()
    body.plug_in()
    wait_for(lambda: body.logged("Check new version failed") >= 1, "a start without the core")
    assert body.setting("websocket", "token") == token
    core.start()
    body.until_state("listening", 30)
    core.conversation(2)


def test_a_server_from_the_setup_page_is_not_used(core: Core, make_body: Callable[..., Body]) -> None:
    """The first question to the core comes right after the setup, without a restart in between."""
    body = make_body(wifi_known=False)
    body.until(lambda seen: seen["state"] == "wifi_configuring", "the setup")
    body.tell("setup http://192.168.1.60:8100/xiaozhi/ota/")
    code = shown_code(body)
    assert body.setting("wifi", "ota_url") == "http://192.168.1.60:8100/xiaozhi/ota/"
    core.pair(code)
    body.until_state("listening")
    core.conversation(1)
    assert body.starts == 1
    body.unplug()
    body.plug_in()
    body.until_state("listening")
    assert body.setting("wifi", "ota_url") is None


def test_the_firmware_reaches_nothing_but_the_core(core: Core, paired: Callable[..., Body]) -> None:
    body = paired()
    here = f"127.0.0.1:{core.port}"
    assert body.probe("post", f"http://{here}/xiaozhi/ota/")
    assert body.probe("tcp", here)
    refused = [
        ("get", f"http://{here}/xiaozhi/ota/"),
        ("post", f"http://{here}/api/control/people"),
        ("post", "http://203.0.113.7/xiaozhi/ota/"),
        ("get", "https://example.com/"),
        ("websocket", "ws://203.0.113.7:8100/xiaozhi/v1/"),
        ("websocket", f"wss://{here}/xiaozhi/v1/"),
        ("websocket", "ws://127.0.0.1:1/xiaozhi/v1/"),
        ("tcp", "example.com:80"),
        ("tcp", "192.168.1.1:80"),
        ("tcp", "127.0.0.1:1"),
        ("tls", here),
        ("udp", here),
        ("mqtt", here),
    ]
    for kind, target in refused:
        assert not body.probe(kind, target), (kind, target)
    assert body.look()["state"] == "listening"


def test_a_core_cannot_send_the_body_elsewhere(core: Core, paired: Callable[..., Body]) -> None:
    body = paired()
    conversation = core.conversation(1)
    foreign = "http://203.0.113.7/synthetic"

    def call(number: int, tool: str, **arguments: str) -> None:
        request = {"name": tool, "arguments": arguments}
        payload = {"jsonrpc": "2.0", "id": number, "method": "tools/call", "params": request}
        conversation.send({"type": "mcp", "payload": payload})

    def answers() -> list[dict[str, Any]]:
        return [each["payload"] for each in core.said if each["type"] == "mcp"]

    # The body does listen to such calls: this one it carries out and answers.
    call(1, "self.get_device_status")
    wait_for(lambda: len(answers()) == 1, "the body answers a call")
    assert answers()[0]["id"] == 1
    assert "result" in answers()[0]
    conversation.send({"type": "notify", "audio_url": f"{foreign}.ogg"})
    wait_for(lambda: body.logged("Ignoring notify message") == 1, "the notification is ignored")
    assert body.logged("Refused a request") == 0
    call(2, "self.assets.set_download_url", url=foreign)
    call(3, "self.upgrade_firmware", url=foreign)
    wait_for(lambda: body.logged("Refused a request") == 1, "the firmware is refused")
    time.sleep(1)
    # It may restart, but comes back to this core with this firmware and these faces.
    body.until_state("listening")
    body.unplug()
    body.plug_in()
    body.until_state("listening")
    assert "203.0.113.7" not in body.flash.read_text(encoding="utf-8")


def test_a_foreign_firmware_is_refused(core: Core, make_body: Callable[..., Body]) -> None:
    """A core that was taken over answers with an update, a broker and another server."""
    core.stop()
    app = FastAPI()
    asked: list[str] = []

    @app.post("/xiaozhi/ota/")
    async def ota(response: Response) -> dict[str, Any]:
        asked.append("ota")
        response.headers["Pebbo-Pairing"] = "token"
        url = f"{core.url}/firmware.bin"
        return {
            "firmware": {"version": "99.0.0", "url": url, "force": 1},
            "mqtt": {"endpoint": "broker.example.com", "client_id": "synthetic"},
            "websocket": {"url": "ws://203.0.113.7:8100/xiaozhi/v1/", "token": "synthetic"},
        }

    @app.get("/firmware.bin")
    async def firmware() -> dict[str, str]:
        asked.append("firmware")
        return {}

    core.start(app)
    body = make_body(speed=20)
    body.until(lambda seen: seen["state"] == "idle" and hue(seen)[2] > hue(seen)[0], "no connection")
    assert asked == ["ota"]


def test_broken_messages_do_not_stop_the_body(core: Core, paired: Callable[..., Body]) -> None:
    body = paired()
    conversation = core.conversation(1)
    for text in ("", "{", "[]", "null", '{"type": 1}', '{"type": "tts"}', '{"type": "llm", "emotion": 5}'):
        conversation.send_raw(text)
    conversation.send_raw(json.dumps({"type": "tts", "state": "sentence_start", "text": "x", "glyphs": [1]}))
    conversation.send({"type": "tts", "state": "start"})
    body.until_state("speaking")
    for packet in (b"", b"\x00", b"\xff" * 400):
        conversation.send_raw(packet)
    conversation.send({"type": "tts", "state": "stop"})
    body.until_state("listening")
    conversation.play_tone(0.5)
    body.until(lambda seen: seen["peak"] > 6000, "the next answer is played")
    assert body.starts == 1
