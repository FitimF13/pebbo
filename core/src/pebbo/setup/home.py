"""Connecting Home Assistant during setup: one that exists, or one that Pebbo manages.

Managed services are not part of this version. A later module implements :class:`HomeStack` and
returns it from :func:`managed_home_stack`; ``pebbo setup --managed-home`` and ``pebbo doctor``
then use it without further changes. Both ways end in :func:`connect`, so an instance knows its
Home Assistant only as an MCP server in its database.
"""

from __future__ import annotations

import asyncio
import ipaddress
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from pebbo import netguard, vault
from pebbo.settings import local_url
from pebbo.setup.report import Item
from pebbo.store import AddressChanged, McpServer, Store, mcp_server

NAME = "Home Assistant"
# The same path as ``pebbo.tools.mcp.ASSIST_PATH``.
MCP_PATH = "/api/mcp/assist"


class SetupError(Exception):
    """Setup cannot continue. The message is safe to show and to share."""


@dataclass(frozen=True)
class HomeConnection:
    """How the core reaches a Home Assistant."""

    url: str
    token: str = field(repr=False)


class HomeStack(Protocol):
    """A Home Assistant with Music Assistant that Pebbo installs and runs.

    ``url`` is the MCP address the stack will answer on, known before it is installed. It must be
    on this computer or the home network.
    """

    url: str

    def plan(self, data_dir: Path) -> list[str]:
        """What :meth:`install` would do, one sentence per step, including every download and
        its host. Changes nothing and contacts nothing. Empty when nothing is left to do."""

    def install(self, data_dir: Path) -> HomeConnection:
        """Install, or complete an earlier installation. Running it again keeps data and
        customisations and returns the same connection. Raises :class:`SetupError`."""

    def check(self, data_dir: Path) -> list[Item]:
        """Checks for ``pebbo doctor``. Read-only. Empty when the stack is not installed."""


def managed_home_stack() -> HomeStack | None:
    """The stack ``pebbo setup --managed-home`` installs, or ``None`` while there is none."""
    return None


def assist_url(url: str) -> str:
    """The MCP address for the devices exposed to Assist, from an address the owner knows.

    Whoever runs setup names the address as the home's Home Assistant, so the address that
    reaches every entity is refused here by the same rule as in the control centre.
    """
    from pebbo.tools.mcp import CLEAR_FORM, clear_address, every_entity, hidden_part

    # The path is the owner's own and may hold an @, as in /@scope/mcp. Nothing before it may.
    path = "" if hidden_part(url) else "".join(url.partition("://")[2].partition("/")[1:])
    try:
        url = local_url(url.removesuffix(path)) + path.rstrip("/")
    except ValueError as error:
        raise SetupError(f"The Home Assistant address {error}.") from None
    if not clear_address(url):
        raise SetupError(
            f"The Home Assistant address can be read as more than one server. Write it as {CLEAR_FORM}."
        )
    path = urlsplit(url).path
    if not path:
        return url + MCP_PATH
    if every_entity(url):
        raise SetupError(f"/api/mcp reaches every entity. Use {MCP_PATH}, the devices exposed to Assist.")
    return url


def read_token(path: Path) -> str:
    """An access token from a file, so it never appears on a command line."""
    try:
        text = path.read_text(encoding="utf-8-sig").strip()
    except UnicodeDecodeError:
        raise SetupError("The token file is not plain UTF-8 text.") from None
    except OSError as error:
        raise SetupError(f"The token file cannot be read ({type(error).__name__}).") from None
    if not text or len(text) > 2000 or not text.isascii() or not text.isprintable() or " " in text:
        raise SetupError("The token file must contain exactly one access token.")
    return text


def read_only(database: Path) -> sqlite3.Connection:
    """Open the instance database without being able to change it."""
    connection = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def has_table(connection: sqlite3.Connection, name: str) -> bool:
    query = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?"
    return connection.execute(query, (name,)).fetchone() is not None


def saved_servers(database: Path) -> list[McpServer]:
    """The MCP servers the owner added so far. Creates neither the database nor a key.

    A server whose token cannot be read with the instance's key is ``locked`` and has no token.
    """
    if not database.exists():
        return []
    with closing(read_only(database)) as connection:
        if not has_table(connection, "mcp_servers"):
            return []
        rows = connection.execute("SELECT * FROM mcp_servers ORDER BY id").fetchall()
    try:
        keyring = vault.load_keyring(vault.default_key_dir(database))
    except vault.VaultError:
        keyring = None
    return [mcp_server(row, *vault.read_value(row["token"], keyring)) for row in rows]


def saved_homes(database: Path) -> dict[int, str]:
    """The servers the owner named as the home's Home Assistant, with what each word is tied to."""
    if not database.exists():
        return {}
    with closing(read_only(database)) as connection:
        if not has_table(connection, "approval_homes"):
            return {}
        rows = connection.execute("SELECT server_id, anchor FROM approval_homes").fetchall()
    return {int(row["server_id"]): str(row["anchor"]) for row in rows}


def _origin(url: str) -> tuple[str, str]:
    try:
        parts = urlsplit(url)
    except ValueError:
        return "", ""  # An entry from earlier that cannot be read is no host a token goes on to.
    return parts.scheme, parts.netloc.lower()


def existing_entry(servers: list[McpServer], url: str) -> McpServer | None:
    """The entry for this address, whatever its name, or else the one named Home Assistant."""
    from pebbo.tools.mcp import slug

    same = next((server for server in servers if server.url.rstrip("/") == url), None)
    return same or next((server for server in servers if slug(server.name) == slug(NAME)), None)


def is_ip_address(url: str) -> bool:
    try:
        ipaddress.ip_address(urlsplit(url).hostname or "")
    except ValueError:
        return False
    return True


