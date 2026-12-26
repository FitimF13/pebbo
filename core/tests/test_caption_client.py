"""What a real client on this computer gets from a real core, with stand-ins for the models.

The core application serves ``/api/offer`` on a port of its own on 127.0.0.1. The client is
the one the voice tools use (``tools/local_client.py`` and ``tools/voice_latency.py``): a WebRTC
connection without ICE servers, a scripted microphone and the data channel the PC app reads.
Audio really goes both ways, through the real transport, the real speech recognition service
and Pebbo's whole pipeline. The models are stand-ins: loud audio is speech, the pitch of a
tone says which sentence speech recognition makes of it, and the language model answers from
a script.

The connection stays on 127.0.0.1: WebRTC is given this address only, and the test-wide
network rules (``conftest.py``) refuse everything else.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aioice.ice
import numpy as np
import pytest
import uvicorn
from consents import agree
from fake_ollama import FakeOllama, Kind, fake_ollama, tool_calls, verdict
from loguru import logger
from pipecat.audio.vad.vad_analyzer import VADAnalyzer, VADParams
from pipecat.frames.frames import Frame, TTSAudioRawFrame
from pipecat.transports.smallwebrtc.transport import RawAudioTrack
from test_captions import ANSWER, ASKED, PRIVATE, PRIVATE_MARKS
from test_voice_tools import voice_latency
from voice_stage import _Answers, _SmartTurn, _Voice

from pebbo.app import create_app
from pebbo.config import VoiceConfig
from pebbo.delivery import delivery_for
from pebbo.models_router import ComputeDevice
from pebbo.routines.structure import llm_structurer
from pebbo.store import Store
from pebbo.tools import builtin_tools
from pebbo.voice import models, pipeline
from pebbo.voice.captions import STATE_MESSAGES
from pebbo.voice.models import SharedWhisperSTTService

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

# The pitch of the microphone's tone, and what speech recognition makes of it.
REQUEST_HZ, ECHO_HZ, COUGH_HZ = 400, 800, 1600
# A part of the private announcement, as a microphone catches it from the loudspeaker.
ECHO = "ich soll dich erinnern Zimtstern Vor"
SENTENCES = {REQUEST_HZ: ASKED, ECHO_HZ: ECHO, COUGH_HZ: ""}


def tone(seconds: float, hz: int) -> np.ndarray:
    """What the microphone records, at the client's sample rate."""
    at = np.arange(int(voice_latency.RATE * seconds)) / voice_latency.RATE
    samples: np.ndarray = (np.sin(2 * np.pi * hz * at) * 9000).astype(np.int16)
    return samples


class _LoudIsSpeech(VADAnalyzer):
    """Stands in for the voice detection model: loud audio is speech."""

    def __init__(self, params: VADParams) -> None:
        super().__init__(params=params)

    def num_frames_required(self) -> int:
        return self.sample_rate // 100

    def voice_confidence(self, buffer: bytes) -> float:
        samples = np.frombuffer(buffer, dtype=np.int16).astype(np.float64)
        return 1.0 if float(np.sqrt(np.mean(samples**2))) > 1000 else 0.0


class _Whisper:
    """Stands in for the speech recognition model: the pitch of the audio says what was said."""

    def __init__(self) -> None:
        self.heard: list[str] = []

    def transcribe(self, audio: np.ndarray, **_options: Any) -> tuple[list[Any], None]:
        spectrum = np.abs(np.fft.rfft(audio))
        pitch = float(np.argmax(spectrum)) * 16_000 / len(audio)
        text = next((said for hz, said in SENTENCES.items() if abs(pitch - hz) < hz * 0.2), "")
        self.heard.append(text)
        return ([SimpleNamespace(text=f" {text}", no_speech_prob=0.0)] if text else []), None


class _ToneVoice(_Voice):
    """Stands in for speech synthesis: every sentence is a tone that survives the audio codec."""

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame | None, None]:
        at = np.arange(int(16_000 * self._stage.sentence_seconds)) / 16_000
        samples = (np.sin(2 * np.pi * 500 * at) * 9000).astype(np.int16)
        yield TTSAudioRawFrame(samples.tobytes(), 16_000, 1, context_id=context_id)


