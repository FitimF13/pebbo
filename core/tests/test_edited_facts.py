"""A fact changed on a screen: only as it was shown there, and then the new value counts everywhere."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from clients import local_client
from fake_ollama import fake_ollama, words
from fastapi.testclient import TestClient
from test_kept_context import FOOTBALL, Chat, quote, used, withdrawn
from test_turn_speakers import Room, scene

from pebbo import phones
from pebbo.app import create_app
from pebbo.store import Memory, Person, Store
from pebbo.voice.assistant import context_for
from pebbo.voice.summary import edit_fact

OLD, NEW = "Trinkt Kaffee mit Zucker", "Trinkt Kaffee ohne Zucker"
GERMAN = ("Ich trinke meinen Kaffee mit viel Zucker.", OLD, NEW, "Wie trinke ich meinen Kaffee?")
ENGLISH = ("I live in Berne with my dog.", "Lives in Berne", "Lives in Basel", "Where do I live?")


class Screens:
    """The control centre and Sara's phone, which both change facts."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.sara, self.alex = store.add_person("Sara", "owner"), store.add_person("Alex", "adult")
        app = create_app(store=store)
        self.control = local_client(app)
        network = TestClient(app, client=("192.168.1.40", 50000))
        code = self.control.post("/api/control/phones/pairings", json={"person_id": self.sara.id})
        paired = network.post("/api/app/pair", json={"code": code.json()["code"], "name": "Testhandy"}).json()
        self.phone_id = paired["phone"]["id"]
        self.network, self.headers = network, {"Authorization": f"Bearer {paired['token']}"}
        assert network.get("/api/app/me", headers=self.headers).status_code == 200

    def shown(self, screen: str) -> list[dict[str, Any]]:
        if screen == "phone":
            shown = self.network.get("/api/app/memories", headers=self.headers).json()
        else:
            shown = self.control.get("/api/control/memories").json()
        assert isinstance(shown, list)
        return shown

    def change(self, screen: str, number: int, version: str, text: str) -> int:
        body = {"text": text, "version": version}
        if screen == "phone":
            return self.network.put(
                f"/api/app/memories/{number}", json=body, headers=self.headers
            ).status_code
        return self.control.patch(f"/api/control/memories/{number}", json=body).status_code


@pytest.fixture
def screens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Screens]:
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])
    with closing(Store(tmp_path / "home.db")) as store:
        yield Screens(store)


@pytest.mark.parametrize("screen", ["phone", "control centre"])
def test_a_fact_is_changed_only_as_it_was_shown(screens: Screens, screen: str) -> None:
    store, sara = screens.store, screens.sara
    fact = store.add_memory(sara.id, "fact", OLD)
    quote(store, sara, GERMAN[0])
    quote(store, sara, FOOTBALL)
    [shown] = [entry for entry in screens.shown(screen) if entry["kind"] == "fact"]

    assert screens.change(screen, fact.id, shown["version"], f" {NEW} ") == 204
    [now] = store.facts(sara.id)
    assert (now.text, now.id, now.source, now.created_at) == (NEW, fact.id, fact.source, fact.created_at)
    assert GERMAN[0] in withdrawn(store, sara) and used(store, sara).count("«") == 1

    # Whoever still sees the old one overwrites nothing, and gets the new state with the next look.
    assert screens.change(screen, fact.id, shown["version"], "Trinkt Tee") == 409
    [shown] = [entry for entry in screens.shown(screen) if entry["kind"] == "fact"]
    assert shown["text"] == NEW and store.facts(sara.id) == [now]
    assert screens.change(screen, fact.id, shown["version"], "  ") == 422
    store.delete_memory(fact.id)
    assert screens.change(screen, fact.id, shown["version"], "Trinkt Tee") == 404


@pytest.mark.parametrize("screen", ["phone", "control centre"])
def test_what_someone_said_word_for_word_is_not_rewritten(screens: Screens, screen: str) -> None:
    quote(screens.store, screens.sara, FOOTBALL)
    [shown] = screens.shown(screen)
    assert screens.change(screen, shown["id"], shown["version"], "Mein Bruder spielt Tennis.") == 422
    assert FOOTBALL in used(screens.store, screens.sara)


def test_a_phone_changes_only_what_belongs_to_its_person(screens: Screens) -> None:
    store = screens.store
    for owner in (screens.alex.id, None):
        fact = store.add_memory(owner, "fact", OLD)
        assert screens.change("phone", fact.id, fact.version, NEW) == 404
        assert store.memory_by_id(fact.id) == fact


