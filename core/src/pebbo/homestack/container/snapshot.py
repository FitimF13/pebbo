"""Snapshots of the home stack's data, taken while its services are stopped.

Runs in a container without any network. The stack directory is mounted at ``/stack``;
archives are kept in ``/stack/backups``. Nothing of the owner's is ever deleted: a restore
moves the current data to ``/stack/replaced`` first.

A snapshot holds Home Assistant's accounts and sign-ins. Archives and the folders around them
are created for their owner only (mode 0600 and 0700).

    snapshot.py create NAME
    snapshot.py restore NAME [--stamp STAMP]
    snapshot.py list
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import sys
import tarfile
import time
import zlib
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

DATA_DIRECTORIES = ("homeassistant", "music-assistant")
# Music Assistant rebuilds its cache, so a snapshot leaves it out.
SKIPPED = ("music-assistant/.cache",)
BACKUPS = "backups"
REPLACED = "replaced"
# How long the folders wait to be moved, once for the restore and once for undoing it.
MOVE_SECONDS = 10.0
SUFFIX = ".tar.gz"
_BINARY = getattr(os, "O_BINARY", 0)
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")


class SnapshotError(Exception):
    """A snapshot cannot be made or restored. The message is safe to show.

    ``intact`` says whether the data is exactly as it was before the attempt.
    """

    def __init__(self, message: str, intact: bool = True) -> None:
        super().__init__(message)
        self.intact = intact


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
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    partial = target.with_name("." + target.name + ".partial")
    try:
        # Private from the first byte, not only once it is complete.
        descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _BINARY, 0o600)
        with os.fdopen(descriptor, "wb") as file, tarfile.open(fileobj=file, mode="w:gz") as archive:
            for directory in directories:
                archive.add(root / directory, arcname=directory, filter=_kept)
        os.chmod(partial, 0o600)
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


def move(source: Path, target: Path, until: float) -> None:
    """Move a directory, and wait until the monotonic time ``until`` for whoever still reads in it.

    On a disk of Windows a directory cannot be moved while another program, such as a virus
    scanner, has a file in it open. That mostly lasts for a moment, right after the files were
    written. A refused move changes nothing. One that is still refused at the end raises.
    """
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if time.monotonic() >= until:
                raise
        time.sleep(0.1)


def restore(root: Path, name: str, stamp: str) -> list[str]:
    """Put a snapshot in place of the current data.

    The archive is unpacked next to the data first, in ``.restore-<stamp>``. Only then is each
    current directory moved to ``replaced/<stamp>/`` and the unpacked one moved in. Returns the
    restored directories. ``.restore-<stamp>`` is gone afterwards, unless the restore neither
    finished nor could put everything back: as long as such a folder exists, the data may be
    incomplete.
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
            staging.mkdir(mode=0o700)
            archive.extractall(staging, filter="data")
    except (tarfile.TarError, OSError, EOFError, zlib.error) as error:
        # Only the half-unpacked copy made a moment ago. The data itself was not touched yet.
        shutil.rmtree(staging, ignore_errors=True)
        raise SnapshotError(f"The snapshot cannot be read ({type(error).__name__}).") from None
    moved: list[str] = []
    placed: list[str] = []
    until = time.monotonic() + MOVE_SECONDS
    try:
        (root / REPLACED).mkdir(mode=0o700, exist_ok=True)
        for directory in directories:
            if (root / directory).exists():
                kept.mkdir(mode=0o700, exist_ok=True)
                move(root / directory, kept / directory, until)
                moved.append(directory)
        for directory in directories:
            move(staging / directory, root / directory, until)
            placed.append(directory)
    except OSError as error:
        until = time.monotonic() + MOVE_SECONDS
        try:
            # Undo in reverse, so the stack is as it was before.
            for directory in placed:
                move(root / directory, staging / directory, until)
            for directory in moved:
                move(kept / directory, root / directory, until)
            outcome, intact = "The data is as it was.", True
        except OSError:
            outcome = f"Parts of the data are in {REPLACED}/{stamp} and .restore-{stamp}."
            intact = False
        else:
            shutil.rmtree(staging, ignore_errors=True)
            if staging.exists():
                outcome += f" The unpacked copy in .restore-{stamp} could not be deleted."
            with contextlib.suppress(OSError):
                kept.rmdir()
        raise SnapshotError(
            f"The snapshot could not be put in place ({type(error).__name__}). {outcome}", intact
        ) from None
    with contextlib.suppress(OSError):
        staging.rmdir()
    # What an earlier restore that did not finish left behind is kept as well, out of the way:
    # the data is complete again, and such a folder says that it may not be.
    for leftover in sorted(root.glob(".restore-*")):
        with contextlib.suppress(OSError):
            kept.mkdir(mode=0o700, exist_ok=True)
            move(leftover, kept / leftover.name.lstrip("."), until)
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
        if isinstance(error, SnapshotError):
            message, intact = str(error), error.intact
        else:
            # Unexpected. Making a snapshot only reads the data; a restore may have moved it.
            message, intact = type(error).__name__, options.command != "restore"
        print(json.dumps({"error": message, "intact": intact}), flush=True)
        return 1
    print(json.dumps(result), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
