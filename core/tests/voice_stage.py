"""Pebbo's real voice pipeline with stand-ins where models, a microphone and a loudspeaker would be.

``run_conversation`` puts the pipeline together as in the running core. The tests send what the
voice detection and speech recognition would report, in any order and with any delay, and read
what was played. The model is a scripted stand-in on 127.0.0.1, the audio is synthetic.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import numpy as np
import pytest
from fake_ollama import Call, FakeOllama, Kind, tool_calls, verdict
from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InputAudioRawFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    OutputAudioRawFrame,
    OutputTransportMessageFrame,
    OutputTransportMessageUrgentFrame,
    StartFrame,
    STTMetadataFrame,
    TTSAudioRawFrame,
    TTSTextFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.settings import TTSSettings
from pipecat.services.stt_latency import WHISPER_TTFS_P99
from pipecat.services.tts_service import TTSService
from pipecat.transports.base_output import BaseOutputTransport
from pipecat.transports.base_transport import TransportParams
from routine_probe import TURN_ON, SimulatedHome
from test_turn_speakers import Voices

from pebbo.approvals.service import Approvals
from pebbo.config import VoiceConfig
from pebbo.delivery import Said, delivery_for
from pebbo.models_router import ComputeDevice
from pebbo.people.speaker import SAMPLE_RATE
from pebbo.routines.storage import routine_book
from pebbo.routines.structure import llm_structurer
from pebbo.store import Person, Store
from pebbo.tools import builtin_tools
from pebbo.voice import assistant, pipeline
from pebbo.voice.announce import Announcements, AnnouncementStartFrame, DiscreetTTSService
from pebbo.voice.backchannel import SpokenTextMemory
from pebbo.voice.floor import Floor
from pebbo.voice.honesty import HonestSpeech
from pebbo.voice.models import HeardFrame

Announcer = Callable[[str, Callable[[], bool]], Awaitable[Said]]
LIGHT: Call = (TURN_ON, {"name": "Küchenlicht"})
_RATE = 16_000


class _SmartTurn:
    """Stands in for Smart Turn: a sentence is finished if the test says so."""

    speech_triggered = False
    params = None

    def __init__(self, stage: Stage) -> None:
        self._stage = stage

    def set_sample_rate(self, _rate: int) -> None:
        pass

    def update_vad_start_secs(self, _seconds: float) -> None:
        pass

    def append_audio(self, _audio: bytes, _is_speech: bool) -> EndOfTurnState:
        return EndOfTurnState.INCOMPLETE

    async def analyze_end_of_turn(self) -> tuple[EndOfTurnState, None]:
        return EndOfTurnState.COMPLETE if self._stage.finished else EndOfTurnState.INCOMPLETE, None

    def clear(self) -> None:
        pass

    async def cleanup(self) -> None:
        pass


class _Passes(FrameProcessor):
    """Passes everything on. Stands in for the microphone."""

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)


class _Recognition(_Passes):
    """Stands in for speech recognition, and announces how long a transcript may take like Whisper."""

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, StartFrame):
            await self.push_frame(STTMetadataFrame("Test", ttfs_p99_latency=WHISPER_TTFS_P99))


class _Answers(FrameProcessor):
    """Stands in for the conversation model: answers every turn with the next scripted answer."""

    def __init__(self, stage: Stage) -> None:
        super().__init__()
        self._stage = stage

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if not isinstance(frame, LLMContextFrame):
            await self.push_frame(frame, direction)
            return
        self._stage.seen.append(str(frame.context.get_messages()))
        await self.push_frame(LLMFullResponseStartFrame())
        await self.push_frame(LLMTextFrame(self._stage.answer))
        await self.push_frame(LLMFullResponseEndFrame())


class _Voice(DiscreetTTSService, TTSService):
    """Stands in for speech synthesis: every sentence is a tone of a length the test sets."""

    def __init__(self, stage: Stage, honest: HonestSpeech, announcements: Announcements) -> None:
        super().__init__(
            sample_rate=_RATE,
            push_start_frame=True,
            push_stop_frames=True,
            stop_frame_timeout_s=0.1,
            settings=TTSSettings(model=None, voice=None, language=None),
            text_transforms=announcements.watched([honest.transform]),
        )
        self._stage = stage

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame | None, None]:
        while any(part in text and not done.is_set() for part, done in self._stage.slow.items()):
            # Slow speech synthesis delivers its audio bit by bit.
            yield TTSAudioRawFrame(b"\0\0" * (_RATE // 100), _RATE, 1, context_id=context_id)
            await asyncio.sleep(0.03)
        if any(part in text for part in self._stage.silent):
            return
        if any(part in text for part in self._stage.broken):
            raise RuntimeError(f"cannot say {text}")
        tone = np.full(int(_RATE * self._stage.sentence_seconds), 8000, dtype=np.int16).tobytes()
        yield TTSAudioRawFrame(tone, _RATE, 1, context_id=context_id)


class _Loudspeaker(BaseOutputTransport):
    """Plays in real time, like the WebRTC output, and lets the test see what was played."""

    def __init__(self, params: TransportParams) -> None:
        super().__init__(params)
        # Every data message the pipeline hands to the connection, as the PC app would get it.
        self.sent: list[dict[str, Any]] = []

    async def send_message(
        self, frame: OutputTransportMessageFrame | OutputTransportMessageUrgentFrame
    ) -> None:
        self.sent.append(frame.message)

    async def start(self, frame: StartFrame) -> None:
        await super().start(frame)
        await self.set_transport_ready(frame)

    async def write_audio_frame(self, frame: OutputAudioRawFrame) -> bool:
        await asyncio.sleep(len(frame.audio) / 2 / frame.sample_rate)
        return True


class _Transport:
    def __init__(self, microphone: FrameProcessor, output: FrameProcessor) -> None:
        self._microphone, self._output = microphone, output
        self.handlers: dict[str, Any] = {}

    def input(self) -> FrameProcessor:
        return self._microphone

    def output(self) -> FrameProcessor:
        return self._output

    def event_handler(self, name: str) -> Callable[[Any], Any]:
        def add(handler: Any) -> Any:
            self.handlers[name] = handler
            return handler

        return add


class SlowHome(SimulatedHome):
    """A simulated home whose device list can take a while to read."""

    def __init__(self) -> None:
        super().__init__()
        self.readings = 0
        self.fresh_readings = 0
        # Set while a reading waits, and what it waits for.
        self.reading = asyncio.Event()
        self.hold: asyncio.Event | None = None

    async def overview(self, source: str, *, fresh: bool = False) -> list[dict[str, str]] | None:
        self.readings += 1
        self.fresh_readings += int(fresh)
        if self.hold is not None:
            hold, self.hold = self.hold, None
            self.reading.set()
            await hold.wait()
        return await super().overview(source, fresh=fresh)


class Stage:
    """One conversation in the real pipeline."""

    def __init__(
        self, ollama: FakeOllama, *, wake: bool, body: bool = False, beside: Stage | None = None
    ) -> None:
        """``body`` is a conversation at a body, which gets face events instead of the PC app's
        data messages. ``beside`` is another conversation of the same Pebbo, in the same room."""
        self.store: Store = beside.store if beside else Store(":memory:")
        self.sara: Person = beside.sara if beside else self.store.add_person("Sara", "owner")
        self.alex: Person = beside.alex if beside else self.store.add_person("Alex", "adult")
        self.wake = wake
        self.body = body
        # The face events a body was sent.
        self.events: list[dict[str, str]] = []
        self.answer = "Mach ich!"
        # Whether Smart Turn finds the next sentence finished.
        self.finished = True
        self.sentence_seconds = 0.12
        # Speech synthesis fails for texts with one of these in them.
        self.silent: set[str] = set()
        # It raises an error that quotes the text for texts with one of these in them.
        self.broken: set[str] = set()
        # It is not done with a text with one of these in it before the event is set.
        self.slow: dict[str, asyncio.Event] = {}
        # What the conversation model was given, once for each answer.
        self.seen: list[str] = []
        # Says something private, as the reminder scheduler does. Set once a client is connected.
        self.announce: Announcer | None = None
        # How many private announcements were let go to the loudspeaker.
        self.announced = 0
        self.played: list[str] = []
        self.speaking = False
        self.floor = Floor()
        self.spoken = SpokenTextMemory()
        self.home = SlowHome()
        # What the model answers, and what a request of one kind waits for.
        self.script: dict[Kind, dict[str, Any]] = {}
        self.held: dict[Kind, threading.Event] = {}
        self.thinking: dict[Kind, asyncio.Event] = {}
        self._loop = asyncio.get_running_loop()
        self._ollama, self._url = ollama, ollama.url
        if beside is not None:
            # One model serves both, with one script.
            self.script, self.held, self.thinking = beside.script, beside.held, beside.thinking
        else:
            ollama.brain = self._think
            self.quiet()
        # What stands in for speech recognition and for the model of the voice detection. Without
        # one the test says itself when speech begins and ends. A test of the way from audio to
        # transcripts puts the real service and a detection that needs no model here.
        self.recognition: Callable[[], FrameProcessor] = _Recognition
        self.detection: Callable[..., Any] = lambda **_options: None
        self._microphone = _Passes()
        self._output = _Loudspeaker(TransportParams(audio_out_enabled=True, audio_out_sample_rate=_RATE))
        self._transport = _Transport(self._microphone, self._output)

    # The model -------------------------------------------------------------

    def _think(self, kind: Kind, _body: dict[str, Any]) -> dict[str, Any]:
        reply = self.script[kind]
        if kind in self.held:
            held = self.held.pop(kind)
            self._loop.call_soon_threadsafe(self.thinking[kind].set)
            assert held.wait(10)
        return reply

    def quiet(self) -> None:
        """The person's next sentence asks for nothing."""
        self.does()

    def does(self, *calls: Call, consent: str = "zustimmung", routine: dict[str, Any] | None = None) -> None:
        """What the model makes of the next sentence."""
        self.script["decide"] = tool_calls(*(calls or (("nothing", {}),)))
        self.script["consent"] = verdict(consent)
        self.script["structure"] = tool_calls(("teach_routine", routine or {}))

    def hold(self, kind: Kind) -> threading.Event:
        """The model takes until the event is set for the next request of this kind."""
        self.thinking[kind] = asyncio.Event()
        self.held[kind] = threading.Event()
        return self.held[kind]

    async def while_thinking(self, kind: Kind) -> None:
        await asyncio.wait_for(self.thinking[kind].wait(), 10)

    # The person ------------------------------------------------------------

    async def _hears(self, frame: Frame) -> None:
        await self._microphone.queue_frame(frame)

    async def records(self, *sounds: np.ndarray) -> None:
        """The microphone records these sounds one after the other, at the speed they are made."""
        samples, piece = np.concatenate(sounds), _RATE // 50
        began = time.monotonic()
        for at in range(0, len(samples), piece):
            await self._hears(InputAudioRawFrame(samples[at : at + piece].tobytes(), _RATE, 1))
            await asyncio.sleep(max(0.0, began + (at + piece) / _RATE - time.monotonic()))

    async def start_speaking(self) -> None:
        await self._hears(VADUserStartedSpeakingFrame())
        # On a busy machine the frame can take longer to arrive than a fixed wait.
        await self.until(lambda: self.floor._speaking)
        await self.settle()

    async def stop_speaking(self, who: int, seconds: float = 2.0) -> None:
        samples = np.full(int(SAMPLE_RATE * seconds), who * 3277, dtype=np.int16)
        await self._hears(InputAudioRawFrame(samples.tobytes(), SAMPLE_RATE, 1))
        await self.settle()
        await self._hears(VADUserStoppedSpeakingFrame())
        await self.until(lambda: not self.floor._speaking)
        await self.settle()

    async def transcript(self, text: str, *, last: bool = True) -> None:
        """What speech recognition made of the speech. Not ``last`` if there is more speech by now."""
        await self._hears(HeardFrame(text, "", "now", finalized=last))
        await self.settle()

    async def say(self, who: int, text: str, seconds: float = 2.0) -> None:
        await self.start_speaking()
        await self.stop_speaking(who, seconds)
        await self.transcript(text)

    def remind(self, text: str, allowed: Callable[[], bool] = lambda: True) -> asyncio.Future[Said]:
        """A private reminder is due. The result is what became of it."""
        assert self.announce is not None
        return asyncio.ensure_future(self.announce(text, allowed))

    async def begin(self) -> None:
        """Sara wakes Pebbo and it answers, so the conversation is under way."""
        self.answer = "Hallo Sara!"
        await self.say(self.sara.id, "Hey Pebbo, wie geht es dir heute?")
        await self.until(lambda: "Hallo Sara!" in self.played)
        await self.silence()
        self.answer = "Mach ich!"
        self.played.clear()

    # What happens ----------------------------------------------------------

    async def settle(self) -> None:
        """Let the frames sent so far pass through the pipeline."""
        await asyncio.sleep(0.03)

    async def until(self, done: Callable[[], bool], seconds: float = 8.0) -> None:
        deadline = time.monotonic() + seconds
        while not done():
            assert time.monotonic() < deadline, f"did not happen, played: {self.played}"
            await asyncio.sleep(0.01)

    async def silence(self, looks: int = 20) -> None:
        """Wait until Pebbo neither thinks, acts nor speaks, and stays like that for a while.

        Counts looks instead of seconds: a busy machine can hold up the whole pipeline meanwhile.
        """
        quiet, deadline = 0, time.monotonic() + 15
        while quiet < looks:
            quiet = 0 if self.speaking or self.floor.owes() else quiet + 1
            assert time.monotonic() < deadline, "Pebbo never came to rest"
            await asyncio.sleep(0.015)

    async def faded(self) -> None:
        """Wait until speech that begins can no longer be the echo of a private announcement."""
        await self.until(lambda: not self.spoken.private)

    def lit(self) -> int:
        """How often the kitchen light was really switched on."""
        return self.home.switched.count(("Küchenlicht", "on"))

    def turns(self) -> list[str]:
        """The person's turns as the action agent got them, oldest first."""
        asked = [body["messages"][-1]["content"] for body in self._ollama.asked("decide")]
        return [str(text).rsplit("\n", 1)[-1] for text in asked]

    @property
    def sent(self) -> list[dict[str, Any]]:
        """The data messages the connected client was sent, in order."""
        return self._output.sent

    def requests(self) -> list[dict[str, Any]]:
        """Everything a model was asked."""
        return [body for kind in self.script for body in self._ollama.asked(kind)]

    def hush(self) -> None:
        """Someone begins to speak at another Pebbo."""
        heard = delivery_for(self.store).whereabouts
        heard.voice_unclear(heard.voice_started(object()))

    def memory_seconds(self, seconds: float) -> None:
        """How long Pebbo remembers what it said, to recognise its echo."""
        self.spoken._window = seconds

    def routines(self) -> list[str]:
        return [routine.status for routine in routine_book(self.store).routines()]

    # The pipeline ----------------------------------------------------------

    @contextlib.asynccontextmanager
    async def running(self, monkeypatch: pytest.MonkeyPatch, *, awake: bool = True) -> AsyncIterator[Stage]:
        """Run the conversation. Not ``awake``: nobody has woken Pebbo yet."""
        monkeypatch.setattr(pipeline, "SileroVADAnalyzer", self.detection)
        monkeypatch.setattr(pipeline, "LocalSmartTurnAnalyzerV3", lambda **_options: _SmartTurn(self))
        monkeypatch.setattr(pipeline, "Floor", lambda: self.floor)
        monkeypatch.setattr(pipeline, "SpokenTextMemory", lambda: self.spoken)
        monkeypatch.setattr(assistant, "_CONFIRMATION_PAUSE_SECONDS", 0.05)
        heard = assistant.HeardConfirmation

        class Heard(heard):  # type: ignore[valid-type,misc]
            """The real one, which also notes what passes the output."""

            async def push_frame(
                inner,
                frame: Frame,
                direction: FrameDirection = FrameDirection.DOWNSTREAM,
            ) -> None:
                self._note(frame, direction)
                await super().push_frame(frame, direction)

        monkeypatch.setattr(pipeline, "HeardConfirmation", Heard)
        config = replace(
            VoiceConfig(), require_wake_phrase=self.wake, conversation_timeout=60.0, tts_pitch=1.0
        )
        registry = builtin_tools(llm_structurer(lambda: (self._url, "test")))
        self.home.register(registry)
        registry.guard = Approvals(self.store, registry, self.home)

        async def nothing_due() -> None:
            return None

        def connect(_speak: object, _source: object, announce: Announcer) -> None:
            self.announce = announce

        services = SimpleNamespace(
            config=config,
            store=self.store,
            registry=registry,
            recognizer=Voices(),
            scheduler=SimpleNamespace(
                connect=connect, disconnect=lambda _speak: None, deliver_due=nothing_due
            ),
            device=lambda: ComputeDevice(0, "Test", self._url, "test", 0),
            stt=self.recognition,
            llm=lambda _device: _Answers(self),
            tts=lambda honest, announcements: _Voice(self, honest, announcements),
        )
        ready = asyncio.Event()

        async def on_event(data: dict[str, str]) -> None:
            self.events.append(data)

        async def converse() -> None:
            ready.set()
            await pipeline.run_conversation(
                cast(Any, self._transport), cast(Any, services), on_event if self.body else None
            )

        task = asyncio.create_task(converse())
        await ready.wait()
        await asyncio.sleep(0.3)
        await self._transport.handlers["on_client_connected"](None, None)
        try:
            if awake:
                await self.begin()
            yield self
        finally:
            for held in self.held.values():
                held.set()
            await self._transport.handlers["on_client_disconnected"](None, None)
            await asyncio.wait({task}, timeout=10)
            assert task.done()

    def _note(self, frame: Frame, direction: FrameDirection) -> None:
        if direction != FrameDirection.DOWNSTREAM:
            return
        if isinstance(frame, AnnouncementStartFrame):
            self.announced += 1
        elif isinstance(frame, TTSTextFrame):
            self.played.append(frame.text)
        elif isinstance(frame, (BotStartedSpeakingFrame, BotStoppedSpeakingFrame)):
            self.speaking = isinstance(frame, BotStartedSpeakingFrame)
