"""A number that was given out never names anybody or anything else, also not after a restart, a restored
backup or an update. So a deletion or change that comes late or twice reaches nothing (decision 203)."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from bodies import pair_body
from clients import local_client
from fastapi.testclient import TestClient
from home_pages import StandIn
from test_chat_pairing import bearer
from test_phones import pair

from pebbo import phones, row_ids
from pebbo.app import create_app
from pebbo.compute_api import compute_router
from pebbo.models_router import ComputeDevice, ModelRouter
from pebbo.setup.restore import _bring_up_to_date, _take_out
from pebbo.store import Store
from pebbo.voice_consent import AGREED_TO

TEXT = "Mag Kaffee ohne Zucker"


class Instance:
    """A Pebbo with its database file. Its clock stands still, so no time tells two entries apart."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "pebbo.db"
        self.open()
        self.alex = self.store.add_person("Alex", "owner")
        self.phone = bearer(pair(self.client, self.alex.id)["token"])

    def open(self) -> None:
        self.store = Store(self.path)
        app = create_app(store=self.store)
        app.include_router(compute_router(ModelRouter(self.store, ComputeDevice(0, "Hier", "", "", 0))))
        self.client: TestClient = local_client(app)

    def nothing(self) -> None:
        """The core goes on."""

    def restart(self) -> None:
        self.store.close()
        self.open()

    def update(self) -> None:
        """An earlier version, which counted nothing, ran until now."""
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("DROP TABLE used_numbers")
        self.open()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Instance:
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    monkeypatch.setenv("PEBBO_HOST", "0.0.0.0")  # noqa: S104 - only read, nothing binds
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])
    return Instance(tmp_path)


between = pytest.mark.parametrize("between", [Instance.nothing, Instance.restart, Instance.update])


@between
@pytest.mark.parametrize("way", ["app", "control"])
def test_a_late_second_deletion_leaves_the_next_memory(
    home: Instance, way: str, between: Callable[[Instance], None]
) -> None:
    seen = home.store.add_memory(home.alex.id, "fact", TEXT)
    path = f"/api/{way}/memories/{seen.id}"
    assert home.client.delete(path, headers=home.phone).status_code == 204
    between(home)
    new = home.store.add_memory(home.alex.id, "fact", TEXT)  # The same person, words and time.
    quote = home.store.add_memory(home.alex.id, "summary", "Zitat", source="quoted")
    assert new.id != seen.id and new.created_at == seen.created_at
    assert home.client.delete(path, headers=home.phone).status_code == 404
    assert {memory.id for memory in home.store.memories(home.alex.id, source="quoted")} == {quote.id}
    assert [memory.id for memory in home.store.facts(home.alex.id)] == [new.id]
    assert home.client.delete(f"/api/{way}/memories/{new.id}", headers=home.phone).status_code == 204


@between
def test_a_late_correction_leaves_the_next_memory(
    home: Instance, between: Callable[[Instance], None]
) -> None:
    seen = home.store.add_memory(home.alex.id, "fact", TEXT)
    home.store.delete_memory(seen.id)
    between(home)
    new = home.store.add_memory(home.alex.id, "fact", TEXT)
    correction = {"text": "Mag Tee", "version": seen.version}
    change = home.client.patch(f"/api/control/memories/{seen.id}", json=correction)
    assert change.status_code == 404
    assert [(memory.id, memory.text) for memory in home.store.facts(home.alex.id)] == [(new.id, TEXT)]


@between
def test_nothing_meant_for_a_removed_person_reaches_the_next_one(
    home: Instance, between: Callable[[Instance], None]
) -> None:
    sara = home.store.add_person("Sara", "adult")
    reminder = home.store.add_reminder(sara.id, "Tee", time.time() + 60)
    person = f"/api/control/people/{sara.id}"
    assert home.client.delete(person).status_code == 204
    between(home)
    new = home.store.add_person("Sara", "adult")  # The same name, role and time.
    fact = home.store.add_memory(new.id, "fact", TEXT)
    theirs = home.store.add_reminder(new.id, "Tee", time.time() + 60)
    assert new.id != sara.id and theirs.id != reminder.id

    control = home.client
    for late in (
        control.delete(person),
        control.patch(person, json={"name": "Mia"}),
        control.patch(person, json={"voice_enabled": True, "agreed_to": AGREED_TO}),
        control.delete(f"{person}/voice"),
        control.delete(f"/api/control/reminders/{reminder.id}"),
        # Neither rights nor another person's facts go to whoever came next.
        control.post("/api/control/phones/pairings", json={"person_id": sara.id}),
        control.post("/api/control/memories", json={"person_id": sara.id, "text": "Geheim"}),
    ):
        assert late.status_code == 404, late.request.url
    assert home.store.person(new.id) == new
    assert [memory.id for memory in home.store.facts(new.id)] == [fact.id]
    assert [kept.id for kept in home.store.reminders(new.id)] == [theirs.id]
    assert control.get("/api/control/phones").json()["pairings"] == []


@pytest.fixture
def service() -> Iterator[StandIn]:
    """Every address in these lists. It notes what reaches it."""
    stand_in = StandIn(lambda _request: None)
    yield stand_in
    stand_in.close()


