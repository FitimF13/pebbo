"""Restoring an encrypted backup: into a new directory only, held back until the owner reviewed it.

Every instance here is a fresh temporary directory with made-up people and credentials, and every
service it is linked to is a fake on 127.0.0.1. What clients kept from before the restore is
replayed against an application with the restored store, at the same address.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import closing
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from bodies import ENDED, earlier_bodies
from clients import local_client
from consents import agree, known_by_voice
from number_reuse import give_numbers_again
from test_backup import (
    LINKED,
    PEER_TOKEN,
    SECRETS,
    SETTINGS,
    Services,
    _archive_with,
    clean_process,
    data_dir,
    database,
    items,
    linked_instance,
    password_file,
    services,
    target,
    text,
)
from test_credentials import (
    Pause,
    add_many,
    background,
    cut_off,
    files,
    finished,
    key_material,
    killed,
    legacy_instance,
    protected_instance,
    stored,
)
from test_phones import bearer

import pebbo
from pebbo import archive, phones, restored, vault, voice_consent
from pebbo.__main__ import main
from pebbo.app import create_app
from pebbo.approvals.storage import approval_book
from pebbo.calendars.storage import calendar_book
from pebbo.delivery import delivery_for
from pebbo.instances.peers import Peers
from pebbo.lists import entry_book
from pebbo.models_router import ComputeDevice, ModelRouter
from pebbo.people.speaker import SAMPLE_RATE, SpeakerRecognizer, normalise
from pebbo.remote.storage import RelayBook
from pebbo.routines.storage import Routine, RoutineBook, routine_book
from pebbo.setup import backup, credentials, doctor, home, models, restore, speech
from pebbo.setup.home import SetupError
from pebbo.setup.install import SetupOptions, run_setup
from pebbo.store import Store, hash_of_token
from pebbo.tools import mcp
from pebbo.tools.memory import introduce
from pebbo.tools.registry import ToolContext
from pebbo.voice.session import ConversationState, SpokenTurn, Voice
from pebbo.voice_consent import AGREED_TO

# The fixtures of the backup tests.
__all__ = ["clean_process", "data_dir", "database", "password_file", "services", "target"]

Cli = Callable[..., tuple[int, dict[str, Any]]]
BODY = {"Device-Id": "aa:bb:cc:00:11:22", "Client-Id": "synthetic-body", "Pairing-Secret": "5a" * 32}
NEW_BODY = {
    "Device-Id": "aa:bb:cc:00:11:33",
    "Client-Id": "synthetic-other-body",
    "Pairing-Secret": "c3" * 32,
}
BOOT = {"application": {"version": "2.6.0"}, "board": {"name": "esp-box-3"}}
HEADER = restored.HEADER


@pytest.fixture(autouse=True)
def home_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "_graphics_card", lambda *_: pytest.fail("hardware probe"))
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])


@pytest.fixture
def into(tmp_path: Path) -> Path:
    """Where a backup is restored to. The parent exists, the directory does not."""
    (tmp_path / "neu").mkdir()
    return tmp_path / "neu" / "Pebbo wieder"


@pytest.fixture
def cli(password_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Cli:
    """Run ``pebbo backup``. Its output never contains a password, a credential or a key."""

    def command(action: str, *arguments: str | Path) -> tuple[int, dict[str, Any]]:
        words = ["backup", action, *map(str, arguments), "--json"]
        if action in ("create", "verify", "restore"):
            words += ["--password-file", str(password_file)]
        with pytest.MonkeyPatch.context() as terminal:
            terminal.setattr(backup, "at_terminal", lambda stream: True)
            code = main(words)
        captured = capsys.readouterr()
        shown = captured.out + captured.err
        keys = [key for found in tmp_path.rglob("keyring.json") for key in key_material(found.parent.parent)]
        assert not [secret for secret in (*SECRETS, *keys) if secret in shown]
        return code, json.loads(captured.out)

    return command


def sql(database: Path, statement: str, *values: object) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(database)) as db, db:
        return db.execute(statement, values).fetchall()


def inside(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in directory.rglob("*")
        if path.is_file()
    }


def message(report: dict[str, Any], entry: str) -> str:
    return str(next(item["message"] for item in report["items"] if item["id"] == entry))


def reviewed(cli: Cli, into: Path) -> str:
    """The code as the owner reads it at the end of the review."""
    code, report = cli("review", "--data-dir", into)
    assert code == 0, report
    found = re.search(r"--reviewed (\S+)", report["next"][0])
    assert found
    return found[1]


def release(cli: Cli, into: Path, *options: str) -> tuple[int, dict[str, Any]]:
    return cli("release", "--data-dir", into, "--reviewed", reviewed(cli, into), *options)


def restored_from(cli: Cli, data_dir: Path, target: Path, into: Path) -> Path:
    """Back an instance up, restore and release it. Returns the restored database."""
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    assert cli("restore", target, "--into", into)[0] == 0
    assert release(cli, into)[0] == 0
    return into / "pebbo.sqlite3"


# A whole instance -------------------------------------------------------------------


def routine(book: RoutineBook, person: int, name: str, **more: Any) -> Routine:
    trigger = {"type": "time", "at": "07:00", "weekdays": []}
    actions = [{"type": "say", "text": name}]
    return book.add(person, name, "", trigger, [], actions, cooldown_minutes=15, daily_limit=6, **more)


def lived_in(database: Path, services: Services) -> SimpleNamespace:
    """An instance in the middle of its life. Returns what each of its clients remembers."""
    linked_instance(database, services)
    store = Store(database)
    peers = Peers(store, "Zuhause", services.url)
    client = local_client(create_app(store=store, peers=peers))
    alex = store.people()[0]
    mia = store.add_person("Mia", "adult")
    known_by_voice(store, mia, np.ones(4, dtype=np.float32), 3)
    ModelRouter(store, ComputeDevice(0, "", "", "", 0)).add("Büro-PC", "http://192.168.1.30:11434", "m")

    code = client.post("/api/control/phones/pairings", json={"person_id": mia.id}).json()["code"]
    phone = client.post("/api/app/pair", json={"code": code, "name": "Testhandy"}).json()["token"]
    phone_code = client.post("/api/control/phones/pairings", json={"person_id": alex.id}).json()["code"]
    body_code = client.post("/xiaozhi/ota/", json=BOOT, headers=BODY).json()["activation"]["code"]
    assert client.post("/api/control/devices/pair", json={"code": body_code}).status_code == 200
    body = client.post("/xiaozhi/ota/", json=BOOT, headers=BODY).json()["websocket"]["token"]
    open_body = client.post("/xiaozhi/ota/", json=BOOT, headers=NEW_BODY).json()["activation"]["code"]
    peer = peers.accept(peers.invite(), "Werkstatt", "http://192.168.51.12:8100", PEER_TOKEN)
    invite = peers.invite()
    handoff = peers.prepare("Alex", "synthetic open handoff", "Büro").id
    claim = store.add_voice_claim("Mia", np.ones(4, dtype=np.float32)).id

    now = time.time()
    late = store.add_reminder(mia.id, "Synthetisch fällig", now - 30)
    told = store.add_reminder(mia.id, "Synthetisch gesagt", now - 60)
    later = store.add_reminder(mia.id, "Synthetisch später", now + 9000)
    entry_book(store).add(
        mia, "list", "Einkauf", ["Synthetische Milch"], date(2027, 1, 15), source="app", origin="", pairing=""
    )
    outbox = delivery_for(store).book
    outbox.set_urgent(told.id, True)
    store.mark_delivered(told.id)
    sql(
        database,
        "INSERT INTO open_deliveries (reminder_id, person_id, spoken_at, queued_at) VALUES (?, ?, ?, ?)",
        *(told.id, mia.id, now - 60, now - 50),
    )
    assert [item["id"] for item in client.get("/api/app/notifications", headers=bearer(phone)).json()]

    approvals, routines = approval_book(store), routine_book(store)
    rule = approvals.set_rule("play_music", "", "allow", "", "d", "s")
    approvals.set_rule("", "Haustür", "refuse", "lock", "", "")
    light = store.mcp_servers()[0]
    mcp.set_home(store, light, True)
    routine(routines, mia.id, "Unbestätigt")
    waiting = routines.confirm(routine(routines, mia.id, "Wartet", needs_owner=True))
    active = approvals.approve_routine(
        routine(routines, mia.id, "Aktiv", needs_owner=True), {"synthetic-digest"}, alex.id, now
    )
    paused = routine(routines, mia.id, "Pausiert", status="paused")
    assert waiting is not None and active is not None

    def ask(number: int) -> int:
        approval, _new = approvals.add(
            tool="unlock_door",
            source="synthetic",
            arguments={"code": "1234"},
            targets=[{"name": "Haustür", "domain": "lock", "area": "", "kind": ""}],
            policy="owner",
            reason="",
            origin="chat",
            pairing="",
            routine="",
            voices=[],
            actor_id=mia.id,
            requester_id=mia.id,
            approver_id=alex.id,
            digest=f"synthetic-{number}",
            now=now,
            expires_at=now + 9000,
            max_open=5,
        )
        assert approval is not None
        return approval.id

    pending, running = ask(1), ask(2)
    assert approvals.claim(running, alex.id, "control centre", now)
    views = client.get("/api/control/routines").json()
    store.close()
    return SimpleNamespace(
        alex=alex,
        mia=mia,
        phone=phone,
        phone_code=phone_code,
        body=body,
        open_body=open_body,
        peer=peer,
        invite=invite,
        handoff=handoff,
        claim=claim,
        late=late.id,
        told=told.id,
        later=later.id,
        rule=rule.id,
        pending=pending,
        running=running,
        active=active,
        paused=paused,
        views=views,
    )


def test_a_backup_becomes_an_instance_only_after_its_review(
    database: Path,
    data_dir: Path,
    target: Path,
    into: Path,
    tmp_path: Path,
    cli: Cli,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lived_in(database, services)
    (tmp_path / "temporary").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temporary"))
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    source, document = files(data_dir), target.read_bytes()
    services.calls.clear()

    code, preview = cli("restore", target, "--into", into, "--dry-run")
    assert code == 0 and items(preview)["instance"] == "planned" and not list(into.parent.iterdir())
    code, report = cli("restore", target, "--into", into)
    assert code == 0 and items(report) == items(preview) | {"instance": "created"}
    assert "1 phone(s), 1 body or bodies, 2 other instance(s) and 3 pairing(s)" in message(report, "pairings")
    for result in (preview, report):
        assert message(result, "decisions") == (
            "Closed 2 request(s) or call(s). An interrupted action may already have taken effect. "
            "Check before trying again."
        )
    assert message(report, "handoffs").startswith("Closed as not confirmed: 1 handoff(s)")
    assert "1 voice fingerprint(s) and 1 question(s)" in message(report, "voices")
    assert "2 routine(s)" in message(report, "routines")
    assert len(report["next"]) == 1 and "pebbo backup review --data-dir" in report["next"][0]

    # It cannot be used yet, and looking at it changes nothing.
    held = files(into)
    assert sorted(inside(into)) == ["keys/keyring.json", "pebbo.sqlite3", "settings.json"]
    with pytest.raises(restored.NotReleased):
        Store(into / "pebbo.sqlite3")
    code, review = cli("review", "--data-dir", into)
    assert code == 0 and files(into) == held
    assert items(review) == {
        "person-1": "ok",
        "person-2": "ok",
        "voices": "warning",
        "rule-1": "warning",
        "rule-2": "ok",
        "home-1": "warning",
        "integration-1": "warning",
        "integration-2": "warning",
        "calendar-1": "ok",
        "computer-1": "warning",
        "settings": "ok",
    }
    assert services.secure_url in message(review, "home-1")
    assert message(review, "person-2") == "Mia, role adult. Voice recognition is off for this person."
    assert release(cli, into)[0] == 0

    assert not services.calls  # Nothing was contacted so far.
    assert files(data_dir) == source and target.read_bytes() == document
    assert not list((tmp_path / "temporary").iterdir())
    assert json.loads((into / "settings.json").read_text("utf-8")) == SETTINGS
    store = Store(into / "pebbo.sqlite3")
    alex, mia = store.people()
    assert (alex.name, mia.name) == ("Alex", "Mia")
    assert {(person.voice_enabled, person.voice_samples) for person in (alex, mia)} == {(False, 0)}
    assert [memory.text for memory in store.memories(alex.id)] == ["Trinkt Kaffee ohne Zucker."]
    assert [reminder.text for reminder in store.reminders(mia.id)] == ["Synthetisch später"]
    [entry] = entry_book(store).entries(mia.id)
    assert (entry.list_name, entry.text, entry.due_on) == ("Einkauf", "Synthetische Milch", date(2027, 1, 15))
    assert not entry_book(store).entries(alex.id)
    assert [server.token for server in store.mcp_servers()] == [LINKED["/light/mcp"], LINKED["/music/mcp"]]
    assert calendar_book(store).sources()[0].url.startswith(services.url)
    assert mcp.is_home(store, store.mcp_servers()[0]) and len(approval_book(store).rules()) == 2
    store.close()


def test_copies_from_before_and_after_a_key_change_both_come_back(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, services: Services
) -> None:
    linked_instance(database, services)
    after = target.with_name("after.backup")
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    assert credentials.run("rotate", data_dir).ok
    assert cli("create", after, "--data-dir", data_dir)[0] == 0

    for file, directory, keys in ((target, into, 1), (after, into.with_name("after"), 2)):
        assert cli("restore", file, "--into", directory)[0] == 0
        assert release(cli, directory)[0] == 0
        assert len(key_material(directory)) == keys
        # The peer is gone, so its credential is as well. The other three are used with today's key.
        assert vault.inspect(directory / "pebbo.sqlite3") == vault.Protection("ready", current=3)
        store = Store(directory / "pebbo.sqlite3")
        peers = Peers(store, "Zuhause", services.url)
        assert peers.peers() == []
        peers.accept(peers.invite(), "Büro", services.url, PEER_TOKEN)  # Paired again on purpose.
        store.close()
        assert services.used_by(directory / "pebbo.sqlite3") == LINKED
        assert credentials.run("rotate", directory).ok
        assert services.used_by(directory / "pebbo.sqlite3") == LINKED


def test_only_this_user_can_read_the_result_and_no_ended_credential_is_left_in_it(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, services: Services
) -> None:
    old = lived_in(database, services)
    body = hash_of_token(old.body)
    assert body.encode() in database.read_bytes()
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    assert cli("restore", target, "--into", into)[0] == 0

    paths = [into, *into.rglob("*")]
    assert len(paths) == 5 and not [path for path in paths if vault.others_have_access(path)]
    if sys.platform != "win32":
        modes = {path.name: stat.S_IMODE(path.stat().st_mode) for path in paths}
        assert modes == {
            into.name: 0o700,
            "keys": 0o700,
            "keyring.json": 0o600,
            "pebbo.sqlite3": 0o600,
            "settings.json": 0o600,
        }
    content = (into / "pebbo.sqlite3").read_bytes()
    ended = (old.body, body, old.open_body, old.phone, old.peer, "synthetic-digest", *SECRETS)
    assert not [secret for secret in ended if secret.encode() in content]


# What clients kept from before ------------------------------------------------------


def test_nothing_a_client_kept_from_before_works_at_the_same_address(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, services: Services
) -> None:
    old = lived_in(database, services)
    store = Store(restored_from(cli, data_dir, target, into))
    peers = Peers(store, "Zuhause", services.url)
    client = local_client(create_app(store=store, peers=peers))
    services.calls.clear()
    before = list(store._db.iterdump())

    # A phone: every request, an answer to an approval and one to a reminder.
    phone = bearer(old.phone)
    for path in ("me", "reminders", "memories", "notifications", "approvals"):
        assert client.get(f"/api/app/{path}", headers=phone).status_code == 401
    for path, body in (
        ("chat", {"text": "Ja"}),
        ("notifications/ack", {"ids": [old.told]}),
        (f"approvals/{old.pending}", {"approve": True}),
    ):
        assert client.post(f"/api/app/{path}", headers=phone, json=body).status_code == 401
    assert client.delete(f"/api/app/reminders/{old.later}", headers=phone).status_code == 401
    assert client.post("/api/app/pair", json={"code": old.phone_code}).status_code == 404
    # A body and another instance.
    assert store.device_by_token(old.body) is None and store.devices() == []
    handoff = {
        "person": "Alex",
        "content": "synthetic late handoff",
        "destination": "Zuhause",
        "delivery": "1" * 32,
    }
    assert client.post("/api/peer/v2/handoff", headers=bearer(old.peer), json=handoff).status_code == 401
    pairing = {"code": old.invite, "name": "X", "address": services.url, "token": PEER_TOKEN}
    assert client.post("/api/peer/v2/pair", json=pairing).status_code == 403

    # The control centre: a page of before the restore changes nothing, whatever it sends.
    current = client.get("/api/control/people").headers[HEADER]
    view = next(view for view in old.views if view["name"] == "Pausiert")
    resume = {"status": "active", "version": view["version"]}
    writes: list[tuple[str, str, Any]] = [
        ("POST", f"approvals/{old.pending}", {"approve": True}),
        ("POST", f"approvals/{old.running}", {"approve": True}),
        ("DELETE", f"approvals/rules/{old.rule}", None),
        ("POST", f"routines/{view['id']}/status", resume),
        ("POST", f"instances/handoffs/{old.handoff}", {"approve": True}),
        ("POST", "devices/pair", {"code": old.open_body}),
        ("POST", f"voice-claims/{old.claim}/confirm", {"person_id": old.mia.id}),
        ("DELETE", f"people/{old.mia.id}", None),
        ("PATCH", f"people/{old.mia.id}", {"name": "Falsch"}),
        ("PATCH", f"people/{old.mia.id}", {"voice_enabled": True}),
    ]
    for method, path, body in writes:
        for headers in ({}, {HEADER: "0" * 32}):
            answer = client.request(method, f"/api/control/{path}", json=body, headers=headers)
            assert (answer.status_code, answer.json()) == (409, {"detail": restored.OLD_PAGE}), path
            assert answer.headers[HEADER] == current
    # Even one that somehow has today's mark finds none of the old questions.
    for (method, path, body), expected in zip(writes[:7], (409, 409, 404, 409, 400, 404, 404), strict=True):
        answer = client.request(method, f"/api/control/{path}", json=body, headers={HEADER: current})
        assert answer.status_code == expected, (path, answer.text)

    assert list(store._db.iterdump()) == before and not services.calls
    # A page that was loaded since works.
    renamed = client.patch(
        f"/api/control/people/{old.mia.id}", json={"name": "Mia B."}, headers={HEADER: current}
    )
    assert renamed.status_code == 200
    store.close()


def test_an_unavailable_rule_number_does_not_mean_a_damaged_backup(
    database: Path,
    data_dir: Path,
    target: Path,
    into: Path,
    cli: Cli,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = lived_in(database, services)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    monkeypatch.setattr("pebbo.approvals.storage.new_id", lambda: old.rule)
    code, report = cli("restore", target, "--into", into)
    assert code == 1 and not into.exists()
    assert "rule number" in text(report) and "damaged" not in text(report)


def test_open_decisions_end_and_nothing_interrupted_runs_again(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, services: Services
) -> None:
    old = lived_in(database, services)
    store = Store(restored_from(cli, data_dir, target, into))
    book, routines = approval_book(store), routine_book(store)

    pending, running = book.approval(old.pending), book.approval(old.running)
    assert pending is not None and (pending.status, pending.arguments) == ("invalid", {})
    assert running is not None and (running.status, running.outcome) == ("failed", "interrupted")
    assert {entry.approval_id for entry in book.audit()} >= {old.pending, old.running}
    assert book.granted(old.active.id, old.alex.id) == set()
    assert old.rule not in [rule.id for rule in book.rules()]

    # The routines are there, but each waits for a new decision, and an old view decides nothing.
    found = {entry.name: entry for entry in routines.routines()}
    assert set(found) == {"Wartet", "Aktiv", "Pausiert"}
    assert {(entry.status, entry.approved_by) for entry in found.values()} == {("paused", None)}
    assert found["Aktiv"].uid == old.active.uid and found["Aktiv"].needs_owner
    assert found["Aktiv"].changed_at > old.active.changed_at
    assert found["Pausiert"].changed_at == old.paused.changed_at
    assert routines.active_versions() == frozenset()
    for shown in (old.active, old.paused):
        assert routines.set_status(shown, "active") is None

    client = local_client(create_app(store=store))
    mark = {HEADER: client.get("/api/control/routines").headers[HEADER]}
    history = client.get("/api/control/approvals").json()
    assert {entry["status"] for entry in history} == {"failed"}
    assert {entry["id"]: entry["dispatch"] for entry in history} == {
        old.pending: "unknown",
        old.running: "unknown",
    }
    view = next(view for view in client.get("/api/control/routines").json() if view["name"] == "Aktiv")
    decided = {"status": "active", "version": view["version"]}
    path = f"/api/control/routines/{view['id']}/status"
    # Its approval did not come along, so the owner has to give a new one and not only resume it.
    assert view["approval_missing"] and client.post(path, json=decided, headers=mark).status_code == 409
    assert routines.active_versions() == frozenset()
    answer = client.post(path, json={**decided, "approve": True}, headers=mark)
    assert answer.status_code == 200
    again = next(entry for entry in routines.routines() if entry.name == "Aktiv")
    assert (again.status, again.approved_by) == ("active", old.alex.id)

    handoffs = client.get("/api/control/instances").json()["handoffs"]
    assert [handoff["status"] for handoff in handoffs] == ["failed"]
    store.close()


# Voices --------------------------------------------------------------------------------


class Ears(SpeakerRecognizer):
    """The real recognition with a stand-in for the model: the first samples are the voice."""

    def __init__(self, store: Store) -> None:
        self._store = store

    def embed(self, samples: np.ndarray) -> np.ndarray:
        return normalise(samples[:4].astype(np.float32))


def voice(*numbers: float) -> np.ndarray:
    return np.array(numbers, dtype=np.float32)


ALEX, MIA, KIM = voice(1, 0, 0, 0), voice(0, 1, 0, 0), voice(0, 0, 1, 0)


def heard(store: Store, spoken: np.ndarray) -> ConversationState:
    """A new conversation in which someone with this voice has said a long sentence."""
    state = ConversationState(store, Ears(store))
    result = Ears(store).identify(np.resize(spoken, SAMPLE_RATE * 4))
    assert result is not None
    state.apply(result, 4.0)
    return state


def introduced(store: Store, name: str, spoken: np.ndarray) -> int:
    """Someone Pebbo does not know says their name. Returns the question that waits for a yes."""
    state = heard(store, spoken)
    state.last_utterance = f"Ich bin {name} und du darfst dir meine Stimme merken"
    # A name is only stored with the voice that said it in that very turn.
    own = Ears(store).identify(np.resize(spoken, SAMPLE_RATE * 4))
    assert own is not None and own.person_id is None
    revision, _epochs = store.voice_snapshot()
    voice = Voice(1, fresh=True, done=True, unknown_print=own.embedding, people_revision=revision)
    state.turns = [SpokenTurn({"role": "user"}, [voice])]
    said = asyncio.run(introduce(ToolContext(store, state.person, state), {"name": name}))
    # The answer does not wait until the request is on the disk, and a busy one can take longer.
    assert said.outcome in ("claimed", "waiting")
    deadline = time.monotonic() + 30
    while not store.voice_claims() and time.monotonic() < deadline:
        time.sleep(0.02)
    [only] = store.voice_claims()
    return only.id


def voices_in(content: bytes) -> list[str]:
    known = {"Alex": ALEX, "Mia": MIA, "Kim": KIM}
    return [name for name, vector in known.items() if vector.tobytes() in content]


def test_a_restore_brings_back_no_voice_and_no_consent_to_one(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli
) -> None:
    store = Store(database)
    alex, mia = store.add_person("Alex", "owner"), store.add_person("Mia", "adult")
    kim = store.add_person("Kim", "adult")
    for person, vector in ((alex, ALEX), (mia, MIA)):
        known_by_voice(store, person, vector, 9)
    store.add_memory(mia.id, "fact", "Synthetisch: mag Quitten.")
    # A voice that nobody can show an agreement for, as an earlier version left it.
    insert = "INSERT INTO voiceprints (person_id, embedding, samples, updated_at) VALUES (?, ?, 9, 0)"
    sql(database, insert, kim.id, KIM.tobytes())
    claim = store.add_voice_claim("Mia", MIA).id
    assert heard(store, MIA).person is not None
    before = [(person.id, person.name, person.role) for person in store.people()]
    store.close()
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    source, document = files(data_dir), target.read_bytes()

    code, report = cli("restore", target, "--into", into)
    assert code == 0 and "3 voice fingerprint(s) and 1 question(s)" in message(report, "voices")
    copy = into / "pebbo.sqlite3"
    assert voices_in(database.read_bytes()) == ["Alex", "Mia", "Kim"] and not voices_in(copy.read_bytes())
    code, review = cli("review", "--data-dir", into)
    assert all("Voice recognition is off" in message(review, f"person-{n}") for n in (1, 2, 3))
    assert items(review)["voices"] == "warning" and "no consent for others" in message(review, "voices")
    code, report = release(cli, into)
    assert code == 0 and "Each person agrees again for themselves" in " ".join(report["notes"])
    assert files(data_dir) == source and target.read_bytes() == document

    # The release lets the instance start, and nobody is recognised. A second start changes nothing.
    for _start in range(2):
        store = Store(copy)
        assert [(person.id, person.name, person.role) for person in store.people()] == before
        assert [memory.text for memory in store.memories(mia.id)] == ["Synthetisch: mag Quitten."]
        assert not store.voiceprints() and not store.voice_claims()
        assert not [person for person in store.people() if person.voice_enabled or person.voice_samples]
        assert [heard(store, spoken).person for spoken in (ALEX, MIA, KIM)] == [None] * 3
        store.close()

    # A page of before the restore can neither switch it on nor answer the old question.
    store = Store(copy)
    client = local_client(create_app(store=store))
    mark = {HEADER: client.get("/api/control/people").headers[HEADER]}

    def switch_on(person: int, headers: dict[str, str]) -> int:
        path = f"/api/control/people/{person}"
        body = {"voice_enabled": True, "agreed_to": AGREED_TO}
        return client.patch(path, json=body, headers=headers).status_code

    def consents() -> list[tuple[Any, ...]]:
        return sql(copy, "SELECT person_id, via FROM voice_consents ORDER BY person_id")

    def confirm(claim: int, headers: dict[str, str]) -> int:
        path = f"/api/control/voice-claims/{claim}/confirm"
        return client.post(path, json={"person_id": mia.id}, headers=headers).status_code

    for headers in ({}, {HEADER: "0" * 32}):
        assert switch_on(mia.id, headers) == confirm(claim, headers) == 409
    assert store.people()[1].voice_enabled is False

    # The owner agrees for their own voice and for nobody else's. That brings no voice back, and the
    # old question is gone.
    assert not consents()
    assert [switch_on(person, mark) for person, _name, _role in before] == [200, 403, 403]
    assert consents() == [(alex.id, "control centre")]
    assert confirm(claim, mark) == 404 and not store.voiceprints()
    assert [heard(store, spoken).person for spoken in (ALEX, MIA, KIM)] == [None] * 3

    # Mia introduces herself again and agrees. Only the confirmation makes Pebbo know her, and only her.
    new = introduced(store, "Mia", MIA)
    assert heard(store, MIA).person is None
    assert confirm(new, mark) == 204
    known = heard(store, MIA).person
    assert known is not None and (known.id, known.voice_enabled, known.voice_samples) == (mia.id, True, 1)
    assert heard(store, ALEX).person is None and heard(store, KIM).person is None
    assert set(store.voiceprints()) == {mia.id}
    assert consents() == [(alex.id, "control centre"), (mia.id, "conversation")]
    store.close()

    # The next restore asks everyone once more.
    again = into.with_name("again")
    store = Store(restored_from(cli, into, target.with_name("again.backup"), again))
    assert not store.voiceprints() and heard(store, MIA).person is None
    store.close()


@pytest.mark.parametrize("made_by", ["this version", "a version that recorded no consent"])
def test_voices_start_anew_after_a_restore_until_the_number_belongs_to_someone_else(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, made_by: str
) -> None:
    """One chain: backup, release, a new consent, taking it back, and the next person with that number."""
    store = Store(database)
    store.add_person("Alex", "owner")
    mia = known_by_voice(store, store.add_person("Mia", "adult"), MIA, 9)
    old = [
        store.add_voice_claim("Mia", MIA, agreed_to=AGREED_TO),
        store.add_voice_claim("Quirin", KIM, agreed_to=AGREED_TO),
    ]
    assert [claim.person_id for claim in old] == [mia.id, None]
    store.close()
    if made_by != "this version":
        for trigger in voice_consent.TRIGGERS:
            sql(database, f"DROP TRIGGER {trigger}")
        sql(database, "DROP TABLE voice_consents")
        sql(database, "ALTER TABLE voice_claims DROP COLUMN agreed_to")
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    code, report = cli("restore", target, "--into", into)
    assert code == 0 and "1 voice fingerprint(s) and 2 question(s)" in message(report, "voices")
    assert release(cli, into)[0] == 0
    copy = into / "pebbo.sqlite3"
    assert not voices_in(copy.read_bytes())

    store = Store(copy)
    client = local_client(create_app(store=store))
    client.headers[HEADER] = client.get("/api/control/people").headers[HEADER]

    def confirm(claim: int, person: int) -> int:
        path = f"/api/control/voice-claims/{claim}/confirm"
        return client.post(path, json={"person_id": person}).status_code

    def left() -> tuple[int, int, int]:
        tables = ("voiceprints", "voice_claims", "voice_consents")
        found = [sql(copy, f"SELECT COUNT(*) FROM {table}")[0][0] for table in tables]  # noqa: S608
        return found[0], found[1], found[2]

    # Neither the named nor the nameless question of before is there to be answered.
    assert left() == (0, 0, 0) and [confirm(claim.id, mia.id) for claim in old] == [404, 404]

    # Mia agrees again and is recognised, while someone without a profile waits.
    claim = introduced(store, "Mia", MIA)
    assert confirm(claim, mia.id) == 204
    known = heard(store, MIA).person
    assert known is not None and known.id == mia.id
    waiting = introduced(store, "Quirin", KIM)
    assert left() == (1, 1, 1)

    # Taking it back ends all of it, also what could have been confirmed for her.
    assert client.patch(f"/api/control/people/{mia.id}", json={"voice_enabled": False}).status_code == 200
    assert left() == (0, 0, 0) and heard(store, MIA).person is None
    assert confirm(claim, mia.id) == confirm(waiting, mia.id) == 404

    # The next person gets her number, and nothing of her voice or her consent.
    assert client.delete(f"/api/control/people/{mia.id}").status_code == 204
    give_numbers_again(store)
    tom = client.post("/api/control/people", json={"name": "Tom", "role": "adult"}).json()
    assert (tom["id"], tom["voice_status"], tom["voice_samples"]) == (mia.id, "off", 0)
    assert [confirm(number, tom["id"]) for number in (old[0].id, old[1].id, claim, waiting)] == [404] * 4
    store.close()
    store = Store(copy)
    assert left() == (0, 0, 0) and heard(store, MIA).person is None
    store.close()


def test_a_release_removes_a_voice_that_got_into_the_copy_since_the_restore(
    held: tuple[Path, SimpleNamespace], cli: Cli
) -> None:
    into, old = held
    copy = into / "pebbo.sqlite3"
    sql(copy, "UPDATE people SET voice_enabled = 1")
    insert = "INSERT INTO voiceprints (person_id, embedding, samples, updated_at) VALUES (?, ?, 9, 0)"
    sql(copy, insert, old.mia.id, MIA.tobytes())
    sql(
        copy,
        "INSERT INTO voice_claims (claimed_name, person_id, embedding, created_at) VALUES ('Mia', ?, ?, 0)",
        *(old.mia.id, MIA.tobytes()),
    )

    assert release(cli, into)[0] == 0

    store = Store(copy)
    assert not store.voice_claims() and not [person for person in store.people() if person.voice_enabled]
    mia = store.person(old.mia.id)
    assert mia is not None
    agree(store, mia)
    assert not store.voiceprints()
    store.close()


def test_reminders_of_the_meantime_wait_for_the_phone_and_are_not_said_again(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, services: Services
) -> None:
    old = lived_in(database, services)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    assert cli("restore", target, "--into", into)[0] == 0
    sql(into / "pebbo.sqlite3", "UPDATE reminders SET due_at = 5 WHERE id = ?", old.late)

    code, report = release(cli, into)

    assert code == 0 and message(report, "reminders").startswith("2 reminder(s)")
    store = Store(into / "pebbo.sqlite3")
    outbox = delivery_for(store).book
    assert outbox.take_due(time.time()) == []
    waiting = outbox.outbox(old.mia.id)
    assert {entry.reminder_id for entry in waiting} == {old.late, old.told}
    assert all(entry.spoken_at and entry.queued_at for entry in waiting)
    assert outbox.outbox(old.alex.id) == [] and store.due_reminders(time.time()) == []

    # A phone that is paired anew gets them, and only that one.
    client = local_client(create_app(store=store))
    mark = {HEADER: client.get("/api/control/people").headers[HEADER]}
    for person, expected in ((old.alex, set()), (old.mia, {old.late, old.told})):
        pairing = client.post("/api/control/phones/pairings", json={"person_id": person.id}, headers=mark)
        token = client.post("/api/app/pair", json={"code": pairing.json()["code"]}).json()["token"]
        listed = client.get("/api/app/notifications", headers=bearer(token)).json()
        assert {item["id"] for item in listed} == expected
    store.close()


def test_an_instance_that_was_never_restored_has_no_mark(database: Path) -> None:
    store = Store(database)
    client = local_client(create_app(store=store))

    answer = client.post("/api/control/people", json={"name": "Alex", "role": "owner"})
    assert answer.status_code == 201 and HEADER not in answer.headers and store.restored_mark == ""
    # The page is from a restored instance that used this address before.
    late = client.post("/api/control/people", json={"name": "Mia", "role": "adult"}, headers={HEADER: "1"})
    assert late.status_code == 409 and len(store.people()) == 1
    store.close()


def test_a_page_of_one_restore_changes_nothing_in_the_next(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli
) -> None:
    protected_instance(database)
    first = restored_from(cli, data_dir, target, into)
    again = target.with_name("again.backup")
    # The backup of a restored instance is held back again when it is restored.
    second = restored_from(cli, into, again, into.with_name("second"))

    marks = [sql(path, "SELECT mark, state FROM restored_from_backup") for path in (first, second)]
    assert marks[0][0][0] != marks[1][0][0] and {mark[0][1] for mark in marks} == {"released"}
    store = Store(second)
    client = local_client(create_app(store=store))
    body = {"name": "Another", "role": "adult"}
    for mark, status in ((marks[0], 409), (marks[1], 201)):
        assert (
            client.post("/api/control/people", json=body, headers={HEADER: mark[0][0]}).status_code == status
        )
    store.close()


# Where it may go --------------------------------------------------------------------


def test_nothing_that_exists_is_ever_written_to(
    database: Path, data_dir: Path, target: Path, into: Path, tmp_path: Path, cli: Cli
) -> None:
    protected_instance(database)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    empty, full, file = (into.with_name(name) for name in ("empty", "full", "file"))
    empty.mkdir()
    full.mkdir()
    (full / "note.txt").write_text("someone else's")
    file.write_text("a file")

    refused = [data_dir, empty, full, file, target, data_dir / "inside", data_dir / "keys" / "inside"]
    refused += [into / "missing" / "parent", file / "below", Path(into.anchor), into.parent / ".."]
    links: list[Path] = []
    try:
        for name, to, directory in (
            ("link", full, True),
            ("dangling", into.parent / "nowhere", True),
            ("to-file", file, False),
        ):
            os.symlink(to, into.with_name(name), target_is_directory=directory)
            links.append(into.with_name(name))
        os.symlink(data_dir, into.with_name("instance"), target_is_directory=True)
        refused += [*links, into.with_name("instance") / "inside"]
    except OSError:  # Windows allows links only to some users.
        assert sys.platform == "win32"
    if sys.platform == "win32":
        refused.append(into.with_name("stream:name"))

    # files() follows links to files, so the baseline must include the links we just made.
    before = files(tmp_path)
    link_targets = {path: path.readlink() for path in into.parent.iterdir() if path.is_symlink()}
    for place in refused:
        for options in ((), ("--dry-run",)):
            code, report = cli("restore", target, "--into", place, *options)
            assert code == 2 and re.search("Give a new|This place", text(report)), place

    assert files(tmp_path) == before
    for link, destination in link_targets.items():
        assert link.is_symlink() and link.readlink() == destination
    assert not (into.parent / "nowhere").exists() and not into.exists()


def test_a_place_that_is_taken_at_the_last_moment_stays_as_it_is(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    protected_instance(database)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    prepared = restore._prepared

    def taken(*arguments: Any) -> Any:
        into.mkdir()
        (into / "pebbo.sqlite3").write_bytes(b"someone else's")
        return prepared(*arguments)

    monkeypatch.setattr(restore, "_prepared", taken)
    code, report = cli("restore", target, "--into", into)

    assert code == 1 and "took this place" in message(report, "instance")
    assert inside(into) == {"pebbo.sqlite3": b"someone else's"}


@pytest.mark.parametrize("name", ["", "settings.json", "pebbo.sqlite3", "keys/keyring.json"])
def test_publication_never_replaces_even_an_empty_directory(
    database: Path,
    data_dir: Path,
    target: Path,
    into: Path,
    cli: Cli,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    protected_instance(database)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    publish = backup.rename_new

    def taken(work: Path, destination: Path) -> None:
        assert not destination.exists() and restored.standing(work / "pebbo.sqlite3") == "held"
        destination.mkdir()
        if name:
            other = destination / name
            other.parent.mkdir(exist_ok=True)
            other.write_bytes(b"another writer")
        publish(work, destination)

    monkeypatch.setattr(backup, "rename_new", taken)
    assert cli("restore", target, "--into", into)[0] == 1
    assert list(into.parent.iterdir()) == [into]
    assert inside(into) == ({name: b"another writer"} if name else {})


def test_a_failed_confirmation_after_publication_keeps_the_complete_held_instance(
    database: Path,
    data_dir: Path,
    target: Path,
    into: Path,
    cli: Cli,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    protected_instance(database)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    sync = vault.sync_directory

    def fails(directory: Path) -> None:
        if directory == into.parent and into.exists():
            raise OSError("synthetic")
        sync(directory)

    monkeypatch.setattr(vault, "sync_directory", fails)
    status, report = cli("restore", target, "--into", into)
    assert status == 1 and items(report) == {"directory": "failed"}
    assert "did not confirm" in message(report, "directory") and "Nothing was restored" not in text(report)
    assert restored.standing(into / "pebbo.sqlite3") == "held"
    assert release(cli, into)[0] == 0


def test_a_place_that_keeps_nothing_private_gets_nothing(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    protected_instance(database)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    monkeypatch.setattr(vault, "is_private_directory", lambda _path: False)

    code, report = cli("restore", target, "--into", into)

    assert code == 1 and "does not keep files private" in message(report, "backup") and not into.exists()


def test_a_restore_can_be_repeated_only_into_another_directory(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli
) -> None:
    protected_instance(database)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    assert cli("restore", target, "--into", into)[0] == 0
    first = files(into)

    code, report = cli("restore", target, "--into", into)
    assert code == 2 and "exists already" in text(report) and files(into) == first
    second = into.with_name("second")
    assert cli("restore", target, "--into", second)[0] == 0
    # What was read about one says nothing about the other.
    code, report = cli("release", "--data-dir", second, "--reviewed", reviewed(cli, into))
    assert code == 1 and items(report) == {"review": "failed"}


# Files that cannot be restored -------------------------------------------------------


def test_a_wrong_password_or_a_damaged_file_creates_nothing(
    database: Path, data_dir: Path, target: Path, into: Path, password_file: Path, cli: Cli
) -> None:
    protected_instance(database)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    good = target.read_bytes()
    middle = len(good) // 2
    changed = b"AAAA" if good[middle : middle + 4] != b"AAAA" else b"BBBB"
    for document in (b"", good[:-1], good[:middle], good[:middle] + changed + good[middle + 4 :]):
        target.write_bytes(document)
        code, report = cli("restore", target, "--into", into)
        assert code == 1 and items(report) == {"backup": "failed"} and "Nothing was restored" in text(report)
    target.write_bytes(good)
    password_file.write_text("synthetic wrong password", encoding="utf-8")
    code, report = cli("restore", target, "--into", into)
    assert code == 1 and message(report, "backup").startswith(str(archive.WrongPassword()))
    target.unlink()
    assert cli("restore", target, "--into", into)[0] == 1
    assert not list(into.parent.iterdir()) and not list(target.parent.iterdir())


def changed_copy(database: Path, script: str) -> bytes:
    """The database in a backup of an instance after someone ran ``script`` on it."""
    with closing(sqlite3.connect(":memory:")) as db:
        with closing(sqlite3.connect(database)) as source:
            source.backup(db)
        for trigger in voice_consent.TRIGGERS:
            db.execute(f"DROP TRIGGER {trigger}")
        db.executescript(script)
        return db.serialize()


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ("CREATE TABLE plugins (id INTEGER)", archive.Unsupported),
        ("ALTER TABLE people ADD COLUMN shoe_size INTEGER", archive.Unsupported),
        (
            "CREATE TRIGGER later AFTER UPDATE ON restored_from_backup BEGIN DELETE FROM people; END",
            archive.ArchiveError,
        ),
        ("CREATE TRIGGER sneaky AFTER DELETE ON phones BEGIN SELECT 1; END", archive.ArchiveError),
        # The name of one of Pebbo's own with other words.
        (
            "CREATE TRIGGER voice_switched_off AFTER UPDATE ON people BEGIN DELETE FROM people; END",
            archive.ArchiveError,
        ),
        ("CREATE VIEW extra AS SELECT * FROM people", archive.ArchiveError),
        ("DROP TABLE reminders; CREATE TABLE reminders (id INTEGER)", archive.ArchiveError),
        ("DROP TABLE phones; DROP TABLE people; CREATE TABLE people (id INTEGER)", archive.ArchiveError),
    ],
)
def test_a_database_this_pebbo_does_not_know_is_refused(
    database: Path, target: Path, into: Path, cli: Cli, script: str, expected: type[Exception]
) -> None:
    Store(database).close()
    if "restored_from_backup" in script:
        script = restored.SCHEMA + script
    target.write_bytes(_archive_with(pebbo__sqlite3=changed_copy(database, script)))

    code, report = cli("restore", target, "--into", into)

    assert code == 1 and items(report) == {"backup": "failed"} and not into.exists()
    if expected is archive.Unsupported:
        assert message(report, "backup").startswith(str(archive.Unsupported()))


def test_a_backup_an_earlier_version_made_of_this_database_is_restored(
    database: Path, target: Path, into: Path, cli: Cli
) -> None:
    """After going back, that version copies the triggers of the consent into its backups."""
    with closing(Store(database)) as store:
        store.add_person("Mia", "owner")
    content = changed_copy(database, voice_consent.SCHEMA)
    with closing(archive.open_database(content)) as db:
        assert len(db.execute("SELECT 1 FROM sqlite_master WHERE type = 'trigger'").fetchall()) == 2
    target.write_bytes(_archive_with(pebbo__sqlite3=content))

    code, report = cli("restore", target, "--into", into)

    assert code == 0, report
    with closing(sqlite3.connect(into / "pebbo.sqlite3")) as db:
        assert db.execute("SELECT name FROM people").fetchall() == [("Mia",)]
        assert not db.execute("SELECT 1 FROM voice_consents").fetchall()


@pytest.mark.parametrize(
    ("version", "works"), [("0.0.1", True), (pebbo.__version__, True), ("99.0.0", False), ("new", False)]
)
def test_a_backup_of_a_newer_pebbo_is_not_restored(
    database: Path, target: Path, into: Path, cli: Cli, version: str, works: bool
) -> None:
    Store(database).close()
    manifest = json.dumps({"pebbo": version, "created_at": 86400}).encode()
    target.write_bytes(
        _archive_with(manifest__json=manifest, pebbo__sqlite3=changed_copy(database, "SELECT 1"))
    )

    code, report = cli("restore", target, "--into", into)

    assert (code == 0, into.exists()) == (works, works), report
    if works:
        assert "1970-01-02" in message(report, "backup")
        assert (into / "pebbo.sqlite3").exists() and not (into / "keys").exists()


def test_an_older_unbound_routine_survives_backup_and_restore(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli
) -> None:
    from test_mcp import Listing, previous_tool_rule

    from pebbo.approvals.policy import definition
    from pebbo.tools.registry import ToolRegistry

    previous, pending = previous_tool_rule(database)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    assert cli("restore", target, "--into", into)[0] == 0
    assert release(cli, into)[0] == 0
    listing = Listing()
    for _ in range(2):
        with closing(Store(into / "pebbo.sqlite3")) as store:
            registry = ToolRegistry()
            tools = mcp.McpTools(store, registry, listing.session)
            asyncio.run(tools.refresh())
            [saved] = routine_book(store).routines()
            book = approval_book(store)
            [rule] = book.rules()
            tool = registry.get(rule.tool)
            assert tool and previous != rule.definition == definition(tool, tools.describe(rule.tool))
            closed = book.approval(pending)
            assert closed and closed.status == "invalid"
            assert saved.actions[0].get("binding") and saved.actions[0]["tool"] == rule.tool
            assert saved.status == "paused" and not saved.needs_owner and saved.approved_by is None
    assert not listing.calls


def test_the_database_of_an_earlier_pebbo_is_brought_up_to_date(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli
) -> None:
    """As before routine versions, private delivery and encrypted credentials."""
    legacy_instance(database)
    store = Store(database)
    [owner] = store.people()
    told = store.add_reminder(owner.id, "Synthetisch gesagt", 1000.0)
    routine(routine_book(store), owner.id, "Alt", status="active")
    store.mark_delivered(told.id)
    store.close()
    sql(
        database,
        "INSERT INTO phones (person_id, name, token_hash, created_at, notified_until) "
        "VALUES (?, 'Alt', 'synthetic-hash', 1, 500)",
        owner.id,
    )
    # The table as it was then: the same without what follows the comment about versions.
    [(schema,)] = sql(database, "SELECT sql FROM sqlite_master WHERE name = 'routines'")
    earlier = schema.replace("TABLE routines", "TABLE earlier").split("    -- Drawn again")[0]
    names = ", ".join(row[1] for row in sql(database, "PRAGMA table_info(routines)")[:-5])
    sql(database, earlier.rstrip().removesuffix(",") + ")")
    sql(database, f"INSERT INTO earlier SELECT {names} FROM routines")  # noqa: S608
    sql(database, "DROP TABLE routines")
    sql(database, "ALTER TABLE earlier RENAME TO routines")
    assert not sql(database, "SELECT name FROM sqlite_master WHERE name LIKE '%deliver%'")

    code, report = cli("create", target, "--data-dir", data_dir)
    assert code == 0, report
    code, report = cli("restore", target, "--into", into)
    assert code == 0, report
    # There is no key yet, and the credentials are as they were. Only this user can read them.
    assert not (into / "keys").exists() and vault.inspect(into / "pebbo.sqlite3").plain == 2
    assert release(cli, into)[0] == 0
    store = Store(into / "pebbo.sqlite3")
    [found] = routine_book(store).routines()
    assert (found.status, bool(found.version)) == ("paused", True)
    assert [entry.reminder_id for entry in delivery_for(store).book.outbox(owner.id)] == [told.id]
    store.close()
    assert credentials.run("migrate", into).ok


def test_tokens_of_bodies_in_an_earlier_backup_do_not_come_back(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli
) -> None:
    """A backup of a core that stored them as it issued them, and one from between two steps."""
    Store(database).close()
    earlier_bodies(database, ["synthetic-token-1", "synthetic-token-2"])
    sql(database, f"CREATE TABLE {vault.BODY_TOKENS_TABLE} (since REAL)")
    restored_database = restored_from(cli, data_dir, target, into)
    content = b"".join(path.read_bytes() for path in into.rglob("*") if path.is_file())
    assert b"synthetic-token" not in content and ENDED.encode() not in content
    assert not sql(restored_database, "SELECT 1 FROM sqlite_master WHERE name = ?", vault.BODY_TOKENS_TABLE)
    with closing(Store(restored_database)) as store:
        assert not store.devices() and store.device_by_token("synthetic-token-1") is None


def test_a_held_step_from_before_its_routine_had_a_version_comes_back_closed(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, services: Services
) -> None:
    old = lived_in(database, services)
    origin = f"routine:{old.active.id}"
    sql(database, "UPDATE approvals SET origin = ? WHERE id = ?", origin, old.pending)
    # The table as it was before a request named the version of its routine and the voices behind it.
    sql(database, "ALTER TABLE approvals DROP COLUMN routine")
    sql(database, "ALTER TABLE approvals DROP COLUMN voices")

    store = Store(restored_from(cli, data_dir, target, into))
    found = approval_book(store).approval(old.pending)
    assert found is not None and (found.origin, found.routine) == (origin, "")
    assert (found.status, found.arguments) == ("invalid", {})
    client = local_client(create_app(store=store))
    url = f"/api/control/approvals/{old.pending}"
    assert client.post(url, json={"approve": True}).status_code == 409
    store.close()


def test_a_copy_never_takes_the_place_of_its_original_at_the_relay(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli
) -> None:
    store = Store(database)
    RelayBook(store).save("wss://relay.example.org", True, shown="")
    store.close()
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    code, said = cli("restore", target, "--into", into)[:2]
    assert code == 0 and "Removed: the relay" in str(said)
    assert release(cli, into)[0] == 0
    copy = Store(into / "pebbo.sqlite3")
    assert RelayBook(copy).setting() is None
    copy.close()


def test_every_table_of_pebbo_is_known_to_the_restore() -> None:
    """A new table must be added to the restore, and someone must decide what becomes of it."""
    source = Path(pebbo.__file__).parent
    named = {
        name
        for path in source.rglob("*.py")
        for name in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+) \(", path.read_text("utf-8"))
    }
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        restore._bring_up_to_date(db)
        known = set(restore._tables(db))
    ended = {
        "phones",
        "phone_pairings",
        "devices",
        "body_pairings",
        "peers",
        "peer_invites",
        "voiceprints",
        "voice_claims",
    }
    ended |= {"approval_grants", "served_deliveries", "handoff_people", "provider_consents", "voice_consents"}
    ended |= {"relay", "sent_messages"}
    changed = {"approvals", "approval_audit", "handoffs", "routines", "open_deliveries", "urgent_reminders"}
    changed |= {"providers", "approval_ids", "used_numbers"}
    shown = {"people", "approval_rules", "approval_homes", "mcp_servers", "calendar_sources"}
    shown |= {"compute_devices"}
    # What people told Pebbo, and what follows from it.
    kept = {"memories", "reminders", "routine_runs", "calendar_events", "delivery_settings"}
    kept |= {"delivery_steps", "briefing_offers", "handoff_ids", restored.TABLE}
    # Whom a routine names, so that a copy does not take somebody new for someone who was removed.
    kept |= {"provider_requests", "mcp_tool_names", "routine_people"}
    # The planned times that were used, so that a copy does not start a routine for one again.
    kept |= {"routine_starts"}
    kept |= {"list_entries"}
    assert known == ended | changed | shown | kept
    assert named <= known


# Failures and interruptions ----------------------------------------------------------


@pytest.mark.parametrize(
    "step",
    [
        "is_private_directory",
        "sync_directory",
        "install_keyring",
        "_new_file",
        "rename_new",
        "_check_written",
        "set_state",
    ],
)
def test_a_restore_that_fails_leaves_nothing_and_can_be_repeated(
    database: Path,
    data_dir: Path,
    target: Path,
    into: Path,
    cli: Cli,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    linked_instance(database, services)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0

    place: Any = {
        "is_private_directory": vault,
        "sync_directory": vault,
        "install_keyring": vault,
        "rename_new": backup,
        "set_state": restored,
    }.get(step, restore)
    for error in (OSError, KeyboardInterrupt, archive.ArchiveError):

        def fails(*_arguments: Any, error: type[BaseException] = error) -> None:
            raise error("synthetic")

        with monkeypatch.context() as patch:
            patch.setattr(place, step, fails)
            code, report = cli("restore", target, "--into", into)
        assert code == 1 and "Nothing was restored" in text(report) and "unfinished" not in items(report)
        assert not list(into.parent.iterdir())
    assert cli("restore", target, "--into", into)[0] == 0


def test_what_someone_else_put_into_the_new_directory_is_never_removed(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    protected_instance(database)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0

    def fails(work: Path, *_arguments: Any) -> None:
        (work / "note.txt").write_text("someone else's")
        raise OSError("synthetic")

    monkeypatch.setattr(restore, "_check_written", fails)
    code, report = cli("restore", target, "--into", into)

    assert code == 1 and items(report)["unfinished"] == "failed"
    assert not into.exists()
    [left] = into.parent.iterdir()
    assert (left / "note.txt").read_bytes() == b"someone else's"
    assert set(inside(left)) == {"note.txt", "pebbo.sqlite3"}
    assert restored.standing(left / "pebbo.sqlite3") == "held"


@pytest.mark.parametrize("name", ["settings.json", "pebbo.sqlite3-journal", "pebbo.sqlite3"])
def test_cleanup_never_owns_a_name_just_because_it_is_expected(
    database: Path,
    data_dir: Path,
    target: Path,
    into: Path,
    cli: Cli,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    linked_instance(database, services)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    before = files(data_dir), target.read_bytes()
    write = restore._new_file
    taken: list[Path] = []

    def other_writer(path: Path, *args: Any) -> None:
        if not taken:
            taken.append(path.parent / name)
            taken[0].write_bytes(b"another writer")
        write(path, *args)
        if name.endswith("-journal"):
            raise OSError("synthetic")

    monkeypatch.setattr(restore, "_new_file", other_writer)
    assert cli("restore", target, "--into", into)[0] == 1
    assert taken[0].read_bytes() == b"another writer"
    assert (files(data_dir), target.read_bytes()) == before


@pytest.mark.parametrize("name", ["settings.json", "keys/keyring.json"])
def test_cleanup_spares_a_replacement_at_a_name_it_created(
    database: Path,
    data_dir: Path,
    target: Path,
    into: Path,
    cli: Cli,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    linked_instance(database, services)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0

    def replaced(work: Path, *_args: Any) -> None:
        other = work / "another"
        other.write_bytes(b"another writer")
        other.replace(work / name)
        raise OSError("synthetic")

    monkeypatch.setattr(restore, "_check_written", replaced)
    assert cli("restore", target, "--into", into)[0] == 1
    [left] = into.parent.iterdir()
    assert (left / name).read_bytes() == b"another writer"
    assert restored.standing(left / "pebbo.sqlite3") == "held"


@pytest.mark.parametrize("stuck", ["pebbo.sqlite3", "settings.json", "keyring.json"])
def test_incomplete_cleanup_keeps_the_hold_and_contacts_nothing(
    database: Path,
    data_dir: Path,
    target: Path,
    into: Path,
    cli: Cli,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    stuck: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    linked_instance(database, services)
    changes = {"llm_base_url": services.url, "whisper_device": "cpu"}
    assert run_setup(SetupOptions(data_dir, changes=changes), {}).ok
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    unlink = Path.unlink

    def in_use(path: Path, missing_ok: bool = False) -> None:
        if path.name == stuck:
            raise PermissionError("synthetic")
        unlink(path, missing_ok=missing_ok)

    def fails(*_arguments: Any) -> None:
        raise OSError("synthetic")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", in_use)
        patch.setattr(restore, "_check_written", fails)
        code, report = cli("restore", target, "--into", into)

    [left] = into.parent.iterdir()
    assert code == 1 and left.name in message(report, "unfinished")
    assert {Path(name).name for name in inside(left)} == {stuck, "pebbo.sqlite3"}
    left = left.rename(into)  # The hold survives even without the reserved temporary name.
    with pytest.raises(restored.NotReleased):
        Store(left / "pebbo.sqlite3")
    nothing_is_contacted(left, services, monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(doctor, "_bind_problem", lambda *_: pytest.fail("port probe"))
        patch.setattr(doctor, "_model_state", lambda *_: pytest.fail("model probe"))
        assert main(["doctor", "--json", "--data-dir", str(left)]) == 1 and not services.calls
        assert items(json.loads(capsys.readouterr().out))["restore"] == "error"
    assert main(["serve", "--data-dir", str(left)]) == 2
    assert cli("review", "--data-dir", left)[0] == 1


KILLED = """
import os, sys
from pathlib import Path
from pebbo import archive, restored, vault
from pebbo.setup import restore

