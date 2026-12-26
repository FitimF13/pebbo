"""Compare the components of Pebbo's body firmware with the checksums in dependencies.lock.

ESP-IDF's component manager does not make sure of this. It compares a component with the lock
only when it takes it from its cache. A component that it downloads is compared with the list
CHECKSUMS.json, which comes from the same server.

The checksum of a component is the SHA-256 of all its files, sorted by path: for each its path
and then the SHA-256 of its content. The component manager made those in the lock without the
files that a component's manifest excludes. Which files a pattern excludes depends on the
version of Python, so no pattern is read here: every file counts, and those that the lock does
not cover are named in xiaozhi/not_in_lock.json, each with its own checksum.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

# Written by the component manager into each folder, and not part of the component.
LIST = "CHECKSUMS.json"
STATED = ".component_hash"


class Locked(NamedTuple):
    version: str
    checksum: str


def read_lock(text: str) -> dict[str, Locked]:
    """Every component in dependencies.lock, without ESP-IDF itself, which is pinned by commit."""
    section = text.partition("\ndirect_dependencies:")[0]
    found = {}
    for name, entry in re.findall(r"^  (\S+):\n(.*?)(?=^  \S|\Z)", section, re.MULTILINE | re.DOTALL):
        if name == "idf":
            continue
        checksum = re.search(r"^    component_hash: ([0-9a-f]{64})$", entry, re.MULTILINE)
        version = re.search(r"^    version: (\S+)$", entry, re.MULTILINE)
        if checksum is None or version is None:
            raise SystemExit(f"{name} has no checksum or no version in dependencies.lock.")
        found[name] = Locked(version[1], checksum[1])
    if not found:
        raise SystemExit("No component in dependencies.lock.")
    return found


def folder_name(component: str) -> str:
    return component.replace("/", "__")


def is_link(path: Path) -> bool:
    """Windows has two kinds of links, and only one of them is a symbolic link."""
    expected = os.path.join(os.path.realpath(path.parent), path.name)
    return path.is_symlink() or os.path.normcase(os.path.realpath(path)) != os.path.normcase(expected)


def differences(name: str, folder: Path, checksum: str, not_in_lock: dict[str, str]) -> list[str]:
    """What speaks against this folder being the component in the lock."""
    if is_link(folder):
        return [f"{name}: {folder} is a link"]
    if not folder.is_dir():
        return [f"{name}: {folder} is missing"]
    files = {}
    real = os.path.realpath(folder)
    for path in (folder, *folder.rglob("*")):
        file = path.relative_to(folder).as_posix()
        # Links could lead to files that are not looked at here. Windows has two kinds of them.
        there = os.path.normpath(os.path.join(real, file))
        if path.is_symlink() or (path.is_dir() and os.path.realpath(path) != there):
            return [f"{name}: {path} is a link"]
        if path.is_file():
            files[file] = hashlib.sha256(path.read_bytes()).hexdigest()
        elif not path.is_dir():
            return [f"{name}: {path} is neither a file nor a folder"]
    problems = []
    files.pop(LIST, None)
    if files.pop(STATED, None) is None or (folder / STATED).read_text(encoding="utf-8").strip() != checksum:
        problems.append(f"{name}: {folder / STATED} does not state its checksum")
    for file, expected in not_in_lock.items():
        if files.pop(file, None) != expected:
            problems.append(f"{name}: {file} is missing or not the file named in not_in_lock.json")
    total = "".join(file + files[file] for file in sorted(files))
    if hashlib.sha256(total.encode()).hexdigest() != checksum:
        problems.append(f"{name}: the files in {folder} are not those of its checksum")
    return problems


def check(managed: Path, overlay: Path, only: Iterable[str] = ()) -> None:
    """Stop unless the folder has exactly the components in the lock, with exactly their files.

    With ``only``, nothing but these components is looked at."""
    locked = read_lock((overlay / "dependencies.lock").read_text(encoding="utf-8"))
    named = json.loads((overlay / "not_in_lock.json").read_text(encoding="utf-8"))
    problems = [
        problem
        for name in only or locked
        for problem in differences(
            name, managed / folder_name(name), locked[name].checksum, named.get(name, {}).get("files", {})
        )
    ]
    if not only and managed.is_dir():
        known = {folder_name(name) for name in locked}
        problems += [f"{path} is no component in it" for path in managed.iterdir() if path.name not in known]
    if problems:
        raise SystemExit("\n- ".join(["The components differ from dependencies.lock:", *problems]))
