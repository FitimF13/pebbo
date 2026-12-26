"""Which player a request to play something reaches, checked before anything is sent.

The home is a stand-in inside this process: a few made-up players and a made-up list. It opens no
connection and plays nothing, it only writes down what would have left the core.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from clients import change_entry
from mcp.types import CallToolResult, TextContent
from number_reuse import give_numbers_again
from test_approvals import give_phone, pairing_of, set_role

from pebbo.approvals.policy import PLAYER_PROBLEMS, away
from pebbo.approvals.service import (
    APPROVAL_SECONDS,
    ASK_OWNER,
    ASK_YOURSELF,
    REFUSED,
    ApprovalError,
    Approvals,
)
from pebbo.store import McpServer, Person, Store
from pebbo.tools import mcp
from pebbo.tools.mcp import McpTools, set_home
from pebbo.tools.registry import (
    GUEST_UNKNOWN,
    OWNER_ONLY,
    TOOL_CHANGED,
    ToolContext,
    ToolRegistry,
    ToolResult,
)

PLAY, PAUSE, VOLUME = "HassMediaSearchAndPlay", "HassMediaPause", "HassSetVolume"
# An action of Home Assistant that Pebbo has no name for.
UNKNOWN_ACTION = "HassSyntheticAction"
LIST = "synthetic-list-1"
SEVERAL, NONE_CHOSEN = PLAYER_PROBLEMS["several players"], PLAYER_PROBLEMS["no player chosen"]
UNAVAILABLE, UNREADABLE = PLAYER_PROBLEMS["unavailable player"], PLAYER_PROBLEMS["no player overview"]
UNKNOWN_DEVICE = PLAYER_PROBLEMS["unknown target"]


def player(names: str, area: str, state: str = "idle", domain: str = "media_player") -> dict[str, str]:
    return {"names": names, "domain": domain, "state": state, "areas": area}


class Home:
    """The home's Home Assistant as a session inside this process."""

    def __init__(self, store: Store, *, lists_devices: bool = True, named: bool = True) -> None:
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
        # Whether it answers with an error in ordinary text, which the protocol does not mark as one.
        self.refuses = False
        # Whether it offers the tool that lists its devices.
        self.lists_devices = lists_devices
        # Each runs once, in this order, right before the devices are read. One may also be waited for.
        self.before_reads: list[Callable[[], object]] = []
        # Each runs once, in this order, while a session is being opened. One may also be waited for.
        self.before_connects: list[Callable[[], object]] = []
        self.store = store
        self.registry = ToolRegistry()
        self.tools = McpTools(store, self.registry, self.session)
        # The time as the approvals see it. A test moves it, nothing waits for it.
        self.clock = [1_000_000.0]
        self.approvals = self.registry.guard = Approvals(
            store, self.registry, self.tools, now=lambda: self.clock[0]
        )
        self.server = store.add_mcp_server("Home", "https://127.0.0.1:9/mcp", "stand-in-token")
        set_home(store, self.server, named)
        asyncio.run(self.tools.refresh_server(self.server.id))

    @asynccontextmanager
    async def session(self, _server: McpServer) -> AsyncIterator[Any]:
        if self.before_connects:
            happens = self.before_connects.pop(0)()
            if isinstance(happens, Awaitable):
                await happens
        yield self

    async def list_tools(self, cursor: str | None = None) -> Any:
        names = ("GetLiveContext", PLAY, PAUSE, VOLUME, "HassTurnOn", UNKNOWN_ACTION)[
            not self.lists_devices :
        ]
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
            happens = self.before_reads.pop(0)()
            if isinstance(happens, Awaitable):
                await happens
        lines = ["Live Context:"]
        for device in self.devices:
            rows = [f"{key}: {value}" for key, value in device.items() if value]
            lines += [f"- {rows[0]}", *(f"  {row}" for row in rows[1:])]
        text = json.dumps({"success": True, "result": "\n".join(lines)})
        if self.refuses:
            text = json.dumps({"success": False, "error": "Synthetic error"})
        return CallToolResult(content=[TextContent(type="text", text=text)], is_error=not self.readable)

    def decide(self, waiting: ToolResult, by: Person | None = None, phone: int = 0) -> str:
        """A yes in the control centre, or on the phone of ``by``. Returns how the request ended."""
        via, pairing = (f"phone:{phone}", pairing_of(by)) if by is not None else ("control centre", "")
        number = waiting.data["approval_id"]
        try:
            return asyncio.run(self.approvals.decide(number, True, by=by, via=via, pairing=pairing)).status
        except ApprovalError as error:
            return error.code

    def change(self, names: str, **changes: str) -> None:
        next(device for device in self.devices if device["names"] == names).update(changes)

    def ask(
        self,
        person: Person | None,
        intent: str = PLAY,
        *,
        allowed: Callable[[], bool] | None = None,
        phone: int = 0,
        **arguments: Any,
    ) -> ToolResult:
        """Ask by voice, or through the person's paired phone with this number."""
        if intent == PLAY:
            arguments["search_query"] = LIST
        context = ToolContext(self.store, person, allowed=allowed)
        if phone and person is not None:
            context.origin, context.pairing = f"phone:{phone}", pairing_of(person)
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


