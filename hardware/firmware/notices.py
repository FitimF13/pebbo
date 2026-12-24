"""Compare the licence notices with what the linker put into Pebbo's body firmware.

    python notices.py                               # the inventory against the pinned sources
    python notices.py --build build/xiaozhi         # and against the records of a finished build
    python notices.py --build ... --write NOTICES.txt

It works offline and only reads: no download, no ESP-IDF, no device. ``notices/inventory.json``
says what was found in the checked image, under which licence, on what evidence, and what is
open. ``notices/objects.txt`` names every object file the linker took into that image, and
``notices/texts/`` holds the licence texts and copyright notices.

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
from pathlib import Path
from typing import Any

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
# Content rather than code: each of these needs an entry of its own, not just one for its library.
CONTENT = re.compile(r"^(lv_)?font_\w+_\d+\.|\.(ogg|html|png|gif|bin|pem)\.|crt_bundle\.S")
REQUIRED = ("name", "licence", "source", "evidence", "texts")
CONTRIBUTION = re.compile(r"^ (\S+)? +0x([0-9a-f]+) +0x([0-9a-f]+) (\S.*)$")
NOT_LOADED = (".debug", ".comment", ".xt")

LIMITS = (
    "Fonts and other content are told by the names of object files. Content inside other files is not seen.",
    "Third-party code inside compiled libraries, and copied into files without a notice, is not seen.",
    "The packed assets are compared by their file names and the font, not by reading a finished image.",
    "It is not checked that the linker's records belong to a particular image file.",
    "The attributions were made by reading. The check cannot tell whether they are right.",
)
NO_CLEARANCE = "This is neither a proof of completeness nor a clearance to pass an image on."
BLOCKED = "{count} points are open. No image may be passed on while one of them is."
# Who can settle an open point. Each point names at least one.
WHO = ("a download after an audit", "the maker", "the owner")


def load() -> dict[str, Any]:
    inventory: dict[str, Any] = json.loads((NOTICES / "inventory.json").read_text(encoding="utf-8"))
    return inventory


def text_path(name: str) -> Path:
    """A text of the notices, or with a folder in its name a file of the repository."""
    return ROOT / name if "/" in name else NOTICES / "texts" / name


def digest(content: bytes) -> str:
    """The checksum of a text, whatever line endings the checkout or the package has."""
    return hashlib.sha256(content.replace(b"\r\n", b"\n")).hexdigest()


def locked_components(lock: str) -> dict[str, str]:
    """Name and version of every component in dependencies.lock, without ESP-IDF itself."""
    section = lock.split("direct_dependencies:")[0]
    entries = re.findall(r"^  (\S+/\S+):\n(.*?)(?=^  \S|\Z)", section, re.MULTILINE | re.DOTALL)
    return {name: re.findall(r"^    version: (\S+)$", body, re.MULTILINE)[-1] for name, body in entries}


def linked_objects(linker_map: str) -> set[str]:
    """Every ``library(object)`` with at least one byte in the program.

    A map that ends early, or a line about an object file that is not understood, is an error:
    skipping it would hide a part of the image.
    """
    _, found, body = linker_map.partition("\nLinker script and memory map\n")
    body, ended, _ = body.partition("\nOUTPUT(")
    if not found or not ended:
        raise ValueError("Not a complete linker map")
    items = set()
    section = ""
    for line in body.split("\n"):
        # The linker writes a long section name on a line of its own.
        if re.fullmatch(r" \S+", line):
            section = line.strip()
            continue
        if match := CONTRIBUTION.match(line):
            name, address, size, file = match.groups()
            if int(address, 16) and int(size, 16) and not (name or section).startswith(NOT_LOADED):
                items.add(re.split(r"[/\\]", file.strip())[-1])
        elif re.search(r"\.o(bj)?\)?\s*$", line) and not line.startswith("LOAD "):
            raise ValueError(f"A line of the linker map is not understood: {line.split()[0]}")
        section = ""
    if not items:
        raise ValueError("The linker map names no object file")
    return items


def claim_for(item: str) -> set[str]:
    """What an entry may name for this object: the object itself, or for plain code its library."""
    library, _, member = item.partition("(")
    return {item} if CONTENT.search(member) or RUNTIME_LIBRARY.match(item) else {item, library}


def checked_objects() -> set[str]:
    return set((NOTICES / "objects.txt").read_text(encoding="utf-8").split("\n")) - {""}


def check_entries(inventory: dict[str, Any], contents: dict[str, str]) -> list[str]:
    """Problems of the single entries: something missing, or a licence that is not accepted."""
    problems = []
    findings = 0
    for number, entry in enumerate(inventory["image"], 1):
        title = entry.get("name") or f"Entry {number}"
        missing = [field for field in REQUIRED if not entry.get(field)]
        if not entry.get("objects") and not entry.get("assets"):
            missing.append("objects or assets")
        if missing:
            problems.append(f"{title}: without {', '.join(missing)}")
            continue
        texts = "\n".join(contents.get(name, "") for name in entry["texts"])
        if entry["licence"] == RUNTIME_LICENCE:
            findings += 1
            if entry.get("status") != "finding" or findings > 1:
                problems.append(f"{title}: {RUNTIME_LICENCE} is not accepted, only recorded once as a finding")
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

    # The runtime libraries alone leave open points, so an empty list is a mistake.
    if not inventory["gaps"] or not all(gap.get("about") and gap.get("missing") for gap in inventory["gaps"]):
        problems.append("The open points are missing or empty")
    else:
        for gap in inventory["gaps"]:
            who = gap.get("who")
            if not isinstance(who, list) or not who or any(name not in WHO for name in who):
                problems.append(f"Open point without somebody who can settle it: {gap['about']}")
        found = any(entry.get("licence") == RUNTIME_LICENCE for entry in inventory["image"])
        if found and not any(gap["about"] == RUNTIME_GAP for gap in inventory["gaps"]):
            problems.append(f"The open point about the runtime exception is missing: {RUNTIME_GAP}")
    return problems


def open_points(inventory: dict[str, Any]) -> str:
    """The open points, who can settle each, and what they mean for passing an image on."""
    lines = [
        f"- {gap['about']}: {gap['missing']} Can be settled by: {', '.join(gap['who'])}."
        for gap in inventory["gaps"]
    ]
    return "\n".join(["Open points:", *lines, BLOCKED.format(count=len(lines))])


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
    arguments = parser.parse_args()

    inventory = load()
    problems = check_inventory(inventory, (build_firmware.OVERLAY / "dependencies.lock").read_text(encoding="utf-8"))
    if arguments.build:
        problems += check_build(inventory, arguments.build)
    if problems:
        raise SystemExit("The notices do not match:\n" + "\n".join(f"- {problem}" for problem in problems))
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
    print("\n" + open_points(inventory))
    print("\nWhat this check cannot see:")
    for limit in LIMITS:
        print(f"- {limit}")


if __name__ == "__main__":
    main()
