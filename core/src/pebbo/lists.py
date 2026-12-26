"""A person's own lists, tasks and plans, in a table of the instance database (decision 182).

Every entry belongs to exactly one person and goes with them. Nobody else gets to see that it
exists, and it is in no prompt: a tool reads it out when its person asks (``pebbo.tools.lists``),
and their paired phone shows it (``pebbo.lists_api``).

What changes an entry names it as it was read. If it reads differently by now, nothing happens.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import threading
import time
import weakref
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Literal, get_args

from pebbo.store import Person, Store
from pebbo.tools.corrections import same_text

EntryKind = Literal["list", "task", "plan"]
KINDS: tuple[EntryKind, ...] = get_args(EntryKind)
MAX_TEXT = 300
MAX_NAME = 60
# How many entries one person can have, the done ones included.
MAX_ENTRIES = 500

# The numbers are never given out twice, so an entry someone saw never turns into another one.
SCHEMA = """
CREATE TABLE IF NOT EXISTS list_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('list', 'task', 'plan')),
    list_name TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    due_on TEXT,
    done_at REAL,
    source TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS list_entries_person ON list_entries (person_id);
"""

_ARTICLE = re.compile(
    r"^(?:(?:auf|in|on|to)\s+)?(?:(?:der|die|das|den|dem|meine?[rnm]?|the|my|a|an|eine?[rnm]?)\s+)+",
    re.IGNORECASE,
)
# Hyphens and quotation marks are no part of a name.
_WORD = re.compile(r"[\w'’]+|[^\s\w«»\"„“”‚‘-]")
_CALLED_LIST = re.compile(r"(?<=\w)(?:s?[\s-]*liste|s?[\s-]+list)$")

# What people call the tasks and plans that stand on no list of their own, and the one key for it.
_NAMELESS: dict[str, tuple[str, EntryKind]] = {
    **dict.fromkeys(
        ("aufgabe", "aufgaben", "task", "tasklist", "to do", "todo", "todolist"), ("aufgaben", "task")
    ),
    **dict.fromkeys(("plan", "pläne"), ("pläne", "plan")),
}


class EntryChanged(LookupError):
    """The entry is not the one that was read any more, or it is gone."""


class TooMany(ValueError):
    """The person has as many entries as Pebbo keeps for one."""


@dataclass(frozen=True)
class ListEntry:
    id: int
    person_id: int
    kind: EntryKind
    # Which list or plan it stands on. A task needs none.
    list_name: str
    text: str
    # The local day it is due, if it has one. Pebbo reminds nobody of it.
    due_on: date | None
    done_at: float | None
    # Where it was asked for: "voice" or "app".
    source: str
    created_at: float

    @property
    def done(self) -> bool:
        return self.done_at is not None

    @property
    def version(self) -> str:
        """Binds a change on a screen to the entry as it was shown there."""
        return hashlib.sha256(repr(self).encode()).hexdigest()


@dataclass(frozen=True)
class EntryView:
    """The speaker's entries when the turn began, before any model or consent check."""

    # As they were when the turn began, with the voice epoch that authorised it.
    person: Person
    entries: tuple[ListEntry, ...]


def cleaned(text: str, longest: int = MAX_TEXT) -> str:
    """A text the way it is stored, or ``""`` if nothing is left. Raises ``ValueError`` if it is too long."""
    text = " ".join(text.split())
    if len(text) > longest:
        raise ValueError("This text is too long.")
    return text


def shown_name(name: str) -> str:
    """The name of a list without the words in front of it: "auf meine Einkaufsliste"."""
    name = _ARTICLE.sub("", " ".join(name.split())).strip(" .,!?\"'«»")
    return name[:1].upper() + name[1:]


