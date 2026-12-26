"""Read from a finished build of the body firmware which header files have code in the image.

    python read_build.py --build build/xiaozhi --check    # against the lists in notices/
    python read_build.py --build build/xiaozhi --write    # write the lists anew

It works offline, changes nothing in the build and needs the sources the build was made from: the
folder of the firmware, the pinned ESP-IDF and the pinned compiler package, where the build's own
project_description.json says they are. It runs git and, out of the
compiler package, ``readelf``.

1. Ninja's records say which headers the compiler read for each object: ``notices/headers.txt``.
2. The line tables of the program and the bootloader say which file each instruction came from, and
   the linker's records in which object it lies: ``notices/header-code.txt``, with the licence and
   the copyright lines that each header states itself.
3. The licence words of all these headers are compared with ``notices/texts/``:
   ``notices/header-notices.txt``.
4. The notices of the source files compiled here must be in the entries of their objects.
5. The line tables also name the sources of the compiler's runtime objects. They must be those in
   ``notices/inventory.json``.
6. The licence texts must have the wording of the local files that the inventory compares them with.

Input that is missing, ends early or is not understood is an error. Names in the lists are relative
to the three sources, so that no path of a computer gets into them. What line tables cannot show is
in notices/README.md.
"""

from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import re
import struct
import subprocess
import tempfile
from collections import defaultdict
from collections.abc import Iterable, Iterator
from itertools import pairwise
from pathlib import Path
from typing import Any, NamedTuple

import build_firmware
import notices

STAGES = (("xiaozhi", ""), ("bootloader", "bootloader/"))
SOURCE = re.compile(r"\.(c|cc|cpp|cxx|S|s)$")
GENERATED = "xiaozhi-esp32/build/"
READELF = ("bin/xtensa-esp-elf-readelf", "bin/xtensa-esp-elf-readelf.exe")

# Words of a header that name its licence, besides an SPDX identifier. "BSD" is one without a number
# of clauses, NO_TERMS a copyright line or a pointer without terms, and UNKNOWN terms that are none of these.
DUAL = "GPL-2.0-only OR BSD"
NO_TERMS = notices.NO_TERMS
UNKNOWN = notices.UNKNOWN
LICENCE_WORDS = {
    "GCC Runtime Library Exception": notices.RUNTIME_LICENCE,
    "Permission to use, copy, modify, distribute and sell this software": "HPND-sell-variant",
    "Distributed under the Boost Software License, Version 1.0": "BSL-1.0",
    "Licensed under the Apache License, Version 2.0": "Apache-2.0",
    "Permission is hereby granted, free of charge, to any person": "MIT",
    "This software is provided 'as-is', without any express": "Zlib",
    notices.WORDING["LicenseRef-Espressif-MIT"]: "LicenseRef-Espressif-MIT",
    notices.WORDING["LicenseRef-Espressif-Modified-MIT"]: "LicenseRef-Espressif-Modified-MIT",
    # Terms that picolibc's own list of licences names like this.
    "Permission to use, copy, modify, and distribute this software is freely granted": "LicenseRef-Picolibc-Other-1",
    "Redistribution, modification, and use in source and binary forms is permitted": "LicenseRef-Picolibc-Other-6",
    "distribute this software for any purpose without fee is hereby granted, provided that this entire notice": (
        "LicenseRef-Picolibc-Other-7"
    ),
    "The authors hereby grant permission to use, copy, modify, distribute, and license": "LicenseRef-lwIP-PPP",
    "Redistribution and use in source and binary forms": "BSD",
    "under the terms of the BSD license": "BSD",
    "Alternatively, this software may be distributed under the terms of BSD license": DUAL,
    "GNU General Public License": "GPL",
    "GNU Lesser General Public License": "LGPL",
    "Mozilla Public License": "MPL",
}
BSD_ALONE = notices.BSD + "|under the terms of the BSD license"
COPYRIGHT = re.compile(
    r"SPDX-FileCopyrightText\s*:|(?:portions )?copyright (?:\(c\)|©|\d{4}|the (?-i:[A-Z]))"
    r"|\(?c\) (?-i:[A-Z])|\(c\) \d{4}",
    re.IGNORECASE,
)
# Words that make a paragraph of a comment part of a notice.
NOTICE = re.compile(
    r"\bredistribut|\bpermission (?:is|to use)\b|\bhereby grant|\blicen[sc]ed? (?:under|as|terms|agreement|v\d|version)"
    r"|\bpublic licen[sc]e|\bfree software|\bpublic domain|\bwarrant(?:y|ies)\b|\bcopyright notice|\bfile 'LICEN"
    r"|(?<!\bin )\bterms of|\bis distributed|\bderived from material|\bunder the .{0,20}licen[sc]e",
    re.IGNORECASE,
)
# A header with these words has no terms of its own either: they are in its package's file.
POINTER = "This file is subject to the terms and conditions defined in file 'LICENSE'"
# The SPDX tags that are understood, with what they say and what is behind the end of the comment.
SPDX = re.compile(r"SPDX-(License-Identifier|FileCopyrightText|FileContributor)\s*:(.*?)(?:\*/(.*))?$", re.IGNORECASE)
# The beginning of a line that goes on with the licence expression of the line above.
GOES_ON = re.compile(r"(?:and|or|with)\b|[),]", re.IGNORECASE)
# Words in a copyright line that name nobody.
NO_NAME = r"SPDX-FileCopyrightText|copyright|\(c\)|all rights reserved|present"
# Texts and comments, to tell whether a line is inside a comment.
TOKEN = re.compile(r'"(?:\\.|[^"\\\n])*"|/\*.*?(?:\*/|\Z)|//[^\n]*', re.DOTALL)
DIRECTIVE = re.compile(r"#\s*(?:define|undef|include|if|ifdef|ifndef|elif|else|endif|error|warning|pragma|line)\b")
COMMENT = re.compile(r"/\*.*?\*/|(?:^[ \t]*//[^\n]*(?:\n|\Z))+", re.DOTALL | re.MULTILINE)
# The steps of a line table that readelf writes, without those that move neither address nor file.
STEP = re.compile(
    r"(?P<row>Copy)(?: \(view \d+\))?"
    r"|Advance PC by (?:constant |fixed size amount )?\d+ to (?P<pc>\w+)"
    r"|Special opcode \d+: advance Address by \d+ to (?P<special>\w+)(?:\[\d\])? and Line by .*"
    r"|Set File Name to entry (?P<file>\d+) in the File Name Table"
    r"|Extended opcode 2: set Address to (?P<address>\w+)"
    r"|(?P<end>Extended opcode 1: End of Sequence)"
)
IDLE = (
    "Advance Line",
    "Set column",
    "Set is_stmt",
    "Extended opcode 4: set Discriminator",
    "Set prologue_end",
    "Set epilogue_begin",
    "Set basic block",
    "Set ISA",
)
Spans = dict[str, dict[str, list[tuple[int, int]]]]


