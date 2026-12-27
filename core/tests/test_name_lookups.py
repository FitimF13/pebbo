"""The running core asks nobody for the address of a name that nobody entered (decision 201)."""

import asyncio
import socket
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
from clients import change_entry, local_client
from counting_resolver import STRANGER, WAYS, Resolver, with_socket
from mcp.server.mcpserver import MCPServer
from mcp_server import mcp_url

from pebbo import local_http, netguard, runtime
from pebbo.app import create_app
from pebbo.calendars import sync as calendars
from pebbo.calendars.storage import calendar_book
from pebbo.instances.peers import http_transport
from pebbo.netguard import OutboundConnectionBlocked
from pebbo.providers import wire
from pebbo.public_hosts import HomeNames, PublicHosts
from pebbo.remote.link import RelayLink
from pebbo.remote.storage import RelayBook
from pebbo.setup import doctor, home
from pebbo.store import McpServer, Store
from pebbo.tools.mcp import McpTools, open_session
from pebbo.tools.registry import ToolRegistry
from pebbo.voice.local_llm import home_client

PUBLIC = "8.8.8.8"
# Both ways to ask whose an address is, below the guard only once the test runs.
WHOSE: list[Callable[[Any], object]] = [
    lambda host: socket.gethostbyaddr(host),
    lambda host: socket.getnameinfo((host, 443), 0),
]


@pytest.fixture
def resolver() -> Iterator[Resolver]:
    """The runtime guard above a resolver that counts."""
    netguard.uninstall()
    with pytest.MonkeyPatch.context() as patch:
        found = Resolver()
        found.install(patch)
        netguard.install()
        yield found
        netguard.uninstall()


@pytest.fixture
def store() -> Iterator[Store]:
    opened = Store(":memory:")
    yield opened
    opened.close()


async def _httpx() -> None:
    async with httpx2.AsyncClient(trust_env=False) as client:
        await client.get(f"https://{STRANGER}/")


@pytest.mark.parametrize("way", WAYS)
def test_a_name_nobody_entered_is_refused_before_anyone_is_asked(resolver: Resolver, way: str) -> None:
    with pytest.raises(OutboundConnectionBlocked):
        WAYS[way]()
    assert resolver.asked == []


# Skipped on Windows and nowhere else: a green run on Linux, as in CI, means that it ran.
@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no sendmsg")
def test_sendmsg_is_checked_as_well(resolver: Resolver) -> None:
    for host in (STRANGER, PUBLIC):
        with pytest.raises(OutboundConnectionBlocked):
            with_socket(lambda own, to=host: own.sendmsg([b"x"], [], 0, (to, 9)), socket.SOCK_DGRAM)  # type: ignore[misc]
    assert resolver.asked == []


def test_http_libraries_ask_nobody(resolver: Resolver) -> None:
    with pytest.raises(httpx2.ConnectError):
        asyncio.run(_httpx())
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with pytest.raises(urllib.error.URLError) as refused:
        direct.open(f"https://{STRANGER}/", timeout=1)
    assert isinstance(refused.value.reason, OutboundConnectionBlocked)
    # A proxy from the environment is a name like any other.
    proxied = urllib.request.build_opener(urllib.request.ProxyHandler({"https": f"http://{STRANGER}:3128"}))
    with pytest.raises(urllib.error.URLError):
        proxied.open("https://huggingface.co/", timeout=1)
    assert resolver.asked == []


def test_an_address_as_bytes_is_checked_like_one_as_text(resolver: Resolver) -> None:
    for action in (
        lambda own: own.connect((PUBLIC.encode(), 443)),
        lambda own: own.connect_ex((bytearray(PUBLIC.encode()), 443)),
    ):
        with pytest.raises(OutboundConnectionBlocked):
            with_socket(action)


def test_this_computer_and_addresses_need_no_permission(
    resolver: Resolver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: "Desk-PC")
    resolver.answers = {"localhost": "127.0.0.1", "Desk-PC": "192.168.1.20", "DESK-pc": "192.168.1.20"}

    assert socket.getaddrinfo("localhost", 80)[0][4][0] == "127.0.0.1"
    assert socket.gethostbyname("DESK-pc") == "192.168.1.20"
    # As the addresses for pairing a phone are found.
    assert socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)[0][4][0] == "192.168.1.20"
    assert resolver.asked == ["localhost", "DESK-pc", "Desk-PC"]
    for address in ("127.0.0.1", "::1", "fe80::1", "192.168.1.9", PUBLIC, "2001:4860:4860::8888"):
        assert socket.getaddrinfo(address, 443)[0][4][0] == address
    assert socket.getnameinfo((PUBLIC, 443), socket.NI_NUMERICHOST) == (PUBLIC, "443")
    assert len(resolver.asked) == 3
    # Finding out one's own full name asks for one's own address. It stays the short name instead.
    assert socket.getfqdn() == "Desk-PC" and len(resolver.asked) == 3


