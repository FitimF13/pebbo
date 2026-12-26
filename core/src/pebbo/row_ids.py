"""Numbers that are never given out twice (decision 203).

SQLite gives the number of the last deleted row to the next one. A request that comes late or twice,
from a phone that lost the answer or a page that is still open, would then reach somebody or something
else: a deletion takes the wrong entry, a token goes to another service. Every list whose entries are
named by nothing but their number therefore gets it here.
"""

from __future__ import annotations

import secrets
import sqlite3

# The highest number each table ever gave out, also if that row is gone.
SCHEMA = """
CREATE TABLE IF NOT EXISTS used_numbers (
    kind TEXT PRIMARY KEY,
    highest INTEGER NOT NULL
);
"""
KINDS = (
    "people",
    "memories",
    "reminders",
    "phones",
    "devices",
    "mcp_servers",
    "calendar_sources",
    "compute_devices",
    "providers",
)


def next_number(db: sqlite3.Connection, kind: str) -> int | None:
    """The number for a new row. Call it in the transaction that stores the row.

    It writes, so no other process can get the same number.
    """
    if kind not in KINDS:
        raise ValueError(f"Unknown kind {kind!r}.")
    largest = f"(SELECT COALESCE(MAX(id), 0) + 1 FROM {kind})"  # noqa: S608 (one of KINDS)
    row = db.execute(
        f"INSERT INTO used_numbers (kind, highest) VALUES (?, {largest}) "  # noqa: S608
        f"ON CONFLICT (kind) DO UPDATE SET highest = MAX(highest + 1, {largest}) RETURNING highest",
        (kind,),
    ).fetchone()
    return int(row[0])


def start(db: sqlite3.Connection, *, new: bool) -> None:
    """Begin to count, once per database. Call it when ``SCHEMA`` exists, outside a transaction.

    An earlier version did not note the numbers of deleted rows, so its databases skip ahead. A ``new``
    one held nothing before this start, and a list whose table does not exist yet never held anything.
    """

    def uncounted() -> list[str]:
        counted = {row[0] for row in db.execute("SELECT kind FROM used_numbers")}
        return [kind for kind in KINDS if kind not in counted]

    if uncounted():
        with db:
            db.execute("BEGIN IMMEDIATE")
            for kind in uncounted():  # Another process may have been faster.
                known = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?"
                if new or db.execute(known, (kind,)).fetchone() is None:
                    db.execute("INSERT INTO used_numbers (kind, highest) VALUES (?, 0)", (kind,))
                else:
                    _skip(db, kind)


def skip_ahead(db: sqlite3.Connection) -> None:
    """For a restored copy: the instance went on after the backup, and nobody knows how far."""
    for kind in KINDS:
        _skip(db, kind)


def _skip(db: sqlite3.Connection, kind: str) -> None:
    next_number(db, kind)
    step = 2**24 + secrets.randbelow(2**32)  # Far below what JavaScript reads exactly, even repeated.
    db.execute("UPDATE used_numbers SET highest = highest + ? WHERE kind = ?", (step, kind))
