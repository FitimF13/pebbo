"""End a user turn as soon as its transcript is in.

Pebbo's turn start strategies (the wake phrase and the backchannel filter) decide on
transcripts, so a turn starts only after the sentence was spoken and transcribed. Pipecat
then resets its stop strategy and, seeing a transcript without a speech pause in the new
turn, waits its STT safety window (0.8 s) before ending the turn. That cost every answer
0.8 s. When Smart Turn already found the finished sentence complete, the transcript that
starts the turn now ends it too.

A sentence Smart Turn found unfinished still gets a pause to go on, so a short pause in the
middle of a sentence does not cut it. That pause is counted from the end of the speech, not
from the transcript: the time speech recognition takes is silence the person has already
left, so it must not be added to the wait.

Speech recognition calls a transcript final when it knows of no newer speech. The person can go on
while that transcript is still on its way. It then covers only the words before, so the turn waits
for the transcript of the last words too.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Coroutine, Sequence
from contextvars import Context
from typing import Any

from pipecat.frames.frames import TranscriptionFrame, VADUserStoppedSpeakingFrame
from pipecat.turns.user_stop import TurnAnalyzerUserTurnStopStrategy
from pipecat.utils.asyncio.task_manager import BaseTaskManager

# How long after the end of an unfinished sentence Pebbo waits for the person to go on.
UNFINISHED_PAUSE_SECONDS = 1.2


class _Windows(BaseTaskManager):
    """The conversation's tasks, with safety windows that are ended without waiting for them.

    Pipecat ends a window and waits until it is gone, in the middle of working on what was
    heard. When someone cuts Pebbo off, Pipecat cancels that work, and the cancellation lands
    where the work waits. So either the stop got lost (Pipecat's window swallows it, and the
    conversation stood still for a second), or the rest of the work did: the new window was never
    started and the turn did not end (decision 123). Nothing depends on a window being gone, so
    nothing waits for it.
    """

    def __init__(self, tasks: BaseTaskManager) -> None:
        self._tasks = tasks

    def get_event_loop(self) -> asyncio.AbstractEventLoop:
        return self._tasks.get_event_loop()

    def create_task(
        self, coroutine: Coroutine[Any, Any, Any], name: str, context: Context | None = None
    ) -> asyncio.Task[Any]:
        return self._tasks.create_task(coroutine, name, context)

    async def cancel_task(self, task: asyncio.Task[Any], timeout: float | None = None) -> None:
        task.cancel()

    def current_tasks(self) -> Sequence[asyncio.Task[Any]]:
        return self._tasks.current_tasks()


class TranscriptTurnStopStrategy(TurnAnalyzerUserTurnStopStrategy):
    """Pipecat's Smart Turn stop strategy, for turns that start from a transcript."""

    _speech_ended_at: float | None = None
    _unfinished_until: float | None = None
    # Until when the safety window lasts that Pipecat starts next, if not for Pipecat's own time.
    _window_until: float | None = None

    @property
    def task_manager(self) -> BaseTaskManager:
        return _Windows(super().task_manager)

    async def handle_user_turn_started(self) -> None:
        heard = self._vad_stopped and not self._vad_user_speaking
        finished = heard and self._turn_complete
        unfinished = heard and not self._turn_complete and self._speech_ended_at is not None
        await super().handle_user_turn_started()
        if finished:
            # Keep the verdict about the speech that is already over, so its transcript ends the turn.
            self._vad_stopped = self._turn_complete = True
        self._unfinished_until = (
            (self._speech_ended_at or 0.0) + UNFINISHED_PAUSE_SECONDS if unfinished else None
        )

    async def _handle_vad_user_stopped_speaking(self, frame: VADUserStoppedSpeakingFrame) -> None:
        # The detector reports the stop after ``stop_secs`` of silence, and its frame took a moment.
        self._speech_ended_at = time.monotonic() - max(0.0, time.time() - frame.timestamp) - frame.stop_secs
        await super()._handle_vad_user_stopped_speaking(frame)

    async def _handle_transcription(self, frame: TranscriptionFrame) -> None:
        until, self._unfinished_until = self._unfinished_until, None
        if until is not None and not self._vad_user_speaking and not self._vad_stopped:
            # Pipecat starts its safety window at the transcript. Count from the end of the speech.
            self._window_until = until
        try:
            await super()._handle_transcription(frame)
        finally:
            self._window_until = None
            if self._vad_user_speaking:
                # The person went on while this transcript was on its way. Also when a stop
                # arrives while it is worked on.
                self._transcript_finalized = False

    def _timeout_handler(self, timeout: float) -> Coroutine[Any, Any, None]:
        """Pipecat's safety window, counted from the end of the speech where that is known.

        The time is fixed here, where Pipecat starts the window, and not by ending a window that
        runs and starting another one.
        """
        until, self._window_until = self._window_until, None
        return self._window(timeout if until is None else max(0.0, until - time.monotonic()))

    async def _window(self, timeout: float) -> None:
        """Wait, then end the turn if everything else is there. Ends as cancelled when cancelled."""
        try:
            await asyncio.sleep(timeout)
        finally:
            # A window that was ended is not waited for, so another one may run by now.
            if self._timeout_task is asyncio.current_task():
                self._timeout_task = None
        self._timeout_expired = True
        await self._maybe_report_user_turn_stopped()
