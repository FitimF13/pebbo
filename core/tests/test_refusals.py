"""A no is read by rule, in both languages, whatever the models make of it."""

from __future__ import annotations

from typing import Literal

import pytest

from pebbo.voice.refusals import (
    accepts_reminder,
    asks_to_cancel_timer,
    asks_to_discard,
    confirms,
    declines,
    declines_outright,
    holds_back,
)

OUTRIGHT = [
    "I don't think so", "I do not think so", "Ich glaube nicht", "That's not needed", "It isn't necessary",
    "Nein", "Nein, danke.", "Nee, lass mal", "Nö, brauch ich nicht", "Nein, das ist nicht nötig",
    "Auf keinen Fall!", "Lieber nicht", "Bitte nicht", "Kein Bedarf, danke", "Muss nicht sein",
    "Nein, das will ich nicht", "Mach das bitte nicht", "Nein, ich denke selbst daran", "Erinner mich nicht",
    "Merk dir das nicht", "Nein, mach das Licht nicht an", "Ich möchte keine Erinnerung", "Nein danke, Pebbo",
    "No", "No, thanks", "Nope, I'm good", "No thank you, Pebbo", "Please don't", "No, don't", "Never mind",
    "Rather not", "I'd rather not", "No need", "That won't be necessary", "I don't want that",
    "Don’t turn it on", "Absolutely no way", "Of course not", "No, I'll remember it myself",
    "Don't remember that", "I don't want a reminder", "I don't need it",
]  # fmt: skip
PUT_OFF = [
    "Maybe", "Vielleicht", "Perhaps", "Ja, vielleicht", "Maybe, thanks",
    "I am not sure", "Bin mir nicht sicher", "Are you sure?", "Bist du sicher?",
    "Yeah no", "Sure, but not now", "Ja, nein", "Ja, aber nicht jetzt", "Noch nicht", "Jetzt nicht",
    "Heute nicht, danke", "Vielleicht später", "Not yet", "Not today", "Maybe later", "Okay, but later",
    "Yes, but please don't", "Klar, aber lieber nicht", "Some other time",
]  # fmt: skip
WANTS_SOMETHING = [
    "That's needed", "That's necessary", "Das ist nötig", "Das ist notwendig", "Maybe remind me at noon",
    "Ja", "Ja, gern", "Yes, please", "Sure", "Warum nicht?", "Why not?", "Kein Problem", "No problem",
    "Nein, mach das Licht an", "No, turn on the light", "No, at seven", "Nein, erst um acht",
    "Don't let me forget the plants", "Don't forget to remind me", "Vergiss nicht, mich zu erinnern",
    "Nicht so hell bitte", "Mach es nicht so hell", "Don't make it too bright", "Lass das Licht an",
    "Nicht heute, morgen um acht", "Mach nicht das Licht an, sondern den Fernseher", "Remind me later",
    "I don't like milk, remember that", "Ich mag keine Milch", "I don't like dogs", "I don't need milk",
    "Ich brauche keine Milch", "Erinnere mich später", "Danke", "",
    "Stell den Wecker nicht auf sieben, sondern auf acht", "Never let me sleep past eight",
    "Don't turn off the light until ten", "Ich brauche die Erinnerung nicht mehr", "Cancel that",
]  # fmt: skip


@pytest.mark.parametrize("text", [*OUTRIGHT, *PUT_OFF])
def test_a_sentence_that_only_says_no(text: str) -> None:
    assert declines(text) and declines(text.upper().replace("SS", "ss"))
    assert declines_outright(text) == (text in OUTRIGHT)


@pytest.mark.parametrize("text", WANTS_SOMETHING)
def test_a_sentence_that_asks_for_something_or_agrees(text: str) -> None:
    assert not declines(text) and not declines_outright(text)


@pytest.mark.parametrize("text", ["Don't remember that", "Merk dir das nicht", "Forget it", "Vergiss es"])
def test_what_asks_to_forget_is_no_refusal_of_that(text: str) -> None:
    assert declines(text) and not declines(text, to_forget=True)
    assert declines("Nein, danke", to_forget=True) and declines("Yeah no", to_forget=True)


