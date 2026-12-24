"""What ends while Pebbo connects to an integration stops the call before it is sent.

A server on this computer stands in for Home Assistant. Something can happen there at two moments:
while the client connects, and after that, when it only has to tell the server that it is ready.
The tests change something in that moment and then look at what arrived at the server.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from mcp_server import mcp_url
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from test_approvals import give_phone, pairing_of, set_role
from test_mcp import fake_home_assistant

from pebbo.approvals.service import ApprovalError, Approvals
from pebbo.approvals.storage import Approval, Policy
from pebbo.routines.storage import Routine, routine_book
from pebbo.store import McpServer, Person, Store
from pebbo.tools.mcp import McpTools, set_home
from pebbo.tools.registry import TOOL_CHANGED, ToolContext, ToolRegistry, ToolResult

TURN_ON = "home_assistant_HassTurnOn"
LAMP = {"name": "Stehlampe"}
# The messages of the protocol during which something happens.
MOMENTS = pytest.mark.parametrize(
    "moment", ["initialize", "notifications/initialized"], ids=["connecting", "connected"]
)


class Watched:
    """Notes the calls that arrive and lets something happen once, before one message is answered."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app
        self.sent: list[str] = []
        self.moment = ""
        self.happens: Callable[[], object] | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await self._app(scope, receive, send)
            return
        body, more = b"", True
        while more:
            part = await receive()
            body, more = body + part.get("body", b""), part.get("more_body", False)
        request = json.loads(body)
        if request["method"] == "tools/call" and request["params"]["name"] != "GetLiveContext":
            self.sent.append(request["params"]["name"])
        if request["method"] == self.moment and self.happens is not None:
            happens, self.happens = self.happens, None
            happens()
        read = False

        async def again() -> Message:
            nonlocal read
            if read:
                return await receive()
            read = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self._app(scope, again, send)


@dataclass
class House:
    store: Store
    registry: ToolRegistry
    approvals: Approvals
    server: McpServer
    watched: Watched
    sara: Person
    jonas: Person
    phones: dict[str, int]

    def rule(self, policy: Policy) -> None:
        asyncio.run(self.approvals.set_rule(TURN_ON, "", policy))

    def ask(self) -> ToolResult:
        """Jonas asks for the lamp in the chat on their phone."""
        pairing = pairing_of(self.jonas)
        context = ToolContext(
            self.store,
            self.jonas,
            origin=f"phone:{self.phones['Jonas']}",
            pairing=pairing,
            allowed=lambda: self.store.phone_by_token_hash(pairing) is not None,
        )
        return asyncio.run(self.registry.call(TURN_ON, dict(LAMP), context))

    def held(self) -> int:
        """The same request, which waits for the owner."""
        self.rule("owner")
        result = self.ask()
        assert result.outcome == "held", result
        return int(result.data["approval_id"])

    def approve(self, approval: int) -> Approval:
        """The owner says yes on their phone."""
        pairing = pairing_of(self.sara)
        return asyncio.run(self.approvals.decide(approval, True, by=self.sara, via="phone", pairing=pairing))

    def meanwhile(self, moment: str, happens: Callable[[House], object]) -> None:
        self.watched.moment, self.watched.happens = moment, lambda: happens(self)

    def while_it_runs(self, approval: int, moment: str, happens: Callable[[House], object]) -> None:
        """Like :meth:`meanwhile`, but not yet while the devices are read before the approval is used."""

        def when_used(house: House) -> None:
            found = house.approvals.book.approval(approval)
            if found is not None and found.status == "executing":
                happens(house)
            else:
                house.meanwhile(moment, when_used)

        self.meanwhile(moment, when_used)

    def log(self) -> list[tuple[str, str]]:
        return [(entry.event, entry.detail) for entry in reversed(self.approvals.audit())]


@pytest.fixture
def house(tmp_path: Path) -> Iterator[House]:
    store = Store(tmp_path / "pebbo.sqlite3")
    watched = Watched(fake_home_assistant().streamable_http_app(stateless_http=True, json_response=True))
    with mcp_url(watched) as url:
        registry = ToolRegistry()
        integrations = McpTools(store, registry)
        approvals = registry.guard = Approvals(store, registry, integrations)
        server = store.add_mcp_server("Home Assistant", url, "")
        set_home(store, server, True)
        asyncio.run(integrations.refresh_server(server.id))
        # The devices are read here, so a call that needs no approval connects only once.
        assert asyncio.run(integrations.overview("mcp:Home Assistant"))
        sara, jonas = store.add_person("Sara", "owner"), store.add_person("Jonas", "adult")
        numbers = {person.name: give_phone(store, person) for person in (sara, jonas)}
        yield House(store, registry, approvals, server, watched, sara, jonas, numbers)


def nothing(_house: House) -> None:
    pass


def lose_the_asking_phone(house: House) -> None:
    house.store.remove_phone(house.phones["Jonas"])
    give_phone(house.store, house.jonas, 2)  # Another pairing does not make up for it.


def lose_the_approving_phone(house: House) -> None:
    house.store.remove_phone(house.phones["Sara"])
    give_phone(house.store, house.sara, 2)


def demote_the_requester(house: House) -> None:
    set_role(house.store, house.jonas, "child")


def hand_on_ownership(house: House) -> None:
    set_role(house.store, house.sara, "adult")
    set_role(house.store, house.jonas, "owner")


