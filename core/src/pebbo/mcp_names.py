"""Public MCP names and the older routine steps that recorded only those names."""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
from typing import Any


def slug(name: str) -> str:
    """A short ASCII prefix for tool names, for example ``home_assistant`` for "Home Assistant"."""
    text = name.lower()
    for umlaut, plain in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        text = text.replace(umlaut, plain)
    text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    return text[:24].rstrip("_") or "mcp"


def tool_name(server_name: str, name: str) -> str:
    """The name the action agent sees. Check for collisions after shortening it."""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", f"{slug(server_name)}_{name}")[:64]


def add_missing_columns(db: sqlite3.Connection) -> None:
    """Older databases only recorded names that the server successfully reserved."""
    if not any(row[1] == "listed_tools" for row in db.execute("PRAGMA table_info(mcp_servers)")):
        db.execute("ALTER TABLE mcp_servers ADD COLUMN listed_tools TEXT")


def unique_bindings(db: sqlite3.Connection, active: set[str]) -> dict[str, tuple[str, float]]:
    """Match live tools to older steps, including evidence from currently offline servers."""
    unknown: list[str] = []
    owners: dict[str, set[int]] = {}
    for server_id, server, listed in db.execute("SELECT id, name, listed_tools FROM mcp_servers"):
        if listed is None:
            # Before full listings were stored, only successful reservations survived a restart.
            names = [
                row[0]
                for row in db.execute("SELECT name FROM mcp_tool_names WHERE server_id = ?", (server_id,))
            ]
            if not names:
                unknown.append(tool_name(server, ""))
        else:
            names = json.loads(listed)
        for name in names:
            owners.setdefault(name, set()).add(server_id)

    unique = {}
    for name, binding, server_id, server, created_at in db.execute(
        "SELECT t.name, t.binding, s.id, s.name, s.created_at FROM mcp_tool_names t "
        "JOIN mcp_servers s ON s.id = t.server_id"
    ):
        if name not in active or owners.get(name) != {server_id}:
            continue
        # A known list outweighs a guessed shorter prefix. An equally specific or longer
        # unknown prefix still needs a listing before we can attribute this step.
        prefix = tool_name(server, "")
        if not any(len(prefix) <= len(other) < len(name) and name.startswith(other) for other in unknown):
            unique[name] = (binding, created_at)
    return unique


def record_listing(db: sqlite3.Connection, server_id: int, offered: set[str]) -> None:
    """Keep even empty lists and rejected duplicates. A listing can settle another server's step."""
    db.execute(
        "UPDATE mcp_servers SET listed_tools = ? WHERE id = ?", (json.dumps(sorted(offered)), server_id)
    )


def servers_of(db: sqlite3.Connection, actions: list[dict[str, Any]]) -> set[int]:
    """The entries whose tools a routine's steps use, also while a server is not connected."""
    by_name: dict[str, int] = {}
    by_binding: dict[str, int] = {}
    for name, server_id, binding in db.execute("SELECT name, server_id, binding FROM mcp_tool_names"):
        by_name[name] = by_binding[binding] = server_id
    steps = [step for step in actions if step.get("type") == "tool"]
    # An older step can be without a binding. Then its name says whose it is.
    found = [
        by_binding.get(step["binding"]) if step.get("binding") else by_name.get(step.get("tool", ""))
        for step in steps
    ]
    return {server_id for server_id in found if server_id is not None}


def ask_owner_again(db: sqlite3.Connection, server_id: int, now: float) -> None:
    """Let no routine act on a server's new address before the owner has approved it there.

    A step stays tied to the entry and its tool, but another address is another server, for which
    nobody has agreed to anything yet. An active routine waits for the owner like a new one, and
    one that is paused stays paused and needs the owner to run again. All others stay as they are.
    """
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'routines'").fetchone():
        return
    waits = [
        (now, secrets.token_hex(16), now, row["id"])
        for row in db.execute("SELECT id, actions FROM routines").fetchall()
        if server_id in servers_of(db, json.loads(row["actions"]))
    ]
    db.executemany(
        "UPDATE routines SET confirmed_at = CASE status WHEN 'draft' THEN confirmed_at "
        "ELSE COALESCE(confirmed_at, ?) END, "
        "status = CASE status WHEN 'active' THEN 'draft' ELSE status END, "
        "needs_owner = 1, approved_by = NULL, version = ?, changed_at = ? WHERE id = ?",
        waits,
    )


def addresses(db: sqlite3.Connection) -> list[tuple[int, str, str]]:
    """Which server each entry stands for, to see whether one changed while its devices were read."""
    return [tuple(row) for row in db.execute("SELECT id, name, url FROM mcp_servers ORDER BY id")]


def tightening(server: str) -> tuple[str, tuple[str]]:
    """The statement of :func:`only_tighten`, for a release that collects its changes first."""
    return "UPDATE approval_rules SET source = '' WHERE device != '' AND source = ?", (f"mcp:{server}",)


def only_tighten(db: sqlite3.Connection, server: str) -> None:
    """Let the rules for the devices of the server with this name make things only stricter.

    Such a rule knows its server by the name alone. Another address, or an entry that gets the name
    later, is another server, where a device can have the same name, kind and room. A rule without a
    source stays in the list as not current and relaxes nothing, see ``pebbo.approvals.policy``.
    """
    if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'approval_rules'").fetchone():
        db.execute(*tightening(server))


def bind_older_steps(db: sqlite3.Connection, unique: dict[str, tuple[str, float]]) -> None:
    if not unique or not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'routines'").fetchone():
        return
    updates = []
    for row in db.execute("SELECT id, actions, created_at FROM routines"):
        actions = json.loads(row["actions"])
        changed = False
        for action in actions:
            if action.get("type") != "tool" or "binding" in action:
                continue
            match = unique.get(action.get("tool", ""))
            if match and match[1] <= row["created_at"]:
                action["binding"] = match[0]
                changed = True
        if changed:
            updates.append((json.dumps(actions, ensure_ascii=False), row["id"]))
    db.executemany("UPDATE routines SET actions = ? WHERE id = ?", updates)
