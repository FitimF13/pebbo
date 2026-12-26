"""Two real cores with separate files. Only the wire between them is a stand-in."""

import asyncio
import sqlite3
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path
from typing import Any

import pytest
from clients import local_client
from fastapi.testclient import TestClient
from httpx2 import Response
from loguru import logger
from number_reuse import give_numbers_again

from pebbo import voice_consent
from pebbo.app import create_app
from pebbo.instances.api import register_handoff_tool
from pebbo.instances.peers import SCHEMA, PeerError, Peers
from pebbo.setup import backup
from pebbo.store import Store
from pebbo.tools.registry import ToolContext, ToolRegistry

CONTROL = "/api/control/instances"
HOME = "http://192.168.51.10:8100"
WORK = "http://192.168.51.11:8100"
PRIVATE = "Private fixture for Example One"


class Offices:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.stack = ExitStack()
        self.deliveries: list[tuple[str, dict[str, Any], str]] = []
        self.during: Callable[[], None] | None = None
        self.lose_reply = False
        self.reply: dict[str, Any] | None = None
        self.restart()

    def restart(self) -> None:
        self.stack.close()
        self.home, self.desk, self.receiver = self.open("Home", HOME, "192.168.51.11")
        self.work, self.office, self.remote = self.open("Work", WORK, "192.168.51.10")

    def open(self, name: str, address: str, source: str) -> tuple[Store, TestClient, TestClient]:
        store = self.stack.enter_context(closing(Store(self.root / name / "pebbo.sqlite3")))
        peers = Peers(store, name, address, transport=self.send)
        app = create_app(store=store, peers=peers)
        if address == WORK:
            self.tools = ToolRegistry()
            register_handoff_tool(self.tools, peers)
        local = self.stack.enter_context(closing(local_client(app)))
        remote = self.stack.enter_context(closing(TestClient(app, base_url=address, client=(source, 53101))))
        return store, local, remote

    def pair(self) -> None:
        code = self.desk.post(f"{CONTROL}/invite").json()["code"]
        assert self.office.post(f"{CONTROL}/connect", json={"address": HOME, "code": code}).is_success

    def send(self, url: str, body: dict[str, Any], token: str) -> dict[str, Any]:
        assert url.startswith(f"{HOME}/api/peer/")
        if token:
            self.deliveries.append((url, body, token))
            if self.during:
                callback, self.during = self.during, None
                callback()
        try:
            response = self.post(url, body, token)
        except sqlite3.IntegrityError as error:
            # TestClient propagates a server exception where a real caller sees a failed request.
            raise OSError("receiver failed") from error
        if token and self.lose_reply:
            raise OSError(PRIVATE)
        if token and self.reply is not None:
            return self.reply
        reply: dict[str, Any] = response.json()
        return reply

    def post(self, url: str, body: dict[str, Any], token: str) -> Response:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return self.receiver.post(url.removeprefix(HOME), json=body, headers=headers)

    def prepare(self, destination: str = "Home") -> str:
        context = ToolContext(self.work, self.work.people()[0])
        return asyncio.run(
            self.tools.call("prepare_handoff", {"to": destination, "content": PRIVATE}, context)
        ).outcome

    def draft(self) -> int:
        assert self.prepare() == "prepared"
        return int(self.office.get(CONTROL).json()["handoffs"][0]["id"])

    def decide(self, number: int, approve: bool = True) -> Response:
        return self.office.post(f"{CONTROL}/handoffs/{number}", json={"approve": approve})


@pytest.fixture
def offices(tmp_path: Path, only_stand_in_models: None) -> Iterator[Offices]:
    pair = Offices(tmp_path)
    with pair.stack:
        pair.home.add_person("Example One", "owner")
        pair.work.add_person("Example One", "owner")
        pair.pair()
        yield pair


def test_unknown_or_ambiguous_destinations_do_not_create_drafts(offices: Offices) -> None:
    assert offices.prepare("Elsewhere") != "prepared"
    offices.pair()
    assert offices.prepare("home") != "prepared"
    assert offices.prepare("") != "prepared"
    assert not offices.office.get(CONTROL).json()["handoffs"]
    assert not offices.deliveries


