"""Commands of the home stack that overlap, as independent processes on this computer.

Each command is a process of its own that uses the real ``UnreleasedStack``. Docker is the stand-in in
``home_engine.py``: programs of their own as well, which can be made to wait at a chosen point and go
on after the command that started them was killed. No container, image or engine is involved, and all
folders are synthetic.
"""

import contextlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from home_command import stack as home_stack

from pebbo.homestack import HomeStackError, helper, layout, lock
from pebbo.homestack import stack as stack_module
from pebbo.homestack.container import snapshot
from pebbo.homestack.stack import UnreleasedStack as HomeStack

BOTH = ("homeassistant", "music-assistant")
COMMAND = Path(__file__).with_name("home_command.py")
HANDS_OFF = "Do not move or delete anything in the home stack's folder until then."


def until(
    true: Callable[[], bool], what: str, seconds: float = 40.0, seen: Callable[[], str] = lambda: ""
) -> None:
    """Wait for something that another process does. A failure shows what ``seen`` found instead."""
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, f"Waited too long until {what}\n{seen()}"
        time.sleep(0.02)


class Home:
    """One synthetic installation, and the commands that work on it."""

    def __init__(self, engine: Path, data: Path, project: str) -> None:
        self.engine, self.data, self.project = engine, data, project
        self.directory = layout.stack_directory(data)
        self.started: list[subprocess.Popen[str]] = []

    def begin(
        self, command: str, *rest: str, patience: float = 0.0, tool_timeout: float = 60.0, who: str = ""
    ) -> subprocess.Popen[str]:
        settings = [str(self.engine), str(self.data), self.project, str(patience), str(tool_timeout)]
        process = subprocess.Popen(  # noqa: S603 - a script of these tests
            [sys.executable, str(COMMAND), *settings, command, *rest],
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env={**os.environ, "HOME_ENGINE_WHO": who or command},
        )
        self.started.append(process)
        return process

    def run(self, command: str, *rest: str, patience: float = 0.0, tool_timeout: float = 60.0) -> str:
        """Run a command to its end and return what it said."""
        return said(self.begin(command, *rest, patience=patience, tool_timeout=tool_timeout))

    @property
    def here(self) -> HomeStack:
        """The same installation, used from this process."""
        return home_stack(self.engine, self.project)

    def hold(self, point: str) -> Path:
        gate = self.engine / f"hold-{point}"
        gate.touch()
        return gate

    def _ask(self, question: str, *values: str) -> list[Any]:
        connection = sqlite3.connect(self.engine / "engine.db", timeout=30)
        try:
            return connection.execute(question, values).fetchall()
        except sqlite3.OperationalError:  # Nothing was started yet.
            return []
        finally:
            connection.close()

    def log(self) -> list[str]:
        return [what for (what,) in self._ask("SELECT what FROM log ORDER BY id")]

    def order(self) -> list[str]:
        """Whose Docker commands ran, one entry for each uninterrupted series."""
        found: list[str] = []
        for (who,) in self._ask("SELECT who FROM log WHERE what LIKE 'client %' ORDER BY id"):
            if found[-1:] != [who]:
                found.append(who)
        return found

    def client(self, who: str) -> int:
        """The process of the latest Docker command."""
        return int(self._ask("SELECT pid FROM log WHERE who = ? ORDER BY id DESC LIMIT 1", who)[0][0])

    def states(self) -> list[str]:
        found: dict[str, str] = dict(
            self._ask("SELECT name, state FROM containers WHERE project = ?", self.project)
        )
        return [found[name] for name in BOTH]

    def reached(self, point: str) -> None:
        until(lambda: f"waits at {point}" in self.log(), f"something waits at {point}", seen=self.seen)

    def permits(self) -> list[bool]:
        return [permit.begun for permit in helper.left(self.directory)]

    def ended(self, since: int) -> list[int]:
        """How the snapshot containers ended that did so after the log had ``since`` entries."""
        return [int(what.split()[1]) for what in self.log()[since:] if what.startswith("ended ")]

    def checked(self) -> dict[str, tuple[str, str, str]]:
        return {check.id: (check.status, check.message, check.fix) for check in self.here.check(self.data)}

    def seen(self) -> str:
        """What a failure has to show: the end of the engine's log, what the snapshot containers
        answered, the containers, the permits and the folder."""
        rows = self._ask("SELECT id, who, pid, what FROM log ORDER BY id DESC LIMIT 40")
        found = [f"  {number} {who or '-'} ({pid}): {what}" for number, who, pid, what in reversed(rows)]
        for answer in sorted(self.engine.glob("answer-*")):
            found.append(f"  {answer.name}: {answer.read_text(encoding='utf-8', errors='replace').strip()}")
        containers = self._ask("SELECT name, state FROM containers WHERE project = ?", self.project)
        try:
            permits = [f"{permit.path.name} begun={permit.begun}" for permit in helper.left(self.directory)]
            entries = sorted(path.name for path in self.directory.iterdir())
        except OSError as error:
            permits, entries = [type(error).__name__], []
        return "\n".join(
            [
                "The end of the engine's log and the answers of the snapshot containers:",
                *found,
                f"Containers: {dict(containers)}",
                f"Permits: {permits}",
                f"In the folder: {entries}",
                f"Snapshots: {self.here.snapshots(self.data)}",
                f"At work: {lock.holder(lock.path_for(self.directory))!r}",
            ]
        )


