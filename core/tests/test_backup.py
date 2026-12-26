"""Encrypted backups: writing, checking and what a restore can build from one.

Every instance here is a fresh temporary directory with made-up credentials, and every service it
is linked to is a fake on 127.0.0.1. No restored instance is ever started: the tests open its store
and ask its clients to connect.
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import errno
import getpass
import hashlib
import io
import json
import os
import re
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
import zipfile
from collections.abc import Callable, Iterator
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from loguru import logger
from mcp_server import authority, trusted
from test_credentials import (
    Pause,
    background,
    cut_off,
    files,
    finished,
    key_material,
    legacy_instance,
    protected_instance,
    stored,
)

from pebbo import __version__, archive, netguard, vault
from pebbo.__main__ import main
from pebbo.approvals.storage import ApprovalBook
from pebbo.calendars.storage import calendar_book
from pebbo.calendars.sync import sync_source
from pebbo.instances.peers import Peers
from pebbo.routines.storage import RoutineBook
from pebbo.setup import backup, credentials, doctor
from pebbo.setup.report import Report, shell_path
from pebbo.store import Store
from pebbo.tools.mcp import McpTools
from pebbo.tools.registry import ToolRegistry

PASSWORD = "synthetic Passwort für Tests"  # noqa: S105 (a made-up password)
LIGHT_TOKEN, MUSIC_TOKEN = "synthetic-light-token-0001", "synthetic-music-token-0002"
LATER_TOKEN = "synthetic-later-token-0004"  # noqa: S105 (a fake token)
PEER_TOKEN = "synthetic-peer-token-0003-abcdefgh"  # noqa: S105 (a fake token)
FEED_PATH = "/private/synthetic-feed-0005/basic.ics"
SECRETS = (PASSWORD, LIGHT_TOKEN, MUSIC_TOKEN, LATER_TOKEN, PEER_TOKEN, FEED_PATH)
SETTINGS = {"version": 1, "settings": {"instance_name": "Büro", "port": 8200, "my_own_note": "kept"}}
FEED = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:synthetic-1\r\nSUMMARY:Synthetic\r\n"
    "DTSTART:20300101T100000Z\r\nDTEND:20300101T110000Z\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
)

Run = Callable[..., tuple[int, dict[str, Any]]]


@pytest.fixture(autouse=True)
def clean_process(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Commands change the environment and install the guard for their whole process."""
    before = dict(os.environ)
    for name in [name for name in os.environ if name.startswith("PEBBO_")]:
        del os.environ[name]
    os.environ["PEBBO_DATA_DIR"] = str(tmp_path / "unused")
    # The real cost of a password guess is tested once, in the test of the file format.
    monkeypatch.setattr(archive, "MEMORY_KIB", 64)
    yield
    os.environ.clear()
    os.environ.update(before)
    netguard.uninstall()
    logger.remove()


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    return tmp_path / "Pebbo Büro"


@pytest.fixture
def database(data_dir: Path) -> Path:
    return data_dir / "pebbo.sqlite3"


@pytest.fixture
def target(tmp_path: Path) -> Path:
    (tmp_path / "usb").mkdir()
    return tmp_path / "usb" / "pebbo.backup"


@pytest.fixture
def password_file(tmp_path: Path) -> Path:
    path = tmp_path / "password.txt"
    path.write_text(PASSWORD + "\n", encoding="utf-8")
    return path


@pytest.fixture
def run(data_dir: Path, target: Path, password_file: Path, capsys: pytest.CaptureFixture[str]) -> Run:
    """Run ``pebbo backup``. Its output never contains a password, a credential or a key."""

    def command(action: str, *options: str, file: Path = target) -> tuple[int, dict[str, Any]]:
        arguments = ["backup", action, str(file), "--password-file", str(password_file)]
        code = main([*arguments, *options, "--json", "--data-dir", str(data_dir)])
        captured = capsys.readouterr()
        shown = captured.out + captured.err
        assert not [secret for secret in (*SECRETS, *key_material(data_dir)) if secret in shown]
        return code, json.loads(captured.out)

    return command


