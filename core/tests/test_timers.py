"""Short timers at one PC app or body: for everyone, kept only there, their end said once (decision 146).

The first part calls the tools through the registry and the approvals as a conversation does, with
a clock only the test moves and a stand-in for the way to the loudspeaker. The scenes at the end
run through the pipeline as the core puts it together (see ``voice_stage``): the action agent, the
registry, the answer gate and the output order are the real ones, the audio is synthetic.
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager, suppress
from typing import Any, Literal

import pytest
from fake_ollama import fake_ollama
from test_turn_speakers import GUEST
from voice_stage import Stage

from pebbo import clock as wall_clock
from pebbo import timers
from pebbo.approvals.service import Approvals
from pebbo.delivery import Allowed, Announcer, Said
from pebbo.languages import within
from pebbo.lists import entry_book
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
    spoken_rest,
    stop_asked,
)
from pebbo.tools import builtin_tools
from pebbo.tools.registry import ToolContext, ToolRegistry, ToolResult
from pebbo.tools.timers import (
    _SENTENCES,
    NOT_HERE,
    NOT_IN_A_ROUTINE,
    _each_with_its_unit,
    _in_whole_units,
    _named_length,
    _named_timers,
    _spoke_of_a_timer,
    kept_sentence,
)
from pebbo.voice import backchannel, pipeline, timer_stop
from pebbo.voice import floor as floor_rules
from pebbo.voice.assistant import LEFT_UNDONE
from pebbo.voice.floor import Floor
from pebbo.voice.honesty import HonestSpeech, claims_action
from pebbo.voice.refusals import (
    asks_to_cancel_timer,
    bare_choice,
    cancels_all,
    choice_and_excluded,
    corrected_choice,
    what_stops,
)
from pebbo.voice.session import ConversationState
from pebbo.voice.timer_stop import TimerStop
from pebbo.voice.wake import is_sleep_command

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
        self.stop = TimerStop(self.timers, registry, store, self.state)

    async def ask(
        self, tool: str, person: Person | None = None, *, unsure: bool = False, **arguments: Any
    ) -> ToolResult:
        """Call a tool as the action agent does after a sentence of ``person``, or of a guest."""
        context = ToolContext(self.store, person, self.state, unsure=unsure, origin="voice")
        return await self.registry.call(tool, arguments, context)

    async def hears(self, text: str) -> bool:
        """A stop word ended the listening here with ``text``. Whether it also meant a timer."""
        meant = self.stop.heard(text)
        await self.stop.settled()
        return meant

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
    return [(ended.seconds, ended.said) for ended in rounds]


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


@pytest.mark.parametrize(
    ("said", "cancel"),
    [
        ("Don't cancel the timer", False),
        ("Brich den Timer nicht ab", False),
        ("Don't stop the timer", False),
        ("Stopp den Timer nicht", False),
        ("No, thanks", False),
        ("Nein, danke", False),
        ("Maybe cancel the timer", False),
        ("Vielleicht den Timer abbrechen", False),
        ("Stop the timer", True),
        ("Stopp den Timer", True),
        ("Cancel the timer", True),
        ("Brich den Timer bitte wieder ab", True),
        ("Can you cancel the timer?", True),
        ("Kannst du den Timer abbrechen?", True),
        ("Cancel the reminder, keep the timer", False),
        ("Lösch die Erinnerung, behalte den Timer", False),
        ("Cancel only the five-minute timer", True),
        ("Brich nur den Fünf-Minuten-Timer ab", True),
        ("Timer abbrechen", True),
        ("Mach den Timer aus", True),
        ("Stell den Timer ab", True),
        ("Timer aus", True),
        ("Stopp den Timer, danke", True),
        ("Ok, stopp den Timer", True),
        ("Ja, brich den Timer ab", True),
        ("Brich mal den Timer ab", True),
        ("Stopp den Timer jetzt", True),
        ("Brich den Nudeltimer ab", True),
        ("Du kannst den Timer abbrechen", True),
        ("Ich brauche den Timer nicht mehr", True),
        ("Brich den Timer ab und mach das Licht aus", True),
        ("Turn off the timer", True),
        ("Turn the timer off", True),
        ("Stop my timer", True),
        ("Cancel that timer", True),
        ("Stop the timer, thanks", True),
        ("OK, cancel the timer", True),
        ("You can cancel the timer", True),
        ("I don't need the timer anymore", True),
        ("Cancel the pasta timer", True),
        ("Stop the timer now", True),
        ("Today, cancel the timer", True),
        ("Heute, stopp den Timer", True),
        ("Stop the timer, that's all", True),
        ("Cancel the timer and tell me the time", True),
        ("Stopp den Timer. Wie spät ist es?", True),
        ("Wie spät ist es? Und stopp den Timer", True),
        ("Stop the timer. What's the weather?", True),
        ("Cancel the timer. What time is it?", True),
        ("Cancel the timer. What is it for?", False),
        ("Okay, can you cancel the timer?", True),
        ("The pasta is done, could you stop the timer? Thanks!", True),
        ("Kannst du den Timer stoppen? Danke.", True),
        ("Danke, ich brauche den Timer nicht mehr", True),
        ("Can you stop the timer or not?", False),
        ("Will you please stop the timer?", True),
        ("Mach mir bitte den Timer aus", True),
        ("Kannst du mir den Timer ausschalten?", True),
        ("In five minutes, stop the timer", False),
        ("Um zwölf, stopp den Timer", False),
        ("In Ordnung, stopp den Timer", True),
        ("Um, stop the timer", True),
        ("Tell me how to stop the timer", False),
        ("Stop the timer? What do you think?", False),
        ("Is the timer still running, or can I cancel the timer?", False),
        ("Stopp ihn", True),
        ("Brich ihn ab", True),
        ("Cancel it", True),
        ("Cancel the reminder", False),
        ("Brich die Routine ab", False),
        ("Cancel that reminder", False),
        ("Ich brauche den Timer nicht mehr abzubrechen", False),
        ("I don't need to stop the timer anymore", False),
        ("Tell me how to stop my timer", False),
        ("Erklär mir, wie ich ihn abbrechen kann", False),
        ("Turn the timer off?", False),
        ("Stell den Timer ab?", False),
        ("Could you please stop the timer?", True),
        ("Can you explain how to stop the timer?", False),
        ("Kannst du erklären, wie man den Timer stoppt?", False),
        ("Brich den Timer ab, nicht den Fünf-Minuten-Timer", False),
        ("Warte, bis die Nudeln fertig sind, dann stopp den Timer", False),
        ("Wait ten minutes, then cancel the timer", False),
        ("Wait a minute, stop the timer", True),
        ("Warte, stopp den Timer", True),
        ("Cancel the timer only if I ask again", False),
        ("Brich den Timer nur ab, wenn ich nochmal frage", False),
        ("I can cancel the timer myself", False),
        ("Ich kann den Timer selbst abbrechen", False),
        ("Can you tell me how to cancel the timer?", False),
        ("Brich den Timer für 1,5 Minuten ab", False),
        ("Kannst du mir sagen, wie ich den Timer abbrechen kann?", False),
        ("How do I cancel a timer", False),
        ("Wie kann ich den Timer abbrechen", False),
        ("All of them", False),
        ("Alle", False),
    ],
)
def test_a_mistaken_timer_call_needs_a_request(home: Home, said: str, cancel: bool) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        pebbo = home.pebbo()
        told = await pebbo.ask("start_timer", minutes=5)
        context = ToolContext(
            home.store, home.sara, pebbo.state, origin="voice", utterance=said, previous_reply=told.say
        )
        context.consent = given
        await home.registry.call("cancel_timer", {}, context)
        assert pebbo.running() == ([] if cancel else [300])

    asyncio.run(scene())


@pytest.mark.parametrize(
    "before",
    [
        "Das Küchenlicht ist an.",
        "The kitchen lamp is on.",
        "",
        "The timer has 5 minutes left. The lamp is on.",
        "The timer is running and the kitchen light is on.",
        "The timer is running and the oven has been on for ten minutes.",
        "You can cancel that reminder only in the app or in the control centre.",
        "Der Timer läuft noch, aber das Licht ist an.",
    ],
)
@pytest.mark.parametrize(
    ("said", "left"),
    [
        ("Turn it off", [300]),
        ("Mach es aus", [300]),
        ("Brich ihn ab", [300]),
        ("The timer is too loud, turn it off", []),
        ("The timer is too loud. Okay, turn it off", []),
        ("Turn it off. Show me my timers", [300]),
        ("The timer is fine. The light is too bright. Turn it off.", [300]),
    ],
)
def test_it_is_only_a_timer_if_pebbo_spoke_of_one(
    home: Home, before: str, said: str, left: list[int]
) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        context = ToolContext(
            home.store, home.sara, pebbo.state, origin="voice", utterance=said, previous_reply=before
        )
        context.consent = given
        await home.registry.call("cancel_timer", {}, context)
        assert pebbo.running() == left

    asyncio.run(scene())


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize("rest", [1, 45, 90, 240, 3600, 3661, 5400])
def test_whatever_pebbo_says_of_a_running_timer_is_about_it(home: Home, language: str, rest: int) -> None:
    timers = home.pebbo().timers
    for sentence in ("started", "changed", "known", "running"):
        for seconds in (5, 90, 300, 3900, 7200):
            length = spoken_length(seconds, language)
            said = _SENTENCES[sentence].fill(length=length, rest=spoken_rest(rest, language))
            assert _spoke_of_a_timer(timers, within(said, language)), said


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize("asking", ["start_timer", "timer_status", "kept"])
def test_it_means_the_timer_pebbo_just_told_about(home: Home, language: str, asking: str) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        pebbo = home.pebbo()
        told = await pebbo.ask("start_timer", minutes=5)
        pebbo.time.passes(130)
        if asking == "timer_status":
            told = await pebbo.ask("timer_status")
        told_text = within(told.say, language)
        if asking == "kept":
            told_text = str(kept_sentence(pebbo.timers, [300, 600]))
        context = ToolContext(
            home.store,
            home.sara,
            pebbo.state,
            origin="voice",
            utterance="Stopp ihn" if language == "de" else "Cancel it",
            previous_reply=told_text,
        )
        context.consent = given
        await home.registry.call("cancel_timer", {}, context)
        assert pebbo.running() == []

    asyncio.run(scene())


@pytest.mark.usefixtures("only_stand_in_models")
@pytest.mark.parametrize(
    ("language", "command", "reply", "all_timers"),
    [
        ("de", "Brich den Timer ab", "Alle", True),
        ("en", "Cancel the timer", "All of them", True),
        ("de", "Brich den Timer ab", "Den über fünf Minuten", False),
        ("en", "Cancel the timer", "The five-minute one", False),
        ("de", "Brich den Timer ab", "Alle beide", True),
        ("en", "Cancel the timer", "Both", True),
        ("de", "Brich den Timer ab", "Den ersten", False),
        ("de", "Brich den Timer ab", "Den kürzeren", False),
        ("en", "Cancel the timer", "The first one", False),
        ("de", "Brich den Timer ab", "Den mit fünf Minuten", False),
    ],
)
def test_a_choice_only_answers_an_open_timer_question(
    monkeypatch: pytest.MonkeyPatch, language: str, command: str, reply: str, all_timers: bool
) -> None:
    async def scene() -> None:
        async with connected(False, monkeypatch, language=language) as (stage, local, _time):
            local.start(300)
            local.start(600)
            choice: tuple[str, dict[str, Any]] = (
                "cancel_timer",
                {"all": True} if all_timers else {"minutes": 5},
            )
            stage.does(choice)
            await stage.say(stage.sara.id, reply)
            await stage.silence()
            assert len(local.status()) == 2
            stage.does(("cancel_timer", {}))
            await stage.say(stage.sara.id, command)
            await stage.silence()
            assert ("welchen ich abbrechen soll" if language == "de" else "which one to cancel") in spoken(
                stage
            )
            stage.does(choice)
            await stage.say(stage.sara.id, reply)
            await stage.silence()
            assert local.status() == ([] if all_timers else [(600, 600.0)])

    asyncio.run(scene())


@pytest.mark.parametrize("text", ["Den mit fünf Minuten", "The five-minute one"])
def test_a_timer_choice_cannot_cancel_a_different_length(home: Home, text: str) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        pebbo = home.pebbo()
        for minutes in (5, 10):
            await pebbo.ask("start_timer", minutes=minutes)
        question = await pebbo.ask("cancel_timer")
        context = ToolContext(
            home.store, home.sara, pebbo.state, origin="voice", utterance=text, previous_reply=question.say
        )
        context.consent = given
        result = await home.registry.call("cancel_timer", {"minutes": 10}, context)
        assert pebbo.running() == [300, 600] and not result.ok and result.say

    asyncio.run(scene())


@pytest.mark.parametrize(
    ("text", "left"),
    [
        ("Cancel the five-minute timer", [1500]),
        ("Brich den Fünf-Minuten-Timer ab", [1500]),
        ("Cancel the twenty-five-minute timer", []),
        ("Brich den Fünfundzwanzig-Minuten-Timer ab", []),
        ("Cancel the forty-minute timer", [1500]),
        ("Cancel the timer for one hour and thirty minutes", [1500]),
        ("Cancel the timer for half an hour", [1500]),
        ("Brich den Timer für eine halbe Stunde ab", [1500]),
        ("Cancel the timer for several minutes", [1500]),
        ("Cancel the timer for two and a half hours", [1500]),
        ("Cancel the timers for five minutes and twenty minutes", [1500]),
        ("Cancel the timer", []),
    ],
)
def test_a_spoken_length_counts_even_if_the_call_leaves_it_out(
    home: Home, text: str, left: list[int]
) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=25)
        context = ToolContext(home.store, home.sara, pebbo.state, origin="voice", utterance=text)
        context.consent = given
        await home.registry.call("cancel_timer", {}, context)
        assert pebbo.running() == left

    asyncio.run(scene())


@pytest.mark.parametrize(
    ("text", "minutes", "left"),
    [
        ("The first one", 10, [300, 600]), ("Den kürzeren", 10, [300, 600]), ("Den letzten", 5, [300, 600]),
        ("The first one", None, [600]), ("The second one", None, [300]), ("Den zweiten", None, [300]),
        ("The longer one", 10, [300]),
        ("The shorter one", 10, [300, 600]), ("Both", 5, []), ("All of them", 5, []), ("Alle", 10, []),
        ("Cancel all timers", 5, []), ("Brich alle Timer ab", 10, []), ("Cancel both timers", 5, []),
        ("Cancel the timer, that's all", 5, [600]), ("Cancel the timer and show all timers", 5, [600]),
        ("Cancel them all", 5, []), ("Brich sie alle ab", 5, []), ("Brich alle ab", 5, []),
        ("Den fünfminütigen", None, [600]), ("Den langen", None, [300]), ("The short one", None, [600]),
        ("Mach den ersten aus", None, [600]), ("Turn the first one off", None, [600]),
        ("Kannst du den zweiten abbrechen?", None, [300]), ("The ten-minute timer, cancel it", None, [300]),
        ("Brich den ersten Timer ab und zeig mir den Zehn-Minuten-Timer", None, [600]),
        ("Brich den Timer ab und zeig mir den Zehn-Minuten-Timer", None, [300, 600]),
        ("Cancel the ten-minute timer and set one for five minutes", None, [300]),
        ("Cancel the five and ten minute timers", None, []),
        ("Den dritten", 5, [300, 600]), ("Cancel every timer", 5, []), ("Alle zwei", 5, []),
        ("Brich bitte alle meine Timer ab", 5, []), ("Stop all of them, please", None, []),
        ("Brich den ersten Timer ab und zeig mir alle Timer", 5, [600]),
        ("Cancel the first one", None, [600]), ("Brich den zweiten ab", None, [300]),
        ("Erstelle einen 5-Minuten-Timer", 5, [300, 600]), ("Set a five-minute timer", 5, [300, 600]),
        ("Mach einen 5-Minuten-Timer", 5, [300, 600]),
    ],
)  # fmt: skip
def test_the_place_in_the_question_says_which_timer(
    home: Home, text: str, minutes: int | None, left: list[int]
) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        pebbo = home.pebbo()
        for length in (5, 10):
            await pebbo.ask("start_timer", minutes=length)
        question = await pebbo.ask("cancel_timer")
        context = ToolContext(
            home.store, home.sara, pebbo.state, origin="voice", utterance=text, previous_reply=question.say
        )
        context.consent = given
        await home.registry.call("cancel_timer", {} if minutes is None else {"minutes": minutes}, context)
        assert pebbo.running() == left

    asyncio.run(scene())


@pytest.mark.parametrize(
    "text", ["Den mit anderthalb Minuten", "The one and a half minute one", "1,5 Minuten"]
)
def test_a_choice_may_name_part_of_a_minute(home: Home, text: str) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        pebbo = home.pebbo()
        for seconds in (90, 300):
            await pebbo.ask("start_timer", seconds=seconds)
        question = await pebbo.ask("cancel_timer")
        context = ToolContext(
            home.store, home.sara, pebbo.state, origin="voice", utterance=text, previous_reply=question.say
        )
        context.consent = given
        await home.registry.call("cancel_timer", {"seconds": 90}, context)
        assert pebbo.running() == [300]

    asyncio.run(scene())


@pytest.mark.parametrize(
    "said",
    [
        "Cancel the timer and show all timers", "Brich den ersten Timer ab und zeig mir alle Timer",
        "Cancel the first timer, that's all", "Cancel the first timer that's all",
        "All I want is to cancel the timer", "Cancel the timer after all",
    ],
)  # fmt: skip
def test_all_belongs_to_what_is_stopped(home: Home, said: str) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        pebbo = home.pebbo()
        for length in (5, 10):
            await pebbo.ask("start_timer", minutes=length)
        context = ToolContext(home.store, home.sara, pebbo.state, origin="voice", utterance=said)
        context.consent = given
        await home.registry.call("cancel_timer", {"all": True}, context)
        assert pebbo.running() == [300, 600]

    asyncio.run(scene())


@pytest.mark.parametrize("asking", ["cancel_timer", "timer_status"])
@pytest.mark.parametrize("said", ["Cancel the first timer", "Brich den zweiten Timer ab", "Den zweiten"])
@pytest.mark.parametrize("minutes", [None, 5, 10])
def test_a_place_belongs_to_the_timers_that_were_named(
    home: Home, minutes: int | None, said: str, asking: str
) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        pebbo = home.pebbo()
        for length in (5, 10):
            await pebbo.ask("start_timer", minutes=length)
        question = await pebbo.ask(asking)
        # The first one ends before the answer.
        pebbo.time.passes(301)
        await pebbo.timers.run()
        assert pebbo.running() == [600]
        context = ToolContext(
            home.store,
            home.sara,
            pebbo.state,
            origin="voice",
            utterance=said,
            previous_reply=question.say,
        )
        context.consent = given
        call = {} if minutes is None else {"minutes": minutes}
        result = await home.registry.call("cancel_timer", call, context)
        if asking == "timer_status":
            expected = "unwanted" if said == "Den zweiten" else "unclear"
        elif minutes == (10 if "first" in said else 5):
            expected = "unclear"
        else:
            # Pebbo asked which one, so the place is the one in that question.
            expected = "missing" if "first" in said else "cancelled"
        assert result.outcome == expected
        assert pebbo.running() == ([] if expected == "cancelled" else [600])

    asyncio.run(scene())


@pytest.mark.parametrize(("minutes", "left"), [(10, [300, 600]), (5, [600]), (None, [300, 600])])
def test_a_place_without_a_question_must_match_the_call(
    home: Home, minutes: int | None, left: list[int]
) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        pebbo = home.pebbo()
        for length in (5, 10):
            await pebbo.ask("start_timer", minutes=length)
        context = ToolContext(
            home.store, home.sara, pebbo.state, origin="voice", utterance="Brich den ersten Timer ab"
        )
        context.consent = given
        await home.registry.call("cancel_timer", {} if minutes is None else {"minutes": minutes}, context)
        assert pebbo.running() == left

    asyncio.run(scene())


@pytest.mark.parametrize("text", ["Cancel them both", "Brich sie beide ab", "Cancel them all"])
def test_them_are_the_timers_pebbo_just_told_about(home: Home, text: str) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        pebbo = home.pebbo()
        for minutes in (5, 10):
            await pebbo.ask("start_timer", minutes=minutes)
        told = await pebbo.ask("timer_status")
        context = ToolContext(
            home.store, home.sara, pebbo.state, origin="voice", utterance=text, previous_reply=told.say
        )
        context.consent = given
        await home.registry.call("cancel_timer", {"all": True}, context)
        assert pebbo.running() == []

    asyncio.run(scene())


@pytest.mark.parametrize(
    "form", ["{}", "Ähm, {}, bitte", "Ich meine {}", "Brich {} ab", "Cancel {}", "Can you turn {} off?"]
)
@pytest.mark.parametrize(
    ("name", "minutes"),
    [
        ("den ersten", 5), ("den zweiten", 10), ("den letzten", 10), ("den kürzeren", 5),
        ("den längeren", 10),
        ("den mit fünf Minuten", 5), ("den Zehn-Minuten-Timer", 10), ("the first one", 5),
        ("the second one", 10), ("the shorter one", 5), ("the ten-minute one", 10), ("the last timer", 10),
        ("the second", 10), ("number two", 10), ("Nummer zwei", 10), ("Timer Nummer eins", 5),
        ("the 2nd", 10),
        ("den 2.", 10), ("den mit fünf", 5), ("the ten", 10), ("the 5 minute timer", 5), ("die Zehn", 10),
    ],
)  # fmt: skip
def test_a_choice_in_usual_words_stops_that_timer(home: Home, form: str, name: str, minutes: int) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        other = 15 - minutes
        for call, left in (
            ({}, [other * 60]),
            ({"minutes": minutes}, [other * 60]),
            # The model picked the wrong one, so Pebbo asks again.
            ({"minutes": other}, [300, 600]),
        ):
            pebbo = home.pebbo()
            for length in (5, 10):
                await pebbo.ask("start_timer", minutes=length)
            question = await pebbo.ask("cancel_timer")
            context = ToolContext(
                home.store,
                home.sara,
                pebbo.state,
                origin="voice",
                utterance=form.format(name),
                previous_reply=question.say,
            )
            context.consent = given
            await home.registry.call("cancel_timer", call, context)
            assert pebbo.running() == left, call

    asyncio.run(scene())


@pytest.mark.parametrize(
    ("text", "lengths"),
    [
        ("Den ersten und den zweiten", (5, 10)), ("The first and the third", (5, 15)),
        ("Den zweiten und den letzten, bitte", (10, 15)), ("Fünf Minuten und zehn Minuten", (5, 10)),
        ("Stop the five minute timer and the ten minute timer", (5, 10)),
        ("Stop the five and ten minute timers", (5, 10)), ("Den fünf und den zehn Minuten Timer", (5, 10)),
        ("Number one and number three", (5, 15)), ("The five and the fifteen", (5, 15)),
        ("Cancel the first one and the second one", (5, 10)),
    ],
)  # fmt: skip
def test_two_of_the_timers_are_named_at_once(home: Home, text: str, lengths: tuple[int, int]) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        for call in ({}, {"all": True}, {"minutes": 20}):
            pebbo = home.pebbo()
            for minutes in (5, 10, 15):
                await pebbo.ask("start_timer", minutes=minutes)
            question = await pebbo.ask("cancel_timer")
            context = ToolContext(
                home.store,
                home.sara,
                pebbo.state,
                origin="voice",
                utterance=text,
                previous_reply=question.say,
            )
            context.consent = given
            await home.registry.call("cancel_timer", call, context)
            gone = () if "minutes" in call else lengths
            assert pebbo.running() == [m * 60 for m in (5, 10, 15) if m not in gone], call

    asyncio.run(scene())


@pytest.mark.parametrize("calls", [[{}], [{"all": True}], [{"minutes": 5}, {"minutes": 10}]])
@pytest.mark.parametrize(
    "text", ["Den ersten und den zweiten", "Stop the five minute timer and the ten minute timer"]
)
def test_both_timers_named_one_by_one_stop(home: Home, text: str, calls: list[dict[str, Any]]) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        pebbo = home.pebbo()
        for minutes in (5, 10):
            await pebbo.ask("start_timer", minutes=minutes)
        question = await pebbo.ask("cancel_timer")
        # One sentence with all its calls, as the action agent carries them out.
        context = ToolContext(
            home.store, home.sara, pebbo.state, origin="voice", utterance=text, previous_reply=question.say
        )
        context.consent = given
        for call in calls:
            await home.registry.call("cancel_timer", call, context)
        assert pebbo.running() == []

    asyncio.run(scene())


@pytest.mark.parametrize(
    ("lengths", "text", "calls", "left"),
    [
        ((2, 120), "The two", [{}], (2, 120)), ((2, 120), "The two", [{"minutes": 2}], (120,)),
        ((2, 10, 120), "Den mit zwei", [{}], (2, 10, 120)),
        ((5, 10, 15), "Die letzten zwei", [{}], (5,)),
        ((5, 10), "Cancel the five-minute timer and the ten-minute timer too", [{"minutes": 5}], (10,)),
        ((5, 10), "Cancel the five-minute timer and the ten-minute timer too",
         [{"minutes": 5}, {"minutes": 10}], ()),
        ((5, 10), "Den ersten und auch den zweiten", [{}], ()),
        ((5, 10), "Cancel the first timer and switch off the second light", [{"minutes": 5}], (10,)),
        ((5, 10), "Cancel the first one and switch off the second light", [{}], (10,)),
        ((5, 10, 15), "Den mit fünf Minuten und den letzten", [{"minutes": 5}, {"minutes": 15}], (10,)),
        ((5, 10, 15), "Den ersten und den zweiten", [{"minutes": 5}, {"minutes": 10}], (15,)),
        ((5, 10, 15), "Den zweiten", [{"minutes": 10}], (5, 15)),
        ((5, 10, 15), "Den ersten, nein, den zweiten", [{}], (5, 15)),
        ((5, 10), "Both, I mean the second", [{"minutes": 10}], (5,)),
        ((5, 10), "Both, and turn on the kitchen light", [{"all": True}], ()),
        ((5, 10), "Den ersten, also den Zehn-Minuten-Timer", [{}], (5, 10)),
        ((5, 10), "The lights are still on. Turn them all off.", [{}], (5, 10)),
        ((5, 10, 15), "Switch off lights one and two and cancel the last timer", [{}], (5, 10)),
        ((5, 10, 15), "Turn off the first and the second light and cancel the last timer", [{}], (5, 10)),
        ((5, 10), "Beide und mach das Licht aus", [{"all": True}], ()),
        ((5, 10), "Die beiden, bitte", [{"all": True}], ()), ((5, 10), "Brich die beiden ab", [{}], ()),
        ((5, 10), "The ten-minute timer I just set", [{"minutes": 10}], (5,)),
        ((5, 10), "Den ersten, nicht den zweiten", [{"minutes": 5}], (10,)),
        ((5, 10), "Cancel the first one, not the second one", [{}], (10,)),
        ((5, 10), "Nicht den ersten", [{"minutes": 5}], (5, 10)),
        ((5, 10, 15), "All but the first", [{"all": True}], (5,)),
        ((5, 10, 15), "Alle ausser dem letzten", [{"minutes": 5}, {"minutes": 10}], (15,)),
        ((5, 10, 15), "Cancel all timers except the ten-minute one", [{}], (10,)),
        ((5, 10, 15), "Den mittleren", [{}], (5, 15)),
        ((5, 10), "Den ersten, also den Fünf-Minuten-Timer", [{}], (10,)),
        ((5, 10), "The first one, the ten-minute timer", [{"minutes": 10}], (5, 10)),
        ((5, 10, 15), "Den ersten und also den letzten", [{}], (5, 10, 15)),
        ((5, 10, 15), "The first and also the last", [{}], (10,)),
        ((5, 10, 15), "The lights are still on. Turn them all off and cancel the first timer",
         [{"minutes": 5}], (10, 15)),
        ((5, 10, 15), "Switch off the second light and cancel the first one", [{}], (10, 15)),
        ((5, 10, 15), "Don't cancel it, I mean the second one", [{}], (5, 10, 15)),
        ((5, 10, 15), "Die letzten zwei", [{"minutes": 10}, {"minutes": 15}], (5,)),
        ((5, 10, 15), "The first two", [{}], (15,)),
        ((5, 10, 15), "Die ersten beiden", [{"all": True}], (15,)),
        ((5, 10, 15), "Den zweiten bitte und mach das Licht aus", [{"minutes": 10}], (5, 15)),
        ((5, 10, 15), "Den mit zwei", [{}], (5, 10, 15)),
        ((5, 10), "Den zweiten, nein, beide", [{"all": True}], ()),
        ((5, 10), "Cancel the five-minute timer and the ten-minute timer I just set",
         [{"minutes": 5}, {"minutes": 10}], ()),
        ((5, 10, 15), "Not the first one, but the second", [{"minutes": 10}], (5, 15)),
        ((5, 10, 15), "Den ersten, nicht den zweiten", [{"minutes": 10}], (5, 10, 15)),
        ((5, 10), "Stop the five minute timer and the seven minute timer", [{}], (5, 10)),
        ((5, 10, 15), "Alle, nur den ersten nicht", [{"minutes": 10}], (5, 15)),
        ((5, 10, 15), "Brich alle Timer ab, aber lass den ersten und den letzten laufen", [{}], (5, 15)),
        ((5, 10, 15), "Stell alle Timer ausser dem ersten ab", [{}], (5,)),
        ((5, 10, 15), "Cancel all timers and keep my second timer. Turn off the light", [{}], (10,)),
        ((5, 10, 15), "Cancel all timers except the first one and turn off all the lights", [{}], (5,)),
        ((5, 10, 15), "Not the first one, but all of them", [{}], ()),
        ((5, 10, 15), "Cancel all timers except the timer I just set", [{"minutes": 5}], (5, 10, 15)),
        ((5, 10, 15), "Cancel all timers except the timer I just set", [{"all": True}], (5, 10, 15)),
        ((5, 10, 15), "Cancel the first timer and turn off all the lights except the second one", [{}],
         (10, 15)),
        ((5, 10, 15), "Cancel the first timer and turn off all lights except the first one", [{}], (10, 15)),
        ((10, 15), "Cancel the five-minute timer and the second alarm", [{}], (10, 15)),
        ((5, 10, 15), "Cancel the five-minute timer and my second alarm", [{}], (10, 15)),
        ((5, 10, 15), "Cancel my five and ten minute timers", [{"minutes": 5}, {"minutes": 10}], (15,)),
        ((5, 10, 15), "Maybe cancel the second timer?", [{}], (5, 10, 15)),
        ((5, 10, 15), "Cancel all timers except the first one and keep the second one running",
         [{}], (5, 10)),
        ((5, 10, 15), "Cancel all timers except the five-minute one and the timer I just set",
         [{}], (5, 10, 15)),
        ((5, 10, 15), "Cancel all timers except the first or the last", [{}], (5, 15)),
        ((5, 10, 15), "Alle, weder den ersten noch den letzten", [{"minutes": 10}], (5, 10, 15)),
        ((5, 10, 15), "Den ersten, doch nicht den ersten", [{}], (5, 10, 15)),
        ((5, 10, 15), "Den ersten und den zweiten, den zweiten lass laufen", [{}], (5, 10, 15)),
        ((5, 10, 15), "The first and the second, not the first", [{"minutes": 5}], (5, 10, 15)),
        ((5, 10, 15), "Can you cancel the second timer?", [{}], (5, 15)),
        ((5, 10, 15), "Maybe cancel the second timer", [{}], (5, 10, 15)),
        ((5, 10, 15), "Vielleicht den zweiten", [{}], (5, 15)),
        # However it is said that one of them stays, no call stops them all.
        *(((5, 10, 15), text, [{"all": True}, {}, {"minutes": 5}, {"minutes": 15}], (5, 10, 15)) for text in (
            "Brich alle Timer ab, der Zehn-Minuten-Timer bleibt", "Alle, der erste läuft weiter",
            "Brich alle Timer ab und lass den ersten weiter laufen", "Alle, den ersten behalte ich",
            "Cancel all timers, the ten-minute one stays", "All of them, the first one keeps running",
            "Alle, den mit zehn behalte ich", "Brich alle Timer ab, der längste bleibt",
            "Alle, die Zehn bleibt", "Alle, die Zehn ist noch wichtig", "Alle, den anderen brauche ich noch",
            "Brich alle Timer ab, den für die Nudeln brauche ich noch",
            "Brich alle Timer ab, der für die Nudeln muss noch laufen", "Alle, nur die Nudeln nicht",
            "Cancel all timers, make an exception for the first one",
            "Alle, mach eine Ausnahme für die Nudeln", "Alle, mit einer Ausnahme, den Zehn-Minuten-Timer",
            "Brich alle Timer ab, schalte den anderen nicht aus",
            "Brich alle Timer ab, die Nudeln können laufen", "Brich alle Timer ab, abgesehen von den Nudeln",
            "Cancel all timers, the pasta can run", "Cancel all timers, skip the pasta",
            "Alle, mach noch den ersten fertig", "Alle, mach beim ersten weiter",
            "Cancel all timers, but not the pasta", "Cancel all timers, the pasta still needs it",
            "Cancel all timers, the longest one stays", "All of them, but the ten stays",
            "Cancel all timers, but I want to keep the last", "Alle und ausser den ersten meine ich",
        )),
        *(((5, 10, 15), text, [{"all": True}], ()) for text in (
            "Cancel all timers and turn on the second light", "The timers are annoying, cancel them all",
            "Cancel all timers and remind me in five minutes to call", "Wait, cancel all timers",
            "Lösch alle Timer, ich brauche sie nicht mehr", "Die Timer nerven, brich alle Timer ab",
            "Cancel all timers and start a new one for ten minutes", "Brich alle Timer ab, es dauert zu lang",
            "Brich alle Timer ab und stell einen neuen Timer auf fünf Minuten",
            "Lösch alle Timer und stell einen neuen auf fünf Minuten",
            "Brich alle Timer ab und lass das Licht an", "Cancel all timers and leave the kitchen light on",
            "Brich alle Timer ab, ich muss los", "Cancel all timers, the pasta is done",
        )),
        ((5, 10, 15), "Tonight, cancel the first one", [{}], (5, 10, 15)),
        ((5, 10, 15), "As soon as the pasta is done, cancel the first one", [{}], (5, 10, 15)),
        ((5, 10, 15), "Cancel all timers and keep the first until eight", [{}], (5, 10, 15)),
        ((5, 10, 15), "Cancel all timers except the first one when I get home", [{}], (5, 10, 15)),
    ],
)  # fmt: skip
def test_the_words_say_which_timers(
    home: Home, lengths: tuple[int, ...], text: str, calls: list[dict[str, Any]], left: tuple[int, ...]
) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        pebbo = home.pebbo()
        for minutes in lengths:
            await pebbo.ask("start_timer", minutes=minutes)
        question = await pebbo.ask("cancel_timer")
        # One sentence with all its calls, as the action agent carries them out.
        context = ToolContext(
            home.store, home.sara, pebbo.state, origin="voice", utterance=text, previous_reply=question.say
        )
        context.consent = given
        for call in calls:
            result = await home.registry.call("cancel_timer", call, context)
            assert result.ok is (len(left) < len(lengths))
        assert pebbo.running() == [minutes * 60 for minutes in left]

    asyncio.run(scene())


@pytest.mark.parametrize(
    ("form", "joined", "names"),
    [
        (
            form,
            joined,
            [("den ersten", 5), ("den mit zehn", 10), ("den 15-Minuten-Timer", 15), ("den letzten", 15)],
        )
        for form in (
            "{}",
            "Ähm, {}, danke",
            "Brich {} bitte ab",
            "Mach {} aus",
            "Stopp {} und mach das Licht aus",
        )
        for joined in (" und ", " und auch ", ", ")
    ]
    + [
        (
            form,
            joined,
            [("the first one", 5), ("the ten", 10), ("number two", 10), ("the 15 minute timer", 15)],
        )
        for form in ("{}", "Um, {} please", "Turn {} off too", "Stop {} and switch off the second light")
        for joined in (" and ", " and also ", ", ")
    ],
)
def test_one_or_two_timers_in_usual_words(form: str, joined: str, names: list[tuple[str, int]]) -> None:
    listed = [300, 600, 900]
    for (one, first), (other, second) in itertools.product(names, names):
        text = form.format(one if first == second else f"{one}{joined}{other}")
        said = _each_with_its_unit(_in_whole_units(text))
        named, clear = _named_timers(what_stops(said), listed)
        places = [any(word in name for word in ("erst", "letzt", "first", "two")) for name in (one, other)]
        if joined == ", " and first != second and places[0] != places[1]:
            # "The first, the 15 minute timer" may be meant as one, so Pebbo asks.
            assert (named, clear) == ([], False), text
            continue
        assert (set(named), clear) == ({first * 60, second * 60}, True), text
        assert asks_to_cancel_timer(said, choosing=True, everything=False), text


@pytest.mark.parametrize(
    "other",
    [
        "mach das Licht aus", "schalte die zweite Lampe aus", "spiel das zweite Lied",
        "turn all the lights off", "switch off lights one and two", "turn off the first and the second light",
        "turn on the second light", "the lights are still on. Turn them all off", "tell me a joke",
    ],
)  # fmt: skip
@pytest.mark.parametrize("order", ["{0} and {1}", "{1}. {0}", "{0}, then {1}", "{1} and {0}"])
def test_another_request_changes_no_choice(other: str, order: str) -> None:
    for name, chosen in (
        ("den ersten", {300}), ("stop the second please", {600}), ("the last two", {600, 900}),
        ("the ten-minute timer", {600}), ("den ersten und den letzten", {300, 900}),
    ):  # fmt: skip
        said = _each_with_its_unit(_in_whole_units(order.format(name, other)))
        named, clear = _named_timers(what_stops(said), [300, 600, 900])
        assert (set(named), clear) == (chosen, True), said
        assert not cancels_all(what_stops(said), choosing=True), said
        assert asks_to_cancel_timer(said, choosing=True, everything=False), said


@pytest.mark.parametrize(
    ("form", "stops"),
    [
        *((form, True) for form in (
            "Ich glaube {0}", "{0} würde ich sagen", "Am besten {0}", "{0}, wenn's geht",
            "{0} kannst du stoppen",
            "{0} brauche ich nicht mehr", "Kannst du bitte {0} stoppen?", "{0}, den anderen lass laufen",
            "I think {1}", "{1}, I'd say", "Let's go with {1}", "That would be {1}", "{1} can go",
            "Get rid of {1}",
            "I don't need {1} anymore", "Can you please cancel {1}?", "Keep the other one and cancel {1}",
        )),
        *((form, False) for form in (
            "Nicht {0}", "Lass {0} laufen", "{0} brauche ich noch", "Wie lange läuft {0} noch?",
            "Verlängere {0}",
            "Keep {1}", "Don't stop {1}", "{1} should keep running", "I still need {1}", "Stop {1} at six",
        )),
    ],
)  # fmt: skip
def test_an_answer_may_have_words_around_it(form: str, stops: bool) -> None:
    for german, english in (("den ersten", "the first one"), ("den mit zehn Minuten", "the ten-minute one")):
        said = _in_whole_units(form.format(german, english))
        said = choice_and_excluded(corrected_choice(bare_choice(said)))[0]
        assert asks_to_cancel_timer(said, choosing=True, everything=False) is stops, said
        if stops:
            chosen = 300 if "first" in said or "erst" in said else 600
            assert _named_timers(what_stops(said), [300, 600, 900]) == ([chosen], True), said


@pytest.mark.parametrize(
    ("text", "calls", "left"),
    [
        ("Cancel all timers except the second", (5, 15), (10,)),
        ("Cancel all timers except the second", (5, 10, 15), (10,)),
        ("Cancel the first timer", (5, 10, 15), (10, 15)),
        ("Brich den letzten Timer ab", (15, 10, 5), (5, 10)),
        ("Cancel the first two timers", (5, 10), (15,)),
        ("Stopp die ersten beiden Timer", (10, 5), (15,)),
        ("Cancel the first two timers", (15, 5, 10), (15,)),
    ],
)
def test_a_place_stays_the_same_for_every_call_of_a_sentence(
    home: Home, text: str, calls: tuple[int, ...], left: tuple[int, ...]
) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        pebbo = home.pebbo()
        for minutes in (5, 10, 15):
            await pebbo.ask("start_timer", minutes=minutes)
        context = ToolContext(home.store, home.sara, pebbo.state, origin="voice", utterance=text)
        context.consent = given
        for minutes in calls:
            await home.registry.call("cancel_timer", {"minutes": minutes}, context)
        assert pebbo.running() == [minutes * 60 for minutes in left]

    asyncio.run(scene())


@pytest.mark.parametrize("text", ["Both", "Beide, bitte", "Den ersten und den zweiten", "All of them"])
def test_both_still_counts_after_one_has_ended(home: Home, text: str) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        pebbo = home.pebbo()
        for minutes in (5, 10):
            await pebbo.ask("start_timer", minutes=minutes)
        question = await pebbo.ask("cancel_timer")
        pebbo.time.passes(301)
        await pebbo.timers.run()
        context = ToolContext(
            home.store, home.sara, pebbo.state, origin="voice", utterance=text, previous_reply=question.say
        )
        context.consent = given
        result = await home.registry.call("cancel_timer", {"all": True}, context)
        assert result.ok and pebbo.running() == []

    asyncio.run(scene())


@pytest.mark.parametrize("text", ["Both", "Alle beide"])
def test_both_means_two_timers(home: Home, text: str) -> None:
    async def given(action: str) -> Literal["given"]:
        return "given"

    async def scene() -> None:
        pebbo = home.pebbo()
        for minutes in (5, 10, 15):
            await pebbo.ask("start_timer", minutes=minutes)
        for left in ([300, 600, 900], []):
            question = await pebbo.ask("cancel_timer")
            context = ToolContext(
                home.store,
                home.sara,
                pebbo.state,
                origin="voice",
                utterance=text,
                previous_reply=question.say,
            )
            context.consent = given
            await home.registry.call("cancel_timer", {"all": True}, context)
            assert pebbo.running() == left
            await pebbo.ask("cancel_timer", minutes=15)

    asyncio.run(scene())


@pytest.mark.parametrize(
    ("text", "length"),
    [
        ("half a minute", (True, 30)), ("eine halbe Minute", (True, 30)), ("half an hour", (True, 1800)),
        ("a quarter of an hour", (True, 900)), ("one and a half hours", (True, 5400)),
        ("a minute and a half", (True, 90)), ("two and a half hours", (True, 9000)),
        ("zweieinhalb Stunden", (True, 9000)), ("anderthalb Stunden", (True, 5400)),
        ("eineinhalb Minuten", (True, 90)), ("the fourteen-minute one", (True, 840)),

        ("1,5 Minuten", (True, 90)), ("1.5 minutes", (True, 90)), ("0,5 Stunden", (True, 1800)),
        ("eins Komma fünf Minuten", (True, 90)), ("one point five minutes", (True, 90)),
        ("5 1/2 minutes", (True, None)), ("five or ten minutes", (True, None)),
        ("drei viertel Stunden", (True, 2700)), ("three quarters of an hour", (True, 2700)),
        ("a minute", (True, 60)), ("one hour and five minutes", (True, 3900)), ("den Timer", (False, None)),
        ("eine Dreiviertelstunde", (True, 2700)), ("the second one", (False, None)),
        ("fünf Minuten und zehn Minuten", (True, None)),
    ],
)  # fmt: skip
def test_the_length_a_sentence_names(text: str, length: tuple[bool, int | None]) -> None:
    assert _named_length(text) == length


@pytest.mark.parametrize(
    "text", ["Cancel the one hour and five minutes timer", "Brich den Timer für 1 Stunde und 5 Minuten ab"]
)
def test_a_length_in_two_parts_stays_one(text: str) -> None:
    assert _named_length(what_stops(_in_whole_units(text))) == (True, 3900)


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


# "Stopp den Timer" ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("heard", "meant"),
    [
        ("Stopp den Timer", "one"),
        ("Stopp den Timer.", "one"),
        ("stop den timer", "one"),
        ("Stopp, den Timer!", "one"),
        ("Stopp bitte den Timer", "one"),
        ("Bitte stopp den Timer", "one"),
        ("Stopp den Timer bitte", "one"),
        ("Stopp Timer", "one"),
        ("Timer stopp", "one"),
        ("Stop the timer", "one"),
        ("Stop the timer, please", "one"),
        ("Stop timer", "one"),
        ("Stopp alle Timer", "all"),
        ("Alle Timer stopp", "all"),
        ("Stop all timers", "all"),
        ("Stop all the timers", "all"),
    ],
)
def test_only_a_whole_and_explicit_stop_of_the_timer_means_the_timer(heard: str, meant: str) -> None:
    assert stop_asked(heard) == meant


@pytest.mark.parametrize(
    "heard",
    [
        "",
        "Stopp",
        "Stop",
        "Halt",
        "Ruhe",
        "Timer",
        "den Timer",
        "Stopp den",
        "Stopp, stopp",
        "Halt, stopp bitte",
        "Halt den Timer",
        "Ruhe Timer",
        "Pause den Timer",
        "Schluss mit dem Timer",
        "Stopp den Timer nicht",
        "Stopp den Timer nicht mehr",
        "Stopp, ich stelle den Timer",
        "Stopp ich meine den Timer",
        "Stopp den Timer und das Licht",
        "Stopp das Licht",
        "Stopp die Musik",
        "Stopp die Timer",
        "Stopp einen Timer",
        "Stopp den Wecker",
        "Stopp den Teimer",
        "Stop the time",
        "Stop the timers",
        "Stopp den Timer Timer",
        "Stopp den Timer in der Küche",
        "Stopp den Timer über fünf Minuten",
        "Hey Pebbo, stopp den Timer",
        "Soll ich den Timer stoppen",
        "Der Timer stoppt",
        "Stoppuhr",
        "Stopp den Timer alle",
    ],
)
def test_anything_else_with_a_stop_word_or_a_timer_in_it_does_not_mean_the_timer(heard: str) -> None:
    assert stop_asked(heard) is None


def test_stop_the_timer_cancels_the_only_timer_here_and_says_so(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        assert await pebbo.hears("Stopp den Timer")
        assert pebbo.running() == [] and pebbo.loudspeaker.heard == ["Timer abgebrochen: 5 Minuten."]
        pebbo.time.passes(400)
        assert await pebbo.timers.run() == []
        english = home.pebbo("en")
        await english.ask("start_timer", minutes=5)
        assert await english.hears("Stop the timer")
        assert english.running() == [] and english.loudspeaker.heard == ["Timer cancelled: 5 minutes."]

    asyncio.run(scene())


def test_stop_the_timer_with_several_timers_cancels_none_and_all_only_when_asked(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        await pebbo.ask("start_timer", minutes=10)
        assert await pebbo.hears("Stopp den Timer")
        assert pebbo.running() == [300, 600]
        assert pebbo.loudspeaker.heard == [
            "Hier laufen 2 Timer: 5 Minuten und 10 Minuten. Ich habe keinen abgebrochen."
        ]
        assert await pebbo.hears("Stopp alle Timer")
        assert pebbo.running() == [] and pebbo.loudspeaker.heard[1:] == ["Alle Timer abgebrochen."]
        # The model's way still asks, in a conversation that goes on.
        await pebbo.ask("start_timer", minutes=5)
        await pebbo.ask("start_timer", minutes=10)
        asked = await pebbo.ask("cancel_timer")
        assert asked.say.endswith("Sag mir, welchen ich abbrechen soll, oder alle.")
        english = home.pebbo("en")
        await english.ask("start_timer", minutes=5)
        await english.ask("start_timer", minutes=10)
        assert await english.hears("Stop the timer")
        assert english.loudspeaker.heard == [
            "2 timers are running here: 5 minutes and 10 minutes. I cancelled none of them."
        ]

    asyncio.run(scene())


def test_a_stop_that_is_not_about_the_timer_leaves_it_alone_and_says_nothing(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        for heard in ("Stopp", "Halt", "Ruhe", "Stopp, ich telefoniere", "Stopp den Timer nicht"):
            assert not await pebbo.hears(heard)
        assert pebbo.running() == [300] and pebbo.loudspeaker.asked == 0

    asyncio.run(scene())


def test_stop_the_timer_without_a_timer_here_is_only_a_stop(home: Home) -> None:
    async def scene() -> None:
        kitchen, office = home.pebbo(), home.pebbo()
        await kitchen.ask("start_timer", minutes=5)
        # No timer runs at the office Pebbo, and the one in the kitchen is not its business.
        assert not await office.hears("Stopp den Timer")
        assert not await office.hears("Stopp alle Timer")
        assert kitchen.running() == [300]
        assert office.loudspeaker.asked == 0 and kitchen.loudspeaker.asked == 0

    asyncio.run(scene())


def test_pebbos_own_voice_does_not_stop_the_timer(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        pebbo.stop = TimerStop(
            pebbo.timers, home.registry, home.store, pebbo.state, own_voice=lambda _text: True
        )
        await pebbo.ask("start_timer", minutes=5)
        assert not await pebbo.hears("Stopp den Timer")
        assert pebbo.running() == [300] and pebbo.loudspeaker.asked == 0

        # A check that fails must not reach the conversation, which has stopped by then.
        def broken(_text: str) -> bool:
            raise RuntimeError("Stopp den Timer")

        pebbo.stop = TimerStop(pebbo.timers, home.registry, home.store, pebbo.state, own_voice=broken)
        assert not await pebbo.hears("Stopp den Timer")
        assert pebbo.running() == [300] and pebbo.loudspeaker.asked == 0

    asyncio.run(scene())


def test_stop_the_timer_does_nothing_once_the_connection_is_over(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        # The confirmation is on its way when the client disconnects.
        pebbo.loudspeaker.hold = asyncio.Event()
        assert pebbo.stop.heard("Stopp den Timer")
        await asyncio.wait_for(pebbo.loudspeaker.waiting.wait(), 5)
        await pebbo.timers.close()
        pebbo.loudspeaker.hold.set()
        await pebbo.stop.settled()
        assert pebbo.loudspeaker.heard == []
        # And nothing is taken up after that.
        assert not await pebbo.hears("Stopp den Timer")
        assert pebbo.loudspeaker.asked == 1

    asyncio.run(scene())


def test_a_confirmation_that_can_no_longer_be_called_back_is_refused_at_the_output(home: Home) -> None:
    async def scene() -> None:
        on_its_way, heard = asyncio.Event(), []
        waiting = asyncio.Event()

        async def conversation(text: str, allowed: Allowed) -> Said:
            """A sentence that is already in the pipeline: only the question at the output stops it."""
            waiting.set()
            with suppress(asyncio.CancelledError):
                await on_its_way.wait()
            if not allowed():
                return "withheld"
            heard.append(text)
            return "played"

        pebbo = home.pebbo()
        pebbo.timers = LocalTimers(conversation, now=pebbo.time)
        pebbo.state.timers = pebbo.timers
        pebbo.stop = TimerStop(pebbo.timers, home.registry, home.store, pebbo.state)
        await pebbo.ask("start_timer", minutes=5)
        assert pebbo.stop.heard("Stopp den Timer")
        await asyncio.wait_for(waiting.wait(), 5)
        await pebbo.timers.close()
        await asyncio.wait_for(pebbo.stop.settled(), 5)
        assert heard == []

    asyncio.run(scene())


def test_a_confirmation_that_is_playing_stops_with_the_connection(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        pebbo.loudspeaker.playing = asyncio.Event()
        assert pebbo.stop.heard("Stopp den Timer")
        await asyncio.wait_for(pebbo.loudspeaker.waiting.wait(), 5)
        assert pebbo.loudspeaker.heard == ["Timer abgebrochen: 5 Minuten."] and pebbo.loudspeaker.stopped == 0
        await pebbo.timers.close()
        # At once, not when the conversation gives up on it a minute later.
        await asyncio.wait_for(pebbo.stop.settled(), 5)
        assert pebbo.loudspeaker.stopped == 1

    asyncio.run(scene())


def test_the_confirmation_of_a_stop_waits_for_whoever_is_speaking_and_is_said_once(home: Home) -> None:
    async def scene() -> None:
        speaking = asyncio.Event()
        waited = 0

        async def hear_out() -> bool:
            nonlocal waited
            waited += 1
            await speaking.wait()
            return True

        pebbo = home.pebbo(hear_out=hear_out)
        pebbo.stop = TimerStop(pebbo.timers, home.registry, home.store, pebbo.state)
        await pebbo.ask("start_timer", minutes=5)
        assert pebbo.stop.heard("Stopp den Timer")
        for _look in range(50):
            await asyncio.sleep(0)
        # The timer is gone at once, the sentence waits.
        assert pebbo.running() == [] and waited == 1 and pebbo.loudspeaker.asked == 0
        speaking.set()
        await pebbo.stop.settled()
        assert pebbo.loudspeaker.heard == ["Timer abgebrochen: 5 Minuten."]
        # A confirmation that was cut off is not said again.
        await pebbo.ask("start_timer", minutes=5)
        pebbo.loudspeaker.next = ["lost"]
        assert await pebbo.hears("Stopp den Timer")
        assert pebbo.running() == [] and pebbo.loudspeaker.asked == 2

    asyncio.run(scene())


def test_a_confirmation_of_which_nothing_was_heard_is_tried_again_for_a_moment(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(timers, "TELL_RETRY_SECONDS", 0.0)

    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        # The stop is still on its way through the conversation and takes the first tries with it.
        pebbo.loudspeaker.next = ["withheld", "withheld"]
        assert await pebbo.hears("Stopp den Timer")
        assert pebbo.loudspeaker.asked == 3 and pebbo.loudspeaker.heard == ["Timer abgebrochen: 5 Minuten."]
        # It gives up after a few tries. The timer is cancelled all the same.
        await pebbo.ask("start_timer", minutes=5)
        pebbo.loudspeaker.next = ["withheld"] * 50
        assert await pebbo.hears("Stopp den Timer")
        assert pebbo.loudspeaker.asked == 3 + timers.TELL_TRIES and len(pebbo.loudspeaker.heard) == 1
        assert pebbo.running() == []

    asyncio.run(scene())


def test_the_spoken_stop_is_a_guests_call_through_the_tools(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", home.sara, minutes=5)
        asked: list[tuple[str, dict[str, Any], ToolContext]] = []
        call = home.registry.call

        async def noted(name: str, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
            asked.append((name, arguments, context))
            return await call(name, arguments, context)

        home.registry.call = noted  # type: ignore[method-assign]
        assert await pebbo.hears("Stopp den Timer")
        # Only what ran when the stop was heard: the first timer of this Pebbo.
        assert [(name, arguments) for name, arguments, _context in asked] == [("cancel_timer", {})]
        context = asked[0][2]
        assert context.person is None and context.origin == "voice" and context.state is pebbo.state
        assert context.timers_until == 1
        # A core without the tool does nothing rather than something else.
        await pebbo.ask("start_timer", minutes=5)
        pebbo.stop = TimerStop(pebbo.timers, ToolRegistry(), home.store, pebbo.state)
        assert await pebbo.hears("Stopp den Timer")
        assert pebbo.running() == [300] and pebbo.loudspeaker.heard == ["Timer abgebrochen: 5 Minuten."]

    asyncio.run(scene())


# Found in review ---------------------------------------------------------------------------


def test_a_correction_in_the_same_instant_replaces_the_timer_started_last(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        # One sentence, three calls, and a clock that has not ticked in between.
        await pebbo.ask("start_timer", minutes=10)
        await pebbo.ask("start_timer", minutes=20)
        changed = await pebbo.ask("start_timer", minutes=30, replace=True)
        assert changed.outcome == "changed" and pebbo.running() == [600, 1800]

    asyncio.run(scene())


def test_a_new_timer_takes_the_place_of_one_of_its_length_whose_end_is_still_to_be_said(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        await pebbo.ask("start_timer", minutes=20)
        await pebbo.ask("start_timer", minutes=10)
        pebbo.time.passes(312)
        pebbo.loudspeaker.next = ["withheld"]
        assert said(await pebbo.timers.run()) == [(300, "withheld")]
        again = await pebbo.ask("start_timer", minutes=5)
        assert (again.outcome, again.say) == ("started", "Timer gestellt: 5 Minuten.")
        # One timer per length, also where no more would fit, and the end of the old one is not
        # said for the new one.
        assert pebbo.timers.status() == [(600, 288.0), (300, 300.0), (1200, 888.0)]
        pebbo.time.passes(RETRY_SECONDS)
        assert await pebbo.timers.run() == [] and pebbo.loudspeaker.heard == []
        gone = await pebbo.ask("cancel_timer", minutes=5)
        assert gone.say == "Timer abgebrochen: 5 Minuten." and pebbo.running() == [600, 1200]

    asyncio.run(scene())


def test_an_end_that_is_playing_stops_when_a_new_timer_of_its_length_is_started(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        pebbo.time.passes(300)
        pebbo.loudspeaker.playing = asyncio.Event()
        ending = asyncio.ensure_future(pebbo.timers.run())
        await asyncio.wait_for(pebbo.loudspeaker.waiting.wait(), 5)
        assert (await pebbo.ask("start_timer", minutes=5)).outcome == "started"
        assert said(await asyncio.wait_for(ending, 5)) == [(300, "lost")] and pebbo.loudspeaker.stopped == 1
        assert pebbo.timers.status() == [(300, 300.0)]

    asyncio.run(scene())


def test_all_is_only_said_when_no_timer_is_left(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        await pebbo.ask("start_timer", minutes=20)
        # Should two of one length ever run: both go, and Pebbo does not say that all are gone.
        pebbo.timers._timers.append(timers.Timer(300, 0.0, 900.0, 900.0))
        gone = await pebbo.ask("cancel_timer", minutes=5)
        assert gone.say == "Timer abgebrochen: 5 Minuten." and pebbo.running() == [1200]

    asyncio.run(scene())


def test_asking_again_in_the_last_instant_of_a_timer_is_still_answered(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        # The clock passes the end of the timer between finding it and saying how long it runs.
        moments = iter([1010.0, 1019.999])
        pebbo.timers = LocalTimers(pebbo.loudspeaker, now=lambda: next(moments, 1020.0))
        pebbo.state.timers = pebbo.timers
        assert (await pebbo.ask("start_timer", seconds=10)).outcome == "started"
        again = await pebbo.ask("start_timer", seconds=10)
        assert (again.ok, again.outcome) == (True, "known")
        assert again.say == "Ein Timer über 10 Sekunden läuft hier schon, noch eine Sekunde."

    asyncio.run(scene())


def test_only_a_voice_conversation_reaches_the_timers_of_a_pebbo(home: Home) -> None:
    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        for origin in ("phone:99", "routine:55", "", "voice:2"):
            for tool in ("start_timer", "timer_status", "cancel_timer"):
                context = ToolContext(home.store, home.sara, pebbo.state, origin=origin)
                result = await home.registry.call(tool, {"minutes": 9}, context)
                assert (result.ok, result.outcome, result.say) == (False, "unavailable", NOT_HERE), origin
        assert pebbo.running() == [300]

    asyncio.run(scene())


def test_a_stop_never_touches_a_timer_that_was_started_after_it(home: Home) -> None:
    async def scene() -> None:
        # The timer that was meant is gone by the time the stop is carried out, and another runs.
        for later in (29, 10):
            pebbo = home.pebbo()
            await pebbo.ask("start_timer", seconds=10)
            assert pebbo.stop.heard("Stopp den Timer")
            assert (await pebbo.ask("cancel_timer")).ok
            await pebbo.ask("start_timer", seconds=later)
            await pebbo.stop.settled()
            assert pebbo.running() == [later]
            assert pebbo.loudspeaker.heard == [], "nothing is said about a timer that is not there"
        # The one that was meant goes, the later one stays, and it is no question of several.
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", seconds=10)
        assert pebbo.stop.heard("Stopp den Timer")
        await pebbo.ask("start_timer", seconds=29)
        await pebbo.stop.settled()
        assert pebbo.running() == [29] and pebbo.loudspeaker.heard == ["Timer abgebrochen: 10 Sekunden."]
        # "Alle" are all that ran then, and Pebbo does not say that none is left.
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", seconds=10)
        await pebbo.ask("start_timer", seconds=20)
        assert pebbo.stop.heard("Stopp alle Timer")
        await pebbo.ask("start_timer", seconds=29)
        await pebbo.stop.settled()
        assert pebbo.running() == [29]
        assert pebbo.loudspeaker.heard == ["Timer abgebrochen: 10 Sekunden und 20 Sekunden."]

    asyncio.run(scene())


def test_what_a_model_adds_to_a_call_does_not_decide_which_timers_are_meant(home: Home) -> None:
    """Which timers ran when a stop was heard is the conversation's to say, never a model's."""

    async def scene() -> None:
        pebbo = home.pebbo()
        await pebbo.ask("start_timer", minutes=5)
        cancelled = await pebbo.ask("cancel_timer", until=0)
        assert cancelled.say == "Timer abgebrochen: 5 Minuten." and pebbo.running() == []
        await pebbo.ask("start_timer", minutes=5)
        await pebbo.ask("start_timer", minutes=10)
        cancelled = await pebbo.ask("cancel_timer", all=True, until=1)
        assert cancelled.say == "Alle Timer abgebrochen." and pebbo.running() == []

    asyncio.run(scene())


def test_a_timer_asked_for_before_the_person_cut_pebbo_off_is_left_alone(home: Home) -> None:
    """Nothing is started or cancelled for a sentence once the person spoke again, said stop or left."""

    async def scene() -> None:
        for cut in ("spoke again or said stop", "the conversation ended"):
            pebbo = home.pebbo()

            def asked_before_the_cut(pebbo: Pebbo = pebbo, cut: str = cut) -> ToolContext:
                context = ToolContext(home.store, None, pebbo.state, origin="voice")
                if cut == "the conversation ended":
                    pebbo.state.reset()
                else:
                    pebbo.state.routines.cut_off()
                return context

            started = await home.registry.call("start_timer", {"minutes": 5}, asked_before_the_cut())
            assert (started.outcome, started.say, started.ok) == ("cut off", "", False), cut
            assert pebbo.running() == [], cut
            await pebbo.ask("start_timer", minutes=5)
            cancelled = await home.registry.call("cancel_timer", {}, asked_before_the_cut())
            assert (cancelled.outcome, cancelled.say, cancelled.ok) == ("cut off", "", False), cut
            assert pebbo.running() == [300], cut
            # The timers are the connection's: the next sentence finds them as they are.
            assert (await pebbo.ask("cancel_timer")).say == "Timer abgebrochen: 5 Minuten.", cut

    asyncio.run(scene())


class Listener:
    """A Pebbo with the floor of its conversation: what was begun to be said, and what was understood."""

    def __init__(self, home: Home) -> None:
        self.floor = Floor()
        self.pebbo = home.pebbo(hear_out=self.floor.understood)
        self.pebbo.stop = TimerStop(
            self.pebbo.timers, home.registry, home.store, self.pebbo.state, floor=self.floor
        )

    def speaks(self) -> None:
        self.floor.speech_started()

    def pauses(self) -> None:
        self.floor.speech_stopped()

    def understood(self, text: str, *, last: bool = True, awake: bool = True) -> bool:
        """A transcript arrives, as the conversation sorts it: the stop first, then the floor.

        Not ``awake`` where Pebbo needs the wake phrase and a stop has ended the conversation.
        """
        stop = self.pebbo.stop
        meant = is_sleep_command(text) and (stop.heard(text) if awake else stop.again(text))
        self.floor.transcribed(last=last)
        return meant

    def says(self, text: str, *, awake: bool = True) -> bool:
        """Someone speaks, pauses, and the words are understood."""
        self.speaks()
        self.pauses()
        return self.understood(text, awake=awake)

    def noise(self) -> None:
        """Something sets the voice detection off, and speech recognition makes nothing of it."""
        self.speaks()
        self.pauses()

    async def done(self) -> None:
        await asyncio.wait_for(self.pebbo.stop.settled(), 5)


@pytest.fixture
def no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    """The person gets no time to go on, so only what was said by then counts."""
    monkeypatch.setattr(timer_stop, "GO_ON_SECONDS", 0.0)


@pytest.mark.usefixtures("no_pause")
def test_the_timer_is_stopped_only_once_the_sentence_is_over(home: Home) -> None:
    async def scene() -> None:
        there = Listener(home)
        await there.pebbo.ask("start_timer", minutes=5)
        there.speaks()
        there.pauses()
        assert there.understood("Stopp den Timer")
        # Not at once: the person may go on.
        assert there.pebbo.running() == [300]
        await there.pebbo.stop.settled()
        assert there.pebbo.running() == [] and there.pebbo.loudspeaker.heard == [
            "Timer abgebrochen: 5 Minuten."
        ]

    asyncio.run(scene())


@pytest.mark.usefixtures("no_pause")
@pytest.mark.parametrize("more", ["nicht", "in der Küche"])
@pytest.mark.parametrize("order", ["goes on before the first words are understood", "goes on after them"])
def test_words_after_stop_the_timer_make_it_another_sentence(home: Home, more: str, order: str) -> None:
    async def scene() -> None:
        there = Listener(home)
        await there.pebbo.ask("start_timer", minutes=5)
        there.speaks()
        there.pauses()
        if order == "goes on after them":
            assert there.understood("Stopp den Timer")
            there.speaks()
        else:
            there.speaks()
            assert there.understood("Stopp den Timer", last=False)
        there.pauses()
        assert not there.understood(more)
        await there.pebbo.stop.settled()
        assert there.pebbo.running() == [300] and there.pebbo.loudspeaker.asked == 0

    asyncio.run(scene())


@pytest.mark.usefixtures("no_pause")
@pytest.mark.parametrize("noise_before", [False, True])
def test_words_after_stop_the_timer_that_were_never_understood_leave_the_timer_alone(
    home: Home, monkeypatch: pytest.MonkeyPatch, noise_before: bool
) -> None:
    monkeypatch.setattr(floor_rules, "TRANSCRIPT_SECONDS", 0.05)

    async def scene() -> None:
        there = Listener(home)
        await there.pebbo.ask("start_timer", minutes=5)
        if noise_before:
            there.noise()
        assert there.says("Stopp den Timer")
        # They may have been "nicht".
        there.noise()
        await there.done()
        assert there.pebbo.running() == [300] and there.pebbo.loudspeaker.asked == 0

    asyncio.run(scene())


@pytest.mark.usefixtures("no_pause")
def test_words_after_stop_the_timer_that_someone_else_gave_up_on_leave_the_timer_alone(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(floor_rules, "TRANSCRIPT_SECONDS", 0.0)

    async def scene() -> None:
        there = Listener(home)
        await there.pebbo.ask("start_timer", minutes=5)
        assert there.says("Stopp den Timer")
        there.noise()
        # Something else that waits for those words, such as an answer, is the first to give up.
        assert not await there.floor.understood()
        await there.done()
        assert there.pebbo.running() == [300] and there.pebbo.loudspeaker.asked == 0

    asyncio.run(scene())


@pytest.mark.usefixtures("no_pause")
@pytest.mark.parametrize("noises", [1, 3])
def test_a_noise_before_stop_the_timer_does_not_keep_the_timer_running(home: Home, noises: int) -> None:
    """Only what comes after the sentence can make it another one."""

    async def scene() -> None:
        there = Listener(home)
        await there.pebbo.ask("start_timer", minutes=5)
        for _noise in range(noises):
            there.noise()
        assert there.says("Stopp den Timer")
        await there.done()
        assert there.pebbo.running() == []
        assert there.pebbo.loudspeaker.heard == ["Timer abgebrochen: 5 Minuten."]

    asyncio.run(scene())


# Where Pebbo needs the wake phrase, the stop has ended the conversation by the second time.
said_again = pytest.mark.parametrize("awake", [True, False], ids=["no wake phrase", "wake phrase"])


@pytest.mark.usefixtures("no_pause")
@said_again
def test_stop_the_timer_said_again_while_pebbo_waits_stops_the_timer_once(home: Home, awake: bool) -> None:
    async def scene() -> None:
        there = Listener(home)
        await there.pebbo.ask("start_timer", seconds=10)
        assert there.says("Stopp den Timer")
        # A timer that is started meanwhile is none that was meant, also not the second time.
        await there.pebbo.ask("start_timer", seconds=29)
        assert there.says("Stopp den Timer", awake=awake)
        assert there.says("Stopp den Timer", awake=awake)
        await there.done()
        assert there.pebbo.running() == [29]
        assert there.pebbo.loudspeaker.heard == ["Timer abgebrochen: 10 Sekunden."]

    asyncio.run(scene())


@pytest.mark.usefixtures("no_pause")
@said_again
def test_words_after_stop_the_timer_said_again_make_it_another_sentence(home: Home, awake: bool) -> None:
    async def scene() -> None:
        there = Listener(home)
        await there.pebbo.ask("start_timer", minutes=5)
        assert there.says("Stopp den Timer")
        assert there.says("Stopp den Timer", awake=awake)
        assert not there.says("nicht", awake=awake)
        await there.done()
        assert there.pebbo.running() == [300] and there.pebbo.loudspeaker.asked == 0

    asyncio.run(scene())


@pytest.mark.usefixtures("no_pause")
def test_another_stop_of_the_timers_is_no_repetition(home: Home) -> None:
    async def scene() -> None:
        # Where Pebbo sleeps by then, nothing new is asked of it: the first request is void as well.
        there = Listener(home)
        await there.pebbo.ask("start_timer", minutes=5)
        assert there.says("Stopp den Timer")
        assert not there.says("Stopp alle Timer", awake=False)
        await there.done()
        assert there.pebbo.running() == [300] and there.pebbo.loudspeaker.asked == 0
        # Where it still listens, the second sentence is a request of its own.
        there = Listener(home)
        await there.pebbo.ask("start_timer", minutes=5)
        await there.pebbo.ask("start_timer", minutes=10)
        assert there.says("Stopp den Timer")
        assert there.says("Stopp alle Timer")
        await there.done()
        assert there.pebbo.running() == []
        assert there.pebbo.loudspeaker.heard == ["Alle Timer abgebrochen."]

    asyncio.run(scene())


@pytest.mark.usefixtures("no_pause")
def test_pebbos_own_voice_repeats_no_stop_of_the_timer(home: Home) -> None:
    async def scene() -> None:
        there = Listener(home)
        own_voice = False
        there.pebbo.stop = TimerStop(
            there.pebbo.timers,
            home.registry,
            home.store,
            there.pebbo.state,
            own_voice=lambda _text: own_voice,
            floor=there.floor,
        )
        await there.pebbo.ask("start_timer", minutes=5)
        assert there.says("Stopp den Timer")
        # Nobody can tell what the person said meanwhile, so it is another sentence.
        own_voice = True
        assert not there.says("Stopp den Timer", awake=False)
        await there.done()
        assert there.pebbo.running() == [300] and there.pebbo.loudspeaker.asked == 0

    asyncio.run(scene())


@pytest.mark.usefixtures("no_pause")
def test_stop_the_timer_said_to_a_sleeping_pebbo_repeats_nothing_it_does_not_wait_on(home: Home) -> None:
    async def scene() -> None:
        there = Listener(home)
        await there.pebbo.ask("start_timer", minutes=5)
        await there.pebbo.ask("start_timer", minutes=10)
        # Nothing was asked while it was awake.
        assert not there.says("Stopp den Timer", awake=False)
        await there.done()
        assert there.pebbo.running() == [300, 600] and there.pebbo.loudspeaker.asked == 0
        # What was asked is done and said. The same words later are a sleeping Pebbo's.
        assert there.says("Stopp alle Timer")
        await there.done()
        assert there.pebbo.loudspeaker.heard == ["Alle Timer abgebrochen."]
        await there.pebbo.ask("start_timer", minutes=5)
        assert not there.says("Stopp alle Timer", awake=False)
        await there.done()
        assert there.pebbo.running() == [300] and there.pebbo.loudspeaker.asked == 1

    asyncio.run(scene())


# In the pipeline ---------------------------------------------------------------------------

pipeline_tests = pytest.mark.usefixtures("only_stand_in_models")
START = ("start_timer", {"minutes": 5})


class Noted(LocalTimers):
    """The real timers, which also note what they hand to the conversation and what became of it."""

    def __init__(self, announce: Announcer, **options: Any) -> None:
        self.told: list[tuple[str, Said]] = []
        # What stops a timer by word in this conversation.
        self.stop_word: TimerStop | None = None

        async def noted(text: str, allowed: Allowed) -> Said:
            said = await announce(text, allowed)
            self.told.append((text, said))
            return said

        super().__init__(noted, **options)

    @property
    def heard(self) -> list[tuple[str, Said]]:
        """What reached the loudspeaker, in whole or in part."""
        return [(text, said) for text, said in self.told if said != "withheld"]

    async def decided(self) -> None:
        """Wait until every stop word heard so far has stopped its timers or left them alone."""
        assert self.stop_word is not None
        await asyncio.wait_for(self.stop_word.settled(), 5)


Scene = Callable[[Stage, Noted, Time], Coroutine[Any, Any, None]]
Play = Callable[[Scene], None]


@asynccontextmanager
async def connected(
    wake: bool, monkeypatch: pytest.MonkeyPatch, *, pause: float | None = 0.05, language: str = "de"
) -> AsyncIterator[tuple[Stage, Noted, Time]]:
    """A conversation in the real pipeline whose timers go by a clock the test moves.

    After a stop word the person gets a short ``pause`` to go on. Without one it is as long as in
    a running core, for a scene that stops ``Stage.clock`` and lets that time pass itself.
    """
    with fake_ollama(lambda _kind, _body: {}) as ollama:
        time, made = Time(), []

        def timers(*arguments: Any, **options: Any) -> Noted:
            made.append(Noted(*arguments, **{**options, "now": time}))
            return made[-1]

        def stop_word(local: Noted, *arguments: Any, **options: Any) -> TimerStop:
            local.stop_word = TimerStop(local, *arguments, **options)
            return local.stop_word

        monkeypatch.setattr(pipeline, "LocalTimers", timers)
        monkeypatch.setattr(pipeline, "TimerStop", stop_word)
        if pause is not None:
            monkeypatch.setattr(timer_stop, "GO_ON_SECONDS", pause)
        async with Stage(ollama, wake=wake, language=language).running(monkeypatch) as stage:
            assert len(made) == 1 and made[0].language == language
            yield stage, made[0], time
        # The client disconnected.
        time.passes(MAX_SECONDS)
        assert await made[0].run() == [] and made[0].status() == []
        assert made[0].start(60) == ("ended", None)


def played_by(
    wake: bool, monkeypatch: pytest.MonkeyPatch, *, pause: float | None = 0.05, language: str = "de"
) -> Play:
    async def run(scene: Scene) -> None:
        async with connected(wake, monkeypatch, pause=pause, language=language) as (stage, local, time):
            await scene(stage, local, time)

    return lambda scene: asyncio.run(run(scene))


@pytest.fixture(params=[True, False], ids=["wake phrase", "no wake phrase"])
def play(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Play:
    return played_by(request.param, monkeypatch)


@pytest.fixture
def play_with_wake_phrase(monkeypatch: pytest.MonkeyPatch) -> Play:
    return played_by(True, monkeypatch)


@pytest.fixture(params=[True, False], ids=["wake phrase", "no wake phrase"])
def play_in_english(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Play:
    """A core whose speech language is English (``PEBBO_LANGUAGE=en``)."""
    return played_by(request.param, monkeypatch, language="en")


@pytest.fixture(params=[True, False], ids=["wake phrase", "no wake phrase"])
def play_by_the_clock(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Play:
    """For a scene about how long the person may take: it stops ``Stage.clock`` and moves it."""
    return played_by(request.param, monkeypatch, pause=None)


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
@pytest.mark.parametrize(
    ("language", "request_text", "timer", "placeholder"),
    [
        ("de", "Stell einen Timer und lies meine Liste vor", "Timer gestellt: 5 Minuten.", "aus den Listen"),
        ("en", "Set a timer and read my list", "Timer set: 5 minutes.", "from the person's lists"),
    ],
)
def test_only_the_list_is_replaced_in_the_next_prompt(
    monkeypatch: pytest.MonkeyPatch, language: str, request_text: str, timer: str, placeholder: str
) -> None:
    async def scene() -> None:
        async with connected(False, monkeypatch, language=language) as (stage, _local, _time):
            entry_book(stage.store).add(
                stage.sara, "list", "Zoo", ["Quarzlibelle"], source="app", origin="", pairing=""
            )
            stage.does(START, ("show_entries", {"list": "Zoo"}))
            await stage.say(stage.sara.id, request_text)
            await stage.silence()
            assert "Quarzlibelle" in spoken(stage) and timer in spoken(stage)
            stage.does()
            await stage.say(stage.sara.id, "Was noch?" if language == "de" else "What else?")
            await stage.silence()
            assert "Quarzlibelle" not in str(stage.seen) + str(stage.requests())
            assert placeholder in stage.seen[-1] and timer in stage.seen[-1]

    asyncio.run(scene())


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


def model_calls(stage: Stage) -> int:
    return len(stage.requests())


async def faded() -> None:
    """Speech that begins right after a sentence of Pebbo's may hold its echo. Let that moment pass."""
    await asyncio.sleep(backchannel._PRIVATE_FADES_SECONDS + 0.3)


