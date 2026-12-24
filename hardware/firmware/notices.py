"""Compare the licence notices with what the linker put into Pebbo's body firmware.

    python notices.py                               # the inventory against the pinned sources
    python notices.py --build build/xiaozhi         # and against the records of a finished build
    python notices.py --build ... --write NOTICES.txt
    python notices.py --build ... --release         # fails while anything forbids passing it on

It works offline and only reads: no download, no ESP-IDF, no device. ``notices/inventory.json``
says what was found in the checked image, under which licence, on what evidence, and what is
open. ``notices/objects.txt`` names every object file the linker took into that image,
``notices/header-code.txt`` every header with instructions in it, and ``notices/texts/`` holds the
licence texts and copyright notices. Every line of both lists must be covered by an entry.
``read_build.py`` makes the lists of headers from a finished build and compares them with one.

With ``--build`` the object files of the program and the bootloader must be exactly those of
the checked image. No difference means just that. It proves neither that the inventory is
complete nor that an attribution is right, and it is no permission to pass an image on. LIMITS
below and notices/README.md say what the check cannot see.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any, NamedTuple

import build_firmware

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
NOTICES = HERE / "notices"
MAPS = ("build/xiaozhi.map", "build/bootloader/bootloader.map")

# The licences an entry may name, and words that its texts must contain. Any other is a problem.
BSD = "Redistribution and use in source and binary forms"
WORDING = {
    "Apache-2.0": "Apache License",
    "BSD-2-Clause": BSD,
    "BSD-3-Clause": BSD,
    "CC-BY-4.0": "Attribution 4.0 International",
    "HPND-sell-variant": "Permission to use, copy, modify, distribute and sell this software",
    # Free to use, but only with Espressif's products.
    "LicenseRef-Espressif-MIT": "Permission is hereby granted for use on all ESPRESSIF SYSTEMS products",
    "LicenseRef-Espressif-Modified-MIT": "Permission is hereby granted for use EXCLUSIVELY with Espressif Systems",
    # Many permissive licences, listed by file.
    "LicenseRef-Picolibc": "Upstream-Name: picolibc",
    "LicenseRef-gifdec-Public-Domain": "gifdec is released into the\npublic domain",
    "MIT": "Permission is hereby granted, free of charge",
    "MPL-2.0": "Mozilla Public License Version 2.0",
    "OFL-1.1": "SIL OPEN FONT LICENSE",
    "Zlib": "This software is provided 'as-is'",
}
# Not an accepted licence: Pebbo bundles no GPL code. The checked image contained exactly these
# objects of the compiler's runtime libraries. They are listed as a finding, and any other
# object, or any other entry under this licence, is a problem.
RUNTIME_LICENCE = "GPL-3.0-or-later WITH GCC-exception-3.1"
RUNTIME_WORDING = "GCC RUNTIME LIBRARY EXCEPTION"
RUNTIME_LIBRARY = re.compile(r"^lib(stdc\+\+|supc\+\+|gcc|gcc_eh|gcov|atomic)\.a\(|^crt\w+\.o$")
RUNTIME_OBJECTS = frozenset(
    ["libgcc.a(_sqrtf.o)"]
    + [
        f"libstdc++.a({name}.o)"
        for name in """
            bad_alloc bad_array_new chrono class_type_info condition_variable cow-stdexcept
            cow-string-inst cxx11-stdexcept del_op del_ops del_opv eh_alloc eh_catch eh_exception
            eh_globals eh_term_handler eh_terminate functexcept functional new_handler new_op new_opnt
            new_opv new_opvnt shared_ptr si_class_type_info stdexcept string-inst system_error tinfo tree
        """.split()
    ]
)
# How far the notice of the exception was read in a file that the build's line tables name for a
# runtime object. The last one keeps the point open.
RUNTIME_NOTICE = (
    "read in GCC 15.2.0",
    "read in the installed copy of the compiler package",
    "not read",
)
RUNTIME_GAP = "GCC runtime objects"
# Two headers of libstdc++ are based on Boost. Its licence is a finding as well, for these two only.
BOOST_LICENCE = "BSL-1.0"
BOOST_WORDING = "Boost Software License - Version 1.0"
BOOST_HEADERS = frozenset(
    f"compiler/xtensa-esp-elf/include/c++/15.2.0/bits/{name}.h" for name in ("shared_ptr", "shared_ptr_base")
)
BOOST_GAP = "Boost code in headers of libstdc++"
# Licences that are no more than a finding, each with the open point that must name it.
FINDINGS = {RUNTIME_LICENCE: RUNTIME_GAP, BOOST_LICENCE: BOOST_GAP}
# Names of licences that an SPDX line may have. Those that are not in WORDING are no accepted ones.
# Any other name is reported by read_build.py, however well formed it is.
KNOWN = (
    frozenset(WORDING)
    | frozenset(FINDINGS)
    | {"Apache-2.0 WITH LLVM-exception", "BSD-2-Clause-FreeBSD"}
    | {f"{name}-{which}" for name in ("GPL-2.0", "GPL-3.0", "LGPL-2.1", "LGPL-3.0") for which in ("only", "or-later")}
)
# The GPL and its relatives, however they are written.
GPL = re.compile(r"(?<![a-z])[al]?gpl|gnu (?:\w+ )?general public", re.IGNORECASE)
# Content rather than code: each of these needs an entry of its own, not just one for its library.
CONTENT = re.compile(r"^(lv_)?font_\w+_\d+\.|\.(ogg|html|png|gif|bin|pem)\.|crt_bundle\.S")
# Evidence is what was read. What somebody concludes from it belongs into an open point.
GUESS = re.compile(
    r"\b(probabl[ey]|presumabl[ey]|likely|perhaps|maybe|might|could|seems?|seemingly|appears? to|apparently|suggests?"
    r"|assum\w+|suppos\w+|guess\w*|conclud\w+|conclusions?"
    r"|points? to|stands? for|must be from|by (its|their) names?)\b",
    re.IGNORECASE,
)
# What read_build.py writes for a header with a copyright line but no terms, and for unknown terms.
NO_TERMS = "no terms"
UNKNOWN = "not recognised"
# Which of the licences that a file offers is used is the owner's choice, whatever the entry says.
CHOICE_GAP = "Choice between offered licences"
TEXTS_GAP = "Texts without a local source"
# Evidence that calls something open needs an open point, or it would not stop an image.
OPEN = re.compile(r"\bopen\b(?! source)")
REQUIRED = ("name", "licence", "source", "evidence", "texts")
CONTRIBUTION = re.compile(r"^ (\S+)? +0x([0-9a-f]+) +0x([0-9a-f]+) (\S.*)$")
NOT_LOADED = (".debug", ".comment", ".xt")

LIMITS = (
    "Fonts and other content are told by the names of object files. Content inside other files is not seen.",
    "Third-party code inside compiled libraries, and copied into files without a notice, is not seen.",
    "The packed assets are compared by their file names and the font, not by reading a finished image.",
    "It is not checked that the linker's records belong to a particular image file.",
    "Of headers only instructions are seen, not constants, macros or data layouts taken from them.",
    "The attributions were made by reading. The check cannot tell whether they are right.",
)
NO_CLEARANCE = "This is neither a proof of completeness nor a clearance to pass an image on."
BLOCKED = "{count} points are open. No image may be passed on while one of them is."
# Who can settle an open point. Each point names at least one.
WHO = ("a download after an audit", "the maker", "the owner", "this project")


def load() -> dict[str, Any]:
    inventory: dict[str, Any] = json.loads((NOTICES / "inventory.json").read_text(encoding="utf-8"))
    return inventory


def text_path(name: str) -> Path:
    """A text of the notices, or with a folder in its name a file of the repository."""
    return ROOT / name if "/" in name else NOTICES / "texts" / name


def text_contents(inventory: dict[str, Any]) -> dict[str, str]:
    """The texts that the entries name and that exist."""
    names = {name for entry in inventory["image"] for name in entry.get("texts", [])}
    return {name: text_path(name).read_text(encoding="utf-8") for name in names if text_path(name).is_file()}


def digest(content: bytes) -> str:
    """The checksum of a text, whatever line endings the checkout or the package has."""
    return hashlib.sha256(content.replace(b"\r\n", b"\n")).hexdigest()


def locked_components(lock: str) -> dict[str, str]:
    """Name and version of every component in dependencies.lock, without ESP-IDF itself."""
    section = lock.split("direct_dependencies:")[0]
    entries = re.findall(r"^  (\S+/\S+):\n(.*?)(?=^  \S|\Z)", section, re.MULTILINE | re.DOTALL)
    return {name: re.findall(r"^    version: (\S+)$", body, re.MULTILINE)[-1] for name, body in entries}


def contributions(linker_map: str) -> list[tuple[int, int, str]]:
    """Address, size and ``library(object)`` of every part that the linker put into the program.

    A map that ends early, or a line about an object file that is not understood, is an error:
    skipping it would hide a part of the image.
    """
    _, found, body = linker_map.partition("\nLinker script and memory map\n")
    body, ended, _ = body.partition("\nOUTPUT(")
    if not found or not ended:
        raise ValueError("Not a complete linker map")
    parts = set()
    section = ""
    for line in body.split("\n"):
        # The linker writes a long section name on a line of its own.
        if re.fullmatch(r" \S+", line):
            section = line.strip()
            continue
        if match := CONTRIBUTION.match(line):
            name, address, size, file = match.groups()
            if int(address, 16) and int(size, 16) and not (name or section).startswith(NOT_LOADED):
                parts.add((int(address, 16), int(size, 16), re.split(r"[/\\]", file.strip())[-1]))
        elif re.search(r"\.o(bj)?\)?\s*$", line) and not line.startswith("LOAD "):
            raise ValueError(f"A line of the linker map is not understood: {line.split()[0]}")
        section = ""
    if not parts:
        raise ValueError("The linker map names no object file")
    return sorted(parts)


def linked_objects(linker_map: str) -> set[str]:
    """Every ``library(object)`` with at least one byte in the program."""
    return {item for _, _, item in contributions(linker_map)}


def claim_for(item: str) -> set[str]:
    """What an entry may name for this object: the object itself, or for plain code its library."""
    library, _, member = item.partition("(")
    return {item} if CONTENT.search(member) or RUNTIME_LIBRARY.match(item) else {item, library}


def checked_objects() -> set[str]:
    return set((NOTICES / "objects.txt").read_text(encoding="utf-8").split("\n")) - {""}


class HeaderCode(NamedTuple):
    """What header-code.txt says about one header."""

    licences: list[str]
    copyrights: list[str]
    objects: dict[str, int]


def header_code(text: str) -> dict[str, HeaderCode]:
    """The headers with instructions in the checked image. A line that is not understood is an error."""
    found: dict[str, HeaderCode] = {}
    header = None
    for line in text.replace("\r\n", "\n").split("\n"):
        if not line or line.startswith("#"):
            continue
        if "\t" not in line and line not in found:
            header = found[line] = HeaderCode([], [], {})
            continue
        match line.split("\t"):
            case ["", "licence", licence] if header and licence:
                header.licences.append(licence)
            case ["", "copyright", words] if header and words:
                header.copyrights.append(words)
            case ["", "code", item, size] if (
                header and item not in header.objects and re.fullmatch("[1-9][0-9]*", size)
            ):
                header.objects[item] = int(size)
            case _:
                raise ValueError(f"A line is not understood: {' '.join(line.split())[:80]}")
    if not found or not all(entry.objects for entry in found.values()):
        raise ValueError("No header, or a header without an object")
    return found


def checked_headers() -> dict[str, HeaderCode]:
    path = NOTICES / "header-code.txt"
    if not path.is_file():
        raise ValueError("The list is missing")
    return header_code(path.read_text(encoding="utf-8"))


def covers(entry: dict[str, Any], header: str) -> bool:
    """Whether the entry names the header, or with a slash at the end a folder it is in."""
    return any(
        header == claim or (claim.endswith("/") and header.startswith(claim)) for claim in entry.get("headers", [])
    )


def offers(expression: str) -> list[frozenset[str]]:
    """The choices that a licence expression leaves, each with all licences that then apply.

    WITH binds before AND, and AND before OR. Anything that is no such expression is an error.
    """
    tokens = re.findall(r"[()]|[^\s()]+", expression)

    def take(*wanted: str) -> bool:
        return bool(tokens) and tokens[0] in wanted and bool(tokens.pop(0))

    def name() -> str:
        if not tokens or tokens[0] in ("AND", "OR", "WITH") or not re.fullmatch(r"[A-Za-z0-9][\w.+-]*", tokens[0]):
            raise ValueError(f"Not a licence expression: {expression}")
        return tokens.pop(0)

    def single() -> list[frozenset[str]]:
        if take("("):
            inner = alternatives()
            if not take(")"):
                raise ValueError(f"Not a licence expression: {expression}")
            return inner
        licence = name()
        return [frozenset({f"{licence} WITH {name()}" if take("WITH") else licence})]

    def together() -> list[frozenset[str]]:
        found = single()
        while take("AND"):
            found = [one | other for other in single() for one in found]
        return found

    def alternatives() -> list[frozenset[str]]:
        found = together()
        while take("OR"):
            found += together()
        return found

    result = alternatives()
    if tokens:
        raise ValueError(f"Not a licence expression: {expression}")
    return result


def stated_offers(stated: str) -> list[frozenset[str]]:
    """The choices of what read_build.py wrote for a file, none for its words such as "not recognised"."""
    try:
        return offers(stated)
    except ValueError:
        return []


def offers_apache(licences: Iterable[str]) -> bool:
    """Whether a file can be used under Apache-2.0 alone, which asks for no list of its copyright lines."""
    return any({"Apache-2.0"} in stated_offers(stated) for stated in licences)


def is_gpl(licence: str) -> bool:
    """Whether a name stands for the GPL or a relative of it, in any spelling."""
    return bool(GPL.search(licence))


def only_gpl(header: str, stated: str) -> bool:
    """Whether every choice is under the GPL, except the recorded finding in the compiler's own headers."""
    if stated == RUNTIME_LICENCE and header.startswith("compiler/"):
        return False
    choices = stated_offers(stated) or [frozenset({stated})]
    return all(any(map(is_gpl, choice)) for choice in choices)


