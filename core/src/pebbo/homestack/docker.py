"""The few Docker commands the home stack needs, behind one small interface.

Pebbo never starts or configures Docker itself and never changes the computer's firewall.
Every command names the engine it talks to, and that engine is always one on this computer:
:func:`local_endpoint` works it out from the owner's Docker settings without running anything
and refuses whatever is not a local socket or a local named pipe. Only :meth:`Docker.pull`
makes that engine contact another host: the registry of the pinned images.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from pebbo.homestack.layout import COMPOSE_FILE

MINIMUM_COMPOSE = (2, 20)
# Older engines let other computers on the same network reach a port published on 127.0.0.1:
# fixed in 28.0.0, and for hosts that reload firewalld in 28.3.3 (CVE-2025-54388).
MINIMUM_ENGINE = (28, 3, 3)
# Settings that would make the Docker client talk to another engine than the one named, or
# talk to a local socket or pipe the way it talks to an engine on another computer.
_ENDPOINT_VARIABLES = ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH")
# How often an engine that gave no usable ID is asked for it again, and the seconds in between.
# Asking changes nothing. No other command is repeated for it.
IDENTITY_RETRIES = 3
IDENTITY_PAUSE = 2.0
NOT_RUNNING = "Docker is not running."
NOT_ALLOWED = "This account may not use Docker on this computer."
NO_ANSWER = "Docker does not answer on this computer."
# How Compose marks a container: its project, its service, the folder of the project and
# whether it was started for a single command.
_PROJECT, _SERVICE, _FOLDER, _ONE_OFF = (
    "com.docker.compose.project",
    "com.docker.compose.service",
    "com.docker.compose.project.working_dir",
    "com.docker.compose.oneoff",
)
# The only states in which nothing of a container runs.
# Any other one counts as running: "restarting" and "paused", and whatever Docker adds later.
_ENDED = frozenset({"created", "exited", "dead"})
_DEFAULT_CONTEXT = "default"
_LOCAL_SOCKET = re.compile(r"unix://(/[^\s\x00]+)")
# Only the pipe server "." is this computer. Any other name is another one.
_LOCAL_PIPE = re.compile(r"npipe:////\./pipe/[A-Za-z0-9_.-]+")


class NotLocal(Exception):
    """Docker is set to an engine that is not provably on this computer. Safe to show."""


class StateUnknown(Exception):
    """Docker did not say which containers of the stack there are and what they do.

    They may be running. Safe to show.
    """


class Foreign(StateUnknown):
    """Containers under the stack's project name belong to another folder. Safe to show."""


class WrongEngine(Exception):
    """The original daemon could not be confirmed. Never retry as for a missing container."""


class Unidentified(WrongEngine):
    """The daemon gave no usable ID, also when asked again. It may still be the original one."""


def _refuse(source: str) -> NotLocal:
    return NotLocal(
        f"Docker is set to an engine that is not on this computer ({source}). The home stack only "
        "uses this computer's own Docker: choose a local Docker context, or remove the setting for "
        "Pebbo."
    )


def local_endpoint(
    environment: Mapping[str, str] | None = None,
    home: Path | None = None,
    windows: bool | None = None,
) -> str:
    """The engine the owner's Docker settings select, if it is on this computer.

    Follows the Docker client: ``DOCKER_HOST``, then ``DOCKER_CONTEXT``, then the current
    context of the client's configuration, then the default socket or pipe. It only reads the
    environment and the client's files and never runs or contacts anything. Whatever is not a
    local socket or a local named pipe, or cannot be read, raises :class:`NotLocal`; there is
    no falling back to another engine.
    """
    environment = os.environ if environment is None else environment
    windows = sys.platform == "win32" if windows is None else windows
    host = environment.get("DOCKER_HOST", "").strip()
    source = "the variable DOCKER_HOST"
    if not host:
        folder = environment.get("DOCKER_CONFIG", "").strip()
        configuration = Path(folder) if folder else (home or Path.home()) / ".docker"
        name = environment.get("DOCKER_CONTEXT", "").strip() or _current_context(configuration)
        if name == _DEFAULT_CONTEXT:
            return "npipe:////./pipe/docker_engine" if windows else "unix:///var/run/docker.sock"
        host, source = _context_host(configuration, name), "the selected Docker context"
    pattern = _LOCAL_PIPE if windows else _LOCAL_SOCKET
    if not pattern.fullmatch(host):
        raise _refuse(source)
    return host