async def awake_again(stage: Stage) -> None:
    """After a stop Pebbo sleeps, where it needs the wake phrase. Sara wakes it."""
    await faded()
    await stage.begin()


@pipeline_tests
def test_stop_the_timer_stops_pebbo_as_always_and_cancels_the_timer_without_a_model(play: Play) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        stage.does(START)
        await stage.say(GUEST, "Stell einen Timer auf fünf Minuten")
        await stage.silence()
        # Whatever a model would make of the sentence: it is not asked.
        stage.does(
            ("start_timer", {"minutes": 9}), ("control_device", {"name": "Küchenlicht", "action": "on"})
        )
        stage.played.clear()
        before = model_calls(stage)
        await stage.say(GUEST, "Stopp den Timer")
        await stage.until(lambda: len(local.heard) == 1)
        await stage.silence()
        assert local.status() == [] and local.heard == [("Timer abgebrochen: 5 Minuten.", "played")]
        # "Stopp" stops Pebbo, as always: no turn, no answer, and no model saw the sentence.
        assert stage.played == [] and model_calls(stage) == before and stage.lit() == 0
        assert stage.announced == 1 and "Timer abgebrochen" not in str(stage.requests()) + str(stage.seen)
        assert {text for text, _said in local.told} == {"Timer abgebrochen: 5 Minuten."}
        # The conversation is over where Pebbo listens for its name.
        await faded()
        stage.does(START)
        await stage.say(GUEST, "Stell einen Timer auf fünf Minuten")
        await stage.silence()
        assert (local.status() == []) == stage.wake
        time.passes(300)
        await stage.until(lambda: stage.announced == (1 if stage.wake else 2) and not local.status())
        await stage.silence()
        assert stage.announced == (1 if stage.wake else 2)

    play(scene)


