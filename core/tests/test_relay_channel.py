"""Phones that use their Pebbo over a real relay on this computer's loopback address."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from relay_home import Household, admit, relay_server, run, running, until
from relay_phone import SyntheticPhone
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from pebbo import identity
from pebbo.app import create_app
from pebbo.chat import ChatModel, TextChat
from pebbo.delivery import delivery_for
from pebbo.phones import token_hash
from pebbo.relay import Relay, RelayLimits
from pebbo.remote import channel as channels
from pebbo.remote.gate import Gate, may_pass
from pebbo.remote.link import RelayLink
from pebbo.remote.storage import RelayBook
from pebbo.voice_consent import AGREED_TO


@pytest.fixture
def home(tmp_path: Path) -> Household:
    return Household(tmp_path)


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(RelayLink.__init__, "__kwdefaults__", {"delays": (0.05, 0.2)})


class Away:
    """A phone away from home: the made-up phone, its connection, and what it got at home."""

    def __init__(self, socket: ClientConnection, phone: SyntheticPhone) -> None:
        self.socket, self.phone = socket, phone

    async def hear(self) -> dict[str, Any]:
        frame = await asyncio.wait_for(self.socket.recv(), 10)
        assert isinstance(frame, bytes)
        return self.phone.read(frame)

    async def ask(self, method: str, path: str, body: Any = None) -> int:
        number = self.phone.sent
        text = None if body is None else json.dumps(body)
        await self.socket.send(self.phone.request(method, path, text))
        return number

    async def get(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        number = await self.ask(method, path, body)
        said = await self.hear()
        assert said["type"] == "answer" and said["to"] == number, said
        return said["status"], None if said["body"] is None else json.loads(said["body"])

    async def closed(self) -> int:
        with pytest.raises(ConnectionClosed):
            await asyncio.wait_for(self.socket.recv(), 10)
        return self.socket.close_code or 0


@contextlib.asynccontextmanager
async def away(household: Household, token: str, *, says: str | None = None) -> AsyncIterator[Away]:
    """The phone with this token connects as the relay's guest and opens a session."""
    found = RelayBook(household.store).access(token_hash(token))
    assert found is not None
    async with connect(f"{found.address}/v1/phone", proxy=None, compression=None, max_size=2**20) as socket:
        await socket.send(json.dumps({"v": 1, "route": found.route, "access": found.access}))
        assert json.loads(await asyncio.wait_for(socket.recv(), 10)) == {"v": 1, "ready": True}
        phone = SyntheticPhone(household.fingerprint)
        await socket.send(phone.hello)
        offer = await asyncio.wait_for(socket.recv(), 10)
        assert isinstance(offer, bytes)
        phone.accept(offer)
        await socket.send(phone.open(says or token, found.access))
        yield Away(socket, phone)


@contextlib.asynccontextmanager
async def opened(household: Household, token: str) -> AsyncIterator[Away]:
    async with away(household, token) as phone:
        assert await phone.hear() == {"type": "opened"}
        yield phone


@contextlib.asynccontextmanager
async def reachable(
    *households: Household, chat: TextChat | None = None, limits: RelayLimits | None = None
) -> AsyncIterator[SimpleNamespace]:
    """These instances run, each with its own place at one relay."""
    async with relay_server(limits) as (relay, port), contextlib.AsyncExitStack() as stack:
        clients = []
        for household in households:
            household.give_identity()
            book = RelayBook(household.store)
            book.save(f"ws://127.0.0.1:{port}", True, shown="")
            setting = book.setting()
            assert setting is not None
            admit(relay, setting.admission)
            clients.append(
                await stack.enter_async_context(running(create_app(store=household.store, chat=chat)))
            )
            async with asyncio.timeout(10):
                while named(relay, setting.route) != len(book.phones(setting)):
                    await asyncio.sleep(0.01)
        yield SimpleNamespace(relay=relay, port=port, client=clients[0], clients=clients)


def named(relay: Relay, route: str) -> int:
    core = relay._cores.get(route)
    return len(core.phones) if core else -1


# What passes ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["/api/app/me", "/api/app/reminders/7/urgent", "/api/app/notifications/ack", "/api/app/chat"]
)
def test_the_phone_api_passes(path: str) -> None:
    assert may_pass(path)


