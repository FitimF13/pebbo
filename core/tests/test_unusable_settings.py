"""Settings or variables Pebbo cannot use: nothing stands in for them, and the owner can correct them.

The doctor checks what was configured or nothing at all, never a default in its place. Every probe
here is a recorder that is in place before the doctor runs, so no test reaches a service, a port,
a cache or a helper program of this computer. Every instance is a fresh temporary directory.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_stored_addresses import EVERYWHERE, MODEL, SECRET, clean_process, probes, run_doctor

from pebbo import settings
from pebbo.__main__ import main

# The fixtures of the stored address tests.
__all__ = ["clean_process", "probes"]

Output = pytest.CaptureFixture[str]
Probes = list[tuple[Any, ...]]
# What the owner configured. None of it is a default, and nothing listens there.
HOST, PORT, LANGUAGE_MODEL = "192.168.1.20", 8123, "http://192.168.1.30:11500/v1"
CONFIGURED = {
    "host": HOST,
    "port": PORT,
    "llm_base_url": LANGUAGE_MODEL,
    "llm_model": MODEL,
    "whisper_device": "cpu",
}
# Checks that depend on the configuration. Without one they must not appear, not even as fine.
DEPENDENT = {
    "graphics_card",
    "language_model",
    "port",
    "control_centre",
    "home_assistant",
    "speech_models",
    "speaker_model",
    "web_app",
    "managed_home",
}


@pytest.fixture
def instance(tmp_path: Path, capsys: Output) -> Path:
    """A synthetic instance with a database and the configuration above."""
    data_dir = tmp_path / "Pebbo Büro"
    changes = [part for name, value in CONFIGURED.items() for part in ("--set", f"{name}={value}")]
    assert main(["setup", "--data-dir", str(data_dir), *changes]) == 0
    capsys.readouterr()
    return data_dir


@pytest.fixture
def never_started(monkeypatch: pytest.MonkeyPatch) -> None:
    """A command that should stop at the settings never gets as far as a core or a download."""
    monkeypatch.setattr("pebbo.__main__._serve", lambda: pytest.fail("the core was started"))
    monkeypatch.setattr("pebbo.__main__._download_models", lambda: pytest.fail("a download was started"))
    monkeypatch.setattr("pebbo.__main__._check_configuration", lambda: pytest.fail("the settings were used"))


def store(data_dir: Path, **values: Any) -> bytes:
    """Write the settings the way an earlier version or the owner's editor did, unchecked."""
    path = data_dir / settings.FILE_NAME
    path.write_text(json.dumps({"version": 1, "settings": values, "note": "kept"}), encoding="utf-8")
    return path.read_bytes()


def stored(data_dir: Path) -> dict[str, Any]:
    document = json.loads((data_dir / settings.FILE_NAME).read_text(encoding="utf-8"))
    assert document["note"] == "kept"
    return dict(document["settings"])


def setup(data_dir: Path, capsys: Output, *arguments: str) -> tuple[int, dict[str, Any], str]:
    code = main(["setup", "--json", "--data-dir", str(data_dir), *arguments])
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.out + captured.err


# The doctor -------------------------------------------------------------------


def test_the_doctor_asks_what_was_configured(instance: Path, capsys: Output, probes: Probes) -> None:
    code, items, _printed = run_doctor(instance, capsys)

    assert ("models", LANGUAGE_MODEL) in probes and ("bind", HOST, PORT) in probes
    assert not [probe for probe in probes if probe[0] in ("models", "bind", "request")][2:]
    assert items["language_model"]["status"] == items["port"]["status"] == "ok"
    # A core on one address of the home network runs, but its control centre cannot be opened.
    assert code == 1 and items["control_centre"]["status"] == "error" and "not_checked" not in items


