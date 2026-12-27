"""Private reminders reach the right person: by voice only when it is safe, otherwise by phone.

Time is a fake clock. Voices go through the real speaker tap and conversation state, with a
stand-in for the voice model. What Pebbo says goes through the real gate and playback receipt
of a conversation, with a loudspeaker the test controls. Phones use the real HTTP API. People,
phones and reminders are synthetic.
"""

import asyncio
import logging
import sqlite3
import sys
import threading
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from clients import local_client
from consents import known_by_voice
from fastapi.testclient import TestClient
from loguru import logger
from number_reuse import give_numbers_again
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    CancelFrame,
    ErrorFrame,
    Frame,
    InputAudioRawFrame,
    InterruptionFrame,
    OutputAudioRawFrame,
    OutputTransportMessageFrame,
    OutputTransportMessageUrgentFrame,
    StartFrame,
    TextFrame,
    TTSAudioRawFrame,
    TTSSpeakFrame,
    TTSTextFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMAssistantAggregator
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.settings import TTSSettings
from pipecat.services.tts_service import TTSService
from pipecat.transcriptions.language import Language
from pipecat.transports.base_transport import TransportParams
from pipecat.utils.text.base_text_aggregator import TextType
from pipecat.workers.runner import WorkerRunner
from starlette.requests import Request

from pebbo import phones
from pebbo.app import create_app
from pebbo.delivery import Delivery, NotPaired, OutboxEvent, Reach, ReachOf, Said, delivery_for, use_delivery
from pebbo.delivery.book import SCHEMA as BOOK_SCHEMA
from pebbo.delivery.book import DeliveryBook, DeliverySettings, SpeechPermit
from pebbo.delivery.reach import local_reach
from pebbo.delivery.router import SAY_SECONDS
from pebbo.delivery.whereabouts import APP_SECONDS, IDENTIFY_SECONDS, SPEAKING_SECONDS, Whereabouts
from pebbo.logs import configure_logging, keep_out_of_logs
from pebbo.people.speaker import MIN_SECONDS, SAMPLE_RATE, Identification
from pebbo.reminders import ReminderScheduler
from pebbo.store import Person, Reminder, Store
from pebbo.voice.announce import (
    AnnouncementEndFrame,
    AnnouncementGate,
    AnnouncementHold,
    AnnouncementProbeFrame,
    Announcements,
    AnnouncementStartFrame,
    GuardedOutput,
    PlaybackReceipt,
    private_speech_path,
)
from pebbo.voice.honesty import HonestSpeech
from pebbo.voice.session import ConversationState
from pebbo.voice.speaker_tap import SpeakerTap
from pebbo.voice.summary import keep_summary
from pebbo.voice_consent import AGREED_TO

ZONE = ZoneInfo("Europe/Zurich")
MINUTE = 60.0
HOUR = 3600.0
DOWN = FrameDirection.DOWNSTREAM

# Voices the stand-in for the voice model tells apart by the loudness of the audio.
GUEST = 90  # clearly nobody Pebbo knows
UNSURE = 80  # too close to a known voice to be someone else for sure
BROKEN = 70  # the model fails on it
Who = Person | int


def moment(month: int, day: int, hour: int, minute: int = 0, *, fold: int = 0) -> float:
    return datetime(2027, month, day, hour, minute, tzinfo=ZONE, fold=fold).timestamp()


NOON = moment(1, 13, 12)


class Clock:
    """The time of a test. It moves only when the test says so."""

    def __init__(self, at: float = NOON) -> None:
        self.at = at

    def __call__(self) -> float:
        return self.at

    def advance(self, seconds: float) -> None:
        self.at += seconds


class Voices:
    """Stands in for the voice model.

    The loudness of synthetic audio says who speaks. Audio of several people sounds like the
    one who spoke first, which is the mistake the real model can make with mixed audio.
    """

    def __init__(self) -> None:
        # Set to make every identification wait until the test lets it finish.
        self.hold: threading.Event | None = None

    def identify(self, samples: np.ndarray) -> Identification | None:
        if self.hold is not None:
            self.hold.wait(5)
        if len(samples) < SAMPLE_RATE * MIN_SECONDS:
            return None
        level = round(float(samples[0]) * 100)
        embedding = np.zeros(4, dtype=np.float32)
        if level == BROKEN:
            raise RuntimeError("The voice model failed.")
        if level == GUEST:
            return Identification(None, 0.2, embedding)
        if level == UNSURE:
            return Identification(None, 0.5, embedding)
        return Identification(level, 0.9, embedding)

    def learn(self, _person: Person, _embedding: np.ndarray) -> None:
        return None


async def _nowhere(frame: Frame, direction: FrameDirection = DOWN) -> None:
    return None


class Desk:
    """A PC app or body in one room, wired like a real conversation but without a pipeline.

    Speech goes through the real speaker tap into the conversation state. What Pebbo says
    goes through the real announcement gate, a voice that makes two pieces of audio, the real
    hold, a loudspeaker the test controls, and the real playback receipt. The tests further
    down run the same parts inside a real pipeline.
    """

    def __init__(self, home: "Home", name: str) -> None:
        self.home, self.name = home, name
        self.state = ConversationState(home.store, home.voices)  # type: ignore[arg-type]
        self.source = self.state.voice_source
        self.tap = SpeakerTap(self.state, enable_direct_mode=True)
        self.announcements = Announcements()
        self.gate = AnnouncementGate(self.announcements, enable_direct_mode=True)
        self.hold = AnnouncementHold(self.announcements, self._played, enable_direct_mode=True)
        self.receipt = PlaybackReceipt(self.announcements, enable_direct_mode=True)
        self.announcements.cutter = self._cut
        self.tap.push_frame = _nowhere  # type: ignore[method-assign]
        self.gate.push_frame = self._synthesis  # type: ignore[method-assign]
        self.hold.push_frame = self._output  # type: ignore[method-assign]
        self.receipt.push_frame = self._behind_the_output  # type: ignore[method-assign]
        # plays: to the end. cut: someone interrupts it. silent: speech synthesis gives no
        # audio. stuck: the body takes nothing any more. gone: the connection fails at once.
        self.loudspeaker: Literal["plays", "cut", "silent", "stuck", "gone"] = "plays"
        # Happens once, after the first piece of a private announcement was played.
        self.meanwhile: Callable[[], Awaitable[None]] | None = None
        # Pebbo is saying something else, such as an answer, and what waits behind it.
        self._speaking = False
        self._behind: Frame | None = None
        self._stopped = False
        home.delivery.router.connect(self.announce, self.source)
        home.delivery.whereabouts.subscribe(self.announcements.hush)

    # What Pebbo says ---------------------------------------------------------

    async def announce(self, text: str, allowed: Callable[[], bool]) -> Said:
        """What ``run_conversation`` gives the scheduler for private announcements."""
        if self.loudspeaker == "gone":
            raise RuntimeError("The connection is gone.")

        async def queue(frame: Frame) -> None:
            await self.gate.process_frame(frame, DOWN)

        return await self.announcements.say(text, allowed, queue)

    async def _synthesis(self, frame: Frame, direction: FrameDirection = DOWN) -> None:
        """Speech synthesis: it keeps the marks in order with the audio it makes."""
        if isinstance(frame, (AnnouncementStartFrame, AnnouncementEndFrame)):
            await self.hold.process_frame(frame, DOWN)
        elif isinstance(frame, TTSSpeakFrame):
            # Whatever Pebbo says to one person only stays out of the model's context.
            assert frame.append_to_context is False
            for part in [TTSTextFrame(frame.text, TextType.SENTENCE), _tone(), _tone()]:
                if self.loudspeaker != "silent" or isinstance(part, TTSTextFrame):
                    await self.hold.process_frame(part, DOWN)

    async def _output(self, frame: Frame, direction: FrameDirection = DOWN) -> None:
        """The audio output: one thing after the other, and nothing once it was stopped."""
        # The text of a private announcement never gets as far as the output.
        assert not isinstance(frame, TextFrame)
        if isinstance(frame, AnnouncementProbeFrame):
            if self.loudspeaker == "stuck" or self._speaking:
                self._behind = frame
            else:
                await self.receipt.process_frame(frame, DOWN)
            return
        if isinstance(frame, AnnouncementStartFrame):
            self._stopped = False
        if self._stopped:
            return
        await self.receipt.process_frame(frame, DOWN)
        if isinstance(frame, TTSAudioRawFrame):
            if self.loudspeaker == "cut":
                await self.interrupt()
            meanwhile, self.meanwhile = self.meanwhile, None
            if meanwhile is not None:
                await meanwhile()

    async def _behind_the_output(self, frame: Frame, direction: FrameDirection = DOWN) -> None:
        if isinstance(frame, AnnouncementProbeFrame) and direction == FrameDirection.UPSTREAM:
            await self.hold.process_frame(frame, direction)

    async def _played(self, text: str) -> None:
        self.home.said.append((self.name, text))

    def _cut(self) -> None:
        """What was not handed to the body yet is dropped."""
        self._stopped = True

    async def interrupt(self) -> None:
        """Someone talks over Pebbo: the pipeline drops what was not played yet."""
        self._stopped, self._behind = True, None
        for processor in (self.gate, self.hold, self.receipt):
            await processor.process_frame(InterruptionFrame(), DOWN)

    async def pebbo_speaks(self, speaking: bool) -> None:
        """Pebbo starts or stops saying something else, such as an answer."""
        self._speaking = speaking
        frame = BotStartedSpeakingFrame() if speaking else BotStoppedSpeakingFrame()
        await self.tap.process_frame(frame, FrameDirection.UPSTREAM)
        behind, self._behind = self._behind, None
        if not speaking and behind is not None and self.loudspeaker != "stuck":
            # Whatever waited behind the answer is next at the loudspeaker now.
            await self.receipt.process_frame(behind, DOWN)

    # What Pebbo hears --------------------------------------------------------

    async def begin(self) -> None:
        await self.tap.process_frame(VADUserStartedSpeakingFrame(), DOWN)

    async def sound(self, who: Who, seconds: float = 2.0) -> None:
        await self.tap.process_frame(_speech(who, seconds), DOWN)

    async def end(self, *, wait: bool = True) -> None:
        await self.tap.process_frame(VADUserStoppedSpeakingFrame(), DOWN)
        if wait:
            await self.identified()

    async def identified(self) -> None:
        """Wait for the running speaker identification, also when it fails."""
        pending = self.state._pending
        if pending is not None:
            await asyncio.wait([pending])

    async def say(self, who: Who, seconds: float = 2.0) -> None:
        """One stretch of speech from its first sound to the finished identification."""
        await self.begin()
        await self.sound(who, seconds)
        await self.end()

    async def hang_up(self, frame: Frame | None = None) -> None:
        """The client disconnects and the pipeline is cancelled."""
        self.home.delivery.router.disconnect(self.announce)
        for processor in (self.tap, self.gate, self.hold, self.receipt):
            await processor.process_frame(frame or CancelFrame(), DOWN)


def _tone(value: int = 1, seconds: float = 0.1) -> TTSAudioRawFrame:
    samples = np.full(int(SAMPLE_RATE * seconds), value, dtype=np.int16)
    return TTSAudioRawFrame(audio=samples.tobytes(), sample_rate=SAMPLE_RATE, num_channels=1)


def _speech(who: Who, seconds: float = 2.0) -> InputAudioRawFrame:
    level = who.id if isinstance(who, Person) else who
    samples = np.full(int(SAMPLE_RATE * seconds), level * 327, dtype=np.int16)
    return InputAudioRawFrame(audio=samples.tobytes(), sample_rate=SAMPLE_RATE, num_channels=1)


@pytest.fixture(autouse=True)
def settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PEBBO_TIMEZONE", "Europe/Zurich")
    monkeypatch.setenv("PEBBO_QUIET_HOURS", "22:00-07:00")
    monkeypatch.delenv("PEBBO_PRESENCE_NEAR_MINUTES", raising=False)
    monkeypatch.delenv("PEBBO_PRESENCE_AWAY_MINUTES", raising=False)
    monkeypatch.setenv("PEBBO_HOST", "0.0.0.0")  # noqa: S104 - only read, nothing binds
    monkeypatch.delenv("PEBBO_APP_ADDRESS", raising=False)
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])


class Home:
    """One Pebbo instance with two people, a fake clock and desks that record what they say."""

    def __init__(
        self,
        path: Path | str = ":memory:",
        at: float = NOON,
        clock: Clock | None = None,
        reach_of: ReachOf = local_reach,
    ) -> None:
        self.clock = clock or Clock(at)
        self.store = Store(path)
        self.delivery = use_delivery(self.store, Delivery(self.store, self.clock, reach_of=reach_of))
        self.voices = Voices()
        # Every announcement of which at least the first word reached a loudspeaker.
        self.said: list[tuple[str, str]] = []
        people = {person.name: person for person in self.store.people()}
        self.sara = people.get("Sara") or self.store.add_person("Sara", "owner")
        self.alex = people.get("Alex") or self.store.add_person("Alex", "adult")
        for person in (self.sara, self.alex):
            if not person.voice_samples:
                self.enrol(person)

    def enrol(self, person: Person) -> None:
        known_by_voice(self.store, person, np.eye(4, dtype=np.float32)[person.id])

    def desk(self, name: str = "desk") -> Desk:
        return Desk(self, name)

    def hear(self, desk: Desk, who: Who, seconds: float = 2.0) -> None:
        """Someone says a sentence at a desk, and the identification finishes."""
        asyncio.run(desk.say(who, seconds))

    def remind(
        self, person: Person, text: str = "Tee", *, after: float = 0.0, urgent: bool = False
    ) -> Reminder:
        reminder = self.store.add_reminder(person.id, text, self.clock() + after)
        if urgent:
            assert self.delivery.book.set_urgent(reminder.id, True)
        return reminder

    async def round(self) -> list[tuple[str, str | None]]:
        """One round of the router, time for the loudspeakers to report, and the next round."""
        steps = list(await self.delivery.router.run())
        for _ in range(20):
            await asyncio.sleep(0)
        steps += await self.delivery.router.run()
        return [(step.kind, step.reason) for step in steps]

    def run(self) -> list[tuple[str, str | None]]:
        return asyncio.run(self.round())

    def place(self, person: Person) -> str:
        return self.delivery.assess(person.id).place

    def outbox(self, person: Person) -> list[str]:
        return [item.text for item in self.delivery.book.outbox(person.id)]

    def status(self, reminder: Reminder) -> str:
        stored = self.store.reminder_by_id(reminder.id)
        assert stored is not None
        return stored.status