class Header(NamedTuple):
    licences: list[str]
    copyrights: list[str]


def fail(message: str) -> ValueError:
    return ValueError(message)


# -- the sources of the build ------------------------------------------------------------


class Sources:
    """The three folders that a build was made from, and the names for the files in them."""

    def __init__(self, folders: dict[str, Path], recorded: dict[str, str] | None = None) -> None:
        self.folders = folders
        paths = recorded or {name: folder.as_posix() for name, folder in folders.items()}
        self.prefixes = sorted(((path.rstrip("/") + "/", name) for name, path in paths.items()), reverse=True)

    def name(self, path: str) -> str:
        """The public name of a file, such as esp-idf/components/log/include/esp_log.h."""
        path = tidy(path)
        for prefix, name in self.prefixes:
            if path.lower().startswith(prefix.lower()):
                return f"{name}/{path[len(prefix) :]}"
        raise fail(f"A file outside the firmware, ESP-IDF and the compiler package was read: {path.split('/')[-1]}")

    def path(self, name: str) -> Path:
        source, _, rest = name.partition("/")
        if source not in self.folders or ".." in rest.split("/"):
            raise fail(f"Not a file of the build's sources: {name}")
        return self.folders[source] / rest

    def text(self, name: str) -> str:
        if not self.path(name).is_file():
            raise fail(f"Missing: {name}")
        return self.path(name).read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")


def tidy(path: str) -> str:
    """A path with slashes and without ``.`` and ``..``."""
    parts: list[str] = []
    for part in path.replace("\\", "/").split("/"):
        if part == ".." and parts and parts[-1] not in ("", ".."):
            parts.pop()
        elif part != "." and (part or not parts):
            parts.append(part)
    return "/".join(parts)


def sources_of(build: Path) -> Sources:
    """The sources of a build, which must be the pinned ones."""
    record = needed(build / "build/project_description.json")
    described = json.loads(record.read_text(encoding="utf-8"))
    idf, project = Path(described["idf_path"]), described["project_path"]
    compiler = Path(described["c_compiler"]).parent.parent
    env = build_firmware.own_environment()
    if build_firmware.output(["git", "rev-parse", "HEAD"], build, env) != build_firmware.COMMIT:
        raise fail("The firmware sources are not at the pinned commit")
    if build_firmware.output(["git", "rev-parse", "HEAD"], idf, env) != build_firmware.IDF_COMMIT:
        raise fail("ESP-IDF is not at the pinned commit")
    if build_firmware.output(["git", "status", "--porcelain", "--untracked-files=no"], idf, env):
        raise fail("ESP-IDF has changed files")
    package = json.loads(needed(compiler / "package.json").read_text(encoding="utf-8"))
    if f"esp-{package['version']}" != build_firmware.COMPILER:
        raise fail(f"The compiler package is not {build_firmware.COMPILER}")
    return Sources(
        {"esp-idf": idf, "xiaozhi-esp32": build, "compiler": compiler},
        {"esp-idf": idf.as_posix(), "xiaozhi-esp32": tidy(project), "compiler": compiler.as_posix()},
    )