@pipeline_tests
@pytest.mark.parametrize(
    ("told", "late", "runs_on"),
    [
        pytest.param("Timer abbrechen", False, True, id="a request in time"),
        pytest.param("Timer stopp", False, True, id="a stop in time"),
        # A stop word is compared for longer with everything Pebbo said.
        pytest.param("Timer stopp", True, True, id="a late stop"),
        pytest.param("Timer abbrechen", True, False, id="a late request"),
    ],
)
def test_the_echo_of_a_reminder_about_the_timer_leaves_it_running(
    play_by_the_clock: Play, told: str, late: bool, runs_on: bool
) -> None:
    """A request in an echo that begins too late to be known is a guest's, and a guest may cancel
    a timer. That is a documented limit (``docs/delivery.md``), not something wanted."""

    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        assert local.start(300)[0] == "started"
        stage.clock.stop()
        said = stage.remind(f"Sara, ich soll dich erinnern: {told}.")
        assert await said == "played"
        await stage.until(lambda: not stage.speaking)
        # The loudspeaker plays behind. The model would cancel the timer, if it were asked.
        stage.does(("cancel_timer", {}))
        before = model_calls(stage)
        await stage.clock.advance(backchannel.PRIVATE_GONE_SECONDS if late else 1.0)
        await stage.say(GUEST, told)
        await stage.settle()
        await stage.clock.advance(1.3)
        await local.decided()
        await stage.silence()
        assert local.status() == ([(300, 300.0)] if runs_on else [])
        if runs_on:
            assert local.told == [] and model_calls(stage) == before and stage.played == []

    play_by_the_clock(scene)


