"""Snapshots of the home stack's data, taken while its services are stopped.

Runs in a container without any network. The stack directory is mounted at ``/stack``;
archives are kept in ``/stack/backups``. Nothing of the owner's is ever deleted: a restore
moves the current data to ``/stack/replaced`` first.

A snapshot holds Home Assistant's accounts and sign-ins. Archives and the folders around them
are created for their owner only (mode 0600 and 0700).

It works on the data only with a permit, a file in the stack directory. Docker may start this
container after the command that asked for it has ended. By then that permit may have been taken
back and the services may run again, so nothing is done without it.

    snapshot.py create NAME --permit PERMIT
    snapshot.py restore NAME --permit PERMIT [--stamp STAMP]
    snapshot.py list
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import json
import os
import re
import shutil
import stat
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
# This tool runs without the rest of Pebbo, so it has its own copy of the wait in ``pebbo.files``. It
# waits on every system: in the container a refusal of Windows cannot be told from any other.
# How long a snapshot waits for its name, and the folders to be moved, once for the restore and once
# for undoing it.
MOVE_SECONDS = 10.0
_MOVE_PAUSE = 0.1
SUFFIX = ".tar.gz"
_BINARY = getattr(os, "O_BINARY", 0)
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")
# A permit is the file ``.helper-<name>``. The folder ``.helper-<name>.taken`` decides who has it: this
# tool, or a command that takes it back. Creating a folder succeeds for one of them only, also on
# Windows, where two programs can rename or delete the same file at the same time and both succeed.
PERMIT = ".helper-"
PERMIT_NAME = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{16}")
TAKEN = ".taken"
# How often a permit is tried, and how long the tool waits in between: about five seconds.
_ATTEMPTS = 25
_PERMIT_PAUSE = 0.2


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


def permit_details(permit: Path) -> tuple[str, str, str]:
    """Refuse to use or delete a file on the strength of its name alone."""
    info = permit.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 8192:
        raise ValueError("Not a permit")
    note = json.loads(permit.read_text(encoding="utf-8"))
    if (
        not isinstance(note, dict)
        or set(note) != {"work", "endpoint", "project"}
        or not all(isinstance(value, str) for value in note.values())
    ):
        raise ValueError("Not a permit")
    return note["work"], note["endpoint"], note["project"]


def taken_by(permit: Path) -> Path:
    """The folder that decides about a permit."""
    return permit.with_name(permit.name + TAKEN)


def remove(permit: Path) -> None:
    """Remove a permit that this program decided about.

    The file goes first, and the folder stays if that fails: without the folder, a file that is
    still there could be used.
    """
    permit.unlink(missing_ok=True)
    taken_by(permit).rmdir()


def give_up(permit: Path) -> None:
    """Remove a permit, also while another program looks at it.

    Windows deletes no file that another program has open, such as one that asks for the status. That
    mostly lasts for a moment, so this waits for it. One that is still refused at the end raises.
    """
    for attempt in range(_ATTEMPTS):
        if attempt:
            time.sleep(_PERMIT_PAUSE)
        try:
            return remove(permit)
        except PermissionError:
            if attempt == _ATTEMPTS - 1:
                raise


def claim(root: Path, name: str) -> Path:
    """Use a permit. Succeeds only once, and not after somebody took it back."""
    gone = "This snapshot or restore was called off before it began. The data was not touched."
    if not PERMIT_NAME.fullmatch(name):
        raise SnapshotError(gone)
    permit = root / (PERMIT + name)
    for attempt in range(_ATTEMPTS):
        if attempt:
            time.sleep(_PERMIT_PAUSE)
        try:
            taken_by(permit).mkdir(mode=0o700)
        except FileExistsError:
            raise SnapshotError(gone) from None
        except PermissionError:
            continue  # Windows, while such a folder is being removed.
        # Only now: whoever took the permit back removed the file before the folder.
        try:
            permit_details(permit)
        except (OSError, ValueError):
            with contextlib.suppress(OSError):
                taken_by(permit).rmdir()
            raise SnapshotError(gone) from None
        else:
            return permit
    raise SnapshotError("The permit for this snapshot or restore cannot be used. The data was not touched.")


def archive_path(root: Path, name: str) -> Path:
    return root / BACKUPS / (_checked(name) + SUFFIX)


def _kept(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
    skipped = any(member.name == path or member.name.startswith(path + "/") for path in SKIPPED)
    return None if skipped else member


def has_pair(root: Path) -> bool:
    """Both service folders must be here, even when one is empty."""
    try:
        for directory in DATA_DIRECTORIES:
            folder = root / directory
            if not stat.S_ISDIR(folder.lstat().st_mode) or (os.name == "nt" and folder.is_junction()):
                return False
    except OSError:
        return False
    return True


def unfinished(root: Path) -> list[Path]:
    """A restore in progress or interrupted, even with both folders in place."""
    return sorted(path for path in root.iterdir() if path.match(".restore-*"))


def _require_source(root: Path) -> None:
    if not has_pair(root):
        raise SnapshotError("There is no data to snapshot until both service folders are present.")
    if unfinished(root):
        raise SnapshotError("A restore has not finished. Its data cannot be used for a snapshot.")


def create(root: Path, name: str) -> Path:
    """Archive the data directories. An existing snapshot is never overwritten."""
    target = archive_path(root, name)
    if target.exists():
        raise SnapshotError(f"The snapshot {name} exists already.")
    _require_source(root)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    partial = target.with_name("." + target.name + ".partial")
    try:
        # Private from the first byte, not only once it is complete.
        descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _BINARY, 0o600)
        with os.fdopen(descriptor, "wb") as file, tarfile.open(fileobj=file, mode="w:gz") as archive:
            for directory in DATA_DIRECTORIES:
                archive.add(root / directory, arcname=directory, filter=_kept)
        _require_source(root)
        os.chmod(partial, 0o600)
        try:
            move(partial, target, time.monotonic() + MOVE_SECONDS)
        except FileExistsError:
            raise SnapshotError(f"The snapshot {name} exists already.") from None
    finally:
        partial.unlink(missing_ok=True)
    return target


def _check_archive(archive: tarfile.TarFile) -> None:
    """Require the two directory entries written by both current and earlier versions."""
    folders = set()
    for member in archive:
        parts = PurePosixPath(member.name).parts
        if not parts or parts[0] not in DATA_DIRECTORIES or ".." in parts:
            raise SnapshotError("This archive is not a snapshot of the home stack.")
        if len(parts) == 1:
            if not member.isdir():
                raise SnapshotError("The snapshot must contain both service folders.")
            folders.add(parts[0])
    if folders != set(DATA_DIRECTORIES):
        raise SnapshotError("The snapshot must contain both service folders.")


def move(source: Path, target: Path, until: float) -> None:
    """Move a file or directory, and wait until the monotonic time ``until`` for whoever reads it.

    On a disk of Windows neither a file that another program has open, such as a virus scanner, nor
    a directory with such a file in it can be moved. That mostly lasts for a moment, right after the
    files were written. A refused move changes nothing. One that is still refused at the end raises.

    Something that is already in the target's place is not replaced: every attempt looks first, and
    raises ``FileExistsError``. The system itself would replace a file. So one that appears in the
    instant between that look and the move is lost. Only one command at a time works in the stack's
    folder, so none of Pebbo's own does that.
    """
    while True:
        if os.path.lexists(target):
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(target))
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if time.monotonic() >= until:
                raise
        time.sleep(_MOVE_PAUSE)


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
            _check_archive(archive)
            staging.mkdir(mode=0o700)
            archive.extractall(staging, filter="data")
            if not has_pair(staging):
                raise tarfile.ExtractError("Missing service folder")
    except (tarfile.TarError, OSError, EOFError, zlib.error) as error:
        # Only the half-unpacked copy made a moment ago. The data itself was not touched yet.
        shutil.rmtree(staging, ignore_errors=True)
        raise SnapshotError(f"The snapshot cannot be read ({type(error).__name__}).") from None
    moved: list[str] = []
    placed: list[str] = []
    until = time.monotonic() + MOVE_SECONDS
    try:
        (root / REPLACED).mkdir(mode=0o700, exist_ok=True)
        for directory in DATA_DIRECTORIES:
            if (root / directory).exists():
                kept.mkdir(mode=0o700, exist_ok=True)
                move(root / directory, kept / directory, until)
                moved.append(directory)
        for directory in DATA_DIRECTORIES:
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
    # Keep this attempt's marker until both folders are in place and all earlier copies are safe.
    if not has_pair(root):
        raise SnapshotError("The restore could not confirm both service folders.", intact=False)
    try:
        for leftover in unfinished(root):
            if leftover == staging:
                continue
            kept.mkdir(mode=0o700, exist_ok=True)
            move(leftover, kept / leftover.name.lstrip("."), until)
        staging.rmdir()
    except OSError as error:
        raise SnapshotError(f"The restore did not finish ({type(error).__name__}).", intact=False) from None
    return list(DATA_DIRECTORIES)


def names(root: Path) -> list[str]:
    """The snapshots that exist, oldest first."""
    folder = root / BACKUPS
    if not folder.is_dir():
        return []
    return sorted(path.name.removesuffix(SUFFIX) for path in folder.glob("*" + SUFFIX) if path.is_file())


def main(arguments: Sequence[str], root: Path = Path("/stack")) -> int:
    parser = argparse.ArgumentParser(prog="snapshot.py")
    commands = parser.add_subparsers(dest="command", required=True)
    creating, restoring = commands.add_parser("create"), commands.add_parser("restore")
    for working in (creating, restoring):
        working.add_argument("name")
        working.add_argument("--permit", required=True)
    restoring.add_argument("--stamp", default=time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    commands.add_parser("list")
    options = parser.parse_args(arguments)
    claimed: Path | None = None
    try:
        if options.command != "list":
            claimed = claim(root, options.permit)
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
    finally:
        # Last: from here on nothing touches the data. A tool that was killed leaves its permit.
        if claimed is not None:
            with contextlib.suppress(OSError):
                give_up(claimed)
    print(json.dumps(result), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
