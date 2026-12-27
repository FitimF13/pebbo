"""Local SQLite storage for people, voices, memories and reminders.

Each Pebbo instance has exactly one database file. It never leaves the machine. Voice
fingerprints are stored as numeric embeddings, never as recordings.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from concurrent.futures import Future, wait
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Literal

import numpy as np
from loguru import logger

from pebbo import mcp_names, restored, row_ids, voice_consent
from pebbo.languages import DEFAULT
from pebbo.public_hosts import HomeNames, PublicHosts
from pebbo.vault import BODY_TOKENS_TABLE, Vault, default_key_dir
from pebbo.voice_consent import (
    AGREED_TO,
    ChildsVoice,
    NameUnclear,
    NotAgreed,
    SomeoneElsesName,
    Via,
    VoiceAnswer,
    VoiceConsent,
    VoiceStatus,
    name_parts,
    same_name,
)

# How alike a misheard name must be to a household member's name (0 to 1).
SIMILAR_NAME = 0.75

Role = Literal["owner", "adult", "child", "colleague"]
MemoryKind = Literal["fact", "preference", "summary"]
# Where a conversation summary comes from. Until decision 101 the language model wrote them from
# both sides of a conversation, so they can repeat Pebbo's mistakes. They stay visible and
# deletable, but only summaries that quote the person are given to the language model.
LEGACY_SUMMARY = "summary"
QUOTED_SUMMARY = "quoted"
# A quoted summary from before the person asked to forget something or a fact in it was corrected.
# Kept, but no longer used.
WITHDRAWN_SUMMARY = "withdrawn"
# How long a write waits for another program that holds the database.
BUSY_SECONDS = 5
ROLES: tuple[Role, ...] = ("owner", "adult", "child", "colleague")
# Voice requests below this number are from a version that counted them up from one and left them
# open when a voice was taken back. Whether that happened is not recorded, so they link nobody.
EARLIER_CLAIMS = 2**32
# What became of a confirmation of a voice request (see ``Store.confirm_voice_claim``).
ClaimAnswer = Literal["linked", "no_person", "gone", "other_person", "outdated", "child", "not_agreed"]
# What a conversation can still learn about a request it made. "gone": confirmed or withdrawn.
ClaimState = Literal["open", "rejected", "gone"]
# Adds one voice sample to a fingerprint and its sample count (``pebbo.people.speaker.merged``).
Merge = Callable[[np.ndarray | None, int, np.ndarray], tuple[np.ndarray, int]]

SCHEMA = """
CREATE TABLE IF NOT EXISTS people (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('owner', 'adult', 'child', 'colleague')),
    -- Allows nothing on its own, see voice_consents.
    voice_enabled INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS voiceprints (
    person_id INTEGER PRIMARY KEY REFERENCES people(id) ON DELETE CASCADE,
    embedding BLOB NOT NULL,
    samples INTEGER NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS voice_claims (
    id INTEGER PRIMARY KEY,
    claimed_name TEXT NOT NULL,
    person_id INTEGER REFERENCES people(id) ON DELETE CASCADE,
    embedding BLOB NOT NULL,
    created_at REAL NOT NULL,
    -- What the voice agreed to in the sentence with its name (pebbo.voice_consent.AGREED_TO).
    agreed_to TEXT
);
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY,
    person_id INTEGER REFERENCES people(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('fact', 'preference', 'summary')),
    text TEXT NOT NULL,
    source TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    due_at REAL NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'delivered', 'cancelled')),
    created_at REAL NOT NULL,
    delivered_at REAL
);
CREATE INDEX IF NOT EXISTS reminders_due ON reminders (status, due_at);
CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY,
    device_id TEXT NOT NULL,
    client_id TEXT NOT NULL,
    name TEXT NOT NULL,
    board TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'paired')),
    pairing_code TEXT,
    code_expires_at REAL,
    token TEXT, -- Only in databases of earlier versions, see keep_only_hashes.
    created_at REAL NOT NULL,
    last_seen_at REAL,
    token_hash TEXT, -- NULL until the body was given its token.
    UNIQUE (device_id, client_id)
);
CREATE TABLE IF NOT EXISTS body_pairings (
    id INTEGER PRIMARY KEY,
    device_id TEXT NOT NULL,
    client_id TEXT NOT NULL,
    secret_hash TEXT NOT NULL,
    board TEXT NOT NULL,
    code TEXT UNIQUE, -- NULL once the owner entered it. Then the body may fetch its token.
    expires_at REAL NOT NULL,
    UNIQUE (device_id, client_id, secret_hash)
);
"""


@dataclass(frozen=True)
class Person:
    id: int
    name: str
    role: Role
    # Whether Pebbo may recognise this voice and learn from it right now (``voice_status`` "on").
    voice_enabled: bool
    voice_samples: int
    # Grows when this number's stored voice is deleted or paused or the person is removed. An earlier
    # version gave the numbers of removed people away again, so a conversation compares both.
    voice_epoch: int = 0
    voice_status: VoiceStatus = "off"
    voice_consent: VoiceConsent | None = None


@dataclass(frozen=True)
class Memory:
    id: int
    person_id: int | None
    kind: MemoryKind
    text: str
    source: str
    created_at: float
    # Only compared within a running instance. Even the clock can repeat when a number is reused.
    generation: int = 0

    def same_entry(self, other: Memory) -> bool:
        """The same entry, possibly edited in the control centre."""
        return (self.id, self.person_id, self.generation) == (other.id, other.person_id, other.generation)

    @property
    def version(self) -> str:
        """Binds a change on a screen to the entry as it was shown there, also after a restart."""
        shown = (self.id, self.person_id, self.kind, self.text, self.source, self.created_at)
        return hashlib.sha256(repr(shown).encode()).hexdigest()


class AddressChanged(LookupError):
    """The integration has another address than the owner saw, or is gone."""


class MemoryChanged(LookupError):
    """The fact selected for replacement no longer exists in that form."""


@dataclass(frozen=True)
class Edit:
    """A fact someone changed on a screen, for the conversations that still hold the old one."""

    number: int
    # None for the household's.
    person_id: int | None
    old: str
    new: str


@dataclass(frozen=True)
class Reminder:
    id: int
    person_id: int
    text: str
    due_at: float
    status: str
    created_at: float


@dataclass(frozen=True)
class PendingReminders:
    """The speaker's pending reminders when the turn began, before any model or consent check."""

    # As they were when the turn began, with the voice epoch that authorised it.
    person: Person
    reminders: tuple[Reminder, ...]


@dataclass(frozen=True)
class VoiceClaim:
    id: int
    claimed_name: str
    person_id: int | None
    created_at: float
    # What the voice agreed to when it introduced itself. ``None``: its person agreed before.
    agreed_to: str | None = None

    @property
    def outdated(self) -> bool:
        """Whether an earlier version made it, so it can only be rejected."""
        return self.id < EARLIER_CLAIMS


@dataclass(frozen=True)
class Device:
    """A paired Pebbo body. Only the body has its token. Until it fetched it, there is no hash."""

    id: int
    device_id: str
    client_id: str
    name: str
    board: str
    status: str
    token_hash: str | None
    created_at: float
    last_seen_at: float | None


@dataclass(frozen=True)
class WaitingBody:
    """A body that shows a code. The hash is that of the secret it made up for this pairing."""

    id: int
    device_id: str
    client_id: str
    secret_hash: str
    board: str
    code: str
    expires_at: float


def default_data_dir() -> Path:
    """Where Pebbo keeps its database and downloaded models, outside the repository."""
    configured = os.environ.get("PEBBO_DATA_DIR")
    if configured:
        return Path(configured)
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Pebbo"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "pebbo"


def hash_of_token(token: str) -> str:
    """Names a pairing without giving away its token. Tokens are random, so a fast hash is enough."""
    return hashlib.sha256(token.encode()).hexdigest()


def _fits(said: list[str], stored: list[str], least: float) -> bool:
    """Whether what was said can be this stored name: its beginning, or its first and last part. Each
    part has to be at least this similar, a short one the same. More than is stored is another name, and
    a genitive ("Saras") is never a misheard one."""

    def alike(one: str, other: str) -> bool:
        if one == other:
            return True
        if len(one) < 3 or (one.endswith("s") and not other.endswith("s")):
            return False
        return SequenceMatcher(None, one, other).ratio() >= least

    if len(said) > len(stored):
        return False
    if all(map(alike, said, stored)):
        return True
    return len(said) > 1 and alike(said[0], stored[0]) and alike(said[-1], stored[-1])


def keep_only_hashes(db: sqlite3.Connection) -> None:
    """Replace the tokens of bodies that earlier versions stored as they were issued by their hashes.

    In one transaction, so it happens as a whole or again the next time. The bodies stay paired.
    The caller has no transaction open and rewrites the file afterwards, which cannot be part of one.
    """

    def outdated() -> bool:
        columns = {row[1] for row in db.execute("PRAGMA table_info(devices)")}
        plain = db.execute("SELECT 1 FROM devices WHERE token IS NOT NULL LIMIT 1").fetchone()
        return "token_hash" not in columns or plain is not None

    if not outdated():
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not outdated():  # Another process was faster.
            return
        if not any(row[1] == "token_hash" for row in db.execute("PRAGMA table_info(devices)")):
            db.execute("ALTER TABLE devices ADD COLUMN token_hash TEXT")
        db.execute(f"CREATE TABLE IF NOT EXISTS {BODY_TOKENS_TABLE} (since REAL)")
        for row_id, token in db.execute("SELECT id, token FROM devices WHERE token IS NOT NULL").fetchall():
            db.execute(
                "UPDATE devices SET token = NULL, token_hash = ? WHERE id = ?", (hash_of_token(token), row_id)
            )


def _rewrite(db: sqlite3.Connection) -> None:
    """Build the file again from what is in use, so nothing that was removed is left in it."""
    db.execute("VACUUM")
    db.execute(f"DROP TABLE {BODY_TOKENS_TABLE}")


def _vector(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32)


def forget_voices_in(db: sqlite3.Connection) -> tuple[int, int]:
    """Switch voice recognition off for everyone and remove every voice, within the caller's transaction.

    For the copy a restore makes (decision 120). Returns how many fingerprints and open questions
    about a voice there were.
    """
    db.execute("UPDATE people SET voice_enabled = 0")
    db.execute(voice_consent.TABLE)  # A copy that an earlier version restored does not have it yet.
    db.execute("DELETE FROM voice_consents")
    voices = db.execute("DELETE FROM voiceprints").rowcount
    return voices, db.execute("DELETE FROM voice_claims").rowcount


