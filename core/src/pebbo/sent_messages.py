"""Which chat messages of a phone were taken, so that one sent again has no second effect (decision 200).

The app gives every message an id and keeps it when the person sends it again, because the answer got
lost. The core notes the id before anything happens, per phone and only as hashes: nobody can read or
guess the words from them, and they go with the phone. The table says that a message was here, never
what became of it. The answers are in memory only, as few as the chat's own history holds.

An id the core does not know is not always new. It may have been dropped, or an earlier version may
have carried the message out without noting it. So a phone says how long ago it first sent a message
it repeats. Ids are dropped oldest first and the newest one stays, so whatever arrived after the
oldest one still stored is certainly known here.
"""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
from typing import TYPE_CHECKING

from pebbo.calendars.storage import calendar_book
from pebbo.routines.storage import routine_book
from pebbo.store import Store

if TYPE_CHECKING:
    from pebbo.chat import ChatReply

SCHEMA = """
CREATE TABLE IF NOT EXISTS sent_messages (
    phone_id INTEGER NOT NULL REFERENCES phones(id) ON DELETE CASCADE,
    -- Hashes of the id, and of the words together with the id. '' in the row of ``_FROM_BEFORE``.
    name TEXT NOT NULL,
    words TEXT NOT NULL,
    sent_at REAL NOT NULL,
    -- The message certainly had no effect, so sending it again counts.
    nothing_done INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (phone_id, name)
);
"""
# What the phones sent before this table existed is unknown. Without this it would look new.
_FROM_BEFORE = "INSERT INTO sent_messages (phone_id, name, words, sent_at) SELECT id, '', '', ? FROM phones"

# The app shows its last 50 messages, and only those can be sent again.
KEPT_IDS = 100
KEPT_SECONDS = 7 * 24 * 3600
# As many as the chat's history holds (``pebbo.chat.HISTORY_MESSAGES``).
KEPT_ANSWERS = 5
# How long a repeat can be on its way. The app gives up on a message after 90 seconds.
TRANSIT_SECONDS = 120.0

# An answer may name what the person deletes, or what they may not see any more. Then it goes at once,
# whoever changed it and by whichever way. NULL stands for everybody.
_ANSWERS_END = """
CREATE TEMP TRIGGER answers_end_{number} AFTER {event} ON main.{table} {when}
BEGIN
    SELECT pebbo_answers_end({person});
END;
"""
_ENDINGS = (
    ("DELETE", "memories", "", "OLD.person_id"),
    ("UPDATE OF text, source", "memories", "", "OLD.person_id"),
    ("DELETE", "reminders", "", "OLD.person_id"),
    ("UPDATE OF status", "reminders", "WHEN NEW.status = 'cancelled'", "OLD.person_id"),
    ("DELETE", "routines", "", "OLD.person_id"),
    ("DELETE", "calendar_events", "", "OLD.person_id"),
    ("DELETE", "mcp_servers", "", "NULL"),
    ("UPDATE OF permission, enabled", "mcp_servers", "", "NULL"),
    ("UPDATE OF name, role", "people", "", "OLD.id"),
    ("DELETE", "phones", "", "OLD.person_id"),
)


class OutcomeUnknown(Exception):
    """The message was here, or may have been, and nobody knows what became of it. It does not run again."""


class OtherWords(Exception):
    """The id belongs to a message with other words."""


