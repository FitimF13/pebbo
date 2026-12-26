"""Approvals, the owner's rules and the audit log, in their own tables of the instance database.

An approval moves from ``pending`` to exactly one end state. Every change of state is a single
statement that names the state it expects, so two decisions at the same moment cannot both win,
and an approval that was used, withdrawn or has expired can never run.

A decision names an approval by its number, and a client may send one long after it showed the
request. Keep issued numbers even after removal. For numbers a restored backup has never seen
there is only the protection of a fresh random draw (:func:`new_id`).
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pebbo import mcp_names
from pebbo.routines.storage import Routine, activate_in
from pebbo.store import Store

# allow: runs without asking. confirm: the person who asked confirms it on their own phone.
# owner: only the owner approves it. refuse: never runs. Later ones are stricter.
Policy = Literal["allow", "confirm", "owner", "refuse"]
POLICIES: tuple[Policy, ...] = ("allow", "confirm", "owner", "refuse")

# pending: waits for the approver. executing: approved and running, which uses the approval up.
# done and failed: it ran. denied: the approver or the owner said no. revoked: the person who
# asked withdrew it. expired: nobody decided in time. invalid: something it was bound to changed
# before the call was sent, so nothing ran. Only after a restart may it have: the database can be a
# backup from before the decision (``outcome`` is then ``restart``).
Status = Literal["pending", "executing", "done", "failed", "denied", "revoked", "expired", "invalid"]
CLOSED: tuple[Status, ...] = ("done", "failed", "denied", "revoked", "expired", "invalid")

KEEP_CLOSED = 500
KEEP_AUDIT = 5000

SCHEMA = """
CREATE TABLE IF NOT EXISTS approval_ids (
    id INTEGER PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS approval_rules (
    -- The order in the table. Only ``id`` leaves the core, see new_id().
    seq INTEGER PRIMARY KEY,
    id INTEGER NOT NULL UNIQUE,
    tool TEXT NOT NULL DEFAULT '',
    device TEXT NOT NULL DEFAULT '',
    policy TEXT NOT NULL CHECK (policy IN ('allow', 'confirm', 'owner', 'refuse')),
    -- What the rule was made for. A rule relaxes only that, see pebbo.approvals.policy.
    domain TEXT NOT NULL DEFAULT '',
    definition TEXT NOT NULL DEFAULT '',
    -- The original fingerprint for an existing routine grant. NULL until checked.
    previous_definition TEXT,
    source TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    UNIQUE (tool, device)
);
CREATE TABLE IF NOT EXISTS approvals (
    seq INTEGER PRIMARY KEY,
    id INTEGER NOT NULL UNIQUE,
    tool TEXT NOT NULL,
    source TEXT NOT NULL,
    arguments TEXT NOT NULL,
    targets TEXT NOT NULL,
    policy TEXT NOT NULL CHECK (policy IN ('confirm', 'owner')),
    reason TEXT NOT NULL,
    origin TEXT NOT NULL,
    -- The hash of the token of the phone or body the request came from, or ''. Never the token.
    pairing TEXT NOT NULL DEFAULT '',
    -- The version of the routine whose run asked, or ''. See Approval.routine.
    routine TEXT NOT NULL DEFAULT '',
    -- The recognised voices the request rests on. See Voices.
    voices TEXT NOT NULL DEFAULT '[]',
    actor_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    requester_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    approver_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    digest TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'executing', 'done', 'failed', 'denied',
        'revoked', 'expired', 'invalid')),
    outcome TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    decided_at REAL,
    decided_by INTEGER REFERENCES people(id) ON DELETE SET NULL,
    decided_via TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS approvals_by_status ON approvals (status, expires_at);
