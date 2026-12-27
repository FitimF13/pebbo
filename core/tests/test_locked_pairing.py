"""Pairing a body or another instance while another program keeps the database locked.

A step that cannot be stored changes nothing and hands nothing out. Once the database is free
again, also after a restart, the same step works, and every pairing exists once.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import pytest
from clients import local_client
from fastapi.testclient import TestClient
from loguru import logger
from test_devices import BOOT, IDS, OTHER_SECRET, SECRET
from test_instances import Network

from pebbo.app import create_app
from pebbo.instances.peers import Peers
from pebbo.store import Store, hash_of_token

HOME, OFFICE = "http://192.168.1.10:8100", "http://10.0.0.5:8100"
TABLES = ("body_pairings", "devices", "peer_invites", "peers", "handoff_people")


class Pebbo:
    """An instance in a file, which can be locked from outside and started again."""

    def __init__(self, folder: Path, name: str, address: str, network: Network) -> None:
        self.file = folder / name / "pebbo.sqlite3"
        self.file.parent.mkdir()
        self.name, self.address, self.network = name, address, network
        self.start()
        self.store.add_person("Alex", "owner")

    def start(self) -> None:
        self.store = Store(self.file)
        db, lock = self.store.extension("")
        with lock:
            db.execute("PRAGMA busy_timeout = 50")  # The core waits five seconds.
        self.peers = Peers(self.store, self.name, self.address, transport=self.network.send)
        app = create_app(store=self.store, peers=self.peers)
        self.client: TestClient = local_client(app, raise_server_exceptions=False)
        self.network.clients[self.address] = self.client

    def restart(self) -> None:
        self.store.close()
        self.start()

    def rows(self) -> dict[str, list[tuple[Any, ...]]]:
        with closing(sqlite3.connect(self.file)) as db:
            return {table: db.execute(f"SELECT * FROM {table}").fetchall() for table in TABLES}  # noqa: S608

    def sound(self) -> bool:
        with closing(sqlite3.connect(self.file)) as db:
            whole = db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            return whole and not db.execute("PRAGMA foreign_key_check").fetchall()

    @contextmanager
    def locked(self) -> Iterator[None]:
        with closing(sqlite3.connect(self.file, isolation_level=None, check_same_thread=False)) as other:
            other.execute("BEGIN IMMEDIATE")
            try:
                yield
            finally:
                other.execute("ROLLBACK")

    def body(self, secret: str = SECRET) -> Any:
        return self.client.post("/xiaozhi/ota/", json=BOOT, headers={**IDS, "Pairing-Secret": secret})

    def enter(self, code: str) -> Any:
        return self.client.post("/api/control/devices/pair", json={"code": code})

    def invite(self) -> Any:
        return self.client.post("/api/control/instances/invite")

    def connect(self, address: str, code: str) -> Any:
        return self.client.post("/api/control/instances/connect", json={"address": address, "code": code})


@pytest.fixture
def pebbos(tmp_path: Path) -> Iterator[tuple[Pebbo, Pebbo]]:
    network = Network()
    home, office = Pebbo(tmp_path, "Zuhause", HOME, network), Pebbo(tmp_path, "Office", OFFICE, network)
    yield home, office
    home.store.close()
    office.store.close()


@pytest.fixture
def log() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="TRACE", format="{message}")
    yield lines
    logger.remove(sink)


def refused(pebbo: Pebbo, step: Callable[[], Any]) -> str:
    """The answer to a step while the database is locked. It must leave everything as it was."""
    before = pebbo.rows()
    with pebbo.locked():
        answer = step()
    assert answer.status_code >= 500 and pebbo.rows() == before
    return str(answer.text)


@pytest.mark.parametrize("restart", [False, True])
def test_a_body_pairs_once_even_if_the_database_is_locked_at_every_step(
    pebbos: tuple[Pebbo, Pebbo], log: list[str], restart: bool
) -> None:
    home, _office = pebbos

    def goes_on() -> None:
        if restart:
            home.restart()

    assert "code" not in refused(home, home.body)
    goes_on()
    code = home.body().json()["activation"]["code"]

    assert code not in refused(home, lambda: home.enter(code))
    goes_on()
    assert home.enter(code).json()["status"] == "paired"

    # The token is made and stored in one step, so a body never holds one the core does not know.
    assert "token" not in refused(home, home.body)
    goes_on()
    token = home.body().json()["websocket"]["token"]

    home.restart()
    [device] = home.store.devices()
    assert device.token_hash == hash_of_token(token) and home.store.is_paired(device)
    assert home.rows()["body_pairings"] == [] and home.enter(code).status_code == 404
    assert home.sound() and not [line for line in log if token in line or code in line]


def test_a_body_that_is_paired_keeps_its_token_until_a_new_pairing_is_stored(
    pebbos: tuple[Pebbo, Pebbo],
) -> None:
    home, _office = pebbos
    home.enter(home.body().json()["activation"]["code"])
    token = home.body().json()["websocket"]["token"]
    [device] = home.store.devices()

    code = home.body(OTHER_SECRET).json()["activation"]["code"]
    refused(home, lambda: home.enter(code))
    home.restart()

    assert home.store.device_by_token(token) == device
    assert home.enter(code).status_code == 200 and home.store.device_by_token(token) is None
    assert len(home.store.devices()) == 1 and home.sound()


def both_ways(home: Pebbo, office: Pebbo) -> None:
    """Each knows the other once, and the tokens of the two sides belong together."""
    for own, other in ((home, office), (office, home)):
        own.restart()
        [peer] = own.peers.peers()
        assert (peer.name, peer.address) == (other.name, other.address) and own.sound()
        handoff = own.peers.prepare("Alex", "Synthetische Übergabe")
        assert own.peers.decide(handoff.id, approve=True).status == "sent"


@pytest.mark.parametrize("restart", [False, True])
def test_instances_pair_once_if_either_database_was_locked(
    pebbos: tuple[Pebbo, Pebbo], log: list[str], restart: bool
) -> None:
    home, office = pebbos
    assert "code" not in refused(home, home.invite)
    code = home.invite().json()["code"]

    # Locked where the code is entered: the other one is not even asked, so the code stays good.
    unchanged = home.rows()
    refused(office, lambda: office.connect(HOME, code))
    assert home.rows() == unchanged

    # Locked where the code was made: nobody is paired, and the code was not used up.
    with home.locked():
        answer = office.connect(HOME, code)
    assert answer.status_code == 400
    assert home.rows() == unchanged and office.peers.peers() == []

    if restart:
        office.restart()
        home.restart()  # A restart ends every open code, so the owner makes a new one.
        assert office.connect(HOME, code).status_code == 400
        code = home.invite().json()["code"]
    assert office.connect(HOME, code).status_code == 200
    both_ways(home, office)
    assert not [line for line in log if code in line]


def test_a_lock_in_the_middle_of_the_exchange_is_repaired_by_pairing_again(
    pebbos: tuple[Pebbo, Pebbo],
) -> None:
    """The one gap: the other instance has stored its half by then and cannot know what follows.

    What it keeps is an entry whose token nobody holds. The owner sees it and removes it.
    """
    home, office = pebbos
    code, send = home.invite().json()["code"], office.network.send
    locks = office.locked()

    def locked_meanwhile(url: str, body: dict[str, Any], token: str) -> dict[str, Any]:
        reply = send(url, body, token)
        locks.__enter__()
        return reply

    office.peers._transport = locked_meanwhile
    try:
        answer = office.connect(HOME, code)
    finally:
        locks.__exit__(None, None, None)
    assert answer.status_code >= 500 and "token" not in answer.text
    office.restart()
    home.restart()
    assert office.peers.peers() == []

    [left] = home.client.get("/api/control/instances").json()["peers"]
    assert home.client.delete(f"/api/control/instances/{left['id']}").status_code == 204
    assert office.connect(HOME, home.invite().json()["code"]).status_code == 200
    both_ways(home, office)
