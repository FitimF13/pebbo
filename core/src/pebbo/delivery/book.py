"""Delivery settings per person and the reminders that still wait for an acknowledgement.

The tables live in the instance database (``Store.extension``):

- ``delivery_settings``: one row per person with their own delivery rules and away switch.
- ``urgent_reminders``: reminders the person marked as urgent before they were due.
- ``open_deliveries``: due reminders nobody acknowledged yet. A row with ``queued_at`` is in
  the person's phone outbox. The row is deleted with the acknowledgement, so no record of
  when and how someone was reached stays behind.
- ``served_deliveries``: which paired phone was given which outbox entry. A phone can only
  acknowledge what it was given.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, time
from typing import Literal

from pebbo import clock
from pebbo.store import Store

QuietMode = Literal["household", "own", "off"]
DEFAULT_ESCALATE_SECONDS = 180
MIN_ESCALATE_SECONDS = 30
MAX_ESCALATE_SECONDS = 3600
# An urgent reminder that nobody acknowledged goes to the phone after at most this long.
URGENT_ESCALATE_SECONDS = 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS delivery_settings (
    person_id INTEGER PRIMARY KEY REFERENCES people(id) ON DELETE CASCADE,
    speak INTEGER NOT NULL DEFAULT 1,
    quiet_mode TEXT NOT NULL DEFAULT 'household' CHECK (quiet_mode IN ('household', 'own', 'off')),
    quiet_start TEXT,
    quiet_end TEXT,
    escalate_seconds INTEGER NOT NULL DEFAULT 180,
    away INTEGER NOT NULL DEFAULT 0,
    away_until REAL
);
CREATE TABLE IF NOT EXISTS urgent_reminders (
    reminder_id INTEGER PRIMARY KEY REFERENCES reminders(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS open_deliveries (
    reminder_id INTEGER PRIMARY KEY REFERENCES reminders(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    urgent INTEGER NOT NULL DEFAULT 0,
    spoken_at REAL,
    queued_at REAL,
    escalated INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS open_deliveries_by_person ON open_deliveries (person_id);
CREATE TABLE IF NOT EXISTS served_deliveries (
    reminder_id INTEGER NOT NULL REFERENCES open_deliveries(reminder_id) ON DELETE CASCADE,
    phone_id INTEGER NOT NULL REFERENCES phones(id) ON DELETE CASCADE,
    PRIMARY KEY (reminder_id, phone_id)
);
"""


@dataclass(frozen=True)
class DeliverySettings:
    """How one person wants to be reminded. Only that person can change it."""

    # Whether Pebbo may say this person's reminders out loud at all.
    speak: bool = True
    quiet_mode: QuietMode = "household"
    # The person's own quiet hours as "HH:MM", used with ``quiet_mode`` "own".
    quiet_start: str | None = None
    quiet_end: str | None = None
    # How long a spoken reminder waits for an answer before it also goes to the phone.
    escalate_seconds: int = DEFAULT_ESCALATE_SECONDS
    away: bool = False
    # When the away switch turns itself off. ``None``: when the person turns it off.
    away_until: float | None = None

    def away_at(self, now: float) -> bool:
        return self.away and (self.away_until is None or now < self.away_until)

    def quiet_window(self) -> tuple[time, time] | None:
        """The quiet hours that apply to this person, or ``None`` if they have none."""
        if self.quiet_mode == "off":
            return None
        if self.quiet_mode == "own" and self.quiet_start and self.quiet_end:
            try:
                return (
                    time(*clock.parse_clock_time(self.quiet_start)),
                    time(*clock.parse_clock_time(self.quiet_end)),
                )
            except ValueError:
                pass
        return clock.quiet_hours()

    def quiet_at(self, now: float) -> bool:
        window = self.quiet_window()
        if window is None:
            return False
        return clock.in_window(datetime.fromtimestamp(now, clock.timezone()), *window)

    def escalate_after(self, urgent: bool) -> float:
        return min(self.escalate_seconds, URGENT_ESCALATE_SECONDS) if urgent else self.escalate_seconds


@dataclass(frozen=True)
class OpenDelivery:
    """A due reminder that nobody acknowledged yet."""

    reminder_id: int
    person_id: int
    text: str
    due_at: float
    urgent: bool
    # When Pebbo said it out loud. A reminder is said at most once.
    spoken_at: float | None
    # Since when it is in the person's phone outbox.
    queued_at: float | None
    # Whether it is in the outbox because nobody answered when Pebbo said it.
    escalated: bool