def test_the_action_gets_its_own_timeout_after_reading_devices(
    home: Home, adult: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp, "CALL_TIMEOUT", 6.0)
    call = home.call_tool
    ticks = [0.0]

    async def slow(name: str, arguments: dict[str, Any]) -> CallToolResult:
        result = await call(name, arguments)
        ticks[0] += 3.5
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return result

    async def run() -> ToolResult:
        monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: ticks[0])
        monkeypatch.setattr(home, "call_tool", slow)
        arguments = {"name": "Desk Speaker", "search_query": LIST}
        return await home.registry.call(f"home_{PLAY}", arguments, ToolContext(home.store, adult))

    result = asyncio.run(run())
    assert ticks[0] == 7 and len(home.sent) == 1
    assert result.ok and result.say == "Erledigt."


def test_an_earlier_reading_of_the_devices_decides_nothing(home: Home, adult: Person) -> None:
    source = "mcp:Home"
    assert asyncio.run(home.tools.overview(source))
    home.change("Desk Speaker", state="unavailable")
    home.change("Portable", state="idle")
    assert (home.ask(adult, name="Desk Speaker").say, home.sent) == (UNAVAILABLE, [])
    assert home.ask(adult, name="Portable").ok and len(home.sent) == 1


@pytest.mark.parametrize(
    ("change", "say"),
    [
        (lambda home: home.change("Desk Speaker", state="unavailable"), UNAVAILABLE),
        (lambda home: home.devices.append(player("Desk Speaker", "Hall")), SEVERAL),
        (lambda home: home.devices.pop(1), UNKNOWN_DEVICE),
        # The name now belongs to another player than the one that was judged.
        (lambda home: home.change("Desk Speaker", areas="Hall"), TOOL_CHANGED),
        (lambda home: setattr(home, "readable", False), UNREADABLE),
    ],
)
def test_the_player_is_looked_up_again_right_before_the_request(
    home: Home, adult: Person, change: Callable[[Home], object], say: str
) -> None:
    assert asyncio.run(home.tools.overview("mcp:Home"))
    home.before_reads = [lambda: change(home)]
    assert (home.ask(adult, name="Desk Speaker").say, home.sent) == (say, [])
    assert home.before_reads == []


@pytest.mark.parametrize(
    ("revoked", "say"),
    [
        ("role", OWNER_ONLY),
        ("person", GUEST_UNKNOWN),
        ("phone", ""),
        ("rule", REFUSED),
        ("home", TOOL_CHANGED),
        ("disabled", TOOL_CHANGED),
        ("removed", TOOL_CHANGED),
    ],
)
def test_a_permission_withdrawn_in_the_last_moment_is_not_answered_with_the_state_of_a_player(
    home: Home, owner: Person, revoked: str, say: str
) -> None:
    change_entry(home.store, home.server.id, permission="owner")
    asyncio.run(home.tools.refresh_server(home.server.id))
    paired = [True]

    def revoke() -> None:
        home.change("Desk Speaker", state="unavailable")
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
            change_entry(home.store, home.server.id, enabled=False)
        else:
            home.store.remove_mcp_server(home.server.id)

    home.before_reads = [revoke]
    result = home.ask(owner, name="Desk Speaker", allowed=lambda: bool(paired))
    assert (result.say, result.ok, home.sent, home.before_reads) == (say, False, [], [])


