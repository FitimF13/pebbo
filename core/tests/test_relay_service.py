"""The standalone relay, served for real on this computer's loopback address.

Two made-up instances, made-up phones and strangers. The frames are any bytes: the relay does not
know what they are. What they protect is tested in test_relay_session.py.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import hashlib
import json
import logging
import secrets
import socket
import subprocess
import sys
import urllib.request
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import starlette
import uvicorn
from relay_phone import SyntheticPhone
from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from pebbo.identity import Identity
from pebbo.relay import Closed, Relay, RelayLimits, relay_app
from pebbo.relay.__main__ import SERVER_OPTIONS, SettingsError, settings
from pebbo.relay.limits import CORE_FRAME_BYTES, PHONE_FRAME_BYTES
from pebbo.relay.service import _Over, _Visitors
from pebbo.remote.session import CoreSession, Opened

PACKAGE = Path(__file__).parents[1] / "src" / "pebbo" / "relay"
READY = {"v": 1, "ready": True}
FAST = RelayLimits(join_timeout=0.4, core_timeout=0.4)


def hashed(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class Instance:
    """A made-up core as the relay sees it."""

    def __init__(self) -> None:
        self.route, self.key = secrets.token_urlsafe(16), secrets.token_urlsafe(32)
        self.accesses = [secrets.token_urlsafe(32) for _ in range(2)]


HOME, OFFICE = Instance(), Instance()


class Running:
    def __init__(self, port: int) -> None:
        self.port = port

    @contextlib.asynccontextmanager
    async def join(self, path: str, first: Any) -> AsyncIterator[ClientConnection]:
        address = f"ws://127.0.0.1:{self.port}/v1/{path}"
        async with connect(address, proxy=None, max_size=CORE_FRAME_BYTES, compression=None) as websocket:
            await websocket.send(first if isinstance(first, str | bytes) else json.dumps(first))
            yield websocket

    @contextlib.asynccontextmanager
    async def core(self, who: Instance, accesses: list[str] | None = None) -> AsyncIterator[ClientConnection]:
        async with self.join("core", {"v": 1, "route": who.route, "key": who.key}) as websocket:
            assert await said(websocket) == READY
            await name(websocket, who.accesses if accesses is None else accesses)
            yield websocket

    def phone(self, who: Instance, access: str | None = None) -> Any:
        return self.join("phone", {"v": 1, "route": who.route, "access": access or who.accesses[0]})

    @contextlib.asynccontextmanager
    async def pipe(
        self, core: ClientConnection, who: Instance, access: str | None = None
    ) -> AsyncIterator[tuple[ClientConnection, ClientConnection]]:
        """A phone and the core's connection for it."""
        async with self.phone(who, access) as phone:
            ticket = (await said(core))["open"]
            async with self.join("channel", {"v": 1, "ticket": ticket}) as channel:
                assert await said(channel) == READY
                assert await said(phone) == READY
                yield phone, channel


async def said(websocket: ClientConnection) -> Any:
    message = await asyncio.wait_for(websocket.recv(), 5)
    return json.loads(message) if isinstance(message, str) else message


async def name(core: ClientConnection, accesses: list[str]) -> None:
    await core.send(json.dumps({"phones": [hashed(access) for access in accesses]}))
    await asyncio.sleep(0.05)  # The relay does not answer to it.


async def closed(websocket: ClientConnection) -> int:
    with pytest.raises(ConnectionClosed):
        while True:
            await asyncio.wait_for(websocket.recv(), 5)
    return websocket.close_code or 0


def serve(test: Callable[[Running], Awaitable[None]], limits: RelayLimits | None = None) -> None:
    async def run() -> None:
        relay = Relay({each.route: hashed(each.key) for each in (HOME, OFFICE)}, limits)
        server = uvicorn.Server(uvicorn.Config(relay_app(relay), **SERVER_OPTIONS, lifespan="off"))
        with socket.create_server(("127.0.0.1", 0)) as listener:
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            while not server.started:
                await asyncio.sleep(0.01)
            try:
                await asyncio.wait_for(test(Running(listener.getsockname()[1])), 30)
            finally:
                server.should_exit = True
                await serving
        # Nothing stays behind.
        assert not relay._cores and not relay._waiting and not relay._visitors._waiting

    asyncio.run(run())


# Passing on ---------------------------------------------------------------------------------------


