"""A run in several processes keeps the guard and never passes with lost workers or tests."""

import shutil
import sqlite3
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import parallel
import pytest
from runner_process import pytest_in

TESTS = Path(__file__).parent

# Below the real guard, stand-ins take the place of the functions that connect. If the guard were
# missing in a worker, the test would reach them and fail, and still nothing would leave.
RULES = f"""
import atexit, os, socket, sys
from pathlib import Path
sys.path.insert(0, {str(TESTS)!r})
from parallel import pytest_configure, pytest_report_header
import pytest
import pytest_socket

def only_loopback(connect):
    def stand_in(owner, *arguments):
        host, port = arguments[-1][:2]
        # An event loop on Windows connects to itself when it starts.
        if host != "127.0.0.1" or port == 11434:
            raise AssertionError("the guard did not stop this connection")
        return connect(owner, *arguments)
    return stand_in

pytest_socket._true_connect = only_loopback(pytest_socket._true_connect)
socket.socket.connect = pytest_socket._true_connect
socket.socket.connect_ex = only_loopback(socket.socket.connect_ex)
if sys.platform == "win32":
    from asyncio.windows_events import IocpProactor
    IocpProactor.connect = only_loopback(IocpProactor.connect)
import importlib.util
spec = importlib.util.spec_from_file_location("guard", {str(TESTS / "conftest.py")!r})
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

# pytest does not turn an exception in atexit into a failed test. Record each successful
# refusal so the parent can check shutdown too, including in the controller.
def check_model_port(phase):
    with socket.socket() as client, pytest.raises(ConnectionRefusedError, match="Tests never reach"):
        client.connect(("127.0.0.1", 11434))
    with Path(os.environ.get("PYTEST_XDIST_WORKER", "controller")).open("a") as log:
        print(phase, file=log)

check_model_port("guard loaded")
"""
GUARD = (
    RULES
    + """
def pytest_sessionstart():
    check_model_port("start")

def pytest_runtest_logfinish():
    check_model_port("between")

def pytest_sessionfinish():
    check_model_port("finish")

atexit.register(check_model_port, "exit")
"""
)
GUARDED = """
import asyncio, os, socket
import pytest
from conftest import check_model_port
from pytest_socket import SocketConnectBlockedError

check_model_port("import")

async def connect(port):
    await asyncio.open_connection("192.0.2.1" if port == 443 else "127.0.0.1", port)

@pytest.mark.parametrize("number", range(2 * int(os.environ["PYTEST_XDIST_WORKER_COUNT"])))
def test_guard(number):
    check_model_port("call")
    with pytest.raises(SocketConnectBlockedError):
        socket.create_connection(("192.0.2.1", 443), timeout=1)
    with pytest.raises(SocketConnectBlockedError):
        asyncio.run(connect(443))
    with pytest.raises(ConnectionRefusedError, match="Tests never reach"):
        asyncio.run(connect(11434))
"""
NO_CALL = """
@pytest.hookimpl(wrapper=True)
def pytest_runtest_logreport(report):
    if report.nodeid.endswith("[7]") and report.when == "call" and "PYTEST_XDIST_WORKER" in os.environ:
        report.when = "setup"
    return (yield)
"""
SETUP = """
@pytest.fixture(autouse=True)
def prepare(request):
    if request.node.nodeid.endswith("[7]"):
        pytest.{action}("during setup")
"""
ENDS = "os.environ.get('PYTEST_XDIST_WORKER') == 'gw0' and os._exit(3)"
LOST = "if os.environ.get('PYTEST_XDIST_WORKER') == 'gw0': os._exit(3)"
# The Python process can exit cleanly even though pytest in it reported failure.
FAILED_SESSION = """
import pytest
@pytest.hookimpl(wrapper=True)
def pytest_runtestloop(session):
    result = yield
    if os.environ.get("PYTEST_XDIST_WORKER") == "gw0":
        pytest.exit("failed at the end", returncode=1)
    return result
"""
# Stand-ins for a report that never arrives and for one that arrives twice.
UNREPORTED = """
import pytest
@pytest.hookimpl(wrapper=True)
def pytest_runtest_logreport(report):
    if report.nodeid.endswith("[5]") and "PYTEST_XDIST_WORKER" in os.environ:
        report.when = "call"
    return (yield)
"""
REPEATED = """
import pytest
def pytest_sessionstart(session):
    session.config.pluginmanager.register(Twice(session.config))
class Twice:
    def __init__(self, config):
        self.config, self.again = config, "PYTEST_XDIST_WORKER" not in os.environ
    def pytest_runtest_logreport(self, report):
        if self.again and report.when == "teardown" and report.nodeid.endswith("[5]"):
            self.again = False
            self.config.hook.pytest_runtest_logreport(report=report)
"""
MANY = """
import os
import pytest

@pytest.mark.parametrize("number", range(8))
def test_number(number):
    {body}
"""