def test_only_the_recognised_person_can_prepare_their_own_private_reminder(
    tmp_path: Path, only_stand_in_models: None
) -> None:
    offices = Offices(tmp_path)
    with offices.stack:
        home_owner = offices.home.add_person("Home Owner", "owner")
        recipient = offices.home.add_person("Example One", "adult")
        offices.work.add_person("Office Owner", "owner")
        author = offices.work.add_person("Example One", "colleague")
        offices.pair()
        arguments = {"to": " home ", "content": PRIVATE, "person": "Home Owner"}
        for context in (
            ToolContext(offices.work, None),
            ToolContext(offices.work, author, allowed=lambda: False),
        ):
            assert not asyncio.run(offices.tools.call("prepare_handoff", arguments, context)).ok
        assert not offices.office.get(CONTROL).json()["handoffs"]
        context = ToolContext(offices.work, author)
        assert asyncio.run(offices.tools.call("prepare_handoff", arguments, context)).ok
        [draft] = offices.office.get(CONTROL).json()["handoffs"]
        assert (draft["person"], draft["peer"], draft["content"]) == ("Example One", "Home", PRIVATE)
        assert offices.decide(draft["id"]).json()["status"] == "sent"
        assert not offices.home.reminders(home_owner.id)
        assert [r.text for r in offices.home.reminders(recipient.id)] == [f"Übergabe von Work: {PRIVATE}"]


def test_an_ambiguous_new_pairing_cannot_take_over_an_existing_draft(offices: Offices) -> None:
    number = offices.draft()
    offices.pair()
    assert offices.decide(number).json()["status"] == "failed"
    assert not offices.deliveries


@pytest.mark.parametrize("approve", [True, False])
def test_the_decision_is_spent_before_the_request_leaves(offices: Offices, approve: bool) -> None:
    number = offices.draft()
    answers: list[Response] = []
    offices.during = lambda: answers.append(offices.decide(number, approve))
    assert offices.decide(number).json()["status"] == "sent"
    assert len(offices.deliveries) == len(offices.home.reminders()) == 1
    assert not answers[0].is_success


@pytest.mark.parametrize("name", ["Example On", "Someone Else", "EXAMPLE ONE"])
def test_no_similar_absent_or_ambiguous_recipient(
    tmp_path: Path, only_stand_in_models: None, name: str
) -> None:
    offices = Offices(tmp_path)
    with offices.stack:
        offices.work.add_person("Example One", "owner")
        offices.home.add_person(name, "owner")
        if name == "EXAMPLE ONE":
            offices.home.add_person("Example One", "adult")
        offices.pair()
        outcome = offices.decide(offices.draft())
        assert not offices.home.all_memories()
        assert not offices.home.reminders()
        assert outcome.json()["status"] == "failed"
        [audit] = offices.desk.get(CONTROL).json()["handoffs"]
        assert audit["status"] == "failed" and PRIVATE not in str(audit)


def test_a_failed_reminder_write_leaves_no_receipt(offices: Offices) -> None:
    with closing(sqlite3.connect(offices.root / "Home" / "pebbo.sqlite3")) as db, db:
        db.execute("""
            CREATE TRIGGER refuse_reminder BEFORE INSERT ON reminders
            BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END
        """)
    number = offices.draft()
    assert offices.decide(number).json()["status"] == "failed"
    offices.restart()
    assert not offices.home.reminders() and not offices.desk.get(CONTROL).json()["handoffs"]
    assert not offices.decide(number).is_success


def test_lost_receipt_and_replay_after_restart(offices: Offices) -> None:
    number = offices.draft()
    offices.lose_reply = True
    messages: list[str] = []
    sink = logger.add(messages.append)
    try:
        assert offices.decide(number).json()["status"] == "failed"
    finally:
        logger.remove(sink)
    assert PRIVATE not in "".join(messages)
    offices.restart()
    assert not offices.decide(number).is_success
    [(url, body, token)] = offices.deliveries
    result = offices.post(url, body, token)
    assert len(offices.home.reminders()) == 1
    assert result.json() == {"status": "received", "delivery": body["delivery"]}
    assert PRIVATE not in offices.desk.get(CONTROL).text
    assert PRIVATE not in offices.office.get(CONTROL).text
    for change in ({"content": "other"}, {"person": "other"}):
        assert not offices.post(url, body | change, token).is_success
    assert len(offices.desk.get(CONTROL).json()["handoffs"]) == 1
    assert len(offices.home.reminders()) == 1 and not offices.work.reminders()
    assert offices.office.get(CONTROL).json()["handoffs"][0]["status"] == "failed"


