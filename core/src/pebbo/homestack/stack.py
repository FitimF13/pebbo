"""The managed Home Assistant and Music Assistant, as ``pebbo setup`` and ``pebbo doctor`` use it.

:class:`HomeStack` has the shape setup expects of a managed home stack: ``url``, ``plan``,
``install`` and ``check``, each for a data directory. Start, stop, restart, snapshot and
restore are there for the owner and for the core.

Every message is safe to show and to share: it never contains a password or a token.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from pebbo.homestack import docker as engine
from pebbo.homestack import images, layout
from pebbo.homestack.container import snapshot as snapshots
from pebbo.homestack.homeassistant import Client, HomeAssistantError, responds
from pebbo.homestack.layout import (
    GATEWAY,
    HOME_ASSISTANT,
    LOOPBACK,
    MUSIC_ASSISTANT,
    MUSIC_ASSISTANT_PORT,
    SANDBOX,
    SEALED_NETWORK,
    SECRETS,
    SERVICES,
    SNAPSHOT,
    Settings,
)

MCP_PATH = "/api/mcp/assist"
OWNER_NAME = "Owner"
OWNER_USERNAME = "owner"
# Pebbo's access token is named after this stack: the prefix and eight random characters that
# are made once. Only a token with exactly that name is ever replaced.
TOKEN_PREFIX = "Pebbo"  # noqa: S105 - a label, not a secret
TOKEN_FILE = "home-assistant-token"  # noqa: S105 - a file name
TOKEN_NAME_FILE = "home-assistant-token-name"  # noqa: S105 - a file name
LOGIN_FILE = "home-assistant-first-login.txt"
# The first-run steps of the audited Home Assistant, and the two that the stack's files mark
# as done, so that Home Assistant never asks for a location or for analytics.
FIRST_RUN_STEPS = frozenset({"user", "core_config", "analytics", "integration"})
PREPARED_STEPS = ("core_config", "analytics")
_LABELS = {
    SANDBOX: "the sealed network",
    GATEWAY: "the local gateway",
    HOME_ASSISTANT: "Home Assistant",
    MUSIC_ASSISTANT: "Music Assistant",
}
# Top-level entries of Home Assistant's configuration that make it call out by itself.
OUTBOUND_ENTRIES = ("default_config", "cloud", "homeassistant_alerts", "my")
_REQUIREMENTS = "Docker Engine 28.3.3 or newer with Docker Compose 2.20 or newer"
_BOTH = "Home Assistant and Music Assistant"
# Seconds the two services get to end when the stack is not sealed, instead of their usual time.
URGENT_STOP_SECONDS = 30
_STOP_NOW = "Stop the stack now: uv run python -m pebbo.homestack stop"
_FINISH = (
    "Restore a snapshot, or put the data in order yourself and move every folder whose name starts "
    "with .restore- out of the home stack's folder. Then start the stack."
)
_RECONNECT = (
    "Home Assistant has an account already, but Pebbo has no valid access token for it. Create a "
    "long-lived access token in Home Assistant under your profile > Security and connect it as an "
    "existing Home Assistant."
)
_UNPREPARED = (
    "Home Assistant's first run is not in the state Pebbo prepares: it would still ask for a "
    "location or for analytics, or it has a step this version of Pebbo does not know. Pebbo "
    "created no account. Finish the first run yourself and connect it as an existing Home "
    "Assistant, or install the home stack into an empty folder."
)


class HomeStackError(Exception):
    """The home stack cannot be installed or run. The message is safe to show and to share."""


@dataclass(frozen=True)
class Connection:
    """How the core reaches the managed Home Assistant."""

    url: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class Check:
    """One finding for ``pebbo doctor``: ``ok``, ``warning``, ``error`` or ``skipped``."""

    id: str
    status: str
    message: str
    fix: str = ""


def _stamp() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        # Where it exists, this makes the bind fail next to a listener on every address too.
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            probe.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        try:
            probe.bind((LOOPBACK, port))
        except OSError:
            return False
    return True


def _has_docker() -> bool:
    return shutil.which("docker") is not None


def _last_json(text: str) -> dict[str, Any]:
    """The last JSON object a tool printed."""
    for line in reversed(text.splitlines()):
        try:
            loaded = json.loads(line)
        except ValueError:
            continue
        if isinstance(loaded, dict):
            return loaded
    return {}


def _dig(document: dict[str, Any], *keys: str) -> Any:
    value: Any = document
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except (OSError, UnicodeDecodeError):
        return None


def _write_secret(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as file:
        file.write(text)
    os.replace(partial, path)


def _proxies(described: dict[str, Any]) -> list[str]:
    """Proxy variables with a value in what Docker reports as a container's environment."""
    directing = {name for name in layout.PROXY_VARIABLES if name != "NO_PROXY"}
    found = []
    for entry in _dig(described, "Config", "Env") or []:
        name, _, value = str(entry).partition("=")
        if name.upper() in directing and value:
            found.append(name)
    return found