def forbid(house: House) -> None:
    house.approvals.book.set_rule(TURN_ON, "", "refuse", "", "", "")


def register_again(house: House) -> None:
    tool = house.registry.get(TURN_ON)
    assert tool is not None
    house.registry.register(replace(tool))


def switch_off(house: House) -> None:
    house.store.update_mcp_server(house.server.id, enabled=False)


@MOMENTS
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lose_the_asking_phone, "pairing"),
        (lose_the_approving_phone, "approver"),
        (demote_the_requester, "changed"),
        (hand_on_ownership, "approver"),
        (forbid, "changed"),
        (register_again, "tool"),
        (switch_off, "changed"),
    ],
)
def test_an_approved_call_is_not_sent_once_something_it_rests_on_is_gone(
    house: House, moment: str, change: Callable[[House], None], reason: str
) -> None:
    approval = house.held()
    house.while_it_runs(approval, moment, change)

    after = house.approve(approval)

    assert house.watched.happens is None, "it happened while the approved call was connecting"
    assert house.watched.sent == []
    assert (after.status, after.outcome, after.arguments) == ("invalid", reason, {})
    assert house.log()[-2:] == [("approved", ""), ("invalid", reason)]
    # The approval is used up, so nothing makes up for the call later.
    with pytest.raises(ApprovalError):
        house.approve(approval)
    assert house.watched.sent == []


@MOMENTS
def test_an_approved_call_ends_with_its_person_even_if_someone_gets_their_number(
    house: House, moment: str
) -> None:
    def replace_the_requester(house: House) -> None:
        house.store.remove_person(house.jonas.id)
        assert house.store.add_person("Mia", "adult").id == house.jonas.id

    house.rule("owner")
    # Not asked for on a phone, so no pairing tells the two apart.
    context = ToolContext(house.store, house.jonas, origin="voice")
    approval = asyncio.run(house.registry.call(TURN_ON, dict(LAMP), context)).data["approval_id"]
    house.while_it_runs(approval, moment, replace_the_requester)

    with pytest.raises(ApprovalError, match="missing"):
        house.approve(approval)

    assert house.watched.happens is None and house.watched.sent == []
    assert house.log()[-1] == ("invalid", "person")


@MOMENTS
def test_an_approved_call_is_sent_once_while_everything_stands(house: House, moment: str) -> None:
    approval = house.held()
    house.while_it_runs(approval, moment, nothing)

    assert house.approve(approval).status == "done"
    assert house.watched.happens is None and house.watched.sent == ["HassTurnOn"]
    assert house.log()[-1][0] == "executed"


def test_what_ends_after_an_approved_call_was_sent_does_not_call_it_unsent(house: House) -> None:
    approval = house.held()
    # The server has the call, but has not answered it yet.
    house.while_it_runs(approval, "tools/call", lose_the_asking_phone)

    after = house.approve(approval)

    assert house.watched.happens is None and house.watched.sent == ["HassTurnOn"]
    assert (after.status, house.log()[-1][0]) == ("done", "executed")


@MOMENTS
@pytest.mark.parametrize(
    ("change", "outcome"),
    [
        (nothing, "done"),
        (lose_the_asking_phone, "revoked"),
        (forbid, "changed"),
        (register_again, "changed"),
        (switch_off, "changed"),
    ],
)
def test_a_call_from_a_phone_without_an_approval_is_checked_at_the_same_moments(
    house: House, moment: str, change: Callable[[House], None], outcome: str
) -> None:
    house.meanwhile(moment, change)

    result = house.ask()

    assert house.watched.happens is None
    assert house.watched.sent == (["HassTurnOn"] if outcome == "done" else [])
    assert result.outcome == outcome
    assert (result.say == TOOL_CHANGED) == (outcome == "changed")


def approved_routine(house: House) -> Routine:
    """A routine the clock starts whose only step needs the owner, approved by them."""
    house.rule("owner")
    step = {
        "type": "tool",
        "tool": TURN_ON,
        "arguments": LAMP,
        "guarded": True,
        "spoken": house.registry.preview(TURN_ON, LAMP).text,
    }
    draft = routine_book(house.store).add(
        house.jonas.id,
        "Abendlicht",
        "Mach abends die Stehlampe an",
        {"type": "time", "at": "18:00"},
        [],
        [step],
        needs_owner=True,
        cooldown_minutes=1,
        daily_limit=5,
    )
    approving = house.approvals.approve_routine(draft, lambda: house.store.person(house.sara.id))
    active = asyncio.run(approving)
    assert active is not None
    return active


@MOMENTS
@pytest.mark.parametrize("paused", [False, True], ids=["active", "paused"])
def test_a_step_that_rests_on_a_routines_approval_ends_with_it(
    house: House, moment: str, paused: bool
) -> None:
    routine = approved_routine(house)
    context = ToolContext(
        house.store,
        house.sara,
        origin=f"routine:{routine.id}",
        requester=house.jonas,
        by_clock=True,
        routine_version=routine.version,
    )
    if paused:
        house.meanwhile(moment, lambda house: routine_book(house.store).set_status(routine, "paused"))

    result = asyncio.run(house.registry.call(TURN_ON, dict(LAMP), context))

    assert house.watched.happens is None
    assert result.outcome == ("changed" if paused else "done")
    assert house.watched.sent == ([] if paused else ["HassTurnOn"])
    assert [event for event, _detail in house.log()].count("covered") == 1