@pytest.mark.parametrize("side", ["work", "home"])
def test_a_replacement_with_the_same_number_and_name_does_not_inherit_a_handoff(
    offices: Offices, side: str
) -> None:
    number = offices.draft()
    store = offices.work if side == "work" else offices.home
    [original] = store.people()
    store.remove_person(original.id)
    give_numbers_again(store)
    assert store.add_person(original.name, original.role).id == original.id
    response = offices.decide(number)
    assert not response.is_success or response.json()["status"] == "failed"
    assert not offices.home.reminders() and not offices.home.all_memories()
    if side == "work":
        assert not offices.deliveries


def test_a_bare_or_unrelated_receipt_does_not_confirm_success(offices: Offices) -> None:
    for reply in ({"status": "received"}, {"status": "received", "delivery": "0" * 32}):
        offices.reply = reply
        assert offices.decide(offices.draft()).json()["status"] == "failed"


def test_unpairing_closes_the_draft_even_if_the_same_peer_returns(offices: Offices) -> None:
    number = offices.draft()
    [peer] = offices.office.get(CONTROL).json()["peers"]
    assert offices.office.delete(f"{CONTROL}/{peer['id']}").status_code == 204
    offices.pair()
    assert not offices.decide(number).is_success
    [closed] = offices.office.get(CONTROL).json()["handoffs"]
    assert (closed["status"], closed["person"], closed["content"]) == ("failed", "", "")
    assert not offices.deliveries


def test_only_local_decisions_about_the_stored_message_are_accepted(offices: Offices) -> None:
    number = offices.draft()
    path = f"{CONTROL}/handoffs/{number}"
    assert offices.remote.get(CONTROL).status_code == 403
    assert offices.remote.post(path, json={"approve": True}).status_code == 403
    for override in ({"to": "Other"}, {"person": "Other"}, {"content": "Other"}, {"approve": "yes"}):
        assert offices.office.post(path, json={"approve": True, **override}).status_code == 422
    assert offices.decide(number, False).json()["status"] == "rejected"
    offices.restart()
    assert not offices.decide(number).is_success
    assert not offices.deliveries and not offices.home.reminders()


def test_old_paths_and_missing_delivery_ids_cannot_deliver(offices: Offices) -> None:
    number = offices.draft()
    offices.restart()
    assert offices.decide(number).json()["status"] == "sent"
    [(url, body, token)] = offices.deliveries
    assert url == f"{HOME}/api/peer/v2/handoff"
    legacy = {"content": "old", "person": body["person"]}
    assert offices.post(f"{HOME}/api/peer/handoff", legacy, token).status_code == 404
    assert offices.post(url, legacy, token).status_code == 422
    assert offices.post(url, body, "").status_code == 401
    offices.restart()
    assert not offices.decide(number).is_success
    assert len(offices.deliveries) == len(offices.home.reminders()) == 1
    [reminder] = offices.home.reminders(offices.home.people()[0].id)
    assert reminder.text == f"Übergabe von Work: {PRIVATE}"


def test_revocation_during_transport_precedes_acceptance(offices: Offices) -> None:
    [peer] = offices.desk.get(CONTROL).json()["peers"]

    def disconnect() -> None:
        assert offices.desk.delete(f"{CONTROL}/{peer['id']}").status_code == 204

    offices.during = disconnect
    assert offices.decide(offices.draft()).json()["status"] == "failed"
    assert not offices.home.reminders() and not offices.desk.get(CONTROL).json()["handoffs"]


def test_renaming_and_renaming_back_does_not_restore_the_binding(offices: Offices) -> None:
    number = offices.draft()
    [original] = offices.work.people()
    path = f"/api/control/people/{original.id}"
    for name in ("Another", original.name):
        assert offices.office.patch(path, json={"name": name}).is_success
    assert offices.decide(number).json()["status"] == "failed"
    assert offices.prepare() != "prepared" and not offices.deliveries


def test_a_rename_on_another_store_connection_also_ends_the_binding(offices: Offices) -> None:
    number = offices.draft()
    with closing(Store(offices.root / "Work" / "pebbo.sqlite3")) as separate:
        [original] = separate.people()
        separate.update_person(original.id, name="Other")
        separate.update_person(original.id, name=original.name)
    assert offices.decide(number).json()["status"] == "failed"
    assert not offices.deliveries


