"""Two Pebbos: a home and an office instance, each with its own data, joined by handoffs.

Instances pair once with a six-digit code, like bodies do. Each side then holds a token for
calling the other. The only thing one instance can send the other is a handoff that a person
prepared and the owner approved in the control centre; neither can read the other's data.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
import urllib.error
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from loguru import logger

from pebbo import row_ids
from pebbo.languages import Phrase, within
from pebbo.local_http import SHORT_ANSWER, fetch, server_url
from pebbo.store import Store
from pebbo.vault import NOT_STORED, VaultError

INVITE_SECONDS = 10 * 60
_INSERT_PEER = (
    "INSERT INTO peers (id, name, address, outgoing_token, incoming_token_hash, created_at) "
    "VALUES (?, ?, ?, ?, ?, ?)"
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS peer_invites (
    code TEXT PRIMARY KEY, -- Its hash.
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS peers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    address TEXT NOT NULL,
    -- Used to call the other instance, so it is stored encrypted (pebbo.vault). The token the
    -- other instance calls us with is only checked and stays a hash.
    outgoing_token TEXT NOT NULL,
    incoming_token_hash TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS handoffs (
    id INTEGER PRIMARY KEY,
    peer_id INTEGER REFERENCES peers(id) ON DELETE SET NULL,
    peer_name TEXT NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('out', 'in')),
    person_name TEXT NOT NULL,
    content TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'sent', 'rejected', 'failed', 'received')),
    created_at REAL NOT NULL,
    decided_at REAL
);
-- Each end records its own people. Nobody sends a directory to the other instance.
CREATE TABLE IF NOT EXISTS handoff_people (
    peer_id INTEGER NOT NULL REFERENCES peers(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    PRIMARY KEY (peer_id, person_id)
);
-- Keep the original handoffs table readable as it stands, also during a restore. The delivery
-- identity outlives the pairing and grants no permission. There is no message text here.
CREATE TABLE IF NOT EXISTS handoff_ids (
    handoff_id INTEGER PRIMARY KEY REFERENCES handoffs(id),
    delivery TEXT NOT NULL UNIQUE,
    receipt_digest TEXT
);
-- Only this connection runs the rules shipped with the core. No trigger goes into a backup.
CREATE TEMP TRIGGER IF NOT EXISTS handoff_person_changed AFTER UPDATE OF role ON main.people
WHEN OLD.role <> NEW.role
BEGIN
    DELETE FROM handoff_people WHERE person_id = OLD.id;
END;
CREATE TEMP TRIGGER IF NOT EXISTS handoff_peer_changed
AFTER UPDATE OF name, address, incoming_token_hash ON main.peers
BEGIN
    DELETE FROM handoff_people WHERE peer_id = OLD.id;
END;
-- ON DELETE SET NULL leaves the decision for the unpair or restore to close and count.
CREATE TEMP TRIGGER IF NOT EXISTS handoff_changed
AFTER UPDATE OF peer_id, peer_name, person_name, content, direction ON main.handoffs
WHEN NEW.status = 'pending' AND NEW.peer_id IS NOT NULL
BEGIN
    UPDATE handoffs SET status = 'failed', decided_at = unixepoch() WHERE id = OLD.id;
END;
-- Only a draft of this format loses its text and recipient when it closes. A draft of an earlier
-- core has no delivery identifier: it can never be sent and stays readable as it was written,
-- also when its pairing is gone. A restore empties what it closes itself (pebbo.setup.restore).
CREATE TEMP TRIGGER IF NOT EXISTS handoff_closed AFTER UPDATE OF status ON main.handoffs
WHEN OLD.status = 'pending' AND NEW.status <> 'pending'
    AND EXISTS (SELECT 1 FROM handoff_ids WHERE handoff_id = NEW.id)
BEGIN
    UPDATE handoffs SET content = '', person_name = '' WHERE id = NEW.id;
END;
"""

# Sends a JSON body to a peer: (url, body, token) -> parsed JSON reply. Replaced in tests.
Transport = Callable[[str, dict[str, Any], str], dict[str, Any]]


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _number() -> int:
    """A stale control page must not decide about a new row, even after a restore."""
    return secrets.randbelow(2**53 - 1) + 1


def _address(address: str) -> str:
    """Appending the versioned path must never leave a different path in use."""
    address = address.rstrip("/")
    try:
        if address == server_url(address):
            return address
    except ValueError:
        pass
    raise PeerError("Die andere Instanz ist nicht erreichbar. Prüfe die Adresse.")