def run(folder: Path, conftest: str, tests: str, *arguments: str) -> tuple[int, str]:
    (folder / "conftest.py").write_text(conftest, "utf-8")
    (folder / "test_synthetic.py").write_text(tests, "utf-8")
    (folder / "pytest.ini").write_text("[pytest]\naddopts = --allow-hosts=127.0.0.1,::1\n", "utf-8")
    return pytest_in(folder, f"--basetemp={folder / 'temp'}", *arguments)


@pytest.mark.parametrize("workers", [2, 3])
def test_every_worker_has_the_guard(tmp_path: Path, workers: int) -> None:
    code, output = run(tmp_path, GUARD, GUARDED, "-n", str(workers))
    assert code == 0 and f"{2 * workers} passed" in output, output
    # Each worker gets an initial pair of tests. Only workers import the module.
    controller = (tmp_path / "controller").read_text().splitlines()
    assert controller == ["guard loaded", "start", *(["between"] * (2 * workers)), "finish", "exit"]
    for index in range(workers):
        phases = (tmp_path / f"gw{index}").read_text().splitlines()
        assert phases == [
            "guard loaded",
            "start",
            "import",
            "call",
            "between",
            "call",
            "between",
            "finish",
            "exit",
        ]


@pytest.mark.parametrize(
    ("conftest", "body", "expected"),
    [
        ("", "pass", "8 passed"),
        ("", "assert number != 5", "1 failed, 7 passed"),
        ("", "number == 7 and os._exit(3)", "crashed while running"),
        (LOST, "pass", "incomplete run, worker lost: gw0"),
        (f"def pytest_sessionfinish():\n    {LOST}", "pass", "incomplete run, worker lost: gw0"),
        (f"import atexit\natexit.register(lambda: {ENDS})", "pass", "incomplete run, worker lost: gw0"),
        (FAILED_SESSION, "pass", "worker gw0 reported exit status 1"),
        (UNREPORTED, "pass", "incomplete run, 1 collected tests did not finish"),
        (REPEATED, "pass", "incomplete run, 1 tests finished more often than collected"),
        (NO_CALL, "pass", "incomplete run, expected one result per collected test"),
        (SETUP.format(action="skip"), "pass", "7 passed, 1 skipped"),
        (SETUP.format(action="fail"), "pass", "7 passed, 1 error"),
    ],
    ids=[
        "passes",
        "failed test",
        "lost in the last test",
        "lost before the tests",
        "lost after the tests",
        "lost at the very end",
        "failed session",
        "no teardown",
        "two teardowns",
        "no call",
        "skipped during setup",
        "failed during setup",
    ],
)
def test_a_run_passes_only_if_it_is_complete(tmp_path: Path, conftest: str, body: str, expected: str) -> None:
    code, output = run(tmp_path, f"{RULES}\n{conftest}\n", MANY.format(body=body), "-n", "2")
    success = body == "pass" and conftest in ("", SETUP.format(action="skip"))
    assert (code == 0) == success and expected in output, output
    for process in ("controller", "gw0", "gw1"):
        assert (tmp_path / process).read_text().splitlines() == ["guard loaded"]
    if conftest in (SETUP.format(action="skip"), SETUP.format(action="fail")):
        assert "incomplete run" not in output, output


def test_workers_cannot_start_another_group(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("nested subprocess"))
    with pytest.raises(RuntimeError, match="another group"):
        pytest_in(tmp_path, "-n", "2")


def test_duplicate_ids_are_refused_before_dispatch(tmp_path: Path) -> None:
    code, output = run(
        tmp_path,
        RULES,
        "from pathlib import Path\ndef test_one(): Path('ran').touch()",
        "-n",
        "2",
        "--keep-duplicates",
        "test_synthetic.py",
        "test_synthetic.py",
    )
    assert code != 0 and "duplicate test ID" in output, output
    assert not (tmp_path / "ran").exists()