def test_a_protected_session_passes_through_unchanged() -> None:
    identity = Identity.generate()

    async def test(relay: Running) -> None:
        async with relay.core(HOME) as core, relay.pipe(core, HOME) as (phone, channel):
            known = SyntheticPhone(identity.fingerprint)
            await phone.send(known.hello)
            session = CoreSession(identity, await said(channel))
            await channel.send(b"\x01" + session.offer)
            known.accept(await said(phone))
            await phone.send(known.open("synthetic-token", "a" * 43))
            assert session.receive(await said(channel)) == Opened("synthetic-token", "a" * 43)
            await channel.send(b"\x01" + session.opened())
            assert known.read(await said(phone)) == {"type": "opened"}

    serve(test)


def test_the_largest_frames_pass_and_larger_ones_end_the_connection() -> None:
    large = secrets.token_bytes(CORE_FRAME_BYTES)
    pieces = [large[at : at + PHONE_FRAME_BYTES] for at in range(0, len(large), PHONE_FRAME_BYTES)]

    async def test(relay: Running) -> None:
        async with relay.core(HOME) as core:
            async with relay.pipe(core, HOME) as (phone, channel):
                await phone.send(large[:PHONE_FRAME_BYTES])
                assert await said(channel) == large[:PHONE_FRAME_BYTES]
                for piece in pieces[:-1]:
                    await channel.send(b"\x00" + piece)
                await channel.send(b"\x01" + pieces[-1])
                assert await said(phone) == large
                for piece in [*pieces, b"x"]:
                    await channel.send(b"\x00" + piece)
                assert await closed(phone) == Closed.TOO_LARGE
            async with relay.pipe(core, HOME) as (phone, channel):
                await phone.send(b"x" * (PHONE_FRAME_BYTES + 1))
                assert await closed(phone) == Closed.TOO_LARGE
                assert await closed(channel) == Closed.TOO_LARGE

    serve(test)


@pytest.mark.parametrize("piece", ["text", b"", b"\x01", b"\x02x"])
def test_anything_but_a_piece_of_a_frame_ends_the_channel(piece: str | bytes) -> None:
    async def test(relay: Running) -> None:
        async with relay.core(HOME) as core, relay.pipe(core, HOME) as (phone, channel):
            await channel.send(piece)
            assert await closed(phone) == Closed.INVALID

    serve(test)


def test_text_of_a_phone_ends_its_connection() -> None:
    async def test(relay: Running) -> None:
        async with relay.core(HOME) as core, relay.pipe(core, HOME) as (phone, _channel):
            await phone.send("text")
            assert await closed(phone) == Closed.INVALID

    serve(test)


def test_both_sides_learn_that_the_other_one_went() -> None:
    async def test(relay: Running) -> None:
        async with relay.core(HOME) as core:
            async with relay.pipe(core, HOME) as (phone, channel):
                await phone.close()
                assert await closed(channel) == Closed.ENDED
            for code, told in ((1000, Closed.ENDED), (Closed.VERSION, Closed.VERSION), (4401, Closed.ENDED)):
                async with relay.pipe(core, HOME) as (phone, channel):
                    await channel.close(code)
                    assert await closed(phone) == told

    serve(test)


# Who may come -------------------------------------------------------------------------------------


def test_a_phone_reaches_only_the_instance_that_named_it() -> None:
    async def test(relay: Running) -> None:
        async with relay.core(HOME) as home, relay.core(OFFICE) as office:
            async with relay.pipe(home, HOME) as (one, first), relay.pipe(office, OFFICE) as (two, second):
                await one.send(b"home")
                await two.send(b"office")
                assert (await said(first), await said(second)) == (b"home", b"office")
            async with relay.phone(OFFICE, HOME.accesses[0]) as phone:
                assert await closed(phone) == Closed.UNAVAILABLE

    serve(test)


def test_a_phone_is_not_told_why_it_cannot_come() -> None:
    async def test(relay: Running) -> None:
        async with relay.core(HOME, HOME.accesses[:1]):
            for who, access in ((HOME, HOME.accesses[1]), (OFFICE, OFFICE.accesses[0]), (Instance(), None)):
                async with relay.phone(who, access) as phone:
                    assert await closed(phone) == Closed.UNAVAILABLE
                    assert phone.close_reason == ""

    serve(test)


def test_a_core_needs_the_route_and_the_key_of_the_same_instance() -> None:
    async def test(relay: Running) -> None:
        for route, key in ((HOME.route, OFFICE.key), (Instance().route, HOME.key), (HOME.route, "ü"), (1, 2)):
            async with relay.join("core", {"v": 1, "route": route, "key": key}) as core:
                assert await closed(core) == Closed.REFUSED

    serve(test)


