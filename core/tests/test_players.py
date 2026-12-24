"""Which player a request to play something reaches, checked before anything is sent.

The home is a stand-in inside this process: a few made-up players and a made-up list. It opens no
connection and plays nothing, it only writes down what would have left the core.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.types import CallToolResult, TextContent
from test_approvals import set_role

from pebbo.approvals.policy import PLAYER_PROBLEMS
from pebbo.approvals.service import ASK_OWNER, REFUSED, UNKNOWN_DEVICE, ApprovalError, Approvals
from pebbo.store import McpServer, Person, Store
from pebbo.tools.mcp import McpTools, set_home
from pebbo.tools.registry import TOOL_CHANGED, ToolContext, ToolRegistry, ToolResult

PLAY, PAUSE, VOLUME = "HassMediaSearchAndPlay", "HassMediaPause", "HassSetVolume"
LIST = "synthetic-list-1"
SEVERAL, NONE_CHOSEN = PLAYER_PROBLEMS["several players"], PLAYER_PROBLEMS["no player chosen"]
UNAVAILABLE, UNREADABLE = PLAYER_PROBLEMS["unavailable player"], PLAYER_PROBLEMS["no player overview"]


def player(names: str, area: str, state: str = "idle", domain: str = "media_player") -> dict[str, str]:
    return {"names": names, "domain": domain, "state": state, "areas": area}


class Home:
    """The home's Home Assistant as a session inside this process."""

    def __init__(self, store: Store) -> None:
        self.devices = [
            player("Portable", "Kitchen", "unavailable"),
            player("Desk Speaker", "Desk"),
            player("Network Speaker", "Lounge", "playing"),
            player("Speaker A, Radio", "Studio"),
            player("Speaker B, Radio", "Library", "off"),
            player("Extra", "Studio"),
            player("Desk Lamp", "Desk", "on", "light"),
            # A group of players is a player of its own in Home Assistant.
            player("Whole Floor", ""),
        ]
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.readable = True
        # Each runs once, in this order, right before the devices are read.
        self.before_reads: list[Callable[[], object]] = []
        self.store = store
        self.registry = ToolRegistry()
        self.tools = McpTools(store, self.registry, self.session)
        self.approvals = self.registry.guard = Approvals(store, self.registry, self.tools)
        self.server = store.add_mcp_server("Home", "http://127.0.0.1:9/mcp", "stand-in-token")
        set_home(store, self.server, True)
        asyncio.run(self.tools.refresh_server(self.server.id))

    @asynccontextmanager
    async def session(self, _server: McpServer) -> AsyncIterator[Any]:
        yield self

    async def list_tools(self, cursor: str | None = None) -> Any:
        names = ("GetLiveContext", PLAY, PAUSE, VOLUME, "HassTurnOn")
        tools = [
            SimpleNamespace(name=n, description="Synthetic.", title=None, annotations=None, input_schema={})
            for n in names
        ]
        return SimpleNamespace(tools=tools, next_cursor=cursor)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        if name != "GetLiveContext":
            self.sent.append((name, arguments))
            return CallToolResult(content=[TextContent(type="text", text='{"response_type": "action_done"}')])
        if self.before_reads:
            self.before_reads.pop(0)()
        lines = ["Live Context:"]
        for device in self.devices:
            rows = [f"{key}: {value}" for key, value in device.items() if value]
            lines += [f"- {rows[0]}", *(f"  {row}" for row in rows[1:])]
        text = json.dumps({"success": True, "result": "\n".join(lines)})
        return CallToolResult(content=[TextContent(type="text", text=text)], is_error=not self.readable)

    def change(self, names: str, **changes: str) -> None:
        next(device for device in self.devices if device["names"] == names).update(changes)

    def ask(
        self,
        person: Person | None,
        intent: str = PLAY,
        *,
        allowed: Callable[[], bool] | None = None,
        **arguments: Any,
    ) -> ToolResult:
        if intent == PLAY:
            arguments["search_query"] = LIST
        context = ToolContext(self.store, person, allowed=allowed)
        return asyncio.run(self.registry.call(f"home_{intent}", arguments, context))


@pytest.fixture
def home() -> Home:
    return Home(Store(":memory:"))


@pytest.fixture
def owner(home: Home) -> Person:
    return home.store.add_person("Alex", "owner")


@pytest.fixture
def adult(home: Home, owner: Person) -> Person:
    return home.store.add_person("Robin", "adult")


