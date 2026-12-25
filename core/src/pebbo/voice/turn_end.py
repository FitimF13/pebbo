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

import time

from pipecat.frames.frames import TranscriptionFrame, VADUserStoppedSpeakingFrame
from pipecat.turns.user_stop import TurnAnalyzerUserTurnStopStrategy

# How long after the end of an unfinished sentence Pebbo waits for the person to go on.
UNFINISHED_PAUSE_SECONDS = 1.2


class TranscriptTurnStopStrategy(TurnAnalyzerUserTurnStopStrategy):
    """Pipecat's Smart Turn stop strategy, for turns that start from a transcript."""

    _speech_ended_at: float | None = None
    _unfinished_until: float | None = None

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
        waits = until is not None and not self._vad_user_speaking and not self._vad_stopped
        await super()._handle_transcription(frame)
        if self._vad_user_speaking:
            self._transcript_finalized = False
        if waits and until is not None and self._timeout_task is not None:
            # Pipecat started its safety window at the transcript. Count from the end of the speech.
            await self.task_manager.cancel_task(self._timeout_task)
            self._timeout_task = self.task_manager.create_task(
                self._timeout_handler(max(0.0, until - time.monotonic())), f"{self}::_timeout_handler"
            )