def said(process: subprocess.Popen[str]) -> str:
    output, _ = process.communicate(timeout=60)
    return output.strip()


def end(process: subprocess.Popen[str]) -> None:
    """Kill a command the hard way, so nothing of its own cleaning up runs."""
    process.kill()
    process.wait(timeout=30)


@pytest.fixture(autouse=True)
def _no_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stack_module, "responds", lambda port, path, timeout=5.0: False)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Path]:
    folder = tmp_path / "engine"
    folder.mkdir()
    yield folder
    for gate in folder.glob("hold-*"):  # Whatever still waits ends by itself.
        gate.unlink()


@pytest.fixture
def make(engine: Path, tmp_path: Path) -> Iterator[Callable[[str], Home]]:
    homes: list[Home] = []

    def build(name: str) -> Home:
        home = Home(engine, tmp_path / name, f"synthetic-{name}")
        homes.append(home)
        home.here.install(home.data)
        return home

    yield build
    for process in [process for home in homes for process in home.started]:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=30)


@pytest.fixture
def home(make: Callable[[str], Home]) -> Home:
    return make("one")


# --- taking turns ---


def test_commands_of_independent_processes_take_turns(home: Home) -> None:
    names = ["install", "start", "restart", "snapshot", "start", "restart"]
    before = len(home.order())
    waiting = [home.begin(name, patience=60, who=f"{name}-{i}") for i, name in enumerate(names)]
    answers = [said(process) for process in waiting]

    assert [process.returncode for process in waiting] == [0] * len(names), answers
    # No Docker command of one of them ran between two of another.
    order = home.order()[before:]
    assert sorted(order) == sorted(f"{name}-{i}" for i, name in enumerate(names))
    assert "OVERLAP" not in home.log() and home.states() == ["running"] * 2
    assert home.here.snapshots(home.data) == [answers[3]] and home.permits() == []
    assert (home.data / "home-stack.lock").read_bytes() == b""


@pytest.mark.parametrize("command", ["install", "start", "stop", "restart", "snapshot", "restore"])
def test_a_command_that_waited_long_enough_does_nothing_and_says_for_whom(home: Home, command: str) -> None:
    gate = home.hold("up")
    first = home.begin("start", who="first")
    home.reached("up")
    began = time.monotonic()
    rest = ["synthetic"] if command == "restore" else []

    answer = home.run(command, *rest, patience=0.4)

    assert time.monotonic() - began >= 0.4
    assert answer.startswith("Error: The command start has been at work on this home stack since 20")
    assert f"Nothing was done for {command}. Wait until it has ended, then try again." in answer
    assert answer.endswith("or stop them in Docker.") == (command == "stop")
    assert command == "start" or command not in home.order()  # Not one Docker command of its own.
    gate.unlink()
    assert said(first) == "done"
    assert home.run("start") == "done"