def scene[T](play: Callable[[], Awaitable[T]]) -> T:
    """Run a test that needs one event loop from start to end."""

    async def main() -> T:
        return await play()

    return asyncio.run(main())


# Where someone is -----------------------------------------------------------


def test_a_recognised_voice_is_near_then_home_then_unknown() -> None:
    home = Home()
    desk = home.desk()
    assert home.place(home.sara) == "unknown"

    home.hear(desk, home.sara)
    assert home.delivery.assess(home.sara.id).source is desk.source
    assert home.place(home.sara) == "near" and home.place(home.alex) == "unknown"

    home.clock.advance(10 * MINUTE + 1)
    assert home.place(home.sara) == "home"
    assert home.delivery.assess(home.sara.id).source is None
    home.clock.advance(50 * MINUTE)
    assert home.place(home.sara) == "unknown"


def test_the_near_time_can_be_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PEBBO_PRESENCE_NEAR_MINUTES", "2")
    home = Home()
    home.hear(home.desk(), home.sara)
    home.clock.advance(2 * MINUTE - 1)
    assert home.place(home.sara) == "near"
    home.clock.advance(2)
    assert home.place(home.sara) == "home"
    monkeypatch.setenv("PEBBO_PRESENCE_NEAR_MINUTES", "viel")
    assert Whereabouts().near_after == 10 * MINUTE


def test_speech_blocks_from_its_first_sound_on_every_body() -> None:
    home = Home()
    desk, kitchen = home.desk("desk"), home.desk("kitchen")
    home.hear(desk, home.sara)
    home.remind(home.sara)

    async def play() -> None:
        # Someone starts a long sentence in the kitchen. Nobody knows yet who it is.
        await kitchen.begin()
        await kitchen.sound(GUEST, 1.0)
        assert home.place(home.sara) == "home"
        assert await home.round() == [("queued", "others_present")]
        # However long the sentence gets, nothing is waited out while it is being spoken.
        home.clock.advance(IDENTIFY_SECONDS + 30)
        await kitchen.sound(GUEST, 1.0)
        assert home.place(home.sara) == "home"
        await kitchen.end()
        assert home.place(home.sara) == "home"

    scene(play)
    assert home.said == [] and home.outbox(home.sara) == ["Tee"]


@pytest.mark.parametrize(
    ("voice", "seconds"),
    [
        (GUEST, 2.0),  # clearly someone else
        (GUEST, 0.5),  # a guest's short "Hallo"
        (UNSURE, 4.0),  # a long sentence that might be someone else
        (BROKEN, 2.0),  # the voice model fails
        (1, 0.5),  # the person's own "ok", too short to tell
    ],
)
def test_speech_nobody_can_place_blocks_also_after_the_persons_next_sentence(
    voice: int, seconds: float
) -> None:
    home = Home()
    desk = home.desk()
    assert home.sara.id == 1
    home.hear(desk, home.sara)
    home.hear(desk, voice, seconds)
    # Sara's next clear sentence does not prove that the other voice has left.
    home.hear(desk, home.sara)
    assert home.place(home.sara) == "home"
    home.remind(home.sara, "Erste")
    assert home.run() == [("queued", "others_present")] and home.said == []

    home.clock.advance(10 * MINUTE + 1)
    home.hear(desk, home.sara)
    assert home.place(home.sara) == "near"
    home.remind(home.sara, "Zweite")
    assert ("spoken", None) in home.run()
    assert [text.rsplit(": ", 1)[1] for _, text in home.said] == ["Erste.", "Zweite."]


def test_two_people_of_the_household_block_each_other() -> None:
    home = Home()
    desk, kitchen = home.desk("desk"), home.desk("kitchen")
    home.hear(desk, home.sara)
    home.hear(kitchen, home.alex)
    assert home.place(home.sara) == "home" and home.place(home.alex) == "home"
    home.remind(home.sara)
    home.remind(home.alex)
    assert home.run() == [("queued", "others_present")] * 2 and home.said == []

    home.clock.advance(10 * MINUTE + 1)
    home.hear(desk, home.sara)
    assert home.place(home.sara) == "near" and home.place(home.alex) == "home"


def test_pebbo_talking_over_someone_does_not_hide_the_start_of_their_speech() -> None:
    home = Home()
    desk = home.desk()

    async def play() -> None:
        # A guest talks, Pebbo starts to answer, and Sara goes on in the same breath. The
        # stretch stays in one piece, so neither the conversation nor a reminder takes its
        # end for all of it.
        await desk.begin()
        await desk.sound(GUEST, 2.0)
        await desk.pebbo_speaks(True)
        await desk.sound(home.sara, 2.0)
        await desk.end()
        assert desk.state.person is None
        assert home.place(home.sara) != "near"

    scene(play)
    home.remind(home.sara)
    assert home.run() == [("queued", "unknown")] and home.said == []


def test_one_stretch_of_the_persons_speech_counts_whole() -> None:
    home = Home()
    desk = home.desk()

    async def play() -> None:
        # What is left after Pebbo started to speak would be too short to tell on its own.
        await desk.begin()
        await desk.sound(home.sara, 1.5)
        await desk.pebbo_speaks(True)
        await desk.sound(home.sara, 0.5)
        await desk.end()

    scene(play)
    assert home.place(home.sara) == "near"


def test_speech_too_long_to_keep_whole_confirms_nobody() -> None:
    home = Home()
    desk = home.desk()

    async def play() -> None:
        await desk.begin()
        for _ in range(5):
            await desk.sound(home.sara, 5.0)
        await desk.end()

    scene(play)
    # The beginning was dropped, and someone else may have spoken it.
    assert home.place(home.sara) == "home"
    home.remind(home.sara)
    assert home.run() == [("queued", "not_near")] and home.said == []


def test_a_conversation_that_ends_in_the_middle_of_a_sentence_blocks() -> None:
    home = Home()
    desk, kitchen = home.desk("desk"), home.desk("kitchen")
    home.hear(desk, home.sara)

    async def play() -> None:
        await kitchen.begin()
        await kitchen.sound(home.sara, 2.0)
        await kitchen.hang_up()

    scene(play)
    assert home.place(home.sara) == "home"
    home.remind(home.sara)
    assert home.run() == [("queued", "others_present")] and home.said == []


def test_an_identification_that_is_still_running_blocks_and_counts_only_once() -> None:
    home = Home()
    desk = home.desk()
    home.hear(desk, home.sara)
    home.remind(home.sara)

    async def play() -> None:
        home.voices.hold = threading.Event()
        await desk.begin()
        await desk.sound(home.sara)
        await desk.end(wait=False)
        assert await home.round() == [("queued", "others_present")]
        # It takes too long: the speech counts as unclear.
        home.clock.advance(IDENTIFY_SECONDS + 1)
        assert home.place(home.sara) == "home"
        # The late answer changes nothing any more.
        home.voices.hold.set()
        await desk.identified()
        assert home.place(home.sara) == "home"

    scene(play)
    assert home.said == []


def test_speech_that_never_ends_is_given_up_as_unclear() -> None:
    clock = Clock()
    heard = Whereabouts(clock)
    desk = object()
    heard.voice_recognised(_ended(heard, desk), 1)
    assert heard.assess(1).place == "near"

    stuck = heard.voice_started(desk)
    clock.advance(SPEAKING_SECONDS - 1)
    assert heard.assess(1).place == "home" and heard.assess(1).company
    clock.advance(2)
    heard.voice_recognised(_ended(heard, desk), 1)
    # Given up, and it still counts as another voice for the near time.
    assert heard.assess(1).place == "home"
    heard.voice_recognised(stuck, 1)
    clock.advance(10 * MINUTE)
    heard.voice_recognised(_ended(heard, desk), 1)
    assert heard.assess(1).place == "near"


def test_an_answer_that_comes_too_late_counts_as_unclear_without_anyone_asking_meanwhile() -> None:
    clock = Clock()
    heard = Whereabouts(clock)
    desk = object()
    heard.voice_recognised(_ended(heard, desk), 1)
    assert heard.assess(1).place == "near"

    # Nothing asks where the person is while the identification runs.
    ticket = _ended(heard, desk)
    clock.advance(IDENTIFY_SECONDS + 1)
    heard.voice_recognised(ticket, 1)
    assert heard.assess(1).place != "near" and heard.assess(1).company
    # And it stays another voice for the near time, counted from when it was given up.
    clock.advance(heard.near_after - 2)
    heard.voice_recognised(_ended(heard, desk), 1)
    assert heard.assess(1).place != "near"
    clock.advance(3)
    heard.voice_recognised(_ended(heard, desk), 1)
    assert heard.assess(1).place == "near"


def test_a_person_was_heard_when_they_spoke_not_when_the_answer_came() -> None:
    clock = Clock()
    heard = Whereabouts(clock)
    ticket = _ended(heard, object())
    clock.advance(IDENTIFY_SECONDS - 1)
    heard.voice_recognised(ticket, 1)
    assert heard.assess(1).place == "near"
    clock.advance(heard.near_after - IDENTIFY_SECONDS + 2)
    assert heard.assess(1).place != "near"


def _ended(heard: Whereabouts, source: object) -> int:
    ticket = heard.voice_started(source)
    heard.voice_ended(ticket)
    return ticket


def test_the_phone_says_home_or_away_but_never_near() -> None:
    home = Home()
    heard = home.delivery.whereabouts
    assert home.place(home.sara) == "unknown"

    heard.app_seen(home.sara.id, "pairing", "home")
    assert heard.assess(home.sara.id).place == "home"
    heard.app_seen(home.sara.id, "pairing", "remote")
    assert heard.assess(home.sara.id).place == "away"

    home.clock.advance(APP_SECONDS + 1)
    # A phone that sleeps says nothing, which is not the same as being away.
    assert heard.assess(home.sara.id).place == "unknown"
    assert heard.signals(home.sara.id) == []


def test_signals_that_contradict_each_other_are_unknown() -> None:
    home = Home()
    desk = home.desk()
    heard = home.delivery.whereabouts
    heard.app_seen(home.sara.id, "handy", "remote")
    heard.app_seen(home.sara.id, "tablet", "home")
    assert heard.assess(home.sara.id).place == "unknown"
    # Only pairings that still stand count.
    assert heard.assess(home.sara.id, phones=["tablet"]).place == "home"
    assert heard.assess(home.sara.id, phones=[]).place == "unknown"

    heard.app_seen(home.alex.id, "handy", "remote")
    home.hear(desk, home.alex)
    # A voice like Alex's at the desk while Alex's phone is out: Pebbo does not guess.
    assert heard.assess(home.alex.id).place == "unknown"
    assert heard.assess(home.alex.id).source is None


def test_the_away_switch_and_switched_off_voice_recognition_win() -> None:
    home = Home()
    api = Phones(home)
    desk = home.desk()
    home.hear(desk, home.sara)
    home.hear(desk, home.sara)
    assert home.place(home.sara) == "near"

    home.delivery.book.save_settings(home.sara.id, DeliverySettings(away=True))
    assert home.place(home.sara) == "away"
    home.delivery.book.save_settings(home.sara.id, DeliverySettings())
    assert home.place(home.sara) == "near"

    change = {"voice_enabled": False}
    assert api.control.patch(f"/api/control/people/{home.sara.id}", json=change).status_code == 200
    assert home.place(home.sara) == "unknown"
    # Switching it back on does not bring back what Pebbo heard before.
    agrees = {"voice_enabled": True, "agreed_to": AGREED_TO}
    assert api.control.patch(f"/api/control/people/{home.sara.id}", json=agrees).status_code == 200
    assert home.place(home.sara) == "unknown"


def test_resetting_a_voice_drops_what_pebbo_took_for_it() -> None:
    home = Home()
    api = Phones(home)
    desk = home.desk()
    home.hear(desk, home.sara)
    assert home.place(home.sara) == "near"

    assert api.control.delete(f"/api/control/people/{home.sara.id}/voice").status_code == 204
    assert home.place(home.sara) == "unknown"
    home.remind(home.sara)
    assert home.run() == [("queued", "unknown")] and home.said == []


