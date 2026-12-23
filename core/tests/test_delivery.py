"""Private reminders reach the right person: by voice only when it is safe, otherwise by phone.

Time is a fake clock. Voices are reported the way the conversation reports them, and one
test runs them through the real speaker tap. People, phones and reminders are synthetic.
"""

import asyncio
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from clients import local_client
from fastapi.testclient import TestClient
from pipecat.frames.frames import (
    Frame,
    InputAudioRawFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection

from pebbo import phones
from pebbo.app import create_app
from pebbo.delivery import Delivery, OutboxEvent, Step, delivery_for, use_delivery
from pebbo.delivery.book import DeliverySettings
from pebbo.delivery.whereabouts import APP_SECONDS, IDENTIFY_SECONDS, Whereabouts
from pebbo.people.speaker import MIN_SECONDS, SAMPLE_RATE, Identification
from pebbo.reminders import ReminderScheduler
from pebbo.store import Person, Reminder, Store
from pebbo.voice.session import ConversationState
from pebbo.voice.speaker_tap import SpeakerTap

ZONE = ZoneInfo("Europe/Zurich")
GUEST = "guest"
UNCLEAR = "unclear"
MINUTE = 60.0
HOUR = 3600.0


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
    """One Pebbo instance with two people, a fake clock and bodies that record what they say."""

    def __init__(self, path: Path | str = ":memory:", at: float = NOON, clock: Clock | None = None) -> None:
        self.clock = clock or Clock(at)
        self.store = Store(path)
        self.delivery = use_delivery(self.store, Delivery(self.store, self.clock))
        self.said: list[tuple[str, str]] = []
        people = {person.name: person for person in self.store.people()}
        self.sara = people.get("Sara") or self.store.add_person("Sara", "owner")
        self.alex = people.get("Alex") or self.store.add_person("Alex", "adult")

    def body(self, name: str, *, broken: bool = False) -> object:
        """Connect a conversation of the PC app or a body."""
        source = object()

        async def speak(text: str) -> None:
            if broken:
                raise RuntimeError("The speaker is gone.")
            self.said.append((name, text))

        self.delivery.router.connect(speak, source)
        return source

    def hear(self, source: object, who: Person | str, *, fresh: bool = True) -> None:
        """Someone spoke in a conversation and the identification finished."""
        heard = self.delivery.whereabouts
        ticket = heard.voice_started(source)
        if isinstance(who, Person):
            heard.voice_recognised(ticket, who.id, fresh=fresh)
        elif who == GUEST:
            heard.voice_guest(ticket)
        else:
            heard.voice_unclear(ticket)

    def remind(
        self, person: Person, text: str = "Tee", *, after: float = 0.0, urgent: bool = False
    ) -> Reminder:
        reminder = self.store.add_reminder(person.id, text, self.clock() + after)
        if urgent:
            assert self.delivery.book.set_urgent(reminder.id, True)
        return reminder

    def run(self) -> list[tuple[str, str | None]]:
        steps: list[Step] = asyncio.run(self.delivery.router.run())
        return [(step.kind, step.reason) for step in steps]

    def place(self, person: Person) -> str:
        return self.delivery.assess(person.id).place

    def outbox(self, person: Person) -> list[str]:
        return [item.text for item in self.delivery.book.outbox(person.id)]

    def status(self, reminder: Reminder) -> str:
        stored = self.store.reminder_by_id(reminder.id)
        assert stored is not None
        return stored.status


# Where someone is -----------------------------------------------------------


def test_a_recognised_voice_is_near_then_home_then_unknown() -> None:
    home = Home()
    desk = home.body("desk")
    assert home.place(home.sara) == "unknown"

    home.hear(desk, home.sara)
    assert home.delivery.assess(home.sara.id).source is desk
    assert home.place(home.sara) == "near" and home.place(home.alex) == "unknown"

    home.clock.advance(10 * MINUTE + 1)
    assert home.place(home.sara) == "home"
    assert home.delivery.assess(home.sara.id).source is None
    home.clock.advance(50 * MINUTE)
    assert home.place(home.sara) == "unknown"


def test_the_near_time_can_be_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PEBBO_PRESENCE_NEAR_MINUTES", "2")
    home = Home()
    home.hear(home.body("desk"), home.sara)
    home.clock.advance(2 * MINUTE + 1)
    assert home.place(home.sara) == "home"

    monkeypatch.setenv("PEBBO_PRESENCE_NEAR_MINUTES", "viel")
    assert Whereabouts().near_after == 10 * MINUTE


def test_a_guest_stops_private_speech_on_every_body_at_once() -> None:
    home = Home()
    desk, kitchen = home.body("desk"), home.body("kitchen")
    home.hear(desk, home.sara)
    assert home.place(home.sara) == "near"

    home.hear(kitchen, GUEST)
    blocked = home.delivery.assess(home.sara.id)
    assert (blocked.place, blocked.source, blocked.company) == ("home", None, True)

    # Sara speaking again does not send the guest away.
    home.clock.advance(MINUTE)
    home.hear(desk, home.sara)
    assert home.place(home.sara) == "home"
    home.clock.advance(9 * MINUTE + 1)
    assert home.place(home.sara) == "near"


def test_speech_blocks_before_anyone_knows_who_it_is() -> None:
    home = Home()
    desk, kitchen = home.body("desk"), home.body("kitchen")
    home.hear(desk, home.sara)
    heard = home.delivery.whereabouts

    ticket = heard.voice_started(kitchen)
    assert home.place(home.sara) == "home"
    heard.voice_recognised(ticket, home.sara.id)
    assert home.delivery.assess(home.sara.id).source is kitchen

    # An identification that never finishes counts as an unclear voice.
    heard.voice_started(kitchen)
    home.clock.advance(IDENTIFY_SECONDS + 1)
    assert home.place(home.sara) == "home"
    home.hear(desk, home.sara)
    assert home.place(home.sara) == "near"


def test_an_unclear_voice_blocks_until_the_person_is_recognised_again() -> None:
    home = Home()
    desk = home.body("desk")
    home.hear(desk, home.sara)

    home.hear(desk, UNCLEAR)  # "ok" is too short to tell whose voice it is
    assert home.place(home.sara) == "home"
    home.hear(desk, home.sara, fresh=False)  # may hold someone else's words from before
    assert home.place(home.sara) == "home"
    home.hear(desk, home.sara)
    assert home.place(home.sara) == "near"


def test_identifications_that_finish_out_of_order_do_not_unblock() -> None:
    home = Home()
    desk = home.body("desk")
    heard = home.delivery.whereabouts
    first = heard.voice_started(desk)
    second = heard.voice_started(desk)

    heard.voice_unclear(second)
    heard.voice_recognised(first, home.sara.id)
    assert home.place(home.sara) == "home"


def test_two_household_members_block_each_other() -> None:
    home = Home()
    desk = home.body("desk")
    home.hear(desk, home.sara)
    home.clock.advance(MINUTE)
    home.hear(desk, home.alex)

    assert home.place(home.sara) == "home" and home.place(home.alex) == "home"
    home.clock.advance(9 * MINUTE + 1)  # Sara was last heard more than ten minutes ago
    assert home.place(home.sara) == "home" and home.place(home.alex) == "near"


def test_the_phone_says_home_or_away_but_never_near() -> None:
    home = Home()
    heard = home.delivery.whereabouts
    heard.app_seen(home.sara.id, 1, "home")
    assert heard.assess(home.sara.id).place == "home"
    assert heard.assess(home.alex.id).place == "unknown"

    home.clock.advance(APP_SECONDS + 1)
    assert heard.assess(home.sara.id).place == "unknown"

    heard.app_seen(home.sara.id, 1, "remote")
    assert heard.assess(home.sara.id).place == "away"
    assert [signal.source for signal in heard.signals(home.sara.id)] == ["app_remote"]


def test_signals_that_contradict_each_other_are_unknown() -> None:
    home = Home()
    desk = home.body("desk")
    heard = home.delivery.whereabouts
    heard.app_seen(home.sara.id, 1, "remote")
    home.hear(desk, home.sara)
    assert heard.assess(home.sara.id) == heard.assess(home.sara.id).__class__("unknown")

    # Two phones of one person, one at home and one away.
    heard.app_seen(home.alex.id, 2, "home")
    heard.app_seen(home.alex.id, 3, "remote")
    assert heard.assess(home.alex.id).place == "unknown"
    # Only phones that are still paired count.
    assert heard.assess(home.alex.id, phones={2}).place == "home"
    assert heard.assess(home.alex.id, phones=set()).place == "unknown"


def test_the_away_switch_and_switched_off_voice_recognition_win() -> None:
    home = Home()
    desk = home.body("desk")
    home.hear(desk, home.sara)
    heard = home.delivery.whereabouts

    assert heard.assess(home.sara.id, away=True).place == "away"
    assert heard.assess(home.sara.id, voice=False).place == "unknown"
    assert heard.signals(home.sara.id, voice=False) == []

    home.store.update_person(home.sara.id, voice_enabled=False)
    assert home.place(home.sara) == "unknown"


def test_presence_is_kept_in_memory_only(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    home = Home(path)
    desk = home.body("desk")
    home.hear(desk, home.sara)
    home.hear(desk, GUEST)
    home.delivery.whereabouts.app_seen(home.alex.id, 1, "remote")
    home.store.close()

    with sqlite3.connect(path) as db:
        tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        rows = {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in tables}  # noqa: S608
    assert rows["delivery_settings"] == 0 and rows["open_deliveries"] == 0 and rows["served_deliveries"] == 0

    restarted = Home(path, clock=home.clock)
    assert restarted.place(restarted.sara) == "unknown" and restarted.place(restarted.alex) == "unknown"


def test_a_removed_person_leaves_no_signals_for_the_next_one(tmp_path: Path) -> None:
    store = Store(tmp_path / "pebbo.sqlite3")
    store.add_person("Sara", "owner")
    alex = store.add_person("Alex", "adult")
    delivery = delivery_for(store)
    assert delivery_for(store) is delivery
    client = local_client(create_app(store=store))
    delivery.whereabouts.voice_recognised(delivery.whereabouts.voice_started(object()), alex.id)
    assert delivery.assess(alex.id).place == "near"

    assert client.delete(f"/api/control/people/{alex.id}").status_code == 204
    again = store.add_person("Kim", "adult")
    assert again.id == alex.id
    assert delivery.assess(again.id).place == "unknown"


# Saying it or handing it to the phone -----------------------------------------


def test_a_reminder_is_said_only_where_the_person_was_just_recognised() -> None:
    home = Home()
    desk = home.body("desk")
    home.body("kitchen")
    reminder = home.remind(home.sara, "Paket mitnehmen")
    home.hear(desk, home.sara)

    assert home.run() == [("spoken", None)]
    assert home.said == [("desk", "Sara, ich soll dich erinnern: Paket mitnehmen.")]
    assert home.status(reminder) == "delivered" and home.outbox(home.sara) == []
    assert home.run() == [] and len(home.said) == 1


def test_without_a_recognised_voice_the_reminder_goes_to_the_phone_at_once() -> None:
    home = Home()
    home.body("desk")
    later = home.remind(home.sara, "Später", after=HOUR)
    home.remind(home.sara, "Paket mitnehmen")
    home.remind(home.alex, "Schlüssel")

    assert home.run() == [("queued", "unknown"), ("queued", "unknown")]
    assert home.said == []
    assert home.outbox(home.sara) == ["Paket mitnehmen"] and home.outbox(home.alex) == ["Schlüssel"]
    assert home.status(later) == "pending"
    assert home.run() == []


@pytest.mark.parametrize(
    ("company", "reason"),
    [(GUEST, "others_present"), (UNCLEAR, "others_present"), ("alex", "others_present")],
)
def test_nothing_private_is_said_when_someone_else_may_listen(company: str, reason: str) -> None:
    home = Home()
    desk, kitchen = home.body("desk"), home.body("kitchen")
    home.hear(desk, home.sara)
    home.hear(kitchen, home.alex if company == "alex" else company)
    home.remind(home.sara)

    assert home.run() == [("queued", reason)]
    assert home.said == [] and home.outbox(home.sara) == ["Tee"]


def test_a_guest_who_arrives_just_before_the_reminder_keeps_it_silent() -> None:
    home = Home()
    desk = home.body("desk")
    home.hear(desk, home.sara)
    home.remind(home.sara, after=30)
    assert home.run() == []

    home.clock.advance(29)
    ticket = home.delivery.whereabouts.voice_started(desk)  # the guest starts to speak
    home.clock.advance(1)
    assert home.run() == [("queued", "others_present")]
    home.delivery.whereabouts.voice_guest(ticket)
    assert home.run() == [] and home.said == []


def test_a_reminder_that_was_never_said_is_said_once_when_it_becomes_safe() -> None:
    home = Home()
    desk = home.body("desk")
    home.hear(desk, GUEST)
    home.remind(home.sara)
    assert home.run() == [("queued", "unknown")]

    home.clock.advance(15 * MINUTE)
    home.hear(desk, home.sara)
    assert home.run() == [("spoken", None)]
    assert len(home.said) == 1 and home.said[0][1].startswith("Sara, du hattest eine Erinnerung für ")
    # It stays in the outbox until someone acknowledges it, and is never said again.
    home.clock.advance(HOUR)
    home.hear(desk, home.sara)
    assert home.run() == [] and len(home.said) == 1 and home.outbox(home.sara) == ["Tee"]


def test_the_persons_own_settings_can_keep_pebbo_silent() -> None:
    home = Home()
    desk = home.body("desk")
    home.hear(desk, home.sara)
    home.hear(desk, home.sara)
    home.delivery.book.save_settings(home.sara.id, DeliverySettings(speak=False))
    home.remind(home.sara)
    assert home.run() == [("queued", "speech_off")]

    alex = Home()
    desk = alex.body("desk")
    alex.hear(desk, alex.alex)
    alex.delivery.book.save_settings(
        alex.alex.id, DeliverySettings(away=True, away_until=alex.clock() + 30 * MINUTE)
    )
    alex.remind(alex.alex, "Erste")
    assert alex.place(alex.alex) == "away"
    assert alex.run() == [("queued", "away")] and alex.said == []

    # The switch turns itself off. What is already in the outbox is then said once.
    alex.clock.advance(30 * MINUTE)
    alex.hear(desk, alex.alex)
    alex.remind(alex.alex, "Zweite")
    assert alex.run() == [("spoken", None), ("spoken", None)]


def test_no_body_is_connected_where_the_voice_was_heard() -> None:
    home = Home()
    gone = object()
    home.body("kitchen")
    home.hear(gone, home.sara)
    home.remind(home.sara)

    assert home.run() == [("queued", "no_body")]
    assert home.said == []


def test_a_conversation_without_a_source_never_hears_private_reminders() -> None:
    home = Home()
    scheduler = ReminderScheduler(home.store)
    heard: list[str] = []

    async def speak(text: str) -> None:
        heard.append(text)

    scheduler.connect(speak)
    home.remind(home.sara)

    assert asyncio.run(scheduler.deliver_due()) == 0
    assert heard == [] and home.outbox(home.sara) == ["Tee"]
    assert asyncio.run(scheduler.announce("Guten Morgen!")) == 1 and heard == ["Guten Morgen!"]
    scheduler.disconnect(speak)
    assert asyncio.run(scheduler.announce("Guten Morgen!")) == 0


# Quiet hours, urgency and the clock -------------------------------------------


def test_quiet_hours_send_reminders_to_the_phone_unless_they_are_urgent() -> None:
    home = Home(at=moment(1, 13, 23))
    desk = home.body("desk")
    home.hear(desk, home.sara)
    home.remind(home.sara, "Leise")
    home.remind(home.sara, "Herd aus", urgent=True)

    assert sorted(home.run()) == [("queued", "quiet_hours"), ("spoken", None)]
    assert home.said == [("desk", "Sara, ich soll dich erinnern: Herd aus.")]
    assert home.outbox(home.sara) == ["Leise"]


def test_urgency_never_beats_privacy() -> None:
    home = Home(at=moment(1, 13, 23))
    desk = home.body("desk")
    home.hear(desk, home.sara)
    home.hear(desk, GUEST)
    home.remind(home.sara, "Herd aus", urgent=True)

    assert home.run() == [("queued", "others_present")]
    assert home.delivery.book.outbox(home.sara.id)[0].urgent is True


def test_each_person_has_their_own_quiet_hours() -> None:
    home = Home(at=moment(1, 13, 21))
    desk = home.body("desk")
    book = home.delivery.book
    book.save_settings(
        home.sara.id, DeliverySettings(quiet_mode="own", quiet_start="20:00", quiet_end="06:00")
    )
    home.hear(desk, home.sara)
    home.remind(home.sara, "Früh ruhig")
    assert home.run() == [("queued", "quiet_hours")]

    home.clock.at = moment(1, 13, 23, 30)
    book.save_settings(home.sara.id, DeliverySettings(quiet_mode="off"))
    home.hear(desk, home.sara)
    home.remind(home.sara, "Nachteule")
    assert ("spoken", None) in home.run()

    # Unreadable hours fall back to the household's.
    broken = DeliverySettings(quiet_mode="own", quiet_start="25:99", quiet_end="07:00")
    assert broken.quiet_at(moment(1, 13, 23)) and not broken.quiet_at(moment(1, 13, 12))


def test_quiet_hours_follow_the_local_clock_when_summer_time_starts() -> None:
    # On 28 March 2027 the clocks jump from 02:00 to 03:00, the night is an hour shorter.
    quiet = DeliverySettings()
    assert quiet.quiet_at(moment(3, 27, 22))
    assert quiet.quiet_at(moment(3, 28, 3, 30))
    assert quiet.quiet_at(moment(3, 28, 6, 59))
    assert not quiet.quiet_at(moment(3, 28, 7))
    assert moment(3, 28, 7) - moment(3, 27, 22) == 8 * HOUR

    home = Home(at=moment(3, 28, 6, 59))
    desk = home.body("desk")
    home.hear(desk, home.sara)
    home.remind(home.sara)
    assert home.run() == [("queued", "quiet_hours")]
    home.clock.advance(MINUTE)
    assert home.run() == [("spoken", None)]


def test_the_repeated_hour_when_summer_time_ends_delivers_once() -> None:
    # On 31 October 2027 the hour from 02:00 to 03:00 happens twice.
    first, second = moment(10, 31, 2, 30, fold=0), moment(10, 31, 2, 30, fold=1)
    assert second - first == HOUR
    home = Home(at=first - MINUTE)
    desk = home.body("desk")
    reminder = home.remind(home.sara, "Herd aus", after=MINUTE, urgent=True)

    home.hear(desk, home.sara)
    home.clock.advance(MINUTE)
    assert home.run() == [("spoken", None)]
    # A minute later, not an hour later or earlier, it also goes to the phone.
    home.clock.advance(59)
    assert home.run() == []
    home.clock.advance(1)
    assert home.run() == [("queued", "unacknowledged")]

    home.clock.at = second
    home.hear(desk, home.sara)
    assert home.run() == [] and len(home.said) == 1
    assert [item.due_at for item in home.delivery.book.outbox(home.sara.id)] == [reminder.due_at]


def test_the_away_switch_ends_at_its_time_also_across_the_time_change() -> None:
    home = Home(at=moment(3, 27, 23))
    home.delivery.book.save_settings(
        home.sara.id, DeliverySettings(away=True, away_until=home.clock() + 8 * HOUR)
    )
    home.clock.at = moment(3, 28, 7, 59)
    assert home.place(home.sara) == "away"
    home.clock.at = moment(3, 28, 8)
    assert home.place(home.sara) == "unknown"


# Answers and escalation ---------------------------------------------------------


def test_a_reminder_nobody_answers_also_goes_to_the_phone_after_a_while() -> None:
    home = Home()
    desk = home.body("desk")
    home.hear(desk, home.sara)
    home.remind(home.sara)
    assert home.run() == [("spoken", None)]

    home.clock.advance(179)
    assert home.run() == [] and home.outbox(home.sara) == []
    home.clock.advance(1)
    assert home.run() == [("queued", "unacknowledged")]
    item = home.delivery.book.outbox(home.sara.id)[0]
    assert item.escalated and item.spoken_at == NOON and item.queued_at == NOON + 180
    home.clock.advance(HOUR)
    assert home.run() == [] and len(home.said) == 1


def test_the_wait_is_shorter_for_urgent_reminders_and_can_be_set_per_person() -> None:
    home = Home()
    desk = home.body("desk")
    home.delivery.book.save_settings(home.sara.id, DeliverySettings(escalate_seconds=600))
    home.delivery.book.save_settings(home.alex.id, DeliverySettings(escalate_seconds=5))
    assert home.delivery.book.settings(home.alex.id).escalate_seconds == 30
    home.hear(desk, home.sara)
    home.remind(home.sara, "Tee")
    home.remind(home.sara, "Herd aus", urgent=True)
    assert home.run() == [("spoken", None), ("spoken", None)]

    home.clock.advance(60)
    assert home.run() == [("queued", "unacknowledged")] and home.outbox(home.sara) == ["Herd aus"]
    home.clock.advance(539)
    assert home.run() == []
    home.clock.advance(1)
    assert home.run() == [("queued", "unacknowledged")]


def test_the_persons_own_sentence_after_the_reminder_acknowledges_it() -> None:
    home = Home()
    desk = home.body("desk")
    home.hear(desk, home.sara)
    reminder = home.remind(home.sara)
    assert home.run() == [("spoken", None)]

    home.clock.advance(20)
    home.hear(desk, home.sara)
    assert home.run() == [("acknowledged", None)]
    home.clock.advance(HOUR)
    assert home.run() == [] and home.outbox(home.sara) == [] and home.delivery.book.open() == []
    assert home.status(reminder) == "delivered"


def test_what_is_no_clear_answer_does_not_acknowledge() -> None:
    home = Home()
    desk, kitchen = home.body("desk"), home.body("kitchen")
    home.hear(desk, home.sara)
    home.remind(home.sara, "Paket mitnehmen")
    assert home.run() == [("spoken", None)]

    home.clock.advance(1)
    home.hear(desk, home.sara)  # began while Pebbo was still saying it
    assert home.run() == []
    home.clock.advance(20)
    home.hear(desk, UNCLEAR)  # "ok": too short to tell whose voice it is
    home.hear(desk, GUEST)
    home.hear(kitchen, home.sara)  # another body, where the reminder was not said
    assert home.run() == []

    home.clock.advance(160)
    assert home.run() == [("queued", "unacknowledged")]
    # After the wait only the phone acknowledges.
    home.hear(desk, home.sara)
    assert home.run() == [] and home.outbox(home.sara) == ["Paket mitnehmen"]


def test_a_speaker_that_fails_sends_the_reminder_to_the_phone() -> None:
    home = Home()
    desk = home.body("desk", broken=True)
    home.hear(desk, home.sara)
    home.remind(home.sara)

    assert home.run() == [("queued", "speech_failed")]
    assert home.said == [] and home.outbox(home.sara) == ["Tee"]
    assert home.run() == []


def test_two_checks_at_the_same_time_say_a_reminder_once() -> None:
    home = Home()
    desk = home.body("desk")
    home.hear(desk, home.sara)
    home.remind(home.sara)

    async def twice() -> list[list[Step]]:
        return list(await asyncio.gather(home.delivery.router.run(), home.delivery.router.run()))

    first, second = asyncio.run(twice())
    assert len(first) + len(second) == 1 and len(home.said) == 1
    assert home.delivery.book.mark_spoken(home.delivery.book.open()[0].reminder_id, home.clock()) is False


# Restarts, a core that was off, cancelled reminders --------------------------------


def test_a_restart_never_says_a_reminder_twice(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    home = Home(path)
    desk = home.body("desk")
    home.hear(desk, home.sara)
    home.remind(home.sara)
    assert home.run() == [("spoken", None)]
    home.store.close()

    home.clock.advance(30)
    restarted = Home(path, clock=home.clock)
    desk = restarted.body("desk")
    restarted.hear(desk, restarted.sara)
    assert restarted.run() == []
    # What was said before the restart cannot be answered by voice any more.
    restarted.clock.advance(30)
    restarted.hear(desk, restarted.sara)
    assert restarted.run() == []
    restarted.clock.advance(120)
    assert restarted.run() == [("queued", "unacknowledged")]
    assert restarted.said == [] and restarted.outbox(restarted.sara) == ["Tee"]
    restarted.store.close()

    again = Home(path, clock=home.clock)
    again.hear(again.body("desk"), again.sara)
    assert again.run() == [] and again.said == [] and again.outbox(again.sara) == ["Tee"]


def test_a_crash_between_the_note_and_the_voice_still_delivers(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    home = Home(path)
    reminder = home.remind(home.sara)
    home.delivery.book.take_due(home.clock())
    assert home.delivery.book.mark_spoken(reminder.id, home.clock())  # written, then the core dies
    home.store.close()

    restarted = Home(path, clock=home.clock)
    restarted.hear(restarted.body("desk"), restarted.sara)
    assert restarted.run() == []
    restarted.clock.advance(180)
    assert restarted.run() == [("queued", "unacknowledged")] and restarted.said == []


def test_reminders_that_became_due_while_the_core_was_off_go_to_the_phone(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    home = Home(path)
    desk = home.body("desk")
    home.hear(desk, home.sara)
    home.remind(home.sara, "Verpasst", after=MINUTE)
    home.remind(home.sara, "Morgen", after=24 * HOUR)
    assert home.run() == []
    home.store.close()

    home.clock.advance(2 * HOUR)
    restarted = Home(path, clock=home.clock)
    restarted.body("desk")
    assert restarted.run() == [("queued", "unknown")]
    assert restarted.said == [] and restarted.outbox(restarted.sara) == ["Verpasst"]
    assert restarted.delivery.book.outbox(restarted.sara.id)[0].due_at == NOON + MINUTE


def test_a_cancelled_reminder_is_never_delivered() -> None:
    home = Home()
    desk = home.body("desk")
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
    assert api.acknowledge(sara, ids=[reminder.id]) == 204
    assert events[1:] == [OutboxEvent("closed", reminder.id, home.sara.id, True)]
    assert "Arzt" not in repr(events)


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

    def acknowledge(self, headers: dict[str, str], **body: Any) -> int:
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

    assert api.acknowledge(sara, ids=[due.id, other.id, later.id, 999]) == 204
    assert [n["id"] for n in api.notifications(sara)] == [earlier.id]
    assert [n["id"] for n in api.notifications(alex)] == [other.id]
    assert home.status(later) == "pending" and home.status(due) == "delivered"
    # Asking again changes nothing, and a lost answer can simply be repeated.
    assert api.acknowledge(sara, ids=[due.id]) == 204
    assert api.acknowledge(sara) == 422
    assert api.wifi.get("/api/app/notifications").status_code == 401


def test_two_phones_of_one_person_share_the_outbox() -> None:
    home = Home()
    api = Phones(home)
    _, first = api.pair(home.sara, "Handy")
    _, second = api.pair(home.sara, "Tablet")
    reminder = home.remind(home.sara)
    home.run()

    assert [n["id"] for n in api.notifications(first)] == [reminder.id]
    assert [n["id"] for n in api.notifications(second)] == [reminder.id]
    assert api.acknowledge(second, ids=[reminder.id]) == 204
    assert api.notifications(first) == [] and api.notifications(second) == []
    assert api.acknowledge(first, ids=[reminder.id]) == 204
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

    # An older app acknowledges by time. That covers only what this phone was given.
    assert api.acknowledge(awake, until=home.clock() + HOUR) == 204
    assert api.acknowledge(asleep, ids=[unseen.id, shown.id]) == 204
    assert [n["text"] for n in api.notifications(asleep)] == ["Noch nie gezeigt"]
    assert [n["id"] for n in api.notifications(awake)] == [unseen.id]
    assert api.acknowledge(awake, until=home.clock()) == 204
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
    assert api.acknowledge(sara, ids=[first.id, second.id]) == 204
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
    assert api.acknowledge(old, ids=[reminder.id]) == 401
    # The removed phone no longer says where its person is.
    assert home.place(home.sara) == "unknown"
    assert home.delivery.acknowledge(_phone(old_id, home.sara), ids=[reminder.id]) == []

    _, new = api.pair(home.sara, "Neues Handy")
    assert [n["id"] for n in api.notifications(new)] == [reminder.id]
    assert api.acknowledge(new, ids=[reminder.id]) == 204
    assert home.run() == [] and home.delivery.book.open() == []


def _phone(phone_id: int, person: Person) -> Any:
    from pebbo.store import Phone

    return Phone(phone_id, person.id, "Entfernt", 0.0, None, 0.0)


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
    loopback = TestClient(api.app, client=("127.0.0.1", 50000))
    assert loopback.get("/api/app/me", headers=sara).status_code == 200
    assert home.place(home.sara) == "unknown"

    assert api.wifi.get("/api/app/me", headers=sara).status_code == 200
    assert home.place(home.sara) == "home" and home.place(home.alex) == "unknown"
    # Being home is not being near: the reminder still goes to the phone.
    home.body("desk")
    home.remind(home.sara)
    assert home.run() == [("queued", "not_near")] and home.said == []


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
    desk = home.body("desk")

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
    desk = home.body("desk")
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
    assert (
        api.wifi.put(f"/api/app/reminders/{done.id}/urgent", json={"urgent": True}, headers=sara).status_code
        == 404
    )
    assert (
        api.wifi.put("/api/app/reminders/999/urgent", json={"urgent": True}, headers=sara).status_code == 404
    )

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


class Voices:
    """Stands in for the voice model.

    The loudness of synthetic audio says who speaks. Audio of several people sounds like the
    one who spoke first, which is the mistake the real model can make with joined stretches.
    """

    def identify(self, samples: np.ndarray) -> Identification | None:
        if len(samples) < SAMPLE_RATE * MIN_SECONDS:
            return None
        level = round(float(samples[0]) * 10)
        embedding = np.zeros(4, dtype=np.float32)
        return Identification(None if level == 9 else level, 0.2 if level == 9 else 0.9, embedding)

    def learn(self, _person_id: int, _embedding: np.ndarray) -> None:
        return None


def test_voices_from_a_real_conversation_decide_what_is_said() -> None:
    home = Home()
    scheduler = ReminderScheduler(home.store)
    state = ConversationState(home.store, Voices())  # type: ignore[arg-type]
    tap = SpeakerTap(state)
    said: list[str] = []

    async def push(_frame: Frame, _direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
        return None

    async def speak(text: str) -> None:
        said.append(text)

    tap.push_frame = push  # type: ignore[method-assign,assignment]

    async def hear(who: int, seconds: float = 2.0) -> None:
        samples = np.full(int(SAMPLE_RATE * seconds), who * 3277, dtype=np.int16)
        for frame in (
            VADUserStartedSpeakingFrame(),
            InputAudioRawFrame(audio=samples.tobytes(), sample_rate=SAMPLE_RATE, num_channels=1),
            VADUserStoppedSpeakingFrame(),
        ):
            await tap.process_frame(frame, FrameDirection.DOWNSTREAM)
        await state.settled(5)
        await asyncio.gather(*state._locating)

    async def scene() -> None:
        scheduler.connect(speak, state.voice_source)
        home.remind(home.sara, "Erste")
        assert await scheduler.deliver_due() == 0  # nobody was heard yet

        await hear(home.sara.id)
        home.remind(home.sara, "Zweite")
        assert await scheduler.deliver_due() == 2

        # The tap joins the guest's words to Sara's, and together they still sound like Sara.
        await hear(9)
        assert state.person is not None and state.person.id == home.sara.id
        assert home.place(home.sara) == "home"
        home.remind(home.sara, "Dritte")
        assert await scheduler.deliver_due() == 0
        await hear(home.sara.id)
        assert await scheduler.deliver_due() == 0  # the guest was heard a moment ago

        home.clock.advance(11 * MINUTE)
        await hear(home.sara.id, 0.5)  # on its own too short to tell whose voice it is
        assert await scheduler.deliver_due() == 0
        await hear(home.sara.id)
        assert await scheduler.deliver_due() == 1

    asyncio.run(scene())
    assert [text.rsplit(": ", 1)[1] for text in said] == ["Erste.", "Zweite.", "Dritte."]
    assert home.outbox(home.sara) == ["Erste", "Zweite", "Dritte"]


def test_a_voice_that_is_only_uncertain_is_no_guest() -> None:
    home = Home()
    state = ConversationState(home.store, None)
    embedding = np.zeros(4, dtype=np.float32)
    heard = home.delivery.whereabouts

    def report(person_id: int | None, score: float) -> None:
        ticket = heard.voice_started(state.voice_source)
        state._report(ticket, Identification(person_id, score, embedding), fresh=True)

    report(home.sara.id, 0.8)
    report(None, 0.5)  # perhaps Sara on a weak sample
    assert home.delivery.assess(home.sara.id).company
    report(home.sara.id, 0.8)
    assert home.place(home.sara) == "near"

    report(None, 0.3)  # clearly someone else
    report(home.sara.id, 0.8)
    assert home.place(home.sara) == "home"


def test_a_failing_identification_blocks_instead_of_staying_open() -> None:
    home = Home()

    class Broken:
        def identify(self, _samples: np.ndarray) -> Identification | None:
            raise RuntimeError("The model is gone.")

    state = ConversationState(home.store, Broken())  # type: ignore[arg-type]
    home.hear(state.voice_source, home.sara)
    samples = np.zeros(SAMPLE_RATE * 2, dtype=np.float32)

    async def scene() -> None:
        tasks: list[asyncio.Task[None]] = []
        state.identify_in_background(samples)
        assert state._pending is not None
        tasks.append(state._pending)
        state.identify_in_background(samples, stretch=samples)
        tasks += [state._pending, *state._locating]
        await asyncio.wait(tasks)
        assert [type(task.exception()) for task in tasks] == [RuntimeError, RuntimeError, type(None)]

    asyncio.run(scene())
    assert home.delivery.assess(home.sara.id).company
    home.hear(state.voice_source, home.sara)
    assert home.place(home.sara) == "near"
