"""A restored instance whose backup holds an address or a setting Pebbo no longer accepts.

It stays held back like every restore, nothing in it is contacted, and nothing is corrected that the
owner did not name. Every instance here is a fresh temporary directory with made-up people, and the
only service is a stand-in on 127.0.0.1 with a port of its own that must stay unasked.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from test_backup import clean_process, data_dir, database, items, password_file, target, text
from test_credentials import cut_off
from test_restore import Cli, cli, home_network, inside, into, message, release, sql
from test_stored_addresses import (
    EVERYWHERE,
    MODEL,
    SECRET,
    Worker,
    lookups,
    probes,
    store_as_before,
    this_computer,
    worker,
)

from pebbo import restored
from pebbo.__main__ import main
from pebbo.models_router import ModelRouter
from pebbo.setup import doctor as checks
from pebbo.setup import models
from pebbo.store import Store

# The fixtures of the backup, restore and stored address tests.
__all__ = ["clean_process", "cli", "data_dir", "database", "home_network", "into", "lookups"]
__all__ += ["password_file", "probes", "target", "worker"]

Output = pytest.CaptureFixture[str]
Held = Callable[[dict[str, Any]], Path]


@pytest.fixture
def hold(
    lookups: list[str], database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, worker: Worker
) -> Held:
    """Restore a backup an earlier version could have written, with these settings. Nobody released it.

    The name service is watched from before the first command, which installs the network guard.
    """

    def restore(stored: dict[str, Any]) -> Path:
        with closing(Store(database)) as store:
            store.add_person("Sam", "owner")
            ModelRouter(store, this_computer())
            store_as_before(store, f"http://worker.test:{worker.port}/v1?key={SECRET}", "Gaming-PC")
        content = json.dumps({"version": 1, "settings": stored})
        (data_dir / "settings.json").write_text(content, encoding="utf-8")
        # Making, checking and restoring a backup go on with settings Pebbo cannot use, and say so.
        code, report = cli("create", target, "--data-dir", data_dir)
        assert code == 0 and items(report)["settings"] == "warning" and unseen(text(report))
        code, report = cli("verify", target, "--data-dir", data_dir)
        assert code == 0 and items(report)["settings"] == "warning" and unseen(text(report))
        code, report = cli("restore", target, "--into", into)
        assert code == 0 and items(report)["settings"] == "warning" and unseen(text(report))
        return into

    return restore


@pytest.fixture
def held(hold: Held, worker: Worker) -> Path:
    stored = {
        # Both were accepted once. The second has nothing to do with addresses.
        "llm_base_url": f"http://{EVERYWHERE}:{worker.port}/v1?key={SECRET}",
        "timezone": f"Nowhere/{SECRET}",
        "port": 8200,
        "my_own_note": "kept",
    }
    return hold(stored)


def unseen(shown: str) -> bool:
    """Whether nothing of the stored addresses and values was repeated."""
    return not [part for part in (SECRET, "worker.test", EVERYWHERE, "Nowhere") if part in shown]


def command(capsys: Output, *words: str | Path) -> tuple[int, str]:
    code = main([*map(str, words)])
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def doctor(capsys: Output, directory: Path) -> tuple[int, dict[str, Any]]:
    code, shown = command(capsys, "doctor", "--json", "--data-dir", directory)
    assert unseen(shown)
    return code, json.loads(shown)


def test_a_restore_with_addresses_from_before_stays_held_and_contacts_nothing(
    held: Path, cli: Cli, worker: Worker, lookups: list[str], capsys: Output
) -> None:
    before = inside(held)

    code, report = doctor(capsys, held)
    assert code == 1 and items(report)["restore"] == "error" and items(report)["settings"] == "error"
    assert not [name for name in items(report) if name.startswith(("compute_device", "language_model"))]
    assert not {"port", "control_centre", "web_app", "home_assistant"} & set(items(report))

    for words in (["serve"], ["download-models"], ["setup", "--download-models"]):
        code, shown = command(capsys, *words, "--data-dir", held)
        assert code == 2 and "backup review" in shown and unseen(shown)

    # The review names the settings without their values and how to replace exactly these.
    code, report = cli("review", "--data-dir", held)
    assert code == 1 and items(report) == {"settings": "failed"} and unseen(text(report))
    assert "llm_base_url" in message(report, "settings") and "timezone" in message(report, "settings")
    assert "setup --set NAME=VALUE" in report["items"][0]["fix"]
    code, report = cli("release", "--data-dir", held, "--reviewed", "0000-0000-0000")
    assert code == 1 and unseen(text(report))

    assert inside(held) == before and restored.standing(held / "pebbo.sqlite3") == "held"
    assert worker.requests == [] and lookups == []


def test_setup_replaces_only_the_setting_it_names_in_a_held_instance(
    held: Path, cli: Cli, worker: Worker, lookups: list[str], capsys: Output
) -> None:
    before = inside(held)
    address = ["--set", f"llm_base_url={worker.url}"]

    # The other value from before is neither repaired nor dropped along the way.
    for words in ([], ["--set", "port=8300"], address, ["--unset", "timezone"]):
        code, shown = command(capsys, "setup", "--json", "--data-dir", held, *words)
        assert code == 2 and unseen(shown) and inside(held) == before

    code, shown = command(capsys, "setup", "--json", "--data-dir", held, *address, "--unset", "timezone")
    assert code == 0 and unseen(shown)
    [following] = json.loads(shown)["next"]
    assert "backup review" in following
    saved = json.loads((held / "settings.json").read_text(encoding="utf-8"))["settings"]
    assert saved == {"llm_base_url": worker.url, "port": 8200, "my_own_note": "kept"}
    assert (held / "settings.json.bak").read_bytes() == before["settings.json"]
    # Still held, and the address the owner just named was not asked either.
    assert restored.standing(held / "pebbo.sqlite3") == "held"
    code, shown = command(capsys, "serve", "--data-dir", held)
    assert code == 2 and "backup review" in shown
    code, report = doctor(capsys, held)
    # The settings can be read again. What Pebbo does not know in them is only mentioned.
    assert code == 1 and items(report)["restore"] == "error" and items(report)["settings"] == "warning"
    assert not [name for name in items(report) if name.startswith(("compute_device", "language_model"))]
    assert worker.requests == [] and lookups == []

    # Now the review can be read. The computer is listed without what was stored as its address.
    code, report = cli("review", "--data-dir", held)
    assert code == 0 and unseen(text(report)) and items(report)["computer-1"] == "warning"
    computer = message(report, "computer-1")
    assert "Gaming-PC" in computer and "no longer accepts" in computer
    assert f"127.0.0.1:{worker.port}" in message(report, "setting-llm_base_url")


@pytest.mark.parametrize("left_out", [False, True])
def test_a_released_computer_with_an_address_from_before_waits_for_its_owner(
    held: Path, cli: Cli, worker: Worker, lookups: list[str], capsys: Output, left_out: bool
) -> None:
    database = held / "pebbo.sqlite3"
    stored = sql(database, "SELECT base_url FROM compute_devices")
    change = ["--set", f"llm_base_url={worker.url}", "--unset", "timezone"]
    assert command(capsys, "setup", "--json", "--data-dir", held, *change)[0] == 0

    code, report = release(cli, held, *(["--without", "computer-1"] if left_out else []))

    assert code == 0 and unseen(text(report)) and restored.standing(database) == "free"
    if left_out:
        assert sql(database, "SELECT count(*) FROM compute_devices") == [(0,)]
        assert models.waiting_devices(database) == []
    else:
        # Nothing was converted for the owner: the entry is as it was stored and is not used.
        assert sql(database, "SELECT base_url FROM compute_devices") == stored
        assert models.waiting_devices(database) == [1] and models.compute_devices(database) == []
        with closing(Store(database)) as store:
            router = ModelRouter(store, this_computer())
            router.refresh()
            [_this, device] = router.devices()
            assert device.needs_address and device.base_url == "" and router.current().id == 0
    assert worker.requests == [] and lookups == []


@pytest.mark.parametrize("state", ["unreadable", "interrupted"])
def test_a_database_nobody_can_read_gets_no_repair_and_no_contact(
    database: Path, worker: Worker, lookups: list[str], capsys: Output, state: str
) -> None:
    directory = database.parent
    if state == "interrupted":
        cut_off("migrate", database)
    else:
        directory.mkdir()
        database.write_bytes(b"synthetic, not a database")
    stored = {"llm_base_url": f"http://{EVERYWHERE}:{worker.port}/v1?key={SECRET}"}
    (directory / "settings.json").write_text(json.dumps({"settings": stored}), encoding="utf-8")
    before = inside(directory)
    assert restored.standing(database) == state

    code, report = doctor(capsys, directory)
    assert code == 1 and items(report)["restore"] == "error" and items(report)["settings"] == "error"
    assert not [name for name in items(report) if name.startswith(("compute_device", "language_model"))]

    # Nobody can tell whether it is held back, so not even the setting the owner names is replaced.
    replace = ["--set", f"llm_base_url={worker.url}"]
    code, shown = command(capsys, "setup", "--json", "--data-dir", directory, *replace)
    assert code == 1 and unseen(shown) and items(json.loads(shown))["settings"] == "failed"
    after = inside(directory)
    assert after["settings.json"] == before["settings.json"] and "settings.json.bak" not in after
    if state == "unreadable":
        assert after == before and restored.standing(database) == state
    assert worker.requests == [] and lookups == []


def test_a_broken_pair_of_coordinates_is_corrected_in_a_held_instance(
    hold: Held,
    cli: Cli,
    worker: Worker,
    lookups: list[str],
    probes: list[tuple[Any, ...]],
    capsys: Output,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configured = {"llm_base_url": worker.url, "llm_model": MODEL, "port": 8200, "whisper_device": "cpu"}
    held = hold(configured | {"latitude": SECRET, "longitude": "8.5"})
    before = inside(held)

    # Held back and with a setting nobody can use: nothing is asked, not even what was configured.
    code, report = doctor(capsys, held)
    assert code == 1 and items(report)["restore"] == "error" and items(report)["settings"] == "error"
    code, report = cli("review", "--data-dir", held)
    assert code == 1 and "latitude" in message(report, "settings") and unseen(text(report))
    assert "set together" not in message(report, "settings")
    # Naming the other half or another setting repairs nothing.
    for words in (["--set", "longitude=9"], ["--unset", "longitude"], ["--set", "port=8300"]):
        code, shown = command(capsys, "setup", "--json", "--data-dir", held, *words)
        assert code == 2 and unseen(shown) and inside(held) == before

    code, shown = command(capsys, "setup", "--json", "--data-dir", held, "--set", "latitude=47")
    assert code == 0 and unseen(shown)
    saved = json.loads((held / "settings.json").read_text(encoding="utf-8"))["settings"]
    assert saved == configured | {"latitude": "47", "longitude": "8.5"}
    # The earlier file is kept and named, and the instance is as held back as before.
    assert (held / "settings.json.bak").read_bytes() == before["settings.json"]
    assert [note for note in json.loads(shown)["notes"] if "settings.json.bak" in note and "latitude" in note]
    assert restored.standing(held / "pebbo.sqlite3") == "held"
    code, report = doctor(capsys, held)
    assert code == 1 and items(report)["restore"] == "error" and items(report)["settings"] == "ok"
    assert probes == [] and worker.requests == [] and lookups == []

    # Released, the doctor asks what the settings say, and here only the recorders hear it.
    assert release(cli, held)[0] == 0
    monkeypatch.setattr(checks, "_graphics_card", lambda *_: [])
    code, report = doctor(capsys, held)
    assert ("models", worker.url) in probes and ("bind", "127.0.0.1", 8200) in probes
    assert items(report)["language_model"] == "ok" and items(report)["compute_device_1"] == "warning"
    assert "not_checked" not in items(report) and worker.requests == [] and lookups == []
