"""Process setup that must run before any third-party library is imported."""

from __future__ import annotations

import ntpath
import os
import sys
import sysconfig
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

if TYPE_CHECKING:
    import socket

# Hosts that serve model weights. They are allowed only while models are downloaded.
MODEL_HOSTS = ("huggingface.co", ".huggingface.co", ".hf.co")
SPEAKER_MODEL_HOSTS = ("github.com", ".githubusercontent.com")

# For one file. The speaker model has about 30 MB, and an hour is enough for it at 10 KB a second.
MOST_BYTES = 200 * 1024 * 1024
MOST_SECONDS = 3600.0
_MOST_REDIRECTS = 5
# How long a single step of it may bring nothing, such as a look-up, a connection or the next piece.
_SILENT_SECONDS = 120.0


def describe_hosts() -> str:
    """Every host the model download may contact, with ``*.`` for all subdomains."""
    hosts = (*MODEL_HOSTS, *SPEAKER_MODEL_HOSTS)
    return ", ".join(f"*{host}" if host.startswith(".") else host for host in hosts)


_PRIVACY_ENVIRONMENT = {
    # Some builds of ONNX Runtime send telemetry to Microsoft unless this is set. It does not reach
    # the events other Windows builds hand to Windows, see disable_onnxruntime_telemetry.
    "ORT_DISABLE_TELEMETRY": "1",
    # Hugging Face libraries report usage unless told not to.
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
    # The native Xet downloader opens its own connections, which the network guard cannot see.
    "HF_HUB_DISABLE_XET": "1",
    "DO_NOT_TRACK": "1",
    # Ollama clients and others honour this convention.
    "DISABLE_TELEMETRY": "1",
    # Loguru's default handler prints the values of variables next to a traceback.
    "LOGURU_DIAGNOSE": "0",
}


def prepare_environment(*, offline: bool = True) -> None:
    """Disable telemetry, select offline model loading and expose GPU libraries.

    Args:
        offline: Load models only from the local cache. ``pebbo download-models`` runs with
            ``offline=False`` to fetch them once.
    """
    for key, value in _PRIVACY_ENVIRONMENT.items():
        os.environ[key] = value
    if offline:
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
    else:
        os.environ.pop("HF_HUB_OFFLINE", None)
        os.environ.pop("TRANSFORMERS_OFFLINE", None)
    _expose_cuda_libraries()


def disable_onnxruntime_telemetry() -> None:
    """Switch off the events ONNX Runtime hands to Windows, which the environment variable does not.

    The library has to be loaded for this, so an event while it loads cannot be ruled out. The copy
    inside sherpa-onnx has no known switch.
    """
    try:
        import onnxruntime
    except ImportError:
        return
    onnxruntime.disable_telemetry_events()


# The handles of ``os.add_dll_directory``. Windows keeps a second entry when a directory is added again,
# and refuses any further one once the list is too long. So each directory is added once per process
# and stays until the process ends, because libraries are loaded at any time.
_dll_directories: dict[str, object] = {}


def _expose_cuda_libraries() -> None:
    """Make the CUDA libraries installed as Python wheels loadable on Windows.

    Changes this process and the environment its child processes inherit, nothing on the computer.
    Repeating it changes nothing. Without the ``gpu`` extra it does nothing.
    """
    if sys.platform != "win32":
        return
    # The environment Pebbo runs in, not whatever else is on sys.path (PYTHONPATH, for example).
    libraries = Path(sysconfig.get_path("platlib")) / "nvidia"
    directories = [str(path) for path in sorted(libraries.glob("*/bin")) if path.is_dir()]
    for directory in directories:
        key = _windows_path_key(directory)
        if key not in _dll_directories:
            _dll_directories[key] = os.add_dll_directory(directory)
    before = os.environ.get("PATH", "")
    after = _with_directories_first(directories, before)
    if after != before:
        os.environ["PATH"] = after


def _with_directories_first(directories: Sequence[str], search_path: str) -> str:
    """The Windows search path with each of ``directories`` once, in front of everything else.

    All other entries keep their order and spelling, including repeated, empty and missing ones.
    """
    # A directory with the separator in its name would be read as two other places.
    directories = [directory for directory in directories if ";" not in directory]
    if not directories:
        return search_path
    own = {_windows_path_key(directory) for directory in directories}
    others = search_path.split(";") if search_path else []
    return ";".join([*directories, *(entry for entry in others if _windows_path_key(entry) not in own)])


def _windows_path_key(entry: str) -> str:
    """The same text for every spelling of a directory: case, slashes, a slash at the end, quotes.

    Compares text only. Asking the file system could contact the server of a network path in PATH.
    """
    return ntpath.normcase(ntpath.normpath(entry.strip().strip('"')))


