"""What is known about the container that makes or restores a snapshot, once its command is gone.

Docker's engine runs that container, so it can go on after the command that asked for it gave up
or was ended, and it can even begin afterwards. The lock of :mod:`pebbo.homestack.lock` does not
reach it. Two things do:

- It works only with a permit, a file in the stack's folder that it takes before it touches the data
  (``container/snapshot.py``). Whoever wants to start a service takes an unused permit back first.
  Only one of the two can succeed: either the container began, or it never will.
- Once it began, Docker lists it until it has ended. The permit names the engine to ask.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from pebbo.homestack.container.snapshot import PERMIT, PERMIT_NAME, give_up, permit_details, taken_by

# Windows refuses to create a folder for a moment while one of the same name is being removed.
_ATTEMPTS = 25
_PAUSE = 0.2


@dataclass(frozen=True)
class Permit:
    """A permit that was neither used up nor taken back."""

    path: Path
    # Whether the container began. It removes the permit when it has finished.
    begun: bool
    work: str = ""
    endpoint: str = ""
    project: str = ""


def issue(directory: Path, work: str, endpoint: str, project: str) -> str:
    """Allow one container to work on the data. Returns the permit's name for its command line."""
    name = f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{secrets.token_hex(8)}"
    text = json.dumps({"work": work, "endpoint": endpoint, "project": project})
    descriptor = os.open(directory / (PERMIT + name), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    return name


def _paths(directory: Path) -> list[Path]:
    """The permits' files. None in a folder that does not exist yet."""
    try:
        names = sorted(path for path in directory.iterdir() if path.name.startswith(PERMIT))
        return [path for path in names if PERMIT_NAME.fullmatch(path.name.removeprefix(PERMIT))]
    except FileNotFoundError:
        return []


def left(directory: Path) -> list[Permit]:
    """The permits of snapshots and restores that did not finish, as far as anyone knows."""
    found = []
    for path in _paths(directory):
        begun = taken_by(path).exists()
        try:
            details = permit_details(path)
        except FileNotFoundError:
            continue  # Used up in this moment.
        except (OSError, ValueError):
            found.append(Permit(path, begun=True))
            continue
        found.append(Permit(path, begun, *details))
    return found


def withdraw(directory: Path) -> list[Permit]:
    """Take back every permit whose container has not begun. Returns those whose container has.

    Raises:
        OSError: A permit cannot be taken back, so its container may still begin.
    """
    for permit in left(directory):
        if permit.begun:
            continue
        path = permit.path
        for attempt in range(_ATTEMPTS):
            if attempt:
                time.sleep(_PAUSE)
            try:
                taken_by(path).mkdir(mode=0o700)
            except FileExistsError:
                break  # Its container began, or an earlier command was ended right here.
            except PermissionError:
                continue
            with contextlib.suppress(OSError):  # As long as the folder is there, nothing can begin.
                give_up(path)
            break
        else:
            raise PermissionError
    return left(directory)


def clear(permits: list[Permit]) -> None:
    """Remove the permits of containers that are known to have ended."""
    for permit in permits:
        with contextlib.suppress(OSError):
            give_up(permit.path)
