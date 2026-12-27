"""Urgency overrides the quiet hours and nothing else: not a missing voice, not a guest, not a no.

All of this happens within the quiet hours, so that only the urgency can make Pebbo speak at all. What
holds for every reminder is tested in ``test_delivery.py``.
"""

import asyncio

import pytest
from consents import pause
from test_delivery import (
    CHUNK_SECONDS,
    GUEST,
    MINUTE,
    REMINDER_SECONDS,
    UNSURE,
    Home,
    Phones,
    Stage,
    moment,
    rounds,
    scene,
    settings,
)

from pebbo.delivery.book import URGENT_ESCALATE_SECONDS, DeliverySettings

__all__ = ["settings"]  # A fixture for every test here.

NIGHT = moment(1, 13, 22, 30)
# What the person themselves can say or take back, and whose voice Pebbo may hear besides theirs.
OWN_CHOICE = ["away", "speech off", "consent taken back", "voice paused"]
OTHERS = {"guest": GUEST, "unclear voice": UNSURE, "second person": 0}


def choose(home: Home, choice: str) -> None:
    if choice == "away":
        home.delivery.book.save_settings(home.sara.id, DeliverySettings(away=True))
    elif choice == "speech off":
        home.delivery.book.save_settings(home.sara.id, DeliverySettings(speak=False))
    elif choice == "consent taken back":
        home.store.withdraw_voice(home.sara.id)
    else:
        pause(home.store, home.sara)


def test_an_urgent_reminder_is_said_at_night_to_the_person_alone() -> None:
    """Without this the tests below would prove nothing."""
    home = Home(at=NIGHT)
    home.hear(home.desk(), home.sara)
    home.remind(home.sara, "Tee")
    home.remind(home.sara, "Tabletten", urgent=True)
    assert sorted(home.run()) == [("queued", "quiet_hours"), ("spoken", None)]
    assert home.said == [("desk", "Sara, ich soll dich erinnern: Tabletten.")]


@pytest.mark.parametrize(
    ("why", "reason"),
    [
        ("nobody recognised", "unknown"),
        ("only an unclear voice", "unknown"),
        ("only a guest", "unknown"),
        ("guest", "others_present"),
        ("unclear voice", "others_present"),
        ("second person", "others_present"),
        ("away", "away"),
        ("speech off", "speech_off"),
        ("consent taken back", "unknown"),
        ("voice paused", "unknown"),
    ],
)
def test_urgency_does_not_make_pebbo_speak(why: str, reason: str) -> None:
    home = Home(at=NIGHT)
    api = Phones(home)
    _, sara = api.pair(home.sara)
    desk = home.desk()
    if why == "only an unclear voice":
        home.hear(desk, UNSURE)
    elif why == "only a guest":
        home.hear(desk, GUEST)
    elif why != "nobody recognised":
        home.hear(desk, home.sara)
    if why in OTHERS:
        home.hear(desk, OTHERS[why] or home.alex)
    if why in OWN_CHOICE:
        choose(home, why)
    reminder = home.remind(home.sara, "Tabletten", urgent=True)

    assert home.run() == [("queued", reason)]
    assert home.said == []
    assert [(n["id"], n["urgent"], n["spoken"]) for n in api.notifications(sara)] == [
        (reminder.id, True, False)
    ]


@pytest.mark.parametrize("blocks", [0, 1])
@pytest.mark.parametrize("change", [*OWN_CHOICE, *OTHERS])
def test_urgency_does_not_keep_pebbo_speaking(change: str, blocks: int) -> None:
    """It happens when the first block of audio is about to go to the body, or right after it."""
    home = Home(at=NIGHT)
    api = Phones(home)
    _, sara = api.pair(home.sara)

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.sara)
            speaker = stage.loudspeaker
            speaker.pause_after = blocks * CHUNK_SECONDS
            reminder = home.remind(home.sara, urgent=True)
            assert await home.delivery.router.run() == []
            await asyncio.wait_for(speaker.handoff.wait(), 10)
            try:
                if change in OTHERS:
                    await stage.begins_to_speak()
                else:
                    await asyncio.to_thread(choose, home, change)
            finally:
                speaker.reading.set()
            # Once a voice stopped it, Pebbo does not claim to know that nothing was heard.
            untouched = blocks == 0 and change not in OTHERS
            assert await rounds(home, 1) == [("queued", "withdrawn" if untouched else "speech_failed")]
            if change in OTHERS:
                await stage.stops_speaking(OTHERS[change] or home.alex)
            await asyncio.sleep(0.3)
            assert speaker.heard(1) == pytest.approx(blocks * CHUNK_SECONDS)
            assert await home.round() == [] and len(stage.voice.texts) == 1, "it does not start again"
            listed = api.notifications(sara)
            assert [(n["id"], n["urgent"], n["spoken"]) for n in listed] == [(reminder.id, True, False)]

    scene(play)


def test_played_to_the_end_is_not_acknowledged() -> None:
    """Pebbo knows that the body played it, not that anybody listened."""
    home = Home(at=NIGHT)
    api = Phones(home)
    _, sara = api.pair(home.sara)

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.sara)
            home.remind(home.sara, urgent=True)
            assert await rounds(home, 1) == [("spoken", None)]
            assert stage.loudspeaker.heard(1) == pytest.approx(REMINDER_SECONDS)

    scene(play)
    (waiting,) = home.delivery.book.open()
    assert waiting.played_at is not None and api.notifications(sara) == []

    home.clock.advance(URGENT_ESCALATE_SECONDS)
    assert home.run() == [("queued", "unacknowledged")]
    # That the phone fetched it is no acknowledgement either.
    for _ in range(2):
        assert [(n["id"], n["spoken"]) for n in api.notifications(sara)] == [(waiting.reminder_id, True)]
    home.clock.advance(10 * MINUTE)
    assert home.run() == [] and len(home.delivery.book.open()) == 1
    assert api.acknowledge(sara, [waiting.reminder_id]) == 204
    assert home.delivery.book.open() == [] and api.notifications(sara) == []


def test_what_the_body_took_but_did_not_play_to_the_end_was_not_said() -> None:
    home = Home(at=NIGHT)
    api = Phones(home)
    _, sara = api.pair(home.sara)

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.sara)
            stage.loudspeaker.takes = REMINDER_SECONDS / 2
            reminder = home.remind(home.sara, urgent=True)
            # At once, not only after the minute an urgent reminder waits for its acknowledgement.
            assert await rounds(home, 1) == [("queued", "speech_failed")]
            assert stage.loudspeaker.heard(1) > 0
            assert [(n["id"], n["spoken"]) for n in api.notifications(sara)] == [(reminder.id, False)]

    scene(play)
