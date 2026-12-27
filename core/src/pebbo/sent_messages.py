"""Which chat messages of a phone were taken, so that one sent again has no second effect (decision 200).

The app gives every message an id and keeps it when the person sends it again, because the answer got
lost. The core notes the id before anything happens, per phone and only as hashes: nobody can read or
guess the words from them, and they go with the phone. The table says that a message was here, never
what became of it. The answers are in memory only, as few as the chat's own history holds.

An id the core does not know is not always new. It may have been dropped, or an earlier version may
have carried the message out without noting it. So the ids of a phone are numbered, and the phone is
told the number of the latest one. When it repeats a message, it says which number it knew before it
first sent it: the message can only have got a higher one. Ids are dropped oldest first and the newest
one stays, so the oldest stored number tells which ones are gone. No clock is involved: one that jumps
can only make ids go earlier or later.
"""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
from collections import Counter
from typing import TYPE_CHECKING

from pebbo.calendars.storage import calendar_book
from pebbo.lists import entry_book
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
    -- 1, 2, 3 and so on for each phone, without gaps.
    number INTEGER NOT NULL,
    sent_at REAL NOT NULL,
    -- The message certainly had no effect, so sending it again counts.
    nothing_done INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (phone_id, name)
);
"""
# What the phones sent before this table existed is unknown, as if their number 1 had been dropped.
_FROM_BEFORE = (
    "INSERT INTO sent_messages (phone_id, name, words, number, sent_at) SELECT id, '', '', 2, ? FROM phones"
)

# The app shows its last 50 messages, and only those can be sent again.
KEPT_IDS = 100
KEPT_SECONDS = 7 * 24 * 3600
# As many as the chat's history holds (``pebbo.chat.HISTORY_MESSAGES``).
KEPT_ANSWERS = 5

# An answer may name what the person deletes, or what they may not see any more. Then it goes at once,
# whoever changed it and by whichever way. NULL stands for everybody.
_ANSWERS_END = """
CREATE TEMP TRIGGER answers_end_{number} AFTER {event} ON main.{table} {when}
BEGIN
    SELECT {ended};