class _Core:
    """What the test needs of the core it started."""

    def __init__(self, ollama: FakeOllama) -> None:
        self.store = Store(":memory:")
        self.sara = self.store.add_person("Sara", "owner")
        self.whisper = _Whisper()
        self.url = ""
        # Says something private, as the reminder scheduler does. Set once a client is connected.
        self.announce: Any = None
        # What the stand-ins of the conversation model and the voice read.
        self.answer, self.finished, self.sentence_seconds = ANSWER, True, 0.4
        self.seen: list[str] = []
        self.queued: set[str] = set()
        self.slow: dict[str, asyncio.Event] = {}
        self.silent: set[str] = set()
        self.broken: set[str] = set()
        self._ollama = ollama
        script: dict[Kind, dict[str, Any]] = {
            "decide": tool_calls(("nothing", {})),
            "consent": verdict("zustimmung"),
            "structure": tool_calls(("teach_routine", {})),
        }
        ollama.brain = lambda kind, _body: script[kind]

    def services(self) -> Any:
        async def nothing() -> None:
            return None

        def connect(_speak: object, _source: object, announce: Any) -> None:
            self.announce = announce
            delivery_for(self.store).router.connect(announce, _source)

        url = self._ollama.url
        scheduler = SimpleNamespace(
            connect=connect,
            disconnect=lambda _speak: None,
            deliver_due=nothing,
            announce=lambda *_said: nothing(),
            start=lambda: None,
            stop=nothing,
        )

        def stt() -> SharedWhisperSTTService:
            # The service of the running core, with the model stand-in behind it.
            return SharedWhisperSTTService(
                device="cpu",
                compute_type="int8",
                settings=SharedWhisperSTTService.Settings(model="stand-in", language="de", hotwords="Pebbo"),
            )

        return SimpleNamespace(
            config=VoiceConfig(require_wake_phrase=False, conversation_timeout=60.0, tts_pitch=1.0),
            store=self.store,
            registry=builtin_tools(llm_structurer(lambda: (url, "test"))),
            recognizer=None,
            router=None,
            scheduler=scheduler,
            device=lambda: ComputeDevice(0, "Test", url, "test", 0),
            stt=stt,
            llm=lambda _device, outside=None: _Answers(self, outside),  # type: ignore[arg-type]
            tts=lambda honest, announcements: _ToneVoice(self, honest, announcements),  # type: ignore[arg-type]
        )

    def asked(self) -> str:
        """Everything a model was asked."""
        kinds: tuple[Kind, ...] = ("decide", "consent", "structure")
        return str([body for kind in kinds for body in self._ollama.asked(kind)]) + str(self.seen)


@contextlib.asynccontextmanager
async def running_core(
    ollama: FakeOllama, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> AsyncIterator[_Core]:
    """A core on a port of its own on this computer, with stand-ins for every model."""
    monkeypatch.setenv("PEBBO_DATA_DIR", str(tmp_path))
    core = _Core(ollama)
    monkeypatch.setattr(models, "whisper_model", lambda *_options: core.whisper)
    monkeypatch.setattr(pipeline, "SileroVADAnalyzer", lambda params: _LoudIsSpeech(params))
    monkeypatch.setattr(pipeline, "LocalSmartTurnAnalyzerV3", lambda **_options: _SmartTurn(core))  # type: ignore[arg-type]
    # WebRTC offers every address of this computer but 127.0.0.1. Here it is the only one.
    monkeypatch.setattr(aioice.ice, "get_host_addresses", lambda **_which: ["127.0.0.1"])
    app = create_app(voice=core.services())
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_config=None, access_log=False))
    serving = asyncio.create_task(server.serve())
    try:
        while not server.started:
            assert not serving.done(), "the core did not start"
            await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        core.url = f"http://127.0.0.1:{port}"
        yield core
    finally:
        server.should_exit = True
        await asyncio.wait({serving}, timeout=15)
        assert serving.done()


async def until(done: Callable[[], bool], what: str, seconds: float = 20.0) -> None:
    deadline = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < deadline, f"did not happen: {what}"
        await asyncio.sleep(0.02)