def test_presence_is_kept_in_memory_only(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    home = Home(path)
    desk = home.desk()
    home.hear(desk, home.sara)
    home.hear(desk, GUEST)
    home.delivery.whereabouts.app_seen(home.alex.id, "pairing", "remote")
    home.store.close()

    with sqlite3.connect(path) as db:
        tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        rows = {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in tables}  # noqa: S608
    assert rows["delivery_settings"] == 0 and rows["open_deliveries"] == 0 and rows["served_deliveries"] == 0

    restarted = Home(path, clock=home.clock)
    assert restarted.place(restarted.sara) == "unknown" and restarted.place(restarted.alex) == "unknown"


def test_a_removed_person_leaves_no_signals_for_the_next_one(tmp_path: Path) -> None:
    home = Home(tmp_path / "pebbo.sqlite3")
    assert delivery_for(home.store) is home.delivery
    api = Phones(home)
    desk = home.desk()
    home.hear(desk, home.alex)
    assert home.place(home.alex) == "near"

    async def play() -> Person:
        # Alex is removed while a sentence in Alex's voice is still being identified.
        home.voices.hold = threading.Event()
        await desk.begin()
        await desk.sound(home.alex)
        await desk.end(wait=False)
        assert api.control.delete(f"/api/control/people/{home.alex.id}").status_code == 204
        give_numbers_again(home.store)
        kim = home.store.add_person("Kim", "adult")
        home.voices.hold.set()
        await desk.identified()
        return kim

    kim = scene(play)
    assert kim.id == home.alex.id
    assert home.place(kim) == "unknown"
    assert home.delivery.signals(kim.id) == []


# Saying it or handing it to the phone -----------------------------------------


def test_a_reminder_is_said_only_where_the_person_was_just_recognised() -> None:
    home = Home()
    desk = home.desk("desk")
    home.desk("kitchen")
    home.hear(desk, home.sara)
    reminder = home.remind(home.sara, "Paket mitnehmen")

    assert home.run() == [("spoken", None)]
    assert home.said == [("desk", "Sara, ich soll dich erinnern: Paket mitnehmen.")]
    assert home.status(reminder) == "delivered" and home.outbox(home.sara) == []
    assert home.run() == [] and len(home.said) == 1


def test_without_a_recognised_voice_the_reminder_goes_to_the_phone_at_once() -> None:
    home = Home()
    home.desk()
    reminder = home.remind(home.sara, "Paket mitnehmen")
    home.remind(home.alex, "Später", after=HOUR)

    assert home.run() == [("queued", "unknown")]
    assert home.said == [] and home.outbox(home.sara) == ["Paket mitnehmen"]
    assert home.status(reminder) == "delivered"
    assert home.run() == [] and home.outbox(home.alex) == []


def test_a_guest_who_arrives_just_before_the_reminder_keeps_it_silent() -> None:
    home = Home()
    desk, hall = home.desk("desk"), home.desk("hall")
    home.hear(desk, home.sara)
    home.remind(home.sara, after=MINUTE)
    home.clock.advance(MINUTE - 1)
    home.hear(hall, GUEST)
    home.clock.advance(1)

    assert home.run() == [("queued", "others_present")]
    assert home.said == []


def test_a_reminder_that_was_never_said_is_said_once_when_it_becomes_safe() -> None:
    home = Home()
    desk = home.desk()
    home.remind(home.sara)
    assert home.run() == [("queued", "unknown")]

    home.clock.advance(5 * MINUTE)
    home.hear(desk, home.sara)
    assert home.run() == [("spoken", None)] and len(home.said) == 1
    # It stays in the outbox until the phone acknowledges it, and is not said again.
    home.clock.advance(HOUR)
    home.hear(desk, home.sara)
    assert home.run() == [] and len(home.said) == 1
    assert home.outbox(home.sara) == ["Tee"]
    assert home.delivery.book.outbox(home.sara.id)[0].played_at == NOON + 5 * MINUTE


def test_the_persons_own_settings_can_keep_pebbo_silent() -> None:
    home = Home()
    desk = home.desk()
    home.hear(desk, home.sara)
    home.hear(desk, home.sara)
    book = home.delivery.book

    book.save_settings(home.sara.id, DeliverySettings(speak=False))
    home.remind(home.sara, "Erste")
    assert home.run() == [("queued", "speech_off")]

    book.save_settings(home.sara.id, DeliverySettings(away=True, away_until=NOON + HOUR))
    home.remind(home.sara, "Zweite")
    assert home.run() == [("queued", "away")]
    assert home.said == []

    # Once the person allows it again, what waited is said, once.
    book.save_settings(home.sara.id, DeliverySettings())
    assert home.run() == [("spoken", None), ("spoken", None)]
    assert home.outbox(home.sara) == ["Erste", "Zweite"]


def test_no_body_is_connected_where_the_voice_was_heard() -> None:
    home = Home()
    desk = home.desk("desk")
    home.desk("kitchen")
    home.hear(desk, home.sara)
    scene(desk.hang_up)
    home.remind(home.sara)

    assert home.run() == [("queued", "no_body")]
    assert home.said == []


def test_a_conversation_without_a_source_only_hears_announcements() -> None:
    home = Home()
    scheduler = ReminderScheduler(home.store)
    said: list[str] = []

    async def speak(text: str) -> bool:
        said.append(text)
        return True

    scheduler.connect(speak)
    home.hear(home.desk("elsewhere"), home.sara)
    scene(lambda: home.desk("elsewhere").hang_up())
    home.remind(home.sara)

    async def play() -> bool:
        await scheduler.deliver_due()
        return await scheduler.announce("Die Waschmaschine ist fertig.")

    assert scene(play) is True
    assert said == ["Die Waschmaschine ist fertig."]
    scheduler.disconnect(speak)
    assert scene(lambda: scheduler.announce("Niemand da.")) is False


def test_quiet_hours_send_reminders_to_the_phone_unless_they_are_urgent() -> None:
    home = Home(at=moment(1, 13, 23))
    desk = home.desk()
    home.hear(desk, home.sara)
    home.remind(home.sara, "Leise")
    home.remind(home.sara, "Herd aus", urgent=True)

    assert home.run() == [("queued", "quiet_hours"), ("spoken", None)]
    assert home.said == [("desk", "Sara, ich soll dich erinnern: Herd aus.")]
    assert home.outbox(home.sara) == ["Leise"]


def test_urgency_never_beats_privacy() -> None:
    home = Home()
    desk = home.desk()
    home.hear(desk, home.sara)
    home.hear(desk, GUEST)
    home.remind(home.sara, "Arzt", urgent=True)
    home.delivery.book.save_settings(home.alex.id, DeliverySettings(speak=False))
    home.remind(home.alex, "Bank", urgent=True)

    assert home.run() == [("queued", "others_present"), ("queued", "speech_off")]
    assert home.said == []
    assert all(item.urgent for item in home.delivery.book.open())


def test_each_person_has_their_own_quiet_hours() -> None:
    home = Home(at=moment(1, 13, 21))
    desk, kitchen = home.desk("desk"), home.desk("kitchen")
    book = home.delivery.book
    book.save_settings(
        home.sara.id, DeliverySettings(quiet_mode="own", quiet_start="20:00", quiet_end="06:00")
    )
    book.save_settings(home.alex.id, DeliverySettings(quiet_mode="off"))

    home.hear(desk, home.sara)
    home.remind(home.sara, "Sara abends")
    assert home.run() == [("queued", "quiet_hours")]

    # At night, long after Sara was heard. Alex has no quiet hours.
    home.clock.advance(3 * HOUR)
    home.hear(kitchen, home.alex)
    home.remind(home.alex, "Alex nachts")
    assert home.run() == [("spoken", None)]
    assert home.said == [("kitchen", "Alex, ich soll dich erinnern: Alex nachts.")]

    # Own hours that cannot be read fall back to the household's.
    broken = DeliverySettings(quiet_mode="own", quiet_start="abends", quiet_end="06:00")
    assert broken.quiet_at(moment(1, 13, 23)) and not broken.quiet_at(moment(1, 13, 21))


def test_quiet_hours_follow_the_local_clock_when_summer_time_starts() -> None:
    # On 28 March 2027 the clocks go from 02:00 to 03:00.
    home = Home(at=moment(3, 28, 1, 30))
    desk = home.desk()
    early = home.remind(home.sara, "Früh", after=4.5 * HOUR - 60)  # 06:59 summer time
    late = home.remind(home.sara, "Auf", after=4.5 * HOUR)  # 07:00 summer time
    assert early.due_at == moment(3, 28, 6, 59) and late.due_at == moment(3, 28, 7)

    home.clock.advance(4.5 * HOUR - 60)
    home.hear(desk, home.sara)
    assert home.run() == [("queued", "quiet_hours")]
    home.clock.advance(60)
    # The night is over: what waited is said as well, once.
    assert home.run() == [("spoken", None), ("spoken", None)]
    assert [text.rsplit(": ", 1)[1] for _, text in home.said] == ["Früh.", "Auf."]


def test_the_repeated_hour_when_summer_time_ends_delivers_once() -> None:
    # On 31 October 2027 the hour from 02:00 to 03:00 happens twice.
    first, second = moment(10, 31, 2, 30, fold=0), moment(10, 31, 2, 30, fold=1)
    assert second - first == HOUR
    home = Home(at=first - 60)
    home.desk()
    reminder = home.remind(home.sara, "Uhr umstellen", after=60)

    assert home.run() == []
    home.clock.advance(60)
    assert home.run() == [("queued", "quiet_hours")]
    home.clock.advance(HOUR)
    assert home.clock() == second
    assert home.run() == [] and home.outbox(home.sara) == ["Uhr umstellen"]
    assert home.status(reminder) == "delivered"


def test_the_away_switch_ends_at_its_time_also_across_the_time_change() -> None:
    home = Home(at=moment(3, 28, 1, 30))
    until = home.clock() + HOUR  # 03:30 summer time
    assert until == moment(3, 28, 3, 30)
    home.delivery.book.save_settings(home.sara.id, DeliverySettings(away=True, away_until=until))

    home.clock.advance(HOUR - 1)
    assert home.place(home.sara) == "away"
    home.clock.advance(1)
    assert home.place(home.sara) == "unknown"


# After it was said ------------------------------------------------------------


def test_a_reminder_that_was_said_also_goes_to_the_phone_after_a_while() -> None:
    home = Home()
    desk = home.desk()
    home.hear(desk, home.sara)
    home.remind(home.sara)
    assert home.run() == [("spoken", None)]

    home.clock.advance(3 * MINUTE - 1)
    assert home.run() == [] and home.outbox(home.sara) == []
    home.clock.advance(1)
    assert home.run() == [("queued", "unacknowledged")]
    waiting = home.delivery.book.outbox(home.sara.id)
    assert [(item.text, item.escalated, item.played_at) for item in waiting] == [("Tee", True, NOON)]
    assert home.run() == [] and len(home.said) == 1


def test_the_wait_is_shorter_for_urgent_reminders_and_can_be_set_per_person() -> None:
    home = Home()
    desk, kitchen = home.desk("desk"), home.desk("kitchen")
    book = home.delivery.book
    book.save_settings(home.sara.id, DeliverySettings(escalate_seconds=600))
    book.save_settings(home.alex.id, DeliverySettings(escalate_seconds=5))  # below the minimum
    assert book.settings(home.alex.id).escalate_seconds == 30

    home.hear(desk, home.sara)
    home.remind(home.sara, "Langsam")
    home.remind(home.sara, "Eilig", urgent=True)
    assert home.run() == [("spoken", None), ("spoken", None)]
    home.clock.advance(60)
    assert home.run() == [("queued", "unacknowledged")] and home.outbox(home.sara) == ["Eilig"]
    home.clock.advance(9 * MINUTE)
    assert home.run() == [("queued", "unacknowledged")]

    home.clock.advance(HOUR)
    home.hear(kitchen, home.alex)
    home.remind(home.alex, "Kurz")
    assert home.run() == [("spoken", None)]
    home.clock.advance(30)
    assert home.run() == [("queued", "unacknowledged")]


def test_whatever_the_person_says_afterwards_is_no_acknowledgement() -> None:
    home = Home()
    api = Phones(home)
    _, sara = api.pair(home.sara)
    desk = home.desk()
    home.hear(desk, home.sara)
    reminder = home.remind(home.sara)
    assert home.run() == [("spoken", None)]

    # "Wie spät ist es?", in Sara's own clear voice, right after the reminder.
    home.clock.advance(20)
    home.hear(desk, home.sara, 3.0)
    assert home.run() == [] and len(home.delivery.book.open()) == 1
    home.clock.advance(3 * MINUTE)
    assert home.run() == [("queued", "unacknowledged")]

    listed = api.notifications(sara)
    assert [(n["id"], n["spoken"]) for n in listed] == [(reminder.id, True)]
    assert api.acknowledge(sara, [reminder.id]) == 204
    assert home.delivery.book.open() == [] and home.run() == []


def test_a_reminder_that_was_cut_off_goes_to_the_phone_at_once_and_is_not_said_again() -> None:
    home = Home()
    api = Phones(home)
    _, sara = api.pair(home.sara)
    desk = home.desk()
    home.hear(desk, home.sara)
    desk.loudspeaker = "cut"
    reminder = home.remind(home.sara, "Tabletten")

    assert home.run() == [("queued", "speech_failed")]
    assert home.said == [("desk", "Sara, ich soll dich erinnern: Tabletten.")]
    # The sentence that cut it off, in Sara's own voice, acknowledges nothing.
    home.hear(desk, home.sara)
    desk.loudspeaker = "plays"
    home.clock.advance(HOUR)
    home.hear(desk, home.sara)
    assert home.run() == [] and len(home.said) == 1

    listed = api.notifications(sara)
    assert [(n["id"], n["spoken"]) for n in listed] == [(reminder.id, False)]


@pytest.mark.parametrize("loudspeaker", ["silent", "gone"])
def test_a_reminder_that_could_not_be_played_goes_to_the_phone(
    loudspeaker: Literal["silent", "gone"],
) -> None:
    home = Home()
    desk = home.desk()
    home.hear(desk, home.sara)
    desk.loudspeaker = loudspeaker
    home.remind(home.sara)

    assert home.run() == [("queued", "speech_failed")]
    assert home.said == [] and home.outbox(home.sara) == ["Tee"]
    assert home.delivery.book.outbox(home.sara.id)[0].played_at is None
    desk.loudspeaker = "plays"
    assert home.run() == [] and home.said == []


def test_a_body_that_never_reports_back_holds_up_nobody() -> None:
    home = Home()
    desk = home.desk()
    home.hear(desk, home.sara)
    desk.loudspeaker = "stuck"
    home.remind(home.sara, "Hängt")

    async def play() -> None:
        assert await home.round() == []
        # Alex's reminder is due while the desk is silent about Sara's.
        home.clock.advance(5)
        home.remind(home.alex, "Wartet nicht")
        assert await asyncio.wait_for(home.round(), 5) == [("queued", "unknown")]
        home.clock.advance(SAY_SECONDS - 6)
        assert await home.round() == []
        home.clock.advance(1)
        assert await home.round() == [("queued", "speech_failed")]
        # Whatever the body does later, nothing is said any more.
        desk.loudspeaker = "plays"
        await desk.pebbo_speaks(False)
        assert await home.round() == []

    scene(play)
    assert home.said == [] and home.outbox(home.sara) == ["Hängt"]


def test_what_happens_while_pebbo_still_speaks_decides_right_before_the_first_word() -> None:
    home = Home()
    desk, hall = home.desk("desk"), home.desk("hall")
    home.hear(desk, home.sara)
    home.remind(home.sara)

    async def play() -> None:
        # Pebbo is in the middle of an answer when the reminder is due.
        await desk.pebbo_speaks(True)
        assert await home.round() == [] and home.said == []
        # A guest comes in before the answer ends.
        await hall.say(GUEST)
        await desk.pebbo_speaks(False)
        assert await home.round() == [("queued", "withdrawn")]

    scene(play)
    assert home.said == [] and home.outbox(home.sara) == ["Tee"]
    # Not a word was said, so Sara still hears it once when she is alone again.
    home.clock.advance(10 * MINUTE + 1)
    home.hear(desk, home.sara)
    assert home.run() == [("spoken", None)] and len(home.said) == 1


def test_an_interruption_before_the_first_word_says_nothing() -> None:
    home = Home()
    desk = home.desk()
    home.hear(desk, home.sara)
    home.remind(home.sara)

    async def play() -> None:
        await desk.pebbo_speaks(True)
        assert await home.round() == []
        await desk.interrupt()
        await desk.pebbo_speaks(False)
        # Still safe, so it is simply said now.
        assert await home.round() == [("queued", "withdrawn")]
        assert await home.round() == [("spoken", None)]

    scene(play)
    assert len(home.said) == 1


def test_a_conversation_that_ends_while_pebbo_speaks_sends_the_reminder_to_the_phone() -> None:
    home = Home()
    desk = home.desk()
    home.hear(desk, home.sara)
    desk.loudspeaker = "stuck"
    home.remind(home.sara)

    async def play() -> None:
        assert await home.round() == []
        await desk.hang_up()
        assert await home.round() == [("queued", "speech_failed")]

    scene(play)
    assert home.outbox(home.sara) == ["Tee"]


def test_two_checks_at_the_same_time_say_a_reminder_once() -> None:
    home = Home()
    desk = home.desk()
    home.hear(desk, home.sara)
    home.remind(home.sara)

    async def play() -> None:
        router = home.delivery.router
        await asyncio.gather(router.run(), router.run(), router.run())
        await router.settled()
        await asyncio.gather(router.run(), router.run())

    scene(play)
    assert len(home.said) == 1 and home.run() == []


def test_a_restart_never_says_a_reminder_twice(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    home = Home(path)
    desk = home.desk()
    home.hear(desk, home.sara)
    home.remind(home.sara, "Gesagt")
    home.remind(home.alex, "Wartet")
    assert home.run() == [("queued", "unknown"), ("spoken", None)]
    home.store.close()

    again = Home(path, clock=home.clock)
    desk = again.desk()
    again.hear(desk, again.sara)
    again.hear(desk, again.sara)
    assert again.run() == [] and again.said == []
    again.clock.advance(3 * MINUTE)
    assert again.run() == [("queued", "unacknowledged")]
    assert again.outbox(again.sara) == ["Gesagt"] and again.outbox(again.alex) == ["Wartet"]


def test_a_crash_between_the_note_and_the_voice_still_delivers(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    home = Home(path)
    reminder = home.remind(home.sara)
    home.delivery.book.take_due(home.clock())
    assert home.delivery.book.mark_spoken(reminder.id, home.clock())
    home.store.close()

    again = Home(path, clock=home.clock)
    desk = again.desk()
    again.hear(desk, again.sara)
    # Nobody knows how far the sentence got: it is not started again, the phone gets it.
    assert again.run() == [("queued", "speech_failed")]
    assert again.said == [] and again.outbox(again.sara) == ["Tee"]
    assert again.delivery.book.outbox(again.sara.id)[0].played_at is None


def test_reminders_that_became_due_while_the_core_was_off_go_to_the_phone(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    home = Home(path)
    home.remind(home.sara, "Verpasst", after=HOUR)
    home.store.close()

    home.clock.advance(5 * HOUR)
    again = Home(path, clock=home.clock)
    again.desk()
    assert again.run() == [("queued", "unknown")]
    assert again.outbox(again.sara) == ["Verpasst"]
    assert again.delivery.book.outbox(again.sara.id)[0].due_at == NOON + HOUR


def test_a_cancelled_reminder_is_never_delivered() -> None:
    home = Home()
    desk = home.desk()
    reminder = home.remind(home.sara, after=MINUTE, urgent=True)
    assert home.store.cancel_reminder(reminder.id)
    assert home.delivery.book.set_urgent(reminder.id, True) is False

    home.clock.advance(MINUTE)
    home.hear(desk, home.sara)
    assert home.run() == [] and home.said == [] and home.delivery.book.open() == []
    assert home.status(reminder) == "cancelled"


def test_a_push_sender_learns_about_the_outbox_without_any_text() -> None:
    home = Home()
    api = Phones(home)
    _, sara = api.pair(home.sara)
    events: list[OutboxEvent] = []

    def broken(_event: OutboxEvent) -> None:
        raise RuntimeError("The gateway is down.")

    home.delivery.router.subscribe(broken)
    home.delivery.router.subscribe(events.append)
    reminder = home.remind(home.sara, "Arzt anrufen", urgent=True)

    assert home.run() == [("queued", "unknown")]
    assert events == [OutboxEvent("queued", reminder.id, home.sara.id, True)]
    assert api.notifications(sara)[0]["text"] == "Arzt anrufen"
    assert api.acknowledge(sara, [reminder.id]) == 204
    assert events[1:] == [OutboxEvent("closed", reminder.id, home.sara.id, True)]
    assert "Arzt" not in repr(events)


# In a real pipeline -----------------------------------------------------------------
#
# The same gate, hold and receipt, now between the real speech synthesis service class and
# the real audio output class of the pipeline, in the order ``run_conversation`` uses. Only
# the voice model and the connection to the body are stand-ins. Time on the way to the
# loudspeaker is real, the time of the router stays the fake clock.

REMINDER_SECONDS = 1.0
CHUNK_SECONDS = 0.04
TEE = "Sara, ich soll dich erinnern: Tee."
# The form in which the stand-in voice gets it, see ``Voice``.
SPELLED = "Sara, ich soll dich erinnern: T-E-E."


class Voice(TTSService):
    """Stands in for the voice model. Each text becomes a tone of its own height.

    The service around it is the real one: it orders text, audio and other frames, writes
    what it works on into the log and reports errors.
    """

    def __init__(self, announcements: Announcements) -> None:
        async def spelled(text: str, _text_type: object) -> str:
            # What a transform does: the voice gets the text in another form.
            return text.replace("Tee", "T-E-E")

        super().__init__(
            push_start_frame=True,
            push_stop_frames=True,
            sample_rate=SAMPLE_RATE,
            text_transforms=announcements.watched([spelled]),
            settings=TTSSettings(model=None, voice="test", language=None),
        )
        self.texts: list[str] = []
        # Set to make the voice wait before it makes any audio.
        self.wait: asyncio.Event | None = None
        # silent: no audio at all. breaks: an error after the first half.
        self.fault: Literal["silent", "breaks"] | None = None

    def can_generate_metrics(self) -> bool:
        return False

    async def run_tts(self, text: str, context_id: str) -> Any:
        self.texts.append(text.strip())
        logger.debug("The voice says [{}]", text)
        height = len(self.texts)
        if self.wait is not None:
            await self.wait.wait()
        if self.fault == "silent":
            return
        seconds = REMINDER_SECONDS if "erinnern" in text else 0.6
        pieces = round(seconds / 0.1)
        for piece in range(pieces):
            if self.fault == "breaks" and piece == pieces // 2:
                yield ErrorFrame("The voice model stopped.")
                return
            tone = _tone(height)
            tone.context_id = context_id
            yield tone


class Loudspeaker(GuardedOutput):
    """Stands in for the connection to a body. It takes audio at the speed it is played."""

    def __init__(self) -> None:
        super().__init__(TransportParams(audio_out_enabled=True, audio_out_sample_rate=SAMPLE_RATE))
        self.ready = asyncio.Event()
        # Cleared while the body takes no audio.
        self.reading = asyncio.Event()
        self.reading.set()
        self.handoff = asyncio.Event()
        self.pause_after = float("inf")
        # After this much audio the body refuses the rest.
        self.takes = float("inf")
        self._taken: dict[int, int] = {}
        # What the PC app gets besides audio, such as captions and errors.
        self.messages: list[Any] = []

    async def send_message(
        self, frame: OutputTransportMessageFrame | OutputTransportMessageUrgentFrame
    ) -> None:
        self.messages.append(frame.message)

    async def start(self, frame: StartFrame) -> None:
        await super().start(frame)
        await self.set_transport_ready(frame)
        self.ready.set()

    async def write_block(self, frame: OutputAudioRawFrame, permit: SpeechPermit | None) -> bool:
        if self.heard(1) >= self.pause_after:
            self.pause_after = float("inf")
            self.reading.clear()
            self.handoff.set()
        await self.reading.wait()
        if permit is not None and not permit.hand_over():
            return False
        if sum(self._taken.values()) / SAMPLE_RATE >= self.takes:
            return False
        heights, counts = np.unique(np.frombuffer(frame.audio, dtype=np.int16), return_counts=True)
        for height, count in zip(heights.tolist(), counts.tolist(), strict=True):
            self._taken[height] = self._taken.get(height, 0) + count
        await asyncio.sleep(len(frame.audio) / 2 / SAMPLE_RATE)
        return True

    def heard(self, height: int) -> float:
        """How many seconds of the tone of this height the body was handed."""
        return self._taken.get(height, 0) / SAMPLE_RATE


class Witness(FrameProcessor):
    """Sees what the rest of a conversation sees of what Pebbo says: captions and context."""

    def __init__(self) -> None:
        super().__init__()
        self.texts: list[str] = []

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, TextFrame):
            self.texts.append(frame.text)
        await self.push_frame(frame, direction)


class Stage:
    """A PC app or body whose conversation runs in a real pipeline."""

    def __init__(self, home: Home, speech: Callable[[Announcements], TTSService] | None = None) -> None:
        self.home = home
        self.state = ConversationState(home.store, home.voices)  # type: ignore[arg-type]
        self.announcements = Announcements()
        self.voice = Voice(self.announcements)
        self.loudspeaker = Loudspeaker()
        self.before, self.after = Witness(), Witness()
        self.context = LLMContext()
        self.played: list[str] = []
        assistant = LLMAssistantAggregator(self.context)

        async def on_play(text: str) -> None:
            self.played.append(text)

        pipeline = Pipeline(
            [
                SpeakerTap(self.state),
                *private_speech_path(
                    self.announcements,
                    [speech(self.announcements) if speech is not None else self.voice],
                    [self.before, self.loudspeaker],
                    on_play=on_play,
                ),
                self.after,
                assistant,
            ]
        )
        self.worker = PipelineWorker(pipeline, params=PipelineParams())
        self.runner = WorkerRunner(handle_sigint=False)
        self._running: asyncio.Task[None] | None = None
        self._unsubscribe: Callable[[], None] | None = None

    async def __aenter__(self) -> "Stage":
        await self.runner.add_workers(self.worker)
        self._running = asyncio.create_task(self.runner.run())
        await asyncio.wait_for(self.loudspeaker.ready.wait(), 10)
        self._unsubscribe = self.home.delivery.whereabouts.subscribe(self.announcements.hush)
        self.home.delivery.router.connect(self.announce, self.state.voice_source)
        return self

    async def __aexit__(self, *_error: object) -> None:
        self.home.delivery.router.disconnect(self.announce)
        if self._unsubscribe is not None:
            self._unsubscribe()
        await self.runner.cancel()
        if self._running is not None:
            await asyncio.wait([self._running], timeout=10)

    async def announce(self, text: str, allowed: Callable[[], bool]) -> Said:
        async def queue(frame: Frame) -> None:
            await self.worker.queue_frames([frame])

        return await self.announcements.say(text, allowed, queue)

    async def answer(self, text: str) -> None:
        """Pebbo says something that is not private, such as an answer."""
        await self.worker.queue_frames([TTSSpeakFrame(text)])

    async def begins_to_speak(self) -> None:
        """Someone starts to speak here. Pebbo is asleep, so nothing interrupts it."""
        open_before = len(self.home.delivery.whereabouts._open)
        await self.worker.queue_frames([VADUserStartedSpeakingFrame()])
        await until(lambda: len(self.home.delivery.whereabouts._open) > open_before)

    async def hears(self, who: Who, seconds: float = 2.0) -> None:
        """One stretch of speech here, from its first sound to the finished identification."""
        await self.begins_to_speak()
        await self.stops_speaking(who, seconds)

    async def stops_speaking(self, who: Who, seconds: float = 2.0) -> None:
        await self.worker.queue_frames([_speech(who, seconds), VADUserStoppedSpeakingFrame()])
        await until(lambda: not self.home.delivery.whereabouts._open)

    async def interrupt(self) -> None:
        """Someone talks over Pebbo while it is awake."""
        await self.worker.queue_frames([InterruptionFrame()])


async def until(done: Callable[[], bool], seconds: float = 10.0) -> None:
    """Wait in real time until something happened in a pipeline."""
    async with asyncio.timeout(seconds):
        while not done():
            await asyncio.sleep(0.01)


async def rounds(home: Home, expected: int, seconds: float = 10.0) -> list[tuple[str, str | None]]:
    """Run the router until it has taken this many steps."""
    steps: list[tuple[str, str | None]] = []
    async with asyncio.timeout(seconds):
        while len(steps) < expected:
            steps += [(step.kind, step.reason) for step in await home.delivery.router.run()]
            await asyncio.sleep(0.01)
    return steps


@pytest.fixture
def log() -> Any:
    """Every line the core and the pipeline write while a test runs, at the lowest level."""
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="TRACE", format="{message}")
    yield lines
    logger.remove(sink)


def test_a_reminder_in_a_pipeline_is_played_whole_and_leaves_no_text_behind(log: list[str]) -> None:
    home = Home()
    api = Phones(home)
    _, sara = api.pair(home.sara)

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.sara)
            await stage.answer("Guten Morgen zusammen.")
            reminder = home.remind(home.sara)
            assert await rounds(home, 1) == [("spoken", None)]
            assert stage.voice.texts == ["Guten Morgen zusammen.", SPELLED] and stage.played == [TEE]
            # All of it was handed to the body, after the answer and not on top of it.
            assert stage.loudspeaker.heard(1) == pytest.approx(0.6, abs=CHUNK_SECONDS)
            assert stage.loudspeaker.heard(2) == pytest.approx(REMINDER_SECONDS, abs=CHUNK_SECONDS)
            assert home.delivery.book.find(reminder.id).played_at == NOON  # type: ignore[union-attr]

            # A guest wakes Pebbo afterwards. Neither the captions on the screen nor the
            # conversation the model sees hold the reminder, only what was said to everyone.
            await stage.hears(GUEST)
            await until(lambda: "Guten Morgen" in str(stage.context.get_messages()))
            shown = " ".join(stage.before.texts + stage.after.texts)
            assert "Guten Morgen" in shown and "Tee" not in shown and "erinnern" not in shown
            assert "Tee" not in str(stage.context.get_messages())
            # Nor does a quote of anyone in it, and "Vergiss das" cannot mean the reminder.
            said = {"role": "user", "content": "Ich gehe am Samstag mit Leon wandern.", "confirmed": True}
            history: list[Any] = [*stage.context.get_messages(), said]
            for person in (home.sara, home.alex):
                keep_summary(home.store, person, history)
                quotes = [memory.text for memory in home.store.memories(person.id, kind="summary")]
                assert len(quotes) == 1 and "Leon" in quotes[0] and "Tee" not in quotes[0]
            assert stage.state.sentences == []

    scene(play)
    # The pipeline wrote about the text it synthesised, but not the text.
    written = "\n".join(log)
    assert "Guten Morgen zusammen." in written and "[private]" in written
    assert "Tee" not in written and "T-E-E" not in written and "erinnern" not in written
    assert [n["spoken"] for n in api.notifications(sara)] == []


def test_the_second_of_two_reminders_is_never_heard_when_a_guest_speaks_during_the_first() -> None:
    home = Home()
    kitchen = home.desk("kitchen")

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.sara)
            home.remind(home.sara, "Tee")
            home.remind(home.sara, "Tabletten")
            assert await home.delivery.router.run() == []
            await until(lambda: stage.loudspeaker.heard(1) > 0)
            # Only the first one was synthesised. The second waits for its own check.
            assert stage.voice.texts == [SPELLED]
            # A guest starts to speak at another Pebbo, which interrupts nothing here.
            await kitchen.begin()
            assert await rounds(home, 2) == [("queued", "speech_failed"), ("queued", "withdrawn")]
            await asyncio.sleep(0.3)
            assert 0 < stage.loudspeaker.heard(1) < REMINDER_SECONDS / 2
            assert stage.voice.texts == [SPELLED] and stage.loudspeaker.heard(2) == 0

    scene(play)
    assert home.outbox(home.sara) == ["Tee", "Tabletten"]
    assert [item.played_at for item in home.delivery.book.outbox(home.sara.id)] == [None, None]