END;
"""
_ENDINGS = (
    ("DELETE", "list_entries", "", "pebbo_answers_end(OLD.person_id)"),
    ("UPDATE", "list_entries", "", "pebbo_answers_end(OLD.person_id)"),
    ("DELETE", "memories", "", "pebbo_answers_end(OLD.person_id)"),
    ("UPDATE OF text, source", "memories", "", "pebbo_answers_end(OLD.person_id)"),
    ("DELETE", "reminders", "", "pebbo_answers_end(OLD.person_id)"),
    ("UPDATE OF status", "reminders", "WHEN NEW.status = 'cancelled'", "pebbo_answers_end(OLD.person_id)"),
    ("DELETE", "routines", "", "pebbo_answers_end(OLD.person_id)"),
    ("UPDATE OF name, text, actions, status, version", "routines", "", "pebbo_answers_end(OLD.person_id)"),
    ("DELETE", "calendar_events", "", "pebbo_answers_end(OLD.person_id)"),
    ("DELETE", "mcp_servers", "", "pebbo_answers_end(NULL)"),
    ("UPDATE OF name, url, permission, enabled, allow_public", "mcp_servers", "", "pebbo_answers_end(NULL)"),
    ("UPDATE OF name, role", "people", "", "pebbo_answers_end(OLD.id)"),
    ("DELETE", "phones", "", "pebbo_pairing_ends(OLD.token_hash)"),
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
        entry_book(store)
        routine_book(store)
        self._store = store
        self._db, self._lock = store.extension("")
        # By the hash of the phone's token and the hash of the id. ``None``: answered, but the answer
        # is gone.
        self.answers: dict[tuple[str, str], ChatReply | None] = {}
        self._people: dict[tuple[str, str], int] = {}
        # How often something changed that an answer may name, by person. ``None``: for everybody.
        self._changes: Counter[int | None] = Counter()
        with self._lock, self._db:
            # The table and the note about earlier messages come together or not at all.
            self._db.execute("BEGIN IMMEDIATE")
            new = not self._db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sent_messages'"
            ).fetchone()
            self._db.execute(SCHEMA)
            if new:
                self._db.execute(_FROM_BEFORE, (time.time(),))
            self._db.create_function("pebbo_answers_end", 1, self._answers_end)
            self._db.create_function("pebbo_pairing_ends", 1, self._pairing_ends)
            for number, (event, table, when, ended) in enumerate(_ENDINGS):
                self._db.execute(
                    _ANSWERS_END.format(number=number, event=event, table=table, when=when, ended=ended)
                )

    def take(
        self,
        phone_id: int,
        person_id: int,
        pairing: str,
        message_id: str,
        text: str,
        repeated_after: int | None,
    ) -> bool:
        """Note a message before it is carried out. False if it was here before, so it must not be.

        ``repeated_after`` is the :meth:`count` the phone knew before it first sent the message, if it
        does not know what became of that attempt.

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
            oldest, newest = self._db.execute(
                "SELECT ifnull(min(number), 1), ifnull(max(number), 0) FROM sent_messages WHERE phone_id = ?",
                (phone_id,),
            ).fetchone()
            # All before the oldest one are gone. A phone that knows more than there is speaks of others.
            if repeated_after is not None and not oldest - 1 <= repeated_after <= newest:
                raise OutcomeUnknown
            self._db.execute(
                "INSERT INTO sent_messages (phone_id, name, words, number, sent_at) VALUES (?, ?, ?, ?, ?)",
                (phone_id, name, words, newest + 1, now),
            )
            # With an old one go all before it, whatever the clock said then, so that no gap is left.
            self._db.execute(
                "DELETE FROM sent_messages WHERE phone_id = ? AND (number <= ? OR number <= "
                "(SELECT max(number) FROM sent_messages WHERE phone_id = ? AND abs(sent_at - ?) > ?))",
                (phone_id, newest + 1 - KEPT_IDS, phone_id, now, KEPT_SECONDS),
            )
        return True

    def count(self, phone_id: int) -> int:
        """The number of the phone's latest message, 0 before the first. It never goes back."""
        with self._lock:
            return int(
                self._db.execute(
                    "SELECT ifnull(max(number), 0) FROM sent_messages WHERE phone_id = ?", (phone_id,)
                ).fetchone()[0]
            )

    def had_no_effect(self, phone_id: int, message_id: str) -> None:
        """Let a message count again that certainly did nothing. Its id stays known."""
        with self._lock, self._db:
            self._db.execute(
                "UPDATE sent_messages SET nothing_done = 1 WHERE phone_id = ? AND name = ?",
                (phone_id, _name(message_id)),
            )

    def changes(self, person_id: int) -> tuple[int, int]:
        """What to give :meth:`keep`, taken before the answer is worked on."""
        with self._lock:
            return self._changes_locked(person_id)

    def _changes_locked(self, person_id: int) -> tuple[int, int]:
        return self._changes[person_id], self._changes[None]

    def keep(
        self, pairing: str, message_id: str, person_id: int, reply: ChatReply, before: tuple[int, int]
    ) -> None:
        """Keep the answer for a repeat, unless something it may name has changed since ``before``."""
        key = (pairing, _name(message_id))
        with self._lock:  # Nothing changes in between, see ``_answers_end``.
            if self._db.execute("SELECT 1 FROM phones WHERE token_hash = ?", (pairing,)).fetchone() is None:
                return
            own = [other for other in self.answers if other[0] == pairing and other != key]
            for old in own[: max(0, len(own) - KEPT_ANSWERS + 1)]:
                del self.answers[old], self._people[old]
            self._people[key] = person_id
            self.answers[key] = reply if self._changes_locked(person_id) == before else None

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
        self._changes[person_id] += 1
        for key, owner in self._people.items():
            if person_id in (None, owner):
                self.answers[key] = None

    def _pairing_ends(self, pairing: str) -> None:
        """Called by the database, with the lock held."""
        for key in [key for key in self.answers if key[0] == pairing]:
            del self.answers[key], self._people[key]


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
