"""Fetch what Pebbo's body firmware is built from: xiaozhi-esp32 and its components.

    python fetch_firmware.py [folder]

This is the only step that needs the network, and it needs no ESP-IDF. It runs nothing of what
it loads. The result is kept only if all of it is what is pinned: the commit of xiaozhi-esp32,
and every file of every component by the checksums in xiaozhi/dependencies.lock
(component_files.py). Otherwise it is deleted. build_firmware.py builds from such a folder.

Contacted are github.com, by git, and components-file.espressif.com, the store of the ESP
component registry. Both only over https, without a proxy and without a login, and a redirect to another
server is refused.
"""

from __future__ import annotations

import argparse
import contextlib
import gzip
import http.client
import json
import os
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import IO, Any
from urllib.parse import urlsplit

import build_firmware
import component_files

REPOSITORY = "https://github.com/78/xiaozhi-esp32.git"
PROTOCOL = "https"
STORAGE = "https://components-file.espressif.com"

# For one file. The largest component has about 270 MB, unpacked.
ARCHIVE_BYTES = 400 * 2**20
UNPACKED_BYTES = 800 * 2**20
UNPACKED_FILES = 20_000
# What tarfile may read besides the content: for one entry, and for all of them.
HEADER_BYTES = 2**20
HEADERS_BYTES = 40 * 2**20
LIST_BYTES = 20 * 2**20
SECONDS = 1800
# For xiaozhi-esp32, which has about 6 MB.
SOURCES_BYTES = 200 * 2**20
SOURCES_SECONDS = 900
SILENT_SECONDS = 30
# How long to wait for programs to end and for files to become free.
PATIENCE = 10


class Refused(Exception):
    """What a server sent is not used."""


# -- one file from the registry ----------------------------------------------------------


