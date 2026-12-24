"""Rules for a test run in several processes (``pytest -n 2``), see docs/development.md.

pytest-xdist passes a run in which a worker ended early if the tests it reported are green, for
example when a worker is lost after its last test. Here a run passes only if every worker ended
normally and every collected test finished exactly once. ``conftest.py`` brings these rules into
each run; the worker processes load that file themselves, with the network guard in it.
"""

from collections import Counter
from typing import Any

import pytest

MOST_WORKERS = 3


class Completeness:
    """Counts in the process that hands out the tests."""

    def __init__(self) -> None:
        self._collected: dict[str, Counter[str]] = {}
        self._finished: Counter[str] = Counter()
        self._lost: list[str] = []
        self._workers: list[Any] = []
        self._failure: str | None = None

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodeready(self, node: Any) -> None:
        self._workers.append(node)

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(self, node: Any, ids: list[str]) -> None:
        self._collected[node.gateway.id] = Counter(ids)

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node: Any, error: object | None) -> None:
        if error is not None:
            self._lost.append(node.gateway.id)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.when == "teardown":  # The last report of every test, also of a skipped one.
            self._finished[report.nodeid] += 1

    def problem(self) -> str | None:
        if self._lost:
            return f"worker lost: {', '.join(self._lost)}"
        collections = list(self._collected.values())
        if any(collection != collections[0] for collection in collections):
            return "the workers collected different tests"
        collected = collections[0] if collections else Counter[str]()
        if missing := collected - self._finished:
            return f"{missing.total()} collected tests did not finish"
        if repeated := self._finished - collected:
            return f"{repeated.total()} tests finished more often than collected"
        return self._failure

    # After pytest-xdist has ended its workers.
    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        for node in self._workers:
            gateway = node.gateway
            if gateway.id in self._lost:
                continue
            # execnet's process can succeed even when pytest inside it failed, and a process
            # can crash after reporting success. Check both results before accepting a pass.
            if gateway._io.popen.poll() != 0:
                self._lost.append(gateway.id)
            elif session.exitstatus == pytest.ExitCode.OK and (status := node.workeroutput["exitstatus"]):
                self._failure = f"worker {gateway.id} reported exit status {status}"
        if self.problem() and session.exitstatus in (
            pytest.ExitCode.OK,
            pytest.ExitCode.NO_TESTS_COLLECTED,
        ):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    def pytest_terminal_summary(self, terminalreporter: Any) -> None:
        if problem := self.problem():
            terminalreporter.write_sep("=", f"incomplete run, {problem}", red=True)


def pytest_configure(config: pytest.Config) -> None:
    workers = config.getoption("tx", None)
    if not workers or hasattr(config, "workerinput"):
        return
    if len(workers) > MOST_WORKERS:
        raise pytest.UsageError(f"At most {MOST_WORKERS} test processes, see docs/development.md.")
    if config.getoption("px", None) or any(worker != "popen" for worker in workers):
        raise pytest.UsageError("Test processes run on this computer only (use -n).")
    if config.getoption("dist") != "load":
        raise pytest.UsageError("Test processes share the tests, each runs once (use -n alone).")
    config.option.maxworkerrestart = "0"  # A lost worker fails the run and is never replaced.
    config.pluginmanager.register(Completeness(), "completeness")


def pytest_report_header(config: pytest.Config) -> str | None:
    if not config.pluginmanager.hasplugin("completeness"):
        return None
    return f"test processes: {len(config.getoption('tx'))}, each collected test must finish exactly once"
