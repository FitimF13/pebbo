"""A private reminder that ends at any stage on its way to the loudspeaker.

Speech synthesis, the hold, the output and the reminder's own steps are the real ones, see
``test_delivery``. Whatever stops it, the person gets it on the phone, nothing goes on playing, and
what is written about the failure says what kind it was and none of the words.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable

import pytest
import test_delivery
from pipecat.frames.frames import Frame, OutputAudioRawFrame
from pipecat.services.tts_service import TTSService
from test_delivery import (
    CHUNK_SECONDS,
    MARKED,
    REMINDER_SECONDS,
    Home,
    Phones,
    Stage,
    Voice,
    rounds,
    scene,
    until,
)

from pebbo.delivery.book import SpeechPermit
from pebbo.delivery.router import SAY_SECONDS
from pebbo.voice.announce import Announcements, DiscreetTTSService

every_log, settings = test_delivery.every_log, test_delivery.settings
WORDS = MARKED.split()


class SpokenVoice(DiscreetTTSService, Voice):
    """The stand-in voice in the service class Pebbo uses. ``error`` quotes the end of the sentence."""

    error = False

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame | None, None]:
        async for frame in super().run_tts(text, context_id):
            if self.error:
                raise ValueError(f"no sound for '{text[-40:]}'")
            yield frame


@pytest.mark.parametrize(
    "stage, how, reason",
    [
        ("before", "withdrawn", "withdrawn"),
        ("before", "error", "withdrawn"),
        ("synthesis", "withdrawn", "withdrawn"),
        ("synthesis", "interrupted", "withdrawn"),
        ("synthesis", "error", "speech_failed"),
        ("synthesis", "ended", ""),
        ("loudspeaker", "withdrawn", "speech_failed"),
        ("loudspeaker", "interrupted", "speech_failed"),
        ("loudspeaker", "error", "speech_failed"),
        ("loudspeaker", "ended", ""),
    ],
)
def test_a_reminder_that_ends_at_any_stage_is_told_without_its_words(
    stage: str, how: str, reason: str, every_log: list[str]
) -> None:
    home = Home()
    phones = Phones(home)
    _, sara = phones.pair(home.sara)
    voices: list[SpokenVoice] = []

    def speech(announcements: Announcements) -> TTSService:
        voices.append(SpokenVoice(announcements))
        return voices[-1]

    def withdraw() -> None:
        change = phones.control.patch(f"/api/control/people/{home.sara.id}", json={"voice_enabled": False})
        assert change.is_success

    async def play() -> None:
        async with Stage(home, speech) as desk:
            [voice], speaker = voices, desk.loudspeaker
            await desk.hears(home.sara)

            async def end() -> None:
                if how == "withdrawn":
                    await asyncio.to_thread(withdraw)
                elif how == "interrupted":
                    await desk.interrupt()
                    await asyncio.sleep(0.1)
                elif how == "ended":
                    await desk.worker.cancel()

            if stage == "before":
                _before_synthesis(desk, withdraw if how == "withdrawn" else None)
            elif stage == "synthesis":
                voice.wait, voice.error = asyncio.Event(), how == "error"
            else:
                speaker.pause_after = 2 * CHUNK_SECONDS
            reminder = home.remind(home.sara, MARKED)
            assert await home.delivery.router.run() == []
            if stage == "synthesis":
                assert voice.wait is not None
                await until(lambda: len(voice.texts) == 1)
                await end()
                voice.wait.set()
            elif stage == "loudspeaker":
                await asyncio.wait_for(speaker.handoff.wait(), 10)
                if how == "error":
                    _breaks(desk, voice.texts[0])
                await end()
                speaker.reading.set()
            if (stage, how) == ("loudspeaker", "error"):
                await asyncio.sleep(0.2)
                home.clock.advance(SAY_SECONDS)  # An output that is gone may not report back.
            [(kind, why)] = await rounds(home, 1)
            assert kind == "queued" and why in ((reason,) if reason else ("withdrawn", "speech_failed"))

            await asyncio.sleep(0.2)
            heard = speaker.heard(1)
            assert heard < REMINDER_SECONDS / 2 if stage == "loudspeaker" else heard == 0
            assert len(voice.texts) == (stage != "before")
            # Nothing the PC app is told and nothing a later turn can see holds a word of it.
            seen = repr([speaker.messages, desk.before.texts, desk.after.texts, desk.context.messages])
            assert not [word for word in WORDS if word[:5] in seen]
            assert await home.round() == []  # It is not said again.
            [note] = phones.notifications(sara)
            assert (note["id"], note["spoken"], note["text"]) == (reminder.id, False, MARKED)

    scene(play)
    assert home.delivery.book.outbox(home.sara.id)[0].played_at is None
    written = "".join(every_log)
    assert not [word for word in WORDS if word[:5] in written]
    if how == "error":  # The kind of the failure is there to find its cause.
        assert ("Error writing" if stage == "loudspeaker" else "ValueError") in written


def _before_synthesis(desk: Stage, withdraw: Callable[[], None] | None) -> None:
    """Right before speech synthesis gets the text, the reminder is withdrawn or its check fails."""
    synthesise = desk.announcements.synthesise

    def look(number: int) -> bool:
        announcement = desk.announcements._waiting[number]
        if withdraw is not None:
            withdraw()
        else:

            def fails() -> bool:
                raise ValueError(f"cannot check '{announcement.text}'")

            announcement.allowed = fails
        return synthesise(number)

    desk.announcements.synthesise = look  # type: ignore[method-assign]


def _breaks(desk: Stage, text: str) -> None:
    """The output only ever gets audio. Even an error with the whole sentence would not show it."""

    async def refuse(_frame: OutputAudioRawFrame, _permit: SpeechPermit | None) -> bool:
        raise RuntimeError(f"no loudspeaker for '{text}'")

    desk.loudspeaker.write_block = refuse  # type: ignore[method-assign, assignment]
