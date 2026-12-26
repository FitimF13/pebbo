"""The home stack is not released: nothing in Pebbo downloads, installs or starts it (decision 202)."""

import re
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from test_homestack import (  # noqa: F401 - docker, home and music are fixtures
    ENDPOINT,
    HOME_ASSISTANT,
    Docker,
    HomeAssistant,
    docker,
    home,
    make,
    music,
    open_up,
    states,
    tree,
)

import pebbo.homestack
from pebbo import netguard
from pebbo.homestack import HomeStack, NotReleased, Settings, helper, layout
from pebbo.homestack import __main__ as cli
from pebbo.homestack import docker as engine
from pebbo.homestack import stack as stack_module
from pebbo.homestack.container.snapshot import PERMIT
from pebbo.homestack.stack import NOT_RELEASED, RELEASED, ClosedStack
from pebbo.setup.home import managed_home_stack

REFUSED = [("install",), ("start",), ("restart",), ("restore", "synthetic")]


@pytest.fixture
def command(tmp_path: Path, docker: Docker, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., int]]:  # noqa: F811
    """The command line as it is. Only what looks for Docker on this computer has a stand-in."""
    asked: list[str] = []

    def endpoint() -> str:
        asked.append("endpoint")
        return ENDPOINT

    real = HomeStack.__init__

    def has_docker() -> bool:
        asked.append("docker")
        return True

    def init(self: HomeStack, settings: Settings, *, language: str) -> None:
        real(
            self,
            settings,
            language=language,
            runner=docker,
            endpoint=endpoint,
            has_docker=has_docker,
            sleep=lambda _seconds: None,
            patience=0.0,
        )

    monkeypatch.setattr(HomeStack, "__init__", init)
    monkeypatch.setattr(engine, "run", lambda *_a, **_k: pytest.fail("a real program was started"))

    def run(*arguments: str) -> int:
        asked.clear()
        run.asked = asked  # type: ignore[attr-defined]
        return cli.main(["--data-dir", str(tmp_path), *arguments])

    yield run
    netguard.uninstall()


@pytest.mark.parametrize("installed", [False, True], ids=["nothing there", "installed earlier"])
@pytest.mark.parametrize("arguments", REFUSED, ids=lambda arguments: arguments[0])
def test_a_refused_command_does_nothing_at_all(
    tmp_path: Path,
    docker: Docker,  # noqa: F811
    home: HomeAssistant,  # noqa: F811
    command: Callable[..., int],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    arguments: tuple[str, ...],
    installed: bool,
) -> None:
    if installed:
        make(docker, home).install(tmp_path)
    # No variable opens it.
    for name in ("PEBBO_HOME_STACK", "PEBBO_HOMESTACK", "PEBBO_UNRELEASED", "PEBBO_TEST"):
        monkeypatch.setenv(name, "1")
    before, running = tree(tmp_path), states(docker) if installed else []
    docker.calls.clear()

    assert command(*arguments) == cli.NOT_AVAILABLE == 3

    shown = capsys.readouterr()
    assert shown.out == "" and shown.err == f"{NOT_RELEASED}\n"
    assert "not available" in shown.err and "nicht verfügbar" in shown.err
    assert docker.calls == [] and command.asked == []  # type: ignore[attr-defined]
    assert tree(tmp_path) == before and (states(docker) if installed else []) == running