@pytest.mark.parametrize(
    "path",
    [
        "/api/app/pair",
        "/api/app/relay",
        "/api/app/pair/",
        "/api/app//pair",
        "/api/app/./pair",
        "/api/app/me/../pair",
        "/api/app/me/../../control/people",
        "/api/app/%70air",
        "/api/app/..%2fcontrol/people",
        "/api/app/me\\..\\pair",
        "/api/app/me?x=1",
        "/api/app/me#x",
        "/api/app/me\n",
        "/api/app/",
        "/api/app",
        "/api/application/x",
        "/api/control/people",
        "/api/peer/handoff",
        "/API/app/me",
        "//api/app/me",
        "http://pebbo/api/app/me",
        "/health",
        "/",
        "",
    ],
)
def test_nothing_else_passes(path: str) -> None:
    assert not may_pass(path)


def test_a_phone_does_away_what_it_does_at_home(home: Household) -> None:
    phone, token = home.phone()
    home.store.add_memory(home.owner.id, "fact", "Mag Grüntee", "test")

    async def test() -> None:
        async with reachable(home) as there, opened(home, token) as mine:
            status, me = await mine.get("GET", "/api/app/me")
            assert status == 200 and me["person"]["name"] == "Alex" and me["phone"]["id"] == phone.id
            headers = {"Authorization": f"Bearer {token}"}
            at_home = (await there.client.get("/api/app/memories", headers=headers)).json()
            assert await mine.get("GET", "/api/app/memories") == (200, at_home)
            assert (await mine.get("PUT", "/api/app/delivery/away", {"away": True, "minutes": 60}))[0] == 200
            assert await mine.get("DELETE", f"/api/app/memories/{at_home[0]['id']}") == (204, None)
            assert home.store.memories(home.owner.id) == []

    run(test)


def test_a_person_decides_away_about_their_own_voice_and_about_no_other(home: Household) -> None:
    """The consent of decision 183: the same person, on the same paired phone, as at home."""
    store = home.store
    sara = store.add_person("Sara", "adult")
    phone, token = home.phone(sara.id)

    async def test() -> None:
        async with reachable(home):
            async with opened(home, token) as hers:
                assert (await hers.get("GET", "/api/app/voice"))[1]["status"] == "off"
                other = await hers.get("POST", "/api/app/voice/agree", {"agreed_to": "voice-0"})
                assert other[0] == 409 and not store.voice_epoch(sara.id)
                for method, path, status in (
                    ("POST", "/agree", "on"),
                    ("POST", "/pause", "paused"),
                    ("POST", "/resume", "on"),
                    ("DELETE", "", "off"),
                    ("POST", "/agree", "on"),
                ):
                    body = {"agreed_to": AGREED_TO} if path == "/agree" else None
                    code, view = await hers.get(method, f"/api/app/voice{path}", body)
                    assert (code, view["status"]) == (200, status)
                    people = {person.name: person.voice_status for person in store.people()}
                    assert people == {"Alex": "off", "Sara": status}
            # Away nobody hears her, so agreeing there stores no voice.
            now = store.person(sara.id)
            assert now is not None and now.voice_consent is not None
            assert (now.voice_consent.via, now.voice_samples) == ("phone", 0)

            store.withdraw_voice(sara.id)
            async with opened(home, token) as hers:
                # The pairing ends in the same moment, and nobody told the relay's side yet.
                store.extension("")[0].execute("DELETE FROM phones WHERE id = ?", (phone.id,))
                await hers.ask("POST", "/api/app/voice/agree", {"agreed_to": AGREED_TO})
                assert await hers.hear() == {"type": "ended", "reason": "unpaired"}
            assert [person.voice_status for person in store.people()] == ["off", "off"]

    run(test)


def test_pairing_the_control_centre_and_the_access_are_out_of_reach(home: Household) -> None:
    _, token = home.phone()

    async def test() -> None:
        async with reachable(home), opened(home, token) as mine:
            for method, path in (
                ("POST", "/api/app/pair"),
                ("GET", "/api/app/relay"),
                ("GET", "/api/control/people"),
                ("GET", "/api/app/../control/people"),
                ("GET", "/health"),
            ):
                assert (await mine.get(method, path, None if method == "GET" else {"code": "123456"}))[
                    0
                ] == 403
            assert (await mine.get("GET", "/api/app/nothing"))[0] == 404
            assert (await mine.get("GET", "/api/app/me"))[0] == 200, "The session goes on"

    run(test)