@pipeline_tests
def test_stop_the_timer_with_several_timers_cancels_none_and_names_them(play: Play) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        assert local.start(300)[0] == local.start(600)[0] == "started"
        before = model_calls(stage)
        await stage.say(GUEST, "Stopp den Timer")
        await stage.until(lambda: len(local.heard) == 1)
        await stage.silence()
        assert [seconds for seconds, _left in local.status()] == [300, 600]
        assert local.heard[0] == (
            "Hier laufen 2 Timer: 5 Minuten und 10 Minuten. Ich habe keinen abgebrochen.",
            "played",
        )
        await awake_again(stage)
        before = model_calls(stage)
        await stage.say(GUEST, "Stopp alle Timer")
        await stage.until(lambda: len(local.heard) == 2)
        await stage.silence()
        assert local.status() == [] and local.heard[1] == ("Alle Timer abgebrochen.", "played")
        assert stage.played == [] and model_calls(stage) == before

    play(scene)


@pipeline_tests
def test_every_other_stop_ends_the_conversation_in_silence_and_leaves_the_timer(play: Play) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        assert local.start(300)[0] == "started"
        for heard in (
            "Stopp",
            "Halt",
            "Ruhe",
            "Stopp, ich telefoniere",
            "Stopp den Timer nicht",
            "Halt den Timer",
        ):
            # The model would cancel it, if it were asked.
            stage.does(("cancel_timer", {}))
            before = model_calls(stage)
            await stage.say(GUEST, heard)
            await local.decided()
            await stage.silence()
            assert stage.played == [] and model_calls(stage) == before, heard
            assert local.status() == [(300, 300.0)] and local.told == [] and stage.announced == 0, heard
            stage.quiet()
            await awake_again(stage)

    play(scene)


