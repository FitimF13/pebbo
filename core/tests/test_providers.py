"""Providers outside the home: off by default, only after consent, one question at a time (decision 166).

Every provider here is a stand-in on 127.0.0.1, see ``fake_provider``.
"""

import asyncio
import json
import socket
import ssl
import threading
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from clients import local_client
from fake_provider import ADDRESS, HOST, KEY, MODEL, OTHER_HOST, FakeProvider, fake_provider, says, trusting
from fastapi.testclient import TestClient
from loguru import logger

from pebbo import local_http, netguard, vault
from pebbo.app import create_app
from pebbo.calendars.storage import calendar_book
from pebbo.calendars.sync import CalendarSync
from pebbo.local_http import Address
from pebbo.models_router import ComputeDevice, ModelRouter
from pebbo.providers import service, wire
from pebbo.providers.api import NOT_FOR_CHILDREN, NOT_SEEN
from pebbo.providers.service import NOT_ANSWERED, STAYED, Outside, Providers, use_providers
from pebbo.providers.storage import provider_address
from pebbo.restored import HEADER
from pebbo.store import Person, Store
from pebbo.tools.mcp import McpTools
from pebbo.tools.registry import ToolRegistry

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

QUESTION = "Hey Pebbo, frag draussen, warum der Himmel blau ist"
SENT = "Warum der Himmel blau ist?"
# The same without asking for a provider.
UNASKED = "Hey Pebbo, warum ist der Himmel blau?"
CONTROL = "/api/control/providers"
HOME = Outside()
FAILED = Outside(note=NOT_ANSWERED)
KEPT = Outside(note=STAYED)


class Devices:
    """The integrations: they know the devices, or do not answer."""

    def __init__(self, *names: str) -> None:
        self.names: list[str] | None = list(names)

    async def everything_at_home(self) -> list[str] | None:
        return self.names


class SlowDevices(Devices):
    def __init__(self, seconds: float) -> None:
        super().__init__()
        self.seconds = seconds

    async def everything_at_home(self) -> list[str] | None:
        await asyncio.sleep(self.seconds)
        return self.names


class Home:
    """An instance with an owner, another adult and a child, and a provider nobody has turned on."""

    def __init__(self, path: Path, provider: FakeProvider, timeout: float = 10.0) -> None:
        self.path = path
        self.provider = provider
        self.store = Store(path)
        self.people = {p.name: p for p in self.store.people()} or {
            name: self.store.add_person(name, role)  # type: ignore[arg-type]
            for name, role in (("Alex", "owner"), ("Sara", "adult"), ("Tim", "child"))
        }
        self.providers = use_providers(
            self.store, Providers(self.store, resolve=provider.resolve, tls=trusting, timeout=timeout)
        )
        self.client: TestClient = local_client(create_app(store=self.store))

    @property
    def alex(self) -> Person:
        return self.people["Alex"]

    def add(self) -> int:
        added = self.client.post(CONTROL, json={"name": "Extern", "base_url": ADDRESS, "model": MODEL})
        assert added.status_code == 201, added.text
        return int(added.json()["id"])

    def preview(self, number: int, question: str = QUESTION) -> dict[str, Any]:
        shown = self.client.post(f"{CONTROL}/{number}/preview", json={"question": question})
        assert shown.status_code == 200, shown.text
        return dict(shown.json())

    def agree(self, number: int, name: str = "Alex", key: str = KEY, **more: Any) -> Any:
        body = {"key": key, "seen": self.preview(number)["seen"], **more}
        return self.client.put(f"{CONTROL}/{number}/people/{self.people[name].id}", json=body)

    def switch(self, number: int, on: bool) -> None:
        assert self.client.patch(f"{CONTROL}/{number}", json={"enabled": on}).status_code == 200

    def turned_on(self, **more: Any) -> int:
        number = self.add()
        assert self.agree(number, **more).status_code == 200
        self.switch(number, True)
        return number

    def ask(self, text: str = QUESTION, name: str = "Alex", **more: Any) -> Outside:
        return asyncio.run(self.providers.ask(self.people[name], text, **more))

    def outcomes(self) -> list[str]:
        return [request["outcome"] for request in self.client.get(f"{CONTROL}/requests").json()]


@pytest.fixture
def provider() -> Iterator[FakeProvider]:
    with fake_provider() as fake:
        yield fake


@pytest.fixture
def home(tmp_path: Path, provider: FakeProvider) -> Iterator[Home]:
    home = Home(tmp_path / "pebbo.sqlite3", provider)
    yield home
    home.store.close()


