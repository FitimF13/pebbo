"""Pebbo's real voice pipeline with stand-ins where models, a microphone and a loudspeaker would be.

``run_conversation`` puts the pipeline together as in the running core. The tests send what the
voice detection and speech recognition would report, in any order and with any delay, and read
what was played. The model is a scripted stand-in on 127.0.0.1, the audio is synthetic.

What the person says reaches the pipeline step by step: each step waits until the one before was
handled, however busy the machine is. A test about how long someone may take stops ``Stage.clock``,
so that only the test itself lets time pass.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import threading
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Coroutine
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any, cast

import numpy as np
import pytest
from fake_ollama import Call, FakeOllama, Kind, tool_calls, verdict
from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    ControlFrame,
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
    TTSSpeakFrame,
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
from pipecat.turns import user_turn_controller
from pipecat.turns.user_start import wake_phrase_user_turn_start_strategy
from pipecat.turns.user_stop import turn_analyzer_user_turn_stop_strategy
from routine_probe import TURN_ON, SimulatedHome
from test_turn_speakers import Voices

from pebbo.approvals.service import Approvals
from pebbo.config import VoiceConfig
from pebbo.delivery import Said, delivery_for
from pebbo.languages import DEFAULT
from pebbo.models_router import ComputeDevice
from pebbo.people.speaker import SAMPLE_RATE, SpeakerRecognizer
from pebbo.providers.service import AT_HOME, Outside
from pebbo.routines import talk
from pebbo.routines.storage import routine_book
from pebbo.routines.structure import llm_structurer
from pebbo.store import Person, Role, Store
from pebbo.tools import builtin_tools
from pebbo.voice import announce, assistant, backchannel, elsewhere, floor, pipeline, timer_stop, turn_end
from pebbo.voice import wake as wake_module
from pebbo.voice.announce import Announcements, AnnouncementStartFrame, DiscreetTTSService
from pebbo.voice.backchannel import SpokenTextMemory
from pebbo.voice.floor import Floor
from pebbo.voice.honesty import HonestSpeech
from pebbo.voice.models import HeardFrame
from pebbo.voice.session import ConversationState
from pebbo.voice.speaker_tap import SpeakerTap
from pebbo.voice.speech_order import _SPEECH
from pebbo.voice.turn_end import TranscriptTurnStopStrategy

Announcer = Callable[[str, Callable[[], bool]], Awaitable[Said]]
LIGHT: Call = (TURN_ON, {"name": "Küchenlicht"})
_RATE = 16_000
_SENTENCE_ENDS = 0.1  # Seconds without audio, after which the voice has finished a sentence.


class Clock:
    """The time by which the pipeline decides that a turn is over. It runs until a test stops it."""

    def __init__(self) -> None:
        self._stopped: float | None = None
        self._changed = asyncio.Event()
        # The limits that were set on the stopped clock, with the time at which they run out.
        self._limits: list[tuple[float, asyncio.Timeout]] = []

    def now(self) -> float:
        return time.monotonic() if self._stopped is None else self._stopped

    # Voice detection stamps its frames with the wall clock. Here both are the same clock.
    monotonic = time = now

    def stop(self) -> None:
        self._stopped = self.now()

    async def advance(self, seconds: float) -> None:
        """Let time pass on the stopped clock. Everything that was due by then happens."""
        assert self._stopped is not None, "only a stopped clock can be advanced"
        self._stopped += seconds
        self._changed.set()
        self._changed = asyncio.Event()
        for due, limit in self._limits:
            # A limit that was lifted meanwhile does not run out, and one that is over cannot.
            if due <= self._stopped and limit.when() is not None:
                with contextlib.suppress(RuntimeError):
                    limit.reschedule(asyncio.get_running_loop().time())
        self._limits = [each for each in self._limits if each[0] > self._stopped]
        await asyncio.sleep(0.03)

    def timeout(self, seconds: float) -> asyncio.Timeout:
        if self._stopped is None:
            return asyncio.timeout(seconds)
        limit = asyncio.timeout(1e6)
        self._limits.append((self._stopped + seconds, limit))
        return limit

    async def sleep(self, seconds: float) -> None:
        due = self.now() + seconds
        while (left := due - self.now()) > 0:
            changed = self._changed.wait()
            if self._stopped is not None:
                await changed
            else:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(changed, left)

    async def wait_for(self, awaitable: Awaitable[Any], timeout: float) -> Any:
        waiting, late = asyncio.ensure_future(awaitable), asyncio.ensure_future(self.sleep(timeout))
        try:
            await asyncio.wait({waiting, late}, return_when=asyncio.FIRST_COMPLETED)
            if waiting.done():
                return waiting.result()
            raise TimeoutError
        finally:
            waiting.cancel()
            late.cancel()

    def rules(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Put this clock where the pipeline measures and waits for the end of a turn, where it
        waits whether a stop word for a timer goes on, where a goodbye or a long silence ends the
        conversation, and where a public announcement waits for its beginning."""

        class Waits:
            sleep, wait_for, timeout = self.sleep, self.wait_for, self.timeout

            def __getattr__(self, name: str) -> Any:
                return getattr(asyncio, name)

        # Also how long speech can be the echo of a private announcement, in every conversation.
        measuring = (
            turn_end,
            turn_analyzer_user_turn_stop_strategy,
            floor,
            backchannel,
            elsewhere,
            wake_module,
        )
        for module in measuring:
            monkeypatch.setattr(module, "time", self)
        # Pebbo's own safety window at the end of a turn waits in ``turn_end``.
        waiting = (
            turn_end,
            turn_analyzer_user_turn_stop_strategy,
            user_turn_controller,
            timer_stop,
            wake_phrase_user_turn_start_strategy,
            announce,
        )
        for module in waiting:
            monkeypatch.setattr(module, "asyncio", Waits())
        # How long an effect waits to learn who spoke. When a question was asked stays the wall clock's.
        monkeypatch.setattr(talk, "asyncio", Waits())
        monkeypatch.setattr(talk, "time", SimpleNamespace(monotonic=self.now, time=time.time))


