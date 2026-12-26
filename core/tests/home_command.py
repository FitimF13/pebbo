"""One lifecycle command of the home stack in a process of its own, for ``test_homestack_lock.py``.

Not a test. It uses the real :class:`UnreleasedStack` through its API, with ``home_engine.py`` as Docker, and
never looks for a real one.

    home_command.py ENGINE DATA PROJECT PATIENCE TOOL_TIMEOUT COMMAND [ARGUMENT]
"""

import sys
from collections.abc import Sequence
from pathlib import Path

from home_engine import Engine

from pebbo import netguard
from pebbo.homestack import Check, HomeStackError, Settings
from pebbo.homestack import docker as engine
from pebbo.homestack.stack import UnreleasedStack as HomeStack

STAND_IN = Path(__file__).with_name("home_engine.py")
# The interpreter itself. The one of a virtual environment is only a program that starts it on Windows.
PYTHON = getattr(sys, "_base_executable", sys.executable)


class Runner:
    """Pebbo's own way to run a program, with the stand-in in place of ``docker``."""

    def __init__(self, folder: Path, tool_timeout: float) -> None:
        self.folder, self.tool_timeout = folder, tool_timeout

    def __call__(
        self, arguments: Sequence[str], cwd: Path | None, timeout: float, keep: int | None = None
    ) -> engine.Completed:
        assert arguments[0] == "docker"
        answer = Engine(self.folder).answer(list(arguments[1:]))
        if answer is not None:
            return engine.Completed(0, answer)
        if "run" in arguments:
            timeout = self.tool_timeout
        command = [PYTHON, "-I", str(STAND_IN), str(self.folder), "client", *arguments[1:]]
        return engine.run(command, cwd, timeout, keep)


def stack(folder: Path, project: str, patience: float = 0.0, tool_timeout: float = 60.0) -> HomeStack:
    made = HomeStack(
        Settings(port=18123, project=project),
        runner=Runner(folder, tool_timeout),
        endpoint=lambda: "unix:///run/synthetic/docker.sock",
        has_docker=lambda: True,
        port_free=lambda port: True,
        patience=patience,
        # Not the computer's clock: how many commands fit into one of its seconds differs between computers.
        stamp=Engine(folder).stamp,
    )
    # What the services are asked is tested in test_homestack.py. Here nothing may try their ports: on
    # a developer's computer, something else could answer there.
    fine = Check("synthetic", "ok", "Not asked here.")
    made._token = lambda directory: "synthetic"  # type: ignore[method-assign]
    made._browser_check = lambda: fine  # type: ignore[method-assign]
    made._home_assistant_check = lambda directory: fine  # type: ignore[method-assign]
    made._music_assistant_check = lambda: fine  # type: ignore[method-assign]
    return made


def main(arguments: list[str]) -> int:
    folder, data, project, patience, tool_timeout, command, *rest = arguments
    netguard.install()
    try:
        done = getattr(stack(Path(folder), project, float(patience), float(tool_timeout)), command)(
            Path(data), *rest
        )
    except HomeStackError as error:
        print(f"Error: {error}", flush=True)
        return 1
    print(done if isinstance(done, str) else "done", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