def untouched(provider: FakeProvider) -> bool:
    return not provider.requests and not provider.connections and not provider.looked_up


# Off unless everything is there --------------------------------------------------------


def test_nothing_leaves_before_every_step_was_taken(home: Home, provider: FakeProvider) -> None:
    assert home.ask() == HOME
    number = home.add()
    assert home.client.get(CONTROL).json()[0]["enabled"] is False
    assert home.ask() == HOME
    home.switch(number, True)  # On, but nobody agreed.
    assert home.ask() == HOME
    home.switch(number, False)
    assert home.agree(number).status_code == 200  # Agreed, but off.
    assert home.ask() == HOME
    # Not even the name of the host was looked up.
    assert untouched(provider) and home.outcomes() == [] and HOST not in netguard._allowed_hosts

    home.switch(number, True)
    assert home.ask().answer == "Wegen der Streuung."
    assert len(provider.requests) == 1


def test_a_consent_counts_for_one_person_only(home: Home, provider: FakeProvider) -> None:
    number = home.turned_on()
    assert home.ask(name="Sara") == HOME
    assert asyncio.run(home.providers.ask(None, QUESTION)) == HOME  # A guest or an unclear voice.
    assert untouched(provider)

    # Each person has a key of their own.
    shared = home.agree(number, "Sara")
    assert shared.status_code == 400 and "anderen Person" in shared.json()["detail"]
    assert home.agree(number, "Sara", "synthetic-key-of-sara").status_code == 200
    assert home.ask(name="Sara").answer
    assert provider.requests[0].headers["Authorization"] == "Bearer synthetic-key-of-sara"


def test_children_are_refused_also_with_a_consent_from_elsewhere(home: Home, provider: FakeProvider) -> None:
    number = home.turned_on()
    refused = home.agree(number, "Tim", "synthetic-key-of-tim")
    assert (refused.status_code, refused.json()["detail"]) == (403, NOT_FOR_CHILDREN)
    with home.store._lock, home.store._db:
        home.store._db.execute("UPDATE provider_consents SET person_id = ?", (home.people["Tim"].id,))
    assert home.ask(name="Tim") == HOME and untouched(provider)


def test_a_consent_needs_the_preview_of_exactly_this_provider(home: Home) -> None:
    number = home.add()
    person = f"{CONTROL}/{number}/people/{home.alex.id}"
    assert home.client.put(person, json={"key": KEY}).status_code == 422
    unseen = home.client.put(person, json={"key": KEY, "seen": "something"})
    assert (unseen.status_code, unseen.json()["detail"]) == (409, NOT_SEEN)

    seen = home.preview(number)["seen"]
    assert home.client.delete(f"{CONTROL}/{number}").status_code == 204
    # The database gives the number away again, to a provider nobody has looked at.
    other = {"name": "Extern", "base_url": "https://other.example/v1", "model": MODEL}
    assert home.client.post(CONTROL, json=other).json()["id"] == number
    assert home.client.put(person, json={"key": KEY, "seen": seen}).status_code == 409


# What goes out -------------------------------------------------------------------------


def test_the_provider_gets_exactly_what_the_preview_shows(home: Home, provider: FakeProvider) -> None:
    number = home.turned_on()
    shown = home.preview(number)
    assert (shown["kind"], shown["url"]) == ("hard", f"{ADDRESS}/chat/completions")
    assert untouched(provider)  # A preview contacts nobody.

    home.ask()
    [received] = provider.requests
    assert received.content.decode() == shown["content"] and received.path == "/v1/chat/completions"
    assert received.body["messages"] == [
        {"role": "system", "content": wire.INSTRUCTION},
        {"role": "user", "content": SENT},
    ]
    assert set(received.headers) == {
        "Host",
        "Accept-Encoding",
        "Content-Length",
        "Authorization",
        "Content-Type",
        "Accept",
    }