def test_a_phone_that_is_no_longer_named_is_cut_off_at_once() -> None:
    async def test(relay: Running) -> None:
        async with (
            relay.core(HOME) as core,
            relay.pipe(core, HOME, HOME.accesses[0]) as (removed, channel),
            relay.pipe(core, HOME, HOME.accesses[1]) as (kept, other),
        ):
            await name(core, HOME.accesses[1:])
            assert await closed(removed) == Closed.ENDED
            assert await closed(channel) == Closed.ENDED
            await kept.send(b"still here")
            assert await said(other) == b"still here"
            async with relay.phone(HOME, HOME.accesses[0]) as phone:
                assert await closed(phone) == Closed.UNAVAILABLE

    serve(test)


def test_a_newer_core_takes_over_and_phones_go_with_their_core() -> None:
    async def test(relay: Running) -> None:
        async with relay.core(HOME) as earlier, relay.pipe(earlier, HOME) as (phone, _channel):  # noqa: SIM117
            async with relay.core(HOME) as newer:
                assert await closed(earlier) == Closed.REPLACED
                assert await closed(phone) == Closed.UNAVAILABLE
                async with relay.pipe(newer, HOME) as (phone, channel):
                    await phone.send(b"x")
                    assert await said(channel) == b"x"
                    await newer.close()
                    assert await closed(phone) == Closed.UNAVAILABLE

    serve(test)


def test_a_ticket_works_once_and_only_while_the_phone_waits() -> None:
    async def test(relay: Running) -> None:
        async with relay.core(HOME) as core:
            async with relay.phone(HOME) as phone:
                ticket = (await said(core))["open"]
                async with (
                    relay.join("channel", {"v": 1, "ticket": ticket}) as channel,
                    relay.join("channel", {"v": 1, "ticket": ticket}) as again,
                ):
                    ends = [asyncio.create_task(said(each)) for each in (channel, again)]
                    results = await asyncio.gather(*ends, return_exceptions=True)
                    assert results.count(READY) == 1
                    assert await said(phone) == READY
            async with relay.phone(HOME) as phone:
                ticket = (await said(core))["open"]
                assert await closed(phone) == Closed.UNAVAILABLE  # The core did not come.
                async with relay.join("channel", {"v": 1, "ticket": ticket}) as late:
                    assert await closed(late) == Closed.UNAVAILABLE

    serve(test, FAST)


@pytest.mark.parametrize("path", ["core", "phone", "channel"])
def test_a_first_message_that_does_not_fit_ends_the_connection(path: str) -> None:
    credentials = {
        "core": {"route": HOME.route, "key": HOME.key},
        "phone": {"route": HOME.route, "access": HOME.accesses[0]},
        "channel": {"ticket": "x"},
    }[path]
    cases: list[tuple[Any, Closed]] = [
        (b"bytes", Closed.INVALID),
        ("no json", Closed.INVALID),
        ("[" * 4000, Closed.INVALID),
        ([], Closed.INVALID),
        ({"v": 1}, Closed.INVALID),
        ({"v": 1, **credentials, "more": 1}, Closed.INVALID),
        ({"v": 2, **credentials}, Closed.VERSION),
        ({"v": 1, "x": "x" * 5000}, Closed.TOO_LARGE),
    ]

    async def test(relay: Running) -> None:
        for first, code in cases:
            async with relay.join(path, first) as websocket:
                assert await closed(websocket) == code

    serve(test)


@pytest.mark.parametrize("phones", ["x", [1], ["x"], [hashed(str(n)) for n in range(33)]])
def test_a_list_of_phones_that_does_not_fit_ends_the_core(phones: Any) -> None:
    async def test(relay: Running) -> None:
        async with relay.core(HOME) as core:
            await core.send(json.dumps({"phones": phones}))
            assert await closed(core) == Closed.INVALID

    serve(test)


# Nobody locks others out ----------------------------------------------------------------------------


def test_one_phone_has_two_connections_and_takes_none_from_another() -> None:
    async def test(relay: Running) -> None:
        async with relay.core(HOME) as core, relay.pipe(core, HOME, HOME.accesses[1]) as (other, channel):  # noqa: SIM117
            async with (
                relay.pipe(core, HOME) as (first, _1),
                relay.pipe(core, HOME) as (second, _2),
                relay.pipe(core, HOME) as (third, last),
            ):
                assert await closed(first) == Closed.ENDED
                for phone, end in ((second, _2), (third, last), (other, channel)):
                    await phone.send(b"x")
                    assert await said(end) == b"x"

    serve(test)


