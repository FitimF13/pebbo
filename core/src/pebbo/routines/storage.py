"""Routines and their run log, in their own tables of the instance database.

A person decides about a routine they were shown or read, and that can be a while ago. Its number
does not say which one that was: SQLite gives the number of a deleted routine out again. So every
routine also has a ``version``, a random value that is drawn again with every change and whenever
the core starts. Its ``uid`` is drawn once and says which routine it is, also after a change.
Every change names the version it was decided for and happens in one statement that expects it, so
it reaches exactly that routine in exactly that state, or nothing. The same statement stores when it
happened, ``changed_at``, so a time that had passed by then does not start the changed routine.

The clock starts a routine once for a planned time. The scheduler writes that time into
``reserved_start`` before anything can happen, in one statement that expects the version it checked
and another time than the one it reserves. The value stays with the routine through changes and
restarts, and does not depend on the run log, which keeps only the newest runs. Where nobody knows
which planned times started a routine, the value says up to when: see ``forget_starts_in``.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
import weakref
from collections.abc import Collection
from dataclasses import dataclass, replace
from typing import Any, Literal, NamedTuple

from pebbo import restored
from pebbo.store import Role, Store

RoutineStatus = Literal["draft", "active", "paused"]
# done: all actions ran. partial or failed: some or all actions failed. skipped: a condition
# was not met. cooldown and limit: the routine ran too recently or too often today. test: a
# dry run that only showed what would happen.
RunResult = Literal["done", "partial", "failed", "skipped", "cooldown", "limit", "test"]
EXECUTED: tuple[RunResult, ...] = ("done", "partial", "failed")
KEEP_RUNS = 200
# The outcome of words that are still being said. It is only known to the running core: the database holds
# INTERRUPTED meanwhile, which is true if the core stops before they were said.
SAYING, INTERRUPTED = "saying", "interrupted"

SCHEMA = """
CREATE TABLE IF NOT EXISTS routines (
    id INTEGER PRIMARY KEY,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    text TEXT NOT NULL,
    trigger TEXT NOT NULL,
    conditions TEXT NOT NULL,
    actions TEXT NOT NULL,
    report INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN ('draft', 'active', 'paused')),
    needs_owner INTEGER NOT NULL DEFAULT 0,
    confirmed_at REAL,
    approved_by INTEGER REFERENCES people(id) ON DELETE SET NULL,
    cooldown_minutes INTEGER NOT NULL,
    daily_limit INTEGER NOT NULL,
    created_at REAL NOT NULL,
    last_run_at REAL,
    -- Drawn again with every change, see RoutineBook. A run is no change.
    version TEXT NOT NULL DEFAULT '',
    -- Drawn once. Unlike the number, no other routine ever gets it.
    uid TEXT NOT NULL DEFAULT '',
    -- The limits someone named, separated by spaces. '' if none, or from before this was stored.
    named_limits TEXT NOT NULL DEFAULT '',
    -- When someone last changed it. 0 in a database from before this was stored.
    changed_at REAL NOT NULL DEFAULT 0,
    -- The planned time the clock last started it for. '' if none yet. See RoutineBook.reserve.
    -- Perhaps after a note that says up to when its starts are unknown. See forget_starts_in.
    reserved_start TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS routine_runs (
    id INTEGER PRIMARY KEY,
    routine_id INTEGER NOT NULL REFERENCES routines(id) ON DELETE CASCADE,
    started_at REAL NOT NULL,
    trigger TEXT NOT NULL,
    conditions TEXT NOT NULL,
    actions TEXT NOT NULL,
    result TEXT NOT NULL,
    dry_run INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS routine_runs_by_routine ON routine_runs (routine_id, started_at);
"""


def _random() -> str:
    """A value no routine ever had, also none that a restored backup does not know."""
    return secrets.token_hex(16)


# What ``reserved_start`` begins with where it holds a note, see ``forget_starts_in``.
UNKNOWN_UNTIL = "unknown until "


def _last_start(reserved: str) -> str:
    """The planned time in a reservation, with or without a note before it."""
    if not reserved.startswith(UNKNOWN_UNTIL):
        return reserved
    return reserved.removeprefix(UNKNOWN_UNTIL).partition(" ")[2]


@dataclass(frozen=True)
class Routine:
    id: int
    person_id: int
    name: str
    text: str
    trigger: dict[str, Any]
    conditions: list[dict[str, Any]]
    actions: list[dict[str, Any]]
    report: bool
    status: RoutineStatus
    # Routines that affect others, watch other people or use owner-only tools need the owner.
    needs_owner: bool
    # When the person said yes. A draft with a yes waits for the owner's approval.
    confirmed_at: float | None
    approved_by: int | None
    cooldown_minutes: int
    daily_limit: int
    # Which of the two someone named. They are read back also when they are the usual ones.
    named_limits: frozenset[str]
    created_at: float
    last_run_at: float | None
    # Names this routine in this state. Another routine, and this one after a change, has another.
    version: str
    # Names this routine, whatever changes about it.
    uid: str
    # When it became what it is now. No time up to then starts it.
    changed_at: float
    # The planned time the clock last started it for, as stored: perhaps after a note, see
    # ``forget_starts_in``. Read ``last_start`` and ``starts_unknown_until``.
    reserved_start: str

    @property
    def last_start(self) -> str:
        """The planned time the clock last started it for. That time does not start it again."""
        return _last_start(self.reserved_start)

    @property
    def starts_unknown_until(self) -> float | None:
        """Up to when nobody knows which planned times started it. ``None`` if that is known."""
        if not self.reserved_start.startswith(UNKNOWN_UNTIL):
            return None
        return float(self.reserved_start.removeprefix(UNKNOWN_UNTIL).partition(" ")[0])

    @property
    def waiting_for_owner(self) -> bool:
        return self.status == "draft" and self.confirmed_at is not None

    @property
    def unmarked(self) -> bool:
        """Only a current device list can tell whether an older call guards the home."""
        return any(step["type"] == "tool" and "guarded" not in step for step in self.actions)

    @property
    def reviewed(self) -> bool:
        """An older routine already approved with a preview. Renewals need one too."""
        return any("reviewed_step" in step for step in self.actions)


@dataclass(frozen=True)
class RoutineRun:
    id: int
    routine_id: int
    started_at: float
    trigger: str
    # Each checked condition as {"text": ..., "ok": bool}.
    conditions: list[dict[str, Any]]
    # Each action as {"text": ..., "ok": bool, "outcome": ...}.
    actions: list[dict[str, Any]]
    result: RunResult
    dry_run: bool


class PairedPerson(NamedTuple):
    """Who decided on a phone, as it was checked: the pairing by the hash of its token, and the role."""

    token_hash: str
    role: Role


# A change by a phone counts only while its pairing stands and its person still has that role.
_STILL_PAIRED = (
    " AND EXISTS (SELECT 1 FROM phones JOIN people ON people.id = phones.person_id "
    "WHERE phones.token_hash = ? AND people.role = ?)"
)


def result_of(actions: list[dict[str, Any]]) -> RunResult:
    """The result of a run that carried out these actions. Words still being said do not count yet."""
    failures = sum(1 for action in actions if not action["ok"] and action["outcome"] != SAYING)
    return "done" if failures == 0 else "failed" if failures == len(actions) else "partial"


def _if_it_stops(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What became of the actions if the core stops now."""
    return [{**a, "outcome": INTERRUPTED} if a.get("outcome") == SAYING else a for a in actions]


class RoutineBook:
    """Thread-safe access to the routine tables.

    Whoever changes a routine passes it as they know it. If it is another one by now, or was
    changed in the meantime, nothing happens and the result is ``None`` or ``False``.
    """

    def __init__(self, store: Store) -> None:
        self._store: Store = weakref.proxy(store)
        self._db, self._lock = store.extension(SCHEMA)
        # The runs whose words are still being said, by their number.
        self._open: dict[int, RoutineRun] = {}
        with self._lock, self._db:
            add_missing_columns(self._db)
            found = restored.found_in(self._db)
            # When the backup was made that this database was restored from. ``None`` if it never
            # was. What the instance the backup was made of did after that is not in here.
            self.backup_at: float | None = found.backup_at if found is not None else None
            # The core just started, perhaps with a restored backup. Nothing shown before counts.
            numbers = [row["id"] for row in self._db.execute("SELECT id FROM routines")]
            self._db.executemany(
                "UPDATE routines SET version = ? WHERE id = ?",
                [(_random(), number) for number in numbers],
            )
            self._db.executemany(
                "UPDATE routines SET uid = ? WHERE id = ? AND uid = ''",
                [(_random(), number) for number in numbers],
            )

    def add(
        self,
        person_id: int,
        name: str,
        text: str,
        trigger: dict[str, Any],
        conditions: list[dict[str, Any]],
        actions: list[dict[str, Any]],
        *,
        report: bool = False,
        needs_owner: bool = False,
        cooldown_minutes: int,
        daily_limit: int,
        named_limits: Collection[str] = (),
        status: RoutineStatus = "draft",
        epoch: int | None = None,
    ) -> Routine:
        with self._lock, self._db:
            self._store.check_voice_epoch_locked(person_id, epoch)
            # The short name alone can later refer to a different MCP operation.
            bound = []
            for action in actions:
                if action.get("type") == "tool" and "binding" not in action:
                    binding = self._db.execute(
                        "SELECT binding FROM mcp_tool_names WHERE name = ?", (action.get("tool"),)
                    ).fetchone()
                    if binding is not None:
                        action = {**action, "binding": binding["binding"]}
                bound.append(action)
            now = time.time()
            cursor = self._db.execute(
                "INSERT INTO routines (person_id, name, text, trigger, conditions, actions, report, status, "
                "needs_owner, cooldown_minutes, daily_limit, named_limits, created_at, version, uid, "
                "changed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    person_id,
                    name.strip() or "Routine",
                    text.strip(),
                    json.dumps(trigger, ensure_ascii=False),
                    json.dumps(conditions, ensure_ascii=False),
                    json.dumps(bound, ensure_ascii=False),
                    int(report),
                    status,
                    int(needs_owner),
                    cooldown_minutes,
                    daily_limit,
                    " ".join(sorted(named_limits)),
                    now,
                    _random(),
                    _random(),
                    now,
                ),
            )
            # Read back under the same lock. A removed person's routine number can be reused too.
            row = self._db.execute("SELECT * FROM routines WHERE id = ?", (cursor.lastrowid,)).fetchone()
        routine = _routine(row) if row else None
        if routine is None:
            raise RuntimeError("The new routine could not be read back.")
        return routine

    def routine(self, routine_id: int) -> Routine | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM routines WHERE id = ?", (routine_id,)).fetchone()
        return _routine(row) if row else None

    def routines(self, person_id: int | None = None, status: RoutineStatus | None = None) -> list[Routine]:
        query = "SELECT * FROM routines WHERE 1 = 1"
        values: list[object] = []
        if person_id is not None:
            query += " AND person_id = ?"
            values.append(person_id)
        if status is not None:
            query += " AND status = ?"
            values.append(status)
        with self._lock:
            rows = self._db.execute(query + " ORDER BY id", values).fetchall()
        return [_routine(row) for row in rows]

    def active_versions(self) -> frozenset[str]:
        """The versions of the routines that are active at this moment."""
        with self._lock:
            rows = self._db.execute("SELECT version FROM routines WHERE status = 'active'").fetchall()
        return frozenset(str(row["version"]) for row in rows)

    def follow_clock(self) -> None:
        """Bring changes that lie in the future back to now.

        That happens when the clock of the computer was ahead and was set back. Such a routine
        would otherwise wait until the clock gets there again.
        """
        with self._lock, self._db:
            now = time.time()
            self._db.execute("UPDATE routines SET changed_at = ? WHERE changed_at > ?", (now, now))

    def expire_drafts(self, before: float) -> int:
        """Remove drafts from before a point in time that never got their person's yes."""
        with self._lock, self._db:
            return self._db.execute(
                "DELETE FROM routines WHERE status = 'draft' AND confirmed_at IS NULL AND created_at < ?",
                (before,),
            ).rowcount

    def confirm(self, shown: Routine) -> Routine | None:
        """The person said yes, the routine now waits for the owner."""
        with self._lock, self._db:
            return _change(self._db, shown, "confirmed_at = ?", time.time())

    def activate(self, shown: Routine, approved_by: int | None = None) -> Routine | None:
        with self._lock, self._db:
            return activate_in(self._db, shown, approved_by)

    def set_status(
        self, shown: Routine, status: RoutineStatus, by: PairedPerson | None = None
    ) -> Routine | None:
        with self._lock, self._db:
            return _change(self._db, shown, "status = ?", status, by=by)

    def delete(self, shown: Routine, by: PairedPerson | None = None) -> bool:
        with self._lock, self._db:
            return (
                self._db.execute(
                    f"DELETE FROM routines WHERE id = ? AND version = ?{_STILL_PAIRED if by else ''}",  # noqa: S608
                    (shown.id, shown.version, *(by or ())),
                ).rowcount
                > 0
            )

    def record_run(
        self,
        routine: Routine,
        trigger: str,
        conditions: list[dict[str, Any]],
        actions: list[dict[str, Any]],
        result: RunResult,
        *,
        started_at: float | None = None,
        dry_run: bool = False,
    ) -> RoutineRun | None:
        """Log a run of this routine, which also counts for its cooldown and its daily limit.

        The routine may have been changed or paused since. If it is gone, nothing is logged and the
        result is ``None``. Another routine that got its number is not touched. If words of it are
        still being said, ``fill_in`` completes the run.
        """
        started_at = time.time() if started_at is None else started_at
        stored = _if_it_stops(actions)
        with self._lock, self._db:
            cursor = self._db.execute(
                "INSERT INTO routine_runs (routine_id, started_at, trigger, conditions, actions, result, "
                "dry_run) SELECT id, ?, ?, ?, ?, ?, ? FROM routines WHERE id = ? AND uid = ?",
                (
                    started_at,
                    trigger,
                    json.dumps(conditions, ensure_ascii=False),
                    json.dumps(stored, ensure_ascii=False),
                    result if stored == actions else result_of(stored),
                    int(dry_run),
                    routine.id,
                    routine.uid,
                ),
            )
            if cursor.rowcount == 0:
                return None
            if result in EXECUTED:
                self._db.execute("UPDATE routines SET last_run_at = ? WHERE id = ?", (started_at, routine.id))
            self._db.execute(
                "DELETE FROM routine_runs WHERE routine_id = ? AND id NOT IN (SELECT id FROM routine_runs "
                "WHERE routine_id = ? ORDER BY started_at DESC, id DESC LIMIT ?)",
                (routine.id, routine.id, KEEP_RUNS),
            )
            number = int(cursor.lastrowid or 0)
            run = RoutineRun(number, routine.id, started_at, trigger, conditions, actions, result, dry_run)
            # The number may have been the one of a run that was deleted with its routine.
            self._open.pop(number, None)
            if stored != actions:
                self._open[number] = run
        return run

    def fill_in(self, run: RoutineRun) -> None:
        """Store what became of words that were still being said when the run was logged."""
        with self._lock:
            if self._open.get(run.id) is not run:
                return
            stored = _if_it_stops(run.actions)
            with self._db:
                self._db.execute(
                    "UPDATE routine_runs SET actions = ?, result = ? WHERE id = ?",
                    (json.dumps(stored, ensure_ascii=False), result_of(stored), run.id),
                )
            # Only now: if that failed, the running core still knows better than the database.
            if stored == run.actions:
                del self._open[run.id]

    def runs(self, routine_id: int | None = None, limit: int = 50) -> list[RoutineRun]:
        """The newest runs first, of one routine or all."""
        query = "SELECT * FROM routine_runs"
        values: list[object] = []
        if routine_id is not None:
            query += " WHERE routine_id = ?"
            values.append(routine_id)
        query += " ORDER BY started_at DESC, id DESC LIMIT ?"
        values.append(limit)
        with self._lock:
            return [self._as_it_is(_run(row)) for row in self._db.execute(query, values).fetchall()]

    def _as_it_is(self, run: RoutineRun) -> RoutineRun:
        """The run with the words that are still being said. The database says what a stop would leave."""
        if (still := self._open.get(run.id)) is None:
            return run
        actions = [dict(action) for action in still.actions]
        return replace(run, actions=actions, result=result_of(actions))

    def last_run(self, routine: Routine) -> RoutineRun | None:
        """What became of its last start. A dry run is none."""
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM routine_runs WHERE routine_id = ? AND dry_run = 0 "
                "ORDER BY started_at DESC, id DESC LIMIT 1",
                (routine.id,),
            ).fetchone()
            return self._as_it_is(_run(row)) if row else None

    def reserve(self, routine: Routine, start: str) -> bool:
        """Take the one start of a planned time for this routine, before it does anything.

        ``False`` if that start was taken before, also by a check that is still running, or if the
        routine is no longer the active version that was checked. Reserving is no change: the
        version stays, and so does everything that was decided about the routine.
        """
        with self._lock, self._db:
            return (
                self._db.execute(
                    "UPDATE routines SET reserved_start = ? "
                    "WHERE id = ? AND version = ? AND status = 'active' AND reserved_start != ? "
                    "AND reserved_start NOT LIKE ?",
                    (start, routine.id, routine.version, start, f"{UNKNOWN_UNTIL}% {start}"),
                ).rowcount
                > 0
            )

    def executed_since(self, routine_id: int, since: float) -> int:
        """How often the routine really acted since a point in time."""
        marks = ", ".join("?" for _ in EXECUTED)
        with self._lock:
            row = self._db.execute(
                f"SELECT COUNT(*) FROM routine_runs WHERE routine_id = ? AND started_at >= ? "  # noqa: S608
                f"AND dry_run = 0 AND result IN ({marks})",
                (routine_id, since, *EXECUTED),
            ).fetchone()
        return int(row[0])