@pytest.mark.parametrize(
    ("change", "status"),
    [
        (None, "done"),
        (lambda home: home.change("Desk Speaker", state="unavailable"), "invalid"),
        (lambda home: home.approvals.book.set_rule("", "desk speaker", "refuse", "", "", ""), "invalid"),
        (lambda home: set_home(home.store, home.server, False), "invalid"),
    ],
)
def test_an_approved_request_is_checked_in_the_last_moment_too(
    home: Home, adult: Person, change: Callable[[Home], object] | None, status: str
) -> None:
    asyncio.run(home.approvals.set_rule("", "Desk Speaker", "owner"))
    waiting = home.ask(adult, name="Desk Speaker")
    assert (waiting.say, home.sent) == (ASK_OWNER, [])
    if change is not None:
        home.before_reads = [lambda: change(home)]
    number = waiting.data["approval_id"]
    decided = asyncio.run(home.approvals.decide(number, True, by=None, via="control centre"))
    assert decided.status == status and len(home.sent) == (1 if status == "done" else 0)


def test_an_approved_request_ends_with_the_person_who_asked(home: Home, adult: Person) -> None:
    asyncio.run(home.approvals.set_rule("", "Desk Speaker", "owner"))
    number = home.ask(adult, name="Desk Speaker").data["approval_id"]
    home.before_reads = [lambda: home.store.remove_person(adult.id)]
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


def test_a_server_that_is_not_the_homes_still_waits_for_the_owner(home: Home, adult: Person) -> None:
    set_home(home.store, home.server, False)
    assert (home.ask(adult).say, home.sent) == (ASK_OWNER, [])


def test_guests_play_nothing_by_default(home: Home) -> None:
    assert (home.ask(None, name="Desk Speaker").outcome, home.sent) == ("denied", [])


@pytest.mark.parametrize("ended", ["nothing", "the phone that asked", "the phone that said yes"])
def test_an_approved_request_needs_both_phones_until_it_is_sent(
    home: Home, owner: Person, adult: Person, ended: str
) -> None:
    asking, deciding = give_phone(home.store, adult), give_phone(home.store, owner)
    asyncio.run(home.approvals.set_rule("", "Desk Speaker", "owner"))
    waiting = home.ask(adult, name="Desk Speaker", phone=asking)
    assert (waiting.say, home.sent) == (ASK_OWNER, [])

    def pair_again() -> None:
        person, phone = (adult, asking) if ended == "the phone that asked" else (owner, deciding)
        assert home.store.remove_phone(phone)
        # The same person at once pairs a phone again. It is not the one the request rests on, not even
        # with its number, which the last phone of the list can get.
        give_numbers_again(home.store)
        assert (give_phone(home.store, person, 2) == phone) == (phone == deciding)

    if ended != "nothing":
        home.before_reads = [pair_again]
    status = home.decide(waiting, owner, deciding)
    assert home.before_reads == []
    assert (status, len(home.sent)) == (("done", 1) if ended == "nothing" else ("invalid", 0))


def test_a_yes_in_the_control_centre_counts_only_while_there_is_an_owner(
    home: Home, owner: Person, adult: Person
) -> None:
    asyncio.run(home.approvals.set_rule("", "Desk Speaker", "owner"))
    waiting = home.ask(adult, name="Desk Speaker")
    home.before_reads = [lambda: set_role(home.store, owner, "adult")]
    assert (home.decide(waiting), home.sent, home.before_reads) == ("invalid", [], [])