def test_someone_who_starts_to_speak_during_synthesis_keeps_a_sleeping_pebbo_silent() -> None:
    home = Home()

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.sara)
            stage.voice.wait = asyncio.Event()
            home.remind(home.sara)
            assert await home.delivery.router.run() == []
            await until(lambda: stage.voice.texts == [SPELLED])
            # The check before synthesis passed. Now someone starts to speak at this Pebbo.
            await stage.begins_to_speak()
            stage.voice.wait.set()
            assert await rounds(home, 1) == [("queued", "withdrawn")]
            await stage.stops_speaking(GUEST)
            await asyncio.sleep(0.3)
            assert stage.loudspeaker.heard(1) == 0 and stage.played == []
            # The guest may still be there: also the next reminder stays silent.
            await stage.hears(home.sara)
            home.remind(home.sara, "Tabletten")
            assert await rounds(home, 1) == [("queued", "others_present")]
            assert stage.voice.texts == [SPELLED]

    scene(play)
    assert home.outbox(home.sara) == ["Tee", "Tabletten"]


def test_someone_who_starts_to_speak_during_a_reminder_stops_a_sleeping_pebbo() -> None:
    home = Home()
    api = Phones(home)
    _, sara = api.pair(home.sara)

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.sara)
            reminder = home.remind(home.sara)
            assert await home.delivery.router.run() == []
            await until(lambda: stage.loudspeaker.heard(1) > 0)
            await stage.begins_to_speak()
            assert await rounds(home, 1) == [("queued", "speech_failed")]
            await stage.stops_speaking(home.sara)
            await asyncio.sleep(0.3)
            assert 0 < stage.loudspeaker.heard(1) < REMINDER_SECONDS / 2
            # It was Sara herself, and she is alone again later. It is still not started again.
            home.clock.advance(10 * MINUTE + 1)
            await stage.hears(home.sara)
            assert home.place(home.sara) == "near"
            assert await home.round() == [] and stage.voice.texts == [SPELLED]
            assert [(n["id"], n["spoken"]) for n in api.notifications(sara)] == [(reminder.id, False)]

    scene(play)