def _current_context(configuration: Path) -> str:
    """The context the client's configuration selects, or the default one."""
    try:
        loaded = json.loads((configuration / "config.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _DEFAULT_CONTEXT
    except (OSError, ValueError):
        raise NotLocal("Docker's client configuration cannot be read, so its engine is unknown.") from None
    name = loaded.get("currentContext") if isinstance(loaded, dict) else None
    return name if isinstance(name, str) and name else _DEFAULT_CONTEXT


def _context_host(configuration: Path, name: str) -> str:
    """The address a named context stores for its engine."""
    folder = hashlib.sha256(name.encode()).hexdigest()
    try:
        loaded = json.loads(
            (configuration / "contexts" / "meta" / folder / "meta.json").read_text(encoding="utf-8")
        )
        host = loaded["Endpoints"]["docker"]["Host"]
    except (OSError, ValueError, KeyError, TypeError):
        raise NotLocal("The selected Docker context cannot be read, so its engine is unknown.") from None
    if not isinstance(host, str):
        raise NotLocal("The selected Docker context cannot be read, so its engine is unknown.")
    return host.strip()


def _version(text: str) -> tuple[int, ...] | None:
    """The leading numbers of a version such as ``v2.39.1-desktop.1``."""
    found = re.match(r"v?(\d+)\.(\d+)(?:\.(\d+))?", text.strip())
    return tuple(int(part) for part in found.groups("0")) if found else None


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

    def __call__(
        self, arguments: Sequence[str], cwd: Path | None, timeout: float, keep: int | None = None
    ) -> Completed: ...


def _inheriting(keep: int | None) -> dict[str, Any]:
    """What makes a program hold the lock of the home stack too, for as long as it runs."""
    if keep is None:
        return {}
    if sys.platform == "win32":
        return {"startupinfo": subprocess.STARTUPINFO(lpAttributeList={"handle_list": [keep]})}
    return {"pass_fds": (keep,)}


def run(arguments: Sequence[str], cwd: Path | None, timeout: float, keep: int | None = None) -> Completed:
    """Run a command without a shell and without ever asking for input.

    The engine is the one named on the command line. Settings in the environment that could
    name another one are not passed on. ``keep`` is the lock of :mod:`pebbo.homestack.lock`: the
    program holds it as well, so it stays taken if this process ends first.
    """
    environment = {name: value for name, value in os.environ.items() if name not in _ENDPOINT_VARIABLES}
    environment["DOCKER_CLI_HINTS"] = "false"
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
            **_inheriting(keep),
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
    # Started for a single command, such as the snapshot tool.
    one_off: bool = False
    # Docker's whole description. Never shown: it contains the environment.
    details: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def ready(self) -> bool:
        return self.state == "running" and self.health in ("", "healthy")

    @property
    def ended(self) -> bool:
        """Whether Docker reports a state in which nothing of the container runs."""
        return self.state in _ENDED


def _part(document: Any, *keys: str) -> Any:
    for key in keys:
        document = document.get(key) if isinstance(document, dict) else None
    return document


def _same_folder(reported: str, folder: Path) -> bool:
    if not reported:
        return False
    try:
        return os.path.samefile(reported, folder)
    except (OSError, ValueError):  # One of the two does not exist, so only the names are left.
        return os.path.normcase(os.path.realpath(reported)) == os.path.normcase(os.path.realpath(folder))


class Docker:
    """Docker for one stack directory, one compose project and one local engine.

    ``endpoint`` comes from :func:`local_endpoint`. Every command line carries it, so no
    setting of the client can lead a command to another engine. ``keep`` is the stack's lock, which
    every command holds too while a lifecycle command runs.
    """

    def __init__(
        self,
        directory: Path,
        project: str,
        endpoint: str,
        runner: Runner = run,
        keep: int | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.directory = directory
        self.project = project
        self.endpoint = endpoint
        self._runner = runner
        self._keep = keep
        self._sleep = sleep
        self.identifier: str | None = None
        # Why this engine gets no further command, once its identity is lost.
        self._lost: WrongEngine | None = None

    def identify(self) -> str:
        """An endpoint alone is insufficient: a different daemon can reuse the same socket.

        An engine that gives no usable ID is asked for it again a few times, which changes
        nothing. One that gives another ID is another daemon. Either way this engine gets no
        further command once its identity is lost.
        """
        current = ""
        for look in range(1 + IDENTITY_RETRIES):
            if look:
                self._sleep(IDENTITY_PAUSE)
            answer = self._run("info", "--format", "{{.ID}}")
            current = answer.output.strip()
            if answer.ok and re.fullmatch(r"[a-zA-Z0-9:_-]{1,128}", current):
                break
        else:
            self._lost = Unidentified(
                "The Docker engine did not provide a usable ID. Nothing can be confirmed."
            )
            raise self._lost
        if self.identifier is not None and self.identifier != current:
            self._lost = WrongEngine(
                "The Docker engine has changed. Return to the original Docker engine. Pebbo does not take "
                "a home stack over to another engine by itself."
            )
            raise self._lost
        self.identifier = current
        return current

    def _run(self, *arguments: str, timeout: float = 30, cwd: Path | None = None) -> Completed:
        if self._lost is not None:
            raise type(self._lost)(*self._lost.args)
        return self._runner(["docker", "--host", self.endpoint, *arguments], cwd, timeout, self._keep)

    def _docker(
        self, *arguments: str, timeout: float = 30, cwd: Path | None = None, changing: bool = False
    ) -> Completed:
        """Check before a change and before trusting its result or any observation.

        Separate CLI calls cannot reserve the daemon behind a socket. A failed check after
        a command leaves the outcome unknown, even if the command itself reported success.
        The command itself is never sent a second time.
        """
        if changing and self.identifier is not None:
            self.identify()
        answer = self._run(*arguments, timeout=timeout, cwd=cwd)
        if self.identifier is not None:
            try:
                self.identify()
            except WrongEngine as error:
                if not changing:
                    raise
                where = "Docker" if isinstance(error, Unidentified) else "both engines"
                raise type(error)(
                    f"{error} The last command may have taken effect. Check {where} for running "
                    "services and helpers before retrying. Leave the data and permits in place."
                ) from None
        return answer

    def compose(self, *arguments: str, timeout: float = 120) -> Completed:
        command = ["compose", "--project-name", self.project]
        command += ["--file", COMPOSE_FILE, "--ansi", "never"]
        return self._docker(*command, *arguments, cwd=self.directory, timeout=timeout, changing=True)

    def client_problem(self) -> str | None:
        """Why Docker cannot be used at all, or ``None``. Does not contact the engine."""
        answer = self._run("compose", "version", "--short")
        if answer.code == 127:
            return "Docker is not installed."
        if not answer.ok:
            return "Docker Compose is not available."
        version = _version(answer.output)
        if version is None:
            return "The Docker Compose version cannot be read."
        if version[:2] < MINIMUM_COMPOSE:
            return "Docker Compose is older than 2.20."
        return None

    def engine_problem(self) -> str | None:
        """Why this computer's engine cannot run the stack safely, or ``None``.

        Pebbo does not start Docker, and it does not use an engine that may let other
        computers reach a port published on 127.0.0.1.
        """
        answer = self._run("version", "--format", "{{.Server.Version}}")
        if not answer.ok:
            # Docker's words decide what is said, but they are not repeated: they contain paths.
            said = answer.errors.lower()
            if "permission denied" in said or "access is denied" in said:
                return NOT_ALLOWED
            return NOT_RUNNING if "cannot connect" in said else NO_ANSWER
        version = _version(answer.output)
        if version is None:
            return "The version of the Docker engine cannot be read."
        if version < MINIMUM_ENGINE:
            wanted = ".".join(str(part) for part in MINIMUM_ENGINE)
            return (
                f"Docker Engine {answer.output.strip()} is older than {wanted}. Older engines can let "
                "other computers on the network reach a port that is published for this computer only."
            )
        return None

    def has_image(self, reference: str) -> bool:
        return self._docker("image", "inspect", "--format", "{{.Id}}", reference).ok

    def lacks_image(self, reference: str) -> bool:
        """Whether Docker says that it does not have an image. No answer is not a no."""
        asked = self._docker("image", "inspect", "--format", "{{.Id}}", reference)
        return not asked.ok and "no such image" in asked.errors.lower()

    def pull(self, reference: str) -> Completed:
        """Download one pinned image. The only command that contacts a host."""
        return self._docker("pull", "--quiet", reference, timeout=3600, changing=True)

    def up(self) -> Completed:
        """Create and start the stack and wait until every service is ready."""
        return self.compose(
            "up", "--detach", "--pull", "never", "--no-build", "--wait", "--wait-timeout", "900", timeout=960
        )

    def services(self) -> list[Service]:
        """The containers of this stack, one-off ones included, as Docker reports them now.

        Docker is asked by the marks Compose puts on every container, not through the compose
        file: a file that is damaged or gone must not hide containers that run.

        Raises:
            Foreign: Containers under this project name belong to another folder.
            StateUnknown: Docker gave no complete answer. That is never taken for "none".
        """
        for _ in range(3):  # A container can disappear between the two questions.
            named = f"label={_PROJECT}={self.project}"
            listed = self._docker("ps", "--all", "--quiet", "--no-trunc", "--filter", named)
            identifiers = listed.output.split()
            if listed.ok and not identifiers:
                return []
            if not listed.ok:
                continue
            described = self._docker("container", "inspect", *identifiers)
            documents = _documents(described.output)
            if described.ok and len(documents) == len(identifiers):
                return [self._service(document) for document in documents]
        raise StateUnknown(
            "Docker did not say which containers of the home stack run. They may be running, and "
            "nothing shows that they are sealed."
        )

    def _service(self, document: dict[str, Any]) -> Service:
        labels = _part(document, "Config", "Labels")
        if _part(labels, _PROJECT) != self.project:
            raise StateUnknown("Docker did not confirm the project name of the home stack.")
        if not _same_folder(str(_part(labels, _FOLDER) or ""), self.directory):
            raise Foreign(
                f"Docker has containers of another folder under the project name {self.project}. Pebbo "
                "does not touch them. Use the home stack of that folder, or remove these containers in "
                "Docker if they are left over from a folder that was moved; they hold no data."
            )
        name, identifier = _part(labels, _SERVICE), _part(document, "Id")
        state = _part(document, "State", "Status")
        if not name or not identifier or not state:
            raise StateUnknown("Docker describes a container of the home stack in a way Pebbo cannot read.")
        health = str(_part(document, "State", "Health", "Status") or "")
        return Service(
            str(name),
            str(identifier),
            str(state),
            "" if health == "none" else health,
            str(_part(labels, _ONE_OFF)).lower() == "true",
            document,
        )

    def inspect(self, kind: str, name: str) -> dict[str, Any]:
        """Docker's description of a network or another object, empty if there is none."""
        found = _documents(self._docker(kind, "inspect", name).output)
        return found[0] if found else {}

    def exec(self, container: str, *command: str, timeout: float = 60) -> Completed:
        """Run a command in a running container, given by its id."""
        return self._docker("exec", container, *command, timeout=timeout, changing=True)

    def stop(self, containers: Sequence[str], seconds: int | None = None) -> Completed:
        """Stop containers, given by their ids, whatever the compose file says.

        Works on restarting and paused ones too. ``seconds`` replaces the time each of them has
        to end by itself. Only :meth:`services` shows afterwards whether they ended.
        """
        # The long form was called --time before Docker's client 28. The short one is in all of them.
        limit = [] if seconds is None else ["-t", str(seconds)]
        return self._docker(
            "stop", *limit, *containers, timeout=600 if seconds is None else seconds + 60, changing=True
        )

    def tool(self, service: str, *command: str, timeout: float = 3600) -> Completed:
        """Run a one-off service that is not part of the running stack."""
        return self.compose(
            "--profile", "tools", "run", "--rm", "--no-deps", "--no-TTY", service, *command, timeout=timeout
        )