def needed(path: Path) -> Path:
    if not path.is_file():
        raise fail(f"The build is not complete: {path.name} is missing")
    return path


# -- the headers the compiler read -------------------------------------------------------


def read_deps(data: bytes) -> dict[str, list[str]]:
    """Ninja's record of the files read for each output (version 4 of its format)."""
    magic = b"# ninjadeps\n"
    if not data.startswith(magic) or data[len(magic) : len(magic) + 4] != struct.pack("<I", 4):
        raise fail("Ninja's record of dependencies has another format")
    at = len(magic) + 4
    paths: list[str] = []
    deps: dict[str, list[str]] = {}
    while at < len(data):
        head = data[at : at + 4]
        size = int.from_bytes(head, "little") & 0x7FFFFFFF
        record = data[at + 4 : at + 4 + size]
        if len(head) != 4 or len(record) != size or size < 4 or size % 4:
            raise fail("Ninja's record of dependencies ends early")
        at += 4 + size
        numbers = struct.unpack(f"<{size // 4}I", record)
        if head[3] & 0x80:
            if any(number >= len(paths) for number in (numbers[0], *numbers[3:])):
                raise fail("Ninja's record of dependencies names an unknown file")
            deps[paths[numbers[0]]] = [paths[number] for number in numbers[3:]]
        elif numbers[-1] != ~len(paths) & 0xFFFFFFFF:
            raise fail("Ninja's record of dependencies is damaged")
        else:
            paths.append(record[:-4].rstrip(b"\0").decode("utf-8").replace("\\", "/"))
    return deps


def members(ninja: str) -> dict[str, list[str]]:
    """The object files that the build puts into a library, by the name the linker gives them."""
    found = defaultdict(list)
    for match in re.finditer(r"^build (\S+\.a): \S+ (.*)$", ninja, re.MULTILINE):
        library = match[1].split("/")[-1]
        for path in match[2].split(" | ")[0].split(" || ")[0].split():
            found[f"{library}({path.split('/')[-1]})"].append(path)
    return found


def headers_read(
    linked: Iterable[str], ninja: str, deps: dict[str, list[str]], sources: Sources
) -> dict[str, set[str]]:
    """The headers read for each object that this build compiled. Others came as libraries."""
    built = members(ninja)
    found = {}
    for item in linked:
        paths = built.get(item, [])
        # A file written in assembler may have no record. read_build names each of them.
        missing = [path for path in paths if path not in deps]
        if any(not path.endswith((".S.obj", ".s.obj")) for path in missing):
            raise fail(f"Ninja has no record of the files read for {item}")
        if paths:
            read = {sources.name(file) for path in paths for file in deps.get(path, [])}
            found[item] = {name for name in read if not SOURCE.search(name)}
    return found


# -- the files that instructions came from -----------------------------------------------


def prefix_map(text: str) -> list[tuple[str, str]]:
    """The names that the build writes in place of folders, the longest first."""
    pairs = re.findall(r"^set substitute-path (\S+) (.+)$", text, re.MULTILINE)
    if not pairs:
        raise fail("The build is not complete: its map of folder names is empty")
    return sorted(pairs, key=lambda pair: -len(pair[0]))