@pytest.mark.parametrize("selection", [{}, {"name": "Desk Speaker"}, {"area": "Desk"}])
def test_a_home_assistant_that_lists_no_devices_plays_nothing(selection: dict[str, Any]) -> None:
    home = Home(Store(":memory:"), lists_devices=False)
    owner, adult = home.store.add_person("Alex", "owner"), home.store.add_person("Robin", "adult")
    for person in (adult, owner):
        result = home.ask(person, **selection)
        assert (result.say, result.outcome, home.sent) == (UNREADABLE, "refused", [])
    # Nobody is asked for a yes that could only let Home Assistant choose.
    assert home.approvals.visible(None) == []
    # Every other control waits for the owner as before, and a refusing rule needs no reason.
    assert home.ask(adult, PAUSE, name="Desk Speaker").say == ASK_OWNER
    asyncio.run(home.approvals.set_rule(f"home_{PLAY}", "", "refuse"))
    assert (home.ask(adult, **selection).say, home.sent) == (REFUSED, [])


@pytest.mark.parametrize(("named", "status", "sent"), [(True, "invalid", 0), (False, "done", 1)])
def test_a_yes_from_before_the_home_was_named_plays_nothing_without_a_list(
    named: bool, status: str, sent: int
) -> None:
    home = Home(Store(":memory:"), lists_devices=False, named=False)
    home.store.add_person("Alex", "owner")
    waiting = home.ask(home.store.add_person("Robin", "adult"))
    assert (waiting.say, home.sent) == (ASK_OWNER, [])
    set_home(home.store, home.server, named)
    # At a server that is not the home's, the owner's yes is for exactly this call.
    assert (home.decide(waiting), len(home.sent)) == (status, sent)


def test_a_list_that_goes_away_after_the_yes_stops_the_request(home: Home, adult: Person) -> None:
    asyncio.run(home.approvals.set_rule("", "Desk Speaker", "owner"))
    waiting = home.ask(adult, name="Desk Speaker")
    home.before_reads = [lambda: setattr(home, "readable", False)]
    assert (home.decide(waiting), home.sent, home.before_reads) == ("invalid", [], [])


@pytest.mark.parametrize("change", ["unavailable", "forbidden"])
def test_a_player_lost_after_a_person_confirmed_it_does_not_blame_who_confirmed(
    home: Home, adult: Person, change: str
) -> None:
    phone = give_phone(home.store, adult)
    asyncio.run(home.approvals.set_rule("", "Desk Speaker", "confirm"))
    waiting = home.ask(adult, name="Desk Speaker", phone=phone)
    assert (waiting.say, home.sent) == (ASK_YOURSELF, [])

    def lose() -> None:
        if change == "unavailable":
            home.change("Desk Speaker", state="unavailable")
        else:
            home.approvals.book.set_rule(f"home_{PLAY}", "", "refuse", "", "", "")

    home.before_reads = [lose]
    assert (home.decide(waiting, adult, phone), home.sent, home.before_reads) == ("invalid", [], [])
    entry = home.approvals.audit(1)[0]
    assert (entry.event, entry.detail) == ("invalid", "changed")


def break_off() -> None:
    raise ConnectionError("synthetic failure")


def take_too_long() -> Awaitable[None]:
    return asyncio.sleep(60)


@pytest.mark.parametrize("fails", [break_off, take_too_long])
@pytest.mark.parametrize("approved", [False, True])
def test_a_final_reading_that_fails_refuses_the_call_and_names_the_outage(
    home: Home, adult: Person, monkeypatch: pytest.MonkeyPatch, fails: Callable[[], object], approved: bool
) -> None:
    monkeypatch.setattr(mcp, "CALL_TIMEOUT", 1.0)
    if approved:
        asyncio.run(home.approvals.set_rule("", "Desk Speaker", "owner"))
        waiting = home.ask(adult, name="Desk Speaker")
        assert waiting.say == ASK_OWNER
        home.before_reads = [fails]
        assert home.decide(waiting) == "invalid"
        expected = ("invalid", "no overview")
    else:
        home.before_reads = [fails]
        result = home.ask(adult, name="Desk Speaker")
        assert (result.say, result.outcome) == (away("Home", nothing_done=True), "refused")
        expected = ("refused", "no player overview")
    assert (home.sent, home.before_reads) == ([], [])
    # Logged once, although the last check was asked more than once.
    assert [(e.event, e.detail) for e in home.approvals.audit() if e.event == expected[0]] == [expected]