def test_a_reminder_waits_for_the_answer_before_it_and_is_checked_when_the_answer_ended() -> None:
    home = Home()
    kitchen = home.desk("kitchen")

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.sara)
            await stage.answer("Das ist eine etwas längere Antwort.")
            home.remind(home.sara)
            assert await home.delivery.router.run() == []
            # The reminder is synthesised while the answer is still being played.
            await until(lambda: stage.voice.texts[1:] == [SPELLED] and 0 < stage.loudspeaker.heard(1) < 0.5)
            await kitchen.begin()
            assert await rounds(home, 1) == [("queued", "withdrawn")]
            await asyncio.sleep(0.3)
            # The answer is for everyone and was played to its end. The reminder was not.
            assert stage.loudspeaker.heard(1) == pytest.approx(0.6, abs=CHUNK_SECONDS)
            assert stage.loudspeaker.heard(2) == 0 and stage.played == []

    scene(play)


def test_talking_over_a_reminder_sends_it_to_the_phone_and_it_is_not_started_again() -> None:
    home = Home()

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.sara)
            home.remind(home.sara)
            assert await home.delivery.router.run() == []
            await until(lambda: stage.loudspeaker.heard(1) > 0)
            await stage.interrupt()
            assert await rounds(home, 1) == [("queued", "speech_failed")]
            await asyncio.sleep(0.3)
            assert 0 < stage.loudspeaker.heard(1) < REMINDER_SECONDS / 2
            assert await home.round() == [] and stage.voice.texts == [SPELLED]

    scene(play)
    assert home.delivery.book.outbox(home.sara.id)[0].played_at is None


def test_a_body_that_stops_taking_audio_never_plays_a_reminder_later() -> None:
    home = Home()

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.sara)
            # The body stops reading in the middle of an answer.
            await stage.answer("Eine Antwort für alle.")
            await until(lambda: stage.loudspeaker.heard(1) > 0)
            stage.loudspeaker.reading.clear()
            home.remind(home.sara)
            assert await home.delivery.router.run() == []
            await until(lambda: stage.voice.texts[1:] == [SPELLED])
            await asyncio.sleep(0.2)
            assert await home.delivery.router.run() == []
            # The router stops waiting. Whatever the body does later, the reminder stays unheard.
            home.clock.advance(SAY_SECONDS)
            assert await rounds(home, 1) == [("queued", "speech_failed")]
            stage.loudspeaker.reading.set()
            await until(lambda: stage.loudspeaker.heard(1) >= 0.5)
            await asyncio.sleep(0.3)
            assert stage.loudspeaker.heard(2) == 0 and stage.played == []

    scene(play)
    assert home.delivery.book.outbox(home.sara.id)[0].played_at is None


def test_a_body_that_stops_taking_audio_in_the_middle_of_a_reminder_gets_no_more_of_it() -> None:
    home = Home()

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.sara)
            home.remind(home.sara)
            assert await home.delivery.router.run() == []
            await until(lambda: stage.loudspeaker.heard(1) > 0)
            stage.loudspeaker.reading.clear()
            await asyncio.sleep(0.1)
            taken = stage.loudspeaker.heard(1)
            home.clock.advance(SAY_SECONDS)
            assert await rounds(home, 1) == [("queued", "speech_failed")]
            await asyncio.sleep(0.1)
            stage.loudspeaker.reading.set()
            await asyncio.sleep(0.4)
            # Only the piece that was already on its way to the body when it stopped.
            assert stage.loudspeaker.heard(1) <= taken + CHUNK_SECONDS

    scene(play)


@pytest.mark.parametrize("change", ["away", "speech", "consent", "pause", "reset", "quiet", "remove"])
@pytest.mark.parametrize("blocks", [0, 1, 24])
def test_withdrawal_at_the_loudspeaker_stops_only_this_reminder(change: str, blocks: int) -> None:
    home = Home()
    api = Phones(home)
    _, alex = api.pair(home.alex)
    _, sara = api.pair(home.sara)
    person = f"/api/control/people/{home.alex.id}"

    def withdraw() -> None:
        if change == "away":
            assert api.wifi.put("/api/app/delivery/away", json={"away": True}, headers=alex).is_success
        elif change == "consent":
            assert api.control.patch(person, json={"voice_enabled": False}).is_success
        elif change == "pause":
            assert api.wifi.post("/api/app/voice/pause", headers=alex).is_success
        elif change == "reset":
            assert api.control.delete(person + "/voice").is_success
        elif change == "remove":
            assert api.control.delete(person).is_success
        else:
            quiet = {"mode": "own", "start": "11:00", "end": "14:00"}
            body = {"quiet": quiet} if change == "quiet" else {"speak": False}
            assert api.wifi.put("/api/app/delivery/settings", json=body, headers=alex).is_success

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.alex)
            speaker = stage.loudspeaker
            speaker.pause_after = blocks * CHUNK_SECONDS
            reminder = home.remind(home.alex)
            assert await home.delivery.router.run() == []
            await asyncio.wait_for(speaker.handoff.wait(), 10)
            try:
                await stage.answer("Eine Antwort.")
                await until(lambda: len(stage.voice.texts) == 2)
                await asyncio.to_thread(withdraw)
            finally:
                speaker.reading.set()
            await until(lambda: speaker.heard(2) >= 0.6)
            assert speaker.heard(1) == pytest.approx(blocks * CHUNK_SECONDS)
            assert api.notifications(sara) == []
            if change == "remove":
                assert await home.round() == []
                assert home.delivery.book.open() == []
                return
            assert await rounds(home, 1) == [("queued", "speech_failed" if blocks else "withdrawn")]
            assert [(n["id"], n["spoken"]) for n in api.notifications(alex)] == [(reminder.id, False)]
            (waiting,) = home.delivery.book.open()
            assert (waiting.spoken_at is None) == (blocks == 0)

    scene(play)


@pytest.mark.parametrize("urgent", [False, True])
def test_quiet_begins_between_blocks_and_only_urgency_overrides_it(urgent: bool) -> None:
    home = Home(at=moment(1, 13, 22) - 1)

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.sara)
            speaker = stage.loudspeaker
            speaker.pause_after = CHUNK_SECONDS
            home.remind(home.sara, urgent=urgent)
            assert await home.delivery.router.run() == []
            await asyncio.wait_for(speaker.handoff.wait(), 10)
            home.store.reset_voice(home.alex.id)
            home.delivery.book.save_settings(home.alex.id, DeliverySettings(speak=False))
            home.clock.advance(1)
            speaker.reading.set()
            expected = ("spoken", None) if urgent else ("queued", "speech_failed")
            assert await rounds(home, 1) == [expected]
            assert speaker.heard(1) == (REMINDER_SECONDS if urgent else CHUNK_SECONDS)

    scene(play)


def test_switching_off_cannot_borrow_the_output_threads_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    home = Home()
    home.remind(home.sara)
    book = home.delivery.book
    book.take_due(home.clock())
    (delivery,) = book.open()
    writer = threading.current_thread()
    reading, changing, stamped, restored = (threading.Event() for _ in range(4))

    def now() -> float:
        if threading.current_thread() is not writer:
            reading.set()
            assert changing.wait(5)
        elif reading.is_set() and not changing.is_set():
            # Speech is off. Let the audio thread stamp this minute before the writer checks it.
            changing.set()
            assert stamped.wait(5)
        return home.clock()

    permit = book.permit(delivery, now, lambda: True)
    home.clock.advance(60)

    def stamp(self: SpeechPermit, name: str, value: object) -> None:
        object.__setattr__(self, name, value)
        if name == "_minute" and threading.current_thread() is not writer:
            stamped.set()
            assert restored.wait(5)

    monkeypatch.setattr(SpeechPermit, "__setattr__", stamp)
    with ThreadPoolExecutor(max_workers=1) as pool:
        block = pool.submit(permit.hand_over)
        try:
            assert reading.wait(5)
            book.save_settings(home.sara.id, DeliverySettings(speak=False))
            book.save_settings(home.sara.id, DeliverySettings())
        finally:
            restored.set()
        assert not block.result(timeout=5)
    assert not permit.stands()


def test_switching_back_does_not_resume_the_old_audio_or_lose_the_unheard_reminder() -> None:
    home = Home()

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.sara)
            speaker = stage.loudspeaker
            speaker.pause_after = 0
            home.remind(home.sara)
            assert await home.delivery.router.run() == []
            await asyncio.wait_for(speaker.handoff.wait(), 10)
            home.delivery.book.save_settings(home.sara.id, DeliverySettings(away=True))
            home.delivery.book.save_settings(home.sara.id, DeliverySettings())
            speaker.reading.set()
            assert await rounds(home, 1) == [("queued", "withdrawn")]
            assert speaker.heard(1) == 0
            assert await rounds(home, 1) == [("spoken", None)]
            assert speaker.heard(2) == REMINDER_SECONDS
            assert home.outbox(home.sara) == ["Tee"]

    scene(play)


def permitted(home: Home) -> SpeechPermit:
    """The permission of a reminder that is due right now."""
    reminder = home.remind(home.sara)
    home.delivery.book.take_due(home.clock())
    delivery = home.delivery.book.find(reminder.id)
    assert delivery is not None
    return home.delivery.book.permit(delivery, home.clock, lambda: True)


def test_a_block_does_not_wait_for_another_threads_commit() -> None:
    home = Home()
    permit = permitted(home)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with home.store._lock:
            assert pool.submit(permit.hand_over).result(timeout=5)
        home.store.reset_voice(home.sara.id)
        assert not pool.submit(permit.hand_over).result(timeout=5)