def test_a_phone_that_connects_too_often_waits_and_others_do_not() -> None:
    async def test(relay: Running) -> None:
        async with relay.core(HOME) as core:
            for _ in range(3):
                async with relay.pipe(core, HOME):
                    pass
            async with relay.phone(HOME) as phone:
                assert await closed(phone) == Closed.BUSY
            async with relay.pipe(core, HOME, HOME.accesses[1]):
                pass

    serve(test, RelayLimits(joins=3))


def test_a_phone_that_does_not_read_or_sends_too_much_slows_only_itself() -> None:
    limits = RelayLimits(up_rate=1000, up_burst=PHONE_FRAME_BYTES + 1024)

    async def test(relay: Running) -> None:
        async with (
            relay.core(HOME) as core,
            relay.pipe(core, HOME) as (greedy, slow),
            relay.pipe(core, HOME, HOME.accesses[1]) as (other, quick),
        ):
            await greedy.send(b"x" * PHONE_FRAME_BYTES)
            assert len(await said(slow)) == PHONE_FRAME_BYTES
            await greedy.send(b"next")
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(slow.recv(), 0.5)
            await other.send(b"x")
            assert await said(quick) == b"x"

    serve(test, limits)


def test_strangers_have_places_of_their_own() -> None:
    limits = replace(FAST, max_visitors_per_address=2, join_timeout=1.5)

    async def test(relay: Running) -> None:
        address = f"ws://127.0.0.1:{relay.port}/v1/phone"
        async with relay.core(HOME) as core, relay.pipe(core, HOME) as (phone, channel):  # noqa: SIM117
            async with connect(address, proxy=None) as one, connect(address, proxy=None) as two:
                with pytest.raises(Exception, match="403"):
                    await connect(address, proxy=None)
                # Whoever is known already notices nothing.
                await phone.send(b"x")
                assert await said(channel) == b"x"
                assert await closed(one) == Closed.TIMEOUT
                assert await closed(two) == Closed.TIMEOUT

    serve(test, limits)


def test_a_crowd_gives_its_places_to_others() -> None:
    async def test() -> None:
        visitors = _Visitors(RelayLimits(max_visitors=4, max_visitors_per_address=3))
        with contextlib.ExitStack() as places:
            crowd = [places.enter_context(visitors.place("192.0.2.1")) for _ in range(3)]
            with pytest.raises(_Over):
                places.enter_context(visitors.place("192.0.2.1"))
            single = places.enter_context(visitors.place("192.0.2.2"))
            places.enter_context(visitors.place("192.0.2.3"))
            assert [gone.done() for gone in [*crowd, single]] == [True, False, False, False]
            places.enter_context(visitors.place("192.0.2.4"))
            assert [gone.done() for gone in [*crowd, single]] == [True, True, False, False]
            with pytest.raises(_Over):  # Everyone has one now, so nobody has to go.
                places.enter_context(visitors.place("192.0.2.5"))
        assert not visitors._waiting

    asyncio.run(test())


def test_a_connection_ends_by_time() -> None:
    async def test(relay: Running) -> None:
        async with relay.core(HOME) as core, relay.pipe(core, HOME) as (phone, channel):
            assert await closed(phone) == Closed.TIMEOUT
            assert await closed(channel) == Closed.TIMEOUT

    serve(test, RelayLimits(max_channel_seconds=0.3))


# Standing alone -------------------------------------------------------------------------------------


def test_nothing_that_passes_is_in_the_logs_or_the_health(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, "pebbo.relay")

    async def test(relay: Running) -> None:
        async with relay.core(HOME) as core, relay.pipe(core, HOME) as (phone, channel):
            await phone.send(b"sealed bytes")
            await said(channel)

            def ask() -> bytes:
                with urllib.request.urlopen(f"http://127.0.0.1:{relay.port}/v1/health") as answer:
                    return bytes(answer.read())

            assert json.loads(await asyncio.to_thread(ask)) == {"status": "ok"}

    serve(test)
    lines = [record.getMessage() for record in caplog.records if record.name == "pebbo.relay"]
    assert "relay event=core_connected" in lines
    for secret in (HOME.route, HOME.key, *HOME.accesses, hashed(HOME.accesses[0]), "sealed", "127.0.0.1"):
        assert not any(secret in line for line in lines)