def test_an_error_does_not_repeat_what_was_sent(home: Household) -> None:
    _, token = home.phone()

    async def test() -> None:
        async with reachable(home), opened(home, token) as mine:
            status, body = await mine.get("POST", "/api/app/chat", {"text": {"geheim": "Nadelbaum"}})
            assert status == 422 and "Nadelbaum" not in json.dumps(body)

    run(test)


def test_it_counts_as_away_and_never_as_presence(home: Household) -> None:
    _, token = home.phone()

    async def test() -> None:
        async with reachable(home), opened(home, token) as mine:
            delivery = delivery_for(home.store)
            assert delivery.signals(home.owner.id) == []
            await mine.get("GET", "/api/app/me")
            assert [signal.source for signal in delivery.signals(home.owner.id)] == ["app_remote"]
            assert delivery.assess(home.owner.id).place == "away"

    run(test)


def test_the_token_of_one_phone_does_not_open_with_the_access_of_another(home: Household) -> None:
    _, one = home.phone()
    _, two = home.phone()

    async def test() -> None:
        async with reachable(home), away(home, one, says=two) as crossed:
            # Without a word: nobody's pairing has ended.
            assert await crossed.closed() == 4410
            async with opened(home, two) as right:
                assert (await right.get("GET", "/api/app/me"))[0] == 200

    run(test)


# The end of a pairing --------------------------------------------------------------------------------


def test_a_token_that_is_not_valid_opens_nothing(home: Household) -> None:
    _, token = home.phone()

    async def test() -> None:
        async with reachable(home), away(home, token, says="x" * 43) as stranger:
            assert await stranger.hear() == {"type": "ended", "reason": "unpaired"}
            await stranger.closed()

    run(test)


def slow_chat(home: Household) -> tuple[TextChat, asyncio.Event, asyncio.Event]:
    """A chat whose model thinks until it is told to go on."""
    asked, go_on = asyncio.Event(), asyncio.Event()

    async def think(*_args: Any, **_more: Any) -> Any:
        asked.set()
        await go_on.wait()
        return SimpleNamespace(answer="Gern.", emotion="neutral", actions=[])

    chat = TextChat(home.store, lambda: ChatModel("http://127.0.0.1:9", "none", "none"))
    chat.reply = think  # type: ignore[method-assign]
    return chat, asked, go_on


@pytest.mark.parametrize("how", ["phone", "person"])
def test_removing_a_phone_ends_its_session_in_the_middle_of_a_request(home: Household, how: str) -> None:
    sara = home.store.add_person("Sara", "adult")
    hers, token = home.phone(sara.id)
    _, other = home.phone()

    async def test() -> None:
        chat, asked, go_on = slow_chat(home)
        async with (
            reachable(home, chat=chat) as there,
            opened(home, token) as mine,
            opened(home, other) as theirs,
        ):
            await mine.ask("POST", "/api/app/chat", {"text": "Hallo"})
            await asked.wait()
            path = f"phones/{hers.id}" if how == "phone" else f"people/{sara.id}"
            assert (await there.client.delete(f"/api/control/{path}")).status_code == 204
            # Before the request is through: the model still thinks.
            assert await mine.hear() == {"type": "ended", "reason": "unpaired"}
            go_on.set()
            await mine.closed()
            assert (await theirs.get("GET", "/api/app/me"))[0] == 200
            [core] = there.relay._cores.values()
            await until(lambda: len(core.phones) == 1)

    run(test)


def test_a_phone_that_unpairs_itself_hears_that_it_is_unpaired(home: Household) -> None:
    _, token = home.phone()

    async def test() -> None:
        async with reachable(home), opened(home, token) as mine:
            await mine.ask("DELETE", "/api/app/me")
            assert await mine.hear() == {"type": "ended", "reason": "unpaired"}
            assert home.store.phones() == []

    run(test)


