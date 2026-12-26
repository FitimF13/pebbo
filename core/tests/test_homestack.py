"""The home stack's lifecycle, against a recorded Docker and a Home Assistant fixture on loopback.

Nothing here starts a container or leaves this computer. People, passwords and tokens are synthetic.
"""

import base64
import contextlib
import errno
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import struct
import tarfile
import tempfile
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs

import pytest
from folders import move_folder

from pebbo import netguard, restored
from pebbo.homestack import HomeStackError, Settings, helper, images, layout, lock
from pebbo.homestack import __main__ as cli
from pebbo.homestack import docker as engine
from pebbo.homestack import stack as stack_module
from pebbo.homestack.container import snapshot
from pebbo.homestack.docker import Completed, NotLocal, Service
from pebbo.homestack.homeassistant import Client, HomeAssistantError, responds
from pebbo.homestack.stack import UnreleasedStack as HomeStack
from pebbo.setup import doctor
from pebbo.setup.home import HomeStack as SetupStack
from pebbo.setup.home import SetupError
from pebbo.setup.install import DATABASE, SetupOptions, run_setup

PROJECT = "pebbo-home"
SANDBOX, GATEWAY, HOME_ASSISTANT, MUSIC_ASSISTANT = layout.SERVICES
SEALED = f"{PROJECT}_sealed"
REFERENCES = [image.reference for image in images.IMAGES]
ROUTE = "There is a route to 203.0.113.1."
BOTH = "Home Assistant and Music Assistant"
UNSEALED = "The home stack's network is not shown to be sealed off from the internet."
LOGS = "See: docker compose logs sandbox"
STOP_NOW = "Stop the stack now: uv run python -m pebbo.homestack stop"
INSIDE = "The check inside the sealed network did not pass."
UNKNOWN = (
    "Docker did not say which containers of the home stack run. They may be running, and nothing "
    "shows that they are sealed."
)
NOT_CONFIRMED = (
    f"{BOTH} are not confirmed to be stopped and may still run with a way out. Stop them in Docker "
    "yourself, or stop Docker."
)
# A stop that gives 30 seconds, and one that gives each service its own time.
URGENT = (30, ["homeassistant", "music-assistant"])
GENTLE = (None, ["homeassistant", "music-assistant"])
ENDPOINT = "unix:///run/synthetic/docker.sock"
ENGINE_ID = ["docker", "info", "--format", "{{.ID}}"]
REQUIREMENTS = "Docker Engine 28.3.3 or newer with Docker Compose 2.20 or newer"
OWN_NAME = re.compile(r"Pebbo [0-9a-f]{8}")


# --- a Home Assistant that answers what setup asks ---


class HomeAssistant:
    """The state of a new Home Assistant, as far as setup touches it."""

    def __init__(self) -> None:
        self.port = 0
        self.version = images.HOME_ASSISTANT.version
        # As seeded by the home stack: the location and analytics steps never run.
        self.done = {"user": False, "core_config": True, "analytics": True, "integration": False}
        self.account: dict[str, str] = {}
        self.codes: set[str] = set()
        self.sessions: dict[str, str] = {}
        self.revoked: list[str] = []
        self.long_lived: dict[str, dict[str, Any]] = {}
        self.deleted: list[str] = []
        # Whether the last first-run step completes when asked to.
        self.finishes = True
        self.components = ["frontend", "conversation"]
        self.region: dict[str, str] = {}
        self.client_ids: set[str] = set()
        self.masked: list[bool] = []
        self.websocket = True
        self._count = 0

    def fresh(self, prefix: str) -> str:
        self._count += 1
        return f"{prefix}-{self._count}-" + "s" * 150

    @property
    def onboarded(self) -> bool:
        return all(self.done.values())

    def names(self) -> list[str]:
        return [entry["name"] for entry in self.long_lived.values()]

    def add_token(self, name: str) -> str:
        """A long-lived access token someone made in Home Assistant, not Pebbo."""
        token = self.fresh("long-lived")
        self.long_lived[token] = {"id": self.fresh("id"), "name": name, "lifespan": 365}
        return token


_WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _handler(home: HomeAssistant) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _json(self, status: int, body: Any = None) -> None:
            raw = b"" if body is None else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _body(self) -> dict[str, Any]:
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.headers.get("Content-Type") == "application/x-www-form-urlencoded":
                return {key: values[0] for key, values in parse_qs(raw.decode()).items()}
            loaded: dict[str, Any] = json.loads(raw) if raw else {}
            return loaded

        def _bearer(self) -> str:
            return (self.headers.get("Authorization") or "").removeprefix("Bearer ")

        def _signed_in(self) -> bool:
            return self._bearer() in home.long_lived or self._bearer() in home.sessions

        def _code(self) -> str:
            code = home.fresh("code")
            home.codes.add(code)
            return code

        def do_GET(self) -> None:
            if self.path == "/manifest.json":
                self._json(200, {"name": "Home Assistant"})
            elif self.path == "/api/onboarding":
                steps = [{"step": step, "done": done} for step, done in home.done.items()]
                self._json(200, steps)
            elif self.path == "/api/websocket" and home.websocket:
                self._websocket()
            elif self.path == "/api/" and self._signed_in():
                self._json(200, {"message": "API running."})
            elif self.path == "/api/config" and self._signed_in():
                configuration = {"version": home.version, "components": home.components, **home.region}
                self._json(200, configuration)
            elif self.path.startswith("/api/"):
                self._json(401 if self.path != "/api/websocket" else 404)
            else:
                self._json(404)

        def do_POST(self) -> None:
            body = self._body()
            if "client_id" in body:
                home.client_ids.add(str(body["client_id"]))
            if self.path == "/api/onboarding/users":
                if home.done["user"]:
                    self._json(403)
                    return
                home.account = {key: str(body[key]) for key in ("name", "username", "password", "language")}
                home.done["user"] = True
                self._json(200, {"auth_code": self._code()})
            elif self.path == "/auth/login_flow":
                self._json(200, {"type": "form", "flow_id": "login-1", "step_id": "init"})
            elif self.path == "/auth/login_flow/login-1":
                known = home.account and all(
                    body.get(key) == home.account[key] for key in ("username", "password")
                )
                if known:
                    self._json(200, {"type": "create_entry", "result": self._code()})
                else:
                    self._json(200, {"type": "form", "errors": {"base": "invalid_auth"}})
            elif self.path == "/auth/token":
                if body.get("grant_type") != "authorization_code" or body.get("code") not in home.codes:
                    self._json(400, {"error": "invalid_request"})
                    return
                home.codes.discard(str(body["code"]))
                access, refresh = home.fresh("access"), home.fresh("refresh")
                home.sessions[access] = refresh
                self._json(200, {"access_token": access, "refresh_token": refresh, "token_type": "Bearer"})
            elif self.path == "/auth/revoke":
                home.revoked.append(str(body.get("token")))
                home.sessions = {
                    access: refresh
                    for access, refresh in home.sessions.items()
                    if refresh != body.get("token")
                }
                self._json(200)
            elif self.path == "/api/onboarding/integration" and self._bearer() in home.sessions:
                home.done["integration"] = home.finishes
                self._json(200, {"auth_code": self._code()})
            elif self.path == "/api/config/config_entries/flow" and self._signed_in():
                if body.get("handler") != "mcp_server":
                    self._json(404)
                elif "mcp_server" in home.components:
                    self._json(200, {"type": "abort", "reason": "single_instance_allowed"})
                else:
                    self._json(200, {"type": "form", "flow_id": "mcp-1", "step_id": "user"})
            elif self.path == "/api/config/config_entries/flow/mcp-1" and self._signed_in():
                home.components.append("mcp_server")
                self._json(200, {"type": "create_entry", "title": "Assist"})
            else:
                self._json(401)

        # WebSocket, by hand: pings and split messages included, as a real server may send them.

        def _frame(self, opcode: int, payload: bytes, final: bool = True) -> None:
            head = (0x80 if final else 0) | opcode
            if len(payload) < 126:
                header = struct.pack("!BB", head, len(payload))
            else:
                header = struct.pack("!BBH", head, 126, len(payload))
            self.wfile.write(header + payload)

        def _send(self, message: dict[str, Any]) -> None:
            raw = json.dumps(message).encode()
            self._frame(0x9, b"ping")
            self._frame(0x1, raw[: len(raw) // 2], final=False)
            self._frame(0x0, raw[len(raw) // 2 :])

        def _receive(self) -> dict[str, Any] | None:
            while True:
                head = self.rfile.read(2)
                if len(head) < 2:
                    return None
                size = head[1] & 0x7F
                if size == 126:
                    (size,) = struct.unpack("!H", self.rfile.read(2))
                home.masked.append(bool(head[1] & 0x80))
                mask = self.rfile.read(4)
                payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(self.rfile.read(size)))
                if head[0] & 0x0F == 0x8:
                    return None
                if head[0] & 0x0F == 0x1:
                    loaded: dict[str, Any] = json.loads(payload)
                    return loaded

        def _websocket(self) -> None:
            key = self.headers.get("Sec-WebSocket-Key") or ""
            digest = hashlib.sha1((key + _WEBSOCKET_GUID).encode(), usedforsecurity=False).digest()
            self.send_response(101, "Switching Protocols")
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", base64.b64encode(digest).decode())
            self.end_headers()
            self.close_connection = True
            self._send({"type": "auth_required", "ha_version": home.version})
            hello = self._receive()
            if hello is None or hello.get("access_token") not in home.sessions:
                self._send({"type": "auth_invalid", "message": "Invalid access token"})
                self._receive()  # until the client hangs up, so its last answer is not cut off
                return
            self._send({"type": "auth_ok", "ha_version": home.version})
            while (command := self._receive()) is not None:
                answer: dict[str, Any] = {"id": command.get("id"), "type": "result", "success": True}
                if command.get("type") == "auth/long_lived_access_token":
                    self._send({"id": 4711, "type": "event"})  # something unrelated in between
                    if command["client_name"] in home.names():
                        # Home Assistant allows a name once per account.
                        answer.update(success=False, error={"code": "unknown_error"})
                    else:
                        token = home.fresh("long-lived")
                        entry = {"name": command["client_name"], "lifespan": command["lifespan"]}
                        home.long_lived[token] = {"id": home.fresh("id"), **entry}
                        answer["result"] = token
                elif command.get("type") == "auth/refresh_tokens":
                    listed = [
                        {"id": entry["id"], "client_name": entry["name"], "type": "long_lived_access_token"}
                        for entry in home.long_lived.values()
                    ]
                    session = {"id": "session", "client_name": None, "type": "normal", "is_current": True}
                    answer["result"] = [session, *listed]
                elif command.get("type") == "auth/delete_refresh_token":
                    wanted = command["refresh_token_id"]
                    kept = {token: entry for token, entry in home.long_lived.items() if entry["id"] != wanted}
                    if len(kept) == len(home.long_lived):
                        answer.update(success=False, error={"code": "invalid_token_id"})
                    home.long_lived = kept
                    home.deleted.append(wanted)
                elif command.get("type") == "config/core/update":
                    home.region = {"time_zone": command["time_zone"], "language": command["language"]}
                else:
                    answer["success"] = False
                self._send(answer)

    return Handler


@pytest.fixture
def home() -> Iterator[HomeAssistant]:
    state = HomeAssistant()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    server.daemon_threads = True
    state.port = server.server_address[1]
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield state
    server.shutdown()
    server.server_close()


# --- a Docker that answers the command lines the home stack sends ---


class Docker:
    """Keeps every command line and answers like Docker would, without running anything."""

    def __init__(self) -> None:
        # Every command line, without the engine it names, which is kept in ``hosts``.
        self.calls: list[list[str]] = []
        self.hosts: list[str] = []
        self.compose_version: str | None = "2.39.1"  # None: Docker is not installed
        self.engine = True
        self.engine_id = "synthetic-original"
        self.engine_version = "28.3.3"
        self.registry = True
        self.images: set[str] = set()
        self.containers: dict[str, dict[str, str]] = {}
        self.unhealthy: set[str] = set()
        # The sandbox ends as soon as it starts, and Docker keeps starting it again.
        self.ending = False
        # Containers that Docker cannot stop.
        self.stuck: set[str] = set()
        # Services that are not ready, or do not even run, after a start.
        self.crashing: set[str] = set()
        # How many of the next questions for the stack's containers fail. -1: every one.
        self.silent = 0
        # The same, but only once a command such as "up" or "stop" ran.
        self.silent_after: dict[str, int] = {}
        # How many of the next questions for the engine's ID get no answer. -1: every one.
        self.unreadable = 0
        # The same, but only once "up", "start", "restart", "stop" or the snapshot tool ran.
        self.unreadable_after: dict[str, int] = {}
        # The ID of the daemon that answers once those questions are over, if it is another one.
        self.replaced_by: str | None = None
        # What the engine says when it cannot be used.
        self.excuse = "Cannot connect to the Docker daemon."
        # What ``docker compose restart`` and ``start`` answer.
        self.refuses: set[str] = set()
        # The folder the containers belong to, which Compose notes on each of them.
        self.folder = ""
        self.sandbox_ports: dict[str, Any] = {}
        # The gateway's ports on this computer, and which one inside each leads to.
        self.published: dict[str, str] = {}
        # What Docker itself added to the environment of a container.
        self.environment: dict[str, list[str]] = {}
        # Instead of running the snapshot tool: what it printed before it ended with an error.
        self.tool_printed: str | None = None
        # Its container works on although the command ended.
        self.leaves_tool = False
        self.internal = True
        self.shared = True
        self.host_ip = "127.0.0.1"
        self.report: dict[str, Any] = {"sealed": True, "problems": []}
        self.configuration_valid = True
        # Which of the two services ran while the snapshot tool did.
        self.warm: list[list[str]] = []
        self._tick = 0

    def compose(self, command: str) -> list[list[str]]:
        """The arguments of every recorded ``docker compose <command>``."""
        found = []
        for line in self.calls:
            rest = line[8:] if line[1:3] == ["compose", "--project-name"] else []
            rest = rest[2:] if rest[:2] == ["--profile", "tools"] else rest
            if rest[:1] == [command]:
                found.append(rest[1:])
        return found

    def stops(self) -> list[tuple[int | None, list[str]]]:
        """Every ``docker stop``: the seconds it gives, and the containers."""
        found: list[tuple[int | None, list[str]]] = []
        for line in self.calls:
            if line[1] == "stop":
                timed = line[2] == "-t"
                names = [word.removeprefix("id-") for word in line[4 if timed else 2 :]]
                found.append((int(line[3]) if timed else None, names))
        return found

    def tools(self) -> list[str]:
        """What the snapshot tool was asked to do, in order."""
        return [rest[8] for rest in (line[8:] for line in self.calls) if rest[:2] == ["--profile", "tools"]]

    def changes(self) -> list[list[str]]:
        """Every recorded command line that is not a mere question."""
        questions = (
            ["compose", "version"],
            ["version", "--format"],
            ["info", "--format"],
            ["image", "inspect"],
        )
        asked = [line for line in self.calls if line[1:3] not in questions and line[2] != "inspect"]
        return [line for line in asked if line[1] not in ("ps", "exec")]

    def _started(self) -> str:
        self._tick += 1
        return (datetime(2027, 1, 1) + timedelta(seconds=self._tick)).isoformat() + ".123456789Z"

    def _run(self, name: str) -> None:
        if self.containers.get(name, {}).get("State") != "running":
            self.containers[name] = {"State": "running", "Health": "healthy", "StartedAt": self._started()}
        self.containers[name]["Health"] = "unhealthy" if name in self.unhealthy else "healthy"
        if name in self.crashing:
            self.containers[name].update(State="restarting", Health="")

    def restart_alone(self, name: str) -> None:
        self.containers[name]["StartedAt"] = self._started()

    def __call__(
        self, arguments: Sequence[str], cwd: Path | None, timeout: float, keep: int | None = None
    ) -> Completed:
        # No command goes to the engine that the client's own settings would choose.
        assert list(arguments[:2]) == ["docker", "--host"] and timeout > 0
        self.hosts.append(arguments[2])
        line = ["docker", *arguments[3:]]
        self.calls.append(line)
        # Whatever changes something holds the lock of the stack too.
        assert keep is not None or self.changes()[-1:] != [line]
        if self.compose_version is None:
            return Completed(127, "", "not installed")
        if line[1:3] == ["compose", "version"]:
            return Completed(0, self.compose_version + "\n")
        if not self.engine:
            return Completed(1, "", self.excuse)
        if line[1] == "version":
            return Completed(0, self.engine_version + "\n")
        if line[1:] == ["info", "--format", "{{.ID}}"]:
            if self.unreadable:
                self.unreadable -= 1
                if not self.unreadable and self.replaced_by is not None:
                    self.engine_id = self.replaced_by
                return Completed(1, "", "Error response from daemon: synthetic")
            return Completed(0, self.engine_id + "\n")
        if line[1:3] == ["image", "inspect"]:
            has = line[-1] in self.images
            return Completed(0, "") if has else Completed(1, "", f"Error: No such image: {line[-1]}")
        if line[1] == "pull":
            if self.registry:
                self.images.add(line[-1])
            return Completed(0 if self.registry else 1, "")
        if line[1:3] == ["network", "inspect"]:
            return Completed(0, json.dumps([{"Name": line[3], "Internal": self.internal}]))
        if line[1] == "ps":
            label = f"label=com.docker.compose.project={PROJECT}"
            assert line[2:] == ["--all", "--quiet", "--no-trunc", "--filter", label]
            if self.silent:
                self.silent -= 1
                return Completed(1, "", "Error response from daemon: synthetic")
            return Completed(0, "".join(f"id-{name}\n" for name in self.containers))
        if line[1:3] == ["container", "inspect"]:
            return Completed(0, json.dumps([self._container(word.removeprefix("id-")) for word in line[3:]]))
        if line[1] == "exec":
            return self._exec(line[2].removeprefix("id-"), line[3:])
        if line[1] == "stop":
            self.silent = self.silent_after.pop("stop", self.silent)
            self.unreadable = self.unreadable_after.pop("stop", self.unreadable)
            return self._stop([word.removeprefix("id-") for word in line[4 if line[2] == "-t" else 2 :]])
        assert line[1:8] == [
            "compose",
            "--project-name",
            PROJECT,
            "--file",
            "compose.yaml",
            "--ansi",
            "never",
        ]
        assert cwd is not None
        if not (cwd / "compose.yaml").is_file():
            return Completed(1, "", "no configuration file provided")
        if "broken" in (cwd / "compose.yaml").read_text(encoding="utf-8"):
            return Completed(15, "", "yaml: synthetic")
        return self._compose(line[8:], cwd)

    def _exec(self, name: str, command: list[str]) -> Completed:
        if self.containers.get(name, {}).get("State") != "running":
            return Completed(1, "", "container is not running")
        if name == SANDBOX:
            return Completed(0 if self.report["sealed"] else 1, json.dumps(self.report) + "\n")
        assert name == HOME_ASSISTANT and "check_config" in command
        return Completed(0 if self.configuration_valid else 1, "")

    def _stop(self, names: list[str]) -> Completed:
        for name in names:
            if name not in self.stuck:
                self.containers[name].update(State="exited", Health="")
        return Completed(1 if self.stuck & set(names) else 0, "")

    def _container(self, name: str) -> dict[str, Any]:
        published = {
            f"{inside}/tcp": [{"HostIp": self.host_ip, "HostPort": outside}]
            for outside, inside in self.published.items()
        }
        joined = name in (HOME_ASSISTANT, MUSIC_ASSISTANT)
        networks = {SANDBOX: [SEALED], GATEWAY: [f"{PROJECT}_edge", SEALED]}.get(name, [])
        both = [name for variable in layout.PROXY_VARIABLES for name in (variable, variable.lower())]
        container = self.containers[name]
        described: dict[str, Any] = {
            "Id": f"id-{name}",
            "State": {
                "Status": container["State"],
                "StartedAt": container["StartedAt"],
                **({"Health": {"Status": container["Health"]}} if container["Health"] else {}),
            },
            # As the compose file sets them: every proxy variable is there and empty.
            "Config": {
                "Image": REFERENCES[1] if name == MUSIC_ASSISTANT else REFERENCES[0],
                "Env": ["PATH=/usr/local/bin", *(f"{entry}=" for entry in both)],
                "Labels": {
                    "com.docker.compose.project": PROJECT,
                    "com.docker.compose.service": name,
                    "com.docker.compose.project.working_dir": self.folder,
                    "com.docker.compose.oneoff": "True" if name == "snapshot" else "False",
                },
            },
            "HostConfig": {
                "NetworkMode": "container:id-sandbox" if joined and self.shared else "bridge",
                "Privileged": False,
                "PortBindings": {GATEWAY: published, SANDBOX: self.sandbox_ports}.get(name, {}),
                "Dns": [] if joined else ["127.0.0.1"],
            },
            # Unlike the configuration above, only what is open right now.
            "NetworkSettings": {
                "Networks": {network: {} for network in networks},
                "Ports": published if name == GATEWAY and container["State"] == "running" else {},
            },
        }
        described["Config"]["Env"] += self.environment.get(name, [])
        return described

    def _compose(self, rest: list[str], cwd: Path) -> Completed:
        command, names = rest[0], rest[1:]
        after = "tool" if command == "--profile" else command
        self.unreadable = self.unreadable_after.pop(after, self.unreadable)
        if command == "up":
            assert names[names.index("--pull") + 1] == "never"
            self.folder = str(cwd)
            composed = (cwd / "compose.yaml").read_text(encoding="utf-8")
            self.published = dict(re.findall(r'- "127\.0\.0\.1:(\d+):(\d+)"', composed))
            self.silent = self.silent_after.pop("up", self.silent)
            # Pebbo's own containers run in the image of Home Assistant.
            if images.HOME_ASSISTANT.reference not in self.images:
                return Completed(1, "", "No such image")
            if self.ending:
                self.containers[SANDBOX] = {"State": "restarting", "Health": "", "StartedAt": self._started()}
                return Completed(1, "", "dependency failed to start")
            self._run(SANDBOX)
            if SANDBOX in self.unhealthy:
                # What ran before keeps running: Docker stops nothing because of a failed check.
                return Completed(1, "", "dependency failed to start")
            wanted = [GATEWAY, HOME_ASSISTANT, MUSIC_ASSISTANT]
            if images.MUSIC_ASSISTANT.reference not in self.images:
                wanted.remove(MUSIC_ASSISTANT)
            for name in wanted:
                self._run(name)
            (cwd / "homeassistant" / ".HA_VERSION").write_text(
                images.HOME_ASSISTANT.version, encoding="utf-8"
            )
            return Completed(1 if self.unhealthy or self.crashing or len(wanted) < 3 else 0, "")
        if command in self.refuses:
            return Completed(1, "", "synthetic")
        if command in ("start", "restart"):
            for name in names:
                if command == "restart":
                    self.containers[name]["State"] = "exited"
                self._run(name)
            return Completed(0, "")
        assert rest[:7] == ["--profile", "tools", "run", "--rm", "--no-deps", "--no-TTY", "snapshot"]
        self.warm.append(
            [
                name
                for name in (HOME_ASSISTANT, MUSIC_ASSISTANT)
                if self.containers.get(name, {}).get("State") == "running"
            ]
        )
        if self.leaves_tool:
            self.containers["snapshot"] = {"State": "running", "Health": "", "StartedAt": "synthetic"}
        if self.tool_printed is not None:
            return Completed(1, self.tool_printed)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = snapshot.main(rest[7:], cwd)
        return Completed(code, printed.getvalue())


@pytest.fixture
def docker() -> Docker:
    return Docker()


@pytest.fixture(autouse=True)
def music(monkeypatch: pytest.MonkeyPatch, docker: Docker) -> dict[str, bool]:
    """What answers on loopback: a service whose container runs, and Music Assistant only if ``up``.

    Music Assistant's port is fixed, so no test may really use it.
    """
    answers = {"up": True}

    def fake(port: int, path: str, timeout: float = 5.0) -> bool:
        name = MUSIC_ASSISTANT if (port, path) == (8095, "/info") else HOME_ASSISTANT
        assert name == MUSIC_ASSISTANT or path == "/manifest.json"
        running = docker.containers.get(name, {}).get("State") == "running"
        return running and (answers["up"] or name == HOME_ASSISTANT)

    monkeypatch.setattr(stack_module, "responds", fake)
    # The gateway itself is tested in test_homestack_gateway.py.
    monkeypatch.setattr(stack_module, "browser_problems", lambda settings: [])
    return answers


def stamps() -> Callable[[], str]:
    count = iter(range(1, 1000))
    return lambda: f"20270101T{next(count):06d}Z"


def make(
    docker: Docker,
    home: HomeAssistant,
    *,
    free: bool | Callable[[int], bool] = True,
    page_port: int = layout.PAGE_PORT,
    language: str = "de",
    endpoint: Callable[[], str] = lambda: ENDPOINT,
    posix: bool | None = None,
) -> HomeStack:
    return HomeStack(
        Settings(port=home.port, page_port=page_port),
        language=language,
        runner=docker,
        endpoint=endpoint,
        has_docker=lambda: docker.compose_version is not None,
        port_free=free if callable(free) else lambda port: free,
        stamp=stamps(),
        sleep=lambda seconds: None,
        patience=0.0,
        posix=posix,
    )


def remote() -> str:
    raise NotLocal("Docker is set to an engine that is not on this computer (a synthetic setting).")


def tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()
    }


# What a command that did nothing leaves in a data directory: the lock file, empty.
LOCK_ONLY = {"home-stack.lock": b""}


def secret(directory: Path, name: str) -> str:
    return (directory / "secrets" / name).read_text(encoding="utf-8")


# --- plan ---


def test_plan_names_every_step_and_download_and_changes_nothing(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    docker.compose_version = None
    steps = make(docker, home).plan(tmp_path)

    hosts = "ghcr.io and pkg-containers.githubusercontent.com"
    assert steps == [
        f"Docker is not installed. Install {REQUIREMENTS}; Pebbo does not.",
        f"Write the home stack's files to {tmp_path / 'home-stack'}.",
        f"Download Home Assistant {images.HOME_ASSISTANT.version} (about 692 MB) from {hosts}, "
        "unless Docker has it already.",
        f"Download Music Assistant {images.MUSIC_ASSISTANT.version} (about 758 MB) from {hosts}, "
        "unless Docker has it already.",
        "Start Home Assistant and Music Assistant for this computer only, on "
        f"http://127.0.0.1:{home.port} and http://127.0.0.1:8095, without a way to the internet, "
        "and the local page to look after them in a browser on http://127.0.0.1:8124.",
        'Create the Home Assistant account "owner", keep its first password in '
        f"{tmp_path / 'home-stack' / 'secrets' / 'home-assistant-first-login.txt'}, switch on its MCP "
        "server and give Pebbo its own access token.",
    ]
    assert list(tmp_path.iterdir()) == []
    assert docker.calls == []
    assert home.account == {} and home.client_ids == set()


def test_plan_refuses_a_target_inside_a_home_stack_as_install_does(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    nested = tmp_path / "home-stack" / "homeassistant"
    before, asked = tree(tmp_path), len(docker.calls)

    steps = stack.plan(nested)

    assert steps == ["Choose a data directory outside the existing home stack."]
    with pytest.raises(HomeStackError, match=re.escape(steps[0])):
        stack.install(nested)
    assert tree(tmp_path) == before and len(docker.calls) == asked


def test_plan_runs_no_docker_command_and_names_every_possible_download(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    directory = tmp_path / "home-stack"
    asked, before = len(docker.calls), tree(tmp_path)

    assert stack.plan(tmp_path) == []

    # A stopped stack: the plan cannot know what Docker still has, so it says what may happen.
    for container in docker.containers.values():
        container.update(State="exited", Health="")
    steps = stack.plan(tmp_path)
    assert [step.split(" (")[0] for step in steps] == [
        f"Download Home Assistant {images.HOME_ASSISTANT.version}",
        f"Download Music Assistant {images.MUSIC_ASSISTANT.version}",
        "Start Home Assistant and Music Assistant for this computer only, on "
        f"http://127.0.0.1:{home.port} and http://127.0.0.1:8095, without a way to the internet, "
        "and the local page to look after them in a browser on http://127.0.0.1:8124.",
    ]
    assert all(step.endswith("unless Docker has it already.") for step in steps[:2])

    # A running stack that an update of Pebbo gives another Home Assistant.
    for name in docker.containers:
        docker.containers[name].update(State="running", Health="healthy")
    compose = directory / "compose.yaml"
    earlier = compose.read_text(encoding="utf-8").replace(images.HOME_ASSISTANT.digest, "sha256:" + "0" * 64)
    compose.write_text(earlier, encoding="utf-8", newline="\n")
    steps = stack.plan(tmp_path)
    assert [step.split(" (")[0] for step in steps] == [
        f"Write the home stack's files to {directory}.",
        f"Download Home Assistant {images.HOME_ASSISTANT.version}",
        "Start Home Assistant and Music Assistant for this computer only, on "
        f"http://127.0.0.1:{home.port} and http://127.0.0.1:8095, without a way to the internet, "
        "and the local page to look after them in a browser on http://127.0.0.1:8124.",
    ]

    assert len(docker.calls) == asked
    compose.write_text(before["home-stack/compose.yaml"].decode(), encoding="utf-8", newline="\n")
    assert tree(tmp_path) == before


def test_plan_notices_a_token_that_home_assistant_no_longer_accepts(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    renew = ["Give Pebbo a new access token for Home Assistant, because it has no valid one."]

    home.long_lived.clear()  # revoked in Home Assistant
    assert stack.plan(tmp_path) == renew
    assert home.sessions == {} and home.long_lived == {}  # asking changed nothing

    stack.install(tmp_path)
    assert stack.plan(tmp_path) == []
    (tmp_path / "home-stack" / "secrets" / "home-assistant-token").unlink()
    assert stack.plan(tmp_path) == renew


# --- only this computer's own Docker ---


def test_no_command_reaches_docker_when_its_engine_is_not_on_this_computer(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    make(docker, home).install(tmp_path)
    asked, before = len(docker.calls), tree(tmp_path)
    stack = make(docker, home, endpoint=remote)

    assert stack.plan(tmp_path)[0].startswith("Docker is set to an engine that is not on this computer")
    for action in ("install", "start", "stop", "restart", "status", "snapshot"):
        with pytest.raises(HomeStackError, match="not on this computer"):
            getattr(stack, action)(tmp_path)
    with pytest.raises(HomeStackError, match="not on this computer"):
        stack.restore(tmp_path, "any")
    (check,) = [check for check in stack.check(tmp_path) if check.id == "home_stack_docker"]
    assert check.status == "error" and "not on this computer" in check.message
    assert stack.check(tmp_path)[-1] == check

    assert len(docker.calls) == asked
    assert tree(tmp_path) == before
    assert all(container["State"] == "running" for container in docker.containers.values())


@pytest.mark.parametrize("change", ["endpoint", "daemon", "unknown"])
def test_another_local_engine_cannot_use_installed_data(
    tmp_path: Path, docker: Docker, home: HomeAssistant, change: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    name = stack.snapshot(tmp_path)
    before = tree(tmp_path)
    other = Docker()
    other.images.update(docker.images)
    endpoint = "unix:///another/synthetic.sock" if change == "endpoint" else ENDPOINT
    if change != "endpoint":
        other.engine_id = "synthetic-replacement" if change == "daemon" else ""
    switched = make(other, home, endpoint=lambda: endpoint)
    for action in ("snapshot", "restore", "install", "start", "stop", "restart", "status"):
        with pytest.raises(HomeStackError, match="Docker engine") as refused:
            getattr(switched, action)(tmp_path, *([name] if action == "restore" else []))
        assert endpoint not in str(refused.value) and "synthetic-" not in str(refused.value)
    assert any(c.id == "home_stack_docker" and c.status == "error" for c in switched.check(tmp_path))
    if change == "endpoint":
        assert "Docker engine" in switched.plan(tmp_path)[0] and other.calls == []
    assert other.changes() == [] and states(docker) == ["running"] * 2 and tree(tmp_path) == before
    stack.stop(tmp_path)


PERMIT_FILE = ".helper-20270101T000000Z-0123456789abcdef"


def test_status_of_a_folder_that_never_held_a_stack_is_empty_and_asks_nothing(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    # Whatever Docker is set to: nothing is there to ask about.
    for stack in (make(docker, home), make(docker, home, endpoint=remote)):
        assert stack.status(tmp_path) == [] and stack.status(tmp_path / "missing") == []
    assert docker.calls == [] and list(tmp_path.iterdir()) == []

    # A folder alone, or the private copy of a record that a killed first install left, is no stack.
    (tmp_path / "home-stack").mkdir()
    (tmp_path / "home-stack" / ".pebbo-pending-synthetic").write_bytes(b"")
    before = tree(tmp_path)
    assert make(docker, home).status(tmp_path) == []
    assert docker.calls == [] and tree(tmp_path) == before


def test_a_first_install_without_a_usable_engine_id_says_nothing_about_services(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    docker.engine_id = ""
    with pytest.raises(HomeStackError, match="did not provide a usable ID") as raised:
        make(docker, home).install(tmp_path)
    assert BOTH not in str(raised.value)
    assert docker.changes() == [] and tree(tmp_path) == LOCK_ONLY


@pytest.mark.parametrize(
    "left",
    [
        "compose.yaml",
        ".pebbo-project",
        "homeassistant/",
        "music-assistant/",
        "secrets/",
        "backups/",
        "replaced/",
        ".restore-synthetic/",
        PERMIT_FILE,
    ],
)
def test_status_gives_no_all_clear_for_what_is_left_of_a_stack_without_its_engine_record(
    tmp_path: Path, docker: Docker, home: HomeAssistant, left: str
) -> None:
    directory = tmp_path / "home-stack"
    directory.mkdir()
    if left.endswith("/"):
        (directory / left).mkdir()
    elif left == PERMIT_FILE:
        note = {"work": "restore", "endpoint": ENDPOINT, "project": PROJECT}
        (directory / left).write_text(json.dumps(note), encoding="utf-8")
    else:
        (directory / left).write_text(f"{PROJECT}\n" if left == ".pebbo-project" else "", encoding="utf-8")
    before = tree(tmp_path), folders(tmp_path)
    stack = make(docker, home)

    # Without a record of its project nothing is asked, and without one of its engine nothing is
    # taken over. Either way the answer is not an empty list.
    refusal = "The original Docker engine is not recorded|project name cannot be read"
    with pytest.raises(HomeStackError, match=refusal):
        stack.status(tmp_path)

    assert docker.changes() == [] and (tree(tmp_path), folders(tmp_path)) == before


def test_status_asks_docker_about_a_first_install_that_stopped_after_its_engine_record(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    directory = tmp_path / "home-stack"
    directory.mkdir()
    layout.bind_engine(directory, PROJECT, ENDPOINT, docker.engine_id)
    before = tree(tmp_path)

    assert make(docker, home).status(tmp_path) == []
    assert [line[1] for line in docker.calls] == ["info", "ps", "info"]

    docker.engine_id = "replacement"
    with pytest.raises(HomeStackError, match="Docker engine has changed"):
        make(docker, home).status(tmp_path)
    assert docker.changes() == [] and tree(tmp_path) == before


def test_status_reports_a_lost_engine_record_and_an_interrupted_restore_that_docker_does_not_answer_for(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    stack.stop(tmp_path)
    directory = tmp_path / "home-stack"

    # A restore that was cut off: one folder moved aside, its marker and its permit still there.
    (directory / ".restore-synthetic").mkdir()
    (directory / HOME_ASSISTANT).rename(directory / ".restore-synthetic" / HOME_ASSISTANT)
    note = {"work": "restore", "endpoint": ENDPOINT, "project": PROJECT}
    (directory / PERMIT_FILE).write_text(json.dumps(note), encoding="utf-8")
    (directory / f"{PERMIT_FILE}.taken").mkdir()
    before, changes = (tree(tmp_path), folders(tmp_path)), docker.changes()

    with pytest.raises(HomeStackError, match=r"may be running or was interrupted.*Do not move or delete"):
        stack.status(tmp_path)

    # Docker does not answer: nothing says that the helper has ended.
    docker.engine = False
    asked = len(docker.calls)
    with pytest.raises(HomeStackError, match="did not provide a usable ID"):
        stack.status(tmp_path)
    assert docker.calls[asked:] == [ENGINE_ID] * (1 + engine.IDENTITY_RETRIES)
    found = {check.id: check for check in stack.check(tmp_path)}
    work = found["home_stack_work"]
    assert work.status == "error" and "Do not move or delete" in work.fix
    assert found["home_stack_data"].status == "error"

    # The engine record is gone: the stack is still there, and nothing is taken over.
    docker.engine = True
    (directory / ".pebbo-engine").unlink()
    with pytest.raises(HomeStackError, match="The original Docker engine is not recorded"):
        stack.status(tmp_path)
    assert docker.changes() == changes
    (directory / ".pebbo-engine").write_bytes(before[0]["home-stack/.pebbo-engine"])
    assert (tree(tmp_path), folders(tmp_path)) == before


def test_a_damaged_permit_is_never_removed_and_blocks_until_the_owner_moves_it_out(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    stack.stop(tmp_path)
    permit = tmp_path / "home-stack" / PERMIT_FILE
    permit.write_bytes(b"synthetic: not a permit")

    for action in ("start", "restart", "install", "snapshot"):
        with pytest.raises(HomeStackError, match=r"permit cannot be read.*Do not move or delete"):
            getattr(stack, action)(tmp_path)
    with pytest.raises(HomeStackError, match="may be running or was interrupted"):
        stack.status(tmp_path)
    assert permit.read_bytes() == b"synthetic: not a permit" and states(docker) == ["exited"] * 2

    # Moved out by the owner: a container that still works is seen in Docker all the same.
    permit.rename(tmp_path / "kept-permit")
    docker.containers["snapshot"] = {"State": "running", "Health": "", "StartedAt": "synthetic"}
    with pytest.raises(HomeStackError, match="still runs in Docker"):
        stack.start(tmp_path)
    assert states(docker) == ["exited"] * 2
    docker.containers["snapshot"].update(State="exited")
    stack.start(tmp_path)
    assert states(docker) == ["running"] * 2


def previous_version(directory: Path) -> None:
    """Take away what only this version writes: the version before it kept no such records."""
    for name in (".pebbo-engine", ".pebbo-project"):
        (directory / name).unlink()


def previous_start(docker: Docker, directory: Path) -> None:
    """The command of the previous version's ``start``, which knew no record of an engine."""
    project = ["compose", "--project-name", PROJECT, "--file", "compose.yaml", "--ansi", "never"]
    up = ["up", "--detach", "--pull", "never", "--no-build", "--wait", "--wait-timeout", "900"]
    assert docker(["docker", "--host", ENDPOINT, *project, *up], directory, 960, 1).ok


def test_a_stack_that_the_previous_version_stopped_is_recorded_once_that_version_started_it(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    first = stack.install(tmp_path)
    stack.stop(tmp_path)
    directory = tmp_path / "home-stack"
    previous_version(directory)
    before, changes = (tree(tmp_path), folders(tmp_path)), docker.changes()

    # Stopped containers do not show that this engine is the one the stack runs on. Nothing is
    # started, nothing is taken over, and no snapshot is asked for that could not exist.
    for action in ("start", "install", "restart", "snapshot", "stop", "status"):
        with pytest.raises(HomeStackError, match="The original Docker engine is not recorded") as raised:
            getattr(stack, action)(tmp_path)
        assert "is started with that version first" in str(raised.value)
        assert "Restore" not in str(raised.value) and "is in progress" in str(raised.value)
    (step,) = stack.plan(tmp_path)
    assert step == str(raised.value)
    (check,) = [check for check in stack.check(tmp_path) if check.id == "home_stack_docker"]
    assert (check.status, check.message) == ("error", step)
    assert docker.changes() == changes and (tree(tmp_path), folders(tmp_path)) == before
    assert states(docker) == ["exited"] * 2

    # The owner starts it with the version that installed it. Then install records the engine.
    previous_start(docker, directory)
    assert stack.install(tmp_path) == first
    recorded = json.loads((directory / ".pebbo-engine").read_text(encoding="utf-8"))
    assert recorded == {"project": PROJECT, "endpoint": ENDPOINT, "engine": docker.engine_id}
    assert (directory / ".pebbo-project").read_text(encoding="utf-8").strip() == PROJECT
    assert docker.tools() == []  # the same versions: no snapshot before an update

    stack.stop(tmp_path)
    stack.start(tmp_path)
    assert stack.snapshot(tmp_path).endswith("-manual")
    assert [service.state for service in stack.status(tmp_path)] == ["running"] * 4


def test_a_stack_folder_that_is_gone_is_not_replaced_while_docker_still_has_its_containers(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    data, disk = tmp_path / "data", tmp_path / "disk"
    stack = make(docker, home)
    first = stack.install(data)
    directory = data / "home-stack"
    directory.rename(disk)  # as if its disk were not connected

    for mount_point in (False, True):
        if mount_point:
            directory.mkdir()  # the empty folder a disk is connected to
        before, changes = (tree(data), folders(data)), docker.changes()
        with pytest.raises(HomeStackError, match=r"nothing of the stack is here.*Nothing was installed"):
            stack.install(data)
        # What only reads the folder sees no stack: a limit that the manual names.
        assert stack.status(data) == [] and stack.check(data) == []
        for action in ("start", "stop", "restart", "snapshot"):
            with pytest.raises(HomeStackError, match="not installed here"):
                getattr(stack, action)(data)
        assert docker.changes() == changes and (tree(data), folders(data)) == before
        assert states(docker) == ["running"] * 2

    directory.rmdir()
    disk.rename(directory)
    assert stack.install(data) == first
    assert [service.state for service in stack.status(data)] == ["running"] * 4


def test_status_names_a_restore_that_did_not_finish_and_left_no_permit(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    stack.stop(tmp_path)
    directory = tmp_path / "home-stack"
    assert [service.state for service in stack.status(tmp_path)] == ["exited"] * 4

    # Its container ended with an error after its command was gone: one folder is moved aside.
    (directory / ".restore-synthetic").mkdir()
    (directory / HOME_ASSISTANT).rename(directory / ".restore-synthetic" / HOME_ASSISTANT)
    before = tree(tmp_path), folders(tmp_path)
    unfinished = re.escape("A restore did not finish (.restore-synthetic is still there)")
    with pytest.raises(HomeStackError, match=unfinished):
        stack.status(tmp_path)

    # While a container works on the data, it is listed: what it has not finished is not left over.
    docker.containers["snapshot"] = {"State": "running", "Health": "", "StartedAt": "synthetic"}
    assert [service.name for service in stack.status(tmp_path)][-1] == "snapshot"
    assert (tree(tmp_path), folders(tmp_path)) == before


def test_an_unbound_installation_needs_both_original_containers(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    marker = tmp_path / "home-stack" / ".pebbo-engine"
    marker.unlink(missing_ok=True)
    other = Docker()
    other.images.update(docker.images)
    switched = make(other, home)
    for action in (switched.install, switched.snapshot, stack.snapshot):
        with pytest.raises(HomeStackError, match="original Docker engine"):
            action(tmp_path)
    # A previous engine may still list old containers for this very folder.
    other.folder = docker.folder
    other.containers = {name: {**service, "State": "exited"} for name, service in docker.containers.items()}
    with pytest.raises(HomeStackError, match="original Docker engine"):
        switched.install(tmp_path)
    assert not marker.exists() and not other.changes()
    assert "original Docker engine" in stack.plan(tmp_path)[0]
    stack.install(tmp_path)
    assert marker.is_file()
    assert stack.snapshot(tmp_path).endswith("-manual")


@pytest.mark.parametrize("file", [".pebbo-project", ".pebbo-engine"])
def test_an_empty_installation_marker_is_not_adopted_or_overwritten(
    tmp_path: Path, docker: Docker, home: HomeAssistant, file: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    (tmp_path / "home-stack" / file).write_bytes(b"")
    before, asked = tree(tmp_path), len(docker.calls)
    for action in (stack.snapshot, stack.start, stack.install):
        with pytest.raises(HomeStackError, match="cannot be"):
            action(tmp_path)
    assert "cannot be" in stack.plan(tmp_path)[0]
    assert any(c.status == "error" and "cannot be" in c.message for c in stack.check(tmp_path))
    assert tree(tmp_path) == before and len(docker.calls) == asked


def test_engine_change_after_a_stop_never_launches_a_helper(
    tmp_path: Path, docker: Docker, home: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    stop = docker._stop

    def replaced(names: list[str]) -> Completed:
        answer = stop(names)
        docker.engine_id = "another-engine"
        return answer

    monkeypatch.setattr(docker, "_stop", replaced)
    with pytest.raises(HomeStackError, match="Docker engine has changed"):
        stack.snapshot(tmp_path)
    assert not docker.tools() and not docker.compose("start")
    assert not helper.left(tmp_path / "home-stack")


@pytest.mark.parametrize("operation", ["up", "restart", "helper"])
def test_an_engine_switch_during_compose_stops_the_command_immediately(
    tmp_path: Path, docker: Docker, home: HomeAssistant, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    compose = docker._compose
    switched = []

    def replacement(args: list[str], cwd: Path) -> Completed:
        # A different daemon has taken over the same endpoint since the last ID check.
        switched.append(len(docker.calls))
        docker.engine_id = "replacement"
        if operation == "helper":
            return Completed(1, "")
        return compose(args, cwd)

    monkeypatch.setattr(docker, "_compose", replacement)
    actions: dict[str, Callable[[Path], object]] = {
        "up": stack.start,
        "restart": stack.restart,
        "helper": stack.snapshot,
    }
    with pytest.raises(HomeStackError, match=r"Docker engine has changed.*may have taken effect"):
        actions[operation](tmp_path)
    (after,) = switched
    assert docker.calls[after:] == [["docker", "info", "--format", "{{.ID}}"]]
    if operation == "helper":
        assert helper.left(tmp_path / "home-stack") and not docker.compose("start")


@pytest.mark.parametrize("operation", ["start", "status", "check"])
def test_a_failed_query_is_not_retried_on_a_replacement_engine(
    tmp_path: Path, docker: Docker, home: HomeAssistant, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    run = Docker.__call__
    docker.silent = 1
    after = len(docker.calls)

    def switch(
        self: Docker, args: Sequence[str], cwd: Path | None, timeout: float, keep: int | None
    ) -> Completed:
        answer = run(self, args, cwd, timeout, keep)
        if args[3] == "ps":
            self.engine_id = "replacement"
        return answer

    monkeypatch.setattr(Docker, "__call__", switch)
    if operation == "check":
        assert any("Docker engine has changed" in item.message for item in stack.check(tmp_path))
    else:
        with pytest.raises(HomeStackError, match="Docker engine has changed"):
            getattr(stack, operation)(tmp_path)
    commands = [line[1] for line in docker.calls[after:]]
    assert commands[commands.index("ps") :] == ["ps", "info"]


def test_every_command_names_the_local_engine(tmp_path: Path, docker: Docker, home: HomeAssistant) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    name = stack.snapshot(tmp_path)
    stack.restore(tmp_path, name)
    stack.restart(tmp_path)
    stack.stop(tmp_path)
    stack.start(tmp_path)
    stack.check(tmp_path)

    # The recorded Docker refuses a command line without ``--host``.
    assert len(docker.hosts) == len(docker.calls) > 20
    assert set(docker.hosts) == {ENDPOINT}


@pytest.mark.parametrize("version", ["1.29.2", "2.19.1", "unknown"])
def test_an_old_docker_compose_is_refused(
    tmp_path: Path, docker: Docker, home: HomeAssistant, version: str
) -> None:
    docker.compose_version = version
    with pytest.raises(HomeStackError, match="Docker Compose"):
        make(docker, home).install(tmp_path)
    assert tree(tmp_path) == LOCK_ONLY
    assert docker.changes() == []


@pytest.mark.parametrize("version", ["20.10.24", "27.5.1", "28.0.0", "28.3.2", "unknown"])
def test_an_engine_that_may_open_local_ports_to_the_network_is_refused(
    tmp_path: Path, docker: Docker, home: HomeAssistant, version: str
) -> None:
    docker.engine_version = version
    expected = "cannot be read" if version == "unknown" else f"Docker Engine {version} is older than 28.3.3"
    with pytest.raises(HomeStackError, match=re.escape(expected)) as raised:
        make(docker, home).install(tmp_path)

    assert "Pebbo started nothing" in str(raised.value) and REQUIREMENTS in str(raised.value)
    assert tree(tmp_path) == LOCK_ONLY
    assert docker.changes() == []
    assert home.account == {}


@pytest.mark.parametrize("version", ["28.3.3", "28.4.0", "28.10.1", "29.0.0-rc.1"])
def test_a_current_engine_is_used(tmp_path: Path, docker: Docker, home: HomeAssistant, version: str) -> None:
    docker.engine_version = version
    assert make(docker, home).install(tmp_path).token in home.long_lived


def test_an_engine_that_became_too_old_starts_nothing_but_can_still_stop(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    docker.engine_version = "27.5.1"

    (check,) = [check for check in stack.check(tmp_path) if check.id == "home_stack_docker"]
    assert (
        check.status == "error" and "reach a port that is published for this computer only" in check.message
    )
    assert check.fix == f"{STOP_NOW}. Then install {REQUIREMENTS}."
    for action in ("start", "restart", "snapshot"):
        with pytest.raises(HomeStackError, match=r"older than 28\.3\.3"):
            getattr(stack, action)(tmp_path)
    assert len(docker.compose("up")) == 1 and docker.compose("restart") == []

    stack.stop(tmp_path)
    assert [service.state for service in stack.status(tmp_path)] == ["exited"] * 4


def test_an_engine_that_is_too_old_and_not_recorded_is_not_answered_with_a_stop_that_refuses(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    previous_version(tmp_path / "home-stack")
    docker.engine_version = "27.5.1"
    before, changes = tree(tmp_path), docker.changes()

    (check,) = [check for check in stack.check(tmp_path) if check.id == "home_stack_docker"]
    assert check.status == "error" and "pebbo.homestack stop" not in check.fix
    assert check.fix == (
        f"Stop {BOTH} in Docker yourself: Pebbo's stop refuses without a record of the original "
        f"engine. Then install {REQUIREMENTS}."
    )
    with pytest.raises(HomeStackError, match="The original Docker engine is not recorded"):
        stack.stop(tmp_path)
    assert docker.changes() == changes and tree(tmp_path) == before and states(docker) == ["running"] * 2


# --- install ---


def test_install_starts_a_sealed_stack_and_prepares_home_assistant(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    connection = stack.install(tmp_path)
    directory = tmp_path / "home-stack"

    assert connection.url == stack.url == f"http://127.0.0.1:{home.port}/api/mcp/assist"
    (entry,) = home.long_lived.values()
    assert list(home.long_lived) == [connection.token] and entry["lifespan"] == 3650
    assert OWN_NAME.fullmatch(entry["name"])
    assert secret(directory, "home-assistant-token-name") == entry["name"] + "\n"
    assert connection.token not in repr(connection)
    assert secret(directory, "home-assistant-token") == connection.token + "\n"

    login = secret(directory, "home-assistant-first-login.txt")
    assert home.account["name"] == "Owner" and home.account["language"] == "de"
    assert len(home.account["password"]) >= 20
    assert "Username: owner\n" in login and f"Password: {home.account['password']}\n" in login
    assert "Address:  http://127.0.0.1:8124\n" in login

    assert home.onboarded
    assert home.region == {"time_zone": "Europe/Zurich", "language": "de"}
    assert "mcp_server" in home.components
    assert len(home.revoked) == 1 and home.sessions == {}  # the session of setup is gone again
    assert home.client_ids == {f"http://127.0.0.1:{home.port}/"}
    assert home.masked and all(home.masked)
    assert home.deleted == []

    # Docker downloaded exactly the two pinned images, before anything was written or started.
    assert [line[-1] for line in docker.calls if line[1] == "pull"] == REFERENCES
    (up,) = docker.compose("up")
    assert up == ["--detach", "--pull", "never", "--no-build", "--wait", "--wait-timeout", "900"]
    assert not {"down", "rm", "kill", "prune", "--volumes", "-v"} & {
        word for line in docker.calls for word in line
    }
    assert all(container["State"] == "running" for container in docker.containers.values())
    assert stack.plan(tmp_path) == []


def test_installing_again_keeps_everything_and_returns_the_same_connection(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    first = make(docker, home).install(tmp_path)
    directory = tmp_path / "home-stack"
    (directory / "homeassistant" / "configuration.yaml").write_text("frontend:\nlight:\n", encoding="utf-8")
    before, account = tree(directory), dict(home.account)

    second = make(docker, home, free=False).install(tmp_path)  # its own ports are in use, by itself

    assert second == first
    assert tree(directory) == before
    assert home.account == account and len(home.long_lived) == 1 and home.deleted == []
    assert len([line for line in docker.calls if line[1] == "pull"]) == 2
    assert docker.warm == []  # no snapshot, because no version changed


@pytest.mark.parametrize("problem", ["not installed", "not running", "port in use"])
def test_install_writes_nothing_when_it_cannot_start(
    tmp_path: Path, docker: Docker, home: HomeAssistant, problem: str
) -> None:
    docker.compose_version = None if problem == "not installed" else docker.compose_version
    docker.engine = problem != "not running"
    expected = {
        "not installed": "Docker is not installed.",
        "not running": "Pebbo does not start Docker",
        "port in use": "connect that one instead",
    }
    with pytest.raises(HomeStackError, match=expected[problem]):
        make(docker, home, free=problem != "port in use").install(tmp_path)
    assert tree(tmp_path) == LOCK_ONLY
    assert docker.changes() == []
    assert home.account == {}


@pytest.mark.parametrize("change", ["earlier version", "another port"])
def test_an_update_asks_for_the_ports_its_gateway_does_not_hold_yet(
    tmp_path: Path, docker: Docker, home: HomeAssistant, change: str
) -> None:
    make(docker, home).install(tmp_path)
    wanted = layout.PAGE_PORT
    if change == "earlier version":  # Its gateway had no local page.
        del docker.published[str(layout.PAGE_PORT)]
    else:
        wanted = 18124
    asked: list[int] = []

    def taken(port: int) -> bool:
        asked.append(port)
        return False

    before, running, changes = tree(tmp_path), dict(docker.containers), len(docker.changes())
    with pytest.raises(HomeStackError, match=rf"^Port {wanted} on this computer is in use\. Pebbo needs it"):
        make(docker, home, free=taken, page_port=wanted).install(tmp_path)
    # Found before anything changed, so what ran still runs. Its own ports are not asked for.
    assert asked == [wanted]
    assert (tree(tmp_path), docker.containers, len(docker.changes())) == (before, running, changes)

    make(docker, home, page_port=wanted).install(tmp_path)
    assert str(wanted) in docker.published


def test_a_gateway_that_does_not_run_holds_no_port(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    make(docker, home).install(tmp_path)
    docker.containers[GATEWAY]["State"] = "restarting"
    with pytest.raises(HomeStackError, match=f"^Port {home.port} on this computer is in use"):
        make(docker, home, free=False).install(tmp_path)


def test_install_stops_when_an_image_cannot_be_downloaded(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    docker.registry = False
    with pytest.raises(HomeStackError, match=r"could not be downloaded from ghcr\.io\. Nothing was updated"):
        make(docker, home).install(tmp_path)
    assert tree(tmp_path) == LOCK_ONLY
    assert docker.compose("up") == []
    assert home.account == {}

    docker.registry = True
    assert make(docker, home).install(tmp_path).token in home.long_lived


def outdated(directory: Path, docker: Docker) -> str:
    """Make an installed stack look like one of an earlier Pebbo with another Home Assistant."""
    compose = directory / "compose.yaml"
    earlier = compose.read_text(encoding="utf-8").replace(images.HOME_ASSISTANT.digest, "sha256:" + "0" * 64)
    compose.write_text(earlier, encoding="utf-8", newline="\n")
    docker.images.discard(images.HOME_ASSISTANT.reference)
    return earlier


def test_a_failed_download_leaves_a_running_stack_as_it_is(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    first = make(docker, home).install(tmp_path)
    directory = tmp_path / "home-stack"
    outdated(directory, docker)
    before, changes = tree(directory), len(docker.changes())
    docker.registry = False

    with pytest.raises(HomeStackError, match="Home Assistant could not be downloaded"):
        make(docker, home).install(tmp_path)

    # Only the refused download was tried: nothing stopped, no snapshot, no file replaced.
    assert [line[1] for line in docker.changes()[changes:]] == ["pull"]
    assert tree(directory) == before
    assert all(container["State"] == "running" for container in docker.containers.values())
    assert docker.warm == [] and snapshot.names(directory) == []
    assert list(home.long_lived) == [first.token]

    docker.registry = True
    assert make(docker, home).install(tmp_path) == first
    assert snapshot.names(directory) == ["20270101T000001Z-before-update"]


@pytest.mark.parametrize("older_tool", [False, True])
def test_an_update_whose_snapshot_fails_keeps_the_service_versions_and_resumes(
    tmp_path: Path, docker: Docker, home: HomeAssistant, older_tool: bool
) -> None:
    make(docker, home).install(tmp_path)
    directory = tmp_path / "home-stack"
    earlier = outdated(directory, docker)
    taken = directory / "backups" / "20270101T000001Z-before-update.tar.gz"
    taken.write_bytes(b"a snapshot of this name exists")
    tool = directory / layout.SNAPSHOT_TOOL
    current = tool.read_bytes()
    if older_tool:
        tool.write_bytes(b"# an earlier tool without permits\n")
    before = tree(directory)

    with pytest.raises(HomeStackError, match="exists already"):
        make(docker, home).install(tmp_path)

    if older_tool:
        (kept,) = (directory / "replaced").glob("*-tool/tools/snapshot.py")
        before[kept.relative_to(directory).as_posix()] = before[layout.SNAPSHOT_TOOL]
        before[layout.SNAPSHOT_TOOL] = current
    assert tree(directory) == before
    assert (directory / "compose.yaml").read_text(encoding="utf-8") == earlier
    assert docker.compose("start") == [[HOME_ASSISTANT, MUSIC_ASSISTANT]]
    assert all(container["State"] == "running" for container in docker.containers.values())
    assert len(docker.compose("up")) == 1


def test_an_update_whose_files_cannot_be_written_leaves_the_stack_as_it_ran(
    tmp_path: Path, docker: Docker, home: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = make(docker, home).install(tmp_path)
    directory = tmp_path / "home-stack"
    earlier = outdated(directory, docker)
    prepare = layout._prepare

    def full(path: Path, text: str, mode: int) -> Path:
        if path.name == "compose.yaml":
            raise OSError(errno.ENOSPC, "No space left on device")
        return prepare(path, text, mode)

    # The disk fills up after the snapshot, while the new compose file is written.
    monkeypatch.setattr(layout, "_prepare", full)
    stack = make(docker, home)
    with pytest.raises(HomeStackError, match=r"files cannot be written to .* \(OSError\)\.$"):
        stack.install(tmp_path)

    assert (directory / "compose.yaml").read_text(encoding="utf-8") == earlier
    assert not list(directory.rglob("*.partial"))
    assert not (directory / "replaced" / "20270101T000001Z").exists()
    assert snapshot.names(directory) == ["20270101T000001Z-before-update"]
    assert docker.compose("start") == [[HOME_ASSISTANT, MUSIC_ASSISTANT]] and len(docker.compose("up")) == 1
    assert all(container["State"] == "running" for container in docker.containers.values())
    found = {check.id: check.status for check in stack.check(tmp_path)}  # still an installed stack
    assert found["home_stack_files"] == "warning" and found["home_stack_services"] == "ok"

    monkeypatch.setattr(layout, "_prepare", prepare)
    assert stack.install(tmp_path) == first
    assert images.HOME_ASSISTANT.digest in (directory / "compose.yaml").read_text(encoding="utf-8")


def test_the_services_never_start_on_a_network_that_is_not_sealed(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    docker.unhealthy = {SANDBOX}
    with pytest.raises(HomeStackError) as raised:
        make(docker, home).install(tmp_path)
    inside = "The check inside the sealed network did not pass."
    assert str(raised.value) == f"{UNSEALED} {BOTH} were not started. {inside} {LOGS}"
    assert HOME_ASSISTANT not in docker.containers and MUSIC_ASSISTANT not in docker.containers
    assert docker.stops() == [] and home.account == {}


@pytest.mark.parametrize(
    ("fault", "message"),
    [
        ("route", ROUTE),
        ("external", "Docker does not report the stack's network as internal."),
        ("unshared", "Home Assistant does not use the sealed network."),
        ("published", "Port 8123/tcp is reachable from other computers."),
        ("proxy", "Docker handed a proxy setting on to Music Assistant."),
    ],
)
def test_a_stack_that_is_not_sealed_is_stopped_before_it_gets_an_account(
    tmp_path: Path, docker: Docker, home: HomeAssistant, fault: str, message: str
) -> None:
    docker.report = {"sealed": False, "problems": [ROUTE]} if fault == "route" else docker.report
    docker.internal = fault != "external"
    docker.shared = fault != "unshared"
    docker.host_ip = "0.0.0.0" if fault == "published" else docker.host_ip  # noqa: S104
    if fault == "proxy":
        # A setting that leads nowhere is none: only one that names a proxy counts.
        docker.environment = {
            HOME_ASSISTANT: ["NO_PROXY=localhost", "no_proxy=localhost"],
            MUSIC_ASSISTANT: ["https_proxy=http://192.0.2.7:3128"],
        }

    with pytest.raises(HomeStackError) as raised:
        make(docker, home).install(tmp_path)

    shown = str(raised.value)
    lost = (
        "The home stack is not shown to be open to this computer only." if fault == "published" else UNSEALED
    )
    assert shown.startswith(f"{lost} {BOTH} were stopped. ") and message in shown
    assert "192.0.2.7" not in shown
    assert docker.stops() == [URGENT]
    assert docker.containers[HOME_ASSISTANT]["State"] == "exited"
    assert docker.containers[MUSIC_ASSISTANT]["State"] == "exited"
    assert home.account == {}
    assert not (tmp_path / "home-stack" / "secrets" / "home-assistant-token").exists()


@pytest.mark.parametrize("action", ["start", "install", "restart"])
def test_a_stack_that_loses_its_seal_while_it_runs_is_stopped(
    tmp_path: Path, docker: Docker, home: HomeAssistant, action: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    token = set(home.long_lived)
    # Something gave the running sandbox a way out. Its repeated check fails from then on.
    docker.unhealthy = {SANDBOX}
    docker.containers[SANDBOX]["Health"] = "unhealthy"
    docker.report = {"sealed": False, "problems": [ROUTE]}

    found = {check.id: check for check in stack.check(tmp_path)}
    assert found["home_stack_services"].message == "Not running or not ready: the sealed network."
    assert found["home_stack_services"].fix == ""  # starting is not what helps here
    assert (found["home_stack_network"].status, found["home_stack_network"].fix) == ("error", STOP_NOW)
    assert found["home_stack_network"].message == (
        f"{BOTH} are not stopped although the network is not shown to be sealed. {ROUTE}"
    )
    assert docker.stops() == []  # a check changes nothing

    with pytest.raises(HomeStackError) as raised:
        getattr(stack, action)(tmp_path)

    assert str(raised.value) == f"{UNSEALED} {BOTH} were stopped. {ROUTE} {LOGS}"
    assert docker.stops() == [URGENT]
    assert docker.compose("restart") == []  # nothing is restarted on such a network either
    assert [docker.containers[name]["State"] for name in (HOME_ASSISTANT, MUSIC_ASSISTANT)] == ["exited"] * 2
    assert set(home.long_lived) == token and len(home.revoked) == 1  # nobody signed in again

    found = {check.id: check for check in stack.check(tmp_path)}
    assert found["home_stack_network"].message == ROUTE
    assert found["home_stack_network"].fix == "Run setup with the managed home stack again."

    # Sealed again: the same command brings everything back.
    docker.unhealthy = set()
    docker.report = {"sealed": True, "problems": []}
    getattr(stack, action)(tmp_path)
    assert all(container["State"] == "running" for container in docker.containers.values())
    assert {check.status for check in stack.check(tmp_path)} == {"ok", privacy()}


def test_a_sandbox_that_ended_because_it_lost_its_seal_is_no_reason_to_keep_running(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    # The sandbox ends by itself when its network is no longer sealed, and again on every start.
    docker.ending = True
    docker.containers[SANDBOX].update(State="restarting", Health="")
    inside = "The check inside the sealed network did not pass."

    found = {check.id: check for check in stack.check(tmp_path)}
    assert found["home_stack_network"].message == (
        f"{BOTH} are not stopped although the network is not shown to be sealed. {inside}"
    )
    assert found["home_stack_network"].fix == STOP_NOW

    with pytest.raises(HomeStackError) as raised:
        stack.start(tmp_path)
    assert str(raised.value) == f"{UNSEALED} {BOTH} were stopped. {inside} {LOGS}"
    assert docker.stops() == [URGENT]


def test_services_that_cannot_be_stopped_are_not_reported_as_stopped(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    docker.unhealthy = {SANDBOX}
    docker.containers[SANDBOX]["Health"] = "unhealthy"
    docker.stuck = {HOME_ASSISTANT}

    with pytest.raises(HomeStackError) as raised:
        stack.start(tmp_path)

    shown = str(raised.value)
    assert NOT_CONFIRMED in shown
    assert "were stopped" not in shown and "were not started" not in shown
    assert docker.containers[HOME_ASSISTANT]["State"] == "running"

    # The same for a stack that started and then turned out not to be sealed.
    docker.unhealthy = set()
    docker.containers[SANDBOX]["Health"] = "healthy"
    docker.internal = False
    with pytest.raises(HomeStackError, match="not confirmed to be stopped and may still run with a way out"):
        stack.start(tmp_path)


def test_starting_names_an_image_that_is_gone_and_downloads_nothing(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    first = stack.install(tmp_path)
    stack.stop(tmp_path)
    repeat = "Run setup with the managed home stack again."
    advice = (
        "Starting never downloads anything: run setup with the managed home stack again, which "
        "downloads what is missing."
    )

    # Without the image of Home Assistant, in which Pebbo's own containers run too, nothing starts.
    docker.images.discard(images.HOME_ASSISTANT.reference)
    with pytest.raises(HomeStackError) as raised:
        stack.start(tmp_path)
    assert str(raised.value) == (
        "The image of Home Assistant is not on this computer any more, so the stack cannot start "
        f"completely. {BOTH} were not started. {advice}"
    )
    (check,) = [check for check in stack.check(tmp_path) if check.id == "home_stack_services"]
    assert check.message.endswith("The image of Home Assistant is not on this computer any more.")
    assert check.fix == repeat
    assert [check.id for check in stack.check(tmp_path)].count("home_stack_network") == 0

    # Without the image of Music Assistant, the rest starts on its sealed network.
    docker.images = {images.HOME_ASSISTANT.reference}
    with pytest.raises(HomeStackError) as raised:
        stack.start(tmp_path)
    assert str(raised.value) == (
        "The image of Music Assistant is not on this computer any more, so the stack cannot start "
        f"completely. {advice}"
    )
    assert docker.containers[HOME_ASSISTANT]["State"] == "running" and docker.stops() == [
        GENTLE,
        (None, [SANDBOX, GATEWAY]),
    ]

    assert len([line for line in docker.calls if line[1] == "pull"]) == 2  # those of the installation
    assert stack.install(tmp_path) == first
    assert all(container["State"] == "running" for container in docker.containers.values())


# --- something fails while the two services may be running ---


def open_up(docker: Docker, fault: str) -> str:
    """Let Docker report the stack as open in one way. Returns what must be said about it."""
    if fault == "external":
        docker.internal = False
        return "Docker does not report the stack's network as internal."
    if fault == "proxy":
        docker.environment = {HOME_ASSISTANT: ["HTTPS_PROXY=http://192.0.2.7:3128"]}
        return "Docker handed a proxy setting on to Home Assistant."
    if fault == "published":
        docker.host_ip = "0.0.0.0"  # noqa: S104
        return "Port 8123/tcp is reachable from other computers."
    assert fault == "sandbox port"
    docker.sandbox_ports = {"8123/tcp": [{"HostIp": "127.0.0.1", "HostPort": "18123"}]}
    return "The sealed network publishes a port of its own."


FAULTS = ["external", "proxy", "published", "sandbox port"]


def states(docker: Docker) -> list[str]:
    return [docker.containers[name]["State"] for name in (HOME_ASSISTANT, MUSIC_ASSISTANT)]


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("cause", ["unhealthy", "crashing", "image gone"])
def test_an_open_stack_is_stopped_although_a_service_is_not_ready(
    tmp_path: Path, docker: Docker, home: HomeAssistant, cause: str, fault: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    said = "Not ready either: Music Assistant."
    if cause == "image gone":
        docker.images.discard(images.MUSIC_ASSISTANT.reference)
        docker.containers.pop(MUSIC_ASSISTANT)
        said = "The image of Music Assistant is not on this computer any more"
    else:
        getattr(docker, cause).add(MUSIC_ASSISTANT)
    message = open_up(docker, fault)
    docker.containers.get(MUSIC_ASSISTANT, {}).update(State="restarting", Health="")

    found = {check.id: check for check in stack.check(tmp_path)}
    assert found["home_stack_services"].status == "error" and found["home_stack_services"].fix == ""
    reported = found["home_stack_network" if fault in ("external", "proxy") else "home_stack_access"]
    assert (reported.status, reported.fix) == ("error", STOP_NOW) and message in reported.message
    assert docker.stops() == []

    with pytest.raises(HomeStackError) as raised:
        stack.start(tmp_path)

    shown = str(raised.value)
    assert message in shown and said in shown and "192.0.2.7" not in shown
    stopped = [name for name in (HOME_ASSISTANT, MUSIC_ASSISTANT) if name in docker.containers]
    assert docker.stops() == [(30, stopped)]
    assert ("Home Assistant was stopped." if cause == "image gone" else f"{BOTH} were stopped.") in shown
    assert all(docker.containers[name]["State"] == "exited" for name in stopped)


@pytest.mark.parametrize("cause", ["unhealthy", "crashing"])
def test_a_sealed_stack_keeps_running_although_a_service_is_not_ready(
    tmp_path: Path, docker: Docker, home: HomeAssistant, cause: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    getattr(docker, cause).add(MUSIC_ASSISTANT)

    with pytest.raises(HomeStackError, match=r"^Not ready after starting: Music Assistant\."):
        stack.start(tmp_path)

    assert docker.stops() == [] and docker.containers[HOME_ASSISTANT]["State"] == "running"
    found = {check.id: check.status for check in stack.check(tmp_path)}
    assert (found["home_stack_network"], found["home_stack_access"]) == ("ok", "ok")


@pytest.mark.parametrize("fault", [*FAULTS, "sandbox", ""])
@pytest.mark.parametrize("failing", ["configuration", "restart"])
def test_a_restart_that_fails_leaves_nothing_running_on_an_open_stack(
    tmp_path: Path, docker: Docker, home: HomeAssistant, failing: str, fault: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    if failing == "configuration":
        docker.configuration_valid = False
    else:
        docker.refuses = {"restart"}
    message = ""
    if fault == "sandbox":
        docker.unhealthy, message = {SANDBOX}, INSIDE
        docker.containers[SANDBOX]["Health"] = "unhealthy"
    elif fault:
        message = open_up(docker, fault)

    with pytest.raises(HomeStackError) as raised:
        stack.restart(tmp_path)

    assert message in str(raised.value)
    if failing == "configuration":
        assert "it was not restarted. Correct configuration.yaml" in str(raised.value)
    if fault:
        assert f"{BOTH} were stopped." in str(raised.value)
        assert docker.stops() == [URGENT] and states(docker) == ["exited"] * 2
        assert docker.compose("restart") == []  # never restarted on an open network
    else:
        assert docker.stops() == [] and states(docker) == ["running"] * 2


def test_a_failed_reconnection_leaves_nothing_running_on_an_open_stack(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    docker.restart_alone(SANDBOX)
    docker.refuses = {"restart"}
    message = open_up(docker, "external")
    with pytest.raises(HomeStackError, match="could not be restarted") as raised:
        stack.start(tmp_path)
    assert message in str(raised.value) and docker.stops() == [URGENT]


@pytest.mark.parametrize("fault", ["external", ""])
@pytest.mark.parametrize("failing", ["download", "files", "restore", "tool"])
def test_an_action_that_is_refused_early_still_stops_an_open_stack(
    tmp_path: Path,
    docker: Docker,
    home: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    failing: str,
    fault: str,
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    directory = tmp_path / "home-stack"
    ups = len(docker.compose("up"))
    if failing == "download":
        docker.images.discard(images.MUSIC_ASSISTANT.reference)
        docker.registry, expected = False, "Music Assistant could not be downloaded"
    elif failing == "files":

        def full(path: Path, text: str, mode: int) -> Path:
            raise OSError(errno.ENOSPC, "No space left on device")

        (directory / "tools" / "gateway.py").write_text("# changed\n", encoding="utf-8")
        monkeypatch.setattr(layout, "_prepare", full)
        expected = "files cannot be written"
    elif failing == "restore":
        (directory / ".restore-synthetic").mkdir()
        docker.containers[MUSIC_ASSISTANT].update(State="exited", Health="")
        expected = "A restore did not finish"
    else:
        docker.containers["snapshot"] = {"State": "running", "Health": "", "StartedAt": "synthetic"}
        expected = "A snapshot or a restore still runs in Docker."
    message = open_up(docker, fault) if fault else ""
    before = states(docker)

    with pytest.raises(HomeStackError, match=expected) as raised:
        stack.install(tmp_path)

    assert message in str(raised.value) and len(docker.compose("up")) == ups
    if fault:
        stopped = [
            name
            for name, state in zip((HOME_ASSISTANT, MUSIC_ASSISTANT), before, strict=True)
            if state != "exited"
        ]
        assert docker.stops() == [(30, stopped)] and states(docker) == ["exited"] * 2
    else:
        assert docker.stops() == [] and states(docker) == before
    assert docker.containers.get("snapshot", {"State": "running"})["State"] == "running"


# --- states that are not plainly running, or not known ---

ALIVE = ["restarting", "paused", "removing", "a state of a later Docker"]


@pytest.mark.parametrize("state", ALIVE)
def test_only_a_service_that_has_ended_counts_as_stopped(
    tmp_path: Path, docker: Docker, home: HomeAssistant, state: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    docker.containers[HOME_ASSISTANT].update(State=state, Health="")
    docker.containers[MUSIC_ASSISTANT].update(State="exited", Health="")
    docker.containers[SANDBOX]["Health"] = "unhealthy"
    docker.unhealthy = {SANDBOX}

    (check,) = [check for check in stack.check(tmp_path) if check.id == "home_stack_network"]
    assert check.message.startswith("Home Assistant is not stopped although") and check.fix == STOP_NOW

    with pytest.raises(HomeStackError, match=r"Home Assistant was stopped\."):
        stack.start(tmp_path)
    assert docker.stops() == [(30, [HOME_ASSISTANT])] and states(docker) == ["exited"] * 2

    docker.containers[HOME_ASSISTANT].update(State=state, Health="")
    docker.stuck = {HOME_ASSISTANT}
    with pytest.raises(HomeStackError, match="not confirmed to be stopped"):
        stack.start(tmp_path)
    with pytest.raises(HomeStackError, match=r"could not be stopped\. Still running: Home Assistant\."):
        stack.stop(tmp_path)


@pytest.mark.parametrize("state", ["running", *ALIVE])
@pytest.mark.parametrize("action", ["snapshot", "restore", "update"])
def test_data_is_only_touched_once_both_services_have_ended(
    tmp_path: Path, docker: Docker, home: HomeAssistant, action: str, state: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    directory = tmp_path / "home-stack"
    name = stack.snapshot(tmp_path)
    if action == "update":
        outdated(directory, docker)
        docker.images.add(images.HOME_ASSISTANT.reference)

    def act() -> None:
        if action == "restore":
            stack.restore(tmp_path, name)
        else:
            (stack.snapshot if action == "snapshot" else stack.install)(tmp_path)

    # A service that Docker keeps starting, and that cannot be stopped: the data stays untouched.
    docker.containers[HOME_ASSISTANT].update(State=state, Health="")
    docker.stuck = {HOME_ASSISTANT}
    before, stops, tools = tree(directory), len(docker.stops()), len(docker.tools())
    with pytest.raises(HomeStackError) as raised:
        act()
    assert "Home Assistant could not be stopped, so the data was not touched." in str(raised.value)
    assert docker.stops()[stops] == GENTLE
    assert len(docker.tools()) == tools and tree(directory) == before
    # What could be stopped runs again, because the stack is sealed.
    assert docker.containers[MUSIC_ASSISTANT]["State"] == "running"

    # Once it can be stopped, it is, before the tool starts.
    docker.stuck, docker.warm = set(), []
    act()
    assert docker.warm == [[]] and len(docker.tools()) == tools + 1
    assert states(docker) == ["running"] * 2


@pytest.mark.parametrize("action", ["install", "start", "stop", "restart", "status", "snapshot", "restore"])
def test_an_unanswered_question_for_the_containers_is_never_taken_for_none(
    tmp_path: Path, docker: Docker, home: HomeAssistant, action: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    name = stack.snapshot(tmp_path)
    before, changes = tree(tmp_path), len(docker.changes())
    docker.silent = -1

    with pytest.raises(HomeStackError, match=re.escape(UNKNOWN)):
        stack.restore(tmp_path, name) if action == "restore" else getattr(stack, action)(tmp_path)

    assert len(docker.changes()) == changes and tree(tmp_path) == before
    last = stack.check(tmp_path)[-1]
    assert (last.id, last.status, last.message) == ("home_stack_services", "error", UNKNOWN)

    docker.silent = 2  # A question that fails twice is asked again.
    assert [service.state for service in stack.status(tmp_path)] == ["running"] * 4


@pytest.mark.parametrize("action", ["snapshot", "restore"])
def test_no_archive_and_no_restore_when_the_stop_cannot_be_confirmed(
    tmp_path: Path, docker: Docker, home: HomeAssistant, action: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    name = stack.snapshot(tmp_path)
    before, tools, starts = tree(tmp_path), docker.tools(), len(docker.compose("start"))
    docker.silent_after = {"stop": -1}

    with pytest.raises(HomeStackError) as raised:
        stack.restore(tmp_path, name) if action == "restore" else stack.snapshot(tmp_path)

    shown = str(raised.value)
    assert f"{UNKNOWN} The data was not touched." in shown and NOT_CONFIRMED in shown
    assert docker.tools() == tools and tree(tmp_path) == before
    assert len(docker.compose("start")) == starts


def test_a_start_whose_outcome_is_unknown_is_not_reported_as_stopped(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    docker.silent_after = {"up": -1}
    with pytest.raises(HomeStackError) as raised:
        stack.start(tmp_path)
    assert NOT_CONFIRMED in str(raised.value) and "were stopped" not in str(raised.value)
    assert "were not started" not in str(raised.value)

    # Docker answers again after a while: the services are stopped, because nothing showed the seal.
    docker.silent, docker.silent_after = 0, {"up": 7}
    with pytest.raises(HomeStackError, match=f"{BOTH} were stopped"):
        stack.start(tmp_path)
    assert docker.stops() == [URGENT] and states(docker) == ["exited"] * 2


def since_last_change(docker: Docker) -> list[list[str]]:
    """Every command line after the last one that was not a mere question."""
    last = len(docker.calls) - 1 - docker.calls[::-1].index(docker.changes()[-1])
    return docker.calls[last + 1 :]


def test_an_engine_id_that_is_unreadable_once_after_a_start_is_asked_for_again(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    stack.stop(tmp_path)
    ups = len(docker.compose("up"))

    # Sealed: the start succeeds, and nothing that changes something is sent a second time.
    docker.unreadable_after = {"up": 1}
    stack.start(tmp_path)
    assert len(docker.compose("up")) == ups + 1 and states(docker) == ["running"] * 2

    # Not sealed: the engine is the original one after all, so it is asked to stop the two services.
    message = open_up(docker, "external")
    docker.unreadable_after = {"up": 1}
    with pytest.raises(HomeStackError, match=f"{BOTH} were stopped") as raised:
        stack.start(tmp_path)
    assert message in str(raised.value) and NOT_CONFIRMED not in str(raised.value)
    assert docker.stops()[-1] == URGENT and states(docker) == ["exited"] * 2
    assert len(docker.compose("up")) == ups + 2


@pytest.mark.parametrize(
    ("action", "command"),
    [("install", "up"), ("start", "up"), ("restart", "restart"), ("restore", "up"), ("snapshot", "start")],
)
def test_an_engine_id_that_stays_unreadable_after_a_start_is_not_reported_as_stopped(
    tmp_path: Path, docker: Docker, home: HomeAssistant, action: str, command: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    name = stack.snapshot(tmp_path)
    if command == "up":
        open_up(docker, "external")  # The original engine would be asked to stop the two services.
    sent = len(docker.compose(command))
    docker.unreadable_after = {command: -1}

    with pytest.raises(HomeStackError) as raised:
        stack.restore(tmp_path, name) if action == "restore" else getattr(stack, action)(tmp_path)

    shown = str(raised.value)
    assert "did not provide a usable ID" in shown and "may have taken effect" in shown
    assert shown.endswith(NOT_CONFIRMED)
    assert "were stopped" not in shown and "not started" not in shown and "both engines" not in shown
    assert ("The snapshot" in shown) == (action == "snapshot")
    # The command went out once. After it, the engine was only asked who it is, a few times.
    assert len(docker.compose(command)) == sent + 1
    assert since_last_change(docker) == [ENGINE_ID] * (1 + engine.IDENTITY_RETRIES)
    assert states(docker) == ["running"] * 2  # Nothing was sent to an engine that may be another one.


@pytest.mark.parametrize("unanswered", [1, engine.IDENTITY_RETRIES])
def test_an_unreadable_engine_id_that_turns_into_another_one_ends_all_contact(
    tmp_path: Path, docker: Docker, home: HomeAssistant, unanswered: int
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    open_up(docker, "external")
    docker.unreadable_after, docker.replaced_by = {"up": unanswered}, "replacement"

    with pytest.raises(HomeStackError, match=r"Docker engine has changed.*may have taken effect") as raised:
        stack.start(tmp_path)

    assert "replacement" not in str(raised.value)
    assert since_last_change(docker) == [ENGINE_ID] * (unanswered + 1)
    assert states(docker) == ["running"] * 2


@pytest.mark.parametrize("action", ["snapshot", "restore"])
def test_an_unreadable_engine_id_after_the_snapshot_tool_starts_nothing_again(
    tmp_path: Path, docker: Docker, home: HomeAssistant, action: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    name = stack.snapshot(tmp_path)
    starts, ups = len(docker.compose("start")), len(docker.compose("up"))
    docker.unreadable_after = {"tool": -1}

    with pytest.raises(HomeStackError) as raised:
        stack.restore(tmp_path, name) if action == "restore" else stack.snapshot(tmp_path)

    shown = str(raised.value)
    assert "did not provide a usable ID" in shown and "may have taken effect" in shown
    assert "Leave the data and permits in place." in shown and shown.endswith(NOT_CONFIRMED)
    assert since_last_change(docker) == [ENGINE_ID] * (1 + engine.IDENTITY_RETRIES)
    assert (len(docker.compose("start")), len(docker.compose("up"))) == (starts, ups)
    assert states(docker) == ["exited"] * 2

    # Once the engine answers as the original one again, a start brings the services back.
    docker.unreadable = 0
    stack.start(tmp_path)
    assert states(docker) == ["running"] * 2


def test_an_engine_id_that_stays_unreadable_while_stopping_is_not_reported_as_stopped(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    open_up(docker, "external")
    docker.stuck = {HOME_ASSISTANT}
    docker.unreadable_after = {"stop": -1}

    with pytest.raises(HomeStackError) as raised:
        stack.start(tmp_path)

    shown = str(raised.value)
    assert NOT_CONFIRMED in shown and "did not provide a usable ID" in shown and "were stopped" not in shown
    # One stop went to the confirmed original engine, and none after its ID became unreadable.
    assert docker.stops() == [URGENT]
    assert since_last_change(docker) == [ENGINE_ID] * (1 + engine.IDENTITY_RETRIES)


def test_a_damaged_or_missing_compose_file_hides_no_running_service(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    first = stack.install(tmp_path)
    compose = tmp_path / "home-stack" / "compose.yaml"

    compose.write_text("broken: [\n", encoding="utf-8")
    with pytest.raises(HomeStackError, match="Not ready after starting: the stack"):
        stack.start(tmp_path)
    assert docker.stops() == [] and states(docker) == ["running"] * 2  # sealed all the same
    message = open_up(docker, "external")
    with pytest.raises(HomeStackError, match=re.escape(message)):
        stack.start(tmp_path)
    assert docker.stops() == [URGENT] and states(docker) == ["exited"] * 2

    docker.internal = True
    assert stack.install(tmp_path) == first
    assert docker.tools() == []  # the containers show that no version changes
    compose.unlink()
    found = {check.id: check for check in stack.check(tmp_path)}
    assert "compose.yaml" in found["home_stack_files"].message
    assert found["home_stack_network"].status == "ok"
    with pytest.raises(HomeStackError, match=r"compose\.yaml is missing"):
        stack.start(tmp_path)
    assert states(docker) == ["running"] * 2
    stack.stop(tmp_path)
    assert {container["State"] for container in docker.containers.values()} == {"exited"}


def test_containers_of_another_folder_are_never_touched(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    make(docker, home).install(tmp_path / "other")
    changes, containers = len(docker.changes()), json.dumps(docker.containers)
    stack = make(docker, home)
    with pytest.raises(HomeStackError, match="containers of another folder under the project name"):
        stack.install(tmp_path / "own")
    assert tree(tmp_path / "own") == LOCK_ONLY

    layout.write(tmp_path / "own" / "home-stack", stack.settings, "20270101T000001Z")
    (tmp_path / "own" / "home-stack" / "backups" / "any.tar.gz").write_bytes(b"")
    for action in ("install", "start", "stop", "restart", "status", "snapshot"):
        with pytest.raises(HomeStackError, match="Pebbo does not touch them"):
            getattr(stack, action)(tmp_path / "own")
    with pytest.raises(HomeStackError, match="Pebbo does not touch them"):
        stack.restore(tmp_path / "own", "any")
    last = stack.check(tmp_path / "own")[-1]
    assert (last.id, last.status) == ("home_stack_services", "error")
    assert len(docker.changes()) == changes and json.dumps(docker.containers) == containers


@pytest.mark.parametrize(
    ("excuse", "said"),
    [
        ("permission denied while trying to connect to the Docker daemon socket", "may not use Docker"),
        ("open //./pipe/docker_engine: Access is denied.", "may not use Docker"),
        ("synthetic", "Docker does not answer on this computer."),
    ],
)
def test_an_engine_that_cannot_be_asked_is_not_reported_as_stopped(
    tmp_path: Path, docker: Docker, home: HomeAssistant, excuse: str, said: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    docker.engine, docker.excuse = False, excuse
    last = stack.check(tmp_path)[-1]
    assert last.id == "home_stack_docker" and said in last.message
    assert "Pebbo cannot see whether the home stack runs" in last.message and excuse not in last.message
    with pytest.raises(HomeStackError, match=re.escape(said)) as raised:
        stack.start(tmp_path)
    assert "not running" not in str(raised.value) and excuse not in str(raised.value)


# --- running again after a snapshot or a failure ---


@pytest.mark.parametrize("trouble", ["refused", "unhealthy", "crashing"])
def test_services_that_do_not_run_again_are_reported(
    tmp_path: Path, docker: Docker, home: HomeAssistant, monkeypatch: pytest.MonkeyPatch, trouble: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    directory = tmp_path / "home-stack"
    (directory / "backups" / "damaged.tar.gz").write_bytes(b"not an archive")

    def break_down() -> str:
        if trouble == "refused":
            docker.refuses = {"start"}
            return f"{BOTH} are not ready again."
        getattr(docker, trouble).add(HOME_ASSISTANT)
        return "Home Assistant is not ready again."

    said = break_down()
    with pytest.raises(HomeStackError) as raised:
        stack.snapshot(tmp_path)
    (name,) = [name for name in stack.snapshots(tmp_path) if name != "damaged"]
    assert str(raised.value) == f"The snapshot {name} was made. {said} Run pebbo doctor for details."

    def recover() -> None:
        docker.refuses, docker.unhealthy, docker.crashing = set(), set(), set()
        stack.start(tmp_path)

    recover()
    break_down()
    with pytest.raises(HomeStackError, match=f"The snapshot cannot be read .*{re.escape(said)}"):
        stack.restore(tmp_path, "damaged")

    recover()
    outdated(directory, docker)
    docker.images.add(images.HOME_ASSISTANT.reference)

    def full(path: Path, text: str, mode: int) -> Path:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(layout, "_prepare", full)
    break_down()
    with pytest.raises(HomeStackError, match=f"files cannot be written .*{re.escape(said)}"):
        stack.install(tmp_path)


@pytest.mark.parametrize("fault", [*FAULTS, "sandbox"])
def test_nothing_is_started_again_on_an_open_stack(
    tmp_path: Path, docker: Docker, home: HomeAssistant, fault: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    if fault == "sandbox":
        docker.containers[SANDBOX]["Health"], message = "unhealthy", INSIDE
    else:
        message = open_up(docker, fault)

    with pytest.raises(HomeStackError) as raised:
        stack.snapshot(tmp_path)

    (name,) = stack.snapshots(tmp_path)
    shown = str(raised.value)
    assert shown.startswith(f"The snapshot {name} was made. {BOTH} were not started again. ")
    assert message in shown and docker.compose("start") == [] and states(docker) == ["exited"] * 2


def test_a_tool_that_is_still_at_work_keeps_the_services_stopped(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    name = stack.snapshot(tmp_path)
    docker.containers["snapshot"] = {"State": "running", "Health": "", "StartedAt": "synthetic"}
    tools, starts = docker.tools(), len(docker.compose("start"))
    for act in (lambda: stack.snapshot(tmp_path), lambda: stack.restore(tmp_path, name)):
        with pytest.raises(HomeStackError, match="still runs in Docker"):
            act()
    assert docker.tools() == tools and states(docker) == ["running"] * 2

    # The command gave up waiting, but its container works on: nothing writes next to it.
    docker.containers.pop("snapshot")
    docker.tool_printed, docker.leaves_tool = "", True
    with pytest.raises(HomeStackError, match=r"were not started again\. A snapshot or a restore still"):
        stack.snapshot(tmp_path)
    assert states(docker) == ["exited"] * 2 and len(docker.compose("start")) == starts
    ups = len(docker.compose("up"))
    for begin in (stack.start, stack.restart):
        with pytest.raises(HomeStackError, match=r"still runs in Docker\. .* Nothing was started\."):
            begin(tmp_path)
        assert states(docker) == ["exited"] * 2
    assert docker.compose("restart") == [] and len(docker.compose("up")) == ups

    docker.containers["snapshot"]["State"] = "exited"
    stack.start(tmp_path)
    assert states(docker) == ["running"] * 2
    assert [service.name for service in stack.status(tmp_path)] == list(layout.SERVICES)


@pytest.mark.parametrize("state", ["created", "running", "paused", "restarting", "removing", "synthetic"])
@pytest.mark.parametrize("services", ["running", "exited"])
def test_restart_refuses_while_a_tool_may_be_at_work(
    tmp_path: Path, docker: Docker, home: HomeAssistant, services: str, state: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    if services == "exited":
        stack.stop(tmp_path)
        docker.containers[SANDBOX].update(State="running", Health="healthy")
    docker.containers["snapshot"] = {"State": state, "Health": "", "StartedAt": "synthetic"}
    before, changes = tree(tmp_path), len(docker.changes())

    if state == "created":  # It never ran, so it is not at work.
        stack.restart(tmp_path)
        assert len(docker.compose("restart")) == 1 and states(docker) == ["running"] * 2
        return
    with pytest.raises(HomeStackError, match=r"still runs in Docker\. .* Nothing was started\."):
        stack.restart(tmp_path)

    assert len(docker.changes()) == changes and tree(tmp_path) == before
    assert states(docker) == [services] * 2


@pytest.mark.parametrize("fault", [*FAULTS, "sandbox"])
def test_restart_stops_an_open_stack_while_a_tool_is_at_work(
    tmp_path: Path, docker: Docker, home: HomeAssistant, fault: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    docker.containers["snapshot"] = {"State": "running", "Health": "", "StartedAt": "synthetic"}
    if fault == "sandbox":
        docker.containers[SANDBOX]["Health"], message = "unhealthy", INSIDE
    else:
        message = open_up(docker, fault)
    ups = len(docker.compose("up"))

    with pytest.raises(HomeStackError, match="still runs in Docker") as raised:
        stack.restart(tmp_path)

    assert message in str(raised.value) and f"{BOTH} were stopped." in str(raised.value)
    assert docker.stops() == [URGENT] and states(docker) == ["exited"] * 2
    assert docker.compose("restart") == [] and len(docker.compose("up")) == ups
    assert docker.containers["snapshot"]["State"] == "running"


def test_restart_looks_for_a_tool_again_right_before_it_restarts(
    tmp_path: Path, docker: Docker, home: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    ups, real = len(docker.compose("up")), docker._exec

    def checking(name: str, command: list[str]) -> Completed:
        if "check_config" in command:  # Takes minutes, in which the services end and a tool begins.
            docker._stop([HOME_ASSISTANT, MUSIC_ASSISTANT])
            docker.containers["snapshot"] = {"State": "running", "Health": "", "StartedAt": "synthetic"}
        return real(name, command) if name == SANDBOX else Completed(0, "")

    monkeypatch.setattr(docker, "_exec", checking)
    with pytest.raises(HomeStackError, match="still runs in Docker"):
        stack.restart(tmp_path)
    assert docker.compose("restart") == [] and len(docker.compose("up")) == ups
    assert states(docker) == ["exited"] * 2


# The command that began a restore is gone, but what it started is not: ``install`` in between.


def folders(root: Path) -> list[str]:
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_dir())


def swap_away(directory: Path, *names: str) -> None:
    """The state in the middle of a restore: folders moved out, the new ones not in place."""
    for name in names:
        kept, waiting = directory / "replaced" / "synthetic", directory / ".restore-synthetic"
        kept.mkdir(exist_ok=True)
        waiting.mkdir(exist_ok=True)
        shutil.copytree(directory / name, waiting / name)
        move_folder(directory / name, kept / name)


@pytest.mark.parametrize("fails", [False, True])
def test_install_does_not_get_in_the_way_of_a_restore_that_swaps_the_folders(
    tmp_path: Path, docker: Docker, home: HomeAssistant, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    stack = make(docker, home)
    first = stack.install(tmp_path)
    directory = tmp_path / "home-stack"
    notes = directory / "homeassistant" / "notes.yaml"
    notes.write_text("before\n", encoding="utf-8")
    name = stack.snapshot(tmp_path)
    notes.write_text("after\n", encoding="utf-8")
    stack.stop(tmp_path)
    docker.containers["snapshot"] = {"State": "running", "Health": "", "StartedAt": "synthetic"}
    changes, real, seen = len(docker.changes()), os.replace, []
    monkeypatch.setattr(snapshot, "MOVE_SECONDS", 0.3)

    def replace(source: Any, target: Any) -> None:
        if (source, target) not in seen:
            seen.append((source, target))
        if fails and seen.index((source, target)) == 3:
            # The second folder can never be put in place, so all goes back.
            raise PermissionError("synthetic")
        move_folder(source, target, real)
        # After every single step somebody runs setup again.
        monkeypatch.setattr(os, "replace", real)
        before = tree(directory), folders(directory)
        with pytest.raises(HomeStackError, match=r"still runs in Docker\. .* Nothing was started\."):
            stack.install(tmp_path)
        assert (tree(directory), folders(directory)) == before
        monkeypatch.setattr(os, "replace", replace)

    monkeypatch.setattr(os, "replace", replace)
    if fails:
        with pytest.raises(snapshot.SnapshotError, match="The data is as it was"):
            snapshot.restore(directory, name, "20270102T000000Z")
    else:
        snapshot.restore(directory, name, "20270102T000000Z")
    monkeypatch.setattr(os, "replace", real)

    assert len(seen) == (7 if fails else 4) and len(docker.changes()) == changes
    assert notes.read_text(encoding="utf-8") == ("after\n" if fails else "before\n")
    assert not list(directory.glob(".restore-*")) and (directory / "music-assistant").is_dir()
    docker.containers["snapshot"]["State"] = "exited"
    assert stack.install(tmp_path) == first and states(docker) == ["running"] * 2


@pytest.mark.parametrize("fault", ["", *FAULTS, "sandbox"])
@pytest.mark.parametrize("tool", ["running", "paused", "synthetic", "exited"])
@pytest.mark.parametrize("missing", [(HOME_ASSISTANT,), (HOME_ASSISTANT, MUSIC_ASSISTANT)])
def test_install_touches_nothing_while_a_restore_is_at_work_or_unfinished(
    tmp_path: Path, docker: Docker, home: HomeAssistant, missing: tuple[str, ...], tool: str, fault: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    directory = tmp_path / "home-stack"
    swap_away(directory, *missing)
    docker.containers["snapshot"] = {"State": tool, "Health": "", "StartedAt": "synthetic"}
    docker.containers[MUSIC_ASSISTANT].update(State="exited", Health="")
    if fault == "sandbox":
        docker.containers[SANDBOX]["Health"], message = "unhealthy", INSIDE
    else:
        message = open_up(docker, fault) if fault else ""
    before, changes = (tree(directory), folders(directory)), len(docker.changes())

    said = "A restore did not finish" if tool == "exited" else "still runs in Docker"
    with pytest.raises(HomeStackError, match=f"{said}.* Nothing was started") as raised:
        stack.install(tmp_path)

    assert (tree(directory), folders(directory)) == before
    assert not any((directory / name).exists() for name in missing)
    # The only thing it may do: stop what runs on an open stack.
    assert len(docker.changes()) == changes + bool(fault) and message in str(raised.value)
    assert docker.stops() == ([(30, [HOME_ASSISTANT])] if fault else [])
    assert docker.containers["snapshot"]["State"] == tool


@pytest.mark.parametrize("left", ["tool", "folder"])
def test_install_looks_again_after_the_downloads(
    tmp_path: Path, docker: Docker, home: HomeAssistant, monkeypatch: pytest.MonkeyPatch, left: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    stack.stop(tmp_path)
    directory = tmp_path / "home-stack"
    docker.images.discard(images.MUSIC_ASSISTANT.reference)
    real = engine.Docker.pull

    def pull(self: engine.Docker, reference: str) -> Completed:
        swap_away(directory, HOME_ASSISTANT)
        state = "running" if left == "tool" else "exited"
        docker.containers["snapshot"] = {"State": state, "Health": "", "StartedAt": "synthetic"}
        return real(self, reference)

    monkeypatch.setattr(engine.Docker, "pull", pull)
    ups = len(docker.compose("up"))
    with pytest.raises(HomeStackError, match="still runs" if left == "tool" else "did not finish"):
        stack.install(tmp_path)
    assert not (directory / HOME_ASSISTANT).exists() and len(docker.compose("up")) == ups


@pytest.mark.parametrize("damage", ["missing", "broken"])
def test_install_repairs_what_a_restore_needs_and_leaves_the_data_to_it(
    tmp_path: Path, docker: Docker, home: HomeAssistant, damage: str
) -> None:
    stack = make(docker, home)
    first = stack.install(tmp_path)
    name = stack.snapshot(tmp_path)
    stack.stop(tmp_path)
    directory = tmp_path / "home-stack"
    swap_away(directory, MUSIC_ASSISTANT)
    compose, tools = directory / "compose.yaml", directory / "tools" / "snapshot.py"
    wanted = compose.read_bytes(), tools.read_bytes()
    tools.unlink()
    if damage == "missing":
        compose.unlink()
    else:
        compose.write_text("broken: [\n", encoding="utf-8")
    ups = len(docker.compose("up"))
    with pytest.raises(HomeStackError):
        stack.restore(tmp_path, name)

    with pytest.raises(HomeStackError, match="A restore did not finish"):
        stack.install(tmp_path)
    assert (compose.read_bytes(), tools.read_bytes()) == wanted
    assert not (directory / MUSIC_ASSISTANT).exists() and len(docker.compose("up")) == ups

    stack.restore(tmp_path, name)
    assert (directory / MUSIC_ASSISTANT).is_dir() and not list(directory.glob(".restore-*"))
    assert stack.install(tmp_path) == first


@pytest.mark.parametrize("missing", [HOME_ASSISTANT, MUSIC_ASSISTANT])
def test_an_update_waits_until_the_restore_is_finished(
    tmp_path: Path, docker: Docker, home: HomeAssistant, missing: str
) -> None:
    stack = make(docker, home)
    first = stack.install(tmp_path)
    name = stack.snapshot(tmp_path)
    stack.stop(tmp_path)
    directory = tmp_path / "home-stack"
    earlier = outdated(directory, docker)
    swap_away(directory, missing)
    before, changes = (tree(directory), folders(directory)), len(docker.changes())

    with pytest.raises(HomeStackError, match="A restore did not finish"):
        stack.install(tmp_path)

    assert (tree(directory), folders(directory)) == before and len(docker.changes()) == changes
    assert (directory / "compose.yaml").read_text(encoding="utf-8") == earlier
    docker.images.add(images.HOME_ASSISTANT.reference)  # The recorded Docker knows no earlier image.
    stack.restore(tmp_path, name)
    assert stack.install(tmp_path) == first
    assert [entry for entry in stack.snapshots(tmp_path) if entry.endswith("-before-update")]


@pytest.mark.parametrize("recovery", [True, False])
def test_a_helper_image_does_not_identify_the_home_assistant_version(
    tmp_path: Path, docker: Docker, home: HomeAssistant, recovery: bool
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    directory = tmp_path / "home-stack"
    compose = directory / "compose.yaml"
    current = compose.read_text(encoding="utf-8")
    prefix, service = current.split("  homeassistant:\n    image: ")
    earlier = (
        prefix
        + "  homeassistant:\n    image: "
        + service.replace(images.HOME_ASSISTANT.digest, "sha256:" + "0" * 64, 1)
    )
    compose.write_text(earlier, encoding="utf-8")
    if recovery:
        stack.stop(tmp_path)
        swap_away(directory, MUSIC_ASSISTANT)
        before = tree(directory), folders(directory), docker.changes()
        with pytest.raises(HomeStackError, match="did not finish"):
            stack.install(tmp_path)
        assert (tree(directory), folders(directory), docker.changes()) == before
    else:
        stack.install(tmp_path)
        assert any(name.endswith("-before-update") for name in stack.snapshots(tmp_path))


def test_repair_cannot_guess_the_versions_of_an_interrupted_pair(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    name = stack.snapshot(tmp_path)
    stack.stop(tmp_path)
    directory = tmp_path / "home-stack"
    swap_away(directory, HOME_ASSISTANT)
    docker.containers.pop(MUSIC_ASSISTANT)
    compose = directory / "compose.yaml"
    original = compose.read_bytes()
    compose.unlink()
    before = tree(directory), folders(directory), docker.changes()
    with pytest.raises(HomeStackError, match="did not finish"):
        stack.install(tmp_path)
    assert (tree(directory), folders(directory), docker.changes()) == before
    compose.write_bytes(original)
    stack.restore(tmp_path, name)
    assert states(docker) == ["running"] * 2


def test_restart_names_the_tool_at_work_before_what_it_left_so_far(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    # Moving the folder away, the advice for a restore that ended, would harm one at work.
    stack = make(docker, home)
    stack.install(tmp_path)
    stack.stop(tmp_path)
    (tmp_path / "home-stack" / ".restore-synthetic").mkdir()
    docker.containers["snapshot"] = {"State": "running", "Health": "", "StartedAt": "synthetic"}
    for act in (stack.start, stack.restart):
        with pytest.raises(HomeStackError, match="still runs in Docker") as raised:
            act(tmp_path)
        assert ".restore-" not in str(raised.value)
    assert docker.compose("restart") == [] and states(docker) == ["exited"] * 2


def test_check_does_not_call_the_access_fine_when_docker_stops_answering(
    tmp_path: Path, docker: Docker, home: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    real = stack._seal_checks

    def later(*arguments: Any) -> Any:
        docker.silent = -1  # The first question was answered, the next ones are not.
        return real(*arguments)

    monkeypatch.setattr(stack, "_seal_checks", later)
    checks = {check.id: check for check in stack.check(tmp_path)}
    for name in ("home_stack_network", "home_stack_access"):
        assert checks[name].status == "error" and UNKNOWN in checks[name].message


# --- the first run of Home Assistant ---


@pytest.mark.parametrize(
    "done",
    [
        {"user": False, "core_config": False, "analytics": True, "integration": False},  # asks for a location
        {"user": False, "core_config": True, "analytics": False, "integration": False},  # asks for analytics
        {"user": True, "core_config": False, "analytics": True, "integration": False},
        {"user": False, "core_config": True, "analytics": True, "integration": False, "cloud": False},
        {"user": False, "core_config": True, "analytics": True},
        {"user": False},
    ],
)
def test_no_account_is_created_when_the_first_run_is_not_the_prepared_one(
    tmp_path: Path, docker: Docker, home: HomeAssistant, done: dict[str, bool]
) -> None:
    home.done = dict(done)

    with pytest.raises(HomeStackError, match="not in the state Pebbo prepares"):
        make(docker, home).install(tmp_path)

    assert home.account == {} and home.client_ids == set()
    assert home.done == done and home.long_lived == {} and home.sessions == {}
    assert not (tmp_path / "home-stack" / "secrets").exists() or not list(
        (tmp_path / "home-stack" / "secrets").iterdir()
    )


def test_no_token_is_made_while_the_first_run_is_not_finished(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    home.finishes = False
    with pytest.raises(HomeStackError, match="did not finish its first run"):
        make(docker, home).install(tmp_path)
    assert home.long_lived == {} and home.sessions == {}
    assert not (tmp_path / "home-stack" / "secrets" / "home-assistant-token").exists()

    home.finishes = True
    account = dict(home.account)
    connection = make(docker, home).install(tmp_path)
    assert home.account == account and home.onboarded and connection.token in home.long_lived


@pytest.mark.parametrize(
    "extra",
    [
        "",
        "killed writer",
        "container",
        "homeassistant/foreign",
        "backups/previous.tar.gz",
        "secrets/key",
        ".pebbo-pending-folder/",
    ],
)
def test_a_first_install_interrupted_between_data_folders(
    tmp_path: Path, docker: Docker, home: HomeAssistant, monkeypatch: pytest.MonkeyPatch, extra: str
) -> None:
    directory = tmp_path / "home-stack"
    mkdir = Path.mkdir
    pending = None
    if extra == "killed writer":
        # An attempt before this one was killed while it wrote its first record, as publish() does.
        directory.mkdir()
        descriptor, name = tempfile.mkstemp(dir=directory, prefix=layout.PENDING)
        os.write(descriptor, b'{"project": "pebbo-ho')
        os.close(descriptor)
        pending, extra = Path(name), ""

    def interrupt(path: Path, *args: Any, **kwargs: Any) -> None:
        if path == directory / MUSIC_ASSISTANT:
            raise OSError("synthetic interruption")
        mkdir(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "mkdir", interrupt)
        with pytest.raises(HomeStackError, match="cannot be written"):
            make(docker, home).install(tmp_path)
    assert (directory / HOME_ASSISTANT).is_dir() and not (directory / MUSIC_ASSISTANT).exists()
    assert not docker.containers
    stack = make(docker, home)
    if extra:
        if extra == "container":
            docker.folder = str(directory)
            docker.containers[HOME_ASSISTANT] = {"State": "exited", "Health": "", "StartedAt": "synthetic"}
        elif extra.endswith("/"):
            (directory / extra).mkdir()  # A folder is nobody's private copy of a record.
        else:
            (directory / extra).write_bytes(b"keep")
        before = tree(directory), folders(directory), docker.changes()
        with pytest.raises(HomeStackError, match="both service folders"):
            stack.install(tmp_path)
        assert (tree(directory), folders(directory), docker.changes()) == before
    else:
        plan = stack.plan(tmp_path)
        connection = stack.install(tmp_path)
        assert "Restore" not in " ".join(plan)
        assert stack.install(tmp_path) == connection
        assert states(docker) == ["running"] * 2 and not stack.snapshots(tmp_path)
        # What the killed attempt left is ignored, never adopted and never removed.
        assert pending is None or pending.read_bytes() == b'{"project": "pebbo-ho'


def test_an_interrupted_install_is_completed_with_the_same_account(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    home.websocket = False
    with pytest.raises(HomeStackError, match="refused the connection for commands"):
        make(docker, home).install(tmp_path)
    account = dict(home.account)
    assert account and home.sessions == {} and home.long_lived == {}

    home.websocket = True
    connection = make(docker, home).install(tmp_path)

    assert home.account == account
    assert connection.token in home.long_lived
    assert home.onboarded and home.sessions == {}


# --- Pebbo's access token ---


def test_home_assistant_allows_a_token_name_only_once(home: HomeAssistant) -> None:
    client = Client(home.port)
    access, _ = client.tokens(client.create_owner("Owner", "owner", "a synthetic password", "en"))

    first = client.long_lived_token(access, "Synthetic")
    with pytest.raises(HomeAssistantError, match="did not create an access token"):
        client.long_lived_token(access, "Synthetic")
    assert client.long_lived_tokens(access) == [(home.long_lived[first]["id"], "Synthetic")]

    with pytest.raises(HomeAssistantError, match="did not revoke"):
        client.delete_token(access, "unknown")
    client.delete_token(access, home.long_lived[first]["id"])
    assert home.long_lived == {} and client.long_lived_tokens(access) == []
    assert client.long_lived_token(access, "Synthetic") != first


def test_a_lost_token_is_replaced_with_the_first_sign_in(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    first = make(docker, home).install(tmp_path)
    (name,) = home.names()
    earlier = home.long_lived[first.token]["id"]

    # The file is gone, but Home Assistant still has the token of that name.
    (tmp_path / "home-stack" / "secrets" / "home-assistant-token").unlink()
    second = make(docker, home).install(tmp_path)
    assert second.token != first.token
    assert list(home.long_lived) == [second.token] and home.names() == [name]
    assert home.deleted == [earlier]

    home.long_lived.clear()  # revoked in Home Assistant
    third = make(docker, home).install(tmp_path)
    assert list(home.long_lived) == [third.token] and home.names() == [name]
    assert home.deleted == [earlier]
    assert secret(tmp_path / "home-stack", "home-assistant-token") == third.token + "\n"


def test_only_the_token_of_this_stack_is_ever_replaced(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    first = make(docker, home).install(tmp_path)
    (name,) = home.names()
    earlier = home.long_lived[first.token]["id"]
    other = "Pebbo 0a1b2c3d" if name != "Pebbo 0a1b2c3d" else "Pebbo 3d2c1b0a"
    # Tokens of the owner, of another Pebbo and of another instance, with names close to this one.
    foreign = {home.add_token(label): label for label in ("Pebbo", other, name.upper(), name + " ", "Phone")}
    kept = {token: dict(home.long_lived[token]) for token in foreign}

    (tmp_path / "home-stack" / "secrets" / "home-assistant-token").unlink()
    second = make(docker, home).install(tmp_path)

    assert home.deleted == [earlier] and first.token not in home.long_lived
    assert {token: home.long_lived[token] for token in foreign} == kept
    assert home.long_lived[second.token]["name"] == name
    assert sorted(home.names()) == sorted([*foreign.values(), name])


def test_a_stack_that_lost_its_name_makes_a_new_one_and_touches_no_token(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    first = make(docker, home).install(tmp_path)
    (name,) = home.names()
    secrets = tmp_path / "home-stack" / "secrets"
    (secrets / "home-assistant-token").unlink()
    (secrets / "home-assistant-token-name").write_text("Pebbo\n", encoding="utf-8")  # not a name of a stack

    second = make(docker, home).install(tmp_path)

    renamed = secret(tmp_path / "home-stack", "home-assistant-token-name").strip()
    assert OWN_NAME.fullmatch(renamed) and renamed != name
    assert home.deleted == [] and set(home.long_lived) == {first.token, second.token}
    assert home.long_lived[second.token]["name"] == renamed


def test_an_account_pebbo_cannot_use_is_left_alone(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    make(docker, home).install(tmp_path)
    home.account["password"] = "changed by the owner"  # noqa: S105
    home.long_lived.clear()
    before = tree(tmp_path / "home-stack")

    with pytest.raises(HomeStackError, match="long-lived access token") as raised:
        make(docker, home).install(tmp_path)

    assert "changed by the owner" not in str(raised.value)
    assert tree(tmp_path / "home-stack") == before
    assert home.long_lived == {} and home.deleted == []


def test_a_new_version_gets_a_snapshot_first_and_keeps_the_old_file(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    first = make(docker, home).install(tmp_path)
    directory = tmp_path / "home-stack"
    earlier = outdated(directory, docker)

    second = make(docker, home).install(tmp_path)

    assert second == first
    assert snapshot.names(directory) == ["20270101T000001Z-before-update"]
    assert docker.warm == [[]]  # taken while both services were stopped
    assert (directory / "replaced" / "20270101T000001Z" / "compose.yaml").read_text(
        encoding="utf-8"
    ) == earlier
    assert images.HOME_ASSISTANT.digest in (directory / "compose.yaml").read_text(encoding="utf-8")
    assert all(container["State"] == "running" for container in docker.containers.values())
    # The download came first, then the snapshot, then the new file and the start.
    order = [line[1] if line[1] == "pull" else (line[8:11] or line[1:2]) for line in docker.changes()[-4:]]
    assert order[0] == "pull" and order[1] == ["stop"]
    assert order[2][:2] == ["--profile", "tools"] and order[3][:1] == ["up"]


# --- check ---


def privacy() -> str:
    return "ok" if os.name == "posix" else "skipped"


def test_check_is_empty_without_a_stack_and_all_ok_with_one(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    assert stack.check(tmp_path) == []
    assert docker.calls == []

    connection = stack.install(tmp_path)
    before, asked = tree(tmp_path), len(docker.changes())
    checks = stack.check(tmp_path)

    assert [(check.id, check.status) for check in checks] == [
        ("home_stack_files", "ok"),
        ("home_stack_privacy", privacy()),
        ("home_stack_services", "ok"),
        ("home_stack_network", "ok"),
        ("home_stack_access", "ok"),
        ("home_stack_browser", "ok"),
        ("home_stack_home_assistant", "ok"),
        ("home_stack_music_assistant", "ok"),
    ]
    assert tree(tmp_path) == before and len(docker.changes()) == asked
    shown = " ".join(check.message + check.fix for check in checks)
    assert connection.token not in shown and home.account["password"] not in shown


def test_check_names_what_is_wrong_and_how_to_correct_it(
    tmp_path: Path,
    docker: Docker,
    home: HomeAssistant,
    music: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    directory = tmp_path / "home-stack"

    def found(identifier: str) -> tuple[str, str, str]:
        (check,) = [check for check in stack.check(tmp_path) if check.id == identifier]
        return check.status, check.message, check.fix

    # It says what was compared, not what a browser makes of it.
    assert found("home_stack_browser")[1] == (
        "The local page http://127.0.0.1:8124 and both services send this version's browser policies."
    )
    monkeypatch.setattr(stack_module, "browser_problems", lambda settings: ["Synthetic finding."])
    assert found("home_stack_browser") == (
        "error",
        "Synthetic finding.",
        "Do not open the two services in a browser. Run setup with the managed home stack again.",
    )
    music["up"] = False
    assert found("home_stack_music_assistant")[0] == "error"
    home.version = "2099.1.0"
    assert found("home_stack_home_assistant")[:2] == (
        "warning",
        "Home Assistant 2099.1.0 runs instead of the pinned version.",
    )
    home.components.remove("mcp_server")
    assert found("home_stack_home_assistant")[:2] == ("error", "Home Assistant's MCP server is switched off.")
    home.long_lived.clear()
    assert found("home_stack_home_assistant") == (
        "error",
        "Pebbo has no valid access token for Home Assistant.",
        "Run setup with the managed home stack again.",
    )

    docker.host_ip = "0.0.0.0"  # noqa: S104
    assert found("home_stack_access")[:2] == (
        "error",
        "Port 8123/tcp is reachable from other computers. Port 8095/tcp is reachable from other computers. "
        "Port 8124/tcp is reachable from other computers.",
    )
    docker.report = {"sealed": False, "problems": [ROUTE]}
    open_network = f"{BOTH} are not stopped although the network is not shown to be sealed. {ROUTE}"
    assert found("home_stack_network") == ("error", open_network, STOP_NOW)

    with (directory / "homeassistant" / "configuration.yaml").open("a", encoding="utf-8") as file:
        file.write("default_config:\nmy:\n")
    status, message, _ = found("home_stack_configuration")
    assert status == "warning" and "default_config, my" in message
    (directory / "tools" / "gateway.py").write_text("# changed\n", encoding="utf-8")
    assert found("home_stack_files")[:2] == (
        "warning",
        "These files differ from this version of Pebbo: tools/gateway.py.",
    )

    docker.containers[HOME_ASSISTANT]["Health"] = "unhealthy"
    status, message, fix = found("home_stack_services")
    assert (status, message) == ("error", "Not running or not ready: Home Assistant.")
    assert fix == ""  # Starting does not help while the stack is open.
    # The isolation is reported although one service is not ready.
    assert found("home_stack_network") == ("error", open_network, STOP_NOW)
    assert found("home_stack_access")[0] == "error" and found("home_stack_access")[2] == STOP_NOW
    docker.host_ip, docker.report = "127.0.0.1", {"sealed": True, "problems": []}
    assert found("home_stack_services")[2] == "Start the stack: uv run python -m pebbo.homestack start"
    assert found("home_stack_network")[0] == found("home_stack_access")[0] == "ok"

    docker.engine = False
    assert found("home_stack_docker") == (
        "error",
        "Docker is not running. Pebbo cannot see whether the home stack runs and whether it is sealed.",
        "Start Docker.",
    )


def test_a_folder_that_other_accounts_can_enter_is_reported_and_closed_again(
    tmp_path: Path, docker: Docker, home: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = make(docker, home, posix=True)
    stack.install(tmp_path)
    directory = tmp_path / "home-stack"
    asked: list[Path] = []

    def opened(folder: Path) -> list[str]:
        asked.append(folder)
        return ["the folder itself", "backups"]

    monkeypatch.setattr(layout, "open_to_others", opened)
    (check,) = [check for check in stack.check(tmp_path) if check.id == "home_stack_privacy"]
    assert (check.status, check.fix) == ("warning", "Run setup with the managed home stack again.")
    assert check.message.endswith("these folders of the home stack: the folder itself, backups.")
    assert stack.plan(tmp_path) == ["Close the home stack's folder to the other accounts on this computer."]
    assert asked == [directory, directory]

    monkeypatch.setattr(layout, "open_to_others", lambda folder: [])
    (check,) = [check for check in stack.check(tmp_path) if check.id == "home_stack_privacy"]
    assert check.status == "ok" and stack.plan(tmp_path) == []

    elsewhere = make(docker, home, posix=False)
    (check,) = [check for check in elsewhere.check(tmp_path) if check.id == "home_stack_privacy"]
    assert check.status == "skipped" and elsewhere.plan(tmp_path) == []


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX access rights")
def test_sign_ins_and_snapshots_are_for_the_owner_only(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    name = stack.snapshot(tmp_path)
    stack.restore(tmp_path, name)
    directory = tmp_path / "home-stack"

    def mode(path: Path) -> int:
        return path.stat().st_mode & 0o777

    (kept,) = [path for path in (directory / "replaced").iterdir() if (path / "homeassistant").is_dir()]
    for folder in (directory, directory / "secrets", directory / "backups", directory / "replaced", kept):
        assert mode(folder) == 0o700, folder
    private = [*(directory / "secrets").iterdir(), directory / "backups" / f"{name}.tar.gz"]
    assert len(private) == 4 and all(mode(path) == 0o600 for path in private)

    # Opened by hand: reported, planned and closed again by the next install.
    for folder in (directory, directory / "backups"):
        folder.chmod(0o755)
    assert layout.open_to_others(directory) == ["the folder itself", "backups"]
    (check,) = [check for check in stack.check(tmp_path) if check.id == "home_stack_privacy"]
    assert check.status == "warning"
    assert stack.plan(tmp_path) == ["Close the home stack's folder to the other accounts on this computer."]
    stack.install(tmp_path)
    assert layout.open_to_others(directory) == [] and stack.plan(tmp_path) == []


# --- start, stop, restart ---


def test_stop_keeps_everything_and_start_brings_it_back(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    before = tree(tmp_path)

    stack.stop(tmp_path)
    assert docker.stops() == [
        GENTLE,
        (None, [SANDBOX, GATEWAY]),
    ]
    assert [service.state for service in stack.status(tmp_path)] == ["exited"] * 4
    assert tree(tmp_path) == before and set(REFERENCES) <= docker.images

    stack.start(tmp_path)
    assert stack.status(tmp_path)[0] == Service(SANDBOX, "id-sandbox", "running", "healthy")
    assert all(service.ready for service in stack.status(tmp_path))
    assert docker.compose("restart") == []


def test_start_reconnects_services_that_outlived_their_network(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    docker.restart_alone(SANDBOX)
    stack.start(tmp_path)
    assert docker.compose("restart") == [[HOME_ASSISTANT, MUSIC_ASSISTANT]]
    stack.start(tmp_path)
    assert len(docker.compose("restart")) == 1

    # A sandbox that ended and only comes back with this start: the same, and install as well.
    for action in (stack.start, stack.install):
        docker.containers[SANDBOX].update(State="exited", Health="")
        ups, restarts = len(docker.compose("up")), len(docker.compose("restart"))
        action(tmp_path)
        assert docker.compose("restart")[restarts:] == [[HOME_ASSISTANT, MUSIC_ASSISTANT]]
        assert len(docker.compose("up")) == ups + 2  # the second waits for the restarted services
        assert all(service.ready for service in stack.status(tmp_path))


def test_restart_refuses_a_configuration_with_errors(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)

    docker.configuration_valid = False
    with pytest.raises(HomeStackError, match="was not restarted"):
        stack.restart(tmp_path)
    assert docker.compose("restart") == []

    docker.configuration_valid = True
    stack.restart(tmp_path)
    assert docker.compose("restart") == [[HOME_ASSISTANT, MUSIC_ASSISTANT]]
    (asked,) = [line for line in docker.calls if "check_config" in line][-1:]
    assert asked[1:3] == ["exec", f"id-{HOME_ASSISTANT}"]


@pytest.mark.parametrize("action", ["start", "stop", "restart", "snapshot"])
def test_nothing_runs_where_no_stack_is_installed(
    tmp_path: Path, docker: Docker, home: HomeAssistant, action: str
) -> None:
    with pytest.raises(HomeStackError, match="not installed here"):
        getattr(make(docker, home), action)(tmp_path)
    assert docker.calls == [] and list(tmp_path.iterdir()) == []


# --- snapshot and restore ---


def test_a_snapshot_is_cold_and_a_restore_keeps_what_it_replaces(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    directory = tmp_path / "home-stack"
    configuration = directory / "homeassistant" / "configuration.yaml"
    good = configuration.read_text(encoding="utf-8")

    name = stack.snapshot(tmp_path)
    assert name == "20270101T000002Z-manual" and stack.snapshots(tmp_path) == [name]
    assert docker.warm == [[]]
    assert all(container["State"] == "running" for container in docker.containers.values())

    configuration.write_text("broken: [\n", encoding="utf-8")
    stack.restore(tmp_path, name)

    assert configuration.read_text(encoding="utf-8") == good
    (kept,) = (directory / "replaced").iterdir()
    assert (kept / "homeassistant" / "configuration.yaml").read_text(encoding="utf-8") == "broken: [\n"
    assert docker.warm == [[], []]
    assert all(container["State"] == "running" for container in docker.containers.values())
    assert (directory / "backups" / f"{name}.tar.gz").is_file()
    with tarfile_names(directory / "backups" / f"{name}.tar.gz") as members:
        assert not any("secrets" in member for member in members)

    with pytest.raises(HomeStackError, match="no snapshot named missing"):
        stack.restore(tmp_path, "missing")


def test_only_a_full_snapshot_can_finish_an_interrupted_restore(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    directory = tmp_path / "home-stack"
    for service in snapshot.DATA_DIRECTORIES:
        (directory / service / "example").write_bytes(b"first")
    # An earlier complete archive has no extra metadata or manifest.
    with tarfile.open(snapshot.archive_path(directory, "full"), "w:gz") as archive:
        for service in snapshot.DATA_DIRECTORIES:
            archive.add(directory / service, arcname=service)
    stack.stop(tmp_path)
    swap_away(directory, HOME_ASSISTANT)
    (directory / MUSIC_ASSISTANT / "example").write_bytes(b"second")
    with tarfile.open(snapshot.archive_path(directory, "single"), "w:gz") as archive:
        archive.add(directory / ".restore-synthetic" / HOME_ASSISTANT, arcname=HOME_ASSISTANT)
    before = tree(directory), folders(directory)
    ups = len(docker.compose("up"))
    with pytest.raises(HomeStackError, match="did not finish"):
        stack.snapshot(tmp_path)
    assert not docker.tools()
    with pytest.raises(HomeStackError, match="both"):
        stack.restore(tmp_path, "single")
    assert (tree(directory), folders(directory)) == before
    assert len(docker.compose("up")) == ups and not docker.compose("start")

    stack.restore(tmp_path, "full")
    assert not list(directory.glob(".restore-*")) and len(docker.compose("up")) == ups + 1
    assert all(
        (directory / service / "example").read_bytes() == b"first" for service in snapshot.DATA_DIRECTORIES
    )
    (old,) = (directory / "replaced").glob("*/restore-synthetic")
    assert (old / HOME_ASSISTANT / "example").read_bytes() == b"first"
    assert (old.parent / MUSIC_ASSISTANT / "example").read_bytes() == b"second"
    assert stack.snapshots(tmp_path) == ["full", "single"]


def test_a_missing_folder_blocks_starts_and_snapshots_even_without_a_marker(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    name = stack.snapshot(tmp_path)
    stack.stop(tmp_path)
    directory = tmp_path / "home-stack"
    move_folder(directory / MUSIC_ASSISTANT, directory / "held")
    before = tree(directory), folders(directory), docker.changes()
    for action in (stack.start, stack.restart, stack.install, stack.snapshot):
        with pytest.raises(HomeStackError, match="both"):
            action(tmp_path)
    assert (tree(directory), folders(directory), docker.changes()) == before
    assert any(check.id == "home_stack_data" for check in stack.check(tmp_path))
    stack.restore(tmp_path, name)
    assert (directory / MUSIC_ASSISTANT).is_dir()


def test_an_intact_reply_cannot_resume_an_already_unfinished_pair(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    directory = tmp_path / "home-stack"
    (directory / ".restore-earlier").mkdir()
    snapshot.archive_path(directory, "damaged").write_bytes(b"damaged")
    for action in (stack.start, stack.restart, stack.snapshot):
        with pytest.raises(HomeStackError, match="did not finish"):
            action(tmp_path)
    with pytest.raises(HomeStackError, match=r"cannot be read.*not started again"):
        stack.restore(tmp_path, "damaged")
    assert states(docker) == ["exited"] * 2 and not docker.compose("start")
    assert (directory / ".restore-earlier").is_dir()


def test_a_restore_that_fails_leaves_the_data_and_starts_the_services_again(
    tmp_path: Path, docker: Docker, home: HomeAssistant
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    directory = tmp_path / "home-stack"
    (directory / "backups" / "damaged.tar.gz").write_bytes(b"not an archive")
    before = tree(directory)

    with pytest.raises(HomeStackError, match="The snapshot cannot be read"):
        stack.restore(tmp_path, "damaged")

    assert tree(directory) == before
    assert sorted(path.name for path in directory.iterdir() if path.name.startswith(".restore")) == []
    assert list((directory / "replaced").iterdir()) == []
    assert docker.warm == [[]]
    assert docker.compose("start") == [[HOME_ASSISTANT, MUSIC_ASSISTANT]]
    assert all(container["State"] == "running" for container in docker.containers.values())


@pytest.mark.parametrize(
    "printed",
    [
        '{"error": "The snapshot could not be put in place (PermissionError).", "intact": false}',
        '{"error": "A tool that does not say whether the data is as it was."}',
        "",  # the tool ended without a word
    ],
)
def test_a_restore_that_may_have_left_half_the_data_starts_nothing(
    tmp_path: Path, docker: Docker, home: HomeAssistant, printed: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    name = stack.snapshot(tmp_path)
    starts, ups = len(docker.compose("start")), len(docker.compose("up"))
    docker.tool_printed = printed

    with pytest.raises(HomeStackError) as raised:
        stack.restore(tmp_path, name)

    shown = str(raised.value)
    assert f"{BOTH} stay stopped, because it is not certain that their data is complete." in shown
    assert "move every folder whose name starts with .restore- out of the home stack's folder" in shown
    assert (len(docker.compose("start")), len(docker.compose("up"))) == (starts, ups)
    assert [docker.containers[name]["State"] for name in (HOME_ASSISTANT, MUSIC_ASSISTANT)] == ["exited"] * 2


@pytest.mark.parametrize("standing", ["held", "unreadable"])
def test_an_instance_held_back_after_a_backup_restore_keeps_setup_and_doctor_from_the_stack(
    tmp_path: Path, docker: Docker, home: HomeAssistant, standing: str
) -> None:
    stack = make(docker, home)
    stack.install(tmp_path)
    managed = cast(SetupStack, stack)
    database = tmp_path / DATABASE

    # A free instance: setup gets as far as the stack's address, which is not HTTPS yet, so it cannot
    # be connected (decision 198). Nothing is changed.
    before = tree(tmp_path)
    for dry_run in (True, False):
        with pytest.raises(SetupError, match="no credentials over http://"):
            run_setup(SetupOptions(tmp_path, managed_home=True, dry_run=dry_run), {}, managed)
    assert tree(tmp_path) == before

    if standing == "held":
        # What a restored backup carries until its owner has reviewed and released it.
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript(restored.SCHEMA)
            restored.mark_in(db, 0.0, 0.0)
            restored.set_state(db, "review")
    else:
        database.write_bytes(b"synthetic: not a database")
    assert restored.standing(database) == standing
    before, asked, running = tree(tmp_path), len(docker.calls), states(docker)

    report = doctor.run_doctor(tmp_path, {}, stack=managed)
    found = [item.id for item in report.items]
    assert not report.ok and report.items[0].id == "restore"
    assert "managed_home" not in found and not [name for name in found if name.startswith("home_stack")]
    for dry_run in (True, False):
        with pytest.raises(SetupError, match="setup only changes its settings"):
            run_setup(SetupOptions(tmp_path, managed_home=True, dry_run=dry_run), {}, managed)
    assert len(docker.calls) == asked and tree(tmp_path) == before and states(docker) == running

    # The stack's own commands never open the database, so a restart of the services after a
    # snapshot, with an engine that is asked for its ID again, leaves the instance as it is held.
    kept = database.read_bytes()
    docker.unreadable_after = {"start": 1}
    stack.snapshot(tmp_path)
    assert database.read_bytes() == kept and restored.standing(database) == standing
    assert sorted(path.name for path in tmp_path.iterdir()) == ["home-stack", "home-stack.lock", DATABASE]


def test_nothing_starts_while_a_restore_is_unfinished(
    tmp_path: Path, docker: Docker, home: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = make(docker, home)
    first = stack.install(tmp_path)
    directory = tmp_path / "home-stack"
    name = stack.snapshot(tmp_path)
    real, seen = os.replace, []
    monkeypatch.setattr(snapshot, "MOVE_SECONDS", 0.3)

    def replace(source: Any, target: Any) -> None:
        if (source, target) not in seen:
            seen.append((source, target))
        if seen.index((source, target)) in (3, 4):
            # The second folder can never be put in place, nor the first taken back.
            raise PermissionError("synthetic")
        move_folder(source, target, real)

    monkeypatch.setattr(os, "replace", replace)
    with pytest.raises(HomeStackError, match="stay stopped"):
        stack.restore(tmp_path, name)
    monkeypatch.setattr(os, "replace", real)
    ups = len(docker.compose("up"))
    left = ".restore-20270101T000003Z"
    assert (directory / left).is_dir() and not (directory / "music-assistant").exists()

    said = f"A restore did not finish ({left} is still there), so the data of {BOTH} may be incomplete."
    for action in ("start", "install", "restart"):
        with pytest.raises(HomeStackError) as raised:
            getattr(stack, action)(tmp_path)
        assert str(raised.value).startswith(f"{said} Nothing was started. Restore a snapshot, or ")
    assert len(docker.compose("up")) == ups and docker.compose("restart") == []
    (check,) = [check for check in stack.check(tmp_path) if check.id == "home_stack_data"]
    assert (check.status, check.message) == ("error", said)
    assert "Use the restore command" in check.fix and "move every folder" not in check.fix

    # Restoring a snapshot completes the data, keeps what the unfinished attempt left, and starts.
    stack.restore(tmp_path, name)
    assert not list(directory.glob(".restore-*"))
    (kept,) = (directory / "replaced").glob("*/restore-20270101T000003Z")
    assert kept.is_dir() and kept.parent.name > "20270101T000003Z"
    assert (directory / "music-assistant").is_dir()
    assert all(container["State"] == "running" for container in docker.containers.values())
    assert "home_stack_data" not in [check.id for check in stack.check(tmp_path)]
    assert stack.install(tmp_path) == first


@contextlib.contextmanager
def tarfile_names(path: Path) -> Iterator[list[str]]:
    with tarfile.open(path) as archive:
        yield archive.getnames()


# --- Home Assistant's local API ---


class Listener:
    """A program on a loopback port that is not Home Assistant, and everything that reached it."""

    def __init__(self) -> None:
        self.port = 0
        # Each request as its method, its path, its Authorization header and its body.
        self.requests: list[tuple[str, str, str | None, bytes]] = []
        # Answers with this status and points to ``location``, except for the paths in ``served``.
        self.status = 200
        self.location = ""
        self.served: set[str] = set()

    def paths(self) -> set[str]:
        return {path for _, path, _, _ in self.requests}


def _listening(stack: contextlib.ExitStack) -> Listener:
    state = Listener()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _answer(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            state.requests.append((self.command, self.path, self.headers.get("Authorization"), body))
            onward = bool(state.location) and self.path not in state.served
            self.send_response(state.status if onward else 200)
            if onward:
                self.send_header("Location", state.location + self.path)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b"{}")
            self.close_connection = True

        do_GET = _answer
        do_POST = _answer

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    state.port = server.server_address[1]
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    stack.callback(server.server_close)
    stack.callback(server.shutdown)
    return state


@pytest.fixture
def elsewhere() -> Iterator[tuple[Listener, Listener]]:
    """A listener that sends every request on, and the one it points to. Both on loopback."""
    with contextlib.ExitStack() as stack:
        target, first = _listening(stack), _listening(stack)
        first.status, first.location = 307, f"http://127.0.0.1:{target.port}"
        yield first, target


def test_the_client_never_uses_a_proxy(home: HomeAssistant, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    client = Client(home.port)
    assert client.ready()
    assert client.onboarding() == {
        "user": False,
        "core_config": True,
        "analytics": True,
        "integration": False,
    }
    assert responds(home.port, "/manifest.json") and not responds(home.port, "/missing")
    # A request with JSON, one with a form and one with a token.
    access, refresh = client.tokens(client.create_owner("Owner", "owner", "a synthetic password", "en"))
    client.finish_onboarding(access)
    client.revoke(refresh)
    assert home.onboarded and home.revoked == [refresh]


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_no_request_follows_a_redirect_so_no_secret_reaches_another_target(
    elsewhere: tuple[Listener, Listener], status: int
) -> None:
    first, target = elsewhere
    first.status = status
    client = Client(first.port, timeout=5.0)
    token = "synthetic-token-" + "t" * 40

    assert not responds(first.port, "/manifest.json") and not client.ready()
    assert not client.token_valid(token)
    assert client.configuration(token) == {}
    assert client.set_region(token, "Europe/Zurich", "en") is False
    client.revoke("synthetic-refresh-token")
    refused: list[Callable[[], object]] = [
        client.onboarding,
        lambda: client.create_owner("Owner", "owner", "a synthetic password", "en"),
        lambda: client.sign_in("owner", "a synthetic password"),
        lambda: client.tokens("synthetic-code"),
        lambda: client.finish_onboarding(token),
        lambda: client.enable_mcp(token),
        lambda: client.long_lived_tokens(token),
        lambda: client.long_lived_token(token, "Pebbo 0a1b2c3d"),
        lambda: client.delete_token(token, "synthetic-id"),
    ]
    for call in refused:
        with pytest.raises(HomeAssistantError):
            call()

    # Everything went to the loopback port that was asked, and ended there.
    assert target.requests == []
    asked = {"/manifest.json", "/api/", "/api/config", "/api/onboarding", "/api/onboarding/users"}
    asked |= {"/auth/login_flow", "/auth/token", "/auth/revoke", "/api/onboarding/integration"}
    asked |= {"/api/config/config_entries/flow", "/api/websocket"}
    assert first.paths() == asked
    assert f"Bearer {token}" in {authorization for _, _, authorization, _ in first.requests}


def test_plan_follows_no_redirect_with_pebbos_token(
    tmp_path: Path, docker: Docker, elsewhere: tuple[Listener, Listener], monkeypatch: pytest.MonkeyPatch
) -> None:
    first, target = elsewhere
    first.served = {"/manifest.json"}  # looks like Home Assistant until it is asked for more
    settings = Settings(port=first.port)
    directory = tmp_path / "home-stack"
    layout.write(directory, settings, "20270101T000001Z")
    layout.bind_engine(directory, settings.project, ENDPOINT, docker.engine_id)
    token = "synthetic-token-" + "t" * 40
    (directory / "secrets" / "home-assistant-token").write_text(token + "\n", encoding="utf-8")
    # Music Assistant's port is fixed, so nothing here asks it. Home Assistant's is asked for real.
    monkeypatch.setattr(
        stack_module,
        "responds",
        lambda port, path, timeout=5.0: port == 8095 or responds(port, path, timeout),
    )
    stack = HomeStack(settings, runner=docker, endpoint=lambda: ENDPOINT, has_docker=lambda: True)
    before = tree(tmp_path)

    # A redirect is not a yes: the token counts as not accepted, and nothing is followed.
    assert stack.plan(tmp_path) == [
        "Give Pebbo a new access token for Home Assistant, because it has no valid one."
    ]
    assert [(path, authorization) for _, path, authorization, _ in first.requests] == [
        ("/manifest.json", None),
        ("/api/", f"Bearer {token}"),
    ]
    assert target.requests == [] and docker.calls == [] and tree(tmp_path) == before


def test_the_client_reports_a_home_assistant_that_is_not_there(home: HomeAssistant) -> None:
    with ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as unused:
        closed = unused.server_address[1]
    client = Client(closed, timeout=0.5)
    assert not client.ready()
    with pytest.raises(HomeAssistantError, match="does not answer on this computer"):
        client.onboarding()
    with pytest.raises(HomeAssistantError, match="does not answer on this computer"):
        client.long_lived_token("synthetic", "Pebbo")


def test_the_client_refuses_what_home_assistant_refuses(home: HomeAssistant) -> None:
    client = Client(home.port)
    with pytest.raises(HomeAssistantError, match="did not accept the sign-in"):
        client.tokens("unknown code")
    with pytest.raises(HomeAssistantError, match="did not accept the sign-in"):
        client.long_lived_token("unknown access token", "Pebbo")
    assert client.set_region("unknown access token", "Europe/Zurich", "de") is False
    assert client.sign_in("owner", "wrong") is None
    assert not client.token_valid("unknown token")
    assert client.configuration("unknown token") == {}
    with pytest.raises(HomeAssistantError, match="did not add its MCP server"):
        client.enable_mcp("unknown token")
    assert home.long_lived == {} and home.region == {}


# --- the command line ---


@pytest.fixture
def command(
    tmp_path: Path, docker: Docker, home: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[..., int]]:
    def build(settings: Settings, *, language: str) -> HomeStack:
        assert settings.port == 8123
        return make(docker, home, language=language)

    monkeypatch.setattr(cli, "HomeStack", build)
    yield lambda *arguments: cli.main(["--data-dir", str(tmp_path), *arguments])
    netguard.uninstall()


def test_the_command_line_walks_through_the_whole_life_of_a_stack(
    tmp_path: Path, home: HomeAssistant, command: Callable[..., int], capsys: pytest.CaptureFixture[str]
) -> None:
    assert command("check") == 0
    assert capsys.readouterr().out == "The home stack is not installed here.\n"
    assert command("status") == 0
    assert capsys.readouterr().out == ""
    assert command("plan") == 0
    assert "Download Home Assistant" in capsys.readouterr().out

    assert command("--language", "en", "install") == 0
    shown = capsys.readouterr().out
    assert (
        f"http://127.0.0.1:{home.port}/api/mcp/assist" in shown and "home-assistant-first-login.txt" in shown
    )
    assert home.account["language"] == "en"
    (token,) = home.long_lived
    assert token not in shown and home.account["password"] not in shown
    # Whoever follows the output, or the file it names, is offline before a browser asks for anything.
    note = secret(tmp_path / "home-stack", "home-assistant-first-login.txt")
    for text in (shown, note):
        assert 0 < text.index("Take this computer offline before you open a browser") < text.index(":8124")
        assert text.count(":8124") == 1

    assert command("plan") == 0
    assert capsys.readouterr().out == "Nothing to do.\n"
    assert command("check", "--json") == 0
    assert {item["status"] for item in json.loads(capsys.readouterr().out)} == {"ok", privacy()}
    assert command("status") == 0
    assert capsys.readouterr().out.splitlines()[2:3] == ["homeassistant: running healthy"]
    held = lock.acquire(tmp_path / "home-stack.lock", "restart", 0)
    assert command("status") == 0 and command("stop") == 1
    held.release()
    busy = capsys.readouterr()
    assert busy.out.startswith("The command restart has been at work on this home stack since ")
    assert "homeassistant: running healthy" in busy.out and "Nothing was done for stop." in busy.err

    assert command("snapshot") == 0
    name = capsys.readouterr().out.strip()
    assert command("snapshots") == 0
    assert capsys.readouterr().out.strip() == name
    assert command("restore", name) == 0
    assert command("restart") == 0 and command("stop") == 0
    assert command("check") == 1
    assert "[error] home_stack_services" in capsys.readouterr().out
    assert command("start") == 0

    assert command("restore", "missing") == 1
    assert capsys.readouterr().err == "Error: There is no snapshot named missing.\n"
    assert command("--port", "8095", "plan") == 1
    assert "must be between 1024 and 65535" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        command("uninstall")


def test_check_and_stop_find_a_restore_without_compose_or_the_home_assistant_folder(
    tmp_path: Path, docker: Docker, command: Callable[..., int], capsys: pytest.CaptureFixture[str]
) -> None:
    assert command("install") == 0
    capsys.readouterr()
    directory = tmp_path / "home-stack"
    swap_away(directory, HOME_ASSISTANT)
    (directory / "compose.yaml").unlink()
    name = helper.issue(directory, "restore", ENDPOINT, PROJECT)
    permit = snapshot.claim(directory, name)
    docker.containers["snapshot"] = {"State": "running", "Health": "", "StartedAt": "synthetic"}
    before = tree(directory)
    assert command("check", "--json") == 1
    checks = {item["id"]: item for item in json.loads(capsys.readouterr().out)}
    assert "compose.yaml" in checks["home_stack_files"]["message"]
    assert "still runs" in checks["home_stack_work"]["message"]
    assert checks["home_stack_data"]["status"] == "error"
    assert "Do not move" in checks["home_stack_data"]["fix"]
    assert command("stop") == 0
    assert states(docker) == ["exited"] * 2 and docker.containers["snapshot"]["State"] == "running"
    assert permit.exists() and tree(directory) == before and not (directory / HOME_ASSISTANT).exists()


def test_status_shows_a_helper_without_its_command(
    docker: Docker, command: Callable[..., int], capsys: pytest.CaptureFixture[str]
) -> None:
    assert command("install") == 0
    capsys.readouterr()
    docker.containers["snapshot"] = {"State": "running", "Health": "", "StartedAt": "synthetic"}
    assert command("status") == 0
    assert "snapshot: running" in capsys.readouterr().out


def test_the_command_line_renders_the_files_for_review(
    tmp_path: Path, command: Callable[..., int], capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "rendered"
    assert command("render", str(target)) == 0
    assert "compose.yaml" in capsys.readouterr().out.splitlines()
    assert tree(target) == {
        name: text.encode()
        for name, text in {**layout.managed_files(Settings()), **layout.seeded_files()}.items()
    }
