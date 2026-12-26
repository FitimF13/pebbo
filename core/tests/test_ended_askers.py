"""What a request stores after its pairing or voice ended in the very moment before the write (issue 41)."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from pebbo import clock
from pebbo.calendars.storage import CalendarBook, calendar_book
from pebbo.instances.peers import PeerError, Peers
from pebbo.store import Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.registry import ToolContext, ToolResult

TOMORROW = f"{clock.now() + timedelta(days=1):%Y-%m-%d}T15:00"
WRITES: dict[str, tuple[type[Any], str, dict[str, Any]]] = {
    "add_event": (CalendarBook, "add_event", {"title": "Zahnarzt", "start": TOMORROW}),
    "add_event, household": (
        CalendarBook,
        "add_event",
        {"title": "Zahnarzt", "start": TOMORROW, "household": True},
    ),
    "remember": (Store, "add_memory", {"text": "Mag Tee"}),
}


def call(store: Store, person: Person, tool: str, **context: Any) -> ToolResult:
    arguments = WRITES[tool][2]
    return asyncio.run(
        builtin_tools().call(tool.partition(",")[0], arguments, ToolContext(store, person, **context))
    )


def kept(store: Store, person: Person) -> int:
    return len(calendar_book(store).events()) + len(store.memories(person.id))


@pytest.mark.parametrize("ends", [None, "phone", "voice"])
@pytest.mark.parametrize("asked", ["phone", "voice"])
@pytest.mark.parametrize("tool", WRITES)
def test_nothing_is_stored_for_a_request_whose_right_just_ended(
    monkeypatch: pytest.MonkeyPatch, tool: str, asked: str, ends: str | None
) -> None:
    with closing(Store(":memory:")) as store:
        alex = store.add_person("Alex", "adult")
        store.create_phone_pairing(alex.id, "code", expires_at=100, now=1)
        phone = store.redeem_phone_pairing("code", "Test", "pairing", 3, now=2)
        assert phone is not None
        owner, name, _ = WRITES[tool]
        write: Callable[..., Any] = getattr(owner, name)

        def end_first(*arguments: Any, **options: Any) -> Any:
            if ends == "phone":
                assert store.remove_phone(phone.id)
            elif ends == "voice":
                store.reset_voice(alex.id)
            return write(*arguments, **options)

        monkeypatch.setattr(owner, name, end_first)
        by = (
            {"origin": f"phone:{phone.id}", "pairing": "pairing"} if asked == "phone" else {"origin": "voice"}
        )
        result = call(store, alex, tool, **by)
        # A chat belongs to its pairing. What Pebbo remembers belongs to the voice as well.
        stopped = ends == asked or (ends == "voice" and tool == "remember")
        assert result.outcome == ("revoked" if stopped else "added" if "event" in tool else "stored")
        assert kept(store, alex) == (0 if stopped else 1)


def test_a_restart_ends_the_code_for_another_instance_and_no_file_names_it(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.db"
    here = "http://192.168.1.10:8100"
    with closing(Store(path)) as store:
        code = Peers(store, "Zuhause", here).invite()
    with closing(sqlite3.connect(path)) as db:
        [(stored,)] = db.execute("SELECT code FROM peer_invites").fetchall()
        assert code not in stored
        # As an earlier version stored it.
        db.execute("UPDATE peer_invites SET code = ?", (code,))
        db.commit()
    with closing(Store(path)) as store:
        peers = Peers(store, "Zuhause", here)
        with pytest.raises(PeerError):
            peers.accept(code, "Büro", "http://10.0.0.5:8100", "synthetic")
        assert peers.accept(peers.invite(), "Büro", "http://10.0.0.5:8100", "synthetic")
