"""Routines on the phone: who sees and manages which, and what a decision counts for.

Everything is synthetic. The phones talk to the real app routes from the home network.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from clients import local_client
from fastapi.testclient import TestClient
from test_routine_versions import drop, put, sql, stored

from pebbo import phones
from pebbo.app import create_app
from pebbo.routines.storage import SAYING, RoutineBook, RoutineStatus, routine_book
from pebbo.store import Person, Store

Shown = dict[str, Any]


class Home:
    def __init__(self, store: Store) -> None:
        app = create_app(store=store)
        self.store = store
        self.control = local_client(app)
        self.network = TestClient(app, client=("192.168.1.40", 50000))

    def phone(self, person: Person) -> Phone:
        pairing = self.control.post("/api/control/phones/pairings", json={"person_id": person.id}).json()
        reply = self.network.post("/api/app/pair", json={"code": pairing["code"], "name": "Testhandy"})
        phone = Phone(self, {"Authorization": f"Bearer {reply.json()['token']}"}, reply.json()["phone"]["id"])
        assert phone.get("/me").status_code == 200
        return phone


class Phone:
    def __init__(self, home: Home, headers: dict[str, str], number: int) -> None:
        self.home, self.headers, self.id = home, headers, number

    def get(self, path: str) -> Any:
        return self.home.network.get(f"/api/app{path}", headers=self.headers)

    def routines(self) -> list[Shown]:
        answer = self.get("/routines")
        assert answer.status_code == 200, answer.text
        listed: list[Shown] = answer.json()
        return listed

    def decide(self, shown: Shown, action: str) -> Any:
        url = f"/api/app/routines/{shown['id']}"
        if action == "delete":
            return self.home.network.request(
                "DELETE", url, params={"version": shown["version"]}, headers=self.headers
            )
        body = {"status": "paused" if action == "pause" else "active", "version": shown["version"]}
        return self.home.network.post(f"{url}/status", json=body, headers=self.headers)


@pytest.fixture
def store() -> Iterator[Store]:
    store = Store(":memory:")
    yield store
    store.close()


@pytest.fixture
def home(store: Store, monkeypatch: pytest.MonkeyPatch) -> Home:
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])
    return Home(store)


@pytest.fixture
def sara(store: Store) -> Person:
    return store.add_person("Sara", "owner")


@pytest.fixture
def mia(store: Store) -> Person:
    return store.add_person("Mia", "child")


def test_people_manage_their_own_routines_and_the_owner_all(home: Home, sara: Person, mia: Person) -> None:
    put(home.store, sara, "active", "Kaffee")
    put(home.store, mia, "active", "Hausaufgaben")
    child, owner = home.phone(mia), home.phone(sara)

    [own] = child.routines()
    assert (own["name"], own["person"]["name"], own["status"]) == ("Hausaufgaben", "Mia", "active")
    assert "07:00" in own["description"]
    assert [entry["name"] for entry in owner.routines()] == ["Kaffee", "Hausaufgaben"]

    foreign = owner.routines()[0]
    for action in ("pause", "delete"):
        assert child.decide(foreign, action).status_code == 404
    assert child.decide(own, "pause").json()["status"] == "paused"
    [paused] = child.routines()
    assert paused["resume"] == "allowed"
    assert child.decide(paused, "resume").json()["status"] == "active"
    assert owner.decide(owner.routines()[1], "delete").status_code == 204
    assert stored(home.store) == [("Kaffee", "active", None)]


def test_a_draft_nobody_agreed_to_is_not_listed_and_a_waiting_one_only_deleted(
    home: Home, sara: Person, mia: Person
) -> None:
    waiting = put(home.store, mia, "draft", needs_owner=True)
    draft = put(home.store, mia, "draft", "Entwurf")
    sql(home.store, "UPDATE routines SET confirmed_at = NULL WHERE id = ?", draft.id)
    owner = home.phone(sara)

    [shown] = owner.routines()
    assert (shown["id"], shown["status"]) == (waiting.id, "waiting")
    # An approval needs the control centre or the conversation the routine was taught in.
    assert owner.decide(shown, "resume").status_code == 403
    assert owner.decide(shown, "pause").status_code == 403
    assert owner.decide(shown, "delete").status_code == 204


def test_resuming_what_needs_the_owner(home: Home, sara: Person, mia: Person) -> None:
    routine = put(home.store, mia, "paused", needs_owner=True)
    child, owner = home.phone(mia), home.phone(sara)

    # Without an approval that holds, only the control centre can help.
    assert [phone.routines()[0]["resume"] for phone in (child, owner)] == ["approval", "approval"]
    assert owner.decide(owner.routines()[0], "resume").status_code == 403

    sql(home.store, "UPDATE routines SET approved_by = ? WHERE id = ?", sara.id, routine.id)
    assert child.routines()[0]["resume"] == "owner"
    assert child.decide(child.routines()[0], "resume").status_code == 403
    assert stored(home.store) == [("Alt", "paused", sara.id)]
    assert owner.routines()[0]["resume"] == "allowed"
    assert owner.decide(owner.routines()[0], "resume").json()["status"] == "active"
    # Pausing is always possible for whoever taught it.
    assert child.decide(child.routines()[0], "pause").json()["status"] == "paused"


@pytest.mark.parametrize("action", ["pause", "delete"])
def test_a_decision_counts_only_for_what_the_phone_showed(home: Home, mia: Person, action: str) -> None:
    first = put(home.store, mia, "active")
    phone = home.phone(mia)
    [old] = phone.routines()
    drop(home.store, first.id)
    assert phone.decide(old, action).status_code == 404
    assert put(home.store, mia, "active", "Neu").id == first.id, "SQLite gives the number out again"

    assert phone.decide(old, action).status_code == 409
    assert phone.decide({"id": first.id, "version": ""}, action).status_code == 409
    assert stored(home.store) == [("Neu", "active", None)]


@pytest.mark.parametrize("action", ["pause", "resume", "delete"])
@pytest.mark.parametrize("ends", ["the pairing", "the role"])
def test_what_ends_after_the_check_still_stops_the_decision(
    home: Home, sara: Person, mia: Person, monkeypatch: pytest.MonkeyPatch, action: str, ends: str
) -> None:
    status: RoutineStatus = "paused" if action == "resume" else "active"
    put(home.store, mia, status)
    phone = home.phone(sara)
    [shown] = phone.routines()

    def last_moment(change: Callable[..., Any]) -> Callable[..., Any]:
        def late(book: RoutineBook, *args: Any) -> Any:
            if ends == "the pairing":
                home.store.remove_phone(phone.id)
            else:
                sql(home.store, "UPDATE people SET role = 'adult' WHERE id = ?", sara.id)
            return change(book, *args)

        return late

    name = "delete" if action == "delete" else "set_status"
    monkeypatch.setattr(RoutineBook, name, last_moment(getattr(RoutineBook, name)))

    assert phone.decide(shown, action).status_code == (401 if ends == "the pairing" else 409)
    assert stored(home.store) == [("Alt", status, None)]


def test_the_last_run_is_the_newest_that_was_no_trial(home: Home, mia: Person) -> None:
    routine = put(home.store, mia, "active")
    phone, book = home.phone(mia), routine_book(home.store)
    assert phone.routines()[0]["last_run"] is None

    book.record_run(routine, "07:00", [], [], "done", started_at=1000.0)
    book.record_run(routine, "07:00", [], [], "skipped", started_at=2000.0)
    book.record_run(routine, "Probelauf", [], [], "test", started_at=3000.0, dry_run=True)

    assert phone.routines()[0]["last_run"] == {"started_at": 2000.0, "result": "skipped"}


def test_a_last_run_that_is_still_speaking_has_not_failed(home: Home, mia: Person) -> None:
    routine = put(home.store, mia, "active")
    phone, book = home.phone(mia), routine_book(home.store)
    said: Shown = {"kind": "announce", "ok": False, "outcome": SAYING}

    run = book.record_run(routine, "07:00", [], [said], "done", started_at=1000.0)
    assert phone.routines()[0]["last_run"] == {"started_at": 1000.0, "result": "done"}
    assert book.runs(routine.id)[0].result == "done"

    said["outcome"] = "device_offline"
    assert run is not None
    book.fill_in(run)
    assert phone.routines()[0]["last_run"] == {"started_at": 1000.0, "result": "failed"}


def test_without_a_pairing_there_are_no_routines(home: Home, mia: Person) -> None:
    put(home.store, mia, "active")
    phone = home.phone(mia)
    [shown] = phone.routines()
    home.store.remove_phone(phone.id)
    assert phone.get("/routines").status_code == 401
    assert phone.decide(shown, "delete").status_code == 401
    assert home.network.get("/api/app/routines").status_code == 401
    assert len(stored(home.store)) == 1


def test_the_phone_learns_what_this_pebbo_is_called(
    home: Home, mia: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    phone = home.phone(mia)
    assert phone.get("/me").json()["instance"] == "Zuhause"
    monkeypatch.setenv("PEBBO_INSTANCE_NAME", "Büro")
    assert phone.get("/me").json()["instance"] == "Büro"


def test_an_app_from_before_the_outbox_acknowledges_nothing(home: Home, mia: Person) -> None:
    """It names a time instead of entries, so nobody knows which ones its person saw."""
    phone = home.phone(mia)
    answer = home.network.post(
        "/api/app/notifications/ack", json={"until": 4_000_000_000.0}, headers=phone.headers
    )
    assert answer.status_code == 422


@pytest.mark.parametrize("action", ["pause", "delete"])
def test_an_open_page_stays_good_when_the_owner_changes_the_language(
    home: Home, mia: Person, action: str
) -> None:
    put(home.store, mia, "active", "Hausaufgaben")
    phone = home.phone(mia)
    [german] = phone.routines()
    home.store.language = "en"
    [english] = phone.routines()
    assert english["description"] != german["description"] and english["version"] == german["version"]
    assert phone.decide(german, action).is_success
