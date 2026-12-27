"""How Pebbo makes the CUDA libraries of the ``gpu`` extra loadable, on synthetic directories.

No library of CUDA is loaded. The rules for the search path are tested on every system, the rest on Windows.
"""

from __future__ import annotations

import os
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

from pebbo import runtime

BLAS = r"C:\Pebbo\site-packages\nvidia\cublas\bin"
DNN = r"C:\Pebbo\site-packages\nvidia\cudnn\bin"

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows searches PATH for libraries")


def test_own_directories_come_first_and_other_entries_stay_as_they_are() -> None:
    # Repeated, empty, quoted, missing and unusually written entries of other programs.
    others = r'C:\Windows;;D:\Tools\;d:\tools;"C:\With Space";C:\missing;%TOOLS%\bin;relative;D:\Tools\;'
    once = runtime._with_directories_first([BLAS, DNN], others)
    assert once == f"{BLAS};{DNN};{others}"
    assert runtime._with_directories_first([BLAS, DNN], once) == once


@pytest.mark.parametrize(
    "spelling",
    [
        BLAS,
        BLAS.upper(),
        BLAS + "\\",
        BLAS.replace("\\", "/"),
        f'"{BLAS}"',
        f" {BLAS} ",
        BLAS.replace(r"\cublas", r"\cudnn\..\cublas"),
    ],
)
def test_another_spelling_of_an_own_directory_is_the_same_entry(spelling: str) -> None:
    before = rf"C:\First;{spelling};C:\Second;{spelling}"
    assert runtime._with_directories_first([BLAS], before) == rf"{BLAS};C:\First;C:\Second"


def test_similar_directories_of_others_are_kept() -> None:
    others = rf"{BLAS}\x64;{BLAS}2;D:\Other\site-packages\nvidia\cublas\bin"
    assert runtime._with_directories_first([BLAS], others) == f"{BLAS};{others}"


def test_an_empty_search_path_gets_no_empty_entry() -> None:
    assert runtime._with_directories_first([BLAS], "") == BLAS


def test_without_libraries_the_search_path_is_unchanged() -> None:
    assert runtime._with_directories_first([], r"C:\B;;c:\b;") == r"C:\B;;c:\b;"


def test_a_directory_with_the_separator_in_its_name_is_not_split_into_other_places() -> None:
    odd = r"C:\Pebbo;relative\nvidia\cublas\bin"
    assert runtime._with_directories_first([odd], r"C:\Windows") == r"C:\Windows"
    assert runtime._with_directories_first([odd, DNN], r"C:\Windows") == rf"{DNN};C:\Windows"