def test_a_failed_receipt_cannot_later_deliver_to_a_different_person(offices: Offices) -> None:
    number = offices.draft()
    duplicate = offices.home.add_person("EXAMPLE ONE", "adult")
    assert offices.decide(number).json()["status"] == "failed"
    offices.home.remove_person(duplicate.id)
    offices.restart()
    [request] = offices.deliveries
    assert offices.post(*request).json().get("status") != "received"
    assert not offices.home.reminders() and not offices.home.all_memories()


def test_migration_preserves_the_history_and_the_pair_but_does_not_authorise_them(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite3"
    with closing(Store(path)) as store:
        person = store.add_person("Example One", "owner")
        store.add_memory(person.id, "fact", "Local fixture")
        store.add_reminder(person.id, "Earlier reminder", 123)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE peers (
                id INTEGER PRIMARY KEY, name TEXT, address TEXT, outgoing_token TEXT,
                incoming_token_hash TEXT UNIQUE, created_at REAL
            );
            INSERT INTO peers VALUES (1, 'Home', 'http://192.168.51.10:8100', 'synthetic', 'fixture', 1);
            CREATE TABLE handoffs (
                id INTEGER PRIMARY KEY, peer_id INTEGER REFERENCES peers(id) ON DELETE SET NULL,
                peer_name TEXT, direction TEXT, person_name TEXT, content TEXT,
                status TEXT, created_at REAL, decided_at REAL
            );
            INSERT INTO handoffs VALUES (1, 1, 'Home', 'out', 'Example One', 'Past', 'sent', 1, 2);
            INSERT INTO handoffs VALUES (2, 1, 'Home', 'out', 'Example One', 'Draft', 'pending', 3, NULL);
        """)

    for _ in range(2):
        with closing(Store(path)) as store:
            peers = Peers(store, "Work", WORK, transport=lambda *_: pytest.fail("legacy send"))
            assert [p.name for p in peers.peers()] == ["Home"]
            assert [(h.content, h.status) for h in peers.handoffs()] == [
                ("Draft", "failed"),
                ("Past", "sent"),
            ]
            with pytest.raises(PeerError):
                peers.decide(2, True)
            with pytest.raises(PeerError):
                peers.prepare("Example One", PRIVATE, "Home")
            assert [m.text for m in store.memories(person.id)] == ["Local fixture"]
            assert [r.text for r in store.reminders(person.id)] == ["Earlier reminder"]


def test_the_schema_alone_can_retire_pairings_and_count_drafts_without_archiving_triggers(
    tmp_path: Path,
) -> None:
    path = tmp_path / "current.sqlite3"
    with closing(Store(path)) as store:
        person = store.add_person("Example One", "owner")
        peers = Peers(store, "Work", WORK, transport=lambda *_: pytest.fail("unexpected send"))
        token = peers.accept(peers.invite(), "Home", HOME, "synthetic-credential")
        assert peers.receive(token, "a" * 32, "Work", person.name, "Earlier reminder")
        peers.invite()
        pending = [peers.prepare(person.name, PRIVATE, "Home").id for _ in range(2)]

    # A backup contains only the main schema. Recovery installs the rules from the running core.
    with closing(sqlite3.connect(path)) as db:
        image = backup._image(db)
    path.write_bytes(image)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger', 'view')").fetchall()
        db.executescript(SCHEMA)
        db.execute("DELETE FROM peers")
        db.execute("DELETE FROM peer_invites")
        assert db.execute("UPDATE handoffs SET status = 'failed' WHERE status = 'pending'").rowcount == 2
        assert not db.execute("SELECT 1 FROM handoff_people").fetchall()
        assert not db.execute("SELECT 1 FROM handoffs WHERE content <> '' OR person_name <> ''").fetchall()
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    with closing(Store(path)) as store:
        peers = Peers(store, "Work", WORK, transport=lambda *_: pytest.fail("unexpected send"))
        assert not peers.peers() and peers.peer_by_token(token) is None
        fresh = peers.accept(peers.invite(), "Home", HOME, "synthetic-replacement")
        with pytest.raises(PeerError):
            peers.receive(fresh, "a" * 32, "Work", person.name, "Earlier reminder")
        for number in pending:
            with pytest.raises(PeerError):
                peers.decide(number, True)
        assert len(store.reminders()) == 1


def test_a_live_early_v2_database_keeps_receipts_when_the_identifier_moves(tmp_path: Path) -> None:
    path = tmp_path / "early.sqlite3"
    with closing(Store(path)) as store:
        owner = store.add_person("Example One", "owner")
        peers = Peers(store, "Work", WORK, transport=lambda *_: pytest.fail("unexpected send"))
        token = peers.accept(peers.invite(), "Home", HOME, "synthetic-credential")
        assert peers.receive(token, "b" * 32, "Work", owner.name, "Earlier reminder")
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            ALTER TABLE handoffs ADD COLUMN delivery TEXT;
            ALTER TABLE handoffs ADD COLUMN receipt_digest TEXT;
            CREATE UNIQUE INDEX handoff_delivery ON handoffs(delivery);
            UPDATE handoffs SET (delivery, receipt_digest) =
                (SELECT delivery, receipt_digest FROM handoff_ids WHERE handoff_id = handoffs.id);
            DROP TABLE handoff_ids;
            CREATE TRIGGER handoff_closed AFTER UPDATE OF status ON handoffs
            WHEN NEW.delivery IS NOT NULL BEGIN SELECT RAISE(ABORT, 'old rule'); END;
        """)
    with closing(Store(path)) as store:
        peers = Peers(store, "Work", WORK, transport=lambda *_: pytest.fail("unexpected send"))
        assert peers.receive(token, "b" * 32, "Work", owner.name, "Earlier reminder")
        assert len(store.reminders()) == 1
    with closing(sqlite3.connect(path)) as db:
        left = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
        assert left == set(voice_consent.TRIGGERS)
        assert "delivery" not in {row[1] for row in db.execute("PRAGMA table_info(handoffs)")}


