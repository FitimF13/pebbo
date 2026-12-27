"""What ends while Pebbo connects to an integration stops the call before it is sent.

A server on this computer stands in for Home Assistant. Something can happen there at three
moments: while the client connects, after that, when it only has to tell the server that it is
ready, and while the devices are read again before the call.
The tests change something in that moment and then look at what arrived at the server.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
import test_mcp
from clients import change_entry
from httpcore2._async.http11 import AsyncHTTP11Connection
from mcp_server import mcp_url
from number_reuse import give_numbers_again
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from test_approvals import give_phone, pairing_of, set_role
from test_mcp import fake_home_assistant

from pebbo.approvals.policy import PLAYER_PROBLEMS
from pebbo.approvals.service import APPROVAL_SECONDS, REFUSED, ApprovalError, Approvals
from pebbo.approvals.storage import Approval, Policy
from pebbo.routines.engine import Firing, RoutineEngine
from pebbo.routines.storage import Routine, routine_book
from pebbo.store import McpServer, Person, Store
from pebbo.tools.mcp import LIVE_SECONDS, McpTools, set_home
from pebbo.tools.registry import TOOL_CHANGED, ToolContext, ToolRegistry, ToolResult

TURN_ON = "home_assistant_HassTurnOn"
LAMP = {"name": "Stehlampe"}
PLAY = "home_assistant_HassMediaSearchAndPlay"
MUSIC = {"name": "Küche Lautsprecher", "search_query": "synthetic-list-1"}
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
        # Every message that arrives here, also one that is only sent on to another address.
        self.messages: list[str] = []
        # Every request of any kind.
        self.requests = 0
        # Send messages to ``location`` instead of answering them, all of them or only one kind.
        self.redirect = 0
        self.location = "/mcp/"
        self.redirected = ""
        # Let it happen only where a message is answered, not where it is sent on.
        self.where_answered = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.requests += scope["type"] == "http"
        if scope["type"] != "http" or scope["method"] != "POST":
            await self._app(scope, receive, send)
            return
        body, more = b"", True
        while more:
            part = await receive()
            if part["type"] == "http.disconnect":
                return  # The message never came to its end.
            body, more = body + part.get("body", b""), part.get("more_body", False)
        request = json.loads(body)
        method = request["method"]
        self.messages.append(request["params"]["name"] if method == "tools/call" else method)
        action = request["method"] == "tools/call" and request["params"]["name"] != "GetLiveContext"
        redirect = self.redirected in ("", request["method"]) or (self.redirected == "action" and action)
        away = self.redirect and scope["path"] == "/mcp" and redirect
        if not away and action:
            self.sent.append(request["params"]["name"])
        match = action if self.moment == "action" else request["method"] == self.moment
        here = match and not (away and self.where_answered)
        if here and self.happens is not None:
            happens, self.happens = self.happens, None
            happens()
        if away:
            headers = [(b"location", self.location.encode()), (b"content-length", b"0")]
            await send({"type": "http.response.start", "status": self.redirect, "headers": headers})
            await send({"type": "http.response.body", "body": b""})
            return
        scope = {**scope, "path": "/mcp", "raw_path": b"/mcp"}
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
    integrations: McpTools
    approvals: Approvals
    server: McpServer
    watched: Watched
    sara: Person
    jonas: Person
    phones: dict[str, int]
    # The time as the approvals see it.
    clock: list[float]

    def stored(self) -> McpServer:
        server = self.store.mcp_server(self.server.id)
        assert server is not None
        return server

    def rule(self, policy: Policy, tool: str = TURN_ON) -> None:
        asyncio.run(self.approvals.set_rule(tool, "", policy))

    def ask(self, tool: str = TURN_ON) -> ToolResult:
        """Jonas asks for the lamp, or for music, in the chat on their phone."""
        pairing = pairing_of(self.jonas)
        context = ToolContext(
            self.store,
            self.jonas,
            origin=f"phone:{self.phones['Jonas']}",
            pairing=pairing,
            allowed=lambda: self.store.phone_by_token_hash(pairing) is not None,
        )
        return asyncio.run(self.registry.call(tool, dict(LAMP if tool == TURN_ON else MUSIC), context))

    def held(self, tool: str = TURN_ON) -> int:
        """The same request, which waits for the owner."""
        self.rule("owner", tool)
        result = self.ask(tool)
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
    home, clock = fake_home_assistant(), [time.time()]

    @home.tool(name="HassMediaSearchAndPlay", description="Searches for media and plays it.")
    def play(name: str, search_query: str) -> str:
        return json.dumps({"response_type": "action_done"})

    watched = Watched(home.streamable_http_app(stateless_http=True, json_response=True))
    with mcp_url(watched) as url:
        registry = ToolRegistry()
        integrations = McpTools(store, registry)
        approvals = registry.guard = Approvals(store, registry, integrations, now=lambda: clock[0])
        server = store.add_mcp_server("Home Assistant", url, "")
        set_home(store, server, True)
        asyncio.run(integrations.refresh_server(server.id))
        # The devices are read here, so a call that needs no approval connects only once.
        assert asyncio.run(integrations.overview("mcp:Home Assistant"))
        sara, jonas = store.add_person("Sara", "owner"), store.add_person("Jonas", "adult")
        numbers = {person.name: give_phone(store, person) for person in (sara, jonas)}
        yield House(store, registry, integrations, approvals, server, watched, sara, jonas, numbers, clock)


def nothing(_house: House) -> None:
    pass


def store_a_token(house: House) -> None:
    change_entry(house.store, house.server.id, token="synthetic-new")  # noqa: S106


def lose_the_asking_phone(house: House) -> None:
    house.store.remove_phone(house.phones["Jonas"])
    give_numbers_again(house.store)
    # Another pairing does not make up for it, not even with the same number.
    assert give_phone(house.store, house.jonas, 2) == house.phones["Jonas"]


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


def forbid_music(house: House) -> None:
    house.approvals.book.set_rule(PLAY, "", "refuse", "", "", "")


def register_again(house: House) -> None:
    tool = house.registry.get(TURN_ON)
    assert tool is not None
    house.registry.register(replace(tool))


def switch_off(house: House) -> None:
    change_entry(house.store, house.server.id, enabled=False)


def let_the_time_run_out(house: House) -> None:
    house.clock[0] += APPROVAL_SECONDS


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
        (let_the_time_run_out, "expired"),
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
        give_numbers_again(house.store)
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
    house.while_it_runs(approval, "action", lose_the_asking_phone)

    after = house.approve(approval)

    assert house.watched.happens is None and house.watched.sent == ["HassTurnOn"]
    assert (after.status, house.log()[-1][0]) == ("done", "executed")


@MOMENTS
@pytest.mark.parametrize(
    ("change", "outcome"),
    [
        (nothing, "done"),
        (lose_the_asking_phone, "revoked"),
        (forbid, "refused"),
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
    assert (result.say == REFUSED) == (outcome == "refused")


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


def pause(house: House, routine: Routine) -> None:
    assert routine_book(house.store).set_status(routine, "paused")


def pause_and_approve_again(house: House, routine: Routine) -> None:
    """The routine is active and approved, but not the version that runs any more."""
    book = house.approvals.book
    steps = book.granted(routine.id, house.sara.id)
    pause(house, routine)
    paused = routine_book(house.store).routine(routine.id)
    assert steps and paused is not None
    active = book.approve_routine(paused, steps, house.sara.id, house.clock[0])
    assert active is not None and active.version != routine.version


def replace_the_approver(house: House, _routine: Routine) -> None:
    hand_on_ownership(house)


def forbid_the_step(house: House, _routine: Routine) -> None:
    forbid(house)


@MOMENTS
@pytest.mark.parametrize(
    ("change", "outcome"),
    [
        (None, "done"),
        (pause, "changed"),
        (pause_and_approve_again, "changed"),
        (replace_the_approver, "changed"),
        (forbid_the_step, "refused"),
    ],
)
def test_a_step_that_rests_on_a_routines_approval_ends_with_it(
    house: House, moment: str, change: Callable[[House, Routine], None] | None, outcome: str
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
    if change is not None:
        happens = change
        house.meanwhile(moment, lambda house: happens(house, routine))

    result = asyncio.run(house.registry.call(TURN_ON, dict(LAMP), context))

    assert house.watched.happens is None
    assert result.outcome == outcome
    assert house.watched.sent == ([] if change else ["HassTurnOn"])
    assert [event for event, _detail in house.log()].count("covered") == 1


@MOMENTS
@pytest.mark.parametrize("change", [None, pause, pause_and_approve_again])
def test_a_held_step_that_was_approved_is_only_sent_for_the_routine_as_it_ran(
    house: House, moment: str, change: Callable[[House, Routine], None] | None
) -> None:
    routine = approved_routine(house)
    # Not started by the clock, so its approval does not cover the step and it asks for its own.
    run = asyncio.run(RoutineEngine(house.store, house.registry).run(routine, Firing("test")))
    [waiting] = [found for found in house.approvals.visible(None) if found.status == "pending"]
    assert run is not None and run.actions[0]["outcome"] == "held"
    assert waiting.origin == f"routine:{routine.id}"
    house.while_it_runs(waiting.id, moment, lambda house: change(house, routine) if change else None)

    after = house.approve(waiting.id)

    assert house.watched.happens is None, "it happened while the approved call was connecting"
    assert house.watched.sent == ([] if change else ["HassTurnOn"])
    ended = ("invalid", "routine") if change else ("done", "done")
    assert (after.status, after.outcome) == ended
    assert house.log()[-1] == (ended if change else ("executed", "done"))


# Device actions use the inventory read in the same session -------------------------------


@pytest.mark.parametrize("stale", [False, True])
def test_one_inventory_at_most_for_a_lamp(house: House, stale: bool) -> None:
    if stale:
        house.integrations._live[house.server.id].fetched_at = -LIVE_SECONDS
    house.watched.messages.clear()
    assert house.ask().ok
    # The tools are listed before the action, never between it and its answer.
    expected = ["tools/list", *(["GetLiveContext"] if stale else []), "HassTurnOn"]
    assert house.watched.messages == ["initialize", "notifications/initialized", *expected]


def test_one_inventory_for_an_approved_lamp(house: House) -> None:
    number = house.held()
    house.watched.messages.clear()
    assert house.approve(number).status == "done"
    assert house.watched.messages == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "GetLiveContext",
        "HassTurnOn",
    ]
    assert house.watched.sent == ["HassTurnOn"]


def test_unreadable_inventory_does_not_mean_a_device_changed(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    number = house.held()
    monkeypatch.setattr(test_mcp, "LIVE", "unreadable")
    after = house.approve(number)
    assert (after.status, after.outcome) == ("invalid", "no overview")
    assert house.watched.sent == []


def test_a_step_a_routines_approval_covers_is_not_sent_without_a_readable_inventory(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The list read earlier is still current. It lets the step begin, but not leave.
    routine = approved_routine(house)
    house.watched.messages.clear()
    monkeypatch.setattr(test_mcp, "LIVE", "unreadable")

    run = asyncio.run(RoutineEngine(house.store, house.registry).run(routine, Firing("time", by_clock=True)))

    assert run is not None
    assert [(step["ok"], step["outcome"]) for step in run.actions] == [(False, "no overview")]
    assert house.watched.messages.count("GetLiveContext") == 1
    assert house.watched.sent == []


@pytest.mark.parametrize("became", ["the lock", "a lamp"])
def test_a_reviewed_step_is_judged_by_the_devices_read_in_the_sending_connection(
    house: House, monkeypatch: pytest.MonkeyPatch, became: str
) -> None:
    def door(domain: str) -> str:
        return f"{test_mcp.LIVE}- names: Haustür\n  domain: {domain}\n  state: locked\n  areas: Flur\n"

    as_lock, as_lamp = door("lock"), door("light")
    monkeypatch.setattr(test_mcp, "LIVE", as_lock)
    book, arguments = routine_book(house.store), {"name": "Haustür"}
    older = book.add(
        house.jonas.id,
        "Abends zu",
        "Schliess abends die Haustür ab",
        {"type": "time", "at": "18:00"},
        [],
        [{"type": "tool", "tool": TURN_ON, "arguments": arguments, "guarded": True, "reviewed_step": ""}],
        needs_owner=True,
        cooldown_minutes=1,
        daily_limit=5,
    )

    async def review() -> Routine | None:
        def owner() -> Person | None:
            return house.store.person(house.sara.id)

        shown = await house.approvals.preview_routine(older, owner, older.version)
        assert shown.preview
        return await house.approvals.approve_routine(
            older, owner, preview=shown.preview, version=older.version
        )

    routine = asyncio.run(review())
    assert routine is not None and routine.actions[0]["reviewed_step"]
    if became == "a lamp":
        house.meanwhile("initialize", lambda _house: monkeypatch.setattr(test_mcp, "LIVE", as_lamp))
    house.watched.messages.clear()

    run = asyncio.run(RoutineEngine(house.store, house.registry).run(routine, Firing("time", by_clock=True)))

    assert run is not None
    assert run.actions[0]["outcome"] == ("done" if became == "the lock" else "changed")
    assert house.watched.sent == (["HassTurnOn"] if became == "the lock" else [])
    assert house.watched.messages.count("GetLiveContext") == 1


def test_a_simple_call_uses_the_valid_inventory(house: House, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(test_mcp, "LIVE", "unreadable")
    assert house.ask().ok
    assert house.watched.sent == ["HassTurnOn"]


def lose_the_player(house: House) -> None:
    test_mcp.LIVE = test_mcp.LIVE.replace("state: playing", "state: unavailable")


# The first call of the session that sends the request is the one that reads the devices.
SESSION = pytest.mark.parametrize(
    "moment", ["initialize", "notifications/initialized", "tools/list", "tools/call"]
)


@pytest.mark.parametrize("approved", [True, False])
@pytest.mark.parametrize("moment", ["tools/list", "tools/call"])
def test_a_token_replaced_while_the_devices_are_read_sends_no_action(
    house: House, approved: bool, moment: str
) -> None:
    """Setup writes to the database while Pebbo runs. The session still has the old token."""
    if approved:
        number = house.held()
        house.while_it_runs(number, moment, store_a_token)
        after = house.approve(number)
        assert (after.status, after.outcome) == ("invalid", "changed")
    else:
        routine = approved_routine(house)
        house.meanwhile(moment, store_a_token)
        run = asyncio.run(
            RoutineEngine(house.store, house.registry).run(routine, Firing("18:00", by_clock=True))
        )
        assert run and (run.actions[0]["ok"], run.actions[0]["outcome"]) == (False, "changed")
    assert house.watched.happens is None and house.watched.sent == []


def test_a_token_replaced_during_the_action_is_not_sent_after_it(house: House) -> None:
    """The answer still counts. The client would list the tools once more to check it."""
    house.watched.messages.clear()
    house.meanwhile("action", store_a_token)
    assert house.ask().ok
    assert house.watched.happens is None and house.watched.messages[-1] == "HassTurnOn"


def test_no_devices_are_read_once_pebbo_stops(house: House) -> None:
    house.registry.stopping = True
    before = house.watched.requests
    assert asyncio.run(house.integrations.overview("mcp:Home Assistant", fresh=True)) is None
    assert house.watched.requests == before


@SESSION
@pytest.mark.parametrize("approved", [True, False])
def test_a_lamp_that_moved_while_connecting_never_gets_the_action(
    house: House, monkeypatch: pytest.MonkeyPatch, moment: str, approved: bool
) -> None:
    def move(_house: House) -> None:
        monkeypatch.setattr(test_mcp, "LIVE", test_mcp.LIVE.replace("Wohnzimmer", "Keller"))

    if approved:
        number = house.held()
        house.while_it_runs(number, moment, move)
        decision = house.approve(number)
        assert (decision.status, decision.outcome) == ("invalid", "changed")
    else:
        routine = approved_routine(house)
        house.meanwhile(moment, move)
        run = asyncio.run(
            RoutineEngine(house.store, house.registry).run(routine, Firing("18:00", by_clock=True))
        )
        assert run and run.actions[0]["outcome"] == "changed"
    assert house.watched.happens is None and house.watched.sent == []


@SESSION
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (nothing, ""),
        (lose_the_player, "changed"),
        (lose_the_asking_phone, "pairing"),
        (lose_the_approving_phone, "approver"),
        (forbid_music, "changed"),
        (let_the_time_run_out, "expired"),
    ],
)
def test_an_approved_request_to_play_is_judged_by_the_devices_read_last(
    house: House, monkeypatch: pytest.MonkeyPatch, moment: str, change: Callable[[House], None], reason: str
) -> None:
    monkeypatch.setattr(test_mcp, "LIVE", test_mcp.LIVE)  # Restored after the test.
    approval = house.held(PLAY)
    house.while_it_runs(approval, moment, change)

    after = house.approve(approval)

    assert house.watched.happens is None
    assert house.watched.sent == ([] if reason else ["HassMediaSearchAndPlay"])
    assert after.status == ("invalid" if reason else "done")
    if reason:
        assert after.outcome == reason and house.log()[-1] == ("invalid", reason)


@pytest.mark.parametrize(
    ("change", "say"),
    [
        (nothing, "Erledigt."),
        (lose_the_player, PLAYER_PROBLEMS["unavailable player"]),
        (forbid_music, REFUSED),
        (lose_the_asking_phone, ""),
    ],
)
def test_a_request_to_play_without_an_approval_is_judged_by_them_too(
    house: House, monkeypatch: pytest.MonkeyPatch, change: Callable[[House], None], say: str
) -> None:
    monkeypatch.setattr(test_mcp, "LIVE", test_mcp.LIVE)  # Restored after the test.
    house.meanwhile("tools/call", change)

    result = house.ask(PLAY)

    assert house.watched.happens is None and result.say == say
    assert house.watched.sent == (["HassMediaSearchAndPlay"] if change is nothing else [])
    refused = [event for event, _detail in house.log()].count("refused")
    assert refused == (1 if change in (lose_the_player, forbid_music) else 0)


# A server that sends the client on to another address ------------------------------------


@pytest.mark.parametrize("status", [307, 308])
@pytest.mark.parametrize("change", [lose_the_asking_phone, let_the_time_run_out, store_a_token])
def test_the_first_address_already_had_the_action(
    house: House, status: int, change: Callable[[House], None]
) -> None:
    number = house.held()
    house.watched.redirect, house.watched.redirected = status, "action"
    house.while_it_runs(number, "action", change)
    after = house.approve(number)
    assert house.watched.happens is None and not house.watched.sent
    assert (after.status, after.outcome) == ("failed", "unknown")
    assert house.log()[-1] == ("failed", "unknown")
    with pytest.raises(ApprovalError):
        house.approve(number)


def test_a_token_stored_after_the_action_left_does_not_call_it_unsent(house: House) -> None:
    house.watched.redirect, house.watched.redirected = 307, "action"
    house.meanwhile("action", store_a_token)
    assert house.ask().outcome == "effect unknown"
    assert house.watched.happens is None and not house.watched.sent


@pytest.mark.parametrize("status", [307, 308])
@pytest.mark.parametrize("moment", ["initialize", "notifications/initialized", "tools/call"])
@pytest.mark.parametrize("change", [nothing, lose_the_asking_phone])
def test_a_redirect_on_the_same_host_is_followed_and_checked(
    house: House, status: int, moment: str, change: Callable[[House], None]
) -> None:
    approval = house.held()
    house.watched.redirect = status
    house.while_it_runs(approval, moment, change)

    after = house.approve(approval)

    assert house.watched.happens is None
    if change is nothing:
        assert after.status == "done" and house.watched.sent == ["HassTurnOn"]
    else:
        assert (after.status, after.outcome) == ("invalid", "pairing") and house.watched.sent == []
        assert house.log()[-1] == ("invalid", "pairing")


@pytest.mark.parametrize("status", [307, 308])
@pytest.mark.parametrize("change", [nothing, lose_the_asking_phone])
def test_a_call_without_an_approval_follows_a_redirect_as_well(
    house: House, status: int, change: Callable[[House], None]
) -> None:
    house.watched.redirect = status
    house.meanwhile("tools/call", change)

    outcome = house.ask().outcome

    assert (outcome, house.watched.sent) == (
        ("done", ["HassTurnOn"]) if change is nothing else ("effect unknown", [])
    )


def carried_out(house: House, *, cached: bool = False) -> None:
    """The lamp's call arrived once and its answer was used, whatever ended while it ran."""
    assert house.watched.happens is None and house.watched.sent == ["HassTurnOn"]
    # No schema request between the inventory and action, even with redirects.
    messages = (
        ["tools/list"] * 2 + ["HassTurnOn"] * 2
        if cached
        else ["tools/list"] * 2 + ["GetLiveContext"] * 2 + ["HassTurnOn"] * 2
    )
    assert house.watched.messages[-len(messages) :] == messages
    assert house.integrations._live[house.server.id].fetched_at == -LIVE_SECONDS


