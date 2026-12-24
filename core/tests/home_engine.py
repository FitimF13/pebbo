"""A stand-in for Docker as separate programs, for the tests of commands that overlap.

Not a test and not a container engine. It is run by path, uses only the standard library and works on
two folders of a test: its own, with a database of the "containers", and the stack's.

    home_engine.py FOLDER client <what Pebbo passes to docker>
    home_engine.py FOLDER container STACK <what the snapshot container gets>

As with Docker, the client only passes on what is wanted. The snapshot container is a process of its
own that nobody waits for, so it goes on when the client or the command behind it is ended. It runs
the ``tools/snapshot.py`` that Pebbo wrote into the stack. Mere questions are answered without a
program of their own (``Engine.answer``), because there are many and starting one takes time.

A file ``hold-<point>`` in the folder makes whoever comes to that point wait until it is removed:

- ``hold-up``: the client, before ``compose up`` starts a service,
- ``hold-begin``: the container, before it is listed and begins,
- ``hold-work``: the container, once it began and before it touches the data,
- ``hold-swap``: the container, in the middle of a restore, after the first folder was moved.

The time in the names of snapshots and folders comes from a clock of its own (``Engine.stamp``), which
is one second later each time a command asks, in whichever process. With the computer's clock, two
commands would get the same second on a fast computer and different ones on a slow one, and the second
snapshot of a second is refused. ``hold-clock`` makes this clock stand still, for the tests of that case.
"""

import contextlib
import datetime
import json
import os
import runpy
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

LONGEST_WAIT = 60.0
SERVICES = ("sandbox", "gateway", "homeassistant", "music-assistant")
DATA = SERVICES[2:]


