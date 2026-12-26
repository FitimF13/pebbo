"""Say something private in a conversation, and know whether it was played.

A due reminder is for one person. Between the moment the delivery router decides to say it
and its first word, an answer may still be playing, another reminder may be waiting and
someone else may walk in. Once it is being said, someone may start to speak. So a private
announcement takes this path, one announcement at a time per conversation. The sentences of a
short timer (``pebbo.timers``) take it as well: they are nobody's, but are said once in the same way:

1. :class:`AnnouncementGate`, right before speech synthesis, asks whether it may still be
   said and hands it to speech synthesis between two marks. It is kept out of the model's
   context.
2. :class:`AnnouncementHold`, right after speech synthesis, keeps the audio between the
   marks back and drops the text, so that no caption, transcript or context ever holds it.
   It sends a probe through the audio output, which comes back once everything before it
   was handed to the body. Only then, right at the output, it asks once more whether the
   announcement may be said, and lets the audio go.
3. :class:`PlaybackReceipt`, right after the audio output, counts the audio the output
   really handed over. The announcement counts as played only if that is all of it.

From the last question on, :meth:`Announcements.hush` stops the audio that was not handed
over yet: when someone starts to speak at any Pebbo, when the body reports that it stopped
playing, and when the router no longer waits. The stop travels from the output back to the answer
gate, against the direction of speech, so the two can pass each other on the way. What was handed to
speech synthesis before a stop is therefore never heard after it, however far the stop has come: the
hold drops all speech from the stop on until the answer gate, which has the stop by then, marks where
new speech begins (:class:`SpeechResumesFrame`).

What Pebbo tells everyone on its own, such as what a routine says, takes the same way without the checks
(:class:`PublicAnnouncements`). A stop that is not about it can remove it as well. Then the answer gate
hands it over once more, unless some of it was heard.

Speech synthesis may quote the text in what it reports when it fails.
:class:`DiscreetTTSService` takes that out before anything is logged or sent to the PC app.

What "played" means here is that the core handed the whole audio to the PC app or the body
without an interruption. Whether the loudspeaker was on, and whether the last moment of
audio the body had already received was still played after a stop, the core does not know.
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from loguru import logger
from pipecat.frames.frames import (
    CancelFrame,
    ControlFrame,
    DataFrame,
    EndFrame,
    ErrorFrame,
    Frame,
    InterruptionFrame,
    OutputAudioRawFrame,
    SystemFrame,
    TextFrame,
    TTSSpeakFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.tts_service import TTSService

from pebbo.delivery import Allowed, Said
from pebbo.logs import keep_out_of_logs

# What speech synthesis calls a text transform: the text and its type in, the text out.
TextTransform = Callable[[str, Any], Awaitable[str]]
# How much shorter than the synthesised audio the audio handed to the body may be and still
# count as all of it. The output pads and resamples, so the two never match to the sample.
PLAYED_TOLERANCE_SECONDS = 0.1
# A public announcement that was not played after this long counts as not heard, and is not said any more.
TOLD_WITHIN_SECONDS = 60.0
# All that leaves speech synthesis about an error, besides its type.
SPEECH_FAILED = "Speech synthesis failed"


@dataclass
class PrivateAnnouncementFrame(DataFrame):
    """Something private to say, on its way to the gate. The text is not shown in logs."""

    number: int
    text: str = field(repr=False)


@dataclass
class AnnouncementStartFrame(DataFrame):
    """The audio of a private announcement follows."""

    number: int


@dataclass
class AnnouncementEndFrame(DataFrame):
    """The audio of a private announcement is complete."""

    number: int


@dataclass
class AnnouncementStopFrame(InterruptionFrame):
    """Stops an announcement that is being played. Unlike any other interruption it does not mean
    that the person cut Pebbo off: a cough, or someone at another Pebbo, is enough for it."""

    # Which stop of the conversation this is, see ``Announcements.stops``.
    number: int = 0


@dataclass
class SpeechResumesFrame(ControlFrame):
    """What follows was handed to speech synthesis after the stop with this number. An interruption
    does not remove it, or Pebbo would stay silent."""

    number: int = 0
    interruptible: bool = field(default=False, init=False)


@dataclass
class PublicAnnouncementFrame(DataFrame):
    """Asks the answer gate to tell everyone something, such as what a routine says. An interruption
    does not remove it, so the gate always learns of it."""

    number: int
    text: str = field(repr=False)
    interruptible: bool = field(default=False, init=False)


@dataclass
class PublicSpeechFrame(DataFrame):
    """Goes right before and right after a public announcement through speech synthesis and the output,
    which keep the order, so that it is known when it was played."""

    number: int
    ends: bool = False


@dataclass
class AnnouncementProbeFrame(DataFrame):
    """Travels through the audio output and back, behind everything that is still to play."""

    number: int


# What a stop removes on its way to the output.
_SPEECH = (OutputAudioRawFrame, TextFrame, PublicSpeechFrame)


def _seconds(frame: OutputAudioRawFrame) -> float:
    return len(frame.audio) / (2 * max(frame.num_channels, 1) * max(frame.sample_rate, 1))


@dataclass(eq=False)
class _Announcement:
    text: str = field(repr=False)
    allowed: Allowed
    said: asyncio.Future[Said]
    # waiting: not handed to speech synthesis yet. synthesis: being synthesised. ready: its
    # audio is held back. playing: its audio was let go to the body.
    stage: Literal["waiting", "synthesis", "ready", "playing"] = "waiting"
    # Speech synthesis reported an error, so the audio may not be all of it.
    failed: bool = False
    # How much audio was let go to the body.
    seconds: float = 0.0


class Announcements:
    """The private announcements of one conversation, one at a time."""

    def __init__(self) -> None:
        self._numbers = itertools.count(1)
        self._waiting: dict[int, _Announcement] = {}
        self._turn = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        # Stops the audio output at once. Set by whoever sits at the output.
        self.cutter: Callable[[], None] | None = None
        # How often an announcement was stopped at the output. Only grows.
        self.stops = 0
        # Whether an answer gate marks where speech resumes after a stop.
        self.resumes = False
        # Told the text right when an announcement is let go to the body, before any of its
        # audio, and when it is over, whatever became of it. Always in this order.
        self.on_begin: Callable[[str], None] = lambda _text: None
        self.on_over: Callable[[], None] = lambda: None

    async def say(self, text: str, allowed: Allowed, queue: Callable[[Frame], Awaitable[None]]) -> Said:
        """Say one private announcement and report what became of it.

        The next one starts only when this one is settled, so that each is checked on its
        own right before it is heard.

        Args:
            text: What to say.
            allowed: Asked before speech synthesis and again right at the audio output.
            queue: Puts a frame into the conversation's pipeline.
        """
        async with self._turn:
            self._loop = asyncio.get_running_loop()
            number = next(self._numbers)
            said: asyncio.Future[Said] = self._loop.create_future()
            self._waiting[number] = _Announcement(text, allowed, said)
            try:
                await queue(PrivateAnnouncementFrame(number, text))
                return await said
            finally:
                # Also when the router stops waiting: nothing may be heard after that.
                self._abort(number)

    def _may(self, number: int) -> _Announcement | None:
        """The announcement, if someone still waits for it and it may be said right now."""
        announcement = self._waiting.get(number)
        if announcement is None or announcement.said.done():
            return None
        try:
            allowed = announcement.allowed()
        except Exception as error:
            logger.warning("A private announcement could not be checked: {}", type(error).__name__)
            allowed = False
        if not allowed:
            self.resolve(number, "withheld")
            return None
        return announcement

    def synthesise(self, number: int) -> bool:
        """Asked by the gate before speech synthesis. False: nothing may be said."""
        announcement = self._may(number)
        if announcement is None:
            return False
        announcement.stage = "synthesis"
        # Whatever speech synthesis writes about it into a log shows no text.
        keep_out_of_logs(announcement.text)
        return True

    def watched(self, transforms: Sequence[TextTransform]) -> list[tuple[str, TextTransform]]:
        """The text transforms of speech synthesis, with a look at the text between them.

        Speech synthesis writes the text it works on into its log, also in the form the
        transforms gave it. Every form of a private announcement is kept out of the logs.
        """
        private = False

        async def first(text: str, _text_type: object) -> str:
            nonlocal private
            private = any(
                announcement.stage == "synthesis" and announcement.text.strip() == text.strip()
                for announcement in self._waiting.values()
            )
            return text

        async def later(text: str, _text_type: object) -> str:
            if private:
                keep_out_of_logs(text)
            return text

        chain: list[tuple[str, TextTransform]] = [("*", first)]
        for transform in transforms:
            chain += [("*", transform), ("*", later)]
        return chain

    def synthesis_failed(self) -> None:
        """Speech synthesis reported an error. What it made of an announcement may be cut short."""
        for announcement in self._waiting.values():
            if announcement.stage == "synthesis":
                announcement.failed = True

    def ready(self, number: int, seconds: float) -> bool:
        """The hold has the whole audio of an announcement. False: it must be dropped."""
        announcement = self._waiting.get(number)
        if announcement is None or announcement.stage != "synthesis":
            return False
        if announcement.failed or seconds <= 0:
            # Not a word was heard, but trying again would fail the same way.
            self.resolve(number, "lost")
            return False
        announcement.stage = "ready"
        return True

    def play(self, number: int, seconds: float) -> str | None:
        """Asked by the hold right at the audio output. Returns the text if it may be heard now."""
        announcement = self._waiting.get(number)
        if announcement is None or announcement.stage != "ready":
            return None
        announcement = self._may(number)
        if announcement is None:
            return None
        announcement.stage, announcement.seconds = "playing", seconds
        self.on_begin(announcement.text)
        return announcement.text

    def played(self, number: int, seconds: float) -> None:
        """The receipt saw the end of an announcement, and how much audio the body was handed."""
        announcement = self._waiting.get(number)
        if announcement is None or announcement.stage != "playing":
            return
        whole = seconds + PLAYED_TOLERANCE_SECONDS >= announcement.seconds
        self.resolve(number, "played" if whole else "lost")

    def resolve(self, number: int, said: Said) -> None:
        announcement = self._take(number)
        if announcement is not None and not announcement.said.done():
            announcement.said.set_result(said)

    def _take(self, number: int) -> _Announcement | None:
        announcement = self._waiting.pop(number, None)
        if announcement is not None and announcement.stage == "playing":
            self.on_over()
        return announcement

    def _abort(self, number: int) -> None:
        """Nobody waits for this announcement any more. It must not be heard after this."""
        announcement = self._take(number)
        if announcement is not None and announcement.stage == "playing":
            self._cut()

    def _cut(self) -> None:
        if self.cutter is not None:
            try:
                self.cutter()
            except Exception as error:
                logger.warning("The audio output could not be stopped: {}", type(error).__name__)

    def hush(self) -> None:
        """Stop what is being played: someone began to speak, or the body stopped playing.

        Announcements that were not let go yet are asked again at the output anyway.
        """
        loop = self._loop
        if loop is None:
            return
        try:
            here = asyncio.get_running_loop() is loop
        except RuntimeError:
            here = False
        if not here:
            if not loop.is_closed():
                loop.call_soon_threadsafe(self.hush)
            return
        playing = [n for n, announcement in self._waiting.items() if announcement.stage == "playing"]
        for number in playing:
            # Some of it was heard, so it is not said again.
            self.resolve(number, "lost")
        if playing:
            self._cut()

    def interrupted(self) -> None:
        """Someone interrupted Pebbo, or the conversation was cut off: nothing more is played.

        What was not let go to the body yet was surely not heard. Everything else may have
        been heard in part.
        """
        for number, announcement in list(self._waiting.items()):
            self.resolve(number, "lost" if announcement.stage == "playing" else "withheld")

    def closing(self) -> None:
        """The conversation ends in an orderly way: what is being played is still finished."""
        for number, announcement in list(self._waiting.items()):
            if announcement.stage != "playing":
                self.resolve(number, "withheld")


@dataclass(eq=False)
class _Told:
    text: str = field(repr=False)
    heard: asyncio.Future[bool]
    # Where it is: on its way to the answer gate, waiting there, or handed to speech synthesis.
    stage: Literal["coming", "waiting", "handed"] = "coming"
    # Whether any of it was heard, and whether speech synthesis reported an error meanwhile.
    begun: bool = False
    failed: bool = False


class PublicAnnouncements:
    """What Pebbo tells everyone in one conversation on its own, and whether it was heard."""

    def __init__(self) -> None:
        self._numbers = itertools.count(1)
        self._told: dict[int, _Told] = {}
        self._turn = asyncio.Lock()
        self._closed = False

    async def say(self, text: str, queue: Callable[[Frame], Awaitable[None]]) -> bool:
        """Tell everyone something. Whether it was heard to its end: in doubt it was not.

        ``queue`` puts a frame into the conversation's pipeline.
        """
        if self._closed:
            return False
        number = next(self._numbers)
        told = self._told[number] = _Told(text, asyncio.get_running_loop().create_future())
        try:
            async with asyncio.timeout(TOLD_WITHIN_SECONDS):
                async with self._turn:  # In the order in which they were asked for.
                    await queue(PublicAnnouncementFrame(number, text))
                return await told.heard
        except TimeoutError:
            return False
        finally:
            self._told.pop(number, None)

    def arrived(self, number: int) -> None:
        """It has come to the answer gate."""
        if number in self._told:
            self._told[number].stage = "waiting"

    def next(self) -> tuple[int, str] | None:
        """The oldest one that waits at the answer gate, which hands it to speech synthesis now."""
        for number, told in self._told.items():
            if told.stage == "waiting" and not told.heard.done():
                told.stage = "handed"
                return number, told.text
        return None

    def begun(self, number: int) -> None:
        """The first sound of it was played."""
        if number in self._told:
            self._told[number].begun = True

    def played(self, number: int) -> None:
        """Its end has passed the output."""
        told = self._told.get(number)
        if told is not None:
            self._settle(told, told.begun and not told.failed)

    def stopped(self) -> None:
        """The stop of a private announcement has removed what was handed over before it.

        What nobody has heard anything of is said again. The rest may have been heard in part, so it
        stays stopped.
        """
        for told in self._handed():
            if told.begun:
                self._settle(told, False)
            else:
                told.stage, told.failed = "waiting", False

    def interrupted(self) -> None:
        """Someone interrupted Pebbo, and with it what was handed over."""
        for told in self._handed():
            self._settle(told, False)

    def synthesis_failed(self) -> None:
        for told in self._handed():
            told.failed = True

    def close(self) -> None:
        """The conversation is over. Nobody hears anything any more."""
        self._closed = True
        for told in self._told.values():
            self._settle(told, False)

    def _handed(self) -> list[_Told]:
        return [told for told in self._told.values() if told.stage == "handed"]

    def _settle(self, told: _Told, heard: bool) -> None:
        if not told.heard.done():
            told.heard.set_result(heard)


def private_speech_path(
    announcements: Announcements,
    synthesis: Sequence[FrameProcessor],
    output: Sequence[FrameProcessor],
    *,
    on_say: Callable[[str], None] | None = None,
    on_play: Callable[[str], Awaitable[None]] | None = None,
) -> list[FrameProcessor]:
    """The way from the text Pebbo says to the loudspeaker, with private announcements guarded.

    Args:
        announcements: The private announcements of the conversation.
        synthesis: Speech synthesis and whatever shapes its audio, in order.
        output: The audio output, with only processors around it that pass everything on at once.
        on_say: Told the text before it is handed to speech synthesis.
        on_play: Told the text once its audio was let go to the body.
    """
    return [
        AnnouncementGate(announcements, on_say),
        *synthesis,
        AnnouncementHold(announcements, on_play),
        *output,
        PlaybackReceipt(announcements),
    ]


class DiscreetTTSService(TTSService):
    """Speech synthesis whose errors do not repeat what it was asked to say.

    Put it before the service class. The message of an error may hold the text or a part of
    it, from a text transform or from the voice model, and it goes to the log here and to the
    PC app from the start of the pipeline. Neither can tell a private text by a part of it,
    so no error keeps its message, whatever is being said. The type of the error stays, and
    with it the log line shows where in the code it happened.
    """

    async def append_to_audio_context(self, context_id: str | None, frame: Any) -> None:
        # Errors of the voice model wait here for their turn, and are logged on the way in.
        if isinstance(frame, ErrorFrame):
            self._keep_type_only(frame)
        await super().append_to_audio_context(context_id, frame)

    async def push_error_frame(self, error: ErrorFrame, force_treat_as_permanent: bool = False) -> None:
        self._keep_type_only(error)
        await super().push_error_frame(error, force_treat_as_permanent=force_treat_as_permanent)

    @staticmethod
    def _keep_type_only(error: ErrorFrame) -> None:
        kind = f" ({type(error.exception).__name__})" if error.exception is not None else ""
        error.error = SPEECH_FAILED + kind


class AnnouncementGate(FrameProcessor):
    """Hands a private announcement to speech synthesis if it may still be said.

    Sits right before speech synthesis. The announcement is spoken as a turn of its own and
    never becomes part of the conversation the model sees.
    """

    def __init__(
        self,
        announcements: Announcements,
        on_say: Callable[[str], None] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._announcements = announcements
        self._on_say = on_say

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, PrivateAnnouncementFrame):
            await self._say(frame)
            return
        if isinstance(frame, ErrorFrame) and direction == FrameDirection.UPSTREAM:
            self._announcements.synthesis_failed()
            # Its message may quote the text. Whoever reported the error logged what it was.
            frame.exception = None
        elif isinstance(frame, (InterruptionFrame, CancelFrame)):
            self._announcements.interrupted()
        elif isinstance(frame, EndFrame):
            self._announcements.closing()
        await self.push_frame(frame, direction)

    async def _say(self, frame: PrivateAnnouncementFrame) -> None:
        if not self._announcements.synthesise(frame.number):
            return
        if self._on_say is not None:
            self._on_say(frame.text)
        await self.push_frame(AnnouncementStartFrame(frame.number))
        await self.push_frame(TTSSpeakFrame(frame.text, append_to_context=False))
        await self.push_frame(AnnouncementEndFrame(frame.number))


class AnnouncementHold(FrameProcessor):
    """Keeps the audio of a private announcement back until it is next at the loudspeaker.

    Sits after speech synthesis, with nothing behind it that holds speech back except the
    audio output. Of what speech synthesis makes of an announcement only the audio goes on.
    The text stops here.
    """

    def __init__(
        self,
        announcements: Announcements,
        on_play: Callable[[str], Awaitable[None]] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._announcements = announcements
        self._on_play = on_play
        self._number: int | None = None
        self._collecting = False
        self._frames: list[Frame] = []
        # How much other speech went on to the output, now and when the probe was sent.
        self._passed = 0
        self._probed = -1
        # The last stop after which speech resumed.
        self._resumed = 0

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, AnnouncementProbeFrame):
            if direction == FrameDirection.UPSTREAM:
                await self._at_the_output(frame.number)
            return
        if direction == FrameDirection.UPSTREAM:
            await self.push_frame(frame, direction)
            return
        if isinstance(frame, SpeechResumesFrame):
            self._resumed = max(self._resumed, frame.number)
            return
        if isinstance(frame, AnnouncementStartFrame):
            # Collected also if nobody waits for it any more, so that it is never heard.
            self._number, self._collecting, self._frames = frame.number, True, []
            return
        if isinstance(frame, AnnouncementEndFrame):
            await self._collected(frame.number)
            return
        if isinstance(frame, (InterruptionFrame, CancelFrame)):
            self._drop()
            self._announcements.interrupted()
        elif isinstance(frame, EndFrame):
            self._drop()
            self._announcements.closing()
        elif self._collecting and not isinstance(frame, SystemFrame):
            if not isinstance(frame, TextFrame):
                self._frames.append(frame)
            return
        elif isinstance(frame, _SPEECH) and self._from_before_a_stop():
            return
        elif isinstance(frame, OutputAudioRawFrame):
            self._passed += 1
        await self.push_frame(frame, direction)

    def _from_before_a_stop(self) -> bool:
        """Whether speech that arrives now was handed to speech synthesis before the last stop."""
        return self._announcements.resumes and self._resumed < self._announcements.stops

    def _drop(self) -> None:
        self._number, self._collecting, self._frames = None, False, []

    def _held_seconds(self) -> float:
        return sum(_seconds(frame) for frame in self._frames if isinstance(frame, OutputAudioRawFrame))

    async def _collected(self, number: int) -> None:
        if number != self._number or not self._collecting:
            return
        self._collecting = False
        if not self._announcements.ready(number, self._held_seconds()):
            self._drop()
            return
        await self._probe(number)

    async def _probe(self, number: int) -> None:
        self._probed = self._passed
        await self.push_frame(AnnouncementProbeFrame(number))

    async def _at_the_output(self, number: int) -> None:
        """The probe is back: everything that was ahead of it has been handed to the body."""
        if number != self._number or self._collecting:
            return
        if self._probed != self._passed:
            # Other speech went out behind the probe. Wait for that as well.
            await self._probe(number)
            return
        frames, seconds = self._frames, self._held_seconds()
        self._drop()
        text = self._announcements.play(number, seconds)
        if text is None:
            return
        await self.push_frame(AnnouncementStartFrame(number))
        for held in frames:
            await self.push_frame(held)
        await self.push_frame(AnnouncementEndFrame(number))
        if self._on_play is not None:
            await self._on_play(text)


class PlaybackReceipt(FrameProcessor):
    """Reports a private announcement as played once all of its audio left for the body.

    Sits behind the audio output, which passes a frame on only after the audio before
    it was written, passes audio on only if the body took it, and drops what an
    interruption cut off.
    """

    def __init__(self, announcements: Announcements, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._announcements = announcements
        self._current: int | None = None
        self._seconds = 0.0
        self._cutting: asyncio.Task[None] | None = None
        announcements.cutter = self.cut

    def cut(self) -> None:
        """Stop the audio output: what was not handed to the body yet is dropped."""
        self._cutting = self.create_task(self.broadcast_interruption(), "stop a private announcement")
        # Known at once to the hold and the answer gate, long before the stop reaches them.
        self._announcements.stops += 1

    async def broadcast_frame(self, frame_cls: type[Frame], **kwargs: Any) -> None:
        # The only interruption that begins here is the one of ``cut``.
        if frame_cls is InterruptionFrame:
            frame_cls, kwargs = AnnouncementStopFrame, {"number": self._announcements.stops}
        await super().broadcast_frame(frame_cls, **kwargs)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, AnnouncementProbeFrame):
            if direction == FrameDirection.DOWNSTREAM:
                await self.push_frame(frame, FrameDirection.UPSTREAM)
            return
        if isinstance(frame, AnnouncementStartFrame):
            self._current, self._seconds = frame.number, 0.0
            return
        if isinstance(frame, AnnouncementEndFrame):
            if self._current == frame.number:
                self._announcements.played(frame.number, self._seconds)
            self._current = None
            return
        if isinstance(frame, OutputAudioRawFrame) and direction == FrameDirection.DOWNSTREAM:
            if self._current is not None:
                self._seconds += _seconds(frame)
        elif isinstance(frame, (InterruptionFrame, EndFrame, CancelFrame)):
            self._current = None
            self._announcements.interrupted()
        await self.push_frame(frame, direction)
