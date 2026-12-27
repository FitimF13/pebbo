"""Which computer Pebbo thinks on: the model router.

The owner lists compute devices in the control centre: this computer and, for example, the
gaming PC as a worker or a small always-on box. Each runs Ollama on the home network. Pebbo
checks them regularly and uses the first one in the owner's order that answers and has its
model. When the gaming PC is switched off, Pebbo keeps working on the next device, with a
smaller model and simpler answers. A new conversation always starts on the best device that
is available at that moment.

An earlier version stored addresses Pebbo no longer accepts, with a password or a host name for
example. Every stored address is checked again when it is read: one that Pebbo would not store
today is not part of the device, so nothing can use, contact or show it. The entry stays as it
is until the owner enters an address again or removes it (decision 147).
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlsplit

from loguru import logger

from pebbo import row_ids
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
    before_local INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
"""
CHECK_SECONDS = 20.0
_TIMEOUT = 1.5
# Room for more than 10,000 models. Ollama writes about 200 bytes for each.
_LONGEST_LIST = 4 * 1024 * 1024


@dataclass(frozen=True)
class ComputeDevice:
    """A computer that runs the language model. ``id`` 0 is this computer from the settings."""

    id: int
    name: str
    base_url: str
    model: str
    position: int
    # The stored address is one Pebbo no longer accepts. ``base_url`` is then empty, and the
    # device is not checked or used until the owner entered an address again.
    needs_address: bool = False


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


def usable_address(stored: object) -> str | None:
    """A stored address, if Pebbo would store exactly this today. Otherwise nothing, without a reason."""
    try:
        return stored if isinstance(stored, str) and device_address(stored) == stored else None
    except ValueError:
        return None


def listed_models(base_url: str, timeout: float = _TIMEOUT) -> set[str]:
    """The models of the Ollama at ``base_url`` (OpenAI-style, ending in /v1).

    Raises ``OSError`` or ``ValueError`` when nothing at home answers there like Ollama.
    """
    url = f"{base_url.rstrip('/')}/models"
    listed = json.loads(fetch(url, timeout=timeout, limit=_LONGEST_LIST) or b"{}")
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


def add_missing_columns(db: sqlite3.Connection) -> None:
    """Preserve the displayed order from before this computer could move.

    The old control centre stored -1 on every move but always showed this computer first.
    Make the side of the local entry explicit, independent of those legacy numbers.
    """
    with db:
        db.execute("BEGIN IMMEDIATE")
        if any(row[1] == "before_local" for row in db.execute("PRAGMA table_info(compute_devices)")):
            return
        db.execute("ALTER TABLE compute_devices ADD COLUMN before_local INTEGER NOT NULL DEFAULT 0")
        order = db.execute("SELECT id FROM compute_devices ORDER BY position, id").fetchall()
        db.executemany(
            "UPDATE compute_devices SET position = ? WHERE id = ?",
            ((index, row[0]) for index, row in enumerate(order, 1)),
        )


def computer_names(store: Store) -> list[str]:
    """The names of the added computers, as stored."""
    db, lock = store.extension(SCHEMA)
    with lock:
        return [row["name"] for row in db.execute("SELECT name FROM compute_devices").fetchall()]