def licence_covered(stated: str, licences: set[str]) -> bool:
    """Whether the licences of the entries are what a header states: of alternatives, one is enough."""

    def has(licence: str) -> bool:
        if licence == "BSD":  # without a number of clauses
            return any(name.startswith("BSD-") or name == "LicenseRef-Picolibc" for name in licences)
        # Picolibc's text covers many licences, which it names one by one.
        return licence in licences or (licence.startswith("LicenseRef-Picolibc-") and "LicenseRef-Picolibc" in licences)

    return any(all(has(part) for part in choice) for choice in stated_offers(stated))


def words(text: str) -> str:
    """Copyright lines as single words, whatever marks, comment signs and line breaks they have."""
    text = re.sub(
        r"SPDX-FileCopyrightText:|\bcopyright\b|\(?\bc\)|©|all rights reserved", " ", text, flags=re.IGNORECASE
    )
    return f" {' '.join(re.findall(r'[^\W_]+', text.lower()))} "


def holder(line: str) -> str:
    """The name in a copyright line, without years and address."""
    return words(re.sub(r"\b\d{4}\b|<[^>]*>", " ", line))


def worded(contents: dict[str, str]) -> dict[str, str]:
    return {name: words(content) for name, content in contents.items()}


def check_notice(
    file: str, licences: list[str], copyrights: list[str], entries: list[dict[str, Any]], texts: dict[str, str]
) -> list[str]:
    """What a file states itself and its entries do not have."""
    accepted = {part for entry in entries for part in entry.get("licence", "").split(" AND ")}
    problems = [
        f"{file}: no entry for its licence: {stated}" for stated in licences if not licence_covered(stated, accepted)
    ]
    # An offer of the GPL as well leaves a choice, and the entry must say who has to make it.
    choices = [found for stated in licences if len(found := stated_offers(stated)) > 1]
    if any(is_gpl(part) for found in choices for choice in found for part in choice) and not any(
        CHOICE_GAP in entry.get("open", []) for entry in entries
    ):
        problems.append(f"{file}: offers a choice of licences that no entry names as open")
    own_texts = [texts.get(name, "") for entry in entries for name in entry.get("texts", [])]
    named = words("\n".join(entry.get("copyright", "") for entry in entries))
    apache = offers_apache(licences)  # then the name in the entry is enough
    return problems + [
        f"{file}: not in the texts of its entries: {line}"
        for line in copyrights
        if not any(words(line) in text for text in own_texts)
        and not (apache and holder(line).strip() and holder(line) in named)
    ]


