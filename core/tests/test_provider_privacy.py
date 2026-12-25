"""Which questions may leave the home. In doubt a question stays."""

import pytest

from pebbo.providers.privacy import MAX_QUESTION, asked_outside, judge, wording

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


@pytest.mark.parametrize(
    "question",
    [
        # From a review of the first version, which let every one of these out.
        "Warum bekommt man Brustkrebs?",
        "Warum hat man nach einer Chemotherapie Kopfschmerzen?",
        "Was passiert bei einer Abtreibung?",
        "Warum schuldet Peter Meier dem Vermieter noch Geld?",
        "Warum schlafen die Kinder nachts nicht durch?",
        "Warum ist die Schwiegermutter so wütend?",
        "Warum funktioniert die PIN 4821 nicht mehr?",
        # Health
        "Warum hilft die Pille nicht bei Migräne?",
        "Wie funktioniert ein Schwangerschaftstest?",
        "Was passiert nach einem Schlaganfall?",
        "Warum schläft man mit Burnout so schlecht?",
        "Why does chemotherapy cause hair loss?",
        "What happens after a miscarriage?",
        "Why does the baby cry every night?",
        # Money
        "Warum steigt die Miete im Oktober schon wieder?",
        "Was passiert bei einer Betreibung?",
        "Warum ist die Kreditkarte gesperrt?",
        "Why is the landlord raising the rent?",
        "What happens when somebody goes bankrupt?",
        # Family
        "Warum streiten Geschwister so oft?",
        "Warum redet die Exfrau nicht mehr mit Beat Huber?",
        "Why does the stepson refuse to eat dinner?",
        "How do grandparents get custody?",
        # Work
        "Warum bekommt man eine Abmahnung im Betrieb?",
        "Was bedeutet ein schlechtes Arbeitszeugnis?",
        "Why would an employer refuse a pay rise?",
        "How does a coworker get fired?",
        # The home
        "Warum tropft der Wasserhahn im Badezimmer?",
        "Warum geht die Haustür nicht mehr zu?",
        "Warum ist es im Büro so heiss?",
        "Why is the garage door stuck?",
        "How do burglars open a window?",
        # A code, a name and something Pebbo should do
        "Warum heisst der Code 0815 so?",
        "Warum ist Frau Beispiel so blass geworden?",
        "Why did Jane Miller leave the party early?",
        "Warum ist der Himmel blau? Schalte bitte das Licht im Büro aus.",
        "Warum ist der Himmel blau, und stell einen Wecker auf sieben.",
        "Why is the sky blue? Turn it off please.",
    ],
)
def test_private_questions_that_look_general_stay_at_home(question: str) -> None:
    assert judge(question, [], []).kind == "private"


@pytest.mark.parametrize(
    "question",
    [
        "Warum ist der Himmel blau?",
        "Wie entsteht ein Gewitter?",
        "Warum sind Flamingos rosa?",
        "Wie funktioniert ein Dieselmotor?",
        "Warum schwimmt Eis auf Wasser?",
        "Was ist der Unterschied zwischen Granit und Basalt?",
        "Warum dreht sich die Erde um die Sonne?",
        "How do volcanoes erupt?",
        "Why do leaves turn red in autumn?",
        "What is the difference between a comet and an asteroid?",
    ],
)
def test_questions_about_the_world_still_may_go(question: str) -> None:
    assert judge(question, [], []).kind == "hard"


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


@pytest.mark.parametrize(
    ("said", "sent"),
    [
        ("Frag draussen, warum der Himmel blau ist", "Warum der Himmel blau ist?"),
        ("Hey Pebbo, frag draußen warum der Himmel blau ist.", "Warum der Himmel blau ist?"),
        ("Bitte frag mal draussen nach: Wer hat Hamlet geschrieben?", "Wer hat Hamlet geschrieben?"),
        ("Kannst du bitte draussen fragen, wie Eis entsteht?", "Wie Eis entsteht?"),
        ("Frag draussen, erklär mir Quantenphysik.", "Erklär mir Quantenphysik."),
        ("Ask outside why the sky is blue", "Why the sky is blue?"),
        ("Pebbo, could you please ask outside how rockets work?", "How rockets work?"),
        # Everything else is no such request, also when it sounds similar.
        ("Warum ist der Himmel blau?", None),
        ("Frag draussen", None),
        ("Frag draussen den Nachbarn, ob er da ist", None),
        ("Warum soll man draussen fragen, wie es geht?", None),
        ("Frag Tim, warum der Himmel blau ist", None),
        ("Wer hat draussen gefragt, warum der Himmel blau ist?", None),
        ("Tom said ask outside why the sky is blue", None),
        ("", None),
    ],
)
def test_only_a_clear_request_asks_outside_and_is_not_sent(said: str, sent: str | None) -> None:
    assert asked_outside(said) == sent


def test_whatever_follows_the_request_is_judged_as_well() -> None:
    asked = asked_outside("Frag draussen, warum der Himmel blau ist. Und schalte das Licht aus.")
    assert asked is not None and judge(asked, [], []).reason == "command"