@pytest.mark.parametrize(
    "text",
    [
        *OUTRIGHT, *PUT_OFF, "Ja, aber nur montags", "Yes, but at seven", "Ja, ausser am Sonntag",
        "Yes, unless it rains", "Ja, wenn niemand da ist", "Yes, except on Sundays", "Ja, warte",
        "Yes, only on Mondays", "Yes, I think, but wait", "Maybe", "Ja, vielleicht", "I can't say yes",
    ],
)  # fmt: skip
def test_a_yes_with_any_doubt_is_none(text: str) -> None:
    assert holds_back(text)


@pytest.mark.parametrize(
    "text",
    [
        "Ja", "Ja, genau so", "Ja, gib sie frei", "Ja, kein Problem", "Ja, warum nicht", "Klar, aber gern",
        "Ja, lösch sie, ich brauche sie nicht mehr", "Ja, keine Einwände", "Passt", "Yes", "Yes, please",
        "Yeah, save it", "Sure, why not", "Yes, no problem", "Yes, I don't need it any more", "But of course",
        "Sounds good, go ahead", "Yes, no objections",
    ],
)  # fmt: skip
def test_a_yes_stays_a_yes(text: str) -> None:
    assert not holds_back(text)


@pytest.mark.parametrize(
    "text",
    [
        "In Ordnung", "Richtig", "Alles klar", "Das passt", "So ist es gut", "Mach",
        "Du darfst sie speichern", "Looks good", "That's right", "Correct", "Fine",
        "That works", "Go for it", "Great, save it", "Sicher", "Sure",
    ],
)  # fmt: skip
def test_clear_answers_to_a_save_question(text: str) -> None:
    assert confirms(text, "save")


@pytest.mark.parametrize("text", ["Vergiss es", "Forget it"])
def test_the_words_can_ask_to_forget_but_not_to_save(text: str) -> None:
    assert confirms(text, "forget") and not confirms(text, "save")


@pytest.mark.parametrize(
    "text", ["Richtig?", "Fine, but later", "In Ordnung, aber nicht jetzt", "Das wäre super, aber nein"]
)
def test_agreement_with_a_doubt_approves_nothing(text: str) -> None:
    assert not confirms(text, "save") and not confirms(text, "remind")


@pytest.mark.parametrize("text", ["Mach alle Timer aus", "Turn off all timers"])
def test_a_direct_request_can_stop_all_timers(text: str) -> None:
    assert asks_to_cancel_timer(text, choosing=False, everything=True)


@pytest.mark.parametrize(
    "text",
    [
        "Nein",
        "Maybe",
        "Den ersten?",
        "The first one?",
        "Cancel the reminder",
        "Brich die Routine ab",
        "Erzähl mir einen Witz",
        "Tell me a joke",
        "The dog",
        "Den Hund",
    ],
)
def test_an_open_timer_question_does_not_make_everything_a_choice(text: str) -> None:
    assert not asks_to_cancel_timer(text, choosing=True, everything=False)


ROUTINE = "Morgenlicht Jeden Tag um 07:00 schalte ich das Licht in der Küche ein."


@pytest.mark.parametrize(
    "text",
    [
        "Ja, genau so um sieben Uhr", "Ja, um 7", "Ja, schalte das Licht ein", "Ja, das klingt gut",
        "Ja, das will ich", "Yes, I'm sure", "Ja, so machen wir das", "Ja, gib sie frei", "Ja, danke",
        "Klar, aber gern", "Yes, thank you", "Ja, warum nicht", "Auf jeden Fall", "Yes, that's what I want",
        "Ja, mach's", "Ja, mach’s so", "Ja machs",
        "Of course", "Na klar", "Selbstverständlich", "Yes, that sounds good to me", "Ja, gefällt mir",
    ],
)  # fmt: skip
def test_a_yes_may_repeat_what_was_asked(text: str) -> None:
    assert confirms(text, "save", ROUTINE)


