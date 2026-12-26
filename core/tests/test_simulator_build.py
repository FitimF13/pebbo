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
from typing import Any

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
(here / "compiled" / source.name).touch()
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
    escapes = str.maketrans({" ": "\\ ", "#": "\\#", "$": "$$"})
    names = " \\\n ".join(str(each).translate(escapes) for each in used)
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
    compiled = folder / "compiled"
    compiled.mkdir(parents=True)
    write(folder / "compiler.py", COMPILER)
    write(folder / "version.txt", "1.0")
    synthetic_sources(simulator, tmp_path / "source")

    def run(source: str = "source") -> list[str]:
        for old in compiled.iterdir():
            old.unlink()
        command = [sys.executable, str(folder / "compiler.py")]
        simulator.build(tmp_path / source, tmp_path / "out", command, 2)
        return sorted(each.name for each in compiled.iterdir())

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


def test_a_new_header_that_hides_another_starts_afresh(
    compile_again: Callable[..., list[str]],
    simulator: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A fake that is added stands in front of the firmware's own header of that name."""
    write(tmp_path / "source" / "main" / "audio" / "synthetic.h", "// the real one\n")
    write(tmp_path / "source" / "main" / "application.cc", '#include "synthetic.h"\n')
    compile_again()
    assert compile_again() == []
    monkeypatch.setattr(simulator, "FAKE_HEADERS", [*simulator.FAKE_HEADERS, "synthetic.h"])
    assert "application.cc" in compile_again()
    assert compile_again() == []


@pytest.mark.parametrize("folder", ["with a space", "with#a hash", "with $ a dollar"])
def test_a_header_with_an_unusual_path_is_followed(
    compile_again: Callable[..., list[str]], tmp_path: Path, folder: str
) -> None:
    source = f"sources {folder}"
    renamed = tmp_path / source
    (tmp_path / "source").rename(renamed)
    write(renamed / "main" / "settings.cc", '#include "synthetic.h"\n')
    write(renamed / "main" / "synthetic.h", "// first\n")
    compile_again(source)
    assert compile_again(source) == []
    write(renamed / "main" / "synthetic.h", "// second\n")
    assert compile_again(source) == ["settings.cc"]


def test_an_object_from_an_unknown_file_is_never_reused(simulator: ModuleType, tmp_path: Path) -> None:
    """Whatever a compiler may write that is not understood: rather compile once too often."""
    source, result = tmp_path / "one.cc", tmp_path / "one.cc.o"
    write(source)
    rule = "import sys; a = sys.argv; open(a[a.index('-o') + 1], 'w').close()"
    rule += "; open(a[a.index('-MF') + 1], 'w').write('one.cc.o: no-such-header.h')"
    compiler = [sys.executable, "-c", rule]
    for _ in range(2):
        assert simulator.compile_unit(compiler, "1.0", source, result) == ""
        assert result.read_text(encoding="utf-8") == ""
        write(result, "of an earlier build")


def test_the_rule_of_a_compiler_is_read_as_make_does(simulator: ModuleType) -> None:
    rule = "one.o: C:\\\\dir\\ one\\\\\\ two\\a.h \\\n  /b\\#c/$$d.h\n"
    assert simulator.used_files(rule) == ["C:\\\\dir one\\ two\\a.h", "/b#c/$d.h"]


def test_a_file_that_does_not_compile_is_tried_again(simulator: ModuleType, tmp_path: Path) -> None:
    source, result = tmp_path / "one.cc", tmp_path / "one.cc.o"
    write(source)
    write(result, "of an earlier build")
    fails = [sys.executable, "-c", "import sys; sys.exit('synthetic error')"]
    for _ in range(2):
        assert "synthetic error" in simulator.compile_unit(fails, "1.0", source, result)
        assert not result.exists()


def test_the_compiler_may_have_a_windows_path(simulator: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    for missing in ("no-such-compiler-here c++", ""):
        with pytest.raises(SystemExit, match="was not found"):
            simulator.compiler_command(missing)
    program = sys.executable
    assert simulator.compiler_command(f'"{program}" c++') == [program, "c++"]
    if os.name == "nt":
        monkeypatch.setattr(simulator.shutil, "which", lambda name: name)
        assert simulator.compiler_command(r"C:\tools\zig.exe c++") == [r"C:\tools\zig.exe", "c++"]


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

    code = hashlib.sha256(b"int tcp;\n").hexdigest()
    checksum = hashlib.sha256(f"src/tcp.cc{code}".encode()).hexdigest()
    lock = f"dependencies:\n  {COMPONENT}:\n    component_hash: {checksum}\n    version: 1.0.0\n"
    write(overlay / "not_in_lock.json", "{}")
    write(overlay / "dependencies.lock", lock)
    write(source / "dependencies.lock", lock)
    write(source / "main" / "idf_component.yml", "of the overlay\n")
    write(source / "sdkconfig.pebbo", "CONFIG_SYNTHETIC=y\n")
    (source / simulator.BOARD / "board.cc").unlink()
    write(source / simulator.BOARD / "pebbo_board.cc", "of the overlay\n")
    write(source / "build" / "result.txt")
    component = source / "managed_components" / "synthetic__network"
    write(component / ".component_hash", checksum)
    write(component / "src" / "tcp.cc", "int tcp;\n")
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


def test_git_looks_at_the_sources_and_not_at_what_the_owner_names(
    simulator: ModuleType, prepared: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "another.git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path / "overlay"))
    simulator.check_source(prepared)


def test_checking_leaves_the_sources_as_they_were(simulator: ModuleType, prepared: Path) -> None:
    def state() -> dict[str, bytes]:
        return {str(path): path.read_bytes() for path in prepared.rglob("*") if path.is_file()}

    before = state()
    simulator.check_source(prepared)
    assert state() == before


# -- the folder it writes into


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


def own_project(out: Path, _elsewhere: Path) -> None:
    write(out / "include" / "mine.h", "not saved elsewhere\n")


def own_sounds(out: Path, _elsewhere: Path) -> None:
    write(out / "sounds.S", "not saved elsewhere\n")


def linked_folder(out: Path, elsewhere: Path) -> None:
    make_link(out, elsewhere)


def linked_headers(out: Path, elsewhere: Path) -> None:
    make_link(out / "include" / "more", elsewhere)


def linked_objects(out: Path, elsewhere: Path) -> None:
    make_link(out / "objects" / "more", elsewhere)


def second_name(out: Path, elsewhere: Path) -> None:
    """Writing to one name of a file changes it under the other one, too."""
    (elsewhere / "sounds.S").write_bytes((out / "sounds.S").read_bytes())
    (out / "sounds.S").unlink()
    os.link(elsewhere / "sounds.S", out / "sounds.S")


def changed_by_hand(out: Path, _elsewhere: Path) -> None:
    write(out / "include" / "sim_new.h", "not saved elsewhere\n")


@pytest.mark.parametrize(
    ("built_before", "damage"),
    [
        (False, own_project),
        (False, own_sounds),
        (False, linked_folder),
        (True, own_project),
        (True, linked_headers),
        (True, linked_objects),
        (True, second_name),
        (True, changed_by_hand),
    ],
)
def test_nothing_is_touched_that_the_build_did_not_write(
    compile_again: Callable[..., list[str]],
    tmp_path: Path,
    built_before: bool,
    damage: Callable[[Path, Path], None],
) -> None:
    out, elsewhere = tmp_path / "out", tmp_path / "elsewhere"
    write(elsewhere / "mine.h", "not saved elsewhere\n")
    if built_before:
        compile_again()
        write(tmp_path / "source" / "main" / "settings.cc", "// changed\n")
    damage(out, elsewhere)
    before = contents(tmp_path)
    with pytest.raises(SystemExit, match="Name a new folder with --out, or delete this one first"):
        compile_again()
    after = contents(tmp_path)
    assert {name: after[name] for name in before if not name.startswith("a compiler/")} == {
        name: before[name] for name in before if not name.startswith("a compiler/")
    }
    assert not set(after) - set(before)


def test_a_name_that_cannot_be_looked_up_is_foreign(
    compile_again: Callable[..., list[str]], tmp_path: Path
) -> None:
    """Windows finds a name with a dot at the end only in a special notation."""
    out = tmp_path / "out"
    write(out / "include" / "mine.h", "not saved elsewhere\n")
    special = "\\\\?\\" if os.name == "nt" else ""
    note = f"{special}{out.resolve()}{os.sep}a_note."
    descriptor = os.open(note, os.O_CREAT | os.O_WRONLY)
    os.close(descriptor)
    try:
        with pytest.raises(SystemExit, match="Name a new folder with --out"):
            compile_again()
        assert (out / "include" / "mine.h").read_text() == "not saved elsewhere\n"
        assert sorted(os.listdir(out)) == ["a_note.", "include"]
    finally:
        os.unlink(note)


def test_what_someone_adds_during_a_build_stays_foreign(
    compile_again: Callable[..., list[str]],
    simulator: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out, compile_unit = tmp_path / "out", simulator.compile_unit

    def meanwhile(*unit: Any) -> Any:
        write(out / "include" / "mine.h", "not saved elsewhere\n")
        return compile_unit(*unit)

    monkeypatch.setattr(simulator, "compile_unit", meanwhile)
    compile_again()
    with pytest.raises(SystemExit, match=r"mine\.h.*Name a new folder with --out"):
        compile_again()
    assert (out / "include" / "mine.h").read_text() == "not saved elsewhere\n"


def hard_link(listed: Path, elsewhere: Path) -> None:
    (elsewhere / "mine.json").write_bytes(listed.read_bytes())
    listed.unlink()
    os.link(elsewhere / "mine.json", listed)


def folder_link(listed: Path, elsewhere: Path) -> None:
    listed.unlink()
    make_link(listed, elsewhere)


@pytest.mark.parametrize(
    "damage",
    [
        hard_link,
        folder_link,
        lambda listed, _: write(listed, "[]"),
        lambda listed, _: write(listed, '{"sounds.S": 1}'),
        lambda listed, _: write(listed, '"sounds.S"'),
        lambda listed, _: write(listed, "not saved elsewhere\n"),
        lambda listed, _: listed.write_bytes(b"\xff"),
        lambda listed, _: write(listed, "[" * 100_000),
    ],
    ids=["hard link", "link", "list", "numbers", "text", "no JSON", "no text", "deep"],
)
def test_a_list_of_files_from_elsewhere_counts_for_nothing(
    compile_again: Callable[..., list[str]],
    simulator: ModuleType,
    tmp_path: Path,
    damage: Callable[[Path, Path], None],
) -> None:
    out, elsewhere = tmp_path / "out", tmp_path / "elsewhere"
    elsewhere.mkdir()
    compile_again()
    write(tmp_path / "source" / "main" / "settings.cc", "// changed\n")
    damage(out / simulator.WRITTEN, elsewhere)
    before = contents(out), contents(elsewhere)
    with pytest.raises(SystemExit, match="Name a new folder with --out, or delete this one first"):
        compile_again()
    assert (contents(out), contents(elsewhere)) == before


def test_a_name_in_the_list_never_leads_out_of_the_folder(
    compile_again: Callable[..., list[str]], simulator: ModuleType, tmp_path: Path
) -> None:
    listed, notes = tmp_path / "out" / simulator.WRITTEN, tmp_path / "elsewhere" / "notes.txt"
    write(notes, "not saved elsewhere\n")
    compile_again()
    own = json.loads(listed.read_text())
    away = ["include/../../elsewhere/notes.txt", "include/gone.h"]
    write(listed, json.dumps(own | dict.fromkeys(away, simulator.digest(notes.read_bytes()))))
    assert compile_again() == []
    assert notes.read_text() == "not saved elsewhere\n"
    assert json.loads(listed.read_text()) == own


def test_a_program_that_appears_during_the_build_is_not_replaced(
    compile_again: Callable[..., list[str]],
    simulator: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program = tmp_path / "out" / ("simulator.exe" if os.name == "nt" else "simulator")
    compile_unit = simulator.compile_unit

    def meanwhile(*unit: Any) -> Any:
        write(program, "not saved elsewhere\n")
        return compile_unit(*unit)

    monkeypatch.setattr(simulator, "compile_unit", meanwhile)
    with pytest.raises(SystemExit, match="appeared during the build"):
        compile_again()
    assert program.read_text() == "not saved elsewhere\n"


def test_a_failed_build_can_be_repeated(
    compile_again: Callable[..., list[str]],
    simulator: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compile_again()
    compile_unit = simulator.compile_unit
    for name in ("settings.cc", "application.cc"):
        write(tmp_path / "source" / "main" / name, "// changed\n")

    def half(command: list[str], state: str, path: Path, result: Path) -> Any:
        if path.name == "application.cc":
            return "synthetic failure"
        return compile_unit(command, state, path, result)

    monkeypatch.setattr(simulator, "compile_unit", half)
    with pytest.raises(SystemExit, match="synthetic failure"):
        compile_again()
    monkeypatch.setattr(simulator, "compile_unit", compile_unit)
    assert compile_again() == ["application.cc"]


@pytest.mark.parametrize("place", ["source", "source/main/sim"])
def test_nothing_is_built_inside_the_sources(
    compile_again: Callable[..., list[str]], simulator: ModuleType, tmp_path: Path, place: str
) -> None:
    before = contents(tmp_path / "source")
    with pytest.raises(SystemExit, match="--out must not be inside --source"):
        simulator.build(tmp_path / "source", tmp_path / place, [sys.executable, "none"], 1)
    assert contents(tmp_path / "source") == before


def test_the_sources_are_only_read(compile_again: Callable[..., list[str]], tmp_path: Path) -> None:
    language = tmp_path / "source" / "main" / "assets" / "lang_config.h"
    before = contents(tmp_path / "source")
    compile_again()
    assert contents(tmp_path / "source") == before
    # The firmware build leaves the same text there. Another one would be compiled instead.
    write(language, "")
    compile_again()
    write(language, "// another language\n")
    with pytest.raises(SystemExit, match="lang_config"):
        compile_again()
    assert language.read_text() == "// another language\n"