def http_transport(url: str, body: dict[str, Any], token: str) -> dict[str, Any]:
    """Send to another instance in the home network or a private VPN, and nowhere else.

    The token and the handoff go straight to the address that was checked, without proxies or
    redirects (see ``pebbo.local_http``). Raises ``OSError`` or ``ValueError``.
    """
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    reply = json.loads(fetch(url, body, timeout=10, limit=SHORT_ANSWER, headers=headers) or b"{}")
    if not isinstance(reply, dict):
        raise ValueError("The other instance did not answer with a JSON object.")
    return reply


@dataclass(frozen=True)
class Peer:
    id: int
    name: str
    address: str
    created_at: float


@dataclass(frozen=True)
class Handoff:
    id: int
    peer_name: str
    direction: str
    person_name: str
    content: str
    status: str
    created_at: float
    decided_at: float | None


def known_by_handoffs(store: Store) -> tuple[list[str], list[str]]:
    """The names of people and of other instances, and the texts of all handoffs, as stored here."""
    db, lock = store.extension(SCHEMA)
    with lock:
        handoffs = db.execute("SELECT person_name, peer_name, content FROM handoffs").fetchall()
        peers = db.execute("SELECT name FROM peers").fetchall()
    names = [row["person_name"] for row in handoffs]
    texts = [row[key] for row in handoffs for key in ("peer_name", "content")]
    return names, [*texts, *(row["name"] for row in peers)]


# What the person who prepares a handoff hears. The control centre shows its own texts for the others.
CHECK_HANDOFF = Phrase(
    "Prüfe bitte den Namen und die Länge der Übergabe.",
    "Please check the name and the length of the handoff.",
)
NAME_ONE = Phrase(
    "Nenne bitte genau eine verbundene Pebbo-Instanz mit eindeutigem Namen.",
    "Please name exactly one connected Pebbo instance with a name of its own.",
)
CHECK_PEOPLE = Phrase(
    "Prüfe die Personen und verbinde die beiden Instanzen erneut.",
    "Check the people and connect the two instances again.",
)
# The reminder a handoff becomes, in the language of the instance that receives it.
FROM_PEER = Phrase("Übergabe von {name}: {content}", "Handoff from {name}: {content}")


class PeerError(Exception):
    """Pairing or sending to another instance failed. The message is shown to the owner."""


# Wrong codes in a row before every open invitation is withdrawn, so six digits cannot be guessed.
MAX_FAILED_PAIRINGS = 5


