"""Before Pebbo forgets a fact it is not certain about, it names it and asks (decision 167).

The question is the one ``pebbo.routines.talk`` keeps for routines as well: it belongs to one person, one
conversation and one entry as it was named. The tests write through the phone API and speak through the
real voice context, action agent, second look and gate. The model is a scripted stand-in on 127.0.0.1.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from fake_ollama import Call, words
from number_reuse import give_numbers_again
from test_routine_chat import TEACH, Home, Phone, home, light, mia, sara, store
from test_routine_voice import Scene, VoiceRoom, play
from test_turn_speakers import GUEST

from pebbo import clock
from pebbo.calendars.storage import calendar_book
from pebbo.chat import ONLY_THE_ROUTINE
from pebbo.routines.talk import ANSWER_NOT_CHECKED, NOT_CLEAR, READ_AGAIN, UNSURE
from pebbo.routines.tools import NOTHING_OPEN, SAVE_QUESTION
from pebbo.store import QUOTED_SUMMARY, Person, Store
from pebbo.tools.memory import FACT_CHANGED, NOTHING_FORGOTTEN
from pebbo.tools.registry import NOT_WANTED
from pebbo.voice.assistant import NOT_FORGOTTEN_ANY_MORE

__all__ = ["home", "mia", "play", "sara", "store"]  # Fixtures.

BOTH, CAT, TEA = "Hat einen Hund und eine Katze", "Hat eine Katze", "Trinkt Tee"
THE_DOG = "Vergiss das mit dem Hund"
YES = "Ja, vergiss den Eintrag"
ASK = f"Soll ich «{BOTH}» vergessen?"
GONE = f"Okay, vergessen: {BOTH}."
KEPT = "Okay, das bleibt."


def forget(what: str = BOTH) -> Call:
    return ("forget", {"what": what})


def know(store: Store, person: Person, *facts: str) -> None:
    for fact in facts or (TEA, BOTH):
        store.add_memory(person.id, "fact", fact)


def known(store: Store, person: Person) -> set[str]:
    return {memory.text for memory in store.facts(person.id)}


@pytest.fixture
def phone(home: Home, sara: Person) -> Phone:
    """Sara's phone, after Pebbo asked whether to forget the entry about the dog and the cat."""
    know(home.store, sara)
    phone = home.phone(sara)
    assert phone.says(THE_DOG, forget()) == ASK
    assert known(home.store, sara) == {TEA, BOTH}
    return phone


@pytest.mark.parametrize(
    "answer", ["Ja", "Ja, vergiss das", "Ja, vergiss den Hund", "Ja, bitte löschen", "Yes, delete it", YES]
)
@pytest.mark.parametrize("what", [BOTH, "das", "Hund und Katze"])
def test_a_yes_forgets_exactly_the_entry_that_was_named(
    home: Home, sara: Person, phone: Phone, answer: str, what: str
) -> None:
    assert phone.says(answer, forget(what)) == f"Schauen wir mal. {GONE}"
    assert known(home.store, sara) == {TEA}
    # Another yes answers nothing any more.
    assert "vergessen:" not in phone.says("Ja", forget(TEA))
    assert known(home.store, sara) == {TEA}


def test_the_quotes_are_withdrawn_with_the_request(home: Home, sara: Person) -> None:
    know(home.store, sara)
    home.store.add_memory(sara.id, "summary", "Sara sagte: «Mein Hund»", source=QUOTED_SUMMARY)
    home.phone(sara).says(THE_DOG, forget())
    assert not home.store.memories(sara.id, kind="summary", source=QUOTED_SUMMARY)


def test_a_no_keeps_it_and_closes_the_question(home: Home, sara: Person, phone: Phone) -> None:
    assert KEPT in phone.says("Nein, lieber nicht", forget(), consent="ablehnung")
    assert NOTHING_FORGOTTEN in phone.says("Ja", forget())
    assert known(home.store, sara) == {TEA, BOTH}


