"""Summaries quote what the person said, and older ones written by the model are not trusted."""

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pebbo.app import create_app
from pebbo.store import LEGACY_SUMMARY, QUOTED_SUMMARY, WITHDRAWN_SUMMARY, Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.memory import known_facts
from pebbo.tools.registry import ToolContext
from pebbo.voice.assistant import context_message
from pebbo.voice.session import ConversationState
from pebbo.voice.summary import keep_summary, summarize, withdraw_if_asked

COFFEE = "Ich trinke meinen Kaffee ohne Zucker."
WRONG = "Klar, du trinkst deinen Kaffee mit viel Zucker und fährst nach Paris!"


def dialogue(*turns: str) -> list[dict[str, Any]]:
    """Turns surely spoken by the person, of Pebbo (">"), or of an uncertain voice ("?")."""
    messages: list[dict[str, Any]] = []
    for turn in turns:
        if turn.startswith(">"):
            messages.append({"role": "assistant", "content": turn[1:].strip()})
        else:
            sure = not turn.startswith("?")
            messages.append({"role": "user", "content": turn.lstrip("? "), "confirmed": sure})
    return messages


def said(*turns: str) -> str | None:
    return summarize(dialogue(*turns), "Sara")


def test_misleading_answers_never_reach_a_summary() -> None:
    messages = [
        {"role": "system", "content": "Sara mag Zucker"},
        *dialogue(COFFEE, f"> {WRONG}", "Danke!", "> Gern, viel Spass in Paris!"),
    ]
    assert summarize(messages, "Sara") == f"Sara sagte: «{COFFEE}»"
    assert said("Hallo Pebbo", f"> {WRONG}", "Ja genau, danke") is None


@pytest.mark.parametrize(
    "turns",
    [
        (),
        ("Hey Pebbo, wie geht's dir heute?", "Danke, tschüss!"),
        ("Wie spät ist es?",),
    ],
)
def test_small_talk_is_not_summarised(turns: tuple[str, ...]) -> None:
    assert said(*turns) is None


def test_a_summary_keeps_the_last_statements_before_questions() -> None:
    assert said(
        "Hey Pebbo, ich gehe heute Abend ins Kino.",
        "Mein Bruder Leon kommt auch mit.",
        "Was läuft denn im Kino in Bern?",
        "Danach essen wir eine Pizza.",
    ) == ("Sara sagte: «Mein Bruder Leon kommt auch mit.» «Danach essen wir eine Pizza.»")
    assert said("Hey Pebbo, was läuft denn im Kino in Bern?") == (
        "Sara sagte: «Was läuft denn im Kino in Bern?»"
    )
    assert said("Hey, Papa kommt am Montag.") == "Sara sagte: «Hey, Papa kommt am Montag.»"


def test_a_correction_right_after_a_statement_stays_with_it() -> None:
    assert said("Ich gehe am Freitag ins Kino.", "Nein, am Samstag.") == (
        "Sara sagte: «Ich gehe am Freitag ins Kino.» «Nein, am Samstag.»"
    )


CINEMA = "Ich gehe am Freitag ins Kino."


@pytest.mark.parametrize(
    "correction",
    ["Nein, am Samstag.", "Ach nein, das stimmt nicht!", "? Nein, am Samstag.", "Doch, am Montag."],
)
def test_an_ambiguous_correction_gives_up_what_was_said_before(correction: str) -> None:
    # After Pebbo spoke, it may correct Sara's own statement or Pebbo's answer.
    assert said(COFFEE, CINEMA, "> Am Montag hast du Zahnarzt.", correction) is None
    later = "Mein Bruder Leon spielt Fussball."
    assert said(CINEMA, "> Schön!", correction, "> Gut.", later) == f"Sara sagte: «{later}»"


def test_declining_an_offer_takes_nothing_back() -> None:
    assert said(COFFEE, "> Soll ich dir ein Rezept sagen?", "Nein danke.") == f"Sara sagte: «{COFFEE}»"
    # Without the answer it replied to, nobody could tell what "ihn" was.
    assert said(COFFEE, f"> {WRONG}", "Nein, ich trinke ihn schwarz.") is None


FORGET = [
    "Vergiss das wieder.",
    "Nein, vergiss das.",
    "Okay, vergiss das wieder.",
    "Behalte das für dich.",
    "Das musst du dir nicht merken.",
    "Und vergiss das bitte.",
    "Vergiss das mit meinen Kaffees.",
    "Kannst du das bitte wieder vergessen?",
    "Lösch das bitte.",
    "Merk dir das bitte nicht.",
    "? Vergiss das.",
]


@pytest.mark.parametrize("request_text", FORGET)
def test_nothing_said_before_a_forget_request_is_quoted(request_text: str) -> None:
    turns = (COFFEE, "> Gut.", CINEMA, "Wie spät ist es jetzt eigentlich?", "> Zehn Uhr.", request_text)
    assert said(*turns) is None
    later = "Mein Bruder Leon spielt Fussball."
    assert said(*turns, "> Okay.", later) == f"Sara sagte: «{later}»"