@pytest.fixture
def added(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """An empty synthetic environment, and the directories Pebbo gives to Windows for it."""
    calls: list[str] = []

    class Handle:
        pass

    def add(directory: str) -> Handle:
        assert Path(directory).is_dir()
        calls.append(directory)
        return Handle()

    monkeypatch.setattr(sysconfig, "get_path", lambda *_args, **_options: str(tmp_path / "site-packages"))
    monkeypatch.setattr(os, "add_dll_directory", add, raising=False)
    monkeypatch.setattr(runtime, "_dll_directories", {})
    # Everything prepare_environment changes is restored after the test.
    for name in (*runtime._PRIVACY_ENVIRONMENT, "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    return calls


def _install(tmp_path: Path, *names: str) -> list[str]:
    directories = [tmp_path / "site-packages" / "nvidia" / name / "bin" for name in names]
    for directory in directories:
        directory.mkdir(parents=True)
    return [str(directory) for directory in directories]


@windows_only
def test_many_initialisations_leave_one_entry_each_and_a_child_process_starts(
    added: list[str], tmp_path: Path
) -> None:
    before = os.environ["PATH"]
    directories = _install(tmp_path, "cublas", "cuda_nvrtc", "cudnn")
    for _ in range(500):  # Failed within a few hundred when every call added its entries again.
        runtime.prepare_environment()

    assert os.environ["PATH"] == ";".join([*directories, before])
    assert added == directories
    # The handles are kept, so that nothing closes them while libraries may still be loaded.
    assert len(runtime._dll_directories) == 3
    child = subprocess.run(
        [sys.executable, "-I", "-c", "import os; print(os.environ['PATH'])"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONUTF8": "1"},
        timeout=60,
        check=True,
    )
    assert child.stdout.strip().startswith(";".join(directories))


@windows_only
def test_a_child_that_inherits_the_search_path_adds_nothing_to_it(
    added: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directories = _install(tmp_path, "cublas", "cudnn")
    runtime.prepare_environment()
    inherited = os.environ["PATH"]
    monkeypatch.setattr(runtime, "_dll_directories", {})  # As in a new process.
    runtime.prepare_environment()
    assert os.environ["PATH"] == inherited
    # The list of library directories is not inherited, so a new process does need its own.
    assert added == directories * 2


@windows_only
def test_a_library_installed_later_is_added(added: list[str], tmp_path: Path) -> None:
    before = os.environ["PATH"]
    dnn = _install(tmp_path, "cudnn")
    runtime.prepare_environment()
    blas = _install(tmp_path, "cublas")
    runtime.prepare_environment()
    assert os.environ["PATH"] == ";".join([*blas, *dnn, before])
    assert added == [*dnn, *blas]


@windows_only
def test_without_the_gpu_extra_nothing_changes(added: list[str], tmp_path: Path) -> None:
    before = os.environ["PATH"]
    runtime.prepare_environment()  # No site-packages directory at all.
    (tmp_path / "site-packages" / "nvidia" / "cublas").mkdir(parents=True)
    (tmp_path / "site-packages" / "nvidia" / "cublas" / "bin").write_text("not a directory")
    runtime.prepare_environment()
    assert os.environ["PATH"] == before
    assert added == []


@windows_only
def test_libraries_elsewhere_on_the_python_path_are_not_used(
    added: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = os.environ["PATH"]
    _install(tmp_path / "elsewhere", "cublas")
    monkeypatch.syspath_prepend(str(tmp_path / "elsewhere" / "site-packages"))
    runtime.prepare_environment()
    assert os.environ["PATH"] == before
    assert added == []


@pytest.mark.skipif(sys.platform == "win32", reason="Other systems find the libraries by themselves")
def test_other_systems_are_left_alone(added: list[str], tmp_path: Path) -> None:
    before = os.environ["PATH"]
    _install(tmp_path, "cublas")
    runtime.prepare_environment()
    assert os.environ["PATH"] == before
    assert added == []


FAKE_ONNX = """
import sys, types
import pytest_socket
pytest_socket.socket_allow_hosts(["127.0.0.1", "::1"])
import conftest
events = []
class Session:
    def __init__(self, *args, **kwargs): events.append("session")
fake = types.ModuleType("onnxruntime")
fake.InferenceSession = Session
def silence(): events.append("pipecat first" if "pipecat" in sys.modules else "off")
fake.disable_telemetry_events = silence
sys.modules["onnxruntime"] = fake
"""
# Everything that talks loads the first module, also a test. The program loads Pipecat with others before it,
# and ends here as soon as the events are off, before it opens its data.
PIPELINE = "import pebbo.voice.pipeline"
SERVE = """
def silence():
    events.append("pipecat first" if "pipecat" in sys.modules else "off")
    print(events)
    sys.exit()
fake.disable_telemetry_events = silence
from pebbo.__main__ import main
sys.exit(main(["serve"]))
"""


@pytest.mark.parametrize("start", [PIPELINE + "\nprint(events)", SERVE], ids=["pipeline", "serve"])
def test_the_events_of_onnx_runtime_are_off_before_pipecat_loads_it(start: str, tmp_path: Path) -> None:
    """A stand-in takes the library's place, and the process has the network guard of the tests."""
    tests = str(Path(__file__).parent)
    child = subprocess.run(  # noqa: S603
        [sys.executable, "-c", FAKE_ONNX + start],
        env={**os.environ, "PYTHONPATH": tests, "PEBBO_DATA_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert (child.returncode, child.stdout.strip()) == (0, "['off']"), child.stderr
