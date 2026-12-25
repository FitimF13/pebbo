"""Settings or variables Pebbo cannot use: nothing stands in for them, and the owner can correct them.

The doctor checks what was configured or nothing at all, never a default in its place. Every probe
here is a recorder that is in place before the doctor runs, so no test reaches a service, a port,
a cache or a helper program of this computer. Every instance is a fresh temporary directory.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from test_stored_addresses import (
    EARLIER,
    ELSEWHERE,
    EVERYWHERE,
    MODEL,
    NETWORK_MODEL,
    NETWORK_VOICE,
    SECRET,
    clean_process,
    looked_at,
    probes,
    run_doctor,
)

from pebbo import restored, settings
from pebbo.__main__ import main
from pebbo.setup import doctor
from pebbo.setup.home import HomeStack
from pebbo.setup.report import Item, Report

# The fixtures of the stored address tests.
__all__ = ["clean_process", "looked_at", "probes"]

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
    "language",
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


@pytest.fixture(autouse=True)
def nothing_elsewhere(looked_at: list[str]) -> Iterator[None]:
    """No test here looks at a path of another computer, whatever the settings name."""
    yield
    assert looked_at == []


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
    # The speech language and where its models come from. German and the usual models are defaults too.
    "a language Pebbo does not speak": json.dumps({"settings": CONFIGURED | {"language": SECRET}}),
    "a model on another computer": json.dumps(
        {"settings": CONFIGURED | {"whisper_cpu_model": NETWORK_MODEL}}
    ),
    "a voice on another computer": json.dumps({"settings": CONFIGURED | {"tts_voice": NETWORK_VOICE}}),
    "a folder of an earlier computer next to an unusable language": json.dumps(
        {"settings": CONFIGURED | {"whisper_cpu_model": f"/srv/{EARLIER}/whisper", "language": SECRET}}
    ),
    "a usable language next to another unusable setting": json.dumps(
        {"settings": CONFIGURED | {"language": "en", "timezone": f"Nowhere/{SECRET}"}}
    ),
    "damaged": "{ damaged",
    "of a newer version": json.dumps({"version": 99, "settings": CONFIGURED}),
}
UNUSABLE_VARIABLES = {
    "PEBBO_PORT": SECRET,
    "PEBBO_HOST": f"{SECRET} {SECRET}",
    "PEBBO_LLM_BASE_URL": f"http://user:{SECRET}@127.0.0.1:9/v1",
    "PEBBO_LOG_LEVEL": SECRET,
    "PEBBO_LANGUAGE": SECRET,
    "PEBBO_WHISPER_CPU_MODEL": NETWORK_MODEL,
    "PEBBO_TTS_VOICE": NETWORK_VOICE,
}


def nothing_was_checked(code: int, items: dict[str, dict[str, str]], printed: str, probes: Probes) -> None:
    assert probes == [] and not DEPENDENT & set(items)
    assert code == 1 and items["not_checked"]["status"] == "error"
    assert (
        "doctor" in items["not_checked"]["fix"] and "nothing was contacted" in items["not_checked"]["message"]
    )
    # Neither a value from before nor an address it could have fallen back to, and no next step.
    for part in (SECRET, "127.0.0.1", " serve", ELSEWHERE, EARLIER, "German", "English"):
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


# Which checks run ---------------------------------------------------------------

# Every check of the doctor and the group that decides when it runs. A new check has to be added
# here, and that is the moment to decide whether it may run in an instance that is held back, or
# with a configuration nobody can read. Left out of the doctor's two short lists, it runs in neither.
OWN_FILES = "reads the instance's own files"
FROM_CONFIGURATION = "says what the configuration means"
RELEASED_AND_CONFIGURED = "contacts, probes, looks at a path or advises a command"
GROUPS = {
    "settings": OWN_FILES,
    "data_dir": OWN_FILES,
    "database": OWN_FILES,
    "credentials": OWN_FILES,
    "language": FROM_CONFIGURATION,
    "graphics_card": RELEASED_AND_CONFIGURED,
    "speech_models": RELEASED_AND_CONFIGURED,
    "speaker_model": RELEASED_AND_CONFIGURED,
    "language_model": RELEASED_AND_CONFIGURED,
    "compute_devices": RELEASED_AND_CONFIGURED,
    "port": RELEASED_AND_CONFIGURED,
    "web_app": RELEASED_AND_CONFIGURED,
    "home_assistant": RELEASED_AND_CONFIGURED,
    "managed_home": RELEASED_AND_CONFIGURED,
}
STANDINGS = ["free", "held", "interrupted", "unreadable"]
# Why the configuration is not known, if it is not.
UNKNOWN = [None, "a setting", "a variable"]
STACK = cast(HomeStack, object())  # Only its presence counts: no check is run through it here.


def test_every_check_of_the_doctor_belongs_to_a_group(tmp_path: Path) -> None:
    checks = doctor._checks(tmp_path, {}, (), STACK, Report("doctor", tmp_path))

    assert sorted(name for name, _check in checks) == sorted(GROUPS)
    assert sorted(doctor._OWN_FILES) == sorted(name for name in GROUPS if GROUPS[name] == OWN_FILES)
    assert sorted(doctor._FROM_CONFIGURATION) == sorted(
        name for name in GROUPS if GROUPS[name] == FROM_CONFIGURATION
    )


@pytest.mark.parametrize("unknown", UNKNOWN)
@pytest.mark.parametrize("standing", STANDINGS)
def test_only_the_checks_of_a_group_that_may_run_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, standing: str, unknown: str | None
) -> None:
    ran: list[str] = []

    def recorder(name: str) -> Callable[[], list[Item]]:
        def check() -> list[Item]:
            ran.append(name)
            return []

        return check

    monkeypatch.setattr(doctor, "_checks", lambda *_: [(name, recorder(name)) for name in GROUPS])
    monkeypatch.setattr(restored, "standing", lambda _database: standing)
    monkeypatch.setattr(doctor, "_readable", lambda _data_dir: unknown != "a setting")
    invalid = ["PEBBO_SYNTHETIC is not usable."] if unknown == "a variable" else []

    report = doctor.run_doctor(tmp_path, {}, invalid, STACK)

    allowed = {OWN_FILES}
    if unknown is None and standing in ("free", "held"):  # In the others setup refuses a change.
        allowed |= {FROM_CONFIGURATION} | ({RELEASED_AND_CONFIGURED} if standing == "free" else set())
    assert ran == [name for name in GROUPS if GROUPS[name] in allowed]
    # Each state has one finding of its own, and only a released, configured instance is sent on.
    found = [item.id for item in report.items]
    assert found == ([] if standing == "free" else ["restore"]) + (
        ["not_checked"] if standing == "free" and unknown else []
    )
    assert bool(report.next) == (standing == "free" and unknown is None)


def test_a_held_instance_without_an_owner_is_not_told_to_start(
    instance: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = instance / "pebbo.sqlite3"
    owner = doctor._database(database, instance)[-1]
    assert owner.id == "owner" and owner.fix.startswith("Start Pebbo")

    monkeypatch.setattr(restored, "standing", lambda _database: "held")
    owner = doctor._database(database, instance)[-1]
    assert owner.id == "owner" and owner.fix.startswith("Once this instance is released")


# The speech language and its models ---------------------------------------------

SPEECH = {"language": SECRET, "whisper_cpu_model": NETWORK_MODEL, "tts_voice": NETWORK_VOICE}


@pytest.mark.parametrize("name", SPEECH)
def test_an_unusable_speech_setting_is_removed_by_naming_it(
    instance: Path, capsys: Output, probes: Probes, reached: list[str], name: str
) -> None:
    content = store(instance, **CONFIGURED | {name: SPEECH[name]})

    # Nothing reports German, the usual model or the usual voice in its place, and nothing starts.
    code, items, printed = run_doctor(instance, capsys)
    nothing_was_checked(code, items, printed, probes)
    assert name in items["settings"]["message"] and f"setup --set {name}=VALUE" in items["settings"]["fix"]
    for words in (["serve"], ["download-models"], ["setup"], ["setup", "--set", "port=8124"]):
        code, printed = run(capsys, *words, "--data-dir", instance)
        assert code == 2 and name in printed and SECRET not in printed and ELSEWHERE not in printed
    assert reached == [] and (instance / settings.FILE_NAME).read_bytes() == content

    code, _report, printed = setup(instance, capsys, "--unset", name)
    assert code == 0 and SECRET not in printed and ELSEWHERE not in printed and probes == []
    assert stored(instance) == CONFIGURED
    assert (instance / f"{settings.FILE_NAME}.bak").read_bytes() == content

    # Now the default is what this instance uses, so the doctor may name it and look for its models.
    code, items, _printed = run_doctor(instance, capsys)
    assert "not_checked" not in items and items["language"]["status"] == "ok"
    assert items["speech_models"]["status"] == "ok" and ("speech_model", "small") in probes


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
    # Removing only the unusable half would leave half a pair. The advice names both, as above.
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
    assert "latitude must be" in said and "set together" not in said
    both = ("setup --set latitude=VALUE --set longitude=VALUE", "setup --unset latitude --unset longitude")
    assert not [call for call in both if call not in said]

    # The refusal of a call that names one half says the same, and does not send the owner in a circle.
    for words in (["--unset", "latitude"], ["--unset", "longitude"], ["--set", "longitude=9"]):
        code, _report, printed = setup(tmp_path, capsys, *words)
        assert code == 2 and not [call for call in both if call not in printed], words

    # A half that is stored alone is completed or removed with the same two commands.
    store(tmp_path, longitude="8")
    assert main(["serve", "--data-dir", str(tmp_path)]) == 2
    said = capsys.readouterr().err
    assert "latitude and longitude must be set together" in said and not [
        call for call in both if call not in said
    ]
    _code, items, _printed = run_doctor(tmp_path, capsys)
    assert not [call for call in both if call not in items["settings"]["fix"]]

    # Written by hand as something no version stored, it is corrected by hand, and nothing says otherwise.
    store(tmp_path, longitude=["8"])
    assert main(["serve", "--data-dir", str(tmp_path)]) == 2
    assert "--unset" not in capsys.readouterr().err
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
    ("PEBBO_LANGUAGE", SECRET),
    ("PEBBO_WHISPER_MODEL", NETWORK_MODEL),
    ("PEBBO_WHISPER_CPU_MODEL", NETWORK_MODEL),
    ("PEBBO_TTS_VOICE", NETWORK_VOICE),
]
# Values the doctor reports and this check lets pass. It reads PEBBO_PORT and PEBBO_TTS_PITCH as
# numbers and accepts any number, so only their range gets through; the other variables it does not
# look at. What Pebbo does with a value later, from reading it another way to failing at its port,
# is not recorded here.
PASSED_BEFORE_THE_START = [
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
        assert code == 2 and variable in printed and SECRET not in printed and ELSEWHERE not in printed
        assert variable != "PEBBO_PORT" or "whole number" in printed
    code, items, printed = run_doctor(instance, capsys)

    assert reached == []
    nothing_was_checked(code, items, printed, probes)
    assert variable in items["environment"]["message"]


@pytest.mark.parametrize(("variable", "value"), PASSED_BEFORE_THE_START)
def test_the_doctor_reports_variables_the_check_before_the_start_lets_pass(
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


def test_serve_the_download_and_setup_stop_at_unusable_settings(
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
