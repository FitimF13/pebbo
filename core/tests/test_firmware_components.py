"""The components of the body firmware against dependencies.lock, with synthetic ones."""

import hashlib
import json
import re
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

FIRMWARE = Path(__file__).parents[2] / "hardware" / "firmware"
FILES = {"CMakeLists.txt": "build\n", "src/one.c": "int one;\n", "src/two.h": "int two;\n"}
PORTAL, RADIO = "synthetic__portal", "synthetic__radio"


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def locked_sum(files: dict[str, str]) -> str:
    """As the component manager makes it: the sum of every path followed by the sum of its content."""
    return sha256("".join(name + sha256(files[name]) for name in sorted(files)))


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())


def add_component(folder: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        write(folder / name, text)
    listed = [{"path": name, "size": len(text), "hash": sha256(text)} for name, text in files.items()]
    write(folder / "CHECKSUMS.json", json.dumps({"version": "1.0", "algorithm": "sha256", "files": listed}))
    write(folder / ".component_hash", locked_sum(FILES))  # The manager writes what the lock says.


@pytest.fixture
def builder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ModuleType:
    """The build script with a lock for two synthetic components."""
    monkeypatch.syspath_prepend(str(FIRMWARE))
    monkeypatch.delitem(sys.modules, "build_firmware", raising=False)
    import build_firmware  # type: ignore[import-not-found]

    overlay = tmp_path / "overlay"
    entry = "  {}:\n    component_hash: {}\n    source:\n      type: service\n    version: 1.0.0\n"
    parts = [entry.format(f"synthetic/{name}", locked_sum(FILES)) for name in ("portal", "radio")]
    idf = "  idf:\n    source:\n      type: idf\n    version: 6.1.0\n"
    write(overlay / "dependencies.lock", f"dependencies:\n{''.join(parts)}{idf}direct_dependencies:\n- idf\n")
    write(overlay / "not_in_lock.json", "{}")
    monkeypatch.setattr(build_firmware, "OVERLAY", overlay)
    return build_firmware  # type: ignore[no-any-return]


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """The prepared sources with both components as they are locked."""
    folder = tmp_path / "work" / "xiaozhi"
    for name in (PORTAL, RADIO):
        add_component(folder / "managed_components" / name, FILES)
    shutil.copy(tmp_path / "overlay" / "dependencies.lock", folder)
    return folder


@pytest.fixture
def compiled(
    builder: ModuleType, source: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., list[list[str]]]:
    """Build with everything but the programs that are started, and return which those were."""

    def build(during: Callable[[str], None] = lambda _step: None) -> list[list[str]]:
        started: list[list[str]] = []

        def run(command: list[str], *_places: Any) -> None:
            started.append(command)
            during("ninja" if command[0] == "ninja" else command[-1])

        monkeypatch.setattr(builder, "run", run)
        monkeypatch.setattr(builder, "check_settings", lambda _source: None)
        steps.append(started)
        builder.compile_firmware(source, Path("idf"), {}, 1)
        return started

    steps: list[list[list[str]]] = []
    build.steps = steps  # type: ignore[attr-defined]
    return build


def leave_out(builder: ModuleType, component: str, files: dict[str, str]) -> None:
    named = {
        component: {"reason": "synthetic", "files": {name: sha256(text) for name, text in files.items()}}
    }
    write(builder.OVERLAY / "not_in_lock.json", json.dumps(named))


def test_components_as_locked_are_built(compiled: Callable[..., list[list[str]]]) -> None:
    assert [command[0] == "ninja" for command in compiled()] == [False, True, False]


def changed(portal: Path) -> None:
    write(portal / "src/one.c", "int other;\n")


def added(portal: Path) -> None:
    write(portal / "src/three.c", "int three;\n")


def missing(portal: Path) -> None:
    (portal / "src/two.h").unlink()


def changed_with_its_list(portal: Path) -> None:
    """What a server could send: other files under the same version, and a list that fits them."""
    add_component(portal, {**FILES, "src/one.c": "int other;\n"})


def stated_as_another(portal: Path) -> None:
    write(portal / ".component_hash", "b" * 64)


def with_an_excluded_file(portal: Path) -> None:
    """The manager does not count a file that the manifest excludes. Nothing says what it is."""
    write(portal / "idf_component.yml", "files:\n  exclude:\n  - tests/**\n")
    add_component(portal, {**FILES, "tests/case.py": "print()\n"})


def with_a_list_deeper_inside(portal: Path) -> None:
    write(portal / "src/CHECKSUMS.json", "{}")


def not_in_the_lock(portal: Path) -> None:
    add_component(portal.parent / "synthetic__other", FILES)


def not_there(portal: Path) -> None:
    shutil.rmtree(portal)


def loose_file(portal: Path) -> None:
    write(portal.parent / "CMakeLists.txt", "build\n")


@pytest.mark.parametrize(
    "damage",
    [
        changed,
        added,
        missing,
        changed_with_its_list,
        stated_as_another,
        with_an_excluded_file,
        with_a_list_deeper_inside,
        not_in_the_lock,
        not_there,
        loose_file,
    ],
)
def test_nothing_is_compiled_from_other_components(
    compiled: Any, source: Path, damage: Callable[[Path], None]
) -> None:
    damage(source / "managed_components" / PORTAL)
    with pytest.raises(SystemExit, match=r"dependencies\.lock"):
        compiled()
    [started] = compiled.steps
    assert not [command for command in started if command[0] == "ninja"]


def test_a_component_that_is_replaced_while_compiling_stops_the_build(compiled: Any, source: Path) -> None:
    def during(step: str) -> None:
        if step == "ninja":
            changed_with_its_list(source / "managed_components" / PORTAL)

    with pytest.raises(SystemExit, match="synthetic/portal"):
        compiled(during)


def test_a_file_outside_the_lock_needs_its_own_checksum(
    builder: ModuleType, compiled: Any, source: Path
) -> None:
    portal = source / "managed_components" / PORTAL
    extra = {"tests/case.py": "print()\n"}
    write(portal / "tests/case.py", extra["tests/case.py"])
    leave_out(builder, "synthetic/portal", extra)
    compiled()
    # Only for the component it is named for, only with this content, and only this file.
    leave_out(builder, "synthetic/radio", extra)
    with pytest.raises(SystemExit, match="synthetic/portal"):
        compiled()
    leave_out(builder, "synthetic/portal", extra)
    write(portal / "tests/more.py", "print()\n")
    with pytest.raises(SystemExit, match="synthetic/portal"):
        compiled()
    (portal / "tests/more.py").unlink()
    write(portal / "tests/case.py", "print(1)\n")
    with pytest.raises(SystemExit, match=r"tests/case\.py"):
        compiled()
    (portal / "tests/case.py").unlink()
    with pytest.raises(SystemExit, match=r"tests/case\.py"):
        compiled()


def test_a_link_in_a_component_is_refused(compiled: Any, source: Path, tmp_path: Path) -> None:
    one = source / "managed_components" / PORTAL / "src/one.c"
    one.replace(tmp_path / "one.c")
    try:
        one.symlink_to(tmp_path / "one.c")
    except OSError:
        pytest.skip("Links cannot be made here.")
    with pytest.raises(SystemExit, match="link"):
        compiled()


def test_a_lock_without_a_checksum_is_refused(builder: ModuleType, compiled: Any, source: Path) -> None:
    lock = (builder.OVERLAY / "dependencies.lock").read_text(encoding="utf-8")
    shorter = re.sub(r"    component_hash: \w+\n", "", lock, count=1)
    for folder in (builder.OVERLAY, source):
        write(folder / "dependencies.lock", shorter)
    with pytest.raises(SystemExit, match="synthetic/portal"):
        compiled()


def test_the_files_outside_the_real_lock_are_named_with_a_reason() -> None:
    named = json.loads((FIRMWARE / "xiaozhi" / "not_in_lock.json").read_text(encoding="utf-8"))
    lock = (FIRMWARE / "xiaozhi" / "dependencies.lock").read_text(encoding="utf-8")
    assert set(named) == {"78/esp-wifi-connect"}
    for name, entry in named.items():
        assert f"\n  {name}:\n" in lock
        assert len(entry["reason"]) > 40
        # Tests of the component, which its own manifest excludes and the firmware does not contain.
        assert all(file.startswith("tests/") for file in entry["files"])
        assert all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in entry["files"].values())