@pytest.mark.parametrize("action", ["save", "delete", "forget"])
@pytest.mark.parametrize(
    "text",
    [
        "Okay, I want to keep it", "Ja, behalte sie", "Right now I want a joke", "Erzähl mir einen Witz",
        "Delete the timer", "Ja, sobald ich zu Hause bin", "Yes, once I'm home", "Ja, bis ich zurück bin",
        "Yes, as long as I'm home", "Ja, um acht", "Okay, mach das Licht aus", "Yes, play music",
        "Okay, wie spät ist es", "Sure, forget the idea", "Okay, I decline", "Now", "I want",
        "Okay, what is it", "Okay, was ist das", "Okay, ist das richtig", "Okay, is that right",
        "Okay, wie ist das", "Yes, can I", "Ja, und", "Okay, and then", "Okay, und das Licht",
        "Okay, will that delete it", "Okay, does that work",
        "Ja, um ein Uhr", "Yes, one pm",
        "Keine Sorge", "Not bad", "Mach das Licht jetzt ein",
        "Okay, mach das Licht jetzt ein",
    ],
)  # fmt: skip
def test_a_yes_with_anything_else_beside_it_confirms_nothing(
    text: str, action: Literal["save", "delete", "forget"]
) -> None:
    assert not confirms(text, action, ROUTINE)


@pytest.mark.parametrize(
    ("asked", "answer", "expected"),
    [
        # A word such as "was" elsewhere in the reply makes no question about a detail.
        ("That was a long day. Shall I remind you at seven?", "Tell me a joke", False),
        ("Shall I remind you what you should bring?", "Tell me a joke", False),
        ("Soll ich dich erinnern, was du mitbringst?", "Erzähl mir einen Witz", False),
        ("Shall I remind you?", "Right now I want a joke", False),
        ("Shall I remind you?", "Can you tell me a joke?", False),
        ("Soll ich dich erinnern?", "Morgen ist Montag", False),
        ("Shall I remind you tomorrow?", "Could you remind me at noon instead?", True),
        ("Soll ich dich erinnern?", "Kannst du mich stattdessen mittags erinnern?", True),
        ("Shall I remind you?", "Tomorrow morning", True),
        ("Soll ich dich erinnern?", "Morgen um sieben", True),
        ("Soll ich dich erinnern?", "In fünf Minuten", True),
        ("Soll ich dich erinnern?", "Um halb acht", True),
        ("Um wie viel Uhr soll ich dich erinnern?", "Um sieben", True),
        ("What time should I remind you?", "Seven", True),
    ],
)
def test_what_an_offer_of_a_reminder_accepts(asked: str, answer: str, expected: bool) -> None:
    assert accepts_reminder(asked, answer) is expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Cancel the timer", False), ("Lösch das Licht", False), ("Vielleicht", False),
        ("Are you sure?", False), ("Cancel it", True), ("Verwirf den Entwurf", True), ("Brich ab", True),
        ("Discard the draft please", True), ("Nein", True),
    ],
)  # fmt: skip
def test_only_words_about_the_draft_discard_it(text: str, expected: bool) -> None:
    assert asks_to_discard(text) is expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Did you cancel my timer", False), ("Hast du den Timer gestoppt", False),
        ("Okay, is the timer off", False), ("Ja, ist der Timer aus", False),
        ("So, did you stop the timer", False),
        ("Der Timer läuft gleich ab", False), ("Stell einen Timer für fünf Minuten ab jetzt", False),
        ("The timer goes off in five minutes", False), ("The timer will go off", False),
        ("Set a timer to stop the pasta", False), ("Schalt den Timer für die Pizza aus", True),
        ("Turn the pasta timer off for me", True), ("Mach den Timer wieder aus, danke", True),
        ("Weg mit dem Timer", True), ("End the timer", True),
        ("Kannst du bitte den Timer ausmachen", True), ("Den Timer abstellen", True),
        ("Remind me at noon to stop the timer", False),
        ("Erinnere mich um zwölf, den Timer zu stoppen", False),
        ("Stop the timer in five minutes", False), ("Brich den Timer um zwölf ab", False),
        ("Stop the timer and remind me at noon to call", True), ("Stop the timer in the kitchen", True),
        ("She said stop the timer", False), ("Schreib auf die Liste Timer löschen lernen", False),
        ("Play the song kill the timer", False), ("Den Timer für die Eier kannst du löschen", True),
        ("I'd like you to stop the timer now, thanks", True), ("Stop the timer that's running", True),
        ("Nein, stopp den Timer", True), ("No, don't stop the timer", False), ("No, not the timer", False),
        ("Cancel the timer I just set", True), ("Nein, den Timer nicht abbrechen", False),
        ("Stop the timer in a bit", False), ("Stopp den Timer in einer Weile", False),
        ("Stop the timer in the evening", False), ("Stopp den Timer in der Küche", True),
        ("Add milk to my list, then stop the timer", True), ("Five minutes from now, stop the timer", False),
        ("Add milk to my list, and stop the timer", True), ("Add to my list: and stop the timer", False),
        ("Erinnere mich morgen an den Müll, und stopp den Timer", True), ("Stop the timer soon", False),
        ("Cancel the timer in the living room", True), ("Stopp den Timer im grossen Schlafzimmer", True),
        ("Stop the timer in the next ten minutes", False), ("Stop the timer on Monday", False),
        ("Heute Abend, stopp den Timer", False), ("On Monday, stop the timer", False),
        ("This evening, stop the timer", False), ("Später, stopp den Timer", False),
        ("This is enough, stop the timer", True), ("Guten Morgen, stopp den Timer", True),
        ("Good morning, stop the timer", True),
        ("In a bit, cancel the timer", False), ("In einer Weile, stopp den Timer", False),
        ("Geht der Timer aus", False), ("Wie kann ich den Timer ausschalten", False),
        ("The timer is off", False), ("Der Timer ist schon aus", False),
        ("Okay, stop the timer", True), ("The timer is too loud, turn it off", True),
        ("Can you check whether the timer went off?", False),
        ("Kannst du schauen, ob der Timer aus ist?", False),
        ("Stopp den Timer, das Essen ist fertig", True), ("Turn off the timer", True),
    ],
)  # fmt: skip
def test_a_question_about_a_timer_stops_none(text: str, expected: bool) -> None:
    assert asks_to_cancel_timer(text, choosing=False, everything=False) is expected


