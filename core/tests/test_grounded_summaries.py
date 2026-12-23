"""Summaries quote what the person said, and older ones written by the model are not trusted."""

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pipecat.frames.frames import Frame, LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection

from pebbo.app import create_app
from pebbo.store import LEGACY_SUMMARY, QUOTED_SUMMARY, Person, Store
from pebbo.voice.assistant import PersonalContext, context_message
from pebbo.voice.session import ConversationState
from pebbo.voice.summary import keep_summary, summarize

COFFEE = "Ich trinke meinen Kaffee ohne Zucker."
WRONG = "Klar, du trinkst deinen Kaffee mit viel Zucker und fährst nach Paris!"


def dialogue(*turns: str) -> list[dict[str, Any]]:
    """Turns of the person, and of Pebbo when they start with ">"."""
    return [
        {"role": "assistant", "content": turn[1:].strip()}
        if turn.startswith(">")
        else {"role": "user", "content": turn}
        for turn in turns
    ]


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


def test_corrections_stay_with_what_they_correct() -> None:
    assert said("Ich gehe am Freitag ins Kino.", "> Viel Spass!", "Nein, am Samstag.") == (
        "Sara sagte: «Ich gehe am Freitag ins Kino.» «Nein, am Samstag.»"
    )
    # A bare "no" answers Pebbo. Quoted alone it would take back what Sara said herself.
    assert said(COFFEE, "> Also mit Zucker!", "Nein, das stimmt nicht!") == f"Sara sagte: «{COFFEE}»"
    # Correcting Pebbo is a statement of its own.
    assert said("Hallo", f"> {WRONG}", "Nein, ich trinke ihn schwarz.") == (
        "Sara sagte: «Nein, ich trinke ihn schwarz.»"
    )


def test_a_forgotten_statement_is_not_quoted() -> None:
    cinema = "Ich gehe am Freitag ins Kino."
    assert said(cinema, COFFEE, "Vergiss das wieder.") == f"Sara sagte: «{cinema}»"
    assert said(COFFEE, cinema, "Vergiss das mit dem Kaffee.") == f"Sara sagte: «{cinema}»"
    assert said(COFFEE, cinema, "Bitte vergiss alles.") is None
    assert said("Vergiss nicht, dass ich am Freitag frei habe.") == (
        "Sara sagte: «Vergiss nicht, dass ich am Freitag frei habe.»"
    )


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


def test_each_speaker_gets_only_their_own_words() -> None:
    store = Store(":memory:")
    state = ConversationState(store, recognizer=None)

    def keep(person: Person, messages: list[dict[str, Any]]) -> None:
        keep_summary(store, person, messages)

    processor = PersonalContext(state, on_history_dropped=keep)

    async def push(_frame: Frame, _direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
        return None

    processor.push_frame = push  # type: ignore[method-assign,assignment]
    context = LLMContext()
    sara, alex = store.add_person("Sara", "owner"), store.add_person("Alex", "adult")

    def say(person: Person | None, text: str) -> None:
        state.person = person
        context.add_message({"role": "user", "content": text})
        asyncio.run(processor._handle_context(LLMContextFrame(context), FrameDirection.DOWNSTREAM))
        context.add_message({"role": "assistant", "content": WRONG})

    say(sara, COFFEE)
    say(None, "Ich trinke am liebsten Pfefferminztee.")
    say(alex, "Ich spiele am Montag Tennis.")
    say(sara, "Danke Pebbo")

    def quoted(person: Person) -> list[str]:
        return [m.text for m in store.memories(person.id, kind="summary", source=QUOTED_SUMMARY)]

    assert quoted(sara) == [f"Sara sagte: «{COFFEE}»"]
    assert quoted(alex) == ["Alex sagte: «Ich spiele am Montag Tennis.»"]
    assert not any("Pfefferminztee" in m.text or "Paris" in m.text for m in store.all_memories())
