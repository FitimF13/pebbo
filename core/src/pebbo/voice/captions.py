"""What a client is told about a conversation besides audio (decision 123).

The speech library reports to the PC app what it handles: every transcript as it comes from
speech recognition, the language model's text before Pebbo's filters, what speech synthesis
was given, the last message of the context and numbers about all of them. Speech recognition
hears everything the microphone does, also Pebbo's own voice from the loudspeaker and people
Pebbo does not answer, and only afterwards the conversation sorts out what was said to it.

So text reaches a client only in a message Pebbo makes itself, of words it has accepted:

- :class:`HeardCaptions`, right after the conversation's sorting, reports the turn the language
  model is about to get. A transcript that started no turn, was dropped as an echo or as
  unclear, or belongs to a guess at a turn that is not over, is never reported.
- :class:`SaidCaptions`, right after the audio output, reports a sentence of Pebbo once the
  output has taken it. A private announcement has no text there (``pebbo.voice.announce``).

:class:`ClientMessages` is the only way from the speech library to the client. Of the library's
own messages it passes on those that name a state and nothing else. Where the library reports
a text, the client learns the moment at most, and an error is reduced to its type before the
message is made. From the client it takes the greeting only, so nothing joins a conversation
that was not spoken.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from loguru import logger
from pipecat.frames.frames import ErrorFrame, Frame, LLMContextFrame, TTSTextFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.processors.frameworks.rtvi import RTVIObserver, RTVIObserverParams, RTVIProcessor
from pipecat.processors.frameworks.rtvi import models as rtvi
from pydantic import BaseModel

from pebbo.voice.announce import SPEECH_FAILED

# Sends one of Pebbo's own messages to the client.
Send = Callable[[dict[str, str]], Awaitable[None]]

# Messages of the speech library that name a state and carry no words.
STATE_MESSAGES = frozenset(
    {
        "bot-ready",
        "user-started-speaking",
        "user-stopped-speaking",
        "vad-user-started-speaking",
        "vad-user-stopped-speaking",
        "bot-started-speaking",
        "bot-stopped-speaking",
        "bot-interrupted",
        "bot-llm-started",
        "bot-llm-stopped",
        "bot-tts-started",
        "bot-tts-stopped",
    }
)
# Messages of the speech library that carry a text. The client learns when the first one of a
# kind came, which the latency measurement needs, and nothing of what it said.
PHASES = {"user-transcription": "transcript", "bot-llm-text": "llm-text"}
# All a client learns about an error besides its type.
CONVERSATION_FAILED = "The conversation had a problem"
# All a client learns about a message of its own that Pebbo does not take.
NOT_TAKEN = "This message is not supported"
# The only message a client sends: its greeting, after which Pebbo reports that it is ready.
_GREETING = "client-ready"


def heard(text: str) -> dict[str, str]:
    """The caption of a turn Pebbo took up."""
    return {"type": "heard", "text": text}


def says(text: str) -> dict[str, str]:
    """The caption of a sentence Pebbo said."""
    return {"type": "says", "text": text}


def observer_params() -> RTVIObserverParams:
    """What the speech library is asked to report at all. :class:`ClientMessages` decides what leaves."""
    return RTVIObserverParams(
        bot_output_enabled=False,
        user_llm_enabled=False,
        user_input_enabled=False,
        metrics_enabled=False,
    )


class ClientMessages(RTVIProcessor):
    """Passes on what a client may know, and makes every message with words in it itself."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        # Whether the client was told that the language model's first text of this answer came.
        self._llm_text_reported = False

    def create_rtvi_observer(
        self, *, params: RTVIObserverParams | None = None, **kwargs: Any
    ) -> RTVIObserver:
        observer: RTVIObserver = super().create_rtvi_observer(params=params or observer_params(), **kwargs)
        return observer

    async def push_transport_message(self, model: BaseModel, exclude_none: bool = True) -> None:
        kind = getattr(model, "type", None)
        if kind == "server-message" or kind in STATE_MESSAGES:
            if kind == "bot-llm-started":
                self._llm_text_reported = False
            await super().push_transport_message(model, exclude_none)
        elif kind in PHASES:
            await self._report_phase(kind, model)
        # Everything else the library reports holds what was heard, thought or said, or is
        # derived from it. It is not made into a message.

    async def _report_phase(self, kind: str, model: BaseModel) -> None:
        if kind == "user-transcription":
            if not getattr(getattr(model, "data", None), "final", False):
                return
        elif self._llm_text_reported:
            return
        else:
            self._llm_text_reported = True
        await self.send_server_message({"type": "phase", "phase": PHASES[kind]})

    async def _send_error_frame(self, frame: ErrorFrame) -> None:
        """Tell the client that something failed, and its type. The message of an error may quote
        what was said, so it is never used."""
        text = frame.error if _is_discreet(frame.error) else CONVERSATION_FAILED
        if text == CONVERSATION_FAILED and frame.exception is not None:
            text += f" ({type(frame.exception).__name__})"
        message = rtvi.Error(data=rtvi.ErrorData(error=text, fatal=frame.fatal))
        await super().push_transport_message(message)

    async def _send_error_response(self, id: str, error: str) -> None:
        # What the library says about a message it refused can repeat that message.
        await super().push_transport_message(
            rtvi.ErrorResponse(id=id, data=rtvi.ErrorResponseData(error=NOT_TAKEN))
        )

    async def _handle_message(self, message: rtvi.Message, user_id: str | None = None) -> None:
        """Take the client's greeting. A text, a file, audio or a tool result sent as a message
        would become part of the conversation without having been said."""
        if message.type == _GREETING:
            await super()._handle_message(message, user_id)
            return
        logger.info("A client message of a kind Pebbo does not take was dropped")
        await self._send_error_response(message.id, NOT_TAKEN)


def _is_discreet(error: str) -> bool:
    """Whether speech synthesis already reduced the error to its type (``DiscreetTTSService``)."""
    kind = error.removeprefix(SPEECH_FAILED)
    return error.startswith(SPEECH_FAILED) and (
        not kind or (kind.startswith(" (") and kind.endswith(")") and kind[2:-1].isidentifier())
    )


class HeardCaptions(FrameProcessor):
    """Reports each turn Pebbo took up, as the language model gets it.

    Sits right after ``PersonalContext``, which hands a turn on once it is sorted, filed and
    not gone again. The caption is the turn's own text, so the screen shows what Pebbo
    answers and nothing it left out.
    """

    def __init__(self, send: Send, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._send = send
        # The turn that was reported. It passes again when Pebbo is asked to answer it anew.
        self._reported: object | None = None

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if (
            isinstance(frame, LLMContextFrame)
            and direction == FrameDirection.DOWNSTREAM
            and not frame.speculation
        ):
            await self._report(frame)
        await self.push_frame(frame, direction)

    async def _report(self, frame: LLMContextFrame) -> None:
        messages = frame.context.get_messages()
        turn = messages[-1] if messages else None
        if not isinstance(turn, dict) or turn.get("role") != "user" or turn is self._reported:
            return
        text = turn.get("content")
        if isinstance(text, str) and text.strip():
            self._reported = turn
            await self._send(heard(text.strip()))


class SaidCaptions(FrameProcessor):
    """Reports each sentence of Pebbo that the audio output has taken.

    Sits right after the audio output, which passes the text of a sentence on behind its audio
    and drops what an interruption cut off. It passes everything on at once.
    """

    def __init__(self, send: Send, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._send = send

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, TTSTextFrame) and direction == FrameDirection.DOWNSTREAM and frame.text.strip():
            await self._send(says(frame.text))
        await self.push_frame(frame, direction)