def check_local(url: str) -> None:
    """Refuse a host name that leads outside the home network. Only looks the name up."""
    if is_ip_address(url):
        return  # local_url() has checked it.
    from pebbo.tools.mcp import NOT_FOUND, HostNotAllowed, check_address

    candidate = McpServer(0, NAME, url, "", "household", True, False, 0.0)
    try:
        with netguard.looking_up(urlsplit(url).hostname or ""):
            asyncio.run(check_address(candidate))
    except HostNotAllowed as error:
        if str(error) == NOT_FOUND:
            raise SetupError(
                "The Home Assistant host name cannot be found. Use its IP address instead."
            ) from None
        raise SetupError(
            "The Home Assistant address is not on the home network. A public address can only be "
            "allowed by the owner in the control centre."
        ) from None


USE_HTTPS = (
    "Set up HTTPS in Home Assistant, then give its https:// address and a new access token. "
    "See docs/smart-home.md."
)
MOVED = (
    "The Home Assistant entry was changed or removed while setup ran. Nothing was sent to it. Check its "
    "address in the control centre and run setup again."
)
PART_BLOCKED = (
    "The stored Home Assistant entry is blocked: its address has a part before the @ or after ? or # that "
    "can be a key. Nothing was sent or changed. Give its https:// address without that part and a new access "
    "token with --home-assistant-token-file, then delete the old key in Home Assistant."
)
NOT_ENCRYPTED = f"Pebbo sends no credentials over http://. Nothing was stored. {USE_HTTPS}"


def check_encrypted(url: str) -> None:
    """Refuse to store an access token for an address without HTTPS."""
    from pebbo.tools.mcp import keeps_back

    if keeps_back(url, token=True):
        raise SetupError(NOT_ENCRYPTED)


def connect(
    servers: list[McpServer], url: str, token: str | None, homes: Mapping[int, str] | None = None
) -> tuple[str, str, Callable[[Store], None] | None]:
    """Decide how to store a connection.

    Returns the resulting status, a message and the change to make, if any. Name, permission and
    the on/off switch of an existing entry are the owner's and stay as they are. Whoever runs
    this says that the address is the home's Home Assistant, so the entry is named as such
    (``homes`` are the entries named so far, see :func:`saved_homes`). Pebbo then judges its
    device tools by the devices they reach instead of holding each call for an approval.
    """
    from pebbo.approvals.storage import approval_book, change_home
    from pebbo.tools.mcp import (
        blocked,
        corrected,
        hidden_part,
        home_anchor,
        keeps_back,
        used_before,
        word_after,
    )

    entry = existing_entry(servers, url)
    if entry is None:
        if token is None:
            raise SetupError("A new Home Assistant needs an access token. Use --home-assistant-token-file.")
        check_encrypted(url)
        new_token = token
        return (
            "created",
            f"Connect {NAME} at {url} for recognised household members.",
            lambda store: _add(store, url, new_token),
        )
    moved = entry.url.rstrip("/") != url
    # Another path can be another server too. Only the correction to Assist's keeps the token.
    kept = (entry.token or entry.locked) and not corrected(entry.url, url)
    if token is None and hidden_part(entry.url):
        raise SetupError(PART_BLOCKED)
    if moved and token is None and (kept or _origin(entry.url) != _origin(url)):
        raise SetupError("A different Home Assistant address needs its own --home-assistant-token-file.")
    if not moved and token is None and blocked(entry):
        return (
            "unchanged",
            f"{NAME} at {url} is stored but blocked: Pebbo sends no credentials over http://. {USE_HTTPS}",
            None,
        )
    if keeps_back(url, bool(token) or bool(entry.token) or entry.locked):
        raise SetupError(NOT_ENCRYPTED)
    if token is not None and used_before(entry, token):
        raise SetupError(
            "This is the token of the blocked address. Create a new one in Home Assistant for the "
            "https:// address and delete the old one there."
        )
    if not moved and token in (None, entry.token):
        if (homes or {}).get(entry.id) == home_anchor(entry):
            return "unchanged", f"{NAME} at {url} is already connected.", None
        return (
            "changed",
            f"Name the entry for {url} as the home's {NAME}, so its devices are judged one by one.",
            lambda store: _name_home(store, entry.id, entry.url),
        )
    what = f"Use {url} for the existing entry" if moved else f"Replace the access token for {url}"

    after = replace(entry, url=url) if moved else entry

    def change(store: Store) -> None:
        approval_book(store)  # A database from before the approvals gets their tables first.
        try:
            store.update_mcp_server(
                entry.id,
                url=url if moved else None,
                token=token,
                allow_public=False if moved else None,
                same_server=corrected(entry.url, url),
                shown=entry.url,
                had_token=bool(entry.token or entry.locked),
                with_it=lambda db: change_home(
                    db, entry.id, lambda word: word_after(word, entry, after, True)
                ),
            )
        except AddressChanged:
            raise SetupError(MOVED) from None

    return "changed", f"{what}. Its name, permission and on/off switch stay.", change


def _add(store: Store, url: str, token: str) -> None:
    from pebbo.approvals.storage import approval_book, change_home
    from pebbo.tools.mcp import word_after

    approval_book(store)
    store.add_mcp_server(
        NAME,
        url,
        token,
        with_it=lambda db, new: change_home(db, new.id, lambda word: word_after(word, new, new, True)),
    )


def _name_home(store: Store, server_id: int, url: str) -> None:
    """Name the entry at this address. The word is tied to it, so it never counts for another one."""
    from pebbo.tools.mcp import set_home

    server = store.mcp_server(server_id)
    if server is None or server.url != url or not set_home(store, server, True):
        raise SetupError(MOVED)