def test_an_interruption_clears_the_permit_it_cut_off_and_no_other(monkeypatch: pytest.MonkeyPatch) -> None:
    home = Home()
    old, new = permitted(home), permitted(home)

    async def play() -> None:
        async with Stage(home) as stage:
            speaker = stage.loudspeaker
            sender = speaker._media_senders[None]
            interrupt = sender.handle_interruptions

            async def interrupted(frame: InterruptionFrame) -> None:
                # The output was still at the start of the reminder that is now cut off.
                await speaker.push_frame(AnnouncementStartFrame(1, permit=old))
                await interrupt(frame)
                if then is not None:
                    await speaker.push_frame(AnnouncementStartFrame(2, permit=then))
                done.set()

            async def before(frame: Frame, direction: FrameDirection = DOWN) -> None:
                if isinstance(frame, InterruptionFrame):
                    # The output takes the old mark off its queue while the interruption passes on.
                    await push(AnnouncementStartFrame(1, permit=old))
                await push(frame, direction)

            push = speaker.push_frame
            monkeypatch.setattr(speaker, "push_frame", before)
            monkeypatch.setattr(sender, "handle_interruptions", interrupted)
            for then in (None, new):
                done = asyncio.Event()
                await stage.interrupt()
                await asyncio.wait_for(done.wait(), 10)
                await asyncio.sleep(0.05)
                assert speaker.permit is then

    scene(play)


def test_what_everyone_is_told_after_a_withdrawn_reminder_is_still_said() -> None:
    home = Home()

    async def play() -> None:
        async with Stage(home) as stage:
            over: list[bool] = []
            stage.announcements.on_over = lambda: over.append(True)

            async def queue(frame: Frame) -> None:
                await stage.worker.queue_frames([frame])

            await stage.hears(home.sara)
            speaker = stage.loudspeaker
            speaker.pause_after = CHUNK_SECONDS
            home.remind(home.sara)
            assert await home.delivery.router.run() == []
            await asyncio.wait_for(speaker.handoff.wait(), 10)
            told = asyncio.create_task(stage.announcements.tell("Die Waschmaschine ist fertig.", queue))
            await asyncio.sleep(0.05)
            home.delivery.book.save_settings(home.sara.id, DeliverySettings(away=True))
            speaker.reading.set()
            assert await asyncio.wait_for(told, 10)
            assert await rounds(home, 1) == [("queued", "speech_failed")]
            assert speaker.heard(1) == pytest.approx(CHUNK_SECONDS)
            assert speaker.heard(2) == pytest.approx(0.6, abs=CHUNK_SECONDS)
            assert over == [True] and speaker.permit is None

    scene(play)


@pytest.mark.parametrize("takes", [REMINDER_SECONDS / 2, REMINDER_SECONDS - CHUNK_SECONDS])
def test_a_body_that_refuses_part_of_a_reminder_did_not_play_it(takes: float) -> None:
    home = Home()
    api = Phones(home)
    _, sara = api.pair(home.sara)

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.sara)
            stage.loudspeaker.takes = takes
            reminder = home.remind(home.sara)
            # The end of the reminder arrives, but not all of its audio was taken.
            assert await rounds(home, 1) == [("queued", "speech_failed")]
            assert [(n["id"], n["spoken"]) for n in api.notifications(sara)] == [(reminder.id, False)]

    scene(play)


@pytest.mark.parametrize("fault", ["silent", "breaks"])
def test_a_voice_that_fails_plays_nothing_and_writes_no_text(
    fault: Literal["silent", "breaks"], log: list[str]
) -> None:
    home = Home()

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.sara)
            stage.voice.fault = fault
            home.remind(home.sara)
            assert await rounds(home, 1) == [("queued", "speech_failed")]
            await asyncio.sleep(0.3)
            # Half a reminder is not played either.
            assert stage.loudspeaker.heard(1) == 0 and stage.played == []
            stage.voice.fault = None
            assert await home.round() == [] and stage.voice.texts == [SPELLED]

    scene(play)
    written = "\n".join(log)
    assert "[private]" in written and "Tee" not in written and "T-E-E" not in written
    assert "erinnern" not in written


# Words for a reminder that no log line and no message may hold a part of. Without punctuation,
# so the library of the voice model finds no place to split it and warns about its length.
MARKED = "Zebrafink Quittenmus Wolkenkuckuck Bernsteinzimmer Kieselalge Trommelwirbel"


class Letters:
    """Stands in for the tokenizer of the voice model: every letter is one token."""

    def __init__(self, text: str = "") -> None:
        self.tokens = [np.array([ord(letter) for letter in text])]
        self.sp = self

    def __call__(self, text: str) -> "Letters":
        return Letters(text)

    def decode(self, tokens: list[int]) -> str:
        return "".join(map(chr, tokens))


class PocketModel:
    """Stands in for the voice model inside the real Pocket TTS service.

    long: the library warns about the text and speaks it. refuses: an error that quotes the
    text before any audio. breaks: the same after some audio, reported by a thread of the
    library as well. silent: no audio and no error. transform: the text never gets here.
    """

    sample_rate = SAMPLE_RATE

    def __init__(self, fault: str) -> None:
        self.fault = fault

    def load_model(self, **_settings: object) -> "PocketModel":
        return self

    def get_state_for_audio_prompt(self, _voice: str) -> None:
        return None

    def generate_audio_stream(self, _state: object, text: str, copy_state: bool) -> Any:
        import torch
        from pocket_tts.models.tts_model import split_into_best_sentences

        assert copy_state and self.fault != "transform"
        split_into_best_sentences(Letters(), text, 50, False, False)
        if self.fault == "silent":
            return
        for piece in range(10):
            if self.fault == "refuses" or (self.fault == "breaks" and piece == 5):
                try:
                    raise ValueError(f"no sound for '{text[-40:]}'")
                except ValueError as error:
                    if self.fault == "breaks":
                        logging.getLogger("pocket_tts.models.tts_model").error(
                            f"Error in autoregressive generation: {error}"
                        )
                    raise
            yield torch.full((SAMPLE_RATE // 10,), 0.25)


@pytest.fixture
def every_log() -> Any:
    """Every line of Pebbo and of the libraries, as the core logs them with all details."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    lines: list[str] = []
    configure_logging("TRACE", sink=lines.append)
    yield lines
    logger.remove()
    logger.add(sys.stderr)
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.mark.parametrize("fault", ["long", "refuses", "breaks", "silent", "transform"])
def test_no_part_of_a_reminder_leaves_speech_synthesis_except_as_audio(
    fault: str, every_log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from pebbo.voice import pipeline

    monkeypatch.setattr("pipecat.services.pocket_tts.tts.TTSModel", PocketModel(fault))
    if fault == "transform":

        async def broken(text: str, _text_type: object) -> str:
            raise ValueError(f"cannot read '{text[-40:]}'")

        monkeypatch.setattr(pipeline, "speech_transform", broken)
    config = SimpleNamespace(tts_voice="test", speak_first_clause=True)
    services = SimpleNamespace(config=config, language=Language.DE)

    def speech(announcements: Announcements) -> TTSService:
        # The service and the transforms a conversation really uses.
        return pipeline.VoiceServices.tts(services, HonestSpeech(), announcements)  # type: ignore[arg-type]

    home = Home()
    errors: list[ErrorFrame] = []

    async def play() -> None:
        async with Stage(home, speech) as stage:

            async def on_error(_worker: object, frame: ErrorFrame) -> None:
                errors.append(frame)

            stage.worker.add_event_handler("on_pipeline_error", on_error)
            await stage.hears(home.sara)
            home.remind(home.sara, MARKED)
            if fault == "long":
                assert await rounds(home, 1) == [("spoken", None)]
            else:
                assert await rounds(home, 1) == [("queued", "speech_failed")]
                assert stage.played == [] and stage.loudspeaker._taken == {}
                await until(lambda: bool(errors))
            await asyncio.sleep(0.1)
            sent = repr(stage.loudspeaker.messages)
            assert ("Speech synthesis failed" in sent) == (fault != "long")
            assert not [word for word in MARKED.split() if word[:5] in sent]
            assert stage.before.texts == [] and stage.context.messages == []

    scene(play)
    # The person still gets it, and the log still says what failed.
    assert home.outbox(home.sara) == ([] if fault == "long" else [MARKED])
    assert all(frame.error.startswith("Speech synthesis failed") for frame in errors)
    assert all(frame.exception is None for frame in errors)
    written = "".join(every_log)
    assert not [word for word in MARKED.split() if word[:5] in written]
    if fault != "transform":
        assert "tokens (max 50)" in written
    if fault in ("refuses", "breaks", "transform"):
        assert "ValueError" in written and "ERROR" in written


def test_a_body_that_reports_it_stopped_playing_did_not_play_the_reminder() -> None:
    home = Home()

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.sara)
            home.remind(home.sara)
            assert await home.delivery.router.run() == []
            await until(lambda: stage.loudspeaker.heard(1) > 0)
            # What the body's gateway calls when the body says that it stopped.
            stage.announcements.hush()
            assert await rounds(home, 1) == [("queued", "speech_failed")]
            await asyncio.sleep(0.3)
            assert stage.loudspeaker.heard(1) < REMINDER_SECONDS / 2

    scene(play)


def test_a_voice_that_is_too_slow_is_not_heard_after_the_router_gave_up() -> None:
    home = Home()

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.sara)
            stage.voice.wait = asyncio.Event()
            home.remind(home.sara)
            assert await home.delivery.router.run() == []
            await until(lambda: stage.voice.texts == [SPELLED])
            home.clock.advance(SAY_SECONDS)
            assert await rounds(home, 1) == [("queued", "speech_failed")]
            stage.voice.wait.set()
            await asyncio.sleep(0.5)
            assert stage.loudspeaker.heard(1) == 0 and stage.played == []

    scene(play)


def test_private_text_stays_out_of_the_logs_whoever_writes_the_line() -> None:
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="TRACE", format="{message}")
    try:
        keep_out_of_logs("  Zahnarzt um drei  ")
        keep_out_of_logs("Zahnarzt")
        keep_out_of_logs("")
        logger.warning("Synthese ohne Ton für [Zahnarzt um drei], nicht im Kontext")
        logger.opt(exception=RuntimeError("x")).error("Fehler bei 'Zahnarzt um drei '")
        logger.info("Etwas anderes")
    finally:
        logger.remove(sink)
    written = "".join(lines)
    assert "Zahnarzt" not in written and written.count("[private]") == 2 and "Etwas anderes" in written


# Phones ------------------------------------------------------------------------


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class Phones:
    """The core's HTTP API with paired phones on the home Wi-Fi."""

    def __init__(self, home: Home) -> None:
        self.home = home
        self.app = create_app(store=home.store)
        self.control = local_client(self.app)
        self.wifi = TestClient(self.app, client=("192.168.1.40", 50000))

    def pair(self, person: Person, name: str = "Testhandy") -> tuple[int, dict[str, str]]:
        pairing = self.control.post("/api/control/phones/pairings", json={"person_id": person.id}).json()
        paired = self.control.post("/api/app/pair", json={"code": pairing["code"], "name": name}).json()
        return int(paired["phone"]["id"]), bearer(paired["token"])

    def notifications(self, headers: dict[str, str]) -> list[dict[str, Any]]:
        reply = self.wifi.get("/api/app/notifications", headers=headers)
        assert reply.status_code == 200, reply.text
        result: list[dict[str, Any]] = reply.json()
        return result

    def acknowledge(self, headers: dict[str, str], ids: Any) -> int:
        body = {"ids": ids}
        return self.wifi.post("/api/app/notifications/ack", json=body, headers=headers).status_code


def test_the_phone_gets_the_outbox_and_acknowledges_what_it_showed() -> None:
    home = Home()
    api = Phones(home)
    _, sara = api.pair(home.sara)
    _, alex = api.pair(home.alex)
    earlier = home.remind(home.sara, "Von früher", after=-HOUR)
    due = home.remind(home.sara, "Paket mitnehmen", urgent=True)
    later = home.remind(home.sara, "Später", after=HOUR)
    other = home.remind(home.alex, "Nicht meins")
    home.run()

    listed = api.notifications(sara)
    assert [(n["id"], n["kind"], n["text"], n["urgent"], n["spoken"]) for n in listed] == [
        (earlier.id, "reminder", "Von früher", False, False),
        (due.id, "reminder", "Paket mitnehmen", True, False),
    ]
    assert listed[1]["due_at"] == due.due_at and listed[1]["queued_at"] == NOON and listed[1]["due_text"]

    assert api.acknowledge(sara, [due.id, other.id, later.id, 999]) == 204
    assert [n["id"] for n in api.notifications(sara)] == [earlier.id]
    assert [n["id"] for n in api.notifications(alex)] == [other.id]
    assert home.status(later) == "pending" and home.status(due) == "delivered"
    # Asking again changes nothing, and a lost answer can simply be repeated.
    assert api.acknowledge(sara, [due.id]) == 204
    assert api.acknowledge(sara, []) == 204
    assert [n["id"] for n in api.notifications(sara)] == [earlier.id]
    assert api.wifi.get("/api/app/notifications").status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"until": 4102444800.0},  # the former way: everything up to a time
        {"ids": None},
        {"ids": [0]},
        {"ids": [-1]},
        {"ids": [2**63]},
        {"ids": ["alle"]},
        {"ids": [1.5]},
        {"ids": list(range(1, 502))},
    ],
)
def test_an_acknowledgement_must_name_what_was_seen(body: dict[str, Any]) -> None:
    home = Home()
    api = Phones(home)
    _, sara = api.pair(home.sara)
    home.remind(home.sara)
    home.run()
    assert len(api.notifications(sara)) == 1

    reply = api.wifi.post("/api/app/notifications/ack", json=body, headers=sara)
    assert reply.status_code == 422
    assert len(api.notifications(sara)) == 1


def test_two_phones_of_one_person_share_the_outbox() -> None:
    home = Home()
    api = Phones(home)
    _, first = api.pair(home.sara, "Handy")
    _, second = api.pair(home.sara, "Tablet")
    reminder = home.remind(home.sara)
    home.run()

    assert [n["id"] for n in api.notifications(first)] == [reminder.id]
    assert [n["id"] for n in api.notifications(second)] == [reminder.id]
    assert api.acknowledge(second, [reminder.id]) == 204
    assert api.notifications(first) == [] and api.notifications(second) == []
    assert api.acknowledge(first, [reminder.id]) == 204
    assert home.delivery.book.open() == []