UNUSABLE_FILES = {
    "an address from before": json.dumps(
        {"settings": CONFIGURED | {"llm_base_url": f"http://{EVERYWHERE}:11434/v1"}}
    ),
    "a password in an address": json.dumps(
        {"settings": CONFIGURED | {"llm_base_url": f"http://user:{SECRET}@192.168.1.30:11500/v1"}}
    ),
    "a setting without an address": json.dumps({"settings": CONFIGURED | {"timezone": f"Nowhere/{SECRET}"}}),
    "half a pair": json.dumps({"settings": CONFIGURED | {"latitude": "47"}}),
    "an unusable half": json.dumps({"settings": CONFIGURED | {"latitude": SECRET, "longitude": "8"}}),
    "changed by hand": json.dumps({"settings": CONFIGURED | {"port": [PORT]}}),
    "damaged": "{ damaged",
    "of a newer version": json.dumps({"version": 99, "settings": CONFIGURED}),
}
UNUSABLE_VARIABLES = {
    "PEBBO_PORT": SECRET,
    "PEBBO_HOST": f"{SECRET} {SECRET}",
    "PEBBO_LLM_BASE_URL": f"http://user:{SECRET}@127.0.0.1:9/v1",
    "PEBBO_LOG_LEVEL": SECRET,
}


def nothing_was_checked(code: int, items: dict[str, dict[str, str]], printed: str, probes: Probes) -> None:
    assert probes == [] and not DEPENDENT & set(items)
    assert code == 1 and items["not_checked"]["status"] == "error"
    assert (
        "doctor" in items["not_checked"]["fix"] and "nothing was contacted" in items["not_checked"]["message"]
    )
    # Neither a value from before nor an address it could have fallen back to, and no next step.
    for part in (SECRET, "127.0.0.1", " serve"):
        assert part not in printed


@pytest.mark.parametrize("content", UNUSABLE_FILES.values(), ids=UNUSABLE_FILES)
def test_the_doctor_checks_no_default_in_place_of_unusable_settings(
    instance: Path, capsys: Output, probes: Probes, content: str
) -> None:
    path = instance / settings.FILE_NAME
    path.write_text(content, encoding="utf-8")
    before = {file: file.read_bytes() for file in instance.rglob("*") if file.is_file()}

    code, items, printed = run_doctor(instance, capsys)

    nothing_was_checked(code, items, printed, probes)
    assert items["settings"]["status"] == "error" and "environment" not in items
    assert EVERYWHERE not in printed
    assert {file: file.read_bytes() for file in instance.rglob("*") if file.is_file()} == before


@pytest.mark.parametrize("variable", UNUSABLE_VARIABLES)
def test_the_doctor_checks_no_stored_value_in_place_of_an_unusable_variable(
    instance: Path, capsys: Output, probes: Probes, variable: str
) -> None:
    os.environ[variable] = UNUSABLE_VARIABLES[variable]

    code, items, printed = run_doctor(instance, capsys)

    nothing_was_checked(code, items, printed, probes)
    assert variable in items["environment"]["message"] and items["settings"]["status"] == "ok"

    # Without the variable the configuration is the stored one again, and that is what is asked.
    del os.environ[variable]
    code, items, _printed = run_doctor(instance, capsys)
    assert ("models", LANGUAGE_MODEL) in probes and ("bind", HOST, PORT) in probes
    assert "not_checked" not in items and items["language_model"]["status"] == "ok"


def test_the_doctor_checks_again_once_the_owner_replaced_the_setting(
    instance: Path, capsys: Output, probes: Probes
) -> None:
    store(instance, **CONFIGURED | {"llm_base_url": f"http://user:{SECRET}@192.168.1.30:11500/v1"})
    code, items, printed = run_doctor(instance, capsys)
    nothing_was_checked(code, items, printed, probes)

    code, _report, printed = setup(instance, capsys, "--set", f"llm_base_url={LANGUAGE_MODEL}")
    assert code == 0 and SECRET not in printed and probes == []

    code, items, _printed = run_doctor(instance, capsys)
    assert ("models", LANGUAGE_MODEL) in probes and ("bind", HOST, PORT) in probes
    assert "not_checked" not in items and items["settings"]["status"] == "ok"


# Latitude and longitude ---------------------------------------------------------