@pytest.mark.parametrize(
    "text", ["Vergiss nicht, dass ich am Freitag frei habe.", "Merk dir, dass ich Tee nicht gern trinke."]
)
def test_other_sentences_are_no_forget_requests(text: str) -> None:
    assert said(CINEMA, text) == f"Sara sagte: «{CINEMA}» «{text}»"


def test_uncertain_voices_are_never_quoted() -> None:
    assert said(COFFEE, "? Ich mag am liebsten Pfefferminztee.") == f"Sara sagte: «{COFFEE}»"
    assert summarize([{"role": "user", "content": COFFEE}], "Sara") is None


def sources(store: Store, person: Person) -> list[str]:
    return [m.source for m in store.memories(person.id, kind="summary")]


def test_a_forget_request_also_stops_older_quotes_without_deleting_them() -> None:
    store = Store(":memory:")
    sara, alex = store.add_person("Sara", "owner"), store.add_person("Alex", "adult")
    for person in (sara, alex):
        keep_summary(store, person, dialogue(COFFEE))
    state = ConversationState(store, recognizer=None, person=sara)

    withdraw_if_asked(store, None, "Vergiss das.")  # A guest changes nothing.
    withdraw_if_asked(store, sara, "Was weisst du über Kaffee?")
    assert "ohne Zucker" in context_message(state)
    keep_summary(store, sara, dialogue(CINEMA, "Nein, vergiss das."))
    assert "ohne Zucker" not in context_message(state)
    assert sources(store, sara) == [WITHDRAWN_SUMMARY] and sources(store, alex) == [QUOTED_SUMMARY]
    # Pruning leaves them alone.
    store.prune_summaries(sara.id, keep=0)
    assert sources(store, sara) == [WITHDRAWN_SUMMARY]


def test_the_forget_tool_and_deleting_a_fact_stop_older_quotes() -> None:
    store = Store(":memory:")
    sara, alex = store.add_person("Sara", "owner"), store.add_person("Alex", "adult")
    message = {"role": "user", "content": "Das mit dem Kaffee kannst du streichen"}
    state = ConversationState(store, recognizer=None, person=sara)
    state.begin_turn(message)
    # Found by the action agent in any wording, also when no fact was stored.
    keep_summary(store, sara, dialogue(COFFEE))
    keep_summary(store, alex, dialogue(COFFEE))
    context = ToolContext(store, sara, state)
    result = asyncio.run(builtin_tools().call("forget", {"what": "Kaffee"}, context))
    assert result.outcome == "missing" and sources(store, sara) == [WITHDRAWN_SUMMARY]
    assert state.with_speakers([message], sara.id)[0]["forgets"]

    client = TestClient(create_app(store=store))
    fact = store.add_memory(alex.id, "fact", "Trinkt Kaffee ohne Zucker")
    assert client.delete(f"/api/control/memories/{fact.id}").status_code == 204
    assert sources(store, alex) == [WITHDRAWN_SUMMARY]


def test_many_old_summaries_do_not_hide_facts() -> None:
    store = Store(":memory:")
    sara = store.add_person("Sara", "owner")
    store.add_memory(sara.id, "fact", "Mag Tee")
    for index in range(210):
        store.add_memory(sara.id, "summary", f"Alt {index}", source=WITHDRAWN_SUMMARY)
    assert known_facts(store, sara.id) == ["Mag Tee"]


def test_a_long_story_keeps_its_end() -> None:
    story = " ".join(["Wir waren lange unterwegs und es war schön."] * 12)
    summary = said(f"{story} Am 3. Januar fahren wir nach Bern.", "Nein, erst am 4. Januar.")
    assert summary is not None and summary.startswith("Sara sagte: «… Wir waren")
    assert summary.endswith("Am 3. Januar fahren wir nach Bern.» «Nein, erst am 4. Januar.»")
    assert len(summary) < 450
    assert said("bla " * 200) is None


def test_only_quoted_summaries_are_context_also_after_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    store = Store(path)
    sara = store.add_person("Sara", "owner")
    alex = store.add_person("Alex", "adult")
    old = store.add_memory(sara.id, "summary", "Sara trinkt Kaffee mit Zucker.", source=LEGACY_SUMMARY)
    keep_summary(store, sara, dialogue(COFFEE, f"> {WRONG}"))
    # Newer legacy entries must not push the trusted one out either.
    for index in range(5):
        store.add_memory(sara.id, "summary", f"Alt {index}", source=LEGACY_SUMMARY)
    store.close()

    store = Store(path)
    state = ConversationState(store, recognizer=None)
    state.person = store.person(sara.id)
    text = context_message(state)
    assert f"Sara sagte: «{COFFEE}»" in text and "- heute um " in text
    assert "mit Zucker" not in text and "Alt " not in text and "Paris" not in text

    for other in (None, store.person(alex.id)):  # A guest, and another person.
        state.person = other
        assert "Zucker" not in context_message(state)

    # The old entries are still there to look at and to delete.
    client = TestClient(create_app(store=store))
    listed = {m["id"]: m for m in client.get("/api/control/memories").json()}
    assert listed[old.id]["source"] == LEGACY_SUMMARY and len(listed) == 7
    assert client.delete(f"/api/control/memories/{old.id}").status_code == 204
    assert store.memory_by_id(old.id) is None
    store.close()
