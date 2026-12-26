"""Lists on the phone: everyone sees and changes only their own, at home and over the relay alike.

Everything is synthetic. The phones talk to the real app routes.
"""

import asyncio
import json
from collections.abc import Iterator
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from clients import local_client
from fastapi.testclient import TestClient
from starlette.types import ASGIApp

from pebbo import phones
from pebbo.app import create_app
from pebbo.lists import EntryKind, entry_book
from pebbo.remote.link import RelayLink
from pebbo.remote.session import Method, Request
from pebbo.store import Person, Store

Answer = tuple[int, Any]


class Phone:
    """One paired phone. ``away`` sends the same requests through the gate of the relay."""

    def __init__(self, store: Store, person: Person, away: bool) -> None:
        links: list[RelayLink] = []
        with pytest.MonkeyPatch.context() as patch:
            serve = RelayLink.serve

            def served(link: RelayLink, phone_api: ASGIApp) -> None:
                links.append(link)
                serve(link, phone_api)

            patch.setattr(RelayLink, "serve", served)
            app = create_app(store=store)
        self.network = TestClient(app, client=("192.168.1.40", 50000))
        control = local_client(app)
        code = control.post("/api/control/phones/pairings", json={"person_id": person.id}).json()["code"]
        paired = self.network.post("/api/app/pair", json={"code": code, "name": "Testhandy"}).json()
        self.token, self.id, self.away = paired["token"], paired["phone"]["id"], away
        gate = links[0]._gate
        assert gate is not None
        self.gate = gate  # What phones away from home reach, with nothing in between.
        assert self.ask("GET", "/me")[0] == 200

    def ask(self, method: Method, path: str, body: Any = None) -> Answer:
        path = f"/api/app{path}"
        content = None if body is None else json.dumps(body)
        if self.away:
            request = Request(number=1, method=method, path=path, body=content)
            status, answer = asyncio.run(self.gate.carry_out(self.token, request))
            return status, json.loads(answer) if answer else None
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        reply = self.network.request(method, path, content=content, headers=headers)
        return reply.status_code, reply.json() if reply.content else None

    def lists(self) -> list[dict[str, Any]]:
        status, answer = self.ask("GET", "/lists")
        assert status == 200, answer
        shown: list[dict[str, Any]] = answer
        return shown


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Store]:
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])
    with closing(Store(tmp_path / "home.db")) as home:
        yield home


@pytest.fixture
def sara(store: Store) -> Person:
    return store.add_person("Sara", "owner")


@pytest.fixture
def tom(store: Store) -> Person:
    return store.add_person("Tom", "adult")


@pytest.fixture(params=[False, True], ids=["at home", "over the relay"])
def away(request: pytest.FixtureRequest) -> bool:
    return bool(request.param)


def put(store: Store, person: Person, text: str, name: str = "", kind: EntryKind = "list") -> int:
    [entry], _known = entry_book(store).add(person, kind, name, [text], source="voice", origin="", pairing="")
    return entry.id


def test_see_tick_off_change_and_remove(store: Store, tom: Person, away: bool) -> None:
    milk = put(store, tom, "Milch", "Einkauf")
    put(store, tom, "Steuern machen", kind="task")
    phone = Phone(store, tom, away)

    first, second = phone.lists()
    assert (first["id"], first["kind"], first["list"], first["text"]) == (milk, "list", "Einkauf", "Milch")
    assert (first["due"], first["done"], first["source"]) == (None, False, "voice")
    assert (second["kind"], second["list"]) == ("task", "")

    status, ticked = phone.ask("PUT", f"/lists/{milk}", {"version": first["version"], "done": True})
    assert status == 200 and ticked["done"] and ticked["text"] == "Milch"
    status, changed = phone.ask(
        "PUT", f"/lists/{milk}", {"version": ticked["version"], "text": " Hafermilch ", "due": "2027-01-15"}
    )
    assert status == 200 and changed["done"]
    assert (changed["text"], changed["due"]) == ("Hafermilch", "2027-01-15")
    assert phone.lists()[0] == changed
    status, changed = phone.ask(
        "PUT", f"/lists/{milk}", {"version": changed["version"], "due": None, "done": False}
    )
    assert status == 200 and (changed["due"], changed["done"]) == (None, False)

    assert phone.ask("DELETE", f"/lists/{milk}", {"version": changed["version"]}) == (204, None)
    assert [entry["text"] for entry in phone.lists()] == ["Steuern machen"]