def check_terms(inventory: dict[str, Any]) -> list[str]:
    """Headers read whose own words are not enough: each needs a record of where its terms are."""
    path = NOTICES / "headers.txt"
    if not path.is_file():
        return ["headers.txt: The list is missing"]
    rows = [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines() if not line.startswith("#")]
    if not rows or any(len(row) != 3 for row in rows):
        return ["headers.txt: A line is not understood, or there is none"]
    without = {header for header, licences, _ in rows if licences == NO_TERMS}
    recorded = inventory.get("headers_without_terms", {})
    problems = [f"{header}: terms that are not recognised" for header, licences, _ in rows if UNKNOWN in licences]
    # Without instructions in the image it may still have shaped it, and no entry would stop it.
    problems += [
        f"{header}: only under the GPL: {stated}"
        for header, licences, _ in rows
        for stated in licences.split("; ")
        if only_gpl(header, stated)
    ]
    problems += [
        f"{header}: has no terms, and no record of where they are"
        for header in sorted(without)
        if not recorded.get(header)
    ]
    return problems + [f"{header}: has terms or was not read" for header in sorted(recorded.keys() - without)]


def check_headers(inventory: dict[str, Any], contents: dict[str, str], objects: set[str]) -> list[str]:
    """Problems of the header code: every line of header-code.txt needs an entry that has its notice."""
    try:
        code = checked_headers()
    except ValueError as error:
        return [f"header-code.txt: {error}"]
    problems = []
    texts = worded(contents)
    for header, found in code.items():
        entries = [entry for entry in inventory["image"] if covers(entry, header)]
        if not entries:
            problems.append(f"No entry for the header {header}, with code in {', '.join(sorted(found.objects))}")
            continue
        problems += check_notice(header, found.licences, found.copyrights, entries, texts)
        if not found.licences and len(entries) > 1:
            problems.append(f"{header}: states no licence, and more than one entry names it")
        problems += [f"{header}: {item} is not in the checked image" for item in sorted(found.objects.keys() - objects)]
    for entry in inventory["image"]:
        title = entry.get("name")
        problems += [
            f"{title}: no header in {claim} has code in the checked image"
            for claim in entry.get("headers", [])
            if not any(covers({"headers": [claim]}, header) for header in code)
        ]
        claimed = set(entry.get("objects", []))
        used = {item for header, found in code.items() if covers(entry, header) for item in found.objects}
        used = {item for item in used if not claim_for(item) & claimed}
        listed = entry.get("header_objects", [])
        problems += [f"{title}: header code in {item} is not named" for item in sorted(used - set(listed))]
        problems += [f"{title}: no header code of it in {item}" for item in sorted(set(listed) - used)]
        if len(set(listed)) != len(listed):
            problems.append(f"{title}: an object is named twice for its header code")
    return problems