def test_an_allowed_public_host_is_looked_up_until_it_is_withdrawn(resolver: Resolver) -> None:
    resolver.answers = {"hf.example": "8.8.4.4", "cdn.hf.example": "8.8.4.4"}
    netguard.allow(["hf.example", ".hf.example"])
    for name in resolver.answers:
        assert socket.getaddrinfo(name, 443)[0][4][0] == "8.8.4.4"
    netguard._check(("8.8.4.4", 443))

    netguard.revoke(["hf.example", ".hf.example"])
    for name in resolver.answers:
        with pytest.raises(OutboundConnectionBlocked):
            socket.getaddrinfo(name, 443)
    with pytest.raises(OutboundConnectionBlocked):
        netguard._check(("8.8.4.4", 443))
    assert len(resolver.asked) == 2


HUB, HUB_ADDRESS, OTHER_ADDRESS = "hub.example", "192.0.0.9", "192.88.99.1"


async def _by_the_http_client(name: str) -> object:
    return await anyio.getaddrinfo(name, 443)


async def _by_asyncio(name: str) -> object:
    return await asyncio.get_running_loop().getaddrinfo(name.encode(), 443)


# The same question in every form in which a library asks it.
FORMS: dict[str, Callable[[str], object]] = {
    "text": lambda name: socket.getaddrinfo(name, 443),
    "bytes": lambda name: socket.getaddrinfo(name.encode(), 443),
    "bytes, other spelling": lambda name: socket.getaddrinfo(f"{name.upper()}.".encode(), 443),
    "asyncio": lambda name: asyncio.run(_by_asyncio(name)),
    "HTTP client": lambda name: asyncio.run(_by_the_http_client(name)),
}


def open_to(address: str) -> bool:
    try:
        netguard._check((address, 443))
    except OutboundConnectionBlocked:
        return False
    return True


@pytest.fixture
def hub_name(resolver: Resolver) -> Resolver:
    resolver.answers = {HUB: HUB_ADDRESS, f"{HUB.upper()}.": HUB_ADDRESS, "other.example": OTHER_ADDRESS}
    return resolver


@pytest.mark.parametrize("form", FORMS)
def test_an_allowed_host_opens_its_own_address_however_it_is_asked_for(hub_name: Resolver, form: str) -> None:
    netguard.allow([HUB])
    assert not open_to(HUB_ADDRESS)  # Nobody has looked it up yet.

    FORMS[form](HUB)
    assert len(hub_name.asked) == 1
    assert open_to(HUB_ADDRESS) and not open_to(OTHER_ADDRESS) and not open_to(PUBLIC)

    # The end of the permission counts at once, also for an address that was found before.
    netguard.revoke([HUB])
    assert not open_to(HUB_ADDRESS)
    with pytest.raises(OutboundConnectionBlocked):
        FORMS[form](HUB)
    assert len(hub_name.asked) == 1 and not open_to(HUB_ADDRESS)


@pytest.mark.parametrize("form", FORMS)
def test_without_a_permission_no_form_of_a_name_is_looked_up_or_opens_an_address(
    hub_name: Resolver, form: str
) -> None:
    netguard.allow(["other.example"])
    with pytest.raises(OutboundConnectionBlocked):
        FORMS[form](HUB)
    assert hub_name.asked == [] and not open_to(HUB_ADDRESS)

    # A name of a service at home may be looked up. What it leads to stays closed.
    netguard.allow_names([HUB])
    FORMS[form](HUB)
    assert len(hub_name.asked) == 1 and not open_to(HUB_ADDRESS)


def test_bytes_that_are_no_name_are_refused_below_an_allowed_ending(resolver: Resolver) -> None:
    netguard.allow([".hub.example"])
    for name in (b"\xff.hub.example", "hüb.hub.example".encode()):
        with pytest.raises(OutboundConnectionBlocked):
            socket.getaddrinfo(name, 443)
    assert resolver.asked == [] and netguard._allowed_ips == set()


