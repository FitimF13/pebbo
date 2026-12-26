"""The home stack is not released: nothing in Pebbo downloads, installs or starts it (decision 202)."""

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
    states,
    tree,
)

import pebbo.homestack
from pebbo import netguard
from pebbo.homestack import HomeStack, NotReleased, Settings, layout
from pebbo.homestack import __main__ as cli
from pebbo.homestack import docker as engine
from pebbo.homestack.stack import NOT_RELEASED, RELEASED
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

    # A snapshot of a running stack would have to start it again.
    assert command("--port", port, "snapshot") == 1
    assert "stop the stack first" in capsys.readouterr().err
    assert docker.changes() == [] and tree(tmp_path / "home-stack") == before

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


def test_nothing_in_pebbo_uses_the_unreleased_stack() -> None:
    assert managed_home_stack() is None and "UnreleasedStack" not in pebbo.homestack.__all__
    source = Path(pebbo.homestack.__file__).parents[1]
    using = [path.name for path in source.rglob("*.py") if "UnreleasedStack" in path.read_text("utf-8")]
    assert using == ["stack.py"]