def read_lines(dump: Iterable[str], parts: list[tuple[int, int, str]], end: int) -> tuple[Spans, int]:
    """Address ranges by object and file, from readelf's raw dump of a line table of ``end`` bytes.

    Only ranges inside the parts that the linker loaded count. Returned with the number of units.
    """
    starts = [part[0] for part in parts]
    spans: Spans = defaultdict(lambda: defaultdict(list))
    folders: dict[int, str] = {}
    files: dict[int, str] = {}
    rows: list[tuple[int, int]] = []
    table = ""
    units = offset = address = 0
    file = 1
    ended = True

    def close() -> None:
        for (first, number), (last, _) in pairwise(rows):
            if last <= first:
                continue
            at = bisect.bisect_right(starts, first) - 1
            if at < 0 or first >= parts[at][0] + parts[at][1]:
                continue  # a function that the linker left out keeps its lines, at an address without code
            if number not in files:
                raise fail("A line table names a file that it does not list")
            spans[parts[at][2]][files[number]].append((first, last))

    for raw in dump:
        if raw.startswith("  [0x"):
            step = raw[raw.index("]") + 1 :].strip()
            if step.startswith(IDLE):
                continue
            match = STEP.fullmatch(step)
            if not match:
                raise fail(f"A step of a line table is not understood: {step[:60]}")
            kind, value = match.lastgroup, match[match.lastgroup or 0]
            if kind == "file":
                file = int(value)
            elif kind in ("pc", "address", "special"):
                address = int(value, 0)
            if kind in ("row", "special", "end"):
                rows.append((address, file))
            ended = kind == "end"
            if ended:
                close()
                rows, address, file = [], 0, 1
            continue
        line = raw.rstrip("\r\n")
        if not line:
            continue
        if match := re.match(r"  Offset: +(\w+)$", line):
            if int(match[1], 0) != offset or not ended:
                raise fail("A line table has a gap")
            units += 1
            folders, files, table = {}, {}, ""
        elif match := re.match(r"  Length: +(\d+)$", line):
            offset += int(match[1]) + 4
        elif line.startswith(" The Directory Table"):
            table = "folders"
        elif line.startswith(" The File Name Table"):
            table = "files"
        elif line.startswith(" Line Number Statements"):
            table = ""
        elif table and re.match(r"  \d+\t", line):
            fields = [re.sub(r"^\(offset: \w+\): ", "", field) for field in line.strip().split("\t")]
            fields = [
                field for field in fields if not re.fullmatch(r"\((?:line_strp|strp|udata|string|data\d+)\)", field)
            ]
            if table == "folders":
                folders[int(fields[0])] = fields[-1]
            else:
                name, folder = fields[-1].replace("\\", "/"), folders.get(int(fields[1]), "?")
                absolute = name.startswith("/") or re.match(r"[A-Za-z]:/", name)
                files[int(fields[0])] = tidy(name if absolute else f"{folder}/{name}")
    if not units or not ended or offset != end:
        raise fail("The line tables end early")
    return spans, units


