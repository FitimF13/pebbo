"""A restored instance whose backup holds an address or a setting Pebbo no longer accepts.

It stays held back like every restore, nothing in it is contacted, and nothing is corrected that the
owner did not name. Every instance here is a fresh temporary directory with made-up people, and the
only service is a stand-in on 127.0.0.1 with a port of its own that must stay unasked.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
from collections.abc import Callable
from contextlib import closing
from itertools import combinations, product
from pathlib import Path
from typing import Any

import pytest
from test_backup import clean_process, data_dir, database, items, password_file, target, text
from test_credentials import add_many, cut_off, killed
from test_restore import Cli, cli, home_network, inside, into, message, release, sql
from test_stored_addresses import (
    EARLIER,
    EVERYWHERE,
    MODEL,
    NETWORK_MODEL,
    NETWORK_VOICE,
    SECRET,
    Worker,
    looked_at,
    lookups,
    probes,
    store_as_before,
    this_computer,
    worker,
)

from pebbo import restored, settings
from pebbo.__main__ import main
from pebbo.models_router import ModelRouter
from pebbo.setup import credentials, models
from pebbo.setup import doctor as checks
from pebbo.setup.install import replace_unusable
from pebbo.store import Store

# The fixtures of the backup, restore and stored address tests.
__all__ = ["clean_process", "cli", "data_dir", "database", "home_network", "into", "lookups"]
__all__ += ["looked_at", "password_file", "probes", "target", "worker"]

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
        assert code == 0, text(report)
        assert items(report)["settings"] == "warning" and unseen(text(report))
        code, report = cli("verify", target, "--data-dir", data_dir)
        assert code == 0, text(report)
        assert items(report)["settings"] == "warning" and unseen(text(report))
        code, report = cli("restore", target, "--into", into)
        assert code == 0, text(report)
        assert items(report)["settings"] == "warning" and unseen(text(report))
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
    values = (SECRET, "worker.test", EVERYWHERE, "Nowhere", "synthetic.invalid", EARLIER)
    return not [part for part in values if part in shown]


def command(capsys: Output, *words: str | Path) -> tuple[int, str]:
    """A command in a process of its own, as far as the environment goes."""
    before = dict(os.environ)
    code = main([*map(str, words)])
    os.environ.clear()  # The doctor applies the stored settings, and a real process ends here.
    os.environ.update(before)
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
    assert "setup --set timezone=VALUE --set llm_base_url=VALUE" in report["items"][0]["fix"]
    code, report = cli("release", "--data-dir", held, "--reviewed", "0000-0000-0000")
    assert code == 1 and items(report) == {"settings": "failed"} and unseen(text(report))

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


# The speech language and its models ---------------------------------------------

SPEECH_CHECKS = {"graphics_card", "speech_models", "speaker_model", "language_model", "port", "web_app"}


def advice(report: dict[str, Any]) -> str:
    """Every fix of a report. A held instance refuses the start and the download."""
    return " ".join(item.get("fix") or "" for item in report["items"])


def test_speech_settings_of_another_computer_keep_a_restore_held_until_each_is_named(
    hold: Held,
    cli: Cli,
    worker: Worker,
    lookups: list[str],
    probes: list[tuple[Any, ...]],
    looked_at: list[str],
    capsys: Output,
) -> None:
    configured = {"llm_base_url": worker.url, "llm_model": MODEL, "port": 8200, "whisper_device": "cpu"}
    unusable = {"language": SECRET, "whisper_cpu_model": NETWORK_MODEL, "tts_voice": NETWORK_VOICE}
    held = hold(configured | unusable)
    before = inside(held)

    # Nothing stands in for them: not German, not the usual model, and no path is followed.
    code, report = doctor(capsys, held)
    assert code == 1 and items(report)["restore"] == "error" and items(report)["settings"] == "error"
    assert "language" not in items(report) and not SPEECH_CHECKS & set(items(report))
    assert "German" not in text(report) and "download" not in advice(report)
    code, report = cli("review", "--data-dir", held)
    assert code == 1 and items(report) == {"settings": "failed"} and unseen(text(report))
    assert not [name for name in unusable if name not in message(report, "settings")]
    assert (
        "setup --set language=VALUE --set whisper_cpu_model=VALUE --set tts_voice=VALUE"
        in report["items"][0]["fix"]
    )

    # A call that leaves one of them out changes nothing.
    some = ["--set", "language=en", "--unset", "tts_voice"]
    code, shown = command(capsys, "setup", "--json", "--data-dir", held, *some)
    assert code == 2 and unseen(shown) and inside(held) == before
    code, shown = command(
        capsys, "setup", "--json", "--data-dir", held, *some, "--unset", "whisper_cpu_model"
    )
    assert code == 0 and unseen(shown)
    saved = json.loads((held / "settings.json").read_text(encoding="utf-8"))["settings"]
    assert saved == configured | {"language": "en"}
    assert (held / "settings.json.bak").read_bytes() == before["settings.json"]
    assert restored.standing(held / "pebbo.sqlite3") == "held"

    # Now the language is the owner's choice, so the doctor names it. Its advice is a command the
    # held instance accepts, and the models wait for the release.
    code, report = doctor(capsys, held)
    assert code == 1 and items(report)["restore"] == "error" and items(report)["settings"] == "ok"
    assert items(report)["language"] == "warning" and not SPEECH_CHECKS & set(items(report))
    assert "download" not in advice(report) and " serve" not in advice(report)
    [language] = [item["fix"] for item in report["items"] if item["id"] == "language"]
    assert "setup --set language=de" in language
    code, shown = command(capsys, "setup", "--json", "--data-dir", held, "--set", "language=de")
    assert code == 0 and restored.standing(held / "pebbo.sqlite3") == "held"
    code, report = doctor(capsys, held)
    assert code == 1 and items(report)["language"] == "ok"
    assert cli("review", "--data-dir", held)[0] == 0
    assert probes == [] and worker.requests == [] and lookups == [] and looked_at == []


def test_a_folder_of_the_earlier_computer_is_looked_for_only_after_the_release(
    hold: Held,
    cli: Cli,
    worker: Worker,
    lookups: list[str],
    probes: list[tuple[Any, ...]],
    looked_at: list[str],
    capsys: Output,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = str(tmp_path / EARLIER / "whisper")
    configured = {"llm_base_url": worker.url, "llm_model": MODEL, "port": 8200, "whisper_device": "cpu"}
    configured |= {"whisper_cpu_model": folder, "language": "en"}
    held = hold(configured | {"timezone": f"Nowhere/{SECRET}"})

    # The folder is a usable setting. Next to one that is not, the doctor names no language either.
    code, report = doctor(capsys, held)
    assert code == 1 and items(report)["settings"] == "error" and "language" not in items(report)
    assert not SPEECH_CHECKS & set(items(report))
    assert command(capsys, "setup", "--json", "--data-dir", held, "--unset", "timezone")[0] == 0

    # Held back with settings that can be read: the language is named, the folder is not looked for.
    code, report = doctor(capsys, held)
    assert code == 1 and items(report)["restore"] == "error" and items(report)["settings"] == "ok"
    assert items(report)["language"] == "warning" and not SPEECH_CHECKS & set(items(report))
    assert "download" not in advice(report) and " serve" not in advice(report)
    assert probes == [] and looked_at == [] and worker.requests == [] and lookups == []

    # Released, the doctor asks where the model is, and here only the recorder hears it.
    assert release(cli, held)[0] == 0
    assert looked_at == []  # The review reads the setting as text and does not look for the folder.
    monkeypatch.setattr(checks, "_graphics_card", lambda *_: [])
    code, report = doctor(capsys, held)
    assert ("speech_model", folder) in probes and "speech_models" in items(report)
    assert looked_at == [] and worker.requests == [] and lookups == []


# Advice that can be followed -----------------------------------------------------

LATER = "Once the database can be read: "
# A value Pebbo accepts for each setting the advice can name, in place of VALUE.
USABLE = {
    "language": "de",
    "timezone": "Europe/Zurich",
    "llm_base_url": "http://127.0.0.1:9/v1",
    "latitude": "47",
    "longitude": "8",
    "tts_voice": "vera",
    "port": "8200",
}
# What is stored next to usable settings. None: there is no settings file.
ADVISED: dict[str, dict[str, Any] | None] = {
    "a usable language": {"language": "en"},
    "an unusable address": {"llm_base_url": f"http://{EVERYWHERE}:9/v1?key={SECRET}"},
    "two unusable settings": {"language": SECRET, "timezone": f"Nowhere/{SECRET}"},
    "no settings file": None,
    # Only valid together, so one call has to name both, whichever half is wrong or missing.
    "an unusable latitude": {"latitude": SECRET, "longitude": "8"},
    "an unusable longitude": {"latitude": "47", "longitude": SECRET},
    "an unusable pair": {"latitude": SECRET, "longitude": SECRET},
    "half a pair": {"longitude": "8"},
    # Setup refuses the file for the list, whatever else a call names.
    "a list next to an unusable language": {"port": [8123], "language": SECRET},
}
STATES = ["free", "held", "interrupted", "held and interrupted", "unreadable", "missing"]


def setup_calls(fix: str) -> list[list[str]]:
    """The setup calls a fix names, exactly as it names them, with a usable value for each VALUE."""
    calls = []
    for found in re.finditer(r"pebbo setup(?= --| or |[.,]| *$)", fix):
        # Read like a shell, but only as far as the options go: the text after them is prose.
        words = shlex.shlex(fix[found.end() :], posix=True)
        words.whitespace_split, words.escape = True, ""
        call: list[str] = []
        while (option := words.get_token()) in ("--set", "--unset"):
            name, equals, value = str(words.get_token()).partition("=")
            call += [option, f"{name}={USABLE[name] if value == 'VALUE' else value}" if equals else name]
        calls.append(call)
    return calls


@pytest.fixture
def in_state(
    hold: Held, into: Path, database: Path, capsys: Output, monkeypatch: pytest.MonkeyPatch
) -> Callable[[str], Path]:
    """An instance in one of ``STATES``. Neither the core nor a download starts in it."""
    monkeypatch.setattr(checks, "_graphics_card", lambda *_: [])
    monkeypatch.setattr("pebbo.__main__._serve", lambda: 0)
    monkeypatch.setattr("pebbo.__main__._download_models", lambda: 0)

    def make(state: str) -> Path:
        directory = database.parent
        if state.startswith("held"):
            directory = hold({"timezone": f"Nowhere/{SECRET}"})
            if state == "held and interrupted":
                add_many(directory / "pebbo.sqlite3")
                assert credentials.run("migrate", directory).ok
                killed("rotate", directory, "values")
        elif state == "interrupted":
            cut_off("migrate", database)
        elif state == "free":
            assert command(capsys, "setup", "--data-dir", directory)[0] == 0
        else:
            directory.mkdir()
            if state == "unreadable":
                database.write_bytes(b"synthetic, not a database")
        found = {"missing": "free", "held and interrupted": "interrupted"}.get(state, state)
        assert restored.standing(directory / "pebbo.sqlite3") == found
        return directory

    return make


@pytest.mark.parametrize("case", ADVISED)
@pytest.mark.parametrize("state", STATES)
def test_setup_accepts_every_call_the_advice_names_or_the_advice_says_what_comes_first(
    in_state: Callable[[str], Path],
    cli: Cli,
    worker: Worker,
    lookups: list[str],
    probes: list[tuple[Any, ...]],
    capsys: Output,
    tmp_path: Path,
    state: str,
    case: str,
) -> None:
    directory = in_state(state)
    file = directory / "settings.json"
    file.unlink(missing_ok=True)
    configured = {"llm_base_url": worker.url, "llm_model": MODEL, "whisper_device": "cpu"}
    if (values := ADVISED[case]) is not None:
        file.write_text(json.dumps({"version": 1, "settings": configured | values}), encoding="utf-8")
    copies = iter(range(1000))

    def copy(source: Path) -> Path:
        return Path(shutil.copytree(source, tmp_path / f"copy{next(copies)}"))

    def accepted(place: Path, words: list[str]) -> bool:
        return command(capsys, "setup", "--json", "--data-dir", place, *words)[0] == 0

    # What every command says to do, with the instance as that command left it. Some of them undo a
    # change that was cut off, and the refusal of a call that names too little is advice as well.
    advised: list[tuple[Path, str]] = []
    place = copy(directory)
    _code, report = doctor(capsys, place)
    advised += [(place, item["fix"]) for item in report["items"]]
    assert ("language" in items(report)) == (
        case in ("a usable language", "no settings file") and state in ("free", "held", "missing")
    )
    calls = [[], ["--set", "port=8300"]]
    if "longitude" in (values or {}):
        calls += [["--unset", "latitude"], ["--unset", "longitude"], ["--set", "latitude=46"]]
    for words in calls:
        place = copy(directory)
        _code, shown = command(capsys, "setup", "--json", "--data-dir", place, *words)
        assert unseen(shown)
        advised += [(place, error) for error in json.loads(shown).get("errors", [])]
    for name in ("serve", "download-models"):
        place = copy(directory)
        _code, shown = command(capsys, name, "--data-dir", place)
        assert unseen(shown)
        advised += [(place, line.removeprefix(f"pebbo {name}: ")) for line in shown.splitlines()]
    for action in ("migrate", "rotate"):
        place = copy(directory)
        _code, shown = command(capsys, "secrets", action, "--json", "--data-dir", place)
        assert unseen(shown)
        advised += [(place, item["fix"]) for item in json.loads(shown)["items"]]
    for arguments in (["review"], ["create", tmp_path / "advice.backup"]):
        place = copy(directory)
        _code, report = cli(str(arguments[0]), *arguments[1:], "--data-dir", place)
        assert unseen(text(report))
        advised += [(place, item["fix"]) for item in report["items"]]

    named = 0
    for left, fix in dict.fromkeys(advised):
        # Without the directory, a call would change the usual instance and not this one.
        assert fix.count("pebbo setup") <= fix.count("--data-dir"), fix
        # "Then run setup" comes after one of the corrections before it, and is no way of its own.
        corrections, _, then = fix.partition(" Then run ")
        for words in setup_calls(corrections):
            named += 1
            place = copy(left)
            taken = accepted(place, words)
            if fix.startswith(LATER):
                # Only an instance that turns out to be held back takes the call right away.
                assert taken == (state == "held and interrupted"), (words, fix)
                # The condition is the right one: with a database that can be read, the call works.
                place = copy(left)
                again = place / "pebbo.sqlite3"
                if state == "unreadable":
                    again.unlink()
                    Store(again).close()
                assert restored.standing(again, recover=True) in ("free", "held")
                taken = accepted(place, words)
            assert taken, (words, fix)
            assert not then or accepted(place, [])
        if then and not setup_calls(corrections):
            place = copy(left)
            assert "settings.json" in corrections and not accepted(place, [])
            (place / "settings.json").write_text(json.dumps({"settings": configured}), encoding="utf-8")
            assert accepted(place, [])

    if case.startswith("a list"):
        assert named == 0 and any("settings.json" in fix for _place, fix in advised)
    elif case != "a usable language":
        assert named > 0
    assert worker.requests == [] and lookups == []


# Settings that are not usable, each for a reason of its own. Those of the pair exclude each other.
BROKEN: dict[str, dict[str, Any]] = {
    "language": {"language": SECRET},
    "timezone": {"timezone": f"Nowhere/{SECRET}"},
    "network path": {"tts_voice": NETWORK_VOICE},
    "list": {"port": [8123]},
    "latitude of a pair": {"latitude": SECRET, "longitude": "8"},
    "longitude of a pair": {"latitude": "47", "longitude": SECRET},
    "whole pair": {"latitude": SECRET, "longitude": SECRET},
    "half a pair": {"longitude": "8"},
    # Nothing is wrong with this one until a call names only one half.
    "usable pair": {"latitude": "47", "longitude": "8"},
}
# The pair is the only rule across settings, so each form of it is tried next to one other setting.
# Settings without a rule between them behave alike, so one group of three stands for all.
SINGLE = [name for name in BROKEN if "pair" not in name]
COMBINATIONS = [
    *((name,) for name in BROKEN),
    *combinations(SINGLE, 2),
    *(("language", name) for name in BROKEN if "pair" in name),
    ("language", "timezone", "network path"),
]


@pytest.mark.parametrize("names", COMBINATIONS, ids=", ".join)
def test_a_refused_setup_call_names_the_one_that_works(
    tmp_path: Path, capsys: Output, looked_at: list[str], names: tuple[str, ...]
) -> None:
    """Whatever part of the correction a call holds, its refusal leads to an accepted call in one step."""
    assert command(capsys, "setup", "--data-dir", tmp_path)[0] == 0
    file = tmp_path / "settings.json"
    broken = {name: value for each in names for name, value in BROKEN[each].items()}
    content = json.dumps({"version": 1, "settings": broken | {"llm_model": MODEL}})
    by_hand = "list" in names
    touched = list(broken)
    if "longitude" in touched and "latitude" not in touched:
        touched.append("latitude")

    # Every way to leave out, store or remove each setting, and where only one thing is wrong also to
    # store another value that is not accepted. Every other call also changes a setting that is fine.
    ways = product(["", "--set", "--unset", "wrong"][: 4 if len(names) == 1 else 3], repeat=len(touched))
    parts = [[(way, name) for way, name in zip(chosen, touched, strict=True) if way] for chosen in ways]
    refused = 0
    works: list[list[str]] = []
    for part in parts:
        given = [*part, ("--set", "llm_base_url")] if len(part) % 2 else part
        words = []
        for way, name in given:
            wrong = NETWORK_VOICE if name == "tts_voice" else SECRET  # Any other word names a voice.
            value = wrong if way == "wrong" else USABLE[name]
            words += ["--unset", name] if way == "--unset" else ["--set", f"{name}={value}"]
        file.write_text(content, encoding="utf-8")
        code, shown = command(capsys, "setup", "--json", "--data-dir", tmp_path, *words)
        assert unseen(shown)
        if code == 0:
            assert not by_hand and settings.load(tmp_path).exists
            continue
        refused += 1
        assert code == 2 and file.read_text(encoding="utf-8") == content
        errors = " ".join(json.loads(shown)["errors"])
        calls = setup_calls(errors)
        if by_hand:
            assert calls == [] and "Correct " in errors and "settings.json" in errors, errors
            continue
        if names == ("usable pair",) and "wrong" in dict(given):
            assert " must be " in errors  # The file is fine, so only the value of this call is not.
            continue
        assert calls, (words, errors)
        for call in calls:
            if call not in works:  # The file is the same each time, so once is enough for each call.
                file.write_text(content, encoding="utf-8")
                code, shown = command(capsys, "setup", "--json", "--data-dir", tmp_path, *call)
                assert code == 0, (words, call, shown)
                works.append(call)
            # What the owner asked for is still in the call. Only the pair can turn out differently.
            asked = {
                (way.replace("wrong", "--set"), name) for way, name in given if name not in settings.PAIR
            }
            assert asked <= set(zip(call[::2], (word.partition("=")[0] for word in call[1::2]), strict=True))
    assert refused and looked_at == []


def test_the_advice_for_the_usual_directory_can_be_copied_as_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """There the call ends with a setting, and no full stop may stick to its name."""
    monkeypatch.setenv("PEBBO_DATA_DIR", str(tmp_path))
    error = settings.SettingsError(["language is not usable."], ["language"])

    fix = replace_unusable(error, tmp_path)

    assert "--data-dir" not in fix
    assert setup_calls(fix) == [["--set", "language=de"], ["--unset", "language"]]


@pytest.mark.parametrize("name", ["serve", "download-models"])
@pytest.mark.parametrize("switch", [True, False], ids=["another directory", "the usual directory"])
def test_the_advice_changes_the_instance_the_command_was_about(
    tmp_path: Path, capsys: Output, monkeypatch: pytest.MonkeyPatch, name: str, switch: bool
) -> None:
    """Followed word for word, also when the variable names another instance with the same problem."""
    monkeypatch.setattr("pebbo.__main__._serve", lambda: pytest.fail("the core was started"))
    monkeypatch.setattr("pebbo.__main__._download_models", lambda: pytest.fail("a download was started"))
    usual, other = tmp_path / "usual one", tmp_path / "other one"
    content = json.dumps({"version": 1, "settings": {"language": SECRET, "port": 8200}})
    for directory in (usual, other):
        directory.mkdir()
        (directory / "settings.json").write_text(content, encoding="utf-8")
    monkeypatch.setenv("PEBBO_DATA_DIR", str(usual))
    meant, untouched = (other, usual) if switch else (usual, other)

    code, shown = command(capsys, name, *(["--data-dir", str(other)] if switch else []))

    assert code == 2 and unseen(shown)
    assert other.name in shown if switch else "--data-dir" not in shown
    words = shlex.shlex(shown[shown.index("setup --unset") :], posix=True)
    words.whitespace_split, words.escape = True, ""
    call = [str(words.get_token()) for _ in range(5 if switch else 3)]
    assert command(capsys, *call)[0] == 0
    assert settings.load(meant).values == {"port": "8200"}
    assert inside(untouched) == {"settings.json": content.encode()}


@pytest.mark.parametrize(
    ("words", "calls"),
    [
        (["--set", "timezone=Europe/Zurich"], 2),
        (["--unset", "language", "--unset", "synthetic"], 1),  # It names all there is, and an unknown one.
    ],
)
def test_a_refused_preview_is_followed_by_a_preview(
    tmp_path: Path, capsys: Output, words: list[str], calls: int
) -> None:
    file = tmp_path / "settings.json"
    file.write_text(json.dumps({"settings": {"language": SECRET}}), encoding="utf-8")

    code, shown = command(capsys, "setup", "--dry-run", "--data-dir", tmp_path, *words)
    assert code == 2 and shown.count("pebbo setup --") == shown.count("--dry-run") == calls
    # Who reads it is told what VALUE stands for, and only where it is there.
    assert ("Replace " in shown) == ("=VALUE" in shown) == (calls == 2)

    code, shown = command(capsys, "setup", "--data-dir", tmp_path, *words)
    assert code == 2 and "--dry-run" not in shown


@pytest.mark.parametrize("version", ["2", 1.5, None, [2]])
def test_only_a_higher_whole_number_means_a_newer_pebbo(
    tmp_path: Path, capsys: Output, version: object
) -> None:
    """No Pebbo writes anything else there, so an update would not help and the file is corrected."""
    (tmp_path / "settings.json").write_text(json.dumps({"version": version, "settings": {}}), "utf-8")

    code, shown = command(capsys, "setup", "--data-dir", tmp_path)

    assert code == 2 and "must be a whole number" in shown and "Correct " in shown
    assert "newer Pebbo" not in shown and "Update Pebbo" not in shown


def test_a_file_that_is_not_wrong_is_not_to_be_corrected(
    tmp_path: Path, capsys: Output, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A newer Pebbo wrote it, or this user may not read it: nobody should edit it or go back to the copy."""
    file = tmp_path / "settings.json"
    file.write_text(json.dumps({"version": 99, "settings": {}}), encoding="utf-8")

    def said() -> list[str]:
        texts = [command(capsys, "setup", "--data-dir", tmp_path)[1]]
        _code, report = doctor(capsys, tmp_path)
        texts += [item["fix"] for item in report["items"] if item["id"] in ("settings", "database")]
        return texts

    for text_shown in said():
        assert text_shown.count("Update Pebbo first.") == 1
        assert "Correct " not in text_shown and ".bak" not in text_shown

    read = Path.read_bytes

    def refuse(path: Path) -> bytes:
        if path == file:
            raise PermissionError
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", refuse)
    for text_shown in said():
        assert "Let your user read" in text_shown and "settings.json" in text_shown
        assert "Correct " not in text_shown and ".bak" not in text_shown
