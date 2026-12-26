"""Pebbo bodies: ESP32-S3 devices running the open xiaozhi-esp32 firmware.

The firmware asks an OTA address at boot where to connect. Pebbo answers that address
itself, so a body talks only to the local core:

1. ``POST /xiaozhi/ota/``: an unpaired body names a secret that it made up for this pairing
   and gets a six-digit code, which it shows and speaks. The owner enters the code in the
   control centre. Then the body that knows the secret gets its own token, once. A body that
   shows its token gets the WebSocket address only.
2. ``POST /xiaozhi/ota/activate``: the body asks whether the code was entered yet.
3. ``WS /xiaozhi/v1/``: the conversation. The body streams 16 kHz Opus from its
   microphone (with echo cancellation on the device) and plays 24 kHz Opus from Pebbo.
   The same voice pipeline as for the PC app runs on it. Whatever passes over it goes
   through the body's session (``pebbo.devices.sessions``), which ends with the pairing.

Protocol details: docs/devices.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import secrets
import sqlite3
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse, Response
from loguru import logger
from pipecat.frames.frames import (
    Frame,
    InputAudioRawFrame,
    InterruptionFrame,
    OutputAudioRawFrame,
    SystemFrame,
)
from pipecat.processors.frame_processor import FrameDirection
from pipecat.serializers.base_serializer import FrameSerializer
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketCallbacks,
    FastAPIWebsocketClient,
    FastAPIWebsocketInputTransport,
    FastAPIWebsocketOutputTransport,
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)

from pebbo import clock
from pebbo.delivery.book import SpeechPermit
from pebbo.devices.opus import FRAME_MS, OpusDecoder, OpusEncoder
from pebbo.devices.sessions import BUSY, FAILED, NORMAL, NOT_ALLOWED, NOT_PAIRED, BodySession, sessions_for
from pebbo.languages import Phrase, within
from pebbo.store import Device, Store, hash_of_token
from pebbo.voice.announce import GuardedOutput

if TYPE_CHECKING:
    from pebbo.voice.pipeline import VoiceServices

PAIRING_CODE_SECONDS = 10 * 60
# After the owner entered the code, the body has this long to fetch its token. It asks every few
# seconds. The rest is for a restart in between.
TOKEN_SECONDS = 2 * 60
# So many codes can be open at the same time. More would make it likely that a typing error pairs
# something else.
MAX_WAITING = 20
INPUT_RATE = 16_000
OUTPUT_RATE = 24_000
# A body that connected has this long to say hello.
_HELLO_TIMEOUT_SECONDS = 10.0
# What a body says about itself when it starts: at most this much, within this time.
_MAX_BOOT_BYTES = 32 * 1024
_BOOT_SECONDS = 10.0
_MAX_IDENTITY_CHARACTERS = 64
_SECRET = re.compile(r"[0-9a-f]{64}")
# What a body that is not paired shows.
_OLD_FIRMWARE = Phrase(
    "Die Firmware dieses Körpers ist zu alt zum Koppeln. Spiele die neue Firmware auf.",
    "The firmware of this body is too old for pairing. Install the new firmware.",
)
_ENTER_CODE = Phrase(
    "Gib diesen Code im Kontrollzentrum unter Geräte ein.",
    "Enter this code in the control centre under Devices.",
)
# Sound the core has taken but not worked through yet. A body that is further ahead than this
# is disconnected, so that its sound does not pile up in memory.
MAX_BACKLOG_SECONDS = 60.0
_MARK_SECONDS = 1.0
# How long a conversation has to stop by itself after its connection ended.
_STOP_SECONDS = 30.0
# After this much silence from the speech synthesis, Pebbo's turn on the body is over.
_SPEECH_END_SECONDS = 0.8
# Pebbo's emotions as the firmware's emotion names, which select the face on the screen.
FACES = {
    "happy": "happy",
    "laughing": "laughing",
    "surprised": "surprised",
    "sad": "sad",
    "embarrassed": "embarrassed",
    "sulky": "angry",
    "proud": "confident",
    "curious": "winking",
    "neutral": "neutral",
    "thinking": "thinking",
    "asleep": "sleepy",
    "awake": "happy",
}

Events = Callable[[dict[str, str]], Awaitable[None]]


def _server_time() -> dict[str, int]:
    now = datetime.now(clock.timezone())
    offset = now.utcoffset()
    return {
        "timestamp": int(now.timestamp() * 1000),
        "timezone_offset": int(offset.total_seconds() // 60) if offset else 0,
    }


def _bearer(value: str) -> str:
    return value.split(" ", 1)[1].strip() if value.lower().startswith("bearer ") else value.strip()


async def _boot_info(request: Request) -> dict[str, Any]:
    """What a body says about itself. Anything that is not an object counts as nothing."""
    data = bytearray()
    try:
        async with asyncio.timeout(_BOOT_SECONDS):
            async for part in request.stream():
                data += part
                if len(data) > _MAX_BOOT_BYTES:
                    raise HTTPException(413)
    except TimeoutError:
        raise HTTPException(408) from None
    return _json_object(bytes(data))


def _json_object(data: str | bytes) -> dict[str, Any]:
    try:
        found = json.loads(data)
    except (ValueError, RecursionError):
        return {}
    return found if isinstance(found, dict) else {}


def _part(info: dict[str, Any], name: str) -> dict[str, Any]:
    part = info.get(name)
    return part if isinstance(part, dict) else {}


def _secret_hash(request: Request) -> str | None:
    """The hash of the secret with which a body shows that the code on its screen is its own."""
    secret = request.headers.get("pairing-secret", "")
    return hash_of_token(secret) if _SECRET.fullmatch(secret) else None


def _address(request: Request) -> dict[str, Any]:
    """Where the conversation is. Without it the firmware looks for another way to talk."""
    host = request.url.hostname or "localhost"
    port = request.url.port or (443 if request.url.scheme == "https" else 80)
    scheme = "wss" if request.url.scheme == "https" else "ws"
    return {"url": f"{scheme}://{host}:{port}/xiaozhi/v1/", "version": 1}


def _code_for(store: Store, device_id: str, client_id: str, secret_hash: str, board: str) -> str | None:
    """The code that this body shows, or None if too many wait already."""
    waiting, now = store.waiting_bodies(), time.time()
    mine = (device_id, client_id, secret_hash)
    own = next((body for body in waiting if (body.device_id, body.client_id, body.secret_hash) == mine), None)
    if own is not None and own.expires_at > now + 60:
        return own.code
    if own is None and len(waiting) >= MAX_WAITING:
        logger.warning("Too many bodies wait to be paired")
        return None
    taken = {body.code for body in waiting}
    while (code := f"{secrets.randbelow(1_000_000):06d}") in taken:
        pass
    store.request_pairing(device_id, client_id, board, code, now + PAIRING_CODE_SECONDS, secret_hash)
    logger.info("A new Pebbo body asks to be paired")
    return code


def device_router(store: Store, voice: VoiceServices | None = None) -> APIRouter:
    """The endpoints of the firmware: where to connect, pairing, and the conversation."""
    router = APIRouter(prefix="/xiaozhi")

    def identity(request: Request) -> tuple[str, str]:
        return request.headers.get("device-id", "").lower(), request.headers.get("client-id", "")

    @router.api_route("/ota/", methods=["GET", "POST"])
    async def ota(request: Request) -> Response:
        device_id, client_id = identity(request)
        if not device_id or not client_id:
            return JSONResponse({"error": "Device-Id and Client-Id are required"}, status_code=400)
        if max(len(device_id), len(client_id)) > _MAX_IDENTITY_CHARACTERS:
            return JSONResponse({"error": "Device-Id or Client-Id is too long"}, status_code=400)
        info = await _boot_info(request) if request.method == "POST" else {}
        version = str(_part(info, "application").get("version", "0.0.0"))
        reply: dict[str, Any] = {"server_time": _server_time(), "firmware": {"version": version, "url": ""}}
        # Its names say which body asks, not that it is that body: anyone may know them.
        device = store.device(device_id, client_id)
        secret_hash = _secret_hash(request)
        shown = _bearer(request.headers.get("authorization", ""))
        kind = "none"
        if device is not None and shown and hash_of_token(shown) == device.token_hash:
            store.touch_device(device)
            reply["websocket"] = _address(request)
        elif secret_hash is None and device is not None:
            reply["websocket"] = _address(request)  # Older firmware goes on with the token it has.
        elif secret_hash is None:
            reply["activation"] = {"code": "", "message": within(_OLD_FIRMWARE, store.language)}
        elif handed := store.hand_over(device_id, client_id, secret_hash):
            given, token = handed
            store.touch_device(given)
            logger.info("Pebbo body {} was given its token", given.id)
            reply["websocket"] = {**_address(request), "token": token}
            kind = "token"
        else:
            board = str(_part(info, "board").get("name") or request.headers.get("user-agent", ""))
            board = board.split("/")[0][:_MAX_IDENTITY_CHARACTERS] or "unknown"
            code = _code_for(store, device_id, client_id, secret_hash, board)
            if code is None:
                return JSONResponse({"error": "Too many bodies wait to be paired"}, status_code=503)
            reply["activation"] = {
                "code": code,
                "message": within(_ENTER_CODE, store.language),
                "timeout_ms": PAIRING_CODE_SECONDS * 1000,
            }
            kind = "code"
        return JSONResponse(reply, headers={"Pebbo-Pairing": kind})

    @router.post("/ota/activate")
    async def activate(request: Request) -> Response:
        secret_hash = _secret_hash(request)
        if secret_hash is not None and store.awaits_token(*identity(request), secret_hash):
            return JSONResponse({"status": "paired"})
        return JSONResponse({"status": "pending"}, status_code=202)

    @router.websocket("/v1/")
    async def body(websocket: WebSocket) -> None:
        await serve_body(websocket, store, voice)

    return router


def is_online(store: Store, device: Device) -> bool:
    return sessions_for(store).online(device)


def end_unpaired(store: Store) -> None:
    """Call this right after a pairing was removed. Its connection exchanges nothing more.

    The body must pair again to come back. Nothing here waits for the body.
    """
    sessions_for(store).end_unpaired()


def pair(store: Store, code: str) -> Device | None:
    """Pair the body that shows this code. Called from the control centre."""
    device = store.pair_device(code, time.time() + TOKEN_SECONDS)
    if device is not None:
        end_unpaired(store)  # If it was paired before, its earlier token is over.
        logger.info("Pebbo body {} paired", device.id)
    return device


class XiaozhiSerializer(FrameSerializer):
    """Turns the body's Opus packets into audio frames and its JSON messages into callbacks."""

    def __init__(self, on_message: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
        super().__init__()
        self._decoder = OpusDecoder(INPUT_RATE)
        self._on_message = on_message

    async def serialize(self, frame: Frame) -> str | bytes | None:
        # The output transport encodes audio itself, see BodyOutputTransport.
        return None

    async def deserialize(self, data: str | bytes) -> Frame | None:
        if isinstance(data, bytes):
            pcm = self._decoder.decode(data)
            return InputAudioRawFrame(audio=pcm, sample_rate=INPUT_RATE, num_channels=1) if pcm else None
        if message := _json_object(data):
            await self._on_message(message)
        return None


@dataclass
class HeardFrame(SystemFrame):
    """Follows the body's sound through the pipeline. Whatever is ahead of it was worked through."""

    seconds: float


class BodyClient(FastAPIWebsocketClient):
    """Pipecat's view of the connection. Everything passes through the body's session."""

    def __init__(self, session: BodySession, callbacks: FastAPIWebsocketCallbacks) -> None:
        super().__init__(session.websocket, callbacks)
        self._session = session

    @property
    def is_connected(self) -> bool:
        return not self._session.ended and super().is_connected

    async def receive(self) -> AsyncIterator[str | bytes]:
        # When the session ends, the conversation sees the same as when a body hangs up.
        while (message := await self._session.receive()) is not None:
            yield message

    async def send(self, data: str | bytes, *, allowed: Callable[[], bool] | None = None) -> bool:
        return await self._session.send(data, allowed=allowed)

    async def trigger_client_connected(self) -> None:
        if self._session.alive():
            await super().trigger_client_connected()

    async def disconnect(self) -> None:
        """The input and the output are both done with the connection."""
        self._leave_counter -= 1
        if self._leave_counter > 0:
            return
        self._closing = True
        # Whoever serves the session says goodbye to the body. The pipeline does not wait for it.
        self._session.end()


class BodyInputTransport(FastAPIWebsocketInputTransport):
    """Takes the body's sound, but only as much as the conversation keeps up with."""

    def __init__(self, *args: Any, session: BodySession, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._session = session
        # Seconds of sound: taken from the body, passed on, passed on at the last mark, and
        # worked through.
        self._taken = 0.0
        self._passed = 0.0
        self._marked = 0.0
        self.heard = 0.0

    async def push_audio_frame(self, frame: InputAudioRawFrame) -> None:
        self._taken += len(frame.audio) / (2 * INPUT_RATE)
        if self._taken - self.heard > MAX_BACKLOG_SECONDS:
            logger.warning("Pebbo body {} sends more than the core can handle", self._session.device.id)
            self._session.end(NOT_ALLOWED)
            return
        await super().push_audio_frame(frame)

    async def push_frame(self, frame: Frame, direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
        await super().push_frame(frame, direction)
        if isinstance(frame, InputAudioRawFrame):
            self._passed += len(frame.audio) / (2 * INPUT_RATE)
            if self._passed - self._marked >= _MARK_SECONDS:
                self._marked = self._passed
                await super().push_frame(HeardFrame(self._marked))


class BodyOutputTransport(GuardedOutput, FastAPIWebsocketOutputTransport):
    """Sends Pebbo's speech as 60 ms Opus packets, framed by the firmware's tts messages.

    The firmware plays audio only between ``tts start`` and ``tts stop``, so the start is
    sent before the first packet of each answer and the stop after a short silence.
    """

    _client: BodyClient

    def __init__(
        self,
        *args: Any,
        send_json: Callable[[dict[str, Any]], Awaitable[bool]],
        on_heard: Callable[[float], None],
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._encoder = OpusEncoder(OUTPUT_RATE)
        self._send_json = send_json
        self._on_heard = on_heard
        self._speaking = False
        self._last_audio = 0.0
        self._watch: asyncio.Task[None] | None = None

    async def write_block(self, frame: OutputAudioRawFrame, permit: SpeechPermit | None) -> bool:
        """Whether the body took all of it. What it did not take does not count as played."""
        if self._client.is_closing or not self._client.is_connected:
            return False
        if permit is not None and not permit.stands():
            self._encoder.clear()
            await self._end_speech(flush=False)
            return False
        if not self._speaking:
            self._speaking = True
            if not await self._send_json({"type": "tts", "state": "start"}):
                self._speaking = False
                return False
            # The firmware switches state on its main task; give it a moment before audio.
            await asyncio.sleep(0.05)
            self._watch = self.create_task(self._watch_for_end())
        self._last_audio = time.monotonic()
        for packet in self._encoder.encode(frame.audio):
            sent = await self._client.send(packet, allowed=permit.hand_over if permit else None)
            # The write can itself suspend. Even on the last packet, end the
            # private utterance before an unrelated answer can follow it.
            if not sent or (permit is not None and not permit.stands()):
                self._encoder.clear()
                await self._end_speech(flush=False)
                return False
        if not self._client.is_connected:  # It may take several frames to fill a packet.
            return False
        await self._write_audio_sleep()
        return True

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        if isinstance(frame, HeardFrame):
            self._on_heard(frame.seconds)
            return
        await super().process_frame(frame, direction)
        if isinstance(frame, InterruptionFrame):
            self._encoder.clear()
            await self._end_speech(flush=False)

    async def _watch_for_end(self) -> None:
        while self._speaking:
            await asyncio.sleep(0.1)
            if time.monotonic() - self._last_audio > _SPEECH_END_SECONDS:
                await self._end_speech(flush=True)

    async def _end_speech(self, *, flush: bool) -> None:
        if not self._speaking:
            return
        self._speaking = False
        if flush and self._client.is_connected:
            for packet in self._encoder.flush():
                await self._client.send(packet)
        if self._client.is_connected:
            await self._send_json({"type": "tts", "state": "stop"})


class BodyTransport(FastAPIWebsocketTransport):
    """A Pipecat transport for one connected body."""

    def __init__(self, session: BodySession, on_message: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
        params = FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            audio_in_sample_rate=INPUT_RATE,
            audio_out_sample_rate=OUTPUT_RATE,
            # A private block must leave no tail for a later packet or the silence timer.
            audio_out_10ms_chunks=FRAME_MS // 10,
            serializer=XiaozhiSerializer(on_message),
        )
        super().__init__(session.websocket, params)
        self._websocket = session.websocket
        self._client: BodyClient = BodyClient(session, self._callbacks)
        self._input: BodyInputTransport = BodyInputTransport(
            self, self._client, self._params, session=session
        )
        self._output = BodyOutputTransport(
            self, self._client, self._params, send_json=self.send_json, on_heard=self._heard
        )

    def _heard(self, seconds: float) -> None:
        self._input.heard = seconds

    async def send_json(self, message: dict[str, Any]) -> bool:
        return await self._client.send(json.dumps(message, ensure_ascii=False))


def _paired_body(websocket: WebSocket, store: Store) -> Device | None:
    """The body that connects, if it shows the token of its own pairing."""
    device = store.device_by_token(_bearer(websocket.headers.get("authorization", "")))
    if device is None or device.device_id != websocket.headers.get("device-id", "").lower():
        return None
    # The firmware also names itself. After its flash was erased it is another one.
    return device if websocket.headers.get("client-id", device.client_id) == device.client_id else None


async def serve_body(websocket: WebSocket, store: Store, voice: VoiceServices | None) -> None:
    """Accept a paired body and run Pebbo's conversation pipeline on it.

    Only a body without a valid pairing is refused before its WebSocket is accepted. Any other
    reason comes as a close code, so that a body never takes it for a missing pairing.
    """
    try:
        device = _paired_body(websocket, store)
    except sqlite3.Error as error:
        logger.warning("The pairing of a body could not be looked up: {}", type(error).__name__)
        await websocket.accept()
        await websocket.close(code=FAILED)
        return
    if device is None:
        logger.info("A body without a valid pairing tried to connect")
        await websocket.close(code=NOT_PAIRED)
        return
    if voice is None:
        logger.info("Pebbo body {} has to wait: this core runs without voice", device.id)
        await websocket.accept()
        await websocket.close(code=BUSY)
        return
    sessions = sessions_for(store)
    session = sessions.open(websocket, store, device)
    try:
        await websocket.accept()
        hello = await session.receive(_HELLO_TIMEOUT_SECONDS)
        if hello is None:
            return
        if not isinstance(hello, str) or _json_object(hello).get("type") != "hello":
            session.end(NOT_ALLOWED)
            return
        if not await sessions.admit(session) or not await session.send(_hello(session)):
            return
        store.touch_device(device)
        logger.info("Pebbo body {} connected", device.id)
        await _talk(session, voice)
        logger.info("Pebbo body {} disconnected", device.id)
    except Exception:
        # The body must not take a failure of the core for an ordinary end.
        session.end(FAILED)
        raise
    finally:
        session.end()
        sessions.release(session)
        try:
            await session.close()
        finally:
            session.leave()
        with contextlib.suppress(sqlite3.Error):  # The core may be stopping.
            store.touch_device(device)


def _hello(session: BodySession) -> str:
    audio = {"format": "opus", "sample_rate": OUTPUT_RATE, "channels": 1, "frame_duration": 60}
    return json.dumps(
        {"type": "hello", "transport": "websocket", "session_id": session.id, "audio_params": audio}
    )


async def _talk(session: BodySession, voice: VoiceServices) -> None:
    """Run the conversation of a session, and stop it when the session ends."""
    from pebbo.voice.pipeline import run_conversation

    wake: list[Callable[[], Awaitable[None]]] = []
    aborted: list[Callable[[], None]] = []

    async def on_message(message: dict[str, Any]) -> None:
        kind, state = message.get("type"), message.get("state")
        if kind == "listen" and state == "detect":
            # The body's own wake word fired.
            for handler in wake:
                await handler()
        elif kind == "abort":
            # The body stopped playing. What Pebbo was saying on its own was not heard whole.
            for stopped in aborted:
                stopped()
            await transport.send_json({"type": "tts", "state": "stop"})

    transport = BodyTransport(session, on_message)

    async def events(data: dict[str, str]) -> None:
        face = FACES.get(data.get("emotion") or data.get("state") or "")
        if face:
            await transport.send_json({"type": "llm", "emotion": face})

    if session.alive():
        await _until_over(
            session,
            run_conversation(
                transport,
                voice,
                events=events,
                on_wake_handler=wake.append,
                on_abort_handler=aborted.append,
                # Hearing and answering is not all that ends with the session: so does acting.
                allowed=session.alive,
                heard_out=session.counts,
                pairing=session.device.token_hash or "",
            ),
        )


async def _until_over(session: BodySession, conversation: Coroutine[Any, Any, None]) -> None:
    task = session.conversation = asyncio.create_task(conversation)
    try:
        await asyncio.wait({task, session.over}, return_when=asyncio.FIRST_COMPLETED)
        failed = task.done() and not task.cancelled() and task.exception() is not None
        session.end(FAILED if failed else NORMAL)
        await session.close()
        # The pipeline saw the end of the connection and stops by itself.
        await asyncio.wait({task}, timeout=_STOP_SECONDS)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait({task}, timeout=_STOP_SECONDS)
    if not task.done():
        logger.error("The conversation with Pebbo body {} does not stop", session.device.id)
    elif not task.cancelled() and (error := task.exception()) is not None:
        logger.opt(exception=error).error("The conversation with Pebbo body {} failed", session.device.id)