def test_a_pairing_that_ends_unnoticed_is_found_before_the_next_answer(home: Household) -> None:
    phone, token = home.phone()
    home.store._phones_changed.clear()

    async def test() -> None:
        chat, asked, go_on = slow_chat(home)
        async with reachable(home, chat=chat), opened(home, token) as mine:
            home.store._phones_changed.clear()  # Nobody tells the session.
            await mine.ask("POST", "/api/app/chat", {"text": "Hallo"})
            await asked.wait()
            home.store.remove_phone(phone.id)
            go_on.set()
            assert await mine.hear() == {"type": "ended", "reason": "unpaired"}

    run(test)


# The end of a session --------------------------------------------------------------------------------


def test_switching_off_says_so_and_leaves_no_connection(home: Household) -> None:
    _, token = home.phone()

    async def test() -> None:
        async with reachable(home) as there, opened(home, token) as mine:
            address = f"ws://127.0.0.1:{there.port}"
            await there.client.put(
                "/api/control/relay", json={"shown": address, "address": address, "enabled": False}
            )
            assert await mine.hear() == {"type": "ended", "reason": "stopped"}
            await mine.closed()
            await until(lambda: not there.relay._cores)

    run(test)


def test_a_session_ends_in_time_after_its_last_answer(
    home: Household, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, token = home.phone()
    time_up, late = asyncio.Event(), asyncio.Event()
    waits: list[float] = []

    async def first(one: asyncio.Future[Any], other: asyncio.Future[Any], seconds: float) -> None:
        """The clock of the test: only the session's own time runs out, and only when it is told to."""
        waits.append(seconds)
        if len(waits) == 1:
            up = asyncio.create_task(time_up.wait())
            await asyncio.wait({one, other, up}, return_when=asyncio.FIRST_COMPLETED)
            up.cancel()
            return
        late.set()
        await asyncio.wait({one, other}, return_when=asyncio.FIRST_COMPLETED)

    monkeypatch.setattr(channels, "_first", first)

    async def test() -> None:
        chat, asked, go_on = slow_chat(home)
        async with reachable(home, chat=chat), opened(home, token) as mine:
            number = await mine.ask("POST", "/api/app/chat", {"text": "Hallo"})
            await asked.wait()
            time_up.set()
            await late.wait()
            go_on.set()
            answer = await mine.hear()
            assert (answer["type"], answer["to"], answer["status"]) == ("answer", number, 200)
            assert await mine.hear() == {"type": "ended", "reason": "expired"}
        assert 590 < waits[0] <= 600 and waits[1] == 120

    run(test)


def test_a_frame_that_does_not_fit_ends_the_session_without_a_word(home: Household) -> None:
    _, token = home.phone()

    async def test() -> None:
        async with reachable(home) as there, opened(home, token) as mine:
            await mine.socket.send(b"\x01\x03" + bytes(400))
            assert await mine.closed() == 4410
            [core] = there.relay._cores.values()
            await until(lambda: not any(phone.channels for phone in core.phones.values()))

    run(test)


def test_another_version_is_named(home: Household) -> None:
    _, token = home.phone()

    async def test() -> None:
        async with reachable(home):
            found = RelayBook(home.store).access(token_hash(token))
            assert found is not None
            async with connect(f"{found.address}/v1/phone", proxy=None) as socket:
                await socket.send(json.dumps({"v": 1, "route": found.route, "access": found.access}))
                await socket.recv()
                await socket.send(b"\x02\x01" + bytes(65))
                with pytest.raises(ConnectionClosed):
                    await asyncio.wait_for(socket.recv(), 10)
                assert socket.close_code == 4406

    run(test)


def test_an_answer_that_is_too_large_is_an_error_and_the_session_goes_on(home: Household) -> None:
    _, token = home.phone()
    for number in range(1000):
        home.store.add_memory(home.owner.id, "fact", f"{number} " + "x" * 1100, "test")

    async def test() -> None:
        async with reachable(home), opened(home, token) as mine:
            assert (await mine.get("GET", "/api/app/memories"))[0] == 500
            assert (await mine.get("GET", "/api/app/me"))[0] == 200

    run(test)


def test_a_large_answer_arrives_whole(home: Household) -> None:
    _, token = home.phone()
    for number in range(500):
        home.store.add_memory(home.owner.id, "fact", f"{number} " + "ü" * 400, "test")

    async def test() -> None:
        async with reachable(home), opened(home, token) as mine:
            status, memories = await mine.get("GET", "/api/app/memories")
            assert status == 200 and len(memories) == 500

    run(test)


# A relay that takes the answers slowly ----------------------------------------------------------------


class Line:
    """The core's end of a channel by hand. The relay takes what is sent only while there is room."""

    def __init__(self) -> None:
        self.inbox: asyncio.Queue[bytes] = asyncio.Queue()
        self.pieces: list[bytes] = []
        self.room = asyncio.Event()
        self.room.set()
        self.aborted = False
        self.transport = SimpleNamespace(abort=self._abort)

    def _abort(self) -> None:
        self.aborted = True

    async def recv(self) -> bytes:
        return await self.inbox.get()

    async def send(self, piece: bytes) -> None:
        self.pieces.append(piece)  # The library writes at once and then waits for room.
        await self.room.wait()

    async def frame(self) -> bytes:
        """The next whole frame."""
        whole = b""
        while True:
            await until(lambda: self.pieces)
            piece = self.pieces.pop(0)
            whole += piece[1:]
            if piece[:1] == b"\x01":
                return whole


@contextlib.asynccontextmanager
async def by_hand(
    household: Household, token: str, size: int
) -> AsyncIterator[tuple[Line, SyntheticPhone, channels.PhoneChannel, asyncio.Task[None], list[str]]]:
    """An open session over such a line. Every request is answered at once with so many bytes."""
    asked: list[str] = []

    async def answer(scope: Any, _receive: Any, send: Any) -> None:
        asked.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"x" * size})

    household.give_identity()
    assert household.store.path is not None
    line, phone = Line(), SyntheticPhone(household.fingerprint)
    gate = Gate(household.store, answer)
    channel = channels.PhoneChannel(line, gate, identity.load(household.store.path), set())  # type: ignore[arg-type]
    serving = asyncio.create_task(channel.run())
    line.inbox.put_nowait(phone.hello)
    phone.accept(await line.frame())
    book = RelayBook(household.store)
    book.save("wss://relay.example.org", True, shown="")
    found = book.access(token_hash(token))
    assert found is not None
    line.inbox.put_nowait(phone.open(token, found.access))
    assert phone.read(await line.frame()) == {"type": "opened"}
    try:
        yield line, phone, channel, serving, asked
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)


