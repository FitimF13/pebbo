"""The components of the body firmware against dependencies.lock, with synthetic ones."""

import gzip
import hashlib
import inspect
import io
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import threading
import time
import tracemalloc
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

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
    for module in ("build_firmware", "fetch_firmware"):
        monkeypatch.delitem(sys.modules, module, raising=False)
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


def test_a_link_to_a_file_is_refused(compiled: Any, source: Path, tmp_path: Path) -> None:
    one = source / "managed_components" / PORTAL / "src/one.c"
    one.replace(tmp_path / "one.c")
    try:
        one.symlink_to(tmp_path / "one.c")
    except OSError:
        if os.name != "nt":
            raise
        pytest.skip("Windows allows links to files only in its developer mode.")
    with pytest.raises(SystemExit, match="link"):
        compiled()


def test_a_link_to_a_folder_is_refused(compiled: Any, source: Path, tmp_path: Path) -> None:
    inside = source / "managed_components" / PORTAL / "src"
    inside.replace(tmp_path / "src")
    make_link(inside, tmp_path / "src")
    with pytest.raises(SystemExit, match="link"):
        compiled()


def test_a_component_that_is_a_link_is_refused(compiled: Any, source: Path, tmp_path: Path) -> None:
    portal = source / "managed_components" / PORTAL
    portal.replace(tmp_path / "portal")
    make_link(portal, tmp_path / "portal")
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


# -- nothing of a component runs before it is checked