def merged(spans: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """The ranges without overlaps: the linker lets lines of dropped copies point at the copy it kept."""
    result: list[tuple[int, int]] = []
    for first, last in sorted(spans):
        if result and first <= result[-1][1]:
            result[-1] = (result[-1][0], max(last, result[-1][1]))
        else:
            result.append((first, last))
    return result


def inside(span: tuple[int, int], ranges: list[tuple[int, int]]) -> bool:
    return any(first <= span[0] and span[1] <= last for first, last in ranges)


def header_code(
    spans: Spans, read: dict[str, set[str]], folders: list[tuple[str, str]], sources: Sources
) -> dict[tuple[str, str], int]:
    """Bytes of instructions by header and object, for the objects that this build compiled."""
    code = {}
    for item, files in spans.items():
        if item not in read:
            continue
        known = defaultdict(list)
        foreign = []
        for path, ranges in files.items():
            for short, folder in folders:
                if path.startswith(short):
                    known[sources.name(folder + path[len(short) :])] += ranges
                    break
            else:
                foreign += ranges
        # A function of a compiled library that is the same as one compiled here is described twice.
        covered = merged(span for ranges in known.values() for span in ranges)
        if not all(inside(span, covered) for span in merged(foreign)):
            raise fail(f"{item} has instructions from a file that the build does not know")
        for name, ranges in known.items():
            if SOURCE.search(name) or name.startswith(GENERATED):
                continue
            if name not in read[item]:
                raise fail(f"{item} has instructions from a header that was not read for it: {name}")
            code[name, item] = sum(last - first for first, last in merged(ranges))
    return code


def runtime_files(spans: Spans) -> dict[str, list[str]]:
    """The files of GCC that the instructions of each runtime object came from."""
    found: dict[str, list[str]] = {item: [] for item in notices.RUNTIME_OBJECTS}
    for item, files in spans.items():
        if item in found:
            names = [re.search(r"/((?:libstdc\+\+-v3|libgcc)/.+)$", path) for path in files]
            if not all(names):
                raise fail(f"{item} has instructions from a file that is not part of GCC")
            found[item] = sorted({name[1] for name in names if name})
    return found


# -- what a header says about itself -----------------------------------------------------


def plain(text: str) -> str:
    """A text without the signs of comments and lists, and with single spaces."""
    lines = [re.sub(r"^\s*(?:/\*+|//+|\*+/?|#+)?", "", line) for line in text.split("\n")]
    return " ".join(re.sub(r"\*+/|/\*+|(?<!\S)[*-](?!\S)", " ", " ".join(lines)).split())


def has_name(line: str) -> bool:
    """Whether a copyright line names a holder, or only years."""
    return bool(re.search(r"[A-Za-z]{3}", re.sub(NO_NAME, "", line, flags=re.IGNORECASE)))


def comment_after(lines: list[str], number: int) -> str:
    """The next words in the comment that a line is in, and nothing if only code follows."""
    for at in range(number + 1, len(lines)):
        following = lines[at].strip()
        *_, last = [""] + [found[0] for found in TOKEN.finditer("\n".join(lines[:at]))]
        inside = last.startswith("/*") and not (last.endswith("*/") and len(last) > 3)
        # Assembler has comments behind a #, but so are the directives of the preprocessor.
        hashed = lines[number].lstrip().startswith("#") and following.startswith("#") and not DIRECTIVE.match(following)
        if not inside and not following.startswith(("//", "/*")) and not hashed:
            return ""
        if words := plain(following.removeprefix("/*").split("*/")[0]):
            return words
    return ""


def spdx_tags(line: str) -> tuple[list[tuple[str, str]], list[str]]:
    """The SPDX tags in a line with what they say, and the pieces of the line outside of them.

    A tag goes up to the next one or the end of the comment. One that is not known has no name.
    """
    before, *tags = re.split(r"(?=SPDX)", line, flags=re.IGNORECASE)
    found, others = [], [before]
    for tag in tags:
        known = SPDX.match(tag.rstrip())
        found.append((known[1].lower(), known[2].strip(" \t*")) if known else ("", ""))
        others.append((known[3] or "") if known else "")
    return found, others


def own_notice(text: str) -> Header:
    """The licences and copyright lines that a file states, and UNKNOWN for an SPDX line not understood."""
    words = plain(text)
    lines = text.split("\n")
    licences = set()
    copyrights = []

    def add_holder(line: str, number: int, tag: str = "") -> None:
        """Keep a copyright line, with the next one if it names nobody. Without any name it is reported."""
        if not has_name(line):
            following = comment_after(lines, number)
            if not re.search("SPDX", following, re.IGNORECASE) and not NOTICE.search(following):
                line = f"{line} {following}".strip()
        if has_name(line) and "<text>" not in line:
            copyrights.append(tag + line)
        else:
            licences.add(UNKNOWN)

    for number, raw in enumerate(lines):
        if not re.search(r"SPDX|copyright|\bc\) ", raw, re.IGNORECASE):
            continue
        tags, others = spdx_tags(raw)
        for name, said in tags:
            if name == "license-identifier":
                expression = " ".join(said.split())
                goes_on = number + 1 < len(lines) and GOES_ON.match(plain(lines[number + 1]))
                # Brackets around the whole expression say nothing.
                while expression.startswith("(") and notices.stated_offers(expression[1:-1]):
                    expression = expression[1:-1].strip()
                names = frozenset().union(*notices.stated_offers(expression))
                licences.add(expression if names and names <= notices.KNOWN and not goes_on else UNKNOWN)
            elif name == "filecopyrighttext":
                add_holder(plain(said), number, "SPDX-FileCopyrightText: ")
            elif not name:
                licences.add(UNKNOWN)
        for line in map(plain, others):
            if COPYRIGHT.match(line):
                add_holder(line, number)
    stated = {licence for phrase, licence in LICENCE_WORDS.items() if phrase in words}
    if stated & {notices.RUNTIME_LICENCE, DUAL}:
        stated.discard("GPL")  # it is part of these
    if DUAL in stated and not re.search(BSD_ALONE, words):
        stated.discard("BSD")
    # "BSD" is already said by BSD-3-Clause, but MIT is not said by LicenseRef-Espressif-MIT.
    named = " ".join(licences)
    licences |= {licence for licence in stated if not re.search(rf"(?<![\w.+-]){re.escape(licence)}(?!\w)", named)}
    if not licences and (terms := notice_words(text)):
        licences = {NO_TERMS if all(POINTER in paragraph for paragraph in terms) else UNKNOWN}
    elif not licences and copyrights:
        licences = {NO_TERMS}
    return Header(sorted(licences), list(dict.fromkeys(copyrights)))


def notice_words(text: str) -> list[str]:
    """The paragraphs of a file's comments that state terms, without the copyright lines."""
    found = []
    for comment in COMMENT.findall(text):
        for paragraph in re.split(r"\n[ \t]*(?:\*+|/{2,}|#+)?[ \t]*(?=\n)", comment):
            kept = []
            nameless = False  # the holder is on the next line
            for line in filter(None, map(plain, paragraph.split("\n"))):
                if COPYRIGHT.match(line) or nameless:
                    nameless = not nameless and not has_name(line)
                elif before := re.split("SPDX", line, flags=re.IGNORECASE)[0].strip():
                    kept.append(before)
            words = " ".join(kept)
            if NOTICE.search(words) and words not in found:
                found.append(words)
    return found


# -- the lists ---------------------------------------------------------------------------


def headers_list(read: dict[str, set[str]], own: dict[str, Header]) -> str:
    users = defaultdict(set)
    for item, names in read.items():
        for name in names:
            users[name].add(item)
    lines = [
        "# Every header the compiler read for an object in the checked image. Written by read_build.py.",
        "# Header, licences it states itself (- for none), number of objects it was read for.",
        "# That it was read does not mean that anything of it is in the image.",
    ]
    for name in sorted(users):
        licences = "generated" if name.startswith(GENERATED) else "; ".join(own[name].licences) or "-"
        lines.append(f"{name}\t{licences}\t{len(users[name])}")
    return "\n".join(lines) + "\n"


def notices_list(notes: dict[str, list[str]], own: dict[str, Header], texts: dict[str, str]) -> str:
    """Every different paragraph of the headers' notices, and the texts that have the same words."""
    users = defaultdict(set)
    for name, paragraphs in notes.items():
        for paragraph in paragraphs:
            users[paragraph].add(name)
    known = {name: plain(text) for name, text in texts.items()}
    lines = [
        "# The different notices in the headers of headers.txt, by paragraph. Written by read_build.py.",
        "# Number of headers, the texts with the same words (- for none), and how it begins. A paragraph",
        "# that no text has is here in full, with its headers below. The same for copyright lines that no",
        "# text has, except under Apache-2.0, which needs no list of them.",
    ]
    for paragraph in sorted(users, key=lambda words: (-len(users[words]), words)):
        having = sorted(name for name, text in known.items() if paragraph in text)
        begin = paragraph if not having or len(paragraph) <= 90 else f"{paragraph[:90].rstrip()} ..."
        lines.append(f"{len(users[paragraph])}\t{', '.join(having) or '-'}\t{begin}")
        lines += [] if having else [f"\t{name}" for name in sorted(users[paragraph])]
    holders = notices.worded(texts).values()
    missing = defaultdict(set)
    for name, header in own.items():
        if not notices.offers_apache(header.licences):
            for line in header.copyrights:
                if not any(notices.words(line) in text for text in holders):
                    missing[line].add(name)
    for line in sorted(missing):
        lines += [f"{len(missing[line])}\t-\t{line}", *(f"\t{name}" for name in sorted(missing[line]))]
    return "\n".join(lines) + "\n"


def code_list(code: dict[tuple[str, str], int], own: dict[str, Header]) -> str:
    by_header = defaultdict(dict)
    for (name, item), size in code.items():
        by_header[name][item] = size
    lines = [
        "# The headers whose instructions are in the checked image, the program and the bootloader together.",
        "# Written by read_build.py. Below each: the licences and copyright lines it states itself, then",
        "# every object with such instructions and their bytes, those of both programs added up. Constants,",
        "# macros and data layouts do not show here.",
    ]
    for name in sorted(by_header):
        lines.append(name)
        lines += [f"\tlicence\t{licence}" for licence in own[name].licences]
        lines += [f"\tcopyright\t{line}" for line in own[name].copyrights]
        lines += [f"\tcode\t{item}\t{size}" for item, size in sorted(by_header[name].items())]
    return "\n".join(lines) + "\n"


# -- the wording of the licence texts ----------------------------------------------------


def git_blob(content: bytes) -> str:
    """The name that git gives a file with this content."""
    return hashlib.sha1(b"blob %d\0" % len(content) + content, usedforsecurity=False).hexdigest()


def compare_text(name: str, content: bytes, record: dict[str, Any], sources: Sources) -> list[str]:
    """Differences between one text and the local files it is compared with.

    The text is the whole file, or each of its paragraphs is in the files: in all those that the
    first line of its section names, or that stand in brackets behind a line, and else in any.
    Paragraphs of our own are named under ``own``.
    """
    problems = []
    words = {}
    content = content.replace(b"\r\n", b"\n")
    whole = False
    for file, checksum in record["compared"].items():
        path = sources.path(file)
        if not path.is_file():
            problems.append(f"{name}: {file} is missing")
            continue
        found = path.read_bytes().replace(b"\r\n", b"\n")
        kind, _, value = checksum.rpartition(" ")
        if value != (git_blob(found) if kind == "git blob" else hashlib.sha256(found).hexdigest()):
            problems.append(f"{name}: {file} is not the compared file")
        whole |= found == content
        words[file] = plain(found.decode("utf-8", errors="replace"))
    if problems or whole:
        return problems

    def named(caption: str) -> list[str]:
        """The compared files that a list such as ``dhcp.c, dns.c`` means, or none if it is no list."""
        hits = [[file for file in words if f"/{file}".endswith(f"/{part}")] for part in caption.split(", ")]
        return [file for hit in hits for file in hit] if all(hits) else []

    own = {plain(line) for line in record.get("own", [])}
    unused = set(own)
    for section in re.split(r"\n-{70}\n", content.decode("utf-8")):
        paragraphs = [part for part in re.split(r"\n\s*\n", section.strip()) if plain(part)]
        caption = named(" ".join(paragraphs[0].split())) if paragraphs else []
        for paragraph in paragraphs[1:] if caption else paragraphs:
            wanted = plain(paragraph)
            if wanted in own:
                unused.discard(wanted)
                continue
            if (
                all(wanted in words[file] for file in caption)
                if caption
                else any(wanted in text for text in words.values())
            ):
                continue
            for line in paragraph.split("\n"):
                match = re.fullmatch(r"(.+) \((.+?)\)", line.strip())
                files = named(match[2]) if match else []
                if not match or not files or not all(plain(match[1]) in words[file] for file in files):
                    problems.append(f"{name}: not in the compared files: {' '.join(line.split())[:80]}")
    return problems + [f"{name}: a line of our own that the text does not have: {line[:80]}" for line in sorted(unused)]


def compare_texts(inventory: dict[str, Any], sources: Sources) -> list[str]:
    problems = []
    for name, record in sorted(inventory["texts"].items()):
        if "compared" in record:
            problems += compare_text(name, notices.text_path(name).read_bytes(), record, sources)
    return problems


# -- the command -------------------------------------------------------------------------


def dump_lines(elf: Path, compiler: Path) -> Iterator[str]:
    readelf = next((compiler / name for name in READELF if (compiler / name).is_file()), None)
    if readelf is None:
        raise fail("The compiler package has no readelf")
    command = [str(readelf), "--wide", "--debug-dump=rawline", str(elf)]
    # Complaints go to a file: a second pipe that nobody reads yet could fill up and stop both programs.
    with (
        tempfile.TemporaryFile() as complaints,
        subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=complaints, encoding="utf-8", errors="replace"
        ) as process,
    ):
        assert process.stdout is not None
        yield from process.stdout
        process.wait()
        complaints.seek(0)
        said = complaints.readline(1000).decode("utf-8", "replace").strip()
        complained = bool(complaints.tell())
    if process.returncode or complained:
        # Without the folders of this computer.
        said = re.sub(r"[^\s'\"]*[\\/]", "", said.replace(str(elf), elf.name).replace(elf.as_posix(), elf.name))
        raise fail(f"readelf did not read {elf.name} without a complaint: {said or 'it says nothing'}")


