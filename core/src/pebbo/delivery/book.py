"""Delivery settings per person and the reminders that still wait for an acknowledgement.

The tables live in the instance database (``Store.extension``):

- ``delivery_settings``: one row per person with their own delivery rules and away switch.
- ``urgent_reminders``: reminders the person marked as urgent before they were due.
- ``open_deliveries``: due reminders nobody acknowledged yet. ``spoken_at`` claims the one
  time Pebbo says it, ``played_at`` notes that it played to the end, and a row with
  ``queued_at`` is in the person's phone outbox. The row is deleted with the acknowledgement,
  so no record of when and how someone was reached stays behind.
- ``served_deliveries``: which paired phone was given which outbox entry. A phone can only
  acknowledge what it was given.
- ``delivery_steps``: one-time steps on this database that are done, such as taking over the
  reminders from before the outbox existed.
"""

from __future__ import annotations

import sqlite3
import weakref
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Literal

from pebbo import clock
from pebbo.store import Person, Reminder, Store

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
    played_at REAL,
    queued_at REAL,
    escalated INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS open_deliveries_by_person ON open_deliveries (person_id);
CREATE TABLE IF NOT EXISTS served_deliveries (
    reminder_id INTEGER NOT NULL REFERENCES open_deliveries(reminder_id) ON DELETE CASCADE,
    phone_id INTEGER NOT NULL REFERENCES phones(id) ON DELETE CASCADE,
    PRIMARY KEY (reminder_id, phone_id)
);
CREATE TABLE IF NOT EXISTS delivery_steps (
    name TEXT PRIMARY KEY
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

    def silence(self, urgent: bool, now: float) -> Literal["speech_off", "away", "quiet_hours"] | None:
        if not self.speak:
            return "speech_off"
        if self.away_at(now):
            return "away"
        if not urgent and self.quiet_at(now):
            return "quiet_hours"
        return None


class _Opening:
    """One move from the schedule to the outbox, shared by all reads of that delivery."""

    closed = False


class SpeechPermit:
    """One attempt, from the router to the last audio block. A withdrawal sticks even
    when a switch goes back before the next block. Only the two gates ask the database.
    """

    def __init__(
        self,
        delivery: OpenDelivery,
        settings: DeliverySettings,
        store: Store,
        now: Callable[[], float],
        check: Callable[[], bool],
    ) -> None:
        self.person_id = delivery.person_id
        self._settings = settings
        self._urgent = delivery.urgent
        self._opening = delivery.opening
        self._store = store
        self._epoch = store.voice_epoch_locked(self.person_id)
        self._now = now
        self._check = check
        self._minute: float | None = None
        self.withdrawn = settings.silence(self._urgent, now()) is not None
        self.started = False
        self.failed = False

    def __call__(self) -> bool:
        return self._check() and self.stands()

    def changed(self, settings: DeliverySettings) -> None:
        self._settings = settings
        # Only the audio thread uses the minute cache. Its stamp can already be
        # visible while its check is pending, even across two settings changes.
        if settings.silence(self._urgent, self._now()):
            self.withdrawn = True

    def _check_time(self) -> None:
        now = self._now()
        minute = now // 60
        if self._minute != minute:
            self._minute = minute
            if self._settings.silence(self._urgent, now):
                self.withdrawn = True

    def stands(self) -> bool:
        if self._store.voice_epoch_now(self.person_id) != self._epoch or self._opening.closed:
            self.withdrawn = True
        self._check_time()
        return not self.withdrawn

    def hand_over(self) -> bool:
        """Asked after any wait, just before a block leaves for the speaker."""
        if not self.stands():
            return False
        self.started = True
        return True


@dataclass(frozen=True)
class OpenDelivery:
    """A due reminder that nobody acknowledged yet."""

    reminder_id: int
    person_id: int
    text: str
    due_at: float
    urgent: bool
    # When Pebbo began to say it out loud. A reminder is said at most once.
    spoken_at: float | None
    # When the body reported that it played to the end without an interruption.
    played_at: float | None
    # Since when it is in the person's phone outbox.
    queued_at: float | None
    # Whether it is in the outbox because nobody answered when Pebbo said it.
    escalated: bool
    # When the reminder was set.
    created_at: float
    opening: _Opening = field(repr=False, compare=False)

    def same_reminder(self, other: OpenDelivery) -> bool:
        """Whether both are about one and the same reminder, whatever happened to it since.

        The number alone does not tell: once a person was removed with their reminders, an
        earlier version gave the numbers of both to the next ones.
        """
        return self.opening is other.opening and self._reminder() == other._reminder()

    def _reminder(self) -> tuple[object, ...]:
        # Nothing of this changes after a reminder was set.
        return (self.reminder_id, self.person_id, self.created_at, self.due_at, self.text)


_SELECT = (
    "SELECT d.*, r.text AS text, r.due_at AS due_at, r.created_at AS created_at FROM open_deliveries d "
    "JOIN reminders r ON r.id = d.reminder_id"
)


def _open(row: sqlite3.Row, opening: _Opening) -> OpenDelivery:
    return OpenDelivery(
        row["reminder_id"],
        row["person_id"],
        row["text"],
        row["due_at"],
        bool(row["urgent"]),
        row["spoken_at"],
        row["played_at"],
        row["queued_at"],
        bool(row["escalated"]),
        row["created_at"],
        opening,
    )


def adopt_earlier_in(db: sqlite3.Connection) -> None:
    """See ``DeliveryBook._adopt_earlier_reminders``. Within the caller's transaction."""
    done = db.execute("SELECT 1 FROM delivery_steps WHERE name = 'earlier_reminders'").fetchone()
    if done is not None:
        return
    db.execute(
        "INSERT OR IGNORE INTO open_deliveries (reminder_id, person_id, spoken_at, queued_at) "
        "SELECT r.id, r.person_id, COALESCE(r.delivered_at, r.due_at), r.due_at FROM reminders r "
        "WHERE r.status = 'delivered' AND EXISTS (SELECT 1 FROM phones p "
        "WHERE p.person_id = r.person_id AND r.due_at > p.notified_until)"
    )
    db.execute("INSERT INTO delivery_steps (name) VALUES ('earlier_reminders')")


def keep_silent_in(db: sqlite3.Connection, now: float) -> int:
    """Move what is already due in a restored database to the phone outbox, without a word aloud.

    The instance the backup was made of has probably said these reminders since. Nobody can tell, so
    they are neither said again nor lost: each waits for its own person's phone. Returns how many
    wait there. Within the caller's transaction.
    """
    due = "SELECT id FROM reminders WHERE status = 'pending' AND due_at <= ?"
    db.execute(
        "INSERT OR IGNORE INTO open_deliveries (reminder_id, person_id, urgent) SELECT id, person_id, "
        "id IN (SELECT reminder_id FROM urgent_reminders) FROM reminders "
        "WHERE status = 'pending' AND due_at <= ?",
        (now,),
    )
    db.execute(f"DELETE FROM urgent_reminders WHERE reminder_id IN ({due})", (now,))  # noqa: S608
    db.execute(
        "UPDATE reminders SET status = 'delivered', delivered_at = ? "
        "WHERE status = 'pending' AND due_at <= ?",
        (now, now),
    )
    db.execute(
        "UPDATE open_deliveries SET spoken_at = COALESCE(spoken_at, ?), queued_at = COALESCE(queued_at, ?)",
        (now, now),
    )
    return int(db.execute("SELECT count(*) FROM open_deliveries").fetchone()[0])


class NotPaired(Exception):
    """The pairing a request came with no longer stands."""


class DeliveryBook:
    """Thread-safe access to the delivery tables.

    What a phone asks for names its pairing by the hash of its token, and the pairing is
    looked up in the same transaction that reads or writes for it. A phone's number alone
    would not do: an earlier version gave it to the next phone once this one was removed.
    """

    def __init__(self, store: Store) -> None:
        self._db, self._lock = store.extension(SCHEMA)
        self._store = weakref.proxy(store)
        self._speaking: weakref.WeakSet[SpeechPermit] = weakref.WeakSet()
        # Only live readers need to recognise a delivery. No history survives them.
        self._openings: weakref.WeakValueDictionary[int, _Opening] = weakref.WeakValueDictionary()
        self._adopt_earlier_reminders()

    def permit(
        self, delivery: OpenDelivery, now: Callable[[], float], check: Callable[[], bool]
    ) -> SpeechPermit:
        with self._lock:
            permit = SpeechPermit(delivery, self._settings(delivery.person_id), self._store, now, check)
            self._speaking.add(permit)
            return permit

    def _adopt_earlier_reminders(self) -> None:
        """Keep what phones had not acknowledged before the outbox existed.

        Until then a phone was shown every due reminder since its last acknowledgement,
        also those Pebbo had said out loud. They enter the outbox of their person, marked
        as begun so that Pebbo does not say them a second time.

        The step and the note that it is done are written together. If the core stops in
        between, the step runs again at the next start, and once done it never repeats, so
        an entry that was acknowledged since does not come back.
        """
        with self._lock, self._db:
            adopt_earlier_in(self._db)

    def _pairing(self, token_hash: str) -> sqlite3.Row:
        """The phone and person of a pairing. Call it inside the transaction that acts for it."""
        row = self._db.execute(
            "SELECT id, person_id FROM phones WHERE token_hash = ?", (token_hash,)
        ).fetchone()
        if row is None:
            raise NotPaired
        return row  # type: ignore[no-any-return]

    # Settings -------------------------------------------------------------

    def settings(self, person_id: int) -> DeliverySettings:
        with self._lock:
            return self._settings(person_id)

    def _settings(self, person_id: int) -> DeliverySettings:
        row = self._db.execute("SELECT * FROM delivery_settings WHERE person_id = ?", (person_id,)).fetchone()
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
        with self._lock, self._db:
            self._save(person_id, settings)

    def change_settings(self, token_hash: str, change: Callable[[DeliverySettings], DeliverySettings]) -> int:
        """Change the settings of the person a pairing belongs to. Returns that person.

        The pairing is checked and the settings are read and written in one transaction.

        Raises:
            NotPaired: The pairing no longer stands.
        """
        with self._lock, self._db:
            person_id = int(self._pairing(token_hash)["person_id"])
            self._save(person_id, change(self._settings(person_id)))
        return person_id

    def _save(self, person_id: int, settings: DeliverySettings) -> None:
        seconds = min(MAX_ESCALATE_SECONDS, max(MIN_ESCALATE_SECONDS, int(settings.escalate_seconds)))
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

        for permit in self._speaking:
            if permit.person_id == person_id:
                permit.changed(settings)

    # Urgency --------------------------------------------------------------

    def plan(
        self,
        person: Person,
        text: str,
        due_at: float,
        *,
        origin: str,
        pairing: str,
        urgent: bool,
        matches: Callable[[Reminder], bool],
    ) -> tuple[Reminder, bool, bool]:
        """Return the reminder, whether it already existed and its actual urgency.

        Do the text comparisons outside the write lock and repeat only if the list
        changed. A repeated request never changes an existing reminder's urgency.
        """
        seen = self._store.reminders(person.id)
        same = next(filter(matches, seen), None)
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            self._store.check_asker_locked(person, origin, pairing)
            if origin == "voice" and pairing and not self._store.is_paired_by_hash_locked(pairing):
                raise LookupError("The body this was asked through is no longer paired.")
            current = self._store.reminders_locked(person.id)
            if current != seen:
                same = next(filter(matches, current), None)
            if same is not None:
                return same, True, self._urgent(same.id)
            reminder = self._store.add_reminder_locked(person.id, text, due_at)
            if urgent:
                self._mark_urgent(reminder.id)
            return reminder, False, urgent

    def _urgent(self, reminder_id: int) -> bool:
        return (
            self._db.execute(
                "SELECT 1 FROM urgent_reminders WHERE reminder_id = ?", (reminder_id,)
            ).fetchone()
            is not None
        )

    def _mark_urgent(self, reminder_id: int) -> None:
        self._db.execute("INSERT OR IGNORE INTO urgent_reminders (reminder_id) VALUES (?)", (reminder_id,))

    def set_urgent(self, reminder_id: int, urgent: bool, *, token_hash: str | None = None) -> bool:
        """Mark a reminder that is not due yet as urgent, or take the mark back.

        With ``token_hash`` the reminder must belong to the person of that pairing.

        Raises:
            NotPaired: The pairing no longer stands.
        """
        with self._lock, self._db:
            query, values = "SELECT 1 FROM reminders WHERE id = ? AND status = 'pending'", [reminder_id]
            if token_hash is not None:
                query += " AND person_id = ?"
                values.append(int(self._pairing(token_hash)["person_id"]))
            if self._db.execute(query, values).fetchone() is None:
                return False
            if urgent:
                self._mark_urgent(reminder_id)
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

    def _read(self, row: sqlite3.Row) -> OpenDelivery:
        return _open(row, self._openings.setdefault(row["reminder_id"], _Opening()))

    def _close(self, reminder_id: int) -> None:
        opening = self._openings.pop(reminder_id, None)
        if opening is not None:
            opening.closed = True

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
                urgent = self._urgent(row["id"])
                inserted = self._db.execute(
                    "INSERT OR IGNORE INTO open_deliveries (reminder_id, person_id, urgent) VALUES (?, ?, ?)",
                    (row["id"], row["person_id"], int(urgent)),
                )
                self._db.execute(
                    "UPDATE reminders SET status = 'delivered', delivered_at = ? WHERE id = ?",
                    (now, row["id"]),
                )
                self._db.execute("DELETE FROM urgent_reminders WHERE reminder_id = ?", (row["id"],))
                if inserted.rowcount:
                    # The same number, task and timestamps may all have been used before.
                    self._close(row["id"])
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
            return [self._read(row) for row in rows]

    def find(self, reminder_id: int) -> OpenDelivery | None:
        """One open delivery, ``None`` once it was acknowledged."""
        with self._lock:
            row = self._db.execute(_SELECT + " WHERE d.reminder_id = ?", (reminder_id,)).fetchone()
            return self._read(row) if row else None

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

    def release_spoken(self, reminder_id: int) -> bool:
        """Give the claim back: not a word of the reminder reached a loudspeaker."""
        with self._lock, self._db:
            return (
                self._db.execute(
                    "UPDATE open_deliveries SET spoken_at = NULL "
                    "WHERE reminder_id = ? AND spoken_at IS NOT NULL AND played_at IS NULL",
                    (reminder_id,),
                ).rowcount
                > 0
            )

    def mark_played(self, reminder_id: int, at: float) -> bool:
        """Note that a reminder was played to its end. False if it is gone or was noted before."""
        with self._lock, self._db:
            return (
                self._db.execute(
                    "UPDATE open_deliveries SET played_at = ? "
                    "WHERE reminder_id = ? AND spoken_at IS NOT NULL AND played_at IS NULL",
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
            closed = (
                self._db.execute("DELETE FROM open_deliveries WHERE reminder_id = ?", (reminder_id,)).rowcount
                > 0
            )
            if closed:
                self._close(reminder_id)
            return closed

    # Phone outbox ---------------------------------------------------------

    def outbox(self, person_id: int) -> list[OpenDelivery]:
        """What waits for one person's phones."""
        return [delivery for delivery in self.open(person_id) if delivery.queued_at is not None]

    def serve(self, token_hash: str) -> list[OpenDelivery]:
        """Give a paired phone its person's outbox and note what it was given.

        Raises:
            NotPaired: The pairing no longer stands.
        """
        with self._lock, self._db:
            phone = self._pairing(token_hash)
            rows = self._db.execute(
                _SELECT + " WHERE d.person_id = ? AND d.queued_at IS NOT NULL "
                "ORDER BY r.due_at, d.reminder_id",
                (phone["person_id"],),
            ).fetchall()
            self._db.executemany(
                "INSERT OR IGNORE INTO served_deliveries (reminder_id, phone_id) VALUES (?, ?)",
                [(row["reminder_id"], phone["id"]) for row in rows],
            )
            return [self._read(row) for row in rows]

    def acknowledge_served(self, token_hash: str, ids: Collection[int]) -> list[OpenDelivery]:
        """Close the named deliveries, as far as this pairing was given them.

        Anything the phone was not given stays open, also if it belongs to the same person.
        Returns what was closed.

        Raises:
            NotPaired: The pairing no longer stands.
        """
        wanted = {int(reminder_id) for reminder_id in ids}
        with self._lock, self._db:
            phone = self._pairing(token_hash)
            rows = self._db.execute(
                _SELECT + " JOIN served_deliveries s ON s.reminder_id = d.reminder_id "
                "WHERE s.phone_id = ? AND d.person_id = ? ORDER BY r.due_at, d.reminder_id",
                (phone["id"], phone["person_id"]),
            ).fetchall()
            closed = [self._read(row) for row in rows if row["reminder_id"] in wanted]
            self._db.executemany(
                "DELETE FROM open_deliveries WHERE reminder_id = ?",
                [(delivery.reminder_id,) for delivery in closed],
            )
            for delivery in closed:
                self._close(delivery.reminder_id)
        return closed
