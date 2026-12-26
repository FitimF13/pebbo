"""The managed Home Assistant and Music Assistant, as ``pebbo setup`` and ``pebbo doctor`` use it.

:class:`HomeStack` has the shape setup expects of a managed home stack: ``url``, ``plan``,
``install`` and ``check``, each for a data directory. Start, stop, restart, snapshot and
restore are there for the owner and for the core.

The home stack is not released (decision 202). :class:`HomeStack`, the only one that Pebbo uses,
therefore refuses everything that would download, install or start something, before it touches
anything. What it will do once it is released is in :class:`ClosedStack`, which refuses every command
that changes a stack. Only a class of the tests opens it.

Whatever changes a stack takes its lock first (:mod:`pebbo.homestack.lock`), so one command after
the other works on it, also from different processes. ``plan``, ``check``, ``status`` and
``snapshots`` only read. They never wait, and say what is at work.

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
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from pebbo import files
from pebbo.homestack import docker as engine
from pebbo.homestack import helper, images, layout, lock
from pebbo.homestack.browser import problems as browser_problems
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
# How often Docker is asked to stop the two services when they must not run, and how often Pebbo
# looks whether services it started again are ready. Two seconds lie between two attempts.
STOP_ATTEMPTS = 3
RESUME_LOOKS = 150
# Home Assistant's own check of its configuration, inside its container.
_CHECK_CONFIGURATION = (
    *("python3", "-P", "-m", "homeassistant", "--script", "check_config", "--config", "/config"),
)
# Seconds a command waits for another one that works on the same stack.
PATIENCE = 30.0
_NOT_INSTALLED = "The home stack is not installed here."
_NESTED = "Choose a data directory outside the existing home stack."
_UNBOUND = (
    "The original Docker engine is not recorded. Only install records it, on the original engine, "
    "while both service containers run and no snapshot or restore is in progress. A stack that an "
    "earlier version of Pebbo installed and stopped is started with that version first. Pebbo "
    "starts nothing here and takes no stack over by itself."
)
_FOLDER_GONE = (
    "Docker has containers of a home stack that belongs to this folder, but nothing of the stack is "
    "here. If its data is on a disk that is not connected, connect it and try again. If the folder "
    "was removed for good, remove these containers in Docker first. Nothing was installed."
)
_NOT_STARTED = f"{_BOTH} were not started."
_NOT_CONFIRMED = (
    f"{_BOTH} are not confirmed to be stopped and may still run with a way out. Stop them in Docker "
    "yourself, or stop Docker."
)
_INSIDE = "The check inside the sealed network did not pass."
_REPEAT = "Run setup with the managed home stack again."
_ASK_DOCKER = "Make sure that Docker runs and that this account may use it, then check again."
_STOP_NOW = "Stop the stack now: uv run python -m pebbo.homestack stop"
_STOP_IN_DOCKER = (
    f"Stop {_BOTH} in Docker yourself: Pebbo's stop refuses without a record of the original engine"
)
_FINISH = (
    "Restore a snapshot, or put the data in order yourself and move every folder whose name starts "
    "with .restore- out of the home stack's folder. Then start the stack."
)
# While a container may still write to the data, nothing in the folder may be moved by hand.
_HANDS_OFF = "Do not move or delete anything in the home stack's folder until then."
_WAIT = f"Wait until it has ended, then check again. {_HANDS_OFF}"
_AT_WORK = "A snapshot or a restore still runs in Docker."
_MISSING_PAIR = "Pebbo cannot confirm both service folders, homeassistant/ and music-assistant/."
_NEED_PAIR = f"{_MISSING_PAIR} Nothing was started. Restore a complete snapshot."
_OTHER_DOCKER = (
    "An earlier snapshot or restore was interrupted. It ran in another Docker engine or under another "
    "project name than the ones set now, so Pebbo cannot see whether it has ended. Set Docker back to "
    f"that engine and try again. {_HANDS_OFF}"
)
# What to do in a browser before the trial run with the real containers is recorded.
OFFLINE = (
    "Take this computer offline before you open a browser: unplug the network cable and switch Wi-Fi off. "
    "It has not been shown yet, with the real containers, that these pages load nothing from the internet. "
    "They work without a network."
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


# The commands that change a stack and are still there for one that was installed earlier.
RELEASED = frozenset({"stop", "snapshot"})
NOT_RELEASED = (
    "Pebbo's own Home Assistant (home stack) is in preparation and not available. Nothing was downloaded, "
    "started or changed. Connect a Home Assistant you already have, see docs/smart-home.md.\n"
    "Pebbos eigenes Home Assistant (Home-Stack) ist in Vorbereitung und nicht verfügbar. Es wurde nichts "
    "heruntergeladen, gestartet oder geändert. Verbinde ein vorhandenes Home Assistant, siehe "
    "docs/smart-home.md."
)
_STOP_FIRST = (
    f"{_BOTH} still run. This version of Pebbo does not start them again after a snapshot, so it does not "
    "stop them for one either. Nothing was stopped and no data was touched. If you want the snapshot, "
    "stop the stack first: uv run python -m pebbo.homestack stop\n"
    f"{_BOTH} laufen noch. Diese Version von Pebbo startet sie nach einer Sicherung nicht wieder und hält "
    "sie darum auch nicht dafür an. Es wurde nichts angehalten und keine Daten wurden berührt. Willst du "
    "die Sicherung, dann halte den Stack zuerst an: uv run python -m pebbo.homestack stop"
)
_START = "Start the stack: uv run python -m pebbo.homestack start"
_RESTORE = (
    "Use the restore command with a known good snapshot. It first checks that no other helper can write."
)
_RESTORE_AGAIN = "After the helper ends, retry the restore."
_TRY_AGAIN = "After the helper ends, retry the interrupted command."
_ADD_OR_REPEAT = "Add the integration Model Context Protocol Server in Home Assistant, or run setup again."
_NO_REPAIR = (
    "This version of Pebbo cannot repair this. Leave the data of the stack as it is. You can stop it with "
    "uv run python -m pebbo.homestack stop. / Diese Version von Pebbo kann das nicht beheben. Lass die "
    "Daten des Stacks, wie sie sind. Anhalten kannst du ihn mit uv run python -m pebbo.homestack stop."
)
# Advice that needs a command which is not available, and what a check says instead.
_CLOSED_ADVICE = {
    **dict.fromkeys(
        (_REPEAT, _FINISH, _START, _RESTORE, _RESTORE_AGAIN, "Restore a complete snapshot."), _NO_REPAIR
    ),
    _TRY_AGAIN: "After the helper ends, make a snapshot. It first checks that no other helper can write.",
    _ADD_OR_REPEAT: _ADD_OR_REPEAT.removesuffix(", or run setup again.") + ".",
}


class HomeStackError(Exception):
    """The home stack cannot be installed or run. The message is safe to show and to share."""


class NotReleased(HomeStackError):
    """The command belongs to a home stack that is not available yet. Nothing was done."""

    def __init__(self) -> None:
        super().__init__(NOT_RELEASED)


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
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as file:
            file.write(text)
        files.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)  # Still there only after a failure.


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
        return [path.name for path in snapshots.unfinished(directory)]
    except FileNotFoundError:
        return []
    except OSError as error:
        raise HomeStackError(f"Cannot check for an unfinished restore ({type(error).__name__}).") from None


def _missing_pair(directory: Path) -> bool:
    """A new installation has no data folders yet. Never fill a gap in an existing one."""
    return not snapshots.has_pair(directory) and any(
        os.path.lexists(directory / name)
        for name in (layout.COMPOSE_FILE, HOME_ASSISTANT, MUSIC_ASSISTANT, f"{SECRETS}/{TOKEN_FILE}")
    )


def _unfinished(left: list[str]) -> str:
    return (
        f"A restore did not finish ({', '.join(left)} is still there), so the data of {_BOTH} may be "
        "incomplete."
    )


def outbound_entries(configuration: str) -> list[str]:
    """Entries in a Home Assistant configuration that load parts which call out by themselves."""
    top_level = set(re.findall(r"^([a-z0-9_]+):", configuration, re.MULTILINE))
    return [entry for entry in OUTBOUND_ENTRIES if entry in top_level]


@dataclass(frozen=True)
class _Seal:
    """What Docker shows about the stack's isolation, and what was done about it."""

    network: list[str]
    access: list[str]
    # What became of the two services, once something was done.
    outcome: str = ""

    @property
    def holds(self) -> bool:
        return not (self.network or self.access or self.outcome)

    @property
    def sentences(self) -> list[str]:
        if self.holds:
            return []
        lost = (
            "The home stack's network is not shown to be sealed off from the internet."
            if self.network
            else "The home stack is not shown to be open to this computer only."
        )
        logs = ["See: docker compose logs sandbox"] if self.network else []
        reasons = dict.fromkeys([*self.network, *self.access])
        return [lost, *([self.outcome] if self.outcome else []), *reasons, *logs]