def server(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    return parts.scheme, parts.netloc


class SameServer(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        if server(newurl) != server(STORAGE):
            raise Refused(f"it leads to another server: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def load(path: str, target: IO[bytes], limit: int) -> None:
    """Load a file of the registry's store, with a limit for its size and for the time."""
    if not isinstance(path, str) or not re.fullmatch(r"[\w.~%+/-]+", path, re.ASCII):
        raise Refused(f"not the path of a file: {path!r}")
    end = time.monotonic() + SECONDS
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), SameServer())
    with opener.open(f"{STORAGE}/{path}", timeout=SILENT_SECONDS) as answer:
        expected = answer.headers.get("Content-Length")
        size = 0
        while part := answer.read1(2**16):
            size += len(part)
            if size > limit:
                raise Refused(f"{path} is too large")
            if time.monotonic() > end:
                raise Refused(f"{path} takes too long")
            target.write(part)
    if expected is not None and size != int(expected):
        raise Refused(f"{path} ends after {size} of {expected} bytes")


# -- a component -------------------------------------------------------------------------


def place(name: str) -> PurePosixPath:
    """Where an entry of an archive belongs, or an error if that is not simply below the folder."""
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or re.search(r'[\\:*?"<>|\x00-\x1f]', name):
        raise Refused(f"its archive has an entry outside of it: {name!r}")
    return path


class Unzipped(gzip.GzipFile):
    """tarfile reads the extra headers of an entry whole, however long the archive says they are.

    Some versions of Python read them at once and others in pieces. So what counts is how much
    may still be read, and not how much is asked for in one go.
    """

    left = HEADER_BYTES

    def read(self, size: int | None = -1) -> bytes:
        if size is None or not 0 <= size <= self.left:
            raise Refused("its archive has a header that is too long")
        part = super().read(size)
        self.left -= len(part)
        return part


def unpack(archive: IO[bytes], folder: Path) -> None:
    """Unpack files and folders, and nothing else."""
    size = headers = number = 0
    with Unzipped(fileobj=archive) as unzipped, tarfile.open(fileobj=unzipped, mode="r:") as tar:
        while entry := tar.next():
            tar.members.clear()  # Each would keep its own copy of the headers for all entries.
            headers += HEADER_BYTES - unzipped.left
            unzipped.left = HEADER_BYTES
            if headers > HEADERS_BYTES:
                raise Refused("its archive has headers that are too long")
            if entry.size < 0:
                raise Refused(f"its archive has an entry with a size below zero: {entry.name!r}")
            path = folder / place(entry.name)
            size += entry.size
            if size > UNPACKED_BYTES:
                raise Refused("its archive is too large when unpacked")
            if number >= UNPACKED_FILES:
                raise Refused("its archive has too many files")
            number += 1
            if entry.isdir():
                path.mkdir(parents=True, exist_ok=True)
                continue
            content = tar.extractfile(entry) if entry.isreg() else None
            if content is None:
                raise Refused(f"its archive has an entry that is neither a file nor a folder: {entry.name!r}")
            path.parent.mkdir(parents=True, exist_ok=True)
            unzipped.left = entry.size
            with path.open("xb") as file:  # Not a second time.
                shutil.copyfileobj(content, file)
            unzipped.left = HEADER_BYTES


def fetch_component(name: str, locked: component_files.Locked, managed: Path) -> None:
    """The files of the locked version. Whether they are the right ones is checked afterwards."""
    with tempfile.TemporaryFile() as page:
        load(f"components/{name}.json", page, LIST_BYTES)
        page.seek(0)
        versions = json.load(page)["versions"]
    found = [version for version in versions if version["version"] == locked.version]
    if len(found) != 1 or found[0]["component_hash"] != locked.checksum:
        raise Refused(f"the registry has no version {locked.version} with the checksum in dependencies.lock")
    folder = managed / component_files.folder_name(name)
    folder.mkdir(parents=True)
    with tempfile.TemporaryFile() as archive:
        load(found[0]["url"], archive, ARCHIVE_BYTES)
        archive.seek(0)
        unpack(archive, folder)
    # Both are what the component manager puts there, and it wants to find them.
    with (folder / component_files.LIST).open("wb") as file:
        load(found[0]["checksums"], file, LIST_BYTES)
    (folder / component_files.STATED).write_text(locked.checksum, encoding="utf-8")


# -- xiaozhi-esp32 -----------------------------------------------------------------------


def git_environment() -> dict[str, str]:
    """Git without the settings of the owner and of the computer, and without their logins.

    Those could name a proxy or another server, switch the check of certificates off or hand out
    a password. Only where the known certificates are is taken over from the computer's settings,
    because git for Windows finds them only there.
    """
    settings = {"credential.helper": "", "gc.auto": "0", "maintenance.auto": "false"}
    for name, kind in (
        ("http.sslBackend", []),
        ("http.sslCAInfo", ["--type=path"]),
        ("http.sslCAPath", ["--type=path"]),
    ):
        found = subprocess.run(["git", "config", "--system", *kind, "--get", name], capture_output=True, text=True)
        if value := found.stdout.strip():
            settings[name] = value
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().endswith("_PROXY")
        and not name.upper().startswith("GIT_")
        and name.upper() not in ("SSH_ASKPASS", "XDG_CONFIG_HOME")
    }
    # Without a home, a file with passwords (.netrc) is not found either.
    env |= {"HOME": os.devnull, "USERPROFILE": os.devnull}
    env |= {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_COUNT": str(len(settings))}
    for number, (name, value) in enumerate(settings.items()):
        env |= {f"GIT_CONFIG_KEY_{number}": name, f"GIT_CONFIG_VALUE_{number}": value}
    return env | {"GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": PROTOCOL}


def run_git(command: list[str], source: Path, env: dict[str, str] | None = None) -> None:
    """Load the commit, with a limit for its size and for the time. Git itself has none."""
    print("$", " ".join(command), flush=True)
    end = time.monotonic() + SOURCES_SECONDS
    with Group(command, source, env) as group:
        while True:
            code = group.process.poll()
            if folder_bytes(source) > SOURCES_BYTES:
                raise Refused("it is too large")
            if time.monotonic() > end:
                raise Refused("it takes too long")
            if code is not None:
                break
            time.sleep(0.2)
    if code:
        raise Refused(f"git ended with {code}")


class Group:
    """A program with everything it starts. When it is left, all of them have ended, and nothing else."""

    # On Windows a job holds them. The program starts only after it is in the job: until then this waits.
    WAIT = (
        "import subprocess, sys\n"
        "if sys.stdin.buffer.read(1) != b'G': sys.exit(1)\n"
        "sys.exit(subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL))"
    )

    def __init__(self, command: list[str], folder: Path, env: dict[str, str] | None) -> None:
        self._job: Any = None
        if sys.platform != "win32":
            self.process = subprocess.Popen(
                command, cwd=folder, env=env, stdin=subprocess.DEVNULL, start_new_session=True
            )
            return
        import ctypes
        from ctypes import wintypes

        self._windows = windows = ctypes.WinDLL("kernel32", use_last_error=True)
        windows.CreateJobObjectW.restype = wintypes.HANDLE
        windows.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        windows.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        windows.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        windows.CloseHandle.argtypes = [wintypes.HANDLE]
        kind = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        windows.SetInformationJobObject.argtypes = kind
        windows.QueryInformationJobObject.argtypes = [*kind, wintypes.LPVOID]
        self._job = windows.CreateJobObjectW(None, None)
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION: its programs end when this one does.
        limits = ctypes.create_string_buffer(144 if sys.maxsize > 2**32 else 112)
        struct.pack_into("<I", limits, 16, 0x2000)
        if not self._job or not windows.SetInformationJobObject(self._job, 9, limits, len(limits)):
            raise Refused("Windows gives no job for git")
        # The program itself, not the starter in a virtual environment.
        python = getattr(sys, "_base_executable", None) or sys.executable
        self.process = subprocess.Popen(
            [python, "-I", "-S", "-c", self.WAIT, *command], cwd=folder, env=env, stdin=subprocess.PIPE
        )
        held = windows.AssignProcessToJobObject(self._job, int(self.process._handle))  # type: ignore[attr-defined]
        assert self.process.stdin
        with self.process.stdin as start:
            if held:
                start.write(b"G")
        if not held:
            self.process.wait()
            raise Refused("Windows does not take git into a job")

    def __enter__(self) -> Group:
        return self

    def __exit__(self, *_error: object) -> None:
        if self._job is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGKILL)
        else:
            self._windows.TerminateJobObject(self._job, 1)
            end = time.monotonic() + PATIENCE
            while self._running() and time.monotonic() < end:
                time.sleep(0.05)
            self._windows.CloseHandle(self._job)
        self.process.wait()

    def _running(self) -> int:
        import ctypes

        counts = ctypes.create_string_buffer(48)  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
        self._windows.QueryInformationJobObject(self._job, 1, counts, len(counts), None)
        return int(struct.unpack_from("<I", counts, 40)[0])