# -- a build without network


@pytest.fixture
def started(builder: ModuleType, monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], Any]]:
    commands: list[tuple[list[str], Any]] = []

    def run(command: list[str], _place: Path, env: Any = None) -> None:
        commands.append((command, env))

    monkeypatch.setattr(builder, "run", run)
    monkeypatch.setattr(builder, "output", lambda *_command: builder.COMMIT)
    return commands


def test_without_network_the_sources_come_from_the_earlier_build(
    builder: ModuleType, source: Path, started: list[tuple[list[str], Any]], tmp_path: Path
) -> None:
    builder.checkout(tmp_path / "next", source)
    commands = [command for command, _env in started]
    assert not [word for command in commands for word in command if "://" in word]
    [(fetch, env)] = [(command, env) for command, env in started if "fetch" in command]
    assert fetch[-2:] == [str(source), builder.COMMIT]
    assert env["GIT_ALLOW_PROTOCOL"] == "file"


def test_without_network_the_components_of_the_earlier_build_are_checked(
    builder: ModuleType, source: Path, tmp_path: Path
) -> None:
    work = tmp_path / "next"
    builder.take_components(source, work / "xiaozhi", work / "component-storage")
    taken = work / "xiaozhi" / "managed_components" / PORTAL
    assert (taken / "src/one.c").read_text() == FILES["src/one.c"]
    # What the component manager asks its server for: the version and the list of its files.
    found = json.loads((work / "component-storage/components/synthetic/portal.json").read_text())
    [version] = found["versions"]
    assert (version["version"], version["component_hash"]) == ("1.0.0", locked_sum(FILES))
    listed = work / "component-storage" / version["checksums"]
    assert listed.read_bytes() == (taken / "CHECKSUMS.json").read_bytes()

    changed_with_its_list(source / "managed_components" / PORTAL)
    with pytest.raises(SystemExit, match="synthetic/portal"):
        builder.take_components(source, tmp_path / "third" / "xiaozhi", tmp_path / "third" / "storage")


