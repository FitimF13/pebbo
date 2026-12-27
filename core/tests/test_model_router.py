"""The model router: Pebbo thinks on the best reachable computer and falls back when it goes away."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from clients import local_client

from pebbo.compute_api import compute_router
from pebbo.models_router import ComputeDevice, ModelRouter
from pebbo.store import Store
from pebbo.voice.models import speech_model

THIS_PC = ComputeDevice(0, "Dieser Rechner", "http://127.0.0.1:11434/v1", "pebbo-ministral", 0)


class FakeNetwork:
    def __init__(self) -> None:
        self.up: set[str] = set()

    def check(self, base_url: str, model: str) -> bool:
        return f"{base_url}|{model}" in self.up


@pytest.fixture
def router() -> tuple[ModelRouter, FakeNetwork]:
    network = FakeNetwork()
    return ModelRouter(Store(":memory:"), THIS_PC, check=network.check), network


def test_the_first_reachable_device_in_the_owners_order_wins(router: tuple[ModelRouter, FakeNetwork]) -> None:
    pebbo, network = router
    gaming = pebbo.add("Gaming-PC", "http://192.168.1.30:11434/v1", "pebbo-ministral")
    box = pebbo.add("Mini-PC", "http://192.168.1.40:11434/v1", "qwen3:1.7b")
    pebbo.move(gaming.id, 0)
    pebbo.move(THIS_PC.id, 9)

    network.up = {f"{pc.base_url}|{pc.model}" for pc in (THIS_PC, gaming, box)}
    pebbo.refresh()
    assert pebbo.current().name == "Gaming-PC"
    assert [pc.id for pc in pebbo.devices()] == [gaming.id, box.id, 0]

    network.up = {f"{box.base_url}|{box.model}"}
    pebbo.refresh()
    assert pebbo.current().name == "Mini-PC"

    network.up = set()
    pebbo.refresh()
    assert pebbo.current() == THIS_PC


def test_no_further_device_is_asked_once_pebbo_stops() -> None:
    asked: list[str] = []

    def check(address: str, _model: str) -> bool:
        asked.append(address)
        pebbo.stopping = len(asked) == 2  # The signal comes while the second one is asked.
        return True

    pebbo = ModelRouter(Store(":memory:"), THIS_PC, check=check)
    pebbo.add("Mini-PC", "http://192.168.1.40:11434/v1", "qwen3:1.7b")
    pebbo.add("Gaming-PC", "http://192.168.1.30:11434/v1", "qwen3:1.7b")
    pebbo.refresh()
    assert len(asked) == 2 and all(pebbo.reachable(device) is None for device in pebbo.devices())
    pebbo.refresh()
    assert len(asked) == 2


def test_the_old_move_button_never_changes_the_first_computer_on_upgrade(tmp_path: Path) -> None:
    path = tmp_path / "older.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE compute_devices (id INTEGER PRIMARY KEY, name TEXT NOT NULL,
              base_url TEXT NOT NULL, model TEXT NOT NULL,
              position INTEGER NOT NULL, created_at REAL NOT NULL);
            INSERT INTO compute_devices VALUES
              (1, 'Last', 'http://127.0.0.1', 'one', 1, 0),
              (2, 'First', 'http://127.0.0.1', 'two', -1, 0),
              (3, 'Second', 'http://127.0.0.1', 'three', -1, 0);
        """)
    for opening, expected in enumerate(([0, 2, 3, 1], [0, 2, 3, 1], [3, 0, 2, 1])):
        with closing(Store(path)) as store:
            router = ModelRouter(store, THIS_PC, check=lambda *_: True)
            router.refresh()
            assert [d.id for d in router.devices()] == expected
            assert router.current().id == expected[0]
            if opening == 1:
                router.move(3, 0)


def test_the_order_including_this_computer_survives_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "compute.sqlite3"
    with closing(Store(path)) as store:
        router = ModelRouter(store, THIS_PC)
        first = router.add("First", "http://127.0.0.1", "one")
        second = router.add("Second", "http://127.0.0.1", "two")
        router.move(second.id, 1)
        assert [d.id for d in router.devices()] == [0, second.id, first.id]
        router.move(0, 2)
        third = router.add("Third", "http://127.0.0.1", "three")
        assert third.position == 3
    with closing(Store(path)) as store:
        router = ModelRouter(store, THIS_PC, check=lambda *_: True)
        router.refresh()
        assert router.current().id == second.id
        assert [d.id for d in router.devices()] == [second.id, first.id, 0, third.id]
        router.move(0, 1)
        assert router.remove(second.id)
        assert [(d.id, d.position) for d in router.devices()] == [(0, 0), (first.id, 1), (third.id, 2)]
        assert router.current().id == 0


def test_an_interrupted_move_keeps_the_entire_order(router: tuple[ModelRouter, FakeNetwork]) -> None:
    pebbo, _ = router
    pebbo.add("First", "http://127.0.0.1", "one")
    pebbo.add("Second", "http://127.0.0.1", "two")
    before = pebbo.devices()
    with pebbo.store._lock, pebbo.store._db:
        pebbo.store._db.execute(
            "CREATE TEMP TRIGGER stop_move BEFORE UPDATE OF position ON compute_devices "
            "WHEN OLD.name = 'Second' BEGIN SELECT RAISE(ABORT, 'interrupted'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
        pebbo.move(0, 2)
    assert pebbo.devices() == before


def test_devices_must_be_on_the_home_network(router: tuple[ModelRouter, FakeNetwork]) -> None:
    pebbo, _ = router
    with pytest.raises(ValueError):
        pebbo.add("Cloud", "http://8.8.8.8:11434/v1", "x")
    with pytest.raises(ValueError):
        pebbo.add("Kaputt", "ftp://192.168.1.2", "x")
    assert pebbo.add("VPN", "http://100.70.1.2:11434/v1", "x").name == "VPN"


def test_the_control_centre_lists_adds_and_removes_devices(router: tuple[ModelRouter, FakeNetwork]) -> None:
    from fastapi import FastAPI

    pebbo, network = router
    app = FastAPI()
    app.include_router(compute_router(pebbo))
    client = local_client(app)

    added = client.post(
        "/api/control/compute",
        json={"name": "Mini-PC", "base_url": "http://192.168.1.40:11434/v1", "model": "qwen3:1.7b"},
    )
    assert added.status_code == 201 and added.json()["reachable"] is False
    network.up = {"http://192.168.1.40:11434/v1|qwen3:1.7b"}
    listed = client.post("/api/control/compute/check").json()
    assert [d["name"] for d in listed] == ["Dieser Rechner", "Mini-PC"]
    assert listed[1]["active"] is True and listed[0]["removable"] is False
    assert client.patch("/api/control/compute/0", json={"position": 1}).status_code == 204
    assert [item["id"] for item in client.get("/api/control/compute").json()] == [listed[1]["id"], 0]
    assert client.patch("/api/control/compute/99", json={"position": 0}).status_code == 404
    assert client.delete("/api/control/compute/0").status_code == 404
    assert client.delete(f"/api/control/compute/{listed[1]['id']}").status_code == 204


def test_without_a_gpu_speech_recognition_uses_a_small_model_on_the_cpu() -> None:
    assert speech_model("large-v3-turbo", "cpu", "int8_float16", "small") == ("small", "cpu", "int8")
    assert speech_model("large-v3-turbo", "cuda", "int8_float16", "small") == (
        "large-v3-turbo",
        "cuda",
        "int8_float16",
    )
