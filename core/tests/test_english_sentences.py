"""What Pebbo's tools, reminders, briefing and approvals say in English, and that German stays.

Names and what people stored or said are never translated. ``test_english_scenes`` has the
conversations around these sentences.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest
from test_both_languages import GERMAN
from test_routines import Lights, active_routine, agrees, registry_with_lights

from pebbo import clock
from pebbo.briefing import briefing_text
from pebbo.calendars.storage import calendar_book
from pebbo.config import VoiceConfig
from pebbo.languages import Phrase, joined, listed, within
from pebbo.reminders import ReminderScheduler, reminder_text
from pebbo.routines.tools import routine_text
from pebbo.store import Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.registry import ToolContext, ToolResult
from pebbo.voice.actions import CONSENT_PROMPT, DECISION_PROMPT
from pebbo.voice.brevity import shorten
from pebbo.voice.honesty import claims_action, claims_to_eat, promises
from pebbo.voice.persona import SYSTEM_PROMPT
from pebbo.voice.pipeline import VoiceServices
from pebbo.voice.session import ConversationState
from pebbo.voice.summary import summarize

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

ZURICH = "Europe/Zurich"
TASK = "Müll für Zoë rausbringen"  # What someone stored in German is said as it is.


@pytest.fixture(autouse=True)
def morning(monkeypatch: pytest.MonkeyPatch) -> datetime:
    """Wednesday, 13 January 2027, 08:00."""
    monkeypatch.setenv("PEBBO_TIMEZONE", ZURICH)
    now = datetime(2027, 1, 13, 8, tzinfo=clock.timezone())
    monkeypatch.setattr(clock, "now", lambda: now)
    return now


@pytest.fixture
def store() -> Store:
    store = Store(":memory:")
    store.language = "en"
    return store


@pytest.fixture
def zoe(store: Store) -> Person:
    return store.add_person("Zoë", "owner")


def conversation(store: Store, person: Person | None, sentence: str = "") -> ToolContext:
    """A conversation in the app, in the language of the core, with someone who wants what they ask for."""
    state = ConversationState(
        store, recognizer=None, person=person, language=store.language, last_utterance=sentence
    )
    return ToolContext(store, person, state, agrees)


def call(store: Store, person: Person | None, tool: str, sentence: str = "", **arguments: Any) -> ToolResult:
    return asyncio.run(builtin_tools().call(tool, arguments, conversation(store, person, sentence)))


def german(text: str) -> list[str]:
    for own in (TASK, "Zoë", "Küche", "Lüften"):
        text = text.replace(own, "")
    return GERMAN.findall(text)


# The phrases -----------------------------------------------------------------


def test_a_phrase_is_german_until_someone_asks_for_english() -> None:
    hello = Phrase("Hallo {name}", "Hello {name}").fill(name="Uwe")
    assert hello == "Hallo Uwe" and within(hello, "de") == "Hallo Uwe" and within(hello, "en") == "Hello Uwe"
    many = listed([hello, "Otto", Phrase("dein Bruder", "your brother")]) + "."
    assert many == "Hallo Uwe, Otto und dein Bruder."
    assert many.en == "Hello Uwe, Otto and your brother."
    assert joined(" ", [Phrase("Ja.", "Yes."), TASK]).en == f"Yes. {TASK}"


def test_the_core_speaks_the_language_of_its_setting() -> None:
    for language in ("en", "de"):
        store = Store(":memory:")
        VoiceServices(VoiceConfig(language=language), store, ReminderScheduler(store))
        assert store.language == language


# The tools -------------------------------------------------------------------


@pytest.mark.parametrize("language", ["de", "en"])
def test_reminders(store: Store, zoe: Person, language: str) -> None:
    store.language = language
    said = [
        call(store, zoe, "set_reminder", text=TASK, due="2027-01-14T07:30").say,
        call(store, zoe, "set_reminder", text=TASK, due="2027-01-14T07:30").say,
        call(store, zoe, "set_reminder", text=TASK, due="2027-01-12T07:30").say,
        call(store, None, "set_reminder", text=TASK, in_minutes=5).say,
    ]
    assert TASK in said[0]
    if language == "de":
        assert "morgen um 07:30" in said[0]
    else:
        assert "tomorrow at 07:30" in said[0]
        assert all(said) and [german(text) for text in said] == [[]] * len(said)


def test_a_due_reminder(zoe: Person, store: Store, morning: datetime) -> None:
    due = morning.timestamp()
    reminder = store.add_reminder(zoe.id, TASK, due)
    on_time, late = reminder_text(reminder, zoe, due), reminder_text(reminder, zoe, due + 7200)
    assert on_time == f"Zoë, ich soll dich erinnern: {TASK}."
    assert TASK in on_time.en and german(on_time.en) == []
    assert "at 08:00" in late.en and german(late.en) == []


@pytest.mark.parametrize(
    ("start", "says"),
    [
        ("2027-01-13T14:30", "today at 14:30"),
        ("2027-01-14T14:30", "tomorrow at 14:30"),
        ("2027-01-18T14:30", "Monday"),
        ("2027-03-28T02:30", "does not exist"),  # The clocks skip this hour.
        ("2027-10-31T02:30", "twice"),
        ("not a time", ""),
    ],
)
def test_appointments(store: Store, zoe: Person, start: str, says: str) -> None:
    result = call(store, zoe, "add_event", title=TASK, start=start)
    assert says in result.say and result.say and german(result.say) == []


def test_calendar_and_briefing(store: Store, zoe: Person) -> None:
    empty = [call(store, zoe, tool).say for tool in ("list_events", "daily_briefing")]
    call(store, zoe, "add_event", title=TASK, start="2027-01-13T14:30")
    call(store, zoe, "add_event", title="Lüften", start="2027-01-13")
    store.add_reminder(zoe.id, TASK, clock.now().timestamp() + 3600)
    active_routine(store, zoe, name="Küche", trigger={"type": "time", "at": "18:00"})
    full = [call(store, zoe, tool).say for tool in ("list_events", "daily_briefing")]
    denied = [call(store, None, tool).say for tool in ("list_events", "daily_briefing")]
    for text in (*empty, *full, *denied):
        assert text and german(text) == [], text
    assert full[1].startswith("Good morning, Zoë!") and TASK in full[1] and "14:30" in full[1]
    assert briefing_text(store, zoe).startswith("Guten Morgen, Zoë!")
    assert calendar_book(store).events()[0].title in (TASK, "Lüften")


def test_memory(store: Store, zoe: Person) -> None:
    assert call(store, zoe, "remember", "Remember that I like tea", text="Mag Tee", explicit=True).ok
    said = [
        call(store, zoe, "remember", "Remember that I like tea", text="Mag Tee", explicit=True).say,
        call(store, zoe, "forget", "Forget something", fact_id=99).say,
        call(store, None, "remember", "Remember that I like tea", text="Mag Tee", explicit=True).say,
        call(store, None, "forget", "Forget that", fact_id=1).say,
    ]
    assert [memory.text for memory in store.memories(zoe.id)] == ["Mag Tee"]
    assert [german(text) for text in said] == [[]] * len(said)


def test_routines_are_read_back_run_and_refused_in_english(store: Store, zoe: Person) -> None:
    lights = Lights()
    actions = [
        {"type": "say", "text": TASK},
        {"type": "remind", "text": TASK, "delay_minutes": 3},
        {"type": "tool", "tool": "lights_off", "arguments": {}, "spoken": "turn off the lights"},
    ]
    trigger = {"type": "time", "at": "06:30", "weekdays": [0, 2]}
    routine = active_routine(store, zoe, name="Küche", trigger=trigger, actions=actions)
    text = routine_text(routine, store, zoe)
    assert isinstance(text, Phrase) and text.startswith("Am Montag und Mittwoch um 06:30")
    assert text.en.startswith("On Monday and Wednesday at 06:30") and text.en.count(f"«{TASK}»") == 2
    assert german(text.en) == []

    registry = registry_with_lights(lights)

    def ask(person: Person | None, tool: str, **arguments: Any) -> str:
        return asyncio.run(registry.call(tool, arguments, conversation(store, person, "Yes"))).say

    said = [
        ask(zoe, "list_routines"),
        ask(zoe, "test_routine", routine="Küche"),
        ask(zoe, "pause_routine", routine="Küche"),
        ask(zoe, "pause_routine", routine="Nothing like it"),
        ask(zoe, "confirm_routine"),
        ask(None, "list_routines"),
    ]
    assert all(said) and [german(text) for text in said] == [[]] * len(said), said
    assert not lights.calls


def test_a_timer(store: Store, zoe: Person) -> None:
    said = [call(store, zoe, tool, minutes=5).say for tool in ("start_timer", "timer_status", "cancel_timer")]
    assert all(said) and [german(text) for text in said] == [[]] * 3


def test_every_description_a_model_reads(store: Store) -> None:
    registry = builtin_tools()

    def texts(part: Any) -> list[str]:
        if isinstance(part, dict):
            return [text for value in part.values() for text in texts(value)]
        if isinstance(part, list):
            return [text for value in part for text in texts(value)]
        return [part] if isinstance(part, str) else []

    english = " ".join(texts(registry.schemas("en")))
    # Examples of what a person may say in German stand in quotation marks.
    assert GERMAN.findall(english) == []
    for language, expected in (
        ("de", "Kurz und ohne Subjekt, z. B. 'Mag Kaffee ohne Zucker'"),
        ("en", "Short and without a subject, e.g. 'Likes coffee without sugar'"),
    ):
        tools = {item["function"]["name"]: item["function"] for item in registry.schemas(language)}
        remember = tools["remember"]
        assert "in English" not in " ".join(texts(remember))
        assert remember["parameters"]["properties"]["text"]["description"] == expected
    assert "Merkt sich" in " ".join(texts(registry.schemas("de"))) or registry.schemas() == registry.schemas(
        "de"
    )


def test_a_summary_quotes_and_translates_nothing(store: Store, zoe: Person) -> None:
    said = [{"role": "user", "content": "Ich habe heute den Schuppen mit Uwe aufgeräumt.", "confirmed": True}]
    german_text, english = summarize(said, "Zoë"), summarize(said, "Zoë", "en")
    assert german_text is not None and english is not None
    assert german_text.startswith("Zoë sagte: «") and english.startswith("Zoë said: «")
    assert english.split(":", 1)[1] == german_text.split(":", 1)[1]


# Honesty and brevity ---------------------------------------------------------

CLAIMS = """I've noted that.|I noted it.|I saved it.|I have saved that for you.|I'll remember that.
I will remember this.|I'll keep that in mind.|I'm making a note.|Noted!|Okay, saved.|Done.|All set!
You're all set.|Got it, noted.|It's saved.|That has been noted.|I'll remind you tomorrow at seven.
I'll let you know then.|Your reminder is set.|Timer started.|The alarm has been cancelled.
I set a timer for five minutes.|I've set a reminder for you.|I'll add an appointment.
I'll create a new routine for that.|The routine is active.|Your routine has been saved.|I'll tell her.
I'll let Tom know.|I'll pass it on.|I turned off the light.|I've turned the light off.
I'm switching the heating on.|I'll dim the lamp.|I just switched on the kitchen lamp.|The light is now off.
The light's off now.|The kitchen is now dark.|Music is now playing.|I've started the music.
I've forgotten it.|I've added milk to your list.|I scheduled it.|I've put it in your calendar.
I've unlocked the door.|I'm turning it off."""
HARMLESS = """Shall I set a timer?|Should I turn off the light?|I can turn on the light if you like.
Do you want me to remember that?|If I turn it off, you sit in the dark.|I remember that you like tea.
You turned off the light yourself.|You've set a reminder.|Did you set a timer?|I didn't turn off the light.
I have not saved anything.|I can't remember that.|I could set a timer.|The light is on.
Is the light off now?|Is your reminder cancelled?
Is the timer set?|Your reminder is not set yet.
Your timer hasn't started.|The routine isn't saved yet.|Is that saved?
What is done is done, as they say.|I don't set timers.
Your timer still runs for five minutes.|You have a reminder tomorrow at seven.|I'll tell you a story.
Let me tell you about cats.|I'm open to ideas.|When I turn on the light, moths come."""
PROMISES = """Will do!|Sure!|Of course!|I'm on it.|On it!|I'll do that.|Okay, will do.|Got it!
I'll take care of it.|Consider it done.|Yes, of course!|No problem!"""
NO_PROMISES = """Sure, cats can swim.|Of course it rains in April.|I'm not sure.|What will do as a present?
No problem is too big."""


