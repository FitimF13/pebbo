"""What ends for one public integration ends for that one only.

The owner allowed two integrations on their own, each with its own token, at one address or at two.
The stand-ins run on this computer. Their names lead to public addresses that no server has, and
only below the network guard do these addresses become this computer. So the guard decides as it
does for a real server, and nothing can leave.
"""

from __future__ import annotations

import asyncio
import socket
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import pytest
from clients import change_entry
from counting_resolver import Resolver
from mcp.server import MCPServer
from mcp_server import authority, mcp_url, trusted
from starlette.types import ASGIApp, Receive, Scope, Send
from test_approvals import give_phone, pairing_of
from test_last_check import Watched

from pebbo import netguard
from pebbo.approvals.service import APPROVAL_SECONDS, ApprovalError, Approvals
from pebbo.approvals.storage import Approval
from pebbo.store import McpServer, Person, Store
from pebbo.tools.mcp import McpTools
from pebbo.tools.registry import ToolContext, ToolRegistry

NAMES = ("Eins", "Zwei")
TOKENS = {"Eins": "synthetic-token-one", "Zwei": "synthetic-token-two"}
# Public addresses that no server has, see ``test_address_consent``.
HOSTS = {"one.example": "192.0.0.9", "two.example": "192.88.99.1"}
Target = Literal["same", "separate"]


def tool_of(name: str) -> str:
    return f"{name.lower()}_Ring"


def bell() -> ASGIApp:
    server = MCPServer("Synthetic bell")

    @server.tool(name="Ring", description="Rings a synthetic bell.")
    def ring() -> str:
        return "Es hat geklingelt."

    # The stand-in is asked under a public name.
    return server.streamable_http_app(stateless_http=True, json_response=True, host="one.example")


class Doors(Watched):
    """Also notes which token came with every message, and under which name."""

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)
        self.carried: list[tuple[str, str]] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            host = headers.get(b"host", b"").decode().partition(":")[0]
            self.carried.append((host, headers.get(b"authorization", b"").decode()))
        await super().__call__(scope, receive, send)


@dataclass
class Pebbo:
    store: Store
    integrations: McpTools
    registry: ToolRegistry
    approvals: Approvals
    resolver: Resolver
    clock: list[float]
    sara: Person
    entries: dict[str, McpServer] = field(default_factory=dict)
    doors: dict[str, Doors] = field(default_factory=dict)

    def held(self, name: str) -> int:
        context = ToolContext(self.store, self.sara, origin="voice")
        result = asyncio.run(self.registry.call(tool_of(name), {}, context))
        assert result.outcome == "held", result
        return int(result.data["approval_id"])

    async def decide(self, approval: int) -> Approval | None:
        """The owner says yes on their phone. Nothing comes back if the request is over by then."""
        pairing = pairing_of(self.sara)
        try:
            return await self.approvals.decide(approval, True, by=self.sara, via="phone", pairing=pairing)
        except ApprovalError:
            return None

    def approve(self, approval: int) -> str:
        after = asyncio.run(self.decide(approval))
        return "closed" if after is None else after.status

    def withdraw(self, name: str) -> None:
        """The owner takes back that this integration may be on the internet."""
        change_entry(self.store, self.entries[name].id, allow_public=False)
        self.integrations.refresh_guard()

    def quiet(self) -> None:
        for door in self.doors.values():
            door.carried.clear()
            door.sent.clear()

    def reached(self) -> list[tuple[str, str]]:
        """The tokens that arrived since, each with the name it was sent to."""
        return sorted({carried for door in self.doors.values() for carried in door.carried})

    def rang(self) -> int:
        return sum(len(door.sent) for door in {id(door): door for door in self.doors.values()}.values())

    def host(self, name: str) -> str:
        return "one.example" if self.entries[name].url == self.entries["Eins"].url else "two.example"

    def own(self, name: str) -> list[tuple[str, str]]:
        return [(self.host(name), f"Bearer {TOKENS[name]}")]


def lead_home(patch: pytest.MonkeyPatch) -> None:
    """Below the guard, the public addresses of the stand-ins are this computer."""

    def here(address: Any) -> Any:
        return ("127.0.0.1", address[1]) if address[0] in HOSTS.values() else address

    def leading(connect: Callable[..., Any], place: int) -> Callable[..., Any]:
        def lead(*arguments: Any) -> Any:
            changed = list(arguments)
            changed[place] = here(changed[place])
            return connect(*changed)

        return lead

    for name in ("connect", "connect_ex"):
        patch.setattr(socket.socket, name, leading(getattr(socket.socket, name), 1))
    if sys.platform == "win32":
        from asyncio.windows_events import IocpProactor

        patch.setattr(IocpProactor, "connect", leading(IocpProactor.connect, 2))


@pytest.fixture
def resolver() -> Iterator[Resolver]:
    netguard.uninstall()
    with pytest.MonkeyPatch.context() as patch:
        found = Resolver(HOSTS)
        found.install(patch)
        lead_home(patch)
        netguard.install()
        yield found
        netguard.uninstall()


