"""Check that the licence notices cover everything inside Pebbo's body firmware, and put them together.

    python notices.py                               # the inventory against the pinned sources
    python notices.py --build build/xiaozhi         # and against what a finished build contains
    python notices.py --build ... --write NOTICES.txt

It works offline and only reads: no download, no ESP-IDF, no device. ``notices/inventory.json``
says what is inside the image, under which licence, on what evidence, and what could not be
established. ``notices/texts/`` holds the licence texts and copyright notices themselves.

With ``--build`` the linker's own record of the program and of the bootloader decides what is
inside: every library with at least one byte in the image needs an entry, and so does every
single font, sound, page and certificate list. A passed check means that the inventory is
complete for that build. It is no permission to pass an image on, see notices/README.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

import build_firmware

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
NOTICES = HERE / "notices"
MAPS = ("build/xiaozhi.map", "build/bootloader/bootloader.map")

# The licences that may be inside the image, and words that their texts must contain. Any other
# licence is a problem, above all the GPL without the exception for the compiler's own libraries.
BSD = "Redistribution and use in source and binary forms"
WORDING = {
    "Apache-2.0": "Apache License",
    "BSD-2-Clause": BSD,
    "BSD-3-Clause": BSD,
    "CC-BY-4.0": "Attribution 4.0 International",
    "GPL-3.0-or-later WITH GCC-exception-3.1": "GCC RUNTIME LIBRARY EXCEPTION",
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
# Content rather than code: each of these needs an entry of its own, not just one for its library.
CONTENT = re.compile(r"^(lv_)?font_\w+_\d+\.|\.(ogg|html|png|gif|bin|pem)\.|crt_bundle\.S")
CONTRIBUTION = re.compile(r"^ (\S+)\s+0x([0-9a-f]+)\s+0x([0-9a-f]+)\s+(?:.*[/\\])?([^/\\\n]+)$", re.MULTILINE)
NOT_LOADED = (".debug", ".comment", ".xt")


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
    """Every ``library(object)`` with at least one byte in the program."""
    _, found, body = linker_map.partition("Linker script and memory map")
    if not found:
        raise ValueError("Not a linker map")
    # The linker wraps a line after a long section name.
    body = re.sub(r"^( \S+)\n +(?=0x)", r"\1 ", body, flags=re.MULTILINE)
    return {
        item
        for section, address, size, item in CONTRIBUTION.findall(body)
        if int(address, 16)
        and int(size, 16)
        and not section.startswith(NOT_LOADED)
        and re.search(r"\.o(bj)?\)?$", item)
    }


def covers(claim: str, item: str) -> bool:
    """``lib.a`` covers the library's code, ``lib.a(object)`` also content. ``*`` is allowed."""
    if "(" in claim:
        return fnmatchcase(item, claim)
    library, _, member = item.partition("(")
    return claim == library and not CONTENT.search(member)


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

    contents = {}
    for name in {name for entry in inventory["image"] for name in entry["texts"]} | inventory["texts"].keys():
        if not text_path(name).is_file():
            problems.append(f"Missing text: {name}")
            continue
        content = text_path(name).read_bytes()
        contents[name] = content.decode("utf-8")
        if "/" not in name and digest(content) != inventory["texts"].get(name, {}).get("sha256"):
            problems.append(f"Text differs from the checked one: {name}")
    used = {name for entry in inventory["image"] for name in entry["texts"]}
    present = {path.name for path in (NOTICES / "texts").iterdir()}
    for name in sorted((present | inventory["texts"].keys()) - used):
        problems.append(f"Text without an entry: {name}")

    for entry in inventory["image"]:
        texts = "\n".join(contents.get(name, "") for name in entry["texts"])
        for licence in entry["licence"].split(" AND "):
            if licence not in WORDING:
                problems.append(f"{entry['name']}: not an accepted licence: {licence}")
            elif WORDING[licence] not in texts:
                problems.append(f"{entry['name']}: no text of {licence}")

    font = Path(build_firmware.FONT).name
    if not any(font in entry.get("assets", []) for entry in inventory["image"]):
        problems.append(f"No entry for the font in the assets: {font}")
    return problems


def check_build(inventory: dict[str, Any], source: Path) -> list[str]:
    """Problems of the inventory with what the linker put into the image."""
    inside: set[str] = set()
    for name in MAPS:
        if not (source / name).is_file():
            return [f"No finished build in the given folder: {name} is missing"]
        inside |= linked_objects((source / name).read_text(encoding="utf-8", errors="replace"))
    problems = []
    claims = [(entry["name"], claim) for entry in inventory["image"] for claim in entry.get("objects", [])]
    for item in sorted(inside):
        if not any(covers(claim, item) for _, claim in claims):
            problems.append(f"In the image without an entry: {item}")
    for name, claim in claims:
        if not any(covers(claim, item) for item in inside):
            problems.append(f"{name}: {claim} is not in the image")
    if (built := source / "dependencies.lock").is_file():
        pinned = (build_firmware.OVERLAY / "dependencies.lock").read_bytes()
        if digest(built.read_bytes()) != digest(pinned):
            problems.append("The build used other components than dependencies.lock")
    # The packages' own licence files must still be the texts kept here.
    for name, text in inventory["texts"].items():
        for file in text.get("package_files", []):
            path = source / file
            if not path.is_file() or digest(path.read_bytes()) != text["sha256"]:
                problems.append(f"{file} is not the text in {name}")
    return problems


def bundle(inventory: dict[str, Any]) -> str:
    """All notices as one text."""
    rule = "=" * 78
    parts = [
        "Third-party notices for Pebbo's body firmware (ESP32-S3-BOX-3)",
        f"Checked on {inventory['checked']} for xiaozhi-esp32 {inventory['pins']['xiaozhi-esp32']},\n"
        f"ESP-IDF {inventory['pins']['esp-idf']} and the compiler {inventory['pins']['compiler']}.",
    ]
    for entry in inventory["image"]:
        lines = [f"{entry['name']} {entry.get('version', '')}".strip(), f"Licence: {entry['licence']}"]
        lines += [f"Copyright: {entry['copyright']}"] if "copyright" in entry else []
        lines += [f"Source: {entry['source']}", f"Texts: {', '.join(entry['texts'])}"]
        parts.append("\n".join(lines))
    parts.append("Not established:\n" + "\n".join(f"- {gap['about']}: {gap['missing']}" for gap in inventory["gaps"]))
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
        raise SystemExit("The notices are not complete:\n" + "\n".join(f"- {problem}" for problem in problems))
    if arguments.write:
        arguments.write.write_text(bundle(inventory), encoding="utf-8", newline="\n")
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    print(f"{len(inventory['image'])} entries cover {'this build' if arguments.build else 'the pinned sources'}.")
    print(f"{len(inventory['gaps'])} points are not established, so this is no clearance to pass an image on:")
    for gap in inventory["gaps"]:
        print(f"- {gap['about']}: {gap['missing']}")


if __name__ == "__main__":
    main()