@dataclass
class _Marker(ControlFrame):
    """Follows everything sent before it through the pipeline, also through an interruption."""

    interruptible: bool = field(default=False, init=False)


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
    """Stands in for the conversation model: answers every turn with the next scripted answer.

    Like the real service it first asks ``outside`` whether a provider answers instead.
    """

    def __init__(self, stage: Stage, outside: Callable[[Any], Awaitable[Outside]] | None = None) -> None:
        super().__init__()
        self._stage = stage
        self._outside = outside

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if not isinstance(frame, LLMContextFrame):
            await self.push_frame(frame, direction)
            return
        await self.push_frame(LLMFullResponseStartFrame())
        asked = await self._outside(frame.context) if self._outside is not None else AT_HOME
        if not asked.answer:
            self._stage.seen.append(str(frame.context.get_messages()))
        await self.push_frame(LLMTextFrame(asked.answer or self._stage.answer))
        if asked.note:
            await self.push_frame(LLMTextFrame(f" {asked.note}"))
        await self.push_frame(LLMFullResponseEndFrame())


class _Voice(DiscreetTTSService, TTSService):
    """Stands in for speech synthesis: every sentence is a tone of a length the test sets."""

    def __init__(self, stage: Stage, honest: HonestSpeech, announcements: Announcements) -> None:
        super().__init__(
            sample_rate=_RATE,
            push_start_frame=True,
            push_stop_frames=True,
            stop_frame_timeout_s=_SENTENCE_ENDS,
            settings=TTSSettings(model=None, voice=None, language=None),
            text_transforms=announcements.watched([honest.transform]),
        )
        self._stage = stage

    async def queue_frame(
        self, frame: Frame, direction: FrameDirection = FrameDirection.DOWNSTREAM, callback: Any = None
    ) -> None:
        await super().queue_frame(frame, direction, callback)
        if isinstance(frame, TTSSpeakFrame):
            self._stage.queued.update(part for part in self._stage.slow if part in frame.text)

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame | None, None]:
        self._stage.started.update(part for part in self._stage.slow if part in text)
        # On a busy machine a pause between two bits can last longer than the one that ends a sentence.
        self._stop_frame_timeout_s = 5.0
        while any(part in text and not done.is_set() for part, done in self._stage.slow.items()):
            # Slow speech synthesis delivers its audio bit by bit.
            yield TTSAudioRawFrame(b"\0\0" * (_RATE // 100), _RATE, 1, context_id=context_id)
            await asyncio.sleep(0.03)
        self._stop_frame_timeout_s = _SENTENCE_ENDS
        if any(part in text for part in self._stage.silent):
            return
        if any(part in text for part in self._stage.broken):
            raise RuntimeError(f"cannot say {text}")
        tone = np.full(int(_RATE * self._stage.sentence_seconds), 8000, dtype=np.int16).tobytes()
        yield TTSAudioRawFrame(tone, _RATE, 1, context_id=context_id)
        self._stage.finished_speech.update(part for part in self._stage.slow if part in text)


class _Loudspeaker(BaseOutputTransport):
    """Plays in real time, like the WebRTC output, and lets the test see what was played."""

    def __init__(self, params: TransportParams) -> None:
        super().__init__(params)
        # Every data message the pipeline hands to the connection, as the PC app would get it.
        self.sent: list[dict[str, Any]] = []
        self.sent_at: list[float] = []

    async def send_message(
        self, frame: OutputTransportMessageFrame | OutputTransportMessageUrgentFrame
    ) -> None:
        self.sent_at.append(time.perf_counter())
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
        self,
        ollama: FakeOllama,
        *,
        wake: bool,
        body: bool = False,
        beside: Stage | None = None,
        language: str = DEFAULT,
    ) -> None:
        """``language`` is what the core hears and speaks. ``body`` is a conversation at a body, which
        gets face events instead of the PC app's data messages. ``beside`` is another conversation of
        the same Pebbo, in the same room."""
        self.store: Store = beside.store if beside else Store(":memory:")
        self.sara: Person = beside.sara if beside else self._enrol("Sara", "owner")
        self.alex: Person = beside.alex if beside else self._enrol("Alex", "adult")
        self.wake = wake
        self.body = body
        self.language: str = beside.language if beside else language
        self.store.language = self.language
        # The face events a body was sent.
        self.events: list[dict[str, str]] = []
        # The right to act that a body's session hands down. The PC app has none. Set it before running.
        self.allowed: Callable[[], bool] | None = None
        self.answer = self.will_do = "Will do!" if self.language == "en" else "Mach ich!"
        # Whether Smart Turn finds the next sentence finished.
        self.finished = True
        self.sentence_seconds = 0.12
        # Speech synthesis fails for texts with one of these in them.
        self.silent: set[str] = set()
        # It raises an error that quotes the text for texts with one of these in them.
        self.broken: set[str] = set()
        # It is not done with a text with one of these in it before the event is set.
        self.slow: dict[str, asyncio.Event] = {}
        self.queued: set[str] = set()
        # The running conversation, as the core started it.
        self.conversing: asyncio.Task[None] | None = None
        self.started: set[str] = set()
        self.finished_speech: set[str] = set()
        # What the conversation model was given, once for each answer.
        self.seen: list[str] = []
        # Says something private, as the reminder scheduler does. Set once a client is connected.
        self.announce: Announcer | None = None
        # Says something to everyone, as a routine does.
        self.speak: Callable[[str], Coroutine[Any, Any, bool]] | None = None
        # The client stopped playing on its own, for example because its wake word fired.
        self.abort: Callable[[], None] = lambda: None
        # How many private announcements were let go to the loudspeaker.
        self.announced = 0
        self.played: list[str] = []
        # Whether Pebbo speaks. The loudspeaker knows it first and the speaker tap, at the other end
        # of the pipeline, last. This changes only once both do, so nothing in between is behind.
        self.speaking = False
        # The same as the loudspeaker sees it.
        self.playing = False
        self._tap_speaking = False
        # The tap learns that Pebbo speaks only after the next person has begun to speak.
        self.late_start = False
        # The time used by the pipeline is shared by every conversation of this instance.
        self.clock: Clock = beside.clock if beside else Clock()
        self.floor = Floor()
        self.spoken = SpokenTextMemory()
        # The frames of the person that the pipeline has handled, up to the end of the turn.
        self._handled: set[int] = set()
        # The markers that are on their way to the end of the pipeline.
        self._markers: dict[int, asyncio.Event] = {}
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

    def _enrol(self, name: str, role: Role) -> Person:
        return Voices.enrol(self.store, self.store.add_person(name, role))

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
        """Send a frame and wait until it was handled.

        Voice detection overtakes a transcript that is still on its way, so on a busy machine
        a fixed wait would let them arrive in another order than the test sent them.
        """
        await self._microphone.queue_frame(frame)
        await self.until(lambda: frame.id in self._handled)
        await self.settle()

    async def records(self, *sounds: np.ndarray) -> None:
        """The microphone records these sounds one after the other, at the speed they are made.

        Nothing is waited for, as with a real microphone: where speech begins and ends is for the
        voice detection to find, and how long that takes is part of what such a test shows.
        """
        samples, piece = np.concatenate(sounds), _RATE // 50
        began = time.monotonic()
        for at in range(0, len(samples), piece):
            frame = InputAudioRawFrame(samples[at : at + piece].tobytes(), _RATE, 1)
            await self._microphone.queue_frame(frame)
            await asyncio.sleep(max(0.0, began + (at + piece) / _RATE - time.monotonic()))

    async def start_speaking(self) -> int:
        """Someone begins to speak. Returns the number by which a transcript names this speech."""
        started = VADUserStartedSpeakingFrame(timestamp=self.clock.now())
        await self._hears(started)
        return started.id

    async def stop_speaking(self, who: int, seconds: float = 2.0) -> None:
        samples = np.full(int(SAMPLE_RATE * seconds), who * 3277, dtype=np.int16)
        await self._hears(InputAudioRawFrame(samples.tobytes(), SAMPLE_RATE, 1))
        await self._hears(VADUserStoppedSpeakingFrame(timestamp=self.clock.now()))

    async def transcript(self, text: str, *, last: bool = True, of: int | None = None) -> None:
        """What speech recognition made of the speech. Not ``last`` if there is more speech by now.
        Pebbo's own also says which speech it is ``of``."""
        frame = HeardFrame(text, "", "now", finalized=last)
        if of is not None:
            frame.metadata[_SPEECH] = of
        await self._hears(frame)

    async def say(self, who: int, text: str, seconds: float = 2.0) -> None:
        await self.start_speaking()
        await self.stop_speaking(who, seconds)
        await self.transcript(text)

    async def say_with_goodbye(self, who: int, text: str, kind: Kind) -> Callable[[], None]:
        """Someone asks for something and says goodbye in the same sentence.

        Pebbo has said its own goodbye by then, and still waits for the model's answer of this
        kind. The result lets the model answer.
        """
        self.answer = goodbye = "Goodbye!" if self.language == "en" else "Tschüss!"
        thinks = self.hold(kind)
        await self.say(who, text)
        await self.while_thinking(kind)
        await self.until(lambda: goodbye in self.played and not self.speaking)
        await self.handled()
        if self.wake:  # The end of the goodbye has reached the wake strategy as well.
            await self.until(lambda: self.state._parted)
        self.answer = self.will_do
        return thinks.set

    def remind(self, text: str, allowed: Callable[[], bool] = lambda: True) -> asyncio.Future[Said]:
        """A private reminder is due. The result is what became of it."""
        assert self.announce is not None
        return asyncio.ensure_future(self.announce(text, allowed))

    async def begin(self) -> None:
        """Sara wakes Pebbo and it answers, so the conversation is under way."""
        english = self.language == "en"
        self.answer = hello = "Hello Sara!" if english else "Hallo Sara!"
        asked = "Hey Pebbo, how are you today?" if english else "Hey Pebbo, wie geht es dir heute?"
        await self.say(self.sara.id, asked)
        await self.until(lambda: hello in self.played)
        await self.silence()
        self.answer = self.will_do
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

    async def handled(self, seconds: float = 15.0) -> None:
        """Wait until the whole pipeline has handled what was sent so far, and played it."""
        marker, arrived = _Marker(), asyncio.Event()
        self._markers[marker.id] = arrived
        await self._microphone.queue_frame(marker)
        await asyncio.wait_for(arrived.wait(), seconds)

    async def silence(self, looks: int = 20) -> None:
        """Wait until Pebbo neither thinks, acts nor speaks, and stays like that for a while.

        Counts looks instead of seconds: a busy machine can hold up the whole pipeline meanwhile.
        A look counts only after everything before it was handled. Pebbo owes nothing yet while a
        voice is still being recognised, and on a busy event loop the short waits take no time.
        """
        quiet, deadline = 0, time.monotonic() + 15
        while quiet < looks:
            await self.handled(max(0.0, deadline - time.monotonic()))
            quiet = 0 if self.playing or self.speaking or self.floor.owes() else quiet + 1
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

    @property
    def sent_at(self) -> list[float]:
        """When each data message reached the transport, before the test waited for the pipeline."""
        return self._output.sent_at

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
        self.clock.rules(monkeypatch)

        def conversation(
            store: Store, recognizer: SpeakerRecognizer | None, **client: Any
        ) -> ConversationState:
            self.state = ConversationState(store, recognizer, **client)
            # No test here is about a late voice. The 0.6 s Pebbo waits may be too short on a busy computer.
            self.state.settled = functools.partial(self.state.settled, 10)  # type: ignore[method-assign]
            return self.state

        monkeypatch.setattr(pipeline, "ConversationState", conversation)

        class Ends(TranscriptTurnStopStrategy):  # type: ignore[no-untyped-call]
            """The real one, the last to see a frame. Also notes which frames were handled."""

            async def process_frame(inner, frame: Frame) -> None:
                await super().process_frame(frame)
                self._handled.add(frame.id)

        monkeypatch.setattr(pipeline, "TranscriptTurnStopStrategy", Ends)
        late: list[tuple[Frame, FrameDirection]] = []

        class Tap(SpeakerTap):
            """The real one, which also notes when it learns that Pebbo speaks."""

            async def process_frame(inner, frame: Frame, direction: FrameDirection) -> None:
                if self.late_start and isinstance(frame, BotStartedSpeakingFrame):
                    self.late_start = False
                    late.append((frame, direction))
                    return
                await super().process_frame(frame, direction)
                if isinstance(frame, (BotStartedSpeakingFrame, BotStoppedSpeakingFrame)):
                    self._tap_speaking = isinstance(frame, BotStartedSpeakingFrame)
                    self._agree()
                elif late and isinstance(frame, VADUserStartedSpeakingFrame):
                    await inner.process_frame(*late.pop())

        monkeypatch.setattr(pipeline, "SpeakerTap", Tap)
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

        def answer_gate(*parts: Any) -> assistant.ActionGate:
            self.gate = assistant.ActionGate(*parts)
            return self.gate

        monkeypatch.setattr(pipeline, "ActionGate", answer_gate)
        config = replace(
            VoiceConfig(),
            language=self.language,
            require_wake_phrase=self.wake,
            conversation_timeout=60.0,
            tts_pitch=1.0,
        )
        registry = builtin_tools(llm_structurer(lambda: (self._url, "test")))
        self.home.register(registry)
        registry.guard = Approvals(self.store, registry, self.home)

        async def nothing_due() -> None:
            return None

        def aborts(stopped: Callable[[], None]) -> None:
            self.abort = stopped

        def connect(
            speak: Callable[[str], Coroutine[Any, Any, bool]], _source: object, announce: Announcer
        ) -> None:
            self.speak, self.announce = speak, announce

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
            llm=lambda _device, outside=None: _Answers(self, outside),
            tts=self._speech_synthesis,
        )
        ready = asyncio.Event()

        async def on_event(data: dict[str, str]) -> None:
            self.events.append(data)

        async def converse() -> None:
            ready.set()
            await pipeline.run_conversation(
                cast(Any, self._transport),
                cast(Any, services),
                on_event if self.body else None,
                on_abort_handler=aborts,
                allowed=self.allowed,
            )

        self.conversing = task = asyncio.create_task(converse())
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

    def _speech_synthesis(self, honest: HonestSpeech, announcements: Announcements) -> _Voice:
        self.voice = _Voice(self, honest, announcements)
        return self.voice

    def _note(self, frame: Frame, direction: FrameDirection) -> None:
        if direction != FrameDirection.DOWNSTREAM:
            return
        if isinstance(frame, _Marker):
            self._markers.pop(frame.id).set()
        elif isinstance(frame, AnnouncementStartFrame):
            self.announced += not frame.public
        elif isinstance(frame, TTSTextFrame):
            self.played.append(frame.text)
        elif isinstance(frame, (BotStartedSpeakingFrame, BotStoppedSpeakingFrame)):
            self.playing = isinstance(frame, BotStartedSpeakingFrame)
            self._agree()

    def _agree(self) -> None:
        if self.playing == self._tap_speaking:
            self.speaking = self.playing