def test_plan_names_no_download_and_asks_nobody(
    docker: Docker,  # noqa: F811
    command: Callable[..., int],
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert command("plan") == 0
    assert capsys.readouterr().out == f"{NOT_RELEASED}\n"
    assert docker.calls == [] and command.asked == []  # type: ignore[attr-defined]


def test_a_stack_from_earlier_can_be_checked_stopped_and_archived(
    tmp_path: Path,
    docker: Docker,  # noqa: F811
    home: HomeAssistant,  # noqa: F811
    command: Callable[..., int],
    capsys: pytest.CaptureFixture[str],
) -> None:
    port = str(home.port)
    make(docker, home).install(tmp_path)
    before = tree(tmp_path / "home-stack")

    docker.calls.clear()
    command("--port", port, "check")
    assert "home_stack_release" in capsys.readouterr().out
    assert command("--port", port, "status") == 0
    assert "homeassistant: running healthy" in capsys.readouterr().out
    assert docker.changes() == [] and tree(tmp_path / "home-stack") == before

    # A snapshot of a running stack would have to start it again. Not even a permit that an earlier
    # version left is taken back for a snapshot that is refused.
    permit = helper.issue(tmp_path / "home-stack", "create", ENDPOINT, "synthetic")
    left = tree(tmp_path / "home-stack")
    assert command("--port", port, "snapshot") == 1
    refused = capsys.readouterr().err
    assert "stop the stack first" in refused and "halte den Stack zuerst an" in refused
    assert docker.changes() == [] and tree(tmp_path / "home-stack") == left
    (tmp_path / "home-stack" / f"{PERMIT}{permit}").unlink()

    assert command("--port", port, "stop") == 0
    assert {line[1] for line in docker.changes()} == {"stop"} and "running" not in states(docker)
    assert tree(tmp_path / "home-stack") == before

    docker.calls.clear()
    capsys.readouterr()
    assert command("--port", port, "snapshot") == 0
    name = capsys.readouterr().out.strip()
    assert command("--port", port, "snapshots") == 0
    assert capsys.readouterr().out.strip() == name
    assert len(docker.changes()) == 1 and docker.tools() == [name] and "running" not in states(docker)
    after = tree(tmp_path / "home-stack")
    assert {path: after.get(path) for path in before} == before


def test_a_snapshot_stops_nothing_that_starts_meanwhile(
    tmp_path: Path,
    docker: Docker,  # noqa: F811
    home: HomeAssistant,  # noqa: F811
    command: Callable[..., int],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    port = str(home.port)
    make(docker, home).install(tmp_path)
    assert command("--port", port, "stop") == 0
    looked = HomeStack._require_complete_data

    def start_meanwhile(self: HomeStack, asked: engine.Docker) -> None:
        looked(self, asked)
        docker.containers[HOME_ASSISTANT]["State"] = "running"

    monkeypatch.setattr(HomeStack, "_require_complete_data", start_meanwhile)
    docker.calls.clear()
    capsys.readouterr()

    assert command("--port", port, "snapshot") == 1

    assert "stop the stack first" in capsys.readouterr().err
    assert docker.changes() == [] and docker.tools() == [] and states(docker)[0] == "running"


@pytest.mark.parametrize("missing", ["compose file", "data folder"])
@pytest.mark.parametrize("fault", ["external", "sandbox port"])
def test_a_snapshot_that_fails_stops_not_even_an_open_stack(
    tmp_path: Path,
    docker: Docker,  # noqa: F811
    home: HomeAssistant,  # noqa: F811
    command: Callable[..., int],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    missing: str,
    fault: str,
) -> None:
    port, directory = str(home.port), tmp_path / "home-stack"
    make(docker, home).install(tmp_path)
    open_up(docker, fault)
    if missing == "compose file":
        (directory / layout.COMPOSE_FILE).unlink()
    else:
        (directory / "music-assistant").rename(directory / "elsewhere")
        # Both services start only after Pebbo has seen them stopped.
        monkeypatch.setattr(HomeStack, "_require_stopped", lambda *_: None)
    docker.calls.clear()

    assert command("--port", port, "snapshot") == 1

    refused = capsys.readouterr().err
    assert "cannot repair this" in refused and not CLOSED.search(refused), refused
    assert docker.changes() == [] and docker.tools() == [] and states(docker) == ["running"] * 2


CLOSED = re.compile(
    r"homestack (start|restart|restore|install)|[Ss]tart the stack|[Rr]un setup|[Rr]estore (a|command)"
    r"|the restore|[Rr]etry the"
)


def test_every_closed_step_has_a_replacement() -> None:
    for step, instead in stack_module._CLOSED_ADVICE.items():
        assert CLOSED.search(step) and not CLOSED.search(instead)
        assert stack_module._possible(f"Before. {step}") == f"Before. {instead}"
    # Two closed steps in one piece of advice are explained once.
    both = f"{stack_module._REPEAT} {stack_module._START}"
    assert stack_module._possible(both) == stack_module._NO_REPAIR


FAULTS = ["stopped", "files", "restore", "folder", "helper", "no server", "token"]


@pytest.mark.parametrize("fault", FAULTS)
def test_a_check_advises_only_what_can_be_done(
    tmp_path: Path,
    docker: Docker,  # noqa: F811
    home: HomeAssistant,  # noqa: F811
    command: Callable[..., int],
    capsys: pytest.CaptureFixture[str],
    fault: str,
) -> None:
    port, directory = str(home.port), tmp_path / "home-stack"
    make(docker, home).install(tmp_path)
    if fault == "stopped":
        assert command("--port", port, "stop") == 0
    elif fault == "files":
        (directory / layout.COMPOSE_FILE).write_text("services: {}\n", encoding="utf-8")
    elif fault == "restore":
        (directory / ".restore-synthetic").mkdir()
    elif fault == "folder":
        (directory / "music-assistant").rename(directory / "elsewhere")
    elif fault == "helper":
        helper.issue(directory, "restore", ENDPOINT, Settings().project)
    elif fault == "no server":
        home.components.remove("mcp_server")
    else:
        home.long_lived.clear()
    before = tree(directory)
    capsys.readouterr()

    command("--port", port, "check")

    shown = capsys.readouterr().out
    assert "Fix: " in shown and not CLOSED.search(shown), shown
    if fault in ("stopped", "files", "restore", "folder", "token"):
        assert "cannot repair this" in shown and "kann das nicht beheben" in shown
    assert tree(directory) == before


def test_the_snapshot_tool_never_downloads_its_image() -> None:
    assert layout.compose(Settings())["services"][layout.SNAPSHOT]["pull_policy"] == "never"


def test_only_what_is_named_is_released(tmp_path: Path) -> None:
    stack = HomeStack(runner=lambda *_a, **_k: pytest.fail("Docker was asked"))
    assert {"stop", "snapshot"} == RELEASED
    for call in (
        lambda: stack.install(tmp_path),
        lambda: stack.start(tmp_path),
        lambda: stack.restart(tmp_path),
        lambda: stack.restore(tmp_path, "synthetic"),
    ):
        with pytest.raises(NotReleased):
            call()
    with pytest.raises(NotReleased), stack._alone(tmp_path, "a later command"):
        pass
    assert list(tmp_path.iterdir()) == []


def test_no_class_in_pebbo_opens_the_home_stack(tmp_path: Path) -> None:
    """Not even the class below the one Pebbo uses, which has no gate of its own to forget."""
    assert managed_home_stack() is None and "ClosedStack" not in pebbo.homestack.__all__
    closed = ClosedStack(runner=lambda *_a, **_k: pytest.fail("Docker was asked"))
    for command in (
        lambda: closed.install(tmp_path),
        lambda: closed.start(tmp_path),
        lambda: closed.restart(tmp_path),
        lambda: closed.restore(tmp_path, "synthetic"),
        lambda: closed.stop(tmp_path),
        lambda: closed.snapshot(tmp_path),
    ):
        with pytest.raises(NotReleased):
            command()
    assert list(tmp_path.iterdir()) == []
    source = Path(pebbo.homestack.__file__).parents[1]
    texts = [path.read_text("utf-8") for path in source.rglob("*.py")]
    assert sum(text.count("def _require_released") for text in texts) == 2
    assert sum(text.count("(ClosedStack)") for text in texts) == 1