@pipeline_tests
def test_stop_the_timer_said_where_no_timer_runs_stops_pebbo_and_nothing_else(play: Play) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        stage.does(START)
        before = model_calls(stage)
        await stage.say(GUEST, "Stopp den Timer")
        await local.decided()
        await stage.silence()
        assert stage.played == [] and model_calls(stage) == before
        assert local.status() == [] and local.told == [] and stage.announced == 0

    play(scene)


@pipeline_tests
def test_a_sleeping_pebbo_is_not_woken_by_a_stop_and_cancels_nothing(play_with_wake_phrase: Play) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        assert local.start(300)[0] == "started"
        await stage.say(GUEST, "Stopp")
        await local.decided()
        await stage.silence()
        # Asleep: neither the timer nor the conversation takes anything from what is said now.
        stage.does(("cancel_timer", {}))
        before = model_calls(stage)
        for heard in ("Stopp den Timer", "Stopp alle Timer", "Brich den Timer ab"):
            await stage.say(GUEST, heard)
            await local.decided()
            await stage.silence()
        assert stage.played == [] and model_calls(stage) == before
        assert local.status() == [(300, 300.0)] and local.told == [] and stage.announced == 0
        # With its name in the same breath the sentence wakes Pebbo, as before, and is a stop: the
        # conversation that the stop is said in was not awake yet.
        await stage.say(GUEST, "Hey Pebbo, stopp den Timer")
        await local.decided()
        await stage.silence()
        assert stage.played == [] and model_calls(stage) == before
        assert local.status() == [(300, 300.0)] and local.told == [] and stage.announced == 0
        # Now it is awake, and the same words mean the timer.
        await stage.say(GUEST, "Stopp den Timer")
        await stage.until(lambda: len(local.heard) == 1)
        assert local.status() == [] and local.heard == [("Timer abgebrochen: 5 Minuten.", "played")]
        assert stage.played == [] and model_calls(stage) == before

    play_with_wake_phrase(scene)