def _unused_number() -> int:
    """A number that no earlier voice request and no earlier pairing code had.

    A page or a late confirmation names them only by their number, and SQLite would give the
    number of one that is over to the next one. Drawn at random instead, as for approvals
    (``pebbo.approvals.storage.new_id``), and small enough for JavaScript to read exactly.
    """
    return EARLIER_CLAIMS + secrets.randbelow(2**53 - EARLIER_CLAIMS)


# A body whose code the owner entered, and which did not fetch its token yet.
_CONFIRMED = "device_id = ? AND client_id = ? AND secret_hash = ? AND code IS NULL AND expires_at > ?"


class Store:
    """Thread-safe access to the instance database."""

    def __init__(self, path: Path | str, key_dir: Path | None = None) -> None:
        """Open or create the database. Its keys live in ``key_dir``, by default ``keys`` next to it.

        Raises:
            NotReleased: The database was restored and waits for its review (``pebbo.restored``).
                Nothing was changed.
        """
        memory = str(path) == ":memory:"
        # The database file, for what an instance keeps next to it. A database in memory has none.
        self.path = None if memory else Path(path).absolute()
        if not memory:
            if restored.is_work_directory(Path(path).absolute().parent):
                raise restored.NotReleased
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), timeout=BUSY_SECONDS, check_same_thread=False)
        try:
            found = restored.found_in(self._db)
            if found is not None and found.state != "released":
                raise restored.NotReleased
        except BaseException:
            self._db.close()
            raise
        # Names the restore this database comes from, "" if it never was restored.
        self.restored_mark = found.mark if found is not None else ""
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        # In memory only, like the conversations that compare them.
        self._voice_epochs: dict[int, int] = {}
        # What else ends with a voice, see ``when_a_voice_ends``.
        self._voice_ended: list[Callable[[], None]] = []
        # Who wants to know that a phone came or went, see ``when_phones_change``.
        self._phones_changed: list[Callable[[], None]] = []
        # The voice requests rejected since the core started, with the person each one named.
        self._rejected_claims: dict[int, int | None] = {}
        # Those a voice took back, until they are deleted. They count as gone from the moment of the no.
        self._withdrawn_claims: set[int] = set()
        # Those of which it is not sure yet that nobody said no and that the body is still paired.
        self._held_claims: set[int] = set()
        # What the conversations still have to do with them.
        self._voice_work: set[Future[Any]] = set()
        self._memory_generations: dict[int, int] = {}
        # In memory only, like the conversations that ask for them, see ``edits_since``.
        self._edits: deque[Edit] = deque(maxlen=1000)
        # Until when each open phone pairing lasts, measured by ``steady``.
        self._pairings_until: dict[int, float] = {}
        # The phones that did not use their token yet.
        self._unconfirmed_phones: dict[int, _Unconfirmed] = {}
        # The latest pairings that ended, the last one at the end.
        self._ended_pairings: dict[int, EndedPairing] = {}
        # The number of each person's newest pairing since the start, however long ago it ended.
        self._newest_pairings: dict[int, int] = {}
        # Services of this instance that know the database, themselves or through who uses them, by
        # name. They end with it. A table in their module would keep both for good, even one with
        # weak keys, because its values hold the key.
        self.services: dict[str, object] = {}
        # The language of what the core says on its own, such as a reminder or a routine. The app sets it.
        self.language = DEFAULT
        self.public_hosts = PublicHosts()
        self.home_names = HomeNames()
        # Before an introduction is transcribed we cannot know which name it will mention.
        self._people_revision = 0
        with self._lock:
            self._db.execute("PRAGMA foreign_keys = ON")
            # What a changed or removed row held is overwritten in its place instead of only released.
            self._db.execute("PRAGMA secure_delete = ON")
            new = self._db.execute("SELECT 1 FROM sqlite_master").fetchone() is None
            self._db.executescript(SCHEMA)
            self._db.executescript(voice_consent.SCHEMA)
            voice_consent.add_missing_columns(self._db)
            self._db.executescript(INTEGRATIONS_SCHEMA)
            keep_only_hashes(self._db)
            if self._db.execute(
                "SELECT 1 FROM sqlite_master WHERE name = ?", (BODY_TOKENS_TABLE,)
            ).fetchone():
                try:
                    _rewrite(self._db)
                except sqlite3.Error as error:  # In use or no space. The next start tries again.
                    logger.warning("The database file could not be rewritten: {}", type(error).__name__)
            mcp_names.add_missing_columns(self._db)
            self._db.executescript(PHONE_SCHEMA)
            self._db.executescript(row_ids.SCHEMA)
            row_ids.start(self._db, new=new)
            with self._db:
                voice_consent.switch_off_without_consent(self._db)
            for row in self._db.execute("SELECT id, person_id FROM phone_pairings"):
                self._newest_pairings[row["person_id"]] = row["id"]
        # Seals the secrets the core must read back (see ``pebbo.vault``).
        self.vault = Vault(None if memory else key_dir or default_key_dir(Path(path)), self._db, self._lock)

    def close(self) -> None:
        self.finish_withdrawals()
        with self._lock:
            self._db.close()
        self.public_hosts.close()
        self.home_names.close()

    # People ---------------------------------------------------------------

    def add_person(self, name: str, role: Role) -> Person:
        name = name.strip()
        if not name:
            raise ValueError("A person needs a name.")
        if role not in ROLES:
            raise ValueError(f"Unknown role {role!r}.")
        with self._lock, self._db:
            if role == "owner" and self._db.execute("SELECT 1 FROM people WHERE role = 'owner'").fetchone():
                raise ValueError("This Pebbo already has an owner.")
            cursor = self._db.execute(
                "INSERT INTO people (id, name, role, voice_enabled, created_at) VALUES (?, ?, ?, 0, ?)",
                (row_ids.next_number(self._db, "people"), name, role, time.time()),
            )
            self._people_revision += 1
        person = self.person(int(cursor.lastrowid or 0))
        if person is None:
            raise RuntimeError("The new person could not be read back.")
        return person

    def people(self) -> list[Person]:
        with self._lock:
            return self._people()

    def voice_snapshot(self) -> tuple[int, dict[int, int]]:
        """At speech start, remember the possible names as a group and each voice separately."""
        with self._lock:
            return self._people_revision, {
                person.id: person.voice_epoch
                for person in self._people()
                if person.voice_enabled and person.voice_samples
            }

    def _people(self) -> list[Person]:
        rows = self._db.execute(
            "SELECT p.*, COALESCE(v.samples, 0) AS samples FROM people p "
            "LEFT JOIN voiceprints v ON v.person_id = p.id ORDER BY p.id"
        ).fetchall()
        return [self._person(row) for row in rows]

    def person(self, person_id: int) -> Person | None:
        with self._lock:
            row = self._db.execute(
                "SELECT p.*, COALESCE(v.samples, 0) AS samples FROM people p "
                "LEFT JOIN voiceprints v ON v.person_id = p.id WHERE p.id = ?",
                (person_id,),
            ).fetchone()
            return self._person(row) if row else None

    def find_person(self, name: str) -> Person | None:
        wanted = name.strip().lower()
        return next((person for person in self.people() if person.name.lower() == wanted), None)

    def find_similar_person(self, name: str) -> Person | None:
        """Find a person whose name sounds like ``name``, for names misheard by speech recognition."""
        people = self.people()
        wanted = name.strip().lower()
        exact = next((person for person in people if person.name.lower() == wanted), None)
        if exact or len(name.strip()) < 3:
            return exact
        scored = [(SequenceMatcher(None, wanted, p.name.lower()).ratio(), p) for p in people]
        score, person = max(scored, key=lambda pair: pair[0], default=(0.0, None))
        return person if score >= SIMILAR_NAME else None

    def person_called(self, name: str, *, among: list[Person] | None = None) -> Person | None:
        """The one person a voice can mean with this name, for a consent.

        A first name is enough if it fits one profile, and the full name always does. Parts of a name
        may be misheard. Raises ``NameUnclear`` if several people could be meant, and
        ``SomeoneElsesName`` for "Saras Mann" if Pebbo knows a Sara and no Saras.
        """
        people = self.people() if among is None else among
        said = name_parts(name)
        if not said:
            return None
        if len(said) > 1:
            for person in people:
                if name_parts(person.name) == said:
                    return person
        known = {part for person in people for part in name_parts(person.name)}
        if any(part.endswith("s") and part[:-1] in known and part not in known for part in said[:-1]):
            raise SomeoneElsesName("This is someone who belongs to a person with this name.")
        for least in (1.0, SIMILAR_NAME):
            found = [person for person in people if _fits(said, name_parts(person.name), least)]
            if len(found) > 1:
                raise NameUnclear("This name fits several people.")
            if found:
                return found[0]
        return None

    def update_person(self, person_id: int, *, name: str | None = None) -> None:
        with self._lock, self._db:
            if name is not None and name.strip():
                changed = self._db.execute(
                    "UPDATE people SET name = ? WHERE id = ? AND name <> ?",
                    (name.strip(), person_id, name.strip()),
                ).rowcount
                # Another connection can rename a person without ever opening the peer service.
                # A later change back to the earlier name must not restore the pairing's permission.
                if (
                    changed
                    and self._db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'handoff_people'"
                    ).fetchone()
                ):
                    self._db.execute("DELETE FROM handoff_people WHERE person_id = ?", (person_id,))
                self._people_revision += 1

    def remove_person(self, person_id: int) -> None:
        with self._lock, self._db:
            self._delete_voice(person_id)
            self._db.execute("DELETE FROM people WHERE id = ?", (person_id,))
            # The audit outlives a request. Its number must not point to the next profile.
            if self._db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'approval_audit'"
            ).fetchone():
                self._db.execute(
                    "UPDATE approval_audit SET person_id = NULL WHERE person_id = ?", (person_id,)
                )
            # The number can go to someone new, who has nothing to do with these.
            self._newest_pairings.pop(person_id, None)
            for ended in [end for end in self._ended_pairings.values() if end.person_id == person_id]:
                del self._ended_pairings[ended.id]
            self._phones_change()  # Theirs are gone with them.

    def _person(self, row: sqlite3.Row) -> Person:
        """Call it with the lock held, so the row, the consent and the epoch belong together."""
        consent, samples = voice_consent.consent_of(self._db, row["id"]), int(row["samples"])
        status = voice_consent.status(bool(row["voice_enabled"]), samples, consent)
        return Person(
            row["id"],
            row["name"],
            row["role"],
            status == "on",
            samples,
            self._voice_epochs.get(row["id"], 0),
            status,
            consent if status in ("on", "paused") else None,
        )

    def _voice_status(self, person_id: int) -> VoiceStatus | None:
        """Call it with the lock held. ``None`` if there is no such person."""
        row = self._db.execute(
            "SELECT p.voice_enabled, COALESCE(v.samples, 0) FROM people p "
            "LEFT JOIN voiceprints v ON v.person_id = p.id WHERE p.id = ?",
            (person_id,),
        ).fetchone()
        if row is None:
            return None
        return voice_consent.status(bool(row[0]), row[1], voice_consent.consent_of(self._db, person_id))

    # Consent to voice recognition (decision 183) ----------------------------

    def agree_as_owner(self, person_id: int, agreed_to: str) -> VoiceAnswer:
        """The owner agrees in the control centre, which only stands for their own voice."""
        with self._writing():
            if self._role(person_id) not in (None, "owner"):
                return "not_theirs"
            return self._agree(person_id, agreed_to, "control centre", time.time())

    def agree_by_phone(self, person_id: int, phone_id: int, token_hash: str, agreed_to: str) -> VoiceAnswer:
        """A person agrees on their own phone. Raises ``LookupError`` once its pairing ended."""
        with self._writing():
            self.check_pairing_locked(person_id, f"phone:{phone_id}", token_hash)
            return self._agree(person_id, agreed_to, "phone", time.time())

    def _role(self, person_id: int) -> Role | None:
        row = self._db.execute("SELECT role FROM people WHERE id = ?", (person_id,)).fetchone()
        return row["role"] if row else None

    def _agree(self, person_id: int, agreed_to: str, via: Via, at: float) -> VoiceAnswer:
        """Call it with the lock held, in a transaction. The only place that switches a voice on."""
        role = self._role(person_id)
        if role is None:
            return "no_person"
        if role == "child":
            return "child"
        if agreed_to != AGREED_TO:
            return "other_text"
        if self._voice_status(person_id) == "on":
            return "done"  # The consent that is there says when and how it was given.
        self._db.execute(
            "INSERT OR REPLACE INTO voice_consents (person_id, agreed_to, agreed_at, via) "
            "VALUES (?, ?, ?, ?)",
            (person_id, agreed_to, at, via),
        )
        self._switch_voice_on(person_id)
        return "done"

    def _switch_voice_on(self, person_id: int) -> None:
        self._db.execute("UPDATE people SET voice_enabled = 1 WHERE id = ?", (person_id,))
        self._people_revision += 1

    def pause_voice(self, person_id: int, pairing: tuple[int, str] | None = None) -> VoiceAnswer:
        """Neither recognise a voice nor learn from it until its person resumes. Keeps it stored.

        ``pairing`` is the phone and the hash of its token, as for :meth:`agree_by_phone`. Without
        one it comes from the control centre, where the owner pauses their own voice.
        """
        with self._writing():
            if (refused := self._not_own_voice(person_id, pairing)) is not None:
                return refused
            status = self._voice_status(person_id)
            if status == "on":
                self._db.execute(
                    "UPDATE voice_consents SET paused_at = ? WHERE person_id = ?", (time.time(), person_id)
                )
                # An earlier version of Pebbo only knows this switch.
                self._db.execute("UPDATE people SET voice_enabled = 0 WHERE id = ?", (person_id,))
                self._end_voice(person_id)
            return "done" if status in ("on", "paused") else "not_agreed"

    def resume_voice(self, person_id: int, pairing: tuple[int, str] | None = None) -> VoiceAnswer:
        """End a pause. Without a consent that still stands there is nothing to resume."""
        with self._writing():
            if (refused := self._not_own_voice(person_id, pairing)) is not None:
                return refused
            status = self._voice_status(person_id)
            if status == "paused":
                self._db.execute(
                    "UPDATE voice_consents SET paused_at = NULL WHERE person_id = ?", (person_id,)
                )
                self._switch_voice_on(person_id)
            return "done" if status in ("on", "paused") else "not_agreed"

    def _not_own_voice(self, person_id: int, pairing: tuple[int, str] | None) -> VoiceAnswer | None:
        """Why this is not the person's own decision. Raises ``LookupError`` once the pairing ended."""
        if pairing is not None:
            phone_id, token_hash = pairing
            self.check_pairing_locked(person_id, f"phone:{phone_id}", token_hash)
            return None
        role = self._role(person_id)
        return None if role == "owner" else "no_person" if role is None else "not_theirs"

    def withdraw_voice(self, person_id: int, pairing: tuple[int, str] | None = None) -> VoiceAnswer:
        """Take the consent back and delete the voice. The owner may do this for everyone."""
        with self._writing():
            if pairing is not None:
                self._not_own_voice(person_id, pairing)
            self._db.execute("UPDATE people SET voice_enabled = 0 WHERE id = ?", (person_id,))
            self._db.execute("DELETE FROM voice_consents WHERE person_id = ?", (person_id,))
            self._delete_voice(person_id)
        return "done"

    @contextmanager
    def _writing(self, *, beside: bool = False) -> Iterator[None]:
        """Hold the write lock of the database from the first read, so nothing comes in between.

        ``beside`` lets everything else go on while another program holds that lock. Only for a thread
        that may wait by itself.
        """
        with self._begun_beside() if beside else self._lock:
            if not beside:
                self._db.execute("BEGIN IMMEDIATE")
            try:
                # Also those that could not be deleted when a voice took them back.
                withdrawn = tuple(self._withdrawn_claims)
                self._db.executemany("DELETE FROM voice_claims WHERE id = ?", [(n,) for n in withdrawn])
                yield
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise
            self._withdrawn_claims.difference_update(withdrawn)
            self._held_claims.difference_update(withdrawn)

    @contextmanager
    def _begun_beside(self) -> Iterator[None]:
        """Our own lock with a transaction that has begun, without holding it while the database is busy."""
        until = time.monotonic() + BUSY_SECONDS
        while True:
            with self._lock:
                if self._begin_now(last=time.monotonic() > until):
                    yield
                    return
            time.sleep(0.02)

    def _begin_now(self, *, last: bool) -> bool:
        """Begin a transaction if nobody else uses the database. The ``last`` attempt raises instead.

        Exclusive, so its end does not have to wait for another program that is still reading.
        """
        [waits] = self._db.execute("PRAGMA busy_timeout").fetchone()
        self._db.execute("PRAGMA busy_timeout = 0")
        try:
            self._db.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            if last:
                raise
            return False
        finally:
            self._db.execute(f"PRAGMA busy_timeout = {int(waits)}")
        return True

    # Voices ---------------------------------------------------------------

    def voiceprints(self) -> dict[int, tuple[np.ndarray, int]]:
        """The voice fingerprint and sample count of everyone whose consent stands, see ``voice_status``.

        Nothing else hands out a stored voice, so whoever is not in here cannot be recognised.
        """
        with self._lock:
            allowed = {person.id for person in self._people() if person.voice_enabled}
            rows = self._db.execute("SELECT person_id, embedding, samples FROM voiceprints").fetchall()
            rows = [row for row in rows if row["person_id"] in allowed]
        return {row["person_id"]: (_vector(row["embedding"]), int(row["samples"])) for row in rows}

    def save_voiceprint(
        self, person_id: int, embedding: np.ndarray, samples: int, *, epoch: int | None = None
    ) -> bool:
        """Store a voice, if its person's consent stands. ``False`` if nothing was stored.

        With ``epoch`` only if no voice of this number was deleted or paused since.
        """
        with self._writing():
            if epoch is not None and self._voice_epochs.get(person_id, 0) != epoch:
                return False
            if self._voice_status(person_id) != "on":
                return False
            self._save_voiceprint(person_id, embedding, samples)
        return True

    def _save_voiceprint(self, person_id: int, embedding: np.ndarray, samples: int) -> None:
        """Call it with the lock held, in a transaction."""
        self._db.execute(
            "INSERT INTO voiceprints (person_id, embedding, samples, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(person_id) DO UPDATE SET embedding = excluded.embedding, "
            "samples = excluded.samples, updated_at = excluded.updated_at",
            (person_id, embedding.astype(np.float32).tobytes(), samples, time.time()),
        )
        self._people_revision += 1

    def voice_epoch(self, person_id: int) -> int:
        """The voice epoch of a number (see ``Person``), also if nobody has it right now."""
        with self._lock:
            return self.voice_epoch_locked(person_id)

    def voice_epoch_locked(self, person_id: int) -> int:
        """See :meth:`voice_epoch`. Call it with the lock held."""
        return self._voice_epochs.get(person_id, 0)

    def voice_epoch_now(self, person_id: int) -> int:
        """See :meth:`voice_epoch`. For the audio output, which must not wait for a commit of another
        thread. Reading one entry needs no lock, and a deleted voice counts here from the first moment.
        """
        return self._voice_epochs.get(person_id, 0)

    def when_a_voice_ends(self, end: Callable[[], None]) -> None:
        """Have ``end`` called whenever a voice is deleted or paused, once its epoch is over.

        It is called with the lock held, in the transaction that ends the voice, so what it
        ends in the database ends in the same step.
        """
        self._voice_ended.append(end)

    def reset_voice(self, person_id: int) -> None:
        """Delete a voice, so Pebbo learns it anew. The person's consent stays as it is."""
        with self._lock, self._db:
            self._delete_voice(person_id)

    def _delete_voice(self, person_id: int) -> None:
        """Call it with the lock held, in a transaction."""
        self._delete_voiceprint(person_id)
        self._end_voice(person_id)

    def _delete_voiceprint(self, person_id: int) -> None:
        self._db.execute("DELETE FROM voiceprints WHERE person_id = ?", (person_id,))

    def _end_voice(self, person_id: int) -> None:
        """Call it with the lock held. What was recognised by this voice no longer counts.

        The epoch ends what runs in memory. Open voice requests are stored and outlive a restart,
        so they are deleted: those in this person's name, and those that name nobody, because
        they could be assigned to this person too. So a request that is still there was made
        after the last withdrawal of everyone it can be confirmed for (decision 129).
        A rejection was about the voice that is gone now, so it ends too.
        """
        self._people_revision += 1
        self._voice_epochs[person_id] = self._voice_epochs.get(person_id, 0) + 1
        self._db.execute("DELETE FROM voice_claims WHERE person_id = ? OR person_id IS NULL", (person_id,))
        self._rejected_claims = {
            number: named for number, named in self._rejected_claims.items() if named != person_id
        }
        for end in self._voice_ended:
            end()

    def add_voice_claim(
        self,
        claimed_name: str,
        embedding: np.ndarray,
        *,
        revision: int | None = None,
        agreed_to: str | None = None,
        earlier: list[VoiceClaim] | None = None,
    ) -> VoiceClaim:
        """Keep a voice that introduced itself, until someone confirms whose it is, under the name as
        it was said: whoever confirms has to see it when it is not quite the name of the profile.

        ``agreed_to`` is what it agreed to in the same sentence. Without that, the person with exactly
        this name must have agreed before, or it raises ``NotAgreed`` and keeps nothing. So does a name that
        fits several people (``NameUnclear``). With ``revision``
        it only proposes the introduction if the people have not changed since speech began.

        ``earlier`` holds the latest request of the same conversation for each name, and this one from now
        on. While one for this name is open, it stays the only one. Once it was rejected, saying the name
        again must not ask the same question again. Nobody sees a new one before :meth:`show_voice_claim`.
        All of this, whom the name means included, is decided
        under the write lock, so a refusal waits for the database like a request.
        """
        with self._writing(beside=True):
            person = self.person_called(claimed_name, among=self._people())
            # The same name may have been written differently, or have had no profile yet.
            same = [claim for claim in earlier or () if self._names_the_same(claim, claimed_name, person)]
            before = same[-1] if same else None
            became = self._claim_state(before.id) if before is not None else "gone"
            if before is not None and became == "open":
                return before
            if became == "rejected":
                raise LookupError("This request was rejected.")
            if revision is not None and revision != self._people_revision:
                raise LookupError("The people this voice was proposed for have changed.")
            if person is not None and person.role == "child":
                raise ChildsVoice("Pebbo keeps no voice of a child.")
            stands = person is not None and person.voice_enabled and same_name(claimed_name, person.name)
            if agreed_to != AGREED_TO and not stands:
                raise NotAgreed("Nobody agreed that this voice may be kept.")
            claim = VoiceClaim(
                _unused_number(),
                claimed_name.strip(),
                person.id if person else None,
                time.time(),
                agreed_to if agreed_to == AGREED_TO else None,
            )
            self._db.execute(
                "INSERT INTO voice_claims (id, claimed_name, person_id, embedding, created_at, agreed_to) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    claim.id,
                    claim.claimed_name,
                    claim.person_id,
                    embedding.astype(np.float32).tobytes(),
                    claim.created_at,
                    claim.agreed_to,
                ),
            )
            if earlier is not None:
                self._held_claims.add(claim.id)
        if earlier is not None:
            earlier[:] = [each for each in earlier if each is not before] + [claim]
        return claim

    def voice_claims(self) -> list[VoiceClaim]:
        """The open requests, oldest first. Their numbers say nothing about their order."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM voice_claims ORDER BY created_at, id").fetchall()
        return [
            VoiceClaim(row["id"], row["claimed_name"], row["person_id"], row["created_at"], row["agreed_to"])
            for row in rows
            if not self._claim_hidden(row["id"])
        ]

    def _claim_hidden(self, claim_id: int) -> bool:
        return claim_id in self._withdrawn_claims or claim_id in self._held_claims

    def show_voice_claim(self, claim_id: int) -> None:
        """From now on the request can be seen and confirmed."""
        self._held_claims.discard(claim_id)

    def claim_candidates(self, claim: VoiceClaim) -> list[int]:
        """The people this request can be confirmed for right now, as :meth:`confirm_voice_claim` decides."""
        with self._lock:
            return [
                person.id
                for person in self._people()
                if self._claim_refused(claim.id, claim.claimed_name, claim.person_id, claim.agreed_to, person)
                is None
            ]

    def reject_voice_claim(self, claim_id: int) -> bool:
        """Remove a request and its voice for good. ``False`` if it is no longer open."""
        with self._lock, self._db:
            row = self._db.execute("SELECT person_id FROM voice_claims WHERE id = ?", (claim_id,)).fetchone()
            if row is None or self._claim_hidden(claim_id):
                return False  # Also if the voice took it back. That is no rejection: it may agree again.
            self._db.execute("DELETE FROM voice_claims WHERE id = ?", (claim_id,))
            self._rejected_claims[claim_id] = row["person_id"]
        return True

    def end_voice_claims(self, claim_ids: Iterable[int]) -> None:
        """From now on nobody sees or confirms these requests. Does not wait for the database."""
        self._withdrawn_claims.update(claim_ids)

    def withdraw_voice_claims(self, claim_ids: Iterable[int]) -> None:
        """Remove requests because the voice took its consent back. It may agree again.

        If the database cannot be written now, they stay ended and the next write deletes them.
        """
        self.end_voice_claims(claim_ids)
        with self._writing(beside=True):
            pass  # It deletes them, and whatever could not be deleted earlier.

    def finish_before_end(self, work: Future[Any]) -> None:
        """Have :meth:`finish_withdrawals` wait for something a conversation does with its requests."""
        self._voice_work.add(work)
        work.add_done_callback(self._voice_work.discard)

    def finish_withdrawals(self) -> None:
        """Before Pebbo ends: delete what a voice took back while the database could not be written."""
        # A no that still waits for its turn knows only then which request it means.
        if wait(tuple(self._voice_work), timeout=2 * BUSY_SECONDS).not_done:
            logger.error(
                "The database is still busy, so a voice request that was taken back may stay stored. "
                "Check the open requests in the control centre after the next start."
            )
        if not self._withdrawn_claims:
            return
        try:
            self.withdraw_voice_claims(())
        except sqlite3.Error:
            logger.error(
                "The database could not be written, so {} voice requests that were taken back are still "
                "stored. Reject the open requests in the control centre after the next start.",
                len(self._withdrawn_claims),
            )

    def _claim_state(self, claim_id: int) -> ClaimState:
        """What became of a request made since the core started. The caller holds the lock."""
        if claim_id in self._rejected_claims:
            return "rejected"
        if claim_id in self._withdrawn_claims:
            return "gone"
        row = self._db.execute("SELECT 1 FROM voice_claims WHERE id = ?", (claim_id,)).fetchone()
        return "open" if row else "gone"

    def confirm_voice_claim(self, claim_id: int, person_id: int, merge: Merge) -> ClaimAnswer:
        """Link the voice of a request to a person, or change nothing and say why.

        The write lock of the database is held from the first read, so a withdrawal, a removed
        profile or another decision happens completely before or completely after this one.
        """
        with self._writing():
            return self._confirm_voice_claim(claim_id, person_id, merge)

    def _names_the_same(self, claim: VoiceClaim, name: str, person: Person | None) -> bool:
        """Whether an earlier request is about whom a name means now, ``person`` if that is a profile."""
        if claim.person_id is not None:
            return person is not None and person.id == claim.person_id
        if same_name(claim.claimed_name, name):
            return True
        return person is not None and self._who_is_called(claim.claimed_name) == person

    def _who_is_called(self, name: str) -> Person | None:
        """The one person a name means right now, if it is not more. The caller holds the lock."""
        try:
            return self.person_called(name, among=self._people())
        except NameUnclear:
            return None

    def _claim_refused(
        self, claim_id: int, name: str, named: int | None, agreed_to: str | None, person: Person
    ) -> ClaimAnswer | None:
        """Why a request cannot be confirmed for a person, ``None`` if it can."""
        if named not in (None, person.id):
            return "other_person"
        if claim_id < EARLIER_CLAIMS:
            return "outdated"
        if person.role == "child":
            return "child"
        if person.voice_enabled:
            return None
        if agreed_to != AGREED_TO:
            return "not_agreed"
        # The voice agreed under its own name. That is no consent of someone with another name, also
        # when the profile it was taken for has been given another one since.
        called = self._who_is_called(name)
        return None if called is not None and called.id == person.id else "not_agreed"

    def _confirm_voice_claim(self, claim_id: int, person_id: int, merge: Merge) -> ClaimAnswer:
        person = next((person for person in self._people() if person.id == person_id), None)
        if person is None:
            return "no_person"
        claim = self._db.execute("SELECT * FROM voice_claims WHERE id = ?", (claim_id,)).fetchone()
        if claim is None or self._claim_hidden(claim_id):
            return "gone"
        refused = self._claim_refused(
            claim_id, claim["claimed_name"], claim["person_id"], claim["agreed_to"], person
        )
        if refused is not None:
            return refused
        if not person.voice_enabled:
            # The person agreed with this very voice, so it replaces one that nobody agreed to or
            # that was paused. Whoever confirms says whose voice it is, nothing else.
            self._delete_voiceprint(person_id)
            self._agree(person_id, claim["agreed_to"], "conversation", claim["created_at"])
        current = self._db.execute(
            "SELECT embedding, samples FROM voiceprints WHERE person_id = ?", (person_id,)
        ).fetchone()
        vector, samples = merge(
            _vector(current["embedding"]) if current else None,
            int(current["samples"]) if current else 0,
            _vector(claim["embedding"]),
        )
        self._save_voiceprint(person_id, vector, samples)
        self._db.execute("DELETE FROM voice_claims WHERE id = ?", (claim_id,))
        return "linked"

    # Memories -------------------------------------------------------------

    def add_memory(
        self,
        person_id: int | None,
        kind: MemoryKind,
        text: str,
        source: str = "said",
        *,
        epoch: int | None = None,
        origin: str = "",
        pairing: str = "",
        replaces: Memory | None = None,
        duplicates: Sequence[Memory] = (),
    ) -> Memory:
        """Keep a memory, raising MemoryChanged if its replacement target has changed.

        ``replaces`` is the entry of the same person that goes for it, and ``duplicates`` are other
        entries that go with that one, such as the same text stored twice. All of it happens or
        nothing, and each entry must still be stored as it was read. With ``epoch``, raises
        ``LookupError`` if this number's voice was deleted since, and with ``origin`` if the pairing
        of the phone it was asked through ended.
        """
        text = " ".join(text.split())
        if not text:
            raise ValueError("A memory needs text.")
        now = time.time()
        with self._writing():
            self.check_voice_epoch_locked(person_id, epoch)
            if person_id is not None and origin.startswith("phone:"):
                self.check_pairing_locked(person_id, origin, pairing)
            for old in ([replaces] if replaces is not None else []) + list(duplicates):
                if old.person_id != person_id or not self._delete_same(old):
                    raise MemoryChanged
            cursor = self._db.execute(
                "INSERT INTO memories (id, person_id, kind, text, source, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (row_ids.next_number(self._db, "memories"), person_id, kind, text, source, now),
            )
            number = int(cursor.lastrowid or 0)
            generation = self._memory_generations.get(number, 0) + 1
            self._memory_generations[number] = generation
            return Memory(number, person_id, kind, text, source, now, generation)

    def memories(
        self,
        person_id: int | None = None,
        *,
        kind: MemoryKind | None = None,
        source: str | None = None,
        limit: int = 200,
    ) -> list[Memory]:
        """Memories of one person (``None`` means household memories), newest first."""
        query = "SELECT * FROM memories WHERE person_id IS ?"
        values: list[object] = [person_id]
        if kind:
            query += " AND kind = ?"
            values.append(kind)
        if source:
            query += " AND source = ?"
            values.append(source)
        query += " ORDER BY created_at DESC, id DESC LIMIT ?"
        values.append(limit)
        with self._lock:
            rows = self._db.execute(query, values).fetchall()
            return [self._memory(row) for row in rows]

    def facts(self, person_id: int | None) -> list[Memory]:
        """Every fact and preference of one person, newest first, however many summaries there are.

        All of them: a correction may name a fact that is older than what a prompt shows.
        """
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM memories WHERE person_id IS ? AND kind != 'summary' "
                "ORDER BY created_at DESC, id DESC",
                (person_id,),
            ).fetchall()
            return [self._memory(row) for row in rows]

    def all_memories(self) -> list[Memory]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM memories ORDER BY created_at DESC, id DESC").fetchall()
            return [self._memory(row) for row in rows]

    def update_memory(
        self,
        memory_id: int,
        text: str,
        *,
        seen: Memory | None = None,
        outdated: Callable[[str], bool] | None = None,
        origin: str = "",
        pairing: str = "",
    ) -> None:
        """Change the text of an entry and tell the running conversations.

        With ``seen`` only while the entry still reads like that, else raises MemoryChanged.
        ``outdated`` says which of the person's quoted summaries go out of use with it. ``origin``
        and ``pairing`` name the phone it was asked for on, and raise ``LookupError`` once that
        pairing ended. All of it happens or nothing.
        """
        text = " ".join(text.split())
        if not text:
            raise ValueError("A memory needs text.")
        with self._lock:
            with self._db:
                # Also keeps another process from writing in between.
                self._db.execute("BEGIN IMMEDIATE")
                row = self._db.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
                now = self._memory(row) if row else None
                # First, also if the entry went together with its person.
                asked = seen or now
                if origin and asked is not None and asked.person_id is not None:
                    self.check_pairing_locked(asked.person_id, origin, pairing)
                if seen is not None and now != seen:
                    raise MemoryChanged
                if now is None or now.text == text:
                    return
                self._db.execute("UPDATE memories SET text = ? WHERE id = ?", (text, memory_id))
                quotes = self._db.execute(
                    "SELECT id, text FROM memories WHERE person_id = ? AND kind = 'summary' AND source = ?",
                    (now.person_id, QUOTED_SUMMARY),
                ).fetchall()
                old = [
                    (WITHDRAWN_SUMMARY, quote["id"])
                    for quote in quotes
                    if outdated and outdated(quote["text"])
                ]
                self._db.executemany("UPDATE memories SET source = ? WHERE id = ?", old)
            # Only once it is stored: a conversation must not let go of what still stands.
            number = self._edits[-1].number + 1 if self._edits else 1
            self._edits.append(Edit(number, now.person_id, now.text, text))

    def edits_since(self, number: int, people: Collection[int]) -> tuple[int, list[Edit]]:
        """The facts of these people and of the household that were edited after edit ``number``.

        Also returns the number of the latest edit, to ask from there the next time.
        """
        with self._lock:
            latest = self._edits[-1].number if self._edits else 0
            return latest, [
                edit
                for edit in self._edits
                if edit.number > number and (edit.person_id is None or edit.person_id in people)
            ]

    def delete_memory(self, memory_id: int) -> bool:
        with self._lock, self._db:
            return self._db.execute("DELETE FROM memories WHERE id = ?", (memory_id,)).rowcount > 0

    def forget_memory(self, memory: Memory, *, epoch: int) -> bool:
        """Delete this very memory of a person. Raises ``LookupError`` like :meth:`add_memory`."""
        with self._lock, self._db:
            self.check_voice_epoch_locked(memory.person_id, epoch)
            return self._delete_same(memory)

    def _delete_same(self, memory: Memory) -> bool:
        """Call it with the lock held. The number of a deleted memory may be another one's by now."""
        if self._memory_generations.get(memory.id, 0) != memory.generation:
            return False
        return (
            self._db.execute(
                "DELETE FROM memories WHERE id = ? AND person_id IS ? AND kind = ? AND text = ? "
                "AND source = ? AND created_at = ?",
                (memory.id, memory.person_id, memory.kind, memory.text, memory.source, memory.created_at),
            ).rowcount
            > 0
        )

    def check_voice_epoch_locked(self, person_id: int | None, epoch: int | None) -> None:
        """Call it with the lock held, in the same transaction as what is written."""
        if epoch is not None and person_id is not None and self._voice_epochs.get(person_id, 0) != epoch:
            raise LookupError("The voice this was recognised by was deleted.")

    def withdraw_summaries(
        self, person_id: int, quotes: Sequence[Memory] | None = None, *, epoch: int | None = None
    ) -> None:
        """Stop using a person's quoted summaries, all of them or only ``quotes``.

        They stay visible until someone deletes them. With ``epoch``, raises ``LookupError`` like
        :meth:`add_memory`.
        """
        query = "UPDATE memories SET source = ? WHERE person_id = ? AND kind = 'summary' AND source = ?"
        values = (WITHDRAWN_SUMMARY, person_id, QUOTED_SUMMARY)
        with self._lock, self._db:
            self.check_voice_epoch_locked(person_id, epoch)
            if quotes is None:
                self._db.execute(query, values)
                return
            # The number of a deleted quote may be another one's by now.
            same = [q.id for q in quotes if self._memory_generations.get(q.id, 0) == q.generation]
            self._db.executemany(f"{query} AND id = ?", [(*values, number) for number in same])

    def prune_summaries(self, person_id: int, keep: int = 20, *, epoch: int | None = None) -> None:
        """Keep the newest quoted summaries. Those no longer in use are never removed here."""
        with self._lock, self._db:
            self.check_voice_epoch_locked(person_id, epoch)
            self._db.execute(
                "DELETE FROM memories WHERE person_id = ? AND kind = 'summary' AND source = ? AND id NOT IN "
                "(SELECT id FROM memories WHERE person_id = ? AND kind = 'summary' AND source = ? "
                "ORDER BY created_at DESC, id DESC LIMIT ?)",
                (person_id, QUOTED_SUMMARY, person_id, QUOTED_SUMMARY, keep),
            )

    def _memory(self, row: sqlite3.Row) -> Memory:
        return Memory(
            row["id"],
            row["person_id"],
            row["kind"],
            row["text"],
            row["source"],
            row["created_at"],
            self._memory_generations.get(row["id"], 0),
        )

    # Reminders ------------------------------------------------------------

    def add_reminder(self, person_id: int, text: str, due_at: float, *, epoch: int | None = None) -> Reminder:
        with self._lock, self._db:
            self.check_voice_epoch_locked(person_id, epoch)
            return self.add_reminder_locked(person_id, text, due_at)

    def add_reminder_locked(self, person_id: int, text: str, due_at: float) -> Reminder:
        """Insert in the caller's transaction, so the delivery settings can go with it."""
        text = " ".join(text.split())
        if not text:
            raise ValueError("A reminder needs text.")
        now = time.time()
        cursor = self._db.execute(
            "INSERT INTO reminders (id, person_id, text, due_at, status, created_at) "
            "VALUES (?, ?, ?, ?, 'pending', ?)",
            (row_ids.next_number(self._db, "reminders"), person_id, text, due_at, now),
        )
        return Reminder(int(cursor.lastrowid or 0), person_id, text, due_at, "pending", now)

    def reminders(self, person_id: int | None = None, *, pending_only: bool = True) -> list[Reminder]:
        with self._lock:
            return self.reminders_locked(person_id, pending_only=pending_only)

    def reminders_locked(self, person_id: int | None, *, pending_only: bool = True) -> list[Reminder]:
        """Read under the caller's lock, for example to check for a duplicate before inserting."""
        query = "SELECT * FROM reminders WHERE 1 = 1"
        values: list[object] = []
        if person_id is not None:
            query += " AND person_id = ?"
            values.append(person_id)
        if pending_only:
            query += " AND status = 'pending'"
        query += " ORDER BY due_at"
        rows = self._db.execute(query, values).fetchall()
        return [self._reminder(row) for row in rows]

    def due_reminders(self, now: float) -> list[Reminder]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM reminders WHERE status = 'pending' AND due_at <= ? ORDER BY due_at", (now,)
            ).fetchall()
        return [self._reminder(row) for row in rows]

    def mark_delivered(self, reminder_id: int) -> None:
        with self._lock, self._db:
            self._db.execute(
                "UPDATE reminders SET status = 'delivered', delivered_at = ? WHERE id = ?",
                (time.time(), reminder_id),
            )

    def pending_reminders(self, person: Person) -> PendingReminders:
        """What a cancellation for ``person`` may choose from, as it is now."""
        return PendingReminders(person, tuple(self.reminders(person.id)))

    def cancel_reminder(self, reminder_id: int) -> bool:
        with self._lock, self._db:
            return self._cancel_reminder(reminder_id)

    def cancel_selected_reminder(
        self,
        seen: PendingReminders,
        selected: Reminder,
        matches: Callable[[Reminder], bool],
        *,
        origin: str,
        pairing: str,
    ) -> bool:
        """Cancel only if the same reminder still matches alone.

        A number can be reused after a person is removed. Check the whole record and the
        selection under the write lock. The predicate must not call back into the store.
        Raises ``LookupError`` if the voice or the pairing that asked for it is gone.
        """
        person = seen.person
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            self.check_asker_locked(person, origin, pairing)
            rows = self._db.execute(
                "SELECT * FROM reminders WHERE person_id = ? AND status = 'pending'", (person.id,)
            )
            current = (self._reminder(row) for row in rows)
            if [r for r in current if matches(r)] != [selected] or not self._cancel_reminder(selected.id):
                return False
            row = self._db.execute("SELECT * FROM reminders WHERE id = ?", (selected.id,)).fetchone()
            if row is None or self._reminder(row) != replace(selected, status="cancelled"):
                self._db.rollback()
                return False
            return True

    def _cancel_reminder(self, reminder_id: int) -> bool:
        return (
            self._db.execute(
                "UPDATE reminders SET status = 'cancelled' WHERE id = ? AND status = 'pending'",
                (reminder_id,),
            ).rowcount
            > 0
        )

    @staticmethod
    def _reminder(row: sqlite3.Row) -> Reminder:
        return Reminder(
            row["id"], row["person_id"], row["text"], row["due_at"], row["status"], row["created_at"]
        )

    # Devices --------------------------------------------------------------

    def device(self, device_id: str, client_id: str) -> Device | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM devices WHERE device_id = ? AND client_id = ? AND status = 'paired'",
                (device_id, client_id),
            ).fetchone()
        return self._device(row) if row else None

    def device_by_id(self, row_id: int) -> Device | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM devices WHERE id = ? AND status = 'paired'", (row_id,)
            ).fetchone()
        return self._device(row) if row else None

    def device_by_token(self, token: str) -> Device | None:
        if not token:
            return None
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM devices WHERE token_hash = ? AND status = 'paired'", (hash_of_token(token),)
            ).fetchone()
        return self._device(row) if row else None

    def devices(self) -> list[Device]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM devices WHERE status = 'paired' ORDER BY id").fetchall()
        return [self._device(row) for row in rows]

    def request_pairing(
        self, device_id: str, client_id: str, board: str, code: str, expires_at: float, secret_hash: str
    ) -> None:
        """Let a body wait for its code to be entered, or give a waiting one a fresh code.

        The code and what follows from it belong to whoever knows the secret with this hash.
        """
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO body_pairings (device_id, client_id, secret_hash, board, code, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (device_id, client_id, secret_hash) DO UPDATE SET "
                "board = excluded.board, code = excluded.code, expires_at = excluded.expires_at",
                (device_id, client_id, secret_hash, board, code, expires_at),
            )

    def waiting_bodies(self) -> list[WaitingBody]:
        """The bodies whose code can be entered now. Whatever is over is deleted."""
        with self._lock, self._db:
            self._db.execute("DELETE FROM body_pairings WHERE expires_at <= ?", (time.time(),))
            rows = self._db.execute(
                "SELECT id, device_id, client_id, secret_hash, board, code, expires_at FROM body_pairings "
                "WHERE code IS NOT NULL ORDER BY id"
            ).fetchall()
        return [WaitingBody(*row) for row in rows]

    def pair_device(self, code: str, handover_until: float) -> Device | None:
        """Pair the body that shows this code, if the code is still valid.

        A body that was paired before keeps its number and name, but its earlier token ends. This is
        also so if it made up another ``client_id`` since then, as after its flash was erased.
        Until the given time the body can fetch its new token (``hand_over``). It does not exist before.
        """
        with self._lock, self._db:
            row = self._db.execute(
                "UPDATE body_pairings SET code = NULL, expires_at = ? "
                "WHERE code = ? AND expires_at > ? RETURNING id, device_id, client_id, board",
                (handover_until, code.strip(), time.time()),
            ).fetchone()
            if row is None:
                return None
            # Of several that call themselves alike, only the last one confirmed gets a token.
            self._db.execute(
                "DELETE FROM body_pairings WHERE code IS NULL AND device_id = ? AND id <> ?",
                (row["device_id"], row["id"]),
            )
            earlier = next(iter(self._paired_as(row["device_id"], row["client_id"])), None)
            self._db.execute(  # Also one that an earlier version left waiting.
                "DELETE FROM devices WHERE device_id = ? AND id IS NOT ?",
                (row["device_id"], earlier["id"] if earlier else None),
            )
            names = (row["client_id"], row["board"])
            if earlier:
                device = self._db.execute(
                    "UPDATE devices SET client_id = ?, board = ?, token_hash = NULL WHERE id = ? RETURNING *",
                    (*names, earlier["id"]),
                ).fetchone()
            else:
                device = self._db.execute(
                    "INSERT INTO devices (id, device_id, client_id, name, board, status, created_at) "
                    "VALUES (?, ?, ?, 'Pebbo', ?, 'paired', ?) RETURNING *",
                    (row_ids.next_number(self._db, "devices"), row["device_id"], *names, time.time()),
                ).fetchone()
        return self._device(device)

    def replaced_by(self, body: WaitingBody) -> list[Device]:
        """The entries whose place this body takes if the owner enters its code.

        The first one gives its name and number. Any others are deleted.
        """
        with self._lock:
            return [self._device(row) for row in self._paired_as(body.device_id, body.client_id)]

    def _paired_as(self, device_id: str, client_id: str) -> list[sqlite3.Row]:
        # Earlier versions could pair a body twice. Then the entry that was here last comes first.
        return self._db.execute(
            "SELECT * FROM devices WHERE device_id = ? AND status = 'paired' "
            "ORDER BY client_id = ? DESC, last_seen_at DESC, id",
            (device_id, client_id),
        ).fetchall()

    def awaits_token(self, device_id: str, client_id: str, secret_hash: str) -> bool:
        """Whether the owner entered the code of this body and its token was not handed over yet."""
        with self._lock:
            row = self._db.execute(
                f"SELECT 1 FROM body_pairings WHERE {_CONFIRMED}",  # noqa: S608
                (device_id, client_id, secret_hash, time.time()),
            ).fetchone()
        return row is not None

    def hand_over(self, device_id: str, client_id: str, secret_hash: str) -> tuple[Device, str] | None:
        """The paired body and its token, for whoever showed the code. Only the first call gets it.

        The token is made here and its hash is stored. Nobody can ask for it again.
        """
        token = secrets.token_urlsafe(32)
        with self._lock, self._db:
            if not self._db.execute(
                f"DELETE FROM body_pairings WHERE {_CONFIRMED}",  # noqa: S608
                (device_id, client_id, secret_hash, time.time()),
            ).rowcount:
                return None
            row = self._db.execute(
                "UPDATE devices SET token_hash = ? WHERE device_id = ? AND client_id = ? "
                "AND status = 'paired' RETURNING *",
                (hash_of_token(token), device_id, client_id),
            ).fetchone()
        return (self._device(row), token) if row else None

    def rename_device(self, row_id: int, name: str) -> None:
        with self._lock, self._db:
            self._db.execute("UPDATE devices SET name = ? WHERE id = ?", (name.strip(), row_id))

    def is_paired(self, device: Device) -> bool:
        """Whether exactly this pairing still stands, not just a device with the same number."""
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM devices WHERE id = ? AND device_id = ? AND client_id = ? AND token_hash = ? "
                "AND status = 'paired'",
                (device.id, device.device_id, device.client_id, device.token_hash),
            ).fetchone()
        return row is not None

    def is_paired_by_hash(self, token_hash: str) -> bool:
        """Whether the pairing whose token has this hash still stands."""
        with self._lock:
            return self.is_paired_by_hash_locked(token_hash)

    def is_paired_by_hash_locked(self, token_hash: str) -> bool:
        """Check a body's pairing within the caller's transaction."""
        found = self._db.execute(
            "SELECT 1 FROM devices WHERE status = 'paired' AND token_hash = ?", (token_hash,)
        ).fetchone()
        return found is not None

    def touch_device(self, device: Device) -> None:
        """Note that a paired device was here. A later device with its number is not touched."""
        with self._lock, self._db:
            self._db.execute(
                "UPDATE devices SET last_seen_at = ? WHERE id = ? AND token_hash = ?",
                (time.time(), device.id, device.token_hash),
            )

    def remove_device(self, row_id: int) -> bool:
        with self._lock, self._db:
            row = self._db.execute(
                "DELETE FROM devices WHERE id = ? RETURNING device_id", (row_id,)
            ).fetchone()
            if row is not None:  # If it did not fetch its token yet, it gets none.
                self._db.execute("DELETE FROM body_pairings WHERE code IS NULL AND device_id = ?", tuple(row))
        return row is not None

    @staticmethod
    def _device(row: sqlite3.Row) -> Device:
        return Device(
            row["id"],
            row["device_id"],
            row["client_id"],
            row["name"],
            row["board"],
            row["status"],
            row["token_hash"],
            row["created_at"],
            row["last_seen_at"],
        )

    # Feature modules ------------------------------------------------------

    def extension(self, schema: str) -> tuple[sqlite3.Connection, threading.Lock]:
        """Create the tables of a feature module and share this database with it.

        Routines and calendars keep their own tables in the same file (see
        ``pebbo.routines.storage`` and ``pebbo.calendars.storage``). They use the returned
        connection only while holding the returned lock.
        """
        with self._lock:
            self._db.executescript(schema)
        return self._db, self._lock

    # Integrations (MCP servers) -------------------------------------------

    def add_mcp_server(
        self,
        name: str,
        url: str,
        token: str,
        permission: IntegrationPermission = "household",
        *,
        enabled: bool = True,
        allow_public: bool = False,
        with_it: Callable[[sqlite3.Connection, McpServer], None] = lambda _db, _server: None,
    ) -> McpServer:
        """Add a server. Raises ``VaultError`` if its token cannot be stored safely.

        ``with_it`` stores in the same write what the owner said about the new entry elsewhere.
        """
        with self.vault.writing() as seal:
            cursor = self._db.execute(
                "INSERT INTO mcp_servers "
                "(id, name, url, token, permission, enabled, allow_public, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row_ids.next_number(self._db, "mcp_servers"),
                    name.strip(),
                    url.strip(),
                    seal(token),
                    permission,
                    int(enabled),
                    int(allow_public),
                    time.time(),
                ),
            )
            row = self._db.execute("SELECT * FROM mcp_servers WHERE id = ?", (cursor.lastrowid,)).fetchone()
            with_it(self._db, mcp_server(row, token, False))
        server = self.mcp_server(int(cursor.lastrowid or 0))
        if server is None:
            raise RuntimeError("The integration could not be read back.")
        return server

    def mcp_server(self, server_id: int) -> McpServer | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM mcp_servers WHERE id = ?", (server_id,)).fetchone()
        return self._mcp_server(row) if row else None

    def mcp_servers(self) -> list[McpServer]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM mcp_servers ORDER BY id").fetchall()
        return [self._mcp_server(row) for row in rows]

    def update_mcp_server(
        self,
        server_id: int,
        *,
        name: str | None = None,
        url: str | None = None,
        token: str | None = None,
        permission: IntegrationPermission | None = None,
        enabled: bool | None = None,
        allow_public: bool | None = None,
        same_server: bool = False,
        shown: str,
        had_token: bool = False,
        with_it: Callable[[sqlite3.Connection], None] = lambda _db: None,
    ) -> None:
        """Change the given fields. A ``token`` of ``None`` keeps the stored one.

        ``shown`` is the address the owner saw when they decided. The entry keeps its number when
        its address changes, so what was meant for one server must not reach the next one.

        With another address the routines that use the server wait for the owner and the rules for
        its devices relax nothing any more, in the same write. ``same_server`` says that only the
        path was corrected, see ``mcp.corrected``. With another name the rules relax nothing either.
        ``had_token`` says that whoever changes the address knows of the stored token and lets it go along.
        ``with_it`` changes in the same write what the owner said about the entry elsewhere.

        Raises ``AddressChanged`` if the entry has another address by now, got a token that nobody
        meant for the new one, or is gone, and
        ``VaultError`` if a new token cannot be stored safely. Nothing is changed then.
        """
        changes: dict[str, object] = {
            "name": name.strip() if name is not None else None,
            "url": url.strip() if url is not None else None,
            "token": token,
            "permission": permission,
            "enabled": int(enabled) if enabled is not None else None,
            "allow_public": int(allow_public) if allow_public is not None else None,
        }
        changes = {column: value for column, value in changes.items() if value is not None}
        assignments = ", ".join(f"{column} = ?" for column in changes)
        with self.vault.writing() as seal:
            row = self._db.execute(
                "SELECT name, url, token FROM mcp_servers WHERE id = ?", (server_id,)
            ).fetchone()
            if row is None or row["url"] != shown:
                raise AddressChanged("The integration has another address by now.")
            if changes.get("url", shown) != shown and token is None and row["token"] and not had_token:
                raise AddressChanged("The integration has got a token by now.")
            with_it(self._db)
            if not changes:
                return
            if token is not None:
                changes["token"] = seal(token)
            moved = url is not None and shown.rstrip("/") != url.strip().rstrip("/")
            if moved and not same_server:
                mcp_names.ask_owner_again(self._db, server_id, time.time())
                mcp_names.only_tighten(self._db, row["name"])
            elif changes.get("name", row["name"]) != row["name"]:
                mcp_names.only_tighten(self._db, row["name"])
            self._db.execute(
                f"UPDATE mcp_servers SET {assignments} WHERE id = ?",  # noqa: S608 (fixed column names)
                (*changes.values(), server_id),
            )

    def remove_mcp_server(self, server_id: int, *, shown: str | None = None) -> bool:
        """Remove an entry. With ``shown``, raises ``AddressChanged`` like :meth:`update_mcp_server`."""
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            row = self._db.execute("SELECT name, url FROM mcp_servers WHERE id = ?", (server_id,)).fetchone()
            if row is None:
                return False
            if shown is not None and row["url"] != shown:
                raise AddressChanged("The integration has another address by now.")
            mcp_names.only_tighten(self._db, row["name"])
            return self._db.execute("DELETE FROM mcp_servers WHERE id = ?", (server_id,)).rowcount > 0

    def claim_tool_names(self, server: McpServer, bindings: dict[str, str], offered: set[str]) -> set[str]:
        """Reserve each free name for this server until it is deleted, even between listings."""
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            row = self._db.execute("SELECT * FROM mcp_servers WHERE id = ?", (server.id,)).fetchone()
            if row is None or self._mcp_server(row) != server:
                raise LookupError("The integration changed during listing.")
            self._db.executemany(
                "INSERT INTO mcp_tool_names (name, server_id, binding) VALUES (?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET binding = excluded.binding "
                "WHERE server_id = excluded.server_id AND binding != excluded.binding",
                ((name, server.id, binding) for name, binding in bindings.items()),
            )
            owned = {
                row["name"]
                for row in self._db.execute(
                    "SELECT name FROM mcp_tool_names WHERE server_id = ?", (server.id,)
                )
            }
            mcp_names.record_listing(self._db, server.id, offered)
            return owned

    def servers_of(self, actions: list[dict[str, Any]]) -> set[int]:
        """The entries whose tools a routine's steps use."""
        with self._lock:
            return mcp_names.servers_of(self._db, actions)

    def tool_newer_than(self, name: str, created_at: float) -> bool:
        with self._lock:
            match = mcp_names.unique_bindings(self._db, {name}).get(name)
            return match is not None and match[1] > created_at

    def _mcp_server(self, row: sqlite3.Row) -> McpServer:
        return mcp_server(row, *self.vault.read(row["token"]))

    # Phones ---------------------------------------------------------------
    #
    # A phone pairs once with a short-lived code that the owner creates for a person in the
    # control centre, and then gets its own token bound to that person. Only hashes of codes
    # and tokens are stored, so a copy of the database does not let anyone act as a phone.
    #
    # Pairings that ended are deleted. How long an open one lasts is kept in memory as well, by the
    # time that really passes, because the computer's clock can be set. After a restart that measure
    # is gone, so a code from before is over (decision 163). The reasons are kept in memory too.

    def create_phone_pairing(
        self, person_id: int, code_hash: str, expires_at: float, now: float | None = None
    ) -> PhonePairing:
        """Open a pairing for a person. An earlier open pairing of the same person ends."""
        now = time.time() if now is None else now
        until = steady() + expires_at - now
        with self._lock, self._db:
            self._end_overdue_pairings(now)
            for row in self._db.execute(
                "DELETE FROM phone_pairings WHERE person_id = ? RETURNING *", (person_id,)
            ).fetchall():
                self._end_pairing(row, "replaced")
            # A page names a pairing only by its number, so a number is not given out again.
            number = _unused_number()
            self._db.execute(
                "INSERT INTO phone_pairings (id, person_id, code_hash, expires_at, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (number, person_id, code_hash, expires_at, now),
            )
            self._pairings_until[number] = until
            self._newest_pairings[person_id] = number
        return PhonePairing(number, person_id, expires_at - now)

    def phone_pairings(self, now: float | None = None) -> list[PhonePairing]:
        """The pairings that can still be used."""
        now = time.time() if now is None else now
        with self._lock, self._db:
            self._end_overdue_pairings(now)
            rows = self._db.execute("SELECT * FROM phone_pairings ORDER BY created_at, id").fetchall()
            return [
                PhonePairing(
                    row["id"],
                    row["person_id"],
                    min(self._pairings_until[row["id"]] - steady(), row["expires_at"] - now),
                )
                for row in rows
            ]

    def ended_phone_pairings(self) -> list[EndedPairing]:
        """The pairings whose end in the last minutes is news, and why. The latest one is the last.

        That is the newest pairing of each person. How an earlier one ended says nothing about where
        the person stands now, also if its phone is removed only later. A replaced one is named as
        well, for the page that still shows its code.
        """
        with self._lock:
            return [
                ended
                for ended in self._recently_ended()
                if ended.reason == "replaced" or ended.id == self._newest_pairings.get(ended.person_id)
            ]

    def open_code_hashes(self, now: float | None = None) -> set[str]:
        now = time.time() if now is None else now
        with self._lock, self._db:
            self._end_overdue_pairings(now)
            rows = self._db.execute("SELECT code_hash FROM phone_pairings").fetchall()
        return {str(row["code_hash"]) for row in rows}

    def cancel_phone_pairing(self, pairing_id: int) -> bool:
        with self._lock, self._db:
            self._end_overdue_pairings(time.time())
            ended = self._db.execute(
                "DELETE FROM phone_pairings WHERE id = ? RETURNING *", (pairing_id,)
            ).fetchall()
            for row in ended:
                self._end_pairing(row, "cancelled")
        return bool(ended)

    def redeem_phone_pairing(
        self, code_hash: str, name: str, token_hash: str, max_failed: int, now: float | None = None
    ) -> Phone | None:
        """Exchange a pairing code once for a phone with its own token.

        A wrong code counts against every open pairing, and pairings with too many wrong
        attempts end, so the six digits cannot be guessed. A code that ended in the last minutes
        is refused without counting: whoever tries it again after a lost answer guesses nothing.

        The phone has to use its token within ``CONFIRM_SECONDS`` (see ``touch_phone``). If the
        answer with the token got lost, nobody can, and the phone is removed again.
        """
        now = time.time() if now is None else now
        with self._lock, self._db:
            self._end_overdue_pairings(now)
            row = self._db.execute(
                "SELECT * FROM phone_pairings WHERE code_hash = ?", (code_hash,)
            ).fetchone()
            if row is None:
                if any(ended.code_hash == code_hash for ended in self._recently_ended()):
                    return None
                self._db.execute("UPDATE phone_pairings SET failed_attempts = failed_attempts + 1")
                for locked in self._db.execute(
                    "DELETE FROM phone_pairings WHERE failed_attempts >= ? RETURNING *",
                    (max_failed,),
                ).fetchall():
                    self._end_pairing(locked, "locked")
                return None
            self._db.execute("DELETE FROM phone_pairings WHERE id = ?", (row["id"],))
            cursor = self._db.execute(
                "INSERT INTO phones (id, person_id, name, token_hash, created_at, notified_until) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    row_ids.next_number(self._db, "phones"),
                    row["person_id"],
                    name.strip() or "Handy",
                    token_hash,
                    now,
                    now,
                ),
            )
            phone = self._db.execute("SELECT * FROM phones WHERE id = ?", (cursor.lastrowid,)).fetchone()
            self._end_pairing(row, "used")
            self._unconfirmed_phones[phone["id"]] = _Unconfirmed(steady() + CONFIRM_SECONDS, row["id"])
        return self._phone(phone)

    def _end_pairing(self, row: sqlite3.Row, reason: PairingEnd) -> None:
        """Remember why a pairing ended. The caller holds the lock and deletes the row."""
        self._pairings_until.pop(row["id"], None)
        self._remember_end(EndedPairing(row["id"], row["person_id"], reason, steady(), row["code_hash"]))

    def _remember_end(self, ended: EndedPairing) -> None:
        self._ended_pairings.pop(ended.id, None)
        self._ended_pairings[ended.id] = ended
        while len(self._ended_pairings) > _ENDED_PAIRINGS_KEPT:
            del self._ended_pairings[next(iter(self._ended_pairings))]

    def _recently_ended(self) -> list[EndedPairing]:
        since = steady() - ENDED_KNOWN_SECONDS
        return [ended for ended in self._ended_pairings.values() if ended.at > since]

    def _end_overdue_pairings(self, now: float) -> None:
        """End for good every pairing whose time is up. The caller holds the lock in a transaction.

        Time is up when either the clock or the time that really passed says so. The clock also
        covers a computer that slept, during which the other measure can stand still.
        """
        rows = self._db.execute("SELECT * FROM phone_pairings").fetchall()
        for row in rows:
            until = self._pairings_until.get(row["id"])
            if until is not None and until > steady() and row["expires_at"] > now:
                continue
            self._db.execute("DELETE FROM phone_pairings WHERE id = ?", (row["id"],))
            from_before = until is None and row["expires_at"] > now
            self._end_pairing(row, "restarted" if from_before else "expired")

    def _end_unconfirmed_phones(self) -> None:
        """Remove phones that never used their token in time. The caller holds the lock.

        After a restart these are all that did not use it before. Which pairing they came from is
        forgotten then, so their end gets a number of its own, unless the person has a newer pairing
        or phone. Then it is no news.
        """
        rows = self._db.execute(
            "SELECT id, person_id, EXISTS (SELECT 1 FROM phones AS later "
            "WHERE later.person_id = phones.person_id AND later.id > phones.id) AS outdated "
            "FROM phones WHERE last_seen_at IS NULL"
        ).fetchall()
        for row in rows:
            waiting = self._unconfirmed_phones.get(row["id"])
            if waiting is not None and waiting.until > steady():
                continue
            self._db.execute("DELETE FROM phones WHERE id = ?", (row["id"],))
            self._unconfirmed_phones.pop(row["id"], None)
            if waiting is not None:
                pairing_id = waiting.pairing_id
            elif row["outdated"] or row["person_id"] in self._newest_pairings:
                continue
            else:
                pairing_id = self._newest_pairings[row["person_id"]] = _unused_number()
            used = self._ended_pairings.get(pairing_id)
            self._remember_end(
                EndedPairing(
                    pairing_id, row["person_id"], "unfinished", steady(), used.code_hash if used else ""
                )
            )

    def phone_by_token_hash(self, token_hash: str) -> Phone | None:
        """The phone with this token. One that did not use it in time is removed, not found."""
        if not token_hash:
            return None
        find = "SELECT * FROM phones WHERE token_hash = ?"
        with self._lock, self._db:
            row = self._db.execute(find, (token_hash,)).fetchone()
            if row is not None and row["last_seen_at"] is None:
                self._end_unconfirmed_phones()
                row = self._db.execute(find, (token_hash,)).fetchone()
        return self._phone(row) if row else None

    def check_pairing_locked(self, person_id: int, origin: str, token_hash: str) -> None:
        """Call it with the lock held, in the same transaction as what a phone's request writes.

        ``origin`` names the phone as ``phone:<id>``. Raises ``LookupError`` once its pairing ended.
        """
        row = self._db.execute(
            "SELECT id FROM phones WHERE person_id = ? AND token_hash = ?", (person_id, token_hash)
        ).fetchone()
        if row is None or origin != f"phone:{row['id']}":
            raise LookupError("The pairing this was asked through has ended.")

    def check_asker_locked(self, person: Person, origin: str, pairing: str) -> None:
        """Whether the pairing or the voice a request came from still stands, else ``LookupError``.

        Call it with the lock held. ``person`` is as the request saw them.
        """
        if origin.startswith("phone:"):
            # A chat belongs to its pairing. Deleting the person's voice does not end it.
            self.check_pairing_locked(person.id, origin, pairing)
        else:
            self.check_voice_epoch_locked(person.id, person.voice_epoch)

    def phones(self) -> list[Phone]:
        """All paired phones, also those that still have time to use their token for the first time.

        Removes the ones whose time is up. ``last_seen_at`` is missing until a phone is confirmed.
        """
        with self._lock, self._db:
            self._end_unconfirmed_phones()
            rows = self._db.execute("SELECT * FROM phones ORDER BY id").fetchall()
        return [self._phone(row) for row in rows]

    def touch_phone(self, phone_id: int, now: float | None = None) -> bool:
        """Note that a phone used its token, which also completes its pairing.

        Returns False if the phone is not paired any more.
        """
        with self._lock, self._db:
            found = self._db.execute(
                "UPDATE phones SET last_seen_at = ? WHERE id = ?",
                (time.time() if now is None else now, phone_id),
            ).rowcount
            if self._unconfirmed_phones.pop(phone_id, None) is not None:
                self._phones_change()
        return found > 0

    def remove_phone(self, phone_id: int) -> bool:
        with self._lock, self._db:
            self._unconfirmed_phones.pop(phone_id, None)
            removed = self._db.execute("DELETE FROM phones WHERE id = ?", (phone_id,)).rowcount > 0
            self._phones_change()
        return removed

    def when_phones_change(self, changed: Callable[[], None]) -> None:
        """Have ``changed`` called whenever a phone completed its pairing or was removed, however.

        It is called with the lock held and before the change is stored, from any thread. So it
        only wakes someone up, who then looks for themselves.
        """
        self._phones_changed.append(changed)

    def _phones_change(self) -> None:
        for changed in self._phones_changed:
            changed()

    def memory_by_id(self, memory_id: int) -> Memory | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
            return self._memory(row) if row else None

    def reminder_by_id(self, reminder_id: int) -> Reminder | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
        return self._reminder(row) if row else None

    @staticmethod
    def _phone(row: sqlite3.Row) -> Phone:
        return Phone(
            row["id"],
            row["person_id"],
            row["name"],
            row["created_at"],
            row["last_seen_at"],
            row["notified_until"],
        )