@pytest.mark.parametrize(
    "said",
    [
        "Frag draussen, warum der Himmel blau ist. Warum scheitert die Fusion im Herbst?",
        "Frag draussen, warum der Himmel blau ist? Die Fusion scheitert im Herbst.",
        "Frag draussen, warum der Himmel blau ist! Fusion scheitert",
        "Frag draussen, warum der Himmel blau ist; die Fusion scheitert im Herbst",
        "Frag draussen, warum der Himmel blau ist… Die Fusion scheitert im Herbst",
        "Frag draussen, warum der Himmel blau ist.Die Fusion scheitert im Herbst",
        "Frag draussen, was zwei mal zwei gibt, etwa 4. Die Fusion scheitert im Herbst.",
        "Frag draussen, was a plus b ergibt, etwa c. Warum scheitert die Fusion im Herbst?",
        "Frag draussen, warum der Himmel blau ist. Danke. Die Fusion scheitert im Herbst.",
        "Ask outside why the answer is no. Fusion fails in autumn.",
        # A pasted chat, with line breaks instead of full stops.
        "Frag draussen, warum der Himmel blau ist\nFusion scheitert im Herbst\nschade",
        "Frag draussen, warum der Himmel blau ist\u2028Fusion scheitert im Herbst",
        # The same without a request, for the second switch.
        "Warum ist der Himmel blau? Warum scheitert die Fusion im Herbst?",
        "Die Fusion scheitert im Herbst. Warum ist der Himmel blau?",
    ],
)
def test_a_second_sentence_keeps_everything_at_home(said: str) -> None:
    judgement = judge(said, [], [])
    assert (judgement.kind, judgement.reason) == ("private", "more")


@pytest.mark.parametrize(
    ("said", "sent"),
    [
        ("Frag draussen, warum der Himmel blau ist. Danke!", "Warum der Himmel blau ist?"),
        ("Frag draussen, warum der Himmel blau ist? Vielen Dank, Pebbo.", "Warum der Himmel blau ist?"),
        ("Frag draussen, warum der Himmel blau ist.\nBitte.", "Warum der Himmel blau ist?"),
        ("Hey Pebbo! Frag draussen: warum ist der Himmel blau? Bitte, danke.", "Warum ist der Himmel blau?"),
        ("Ask outside why the sky is blue. Thank you very much!", "Why the sky is blue?"),
        ("Frag draussen. Warum ist der Himmel blau?", "Warum ist der Himmel blau?"),
        ("Danke. Frag draussen, warum der Himmel blau ist", "Warum der Himmel blau ist?"),
        ("Frag draussen, was bedeutet z. B.?", "Was bedeutet z. B.?"),
        # No end of a sentence.
        ("Frag draussen, warum z. B. Eis auf Wasser schwimmt", "Warum z. B. Eis auf Wasser schwimmt?"),
        ("Frag draussen, warum z.B. Eis auf Wasser schwimmt", "Warum z.B. Eis auf Wasser schwimmt?"),
        ("Frag draussen, warum 3.5 mehr ist als 3.25", "Warum 3.5 mehr ist als 3.25?"),
        ("Frag draussen, warum Rom im 5. Jahrhundert unterging", "Warum Rom im 5. Jahrhundert unterging?"),
        ("Ask outside why e.g. ice floats on water", "Why e.g. ice floats on water?"),
    ],
)
def test_thanks_and_short_forms_are_no_second_sentence(said: str, sent: str) -> None:
    assert asked_outside(said) == sent
    assert judge(said, [], []).kind != "private"


def test_a_title_ends_no_sentence() -> None:
    assert judge("Frag draussen, warum das Buch von Dr. Beispiel so dick ist", [], []).reason == "name"


@pytest.mark.parametrize(
    "question",
    [
        "Warum ist am 1. August alles geschlossen?",
        "Warum ist der 3. Mai ein Sonntag?",
        "Warum ist am ersten August alles geschlossen?",
        "Warum ist der 24. Dez. so kurz?",
        "Was passiert am 3.5. in Zürich?",
        "Why is May 3 a Sunday?",
        "Why is August 1st so loud?",
        "Why is the 3rd of May so loud?",
        "Warum kostet ein Velo 12'500 Franken?",
        "Warum kostet ein Velo 12’500 Franken?",
        "Warum kostet ein Velo 12.500 Euro?",
        "Why does a bike cost 12,500 dollars?",
        "Why does a bike cost 1,500 dollars?",
    ],
)
def test_a_day_with_its_month_and_a_long_number_stay_at_home(question: str) -> None:
    assert judge(question, [], []).reason == "contact"


@pytest.mark.parametrize(
    "question",
    [
        "Warum sind die Tage im August so heiss?",
        "Why may ice float on water?",
        "Warum ist 3,5 mehr als 3,25?",
        "Warum hat ein Würfel 6 Flächen und 12 Kanten?",
    ],
)
def test_a_month_or_a_short_number_alone_may_go(question: str) -> None:
    assert judge(question, [], []).kind == "hard"