def test_an_error_in_plain_text_at_the_final_reading_is_not_a_home_without_the_player(
    home: Home, adult: Person
) -> None:
    home.before_reads = [lambda: setattr(home, "refuses", True)]
    result = home.ask(adult, name="Desk Speaker")
    assert (result.say, result.outcome) == (UNREADABLE, "refused")
    assert (home.sent, home.before_reads) == ([], [])


def test_the_owner_decides_about_a_lamp_while_the_home_answers_with_an_error_in_plain_text(
    home: Home, adult: Person
) -> None:
    home.refuses = True
    lamp = home.ask(adult, "HassTurnOn", name="Desk Lamp")
    assert (lamp.say, lamp.outcome, home.sent) == (ASK_OWNER, "held", [])


# What a request can name, at a home where each of these gets another answer without a rule.
ASKED: list[dict[str, str]] = [
    {"name": "Desk Speaker"},
    {"name": "Portable"},
    {"name": "Radio"},
    {},
    {"area": "Studio"},
    {"area": "Desk"},
    {"name": "Network Speaker", "area": "Kitchen"},
    {"name": "Cellar"},
    {"area": "Cellar"},
]


def refusal(home: Home, result: ToolResult) -> tuple[str, str, str, str, int]:
    """What the person hears about a refused call and what the log says, with what was sent."""
    entry = home.approvals.audit(1)[0]
    return result.say, result.outcome, entry.event, entry.detail, len(home.sent)


@pytest.mark.parametrize("readable", [True, False])
@pytest.mark.parametrize("selection", ASKED)
def test_a_forbidden_request_to_play_gets_one_answer_whatever_it_names(
    home: Home, adult: Person, selection: dict[str, Any], readable: bool
) -> None:
    asyncio.run(home.approvals.set_rule(f"home_{PLAY}", "", "refuse"))
    home.readable = readable
    assert refusal(home, home.ask(adult, **selection)) == (REFUSED, "refused", "refused", "rule", 0)
    assert home.approvals.visible(None) == []


@pytest.mark.parametrize("intent", [PAUSE, "HassTurnOn"])
@pytest.mark.parametrize("readable", [True, False])
@pytest.mark.parametrize("selection", [{"name": "Desk Speaker"}, {"name": "Cellar"}, {"area": "Cellar"}])
def test_any_forbidden_tool_gets_that_answer(
    home: Home, adult: Person, intent: str, selection: dict[str, Any], readable: bool
) -> None:
    asyncio.run(home.approvals.set_rule(f"home_{intent}", "", "refuse"))
    home.readable = readable
    answer = refusal(home, home.ask(adult, intent, **selection))
    assert answer == (REFUSED, "refused", "refused", "rule", 0)


@pytest.mark.parametrize("tool", ["", f"home_{PLAY}"])
@pytest.mark.parametrize(
    "state",
    ["as it is", "unavailable", "in another room", "gone", "with a namesake", "unreadable", "never listed"],
)
def test_a_forbidden_player_gets_one_answer_whatever_became_of_it(
    home: Home, adult: Person, tool: str, state: str
) -> None:
    asyncio.run(home.approvals.set_rule(tool, "Desk Speaker", "refuse"))
    selection: dict[str, Any] = {"name": "desk speaker"}
    if state == "unavailable":
        home.change("Desk Speaker", state="unavailable")
    elif state == "in another room":
        selection["area"] = "Kitchen"
    elif state == "gone":
        home.devices.pop(1)
    elif state == "with a namesake":
        home.devices.append(player("Desk Speaker", "Hall"))
    elif state == "unreadable":
        home.readable = False
    elif state == "never listed":
        home.lists_devices = False
        asyncio.run(home.tools.refresh_server(home.server.id))
    assert refusal(home, home.ask(adult, **selection)) == (REFUSED, "refused", "refused", "rule", 0)