class Services:
    """The fakes an instance is linked to. They remember who called with which token."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        calls = self.calls

        class Handler(BaseHTTPRequestHandler):
            def _answer(self, status: int, body: bytes) -> None:
                calls.append((self.path, self.headers.get("Authorization", "").removeprefix("Bearer ")))
                request = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path == "/api/peer/v2/handoff":
                    body = json.dumps(
                        {"status": "received", "delivery": json.loads(request)["delivery"]}
                    ).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                self._answer(200, FEED.encode()) if self.path == FEED_PATH else self._answer(404, b"")

            def do_POST(self) -> None:
                peer = self.path == "/api/peer/v2/handoff"
                # An integration only has to see the token. Its tools are tested in test_mcp.py.
                self._answer(200 if peer else 403, b"")

            def log_message(self, *_arguments: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        # The same services for the integrations, which send their token over HTTPS only.
        self._secure = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._secure.socket = (
            authority().server("127.0.0.1").wrap_socket(self._secure.socket, server_side=True)
        )
        self.secure_url = f"https://127.0.0.1:{self._secure.server_address[1]}"
        for server in (self._server, self._secure):
            threading.Thread(target=server.serve_forever, daemon=True).start()

    def close(self) -> None:
        for server in (self._server, self._secure):
            server.shutdown()
            server.server_close()

    def used_by(self, database: Path) -> dict[str, str]:
        """Let an instance use everything it is linked to. Returns which token arrived where."""
        self.calls.clear()
        store = Store(database)
        try:
            tools = McpTools(store, ToolRegistry())
            for server in store.mcp_servers():
                asyncio.run(tools.refresh_server(server.id))
            [source] = calendar_book(store).sources()
            assert sync_source(store, source) == 1
            peers = Peers(store, "Zuhause", self.url)
            assert peers.decide(peers.prepare("Alex", "synthetic handoff").id, True).status == "sent"
        finally:
            store.close()
        return dict(self.calls)


@pytest.fixture
def services() -> Iterator[Services]:
    running = Services()
    with trusted():
        yield running
    running.close()


LINKED = {
    "/light/mcp": LIGHT_TOKEN,
    "/music/mcp": MUSIC_TOKEN,
    FEED_PATH: "",
    "/api/peer/v2/handoff": PEER_TOKEN,
}


def linked_instance(database: Path, services: Services) -> None:
    """An instance with people, settings and a credential for each kind of service."""
    store = Store(database)
    alex = store.add_person("Alex", "owner")
    store.add_memory(alex.id, "fact", "Trinkt Kaffee ohne Zucker.")
    store.add_mcp_server("Licht", f"{services.secure_url}/light/mcp", LIGHT_TOKEN)
    store.add_mcp_server("Musik", f"{services.secure_url}/music/mcp", MUSIC_TOKEN)
    calendar_book(store).add_source(None, "Familie", services.url + FEED_PATH, "127.0.0.1", external=False)
    peers = Peers(store, "Zuhause", services.url)
    peers.accept(peers.invite(), "Büro", services.url, PEER_TOKEN)
    store.close()
    (database.parent / "settings.json").write_text(json.dumps(SETTINGS), encoding="utf-8")


def rebuilt(contents: archive.Contents, directory: Path) -> Path:
    """The files of a backup exactly as they are, in a new directory. See also test_restore.py."""
    directory.mkdir(mode=0o700)
    if contents.keyring is not None:
        vault.install_keyring(directory / "keys", contents.keyring)
    if contents.settings is not None:
        (directory / "settings.json").write_bytes(contents.settings)
    database = directory / "pebbo.sqlite3"
    handle = os.open(database, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(handle, "wb") as file:
        file.write(contents.database)
    return database


def items(report: dict[str, Any]) -> dict[str, str]:
    return {item["id"]: item["status"] for item in report["items"]}


def text(report: dict[str, Any]) -> str:
    return json.dumps(report)


# Writing and rebuilding ------------------------------------------------------------


def test_backups_from_before_and_after_a_key_change_each_rebuild_a_working_instance(
    database: Path, data_dir: Path, target: Path, tmp_path: Path, run: Run, services: Services
) -> None:
    linked_instance(database, services)
    before, after = target, target.with_name("after.backup")

    code, report = run("create")
    assert code == 0 and items(report) == {"backup": "created", "credentials": "ok", "settings": "ok"}
    assert credentials.run("rotate", data_dir).ok
    assert run("create", file=after)[0] == 0

    old, new = archive.read(before, PASSWORD), archive.read(after, PASSWORD)
    assert old.keyring and new.keyring
    assert (len(json.loads(old.keyring)["keys"]), len(json.loads(new.keyring)["keys"])) == (1, 2)
    for name, contents in (("one", old), ("two", new)):
        restored = rebuilt(contents, tmp_path / name)

        assert vault.inspect(restored) == vault.Protection("ready", current=4)  # Also not readable by others.
        assert services.used_by(restored) == LINKED
        assert json.loads((restored.parent / "settings.json").read_text("utf-8")) == SETTINGS
        store = Store(restored)
        [alex] = store.people()
        assert [memory.text for memory in store.memories(alex.id)] == ["Trinkt Kaffee ohne Zucker."]
        store.close()
        if sys.platform != "win32":
            modes = [stat.S_IMODE(path.stat().st_mode) for path in (restored, restored.parent / "keys")]
            assert modes == [0o600, 0o700]
    assert vault.inspect(database) == vault.Protection("ready", current=4)


def test_a_routine_comes_back_as_itself_but_with_a_version_nobody_was_shown(
    database: Path, target: Path, tmp_path: Path, run: Run
) -> None:
    protected_instance(database)
    store = Store(database)
    [alex] = store.people()
    book, approvals = RoutineBook(store), ApprovalBook(store)
    draft = book.add(
        alex.id, "Licht", "Licht aus", {"type": "time"}, [], [], cooldown_minutes=0, daily_limit=5
    )
    shown = approvals.approve_routine(draft, {"synthetic-digest"}, alex.id, time.time())
    assert shown is not None and shown.status == "active"
    assert run("create")[0] == 0  # While the core has the database open.
    assert book.set_status(shown, "paused") is not None
    store.close()

    with closing(archive.open_database(archive.read(target, PASSWORD).database)) as db:
        stored = db.execute("SELECT version, uid, changed_at, status FROM routines").fetchall()
        assert [tuple(row) for row in stored] == [(shown.version, shown.uid, shown.changed_at, "active")]
    restored = Store(rebuilt(archive.read(target, PASSWORD), tmp_path / "restored"))
    try:
        book, approvals = RoutineBook(restored), ApprovalBook(restored)
        [routine] = book.routines()
        assert (routine.uid, routine.changed_at, routine.status) == (shown.uid, shown.changed_at, "active")
        # What someone saw before the restore decides nothing any more.
        assert routine.version != shown.version and book.set_status(shown, "paused") is None
        # The approval comes along in the file. Restoring removes it, see test_restore.py.
        assert approvals.granted(routine.id, alex.id) == {"synthetic-digest"}
    finally:
        restored.close()


def test_a_backup_changes_nothing_in_the_instance_and_leaves_nothing_unencrypted(
    database: Path,
    data_dir: Path,
    target: Path,
    tmp_path: Path,
    run: Run,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    linked_instance(database, services)
    (data_dir / "models").mkdir()
    (data_dir / "models" / "speaker.onnx").write_bytes(b"synthetic model")
    (data_dir / "private-note.txt").write_text("not part of Pebbo", encoding="utf-8")
    on_disk = files(data_dir)
    (tmp_path / "temporary").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temporary"))

    code, preview = run("create", "--dry-run")
    assert code == 0 and items(preview) == {"backup": "planned"} and not target.exists()
    assert run("create")[0] == 0 and run("verify")[0] == 0

    assert files(data_dir) == on_disk
    assert list(target.parent.iterdir()) == [target] and not list((tmp_path / "temporary").iterdir())
    document = target.read_bytes()
    assert not [secret for secret in SECRETS if secret.encode() in document]
    if sys.platform != "win32":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
    # Only the parts a backup names, never whatever else lies in the directory.
    contents = archive.read(target, PASSWORD)
    assert contents.settings == (data_dir / "settings.json").read_bytes()
    assert contents.keyring == (data_dir / "keys" / "keyring.json").read_bytes()
    for secret in (LIGHT_TOKEN, "Kaffee", json.loads(contents.keyring)["keys"][0]["key"]):
        assert secret not in repr(contents)


def test_the_file_is_what_the_documentation_describes(
    database: Path, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Opens a backup with the cryptography library alone, as docs/backup.md explains it."""
    monkeypatch.undo()  # With the real cost.
    protected_instance(database)
    report = backup.create(database.parent, target, {}, _file(target.parent.parent, PASSWORD))
    assert report.ok

    magic, salt, checksum, token = target.read_bytes().splitlines()
    assert magic == b"pebbo-backup-1" and checksum == hashlib.sha256(salt + token).hexdigest().encode()
    derive = Argon2id(
        salt=base64.urlsafe_b64decode(salt), length=32, iterations=3, lanes=4, memory_cost=262144
    )
    key = base64.urlsafe_b64encode(derive.derive(PASSWORD.encode("utf-8")))
    with zipfile.ZipFile(io.BytesIO(Fernet(key).decrypt(token))) as inner:
        assert set(inner.namelist()) == {"manifest.json", "pebbo.sqlite3", "keyring.json"}
        assert json.loads(inner.read("manifest.json"))["pebbo"] == __version__