def line_table_size(elf: bytes) -> int:
    """Bytes of the line tables in a 32-bit little-endian program."""
    if elf[:6] != b"\x7fELF\x01\x01":
        raise fail("Not a program for the ESP32-S3")
    table, size, count, names = struct.unpack_from("<32xI10xHHH", elf)
    heads = [struct.unpack_from("<10I", elf, table + size * number) for number in range(count)]
    for head in heads:
        start = heads[names][4] + head[0]
        if elf[start : elf.index(b"\0", start)] == b".debug_line":
            return int(head[5])
    raise fail("The program has no line tables")


class Reading(NamedTuple):
    """What was read from a build."""

    lists: dict[str, str]
    runtime: dict[str, list[str]]
    compiled: dict[str, set[str]]
    facts: list[str]


def read_build(build: Path, sources: Sources, texts: dict[str, str]) -> Reading:
    """The lists, the files of the runtime objects, the sources of the others and a few numbers."""
    compiled: dict[str, set[str]] = defaultdict(set)
    read: dict[str, set[str]] = defaultdict(set)
    code: dict[tuple[str, str], int] = defaultdict(int)
    runtime: dict[str, list[str]] = {}
    facts = []
    everything: set[str] = set()
    unrecorded: set[str] = set()
    for name, folder in STAGES:
        base = build / "build" / folder
        parts = notices.contributions(needed(base / f"{name}.map").read_text(encoding="utf-8", errors="replace"))
        linked = {item for _, _, item in parts}
        everything |= linked
        deps = read_deps(needed(base / ".ninja_deps").read_bytes())
        ninja = needed(base / "build.ninja").read_text(encoding="utf-8")
        here = headers_read(linked, ninja, deps, sources)
        for item, paths in members(ninja).items():
            if item in linked:
                files = (sources.name(file) for path in paths for file in deps.get(path, []))
                compiled[item] |= {file for file in files if SOURCE.search(file) and not file.startswith(GENERATED)}
                if any(path not in deps for path in paths):
                    unrecorded.add(item)
        for item, names in here.items():
            read[item] |= names
        elf = needed(base / f"{name}.elf")
        size = line_table_size(elf.read_bytes())
        spans, units = read_lines(dump_lines(elf, sources.folders["compiler"]), parts, size)
        folders = prefix_map(needed(base / "gdbinit/prefix_map").read_text(encoding="utf-8"))
        # An object of the same name is in both programs: its bytes add up.
        for key, count in header_code(spans, here, folders, sources).items():
            code[key] += count
        if not folder:
            runtime = runtime_files(spans)
        facts.append(f"{name}: {len(linked)} objects, {len(here)} compiled in this build, {units} line tables")
    if everything != notices.checked_objects():
        raise fail("The build does not have the object files of the checked image")
    names = {name for found in read.values() for name in found}
    contents = {name: sources.text(name) for name in names if not name.startswith(GENERATED)}
    own = {name: own_notice(text) for name, text in contents.items()}
    notes = {name: notice_words(text) for name, text in contents.items()}
    with_code, users = {name for name, _ in code}, {item for _, item in code}
    facts += [
        f"{len(names)} headers read for {len(read)} objects; {len(everything) - len(read)} objects came compiled",
        f"{len(with_code)} headers with {sum(code.values())} bytes of instructions in {len(users)} objects",
    ]
    made = {item for item, files in compiled.items() if not files} - unrecorded
    for items, what in (
        (unrecorded, "assembler objects without a record of Ninja, so no source or header was read"),
        (made, "objects have no source but files that the build wrote itself"),
    ):
        facts += [f"{len(items)} {what}: {', '.join(sorted(items))}"] if items else []
    lists = {
        "headers.txt": headers_list(read, own),
        "header-code.txt": code_list(code, own),
        "header-notices.txt": notices_list(notes, own, texts),
    }
    return Reading(lists, runtime, compiled, facts)


