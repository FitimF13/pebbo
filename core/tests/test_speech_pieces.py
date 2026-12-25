"""Speech that reaches the conversation in pieces, on the way the core really takes from audio.

A private announcement is echoed in pieces, a person pauses within a sentence, and the transcript
of a piece can come after later pieces were spoken. Whether a transcript is the last one for the
speech so far decides how long speech is compared with a private announcement (decision 123), and
how long a tool waits for a possible "Stopp". The scenes in ``test_captions.py`` and the cases in
``test_private_window.py`` hand that flag to the conversation themselves. Here it comes from where
it comes from in the running core: the microphone records synthetic tones, the pinned voice
detection decides where speech begins and ends, and the real ``SharedWhisperSTTService`` hands on
what a slow stand-in for Whisper made of each piece. Neither model is loaded.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from fake_ollama import fake_ollama
from loguru import logger
from pipecat.audio.vad.vad_analyzer import VADAnalyzer, VADParams
from pipecat.frames.frames import (
    Frame,
    InterimTranscriptionFrame,
    TranscriptionFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from test_captions import (
    ANSWER,
    ASKED,
    LOG,
    OTHER,
    THEIRS,
    captions_of,
    only_what_a_client_may_know,
    private_anywhere,
    private_in_the_log,
    reminded,
    wakes,
)
from test_turn_speakers import GUEST
from voice_stage import LIGHT, Stage

from pebbo.voice import models
from pebbo.voice.backchannel import BackchannelAwareTurnStartStrategy
from pebbo.voice.models import SharedWhisperSTTService
from pebbo.voice.speaker_tap import JOIN_SECONDS

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

_RATE = 16_000
# The two pieces the microphone gets of the announcement: its opening, then what it tells.
OPENING = "Sara ich soll dich erinnern"
TOLD = "Zimtstern Vorrat"
# A call that came into one transcript with a word of the announcement.
CALL_IN_THE_ECHO = "Zimtstern Hey Pebbo, wie spät ist es"
# A piece of the announcement to someone else.
OF_THE_OTHER = "Kardamom Kapseln Hey Pebbo"
FOR_LIGHT = "Mach bitte das Küchenlicht an"
STOP = "Stopp"


class _LoudIsSpeech(VADAnalyzer):
    """Stands in for the model of the voice detection: loud audio is speech.

    Everything else is the pinned detection: how long speech has to last to begin, how long a
    pause ends it, and the frames that say so.
    """

    def __init__(self, params: VADParams) -> None:
        super().__init__(params=params)

    def num_frames_required(self) -> int:
        return self.sample_rate // 100

    def voice_confidence(self, buffer: bytes) -> float:
        samples = np.frombuffer(buffer, dtype=np.int16).astype(np.float64)
        return 1.0 if float(np.sqrt(np.mean(samples**2))) > 1000 else 0.0


class Whisper:
    """Stands in for the Whisper model: the pitch of a piece says what was said in it.

    It is as slow as the test wants: a text that is held gets its transcript when the test lets
    it go on. A sound without a text gets no transcript, like noise.
    """

    def __init__(self) -> None:
        self._texts: list[str] = []
        self._held: dict[str, threading.Event] = {}
        # The texts of the pieces it began to work on, in order.
        self.working: list[str] = []

    def sound(self, who: int, text: str, seconds: float = 0.5) -> np.ndarray:
        """What the microphone records while ``who`` says the text."""
        if text not in self._texts:
            self._texts.append(text)
        return self._tone(who, 400 + 100 * self._texts.index(text), seconds)

    def noise(self, seconds: float = 0.5) -> np.ndarray:
        """Something the voice detection takes for speech and Whisper makes no words of."""
        return self._tone(GUEST, 300, seconds)

    @staticmethod
    def _tone(who: int, hz: int, seconds: float) -> np.ndarray:
        # The level says who speaks (see ``Voices``), the tone on top of it what they say.
        at = np.arange(int(_RATE * seconds)) / _RATE
        samples: np.ndarray = (who * 3277 + np.sin(2 * np.pi * hz * at) * 1200).astype(np.int16)
        return samples

    def hold(self, *texts: str) -> None:
        """The transcripts of these texts take until :meth:`go_on`."""
        for text in texts:
            self._held[text] = threading.Event()

    def go_on(self, text: str) -> None:
        self._held[text].set()

    def transcribe(self, audio: np.ndarray, **_options: Any) -> tuple[list[Any], None]:
        spectrum = np.abs(np.fft.rfft(audio - audio.mean()))
        pitches = np.fft.rfftfreq(len(audio), 1 / _RATE)
        spectrum[pitches < 250] = 0.0
        pitch = float(pitches[int(np.argmax(spectrum))])
        index = round((pitch - 400) / 100)
        known = 0 <= index < len(self._texts) and abs(pitch - 400 - 100 * index) < 20
        text = self._texts[index] if known else ""
        self.working.append(text)
        if text in self._held:
            assert self._held[text].wait(10)
        return ([SimpleNamespace(text=f" {text}", no_speech_prob=0.0)] if text else []), None

    def let_go(self) -> None:
        for held in self._held.values():
            held.set()


def silence(seconds: float = 0.4) -> np.ndarray:
    """A pause, long enough to end a piece of speech."""
    return np.zeros(int(_RATE * seconds), dtype=np.int16)


class Heard:
    """What reached the strategy that sorts transcripts, in order.

    ``begins`` and ``ends`` are the voice detection's, the rest is each transcript with whether
    speech recognition called it the last one for the speech so far.
    """

    def __init__(self) -> None:
        self.order: list[str | tuple[str, bool]] = []

    def transcripts(self) -> list[tuple[str, bool]]:
        return [entry for entry in self.order if isinstance(entry, tuple)]

    def note(self, frame: Frame) -> None:
        if isinstance(frame, VADUserStartedSpeakingFrame):
            self.order.append("begins")
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self.order.append("ends")
        elif isinstance(frame, TranscriptionFrame) and not isinstance(frame, InterimTranscriptionFrame):
            self.order.append((frame.text.strip(), frame.finalized))


class Ear:
    """A conversation that hears with the real speech recognition service and voice detection."""

    def __init__(self, stage: Stage, whisper: Whisper, heard: Heard) -> None:
        self.stage, self.whisper, self.heard = stage, whisper, heard
        self.service = SharedWhisperSTTService(
            device="cpu",
            compute_type="int8",
            settings=SharedWhisperSTTService.Settings(model="stand-in", language="de", hotwords="Pebbo"),
        )
        stage.detection = _LoudIsSpeech
        stage.recognition = lambda: self.service

    async def says(self, who: int, text: str, seconds: float = 0.5) -> None:
        """Someone says the text and pauses."""
        await self.stage.records(self.whisper.sound(who, text, seconds), silence())

    async def got(self, *order: str | tuple[str, bool]) -> None:
        """Wait until the strategy got exactly this, in this order."""
        try:
            await self.stage.until(lambda: self.heard.order == list(order))
        except AssertionError:
            raise AssertionError(f"the strategy got {self.heard.order}") from None


Scene = Any


def _hearing(monkeypatch: pytest.MonkeyPatch, *, wake: bool, beside: bool = False) -> Iterator[Any]:
    whisper, heard = Whisper(), Heard()
    monkeypatch.setattr(models, "whisper_model", lambda *_options: whisper)

    sort = BackchannelAwareTurnStartStrategy.process_frame

    async def sort_and_note(strategy: BackchannelAwareTurnStartStrategy, frame: Frame) -> None:
        heard.note(frame)
        await sort(strategy, frame)

    # The real strategy, which also notes what it gets.
    monkeypatch.setattr(BackchannelAwareTurnStartStrategy, "process_frame", sort_and_note)

    async def listen(stage: Stage, scene: Scene, *others: Stage) -> None:
        ear = Ear(stage, whisper, heard)
        try:
            async with stage.running(monkeypatch, awake=False):
                # A microphone is on all the time. The detection measures how loud it is over
                # the last moments, and takes nothing for speech before it has those.
                await stage.records(silence(0.5))
                heard.order.clear()
                await scene(ear, *others)
                only_what_a_client_may_know(stage)
        finally:
            whisper.let_go()

    def play(scene: Scene) -> None:
        async def run() -> None:
            with fake_ollama(lambda _kind, _body: {}) as ollama:
                if beside:
                    # The desk is told what it hears. The second PC app hears the desk by ear.
                    desk = Stage(ollama, wake=wake)
                    async with desk.running(monkeypatch):
                        stage = Stage(ollama, wake=wake, beside=desk)
                        await listen(stage, scene, desk)
                    assert private_anywhere(desk) == []
                else:
                    stage = Stage(ollama, wake=wake)
                    await listen(stage, scene)
                assert private_anywhere(stage) == []
                assert LOG and private_in_the_log() == []

        asyncio.run(run())

    LOG.clear()
    THEIRS.clear()
    sink = logger.add(lambda line: LOG.append(str(line)), level="TRACE", format="{name} {message}")
    yield play
    logger.remove(sink)


@pytest.fixture
def awake(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """A conversation at the PC app that needs no wake phrase."""
    yield from _hearing(monkeypatch, wake=False)


@pytest.fixture
def asleep(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """A conversation at the PC app in which nobody has woken Pebbo yet."""
    yield from _hearing(monkeypatch, wake=True)


@pytest.fixture(params=[True, False], ids=["asleep", "no wake phrase"])
def beside(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """A second PC app that hears the desk, asleep or in a conversation that needs no wake phrase."""
    yield from _hearing(monkeypatch, wake=request.param, beside=True)


# What speech recognition says about each transcript ----------------------------------------


def test_the_first_of_two_pieces_that_ended_before_any_transcript_is_not_called_the_last(awake: Any) -> None:
    async def scene(ear: Ear) -> None:
        stage, whisper = ear.stage, ear.whisper
        since, answered = len(stage.sent), len(stage.seen)
        whisper.hold(OPENING, TOLD)
        said = await reminded(stage, 1.5)
        # The microphone hears the announcement in two pieces. Speech recognition is slow.
        await ear.says(GUEST, OPENING)
        assert await said == "lost"
        await ear.says(GUEST, TOLD)
        await ear.got("begins", "ends", "begins", "ends")
        whisper.go_on(OPENING)
        await ear.got("begins", "ends", "begins", "ends", (OPENING, False))
        # So the second piece is still compared with the announcement.
        assert stage.spoken.private_awaited
        whisper.go_on(TOLD)
        await ear.got("begins", "ends", "begins", "ends", (OPENING, False), (TOLD, True))
        await stage.silence()
        assert not stage.spoken.private_awaited
        assert captions_of(stage, since) == [] and len(stage.seen) == answered

    awake(scene)


def test_a_transcript_that_comes_while_the_next_piece_is_spoken_is_not_called_the_last(awake: Any) -> None:
    async def scene(ear: Ear) -> None:
        stage, whisper = ear.stage, ear.whisper
        since, answered = len(stage.sent), len(stage.seen)
        whisper.hold(OPENING, TOLD)
        said = await reminded(stage, 1.5)
        await ear.says(GUEST, OPENING)
        assert await said == "lost"
        speaking = asyncio.create_task(ear.says(GUEST, TOLD, 1.5))
        await ear.got("begins", "ends", "begins")
        whisper.go_on(OPENING)
        await ear.got("begins", "ends", "begins", (OPENING, False))
        assert stage.spoken.private_awaited
        await speaking
        whisper.go_on(TOLD)
        await ear.got("begins", "ends", "begins", (OPENING, False), "ends", (TOLD, True))
        await stage.silence()
        assert not stage.spoken.private_awaited
        assert captions_of(stage, since) == [] and len(stage.seen) == answered

    awake(scene)


@pytest.mark.parametrize("whole", [False, True], ids=["by its beginning", "by all of it"])
@pytest.mark.parametrize("second", [TOLD, CALL_IN_THE_ECHO], ids=["echo", "echo with a call"])
@pytest.mark.parametrize("sleeps", [False, True], ids=["awake", "asleep"])
def test_the_next_piece_overtakes_a_transcript_that_was_marked_as_the_last(
    request: pytest.FixtureRequest, sleeps: bool, second: str, whole: bool
) -> None:
    """The pinned service marks a transcript when it sends it. Until the conversation handles it,
    someone can begin or even finish another piece, and the mark is out of date."""

    async def scene(ear: Ear) -> None:
        stage = ear.stage
        since = len(stage.sent)
        marked, release = asyncio.Event(), asyncio.Event()
        flags: list[bool] = []

        async def hold_first(_service: SharedWhisperSTTService, frame: Frame) -> None:
            if isinstance(frame, TranscriptionFrame):
                flags.append(frame.finalized)
                if len(flags) == 1:
                    marked.set()
                    await asyncio.wait_for(release.wait(), 8)

        ear.service.add_event_handler("on_before_push_frame", hold_first)
        said = await reminded(stage, 1.5)
        await ear.says(GUEST, OPENING)
        assert await said == "lost"
        await asyncio.wait_for(marked.wait(), 5)
        assert flags == [True]
        await stage.records(ear.whisper.sound(GUEST, second), silence() if whole else silence(0.0))
        await ear.got("begins", "ends", "begins", *(["ends"] if whole else []))
        release.set()
        await stage.until(lambda: len(ear.heard.transcripts()) >= 1)
        if not whole:
            await stage.records(silence())
        await stage.until(lambda: len(ear.heard.transcripts()) == 2)
        await stage.silence()
        # Both left the service as the last one. The first was none any more when it was handled.
        assert flags == [True, True]
        assert ear.heard.transcripts() == [(OPENING, False), (second, True)]
        assert not stage.spoken.private_awaited
        assert "awake" not in wakes(stage, since)
        assert captions_of(stage, since) == [] and stage.seen == [] and stage.turns() == []

    request.getfixturevalue("asleep" if sleeps else "awake")(scene)


@pytest.mark.parametrize("sleeps", [False, True], ids=["awake", "asleep"])
def test_a_transcript_that_comes_after_a_long_silence_is_known_by_its_speech(
    request: pytest.FixtureRequest, sleeps: bool
) -> None:
    async def scene(ear: Ear) -> None:
        stage, whisper = ear.stage, ear.whisper
        since = len(stage.sent)
        whisper.hold(CALL_IN_THE_ECHO)
        said = await reminded(stage, 6.0)
        await ear.says(GUEST, CALL_IN_THE_ECHO)
        assert await said == "lost"
        await ear.got("begins", "ends")
        # The next speech begins after the pause that ends the comparison for what is said later.
        stage.clock.stop()
        await stage.clock.advance(JOIN_SECONDS + 0.1)
        await stage.records(whisper.noise(), silence())
        await ear.got("begins", "ends", "begins", "ends")
        assert not stage.spoken.private_awaited
        whisper.go_on(CALL_IN_THE_ECHO)
        await ear.got("begins", "ends", "begins", "ends", (CALL_IN_THE_ECHO, False))
        await stage.silence()
        assert "awake" not in wakes(stage, since)
        assert captions_of(stage, since) == [] and stage.seen == [] and stage.turns() == []

    request.getfixturevalue("asleep" if sleeps else "awake")(scene)


# Pieces without a transcript ---------------------------------------------------------------


def test_after_a_last_piece_without_a_transcript_speech_stays_compared_with_the_announcement(
    awake: Any,
) -> None:
    async def scene(ear: Ear) -> None:
        stage, whisper = ear.stage, ear.whisper
        since, answered = len(stage.sent), len(stage.seen)
        whisper.hold(OPENING)
        said = await reminded(stage, 1.5)
        await ear.says(GUEST, OPENING)
        assert await said == "lost"
        # Whisper makes no words of the rest of the echo.
        await stage.records(whisper.noise(), silence())
        await ear.got("begins", "ends", "begins", "ends")
        whisper.go_on(OPENING)
        await ear.got("begins", "ends", "begins", "ends", (OPENING, False))
        await stage.until(lambda: whisper.working == [OPENING, ""])
        await stage.silence()
        # Nothing ever says that the last piece is understood.
        assert stage.spoken.private_awaited
        assert captions_of(stage, since) == [] and len(stage.seen) == answered
        # An ordinary request right after it is taken up as ever, and with it that is over.
        stage.answer = ANSWER
        await ear.says(stage.sara.id, ASKED, 1.2)
        await stage.until(lambda: ANSWER in stage.played)
        await stage.silence()
        assert captions_of(stage, since) == [("heard", ASKED), ("says", ANSWER)]
        assert ear.heard.transcripts() == [(OPENING, False), (ASKED, True)]
        assert not stage.spoken.private_awaited

    awake(scene)


def test_a_piece_after_one_without_a_transcript_is_called_the_last(awake: Any) -> None:
    async def scene(ear: Ear) -> None:
        stage, whisper = ear.stage, ear.whisper
        since, answered, lost = len(stage.sent), len(stage.seen), stage.floor.lost
        whisper.hold(TOLD)
        said = await reminded(stage, 1.5)
        await stage.records(whisper.noise(), silence())
        assert await said == "lost"
        await ear.says(GUEST, TOLD)
        await ear.got("begins", "ends", "begins", "ends")
        whisper.go_on(TOLD)
        await ear.got("begins", "ends", "begins", "ends", (TOLD, True))
        await stage.silence()
        assert not stage.spoken.private_awaited
        assert captions_of(stage, since) == [] and len(stage.seen) == answered
        # What the first piece was is never known. It may have been a stop.
        assert stage.floor.lost == lost + 1 and not stage.floor.open

    awake(scene)


# A stop or a call in the second piece ------------------------------------------------------


@pytest.mark.parametrize(("second", "lit"), [(STOP, 0), ("Mhm", 1)], ids=["a stop", "a murmur"])
def test_an_action_waits_for_the_transcript_of_the_second_piece(awake: Any, second: str, lit: int) -> None:
    async def scene(ear: Ear) -> None:
        stage, whisper = ear.stage, ear.whisper
        stage.does(LIGHT)
        release = stage.hold("consent")
        await ear.says(stage.sara.id, FOR_LIGHT, 1.2)
        await stage.while_thinking("consent")
        await stage.until(lambda: "Mach ich!" in stage.played and not stage.speaking)
        # Sara says two more things while Pebbo still thinks about it. Both are understood late.
        ear.heard.order.clear()
        whisper.hold("Hm", second)
        await ear.says(stage.sara.id, "Hm")
        await ear.says(stage.sara.id, second)
        await ear.got("begins", "ends", "begins", "ends")
        release.set()
        whisper.go_on("Hm")
        await ear.got("begins", "ends", "begins", "ends", ("Hm", False))
        # The first transcript does not let the action go: the second piece may be a stop.
        await asyncio.sleep(0.4)
        assert stage.lit() == 0 and stage.floor.open
        whisper.go_on(second)
        await ear.got("begins", "ends", "begins", "ends", ("Hm", False), (second, True))
        await stage.silence()
        assert stage.lit() == lit

    awake(scene)


def test_a_call_in_the_second_piece_of_an_echo_does_not_wake_a_sleeping_pebbo(asleep: Any) -> None:
    async def scene(ear: Ear) -> None:
        stage, whisper = ear.stage, ear.whisper
        since = len(stage.sent)
        whisper.hold(OPENING, CALL_IN_THE_ECHO)
        said = await reminded(stage, 1.5)
        await ear.says(GUEST, OPENING)
        assert await said == "lost"
        await ear.says(GUEST, CALL_IN_THE_ECHO)
        await ear.got("begins", "ends", "begins", "ends")
        whisper.go_on(OPENING)
        await ear.got("begins", "ends", "begins", "ends", (OPENING, False))
        whisper.go_on(CALL_IN_THE_ECHO)
        await ear.got("begins", "ends", "begins", "ends", (OPENING, False), (CALL_IN_THE_ECHO, True))
        await stage.silence()
        assert "awake" not in wakes(stage) and captions_of(stage, since) == []
        assert stage.seen == [] and stage.turns() == [] and stage.played == []
        # Once the echo has faded, a call wakes Pebbo as ever.
        await stage.faded()
        stage.answer = ANSWER
        await ear.says(stage.sara.id, f"Hey Pebbo, {ASKED}", 1.2)
        await stage.until(lambda: ANSWER in stage.played)
        await stage.silence()
        assert wakes(stage) == ["asleep", "awake"]
        assert captions_of(stage, since) == [("heard", f"Hey Pebbo, {ASKED}"), ("says", ANSWER)]

    asleep(scene)


# Another device, and more than one announcement --------------------------------------------


def test_a_second_device_hears_two_pieces_of_the_echo_before_the_first_transcript(beside: Any) -> None:
    async def scene(ear: Ear, desk: Stage) -> None:
        kitchen, whisper = ear.stage, ear.whisper
        since = len(kitchen.sent)
        whisper.hold(OPENING, CALL_IN_THE_ECHO)
        said = await reminded(desk, 1.5)
        # The kitchen's microphone hears the desk's loudspeaker, and someone there calls Pebbo.
        await ear.says(GUEST, OPENING)
        assert await said == "lost"
        await ear.says(GUEST, CALL_IN_THE_ECHO)
        await ear.got("begins", "ends", "begins", "ends")
        whisper.go_on(OPENING)
        whisper.go_on(CALL_IN_THE_ECHO)
        await ear.got("begins", "ends", "begins", "ends", (OPENING, False), (CALL_IN_THE_ECHO, True))
        await kitchen.silence()
        assert "awake" not in wakes(kitchen, since) and captions_of(kitchen, since) == []
        assert kitchen.seen == [] and kitchen.played == []

    beside(scene)


def test_pieces_of_two_announcements_are_both_known_when_their_transcripts_come(beside: Any) -> None:
    async def scene(ear: Ear, desk: Stage) -> None:
        kitchen, whisper = ear.stage, ear.whisper
        since = len(kitchen.sent)
        whisper.hold(TOLD, OF_THE_OTHER)
        said = await reminded(desk, 1.5)
        await ear.says(GUEST, TOLD)
        assert await said == "lost"
        # The desk says the next one, to someone else, before the kitchen has understood the first.
        said = await reminded(desk, 1.5, OTHER)
        await ear.says(GUEST, OF_THE_OTHER)
        assert await said == "lost"
        await ear.got("begins", "ends", "begins", "ends")
        whisper.go_on(TOLD)
        whisper.go_on(OF_THE_OTHER)
        await ear.got("begins", "ends", "begins", "ends", (TOLD, False), (OF_THE_OTHER, True))
        await kitchen.silence()
        assert "awake" not in wakes(kitchen, since) and captions_of(kitchen, since) == []
        assert kitchen.seen == [] and kitchen.played == []

    beside(scene)