PAIR = ["--set", "latitude=47", "--set", "longitude=8"]
BOTH = ["--unset", "latitude", "--unset", "longitude"]
# What is stored, what the owner asks for, and the settings after it. None: refused, nothing changes.
REPAIRS: list[tuple[dict[str, Any], list[str], dict[str, Any] | None]] = [
    # One half is not accepted. Naming it is enough, and the other half stays as it was written.
    (
        {"latitude": "x", "longitude": "8.50"},
        ["--set", "latitude=47"],
        {"latitude": "47", "longitude": "8.50"},
    ),
    (
        {"latitude": "47", "longitude": 181},
        ["--set", "PEBBO_LONGITUDE=8"],
        {"latitude": "47", "longitude": "8"},
    ),
    ({"latitude": "x", "longitude": "8"}, PAIR, {"latitude": "47", "longitude": "8"}),
    ({"latitude": "x", "longitude": "8"}, BOTH, {}),
    ({"latitude": "47", "longitude": "x"}, BOTH, {}),
    # Removing only the unusable half would leave half a pair.
    ({"latitude": "x", "longitude": "8"}, ["--unset", "latitude"], None),
    # The call names the other half, so the unusable one still stops it.
    ({"latitude": "x", "longitude": "8"}, ["--set", "longitude=9"], None),
    ({"latitude": "x", "longitude": "8"}, ["--unset", "longitude"], None),
    # Both are not accepted. Each one has to be named.
    ({"latitude": "x", "longitude": "y"}, ["--set", "latitude=47"], None),
    ({"latitude": "x", "longitude": "y"}, PAIR, {"latitude": "47", "longitude": "8"}),
    ({"latitude": "x", "longitude": "y"}, BOTH, {}),
    # Half a pair, usable or not.
    ({"latitude": "x"}, PAIR, {"latitude": "47", "longitude": "8"}),
    ({"latitude": "x"}, ["--unset", "latitude"], {}),
    ({"latitude": "x"}, ["--set", "latitude=47"], None),
    ({"latitude": "x"}, ["--set", "longitude=8"], None),
    ({"longitude": "8"}, ["--set", "latitude=47"], {"latitude": "47", "longitude": "8"}),
    ({"longitude": "8"}, ["--unset", "longitude"], {}),
    ({"longitude": "8"}, ["--unset", "latitude"], None),
    ({"longitude": "x"}, PAIR, {"latitude": "47", "longitude": "8"}),
    ({"longitude": "x"}, BOTH, {}),
    # Another setting that is not accepted keeps blocking, and is not repaired along the way.
    ({"latitude": "x", "longitude": "8", "timezone": "Nowhere/x"}, PAIR, None),
    ({"latitude": "x", "longitude": "8", "timezone": "Nowhere/x"}, BOTH, None),
    ({"latitude": "x", "longitude": "8", "timezone": "Nowhere/x"}, [*BOTH, "--unset", "timezone"], {}),
    # A value no version stored is corrected by hand, also as half of the pair.
    ({"latitude": ["47"], "longitude": "8"}, PAIR, None),
    ({"latitude": ["47"], "longitude": "8"}, BOTH, None),
]


@pytest.mark.parametrize(("before", "arguments", "after"), REPAIRS)
def test_a_broken_pair_of_coordinates_is_corrected_or_removed_by_naming_it(
    tmp_path: Path,
    capsys: Output,
    never_started: None,
    before: dict[str, Any],
    arguments: list[str],
    after: dict[str, Any] | None,
) -> None:
    content = store(tmp_path, port="8384", my_own_note="kept", **before)

    # Left alone, it stops serve, the download and setup, and nothing is used in its place.
    for words in (["serve"], ["download-models"], ["setup"], ["setup", "--set", "port=8385"]):
        assert main([*words, "--data-dir", str(tmp_path)]) == 2
        capsys.readouterr()
    assert (tmp_path / settings.FILE_NAME).read_bytes() == content

    code, report, printed = setup(tmp_path, capsys, *arguments)

    assert "Nowhere" not in printed
    if after is None:
        assert code == 2 and report["errors"] and (tmp_path / settings.FILE_NAME).read_bytes() == content
        assert not (tmp_path / f"{settings.FILE_NAME}.bak").exists()
        return
    assert code == 0 and stored(tmp_path) == {"port": "8384", "my_own_note": "kept", **after}
    assert settings.load(tmp_path).values == {"port": "8384", **after}
    # Nothing is deleted for the owner: the earlier file is kept, and setup says so.
    assert (tmp_path / f"{settings.FILE_NAME}.bak").read_bytes() == content


