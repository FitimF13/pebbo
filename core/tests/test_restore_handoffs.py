"""Exercise private handoff history through both stages of backup restore."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from test_restore import (
    Cli,
    clean_process,
    cli,
    data_dir,
    database,
    inside,
    message,
    password_file,
    release,
)

from pebbo import archive, voice_consent
from pebbo import restored as hold
from pebbo.instances.peers import PeerError, Peers
from pebbo.setup import restore
from pebbo.store import Store

__all__ = ["clean_process", "cli", "data_dir", "database", "password_file"]

LOCAL = "http://192.168.51.11:8100"
OTHER = "http://192.168.51.10:8100"
TEXT = "Private synthetic draft"
RECEIPT = "a" * 32
LEGACY = """
CREATE TABLE peers (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, address TEXT NOT NULL, outgoing_token TEXT NOT NULL,
    incoming_token_hash TEXT NOT NULL UNIQUE, created_at REAL NOT NULL
);
CREATE TABLE peer_invites (code TEXT PRIMARY KEY, expires_at REAL NOT NULL);
CREATE TABLE handoffs (
    id INTEGER PRIMARY KEY, peer_id INTEGER REFERENCES peers(id) ON DELETE SET NULL,
    peer_name TEXT NOT NULL, direction TEXT NOT NULL, person_name TEXT NOT NULL,
    content TEXT NOT NULL, status TEXT NOT NULL, created_at REAL NOT NULL, decided_at REAL
);
INSERT INTO peers VALUES (1, 'Home', 'http://192.168.51.10:8100', 'synthetic', 'fixture', 1);
INSERT INTO handoffs VALUES (1, 1, 'Home', 'out', 'Example One', 'Past', 'sent', 1, 2);
INSERT INTO handoffs VALUES
    (2, 1, 'Home', 'out', 'Example One', 'Private synthetic draft', 'pending', 3, NULL);
-- Left open by the earlier core when its pairing was removed.
INSERT INTO handoffs VALUES
    (3, NULL, 'Home', 'out', 'Example One', 'Private synthetic draft', 'pending', 4, NULL);