-- The MCP servers the owner named as the home's Home Assistant, each with the address it had then.
CREATE TABLE IF NOT EXISTS approval_homes (
    server_id INTEGER PRIMARY KEY,
    anchor TEXT NOT NULL,
    marked_at REAL NOT NULL
);
-- What the owner approved with a routine: one fingerprint per step, see Approvals.approve_routine.
CREATE TABLE IF NOT EXISTS approval_grants (
    routine_id INTEGER NOT NULL,
    digest TEXT NOT NULL,
    approved_by INTEGER NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (routine_id, digest)
);
-- No foreign keys: the log outlives the approvals and the people it names.
CREATE TABLE IF NOT EXISTS approval_audit (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    event TEXT NOT NULL,
    approval_id INTEGER,
    tool TEXT NOT NULL DEFAULT '',
    targets TEXT NOT NULL DEFAULT '',
    person_id INTEGER,
    via TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT ''
);
"""


# The recognised voices a request rests on: people by number, with the voice epoch they were heard
# under (``Person.voice_epoch``). Each group stands for one thing that needed a voice: who asked
# aloud, whose coming or going started a routine, or a condition about people at home. Any voice of a
# group was enough for it alone. The store counts epochs from the start of the core, and no open
# request outlives that either.
Voices = list[dict[int, int]]


def voices_stand(voices: Voices, epoch_of: Callable[[int], int]) -> bool:
    """Whether every group still has a voice that was not deleted since."""
    return all(any(epoch_of(number) == epoch for number, epoch in group.items()) for group in voices)


def _voices(text: str) -> Voices:
    """The stored voices. What cannot be read becomes a group without a voice, which never stands."""
    try:
        groups = json.loads(text)
        if isinstance(groups, list) and all(
            type(epoch) is int for group in groups for epoch in group.values()
        ):
            return [{int(number): epoch for number, epoch in group.items()} for group in groups]
    except (ValueError, AttributeError):
        pass
    return [{}]


class NumberUnavailable(ValueError):
    """No fresh request or rule number could be reserved."""


def new_id() -> int:
    """A random positive integer that JavaScript still reads exactly."""
    return secrets.randbelow(2**53 - 1) + 1


def _reserve(db: sqlite3.Connection) -> int:
    """Reserve a number within the same transaction as the request or rule, or fail closed."""
    try:
        number = new_id()
    except Exception:
        raise NumberUnavailable from None
    if type(number) is not int or not 0 < number < 2**53:
        raise NumberUnavailable
    if not db.execute("INSERT OR IGNORE INTO approval_ids (id) VALUES (?)", (number,)).rowcount:
        raise NumberUnavailable
    return number


@dataclass(frozen=True)
class Rule:
    """What the owner decided for a tool, a device, or a tool on one device."""

    id: int
    # A tool's name in the registry, or "" for every tool.
    tool: str
    # A device's name in lower case, or "" for every device.
    device: str
    policy: Policy
    # The device (kind and room), the definition of the tool and the source the rule was made
    # for. Empty when the rule was not made for one known thing, so it can only tighten.
    domain: str
    definition: str
    source: str
    updated_at: float
    previous_definition: str | None = None


@dataclass(frozen=True)
class Approval:
    """One request to run exactly one call, once."""

    id: int
    tool: str
    source: str
    # The exact arguments. Removed when the approval is closed.
    arguments: dict[str, Any]
    # The devices the call reaches, each as {"name", "domain", "area", "kind"}.
    targets: list[dict[str, str]]
    policy: Policy
    # Why it needs an approval, as a code (see pebbo.approvals.policy).
    reason: str
    # Where the request came from: "voice", "phone:<id>", "routine:<id>" or "".
    origin: str
    # The hash of the token of the phone or body the request came from, or "". It names that one
    # pairing: when it ends, the request ends with it.
    pairing: str
    # The version of the routine whose run asked, or "" (``Routine.version``). The number in
    # ``origin`` can be another routine's by now, and the same routine can have been paused or
    # changed since. Only a run of exactly this version, while it is active, stands behind the
    # request. A request of a routine without it is from before this was stored and is void.
    routine: str
    # The recognised voices that caused the request. It ends once a group has none left.
    voices: Voices
    # Whose permissions the call uses, who asked for it and who is meant to approve it.
    actor_id: int
    requester_id: int
    approver_id: int
    digest: str
    status: Status
    outcome: str
    created_at: float
    expires_at: float
    decided_at: float | None
    decided_by: int | None
    decided_via: str


@dataclass(frozen=True)
class AuditEntry:
    id: int
    at: float
    # requested, refused, approved, executed, failed, denied, revoked, expired, invalid, rule.
    event: str
    approval_id: int | None
    tool: str
    # The names of the devices, never the arguments.
    targets: str
    person_id: int | None
    via: str
    # A code, never something a person said or a tool returned.
    detail: str


class ApprovalBook:
    """Thread-safe access to the approval tables."""

    def __init__(self, store: Store) -> None:
        self._store: Store = weakref.proxy(store)
        self._db, self._lock = store.extension(SCHEMA)
        with self._lock, self._db:
            add_missing_columns(self._db)
        store.when_a_voice_ends(self._end_with_voice)

    # Rules ----------------------------------------------------------------

    def bind_previous_tools(
        self, attempted: dict[int, float], active: set[str], definitions: dict[str, tuple[str, str]]
    ) -> None:
        """Bind old steps and rules for a tool against the same complete set of server listings."""
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            # A new entry (also one reusing a deleted number) can arrive during the last listing.
            enabled = self._db.execute("SELECT id, created_at FROM mcp_servers WHERE enabled")
            if any(attempted.get(number) != created for number, created in enabled):
                return
            unique = mcp_names.unique_bindings(self._db, active)
            mcp_names.bind_older_steps(self._db, unique)
            for name, (previous, current) in definitions.items():
                if name not in unique:
                    continue
                # Check once. A later replacement under the same short name must never get a
                # second chance to match an old fingerprint. No owner decision changes here.
                self._db.execute(
                    "UPDATE approval_rules SET "
                    "previous_definition = CASE WHEN definition = ? THEN definition ELSE '' END, "
                    "definition = CASE WHEN definition = ? THEN ? ELSE definition END "
                    "WHERE tool = ? AND previous_definition IS NULL "
                    "AND updated_at >= ? AND definition != ?",
                    (previous, previous, current, name, unique[name][1], current),
                )

    def rules(self) -> list[Rule]:
        with self._lock:
            return self._rules_locked()

    def _rules_locked(self) -> list[Rule]:
        return [_rule(row) for row in self._db.execute("SELECT * FROM approval_rules ORDER BY seq")]

    def servers(self) -> list[tuple[int, str, str]]:
        with self._lock:
            return mcp_names.addresses(self._db)

    def set_rule(
        self,
        tool: str,
        device: str,
        policy: Policy,
        domain: str,
        definition: str,
        source: str,
        servers: list[tuple[int, str, str]] | None = None,
    ) -> Rule:
        """Add the rule for this tool and device, or replace it.

        A replaced rule gets a new number, so removing the old one cannot take the new one away.
        ``servers`` are the entries before the devices were read. If one changed since, the rule
        relaxes nothing, because the device may have been one of the server before.
        """
        with self._lock, self._db:
            number = _reserve(self._db)
            if device and servers is not None and servers != mcp_names.addresses(self._db):
                source = ""
            self._db.execute("DELETE FROM approval_rules WHERE tool = ? AND device = ?", (tool, device))
            self._db.execute(
                "INSERT INTO approval_rules (id, tool, device, policy, domain, definition, source, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (number, tool, device, policy, domain, definition, source, time.time()),
            )
            row = self._db.execute(
                "SELECT * FROM approval_rules WHERE tool = ? AND device = ?", (tool, device)
            ).fetchone()
        return _rule(row)

    def remove_rule(self, rule_id: int) -> Rule | None:
        with self._lock, self._db:
            row = self._db.execute("SELECT * FROM approval_rules WHERE id = ?", (rule_id,)).fetchone()
            if row is None:
                return None
            self._db.execute("DELETE FROM approval_rules WHERE id = ?", (rule_id,))
        return _rule(row)

    # Home Assistant ---------------------------------------------------------

    def home(self, server_id: int) -> str:
        """What the owner named as the home's Home Assistant under this number, or ""."""
        with self._lock:
            row = self._db.execute(
                "SELECT anchor FROM approval_homes WHERE server_id = ?", (server_id,)
            ).fetchone()
        return str(row["anchor"]) if row else ""

    def set_home(self, server_id: int, anchor: str) -> None:
        """Remember, or with an empty ``anchor`` forget, that a server is the home's Home Assistant."""
        with self._lock, self._db:
            change_home(self._db, server_id, lambda _word: anchor)

    def change_home(self, server_id: int, url: str, change: Callable[[str], str]) -> bool:
        """Change what the owner named, as :func:`change_home`, while the entry has this address."""
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            row = self._db.execute("SELECT url FROM mcp_servers WHERE id = ?", (server_id,)).fetchone()
            if row is None or row["url"] != url:
                return False
            change_home(self._db, server_id, change)
        return True

    # Routines ---------------------------------------------------------------

    def approve_routine(
        self,
        shown: Routine,
        digests: set[str],
        approved_by: int,
        now: float,
        *,
        checked: tuple[int, list[Rule]] | None = None,
    ) -> Routine | None:
        """Activate a routine the owner approved and replace what they approved with it.

        All of it is stored or nothing, also in the log. ``None`` means that the routine is no
        longer the version the owner approved. Then nothing changes.
        """
        with self._lock, self._db:
            if checked is not None:
                # Keep another writer from changing the owner or rules after the comparison.
                self._db.execute("BEGIN IMMEDIATE")
                epoch, rules = checked
                owner = self._db.execute(
                    "SELECT id FROM people WHERE id = ? AND role = 'owner'", (approved_by,)
                ).fetchone()
                if (
                    not owner
                    or epoch != self._store.voice_epoch_locked(approved_by)
                    or rules != self._rules_locked()
                ):
                    return None
            routine = activate_in(self._db, shown, approved_by, reviewed=checked is not None)
            if routine is None:
                return None
            self._db.execute("DELETE FROM approval_grants WHERE routine_id = ?", (shown.id,))
            self._db.executemany(
                "INSERT INTO approval_grants (routine_id, digest, approved_by, created_at) "
                "VALUES (?, ?, ?, ?)",
                [(shown.id, digest, approved_by, now) for digest in sorted(digests)],
            )
            if digests or checked is not None:
                self._add_log("routine", person_id=approved_by, via=f"routine:{shown.id}", now=now)
        return routine

    def granted(self, routine_id: int, approved_by: int) -> set[str]:
        with self._lock:
            rows = self._db.execute(
                "SELECT digest FROM approval_grants WHERE routine_id = ? AND approved_by = ?",
                (routine_id, approved_by),
            ).fetchall()
        return {str(row["digest"]) for row in rows}

    # Approvals ------------------------------------------------------------

    def add(
        self,
        *,
        tool: str,
        source: str,
        arguments: dict[str, Any],
        targets: list[dict[str, str]],
        policy: Policy,
        reason: str,
        origin: str,
        pairing: str,
        routine: str,
        voices: Voices,
        actor_id: int,
        requester_id: int,
        approver_id: int,
        digest: str,
        now: float,
        expires_at: float,
        max_open: int,
    ) -> tuple[Approval | None, bool]:
        """Open an approval. Returns it and whether it is new.

        The same call that is still waiting is returned instead of a second one. ``None`` means
        the person already has ``max_open`` requests waiting. A revoked voice raises ``LookupError``.
        """
        with self._lock, self._db:
            # The control API can reset a voice on another thread. Both writes share this lock.
            if not voices_stand(voices, self._store.voice_epoch_locked):
                raise LookupError("The voice this was recognised by was deleted.")
            row = self._db.execute(
                "SELECT * FROM approvals WHERE digest = ? AND status = 'pending' AND expires_at > ?",
                (digest, now),
            ).fetchone()
            if row is not None:
                return _approval(row), False
            waiting = self._db.execute(
                "SELECT COUNT(*) FROM approvals WHERE requester_id = ? AND status = 'pending' "
                "AND expires_at > ?",
                (requester_id, now),
            ).fetchone()
            if int(waiting[0]) >= max_open:
                return None, False
            number = _reserve(self._db)
            self._db.execute(
                "INSERT INTO approvals (id, tool, source, arguments, targets, policy, reason, origin, "
                "pairing, routine, voices, actor_id, requester_id, approver_id, digest, status, created_at, "
                "expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                (
                    number,
                    tool,
                    source,
                    json.dumps(arguments, ensure_ascii=False),
                    json.dumps(targets, ensure_ascii=False),
                    policy,
                    reason,
                    origin,
                    pairing,
                    routine,
                    json.dumps(voices),
                    actor_id,
                    requester_id,
                    approver_id,
                    digest,
                    now,
                    expires_at,
                ),
            )
            row = self._db.execute("SELECT * FROM approvals WHERE id = ?", (number,)).fetchone()
        return _approval(row), True

    def approval(self, approval_id: int) -> Approval | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        return _approval(row) if row else None

    def approvals(self, *, since: float = 0.0, limit: int = 100) -> list[Approval]:
        """The waiting approvals first, then those closed since a point in time, newest first."""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM approvals WHERE status IN ('pending', 'executing') "
                "OR COALESCE(decided_at, created_at) >= ? "
                "ORDER BY status IN ('pending', 'executing') DESC, seq DESC LIMIT ?",
                (since, limit),
            ).fetchall()
        return [_approval(row) for row in rows]

    def claim(self, approval_id: int, decided_by: int, via: str, now: float) -> bool:
        """Use a waiting approval up. Only one caller ever gets ``True`` for an approval."""
        with self._lock, self._db:
            return (
                self._db.execute(
                    "UPDATE approvals SET status = 'executing', decided_at = ?, decided_by = ?, "
                    "decided_via = ? WHERE id = ? AND status = 'pending' AND expires_at > ?",
                    (now, decided_by, via, approval_id, now),
                ).rowcount
                > 0
            )

    def close(
        self,
        approval_id: int,
        status: Status,
        now: float,
        decided_by: int | None = None,
        via: str = "",
        outcome: str = "",
    ) -> bool:
        """End a waiting approval without running it. ``False`` if it was no longer waiting."""
        with self._lock, self._db:
            return self._close(approval_id, status, now, decided_by, via, outcome)

    def _close(
        self, approval_id: int, status: Status, now: float, decided_by: int | None, via: str, outcome: str
    ) -> bool:
        """See :meth:`close`. Call it with the lock held, in a transaction."""
        return (
            self._db.execute(
                "UPDATE approvals SET status = ?, arguments = '{}', decided_at = ?, decided_by = ?, "
                "decided_via = ?, outcome = ? WHERE id = ? AND status = 'pending'",
                (status, now, decided_by, via, outcome, approval_id),
            ).rowcount
            > 0
        )

    def _end_with_voice(self) -> None:
        """Close and log what waits without the voices it rests on, in the step that deletes one.

        The store calls it with the lock held. A call that was approved but not sent yet is stopped
        by its last check, which compares the voice epochs.
        """
        now = time.time()
        rows = self._db.execute("SELECT * FROM approvals WHERE status = 'pending' ORDER BY seq").fetchall()
        for approval in map(_approval, rows):
            if not voices_stand(approval.voices, self._store.voice_epoch_locked):
                self._close(approval.id, "invalid", now, None, "", "voice")
                names = "; ".join(target["name"] for target in approval.targets)
                add_log_in(self._db, (now, "invalid", approval.id, approval.tool, names, None, "", "voice"))

    def pending_of_routines(self) -> list[Approval]:
        """The waiting requests that a routine asked for."""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM approvals WHERE status = 'pending' AND origin LIKE 'routine:%' ORDER BY seq"
            ).fetchall()
        return [_approval(row) for row in rows]

    def end_with_routine(self, approval: Approval, now: float) -> None:
        """Close and log a waiting request whose routine is no longer active as it ran.

        In one step, so a log entry that cannot be written is made up for with the request.
        """
        with self._lock, self._db:
            if self._close(approval.id, "invalid", now, None, "", "routine"):
                names = "; ".join(target["name"] for target in approval.targets)
                add_log_in(self._db, (now, "invalid", approval.id, approval.tool, names, None, "", "routine"))

    def finish(self, approval_id: int, status: Status, outcome: str) -> None:
        """Record how an approved call went, or why it was not sent after all (``invalid``).
        Its arguments are no longer needed."""
        with self._lock, self._db:
            self._db.execute(
                "UPDATE approvals SET status = ?, outcome = ?, arguments = '{}' "
                "WHERE id = ? AND status = 'executing'",
                (status, outcome, approval_id),
            )

    def expire(self, now: float, due: set[int]) -> None:
        """Close and log each expired request together so a failed write can be retried."""
        with self._lock, self._db:
            rows = self._db.execute(
                "UPDATE approvals SET status = 'expired', arguments = '{}', decided_at = ? "
                "WHERE status = 'pending' AND (expires_at <= ? OR id IN (SELECT value FROM json_each(?))) "
                "RETURNING id, tool, targets",
                (now, now, json.dumps(list(due))),
            ).fetchall()
            for row in rows:
                self._add_log(
                    "expired",
                    approval_id=row["id"],
                    tool=row["tool"],
                    targets="; ".join(target["name"] for target in json.loads(row["targets"])),
                    now=now,
                )
            self._db.execute(
                "DELETE FROM approvals WHERE status NOT IN ('pending', 'executing') AND seq NOT IN "
                "(SELECT seq FROM approvals WHERE status NOT IN ('pending', 'executing') "
                "ORDER BY seq DESC LIMIT ?)",
                (KEEP_CLOSED,),
            )

    def end_open(self, now: float) -> list[Approval]:
        """Close every approval that is still open when the core starts or stops, and return them as closed.

        One that was running is never run again. One that was waiting is void: the database may be
        a restored backup, and what is waiting in it may have been denied or used since.
        """
        with self._lock, self._db:
            return end_open_in(self._db, now)

    # Audit ----------------------------------------------------------------

    def log(
        self,
        event: str,
        *,
        approval_id: int | None = None,
        tool: str = "",
        targets: str = "",
        person_id: int | None = None,
        via: str = "",
        detail: str = "",
        now: float | None = None,
    ) -> None:
        with self._lock, self._db:
            self._add_log(
                event,
                approval_id=approval_id,
                tool=tool,
                targets=targets,
                person_id=person_id,
                via=via,
                detail=detail,
                now=now,
            )

    def _add_log(
        self,
        event: str,
        *,
        approval_id: int | None = None,
        tool: str = "",
        targets: str = "",
        person_id: int | None = None,
        via: str = "",
        detail: str = "",
        now: float | None = None,
    ) -> None:
        """Add an entry within the caller's transaction."""
        at = time.time() if now is None else now
        add_log_in(self._db, (at, event, approval_id, tool, targets, person_id, via, detail))

    def audit(self, limit: int = 100) -> list[AuditEntry]:
        """The newest entries first."""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM approval_audit ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            AuditEntry(
                row["id"],
                row["at"],
                row["event"],
                row["approval_id"],
                row["tool"],
                row["targets"],
                row["person_id"],
                row["via"],
                row["detail"],
            )
            for row in rows
        ]