def test_the_message_for_half_a_pair_names_what_to_do(
    tmp_path: Path, capsys: Output, never_started: None, probes: Probes
) -> None:
    store(tmp_path, latitude="x", longitude="8")
    assert main(["serve", "--data-dir", str(tmp_path)]) == 2
    said = capsys.readouterr().err
    # Only the half that is wrong, and the way out. Not a second problem that does not exist.
    assert "latitude must be" in said and "set together" not in said and "--unset NAME" in said

    # A half that is stored alone is completed or removed with the same two commands.
    store(tmp_path, longitude="8")
    assert main(["serve", "--data-dir", str(tmp_path)]) == 2
    said = capsys.readouterr().err
    assert "latitude and longitude must be set together" in said and "--unset NAME" in said
    _code, items, _printed = run_doctor(tmp_path, capsys)
    assert "setup --set NAME=VALUE" in items["settings"]["fix"] and "--unset NAME" in items["settings"]["fix"]

    # Written by hand as something no version stored, it is corrected by hand, and nothing says otherwise.
    store(tmp_path, longitude=["8"])
    assert main(["serve", "--data-dir", str(tmp_path)]) == 2
    assert "--unset NAME" not in capsys.readouterr().err
    _code, items, _printed = run_doctor(tmp_path, capsys)
    assert "setup --set" not in items["settings"]["fix"]


# The copy of the earlier file ---------------------------------------------------


def test_setup_says_that_the_earlier_value_stays_in_the_copy(tmp_path: Path, capsys: Output) -> None:
    before = store(tmp_path, llm_base_url=f"http://user:{SECRET}@127.0.0.1:11500/v1", port="8384")
    copy = tmp_path / f"{settings.FILE_NAME}.bak"

    # A dry run writes nothing and promises nothing about a copy.
    code, report, printed = setup(
        tmp_path, capsys, "--dry-run", "--set", "llm_base_url=http://127.0.0.1:11500"
    )
    assert code == 0 and not copy.exists() and not [note for note in report["notes"] if ".bak" in note]

    code, report, printed = setup(tmp_path, capsys, "--set", "llm_base_url=http://127.0.0.1:11500")
    assert code == 0 and SECRET not in printed
    [note] = [note for note in report["notes"] if ".bak" in note]
    assert "llm_base_url" in note and "Delete that file yourself" in note
    # Pebbo keeps the copy as it always does. It holds the value, and only the owner removes it.
    assert copy.read_bytes() == before and SECRET.encode() in copy.read_bytes()

    # An ordinary change has nothing to say about it, and replaces the copy as before.
    current = (tmp_path / settings.FILE_NAME).read_bytes()
    code, report, _printed = setup(tmp_path, capsys, "--set", "port=8385")
    assert code == 0 and not [note for note in report["notes"] if ".bak" in note]
    assert copy.read_bytes() == current and SECRET.encode() not in copy.read_bytes()


# The check before the start, and the doctor -------------------------------------


