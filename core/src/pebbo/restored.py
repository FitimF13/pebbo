"""What an instance knows about having been restored from a backup.

A restored database carries one row that says so (decision 120). It has two jobs:

- **Holding it back.** Until the owner has reviewed the restored instance and released it
  (``pebbo.setup.restore``), :class:`pebbo.store.Store` refuses to open the database. So nothing
  that uses it can start, whichever way it was started. The row is in the database itself: a copy
  of the directory, or a backup of it, is held back as well.
- **Telling old pages apart.** The control centre has no sign-in, and many of its requests name an
  entry by its number. A page that was open before the restore, at the same address, can mean an
  entry that the restored database does not have, or has as something else. So every restore draws a
  random mark. The core sends it with the answers of the control centre, a page sends back the one it
  got first, and :class:`SamePage` refuses every change with another mark or with none.

An instance that was never restored has no row and no mark, and nothing changes for it.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pebbo import vault

TABLE = "restored_from_backup"
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    only_one INTEGER PRIMARY KEY CHECK (only_one = 1),
    mark TEXT NOT NULL,
    -- unfinished: files are still missing. review: complete, waits for the owner. released: in use.
    state TEXT NOT NULL CHECK (state IN ('unfinished', 'review', 'released')),
    backup_at REAL NOT NULL,
    restored_at REAL NOT NULL,
    released_at REAL
);
"""
State = Literal["unfinished", "review", "released"]

HEADER = "X-Pebbo-Restored"
CONTROL_PATH = "/api/control/"
OLD_PAGE = "Diese Seite ist älter als der Kern. Lade sie bitte neu."


class NotReleased(Exception):
    """A restored instance that the owner has not released yet. The message is safe to show."""

    def __init__(self) -> None:
        super().__init__(
            "This instance was restored from a backup and is not released yet. Review it first with "
            "'pebbo backup review'."
        )


@dataclass(frozen=True)
class Restored:
    mark: str
    state: State
    backup_at: float
    restored_at: float


def mark_in(db: sqlite3.Connection, backup_at: float, now: float) -> None:
    """Mark a database as restored just now, within the caller's transaction. Replaces an earlier mark."""
    db.execute(f"DELETE FROM {TABLE}")  # noqa: S608 (a fixed name, as below)
    db.execute(
        f"INSERT INTO {TABLE} (only_one, mark, state, backup_at, restored_at) "  # noqa: S608
        "VALUES (1, ?, 'unfinished', ?, ?)",
        (secrets.token_hex(16), backup_at, now),
    )


def set_state(db: sqlite3.Connection, state: State, now: float | None = None) -> None:
    db.execute(f"UPDATE {TABLE} SET state = ?, released_at = ?", (state, now))  # noqa: S608


def found_in(db: sqlite3.Connection) -> Restored | None:
    """What an open database says about its restore, or ``None`` if it never was restored."""
    if not vault.has_table(db, TABLE):
        return None
    row = db.execute(f"SELECT mark, state, backup_at, restored_at FROM {TABLE}").fetchone()  # noqa: S608
    return Restored(str(row[0]), row[1], float(row[2]), float(row[3])) if row else None


def held(database: Path) -> bool:
    """Whether this database waits for its release. Changes nothing.

    A database that cannot be read counts as not held here. :class:`pebbo.store.Store` looks again
    when it opens the database, and is the one that decides.
    """
    if not database.exists():
        return False
    try:
        with closing(vault.read_only(database)) as db:
            found = found_in(db)
    except sqlite3.Error:
        return False
    return found is not None and found.state != "released"


class SamePage:
    """ASGI middleware that refuses changes from control centre pages of before the restore."""

    def __init__(self, app: ASGIApp, mark: str) -> None:
        self._app = app
        self._mark = mark.encode("ascii")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not str(scope.get("path", "")).startswith(CONTROL_PATH):
            await self._app(scope, receive, send)
            return

        async def answer(message: Message) -> None:
            if message["type"] == "http.response.start" and self._mark:
                own = (HEADER.lower().encode("ascii"), self._mark)
                message = {**message, "headers": [*message.get("headers", []), own]}
            await send(message)

        name = HEADER.lower().encode("ascii")
        sent = [bytes(value) for key, value in scope.get("headers", []) if key.lower() == name]
        if scope.get("method") not in ("GET", "HEAD") and sent != ([self._mark] if self._mark else []):
            body = json.dumps({"detail": OLD_PAGE}, ensure_ascii=False).encode("utf-8")
            headers = [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ]
            await answer({"type": "http.response.start", "status": 409, "headers": headers})
            await send({"type": "http.response.body", "body": body})
            return
        await self._app(scope, receive, answer)
