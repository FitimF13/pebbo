"""What Pebbo sends to a model or another instance stays at home: no proxy, no redirect, and only
addresses that were checked. For the app chat, the streamed voice answers and the handoffs.

Every service here is a stand-in on 127.0.0.1 with a port of its own and synthetic content.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx2
import pytest
from clients import local_client
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pebbo import netguard
from pebbo.access import REFUSAL
from pebbo.app import create_app
from pebbo.chat import complete
from pebbo.compute_api import compute_router
from pebbo.config import ServerConfig
from pebbo.instances.peers import PeerError, Peers, http_transport
from pebbo.local_http import NotLocalError, StatusError, fetch, local_addresses
from pebbo.models_router import ComputeDevice, ModelRouter, device_address
from pebbo.settings import local_url
from pebbo.setup import doctor
from pebbo.store import Store
from pebbo.voice.local_llm import LocalOllamaLLMService, home_client

MODEL = "synthetic-model"
TOKEN = "synthetic-token-for-the-other-instance"  # noqa: S105 (a fake token)
SECRET = "synthetic-marker"  # noqa: S105 (a fake password)
SAID = "Synthetischer Satz einer Person"
PROXY_VARIABLES = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")


class Service:
    """A local HTTP service that records what it is sent and answers like a model or an instance."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []
        self.tokens: list[str] = []
        self.bodies: list[bytes] = []
        self.redirect_to = ""
        self.answer: tuple[int, bytes] | None = None
        service = self

        class Handler(BaseHTTPRequestHandler):
            def respond(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                service.requests.append((self.command, self.path))
                service.tokens.append(self.headers.get("Authorization") or "")
                service.bodies.append(body)
                streamed = b'"stream": true' in body or b'"stream":true' in body
                if service.redirect_to:
                    status, answer = 307, b""
                elif service.answer is not None:
                    status, answer = service.answer
                elif streamed:
                    status, answer = 200, _stream("Hallo", " zusammen")
                elif self.path == "/api/peer/v2/handoff":
                    receipt = {"status": "received", "delivery": json.loads(body)["delivery"]}
                    status, answer = 200, json.dumps(receipt).encode()
                elif self.path == "/api/peer/v2/pair":
                    status, answer = 200, json.dumps({"token": TOKEN, "name": "Zuhause"}).encode()
                else:
                    message = {"role": "assistant", "content": "Hallo zusammen"}
                    reply = {"choices": [{"message": message}], "status": "received", "token": TOKEN}
                    status, answer = 200, json.dumps(reply).encode()
                self.send_response(status)
                if service.redirect_to:
                    self.send_header("Location", service.redirect_to + self.path)
                if streamed and status == 200:
                    self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            do_GET = do_POST = do_CONNECT = respond

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_port
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)


def _stream(*words: str) -> bytes:
    """A streamed chat completion, as Ollama sends it."""
    events = [
        {
            "id": "synthetic",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": MODEL,
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": word}, "finish_reason": None}],
        }
        for word in words
    ]
    return b"".join(f"data: {json.dumps(event)}\n\n".encode() for event in events) + b"data: [DONE]\n\n"


@pytest.fixture
def start() -> Iterator[Callable[[], Service]]:
    services: list[Service] = []

    def new() -> Service:
        services.append(Service())
        return services[-1]

    yield new
    for service in services:
        service.close()


@pytest.fixture
def service(start: Callable[[], Service]) -> Service:
    return start()


class Names:
    """Stands in for the name service of a home network."""

    def __init__(self) -> None:
        self.lookups: list[str] = []
        # Extra addresses a name leads to, before the stand-in on 127.0.0.1.
        self.first: dict[str, list[tuple[socket.AddressFamily, str]]] = {}


