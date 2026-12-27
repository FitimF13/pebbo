"""The voice conversation pipeline for one connected client."""

from __future__ import annotations

import sqlite3
from collections.abc import Awaitable, Callable
from typing import Any

# isort: off
import pebbo.voice.quiet_onnx  # noqa: F401 - first, see there
# isort: on

from loguru import logger
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import Frame, OutputAudioRawFrame, TTSTextFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.processors.frameworks.rtvi.frames import RTVIServerMessageFrame
from pipecat.services.pocket_tts.tts import PocketTTSService
from pipecat.transcriptions.language import Language
from pipecat.transports.base_transport import BaseTransport, TransportParams
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.transport import SmallWebRTCOutputTransport, SmallWebRTCTransport
from pipecat.turns.user_turn_strategies import StrategyMode, UserTurnStrategies, UserTurnStrategiesParams
from pipecat.workers.runner import WorkerRunner

from pebbo.config import VoiceConfig
from pebbo.delivery import Allowed, Said, delivery_for
from pebbo.delivery.book import SpeechPermit
from pebbo.models_router import ComputeDevice, ModelRouter
from pebbo.people.speaker import SpeakerRecognizer
from pebbo.providers.service import providers_for
from pebbo.providers.voice import OutsideFirst
from pebbo.reminders import ReminderScheduler
from pebbo.store import Person, Store
from pebbo.timers import LocalTimers
from pebbo.tools import builtin_tools
from pebbo.tools.registry import ToolRegistry
from pebbo.voice.announce import (
    Announcements,
    DiscreetTTSService,
    GuardedOutput,
    TextTransform,
    private_speech_path,
)
from pebbo.voice.assistant import (
    TRANSCRIPT_LEVEL,
    ActionGate,
    HeardConfirmation,
    PersonalContext,
    SpokenAnswer,
)
from pebbo.voice.backchannel import (
    BackchannelAwareTurnStartStrategy,
    Overheard,
    SpokenTextMemory,
    words,
)
from pebbo.voice.brevity import ShortAnswerFilter
from pebbo.voice.captions import ClientMessages, HeardCaptions, SaidCaptions
from pebbo.voice.elsewhere import private_speech_for
from pebbo.voice.emotion import EmotionTagProcessor
from pebbo.voice.first_words import FirstClauseAggregator
from pebbo.voice.floor import Floor
from pebbo.voice.honesty import HonestSpeech
from pebbo.voice.local_llm import LocalOllamaLLMService
from pebbo.voice.models import SharedWhisperSTTService, speech_model
from pebbo.voice.pitch import PitchShifter
from pebbo.voice.session import ConversationState
from pebbo.voice.speaker_tap import SpeakerTap
from pebbo.voice.speech_order import check_order
from pebbo.voice.speech_text import StageNoteFilter, speech_transform
from pebbo.voice.summary import keep_summary
from pebbo.voice.timer_stop import TimerStop
from pebbo.voice.turn_end import TranscriptTurnStopStrategy
from pebbo.voice.wake import RECOGNITION_HOTWORDS, PebboWakeStrategy


class SpokenTextRecorder(FrameProcessor):
    """Remembers the words Pebbo speaks, so its own echo is not taken for the user.

    It also keeps the current answer, so an answer the person interrupts stays in the
    conversation (see :class:`SpokenAnswer`).
    """

    def __init__(self, memory: SpokenTextMemory, answer: SpokenAnswer | None = None) -> None:
        super().__init__()
        self._memory = memory
        self._answer = answer

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, TTSTextFrame):
            self._memory.add(frame.text)
            if self._answer is not None and frame.append_to_context:
                self._answer.add(frame.text)
            logger.log(TRANSCRIPT_LEVEL, "Pebbo said: {}", frame.text)
        await self.push_frame(frame, direction)


class SpeechService(DiscreetTTSService, PocketTTSService):
    """Pocket TTS, whose errors do not repeat what it was asked to say."""


