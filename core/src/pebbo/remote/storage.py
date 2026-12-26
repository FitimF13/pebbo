"""The relay the owner chose, this instance's place there, and what admits each phone.

There is at most one relay. Its ``route`` and ``key`` are made up here for one address and never used
at another, so neither works at two relays. Operators who compare what passes through can still tell
that they serve the same instance, by its anchor certificate (docs/relay.md). The key is encrypted
like every credential (``pebbo.vault``).

What admits a phone is not stored. It follows from the key and from the hash of the phone's token, so
it ends with the pairing and with the place at the relay, and nobody has to remember to remove it.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import re
import secrets
import sqlite3
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from pebbo.store import Store

SCHEMA = """
CREATE TABLE IF NOT EXISTS relay (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    address TEXT NOT NULL,
    route TEXT NOT NULL,
    key TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0
);
"""

# What a relay takes from one instance (docs/relay.md).
MAX_PHONES = 32

NOT_WSS = "Die Adresse muss mit wss:// beginnen."
NOT_A_RELAY = (
    "Die Adresse besteht nur aus wss:// und dem Namen des Servers, zum Beispiel wss://relay.example.org."
)
NO_ADDRESS = "Gib zuerst die Adresse des Relays ein."

# A full host name. Its last part starts with a letter, so no spelling of an IP address fits.
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")


@dataclass(frozen=True)
class RelaySetting:
    address: str
    route: str
    enabled: bool
    # Empty if it cannot be read, for example because the instance's key is missing.
    key: str = field(repr=False)

    @property
    def host(self) -> str:
        return urlsplit(self.address).hostname or ""

    @property
    def admission(self) -> str:
        """What the operator enters to admit this instance. Nobody can sign in with it."""
        return f"{self.route}:{hashlib.sha256(self.key.encode('ascii')).hexdigest()}" if self.key else ""


@dataclass(frozen=True)
class PhoneAccess:
    """With what one phone finds this instance over the relay."""

    address: str
    route: str
    access: str = field(repr=False)


class RelayChanged(Exception):
    """Another relay is stored than the one the change was meant for."""


def relay_address(address: str) -> str:
    """The address of a relay as it is stored: scheme, host and a port if it is not the usual one.

    Raises:
        ValueError: It is not one. The message is for the owner and does not repeat it.
    """
    address = address.strip()
    if any(character in address for character in "@?#\\"):  # Also when a password breaks the address.
        raise ValueError(NOT_A_RELAY)
    try:
        parts = urlsplit(address)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        raise ValueError(NOT_A_RELAY) from None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    # Without TLS only on this computer, for tests.
    here = ip is not None and ip.is_loopback
    if parts.scheme != "wss" and not (parts.scheme == "ws" and here):
        raise ValueError(NOT_WSS)
    if ip is None and (not _HOST.fullmatch(host) or len(host) > 253):
        raise ValueError(NOT_A_RELAY)
    if parts.path not in ("", "/") or port == 0:
        raise ValueError(NOT_A_RELAY)
    named = f"[{ip}]" if ip is not None and ip.version == 6 else host
    usual = port is None or (parts.scheme == "wss" and port == 443)
    return f"{parts.scheme}://{named}{'' if usual else f':{port}'}"


class RelayBook:
    """Thread-safe access to the setting."""

    def __init__(self, store: Store) -> None:
        self._db, self._lock = store.extension(SCHEMA)
        self._vault = store.vault

    def setting(self) -> RelaySetting | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM relay").fetchone()
        return self._read(row)

    def _read(self, row: sqlite3.Row | None) -> RelaySetting | None:
        if row is None:
            return None
        return RelaySetting(
            row["address"], row["route"], bool(row["enabled"]), self._vault.read(row["key"])[0]
        )

    def save(self, address: str, enabled: bool, *, shown: str) -> None:
        """Store the relay. Another address gets a new route and a new key. An empty one removes it.

        ``shown`` is the address the owner saw when deciding this, empty for none.

        Raises:
            ValueError: The address is not one, or is missing. For the owner to read.
            RelayChanged: By now another one is stored. Nothing is changed.
            VaultError: The key cannot be stored safely.
        """
        address = relay_address(address) if address.strip() else ""
        if enabled and not address:
            raise ValueError(NO_ADDRESS)
        with self._vault.writing() as seal:  # Nobody else writes between the look and the change.
            present = self._read(self._db.execute("SELECT * FROM relay").fetchone())
            if (present.address if present else "") != shown:
                raise RelayChanged
            if not address:
                self._db.execute("DELETE FROM relay")
            elif present is not None and present.address == address and (present.key or not enabled):
                # Switching off needs no key, so it also works while the stored one cannot be read.
                self._db.execute("UPDATE relay SET enabled = ?", (int(enabled),))
            else:
                self._db.execute(
                    "INSERT OR REPLACE INTO relay (id, address, route, key, enabled) VALUES (1, ?, ?, ?, ?)",
                    (address, secrets.token_urlsafe(16), seal(secrets.token_urlsafe(32)), int(enabled)),
                )

    def phones(self, setting: RelaySetting) -> list[str]:
        """Which phones the relay may let through: the SHA-256 of what admits each.

        Only phones that completed their pairing. If there are more than a relay takes, those that
        came last.
        """
        with self._lock:
            rows = self._db.execute(
                "SELECT token_hash FROM phones WHERE last_seen_at IS NOT NULL "
                "ORDER BY last_seen_at DESC, id DESC LIMIT ?",
                (MAX_PHONES,),
            ).fetchall()
        accesses = [_access(setting.key, row["token_hash"]) for row in rows]
        return sorted(hashlib.sha256(access.encode("ascii")).hexdigest() for access in accesses)

    def access(self, token_hash: str) -> PhoneAccess | None:
        """What the phone with this token needs, or ``None`` while the relay is off."""
        setting = self.setting()
        if setting is None or not setting.enabled or not setting.key:
            return None
        return PhoneAccess(setting.address, setting.route, _access(setting.key, token_hash))


def _access(key: str, token_hash: str) -> str:
    """32 bytes that only this instance can work out, as base64url."""
    content = b"Pebbo relay v1, access\x00" + token_hash.encode("ascii")
    digest = hmac.new(key.encode("ascii"), content, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