@pytest.fixture(autouse=True)
def names(monkeypatch: pytest.MonkeyPatch) -> Names:
    """``worker.test`` is a computer at home and ``cloud.test`` a public one. ``moving.test`` is
    at home when it is first looked up and public from then on."""
    lookup = socket.getaddrinfo
    known = Names()

    def fake(host: Any, port: Any = None, *args: Any, **kwargs: Any) -> Any:
        if not isinstance(host, str) or not host.endswith(".test"):
            return lookup(host, port, *args, **kwargs)
        known.lookups.append(host)
        moved = host == "moving.test" and known.lookups.count(host) > 1
        if host == "cloud.test" or moved:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", port))]
        found = []
        for family, address in known.first.get(host, []):
            end = (address, port, 0, 0) if family == socket.AF_INET6 else (address, port)
            found.append((family, socket.SOCK_STREAM, 6, "", end))
        return [*found, (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return known


@pytest.fixture
def proxy(start: Callable[[], Service], monkeypatch: pytest.MonkeyPatch) -> Service:
    """A proxy that the environment asks every program to use."""
    proxy = start()
    for name in PROXY_VARIABLES:
        monkeypatch.setenv(name, proxy.url)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    return proxy


def streamed(base_url: str) -> str:
    """The answer of a voice conversation, streamed by the client Pipecat uses for it."""

    async def ask() -> str:
        llm = LocalOllamaLLMService(base_url=base_url, settings=LocalOllamaLLMService.Settings(model=MODEL))
        try:
            chunks = await llm._client.chat.completions.create(
                model=MODEL, messages=[{"role": "user", "content": SAID}], stream=True
            )
            return "".join([chunk.choices[0].delta.content or "" async for chunk in chunks])
        finally:
            await llm._client.close()

    return asyncio.run(ask())


def handoff(url: str) -> str:
    body = {"content": SAID, "person": "Alex", "delivery": "a" * 32}
    return str(http_transport(f"{url}/api/peer/v2/handoff", body, TOKEN).get("status"))


# Every kind of request that used to have an HTTP client of its own: (name, send to this address).
CLIENTS: list[tuple[str, Callable[[str], object]]] = [
    ("chat", lambda url: complete(f"{url}/v1", MODEL, [{"role": "user", "content": SAID}])),
    ("voice", lambda url: streamed(f"{url}/v1")),
    ("instance", handoff),
]
clients = pytest.mark.parametrize("send", [send for _, send in CLIENTS], ids=[name for name, _ in CLIENTS])


def reasons(error: BaseException) -> list[BaseException]:
    """An error and what caused it. The OpenAI client wraps the reason for a failed connection."""
    found = [error]
    while found[-1].__cause__ is not None:
        found.append(found[-1].__cause__)
    return found


# Proxies, redirects and addresses ------------------------------------------


@clients
@pytest.mark.parametrize("host", ["127.0.0.1", "worker.test"])
def test_nothing_goes_through_a_proxy(
    service: Service, proxy: Service, send: Callable[[str], object], host: str
) -> None:
    answer = send(f"http://{host}:{service.port}")

    assert answer in ("Hallo zusammen", "received")
    assert proxy.requests == [] and proxy.bodies == []
    assert len(service.requests) == 1 and SAID.encode() in service.bodies[0]


@clients
def test_a_redirect_is_not_followed(
    start: Callable[[], Service], service: Service, send: Callable[[str], object]
) -> None:
    elsewhere = start()
    service.redirect_to = elsewhere.url

    with pytest.raises(Exception) as refused:  # The OpenAI client has errors of its own.
        send(service.url)

    assert "307" in str(refused.value)
    assert len(service.requests) == 1
    assert elsewhere.requests == [] and elsewhere.tokens == []


@clients
@pytest.mark.parametrize("address", ["http://cloud.test", "http://8.8.8.8"])
def test_a_public_address_is_refused_even_if_the_guard_allows_it(
    send: Callable[[str], object], address: str
) -> None:
    # A host the owner allowed for something else, a calendar for example, is no target here.
    netguard.allow(["cloud.test", "8.8.8.8"])
    try:
        with pytest.raises(Exception) as refused:
            send(address)
    finally:
        netguard.revoke(["cloud.test", "8.8.8.8"])

    assert any(isinstance(reason, NotLocalError) for reason in reasons(refused.value))


@clients
def test_the_connection_goes_to_the_address_that_was_checked(
    service: Service, names: Names, send: Callable[[str], object]
) -> None:
    # A second look-up would lead to a public address, which the guard around the tests refuses.
    answer = send(f"http://moving.test:{service.port}")

    assert answer in ("Hallo zusammen", "received")
    assert names.lookups == ["moving.test"]
    assert len(service.requests) == 1


@clients
def test_a_name_with_a_public_address_among_its_addresses_is_refused(
    service: Service, names: Names, send: Callable[[str], object]
) -> None:
    names.first["mixed.test"] = [(socket.AF_INET, "8.8.8.8")]

    with pytest.raises(Exception) as refused:
        send(f"http://mixed.test:{service.port}")

    assert any(isinstance(reason, NotLocalError) for reason in reasons(refused.value))
    assert service.requests == []


@clients
def test_the_next_address_is_tried_when_one_does_not_answer(
    service: Service, names: Names, send: Callable[[str], object]
) -> None:
    # Like "localhost" with a model that listens on 127.0.0.1 only. The test holds the port on
    # ::1 itself without listening, so no other program can answer there.
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as silent:
        try:
            silent.bind(("::1", service.port))
        except OSError:
            pytest.skip("This computer has no IPv6 loopback address, or the port is taken there.")
        names.first["both.test"] = [(socket.AF_INET6, "::1")]

        answer = send(f"http://both.test:{service.port}")

    assert answer in ("Hallo zusammen", "received")
    assert len(service.requests) == 1


@clients
@pytest.mark.parametrize("credentials", [f"user:{SECRET}@", f"{SECRET}@", f"user:12/{SECRET}@"])
def test_credentials_in_the_address_are_refused_without_repeating_them(
    service: Service, send: Callable[[str], object], credentials: str
) -> None:
    with pytest.raises(ValueError, match="must not contain") as refused:
        send(f"http://{credentials}127.0.0.1:{service.port}")

    assert SECRET not in str(refused.value)
    assert service.requests == []


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "127.8.9.10",
        "10.1.2.3",
        "172.16.0.1",
        "172.31.255.254",
        "192.168.178.20",
        "169.254.10.20",
        "100.64.0.1",
        "100.127.255.254",
        "::1",
        "fd12:3456::1",
        "fe80::1%eth0",
        "::ffff:192.168.1.5",
    ],
)
def test_addresses_at_home(address: str) -> None:
    assert netguard.is_home_address(address)