class Engine:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        # Which command of the test this belongs to.
        self.who = os.environ.get("HOME_ENGINE_WHO", "")

    @contextlib.contextmanager
    def database(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.folder / "engine.db", timeout=30, isolation_level=None)
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS containers "
                "(project TEXT, name TEXT, state TEXT, folder TEXT, PRIMARY KEY (project, name))"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, who TEXT, pid INTEGER, what TEXT)"
            )
            connection.execute("CREATE TABLE IF NOT EXISTS clock (seconds INTEGER)")
            yield connection
            connection.execute("COMMIT")
        finally:
            connection.close()

    def log(self, what: str) -> None:
        with self.database() as database:
            self._log(database, what)

    def _log(self, database: sqlite3.Connection, what: str) -> None:
        database.execute("INSERT INTO log (who, pid, what) VALUES (?, ?, ?)", (self.who, os.getpid(), what))

    def wait(self, point: str) -> None:
        gate, until = self.folder / f"hold-{point}", time.monotonic() + LONGEST_WAIT
        if gate.exists():
            self.log(f"waits at {point}")
        while gate.exists() and time.monotonic() < until:
            time.sleep(0.02)

    def stamp(self) -> str:
        """The time as Pebbo writes it into names. Never the same twice, unless ``hold-clock`` is there."""
        with self.database() as database:
            before = database.execute("SELECT seconds FROM clock").fetchone()
            seconds = 0 if before is None else int(before[0])
            if before is None or not (self.folder / "hold-clock").exists():
                seconds += 1
                database.execute("DELETE FROM clock")
                database.execute("INSERT INTO clock VALUES (?)", (seconds,))
        moment = datetime.datetime(2027, 1, 1) + datetime.timedelta(seconds=seconds)
        return moment.strftime("%Y%m%dT%H%M%SZ")

    def set(self, project: str, folder: str, names: tuple[str, ...], state: str) -> None:
        """Change containers and note when a service and the snapshot container run at the same time."""
        with self.database() as database:
            for name in names:
                database.execute(
                    "INSERT OR REPLACE INTO containers VALUES (?, ?, ?, ?)", (project, name, state, folder)
                )
                self._log(database, f"{name} {state}")
            running = {
                name
                for (name,) in database.execute(
                    "SELECT name FROM containers WHERE project = ? AND state = 'running'", (project,)
                )
            }
            if "snapshot" in running and running & set(DATA):
                self._log(database, "OVERLAP")

    # --- the client ---

    def answer(self, line: list[str]) -> str | None:
        """What Docker says to a question. ``None`` if the command line is not a mere question."""
        assert line[0] == "--host"
        line = line[2:]
        if line[0] == "ps":
            project = line[-1].rpartition("=")[2]
            with self.database() as database:
                self._note(database, line)
                rows = database.execute("SELECT name FROM containers WHERE project = ?", (project,))
                return "\n".join(f"{project}/{name}" for (name,) in rows)
        if line[:2] == ["container", "inspect"]:
            answer = json.dumps([entry for word in line[2:] if (entry := self.described(word))])
        elif line[:2] == ["compose", "version"]:
            answer = "2.39.1"
        elif line[0] == "version":
            answer = "28.3.3"
        elif line == ["info", "--format", "{{.ID}}"]:
            answer = "synthetic-engine"
        elif line[:2] == ["network", "inspect"]:
            answer = json.dumps([{"Internal": True}])
        elif line[0] == "exec":
            answer = json.dumps({"sealed": True, "problems": []})
        elif line[:2] == ["image", "inspect"]:
            answer = ""
        else:
            return None
        with self.database() as database:
            self._note(database, line)
        return answer

    def _note(self, database: sqlite3.Connection, line: list[str]) -> None:
        self._log(database, "client " + " ".join(word for word in line if not word.startswith("--"))[:80])

    def client(self, line: list[str]) -> int:
        """Do what changes something."""
        line = line[2:]
        with self.database() as database:
            self._note(database, line)
        if line[0] == "stop":
            for word in line[3:] if line[1] == "-t" else line[1:]:
                project, _, name = word.partition("/")
                self.set(project, self.folder_of(word), (name,), "exited")
            return 0
        assert line[0] == "compose", line
        return self.compose(line[line.index("--project-name") + 1], line[line.index("never") + 1 :])

    def folder_of(self, identifier: str) -> str:
        with self.database() as database:
            (row,) = database.execute(
                "SELECT folder FROM containers WHERE project || '/' || name = ?", (identifier,)
            )
            return str(row[0])

    def described(self, identifier: str) -> dict[str, Any] | None:
        project, _, name = identifier.partition("/")
        with self.database() as database:
            row = database.execute(
                "SELECT state, folder FROM containers WHERE project = ? AND name = ?", (project, name)
            ).fetchone()
        if row is None:
            return None
        published = {"8123/tcp": [{"HostIp": "127.0.0.1", "HostPort": "18123"}]} if name == "gateway" else {}
        return {
            "Id": identifier,
            "State": {"Status": row[0], "StartedAt": ""},
            "Config": {
                "Env": [],
                "Labels": {
                    "com.docker.compose.project": project,
                    "com.docker.compose.service": name,
                    "com.docker.compose.project.working_dir": row[1],
                    "com.docker.compose.oneoff": str(name == "snapshot"),
                },
            },
            "HostConfig": {
                "NetworkMode": f"container:{project}/sandbox",
                "Privileged": False,
                "PortBindings": published,
                "Dns": ["127.0.0.1"],
            },
            "NetworkSettings": {"Networks": {f"{project}_sealed": {}}, "Ports": published},
        }

    def compose(self, project: str, line: list[str]) -> int:
        stack = os.getcwd()
        if line[0] == "up":
            self.wait("up")
            self.set(project, stack, SERVICES, "running")
            Path(stack, "homeassistant", ".HA_VERSION").write_text("synthetic", encoding="utf-8")
        elif line[0] in ("start", "restart"):
            self.set(project, stack, tuple(line[1:]), "running")
        else:
            assert line[:3] == ["--profile", "tools", "run"]
            return self.run_container(project, stack, line[line.index("snapshot") + 1 :])
        return 0

    def run_container(self, project: str, stack: str, command: list[str]) -> int:
        """Ask for the snapshot container and wait for it, as ``docker compose run`` does."""
        answer = self.folder / f"answer-{os.getpid()}"
        environment = {**os.environ, "HOME_ENGINE_WHO": "container"}
        apart: dict[str, Any] = {"start_new_session": True}
        if sys.platform == "win32":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            apart = {"creationflags": flags}
        container = subprocess.Popen(  # noqa: S603 - this very file
            [
                sys.executable,
                "-I",
                __file__,
                str(self.folder),
                "container",
                stack,
                project,
                str(answer),
                *command,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=environment,
            **apart,
        )
        code = container.wait()
        with contextlib.suppress(FileNotFoundError):
            print(answer.read_text(encoding="utf-8"))
        return code

    # --- the snapshot container ---

    def container(self, stack: str, project: str, answer: str, command: list[str]) -> int:
        self.wait("begin")
        self.set(project, stack, ("snapshot",), "running")
        tool = runpy.run_path(str(Path(stack, "tools", "snapshot.py")))
        places, replace, moved = tool["main"].__globals__, os.replace, []
        work = {name: places[name] for name in ("create", "restore")}

        def held(name: str) -> Any:
            def begin(*arguments: Any) -> Any:
                self.log(f"works {name}")
                self.wait("work")
                return work[name](*arguments)

            return begin

        def swap(source: Any, target: Any) -> None:
            replace(source, target)
            moved.append(target)
            if command[0] == "restore" and len(moved) == 1:
                self.wait("swap")

        places.update({name: held(name) for name in work})
        os.replace = swap  # type: ignore[assignment]
        with open(answer, "w", encoding="utf-8") as printed, contextlib.redirect_stdout(printed):
            code = int(tool["main"](command, Path(stack)))
        self.log(f"ended {code}")
        with self.database() as database:  # Started with --rm.
            database.execute("DELETE FROM containers WHERE project = ? AND name = 'snapshot'", (project,))
        return code


if __name__ == "__main__":
    own, role, *rest = sys.argv[1:]
    this = Engine(Path(own))
    sys.exit(this.client(rest) if role == "client" else this.container(rest[0], rest[1], rest[2], rest[3:]))