_SELECT = (
    "SELECT d.*, r.text AS text, r.due_at AS due_at FROM open_deliveries d "
    "JOIN reminders r ON r.id = d.reminder_id"
)


def _open(row: sqlite3.Row) -> OpenDelivery:
    return OpenDelivery(
        row["reminder_id"],
        row["person_id"],
        row["text"],
        row["due_at"],
        bool(row["urgent"]),
        row["spoken_at"],
        row["queued_at"],
        bool(row["escalated"]),
    )


class DeliveryBook:
    """Thread-safe access to the delivery tables."""

    def __init__(self, store: Store) -> None:
        self._db, self._lock = store.extension(SCHEMA)

    # Settings -------------------------------------------------------------

    def settings(self, person_id: int) -> DeliverySettings:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM delivery_settings WHERE person_id = ?", (person_id,)
            ).fetchone()
        if row is None:
            return DeliverySettings()
        return DeliverySettings(
            speak=bool(row["speak"]),
            quiet_mode=row["quiet_mode"],
            quiet_start=row["quiet_start"],
            quiet_end=row["quiet_end"],
            escalate_seconds=int(row["escalate_seconds"]),
            away=bool(row["away"]),
            away_until=row["away_until"],
        )

    def save_settings(self, person_id: int, settings: DeliverySettings) -> None:
        """Replace a person's settings. Only the current values are kept, never earlier ones."""
        seconds = min(MAX_ESCALATE_SECONDS, max(MIN_ESCALATE_SECONDS, int(settings.escalate_seconds)))
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO delivery_settings (person_id, speak, quiet_mode, quiet_start, quiet_end, "
                "escalate_seconds, away, away_until) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(person_id) DO UPDATE SET speak = excluded.speak, "
                "quiet_mode = excluded.quiet_mode, quiet_start = excluded.quiet_start, "
                "quiet_end = excluded.quiet_end, escalate_seconds = excluded.escalate_seconds, "
                "away = excluded.away, away_until = excluded.away_until",
                (
                    person_id,
                    int(settings.speak),
                    settings.quiet_mode,
                    settings.quiet_start,
                    settings.quiet_end,
                    seconds,
                    int(settings.away),
                    settings.away_until if settings.away else None,
                ),
            )

    # Urgency --------------------------------------------------------------

    def set_urgent(self, reminder_id: int, urgent: bool) -> bool:
        """Mark a reminder that is not due yet as urgent, or take the mark back."""
        with self._lock, self._db:
            pending = self._db.execute(
                "SELECT 1 FROM reminders WHERE id = ? AND status = 'pending'", (reminder_id,)
            ).fetchone()
            if pending is None:
                return False
            if urgent:
                self._db.execute(
                    "INSERT OR IGNORE INTO urgent_reminders (reminder_id) VALUES (?)", (reminder_id,)
                )
            else:
                self._db.execute("DELETE FROM urgent_reminders WHERE reminder_id = ?", (reminder_id,))
        return True

    def urgent(self, reminder_ids: Collection[int] | None = None) -> set[int]:
        """Which reminders are marked urgent."""
        with self._lock:
            rows = self._db.execute("SELECT reminder_id FROM urgent_reminders").fetchall()
        marked = {int(row["reminder_id"]) for row in rows}
        return marked if reminder_ids is None else marked & set(reminder_ids)

    # Open deliveries ------------------------------------------------------

    def take_due(self, now: float) -> list[int]:
        """Move every reminder that became due from the schedule to the open deliveries.

        Both happen in one transaction, so a restart never loses or repeats a reminder.
        Returns the reminders that were moved.
        """
        with self._lock, self._db:
            rows = self._db.execute(
                "SELECT id, person_id FROM reminders WHERE status = 'pending' AND due_at <= ? "
                "ORDER BY due_at, id",
                (now,),
            ).fetchall()
            for row in rows:
                urgent = self._db.execute(
                    "SELECT 1 FROM urgent_reminders WHERE reminder_id = ?", (row["id"],)
                ).fetchone()
                self._db.execute(
                    "INSERT OR IGNORE INTO open_deliveries (reminder_id, person_id, urgent) VALUES (?, ?, ?)",
                    (row["id"], row["person_id"], int(urgent is not None)),
                )
                self._db.execute(
                    "UPDATE reminders SET status = 'delivered', delivered_at = ? WHERE id = ?",
                    (now, row["id"]),
                )
                self._db.execute("DELETE FROM urgent_reminders WHERE reminder_id = ?", (row["id"],))
        return [int(row["id"]) for row in rows]

    def open(self, person_id: int | None = None) -> list[OpenDelivery]:
        """The deliveries nobody acknowledged yet, the one due first at the top."""
        query = _SELECT
        values: list[object] = []
        if person_id is not None:
            query += " WHERE d.person_id = ?"
            values.append(person_id)
        with self._lock:
            rows = self._db.execute(query + " ORDER BY r.due_at, d.reminder_id", values).fetchall()
        return [_open(row) for row in rows]

    def mark_spoken(self, reminder_id: int, at: float) -> bool:
        """Claim the one time a reminder is said out loud. False if it was claimed before."""
        with self._lock, self._db:
            return (
                self._db.execute(
                    "UPDATE open_deliveries SET spoken_at = ? WHERE reminder_id = ? AND spoken_at IS NULL",
                    (at, reminder_id),
                ).rowcount
                > 0
            )

    def queue(self, reminder_id: int, at: float, *, escalated: bool) -> bool:
        """Put a delivery into the person's phone outbox. False if it is there already or gone."""
        with self._lock, self._db:
            return (
                self._db.execute(
                    "UPDATE open_deliveries SET queued_at = ?, escalated = ? "
                    "WHERE reminder_id = ? AND queued_at IS NULL",
                    (at, int(escalated), reminder_id),
                ).rowcount
                > 0
            )

    def acknowledge(self, reminder_id: int) -> bool:
        """Close a delivery for every channel. False if it was closed before."""
        with self._lock, self._db:
            return (
                self._db.execute("DELETE FROM open_deliveries WHERE reminder_id = ?", (reminder_id,)).rowcount
                > 0
            )

    # Phone outbox ---------------------------------------------------------

    def outbox(self, person_id: int) -> list[OpenDelivery]:
        """What waits for one person's phones."""
        return [delivery for delivery in self.open(person_id) if delivery.queued_at is not None]

    def serve(self, phone_id: int) -> list[OpenDelivery]:
        """Give a paired phone its person's outbox and note what it was given."""
        with self._lock, self._db:
            phone = self._db.execute("SELECT person_id FROM phones WHERE id = ?", (phone_id,)).fetchone()
            if phone is None:
                return []
            rows = self._db.execute(
                _SELECT + " WHERE d.person_id = ? AND d.queued_at IS NOT NULL "
                "ORDER BY r.due_at, d.reminder_id",
                (phone["person_id"],),
            ).fetchall()
            self._db.executemany(
                "INSERT OR IGNORE INTO served_deliveries (reminder_id, phone_id) VALUES (?, ?)",
                [(row["reminder_id"], phone_id) for row in rows],
            )
        return [_open(row) for row in rows]

    def acknowledge_served(
        self, phone_id: int, *, ids: Collection[int] | None = None, until: float | None = None
    ) -> list[OpenDelivery]:
        """Close what this phone was given: the named deliveries, or all due up to ``until``.

        Anything the phone was not given stays open, also if it belongs to the same person.
        Returns what was closed.
        """
        wanted = None if ids is None else {int(reminder_id) for reminder_id in ids}
        with self._lock, self._db:
            rows = self._db.execute(
                _SELECT + " JOIN served_deliveries s ON s.reminder_id = d.reminder_id "
                "JOIN phones p ON p.id = s.phone_id AND p.person_id = d.person_id "
                "WHERE s.phone_id = ? ORDER BY r.due_at, d.reminder_id",
                (phone_id,),
            ).fetchall()
            closed = [
                _open(row)
                for row in rows
                if (wanted is not None and row["reminder_id"] in wanted)
                or (wanted is None and until is not None and row["due_at"] <= until)
            ]
            self._db.executemany(
                "DELETE FROM open_deliveries WHERE reminder_id = ?",
                [(delivery.reminder_id,) for delivery in closed],
            )
        return closed