@pytest.fixture
def idf(builder: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An idf.py that runs the scripts of the components, as CMake does while configuring."""
    folder = tmp_path / "idf"
    write(
        folder / "tools" / "idf.py",
        "import pathlib, re\n"
        "for script in sorted(pathlib.Path('managed_components').rglob('*')):\n"
        "    if script.name in ('CMakeLists.txt', 'project_include.cmake'):\n"
        "        for name in re.findall(r'file\\(WRITE (.+)\\)', script.read_text()):\n"
        "            pathlib.Path(name).touch()\n",
    )
    monkeypatch.setattr(builder, "check_settings", lambda _source: None)
    return folder


@pytest.fixture
def processes(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every process that is started, however that is done."""
    begun: list[Any] = []
    start = subprocess.Popen.__init__

    def note(self: Any, command: Any, *rest: Any, **options: Any) -> None:
        begun.append(command)
        start(self, command, *rest, **options)

    monkeypatch.setattr(subprocess.Popen, "__init__", note)
    return begun


def test_the_scripts_of_locked_components_run_while_configuring(
    builder: ModuleType, source: Path, idf: Path, tmp_path: Path
) -> None:
    """So that the tests below would notice a script that runs."""
    marker = tmp_path / "ran"
    files = {**FILES, "project_include.cmake": f"file(WRITE {marker.as_posix()})\n"}
    for overlay in (builder.OVERLAY, source):
        lock = (overlay / "dependencies.lock").read_text()
        write(overlay / "dependencies.lock", lock.replace(locked_sum(FILES), locked_sum(files)))
    for name in (PORTAL, RADIO):
        add_component(source / "managed_components" / name, files)
        write(source / "managed_components" / name / ".component_hash", locked_sum(files))
    builder.configure(source, idf, dict(os.environ))
    assert marker.exists()


@pytest.mark.parametrize("with_its_list", [False, True])
@pytest.mark.parametrize("script", ["CMakeLists.txt", "project_include.cmake"])
def test_a_changed_script_of_a_component_never_runs(
    builder: ModuleType,
    source: Path,
    idf: Path,
    processes: list[Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    script: str,
    with_its_list: bool,
) -> None:
    marker = tmp_path / "ran"
    text = f"file(WRITE {marker.as_posix()})\n"
    portal = source / "managed_components" / PORTAL
    if with_its_list:
        add_component(portal, {**FILES, script: text})
    else:
        write(portal / script, text)
    # The copy in the build, right before ESP-IDF starts.
    with pytest.raises(SystemExit, match="synthetic/portal"):
        builder.configure(source, idf, dict(os.environ))
    # The whole build from such a folder.
    monkeypatch.setattr(builder, "HERE", tmp_path)
    options = ["--core", "127.0.0.1", "--work", str(tmp_path / "next"), "--from", str(source.parent)]
    monkeypatch.setattr(sys, "argv", ["build_firmware.py", *options])
    monkeypatch.setenv("IDF_PATH", str(idf))
    with pytest.raises(SystemExit, match="synthetic/portal"):
        builder.main()
    assert processes == []
    assert not marker.exists()
    assert not (tmp_path / "next").exists()


# -- the build takes everything from a checked folder and needs no network


def test_the_build_takes_the_sources_from_the_checked_folder(
    builder: ModuleType, source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[tuple[list[str], Any]] = []
    monkeypatch.setattr(builder, "run", lambda command, _place, env=None: started.append((command, env)))
    monkeypatch.setattr(builder, "output", lambda *_command: builder.COMMIT)
    builder.checkout(tmp_path / "next", str(source), {"GIT_ALLOW_PROTOCOL": "file"})
    assert not [word for command, _env in started for word in command if "://" in word]
    [(fetch, env)] = [(command, env) for command, env in started if "fetch" in command]
    assert fetch[-2:] == [str(source), builder.COMMIT]
    assert env["GIT_ALLOW_PROTOCOL"] == "file"


def test_the_patch_is_applied_to_the_sources_whatever_the_owner_named(
    builder: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With GIT_DIR and GIT_WORK_TREE of another repository git leaves the patch out without an error."""
    sources, mine = tmp_path / "xiaozhi", tmp_path / "mine"
    for folder in (sources, mine):
        write(folder / "main" / "one.cc", "int one;\n")
        synthetic_git(folder, "init", "-q")
    write(sources / builder.BOARD / "board.cc", "original\n")
    patch = "--- a/main/one.cc\n+++ b/main/one.cc\n@@ -1 +1 @@\n-int one;\n+int patched;\n"
    write(builder.OVERLAY / "pebbo.patch", f"diff --git a/main/one.cc b/main/one.cc\n{patch}")
    write(builder.OVERLAY / "idf_component.yml", "")
    write(builder.OVERLAY / "sdkconfig.pebbo", "")
    monkeypatch.setenv("GIT_DIR", str(mine / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path))  # The sources lie in it.
    builder.install_overlay(sources, "http://127.0.0.1:8100/xiaozhi/ota/")
    assert (sources / "main" / "one.cc").read_text() == "int patched;\n"
    assert (mine / "main" / "one.cc").read_text() == "int one;\n"


def test_no_program_is_started_without_saying_what_it_inherits(builder: ModuleType) -> None:
    for start in (builder.run, builder.output):
        assert inspect.signature(start).parameters["env"].default is inspect.Parameter.empty


def test_the_component_manager_gets_its_answers_from_files(
    builder: ModuleType, source: Path, tmp_path: Path
) -> None:
    work = tmp_path / "next"
    builder.take_components(source, work / "xiaozhi", work / "component-storage")
    taken = work / "xiaozhi" / "managed_components" / PORTAL
    assert (taken / "src/one.c").read_text() == FILES["src/one.c"]
    # What it asks its server for: the version and the list of its files.
    found = json.loads((work / "component-storage/components/synthetic/portal.json").read_text())
    [version] = found["versions"]
    assert (version["version"], version["component_hash"]) == ("1.0.0", locked_sum(FILES))
    listed = work / "component-storage" / version["checksums"]
    assert listed.read_bytes() == (taken / "CHECKSUMS.json").read_bytes()


def test_the_build_can_contact_nothing_and_no_check_is_off(
    builder: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.com:3128")
    monkeypatch.setenv("NO_PROXY", "components.espressif.com")
    env = builder.build_environment(tmp_path, tmp_path / "storage")
    assert env["IDF_COMPONENT_LOCAL_STORAGE_URL"] == (tmp_path / "storage").as_uri()
    assert {env[name] for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")} == {"http://127.0.0.1:9"}
    assert env["NO_PROXY"] == ""
    assert env["GIT_ALLOW_PROTOCOL"] == "file"
    assert env["IDF_COMPONENT_STRICT_CHECKSUM"] == "1"


def test_a_build_without_checked_sources_names_the_command_that_fetches_them(
    builder: ModuleType, processes: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(builder, "HERE", tmp_path)
    for options in ([], ["--from", str(tmp_path / "nothing")]):
        monkeypatch.setattr(sys, "argv", ["build_firmware.py", "--core", "127.0.0.1", *options])
        with pytest.raises(SystemExit, match=r"fetch_firmware\.py"):
            builder.main()
    assert processes == []


def contents(folder: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes() if path.is_file() else None
        for path in folder.rglob("*")
    }


def make_link(link: Path, folder: Path) -> None:
    """To a folder. On Windows a junction, which needs no rights."""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(folder), str(link))
    else:
        link.symlink_to(folder, target_is_directory=True)


def linked(link: Path, elsewhere: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    make_link(link, elsewhere)


def synthetic_git(folder: Path, *command: str) -> None:
    subprocess.run(["git", *command], cwd=folder, check=True)  # noqa: S603, S607


def own_clone(work: Path, _elsewhere: Path) -> None:
    write(work / "xiaozhi" / "main.cc", "int main;\n")
    synthetic_git(work / "xiaozhi", "init", "-q")
    write(work / "xiaozhi" / "main.cc", "int my_change;\n")


def other_working_tree(work: Path, elsewhere: Path) -> None:
    own_clone(work, elsewhere)
    synthetic_git(work / "xiaozhi", "config", "core.worktree", elsewhere.as_posix())


def git_elsewhere(work: Path, elsewhere: Path) -> None:
    synthetic_git(elsewhere, "init", "-q")
    linked(work / "xiaozhi" / ".git", elsewhere / ".git")


FOREIGN: dict[str, Callable[[Path, Path], None]] = {
    "other files": lambda work, _: write(work / "notes.txt", "not saved elsewhere\n"),
    "an own clone": own_clone,
    "a file": lambda work, _: write(work, "a file\n"),
    "a link": linked,
    "a link to the sources": lambda work, there: linked(work / "xiaozhi", there),
    "a link in the sources": lambda work, there: linked(work / "xiaozhi" / "main", there),
    "a link as .git": git_elsewhere,
    "a file as .git": lambda work, there: write(work / "xiaozhi" / ".git", f"gitdir: {there.as_posix()}\n"),
    "another working tree": other_working_tree,
    "a link to the storage": lambda work, there: linked(work / "component-storage", there),
}


@pytest.mark.parametrize("looks_like_a_build", [False, True])
@pytest.mark.parametrize("what", FOREIGN)
def test_a_build_works_only_in_a_new_folder(
    builder: ModuleType,
    source: Path,
    processes: list[Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    what: str,
    looks_like_a_build: bool,
) -> None:
    work, elsewhere = tmp_path / "mine", tmp_path / "elsewhere"
    if what == "a link":
        elsewhere.mkdir()  # Empty, but it is not the folder that was named.
    else:
        write(elsewhere / "main.cc", "not saved elsewhere\n")
    FOREIGN[what](work, elsewhere)
    if looks_like_a_build and work.is_dir() and what != "a link":
        write(work / ".pebbo-firmware-build", "")
        write(work / "component-cache" / "left.txt", "from a build\n")
    # The result of an earlier build stays where it is, too.
    write(tmp_path / "out" / "pebbo-box-3-check.bin", "earlier\n")
    processes.clear()
    before = contents(tmp_path)
    monkeypatch.setattr(builder, "HERE", tmp_path)
    options = ["--core", "127.0.0.1", "--work", str(work), "--from", str(source.parent)]
    monkeypatch.setattr(sys, "argv", ["build_firmware.py", *options])
    with pytest.raises(SystemExit, match="Name a new folder with --work, or delete this one first"):
        builder.main()
    assert contents(tmp_path) == before
    assert processes == []


def test_the_work_folder_may_be_new_or_empty(builder: ModuleType, source: Path, tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    for name in ("empty", "new"):
        builder.check_work(tmp_path / name, source.parent)


@pytest.mark.parametrize("place", ["the same", "inside", "around"])
def test_the_work_folder_and_the_sources_are_apart(
    builder: ModuleType, source: Path, tmp_path: Path, place: str
) -> None:
    sources = source.parent
    work = {"the same": sources, "inside": sources / "next", "around": tmp_path}[place]
    before = contents(tmp_path)
    with pytest.raises(SystemExit, match="another folder than --from"):
        builder.check_work(work, sources)
    assert contents(tmp_path) == before


def test_checking_out_never_starts_in_a_folder_that_exists(
    builder: ModuleType, processes: list[Any], tmp_path: Path
) -> None:
    write(tmp_path / "mine" / "xiaozhi" / "notes.txt", "not saved elsewhere\n")
    before = contents(tmp_path / "mine")
    with pytest.raises(FileExistsError):
        builder.checkout(tmp_path / "mine", "anywhere", dict(os.environ))
    assert contents(tmp_path / "mine") == before
    assert processes == []


def test_the_build_inherits_nothing_that_could_change_it(
    builder: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Variables with which ESP-IDF, CMake, the compiler, Python and git load code or settings."""
    foreign = [
        "IDF_EXTRA_ACTIONS_PATH",
        "SDKCONFIG_DEFAULTS",
        "IDF_TARGET",
        "IDF_TOOLCHAIN",
        "IDF_COMPONENT_MANAGER",
        "EXTRA_CFLAGS",
        "EXTRA_CXXFLAGS",
        "EXTRA_CPPFLAGS",
        "CFLAGS",
        "LDFLAGS",
        "CC",
        "CPATH",
        "GCC_EXEC_PREFIX",
        "CMAKE_TOOLCHAIN_FILE",
        "CMAKE_GENERATOR",
        "KCONFIG_CONFIG",
        "KCONFIG_FUNCTIONS",
        "COMPONENT_KCONFIGS",
        "ESPTOOL_WRAPPER",
        "ESPTOOL_CFGFILE",
        "PYTHONPATH",
        "PYTHONSTARTUP",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_CONFIG_COUNT",
        "HTTPS_PROXY",
        "SYNTHETIC_NEW_ONE",
    ]
    for name in foreign:
        monkeypatch.setenv(name, "synthetic")
    monkeypatch.setenv("IDF_PATH", "the idf")
    for env in (builder.own_environment(), builder.build_environment(tmp_path, tmp_path / "storage")):
        assert not [name for name in foreign if env.get(name) == "synthetic"]
        assert env["IDF_PATH"] == "the idf"
        assert env["PATH"] == os.environ["PATH"]


# -- fetching them, from a stand-in on this computer


class Answer(NamedTuple):
    content: bytes = b""
    status: int = 200
    location: str = ""
    login: bool = False  # Asks for a name and a password.
    cut: bool = False  # The connection ends in the middle.
    pause: float = 0


def archive(*entries: tuple[str, str | tarfile.TarInfo]) -> bytes:
    """As the registry packs a component: everything below ./"""
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as tar:
        root = tarfile.TarInfo("./")
        root.type = tarfile.DIRTYPE
        tar.addfile(root)
        for name, text in entries:
            if isinstance(text, tarfile.TarInfo):
                tar.addfile(text)
                continue
            entry = tarfile.TarInfo(name)
            entry.size = len(text.encode())
            tar.addfile(entry, io.BytesIO(text.encode()))
    return packed.getvalue()


def link(name: str, target: str, kind: bytes = tarfile.SYMTYPE) -> tuple[str, tarfile.TarInfo]:
    entry = tarfile.TarInfo(name)
    entry.type, entry.linkname = kind, target
    return name, entry


GOOD = tuple((f"./{name}", text) for name, text in FILES.items())


class Registry:
    """The stand-in: what it answers, and what it was asked."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.logins: list[str | None] = []
        self.answers: dict[str, Answer] = {}
        for name in ("portal", "radio"):
            version = {
                "version": "1.0.0",
                "component_hash": locked_sum(FILES),
                "url": f"{name}/files.tgz",
                "checksums": f"{name}/list.json",
            }
            older = {**version, "version": "0.9.0", "component_hash": "b" * 64, "url": "older"}
            self.answers[f"/components/synthetic/{name}.json"] = Answer(
                json.dumps({"versions": [older, version]}).encode()
            )
            self.answers[f"/{name}/files.tgz"] = Answer(archive(*GOOD))
            self.answers[f"/{name}/list.json"] = Answer(b'{"files": []}')


@pytest.fixture
def registry() -> Iterator[Registry]:
    stand_in = Registry()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            stand_in.asked.append(self.path)
            answer = stand_in.answers.get(self.path, Answer(status=404))
            self.send_response(answer.status)
            stand_in.logins.append(self.headers.get("Authorization"))
            if answer.login:
                self.send_header("WWW-Authenticate", 'Basic realm="synthetic"')
            if answer.location:
                self.send_header("Location", answer.location)
            self.send_header("Content-Length", str(len(answer.content)))
            self.end_headers()
            if answer.pause:
                try:
                    for byte in answer.content:
                        self.wfile.write(bytes([byte]))
                        time.sleep(answer.pause)
                except OSError:
                    return
            self.wfile.write(answer.content[: len(answer.content) // 2] if answer.cut else answer.content)

        def log_message(self, *_words: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stand_in.server = server  # type: ignore[attr-defined]
    stand_in.address = f"http://127.0.0.1:{server.server_address[1]}"  # type: ignore[attr-defined]
    yield stand_in
    server.shutdown()
    server.server_close()


@pytest.fixture
def fetcher(
    builder: ModuleType, registry: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> ModuleType:
    """The script that fetches, with the stand-in and a small repository in place of the servers."""
    import fetch_firmware  # type: ignore[import-not-found]

    repository = tmp_path / "repository"
    write(repository / "main.cc", "int main;\n")
    git = ["git", "-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.com"]
    for command in (["init", "-q"], ["add", "."], ["commit", "-q", "--no-gpg-sign", "-m", "Synthetic"]):
        subprocess.run([*git, *command], cwd=repository, check=True)  # noqa: S603
    monkeypatch.setattr(
        builder, "COMMIT", builder.output(["git", "rev-parse", "HEAD"], repository, dict(os.environ))
    )
    monkeypatch.setattr(fetch_firmware, "REPOSITORY", str(repository))
    monkeypatch.setattr(fetch_firmware, "PROTOCOL", "file")
    monkeypatch.setattr(fetch_firmware, "STORAGE", registry.address)
    return fetch_firmware  # type: ignore[no-any-return]


def test_only_the_documented_servers_are_asked_and_only_over_https(builder: ModuleType) -> None:
    import fetch_firmware

    assert fetch_firmware.REPOSITORY == "https://github.com/78/xiaozhi-esp32.git"
    assert fetch_firmware.STORAGE == "https://components-file.espressif.com"
    assert fetch_firmware.PROTOCOL == "https"
    documented = (FIRMWARE.parents[1] / "docs" / "devices.md").read_text(encoding="utf-8")
    assert "`github.com`" in documented
    assert "`components-file.espressif.com`" in documented


def test_fetched_sources_are_checked_and_can_be_built_from(
    builder: ModuleType, fetcher: ModuleType, registry: Any, tmp_path: Path
) -> None:
    folder = tmp_path / "sources"
    fetcher.fetch(folder)
    portal = folder / "xiaozhi" / "managed_components" / PORTAL
    assert {name: (portal / name).read_text() for name in FILES} == FILES
    assert (portal / "CHECKSUMS.json").read_bytes() == b'{"files": []}'
    assert "/older" not in registry.asked
    # Exactly what the build takes: the components and the commit.
    builder.check_sources(folder)
    source = builder.checkout(tmp_path / "work", str(folder / "xiaozhi"), dict(os.environ))
    assert (source / "main.cc").read_text() == "int main;\n"
    assert sorted(path.name for path in tmp_path.iterdir() if "sources" in path.name) == ["sources"]
    # What is there is never replaced.
    with pytest.raises(SystemExit, match="exists"):
        fetcher.fetch(folder)


def header(kind: bytes, size: int, name: str = "./header") -> bytes:
    """The block in front of an entry or of an extra header, whatever size it states."""
    entry = tarfile.TarInfo(name)
    entry.type, entry.size = kind, size
    return entry.tobuf(tarfile.GNU_FORMAT)


def comment(size: int, number: int = 0) -> bytes:
    """What is in an extra header of pax, in whole blocks."""
    start = f"{size} comment{number}=".encode()
    return start + b"x" * (size - len(start) - 1) + b"\n"


def sparse(more: int) -> bytes:
    """A file with holes, and as many further blocks that say where they are."""
    first = bytearray(header(tarfile.GNUTYPE_SPARSE, 0, "./src/one.c"))
    first[482] = 1  # Another block follows.
    first[148:156] = b"%06o\0 " % (sum(first[:148] + b" " * 8 + first[156:]))
    return bytes(first) + (bytes(504) + b"\1" + bytes(7)) * more + bytes(512)


def blocks(*parts: bytes) -> bytes:
    """An archive written block by block, so that no version of tarfile decides what is in it."""
    return gzip.compress(b"".join(parts) + bytes(1024))


FILE = header(tarfile.REGTYPE, 0, "./src/one.c")
SMALL = 2**18
LONG_HEADERS = {
    "for the next entry": blocks(header(tarfile.XHDTYPE, 2**21), comment(2**21), FILE),
    "for all entries": blocks(header(tarfile.XGLTYPE, 2**21), comment(2**21), FILE),
    "a long name": blocks(header(tarfile.GNUTYPE_LONGNAME, 2**21), b"x" * 2**21, FILE),
    "a long target": blocks(header(tarfile.GNUTYPE_LONGLINK, 2**21), b"x" * 2**21, FILE),
    "several for one entry": blocks(*[header(tarfile.XHDTYPE, SMALL), comment(SMALL)] * 5, FILE),
    "of a file with holes": blocks(sparse(2**12)),
    "of a later entry": blocks(FILE, header(tarfile.XHDTYPE, 2**21), comment(2**21), FILE),
}


@pytest.mark.parametrize("piece", [2**30, 2**20, 1000], ids=["at once", "in large pieces", "in small pieces"])
@pytest.mark.parametrize("what", LONG_HEADERS)
def test_a_header_that_would_fill_the_memory_is_not_read(
    fetcher: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str, piece: int
) -> None:
    """Whether tarfile asks for a header at once or in pieces depends on the version of Python."""
    received = 0

    class Pieces(fetcher.Unzipped):  # type: ignore[misc, name-defined]
        def read(self, size: int = -1) -> bytes:
            nonlocal received
            parts = []
            while size > 0 and (part := super().read(min(size, piece))):
                parts.append(part)
                received += len(part)
                size -= len(part)
            return b"".join(parts)

    monkeypatch.setattr(fetcher, "Unzipped", Pieces)
    with pytest.raises(fetcher.Refused, match="a header that is too long"):
        fetcher.unpack(io.BytesIO(LONG_HEADERS[what]), tmp_path / "component")
    # What the entry before it took comes on top.
    assert received <= fetcher.HEADER_BYTES + 1024


def test_the_headers_of_all_entries_together_are_limited(
    fetcher: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """tarfile keeps the headers for all entries until the end."""
    folder = header(tarfile.DIRTYPE, 0, "./src")
    entries = [
        part
        for number in range(6)
        for part in (header(tarfile.XGLTYPE, SMALL), comment(SMALL, number), folder)
    ]
    fetcher.unpack(io.BytesIO(blocks(*entries)), tmp_path / "enough")
    monkeypatch.setattr(fetcher, "HEADERS_BYTES", 2**20)
    with pytest.raises(fetcher.Refused, match="headers that are too long"):
        fetcher.unpack(io.BytesIO(blocks(*entries)), tmp_path / "too much")


def test_headers_for_all_entries_do_not_fill_the_memory_with_copies(
    fetcher: ModuleType, tmp_path: Path
) -> None:
    words = b"".join(b"10 %05x=\n" % number for number in range(2**15))
    words += b"\0" * (-len(words) % 512)
    folder = header(tarfile.DIRTYPE, 0, "./src")
    packed = blocks(header(tarfile.XGLTYPE, len(words)), words, *[folder] * 60)
    tracemalloc.start()
    try:
        fetcher.unpack(io.BytesIO(packed), tmp_path / "component")
        assert tracemalloc.get_traced_memory()[1] < 30 * 2**20
    finally:
        tracemalloc.stop()


def test_a_size_below_zero_does_not_make_room_for_more(fetcher: ModuleType, tmp_path: Path) -> None:
    archive_with_it = blocks(header(tarfile.DIRTYPE, -(2**40), "./src"), FILE)
    # Newer versions of tarfile refuse it themselves.
    with pytest.raises((fetcher.Refused, tarfile.TarError)):
        fetcher.unpack(io.BytesIO(archive_with_it), tmp_path / "component")


OUTSIDE = "../../../../outside.txt"
WRONG = {
    "other files": Answer(archive(*GOOD[:-1], ("./src/two.h", "int other;\n"))),
    "one file more": Answer(archive(*GOOD, ("./src/three.c", "int three;\n"))),
    "one file twice": Answer(archive(*GOOD, GOOD[0])),
    "a link": Answer(archive(*GOOD, link("./src/three.c", "one.c"))),
    "a link to outside": Answer(archive(*GOOD, link("./src/more", "../../../.."))),
    "a hard link": Answer(archive(*GOOD, link("./src/three.c", "./src/one.c", tarfile.LNKTYPE))),
    "a device": Answer(archive(*GOOD, link("./src/three.c", "", tarfile.FIFOTYPE))),
    "a path to outside": Answer(archive(*GOOD, (OUTSIDE, "outside\n"))),
    "a path from the root": Answer(archive(*GOOD, ("/outside.txt", "outside\n"))),
    "a path with a drive": Answer(archive(*GOOD, ("C:/outside.txt", "outside\n"))),
    "a path with backslashes": Answer(archive(*GOOD, ("..\\..\\outside.txt", "outside\n"))),
    "hundreds of headers for one file": Answer(
        blocks(*[header(tarfile.XHDTYPE, 512), comment(512)] * 900, FILE)
    ),
    "a header that is too long": Answer(LONG_HEADERS["for the next entry"]),
    "no archive": Answer(b"<html>Not today</html>"),
    "half an archive": Answer(archive(*GOOD)[:-40]),
    "a connection that ends": Answer(archive(*GOOD), cut=True),
    "an error": Answer(status=503),
}


@pytest.mark.parametrize("what", WRONG)
def test_nothing_stays_of_a_wrong_archive(
    fetcher: ModuleType, registry: Any, tmp_path: Path, what: str
) -> None:
    registry.answers["/radio/files.tgz"] = WRONG[what]
    before = {path for path in tmp_path.rglob("*") if "repository" not in path.parts}
    with pytest.raises(SystemExit, match="synthetic/radio"):
        fetcher.fetch(tmp_path / "sources")
    assert {path for path in tmp_path.rglob("*") if "repository" not in path.parts} == before


@pytest.mark.parametrize(
    "change", [{"component_hash": "b" * 64}, {"version": "1.0.1"}, {"url": "a b"}, {"url": 5}]
)
def test_only_the_locked_version_is_taken(
    fetcher: ModuleType, registry: Any, tmp_path: Path, change: dict[str, Any]
) -> None:
    page = "/components/synthetic/radio.json"
    answer = json.loads(registry.answers[page].content)
    answer["versions"][1] |= change
    registry.answers[page] = Answer(json.dumps(answer).encode())
    with pytest.raises(SystemExit, match="synthetic/radio"):
        fetcher.fetch(tmp_path / "sources")
    assert "/radio/files.tgz" not in registry.asked
    assert not (tmp_path / "sources").exists()


def test_a_redirect_leads_to_no_other_server(fetcher: ModuleType, registry: Any, tmp_path: Path) -> None:
    port = registry.address.rpartition(":")[2]
    registry.answers["/moved"] = Answer(archive(*GOOD))
    registry.answers["/radio/files.tgz"] = Answer(status=302, location=f"http://localhost:{port}/moved")
    with pytest.raises(SystemExit, match="another server"):
        fetcher.fetch(tmp_path / "sources")
    assert "/moved" not in registry.asked
    assert not (tmp_path / "sources").exists()
    # On the same server it is followed, and what comes is checked like everything else.
    registry.answers["/radio/files.tgz"] = Answer(status=302, location="/moved")
    fetcher.fetch(tmp_path / "sources")


@pytest.mark.parametrize("limit", ["ARCHIVE_BYTES", "UNPACKED_BYTES", "UNPACKED_FILES", "SECONDS"])
def test_too_much_or_too_slow_is_stopped(
    fetcher: ModuleType, registry: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    monkeypatch.setattr(fetcher, limit, 1)
    if limit == "SECONDS":
        monkeypatch.setattr(fetcher, "SOURCES_SECONDS", 60)
        registry.answers["/portal/files.tgz"] = Answer(archive(*GOOD), pause=0.05)
    with pytest.raises(SystemExit, match=r"synthetic/portal.*(large|long|many)"):
        fetcher.fetch(tmp_path / "sources")
    assert not (tmp_path / "sources").exists()


@pytest.mark.parametrize("limit", ["SOURCES_BYTES", "SOURCES_SECONDS"])
def test_sources_that_are_too_large_or_slow_are_stopped(
    fetcher: ModuleType, registry: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    monkeypatch.setattr(fetcher, limit, 0)
    with pytest.raises(SystemExit, match="xiaozhi-esp32"):
        fetcher.fetch(tmp_path / "sources")
    assert registry.asked == []
    assert not (tmp_path / "sources").exists()


def test_another_commit_is_not_taken(
    builder: ModuleType, fetcher: ModuleType, registry: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(builder, "COMMIT", "a" * 40)
    with pytest.raises(SystemExit, match="xiaozhi-esp32"):
        fetcher.fetch(tmp_path / "sources")
    assert registry.asked == []
    assert not (tmp_path / "sources").exists()


def test_git_uses_no_environment_of_the_owner_while_fetching(
    fetcher: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A redirect, a proxy or switched-off certificates in it would lead elsewhere."""
    monkeypatch.setenv("https_proxy", "http://proxy.example.com:3128")
    monkeypatch.setenv("GIT_SSL_NO_VERIFY", "1")
    monkeypatch.setenv("SSH_ASKPASS", "synthetic")
    env = fetcher.git_environment()
    assert not [name for name in env if name.upper().endswith("_PROXY") or name.endswith("ASKPASS")]
    assert "GIT_SSL_NO_VERIFY" not in env
    assert env["GIT_TERMINAL_PROMPT"] == "0"


@pytest.fixture
def owners_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Settings of the computer and of the owner that would send git elsewhere or log in."""
    asked = tmp_path / "helper-was-asked"
    helper = f"!f() {{ echo asked > '{asked.as_posix()}'; echo username=owner; echo password=synthetic; }}; f"
    settings = tmp_path / "gitconfig"
    values = {
        "credential.helper": helper,
        "http.sslVerify": "false",
        "http.proxy": "http://127.0.0.1:9",
        "http.sslCAInfo": (tmp_path / "authority.pem").as_posix(),
        "url.http://127.0.0.1:9/.insteadOf": "http",
        "init.templateDir": (tmp_path / "template").as_posix(),
    }
    if os.name == "nt":  # As in the settings that git for Windows brings along.
        values["http.sslBackend"] = "openssl"
    write(tmp_path / "template" / "config", "[http]\n\tproxy = http://127.0.0.1:9\n")
    for name, value in values.items():
        subprocess.run(["git", "config", "--file", str(settings), name, value], check=True)  # noqa: S603, S607
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(settings))
    monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
    home = tmp_path / "home"
    write(home / ".netrc", "machine 127.0.0.1 login owner password synthetic\n")
    shutil.copy(home / ".netrc", home / "_netrc")
    monkeypatch.setenv("HOME", str(home))
    return asked


def test_a_server_that_asks_for_a_login_gets_none(
    fetcher: ModuleType, registry: Any, owners_git: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = "/firmware.git/info/refs?service=git-upload-pack"
    registry.answers[page] = Answer(status=401, login=True)
    monkeypatch.setattr(fetcher, "PROTOCOL", "http")
    monkeypatch.setattr(fetcher, "REPOSITORY", f"{registry.address}/firmware.git")
    with pytest.raises(SystemExit, match="xiaozhi-esp32"):
        fetcher.fetch(tmp_path / "sources")
    # The server itself was asked, not the one that the settings put in its place.
    assert set(registry.asked) == {page}
    assert set(registry.logins) == {None}
    assert not owners_git.exists()


def certificate(folder: Path) -> ssl.SSLContext:
    """A certificate for 127.0.0.1 that no computer knows."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic")])
    now = datetime.now(UTC)
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    (folder / "server.pem").write_bytes(made.public_bytes(serialization.Encoding.PEM))
    secret = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    (folder / "server.key").write_bytes(secret)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(folder / "server.pem", folder / "server.key")
    return context


@pytest.mark.parametrize("known", [False, True])
def test_git_talks_only_to_a_server_with_a_known_certificate(
    fetcher: ModuleType,
    registry: Any,
    owners_git: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    known: bool,
) -> None:
    """Also when the computer's settings switch the check off. Its list of authorities still counts."""
    context = certificate(tmp_path)
    if known:
        shutil.copy(tmp_path / "server.pem", tmp_path / "authority.pem")
    else:
        other = tmp_path / "other"
        other.mkdir()
        certificate(other)
        shutil.copy(other / "server.pem", tmp_path / "authority.pem")
    registry.server.socket = context.wrap_socket(registry.server.socket, server_side=True)
    monkeypatch.setattr(fetcher, "PROTOCOL", "https")
    monkeypatch.setattr(fetcher, "REPOSITORY", f"{registry.address.replace('http:', 'https:')}/firmware.git")
    with pytest.raises(SystemExit, match="xiaozhi-esp32"):
        fetcher.fetch(tmp_path / "sources")
    assert bool(registry.asked) is known


CHILD = """
import pathlib, sys, time
with open(sys.argv[1], "w") as held:
    held.write("held")
    held.flush()
    for beat in range(600):
        pathlib.Path(sys.argv[2]).write_text(str(beat))
        time.sleep(0.05)
"""
PARENT = """
import subprocess, sys, time
child = subprocess.Popen([sys.executable, *sys.argv[1:]])
if "leaves" not in sys.argv[0]:
    time.sleep(60)
"""


@pytest.mark.parametrize("parent", ["stays", "leaves"])
def test_stopping_git_also_stops_what_it_started(
    fetcher: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parent: str
) -> None:
    write(tmp_path / "child.py", CHILD)
    write(tmp_path / f"{parent}.py", PARENT)
    beat, held = tmp_path / "beat", tmp_path / "partial" / "held"
    held.parent.mkdir()
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])

    def too_large(_folder: Path) -> int:
        return fetcher.SOURCES_BYTES + 1 if beat.exists() else 0

    monkeypatch.setattr(fetcher, "folder_bytes", too_large)
    monkeypatch.setattr(fetcher, "SOURCES_SECONDS", 30)
    command = [
        sys.executable,
        str(tmp_path / f"{parent}.py"),
        str(tmp_path / "child.py"),
        str(held),
        str(beat),
    ]
    try:
        if parent == "stays":
            with pytest.raises(fetcher.Refused, match="too large"):
                fetcher.run_git(command, held.parent)
        else:
            monkeypatch.setattr(fetcher, "folder_bytes", lambda _folder: 0)
            fetcher.run_git(command, held.parent)
        last = beat.read_text() if beat.exists() else None
        fetcher.delete(held.parent)
        assert not held.parent.exists()
        time.sleep(0.5)
        assert (beat.read_text() if beat.exists() else None) == last
        assert bystander.poll() is None
    finally:
        bystander.kill()
        bystander.wait()


def test_the_reason_is_not_lost_when_something_stays(
    fetcher: ModuleType,
    registry: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    registry.answers["/radio/files.tgz"] = WRONG["one file more"]
    write(tmp_path / "sources.partial-other" / "notes.txt", "not ours\n")

    def refuse(*_folder: Any, **_options: Any) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(fetcher.shutil, "rmtree", refuse)
    monkeypatch.setattr(fetcher, "PATIENCE", 0.1)
    with pytest.raises(SystemExit, match="synthetic/radio"):
        fetcher.fetch(tmp_path / "sources")
    [left] = [path for path in tmp_path.glob("sources.partial-*") if path.name != "sources.partial-other"]
    assert str(left) in capsys.readouterr().err
    assert (tmp_path / "sources.partial-other" / "notes.txt").exists()