def folder_bytes(folder: Path) -> int:
    size = 0
    for place, _folders, files in os.walk(folder):
        for name in files:
            try:
                size += os.stat(os.path.join(place, name)).st_size
            except FileNotFoundError:  # Git has renamed it in the meantime.
                continue
    return size


# -- all of it ---------------------------------------------------------------------------


def step(what: str, work: Callable[[], object]) -> None:
    print(what, flush=True)
    try:
        work()
    except (
        Refused,
        OSError,  # Also what urllib raises for an address or an answer that says no.
        EOFError,
        http.client.HTTPException,
        subprocess.CalledProcessError,
        tarfile.TarError,
        RecursionError,  # tarfile, for an entry with hundreds of headers.
        zlib.error,
        KeyError,
        TypeError,
        ValueError,
    ) as error:
        raise SystemExit(f"{what} could not be fetched, nothing is kept: {error or type(error).__name__}") from error


def patiently(action: Callable[[], object]) -> None:
    """Windows refuses for a moment what another program, such as a virus scanner, still reads."""
    end = time.monotonic() + PATIENCE
    while True:
        try:
            action()
            return
        except OSError:
            if time.monotonic() > end:
                raise
            time.sleep(0.2)


def delete(folder: Path) -> None:
    def writable(function: Any, path: str, _error: Any) -> None:
        # Git writes its objects read-only, and Windows does not delete such files.
        if os.name != "nt" or function is not os.unlink:
            raise
        os.chmod(path, stat.S_IWRITE)
        os.unlink(path)

    if folder.exists():
        patiently(lambda: shutil.rmtree(folder, onerror=writable))


def fetch(folder: Path) -> None:
    """Put the checked sources into a new folder. It gets its name only when all of it is right."""
    if os.path.lexists(folder):
        raise SystemExit(f"{folder} exists already. Name another folder, or delete this one first.")
    folder.parent.mkdir(parents=True, exist_ok=True)
    partial = Path(tempfile.mkdtemp(prefix=f"{folder.name}.partial-", dir=folder.parent))
    try:
        step("xiaozhi-esp32", lambda: build_firmware.checkout(partial, REPOSITORY, git_environment(), run_git))
        lock = (build_firmware.OVERLAY / "dependencies.lock").read_text(encoding="utf-8")
        managed = partial / "xiaozhi" / "managed_components"
        for name, locked in component_files.read_lock(lock).items():
            step(name, lambda name=name, locked=locked: fetch_component(name, locked, managed))
        build_firmware.check_sources(partial)
        step("the folder", lambda: patiently(lambda: partial.rename(folder)))
    except BaseException:
        # Whatever stopped it is what the owner needs to read, also if this fails too.
        try:
            delete(partial)
        except OSError as error:
            print(f"Not used, but could not be deleted: {partial} ({error}). Delete it yourself.", file=sys.stderr)
        raise
    print(f"Fetched and checked: {folder}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path, nargs="?", default=build_firmware.HERE / "sources", help="a new folder")
    fetch(parser.parse_args().folder.resolve())


if __name__ == "__main__":
    main()