async def settled() -> None:
    """Everything that can go on without the test has done so."""
    for _ in range(300):
        await asyncio.sleep(0)


def test_an_answer_keeps_its_place_until_the_relay_has_taken_it(home: Household) -> None:
    _, token = home.phone()

    async def test() -> None:
        async with by_hand(home, token, 200_000) as (line, phone, _channel, _serving, asked):
            line.room.clear()
            for _ in range(12):
                line.inbox.put_nowait(phone.request("GET", "/api/app/me"))
            await settled()
            assert len(asked) == 4, "No more answers than places wait in memory"
            line.room.set()
            answers = [phone.read(await line.frame()) for _ in range(12)]
            assert sorted(answer["to"] for answer in answers) == list(range(1, 13))

    run(test)


@pytest.mark.parametrize("broken", [True, False], ids=["a broken frame", "cancelled"])
def test_an_end_while_the_relay_takes_nothing_does_not_wait_for_it(home: Household, broken: bool) -> None:
    _, token = home.phone()

    async def test() -> None:
        async with by_hand(home, token, 10) as (line, phone, _channel, serving, _asked):
            line.room.clear()
            line.inbox.put_nowait(phone.request("GET", "/api/app/me"))
            await until(lambda: line.pieces)
            if broken:
                line.inbox.put_nowait(b"x" * 64)
            else:
                serving.cancel()
            await asyncio.wait({serving}, timeout=5)
            assert serving.done() and line.aborted

    run(test)


