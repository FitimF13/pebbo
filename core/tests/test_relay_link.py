"""The core's side of the relay: the switch, the connection, who may come, and the identity.

A real core and a real relay on this computer's loopback address, with made-up people and phones.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest
from clients import local_client
from relay_home import Household, admit, relay_server, run, running, until
from relay_phone import SyntheticPhone
from websockets.asyncio.server import ServerConnection, serve

from pebbo import identity, netguard, phones, vault
from pebbo.app import create_app
from pebbo.phones import token_hash
from pebbo.remote import link as links
from pebbo.remote import storage
from pebbo.remote.channel import PhoneChannel
from pebbo.remote.link import RelayLink
from pebbo.remote.storage import RelayBook, relay_address

RELAY = "wss://relay.example.org"
OTHER = "wss://other.example.org"


@pytest.fixture
def home(tmp_path: Path) -> Household:
    return Household(tmp_path)


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(RelayLink.__init__, "__kwdefaults__", {"delays": (0.05, 0.2)})
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def switch(client: httpx.AsyncClient, address: str, enabled: bool = True) -> Any:
    """Change the relay like someone who sees what is stored now."""
    shown = (await client.get("/api/control/relay")).json()["address"]
    change = {"shown": shown, "address": address, "enabled": enabled}
    return await client.put("/api/control/relay", json=change)


# The address -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("wss://relay.example.org", RELAY),
        ("  wss://Relay.Example.org:443/ ", RELAY),
        ("wss://relay.example.org:8443", "wss://relay.example.org:8443"),
        ("wss://100.64.0.7:8443", "wss://100.64.0.7:8443"),
        ("wss://[fd00::7]:8443", "wss://[fd00::7]:8443"),
        ("ws://127.0.0.1:8443", "ws://127.0.0.1:8443"),
    ],
)
def test_an_address_is_a_scheme_a_host_and_a_port(typed: str, stored: str) -> None:
    assert relay_address(typed) == stored


@pytest.mark.parametrize(
    "typed",
    [
        "ws://relay.example.org",
        "ws://192.168.1.4:8443",
        "https://relay.example.org",
        "relay.example.org",
        "wss://user:secret@relay.example.org",
        "wss://relay.example.org/v1/core",
        "wss://relay.example.org?x=1",
        "wss://relay.example.org#x",
        "wss://relay\\.example.org",
        "wss://relay.example.org:0",
        "wss://relay.example.org:99999",
        "wss://2130706433",
        "wss://0x7f.1",
        "wss://",
    ],
)
def test_nothing_else_is_an_address(typed: str) -> None:
    with pytest.raises(ValueError) as refused:
        relay_address(typed)
    assert "secret" not in str(refused.value)


# What is stored ----------------------------------------------------------------------------------


def test_another_address_gets_another_route_and_key(home: Household) -> None:
    book = RelayBook(home.store)
    assert book.setting() is None
    book.save(RELAY, False, shown="")
    first = book.setting()
    assert first is not None and not first.enabled
    assert re.fullmatch(r"[A-Za-z0-9_-]{22}:[0-9a-f]{64}", first.admission)
    book.save(RELAY + "/", True, shown=RELAY)
    same = book.setting()
    assert same is not None and same.enabled and (same.route, same.key) == (first.route, first.key)
    book.save(OTHER, True, shown=RELAY)
    other = book.setting()
    assert other is not None and other.route != first.route and other.key != first.key
    book.save("", False, shown=OTHER)
    assert book.setting() is None


def test_a_relay_whose_key_cannot_be_read_can_be_switched_off(
    home: Household, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = RelayBook(home.store)
    book.save(RELAY, True, shown="")
    before = book.setting()
    assert before is not None

    def unusable(*_: object) -> tuple[str, bool]:
        return "", True

    with monkeypatch.context() as patch:
        patch.setattr(type(home.store.vault), "read", unusable)
        book.save(RELAY, False, shown=RELAY)
    # With the key back, it is off and still the same place at the relay.
    after = book.setting()
    assert after is not None and not after.enabled
    assert (after.route, after.key) == (before.route, before.key)


def test_the_key_is_stored_encrypted_and_never_shown(home: Household) -> None:
    book = RelayBook(home.store)
    book.save(RELAY, True, shown="")
    setting = book.setting()
    assert setting is not None and len(setting.key) == 43 and setting.key not in repr(setting)
    assert home.store.path is not None
    with sqlite3.connect(home.store.path) as db:
        [(stored,)] = db.execute("SELECT key FROM relay").fetchall()
    assert vault.is_sealed(stored)
    shown = local_client(create_app(store=home.store)).get("/api/control/relay").text
    assert setting.key not in shown and setting.admission in shown


@pytest.mark.parametrize("address", [RELAY, ""])
def test_a_change_holds_only_for_the_address_that_was_shown(home: Household, address: str) -> None:
    home.give_identity()
    client = local_client(create_app(store=home.store))
    book = RelayBook(home.store)
    for shown, new in (("", RELAY), (RELAY, OTHER)):
        change = {"shown": shown, "address": new, "enabled": False}
        assert client.put("/api/control/relay", json=change).status_code == 200
    # Another window still shows the first address.
    change = {"shown": RELAY, "address": address, "enabled": address != ""}
    refused = client.put("/api/control/relay", json=change)
    assert refused.status_code == 409 and "inzwischen" in refused.json()["detail"]
    setting = book.setting()
    assert setting is not None and (setting.address, setting.enabled) == (OTHER, False)


def test_a_change_in_the_same_moment_does_not_switch_on_what_nobody_saw(
    home: Household, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.give_identity()
    client = local_client(create_app(store=home.store))
    book = RelayBook(home.store)
    change = {"shown": "", "address": RELAY, "enabled": False}
    assert client.put("/api/control/relay", json=change).status_code == 200
    check = storage.relay_address

    def meanwhile(address: str) -> str:
        with book._lock, book._db:
            book._db.execute("UPDATE relay SET address = ?", (OTHER,))
        return check(address)

    monkeypatch.setattr(storage, "relay_address", meanwhile)
    change = {"shown": RELAY, "address": RELAY, "enabled": True}
    assert client.put("/api/control/relay", json=change).status_code == 409
    setting = book.setting()
    assert setting is not None and (setting.address, setting.enabled) == (OTHER, False)


def test_what_admits_a_phone_belongs_to_its_pairing_and_to_this_relay(home: Household) -> None:
    book = RelayBook(home.store)
    _, one = home.phone()
    _, two = home.phone()
    assert book.access(token_hash(one)) is None
    book.save(RELAY, False, shown="")
    assert book.access(token_hash(one)) is None, "Not while it is off"
    book.save(RELAY, True, shown=RELAY)
    first, second = book.access(token_hash(one)), book.access(token_hash(two))
    assert first is not None and second is not None and first.access != second.access
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", first.access) and first.access not in repr(first)
    assert first == book.access(token_hash(one))
    setting = book.setting()
    assert setting is not None
    assert book.phones(setting) == sorted(
        hashlib.sha256(each.access.encode()).hexdigest() for each in (first, second)
    )
    book.save(OTHER, True, shown=RELAY)
    moved = book.access(token_hash(one))
    assert moved is not None and moved.access != first.access


def test_a_phone_that_never_used_its_token_is_not_named(home: Household) -> None:
    book = RelayBook(home.store)
    book.save(RELAY, True, shown="")
    setting = book.setting()
    assert setting is not None
    home.store.create_phone_pairing(home.owner.id, "code", 9e12)
    home.store.redeem_phone_pairing("code", "Neu", "hash", 5)
    assert book.phones(setting) == []
    for number in range(storage.MAX_PHONES + 1):
        home.phone(name=f"Handy {number}")
    assert len(book.phones(setting)) == storage.MAX_PHONES


# The identity ------------------------------------------------------------------------------------


def test_the_button_creates_a_missing_identity_and_the_qr_code_shows_it(home: Household) -> None:
    client = local_client(create_app(store=home.store))
    pairing = {"person_id": home.owner.id}
    assert client.post("/api/control/phones/pairings", json=pairing).json()["identity"] is None
    assert client.get("/api/control/relay").json() == {
        "enabled": False,
        "address": "",
        "state": "off",
        "admission": "",
        "identity": "missing",
    }
    refused = client.put("/api/control/relay", json={"shown": "", "address": RELAY, "enabled": True})
    assert refused.status_code == 409 and "Identität" in refused.json()["detail"]
    assert client.get("/api/control/relay").json()["address"] == ""

    assert client.post("/api/control/relay/identity").json()["identity"] == "ready"
    assert home.store.path is not None
    fingerprint = identity.load(home.store.path).fingerprint
    assert client.post("/api/control/phones/pairings", json=pairing).json()["identity"] == fingerprint

    assert client.post("/api/control/relay/identity").status_code == 409
    assert identity.load(home.store.path).fingerprint == fingerprint


def test_a_damaged_identity_is_never_replaced_there(home: Household) -> None:
    home.give_identity()
    assert home.store.path is not None
    file = identity.default_directory(home.store.path.parent) / identity.IDENTITY_FILE
    file.write_bytes(b"damaged")
    client = local_client(create_app(store=home.store))
    assert client.get("/api/control/relay").json()["identity"] == "damaged"
    assert client.post("/api/control/relay/identity").status_code == 409
    assert file.read_bytes() == b"damaged"
    pairing = client.post("/api/control/phones/pairings", json={"person_id": home.owner.id})
    assert pairing.json()["identity"] is None


def test_an_identity_that_appears_in_between_stays(home: Household, monkeypatch: pytest.MonkeyPatch) -> None:
    there: list[str] = []
    request = identity.request_change

    def slow(database: Path, now: float | None = None) -> identity.Change:
        there.append(home.give_identity())
        monkeypatch.setattr(identity, "request_change", request)
        return request(database, now)

    client = local_client(create_app(store=home.store))
    give = home.give_identity
    monkeypatch.setattr(
        home, "give_identity", lambda: (monkeypatch.setattr(identity, "request_change", request), give())[1]
    )
    monkeypatch.setattr(identity, "request_change", slow)
    assert client.post("/api/control/relay/identity").status_code == 409
    assert home.store.path is not None
    assert identity.load(home.store.path).fingerprint == there[0]


# The connection ----------------------------------------------------------------------------------


def test_nothing_connects_until_it_is_switched_on(home: Household, monkeypatch: pytest.MonkeyPatch) -> None:
    home.give_identity()
    tried: list[str] = []
    monkeypatch.setattr(links, "_Connect", lambda uri, **_more: tried.append(uri))

    async def test() -> None:
        async with running(create_app(store=home.store)) as client:
            assert (await switch(client, RELAY, enabled=False)).json()["state"] == "off"
            await asyncio.sleep(0.2)
            assert (await client.get("/api/control/relay")).json()["state"] == "off"

    run(test)
    assert tried == [] and "relay.example.org" not in netguard._allowed_hosts


def test_the_host_is_open_only_while_it_is_on(home: Household) -> None:
    home.give_identity()

    async def test() -> None:
        async with running(create_app(store=home.store)) as client:
            await switch(client, RELAY)
            await until(lambda: "relay.example.org" in netguard._allowed_hosts)
            await switch(client, "wss://other.example.org")
            await until(lambda: "other.example.org" in netguard._allowed_hosts)
            assert "relay.example.org" not in netguard._allowed_hosts
            await switch(client, "wss://other.example.org", enabled=False)
            assert "other.example.org" not in netguard._allowed_hosts
            await switch(client, RELAY)
            await until(lambda: "relay.example.org" in netguard._allowed_hosts)
        assert "relay.example.org" not in netguard._allowed_hosts

    run(test)


def test_a_host_that_something_else_needs_as_well_stays_open(home: Household) -> None:
    home.give_identity()

    async def test() -> None:
        async with running(create_app(store=home.store)) as client:
            await switch(client, RELAY)
            await until(lambda: "relay.example.org" in netguard._allowed_hosts)
            home.store.public_hosts.update("calendars", {"relay.example.org"})
            await switch(client, RELAY, enabled=False)
            assert "relay.example.org" in netguard._allowed_hosts
            await switch(client, RELAY)
            home.store.public_hosts.update("calendars", set())
            assert "relay.example.org" in netguard._allowed_hosts
            await switch(client, RELAY, enabled=False)
            assert "relay.example.org" not in netguard._allowed_hosts

    run(test)


def test_the_core_names_its_phones_and_a_removed_one_is_gone_at_once(home: Household) -> None:
    home.give_identity()
    first, token = home.phone()

    async def test() -> None:
        async with relay_server() as (relay, port), running(create_app(store=home.store)) as client:
            address = f"ws://127.0.0.1:{port}"
            admission = (await switch(client, address)).json()["admission"]

            async def state() -> str:
                return str((await client.get("/api/control/relay")).json()["state"])

            async with asyncio.timeout(5):
                while await state() != "refused":
                    await asyncio.sleep(0.02)
            admit(relay, admission)
            async with asyncio.timeout(5):
                while await state() != "connected":
                    await asyncio.sleep(0.02)
            route = admission.partition(":")[0]
            await until(lambda: len(relay._cores[route].phones) == 1)

            access = (await client.get("/api/app/relay", headers=bearer(token))).json()
            assert access["address"] == address and access["route"] == route
            assert hashlib.sha256(access["access"].encode()).hexdigest() in relay._cores[route].phones

            home.phone()
            await until(lambda: len(relay._cores[route].phones) == 2)
            await client.delete(f"/api/control/phones/{first.id}")
            await until(lambda: len(relay._cores[route].phones) == 1)
            assert (await client.get("/api/app/relay", headers=bearer(token))).status_code == 401

            assert (await switch(client, address, enabled=False)).json()["state"] == "off"
            await until(lambda: not relay._cores)

    run(test)


def test_removing_a_person_removes_their_phones_there_too(home: Household) -> None:
    home.give_identity()
    sara = home.store.add_person("Sara", "adult")
    home.phone(sara.id)

    async def test() -> None:
        async with relay_server() as (relay, port), running(create_app(store=home.store)) as client:
            admit(relay, (await switch(client, f"ws://127.0.0.1:{port}")).json()["admission"])
            await until(lambda: relay._cores and next(iter(relay._cores.values())).phones)
            await client.delete(f"/api/control/people/{sara.id}")
            await until(lambda: not next(iter(relay._cores.values())).phones)

    run(test)


def test_it_comes_back_after_the_relay_was_away_and_after_a_restart(home: Household) -> None:
    home.give_identity()

    async def test() -> None:
        async with running(create_app(store=home.store)) as client:
            async with relay_server() as (relay, port):
                admission = (await switch(client, f"ws://127.0.0.1:{port}")).json()["admission"]
                admit(relay, admission)
                await until(lambda: relay._cores)
            async with asyncio.timeout(5):
                while (await client.get("/api/control/relay")).json()["state"] != "unreachable":
                    await asyncio.sleep(0.02)
            async with relay_server(port=port) as (relay, _):
                admit(relay, admission)
                await until(lambda: relay._cores)
        async with relay_server(port=port) as (relay, _):
            admit(relay, admission)
            async with running(create_app(store=home.store)):
                await until(lambda: relay._cores)
            await until(lambda: not relay._cores)

    run(test)


@pytest.mark.parametrize("how", ["off", "elsewhere", "stop"])
def test_whoever_comes_while_it_ends_is_not_let_in(
    home: Household, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    home.give_identity()
    _, token = home.phone()
    came = 0

    async def test() -> None:
        controls: list[ServerConnection] = []
        opened = asyncio.Event()
        link = RelayLink(home.store)
        link.serve(lambda *_args: asyncio.sleep(0))

        async def relay(socket: ServerConnection) -> None:
            """A stand-in that has one phone at first and more of them once the core wants to end."""
            nonlocal came
            await socket.recv()
            await socket.send('{"v":1,"ready":true}')
            assert socket.request is not None
            if socket.request.path == "/v1/core":
                controls.append(socket)
                await socket.send('{"open":"first"}')
            else:
                came += 1
                phone = SyntheticPhone(home.fingerprint)
                await socket.send(phone.hello)
                phone.accept((await socket.recv(decode=False))[1:])
                found = link.book.access(token_hash(token))
                assert found is not None
                await socket.send(phone.open(token, found.access))
                assert phone.read((await socket.recv(decode=False))[1:]) == {"type": "opened"}
                opened.set()
            await socket.wait_closed()

        async def dawdle(*_args: Any) -> None:
            try:
                await asyncio.Event().wait()
            finally:
                for _ in range(3):
                    await controls[0].send('{"open":"later"}')
                await (await controls[0].ping())
                await asyncio.sleep(0.1)

        monkeypatch.setattr(PhoneChannel, "_last_word", dawdle)
        monkeypatch.setattr(links, "_LAST_WORD_SECONDS", 0.05)
        async with serve(relay, "127.0.0.1", 0) as server:
            address = f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
            link.book.save(address, True, shown="")
            await link.start()
            await opened.wait()
            if how == "stop":
                await link.stop()
            else:
                new = address if how == "off" else "ws://127.0.0.1:1"
                link.book.save(new, how == "elsewhere", shown=address)
                await link.apply()
            assert not link._channels
            await asyncio.sleep(0.1)
            assert came == 1 and not link._channels
            await link.stop()

    run(test)


def test_a_redirect_is_not_followed(home: Household) -> None:
    home.give_identity()
    asked: list[str] = []

    async def elsewhere(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        asked.append((await reader.readuntil(b"\r\n\r\n")).split()[1].decode())
        writer.write(b"HTTP/1.1 302 Found\r\nLocation: /elsewhere\r\nContent-Length: 0\r\n\r\n")
        writer.close()

    async def test() -> None:
        server = await asyncio.start_server(elsewhere, "127.0.0.1", 0)
        async with server, running(create_app(store=home.store)) as client:
            await switch(client, f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}")
            await until(lambda: len(asked) >= 2)

    run(test)
    assert set(asked) == {"/v1/core"}


def test_the_key_and_the_accesses_are_in_no_log(home: Household, caplog: pytest.LogCaptureFixture) -> None:
    from loguru import logger

    home.give_identity()
    _, token = home.phone()
    lines: list[str] = []
    sink = logger.add(lines.append, level="TRACE")
    caplog.set_level(logging.DEBUG)

    async def test() -> None:
        async with relay_server() as (relay, port), running(create_app(store=home.store)) as client:
            admit(relay, (await switch(client, f"ws://127.0.0.1:{port}")).json()["admission"])
            await until(lambda: relay._cores and next(iter(relay._cores.values())).phones)

    try:
        run(test)
    finally:
        logger.remove(sink)
    book = RelayBook(home.store)
    setting, access = book.setting(), book.access(token_hash(token))
    assert setting is not None and access is not None
    text = caplog.text + "".join(lines)
    assert "Relay: connected" in text
    for secret in (setting.key, setting.route, access.access, *book.phones(setting)):
        assert secret not in text