def test_a_phone_acknowledges_only_what_it_was_given() -> None:
    home = Home()
    api = Phones(home)
    _, awake = api.pair(home.sara, "Handy")
    _, asleep = api.pair(home.sara, "Tablet")
    shown = home.remind(home.sara, "Gezeigt")
    home.run()
    assert [n["id"] for n in api.notifications(awake)] == [shown.id]

    # Due earlier, but in the outbox only after the phone last asked.
    unseen = home.remind(home.sara, "Noch nie gezeigt", after=-MINUTE)
    assert home.run() == [("queued", "not_near")]

    # Neither a guessed number nor an answer that got lost closes what nobody saw.
    assert api.acknowledge(awake, [unseen.id]) == 204
    assert api.acknowledge(asleep, [unseen.id, shown.id]) == 204
    assert home.outbox(home.sara) == ["Noch nie gezeigt", "Gezeigt"]
    assert [n["text"] for n in api.notifications(asleep)] == ["Noch nie gezeigt", "Gezeigt"]
    assert api.acknowledge(asleep, [shown.id]) == 204
    assert [n["id"] for n in api.notifications(awake)] == [unseen.id]
    assert api.acknowledge(awake, [unseen.id]) == 204
    assert api.notifications(asleep) == []


def test_a_phone_that_slept_gets_everything_when_it_wakes_up() -> None:
    home = Home()
    api = Phones(home)
    _, sara = api.pair(home.sara)
    first = home.remind(home.sara, "Erste")
    home.run()
    home.clock.advance(5 * HOUR)
    second = home.remind(home.sara, "Zweite")
    home.run()
    home.clock.advance(20 * HOUR)

    listed = api.notifications(sara)
    assert [(n["id"], n["due_at"]) for n in listed] == [(first.id, NOON), (second.id, NOON + 5 * HOUR)]
    assert api.acknowledge(sara, [first.id, second.id]) == 204
    assert api.notifications(sara) == []


def test_removing_a_phone_keeps_the_outbox_for_the_next_one() -> None:
    home = Home()
    api = Phones(home)
    old_id, old = api.pair(home.sara, "Altes Handy")
    reminder = home.remind(home.sara)
    home.run()
    assert [n["id"] for n in api.notifications(old)] == [reminder.id]
    assert home.place(home.sara) == "home"

    assert api.control.delete(f"/api/control/phones/{old_id}").status_code == 204
    assert api.wifi.get("/api/app/notifications", headers=old).status_code == 401
    assert api.acknowledge(old, [reminder.id]) == 401
    # The removed phone no longer says where its person is.
    assert home.place(home.sara) == "unknown"

    _, new = api.pair(home.sara, "Neues Handy")
    assert [n["id"] for n in api.notifications(new)] == [reminder.id]
    assert api.acknowledge(new, [reminder.id]) == 204
    assert home.run() == [] and home.delivery.book.open() == []


def test_a_phone_that_gets_the_number_of_a_removed_one_inherits_nothing() -> None:
    home = Home()
    api = Phones(home)
    old_id, old = api.pair(home.sara, "Saras Handy")
    reminder = home.remind(home.sara, "Nur für Sara")
    home.run()
    assert [n["id"] for n in api.notifications(old)] == [reminder.id]
    assert home.place(home.sara) == "home"

    assert api.control.delete(f"/api/control/phones/{old_id}").status_code == 204
    give_numbers_again(home.store)
    new_id, alex = api.pair(home.alex, "Alex' Handy")
    assert new_id == old_id  # the database gives the number to the next phone

    assert api.notifications(alex) == []
    assert api.acknowledge(alex, [reminder.id]) == 204
    assert home.outbox(home.sara) == ["Nur für Sara"]
    assert api.acknowledge(old, [reminder.id]) == 401
    # Where the removed phone was says nothing about Sara, also now that its number is back.
    assert home.place(home.sara) == "unknown" and home.place(home.alex) == "home"
    changed = api.wifi.put("/api/app/delivery/away", json={"away": True}, headers=old)
    assert changed.status_code == 401 and not home.delivery.book.settings(home.sara.id).away


def test_a_pairing_that_ends_during_a_request_changes_nothing() -> None:
    home = Home()
    api = Phones(home)
    phone_id, sara = api.pair(home.sara)
    reminder = home.remind(home.sara, after=HOUR)
    due = home.remind(home.sara, "Fällig")
    home.run()
    assert len(api.notifications(sara)) == 1
    book = home.delivery.book
    hashed = phones.token_hash(sara["Authorization"].removeprefix("Bearer "))

    # The token was valid when the request arrived, and the phone is removed right after.
    original = home.delivery.app_seen

    def unpair_meanwhile(*_args: Any, **_kwargs: Any) -> None:
        home.store.remove_phone(phone_id)

    home.delivery.app_seen = unpair_meanwhile  # type: ignore[method-assign]
    home.store.phone_by_token_hash = _always(home.store.phone_by_token_hash(hashed))  # type: ignore[method-assign]
    try:
        for method, path, body in (
            ("GET", "/api/app/notifications", None),
            ("POST", "/api/app/notifications/ack", {"ids": [due.id]}),
            ("PUT", "/api/app/delivery/settings", {"speak": False}),
            ("PUT", "/api/app/delivery/away", {"away": True}),
            ("PUT", f"/api/app/reminders/{reminder.id}/urgent", {"urgent": True}),
        ):
            assert api.wifi.request(method, path, json=body, headers=sara).status_code == 401, path
    finally:
        home.delivery.app_seen = original  # type: ignore[method-assign]

    assert book.settings(home.sara.id) == DeliverySettings() and book.urgent() == set()
    assert home.outbox(home.sara) == ["Fällig"]
    with pytest.raises(NotPaired):
        book.serve(hashed)
    with pytest.raises(NotPaired):
        book.acknowledge_served(hashed, [due.id])


def _always[T](value: T) -> Callable[..., T]:
    return lambda *_args, **_kwargs: value


def test_a_removed_person_takes_their_deliveries_along() -> None:
    home = Home()
    api = Phones(home)
    _, alex = api.pair(home.alex)
    home.remind(home.alex)
    home.delivery.book.save_settings(home.alex.id, DeliverySettings(speak=False))
    home.run()
    assert len(api.notifications(alex)) == 1

    assert api.control.delete(f"/api/control/people/{home.alex.id}").status_code == 204
    assert home.delivery.book.open() == [] and home.delivery.book.settings(home.alex.id).speak
    assert home.run() == []


def test_requests_from_the_home_network_say_the_phone_is_home() -> None:
    home = Home()
    api = Phones(home)
    _, sara = api.pair(home.sara)

    assert api.control.get("/api/app/me", headers=sara).status_code == 200
    assert home.place(home.sara) == "unknown"  # from this computer: says nothing

    assert api.wifi.get("/api/app/me", headers=sara).status_code == 200
    assert home.place(home.sara) == "home" and home.place(home.alex) == "unknown"
    # Being home is not being near: the reminder still goes to the phone.
    home.desk()
    home.remind(home.sara)
    assert home.run() == [("queued", "not_near")] and home.said == []


RELAY = "10.99.0.2"


def through_a_relay(request: Request) -> Reach | None:
    """Stands in for the relay: what arrives over its own connection came from outside."""
    if request.client is not None and request.client.host == RELAY:
        return "remote"
    return local_reach(request)


def test_authenticated_requests_through_a_relay_say_the_phone_is_away() -> None:
    home = Home(reach_of=through_a_relay)
    api = Phones(home)
    _, sara = api.pair(home.sara)
    _, alex = api.pair(home.alex)
    outside = TestClient(api.app, client=(RELAY, 50000))
    desk = home.desk()

    # Without a valid token the relay's word counts for nothing.
    assert outside.get("/api/app/me").status_code == 401
    assert outside.get("/api/app/me", headers=bearer("falsch")).status_code == 401
    assert home.place(home.sara) == "unknown" and home.delivery.signals(home.sara.id) == []

    assert outside.get("/api/app/me", headers=sara).status_code == 200
    assert home.place(home.sara) == "away" and home.place(home.alex) == "unknown"
    seen = outside.get("/api/app/delivery", headers=sara).json()["presence"]
    assert seen == {"place": "away", "signals": [{"source": "app_remote", "minutes_ago": 0}]}
    home.remind(home.sara, "Unterwegs")
    assert home.run() == [("queued", "away")]

    # A voice like Sara's at the desk contradicts the phone: nothing private is said.
    home.hear(desk, home.sara)
    assert home.place(home.sara) == "unknown"
    home.remind(home.sara, "Widerspruch")
    assert home.run() == [("queued", "unknown")] and home.said == []
    assert [n["text"] for n in outside.get("/api/app/notifications", headers=sara).json()] == [
        "Unterwegs",
        "Widerspruch",
    ]

    # Back on the home network, the older word of the relay runs out.
    home.clock.advance(APP_SECONDS + 1)
    assert api.wifi.get("/api/app/me", headers=alex).status_code == 200
    assert api.wifi.get("/api/app/me", headers=sara).status_code == 200
    assert home.place(home.sara) == "home" and home.place(home.alex) == "home"


# The person's own settings -------------------------------------------------------


def test_a_person_reads_and_changes_only_their_own_delivery_settings() -> None:
    home = Home()
    api = Phones(home)
    _, sara = api.pair(home.sara)
    _, alex = api.pair(home.alex)

    first = api.wifi.get("/api/app/delivery", headers=sara).json()
    assert first["settings"] == {
        "speak": True,
        "quiet": {"mode": "household", "start": "22:00", "end": "07:00"},
        "escalate_seconds": 180,
        "away": False,
        "away_until": None,
    }
    assert first["presence"] == {"place": "home", "signals": [{"source": "app_home", "minutes_ago": 0}]}

    changed = api.wifi.put(
        "/api/app/delivery/settings",
        json={
            "speak": False,
            "quiet": {"mode": "own", "start": "20:30", "end": "06:00"},
            "escalate_seconds": 600,
        },
        headers=sara,
    )
    assert changed.status_code == 200
    assert changed.json()["settings"]["quiet"] == {"mode": "own", "start": "20:30", "end": "06:00"}
    # Only the given fields change.
    kept = api.wifi.put("/api/app/delivery/settings", json={"speak": True}, headers=sara).json()
    assert kept["settings"]["speak"] is True and kept["settings"]["escalate_seconds"] == 600
    assert kept["settings"]["quiet"]["mode"] == "own"
    off = api.wifi.put("/api/app/delivery/settings", json={"quiet": {"mode": "off"}}, headers=sara).json()
    assert off["settings"]["quiet"] == {"mode": "off", "start": None, "end": None}

    assert api.wifi.get("/api/app/delivery", headers=alex).json()["settings"] == first["settings"]
    assert home.delivery.book.settings(home.alex.id) == DeliverySettings()


@pytest.mark.parametrize(
    "body",
    [
        {"quiet": {"mode": "own", "start": "20:00"}},
        {"quiet": {"mode": "own", "start": "24:00", "end": "06:00"}},
        {"quiet": {"mode": "nachts"}},
        {"escalate_seconds": 5},
        {"escalate_seconds": 100000},
        {"speak": "vielleicht"},
    ],
)
def test_settings_that_make_no_sense_are_refused(body: dict[str, Any]) -> None:
    home = Home()
    api = Phones(home)
    _, sara = api.pair(home.sara)

    assert api.wifi.put("/api/app/delivery/settings", json=body, headers=sara).status_code == 422
    assert home.delivery.book.settings(home.sara.id) == DeliverySettings()


def test_nobody_else_can_change_a_persons_delivery_settings() -> None:
    home = Home()
    api = Phones(home)
    _, sara = api.pair(home.sara)
    alex_phone, alex = api.pair(home.alex)
    target = home.remind(home.sara, after=HOUR)

    # Without a token, with a wrong one, and with another person's token.
    assert api.wifi.get("/api/app/delivery").status_code == 401
    assert (
        api.wifi.put("/api/app/delivery/away", json={"away": True}, headers=bearer("falsch")).status_code
        == 401
    )
    assert api.wifi.put("/api/app/delivery/away", json={"away": True}, headers=alex).status_code == 200
    assert (
        api.wifi.put(
            f"/api/app/reminders/{target.id}/urgent", json={"urgent": True}, headers=alex
        ).status_code
        == 404
    )
    assert home.delivery.book.settings(home.sara.id) == DeliverySettings()
    assert home.delivery.book.urgent() == set()
    # A person named in the request is ignored: the token alone says whose settings these are.
    forged = api.wifi.put(
        f"/api/app/delivery/settings?person_id={home.sara.id}",
        json={"speak": False, "person_id": home.sara.id},
        headers=alex,
    )
    assert forged.status_code == 200 and home.delivery.book.settings(home.sara.id).speak
    assert not home.delivery.book.settings(home.alex.id).speak

    # The control centre has no sign-in, so it has no such routes at all.
    for path in (
        "/api/control/delivery",
        f"/api/control/people/{home.sara.id}/delivery",
        "/api/app/delivery",
    ):
        assert api.control.put(path, json={"speak": False}).status_code in (401, 404, 405)
    assert api.control.get("/api/control/delivery").status_code == 404

    # An unpaired phone loses the access at once.
    assert api.control.delete(f"/api/control/phones/{alex_phone}").status_code == 204
    assert api.wifi.put("/api/app/delivery/away", json={"away": False}, headers=alex).status_code == 401
    assert home.delivery.book.settings(home.alex.id).away
    assert api.wifi.get("/api/app/delivery", headers=sara).json()["settings"]["away"] is False


def test_the_away_switch_in_the_app_keeps_pebbo_silent_until_it_ends() -> None:
    home = Home()
    api = Phones(home)
    _, sara = api.pair(home.sara)
    desk = home.desk()

    on = api.wifi.put("/api/app/delivery/away", json={"away": True, "minutes": 90}, headers=sara).json()
    assert on["settings"]["away"] is True and on["settings"]["away_until"] == NOON + 90 * MINUTE
    assert on["presence"]["place"] == "away" and on["presence"]["signals"][0]["source"] == "away_switch"
    home.hear(desk, home.sara)
    home.remind(home.sara)
    assert home.run() == [("queued", "away")] and home.said == []

    home.clock.advance(90 * MINUTE)
    ended = api.wifi.get("/api/app/delivery", headers=sara).json()
    assert ended["settings"]["away"] is False and ended["settings"]["away_until"] is None

    forever = api.wifi.put("/api/app/delivery/away", json={"away": True}, headers=sara).json()
    assert forever["settings"] == {**ended["settings"], "away": True}
    home.clock.advance(30 * 24 * HOUR)
    assert home.place(home.sara) == "away"
    off = api.wifi.put("/api/app/delivery/away", json={"away": False, "minutes": 5}, headers=sara).json()
    assert off["settings"]["away"] is False and off["settings"]["away_until"] is None
    assert (
        api.wifi.put("/api/app/delivery/away", json={"away": True, "minutes": 0}, headers=sara).status_code
        == 422
    )


