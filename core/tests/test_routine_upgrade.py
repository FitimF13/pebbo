"""Renew an older routine against a real core and a synthetic home on loopback."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from routine_probe import TURN_OFF
from test_backup import clean_process, data_dir, database, password_file, target
from test_held_steps import LIVE, LOCK_UP, House, StandIn, running, sql, stand_in
from test_mcp import TOKEN
from test_restore import HEADER, Cli, cli, home_network, into, restored_from
from test_routine_chat import Home, home, mia, sara, store
from test_routine_versions import BEFORE_VERSIONS, while_reading

from pebbo.approvals.policy import ToolInfo
from pebbo.routines.storage import RoutineBook
from pebbo.store import Person, Store

__all__ = [
    "clean_process",
    "cli",
    "data_dir",
    "database",
    "home",
    "home_network",
    "into",
    "mia",
    "password_file",
    "running",
    "sara",
    "stand_in",
    "store",
    "target",
]
pytestmark = pytest.mark.usefixtures("only_stand_in_models")
ROUTINES = "/api/control/routines"


def earlier(database: Path, stand_in: StandIn, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    with closing(Store(database)) as store:
        owner = store.add_person("Sara", "owner")
        teacher = store.add_person("Mia", "adult")
        house = House(store, stand_in, monkeypatch)
        tokens = []
        for person in (owner, teacher):
            house.pair(person)
            tokens.append(house.token)
        store.add_mcp_server("Zuhause", stand_in.url, TOKEN)
        step = {"type": "tool", "tool": LOCK_UP, "arguments": {"name": "Haustür"}, "spoken": "Tür sichern"}
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("DROP TABLE routines")
        db.execute(BEFORE_VERSIONS)
        db.execute(
            "INSERT INTO routines VALUES "
            "(1, ?, 'Abends', '', ?, '[]', ?, 0, 'active', 1, 1, ?, 5, 3, 1, NULL)",
            (teacher.id, json.dumps({"type": "time", "at": "16:00"}), json.dumps([step]), owner.id),
        )
        db.execute("DROP TABLE approval_grants")
    return tokens


def view(house: House | Home) -> dict[str, Any]:
    [row] = house.client.get(ROUTINES).json()
    assert isinstance(row, dict)
    return row


def preview(house: House | Home) -> dict[str, Any]:
    row = view(house)
    reply = house.client.post(f"{ROUTINES}/1/preview", json={"version": row["version"]})
    assert reply.status_code == 200, reply.text
    result = reply.json()
    assert isinstance(result, dict)
    return result


def decide(house: House | Home, token: str, expected: int) -> None:
    body = {"version": view(house)["version"], "status": "active", "preview": token}
    reply = house.client.post(f"{ROUTINES}/1/status", json=body)
    assert reply.status_code == expected, reply.text


def test_upgrade_restart_and_restore(
    database: Path,
    data_dir: Path,
    target: Path,
    into: Path,
    cli: Cli,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tokens = earlier(database, stand_in, monkeypatch)
    with closing(Store(database)) as store:
        house = House(store, stand_in, monkeypatch)
        for token in tokens:
            assert house.client.get("/api/app/me", headers={"Authorization": f"Bearer {token}"}).is_success
        row = view(house)
        assert row["status"] == "active" and row["review_unavailable"]
        assert "guarded" not in row["actions"][0]
        assert house.client.patch("/api/control/integrations/1", json={"home_assistant": True}).is_success
        house.connect()
        assert view(house)["needs_review"]
        assert house.decide_routine("active").status_code == 409
        house.four_o_clock()
        assert not house.requests() and not stand_in.locked
        first = preview(house)
        [step] = first["steps"]
        assert step["text"] == "Haustür abschliessen" and step["tool"] == LOCK_UP
        assert step["targets"] == [{"name": "Haustür", "area": "Flur", "domain": "lock", "kind": ""}]
        assert first["preview"] and house.routine().approved_by == 1

        # The words still fit after the lock has moved, but the yes no longer does.
        monkeypatch.setattr("test_held_steps.LIVE", LIVE.replace("Flur", "Eingang"))
        decide(house, first["preview"], 409)
        assert not house.approvals.book.granted(1, 1) and "guarded" not in house.routine().actions[0]
        second = preview(house)
        assert second["steps"][0]["targets"][0]["area"] == "Eingang"
        decide(house, second["preview"], 200)
        decide(house, second["preview"], 409)
        assert house.routine().actions[0]["guarded"] is True
        assert len(house.approvals.book.granted(1, 1)) == 1
        house.four_o_clock(2)
        house.four_o_clock(2)
        assert stand_in.locked == ["Haustür"] and not house.requests()

    with closing(Store(database)) as store:
        house = House(store, stand_in, monkeypatch)
        assert house.client.post("/api/control/integrations/1/refresh").is_success
        assert view(house)["status"] == "active"
        house.four_o_clock(2)
        assert len(stand_in.locked) == 1
        house.four_o_clock(3)
        assert len(stand_in.locked) == 2

    with closing(Store(restored_from(cli, data_dir, target, into))) as store:
        house = House(store, stand_in, monkeypatch)
        house.client.headers[HEADER] = store.restored_mark
        assert not store.phones() and not house.approvals.book.granted(1, 1)
        for person in store.people():
            house.pair(person)
        assert house.client.post("/api/control/integrations/1/refresh").is_success
        assert view(house)["status"] == "paused" and view(house)["needs_review"]
        assert house.decide_routine("active").status_code == 409
        decide(house, second["preview"], 409)
        house.four_o_clock(4)
        assert len(stand_in.locked) == 2
        decide(house, preview(house)["preview"], 200)
        house.four_o_clock(5)
        assert len(stand_in.locked) == 3 and not house.requests()


@pytest.mark.parametrize("device", ["Haustür", "Flurlicht"])
def test_stale_overview_blocks_only_a_known_lock(
    database: Path, stand_in: StandIn, monkeypatch: pytest.MonkeyPatch, device: str
) -> None:
    earlier(database, stand_in, monkeypatch)
    with closing(Store(database)) as store:
        house = House(store, stand_in, monkeypatch)
        step = {"type": "tool", "tool": LOCK_UP, "arguments": {"name": device}}
        actions = [step, {"type": "remind", "text": "Tee"}]
        sql(store, "UPDATE routines SET actions = ?", json.dumps(actions))
        assert house.client.patch("/api/control/integrations/1", json={"home_assistant": True}).is_success
        house.connect()
        monkeypatch.setattr("test_held_steps.LIVE", "Not available")
        monkeypatch.setattr("pebbo.tools.mcp.LIVE_SECONDS", 0)
        house.four_o_clock()
        assert not stand_in.locked
        assert bool(store.reminders(1)) == (device == "Flurlicht")
        assert view(house)["needs_review"] == (device == "Haustür")


def test_restart_after_a_reviewed_step_does_not_repeat_it(
    database: Path, stand_in: StandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    earlier(database, stand_in, monkeypatch)
    with closing(Store(database)) as store:
        house = House(store, stand_in, monkeypatch)
        actions = [*house.routine().actions, {"type": "say", "text": "Gute Nacht"}]
        sql(store, "UPDATE routines SET actions = ?", json.dumps(actions))
        assert house.client.patch("/api/control/integrations/1", json={"home_assistant": True}).is_success
        house.connect()
        decide(house, preview(house)["preview"], 200)

        async def interrupt(*args: Any) -> int:
            raise asyncio.CancelledError

        house.scheduler.engine.speak = interrupt
        monkeypatch.setattr("pebbo.clock.in_quiet_hours", lambda moment: False)
        with pytest.raises(asyncio.CancelledError):
            house.four_o_clock()
        assert stand_in.locked == ["Haustür"]
    with closing(Store(database)) as store:
        house = House(store, stand_in, monkeypatch)
        house.connect()
        house.four_o_clock()
        assert stand_in.locked == ["Haustür"]
        house.four_o_clock(2)
        assert stand_in.locked == ["Haustür", "Haustür"]


@pytest.fixture
def paused(home: Home, mia: Person) -> Home:
    step = {"type": "tool", "tool": LOCK_UP, "arguments": {"name": "Haustür"}}
    home.book.add(
        mia.id,
        "Abends",
        "",
        {"type": "time", "at": "16:00"},
        [],
        [step, {"type": "say", "text": "Gute Nacht"}],
        needs_owner=True,
        cooldown_minutes=5,
        daily_limit=3,
        status="paused",
    )
    return home


@pytest.mark.parametrize("presence", [True, False])
def test_an_approved_light_keeps_running_after_upgrade(paused: Home, sara: Person, presence: bool) -> None:
    lamp = {"type": "tool", "tool": TURN_OFF, "arguments": {"name": "Küchenlicht"}}
    conditions = [{"type": "nobody_home"}] if presence else []
    sql(
        paused.store,
        "UPDATE routines SET status='active', approved_by=?, actions=?, conditions=?",
        sara.id,
        json.dumps([lamp]),
        json.dumps(conditions),
    )
    [saved] = RoutineBook(paused.store).routines()
    assert saved.status == "active" and saved.approved_by == sara.id
    assert not view(paused)["needs_review"]
    paused.at("16:00")
    assert paused.switched == [("Küchenlicht", "off")]


def test_old_lock_without_owner_flag_blocks_the_whole_routine(paused: Home, sara: Person) -> None:
    lamp = {"type": "tool", "tool": TURN_OFF, "arguments": {"name": "Küchenlicht"}, "guarded": False}
    sql(
        paused.store,
        "UPDATE routines SET status='active', needs_owner=0, actions=?",
        json.dumps([lamp, paused.only().actions[0]]),
    )
    row = view(paused)
    assert row["status"] == "active" and row["needs_review"]
    answer = paused.phone(sara).says("Welche Routinen habe ich?", ("list_routines", {}))
    assert "(aktiv)" in answer and "läuft erst" in answer and "Kontrollzentrum" in answer
    assert paused.approve().status_code == 409
    paused.at("16:00")
    assert not paused.switched
    decide(paused, preview(paused)["preview"], 200)
    paused.at("16:00", 2)
    assert paused.switched == [("Küchenlicht", "off"), ("Haustür", "locked")]


def test_offline_then_online(paused: Home, sara: Person, monkeypatch: pytest.MonkeyPatch) -> None:
    sql(paused.store, "UPDATE routines SET status='active', approved_by=?", sara.id)

    async def offline(source: str, *, fresh: bool = False) -> None:
        return None

    with monkeypatch.context() as patch:
        patch.setattr(paused.devices, "overview", offline)
        patch.setattr(paused.devices, "cached_overview", lambda tool: None)
        row = view(paused)
        assert row["review_unavailable"] and not row["needs_review"]
        assert paused.only().status == "active"
        answer = paused.phone(sara).says("Welche Routinen habe ich?", ("list_routines", {}))
        assert "(aktiv)" in answer and "Geräte noch nicht prüfbar" in answer
        assert paused.approve().status_code == 200
        assert "guarded" not in paused.only().actions[0]
        paused.at("16:00")
        assert not paused.switched
    assert view(paused)["needs_review"]


@pytest.mark.parametrize("case", ["missing tool", "missing target", "other server"])
@pytest.mark.parametrize("via", ["control", "owner", "chat"])
def test_resume_before_the_lock_is_known_does_not_approve_it(
    paused: Home, sara: Person, monkeypatch: pytest.MonkeyPatch, case: str, via: str
) -> None:
    sql(paused.store, "UPDATE routines SET needs_owner=?", via == "owner")
    with monkeypatch.context() as patch:
        if case == "missing tool":
            original = paused.registry.get
            patch.setattr(paused.registry, "get", lambda name: None if name == LOCK_UP else original(name))
        elif case == "missing target":
            patch.delitem(paused.devices.devices, "Haustür")
        else:
            patch.setattr(paused.devices, "describe", lambda tool: ToolInfo("hassturnon", "other", False))
        assert view(paused)["review_unavailable"]
        if via == "chat":
            resume = ("pause_routine", {"name": "Abends", "resume": True})
            paused.phone(sara).says("Lass Abends wieder laufen", resume, consent="bitte")
        else:
            assert paused.approve().status_code == 200
        assert paused.only().status == "active"
        assert "guarded" not in paused.only().actions[0]
        assert not paused.approvals.book.granted(1, sara.id)
    assert view(paused)["needs_review"]
    paused.at("16:00")
    assert not paused.switched and not paused.spoken


@pytest.mark.parametrize("selection", [{"name": "Haustür"}, {"area": "Flur"}, {"domain": "lock"}])
@pytest.mark.parametrize("extra", ["floor", "label"])
def test_protected_target_with_unverifiable_selector_is_blocked(
    paused: Home, sara: Person, selection: dict[str, str], extra: str
) -> None:
    actions = paused.only().actions
    actions[0]["arguments"] = {**selection, extra: "oben"}
    sql(paused.store, "UPDATE routines SET actions=?", json.dumps(actions))
    review = preview(paused)
    assert review["preview"] is None
    assert review["steps"][0]["blocked"] and review["steps"][0]["unchecked_selectors"] == [extra]
    decide(paused, "invented", 409)
    assert not paused.approvals.book.granted(1, sara.id)


def test_mixed_preview_includes_timer_reminder_and_extra_options(paused: Home, sara: Person) -> None:
    actions = [
        *paused.only().actions,
        {"type": "tool", "tool": "start_timer", "arguments": {"minutes": 5}},
        {"type": "remind", "text": "Tee"},
        {
            "type": "tool",
            "tool": LOCK_UP,
            "arguments": {"name": "Küchenlicht", "brightness": 50, "floor": "oben"},
        },
    ]
    sql(paused.store, "UPDATE routines SET actions=?", json.dumps(actions))
    review = preview(paused)
    assert review["preview"]
    assert [step["tool"] for step in review["steps"]] == [LOCK_UP, "", "start_timer", "", LOCK_UP]
    assert "nur im Gespräch" in review["steps"][2]["text"]
    assert "Tee" in review["steps"][3]["text"] and "oben" in review["steps"][4]["text"]
    decide(paused, review["preview"], 200)
    assert len(paused.approvals.book.granted(1, sara.id)) == 1


@pytest.mark.parametrize("key", ["unique_id", "device_id", "entity_id"])
def test_replacement_device_invalidates_the_preview(paused: Home, sara: Person, key: str) -> None:
    lock = paused.devices.devices["Haustür"]
    lock[key] = "first"
    review = preview(paused)
    lock[key] = "second"
    decide(paused, review["preview"], 409)
    decide(paused, preview(paused)["preview"], 200)
    lock[key] = "third"
    paused.at("16:00")
    assert not paused.switched


@pytest.mark.parametrize("change", ["rule", "tool", "version", "owner", "during reading"])
def test_only_the_preview_counts(paused: Home, sara: Person, change: str) -> None:
    def new_owner() -> None:
        paused.store.remove_person(sara.id)
        assert paused.store.add_person("Sara", "owner").id == sara.id

    before = preview(paused)
    assert "Gute Nacht" in before["steps"][1]["text"]
    if change == "rule":
        paused.approvals.book.set_rule(LOCK_UP, "", "owner", "", "", "")
    elif change == "tool":
        tool = paused.registry.get(LOCK_UP)
        assert tool
        tool.parameters["description"] = "New definition"
    elif change == "version":
        assert paused.book.set_status(paused.only(), "paused")
    elif change == "owner":
        new_owner()
    else:
        while_reading(paused, new_owner)
    decide(paused, before["preview"], 409)
    assert not paused.approvals.book.granted(1, sara.id)
    assert paused.only().status == "paused" and "guarded" not in paused.only().actions[0]


@pytest.mark.parametrize("change", ["missing", "duplicate", "refused"])
def test_uncertain_steps_cannot_be_approved(paused: Home, sara: Person, change: str) -> None:
    if change == "missing":
        paused.devices.devices.clear()
    elif change == "duplicate":
        paused.devices.devices["HAUSTÜR"] = dict(paused.devices.devices["Haustür"])
    else:
        paused.approvals.book.set_rule(LOCK_UP, "", "refuse", "", "", "")
    assert preview(paused)["preview"] is None
    decide(paused, "invented", 409)
    assert paused.only().status == "paused" and not paused.switched


def test_even_the_owners_phone_cannot_recover_an_old_step(paused: Home, sara: Person) -> None:
    phone = paused.phone(sara)
    answer = phone.says("Welche Routinen habe ich?", ("list_routines", {}))
    assert "pausiert" in answer and "Kontrollzentrum" in answer
    resume = ("pause_routine", {"name": "Abends", "resume": True})
    assert "Kontrollzentrum" in phone.says("Lass Abends wieder laufen", resume, consent="bitte")
    assert paused.only().status == "paused"
    decide(paused, preview(paused)["preview"], 200)
    assert paused.book.set_status(paused.only(), "paused")
    assert "Kontrollzentrum" in phone.says("Lass Abends wieder laufen", resume, consent="bitte")
    assert paused.only().status == "paused"


@pytest.mark.parametrize("arguments", [{"floor": "oben"}, {}, {"name": ["Haustür", "Flurlicht"]}])
def test_an_unresolved_second_step_blocks_the_whole_review(
    paused: Home, sara: Person, arguments: dict[str, Any]
) -> None:
    actions = [*paused.only().actions, {"type": "tool", "tool": LOCK_UP, "arguments": arguments}]
    sql(paused.store, "UPDATE routines SET actions = ?", json.dumps(actions))
    review = preview(paused)
    assert review["preview"] is None
    assert review["steps"][-1]["blocked"] and review["steps"][-1]["tool"] == LOCK_UP
    assert not paused.approvals.book.granted(1, sara.id)


def test_nothing_is_marked_if_writing_the_approval_fails(paused: Home, sara: Person) -> None:
    review = preview(paused)
    sql(
        paused.store,
        "CREATE TRIGGER full BEFORE INSERT ON approval_grants BEGIN SELECT RAISE(ABORT, 'full'); END",
    )
    with pytest.raises(sqlite3.IntegrityError):
        decide(paused, review["preview"], 200)
    assert "guarded" not in paused.only().actions[0] and paused.only().status == "paused"


def test_a_voice_condition_still_requires_an_approval_each_time(paused: Home, sara: Person) -> None:
    sql(paused.store, "UPDATE routines SET conditions = ?", json.dumps([{"type": "nobody_home"}]))
    decide(paused, preview(paused)["preview"], 200)
    assert [entry.event for entry in paused.approvals.book.audit()] == ["routine"]
    paused.at("16:00")
    assert not paused.switched and not paused.approvals.book.granted(1, sara.id)
    assert paused.book.runs()[0].actions[0]["outcome"] == "held"


def test_all_devices_of_a_room_and_harmless_steps_are_bound_too(paused: Home, sara: Person) -> None:
    actions = [
        {"type": "tool", "tool": LOCK_UP, "arguments": {"area": "Flur"}},
        {"type": "tool", "tool": LOCK_UP, "arguments": {"name": "Küchenlicht"}},
    ]
    sql(paused.store, "UPDATE routines SET actions = ?", json.dumps(actions))
    first = preview(paused)
    room, lamp = first["steps"]
    assert [target["name"] for target in room["targets"]] == ["Flurlicht", "Haustür"]
    assert [target["name"] for target in lamp["targets"]] == ["Küchenlicht"]
    paused.devices.devices["Küchenlicht"]["areas"] = "Wohnzimmer"
    decide(paused, first["preview"], 409)
    decide(paused, preview(paused)["preview"], 200)
    paused.at("16:00")
    assert sorted(paused.switched) == [("Flurlicht", "on"), ("Haustür", "locked"), ("Küchenlicht", "on")]


@pytest.mark.parametrize("change", ["rule", "moved", "lamp"])
def test_a_changed_target_or_rule_is_not_covered(paused: Home, sara: Person, change: str) -> None:
    decide(paused, preview(paused)["preview"], 200)
    if change == "rule":
        paused.approvals.book.set_rule(LOCK_UP, "", "owner", "", "", "")
    elif change == "moved":
        paused.devices.devices["Haustür"]["areas"] = "Keller"
    else:
        paused.devices.devices["Haustür"]["domain"] = "light"
    paused.at("16:00")
    assert not paused.switched
