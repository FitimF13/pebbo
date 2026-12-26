"""Lists in whole conversations: the phone's chat with a scripted model, the voice with synthetic audio."""

from __future__ import annotations

import pytest
from fake_ollama import fake_ollama, words
from test_kept_context import Chat
from test_turn_speakers import GUEST, Decisions, Room, decisions, scene

from pebbo.lists import entry_book

__all__ = ["decisions"]


@pytest.mark.parametrize(
    ("language", "add", "name", "ask", "noted", "reads", "then"),
    [
        (
            "de",
            "Schreib Lampenöl auf meine Einkaufsliste.",
            "Einkaufsliste",
            "Was steht auf meiner Einkaufsliste?",
            "Notiert auf der Liste «Einkaufsliste»: Lampenöl.",
            "Liste «Einkaufsliste»: Lampenöl.",
            "Wie geht es dir?",
        ),
        (
            "en",
            "Put Lampenöl on my shopping list.",
            "shopping list",
            "What is on my shopping list?",
            "Noted on the list «Shopping list»: Lampenöl.",
            "List «Shopping list»: Lampenöl.",
            "How are you?",
        ),
    ],
)
def test_the_chat_reads_a_list_only_when_asked(
    monkeypatch: pytest.MonkeyPatch,
    language: str,
    add: str,
    name: str,
    ask: str,
    noted: str,
    reads: str,
    then: str,
) -> None:
    monkeypatch.setattr("pebbo.phones.local_addresses", lambda: ["192.0.2.20"])
    with fake_ollama(lambda _kind, _body: words("")) as ollama:
        chat = Chat(ollama, language)
        knew = [chat.write(add, ("add_entry", {"entries": ["Lampenöl"], "kind": "list", "list": name}))]
        assert noted in chat.said
        # The model does not know the list, so what it makes up about it is not said.
        chat.answer = "Deine Liste ist leer, frag morgen wieder."
        knew.append(chat.write(ask, ("show_entries", {"list": name})))
        assert chat.said == reads
        chat.answer = "Gut!"
        knew.append(chat.write(then))
        assert chat.said == "Gut!"
    assert not any("Lampenöl" in context for context in knew)
    assert entry_book(chat.store).entries(chat.alex.id) == []


@pytest.mark.parametrize(
    ("language", "add", "asks"),
    [
        ("de", "Schreib Lampenöl auf die Liste.", "Auf welche Liste soll das?"),
        ("en", "Put Lampenöl on the list.", "Which list should that go on?"),
    ],
)
def test_the_question_for_the_list_replaces_the_answer(
    monkeypatch: pytest.MonkeyPatch, language: str, add: str, asks: str
) -> None:
    monkeypatch.setattr("pebbo.phones.local_addresses", lambda: ["192.0.2.20"])
    with fake_ollama(lambda _kind, _body: words("")) as ollama:
        chat = Chat(ollama, language)
        chat.write(add, ("add_entry", {"entries": ["Lampenöl"], "kind": "list", "list": ""}))
        assert chat.said == asks
        assert entry_book(chat.store).entries(chat.sara.id) == []


def test_a_list_belongs_to_the_voice_that_asks(decisions: Decisions) -> None:
    show = [("show_entries", {"list": "Einkauf"})]
    heard: dict[str, list[str]] = {}

    async def play(room: Room) -> None:
        add = [("add_entry", {"entries": ["Lampenöl"], "kind": "list", "list": "Einkauf"})]
        await room.ask(room.sara.id, "Schreib Lampenöl auf die Einkaufsliste", add)
        heard["sara"] = await room.ask(room.sara.id, "Was steht auf der Einkaufsliste?", show)
        heard["alex"] = await room.ask(room.alex.id, "Und was steht auf meiner Einkaufsliste?", show)
        heard["guest"] = await room.ask(GUEST, "Was steht auf der Einkaufsliste?", show)
        room.voices.unclear.add(room.sara.id)
        take = [("remove_entry", {"what": "Lampenöl"})]
        heard["unsure"] = await room.ask(room.sara.id, "Nimm Lampenöl von der Einkaufsliste", take)

    room = scene(play, decisions)
    assert "Lampenöl" in " ".join(heard["sara"])
    for other in ("alex", "guest", "unsure"):
        assert heard[other] and "Lampenöl" not in " ".join(heard[other]), (other, heard[other])
    assert [e.text for e in entry_book(room.store).entries(room.sara.id)] == ["Lampenöl"]
