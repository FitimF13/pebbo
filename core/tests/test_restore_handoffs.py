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

from pebbo import restored as hold
from pebbo.instances.peers import PeerError, Peers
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
"""


def offline(store: Store) -> Peers:
    return Peers(store, "Work", LOCAL, transport=lambda *_: pytest.fail("Unexpected transport"))


@pytest.mark.parametrize("version", ["none", "legacy", "current"])
def test_private_handoffs_through_two_restores(
    tmp_path: Path, cli: Cli, database: Path, data_dir: Path, version: str
) -> None:
    pending = []
    with closing(Store(database)) as store:
        store.add_person("Example One", "owner")
        if version == "legacy":
            store.extension(LEGACY)
            pending = [2]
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
            assert code == 0 and f"and {count} handoff(s)" in message(report, "decisions")
            assert target.exists() is not bool(extras)
        restored = target / "pebbo.sqlite3"
        assert TEXT.encode() not in restored.read_bytes()
        with closing(sqlite3.connect(restored)) as db:
            for table in ("peers", "peer_invites", "handoff_people"):
                assert not db.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            assert not db.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger', 'view')").fetchall()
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
            if version == "legacy":
                assert [(h.status, h.content) for h in peers.handoffs()] == [("failed", ""), ("sent", "Past")]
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