def download(url: str, target: Path, hosts: Sequence[str] = SPEAKER_MODEL_HOSTS) -> None:
    """Download a file to ``target``, atomically: the whole file is there afterwards, or none.

    Every address on the way, also after a redirect, must be ``https://`` at one of ``hosts``. No
    proxy is used. The file ends at a fixed size, and the time for it covers every step on the way
    (decision 207). Each attempt writes to a file of its own, so two at a time do not disturb each other.

    Raises:
        ValueError: An address on the way is not allowed.
        OSError, http.client.HTTPException: The file did not arrive, or not completely.
    """
    import secrets

    from pebbo import files

    _check_source(url, hosts)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f"{target.name}.{secrets.token_hex(8)}.part")
    file = partial.open("xb")  # Outside of the clean-up: what is there already belongs to another attempt.
    try:
        with file:
            _receive(url, file, hosts)
        files.replace(partial, target)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def _check_source(url: str, hosts: Sequence[str]) -> None:
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    host = parts.hostname or ""
    known = any(host == entry or (entry.startswith(".") and host.endswith(entry)) for entry in hosts)
    if parts.scheme != "https" or "@" in parts.netloc or not known:
        raise ValueError("Models are only downloaded over HTTPS and from the hosts named for it.")


def _left(until: float) -> float:
    """How long the next step of a download may take. Raises ``TimeoutError`` if its time is over."""
    import time

    rest = until - time.monotonic()
    if rest <= 0:
        raise TimeoutError("The download takes too long.")
    return min(_SILENT_SECONDS, rest)


def _look_up(host: str, port: int, until: float) -> list[Any]:
    """What the system finds for a name. Nobody can interrupt a resolver that does not answer, so its
    thread is one that neither the download nor the end of Pebbo waits for."""
    import socket
    from concurrent.futures import Future
    from contextvars import copy_context
    from threading import Thread

    found: Future[list[Any]] = Future()

    def ask() -> None:
        try:
            found.set_result(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except BaseException as error:
            found.set_exception(error)

    left = _left(until)
    Thread(target=copy_context().run, args=(ask,), name="look-up", daemon=True).start()
    try:
        return found.result(left)
    except TimeoutError:
        raise TimeoutError("Looking up the host of the download takes too long.") from None


def _connect(host: str, port: int, until: float) -> socket.socket:
    """Connect to a host as ``socket.create_connection`` does, but within the time of the download."""
    import socket

    failure = OSError("There is no address to connect to.")
    for family, kind, protocol, _name, address in _look_up(host, port, until):
        left = _left(until)
        connection = socket.socket(family, kind, protocol)
        try:
            connection.settimeout(left)
            connection.connect(address)
            connection.settimeout(_left(until))  # For the TLS handshake, which comes next.
        except OSError as error:
            connection.close()
            failure = error
        else:
            return connection
    raise failure


def _receive(url: str, file: BinaryIO, hosts: Sequence[str]) -> None:
    import time
    from functools import partial
    from http.client import HTTPSConnection
    from urllib.parse import urljoin, urlsplit

    from pebbo.local_http import TooLongError, _Response

    until = time.monotonic() + MOST_SECONDS
    for _ in range(_MOST_REDIRECTS + 1):
        _check_source(url, hosts)
        parts = urlsplit(url)
        # Unlike urllib it reads no proxy from the environment and follows no redirect by itself.
        connection = HTTPSConnection(parts.hostname or "", parts.port, timeout=_left(until))
        connection._create_connection = (  # type: ignore[attr-defined]
            lambda address, *_: _connect(address[0], address[1], until)
        )
        connection.response_class = partial(  # type: ignore[assignment]
            _Response, timeout=_SILENT_SECONDS, until=until, limit=MOST_BYTES
        )
        try:
            path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
            connection.connect()
            connection.sock.settimeout(_left(until))  # The TLS handshake took some of the time too.
            connection.request("GET", path, headers={"User-Agent": "Python-urllib"})
            with connection.getresponse() as response:
                if response.status in (301, 302, 303, 307, 308):
                    url = urljoin(url, response.getheader("Location") or "")
                    continue
                if response.status != 200:
                    raise OSError(f"The download answered with HTTP status {response.status}.")
                if response.length is None and not response.chunked:
                    raise OSError("The download does not say where it ends.")
                received = 0
                while piece := response.read1(1 << 16):
                    received += len(piece)
                    if received > MOST_BYTES:
                        raise TooLongError
                    file.write(piece)
                if response.length:
                    raise OSError("The download ended too early.")
                return
        finally:
            connection.close()
    raise OSError("The download was redirected too often.")