@pytest.mark.parametrize(
    ("selection", "say"),
    [
        ({"name": "Portable"}, UNAVAILABLE),
        ({"name": "Radio"}, SEVERAL),
        ({}, NONE_CHOSEN),
        ({"area": "Studio"}, SEVERAL),
        ({"name": "Network Speaker", "area": "Kitchen"}, UNKNOWN_DEVICE),
        ({"name": "Radio", "area": "Library"}, ""),
        ({"area": "Desk"}, ""),
    ],
)
def test_only_one_available_player_gets_a_request(
    home: Home, adult: Person, selection: dict[str, Any], say: str
) -> None:
    result = home.ask(adult, **selection)
    if say:
        assert (result.say, result.outcome, home.sent) == (say, "refused", [])
    else:
        assert result.ok and home.sent == [(PLAY, {**selection, "search_query": LIST})]
    # Nobody is asked to approve something that could not be played anyway.
    assert home.approvals.visible(None) == []


@pytest.mark.parametrize(
    ("selection", "say"),
    [
        ({"name": "Cellar"}, UNKNOWN_DEVICE),
        ({"name": "Desk Lamp"}, UNKNOWN_DEVICE),
        ({"area": "Cellar"}, UNKNOWN_DEVICE),
        ({"name": " ", "area": ""}, NONE_CHOSEN),
        # Neither of these says which player is meant in a way the device list can confirm.
        ({"floor": "Ground"}, NONE_CHOSEN),
        ({"domain": "media_player"}, NONE_CHOSEN),
        ({"area": "Studio", "device_class": "speaker"}, SEVERAL),
        ({"name": ["Desk Speaker", "Extra"]}, UNKNOWN_DEVICE),
    ],
)
def test_what_does_not_name_one_player_is_not_sent(
    home: Home, adult: Person, selection: dict[str, Any], say: str
) -> None:
    home.change("Extra", device_class="speaker")
    assert (home.ask(adult, **selection).say, home.sent) == (say, [])


def test_the_only_player_of_a_home_is_no_default(home: Home, adult: Person) -> None:
    home.devices = [player("Desk Speaker", "Desk")]
    assert (home.ask(adult).say, home.sent) == (NONE_CHOSEN, [])


@pytest.mark.parametrize("state", ["unavailable", "Unavailable", "unknown", ""])
def test_a_player_whose_state_is_not_known_gets_nothing(home: Home, adult: Person, state: str) -> None:
    home.change("Desk Speaker", state=state)
    assert (home.ask(adult, name="Desk Speaker").say, home.sent) == (UNAVAILABLE, [])


def test_an_unavailable_player_does_not_settle_which_one_is_meant(home: Home, adult: Person) -> None:
    home.change("Extra", state="unavailable")
    assert (home.ask(adult, area="Studio").say, home.sent) == (SEVERAL, [])
    home.change("Speaker A, Radio", state="unavailable")
    assert (home.ask(adult, area="Studio").say, home.sent) == (UNAVAILABLE, [])


def test_a_group_chosen_by_name_gets_the_request(home: Home, adult: Person) -> None:
    assert home.ask(adult, name="whole floor").ok
    assert home.sent == [(PLAY, {"name": "whole floor", "search_query": LIST})]


@pytest.mark.parametrize(
    ("intent", "arguments"),
    [
        (PAUSE, {}),
        (PAUSE, {"area": "Studio"}),
        (VOLUME, {"name": "Radio", "volume_level": 20}),
        ("HassTurnOn", {"name": "Portable"}),
        ("HassTurnOn", {"name": "Desk Lamp"}),
    ],
)
def test_other_controls_reach_what_they_reached_before(
    home: Home, adult: Person, intent: str, arguments: dict[str, Any]
) -> None:
    assert home.ask(adult, intent, **arguments).ok and home.sent == [(intent, arguments)]


def test_an_earlier_reading_of_the_devices_decides_nothing(home: Home, adult: Person) -> None:
    source = "mcp:Home"
    assert asyncio.run(home.tools.overview(source))
    home.change("Desk Speaker", state="unavailable")
    home.change("Portable", state="idle")
    assert (home.ask(adult, name="Desk Speaker").say, home.sent) == (UNAVAILABLE, [])
    assert home.ask(adult, name="Portable").ok and len(home.sent) == 1


def nothing() -> None:
    """The first reading, for the approvals, still shows the devices as they were."""