@pytest.mark.parametrize("status", [307, 308])
@pytest.mark.parametrize("change", [nothing, lose_the_asking_phone, lose_the_approving_phone, forbid])
def test_an_approved_call_that_was_redirected_and_sent_ends_as_done(
    house: House, status: int, change: Callable[[House], None]
) -> None:
    approval = house.held()
    house.watched.redirect, house.watched.where_answered = status, True
    house.while_it_runs(approval, "action", change)

    after = house.approve(approval)

    carried_out(house)
    assert (after.status, house.log()[-1][0]) == ("done", "executed")


@pytest.mark.parametrize("status", [307, 308])
@pytest.mark.parametrize("change", [nothing, lose_the_asking_phone, forbid])
def test_a_redirected_call_without_an_approval_that_was_sent_ends_as_done(
    house: House, status: int, change: Callable[[House], None]
) -> None:
    house.watched.redirect, house.watched.where_answered = status, True
    house.meanwhile("action", change)

    result = house.ask()

    carried_out(house, cached=True)
    assert (result.ok, result.outcome) == (True, "done")


@pytest.mark.parametrize("status", [307, 308])
@pytest.mark.parametrize("sent", [False, True], ids=["between the addresses", "while it runs"])
def test_a_redirected_step_of_a_routine_ends_with_its_people_only_until_it_was_sent(
    house: House, status: int, sent: bool
) -> None:
    routine = approved_routine(house)
    house.watched.redirect, house.watched.where_answered = status, sent
    house.meanwhile("action", the_approving_owner_leaves)

    run = asyncio.run(RoutineEngine(house.store, house.registry).run(routine, Firing("18:00", by_clock=True)))

    assert run is not None
    if sent:
        carried_out(house)
        assert (run.result, run.actions[0]["outcome"]) == ("done", "done")
    else:
        assert house.watched.happens is None and house.watched.sent == []
        assert run.result == "failed" and run.actions[0]["ok"] is False
        assert run.actions[0]["outcome"] == "effect unknown"