OPENINGS = ["", "Okay, ", "Nein, ", "Hey Pebbo, ", "Danke, ", "Thanks, ", "Dinner is ready, "]
GERMAN_ORDERS = [
    "stopp {}", "mach mir bitte {} aus", "schalt {} bitte ab", "brich {} ab", "kannst du {} stoppen?",
    "könntest du mir {} abbrechen?", "du kannst {} stoppen", "ich möchte {} abbrechen", "{} bitte stoppen",
    "{} aus", "beende {}",
]  # fmt: skip
ENGLISH_ORDERS = [
    "please stop {}", "turn {} off", "cancel {}", "can you please cancel {}?", "will you stop {}?",
    "you can stop {}", "I'd like to stop {}", "go ahead and stop {}", "delete {}",
]  # fmt: skip


@pytest.mark.parametrize("opening", OPENINGS)
@pytest.mark.parametrize(
    ("orders", "names", "endings"),
    [
        (
            GERMAN_ORDERS,
            ["den Timer", "den Zehn-Minuten-Timer", "den Timer für die Nudeln"],
            [", danke", " jetzt"],
        ),
        (
            ENGLISH_ORDERS,
            ["the timer", "my ten-minute timer", "the timer for the pasta"],
            [", thanks", " now"],
        ),
    ],
)
def test_usual_orders_stop_a_timer(
    opening: str, orders: list[str], names: list[str], endings: list[str]
) -> None:
    for order in orders:
        for name in names:
            said = opening + order.format(name)
            for text in (said, *(said.replace("?", "") + ending for ending in endings)):
                assert asks_to_cancel_timer(text, choosing=False, everything=False), text