@pytest.fixture
def reached(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Which command got past the check before its start. The start itself is replaced.

    Nothing here says that the core or the download would work from there on: a value that
    passes the check can still stop Pebbo while it opens its port or loads a model.
    """
    passed: list[str] = []

    def record(command: str) -> Callable[[], int]:
        def begin() -> int:
            passed.append(command)
            return 0

        return begin

    monkeypatch.setattr("pebbo.__main__._serve", record("serve"))
    monkeypatch.setattr("pebbo.__main__._download_models", record("download-models"))
    return passed


def run(capsys: Output, *words: str | Path) -> tuple[int, str]:
    """A command in a process of its own, as far as the environment goes."""
    before = dict(os.environ)
    code = main([*map(str, words)])
    os.environ.clear()
    os.environ.update(before)
    captured = capsys.readouterr()
    return code, captured.out + captured.err


# Variables _check_configuration in pebbo.__main__ refuses before the start, each with such a value.
REFUSED_BEFORE_THE_START = [
    ("PEBBO_LLM_BASE_URL", f"http://user:{SECRET}@127.0.0.1:9/v1"),
    ("PEBBO_LOG_LEVEL", SECRET),
    ("PEBBO_PORT", SECRET),
    ("PEBBO_PORT", "8100.5"),
    ("PEBBO_TTS_PITCH", SECRET),
    ("PEBBO_CONVERSATION_TIMEOUT", SECRET),
]
# Values the doctor reports that this check does not look at. What Pebbo does with them later, from
# reading them another way to failing at its port, is not recorded here.
NOT_LOOKED_AT_BEFORE_THE_START = [
    ("PEBBO_QUIET_HOURS", "21-6"),
    ("PEBBO_QUIET_HOURS", "abc"),
    ("PEBBO_KEEP_GPU_AWAKE", "yes"),
    ("PEBBO_TTS_PITCH", "5"),
    ("PEBBO_PORT", "70000"),
    ("PEBBO_HOST", "no host"),
    ("PEBBO_TIMEZONE", "Nowhere/x"),
    ("PEBBO_WHISPER_DEVICE", "gpu"),
]


@pytest.mark.parametrize(("variable", "value"), REFUSED_BEFORE_THE_START)
def test_the_check_before_the_start_and_the_doctor_both_refuse_these_variables(
    instance: Path, capsys: Output, probes: Probes, reached: list[str], variable: str, value: str
) -> None:
    os.environ[variable] = value

    for command in ("serve", "download-models"):
        code, printed = run(capsys, command, "--data-dir", instance)
        assert code == 2 and variable in printed and SECRET not in printed
        assert variable != "PEBBO_PORT" or "whole number" in printed
    code, items, printed = run_doctor(instance, capsys)

    assert reached == []
    nothing_was_checked(code, items, printed, probes)
    assert variable in items["environment"]["message"]


@pytest.mark.parametrize(("variable", "value"), NOT_LOOKED_AT_BEFORE_THE_START)
def test_the_doctor_reports_variables_the_check_before_the_start_does_not_look_at(
    instance: Path, capsys: Output, probes: Probes, reached: list[str], variable: str, value: str
) -> None:
    os.environ[variable] = value

    # Only the check is passed. Whether Pebbo would run with the value is not what this shows.
    for command in ("serve", "download-models"):
        assert run(capsys, command, "--data-dir", instance)[0] == 0
    assert reached == ["serve", "download-models"]

    # The doctor cannot tell what becomes of the value, so it checks nothing and says so.
    code, items, printed = run_doctor(instance, capsys)
    nothing_was_checked(code, items, printed, probes)
    assert variable in items["environment"]["message"]


def test_the_check_before_the_start_refuses_a_web_app_directory_that_is_not_there(
    instance: Path, tmp_path: Path, capsys: Output, reached: list[str]
) -> None:
    assert run(capsys, "setup", "--data-dir", instance, "--set", f"web_dist={tmp_path / 'missing'}")[0] == 0

    for command in ("serve", "download-models"):
        code, printed = run(capsys, command, "--data-dir", instance)
        assert code == 2 and "web_dist is not a directory" in printed
    assert reached == []


def test_only_serve_the_download_and_setup_stop_at_unusable_settings(
    instance: Path, capsys: Output, probes: Probes, reached: list[str]
) -> None:
    content = store(instance, **CONFIGURED | {"llm_base_url": f"http://user:{SECRET}@192.168.1.30:11500/v1"})

    for words in (["serve"], ["download-models"], ["setup"], ["setup", "--set", "port=8124"]):
        code, printed = run(capsys, *words, "--data-dir", instance)
        assert code == 2 and "llm_base_url" in printed and SECRET not in printed
    assert reached == [] and (instance / settings.FILE_NAME).read_bytes() == content

    # The doctor reports it, and the commands for credentials do not read the settings.
    code, items, printed = run_doctor(instance, capsys)
    nothing_was_checked(code, items, printed, probes)
    code, printed = run(capsys, "secrets", "migrate", "--dry-run", "--json", "--data-dir", instance)
    assert code == 0 and json.loads(printed)["ok"] and SECRET not in printed
    assert (instance / settings.FILE_NAME).read_bytes() == content
