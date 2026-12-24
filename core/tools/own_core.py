"""A core of its own for one test run: started by the tool, fresh, and proven to be that one.

A core that answers on this computer can be somebody's real Pebbo, whatever its port and
whoever it knows. So a tool that creates people or confirms voices never takes an address. It
starts ``pebbo serve`` itself, with

- a data directory in a folder it has just created (it refuses a folder that exists),
- a free port on this computer that is not Pebbo's standard port,
- an instance name with a random code made for this run.

Before the tool changes anything, :func:`prove` asks the core on that port for its name. Only
the process started here was given the code, so the right name shows that the answer comes
from it, and a core without people and without voice requests is fresh. A core that was
already running never passes, not even one whose only person has the test owner's name.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from local_client import Unreachable, request_json

STANDARD_PORT = 8100
NAME_PREFIX = "pebbo-test-run-"
# Loading the speech models and warming up takes a while on a cold computer.
START_TIMEOUT_SECONDS = 600.0


class NotOurCore(RuntimeError):
    """What answers is not the fresh core this tool started. Nothing may be changed there."""


@dataclass
class OwnCore:
    url: str
    name: str
    data_dir: Path
    log: Path
    process: Any  # subprocess.Popen


def fresh_folder(path: Path) -> Path:
    """Create a folder for one run. A folder that exists is never reused, so nothing in it changes."""
    try:
        path.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        raise FileExistsError(f"{path} already exists. Give a folder that does not exist yet.") from None
    return path


def free_port() -> int:
    """A free port on this computer, never the port of a normal Pebbo."""
    for _ in range(20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port = int(probe.getsockname()[1])
        if port != STANDARD_PORT:
            return port
    raise RuntimeError("Found no free port.")


def serve_command() -> list[str]:
    return [sys.executable, "-m", "pebbo", "serve"]


def start(run_dir: Path, speaker_model: Path | None = None, command: Sequence[str] | None = None) -> OwnCore:
    """Start a core for this run in ``run_dir``, which the caller has just created.

    The speaker model is public and is only copied. Everything else in the data directory is new.
    """
    data_dir = fresh_folder(run_dir / "data")
    if speaker_model is not None:
        if not speaker_model.is_file():
            raise FileNotFoundError(f"There is no speaker model at {speaker_model}.")
        shutil.copyfile(speaker_model, fresh_folder(data_dir / "models") / speaker_model.name)
    name = NAME_PREFIX + secrets.token_hex(16)
    port = free_port()
    environment = dict(os.environ) | {
        "PEBBO_DATA_DIR": str(data_dir),
        "PEBBO_HOST": "127.0.0.1",
        "PEBBO_PORT": str(port),
        "PEBBO_INSTANCE_NAME": name,
    }
    environment.pop("PEBBO_PUBLIC_URL", None)
    log = run_dir / "core.log"
    with log.open("xb") as output:
        process = subprocess.Popen(  # noqa: S603  The command is this interpreter and Pebbo.
            list(command or serve_command()),
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    return OwnCore(f"http://127.0.0.1:{port}", name, data_dir, log, process)


async def named(core: OwnCore) -> None:
    """Check that the process started here still runs and is what answers at its address."""
    if core.process.poll() is not None:
        raise NotOurCore(f"The core started for this run has stopped. See {core.log}.")
    about = await request_json(core.url, "/api/control/instances")
    if not isinstance(about, dict) or about.get("name") != core.name:
        raise NotOurCore("What answers at the address is not the core started for this run.")


async def prove(core: OwnCore) -> None:
    """Show that the core is the one started here and that nobody has used it. Changes nothing."""
    await named(core)
    people = await request_json(core.url, "/api/control/people")
    claims = await request_json(core.url, "/api/control/voice-claims")
    if people != [] or claims != []:
        raise NotOurCore("The core already knows people or voices. It is not a fresh one.")


async def ready(core: OwnCore, timeout: float = START_TIMEOUT_SECONDS) -> None:
    """Wait until the core answers, then prove that it is ours and fresh."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            await prove(core)
            return
        except Unreachable:
            if core.process.poll() is not None:
                raise NotOurCore(f"The core started for this run has stopped. See {core.log}.") from None
            if time.monotonic() >= deadline:
                raise NotOurCore(f"The core did not answer within {timeout:.0f} s. See {core.log}.") from None
            await asyncio.sleep(0.5)


def stop(core: OwnCore) -> None:
    """End the core this tool started. Its folder stays, with the log."""
    if core.process.poll() is None:
        core.process.terminate()
        try:
            core.process.wait(15)
        except subprocess.TimeoutExpired:
            core.process.kill()
            core.process.wait(15)