def add_missing_columns(db: sqlite3.Connection) -> None:
    """Upgrade requests that predate routine versions or voice checks, their numbers and older tool rules.

    Within the caller's transaction. What waits in such a database names no version, so a request
    of a routine in it stays void. Any other ends when the core starts.
    """
    columns = [row["name"] for row in db.execute("PRAGMA table_info(approvals)")]
    if "routine" not in columns:
        db.execute("ALTER TABLE approvals ADD COLUMN routine TEXT NOT NULL DEFAULT ''")
    if "voices" not in columns:
        db.execute("ALTER TABLE approvals ADD COLUMN voices TEXT NOT NULL DEFAULT '[]'")
    # Older installations still know the current numbers and some earlier ones in the log.
    db.execute(
        "INSERT OR IGNORE INTO approval_ids SELECT id FROM approvals UNION ALL "
        "SELECT id FROM approval_rules UNION ALL "
        "SELECT approval_id FROM approval_audit WHERE approval_id IS NOT NULL"
    )
    # Earlier releases left the number of a removed person in the log. The next profile can get it.
    db.execute(
        "UPDATE approval_audit SET person_id = NULL "
        "WHERE person_id IS NOT NULL AND person_id NOT IN (SELECT id FROM people)"
    )
    rules = [row["name"] for row in db.execute("PRAGMA table_info(approval_rules)")]
    if rules and "previous_definition" not in rules:
        db.execute("ALTER TABLE approval_rules ADD COLUMN previous_definition TEXT")