@pytest.mark.parametrize("size", [10, 200_000])
def test_a_relay_that_takes_nothing_ends_the_session(
    home: Household, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    _, token = home.phone()

    async def test() -> None:
        async with by_hand(home, token, size) as (line, phone, _channel, serving, _asked):
            monkeypatch.setattr(channels, "_SEND_SECONDS", 0.01, raising=False)
            monkeypatch.setattr(channels, "_LAST_SECONDS", 0.01)
            line.room.clear()
            line.inbox.put_nowait(phone.request("GET", "/api/app/me"))
            await asyncio.wait_for(serving, 5)
            assert line.aborted

    run(test)


@pytest.mark.parametrize("noticed", [True, False])
def test_no_further_piece_of_an_answer_follows_the_end_of_a_pairing(home: Household, noticed: bool) -> None:
    paired, token = home.phone()

    async def test() -> None:
        async with by_hand(home, token, 200_000) as (line, phone, channel, serving, _asked):
            line.room.clear()
            line.inbox.put_nowait(phone.request("GET", "/api/app/me"))
            await settled()
            assert [piece[:1] for piece in line.pieces] == [b"\x00"]
            home.store.remove_phone(paired.id)
            if noticed:  # Then the session does not wait for the relay either.
                channel.look()
                await settled()
                assert serving.done()
            line.room.set()
            await asyncio.wait_for(serving, 5)
            await settled()
            assert len(line.pieces) == 1 and line.aborted

    run(test)


def test_an_answer_that_is_already_out_is_followed_by_the_last_word(home: Household) -> None:
    paired, token = home.phone()

    async def test() -> None:
        async with by_hand(home, token, 10) as (line, phone, channel, serving, _asked):
            line.room.clear()
            line.inbox.put_nowait(phone.request("GET", "/api/app/me"))
            await settled()
            home.store.remove_phone(paired.id)
            channel.look()
            line.room.set()
            await asyncio.wait_for(serving, 5)
            assert phone.read(await line.frame())["type"] == "answer"
            assert phone.read(await line.frame()) == {"type": "ended", "reason": "unpaired"}
            assert not line.pieces and not line.aborted

    run(test)


# One phone and the others ----------------------------------------------------------------------------


def test_a_phone_that_asks_for_too_much_waits_and_nobody_else_does(home: Household) -> None:
    _, greedy = home.phone()
    _, modest = home.phone()

    async def test() -> None:
        chat, _asked, go_on = slow_chat(home)
        count = 0
        think = chat.reply

        async def counted(*args: Any, **more: Any) -> Any:
            nonlocal count
            count += 1
            return await think(*args, **more)

        chat.reply = counted  # type: ignore[method-assign]
        async with (
            reachable(home, chat=chat),
            opened(home, greedy) as first,
            opened(home, greedy) as second,
            opened(home, modest) as other,
        ):
            for connection in (first, second):
                for _ in range(6):
                    await connection.ask("POST", "/api/app/chat", {"text": "Hallo"})
            await until(lambda: count == 4)
            assert (await other.get("GET", "/api/app/me"))[0] == 200, "While the greedy one still waits"
            assert count == 4
            go_on.set()
            for connection in (first, second):
                assert sorted([(await connection.hear())["to"] for _ in range(6)]) == [1, 2, 3, 4, 5, 6]

    run(test)


def test_two_instances_at_one_relay_stay_apart(home: Household, tmp_path: Path) -> None:
    office = Household(tmp_path / "office", "Robin")
    _, alex = home.phone()
    _, robin = office.phone()

    async def test() -> None:
        async with reachable(home, office) as there:
            async with opened(home, alex) as first, opened(office, robin) as second:
                assert (await first.get("GET", "/api/app/me"))[1]["person"]["name"] == "Alex"
                assert (await second.get("GET", "/api/app/me"))[1]["person"]["name"] == "Robin"
            # With the access of one and the token of the other nothing opens.
            async with away(home, alex, says=robin) as wrong:
                assert await wrong.hear() == {"type": "ended", "reason": "unpaired"}
            found = RelayBook(office.store).access(token_hash(robin))
            own = RelayBook(home.store).access(token_hash(alex))
            assert found is not None and own is not None and found.route != own.route
            async with connect(f"{own.address}/v1/phone", proxy=None) as socket:
                crossed = {"v": 1, "route": replace(found, route=own.route).route, "access": found.access}
                await socket.send(json.dumps(crossed))
                with pytest.raises(ConnectionClosed):
                    await asyncio.wait_for(socket.recv(), 10)
                assert socket.close_code == 4404
            assert (
                hashlib.sha256(found.access.encode()).hexdigest() not in there.relay._cores[own.route].phones
            )

    run(test)