def test_what_pebbo_keeps_never_leaves(home: Home, provider: FakeProvider) -> None:
    from datetime import datetime

    home.turned_on()
    home.store.add_memory(home.people["Sara"].id, "fact", "Züchtet Orchideen", source="said")
    home.store.add_reminder(home.alex.id, "Teleskop putzen", time.time() + 1000)
    calendar_book(home.store).add_event(None, "Vulkan-Vortrag", datetime.now().astimezone())
    with home.store._lock, home.store._db as db:
        db.execute(
            "INSERT INTO handoffs (peer_name, direction, person_name, content, status, created_at) "
            "VALUES ('Observatorium', 'out', 'Noemi', 'Kompass einpacken', 'pending', 0)"
        )
        db.execute("INSERT INTO voice_claims VALUES (1, 'Quirin', NULL, x'00', 0)")
        db.execute(
            "INSERT INTO phones (name, person_id, token_hash, created_at, notified_until, last_seen_at) "
            "VALUES ('Zeppelin', ?, 'x', 0, 0, 1)",
            (home.alex.id,),
        )
    ModelRouter(home.store, ComputeDevice(0, "", "", "", 0)).add("Marmor", "http://127.0.0.1:1/v1", "test")
    home.providers.home = Devices("Glühbirne", "Papagei")
    for question in (
        "Warum blühen Orchideen nur einmal im Jahr?",
        "Wie funktioniert ein Teleskop?",
        "Wie entsteht ein Vulkan?",
        "Wie funktioniert ein Kompass?",
        "Warum ist Noemi blond?",
        "Warum ist Sara blond?",
        "Warum mag ich keinen Regen?",
        "Warum flackert eine Glühbirne?",
        "Warum können Papageien sprechen?",
        "Wie funktioniert ein Observatorium?",
        "Warum ist Quirin blond?",
        "Wie funktioniert ein Zeppelin?",
        "Wie entsteht ein Marmor?",
    ):
        assert home.ask(f"Frag draussen: {question}") == KEPT
        shown = home.preview(1, question)
        assert (shown["kind"], shown["on_request"], shown["by_itself"]) == ("private", False, False)
    assert untouched(provider)


def test_a_missing_list_of_devices_keeps_every_question(home: Home, provider: FakeProvider) -> None:
    home.turned_on()
    home.providers.home = devices = Devices()
    devices.names = None
    assert home.ask() == KEPT and home.preview(1)["reason"] == "devices"
    # Also if nobody told Pebbo where the devices are, but there is an integration.
    home.providers.home = None
    home.store.add_mcp_server("Zuhause", "http://127.0.0.1:1/mcp", "")
    assert home.ask() == KEPT and untouched(provider)


def test_nothing_goes_out_unasked_without_the_second_switch(home: Home, provider: FakeProvider) -> None:
    number = home.turned_on()
    person = f"{CONTROL}/{number}/people/{home.alex.id}"
    [consent] = home.client.get(CONTROL).json()[0]["consents"]
    assert consent["by_itself"] is False
    assert home.ask(UNASKED) == HOME and untouched(provider)

    assert home.client.patch(person, json={"by_itself": True}).json()["consents"][0]["by_itself"] is True
    assert home.ask(UNASKED).answer and len(provider.requests) == 1
    assert provider.requests[0].body["messages"][-1]["content"] == "Warum ist der Himmel blau?"
    # Only hard questions, and nobody hears a word when another one stays.
    for question in ("Wer hat Hamlet geschrieben?", "Warum bekommt man Brustkrebs?"):
        assert home.ask(question) == HOME
    assert home.ask("Frag draussen, wer Hamlet geschrieben hat").answer

    assert home.client.patch(person, json={"by_itself": False}).status_code == 200
    assert home.ask(UNASKED) == HOME and len(provider.requests) == 2
    assert home.ask().answer
    stranger = f"{CONTROL}/{number}/people/{home.people['Sara'].id}"
    assert home.client.patch(stranger, json={"by_itself": True}).status_code == 404


def test_the_preview_shows_both_ways(home: Home) -> None:
    number = home.add()
    for question, on_request, by_itself in (
        (QUESTION, True, True),
        (UNASKED, True, True),
        ("Wer hat Hamlet geschrieben?", True, False),
        ("Warum bekommt man Brustkrebs?", False, False),
        ("Warum?", False, False),
        # With "Frag draussen" in front this is no request, so it would not go either.
        ("Ist die Erde rund?", False, False),
        ("Nenne drei Planeten", False, False),
        ("Kannst du mir erklären, wie ein Regenbogen entsteht?", False, True),
        ("Warum ist der Himmel blau? Warum scheitert die Fusion im Herbst?", False, False),
    ):
        shown = home.preview(number, question)
        assert (shown["on_request"], shown["by_itself"]) == (on_request, by_itself), question
    assert home.preview(number, "Ist die Erde rund?")["reason"] == "form"
    # The request itself is not in what would be sent.
    assert "raussen" not in home.preview(number)["content"]


