"""Encryption of stored credentials: fresh instances, upgrades, key problems and rotation.

Every instance here is a fresh temporary directory with made-up credentials.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import urllib.error
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from clients import change_entry, change_shown, local_client, remove_shown
from folders import move_folder
from loguru import logger

from pebbo import netguard, vault
from pebbo.__main__ import main
from pebbo.app import create_app
from pebbo.calendars.storage import calendar_book
from pebbo.calendars.sync import LOCKED, FeedError, sync_source
from pebbo.instances.peers import Peers
from pebbo.setup import credentials, doctor, home
from pebbo.setup.report import Report
from pebbo.store import Store
from pebbo.tools.mcp import TOKEN_LOCKED, is_home, set_home

TOKEN = "synthetic-integration-token-0001"  # noqa: S105 (a fake token)
OTHER_TOKEN = "synthetic-integration-token-0004"  # noqa: S105 (a fake token)
FEED = "https://calendar.test/private/synthetic-feed-0002/basic.ics"
PEER_TOKEN = "synthetic-peer-token-0003-abcdefgh"  # noqa: S105 (a fake token)
SECRETS = (TOKEN, OTHER_TOKEN, FEED, PEER_TOKEN)
# Parts of credentials that only the tests about the bytes of the database file store.
LONG_MARK, BULK_MARK, GONE_MARK = "synthetic-long-feed-0005", "synthetic-bulk-token-", "synthetic-gone-0006"
PEER_HASH = hashlib.sha256(b"synthetic-incoming-token").hexdigest()
SERVER_URL = "https://127.0.0.1:9/api/mcp/assist"
ADDRESS = "http://192.168.1.10:8100"

Run = Callable[..., tuple[int, dict[str, Any]]]


@pytest.fixture(autouse=True)
def clean_process() -> Iterator[None]:
    """Commands change the environment and install the guard for their whole process."""
    before = dict(os.environ)
    for name in [name for name in os.environ if name.startswith("PEBBO_")]:
        del os.environ[name]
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
def run(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> Run:
    """Run a ``pebbo`` command on the instance. Its output never contains a credential or a key."""

    def command(*arguments: str) -> tuple[int, dict[str, Any]]:
        code = main([*arguments, "--json", "--data-dir", str(data_dir)])
        captured = capsys.readouterr()
        shown = captured.out + captured.err
        assert not [secret for secret in (*SECRETS, *key_material(data_dir)) if secret in shown]
        return code, json.loads(captured.out)

    return command


def key_material(data_dir: Path) -> list[str]:
    try:
        keyring = json.loads((data_dir / "keys" / "keyring.json").read_text("utf-8"))
        return [key["key"] for key in keyring["keys"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def copy_keys(source: Path, target: Path) -> None:
    """Copy a private key directory to a new place where it is private as well.

    On Windows a plain copy takes over the access rights of the folder it is put in. If that folder
    lets other users read it, the copied key is exposed and is reported as such.
    """
    assert not target.exists()  # The access rights of an existing directory would stay as they are.
    assert not [path.name for path in (source, *source.iterdir()) if vault.others_have_access(path)]
    vault.private_directory(target)
    shutil.copytree(source, target, dirs_exist_ok=True)
    assert not [path.name for path in (target, *target.iterdir()) if vault.others_have_access(path)]


def unreachable(_url: str, _body: dict[str, Any], _token: str) -> dict[str, Any]:
    raise OSError("unreachable")


def fill(store: Store) -> None:
    """Store one credential of each kind, and an integration without a token."""
    store.add_person("Alex", "owner")
    store.add_mcp_server("Home Assistant", SERVER_URL, TOKEN)
    store.add_mcp_server("Offen", "https://127.0.0.1:9/mcp", "")
    book = calendar_book(store)
    book.allow_external(book.add_source(None, "Familie", FEED, "calendar.test", external=True).id, True)
    peers = Peers(store, "Zuhause", ADDRESS, transport=unreachable)
    peers.accept(peers.invite(), "Büro", "http://10.0.0.5:8100", PEER_TOKEN)


def protected_instance(database: Path) -> None:
    store = Store(database)
    fill(store)
    store.close()


def legacy_instance(database: Path) -> None:
    """Legacy credentials with no key, paired for private handoffs before secrets migration."""
    store = Store(database)
    store.add_person("Alex", "owner")
    calendar_book(store)
    Peers(store, "Zuhause", ADDRESS, transport=unreachable)
    store.close()
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "INSERT INTO mcp_servers (name, url, token, created_at) VALUES ('Home Assistant', ?, ?, 0)",
            (SERVER_URL, TOKEN),
        )
        db.execute(
            "INSERT INTO mcp_servers (name, url, created_at) VALUES ('Offen', 'https://127.0.0.1:9', 0)"
        )
        db.execute(
            "INSERT INTO calendar_sources (name, url, host, external, allow_external, created_at) "
            "VALUES ('Familie', ?, 'calendar.test', 1, 1, 0)",
            (FEED,),
        )
        db.execute(
            "INSERT INTO peers (name, address, outgoing_token, incoming_token_hash, created_at) "
            "VALUES ('Büro', 'http://10.0.0.5:8100', ?, ?, 0)",
            (PEER_TOKEN, PEER_HASH),
        )
        db.execute(
            "INSERT INTO handoff_people (peer_id, person_id) SELECT peers.id, people.id FROM peers, people"
        )


def stored(database: Path) -> list[str]:
    """The secret columns exactly as they are in the database file."""
    with closing(sqlite3.connect(database)) as db:
        return [value for _table, _column, _row, value in vault.stored_secrets(db)]


def sent_token(store: Store) -> tuple[str | None, str]:
    """Approve a handoff and return the token the other instance would get, and the outcome."""
    seen: list[str] = []

    def transport(_url: str, _body: dict[str, Any], token: str) -> dict[str, Any]:
        seen.append(token)
        return {"status": "received", "delivery": _body["delivery"]}

    peers = Peers(store, "Zuhause", ADDRESS, transport=transport)
    handoff = peers.prepare("Alex", "synthetic handoff")
    status = peers.decide(handoff.id, True).status
    return (seen[0] if seen else None), status


def usable(database: Path) -> tuple[str, str, str | None]:
    """The three credentials as the core reads them after a restart."""
    store = Store(database)
    try:
        token = next(server.token for server in store.mcp_servers() if server.name == "Home Assistant")
        [source] = calendar_book(store).sources()
        return token, source.url, sent_token(store)[0]
    finally:
        store.close()


def check(database: Path) -> dict[str, tuple[str, str]]:
    return {item.id: (item.status, item.fix) for item in credentials.check(database, database.parent)}


COPIES = "credential_copies"

# Runs a command as its own process, which dies like after a power failure: no handler, no rollback.
# With a tiny cache SQLite writes changed pages into the database file before the commit.
KILLED = """
import os, sqlite3, sys
from pathlib import Path
from pebbo import files
from pebbo.setup import credentials

connect, reseal = sqlite3.connect, credentials._reseal

def small_cache(*arguments, **options):
    db = connect(*arguments, **options)
    db.execute("PRAGMA cache_size = 1")
    return db

def die_after_writing(*arguments):
    reseal(*arguments)
    os._exit(9)

def die_while_rewriting(database, _report):
    db = sqlite3.connect(database, isolation_level=None)
    db.execute("BEGIN IMMEDIATE")
    db.execute("UPDATE mcp_servers SET url = url || 'x'")
    os._exit(9)

sqlite3.connect = small_cache
action, data_dir, moment = sys.argv[1:]
if moment == "values":
    credentials._reseal = die_after_writing
elif moment == "cleanup":
    credentials._clean_up = die_while_rewriting
elif moment == "copy":
    # The step that gives the copy its name. Which call of the system that is depends on the system.
    files.give_name = lambda *_: os._exit(9)