@pytest.fixture(params=["same", "separate"])
def pebbo(request: pytest.FixtureRequest, tmp_path: Path, resolver: Resolver) -> Iterator[Pebbo]:
    target: Target = request.param
    clock = [time.time()]
    store, registry = Store(tmp_path / "pebbo.sqlite3"), ToolRegistry()
    integrations = McpTools(store, registry)
    approvals = registry.guard = Approvals(store, registry, integrations, now=lambda: clock[0])
    sara = store.add_person("Sara", "owner")
    give_phone(store, sara)
    made = Pebbo(store, integrations, registry, approvals, resolver, clock, sara)
    with ExitStack() as opened:
        opened.callback(store.close)
        opened.enter_context(trusted())
        hosts = ["one.example"] if target == "same" else list(HOSTS)
        served = []
        for host in hosts:
            door = Doors(bell())
            url = opened.enter_context(mcp_url(door, authority().server(host)))
            served.append((door, url.replace("127.0.0.1", host)))
        for number, name in enumerate(NAMES):
            door, url = served[number % len(served)]
            made.doors[name] = door
            made.entries[name] = store.add_mcp_server(name, url, TOKENS[name], allow_public=True)
            status = asyncio.run(integrations.refresh_server(made.entries[name].id))
            assert status.tools == [tool_of(name)], status
            asyncio.run(approvals.set_rule(tool_of(name), "", "owner"))
        assert made.reached() == sorted(made.own("Eins") + made.own("Zwei"))
        made.quiet()
        yield made


@pytest.mark.parametrize("ended, other", [NAMES, NAMES[::-1]], ids=["first", "second"])
@pytest.mark.parametrize("moment", ["before", "initialize", "notifications/initialized"])
@pytest.mark.parametrize("how", ["withdrawn", "expired"])
def test_what_ends_for_one_integration_leaves_the_other_usable(
    pebbo: Pebbo, how: str, moment: str, ended: str, other: str
) -> None:
    first = pebbo.held(ended)
    pebbo.clock[0] += 60.0
    second = pebbo.held(other)
    pebbo.quiet()

    def end() -> None:
        if how == "withdrawn":
            pebbo.withdraw(ended)
        else:  # Only the older of the two requests has run out by then.
            pebbo.clock[0] += APPROVAL_SECONDS - 60.0

    if moment == "before":
        end()
    else:
        pebbo.doors[ended].moment, pebbo.doors[ended].happens = moment, end

    # Failed: the way was closed before the call, so there was nothing left to check.
    assert pebbo.approve(first) in ("closed", "invalid", "failed")
    # It happened, no command arrived, and its token went to its own address at the most.
    assert pebbo.doors[ended].happens is None and pebbo.rang() == 0
    assert pebbo.reached() == ([] if moment == "before" else pebbo.own(ended))
    assert pebbo.approve(first) == "closed" and pebbo.rang() == 0

    pebbo.quiet()
    assert pebbo.approve(second) == "done"
    assert pebbo.rang() == 1 and pebbo.reached() == pebbo.own(other)
    # What was allowed for the other one is still allowed, and for nobody else.
    kept = {pebbo.host(name) for name in NAMES if how == "expired" or name == other}
    assert pebbo.integrations.public_hosts() == kept


@pytest.mark.parametrize("moment", ["initialize", "notifications/initialized", "action"])
def test_a_withdrawal_during_the_other_ones_call_does_not_disturb_it(pebbo: Pebbo, moment: str) -> None:
    waiting, running = pebbo.held("Eins"), pebbo.held("Zwei")
    pebbo.quiet()
    pebbo.doors["Zwei"].moment = moment
    pebbo.doors["Zwei"].happens = lambda: pebbo.withdraw("Eins")

    assert pebbo.approve(running) == "done"

    assert pebbo.doors["Zwei"].happens is None
    assert pebbo.rang() == 1 and pebbo.reached() == pebbo.own("Zwei")
    pebbo.quiet()
    assert pebbo.approve(waiting) == "invalid"
    assert pebbo.rang() == 0 and pebbo.reached() == []


def test_two_approved_calls_at_the_same_time_each_go_out_once_with_their_own_token(pebbo: Pebbo) -> None:
    waiting = [pebbo.held(name) for name in NAMES]
    pebbo.quiet()

    async def both() -> list[Approval | None]:
        return list(await asyncio.gather(*(pebbo.decide(approval) for approval in waiting)))

    assert [after.status if after else "closed" for after in asyncio.run(both())] == ["done", "done"]
    assert pebbo.rang() == 2 and pebbo.reached() == sorted(pebbo.own("Eins") + pebbo.own("Zwei"))


def test_the_last_withdrawal_closes_an_address_and_a_new_consent_opens_only_its_own(pebbo: Pebbo) -> None:
    for name in NAMES:
        pebbo.withdraw(name)
    assert pebbo.integrations.public_hosts() == set()
    pebbo.quiet()

    for name in NAMES:
        # The entry is one for a service at home now. Such a name can be looked up and opens nothing.
        host = pebbo.host(name)
        assert socket.getaddrinfo(host, 443)[0][4][0] == HOSTS[host]
        for target in (host, HOSTS[host]):
            with pytest.raises(netguard.OutboundConnectionBlocked):
                socket.create_connection((target, 443), timeout=1)
    for name in NAMES:
        # Nothing the entry still holds leads there: not its address and not its token.
        asyncio.run(pebbo.integrations.refresh_server(pebbo.entries[name].id))
        assert pebbo.registry.get(tool_of(name)) is None
    assert pebbo.reached() == []

    change_entry(pebbo.store, pebbo.entries["Zwei"].id, allow_public=True)
    status = asyncio.run(pebbo.integrations.refresh_server(pebbo.entries["Zwei"].id))
    assert status.state == "connected" and pebbo.reached() == pebbo.own("Zwei")
    assert pebbo.integrations.public_hosts() == {pebbo.host("Zwei")}