"""
# What only a restore connection has: nothing that an archive brings along runs.
RULES = ("handoff_person_changed", "handoff_peer_changed", "handoff_changed", "handoff_closed")


def told(count: int) -> str:
    """The report cannot know what happened after the backup, so it must not say that nothing arrived."""
    if not count:
        return "No handoff was waiting for a yes."
    return (
        f"Closed as not confirmed: {count} handoff(s) that waited for a yes. They may have been delivered "
        "after this backup was made, so check at the other end before preparing one again."
    )


def offline(store: Store) -> Peers:
    return Peers(store, "Work", LOCAL, transport=lambda *_: pytest.fail("Unexpected transport"))


@pytest.mark.parametrize("version", ["none", "legacy", "upgraded", "current"])
def test_private_handoffs_through_two_restores(
    tmp_path: Path, cli: Cli, database: Path, data_dir: Path, version: str
) -> None:
    pending = []
    with closing(Store(database)) as store:
        store.add_person("Example One", "owner")
        if version in ("legacy", "upgraded"):
            store.extension(LEGACY)
            pending = [2, 3]
        if version == "upgraded":
            # The current core closed both drafts when it first started and kept them readable.
            assert [h.content for h in offline(store).handoffs()] == [TEXT, TEXT, "Past"]
            pending = []
        elif version == "current":
            peers = offline(store)
            token = peers.accept(peers.invite(), "Home", OTHER, "synthetic-pairing-credential")
            peers.invite()
            assert peers.receive(token, RECEIPT, "Work", "Example One", "Received fixture")
            pending = [peers.prepare("Example One", TEXT).id for _ in range(2)]
    source = data_dir
    for number in (1, 2):
        doc = tmp_path / f"copy-{number}.backup"
        target = tmp_path / f"restored-{number}"
        assert cli("create", doc, "--data-dir", source)[0] == 0
        count = len(pending) if number == 1 else 0
        for extras in [("--dry-run",), ()]:
            code, report = cli("restore", doc, "--into", target, *extras)
            assert code == 0 and "handoff" not in message(report, "decisions")
            assert message(report, "handoffs") == told(count)
            assert target.exists() is not bool(extras)
        restored = target / "pebbo.sqlite3"
        assert (TEXT.encode() in restored.read_bytes()) is (version == "upgraded")
        with closing(sqlite3.connect(restored)) as db:
            for table in ("peers", "peer_invites", "handoff_people"):
                assert not db.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            # The backup held none, or the restore would have refused it. These are the core's own again.
            added = db.execute("SELECT name FROM sqlite_master WHERE type IN ('trigger', 'view')")
            assert {row[0] for row in added} == set(voice_consent.TRIGGERS)
        # The hold comes before any change the peer service makes when a core starts.
        held = inside(target)
        with pytest.raises(hold.NotReleased):
            Store(restored)
        assert inside(target) == held
        assert release(cli, target)[0] == 0
        history = []
        for _start in range(2):  # A restart reopens nothing and sends nothing.
            with closing(Store(restored)) as store:
                peers = offline(store)
                assert peers.peers() == []
                history.append([(h.id, h.status, h.content, h.person_name) for h in peers.handoffs()])
                with pytest.raises(PeerError):
                    peers.prepare("Example One", TEXT)
        assert history[0] == history[1] and not [h for h in history[0] if h[1] == "pending"]
        with closing(Store(restored)) as store:
            peers = offline(store)
            for handoff in pending:
                with pytest.raises(PeerError):
                    peers.decide(handoff, True)
            for handoff in (2, 3) if version == "upgraded" else ():
                with pytest.raises(PeerError):
                    peers.decide(handoff, True)
            closed = ("failed", TEXT, "Example One") if version == "upgraded" else ("failed", "", "")
            if version in ("legacy", "upgraded"):
                found = [(h.status, h.content, h.person_name) for h in peers.handoffs()]
                assert found == [closed, closed, ("sent", "Past", "Example One")]
            if version == "current":
                assert len(store.reminders(pending_only=False)) == 1
                assert peers.peer_by_token(token) is None
                assert sorted(h.status for h in peers.handoffs()) == ["failed", "failed", "received"]
                if number == 2:
                    fresh = peers.accept(peers.invite(), "Home", OTHER, "another-synthetic-credential")
                    with pytest.raises(PeerError):
                        peers.receive(fresh, RECEIPT, "Work", "Example One", "Received fixture")
                    assert len(store.reminders(pending_only=False)) == 1
        source = target


def taken_out() -> sqlite3.Connection:
    """A database as the restore holds it in memory, without the rules of a running core."""
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    restore._bring_up_to_date(db)
    for rule in RULES:
        db.execute(f"DROP TRIGGER temp.{rule}")
    db.executescript("""
        INSERT INTO people (id, name, role, created_at) VALUES (1, 'Example One', 'owner', 1);
        INSERT INTO peers VALUES (1, 'Home', 'http://192.168.51.10:8100', 'synthetic', 'fixture', 1);
        INSERT INTO peer_invites VALUES ('000000', 9e12);
        -- Links that no pairing stands for any more must go as well.
        INSERT INTO handoff_people VALUES (1, 1), (7, 1);
        INSERT INTO handoffs VALUES
            (1, 1, 'Home', 'out', 'Example One', 'Past', 'sent', 1, 2),
            (2, 1, 'Home', 'out', 'Example One', 'Private synthetic draft', 'pending', 3, NULL),
            (3, NULL, 'Home', 'out', 'Example One', 'Private synthetic draft', 'pending', 4, NULL),
            (4, 1, 'Home', 'out', 'Example One', 'Private synthetic draft', 'pending', 5, NULL),
            (5, 1, 'Home', 'in', '', '', 'received', 6, 6),
            (6, 1, 'Home', 'out', 'Example One', 'Declined', 'rejected', 7, 8);
        INSERT INTO handoff_ids VALUES (4, 'b', NULL), (5, 'a', 'synthetic-digest');
    """)
    db.execute("PRAGMA foreign_keys = ON")
    return db


def test_the_restore_itself_empties_open_drafts_and_ends_every_link() -> None:
    with closing(taken_out()) as db:
        with db:
            report = {item.id: item.message for item in restore._take_out(db, 1.0, 9.0)}
        assert report["handoffs"] == told(3) and "1 other instance(s)" in report["pairings"]
        for table in ("peers", "peer_invites", "handoff_people"):
            assert not db.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608
        rows = db.execute("SELECT id, status, content, person_name, decided_at FROM handoffs ORDER BY id")
        assert [tuple(row) for row in rows] == [
            (1, "sent", "Past", "Example One", 2.0),
            (2, "failed", "", "", 9.0),
            (3, "failed", "", "", 9.0),
            (4, "failed", "", "", 9.0),
            (5, "received", "", "", 6.0),
            (6, "rejected", "Declined", "Example One", 8.0),
        ]
        kept = db.execute("SELECT handoff_id, delivery, receipt_digest FROM handoff_ids ORDER BY handoff_id")
        assert [tuple(row) for row in kept] == [(4, "b", None), (5, "a", "synthetic-digest")]


@pytest.mark.parametrize(
    "left",
    [
        "AFTER UPDATE OF status ON main.handoffs BEGIN "
        "UPDATE handoffs SET content = 'left' WHERE id = NEW.id; END",
        "AFTER UPDATE OF status ON main.handoffs BEGIN "
        "UPDATE handoffs SET person_name = 'left' WHERE id = NEW.id; END",
        "AFTER UPDATE OF status ON main.handoffs WHEN NEW.id = 4 BEGIN "
        "UPDATE handoffs SET status = 'pending' WHERE id = NEW.id; END",
        "AFTER DELETE ON main.handoff_people BEGIN INSERT OR IGNORE INTO handoff_people VALUES (7, 1); END",
    ],
)
def test_a_restore_stops_if_an_open_draft_or_a_link_would_be_left(left: str) -> None:
    with closing(taken_out()) as db:
        db.execute("PRAGMA foreign_keys = OFF")  # So that the last case can leave a link behind.
        db.execute(f"CREATE TEMP TRIGGER left {left}")
        with pytest.raises(archive.ArchiveError), db:
            restore._take_out(db, 1.0, 9.0)