def compare_sources(inventory: dict[str, Any], compiled: dict[str, set[str]], sources: Sources) -> list[str]:
    """Source files compiled here whose own notice is not in the entries of their object."""
    problems = []
    texts = notices.worded(notices.text_contents(inventory))
    for item, files in sorted(compiled.items()):
        claims = notices.claim_for(item)
        entries = [entry for entry in inventory["image"] if claims & set(entry.get("objects", []))]
        for file in sorted(files):
            own = own_notice(sources.text(file))
            stated = [licence for licence in own.licences if licence != NO_TERMS]
            problems += notices.check_notice(file, stated, own.copyrights, entries, texts)
    return problems


def differences(lists: dict[str, str], runtime: dict[str, list[str]], inventory: dict[str, Any]) -> list[str]:
    """What the checked-in lists say differently."""
    problems = []
    for name, content in lists.items():
        path = notices.NOTICES / name
        kept = path.read_text(encoding="utf-8").replace("\r\n", "\n").split("\n") if path.is_file() else []
        lines = content.split("\n")
        if kept != lines:
            only = [line for line in lines if line not in set(kept)] or [
                line for line in kept if line not in set(lines)
            ]
            problems.append(f"{name} differs, first at: {' '.join((only or ['the order'])[0].split())[:120]}")
    listed = {item: sorted(files) for entry in inventory["image"] for item, files in entry.get("files", {}).items()}
    problems += [f"Other source files for {item}" for item in sorted(runtime) if listed.get(item) != runtime[item]]
    return problems


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--build", type=Path, required=True, help="the firmware sources with a finished build inside")
    task = parser.add_mutually_exclusive_group(required=True)
    task.add_argument("--check", action="store_true", help="compare with the lists and texts in notices/")
    task.add_argument("--write", action="store_true", help="write the lists in notices/")
    arguments = parser.parse_args()

    inventory = notices.load()
    build = arguments.build.resolve()
    try:
        sources = sources_of(build)
        texts = notices.text_contents(inventory)
        lists, runtime, compiled, facts = read_build(build, sources, texts)
        problems = compare_texts(inventory, sources) + compare_sources(inventory, compiled, sources)
    except (ValueError, KeyError, struct.error) as error:
        raise SystemExit(f"The build could not be read: {error}") from None
    if arguments.write:
        for name, content in lists.items():
            (notices.NOTICES / name).write_text(content, encoding="utf-8", newline="\n")
    problems += differences(lists, runtime, inventory)
    print("\n".join(facts))
    if problems:
        raise SystemExit("The build and the notices do not match:\n" + "\n".join(f"- {line}" for line in problems))
    notices_in = [own_notice(sources.text(file)) for file in set().union(*compiled.values())]
    silent = sum(not any(own) for own in notices_in)
    print(
        f"The notices of {len(notices_in) - silent} source files are in the entries of their objects;"
        f" {silent} more have no notice."
    )
    compared = sum("compared" in record for record in inventory["texts"].values())
    print(f"The lists in notices/ are those of this build, and {compared} texts have the wording of its sources.")


if __name__ == "__main__":
    main()
