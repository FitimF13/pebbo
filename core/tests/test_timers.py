"""Short timers at one PC app or body: for everyone, kept only there, their end said once (decision 146).

The first part calls the tools through the registry and the approvals as a conversation does, with
a clock only the test moves and a stand-in for the way to the loudspeaker. The scenes at the end
run through the pipeline as the core puts it together (see ``voice_stage``): the action agent, the
registry, the answer gate and the output order are the real ones, the audio is synthetic.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Iterator
from typing import Any

import pytest
from fake_ollama import fake_ollama
from test_turn_speakers import GUEST
from voice_stage import Stage

from pebbo import clock as wall_clock
from pebbo import timers
from pebbo.approvals.service import Approvals
from pebbo.delivery import Allowed, Said
from pebbo.store import Person, Store
from pebbo.timers import (
    MAX_SECONDS,
    MAX_TIMERS,
    MIN_SECONDS,
    RETRY_SECONDS,
    SAY_WITHIN_SECONDS,
    LocalTimers,
    ended_text,
    spoken_length,
)
from pebbo.tools import builtin_tools
from pebbo.tools.registry import ToolContext, ToolRegistry, ToolResult
from pebbo.tools.timers import NOT_HERE, NOT_IN_A_ROUTINE
from pebbo.voice import pipeline
from pebbo.voice.honesty import HonestSpeech, claims_action
from pebbo.voice.session import ConversationState

FIVE_MINUTES_OVER = "Der Timer über 5 Minuten ist abgelaufen."


class Time:
    """The time the timers go by. Only a test lets it pass."""

    def __init__(self) -> None:
        self.now = 500.0

    def __call__(self) -> float:
        return self.now

    def passes(self, seconds: float) -> None:
        self.now += seconds


class Loudspeaker:
    """Stands in for the way to one loudspeaker. It notes what it was handed and makes no sound."""

    def __init__(self) -> None:
        self.heard: list[str] = []
        # What becomes of the next announcements. Without an entry they are played to the end.
        self.next: list[Said | Exception] = []
        self.asked = 0
        # Set by a test to keep an announcement waiting before its first word.
        self.hold: asyncio.Event | None = None
        self.waiting = asyncio.Event()
        # Set by a test to keep it playing, and how often what was playing was stopped.
        self.playing: asyncio.Event | None = None
        self.stopped = 0

    async def __call__(self, text: str, allowed: Allowed) -> Said:
        self.asked += 1
        if self.hold is not None:
            self.waiting.set()
            await self.hold.wait()
        if not allowed():
            return "withheld"
        said = self.next.pop(0) if self.next else "played"
        if isinstance(said, Exception):
            raise said
        if said != "withheld":
            self.heard.append(text)
        if self.playing is not None:
            self.waiting.set()
            try:
                await self.playing.wait()
            except asyncio.CancelledError:
                # As the conversation does it: nobody waits any more, so the audio is cut.
                self.stopped += 1
                raise
        return said


class Pebbo:
    """One connected PC app or body with its conversation, as far as timers are concerned."""

    def __init__(self, store: Store, registry: ToolRegistry, language: str = "de", **options: Any) -> None:
        self.store, self.registry = store, registry
        self.time, self.loudspeaker = Time(), Loudspeaker()
        self.timers = LocalTimers(self.loudspeaker, language=language, now=self.time, **options)
        self.state = ConversationState(store, recognizer=None, timers=self.timers)

    async def ask(
        self, tool: str, person: Person | None = None, *, unsure: bool = False, **arguments: Any
    ) -> ToolResult:
        """Call a tool as the action agent does after a sentence of ``person``, or of a guest."""
        context = ToolContext(self.store, person, self.state, unsure=unsure, origin="voice")
        return await self.registry.call(tool, arguments, context)

    def running(self) -> list[int]:
        return [seconds for seconds, _left in self.timers.status()]


class Home:
    """A household with the real tools and approvals."""

    def __init__(self) -> None:
        self.store = Store(":memory:")
        self.sara = self.store.add_person("Sara", "owner")
        self.registry = builtin_tools()
        self.registry.guard = Approvals(self.store, self.registry)

    def pebbo(self, language: str = "de", **options: Any) -> Pebbo:
        return Pebbo(self.store, self.registry, language, **options)


@pytest.fixture
def home() -> Home:
    return Home()


def said(rounds: list[Any]) -> list[tuple[int, str]]:
    return [(rang.seconds, rang.said) for rang in rounds]


# Start, remaining time and end -------------------------------------------------------------


def test_a_guest_starts_a_timer_asks_for_it_and_hears_its_end_once(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        started = await pebbo.ask("start_timer", minutes=5)
        assert started.ok and started.outcome == "started" and started.say == "Timer gestellt: 5 Minuten."
        pebbo.time.passes(100)
        status = await pebbo.ask("timer_status")
        assert status.say == "Der Timer über 5 Minuten läuft noch 3 Minuten und 20 Sekunden."
        assert await pebbo.timers.run() == [] and pebbo.loudspeaker.heard == []
        pebbo.time.passes(199.5)
        assert await pebbo.timers.run() == [], "half a second early is too early"
        pebbo.time.passes(0.5)
        assert said(await pebbo.timers.run()) == [(300, "played")]
        assert pebbo.loudspeaker.heard == [FIVE_MINUTES_OVER]
        pebbo.time.passes(3600)
        assert await pebbo.timers.run() == [] and pebbo.loudspeaker.heard == [FIVE_MINUTES_OVER]
        assert (await pebbo.ask("timer_status")).say == "Hier läuft gerade kein Timer."

    asyncio.run(scene())


@pytest.mark.parametrize("who", ["guest", "unsure", "recognised"])
def test_a_timer_is_the_same_for_everyone_and_knows_nobody(home: Home, who: str) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        home.store.add_reminder(home.sara.id, "Quittenmus einkochen", wall_clock.now().timestamp() + 60)
        person = home.sara if who == "recognised" else None
        pebbo.state.person = home.sara if who != "guest" else None
        results = [
            await pebbo.ask("start_timer", person, unsure=who == "unsure", seconds=90),
            await pebbo.ask("timer_status", person, unsure=who == "unsure"),
        ]
        pebbo.time.passes(90)
        assert said(await pebbo.timers.run()) == [(90, "played")]
        spoken = [result.say for result in results] + pebbo.loudspeaker.heard
        assert spoken == [
            "Timer gestellt: eine Minute und 30 Sekunden.",
            "Der Timer über eine Minute und 30 Sekunden läuft noch eine Minute und 30 Sekunden.",
            "Der Timer über eine Minute und 30 Sekunden ist abgelaufen.",
        ]
        assert all(result.ok for result in results)
        told = str(spoken) + str([result.data for result in results])
        assert "Sara" not in told and "Quittenmus" not in told
        assert [reminder.text for reminder in home.store.reminders()] == ["Quittenmus einkochen"]
        assert home.store.all_memories() == []

    asyncio.run(scene())


def test_a_pebbo_that_speaks_english_says_its_timers_in_english(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo("en")
        assert (await pebbo.ask("start_timer", minutes=5)).say == "Timer set: 5 minutes."
        assert (await pebbo.ask("start_timer", minutes=5)).say == (
            "A timer for 5 minutes is already running here, 5 minutes left."
        )
        assert (await pebbo.ask("start_timer", hours=1, minutes=1, seconds=1)).say == (
            "Timer set: 1 hour, 1 minute and 1 second."
        )
        pebbo.time.passes(60)
        assert (await pebbo.ask("timer_status")).say == (
            "The timer for 5 minutes has 4 minutes left. "
            "The timer for 1 hour, 1 minute and 1 second has 1 hour and 1 minute left."
        )
        assert (await pebbo.ask("cancel_timer")).say == (
            "2 timers are running here: 5 minutes and 1 hour, 1 minute and 1 second. "
            "Tell me which one to cancel, or all of them."
        )
        assert (await pebbo.ask("cancel_timer", hours=1, minutes=1, seconds=1)).say == (
            "Timer cancelled: 1 hour, 1 minute and 1 second."
        )
        assert (await pebbo.ask("cancel_timer", minutes=7)).say == "There is no timer for 7 minutes here."
        pebbo.time.passes(240)
        assert said(await pebbo.timers.run()) == [(300, "played")]
        assert pebbo.loudspeaker.heard == ["The timer for 5 minutes is done."]
        assert (await pebbo.ask("timer_status")).say == "No timer is running here right now."
        assert (await pebbo.ask("cancel_timer")).say == "No timer is running here right now."
        assert (await pebbo.ask("start_timer", seconds=2)).say == "A timer here needs at least 5 seconds."
        assert (await pebbo.ask("start_timer", hours=3)).say == "A timer here runs for 2 hours at most."
        assert (await pebbo.ask("start_timer")).say == "Please tell me how long the timer should run."

    asyncio.run(scene())


@pytest.mark.parametrize(
    ("seconds", "german", "english"),
    [
        (5, "5 Sekunden", "5 seconds"),
        (1, "eine Sekunde", "1 second"),
        (60, "eine Minute", "1 minute"),
        (61, "eine Minute und eine Sekunde", "1 minute and 1 second"),
        (150, "2 Minuten und 30 Sekunden", "2 minutes and 30 seconds"),
        (3600, "eine Stunde", "1 hour"),
        (5400, "eine Stunde und 30 Minuten", "1 hour and 30 minutes"),
        (7199, "eine Stunde, 59 Minuten und 59 Sekunden", "1 hour, 59 minutes and 59 seconds"),
        (7200, "2 Stunden", "2 hours"),
    ],
)
def test_lengths_are_said_in_whole_units(seconds: int, german: str, english: str) -> None:
    assert spoken_length(seconds, "de") == german
    assert spoken_length(seconds, "en") == english
    assert ended_text(seconds, "de") == f"Der Timer über {german} ist abgelaufen."
    assert ended_text(seconds, "en") == f"The timer for {english} is done."
    # A language Pebbo's timers do not know is answered in German, like the rest of the core.
    assert ended_text(seconds, "fr") == ended_text(seconds, "de")


def test_a_long_remaining_time_is_rounded_up_to_minutes(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=45)
        pebbo.time.passes(61)
        assert (await pebbo.ask("timer_status")).say == "Der Timer über 45 Minuten läuft noch 44 Minuten."
        pebbo.time.passes(34 * 60 + 0.4)
        assert (await pebbo.ask("timer_status")).say == (
            "Der Timer über 45 Minuten läuft noch 9 Minuten und 59 Sekunden."
        )

    asyncio.run(scene())


# Limits ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("arguments", "outcome", "say"),
    [
        ({"seconds": MIN_SECONDS - 1}, "too short", "Ein Timer geht hier ab 5 Sekunden."),
        ({"seconds": 0}, "too short", "Ein Timer geht hier ab 5 Sekunden."),
        ({"seconds": MAX_SECONDS + 1}, "too long", "Ein Timer geht hier höchstens 2 Stunden."),
        ({"hours": 2, "seconds": 1}, "too long", "Ein Timer geht hier höchstens 2 Stunden."),
        ({"minutes": 1e12}, "too long", "Ein Timer geht hier höchstens 2 Stunden."),
        ({}, "invalid", "Sag mir bitte, wie lange der Timer laufen soll."),
        ({"minutes": ""}, "invalid", "Sag mir bitte, wie lange der Timer laufen soll."),
        ({"minutes": "fünf"}, "invalid", "Sag mir bitte, wie lange der Timer laufen soll."),
        ({"minutes": -5}, "invalid", "Sag mir bitte, wie lange der Timer laufen soll."),
        ({"minutes": True}, "invalid", "Sag mir bitte, wie lange der Timer laufen soll."),
        ({"minutes": float("nan")}, "invalid", "Sag mir bitte, wie lange der Timer laufen soll."),
        ({"minutes": float("inf")}, "invalid", "Sag mir bitte, wie lange der Timer laufen soll."),
        ({"minutes": [5]}, "invalid", "Sag mir bitte, wie lange der Timer laufen soll."),
        ({"minutes": 5, "seconds": "viele"}, "invalid", "Sag mir bitte, wie lange der Timer laufen soll."),
    ],
)
def test_a_length_outside_the_limits_starts_nothing(
    home: Home, arguments: dict[str, Any], outcome: str, say: str
) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        result = await pebbo.ask("start_timer", **arguments)
        assert (result.ok, result.outcome, result.say) == (False, outcome, say)
        assert pebbo.running() == []

    asyncio.run(scene())


def test_the_limits_themselves_and_numbers_written_as_text_are_fine(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        assert (await pebbo.ask("start_timer", seconds=MIN_SECONDS)).ok
        assert (await pebbo.ask("start_timer", hours=2)).say == "Timer gestellt: 2 Stunden."
        assert (await pebbo.ask("start_timer", minutes="1.5")).say == (
            "Timer gestellt: eine Minute und 30 Sekunden."
        )
        assert pebbo.running() == [MIN_SECONDS, 90, MAX_SECONDS]

    asyncio.run(scene())


def test_one_pebbo_holds_three_timers_and_no_more(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        for minutes in range(1, MAX_TIMERS + 1):
            assert (await pebbo.ask("start_timer", minutes=minutes)).ok
        full = await pebbo.ask("start_timer", minutes=10)
        assert (full.ok, full.outcome) == (False, "full")
        assert full.say == "Hier laufen schon 3 Timer, mehr gehen nicht. Brich zuerst einen ab."
        assert pebbo.running() == [60, 120, 180]
        # One whose end was said frees its place.
        pebbo.time.passes(60)
        assert said(await pebbo.timers.run()) == [(60, "played")]
        assert (await pebbo.ask("start_timer", minutes=10)).ok and len(pebbo.running()) == MAX_TIMERS

    asyncio.run(scene())


# Asking again, corrections and cancelling ---------------------------------------------------


def test_asking_again_for_the_same_timer_starts_no_second_one(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        pebbo.time.passes(10)
        again = await pebbo.ask("start_timer", seconds=300)
        assert (again.ok, again.outcome) == (True, "known")
        assert again.say == "Ein Timer über 5 Minuten läuft hier schon, noch 4 Minuten und 50 Sekunden."
        assert pebbo.running() == [300]
        # Asking for the remaining time or cancelling twice changes nothing either.
        assert (await pebbo.ask("timer_status")).say == (await pebbo.ask("timer_status")).say
        assert (await pebbo.ask("cancel_timer")).say == "Timer abgebrochen: 5 Minuten."
        nothing = await pebbo.ask("cancel_timer")
        assert (nothing.ok, nothing.outcome, nothing.say) == (False, "none", "Hier läuft gerade kein Timer.")
        pebbo.time.passes(300)
        assert await pebbo.timers.run() == [] and pebbo.loudspeaker.heard == []
        # Once the first one is over, the same length is a new timer.
        assert (await pebbo.ask("start_timer", minutes=5)).outcome == "started"

    asyncio.run(scene())


def test_a_correction_replaces_the_timer_started_last(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=20)
        pebbo.time.passes(1)
        await pebbo.ask("start_timer", minutes=5)
        pebbo.time.passes(4)
        changed = await pebbo.ask("start_timer", minutes=10, replace=True)
        assert (changed.ok, changed.outcome, changed.say) == (True, "changed", "Timer geändert: 10 Minuten.")
        assert pebbo.running() == [600, 1200]
        # Asked for the same length, it starts that one over.
        pebbo.time.passes(100)
        again = await pebbo.ask("start_timer", minutes=20, replace="true")
        assert again.outcome == "changed" and pebbo.timers.status() == [(600, 500.0), (1200, 1200.0)]
        pebbo.time.passes(500)
        assert said(await pebbo.timers.run()) == [(600, "played")]
        assert pebbo.loudspeaker.heard == ["Der Timer über 10 Minuten ist abgelaufen."]

    asyncio.run(scene())


def test_a_correction_without_a_running_timer_just_starts_one(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        first = await pebbo.ask("start_timer", minutes=10, replace=True)
        assert (first.outcome, first.say) == ("started", "Timer gestellt: 10 Minuten.")
        assert (await pebbo.ask("start_timer", seconds=2, replace=True)).outcome == "too short"
        assert pebbo.running() == [600], "a correction that cannot work leaves the timer alone"

    asyncio.run(scene())


def test_a_timer_is_cancelled_by_its_length_or_all_at_once(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        for minutes in (5, 10, 15):
            await pebbo.ask("start_timer", minutes=minutes)
        which = await pebbo.ask("cancel_timer")
        assert (which.ok, which.outcome) == (False, "which")
        assert which.say == (
            "Hier laufen 3 Timer: 5 Minuten, 10 Minuten und 15 Minuten. "
            "Sag mir, welchen ich abbrechen soll, oder alle."
        )
        missing = await pebbo.ask("cancel_timer", minutes=7)
        assert (missing.ok, missing.outcome) == (False, "missing")
        assert missing.say == "Einen Timer über 7 Minuten gibt es hier nicht."
        assert (await pebbo.ask("cancel_timer", minutes="x")).outcome == "invalid"
        assert pebbo.running() == [300, 600, 900]
        one = await pebbo.ask("cancel_timer", seconds=600)
        assert (one.ok, one.outcome, one.say) == (True, "cancelled", "Timer abgebrochen: 10 Minuten.")
        everything = await pebbo.ask("cancel_timer", all="true")
        assert (everything.ok, everything.say) == (True, "Alle Timer abgebrochen.")
        pebbo.time.passes(1000)
        assert await pebbo.timers.run() == [] and pebbo.loudspeaker.heard == []

    asyncio.run(scene())


# One Pebbo never reaches another one's timers ------------------------------------------------


def test_another_pebbo_neither_sees_stops_nor_says_a_timer(home: Home) -> None:
    async def scene() -> None:
        kitchen, office = home.pebbo(), home.pebbo()
        await kitchen.ask("start_timer", minutes=5)
        assert (await office.ask("timer_status", home.sara)).say == "Hier läuft gerade kein Timer."
        for arguments in ({}, {"minutes": 5}, {"all": True}):
            assert (await office.ask("cancel_timer", home.sara, **arguments)).outcome == "none"
        # The same length there is a timer of its own.
        office.time.passes(100)
        assert (await office.ask("start_timer", minutes=5)).outcome == "started"
        kitchen.time.passes(300)
        office.time.passes(100)
        assert said(await office.timers.run()) == [] and said(await kitchen.timers.run()) == [(300, "played")]
        assert kitchen.loudspeaker.heard == [FIVE_MINUTES_OVER] and office.loudspeaker.heard == []
        assert office.running() == [300]

    asyncio.run(scene())


def test_a_new_connection_of_the_same_body_takes_nothing_over(home: Home) -> None:
    async def scene() -> None:
        before = home.pebbo()
        await before.ask("start_timer", minutes=5)
        await before.timers.close()
        after = home.pebbo()
        assert (await after.ask("timer_status")).say == "Hier läuft gerade kein Timer."
        before.time.passes(300)
        after.time.passes(300)
        assert await before.timers.run() == [] and await after.timers.run() == []
        assert before.loudspeaker.asked == after.loudspeaker.asked == 0

    asyncio.run(scene())


def test_once_the_connection_ended_nothing_is_started_or_said(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        pebbo.time.passes(300)
        pebbo.loudspeaker.hold = asyncio.Event()
        ending = asyncio.ensure_future(pebbo.timers.run())
        await pebbo.loudspeaker.waiting.wait()
        # The end is on its way to the loudspeaker when the body disconnects or is unpaired.
        await pebbo.timers.close()
        await ending
        pebbo.loudspeaker.hold.set()
        assert pebbo.loudspeaker.heard == [] and pebbo.running() == []
        # A decision that was still being made for the conversation that ended starts nothing.
        late = await pebbo.ask("start_timer", minutes=1)
        assert (late.ok, late.outcome, late.say) == (False, "ended", "")
        assert (await pebbo.ask("timer_status")).outcome == "ended"
        assert (await pebbo.ask("cancel_timer")).outcome == "ended"
        pebbo.time.passes(60)
        assert await pebbo.timers.run() == [] and pebbo.loudspeaker.heard == []
        await pebbo.timers.close()

    asyncio.run(scene())


def test_the_app_chat_and_a_routine_get_no_timer(home: Home) -> None:
    async def scene() -> None:
        registry, store = home.registry, home.store
        chat = ConversationState(store, recognizer=None, person=home.sara, by_phone=True)
        without = [
            ToolContext(store, home.sara, chat, origin="phone:1"),
            ToolContext(store, home.sara, origin="routine:1", by_clock=True),
            ToolContext(store, None, ConversationState(store, recognizer=None), origin="voice"),
        ]
        for context in without:
            for tool in ("start_timer", "timer_status", "cancel_timer"):
                result = await registry.call(tool, {"minutes": 5}, context)
                assert (result.ok, result.outcome, result.say) == (False, "unavailable", NOT_HERE)
        # A phone's chat is not turned into a Pebbo by handing it someone's timers either.
        chat.timers = home.pebbo().timers
        assert (await registry.call("start_timer", {"minutes": 5}, without[0])).outcome == "unavailable"
        assert chat.timers.status() == []
        for tool in ("start_timer", "timer_status", "cancel_timer"):
            assert registry.preview(tool, {"minutes": 5}).problem == NOT_IN_A_ROUTINE

    asyncio.run(scene())


def test_the_timer_tools_are_pebbos_own_and_open_to_everyone(home: Home) -> None:
    tools = {tool.name: tool for tool in home.registry.tools() if "timer" in tool.name.lower()}
    assert sorted(tools) == ["cancel_timer", "start_timer", "timer_status"]
    assert all(tool.source == "pebbo" and tool.permission == "everyone" for tool in tools.values())
    # A tool of an integration with a similar name stays that integration's.
    assert all(not name.startswith("hass") for name in tools)


# What becomes of the end -------------------------------------------------------------------


def test_an_end_nobody_could_hear_is_tried_again_for_a_minute_only(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        pebbo.time.passes(300)
        pebbo.loudspeaker.next = ["withheld", "withheld", "played"]
        assert said(await pebbo.timers.run()) == [(300, "withheld")]
        assert await pebbo.timers.run() == [], "not before a few seconds have passed"
        assert (await pebbo.ask("timer_status")).say == FIVE_MINUTES_OVER
        pebbo.time.passes(RETRY_SECONDS)
        assert said(await pebbo.timers.run()) == [(300, "withheld")]
        pebbo.time.passes(RETRY_SECONDS)
        assert said(await pebbo.timers.run()) == [(300, "played")]
        assert pebbo.loudspeaker.heard == [FIVE_MINUTES_OVER] and pebbo.running() == []

        await pebbo.ask("start_timer", minutes=5)
        over = pebbo.time.now + 300
        pebbo.time.passes(300)
        pebbo.loudspeaker.next = ["withheld"] * 100
        tries = 0
        while pebbo.running():
            tries += len(await pebbo.timers.run())
            pebbo.time.passes(1)
        assert tries <= SAY_WITHIN_SECONDS / RETRY_SECONDS + 2
        assert pebbo.time.now - over <= SAY_WITHIN_SECONDS + 1
        assert pebbo.loudspeaker.heard == [FIVE_MINUTES_OVER], "the second one was never heard"
        pebbo.loudspeaker.next = []
        pebbo.time.passes(600)
        assert await pebbo.timers.run() == [] and pebbo.loudspeaker.heard == [FIVE_MINUTES_OVER]

    asyncio.run(scene())


def test_a_timer_whose_time_to_be_said_passed_unnoticed_is_dropped_silently(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        pebbo.time.passes(300 + SAY_WITHIN_SECONDS + 0.1)
        assert said(await pebbo.timers.run()) == [(300, "expired")]
        assert pebbo.loudspeaker.asked == 0 and pebbo.running() == []

    asyncio.run(scene())


@pytest.mark.parametrize("fate", ["lost", RuntimeError("cannot say Der Timer"), "garbled"])
def test_an_end_that_was_cut_off_or_failed_is_not_said_again(home: Home, fate: Any) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", seconds=30)
        pebbo.time.passes(30)
        pebbo.loudspeaker.next = [fate]
        assert said(await pebbo.timers.run()) == [(30, "lost")]
        pebbo.time.passes(RETRY_SECONDS)
        assert await pebbo.timers.run() == [] and pebbo.loudspeaker.asked == 1
        assert pebbo.running() == []

    asyncio.run(scene())


def test_a_timer_cancelled_in_the_last_moment_is_not_said_for_the_next_one_of_its_length(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        pebbo.time.passes(300)
        pebbo.loudspeaker.hold = asyncio.Event()
        ending = asyncio.ensure_future(pebbo.timers.run())
        await pebbo.loudspeaker.waiting.wait()
        assert (await pebbo.ask("cancel_timer", minutes=5)).outcome == "cancelled"
        assert (await pebbo.ask("start_timer", minutes=5)).outcome == "started"
        pebbo.loudspeaker.hold.set()
        await ending
        pebbo.loudspeaker.hold = None
        assert pebbo.loudspeaker.heard == [], "what was on its way belonged to the cancelled timer"
        assert pebbo.timers.status() == [(300, 300.0)]
        pebbo.time.passes(300)
        assert said(await pebbo.timers.run()) == [(300, "played")]
        assert pebbo.loudspeaker.heard == [FIVE_MINUTES_OVER]

    asyncio.run(scene())


@pytest.mark.parametrize("how", ["cancelled", "disconnected"])
def test_an_end_that_is_playing_stops_with_its_timer(home: Home, how: str) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        pebbo.time.passes(300)
        pebbo.loudspeaker.playing = asyncio.Event()
        ending = asyncio.ensure_future(pebbo.timers.run())
        await pebbo.loudspeaker.waiting.wait()
        assert pebbo.loudspeaker.heard == [FIVE_MINUTES_OVER] and pebbo.loudspeaker.stopped == 0
        if how == "cancelled":
            assert (await pebbo.ask("cancel_timer")).outcome == "cancelled"
        else:
            await pebbo.timers.close()
        # At once, not when Pebbo would give up on the loudspeaker anyway.
        assert said(await asyncio.wait_for(ending, 5)) == [(300, "lost")]
        assert pebbo.loudspeaker.stopped == 1 and pebbo.running() == []
        pebbo.time.passes(RETRY_SECONDS)
        assert await pebbo.timers.run() == [] and pebbo.loudspeaker.asked == 1

    asyncio.run(scene())


def test_an_end_that_never_reports_back_is_stopped_and_not_said_again(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scene() -> None:
        monkeypatch.setattr(timers, "ANNOUNCE_SECONDS", 0.01)
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        pebbo.time.passes(300)
        pebbo.loudspeaker.playing = asyncio.Event()
        assert said(await asyncio.wait_for(pebbo.timers.run(), 5)) == [(300, "lost")]
        assert pebbo.loudspeaker.stopped == 1 and pebbo.running() == []

    asyncio.run(scene())


def test_the_end_waits_for_whoever_is_speaking(home: Home) -> None:
    async def scene() -> None:
        speaking = asyncio.Event()

        async def hear_out() -> None:
            await speaking.wait()

        pebbo = home.pebbo(hear_out=hear_out)
        await pebbo.ask("start_timer", seconds=10)
        pebbo.time.passes(10)
        ending = asyncio.ensure_future(pebbo.timers.run())
        for _look in range(5):
            await asyncio.sleep(0)
        assert pebbo.loudspeaker.asked == 0 and not ending.done()
        speaking.set()
        assert said(await ending) == [(10, "played")]

        # Cancelled while Pebbo listened: nothing is handed to the loudspeaker at all.
        speaking.clear()
        await pebbo.ask("start_timer", seconds=10)
        pebbo.time.passes(10)
        ending = asyncio.ensure_future(pebbo.timers.run())
        for _look in range(5):
            await asyncio.sleep(0)
        await pebbo.ask("cancel_timer")
        speaking.set()
        assert said(await ending) == [(10, "withheld")]
        assert pebbo.loudspeaker.asked == 1 and pebbo.running() == []

    asyncio.run(scene())


def test_quiet_hours_and_a_muted_microphone_do_not_keep_the_end_back(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scene() -> None:
        monkeypatch.setenv("PEBBO_QUIET_HOURS", "00:00-23:59")
        assert wall_clock.in_quiet_hours(wall_clock.now().replace(hour=12))
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        # Nobody says anything from here on, as with a muted microphone. The core is not told.
        pebbo.time.passes(300)
        assert said(await pebbo.timers.run()) == [(300, "played")]
        pebbo.time.passes(3600)
        assert await pebbo.timers.run() == [] and pebbo.loudspeaker.heard == [FIVE_MINUTES_OVER]

    asyncio.run(scene())


def test_a_watched_pebbo_says_the_end_by_itself_and_rests_without_timers(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        heard = asyncio.Event()
        say = pebbo.loudspeaker.__call__

        async def noted(text: str, allowed: Allowed) -> Said:
            result = await say(text, allowed)
            heard.set()
            return result

        pebbo.timers = LocalTimers(noted, now=pebbo.time)
        pebbo.state.timers = pebbo.timers
        pebbo.timers.watch(0.005)
        assert not pebbo.timers.watching, "nothing runs while there is no timer"
        await pebbo.ask("start_timer", seconds=10)
        assert pebbo.timers.watching
        pebbo.time.passes(10)
        await asyncio.wait_for(heard.wait(), 10)
        assert pebbo.loudspeaker.heard == ["Der Timer über 10 Sekunden ist abgelaufen."]
        for _look in range(200):
            if not pebbo.timers.watching:
                break
            await asyncio.sleep(0.005)
        assert not pebbo.timers.watching
        await pebbo.ask("start_timer", seconds=10)
        assert pebbo.timers.watching
        await pebbo.timers.close()
        assert not pebbo.timers.watching

    asyncio.run(scene())


def test_pebbo_does_not_claim_a_timer_the_tools_did_not_set() -> None:
    honest = HonestSpeech()
    for claim in ("Timer gestellt: 5 Minuten.", "Der Timer ist gesetzt!", "Timer abgebrochen."):
        assert claims_action(claim) and honest.filter(claim) == ""
    for harmless in ("Wie lange soll der Timer laufen?", "Einen Timer stelle ich dir gern."):
        assert not claims_action(harmless)
    # What the tools say themselves passes.
    honest.allow("Timer gestellt: 5 Minuten.")
    assert honest.filter("Timer gestellt: 5 Minuten.") == "Timer gestellt: 5 Minuten."


# In the pipeline ---------------------------------------------------------------------------

pipeline_tests = pytest.mark.usefixtures("only_stand_in_models")
Scene = Callable[[Stage, LocalTimers, Time], Coroutine[Any, Any, None]]
Play = Callable[[Scene], None]
START = ("start_timer", {"minutes": 5})


@pytest.fixture(params=[True, False], ids=["wake phrase", "no wake phrase"])
def play(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Play]:
    with fake_ollama(lambda _kind, _body: {}) as ollama:

        async def run(scene: Scene) -> None:
            time, made = Time(), []

            def connected(*arguments: Any, **options: Any) -> LocalTimers:
                made.append(LocalTimers(*arguments, **{**options, "now": time}))
                return made[-1]

            monkeypatch.setattr(pipeline, "LocalTimers", connected)
            async with Stage(ollama, wake=request.param).running(monkeypatch) as stage:
                assert len(made) == 1 and made[0].language == "de"
                await scene(stage, made[0], time)
            # The client disconnected.
            time.passes(MAX_SECONDS)
            assert await made[0].run() == [] and made[0].status() == []
            assert made[0].start(60) == ("ended", None)

        yield lambda scene: asyncio.run(run(scene))


def spoken(stage: Stage) -> str:
    return " ".join(stage.played)


def reached_a_model_or_caption(stage: Stage) -> bool:
    """Whether the end of a timer reached a model, the conversation or a caption."""
    return "abgelaufen" in str(stage.requests()) + str(stage.seen) + str(stage.played)


@pipeline_tests
@pytest.mark.parametrize("who", ["guest", "recognised"])
def test_a_timer_asked_for_in_a_conversation_is_set_and_its_end_is_played(play: Play, who: str) -> None:
    async def scene(stage: Stage, local: LocalTimers, time: Time) -> None:
        voice = GUEST if who == "guest" else stage.sara.id
        stage.does(START)
        await stage.say(voice, "Stell einen Timer auf fünf Minuten")
        await stage.silence()
        assert spoken(stage) == "Mach ich! Timer gestellt: 5 Minuten."
        stage.does(("timer_status", {}))
        time.passes(60)
        await stage.say(voice, "Wie lange läuft der Timer noch?")
        await stage.silence()
        assert spoken(stage).endswith("Der Timer über 5 Minuten läuft noch 4 Minuten.")
        assert stage.announced == 0
        stage.quiet()
        time.passes(240)
        await stage.until(lambda: stage.announced == 1 and not local.status())
        await stage.silence()
        assert stage.announced == 1 and not reached_a_model_or_caption(stage)
        assert stage.store.reminders() == [] and stage.store.all_memories() == []
        # The conversation goes on as before.
        stage.played.clear()
        await stage.say(voice, "Erzähl mir bitte einen Witz")
        await stage.silence()
        assert spoken(stage) == "Mach ich!" and stage.announced == 1

    play(scene)


@pipeline_tests
def test_speaking_over_the_end_of_a_timer_stops_it_and_it_is_not_said_again(play: Play) -> None:
    async def scene(stage: Stage, local: LocalTimers, time: Time) -> None:
        stage.does(START)
        await stage.say(GUEST, "Stell einen Timer auf fünf Minuten")
        await stage.silence()
        stage.quiet()
        stage.sentence_seconds = 1.5
        time.passes(300)
        await stage.until(lambda: stage.announced == 1 and stage.speaking)
        await stage.start_speaking()
        await stage.until(lambda: not local.status())
        await stage.stop_speaking(GUEST)
        stage.sentence_seconds = 0.12
        await stage.transcript("Ja, ich habe es gehört")
        await stage.silence()
        time.passes(RETRY_SECONDS)
        assert await local.run() == [] and stage.announced == 1
        assert not reached_a_model_or_caption(stage)

    play(scene)


@pipeline_tests
def test_a_timer_cancelled_in_the_conversation_stays_silent(play: Play) -> None:
    async def scene(stage: Stage, local: LocalTimers, time: Time) -> None:
        stage.does(START)
        await stage.say(GUEST, "Stell einen Timer auf fünf Minuten")
        await stage.silence()
        stage.does(("cancel_timer", {}))
        time.passes(200)
        await stage.say(stage.alex.id, "Brich den Timer bitte wieder ab")
        await stage.silence()
        assert spoken(stage).endswith("Timer abgebrochen: 5 Minuten.")
        time.passes(200)
        assert await local.run() == [] and stage.announced == 0

    play(scene)


@pipeline_tests
def test_a_stop_word_ends_the_conversation_and_not_the_timer(play: Play) -> None:
    async def scene(stage: Stage, local: LocalTimers, time: Time) -> None:
        stage.does(START)
        await stage.say(GUEST, "Stell einen Timer auf fünf Minuten")
        await stage.silence()
        # The model would cancel it, if it were asked.
        stage.does(("cancel_timer", {}))
        stage.played.clear()
        before = len(stage.turns())
        await stage.say(GUEST, "Stopp den Timer")
        await stage.silence()
        # "Stopp" stops Pebbo, as always: no turn, no answer, and the timer goes on.
        assert stage.played == [] and len(stage.turns()) == before
        assert local.status() == [(300, 300.0)]
        # Its end is said all the same, also by a Pebbo that went back to sleep.
        time.passes(300)
        await stage.until(lambda: stage.announced == 1 and not local.status())
        await stage.silence()
        assert not reached_a_model_or_caption(stage)

    play(scene)