@pytest.mark.parametrize("form", FORMS)
def test_two_permissions_for_a_host_end_with_the_last_one(hub_name: Resolver, form: str) -> None:
    hosts = PublicHosts()
    hosts.update("integrations", {HUB, "other.example"})
    hosts.update("calendars", {HUB})
    FORMS[form](HUB)
    socket.getaddrinfo("other.example", 443)
    assert open_to(HUB_ADDRESS) and open_to(OTHER_ADDRESS)

    # The first one goes, and with it only the host that nobody else needs.
    hosts.update("integrations", set())
    # The noted addresses of all are forgotten, so the one still allowed is looked up again.
    assert not open_to(OTHER_ADDRESS) and not open_to(HUB_ADDRESS)
    FORMS[form](HUB)
    assert open_to(HUB_ADDRESS)

    hosts.update("calendars", set())
    asked = len(hub_name.asked)
    with pytest.raises(OutboundConnectionBlocked):
        FORMS[form](HUB)
    assert not open_to(HUB_ADDRESS) and len(hub_name.asked) == asked


@pytest.mark.parametrize("entry", ["", ".", "*", "*.lan", ".lan", ".example"])
def test_no_entry_for_a_name_at_home_covers_more_than_that_name(resolver: Resolver, entry: str) -> None:
    netguard.allow_names([entry])
    for name in ("nas.lan", STRANGER, ".", "example"):
        if name == entry.strip("."):
            continue
        with pytest.raises(OutboundConnectionBlocked):
            socket.getaddrinfo(name, 443)
    assert resolver.asked == []


def test_a_name_at_home_opens_no_address(resolver: Resolver) -> None:
    resolver.answers = {"nas.lan": PUBLIC, "NAS.lan": PUBLIC}
    netguard.allow_names(["Nas.lan"])

    with pytest.raises(OutboundConnectionBlocked):
        socket.create_connection(("NAS.lan", 443), timeout=1)
    assert resolver.asked == ["NAS.lan"] and netguard._allowed_ips == set()
    # Also not by naming it where the system would look it up itself.
    with pytest.raises(OutboundConnectionBlocked):
        with_socket(lambda own: own.connect(("nas.lan", 443)))
    netguard.revoke_names(["nas.LAN"])
    with pytest.raises(OutboundConnectionBlocked):
        socket.getaddrinfo("nas.lan", 443)
    assert resolver.asked == ["NAS.lan"]


@pytest.mark.parametrize("ask", WHOSE)
@pytest.mark.parametrize("host", ["", b"", bytearray()])
def test_nobody_is_asked_whose_the_own_addresses_are(
    resolver: Resolver, ask: Callable[[Any], object], host: Any
) -> None:
    with pytest.raises(OutboundConnectionBlocked):
        ask(host)
    assert resolver.asked == []


@pytest.mark.parametrize("spelling", ["hub.lan.", "HUB.lan"])
def test_two_spellings_of_a_name_at_home_are_one_name(resolver: Resolver, spelling: str) -> None:
    """The name goes with the last entry that needs it, not with the first."""
    resolver.answers = {"hub.lan": "192.168.1.9"}
    names = HomeNames()
    names.update("integrations", {spelling})
    names.update("calendars", {"hub.lan"})
    names.update("integrations", set())
    assert socket.gethostbyname("hub.lan") == "192.168.1.9"
    names.update("calendars", set())
    with pytest.raises(OutboundConnectionBlocked):
        socket.gethostbyname("hub.lan")
    assert resolver.asked == ["hub.lan"]


def test_a_name_at_home_can_have_an_umlaut(resolver: Resolver) -> None:
    """HTTP libraries ask for it as the resolver knows it."""
    known = "xn--bcher-kva.lan"
    resolver.answers = {known: "192.168.1.9", "Bücher.lan": "192.168.1.9"}
    netguard.allow_names(["bücher.lan"])
    for name in resolver.answers:
        assert socket.gethostbyname(name) == "192.168.1.9"
    netguard.revoke_names(["BÜCHER.lan."])
    for name in (*resolver.answers, "telemetry\u3002example", "\u3002"):
        with pytest.raises(OutboundConnectionBlocked):
            socket.gethostbyname(name)
    assert resolver.asked == list(resolver.answers)