def add_log_in(
    db: sqlite3.Connection, entry: tuple[float, str, int | None, str, str, int | None, str, str]
) -> None:
    """Add a log entry, as the columns of the table after its number, within the caller's transaction."""
    # If the request disappeared with a participant after dispatch, the person number
    # may already name someone else. Check in the insert that records the outcome.
    at, event, request, tool, targets, person, via, detail = entry
    db.execute(
        "INSERT INTO approval_audit (at, event, approval_id, tool, targets, person_id, via, detail) "
        "VALUES (?, ?, ?, ?, ?, "
        "CASE WHEN ? IS NULL OR EXISTS (SELECT 1 FROM approvals WHERE id = ?) THEN ? END, ?, ?)",
        (at, event, request, tool, targets, request, request, person, via, detail),
    )
    db.execute(
        "DELETE FROM approval_audit WHERE id NOT IN (SELECT id FROM approval_audit ORDER BY id DESC LIMIT ?)",
        (KEEP_AUDIT,),
    )


def change_home(db: sqlite3.Connection, server_id: int, change: Callable[[str], str]) -> None:
    """Change what the owner named as the home's Home Assistant, in the caller's transaction.

    ``change`` gets the word stored now, "" if there is none, and returns the one that holds after.
    """
    row = db.execute("SELECT anchor FROM approval_homes WHERE server_id = ?", (server_id,)).fetchone()
    before = str(row["anchor"]) if row else ""
    word = change(before)
    if word == before:
        return
    db.execute("DELETE FROM approval_homes WHERE server_id = ?", (server_id,))
    if word:
        db.execute(
            "INSERT INTO approval_homes (server_id, anchor, marked_at) VALUES (?, ?, ?)",
            (server_id, word, time.time()),
        )