@pytest.mark.parametrize(
    "address",
    [
        "8.8.8.8",
        "0.0.0.0",  # noqa: S104 - an address to refuse, nothing binds
        "255.255.255.255",
        "224.0.0.251",
        "240.0.0.1",
        "192.0.2.1",
        "198.18.0.1",
        "172.32.0.1",
        "100.128.0.1",
        "::",
        "ff02::fb",
        "2001:db8::1",
        "2001::1",
        "2606:4700:4700::1111",
        "::ffff:8.8.8.8",
        "worker.test",
        "",
    ],
)
def test_addresses_that_are_not_at_home(address: str) -> None:
    assert not netguard.is_home_address(address)
    if ":" not in address and address.count(".") == 3:
        with pytest.raises(NotLocalError):
            local_addresses(f"http://{address}:11434/v1")
        with pytest.raises(ValueError, match="home network"):
            local_url(f"http://{address}:11434")


def test_an_address_that_is_no_http_address_is_refused() -> None:
    for address in ("file:///etc/passwd", "ftp://127.0.0.1/v1", "http://", "http://127.0.0.1:port"):
        with pytest.raises(ValueError, match="http://"):
            local_addresses(address)
        with pytest.raises(ValueError, match="http://"):
            complete(address, MODEL, [])


def test_an_answer_that_is_not_success_is_an_error(service: Service) -> None:
    service.answer = (500, b"synthetic failure")

    with pytest.raises(StatusError, match="500") as failed:
        fetch(f"{service.url}/v1/models", timeout=5, limit=100)

    assert failed.value.status == 500 and "synthetic" not in str(failed.value)