credentials.run(action, Path(data_dir))
"""


def killed(action: str, data_dir: Path, moment: str) -> None:
    done = subprocess.run([sys.executable, "-c", KILLED, action, str(data_dir), moment], timeout=60)  # noqa: S603
    assert done.returncode == 9


def add_many(database: Path) -> None:
    """So many earlier credentials that they do not fit into the tiny cache."""
    with closing(sqlite3.connect(database)) as db, db:
        db.executemany(
            "INSERT INTO mcp_servers (name, url, token, created_at) "
            "VALUES (?, 'https://127.0.0.1:9/bulk', ?, 0)",
            [(f"Dienst {number}", f"{BULK_MARK}{number:04d}" + "-" * 300) for number in range(100)],
        )


def cut_off(action: str, database: Path, moment: str = "values") -> list[str]:
    """An instance whose last command was killed with a hot journal. Returns the values from before."""
    legacy_instance(database)
    add_many(database)
    if action == "rotate":
        assert credentials.run("migrate", database.parent).ok
    before = stored(database)
    killed(action, database.parent, moment)
    assert database.with_name("pebbo.sqlite3-journal").stat().st_size > 0
    with pytest.raises(sqlite3.OperationalError) as error:
        vault.inspect(database)
    assert vault.was_interrupted(error.value)
    return before


def files(data_dir: Path) -> dict[str, bytes]:
    return {str(path): path.read_bytes() for path in sorted(data_dir.rglob("*")) if path.is_file()}


def instance_bytes(data_dir: Path) -> bytes:
    """Every file of an instance as it is on the disk, except its key and its backups."""
    files = [path for path in sorted(data_dir.rglob("*")) if path.is_file()]
    return b"".join(path.read_bytes() for path in files if path.parent.name not in ("keys", "backups"))


class Pause:
    """Holds the first call of a function at its start until the test lets it go on."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, owner: Any, name: str) -> None:
        self.reached, self.go_on = threading.Event(), threading.Event()
        original = getattr(owner, name)

        def paused(*arguments: Any, **options: Any) -> Any:
            if not self.reached.is_set():
                self.reached.set()
                assert self.go_on.wait(30)
            return original(*arguments, **options)

        monkeypatch.setattr(owner, name, paused)


def background(work: Callable[[], Any]) -> tuple[threading.Thread, list[Any]]:
    """Start something as another process would run it. Its result arrives in the list."""
    results: list[Any] = []
    thread = threading.Thread(target=lambda: results.append(work()), daemon=True)
    thread.start()
    return thread, results


def finished(*threads: threading.Thread) -> bool:
    for thread in threads:
        thread.join(30)
    return not any(thread.is_alive() for thread in threads)


# A fresh instance -----------------------------------------------------------


def test_a_fresh_instance_stores_credentials_encrypted_and_reads_them_after_a_restart(
    database: Path, data_dir: Path
) -> None:
    store = Store(database)
    store.add_mcp_server("Ohne Token", "https://127.0.0.1:9/none", "")
    assert not (data_dir / "keys").exists()  # No key before the first credential.
    store.close()

    protected_instance(database)

    assert usable(database) == (TOKEN, FEED, PEER_TOKEN)
    assert len(stored(database)) == 3 and all(vault.is_sealed(value) for value in stored(database))
    for path in data_dir.rglob("*"):
        if path.is_file() and path.name != "keyring.json":
            assert not [secret for secret in SECRETS if secret.encode() in path.read_bytes()], path.name
    assert vault.inspect(database) == vault.Protection("ready", current=3)
    assert check(database) == {"credentials": ("ok", "")}


def test_a_token_that_is_only_checked_stays_a_hash(database: Path) -> None:
    store = Store(database)
    peers = Peers(store, "Zuhause", ADDRESS, transport=unreachable)
    token_for_us = peers.accept(peers.invite(), "Büro", "http://10.0.0.5:8100", PEER_TOKEN)

    [row] = store._db.execute("SELECT incoming_token_hash, outgoing_token FROM peers").fetchall()
    assert row["incoming_token_hash"] == hashlib.sha256(token_for_us.encode()).hexdigest()
    assert vault.is_sealed(row["outgoing_token"])
    assert peers.peer_by_token(token_for_us) is not None
    assert ("peers", "incoming_token_hash") not in vault.SECRET_COLUMNS
    assert ("phones", "token_hash") not in vault.SECRET_COLUMNS
    store.close()


def test_the_same_credential_looks_different_in_every_instance_and_every_time(tmp_path: Path) -> None:
    first, second = Store(tmp_path / "a" / "pebbo.sqlite3"), Store(tmp_path / "b" / "pebbo.sqlite3")
    values = []
    for store in (first, first, second):
        with store.vault.writing() as seal:
            values.append(seal(TOKEN))

    assert len(set(values)) == 3
    assert vault.sealed_with(values[0]) != vault.sealed_with(values[2])
    assert first.vault.open(values[1]) == TOKEN
    with pytest.raises(vault.WrongKey):
        second.vault.open(values[0])
    first.close()
    second.close()


def test_changing_and_removing_a_token(database: Path) -> None:
    store = Store(database)
    server = store.add_mcp_server("Home Assistant", SERVER_URL, TOKEN)

    change_entry(store, server.id, name="Zuhause")
    assert store.mcp_servers()[0].token == TOKEN
    change_entry(store, server.id, token=OTHER_TOKEN)
    assert store.mcp_servers()[0].token == OTHER_TOKEN and vault.is_sealed(stored(database)[0])
    change_entry(store, server.id, token="")
    assert store.mcp_servers()[0].token == "" and stored(database) == []
    store.close()


def test_a_database_in_memory_keeps_its_key_in_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    store = Store(":memory:")
    server = store.add_mcp_server("Home Assistant", SERVER_URL, TOKEN)

    assert store.mcp_server(server.id) == store.mcp_servers()[0] and store.mcp_servers()[0].token == TOKEN
    assert vault.is_sealed(store._db.execute("SELECT token FROM mcp_servers").fetchone()[0])
    assert list(tmp_path.iterdir()) == []
    store.close()


def test_nothing_shows_a_key_or_a_credential(database: Path) -> None:
    store = Store(database)
    fill(store)
    keyring = vault.load_keyring(database.parent / "keys")
    assert keyring is not None

    shown = repr(keyring) + repr(keyring.keys) + repr(store.mcp_servers()) + repr(store.vault.__dict__)
    assert not [secret for secret in (*SECRETS, *key_material(database.parent)) if secret in shown]
    store.close()


# An instance from an earlier version -----------------------------------------


def test_an_earlier_instance_keeps_working_and_nothing_is_converted_on_its_own(
    database: Path, data_dir: Path, run: Run
) -> None:
    legacy_instance(database)
    before = stored(database)

    assert usable(database) == (TOKEN, FEED, PEER_TOKEN)
    store = Store(database)
    store.add_mcp_server("Musik", "https://127.0.0.1:9/music", OTHER_TOKEN)
    with pytest.raises(vault.VaultError):
        store.add_mcp_server("Falsch", "https://127.0.0.1:9/x", f"{vault.PREFIX}looks-sealed")
    store.close()
    code, report = run("setup")

    assert stored(database) == [*before[:1], OTHER_TOKEN, *before[1:]]
    assert not (data_dir / "keys").exists() and not (data_dir / "backups").exists()
    assert code == 0 and any("secrets migrate" in note for note in report["notes"])
    assert vault.inspect(database) == vault.Protection("none", plain=4)
    status, fix = check(database)["credentials"]
    assert status == "warning" and "secrets migrate" in fix


def test_migration_makes_a_backup_first_and_then_encrypts_everything(
    database: Path, data_dir: Path, run: Run
) -> None:
    legacy_instance(database)
    before = database.read_bytes()

    code, preview = run("secrets", "migrate", "--dry-run")
    assert code == 0 and {item["status"] for item in preview["items"]} == {"planned"}
    assert database.read_bytes() == before and not (data_dir / "keys").exists()
    assert not (data_dir / "backups").exists()

    code, report = run("secrets", "migrate")

    assert code == 0 and report["ok"]
    assert [(item["id"], item["status"]) for item in report["items"]] == [
        ("backup", "created"),
        ("credentials", "changed"),
        ("cleanup", "changed"),
    ]
    assert all(vault.is_sealed(value) for value in stored(database)) and len(stored(database)) == 3
    assert usable(database) == (TOKEN, FEED, PEER_TOKEN)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT incoming_token_hash FROM peers").fetchone()[0] == PEER_HASH
        assert db.execute("SELECT token FROM mcp_servers WHERE name = 'Offen'").fetchone()[0] == ""
    [backup] = (data_dir / "backups").iterdir()
    assert stored(backup) == [TOKEN, FEED, PEER_TOKEN]
    assert any(str(backup.name) in note for note in report["notes"])
    # The doctor points out the copy until the owner deletes it.
    assert check(database)["credentials"] == ("ok", "") and check(database)[COPIES][0] == "warning"
    backup.unlink()
    assert check(database) == {"credentials": ("ok", "")}


