"""Providers, who agreed to which of them, and a log of every attempt to ask one.

A consent belongs to one person and one provider and holds that person's own key, encrypted like
every credential (``pebbo.vault``). Its random mark names exactly this consent: a request that began
under it ends when it is withdrawn, also if the person agrees again a moment later. The log says who
asked, when, which host, for how long and how it ended, and never what was asked or answered.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit

from pebbo import row_ids
from pebbo.store import Store

SCHEMA = """
CREATE TABLE IF NOT EXISTS providers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    base_url TEXT NOT NULL,
    model TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS provider_consents (
    id INTEGER PRIMARY KEY,
    provider_id INTEGER NOT NULL REFERENCES providers(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    mark TEXT NOT NULL,
    daily_limit INTEGER NOT NULL,
    agreed_at REAL NOT NULL,
    -- Whether hard questions may also go without being asked to.
    by_itself INTEGER NOT NULL DEFAULT 0,
    UNIQUE (provider_id, person_id)
);
CREATE TABLE IF NOT EXISTS provider_requests (
    id INTEGER PRIMARY KEY,
    provider_id INTEGER REFERENCES providers(id) ON DELETE SET NULL,
    person_id INTEGER REFERENCES people(id) ON DELETE SET NULL,
    host TEXT NOT NULL,
    at REAL NOT NULL,
    seconds REAL,
    outcome TEXT NOT NULL,
    status INTEGER
);
CREATE INDEX IF NOT EXISTS provider_requests_by_person ON provider_requests (person_id, at);
"""

# How a request ended. "open": it is under way, or Pebbo was stopped while it was.
Outcome = Literal["open", "answered", "error", "timeout", "empty", "refused", "stopped"]
# Outcomes after which the provider itself has not done its part.
FAILED: tuple[Outcome, ...] = ("error", "timeout", "empty", "refused")

DAILY_LIMIT = 10
MAX_DAILY_LIMIT = 200
# How long the log is kept.
LOG_SECONDS = 90 * 24 * 3600.0

NOT_HTTPS = "Die Adresse muss mit https:// beginnen."
NOT_PLAIN = "Die Adresse darf weder Benutzername, Passwort noch Zusätze mit ? oder # enthalten."
NOT_OUTSIDE = (
    "Ein Anbieter braucht einen vollständigen Namen im Internet. Rechner zu Hause gehören zu «Rechner»."
)
NOT_A_PATH = "Der Pfad der Adresse stimmt nicht. Er sieht meistens so aus: /v1"
NOT_A_KEY = "Der Schlüssel darf keine Leerzeichen oder Sonderzeichen enthalten."
KEY_OF_ANOTHER = "Dieser Schlüssel gehört schon zu einer anderen Person. Jede Person braucht ihren eigenen."

# A full host name. Its last part starts with a letter, so no spelling of an IP address fits.
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
_HOME_ENDINGS = (".local", ".lan", ".home.arpa", ".internal", ".localdomain", ".localhost", ".home")
_PATH = re.compile(r"(?:/[A-Za-z0-9_~-][A-Za-z0-9._~-]*)*")
_KEY = re.compile(r"[!-~]{8,500}")


@dataclass(frozen=True)
class Provider:
    """An OpenAI-compatible service at an address of the owner's choice. Off until switched on."""

    id: int
    name: str
    base_url: str
    model: str
    enabled: bool

    @property
    def url(self) -> str:
        """The one address questions are sent to."""
        return f"{self.base_url}/chat/completions"

    @property
    def host(self) -> str:
        return urlsplit(self.base_url).hostname or ""


@dataclass(frozen=True)
class Consent:
    provider: Provider
    person_id: int
    mark: str
    daily_limit: int
    agreed_at: float
    # Whether hard questions may also go when the person did not ask for it in that sentence.
    by_itself: bool
    # Empty if it cannot be read, for example because the instance's key is missing.
    key: str = field(repr=False)


@dataclass(frozen=True)
class Request:
    """One attempt to send a question, also if it was stopped before. Without what was asked."""

    id: int
    provider_id: int | None
    person_id: int | None
    host: str
    at: float
    seconds: float | None
    outcome: Outcome
    status: int | None


def provider_address(base_url: str) -> str:
    """The address of a provider as it is stored. The messages are for the owner and never repeat it.

    Raises:
        ValueError: It is not a plain https address of a host on the internet.
    """
    base_url = base_url.strip()
    if any(character in base_url for character in "@?#\\"):  # Also when a password breaks the address.
        raise ValueError(NOT_PLAIN)
    try:
        parts = urlsplit(base_url)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        raise ValueError(NOT_HTTPS) from None
    if parts.scheme != "https":
        raise ValueError(NOT_HTTPS)
    if not _HOST.fullmatch(host) or len(host) > 253 or host.endswith(_HOME_ENDINGS):
        raise ValueError(NOT_OUTSIDE)
    path = parts.path.rstrip("/")
    if not _PATH.fullmatch(path):
        raise ValueError(NOT_A_PATH)
    return f"https://{host}{f':{port}' if port not in (None, 443) else ''}{path}"


class ProviderBook:
    """Thread-safe access to the provider tables."""

    def __init__(self, store: Store) -> None:
        self._db, self._lock = store.extension(SCHEMA)
        self._vault = store.vault
        self._prune()

    # Providers -------------------------------------------------------------

    def add(self, name: str, base_url: str, model: str) -> Provider:
        """Add a provider, switched off. Raises ``ValueError`` for an address Pebbo does not take."""
        base_url = provider_address(base_url)
        with self._lock, self._db:
            row = self._db.execute(
                "INSERT INTO providers (id, name, base_url, model, created_at) "
                "VALUES (?, ?, ?, ?, ?) RETURNING *",
                (
                    row_ids.next_number(self._db, "providers"),
                    name.strip(),
                    base_url,
                    model.strip(),
                    time.time(),
                ),
            ).fetchone()
        return _provider(row)

    def providers(self) -> list[Provider]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM providers ORDER BY id").fetchall()
        return [_provider(row) for row in rows]

    def provider(self, provider_id: int) -> Provider | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM providers WHERE id = ?", (provider_id,)).fetchone()
        return _provider(row) if row else None

    def switch(self, provider_id: int, enabled: bool) -> None:
        with self._lock, self._db:
            self._db.execute("UPDATE providers SET enabled = ? WHERE id = ?", (int(enabled), provider_id))

    def remove(self, provider_id: int) -> bool:
        """Remove a provider with every consent and key."""
        with self._lock, self._db:
            return self._db.execute("DELETE FROM providers WHERE id = ?", (provider_id,)).rowcount > 0

    # Consents --------------------------------------------------------------

    def agree(
        self, provider: Provider, person_id: int, key: str, daily_limit: int, by_itself: bool = False
    ) -> None:
        """Store a person's consent with their own key. An earlier one of theirs ends.

        Raises:
            ValueError: The key is not one, or another person already uses it. For the owner to read.
            LookupError: The provider is not there any more as it was, or the person may not agree.
            VaultError: The key cannot be stored safely.
        """
        key = key.strip()
        if not _KEY.fullmatch(key):
            raise ValueError(NOT_A_KEY)
        others = [c for c in self.consents() if c.provider.id == provider.id and c.person_id != person_id]
        if any(secrets.compare_digest(consent.key, key) for consent in others if consent.key):
            raise ValueError(KEY_OF_ANOTHER)
        with self._vault.writing() as seal:
            fits = self._db.execute(
                "SELECT 1 FROM providers p, people q WHERE p.id = ? AND p.base_url = ? AND p.model = ? "
                "AND q.id = ? AND q.role <> 'child'",
                (provider.id, provider.base_url, provider.model, person_id),
            ).fetchone()
            if fits is None:
                raise LookupError
            self._db.execute(
                "DELETE FROM provider_consents WHERE provider_id = ? AND person_id = ?",
                (provider.id, person_id),
            )
            self._db.execute(
                "INSERT INTO provider_consents "
                "(provider_id, person_id, key, mark, daily_limit, agreed_at, by_itself) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    provider.id,
                    person_id,
                    seal(key),
                    secrets.token_hex(16),
                    daily_limit,
                    time.time(),
                    int(by_itself),
                ),
            )

    def let_go_by_itself(self, provider_id: int, person_id: int, by_itself: bool) -> bool:
        """Change only whether hard questions go without being asked to. False without a consent."""
        with self._lock, self._db:
            return (
                self._db.execute(
                    "UPDATE provider_consents SET by_itself = ? WHERE provider_id = ? AND person_id = ?",
                    (int(by_itself), provider_id, person_id),
                ).rowcount
                > 0
            )

    def withdraw(self, provider_id: int, person_id: int) -> bool:
        with self._lock, self._db:
            return (
                self._db.execute(
                    "DELETE FROM provider_consents WHERE provider_id = ? AND person_id = ?",
                    (provider_id, person_id),
                ).rowcount
                > 0
            )

    def consents(self, person_id: int | None = None) -> list[Consent]:
        """Every consent, or those of one person, in the order of the providers."""
        with self._lock:
            rows = self._db.execute(
                "SELECT p.*, c.person_id, c.key, c.mark, c.daily_limit, c.agreed_at, c.by_itself "
                "FROM provider_consents c JOIN providers p ON p.id = c.provider_id "
                "WHERE ? IS NULL OR c.person_id = ? ORDER BY p.id, c.person_id",
                (person_id, person_id),
            ).fetchall()
        return [
            Consent(
                provider=_provider(row),
                person_id=row["person_id"],
                mark=row["mark"],
                daily_limit=row["daily_limit"],
                agreed_at=row["agreed_at"],
                by_itself=bool(row["by_itself"]),
                key=self._vault.read(row["key"])[0],
            )
            for row in rows
        ]

    def stands(self, mark: str, by_itself: bool) -> bool:
        """Whether exactly this consent still holds: not withdrawn, provider on, no child.

        ``by_itself`` is for a question that nobody asked to send, which needs the second switch too.
        """
        with self._lock:
            return self._stands(mark, by_itself)

    def _stands(self, mark: str, by_itself: bool) -> bool:
        found = self._db.execute(
            "SELECT 1 FROM provider_consents c JOIN providers p ON p.id = c.provider_id "
            "JOIN people q ON q.id = c.person_id WHERE c.mark = ? AND p.enabled = 1 AND q.role <> 'child' "
            "AND (c.by_itself = 1 OR ? = 0)",
            (mark, int(by_itself)),
        )
        return found.fetchone() is not None

    # Requests --------------------------------------------------------------

    def begin(self, consent: Consent, since: float, by_itself: bool = False) -> int | None:
        """Note a request before it goes out. Returns its number, or None if it must not go out.

        ``since`` is the start of the day. Every request counts towards the limit of the day,
        whatever became of it and whichever provider it went to.
        """
        now = time.time()
        with self._lock, self._db:
            if not self._stands(consent.mark, by_itself):
                return None
            if self._count(consent.person_id, since) >= consent.daily_limit:
                return None
            self._delete_old(now)
            cursor = self._db.execute(
                "INSERT INTO provider_requests (provider_id, person_id, host, at, outcome) "
                "VALUES (?, ?, ?, ?, 'open')",
                (consent.provider.id, consent.person_id, consent.provider.host, now),
            )
        return int(cursor.lastrowid or 0)

    def _prune(self) -> None:
        """Delete old lines also when nothing goes out any more: at the start and whenever they are read."""
        with self._lock, self._db:
            self._delete_old(time.time())

    def _delete_old(self, now: float) -> None:
        self._db.execute("DELETE FROM provider_requests WHERE at < ?", (now - LOG_SECONDS,))

    def finish(self, request_id: int, seconds: float, outcome: Outcome, status: int | None = None) -> None:
        with self._lock, self._db:
            self._db.execute(
                "UPDATE provider_requests SET seconds = ?, outcome = ?, status = ? WHERE id = ?",
                (seconds, outcome, status, request_id),
            )

    def used(self, person_id: int, since: float) -> int:
        with self._lock:
            return self._count(person_id, since)

    def _count(self, person_id: int, since: float) -> int:
        found = self._db.execute(
            "SELECT COUNT(*) FROM provider_requests WHERE person_id = ? AND at >= ?", (person_id, since)
        )
        return int(found.fetchone()[0])

    def requests(self, limit: int = 50) -> list[Request]:
        """The latest requests, newest first."""
        self._prune()
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM provider_requests ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_request(row) for row in rows]

    def last(self, provider_id: int, outcomes: tuple[Outcome, ...]) -> Request | None:
        """The provider's latest request that ended in one of these ways."""
        self._prune()
        places = ", ".join("?" for _ in outcomes)
        with self._lock:
            row = self._db.execute(
                f"SELECT * FROM provider_requests WHERE provider_id = ? AND outcome IN ({places}) "  # noqa: S608
                "ORDER BY id DESC LIMIT 1",
                (provider_id, *outcomes),
            ).fetchone()
        return _request(row) if row else None


def end_all_in(db: sqlite3.Connection) -> tuple[int, int]:
    """Switch every provider off and remove every consent with its key, within the caller's transaction.

    For the copy a restore makes: a backup does not know who has withdrawn since (decision 166).
    Returns how many providers were on and how many consents there were.
    """
    switched = db.execute("UPDATE providers SET enabled = 0 WHERE enabled = 1").rowcount
    return switched, db.execute("DELETE FROM provider_consents").rowcount


def _provider(row: sqlite3.Row) -> Provider:
    return Provider(row["id"], row["name"], row["base_url"], row["model"], bool(row["enabled"]))


def _request(row: sqlite3.Row) -> Request:
    return Request(
        id=row["id"],
        provider_id=row["provider_id"],
        person_id=row["person_id"],
        host=row["host"],
        at=row["at"],
        seconds=row["seconds"],
        outcome=row["outcome"],
        status=row["status"],
    )
