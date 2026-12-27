"""A no is read by rule, in both languages, whatever the models make of it."""

from __future__ import annotations

import pytest

from pebbo.voice.refusals import asks_to_cancel_timer, confirms, declines, declines_outright, holds_back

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
