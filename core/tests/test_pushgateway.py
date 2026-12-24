"""The standalone push gateway, against stand-in providers and inside the process only.

No listener is opened: requests reach the ASGI application directly, piece by piece, so the
tests see how much of a body the gateway asked for. People, instances, devices and ciphertext
are synthetic.
"""

import ast
import asyncio
import base64
import dataclasses
import json
import logging
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable, Iterator
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest
import starlette
from starlette.types import ASGIApp, Message

from pebbo.pushgateway import (
    PROVIDERS,
    GatewayLimits,
    IssuedGrant,
    Outcome,
    ProviderResult,
    ProviderStatus,
    PushGateway,
    PushRequest,
    SendResult,
    gateway_app,
)
from pebbo.pushgateway.fakes import FakeProvider, local_test_gateway
from pebbo.pushgateway.grants import GrantRefused

PACKAGE = Path(__file__).parents[1] / "src" / "pebbo" / "pushgateway"

HOME_A = "instance-household-a-01"
HOME_B = "instance-household-b-02"
PHONE_A = "apns-device-a-" + "a1" * 24
PHONE_B = "android-device-b:" + "b2" * 24
SEALED = bytes(range(256)) * 4
ENTRY = "entry-0000000000000001"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.fail_once_for: asyncio.Task[Any] | None = None

    def __call__(self) -> float:
        if self.fail_once_for is not None and asyncio.current_task() is self.fail_once_for:
            self.fail_once_for = None
            raise RuntimeError("synthetic clock failure")
        return self.now


class Naps:
    """Stands in for ``asyncio.sleep``: notes the pauses and lets a test act during one."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.taken: list[float] = []
        self.during: Callable[[], object] | None = None

    async def __call__(self, seconds: float) -> None:
        self.taken.append(seconds)
        self.clock.now += seconds
        if self.during is not None:
            self.during()


class Bench:
    """A gateway with stand-in providers and one grant for each of two households."""

    def __init__(self, **limits: Any) -> None:
        self.clock = Clock()
        self.naps = Naps(self.clock)
        self.gateway, self.fakes = local_test_gateway(
            GatewayLimits(**limits), clock=self.clock, sleep=self.naps
        )
        self.app = gateway_app(self.gateway)
        self.a = self.grant(HOME_A, "apns", PHONE_A)
        self.b = self.grant(HOME_B, "android", PHONE_B)

    def grant(self, instance: str, provider: str, target: str, ttl: float = 600) -> IssuedGrant:
        return self.gateway.grants.issue(instance=instance, provider=provider, target=target, ttl=ttl)

    @property
    def calls(self) -> int:
        return sum(len(fake.received) for fake in self.fakes.values())


def push(
    instance: str = HOME_A,
    provider: str = "apns",
    target: str = PHONE_A,
    entry: str = ENTRY,
    ttl: int = 60,
    ciphertext: bytes = SEALED,
    collapse: str | None = None,
) -> PushRequest:
    return PushRequest(
        instance=instance,
        provider=provider,
        entry=entry,
        ttl=ttl,
        target=target,
        ciphertext=ciphertext,
        collapse=collapse,
    )


def wire(**changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "v": 1,
        "instance": HOME_A,
        "provider": "apns",
        "target": PHONE_A,
        "id": ENTRY,
        "ciphertext": base64.b64encode(SEALED).decode(),
        "ttl": 60,
    }
    body.update(changes)
    return {key: value for key, value in body.items() if value is not ...}


@dataclasses.dataclass
class Reply:
    status: int
    headers: dict[str, str]
    text: str
    # How many pieces of the body the application asked for.
    consumed: int

    @property
    def json(self) -> Any:
        return json.loads(self.text)


async def call(
    app: ASGIApp,
    body: Any = None,
    *,
    credential: str | None = None,
    method: str = "POST",
    path: str = "/v1/send",
    headers: list[tuple[str, str]] | None = None,
    chunks: list[bytes | None] | None = None,
    length: bool = True,
    on_read: Callable[[], Awaitable[None]] | None = None,
) -> Reply:
    """One request to the application, as a server would hand it over. ``None`` never arrives."""
    if chunks is None:
        raw = body if isinstance(body, bytes) else json.dumps(wire() if body is None else body).encode()
        chunks = [raw]
    sent = [("content-type", "application/json")] if headers is None else list(headers)
    if credential is not None:
        sent.append(("authorization", f"Bearer {credential}"))
    if length and not any(name == "content-length" for name, _ in sent):
        sent.append(("content-length", str(sum(len(chunk or b"") for chunk in chunks))))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(name.encode(), value.encode()) for name, value in sent],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8443),
    }
    pending = list(chunks)
    consumed = 0
    answer: list[Message] = []

    async def receive() -> Message:
        nonlocal consumed
        if on_read is not None:
            await on_read()
        if not pending or pending[0] is None:
            await asyncio.Event().wait()
        consumed += 1
        chunk = pending.pop(0)
        return {"type": "http.request", "body": chunk, "more_body": bool(pending)}

    async def send(message: Message) -> None:
        answer.append(message)

    await app(scope, receive, send)
    start = next(message for message in answer if message["type"] == "http.response.start")
    text = b"".join(m.get("body", b"") for m in answer if m["type"] == "http.response.body").decode()
    return Reply(
        status=start["status"],
        headers={name.decode(): value.decode() for name, value in start["headers"]},
        text=text,
        consumed=consumed,
    )


def run[T](work: Awaitable[T]) -> T:
    async def main() -> T:
        return await work

    return asyncio.run(main())


@pytest.fixture
def lines(caplog: pytest.LogCaptureFixture) -> Iterator[Callable[[], str]]:
    """Everything the gateway logged, at the most talkative level."""
    caplog.set_level(logging.DEBUG, logger="pebbo.pushgateway")
    yield lambda: "\n".join(
        f"{record.getMessage()} {record.exc_info} {record.args}" for record in caplog.records
    )


def everything_kept(thing: object, seen: set[int] | None = None) -> Iterator[str | bytes]:
    """Every text and byte string reachable from an object's state."""
    seen = set() if seen is None else seen
    if id(thing) in seen:
        return
    seen.add(id(thing))
    if isinstance(thing, str | bytes):
        yield thing
    elif isinstance(thing, dict):
        for key, value in thing.items():
            yield from everything_kept(key, seen)
            yield from everything_kept(value, seen)
    elif isinstance(thing, list | tuple | set | frozenset):
        for item in thing:
            yield from everything_kept(item, seen)
    elif hasattr(thing, "__dict__") and not isinstance(thing, type):
        yield from everything_kept(vars(thing), seen)


# The boundary of the package


def test_the_package_imports_only_itself_and_a_few_libraries() -> None:
    allowed = {
        "asyncio",
        "base64",
        "binascii",
        "collections",
        "dataclasses",
        "enum",
        "hashlib",
        "hmac",
        "json",
        "logging",
        "math",
        "re",
        "secrets",
        "time",
        "typing",
        "starlette",
    }
    for file in sorted(PACKAGE.glob("**/*.py")):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0, f"{file.name} uses a relative import"
                names = [node.module or ""]
            else:
                continue
            for name in names:
                inside = name == "pebbo.pushgateway" or name.startswith("pebbo.pushgateway.")
                assert inside or name.split(".")[0] in allowed, f"{file.name} imports {name}"