@pytest.mark.parametrize("opening", ["", "Okay, ", "Nein, ", "Danke, "])
@pytest.mark.parametrize(
    "text",
    [
        "stopp ihn", "brich ihn bitte wieder ab", "mach ihn aus", "kannst du ihn abbrechen?", "beende ihn",
        "stop it", "turn it off", "could you cancel that?", "I want to stop it",
    ],
)  # fmt: skip
def test_it_stops_a_timer_only_if_one_was_meant(opening: str, text: str) -> None:
    for timers in (True, False):
        assert (
            asks_to_cancel_timer(opening + text, choosing=False, everything=False, talking_of_timers=timers)
            is timers
        )


NO_ORDERS_DE = [
    "Erinnere mich um zwölf, ", "Um zwölf, ", "In fünf Minuten, ", "Morgen früh, ", "Nach dem Essen, ",
    "Wenn es klingelt, ", "Schreib auf: ",
]  # fmt: skip
NO_ORDERS_EN = [
    "Remind me at noon to ", "In five minutes, ", "At noon, ", "After dinner, ", "When it rings, ", "Don't ",
    "Should I ", "Can I ", "How do I ", "Did you ", "Who told you to ", "She said ", "Tell Anna to ",
    "Maybe ", "I didn't ",
    "I will not ", "Never ", "Play the song ", "Add to my list: ", "What happens if I ",
]  # fmt: skip


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Cancel the timer. On Monday, remind me to call Mom", True),
        ("Stopp den Timer. Am Montag, erinnere mich an Oma", True),
        ("Stop the timer and at six, remind me to call", True),
        ("Cancel the timer, then tomorrow, remind me to call Mom", True),
        ("Cancel the timer, on Monday, remind me to call Mom", True),
        ("In five minutes, the pasta is done, stop the timer", True),
        ("Stop the timer, okay?", True),
        ("Heute um sechs, stopp den Timer", False),
        ("Heute um 18:30, stopp den Timer", False),
        ("Tomorrow at six in the evening, stop the timer", False),
        ("At six o'clock tonight, stop the timer", False),
        ("Stop the timer, on Monday, okay?", False),
        ("Stop the timer. In five minutes.", False),
        ("Cancel the timer, in five minutes, and turn on the kitchen light now", False),
        ("Cancel the timer, in five minutes, then turn on the light", False),
        ("Cancel the timer. On Monday and Tuesday, remind me to call Mom", True),
        ("On Monday and Tuesday, stop the timer", False),
    ],
)
def test_a_time_belongs_to_the_request_beside_it(text: str, expected: bool) -> None:
    assert asks_to_cancel_timer(text, choosing=False, everything=False) is expected


@pytest.mark.parametrize("everything", [False, True])
def test_no_order_for_now_stops_no_timer(everything: bool) -> None:
    for start in NO_ORDERS_DE:
        for order in ("stopp den Timer", "mach den Timer aus", "brich alle Timer ab"):
            assert not asks_to_cancel_timer(start + order, choosing=False, everything=everything), start
    for start in NO_ORDERS_EN:
        for order in ("stop the timer", "turn the timer off", "cancel all timers"):
            assert not asks_to_cancel_timer(start + order, choosing=False, everything=everything), start


FRONT_DOOR = "Tür Jeden Tag um 16:00 werde ich sie aufschliessen. Every day at 16:00 I'll unlock it."
KITCHEN = "Licht Jeden Tag um 07:30 schalte ich das Licht ein. Every day at 07:30 I'll turn on the light."

GATE = "Tor Jeden Tag um 23:45 schliesse ich das Tor. Every day at 23:45 I'll close the gate."
SPOKEN = "«Termin 18:00» Jeden Tag um 07:30 sage ich «Termin um 18:00»."