# The streamed client on its own ---------------------------------------------


def test_the_streamed_client_keeps_the_name_for_the_service(service: Service, proxy: Service) -> None:
    hosts: list[str] = []

    async def note(request: httpx2.Request) -> None:
        hosts.append(request.headers["host"])

    async def ask() -> httpx2.Response:
        async with home_client() as client:
            client.event_hooks["request"] = [note]
            return await client.get(f"http://worker.test:{service.port}/v1/models")

    response = asyncio.run(ask())

    assert response.status_code == 200 and str(response.request.url).startswith("http://worker.test:")
    assert hosts == [f"worker.test:{service.port}"]
    assert proxy.requests == []


def test_the_streamed_client_refuses_before_it_connects(service: Service) -> None:
    async def ask(url: str) -> None:
        async with home_client() as client:
            await client.get(url)

    for url in ("http://cloud.test/v1/models", "http://8.8.8.8/v1/models", "http://0.0.0.0/v1/models"):
        with pytest.raises(NotLocalError):
            asyncio.run(ask(url))
    with pytest.raises(ValueError, match="must not contain"):
        asyncio.run(ask(f"http://user:{SECRET}@127.0.0.1:{service.port}/v1/models"))
    assert service.requests == []


# Handoffs between instances -------------------------------------------------


def paired(address: str) -> tuple[Peers, int]:
    """An instance that is paired with one at ``address`` and has a handoff waiting for approval."""
    peers = Peers(Store(":memory:"), "Büro", "http://127.0.0.1:8101")
    peers.store.add_person("Alex", "owner")
    peers.accept(peers.invite(), "Zuhause", address, TOKEN)
    return peers, peers.prepare("Alex", SAID).id


def test_an_approved_handoff_goes_straight_to_the_other_instance(service: Service, proxy: Service) -> None:
    peers, handoff_id = paired(service.url)

    assert peers.decide(handoff_id, approve=True).status == "sent"

    assert service.requests == [("POST", "/api/peer/v2/handoff")]
    assert service.tokens == [f"Bearer {TOKEN}"]
    assert proxy.requests == []


def test_a_handoff_is_not_sent_on_after_a_redirect(start: Callable[[], Service], service: Service) -> None:
    elsewhere = start()
    service.redirect_to = elsewhere.url
    peers, handoff_id = paired(service.url)

    assert peers.decide(handoff_id, approve=True).status == "failed"

    assert elsewhere.requests == [] and elsewhere.tokens == [] and elsewhere.bodies == []


@pytest.mark.parametrize("address", ["http://cloud.test:8100", "http://8.8.8.8:8100", "ftp://127.0.0.1"])
def test_a_handoff_never_leaves_for_an_address_that_is_not_at_home(address: str) -> None:
    # The other instance names its own address when it pairs, so it is checked when it is used.
    peers, handoff_id = paired(address)

    assert peers.decide(handoff_id, approve=True).status == "failed"


def test_pairing_does_not_send_the_code_to_an_address_that_is_not_at_home(service: Service) -> None:
    peers = Peers(Store(":memory:"), "Büro", "http://127.0.0.1:8101")

    for address in ("http://cloud.test:8100", f"http://user:{SECRET}@127.0.0.1:{service.port}"):
        with pytest.raises(PeerError, match="nicht erreichbar") as refused:
            peers.connect(address, "123456")
        assert SECRET not in str(refused.value)
    assert peers.peers() == [] and service.requests == []

    assert peers.connect(f"http://worker.test:{service.port}", "123456").address.startswith("http://worker")
    assert service.requests == [("POST", "/api/peer/v2/pair")] and service.tokens == [""]


