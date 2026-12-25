"""Pebbo's real body firmware on this computer, for tests.

``PEBBO_BODY_SIMULATOR`` names the program that ``hardware/firmware/simulator/build_simulator.py``
built. It runs the firmware's own code with fakes for the chip, connects over loopback only and
hears silence or a synthetic tone. See docs/development.md.
"""

from __future__ import annotations

import glob
import json
import os
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import av

PROGRAM = os.environ.get("PEBBO_BODY_SIMULATOR", "")
RESTARTED = 42


def _opus_library() -> str:
    """The libopus that PyAV brings along."""
    folder = Path(av.__file__).parent.parent
    for pattern in ("av.libs/libopus-*", "av/.dylibs/libopus*"):
        if found := glob.glob(str(folder / pattern)):
            return found[0]
    raise RuntimeError("PyAV without libopus")


class Body:
    """One body. Restarting it keeps its flash, as on the device."""

    def __init__(
        self,
        core_url: str,
        flash: Path,
        *,
        number: int = 1,
        speed: float = 10,
        wifi_known: bool = True,
        wifi_off: bool = False,
        touch_panel: bool = True,
    ) -> None:
        self.core_url = core_url
        self.flash = flash
        self.device_id = f"02:00:00:00:00:{number:02x}"
        self.options = [f"--number={number}", f"--speed={speed}"]
        self.options += [] if wifi_known else ["--no-wifi"]
        self.options += ["--wifi-off"] if wifi_off else []
        self.options += [] if touch_panel else ["--no-touch"]
        self.events: list[dict[str, Any]] = []
        self.starts = 0
        self._changed = threading.Condition()
        self._process: subprocess.Popen[str] | None = None
        self._closing = False

    # -- power

    def start(self, *, restarted: bool = False) -> None:
        options = [f"--core={self.core_url}", f"--flash={self.flash}", f"--opus={_opus_library()}"]
        options += [*self.options, *(["--restarted"] if restarted else [])]
        self._process = subprocess.Popen(  # noqa: S603
            [PROGRAM, *options], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8"
        )
        self.starts += 1
        self._reader = threading.Thread(target=self._read, args=(self._process, self.core_url), daemon=True)
        self._reader.start()

    def _read(self, process: subprocess.Popen[str], core_url: str) -> None:
        assert process.stdout is not None
        for line in process.stdout:
            event = json.loads(line)
            if event["event"] == "connect":
                event["core"] = f"http://{event['host']}:{event['port']}/xiaozhi/ota/" == core_url
            with self._changed:
                self.events.append(event)
                self._changed.notify_all()
        code = process.wait()
        with self._changed:
            self.events.append({"event": "exit", "code": code})
            self._changed.notify_all()
        if code == RESTARTED and not self._closing:
            self.start(restarted=True)

    def unplug(self) -> None:
        self._closing = True
        if self._process is not None:
            self._process.kill()
            self._process.wait(10)
            self._reader.join(10)

    def plug_in(self) -> None:
        self._closing = False
        self.start()

    # -- what a person can do and see

    def tell(self, command: str) -> None:
        assert self._process is not None and self._process.stdin is not None
        self._process.stdin.write(command + "\n")
        self._process.stdin.flush()

    def press(self, command: str = "click") -> None:
        """Press the button, and return when the firmware is done with the press itself."""
        after = len(self.events)
        self.tell(command)
        self.event("pressed", after, 30)

    def event(self, name: str, after: int, seconds: float = 10) -> dict[str, Any]:
        """The first event of this name after the given number of events."""
        found: dict[str, Any] = {}

        def arrived() -> bool:
            for event in self.events[after:]:
                if event["event"] == name:
                    found.update(event)
                    return True
            return False

        with self._changed:
            if not self._changed.wait_for(arrived, seconds):
                raise AssertionError(f"No {name} in {seconds} s.\n{self.story()}")
        return found

    def look(self) -> dict[str, Any]:
        after = len(self.events)
        self.tell("look")
        return self.event("look", after)

    def until(
        self, wanted: Callable[[dict[str, Any]], bool], what: str, seconds: float = 20
    ) -> dict[str, Any]:
        """Look at the body until it is as wanted."""
        end = time.monotonic() + seconds
        seen: dict[str, Any] = {}
        while time.monotonic() < end:
            try:
                seen = self.look()
            except (AssertionError, OSError):
                time.sleep(0.2)  # It restarts right now.
                continue
            if wanted(seen):
                return seen
            time.sleep(0.05)
        raise AssertionError(f"The body never showed: {what}. Last: {seen}\n{self.story()}")

    def until_state(self, state: str, seconds: float = 20) -> dict[str, Any]:
        return self.until(lambda seen: seen["state"] == state, state, seconds)

    def probe(self, kind: str, target: str) -> bool:
        """Let the firmware's own network try to reach something."""
        after = len(self.events)
        self.tell(f"probe {kind} {target}")
        return bool(self.event("probe", after)["ok"])

    # -- what happened

    def connections(self) -> list[tuple[str, int]]:
        """Every address the firmware opened a connection to, or tried to."""
        return [(event["host"], event["port"]) for event in self.events if event["event"] == "connect"]

    def strangers(self) -> list[tuple[str, int]]:
        """Those that were not the core the firmware was built for at that time."""
        return [
            (event["host"], event["port"])
            for event in self.events
            if event["event"] == "connect" and not event["core"]
        ]

    def log(self, text: str) -> list[str]:
        """The lines of the firmware's log that contain this text."""
        lines = [event["text"] for event in self.events if event["event"] == "log"]
        return [line for line in lines if text in line]

    def logged(self, text: str) -> int:
        return len(self.log(text))

    def setting(self, space: str, key: str) -> str | None:
        for line in self.flash.read_text(encoding="utf-8").splitlines():
            found = line.split("\t")
            if found[:2] == [space, key]:
                return found[3]
        return None

    def story(self) -> str:
        """The last events, for a failed test."""
        told = [event for event in self.events if event["event"] != "look"]
        return "\n".join(json.dumps(event)[:300] for event in told[-40:])


def light(seen: dict[str, Any]) -> set[int]:
    """The colours of the light chain."""
    return set(seen["light"])


def hue(seen: dict[str, Any]) -> tuple[int, int, int]:
    """The brightest red, green and blue of the light chain."""
    pixels = seen["light"]
    return max(p >> 16 for p in pixels), max(p >> 8 & 255 for p in pixels), max(p & 255 for p in pixels)
