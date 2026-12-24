"""One lifecycle command at a time for each home stack, also across processes.

The lock is a small file next to the stack's folder. The operating system holds it, not a note in
the file: it ends by itself with the last process that has it open, however that process ended.
Every Docker command that a lifecycle command starts gets it as well. If Pebbo is ended while
``docker compose up`` still works, the next command therefore waits for that one too.

What Docker's engine goes on doing by itself is not covered, see :mod:`pebbo.homestack.helper`.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import stat
import sys
import time
from pathlib import Path

_PAUSE = 0.1
_COMMAND = re.compile(r"[a-z]{1,20}")
_SINCE = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC")


if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    # Windows ends a byte-range lock with the process that took it, whoever inherited the file. How a
    # file may be shared holds until the last inherited handle is closed, so that is the lock here:
    # only one program can have the file open for writing. Reading the note in it stays possible.
    _READ, _WRITE = 0x80000000, 0x40000000
    _SHARE_READ = 0x1
    _OPEN_EXISTING, _OPEN_ALWAYS = 3, 4
    _OPEN_REPARSE_POINT = 0x00200000
    _SHARING_VIOLATION = 32
    _INVALID = ctypes.c_void_p(-1).value
    _create_file = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
    _create_file.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _create_file.restype = wintypes.HANDLE

    def _open(path: Path, take: bool) -> int:
        """Open the file as its only writer, or just try whether there is one. Never waits."""
        access, how = (_READ | _WRITE, _OPEN_ALWAYS) if take else (_READ, _OPEN_EXISTING)
        handle = _create_file(str(path), access, _SHARE_READ, None, how, _OPEN_REPARSE_POINT, None)
        if handle is None or handle == _INVALID:
            code = ctypes.get_last_error()
            if code == _SHARING_VIOLATION:
                raise BlockingIOError
            raise ctypes.WinError(code)
        return msvcrt.open_osfhandle(handle, os.O_RDWR if take else os.O_RDONLY)

    def _passed_on(descriptor: int) -> int:
        handle = msvcrt.get_osfhandle(descriptor)
        os.set_handle_inheritable(handle, True)
        return handle

else:
    import fcntl

    def _open(path: Path, take: bool) -> int:
        """Open and lock the file, or just try whether it is locked. Never waits."""
        flags = os.O_RDWR | os.O_CREAT if take else os.O_RDONLY
        while True:
            descriptor = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            try:
                fcntl.flock(descriptor, (fcntl.LOCK_EX if take else fcntl.LOCK_SH) | fcntl.LOCK_NB)
                with contextlib.suppress(FileNotFoundError):
                    # Somebody may have put another file in this place since it was opened.
                    if os.path.samestat(os.fstat(descriptor), os.lstat(path)):
                        return descriptor
            except BaseException:
                os.close(descriptor)
                raise
            os.close(descriptor)

    def _passed_on(descriptor: int) -> int:
        return descriptor


class Busy(Exception):
    """Another command is at work on this home stack. Safe to show."""


def _safe_file(info: os.stat_result) -> bool:
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    )


def _ours(descriptor: int) -> None:
    """Only an empty lock or the exact note of an interrupted command may be overwritten."""
    info = os.fstat(descriptor)
    if not _safe_file(info):
        raise OSError("Unsafe lock file")
    if info.st_size:
        note = os.read(descriptor, 256)
        if len(note) != info.st_size or not _description(note):
            raise OSError("Unrecognised lock file")


class Lock:
    """The lock of one home stack, while a command holds it."""

    def __init__(self, descriptor: int, command: str) -> None:
        self._descriptor = descriptor
        # What a program started by this command needs to hold the lock as well: a file descriptor,
        # or on Windows a handle.
        self.keep = _passed_on(descriptor)
        since = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
        self._note(json.dumps({"pebbo": "home-stack", "command": command, "since": since}))

    def _note(self, text: str) -> None:
        """Say in the file who holds the lock. Only for messages: a full disk is no reason to stop."""
        with contextlib.suppress(OSError):
            if not _safe_file(os.fstat(self._descriptor)):
                return
            os.lseek(self._descriptor, 0, os.SEEK_SET)
            os.ftruncate(self._descriptor, 0)
            os.write(self._descriptor, text.encode())

    def release(self) -> None:
        self._note("")
        os.close(self._descriptor)


def path_for(directory: Path) -> Path:
    """The lock file of a stack directory, the same one whatever way leads to that directory.

    Next to the folder and not in it, because it is needed before the folder exists.
    """
    real = Path(os.path.realpath(directory))
    return real.with_name(real.name + ".lock")


def _description(data: bytes) -> str:
    try:
        note = json.loads(data)
        command, since = str(note["command"]), str(note["since"])
    except (ValueError, KeyError, TypeError):
        return ""
    if (
        note == {"pebbo": "home-stack", "command": command, "since": since}
        and _COMMAND.fullmatch(command)
        and _SINCE.fullmatch(since)
    ):
        return f"The command {command} has been at work on this home stack since {since}."
    return ""


def _described(path: Path) -> str:
    """Who holds a lock that is taken."""
    with contextlib.suppress(OSError):
        info = path.lstat()
        if _safe_file(info) and info.st_size <= 256 and (description := _description(path.read_bytes())):
            return description
    return "Another command, or a Docker command it started, is still at work on this home stack."


def acquire(path: Path, command: str, patience: float) -> Lock:
    """Take the lock, waiting up to ``patience`` seconds for whoever holds it.

    Raises:
        Busy: It is still taken.
        OSError: The file cannot be opened or locked, so nothing may be done.
    """
    until = time.monotonic() + patience
    while True:
        try:
            descriptor = _open(path, take=True)
        except BlockingIOError:
            if time.monotonic() >= until:
                raise Busy(_described(path)) from None
        else:
            try:
                _ours(descriptor)
                return Lock(descriptor, command)
            except BaseException:
                os.close(descriptor)
                raise
        time.sleep(_PAUSE)


def holder(path: Path) -> str:
    """Who is at work right now, as a sentence. Empty if nobody is. Creates and changes nothing."""
    try:
        descriptor = _open(path, take=False)
    except BlockingIOError:
        return _described(path)
    except FileNotFoundError:
        return ""
    try:
        _ours(descriptor)
    finally:
        os.close(descriptor)
    return ""