def add_missing_columns(db: sqlite3.Connection) -> None:
    """Bring the table of a database from before versions, reserved starts or named limits up to date.

    The column for reserved starts and the note that says they are unknown are committed together.
    Python opens no transaction for ``ALTER TABLE`` by itself, so a core stopped in between, or a
    database locked just then, would leave the column without the note, for good.
    """
    own = not db.in_transaction
    if own:
        db.execute("BEGIN IMMEDIATE")
    try:
        columns = [row["name"] for row in db.execute("PRAGMA table_info(routines)")]
        for column, kind in (
            ("version", "TEXT NOT NULL DEFAULT ''"),
            ("uid", "TEXT NOT NULL DEFAULT ''"),
            ("named_limits", "TEXT NOT NULL DEFAULT ''"),
            ("changed_at", "REAL NOT NULL DEFAULT 0"),
            ("reserved_start", "TEXT NOT NULL DEFAULT ''"),
        ):
            if column not in columns:
                db.execute(f"ALTER TABLE routines ADD COLUMN {column} {kind}")
                if column == "reserved_start":
                    forget_starts_in(db, time.time())
    except BaseException:
        if own:
            db.rollback()
        raise
    if own:
        db.commit()


def forget_starts_in(db: sqlite3.Connection, now: float) -> None:
    """Note for every routine that nobody knows which planned times started it up to now.

    That is so in a database from before starts were reserved, and in a copy of a restored copy:
    the first copy could not tell what the instance before it had started, and reserved nothing
    for it. An empty value would say that nothing started. The scheduler then leaves out the second
    of two equal times whose first lay before this moment. A start that is known stays behind the
    note and stays taken. The next reservation replaces both.
    """
    rows = db.execute("SELECT id, reserved_start FROM routines").fetchall()
    db.executemany(
        "UPDATE routines SET reserved_start = ? WHERE id = ?",
        [(f"{UNKNOWN_UNTIL}{now!r} {_last_start(row[1])}".rstrip(), row[0]) for row in rows],
    )