def unfinished_restores(directory: Path) -> list[str]:
    """The folders that a restore leaves behind only when it did not finish."""
    try:
        return sorted(path.name for path in directory.glob(".restore-*"))
    except OSError:
        return []


def _unfinished(left: list[str]) -> str:
    return (
        f"A restore did not finish ({', '.join(left)} is still there), so the data of {_BOTH} may be "
        "incomplete."
    )


def outbound_entries(configuration: str) -> list[str]:
    """Entries in a Home Assistant configuration that load parts which call out by themselves."""
    top_level = set(re.findall(r"^([a-z0-9_]+):", configuration, re.MULTILINE))
    return [entry for entry in OUTBOUND_ENTRIES if entry in top_level]


# Stands for a container that Docker does not list.
_GONE = engine.Service("", "", "", "")


class HomeStack:
    """A Home Assistant with Music Assistant that Pebbo installs and runs.

    ``url`` is the MCP address the stack answers on, known before it is installed.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        language: str = "de",
        runner: engine.Runner = engine.run,
        endpoint: Callable[[], str] = engine.local_endpoint,
        has_docker: Callable[[], bool] = _has_docker,
        port_free: Callable[[int], bool] = _port_free,
        stamp: Callable[[], str] = _stamp,
        sleep: Callable[[float], None] = time.sleep,
        posix: bool | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.language = language
        self.url = layout.home_assistant_url(self.settings) + MCP_PATH
        self.home_assistant_url = layout.home_assistant_url(self.settings)
        self.music_assistant_url = layout.music_assistant_url()
        self._runner = runner
        self._endpoint = endpoint
        self._has_docker = has_docker
        self._port_free = port_free
        self._stamp = stamp
        self._sleep = sleep
        self._posix = os.name == "posix" if posix is None else posix

    # --- what setup and doctor call ---

    def plan(self, data_dir: Path) -> list[str]:
        """What :meth:`install` would do, one sentence per step, with every download and its
        hosts. Empty when nothing is left to do.

        Changes nothing, runs no Docker command and contacts no other computer. It reads the
        stack's files and Docker's client settings, and asks the stack on this computer's
        loopback address whether it answers and still accepts Pebbo's access token. Because it
        does not ask the engine which images it has, it names a download whenever one is possible.
        """
        directory = layout.stack_directory(data_dir)
        steps = []
        try:
            self._endpoint()
        except engine.NotLocal as error:
            steps.append(str(error))
        if not self._has_docker():
            steps.append(f"Docker is not installed. Install {_REQUIREMENTS}; Pebbo does not.")
        managed, seeded = layout.pending(directory, self.settings)
        if managed or seeded:
            steps.append(f"Write the home stack's files to {directory}.")
        elif self._posix and layout.open_to_others(directory):
            steps.append("Close the home stack's folder to the other accounts on this computer.")
        answering = responds(self.settings.port, "/manifest.json", 2.0) and responds(
            MUSIC_ASSISTANT_PORT, "/info", 2.0
        )
        # The compose file only names an image once that image is on this computer.
        deployed = _read_text(directory / layout.COMPOSE_FILE) or ""
        hosts = " and ".join(images.REGISTRY_HOSTS)
        for image in images.IMAGES:
            if image.reference not in deployed or not answering:
                steps.append(
                    f"Download {image.name} {image.version} (about {image.download_mb} MB) from {hosts}, "
                    "unless Docker has it already."
                )
        if managed or not answering:
            steps.append(
                "Start Home Assistant and Music Assistant for this computer only, on "
                f"{self.home_assistant_url} and {self.music_assistant_url}, without a way to the internet."
            )
        token = _read_text(directory / SECRETS / TOKEN_FILE)
        started = (directory / HOME_ASSISTANT / ".HA_VERSION").exists()
        if token is None and not started:
            steps.append(
                f'Create the Home Assistant account "{OWNER_USERNAME}", keep its first password in '
                f"{directory / SECRETS / LOGIN_FILE}, switch on its MCP server and give Pebbo its own "
                "access token."
            )
        elif token is None or (answering and not managed and not self._accepted(token)):
            steps.append("Give Pebbo a new access token for Home Assistant, because it has no valid one.")
        return steps

    def install(self, data_dir: Path) -> Connection:
        """Install, or complete an earlier installation, and return how to reach it.

        Running it again keeps data and customisations and returns the same connection. Only
        missing images are downloaded, from the registry of the pinned images, and before
        anything else changes: if a download fails, a stack that runs keeps running as it is.
        """
        directory = layout.stack_directory(data_dir)
        docker = self._docker(data_dir)
        self._require_docker(docker)
        published = any(
            service.name == GATEWAY and service.state == "running" for service in docker.services()
        )
        if not published:
            for port in (self.settings.port, MUSIC_ASSISTANT_PORT):
                if not self._port_free(port):
                    raise HomeStackError(
                        f"Port {port} on this computer is in use. If a Home Assistant or Music Assistant "
                        "runs here already, connect that one instead of installing a managed one."
                    )
        for image in images.IMAGES:
            if not docker.has_image(image.reference) and not docker.pull(image.reference).ok:
                raise HomeStackError(
                    f"{image.name} could not be downloaded from {images.REGISTRY_HOSTS[0]}. Nothing was "
                    "changed. Check the internet connection and run setup again."
                )
        stamp = self._stamp()
        stopped = []
        if self._images_change(directory):
            stopped = self._snapshot(docker, f"{stamp}-before-update", resume=False)
        try:
            layout.write(directory, self.settings, stamp)
        except OSError as error:
            if stopped:
                docker.compose("start", *stopped, timeout=300)
            raise HomeStackError(
                f"The home stack's files cannot be written to {directory} ({type(error).__name__})."
            ) from None
        self._up(docker)
        try:
            token = self._token(directory)
        except HomeAssistantError as error:
            raise HomeStackError(str(error)) from None
        except OSError as error:
            raise HomeStackError(
                f"Pebbo's access token cannot be stored in {directory / SECRETS} ({type(error).__name__})."
            ) from None
        return Connection(self.url, token)

    def check(self, data_dir: Path) -> list[Check]:
        """Checks for ``pebbo doctor``. Read-only. Empty when the stack is not installed."""
        directory = layout.stack_directory(data_dir)
        if not (directory / layout.COMPOSE_FILE).is_file():
            return []
        repeat = "Run setup with the managed home stack again."
        managed, _ = layout.pending(directory, self.settings)
        items = [
            Check(
                "home_stack_files",
                "warning",
                f"These files differ from this version of Pebbo: {', '.join(managed)}.",
                repeat,
            )
            if managed
            else Check("home_stack_files", "ok", "The home stack's files match this version of Pebbo.")
        ]
        configuration = _read_text(directory / HOME_ASSISTANT / "configuration.yaml") or ""
        if entries := outbound_entries(configuration):
            items.append(
                Check(
                    "home_stack_configuration",
                    "warning",
                    f"Home Assistant's configuration loads parts that call out by themselves: "
                    f"{', '.join(entries)}. The sealed network still blocks them.",
                    "Remove these entries from configuration.yaml unless you need them.",
                )
            )
        items.append(self._privacy_check(directory, repeat))
        if left := unfinished_restores(directory):
            items.append(Check("home_stack_data", "error", _unfinished(left), _FINISH))
        try:
            docker = self._docker(data_dir)
        except HomeStackError as error:
            return [*items, Check("home_stack_docker", "error", str(error))]
        problem = docker.client_problem() or docker.engine_problem()
        if problem == engine.NOT_RUNNING:
            message, fix = "Docker is not running, so the home stack is stopped.", "Start Docker."
            return [*items, Check("home_stack_docker", "error", message, fix)]
        if problem is not None:
            return [*items, Check("home_stack_docker", "error", problem, f"Install {_REQUIREMENTS}.")]
        found = {service.name: service for service in docker.services()}
        waiting = [name for name in SERVICES if name not in found or not found[name].ready]
        if waiting:
            message = f"Not running or not ready: {', '.join(_LABELS[name] for name in waiting)}."
            doubts = self._doubts(docker, found) if SANDBOX in waiting else []
            fix = "" if doubts else self._start_fix()
            if missing := self._missing_images(docker):
                message += f" The image of {' and of '.join(missing)} is not on this computer any more."
                fix = "" if doubts else repeat
            return [*items, Check("home_stack_services", "error", message, fix), *doubts]
        items.append(Check("home_stack_services", "ok", "Home Assistant and Music Assistant are running."))
        network, access = self._problems(docker)
        items.append(
            Check("home_stack_network", "error", " ".join(network), repeat)
            if network
            else Check("home_stack_network", "ok", "The home stack's containers have no route out.")
        )
        items.append(
            Check("home_stack_access", "error", " ".join(access), repeat)
            if access
            else Check("home_stack_access", "ok", "The home stack's ports are open to this computer only.")
        )
        return [*items, self._home_assistant_check(directory), self._music_assistant_check()]

    # --- running the stack ---

    def start(self, data_dir: Path) -> None:
        """Start an installed stack, for example after the computer restarted."""
        self._up(self._installed(data_dir))

    def stop(self, data_dir: Path) -> None:
        """Stop the stack. Containers, data and images stay."""
        docker = self._installed(data_dir, starts=False)
        if not docker.compose("stop", timeout=600).ok:
            raise HomeStackError("The home stack could not be stopped.")

    def restart(self, data_dir: Path) -> None:
        """Restart both services, unless Home Assistant's configuration has errors."""
        docker = self._installed(data_dir)
        self._require_complete_data(docker)
        waiting = self._not_ready(docker)
        if HOME_ASSISTANT not in waiting:
            verdict = docker.exec(
                HOME_ASSISTANT,
                *("python3", "-P", "-m", "homeassistant", "--script", "check_config", "--config", "/config"),
                timeout=300,
            )
            if not verdict.ok:
                raise HomeStackError(
                    "Home Assistant's configuration has errors, so it was not restarted. Correct "
                    "configuration.yaml, or restore a snapshot, and try again."
                )
        # Without a sandbox that passed its check, nothing is restarted: starting the stack
        # below then either brings up all of it or stops the two services.
        if (
            SANDBOX not in waiting
            and not docker.compose("restart", HOME_ASSISTANT, MUSIC_ASSISTANT, timeout=900).ok
        ):
            raise HomeStackError("The home stack could not be restarted.")
        self._up(docker)

    def status(self, data_dir: Path) -> list[engine.Service]:
        """The stack's containers as Docker reports them."""
        return self._docker(data_dir).services()

    def snapshot(self, data_dir: Path, label: str = "manual") -> str:
        """Stop both services, archive their data and start them again. Returns the name."""
        docker = self._installed(data_dir)
        name = f"{self._stamp()}-{label}"
        self._snapshot(docker, name, resume=True)
        return name

    def snapshots(self, data_dir: Path) -> list[str]:
        """The snapshots that exist, oldest first."""
        return snapshots.names(layout.stack_directory(data_dir))

    def restore(self, data_dir: Path, name: str) -> None:
        """Put a snapshot in place of the current data, which moves to ``replaced/``."""
        docker = self._installed(data_dir)
        if name not in self.snapshots(data_dir):
            raise HomeStackError(f"There is no snapshot named {name}.")
        stopped = self._stop_services(docker)
        done = docker.tool(SNAPSHOT, "restore", name, "--stamp", self._stamp())
        result = _last_json(done.output)
        if not done.ok or "restored" not in result:
            message = str(result.get("error") or "The snapshot could not be restored.")
            if result.get("intact") is not True:
                # Nothing starts on data that may be half in place.
                raise HomeStackError(
                    f"{message} {_BOTH} stay stopped, because it is not certain that their data is "
                    f"complete. What was replaced is in replaced/. {_FINISH}"
                )
            # The data is as it was, so what ran before runs again.
            if stopped:
                docker.compose("start", *stopped, timeout=300)
            raise HomeStackError(message)
        self._up(docker)

    # --- parts ---

    def _docker(self, data_dir: Path) -> engine.Docker:
        """Docker for this stack, on this computer's own engine and on no other."""
        try:
            endpoint = self._endpoint()
        except engine.NotLocal as error:
            raise HomeStackError(str(error)) from None
        return engine.Docker(layout.stack_directory(data_dir), self.settings.project, endpoint, self._runner)

    def _require_docker(self, docker: engine.Docker, *, starts: bool = True) -> None:
        """Refuse without a usable Docker, and before anything starts on an engine that may
        open a port for this computer to other computers too."""
        problem = docker.client_problem()
        if problem is not None:
            raise HomeStackError(f"{problem} Install {_REQUIREMENTS} first.")
        problem = docker.engine_problem()
        if problem == engine.NOT_RUNNING:
            raise HomeStackError(f"{problem} Start it and try again; Pebbo does not start Docker.")
        if problem is not None and starts:
            raise HomeStackError(f"{problem} Pebbo started nothing. Install {_REQUIREMENTS} first.")

    def _installed(self, data_dir: Path, *, starts: bool = True) -> engine.Docker:
        if not (layout.stack_directory(data_dir) / layout.COMPOSE_FILE).is_file():
            raise HomeStackError("The home stack is not installed here.")
        docker = self._docker(data_dir)
        self._require_docker(docker, starts=starts)
        return docker

    def _start_fix(self) -> str:
        return "Start the stack: uv run python -m pebbo.homestack start"

    def _not_ready(self, docker: engine.Docker) -> list[str]:
        found = {service.name: service for service in docker.services()}
        return [name for name in SERVICES if name not in found or not found[name].ready]

    def _accepted(self, token: str) -> bool:
        """Whether Home Assistant takes the stored token. No answer counts as yes."""
        try:
            return Client(self.settings.port, timeout=5.0).token_valid(token)
        except HomeAssistantError:
            return True

    def _images_change(self, directory: Path) -> bool:
        """Whether an installation with data is about to get other image versions."""
        try:
            deployed = (directory / layout.COMPOSE_FILE).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return False
        started = (directory / HOME_ASSISTANT / ".HA_VERSION").exists()
        return started and any(image.reference not in deployed for image in images.IMAGES)

    def _running(self, docker: engine.Docker) -> list[str]:
        return [
            service.name
            for service in docker.services()
            if service.name in (HOME_ASSISTANT, MUSIC_ASSISTANT) and service.state == "running"
        ]

    def _stop_services(self, docker: engine.Docker, *, urgent: bool = False) -> list[str]:
        """Stop the two services that run and return their names.

        ``urgent`` gives them seconds instead of their usual minutes: on a network that is not
        sealed, ending quickly matters more than ending gently.
        """
        running = self._running(docker)
        limit = ["--timeout", str(URGENT_STOP_SECONDS)] if urgent else []
        if running and not docker.compose("stop", *limit, *running, timeout=600).ok:
            raise HomeStackError(f"{_BOTH} could not be stopped.")
        return running

    def _contain(self, docker: engine.Docker) -> str:
        """Stop the two services because the stack is not sealed, and say what became of them."""
        try:
            stopped: list[str] | None = self._stop_services(docker, urgent=True)
        except HomeStackError:
            stopped = None
        if stopped is None or self._running(docker):
            return (
                f"{_BOTH} could not be stopped and may still run with a way out. Stop them in Docker "
                "yourself, or stop Docker."
            )
        return f"{_BOTH} were stopped." if stopped else f"{_BOTH} were not started."

    def _missing_images(self, docker: engine.Docker) -> list[str]:
        """The images the installed compose file names that this computer no longer has."""
        text = _read_text(docker.directory / layout.COMPOSE_FILE) or ""
        wanted = dict.fromkeys(re.findall(r'^\s+image: "([^"\s]+)"$', text, re.MULTILINE))
        names = {image.reference: image.name for image in images.IMAGES}
        return [
            names.get(reference, reference.split("@")[0])
            for reference in wanted
            if not docker.has_image(reference)
        ]

    def _doubts(self, docker: engine.Docker, found: dict[str, engine.Service]) -> list[Check]:
        """What ``check`` says about the network while the sandbox is not ready.

        Nothing, if the whole stack is stopped. Otherwise the same questions as for a running
        stack, and plainly whether the two services run without a network that is shown to be
        sealed.
        """
        running = [
            name for name in (HOME_ASSISTANT, MUSIC_ASSISTANT) if found.get(name, _GONE).state == "running"
        ]
        sandbox = found.get(SANDBOX, _GONE)
        if not running and sandbox.state != "running":
            return []
        network, access = self._problems(docker)
        if not network and sandbox.health != "unhealthy":
            return []  # Still starting, and nothing is wrong so far.
        details = " ".join(network) or "The check inside the sealed network did not pass."
        repeat = "Run setup with the managed home stack again."
        if running:
            names = " and ".join(_LABELS[name] for name in running)
            verb = "run" if len(running) > 1 else "runs"
            message = f"{names} {verb} although the network is not shown to be sealed. {details}"
            items = [Check("home_stack_network", "error", message, _STOP_NOW)]
        else:
            items = [Check("home_stack_network", "error", details, repeat)]
        if access:
            items.append(Check("home_stack_access", "error", " ".join(access), repeat))
        return items

    def _require_complete_data(self, docker: engine.Docker) -> None:
        """Refuse to start a service while a restore is unfinished: its data may be half in place."""
        left = unfinished_restores(docker.directory)
        if left and len(self._running(docker)) < 2:
            raise HomeStackError(f"{_unfinished(left)} Nothing was started. {_FINISH}")

    def _rejoin(self, docker: engine.Docker) -> bool:
        """Restart a service that still holds on to the network of a sandbox that restarted since,
        and say whether there was one.

        Such a service runs, but is cut off from everything, the gateway included.
        """
        found = {service.name: service for service in docker.services()}

        def started(name: str) -> datetime | None:
            described = docker.inspect("container", found[name].container)
            try:
                return datetime.fromisoformat(str(_dig(described, "State", "StartedAt")))
            except ValueError:
                return None

        sandbox = started(SANDBOX) if SANDBOX in found and found[SANDBOX].state == "running" else None
        if sandbox is None:
            return False
        cut_off = []
        for name in (HOME_ASSISTANT, MUSIC_ASSISTANT):
            if name in found and found[name].state == "running":
                since = started(name)
                if since is not None and since < sandbox:
                    cut_off.append(name)
        if cut_off and not docker.compose("restart", *cut_off, timeout=900).ok:
            raise HomeStackError(f"{_BOTH} could not be restarted.")
        return bool(cut_off)

    def _snapshot(self, docker: engine.Docker, name: str, *, resume: bool) -> list[str]:
        """Archive the data while both services are stopped. Returns the services it stopped.

        They start again if ``resume`` says so, and always when no snapshot was made: a failure
        must not leave a stack stopped that ran before.
        """
        stopped = self._stop_services(docker)
        done = docker.tool(SNAPSHOT, "create", name)
        result = _last_json(done.output)
        made = done.ok and "snapshot" in result
        if stopped and (resume or not made):
            docker.compose("start", *stopped, timeout=300)
        if not made:
            raise HomeStackError(str(result.get("error") or "The snapshot could not be made."))
        return stopped

    def _up(self, docker: engine.Docker) -> None:
        """Start the stack and confirm from the outside that it is sealed.

        The two services never keep running on a network that is not shown to be sealed,
        whether they were started a moment ago or ran before: they are stopped first, and only
        then is the reason looked for. Nothing starts while a restore is unfinished.
        """
        self._require_complete_data(docker)
        started = docker.up()
        waiting = self._not_ready(docker)
        if SANDBOX not in waiting and self._rejoin(docker):
            # They were restarted, so this waits for them once more.
            started = docker.up()
            waiting = self._not_ready(docker)
        # Without a sandbox that passed its check, nothing shows that the network is sealed.
        outcome = [self._contain(docker)] if SANDBOX in waiting else []
        if (waiting or not started.ok) and (missing := self._missing_images(docker)):
            sentences = [
                f"The image of {' and of '.join(missing)} is not on this computer any more, so the "
                "stack cannot start completely.",
                *outcome,
                "Starting never downloads anything: run setup with the managed home stack again, "
                "which downloads what is missing.",
            ]
            raise HomeStackError(" ".join(sentences))
        if SANDBOX in waiting:
            network, _ = self._problems(docker)
            sentences = [
                "The home stack's network is not shown to be sealed off from the internet.",
                *outcome,
                *(network or ["The check inside the sealed network did not pass."]),
                "See: docker compose logs sandbox",
            ]
            raise HomeStackError(" ".join(sentences))
        if waiting or not started.ok:
            names = ", ".join(_LABELS[name] for name in waiting) or "the stack"
            raise HomeStackError(f"Not ready after starting: {names}. Run pebbo doctor for details.")
        network, access = self._problems(docker)
        if network or access:
            sentences = ["The home stack is not sealed.", self._contain(docker), *network, *access]
            raise HomeStackError(" ".join(sentences))

    def _problems(self, docker: engine.Docker) -> tuple[list[str], list[str]]:
        """What Docker itself reports against the sealed network and the loopback-only access."""
        found = {service.name: service for service in docker.services()}

        def container(name: str) -> dict[str, Any]:
            return docker.inspect("container", found[name].container) if name in found else {}

        network, access = [], []
        sealed = f"{self.settings.project}_{SEALED_NETWORK}"
        if docker.inspect("network", sealed).get("Internal") is not True:
            network.append("Docker does not report the stack's network as internal.")
        sandbox = container(SANDBOX)
        if set(_dig(sandbox, "NetworkSettings", "Networks") or {}) != {sealed}:
            network.append("The sandbox is attached to another network than the sealed one.")
        if _dig(sandbox, "HostConfig", "Dns") != [LOOPBACK]:
            network.append("Names from outside the stack would be passed on to a resolver.")
        for name in (HOME_ASSISTANT, MUSIC_ASSISTANT):
            if name not in found:
                continue  # Not created, so there is nothing that could be open.
            described = container(name)
            if (
                not sandbox.get("Id")
                or _dig(described, "HostConfig", "NetworkMode") != f"container:{sandbox['Id']}"
            ):
                network.append(f"{_LABELS[name]} does not use the sealed network.")
            if _dig(described, "HostConfig", "Privileged") is not False:
                access.append(f"{_LABELS[name]} does not run without privileges.")
            if _dig(described, "HostConfig", "PortBindings"):
                access.append(f"{_LABELS[name]} publishes a port of its own.")
            if _proxies(described):
                network.append(f"Docker handed a proxy setting on to {_LABELS[name]}.")
        bindings = _dig(container(GATEWAY), "HostConfig", "PortBindings") or {}
        if GATEWAY in found and not bindings:
            access.append("The gateway publishes no port.")
        for port, targets in bindings.items():
            if any(_dig(target, "HostIp") != LOOPBACK for target in targets or [{}]):
                access.append(f"Port {port} is reachable from other computers.")
        inside = _last_json(docker.exec(SANDBOX, "python3", "-P", "/opt/pebbo/netcheck.py").output)
        if inside.get("sealed") is not True:
            reported = inside.get("problems")
            network += (
                reported
                if isinstance(reported, list) and reported
                else ["The check inside the sealed network did not pass."]
            )
        return [str(problem) for problem in network], access

    def _login(self, directory: Path) -> tuple[str, str] | None:
        text = _read_text(directory / SECRETS / LOGIN_FILE) or ""
        username = re.search(r"^Username:\s*(\S+)\s*$", text, re.MULTILINE)
        password = re.search(r"^Password:\s*(\S+)\s*$", text, re.MULTILINE)
        return (username.group(1), password.group(1)) if username and password else None

    def _new_login(self, directory: Path) -> tuple[str, str]:
        password = secrets.token_urlsafe(18)
        _write_secret(
            directory / SECRETS / LOGIN_FILE,
            "Home Assistant, installed by Pebbo\n"
            f"Address:  {self.home_assistant_url}\n"
            f"Username: {OWNER_USERNAME}\n"
            f"Password: {password}\n\n"
            "Sign in, change the password under your profile > Security, then delete this file.\n"
            "Pebbo does not need it again. It uses its own access token.\n",
        )
        return OWNER_USERNAME, password

    def _token_name(self, directory: Path) -> str:
        """What this stack's access token is called in Home Assistant, decided once."""
        path = directory / SECRETS / TOKEN_NAME_FILE
        name = _read_text(path)
        if name is None or not re.fullmatch(rf"{TOKEN_PREFIX} [0-9a-f]{{8}}", name):
            name = f"{TOKEN_PREFIX} {secrets.token_hex(4)}"
            _write_secret(path, name + "\n")
        return name

    def _token(self, directory: Path) -> str:
        """Pebbo's access token for Home Assistant, creating account and token on the first run."""
        client = Client(self.settings.port)
        for _ in range(30):
            if client.ready():
                break
            self._sleep(2)
        token = _read_text(directory / SECRETS / TOKEN_FILE)
        if token is None or not client.token_valid(token):
            token = self._new_token(client, directory)
            _write_secret(directory / SECRETS / TOKEN_FILE, token + "\n")
        client.enable_mcp(token)
        return token

    def _new_token(self, client: Client, directory: Path) -> str:
        steps = client.onboarding()
        if steps is not None and (
            set(steps) != FIRST_RUN_STEPS or not all(steps[step] for step in PREPARED_STEPS)
        ):
            # Creating the account would lead Home Assistant on to steps that call out.
            raise HomeStackError(_UNPREPARED)
        login = self._login(directory)
        fresh = steps is not None and not steps["user"]
        if fresh:
            # Written before the account exists, so the password cannot get lost in between.
            username, password = login or self._new_login(directory)
            code = client.create_owner(OWNER_NAME, username, password, self.language)
        else:
            signed_in = client.sign_in(*login) if login is not None else None
            if signed_in is None:
                raise HomeStackError(_RECONNECT)
            code = signed_in
        access, refresh = client.tokens(code)
        try:
            if steps is not None:
                if not steps["integration"]:
                    client.finish_onboarding(access)
                if client.onboarding() is not None:
                    raise HomeStackError("Home Assistant did not finish its first run.")
                # Only while the first run was still open. Later these are the owner's settings.
                client.set_region(access, self.settings.timezone, self.language)
            name = self._token_name(directory)
            for token_id, existing in client.long_lived_tokens(access):
                if existing == name:
                    # This stack's own earlier token, whose value is lost. Home Assistant allows
                    # a name once per account. A token with any other name is not touched.
                    client.delete_token(access, token_id)
            return client.long_lived_token(access, name)
        finally:
            client.revoke(refresh)

    def _privacy_check(self, directory: Path, fix: str) -> Check:
        name = "home_stack_privacy"
        if not self._posix:
            return Check(
                name, "skipped", "Access rights of the stack's folder are not checked on this system."
            )
        found = layout.open_to_others(directory)
        if found:
            listed = ", ".join(found)
            message = f"Other accounts on this computer can enter these folders of the home stack: {listed}."
            return Check(name, "warning", message, fix)
        return Check(name, "ok", "The home stack's folder is closed to the other accounts on this computer.")

    def _home_assistant_check(self, directory: Path) -> Check:
        name = "home_stack_home_assistant"
        client = Client(self.settings.port)
        token = _read_text(directory / SECRETS / TOKEN_FILE)
        try:
            if not client.ready():
                return Check(
                    name, "error", f"Home Assistant does not answer on {client.url}.", self._start_fix()
                )
            if token is None or not client.token_valid(token):
                return Check(
                    name,
                    "error",
                    "Pebbo has no valid access token for Home Assistant.",
                    "Run setup with the managed home stack again.",
                )
            configuration = client.configuration(token)
        except HomeAssistantError as error:
            return Check(name, "error", str(error), self._start_fix())
        if "mcp_server" not in (configuration.get("components") or []):
            fix = "Add the integration Model Context Protocol Server in Home Assistant, or run setup again."
            return Check(name, "error", "Home Assistant's MCP server is switched off.", fix)
        version = configuration.get("version", "")
        if version != images.HOME_ASSISTANT.version:
            return Check(name, "warning", f"Home Assistant {version} runs instead of the pinned version.")
        return Check(name, "ok", f"Home Assistant {version} answers and accepts Pebbo's access token.")

    def _music_assistant_check(self) -> Check:
        name = "home_stack_music_assistant"
        if responds(MUSIC_ASSISTANT_PORT, "/info"):
            return Check(name, "ok", f"Music Assistant answers on {self.music_assistant_url}.")
        return Check(
            name,
            "error",
            f"Music Assistant does not answer on {self.music_assistant_url}.",
            self._start_fix(),
        )
