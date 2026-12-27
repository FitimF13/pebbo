"""Where lists, tasks and plans are kept: with one person, and changed only as they were read."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest

from pebbo import lists
from pebbo.lists import EntryChanged, ListEntry, TooMany, entry_book
from pebbo.store import Person, Store


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with closing(Store(tmp_path / "home.db")) as home:
        yield home


@pytest.fixture
def sara(store: Store) -> Person:
    return store.add_person("Sara", "owner")


@pytest.fixture
def tom(store: Store) -> Person:
    return store.add_person("Tom", "adult")


def note(store: Store, person: Person, text: str, name: str = "") -> ListEntry:
    added, _known = entry_book(store).add(person, "task", name, [text], source="app", origin="", pairing="")
    return added[0]


def test_an_entry_is_changed_only_as_it_was_read(store: Store, sara: Person, tom: Person) -> None:
    book, seen = entry_book(store), note(store, sara, "Milch", "Einkauf")
    changed = book.change(sara, seen, text="Hafermilch", due_on=date(2027, 1, 15), origin="", pairing="")
    assert book.entries(sara.id) == [changed]
    assert changed.version != seen.version
    for person, entry in ((sara, seen), (tom, changed)):
        with pytest.raises(EntryChanged):
            book.change(person, entry, done=True, origin="", pairing="")
        with pytest.raises(EntryChanged):
            book.remove(person, entry, origin="", pairing="")
    assert book.entry(tom.id, changed.id) is None
    book.remove(sara, changed, origin="", pairing="")
    assert book.entries(sara.id) == []


def test_one_person_has_a_limited_number(
    store: Store, sara: Person, tom: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lists, "MAX_ENTRIES", 1)
    note(store, sara, "Milch")
    with pytest.raises(TooMany):
        note(store, sara, "Brot")
    note(store, tom, "Brot")


def test_a_voice_that_was_deleted_meanwhile_changes_nothing(store: Store, sara: Person) -> None:
    book = entry_book(store)
    entry = note(store, sara, "Milch", "Einkauf")
    store.reset_voice(sara.id)
    for change in (
        lambda: book.add(sara, "task", "", ["Neu"], source="voice", origin="voice", pairing=""),
        lambda: book.change(sara, entry, done=True, origin="voice", pairing=""),
        lambda: book.remove(sara, entry, origin="voice", pairing=""),
        lambda: book.remove(sara, entry, origin="phone:1", pairing="unknown"),
    ):
        with pytest.raises(LookupError):
            change()
    assert book.entries(sara.id) == [entry]


def test_entries_go_with_their_person_and_no_number_comes_back(
    store: Store, sara: Person, tom: Person
) -> None:
    old = note(store, tom, "Geheim")
    note(store, sara, "Milch")
    store.remove_person(tom.id)
    lena = store.add_person("Lena", "adult")
    assert lena.id != tom.id  # The number of a person is never given out again (decision 203).
    assert entry_book(store).entries(lena.id) == entry_book(store).entries(tom.id) == []
    assert note(store, lena, "Neu").id > old.id
    assert [entry.text for entry in entry_book(store).entries(sara.id)] == ["Milch"]


def test_a_database_from_before_opens_and_keeps_what_it_has(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    with closing(Store(path)) as before:
        person = before.add_person("Sara", "owner")
        before.add_memory(person.id, "fact", "Mag Tee")
    with closing(sqlite3.connect(path)) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'list_entries'").fetchone()
    with closing(Store(path)) as after:
        assert entry_book(after).entries(person.id) == []
        assert note(after, person, "Milch").text == "Milch"
        assert [m.text for m in after.facts(person.id)] == ["Mag Tee"]