def test_a_single_look_up_allows_nobody_else(resolver: Resolver) -> None:
    resolver.answers = {"worker.lan": "192.168.1.9"}
    elsewhere: list[type[BaseException] | None] = []

    def other() -> None:
        try:
            socket.getaddrinfo("worker.lan", 80)
        except OSError as error:
            elsewhere.append(type(error))

    with netguard.looking_up("worker.lan"):
        thread = threading.Thread(target=other)
        thread.start()
        thread.join()
        assert socket.gethostbyname("worker.lan") == "192.168.1.9"
        with pytest.raises(OutboundConnectionBlocked):
            socket.gethostbyname(STRANGER)
    other()
    assert elsewhere == [OutboundConnectionBlocked] * 2 and resolver.asked == ["worker.lan"]


# What the owner entered ---------------------------------------------------------------------------


class Feed(BaseHTTPRequestHandler):
    """Answers like a model server, another instance and a calendar at once."""

    redirect = ""

    def do_GET(self) -> None:
        if self.redirect:
            self.send_response(307)
            self.send_header("Location", self.redirect)
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.do_GET()

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture
def port(resolver: Resolver) -> Iterator[int]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), type("Own", (Feed,), {}))
    resolver.asked.clear()  # The server of the standard library asks for the name of its own address.
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_port
    server.shutdown()
    server.server_close()
    thread.join(5)


async def _stream(url: str) -> None:
    async with home_client() as client:
        (await client.get(url)).raise_for_status()


def test_services_at_home_are_reached_by_the_name_the_owner_entered(resolver: Resolver, port: int) -> None:
    # The language model, a computer that thinks along, another instance: all go through local_http.
    resolver.answers = {"worker.lan": "127.0.0.1", "public.lan": PUBLIC}
    url = f"http://worker.lan:{port}"

    assert local_http.fetch(url, timeout=5, limit=100) == b"{}"
    assert http_transport(url, {}, "") == {}
    asyncio.run(_stream(url))
    assert resolver.asked == ["worker.lan"] * 3
    with pytest.raises(local_http.NotLocalError):
        local_http.fetch("http://public.lan/", timeout=5, limit=100)
    # Nothing of it stays open for others.
    with pytest.raises(OutboundConnectionBlocked):
        socket.getaddrinfo("worker.lan", port)
    assert len(resolver.asked) == 4 and netguard._home_names == set()


def test_a_calendar_at_home_is_looked_up_while_it_is_entered(
    resolver: Resolver, port: int, store: Store
) -> None:
    resolver.answers = {"radicale.lan": "127.0.0.1"}
    alex = store.add_person("Alex", "owner")
    book, sync = calendar_book(store), calendars.CalendarSync(store)
    url, host, external = calendars.check_address(f"http://radicale.lan:{port}/family.ics")
    source = book.add_source(alex.id, "Familie", url, host, external=external)

    asyncio.run(sync.sync(source.id))
    assert resolver.asked == ["radicale.lan"]

    assert book.delete_source(source.id)
    sync.refresh_guard()
    with pytest.raises(OutboundConnectionBlocked):
        socket.getaddrinfo("radicale.lan", port)
    assert resolver.asked == ["radicale.lan"]


def test_the_calendars_of_a_removed_person_are_not_looked_up_any_more(
    resolver: Resolver, port: int, store: Store
) -> None:
    resolver.answers = {"radicale.lan": "127.0.0.1", "calendar.example": PUBLIC}
    mia = store.add_person("Mia", "adult")
    with local_client(create_app(store=store)) as client:
        for address in (f"http://radicale.lan:{port}/mia.ics", "https://calendar.example/mia.ics"):
            url, host, external = calendars.check_address(address)
            source = calendar_book(store).add_source(mia.id, "Mia", url, host, external=external)
            calendar_book(store).allow_external(source.id, external)
        calendars.CalendarSync(store).refresh_guard()
        assert "radicale.lan" in netguard._home_names and "calendar.example" in netguard._allowed_hosts
        resolver.asked.clear()

        assert client.delete(f"/api/control/people/{mia.id}").status_code == 204

        for host in ("radicale.lan", "calendar.example"):
            with pytest.raises(OutboundConnectionBlocked):
                socket.getaddrinfo(host, 443)
        assert resolver.asked == []