class VoiceServices:
    """Models that are loaded once and shared by all sessions."""

    def __init__(
        self,
        config: VoiceConfig,
        store: Store,
        scheduler: ReminderScheduler,
        recognizer: SpeakerRecognizer | None = None,
        registry: ToolRegistry | None = None,
        router: ModelRouter | None = None,
    ) -> None:
        self.config = config
        self.router = router
        if registry is None:
            from pebbo.routines.structure import llm_structurer

            registry = builtin_tools(llm_structurer(lambda: (self.device().base_url, self.device().model)))
        self.registry = registry
        self.speech = speech_model(
            config.whisper_model, config.whisper_device, config.whisper_compute_type, config.whisper_cpu_model
        )
        self.language = Language(config.language)
        self.store = store
        # What the core says on its own, without a conversation, is in the same language.
        store.language = config.language
        self.scheduler = scheduler
        self.recognizer = recognizer

    def stt(self) -> SharedWhisperSTTService:
        name, device, compute_type = self.speech
        stt = SharedWhisperSTTService(
            device=device,
            compute_type=compute_type,
            settings=SharedWhisperSTTService.Settings(
                model=name,
                language=self.language,
                hotwords=RECOGNITION_HOTWORDS,
            ),
        )
        stt.keep_gpu_awake = self.config.keep_gpu_awake and device != "cpu"
        return stt

    def tts(self, honest: HonestSpeech, announcements: Announcements | None = None) -> SpeechService:
        """Speech synthesis for one conversation.

        ``announcements`` watches the text on its way to the voice, so that a private one
        stays out of the logs in every form it takes.
        """
        transforms: list[TextTransform] = [honest.transform, speech_transform]
        tts = SpeechService(
            settings=SpeechService.Settings(voice=self.config.tts_voice, language=self.language),
            text_transforms=(
                announcements.watched(transforms)
                if announcements is not None
                else [("*", transform) for transform in transforms]
            ),
        )
        if self.config.speak_first_clause:
            # Pipecat has no parameter for the aggregator that cuts the answer into sentences.
            tts._text_aggregator = FirstClauseAggregator(language=tts.text_aggregation_language)
        return tts

    def device(self) -> ComputeDevice:
        """The compute device for a new conversation."""
        if self.router is not None:
            return self.router.current()
        return ComputeDevice(0, "Dieser Rechner", self.config.llm_base_url, self.config.llm_model, 0)

    def llm(self, device: ComputeDevice, outside: OutsideFirst | None = None) -> LocalOllamaLLMService:
        return LocalOllamaLLMService(
            base_url=device.base_url,
            outside=outside,
            settings=LocalOllamaLLMService.Settings(
                model=device.model,
                max_completion_tokens=160,
            ),
        )


class PCOutput(GuardedOutput, SmallWebRTCOutputTransport):
    async def write_block(self, frame: OutputAudioRawFrame, permit: SpeechPermit | None) -> bool:
        if permit is None:
            return await super().write_block(frame, permit)
        # The WebRTC track takes 10 ms at a time. Wait for each piece to be consumed.
        # The library's ordinary write ignores the False it returns when the track stops.
        size = frame.sample_rate // 100 * 2 * frame.num_channels
        for start in range(0, len(frame.audio), size):
            track = self._client._audio_output_track
            if not self._client._can_send() or track is None or not permit.hand_over():
                return False
            if not await track.add_audio_bytes(frame.audio[start : start + size]):
                return False
        return True


class PCTransport(SmallWebRTCTransport):
    def output(self) -> SmallWebRTCOutputTransport:
        if self._output is None:
            self._output = PCOutput(self._client, self._params, name=self._output_name)
        return self._output


def webrtc_transport(connection: SmallWebRTCConnection) -> SmallWebRTCTransport:
    return PCTransport(
        webrtc_connection=connection,
        params=TransportParams(audio_in_enabled=True, audio_out_enabled=True),
    )


Events = Callable[[dict[str, str]], Awaitable[None]]
WakeHandler = Callable[[], Awaitable[None]]
AbortHandler = Callable[[], None]


