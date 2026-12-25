"""Reading which headers have code in the body firmware, with small made-up builds."""

import hashlib
import json
import struct
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

FIRMWARE = Path(__file__).parents[2] / "hardware" / "firmware"
MIT = "/*\n * Copyright (c) 2020 Example Ltd\n *\n * SPDX-License-Identifier: MIT\n */\n"


@pytest.fixture
def reader(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(FIRMWARE))
    for name in ("notices", "read_build"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    import read_build  # type: ignore[import-not-found]

    return read_build  # type: ignore[no-any-return]


# -- made-up records of a build -------------------------------------------------------------


def ninja_record(outputs: dict[str, list[str]]) -> bytes:
    """What Ninja writes into .ninja_deps."""
    data = b"# ninjadeps\n" + struct.pack("<I", 4)
    numbers: dict[str, int] = {}
    for output, files in outputs.items():
        for path in (output, *files):
            if path in numbers:
                continue
            name = path.encode()
            name += b"\0" * (-len(name) % 4)
            data += struct.pack("<I", len(name) + 4) + name + struct.pack("<I", ~len(numbers) & 0xFFFFFFFF)
            numbers[path] = len(numbers)
        body = struct.pack(f"<{3 + len(files)}I", numbers[output], 0, 0, *(numbers[file] for file in files))
        data += struct.pack("<I", len(body) | 0x80000000) + body
    return data


def line_table(files: list[str], rows: list[tuple[int, int]], offset: int = 0, length: int = 96) -> list[str]:
    """One unit as readelf prints it. A row is an address and the number of a file, 0 ends the sequence."""
    steps = [f"Extended opcode 2: set Address to {rows[0][0]:#x}"]
    at = rows[0][0]
    for address, file in rows:
        if address > at:
            steps.append(f"Advance PC by {address - at} to {address:#x}")
            at = address
        if file:
            steps += [
                f"Set File Name to entry {file} in the File Name Table",
                "Advance Line by 3 to 4",
                "Copy",
            ]
        else:
            steps.append("Extended opcode 1: End of Sequence")
    return [
        f"  Offset:                      {offset:#x}",
        f"  Length:                      {length}",
        "  DWARF Version:               5",
        "",
        " The Directory Table (offset 0x22, lines 1, columns 1):",
        "  Entry\tName",
        "  0\t(line_strp)\t(offset: 0x0): /IDF",
        "",
        f" The File Name Table (offset 0x2c, lines {len(files)}, columns 2):",
        "  Entry\tDir\tName",
        *(
            f"  {number}\t(udata)\t0\t(line_strp)\t(offset: 0x1): {file}"
            for number, file in enumerate(files, 1)
        ),
        "",
        " Line Number Statements:",
        *(f"  [0x{number:08x}]  {step}" for number, step in enumerate(steps)),
        "",
    ]


def program(size: int) -> bytes:
    """A program with nothing but the heads of its sections, of which one holds line tables."""
    names = b"\0.debug_line\0.shstrtab\0"
    head = b"\x7fELF\x01\x01".ljust(32, b"\0") + struct.pack("<I10xHHH", 52 + len(names), 40, 3, 2)
    sections = [(0,) * 10, (1, 1, 0, 0, 0, size, 0, 0, 1, 0), (13, 3, 0, 0, 52, len(names), 0, 0, 1, 0)]
    return head.ljust(52, b"\0") + names + b"".join(struct.pack("<10I", *section) for section in sections)


PARTS = [(0x42000000, 0x40, "liba.a(a.c.obj)"), (0x42000040, 0x40, "liba.a(b.c.obj)")]
A, B = (part[2] for part in PARTS)


@pytest.fixture
def sources(reader: ModuleType, tmp_path: Path) -> Any:
    folders = {name: tmp_path / name for name in ("esp-idf", "xiaozhi-esp32", "compiler")}
    for folder in folders.values():
        folder.mkdir()
    return reader.Sources(folders)


@pytest.fixture
def build(reader: ModuleType, sources: Any, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A finished build with two objects, and the lists of the inventory that belong to it."""
    idf: Path = sources.folders["esp-idf"]
    folder: Path = sources.folders["xiaozhi-esp32"]
    for name, text in {"a.c": "", "b.c": "", "mit.h": MIT, "bare.h": "#pragma once\n"}.items():
        (idf / name).write_text(text, encoding="utf-8")
    lines = [f" .text  0x{address:08x}  0x{size:x} esp-idf/a/{item}" for address, size, item in PARTS]
    linker_map = "\n".join(["", "Linker script and memory map", *lines, "OUTPUT(x.elf)", ""])
    ninja = "build esp-idf/a/liba.a: LINK esp-idf/a/a.c.obj esp-idf/a/b.c.obj | other\n"
    record = ninja_record(
        {
            f"esp-idf/a/{name}.c.obj": [
                f"{idf.as_posix()}/{file}" for file in (f"{name}.c", "mit.h", "bare.h")
            ]
            for name in "ab"
        }
    )
    for stage, inner in reader.STAGES:
        base = folder / "build" / inner
        (base / "gdbinit").mkdir(parents=True)
        (base / f"{stage}.map").write_text(linker_map, encoding="utf-8")
        (base / "build.ninja").write_text(ninja, encoding="utf-8")
        (base / ".ninja_deps").write_bytes(record)
        (base / f"{stage}.elf").write_bytes(program(100))
        (base / "gdbinit/prefix_map").write_text(
            f"set substitute-path /IDF {idf.as_posix()}\n", encoding="utf-8"
        )
    table = line_table(
        ["a.c", "mit.h", "b.c"],
        [
            (0x42000000, 1),
            (0x42000010, 2),
            (0x42000018, 1),
            (0x42000040, 3),
            (0x42000050, 2),
            (0x42000054, 0),
        ],
    )

    def dump(elf: Path, compiler: Path) -> Iterator[str]:
        yield from table

    monkeypatch.setattr(reader, "dump_lines", dump)
    monkeypatch.setattr(reader.notices, "checked_objects", lambda: {A, B})
    return folder


# -- the whole reading ----------------------------------------------------------------------


def test_the_lists_of_a_small_build(reader: ModuleType, build: Path, sources: Any, tmp_path: Path) -> None:
    lists, runtime, compiled, facts = reader.read_build(build, sources, {"t.txt": "Nothing about it."})
    rows = [line for line in lists["headers.txt"].splitlines() if not line.startswith("#")]
    assert rows == ["esp-idf/bare.h\t-\t2", "esp-idf/mit.h\tMIT\t2"]
    rows = [line for line in lists["header-code.txt"].splitlines() if not line.startswith("#")]
    # The same object is in the program and in the bootloader here, so its bytes count twice.
    assert rows == [
        "esp-idf/mit.h",
        "\tlicence\tMIT",
        "\tcopyright\tCopyright (c) 2020 Example Ltd",
        f"\tcode\t{A}\t16",
        f"\tcode\t{B}\t8",
    ]
    assert not any(runtime.values())
    assert facts[-1] == "1 headers with 24 bytes of instructions in 2 objects"
    # The check of the inventory reads the same list.
    assert reader.notices.header_code(lists["header-code.txt"]) == {
        "esp-idf/mit.h": (["MIT"], ["Copyright (c) 2020 Example Ltd"], {A: 16, B: 8})
    }
    assert reader.read_build(build, sources, {"t.txt": "Nothing about it."}).lists == lists
    assert compiled == {A: {"esp-idf/a.c"}, B: {"esp-idf/b.c"}}
    rows = [line for line in lists["header-notices.txt"].splitlines() if not line.startswith("#")]
    assert rows == ["1\t-\tCopyright (c) 2020 Example Ltd", "\tesp-idf/mit.h"]
    everything = json.dumps([lists, runtime, facts, sorted(compiled)])
    assert tmp_path.as_posix() not in everything
    assert tmp_path.name not in everything


@pytest.mark.parametrize(
    "missing",
    [
        "xiaozhi.map",
        ".ninja_deps",
        "build.ninja",
        "xiaozhi.elf",
        "gdbinit/prefix_map",
        "bootloader/bootloader.elf",
    ],
)
def test_an_incomplete_build_is_refused(reader: ModuleType, build: Path, sources: Any, missing: str) -> None:
    (build / "build" / missing).unlink()
    with pytest.raises(ValueError, match=r"The build is not complete: .* is missing") as error:
        reader.read_build(build, sources, {})
    assert str(build) not in str(error.value)


def test_another_image_or_a_missing_header_is_refused(
    reader: ModuleType, build: Path, sources: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    header = sources.folders["esp-idf"] / "mit.h"
    header.unlink()
    with pytest.raises(ValueError, match=r"Missing: esp-idf/mit\.h"):
        reader.read_build(build, sources, {})
    header.write_text(MIT, encoding="utf-8")
    monkeypatch.setattr(reader.notices, "checked_objects", lambda: {A})
    with pytest.raises(ValueError, match="object files of the checked image"):
        reader.read_build(build, sources, {})


def run(reader: ModuleType, monkeypatch: pytest.MonkeyPatch, build: Path, task: str) -> None:
    monkeypatch.setattr(sys, "argv", ["read_build.py", "--build", str(build), task])
    reader.main()


def test_check_compares_with_the_kept_lists_and_write_makes_them(
    reader: ModuleType,
    build: Path,
    sources: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    kept = tmp_path / "notices"
    kept.mkdir()
    monkeypatch.setattr(reader.notices, "NOTICES", kept)
    files: dict[str, Any] = {item: {} for item in reader.notices.RUNTIME_OBJECTS}
    entry = {"files": files, "objects": ["liba.a"], "licence": "MIT", "copyright": "", "texts": []}
    monkeypatch.setattr(reader.notices, "load", lambda: {"image": [entry], "texts": {}})
    monkeypatch.setattr(reader, "sources_of", lambda _: sources)
    with pytest.raises(SystemExit, match=r"headers\.txt differs"):
        run(reader, monkeypatch, build, "--check")
    assert not list(kept.iterdir())
    run(reader, monkeypatch, build, "--write")
    run(reader, monkeypatch, build, "--check")
    said = capsys.readouterr().out
    assert "The lists in notices/ are those of this build" in said
    # Both source files here are empty, and that is not counted as a notice that was found.
    assert "The notices of 0 source files are in the entries of their objects; 2 more have no notice." in said
    # A source file with a notice that the entry of its object does not have.
    source = sources.folders["esp-idf"] / "a.c"
    source.write_text(MIT.replace("MIT", "Zlib"), encoding="utf-8")
    with pytest.raises(SystemExit, match=r"a\.c: no entry for its licence: Zlib\n.*a\.c: not in the texts"):
        run(reader, monkeypatch, build, "--check")
    source.write_text("", encoding="utf-8")
    listed = kept / "header-code.txt"
    good = listed.read_text(encoding="utf-8")
    # One byte count, one line less, and another order are all found.
    for bad in (
        good.replace("\t16", "\t17"),
        good.rpartition("\tcode")[0],
        good.replace("\tlicence\tMIT\n", ""),
    ):
        listed.write_text(bad, encoding="utf-8")
        with pytest.raises(SystemExit, match=r"header-code\.txt differs"):
            run(reader, monkeypatch, build, "--check")
    listed.write_text(good, encoding="utf-8")
    files["libgcc.a(_sqrtf.o)"] = {"libgcc/other.S": "not read"}
    with pytest.raises(SystemExit, match=r"Other source files for libgcc\.a\(_sqrtf\.o\)"):
        run(reader, monkeypatch, build, "--check")
    (build / "build/.ninja_deps").write_bytes(b"")
    with pytest.raises(SystemExit, match="The build could not be read"):
        run(reader, monkeypatch, build, "--check")


@pytest.mark.parametrize("wrong", ["firmware", "esp-idf", "changed", "compiler", "none"])
def test_only_a_build_from_the_pinned_sources_is_read(
    reader: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wrong: str
) -> None:
    pins = reader.build_firmware
    build, idf, compiler = (tmp_path / name for name in ("xiaozhi", "idf", "gcc"))
    (build / "build").mkdir(parents=True)
    compiler.mkdir()
    version = "15.0.0_1" if wrong == "compiler" else pins.COMPILER.removeprefix("esp-")
    (compiler / "package.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    described = {
        "idf_path": str(idf),
        "project_path": str(build),
        "c_compiler": str(compiler / "bin" / "xtensa-esp32s3-elf-gcc"),
    }
    (build / "build/project_description.json").write_text(json.dumps(described), encoding="utf-8")

    def git(command: list[str], folder: Path, _env: dict[str, str]) -> str:
        if command[1] == "status":
            return " M components/log/log.c" if wrong == "changed" else ""
        if folder == build:
            return "0" * 40 if wrong == "firmware" else str(pins.COMMIT)
        return "0" * 40 if wrong == "esp-idf" else str(pins.IDF_COMMIT)

    monkeypatch.setattr(pins, "output", git)
    if wrong == "none":
        assert reader.sources_of(build).name(f"{idf.as_posix()}/a.h") == "esp-idf/a.h"
        return
    with pytest.raises(ValueError, match=r"pinned commit|changed files|compiler package"):
        reader.sources_of(build)


# -- single records -------------------------------------------------------------------------


def test_ninjas_record_is_read(reader: ModuleType) -> None:
    outputs = {"a.obj": ["a.c", "C:/idf/long name.h"], "b.obj": ["C:/idf/long name.h"], "c.obj": []}
    assert reader.read_deps(ninja_record(outputs)) == outputs


def test_a_damaged_record_of_ninja_is_refused(reader: ModuleType) -> None:
    good = ninja_record({"a.obj": ["a.c", "b.h"]})
    head = b"# ninjadeps\n" + struct.pack("<I", 4)
    for bad in (
        b"",
        good[:-1],
        good[:-6],
        good.replace(struct.pack("<I", 4), struct.pack("<I", 3), 1),
        head + struct.pack("<I", 8) + b"a.c\0" + struct.pack("<I", 7),
        head + struct.pack("<5I", 16 | 0x80000000, 0, 0, 0, 5),
        head + struct.pack("<I", 0),
    ):
        with pytest.raises(ValueError, match="Ninja's record of dependencies"):
            reader.read_deps(bad)


def test_an_object_without_a_record_is_refused_unless_it_is_assembler(
    reader: ModuleType, sources: Any
) -> None:
    ninja = "build a/liba.a: LINK a/a.c.obj a/start.S.obj\n"
    read = reader.headers_read(["liba.a(start.S.obj)", "libc.a(x.o)"], ninja, {}, sources)
    assert read == {"liba.a(start.S.obj)": set()}
    with pytest.raises(ValueError, match="no record of the files read for"):
        reader.headers_read([A], ninja, {}, sources)


def test_objects_without_a_readable_source_are_counted_and_named(
    reader: ModuleType, build: Path, sources: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert not any("no source" in fact for fact in reader.read_build(build, sources, {}).facts)
    start, sound = "liba.a(start.S.obj)", "liba.a(sound.ogg.S.obj)"
    made = f"{sources.folders['xiaozhi-esp32'].as_posix()}/build/sound.ogg.S"
    for stage, inner in reader.STAGES:
        base = build / "build" / inner
        ninja = (base / "build.ninja").read_text(encoding="utf-8")
        ninja = ninja.replace(" | other", " esp-idf/a/start.S.obj esp-idf/a/sound.ogg.S.obj | other")
        (base / "build.ninja").write_text(ninja, encoding="utf-8")
        with (base / ".ninja_deps").open("rb") as record:
            deps = reader.read_deps(record.read())
        (base / ".ninja_deps").write_bytes(ninja_record({**deps, "esp-idf/a/sound.ogg.S.obj": [made]}))
        lines = [" .text  0x42000080  0x10 esp-idf/a/" + start, " .text  0x42000090  0x10 esp-idf/a/" + sound]
        text = (base / f"{stage}.map").read_text(encoding="utf-8")
        text = text.replace("OUTPUT(x.elf)", "\n".join([*lines, "OUTPUT(x.elf)"]))
        (base / f"{stage}.map").write_text(text, encoding="utf-8")
    monkeypatch.setattr(reader.notices, "checked_objects", lambda: {A, B, start, sound})
    facts = reader.read_build(build, sources, {}).facts
    assert f"1 assembler objects without a record of Ninja, so no source or header was read: {start}" in facts
    assert f"1 objects have no source but files that the build wrote itself: {sound}" in facts


def test_a_file_outside_the_sources_is_named_without_its_folder(reader: ModuleType, sources: Any) -> None:
    root = sources.folders["esp-idf"].as_posix()
    assert sources.name(f"{root}/a/../b/./x.h") == "esp-idf/b/x.h"
    for path in ("C:/Users/somebody/x.h", f"{root}/../other/x.h"):
        with pytest.raises(ValueError, match="outside the firmware") as error:
            sources.name(path)
        assert "somebody" not in str(error.value)
    for name in ("esp-idf/../x.h", "elsewhere/x.h"):
        with pytest.raises(ValueError, match="Not a file"):
            sources.path(name)


def test_instructions_are_assigned_to_their_file_and_object(reader: ModuleType) -> None:
    first = line_table(["a.c", "x.h"], [(0x42000000, 1), (0x42000010, 2), (0x42000018, 0)])
    # The linker left the function of the second table out: its lines start at an address without code.
    second = line_table(["b.c"], [(0, 1), (0x20, 0)], offset=100)
    spans, units = reader.read_lines([*first, *second], PARTS, 200)
    assert units == 2
    assert spans == {A: {"/IDF/a.c": [(0x42000000, 0x42000010)], "/IDF/x.h": [(0x42000010, 0x42000018)]}}


def test_unknown_or_cut_line_tables_are_refused(reader: ModuleType) -> None:
    good = line_table(["a.c"], [(0x42000000, 1), (0x42000010, 0)])
    assert reader.read_lines(good, PARTS, 100)[1] == 1
    unknown = [line.replace("Advance PC by", "Jump by") for line in good]
    end = next(at for at, line in enumerate(good) if "End of Sequence" in line)
    for bad, size, message in (
        ([], 0, "end early"),
        (good, 101, "end early"),
        (good[:end], 100, "end early"),
        ([*good, *line_table(["a.c"], [(0x42000000, 1), (0x42000010, 0)], offset=104)], 200, "a gap"),
        (unknown, 100, "not understood"),
        (line_table(["a.c"], [(0x42000000, 2), (0x42000010, 0)]), 100, "does not list"),
    ):
        with pytest.raises(ValueError, match=message):
            reader.read_lines(bad, PARTS, size)


def test_code_that_two_copies_describe_counts_once(reader: ModuleType, sources: Any) -> None:
    """The linker keeps one copy of an inline function, and the tables of dropped copies point at it."""
    folders = [("/IDF", sources.folders["esp-idf"].as_posix())]
    read = {A: {"esp-idf/x.h"}}
    spans = {
        A: {"/IDF/x.h": [(0, 16), (0, 16), (8, 24)], "/IDF/a.c": [(32, 40)]},
        "libc.a(x.o)": {"/other/y.h": [(64, 72)]},
    }
    assert reader.header_code(spans, read, folders, sources) == {("esp-idf/x.h", A): 24}
    # A compiled library may describe the same function under a name of its own, but nothing else.
    spans[A]["/other/x.h"] = [(4, 12)]
    assert reader.header_code(spans, read, folders, sources) == {("esp-idf/x.h", A): 24}
    spans[A]["/other/x.h"] = [(48, 52)]
    with pytest.raises(ValueError, match="a file that the build does not know"):
        reader.header_code(spans, read, folders, sources)
    del spans[A]["/other/x.h"]
    with pytest.raises(ValueError, match=r"a header that was not read for it: esp-idf/x\.h"):
        reader.header_code(spans, {A: set()}, folders, sources)


def test_the_files_of_runtime_objects_must_be_gccs(reader: ModuleType) -> None:
    item = "libgcc.a(_sqrtf.o)"
    path = "/w/gcc/libgcc/config/xtensa/ieee754-sf.S"
    assert reader.runtime_files({item: {path: [(0, 4)]}})[item] == ["libgcc/config/xtensa/ieee754-sf.S"]
    with pytest.raises(ValueError, match="not part of GCC"):
        reader.runtime_files({item: {"/w/other/a.c": [(0, 4)]}})


def test_the_size_of_the_line_tables_is_read(reader: ModuleType) -> None:
    assert reader.line_table_size(program(1234)) == 1234
    with pytest.raises(ValueError, match="Not a program"):
        reader.line_table_size(b"something else")
    with pytest.raises(ValueError, match="no line tables"):
        reader.line_table_size(program(1).replace(b".debug_line", b".debug_info"))


def test_readelf_is_only_taken_from_the_compiler_package(reader: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="The compiler package has no readelf"):
        list(reader.dump_lines(tmp_path / "a.elf", tmp_path))


@pytest.mark.parametrize("complaint", [0, 1000, 1_000_000])
def test_a_complaint_of_readelf_is_an_error_and_never_stops_the_reading(
    reader: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, complaint: int
) -> None:
    tool = tmp_path / reader.READELF[0]
    tool.parent.mkdir()
    tool.write_text("", encoding="utf-8")
    # More than a pipe holds, written before the first line of the table.
    folder = f"{tmp_path.as_posix()}/"
    text = f"readelf: Error: {folder}a.elf: bad\\nmore\\n"
    code = (
        f"import sys; sys.stderr.write(('{text}' * {complaint})[:{complaint}]); sys.stderr.flush();"
        " print('one'); print('two')"
    )
    popen = subprocess.Popen

    def fake(command: list[str], **options: Any) -> Any:
        assert command[0] == str(tool)
        process = popen([sys.executable, "-c", code], **options)
        stop = threading.Timer(20, process.kill)
        stop.daemon = True
        stop.start()
        return process

    monkeypatch.setattr(reader.subprocess, "Popen", fake)
    lines = reader.dump_lines(tmp_path / "a.elf", tmp_path)
    assert [next(lines).strip(), next(lines).strip()] == ["one", "two"]
    if complaint:
        with pytest.raises(ValueError, match="readelf did not read") as error:
            next(lines)
        # The first line, without the folders of this computer.
        assert str(error.value) == (
            "readelf did not read a.elf without a complaint: readelf: Error: a.elf: bad"
        )
    else:
        assert list(lines) == []


# -- notices --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "licences", "copyrights"),
    [
        ("#pragma once\nint copyright_year;\n", [], []),
        (MIT, ["MIT"], ["Copyright (c) 2020 Example Ltd"]),
        ("// (C) 2020 Example Ltd\n", ["no terms"], ["(C) 2020 Example Ltd"]),
        (
            "// (C) 2020 Example Ltd\n// Permission is granted to look at this.\n",
            ["not recognised"],
            ["(C) 2020 Example Ltd"],
        ),
        ("/* Public domain; no rights reserved. */\n", ["not recognised"], []),
        (
            "/* This file is subject to the terms and conditions defined in\n"
            " * file 'LICENSE', like others. */\n",
            ["no terms"],
            [],
        ),
        # Of a file under two licences both stay, whatever the first one is.
        (
            "// GNU General Public License. See the GCC Runtime Library Exception.\n"
            "// Redistribution and use in source and binary forms\n",
            ["BSD", "GPL-3.0-or-later WITH GCC-exception-3.1"],
            [],
        ),
        (
            "/* GNU General Public License version 2. Alternatively, this software may be\n"
            " * distributed under the terms of BSD license. */\n",
            ["GPL-2.0-only OR BSD"],
            [],
        ),
        (
            "/* GNU General Public License version 2. Alternatively, this software may be\n"
            " * distributed under the terms of BSD license. */\n"
            "/* Redistribution and use in source and binary forms */\n",
            ["BSD", "GPL-2.0-only OR BSD"],
            [],
        ),
        (
            "/* Permission to use, copy, modify, and distribute this software\n * is freely granted. */\n",
            ["LicenseRef-Picolibc-Other-1"],
            [],
        ),
        (
            "/* Copyright (c) 1991\n *\tExample Ltd. */\n",
            ["no terms"],
            ["Copyright (c) 1991 Example Ltd."],
        ),
        (
            "// SPDX-License-Identifier: Apache-2.0 OR GPL-2.0-or-later\n",
            ["Apache-2.0 OR GPL-2.0-or-later"],
            [],
        ),
        (
            "// under the terms of the GNU General Public\n"
            "// License. See the GCC Runtime Library Exception.\n",
            ["GPL-3.0-or-later WITH GCC-exception-3.1"],
            [],
        ),
        ("/* the GNU General Public License */\n", ["GPL"], []),
        (
            "/* SPDX-License-Identifier: LicenseRef-Espressif-MIT */\n"
            "/* Permission is hereby granted, free of charge, to any person */\n",
            ["LicenseRef-Espressif-MIT", "MIT"],
            [],
        ),
        (
            "/* SPDX-License-Identifier: BSD-3-Clause\n"
            " * Redistribution and use in source and binary forms */\n",
            ["BSD-3-Clause"],
            [],
        ),
        (
            "/* Distributed under the Boost\n * Software License, Version 1.0. */\n"
            "/* Permission to use, copy, modify, distribute and\n * sell this software */\n",
            ["BSL-1.0", "HPND-sell-variant"],
            [],
        ),
    ],
)
def test_what_a_header_states_itself(
    reader: ModuleType, text: str, licences: list[str], copyrights: list[str]
) -> None:
    assert reader.own_notice(text) == (licences, copyrights)


SPDX = "SPDX-License-Identifier"


@pytest.mark.parametrize(
    ("line", "licences"),
    [
        (f"// {SPDX}: MIT", ["MIT"]),
        (f"/* {SPDX}: MIT */", ["MIT"]),
        (f"# {SPDX}:\tMIT \r", ["MIT"]),
        (f" * {SPDX}:GPL-2.0-only", ["GPL-2.0-only"]),
        (f" * {SPDX} :  (GPL-2.0-only)", ["GPL-2.0-only"]),
        (f" * {SPDX.lower()}: MIT  OR  Apache-2.0", ["MIT OR Apache-2.0"]),
        (f"// {SPDX}: ((MIT OR Apache-2.0))", ["MIT OR Apache-2.0"]),
        (f"// {SPDX}: (MIT) OR (Zlib)", ["(MIT) OR (Zlib)"]),
        (
            f"// {SPDX}: MIT AND (BSD-3-Clause OR GPL-2.0-only)",
            ["MIT AND (BSD-3-Clause OR GPL-2.0-only)"],
        ),
        (f"/* {SPDX}: MIT */ /* {SPDX}: GPL-2.0-only */", ["GPL-2.0-only", "MIT"]),
        (f"// {SPDX}: MIT\n// {SPDX}: MIT GPL-2.0-only", ["MIT", "not recognised"]),
        # Whatever is not understood is said, and not left out.
        (f"// {SPDX}:", ["not recognised"]),
        (f"// {SPDX}: MIT or Zlib", ["not recognised"]),
        (f"// {SPDX}: MIT, Zlib", ["not recognised"]),
        (f"// {SPDX}: MIT AND (Zlib", ["not recognised"]),
        (f"// {SPDX}: MIT AND", ["not recognised"]),
        (f"// {SPDX}: MIT WITH (Zlib)", ["not recognised"]),
        # Well formed, but no name that is known here.
        (f"// {SPDX}: GPLv2", ["not recognised"]),
        (f"// {SPDX}: gpl-2.0-only", ["not recognised"]),
        (f"// {SPDX}: MIT OR GPLv2", ["not recognised"]),
        (f"// {SPDX}: MIT AND Example-1.0", ["not recognised"]),
        (f"// {SPDX}: MIT WITH Example-exception", ["not recognised"]),
        (f"// {SPDX}: Apache-2.0 WITH LLVM-exception", ["Apache-2.0 WITH LLVM-exception"]),
        (f"// {SPDX}: MIT\n//   AND GPL-2.0-only", ["not recognised"]),
        (f"// {SPDX}: MIT\n// and GPL-2.0-only", ["not recognised"]),
        (f"// {SPDX}: MIT\n// , GPL-2.0-only", ["not recognised"]),
        (f"// {SPDX}: MIT\n// Android headers", ["MIT"]),
        ("// SPDX-Licence-Identifer: MIT", ["not recognised"]),
        ("// SPDX-FileContributor: 2020 Example Ltd", []),
    ],
)
@pytest.mark.parametrize("holder", ["", "// Copyright (c) 2020 Example Ltd\n"])
def test_a_licence_identifier_is_read_whole_or_reported(
    reader: ModuleType, line: str, licences: list[str], holder: str
) -> None:
    own = reader.own_notice(f"{holder}{line}\nint x;\n")
    assert own.licences == (licences or (["no terms"] if holder else []))
    assert len(own.copyrights) == bool(holder)


HOLDER = "SPDX-FileCopyrightText"
EXAMPLE = f"{HOLDER}: 2020 Example Ltd"


@pytest.mark.parametrize(
    ("text", "licences", "copyrights"),
    [
        (f" * {EXAMPLE}\n * {SPDX}: MIT", ["MIT"], [EXAMPLE]),
        (f" * {HOLDER}:2020 Example Ltd\n * {SPDX}: MIT", ["MIT"], [EXAMPLE]),
        (f"/* {HOLDER.lower()} :\t2020 Example  Ltd */", ["no terms"], [EXAMPLE]),
        (f"// {HOLDER}:2020 Example Ltd", ["no terms"], [EXAMPLE]),
        (f"// {SPDX}: MIT {EXAMPLE}", ["MIT"], [EXAMPLE]),
        (f"// {EXAMPLE} {SPDX}: MIT", ["MIT"], [EXAMPLE]),
        (f"/* {SPDX}: MIT */ /* {EXAMPLE} */", ["MIT"], [EXAMPLE]),
        (f"// Copyright 2020 Example Ltd {SPDX}: MIT", ["MIT"], ["Copyright 2020 Example Ltd"]),
        (
            f"/* {EXAMPLE} */ /* Copyright 2021 Other Ltd */",
            ["no terms"],
            [EXAMPLE, "Copyright 2021 Other Ltd"],
        ),
        (f"/* {HOLDER}: 2020\n * Example Ltd */", ["no terms"], [EXAMPLE]),
        (f"/*\n * {HOLDER}: 2020\n *\n * Example Ltd\n */", ["no terms"], [EXAMPLE]),
        (f"// {HOLDER}: 2020\n//\n// Example Ltd", ["no terms"], [EXAMPLE]),
        (f"// {HOLDER}: 2020\n\nint example;", ["not recognised"], []),
        # Without a holder, or in a form that is not known, the line is reported.
        (f"// {HOLDER}:\n// {SPDX}: MIT", ["MIT", "not recognised"], []),
        (f"// {HOLDER}: 2020\n// {SPDX}: MIT", ["MIT", "not recognised"], []),
        (f"// {HOLDER} 2020 Example Ltd\n// {SPDX}: MIT", ["MIT", "not recognised"], []),
        (f"// Copyright (c) 2020\n// {SPDX}: MIT", ["MIT", "not recognised"], []),
        (f"// Copyright (c) 2020 All rights reserved.\n// {SPDX}: MIT", ["MIT", "not recognised"], []),
        (
            f"// {SPDX}: MIT\n// Copyright 2020-present\n// All rights reserved.",
            ["MIT", "not recognised"],
            [],
        ),
        (f"// {SPDX}: MIT\n// Copyright 2020\n// Licensed under other terms.", ["MIT", "not recognised"], []),
        # Code is never a holder, whatever it begins with.
        (f"// {SPDX}: MIT\n// {HOLDER}: 2020\nint example;", ["MIT", "not recognised"], []),
        (f"// {SPDX}: MIT\n// Copyright (c) 2020\nint example;", ["MIT", "not recognised"], []),
        (f"/* {SPDX}: MIT */\n/* Copyright (c) 2020 */\n*example = 1;", ["MIT", "not recognised"], []),
        (f"/* {SPDX}: MIT */\n/* Copyright (c) 2020 */\n#define EXAMPLE 1", ["MIT", "not recognised"], []),
        (
            f"/* {SPDX}: MIT\n   Copyright (c) 2020\n   Example Ltd */",
            ["MIT"],
            ["Copyright (c) 2020 Example Ltd"],
        ),
        (f"// {HOLDER}: <text>2020 Example Ltd\n// Other Ltd</text>", ["not recognised"], []),
    ],
)
def test_a_holder_in_an_spdx_line_is_read_whole_or_reported(
    reader: ModuleType, text: str, licences: list[str], copyrights: list[str]
) -> None:
    assert reader.own_notice(f"{text}\n") == (licences, copyrights)


@pytest.mark.parametrize("file", ["a.c", "mit.h"])
@pytest.mark.parametrize(
    ("text", "licence"),
    [
        (f"// {HOLDER}:2020 Example Ltd\n// {SPDX}: MIT\n", "MIT"),
        (f"// {HOLDER}:2020 Example Ltd\n", "no terms"),
        (f"// {SPDX}: MIT {EXAMPLE}\n", "MIT"),
        (f"// {HOLDER}\n", "not recognised"),
    ],
)
def test_no_holder_of_a_header_or_source_is_passed_over(
    reader: ModuleType, build: Path, sources: Any, file: str, text: str, licence: str
) -> None:
    (sources.folders["esp-idf"] / file).write_text(text, encoding="utf-8")
    lists, _, compiled, _ = reader.read_build(build, sources, {})
    if file == "mit.h":
        assert f"esp-idf/mit.h\t{licence}\t2" in lists["headers.txt"].splitlines()
        named = f"\tcopyright\t{EXAMPLE}" in lists["header-code.txt"].splitlines()
        assert named == (licence != "not recognised")
        return
    entry = {"objects": ["liba.a"], "licence": "MIT", "copyright": "", "texts": []}
    said = f"not in the texts of its entries: {EXAMPLE}"
    if licence == "not recognised":
        said = "no entry for its licence: not recognised"
    assert reader.compare_sources({"image": [entry]}, compiled, sources) == [f"esp-idf/a.c: {said}"]


@pytest.mark.parametrize("file", ["a.c", "mit.h"])
@pytest.mark.parametrize("holder", ["", " Copyright (c) 2020 Example Ltd\n"])
@pytest.mark.parametrize(
    ("said", "found"),
    [
        (": (GPL-2.0-only)", "GPL-2.0-only"),
        (":GPL-2.0-only", "GPL-2.0-only"),
        (": MIT AND (BSD-3-Clause OR GPL-2.0-only)", "MIT AND (BSD-3-Clause OR GPL-2.0-only)"),
        (": MIT, GPL-2.0-only", "not recognised"),
    ],
)
def test_no_licence_identifier_of_a_header_or_source_is_passed_over(
    reader: ModuleType, build: Path, sources: Any, file: str, holder: str, said: str, found: str
) -> None:
    text = f"/*{holder} * {SPDX}{said}\n */\n"
    (sources.folders["esp-idf"] / file).write_text(text, encoding="utf-8")
    entry = {"objects": ["liba.a"], "licence": "MIT", "copyright": "", "texts": ["mit.txt"]}
    lists, _, compiled, _ = reader.read_build(build, sources, {})
    if file == "mit.h":
        assert f"esp-idf/mit.h\t{found}\t2" in lists["headers.txt"].splitlines()
        assert f"\tlicence\t{found}" in lists["header-code.txt"].splitlines()
        return
    problems = reader.compare_sources({"image": [entry]}, compiled, sources)
    assert f"esp-idf/a.c: no entry for its licence: {found}" in problems


def test_the_notices_of_headers_are_grouped_by_their_words(reader: ModuleType) -> None:
    terms = " * Redistribution and use\n * is fine.\n"
    files = {
        "esp-idf/a.h": f"/*\n * Copyright (c) 2020 One\n *\n{terms} */\nint free_software;\n",
        "esp-idf/b.h": f"/*\n * Copyright (c) 2021\n * Two and others\n{terms} */\n",
        "esp-idf/c.h": "// Public domain.\n#include <x.h>\n",
        "esp-idf/d.h": "// SPDX-License-Identifier: Apache-2.0\n// Copyright 2020 Three\n",
    }
    notes = {name: reader.notice_words(text) for name, text in files.items()}
    assert notes == {
        "esp-idf/a.h": ["Redistribution and use is fine."],
        "esp-idf/b.h": ["Redistribution and use is fine."],
        "esp-idf/c.h": ["Public domain."],
        "esp-idf/d.h": [],
    }
    own = {name: reader.own_notice(text) for name, text in files.items()}
    texts = {"one.txt": "Copyright 2020 One\n\nRedistribution and\nuse is fine.\n"}
    rows = [line for line in reader.notices_list(notes, own, texts).splitlines() if not line.startswith("#")]
    assert rows == [
        "2\tone.txt\tRedistribution and use is fine.",
        "1\t-\tPublic domain.",
        "\tesp-idf/c.h",
        "1\t-\tCopyright (c) 2021 Two and others",
        "\tesp-idf/b.h",
    ]


ONE = "/*\n * Copyright (c) 2020 One\n *\n * Do what you want,\n * but keep this.\n */\n"
TWO = "// Copyright (c) 2021 Two\n//\n// Do what you want, but keep this.\n"


@pytest.mark.parametrize(
    ("text", "problems"),
    [
        (ONE, []),
        ("Copyright (c) 2020 One\n\nDo what you want, but\nkeep this.\n", []),
        ("one.h\n\nCopyright (c) 2020 One\n\n" + "-" * 70 + "\n\ntwo.h\n\nCopyright (c) 2021 Two\n", []),
        (
            "Copyright (c) 2020 One (one.h)\nCopyright (c) 2021 Two (two.h)\n\n"
            "Do what you want, but keep this.",
            [],
        ),
        ("Our line.\n\nCopyright (c) 2020 One", []),
        ("Copyright (c) 2020 One\n\nDo what you like.", ["not in the compared files: Do what you like."]),
        ("two.h\n\nCopyright (c) 2020 One", ["not in the compared files: Copyright (c) 2020 One"]),
        (
            "Copyright (c) 2020 One (two.h)",
            ["not in the compared files: Copyright (c) 2020 One (two.h)"],
        ),
    ],
)
def test_a_text_has_the_wording_of_its_sources(
    reader: ModuleType, sources: Any, text: str, problems: list[str]
) -> None:
    record: dict[str, Any] = {"compared": {}}
    for name, content in (("one.h", ONE), ("two.h", TWO)):
        (sources.folders["esp-idf"] / name).write_bytes(content.replace("\n", "\r\n").encode())
        record["compared"][f"esp-idf/{name}"] = f"git blob {reader.git_blob(content.encode())}"
    if "Our line." in text:
        record["own"] = ["Our line."]
    found = reader.compare_text("t.txt", text.encode(), record, sources)
    assert found == [f"t.txt: {problem}" for problem in problems]


def test_a_changed_or_missing_source_and_a_stale_line_are_found(reader: ModuleType, sources: Any) -> None:
    (sources.folders["esp-idf"] / "one.h").write_text(ONE, encoding="utf-8")
    good = f"sha256 {hashlib.sha256(ONE.encode()).hexdigest()}"
    text = b"Copyright (c) 2020 One"
    for record, problem in (
        ({"compared": {"esp-idf/one.h": good}}, None),
        ({"compared": {"esp-idf/one.h": good[:-1] + "?"}}, "esp-idf/one.h is not the compared file"),
        ({"compared": {"esp-idf/three.h": good}}, "esp-idf/three.h is missing"),
        (
            {"compared": {"esp-idf/one.h": good}, "own": ["Gone."]},
            "a line of our own that the text does not have: Gone.",
        ),
    ):
        assert reader.compare_text("t.txt", text, record, sources) == (
            [f"t.txt: {problem}"] if problem else []
        )


def test_git_names_a_file_like_this(reader: ModuleType) -> None:
    assert reader.git_blob(b"") == "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"


def test_the_kept_lists_and_records_name_no_local_path() -> None:
    for name in ("headers.txt", "header-code.txt", "header-notices.txt", "inventory.json"):
        text = (FIRMWARE / "notices" / name).read_text(encoding="utf-8")
        assert "\r" not in text
        for sign in ("C:/", "C:\\", "/Users/", "/home/", "/builds/", "/.espressif"):
            assert sign not in text, (name, sign)