def test_an_unrelated_installation_goes_on_meanwhile(make: Callable[[str], Home]) -> None:
    one, two = make("one"), make("two")
    gate = one.hold("work")
    snapshot_of_one = one.begin("snapshot")
    one.reached("work")
    for command in ("stop", "start", "restart"):
        assert two.run(command) == "done"
    assert one.states() == ["exited"] * 2 and two.states() == ["running"] * 2
    assert "Nothing was done for start." in one.run("start")
    gate.unlink()
    assert said(snapshot_of_one).endswith("-manual") and one.states() == ["running"] * 2


def test_another_project_cannot_use_the_same_data(home: Home) -> None:
    name = home.here.snapshot(home.data)
    other = home_stack(home.engine, "different")
    previous = home.log()
    for action in (
        other.snapshot,
        lambda data: other.restore(data, name),
        other.install,
        other.start,
        other.stop,
        other.restart,
        other.status,
    ):
        with pytest.raises(HomeStackError, match="project name"):
            action(home.data)
    assert "project name" in other.plan(home.data)[0]
    assert any("project name" in check.message for check in other.check(home.data))
    assert home.log() == previous and home.states() == ["running"] * 2
    (home.directory / "compose.yaml").unlink()
    with pytest.raises(HomeStackError, match="project name"):
        other.install(home.data)


def test_an_older_installation_keeps_its_project_and_refuses_an_unknown_one(home: Home) -> None:
    other = home_stack(home.engine, "different")
    marker = home.directory / ".pebbo-project"
    marker.unlink()
    with pytest.raises(HomeStackError, match="different project name"):
        other.snapshot(home.data)
    compose = home.directory / "compose.yaml"
    original = compose.read_bytes()
    compose.write_bytes(b"broken")
    with pytest.raises(HomeStackError, match="cannot be read"):
        other.install(home.data)
    compose.write_bytes(original)
    home.here.install(home.data)
    assert marker.read_text(encoding="utf-8").strip() == home.project
    marker.write_text("different\n", encoding="utf-8")
    with pytest.raises(HomeStackError, match="project name"):
        other.snapshot(home.data)


@pytest.mark.parametrize("marker", ["project", "engine", "permit"])
def test_a_killed_writer_leaves_no_partial_marker(engine: Path, tmp_path: Path, marker: str) -> None:
    data = tmp_path / "data"
    directory = layout.stack_directory(data)
    stack = home_stack(engine, "synthetic")
    if marker == "permit":
        stack.install(data)
    # Exit without running any cleanup at the point the bytes still have to be committed.
    script = """
import os, sys
from pathlib import Path
from home_command import stack
from pebbo import netguard
netguard.install()
engine, data, marker = sys.argv[1:]
def interrupt(fd):
    if marker == 'permit':
        os._exit(42)
    os.lseek(fd, 0, os.SEEK_SET)
    content = os.read(fd, 8192)
    if (marker == 'project' and content.strip() == b'synthetic'
            or marker == 'engine' and b'synthetic-engine' in content):
        os._exit(42)
os.fsync = interrupt
home = stack(Path(engine), 'synthetic')
if marker == 'permit':
    home.snapshot(Path(data))
else:
    home.install(Path(data))
"""
    result = subprocess.run(  # noqa: S603 - a local script with the stand-in engine
        [sys.executable, "-c", script, str(engine), str(data), marker],
        cwd=COMMAND.parent,
        check=False,
        timeout=60,
    )
    assert result.returncode == 42
    if marker == "permit":
        assert not helper.left(directory)
        assert stack.snapshot(data).endswith("-manual")
    else:
        assert not (directory / (".pebbo-" + marker)).exists()
        stack.install(data)
        assert (directory / (".pebbo-" + marker)).is_file()


def test_the_threads_of_one_process_take_turns_too(home: Home) -> None:
    gate = home.hold("up")
    first = threading.Thread(target=home.here.start, args=(home.data,))
    first.start()
    home.reached("up")
    with pytest.raises(HomeStackError, match="The command start has been at work"):
        home.here.stop(home.data)
    gate.unlink()
    first.join(timeout=60)
    home.here.stop(home.data)
    assert home.states() == ["exited"] * 2


def test_a_command_that_fails_leaves_the_stack_to_the_next(home: Home) -> None:
    assert home.run("restore", "missing") == "Error: There is no snapshot named missing."
    assert home.run("stop") == "done"


# --- a command that is ended ---