def test_what_changed_since_it_was_shown_stays_as_it_is(store: Store, tom: Person, away: bool) -> None:
    milk = put(store, tom, "Milch", "Einkauf")
    phone = Phone(store, tom, away)
    [shown] = phone.lists()
    [entry] = entry_book(store).entries(tom.id)
    entry_book(store).change(tom, entry, text="Hafermilch", origin="", pairing="")

    tries: list[tuple[Method, dict[str, Any]]]
    tries = [("PUT", {"text": "Vollmilch"}), ("PUT", {"done": True}), ("DELETE", {})]
    for method, more in tries:
        status, answer = phone.ask(method, f"/lists/{milk}", {"version": shown["version"], **more})
        assert status == 409 and "geändert" in answer["detail"]
    [now] = phone.lists()
    assert (now["text"], now["done"]) == ("Hafermilch", False)

    entry_book(store).remove(tom, entry_book(store).entries(tom.id)[0], origin="", pairing="")
    assert phone.ask("PUT", f"/lists/{milk}", {"version": now["version"], "done": True})[0] == 404


def test_nobody_reaches_the_lists_of_somebody_else(
    store: Store, sara: Person, tom: Person, away: bool
) -> None:
    """Not even the owner. The answer is the one for an entry that does not exist."""
    gift = put(store, tom, "Geschenk für Sara", "Geheim")
    version = entry_book(store).entries(tom.id)[0].version
    phone = Phone(store, sara, away)

    assert phone.lists() == []
    methods: tuple[Method, ...] = ("PUT", "DELETE")
    for method in methods:
        there = phone.ask(method, f"/lists/{gift}", {"version": version})
        assert there == phone.ask(method, f"/lists/{gift + 100}", {"version": version})
        assert there[0] == 404
    assert [entry.version for entry in entry_book(store).entries(tom.id)] == [version]


def test_an_ended_pairing_changes_nothing(
    store: Store, tom: Person, away: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    milk = put(store, tom, "Milch")
    phone = Phone(store, tom, away)
    [shown] = phone.lists()
    book, read = entry_book(store), entry_book(store).entry

    def removed_right_after(person_id: int, entry_id: int) -> Any:
        found = read(person_id, entry_id)
        store.remove_phone(phone.id)
        return found

    monkeypatch.setattr(book, "entry", removed_right_after)
    assert phone.ask("PUT", f"/lists/{milk}", {"version": shown["version"], "done": True})[0] == 401
    assert phone.ask("DELETE", f"/lists/{milk}", {"version": shown["version"]})[0] == 401
    assert phone.ask("GET", "/lists")[0] == 401
    assert [entry.done for entry in book.entries(tom.id)] == [False]


@pytest.mark.parametrize("wrong", [{"text": "  "}, {"text": "x" * 301}, {"due": "morgen"}, {"version": None}])
def test_what_is_no_entry_is_refused(store: Store, tom: Person, away: bool, wrong: dict[str, Any]) -> None:
    milk = put(store, tom, "Milch")
    phone = Phone(store, tom, away)
    [shown] = phone.lists()
    assert phone.ask("PUT", f"/lists/{milk}", {"version": shown["version"], **wrong})[0] == 422
    assert phone.lists() == [shown]


def test_the_control_centre_shows_no_lists(store: Store, tom: Person) -> None:
    """The owner manages people there and learns nothing of what they noted."""
    put(store, tom, "Geschenk für Sara", "Geheim")
    control = local_client(create_app(store=store))
    for path in ("/api/control/lists", "/api/control/people", "/api/control/memories"):
        assert "Geschenk" not in control.get(path, params={"person_id": tom.id}).text


def test_a_change_on_the_phone_keeps_where_and_when_it_was_asked_for(store: Store, tom: Person) -> None:
    milk = put(store, tom, "Milch")
    [before] = entry_book(store).entries(tom.id)
    phone = Phone(store, tom, away=False)
    phone.ask("PUT", f"/lists/{milk}", {"version": before.version, "due": date(2027, 1, 15).isoformat()})
    [after] = entry_book(store).entries(tom.id)
    assert (after.source, after.created_at, after.due_on) == ("voice", before.created_at, date(2027, 1, 15))