class ModelRouter:
    """Keeps track of reachable compute devices and picks the one to use."""

    def __init__(self, store: Store, default: ComputeDevice, check: Any = model_available) -> None:
        self.store = store
        self.default = default
        self._check = check
        # What the last check found, for exactly the address and model that were checked.
        self._reachable: dict[tuple[int, str, str], bool] = {}
        self._waiting = 0
        self._checked_at = 0.0
        self._task: asyncio.Task[None] | None = None
        self.stopping = False  # Pebbo ends (pebbo.app). No device is asked any more.
        with store._lock, store._db:
            store._db.executescript(SCHEMA)
            add_missing_columns(store._db)

    # Devices --------------------------------------------------------------

    def devices(self) -> list[ComputeDevice]:
        with self.store._lock:
            return self._devices()

    def _devices(self) -> list[ComputeDevice]:
        """Under the store lock. The local computer has no row of its own.

        Give callers consecutive list indices, even after removals or ties in older databases.
        """
        rows = self.store._db.execute("SELECT * FROM compute_devices ORDER BY position, id").fetchall()
        devices = [self._device(row) for row in rows]
        devices.insert(sum(row["before_local"] for row in rows), self.default)
        return [replace(device, position=index) for index, device in enumerate(devices)]

    def add(self, name: str, base_url: str, model: str) -> ComputeDevice:
        base_url = device_address(base_url)
        with self.store._lock, self.store._db:
            self.store._db.execute(
                "INSERT INTO compute_devices (id, name, base_url, model, position, created_at) "
                "SELECT ?, ?, ?, ?, COALESCE(MAX(position), 0) + 1, ? FROM compute_devices",
                (
                    row_ids.next_number(self.store._db, "compute_devices"),
                    name.strip()[:40],
                    base_url,
                    model.strip(),
                    time.time(),
                ),
            )
            added = self._devices()[-1]
        self._checked_at = 0.0
        return added

    def remove(self, device_id: int) -> bool:
        with self.store._lock, self.store._db:
            removed = (
                self.store._db.execute("DELETE FROM compute_devices WHERE id = ?", (device_id,)).rowcount > 0
            )
        self._forget(device_id)
        return removed

    def set_address(self, device_id: int, base_url: str) -> ComputeDevice | None:
        """Store the address the owner entered for a device. None if there is no such device.

        Raises:
            ValueError: As for a new device, see :func:`device_address`.
        """
        base_url = device_address(base_url)
        with self.store._lock, self.store._db:
            self.store._db.execute(
                "UPDATE compute_devices SET base_url = ? WHERE id = ?", (base_url, device_id)
            )
            updated = next((d for d in self._devices() if d.id == device_id and d.id != 0), None)
        self._forget(device_id)
        return updated

    def move(self, device_id: int, position: int) -> bool:
        """Move to a zero-based list position in a single transaction, including this computer."""
        with self.store._lock, self.store._db:
            self.store._db.execute("BEGIN IMMEDIATE")
            order = [device.id for device in self._devices()]
            if device_id not in order:
                return False
            order.remove(device_id)
            order.insert(max(0, min(position, len(order))), device_id)
            local = order.index(0)
            self.store._db.executemany(
                "UPDATE compute_devices SET position = ?, before_local = ? WHERE id = ?",
                ((index, index < local, number) for index, number in enumerate(order) if number != 0),
            )
            return True

    def _forget(self, device_id: int) -> None:
        self._reachable = {key: found for key, found in self._reachable.items() if key[0] != device_id}

    @staticmethod
    def _device(row: sqlite3.Row) -> ComputeDevice:
        address = usable_address(row["base_url"])
        return ComputeDevice(
            row["id"], row["name"], address or "", row["model"], row["position"], address is None
        )

    @staticmethod
    def _key(device: ComputeDevice) -> tuple[int, str, str]:
        return device.id, device.base_url, device.model

    # Choosing -------------------------------------------------------------

    def refresh(self) -> None:
        """Check every device once. Blocking: call it in a thread."""
        devices = self.devices()
        reachable = {}
        for device in devices:
            if self.stopping:
                return
            # A device that waits for its address is not asked: there is nothing to ask.
            reachable[self._key(device)] = not device.needs_address and bool(
                self._check(device.base_url, device.model)
            )
        changed = reachable != self._reachable
        self._reachable, self._checked_at = reachable, time.monotonic()
        if changed:
            up = [device.name for device in devices if reachable[self._key(device)]]
            logger.info("Compute devices available: {}", ", ".join(up) or "none")
        waiting = sum(device.needs_address for device in devices)
        if waiting and waiting != self._waiting:
            logger.warning(
                "{} stored compute device(s) are not used: their address must be entered again in "
                "the control centre, see docs/compute.md.",
                waiting,
            )
        self._waiting = waiting

    def reachable(self, device: ComputeDevice) -> bool | None:
        """True or False after a check of this address and model, None if not checked yet."""
        return self._reachable.get(self._key(device))

    def current(self) -> ComputeDevice:
        """The first reachable device in the owner's order, or this computer if none answers."""
        for device in self.devices():
            if not device.needs_address and self._reachable.get(self._key(device)):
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