def test_an_upgrade_keeps_an_earlier_draft_that_lost_its_pairing_closed_and_readable(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite3"
    with closing(Store(path)) as store:
        store.add_person("Example One", "owner")
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            PRAGMA foreign_keys = ON;
            CREATE TABLE peers (
                id INTEGER PRIMARY KEY, name TEXT, address TEXT, outgoing_token TEXT,
                incoming_token_hash TEXT UNIQUE, created_at REAL
            );
            INSERT INTO peers VALUES (1, 'Home', 'http://192.168.51.10:8100', 'synthetic', 'fixture', 1);
            CREATE TABLE handoffs (
                id INTEGER PRIMARY KEY, peer_id INTEGER REFERENCES peers(id) ON DELETE SET NULL,
                peer_name TEXT, direction TEXT, person_name TEXT, content TEXT,
                status TEXT, created_at REAL, decided_at REAL
            );
            INSERT INTO handoffs VALUES (1, 1, 'Home', 'out', 'Example One', 'Past', 'sent', 1, 2);
            INSERT INTO handoffs VALUES (2, 1, 'Home', 'out', 'Example One', 'Draft', 'pending', 3, NULL);
            INSERT INTO handoffs VALUES (3, 1, 'Home', 'in', 'Example One', 'Refused', 'rejected', 4, 5);
            -- What disconnecting did in the earlier core: the draft stayed open without its pairing.
            DELETE FROM peers;
        """)
        assert db.execute("SELECT peer_id, status FROM handoffs WHERE id = 2").fetchone() == (None, "pending")

    kept = [("Example One", "Refused", "rejected"), ("Example One", "Draft", "failed")]
    kept.append(("Example One", "Past", "sent"))
    for _ in range(2):
        with closing(Store(path)) as store:
            peers = Peers(store, "Work", WORK, transport=lambda *_: pytest.fail("legacy send"))
            assert not peers.peers()
            assert [(h.person_name, h.content, h.status) for h in peers.handoffs()] == kept
            for approve in (True, False):
                with pytest.raises(PeerError):
                    peers.decide(2, approve)
            # Pairing again with the same name gives the closed draft nothing to send.
            fresh = peers.accept(peers.invite(), "Home", HOME, "synthetic-replacement")
            with pytest.raises(PeerError):
                peers.decide(2, True)
            [again] = peers.peers()
            assert peers.remove(again.id) and peers.peer_by_token(fresh) is None
            assert [(h.person_name, h.content, h.status) for h in peers.handoffs()] == kept


# Two connections to one database, as two processes or a second page of the control centre have.


def beside(offices: Offices, name: str) -> Peers:
    store = offices.stack.enter_context(closing(Store(offices.root / name / "pebbo.sqlite3")))
    return Peers(store, name, WORK if name == "Work" else HOME, transport=offices.send)


def test_two_connections_approving_at_once_send_one_message(offices: Offices) -> None:
    other = beside(offices, "Work")

    def approve(decide: Callable[[int], str], number: int, start: threading.Barrier) -> str:
        start.wait(timeout=10)
        try:
            return decide(number)
        except PeerError:
            return "refused"

    def page(number: int) -> str:
        answer = offices.decide(number)
        return str(answer.json()["status"]) if answer.is_success else "refused"

    def beside_it(number: int) -> str:
        return other.decide(number, True).status

    for round_ in range(1, 4):
        number = offices.draft()
        start = threading.Barrier(2)
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(approve, page, number, start)
            second = pool.submit(approve, beside_it, number, start)
            assert sorted([first.result(30), second.result(30)]) == ["refused", "sent"]
        assert len(offices.deliveries) == len(offices.home.reminders()) == round_
        assert len({body["delivery"] for _, body, _ in offices.deliveries}) == round_


@pytest.mark.parametrize("approve", [True, False])
def test_another_connection_cannot_decide_while_the_message_is_on_its_way(
    offices: Offices, approve: bool
) -> None:
    other = beside(offices, "Work")
    number = offices.draft()
    refused: list[str] = []

    def meanwhile() -> None:
        with pytest.raises(PeerError):
            other.decide(number, approve)
        refused.extend(f"{h.status}:{h.content}:{h.person_name}" for h in other.handoffs())

    offices.during = meanwhile
    assert offices.decide(number).json()["status"] == "sent"
    # Before the receipt the other connection saw a spent decision without the text.
    assert refused == ["failed::"]
    assert len(offices.deliveries) == len(offices.home.reminders()) == 1
    assert [h.status for h in other.handoffs()] == ["sent"]


def test_a_decision_on_one_connection_is_final_on_the_other_and_after_a_restart(offices: Offices) -> None:
    other = beside(offices, "Work")
    rejected, sent = offices.draft(), offices.draft()
    assert other.decide(rejected, False).status == "rejected"
    assert not offices.decide(rejected).is_success
    assert offices.decide(sent).json()["status"] == "sent"
    for _ in range(2):
        for number in (rejected, sent):
            for approve in (True, False):
                with pytest.raises(PeerError):
                    other.decide(number, approve)
                assert not offices.decide(number, approve).is_success
        offices.restart()
        other = beside(offices, "Work")
    [(_, body, token)] = offices.deliveries
    arrived = beside(offices, "Home")
    assert arrived.receive(token, body["delivery"], body["destination"], body["person"], body["content"])
    with pytest.raises(PeerError):
        arrived.receive(token, body["delivery"], body["destination"], body["person"], "other")
    assert len(offices.home.reminders()) == 1
    assert {h["status"] for h in offices.office.get(CONTROL).json()["handoffs"]} == {"rejected", "sent"}


def test_unpairing_on_another_connection_ends_the_draft_before_any_decision(offices: Offices) -> None:
    other = beside(offices, "Work")
    number = offices.draft()
    [peer] = other.peers()
    assert other.remove(peer.id)
    assert not offices.decide(number).is_success
    offices.pair()
    offices.restart()
    assert not offices.decide(number).is_success
    [closed] = offices.office.get(CONTROL).json()["handoffs"]
    assert (closed["status"], closed["person"], closed["content"]) == ("failed", "", "")
    assert not offices.deliveries and not offices.home.reminders()


def test_unpairing_at_the_receiver_on_another_connection_precedes_acceptance(offices: Offices) -> None:
    other = beside(offices, "Home")
    [peer] = other.peers()
    offices.during = lambda: None if other.remove(peer.id) else pytest.fail("not removed")
    assert offices.decide(offices.draft()).json()["status"] == "failed"
    [(url, body, token)] = offices.deliveries
    assert offices.post(url, body, token).status_code == 401
    offices.restart()
    assert offices.post(url, body, token).status_code == 401
    assert not offices.home.reminders() and not offices.desk.get(CONTROL).json()["handoffs"]