def test_the_docker_command_of_a_killed_command_keeps_the_others_out(home: Home) -> None:
    # Otherwise a snapshot could begin, and the services start in the middle of it.
    home.here.stop(home.data)
    gate = home.hold("up")
    first = home.begin("start", who="first")
    home.reached("up")
    end(first)

    for command in ("snapshot", "start", "stop"):
        assert f"Nothing was done for {command}." in home.run(command)
    assert "home_stack_work" in home.checked()
    gate.unlink()
    assert home.run("snapshot", patience=30).endswith("-manual")
    assert "OVERLAP" not in home.log() and home.states() == ["running"] * 2


def test_a_killed_command_that_started_nothing_leaves_no_lock(home: Home) -> None:
    script = (
        "import sys, time\nfrom pathlib import Path\nfrom pebbo.homestack import lock\n"
        "held = lock.acquire(Path(sys.argv[1]), 'start', 0)\nprint('held', flush=True)\ntime.sleep(60)\n"
    )
    path = lock.path_for(home.directory)
    process = subprocess.Popen(  # noqa: S603 - this interpreter
        [sys.executable, "-c", script, str(path)], stdout=subprocess.PIPE, text=True
    )
    home.started.append(process)
    assert process.stdout is not None and process.stdout.readline() == "held\n"
    assert home.here.at_work(home.data).startswith("The command start has been at work")
    end(process)
    until(lambda: not home.here.at_work(home.data), "the lock is free", seen=home.seen)
    assert path.read_bytes() != b""  # The note stays, but it does not count.
    assert home.run("stop") == "done"


def killed_with_its_client(home: Home, point: str, command: str, *rest: str) -> Path:
    """End a command and its Docker client while the container it asked for is at ``point``."""
    gate = home.hold(point)
    process = home.begin(command, *rest, who="killed")
    home.reached(point)
    end(process)
    # It still runs and waits for the container.
    with contextlib.suppress(OSError):
        os.kill(home.client("killed"), signal.SIGTERM)
    until(lambda: not home.here.at_work(home.data), "nothing holds the lock", seen=home.seen)
    return gate


@pytest.mark.parametrize(
    ("command", "point"), [("snapshot", "work"), ("restore", "work"), ("restore", "swap")]
)
def test_nothing_starts_while_the_container_of_a_killed_command_works(
    home: Home, command: str, point: str
) -> None:
    notes = home.directory / "homeassistant" / "notes.yaml"
    notes.write_text("before\n", encoding="utf-8")
    name = home.here.snapshot(home.data)
    notes.write_text("after\n", encoding="utf-8")
    gate = killed_with_its_client(home, point, command, *([name] if command == "restore" else []))
    assert home.permits() == [True] and home.states() == ["exited"] * 2
    assert any(service.name == "snapshot" and not service.ended for service in home.here.status(home.data))

    for other in (("start",), ("restart",), ("install",), ("snapshot",), ("restore", name)):
        answer = home.run(*other)
        assert "A snapshot or a restore still runs in Docker." in answer and HANDS_OFF in answer
        assert ".restore-" not in answer
    # Reading says the same, and nobody is told to move a folder the container still needs.
    checks = home.checked()
    assert checks["home_stack_work"][0] == "warning" and HANDS_OFF in checks["home_stack_work"][2]
    assert checks["home_stack_services"][2] == checks["home_stack_work"][2]
    assert ("home_stack_data" in checks) == (point == "swap")
    assert not any("move every folder" in fix for _, _, fix in checks.values())
    assert home.here.plan(home.data)[0].startswith("Make sure that an interrupted snapshot or restore")

    entries = len(home.log())
    gate.unlink()
    until(
        lambda: home.ended(entries) != [] and home.permits() == [], "the container has ended", seen=home.seen
    )
    assert home.ended(entries) == [0], home.seen()  # It did its work, and did not merely go away.
    until(lambda: "home_stack_work" not in home.checked(), "nothing is at work", seen=home.seen)
    assert home.run("start") == "done"
    assert "OVERLAP" not in home.log() and home.states() == ["running"] * 2
    assert notes.read_text(encoding="utf-8") == ("before\n" if command == "restore" else "after\n")
    assert len(home.here.snapshots(home.data)) == (1 if command == "restore" else 2)


