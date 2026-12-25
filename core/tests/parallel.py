"""Rules for a test run in several processes (``pytest -n 2``), see docs/development.md.

pytest-xdist passes a run in which a worker ended early if the tests it reported are green, for
example when a worker is lost after its last test. Here a run passes only if every worker ended
normally and every collected test finished exactly once. The project configuration loads
these rules before distribution. Each process loads the network guard from ``conftest.py``.
"""

from collections import Counter
from collections.abc import Generator, Sequence
from pathlib import Path
from typing import Any

import pytest
from xdist.scheduler import LoadScheduling  # type: ignore[import-untyped]

MOST_WORKERS = 3
# How long a worker may take to exit. xdist ends it after ten seconds, although a process that ran many
# tests can need longer to free its memory. One that hangs is still ended, and then the run fails.
EXIT_SECONDS = 60


def runs_workers(nodeid: str) -> bool:
    return Path(nodeid.partition("::")[0]).name == "test_parallel.py"


class RunnerLast:
    """Keep the full collection visible to pytest and preserve xdist's numeric indices."""

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        items.sort(key=lambda item: runs_workers(item.nodeid))


class ShareTests(LoadScheduling):  # type: ignore[misc]  # xdist has no py.typed marker.
    """Reserve the trailing tests that start workers for the controller."""

    def add_node_collection(
        self, node: Any, collection: Sequence[str], group_names: Sequence[str | None] | None = None
    ) -> None:
        shared = [name for name in collection if not runs_workers(name)]
        if shared != list(collection[: len(shared)]):
            raise pytest.UsageError("Tests that start workers must come last.")
        super().add_node_collection(node, shared)


class Completeness:
    """Counts in the process that hands out the tests."""

    def __init__(self) -> None:
        self._collected: dict[str, Counter[str]] = {}
        self._setup: Counter[str] = Counter()
        self._results: dict[str, list[str]] = {}
        self._finished: Counter[str] = Counter()
        self._lost: list[str] = []
        self._workers: list[Any] = []
        self._failure: str | None = None

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_make_scheduler(self, config: pytest.Config, log: Any) -> ShareTests:
        return ShareTests(config, log)

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodeready(self, node: Any) -> None:
        self._workers.append(node)

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(self, node: Any, ids: list[str]) -> None:
        collected = Counter(ids)
        for name, count in collected.items():
            if count > 1:
                raise pytest.UsageError(f"Cannot distribute duplicate test ID: {name}")
        self._collected[node.gateway.id] = collected

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node: Any, error: object | None) -> None:
        if error is not None:
            self._lost.append(node.gateway.id)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.when == "setup":
            self._setup[report.nodeid] += 1
        # A skip or error during setup takes the place of the call.
        if report.when == "call" or (report.when == "setup" and not report.passed):
            self._results.setdefault(report.nodeid, []).append(report.outcome)
        if report.when == "teardown":  # The last report of every test, also of a skipped one.
            self._finished[report.nodeid] += 1

    @pytest.hookimpl(wrapper=True)
    def pytest_runtestloop(self, session: pytest.Session) -> Generator[None, bool, bool]:
        # There is none with --collect-only, where xdist starts no workers.
        distribution = session.config.pluginmanager.get_plugin("dsession")
        if distribution is not None:
            distribution.nodemanager.EXIT_TIMEOUT = EXIT_SECONDS
        result = yield
        if self._lost or not self._collected:
            return result
        collected = next(iter(self._collected.values()))
        serial = [name for name in collected.elements() if runs_workers(name)]
        if not serial or any(ids != collected for ids in self._collected.values()):
            return result

        # xdist has received the last reports, but the processes may still be exiting.
        assert distribution is not None
        distribution.nodemanager.teardown_nodes()
        if any(node.gateway._io.popen.poll() != 0 for node in self._workers):
            return result
        session.perform_collect([str(session.config.rootpath / name) for name in serial])
        session.testscollected = collected.total()
        if Counter(item.nodeid for item in session.items) != Counter(serial):
            self._failure = "the controller collected different runner tests"
            return result
        for index, item in enumerate(session.items):
            following = session.items[index + 1] if index + 1 < len(session.items) else None
            item.config.hook.pytest_runtest_protocol(item=item, nextitem=following)
            if session.shouldfail or session.shouldstop:
                break
        return result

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
        if {name: len(results) for name, results in self._results.items()} != collected:
            return "expected one result per collected test"
        if self._setup != collected:
            return "expected one setup per collected test"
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
    if hasattr(config, "workerinput"):
        config.pluginmanager.register(RunnerLast())
        return
    workers = config.getoption("tx", None)
    if not workers:
        return
    if len(workers) > MOST_WORKERS:
        raise pytest.UsageError(f"At most {MOST_WORKERS} test processes, see docs/development.md.")
    if config.getoption("px", None) or any(worker != "popen" for worker in workers):
        raise pytest.UsageError("Test processes run on this computer only (use -n).")
    if config.getoption("dist") != "load":
        raise pytest.UsageError("Test processes share the tests, each runs once (use -n alone).")
    # The project loads this plugin with -p. Synthetic runner tests use their own guarded conftest.
    if config.pluginmanager.hasplugin("parallel"):
        tests = Path(__file__).parent
        if not config.pluginmanager.hasplugin(str(tests / "conftest.py")) or any(
            not Path(arg.partition("::")[0]).resolve().is_relative_to(tests) for arg in config.args
        ):
            raise pytest.UsageError("Test processes require the guarded tests directory.")
    config.option.maxworkerrestart = "0"  # A lost worker fails the run and is never replaced.
    config.pluginmanager.register(Completeness(), "completeness")


def pytest_report_header(config: pytest.Config) -> str | None:
    if not config.pluginmanager.hasplugin("completeness"):
        return None
    return f"test processes: {len(config.getoption('tx'))}, each collected test must finish exactly once"
