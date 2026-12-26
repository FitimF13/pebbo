"""Public MCP names and the older routine steps that recorded only those names."""

from __future__ import annotations

import json
import re
import sqlite3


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


def possible(server_name: str, public_name: str) -> bool:
    # The separator can also occur in a slug or a tool name. "my_home_on" could
    # come from both "My" and "My Home", even if one is disabled or unreachable.
    prefix = tool_name(server_name, "")
    return public_name.startswith(prefix) and len(public_name) > len(prefix)


def bind_older_steps(
    db: sqlite3.Connection, server_id: int, created_at: float, bindings: dict[str, str]
) -> None:
    """Within the name claim, record only unambiguous identities. Never edit consent or version."""
    if not bindings or not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'routines'").fetchone():
        return
    others = [row[0] for row in db.execute("SELECT name FROM mcp_servers WHERE id != ?", (server_id,))]
    unique = {
        name: binding
        for name, binding in bindings.items()
        if not any(possible(other, name) for other in others)
    }
    if not unique:
        return
    updates = []
    for row in db.execute("SELECT id, actions FROM routines WHERE created_at >= ?", (created_at,)):
        actions = json.loads(row["actions"])
        changed = False
        for action in actions:
            if action.get("type") != "tool" or "binding" in action:
                continue
            if binding := unique.get(action.get("tool", "")):
                action["binding"] = binding
                changed = True
        if changed:
            updates.append((json.dumps(actions, ensure_ascii=False), row["id"]))
    db.executemany("UPDATE routines SET actions = ? WHERE id = ?", updates)