@pytest.mark.parametrize(
    ("asked", "text", "expected"),
    [
        (FRONT_DOOR, "Yes, at 4 am", False), (FRONT_DOOR, "Yes, at 4 pm", True),
        (FRONT_DOOR, "Yes, at one pm", False),
        (FRONT_DOOR, "I agree", True),
        (FRONT_DOOR, "Ja, um vier", True),
        (FRONT_DOOR, "Ja, um 16 Uhr", True),
        (KITCHEN, "Ja, um sieben", False), (KITCHEN, "Yes, at 7 pm", False),
        (KITCHEN, "Ja, um sieben Uhr dreissig", True), (KITCHEN, "Ja, um 7:30", True),
        (KITCHEN, "Yes, turn on the light", True), (KITCHEN, "Yes, every day at seven thirty", True),
        (KITCHEN, "Yes, at one", False), (KITCHEN, "Ja, um eins", False), (KITCHEN, "Yes, that one", True),
        (KITCHEN, "Okay, do you turn on the light", False), (KITCHEN, "Ja, mach es wie besprochen", True),
        (KITCHEN, "Routine", False), (KITCHEN, "Yes, I agree", True), (KITCHEN, "Ja, ich stimme zu", True),
        (KITCHEN, "No changes, please", True),
        (KITCHEN, "Ja, um halb acht", True), (KITCHEN, "Ja, um halb sieben", False),
        (KITCHEN, "Yes, at half past seven", True), (KITCHEN, "Yes, at quarter past seven", False),
        (KITCHEN, "Yes, at seven thirty-one", False), (KITCHEN, "Yes, at seven thirty one", False),
        (KITCHEN, "Yes, at seven oh three", False), (KITCHEN, "Ja, um zehn nach sieben", False),
        (FRONT_DOOR, "Yes, at quarter to four", False), (FRONT_DOOR, "Ja, um Viertel nach vier", False),
        (SPOKEN, "Ja, um 18 Uhr", False), (SPOKEN, "Yes, at 6 pm", False), (SPOKEN, "Ja, um halb acht", True),
        (KITCHEN, "Yes, at half seven", True), (KITCHEN, "Stimmt das wirklich", False),
        (KITCHEN, "Passt das so", False), (KITCHEN, "Okay, stimmt das", False), (KITCHEN, "Passt so", True),
        (KITCHEN, "Ja, das passt so", True), (KITCHEN, "Ja, so passt das", True),
        (KITCHEN, "Okay so is that right", False),
        (KITCHEN, "Speicher ich das", False), (KITCHEN, "Mach ich das", False),
        (KITCHEN, "Ja, mach ich", True), (KITCHEN, "Yes, right", True),
        (KITCHEN, "Ja, das ist richtig", True),
        (KITCHEN, "You may save it", True),
        (KITCHEN, "Ja, passt, das ist gut", True),
        (GATE, "Yes, at quarter to twelve pm", False), (GATE, "Yes, at quarter to twelve am", True),
        (GATE, "Ja, um Viertel vor zwölf", True), (GATE, "Yes, at 11:45 pm", True),
        (KITCHEN, "Okay, darfst du das", False), (KITCHEN, "Ja, darfst du", True),
        (KITCHEN, "Ja, kannst du machen", True), (KITCHEN, "Gib mir die Routine", False),
        (KITCHEN, "Okay, gib mir die Routine", False), (KITCHEN, "Gib sie frei", True),
    ],
)  # fmt: skip
def test_a_repeated_time_is_the_whole_time(asked: str, text: str, expected: bool) -> None:
    assert confirms(text, "save", asked) is expected


@pytest.mark.parametrize(
    "text",
    [
        "Okay, darfst du das löschen",
        "Okay, kannst du es löschen",
        "Lösche ich das",
        "Okay, kann das weg",
        "Okay, kann der Wecker weg",
        "Okay, can the alarm go",
        "Okay, kann die Routine weg",
        "Lösch ich damit die Routine",
        "You can delete it, right",
        "You can delete it, right, Pebbo",
        "You can delete it, right, please",
        "Okay, am I right",
        "Du darfst das löschen, ja",
        "It is fine, right",
    ],
)
def test_a_question_without_a_mark_deletes_nothing(text: str) -> None:
    assert not confirms(text, "delete", f"Wecker Alarm {KITCHEN}") and not confirms(text, "forget", "Kaffee")
    assert confirms("Ja, kannst du löschen", "delete", KITCHEN)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Ja, ich brauche sie nicht mehr, danke", True), ("Yes, I don't need it anymore, Pebbo", True),
        ("Ja, kann weg", True), ("Kann das weg", False), ("Ja, abbrechen", True), ("Okay, abbrechen", False),
    ],
)  # fmt: skip
def test_what_deletes_a_routine(text: str, expected: bool) -> None:
    assert confirms(text, "delete", KITCHEN) is expected