def test_an_unexpected_error_says_only_its_type(caplog: pytest.LogCaptureFixture) -> None:
    class Broken:
        client = None

        async def accept(self) -> None:
            raise ValueError("private text")

        async def close(self, code: int) -> None:
            raise WebSocketDisconnect(code)

    asyncio.run(Relay({}).phone(Broken()))  # type: ignore[arg-type]
    assert "type=ValueError" in caplog.text
    assert "private text" not in caplog.text


def test_the_package_needs_only_starlette_and_itself() -> None:
    for file in PACKAGE.glob("*.py"):
        found: set[str] = set()
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found |= {alias.name for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0
                found.add(node.module or "")
        outside = {
            module
            for module in found
            if module.split(".")[0] not in {*sys.stdlib_module_names, "starlette"}
            and not module.startswith("pebbo.relay")
        }
        # Only the command serves it.
        assert outside == ({"uvicorn"} if file.name == "__main__.py" else set()), file.name


def test_importing_it_loads_nothing_of_the_core() -> None:
    code = (
        "import sys; sys.path[:0] = sys.argv[1:]; import pebbo.relay; "
        "print([n for n in sys.modules if n.startswith('pebbo.') and not n.startswith('pebbo.relay')"
        " or n in ('uvicorn', 'websockets', 'cryptography', 'sqlite3', 'loguru')])"
    )
    paths = [str(PACKAGE.parents[1]), str(Path(starlette.__file__).parents[1])]
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-S", "-c", code, *paths], capture_output=True, text=True, timeout=60
    )
    assert (done.stdout.strip(), done.returncode) == ("[]", 0), done.stderr
    for file in PACKAGE.parent.glob("**/*.py"):
        if PACKAGE not in file.parents:
            assert "pebbo.relay" not in file.read_text(encoding="utf-8"), file.name


# Settings -------------------------------------------------------------------------------------------

ADMITTED = {"PEBBO_RELAY_INSTANCES": f"{HOME.route}:{hashed(HOME.key)} {OFFICE.route}:{hashed(OFFICE.key)}"}
TLS = {"PEBBO_RELAY_CERTIFICATE": "relay.pem", "PEBBO_RELAY_KEY": "relay.key"}


def test_the_settings_serve_this_computer_unless_told_otherwise() -> None:
    instances, options = settings(ADMITTED)
    assert instances == {each.route: hashed(each.key) for each in (HOME, OFFICE)}
    assert (options["host"], options["port"], options["proxy_headers"]) == ("127.0.0.1", 8443, False)
    _, options = settings({**ADMITTED, **TLS, "PEBBO_RELAY_HOST": "0.0.0.0"})  # noqa: S104 - not bound
    assert options["ssl_certfile"] == "relay.pem"
    _, options = settings({**ADMITTED, "PEBBO_RELAY_HOST": "10.0.0.2", "PEBBO_RELAY_PROXY": "10.0.0.1"})
    assert (options["proxy_headers"], options["forwarded_allow_ips"]) == (True, "10.0.0.1")


@pytest.mark.parametrize(
    "changed",
    [
        {"PEBBO_RELAY_INSTANCES": ""},
        {"PEBBO_RELAY_INSTANCES": f"{HOME.route}:{HOME.key}"},
        {"PEBBO_RELAY_INSTANCES": f"{HOME.route}:{'a' * 64} {HOME.route}:{'b' * 64}"},
        {"PEBBO_RELAY_HOST": "0.0.0.0"},  # noqa: S104 - refused
        {"PEBBO_RELAY_HOST": "relay.example.org"},
        {"PEBBO_RELAY_PORT": "0"},
        {"PEBBO_RELAY_PORT": "x"},
        {"PEBBO_RELAY_PROXY": "*"},
        {"PEBBO_RELAY_CERTIFICATE": "relay.pem"},
    ],
)
def test_settings_that_do_not_fit_are_refused_without_repeating_them(changed: dict[str, str]) -> None:
    with pytest.raises(SettingsError) as refused:
        settings({**ADMITTED, **changed})
    assert HOME.key not in str(refused.value)


@pytest.mark.parametrize("change", [{"max_phones": 0}, {"joins": 1.5}, {"up_burst": 10}, {"down_burst": 10}])
def test_limits_have_to_make_sense(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="limit"):
        RelayLimits(**change)
