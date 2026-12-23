"""The few Docker commands the home stack needs, behind one small interface.

Pebbo never starts or configures Docker itself and never changes the computer's firewall.
Only :meth:`Docker.pull` contacts a host: the registry of the pinned images.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from pebbo.homestack.layout import COMPOSE_FILE

MINIMUM_COMPOSE = (2, 20)


@dataclass(frozen=True)
class Completed:
    """The outcome of one command."""

    code: int
    output: str
    errors: str = ""

    @property
    def ok(self) -> bool:
        return self.code == 0


class Runner(Protocol):
    """Runs a command line. Tests replace it with a recorded Docker."""

    def __call__(self, arguments: Sequence[str], cwd: Path | None, timeout: float) -> Completed: ...


def run(arguments: Sequence[str], cwd: Path | None, timeout: float) -> Completed:
    """Run a command without a shell and without ever asking for input."""
    environment = {**os.environ, "DOCKER_CLI_HINTS": "false"}
    try:
        finished = subprocess.run(  # noqa: S603 - a fixed program with arguments, no shell
            list(arguments),
            cwd=cwd,
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return Completed(127, "", "not installed")
    except subprocess.TimeoutExpired:
        return Completed(124, "", "timed out")
    except OSError as error:
        return Completed(126, "", type(error).__name__)
    return Completed(finished.returncode, finished.stdout, finished.stderr)


def _documents(text: str) -> list[dict[str, Any]]:
    """Read Docker's JSON output: one array, or one object per line."""
    text = text.strip()
    if not text:
        return []
    try:
        if text.startswith("["):
            loaded = json.loads(text)
        else:
            loaded = [json.loads(line) for line in text.splitlines() if line.strip()]
    except ValueError:
        return []
    return [item for item in loaded if isinstance(item, dict)]


@dataclass(frozen=True)
class Service:
    """A container of the stack as Docker reports it."""

    name: str
    container: str
    state: str
    health: str

    @property
    def ready(self) -> bool:
        return self.state == "running" and self.health in ("", "healthy")


class Docker:
    """Docker for one stack directory and one compose project."""

    def __init__(self, directory: Path, project: str, runner: Runner = run) -> None:
        self.directory = directory
        self.project = project
        self._runner = runner

    def _docker(self, *arguments: str, timeout: float = 30) -> Completed:
        return self._runner(["docker", *arguments], None, timeout)

    def compose(self, *arguments: str, timeout: float = 120) -> Completed:
        command = ["docker", "compose", "--project-name", self.project, "--file", COMPOSE_FILE]
        return self._runner([*command, "--ansi", "never", *arguments], self.directory, timeout)

    def client_problem(self) -> str | None:
        """Why Docker cannot be used at all, or ``None``."""
        version = self._docker("compose", "version", "--short")
        if version.code == 127:
            return "Docker is not installed."
        if not version.ok:
            return "Docker Compose is not available."
        try:
            major, minor = (int(part) for part in version.output.strip().lstrip("v").split(".")[:2])
        except ValueError:
            return "The Docker Compose version cannot be read."
        if (major, minor) < MINIMUM_COMPOSE:
            return "Docker Compose is older than 2.20."
        return None

    def running(self) -> bool:
        """Whether the Docker engine answers. Pebbo does not start it."""
        return self._docker("version", "--format", "{{.Server.Version}}").ok

    def has_image(self, reference: str) -> bool:
        return self._docker("image", "inspect", "--format", "{{.Id}}", reference).ok

    def pull(self, reference: str) -> Completed:
        """Download one pinned image. The only command that contacts a host."""
        return self._docker("pull", "--quiet", reference, timeout=3600)

    def up(self) -> Completed:
        """Create and start the stack and wait until every service is ready."""
        return self.compose(
            "up", "--detach", "--pull", "never", "--no-build", "--wait", "--wait-timeout", "900", timeout=960
        )

    def services(self) -> list[Service]:
        listed = self.compose("ps", "--all", "--format", "json")
        return [
            Service(
                str(item.get("Service", "")),
                str(item.get("ID", "")),
                str(item.get("State", "")),
                str(item.get("Health", "")),
            )
            for item in _documents(listed.output)
        ]

    def inspect(self, kind: str, name: str) -> dict[str, Any]:
        """Docker's description of a container or network, empty if there is none."""
        found = _documents(self._docker(kind, "inspect", name).output)
        return found[0] if found else {}

    def exec(self, service: str, *command: str, timeout: float = 60) -> Completed:
        return self.compose("exec", "--no-TTY", service, *command, timeout=timeout)

    def tool(self, service: str, *command: str, timeout: float = 3600) -> Completed:
        """Run a one-off service that is not part of the running stack."""
        return self.compose(
            "--profile", "tools", "run", "--rm", "--no-deps", "--no-TTY", service, *command, timeout=timeout
        )