def lines(text: str) -> list[str]:
    return text.replace("\n", "|").split("|")


@pytest.mark.parametrize(
    ("judge", "caught", "fine"),
    [
        (claims_action, CLAIMS, HARMLESS),
        (promises, PROMISES, NO_PROMISES),
        (
            claims_to_eat,
            "I drink coffee every morning.|I usually eat pizza.|I love to eat cake.",
            "I drink nothing.|I eat no cake, I'm a robot.|I don't drink coffee.|You drink tea.|I can't eat.",
        ),
    ],
    ids=["claims", "promises", "eating"],
)
def test_what_the_model_must_not_say_on_its_own(judge: Callable[[str], bool], caught: str, fine: str) -> None:
    assert [text for text in lines(caught) if not judge(text)] == []
    assert [text for text in lines(fine) if judge(text)] == []


@pytest.mark.parametrize(
    "closing",
    [
        "How can I help you today?",
        "Is there anything else I can do for you?",
        "Let me know if you need anything.",
    ],
)
def test_a_closing_pleasantry_is_not_said(closing: str) -> None:
    answer = "It rains all day, Mr. Miller. Take an umbrella with you."
    assert shorten(f"{answer} {closing}") == answer
    asked = "How can I help you find the keys you lost?"
    assert shorten(f"{answer} {asked}") == f"{answer} {asked}"


# Relative times --------------------------------------------------------------


@pytest.mark.parametrize(
    ("days", "hour", "says"),
    [
        (0, 21, "today at 21:00"),
        (1, 7, "tomorrow at 07:00"),
        (-1, 7, "Tuesday, 12 January at 07:00"),
        (3, 7, "Saturday"),
    ],
)
def test_a_day_is_named_as_people_do(morning: datetime, days: int, hour: int, says: str) -> None:
    moment = morning.replace(hour=hour) + timedelta(days=days)
    spoken = clock.spoken_datetime(moment, morning)
    assert says in within(spoken, "en") and german(within(spoken, "en")) == []


def test_no_instruction_asks_to_translate_what_someone_dictates() -> None:
    """ "Remind me tomorrow to 'Milch für Zoë kaufen'" keeps the words as they were said."""
    assert "in English" not in DECISION_PROMPT.en
    for prompt in (DECISION_PROMPT, CONSENT_PROMPT, SYSTEM_PROMPT):
        # Paragraph by paragraph the same rules, so none is in one language alone.
        paragraphs = [[bool(line) for line in text.split("\n")] for text in (str(prompt), prompt.en)]
        assert paragraphs[0] == paragraphs[1]