@pytest.mark.parametrize("status", [307, 308])
@pytest.mark.parametrize(
    "redirected", ["", "tools/call", "action"], ids=["everything", "inventory", "action"]
)
def test_a_redirect_to_another_host_is_refused(house: House, status: int, redirected: str) -> None:
    other = Watched(fake_home_assistant().streamable_http_app(stateless_http=True, json_response=True))
    with mcp_url(other) as url:
        house.watched.redirect, house.watched.redirected = status, redirected
        house.watched.location = url.replace("127.0.0.1", "localhost")

        result = house.ask()

    assert (result.ok, result.outcome) == (False, "failed")
    assert other.messages == [] and house.watched.sent == []


# Between the head and the content of the request -------------------------------------------


def is_a_call(request: Any) -> bool:
    return getattr(request.extensions.get("trace"), "__name__", "") == "before_a_call"


def test_a_broken_connection_before_the_action_body_is_not_a_lost_reply(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    approval = house.held()
    send_head = AsyncHTTP11Connection._send_request_headers
    heads = 0

    async def break_after_head(connection: AsyncHTTP11Connection, request: Any) -> None:
        nonlocal heads
        await send_head(connection, request)
        found = house.approvals.book.approval(approval)
        if is_a_call(request) and found is not None and found.status == "executing":
            heads += 1
            if heads == 2:  # The inventory went through, only the action breaks off.
                raise ConnectionError("Connection closed before sending the body")

    monkeypatch.setattr(AsyncHTTP11Connection, "_send_request_headers", break_after_head)
    after = house.approve(approval)
    assert (after.status, after.outcome) == ("failed", "not_sent")
    assert house.log()[-1] == ("failed", "not_sent") and not house.watched.sent


@pytest.mark.parametrize("status", [0, 307, 308], ids=["direct", "307", "308"])
@pytest.mark.parametrize("change", [nothing, lose_the_asking_phone])
def test_an_approved_call_can_still_be_stopped_before_its_content_is_sent(
    house: House, monkeypatch: pytest.MonkeyPatch, status: int, change: Callable[[House], None]
) -> None:
    approval = house.held()
    house.watched.redirect = status
    last = b"/mcp/" if status else b"/mcp"
    send_head = AsyncHTTP11Connection._send_request_headers
    heads: list[bytes] = []

    async def then_change(connection: AsyncHTTP11Connection, request: Any) -> None:
        await send_head(connection, request)
        found = house.approvals.book.approval(approval)
        # Only the requests of a call are watched, at each address it is sent to.
        if is_a_call(request) and found is not None and found.status == "executing":
            heads.append(request.url.target)
            if request.url.target == last and heads.count(last) == 2:
                change(house)

    monkeypatch.setattr(AsyncHTTP11Connection, "_send_request_headers", then_change)
    after = house.approve(approval)

    # First the inventory, then the head of the action itself.
    assert heads == ([b"/mcp", b"/mcp/"] if status else [b"/mcp"]) * 2
    if change is nothing:
        assert after.status == "done" and house.watched.sent == ["HassTurnOn"]
    elif status:
        assert (after.status, after.outcome) == ("failed", "unknown") and house.watched.sent == []
        assert house.log()[-1] == ("failed", "unknown")
    else:
        assert (after.status, after.outcome) == ("invalid", "pairing") and house.watched.sent == []
        assert house.log()[-1] == ("invalid", "pairing")


@pytest.mark.parametrize("status", [307, 308])
def test_nothing_of_a_call_reaches_the_next_address_once_it_ended(
    house: House, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    approval = house.held()
    house.watched.redirect = status
    house.while_it_runs(approval, "tools/call", lose_the_asking_phone)
    send_head = AsyncHTTP11Connection._send_request_headers
    heads: list[bytes] = []

    async def note(connection: AsyncHTTP11Connection, request: Any) -> None:
        await send_head(connection, request)
        found = house.approvals.book.approval(approval)
        if is_a_call(request) and found is not None and found.status == "executing":
            heads.append(request.url.target)

    monkeypatch.setattr(AsyncHTTP11Connection, "_send_request_headers", note)
    after = house.approve(approval)

    assert heads == [b"/mcp"], "not even a head was sent on"
    assert (after.status, after.outcome) == ("invalid", "pairing") and house.watched.sent == []


# The people of a routine -------------------------------------------------------------------


def nobody_leaves(_house: House) -> None:
    pass


def the_teacher_leaves(house: House) -> None:
    house.store.remove_person(house.jonas.id)


def the_teacher_is_replaced(house: House) -> None:
    house.store.remove_person(house.jonas.id)
    give_numbers_again(house.store)
    assert house.store.add_person("Mia", "adult").id == house.jonas.id


def the_approving_owner_leaves(house: House) -> None:
    house.store.remove_person(house.sara.id)


@MOMENTS
@pytest.mark.parametrize("everyone", [False, True], ids=["household", "everyone"])
@pytest.mark.parametrize(
    ("change", "approved"),
    [
        (nobody_leaves, False),
        (nobody_leaves, True),
        (the_teacher_leaves, False),
        (the_teacher_is_replaced, False),
        (the_teacher_leaves, True),
        (the_approving_owner_leaves, True),
    ],
)
def test_a_step_that_needs_no_approval_ends_with_the_people_of_its_routine(
    house: House, moment: str, everyone: bool, change: Callable[[House], None], approved: bool
) -> None:
    if everyone:
        change_entry(house.store, house.server.id, permission="everyone")
        asyncio.run(house.integrations.refresh_server(house.server.id))
        assert asyncio.run(house.integrations.overview("mcp:Home Assistant"))
    book = routine_book(house.store)
    step = {
        "type": "tool",
        "tool": TURN_ON,
        "arguments": LAMP,
        "spoken": house.registry.preview(TURN_ON, LAMP).text,
    }
    draft = book.add(
        house.jonas.id,
        "Abendlicht",
        "Mach abends die Stehlampe an",
        {"type": "time", "at": "18:00"},
        [],
        [step],
        needs_owner=approved,
        cooldown_minutes=1,
        daily_limit=5,
    )
    routine: Routine | None = draft
    if approved:
        approving = house.approvals.approve_routine(draft, lambda: house.store.person(house.sara.id))
        routine = asyncio.run(approving)
    else:
        routine = book.activate(draft)
    assert routine is not None
    house.meanwhile(moment, change)

    run = asyncio.run(RoutineEngine(house.store, house.registry).run(routine, Firing("18:00", by_clock=True)))

    assert house.watched.happens is None
    if change is nobody_leaves:
        assert run is not None and run.result == "done" and house.watched.sent == ["HassTurnOn"]
    else:
        assert house.watched.sent == []
    if change is the_approving_owner_leaves:
        # The routine is still there, so its log says why nothing happened.
        assert run is not None and run.actions[0]["outcome"] == "no person"