def list_key(name: str) -> str:
    """What two names of the same list have in common: "Einkaufsliste", "die Einkauf-Liste" and "Einkauf".

    Everything that looks for a list by its name compares these, and :func:`stands_on` says what is on it.
    """
    name = shown_name(" ".join(words_of(name)))
    key = _CALLED_LIST.sub("", name.casefold())
    # "Fitness" and "Fitnessliste" lose a different number of them on the way here.
    key = key.rstrip("s") or key
    return _NAMELESS[key][0] if key in _NAMELESS else key


def words_of(text: str) -> list[str]:
    return _WORD.findall(text)


def nameless_kind(name: str) -> EntryKind | None:
    """The kind whose entries without a list are meant: "Aufgabenliste", "my to-do list", "Pläne"."""
    return _NAMELESS.get(list_key(name), ("", None))[1]


def stands_on(entry: ListEntry, name: str) -> bool:
    """Whether the entry is on the list of this name. On the "Aufgabenliste" are the tasks without a list,
    and what an older Pebbo kept on a list with such a name."""
    if entry.list_name:
        return list_key(entry.list_name) == list_key(name)
    # A list entry without a list is shown with the tasks.
    return nameless_kind(name) == ("task" if entry.kind == "list" else entry.kind)


class EntryBook:
    """Thread-safe access to the entries. Every call names the person whose entries it is about."""

    def __init__(self, store: Store) -> None:
        self._db, self._lock = store.extension(SCHEMA)
        # Not the store itself: ``_books`` must not keep a closed store alive.
        self._store = weakref.ref(store)

    def entries(self, person_id: int) -> list[ListEntry]:
        """All entries of one person, in the order they were made."""
        with self._lock:
            return self._entries(person_id)

    def all_texts(self) -> list[str]:
        """What stands on anyone's lists, to recognise a private question (``pebbo.providers``).
        It is only compared and goes to no model, screen or log."""
        with self._lock:
            rows = self._db.execute("SELECT DISTINCT list_name, text FROM list_entries").fetchall()
        return [text for row in rows for text in (row["list_name"], row["text"]) if text]

    def view(self, person: Person) -> EntryView:
        return EntryView(person, tuple(self.entries(person.id)))

    def entry(self, person_id: int, entry_id: int) -> ListEntry | None:
        """This entry if it is this person's. Somebody else's looks the same as none."""
        with self._lock:
            return self._entry(person_id, entry_id)

    def add(
        self,
        person: Person,
        kind: EntryKind,
        name: str,
        texts: Sequence[str],
        due_on: date | None = None,
        *,
        source: str,
        origin: str,
        pairing: str,
    ) -> tuple[list[ListEntry], list[ListEntry]]:
        """Add entries, all or none. Returns the new ones and those that already stood there open.

        A list is found again under any of its names, see :func:`list_key`. The "Aufgabenliste" is no list
        of its own but the tasks without one. Raises ``LookupError`` if the voice or the pairing that
        asked for it is gone.
        """
        added: list[ListEntry] = []
        known: list[ListEntry] = []
        name = cleaned(shown_name(name), MAX_NAME)
        if (nameless := nameless_kind(name)) is not None:
            kind, name = nameless, ""
        with self._lock, self._db:
            self._asked_by(person, origin, pairing)
            present = self._entries(person.id)
            same_list = [
                e
                for e in present
                if (
                    list_key(e.list_name) == list_key(name)
                    if name
                    else (e.kind == kind and not e.list_name) or nameless_kind(e.list_name) == kind
                )
            ]
            if name and same_list:
                # One list has one name and one kind, whatever the next sentence calls it.
                kind, name = same_list[-1].kind, same_list[-1].list_name
            for text in map(cleaned, texts):
                if not text:
                    continue
                again = next((e for e in (*same_list, *added) if _same_task(e, text, due_on)), None)
                if again is not None:
                    known.append(again)
                    continue
                if len(present) + len(added) >= MAX_ENTRIES:
                    raise TooMany
                now = time.time()
                cursor = self._db.execute(
                    "INSERT INTO list_entries (person_id, kind, list_name, text, due_on, source, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (person.id, kind, name, text, due_on.isoformat() if due_on else None, source, now),
                )
                number = int(cursor.lastrowid or 0)
                added.append(ListEntry(number, person.id, kind, name, text, due_on, None, source, now))
        return added, known

    def change(
        self,
        person: Person,
        seen: ListEntry,
        *,
        text: str | None = None,
        due_on: date | Literal["keep"] | None = "keep",
        done: bool | None = None,
        origin: str,
        pairing: str,
    ) -> ListEntry:
        """Change an entry that still reads as ``seen``. What is left out stays.

        Raises :class:`EntryChanged` if it does not, and ``LookupError`` like :meth:`add`.
        """
        changed = seen
        if text is not None:
            changed = replace(changed, text=cleaned(text))
            if not changed.text:
                raise ValueError("An entry needs text.")
        if due_on != "keep":
            changed = replace(changed, due_on=due_on)
        if done is not None and done != seen.done:
            changed = replace(changed, done_at=time.time() if done else None)
        with self._lock, self._db:
            self._still(person, seen, origin, pairing)
            due = changed.due_on.isoformat() if changed.due_on else None
            self._db.execute(
                "UPDATE list_entries SET text = ?, due_on = ?, done_at = ? WHERE id = ? AND person_id = ?",
                (changed.text, due, changed.done_at, seen.id, person.id),
            )
        return changed

    def remove(self, person: Person, seen: ListEntry, *, origin: str, pairing: str) -> None:
        """Remove an entry that still reads as ``seen``. Raises like :meth:`change`."""
        with self._lock, self._db:
            self._still(person, seen, origin, pairing)
            self._db.execute("DELETE FROM list_entries WHERE id = ? AND person_id = ?", (seen.id, person.id))

    def _asked_by(self, person: Person, origin: str, pairing: str) -> None:
        """Take the write lock and check that whoever asked still may. Both hold until the commit."""
        store = self._store()
        if store is None:
            raise LookupError("The database is closed.")
        self._db.execute("BEGIN IMMEDIATE")
        store.check_asker_locked(person, origin, pairing)

    def _still(self, person: Person, seen: ListEntry, origin: str, pairing: str) -> None:
        self._asked_by(person, origin, pairing)
        if self._entry(person.id, seen.id) != seen:
            raise EntryChanged

    def _entry(self, person_id: int, entry_id: int) -> ListEntry | None:
        row = self._db.execute(
            "SELECT * FROM list_entries WHERE id = ? AND person_id = ?", (entry_id, person_id)
        ).fetchone()
        return _read(row) if row else None

    def _entries(self, person_id: int) -> list[ListEntry]:
        rows = self._db.execute("SELECT * FROM list_entries WHERE person_id = ? ORDER BY id", (person_id,))
        return [_read(row) for row in rows]


def _same_task(entry: ListEntry, text: str, due_on: date | None) -> bool:
    """Whether an open entry already says this. The same task for another day is another one."""
    return not entry.done and same_text(entry.text, text) and due_on in (None, entry.due_on)


def _read(row: sqlite3.Row) -> ListEntry:
    return ListEntry(
        id=row["id"],
        person_id=row["person_id"],
        kind=row["kind"],
        list_name=row["list_name"],
        text=row["text"],
        due_on=date.fromisoformat(row["due_on"]) if row["due_on"] else None,
        done_at=row["done_at"],
        source=row["source"],
        created_at=row["created_at"],
    )


_books: weakref.WeakKeyDictionary[Store, EntryBook] = weakref.WeakKeyDictionary()
_books_lock = threading.Lock()


def entry_book(store: Store) -> EntryBook:
    """The entries of this database. The table is created on first use."""
    with _books_lock:
        book = _books.get(store)
        if book is None:
            book = _books[store] = EntryBook(store)
        return book