@pytest.mark.parametrize(
    ("change", "say"),
    [
        (lambda home: home.change("Desk Speaker", state="unavailable"), UNAVAILABLE),
        (lambda home: home.devices.append(player("Desk Speaker", "Hall")), SEVERAL),
        (lambda home: home.devices.pop(1), PLAYER_PROBLEMS["unknown target"]),
        # The name now belongs to another player than the one that was judged.
        (lambda home: home.change("Desk Speaker", areas="Hall"), TOOL_CHANGED),
        (lambda home: setattr(home, "readable", False), UNREADABLE),
    ],
)
def test_the_player_is_looked_up_again_right_before_the_request(
    home: Home, adult: Person, change: Callable[[Home], object], say: str
) -> None:
    home.before_reads = [nothing, lambda: change(home)]
    assert (home.ask(adult, name="Desk Speaker").say, home.sent) == (say, [])
    assert home.before_reads == []


@pytest.mark.parametrize("revoked", ["role", "person", "phone", "rule", "home", "disabled", "removed"])
def test_a_permission_withdrawn_in_the_last_moment_stops_the_request(
    home: Home, owner: Person, adult: Person, revoked: str
) -> None:
    home.store.update_mcp_server(home.server.id, permission="owner")
    asyncio.run(home.tools.refresh_server(home.server.id))
    paired = [True]

    def revoke() -> None:
        if revoked == "role":
            set_role(home.store, owner, "adult")
        elif revoked == "person":
            home.store.remove_person(owner.id)
        elif revoked == "phone":
            paired.clear()
        elif revoked == "rule":
            home.approvals.book.set_rule("", "desk speaker", "refuse", "", "", "")
        elif revoked == "home":
            set_home(home.store, home.server, False)
        elif revoked == "disabled":
            home.store.update_mcp_server(home.server.id, enabled=False)
        else:
            home.store.remove_mcp_server(home.server.id)

    home.before_reads = [nothing, revoke]
    result = home.ask(owner, name="Desk Speaker", allowed=lambda: bool(paired))
    assert not result.ok and home.sent == [] and home.before_reads == []


@pytest.mark.parametrize(
    ("change", "status"),
    [
        (None, "done"),
        (lambda home: home.change("Desk Speaker", state="unavailable"), "failed"),
        (lambda home: home.approvals.book.set_rule("", "desk speaker", "refuse", "", "", ""), "failed"),
        (lambda home: set_home(home.store, home.server, False), "failed"),
    ],
)
def test_an_approved_request_is_checked_in_the_last_moment_too(
    home: Home, adult: Person, change: Callable[[Home], object] | None, status: str
) -> None:
    asyncio.run(home.approvals.set_rule("", "Desk Speaker", "owner"))
    waiting = home.ask(adult, name="Desk Speaker")
    assert (waiting.say, home.sent) == (ASK_OWNER, [])
    if change is not None:
        home.before_reads = [nothing, lambda: change(home)]
    number = waiting.data["approval_id"]
    decided = asyncio.run(home.approvals.decide(number, True, by=None, via="control centre"))
    assert decided.status == status and len(home.sent) == (1 if status == "done" else 0)


def test_an_approved_request_ends_with_the_person_who_asked(home: Home, adult: Person) -> None:
    asyncio.run(home.approvals.set_rule("", "Desk Speaker", "owner"))
    number = home.ask(adult, name="Desk Speaker").data["approval_id"]
    home.before_reads = [nothing, lambda: home.store.remove_person(adult.id)]
    with pytest.raises(ApprovalError):  # Their requests are removed with them.
        asyncio.run(home.approvals.decide(number, True, by=None, via="control centre"))
    assert home.sent == [] and home.before_reads == []


def test_without_a_readable_device_list_nothing_is_played_or_held(home: Home, adult: Person) -> None:
    home.readable = False
    assert (home.ask(adult, name="Desk Speaker").say, home.sent) == (UNREADABLE, [])
    assert home.approvals.visible(None) == []
    # Every other device action still waits for the owner then.
    assert home.ask(adult, PAUSE, name="Desk Speaker").say == ASK_OWNER


def test_a_refusing_rule_does_not_ask_which_player_is_meant(home: Home, adult: Person) -> None:
    asyncio.run(home.approvals.set_rule(f"home_{PLAY}", "", "refuse"))
    assert (home.ask(adult).say, home.sent) == (REFUSED, [])


def test_the_player_is_checked_where_the_request_is_sent(home: Home, adult: Person) -> None:
    home.registry.guard = None
    assert (home.ask(adult, area="Studio").say, home.sent) == (SEVERAL, [])
    assert home.ask(adult, area="Desk").ok and len(home.sent) == 1


def test_a_server_that_is_not_the_homes_still_waits_for_the_owner(home: Home, adult: Person) -> None:
    set_home(home.store, home.server, False)
    assert (home.ask(adult).say, home.sent) == (ASK_OWNER, [])


def test_guests_play_nothing_by_default(home: Home) -> None:
    assert (home.ask(None, name="Desk Speaker").outcome, home.sent) == ("denied", [])