@pipeline_tests
def test_pebbos_own_words_in_the_microphone_do_not_stop_the_timer(play: Play) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        assert local.start(300)[0] == "started"
        stage.answer = "Sag einfach: Stopp den Timer."
        await stage.say(GUEST, "Wie werde ich den Timer wieder los?")
        await stage.until(lambda: "Timer" in spoken(stage))
        await stage.silence()
        # The microphone hears the end of Pebbo's own sentence.
        await stage.say(GUEST, "Stopp den Timer")
        await local.decided()
        await stage.silence()
        assert local.status() == [(300, 300.0)] and local.told == [] and stage.announced == 0

    play(scene)


@pipeline_tests
def test_stop_the_timer_said_over_the_end_of_one_timer_does_not_cancel_another(play: Play) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        assert local.start(300)[0] == local.start(600)[0] == "started"
        stage.sentence_seconds = 1.5
        time.passes(300)
        await stage.until(lambda: stage.announced == 1 and stage.speaking)
        # Nobody can tell which timer is meant, or how much of the sentence is Pebbo's own voice.
        await stage.start_speaking()
        await stage.until(lambda: [seconds for seconds, _left in local.status()] == [600])
        await stage.stop_speaking(GUEST)
        stage.sentence_seconds = 0.12
        await stage.transcript("Stopp den Timer")
        await local.decided()
        await stage.silence()
        assert [seconds for seconds, _left in local.status()] == [600]
        assert [said for _text, said in local.told] == ["lost"] and stage.announced == 1
        assert not reached_a_model_or_caption(stage)

    play(scene)