def test_a_person_marks_their_own_open_reminder_as_urgent() -> None:
    home = Home(at=moment(1, 13, 22, 59))
    api = Phones(home)
    _, sara = api.pair(home.sara)
    desk = home.desk()
    reminder = home.remind(home.sara, "Herd aus", after=MINUTE)
    done = home.remind(home.sara, "Schon vorbei")
    home.run()

    path = f"/api/app/reminders/{reminder.id}/urgent"
    marked = api.wifi.put(path, json={"urgent": True}, headers=sara)
    assert marked.status_code == 200 and marked.json() == {"id": reminder.id, "urgent": True}
    assert api.wifi.get("/api/app/delivery", headers=sara).json()["urgent_reminders"] == [reminder.id]
    assert api.wifi.put(path, json={"urgent": False}, headers=sara).json()["urgent"] is False
    assert api.wifi.get("/api/app/delivery", headers=sara).json()["urgent_reminders"] == []
    assert api.wifi.put(path, json={"urgent": True}, headers=sara).status_code == 200
    for other, status in ((done.id, 404), (999, 404), (0, 422), (2**63, 422)):
        answer = api.wifi.put(f"/api/app/reminders/{other}/urgent", json={"urgent": True}, headers=sara)
        assert answer.status_code == status, other

    home.clock.advance(MINUTE)
    home.hear(desk, home.sara)
    assert home.run() == [("spoken", None)]
    assert home.said == [("desk", "Sara, ich soll dich erinnern: Herd aus.")]
    home.clock.advance(MINUTE)
    assert home.run() == [("queued", "unacknowledged")]
    listed = {n["id"]: (n["urgent"], n["spoken"]) for n in api.notifications(sara)}
    assert listed == {done.id: (False, False), reminder.id: (True, True)}


# The whole way ---------------------------------------------------------------------


def test_the_core_fills_the_outbox_without_a_voice_pipeline() -> None:
    home = Home()
    api = Phones(home)
    _, sara = api.pair(home.sara)
    reminder = home.remind(home.sara)

    with TestClient(api.app, client=("192.168.1.40", 50000)) as running:
        listed: list[dict[str, Any]] = []
        for _ in range(200):
            listed = running.get("/api/app/notifications", headers=sara).json()
            if listed:
                break
            time.sleep(0.02)
    assert [n["id"] for n in listed] == [reminder.id]


def test_reminders_a_phone_had_not_acknowledged_before_the_outbox_are_kept(tmp_path: Path) -> None:
    # A database from before the outbox: a phone was shown every due reminder since its last
    # acknowledgement, also those Pebbo had said out loud.
    path = tmp_path / "pebbo.sqlite3"
    store = Store(path)
    sara = store.add_person("Sara", "owner")
    alex = store.add_person("Alex", "adult")
    code, token = phones.token_hash("123456"), phones.token_hash("geheim")
    store.create_phone_pairing(sara.id, code, NOON + HOUR, now=NOON - 3 * HOUR)
    phone = store.redeem_phone_pairing(code, "Handy", token, 5, now=NOON - 3 * HOUR)
    assert phone is not None and store.touch_phone(phone.id, NOON - 2 * HOUR)  # It was in use.
    seen = store.add_reminder(sara.id, "Schon gesehen", NOON - 2 * HOUR)
    said = store.add_reminder(sara.id, "Gesagt, nie bestätigt", NOON - HOUR)
    nobody = store.add_reminder(alex.id, "Ohne Handy", NOON - HOUR)
    for reminder in (seen, said, nobody):
        store.mark_delivered(reminder.id)
    db, lock = store.extension("")
    with lock, db:
        db.execute("UPDATE phones SET notified_until = ?", (NOON - 90 * MINUTE,))
    store.close()

    home = Home(path)
    assert home.outbox(home.sara) == ["Gesagt, nie bestätigt"] and home.outbox(home.alex) == []
    # Pebbo may have said it before, so it is not said again.
    desk = home.desk()
    home.hear(desk, home.sara)
    assert home.run() == [] and home.said == []
    api = Phones(home)
    listed = api.notifications(bearer("geheim"))
    assert [(n["text"], n["spoken"]) for n in listed] == [("Gesagt, nie bestätigt", False)]
    assert api.acknowledge(bearer("geheim"), [said.id]) == 204
    home.store.close()

    # Only once: what was acknowledged since does not come back.
    again = Home(path, clock=home.clock)
    assert again.outbox(again.sara) == [] and again.run() == []


def test_taking_over_earlier_reminders_happens_whole_or_not_at_all(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    store = Store(path)
    sara = store.add_person("Sara", "owner")
    code, token = phones.token_hash("123456"), phones.token_hash("geheim")
    store.create_phone_pairing(sara.id, code, NOON + HOUR, now=NOON - 3 * HOUR)
    phone = store.redeem_phone_pairing(code, "Handy", token, 5, now=NOON - 3 * HOUR)
    assert phone is not None and store.touch_phone(phone.id, NOON - 2 * HOUR)  # It was in use.
    said = store.add_reminder(sara.id, "Gesagt, nie bestätigt", NOON - HOUR)
    store.mark_delivered(said.id)
    # The tables of the outbox are there already, as after a start that stopped half way,
    # and this start fails when it notes that the step is done.
    db, lock = store.extension(BOOK_SCHEMA)
    with lock, db:
        db.execute(
            "CREATE TRIGGER stop BEFORE INSERT ON delivery_steps "
            "BEGIN SELECT RAISE(ABORT, 'The core stops here.'); END"
        )
    with pytest.raises(sqlite3.Error):
        DeliveryBook(store)
    with lock, db:
        # Nothing of the step is left behind, so nothing is taken for done.
        assert db.execute("SELECT COUNT(*) FROM open_deliveries").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM delivery_steps").fetchone()[0] == 0
        db.execute("DROP TRIGGER stop")
    store.close()

    # The next start does all of it.
    home = Home(path)
    assert home.outbox(home.sara) == ["Gesagt, nie bestätigt"]
    api = Phones(home)
    assert api.acknowledge(bearer("geheim"), [n["id"] for n in api.notifications(bearer("geheim"))]) == 204
    home.store.close()
    # And none after it does it again.
    again = Home(path, clock=home.clock)
    assert again.outbox(again.sara) == [] and again.run() == []
    again.store.close()


def test_acknowledging_a_reminder_on_the_phone_while_it_is_said_stops_it_in_its_own_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = Home()
    api = Phones(home)
    _, sara = api.pair(home.sara)
    closed: list[tuple[int, int]] = []

    def on_event(event: OutboxEvent) -> None:
        if event.kind == "closed":
            closed.append((event.reminder_id, threading.get_ident()))

    home.delivery.router.subscribe(on_event)
    stopped: list[int] = []
    give_up = home.delivery.router._give_up

    def watched(saying: Any) -> None:
        stopped.append(threading.get_ident())
        give_up(saying)

    monkeypatch.setattr(home.delivery.router, "_give_up", watched)

    async def play() -> None:
        async with Stage(home) as stage:
            # Nobody is near, so the phone gets it first. Then Pebbo hears Sara and says it.
            reminder = home.remind(home.sara)
            assert await rounds(home, 1) == [("queued", "unknown")]
            assert [n["id"] for n in await asyncio.to_thread(api.notifications, sara)] == [reminder.id]
            await stage.hears(home.sara)
            assert await home.delivery.router.run() == []
            await until(lambda: stage.loudspeaker.heard(1) > 0)

            assert await asyncio.to_thread(api.acknowledge, sara, [reminder.id]) == 204
            # No round of the router is needed to stop it.
            await until(lambda: not stage.announcements._waiting)
            heard = stage.loudspeaker.heard(1)
            assert stopped == [threading.get_ident()]
            assert closed == [(reminder.id, threading.get_ident())]
            assert home.delivery.router._saying == {}
            await asyncio.sleep(0.3)
            assert stage.loudspeaker.heard(1) <= heard + 2 * CHUNK_SECONDS < REMINDER_SECONDS
            assert await home.round() == []

    scene(play)
    assert home.outbox(home.sara) == []


def replace_alex(home: Home, api: Phones | None) -> Person:
    """Alex is removed, and the next person gets the number the database has free again.

    With ``api`` through the control centre, otherwise only in the database, as if the
    router had not been told yet.
    """
    if api is not None:
        assert api.control.delete(f"/api/control/people/{home.alex.id}").status_code == 204
    else:
        home.store.remove_person(home.alex.id)
        home.delivery.whereabouts.forget_person(home.alex.id)
    give_numbers_again(home.store)
    kim = home.store.add_person("Kim", "adult")
    assert kim.id == home.alex.id
    home.enrol(kim)
    return kim


@pytest.mark.parametrize("told", [True, False], ids=["told", "found-out"])
def test_a_reminder_that_gets_the_number_of_a_removed_one_inherits_nothing(told: bool) -> None:
    home = Home()
    api = Phones(home)
    desk = home.desk()
    home.hear(desk, home.alex)
    old = home.remind(home.alex, "Privates von Alex")

    async def play() -> None:
        # Alex's reminder waits at the loudspeaker, behind an answer.
        await desk.pebbo_speaks(True)
        assert await home.round() == []
        kim = replace_alex(home, api if told else None)
        new = home.remind(kim, "Neues für Kim")
        assert new.id == old.id
        # Kim is recognised at the same desk, so a check by number alone would allow both. By
        # then Alex's voice, which is another one in the room, was heard long enough ago.
        home.clock.advance(home.delivery.whereabouts.near_after + 1)
        await desk.say(kim)
        assert await home.round() == []
        await desk.pebbo_speaks(False)
        assert await home.round() == [("spoken", None)]
        assert [text for _, text in home.said if "Alex" in text] == []
        assert len(home.said) == 1 and "Neues für Kim" in home.said[0][1]
        (delivery,) = home.delivery.book.open()
        assert delivery.text == "Neues für Kim" and delivery.played_at is not None

    scene(play)


@pytest.mark.parametrize("outcome", ["played", "withheld", "lost"])
def test_a_late_report_about_a_removed_reminder_changes_nothing_for_the_next_one(outcome: Said) -> None:
    home = Home()
    desk = home.desk()
    home.hear(desk, home.alex)
    home.remind(home.alex, "Privates von Alex")
    reports: list[asyncio.Future[Said]] = []

    async def announce(_text: str, _allowed: Callable[[], bool]) -> Said:
        reports.append(asyncio.get_running_loop().create_future())
        return await reports[-1]

    async def play() -> None:
        home.delivery.router.connect(announce, desk.source)
        assert await home.round() == []
        # The report is in, but the router looks at it only after the number changed hands.
        reports[0].set_result(outcome)
        await asyncio.sleep(0)
        kim = replace_alex(home, None)
        home.remind(kim, "Neues für Kim")
        # Alex's voice no longer counts as another one in the room.
        home.clock.advance(home.delivery.whereabouts.near_after + 1)
        await desk.say(kim)
        assert await home.round() == []
        (delivery,) = home.delivery.book.open()
        assert delivery.text == "Neues für Kim"
        # Kim's reminder is on its way itself, with nothing noted that happened to the old one.
        assert len(reports) == 2
        assert delivery.spoken_at is not None
        assert delivery.played_at is None and delivery.queued_at is None
        reports[1].set_result("played")
        assert await home.round() == [("spoken", None)]

    scene(play)


def test_a_late_acknowledgement_of_a_removed_reminder_does_not_stop_the_next_one() -> None:
    home = Home()
    desk = home.desk()
    home.remind(home.alex, "Privates von Alex")
    assert home.run() == [("queued", "unknown")]
    # A phone acknowledged it, and the hand-over to the router is still under way.
    (acknowledged,) = home.delivery.book.open()
    assert home.delivery.book.acknowledge(acknowledged.reminder_id)

    async def play() -> None:
        kim = replace_alex(home, None)
        new = home.remind(kim, "Neues für Kim")
        assert new.id == acknowledged.reminder_id
        await desk.say(kim)
        await desk.pebbo_speaks(True)
        assert await home.round() == []
        home.delivery.router.closed([acknowledged])
        await desk.pebbo_speaks(False)
        assert await home.round() == [("spoken", None)]

    scene(play)
    assert len(home.said) == 1 and "Neues für Kim" in home.said[0][1]


def test_removing_a_person_stops_their_reminder_while_it_is_said() -> None:
    home = Home()
    api = Phones(home)

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.alex)
            home.remind(home.alex)
            assert await home.delivery.router.run() == []
            await until(lambda: stage.loudspeaker.heard(1) > 0)
            path = f"/api/control/people/{home.alex.id}"
            assert (await asyncio.to_thread(api.control.delete, path)).status_code == 204
            # No round of the router is needed to stop it.
            await until(lambda: not stage.announcements._waiting)
            heard = stage.loudspeaker.heard(1)
            assert home.delivery.router._saying == {}
            await asyncio.sleep(0.3)
            assert stage.loudspeaker.heard(1) <= heard + 2 * CHUNK_SECONDS < REMINDER_SECONDS
            assert await home.round() == []

    scene(play)


def test_once_pebbo_stops_a_due_reminder_waits_for_the_next_start() -> None:
    home = Home()
    desk = home.desk()
    home.hear(desk, home.sara)
    reminder = home.remind(home.sara, "Paket mitnehmen")
    home.delivery.router.stopping = True
    assert home.run() == [] and home.said == [] and home.outbox(home.sara) == []
    assert home.status(reminder) == "pending"
    home.delivery.router.stopping = False
    assert home.run() == [("spoken", None)] and len(home.said) == 1
