"""What the build of the body simulator accepts and when it compiles again. Without a compiler."""

import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

FIRMWARE = Path(__file__).parents[2] / "hardware" / "firmware"

# Writes down what it is asked to compile, and names the headers of a file as a compiler does.
COMPILER = r"""
import os, re, sys
from pathlib import Path

here = Path(__file__).parent
arguments = sys.argv[1:]
if arguments == ["--version"]:
    print((here / "version.txt").read_text())
    sys.exit()
target = Path(arguments[arguments.index("-o") + 1])
target.write_text("synthetic")
if "-c" not in arguments:
    sys.exit()
source = Path(arguments[arguments.index("-c") + 1])
with (here / "compiled.txt").open("a") as log:
    log.write(source.name + "\n")
folders = [Path(each[2:]) for each in arguments if each.startswith("-I")]
used, open_files = [], [source]
while open_files:
    file = open_files.pop()
    used.append(file)
    for name in re.findall(r'^#include "(.+)"', file.read_text(encoding="utf-8"), re.MULTILINE):
        for folder in (file.parent, *folders):
            if (folder / name).is_file():
                if folder / name not in used + open_files:
                    open_files.append(folder / name)
                break
if "-MF" in arguments:
    names = " \\\n ".join(str(each).replace(" ", "\\ ") for each in used)
    Path(arguments[arguments.index("-MF") + 1]).write_text(f"{target}: {names}\n", encoding="utf-8")
"""