class Peers:
    """Pairing with other instances and the handoffs between them, in the instance database."""

    def __init__(
        self, store: Store, name: str, own_address: str, transport: Transport = http_transport
    ) -> None:
        self.store = store
        self.name = name
        self.own_address = own_address.rstrip("/")
        self._transport = transport
        self._failed_attempts = 0
        self._db, self._lock = store.extension(SCHEMA)
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            # A restart ends every open code, as for phones. Earlier versions stored the code itself.
            self._db.execute("DELETE FROM peer_invites")
            if any(r["name"] == "delivery" for r in self._db.execute("PRAGMA table_info(handoffs)")):
                # Only a live database from the first v2 build can have this layout. The archive
                # reader must continue to refuse all persistent triggers, including those four.
                self._db.execute("DROP TRIGGER IF EXISTS main.handoff_person_changed")
                self._db.execute("DROP TRIGGER IF EXISTS main.handoff_peer_changed")
                self._db.execute("DROP TRIGGER IF EXISTS main.handoff_changed")
                self._db.execute("DROP TRIGGER IF EXISTS main.handoff_closed")
                self._db.execute(
                    "INSERT INTO handoff_ids SELECT id, delivery, receipt_digest FROM handoffs "
                    "WHERE delivery IS NOT NULL"
                )
                self._db.execute("DROP INDEX handoff_delivery")
                self._db.execute("ALTER TABLE handoffs DROP COLUMN delivery")
                self._db.execute("ALTER TABLE handoffs DROP COLUMN receipt_digest")
            # Earlier drafts never bound the person or pairing, so they close here. Their text and
            # person stay for the owner to read. A restore counts and empties its own closures.
            self._db.execute(
                "UPDATE handoffs SET status = 'failed', decided_at = ? WHERE status = 'pending' "
                "AND (peer_id IS NULL OR NOT EXISTS "
                "(SELECT 1 FROM handoff_ids WHERE handoff_id = handoffs.id))",
                (time.time(),),
            )

    def _query(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._db.execute(sql, params).fetchall())

    def _write(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        with self._lock, self._db:
            cursor = self._db.execute(sql, params)
            return int(cursor.lastrowid or 0)

    def _add_peer(
        self, name: str, address: str, outgoing_token: str, incoming_token: str, now: float, code: str = ""
    ) -> int:
        """Store a paired instance in one change, together with using up the code it paired with."""
        try:
            with self.store.vault.writing() as seal:
                sealed = seal(outgoing_token)  # A failure undoes the change, so the code stays valid.
                if (
                    code
                    and not self._db.execute(
                        "DELETE FROM peer_invites WHERE code = ? AND expires_at > ?", (_hash(code), now)
                    ).rowcount
                ):
                    raise PeerError("Dieser Code ist ungültig oder abgelaufen.")
                peer_id = _number()
                self._db.execute(_INSERT_PEER, (peer_id, name, address, sealed, _hash(incoming_token), now))
                people = self._db.execute("SELECT id, name FROM people").fetchall()
                counts = Counter(p["name"].casefold() for p in people)
                self._db.executemany(
                    "INSERT INTO handoff_people (peer_id, person_id) VALUES (?, ?)",
                    [(peer_id, p["id"]) for p in people if counts[p["name"].casefold()] == 1],
                )
                return peer_id
        except VaultError as error:
            raise PeerError(NOT_STORED) from error

    # Pairing --------------------------------------------------------------

    def invite(self, now: float | None = None) -> str:
        """A code the other instance enters to pair with this one."""
        now = time.time() if now is None else now
        code = f"{secrets.randbelow(1_000_000):06d}"
        self._write("DELETE FROM peer_invites WHERE expires_at < ?", (now,))
        self._write(
            "INSERT OR REPLACE INTO peer_invites (code, expires_at) VALUES (?, ?)",
            (_hash(code), now + INVITE_SECONDS),
        )
        return code

    def accept(
        self, code: str, name: str, address: str, token_for_them: str, now: float | None = None
    ) -> str:
        """The other instance pairs with our code. Returns the token it uses to call us."""
        now = time.time() if now is None else now
        rows = self._query(
            "SELECT code FROM peer_invites WHERE code = ? AND expires_at > ?", (_hash(code.strip()), now)
        )
        if not rows:
            self._failed_attempts += 1
            if self._failed_attempts >= MAX_FAILED_PAIRINGS:
                # Someone may be guessing: every open code becomes invalid, the owner makes a new one.
                self._write("DELETE FROM peer_invites")
                self._failed_attempts = 0
                logger.warning("Too many wrong pairing codes, open invitations were withdrawn")
            raise PeerError("Dieser Code ist ungültig oder abgelaufen.")
        self._failed_attempts = 0
        if not 1 <= len(name.strip()) <= 40 or not 1 <= len(self.name.strip()) <= 40:
            raise PeerError("Prüfe die Namen der beiden Instanzen.")
        token_for_us = secrets.token_urlsafe(32)
        self._add_peer(name.strip(), _address(address), token_for_them, token_for_us, now, code.strip())
        logger.info("Paired with another Pebbo instance")
        return token_for_us

    def connect(self, address: str, code: str) -> Peer:
        """Pair with the instance at ``address`` using the code it shows."""
        address = _address(address)
        token_for_them = secrets.token_urlsafe(32)
        try:
            # Before the other instance pairs, so it is not left with a peer that never stored its token.
            self.store.vault.ensure_writable()
        except VaultError as error:
            raise PeerError(NOT_STORED) from error
        try:
            reply = self._transport(
                f"{address}/api/peer/v2/pair",
                {"code": code, "name": self.name, "address": self.own_address, "token": token_for_them},
                "",
            )
        except (OSError, urllib.error.URLError, ValueError) as error:
            raise PeerError("Die andere Instanz ist nicht erreichbar.") from error
        token_for_us, their_name = reply.get("token"), reply.get("name")
        if not isinstance(token_for_us, str) or not token_for_us:
            raise PeerError("Die Kopplung hat nicht geklappt.")
        if not isinstance(their_name, str) or not 1 <= len(their_name.strip()) <= 40:
            raise PeerError("Prüfe den Namen der anderen Instanz.")
        peer_id = self._add_peer(their_name.strip(), address, token_for_us, token_for_them, time.time())
        peer = self.peer(peer_id)
        if peer is None:
            raise PeerError("Die Kopplung hat nicht geklappt.")
        return peer

    def peers(self) -> list[Peer]:
        return [
            Peer(r["id"], r["name"], r["address"], r["created_at"])
            for r in self._query("SELECT * FROM peers ORDER BY id")
        ]

    def peer(self, peer_id: int) -> Peer | None:
        rows = self._query("SELECT * FROM peers WHERE id = ?", (peer_id,))
        return (
            Peer(rows[0]["id"], rows[0]["name"], rows[0]["address"], rows[0]["created_at"]) if rows else None
        )

    def peer_by_token(self, token: str) -> Peer | None:
        rows = (
            self._query("SELECT * FROM peers WHERE incoming_token_hash = ?", (_hash(token),)) if token else []
        )
        return (
            Peer(rows[0]["id"], rows[0]["name"], rows[0]["address"], rows[0]["created_at"]) if rows else None
        )

    def remove(self, peer_id: int) -> bool:
        """Unpair at once: the other instance's token stops working."""
        with self._lock, self._db:
            removed = self._db.execute("DELETE FROM peers WHERE id = ?", (peer_id,)).rowcount
            self._db.execute(
                "UPDATE handoffs SET status = 'failed', decided_at = ? "
                "WHERE peer_id IS NULL AND status = 'pending'",
                (time.time(),),
            )
            return removed > 0

    # Handoffs -------------------------------------------------------------

    def _destination(self, name: str) -> sqlite3.Row | None:
        """Resolve the full name while holding the write lock. Only omission allows a sole peer."""
        peers: list[sqlite3.Row] = self._db.execute("SELECT * FROM peers").fetchall()
        target = name.strip().casefold()
        matches = [p for p in peers if not target or p["name"].casefold() == target]
        if len(matches) != 1:
            return None
        [peer] = matches
        if not peer["name"] or (target and peer["name"].lower() != name.strip().lower()):
            return None
        if sum(p["address"] == peer["address"] for p in peers) != 1:
            return None
        return peer

    def _person(self, peer_id: int, name: str) -> int | None:
        """Unique now and at pairing, with the same person and owner throughout."""
        people = self._db.execute(
            "SELECT p.*, h.person_id FROM people p LEFT JOIN handoff_people h "
            "ON p.id = h.person_id AND h.peer_id = ?",
            (peer_id,),
        ).fetchall()
        owners = [p for p in people if p["role"] == "owner"]
        matches = [p for p in people if p["name"].casefold() == name.casefold()]
        if len(owners) != 1 or owners[0]["person_id"] is None or len(matches) != 1:
            return None
        [person] = matches
        if person["person_id"] is None or person["name"].lower() != name.lower():
            return None
        return int(person["id"])

    def prepare(
        self, person_name: str, content: str, peer_name: str = "", *, person_id: int | None = None
    ) -> Handoff:
        """Only the person asking can be the recipient. Nothing leaves at preparation."""
        content = content.strip()
        if not content or len(content) > 2000 or not person_name.strip() or len(person_name) > 60:
            raise PeerError(CHECK_HANDOFF)
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            peer = self._destination(peer_name)
            if peer is None:
                raise PeerError(NAME_ONE)
            current = self._person(peer["id"], person_name)
            if current is None or (person_id is not None and person_id != current):
                raise PeerError(CHECK_PEOPLE)
            row = self._db.execute(
                "INSERT INTO handoffs (id, peer_id, peer_name, direction, person_name, content, "
                "status, created_at) VALUES (?, ?, ?, 'out', ?, ?, 'pending', ?) RETURNING *",
                (
                    _number(),
                    peer["id"],
                    peer["name"],
                    person_name,
                    content,
                    time.time(),
                ),
            ).fetchone()
            self._db.execute(
                "INSERT INTO handoff_ids (handoff_id, delivery) VALUES (?, ?)",
                (row["id"], secrets.token_hex(16)),
            )
            return self._handoff(row)

    def handoffs(self) -> list[Handoff]:
        rows = self._query("SELECT * FROM handoffs ORDER BY created_at DESC, id DESC LIMIT 100")
        return [self._handoff(r) for r in rows]

    def handoff(self, handoff_id: int) -> Handoff | None:
        rows = self._query("SELECT * FROM handoffs WHERE id = ?", (handoff_id,))
        return self._handoff(rows[0]) if rows else None

    def decide(self, handoff_id: int, approve: bool) -> Handoff:
        """Consume the decision before I/O. An interrupted send stays unconfirmed, never pending."""
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            row = self._db.execute(
                "SELECT h.*, i.delivery FROM handoffs h JOIN handoff_ids i ON i.handoff_id = h.id "
                "WHERE h.id = ? AND h.status = 'pending' AND h.direction = 'out'",
                (handoff_id,),
            ).fetchone()
            if row is None:
                raise PeerError("Diese Übergabe wartet nicht mehr auf eine Freigabe.")
            closed = self._db.execute(
                "UPDATE handoffs SET status = ?, decided_at = ?, person_name = '', content = '' "
                "WHERE id = ? AND status = 'pending' RETURNING *",
                ("failed" if approve else "rejected", time.time(), handoff_id),
            ).fetchone()
            if not approve:
                return self._handoff(closed)
            peer = self._destination(row["peer_name"])
            if (
                peer is None
                or peer["id"] != row["peer_id"]
                or self._person(peer["id"], row["person_name"]) is None
            ):
                return self._handoff(closed)
            try:
                token = self.store.vault.open(peer["outgoing_token"])
            except VaultError:
                return self._handoff(closed)

        body = {
            "delivery": row["delivery"],
            "destination": row["peer_name"],
            "person": row["person_name"],
            "content": row["content"],
        }
        try:
            reply = self._transport(f"{peer['address']}/api/peer/v2/handoff", body, token)
        except (OSError, ValueError):
            logger.warning("Handoff receipt missing")
            return self._handoff(closed)
        if reply != {"status": "received", "delivery": row["delivery"]}:
            return self._handoff(closed)
        with self._lock, self._db:
            sent = self._db.execute(
                "UPDATE handoffs SET status = 'sent' WHERE id = ? AND id = "
                "(SELECT handoff_id FROM handoff_ids WHERE delivery = ?) RETURNING *",
                (handoff_id, row["delivery"]),
            ).fetchone()
            return self._handoff(sent)

    def receive(self, token: str, delivery: str, destination: str, person_name: str, content: str) -> bool:
        """Authenticate, record the result and create the private reminder in one transaction."""
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            peer = self._db.execute(
                "SELECT * FROM peers WHERE incoming_token_hash = ?", (_hash(token),)
            ).fetchone()
            if not token or not peer:
                raise PermissionError
            # Compare repeats without keeping a second copy of the message in the audit history.
            digest = _hash(json.dumps([delivery, destination, person_name, content]))
            prior = self._db.execute(
                "SELECT h.*, i.receipt_digest FROM handoffs h JOIN handoff_ids i ON i.handoff_id = h.id "
                "WHERE i.delivery = ?",
                (delivery,),
            ).fetchone()
            if prior is not None:
                if (
                    prior["direction"] != "in"
                    or prior["peer_id"] != peer["id"]
                    or prior["receipt_digest"] != digest
                ):
                    raise PeerError("Diese Übergabe ist nicht gültig.")
                return bool(prior["status"] == "received")

            person_id = self._person(peer["id"], person_name)
            received = person_id is not None and bool(content.strip()) and destination == self.name.strip()
            now = time.time()
            cursor = self._db.execute(
                "INSERT INTO handoffs (id, peer_id, peer_name, direction, person_name, content, status, "
                "created_at, decided_at) VALUES (?, ?, ?, 'in', '', '', ?, ?, ?)",
                (
                    _number(),
                    peer["id"],
                    peer["name"],
                    "received" if received else "failed",
                    now,
                    now,
                ),
            )
            self._db.execute(
                "INSERT INTO handoff_ids (handoff_id, delivery, receipt_digest) VALUES (?, ?, ?)",
                (cursor.lastrowid, delivery, digest),
            )
            if received:
                text = FROM_PEER.fill(name=peer["name"], content=content)
                self._db.execute(
                    "INSERT INTO reminders (id, person_id, text, due_at, status, created_at) "
                    "VALUES (?, ?, ?, ?, 'pending', ?)",
                    (
                        row_ids.next_number(self._db, "reminders"),
                        person_id,
                        within(text, self.store.language),
                        now,
                        now,
                    ),
                )
            return received

    @staticmethod
    def _handoff(row: sqlite3.Row) -> Handoff:
        return Handoff(
            row["id"], row["peer_name"], row["direction"], row["person_name"], row["content"], row["status"],
            row["created_at"], row["decided_at"],
        )  # fmt: skip
