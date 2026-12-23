"""Snapshots of the home stack's data, taken while its services are stopped.

Runs in a container without any network. The stack directory is mounted at ``/stack``;
archives are kept in ``/stack/backups``. Nothing is ever deleted: a restore moves the
current data to ``/stack/replaced`` first.

    snapshot.py create NAME
    snapshot.py restore NAME [--stamp STAMP]
    snapshot.py list
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tarfile
import time
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

DATA_DIRECTORIES = ("homeassistant", "music-assistant")
# Music Assistant rebuilds its cache, so a snapshot leaves it out.
SKIPPED = ("music-assistant/.cache",)
BACKUPS = "backups"
REPLACED = "replaced"
SUFFIX = ".tar.gz"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")


class SnapshotError(Exception):
    """A snapshot cannot be made or restored. The message is safe to show."""


def _checked(name: str) -> str:
    if not NAME.fullmatch(name) or ".." in name:
        raise SnapshotError("A snapshot name consists of letters, digits, dots, dashes and underscores.")
    return name


def archive_path(root: Path, name: str) -> Path:
    return root / BACKUPS / (_checked(name) + SUFFIX)


def _kept(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
    skipped = any(member.name == path or member.name.startswith(path + "/") for path in SKIPPED)
    return None if skipped else member


def create(root: Path, name: str) -> Path:
    """Archive the data directories. An existing snapshot is never overwritten."""
    target = archive_path(root, name)
    if target.exists():
        raise SnapshotError(f"The snapshot {name} exists already.")
    directories = [directory for directory in DATA_DIRECTORIES if (root / directory).is_dir()]
    if not directories:
        raise SnapshotError("There is no data to snapshot yet.")
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name("." + target.name + ".partial")
    try:
        with tarfile.open(partial, "w:gz") as archive:
            for directory in directories:
                archive.add(root / directory, arcname=directory, filter=_kept)
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    return target


def _top_level(archive: tarfile.TarFile) -> set[str]:
    """The data directories in an archive. Refuses anything that is not one of them."""
    found = set()
    for member in archive:
        parts = PurePosixPath(member.name).parts
        if not parts or parts[0] not in DATA_DIRECTORIES or ".." in parts:
            raise SnapshotError("This archive is not a snapshot of the home stack.")
        found.add(parts[0])
    return found


def restore(root: Path, name: str, stamp: str) -> list[str]:
    """Put a snapshot in place of the current data.

    The archive is unpacked next to the data first. Only then is each current directory
    moved to ``replaced/<stamp>/`` and the unpacked one moved in. Returns the restored
    directories.
    """
    source = archive_path(root, name)
    if not source.is_file():
        raise SnapshotError(f"There is no snapshot named {name}.")
    stamp = _checked(stamp)
    staging = root / f".restore-{stamp}"
    kept = root / REPLACED / stamp
    if staging.exists() or kept.exists():
        raise SnapshotError("A restore with this time stamp exists already. Try again.")
    try:
        with tarfile.open(source, "r:gz") as archive:
            directories = sorted(_top_level(archive))
            if not directories:
                raise SnapshotError("This snapshot is empty.")
            staging.mkdir()
            archive.extractall(staging, filter="data")
    except (tarfile.TarError, OSError) as error:
        raise SnapshotError(f"The snapshot cannot be read ({type(error).__name__}).") from None
    for directory in directories:
        current = root / directory
        if current.exists():
            kept.mkdir(parents=True, exist_ok=True)
            os.replace(current, kept / directory)
        os.replace(staging / directory, current)
    staging.rmdir()
    return directories


def names(root: Path) -> list[str]:
    """The snapshots that exist, oldest first."""
    folder = root / BACKUPS
    if not folder.is_dir():
        return []
    return sorted(path.name.removesuffix(SUFFIX) for path in folder.glob("*" + SUFFIX) if path.is_file())


def main(arguments: Sequence[str], root: Path = Path("/stack")) -> int:
    parser = argparse.ArgumentParser(prog="snapshot.py")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("create").add_argument("name")
    restoring = commands.add_parser("restore")
    restoring.add_argument("name")
    restoring.add_argument("--stamp", default=time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    commands.add_parser("list")
    options = parser.parse_args(arguments)
    try:
        if options.command == "create":
            target = create(root, options.name)
            result: dict[str, object] = {"snapshot": options.name, "bytes": target.stat().st_size}
        elif options.command == "restore":
            result = {"restored": restore(root, options.name, options.stamp), "stamp": options.stamp}
        else:
            result = {"snapshots": names(root)}
    except (SnapshotError, OSError) as error:
        message = str(error) if isinstance(error, SnapshotError) else type(error).__name__
        print(json.dumps({"error": message}), flush=True)
        return 1
    print(json.dumps(result), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