# Each list of the control centre with an entry for it, and what a page that is still open can ask for
# with the number of that entry. The next entry has the same name and stands for something else.
Late = tuple[str, str, dict[str, Any] | None]
CONSENT = {"key": "synthetic-key", "seen": "synthetic", "daily_limit": 5, "by_itself": True}
# The first and the next integration even have the same address (decision 198).
SHOWN = {"shown": "@/mcp"}
LISTS: dict[str, tuple[str, dict[str, Any], list[Late]]] = {
    "mcp_servers": (
        "integrations",
        {"name": "Zuhause", "url": "@/mcp", "enabled": False},
        [
            ("PATCH", "", {**SHOWN, "token": "synthetic-token-for-the-first"}),
            ("PATCH", "", {**SHOWN, "url": "@/other", "token": ""}),
            ("PATCH", "", {**SHOWN, "enabled": True, "permission": "everyone", "allow_public": True}),
            ("PATCH", "", {**SHOWN, "home_assistant": True}),
            ("POST", "/refresh", None),
            ("DELETE", "", SHOWN),
        ],
    ),
    "calendar_sources": (
        "calendar/sources",
        {"person_id": None, "name": "Familie", "url": "https://calendar.test/family.ics"},
        [("PATCH", "", {"allow_external": True}), ("POST", "/sync", None), ("DELETE", "", None)],
    ),
    "compute_devices": (
        "compute",
        {"name": "Spiele-PC", "base_url": "@/v1", "model": "synthetic"},
        [("PUT", "/address", {"base_url": "@/late"}), ("PATCH", "", {"position": 0}), ("DELETE", "", None)],
    ),
    "providers": (
        "providers",
        {"name": "Extern", "base_url": "https://provider.test/v1", "model": "synthetic"},
        [
            ("PATCH", "", {"enabled": True}),
            ("PUT", "/people/1", CONSENT),
            ("PATCH", "/people/1", {"by_itself": True}),
            ("POST", "/preview", {"question": "Wie warm ist es?"}),
            ("DELETE", "", None),
        ],
    ),
    "phones": ("phones", {}, [("DELETE", "", None)]),
    "devices": ("devices", {}, [("PATCH", "", {"name": "Falsch"}), ("DELETE", "", None)]),
}


@between
@pytest.mark.parametrize("kind", LISTS)
def test_what_an_open_page_still_asks_for_never_reaches_the_next_entry(
    home: Instance, service: StandIn, kind: str, between: Callable[[Instance], None]
) -> None:
    path, entry, late = LISTS[kind]
    route = f"/api/control/{path}"

    def at_the_service(body: dict[str, Any] | None) -> dict[str, Any] | None:
        address = f"http://127.0.0.1:{service.port}"
        return body and {
            name: value.replace("@", address) if isinstance(value, str) else value
            for name, value in body.items()
        }

    def add() -> int:
        if kind == "phones":
            pair(home.client, home.alex.id, "Neues Handy")
            return max(phone.id for phone in home.store.phones())
        if kind == "devices":
            return pair_body(home.store).id
        added = home.client.post(route, json=at_the_service(entry))
        assert added.status_code == 201, added.text
        return int(added.json()["id"])

    def shown() -> Any:
        return home.client.get(route).json()

    first = add()
    remove = at_the_service(SHOWN) if kind == "mcp_servers" else None
    assert home.client.request("DELETE", f"{route}/{first}", json=remove).status_code == 204
    between(home)
    second = add()
    assert second > first
    before = shown()
    service.seen.clear()
    for method, rest, body in late:
        answer = home.client.request(method, f"{route}/{first}{rest}", json=at_the_service(body))
        assert answer.status_code == 404, (method, rest, answer.text)
    assert shown() == before and service.seen == []
    # The page that knows the new entry can still change it.
    assert home.client.request("DELETE", f"{route}/{second}", json=remove).status_code == 204


def test_every_list_named_by_its_number_alone_is_counted(home: Instance) -> None:
    """In the count from the first start on, and none of them starts again in a restored copy."""
    counted = dict(home.store._db.execute("SELECT kind, highest FROM used_numbers").fetchall())
    assert set(counted) == set(row_ids.KINDS) and counted["providers"] == 0 and counted["people"] == 1
    with closing(sqlite3.connect(":memory:")) as copy:
        copy.row_factory = sqlite3.Row
        home.store._db.backup(copy)
        _bring_up_to_date(copy)
        with copy:
            _take_out(copy, time.time(), time.time())
        for kind in row_ids.KINDS:
            assert (row_ids.next_number(copy, kind) or 0) > 2**24, kind


def test_a_restored_copy_does_not_repeat_what_was_given_out_after_the_backup(home: Instance) -> None:
    with closing(sqlite3.connect(":memory:")) as copy:
        copy.row_factory = sqlite3.Row
        home.store._db.backup(copy)
        later = [home.store.add_person(name, "adult").id for name in ("Sara", "Mia", "Noah")]
        _bring_up_to_date(copy)
        with copy:
            _take_out(copy, time.time(), time.time())
        restored = row_ids.next_number(copy, "people")
        assert restored is not None and restored > max(later)
        assert restored < 2**53 // 1000  # JavaScript still reads it exactly, also after many restores.


def test_two_processes_never_get_the_same_number(tmp_path: Path) -> None:
    first, second = Store(tmp_path / "pebbo.db"), Store(tmp_path / "pebbo.db")
    given = [store.add_memory(None, "fact", TEXT).id for _ in range(5) for store in (first, second)]
    assert len(set(given)) == 10
    for number in given:
        second.delete_memory(number)
    assert first.add_memory(None, "fact", TEXT).id > max(given)
    first.close()
    second.close()


def test_a_new_pebbo_counts_from_one(tmp_path: Path) -> None:
    for _ in range(2):  # Opened again before anybody was added.
        store = Store(tmp_path / "pebbo.db")
        store.close()
    store = Store(tmp_path / "pebbo.db")
    assert [store.add_person(name, "adult").id for name in ("Alex", "Sara")] == [1, 2]
    store.close()