# Who may use an integration's tools: everyone (also guests), household members, or the owner.
IntegrationPermission = Literal["everyone", "household", "owner"]

INTEGRATIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS mcp_servers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    url TEXT NOT NULL,
    token TEXT NOT NULL DEFAULT '',
    permission TEXT NOT NULL DEFAULT 'household' CHECK (permission IN ('everyone', 'household', 'owner')),
    enabled INTEGER NOT NULL DEFAULT 1,
    allow_public INTEGER NOT NULL DEFAULT 0,
    listed_tools TEXT,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS mcp_tool_names (
    name TEXT PRIMARY KEY,
    server_id INTEGER NOT NULL REFERENCES mcp_servers(id) ON DELETE CASCADE,
    binding TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class McpServer:
    """An MCP server the owner added in the control centre, for example Home Assistant.

    The access token is only read by the core to connect. The control centre API never returns it.
    It is stored encrypted. ``locked`` means a token is stored but cannot be read, for example
    because the instance's key is missing; ``token`` is empty then.
    """

    id: int
    name: str
    url: str
    token: str = field(repr=False)
    permission: IntegrationPermission
    enabled: bool
    allow_public: bool
    created_at: float
    locked: bool = False


def mcp_server(row: sqlite3.Row, token: str, locked: bool) -> McpServer:
    """A stored server with its token as read by the vault."""
    return McpServer(
        id=row["id"],
        name=row["name"],
        url=row["url"],
        token=token,
        permission=row["permission"],
        enabled=bool(row["enabled"]),
        allow_public=bool(row["allow_public"]),
        created_at=row["created_at"],
        locked=locked,
    )


# Why a pairing is over. "restarted": the core was restarted. "unfinished": a phone used the code but
# never used the token it was given, for example because the answer got lost on its way.
PairingEnd = Literal["used", "expired", "replaced", "locked", "cancelled", "restarted", "unfinished"]
# How long a phone has to use its token for the first time. The app does so at once, and offers to
# try again if there is no answer.
CONFIRM_SECONDS = 2 * 60
# How long the control centre hears why a pairing ended, and a code that is over does not count as a guess.
ENDED_KNOWN_SECONDS = 10 * 60
_ENDED_PAIRINGS_KEPT = 50


def steady() -> float:
    """Seconds that really passed, whatever the computer's clock is set to."""
    return time.monotonic()


PHONE_SCHEMA = """
CREATE TABLE IF NOT EXISTS phone_pairings (
    id INTEGER PRIMARY KEY,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL,
    expires_at REAL NOT NULL,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS phones (
    id INTEGER PRIMARY KEY,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    last_seen_at REAL,
    -- Until which due time this phone acknowledged reminders before the outbox existed. Read
    -- once, to carry what was still unacknowledged over (pebbo.delivery.book).
    notified_until REAL NOT NULL
);
"""


@dataclass(frozen=True)
class PhonePairing:
    """An open invitation for a person's phone. The code itself is shown only once."""

    id: int
    person_id: int
    seconds_left: float


@dataclass(frozen=True)
class EndedPairing:
    """An invitation that is over. Only the control centre may learn why."""

    id: int
    person_id: int
    reason: PairingEnd
    # When it ended, by ``steady``.
    at: float
    code_hash: str = field(repr=False)


@dataclass(frozen=True)
class _Unconfirmed:
    """A phone that did not use its token yet: until when it may, and the pairing it came from."""

    until: float
    pairing_id: int


@dataclass(frozen=True)
class Phone:
    """A paired phone. It acts for exactly one person."""

    id: int
    person_id: int
    name: str
    created_at: float
    last_seen_at: float | None
    notified_until: float