def end_open_in(db: sqlite3.Connection, now: float) -> list[Approval]:
    """See :meth:`ApprovalBook.end_open`. Within the caller's transaction."""
    rows = db.execute(
        "UPDATE approvals SET status = 'failed', outcome = 'interrupted', arguments = '{}' "
        "WHERE status = 'executing' RETURNING *"
    ).fetchall()
    rows += db.execute(
        "UPDATE approvals SET status = 'invalid', outcome = 'restart', arguments = '{}', "
        "decided_at = ? WHERE status = 'pending' RETURNING *",
        (now,),
    ).fetchall()
    return [_approval(row) for row in sorted(rows, key=lambda row: row["seq"])]


def void_in(db: sqlite3.Connection, now: float) -> int:
    """End what a restored database still holds of earlier decisions. Returns how many calls were open.

    Waiting requests, calls that were running and everything approved with a routine. The owner's
    rules stay for the owner to review, but get new numbers, so a page from before the restore
    cannot remove one.
    """
    ended = end_open_in(db, now)
    for approval in ended:
        names = "; ".join(target["name"] for target in approval.targets)
        entry = (now, approval.status, approval.id, approval.tool, names, None, "", approval.outcome)
        add_log_in(db, entry)
    db.execute("DELETE FROM approval_grants")
    rules = db.execute("SELECT seq FROM approval_rules").fetchall()
    db.executemany(
        "UPDATE approval_rules SET id = ? WHERE seq = ?", [(_reserve(db), row["seq"]) for row in rules]
    )
    return len(ended)


