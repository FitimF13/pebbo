"""Which computer Pebbo thinks on: the model router.

The owner lists compute devices in the control centre: this computer and, for example, the
gaming PC as a worker or a small always-on box. Each runs Ollama on the home network. Pebbo
checks them regularly and uses the first one in the owner's order that answers and has its
model. When the gaming PC is switched off, Pebbo keeps working on the next device, with a
smaller model and simpler answers. A new conversation always starts on the best device that
is available at that moment.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from loguru import logger

from pebbo.local_http import fetch
from pebbo.netguard import is_home_address
from pebbo.store import Store

SCHEMA = """
CREATE TABLE IF NOT EXISTS compute_devices (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    base_url TEXT NOT NULL,
    model TEXT NOT NULL,
    position INTEGER NOT NULL,
    created_at REAL NOT NULL
);
"""
CHECK_SECONDS = 20.0
_TIMEOUT = 1.5


@dataclass(frozen=True)
class ComputeDevice:
    """A computer that runs the language model. ``id`` 0 is this computer from the settings."""

    id: int
    name: str
    base_url: str
    model: str
    position: int


def device_address(base_url: str) -> str:
    """The address of a compute device as it is stored. The messages never repeat the address.

    Raises:
        ValueError: It is not a plain http(s) address of this computer, the home network or a
            private VPN. The message is shown to the owner.
    """
    base_url = base_url.strip()
    if "@" in base_url or "?" in base_url or "#" in base_url:  # Also when a password breaks the address.
        raise ValueError("Die Adresse darf weder Benutzername, Passwort noch Zusätze mit ? oder # enthalten.")
    try:
        parts = urlsplit(base_url)
        host, _port = parts.hostname or "", parts.port
    except ValueError:
        raise ValueError("Die Adresse muss mit http:// beginnen.") from None
    if parts.scheme not in ("http", "https") or not host or not base_url.isprintable() or " " in base_url:
        raise ValueError("Die Adresse muss mit http:// beginnen.")
    if host != "localhost" and not is_home_address(host):
        raise ValueError("Rechner müssen im Heimnetz oder im privaten VPN sein.")
    return base_url.rstrip("/")


def listed_models(base_url: str, timeout: float = _TIMEOUT) -> set[str]:
    """The models of the Ollama at ``base_url`` (OpenAI-style, ending in /v1).

    Raises ``OSError`` or ``ValueError`` when nothing at home answers there like Ollama.
    """
    listed = json.loads(fetch(f"{base_url.rstrip('/')}/models", timeout=timeout) or b"{}")
    # Ollama without any model answers with null instead of an empty list.
    entries = (listed.get("data") or []) if isinstance(listed, dict) else None
    if not isinstance(entries, list):
        raise ValueError("The answer is not a list of models.")
    return {str(entry.get("id", "")) for entry in entries if isinstance(entry, dict)}


def has_model(installed: set[str], model: str) -> bool:
    return model in installed or f"{model}:latest" in installed


def model_available(base_url: str, model: str, timeout: float = _TIMEOUT) -> bool:
    """Whether the Ollama at ``base_url`` answers and has ``model``."""
    try:
        return has_model(listed_models(base_url, timeout), model)
    except (OSError, ValueError):
        return False


class ModelRouter:
    """Keeps track of reachable compute devices and picks the one to use."""

    def __init__(self, store: Store, default: ComputeDevice, check: Any = model_available) -> None:
        self.store = store
        self.default = default
        self._check = check
        self._reachable: dict[int, bool] = {}
        self._checked_at = 0.0
        self._task: asyncio.Task[None] | None = None
        with store._lock, store._db:
            store._db.executescript(SCHEMA)

    # Devices --------------------------------------------------------------

    def devices(self) -> list[ComputeDevice]:
        with self.store._lock:
            rows = self.store._db.execute("SELECT * FROM compute_devices ORDER BY position, id").fetchall()
        return [self.default, *(self._device(row) for row in rows)]

    def add(self, name: str, base_url: str, model: str) -> ComputeDevice:
        base_url = device_address(base_url)
        with self.store._lock, self.store._db:
            position = int(
                self.store._db.execute(
                    "SELECT COALESCE(MAX(position), 0) + 1 FROM compute_devices"
                ).fetchone()[0]
            )
            cursor = self.store._db.execute(
                "INSERT INTO compute_devices (name, base_url, model, position, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (name.strip()[:40], base_url, model.strip(), position, time.time()),
            )
            row = self.store._db.execute(
                "SELECT * FROM compute_devices WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
        self._checked_at = 0.0
        return self._device(row)

    def remove(self, device_id: int) -> bool:
        with self.store._lock, self.store._db:
            removed = (
                self.store._db.execute("DELETE FROM compute_devices WHERE id = ?", (device_id,)).rowcount > 0
            )
        self._reachable.pop(device_id, None)
        return removed

    def move(self, device_id: int, position: int) -> None:
        with self.store._lock, self.store._db:
            self.store._db.execute(
                "UPDATE compute_devices SET position = ? WHERE id = ?", (position, device_id)
            )

    @staticmethod
    def _device(row: sqlite3.Row) -> ComputeDevice:
        return ComputeDevice(row["id"], row["name"], row["base_url"], row["model"], row["position"])

    # Choosing -------------------------------------------------------------

    def refresh(self) -> None:
        """Check every device once. Blocking: call it in a thread."""
        reachable = {device.id: bool(self._check(device.base_url, device.model)) for device in self.devices()}
        changed = reachable != self._reachable
        self._reachable, self._checked_at = reachable, time.monotonic()
        if changed:
            up = [d.name for d in self.devices() if reachable.get(d.id)]
            logger.info("Compute devices available: {}", ", ".join(up) or "none")

    def reachable(self, device: ComputeDevice) -> bool | None:
        """True or False after a check, None if not checked yet."""
        return self._reachable.get(device.id)

    def current(self) -> ComputeDevice:
        """The first reachable device in the owner's order, or this computer if none answers."""
        for device in self.devices():
            if self._reachable.get(device.id):
                return device
        return self.default

    async def start(self) -> None:
        async def loop() -> None:
            while True:
                try:
                    await asyncio.to_thread(self.refresh)
                except Exception:  # Checking must never stop Pebbo.
                    logger.exception("Could not check the compute devices")
                await asyncio.sleep(CHECK_SECONDS)

        self._task = asyncio.create_task(loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None