def test_without_network_nothing_can_be_contacted_and_no_check_is_off(
    builder: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.com:3128")
    monkeypatch.setenv("NO_PROXY", "components.espressif.com")
    usual = builder.build_environment(tmp_path)
    assert "IDF_COMPONENT_LOCAL_STORAGE_URL" not in usual
    env = builder.build_environment(tmp_path, tmp_path / "storage")
    assert env["IDF_COMPONENT_LOCAL_STORAGE_URL"] == (tmp_path / "storage").as_uri()
    assert {env[name] for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")} == {"http://127.0.0.1:9"}
    assert env["NO_PROXY"] == ""
    assert env["GIT_ALLOW_PROTOCOL"] == "file"
    # Otherwise nothing differs, so the same checks are on.
    own = {name for name in env if name.upper().endswith("_PROXY")}
    own |= {"IDF_COMPONENT_LOCAL_STORAGE_URL", "GIT_ALLOW_PROTOCOL"}
    assert {name: env[name] for name in env if name not in own} == {
        name: usual[name] for name in usual if name not in own
    }
    assert env["IDF_COMPONENT_STRICT_CHECKSUM"] == "1"


@pytest.mark.parametrize("earlier", ["nothing", "work"])
def test_without_network_an_earlier_build_in_another_folder_is_needed(
    builder: ModuleType, source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, earlier: str
) -> None:
    monkeypatch.setattr(builder, "HERE", tmp_path)
    monkeypatch.setattr(builder, "check_idf", lambda: Path("idf"))
    options = ["--core", "127.0.0.1", "--work", str(tmp_path / "work"), "--from", str(tmp_path / earlier)]
    monkeypatch.setattr(sys, "argv", ["build_firmware.py", *options])
    with pytest.raises(SystemExit, match="earlier build"):
        builder.main()
    assert (source / "managed_components" / PORTAL / "src/one.c").exists()