class SentMessages:
    """The taken messages of all phones of one instance, and the last answers."""

    def __init__(self, store: Store) -> None:
        # The triggers need their tables.
        calendar_book(store)
        routine_book(store)
        self._store = store
        self._db, self._lock = store.extension("")
        # By the hash of the phone's token and the hash of the id. ``None``: answered, but the answer
        # is gone.
        self.answers: dict[tuple[str, str], ChatReply | None] = {}
        self._people: dict[tuple[str, str], int] = {}
        with self._lock, self._db:
            new = not self._db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sent_messages'"
            ).fetchone()
            self._db.execute(SCHEMA)
            if new:
                self._db.execute(_FROM_BEFORE, (time.time(),))
            self._db.create_function("pebbo_answers_end", 1, self._answers_end)
            for number, (event, table, when, person) in enumerate(_ENDINGS):
                self._db.execute(
                    _ANSWERS_END.format(number=number, event=event, table=table, when=when, person=person)
                )

    def take(
        self,
        phone_id: int,
        person_id: int,
        pairing: str,
        message_id: str,
        text: str,
        repeated_after: float | None,
    ) -> bool:
        """Note a message before it is carried out. False if it was here before, so it must not be.

        ``repeated_after`` is how many seconds ago the phone first sent it, if it does not know what
        became of that attempt.

        Raises:
            LookupError: The pairing has ended.
            OtherWords: The id belongs to another message.
            OutcomeUnknown: The message may have been here before its id was dropped.
        """
        name, words = _name(message_id), _words(message_id, text)
        now = time.time()
        with self._lock, self._db:
            self._store.check_pairing_locked(person_id, f"phone:{phone_id}", pairing)
            row = self._db.execute(
                "SELECT words, nothing_done FROM sent_messages WHERE phone_id = ? AND name = ?",
                (phone_id, name),
            ).fetchone()
            if row is not None:
                if not hmac.compare_digest(row["words"], words):
                    raise OtherWords
                self._db.execute(
                    "UPDATE sent_messages SET nothing_done = 0 WHERE phone_id = ? AND name = ?",
                    (phone_id, name),
                )
                return bool(row["nothing_done"])
            if repeated_after is not None:
                oldest = self._db.execute(
                    "SELECT min(sent_at) FROM sent_messages WHERE phone_id = ?", (phone_id,)
                ).fetchone()[0]
                if oldest is not None and now - repeated_after - TRANSIT_SECONDS <= oldest:
                    raise OutcomeUnknown
            self._db.execute(
                "INSERT INTO sent_messages (phone_id, name, words, sent_at) VALUES (?, ?, ?, ?)",
                (phone_id, name, words, now),
            )
            self._db.execute(
                "DELETE FROM sent_messages WHERE phone_id = ? AND (sent_at < ? OR rowid NOT IN "
                "(SELECT rowid FROM sent_messages WHERE phone_id = ? ORDER BY rowid DESC LIMIT ?))",
                (phone_id, now - KEPT_SECONDS, phone_id, KEPT_IDS),
            )
        return True

    def had_no_effect(self, phone_id: int, message_id: str) -> None:
        """Let a message count again that certainly did nothing. Its id stays known."""
        with self._lock, self._db:
            self._db.execute(
                "UPDATE sent_messages SET nothing_done = 1 WHERE phone_id = ? AND name = ?",
                (phone_id, _name(message_id)),
            )

    def keep(self, pairing: str, message_id: str, person_id: int, reply: ChatReply) -> None:
        """Keep the answer for a repeat."""
        key = (pairing, _name(message_id))
        with self._lock:  # Nothing is deleted in between, see ``_answers_end``.
            own = [other for other in self.answers if other[0] == pairing and other != key]
            for old in own[: max(0, len(own) - KEPT_ANSWERS + 1)]:
                del self.answers[old], self._people[old]
            self._people[key] = person_id
            self.answers[key] = reply

    def answer(self, pairing: str, message_id: str) -> ChatReply | None:
        """The answer to a message that was here, ``None`` if it may not be shown any more.

        Raises:
            OutcomeUnknown: The core was restarted since, the message failed, or it is too long ago.
        """
        try:
            return self.answers[pairing, _name(message_id)]
        except KeyError:
            raise OutcomeUnknown from None

    def _answers_end(self, person_id: int | None) -> None:
        """Called by the database, with the lock held."""
        for key, owner in self._people.items():
            if person_id in (None, owner):
                self.answers[key] = None


def _name(message_id: str) -> str:
    return hashlib.sha256(message_id.encode()).hexdigest()


def _words(message_id: str, text: str) -> str:
    """Tells whether a message has the same words. The id is random and not stored, so nobody who
    reads the table can try out words."""
    return hmac.new(message_id.encode(), text.encode(), hashlib.sha256).hexdigest()


_SERVICE = "sent_messages"
_instances_lock = threading.Lock()


def sent_messages_for(store: Store) -> SentMessages:
    """The messages of the instance that owns this database, for its phones at home and away."""
    with _instances_lock:
        sent = store.services.get(_SERVICE)
        if not isinstance(sent, SentMessages):
            sent = store.services[_SERVICE] = SentMessages(store)
        return sent