@pytest.mark.parametrize(
    ("consent", "why"),
    [
        ("anderes", NOT_CLEAR),
        ("aenderung", NOT_CLEAR),
        (RuntimeError("synthetic failure"), ANSWER_NOT_CHECKED),
        (words("no JSON"), ANSWER_NOT_CHECKED),
    ],
)
def test_without_a_clear_yes_pebbo_asks_again(
    home: Home, sara: Person, phone: Phone, consent: Any, why: str
) -> None:
    assert phone.says("Ja, also", forget(), consent=consent) == f"{why} {ASK}"
    assert known(home.store, sara) == {TEA, BOTH}
    assert GONE in phone.says("Ja", forget())


@pytest.mark.parametrize(
    "answer",
    [
        "Keep it",
        "Yes, keep it",
        "Ja, behalte es",
        "I disagree",
        "Ich lehne ab",
        "I'm unsure",
        "Ich bin unsicher",
        "Interesting",
        "Interessant",
        "Behalte es",
        "Maybe",
        "Vielleicht",
        "Are you sure?",
        "Bist du sicher?",
        "Yes, but keep it",
        "Ja, aber behalte es",
        "I don't want it anymore",
        "Ich will das nicht mehr",
    ],
)
def test_a_mistaken_yes_never_forgets_a_fact(home: Home, sara: Person, phone: Phone, answer: str) -> None:
    assert phone.says(answer, forget(), consent="zustimmung") == f"{NOT_CLEAR} {ASK}"
    assert known(home.store, sara) == {TEA, BOTH}
    assert GONE in phone.says("Ja, vergiss das", forget())


def test_a_question_about_it_is_no_yes(home: Home, sara: Person, phone: Phone) -> None:
    said = phone.says("Warum denn?", forget(), consent="frage")
    assert "vergessen:" not in said and known(home.store, sara) == {TEA, BOTH}


@pytest.mark.parametrize("text", ["Vergiss es", "Vergiss das", "Forget it"])
def test_never_mind_is_no_yes(home: Home, sara: Person, phone: Phone, text: str) -> None:
    # Whatever the second look makes of it.
    assert phone.says(text, forget()) == f"{NOT_CLEAR} {ASK}"
    assert phone.says(text, forget("das")) == f"{NOT_CLEAR} {ASK}"
    assert known(home.store, sara) == {TEA, BOTH}


def test_a_yes_after_other_talk_asks_again(home: Home, sara: Person, phone: Phone) -> None:
    said = phone.says("Magst du Regen?", answer=words("[happy] Sehr! Soll ich dir ein Regenlied summen?"))
    assert said.endswith(f"Den Eintrag «{BOTH}» habe ich nicht vergessen.")
    assert phone.says("Ja", forget()) == f"{READ_AGAIN} {ASK}"
    assert known(home.store, sara) == {TEA, BOTH}
    assert GONE in phone.says("Ja", forget())


@pytest.mark.parametrize("what", [CAT, "Katze"])
@pytest.mark.parametrize("consent", ["ablehnung", "aenderung", "zustimmung"])
def test_naming_another_entry_is_a_new_request(home: Home, sara: Person, what: str, consent: str) -> None:
    dog = "Hat einen Hund namens Rex"
    know(home.store, sara, CAT, dog)
    phone = home.phone(sara)
    assert phone.says(THE_DOG, forget(dog)) == f"Soll ich «{dog}» vergessen?"
    said = phone.says("Nein, das mit der Katze", forget(what), consent=consent)
    assert said == f"Soll ich «{CAT}» vergessen?" and known(home.store, sara) == {CAT, dog}
    phone.says("Ja", forget(CAT))
    assert known(home.store, sara) == {dog}


def test_another_entry_that_is_named_wins_over_the_agent_and_the_second_look(
    home: Home, sara: Person
) -> None:
    dog = "Hat einen Hund"
    know(home.store, sara, CAT, dog)
    phone = home.phone(sara)
    assert phone.says(THE_DOG, forget(dog)) == f"Soll ich «{dog}» vergessen?"
    # Both are wrong: the agent names the entry it was asked about, and the second look sees a yes.
    assert phone.says("Nein, das mit der Katze", forget(dog)) == f"Soll ich «{CAT}» vergessen?"
    assert known(home.store, sara) == {CAT, dog}
    phone.says("Ja", forget(CAT))
    assert known(home.store, sara) == {dog}


