"""Process setup that must run before any third-party library is imported."""

from __future__ import annotations

import ntpath
import os
import sys
import sysconfig
from collections.abc import Sequence
from pathlib import Path

# Hosts that serve model weights. They are allowed only while models are downloaded.
MODEL_HOSTS = ("huggingface.co", ".huggingface.co", ".hf.co")
SPEAKER_MODEL_HOSTS = ("github.com", ".githubusercontent.com")


def describe_hosts() -> str:
    """Every host the model download may contact, with ``*.`` for all subdomains."""
    hosts = (*MODEL_HOSTS, *SPEAKER_MODEL_HOSTS)
    return ", ".join(f"*{host}" if host.startswith(".") else host for host in hosts)


_PRIVACY_ENVIRONMENT = {
    # ONNX Runtime's official builds send telemetry to Microsoft unless this is set.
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
    """Switch off ONNX Runtime telemetry events in addition to the environment variable."""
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


def download(url: str, target: Path) -> None:
    """Download a file over HTTPS to ``target``, atomically."""
    import shutil
    import urllib.request

    from pebbo import files

    if not url.startswith("https://"):
        raise ValueError("Models are only downloaded over HTTPS.")
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(target.suffix + ".part")
    with urllib.request.urlopen(url, timeout=120) as response, partial.open("wb") as file:  # noqa: S310
        shutil.copyfileobj(response, file)
    files.replace(partial, target)
