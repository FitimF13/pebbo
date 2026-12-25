"""How long speech can be the echo of a private announcement, to the hundredth of a second.

The sorting of what a conversation hears (``pebbo.voice.backchannel``) is fed what the voice
detection and speech recognition report, in the order and at the times the test sets. So every
boundary is hit exactly, nothing waits and no run depends on how busy the machine is.
``test_captions.py`` plays the same cases through the whole pipeline.

All times are seconds the test sets. The announcement begins at ``BEGAN`` and is over at ``OVER``.
"""

from __future__ import annotations

import asyncio
import math
import threading
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from pipecat.frames.frames import (
    Frame,
    InputAudioRawFrame,
    InterruptionFrame,
    StartFrame,
    TranscriptionFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.workers.runner import WorkerRunner

from pebbo.voice import backchannel, elsewhere, models
from pebbo.voice.announce import Announcements
from pebbo.voice.backchannel import (
    PRIVATE_GONE_SECONDS,
    BackchannelAwareTurnStartStrategy,
    SpokenTextMemory,
)
from pebbo.voice.elsewhere import PrivateSpeech
from pebbo.voice.models import SharedWhisperSTTService
from pebbo.voice.speaker_tap import JOIN_SECONDS
from pebbo.voice.speech_order import _SPEECH

# Said to one person, and another one said to someone else.
PRIVATE = "Sara, ich soll dich erinnern: Zimtstern Vorrat auffüllen."
OTHER = "Alex, ich soll dich erinnern: Kardamom Kapseln mahlen."
# Pieces of it as a microphone hears them, and a piece with a guest's words in it.
PIECE = "Zimtstern Vorrat"
REST = "auffüllen"
MIXED = "Zimtstern Vor was sagt er da gerade"
# An ordinary request, and the same request with a telling word of the announcement in it.
ASKED = "Wie viele Saturnringe gibt es eigentlich?"
WITH_ITS_WORD = "Wie viel Vorrat an Saturnringen gibt es?"

BEGAN, OVER = 9.0, 10.0
FADES = backchannel._PRIVATE_FADES_SECONDS
GONE = PRIVATE_GONE_SECONDS

# What became of a transcript.
TURN = "turn"  # Pebbo takes it up.
ECHO = "echo"  # Dropped, and nothing else happens.
GIVEN_UP = "given up"  # Dropped, and Pebbo stops what it was doing.


class Seconds:
    """The time the sorting reads in these tests: a number the test sets.

    Nothing here runs a pipeline or waits, so no time has to pass. The scenes in the whole
    pipeline (``test_captions.py``) keep the time of the stage they play on.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 0.0
        monkeypatch.setattr(backchannel, "time", self)
        monkeypatch.setattr(elsewhere, "time", self)

    def monotonic(self) -> float:
        return self.now

    def at(self, seconds: float) -> None:
        assert seconds >= self.now, "time only goes forward"
        self.now = seconds


class Room:
    """One conversation: its memory of what Pebbo said and its sorting of what it hears."""

    def __init__(self, when: Seconds) -> None:
        self.when = when
        self.spoken = SpokenTextMemory()
        self.strategy = BackchannelAwareTurnStartStrategy(spoken=self.spoken)
        self._did: list[str] = []

        async def broadcast(frame_cls: type[Frame], **_kwargs: Any) -> None:
            self._did.append(GIVEN_UP if frame_cls is InterruptionFrame else frame_cls.__name__)

        async def reset() -> None:
            self._did.append(ECHO)

        async def started(**_kwargs: Any) -> None:
            self._did.append(TURN)

        self.strategy.broadcast_frame = broadcast  # type: ignore[method-assign]
        self.strategy.trigger_reset_aggregation = reset  # type: ignore[method-assign]
        self.strategy.report_user_turn_started = started  # type: ignore[method-assign]

    def _hears(self, frame: Frame, at: float) -> None:
        self.when.at(at)
        asyncio.run(self.strategy.process_frame(frame))

    def begins(self, at: float) -> int:
        """The voice detection reports that someone speaks. Returns how speech recognition names
        this speech: it gets a frame of its own, made right after the one that comes here."""
        here, there = VADUserStartedSpeakingFrame(), VADUserStartedSpeakingFrame()
        self._hears(here, at)
        return there.id

    def ends(self, at: float) -> None:
        self._hears(VADUserStoppedSpeakingFrame(), at)

    def understood(self, text: str, at: float, *, last: bool = True, **names: int | None) -> str:
        """Speech recognition delivers a transcript. Not ``last`` if there is more speech by now.
        With ``of`` it names its speech, or says with None that it does not know it."""
        self._did.clear()
        frame = TranscriptionFrame(text, "", "now", finalized=last)
        if "of" in names:
            frame.metadata[_SPEECH] = names["of"]
        self._hears(frame, at)
        for outcome in (TURN, GIVEN_UP, ECHO):
            if outcome in self._did:
                return outcome
        raise AssertionError(f"nothing became of it: {self._did}")

    def takes_up(self) -> bool:
        """Pebbo takes up the turn that began and ends it. Whether a word before it may be missing,
        in which case Pebbo answers and does nothing."""
        asyncio.run(self.strategy.handle_user_turn_started())
        missing = self.strategy._floor.word_missing
        asyncio.run(self.strategy.handle_user_turn_stopped())
        return missing

    def says(self, text: str, begins: float, seconds: float = 0.3, wait: float = 0.1) -> str:
        """Someone speaks for ``seconds``, and is understood ``wait`` later."""
        self.begins(begins)
        self.ends(begins + seconds)
        return self.understood(text, begins + seconds + wait)


def announced(monkeypatch: pytest.MonkeyPatch) -> tuple[Seconds, Room]:
    """A conversation in which the private announcement was played from ``BEGAN`` to ``OVER``."""
    when = Seconds(monkeypatch)
    room = Room(when)
    when.at(BEGAN)
    room.spoken.add_private(PRIVATE)
    when.at(OVER)
    room.spoken.private_over()
    return when, room


# The window after an announcement ---------------------------------------------------


@pytest.mark.parametrize(
    ("begins", "text", "becomes"),
    [
        (OVER + FADES - 0.01, PIECE, ECHO),
        (OVER + FADES - 0.01, WITH_ITS_WORD, GIVEN_UP),
        (OVER + FADES - 0.01, ASKED, TURN),
        (OVER + FADES + 0.01, WITH_ITS_WORD, TURN),
        (OVER + FADES + 0.01, ASKED, TURN),
    ],
)
def test_speech_can_be_the_echo_for_a_fixed_time_after_the_announcement(
    monkeypatch: pytest.MonkeyPatch, begins: float, text: str, becomes: str
) -> None:
    _when, room = announced(monkeypatch)
    assert FADES == 1.5
    assert room.says(text, begins) == becomes


def test_what_counts_is_when_speech_begins_not_when_it_is_understood(monkeypatch: pytest.MonkeyPatch) -> None:
    _when, room = announced(monkeypatch)
    # Its echo begins right before the time is over. Speech recognition takes ten seconds.
    room.begins(OVER + FADES - 0.01)
    room.ends(OVER + FADES + 0.4)
    assert room.understood(PIECE, OVER + FADES + 10.0) == ECHO
    # What begins after that is no longer compared with the announcement.
    assert room.says(WITH_ITS_WORD, OVER + FADES + 10.5) == TURN


def test_words_that_are_not_the_announcements_do_not_keep_its_time_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _when, room = announced(monkeypatch)
    # People talk right after the announcement, again and again, with none of its words.
    for begins in (OVER + 0.2, OVER + 0.6, OVER + 1.0):
        assert room.says(ASKED, begins) == TURN
    # So the time ends as if nobody had spoken, and its words are a person's again.
    assert not room.spoken.private_since(OVER + FADES)
    assert room.says(WITH_ITS_WORD, OVER + FADES + 0.01) == TURN


@pytest.mark.parametrize(("later", "becomes"), [(FADES - 0.01, ECHO), (FADES + 0.01, TURN)])
def test_a_piece_that_was_understood_lets_the_next_one_follow_for_as_long_again(
    monkeypatch: pytest.MonkeyPatch, later: float, becomes: str
) -> None:
    _when, room = announced(monkeypatch)
    # The loudspeaker plays behind: a piece of the announcement is heard a second after its end.
    room.begins(OVER + 0.6)
    room.ends(OVER + 1.0)
    assert room.understood(PIECE, OVER + 1.2) == ECHO
    # The time counts from the end of that speech, not from when it was understood.
    assert room.says(REST if becomes == ECHO else WITH_ITS_WORD, OVER + 1.0 + later) == becomes


@pytest.mark.parametrize(("begins", "becomes"), [(OVER + GONE - 0.01, GIVEN_UP), (OVER + GONE + 0.01, TURN)])
def test_however_many_pieces_follow_the_time_ends_three_seconds_after_the_announcement(
    monkeypatch: pytest.MonkeyPatch, begins: float, becomes: str
) -> None:
    _when, room = announced(monkeypatch)
    assert GONE == 3.0
    # Something with a word of the announcement is heard every second.
    assert room.says(PIECE, OVER + 0.9) == ECHO
    assert room.says(MIXED, OVER + 1.7) == GIVEN_UP
    assert room.says(REST, OVER + 2.3) == ECHO
    assert room.spoken._private_until == OVER + GONE
    assert room.says(WITH_ITS_WORD, begins) == becomes


# What repeating a sentence costs ------------------------------------------------------


@pytest.mark.parametrize("seconds", [0.5, 1.5])
@pytest.mark.parametrize("pause", [0.3, 0.5, 1.0, 1.5, 2.0])
def test_a_request_without_a_word_of_the_announcement_is_heard_the_first_time(
    monkeypatch: pytest.MonkeyPatch, seconds: float, pause: float
) -> None:
    when = Seconds(monkeypatch)
    room = Room(when)
    when.at(BEGAN)
    room.spoken.add_private(PRIVATE)
    room.begins(OVER)
    room.spoken.private_over()  # Speech stops the announcement.
    room.ends(OVER + seconds)
    assert room.understood(ASKED, OVER + seconds + 0.3) == TURN


# How often a request with a word of the announcement is said, by how long saying it takes and
# how long the person waits before saying it again. ``docs/delivery.md`` shows this table.
REPEATS = {
    (0.5, 0.3): 5,
    (0.5, 0.5): 4,
    (0.5, 1.0): 3,
    (0.5, 1.5): 2,
    (0.5, 2.0): 2,
    (1.5, 0.3): 3,
    (1.5, 0.5): 3,
    (1.5, 1.0): 3,
    (1.5, 1.5): 2,
    (1.5, 2.0): 2,
}


@pytest.mark.parametrize(("seconds", "pause"), sorted(REPEATS))
def test_a_request_with_a_word_of_the_announcement_is_heard_after_a_bounded_time(
    monkeypatch: pytest.MonkeyPatch, seconds: float, pause: float
) -> None:
    when = Seconds(monkeypatch)
    room = Room(when)
    when.at(BEGAN)
    room.spoken.add_private(PRIVATE)
    room.begins(OVER)
    room.spoken.private_over()
    room.ends(OVER + seconds)
    assert room.understood(WITH_ITS_WORD, OVER + seconds + 0.3) == GIVEN_UP
    times, begins = said_until_heard_again(room, seconds, pause)
    assert times == REPEATS[seconds, pause]
    # However short the pause: whatever begins three seconds after the announcement is heard,
    # so the time that is heard begins less than one sentence and one pause after that.
    assert begins < GONE + seconds + pause
    # That time it is shown and answered, but a part of it may have gone with what was dropped:
    # Pebbo does nothing for it. Said once more, it is whole.
    assert room.takes_up()
    assert room.says(WITH_ITS_WORD, OVER + begins + seconds + pause, seconds, wait=0.3) == TURN
    assert not room.takes_up()


def test_after_a_pause_a_request_with_a_word_of_the_announcement_is_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _when, room = announced(monkeypatch)
    assert room.says(WITH_ITS_WORD, OVER + 0.1) == GIVEN_UP
    # Speech after such a silence is a new utterance, which nothing dropped before belongs to.
    assert room.says(WITH_ITS_WORD, OVER + 0.4 + JOIN_SECONDS + 0.01) == TURN
    assert not room.takes_up()
    # A moment sooner it may still lack its beginning.
    _when, room = announced(monkeypatch)
    assert room.says(WITH_ITS_WORD, OVER + 0.1) == GIVEN_UP
    assert room.says(WITH_ITS_WORD, OVER + 0.4 + JOIN_SECONDS - 0.01) == TURN
    assert room.takes_up()


def said_until_heard_again(room: Room, seconds: float, pause: float) -> tuple[int, float]:
    """How often a person says a sentence until Pebbo takes it up, and when that time begins.

    They first said it into the announcement, which stopped at that moment. Getting no answer,
    they say it again ``pause`` after they finished, as often as it takes.
    """
    begins = OVER + seconds + pause
    for times in range(2, 50):
        if room.says(WITH_ITS_WORD, begins, seconds, wait=0.3) == TURN:
            return times, begins - OVER
        begins += seconds + pause
    raise AssertionError("never heard")


def test_before_the_time_was_bounded_a_quick_repeat_was_never_heard(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reason for the bound: every transcript used to start the time anew."""
    _when, room = announced(monkeypatch)
    for times in range(1, 30):
        begins = OVER + times * 1.0
        becomes = room.says(WITH_ITS_WORD, begins, seconds=0.4)
        assert becomes == (GIVEN_UP if begins < OVER + GONE else TURN), times


# Speech that began before the announcement ----------------------------------------------


def test_speech_that_goes_on_into_an_announcement_is_sorted_like_speech_over_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    when = Seconds(monkeypatch)
    room = Room(when)
    # Someone is already speaking when the announcement begins at another body.
    room.begins(BEGAN - 1.0)
    when.at(BEGAN)
    room.spoken.add_private(PRIVATE)
    when.at(OVER)
    room.spoken.private_over()
    room.ends(OVER + 0.2)
    # Speech recognition is slow: the transcript comes long after the announcement's time.
    assert room.understood(MIXED, OVER + FADES + 2.0) == GIVEN_UP


def test_speech_that_ended_before_an_announcement_began_cannot_hold_its_echo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    when = Seconds(monkeypatch)
    room = Room(when)
    room.begins(BEGAN - 1.0)
    room.ends(BEGAN - 0.2)
    when.at(BEGAN)
    room.spoken.add_private(PRIVATE)
    when.at(OVER)
    room.spoken.private_over()
    # The person said one of its words before Pebbo did. It is theirs.
    assert room.understood(WITH_ITS_WORD, OVER + FADES + 2.0) == TURN


def test_the_echo_behind_a_request_that_is_understood_late_is_no_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    when = Seconds(monkeypatch)
    room = Room(when)
    # A request ends right before the announcement begins. Its transcript takes four seconds.
    room.begins(BEGAN - 1.0)
    room.ends(BEGAN - 0.2)
    when.at(BEGAN)
    room.spoken.add_private(PRIVATE)
    # The microphone hears the announcement meanwhile, in two pieces.
    room.begins(BEGAN + 0.3)
    when.at(OVER)
    room.spoken.private_over()
    room.ends(OVER + 0.1)
    room.begins(OVER + 0.4)
    room.ends(OVER + 0.9)
    # Long after the announcement's time the transcripts come, in the order of the speech.
    assert room.understood(ASKED, OVER + FADES + 2.0, last=False) == TURN
    assert room.understood(PIECE, OVER + FADES + 2.2, last=False) == ECHO
    assert room.understood(REST, OVER + FADES + 2.4) == ECHO


def test_a_transcript_called_the_last_while_someone_speaks_again_does_not_end_the_comparison(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Speech recognition learns of new speech a moment after the sorting does. A transcript that
    crosses the beginning of the next piece is still called the last one."""
    _when, room = announced(monkeypatch)
    room.begins(OVER + 0.2)
    room.ends(OVER + 0.8)
    # The next piece begins after the announcement's time, and the first transcript crosses it.
    room.begins(OVER + FADES + 1.0)
    assert room.understood("Sara ich soll dich erinnern", OVER + FADES + 1.1, last=True) == ECHO
    room.ends(OVER + FADES + 1.5)
    assert room.spoken.private_awaited
    assert room.understood(PIECE, OVER + FADES + 2.0) == ECHO
    assert not room.spoken.private_awaited


# A transcript that comes after a long silence ------------------------------------------


@pytest.mark.parametrize("silence", [JOIN_SECONDS - 0.1, JOIN_SECONDS + 0.1])
@pytest.mark.parametrize("over_it", [False, True], ids=["after the announcement", "into the announcement"])
def test_an_echo_is_known_by_its_own_speech_however_long_the_silence_after_it(
    monkeypatch: pytest.MonkeyPatch, silence: float, over_it: bool
) -> None:
    when = Seconds(monkeypatch)
    room = Room(when)
    if over_it:
        echo = room.begins(BEGAN - 0.5)
    when.at(BEGAN)
    room.spoken.add_private(PRIVATE)
    when.at(OVER)
    room.spoken.private_over()
    if not over_it:
        echo = room.begins(OVER + 0.5)
    room.ends(OVER + 0.9)
    begins = OVER + 0.9 + silence
    later = room.begins(begins)
    assert room.understood(PIECE, begins + 0.1, last=False, of=echo) == ECHO
    room.ends(begins + 1.0)
    # What is said after the long silence is somebody's. After a shorter one it is still compared.
    after = TURN if silence > JOIN_SECONDS else GIVEN_UP
    assert room.understood(WITH_ITS_WORD, begins + 1.2, of=later) == after


def test_two_pieces_of_an_echo_and_a_noise_are_told_from_the_speech_after_a_long_silence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _when, room = announced(monkeypatch)
    first = room.begins(OVER + 0.2)
    room.ends(OVER + 0.4)
    room.begins(OVER + 0.6)  # A noise, which never gets a transcript.
    room.ends(OVER + 0.7)
    second = room.begins(OVER + 0.9)
    room.ends(OVER + 1.1)
    begins = OVER + 1.1 + JOIN_SECONDS + 0.1
    later = room.begins(begins)
    room.ends(begins + 1.0)
    assert room.understood(PIECE, begins + 1.1, last=False, of=first) == ECHO
    assert room.understood(REST, begins + 1.2, last=False, of=second) == ECHO
    assert room.understood(WITH_ITS_WORD, begins + 1.3, of=later) == TURN


def test_a_noise_without_a_transcript_does_not_hold_the_announcement_for_later_speech(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    when, room = announced(monkeypatch)
    room.begins(OVER + 0.5)
    room.ends(OVER + 0.9)
    # Long after it another announcement begins. Speech over that one is not compared with the first.
    begins = OVER + 0.9 + JOIN_SECONDS + 0.1
    over_both = room.begins(begins)
    room.ends(begins + 0.5)
    when.at(begins + 1.0)
    room.spoken.add_private(OTHER)
    over_other = room.begins(begins + 1.1)
    room.ends(begins + 1.5)
    assert room.understood(WITH_ITS_WORD, begins + 1.6, last=False, of=over_both) == TURN
    assert room.understood(WITH_ITS_WORD, begins + 1.7, of=over_other) == TURN
    # Its own transcript settled everything before it.
    assert [piece.start < over_other for piece in room.strategy._pieces] == [True]


def test_words_of_speech_nobody_knows_are_compared_with_every_announcement_still_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _when, room = announced(monkeypatch)
    room.begins(OVER + 0.5)
    room.ends(OVER + 0.9)
    begins = OVER + 0.9 + JOIN_SECONDS + 0.1
    room.begins(begins)
    assert room.understood(PIECE, begins + 0.1, last=False, of=None) == ECHO


def test_the_speech_that_waits_for_a_transcript_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    _when, room = announced(monkeypatch)
    for noise in range(400):
        room.begins(OVER + noise)
        room.ends(OVER + noise + 0.5)
    assert len(room.strategy._pieces) == backchannel._PIECES_AT_MOST


# A second announcement ----------------------------------------------------------------


def test_the_echo_of_an_announcement_is_known_while_it_is_awaited_whatever_is_said_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    when, room = announced(monkeypatch)
    # The microphone heard the end of the first announcement. Speech recognition is slow.
    room.begins(OVER + 0.2)
    room.ends(OVER + 0.8)
    # Its time is over when another announcement begins, at this body or another one.
    when.at(OVER + FADES + 0.5)
    assert not room.spoken.private
    room.spoken.add_private(OTHER)
    # The transcript of the first one's echo comes only now.
    assert room.understood(PIECE, OVER + FADES + 1.0) == ECHO
    # The second one's echo is known as well.
    room.begins(OVER + FADES + 1.2)
    when.at(OVER + FADES + 1.5)
    room.spoken.private_over()
    room.ends(OVER + FADES + 1.6)
    assert room.understood("Kardamom Kapseln", OVER + FADES + 1.8) == ECHO


def test_an_announcement_nobody_spoke_over_is_forgotten_when_the_next_one_begins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    when, room = announced(monkeypatch)
    when.at(OVER + FADES + 0.5)
    room.spoken.add_private(OTHER)
    # Only the one that is being played can be heard by a microphone now.
    room.begins(OVER + FADES + 0.7)
    room.ends(OVER + FADES + 1.0)
    assert room.understood(WITH_ITS_WORD, OVER + FADES + 1.2) == TURN


def test_the_words_of_an_announcement_are_forgotten_once_its_echo_was_sorted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _when, room = announced(monkeypatch)
    room.begins(OVER + 0.2)
    room.ends(OVER + 0.8)
    assert room.understood(PIECE, OVER + 5.0) == ECHO
    assert not room.spoken.private_awaited
    # The next speech begins after its time: nothing of it is kept.
    room.begins(OVER + 5.5)
    assert room.spoken._private == [] and room.spoken._telling == set()


# A second conversation ------------------------------------------------------------------


def two_rooms(monkeypatch: pytest.MonkeyPatch) -> tuple[Seconds, PrivateSpeech, Room, Room]:
    when = Seconds(monkeypatch)
    return when, PrivateSpeech(), Room(when), Room(when)


def test_a_conversation_that_begins_during_an_announcement_knows_its_echo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    when, shared, desk, kitchen = two_rooms(monkeypatch)
    shared.join(desk.spoken)
    when.at(BEGAN)
    shared.began(desk.spoken, PRIVATE)
    # The PC app in the same room connects while the body is saying it.
    when.at(BEGAN + 0.5)
    shared.join(kitchen.spoken)
    assert kitchen.spoken.private and kitchen.spoken._private_until == math.inf
    assert kitchen.says(PIECE, BEGAN + 0.6) == ECHO
    when.at(OVER)
    shared.over(desk.spoken)
    assert kitchen.says(REST, OVER + FADES - 0.01) == ECHO
    assert kitchen.says(WITH_ITS_WORD, OVER + GONE + 0.01) == TURN


@pytest.mark.parametrize(("begins", "becomes"), [(OVER + FADES - 0.01, ECHO), (OVER + FADES + 0.01, TURN)])
def test_a_conversation_that_begins_right_after_an_announcement_counts_from_its_end(
    monkeypatch: pytest.MonkeyPatch, begins: float, becomes: str
) -> None:
    when, shared, desk, kitchen = two_rooms(monkeypatch)
    shared.join(desk.spoken)
    when.at(BEGAN)
    shared.began(desk.spoken, PRIVATE)
    when.at(OVER)
    shared.over(desk.spoken)
    # It joins a second later. The loudspeaker's last words can still reach its microphone.
    when.at(OVER + 1.0)
    shared.join(kitchen.spoken)
    assert kitchen.spoken.private
    assert kitchen.says(REST if becomes == ECHO else WITH_ITS_WORD, begins) == becomes


def test_a_conversation_that_begins_later_is_told_nothing_of_the_announcement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    when, shared, desk, kitchen = two_rooms(monkeypatch)
    shared.join(desk.spoken)
    when.at(BEGAN)
    shared.began(desk.spoken, PRIVATE)
    when.at(OVER)
    shared.over(desk.spoken)
    when.at(OVER + GONE)
    shared.join(kitchen.spoken)
    assert kitchen.spoken._private == [] and shared._texts == []
    assert kitchen.says(WITH_ITS_WORD, OVER + GONE + 0.1) == TURN


def test_a_conversation_that_ends_in_the_middle_of_its_announcement_ends_it_for_everyone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    when, shared, desk, kitchen = two_rooms(monkeypatch)
    leave = shared.join(desk.spoken)
    shared.join(kitchen.spoken)
    when.at(BEGAN)
    shared.began(desk.spoken, PRIVATE)
    # The body loses its connection in the middle of the sentence.
    when.at(BEGAN + 0.4)
    leave()
    assert kitchen.spoken._private_until == BEGAN + 0.4 + FADES
    assert kitchen.says(PIECE, BEGAN + 0.4 + FADES - 0.01) == ECHO
    assert kitchen.says(WITH_ITS_WORD, BEGAN + 0.4 + GONE + 0.01) == TURN


def test_a_conversation_without_an_announcement_that_ends_does_not_move_the_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    when, shared, desk, kitchen = two_rooms(monkeypatch)
    shared.join(desk.spoken)
    leave = shared.join(kitchen.spoken)
    when.at(BEGAN)
    shared.began(desk.spoken, PRIVATE)
    when.at(OVER)
    shared.over(desk.spoken)
    # Another conversation ends a second later, and one more begins.
    when.at(OVER + 1.0)
    leave()
    third = Room(when)
    shared.join(third.spoken)
    assert desk.spoken._private_until == third.spoken._private_until == OVER + FADES


# When an announcement begins and ends -----------------------------------------------------


@pytest.mark.parametrize("end", ["played", "hushed", "interrupted", "given up", "closing"])
def test_an_announcement_is_reported_before_its_audio_and_always_ends(
    monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    """Whatever stops an announcement, and however soon: every conversation's time for its echo
    begins before a sound of it is let go, and runs out afterwards."""
    when, shared, desk, kitchen = two_rooms(monkeypatch)
    shared.join(desk.spoken)
    shared.join(kitchen.spoken)
    announcements = Announcements()
    announcements.cutter = lambda: None
    order: list[str] = []

    def began(text: str) -> None:
        order.append("began")
        shared.began(desk.spoken, text)

    def over() -> None:
        order.append("over")
        shared.over(desk.spoken)

    announcements.on_begin, announcements.on_over = began, over

    async def run() -> None:
        async def queue(_frame: Frame) -> None:
            return None

        saying = asyncio.ensure_future(announcements.say(PRIVATE, lambda: True, queue))
        await asyncio.sleep(0)
        number = next(iter(announcements._waiting))
        assert announcements.synthesise(number) and announcements.ready(number, 1.0)
        assert not desk.spoken.private and order == []
        when.at(BEGAN)
        # The hold asks right at the audio output. Only after the answer it lets the audio go.
        assert announcements.play(number, 1.0) == PRIVATE
        assert order == ["began"] and kitchen.spoken._private_until == math.inf
        if end == "played":
            announcements.played(number, 1.0)
        elif end == "hushed":
            announcements.hush()
        elif end == "interrupted":
            # Before any of its audio went on: the stop arrives right behind the answer.
            announcements.interrupted()
        elif end == "given up":
            saying.cancel()
        else:
            announcements.closing()
            assert order == ["began"]  # It is still played to its end.
            announcements.played(number, 1.0)
        await asyncio.gather(saying, return_exceptions=True)

    asyncio.run(run())
    assert order == ["began", "over"]
    assert desk.spoken._private_until == kitchen.spoken._private_until == BEGAN + FADES
    assert desk.says(WITH_ITS_WORD, BEGAN + GONE + 0.01) == TURN
    assert kitchen.says(WITH_ITS_WORD, BEGAN + GONE + 1.0) == TURN


# Speech recognition ------------------------------------------------------------------------


class _SlowWhisper:
    """Stands in for the Whisper model: it takes until the test lets it go on."""

    def __init__(self) -> None:
        self.working = threading.Event()
        self.go_on = threading.Event()

    def transcribe(self, _samples: Any, **_options: Any) -> tuple[list[Any], None]:
        self.working.set()
        assert self.go_on.wait(10)
        return [SimpleNamespace(text=PIECE, no_speech_prob=0.0)], None


class _Behind(FrameProcessor):
    """Notes what speech recognition passes on, in order."""

    def __init__(self) -> None:
        super().__init__()
        self.got: list[Frame] = []

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        self.got.append(frame)
        await self.push_frame(frame, direction)


@pytest.mark.usefixtures("only_stand_in_models")
def test_audio_is_not_held_up_while_earlier_speech_is_being_understood(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Why the time counts from when speech begins: the voice detection, which sits behind speech
    recognition, hears later speech at once, however long a transcript takes."""
    model = _SlowWhisper()
    monkeypatch.setattr(models, "whisper_model", lambda *_options: model)

    async def run() -> None:
        stt = SharedWhisperSTTService(
            device="cpu",
            compute_type="int8",
            settings=SharedWhisperSTTService.Settings(model="stand-in", language="de", hotwords="Pebbo"),
        )
        behind = _Behind()
        worker = PipelineWorker(Pipeline([stt, behind]), params=PipelineParams(audio_in_sample_rate=16_000))
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)
        running = asyncio.create_task(runner.run())
        sound = np.full(1600, 3000, dtype=np.int16).tobytes()

        async def until(done: Any) -> None:
            async with asyncio.timeout(10):
                while not done():
                    await asyncio.sleep(0.005)

        def audio() -> int:
            return sum(isinstance(frame, InputAudioRawFrame) for frame in behind.got)

        def transcripts() -> list[str]:
            return [frame.text.strip() for frame in behind.got if isinstance(frame, TranscriptionFrame)]

        try:
            await until(lambda: any(isinstance(frame, StartFrame) for frame in behind.got))
            await worker.queue_frames(
                [
                    VADUserStartedSpeakingFrame(),
                    InputAudioRawFrame(sound, 16_000, 1),
                    VADUserStoppedSpeakingFrame(),
                ]
            )
            await until(model.working.is_set)
            # The model is at work on the first piece. What the microphone hears next passes at once.
            before = audio()
            await worker.queue_frames([InputAudioRawFrame(sound, 16_000, 1) for _ in range(5)])
            await until(lambda: audio() == before + 5)
            assert transcripts() == []
            model.go_on.set()
            await until(lambda: transcripts() == [PIECE])
        finally:
            model.go_on.set()
            await runner.cancel()
            await asyncio.wait([running], timeout=10)

    asyncio.run(run())
