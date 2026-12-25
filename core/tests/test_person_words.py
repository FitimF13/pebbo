"""Words for a person are not the thing they are named after (issue 141, decision 176).

"Footballer" is no other form of "football", as "cats" is one of "cat". The scripted action agent picks the
wrong fact, and the stored records are compared. Speech and chat use the same check.
"""

from __future__ import annotations

import pytest
from test_forget_questions import forget, know
from test_routine_chat import Home, home, sara, store
from test_turn_speakers import Decisions, Room, decisions, scene

from pebbo.store import Person
from pebbo.voice.forgetting import content_words, read_request

__all__ = ["decisions", "home", "sara", "store"]  # Fixtures.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")


@pytest.mark.parametrize(
    ("thing", "person"),
    [
        ("football", "footballer footballers"),
        ("Fussball", "Fussballer Fussballern Fussballerin Fussballerinnen"),
        ("Handball", "Handballer Handballern"),
        ("Musik", "Musiker Musikern Musikerin"),
        ("garden", "gardener gardeners"),
        ("Spiel", "Spieler Spielern Spielerin"),
        ("Garten", "Gärtner Gärtnern Gärtnerin"),
    ],
)
def test_a_person_is_not_the_thing(thing: str, person: str) -> None:
    for word in person.split():
        assert content_words(thing).isdisjoint(content_words(word)), word


@pytest.mark.parametrize(
    "words",
    [
        # Singular, plural and cases of one noun.
        "cat cats",
        "footballer footballers",
        "Hund Hunde Hunden Hundes",
        "Kleid Kleider Kleidern Kleides",
        "Mitglied Mitglieder Mitgliedern",
        "Enkelkind Enkelkinder Enkelkindern",
        "Fussballfeld Fussballfelder Fussballfeldern",
        "Fussballer Fussballern Fussballers",
        "Häuser Häusern",
        "Blume Blumen",
        "Schwester Schwestern",
        "kleine kleinen kleines",
    ],
)
def test_ordinary_endings_still_match(words: str) -> None:
    for asked in words.split():
        for stored in words.split():
            assert read_request(f"Vergiss das mit {asked}").covers(f"Mag {stored}"), (asked, stored)


CASES = [
    ("Plays football", "Is married to a footballer", "Forget about the footballers"),
    ("Plays football", "Is married to a footballer", "Forget the thing about the footballer"),
    ("Spielt Fussball", "Kennt viele Fussballer", "Vergiss das mit den Fussballern"),
    ("Spielt Handball", "Ist mit einer Handballerin verheiratet", "Vergiss das mit der Handballerin"),
    ("Macht gern Musik", "Wohnt neben einem Musiker", "Vergiss das mit dem Musiker"),
]


@pytest.mark.parametrize(("thing", "person", "request_"), CASES)
def test_the_question_is_about_the_person_whatever_the_agent_picks(
    home: Home, sara: Person, thing: str, person: str, request_: str
) -> None:
    know(home.store, sara, thing, person, "Mag Tee")
    before = home.store.facts(sara.id)
    assert home.phone(sara).says(request_, forget(thing)) == f"Soll ich «{person}» vergessen?"
    assert home.store.facts(sara.id) == before


@pytest.mark.parametrize(("thing", "_person", "request_"), CASES)
def test_the_thing_alone_is_only_asked_about(
    home: Home, sara: Person, thing: str, _person: str, request_: str
) -> None:
    know(home.store, sara, thing)
    before = home.store.facts(sara.id)
    said = home.phone(sara).says(request_, forget(thing))
    assert "vergessen:" not in said
    assert home.store.facts(sara.id) == before


@pytest.mark.parametrize(("thing", "person", "request_"), CASES)
def test_in_speech_as_well(decisions: Decisions, thing: str, person: str, request_: str) -> None:
    async def play(room: Room) -> None:
        for fact in (person, thing, "Mag Tee"):
            room.store.add_memory(room.sara.id, "fact", fact)
        before = room.store.facts(room.sara.id)
        said = await room.ask(room.sara.id, request_, [forget(thing)], 4.0)
        assert said == [f"Soll ich «{person}» vergessen?"]
        assert room.store.facts(room.sara.id) == before
        assert await room.agree_to_forget(room.sara.id, person) == [f"Okay, vergessen: {person}."]
        assert room.store.facts(room.sara.id) == [fact for fact in before if fact.text != person]

    scene(play, decisions)


def test_a_lost_sentence_about_the_person_is_not_the_thing() -> None:
    """What could not be stored is meant rather than a fact that only shares a part of the word."""
    request = read_request("Forget about the footballer")
    assert request.names_rather("My brother is a footballer", "Plays football")
    assert not request.names_rather("My brother plays football", "Is a footballer")