def test_a_rule_for_one_player_forbids_no_other(home: Home, adult: Person) -> None:
    asyncio.run(home.approvals.set_rule("", "Desk Speaker", "refuse"))
    asyncio.run(home.approvals.set_rule(f"home_{PLAY}", "Extra", "refuse"))
    # A room that holds the forbidden player is forbidden while the list shows that.
    assert (home.ask(adult, area="Desk").say, home.sent) == (REFUSED, [])
    assert (home.ask(adult, PAUSE, name="Desk Speaker").say, home.sent) == (REFUSED, [])
    assert (home.ask(adult, name="Portable").say, home.sent) == (UNAVAILABLE, [])
    assert home.ask(adult, name="Network Speaker").ok
    assert home.ask(adult, PAUSE, name="Extra").ok and len(home.sent) == 2


def test_an_action_pebbo_does_not_know_waits_for_the_owner_also_on_a_forbidden_device(
    home: Home, adult: Person
) -> None:
    asyncio.run(home.approvals.set_rule("", "Desk Speaker", "refuse"))
    # What such an action does with the name is not known, so the rule for the device cannot be applied.
    result = home.ask(adult, UNKNOWN_ACTION, name="Desk Speaker")
    assert (result.say, result.outcome, home.sent) == (ASK_OWNER, "held", [])
    # A rule for the tool itself needs no device.
    asyncio.run(home.approvals.set_rule(f"home_{UNKNOWN_ACTION}", "", "refuse"))
    assert (home.ask(adult, UNKNOWN_ACTION, name="Desk Speaker").say, home.sent) == (REFUSED, [])


def test_a_rule_that_forbids_in_the_last_moment_is_the_whole_answer(home: Home, adult: Person) -> None:
    def forbid() -> None:
        home.approvals.book.set_rule(f"home_{PLAY}", "", "refuse", "", "", "")
        home.devices.pop(1)

    home.before_reads = [forbid]
    result = home.ask(adult, name="Desk Speaker")
    assert refusal(home, result) == (REFUSED, "refused", "refused", "rule", 0) and home.before_reads == []


@pytest.mark.parametrize(
    ("left", "status", "sent"),
    [(0.001, "done", 1), (0.0, "invalid", 0), (-30.0, "invalid", 0)],
)
@pytest.mark.parametrize(
    ("intent", "passes"),
    [
        (PLAY, "connecting"),
        (PLAY, "reading the devices"),
        (PAUSE, "connecting"),
        ("HassTurnOn", "connecting"),
    ],
)
def test_a_yes_given_in_time_sends_nothing_once_the_time_is_up(
    home: Home, adult: Person, intent: str, passes: str, left: float, status: str, sent: int
) -> None:
    asyncio.run(home.approvals.set_rule("", "Desk Speaker", "owner"))
    waiting = home.ask(adult, intent, name="Desk Speaker")
    assert (waiting.say, home.sent) == (ASK_OWNER, [])
    ends = home.clock[0] + APPROVAL_SECONDS
    # The yes arrives a second before the end, and counts.
    home.clock[0] = ends - 1.0

    def time_passes() -> None:
        home.clock[0] = ends - left

    # The devices are read once in the session that sends the call.
    waits = home.before_connects if passes == "connecting" else home.before_reads
    waits += [time_passes]
    assert (home.decide(waiting), len(home.sent), waits) == (status, sent, [])
    if not sent:
        entry = home.approvals.audit(1)[0]
        assert (entry.event, entry.detail) == ("invalid", "expired")


def test_a_yes_at_the_very_end_of_the_time_is_too_late(home: Home, adult: Person) -> None:
    asyncio.run(home.approvals.set_rule("", "Desk Speaker", "owner"))
    waiting = home.ask(adult, name="Desk Speaker")
    home.clock[0] += APPROVAL_SECONDS
    assert (home.decide(waiting), home.sent) == ("closed", [])
