"""Say something private in a conversation, and know whether it was played.

A due reminder is for one person. Between the moment the delivery router decides to say it
and the first word, an answer may still be playing and someone else may walk in, and once it
is being said, an interruption may cut it off. So a private announcement takes this path:

1. It travels down the pipeline like everything Pebbo says.
2. :class:`AnnouncementGate`, right before speech synthesis, holds it while Pebbo is still
   speaking and then asks once more whether it may be said. If not, not a word is said.
3. The gate puts a mark before and after the text. Speech synthesis and the audio output
   keep them in order with the audio, and an interruption drops whatever was not played.
4. :class:`PlaybackReceipt`, right after the audio output, sees the closing mark only when
   everything before it was handed to the body. Only then the announcement counts as played.

What "played" means here is that the core handed the whole audio to the PC app or the body
without an interruption. Whether the loudspeaker was on is not known to the core.
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from loguru import logger
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    CancelFrame,
    DataFrame,
    EndFrame,
    Frame,
    InterruptionFrame,
    OutputAudioRawFrame,
    TTSSpeakFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from pebbo.delivery import Allowed, Said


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


@dataclass(eq=False)
class _Announcement:
    allowed: Allowed
    said: asyncio.Future[Said]
    # Whether the text was handed to speech synthesis, so that some of it may have been heard.
    released: bool = False


class Announcements:
    """The private announcements of one conversation that are on their way to the loudspeaker."""

    def __init__(self) -> None:
        self._numbers = itertools.count(1)
        self._waiting: dict[int, _Announcement] = {}

    def begin(self, text: str, allowed: Allowed) -> tuple[PrivateAnnouncementFrame, asyncio.Future[Said]]:
        """Prepare an announcement. Returns the frame to queue and what will become of it."""
        number = next(self._numbers)
        said: asyncio.Future[Said] = asyncio.get_running_loop().create_future()
        self._waiting[number] = _Announcement(allowed, said)
        return PrivateAnnouncementFrame(number, text), said

    def release(self, number: int) -> bool:
        """Asked by the gate right before the first word. False: nothing may be said."""
        announcement = self._waiting.get(number)
        if announcement is None or announcement.said.done():
            # Given up on meanwhile, for example after an interruption.
            self._waiting.pop(number, None)
            return False
        try:
            allowed = announcement.allowed()
        except Exception as error:
            logger.warning("A private announcement could not be checked: {}", type(error).__name__)
            allowed = False
        if not allowed:
            self.resolve(number, "withheld")
            return False
        announcement.released = True
        return True

    def resolve(self, number: int, said: Said) -> None:
        announcement = self._waiting.pop(number, None)
        if announcement is not None and not announcement.said.done():
            announcement.said.set_result(said)

    def forget(self, number: int) -> None:
        """Nobody waits for this announcement any more. It must not be said after this."""
        self._waiting.pop(number, None)

    def interrupted(self) -> None:
        """Someone interrupted Pebbo, or the conversation was cut off: nothing more is played.

        What was not handed to speech synthesis yet was surely not heard. Everything else
        may have been heard in part.
        """
        for number, announcement in list(self._waiting.items()):
            self.resolve(number, "lost" if announcement.released else "withheld")

    def closing(self) -> None:
        """The conversation ends in an orderly way: what is being played is still finished."""
        for number, announcement in list(self._waiting.items()):
            if not announcement.released:
                self.resolve(number, "withheld")


class AnnouncementGate(FrameProcessor):
    """Lets a private announcement through to speech synthesis only when it may still be said.

    Sits right before speech synthesis. While Pebbo is speaking it holds the announcement,
    so that the check happens when the announcement is next, not seconds before.
    """

    def __init__(
        self,
        announcements: Announcements,
        on_say: Callable[[str], Awaitable[None]] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._announcements = announcements
        self._on_say = on_say
        self._speaking = False
        self._held: list[PrivateAnnouncementFrame] = []

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, PrivateAnnouncementFrame):
            if self._speaking:
                self._held.append(frame)
            else:
                await self._say(frame)
            return
        if isinstance(frame, BotStartedSpeakingFrame):
            self._speaking = True
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self._speaking = False
            held, self._held = self._held, []
            for announcement in held:
                await self._say(announcement)
        elif isinstance(frame, (InterruptionFrame, CancelFrame)):
            self._held = []
            self._announcements.interrupted()
        elif isinstance(frame, EndFrame):
            self._held = []
            self._announcements.closing()
        await self.push_frame(frame, direction)

    async def _say(self, frame: PrivateAnnouncementFrame) -> None:
        if not self._announcements.release(frame.number):
            return
        if self._on_say is not None:
            await self._on_say(frame.text)
        await self.push_frame(AnnouncementStartFrame(frame.number))
        await self.push_frame(TTSSpeakFrame(frame.text))
        await self.push_frame(AnnouncementEndFrame(frame.number))


class PlaybackReceipt(FrameProcessor):
    """Reports a private announcement as played once all of its audio left for the body.

    Sits right after the audio output, which passes a frame on only after the audio before
    it was written, and drops what an interruption cut off.
    """

    def __init__(self, announcements: Announcements, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._announcements = announcements
        self._current: int | None = None
        self._audio = 0

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, AnnouncementStartFrame):
            self._current, self._audio = frame.number, 0
            return
        if isinstance(frame, AnnouncementEndFrame):
            # Without any audio in between, speech synthesis failed and nothing was heard.
            played = self._current == frame.number and self._audio > 0
            self._current = None
            self._announcements.resolve(frame.number, "played" if played else "lost")
            return
        if isinstance(frame, OutputAudioRawFrame) and direction == FrameDirection.DOWNSTREAM:
            if self._current is not None and frame.audio:
                self._audio += 1
        elif isinstance(frame, (InterruptionFrame, EndFrame, CancelFrame)):
            self._current = None
            self._announcements.interrupted()
        await self.push_frame(frame, direction)