def test_a_number_in_the_name_is_no_time() -> None:
    asked = "Licht 2 Jeden Tag um 07:30 schalte ich Licht 2 ein."
    assert confirms("Ja, schalte Licht 2 ein", "save", asked)
    assert not confirms("Ja, um zwei", "save", asked) and not confirms("Ja, um 2", "save", asked)
    assert not confirms("Yes, at 4 am", "save", "Tür 4 Every day at 16:00 I'll unlock Tür 4.")
    assert confirms("Yes, at 4 p.m.", "save", "Tür 4 Every day at 16:00 I'll unlock Tür 4.")


@pytest.mark.parametrize(
    "text", ["Routine", "Keine Änderungen, bitte", "No changes, please", "Okay, keep it", "Ja, behalte es"]
)
def test_a_wish_to_keep_something_deletes_nothing(text: str) -> None:
    # Not even if the text that Pebbo read out holds the same words.
    assert not confirms(text, "delete", f"{KITCHEN} Dann sage ich: Keep it. Behalte es.")


@pytest.mark.parametrize(
    ("asked", "answer", "expected"),
    [
        ("Shall I remind you?", "Good night", False),
        ("Shall I remind you at 7 a.m. tomorrow?", "Tell me a joke", False),
        ("Shall I remind you at 7 a.m. tomorrow?", "Yes, please", True),
        ("Shall I remind you?", "Can you remind me again how to use the oven?", False),
        ("Soll ich dich erinnern?", "Kannst du mich daran erinnern, wann der Zug fährt?", False),
        ("Möchtest du eine Erinnerung für den 12. Mai?", "Erzähl mir einen Witz", False),
        ("Möchtest du eine Erinnerung für den 12. Mai?", "Ja, gern", True),
        ("Shall I remind you?", "Okay, I work tomorrow", False),
        ("Shall I remind you?", "Can you remind me how to use the oven?", False),
        ("Want me to remind you what to bring?", "Tell me a joke", False),
        ("Remind you what to bring?", "Tell me a joke", False),
        ("Shall I remind you?", "Remind me tomorrow at nine", True),
        ("Shall I remind you?", "Remind me tomorrow to check where the parcel is", True),
        ("Soll ich dich erinnern?", "Erinnere mich morgen zu schauen, wo das Paket ist", True),
        ("Soll ich dich erinnern?", "Kannst du mich erinnern, wie der Ofen geht?", False),
        ("Soll ich dich erinnern?", "Um acht passt", True),
        ("When do you want me to remind you?", "At nine", True),
    ],
)
def test_an_offer_is_told_from_a_question_and_a_time_from_small_talk(
    asked: str, answer: str, expected: bool
) -> None:
    assert accepts_reminder(asked, answer) is expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Set a new timer for five minutes", False), ("Tell me a joke", False), ("Den ersten", True),
        ("The five-minute one", True), ("The forty-minute one", True), ("The one for half an hour", True),
        ("The fourteen-minute one", True),
        ("Den mit fünfundzwanzig Minuten", True), ("Den mit fünf Minuten", True),
        ("The shorter one, please", True),
    ],
)  # fmt: skip
def test_only_a_choice_answers_which_timer(text: str, expected: bool) -> None:
    assert asks_to_cancel_timer(text, choosing=True, everything=False) is expected


@pytest.mark.parametrize("text", ["Can I cancel the timer", "Kann ich den Timer abbrechen"])
def test_asking_whether_one_may_stop_a_timer_stops_none(text: str) -> None:
    assert not asks_to_cancel_timer(text, choosing=False, everything=False)