def test_importing_the_gateway_loads_nothing_of_the_core(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PEBBO_TEST_SENTINEL", "synthetic")
    data_dir = tmp_path / "instance"
    data_dir.mkdir()
    env = {"PEBBO_DATA_DIR": str(data_dir)}
    if sys.platform == "win32":
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    # Start without site startup hooks. Deny socket creation itself, including for
    # Windows proactor operations, before loading any project or third-party module.
    code = """
import os
import sys

blocked = set()
def offline(event, args):
    if event.startswith("socket.") or event in ("subprocess.Popen", "os.system"):
        blocked.add(event)
        raise PermissionError("Network or process access during import")

sys.addaudithook(offline)
for event in ("socket.__new__", "socket.getaddrinfo", "socket.connect", "socket.sendto"):
    try:
        sys.audit(event)
    except PermissionError:
        continue
    raise AssertionError("No network guard before import")
blocked.clear()

expected = os.path.join(os.getcwd(), "instance")
if os.environ.get("PEBBO_DATA_DIR") != expected or "PEBBO_TEST_SENTINEL" in os.environ:
    raise AssertionError("Import must have its own data directory and settings")
if os.listdir(expected):
    raise AssertionError("Import data directory must start empty")

sys.path.extend(sys.argv[1:])
import pebbo.pushgateway, pebbo.pushgateway.fakes
if blocked:
    raise AssertionError("Import attempted a forbidden operation")
core = sorted(n for n in sys.modules if n.startswith("pebbo.") and not n.startswith("pebbo.pushgateway"))
others = ("sqlite3", "loguru", "httpx", "uvicorn", "fastapi")
print(core + sorted(n for n in others if n in sys.modules))
"""
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-S", "-c", code, PACKAGE.parents[1], Path(starlette.__file__).parents[1]],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"
    assert not list(data_dir.iterdir())


def test_nothing_in_the_core_knows_the_gateway() -> None:
    core = PACKAGE.parent
    for file in sorted(core.glob("**/*.py")):
        if PACKAGE not in file.parents:
            assert "pushgateway" not in file.read_text(encoding="utf-8"), file.name


# Off by default


def test_a_gateway_without_providers_sends_nothing() -> None:
    gateway = PushGateway()
    grant = gateway.grants.issue(instance=HOME_A, provider="apns", target=PHONE_A, ttl=60)
    assert gateway.health() == {
        "status": "disabled",
        "providers": {"apns": "disabled", "android": "disabled"},
    }
    assert run(gateway.submit(grant.credential, push())).outcome is Outcome.DISABLED
    reply = run(call(gateway_app(gateway), credential=grant.credential))
    assert (reply.status, reply.json) == (503, {"outcome": "disabled"})


def test_a_provider_that_is_switched_off_gets_nothing() -> None:
    bench = Bench()
    bench.gateway.disable("apns")
    assert run(bench.gateway.submit(bench.a.credential, push())).outcome is Outcome.DISABLED
    other = push(HOME_B, "android", PHONE_B)
    assert run(bench.gateway.submit(bench.b.credential, other)).outcome is Outcome.ACCEPTED
    assert bench.gateway.health() == {"status": "ok", "providers": {"apns": "disabled", "android": "ready"}}
    assert len(bench.fakes["apns"].received) == 0


def test_only_the_two_fixed_providers_exist() -> None:
    assert PROVIDERS == ("apns", "android")
    with pytest.raises(ValueError, match="Unknown provider"):
        PushGateway(providers={"https://push.example.invalid": FakeProvider()})


# Sending


def test_ciphertext_reaches_the_provider_unchanged_on_both_paths() -> None:
    bench = Bench()
    first = run(call(bench.app, wire(collapse="reminders"), credential=bench.a.credential))
    assert (first.status, first.json) == (200, {"outcome": "accepted"})
    assert first.headers["cache-control"] == "no-store"
    second = run(
        call(
            bench.app,
            wire(instance=HOME_B, provider="android", target=PHONE_B, ttl=30),
            credential=bench.b.credential,
        )
    )
    assert (second.status, second.json) == (200, {"outcome": "accepted"})
    (to_apple,) = bench.fakes["apns"].received
    (to_android,) = bench.fakes["android"].received
    assert (to_apple.target, to_apple.ciphertext, to_apple.ttl, to_apple.collapse) == (
        PHONE_A,
        SEALED,
        60,
        "reminders",
    )
    assert (to_android.target, to_android.ciphertext, to_android.ttl, to_android.collapse) == (
        PHONE_B,
        SEALED,
        30,
        None,
    )


@pytest.mark.parametrize(
    ("answer", "status", "outcome"),
    [
        (ProviderStatus.REJECTED, 422, "rejected"),
        (ProviderStatus.REFUSED, 502, "provider_refused"),
        (ProviderStatus.GONE, 410, "gone"),
    ],
)
def test_a_final_answer_of_the_provider_is_not_repeated(
    answer: ProviderStatus, status: int, outcome: str
) -> None:
    bench = Bench()
    bench.fakes["apns"].answer(answer)
    reply = run(call(bench.app, credential=bench.a.credential))
    assert (reply.status, reply.json) == (status, {"outcome": outcome})
    assert bench.calls == 1
    assert bench.naps.taken == []


def test_a_device_the_provider_no_longer_knows_loses_its_grant() -> None:
    bench = Bench()
    bench.fakes["apns"].answer(ProviderStatus.GONE)
    assert run(bench.gateway.submit(bench.a.credential, push())).outcome is Outcome.GONE
    assert run(bench.gateway.submit(bench.a.credential, push())).outcome is Outcome.UNAUTHORIZED
    assert bench.calls == 1


# Who may send


@pytest.mark.parametrize(
    "headers",
    [
        [],
        [("authorization", "Basic " + "x" * 43)],
        [("authorization", "Bearer")],
        [("authorization", "Bearer " + "x" * 43)],
        [("authorization", "Bearer " + "x" * 4000)],
        [("authorization", "Bearer {credential}"), ("authorization", "Bearer {credential}")],
    ],
)
def test_without_one_valid_credential_nothing_is_read(headers: list[tuple[str, str]]) -> None:
    bench = Bench()
    sent = [(name, value.format(credential=bench.a.credential)) for name, value in headers]
    sent.append(("content-type", "application/json"))
    reply = run(call(bench.app, headers=sent))
    assert (reply.status, reply.json) == (401, {"outcome": "unauthorized"})
    assert reply.headers["www-authenticate"] == "Bearer"
    assert reply.consumed == 0
    assert bench.calls == 0


def test_an_expired_and_a_revoked_grant_look_like_an_unknown_one() -> None:
    bench = Bench()
    short = bench.grant(HOME_A, "apns", PHONE_A, ttl=30)
    unknown = run(call(bench.app, credential="x" * 43))
    bench.clock.now += 30
    expired = run(call(bench.app, credential=short.credential))
    assert bench.gateway.grants.revoke(bench.a.grant_id)
    revoked = run(call(bench.app, credential=bench.a.credential))
    for reply in (expired, revoked):
        assert (reply.status, reply.text, reply.headers) == (401, unknown.text, unknown.headers)
        assert reply.consumed == 0
    assert bench.calls == 0
    assert not bench.gateway.grants.revoke(bench.a.grant_id)


@pytest.mark.parametrize(
    "request_of_b",
    [
        push(HOME_A, "apns", PHONE_A),
        push(HOME_B, "apns", PHONE_A),
        push(HOME_B, "android", PHONE_A),
        push(HOME_A, "android", PHONE_B),
        push(HOME_B, "apns", PHONE_B),
    ],
)
def test_a_grant_reaches_only_its_own_instance_provider_and_device(request_of_b: PushRequest) -> None:
    bench = Bench()
    assert run(bench.gateway.submit(bench.b.credential, request_of_b)).outcome is Outcome.FORBIDDEN
    as_wire = wire(instance=request_of_b.instance, provider=request_of_b.provider, target=request_of_b.target)
    reply = run(call(bench.app, as_wire, credential=bench.b.credential))
    assert (reply.status, reply.json) == (403, {"outcome": "forbidden"})
    assert bench.calls == 0


def test_two_households_do_not_affect_each_other() -> None:
    bench = Bench(rate_limit=2)
    second_phone = bench.grant(HOME_A, "android", PHONE_B)
    to_b = push(HOME_B, "android", PHONE_B)
    # The same entry id in two households is two entries.
    assert run(bench.gateway.submit(bench.a.credential, push())).outcome is Outcome.ACCEPTED
    assert run(bench.gateway.submit(bench.b.credential, to_b)).outcome is Outcome.ACCEPTED
    assert run(bench.gateway.submit(bench.a.credential, push())).outcome is Outcome.DUPLICATE
    # Household A used up its window and is then revoked as a whole. B notices neither.
    assert run(bench.gateway.submit(bench.a.credential, push())).outcome is Outcome.RATE_LIMITED
    assert bench.gateway.grants.revoke_instance(HOME_A) == 2
    assert run(bench.gateway.submit(second_phone.credential, push())).outcome is Outcome.UNAUTHORIZED
    again = push(HOME_B, "android", PHONE_B, entry="entry-0000000000000002")
    assert run(bench.gateway.submit(bench.b.credential, again)).outcome is Outcome.ACCEPTED
    assert (len(bench.fakes["apns"].received), len(bench.fakes["android"].received)) == (1, 2)


def test_grants_are_few_short_lived_and_well_formed() -> None:
    bench = Bench(max_grants=3, max_grant_ttl=600)
    issue = bench.gateway.grants.issue
    for refused in (
        {"provider": "fcm"},
        {"ttl": 601},
        {"ttl": 0},
        {"ttl": True},
        {"instance": "short"},
        {"target": "https://push.example.invalid/device"},
    ):
        with pytest.raises(GrantRefused) as error:
            issue(**{"instance": HOME_A, "provider": "apns", "target": PHONE_A, "ttl": 60, **refused})  # type: ignore[arg-type]
        assert not any(str(value) in str(error.value) for value in refused.values() if value is not True)
    third = bench.grant(HOME_A, "apns", PHONE_A, ttl=10)
    with pytest.raises(GrantRefused, match="Too many grants"):
        bench.grant(HOME_A, "apns", PHONE_A)
    # An expired grant makes room again.
    bench.clock.now += 10
    assert bench.gateway.grants.count() == 2
    assert bench.grant(HOME_A, "apns", PHONE_A).credential != third.credential


# Size and form


def test_a_declared_body_over_the_limit_is_never_read() -> None:
    bench = Bench()
    huge = [b"x" * 4096] * 64
    reply = run(call(bench.app, chunks=list(huge), credential=bench.a.credential))
    assert (reply.status, reply.json) == (413, {"outcome": "too_large"})
    assert reply.consumed == 0


def test_a_streamed_body_is_cut_off_at_the_limit() -> None:
    bench = Bench()
    # No Content-Length, and no valid request either: 64 pieces of 1 KiB against a limit of 8.
    pieces: list[bytes | None] = [b"\xff" * 1024] * 64
    reply = run(call(bench.app, chunks=pieces, credential=bench.a.credential, length=False))
    assert (reply.status, reply.json) == (413, {"outcome": "too_large"})
    assert reply.consumed == 9
    # A body that lies about its length is cut off just the same.
    lying = [("content-type", "application/json"), ("content-length", "100")]
    reply = run(call(bench.app, chunks=list(pieces), credential=bench.a.credential, headers=lying))
    assert (reply.status, reply.consumed) == (413, 9)
    assert bench.calls == 0


def test_a_body_that_does_not_arrive_is_given_up() -> None:
    bench = Bench(body_timeout=0.05, max_in_flight=1, max_in_flight_per_grant=1, max_wait=0.05)
    reply = run(call(bench.app, chunks=[b'{"v": 1,', None], credential=bench.a.credential, length=False))
    assert (reply.status, reply.json) == (408, {"outcome": "timeout"})
    # The place of the request is free again.
    assert run(call(bench.app, credential=bench.a.credential)).status == 200


@pytest.mark.parametrize(
    "answer",
    [SendResult(Outcome.ACCEPTED, attempts=1), SendResult(Outcome.DUPLICATE), Outcome.ACCEPTED, Outcome.GONE],
)
def test_a_reader_cannot_supply_a_provider_answer(answer: object) -> None:
    bench = Bench()

    async def read() -> Any:
        return answer

    assert run(bench.gateway.submit(bench.a.credential, read)) == SendResult(Outcome.INVALID)
    assert bench.calls == 0
    assert run(bench.gateway.submit(bench.a.credential, push())).outcome is Outcome.ACCEPTED


def test_a_reader_finishing_after_its_budget_cannot_send() -> None:
    bench = Bench(body_timeout=1, max_in_flight=1, max_in_flight_per_grant=1)

    async def late() -> PushRequest:
        bench.clock.now += 2
        return push()

    async def ready() -> PushRequest:
        return push()

    assert run(bench.gateway.submit(bench.a.credential, late)) == SendResult(Outcome.TIMEOUT)
    assert bench.calls == 0
    assert run(bench.gateway.submit(bench.a.credential, ready)) == SendResult(Outcome.ACCEPTED, attempts=1)


@pytest.mark.parametrize(
    ("body_timeout", "max_ttl", "grant_ttl", "status", "outcome"),
    [
        (0.5, 1, 3, 408, "timeout"),
        (0.5, 1, 2, 408, "timeout"),
        (2, 1, 1.5, 410, "expired"),
        (1.5, 2, 1, 401, "unauthorized"),
        (1, 1, 2, 410, "expired"),
        (1, 1, 1, 401, "unauthorized"),
    ],
)
def test_a_late_reader_reports_the_first_deadline(
    body_timeout: float, max_ttl: int, grant_ttl: float, status: int, outcome: str
) -> None:
    bench = Bench(body_timeout=body_timeout, max_ttl=max_ttl)
    grant = bench.grant(HOME_A, "apns", PHONE_A, ttl=grant_ttl)

    async def finish_late() -> None:
        bench.clock.now += 2.1

    reply = run(call(bench.app, wire(ttl=1), credential=grant.credential, on_read=finish_late))
    assert (reply.status, reply.json) == (status, {"outcome": outcome})
    assert bench.calls == 0


def test_reader_cancellation_cleanup_cannot_change_the_timeout_to_grant_expiry() -> None:
    bench = Bench(body_timeout=0.05, max_in_flight=1)
    grant = bench.grant(HOME_A, "apns", PHONE_A, ttl=2)

    async def delayed_cleanup() -> PushRequest:
        try:
            await asyncio.Event().wait()
        finally:
            bench.clock.now += 3
        return push()

    assert run(bench.gateway.submit(grant.credential, delayed_cleanup)) == SendResult(Outcome.TIMEOUT)
    assert bench.calls == 0
    assert run(bench.gateway.submit(bench.a.credential, push())).outcome is Outcome.ACCEPTED


def test_cleanup_error_after_the_read_timer_fires_keeps_the_timeout(lines: Callable[[], str]) -> None:
    bench = Bench(body_timeout=0.05, max_in_flight=1, max_in_flight_per_grant=1)

    async def broken_cleanup() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            bench.clock.now += 601
            raise OSError(PHONE_A)

    reply = run(call(bench.app, credential=bench.a.credential, on_read=broken_cleanup))
    assert (reply.status, reply.json) == (408, {"outcome": "timeout"})
    assert PHONE_A not in lines()
    assert bench.calls == 0
    fresh = bench.grant(HOME_A, "apns", PHONE_A)
    assert run(call(bench.app, credential=fresh.credential)).status == 200


def test_a_reader_exception_is_not_the_gateway_timer() -> None:
    bench = Bench()

    async def failed() -> None:
        raise TimeoutError("unrelated failure")

    reply = run(call(bench.app, credential=bench.a.credential, on_read=failed))
    assert (reply.status, reply.json) == (500, {"outcome": "internal_error"})
    assert bench.calls == 0


def test_pending_cancellation_stops_only_the_current_submission() -> None:
    bench = Bench(max_in_flight=1, max_in_flight_per_grant=1)

    async def read() -> PushRequest:
        with suppress(asyncio.CancelledError):
            await asyncio.sleep(0)
        return push()

    async def scene() -> None:
        task = asyncio.current_task()
        assert task is not None
        with pytest.raises(asyncio.CancelledError):
            task.cancel()
            await bench.gateway.submit(bench.a.credential, read)
        assert bench.calls == 0
        # The caller handled the exception without clearing the cancellation count.
        assert task.cancelling() == 1
        assert (await bench.gateway.submit(bench.a.credential, read)).outcome is Outcome.ACCEPTED
        assert bench.calls == 1

    run(scene())


def test_a_reader_cannot_turn_a_caller_cancellation_into_a_send() -> None:
    bench = Bench()

    async def scene() -> None:
        reading = asyncio.Event()

        async def read() -> PushRequest:
            reading.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return push()
            raise AssertionError("Unexpected wakeup")

        pending = asyncio.create_task(bench.gateway.submit(bench.a.credential, read))
        await reading.wait()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert bench.calls == 0

    run(scene())


@pytest.mark.parametrize("during_timeout", [False, True])
def test_caller_cancellation_survives_a_reader_cleanup_error(during_timeout: bool) -> None:
    bench = Bench(body_timeout=0.05 if during_timeout else 5, max_in_flight=1, max_in_flight_per_grant=1)

    async def scene() -> None:
        ready = asyncio.Event()

        async def read() -> None:
            try:
                if during_timeout:
                    await asyncio.Event().wait()
            finally:
                ready.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    raise OSError(PHONE_A)

        pending = asyncio.create_task(call(bench.app, credential=bench.a.credential, on_read=read))
        async with asyncio.timeout(1):
            await ready.wait()
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            assert bench.calls == 0
            assert (await call(bench.app, credential=bench.a.credential)).status == 200

    run(scene())


@pytest.mark.parametrize("short_grant", [False, True])
def test_the_service_bounds_a_reader_and_releases_its_place(short_grant: bool) -> None:
    bench = Bench(body_timeout=5 if short_grant else 0.05, max_in_flight=1, max_in_flight_per_grant=1)
    grant = bench.grant(HOME_A, "apns", PHONE_A, ttl=0.05) if short_grant else bench.a

    async def read() -> PushRequest:
        await asyncio.Event().wait()
        return push()

    async def scene() -> None:
        async with asyncio.timeout(1):
            result = await bench.gateway.submit(grant.credential, read)
            assert result.outcome is (Outcome.UNAUTHORIZED if short_grant else Outcome.TIMEOUT)
            assert bench.calls == 0
            assert (await bench.gateway.submit(bench.a.credential, push())).outcome is Outcome.ACCEPTED

    run(scene())


def test_a_stream_has_only_the_maximum_lifetime_left_after_queueing() -> None:
    bench = Bench(max_in_flight=1, max_ttl=1, body_timeout=5)

    async def scene() -> None:
        held = bench.fakes["apns"].hold = asyncio.Event()
        first = asyncio.create_task(bench.gateway.submit(bench.a.credential, push(ttl=1)))
        await asyncio.sleep(0)
        second = asyncio.create_task(call(bench.app, credential=bench.b.credential, chunks=[None]))
        await asyncio.sleep(0)
        bench.clock.now += 0.95
        held.set()
        await first
        async with asyncio.timeout(0.75):
            reply = await second
        assert (reply.status, reply.json) == (410, {"outcome": "expired"})
        other = push(HOME_B, "android", PHONE_B, ttl=1)
        assert (await bench.gateway.submit(bench.b.credential, other)).outcome is Outcome.ACCEPTED

    run(scene())


def test_null_collapse_is_the_same_as_an_omitted_key() -> None:
    bench = Bench()
    assert run(call(bench.app, wire(collapse=None), credential=bench.a.credential)).status == 200
    assert bench.fakes["apns"].received[0].collapse is None


def test_every_early_exit_returns_the_only_place() -> None:
    bench = Bench(max_in_flight=1, max_in_flight_per_grant=1, max_wait=0.05, max_attempts=1)
    bench.fakes["apns"].answer(RuntimeError("synthetic"), ProviderStatus.REJECTED)
    for body, status in [(b"", 400), (b"x" * 8193, 413), (None, 503), (None, 422), (None, 200)]:
        assert run(call(bench.app, body, credential=bench.a.credential)).status == status
    assert bench.calls == 3


INVALID_BODIES: list[Any] = [
    b"",
    b"not json",
    b"\xff\xfe",
    b"[" * 4000 + b"]" * 4000,
    b'{"v": 1, "v": 1}',
    b'{"v": NaN}',
    [wire()],
    wire(extra="value"),
    wire(url="https://push.example.invalid/send"),
    wire(v=2),
    wire(v=True),
    wire(v="1"),
    wire(instance=...),
    wire(instance="short"),
    wire(instance=HOME_A + "/../x"),
    wire(provider="fcm"),
    wire(provider="https://push.example.invalid"),
    wire(provider=["apns"]),
    wire(target="https://push.example.invalid/device/0000000000000000"),
    wire(target="x" * 513),
    wire(id="has spaces in the id 00000"),
    wire(ttl=0),
    wire(ttl=-5),
    wire(ttl=3601),
    wire(ttl=1.5),
    wire(ttl=True),
    wire(ttl="60"),
    wire(ttl=10**30),
    wire(ciphertext=""),
    wire(ciphertext="not base64!"),
    wire(ciphertext="YWJj\n"),
    wire(ciphertext=[1, 2, 3]),
    wire(ciphertext=base64.b64encode(b"x" * 3073).decode()),
    wire(collapse=""),
    wire(collapse="a key with spaces"),
    wire(collapse=5),
]


@pytest.mark.parametrize("body", INVALID_BODIES)
def test_an_invalid_request_is_refused_without_repeating_it(body: Any, lines: Callable[[], str]) -> None:
    bench = Bench()
    reply = run(call(bench.app, body, credential=bench.a.credential))
    assert (reply.status, reply.json) == (400, {"outcome": "invalid_request"})
    assert bench.calls == 0
    assert "example.invalid" not in lines()


@pytest.mark.parametrize(
    "headers",
    [
        [],
        [("content-type", "text/plain")],
        [("content-type", "application/json"), ("content-length", "-1")],
        [("content-type", "application/json"), ("content-length", "1e3")],
        [("content-type", "application/json"), ("content-length", "10"), ("content-length", "10")],
    ],
)
def test_headers_that_do_not_fit_are_refused_before_the_body(headers: list[tuple[str, str]]) -> None:
    bench = Bench()
    reply = run(call(bench.app, credential=bench.a.credential, headers=headers, length=False))
    assert (reply.status, reply.json) == (400, {"outcome": "invalid_request"})
    assert reply.consumed == 0


def test_a_request_inside_the_process_is_checked_like_one_over_http() -> None:
    bench = Bench()
    for request in (
        push(ttl=0),
        push(ttl=3601),
        push(ciphertext=b""),
        push(ciphertext=b"x" * 3073),
        push(entry="short"),
        push(collapse="a key with spaces"),
        dataclasses.replace(push(), ciphertext="text"),  # type: ignore[arg-type]
    ):
        assert run(bench.gateway.submit(bench.a.credential, request)).outcome is Outcome.INVALID
    assert bench.calls == 0


def test_other_paths_and_methods_do_not_exist() -> None:
    bench = Bench()
    for method, path, status in (
        ("GET", "/v1/send", 405),
        ("DELETE", "/v1/send", 405),
        ("POST", "/v1/health", 405),
        ("POST", "/v1/send/", 404),
        ("POST", "/v1/grants", 404),
        ("GET", "/", 404),
        ("POST", "/v1/send/https://push.example.invalid", 404),
    ):
        reply = run(call(bench.app, method=method, path=path, credential=bench.a.credential))
        assert reply.status == status, (method, path)
        assert reply.consumed == 0
    assert bench.calls == 0


# Rate, places and waiting


def test_default_capacity_is_shared_across_grants_before_reading() -> None:
    bench = Bench()
    grants = [bench.grant(HOME_A, "apns", PHONE_A) for _ in range(24)]

    async def scene() -> None:
        held = asyncio.Event()
        reads = 0

        async def read() -> None:
            nonlocal reads
            reads += 1
            await held.wait()

        tasks = [
            asyncio.create_task(call(bench.app, credential=grant.credential, on_read=read))
            for grant in grants
        ]
        await asyncio.sleep(0)
        assert reads == 8
        other = wire(instance=HOME_B, provider="android", target=PHONE_B)
        reply = await call(bench.app, other, credential=bench.b.credential)
        assert (reply.status, reply.consumed) == (503, 0)
        held.set()
        assert all(reply.status == 200 for reply in await asyncio.gather(*tasks))
        assert (await call(bench.app, other, credential=bench.b.credential)).status == 200
        assert bench.calls == 25

    run(scene())


def test_only_active_requests_read_bodies_and_cancelled_places_are_reusable() -> None:
    bench = Bench(max_in_flight=1, max_waiting=1, max_wait=2)
    other = wire(instance=HOME_B, provider="android", target=PHONE_B)

    async def scene() -> None:
        reading = asyncio.Event()
        other_reading = asyncio.Event()

        async def hold_body() -> None:
            reading.set()
            await asyncio.Event().wait()

        async def mark_read() -> None:
            other_reading.set()

        first = asyncio.create_task(call(bench.app, credential=bench.a.credential, on_read=hold_body))
        await reading.wait()
        waiting = asyncio.create_task(
            call(bench.app, other, credential=bench.b.credential, on_read=mark_read)
        )
        await asyncio.sleep(0)
        assert not other_reading.is_set()
        full = await call(bench.app, credential=bench.a.credential)
        assert (full.status, full.consumed) == (503, 0)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        replacement = asyncio.create_task(call(bench.app, other, credential=bench.b.credential))
        await asyncio.sleep(0)
        assert not replacement.done()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert (await replacement).json == {"outcome": "accepted"}
        assert (await call(bench.app, credential=bench.a.credential)).status == 200
        assert bench.calls == 2

    run(scene())


@pytest.mark.parametrize("change", ["revoke", "expire", "ttl"])
def test_slow_body_is_checked_again_before_disclosing_a_duplicate(change: str) -> None:
    bench = Bench(max_in_flight=1)
    grant = bench.grant(HOME_A, "apns", PHONE_A, ttl=0.5) if change == "expire" else bench.a

    async def during_read() -> None:
        if change == "revoke":
            bench.gateway.grants.revoke(grant.grant_id)
        else:
            bench.clock.now += 0.5 if change == "expire" else 2

    assert run(call(bench.app, wire(ttl=3600), credential=grant.credential)).status == 200
    reply = run(call(bench.app, wire(ttl=1), credential=grant.credential, on_read=during_read))
    assert (reply.status, reply.json["outcome"]) == (
        (410, "expired") if change == "ttl" else (401, "unauthorized")
    )
    assert bench.calls == 1


@pytest.mark.parametrize("change", ["revoke", "expire", "pause", "disable"])
def test_a_request_stopped_in_the_queue_never_reads_its_body(change: str) -> None:
    bench = Bench(max_in_flight=1)
    grant = bench.grant(HOME_B, "android", PHONE_B, ttl=1)

    async def scene() -> Reply:
        held = bench.fakes["apns"].hold = asyncio.Event()
        first = asyncio.create_task(bench.gateway.submit(bench.a.credential, push()))
        await asyncio.sleep(0)
        other = wire(instance=HOME_B, provider="android", target=PHONE_B)
        waiting = asyncio.create_task(call(bench.app, other, credential=grant.credential))
        await asyncio.sleep(0)
        if change == "revoke":
            bench.gateway.grants.revoke(grant.grant_id)
        elif change == "expire":
            bench.clock.now += 1
        elif change == "pause":
            bench.gateway.pause()
        else:
            bench.gateway.disable("android")
        held.set()
        await first
        return await waiting

    reply = run(scene())
    assert (reply.status, reply.consumed) == (401 if change in {"expire", "revoke"} else 503, 0)
    assert bench.calls == 1


@pytest.mark.parametrize("elapsed", [2, 2.1])
def test_a_late_place_is_released_without_reading_the_body(elapsed: float) -> None:
    bench = Bench(max_in_flight=1, max_waiting=1, max_in_flight_per_grant=1, max_wait=2)
    other = wire(instance=HOME_B, provider="android", target=PHONE_B)

    async def scene() -> None:
        held = bench.fakes["apns"].hold = asyncio.Event()
        first = asyncio.create_task(bench.gateway.submit(bench.a.credential, push()))
        await asyncio.sleep(0)
        waiting = asyncio.create_task(call(bench.app, other, credential=bench.b.credential))
        await asyncio.sleep(0)
        assert not waiting.done()
        # Advance only the gateway clock so acquisition wins the event loop timer race.
        bench.clock.now += elapsed
        held.set()
        await first
        reply = await waiting
        assert (reply.status, reply.json, reply.consumed) == (503, {"outcome": "busy", "retry_after": 1}, 0)
        assert bench.calls == 1
        async with asyncio.timeout(1):
            assert (await call(bench.app, other, credential=bench.b.credential)).status == 200
        assert bench.calls == 2

    run(scene())


@pytest.mark.parametrize("late_acquisition", [False, True])
def test_a_revoked_waiter_never_gets_a_retry_hint(late_acquisition: bool) -> None:
    bench = Bench(max_in_flight=1, max_wait=2 if late_acquisition else 0.05)

    async def scene() -> None:
        held = bench.fakes["apns"].hold = asyncio.Event()
        first = asyncio.create_task(bench.gateway.submit(bench.a.credential, push()))
        await asyncio.sleep(0)
        waiting = asyncio.create_task(call(bench.app, credential=bench.b.credential))
        await asyncio.sleep(0)
        assert not waiting.done()
        if late_acquisition:
            bench.gateway.grants.revoke_instance(HOME_B)
            bench.clock.now += 3
            held.set()
        else:
            bench.gateway.grants.revoke(bench.b.grant_id)
        reply = await waiting
        held.set()
        await first
        assert (reply.status, reply.json, reply.consumed) == (401, {"outcome": "unauthorized"}, 0)
        assert "retry-after" not in reply.headers
        assert bench.calls == 1

    run(scene())


def test_failure_on_waking_a_waiter_returns_the_only_place() -> None:
    bench = Bench(max_in_flight=1, max_in_flight_per_grant=1, max_wait=0.2)
    other = wire(instance=HOME_B, provider="android", target=PHONE_B)

    async def scene() -> None:
        held = bench.fakes["apns"].hold = asyncio.Event()
        first = asyncio.create_task(bench.gateway.submit(bench.a.credential, push()))
        await asyncio.sleep(0)
        waiting = asyncio.create_task(call(bench.app, other, credential=bench.b.credential))
        await asyncio.sleep(0)
        assert not waiting.done()
        bench.clock.fail_once_for = waiting
        held.set()
        await first
        reply = await waiting
        assert (reply.status, reply.consumed) == (500, 0)
        assert bench.calls == 1
        assert (await call(bench.app, other, credential=bench.b.credential)).status == 200
        assert bench.calls == 2

    run(scene())


def test_grant_rotation_forgets_old_rate_counters_without_resetting_active_ones() -> None:
    bench = Bench(max_grants=3, rate_limit=1, rate_window=60)

    async def scene() -> None:
        assert (await call(bench.app, credential=bench.b.credential)).status == 403
        discarded = set()
        for index in range(100):
            short = bench.grant(HOME_A, "apns", PHONE_A, ttl=0.125)
            assert (await call(bench.app, b"", credential=short.credential)).status == 400
            discarded.add(short.grant_id)
            if index % 2:
                bench.gateway.grants.revoke(short.grant_id)
            else:
                bench.clock.now += 0.125
        assert bench.gateway.grants.count() == 2
        assert (await call(bench.app, credential=bench.b.credential)).status == 429
        assert discarded.isdisjoint(everything_kept(bench.gateway))

    run(scene())


def test_a_grant_has_a_number_of_requests_per_window_whatever_their_outcome() -> None:
    bench = Bench(rate_limit=3, rate_window=60)
    assert run(call(bench.app, credential=bench.a.credential)).status == 200
    assert run(call(bench.app, b"not json", credential=bench.a.credential)).status == 400
    bench.clock.now += 20
    assert run(call(bench.app, wire(provider="android"), credential=bench.a.credential)).status == 403
    limited = run(call(bench.app, wire(id="entry-0000000000000002"), credential=bench.a.credential))
    assert (limited.status, limited.json) == (429, {"outcome": "rate_limited", "retry_after": 40})
    assert limited.headers["retry-after"] == "40"
    assert limited.consumed == 0
    # The window counts from its first request, and a new one starts after it.
    bench.clock.now += 40
    assert (
        run(call(bench.app, wire(id="entry-0000000000000002"), credential=bench.a.credential)).status == 200
    )
    assert bench.calls == 2


def test_a_revoked_grant_is_not_sent_after_waiting_for_a_place() -> None:
    bench = Bench(max_in_flight=1, max_wait=5)
    to_b = push(HOME_B, "android", PHONE_B)

    async def scene() -> tuple[Outcome, Outcome]:
        held = asyncio.Event()
        bench.fakes["apns"].hold = held
        first = asyncio.create_task(bench.gateway.submit(bench.a.credential, push()))
        await asyncio.sleep(0)
        second = asyncio.create_task(bench.gateway.submit(bench.b.credential, to_b))
        await asyncio.sleep(0.01)
        assert not second.done()
        bench.gateway.grants.revoke(bench.b.grant_id)
        held.set()
        return (await first).outcome, (await second).outcome

    assert run(scene()) == (Outcome.ACCEPTED, Outcome.UNAUTHORIZED)
    assert len(bench.fakes["android"].received) == 0


@pytest.mark.parametrize(
    ("max_wait", "grant_ttl", "ttl", "expected"),
    [
        (1, 2, 3, SendResult(Outcome.BUSY, retry_after=1)),
        (2, 3, 1, SendResult(Outcome.EXPIRED)),
        (3, 1, 2, SendResult(Outcome.UNAUTHORIZED)),
        (1, 2, 1, SendResult(Outcome.EXPIRED)),
        (1, 1, 1, SendResult(Outcome.UNAUTHORIZED)),
    ],
)
def test_a_queued_request_stops_at_the_first_deadline(
    max_wait: int, grant_ttl: int, ttl: int, expected: SendResult
) -> None:
    bench = Bench(max_in_flight=1, max_wait=max_wait)
    grant = bench.grant(HOME_B, "android", PHONE_B, ttl=grant_ttl)
    to_b = push(HOME_B, "android", PHONE_B, ttl=ttl)

    async def scene() -> SendResult:
        held = bench.fakes["apns"].hold = asyncio.Event()
        first = asyncio.create_task(bench.gateway.submit(bench.a.credential, push()))
        await asyncio.sleep(0)
        second = asyncio.create_task(bench.gateway.submit(grant.credential, to_b))
        await asyncio.sleep(0)
        assert not second.done()
        bench.clock.now += 4
        held.set()
        await first
        return await second

    assert run(scene()) == expected
    assert not bench.fakes["android"].received


def test_the_places_and_the_queue_are_bounded() -> None:
    bench = Bench(max_in_flight=1, max_waiting=1, max_wait=0.05, max_in_flight_per_grant=2)
    third = bench.grant(HOME_B, "android", PHONE_B)
    to_b = push(HOME_B, "android", PHONE_B)

    async def scene() -> list[tuple[Outcome, int | None]]:
        held = asyncio.Event()
        bench.fakes["apns"].hold = held
        first = asyncio.create_task(bench.gateway.submit(bench.a.credential, push()))
        await asyncio.sleep(0)
        waiting = asyncio.create_task(bench.gateway.submit(bench.b.credential, to_b))
        await asyncio.sleep(0)
        # The queue is full: this one is turned away at once.
        turned_away = await bench.gateway.submit(
            third.credential, dataclasses.replace(to_b, entry="entry-0000000000000003")
        )
        # The one in the queue gives up after its wait.
        gave_up = await waiting
        held.set()
        done = await first
        return [(r.outcome, r.retry_after) for r in (turned_away, gave_up, done)]

    assert run(scene()) == [(Outcome.BUSY, 1), (Outcome.BUSY, 1), (Outcome.ACCEPTED, None)]
    assert bench.calls == 1
    # Nothing stays occupied, and what was turned away may come again.
    assert run(bench.gateway.submit(bench.b.credential, to_b)).outcome is Outcome.ACCEPTED


def test_one_grant_cannot_take_every_place() -> None:
    bench = Bench(max_in_flight_per_grant=1)

    async def scene() -> tuple[Reply, Outcome]:
        held = asyncio.Event()
        bench.fakes["apns"].hold = held
        first = asyncio.create_task(bench.gateway.submit(bench.a.credential, push()))
        await asyncio.sleep(0)
        second = await call(bench.app, wire(id="entry-0000000000000002"), credential=bench.a.credential)
        held.set()
        return second, (await first).outcome

    second, first = run(scene())
    assert (second.status, second.json, second.consumed) == (503, {"outcome": "busy", "retry_after": 1}, 0)
    assert first is Outcome.ACCEPTED


# Repeats


def test_an_outage_is_repeated_a_few_times_with_growing_pauses() -> None:
    bench = Bench(max_attempts=3, retry_delay=0.5)
    bench.fakes["apns"].answer(ProviderStatus.UNAVAILABLE, ProviderStatus.THROTTLED)
    result = run(bench.gateway.submit(bench.a.credential, push()))
    assert (result.outcome, result.attempts, result.retry_after) == (Outcome.ACCEPTED, 3, None)
    assert bench.naps.taken == [0.5, 1.0]
    assert bench.gateway.health()["status"] == "ok"


def test_repeats_end_and_the_client_is_told_to_come_back() -> None:
    bench = Bench(max_attempts=3, retry_delay=0.5)
    bench.fakes["apns"].answer(*[ProviderStatus.UNAVAILABLE] * 6)
    reply = run(call(bench.app, credential=bench.a.credential))
    assert (reply.status, reply.json) == (503, {"outcome": "retry", "retry_after": 2})
    assert reply.headers["retry-after"] == "2"
    assert (bench.calls, bench.naps.taken) == (3, [0.5, 1.0])
    assert bench.gateway.health() == {
        "status": "degraded",
        "providers": {"apns": "failing", "android": "ready"},
    }
    # The entry was not accepted, so the same entry may be sent again, and is repeated anew.
    result = run(bench.gateway.submit(bench.a.credential, push()))
    assert (result.outcome, result.attempts) == (Outcome.RETRY, 3)
    assert bench.calls == 6


@pytest.mark.parametrize(
    ("asked", "hint", "naps"),
    [
        (120.0, 120, []),
        (100000.0, 300, []),
        (2.0, 2, [2.0]),
        (float("inf"), 1, [0.5]),
        (float("nan"), 1, [0.5]),
        pytest.param(10**400, 300, [], id="integer-beyond-float-range"),
        (-5.0, 1, [0.5]),
    ],
)
def test_a_throttling_provider_decides_the_pause_within_bounds(
    asked: float, hint: int, naps: list[float]
) -> None:
    bench = Bench(max_attempts=2, retry_delay=0.5, max_retry_delay=4)
    throttled = ProviderResult(ProviderStatus.THROTTLED, retry_after=asked)
    bench.fakes["apns"].answer(throttled, throttled)
    result = run(bench.gateway.submit(bench.a.credential, push()))
    assert (result.outcome, result.retry_after) == (Outcome.RETRY, hint)
    assert bench.naps.taken == naps
    assert bench.gateway.health()["providers"] == {"apns": "throttled", "android": "ready"}


def test_a_pause_never_runs_past_the_lifetime_of_the_notification() -> None:
    bench = Bench(max_attempts=5, retry_delay=0.5)
    bench.fakes["apns"].answer(*[ProviderStatus.UNAVAILABLE] * 5)
    result = run(bench.gateway.submit(bench.a.credential, push(ttl=1)))
    assert (result.outcome, result.attempts) == (Outcome.RETRY, 2)
    assert bench.naps.taken == [0.5]


def test_a_repeat_has_only_the_remaining_lifetime_to_get_an_answer() -> None:
    bench = Bench(max_attempts=2, retry_delay=0.95, provider_timeout=10)
    provider = bench.fakes["apns"]
    provider.answer(ProviderStatus.UNAVAILABLE)
    bench.naps.during = lambda: setattr(provider, "hold", asyncio.Event())

    async def scene() -> None:
        async with asyncio.timeout(1):
            result = await bench.gateway.submit(bench.a.credential, push(ttl=1))
        assert (result.outcome, result.attempts) == (Outcome.RETRY, 2)
        assert bench.naps.taken == [0.95]

    run(scene())


def test_the_provider_receives_a_shorter_lifetime_on_each_repeat() -> None:
    bench = Bench(retry_delay=1)
    provider = bench.fakes["apns"]
    provider.answer(ProviderStatus.UNAVAILABLE, ProviderStatus.UNAVAILABLE)
    assert run(bench.gateway.submit(bench.a.credential, push(ttl=10))).outcome is Outcome.ACCEPTED
    assert [attempt.ttl for attempt in provider.received] == [10, 9, 7]


@pytest.mark.parametrize("expiry", [False, True])
def test_a_grant_lost_during_a_call_cannot_receive_its_result(expiry: bool) -> None:
    bench = Bench()

    def during_send() -> None:
        if expiry:
            bench.clock.now += 600
        else:
            bench.gateway.grants.revoke(bench.a.grant_id)

    bench.fakes["apns"].on_send = during_send
    reply = run(call(bench.app, wire(ttl=3600), credential=bench.a.credential))
    assert (reply.status, reply.json) == (401, {"outcome": "unauthorized"})
    assert bench.calls == 1
    assert not bench.naps.taken


def test_no_retry_pause_beyond_the_grant_lifetime() -> None:
    bench = Bench()
    short = bench.grant(HOME_A, "apns", PHONE_A, ttl=0.25)
    bench.fakes["apns"].answer(ProviderStatus.UNAVAILABLE)
    result = run(bench.gateway.submit(short.credential, push()))
    assert (result.outcome, result.attempts) == (Outcome.RETRY, 1)
    assert bench.naps.taken == []


@pytest.mark.parametrize(
    ("during", "expected"),
    [
        (lambda bench: bench.gateway.grants.revoke(bench.a.grant_id), Outcome.UNAUTHORIZED),
        (lambda bench: bench.gateway.grants.revoke_instance(HOME_A), Outcome.UNAUTHORIZED),
        (lambda bench: setattr(bench.clock, "now", bench.clock.now + 600), Outcome.UNAUTHORIZED),
        (lambda bench: setattr(bench.clock, "now", bench.clock.now + 60), Outcome.EXPIRED),
        (lambda bench: bench.gateway.pause(), Outcome.DISABLED),
        (lambda bench: bench.gateway.disable("apns"), Outcome.DISABLED),
    ],
)
def test_what_changed_during_a_pause_stops_the_repeat(
    during: Callable[[Bench], object], expected: Outcome
) -> None:
    bench = Bench()
    bench.fakes["apns"].answer(ProviderStatus.UNAVAILABLE)
    bench.naps.during = lambda: during(bench)
    result = run(bench.gateway.submit(bench.a.credential, push(ttl=60)))
    assert (result.outcome, result.attempts) == (expected, 1)
    assert bench.calls == 1


def test_a_provider_that_hangs_or_fails_counts_as_an_outage(lines: Callable[[], str]) -> None:
    bench = Bench(provider_timeout=0.05, max_attempts=2)
    bench.fakes["apns"].hold = asyncio.Event()
    assert run(bench.gateway.submit(bench.a.credential, push())).outcome is Outcome.RETRY
    bench.fakes["apns"].hold = None
    bench.fakes["apns"].answer(RuntimeError(f"cannot send {SEALED!r} to {PHONE_A}"), "nonsense")  # type: ignore[arg-type]
    result = run(bench.gateway.submit(bench.a.credential, push()))
    assert (result.outcome, result.attempts) == (Outcome.RETRY, 2)
    assert "type=RuntimeError" in lines()
    assert "type=TimeoutError" in lines()
    assert PHONE_A not in lines()


# Entries that come twice


def test_an_accepted_entry_is_not_sent_twice() -> None:
    bench = Bench()
    first = run(call(bench.app, credential=bench.a.credential))
    second = run(call(bench.app, credential=bench.a.credential))
    assert (first.json, second.status, second.json) == (
        {"outcome": "accepted"},
        200,
        {"outcome": "duplicate"},
    )
    assert bench.calls == 1
    # It is forgotten when its lifetime is over.
    bench.clock.now += 60
    assert run(call(bench.app, credential=bench.a.credential)).json == {"outcome": "accepted"}
    assert bench.calls == 2


def test_an_entry_that_is_being_sent_is_not_sent_again() -> None:
    bench = Bench()

    async def scene() -> tuple[Outcome, Outcome]:
        held = asyncio.Event()
        bench.fakes["apns"].hold = held
        first = asyncio.create_task(bench.gateway.submit(bench.a.credential, push()))
        await asyncio.sleep(0)
        second = await bench.gateway.submit(bench.a.credential, push())
        held.set()
        return (await first).outcome, second.outcome

    assert run(scene()) == (Outcome.ACCEPTED, "pending")
    assert bench.calls == 1


@pytest.mark.parametrize("finish", ["accepted", "rejected", "cancelled"])
def test_an_open_attempt_keeps_its_place_even_past_its_ttl(finish: str) -> None:
    bench = Bench(max_remembered_entries=1)

    async def scene() -> None:
        provider = bench.fakes["apns"]
        started = asyncio.Event()
        provider.on_send = started.set
        held = provider.hold = asyncio.Event()
        first = asyncio.create_task(bench.gateway.submit(bench.a.credential, push(ttl=1)))
        await started.wait()
        bench.clock.now += 2
        provider.hold = None
        second = await call(bench.app, credential=bench.a.credential)
        assert (second.status, second.json) == (503, {"outcome": "pending", "retry_after": 1})
        other = push(HOME_B, "android", PHONE_B)
        assert (await bench.gateway.submit(bench.b.credential, other)).outcome is Outcome.BUSY
        assert bench.calls == 1
        if finish == "cancelled":
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
        else:
            provider.answer(ProviderStatus(finish))
            held.set()
            assert (await first).outcome == finish
        # A late acceptance does not extend the original lifetime.
        assert (await bench.gateway.submit(bench.a.credential, push())).outcome is Outcome.ACCEPTED
        assert (await bench.gateway.submit(bench.a.credential, push())).outcome is Outcome.DUPLICATE
        assert bench.calls == 2

    run(scene())


def test_same_entry_is_independent_per_device_and_per_new_grant() -> None:
    bench = Bench()
    second = bench.grant(HOME_A, "apns", PHONE_B)
    assert run(bench.gateway.submit(bench.a.credential, push())).outcome is Outcome.ACCEPTED
    assert run(bench.gateway.submit(second.credential, push(target=PHONE_B))).outcome is Outcome.ACCEPTED
    bench.gateway.grants.revoke(bench.a.grant_id)
    rotated = bench.grant(HOME_A, "apns", PHONE_A)
    assert run(bench.gateway.submit(rotated.credential, push())).outcome is Outcome.ACCEPTED
    assert run(bench.gateway.submit(second.credential, push(target=PHONE_B))).outcome is Outcome.DUPLICATE
    assert [p.target for p in bench.fakes["apns"].received] == [PHONE_A, PHONE_B, PHONE_A]


def test_the_memory_for_entries_is_bounded() -> None:
    bench = Bench(max_remembered_entries=2, rate_limit=10)
    outcomes = [
        run(bench.gateway.submit(bench.a.credential, push(entry=f"entry-000000000000000{n}"))).outcome
        for n in range(3)
    ]
    assert outcomes == [Outcome.ACCEPTED, Outcome.ACCEPTED, Outcome.BUSY]
    assert bench.calls == 2


# Control and health


def test_pausing_stops_everything_and_health_says_so() -> None:
    bench = Bench()
    bench.gateway.pause()
    reply = run(call(bench.app, credential=bench.a.credential))
    assert (reply.status, reply.json, reply.consumed) == (503, {"outcome": "disabled"}, 0)
    health = run(call(bench.app, method="GET", path="/v1/health"))
    assert (health.status, health.json) == (
        200,
        {"status": "paused", "providers": {"apns": "ready", "android": "ready"}},
    )
    bench.gateway.resume()
    assert run(call(bench.app, credential=bench.a.credential)).json == {"outcome": "accepted"}
    assert bench.calls == 1


def test_health_calls_no_provider_and_names_nobody() -> None:
    bench = Bench()
    bench.fakes["android"].answer(ProviderStatus.REFUSED)
    run(bench.gateway.submit(bench.b.credential, push(HOME_B, "android", PHONE_B)))
    before = bench.calls
    health = run(call(bench.app, method="GET", path="/v1/health"))
    assert health.json == {"status": "degraded", "providers": {"apns": "ready", "android": "failing"}}
    assert health.headers["cache-control"] == "no-store"
    assert bench.calls == before


def test_limits_must_be_positive_and_fit_together() -> None:
    for wrong in ({"max_in_flight": 0}, {"rate_limit": -1}, {"max_ttl": True}, {"max_body_bytes": 1000}):
        with pytest.raises(ValueError, match="limit"):
            GatewayLimits(**wrong)


@pytest.mark.parametrize(
    "wrong",
    [
        {"max_wait": float("nan")},
        {"max_grant_ttl": float("inf")},
        {"provider_timeout": 10**400},
        {"max_attempts": 1.25},
        {"rate_limit": 2.5},
        {"max_in_flight": 1.5},
        {"max_ciphertext_bytes": 1024.5},
        {"max_ttl": 3601},
        {"max_grant_ttl": 3600.5},
        {"max_body_bytes": 8193},
        {"max_ciphertext_bytes": 3073},
        {"max_credential_chars": 42},
        {"max_body_bytes": 4100},
        {"retry_delay": 5, "max_retry_delay": 4},
        {"max_waiting": 1, "max_in_flight": 1, "max_in_flight_per_grant": 3},
    ],
)
def test_bad_limits_fail_at_construction_without_echoing_values(wrong: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="limit") as caught:
        GatewayLimits(**wrong)
    assert not any(str(value) in str(caught.value) for value in wrong.values())


def test_the_smallest_body_budget_fits_a_compact_request_including_base64_padding() -> None:
    body = wire(instance="h" * 16, target="d" * 16, provider="android", id="e" * 16, ttl=3600)
    raw = json.dumps(body, separators=(",", ":")).encode()
    bench = Bench(max_body_bytes=len(raw), max_ciphertext_bytes=len(SEALED), max_credential_chars=43)
    grant = bench.grant("h" * 16, "android", "d" * 16)
    assert run(call(bench.app, raw, credential=grant.credential)).status == 200
    with pytest.raises(ValueError, match="limit"):
        GatewayLimits(max_body_bytes=len(raw) - 1, max_ciphertext_bytes=len(SEALED))


# Nothing secret in logs, answers, text forms or state


def test_no_credential_address_or_content_is_logged_shown_or_kept(lines: Callable[[], str]) -> None:
    bench = Bench(rate_limit=20)
    request = push(collapse="collapse-key-0001")
    secrets = [
        bench.a.credential,
        PHONE_A,
        HOME_A,
        ENTRY,
        "collapse-key-0001",
        base64.b64encode(SEALED).decode(),
        repr(SEALED),
        SEALED.hex(),
    ]
    bench.fakes["apns"].answer(
        ProviderStatus.UNAVAILABLE,
        RuntimeError(f"{bench.a.credential} {PHONE_A} {SEALED!r}"),
        ProviderStatus.ACCEPTED,
        ProviderStatus.REJECTED,
    )
    replies = [
        run(call(bench.app, wire(collapse="collapse-key-0001"), credential=bench.a.credential)),
        run(call(bench.app, wire(collapse="collapse-key-0001"), credential=bench.a.credential)),
        run(call(bench.app, wire(id="entry-0000000000000002"), credential=bench.a.credential)),
        run(call(bench.app, wire(ttl=0), credential=bench.a.credential)),
        run(call(bench.app, wire(), credential=bench.b.credential)),
        run(call(bench.app, wire(), credential=bench.a.credential[:-1] + "!")),
        run(call(bench.app, method="GET", path="/v1/health")),
    ]
    assert [reply.status for reply in replies] == [200, 200, 422, 400, 403, 401, 200]
    shown = "\n".join(
        [
            lines(),
            *(reply.text + repr(reply.headers) for reply in replies),
            repr(bench.a),
            repr(request),
            repr(bench.fakes["apns"].received),
            repr(bench.gateway),
            repr(bench.gateway.grants),
            repr(bench.gateway.grants.lookup(bench.a.credential)),
        ]
    )
    assert "outcome=accepted provider=apns attempts=3" in shown
    for secret in secrets:
        assert secret not in shown
    # In memory the gateway keeps the instance of a grant, and nothing else of all this.
    bench.gateway.disable("apns")
    kept = list(everything_kept(bench.gateway))
    texts = [item for item in kept if isinstance(item, str)]
    raw = [item for item in kept if isinstance(item, bytes)]
    assert HOME_A in texts
    for secret in secrets:
        if secret != HOME_A:
            assert not any(secret in item for item in texts), secret
            assert not any(secret.encode() in item for item in raw), secret
    assert not any(SEALED in item for item in raw)


def test_an_error_inside_the_gateway_says_nothing(lines: Callable[[], str]) -> None:
    bench = Bench(max_in_flight=1, max_in_flight_per_grant=1)

    async def broken() -> None:
        raise RuntimeError(f"failed for {PHONE_A}")

    reply = run(call(bench.app, credential=bench.a.credential, on_read=broken))
    assert (reply.status, reply.json) == (500, {"outcome": "internal_error"})
    assert "type=RuntimeError" in lines()
    assert PHONE_A not in lines()
    # The place of the request is free again.
    assert run(call(bench.app, credential=bench.a.credential)).status == 200