archive.MEMORY_KIB = 64
module, name = sys.argv[1].split(".")
setattr({"vault": vault, "restore": restore, "restored": restored}[module], name, lambda *_: os._exit(9))
restore.restore(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]))
"""


@pytest.mark.parametrize(
    "step", ["restore._new_file", "vault.install_keyring", "restore._check_written", "restored.set_state"]
)
def test_a_restore_that_was_killed_never_becomes_an_instance(
    database: Path,
    data_dir: Path,
    target: Path,
    into: Path,
    password_file: Path,
    cli: Cli,
    services: Services,
    step: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    linked_instance(database, services)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    arguments = [sys.executable, "-c", KILLED, step, str(target), str(into), str(password_file)]
    assert subprocess.run(arguments, timeout=60).returncode == 9  # noqa: S603

    assert not into.exists()
    [left] = into.parent.iterdir()
    assert left.name.endswith(".unfinished") and not vault.others_have_access(left)
    assert restored.standing(left / "pebbo.sqlite3") == "held"
    with pytest.raises(SetupError, match="unfinished"):
        run_setup(SetupOptions(left, changes={"port": "8500"}), {})
    assert "unfinished" in nothing_is_contacted(left, services, monkeypatch)
    assert main(["doctor", "--json", "--data-dir", str(left)]) == 1
    assert items(json.loads(capsys.readouterr().out)) == {"restore": "error"}
    with pytest.raises(restored.NotReleased):
        Store(left / "pebbo.sqlite3")
    for arguments_ in (("review",), ("release", "--reviewed", "0000-0000-0000")):
        code, report = cli(*arguments_, "--data-dir", left)
        assert code == 1 and "not complete" in message(report, "instance")
    assert cli("restore", target, "--into", left)[0] == 2
    assert cli("restore", target, "--into", into)[0] == 0
    if step == "restore._new_file":
        assert not list(left.iterdir())


# Held back --------------------------------------------------------------------------


def backed_up_and_restored(cli: Cli, data_dir: Path, target: Path, into: Path) -> None:
    """Both must work before a test begins. If one does not, its report says why."""
    code, report = cli("create", target, "--data-dir", data_dir)
    assert code == 0, text(report)
    code, report = cli("restore", target, "--into", into)
    assert code == 0, text(report)


@pytest.fixture
def held(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, services: Services
) -> tuple[Path, SimpleNamespace]:
    """A restored instance that nobody has released."""
    old = lived_in(database, services)
    backed_up_and_restored(cli, data_dir, target, into)
    services.calls.clear()
    return into, old


@pytest.fixture
def waiting_copy(database: Path, data_dir: Path, target: Path, into: Path, cli: Cli) -> Path:
    """A real restore with synthetic endpoints. Tests replace all clients before any probe."""
    with closing(Store(database)) as store:
        person = store.add_person("Sam", "owner")
        store.add_reminder(person.id, "During release", 150)
        store.add_reminder(person.id, "After release", 201)
        store.add_mcp_server("Test", "https://127.0.0.1:9001/mcp", "synthetic-only")
        ModelRouter(store, ComputeDevice(0, "", "", "", 0)).add("Test", "http://127.0.0.1:9002", "m")
    backed_up_and_restored(cli, data_dir, target, into)
    return into


def test_doctor_never_adopts_a_late_restore(
    waiting_copy: Path, cli: Cli, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    destination = waiting_copy.with_name("late")
    before = inside(waiting_copy)
    probes: list[str] = []
    exists = Path.exists

    def publish(path: Path) -> bool:
        present = exists(path)
        if path == destination and not present:
            backup.rename_new(waiting_copy, destination)
        return present

    def no_session(server: Any) -> None:
        if server.token:
            probes.append("integration")
        raise OSError("synthetic")

    def unavailable(url: str, _model: str) -> tuple[str, set[str]]:
        probes.append("worker" if url.endswith(":9002") else "default")
        return "unreachable", set()

    monkeypatch.setattr(doctor, "_graphics_card", lambda *_: [])
    monkeypatch.setattr(doctor, "_speech_models", lambda *_: [])
    monkeypatch.setattr(doctor, "_model_state", unavailable)
    monkeypatch.setattr(doctor, "_bind_problem", lambda *_: probes.append("port"))
    monkeypatch.setattr(mcp, "open_session", no_session)
    args = ["doctor", "--data-dir", str(destination), "--json"]
    with monkeypatch.context() as race:
        race.setattr(Path, "exists", publish)
        assert main(args) == 1
    assert inside(destination) == before and not probes
    assert items(json.loads(capsys.readouterr().out))["data_dir"] == "error"
    assert main(args) == 1 and not probes
    assert items(json.loads(capsys.readouterr().out))["restore"] == "error"
    assert release(cli, destination)[0] == 0
    assert main(args) == 1
    assert set(probes) == {"integration", "default", "worker", "port"}


def test_download_never_adopts_a_late_restore(
    waiting_copy: Path,
    cli: Cli,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    destination = waiting_copy.with_name("late")
    before = inside(waiting_copy)
    events: list[str] = []

    def speech(_config: Any) -> None:
        try:
            backup.rename_new(waiting_copy, destination)
        except FileExistsError:
            events.append("reserved")

    def speaker(_url: str, path: Path) -> None:
        events.append("speaker")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic")

    def offline(_url: str) -> set[str]:
        events.append("offline")
        raise OSError("synthetic")

    def available(_url: str, _model: str) -> bool:
        events.append("worker")
        return True

    monkeypatch.setattr("pebbo.__main__._download_speech_models", speech)
    monkeypatch.setattr("pebbo.runtime.download", speaker)
    monkeypatch.setattr(models, "listed_models", offline)
    monkeypatch.setattr(models, "model_available", available)
    status = main(["download-models", "--data-dir", str(destination)])
    assert events == ["reserved", "speaker", "offline"]
    assert status == 1 and "No Ollama" in capsys.readouterr().out
    assert inside(waiting_copy) == before and list(inside(destination).values()) == [b"synthetic"]
    assert main(["download-models", "--data-dir", str(waiting_copy)]) == 2
    assert events == ["reserved", "speaker", "offline"]
    assert release(cli, waiting_copy)[0] == 0
    monkeypatch.setattr("pebbo.__main__._download_speech_models", lambda *_: None)
    assert main(["download-models", "--data-dir", str(waiting_copy)]) == 0
    assert events[3:] == ["speaker", "offline", "worker"]


@pytest.mark.parametrize("command", ["serve", "download-models"])
def test_a_restore_winning_the_directory_stops_startup_before_any_work(
    waiting_copy: Path, monkeypatch: pytest.MonkeyPatch, command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    destination = waiting_copy.with_name("late")
    before = inside(waiting_copy)
    monkeypatch.setattr("pebbo.__main__._serve", lambda: pytest.fail("started service"))
    monkeypatch.setattr("pebbo.__main__._download_models", lambda: pytest.fail("started download"))
    args = [command, "--data-dir", str(destination)]
    with monkeypatch.context() as invalid:
        invalid.setenv("PEBBO_PORT", "invalid")
        assert main(args) == 2 and not destination.exists()
    # The name was free through the entire preflight. Only exclusive creation can settle this race.
    monkeypatch.setattr(
        "pebbo.__main__._check_configuration", lambda: backup.rename_new(waiting_copy, destination)
    )
    assert main(args) == 2 and "doctor" in capsys.readouterr().err
    assert inside(destination) == before


def test_release_dates_reminders_after_waiting_for_the_writer(
    waiting_copy: Path, cli: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = reviewed(cli, waiting_copy)
    database = waiting_copy / "pebbo.sqlite3"
    started = threading.Event()
    connect = credentials._open
    now = 100

    def observe(path: Path) -> sqlite3.Connection:
        db = connect(path)
        db.set_trace_callback(lambda statement: started.set() if statement == "BEGIN IMMEDIATE" else None)
        return db

    monkeypatch.setattr(restore, "time", SimpleNamespace(time=lambda: now))
    monkeypatch.setattr(credentials, "_open", observe)
    with closing(sqlite3.connect(database)) as other, other:
        other.execute("BEGIN IMMEDIATE")
        worker, results = background(lambda: restore.release(waiting_copy, code))
        assert started.wait(5)
        now = 200
    assert finished(worker) and results[0].ok
    assert sql(database, "SELECT released_at FROM restored_from_backup") == [(200,)]
    with closing(Store(database)) as store:
        book = delivery_for(store).book
        assert book.take_due(200) == []
        assert [entry.reminder_id for entry in book.outbox(store.people()[0].id)] == [1]
        assert [item.text for item in store.due_reminders(201)] == ["After release"]


def test_review_hides_address_paths_but_binds_the_code_to_them(waiting_copy: Path, cli: Cli) -> None:
    path = waiting_copy / "settings.json"
    names = ("llm_base_url", "public_url", "app_address")
    host = "http://127.0.0.1:9001"

    def check(part: str) -> str:
        values = dict.fromkeys(names, f"{host}/{part}/v1")
        path.write_text(json.dumps({"settings": values}), encoding="utf-8")
        status, report = cli("review", "--data-dir", waiting_copy)
        assert status == 0 and part not in text(report)
        for name in names:
            shown = message(report, f"setting-{name}")
            assert host in shown and "not shown" in shown
        return reviewed(cli, waiting_copy)

    first = check("synthetic-first")
    assert check("synthetic-second") != first
    assert cli("release", "--reviewed", first, "--data-dir", waiting_copy)[0] == 1
    assert release(cli, waiting_copy)[0] == 0


@pytest.mark.parametrize("command", ["serve", "download-models", "setup"])
def test_a_restore_arriving_during_a_command_is_not_treated_as_a_new_instance(
    held: tuple[Path, SimpleNamespace],
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    into, _old = held
    destination = into.with_name("new")
    before = inside(into)
    standing = restored.standing

    def arrives(database: Path) -> restored.Standing:
        status = standing(database)
        if not destination.exists():
            into.rename(destination)
        return status

    monkeypatch.setattr(restored, "standing", arrives)
    monkeypatch.setattr("pebbo.__main__._check_configuration", lambda: pytest.fail("path probe"))
    arguments = ["--set", "port=8300"] if command == "setup" else []
    assert main([command, "--data-dir", str(destination), *arguments]) in (1, 2)
    assert inside(destination) == before


def test_a_held_instance_cannot_start_and_contacts_nothing(
    held: tuple[Path, SimpleNamespace],
    services: Services,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    into, _old = held
    before = files(into)
    monkeypatch.setenv("PEBBO_OLLAMA_URL", services.url)
    where = ["--data-dir", str(into)]
    for arguments in (
        ["serve"],
        ["download-models"],
        ["setup", "--home-assistant-url", services.url],
        ["setup", "--download-models"],
    ):
        assert main([*arguments, *where]) == 2
        assert "backup review" in "".join(capsys.readouterr())
    monkeypatch.setenv("PEBBO_DATA_DIR", str(into))
    from pebbo.__main__ import _serve

    assert _serve() == 1 and "not released" in capsys.readouterr().err

    assert main(["doctor", "--json", *where]) == 1
    report = json.loads(capsys.readouterr().out)
    assert items(report)["restore"] == "error" and not services.calls
    assert report["items"][0]["id"] == "restore" and "backup review" in report["items"][0]["fix"]
    later = {"language_model", "port", "home_assistant", "managed_home", "speech_models", "speaker_model"}
    assert not (later | {"web_app"}) & set(items(report)) and "--download-models" not in text(report)
    assert files(into) == before


def test_a_copy_or_a_backup_of_a_held_instance_is_held_as_well(
    held: tuple[Path, SimpleNamespace], target: Path, cli: Cli
) -> None:
    into, _old = held
    copy = into.with_name("copy")
    copy.mkdir()
    (copy / "pebbo.sqlite3").write_bytes((into / "pebbo.sqlite3").read_bytes())
    with pytest.raises(restored.NotReleased):
        Store(copy / "pebbo.sqlite3")

    again = target.with_name("held.backup")
    assert cli("create", again, "--data-dir", into)[0] == 0
    assert cli("restore", again, "--into", into.with_name("second"))[0] == 0
    with pytest.raises(restored.NotReleased):
        Store(into.with_name("second") / "pebbo.sqlite3")


def test_only_the_code_of_what_is_there_now_releases_it(
    held: tuple[Path, SimpleNamespace], cli: Cli, capsys: pytest.CaptureFixture[str]
) -> None:
    into, _old = held
    database = into / "pebbo.sqlite3"

    def refused(code: str) -> None:
        before = files(into)
        status, report = cli("release", "--data-dir", into, "--reviewed", code)
        assert status == 1 and items(report) == {"review": "failed"} and files(into) == before

    for guess in ("", "yes", "y", "0000-0000-0000"):
        refused(guess)
    # Each change after the review needs a new look, also one that the review shows in the same words.
    for statement in (
        "UPDATE approval_rules SET policy = 'allow'",
        "UPDATE approval_rules SET definition = 'another tool'",
        "UPDATE mcp_servers SET url = url || '/other'",
        "INSERT INTO people (name, role, created_at) VALUES ('Eve', 'adult', 0)",
        "UPDATE compute_devices SET model = 'another'",
    ):
        code = reviewed(cli, into)
        sql(database, statement)
        refused(code)
    code = reviewed(cli, into)
    assert main(["setup", "--set", "port=8300", "--data-dir", str(into)]) == 0
    assert "backup review" in capsys.readouterr().out
    refused(code)

    code = reviewed(cli, into)
    assert reviewed(cli, into) == code  # Nothing changed.
    assert credentials.run("rotate", into).ok and reviewed(cli, into) == code  # A new key shows nothing new.
    assert cli("release", "--data-dir", into, "--reviewed", code.upper())[0] == 0
    for action in (("review",), ("release", "--reviewed", code)):
        status, report = cli(*action, "--data-dir", into)
        assert status == 0 and items(report) == {"review": "unchanged"}
    Store(database).close()


def test_the_owner_leaves_out_what_should_not_come_back(
    held: tuple[Path, SimpleNamespace], cli: Cli, tmp_path: Path
) -> None:
    into, _old = held
    before = files(into)
    for unknown in ("rule-9", "person-1", "settings", "home", "rule-1; DROP"):
        with pytest.raises(SetupError, match="Cannot leave out"):
            restore.release(into, reviewed(cli, into), ["rule-1", unknown])
        assert files(into) == before
    code, report = cli("release", "--data-dir", into, "--reviewed", reviewed(cli, into), "--without", "x")
    assert code == 2 and "Cannot leave out x" in text(report)

    named = ("rule-1", "home-1", "integration-2", "calendar-1", "computer-1", "rule-1")
    code, report = release(cli, into, *(word for name in named for word in ("--without", name)))

    assert code == 0 and [items(report)[name] for name in named] == ["changed"] * 6
    store = Store(into / "pebbo.sqlite3")
    [rule] = approval_book(store).rules()
    assert (rule.device, rule.policy) == ("Haustür", "refuse")
    [light] = store.mcp_servers()
    assert light.name == "Licht" and not mcp.is_home(store, light)
    assert calendar_book(store).sources() == []
    assert ModelRouter(store, ComputeDevice(0, "", "", "", 0)).devices()[1:] == []
    store.close()


def test_leaving_out_the_home_assistant_forgets_that_it_was_the_home(
    held: tuple[Path, SimpleNamespace], cli: Cli
) -> None:
    into, _old = held
    sql(
        into / "pebbo.sqlite3",
        "INSERT INTO mcp_tool_names SELECT 'light_on', id, 'original' FROM mcp_servers WHERE name = 'Licht'",
    )
    assert release(cli, into, "--without", "integration-1")[0] == 0
    assert sql(into / "pebbo.sqlite3", "SELECT * FROM approval_homes") == []
    assert sql(into / "pebbo.sqlite3", "SELECT * FROM mcp_tool_names") == []


def test_an_entry_left_out_hands_no_device_rule_to_the_next_one_with_its_name(
    held: tuple[Path, SimpleNamespace], cli: Cli
) -> None:
    into, _old = held
    copy = into / "pebbo.sqlite3"
    columns = "id, device, policy, domain, source, updated_at"
    rule = f"INSERT INTO approval_rules ({columns}) VALUES (?, ?, ?, ?, ?, 0)"  # noqa: S608
    sql(copy, rule, 9001, "sirene", "allow", "siren|flur", "mcp:Licht")
    sql(copy, rule, 9002, "werkbank", "allow", "siren|werkstatt", "mcp:Werkstatt")
    assert release(cli, into, "--without", "integration-1")[0] == 0

    store = Store(copy)
    store.add_mcp_server("Licht", "https://new-home.test/api/mcp/assist", "")
    sources = {rule.device: rule.source for rule in approval_book(store).rules()}
    assert (sources["sirene"], sources["werkbank"]) == ("", "mcp:Werkstatt")
    store.close()


def test_setup_cannot_change_the_address_under_a_release(
    held: tuple[Path, SimpleNamespace],
    cli: Cli,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    into, _old = held
    code = reviewed(cli, into)
    before = (into / "settings.json").read_bytes()
    pause = Pause(monkeypatch, restored, "set_state")
    worker, results = background(lambda: restore.release(into, code))
    try:
        assert pause.reached.wait(10)
        assert main(["setup", "--data-dir", str(into), "--set", f"llm_base_url={services.url}"]) == 1
        assert "release" in capsys.readouterr().out
    finally:
        pause.go_on.set()
        assert finished(worker)
    assert results[0].ok and (into / "settings.json").read_bytes() == before
    assert not (into / "settings.json.bak").exists() and not services.calls
    assert main(["setup", "--data-dir", str(into), "--set", f"llm_base_url={services.url}"]) == 0
    assert services.url in (into / "settings.json").read_text()


def test_a_file_edited_during_release_rolls_the_decisions_back(
    held: tuple[Path, SimpleNamespace],
    cli: Cli,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    into, _old = held
    code = reviewed(cli, into)
    database = into / "pebbo.sqlite3"
    before = sql(database, "SELECT * FROM approval_rules")
    pause = Pause(monkeypatch, restored, "set_state")
    worker, results = background(
        lambda: main(
            ["backup", "release", "--reviewed", code, "--data-dir", str(into), "--without", "rule-1"]
        )
    )
    try:
        assert pause.reached.wait(10)
        (into / "settings.json").write_bytes(b'{"settings":{"port":8300}}')
    finally:
        pause.go_on.set()
        assert finished(worker)
    assert results == [2] and restored.standing(database) == "held"
    assert sql(database, "SELECT * FROM approval_rules") == before
    assert cli("release", "--data-dir", into, "--reviewed", code)[0] == 1
    assert release(cli, into)[0] == 0


def test_a_release_that_fails_changes_nothing(
    held: tuple[Path, SimpleNamespace], cli: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    into, _old = held
    before, code = files(into), reviewed(cli, into)
    for error in (sqlite3.OperationalError, KeyboardInterrupt):
        with monkeypatch.context() as patch:

            def fails(*_arguments: Any, error: type[BaseException] = error) -> None:
                raise error("synthetic")

            patch.setattr(restored, "set_state", fails)
            status, _report = cli("release", "--data-dir", into, "--reviewed", code, "--without", "rule-1")
        assert status == 1 and files(into) == before
    assert cli("release", "--data-dir", into, "--reviewed", code)[0] == 0


def test_an_interrupted_change_is_named_and_undone(held: tuple[Path, SimpleNamespace], cli: Cli) -> None:
    into, _old = held
    add_many(into / "pebbo.sqlite3")
    assert credentials.run("migrate", into).ok
    code = reviewed(cli, into)
    killed("rotate", into, "values")

    status, report = cli("review", "--data-dir", into)
    assert status == 1 and "cut off" in message(report, "database")
    status, _report = cli("release", "--data-dir", into, "--reviewed", code)
    assert status == 0
    Store(into / "pebbo.sqlite3").close()


LATER = {"language_model", "port", "home_assistant", "managed_home", "speech_models", "speaker_model"}
LATER |= {"web_app"}


class Stack:
    """A managed home stack that must not be asked anything."""

    url = "http://127.0.0.1:8123"

    def _asked(self, _data_dir: Path) -> Any:
        raise AssertionError("The managed home was contacted.")

    plan = install = check = _asked


def nothing_is_contacted(directory: Path, services: Services, monkeypatch: pytest.MonkeyPatch) -> str:
    """Try everything that contacts something. Returns what the doctor says about the instance."""

    def touched(*_arguments: Any) -> Any:
        raise AssertionError("Something was contacted or looked for.")

    before = files(directory)
    services.calls.clear()
    with monkeypatch.context() as patch:
        patch.setenv("PEBBO_LLM_BASE_URL", f"{services.url}/v1")
        for name in ("_model_state", "_bind_problem"):
            patch.setattr(doctor, name, touched)
        for name in ("mismatch", "missing_whisper_files", "tts_model_downloaded", "voice_downloaded"):
            patch.setattr(speech, name, touched)
        patch.setattr("pebbo.__main__._download_models", touched)
        patch.setattr(home, "check_local", touched)
        report = doctor.run_doctor(directory, os.environ, stack=Stack())
        assert not report.ok and not report.next
        found = {item.id: item for item in report.items}
        assert not LATER & set(found) and not [name for name in found if name.startswith("integration")]
        assert "--download-models" not in report.as_text()
        assert main(["download-models", "--data-dir", str(directory)]) == 2
        for wanted in (
            SetupOptions(directory, download_models=True),
            SetupOptions(directory, download_models=True, dry_run=True),
            SetupOptions(directory, home_assistant_url=services.url),
            SetupOptions(directory, managed_home=True),
        ):
            with pytest.raises(SetupError):
                run_setup(wanted, os.environ, Stack(), touched)
    assert not services.calls and files(directory) == before
    assert report.items[0].id == "restore" and report.items[0].status == "error"
    return f"{report.items[0].message} {report.items[0].fix}"


def test_an_interrupted_held_instance_contacts_nothing_until_setup_undoes_the_change(
    held: tuple[Path, SimpleNamespace],
    cli: Cli,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    into, _old = held
    database = into / "pebbo.sqlite3"
    add_many(database)
    assert credentials.run("migrate", into).ok
    code = reviewed(cli, into)
    killed("rotate", into, "values")
    with pytest.raises(sqlite3.OperationalError):
        vault.inspect(database)

    said = nothing_is_contacted(into, services, monkeypatch)
    assert "cut off" in said and "pebbo serve" in said and "-journal" in said
    status, report = cli("review", "--data-dir", into)
    assert status == 1 and "pebbo serve" in report["items"][0]["fix"]

    # Saving settings takes the database write lock, so SQLite undoes the interrupted change first.
    settings_before = (into / "settings.json").read_bytes()
    assert main(["setup", "--set", "port=8300", "--data-dir", str(into), "--json"]) == 0
    [following] = json.loads(capsys.readouterr().out)["next"]
    assert "pebbo backup review" in following and restored.standing(database) == "held"
    (into / "settings.json").write_bytes(settings_before)

    # Even after recovery the instance still cannot start.
    assert main(["serve", "--data-dir", str(into)]) == 2
    assert "not released" in capsys.readouterr().err and not services.calls
    assert not database.with_name("pebbo.sqlite3-journal").exists()
    assert restored.standing(database) == "held" and reviewed(cli, into) == code
    assert release(cli, into)[0] == 0 and restored.standing(database) == "free"


def test_serve_recovers_before_it_looks_at_an_old_web_directory(
    held: tuple[Path, SimpleNamespace],
    services: Services,
    cli: Cli,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    into, _old = held
    old = into.parent / "missing-web"
    database = into / "pebbo.sqlite3"
    assert run_setup(SetupOptions(into, changes={"web_dist": str(old)}), {}).ok
    add_many(database)
    assert credentials.run("migrate", into).ok
    killed("rotate", into, "values")
    assert restored.standing(database) == "interrupted"
    stat_path = Path.stat
    looked: list[Path] = []

    def note(path: Path, **options: Any) -> os.stat_result:
        if path == old:
            looked.append(path)
        return stat_path(path, **options)

    monkeypatch.setattr(Path, "stat", note)
    args = ["serve", "--data-dir", str(into)]
    assert main(args) == 1
    assert "not released" in capsys.readouterr().err and restored.standing(database) == "held"
    assert main(args) == 2 and not looked and not services.calls
    assert release(cli, into)[0] == 0
    assert main(args) == 2 and looked == [old] and not services.calls


def test_an_interrupted_ordinary_instance_waits_as_well_and_recovers_by_starting(
    database: Path, data_dir: Path, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = cut_off("rotate", database)

    said = nothing_is_contacted(data_dir, services, monkeypatch)
    assert "cut off" in said and "pebbo serve" in said

    # The real command, without models and without listening.
    started: list[str] = []

    def repaired(step: str) -> Callable[..., None]:
        def run(*_arguments: Any) -> None:
            assert not database.with_name("pebbo.sqlite3-journal").exists() and not services.calls
            started.append(step)

        return run

    monkeypatch.setenv("PEBBO_LLM_BASE_URL", f"{services.url}/v1")
    monkeypatch.setenv("PEBBO_WHISPER_DEVICE", "cpu")
    monkeypatch.setattr(ModelRouter, "refresh", repaired("router"))
    monkeypatch.setattr("pebbo.voice.models.preload", repaired("models"))
    monkeypatch.setattr("pebbo.voice.ollama_setup.warm_up", lambda *_model: None)
    for module in ("models", "actions", "assistant"):
        monkeypatch.setattr(f"pebbo.voice.{module}.warm_up", lambda *_args: None)
    monkeypatch.setattr("pebbo.serving.run", lambda *_app, **_options: started.append("served"))
    assert main(["serve", "--data-dir", str(data_dir)]) == 0 and started == ["router", "models", "served"]
    assert stored(database) == before and restored.standing(database) == "free"


@pytest.mark.parametrize("why", ["damaged", "a directory", "in use", "no access"])
def test_nothing_is_contacted_while_the_database_cannot_be_read(
    database: Path, data_dir: Path, services: Services, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    protected_instance(database)
    with contextlib.ExitStack() as cleanup:
        if why == "damaged":
            database.write_bytes(b"damaged " * 200)
        elif why == "a directory":
            database.unlink()
            database.mkdir()
        elif why == "in use":
            other = cleanup.enter_context(closing(sqlite3.connect(database, isolation_level=None)))
            other.execute("BEGIN EXCLUSIVE")
            connect = sqlite3.connect
            # Without the wait of five seconds that comes with every look.
            monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{"timeout": 0.0, **k}))
        else:

            def refused(_path: Path) -> bool:
                raise PermissionError("synthetic")

            monkeypatch.setattr(restored, "_exists", refused)
        assert restored.standing(database) == "unreadable"
        if why == "in use" and sys.platform == "win32":
            monkeypatch.setitem(globals(), "files", lambda _directory: {})  # The lock covers the bytes.

        said = nothing_is_contacted(data_dir, services, monkeypatch)
    assert "cannot be read" in said and "pebbo doctor" in said and "journal" not in said


def test_a_database_that_is_free_again_is_read_again(database: Path) -> None:
    assert restored.standing(database) == "free"  # There is none yet.
    protected_instance(database)
    assert restored.standing(database) == "free"


def test_settings_that_cannot_be_read_are_named(held: tuple[Path, SimpleNamespace], cli: Cli) -> None:
    into, _old = held
    code = reviewed(cli, into)
    stored_settings = into / "settings.json"
    aside = stored_settings.read_bytes()
    stored_settings.unlink()
    stored_settings.mkdir()  # Reading it fails for every user on every system.

    for arguments in (("review",), ("release", "--reviewed", code)):
        status, report = cli(*arguments, "--data-dir", into)
        assert status == 1 and items(report) == {"settings": "failed"}
        assert "settings.json cannot be read" in message(report, "settings")
        assert (
            "still held back" in message(report, "settings") and "settings.json" in report["items"][0]["fix"]
        )
    assert restored.standing(into / "pebbo.sqlite3") == "held"

    stored_settings.rmdir()
    stored_settings.write_bytes(aside)
    assert reviewed(cli, into) == code


def moved(database: Path, url: str) -> None:
    """The light server has another address than the one the owner named as the home."""
    sql(database, "UPDATE mcp_servers SET url = ? WHERE name = 'Licht'", url)


def test_the_word_for_a_home_at_another_address_does_not_come_back(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, services: Services
) -> None:
    lived_in(database, services)
    [(named,)] = sql(database, "SELECT url FROM mcp_servers WHERE name = 'Licht'")
    moved(database, "http://192.168.1.99:8123/api/mcp")
    sql(database, "INSERT INTO approval_homes VALUES (99, 'of a server that was removed', 0)")
    source = sql(database, "SELECT * FROM approval_homes")
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    code, report = cli("restore", target, "--into", into)

    assert code == 0 and "2 server(s)" in message(report, "homes")
    copy = into / "pebbo.sqlite3"
    assert sql(copy, "SELECT * FROM approval_homes") == []
    assert sql(database, "SELECT * FROM approval_homes") == source
    code, report = cli("review", "--data-dir", into)
    assert "every device action needs the owner" in message(report, "home")
    assert release(cli, into)[0] == 0
    moved(copy, named)  # Someone enters the old address again.
    store = Store(copy)
    assert not [server.name for server in store.mcp_servers() if mcp.is_home(store, server)]
    assert len(approval_book(store).rules()) == 2
    store.close()


def test_the_release_forgets_a_home_whose_address_changed_since_the_restore(
    held: tuple[Path, SimpleNamespace], cli: Cli
) -> None:
    into, _old = held
    copy = into / "pebbo.sqlite3"
    [(named,)] = sql(copy, "SELECT url FROM mcp_servers WHERE name = 'Licht'")
    code = reviewed(cli, into)
    moved(copy, "http://192.168.1.99:8123/api/mcp")
    assert cli("release", "--data-dir", into, "--reviewed", code)[0] == 1

    status, report = cli("review", "--data-dir", into)
    assert status == 0 and items(report)["home"] == "ok" and "home-1" not in items(report)
    assert release(cli, into)[0] == 0
    assert sql(copy, "SELECT * FROM approval_homes") == []
    moved(copy, named)
    store = Store(copy)
    assert not [server.name for server in store.mcp_servers() if mcp.is_home(store, server)]
    store.close()


def test_without_its_key_a_held_instance_is_not_released(
    held: tuple[Path, SimpleNamespace], cli: Cli, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    into, _old = held
    code = reviewed(cli, into)
    (into / "keys" / "keyring.json").unlink()
    for arguments in (("review",), ("release", "--reviewed", code)):
        status, report = cli(*arguments, "--data-dir", into)
        assert status == 1 and items(report) == {"credentials": "failed"}
        assert "Restore the backup again" in report["items"][0]["fix"]

    # The control centre does not start before the release, so nothing sends the owner there.
    for words in (["doctor"], ["secrets", "migrate"], ["secrets", "rotate"]):
        assert main([*words, "--json", "--data-dir", str(into)]) == 1
        report = json.loads(capsys.readouterr().out)
        [found] = [item for item in report["items"] if item["id"] == "credentials"]
        assert "control centre" not in found["fix"] and "Restore the backup again" in found["fix"], words
    status, report = cli("create", tmp_path / "another.backup", "--data-dir", into)
    assert status == 1 and "Restore the backup again" in report["items"][0]["fix"]


def test_the_review_shows_what_matters_and_nothing_can_hide_in_it(
    held: tuple[Path, SimpleNamespace], cli: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    into, _old = held
    database = into / "pebbo.sqlite3"
    sql(database, "UPDATE mcp_servers SET name = 'Li' || char(27) || '[2Jcht' || char(8238) WHERE id = 1")
    sql(database, "UPDATE mcp_servers SET url = 'http://10.0.0.9/synthetic-hidden/path?k=v' WHERE id = 2")
    sql(database, "UPDATE mcp_servers SET allow_public = 1, enabled = 0 WHERE id = 2")
    sql(database, "UPDATE calendar_sources SET external = 1, allow_external = 1, host = 'calendar.test'")
    settings = {
        "host": "0.0.0.0",  # noqa: S104
        "llm_base_url": "http://192.168.1.30:11434/v1",
        "latitude": 47.123,
        "longitude": 8.5,
    }
    (into / "settings.json").write_text(json.dumps({"version": 1, "settings": settings}), encoding="utf-8")
    monkeypatch.setenv("PEBBO_PORT", "8400")

    code, report = cli("review", "--data-dir", into)

    assert code == 0, report
    shown = text(report)
    assert "\\u001b" not in shown and "\\u202e" not in shown and "[2Jcht" in message(report, "integration-1")
    second = message(report, "integration-2")
    assert "10.0.0.9" in second and "switched off" in second and "outside the home network" in second
    assert "synthetic-hidden" not in shown and "k=v" not in shown
    assert items(report)["calendar-1"] == "warning" and "calendar.test" in message(report, "calendar-1")
    assert "0.0.0.0" in message(report, "setting-host")  # noqa: S104
    assert items(report)["setting-llm_base_url"] == "warning"
    assert "47.123" not in shown and "latitude=<hidden>" in message(report, "settings")
    assert "PEBBO_PORT" in " ".join(report["notes"])
    # The address changed, so the entry is not the one the owner once called the home.
    sql(database, "UPDATE mcp_servers SET url = 'http://10.0.0.9/mcp' WHERE id = 1")
    _code, report = cli("review", "--data-dir", into)
    assert "home-1" not in items(report) and items(report)["home"] == "ok"

    (into / "settings.json").write_text("{", encoding="utf-8")
    code, report = cli("review", "--data-dir", into)
    assert code == 1 and items(report) == {"settings": "failed"}


@pytest.mark.parametrize(
    ("value", "is_path"),
    [
        ("vera", False),
        ("large-v3-turbo", False),
        ("distil-large-v3.5", False),
        ("/home/synthetic/voice.wav", True),
        (r"C:\Users\Synthetic\voice.wav", True),
        ("~/voice", True),
        ("../voice", True),
        ("synthetic/model", True),
        ("voice.WAV", True),
    ],
)
def test_a_model_from_the_earlier_computer_is_named_and_not_looked_for(
    held: tuple[Path, SimpleNamespace], cli: Cli, monkeypatch: pytest.MonkeyPatch, value: str, is_path: bool
) -> None:
    into, _old = held
    names = ("tts_voice", "whisper_model", "whisper_cpu_model")
    content = json.dumps({"version": 1, "settings": dict.fromkeys(names, value)})
    (into / "settings.json").write_text(content, encoding="utf-8")
    looked: list[str] = []
    for look in ("exists", "is_file", "is_dir", "open", "stat"):
        real = getattr(Path, look)

        def noted(path: Path, *arguments: Any, _real: Any = real, **options: Any) -> Any:
            looked.append(str(path))
            return _real(path, *arguments, **options)

        monkeypatch.setattr(Path, look, noted)

    code, review = cli("review", "--data-dir", into)

    assert code == 0
    for name in names:
        # A voice is a file unless Pocket TTS brings it, whatever its name looks like.
        named = is_path or (name == "tts_voice" and value != "vera")
        assert (items(review).get(f"setting-{name}") == "warning") == named
        shown = message(review, f"setting-{name}" if named else "settings")
        assert f"{name}={value}" in shown and ("has not looked for it" in shown) == named
    code, report = release(cli, into)
    notes = " ".join(report["notes"])
    assert code == 0 and ("before you download models" in notes) == (value != "vera")
    assert not [path for path in looked if value in path or Path(value).name == Path(path).name]
    assert (into / "settings.json").read_text("utf-8") == content  # The choice of a voice comes back.


# The command line --------------------------------------------------------------------


@pytest.mark.parametrize(
    "words",
    [
        "create",
        "restore FILE",
        "restore --into DIR",
        "restore FILE --into DIR --data-dir DIR",
        "verify FILE --into DIR",
        "create FILE --without rule-1",
        "review FILE",
        "review --reviewed 1",
        "review --dry-run",
        "release",
        "release --reviewed 1 --password-file FILE",
    ],
)
def test_a_command_that_makes_no_sense_does_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, words: str
) -> None:
    monkeypatch.setenv("PEBBO_DATA_DIR", str(tmp_path / "none"))
    arguments = [
        {"FILE": str(tmp_path / "file"), "DIR": str(tmp_path / "dir")}.get(word, word)
        for word in words.split()
    ]
    assert main(["backup", *arguments]) == 2
    assert "".join(capsys.readouterr()).strip() and not list(tmp_path.iterdir())


def test_there_is_nothing_to_review_in_an_ordinary_or_missing_instance(
    database: Path, data_dir: Path, cli: Cli
) -> None:
    for action in (("review",), ("release", "--reviewed", "1")):
        code, report = cli(*action, "--data-dir", data_dir)
        assert code == 1 and items(report) == {"database": "failed"} and not data_dir.exists()
    protected_instance(database)
    before = files(data_dir)
    for action in (("review",), ("release", "--reviewed", "1")):
        code, report = cli(*action, "--data-dir", data_dir)
        assert code == 0 and items(report) == {"review": "unchanged"} and files(data_dir) == before


def test_the_owner_needs_a_terminal_at_both_ends(
    held: tuple[Path, SimpleNamespace],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    into, _old = held
    for redirected in (sys.stdout, sys.stdin, None):
        monkeypatch.setattr(backup, "at_terminal", lambda stream, other=redirected: stream is not other)
        status = main(["backup", "review", "--data-dir", str(into)])
        shown = "".join(capsys.readouterr())
        assert (status == 0) == (redirected is None)
        assert ("--reviewed" in shown) == (redirected is None)
        assert ("person-1" in shown) == (redirected is None)


@pytest.mark.parametrize("option", [[], ["--json"]])
def test_a_private_review_never_goes_to_a_pipe(
    held: tuple[Path, SimpleNamespace],
    capsys: pytest.CaptureFixture[str],
    option: list[str],
) -> None:
    into, _old = held
    status = main(["backup", "review", "--data-dir", str(into), *option])
    shown = "".join(capsys.readouterr())
    assert status == 2 and "terminal" in shown
    assert "person-" not in shown and "--reviewed" not in shown


def test_restore_and_release_as_real_programs(
    database: Path, data_dir: Path, target: Path, into: Path, password_file: Path, tmp_path: Path, cli: Cli
) -> None:
    """From an empty directory and without anything set, as on a new computer."""
    protected_instance(database)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    (tmp_path / "clean").mkdir()
    environment = {name: value for name, value in os.environ.items() if not name.startswith("PEBBO_")}
    environment["PEBBO_DATA_DIR"] = str(tmp_path / "never-used")

    def program(*arguments: str | Path) -> subprocess.CompletedProcess[str]:
        words = [sys.executable, "-m", "pebbo", "backup", *map(str, arguments)]
        return subprocess.run(  # noqa: S603
            words,
            cwd=tmp_path / "clean",
            env=environment,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )

    # The real cost of the password guess of this backup is in the file format, so use its test value.
    code = "import sys; from pebbo import archive; archive.MEMORY_KIB = 64; "
    code += "from pebbo.__main__ import main; sys.exit(main(sys.argv[1:]))"
    words = [sys.executable, "-c", code, "backup", "restore", str(target), "--into", str(into)]
    words += ["--password-file", str(password_file)]
    done = subprocess.run(words, cwd=tmp_path / "clean", env=environment, capture_output=True, timeout=120)  # noqa: S603
    assert done.returncode == 0, done.stderr
    shown = program("review", "--data-dir", into)
    assert shown.returncode == 2 and "terminal" in shown.stderr and not shown.stdout
    code = reviewed(cli, into)
    assert program("release", "--data-dir", into, "--reviewed", "0000-0000-0000").returncode == 1
    assert program("release", "--data-dir", into, "--reviewed", code).returncode == 0
    Store(into / "pebbo.sqlite3").close()
    assert not list((tmp_path / "clean").iterdir()) and not (tmp_path / "never-used").exists()
