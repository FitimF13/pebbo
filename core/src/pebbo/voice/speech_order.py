"""Know which stretch of speech a transcript is of when it is handled, not only when it is sent.

Pipecat marks a transcript as ``finalized`` if nobody had spoken again when it was sent. It then
waits in queues, and the frames of the voice activity detection go before it: someone can start
and even stop speaking until it is handled. Pebbo would take the words for those of the newest
voice, and a "Stopp" that is still to come for something it had already understood (decision 160).

Order and number do not tell such words from those of the newest speech after a sound without
words. So speech recognition writes on each transcript which start of speech it belongs to, and
this is compared with the newest start right before the transcript is handled.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from pipecat.frames.frames import Frame, TranscriptionFrame, VADUserStartedSpeakingFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.stt_service import SegmentedSTTService

if TYPE_CHECKING:
    from pebbo.voice.session import ConversationState

_SPEECH = "pebbo_speech"


def names_speech(frame: TranscriptionFrame) -> bool:
    """Whether the speech recognition of this transcript says which speech it is of."""
    return _SPEECH in frame.metadata


def speech_of(frame: TranscriptionFrame) -> int | None:
    """The number of the frame that reported the start of this speech, or None if nobody knows."""
    speech: int | None = frame.metadata.get(_SPEECH)
    return speech


class SpeechOrder(SegmentedSTTService):
    """Speech recognition that writes on each transcript which speech it is of."""

    _starts: dict[int, int] | None = None

    async def _handle_user_started_speaking(self, frame: VADUserStartedSpeakingFrame) -> None:
        await super()._handle_user_started_speaking(frame)
        waiting = {n: start for n, start in (self._starts or {}).items() if n >= self._transcribing_segment}
        self._starts = {**waiting, self._segment_count: frame.id}

    async def push_frame(self, frame: Frame, direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
        if isinstance(frame, TranscriptionFrame):
            frame.metadata[_SPEECH] = (self._starts or {}).get(self._transcribing_segment)
        await super().push_frame(frame, direction)


def check_order(
    user_aggregator: FrameProcessor,
    state: ConversationState,
    arrives: Callable[[TranscriptionFrame], None] = lambda _frame: None,
) -> None:
    """Take back ``finalized`` for words that were overtaken, before anyone acts on them.

    If Pebbo's own speech recognition does not know which speech its words are of, they are
    nobody's. A transcript of another service, which never says so, stays as it is.

    ``arrives`` gets every transcript after that, before any strategy does.
    """

    async def check(_processor: FrameProcessor, frame: Frame) -> None:
        if not isinstance(frame, TranscriptionFrame):
            return
        if names_speech(frame):
            speech = speech_of(frame)
            frame.finalized = frame.finalized and speech is not None and speech == state.newest_speech
            if speech is None:
                state.words_from_unknown_speech()
        arrives(frame)

    user_aggregator.add_event_handler("on_before_process_frame", check)
