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
        # What the tool read out is in no later prompt, neither the conversation's nor the agent's.
        chat.write(then)
        for kind in ("answer", "decide"):
            told = [m["content"] for m in ollama.asked(kind)[-1]["messages"]]
            assert not any(reads in text or noted in text for text in told), told
    assert not any("Lampenöl" in context for context in knew)
    assert entry_book(chat.store).entries(chat.alex.id) == []


@pytest.mark.parametrize("language", ["de", "en"])
def test_a_missing_entry_never_puts_the_stored_list_name_in_a_prompt(
    monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    monkeypatch.setattr("pebbo.phones.local_addresses", lambda: ["192.0.2.20"])
    with fake_ollama(lambda _kind, _body: words("")) as ollama:
        chat = Chat(ollama, language)
        name = "Garden-Liste"
        book = entry_book(chat.store)
        book.add(chat.sara, "list", name, ["Tulips"], source="app", origin="", pairing="")
        asked = (
            "Lösch Basil von der Liste Garden" if language == "de" else "Remove Basil from the Garden list"
        )
        chat.write(asked, ("remove_entry", {"what": "Basil", "list": "Garden"}))
        assert name in chat.said
        chat.write("Danke" if language == "de" else "Thanks")
        for kind in ("answer", "decide"):
            prompt = str(ollama.asked(kind)[-1]["messages"])
            assert name not in prompt and asked in prompt
            assert ("Pebbo hat hier etwas" if language == "de" else "Pebbo said something") in prompt


@pytest.mark.parametrize("language", ["de", "en"])
def test_no_answer_of_a_list_tool_reaches_a_later_prompt(
    monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    """The entry was written on another screen, so only the tools' answers could tell it."""
    monkeypatch.setattr("pebbo.phones.local_addresses", lambda: ["192.0.2.20"])
    with fake_ollama(lambda _kind, _body: words("")) as ollama:
        chat = Chat(ollama, language)
        for name in ("Einkauf", "Werkstatt"):
            entries = ["Öl Quarzlibelle"]
            entry_book(chat.store).add(chat.sara, "list", name, entries, source="app", origin="", pairing="")
        for said, call in (
            ("Was steht auf der Liste?", ("show_entries", {})),
            ("Das Öl ist erledigt", ("finish_entry", {"what": "Öl"})),
            (
                "Das Öl von der Liste Einkauf ist erledigt",
                ("finish_entry", {"what": "Öl", "list": "Einkauf"}),
            ),
            ("Nimm Öl von der Liste Werkstatt", ("remove_entry", {"what": "Öl", "list": "Werkstatt"})),
        ):
            chat.write(said, call)
            assert "Quarzlibelle" in chat.said, (said, chat.said)
        chat.write("Danke")
        prompts = [str(body["messages"]) for kind in ("answer", "decide") for body in ollama.asked(kind)]
        assert not [prompt for prompt in prompts if "Quarzlibelle" in prompt]
        placeholder = (
            "Pebbo said something from" if language == "en" else "Pebbo hat hier etwas aus den Listen"
        )
        assert placeholder in prompts[-1]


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
