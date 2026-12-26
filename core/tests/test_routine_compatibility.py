"""Behaviour that must survive an update, including for older unmarked steps."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest
from routine_probe import TURN_ON
from test_routine_chat import Home, home, sara, store
from test_routine_versions import approved_unlock

from pebbo.approvals.policy import ToolInfo, as_target
from pebbo.store import Person

__all__ = ["home", "sara", "store"]
pytestmark = pytest.mark.usefixtures("only_stand_in_models")


def active(
    home: Home, owner: Person, name: str, tool: str, arguments: dict[str, Any], *more: dict[str, Any]
) -> None:
    home.book.add(
        owner.id,
        name,
        "",
        {"type": "time", "at": "16:00"},
        [],
        [
            {"type": "tool", "tool": tool, "arguments": arguments},
            *more,
            {"type": "remind", "text": "Tee"},
            {"type": "say", "text": "Guten Tag"},
        ],
        cooldown_minutes=5,
        daily_limit=3,
        status="active",
    )


@pytest.mark.parametrize(
    "case", ["tool", "name", "alias", "area", "floor", "player", "no overview", "other server"]
)
def test_independent_steps_still_run(
    home: Home, sara: Person, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    monkeypatch.setattr("pebbo.clock.in_quiet_hours", lambda moment: False)
    tool = TURN_ON
    arguments = {"name": "Küchenlicht"}
    more = []
    if case == "tool":
        tool = "garage_HassTurnOn"
        more.append({"type": "tool", "tool": TURN_ON, "arguments": arguments})
    elif case in ("name", "alias"):
        arguments = {"name": "Lampe" if case == "name" else "Küchenlicht, Licht"}
    elif case == "area":
        arguments = {"area": "Keller"}
    elif case == "floor":
        arguments = {"floor": "oben", "domain": "light"}
        del (
            home.devices.devices["Küchenlicht"],
            home.devices.devices["Stehlampe"],
            home.devices.devices["Flurlicht"],
        )
    elif case == "player":
        original = home.registry.get(TURN_ON)
        assert original
        tool = "zuhause_HassMediaSearchAndPlay"
        home.registry.register(replace(original, name=tool, preview=None))
        arguments = {"name": "Radio"}
    elif case == "no overview":

        async def unavailable(source: str, *, fresh: bool = False) -> None:
            return None

        monkeypatch.setattr(home.devices, "overview", unavailable)
    else:
        monkeypatch.setattr(home.devices, "describe", lambda tool: ToolInfo("hassturnon", "other", False))
    active(home, sara, "Nachmittag", tool, arguments, *more)
    home.at("16:00")
    assert [reminder.text for reminder in home.store.reminders(sara.id)] == ["Tee"]
    assert home.spoken == ["Guten Tag"]
    assert home.switched == ([("Küchenlicht", "on")] if case == "tool" else [])


def test_active_lock_is_not_reported_as_paused(home: Home, sara: Person) -> None:
    active(home, sara, "Abends", TURN_ON, {"name": "Haustür"})
    [row] = home.client.get("/api/control/routines").json()
    assert row["status"] == "active"
    phone = home.phone(sara)
    answer = phone.says("Welche Routinen habe ich?", ("list_routines", {}))
    assert "Abends" in answer and "pausiert" not in answer
    home.at("16:00")
    assert not home.switched and not home.store.reminders(sara.id)


def test_listing_never_waits_for_a_source(home: Home, sara: Person, monkeypatch: pytest.MonkeyPatch) -> None:
    for number in range(20):
        active(home, sara, f"Licht {number}", TURN_ON, {"name": "Küchenlicht"})
    calls: list[str] = []

    async def stalled(source: str, *, fresh: bool = False) -> None:
        calls.append(source)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.Event().wait(), 0.01)

    monkeypatch.setattr(home.devices, "overview", stalled)
    assert len(home.client.get("/api/control/routines").json()) == 20
    answer = home.phone(sara).says("Welche Routinen habe ich?", ("list_routines", {}))
    assert "Licht" in answer and not calls


def test_existing_grant_and_target_keep_their_original_identity(home: Home, sara: Person) -> None:
    # The older core did not include identifiers in a target even if the source sent them.
    asyncio.run(approved_unlock(home, sara, "Abends"))
    lock = home.devices.devices["Haustür"]
    before = as_target(lock)
    lock.update(device_id="door", unique_id="first", entity_id="lock.front")
    home.at("16:00")
    assert home.switched == [("Haustür", "unlocked")]
    assert as_target(lock) == before
