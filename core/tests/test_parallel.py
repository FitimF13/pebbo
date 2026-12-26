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
from counting_resolver import BEYOND_THE_TEST_GUARD, CONNECTIONS, WAYS
from guard_phases import every_refusal
from runner_process import pytest_in

TESTS = Path(__file__).parent

LOAD_GUARD = f"""
import importlib.util
spec = importlib.util.spec_from_file_location("guard", {str(TESTS / "conftest.py")!r})
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
"""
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
{LOAD_GUARD}
# pytest does not turn an exception in atexit into a failed test. Record each successful
# refusal so the parent can check shutdown too.
def check_model_port(phase):
    with socket.socket() as client, pytest.raises(ConnectionRefusedError, match="Tests never reach"):
        client.connect(("127.0.0.1", 11434))
    with Path(os.environ.get("PYTEST_XDIST_WORKER", "controller")).open("a") as log:
        print(phase, file=log)

check_model_port("guard loaded")
"""
# The probe of the serial guard test, in the controller and in every worker.
PROBE = f"""
import os, sys
from pathlib import Path
sys.path.insert(0, {str(TESTS)!r})
import guard_phases, parallel
import pytest_socket
from parallel import pytest_report_header

process = os.environ.get("PYTEST_XDIST_WORKER", "controller")
guard_phases.install(Path(process).absolute())
# pytest-socket was loaded first here and has kept the real function.
pytest_socket._true_connect = guard_phases.unexpected
{LOAD_GUARD}
guard_phases.probe.check("guard loaded")

def pytest_configure(config):
    parallel.pytest_configure(config)
    config.pluginmanager.register(guard_phases.probe)
"""
PROBED = """
import os
import guard_phases
import pytest

guard_phases.probe.check("module import")

@pytest.mark.usefixtures("check_guard")
@pytest.mark.parametrize("number", range(2 * int(os.environ["PYTEST_XDIST_WORKER_COUNT"])))
def test_guard(number):
    guard_phases.probe.check("call")
"""
# Every connection is still refused. Only the note about one of them gets lost.
UNRECORDED = """
if process == "gw1":
    record = guard_phases.probe.record
    guard_phases.probe.record = lambda refused: record([line for line in refused if line != {line!r}])
"""
# A resolver that counts sits below the guards of every process.
NAMES = f"""
import sys
sys.path.insert(0, {str(TESTS)!r})
import pytest
from counting_resolver import Resolver, both_guards
resolver = Resolver()
resolver.install(pytest.MonkeyPatch())
{RULES}
def check_names(phase):
    process = os.environ.get("PYTEST_XDIST_WORKER", "controller")
    with Path(f"{{process}}.names").open("a") as log:
        for line in both_guards(resolver):
            print(f"{{phase}}: {{line}}", file=log)

def pytest_sessionstart():
    check_names("start")

@pytest.fixture(autouse=True)
def names():
    check_names("setup")
    yield
    check_names("teardown")

def pytest_sessionfinish():
    check_names("finish")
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


def missing_refusals(folder: Path, workers: int, conftest: str = "") -> dict[str, list[str]]:
    code, output = run(folder, f"{PROBE}\n{conftest}", PROBED, "-n", str(workers))
    assert code == 0 and f"{2 * workers} passed" in output, output
    # Each worker gets an initial pair of tests. Only workers import and collect the module.
    test = ["setup", "call", "teardown", "after teardown"]
    begin, end = ["guard loaded", "start"], ["finish", "unconfigure", "exit"]
    phases = {"controller": [*begin, *["after teardown"] * (2 * workers), *end]}
    for index in range(workers):
        phases[f"gw{index}"] = [*begin, "module import", "collection", *test, *test, *end]
    missing = {}
    for process, expected in phases.items():
        lines = (folder / process).read_text("utf-8").splitlines()
        wanted = every_refusal(expected)
        missing[process] = [line for line in dict.fromkeys(wanted) if lines.count(line) < wanted.count(line)]
        # Nothing else is in the report, and the phases came in this order.
        assert lines == [line for line in wanted if line not in missing[process]]
    return missing


@pytest.mark.parametrize("workers", [2, 3])
def test_every_worker_has_the_guard(tmp_path: Path, workers: int) -> None:
    missing = missing_refusals(tmp_path, workers)
    assert len(missing) == workers + 1 and not any(missing.values()), missing


def test_every_worker_asks_nobody_for_an_unknown_name(tmp_path: Path) -> None:
    code, output = run(tmp_path, NAMES, MANY.format(body="pass"), "-n", "3")
    assert code == 0 and "8 passed" in output, output

    ways, covered = len(WAYS), len(WAYS) - len(BEYOND_THE_TEST_GUARD)
    report = [
        f"test guard: names {covered} of {covered} refused, 0 asked",
        f"core guard: names {ways} of {ways} refused, 0 asked",
        f"core guard: connections {len(CONNECTIONS)} of {len(CONNECTIONS)} refused, 0 exceptions",
        f"empty and general entries: names {ways} of {ways} refused, 0 asked",
        "without a guard: 1 asked",
    ]
    tests = 0
    for process in ("controller", "gw0", "gw1", "gw2"):
        lines = (tmp_path / f"{process}.names").read_text("utf-8").splitlines()
        phases = [line.partition(": ")[0] for line in lines[:: len(report)]]
        assert lines == [f"{phase}: {line}" for phase in phases for line in report]
        own = phases.count("teardown")
        assert phases == ["start", *["setup", "teardown"] * own, "finish"]
        assert own >= 2 or process == "controller"
        tests += own
    assert tests == 8


@pytest.mark.parametrize("phase", ["collection", "exit"])
def test_one_missing_refusal_in_one_worker_is_noticed(tmp_path: Path, phase: str) -> None:
    line = f"{phase}: connect_ex 127.0.0.2:443"
    missing = missing_refusals(tmp_path, 2, UNRECORDED.format(line=line))
    assert missing == {"controller": [], "gw0": [], "gw1": [line]}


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
        f"{RULES}\natexit.register(check_model_port, 'exit')\n",
        MANY.format(body='assert "PYTEST_XDIST_WORKER" in os.environ'),
        "-n",
        "2",
        "test_parallel.py",
        "test_synthetic.py",
    )
    assert code == 0 and "9 passed" in output, output


def test_a_worker_may_take_its_time_to_exit(tmp_path: Path) -> None:
    """A process that ran many tests needs a while to free its memory. xdist's limit is one second here."""
    slowly = """
import time

from xdist.workermanage import NodeManager

NodeManager.EXIT_TIMEOUT = 1
if os.environ.get("PYTEST_XDIST_WORKER") == "gw0":
    atexit.register(time.sleep, 3)
"""
    code, output = run(tmp_path, f"{RULES}\n{slowly}", MANY.format(body="pass"), "-n", "2")
    assert code == 0 and "8 passed" in output and "incomplete run" not in output, output


def test_tests_can_be_listed_with_the_option_for_workers(tmp_path: Path) -> None:
    code, output = run(tmp_path, RULES, MANY.format(body="pass"), "-n", "2", "--collect-only")
    assert code == 0 and "8 tests collected" in output, output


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