def test_an_answer_that_is_no_object_is_not_a_receipt(service: Service) -> None:
    service.answer = (200, b'["received"]')

    with pytest.raises(ValueError, match="JSON object"):
        handoff(service.url)


# Compute devices ------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        f"http://user:{SECRET}@192.168.1.30:11434/v1",
        f"http://{SECRET}@192.168.1.30:11434/v1",
        f"http://192.168.1.30:11434/v1?key={SECRET}",
        f"http://192.168.1.30:11434/v1#{SECRET}",
        f"http://192.168.1.30:11434/v1 {SECRET}",
        f"http://192.168.1.30:{SECRET}/v1",
        f"ftp://192.168.1.30/{SECRET}",
        f"http://{SECRET}.example:11434/v1",
        "http://8.8.8.8:11434/v1",
        "http://0.0.0.0:11434/v1",
        "http://224.0.0.251:11434/v1",
        "http://[2001:db8::1]:11434/v1",
        "http://2130706433:11434/v1",
    ],
)
def test_a_compute_device_needs_a_plain_address_at_home(address: str) -> None:
    router = ModelRouter(Store(":memory:"), ComputeDevice(0, "Dieser Rechner", "", "", 0))
    app = FastAPI()
    app.include_router(compute_router(router))

    with pytest.raises(ValueError, match=r"Adresse|Rechner") as refused:
        router.add("Worker", address, MODEL)
    answer = local_client(app).post(
        "/api/control/compute", json={"name": "Worker", "base_url": address, "model": MODEL}
    )

    assert SECRET not in str(refused.value)
    assert answer.status_code == 400 and SECRET not in answer.text
    assert [device.name for device in router.devices()] == ["Dieser Rechner"]


def test_usual_addresses_of_compute_devices_are_kept() -> None:
    assert device_address(" http://192.168.1.30:11434/v1/ ") == "http://192.168.1.30:11434/v1"
    assert device_address("http://localhost:11434/v1") == "http://localhost:11434/v1"
    assert device_address("https://[fd00::30]:8443/v1") == "https://[fd00::30]:8443/v1"
    assert device_address("http://100.70.1.2:11434/v1") == "http://100.70.1.2:11434/v1"
    assert device_address("http://192.168.1.30") == "http://192.168.1.30"


# The doctor and a core on a network address ---------------------------------


def test_doctor_knows_a_core_that_listens_on_a_network_address(service: Service, tmp_path: Path) -> None:
    # Such a core sees the doctor's request come from its own network address, not from this
    # computer, and refuses it. This is the refusal a real core gives.
    from_the_network = TestClient(
        create_app(), base_url="http://192.168.1.20:8100", client=("192.168.1.20", 50000)
    )
    refusal = from_the_network.get("/health")
    assert refusal.status_code == 403 and refusal.content == REFUSAL
    server = ServerConfig(host="127.0.0.1", port=service.port, web_dist=None)

    service.answer = (403, refusal.content)
    item = doctor._port(server, tmp_path)[0]
    assert item.status == "ok" and "is running" in item.message

    service.answer = (403, b"Forbidden")
    item = doctor._port(server, tmp_path)[0]
    assert item.status == "error" and "Another program" in item.message

    service.answer = (200, REFUSAL)
    assert doctor._port(server, tmp_path)[0].status == "error"


# Voice connections ----------------------------------------------------------


def test_the_core_gives_a_voice_connection_no_stun_or_turn_server(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without a list of its own, the WebRTC library would ask a public STUN server.
    from pipecat.transports.smallwebrtc import request_handler

    from pebbo.app import _add_voice_routes

    made: list[dict[str, Any]] = []

    class Handler:
        def __init__(self, **options: Any) -> None:
            made.append(options)

        async def close(self) -> None: ...

    monkeypatch.setattr(request_handler, "SmallWebRTCRequestHandler", Handler)

    _add_voice_routes(FastAPI(), object())  # type: ignore[arg-type]

    assert made == [{"ice_servers": []}]