def check_entries(inventory: dict[str, Any], contents: dict[str, str]) -> list[str]:
    """Problems of the single entries: something missing, or a licence that is not accepted."""
    problems = []
    findings: set[str] = set()
    for number, entry in enumerate(inventory["image"], 1):
        title = entry.get("name") or f"Entry {number}"
        missing = [field for field in REQUIRED if not entry.get(field)]
        if not any(entry.get(field) for field in ("objects", "assets", "headers")):
            missing.append("objects, assets or headers")
        if missing:
            problems.append(f"{title}: without {', '.join(missing)}")
            continue
        if guess := GUESS.search(entry["evidence"]):
            problems.append(f"{title}: a guess in the evidence: {guess[0]}")
        if OPEN.search(entry["evidence"]) and not entry.get("open"):
            problems.append(f"{title}: something is open in the evidence, but no open point is named")
        texts = "\n".join(contents.get(name, "") for name in entry["texts"])
        licence = entry["licence"]
        if licence in FINDINGS:
            if entry.get("status") != "finding" or licence in findings:
                problems.append(f"{title}: {licence} is not accepted, only recorded once as a finding")
            findings.add(licence)
            if FINDINGS[licence] not in entry.get("open", []):
                problems.append(f"{title}: does not name its open point: {FINDINGS[licence]}")
        if licence == BOOST_LICENCE:
            if set(entry.get("headers", [])) != BOOST_HEADERS or entry.get("objects") or entry.get("assets"):
                problems.append(f"{title}: other files than the two headers of the checked image")
            if BOOST_WORDING not in texts:
                problems.append(f"{title}: no text of {BOOST_LICENCE}")
            continue
        if licence == RUNTIME_LICENCE:
            if set(entry.get("objects", [])) != RUNTIME_OBJECTS or entry.get("assets"):
                problems.append(f"{title}: other objects than the runtime objects of the checked image")
            if RUNTIME_WORDING not in texts:
                problems.append(f"{title}: no text of the runtime exception")
            files = entry.get("files")
            if not isinstance(files, dict) or set(files) != RUNTIME_OBJECTS:
                problems.append(f"{title}: the source files are not recorded for exactly the runtime objects")
            elif any(notice not in RUNTIME_NOTICE for named in files.values() for notice in named.values()):
                problems.append(f"{title}: a source file without a known state of its notice")
            continue
        for licence in entry["licence"].split(" AND "):
            if licence not in WORDING:
                problems.append(f"{title}: not an accepted licence: {licence}")
            elif WORDING[licence] not in texts:
                problems.append(f"{title}: no text of {licence}")
    return problems


