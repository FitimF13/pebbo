"""Pebbo's local calendar and its read-only subscriptions, in tables of the instance database.

Every event belongs to a person or, with ``person_id`` ``None``, to the household. Events
from a subscription (an ICS address the owner entered) are replaced on every sync.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import weakref
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from datetime import time as wall_time
from zoneinfo import ZoneInfo

from pebbo import clock, row_ids
from pebbo.calendars.ics import IcsEvent, occurrences
from pebbo.calendars.times import spoken_time
from pebbo.languages import Phrase
from pebbo.store import Person, Store

SCHEMA = """
CREATE TABLE IF NOT EXISTS calendar_sources (
    id INTEGER PRIMARY KEY,
    person_id INTEGER REFERENCES people(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    host TEXT NOT NULL,
    external INTEGER NOT NULL,
    allow_external INTEGER NOT NULL DEFAULT 0,
    last_synced_at REAL,
    last_error TEXT,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS calendar_events (
    id INTEGER PRIMARY KEY,
    person_id INTEGER REFERENCES people(id) ON DELETE CASCADE,
    source_id INTEGER REFERENCES calendar_sources(id) ON DELETE CASCADE,
    uid TEXT NOT NULL,
    title TEXT NOT NULL,
    starts_at REAL NOT NULL,
    ends_at REAL,
    all_day INTEGER NOT NULL DEFAULT 0,
    time_zone TEXT,
    rrule TEXT,
    exdates TEXT NOT NULL DEFAULT '[]',
    nominal_days INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS calendar_events_start ON calendar_events (starts_at);
"""


def add_missing_columns(db: sqlite3.Connection) -> None:
    """Older subscriptions acquire nominal durations on the next successful sync."""
    if not any(row[1] == "nominal_days" for row in db.execute("PRAGMA table_info(calendar_events)")):
        db.execute("ALTER TABLE calendar_events ADD COLUMN nominal_days INTEGER NOT NULL DEFAULT 0")


@dataclass(frozen=True)
class CalendarEvent:
    id: int
    person_id: int | None
    source_id: int | None
    uid: str
    title: str
    starts_at: float
    ends_at: float | None
    all_day: bool
    time_zone: str | None
    rrule: str | None
    exdates: tuple[float, ...]
    nominal_days: int
    created_at: float

    @property
    def version(self) -> str:
        """Bind the control centre's confirmation to the local row it displayed."""
        return hashlib.sha256(repr(self).encode()).hexdigest()

    def begun(self, now: datetime) -> bool:
        """Whether it is too late to cancel it. One for whole days has begun once its first day is over."""
        since = _midnight(now) if self.all_day else now
        return self.starts_at < since.timestamp()


@dataclass(frozen=True)
class Occurrence:
    """One appointment on the calendar: an event, or one repetition of a recurring event."""

    event: CalendarEvent
    start: datetime
    end: datetime | None

    @property
    def all_day(self) -> bool:
        return self.event.all_day

    @property
    def title(self) -> str:
        return self.event.title


@dataclass(frozen=True)
class CalendarView:
    """The speaker's calendar when the turn began, before any model or consent check."""

    reference: datetime
    # As they were when the turn began, with the voice epoch that authorised it.
    person: Person
    # Defer decoding until a cancellation actually names an event.
    rows: tuple[sqlite3.Row, ...]

    def named(self, title: str) -> tuple[CalendarEvent, ...]:
        key = " ".join(title.split()).casefold()
        return tuple(_event(row) for row in self.rows if " ".join(row["title"].split()).casefold() == key)


@dataclass(frozen=True)
class CalendarSource:
    id: int
    created_at: float
    person_id: int | None
    name: str
    url: str
    host: str
    # Whether the host is outside the home network. Such hosts need the owner's permission.
    external: bool
    allow_external: bool
    last_synced_at: float | None
    last_error: str | None
    # The address is stored encrypted, because a private calendar link contains a secret. Locked
    # means it cannot be read, for example because the instance's key is missing; ``url`` is empty then.
    locked: bool = False


class CalendarBook:
    """Thread-safe access to the calendar tables."""

    def __init__(self, store: Store) -> None:
        self._db, self._lock = store.extension(SCHEMA)
        with self._lock, self._db:
            add_missing_columns(self._db)
        # Not the store itself: ``_books`` must not keep a closed store alive.
        self._vault = store.vault
        self._store = weakref.ref(store)

    # Events ---------------------------------------------------------------

    def add_event(
        self,
        person_id: int | None,
        title: str,
        start: datetime,
        end: datetime | None = None,
        *,
        all_day: bool = False,
        uid: str = "",
        rrule: str | None = None,
        exdates: tuple[datetime, ...] = (),
        source_id: int | None = None,
        asker: Person | None = None,
        origin: str = "",
        pairing: str = "",
    ) -> CalendarEvent:
        """Store an event. With ``asker``, raises ``LookupError`` if the voice or the pairing that
        asked for it is gone."""
        title = " ".join(title.split())
        if not title:
            raise ValueError("An event needs a title.")
        zone = getattr(start.tzinfo, "key", None)
        with self._lock, self._db:
            if asker is not None:
                self._db.execute("BEGIN IMMEDIATE")
                if (store := self._store()) is None:
                    raise LookupError("The store is closed.")
                store.check_asker_locked(asker, origin, pairing)
            cursor = self._db.execute(
                "INSERT INTO calendar_events (person_id, source_id, uid, title, starts_at, ends_at, all_day, "
                "time_zone, rrule, exdates, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    person_id,
                    source_id,
                    uid or f"pebbo-{time.time_ns()}",
                    title,
                    start.timestamp(),
                    end.timestamp() if end else None,
                    int(all_day),
                    zone,
                    rrule,
                    json.dumps([moment.timestamp() for moment in exdates]),
                    time.time(),
                ),
            )
        event = self.event(int(cursor.lastrowid or 0))
        if event is None:
            raise RuntimeError("The new event could not be read back.")
        return event

    def event(self, event_id: int) -> CalendarEvent | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM calendar_events WHERE id = ?", (event_id,)).fetchone()
        return _event(row) if row else None

    def delete_event(self, event_id: int, *, version: str | None = None) -> bool:
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            row = self._db.execute("SELECT * FROM calendar_events WHERE id = ?", (event_id,)).fetchone()
            if row is None or row["source_id"] is not None:
                return False
            event = _event(row)
            return (version is None or event.version == version) and self._delete_local(event)

    def _delete_local(self, event: CalendarEvent) -> bool:
        """Called under the write lock after checking the exact row and the caller's access."""
        deleted = self._db.execute(
            "DELETE FROM calendar_events WHERE id = ? AND uid = ? AND source_id IS NULL AND person_id IS ?",
            (event.id, event.uid, event.person_id),
        )
        if (
            deleted.rowcount != 1
            or self._db.execute("SELECT 1 FROM calendar_events WHERE id = ?", (event.id,)).fetchone()
        ):
            self._db.rollback()
            return False
        return True

    def view(self, person: Person) -> CalendarView:
        with self._lock:
            return self._view(person)

    def _view(self, person: Person) -> CalendarView:
        now = clock.now()
        today = _midnight(now).timestamp()
        # What still runs can be the one that was meant, whenever it began. What has ended cannot.
        # Without a known end, everything that starts today counts.
        rows = self._db.execute(
            "SELECT * FROM calendar_events WHERE (person_id = ? OR person_id IS NULL) "
            "AND (rrule IS NOT NULL OR ends_at > ? "
            "OR (starts_at >= ? AND (ends_at IS NULL OR ends_at <= starts_at))) ORDER BY id",
            (person.id, now.timestamp(), today),
        )
        return CalendarView(now, person, tuple(rows))

    def cancel_event(self, seen: CalendarView, event: CalendarEvent, *, origin: str, pairing: str) -> bool:
        """Keep the selection valid through the delete, including when SQLite reuses an id.

        Raises ``LookupError`` if the voice or the pairing that asked for it is gone.
        """
        candidates = seen.named(event.title)
        store = self._store()
        if store is None or event not in candidates or event.source_id is not None or event.rrule:
            return False
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            store.check_asker_locked(seen.person, origin, pairing)
            current = self._view(seen.person)
            if (
                current.named(event.title) != candidates
                or current.reference.date() != seen.reference.date()
                or event.begun(current.reference)
            ):
                return False
            return self._delete_local(event)

    def events(self, person_ids: tuple[int | None, ...] | None = None) -> list[CalendarEvent]:
        """All events, or those of some people (``None`` in the tuple means the household)."""
        query = "SELECT * FROM calendar_events"
        values: list[object] = []
        if person_ids is not None:
            people = [pid for pid in person_ids if pid is not None]
            clauses = ["person_id IS NULL"] if None in person_ids else []
            if people:
                clauses.append(f"person_id IN ({', '.join('?' for _ in people)})")
                values.extend(people)
            query += " WHERE " + (" OR ".join(clauses) or "0")
        with self._lock:
            rows = self._db.execute(query + " ORDER BY starts_at", values).fetchall()
        return [_event(row) for row in rows]

    def occurrences(
        self, start: datetime, end: datetime, person_ids: tuple[int | None, ...] | None = None
    ) -> list[Occurrence]:
        """Appointments overlapping ``[start, end)``, in order."""
        return self.expand(self.events(person_ids), start, end)

    @staticmethod
    def expand(
        events: Iterable[CalendarEvent], start: datetime, end: datetime, *, require_complete: bool = False
    ) -> list[Occurrence]:
        zone = start.tzinfo or clock.timezone()
        found: list[Occurrence] = []
        for event in events:
            found.extend(_occurrences(event, start, end, zone, require_complete=require_complete))
        return sorted(found, key=lambda o: (not o.all_day, o.start.timestamp()))

    def replace_source_events(self, source: CalendarSource, events: list[IcsEvent]) -> int:
        """Swap the events of a subscription for freshly read ones."""
        rows = [
            (
                source.person_id,
                source.id,
                event.uid,
                event.title,
                event.start.timestamp(),
                event.end.timestamp() if event.end else None,
                int(event.all_day),
                getattr(event.start.tzinfo, "key", None),
                event.rrule,
                json.dumps([moment.timestamp() for moment in event.exdates]),
                event.nominal_days,
                time.time(),
            )
            for event in events
        ]
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            self._require_source(source)
            self._db.execute("DELETE FROM calendar_events WHERE source_id = ?", (source.id,))
            self._db.executemany(
                "INSERT INTO calendar_events (person_id, source_id, uid, title, starts_at, ends_at, all_day, "
                "time_zone, rrule, exdates, nominal_days, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            self._db.execute(
                "UPDATE calendar_sources SET last_synced_at = ?, last_error = NULL WHERE id = ?",
                (time.time(), source.id),
            )
        return len(rows)

    # Subscriptions ----------------------------------------------------------

    def add_source(
        self, person_id: int | None, name: str, url: str, host: str, *, external: bool
    ) -> CalendarSource:
        """Add a subscription. Raises ``VaultError`` if its address cannot be stored safely."""
        with self._vault.writing() as seal:
            cursor = self._db.execute(
                "INSERT INTO calendar_sources (id, person_id, name, url, host, external, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    row_ids.next_number(self._db, "calendar_sources"),
                    person_id,
                    name.strip() or host,
                    seal(url),
                    host,
                    int(external),
                    time.time(),
                ),
            )
        source = self.source(int(cursor.lastrowid or 0))
        if source is None:
            raise RuntimeError("The new calendar source could not be read back.")
        return source

    def source(self, source_id: int) -> CalendarSource | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM calendar_sources WHERE id = ?", (source_id,)).fetchone()
        return self._source(row) if row else None

    def sources(self) -> list[CalendarSource]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM calendar_sources ORDER BY id").fetchall()
        return [self._source(row) for row in rows]

    def allow_external(self, source_id: int, allowed: bool) -> None:
        with self._lock, self._db:
            self._db.execute(
                "UPDATE calendar_sources SET allow_external = ? WHERE id = ?", (int(allowed), source_id)
            )

    def _require_source(self, source: CalendarSource) -> None:
        """Under the store lock. A deleted subscription's number can be reused."""
        row = self._db.execute(
            "SELECT * FROM calendar_sources WHERE id = ? AND created_at = ?",
            (source.id, source.created_at),
        ).fetchone()
        if row is None:
            raise PermissionError("Diesen Kalender gibt es nicht mehr.")
        current = self._source(row)
        if (current.external and not current.allow_external) or (
            current.person_id,
            current.url,
            current.host,
            current.external,
            current.locked,
        ) != (source.person_id, source.url, source.host, source.external, source.locked):
            raise PermissionError("Externer Host nicht freigegeben.")

    def check_source(self, source: CalendarSource) -> None:
        with self._lock:
            self._require_source(source)

    def sync_failed(self, source: CalendarSource, error: str) -> None:
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            self._require_source(source)
            self._db.execute("UPDATE calendar_sources SET last_error = ? WHERE id = ?", (error, source.id))

    def delete_source(self, source_id: int) -> bool:
        with self._lock, self._db:
            return self._db.execute("DELETE FROM calendar_sources WHERE id = ?", (source_id,)).rowcount > 0

    def _source(self, row: sqlite3.Row) -> CalendarSource:
        url, locked = self._vault.read(row["url"])
        return CalendarSource(
            id=row["id"],
            created_at=row["created_at"],
            person_id=row["person_id"],
            name=row["name"],
            url=url,
            host=row["host"],
            external=bool(row["external"]),
            allow_external=bool(row["allow_external"]),
            last_synced_at=row["last_synced_at"],
            last_error=row["last_error"],
            locked=locked,
        )


def _midnight(moment: datetime) -> datetime:
    return datetime.combine(moment.date(), wall_time(), moment.tzinfo)


def _occurrences(
    event: CalendarEvent, start: datetime, end: datetime, zone: tzinfo, *, require_complete: bool = False
) -> list[Occurrence]:
    """Keep stored instants for single appointments and civil starts for a series."""
    lower, upper = start.timestamp(), end.timestamp()
    finish = event.ends_at
    if not event.rrule:
        if event.starts_at >= upper:
            return []
        if finish is None or finish <= event.starts_at:
            if event.starts_at < lower:
                return []
        elif finish <= lower:
            return []
        begins = datetime.fromtimestamp(event.starts_at, zone)
        ends = datetime.fromtimestamp(finish, zone) if finish is not None else None
        return [Occurrence(event, begins, ends)]

    event_zone = _zone(event.time_zone)
    first = datetime.fromtimestamp(event.starts_at, event_zone)
    skipped = tuple(datetime.fromtimestamp(stamp, event_zone) for stamp in event.exdates)
    days = timedelta(days=event.nominal_days)
    if event.all_day and finish is not None:
        days = datetime.fromtimestamp(finish, event_zone).date() - first.date()
    after_days = (first + days).timestamp() if days else event.starts_at
    elapsed = timedelta(seconds=finish - after_days) if finish is not None else timedelta()
    # Reverse the two parts of the duration to include starts before the window.
    earliest = start.astimezone(UTC) - elapsed
    if days:
        earliest = earliest.astimezone(event_zone) - days
    found = []
    for moment in occurrences(
        first,
        event.rrule,
        earliest,
        end.astimezone(UTC),
        exdates=skipped,
        require_complete=require_complete,
    ):
        shifted = moment + days if days else moment
        until = (shifted.astimezone(UTC) + elapsed).astimezone(zone) if finish is not None else None
        if until is not None and until.timestamp() > moment.timestamp() and until.timestamp() <= lower:
            continue
        found.append(Occurrence(event, moment.astimezone(zone), until))
    return found


def _zone(name: str | None) -> tzinfo:
    if name:
        try:
            return ZoneInfo(name)
        except (ValueError, KeyError):
            pass
    return clock.timezone()


def _event(row: sqlite3.Row) -> CalendarEvent:
    return CalendarEvent(
        id=row["id"],
        person_id=row["person_id"],
        source_id=row["source_id"],
        uid=row["uid"],
        title=row["title"],
        starts_at=row["starts_at"],
        ends_at=row["ends_at"],
        all_day=bool(row["all_day"]),
        time_zone=row["time_zone"],
        rrule=row["rrule"],
        exdates=tuple(json.loads(row["exdates"] or "[]")),
        nominal_days=row["nominal_days"],
        created_at=row["created_at"],
    )


_books: weakref.WeakKeyDictionary[Store, CalendarBook] = weakref.WeakKeyDictionary()
_books_lock = threading.Lock()


def calendar_book(store: Store) -> CalendarBook:
    """The calendar tables of this database, created on first use."""
    with _books_lock:
        book = _books.get(store)
        if book is None:
            book = _books[store] = CalendarBook(store)
        return book


def spoken_occurrence(occurrence: Occurrence) -> Phrase:
    """An appointment as Pebbo says it, for example "um 09:00 Zahnarzt" or "ganztägig Ferien"."""
    if occurrence.all_day:
        return Phrase("ganztägig ", "all day ") + occurrence.title
    return Phrase("um ", "at ") + spoken_time(occurrence.start) + " " + occurrence.title