def stop_all_in(db: sqlite3.Connection, now: float) -> int:
    """Pause every routine of a restored database and take back what was approved.

    Since the backup someone may have paused, changed or deleted a routine. So each waits until
    someone resumes it, and one that needs the owner is approved anew with that. One that was
    waiting for the owner's first approval is kept in the same way. A draft without its person's yes
    was an open question and goes. Returns how many had been active or waiting.
    """
    db.execute("DELETE FROM routines WHERE status = 'draft' AND confirmed_at IS NULL")
    stopped = db.execute("SELECT count(*) FROM routines WHERE status != 'paused'").fetchone()[0]
    db.execute("UPDATE routines SET changed_at = ? WHERE status != 'paused'", (now,))
    numbers = [row["id"] for row in db.execute("SELECT id FROM routines")]
    db.executemany(
        "UPDATE routines SET status = 'paused', approved_by = NULL, version = ? WHERE id = ?",
        [(_random(), number) for number in numbers],
    )
    return int(stopped)


def _change(
    db: sqlite3.Connection,
    shown: Routine,
    assignments: str,
    *values: object,
    by: PairedPerson | None = None,
) -> Routine | None:
    """Change exactly the version ``shown`` and return the routine as it is then."""
    rows = db.execute(
        f"UPDATE routines SET {assignments}, version = ?, changed_at = ? "  # noqa: S608
        f"WHERE id = ? AND version = ?{_STILL_PAIRED if by else ''} RETURNING *",
        (*values, _random(), time.time(), shown.id, shown.version, *(by or ())),
    ).fetchall()
    return _routine(rows[0]) if rows else None