def test_a_whole_new_request_does_not_count_as_a_yes(home: Home, sara: Person, phone: Phone) -> None:
    # The agent still names the entry it was asked about, and the second look agrees to anything.
    assert phone.says("Vergiss das mit dem Tee", forget()) == f"Soll ich «{TEA}» vergessen?"
    assert known(home.store, sara) == {TEA, BOTH}
    assert f"Okay, vergessen: {TEA}." in phone.says("Vergiss, dass ich Tee trinke", forget())
    assert known(home.store, sara) == {BOTH}


def test_a_yes_for_which_the_agent_names_another_entry_forgets_neither(
    home: Home, sara: Person, phone: Phone
) -> None:
    assert phone.says("Ja", forget(TEA)) == f"{NOT_CLEAR} {ASK}"
    assert known(home.store, sara) == {TEA, BOTH}


def test_a_yes_counts_only_where_and_from_whom_pebbo_asked(
    home: Home, sara: Person, mia: Person, phone: Phone
) -> None:
    know(home.store, mia)
    for other in (home.phone(sara), home.phone(mia)):
        for what in (BOTH, "das"):
            assert "vergessen:" not in other.says("Ja", forget(what))
    assert known(home.store, sara) == known(home.store, mia) == {TEA, BOTH}
    assert GONE in phone.says("Ja", forget())
    assert known(home.store, mia) == {TEA, BOTH}