def _names(services: list[str]) -> str:
    return " and ".join(_LABELS[name] for name in SERVICES if name in services)


def _verb(services: list[str], one: str, more: str) -> str:
    return more if len(set(services)) > 1 else one


def _ready(found: list[engine.Service], name: str) -> bool:
    own = [service for service in found if service.name == name and not service.one_off]
    return bool(own) and all(service.ready for service in own)


def _active(found: list[engine.Service]) -> list[engine.Service]:
    """The containers of the two services that are not certain to have ended."""
    return [
        service
        for service in found
        if service.name in (HOME_ASSISTANT, MUSIC_ASSISTANT) and not service.ended
    ]


def _held_ports(found: list[engine.Service]) -> set[int]:
    """The ports of this computer that Docker holds open for the stack's own gateway right now.

    An earlier version's gateway, or one with other settings, holds other ports than the new
    one needs. What answers on a port says nothing about whose it is, so only Docker is asked.
    """
    return {
        int(target["HostPort"])
        for service in found
        if service.name == GATEWAY and not service.ended
        for targets in (_dig(service.details, "NetworkSettings", "Ports") or {}).values()
        for target in targets or []
    }


class ClosedStack:
    """A Home Assistant with Music Assistant that Pebbo installs and runs, once it is released.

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
        patience: float = PATIENCE,
        posix: bool | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.language = language
        self.url = layout.home_assistant_url(self.settings) + MCP_PATH
        self.home_assistant_url = layout.home_assistant_url(self.settings)
        self.music_assistant_url = layout.music_assistant_url()
        self.page_url = layout.page_url(self.settings)
        self._runner = runner
        self._endpoint = endpoint
        self._has_docker = has_docker
        self._port_free = port_free
        self._stamp = stamp
        self._sleep = sleep
        self._patience = patience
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
        if layout.inside_stack(directory):
            return [_NESTED]  # What install refuses, before it creates a folder or a lock.
        if work := self.at_work(data_dir):
            return [f"Wait. {work}"]
        if self._interrupted(directory):
            return [
                "Make sure that an interrupted snapshot or restore has ended, and start nothing before that."
            ]
        if problem := layout.project_problem(directory, self.settings):
            return [problem]
        if left := unfinished_restores(directory):
            return [f"{_unfinished(left)} Until it is complete, only Pebbo's own files can be repaired."]
        if _missing_pair(directory) and not layout.between_data_folders(directory):
            return [f"{_MISSING_PAIR} Restore a complete snapshot."]
        steps = []
        try:
            endpoint = self._endpoint()
            if layout.bound_engine(directory, self.settings.project, endpoint) is None and self._is_there(
                directory
            ):
                return [_UNBOUND]
        except ValueError as error:
            return [str(error)]
        except engine.NotLocal as error:
            return [str(error)]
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
                f"{self.home_assistant_url} and {self.music_assistant_url}, without a way to the internet, "
                f"and the local page to look after them in a browser on {self.page_url}."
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

        Refuses while a snapshot or restore works on the data, and while a restore is unfinished.
        In the second case it only repairs Pebbo's own files, because the next restore needs them.
        """
        with self._alone(data_dir, "install") as keep:
            return self._install(data_dir, keep)

    def _install(self, data_dir: Path, keep: int) -> Connection:
        directory = layout.stack_directory(data_dir)
        docker = self._docker(data_dir, keep)
        self._require_docker(docker)
        unbound = docker.identifier is None
        docker.identify()
        found = self._services(docker)
        if found and not self._is_there(directory):
            # Never a new, empty stack in place of one whose data is somewhere else.
            raise HomeStackError(_FOLDER_GONE)
        if unbound and self._is_there(directory):
            # Stopped containers can be leftovers on a former engine.
            pair = {service.name for service in found if not service.one_off and service.state == "running"}
            if (
                not {HOME_ASSISTANT, MUSIC_ASSISTANT} <= pair
                or self._interrupted(directory)
                or any(self._writes(service) for service in found)
            ):
                raise HomeStackError(_UNBOUND)
        held = _held_ports(found)
        self._require_room_to_write(docker)
        reuse = (
            "If a Home Assistant or Music Assistant runs here already, connect that one instead of "
            "installing a managed one."
        )
        wanted = {
            self.settings.port: reuse,
            MUSIC_ASSISTANT_PORT: reuse,
            self.settings.page_port: (
                "Pebbo needs it for the home stack's local page. End the program that uses it, or choose "
                "another port for the local page."
            ),
        }
        for port, advice in wanted.items():
            if port not in held and not self._port_free(port):
                raise self._failure(docker, f"Port {port} on this computer is in use. {advice}")
        for image in images.IMAGES:
            if not docker.has_image(image.reference) and not docker.pull(image.reference).ok:
                raise self._failure(
                    docker,
                    f"{image.name} could not be downloaded from {images.REGISTRY_HOSTS[0]}. Nothing was "
                    "updated. Check the internet connection and run setup again.",
                )
        # Again, because downloads take minutes.
        unfinished = self._require_room_to_write(docker)
        if unbound:
            try:
                layout.bind_engine(directory, docker.project, docker.endpoint, docker.identify())
            except OSError as error:
                raise HomeStackError(
                    f"The Docker engine could not be recorded ({type(error).__name__})."
                ) from None
        stamp = self._stamp()
        stopped = []
        if not unfinished and self._images_change(docker):
            stopped = self._snapshot(docker, f"{stamp}-before-update", resume=False)
            docker.identify()
        try:
            layout.write(directory, self.settings, stamp, data=not unfinished)
        except OSError as error:
            message = f"The home stack's files cannot be written to {directory} ({type(error).__name__})."
            if stopped:
                raise HomeStackError(" ".join([message, *self._resume(docker, stopped)])) from None
            raise self._failure(docker, message) from None
        if unfinished:
            raise self._incomplete(docker, unfinished)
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
        try:
            return self._check(data_dir)
        except engine.WrongEngine as error:
            return [Check("home_stack_docker", "error", str(error))]

    def _check(self, data_dir: Path) -> list[Check]:
        directory = layout.stack_directory(data_dir)
        if not self._is_there(directory):
            return []
        repeat = _REPEAT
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
        docker, found, trouble = self._asked(data_dir)
        # Docker and the file system are separate observations. Neither authorises a manual repair.
        working, advice = self._work_check(data_dir, docker, found)
        items += working
        if docker is None or found is None:
            return [*items, *trouble]
        waiting = [name for name in SERVICES if not _ready(found, name)]
        seal = self._seal_checks(docker, found)
        if waiting:
            message = f"Not running or not ready: {', '.join(_LABELS[name] for name in waiting)}."
            fix = self._start_fix() if (directory / layout.COMPOSE_FILE).is_file() else repeat
            if missing := self._missing_images(docker):
                message += f" The image of {' and of '.join(missing)} is not on this computer any more."
                fix = repeat
            fix = advice or fix
            if any(check.status == "error" for check in seal):
                fix = ""  # Starting is not what helps here.
            return [*items, Check("home_stack_services", "error", message, fix), *seal]
        items.append(Check("home_stack_services", "ok", "Home Assistant and Music Assistant are running."))
        items += seal
        return [
            *items,
            self._browser_check(),
            self._home_assistant_check(directory),
            self._music_assistant_check(),
        ]

    def at_work(self, data_dir: Path) -> str:
        """Which command works on the stack right now, as a sentence. Empty if none does. Read-only."""
        try:
            return lock.holder(lock.path_for(layout.stack_directory(data_dir)))
        except OSError as error:
            return f"Pebbo cannot see whether a command works on the home stack ({type(error).__name__})."

    # --- running the stack ---

    def start(self, data_dir: Path) -> None:
        """Start an installed stack, for example after the computer restarted."""
        with self._alone(data_dir, "start") as keep:
            self._up(self._installed(data_dir, keep))

    def stop(self, data_dir: Path) -> None:
        """Stop the stack. Containers, data and images stay."""
        with self._alone(data_dir, "stop") as keep:
            docker = self._installed(data_dir, keep, starts=False)
            # First the two services, with the time they need to end, then what they run in.
            for names in ((HOME_ASSISTANT, MUSIC_ASSISTANT), (GATEWAY, SANDBOX)):
                wanted = [s.container for s in self._services(docker) if s.name in names and not s.ended]
                if wanted:
                    docker.stop(wanted)
            left = [s.name for s in self._services(docker) if s.name in SERVICES and not s.ended]
            if left:
                listed = ", ".join(dict.fromkeys(_LABELS[name] for name in left))
                raise HomeStackError(f"The home stack could not be stopped. Still running: {listed}.")

    def restart(self, data_dir: Path) -> None:
        """Restart both services, unless Home Assistant's configuration has errors."""
        with self._alone(data_dir, "restart") as keep:
            docker = self._installed(data_dir, keep)
            self._require_data_at_rest(docker)
            found = self._services(docker)
            if _ready(found, HOME_ASSISTANT):
                (container, *_) = [s.container for s in found if s.name == HOME_ASSISTANT and s.ready]
                verdict = docker.exec(container, *_CHECK_CONFIGURATION, timeout=300)
                if not verdict.ok:
                    raise self._failure(
                        docker,
                        "Home Assistant's configuration did not pass Home Assistant's own check, so it was "
                        "not restarted. Correct configuration.yaml, or restore a snapshot, and try again.",
                    )
            # Without a sandbox that passed its check, nothing is restarted: starting the stack
            # below then either brings up all of it or stops the two services.
            if _ready(self._services(docker), SANDBOX):
                seal = self._secure(docker)
                if not seal.holds:
                    raise HomeStackError(" ".join(["Nothing was restarted.", *seal.sentences]))
                # Again, because the configuration check takes minutes and a restart also starts
                # a service that has ended.
                self._require_data_at_rest(docker)
                if not docker.compose("restart", HOME_ASSISTANT, MUSIC_ASSISTANT, timeout=900).ok:
                    raise self._failure(docker, "The home stack could not be restarted.")
            self._up(docker)

    def status(self, data_dir: Path) -> list[engine.Service]:
        """Include a running helper, and refuse to give the all-clear for an unseen one.

        Empty where no stack was ever installed, without asking Docker and without leaving a
        file. Whatever is left of a stack is not that: then Docker is asked, or the reason why
        it cannot be asked is raised.
        """
        if not self._is_there(layout.stack_directory(data_dir)):
            return []
        docker = self._docker(data_dir)
        try:
            found = self._original_services(docker)
        except (engine.StateUnknown, engine.WrongEngine) as error:
            raise HomeStackError(str(error)) from None
        if not any(self._writes(service) for service in found):
            if self._interrupted(docker.directory):
                raise HomeStackError(
                    "A snapshot or restore may be running or was interrupted. Run check. " + _HANDS_OFF
                )
            if left := unfinished_restores(docker.directory):
                # Stopped services alone would look like a stack that was stopped on purpose.
                raise HomeStackError(f"{_unfinished(left)} Run check.")
        return [service for service in found if not service.one_off or self._writes(service)]

    def snapshot(self, data_dir: Path, label: str = "manual") -> str:
        """Stop both services, archive their data and start again what ran. Returns the name.

        Raises an error that names the snapshot if it was made but a service does not run again.
        """
        with self._alone(data_dir, "snapshot") as keep:
            docker = self._installed(data_dir, keep)
            name = f"{self._stamp()}-{label}"
            self._snapshot(docker, name, resume=True)
            return name

    def snapshots(self, data_dir: Path) -> list[str]:
        """The snapshots that exist, oldest first."""
        return snapshots.names(layout.stack_directory(data_dir))

    def restore(self, data_dir: Path, name: str) -> None:
        """Put a snapshot in place of the current data, which moves to ``replaced/``."""
        with self._alone(data_dir, "restore") as keep:
            docker = self._installed(data_dir, keep)
            if name not in self.snapshots(data_dir):
                raise HomeStackError(f"There is no snapshot named {name}.")
            stopped = self._halt(docker, replacing=True)
            done = self._tool(docker, "restore", name, "--stamp", self._stamp())
            result = _last_json(done.output)
            if not done.ok or result.get("restored") != list(snapshots.DATA_DIRECTORIES):
                message = str(result.get("error") or "The snapshot could not be restored.")
                if result.get("intact") is not True:
                    # Nothing starts on data that may be half in place, and nobody is told to move a
                    # folder that the container may still use.
                    try:
                        self._require_no_tool(docker)
                    except HomeStackError as error:
                        raise HomeStackError(f"{message} {_BOTH} stay stopped. {error}") from None
                    raise HomeStackError(
                        f"{message} {_BOTH} stay stopped, because it is not certain that their data is "
                        f"complete. What was replaced is in replaced/. {_FINISH}"
                    )
                # The data is as it was, so what ran before runs again.
                raise HomeStackError(" ".join([message, *self._resume(docker, stopped)]))
            self._up(docker)

    # --- parts ---

    def _require_released(self, command: str) -> None:
        """Asked first by every command that changes a stack. Here none is released."""
        raise NotReleased

    @contextmanager
    def _alone(self, data_dir: Path, command: str) -> Iterator[int]:
        """Hold the stack's lock for one command, and refuse if another one keeps it.

        Yields what a program needs to hold the lock too. The lock file stays when the command ends.
        """
        self._require_released(command)
        directory = layout.stack_directory(data_dir)
        if command != "install" and not self._is_there(directory):
            raise HomeStackError(_NOT_INSTALLED)
        path = lock.path_for(directory)
        try:
            if layout.inside_stack(directory):
                raise HomeStackError(_NESTED)
            if command == "install":
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            held = lock.acquire(path, command, self._patience)
        except lock.Busy as busy:
            message = f"{busy} Nothing was done for {command}. Wait until it has ended, then try again."
            if command == "stop":
                message += " To stop the services at once, end that command first, or stop them in Docker."
            raise HomeStackError(message) from None
        except OSError as error:
            raise HomeStackError(
                f"Pebbo cannot make sure that no other command works on the home stack "
                f"({type(error).__name__} for {path}). Nothing was done."
            ) from None
        try:
            yield held.keep
        except engine.Unidentified as error:
            if not self._is_there(directory):
                raise HomeStackError(str(error)) from None  # Nothing was installed or started here.
            # The engine may be the original one, with the two services running on it.
            raise HomeStackError(f"{error} {_NOT_CONFIRMED}") from None
        except (engine.StateUnknown, engine.WrongEngine) as error:
            raise HomeStackError(str(error)) from None
        finally:
            held.release()

    def _docker(self, data_dir: Path, keep: int | None = None) -> engine.Docker:
        """Docker for this stack, on this computer's own engine and on no other."""
        directory = layout.stack_directory(data_dir)
        if problem := layout.project_problem(directory, self.settings):
            raise HomeStackError(problem)
        try:
            endpoint = self._endpoint()
        except engine.NotLocal as error:
            raise HomeStackError(str(error)) from None
        docker = engine.Docker(directory, self.settings.project, endpoint, self._runner, keep, self._sleep)
        try:
            docker.identifier = layout.bound_engine(directory, docker.project, endpoint)
        except ValueError as error:
            raise HomeStackError(str(error)) from None
        return docker

    def _original_services(self, docker: engine.Docker) -> list[engine.Service]:
        """Only install may adopt an older stack. Still report a foreign project first."""
        if docker.identifier is not None:
            docker.identify()
        found = docker.services()
        if docker.identifier is None:
            raise engine.WrongEngine(_UNBOUND)
        return found

    def _asked(self, data_dir: Path) -> tuple[engine.Docker | None, list[engine.Service] | None, list[Check]]:
        """What Docker says about the stack's containers, or the check that says why it does not."""
        try:
            docker = self._docker(data_dir)
        except HomeStackError as error:
            return None, None, [Check("home_stack_docker", "error", str(error))]
        problem = docker.client_problem() or docker.engine_problem()
        if problem in (engine.NOT_RUNNING, engine.NOT_ALLOWED, engine.NO_ANSWER):
            message = f"{problem} Pebbo cannot see whether the home stack runs and whether it is sealed."
            fix = "Start Docker." if problem == engine.NOT_RUNNING else _ASK_DOCKER
            return docker, None, [Check("home_stack_docker", "error", message, fix)]
        if problem is not None:
            fix = f"Install {_REQUIREMENTS}."
            if docker.client_problem() is None:
                # Stopping works on an older engine, but only for a stack whose engine is recorded.
                stop = _STOP_NOW if docker.identifier is not None else _STOP_IN_DOCKER
                fix = f"{stop}. Then install {_REQUIREMENTS}."
            return docker, None, [Check("home_stack_docker", "error", problem, fix)]
        try:
            return docker, self._original_services(docker), []
        except engine.WrongEngine as error:
            return docker, None, [Check("home_stack_docker", "error", str(error))]
        except engine.Foreign as error:
            return docker, None, [Check("home_stack_services", "error", str(error))]
        except engine.StateUnknown as error:
            return docker, None, [Check("home_stack_services", "error", str(error), _ASK_DOCKER)]

    def _interrupted(self, directory: Path) -> list[helper.Permit]:
        """Snapshots and restores that did not finish. One that cannot be read counts as one."""
        try:
            return helper.left(directory)
        except OSError:
            return [helper.Permit(directory, begun=True)]

    def _work_check(
        self, data_dir: Path, docker: engine.Docker | None, found: list[engine.Service] | None
    ) -> tuple[list[Check], str]:
        """What is at work on the stack or was interrupted, and what to do before anything else.

        Only a command holding the lock can withdraw a permit and confirm the helper has ended.
        Even a quiet check may already be out of date when the owner reads it.
        """
        name, directory = "home_stack_work", layout.stack_directory(data_dir)
        left = unfinished_restores(directory)
        checks, advice = [], ""
        work = self.at_work(data_dir)
        interrupted = self._interrupted(directory)
        if work:
            advice = _WAIT
            message = f"{work} What else is said here can change until it has ended."
            checks.append(Check(name, "warning", message, advice))
        elif found is not None and any(self._writes(service) for service in found):
            advice = _WAIT
            message = f"{_AT_WORK} {_BOTH} stay stopped until it has ended."
            checks.append(Check(name, "warning", message, advice))
        elif interrupted and (problem := self._permit_problem(docker, interrupted)):
            advice = problem
            checks.append(
                Check(name, "error", "It is not known whether a snapshot or a restore has ended.", advice)
            )
        elif found is None and (interrupted or left):
            advice = f"Let Docker answer first, then check again. {_HANDS_OFF}"
            message = "It is not known whether a snapshot or a restore still works on the data."
            checks.append(Check(name, "error", message, advice))
        elif interrupted:
            advice = (
                _RESTORE_AGAIN if left else _TRY_AGAIN
            ) + f" Pebbo checks again under the lock. {_HANDS_OFF}"
            message = "A snapshot or a restore was interrupted. Its helper may still run or begin later."
            checks.append(Check(name, "warning", message, advice))
        if left and advice:
            message = f"A restore has not finished ({', '.join(left)} is there)."
            checks.append(Check("home_stack_data", "error", message, advice))
        elif left or (
            _missing_pair(directory) and not (found == [] and layout.between_data_folders(directory))
        ):
            message = _unfinished(left) if left else _MISSING_PAIR
            advice = advice or (f"{_RESTORE} {_HANDS_OFF}")
            checks.append(Check("home_stack_data", "error", message, advice))
        return checks, advice

    def _permit_problem(self, docker: engine.Docker | None, permits: list[helper.Permit]) -> str:
        """Whether a helper may be running outside the view of this Docker client."""
        for permit in permits:
            if not permit.endpoint or not permit.project:
                return (
                    f"A snapshot or restore permit cannot be read. Check access to the folder. {_HANDS_OFF}"
                )
            if (
                docker
                and permit.begun
                and (permit.endpoint, permit.project) != (docker.endpoint, docker.project)
            ):
                return _OTHER_DOCKER
        return ""

    def _writes(self, service: engine.Service) -> bool:
        return service.name == SNAPSHOT and not service.ended

    def _require_docker(self, docker: engine.Docker, *, starts: bool = True) -> None:
        """Refuse without a usable Docker, and before anything starts on an engine that may
        open a port for this computer to other computers too."""
        problem = docker.client_problem()
        if problem is not None:
            raise HomeStackError(f"{problem} Install {_REQUIREMENTS} first.")
        problem = docker.engine_problem()
        if problem == engine.NOT_RUNNING:
            raise HomeStackError(f"{problem} Start it and try again; Pebbo does not start Docker.")
        if problem in (engine.NOT_ALLOWED, engine.NO_ANSWER):
            raise HomeStackError(f"{problem} Pebbo cannot see whether the home stack runs. {_ASK_DOCKER}")
        if problem is not None and starts:
            raise HomeStackError(f"{problem} Pebbo started nothing. Install {_REQUIREMENTS} first.")

    def _installed(self, data_dir: Path, keep: int, *, starts: bool = True) -> engine.Docker:
        directory = layout.stack_directory(data_dir)
        if not self._is_there(directory):
            raise HomeStackError(_NOT_INSTALLED)
        docker = self._docker(data_dir, keep)
        self._require_docker(docker, starts=starts)
        self._original_services(docker)
        if starts and not (directory / layout.COMPOSE_FILE).is_file():
            raise self._failure(docker, f"The home stack's {layout.COMPOSE_FILE} is missing. {_REPEAT}")
        return docker

    def _start_fix(self) -> str:
        return _START

    def _is_there(self, directory: Path) -> bool:
        """Whether a stack is installed, or was and may still run without its compose file."""
        markers = (
            layout.COMPOSE_FILE,
            layout.PROJECT_FILE,
            layout.ENGINE_FILE,
            HOME_ASSISTANT,
            MUSIC_ASSISTANT,
            SECRETS,
            layout.BACKUPS,
            layout.REPLACED,
        )
        return any(os.path.lexists(directory / name) for name in markers) or bool(
            unfinished_restores(directory) or self._interrupted(directory)
        )

    def _services(self, docker: engine.Docker) -> list[engine.Service]:
        """The stack's containers. An unknown state is an error, never an empty list."""
        try:
            return docker.services()
        except engine.StateUnknown as error:
            raise HomeStackError(str(error)) from None

    def _not_ready(self, docker: engine.Docker) -> list[str]:
        try:
            found = docker.services()
        except engine.StateUnknown:
            return list(SERVICES)
        return [name for name in SERVICES if not _ready(found, name)]

    def _accepted(self, token: str) -> bool:
        """Whether Home Assistant takes the stored token. No answer counts as yes."""
        try:
            return Client(self.settings.port, timeout=5.0).token_valid(token)
        except HomeAssistantError:
            return True

    def _images_change(self, docker: engine.Docker) -> bool:
        """Whether an installation with data is about to get other image versions.

        A compose file that is damaged or gone does not say what ran. Then the containers do, and
        without them the version Home Assistant noted in its folder.
        """
        noted = _read_text(docker.directory / HOME_ASSISTANT / ".HA_VERSION")
        if noted is None:
            return False
        match = self._service_images_match(docker)
        if match is None:
            return noted != images.HOME_ASSISTANT.version
        return not match

    def _service_images_match(self, docker: engine.Docker) -> bool | None:
        """Compare each service with its own pin. Helpers also use the Home Assistant image."""
        expected = [
            (HOME_ASSISTANT, images.HOME_ASSISTANT.reference),
            (MUSIC_ASSISTANT, images.MUSIC_ASSISTANT.reference),
        ]
        text = _read_text(docker.directory / layout.COMPOSE_FILE) or ""
        if re.search(r"^\s*image\s*:", text, re.MULTILINE):
            # In Pebbo's generated file the image is the first field of each service.
            # A partial or ambiguous set of service entries cannot establish a match.
            entries = re.findall(
                r'^  (homeassistant|music-assistant):\n    image: "([^"\s]+)"$', text, re.MULTILINE
            )
            return sorted(entries) == expected
        entries = [
            (service.name, str(_dig(service.details, "Config", "Image")))
            for service in self._services(docker)
            if not service.one_off and service.name in (HOME_ASSISTANT, MUSIC_ASSISTANT)
        ]
        return sorted(entries) == expected if entries else None

    def _named_images(self, docker: engine.Docker) -> list[str]:
        """The images the installed compose file names."""
        text = _read_text(docker.directory / layout.COMPOSE_FILE) or ""
        return list(dict.fromkeys(re.findall(r'^\s+image: "([^"\s]+)"$', text, re.MULTILINE)))

    def _failure(self, docker: engine.Docker, message: str, advice: str = "") -> HomeStackError:
        """The error to raise when something failed while the two services may be running.

        Every way out of an action goes through here or through :meth:`_secure`: whatever went
        wrong, the services only keep running if the stack is shown to be sealed.
        """
        seal = self._secure(docker)
        about = [] if seal.outcome == _NOT_STARTED else seal.sentences
        return HomeStackError(" ".join([message, *about, *([advice] if advice else [])]))

    def _secure(self, docker: engine.Docker) -> _Seal:
        """Ask Docker whether the stack is sealed, and stop the two services if that is not shown.

        Only the engine confirmed as the original one is asked to stop them. One that gives no
        usable ID any more is not: then the services are not confirmed to be stopped.
        """
        try:
            return self._sealed_or_stopped(docker)
        except engine.Unidentified as error:
            return _Seal([str(error)], [str(error)], _NOT_CONFIRMED)

    def _sealed_or_stopped(self, docker: engine.Docker) -> _Seal:
        if SANDBOX in self._not_ready(docker):
            # Nothing shows that the network is sealed. Stopping comes before the reason.
            outcome = self._contain(docker)
            seal = self._seal(docker)
            return replace(seal, network=seal.network or [_INSIDE], outcome=outcome)
        seal = self._seal(docker)
        return seal if seal.holds else replace(seal, outcome=self._contain(docker))

    def _contain(self, docker: engine.Docker) -> str:
        """Stop the two services because the stack is not sealed, and say what became of them.

        Only what Docker lists afterwards counts, not what a stop command returned.
        """
        stopped: list[str] = []
        for attempt in range(STOP_ATTEMPTS + 1):
            if attempt:
                self._sleep(2)
            try:
                active = _active(docker.services())
            except engine.StateUnknown:
                continue
            if not active:
                verb = _verb(stopped, "was", "were")
                return f"{_names(stopped)} {verb} stopped." if stopped else _NOT_STARTED
            if attempt < STOP_ATTEMPTS:
                stopped += [service.name for service in active]
                docker.stop([service.container for service in active], URGENT_STOP_SECONDS)
        return _NOT_CONFIRMED

    def _halt(self, docker: engine.Docker, *, replacing: bool) -> list[str]:
        """Stop the two services before their data is archived or replaced, and return which ran.

        Returns only when Docker reports both as ended and no other snapshot or restore at work.
        """
        self._require_no_tool(docker)
        if not replacing:
            self._require_complete_data(docker)
        active = _active(self._services(docker))
        names = list(dict.fromkeys(service.name for service in active))
        if not active:
            return []
        docker.stop([service.container for service in active])
        try:
            left = [service.name for service in _active(docker.services())]
            message = f"{_names(left)} could not be stopped, so the data was not touched."
        except engine.StateUnknown as error:
            left = []
            message = f"{error} The data was not touched."
        else:
            if not left:
                return names
        again = self._resume(docker, [name for name in names if name not in left])
        raise self._failure(docker, " ".join([message, *again]))

    def _resume(self, docker: engine.Docker, names: list[str]) -> list[str]:
        """Start again what Pebbo stopped. Returns what to say if it does not run again."""
        if not names:
            return []
        try:
            return self._start_again(docker, names)
        except engine.Unidentified as error:
            return [str(error), _NOT_CONFIRMED]

    def _start_again(self, docker: engine.Docker, names: list[str]) -> list[str]:
        again = f"{_names(names)} {_verb(names, 'was', 'were')} not started again."
        seal = self._secure(docker)
        if not seal.holds:
            return [
                again,
                *replace(seal, outcome="" if seal.outcome == _NOT_STARTED else seal.outcome).sentences,
            ]
        # Last, right before the start: its command may have given up while the tool works on.
        try:
            self._require_no_tool(docker)
            self._require_complete_data(docker)
        except HomeStackError as error:
            return [again, str(error)]
        docker.compose("start", *names, timeout=300)
        seal = self._secure(docker)
        if not seal.holds:
            return seal.sentences
        waiting = names
        for look in range(RESUME_LOOKS):
            if look:
                self._sleep(2)
            try:
                found = docker.services()
            except engine.StateUnknown:
                break
            waiting = [name for name in names if not _ready(found, name)]
            own = [service for service in found if service.name in waiting]
            if not waiting or any(service.ended or service.health == "unhealthy" for service in own):
                break
        # Once more, because waiting takes minutes.
        sentences = self._secure(docker).sentences
        if waiting and not sentences:
            verb = _verb(waiting, "is", "are")
            return [f"{_names(waiting)} {verb} not ready again. Run pebbo doctor for details."]
        return sentences

    def _require_no_tool(self, docker: engine.Docker) -> None:
        """Refuse while an earlier snapshot or restore may still be at work on the data.

        Afterwards none can begin either: a permit that was not used yet is taken back first, and
        only then is Docker asked for the containers that did begin.
        """
        docker.identify()
        try:
            begun = helper.withdraw(docker.directory)
        except OSError as error:
            raise HomeStackError(
                "An earlier snapshot or restore was interrupted, and Pebbo cannot make sure that it does not "
                f"begin after all ({type(error).__name__}). Try again. {_HANDS_OFF}"
            ) from None
        if problem := self._permit_problem(docker, begun):
            raise HomeStackError(problem)
        if any(self._writes(service) for service in self._services(docker)):
            raise HomeStackError(f"{_AT_WORK} Wait until it has ended, then try again. {_HANDS_OFF}")
        if begun:
            docker.identify()
            helper.clear(begun)

    def _tool(self, docker: engine.Docker, *command: str) -> engine.Completed:
        """Run the snapshot tool with a permit of its own."""
        docker.identify()
        try:
            layout.renew_snapshot_tool(docker.directory, self._stamp)
            permit = helper.issue(docker.directory, command[0], docker.endpoint, docker.project)
        except OSError as error:
            message = (
                f"The home stack's folder cannot be written ({type(error).__name__}). The data is as it was."
            )
            return engine.Completed(1, json.dumps({"error": message, "intact": True}))
        return docker.tool(SNAPSHOT, *command, "--permit", permit)

    def _require_data_at_rest(self, docker: engine.Docker) -> None:
        """Refuse to start a service while a snapshot or restore works on the data or left it
        unfinished. The tool comes first: what it has not finished yet is not left over."""
        self._refuse_beside_a_tool(docker)
        self._require_complete_data(docker)

    def _refuse_beside_a_tool(self, docker: engine.Docker) -> None:
        try:
            self._require_no_tool(docker)
        except HomeStackError as error:
            raise self._failure(docker, f"{error} Nothing was started.") from None

    def _require_room_to_write(self, docker: engine.Docker) -> list[str]:
        """Refuse to install while a snapshot or restore works on the data. Returns what a restore
        that ended left unfinished.

        Then only Pebbo's own files may be repaired, and not even they if that would be an update:
        the versions that fit the data stay until the data is complete.
        """
        self._refuse_beside_a_tool(docker)
        left = unfinished_restores(docker.directory)
        if not left:
            if _missing_pair(docker.directory) and not (
                layout.between_data_folders(docker.directory) and not self._services(docker)
            ):
                raise self._failure(docker, _NEED_PAIR)
            return []
        if not self._service_images_match(docker):
            raise self._incomplete(docker, left)
        return left

    def _incomplete(self, docker: engine.Docker, left: list[str]) -> HomeStackError:
        return self._failure(docker, f"{_unfinished(left)} Nothing was started. {_FINISH}")

    def _missing_images(self, docker: engine.Docker) -> list[str]:
        """The images the installed compose file names and Docker says it does not have."""
        names = {image.reference: image.name for image in images.IMAGES}
        return [
            names.get(reference, reference.split("@")[0])
            for reference in self._named_images(docker)
            if docker.lacks_image(reference)
        ]

    def _seal_checks(self, docker: engine.Docker, found: list[engine.Service]) -> list[Check]:
        """What ``check`` says about the isolation, whether or not every service is ready.

        Nothing, if the whole stack is stopped or the sandbox is still at its first check and
        nothing else runs.
        """
        active = [service.name for service in _active(found)]
        sandbox = [service for service in found if service.name == SANDBOX and not service.ended]
        if not active and (not sandbox or all(service.health == "starting" for service in sandbox)):
            return []
        seal = self._seal(docker)
        checks = []
        fix = _STOP_NOW if active else _REPEAT
        if seal.network:
            message = " ".join(seal.network)
            if active:
                verb = _verb(active, "is", "are")
                message = (
                    f"{_names(active)} {verb} not stopped although the network is not shown to be "
                    f"sealed. {message}"
                )
            checks.append(Check("home_stack_network", "error", message, fix))
        else:
            message = "The home stack's containers have no route out."
            checks.append(Check("home_stack_network", "ok", message))
        if seal.access:
            checks.append(Check("home_stack_access", "error", " ".join(seal.access), fix))
        else:
            message = "The home stack's ports are open to this computer only."
            checks.append(Check("home_stack_access", "ok", message))
        return checks

    def _require_complete_data(self, docker: engine.Docker) -> None:
        """Refuse to start a service while a restore is unfinished: its data may be half in place."""
        left = unfinished_restores(docker.directory)
        if left:
            raise self._incomplete(docker, left)
        if not snapshots.has_pair(docker.directory):
            raise self._failure(docker, _NEED_PAIR)

    def _rejoin(self, docker: engine.Docker) -> bool:
        """Restart a service that still holds on to the network of a sandbox that restarted since,
        and say whether there was one.

        Such a service runs, but is cut off from everything, the gateway included.
        """
        try:
            found = [service for service in docker.services() if service.state == "running"]
        except engine.StateUnknown:
            return False  # What is unknown is settled by _secure.

        def started(service: engine.Service) -> datetime | None:
            try:
                return datetime.fromisoformat(str(_dig(service.details, "State", "StartedAt")))
            except ValueError:
                return None

        since = [started(service) for service in found if service.name == SANDBOX]
        sandbox = max((moment for moment in since if moment is not None), default=None)
        if sandbox is None:
            return False
        cut_off = [
            service.name
            for service in _active(found)
            if (moment := started(service)) is not None and moment < sandbox
        ]
        if cut_off:
            self._require_data_at_rest(docker)
            if not docker.compose("restart", *cut_off, timeout=900).ok:
                raise self._failure(docker, f"{_names(cut_off)} could not be restarted.")
        return bool(cut_off)

    def _snapshot(self, docker: engine.Docker, name: str, *, resume: bool) -> list[str]:
        """Archive the data while both services are stopped. Returns the services it stopped.

        They start again if ``resume`` says so, and always when no snapshot was made: a failure
        must not leave a stack stopped that ran before.
        """
        stopped = self._halt(docker, replacing=False)
        done = self._tool(docker, "create", name)
        result = _last_json(done.output)
        made = done.ok and "snapshot" in result
        again = self._resume(docker, stopped) if resume or not made else []
        if not made and not stopped:
            try:
                self._require_no_tool(docker)
            except HomeStackError as error:
                again = [str(error)]
        if not made:
            message = str(
                result.get("error")
                or "The snapshot could not be made. If compose.yaml is damaged, put the last one from "
                "replaced/ back first."
            )
            raise HomeStackError(" ".join([message, *again]))
        if again:
            raise HomeStackError(" ".join([f"The snapshot {name} was made.", *again]))
        return stopped

    def _up(self, docker: engine.Docker) -> None:
        """Start the stack and confirm from the outside that it is sealed.

        The two services never keep running on a network that is not shown to be sealed,
        whether they were started a moment ago or ran before: they are stopped first, and only
        then is the reason looked for. Nothing starts while a snapshot or restore is at work or
        a restore is unfinished.
        """
        self._require_data_at_rest(docker)
        started = docker.up()
        waiting = self._not_ready(docker)
        if SANDBOX not in waiting and self._rejoin(docker):
            # They were restarted, so this waits for them once more.
            self._require_data_at_rest(docker)
            started = docker.up()
            waiting = self._not_ready(docker)
        # Before anything else is said: whatever failed, the services may be running by now.
        seal = self._secure(docker)
        failed = bool(waiting) or not started.ok
        if failed and (missing := self._missing_images(docker)):
            sentences = [
                f"The image of {' and of '.join(missing)} is not on this computer any more, so the "
                "stack cannot start completely.",
                *([_NOT_STARTED] if seal.outcome == _NOT_STARTED else seal.sentences),
                "Starting never downloads anything: run setup with the managed home stack again, "
                "which downloads what is missing.",
            ]
            raise HomeStackError(" ".join(sentences))
        names = ", ".join(_LABELS[name] for name in waiting)
        if not seal.holds:
            also = [f"Not ready either: {names}."] if waiting and SANDBOX not in waiting else []
            raise HomeStackError(" ".join([*seal.sentences, *also]))
        if failed:
            raise HomeStackError(
                f"Not ready after starting: {names or 'the stack'}. Run pebbo doctor for details."
            )

    def _seal(self, docker: engine.Docker) -> _Seal:
        """What speaks against the sealed network and the loopback-only access, as Docker reports it.

        What Docker does not report counts as a finding.
        """
        network, access = [], []
        try:
            found = docker.services()
        except engine.StateUnknown as error:
            return _Seal([str(error)], [str(error)])  # Neither of the two is known.
        sealed = f"{self.settings.project}_{SEALED_NETWORK}"
        if docker.inspect("network", sealed).get("Internal") is not True:
            network.append("Docker does not report the stack's network as internal.")
        sandboxes = [service for service in found if service.name == SANDBOX]
        for sandbox in sandboxes:
            if set(_dig(sandbox.details, "NetworkSettings", "Networks") or {}) != {sealed}:
                network.append("The sandbox is attached to another network than the sealed one.")
            if _dig(sandbox.details, "HostConfig", "Dns") != [LOOPBACK]:
                network.append("Names from outside the stack would be passed on to a resolver.")
        shared = {f"container:{sandbox.container}" for sandbox in sandboxes}
        for service in found:
            label = _LABELS.get(service.name)
            if label is None:
                continue
            label = label[0].upper() + label[1:]
            if service.name in (HOME_ASSISTANT, MUSIC_ASSISTANT):
                if _dig(service.details, "HostConfig", "NetworkMode") not in shared:
                    network.append(f"{label} does not use the sealed network.")
                if _proxies(service.details):
                    network.append(f"Docker handed a proxy setting on to {label}.")
            if _dig(service.details, "HostConfig", "Privileged") is not False:
                access.append(f"{label} does not run without privileges.")
            if _dig(service.details, "HostConfig", "PublishAllPorts"):
                access.append(f"{label} publishes ports to other computers.")
            bindings = _dig(service.details, "HostConfig", "PortBindings") or {}
            if service.name != GATEWAY:
                # The sandbox included: its network is the one the two services listen on.
                if bindings:
                    access.append(f"{label} publishes a port of its own.")
                continue
            if not bindings:
                access.append("The gateway publishes no port.")
            for port, targets in bindings.items():
                if any(_dig(target, "HostIp") != LOOPBACK for target in targets or [{}]):
                    access.append(f"Port {port} is reachable from other computers.")
        running = [sandbox for sandbox in sandboxes if not sandbox.ended]
        inside = [
            _last_json(docker.exec(sandbox.container, "python3", "-P", "/opt/pebbo/netcheck.py").output)
            for sandbox in running
        ]
        for report in inside:
            reported = report.get("problems")
            if report.get("sealed") is not True:
                network += reported if isinstance(reported, list) and reported else [_INSIDE]
        if not network and not _ready(found, SANDBOX):
            network.append(_INSIDE)
        return _Seal([str(problem) for problem in network], access)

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
            f"{OFFLINE}\n"
            f"Address:  {self.page_url}\n"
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

    def _browser_check(self) -> Check:
        """Whether the running gateway sends this version's policies, asked the way a browser would."""
        name = "home_stack_browser"
        if found := browser_problems(self.settings):
            fix = f"Do not open the two services in a browser. {_REPEAT}"
            return Check(name, "error", " ".join(found), fix)
        message = f"The local page {self.page_url} and both services send this version's browser policies."
        return Check(name, "ok", message)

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
                    _REPEAT,
                )
            configuration = client.configuration(token)
        except HomeAssistantError as error:
            return Check(name, "error", str(error), self._start_fix())
        if "mcp_server" not in (configuration.get("components") or []):
            fix = _ADD_OR_REPEAT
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