def check_inventory(inventory: dict[str, Any], lock: str) -> list[str]:
    """Problems that show without a build."""
    problems = []
    pins = {
        "xiaozhi-esp32": build_firmware.COMMIT,
        "esp-idf": build_firmware.IDF_COMMIT,
        "compiler": build_firmware.COMPILER,
    }
    for name, value in pins.items():
        if inventory["pins"].get(name) != value:
            problems.append(f"{name} is now {value}; the inventory was made for {inventory['pins'].get(name)}")

    listed = {
        entry["package"]: entry["version"]
        for entry in [*inventory["image"], *inventory["not_in_image"]]
        if "package" in entry
    }
    locked = locked_components(lock)
    for name in sorted(listed.keys() | locked.keys()):
        if listed.get(name) != locked.get(name):
            problems.append(f"{name}: locked {locked.get(name)}, in the inventory {listed.get(name)}")

    used = {name for entry in inventory["image"] for name in entry.get("texts", [])}
    contents = {}
    for name in sorted(used | inventory["texts"].keys()):
        if not text_path(name).is_file():
            problems.append(f"Missing text: {name}")
            continue
        content = text_path(name).read_bytes()
        contents[name] = content.decode("utf-8")
        if "/" not in name and digest(content) != inventory["texts"].get(name, {}).get("sha256"):
            problems.append(f"Text differs from the checked one: {name}")
    present = {path.name for path in (NOTICES / "texts").iterdir()}
    for name in sorted((present | inventory["texts"].keys()) - used):
        problems.append(f"Text without an entry: {name}")
    problems += check_entries(inventory, contents)

    objects = checked_objects()
    problems += check_headers(inventory, contents, objects)
    problems += check_terms(inventory)
    claims = {claim for entry in inventory["image"] for claim in entry.get("objects", [])}
    problems += [f"No entry for {item}" for item in sorted(objects) if not claims & claim_for(item)]
    possible = {claim for item in objects for claim in claim_for(item)}
    for entry in inventory["image"]:
        for claim in entry.get("objects", []):
            if claim not in possible:
                problems.append(f"{entry.get('name')}: {claim} is not in the checked image")

    packed = {Path(build_firmware.FONT).name, "index.json"}
    packed |= {f"faces/png/{face.name}" for face in (HERE / "faces" / "png").iterdir()}
    named = {asset for entry in inventory["image"] for asset in entry.get("assets", [])}
    problems += [f"No entry for {asset} in the assets" for asset in sorted(packed - named)]
    problems += [f"{asset} is not in the assets" for asset in sorted(named - packed)]

    # An empty list is a statement that nothing is open. It only holds if no entry, finding or text below
    # needs a point, and a list that is not there says nothing.
    gaps = inventory.get("gaps")
    if not isinstance(gaps, list) or not all(gap.get("about") and gap.get("missing") for gap in gaps):
        problems.append("The open points are missing, or one says nothing")
    else:
        for gap in inventory["gaps"]:
            who = gap.get("who")
            if not isinstance(who, list) or not who or any(name not in WHO for name in who):
                problems.append(f"Open point without somebody who can settle it: {gap['about']}")
        points = {gap["about"] for gap in inventory["gaps"]}
        wanted = {point for entry in inventory["image"] for point in entry.get("open", [])}
        wanted |= {FINDINGS[entry["licence"]] for entry in inventory["image"] if entry.get("licence") in FINDINGS}
        problems += [f"An open point is missing: {point}" for point in sorted(wanted - points)]
        # A text is a file of its package, was compared with local files, or stays open.
        unsure = {
            name
            for name, text in inventory["texts"].items()
            if not text.get("package_files") and not text.get("compared")
        }
        said = {name for gap in inventory["gaps"] if gap["about"] == TEXTS_GAP for name in gap.get("texts", [])}
        problems += [
            f"Not compared with a local source, and not an open point: {name}" for name in sorted(unsure - said)
        ]
        problems += [f"Compared or unknown, but still an open point: {name}" for name in sorted(said - unsure)]
    return problems


