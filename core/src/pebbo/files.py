"""Put a finished file or folder in its place, also while another program looks at it.

Windows neither replaces nor renames a file that another program has open, and moves no folder with
an open file in it. A virus scanner does that right after a file was written, mostly for a moment.
So a refused access is tried again there, for :data:`FILE_WAIT_SECONDS` at most. One that is still
refused at the end raises what the system said, and nothing was changed.

Other systems do not refuse for this reason. There a refusal is final and raised at once.

The wait blocks its thread. What runs in the core's event loop, or holds a lock that the loop needs,
passes ``FileWait(0)`` and does not wait.
"""

from __future__ import annotations

import errno
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

# The one limit. Some callers hold the write lock of the instance's database meanwhile, and a running
# core waits five seconds for that lock (the default of ``sqlite3``) before a change of its own fails.
FILE_WAIT_SECONDS = 4.0
_PAUSE = 0.1
# Whether a refused access can be another program that only looks at the file.
WAITS = sys.platform == "win32"


class FileWait:
    """How long one piece of work may still wait. Steps under one lock of the database share one.

    Only the waiting counts, not the work in between, such as copying a large database.
    """

    def __init__(self, seconds: float = FILE_WAIT_SECONDS) -> None:
        self._left = seconds

    def pause(self) -> bool:
        """Wait a moment. False, without waiting, if there is no time left or no reason to wait."""
        if not WAITS or self._left <= 0:
            return False
        since = time.monotonic()
        time.sleep(_PAUSE)
        self._left -= time.monotonic() - since
        return True


def retry(work: Callable[[], None], wait: FileWait | None = None) -> None:
    """Do something again while Windows refuses it. A refused attempt must not have changed anything."""
    wait = wait or FileWait()
    while True:
        try:
            return work()
        except PermissionError:
            if not wait.pause():
                raise


def replace(source: str | Path, target: Path, wait: FileWait | None = None) -> None:
    """Replace a file in one step, or give it its name if there is none.

    What another program writes to the target during the wait is not overwritten: the refusal is then
    final. Only a change in the instant between that look and the next attempt goes unnoticed.
    """
    wait = wait or FileWait()
    before = _written(target)
    while True:
        try:
            return os.replace(source, target)
        except PermissionError:
            if not wait.pause() or _written(target) != before:
                raise


def rename(source: str | Path, target: Path, wait: FileWait | None = None) -> None:
    """Rename a file or a folder. On Windows never over anything that is there.

    Elsewhere this is a plain rename, which can replace a file. Where that matters, use
    :func:`give_name`.
    """
    _name(lambda: os.rename(source, target), target, wait)


def give_name(source: str | Path, target: Path, wait: FileWait | None = None) -> None:
    """Give a finished file a name that nothing has yet. Outside Windows it keeps its first name too.

    Raises:
        FileExistsError: Something has that name. It was not touched, and nothing waited for it.
    """
    if sys.platform == "win32":
        _name(lambda: os.rename(source, target), target, wait)  # Fails on Windows if the target exists.
    else:
        _name(lambda: os.link(source, target), target, wait)  # A rename would silently replace it here.


def _name(work: Callable[[], None], target: Path, wait: FileWait | None) -> None:
    def attempt() -> None:
        try:
            work()
        except PermissionError:
            # Windows reports the open source first, also if the target exists. Waiting would not help.
            # This look only ends the wait early. That nothing is replaced is up to the system's call.
            if WAITS and os.path.lexists(target):
                raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(target)) from None
            raise

    retry(attempt, wait)


def _written(path: Path) -> tuple[int, int] | None:
    """What changes when a program writes to the file. ``None`` if it cannot be looked at."""
    try:
        info = path.stat()
    except OSError:
        return None
    return info.st_mtime_ns, info.st_size