def _possible(advice: str) -> str:
    """The same advice without steps that this version of Pebbo refuses."""
    for step, instead in _CLOSED_ADVICE.items():
        advice = advice.replace(step, "" if instead in advice else instead)
    return advice.strip()


class HomeStack(ClosedStack):
    """What is available of the home stack: reading, stopping, and a snapshot of a stopped one.

    There is no setting that changes this. Every command that changes a stack begins with
    :meth:`_alone`, so a new one is refused as well until it is named in ``RELEASED``.
    """

    def _require_released(self, command: str) -> None:
        if command not in RELEASED:
            super()._require_released(command)

    def plan(self, data_dir: Path) -> list[str]:
        return [NOT_RELEASED]

    def check(self, data_dir: Path) -> list[Check]:
        checks = [
            replace(check, message=_possible(check.message), fix=_possible(check.fix))
            for check in super().check(data_dir)
        ]
        if checks:
            checks.append(Check("home_stack_release", "warning", NOT_RELEASED))
        return checks

    def _failure(self, docker: engine.Docker, message: str, advice: str = "") -> HomeStackError:
        """Only say what went wrong. Of the commands that are left, ``stop`` alone stops a service."""
        return HomeStackError(_possible(" ".join([message, *([advice] if advice else [])])))

    def _halt(self, docker: engine.Docker, *, replacing: bool) -> list[str]:
        """Stop nothing for a snapshot, because nothing may be started again afterwards."""
        docker.identify()
        self._require_stopped(docker)  # Before anything is changed.
        self._require_no_tool(docker)
        self._require_complete_data(docker)
        self._require_stopped(docker)  # Somebody may have started one in the meantime.
        return []

    def _require_stopped(self, docker: engine.Docker) -> None:
        if _active(self._services(docker)):
            raise HomeStackError(_STOP_FIRST)

    def _resume(self, docker: engine.Docker, names: list[str]) -> list[str]:
        return [f"{_names(names)} {_verb(names, 'was', 'were')} not started again."] if names else []