def open_points(inventory: dict[str, Any]) -> str:
    """The open points, who can settle each, and what they mean for passing an image on."""
    if not inventory["gaps"]:
        return f"No point is open. {NO_CLEARANCE}"
    lines = [
        f"- {gap['about']}: {gap['missing']} Can be settled by: {', '.join(gap['who'])}." for gap in inventory["gaps"]
    ]
    return "\n".join(["Open points:", *lines, BLOCKED.format(count=len(lines))])


def release_blocks(inventory: dict[str, Any], built: bool) -> list[str]:
    """Why no image may be passed on. An empty list is still no proof that everything is right."""
    reasons = [f"Open point: {gap['about']}" for gap in inventory["gaps"]]
    reasons += [
        f"Not accepted by the project: {entry['name']} ({entry['licence']})"
        for entry in inventory["image"]
        if entry.get("status") == "finding"
    ]
    return reasons + ([] if built else ["No build was compared: use --build"])


def check_build(inventory: dict[str, Any], source: Path) -> list[str]:
    """Differences between a finished build and the checked image."""
    problems = []
    inside: set[str] = set()
    for name in MAPS:
        if not (source / name).is_file():
            return [f"No finished build in the given folder: {name} is missing"]
        try:
            inside |= linked_objects((source / name).read_text(encoding="utf-8", errors="replace"))
        except ValueError as error:
            return [f"{name}: {error}"]
    objects = checked_objects()
    problems += [f"Not in the checked image: {item}" for item in sorted(inside - objects)]
    problems += [f"Missing from this build: {item}" for item in sorted(objects - inside)]

    lock = source / "dependencies.lock"
    if not lock.is_file() or digest(lock.read_bytes()) != digest((build_firmware.OVERLAY / lock.name).read_bytes()):
        problems.append("The build does not have the components of dependencies.lock")
    # Fonts, sounds and pages must be the checked files, not others under the same name.
    expected = dict(inventory["content_files"])
    # And the packages' own licence files must still be the texts kept here.
    for text in inventory["texts"].values():
        expected |= dict.fromkeys(text.get("package_files", []), text["sha256"])
    for file, checksum in expected.items():
        path = source / file
        if not path.is_file() or digest(path.read_bytes()) != checksum:
            problems.append(f"Missing or not the checked file: {file}")
    return problems