def _file(directory: Path, password: str) -> Path:
    path = directory / "typed.txt"
    path.write_text(password, encoding="utf-8")
    return path


def test_the_same_password_opens_a_backup_however_its_letters_are_composed(
    database: Path, target: Path
) -> None:
    protected_instance(database)
    assert backup.create(database.parent, target, {}, _file(target.parent.parent, PASSWORD)).ok

    assert "ü" in PASSWORD
    assert archive.read(target, PASSWORD.replace("ü", "u\u0308")).sealed == 3


def test_a_fresh_instance_without_key_or_settings_has_a_backup_too(
    database: Path, data_dir: Path, target: Path, tmp_path: Path, run: Run
) -> None:
    Store(database).close()

    assert run("create")[0] == 0

    contents = archive.read(target, PASSWORD)
    assert contents.keyring is None and contents.settings is None
    assert Store(rebuilt(contents, tmp_path / "new")).people() == []
    assert not (data_dir / "keys").exists()


def test_a_database_with_a_write_ahead_log_is_backed_up_with_what_is_in_the_log(
    database: Path, target: Path, run: Run
) -> None:
    protected_instance(database)
    with closing(sqlite3.connect(database)) as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("INSERT INTO people (name, role, created_at) VALUES ('Sara', 'adult', 0)")
        db.commit()
        assert run("create")[0] == 0

    with closing(archive.open_database(archive.read(target, PASSWORD).database)) as copy:
        assert copy.execute("SELECT name FROM people ORDER BY id").fetchall() == [("Alex",), ("Sara",)]


def test_credentials_from_before_encryption_are_backed_up_and_pointed_out(
    database: Path, target: Path, run: Run
) -> None:
    legacy_instance(database)

    code, report = run("create")

    assert code == 0 and "secrets migrate" in text(report)
    contents = archive.read(target, PASSWORD)
    assert (contents.sealed, contents.plain, contents.keyring) == (0, 3, None)
    assert b"synthetic-integration-token" not in target.read_bytes()