def _rule(row: sqlite3.Row) -> Rule:
    return Rule(
        row["id"],
        row["tool"],
        row["device"],
        row["policy"],
        row["domain"],
        row["definition"],
        row["source"],
        row["updated_at"],
        row["previous_definition"],
    )


def _approval(row: sqlite3.Row) -> Approval:
    return Approval(
        id=row["id"],
        tool=row["tool"],
        source=row["source"],
        arguments=json.loads(row["arguments"]),
        targets=json.loads(row["targets"]),
        policy=row["policy"],
        reason=row["reason"],
        origin=row["origin"],
        pairing=row["pairing"],
        routine=row["routine"],
        voices=_voices(row["voices"]),
        actor_id=row["actor_id"],
        requester_id=row["requester_id"],
        approver_id=row["approver_id"],
        digest=row["digest"],
        status=row["status"],
        outcome=row["outcome"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        decided_at=row["decided_at"],
        decided_by=row["decided_by"],
        decided_via=row["decided_via"],
    )


_books: weakref.WeakKeyDictionary[Store, ApprovalBook] = weakref.WeakKeyDictionary()
_books_lock = threading.Lock()


def approval_book(store: Store) -> ApprovalBook:
    """The approval tables of this database, created on first use."""
    with _books_lock:
        book = _books.get(store)
        if book is None:
            book = _books[store] = ApprovalBook(store)
        return book