def activate_in(
    db: sqlite3.Connection, shown: Routine, approved_by: int | None, *, reviewed: bool = False
) -> Routine | None:
    """Activate a routine within the caller's transaction, see ``ApprovalBook.approve_routine``."""
    return _change(
        db,
        shown,
        "status = 'active', confirmed_at = COALESCE(confirmed_at, ?), "
        "approved_by = COALESCE(?, approved_by), needs_owner = needs_owner OR ?, "
        "actions = COALESCE(?, actions)",
        time.time(),
        approved_by,
        reviewed,
        json.dumps(shown.actions, ensure_ascii=False) if reviewed else None,
    )


def _routine(row: sqlite3.Row) -> Routine:
    return Routine(
        id=row["id"],
        person_id=row["person_id"],
        name=row["name"],
        text=row["text"],
        trigger=json.loads(row["trigger"]),
        conditions=json.loads(row["conditions"]),
        actions=json.loads(row["actions"]),
        report=bool(row["report"]),
        status=row["status"],
        needs_owner=bool(row["needs_owner"]),
        confirmed_at=row["confirmed_at"],
        approved_by=row["approved_by"],
        cooldown_minutes=int(row["cooldown_minutes"]),
        daily_limit=int(row["daily_limit"]),
        named_limits=frozenset(row["named_limits"].split()),
        created_at=row["created_at"],
        last_run_at=row["last_run_at"],
        version=row["version"],
        uid=row["uid"],
        changed_at=float(row["changed_at"]),
        reserved_start=row["reserved_start"],
    )


def _run(row: sqlite3.Row) -> RoutineRun:
    return RoutineRun(
        id=row["id"],
        routine_id=row["routine_id"],
        started_at=row["started_at"],
        trigger=row["trigger"],
        conditions=json.loads(row["conditions"]),
        actions=json.loads(row["actions"]),
        result=row["result"],
        dry_run=bool(row["dry_run"]),
    )


_books: weakref.WeakKeyDictionary[Store, RoutineBook] = weakref.WeakKeyDictionary()
_books_lock = threading.Lock()


def routine_book(store: Store) -> RoutineBook:
    """The routine tables of this database, created on first use."""
    with _books_lock:
        book = _books.get(store)
        if book is None:
            book = _books[store] = RoutineBook(store)
        return book