def test_a_yes_that_comes_too_late_forgets_nothing(
    home: Home, sara: Person, phone: Phone, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pebbo.routines.talk.OPEN_SECONDS", -1)
    assert NOTHING_FORGOTTEN in phone.says("Ja", forget())
    assert known(home.store, sara) == {TEA, BOTH}


def _edited(store: Store, person: Person) -> None:
    entry = next(m for m in store.facts(person.id) if m.text == BOTH)
    store.update_memory(entry.id, "Hat zwei Hunde")


def _another_one(store: Store, person: Person) -> None:
    entry = next(m for m in store.facts(person.id) if m.text == BOTH)
    assert store.forget_memory(entry, epoch=person.voice_epoch)
    give_numbers_again(store, "memories", entry.id)
    assert store.add_memory(person.id, "fact", BOTH).id == entry.id


@pytest.mark.parametrize("change", [_edited, _another_one])
def test_an_entry_that_changed_since_the_question_stays(
    home: Home, sara: Person, phone: Phone, change: Callable[[Store, Person], None]
) -> None:
    change(home.store, sara)
    before = known(home.store, sara)
    assert FACT_CHANGED in phone.says("Ja", forget())
    assert known(home.store, sara) == before
    assert NOTHING_FORGOTTEN in phone.says("Ja", forget())


def test_a_new_pairing_answers_nothing(home: Home, sara: Person, phone: Phone) -> None:
    home.store.remove_phone(phone.id)
    give_numbers_again(home.store)
    new = home.phone(sara)
    assert new.id == phone.id and "vergessen:" not in new.says("Ja", forget())
    assert known(home.store, sara) == {TEA, BOTH}


def test_only_the_newest_question_is_put_and_open(home: Home, sara: Person) -> None:
    know(home.store, sara)
    phone = home.phone(sara)
    said = phone.says("Vergiss das mit dem Tee und das mit dem Hund", forget(TEA), forget())
    assert said.count("Soll ich") == 1
    asked = TEA if TEA in said else BOTH
    phone.says("Ja", forget(asked))
    assert known(home.store, sara) == {TEA, BOTH} - {asked}


def test_a_question_about_a_routine_and_one_about_a_fact_do_not_mix(
    home: Home, sara: Person, phone: Phone
) -> None:
    # The yes to forget is none to a routine, whichever tool the agent picks.
    assert phone.says("Ja", ("confirm_routine", {})).startswith(NOTHING_OPEN)
    assert phone.says("Nein", ("discard_routine", {})).startswith("Welche Routine soll ich löschen?")
    assert known(home.store, sara) == {TEA, BOTH}
    # The newer question takes the place of the older one, and the other way round.
    assert phone.says("Mach morgens Licht", TEACH, routine=light()).endswith(SAVE_QUESTION)
    assert "vergessen:" not in phone.says("Ja", forget())
    assert phone.says("Ja", ("confirm_routine", {})).endswith(SAVE_QUESTION)
    assert "gilt ab jetzt" in phone.says("Ja", ("confirm_routine", {}))
    assert phone.says(THE_DOG, forget()) == ASK
    assert home.statuses() == ["active"] and known(home.store, sara) == {TEA, BOTH}


@pytest.mark.parametrize("calls", [("cancel",), ("forget",), ("cancel", "forget"), ("forget", "cancel")])
@pytest.mark.parametrize("text", ["Sag die Erinnerung an Tee ab", "Lösch die Erinnerung an Tee"])
def test_cancelling_a_reminder_is_no_yes_to_forget(
    home: Home, sara: Person, text: str, calls: tuple[str, ...]
) -> None:
    """Whatever the agent and the second look make of it."""
    know(home.store, sara)
    home.store.add_reminder(sara.id, "Tee", time.time() + 3600)
    phone = home.phone(sara)
    assert phone.says("Vergiss das mit dem Tee", forget(TEA)) == f"Soll ich «{TEA}» vergessen?"
    picked = {"cancel": ("cancel_reminder", {"what": "Tee"}), "forget": forget(TEA)}
    said = phone.says(text, *(picked[call] for call in calls))
    assert known(home.store, sara) == {TEA, BOTH} and "vergessen:" not in said
    assert (home.store.reminders() == []) is ("cancel" in calls)
    assert ("Erinnerung gelöscht: Tee" in said) is ("cancel" in calls)


@pytest.mark.parametrize("calls", [("cancel",), ("cancel", "forget"), ("forget", "cancel")])
@pytest.mark.parametrize("tool", ["cancel_reminder", "delete_event"])
@pytest.mark.parametrize("text", ["Ja", YES])
def test_a_yes_to_forget_cancels_nothing(
    home: Home, sara: Person, text: str, tool: str, calls: tuple[str, ...]
) -> None:
    know(home.store, sara)
    reminder = home.store.add_reminder(sara.id, "Tee", time.time() + 3600)
    book = calendar_book(home.store)
    event = book.add_event(sara.id, "Tee", clock.now() + timedelta(days=1))
    phone = home.phone(sara)
    phone.says("Vergiss das mit dem Tee", forget(TEA))
    picked = {"cancel": (tool, {"what": "Tee"}), "forget": forget(TEA)}
    said = phone.says(text, *(picked[call] for call in calls))
    assert home.store.reminders() == [reminder] and book.events() == [event]
    assert "gelöscht:" not in said and (NOT_WANTED in said) is ("forget" not in calls)
    assert (TEA in known(home.store, sara)) is ("forget" not in calls)


CANCEL_REMINDER: Call = ("cancel_reminder", {"what": "Tee"})
CANCEL_APPOINTMENT: Call = ("delete_event", {"what": "Zahnarzt"})
SHORT_CANCELLATIONS = [
    ("Ja, und lösch den Zahnarzttermin", CANCEL_APPOINTMENT),
    ("Okay, sag den Zahnarzttermin ab", CANCEL_APPOINTMENT),
    ("Ja, und sag die Erinnerung an Tee ab", CANCEL_REMINDER),
    ("Okay, sag die Erinnerung ab", CANCEL_REMINDER),
    ("Ja, storniere den Termin", CANCEL_APPOINTMENT),
    ("Yes, cancel the reminder", CANCEL_REMINDER),
]
# None of these asks to cancel an entry, so with a question open each is at most a yes to it.
MERE_YES = ["Ja", "Okay, mach das", "Ja, die Erinnerung passt", "Okay, aber nicht den Termin absagen"]


def _entries(store: Store, person: Person) -> Callable[[], set[str]]:
    """Give the person something to cancel. Returns what is left of it."""
    store.add_reminder(person.id, "Tee", time.time() + 3600)
    book = calendar_book(store)
    book.add_event(person.id, "Zahnarzt", clock.now() + timedelta(days=1))
    return lambda: {r.text for r in store.reminders()} | {event.title for event in book.events()}


@pytest.mark.parametrize("question", ["forget", "routine"])
@pytest.mark.parametrize(("text", "call"), SHORT_CANCELLATIONS)
def test_a_short_cancellation_counts_while_a_question_is_open(
    home: Home, sara: Person, phone: Phone, text: str, call: Call, question: str
) -> None:
    left = _entries(home.store, sara)
    if question == "routine":
        assert phone.says("Mach morgens Licht", TEACH, routine=light()).endswith(SAVE_QUESTION)
    said = phone.says(text, call)
    gone = "Tee" if call is CANCEL_REMINDER else "Zahnarzt"
    assert left() == {"Tee", "Zahnarzt"} - {gone} and f"gelöscht: {gone}, " in said
    assert known(home.store, sara) == {TEA, BOTH} and "active" not in home.statuses()


@pytest.mark.parametrize("question", ["forget", "routine"])
def test_a_short_spoken_cancellation_counts_while_a_question_is_open(
    play: Callable[[Scene], None], question: str
) -> None:
    async def scene(room: VoiceRoom) -> None:
        for text, call in SHORT_CANCELLATIONS:
            left = _entries(room.store, room.sara)
            await (_asked(room) if question == "forget" else room.teach())
            said = await room.says(room.sara.id, text, call)
            gone = "Tee" if call is CANCEL_REMINDER else "Zahnarzt"
            assert left() == {"Tee", "Zahnarzt"} - {gone} and f"gelöscht: {gone}, " in said, text
            assert "active" not in room.statuses()
            for memory in room.store.facts(room.sara.id):
                room.store.delete_memory(memory.id)
            for reminder in room.store.reminders():
                room.store.cancel_reminder(reminder.id)
            for event in calendar_book(room.store).events():
                calendar_book(room.store).delete_event(event.id)

    play(scene)


@pytest.mark.parametrize("call", [CANCEL_REMINDER, CANCEL_APPOINTMENT])
@pytest.mark.parametrize("text", MERE_YES)
def test_a_yes_to_a_routine_cancels_nothing(
    home: Home, sara: Person, phone: Phone, text: str, call: Call
) -> None:
    left = _entries(home.store, sara)
    assert phone.says("Mach morgens Licht", TEACH, routine=light()).endswith(SAVE_QUESTION)
    assert NOT_WANTED in phone.says(text, call)
    assert left() == {"Tee", "Zahnarzt"} and home.statuses() == ["draft"]


def test_a_spoken_yes_to_a_routine_cancels_nothing(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        left = _entries(room.store, room.sara)
        for text in MERE_YES:
            for call in (CANCEL_REMINDER, CANCEL_APPOINTMENT):
                await room.teach()
                assert await room.says(room.sara.id, text, call) == NOT_WANTED, text
                assert left() == {"Tee", "Zahnarzt"}
                await room.says(room.sara.id, "Nein danke", ("discard_routine", {}))

    play(scene)


# Each of these asks for something else, also without the word reminder or appointment.
NO_YES_TO_FORGET = [
    *(text for text, _call in SHORT_CANCELLATIONS),
    "Ja, lösch die Erinnerung",
    "Okay, sag den Zahnarzt ab",
    "Okay, cancel the dentist",
    "Ja, mach das Licht aus",
]


@pytest.mark.parametrize("text", NO_YES_TO_FORGET)
def test_a_short_cancellation_forgets_nothing(home: Home, sara: Person, phone: Phone, text: str) -> None:
    """Even if the agent and the second look take it for the yes."""
    assert phone.says(text, forget()) == f"{NOT_CLEAR} {ASK}"
    assert known(home.store, sara) == {TEA, BOTH}
    assert GONE in phone.says("Ja", forget())


def test_a_short_spoken_cancellation_forgets_nothing(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        await _asked(room)
        for text in NO_YES_TO_FORGET:
            assert await room.says(room.sara.id, text, forget()) == f"{NOT_CLEAR} {ASK}", text
        assert known(room.store, room.sara) == {TEA, BOTH}
        assert await room.says(room.sara.id, YES, forget()) == GONE

    play(scene)


@pytest.mark.parametrize("text", ["Ja, vergiss den Termin", "Yes, forget the appointment"])
def test_forgetting_an_appointment_is_no_yes(home: Home, sara: Person, phone: Phone, text: str) -> None:
    """It names something else to forget, so it is a new request and not the answer."""
    assert NOTHING_FORGOTTEN in phone.says(text, forget())
    assert known(home.store, sara) == {TEA, BOTH}


def test_a_cancellation_dropped_next_to_a_yes_is_noted(home: Home, sara: Person, phone: Phone) -> None:
    left = _entries(home.store, sara)
    said = phone.says("Ja", forget(), CANCEL_REMINDER)
    assert GONE in said and said.endswith(ONLY_THE_ROUTINE)
    assert left() == {"Tee", "Zahnarzt"} and known(home.store, sara) == {TEA}


def test_the_agent_hears_what_pebbo_asked(home: Home, sara: Person, mia: Person, phone: Phone) -> None:
    phone.says("Ja, also", forget(), consent="anderes")
    asked = str(home.ollama.asked("decide")[-1]["messages"][-1]["content"])
    assert f"ob es den Eintrag «{BOTH}» vergessen soll" in asked and "forget mit genau diesem Text" in asked
    look = str(home.ollama.asked("consent")[-1]["messages"][-1]["content"])
    assert look.endswith(f"Pebbo will jetzt: den Eintrag «{BOTH}» für immer vergessen")
    home.phone(mia).says("Hallo")
    assert "vergessen soll" not in str(home.ollama.asked("decide")[-1]["messages"][-1]["content"])


async def _asked(room: VoiceRoom) -> None:
    know(room.store, room.sara)
    assert (await room.says(room.sara.id, THE_DOG, forget())).endswith(ASK)


def test_a_spoken_yes_forgets_it(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        await _asked(room)
        assert await room.says(room.sara.id, YES, forget()) == GONE
        assert known(room.store, room.sara) == {TEA}

    play(scene)


def test_a_spoken_no_keeps_it(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        await _asked(room)
        assert await room.says(room.sara.id, "Nein, lass das", forget(), consent="ablehnung") == KEPT
        assert known(room.store, room.sara) == {TEA, BOTH}

    play(scene)


def test_a_spoken_never_mind_is_no_yes(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        await _asked(room)
        for text in ("Vergiss es", "Vergiss das", "Forget it"):
            assert await room.says(room.sara.id, text, forget()) == f"{NOT_CLEAR} {ASK}", text
        assert known(room.store, room.sara) == {TEA, BOTH}
        assert await room.says(room.sara.id, YES, forget()) == GONE

    play(scene)


def test_another_entry_that_is_spoken_wins_over_the_agent_and_the_second_look(
    play: Callable[[Scene], None],
) -> None:
    dog = "Hat einen Hund"

    async def scene(room: VoiceRoom) -> None:
        know(room.store, room.sara, CAT, dog)
        assert (await room.says(room.sara.id, THE_DOG, forget(dog))).endswith(f"«{dog}» vergessen?")
        said = await room.says(room.sara.id, "Nein, das mit der Katze", forget(dog))
        assert said == f"Soll ich «{CAT}» vergessen?" and known(room.store, room.sara) == {CAT, dog}
        assert await room.says(room.sara.id, YES, forget(CAT)) == f"Okay, vergessen: {CAT}."
        assert known(room.store, room.sara) == {dog}

    play(scene)


def test_a_yes_in_an_unsure_voice_does_not_count(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        await _asked(room)
        room.voices.unclear.add(room.sara.id)
        said = await room.says(room.sara.id, "Ja", forget("zuletzt"))
        room.voices.unclear.clear()
        assert said == f"{UNSURE} Sag bitte im ganzen Satz: {YES}."
        assert known(room.store, room.sara) == {TEA, BOTH}
        # A whole sentence is enough then.
        assert await room.says(room.sara.id, YES, forget()) == GONE

    play(scene)


@pytest.mark.parametrize("who", ["guest", "someone else"])
def test_a_yes_from_someone_else_forgets_nothing(play: Callable[[Scene], None], who: str) -> None:
    async def scene(room: VoiceRoom) -> None:
        await _asked(room)
        know(room.store, room.alex)
        said = await room.says(GUEST if who == "guest" else room.alex.id, YES, forget())
        assert "vergessen:" not in said
        assert known(room.store, room.sara) == known(room.store, room.alex) == {TEA, BOTH}
        # And Sara's own yes answers nothing after that.
        assert "vergessen:" not in await room.says(room.sara.id, "Ja, bitte", forget())
        assert known(room.store, room.sara) == {TEA, BOTH}

    play(scene)


def test_a_question_that_was_cut_off_cannot_be_answered(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        know(room.store, room.sara)
        await room.hear(room.sara.id, THE_DOG, forget())
        await room.reply(to_the_end=False)
        assert await room.says(room.sara.id, "Ja, bitte", forget()) == f"{READ_AGAIN} {ASK}"
        assert known(room.store, room.sara) == {TEA, BOTH}
        assert await room.says(room.sara.id, "Ja, bitte", forget()) == GONE

    play(scene)


@pytest.mark.parametrize("how", ["speaks again", "ends", "voice deleted"])
def test_what_happens_during_the_second_look_counts(play: Callable[[Scene], None], how: str) -> None:
    async def scene(room: VoiceRoom) -> None:
        await _asked(room)

        async def meanwhile() -> None:
            if how == "speaks again":
                await room.interrupt()
            elif how == "ends":
                room.state.reset()
            else:
                room.store.reset_voice(room.sara.id)

        done = room.meanwhile["consent"] = threading.Event()
        await room.hear(room.sara.id, YES, forget())
        await room.while_thinking("consent", meanwhile)
        done.set()
        assert GONE not in await room.reply()
        assert known(room.store, room.sara) == {TEA, BOTH}

    play(scene)


@pytest.mark.parametrize("how", ["the conversation ends", "the voice is deleted"])
def test_the_question_ends_with_what_it_belongs_to(play: Callable[[Scene], None], how: str) -> None:
    async def scene(room: VoiceRoom) -> None:
        await _asked(room)
        if how == "the conversation ends":
            room.state.reset()
        else:
            room.store.reset_voice(room.sara.id)
            room.state.drop_ended()
        assert room.state.routines.question is None
        assert GONE not in await room.says(room.sara.id, YES, forget())
        assert known(room.store, room.sara) == {TEA, BOTH}

    play(scene)


def test_a_goodbye_gets_no_question_nobody_can_answer(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        know(room.store, room.sara)
        room.personal._agent._leaving = lambda: True
        said = await room.says(room.sara.id, f"{THE_DOG}, tschüss", forget())
        assert said == NOT_FORGOTTEN_ANY_MORE and known(room.store, room.sara) == {TEA, BOTH}

    play(scene)


def test_the_unsure_voice_never_hears_what_the_question_is_about(play: Callable[[Scene], None]) -> None:
    async def scene(room: VoiceRoom) -> None:
        await _asked(room)
        talk = room.state.routines
        assert "forget" in talk.unsure_block() and BOTH not in talk.unsure_block()
        assert talk.question is not None
        talk.question = replace(talk.question, direct=False)
        assert talk.unsure_block() == ""

    play(scene)