def test_a_calendar_outside_is_not_looked_up_without_permission(resolver: Resolver, store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    book, sync = calendar_book(store), calendars.CalendarSync(store)
    url, host, external = calendars.check_address("https://calendar.example/family.ics")
    source = book.add_source(alex.id, "Familie", url, host, external=external)

    asyncio.run(sync.sync_all())
    with pytest.raises(OutboundConnectionBlocked):
        socket.getaddrinfo(host, 443)
    assert resolver.asked == []

    book.allow_external(source.id, True)
    asyncio.run(sync.sync_all())
    assert resolver.asked == [host]

    book.allow_external(source.id, False)
    asyncio.run(sync.sync_all())
    assert resolver.asked == [host] and netguard._allowed_hosts == set()


@pytest.fixture
def hub() -> Iterator[int]:
    server = MCPServer("Fake hub")

    @server.tool(name="Greeting", description="Says hello.")
    def greeting() -> str:
        return "Hallo"

    app = server.streamable_http_app(stateless_http=True, json_response=True, host="hub.lan")
    with mcp_url(app) as url:
        yield int(url.rsplit(":", 1)[1].partition("/")[0])


def test_an_integration_is_looked_up_from_its_entry_to_its_removal(
    resolver: Resolver, hub: int, store: Store
) -> None:
    resolver.answers = {"hub.lan": "127.0.0.1", "new.lan": "127.0.0.1"}
    tools = McpTools(store, ToolRegistry())

    def state() -> str:
        return asyncio.run(tools.refresh_server(server.id)).state

    server = store.add_mcp_server("Hub", f"http://hub.lan:{hub}/mcp", "")
    assert state() == "connected" and set(resolver.asked) == {"hub.lan"}

    change_entry(store, server.id, url=f"http://new.lan:{hub}/mcp")
    state()
    assert netguard._home_names == {"new.lan"} and set(resolver.asked) == {"hub.lan", "new.lan"}

    asked = len(resolver.asked)
    change_entry(store, server.id, enabled=False)
    assert state() == "disabled" and netguard._home_names == set()
    change_entry(store, server.id, enabled=True)
    state()
    assert netguard._home_names == {"new.lan"} and len(resolver.asked) > asked

    asked = len(resolver.asked)
    assert store.remove_mcp_server(server.id)
    tools.forget(server.id)
    for name in resolver.answers:
        with pytest.raises(OutboundConnectionBlocked):
            socket.getaddrinfo(name, hub)
    assert len(resolver.asked) == asked


@pytest.mark.parametrize("public", [False, True])
def test_without_a_token_http_at_home_still_works_and_with_one_nobody_is_asked(
    resolver: Resolver, hub: int, store: Store, public: bool
) -> None:
    resolver.answers = {"hub.lan": "127.0.0.1"}
    tools = McpTools(store, ToolRegistry())
    url = f"http://hub.lan:{hub}/mcp"
    server = store.add_mcp_server("Hub", url, "", allow_public=public)

    assert asyncio.run(tools.refresh_server(server.id)).state == "connected"
    assert set(resolver.asked) == {"hub.lan"} and netguard._home_names == {"hub.lan"}

    resolver.asked.clear()
    change_entry(store, server.id, token="synthetic-token")  # noqa: S106 (as an earlier version left it)
    assert asyncio.run(tools.refresh_server(server.id)).state == "error"
    assert resolver.asked == [] and netguard._home_names == set()


def test_a_session_that_is_open_ends_with_the_entry(resolver: Resolver, store: Store) -> None:
    """A connection made again after the removal gets no look-up any more."""
    resolver.answers = {"hub.lan": "192.168.1.9"}
    server = store.add_mcp_server("Hub", "http://hub.lan/mcp", "")
    seen: list[str] = []

    @asynccontextmanager
    async def session(entry: McpServer) -> AsyncIterator[Any]:
        store.remove_mcp_server(entry.id)
        tools.forget(entry.id)
        async with open_session(entry):
            seen.append("connected")
        yield None

    tools = McpTools(store, ToolRegistry(), session)
    assert asyncio.run(tools.refresh_server(server.id)).state == "error"
    assert seen == [] and resolver.asked == []


def test_a_redirect_of_an_integration_asks_for_no_other_name(
    resolver: Resolver, port: int, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Feed, "redirect", f"http://{STRANGER}/mcp")
    resolver.answers = {"hub.lan": "127.0.0.1", STRANGER: "127.0.0.1"}
    server = store.add_mcp_server("Hub", f"http://hub.lan:{port}/mcp", "")

    assert asyncio.run(McpTools(store, ToolRegistry()).refresh_server(server.id)).state == "error"
    assert set(resolver.asked) == {"hub.lan"}


def test_a_provider_is_looked_up_only_while_its_question_is_on_the_way(
    resolver: Resolver, store: Store
) -> None:
    resolver.answers = {"api.example": PUBLIC}
    with pytest.raises(OutboundConnectionBlocked):
        wire.public_addresses("api.example", 443)
    assert resolver.asked == []

    store.public_hosts.update("question", {"api.example"})
    assert [address[0] for _, address in wire.public_addresses("api.example", 443)] == [PUBLIC]
    store.public_hosts.update("question", set())
    with pytest.raises(OutboundConnectionBlocked):
        wire.public_addresses("api.example", 443)
    assert resolver.asked == ["api.example"]


def test_the_relay_is_looked_up_only_while_it_is_on(resolver: Resolver, store: Store) -> None:
    address = "wss://relay.example"
    link = RelayLink(store, delays=(0.01, 0.01))

    async def switched(on: bool) -> int:
        stored = RelayBook(store).setting()
        RelayBook(store).save(address, on, shown=stored.address if stored else "")
        await link.apply()
        await asyncio.sleep(0.3)
        return len(resolver.asked)

    async def run() -> None:
        await link.start()
        try:
            assert await switched(False) == 0
            assert await switched(True) > 0
            before = await switched(False)
            await asyncio.sleep(0.2)
            assert len(resolver.asked) == before
        finally:
            await link.stop()

    asyncio.run(run())
    assert set(resolver.asked) == {"relay.example"}


# Setup, doctor and downloads ----------------------------------------------------------------------


def test_setup_looks_up_the_home_assistant_it_was_given(resolver: Resolver) -> None:
    resolver.answers = {"ha.lan": "192.168.1.9", "ha.example": PUBLIC}
    home.check_local("http://ha.lan:8123/api/mcp/assist")
    with pytest.raises(home.SetupError, match="not on the home network"):
        home.check_local("http://ha.example:8123/api/mcp/assist")
    assert resolver.asked == ["ha.lan", "ha.example"]
    with pytest.raises(OutboundConnectionBlocked):
        socket.getaddrinfo("ha.lan", 8123)


def test_doctor_reaches_an_integration_by_its_name(resolver: Resolver, hub: int) -> None:
    resolver.answers = {"hub.lan": "127.0.0.1"}
    entry = McpServer(1, "Hub", f"http://hub.lan:{hub}/mcp", "", "household", True, False, 0.0)
    assert asyncio.run(doctor._server(entry)).status == "ok"
    assert set(resolver.asked) == {"hub.lan"} and netguard._home_names == set()


@pytest.mark.parametrize("public", [False, True])
def test_doctor_looks_nothing_up_for_an_entry_that_would_send_its_token_over_http(
    resolver: Resolver, hub: int, public: bool
) -> None:
    resolver.answers = {"hub.lan": "127.0.0.1"}
    entry = McpServer(
        1, "Hub", f"http://hub.lan:{hub}/mcp", "synthetic-token", "household", True, public, 0.0
    )
    item = asyncio.run(doctor._server(entry))
    assert item.status == "error" and "is blocked" in item.message and "Set up HTTPS" in item.fix
    assert resolver.asked == [] and netguard._home_names == set()


def test_a_download_follows_a_redirect_only_to_allowed_names(resolver: Resolver, tmp_path: Path) -> None:
    resolver.answers = {"github.com": "127.0.0.1"}
    netguard.allow(runtime.SPEAKER_MODEL_HOSTS)
    # Nothing listens there with a certificate, so the look-up is all that gets through.
    with pytest.raises(OSError):
        runtime.download("https://github.com:1/model.onnx", tmp_path / "model")
    assert resolver.asked == ["github.com"]
    with pytest.raises(ValueError, match="hosts named for it"):
        runtime.download(f"https://{STRANGER}/model.onnx", tmp_path / "model")
    with pytest.raises(OutboundConnectionBlocked):  # The guard underneath does not depend on that.
        runtime.download(f"https://{STRANGER}/model.onnx", tmp_path / "model", [STRANGER])
    assert resolver.asked == ["github.com"]