def test_migration_can_be_repeated(database: Path, data_dir: Path, run: Run) -> None:
    legacy_instance(database)
    run("secrets", "migrate")
    after, keys = database.read_bytes(), key_material(data_dir)

    code, report = run("secrets", "migrate")

    assert code == 0 and [item["status"] for item in report["items"]] == ["unchanged"]
    assert database.read_bytes() == after and key_material(data_dir) == keys
    assert len(list((data_dir / "backups").iterdir())) == 1

    # A credential an earlier version adds later is picked up by the next run, with a new backup.
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE mcp_servers SET token = ? WHERE name = 'Offen'", (OTHER_TOKEN,))
    assert check(database)["credentials"][0] == "warning"
    code, report = run("secrets", "migrate")
    assert code == 0 and all(vault.is_sealed(value) for value in stored(database))
    assert len(list((data_dir / "backups").iterdir())) == 2 and key_material(data_dir) == keys
    store = Store(database)
    assert sorted(server.token for server in store.mcp_servers()) == sorted([TOKEN, OTHER_TOKEN])
    store.close()


def test_a_failed_migration_changes_nothing_and_can_be_repeated(
    database: Path, data_dir: Path, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy_instance(database)
    before = stored(database)
    seal = vault.Keyring.seal
    calls: list[str] = []

    def failing(self: vault.Keyring, value: str) -> str:
        calls.append("seal")
        if len(calls) == 3:
            raise sqlite3.OperationalError("disk I/O error")
        return seal(self, value)

    monkeypatch.setattr(vault.Keyring, "seal", failing)
    code, report = run("secrets", "migrate")

    assert code == 1 and not report["ok"]
    assert [(item["id"], item["status"]) for item in report["items"]] == [
        ("backup", "created"),
        ("credentials", "failed"),
    ]
    assert stored(database) == before and usable(database) == (TOKEN, FEED, PEER_TOKEN)
    [backup] = (data_dir / "backups").iterdir()
    assert stored(backup) == before
    # The copy stays, so the report says where it is and what it holds, also after a failure.
    assert [note for note in report["notes"] if backup.name in note and "unencrypted" in note]

    monkeypatch.setattr(vault.Keyring, "seal", seal)
    code, _report = run("secrets", "migrate")
    assert code == 0 and all(vault.is_sealed(value) for value in stored(database))
    assert usable(database) == (TOKEN, FEED, PEER_TOKEN)


def test_an_unusable_backup_stops_the_migration(
    database: Path, data_dir: Path, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy_instance(database)
    before = database.read_bytes()
    monkeypatch.setattr(vault, "stored_secrets", lambda db: iter([("t", "c", id(db), "differs")]))

    code, report = run("secrets", "migrate")

    assert code == 1 and [(item["id"], item["status"]) for item in report["items"]] == [("backup", "failed")]
    assert database.read_bytes() == before and not (data_dir / "keys").exists()
    assert list((data_dir / "backups").iterdir()) == []


def test_going_back_to_the_backup_restores_the_earlier_state(
    database: Path, data_dir: Path, run: Run
) -> None:
    legacy_instance(database)
    run("secrets", "migrate")
    keys = key_material(data_dir)
    [backup] = (data_dir / "backups").iterdir()

    shutil.copyfile(backup, database)  # What the report tells the owner to do, with Pebbo stopped.

    assert stored(database) == [TOKEN, FEED, PEER_TOKEN]
    assert usable(database) == (TOKEN, FEED, PEER_TOKEN)
    assert check(database)["credentials"][0] == "warning"
    code, _report = run("secrets", "migrate")
    assert code == 0 and key_material(data_dir) == keys
    assert usable(database) == (TOKEN, FEED, PEER_TOKEN)


def test_a_running_core_follows_a_migration_and_a_new_key(database: Path, run: Run) -> None:
    legacy_instance(database)
    store = Store(database)
    assert store.mcp_servers()[0].token == TOKEN

    run("secrets", "migrate")
    assert store.mcp_servers()[0].token == TOKEN
    store.add_mcp_server("Musik", "https://127.0.0.1:9/music", OTHER_TOKEN)
    assert all(vault.is_sealed(value) for value in stored(database))

    run("secrets", "rotate")
    assert [server.token for server in store.mcp_servers()] == [TOKEN, "", OTHER_TOKEN]
    change_entry(store, store.mcp_servers()[0].id, token=OTHER_TOKEN)
    assert vault.inspect(database) == vault.Protection("ready", current=4)
    store.close()


def test_setup_encrypts_a_new_home_assistant_token(tmp_path: Path, database: Path, run: Run) -> None:
    token_file = tmp_path / "token.txt"
    token_file.write_text(TOKEN, encoding="utf-8")
    arguments = ("setup", "--home-assistant-url", "https://127.0.0.1:8123", "--home-assistant-token-file")

    code, _report = run(*arguments, str(token_file))
    assert code == 0 and vault.is_sealed(stored(database)[0])
    [server] = home.saved_servers(database)
    assert server.token == TOKEN and not server.locked

    code, report = run(*arguments, str(token_file))
    assert code == 0 and {item["status"] for item in report["items"]} <= {"unchanged", "skipped"}


# Missing, wrong and damaged keys ---------------------------------------------


def test_without_its_key_an_instance_runs_but_uses_and_stores_no_credential(
    database: Path, data_dir: Path, tmp_path: Path, run: Run
) -> None:
    protected_instance(database)
    move_folder(data_dir / "keys", tmp_path / "keys elsewhere")
    before = database.read_bytes()
    messages: list[str] = []
    sink = logger.add(messages.append, level="DEBUG")

    store = Store(database)
    assert store.add_person("Sam", "adult").name == "Sam"  # Everything without credentials works.
    server = next(server for server in store.mcp_servers() if server.name == "Home Assistant")
    assert (server.token, server.locked) == ("", True)
    [source] = calendar_book(store).sources()
    assert (source.url, source.locked, source.host) == ("", True, "calendar.test")
    with pytest.raises(ValueError, match="nicht lesbar"):
        sync_source(store, source, fetch=lambda url: pytest.fail(f"fetched {url}"))
    assert calendar_book(store).sources()[0].last_error == LOCKED
    assert sent_token(store) == (None, "failed")
    with pytest.raises(vault.KeyMissing):
        store.add_mcp_server("Musik", "https://127.0.0.1:9/music", OTHER_TOKEN)
    with pytest.raises(vault.KeyMissing):
        change_entry(store, server.id, token=OTHER_TOKEN)

    client = local_client(create_app(store=store))
    listed = {entry["name"]: entry for entry in client.get("/api/control/integrations").json()}
    assert listed["Home Assistant"]["has_token"] and not listed["Offen"]["has_token"]
    refreshed = client.post(f"/api/control/integrations/{server.id}/refresh").json()
    assert refreshed["status"] == {**refreshed["status"], "state": "error", "message": TOKEN_LOCKED}
    body = {"name": "Musik", "url": "https://127.0.0.1:9/music", "token": OTHER_TOKEN}
    assert client.post("/api/control/integrations", json=body).status_code == 409
    patched = change_shown(client, f"/api/control/integrations/{server.id}", {"token": OTHER_TOKEN})
    assert patched.status_code == 409
    feed = {"person_id": None, "name": "Arbeit", "url": "https://calendar.test/other.ics"}
    assert client.post("/api/control/calendar/sources", json=feed).status_code == 409
    assert client.post(f"/api/control/calendar/sources/{source.id}/sync").status_code == 502
    code = client.post("/api/control/instances/invite").json()["code"]
    pairing = {"code": code, "name": "Neu", "address": "http://10.0.0.6:8100", "token": PEER_TOKEN}
    assert client.post("/api/peer/v2/pair", json=pairing).status_code == 403
    connect = {"address": "http://10.0.0.6:8100", "code": "123456"}
    assert client.post("/api/control/instances/connect", json=connect).status_code == 400
    store.close()
    logger.remove(sink)

    assert not (data_dir / "keys").exists()  # No new key takes the place of the missing one.
    assert stored(database) == stored_in(before, tmp_path)
    assert not [secret for secret in SECRETS if secret in "".join(messages)]
    status, fix = check(database)["credentials"]
    assert status == "error" and "backup" in fix
    assert vault.inspect(database) == vault.Protection("none", locked=3)
    for action in ("migrate", "rotate"):
        code, report = run("secrets", action)
        assert code == 1 and report["items"][0]["status"] == "failed"
    assert not (data_dir / "keys").exists()

    move_folder(tmp_path / "keys elsewhere", data_dir / "keys")
    assert usable(database) == (TOKEN, FEED, PEER_TOKEN)


def test_without_its_key_nothing_is_named_the_homes_home_assistant_by_halves(
    database: Path, data_dir: Path, tmp_path: Path
) -> None:
    """A change whose token cannot be stored leaves the owner's word about a server as it was."""
    protected_instance(database)
    store = Store(database)
    named, plain = store.mcp_servers()
    set_home(store, named, True)
    store.close()
    move_folder(data_dir / "keys", tmp_path / "keys elsewhere")
    messages: list[str] = []
    sink = logger.add(messages.append, level="DEBUG")
    store = Store(database)
    client = local_client(create_app(store=store))
    route = "/api/control/integrations"

    def listed() -> dict[str, tuple[bool, bool, str]]:
        return {
            entry["name"]: (entry["has_token"], entry["home_assistant"], entry["url"])
            for entry in client.get(route).json()
        }

    before = listed()
    # The token cannot be read, but there is one, and the owner's word does not depend on it.
    assert before == {
        "Home Assistant": (True, True, SERVER_URL),
        "Offen": (False, False, "https://127.0.0.1:9/mcp"),
    }
    new = {"name": "Neu", "url": "https://127.0.0.1:9/new", "token": OTHER_TOKEN, "home_assistant": True}
    refused = [
        client.post(route, json=new),
        change_shown(client, f"{route}/{plain.id}", {"token": OTHER_TOKEN, "home_assistant": True}),
        change_shown(client, f"{route}/{named.id}", {"token": OTHER_TOKEN, "home_assistant": False}),
        change_shown(
            client, f"{route}/{named.id}", {"token": OTHER_TOKEN, "url": "https://127.0.0.1:9/moved"}
        ),
    ]
    assert [answer.status_code for answer in refused] == [409] * 4
    assert {answer.json()["detail"] for answer in refused} == {vault.NOT_STORED}
    assert listed() == before

    # What needs no key still works, and only the server that was meant changes.
    taken = change_shown(client, f"{route}/{named.id}", {"home_assistant": False})
    assert taken.status_code == 200 and taken.json()["has_token"] and not taken.json()["home_assistant"]
    given = change_shown(client, f"{route}/{named.id}", {"home_assistant": True}).json()
    assert given["home_assistant"] and given["status"]["message"] == TOKEN_LOCKED
    assert listed() == before
    store.close()
    logger.remove(sink)
    shown = "".join([*messages, *(answer.text for answer in refused), taken.text])
    assert not [secret for secret in SECRETS if secret in shown]
    assert not (data_dir / "keys").exists()

    move_folder(tmp_path / "keys elsewhere", data_dir / "keys")
    [found, _plain] = home.saved_servers(database)
    assert (found.token, found.locked) == (TOKEN, False)


def test_setup_names_no_home_assistant_whose_token_it_cannot_store(
    database: Path, data_dir: Path, tmp_path: Path, run: Run
) -> None:
    protected_instance(database)
    move_folder(data_dir / "keys", tmp_path / "keys elsewhere")
    token_file = tmp_path / "token.txt"
    token_file.write_text(OTHER_TOKEN, encoding="utf-8")
    url = SERVER_URL.removesuffix("/api/mcp/assist")

    code, report = run("setup", "--home-assistant-url", url, "--home-assistant-token-file", str(token_file))

    assert code == 1
    assert {item["id"]: item["status"] for item in report["items"]}["home_assistant"] == "failed"
    store = Store(database)
    assert not [server for server in store.mcp_servers() if is_home(store, server)]
    store.close()


def stored_in(content: bytes, tmp_path: Path) -> list[str]:
    copy = tmp_path / "copy.sqlite3"
    copy.write_bytes(content)
    return stored(copy)


def test_a_lost_key_is_replaced_only_once_nothing_depends_on_it(database: Path, data_dir: Path) -> None:
    protected_instance(database)
    lost = key_material(data_dir)
    shutil.rmtree(data_dir / "keys")

    store = Store(database)
    client = local_client(create_app(store=store))
    for server in store.mcp_servers():
        assert remove_shown(client, f"/api/control/integrations/{server.id}").status_code == 204
    with pytest.raises(vault.KeyMissing):  # The calendar and the other instance still need the old key.
        store.add_mcp_server("Home Assistant", SERVER_URL, OTHER_TOKEN)
    [source] = calendar_book(store).sources()
    assert client.delete(f"/api/control/calendar/sources/{source.id}").status_code == 204
    [peer] = client.get("/api/control/instances").json()["peers"]
    assert client.delete(f"/api/control/instances/{peer['id']}").status_code == 204

    store.add_mcp_server("Home Assistant", SERVER_URL, OTHER_TOKEN)

    assert store.mcp_servers()[0].token == OTHER_TOKEN
    assert key_material(data_dir) and key_material(data_dir) != lost
    assert check(database) == {"credentials": ("ok", "")}
    store.close()


def test_the_key_of_another_instance_opens_nothing_and_is_not_used(tmp_path: Path) -> None:
    home_db, office_db = tmp_path / "home" / "pebbo.sqlite3", tmp_path / "office" / "pebbo.sqlite3"
    protected_instance(home_db)
    protected_instance(office_db)
    own_keys = tmp_path / "office keys"
    move_folder(office_db.parent / "keys", own_keys)
    copy_keys(home_db.parent / "keys", office_db.parent / "keys")
    before, foreign = stored(office_db), (office_db.parent / "keys" / "keyring.json").read_bytes()

    store = Store(office_db)
    assert [server.locked for server in store.mcp_servers()] == [True, False]
    with pytest.raises(vault.WrongKey):
        store.add_mcp_server("Musik", "https://127.0.0.1:9/music", OTHER_TOKEN)
    assert sent_token(store) == (None, "failed")
    store.close()

    assert stored(office_db) == before
    assert (office_db.parent / "keys" / "keyring.json").read_bytes() == foreign
    assert vault.inspect(office_db) == vault.Protection("ready", locked=3)
    status, _fix = check(office_db)["credentials"]
    assert status == "error"
    assert usable(home_db) == (TOKEN, FEED, PEER_TOKEN)

    # A value copied from the other instance's database is as useless as its key.
    shutil.rmtree(office_db.parent / "keys")
    move_folder(own_keys, office_db.parent / "keys")
    with closing(sqlite3.connect(office_db)) as db, db:
        db.execute("UPDATE mcp_servers SET token = ? WHERE name = 'Home Assistant'", (stored(home_db)[0],))
    store = Store(office_db)
    assert (store.mcp_servers()[0].token, store.mcp_servers()[0].locked) == ("", True)
    assert calendar_book(store).sources()[0].url == FEED
    store.close()


@pytest.mark.parametrize(
    "content",
    [b"", b"{ damaged", b'{"version": 1, "keys": []}', b'{"version": 2, "keys": [{}]}', b"\xff\xfe\x00"],
)
def test_a_damaged_key_file_is_kept_and_blocks_storing(
    database: Path, data_dir: Path, run: Run, content: bytes
) -> None:
    protected_instance(database)
    key_file = data_dir / "keys" / "keyring.json"
    key_file.write_bytes(content)
    before = stored(database)

    store = Store(database)
    assert [server.locked for server in store.mcp_servers()] == [True, False]
    with pytest.raises(vault.KeyDamaged):
        store.add_mcp_server("Musik", "https://127.0.0.1:9/music", OTHER_TOKEN)
    store.close()
    for action in ("migrate", "rotate"):
        code, report = run("secrets", action)
        assert code == 1 and report["items"][0]["status"] == "failed"

    assert key_file.read_bytes() == content and stored(database) == before
    assert vault.inspect(database).key == "damaged" and not vault.inspect(database).usable
    status, fix = check(database)["credentials"]
    assert status == "error" and "keep the damaged file" in fix


def test_a_damaged_key_file_is_not_replaced_even_when_nothing_is_stored(
    database: Path, data_dir: Path
) -> None:
    (data_dir / "keys").mkdir(parents=True)
    (data_dir / "keys" / "keyring.json").write_bytes(b"damaged")

    store = Store(database)
    with pytest.raises(vault.KeyDamaged):
        store.add_mcp_server("Home Assistant", SERVER_URL, TOKEN)
    assert store.add_mcp_server("Offen", "https://127.0.0.1:9/mcp", "").token == ""
    store.close()

    assert (data_dir / "keys" / "keyring.json").read_bytes() == b"damaged" and stored(database) == []


@pytest.mark.parametrize("damage", ["changed", "cut", "emptied", "unknown key"])
def test_a_damaged_value_locks_only_itself(database: Path, run: Run, damage: str) -> None:
    protected_instance(database)
    sealed = stored(database)[0]
    broken = {
        "changed": sealed[:-6] + ("A" if sealed[-6] != "A" else "B") + sealed[-5:],
        "cut": sealed[:-10],
        "emptied": vault.PREFIX,
        "unknown key": f"{vault.PREFIX}0123456789abcdef:{sealed.rsplit(':', 1)[1]}",
    }[damage]
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE mcp_servers SET token = ? WHERE name = 'Home Assistant'", (broken,))
    before = stored(database)

    store = Store(database)
    assert [(server.token, server.locked) for server in store.mcp_servers()] == [("", True), ("", False)]
    assert calendar_book(store).sources()[0].url == FEED and sent_token(store) == (PEER_TOKEN, "sent")
    store.close()
    assert vault.inspect(database).locked == 1 and check(database)["credentials"][0] == "error"
    for action in ("migrate", "rotate"):
        code, _report = run("secrets", action)
        assert code == 1
    assert stored(database) == before


# A new key ----------------------------------------------------------------------


def test_rotation_moves_everything_to_a_new_key_and_keeps_old_backups_readable(
    database: Path, data_dir: Path, tmp_path: Path, run: Run
) -> None:
    protected_instance(database)
    earlier = tmp_path / "earlier" / "pebbo.sqlite3"
    earlier.parent.mkdir()
    shutil.copyfile(database, earlier)
    before, first_key = stored(database), key_material(data_dir)

    code, preview = run("secrets", "rotate", "--dry-run")
    assert code == 0 and {item["status"] for item in preview["items"]} == {"planned"}
    assert stored(database) == before and key_material(data_dir) == first_key

    code, report = run("secrets", "rotate")

    assert code == 0 and [(item["id"], item["status"]) for item in report["items"]] == [
        ("key", "created"),
        ("credentials", "changed"),
    ]
    assert len(key_material(data_dir)) == 2 and key_material(data_dir)[1:] == first_key
    assert not set(stored(database)) & set(before)
    assert usable(database) == (TOKEN, FEED, PEER_TOKEN)
    assert vault.inspect(database) == vault.Protection("ready", current=3)
    copy_keys(data_dir / "keys", earlier.parent / "keys")
    assert usable(earlier) == (TOKEN, FEED, PEER_TOKEN)  # A backup from before the change.

    code, _report = run("secrets", "rotate")
    assert code == 0 and len(key_material(data_dir)) == 3
    assert usable(database) == (TOKEN, FEED, PEER_TOKEN)


def test_an_interrupted_rotation_loses_nothing_and_is_finished_by_repeating_it(
    database: Path, data_dir: Path, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    protected_instance(database)
    before = stored(database)
    seal = vault.Keyring.seal
    calls: list[str] = []

    def failing(self: vault.Keyring, value: str) -> str:
        calls.append("seal")
        if len(calls) == 2:
            raise sqlite3.OperationalError("database is locked")
        return seal(self, value)

    monkeypatch.setattr(vault.Keyring, "seal", failing)
    code, report = run("secrets", "rotate")

    assert code == 1 and report["items"][-1]["status"] == "failed"
    assert stored(database) == before and len(key_material(data_dir)) == 2
    assert vault.inspect(database) == vault.Protection("ready", retired=3)
    status, fix = check(database)["credentials"]
    assert status == "warning" and "secrets rotate" in fix
    monkeypatch.setattr(vault.Keyring, "seal", seal)
    assert usable(database) == (TOKEN, FEED, PEER_TOKEN)

    code, report = run("secrets", "rotate")

    assert code == 0 and [(item["id"], item["status"]) for item in report["items"]] == [
        ("key", "unchanged"),
        ("credentials", "changed"),
    ]
    assert len(key_material(data_dir)) == 2
    assert vault.inspect(database) == vault.Protection("ready", current=3)
    assert usable(database) == (TOKEN, FEED, PEER_TOKEN)


def test_rotation_needs_encrypted_credentials_and_a_key(database: Path, data_dir: Path, run: Run) -> None:
    code, report = run("secrets", "rotate")
    assert code == 1 and report["items"][0]["id"] == "database"

    Store(database).close()
    code, report = run("secrets", "rotate")
    assert code == 0 and report["items"][0]["status"] == "unchanged" and not (data_dir / "keys").exists()

    legacy_instance(database)
    before = database.read_bytes()
    code, report = run("secrets", "rotate")
    assert code == 1 and "secrets migrate" in report["items"][0]["fix"]
    assert database.read_bytes() == before and not (data_dir / "keys").exists()


# Backups ------------------------------------------------------------------------


def test_a_database_and_its_keyring_can_be_moved_to_a_clean_directory(database: Path, tmp_path: Path) -> None:
    protected_instance(database)
    document = vault.export_keyring(database.parent / "keys")
    assert document is not None
    restored = tmp_path / "restored" / "pebbo.sqlite3"
    restored.parent.mkdir()
    shutil.copyfile(database, restored)

    assert not vault.inspect(restored).usable  # Without its keyring the copy is incomplete.
    assert vault.install_keyring(restored.parent / "keys", document)

    assert vault.inspect(restored) == vault.Protection("ready", current=3)
    assert usable(restored) == (TOKEN, FEED, PEER_TOKEN)
    assert not vault.install_keyring(restored.parent / "keys", document)  # Already there, not ours.
    other = vault.Keyring.generate().document()
    with pytest.raises(vault.VaultError):
        vault.install_keyring(restored.parent / "keys", other)
    with pytest.raises(vault.KeyDamaged):
        vault.install_keyring(tmp_path / "new" / "keys", b"not a keyring")
    assert (restored.parent / "keys" / "keyring.json").read_bytes() == document
    assert not (tmp_path / "new" / "keys" / "keyring.json").exists()
    assert vault.export_keyring(tmp_path / "nothing here") is None


def test_two_processes_creating_the_first_key_end_up_with_one(tmp_path: Path) -> None:
    first = vault.create_keyring(tmp_path / "keys")
    second = vault.create_keyring(tmp_path / "keys")

    assert first == second and [path.name for path in (tmp_path / "keys").iterdir()] == ["keyring.json"]


# Who can read the key -------------------------------------------------------------


def test_the_key_and_the_backup_are_for_this_user_only(database: Path, data_dir: Path, run: Run) -> None:
    legacy_instance(database)
    run("secrets", "migrate")
    [backup] = (data_dir / "backups").iterdir()
    key_file = data_dir / "keys" / "keyring.json"

    for path in (data_dir / "keys", key_file, data_dir / "backups", backup):
        assert not vault.others_have_access(path), path.name
    if sys.platform == "win32":
        # Only the system, administrators and the owner, and nothing inherited from the parent.
        assert vault._access_list(data_dir / "keys") == "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)"
        assert vault._access_list(key_file) == "D:(A;ID;FA;;;SY)(A;ID;FA;;;BA)(A;ID;FA;;;OW)"
    else:
        assert stat.S_IMODE((data_dir / "keys").stat().st_mode) == 0o700
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert not vault.inspect(database).exposed and "key_access" not in check(database)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_a_readable_key_is_a_warning_with_a_working_fix(database: Path, data_dir: Path) -> None:
    protected_instance(database)
    (data_dir / "keys").chmod(0o755)
    (data_dir / "keys" / "keyring.json").chmod(0o644)

    status, fix = check(database)["key_access"]

    assert status == "warning"
    subprocess.run(["/bin/sh", "-c", fix], check=True)  # noqa: S603
    assert "key_access" not in check(database) and usable(database) == (TOKEN, FEED, PEER_TOKEN)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows access lists")
@pytest.mark.parametrize("exposed", ["keys", "keyring.json"])
def test_a_key_that_a_group_can_read_is_a_warning_on_windows(
    database: Path, monkeypatch: pytest.MonkeyPatch, exposed: str
) -> None:
    protected_instance(database)
    assert not vault.inspect(database).exposed and "key_access" not in check(database)

    def access_list(path: Path) -> str:
        """As Windows describes it. The real access rights stay as they are."""
        return "D:(A;ID;FA;;;OW)" + ("(A;ID;0x1200a9;;;BU)" if path.name == exposed else "")

    monkeypatch.setattr(vault, "_access_list", access_list)

    assert vault.inspect(database) == vault.Protection("ready", current=3, exposed=True)
    status, fix = check(database)["key_access"]
    assert status == "warning" and "Security" in fix


# What stays in the database file ------------------------------------------------


def test_after_the_migration_the_database_file_holds_no_credential_as_entered(
    database: Path, data_dir: Path, run: Run
) -> None:
    legacy_instance(database)
    long_feed = "https://calendar.test/private/" + f"{LONG_MARK}-" * 400  # Longer than a database page.
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "INSERT INTO calendar_sources (name, url, host, external, allow_external, created_at) "
            "VALUES ('Lang', ?, 'calendar.test', 1, 1, 0)",
            (long_feed,),
        )
        db.executemany(  # Enough rows that encrypting them moves rows between pages.
            "INSERT INTO mcp_servers (name, url, token, created_at) "
            "VALUES (?, 'https://127.0.0.1:9/bulk', ?, 0)",
            [(f"Dienst {number}", f"{BULK_MARK}{number:04d}") for number in range(60)],
        )
    marks = [mark.encode() for mark in (TOKEN, FEED, PEER_TOKEN, LONG_MARK, BULK_MARK)]
    assert all(mark in database.read_bytes() for mark in marks)

    code, report = run("secrets", "migrate")

    assert code == 0 and vault.inspect(database) == vault.Protection("ready", current=64)
    assert [path.name for path in data_dir.iterdir() if path.is_file()] == [
        "pebbo.sqlite3"
    ]  # No journal left.
    assert not [mark for mark in marks if mark in instance_bytes(data_dir)]
    # The copy from before the change is complete and still holds them, as the report says.
    [backup] = (data_dir / "backups").iterdir()
    assert all(mark in backup.read_bytes() for mark in marks)
    with closing(sqlite3.connect(backup)) as copy:
        assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert copy.execute("SELECT count(*) FROM mcp_servers").fetchone()[0] == 62
    assert [note for note in report["notes"] if "unencrypted" in note]
    store = Store(database)
    assert [source.url for source in calendar_book(store).sources()] == [FEED, long_feed]
    assert len({server.token for server in store.mcp_servers()}) == 62
    store.close()


def test_a_database_file_that_could_not_be_rewritten_is_remembered_and_finished_later(
    database: Path, data_dir: Path, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy_instance(database)
    with closing(sqlite3.connect(database)) as db, db:
        db.executemany(
            "INSERT INTO mcp_servers (name, url, token, created_at) "
            "VALUES (?, 'https://127.0.0.1:9/bulk', ?, 0)",
            [(f"Dienst {number}", f"{BULK_MARK}{number:04d}") for number in range(60)],
        )
    with closing(sqlite3.connect(database)) as db:
        # An earlier version removed this credential without overwriting it.
        db.execute("PRAGMA secure_delete = OFF")
        row = ("Weg", "https://127.0.0.1:9/gone", f"{GONE_MARK}-" * 5000)
        db.execute("INSERT INTO mcp_servers (name, url, token, created_at) VALUES (?, ?, ?, 0)", row)
        db.commit()
        db.execute("DELETE FROM mcp_servers WHERE name = 'Weg'")
        db.commit()
    clean_up = credentials._clean_up
    busy = sqlite3.connect(database, isolation_level=None)

    def while_in_use(*arguments: Any) -> None:
        busy.execute("BEGIN IMMEDIATE")  # Something else is writing just when the file is to be rewritten.
        clean_up(*arguments)

    monkeypatch.setattr(credentials, "_clean_up", while_in_use)
    monkeypatch.setattr(credentials, "WAIT_SECONDS", 0.2)
    code, report = run("secrets", "migrate")
    busy.execute("ROLLBACK")
    busy.close()

    assert code == 1 and [(item["id"], item["status"]) for item in report["items"]] == [
        ("backup", "created"),
        ("credentials", "changed"),
        ("cleanup", "failed"),
    ]
    assert vault.inspect(database) == vault.Protection("ready", current=63, residue=True)
    assert GONE_MARK.encode() in instance_bytes(data_dir)  # What the rewrite is for.
    assert usable(database) == (TOKEN, FEED, PEER_TOKEN)
    status, fix = check(database)["credentials"]
    assert status == "warning" and "secrets migrate" in fix

    monkeypatch.setattr(credentials, "_clean_up", clean_up)
    code, preview = run("secrets", "migrate", "--dry-run")
    assert code == 0 and [(item["id"], item["status"]) for item in preview["items"]] == [
        ("cleanup", "planned")
    ]
    assert vault.inspect(database).residue
    code, report = run("secrets", "migrate")

    assert code == 0 and [(item["id"], item["status"]) for item in report["items"]] == [
        ("cleanup", "changed")
    ]
    assert vault.inspect(database) == vault.Protection("ready", current=63)
    assert len(list((data_dir / "backups").iterdir())) == 1  # No second copy: no value was changed.
    marks = [mark.encode() for mark in (TOKEN, FEED, PEER_TOKEN, BULK_MARK, GONE_MARK)]
    assert not [mark for mark in marks if mark in instance_bytes(data_dir)]
    assert usable(database) == (TOKEN, FEED, PEER_TOKEN) and check(database)["credentials"] == ("ok", "")


def test_a_changed_or_removed_credential_does_not_stay_in_the_database_file(
    database: Path, data_dir: Path
) -> None:
    legacy_instance(database)  # Stores credentials as they are entered, until it is migrated.
    store = Store(database)
    gone = store.add_mcp_server("Musik", "https://127.0.0.1:9/music", f"{GONE_MARK}-token")
    assert GONE_MARK.encode() in instance_bytes(data_dir)

    change_entry(store, gone.id, token=OTHER_TOKEN)
    assert GONE_MARK.encode() not in instance_bytes(data_dir)
    store.remove_mcp_server(gone.id)
    assert OTHER_TOKEN.encode() not in instance_bytes(data_dir)
    calendar_book(store).delete_source(calendar_book(store).sources()[0].id)
    assert FEED.encode() not in instance_bytes(data_dir)
    store.close()


@pytest.mark.parametrize(
    "error",
    [
        ValueError(f"unknown url type: {FEED!r}"),
        http.client.InvalidURL(f"URL can't contain control characters. {FEED!r}"),
        urllib.error.URLError(f"no host given: {FEED}"),
        urllib.error.HTTPError(FEED, 404, f"Not Found: {FEED}", http.client.HTTPMessage(), None),
        RuntimeError(FEED),
    ],
    ids=lambda error: type(error).__name__,
)
def test_a_failed_calendar_sync_never_stores_or_shows_the_address(database: Path, error: Exception) -> None:
    protected_instance(database)
    store = Store(database)
    [source] = calendar_book(store).sources()

    def fetch(_url: str) -> str:
        raise error

    with pytest.raises(type(error)):
        sync_source(store, source, fetch)

    message = calendar_book(store).sources()[0].last_error
    assert message and "calendar.test" not in message and "synthetic" not in message
    assert ("404" in message) == isinstance(error, urllib.error.HTTPError)
    store.close()
    assert not [secret for secret in SECRETS if secret.encode() in instance_bytes(database.parent)]


def test_a_calendar_that_pebbo_refuses_says_why(database: Path) -> None:
    protected_instance(database)
    store = Store(database)
    [source] = calendar_book(store).sources()

    def fetch(_url: str) -> str:
        raise FeedError("Der Kalender ist zu gross.")

    with pytest.raises(FeedError):
        sync_source(store, source, fetch)
    assert calendar_book(store).sources()[0].last_error == "Der Kalender ist zu gross."
    store.close()


# Several processes at once -------------------------------------------------------


def test_two_key_changes_at_once_run_one_after_the_other_and_lose_no_key(
    database: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    protected_instance(database)
    first_key = key_material(data_dir)
    pause = Pause(monkeypatch, vault, "replace_keyring")  # The first change stops before it saves its key.

    first, first_report = background(lambda: credentials.run("rotate", data_dir))
    assert pause.reached.wait(30)
    second, second_report = background(lambda: credentials.run("rotate", data_dir))
    second.join(0.5)
    assert second.is_alive()  # It waits instead of working with the key file the first is replacing.
    assert key_material(data_dir) == first_key
    pause.go_on.set()

    assert finished(first, second) and first_report[0].ok and second_report[0].ok
    keys = key_material(data_dir)
    assert len(keys) == 3 and keys[2:] == first_key and len(set(keys)) == 3
    assert vault.inspect(database) == vault.Protection("ready", current=3)
    assert usable(database) == (TOKEN, FEED, PEER_TOKEN)


@pytest.mark.parametrize("action", ["migrate", "rotate"])
def test_a_command_changes_nothing_while_another_connection_is_writing(
    database: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    legacy_instance(database) if action == "migrate" else protected_instance(database)
    keys, before = key_material(data_dir), stored(database)
    monkeypatch.setattr(credentials, "WAIT_SECONDS", 0.2)
    with closing(sqlite3.connect(database, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        other.execute("UPDATE mcp_servers SET enabled = 0 WHERE token = ''")

        report = credentials.run(action, data_dir)

        assert not report.ok and [item.id for item in report.items] == ["credentials"]
        assert "Stop Pebbo" in report.items[0].fix
        # Neither a new key nor a copy: both are only made once the database is this command's.
        assert key_material(data_dir) == keys and not (data_dir / "backups").exists()
        other.execute("COMMIT")
    assert stored(database) == before

    report = credentials.run(action, data_dir)

    assert report.ok and vault.inspect(database) == vault.Protection("ready", current=3)
    assert len(key_material(data_dir)) == len(keys) + 1
    assert usable(database) == (TOKEN, FEED, PEER_TOKEN)


def test_a_running_core_waits_for_a_migration_and_then_stores_encrypted(
    database: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy_instance(database)
    store = Store(database)
    pause = Pause(monkeypatch, credentials, "snapshot")  # The migration stops after taking the database.

    migration, report = background(lambda: credentials.run("migrate", data_dir))
    assert pause.reached.wait(30)
    assert store.mcp_servers()[0].token == TOKEN  # Reading goes on while the migration works.
    adding, _added = background(
        lambda: store.add_mcp_server("Musik", "https://127.0.0.1:9/music", OTHER_TOKEN)
    )
    adding.join(0.5)
    assert adding.is_alive()  # Not stored as entered behind the back of the migration.
    pause.go_on.set()

    assert finished(migration, adding) and report[0].ok
    assert vault.inspect(database) == vault.Protection("ready", current=4)
    assert sorted(server.token for server in store.mcp_servers()) == sorted([TOKEN, "", OTHER_TOKEN])
    [backup] = (data_dir / "backups").iterdir()
    assert stored(backup) == [TOKEN, FEED, PEER_TOKEN]  # The state the migration started from.
    store.close()


@pytest.mark.parametrize("action", ["migrate", "rotate"])
def test_a_command_waits_for_what_a_running_core_is_storing(
    database: Path, data_dir: Path, action: str
) -> None:
    legacy_instance(database) if action == "migrate" else protected_instance(database)
    store = Store(database)

    with store.vault.writing() as seal:
        value = seal(OTHER_TOKEN)  # As entered before the migration, or with the key before the change.
        command, report = background(lambda: credentials.run(action, data_dir))
        command.join(0.5)
        assert command.is_alive()
        store._db.execute(
            "INSERT INTO mcp_servers (name, url, token, created_at) "
            "VALUES ('Musik', 'https://127.0.0.1:9', ?, 0)",
            (value,),
        )

    assert finished(command) and report[0].ok
    assert vault.inspect(database) == vault.Protection("ready", current=4)  # The new value was included.
    assert OTHER_TOKEN in [server.token for server in store.mcp_servers()]
    store.close()


@pytest.mark.parametrize("action", ["migrate", "rotate"])
def test_a_command_that_is_stopped_halfway_leaves_everything_readable(
    database: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    legacy_instance(database) if action == "migrate" else protected_instance(database)
    before = stored(database)
    seal = vault.Keyring.seal
    calls: list[str] = []

    def stopped(self: vault.Keyring, value: str) -> str:
        calls.append("seal")
        if len(calls) == 2:
            raise KeyboardInterrupt  # The owner stops the command after the key was saved.
        return seal(self, value)

    monkeypatch.setattr(vault.Keyring, "seal", stopped)
    report = credentials.run(action, data_dir)
    monkeypatch.setattr(vault.Keyring, "seal", seal)

    assert not report.ok and report.items[-1].id == "stopped" and action in report.items[-1].fix
    backups = list((data_dir / "backups").glob("*"))
    assert len(backups) == (1 if action == "migrate" else 0)
    assert all(any(copy.name in note for note in report.notes) for copy in backups)

    assert stored(database) == before and usable(database) == (TOKEN, FEED, PEER_TOKEN)
    halfway = (
        vault.Protection("ready", plain=3) if action == "migrate" else vault.Protection("ready", retired=3)
    )
    assert vault.inspect(database) == halfway
    keys = key_material(data_dir)
    store = Store(database)  # A core that starts now stores new credentials with the key that is there.
    store.add_mcp_server("Musik", "https://127.0.0.1:9/music", OTHER_TOKEN)
    store.close()

    first, second = credentials.run(action, data_dir), credentials.run(action, data_dir)

    assert first.ok and second.ok and vault.inspect(database) == vault.Protection("ready", current=4)
    assert key_material(data_dir)[-len(keys) :] == keys  # No key was lost on the way.
    assert usable(database) == (TOKEN, FEED, PEER_TOKEN)


def test_a_change_that_fails_while_storing_is_undone_completely(database: Path) -> None:
    store = Store(database)
    peers = Peers(store, "Zuhause", ADDRESS, transport=unreachable)
    code = peers.invite()

    with pytest.raises(sqlite3.IntegrityError), store.vault.writing() as seal:
        store._db.execute("DELETE FROM peer_invites")
        store._db.execute(
            "INSERT INTO mcp_servers (name, url, token, created_at) "
            "VALUES ('Musik', 'https://127.0.0.1:9', ?, 0)",
            (seal(TOKEN),),
        )
        store._db.execute("INSERT INTO mcp_servers (name, url, token, created_at) VALUES (NULL, NULL, '', 0)")

    assert stored(database) == [] and store.mcp_servers() == []
    assert peers.accept(code, "Büro", "http://10.0.0.5:8100", PEER_TOKEN)  # The code was not used up.
    store.close()


# Power failures and backups ---------------------------------------------------------


@pytest.mark.parametrize("action", ["migrate", "rotate"])
def test_a_command_that_was_killed_while_writing_is_finished_by_repeating_it(
    database: Path, data_dir: Path, run: Run, action: str
) -> None:
    before = cut_off(action, database)
    keys = key_material(data_dir)

    code, report = run("secrets", action)

    assert code == 0 and report["ok"]
    assert vault.inspect(database) == vault.Protection("ready", current=103)
    assert usable(database) == (TOKEN, FEED, PEER_TOKEN)
    assert key_material(data_dir) == keys  # The key from the first attempt is used, none was lost.
    assert not database.with_name("pebbo.sqlite3-journal").exists()
    if action == "migrate":
        # Both copies hold the complete state from before, not the half written one.
        copies = list((data_dir / "backups").iterdir())
        assert len(copies) == 2 and all(stored(copy) == before for copy in copies)
        assert BULK_MARK.encode() not in instance_bytes(data_dir)
    assert run("secrets", action)[0] == 0


def test_a_migration_that_was_killed_while_rewriting_the_file_is_finished_by_repeating_it(
    database: Path, data_dir: Path, run: Run
) -> None:
    cut_off("migrate", database, "cleanup")

    code, report = run("secrets", "migrate")

    # The values were already encrypted and stay so. Only the rewrite is done again.
    assert code == 0 and [(item["id"], item["status"]) for item in report["items"]] == [
        ("cleanup", "changed")
    ]
    assert vault.inspect(database) == vault.Protection("ready", current=103)
    assert usable(database) == (TOKEN, FEED, PEER_TOKEN)
    with closing(sqlite3.connect(database)) as db:
        assert not db.execute("SELECT 1 FROM mcp_servers WHERE url LIKE '%x'").fetchall()


@pytest.mark.parametrize("action", ["migrate", "rotate"])
def test_after_a_kill_the_doctor_and_a_preview_only_read_and_say_what_to_do(
    database: Path, data_dir: Path, run: Run, action: str
) -> None:
    before = cut_off(action, database)
    on_disk = files(data_dir)

    code, preview = run("secrets", action, "--dry-run")
    assert code == 1 and [item["id"] for item in preview["items"]] == ["database"]
    assert "interrupted" in preview["items"][0]["message"] and "-journal" in preview["items"][0]["fix"]
    [item] = doctor._database(database, data_dir)
    assert item.status == "warning" and "interrupted" in item.message
    assert "Start Pebbo" in item.fix and "-journal" in item.fix
    assert check(database)["credentials"] == ("skipped", "")
    assert files(data_dir) == on_disk

    Store(database).close()  # What starting Pebbo does first.

    assert stored(database) == before and usable(database) == (TOKEN, FEED, PEER_TOKEN)
    assert doctor._database(database, data_dir)[0].status == "ok"


def test_going_back_after_a_kill_takes_the_journal_away_with_its_database(
    database: Path, data_dir: Path, tmp_path: Path
) -> None:
    before = cut_off("migrate", database)
    [backup] = (data_dir / "backups").iterdir()
    copy, aside = backup.read_bytes(), tmp_path / "aside"
    aside.mkdir()

    # The steps of the report and of the documentation.
    for path in [database, *data_dir.glob("pebbo.sqlite3-*")]:
        path.rename(aside / path.name)
    shutil.copyfile(backup, database)

    assert usable(database) == (TOKEN, FEED, PEER_TOKEN) and stored(database) == before
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert backup.read_bytes() == copy
    Store(aside / "pebbo.sqlite3").close()  # Kept together, the earlier files can still be recovered.
    assert stored(aside / "pebbo.sqlite3") == before


def test_a_copy_that_was_cut_off_is_no_backup_and_is_reported(
    database: Path, data_dir: Path, run: Run
) -> None:
    legacy_instance(database)
    killed("migrate", data_dir, "copy")

    [unfinished] = (data_dir / "backups").iterdir()
    assert unfinished.name.endswith(".sqlite3.unfinished") and not vault.others_have_access(unfinished)
    assert stored(database) == [TOKEN, FEED, PEER_TOKEN] and not (data_dir / "keys").exists()
    status, fix = check(database)["unfinished_copies"]
    assert status == "warning" and "Delete" in fix and COPIES not in check(database)

    code, _report = run("secrets", "migrate")

    assert code == 0 and unfinished.exists()  # Another command could still be writing it.
    [backup] = (data_dir / "backups").glob("*.sqlite3")
    assert stored(backup) == [TOKEN, FEED, PEER_TOKEN]
    assert {"unfinished_copies", COPIES} <= set(check(database))


def test_every_name_is_told_that_a_failed_copy_with_credentials_still_has(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy_instance(database)
    names: list[str] = []

    def both_names(source: Path, target: Path, *_: object) -> None:
        # As outside Windows, where the copy has two names until the first one is gone.
        shutil.copyfile(source, target)
        names.extend((source.name, target.name))
        # From here on nothing works any more.
        monkeypatch.setattr(vault, "sync_directory", refuse)
        monkeypatch.setattr(Path, "unlink", refuse)

    def refuse(*_: object, **__: object) -> None:
        raise OSError("synthetic")

    monkeypatch.setattr("pebbo.files.give_name", both_names)
    with pytest.raises(vault.VaultError) as raised:
        credentials.snapshot(database, "test")
    assert len(names) == 2 and all(f"{name}," in f"{raised.value}," for name in names)


@pytest.mark.parametrize("removable", [True, False])
@pytest.mark.parametrize("error", [KeyboardInterrupt(), sqlite3.OperationalError("disk full")])
def test_a_copy_that_fails_or_is_stopped_is_removed_or_named(
    database: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch, error: BaseException, removable: bool
) -> None:
    legacy_instance(database)
    before = database.read_bytes()
    unlink = Path.unlink

    def fail(*_arguments: Any) -> None:
        raise error

    def refuse(self: Path, missing_ok: bool = False) -> None:
        if self.name.endswith(".unfinished"):
            raise PermissionError
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr("pebbo.files.give_name", fail)
    if not removable:
        monkeypatch.setattr(Path, "unlink", refuse)
    report = credentials.run("migrate", data_dir)
    monkeypatch.undo()

    assert not report.ok and database.read_bytes() == before and not (data_dir / "keys").exists()
    left = list((data_dir / "backups").iterdir())
    assert len(left) == (0 if removable else 1)
    named = any("unfinished" in item.message for item in report.items)
    assert named == (not removable and isinstance(error, sqlite3.Error))
    assert ("unfinished_copies" in check(database)) == (not removable)


def test_the_migration_clears_earlier_calendar_errors_only_with_a_copy(
    database: Path, data_dir: Path, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy_instance(database)
    quoted = f"unknown url type: {FEED}"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE calendar_sources SET last_error = ?", (quoted,))

    def errors(path: Path) -> list[str | None]:
        with closing(sqlite3.connect(path)) as db:
            return [row[0] for row in db.execute("SELECT last_error FROM calendar_sources")]

    code, preview = run("secrets", "migrate", "--dry-run")
    assert code == 0 and "calendar_errors" in [item["id"] for item in preview["items"]]
    with monkeypatch.context() as broken:
        broken.setattr("pebbo.files.give_name", lambda *_: (_ for _ in ()).throw(OSError()))
        assert run("secrets", "migrate")[0] == 1
    assert errors(database) == [quoted]

    code, report = run("secrets", "migrate")

    assert code == 0 and ("calendar_errors", "changed") in [(i["id"], i["status"]) for i in report["items"]]
    assert errors(database) == [None] and b"synthetic-feed" not in instance_bytes(data_dir)
    [backup] = (data_dir / "backups").iterdir()
    assert errors(backup) == [quoted]


def test_without_a_stored_credential_the_migration_does_not_claim_to_have_cleaned_up(
    database: Path, run: Run
) -> None:
    Store(database).close()
    before = database.read_bytes()

    code, report = run("secrets", "migrate")

    assert code == 0 and "not rewritten" in report["items"][0]["message"]
    assert database.read_bytes() == before


def test_the_key_and_the_copy_are_written_to_the_disk_before_they_are_needed(
    database: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy_instance(database)
    events: list[str] = []
    sync, reseal = vault.sync_directory, credentials._reseal

    def synced(path: Path) -> None:
        events.append(path.name)
        sync(path)

    def resealing(*arguments: Any) -> int:
        events.append("values")
        return reseal(*arguments)

    monkeypatch.setattr(vault, "sync_directory", synced)
    monkeypatch.setattr(credentials, "_reseal", resealing)

    assert credentials.run("migrate", data_dir).ok
    assert events.index("backups") < events.index("keys") < events.index("values")
    assert events.count("values") == 1 and events[-1] == "values"

    events.clear()
    assert credentials.run("rotate", data_dir).ok
    assert events == ["keys", "values"]


def test_the_interface_for_backups_takes_relative_paths(
    database: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    protected_instance(database)
    monkeypatch.chdir(data_dir)
    relative = Path("pebbo.sqlite3")

    assert vault.inspect(relative) == vault.Protection("ready", current=3)
    assert vault.inspect(relative, Path("keys")) == vault.Protection("ready", current=3)
    copy = credentials.snapshot(relative, "manual")
    assert copy.parent == Path("backups") and stored(copy) == stored(database)
    assert vault.export_keyring(Path("keys")) == (data_dir / "keys" / "keyring.json").read_bytes()
    assert vault.inspect(Path("nothing-here.sqlite3")) == vault.Protection("ready")
    report: Report = credentials.run("rotate", Path("."))
    assert report.ok and vault.inspect(relative) == vault.Protection("ready", current=3)


# The command line ---------------------------------------------------------------


def test_the_command_reports_what_it_cannot_do(
    database: Path, data_dir: Path, run: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    code, report = run("secrets", "migrate")
    assert code == 1 and report["items"][0]["id"] == "database" and not data_dir.exists()

    with pytest.raises(SystemExit) as stopped:
        main(["secrets", TOKEN, "--data-dir", str(data_dir)])
    assert stopped.value.code == 2 and TOKEN not in capsys.readouterr().err

    legacy_instance(database)
    assert main(["secrets", "migrate", "--data-dir", str(data_dir)]) == 0
    text = capsys.readouterr().out
    assert "[created] backup" in text and "[changed] credentials" in text
    assert not [secret for secret in (*SECRETS, *key_material(data_dir)) if secret in text]

    database.write_bytes(b"damaged " * 200)
    code, report = run("secrets", "migrate")
    assert code == 1 and report["items"][0]["status"] == "failed"
    assert check(database)["credentials"] == ("skipped", "")
