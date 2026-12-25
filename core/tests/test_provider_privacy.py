"""Which questions may leave the home. In doubt a question stays."""

import pytest

from pebbo.providers.privacy import MAX_QUESTION, judge, wording

NAMES = ["Alex", "Zoé Müller", "Tim"]
ENTRIES = ["Mag Tee mit Honig", "Zahnarzt Dr. Beispiel", "Fährt ein Velo", "Stehlampe Nemo an"]


@pytest.mark.parametrize(
    "question",
    [
        "Warum ist der Himmel blau?",
        "Hey Pebbo, warum ist der Himmel blau?",
        "Kannst du mir erklären, wie ein Regenbogen entsteht?",
        "Erklär mir bitte den Unterschied zwischen Wetter und Klima.",
        "Wie funktioniert eigentlich ein Dieselmotor?",
        "Why is the sky blue at noon?",
        "Can you explain to me how rockets work?",
        "What is the difference between a virus and a bacterium?",
    ],
)
def test_a_general_question_that_asks_for_an_explanation_is_a_hard_one(question: str) -> None:
    assert judge(question, NAMES, ENTRIES).kind == "hard"


@pytest.mark.parametrize(
    "question", ["Hallo!", "Wie spät ist es?", "Erzähl einen Witz", "Warum ist das so?", "Warum?", ""]
)
def test_everyday_talk_is_for_the_model_at_home(question: str) -> None:
    assert judge(question, NAMES, ENTRIES).kind == "local"


@pytest.mark.parametrize(
    ("question", "reason"),
    [
        # People of the household, also in the genitive, without accents, misheard or with a hidden character.
        ("Warum ist Alex blau im Gesicht?", "name"),
        ("Warum sind Alex' Haare blond geworden?", "name"),
        ("Warum sind Tims Haare blond geworden?", "name"),
        ("Warum ist Zoe blond geworden?", "name"),
        ("Warum heisst Frau Mueller Mueller?", "name"),
        ("Warum heisst Frau Mülller so?", "name"),
        ("Warum ist Al\u200bex blond geworden?", "name"),
        # What Pebbo keeps.
        ("Warum ist Honig so lange haltbar?", "stored"),
        ("Warum ist Tee gesund?", "stored"),
        ("Warum fällt ein Velofahrer nicht um?", "stored"),
        ("Warum heisst der Fisch im Film Nemo?", "stored"),
        # Addresses and numbers, written and spoken.
        ("Warum ist die Bahnhofstrasse 12 gesperrt?", "contact"),
        ("Warum ist die Lindengasse gesperrt?", "contact"),
        ("Warum ist in 8001 Zürich so viel los?", "contact"),
        ("Warum ruft 079 555 01 23 an?", "contact"),
        ("Warum ruft null sieben neun fünf fünf an?", "contact"),
        ("Warum bekommt test@example.org Werbung?", "contact"),
        ("Warum lädt www.example.org nicht?", "contact"),
        ("Warum war der 12.3.1985 ein Dienstag?", "contact"),
        # About the person, someone else or what was said before.
        ("Warum bin ich so müde?", "personal"),
        ("Warum mag mein Hund keinen Regen?", "personal"),
        ("Warum ist sie so wütend geworden?", "personal"),
        ("Warum hängt das davon ab?", "personal"),
        ("Why does my knee click?", "personal"),
        # Topics that are nobody else's business.
        ("Warum bekommt man Krebs?", "topic"),
        ("Wie funktioniert eine Scheidung in der Schweiz?", "topic"),
        ("Warum braucht die Heizung so viel Strom?", "topic"),
        ("Why do people get cancer?", "topic"),
        ("Warum " + "sehr " * MAX_QUESTION + "blau?", "length"),
    ],
)
def test_whatever_may_be_private_stays_at_home(question: str, reason: str) -> None:
    judgement = judge(question, NAMES, ENTRIES)
    assert (judgement.kind, judgement.reason) == ("private", reason)


def test_only_what_is_stored_makes_a_general_word_private() -> None:
    assert judge("Warum ist Honig so lange haltbar?", [], []).kind == "hard"


@pytest.mark.parametrize(
    ("said", "sent"),
    [
        ("Hey Pebbo, warum ist der Himmel blau?", "Warum ist der Himmel blau?"),
        ("Okay Pebbo warum ist der Himmel blau?", "Warum ist der Himmel blau?"),
        ("Warum ist der Himmel blau, Pebbo?", "Warum ist der Himmel blau?"),
        ("  Warum\n ist der\u200b Himmel blau?  ", "Warum ist der Himmel blau?"),
        ("Hallo", "Hallo"),
        ("", ""),
    ],
)
def test_only_the_question_itself_is_worded(said: str, sent: str) -> None:
    assert wording(said) == sent
