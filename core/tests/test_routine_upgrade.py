"""Renew an older routine against a real core and a synthetic home on loopback."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from test_backup import clean_process, data_dir, database, password_file, target
from test_held_steps import LIVE, LOCK_UP, House, StandIn, running, sql, stand_in
from test_mcp import TOKEN
from test_restore import HEADER, Cli, cli, home_network, into, restored_from
from test_routine_chat import Home, home, mia, sara, store
from test_routine_versions import BEFORE_VERSIONS, while_reading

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
        assert row["status"] == "paused" and row["needs_review"]
        assert "guarded" not in row["actions"][0]
        assert house.client.patch("/api/control/integrations/1", json={"home_assistant": True}).is_success
        house.connect()
        assert house.decide_routine("active").status_code == 409
        house.four_o_clock()
        assert not house.requests() and not stand_in.locked
        first = preview(house)
        [step] = first["steps"]
        assert step["text"] == "Haustür abschliessen" and step["tool"] == LOCK_UP
        assert step["targets"] == [{"name": "Haustür", "area": "Flur", "domain": "lock", "kind": ""}]
        assert first["preview"] and house.routine().approved_by is None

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
    assert preview(paused)["preview"] is None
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