def test_settings_that_do_not_work_are_kept_and_reported(
    database: Path, data_dir: Path, target: Path, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    protected_instance(database)
    unusable = b'{"version": 1, "settings": {"timezone": "Mars/Olympus"}}'
    (data_dir / "settings.json").write_bytes(unusable)
    monkeypatch.setenv("PEBBO_PORT", "8300")
    monkeypatch.setenv("PEBBO_LOG_TRANSCRIPTS", "0")

    code, report = run("create")

    assert code == 0 and items(report)["settings"] == "warning" and "Mars" not in text(report)
    assert "8300" not in text(report) and "PEBBO_LOG_TRANSCRIPTS" not in text(report)
    assert "PEBBO_PORT" in text(report)  # Not in the backup, so the owner has to know.
    assert archive.read(target, PASSWORD).settings == unusable


def damage_a_memory(database: Path) -> None:
    """Break a page of the file that holds memories only. The credentials can still be read."""
    store = Store(database)
    for number in range(200):
        store.add_memory(None, "fact", f"synthetic memory {number} " + "x" * 200)
    store.close()
    with closing(sqlite3.connect(database)) as db:
        [(root, size)] = db.execute(
            "SELECT rootpage, page_size FROM sqlite_master, pragma_page_size WHERE name = 'memories'"
        ).fetchall()
    with database.open("r+b") as file:
        file.seek((root - 1) * size)
        file.write(b"\xff" * 64)


@pytest.mark.parametrize("problem", ["damaged page", "not Pebbo's"])
def test_a_damaged_instance_is_not_reported_as_a_damaged_backup(
    database: Path, data_dir: Path, target: Path, run: Run, problem: str
) -> None:
    protected_instance(database)
    assert run("create")[0] == 0
    if problem == "damaged page":
        damage_a_memory(database)
        assert vault.inspect(database) == vault.Protection("ready", current=3)
        [diagnosis] = doctor._database(database, data_dir)
        assert diagnosis.status == "error" and "damaged" in diagnosis.message
    else:
        database.unlink()
        with closing(sqlite3.connect(database)) as db:
            db.execute("CREATE TABLE notes (id INTEGER)")
    on_disk = files(data_dir)

    for options in ((), ("--dry-run",)):
        code, report = run("create", *options, file=target.with_name("second"))
        assert code == 1 and items(report) == {"database": "failed"}
        assert "database of this instance" in text(report) and "doctor" in report["items"][0]["fix"]
        assert report["notes"] == report["next"] == []

    assert files(data_dir) == on_disk and list(target.parent.iterdir()) == [target]
    assert run("verify")[0] == 0  # The earlier backup is not affected.


# While something else changes the instance ----------------------------------------------


def test_a_backup_waits_for_a_key_change_and_holds_its_result(
    database: Path, data_dir: Path, target: Path, password_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    protected_instance(database)
    pause = Pause(monkeypatch, vault, "replace_keyring")

    rotation, rotated = background(lambda: credentials.run("rotate", data_dir))
    assert pause.reached.wait(30)
    copying, made = background(lambda: backup.create(data_dir, target, {}, password_file))
    copying.join(0.5)
    assert copying.is_alive() and not target.exists()
    pause.go_on.set()

    assert finished(rotation, copying) and rotated[0].ok and made[0].ok
    contents = archive.read(target, PASSWORD)
    assert contents.keyring == (data_dir / "keys" / "keyring.json").read_bytes()
    assert contents.sealed == 3
    # Everything in the database is in the backup, except the triggers of the voice consent.
    with closing(archive.open_database(database.read_bytes())) as live:
        everything = list(live.iterdump())
    with closing(archive.open_database(contents.database)) as copy:
        kept = list(copy.iterdump())
    left_out = [line for line in everything if line.startswith("CREATE TRIGGER voice_switched_")]
    assert len(left_out) == 2 and kept == [line for line in everything if line not in left_out]


def test_a_running_core_stores_a_credential_completely_before_or_after_the_backup(
    database: Path, data_dir: Path, target: Path, password_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    protected_instance(database)
    store = Store(database)
    pause = Pause(monkeypatch, vault, "export_keyring")  # The database was read, the key not yet.

    copying, made = background(lambda: backup.create(data_dir, target, {}, password_file))
    assert pause.reached.wait(30)
    assert len(store.mcp_servers()) == 2  # Reading goes on.
    adding, _added = background(lambda: store.add_mcp_server("Neu", "https://127.0.0.1:9", LATER_TOKEN))
    adding.join(0.5)
    assert adding.is_alive()
    pause.go_on.set()

    assert finished(copying, adding) and made[0].ok
    assert archive.read(target, PASSWORD).sealed == 3 and len(store.mcp_servers()) == 3
    later = target.with_name("later.backup")
    assert backup.create(data_dir, later, {}, password_file).ok
    assert archive.read(later, PASSWORD).sealed == 4
    store.close()


def test_a_backup_after_a_key_change_that_stopped_halfway_is_complete_and_says_so(
    database: Path,
    target: Path,
    tmp_path: Path,
    run: Run,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    linked_instance(database, services)

    def disk_full(*_arguments: Any) -> int:
        raise sqlite3.OperationalError("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(credentials, "_reseal", disk_full)
        assert not credentials.run("rotate", database.parent).ok
    assert vault.inspect(database) == vault.Protection("ready", retired=4)

    with monkeypatch.context() as broken:
        broken.setattr(backup, "_give_name", disk_full)
        code, report = run("create")
    assert code == 1 and report["notes"] == []  # Nothing about a backup that does not exist.

    code, report = run("create")

    assert code == 0 and "secrets rotate" in text(report)
    restored = rebuilt(archive.read(target, PASSWORD), tmp_path / "new")
    assert services.used_by(restored) == LINKED
    assert credentials.run("rotate", restored.parent).ok  # The change can be finished there as well.
    assert vault.inspect(restored) == vault.Protection("ready", current=4)


def test_a_database_that_stays_locked_or_was_cut_off_gives_no_wrong_backup(
    database: Path, data_dir: Path, target: Path, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = cut_off("rotate", database)
    on_disk = files(data_dir)
    code, preview = run("create", "--dry-run")
    assert code == 1 and "interrupted" in text(preview) and files(data_dir) == on_disk

    monkeypatch.setattr(credentials, "WAIT_SECONDS", 0.2)
    with closing(sqlite3.connect(database, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")  # Also undoes the change that was cut off.
        code, report = run("create")
        other.execute("ROLLBACK")
    assert code == 1 and "Stop Pebbo" in text(report) and not list(target.parent.iterdir())

    assert run("create")[0] == 0
    with closing(archive.open_database(archive.read(target, PASSWORD).database)) as copy:
        assert [value for *_place, value in vault.stored_secrets(copy)] == before == stored(database)


def test_an_instance_that_may_only_be_read_is_backed_up_unless_a_change_was_cut_off(
    database: Path, data_dir: Path, target: Path, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    writable = credentials._open
    monkeypatch.setattr(credentials, "_open", lambda path: _read_only(writable(path)))
    protected_instance(database)
    assert run("create")[0] == 0 and archive.read(target, PASSWORD).sealed == 3

    database.unlink()
    (data_dir / "keys" / "keyring.json").unlink()
    with monkeypatch.context() as other_user:
        other_user.setattr(credentials, "_open", writable)
        cut_off("rotate", database)
    monkeypatch.setattr(credentials, "_open", lambda path: vault.read_only(path))
    code, report = run("create", file=target.with_name("second"))
    # Undoing that change needs write access. This was no preview, so the report must not say so.
    assert code == 1 and "interrupted" in text(report) and "preview" not in text(report)


def _read_only(db: sqlite3.Connection) -> sqlite3.Connection:
    """What SQLite does with a file that the user may only read. Works for administrators too."""
    [(_number, _name, path)] = db.execute("PRAGMA database_list").fetchall()
    db.close()
    return sqlite3.connect(f"{Path(path).as_uri()}?mode=ro", uri=True, isolation_level=None)


# Keys, passwords and damaged files -------------------------------------------------------


@pytest.mark.parametrize("problem", ["missing", "wrong", "damaged"])
def test_an_instance_without_its_key_gets_no_backup_that_looks_complete(
    database: Path, data_dir: Path, target: Path, tmp_path: Path, run: Run, problem: str
) -> None:
    protected_instance(database)
    key_file = data_dir / "keys" / "keyring.json"
    if problem == "missing":
        key_file.unlink()
    elif problem == "damaged":
        key_file.write_bytes(b"{")
    else:
        protected_instance(tmp_path / "other" / "pebbo.sqlite3")
        key_file.write_bytes((tmp_path / "other" / "keys" / "keyring.json").read_bytes())
    on_disk = files(data_dir)

    for options in ((), ("--dry-run",)):
        code, report = run("create", *options)
        assert code == 1 and items(report) == {"credentials": "failed"}
        assert "Restore" in report["items"][0]["fix"]
    assert files(data_dir) == on_disk and not list(target.parent.iterdir())


def _archive_with(**changes: bytes | None) -> bytes:
    """A genuine backup file whose inner parts were chosen freely."""
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE people (id INTEGER)")
        parts: dict[str, bytes | None] = {
            "manifest.json": b'{"pebbo": "0.1.0", "created_at": 0}',
            "pebbo.sqlite3": db.serialize(),
        }
    parts.update({name.replace("__", "."): content for name, content in changes.items()})
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as inner:
        for name, content in parts.items():
            if content is not None:
                inner.writestr(name, content)
    return _sealed(packed.getvalue())


def _sealed(content: bytes) -> bytes:
    salt = os.urandom(16)
    encoded, token = base64.urlsafe_b64encode(salt), Fernet(archive._key(PASSWORD, salt)).encrypt(content)
    return b"\n".join((b"pebbo-backup-1", encoded, archive._checksum(encoded, token), token, b""))


def _foreign_credential() -> bytes:
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE people (id INTEGER)")
        db.execute("CREATE TABLE mcp_servers (token TEXT)")
        db.execute("INSERT INTO mcp_servers VALUES (?)", (vault.Keyring.generate().seal(LIGHT_TOKEN),))
        return db.serialize()


def test_only_a_complete_backup_of_a_known_kind_can_be_read() -> None:
    assert archive.unpack(_archive_with(), PASSWORD).pebbo == "0.1.0"
    good = _archive_with()
    magic, salt, _checksum, token, _end = good.split(b"\n")
    cases: list[tuple[bytes, type[Exception]]] = [
        (b"", archive.ArchiveError),
        (b"SQLite format 3\x00", archive.ArchiveError),
        (good.replace(magic, b"pebbo-backup-2"), archive.Unsupported),
        (good.replace(magic, b"pebbo-backup-x"), archive.Damaged),
        (good[:-1], archive.Damaged),
        (good[: len(good) // 2], archive.Damaged),
        (good + b"more", archive.Damaged),
        (good.replace(salt, salt[::-1]), archive.Damaged),
        (good.replace(token, token[:50] + b"AAAA" + token[54:]), archive.Damaged),
        (b"\n".join((magic, b"AAAA", archive._checksum(b"AAAA", token), token, b"")), archive.Damaged),
        (_sealed(b"no archive"), archive.Damaged),
        (_archive_with(manifest__json=None), archive.Damaged),
        (_archive_with(manifest__json=b"[]"), archive.Damaged),
        (_archive_with(pebbo__sqlite3=None), archive.Damaged),
        (_archive_with(pebbo__sqlite3=b"damaged " * 200), archive.Damaged),
        (_archive_with(tools__zip=b"from a newer version"), archive.Unsupported),
        (_archive_with(**{"../../outside.txt": b"x"}), archive.Unsupported),
        (_archive_with(keyring__json=b"{"), vault.KeyDamaged),
        (_archive_with(pebbo__sqlite3=_foreign_credential()), vault.KeyMissing),
        (
            _archive_with(
                pebbo__sqlite3=_foreign_credential(), keyring__json=vault.Keyring.generate().document()
            ),
            vault.WrongKey,
        ),
    ]
    for number, (document, expected) in enumerate(cases):
        with pytest.raises(expected) as error:
            archive.unpack(document, PASSWORD)
        assert LIGHT_TOKEN not in str(error.value) and type(error.value) is expected, number
    with pytest.raises(archive.WrongPassword):
        archive.unpack(good, PASSWORD + "x")


@pytest.mark.parametrize(
    "manifest",
    [
        *(
            f'{{"pebbo": "0.1.0", "created_at": {time}}}'
            for time in ("NaN", "Infinity", "-1", "1e300", "9" * 400)
        ),
        '{"pebbo": "0.1.0", "created_at": "soon"}',
        '{"pebbo": 1, "created_at": 0}',
        '{"pebbo": "\\u001b[2J", "created_at": 0}',
        "[" * 100_000,
    ],
)
def test_impossible_details_in_a_backup_are_damage_and_not_a_crash(
    target: Path, run: Run, manifest: str
) -> None:
    target.write_bytes(_archive_with(manifest__json=manifest.encode()))

    code, report = run("verify")

    assert code == 1 and report["items"][0]["message"] == str(archive.Damaged())


def test_a_clock_that_shows_an_impossible_date_is_named(
    database: Path, target: Path, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    protected_instance(database)
    monkeypatch.setattr(time, "time", lambda: -5.0)

    for options in ((), ("--dry-run",)):
        code, report = run("create", *options)
        assert code == 1 and "clock" in text(report) and not target.exists()


def test_a_file_full_of_line_ends_takes_no_more_memory_than_its_size() -> None:
    document = b"pebbo-backup-1\n" + b"\n" * 5_000_000
    tracemalloc.start()
    try:
        with pytest.raises(archive.Damaged):
            archive.unpack(document, PASSWORD)
        assert tracemalloc.get_traced_memory()[1] < 2 * len(document)
    finally:
        tracemalloc.stop()


def test_verify_tells_a_wrong_password_from_a_damaged_file_and_changes_nothing(
    database: Path, data_dir: Path, target: Path, password_file: Path, run: Run
) -> None:
    protected_instance(database)
    assert run("create")[0] == 0
    on_disk, document = files(data_dir), target.read_bytes()

    code, report = run("verify")
    assert code == 0 and items(report)["backup"] == "ok" and __version__ in text(report)

    password_file.write_text("another synthetic password", encoding="utf-8")
    code, report = run("verify")
    assert code == 1 and "password does not open" in text(report)

    password_file.write_text(PASSWORD, encoding="utf-8")
    target.write_bytes(document[:-100])
    code, report = run("verify")
    assert code == 1 and "damaged" in text(report) and target.read_bytes() == document[:-100]

    code, report = run("verify", file=target.with_name("missing"))
    assert code == 1 and "no backup file" in text(report)
    assert files(data_dir) == on_disk and list(target.parent.iterdir()) == [target]


def test_too_much_content_is_refused_before_it_is_read(
    database: Path, target: Path, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    protected_instance(database)
    assert run("create")[0] == 0
    monkeypatch.setattr(archive, "MAX_CONTENT", 1000)

    for options in ((), ("--dry-run",)):
        code, report = run("create", *options, file=target.with_name("second"))
        assert code == 1 and "too large" in text(report) and "planned" not in text(report)
    assert list(target.parent.iterdir()) == [target]
    with pytest.raises(archive.Damaged):
        archive.read(target, PASSWORD)
    monkeypatch.setattr(archive, "MAX_FILE", 1000)
    with pytest.raises(archive.ArchiveError, match="too large"):
        archive.read(target, PASSWORD)


# Where a backup may go ---------------------------------------------------------------


def test_a_backup_never_replaces_a_file_and_stays_out_of_the_data_directory(
    database: Path, data_dir: Path, target: Path, run: Run
) -> None:
    protected_instance(database)
    target.write_bytes(b"earlier backup")
    refused = [
        target,
        target.parent,
        data_dir / "own.backup",
        data_dir / "keys" / "own.backup",
        target.parent / ".." / data_dir.name / "own.backup",
        target.parent / "missing" / "own.backup",
        target / "own.backup",
    ]
    if sys.platform == "win32":
        refused.append(target.with_name("hidden.txt:stream"))
    on_disk = files(data_dir)

    for file in refused:
        code, report = run("create", file=file)
        assert code == 2 and not report["ok"] and report["errors"], file

    assert target.read_bytes() == b"earlier backup" and list(target.parent.iterdir()) == [target]
    assert files(data_dir) == on_disk


def _link(link: Path, goal: Path) -> None:
    try:
        link.symlink_to(goal, target_is_directory=goal.is_dir())
    except OSError:  # Windows without developer mode. A junction needs no right, but is for directories.
        if sys.platform != "win32" or not goal.is_dir():
            pytest.skip("This computer does not allow symbolic links")
        import _winapi

        _winapi.CreateJunction(str(goal), str(link))


def test_a_link_leads_neither_into_the_data_directory_nor_out_of_it(
    database: Path, data_dir: Path, target: Path, tmp_path: Path, run: Run
) -> None:
    protected_instance(database)
    _link(tmp_path / "shortcut", data_dir)
    assert run("create", file=tmp_path / "shortcut" / "own.backup")[0] == 2

    (data_dir / "keys").rename(tmp_path / "elsewhere")
    _link(data_dir / "keys", tmp_path / "elsewhere")
    code, report = run("create")
    assert code == 1 and "is a link" in text(report) and not target.exists()


def test_a_linked_settings_file_or_target_is_refused(
    database: Path, data_dir: Path, target: Path, tmp_path: Path, run: Run
) -> None:
    protected_instance(database)
    outside = tmp_path / "outside.json"
    _link(target, outside)  # Leads to a file that does not exist yet.
    assert run("create")[0] == 2 and not outside.exists()

    outside.write_text('{"settings": {}}', encoding="utf-8")
    _link(data_dir / "settings.json", outside)
    code, report = run("create", file=target.with_name("second"))
    assert code == 1 and "is a link" in text(report)


def test_a_name_that_is_taken_while_the_backup_is_written_is_left_alone(
    database: Path, target: Path, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    protected_instance(database)
    read = archive.read

    def taken(path: Path, password: str) -> archive.Contents:
        target.write_bytes(b"someone else was faster")
        return read(path, password)

    monkeypatch.setattr(archive, "read", taken)
    code, _report = run("create")

    assert code == 1 and target.read_bytes() == b"someone else was faster"
    assert list(target.parent.iterdir()) == [target]


@pytest.mark.parametrize("removable", [True, False])
@pytest.mark.parametrize("error", [KeyboardInterrupt(), OSError("disk full")])
@pytest.mark.parametrize("step", [(os, "fsync"), (backup, "_give_name")], ids=["writing", "naming"])
def test_a_backup_that_fails_or_is_stopped_is_removed_or_named(
    database: Path, target: Path, run: Run, error: BaseException, removable: bool, step: tuple[Any, str]
) -> None:
    protected_instance(database)

    def fail(*_arguments: Any) -> None:
        raise error

    def refuse(*_arguments: Any, **_options: Any) -> None:
        raise PermissionError

    with pytest.MonkeyPatch.context() as broken:
        broken.setattr(*step, fail)
        if not removable:
            broken.setattr(Path, "unlink", refuse)
        code, report = run("create")

    left = list(target.parent.iterdir())
    assert code == 1 and "No backup was made" in text(report) and bool(left) != removable
    assert all(path.name in text(report) for path in left)
    assert run("create", file=target.with_name("again"))[0] == 0


def _renameat2(_from: int, source: bytes, _to: int, goal: bytes, flags: int) -> int:
    """A stand-in for the function of Linux: with the flag 1 it renames, but never replaces."""
    assert flags == 1
    if os.path.lexists(os.fsdecode(goal)):
        ctypes.set_errno(errno.EEXIST)
        return -1
    try:
        os.rename(os.fsdecode(source), os.fsdecode(goal))
    except OSError as error:
        ctypes.set_errno(error.errno or errno.EIO)
        return -1
    return 0


@pytest.fixture(params=["link", "renameat2", *(["windows"] if sys.platform == "win32" else [])])
def way(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Every way a backup gets its name. On Windows the two of Linux run as well, one with a stand-in."""
    chosen = str(request.param)
    if chosen != "windows":
        monkeypatch.setattr(backup, "_give_name", backup._link)
    if chosen == "renameat2":
        link = os.link

        def no_links(source: Path, goal: Path) -> None:
            if Path(source).name.endswith(".unfinished"):
                raise PermissionError(errno.EPERM, "synthetic")
            link(source, goal)

        monkeypatch.setattr(os, "link", no_links)
        if sys.platform != "linux":
            monkeypatch.setattr(backup, "_renameat2", lambda: _renameat2)
    return chosen


class Drive:
    """The place of a backup: what is deleted there, and whether the drive still answers."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, directory: Path) -> None:
        self.gone, self.refuses = False, False
        self.events: list[str] = []
        lstat, unlink, sync = Path.lstat, Path.unlink, vault.sync_directory

        def looked_at(path: Path) -> os.stat_result:
            if self.gone and path.parent == directory:
                raise OSError(errno.EIO, "synthetic")
            return lstat(path)

        def removed(path: Path, missing_ok: bool = False) -> None:
            if path.parent == directory:
                self.events.append(f"remove {path.suffix}")
                if self.refuses:
                    raise PermissionError
            unlink(path, missing_ok=missing_ok)

        def confirmed(path: Path) -> None:
            self.events.append(f"confirm {sorted(file.suffix for file in directory.iterdir())}")
            sync(path)

        monkeypatch.setattr(Path, "lstat", looked_at)
        monkeypatch.setattr(Path, "unlink", removed)
        monkeypatch.setattr(vault, "sync_directory", confirmed)


def assert_unclear(report: Report, target: Path) -> None:
    """The report claims neither a backup nor that there is none, and tells nobody to delete one."""
    [item] = report.items
    assert not report.ok and (item.id, item.status, report.notes) == ("backup", "failed", [])
    named = re.search(r" or as (.+\.unfinished)\. Keep both", item.message)
    assert named and Path(named[1]).parent == target.parent
    assert report.next == [
        f"uv run pebbo backup verify {shell_path(path)} --data-dir {shell_path(report.data_dir)}"
        for path in (target, Path(named[1]))
    ]
    for shown in (report.as_text(), report.as_json()):
        assert "did not confirm" in shown and "backup verify" in shown and "Keep both" in shown
        assert shown.count(target.name) >= 4  # Both paths, in the message and in the commands.
        assert not [claim for claim in ("No backup", "elete", "created", "omplete") if claim in shown]


def test_the_first_name_goes_only_after_the_disk_confirmed_the_new_one(
    database: Path, target: Path, run: Run, way: str
) -> None:
    protected_instance(database)

    with pytest.MonkeyPatch.context() as watched:
        drive = Drive(watched, target.parent)
        code, report = run("create")

    if way == "link":
        assert drive.events == ["confirm ['.backup', '.unfinished']", "remove .unfinished"]
    else:
        assert drive.events == ["confirm ['.backup']"]  # A rename leaves no first name to remove.
    assert code == 0 and items(report)["backup"] == "created"
    assert list(target.parent.iterdir()) == [target] and run("verify")[0] == 0


@pytest.mark.parametrize(
    ("moment", "error", "gone", "refuses"),
    [
        ("named", KeyboardInterrupt(), False, False),  # Between the new name and the end of the first.
        ("named", OSError(errno.EIO, "synthetic"), True, True),
        ("confirming", KeyboardInterrupt(), True, False),
        # The new name can still be read, from memory, but nothing can be written any more.
        ("confirming", OSError(errno.EIO, "synthetic"), False, True),
    ],
)
def test_a_name_the_disk_did_not_confirm_costs_no_file_and_is_no_success(
    database: Path,
    data_dir: Path,
    target: Path,
    password_file: Path,
    run: Run,
    way: str,
    moment: str,
    error: BaseException,
    gone: bool,
    refuses: bool,
) -> None:
    protected_instance(database)
    give_name = backup._give_name

    with pytest.MonkeyPatch.context() as broken:
        drive = Drive(broken, target.parent)

        def fail(*arguments: Path) -> None:
            if moment == "named":
                give_name(*arguments)
            drive.gone, drive.refuses = gone, refuses
            raise error

        if moment == "named":
            broken.setattr(backup, "_give_name", fail)
        else:
            broken.setattr(vault, "sync_directory", fail)
        report = backup.create(data_dir, target, {}, password_file)
        assert drive.events == []  # Nothing was removed or even tried to be.

    assert_unclear(report, target)
    left = sorted(target.parent.iterdir())  # The drive is back.
    assert left[0] == target and len(left) == (2 if way == "link" else 1)
    assert all(run("verify", file=file)[0] == 0 for file in left)


@pytest.mark.parametrize("error", [KeyboardInterrupt(), OSError(errno.EIO, "synthetic")])
def test_a_drive_that_is_gone_before_the_backup_got_its_name_costs_no_file(
    database: Path, data_dir: Path, target: Path, password_file: Path, run: Run, error: BaseException
) -> None:
    protected_instance(database)

    with pytest.MonkeyPatch.context() as broken:
        drive = Drive(broken, target.parent)

        def pulled_out(*_arguments: Path) -> None:
            drive.gone = True
            raise error

        broken.setattr(backup, "_give_name", pulled_out)
        report = backup.create(data_dir, target, {}, password_file)
        assert drive.events == []

    assert_unclear(report, target)
    [left] = target.parent.iterdir()
    assert left.name.endswith(".unfinished") and run("verify", file=left)[0] == 0


@pytest.mark.parametrize("error", [KeyboardInterrupt(), OSError("disk"), RuntimeError("synthetic")])
@pytest.mark.parametrize("moment", ["confirmed", "described"])
def test_what_goes_wrong_after_the_disk_confirmed_the_backup_never_takes_it_away(
    database: Path,
    target: Path,
    run: Run,
    monkeypatch: pytest.MonkeyPatch,
    moment: str,
    error: BaseException,
) -> None:
    protected_instance(database)
    monkeypatch.setattr(backup, "_give_name", backup._link)
    unlink, failures = Path.unlink, [error]

    def fail(*_arguments: Any) -> None:
        raise error

    def fail_once(path: Path, missing_ok: bool = False) -> None:
        if failures and path.name.endswith(".unfinished"):
            raise failures.pop()
        unlink(path, missing_ok=missing_ok)

    with pytest.MonkeyPatch.context() as broken:
        if moment == "confirmed":
            broken.setattr(Path, "unlink", fail_once)
        else:
            broken.setattr(backup, "describe", fail)
        code, report = run("create")

    assert code == 0 and items(report) == {"backup": "created", "after_backup": "warning"}
    assert target.name in text(report)
    assert "No backup was made" not in text(report) and "synthetic" not in text(report)
    assert list(target.parent.iterdir()) == [target] and run("verify")[0] == 0


def test_a_second_name_that_cannot_be_removed_is_reported_next_to_the_backup(
    database: Path, target: Path, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    protected_instance(database)
    monkeypatch.setattr(backup, "_give_name", backup._link)

    with pytest.MonkeyPatch.context() as broken:
        Drive(broken, target.parent).refuses = True
        code, report = run("create")

    assert code == 0 and items(report)["backup"] == "created" and items(report)["unfinished"] == "warning"
    assert "second name" in text(report) and "elete" not in text(report)
    left = list(target.parent.iterdir())
    assert len(left) == 2 and all(run("verify", file=file)[0] == 0 for file in left)


@pytest.mark.parametrize(("same_size", "unfinished_kept"), [(True, True), (False, False)])
def test_a_file_of_someone_else_is_never_touched(
    database: Path,
    target: Path,
    run: Run,
    monkeypatch: pytest.MonkeyPatch,
    way: str,
    same_size: bool,
    unfinished_kept: bool,
) -> None:
    protected_instance(database)
    give_name, foreign = backup._give_name, [b""]

    def overtaken(unfinished: Path, goal: Path) -> bool:
        foreign[0] = b"x" * (unfinished.stat().st_size if same_size else 5)
        goal.write_bytes(foreign[0])
        if not unfinished_kept:
            unfinished.unlink()
        return give_name(unfinished, goal)

    monkeypatch.setattr(backup, "_give_name", overtaken)
    code, report = run("create")

    assert code == 1 and items(report) == {"backup": "failed"}
    assert target.read_bytes() == foreign[0] and list(target.parent.iterdir()) == [target]
    # Without its unfinished file the command cannot know what became of the backup.
    assert ("Another file took the name" in text(report)) == unfinished_kept
    assert ("did not confirm" in text(report)) != unfinished_kept


@pytest.mark.parametrize("confirmed", [True, False])
@pytest.mark.parametrize("refuses", [True, False])
@pytest.mark.parametrize(
    "way", ["renameat2", *(["windows"] if sys.platform == "win32" else [])], indirect=True
)
def test_a_new_file_under_the_first_name_of_a_renamed_backup_belongs_to_someone_else(
    database: Path,
    data_dir: Path,
    target: Path,
    password_file: Path,
    run: Run,
    way: str,
    refuses: bool,
    confirmed: bool,
) -> None:
    protected_instance(database)
    give_name, reused = backup._give_name, []

    def reuse(unfinished: Path, goal: Path) -> bool:
        first_name = give_name(unfinished, goal)
        unfinished.write_bytes(b"of someone else")
        reused.append(unfinished)
        return first_name

    def fail(_directory: Path) -> None:
        raise OSError(errno.EIO, "synthetic")

    with pytest.MonkeyPatch.context() as broken:
        drive = Drive(broken, target.parent)
        drive.refuses = refuses
        broken.setattr(backup, "_give_name", reuse)
        if not confirmed:
            broken.setattr(vault, "sync_directory", fail)
        report = backup.create(data_dir, target, {}, password_file)
        assert not [event for event in drive.events if event.startswith("remove")]

    if confirmed:  # No warning about a second name, which the backup does not have.
        shown = items(json.loads(report.as_json()))
        assert report.ok and shown == {"backup": "created", "credentials": "ok", "settings": "ok"}
    else:
        assert_unclear(report, target)
    assert reused[0].read_bytes() == b"of someone else" and run("verify")[0] == 0


def test_only_a_file_with_nothing_but_its_unfinished_name_is_surely_not_named(tmp_path: Path) -> None:
    unfinished, target, document = tmp_path / "a.unfinished", tmp_path / "a", b"synthetic document"
    assert not backup._surely_unnamed(unfinished, target, document)  # Neither is there: a drive that is gone.
    unfinished.write_bytes(document)
    assert backup._surely_unnamed(unfinished, target, document)
    target.write_bytes(document[::-1])
    assert backup._surely_unnamed(unfinished, target, document)
    target.write_bytes(document)  # As on a network drive that does not count names.
    assert not backup._surely_unnamed(unfinished, target, document)
    target.unlink()
    os.link(unfinished, tmp_path / "moved")
    assert not backup._surely_unnamed(unfinished, target, document)


def test_a_place_that_cannot_protect_existing_files_is_refused(
    database: Path, target: Path, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    protected_instance(database)

    def no_links(*_arguments: Any) -> None:
        raise PermissionError(errno.EPERM, "synthetic")

    monkeypatch.setattr(backup, "_give_name", backup._link)
    monkeypatch.setattr(os, "link", no_links)
    monkeypatch.setattr(backup, "_renameat2", lambda: None)
    code, report = run("create")

    assert code == 1 and "another drive" in text(report) and not list(target.parent.iterdir())


KILLED = """
import os, sys
from pathlib import Path
from pebbo import archive
from pebbo.setup import backup

archive.MEMORY_KIB = 64
setattr(os, sys.argv[1], lambda *_: os._exit(9))
backup.create(Path(sys.argv[2]), Path(sys.argv[3]), {}, Path(sys.argv[4]))
"""


def test_a_backup_that_was_killed_leaves_only_encrypted_remains_and_can_be_repeated(
    database: Path, data_dir: Path, target: Path, password_file: Path, run: Run
) -> None:
    protected_instance(database)
    on_disk = files(data_dir)
    arguments = [sys.executable, "-c", KILLED, "fsync", str(data_dir), str(target), str(password_file)]
    assert subprocess.run(arguments, timeout=60).returncode == 9  # noqa: S603

    [remains] = target.parent.iterdir()
    assert remains.name.endswith(".unfinished") and files(data_dir) == on_disk
    assert remains.read_bytes().startswith(b"pebbo-backup-1") and b"SQLite" not in remains.read_bytes()

    assert run("create")[0] == 0 and run("verify")[0] == 0
    assert remains.exists()  # Another command could still be writing it.


# The command line ---------------------------------------------------------------


def test_the_password_is_typed_twice_or_read_from_a_file_and_never_an_argument(
    database: Path,
    data_dir: Path,
    target: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    protected_instance(database)
    typed: list[str] = []
    monkeypatch.setattr(getpass, "getpass", lambda _prompt: typed.pop(0))
    command = ["backup", "create", str(target), "--data-dir", str(data_dir)]

    monkeypatch.setattr(sys, "stdin", io.StringIO(PASSWORD))
    assert main(command) == 2 and "--password-file" in capsys.readouterr().err

    monkeypatch.setattr(backup, "at_terminal", lambda stream: True)
    for answers in (["short"], [PASSWORD, PASSWORD + "x"]):
        typed[:] = answers
        assert main(command) == 2 and not target.exists()
    typed[:] = [PASSWORD, PASSWORD]
    assert main(command) == 0
    typed[:] = [PASSWORD]
    assert main(["backup", "verify", str(target)]) == 0

    with pytest.raises(SystemExit) as stopped:
        main([*command, "--password", PASSWORD])
    assert stopped.value.code == 2
    shown = capsys.readouterr()
    assert PASSWORD not in shown.out + shown.err and "[created] backup" in shown.out


def test_without_a_terminal_the_command_stops_instead_of_waiting_for_a_password(
    database: Path, data_dir: Path, target: Path
) -> None:
    protected_instance(database)
    arguments = [sys.executable, "-m", "pebbo", "backup", "create", str(target), "--data-dir", str(data_dir)]

    # On Windows the null device calls itself a terminal.
    done = subprocess.run(arguments, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)  # noqa: S603

    assert done.returncode == 2 and b"--password-file" in done.stderr and not target.exists()


@pytest.mark.parametrize("character", ["\udcff", "\x1b", "\x00", "\u00a0"])
def test_a_password_with_a_character_nobody_can_see_is_explained(
    database: Path,
    data_dir: Path,
    target: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    character: str,
) -> None:
    protected_instance(database)
    monkeypatch.setattr(backup, "at_terminal", lambda stream: True)
    monkeypatch.setattr(getpass, "getpass", lambda _prompt: PASSWORD + character)

    assert main(["backup", "create", str(target), "--data-dir", str(data_dir)]) == 2
    shown = capsys.readouterr()
    assert "not visible" in shown.err and not target.exists()

    target.write_bytes(_archive_with())
    assert main(["backup", "verify", str(target)]) == 1
    shown_too = capsys.readouterr()
    expected = "no text" if character == "\udcff" else "does not open"
    assert expected in shown_too.out
    assert PASSWORD not in shown.out + shown.err + shown_too.out + shown_too.err


@pytest.mark.parametrize("content", [b"", b"short\n", b"two lines\nof a password\n", b"\xff\xfe\x00"])
def test_a_password_file_that_cannot_be_used_is_refused_without_quoting_it(
    database: Path, target: Path, password_file: Path, run: Run, content: bytes
) -> None:
    protected_instance(database)
    password_file.write_bytes(content)

    code, report = run("create")

    assert code == 2 and report["errors"] and "two lines" not in text(report) and not target.exists()


def test_without_an_instance_there_is_nothing_to_back_up(data_dir: Path, target: Path, run: Run) -> None:
    code, report = run("create")
    assert code == 1 and items(report) == {"database": "failed"} and not data_dir.exists()


def test_backups_open_no_connection(database: Path, run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    protected_instance(database)

    def refuse(*_arguments: Any, **_options: Any) -> None:
        raise AssertionError("A backup must not use the network")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    assert run("create")[0] == 0 and run("verify")[0] == 0