def test_a_second_sentence_never_goes_along(home: Home, provider: FakeProvider) -> None:
    home.turned_on(by_itself=True)
    more = "Warum scheitert die Fusion im Herbst?"
    assert home.ask(f"{QUESTION}. {more}") == KEPT and home.ask(f"{QUESTION}\n{more}") == KEPT
    assert home.ask(f"{UNASKED} {more}") == HOME and untouched(provider)
    # A short form at the end of a question does not hide that the question is over.
    for short in ("d. h.?", "z. B.?", "bzw.?", "vgl.!"):
        assert home.ask(f"Frag draussen, was bedeutet {short} {more}") == KEPT and untouched(provider), short
    assert home.ask(f"{QUESTION}. Danke, Pebbo!").answer
    assert provider.requests[0].body["messages"][-1]["content"] == SENT


def test_only_someone_who_agreed_hears_that_a_question_stayed(home: Home, provider: FakeProvider) -> None:
    home.turned_on()
    private = "Frag draussen, warum man Brustkrebs bekommt"
    assert home.ask(private) == KEPT and home.ask(private, "Sara") == HOME
    assert untouched(provider)


def test_a_question_that_cannot_be_checked_stays(
    home: Home, provider: FakeProvider, monkeypatch: Any
) -> None:
    home.turned_on()

    def fails(*_arguments: Any, **_options: Any) -> None:
        raise RuntimeError("synthetic")

    monkeypatch.setattr(home.store, "all_memories", fails)
    assert home.ask() == KEPT and untouched(provider)


# Failures ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "reply", "outcome"),
    [
        (500, says("Nein"), "error"),
        (401, says("Nein"), "error"),
        (200, b"no JSON", "error"),
        (200, {"choices": []}, "error"),
        (200, [], "error"),
        (200, b" " * (300 * 1024), "error"),
        (200, says(f"Dein Schlüssel ist {KEY}."), "error"),
        (200, says("  \n"), "empty"),
        (200, {"choices": [{"message": {"content": None}}]}, "empty"),
        (200, {"choices": [{"message": {"content": "", "refusal": "No."}}]}, "refused"),
        (200, says("Teil", finish_reason="content_filter"), "refused"),
    ],
)
def test_without_a_proper_answer_the_model_at_home_answers(
    home: Home, provider: FakeProvider, status: int, reply: Any, outcome: str
) -> None:
    home.turned_on()
    provider.status, provider.reply = status, reply
    assert home.ask() == FAILED
    assert len(provider.requests) == 1 and home.outcomes() == [outcome]  # Asked once, not again.
    [listed] = home.client.get(CONTROL).json()
    assert listed["last_error"]["outcome"] == outcome and listed["last_answer"] is None
    assert listed["last_error"]["status"] == (status if status != 200 else None)


def test_a_redirect_is_not_followed(home: Home, provider: FakeProvider) -> None:
    home.turned_on()
    provider.status, provider.location = 307, "https://elsewhere.example/v1/chat/completions"
    assert home.ask() == FAILED
    assert len(provider.requests) == 1 and provider.looked_up == [HOST]


def test_a_slow_provider_is_not_waited_for(tmp_path: Path, provider: FakeProvider) -> None:
    home = Home(tmp_path / "slow.sqlite3", provider, timeout=0.5)
    home.turned_on()
    done = threading.Event()
    provider.before = lambda: done.wait(20)
    started = time.monotonic()
    try:
        assert home.ask() == FAILED and home.outcomes() == ["timeout"]
        assert HOST not in netguard._allowed_hosts
        assert time.monotonic() - started < 10
    finally:
        done.set()
        home.store.close()