def test_snapshots_one_after_the_other_get_names_of_their_own_on_any_computer(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The stand-ins are so fast that several snapshots fit into one second of the computer's clock,
    # and then the second one is refused. Whether that happens must not depend on the computer.
    second = time.gmtime(1_800_000_000)
    monkeypatch.setattr(time, "gmtime", lambda *given: second)
    names = [home.here.snapshot(home.data), home.here.snapshot(home.data), home.run("snapshot")]
    assert len(set(names)) == 3 and home.here.snapshots(home.data) == names


def test_a_killed_command_whose_snapshot_is_refused_leaves_the_stack_free(home: Home) -> None:
    # A second snapshot in the same second of the clock: the name is taken, and nothing is overwritten.
    name = home.here.snapshot(home.data)
    archive = snapshot.archive_path(home.directory, name)
    made = archive.read_bytes()
    (home.directory / "homeassistant" / "notes.yaml").write_text("after\n", encoding="utf-8")
    clock = home.hold("clock")
    gate = killed_with_its_client(home, "work", "snapshot")
    assert home.permits() == [True] and home.states() == ["exited"] * 2

    entries = len(home.log())
    gate.unlink()
    until(
        lambda: home.ended(entries) != [] and home.permits() == [], "the container has ended", seen=home.seen
    )
    assert home.ended(entries) == [1], home.seen()
    # Nobody was there to hear it. Nothing is left that keeps the next command out.
    until(lambda: "home_stack_work" not in home.checked(), "nothing is at work", seen=home.seen)
    assert home.run("start") == "done" and home.states() == ["running"] * 2
    # A command that is not killed says why, and starts again what it stopped.
    assert home.run("snapshot") == f"Error: The snapshot {name} exists already."
    assert home.states() == ["running"] * 2 and home.permits() == [] and "OVERLAP" not in home.log()
    assert home.here.snapshots(home.data) == [name] and archive.read_bytes() == made
    clock.unlink()
    assert home.run("snapshot") not in ("", name) and len(home.here.snapshots(home.data)) == 2


@pytest.mark.parametrize("command", ["snapshot", "restore"])
def test_a_container_that_begins_too_late_does_nothing(home: Home, command: str) -> None:
    notes = home.directory / "homeassistant" / "notes.yaml"
    name = home.here.snapshot(home.data)
    notes.write_text("after\n", encoding="utf-8")
    gate = killed_with_its_client(home, "begin", command, *([name] if command == "restore" else []))
    assert home.permits() == [False]  # Docker lists no container, and one may still come.
    with pytest.raises(HomeStackError, match="interrupted"):
        home.here.status(home.data)
    status, message, fix = home.checked()["home_stack_work"]
    assert status == "warning" and "was interrupted" in message and HANDS_OFF in fix
    assert "start" not in fix and "move every folder" not in fix

    worked = home.log().count("works create"), home.log().count("works restore")
    assert home.run("start") == "done"
    assert home.permits() == [] and home.states() == ["running"] * 2
    entries = len(home.log())
    gate.unlink()
    until(lambda: home.ended(entries) != [], "the late container has ended", seen=home.seen)
    assert home.ended(entries) == [1], home.seen()

    assert (home.log().count("works create"), home.log().count("works restore")) == worked
    assert notes.read_text(encoding="utf-8") == "after\n"
    assert home.here.snapshots(home.data) == [name] and not list(home.directory.glob(".restore-*"))
    until(lambda: "home_stack_work" not in home.checked(), "nothing is at work", seen=home.seen)


def test_render_cannot_fill_in_a_folder_during_a_restore(home: Home) -> None:
    name = home.here.snapshot(home.data)
    gate = killed_with_its_client(home, "swap", "restore", name)
    try:
        for target in (
            home.directory,
            home.directory / "homeassistant",
            home.directory / "homeassistant" / "nested",
        ):
            with pytest.raises(ValueError, match="in use"):
                layout.render(target, home.here.settings)
        assert not (home.directory / "homeassistant").exists()
        assert not list(home.directory.glob("*.lock"))
    finally:
        gate.unlink()
        until(lambda: not home.permits(), "the restore ended", seen=home.seen)
    assert (home.directory / "homeassistant" / ".HA_VERSION").is_file()
    assert not list(home.directory.glob(".restore-*"))


def test_a_nested_install_cannot_recreate_a_folder_during_a_restore(home: Home) -> None:
    name = home.here.snapshot(home.data)
    gate = killed_with_its_client(home, "swap", "restore", name)
    missing = home.directory / "homeassistant"
    try:
        assert not missing.exists()
        for target in (missing, missing / "nested", home.directory):
            with pytest.raises(HomeStackError):
                home.here.install(target)
            assert not missing.exists()
            assert not list(home.directory.glob("*.lock"))
    finally:
        gate.unlink()
        until(lambda: not home.permits(), "the restore ended", seen=home.seen)
    assert (missing / ".HA_VERSION").is_file() and not list(home.directory.glob(".restore-*"))


@pytest.mark.parametrize("command", ["snapshot", "restore"])
def test_a_command_that_stops_waiting_starts_nothing_beside_its_container(home: Home, command: str) -> None:
    name = home.here.snapshot(home.data)
    gate = home.hold("work")
    answer = home.run(command, *([name] if command == "restore" else []), tool_timeout=5.0)

    assert "A snapshot or a restore still runs in Docker." in answer and HANDS_OFF in answer
    assert "move every folder" not in answer
    assert home.states() == ["exited"] * 2 and home.permits() == [True]
    entries = len(home.log())
    gate.unlink()
    until(
        lambda: home.ended(entries) != [] and home.permits() == [], "the container has ended", seen=home.seen
    )
    assert home.ended(entries) == [0], home.seen()  # A container that refused would free the stack as well.
    until(lambda: "home_stack_work" not in home.checked(), "nothing is at work", seen=home.seen)
    assert home.run("start") == "done" and "OVERLAP" not in home.log()
    assert len(home.here.snapshots(home.data)) == (1 if command == "restore" else 2)


def test_check_never_authorises_moving_a_folder_from_an_earlier_observation(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.here.stop(home.data)
    (home.directory / ".restore-synthetic").mkdir()
    listing = Path.iterdir
    began = False

    def race(path: Path) -> Iterator[Path]:
        nonlocal began
        yield from listing(path)
        if path == home.directory and not began:
            # Both clients came and went after the directory listing. The helper did not.
            began = True
            held = lock.acquire(lock.path_for(path), "restore", 0)
            try:
                name = helper.issue(path, "restore", "unix:///run/synthetic/docker.sock", home.project)
                snapshot.claim(path, name)
            finally:
                held.release()

    monkeypatch.setattr(Path, "iterdir", race)
    checks = home.checked()
    assert began and home.permits() == [True]
    for _, message, fix in checks.values():
        assert "move every folder" not in fix and "start the stack" not in fix.lower()
        assert "nothing of it runs" not in message
    assert "restore" in checks["home_stack_data"][2].lower()


def test_plan_stops_at_the_first_obstacle_to_recovery(home: Home) -> None:
    home.here.stop(home.data)
    held = lock.acquire(lock.path_for(home.directory), "restore", 0)
    try:
        (waiting,) = home.here.plan(home.data)
        assert waiting.startswith("Wait.")
        permit = helper.issue(home.directory, "restore", "unix:///synthetic", home.project)
    finally:
        held.release()
    (interrupted,) = home.here.plan(home.data)
    assert "interrupted" in interrupted
    claimed = snapshot.claim(home.directory, permit)
    (home.directory / ".restore-synthetic").mkdir()
    assert home.here.plan(home.data) == [interrupted]
    snapshot.give_up(claimed)
    (unfinished,) = home.here.plan(home.data)
    assert "did not finish" in unfinished and "Start" not in unfinished


def test_reading_neither_waits_nor_changes_anything(home: Home) -> None:
    gate = home.hold("up")
    first = home.begin("start", who="first")
    home.reached("up")
    note = json.loads((home.data / "home-stack.lock").read_text(encoding="utf-8"))
    assert note["command"] == "start"

    checks = home.checked()
    assert checks["home_stack_work"][0] == "warning"
    assert "The command start has been at work on this home stack since" in checks["home_stack_work"][1]
    assert home.here.plan(home.data)[0].startswith("Wait. The command start has been at work")
    assert {service.name for service in home.here.status(home.data)} == set(layout.SERVICES)
    assert home.here.snapshots(home.data) == []
    gate.unlink()
    assert said(first) == "done"


# --- the lock and the permits by themselves ---


def test_a_missing_stack_is_read_without_leaving_a_file(tmp_path: Path) -> None:
    stack = home_stack(tmp_path / "engine", "synthetic")
    assert stack.at_work(tmp_path) == "" and stack.check(tmp_path) == []
    assert stack.status(tmp_path) == []
    assert stack.plan(tmp_path) and stack.snapshots(tmp_path) == []
    assert list(tmp_path.iterdir()) == []


def test_every_way_to_a_folder_leads_to_the_same_lock(tmp_path: Path) -> None:
    folder = tmp_path / "data" / "home-stack"
    folder.mkdir(parents=True)
    others = [tmp_path / "data" / ".." / "data" / "home-stack"]
    if os.name == "nt":
        others.append(Path(str(folder).upper()))
    else:
        (tmp_path / "link").symlink_to(tmp_path / "data")
        others.append(tmp_path / "link" / "home-stack")
    held = lock.acquire(lock.path_for(folder), "start", 0)
    try:
        for other in others:
            with pytest.raises(lock.Busy, match="The command start"):
                lock.acquire(lock.path_for(other), "stop", 0)
            assert lock.holder(lock.path_for(other))
    finally:
        held.release()
    assert lock.holder(lock.path_for(folder)) == ""


def test_a_lock_that_cannot_be_taken_stops_the_command(tmp_path: Path) -> None:
    stack = home_stack(tmp_path / "engine", "synthetic")
    (tmp_path / "home-stack.lock").mkdir()
    with pytest.raises(HomeStackError, match=r"cannot make sure that no other command .* Nothing was done\."):
        stack.install(tmp_path)
    assert not (tmp_path / "home-stack").exists() and not (tmp_path / "engine").exists()


@pytest.mark.parametrize("kind", ["file", "note", "hardlink", "symlink"])
def test_the_lock_never_writes_through_an_unrelated_file(tmp_path: Path, kind: str, engine: Path) -> None:
    path = tmp_path / "home-stack.lock"
    other = path if kind in {"file", "note"} else tmp_path / "notes"
    original = b"synthetic notes" if kind == "file" else b""
    if kind == "note":
        original = b'{"command":"other","since":"2026-01-01 00:00:00 UTC"}'
    other.write_bytes(original)
    if kind == "hardlink":
        path.hardlink_to(other)
    if kind == "symlink":
        try:
            path.symlink_to(other)
        except OSError as error:
            if getattr(error, "winerror", None) != 1314:
                raise
            pytest.skip("creating symlinks requires a Windows privilege")
    with pytest.raises(HomeStackError, match="Nothing was done"):
        home_stack(engine, "synthetic").install(tmp_path)
    assert other.read_bytes() == original and not (tmp_path / "home-stack").exists()


def test_a_finished_container_removes_its_permit_although_someone_is_reading_it(tmp_path: Path) -> None:
    """Windows deletes no file that another program has open, such as one that asks for the status."""
    permit = snapshot.claim(tmp_path, helper.issue(tmp_path, "create", "endpoint", "project"))
    with ThreadPoolExecutor() as pool:
        with permit.open(encoding="utf-8"):
            finished = pool.submit(snapshot.give_up, permit)
            time.sleep(0.5)
        finished.result(timeout=30)
    assert list(tmp_path.iterdir()) == []


def test_a_permit_is_used_or_taken_back_but_never_both(tmp_path: Path) -> None:
    outcomes = set()
    for turn in range(200):
        name = helper.issue(tmp_path, "create", "unix:///synthetic", "synthetic")
        used: list[Path] = []
        ready = threading.Barrier(2)

        def use(
            name: str = name, used: list[Path] = used, ready: threading.Barrier = ready, turn: int = turn
        ) -> None:
            ready.wait()
            time.sleep(turn % 3 / 1000)
            with contextlib.suppress(snapshot.SnapshotError):
                used.append(snapshot.claim(tmp_path, name))

        other = threading.Thread(target=use)
        other.start()
        ready.wait()
        time.sleep(turn % 5 / 2000)
        begun = helper.withdraw(tmp_path)
        other.join()
        assert [permit.path for permit in begun] == used
        assert all(permit.begun and permit.project == "synthetic" for permit in begun)
        # Afterwards it is used up, whoever had it.
        with pytest.raises(snapshot.SnapshotError, match="called off before it began"):
            snapshot.claim(tmp_path, name)
        helper.clear(begun)
        assert list(tmp_path.iterdir()) == []
        outcomes.add(bool(used))
    assert outcomes == {True, False}  # Both happened, so the two did meet.


def test_a_permit_that_cannot_be_taken_back_keeps_the_services_stopped(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.here.stop(home.data)
    helper.issue(home.directory, "restore", "unix:///synthetic", home.project)
    real = Path.mkdir

    def refused(self: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False) -> None:
        if self.name.endswith(snapshot.TAKEN):
            raise PermissionError("synthetic")
        real(self, mode, parents, exist_ok)

    monkeypatch.setattr("pebbo.files.WAITS", False)  # A refusal that lasts.
    monkeypatch.setattr(Path, "mkdir", refused)
    with pytest.raises(HomeStackError, match="cannot make sure that it does not begin after all") as raised:
        home.here.start(home.data)
    monkeypatch.undo()
    assert HANDS_OFF in str(raised.value) and home.states() == ["exited"] * 2
    home.here.start(home.data)
    assert home.states() == ["running"] * 2 and home.permits() == []


def test_a_permit_whose_file_cannot_be_removed_is_still_taken_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = helper.issue(tmp_path, "restore", "unix:///synthetic", "synthetic")

    def refused(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("synthetic")

    monkeypatch.setattr(Path, "unlink", refused)
    (permit,) = helper.withdraw(tmp_path)
    monkeypatch.undo()
    with pytest.raises(snapshot.SnapshotError, match="called off before it began"):
        snapshot.claim(tmp_path, name)
    helper.clear([permit])
    assert list(tmp_path.iterdir()) == []


def test_a_container_of_another_engine_is_not_taken_for_ended(home: Home) -> None:
    home.here.stop(home.data)
    name = helper.issue(home.directory, "restore", "unix:///another/docker.sock", home.project)
    claimed = snapshot.claim(home.directory, name)
    (home.directory / ".restore-synthetic").mkdir()
    with pytest.raises(HomeStackError, match="ran in another Docker engine") as raised:
        home.here.start(home.data)
    checks = home.checked()
    assert checks["home_stack_work"][0] == "error" and HANDS_OFF in checks["home_stack_work"][2]
    assert "move every folder" not in str(raised.value) + checks["home_stack_data"][2]
    assert claimed.exists() and home.states() == ["exited"] * 2


def test_files_that_only_look_like_permits_are_left_alone(home: Home) -> None:
    notes = home.directory / ".helper-notes"
    notes.write_bytes(b"synthetic")
    home.here.start(home.data)
    assert notes.read_bytes() == b"synthetic"
    with pytest.raises(snapshot.SnapshotError):
        snapshot.claim(home.directory, "notes")
    assert notes.read_bytes() == b"synthetic"


@pytest.mark.parametrize("taken", [False, True])
def test_a_damaged_permit_is_not_taken_for_ended(home: Home, taken: bool) -> None:
    home.here.stop(home.data)
    name = helper.issue(home.directory, "restore", "unix:///synthetic", home.project)
    permit = home.directory / (snapshot.PERMIT + name)
    if taken:
        snapshot.claim(home.directory, name)
    permit.write_bytes(b"\xff")
    with pytest.raises(HomeStackError, match="cannot be read"):
        home.here.start(home.data)
    assert "cannot be read" in home.checked()["home_stack_work"][2]
    assert permit.read_bytes() == b"\xff" and home.states() == ["exited"] * 2


def test_an_earlier_snapshot_tool_is_replaced_before_it_is_used(home: Home) -> None:
    # It would take no permit, so nothing could keep it from beginning late.
    tool = home.directory / "tools" / "snapshot.py"
    current = tool.read_bytes()
    tool.write_text("# an earlier version\n", encoding="utf-8")
    assert home.here.snapshot(home.data).endswith("-manual")
    assert tool.read_bytes() == current
    (kept,) = (home.directory / "replaced").glob("*-tool/tools/snapshot.py")
    assert kept.read_text(encoding="utf-8") == "# an earlier version\n"