def test_a_pairing_that_ends_meanwhile_changes_nothing(
    screens: Screens, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = screens.store
    fact = store.add_memory(screens.sara.id, "fact", OLD)
    read = store.memory_by_id

    def removed_right_after(number: int) -> Memory | None:
        found = read(number)
        store.remove_phone(screens.phone_id)
        return found

    monkeypatch.setattr(store, "memory_by_id", removed_right_after)
    assert screens.change("phone", fact.id, fact.version, NEW) == 401
    assert store.facts(screens.sara.id) == [fact]


def test_a_person_who_is_removed_meanwhile_is_not_told_of_a_change(
    screens: Screens, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fact went together with its person and the pairing. The phone has to hear about the pairing."""
    store = screens.store
    fact = store.add_memory(screens.sara.id, "fact", OLD)
    read = store.memory_by_id

    def removed_right_after(number: int) -> Memory | None:
        found = read(number)
        store.remove_person(screens.sara.id)
        return found

    monkeypatch.setattr(store, "memory_by_id", removed_right_after)
    assert screens.change("phone", fact.id, fact.version, NEW) == 401


def test_the_new_value_counts_after_a_restart_with_the_old_quote_still_there(
    screens: Screens, tmp_path: Path
) -> None:
    store, sara = screens.store, screens.sara
    fact = store.add_memory(sara.id, "fact", OLD)
    quote(store, sara, GERMAN[0])
    with closing(Store(tmp_path / "home.db")) as restarted:
        # What a screen showed before the restart can still be changed after it.
        [again] = restarted.facts(sara.id)
        assert again.version == fact.version
        edit_fact(restarted, again, NEW)
    with closing(Store(tmp_path / "home.db")) as restarted:
        prompt = context_for(restarted, restarted.person(sara.id))
        assert NEW in prompt and OLD not in prompt and GERMAN[0] not in prompt
        assert GERMAN[0] in withdrawn(restarted, sara)


@pytest.mark.parametrize(("told", "old", "new", "question"), [GERMAN, ENGLISH])
def test_a_running_chat_goes_on_with_the_new_value(
    monkeypatch: pytest.MonkeyPatch, told: str, old: str, new: str, question: str
) -> None:
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])
    with fake_ollama(lambda _kind, _body: words("")) as ollama:
        chat = Chat(ollama)
        fact = chat.store.add_memory(chat.sara.id, "fact", old)
        chat.answer = "Schön!"
        chat.write("Mein Hund heisst Bello.")
        chat.write(told)
        chat.answer = f"Ich weiss: {old}"
        chat.write(question)
        body = {"text": new, "version": fact.version}
        path = f"/api/app/memories/{fact.id}"
        assert chat.client.put(path, json=body, headers=chat.headers).status_code == 204

        prompt = chat.write(question)
        assert new in prompt and old not in prompt
        for kind in ("answer", "decide"):
            seen = str(ollama.asked(kind)[-1]["messages"])
            assert new in seen and old not in seen and told not in seen
            # Everything else that was said stays.
            assert "Bello" in seen


def said(room: Room) -> list[str]:
    return [str(m["content"]) for m in room.context.get_messages() if isinstance(m, dict)]


def edited(room: Room, person: Person, old: str, new: str) -> None:
    [fact] = [fact for fact in room.store.facts(person.id) if fact.text == old]
    edit_fact(room.store, fact, new)


@pytest.mark.parametrize("goes_on", [True, False], ids=["another turn", "the end"])
@pytest.mark.parametrize(("told", "old", "new", "question"), [GERMAN, ENGLISH])
def test_a_running_conversation_drops_the_old_value(
    told: str, old: str, new: str, question: str, goes_on: bool
) -> None:
    async def play(room: Room) -> None:
        room.store.add_memory(room.sara.id, "fact", old)
        await room.turn(room.sara.id, FOOTBALL)
        await room.turn(room.sara.id, told)
        edited(room, room.sara, old, new)
        if goes_on:
            await room.turn(room.sara.id, question)
            assert told not in said(room) and FOOTBALL in said(room)
            seen = str(room.sent[-1].get_messages())
            assert new in seen and old not in seen and told not in seen
        room.end()

    room = scene(play)
    [kept] = room.quotes(room.sara)
    assert FOOTBALL in kept and told not in kept


def test_what_is_said_after_the_change_stays() -> None:
    """Also what someone else changed about themselves leaves this conversation alone."""

    async def play(room: Room) -> None:
        for person in (room.sara, room.alex):
            room.store.add_memory(person.id, "fact", OLD)
        await room.turn(room.sara.id, FOOTBALL)
        edited(room, room.sara, OLD, NEW)
        await room.turn(room.sara.id, GERMAN[0])
        edited(room, room.alex, OLD, NEW)
        await room.turn(room.sara.id, "Mein Hund heisst Bello.")
        assert GERMAN[0] in said(room)
        room.end()

    room = scene(play)
    assert GERMAN[0] in room.quotes(room.sara)[0]


def test_an_edit_that_was_not_stored_is_told_to_nobody(
    screens: Screens, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, sara = screens.store, screens.sara
    fact = store.add_memory(sara.id, "fact", OLD)
    database = store._db

    class FullDisk:
        """The database, whose commit fails and takes everything back."""

        def __getattr__(self, name: str) -> Any:
            return getattr(database, name)

        def __enter__(self) -> None:
            database.__enter__()

        def __exit__(self, *_error: object) -> None:
            database.rollback()
            raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as patched:
        patched.setattr(store, "_db", FullDisk())
        with pytest.raises(sqlite3.OperationalError):
            edit_fact(store, fact, NEW)
    assert store.facts(sara.id) == [fact]
    assert store.edits_since(0, {sara.id}) == (0, [])
    edit_fact(store, fact, NEW)
    assert [edit.new for edit in store.edits_since(0, {sara.id})[1]] == [NEW]


def test_an_edit_is_told_once_and_only_to_whom_it_concerns(screens: Screens) -> None:
    store, sara, alex = screens.store, screens.sara, screens.alex
    facts = [store.add_memory(owner, "fact", OLD) for owner in (sara.id, alex.id, None)]
    for fact in facts:
        edit_fact(store, fact, NEW)
    edit_fact(store, store.facts(sara.id)[0], NEW)  # Nothing new.
    latest, edits = store.edits_since(0, {sara.id})
    assert [edit.person_id for edit in edits] == [sara.id, None]
    assert store.edits_since(latest, {sara.id}) == (latest, [])