def bundle(inventory: dict[str, Any]) -> str:
    """All notices as one text."""
    rule = "=" * 78
    code = checked_headers()
    parts = [
        "Third-party notices for Pebbo's body firmware (ESP32-S3-BOX-3)",
        NO_CLEARANCE + " Each licence is that of the named part, not of the firmware as a whole.",
        f"Checked on {inventory['checked']} for xiaozhi-esp32 {inventory['pins']['xiaozhi-esp32']},\n"
        f"ESP-IDF {inventory['pins']['esp-idf']} and the compiler {inventory['pins']['compiler']}.",
    ]
    for entry in inventory["image"]:
        lines = [f"{entry['name']} {entry.get('version', '')}".strip(), f"Licence: {entry['licence']}"]
        lines += [f"Copyright: {entry['copyright']}"] if "copyright" in entry else []
        lines += ["Status: found in the image, not accepted by the project"] if entry.get("status") == "finding" else []
        if headers := [header for header in code if covers(entry, header)]:
            inside = len({item for header in headers for item in code[header].objects})
            used = f"instructions from {len(headers)} of its headers are in {inside} objects compiled in the build"
            lines += [f"Header code: {used}"]
        lines += [f"Open: {', '.join(entry['open'])}"] if entry.get("open") else []
        lines += [f"Source: {entry['source']}", f"Texts: {', '.join(entry['texts'])}"]
        parts.append("\n".join(lines))
    parts.append(open_points(inventory))
    parts.append("What the check cannot see:\n" + "\n".join(f"- {limit}" for limit in LIMITS))
    for name in sorted({name for entry in inventory["image"] for name in entry["texts"]}):
        parts.append(f"{rule}\n{name}\n{rule}\n\n{text_path(name).read_text(encoding='utf-8').strip()}")
    return "\n\n".join(parts) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--build", type=Path, help="the firmware sources with a finished build inside")
    parser.add_argument("--write", type=Path, help="write all notices into this file")
    parser.add_argument("--release", action="store_true", help="fail while anything forbids passing the image on")
    arguments = parser.parse_args()

    inventory = load()
    problems = check_inventory(inventory, (build_firmware.OVERLAY / "dependencies.lock").read_text(encoding="utf-8"))
    if arguments.build:
        problems += check_build(inventory, arguments.build)
    if problems:
        raise SystemExit("The notices do not match:\n" + "\n".join(f"- {problem}" for problem in problems))
    if arguments.release and (reasons := release_blocks(inventory, bool(arguments.build))):
        raise SystemExit("No image may be passed on:\n" + "\n".join(f"- {reason}" for reason in reasons))
    if arguments.write:
        arguments.write.write_text(bundle(inventory), encoding="utf-8", newline="\n")
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    if arguments.build:
        print(f"This build has the {len(checked_objects())} object files of the checked image, and no others.")
    else:
        print("The inventory fits the pinned sources. No build was compared.")
    print(NO_CLEARANCE)
    print(f"\nFound, but not accepted by the project: {len(RUNTIME_OBJECTS)} runtime objects of the compiler")
    print(f"under {RUNTIME_LICENCE}. Whether the conditions of the exception are met is open.")
    for entry in inventory["image"]:
        if entry["licence"] in FINDINGS:
            print(f"Header code under {entry['licence']} is in {len(entry['header_objects'])} more objects.")
    print("\n" + open_points(inventory))
    print("\nWhat this check cannot see:")
    for limit in LIMITS:
        print(f"- {limit}")


if __name__ == "__main__":
    main()