@pytest.fixture
def simulator(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(FIRMWARE))
    monkeypatch.syspath_prepend(str(FIRMWARE / "simulator"))
    for name in ("build_firmware", "build_simulator"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    import build_simulator  # type: ignore[import-not-found]

    return build_simulator  # type: ignore[no-any-return]


def write(path: Path, text: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def synthetic_sources(simulator: ModuleType, source: Path) -> None:
    """The files the build asks for, with nothing in them but what matters here."""
    for name in simulator.FIRMWARE:
        write(source / "main" / name)
    write(source / "main" / "application.h", "// first\n")
    network = source / "managed_components" / "78__esp-ml307"
    for name in simulator.NETWORK:
        write(network / "src" / name)
    write(source / "managed_components" / "espressif__cjson" / "cJSON" / "cJSON.c")
    write(source / "main" / "assets" / "common" / "popup.ogg", "first")
    write(source / "scripts" / "gen_lang.py", "import sys\nopen(sys.argv[-1], 'w').close()\n")


@pytest.fixture
def compile_again(
    simulator: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Callable[..., list[str]]:
    """Builds with the synthetic compiler and returns what it had to compile."""
    monkeypatch.setattr(simulator, "check_source", lambda source: None)
    folder = tmp_path / "a compiler"
    write(folder / "compiler.py", COMPILER)
    write(folder / "version.txt", "1.0")
    synthetic_sources(simulator, tmp_path / "source")

    def run(source: str = "source") -> list[str]:
        write(folder / "compiled.txt")
        command = [sys.executable, str(folder / "compiler.py")]
        simulator.build(tmp_path / source, tmp_path / "out", command, 2)
        return sorted((folder / "compiled.txt").read_text(encoding="utf-8").split())

    return run


def test_only_what_changed_is_compiled_again(
    compile_again: Callable[..., list[str]], simulator: ModuleType, tmp_path: Path
) -> None:
    everything = compile_again()
    assert {"application.cc", "pebbo_box3_board.cc", "sim_idf.cc", "cJSON.c", "sounds.S"} <= set(everything)
    assert compile_again() == []

    # A header of the firmware alone, as a change of the patch can bring.
    write(tmp_path / "source" / "main" / "application.h", "// second\n")
    again = compile_again()
    assert "pebbo_box3_board.cc" in again
    assert len(again) < len(everything)
    # The same content with an older date, as from another checkout.
    write(tmp_path / "source" / "main" / "settings.cc", "// changed\n")
    os.utime(tmp_path / "source" / "main" / "settings.cc", (1_000_000_000, 1_000_000_000))
    assert compile_again() == ["settings.cc"]
    write(tmp_path / "source" / "main" / "assets" / "common" / "popup.ogg", "second")
    assert compile_again() == ["sounds.S"]
    assert compile_again() == []


def test_other_sources_compilers_and_options_start_afresh(
    compile_again: Callable[..., list[str]],
    simulator: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    everything = compile_again()
    synthetic_sources(simulator, tmp_path / "other")
    assert compile_again("other") == everything
    write(tmp_path / "a compiler" / "version.txt", "2.0")
    assert compile_again("other") == everything
    monkeypatch.setattr(simulator, "INCLUDES", simulator.INCLUDES[:-1])
    assert compile_again("other") == everything
    assert compile_again("other") == []


def test_a_file_that_does_not_compile_is_tried_again(simulator: ModuleType, tmp_path: Path) -> None:
    source, result = tmp_path / "one.cc", tmp_path / "one.cc.o"
    write(source)
    write(result, "of an earlier build")
    fails = [sys.executable, "-c", "import sys; sys.exit('synthetic error')"]
    for _ in range(2):
        assert "synthetic error" in simulator.compile_unit(fails, "1.0", source, result)
        assert not result.exists()


def test_the_compiler_may_have_a_windows_path(simulator: ModuleType, tmp_path: Path) -> None:
    program = Path(sys.executable)
    assert simulator.compiler_command(f'"{program}" c++') == [str(program), "c++"]
    if os.name == "nt":
        assert "\\" in str(program)
        assert simulator.compiler_command(f"{program} c++")[-1] == "c++"
    for missing in ("no-such-compiler-here c++", ""):
        with pytest.raises(SystemExit, match="was not found"):
            simulator.compiler_command(missing)


COMPONENT = "synthetic/network"


@pytest.fixture
def prepared(simulator: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A small repository as build_firmware.py leaves it, with a commit and a patch of its own."""
    source, overlay = tmp_path / "xiaozhi", tmp_path / "overlay"

    def git(*arguments: str) -> str:
        identity = ("-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.com")
        plain = (
            "-c",
            "core.autocrlf=false",
            "-c",
            "commit.gpgsign=false",
            "-c",
            f"core.hooksPath={os.devnull}",
        )
        command = ["git", *identity, *plain, "-C", str(source), *arguments]
        return subprocess.run(  # noqa: S603
            command, capture_output=True, text=True, encoding="utf-8", check=True
        ).stdout

    write(source / ".gitignore", "managed_components/\ndependencies.lock\nbuild/\n")
    write(source / "main" / "application.cc", "int one;\nint two;\n")
    write(source / "main" / "settings.cc", "int three;\n")
    write(source / "main" / "idf_component.yml", "original\n")
    write(source / simulator.BOARD / "board.cc", "original\n")
    git("init", "--quiet")
    git("add", ".")
    git("commit", "--quiet", "-m", "Synthetic firmware")
    monkeypatch.setattr(simulator, "COMMIT", git("rev-parse", "HEAD").strip())
    write(source / "main" / "application.cc", "int one;\nint patched;\n")
    write(overlay / "pebbo.patch", git("diff"))
    monkeypatch.setattr(simulator, "PATCH", overlay / "pebbo.patch")
    monkeypatch.setattr(simulator, "OVERLAY", overlay)
    monkeypatch.setattr(simulator, "COMPONENTS", (COMPONENT,))

    lock = f"dependencies:\n  {COMPONENT}:\n    component_hash: {'a' * 64}\n    version: 1.0.0\n"
    write(overlay / "dependencies.lock", lock)
    write(source / "dependencies.lock", lock)
    write(source / "main" / "idf_component.yml", "of the overlay\n")
    write(source / "sdkconfig.pebbo", "CONFIG_SYNTHETIC=y\n")
    (source / simulator.BOARD / "board.cc").unlink()
    write(source / simulator.BOARD / "pebbo_board.cc", "of the overlay\n")
    write(source / "build" / "result.txt")
    component = source / "managed_components" / "synthetic__network"
    write(component / ".component_hash", "a" * 64)
    write(component / "src" / "tcp.cc", "int tcp;\n")
    listed = [{"path": "src/tcp.cc", "hash": hashlib.sha256(b"int tcp;\n").hexdigest()}]
    write(component / "CHECKSUMS.json", json.dumps({"files": listed}))
    simulator.check_source(source)  # As it should be.
    return source


COMPONENT_FOLDER = "managed_components/synthetic__network"
CHANGES = {
    "a patched file with a further change": ("main/application.cc", "int one;\nint patched;\nint more;\n"),
    "a patched file without the patch": ("main/application.cc", "int one;\nint two;\n"),
    "another file": ("main/settings.cc", "int changed;\n"),
    "a further file": ("main/additional.h", "int additional;\n"),
    "a missing file": ("main/settings.cc", None),
    "another lock": ("dependencies.lock", "dependencies:\n"),
    "no lock": ("dependencies.lock", None),
    "another component": (f"{COMPONENT_FOLDER}/.component_hash", "b" * 64),
    "a changed component": (f"{COMPONENT_FOLDER}/src/tcp.cc", "int changed;\n"),
    "a further file in a component": (f"{COMPONENT_FOLDER}/src/additional.h", "int additional;\n"),
    "a missing file in a component": (f"{COMPONENT_FOLDER}/src/tcp.cc", None),
}


@pytest.mark.parametrize("change", CHANGES)
def test_sources_that_are_not_those_of_the_image_are_refused(
    simulator: ModuleType, prepared: Path, change: str
) -> None:
    name, content = CHANGES[change]
    if content is None:
        (prepared / name).unlink()
    else:
        write(prepared / name, content)
    with pytest.raises(SystemExit, match=re.escape(str(prepared))):
        simulator.check_source(prepared)


def test_another_commit_or_patch_is_refused(
    simulator: ModuleType, monkeypatch: pytest.MonkeyPatch, prepared: Path, tmp_path: Path
) -> None:
    patch = simulator.PATCH.read_text(encoding="utf-8")
    for changed in (patch.replace("int patched", "int newer"), patch.replace("int one", "int none"), ""):
        write(simulator.PATCH, changed)
        with pytest.raises(SystemExit, match=r"pebbo\.patch"):
            simulator.check_source(prepared)
    write(simulator.PATCH, patch)
    simulator.check_source(prepared)
    monkeypatch.setattr(simulator, "COMMIT", "0" * 40)
    with pytest.raises(SystemExit, match="pinned commit"):
        simulator.check_source(prepared)
    with pytest.raises(SystemExit, match="pinned commit"):
        simulator.check_source(tmp_path)


def test_checking_leaves_the_sources_as_they_were(simulator: ModuleType, prepared: Path) -> None:
    def state() -> dict[str, bytes]:
        return {str(path): path.read_bytes() for path in prepared.rglob("*") if path.is_file()}

    before = state()
    simulator.check_source(prepared)
    assert state() == before