# How long the person may take. Each scene stops the clock, so only the scene lets time pass: the
# pause to go on is 1.2 seconds, and speech recognition may take 4 seconds for words that were begun.


@pipeline_tests
@pytest.mark.parametrize("more", ["nicht", "in der Küche"])
@pytest.mark.parametrize("order", ["goes on before the first words are understood", "goes on after them"])
def test_stop_the_timer_with_words_after_a_pause_stops_pebbo_and_not_the_timer(
    play_by_the_clock: Play, more: str, order: str
) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        assert local.start(300)[0] == "started"
        stage.sentence_seconds = 1.5
        stage.answer = "Das ist eine lange Antwort auf deine Frage."
        await stage.say(GUEST, "Erzähl mir bitte etwas")
        await stage.until(lambda: stage.speaking)
        stage.clock.stop()
        # The first words stop Pebbo at once, whatever comes after them.
        await stage.start_speaking()
        await stage.stop_speaking(GUEST)
        if order == "goes on after them":
            await stage.transcript("Stopp den Timer")
            await stage.until(lambda: not stage.speaking)
            await stage.clock.advance(1.0)
            await stage.start_speaking()
        else:
            await stage.start_speaking()
            await stage.transcript("Stopp den Timer", last=False)
            await stage.until(lambda: not stage.speaking)
        await stage.stop_speaking(GUEST)
        await stage.transcript(more)
        await stage.clock.advance(1.3)
        await local.decided()
        await stage.silence()
        assert local.status() == [(300, 300.0)] and local.told == [] and stage.announced == 0

    play_by_the_clock(scene)


@pipeline_tests
def test_stop_the_timer_is_carried_out_after_the_pause_for_more_words(play_by_the_clock: Play) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        assert local.start(300)[0] == "started"
        before = model_calls(stage)
        stage.clock.stop()
        await stage.say(GUEST, "Stopp den Timer")
        await stage.clock.advance(1.0)
        await stage.silence()
        # Pebbo has stopped, and still waits for what the person may add.
        assert local.status() == [(300, 300.0)] and local.told == []
        await stage.clock.advance(0.3)
        await local.decided()
        await stage.silence()
        assert local.status() == [] and local.heard == [("Timer abgebrochen: 5 Minuten.", "played")]
        assert stage.played == [] and model_calls(stage) == before

    play_by_the_clock(scene)


@pipeline_tests
@pytest.mark.parametrize("noises", [1, 2])
def test_a_noise_before_stop_the_timer_does_not_keep_the_timer_running_in_a_conversation(
    play_by_the_clock: Play, noises: int
) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        assert local.start(300)[0] == "started"
        before = model_calls(stage)
        stage.clock.stop()
        # Something sets the voice detection off, and speech recognition makes nothing of it.
        for _noise in range(noises):
            await stage.start_speaking()
            await stage.stop_speaking(GUEST)
        await stage.say(GUEST, "Stopp den Timer")
        await stage.clock.advance(1.3)
        await local.decided()
        await stage.silence()
        assert local.status() == [] and local.heard == [("Timer abgebrochen: 5 Minuten.", "played")]
        assert stage.played == [] and model_calls(stage) == before

    play_by_the_clock(scene)


@pipeline_tests
@pytest.mark.parametrize("noise_before", [False, True])
def test_a_noise_after_stop_the_timer_keeps_the_timer_running(
    play_by_the_clock: Play, noise_before: bool
) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        assert local.start(300)[0] == "started"
        stage.clock.stop()
        if noise_before:
            await stage.start_speaking()
            await stage.stop_speaking(GUEST)
        await stage.say(GUEST, "Stopp den Timer")
        # It may have been "nicht". Pebbo waits for the words, and they never come.
        await stage.start_speaking()
        await stage.stop_speaking(GUEST)
        await stage.clock.advance(1.2 + 4.1)
        await local.decided()
        await stage.silence()
        assert local.status() == [(300, 300.0)] and local.told == [] and stage.announced == 0

    play_by_the_clock(scene)


@pipeline_tests
def test_stop_the_timer_said_again_in_the_pause_stops_the_timer_after_a_pause_of_its_own(
    play_by_the_clock: Play,
) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        assert local.start(300)[0] == "started"
        # A model would cancel it, if the second sentence woke Pebbo and reached one.
        stage.does(("cancel_timer", {}))
        before = model_calls(stage)
        stage.clock.stop()
        await stage.say(GUEST, "Stopp den Timer")
        await stage.clock.advance(0.8)
        await stage.say(GUEST, "Stopp den Timer")
        await stage.clock.advance(1.0)
        await stage.silence()
        # The person may go on after the second time as after the first.
        assert local.status() == [(300, 300.0)] and local.told == []
        await stage.clock.advance(0.3)
        await local.decided()
        await stage.silence()
        assert local.status() == [] and local.heard == [("Timer abgebrochen: 5 Minuten.", "played")]
        assert stage.played == [] and model_calls(stage) == before and stage.announced == 1

    play_by_the_clock(scene)