def test_the_wait_for_the_devices_counts_as_well(
    tmp_path: Path, provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = Home(tmp_path / "slow.sqlite3", provider, timeout=2.0)
    home.turned_on()
    home.providers.home = devices = SlowDevices(0.5)
    left: list[float] = []
    send = wire.Call.send

    def measured(call: wire.Call, resolve: Any, tls: ssl.SSLContext, timeout: float) -> str:
        left.append(timeout)
        return send(call, resolve, tls, timeout)

    monkeypatch.setattr(wire.Call, "send", measured)
    assert home.ask().answer and 0 < left[0] <= 1.5
    # Nobody waits longer than that for the devices either, and then nothing is sent.
    devices.seconds = 30.0
    started = time.monotonic()
    assert home.ask() == KEPT and time.monotonic() - started < 10
    assert len(provider.requests) == 1
    home.store.close()


def test_a_certificate_for_nobody_we_trust_ends_the_request(home: Home, provider: FakeProvider) -> None:
    home.turned_on()
    home.providers._tls = ssl.create_default_context
    assert home.ask() == FAILED and home.outcomes() == ["error"]
    assert provider.connections == 1 and not provider.requests


def test_proxies_from_the_environment_are_not_used(
    home: Home, provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "HTTP_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    home.turned_on()
    assert home.ask().answer


def test_the_limit_of_the_day_counts_every_request(
    home: Home, provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.turned_on(daily_limit=2)
    provider.status = 500
    assert home.ask() == FAILED
    provider.status = 200
    assert home.ask().answer
    assert home.ask() == KEPT and len(provider.requests) == 2
    assert home.client.get(CONTROL).json()[0]["consents"][0]["used_today"] == 2
    # Agreeing again gives no more questions, the next day does.
    assert home.agree(1, daily_limit=2).status_code == 200
    assert home.ask() == KEPT
    monkeypatch.setattr(service, "start_of_day", lambda: time.time() + 1)
    assert home.ask().answer


# Withdrawing ---------------------------------------------------------------------------


def test_after_a_withdrawal_nothing_goes_out_and_the_key_is_gone(home: Home, provider: FakeProvider) -> None:
    number = home.turned_on()
    assert home.ask().answer
    person = f"{CONTROL}/{number}/people/{home.alex.id}"
    assert home.client.delete(person).status_code == 204
    assert home.ask() == HOME and len(provider.requests) == 1
    assert home.store._db.execute("SELECT COUNT(*) FROM provider_consents").fetchone()[0] == 0
    assert home.client.delete(person).status_code == 204  # Twice is no error.


@pytest.mark.parametrize(
    "how", ["withdraw", "switch off", "remove", "remove person", "agree again", "only on request"]
)
def test_a_request_under_way_ends_at_once(home: Home, provider: FakeProvider, how: str) -> None:
    number = home.turned_on()
    if how == "remove person":
        assert home.agree(number, "Sara", "synthetic-key-of-sara").status_code == 200
    if how == "only on request":
        home.providers.let_go_by_itself(number, home.alex.id, True)
    question = UNASKED if how == "only on request" else QUESTION
    name = "Sara" if how == "remove person" else "Alex"
    person = home.people[name].id
    arrived, done = threading.Event(), threading.Event()

    def hold() -> None:
        arrived.set()
        done.wait(20)

    provider.before = hold
    answered = threading.Event()
    answers: list[Outside] = []

    async def ask() -> None:
        # Noted here, because asyncio.run also waits for the thread that still reads.
        answers.append(await home.providers.ask(home.people[name], question))
        answered.set()

    asking = threading.Thread(target=lambda: asyncio.run(ask()))
    asking.start()
    try:
        assert arrived.wait(20)
        if how == "withdraw":
            home.client.delete(f"{CONTROL}/{number}/people/{person}")
        elif how == "switch off":
            home.switch(number, False)
        elif how == "remove":
            home.client.delete(f"{CONTROL}/{number}")
        elif how == "remove person":
            assert home.client.delete(f"/api/control/people/{person}").status_code == 204
        elif how == "only on request":
            only = home.client.patch(f"{CONTROL}/{number}/people/{person}", json={"by_itself": False})
            assert only.status_code == 200
        else:
            assert home.agree(number, key="synthetic-new-key").status_code == 200
        assert answered.wait(5)  # Long before the provider answers.
        assert answers == [HOME] and home.outcomes() == ["stopped"]
    finally:
        done.set()
        asking.join(20)
    assert home.outcomes() == ["stopped"] and HOST not in netguard._allowed_hosts


def test_stopping_never_takes_the_encryption_off(home: Home) -> None:
    provider = home.providers.book.provider(home.turned_on())
    assert provider is not None
    call = wire.Call(provider, KEY, SENT, lambda: True)
    assert KEY not in repr(call) and "Himmel" not in repr(call)
    ours, theirs = socket.socketpair()
    with trusting().wrap_socket(ours, server_hostname=HOST, do_handshake_on_connect=False) as wrapped, theirs:
        call._connection = SimpleNamespace(sock=wrapped)  # type: ignore[assignment]
        call.stop()
        # Without it, what another thread writes at this moment would go out in the clear.
        assert wrapped._sslobj is not None  # type: ignore[attr-defined]
        with pytest.raises(OSError):
            wrapped.sendall(KEY.encode())
        assert theirs.recv(100) == b""


def test_a_withdrawal_before_the_connection_sends_nothing(home: Home, provider: FakeProvider) -> None:
    home.turned_on()
    # While the name is looked up, and the same with what the caller checks, such as a pairing.
    provider.looking_up = lambda: home.providers.withdraw(1, home.alex.id)
    assert home.ask() == HOME and not provider.requests and not provider.connections
    assert home.agree(1).status_code == 200
    provider.looking_up = lambda: paired.clear()
    paired = threading.Event()
    paired.set()
    assert home.ask(allowed=paired.is_set) == HOME and not provider.requests
    assert len(provider.looked_up) == 2 and not provider.connections


def test_an_answer_that_arrives_with_a_withdrawal_is_not_used(home: Home, provider: FakeProvider) -> None:
    home.turned_on()
    provider.before = lambda: home.providers.book.withdraw(1, home.alex.id)
    assert home.ask() == HOME and home.outcomes() == ["stopped"]


def test_an_interrupted_question_is_dropped(home: Home, provider: FakeProvider) -> None:
    home.turned_on()
    arrived, done = threading.Event(), threading.Event()

    def hold() -> None:
        arrived.set()
        done.wait(20)

    provider.before = hold

    async def interrupt() -> None:
        asking = asyncio.create_task(home.providers.ask(home.alex, QUESTION))
        assert await asyncio.to_thread(arrived.wait, 20)
        asking.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asking
        assert home.outcomes() == ["stopped"] and not home.providers._calls

    try:
        asyncio.run(interrupt())
    finally:
        done.set()


# The network guard -----------------------------------------------------------------------


def test_the_guard_lets_the_host_through_only_during_a_question(home: Home, provider: FakeProvider) -> None:
    seen: list[bool] = []
    provider.looking_up = lambda: seen.append(HOST in netguard._allowed_hosts)
    home.turned_on()
    assert HOST not in netguard._allowed_hosts
    home.ask()
    assert seen == [True] and HOST not in netguard._allowed_hosts


@pytest.mark.parametrize("end", ["answer", "cancel", "withdraw", "same host"])
def test_each_host_closes_with_its_last_question(home: Home, provider: FakeProvider, end: str) -> None:
    arrived, release = threading.Event(), threading.Event()
    first = threading.Event()

    def hold() -> None:
        arrived.set()
        release.wait(20)

    async def overlap(other: FakeProvider) -> None:
        def resolve(host: str, port: int) -> list[Address]:
            if host == OTHER_HOST:
                return other.resolve(HOST, port)
            return provider.resolve(host, port)

        service = Providers(home.store, resolve=resolve, tls=trusting)
        number = home.turned_on()
        host = HOST if end == "same host" else OTHER_HOST
        second = service.book.add("Second", f"https://{host}/v1", MODEL)
        sara = home.people["Sara"]
        service.agree(second, sara.id, KEY, 10)
        service.switch(second.id, True)
        slow = provider if host == HOST else other
        slow.before = hold
        waiting = asyncio.create_task(service.ask(sara, QUESTION))
        try:
            assert await asyncio.to_thread(arrived.wait, 10)
            provider.before = first.set
            if end in ("cancel", "withdraw"):

                def block() -> None:
                    first.set()
                    release.wait(20)

                provider.before = block
            asking = asyncio.create_task(service.ask(home.alex, QUESTION))
            assert await asyncio.to_thread(first.wait, 10)
            if end == "cancel":
                asking.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asking
            elif end == "withdraw":
                service.withdraw(number, home.alex.id)
                assert await asking == HOME
            else:
                assert (await asking).answer
            assert {HOST, OTHER_HOST} & netguard._allowed_hosts == {host}
        finally:
            release.set()
            assert (await waiting).answer
        assert not {HOST, OTHER_HOST} & netguard._allowed_hosts

    with fake_provider() as other:
        asyncio.run(overlap(other))


@pytest.mark.parametrize("first", ["calendar", "integration"])
def test_shared_host_stays_open_until_the_last_user_leaves(
    home: Home, provider: FakeProvider, first: str
) -> None:
    book = calendar_book(home.store)
    source = book.add_source(None, "Club", f"https://{HOST}/feed", HOST, external=True)
    book.allow_external(source.id, True)
    calendar = CalendarSync(home.store)
    calendar.refresh_guard()
    server = home.store.add_mcp_server("Remote", f"https://{HOST}/mcp", "", allow_public=True)
    integrations = McpTools(home.store, ToolRegistry())
    integrations.refresh_guard()
    home.providers.home = Devices()
    home.turned_on()
    seen: list[bool] = []

    def withdraw(feature: str) -> None:
        if feature == "calendar":
            book.allow_external(source.id, False)
            calendar.refresh_guard()
        else:
            home.store.remove_mcp_server(server.id)
            integrations.forget(server.id)
        seen.append(HOST in netguard._allowed_hosts)

    withdraw(first)
    provider.before = lambda: withdraw("integration" if first == "calendar" else "calendar")
    assert home.ask().answer
    assert seen == [True, True]
    assert HOST not in netguard._allowed_hosts


def test_a_revocation_between_lookup_and_connect_only_repeats_the_lookup(
    home: Home, provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.turned_on()
    connect = local_http._connect
    with fake_provider() as other:

        def resolve(host: str, port: int) -> list[Address]:
            assert host == OTHER_HOST
            addresses = other.resolve(HOST, port)
            if len(other.looked_up) == 1:
                assert home.ask().answer
            return addresses

        def guarded(addresses: list[Address], timeout: float | None) -> socket.socket:
            if addresses[0][1][1] == other.port and len(other.looked_up) == 1:
                raise netguard.OutboundConnectionBlocked
            return connect(addresses, timeout)

        monkeypatch.setattr(local_http, "_connect", guarded)
        service = Providers(home.store, resolve=resolve, tls=trusting)
        second = service.book.add("Second", f"https://{OTHER_HOST}/v1", MODEL)
        sara = home.people["Sara"]
        service.agree(second, sara.id, KEY, 10)
        service.switch(second.id, True)
        assert asyncio.run(service.ask(sara, QUESTION)).answer
        assert len(other.looked_up) == 2
        assert len(other.requests) == len(provider.requests) == 1
        assert not {HOST, OTHER_HOST} & netguard._allowed_hosts


@pytest.mark.parametrize("feature", ["calendar", "integration"])
def test_a_host_allowed_for_another_feature_stays_allowed(home: Home, feature: str) -> None:
    if feature == "calendar":
        book = calendar_book(home.store)
        source = book.add_source(None, "Verein", f"https://{HOST}/feed.ics", HOST, external=True)
        book.allow_external(source.id, True)
        CalendarSync(home.store).refresh_guard()
    else:
        home.store.add_mcp_server("Club", f"https://{HOST}/mcp", "", allow_public=True)
        home.providers.home = Devices()
        McpTools(home.store, ToolRegistry()).refresh_guard()
    home.turned_on()
    assert home.ask().answer and HOST in netguard._allowed_hosts


def test_the_host_is_closed_also_when_nobody_can_say_who_else_needs_it(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pebbo.tools import mcp

    def fails(_store: Store) -> None:
        raise RuntimeError("synthetic")

    home.turned_on()
    monkeypatch.setattr(mcp, "wanted_public_hosts", fails)
    assert home.ask().answer
    assert HOST not in netguard._allowed_hosts and home.outcomes() == ["answered"]


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "192.168.1.5", "100.64.0.1", "::ffff:10.0.0.1", "224.0.0.1"]
)
def test_a_name_that_leads_home_is_no_provider(monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    found = [(socket.AF_INET, 1, 6, "", ("8.8.8.8", 443)), (family, 1, 6, "", (address, 443))]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: found)
    with pytest.raises(OSError, match="public internet"):
        wire.public_addresses(HOST, 443)
    del found[1]
    assert wire.public_addresses(HOST, 443) == [(socket.AF_INET, ("8.8.8.8", 443))]


@pytest.mark.parametrize(
    "address",
    [
        "http://provider.example/v1",
        "provider.example/v1",
        "https://user:synthetic-marker@provider.example/v1",
        "https://provider.example/v1?key=synthetic-marker",
        "https://provider.example/v1#x",
        "https://127.0.0.1/v1",
        "https://127.1/v1",
        "https://0x7f.0.0.1/v1",
        "https://[::1]/v1",
        "https://8.8.8.8/v1",
        "https://localhost/v1",
        "https://nas/v1",
        "https://nas.local/v1",
        "https://provider.example./v1",
        "https://provider.example/../v1",
        "https://provider.example/v 1",
        "https://pröv.example/v1",
        "https://provider.example:port/v1",
        "https://",
    ],
)
def test_only_a_plain_https_address_outside_is_taken(home: Home, address: str) -> None:
    refused = home.client.post(CONTROL, json={"name": "Extern", "base_url": address, "model": MODEL})
    assert refused.status_code == 400 and "synthetic-marker" not in refused.text
    assert home.client.get(CONTROL).json() == []


def test_an_address_is_stored_in_one_form() -> None:
    assert provider_address(" https://Provider.Example:443/v1/ ") == ADDRESS
    assert provider_address("https://provider.example:8443") == "https://provider.example:8443"


# Keys, restart and the log ----------------------------------------------------------------


def test_the_key_and_the_question_appear_nowhere(home: Home, provider: FakeProvider) -> None:
    logged: list[str] = []
    sink = logger.add(lambda message: logged.append(str(message)), level="TRACE")
    try:
        home.turned_on()
        home.ask()
        provider.status = 500
        home.ask()
        answers = [home.client.get(path).text for path in (CONTROL, f"{CONTROL}/requests")]
        answers.append(home.agree(1).text)
        bad = home.agree(1, key=f"{KEY} with a space")
        assert bad.status_code == 400
        answers += [bad.text, home.client.put(f"{CONTROL}/1/people/1", json={"key": KEY}).text]
    finally:
        logger.remove(sink)
    text = "".join([*logged, *answers, *map(repr, home.providers.book.consents())])
    assert KEY not in text and "Himmel" not in text and "Streuung" not in text
    [stored] = home.store._db.execute("SELECT key FROM provider_consents").fetchone()
    assert vault.is_sealed(stored) and home.store.vault.open(stored) == KEY
    [sent] = {request["host"] for request in home.client.get(f"{CONTROL}/requests").json()}
    assert sent == HOST


def test_the_log_says_who_when_where_how_long_and_how_it_ended(home: Home) -> None:
    home.turned_on()
    before = time.time()
    home.ask()
    [entry] = home.client.get(f"{CONTROL}/requests").json()
    assert before - 1 <= entry.pop("at") <= time.time() + 1 and 0 <= entry.pop("seconds") < 10
    assert entry == {"person_id": home.alex.id, "host": HOST, "outcome": "answered", "status": None}


def test_a_restart_keeps_what_was_agreed_and_what_was_withdrawn(
    tmp_path: Path, provider: FakeProvider
) -> None:
    path = tmp_path / "pebbo.sqlite3"
    home = Home(path, provider)
    number = home.turned_on()
    home.store.close()
    home = Home(path, provider)
    assert HOST not in netguard._allowed_hosts and home.ask().answer
    home.client.delete(f"{CONTROL}/{number}/people/{home.alex.id}")
    home.store.close()
    home = Home(path, provider)
    assert home.ask() == HOME and len(provider.requests) == 1
    home.store.close()


def test_without_the_key_file_nothing_is_asked(tmp_path: Path, provider: FakeProvider) -> None:
    path = tmp_path / "pebbo.sqlite3"
    home = Home(path, provider)
    home.turned_on()
    home.store.close()
    (path.parent / vault.KEY_DIR / vault.KEY_FILE).unlink()
    home = Home(path, provider)
    assert home.ask() == HOME and untouched(provider)
    assert home.client.get(CONTROL).json()[0]["consents"][0]["locked"] is True
    home.store.close()


def test_a_restored_copy_asks_nobody_until_someone_agrees_again(
    tmp_path: Path, provider: FakeProvider
) -> None:
    import sqlite3

    from pebbo.setup import restore

    path = tmp_path / "pebbo.sqlite3"
    home = Home(path, provider)
    number = home.turned_on()
    home.ask()
    home.store.close()
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        restore._bring_up_to_date(db)
        with db:
            items = {item.id: item.message for item in restore._take_out(db, time.time(), time.time())}
            shown = {entry.item.id: entry.item.message for entry in restore._providers(db)}
            # As after the owner's release.
            db.execute("UPDATE restored_from_backup SET state = 'released'")
    assert "1 consent(s) with their keys" in items["providers"]
    assert "switched off" in shown["provider-1"] and HOST in shown["provider-1"]

    home = Home(path, provider)
    page = home.client.get(CONTROL)
    home.client.headers[HEADER] = page.headers[HEADER]  # As the control centre does.
    [listed] = page.json()
    assert listed["enabled"] is False and listed["consents"] == [] and home.outcomes() == ["answered"]
    home.switch(number, True)  # On alone is no consent.
    assert home.ask() == HOME and len(provider.requests) == 1
    assert home.agree(number).status_code == 200
    assert home.ask().answer
    home.store.close()


def test_the_content_is_valid_json_for_any_question(home: Home) -> None:
    shown = home.preview(home.add(), 'Warum heisst "Quark" so?')
    assert json.loads(shown["content"])["messages"][1]["content"] == 'Warum heisst "Quark" so?'
