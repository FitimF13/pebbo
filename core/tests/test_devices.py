"""Pebbo bodies: pairing with a code, the boot-time OTA answer and Opus audio."""

import asyncio
import json
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from bodies import ENDED, earlier_bodies
from clients import LOCAL_ADDRESS, LOCAL_URL, local_client
from loguru import logger

from pebbo import store as store_module
from pebbo.app import create_app
from pebbo.devices import gateway
from pebbo.devices.opus import OpusDecoder, OpusEncoder
from pebbo.store import Store, hash_of_token

IDS = {"Device-Id": "AA:BB:CC:00:11:22", "Client-Id": "6f1c7a52-0b8e-4a39-9d1e-0a1b2c3d4e5f"}
BOOT = {"application": {"version": "2.6.0"}, "board": {"name": "esp-box-3"}}
SECRET, OTHER_SECRET = "5a" * 32, "c3" * 32


@pytest.fixture
def store() -> Store:
    return Store(":memory:")


@pytest.fixture
def now(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The time for the pairing. A test moves it on."""
    moment = [1_800_000_000.0]
    monkeypatch.setattr(time, "time", lambda: moment[0])
    return moment


@pytest.fixture
def log() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="TRACE")
    yield lines
    logger.remove(sink)


class Owner:
    """The core with its control centre, and what bodies ask it at their start."""

    def __init__(self, store: Store) -> None:
        self.client = local_client(create_app(store=store))

    def ask(self, secret: str = SECRET, shown: str = "", **headers: str) -> dict[str, Any]:
        sent = {**IDS, **headers}
        sent |= {"Pairing-Secret": secret} if secret else {}
        sent |= {"Authorization": f"Bearer {shown}"} if shown else {}
        reply = self.client.post("/xiaozhi/ota/", json=BOOT, headers=sent)
        assert reply.status_code == 200
        found = reply.json()
        assert "mqtt" not in found and found["server_time"]["timestamp"] > 0
        assert found["firmware"] == {"version": "2.6.0", "url": ""}
        # The body learns from the header which of the answers it got.
        kind = "token" if "token" in found.get("websocket", {}) else "code" if self.code_in(found) else "none"
        assert reply.headers["pebbo-pairing"] == kind
        if "websocket" in found:
            assert found["websocket"]["url"] == "ws://127.0.0.1:8100/xiaozhi/v1/"
        return dict(found)

    @staticmethod
    def code_in(found: dict[str, Any]) -> str:
        return str(found.get("activation", {}).get("code", ""))

    def code(self, secret: str = SECRET, **options: str) -> str:
        found = self.ask(secret, **options)
        assert "websocket" not in found
        code = self.code_in(found)
        assert len(code) == 6 and code.isdecimal()
        return code

    def token(self, secret: str = SECRET, **options: str) -> str | None:
        token: str | None = self.ask(secret, **options).get("websocket", {}).get("token")
        return token

    def confirmed(self, secret: str = SECRET) -> bool:
        headers = {**IDS, **({"Pairing-Secret": secret} if secret else {})}
        status = self.client.post("/xiaozhi/ota/activate", json={}, headers=headers).status_code
        assert status in (200, 202)
        return status == 200

    def enter(self, code: str) -> dict[str, Any] | None:
        reply = self.client.post("/api/control/devices/pair", json={"code": code})
        assert reply.status_code in (200, 404)
        return dict(reply.json()) if reply.status_code == 200 else None

    def remove(self, device_id: int) -> None:
        assert self.client.delete(f"/api/control/devices/{device_id}").status_code == 204

    def listed(self) -> list[tuple[str, str]]:
        return [(each["status"], each["board"]) for each in self.client.get("/api/control/devices").json()]


@pytest.fixture
def owner(store: Store) -> Owner:
    return Owner(store)


def test_a_body_pairs_with_the_code_on_its_screen(store: Store, owner: Owner) -> None:
    code = owner.code()
    assert owner.code() == code
    assert not owner.confirmed()
    assert owner.listed() == [("pending", "esp-box-3")]

    assert owner.enter("000000" if code != "000000" else "111111") is None
    paired = owner.enter(code)
    assert paired is not None and paired["status"] == "paired" and paired["board"] == "esp-box-3"
    assert not paired["online"] and "token" not in paired
    assert owner.listed() == [("paired", "esp-box-3")]
    assert owner.confirmed()
    assert owner.enter(code) is None  # A code counts once.

    token = owner.token()
    assert token and hash_of_token(token) == store.devices()[0].token_hash
    # From now on the body shows its token, and the core names only the address.
    assert "token" not in owner.ask(shown=token)["websocket"]
    assert not owner.confirmed()


def test_the_token_is_handed_over_once(store: Store, owner: Owner) -> None:
    owner.enter(owner.code())
    token = owner.token()
    assert token
    # The answer got lost on its way, so the body has no token. It is paired again.
    code = owner.code()
    assert store.device_by_token(token) is not None  # Until the owner enters the new code.
    assert owner.listed() == [("paired", "esp-box-3"), ("pending", "esp-box-3")]
    before = store.devices()[0]
    store.rename_device(before.id, "Büro")
    owner.enter(code)
    assert store.device_by_token(token) is None
    latest = owner.token()
    assert latest and latest != token
    after = [(each.id, each.name, each.token_hash) for each in store.devices()]
    assert after == [(before.id, "Büro", hash_of_token(latest))]


def test_names_alone_get_neither_code_nor_token(store: Store, owner: Owner) -> None:
    """Someone else in the home network who knows how the body calls itself."""
    code = owner.code()
    assert owner.code(OTHER_SECRET) != code
    assert owner.code_in(owner.ask("")) == ""
    owner.enter(code)
    for secret in (OTHER_SECRET, "", "short", SECRET.upper(), SECRET + "0"):
        assert owner.token(secret) is None and not owner.confirmed(secret)
    assert owner.token(OTHER_SECRET, shown="synthetic") is None
    # None of this took the token from the body.
    assert owner.confirmed()
    token = owner.token()
    assert token and hash_of_token(token) == store.devices()[0].token_hash
    assert owner.token("") is None and owner.token(OTHER_SECRET) is None


def test_the_code_of_another_one_does_not_pair_the_body(store: Store, owner: Owner) -> None:
    mine, theirs = owner.code(), owner.code(OTHER_SECRET)
    owner.enter(mine)
    # Only if the owner entered the other code as well. Then it replaces the body, visibly offline.
    owner.enter(theirs)
    assert not owner.confirmed() and owner.token() is None
    token = owner.token(OTHER_SECRET)
    assert token and [device.token_hash for device in store.devices()] == [hash_of_token(token)]


def test_two_requests_at_once_get_the_token_once(store: Store) -> None:
    owner = Owner(store)
    owner.enter(owner.code())

    async def play() -> list[httpx.Response]:
        network = httpx.ASGITransport(create_app(store=store), client=LOCAL_ADDRESS)
        async with httpx.AsyncClient(transport=network, base_url=LOCAL_URL) as client:
            headers = {**IDS, "Pairing-Secret": SECRET}
            asked = [client.post("/xiaozhi/ota/", json=BOOT, headers=headers) for _ in range(8)]
            return list(await asyncio.gather(*asked))

    replies = [reply.json() for reply in asyncio.run(play())]
    tokens = [reply["websocket"]["token"] for reply in replies if "websocket" in reply]
    assert [hash_of_token(token) for token in tokens] == [store.devices()[0].token_hash]
    assert len({owner.code_in(reply) for reply in replies if "activation" in reply}) == 1


def test_the_time_for_the_token_is_short(owner: Owner, now: list[float]) -> None:
    owner.enter(owner.code())
    now[0] += gateway.TOKEN_SECONDS - 1
    assert owner.confirmed()
    now[0] += 1
    assert not owner.confirmed()
    code = owner.code()
    owner.enter(code)
    assert owner.token()


def test_a_new_code_ends_the_old_one(owner: Owner, now: list[float]) -> None:
    first = owner.code()
    now[0] += gateway.PAIRING_CODE_SECONDS - 61
    assert owner.code() == first
    now[0] += 2  # The rest is too short to type it.
    second = owner.code()
    assert second != first and owner.enter(first) is None
    now[0] += gateway.PAIRING_CODE_SECONDS
    assert owner.enter(second) is None
    assert owner.listed() == []


@pytest.fixture
def restarted(tmp_path: Path) -> Iterator[Callable[[], Owner]]:
    """The core after a restart, on the same database."""
    stores: list[Store] = []

    def start() -> Owner:
        if stores:
            stores.pop().close()
        stores.append(Store(tmp_path / "synthetic.db"))
        return Owner(stores[-1])

    yield start
    stores.pop().close()


def test_a_restart_of_the_core_does_not_disturb_the_pairing(restarted: Callable[[], Owner]) -> None:
    code = restarted().code()
    assert restarted().enter(code)
    assert restarted().token()
    assert restarted().token() is None  # Handed over before, whatever became of the answer.


@pytest.mark.parametrize(
    "ends",
    [
        "not fetched",
        "answer lost",
        "restart before the fetch",
        "restart after the fetch",
        "removed before the fetch",
        "removed after the fetch",
    ],
)
def test_the_owner_can_always_pair_again(
    restarted: Callable[[], Owner], now: list[float], tmp_path: Path, ends: str
) -> None:
    """However a pairing ends. At no moment are there two tokens that count."""
    owner = restarted()
    issued: list[str] = []

    def fetch() -> str:
        token = owner.token()
        assert token
        issued.append(token)
        return token

    def counting() -> list[str]:
        with closing(Store(tmp_path / "synthetic.db")) as store:
            return [token for token in issued if store.device_by_token(token) is not None]

    owner.enter(owner.code())
    earlier = fetch()
    assert counting() == [earlier]
    code = owner.code()  # The body lost its token and shows a new code.
    device = owner.enter(code)
    assert device is not None and counting() == []

    if ends in ("answer lost", "restart after the fetch", "removed after the fetch"):
        lost = fetch()
        assert counting() == [lost]
    if ends.startswith("restart"):
        owner = restarted()
    if ends.startswith("removed"):
        owner.remove(device["id"])
        assert counting() == []
    if ends == "restart before the fetch":
        assert owner.confirmed()  # It goes on where it was.
        fetch()
    if ends == "not fetched":
        now[0] += gateway.TOKEN_SECONDS

    again = owner.code()
    assert again != code and not owner.confirmed()
    assert owner.enter(again)
    assert counting() == []
    latest = fetch()
    assert counting() == [latest] and len(set(issued)) == len(issued)
    assert "code" not in owner.ask(shown=issued[-1]).get("activation", {})
    assert len(owner.listed()) == 1


NEW_NAME = {"Client-Id": "synthetic-after-erasing"}
NEIGHBOUR = {"Device-Id": "02:00:00:00:00:02", "Client-Id": "synthetic-neighbour"}


def test_a_body_whose_flash_was_erased_replaces_itself(store: Store, owner: Owner) -> None:
    """It comes back with the same Device-Id and a new Client-Id, which it makes up."""
    owner.enter(owner.code(**NEIGHBOUR))
    neighbour = owner.token(**NEIGHBOUR)
    paired = owner.enter(owner.code())
    token = owner.token()
    assert paired is not None and neighbour and token
    store.rename_device(paired["id"], "Küche")
    before = store.devices()

    code = owner.code(OTHER_SECRET, **NEW_NAME)
    # Anyone can ask like this. Nothing changes, and the owner sees what the code would replace.
    assert store.devices() == before and store.device_by_token(token) is not None
    waiting = [
        each for each in owner.client.get("/api/control/devices").json() if each["status"] == "pending"
    ]
    assert [each["replaces"] for each in waiting] == ["Küche"]
    assert not owner.token(OTHER_SECRET, **NEW_NAME)

    again = owner.enter(code)
    assert again is not None and (again["id"], again["name"]) == (paired["id"], "Küche")
    assert store.device_by_token(token) is None
    latest = owner.token(OTHER_SECRET, **NEW_NAME)
    assert (
        latest and store.device_by_token(latest) is not None and store.device_by_token(neighbour) is not None
    )
    assert [(each.id, each.name) for each in store.devices()] == [
        (before[0].id, "Pebbo"),
        (before[1].id, "Küche"),
    ]
    assert owner.code(shown=token)  # Whoever still has the earlier token gets nothing for it.


def test_only_the_last_confirmed_pairing_of_a_body_counts(store: Store, owner: Owner) -> None:
    owner.enter(owner.code())
    owner.enter(owner.code(OTHER_SECRET, **NEW_NAME))
    assert not owner.confirmed() and owner.token() is None
    assert owner.token(OTHER_SECRET, **NEW_NAME) and len(store.devices()) == 1


def test_a_body_that_an_earlier_core_paired_twice_becomes_one(store: Store, owner: Owner) -> None:
    rows = [
        ("client-1", "Alt", 100.0, "a"),
        ("client-2", "Küche", 300.0, "b"),
        ("client-3", "Früher", None, "c"),
    ]
    with store._db:
        store._db.executemany(
            "INSERT INTO devices (device_id, client_id, name, board, status, last_seen_at, token_hash, "
            "created_at) VALUES (?, ?, ?, 'box', 'paired', ?, ?, 1)",
            [(IDS["Device-Id"].lower(), *row) for row in rows],
        )
    before = store.devices()
    code = owner.code()
    # Until then all entries stay, and the owner sees which name stays and which ones go.
    assert store.devices() == before
    waiting = owner.client.get("/api/control/devices").json()[-1]
    assert (waiting["status"], waiting["replaces"], waiting["drops"]) == (
        "pending",
        "Küche",
        ["Alt", "Früher"],
    )
    owner.enter(code)
    # The one that was here last gives its name and number.
    assert [(each.id, each.name, each.client_id) for each in store.devices()] == [
        (2, "Küche", IDS["Client-Id"])
    ]
    assert not any(store.is_paired_by_hash(token_hash) for *_, token_hash in rows)
    assert owner.token() and len(store.devices()) == 1


def test_removing_one_of_two_entries_leaves_the_other_paired(store: Store, owner: Owner) -> None:
    with store._db:
        store._db.executemany(
            "INSERT INTO devices (device_id, client_id, name, board, status, token_hash, created_at) "
            "VALUES (?, ?, ?, 'box', 'paired', ?, 1)",
            [(IDS["Device-Id"].lower(), f"client-{name}", name, name) for name in ("Alt", "Küche")],
        )
    assert owner.client.delete("/api/control/devices/1").is_success
    assert [each.name for each in store.devices()] == ["Küche"]
    assert store.is_paired_by_hash("Küche") and not store.is_paired_by_hash("Alt")


def everything_in(folder: Path) -> bytes:
    """Each file of the database as it is on the disk, whatever is left beside it."""
    return b"".join(path.read_bytes() for path in sorted(folder.iterdir()))


def test_the_core_keeps_only_the_hash_of_a_token(restarted: Callable[[], Owner], tmp_path: Path) -> None:
    owner = restarted()
    owner.enter(owner.code())
    with closing(Store(tmp_path / "synthetic.db")) as store:
        assert store.devices()[0].token_hash is None  # Until the body fetches it, there is no token.
    token = owner.token()
    assert token
    owner.ask(shown=token)
    for _ in range(2):
        content = everything_in(tmp_path)
        assert token.encode() not in content and hash_of_token(token).encode() in content
        owner = restarted()


def test_the_tokens_of_an_earlier_core_become_hashes(tmp_path: Path) -> None:
    """Its bodies go on without a new pairing, and no part of the file holds a token any more."""
    file, tokens = tmp_path / "synthetic.db", [f"synthetic-token-{n}" for n in range(3)]
    Store(file).close()
    earlier_bodies(file, tokens)
    assert all(mark.encode() in everything_in(tmp_path) for mark in (*tokens, ENDED))
    for _ in range(2):  # Opening it once more changes nothing.
        with closing(Store(file)) as store:
            found = [store.device_by_token(token) for token in tokens]
            assert [body.id for body in found if body is not None] == [1, 2, 3]
            assert all(store.is_paired_by_hash(hash_of_token(token)) for token in tokens)
            content = everything_in(tmp_path)
            assert not [mark for mark in (*tokens, ENDED) if mark.encode() in content]
            owner = Owner(store)
            names = {"Device-Id": "02:00:00:00:00:02", "Client-Id": "client-2"}
            assert "token" not in owner.ask(shown=tokens[1], **names)["websocket"]
        assert [path.name for path in tmp_path.iterdir()] == [file.name]


# Opens the database in a process of its own, which dies like after a power failure. With a tiny
# cache SQLite writes changed pages into the file before the end of the transaction.
KILLED = """
import os, sqlite3, sys
from pathlib import Path
from pebbo import store

connect, digest = sqlite3.connect, store.hash_of_token
hashed = []

def small_cache(*arguments, **options):
    db = connect(*arguments, **options)
    db.execute("PRAGMA cache_size = 1")
    return db

def die_in_between(token):
    if len(hashed) == 40:
        os._exit(9)
    hashed.append(token)
    return digest(token)

sqlite3.connect = small_cache
if sys.argv[2] == "values":
    store.hash_of_token = die_in_between
else:
    store._rewrite = lambda *_: os._exit(9)
store.Store(Path(sys.argv[1]))
"""


@pytest.mark.parametrize("moment", ["values", "file"])
def test_an_interrupted_change_to_hashes_is_finished_at_the_next_start(tmp_path: Path, moment: str) -> None:
    file, tokens = tmp_path / "synthetic.db", [f"synthetic-token-{n:03d}" for n in range(80)]
    Store(file).close()
    earlier_bodies(file, tokens)
    done = subprocess.run([sys.executable, "-c", KILLED, str(file), moment], timeout=60)  # noqa: S603
    assert done.returncode == 9
    left = everything_in(tmp_path)
    assert ENDED.encode() in left and (moment == "file" or tokens[0].encode() in left)

    with closing(Store(file)) as store:
        assert all(store.device_by_token(token) is not None for token in tokens)
    content = everything_in(tmp_path)
    assert not [mark for mark in (*tokens, ENDED) if mark.encode() in content]


def test_a_file_that_is_in_use_is_rewritten_at_a_later_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, log: list[str]
) -> None:
    file = tmp_path / "synthetic.db"
    Store(file).close()
    earlier_bodies(file, ["synthetic-token"])
    rewrite = store_module._rewrite
    busy = sqlite3.connect(file, isolation_level=None)

    def while_in_use(db: sqlite3.Connection) -> None:
        busy.execute("BEGIN IMMEDIATE")
        db.execute("PRAGMA busy_timeout = 100")
        rewrite(db)

    monkeypatch.setattr(store_module, "_rewrite", while_in_use)
    with closing(Store(file)) as store:  # The core starts all the same.
        assert store.device_by_token("synthetic-token") is not None
        assert ENDED.encode() in everything_in(tmp_path)
    assert "could not be rewritten" in "".join(log) and "synthetic-" not in "".join(log)
    busy.execute("ROLLBACK")
    busy.close()

    monkeypatch.setattr(store_module, "_rewrite", rewrite)
    Store(file).close()
    assert ENDED.encode() not in everything_in(tmp_path)


def test_a_removed_body_must_pair_again(store: Store, owner: Owner) -> None:
    device = owner.enter(owner.code())
    assert device is not None
    token = owner.token()
    assert token
    renamed = owner.client.patch(f"/api/control/devices/{device['id']}", json={"name": "Büro"})
    assert renamed.json()["name"] == "Büro"
    owner.remove(device["id"])
    assert owner.code(shown=token)
    assert owner.listed() == [("pending", "esp-box-3")]


def test_a_body_that_is_removed_before_it_has_its_token(store: Store, owner: Owner) -> None:
    device = owner.enter(owner.code())
    assert device is not None
    owner.remove(device["id"])
    assert not owner.confirmed()
    assert owner.code()
    assert not store.devices()


def test_a_waiting_body_is_no_device_that_can_be_changed(owner: Owner) -> None:
    owner.code()
    waiting = owner.client.get("/api/control/devices").json()[0]["id"]
    assert owner.client.patch(f"/api/control/devices/{waiting}", json={"name": "Büro"}).status_code == 404
    assert owner.client.delete(f"/api/control/devices/{waiting}").status_code == 404


def test_a_body_with_older_firmware(store: Store, owner: Owner) -> None:
    """It names no secret. Paired, it goes on with the token it has. Otherwise it is told why not."""
    owner.enter(owner.code())
    token = owner.token()
    reply = owner.ask("")
    assert "activation" not in reply and "token" not in reply["websocket"]
    owner.remove(store.devices()[0].id)
    reply = owner.ask("")
    assert "websocket" not in reply and reply["activation"]["code"] == ""
    assert "Firmware" in reply["activation"]["message"]
    assert not owner.confirmed("") and owner.listed() == []
    assert token


def test_a_database_of_an_earlier_core(tmp_path: Path) -> None:
    """Its paired bodies stay. A code from before counts no more, because nobody proved to show it."""
    file = tmp_path / "synthetic.db"
    Store(file).close()
    db = sqlite3.connect(file)
    with db:
        db.execute("DROP TABLE body_pairings")
        db.execute("ALTER TABLE devices DROP COLUMN token_hash")
        insert = "INSERT INTO devices VALUES (?, ?, ?, 'Pebbo', 'box', ?, ?, ?, ?, 1, NULL)"
        db.execute(insert, (1, IDS["Device-Id"].lower(), IDS["Client-Id"], "paired", None, None, "synthetic"))
        db.execute(insert, (2, "02:00:00:00:00:02", "client-2", "pending", "123456", 1e12, None))
    db.close()
    store = Store(file)
    owner = Owner(store)
    assert "token" not in owner.ask("")["websocket"]
    assert "token" not in owner.ask(shown="synthetic")["websocket"]
    assert owner.enter("123456") is None
    assert owner.listed() == [("paired", "box")]
    code = owner.code(**{"Device-Id": "02:00:00:00:00:02", "Client-Id": "client-2"})
    owner.enter(code)
    assert [device.id for device in store.devices()] == [1, 2]
    store.close()


def test_the_number_of_waiting_bodies_is_limited(owner: Owner, now: list[float]) -> None:
    first = owner.code()
    codes = {first}
    for number in range(gateway.MAX_WAITING - 1):
        codes.add(owner.code(**{"Client-Id": f"client-{number}"}))
    assert len(codes) == gateway.MAX_WAITING
    headers = {**IDS, "Client-Id": "one too many", "Pairing-Secret": SECRET}
    assert owner.client.post("/xiaozhi/ota/", json=BOOT, headers=headers).status_code == 503
    assert owner.code() == first and owner.enter(first)
    now[0] += gateway.PAIRING_CODE_SECONDS
    assert owner.client.post("/xiaozhi/ota/", json=BOOT, headers=headers).status_code == 200


def test_the_log_names_no_code_token_or_name_of_a_body(store: Store, owner: Owner, log: list[str]) -> None:
    code = owner.code()
    owner.enter(code)
    token = owner.token()
    owner.ask(shown=token or "")
    owner.ask(OTHER_SECRET, shown="synthetic")
    owner.ask("")
    owner.remove(store.devices()[0].id)
    text = "".join(log)
    assert "paired" in text and token
    device_id = IDS["Device-Id"]
    for private in (code, token, SECRET, OTHER_SECRET, device_id, device_id.lower(), IDS["Client-Id"]):
        assert private not in text
    dump = json.dumps([list(row) for row in store._db.execute("SELECT * FROM body_pairings")])
    assert SECRET not in dump and OTHER_SECRET not in dump  # Only their hashes.


def test_requests_without_identity_are_refused(store: Store) -> None:
    client = local_client(create_app(store=store))
    assert client.post("/xiaozhi/ota/", json=BOOT).status_code == 400


def test_clearing_an_encoded_but_discarded_packet_leaves_the_next_one_silent() -> None:
    encoder = OpusEncoder()
    tone = np.sin(np.arange(encoder.samples_per_packet) / encoder.sample_rate * 2 * np.pi * 440)
    assert encoder.encode((tone * 8000).astype(np.int16).tobytes())
    encoder.clear()
    (packet,) = encoder.encode(bytes(encoder.samples_per_packet * 2))
    pcm = np.frombuffer(OpusDecoder(48_000).decode(packet), dtype=np.int16)
    assert pcm.size and np.abs(pcm).max() < 10


def test_opus_round_trip_keeps_the_signal() -> None:
    rate = 24_000
    tone = (np.sin(np.arange(rate) / rate * 2 * np.pi * 440) * 8000).astype(np.int16)
    encoder, decoder = OpusEncoder(rate), OpusDecoder(16_000)

    packets = []
    for start in range(0, len(tone), 1000):
        packets += encoder.encode(tone[start : start + 1000].tobytes())
    packets += encoder.flush()
    pcm = np.frombuffer(b"".join(decoder.decode(packet) for packet in packets), dtype=np.int16)

    assert len(packets) == 17
    assert abs(len(pcm) - 16_000 * 17 * 0.06) < 200
    assert np.abs(pcm[4000:8000]).max() > 4000
    decoder.decode(b"\x00garbage")  # A broken packet is skipped, not raised.


def test_only_bodies_may_connect_from_the_home_network() -> None:
    from pebbo.access import allowed

    def scope(host: str, path: str) -> dict[str, object]:
        headers = [(b"host", b"127.0.0.1:8100")]
        return {"type": "http", "client": (host, 50000), "path": path, "headers": headers}

    assert allowed(scope("127.0.0.1", "/api/control/people"))
    assert allowed(scope("::1", "/"))
    assert allowed(scope("::ffff:127.0.0.1", "/"))
    assert allowed(scope("192.168.1.40", "/xiaozhi/ota/"))
    assert allowed(scope("10.0.0.7", "/xiaozhi/v1/"))
    assert not allowed(scope("192.168.1.40", "/api/control/people"))
    assert not allowed(scope("192.168.1.40", "/"))
    assert not allowed(scope("8.8.8.8", "/xiaozhi/ota/"))
    assert not allowed(scope("169.254.1.1", "/xiaozhi/ota/"))


def test_foreign_web_pages_cannot_use_the_control_centre() -> None:
    from pebbo.access import allowed

    def scope(path: str, **headers: str) -> dict[str, object]:
        raw = [(key.encode(), value.encode()) for key, value in headers.items()]
        return {"type": "http", "client": ("127.0.0.1", 50000), "path": path, "headers": raw}

    assert allowed(scope("/api/control/people", host="127.0.0.1:8100", origin="http://127.0.0.1:8100"))
    assert allowed(scope("/api/control/people", host="localhost:5173", origin="http://localhost:5173"))
    assert allowed(scope("/api/offer", host="[::1]:8100"))
    # Cross-site request forgery from a page on another site.
    assert not allowed(scope("/api/control/people", host="127.0.0.1:8100", origin="https://evil.example"))
    # DNS rebinding: a foreign name that resolves to this computer.
    assert not allowed(scope("/api/control/people", host="evil.example:8100"))
    # A browser page must not pose as a body or another instance.
    assert not allowed(scope("/xiaozhi/ota/", host="127.0.0.1:8100", origin="http://127.0.0.1:8100"))
    assert allowed(scope("/xiaozhi/ota/", host="192.168.1.10:8100"))