async def run_conversation(
    transport: BaseTransport,
    services: VoiceServices,
    events: Events | None = None,
    on_wake_handler: Callable[[WakeHandler], None] | None = None,
    on_abort_handler: Callable[[AbortHandler], None] | None = None,
    allowed: Callable[[], bool] | None = None,
    heard_out: Callable[[], bool] | None = None,
    pairing: str = "",
) -> None:
    """Run one conversation until the client disconnects.

    Args:
        transport: The PC app's WebRTC connection or a body's WebSocket.
        services: The shared models and the database.
        events: Where face events go. By default they go to the PC app as RTVI messages,
            together with the captions of what Pebbo took up and said (decision 123).
        on_wake_handler: Receives a function that wakes Pebbo, for clients with their own
            wake word.
        on_abort_handler: Receives a function to call when the client stopped playing on
            its own, so that nothing it was saying on its own counts as played.
        allowed: Whether the client may still have something done, asked up to the moment a tool
            runs. Without it, as for the PC app, the end of the conversation is all that counts.
        heard_out: Whether a sentence that was finished while ``allowed`` said yes still shows who
            spoke, asked once its voice was compared. By default ``allowed`` decides that, too.
        pairing: The hash of the client's token. An approval asked for here ends with it, and
            nothing is kept of a conversation that was still running when it ended.
    """
    config = services.config
    device = services.device()
    if device.id != 0:
        logger.info("Thinking on {}", device.name)
    spoken = SpokenTextMemory()
    answer = SpokenAnswer()
    honest = HonestSpeech()
    floor = Floor()
    announcements = Announcements()
    gate = ActionGate(floor, announcements)
    state = ConversationState(
        services.store, services.recognizer, allowed=allowed, heard_out=heard_out or allowed
    )
    # Another body or the PC app in the same room hears what this one says to one person. Its
    # echo in a microphone is Pebbo's own voice, like that of any answer, and must not become
    # part of a conversation, here or wherever else it is heard.
    overheard = private_speech_for(services.store)
    announcements.on_begin = lambda text: overheard.began(spoken, text)
    announcements.on_over = lambda: overheard.over(spoken)
    worker: PipelineWorker | None = None

    async def send(data: dict[str, str]) -> None:
        if events is not None:
            await events(data)
        elif worker is not None:
            await worker.queue_frames([RTVIServerMessageFrame(data=data)])

    async def caption(data: dict[str, str]) -> None:
        # Words are shown by the PC app only. A body gets its face and audio.
        if events is None:
            await send(data)

    async def on_emotion(emotion: str) -> None:
        await send({"type": "emotion", "emotion": emotion})

    async def speak(text: str) -> bool:
        """Tell everyone something Pebbo starts on its own, for example for a routine. Whether it was
        heard to its end."""
        running = worker
        if running is None:
            return False

        async def queue(frame: Frame) -> None:
            await send({"type": "emotion", "emotion": "curious"})
            await running.queue_frames([frame])

        return await announcements.tell(text, queue)

    async def announce(text: str, allowed: Allowed) -> Said:
        """Say something private, such as a due reminder, and report whether it was played.

        ``allowed`` is asked before speech synthesis and again right at the audio output.
        """
        running = worker
        if running is None:
            return "withheld"

        async def queue(frame: Frame) -> None:
            await running.queue_frames([frame])

        return await announcements.say(text, allowed, queue)

    # Short timers of this PC app or body. Their end is said here and nowhere else, after whoever
    # is speaking, and they are gone when the client disconnects (decision 146).
    state.language = config.language
    timers = state.timers = LocalTimers(
        announce,
        language=config.language,
        hear_out=floor.understood,
        stopping=lambda: services.registry.stopping,
    )

    async def on_private_played(_text: str) -> None:
        state.routines.spoke_of_something_else(asked=gate.played)
        await send({"type": "emotion", "emotion": "curious"})

    def summarise(person: Person, messages: list[dict[str, Any]]) -> None:
        """Keep a short summary of a conversation for the person it belongs to."""
        if pairing and not services.store.is_paired_by_hash(pairing):
            logger.info("No conversation summary: the body was removed")
            return
        keep_summary(services.store, person, messages)

    def end_conversation() -> None:
        """Summarise the finished conversation and start the next one fresh."""
        try:
            personal.end_conversation(context)
        except sqlite3.Error as error:  # The core may be stopping.
            logger.warning("A conversation could not be kept: {}", type(error).__name__)

    def fall_asleep() -> None:
        """End the conversation, whatever goes wrong: the same task has to end the next one as well."""
        try:
            end_conversation()
        except Exception as error:  # Its message may quote what was said.
            logger.error("The end of a conversation failed: {}", type(error).__name__)

    def own_voice_in_a_stop(text: str) -> bool:
        """Whether a sentence that stopped Pebbo may be, or hold, what Pebbo itself just said."""
        return interruptions.overheard(text) is not None or spoken.recent_words().issuperset(words(text))

    # "Stopp den Timer" stops Pebbo like every stop word, and also the timer here (decision 146).
    timer_stop = TimerStop(
        timers,
        services.registry,
        services.store,
        state,
        own_voice=own_voice_in_a_stop,
        floor=floor,
        allowed=allowed,
    )
    stt = services.stt()
    interruptions = BackchannelAwareTurnStartStrategy(
        spoken=spoken,
        floor=floor,
        ends_speech=not config.require_wake_phrase,
        on_stop=timer_stop.heard,
        on_words=state.words_arrived,
        on_dropped=state.words_dropped,
    )
    start_strategies: list[object] = [interruptions]
    if config.require_wake_phrase:
        wake = PebboWakeStrategy(
            timeout=config.conversation_timeout,
            own_voice=lambda text: interruptions.overheard(text) is Overheard.ECHO,
            overheard=lambda text: interruptions.overheard(text) is not None,
            on_stop=timer_stop.heard,
            on_stop_again=timer_stop.again,
            on_dropped=state.words_dropped,
            owes=lambda: floor.owes(),
            changes_nothing=interruptions.changes_nothing,
            second_goodbye=interruptions.second_goodbye,
            on_only_work_left=state.part_early,
            on_last_words=interruptions.last_words,
            on_end=fall_asleep,
        )
        stt.asleep = lambda: wake.asleep

        @wake.event_handler("on_wake_phrase_detected")
        async def on_wake(_strategy: object, _phrase: str) -> None:
            logger.info("Wake phrase detected")
            await send({"type": "wake", "state": "awake"})

        @wake.event_handler("on_wake_phrase_timeout")
        async def on_sleep(_strategy: object) -> None:
            logger.info("Conversation ended")
            await send({"type": "wake", "state": "asleep"})

        start_strategies.insert(0, wake)

        async def wake_from_client() -> None:
            wake.wake_up()

        if on_wake_handler is not None:
            on_wake_handler(wake_from_client)

    context = LLMContext()
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            # Short pauses keep answers fast. PebboWakeStrategy joins a split "Hey Pebbo, ...".
            vad_analyzer=SileroVADAnalyzer(params=VADParams(stop_secs=0.2)),
            user_turn_strategies=UserTurnStrategies(
                start=start_strategies,  # type: ignore[arg-type]
                stop=[TranscriptTurnStopStrategy(turn_analyzer=LocalSmartTurnAnalyzerV3())],
            ),
            user_turn_strategies_params=UserTurnStrategiesParams(start_mode=StrategyMode.ALL),
        ),
    )
    check_order(user_aggregator, state, interruptions.expect)

    personal = PersonalContext(
        state,
        device.base_url,
        device.model,
        config.decision_model if device.id == 0 else "",
        registry=services.registry,
        speech=honest,
        gate=gate,
        on_history_dropped=summarise,
        answer=answer,
        floor=floor,
        allowed=allowed,
        pairing=pairing,
        leaving=lambda: config.require_wake_phrase and wake.leaving,
    )
    pipeline = Pipeline(
        [
            transport.input(),
            SpeakerTap(state),
            stt,
            user_aggregator,
            personal,
            HeardCaptions(caption),
            services.llm(
                device, OutsideFirst(providers_for(services.store), state, lambda: personal.question)
            ),
            gate,
            EmotionTagProcessor(on_emotion),
            StageNoteFilter(),
            ShortAnswerFilter(honest.filter),
            *private_speech_path(
                announcements,
                [services.tts(honest, announcements), PitchShifter(config.tts_pitch)],
                [
                    SpokenTextRecorder(spoken, answer),
                    transport.output(),
                    SaidCaptions(caption),
                    HeardConfirmation(gate),
                ],
                on_say=honest.allow,
                on_play=on_private_played,
            ),
            assistant_aggregator,
        ]
    )
    # The speech library's own reports to the client pass ClientMessages, which lets no text through.
    worker = PipelineWorker(
        pipeline, params=PipelineParams(enable_metrics=True), rtvi_processor=ClientMessages()
    )
    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    # Speech at any Pebbo stops what this one is saying to one person only.
    unsubscribe = delivery_for(services.store).whereabouts.subscribe(announcements.hush)
    leave = overheard.join(spoken)
    if on_abort_handler is not None:
        on_abort_handler(lambda: announcements.hush(public=True))

    finished = False

    @transport.event_handler("on_client_connected")
    async def on_connected(_transport: object, _client: object) -> None:
        logger.info("Client connected")
        await send({"type": "wake", "state": "asleep" if config.require_wake_phrase else "awake"})
        if finished:  # The client left in the meantime. Nobody would take it off the list again.
            return
        services.scheduler.connect(speak, state.voice_source, announce)
        timers.watch()
        await services.scheduler.deliver_due()

    @transport.event_handler("on_client_disconnected")
    async def on_disconnected(_transport: object, _client: object) -> None:
        logger.info("Client disconnected")
        try:
            finish()
        finally:
            # Also when that fails: nobody is there any more to end the conversation later.
            await runner.cancel()

    def finish() -> None:
        """Let go of everything the conversation holds. Only the first call does something."""
        nonlocal finished
        if finished:
            return
        finished = True
        # What is still being said to one person counts as lost, so it goes to their phone.
        services.scheduler.disconnect(speak)
        announcements.close()
        unsubscribe()
        end_conversation()

    try:
        await runner.run()
    finally:
        try:
            # Also when the conversation ended before its client was seen to disconnect.
            finish()
        finally:
            try:
                # Whatever failed before: the other conversations must not go on taking what they
                # hear for the echo of an announcement that ended with this one.
                leave()
            finally:
                # However the conversation ended: its timers end with it and are never said later.
                await timers.close()
                await timer_stop.close()