@pytest.mark.parametrize("arguments", [("--dist", "each", ".."), ("..",), ("tests",), ()])
def test_project_configuration_checks_paths_before_dispatch(
    tmp_path: Path, arguments: tuple[str, ...]
) -> None:
    # The parent of this miniature core is the test's own temporary directory.
    core = tmp_path / "core"
    tests = core / "tests"
    tests.mkdir(parents=True)
    shutil.copyfile(TESTS.parent / "pyproject.toml", core / "pyproject.toml")
    for name in ("parallel.py", "conftest.py", "ports.py"):
        shutil.copyfile(TESTS / name, tests / name)
    (tests / "test_one.py").write_text(
        "from pathlib import Path\ndef test_one(): Path('ran').touch()", "utf-8"
    )
    basetemp = f"--basetemp={tmp_path / 'temp'}"  # Next to core, not in the user's shared directory.
    code, output = pytest_in(core, basetemp, "-c", "pyproject.toml", "-n", "2", *arguments)
    if ".." in arguments:
        assert code == pytest.ExitCode.USAGE_ERROR and "test processes" in output.lower(), output
        assert "created:" not in output and not (core / "ran").exists()
    else:
        assert code == 0 and "1 passed" in output and "each collected test" in output, output


def test_timeout_releases_the_lock_of_a_workers_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Trigger the subprocess timeout once the worker's child owns the lock, without waiting a minute.
    communicate = subprocess.Popen.communicate

    def expire(process: subprocess.Popen[str], *args: Any, **kwargs: Any) -> Any:
        if kwargs.get("timeout") == 60:
            deadline = time.monotonic() + 20
            while not (tmp_path / "busy").exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            kwargs["timeout"] = 0
        return communicate(process, *args, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "communicate", expire)
    (tmp_path / "blocked.py").write_text(BLOCKED, "utf-8")
    with pytest.raises(subprocess.TimeoutExpired):
        run(tmp_path, RULES, WAIT_FOR_CHILD, "-n", "2")
    assert (tmp_path / "busy").exists() and not (tmp_path / "finished").exists()
    connection = sqlite3.connect(tmp_path / "lock.db", timeout=0)
    try:
        connection.execute("BEGIN EXCLUSIVE")
    finally:
        connection.close()


WAIT_FOR_CHILD = """
import subprocess, sys

def test_wait():
    subprocess.run([sys.executable, "blocked.py"], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
"""
BLOCKED = """
import conftest
from pathlib import Path
import sqlite3, threading

connection = sqlite3.connect("lock.db")
connection.execute("BEGIN EXCLUSIVE")
Path("busy").touch()
threading.Event().wait(10)
Path("finished").touch()
connection.close()
"""


def test_the_controller_waits_for_all_workers_to_exit(tmp_path: Path) -> None:
    # Collect the runner test first. xdist must still assign the right indices to the workers.
    (tmp_path / "test_parallel.py").write_text(
        """
import os
from pathlib import Path

def test_after_workers():
    assert "PYTEST_XDIST_WORKER" not in os.environ
    for worker in ("gw0", "gw1"):
        assert Path(worker).read_text().splitlines()[-1] == "exit"
""",
        "utf-8",
    )
    code, output = run(
        tmp_path,
        GUARD,
        MANY.format(body='assert "PYTEST_XDIST_WORKER" in os.environ'),
        "-n",
        "2",
        "test_parallel.py",
        "test_synthetic.py",
    )
    assert code == 0 and "9 passed" in output, output


@pytest.mark.parametrize("arguments", [("-n", "4"), ("-n", "2", "--dist", "each")])
def test_the_rules_apply_to_the_normal_command(arguments: tuple[str, ...]) -> None:
    # As in "pnpm check": in core/, without a path. It is refused before a worker starts.
    code, output = pytest_in(TESTS.parent, *arguments)
    assert code == pytest.ExitCode.USAGE_ERROR and "ERROR: " in output, output
    assert "test processes" in output.lower() and "gw0" not in output, output


@pytest.mark.parametrize(
    "options",
    [
        {"tx": ["popen"] * 4},
        {"tx": ["popen", "ssh=worker.invalid"]},
        {"tx": ["socket=worker.invalid:8888"]},
        {"tx": ["popen"], "px": ["ssh=worker.invalid"]},
        {"tx": ["popen"] * 2, "dist": "each"},
    ],
    ids=["four", "ssh", "socket", "proxy", "each"],
)
def test_other_ways_to_share_the_tests_are_refused(options: dict[str, Any]) -> None:
    # Only the decision is asked for. No process starts and nothing could connect.
    config = SimpleNamespace(getoption=lambda name, default=None: options.get(name, default))
    with pytest.raises(pytest.UsageError):
        parallel.pytest_configure(cast(pytest.Config, config))