def test_only_one_ten_millisecond_piece_can_be_on_its_way_to_webrtc(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PEBBO_QUIET_HOURS", "00:00-00:00")
    sent: list[int] = []
    add = RawAudioTrack.add_audio_bytes

    async def play() -> None:
        with fake_ollama(lambda _kind, _body: {}) as ollama:
            async with running_core(ollama, monkeypatch, tmp_path) as core:
                talk = voice_latency.Conversation(core.url)
                await talk.connect()
                try:
                    await until(lambda: core.announce is not None, "the connected conversation")
                    delivery = delivery_for(core.store)
                    (source,) = delivery.router._speakers
                    agree(core.store, core.sara)
                    ticket = delivery.whereabouts.voice_started(source)
                    delivery.whereabouts.voice_recognised(ticket, core.sara.id)

                    def take(track: RawAudioTrack, audio: bytes) -> Any:
                        result = add(track, audio)
                        if any(audio):
                            sent.append(len(audio) * 1000 // (2 * track._sample_rate))
                            if len(sent) == 1:
                                # This piece is already on the track and has not been read yet.
                                core.store.reset_voice(core.sara.id)
                        return result

                    monkeypatch.setattr(RawAudioTrack, "add_audio_bytes", take)
                    core.store.add_reminder(core.sara.id, "synthetic", time.time() - 1)
                    await delivery.router.run()
                    await until(lambda: bool(delivery.book.outbox(core.sara.id)), "the phone outbox")
                    assert sent == [10]
                    assert delivery.book.outbox(core.sara.id)[0].played_at is None
                finally:
                    await talk.close()

    asyncio.run(play())


def test_a_private_reminder_the_pc_app_took_whole_counts_as_spoken(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PEBBO_QUIET_HOURS", "00:00-00:00")

    async def play() -> None:
        with fake_ollama(lambda _kind, _body: {}) as ollama:
            async with running_core(ollama, monkeypatch, tmp_path) as core:
                talk = voice_latency.Conversation(core.url)
                await talk.connect()
                try:
                    await until(lambda: core.announce is not None, "the connected conversation")
                    delivery = delivery_for(core.store)
                    (source,) = delivery.router._speakers
                    agree(core.store, core.sara)
                    ticket = delivery.whereabouts.voice_started(source)
                    delivery.whereabouts.voice_recognised(ticket, core.sara.id)
                    core.store.add_reminder(core.sara.id, "synthetic", time.time() - 1)
                    assert await delivery.router.run() == []
                    await asyncio.wait_for(delivery.router.settled(), 15)
                    assert [step.kind for step in await delivery.router.run()] == ["spoken"]
                    (entry,) = delivery.book.open()
                    assert entry.played_at is not None and entry.queued_at is None
                finally:
                    await talk.close()

    asyncio.run(play())


def test_a_client_on_this_computer_gets_accepted_turns_and_nothing_of_a_private_announcement(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lines: list[str] = []
    sink = logger.add(lambda line: lines.append(str(line)), level="TRACE", format="{name} {message}")

    async def scene(core: _Core) -> Any:
        # The client keeps every message of the data channel, as the PC app gets them.
        talk = voice_latency.Conversation(core.url)
        await talk.connect()

        def said(start: float) -> str:
            return str(talk.texts(("says",), start))

        try:
            # An ordinary request is heard, shown, answered and can be heard.
            started = time.monotonic()
            spoken = await talk.microphone.play(tone(1.2, REQUEST_HZ))
            await until(lambda: said(started) == ANSWER, "the answer's caption")
            assert talk.heard(started) == ASKED
            assert await talk.first_audible(spoken, 10.0) is not None
            phases = talk.phases(spoken, time.monotonic())
            assert {"transcript", "llm_started", "llm_first_text", "pebbo_speaking"} <= set(phases)
            assert await talk.quiet(0.6)

            # Pebbo says something to one person, loud enough for the microphone.
            private = time.monotonic()
            core.sentence_seconds = 3.0
            announcement = asyncio.ensure_future(core.announce(PRIVATE, lambda: True))
            assert await talk.first_audible(private, 10.0) is not None
            core.sentence_seconds = 0.4
            # The microphone catches a part of it, then a cough, then another part.
            await talk.microphone.play(tone(0.7, ECHO_HZ))
            assert await announcement == "lost"
            await asyncio.sleep(0.35)
            await talk.microphone.play(tone(0.4, COUGH_HZ))
            await asyncio.sleep(0.35)
            await talk.microphone.play(tone(0.7, ECHO_HZ))
            await until(lambda: core.whisper.heard.count(ECHO) == 2, "the echo's transcripts")
            await asyncio.sleep(1.0)
            assert talk.heard(private) == "" and said(private) == ""
            assert talk.count("bot-llm-started", private) == 0, "the echo started no answer"

            # The conversation goes on once the announcement is over.
            await asyncio.sleep(1.0)
            again = time.monotonic()
            await talk.microphone.play(tone(1.2, REQUEST_HZ))
            await until(lambda: said(again) == ANSWER, "the next answer's caption")
            assert talk.heard(again) == ASKED
            assert await talk.quiet(0.6)
            return talk.events
        finally:
            await talk.close()
            await asyncio.sleep(0.5)

    async def run() -> tuple[Any, _Core]:
        with fake_ollama(lambda _kind, _body: {}) as ollama:
            async with running_core(ollama, monkeypatch, tmp_path) as core:
                events = await scene(core)
            return events, core

    try:
        events, core = asyncio.run(run())
    finally:
        logger.remove(sink)

    # Speech recognition did hear the announcement, and nothing of it left the core.
    assert core.whisper.heard.count(ECHO) == 2 and core.whisper.heard.count(ASKED) == 2
    told = json.dumps([[kind, data] for _, kind, data in events], ensure_ascii=False)
    kinds = {kind for _, kind, _ in events}
    assert kinds <= STATE_MESSAGES | {"heard", "says", "phase:transcript", "phase:llm-text", "server-message"}
    assert {"heard", "says", "bot-ready", "user-started-speaking", "bot-started-speaking"} <= kinds
    places = {
        "client": told,
        "models": core.asked(),
        "database": "\n".join(core.store._db.iterdump()),
        "log": "\n".join(lines),
    }
    assert [place for place, held in places.items() if any(mark in held for mark in PRIVATE_MARKS)] == []
    # The log of this run is the whole one, from the lowest level of every module.
    assert "Transcribed" in places["log"] and "Client connected" in places["log"]
    # A dropped piece stopped Pebbo without holding up the conversation behind it.
    assert "Heard over a private announcement" in places["log"]
    assert "timed out waiting for task to cancel" not in places["log"]
    assert "Saturnringe" in places["models"]
