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

from pebbo.app import create_app
from pebbo.chat import ChatModel, TextChat
from pebbo.delivery import delivery_for
from pebbo.phones import token_hash
from pebbo.relay import Relay, RelayLimits
from pebbo.remote import channel as channels
from pebbo.remote.gate import may_pass
from pebbo.remote.link import RelayLink
from pebbo.remote.storage import RelayBook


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
        await socket.send(phone.open(says or token))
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
            book.save(f"ws://127.0.0.1:{port}", True)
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
            async with asyncio.timeout(1):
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
            await there.client.put("/api/control/relay", json={"address": address, "enabled": False})
            assert await mine.hear() == {"type": "ended", "reason": "stopped"}
            await mine.closed()
            await until(lambda: not there.relay._cores)

    run(test)


def test_a_session_ends_in_time_after_its_last_answer(
    home: Household, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, token = home.phone()
    monkeypatch.setattr(channels.PhoneChannel.__init__, "__kwdefaults__", {"seconds": 1})

    async def test() -> None:
        chat, asked, go_on = slow_chat(home)
        async with reachable(home, chat=chat), opened(home, token) as mine:
            number = await mine.ask("POST", "/api/app/chat", {"text": "Hallo"})
            await asked.wait()
            await asyncio.sleep(1.2)
            go_on.set()
            answer = await mine.hear()
            assert (answer["type"], answer["to"], answer["status"]) == ("answer", number, 200)
            assert await mine.hear() == {"type": "ended", "reason": "expired"}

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
            async with asyncio.timeout(3):
                assert (await other.get("GET", "/api/app/me"))[0] == 200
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