@pipeline_tests
def test_stop_the_timer_said_again_with_words_after_it_leaves_the_timer_alone(
    play_by_the_clock: Play,
) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        assert local.start(300)[0] == "started"
        stage.clock.stop()
        await stage.say(GUEST, "Stopp den Timer")
        await stage.clock.advance(0.8)
        await stage.say(GUEST, "Stopp den Timer")
        await stage.clock.advance(0.8)
        await stage.say(GUEST, "nicht")
        await stage.clock.advance(1.3)
        await local.decided()
        await stage.silence()
        assert local.status() == [(300, 300.0)] and local.told == [] and stage.announced == 0

    play_by_the_clock(scene)


# With the voice of each turn (decision 160) -----------------------------------------------


async def acted(stage: Stage) -> None:
    """Wait until Pebbo has done, or left, what the sentences so far asked for."""
    await stage.until(lambda: not stage.floor.owes())
    await stage.silence()


@pipeline_tests
def test_a_timer_is_everyones_at_its_pebbo_whoever_asked_for_it(play: Play) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        # Sara's conversation. Her timer has no owner: Alex asks about it, and a voice Pebbo does
        # not know, in a conversation it took for Sara's, stops it.
        stage.does(START)
        await stage.say(stage.sara.id, "Stell einen Timer auf fünf Minuten")
        await stage.silence()
        assert spoken(stage) == "Mach ich! Timer gestellt: 5 Minuten."
        stage.does(("timer_status", {}))
        time.passes(60)
        await stage.say(stage.alex.id, "Wie lange läuft der Timer noch?")
        await stage.silence()
        assert spoken(stage).endswith("Der Timer über 5 Minuten läuft noch 4 Minuten.")
        stage.does(("cancel_timer", {}))
        await stage.say(GUEST, "Brich den Timer ab")
        await stage.silence()
        assert spoken(stage).endswith("Timer abgebrochen: 5 Minuten.") and local.status() == []
        # The other way round, with the stop word.
        stage.does(START)
        await stage.say(GUEST, "Stell einen Timer auf fünf Minuten")
        await stage.silence()
        assert local.status() == [(300, 300.0)]
        await faded()
        await stage.say(stage.alex.id, "Stopp den Timer")
        await local.decided()
        await stage.silence()
        assert local.status() == [] and local.heard == [("Timer abgebrochen: 5 Minuten.", "played")]
        # Nothing is kept about a timer. What the people said is theirs, as in every conversation.
        kept = [memory for memory in stage.store.all_memories() if memory.kind != "summary"]
        assert stage.store.reminders() == [] and kept == []

    play(scene)


@pipeline_tests
def test_a_timer_is_not_set_for_a_voice_that_was_deleted_meanwhile_and_like_a_guests_after_that(
    play: Play,
) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        stage.does(START)
        decide = stage.hold("decide")
        await stage.say(stage.sara.id, "Stell einen Timer auf fünf Minuten")
        await stage.while_thinking("decide")
        # What she asked for as Sara is not done for whoever speaks with that voice now.
        stage.store.reset_voice(stage.sara.id)
        decide.set()
        await acted(stage)
        assert local.status() == [] and "Timer" not in spoken(stage)
        # The same voice is a guest's now, and a guest may set a timer and stop it.
        stage.played.clear()
        stage.does(START)
        await stage.say(stage.sara.id, "Stell einen Timer auf fünf Minuten")
        await stage.silence()
        assert spoken(stage) == "Mach ich! Timer gestellt: 5 Minuten." and local.status() == [(300, 300.0)]
        await faded()
        await stage.say(stage.sara.id, "Stopp den Timer")
        await local.decided()
        await stage.silence()
        assert local.status() == [] and local.heard == [("Timer abgebrochen: 5 Minuten.", "played")]

    play(scene)


@pipeline_tests
@pytest.mark.parametrize("ran_before", [False, True])
@pytest.mark.parametrize("stop", ["Stopp den Timer", "Stopp"])
def test_a_timer_that_is_still_decided_on_is_not_started_after_a_stop(
    play: Play, stop: str, ran_before: bool
) -> None:
    """A stop only reaches the timers that run when it is heard. So none may start after it for a
    sentence from before it: nobody would hear of that timer until it ends."""

    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        if ran_before:
            assert local.start(600)[0] == "started"
        stage.does(START)
        decide = stage.hold("decide")
        await stage.say(GUEST, "Stell einen Timer auf fünf Minuten")
        await stage.while_thinking("decide")
        await stage.say(GUEST, stop)
        decide.set()
        await local.decided()
        await acted(stage)
        meant = ran_before and stop == "Stopp den Timer"
        assert local.heard == ([("Timer abgebrochen: 10 Minuten.", "played")] if meant else [])
        assert local.status() == ([(600, 600.0)] if ran_before and not meant else [])
        assert "Timer" not in spoken(stage)

    play(scene)


@pipeline_tests
def test_a_timer_is_not_started_once_the_person_went_on_speaking_and_she_is_told(play: Play) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        stage.does(START)
        decide = stage.hold("decide")
        await stage.say(stage.sara.id, "Stell einen Timer auf fünf Minuten")
        await stage.while_thinking("decide")
        stage.quiet()
        stage.answer = "Morgen wird es schön."
        await stage.say(stage.sara.id, "Wie wird morgen eigentlich das Wetter?")
        decide.set()
        await acted(stage)
        assert local.status() == [] and "Timer" not in spoken(stage)
        assert stage.played[-1] == LEFT_UNDONE

    play(scene)


@pipeline_tests
def test_stop_the_timer_said_by_someone_else_while_pebbo_speaks_stops_both(play_by_the_clock: Play) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        assert local.start(300)[0] == "started"
        stage.sentence_seconds = 1.5
        stage.answer = "Das ist eine lange Antwort auf deine Frage."
        await stage.say(stage.sara.id, "Erzähl mir bitte etwas")
        await stage.until(lambda: stage.speaking)
        stage.clock.stop()
        await stage.say(stage.alex.id, "Stopp den Timer")
        await stage.until(lambda: not stage.speaking)
        stage.played.clear()
        # Pebbo is silent at once. The timer waits for what may follow, also from a third voice.
        await stage.clock.advance(0.8)
        assert local.status() == [(300, 300.0)] and local.told == []
        await stage.say(GUEST, "Stopp den Timer")
        await stage.clock.advance(1.3)
        await local.decided()
        await stage.silence()
        assert local.status() == [] and local.heard == [("Timer abgebrochen: 5 Minuten.", "played")]
        assert stage.played == [] and stage.announced == 1
        assert "Stopp" not in str(stage.requests()) + str(stage.seen)

    play_by_the_clock(scene)


@pipeline_tests
@pytest.mark.parametrize("more", ["bitte", "alle", "Nein"])
def test_a_word_of_someone_else_after_stop_the_timer_leaves_the_timer_alone(
    play_by_the_clock: Play, more: str
) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        assert local.start(300)[0] == local.start(600)[0] == "started"
        # Where Pebbo still listens the word is a turn of its own, of which a model makes nothing.
        stage.quiet()
        stage.clock.stop()
        await stage.say(stage.sara.id, "Stopp alle Timer")
        await stage.clock.advance(0.8)
        await stage.say(stage.alex.id, more)
        await stage.clock.advance(1.3)
        await local.decided()
        await stage.silence()
        assert [seconds for seconds, _left in local.status()] == [300, 600]
        assert local.told == [] and stage.announced == 0

    play_by_the_clock(scene)


@pipeline_tests
def test_stop_all_timers_after_stop_the_timer_is_a_request_only_where_pebbo_still_listens(
    play_by_the_clock: Play,
) -> None:
    """A known limit: where Pebbo needs the wake phrase, it sleeps by the second sentence."""

    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        assert local.start(300)[0] == local.start(600)[0] == "started"
        before = model_calls(stage)
        stage.clock.stop()
        await stage.say(GUEST, "Stopp den Timer")
        await stage.clock.advance(0.8)
        await stage.say(GUEST, "Stopp alle Timer")
        await stage.clock.advance(1.3)
        await local.decided()
        await stage.silence()
        if stage.wake:
            assert [seconds for seconds, _left in local.status()] == [300, 600] and local.told == []
        else:
            assert local.status() == [] and local.heard == [("Alle Timer abgebrochen.", "played")]
        assert stage.played == [] and model_calls(stage) == before

    play_by_the_clock(scene)


@pipeline_tests
def test_a_core_that_speaks_english_sets_stops_and_ends_a_timer_in_english(play_in_english: Play) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        stage.does(START)
        await stage.say(GUEST, "Set a timer for five minutes")
        await stage.silence()
        assert spoken(stage) == "Will do! Timer set: 5 minutes."
        await faded()
        await stage.say(GUEST, "Stop the timer, please")
        await local.decided()
        await stage.silence()
        assert local.status() == [] and local.heard == [("Timer cancelled: 5 minutes.", "played")]
        stage.quiet()
        await awake_again(stage)
        assert local.start(10)[0] == local.start(20)[0] == "started"
        await stage.say(GUEST, "Stop the timer")
        await local.decided()
        await stage.silence()
        assert local.heard[1:] == [
            ("2 timers are running here: 10 seconds and 20 seconds. I cancelled none of them.", "played")
        ]
        time.passes(10)
        await stage.until(lambda: len(local.heard) == 3)
        assert local.heard[2] == ("The timer for 10 seconds is done.", "played")

    play_in_english(scene)


# With a goodbye in the same sentence ------------------------------------------------------

BYE = "Stell einen Timer auf fünf Minuten, tschüss"


async def timer_and_goodbye(stage: Stage) -> Callable[[], None]:
    """Someone asks for a timer and says goodbye. Pebbo has said goodbye and still decides."""
    stage.does(START)
    return await stage.say_with_goodbye(GUEST, BYE, "decide")


async def sleeps(stage: Stage) -> None:
    """Whatever is said now without the wake phrase reaches no model."""
    before = model_calls(stage)
    await faded()
    await stage.say(GUEST, "Wie wird morgen eigentlich das Wetter?")
    await stage.silence()
    assert model_calls(stage) == before


@pipeline_tests
def test_a_timer_asked_for_with_a_goodbye_is_set_before_pebbo_sleeps(play_with_wake_phrase: Play) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        release = await timer_and_goodbye(stage)
        conversation = stage.state.conversation
        release()
        await acted(stage)
        # The conversation has ended by itself, without another word.
        await stage.until(lambda: stage.state.conversation == conversation + 1)
        assert local.status() == [(300, 300.0)] and spoken(stage) == "Tschüss! Timer gestellt: 5 Minuten."
        await sleeps(stage)
        time.passes(300)
        await stage.until(lambda: stage.announced == 1 and not local.status())

    play_with_wake_phrase(scene)


@pipeline_tests
@pytest.mark.parametrize("more", ["Stopp", "Stopp den Timer", "Nein, lieber doch nicht"])
def test_words_after_the_goodbye_still_leave_the_timer_undone(play_with_wake_phrase: Play, more: str) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        release = await timer_and_goodbye(stage)
        before = model_calls(stage)
        await stage.say(GUEST, more)
        release()
        await local.decided()
        await acted(stage)
        # The conversation is over at once, as after every goodbye, and the words reach nobody.
        assert local.status() == [] and spoken(stage) == "Tschüss!" and local.told == []
        assert model_calls(stage) == before
        await sleeps(stage)

    play_with_wake_phrase(scene)


@pipeline_tests
def test_a_new_call_after_the_goodbye_is_a_new_conversation(play_with_wake_phrase: Play) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        release = await timer_and_goodbye(stage)
        stage.quiet()
        stage.answer = "Morgen wird es schön."
        await stage.say(GUEST, "Hey Pebbo, wie wird morgen eigentlich das Wetter?")
        release()
        await acted(stage)
        assert local.status() == [] and stage.played == ["Tschüss!", "Morgen wird es schön."]

    play_with_wake_phrase(scene)


@pipeline_tests
def test_no_timer_is_set_once_pebbo_waits_no_longer_after_the_goodbye(play_with_wake_phrase: Play) -> None:
    async def scene(stage: Stage, local: Noted, time: Time) -> None:
        release = await timer_and_goodbye(stage)
        conversation = stage.state.conversation
        stage.clock.stop()
        await stage.clock.advance(10.1)
        await stage.handled()
        await stage.until(lambda: stage.state.conversation == conversation + 1)
        release()
        await acted(stage)
        assert local.status() == [] and spoken(stage) == "Tschüss!"

    play_with_wake_phrase(scene)


@pytest.mark.parametrize("moment", ["before", "while someone speaks"])
def test_no_end_is_said_once_pebbo_stops(home: Home, moment: str) -> None:
    stopping = moment == "before"

    async def hear_out() -> None:
        nonlocal stopping
        stopping = True

    async def scene() -> None:
        pebbo = home.pebbo(hear_out=hear_out, stopping=lambda: stopping)
        await pebbo.ask("start_timer", minutes=5)
        pebbo.time.passes(300)
        assert said(await pebbo.timers.run()) == ([] if moment == "before" else [(300, "withheld")])
        assert pebbo.loudspeaker.heard == []

    asyncio.run(scene())
