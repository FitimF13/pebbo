"""The result of a setup or doctor run, for people and as JSON for agents.

All reports remove the home directory, credentials in addresses and known secrets. This does
not make them public. In particular a backup review names people, roles, devices and services
and gives the release code. It belongs only in the owner's terminal.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from pebbo import __version__

FAILED_STATES = frozenset({"error", "failed"})


@dataclass(frozen=True)
class Item:
    """One check or step.

    Checks are ``ok``, ``warning``, ``error`` or ``skipped``. Steps are ``planned``,
    ``created``, ``changed``, ``unchanged``, ``done``, ``skipped`` or ``failed``.
    """

    id: str
    status: str
    message: str
    fix: str = ""


@dataclass
class Report:
    command: str
    data_dir: Path
    items: list[Item] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    next: list[str] = field(default_factory=list)
    dry_run: bool = False
    secrets: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(item.status in FAILED_STATES for item in self.items)

    def _clean(self, text: str) -> str:
        return redact(text, self.secrets)

    def as_json(self) -> str:
        document = {
            "command": self.command,
            "version": __version__,
            "ok": self.ok,
            "dry_run": self.dry_run,
            "data_dir": self._clean(str(self.data_dir)),
            "items": [
                {
                    "id": item.id,
                    "status": item.status,
                    "message": self._clean(item.message),
                    "fix": self._clean(item.fix),
                }
                for item in self.items
            ],
            "notes": [self._clean(note) for note in self.notes],
            "next": [self._clean(line) for line in self.next],
        }
        return json.dumps(document, indent=2)

    def as_text(self) -> str:
        title = f"Pebbo {self.command}"
        lines = [f"{title} (preview, nothing is changed)" if self.dry_run else title]
        for item in self.items:
            lines.append(f"  [{item.status}] {item.id}: {item.message}")
            if item.fix:
                lines.append(f"      Fix: {item.fix}")
        lines += [f"Note: {note}" for note in self.notes]
        lines += [f"Next: {line}" for line in self.next]
        return self._clean("\n".join(lines))


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Remove secrets, credentials in addresses and the home directory from a text."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "<hidden>")
    # Up to the last @, because an unescaped password may contain / or @ itself.
    text = re.sub(r"://\S*@", "://<hidden>@", text)
    home = Path.home()
    if home != Path(home.anchor):
        for spelling in {str(home), home.as_posix()}:
            text = re.sub(re.escape(spelling) + r"(?![\w.-])", "~", text, flags=re.IGNORECASE)
    return text


def command(arguments: str, data_dir: Path) -> str:
    """The command line for a follow-up step, run in ``core/``."""
    from pebbo.store import default_data_dir

    line = f"uv run pebbo {arguments}"
    return line if data_dir == default_data_dir() else f"{line} --data-dir {shell_path(data_dir)}"


def shell_path(path: Path) -> str:
    """A path as a shell argument that still works after the home directory became ``~``."""
    if sys.platform == "win32":
        return f'"{path}"'  # The pebbo commands expand ~ themselves, PowerShell does not.
    home = Path.home()
    if path != home and path.is_relative_to(home):
        # Only an unquoted ~ is expanded by the shell.
        return f"~/{shlex.quote(path.relative_to(home).as_posix())}"
    return shlex.quote(str(path))
