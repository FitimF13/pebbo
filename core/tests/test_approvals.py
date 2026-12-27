"""Approvals: sensitive calls wait for the right person, run once and leave a log without content.

Everything here is synthetic: a home made of a few dictionaries, people who do not exist and
tools that only write down that they were called.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from bodies import pair_body
from clients import local_client
from fastapi.testclient import TestClient
from known_presence import everyone_away
from loguru import logger
from number_reuse import give_numbers_again

from pebbo import clock, phones
from pebbo.app import create_app
from pebbo.approvals import storage
from pebbo.approvals.policy import PLAYER_PROBLEMS, ToolInfo
from pebbo.approvals.service import (
    APPROVAL_SECONDS,
    ASK_OWNER,
    ASK_OWNER_YOURSELF,
    ASK_YOURSELF,
    GUEST,
    MAX_OPEN,
    NO_APPROVER,
    REFUSED,
    STILL_WAITING,
    TOO_MANY,
    ApprovalError,
    Approvals,
)
from pebbo.approvals.storage import Approval, Policy
from pebbo.calendars import tools as calendar_tools
from pebbo.calendars.storage import calendar_book
from pebbo.calendars.tools import register_calendar_tools
from pebbo.delivery import delivery_for
from pebbo.presence import PresenceService
from pebbo.routines.engine import Firing, RoutineScheduler, StateChange
from pebbo.routines.storage import Routine, RoutineRun, routine_book
from pebbo.store import Person, Store
from pebbo.tools.mcp import device_preview
from pebbo.tools.memory import register_memory_tools
from pebbo.tools.registry import (
    OWNER_ONLY,
    TOOL_CHANGED,
    Permission,
    Preview,
    Tool,
    ToolContext,
    ToolRegistry,
    ToolResult,
)
from pebbo.tools.reminders import register_reminder_tools

SOURCE = "mcp:zuhause"
ON, OFF, DIM, STATE, SCRIPT = (
    "zuhause_HassTurnOn",
    "zuhause_HassTurnOff",
    "zuhause_HassLightSet",
    "zuhause_HassGetState",
    "zuhause_script_gute_nacht",
)
DEVICES: list[dict[str, str]] = [
    {"names": "Küchenlicht", "domain": "light", "areas": "Küche"},
    {"names": "Haustür", "domain": "lock", "areas": "Flur"},
    {"names": "Flurlicht", "domain": "light", "areas": "Flur"},
    {"names": "Garagentor", "domain": "cover", "areas": "Garage", "device_class": "garage"},
    {"names": "Rollladen", "domain": "cover", "areas": "Wohnzimmer", "device_class": "shutter"},
    {"names": "Pumpe", "domain": "valve", "areas": "Garten"},
    {"names": "Hoftor", "domain": "cover", "areas": "Hof"},
    {"names": "Gartenszene", "domain": "scene", "areas": "Garten"},
]
SECRET = "geheim-4711"  # noqa: S105 - a made-up value that must never be stored


class FakeHome:
    """A source of tools with a device overview, as the MCP integrations are one.

    What a call would do is worked out by the real read-back of Home Assistant's device tools.
    """

    def __init__(
        self,
        registry: ToolRegistry,
        permission: Permission = "household",
        source: str = SOURCE,
        devices: list[dict[str, str]] | None = None,
    ) -> None:
        self.registry = registry
        self.permission = permission
        self.source = source
        self.prefix = f"{source.removeprefix('mcp:')}_"
        self.devices = [dict(device) for device in (DEVICES if devices is None else devices)]
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.config = "zuhause on 192.168.1.50"
        # Whether the owner named this source as the home's Home Assistant.
        self.judged = True
        self.reachable = True
        self.fresh_reads = 0
        self.result = ToolResult("Erledigt.")
        self.error: Exception | None = None
        # Runs once while the devices are being read, as something else can happen then.
        self.meanwhile: Callable[[], object] | None = None
        # Set to make a call wait until the test lets it go on.
        self.gate: asyncio.Event | None = None
        for name in (ON, OFF, DIM, STATE, SCRIPT):
            self.offer(self.prefix + name.removeprefix("zuhause_"))

    def offer(self, name: str, description: str = "Acts on the home.") -> None:
        intent = name.removeprefix(self.prefix).lower()

        async def run(_context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
            self.calls.append((name, arguments))
            if self.gate is not None:
                await self.gate.wait()
            if self.error is not None:
                raise self.error
            return self.result

        def preview(arguments: dict[str, Any]) -> Preview:
            return device_preview(intent, arguments, self.devices)

        self.registry.register(
            Tool(name, description, {"type": "object"}, run, self.permission, self.source, preview=preview)
        )

    def describe(self, tool: str) -> ToolInfo | None:
        if not tool.startswith(self.prefix):
            return None
        return ToolInfo(tool.removeprefix(self.prefix).lower(), self.config, self.judged)

    def cached_overview(self, tool: str) -> list[dict[str, str]] | None:
        return self.devices

    async def overview(self, source: str, *, fresh: bool = False) -> list[dict[str, str]] | None:
        self.fresh_reads += int(fresh)
        # Reading takes a moment, in which another decision can arrive.
        await asyncio.sleep(0)
        if self.meanwhile is not None:
            happens, self.meanwhile = self.meanwhile, None
            happens()
        return [dict(device) for device in self.devices] if self.reachable and source == self.source else None

    def replace(self, name: str, **changes: str) -> None:
        for device in self.devices:
            if device["names"] == name:
                device.update(changes)


@dataclass
class World:
    store: Store
    registry: ToolRegistry
    home: FakeHome
    approvals: Approvals
    clock: list[float] = field(default_factory=lambda: [1_000_000.0])

    def call(
        self,
        tool: str,
        arguments: dict[str, Any] | None = None,
        *,
        person: Person | None,
        origin: str = "voice",
        requester: Person | None = None,
        pairing: str = "",
        allowed: Callable[[], bool] | None = None,
        by_clock: bool | None = None,
    ) -> ToolResult:
        context = ToolContext(
            self.store,
            person,
            origin=origin,
            requester=requester,
            pairing=pairing,
            allowed=allowed,
            # A routine is started by the clock here, unless a test says otherwise.
            by_clock=origin.startswith("routine:") if by_clock is None else by_clock,
            routine_version=self.version(origin),
        )
        return asyncio.run(self.registry.call(tool, arguments or {}, context))

    def version(self, origin: str) -> str:
        """The version of the routine a call comes from, as the engine sends it along."""
        number = origin.removeprefix("routine:")
        routine = routine_book(self.store).routine(int(number)) if number.isdigit() else None
        return routine.version if routine is not None else ""

    def routine(self, number: int) -> Routine:
        routine = routine_book(self.store).routine(number)
        assert routine is not None
        return routine

    def approve_routine(self, number: int, owner: Person) -> bool:
        """The owner approves a routine as it is now."""
        shown = self.routine(number)
        approving = self.approvals.approve_routine(shown, lambda: self.store.person(owner.id))
        return asyncio.run(approving) is not None

    def pairing(self, person: Person | None) -> str:
        """The token hash of the person's phone. They get one if they have none yet."""
        if person is None:
            return ""
        if not any(phone.person_id == person.id for phone in self.store.phones()):
            give_phone(self.store, person)
        return pairing_of(person)

    def decide(
        self, approval: int, approve: bool = True, *, by: Person | None, via: str = "phone:1"
    ) -> Approval:
        pairing = self.pairing(by)
        return asyncio.run(self.approvals.decide(approval, approve, by=by, via=via, pairing=pairing))

    def refused(self, approval: int, approve: bool = True, *, by: Person | None) -> str:
        with pytest.raises(ApprovalError) as error:
            self.decide(approval, approve, by=by)
        return error.value.code

    def rule(self, policy: Policy, *, tool: str = "", device: str = "") -> None:
        asyncio.run(self.approvals.set_rule(tool, device, policy))

    def waiting(self) -> list[Approval]:
        return [approval for approval in self.approvals.visible(None) if approval.status == "pending"]

    def status(self, approval: int) -> str:
        found = self.approvals.book.approval(approval)
        return found.status if found is not None else "gone"

    def log(self) -> list[tuple[str, str]]:
        """The events of the log with their detail, oldest first."""
        return [(entry.event, entry.detail) for entry in reversed(self.approvals.audit())]

    def stored(self) -> str:
        """Everything the approvals keep in the database, as one text."""
        db, lock = self.store.extension("")
        with lock:
            rows = [
                tuple(row)
                for table in (
                    "approvals",
                    "approval_audit",
                    "approval_rules",
                    "approval_grants",
                    "approval_ids",
                )
                for row in db.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608 - fixed names
            ]
        return repr(rows)


@pytest.fixture
def store(tmp_path: Any) -> Store:
    return Store(tmp_path / "pebbo.sqlite3")


@pytest.fixture
def world(store: Store) -> World:
    registry = ToolRegistry()
    home = FakeHome(registry)

    async def remember(_context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
        home.calls.append(("merken", arguments))
        return ToolResult("Gemerkt.")

    registry.register(Tool("merken", "Remembers something.", {"type": "object"}, remember))
    built = World(store, registry, home, approvals=None)  # type: ignore[arg-type]
    built.approvals = registry.guard = Approvals(store, registry, home, now=lambda: built.clock[0])
    return built


@pytest.fixture
def sara(store: Store) -> Person:
    return store.add_person("Sara", "owner")


@pytest.fixture
def jonas(store: Store) -> Person:
    return store.add_person("Jonas", "adult")


@pytest.fixture
def mia(store: Store) -> Person:
    return store.add_person("Mia", "child")


def pairing_of(person: Person, number: int = 1) -> str:
    """What stands in for the hash of the token of a person's phone."""
    return f"synthetic-token-{person.id}-{number}"


def give_phone(store: Store, person: Person, number: int = 1, *, confirmed: bool = True) -> int:
    code = f"synthetic-code-{person.id}-{number}"
    store.create_phone_pairing(person.id, code, time.time() + 60)
    phone = store.redeem_phone_pairing(code, "Testhandy", pairing_of(person, number), 5)
    assert phone is not None
    if confirmed:
        store.touch_phone(phone.id)
    return phone.id


def set_role(store: Store, person: Person, role: str) -> None:
    db, lock = store.extension("")
    with lock, db:
        db.execute("UPDATE people SET role = ? WHERE id = ?", (role, person.id))


def held(result: ToolResult) -> int:
    assert (result.ok, result.outcome) == (False, "held"), result
    return int(result.data["approval_id"])


LOCK = {"name": "Haustür"}


def test_a_voice_reset_just_before_writing_leaves_no_request(
    world: World, sara: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    add = world.approvals.book.add

    def reset_then_add(**kwargs: Any) -> tuple[Approval | None, bool]:
        # Like a synchronous control endpoint running in a worker thread.
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(world.store.reset_voice, sara.id).result(timeout=5)
        return add(**kwargs)

    monkeypatch.setattr(world.approvals.book, "add", reset_then_add)
    result = world.call(
        ON, LOCK, person=sara, allowed=lambda: world.store.voice_epoch(sara.id) == sara.voice_epoch
    )
    assert world.store.voice_epoch(sara.id) != sara.voice_epoch
    assert world.waiting() == [] and world.home.calls == []
    assert result.outcome == "revoked"


# What needs an approval -------------------------------------------------------


def test_harmless_devices_reads_and_pebbos_own_tools_run_at_once(world: World, mia: Person) -> None:
    calls: list[tuple[str, dict[str, Any]]] = [
        (ON, {"name": "Küchenlicht"}),
        (OFF, {"name": "Rollladen"}),
        (DIM, {"area": "Flur", "brightness": 40}),
        (ON, {"domain": ["light"]}),
        (STATE, {"name": "Haustür"}),
        ("merken", {"text": "Mag Tee"}),
    ]
    for tool, arguments in calls:
        assert world.call(tool, arguments, person=mia).ok, (tool, arguments)

    assert len(world.home.calls) == 6
    assert world.waiting() == [] and world.log() == []


def test_a_lock_waits_for_the_owner_even_when_the_owner_asks_by_voice(world: World, sara: Person) -> None:
    result = world.call(ON, LOCK, person=sara)

    approval = world.approvals.book.approval(held(result))
    assert result.say == ASK_OWNER_YOURSELF and world.home.calls == []
    assert approval is not None and approval.status == "pending"
    assert (approval.policy, approval.reason, approval.origin) == ("owner", "guarded device", "voice")
    assert (approval.actor_id, approval.requester_id, approval.approver_id) == (sara.id, sara.id, sara.id)
    assert approval.targets == [{"name": "Haustür", "domain": "lock", "area": "Flur", "kind": ""}]
    assert approval.arguments == LOCK
    assert approval.expires_at == world.clock[0] + APPROVAL_SECONDS

    # Saying it again, however often, opens nothing and asks for nothing new.
    again = world.call(ON, LOCK, person=sara)
    assert (again.say, held(again)) == (STILL_WAITING, approval.id)
    assert world.home.calls == [] and len(world.waiting()) == 1

    done = world.decide(approval.id, by=sara)
    assert (done.status, done.outcome, done.arguments) == ("done", "done", {})
    assert world.home.calls == [(ON, LOCK)]
    assert [event for event, _detail in world.log()] == ["requested", "approved", "executed"]


@pytest.mark.parametrize(
    ("tool", "arguments", "reason"),
    [
        (ON, {"name": "Garagentor"}, "guarded device"),
        (ON, {"name": "Pumpe"}, "guarded device"),
        # A whole room or the whole home reaches the lock as well.
        (OFF, {"area": "Flur"}, "guarded device"),
        (OFF, {}, "guarded device"),
        (OFF, {"domain": ["light", "lock"]}, "guarded device"),
        # Nobody can tell what a script does, whatever it is called.
        (SCRIPT, {}, "unknown tool"),
    ],
)
def test_whatever_may_open_the_home_or_cannot_be_judged_is_held(
    world: World, jonas: Person, sara: Person, tool: str, arguments: dict[str, Any], reason: str
) -> None:
    result = world.call(tool, arguments, person=jonas)

    approval = world.approvals.book.approval(held(result))
    assert result.say == ASK_OWNER and world.home.calls == []
    assert approval is not None and (approval.policy, approval.reason) == ("owner", reason)
    assert (approval.requester_id, approval.approver_id) == (jonas.id, sara.id)


def test_a_tool_nobody_describes_needs_the_owner(world: World, jonas: Person, sara: Person) -> None:
    async def run(_context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        world.home.calls.append(("fremd", {}))
        return ToolResult()

    world.registry.register(
        Tool("fremd_tool", "Says it only reads.", {"type": "object"}, run, source="mcp:fremd")
    )

    approval = held(world.call("fremd_tool", {}, person=jonas))

    assert world.home.calls == []
    assert world.decide(approval, by=sara).status == "done" and world.home.calls == [("fremd", {})]


def test_without_a_current_overview_even_a_lamp_needs_the_owner(
    world: World, jonas: Person, sara: Person
) -> None:
    world.home.reachable = False

    approval = world.approvals.book.approval(held(world.call(ON, {"name": "Küchenlicht"}, person=jonas)))

    assert approval is not None and (approval.policy, approval.reason, approval.targets) == (
        "owner",
        "no overview",
        [],
    )
    # Even an owner's yes cannot establish the target while the list is unreadable.
    after = world.decide(approval.id, by=sara)
    assert (after.status, after.outcome) == ("invalid", "no overview")
    assert world.home.calls == []


def test_a_device_that_is_not_in_the_overview_is_refused(world: World, sara: Person) -> None:
    result = world.call(ON, {"name": "Kellerlicht"}, person=sara)

    assert (result.say, result.ok, result.outcome) == (PLAYER_PROBLEMS["unknown target"], False, "refused")
    assert world.home.calls == [] and world.waiting() == []
    assert world.log() == [("refused", "unknown target")]


def test_guests_can_ask_for_nothing_that_needs_an_approval(store: Store, sara: Person) -> None:
    registry = ToolRegistry()
    home = FakeHome(registry, permission="everyone")
    approvals = registry.guard = Approvals(store, registry, home)
    world = World(store, registry, home, approvals)

    assert world.call(ON, {"name": "Küchenlicht"}, person=None).ok
    result = world.call(ON, LOCK, person=None)

    assert (result.say, result.outcome) == (GUEST, "refused")
    assert home.calls == [(ON, {"name": "Küchenlicht"})] and world.waiting() == []
    assert world.log() == [("refused", "guest")]


def test_what_the_agent_chose_on_its_own_is_dropped_quietly(world: World, sara: Person) -> None:
    result = world.call(ON, {**LOCK, "explicit": False}, person=sara)

    assert (result.say, result.ok, result.outcome) == ("", False, "denied")
    assert world.home.calls == [] and world.waiting() == [] and world.log() == []


def test_without_an_owner_nobody_can_approve(world: World, jonas: Person) -> None:
    result = world.call(ON, LOCK, person=jonas)

    assert (result.say, result.outcome) == (NO_APPROVER, "refused")
    assert world.waiting() == [] and world.log() == [("refused", "no approver")]


def test_only_a_few_requests_of_one_person_wait_at_a_time(world: World, jonas: Person, sara: Person) -> None:
    for number in range(MAX_OPEN):
        held(world.call(ON, {**LOCK, "note": number}, person=jonas))

    result = world.call(ON, {**LOCK, "note": "one more"}, person=jonas)

    assert (result.say, result.outcome) == (TOO_MANY, "refused") and len(world.waiting()) == MAX_OPEN
    # Other people are not blocked by that.
    held(world.call(ON, LOCK, person=sara))


def test_the_registry_judges_the_person_as_they_are_now(world: World, sara: Person, jonas: Person) -> None:
    async def run(_context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        return ToolResult("Erledigt.")

    world.registry.register(Tool("einstellen", "Changes a setting.", {"type": "object"}, run, "owner"))
    assert world.call("einstellen", person=sara).ok

    # The model was still thinking when the owner handed the role on.
    set_role(world.store, sara, "adult")
    result = world.call("einstellen", person=sara)

    assert (result.say, result.ok, result.outcome) == (OWNER_ONLY, False, "denied")


# Deciding ---------------------------------------------------------------------


def test_only_the_intended_approver_approves(world: World, sara: Person, jonas: Person, mia: Person) -> None:
    approval = held(world.call(ON, LOCK, person=jonas))

    # The child has nothing to do with it and learns nothing about it.
    assert world.refused(approval, by=mia) == "missing"
    assert world.approvals.visible(mia) == []
    # The person who asked sees it but cannot give themselves the approval.
    assert world.refused(approval, by=jonas) == "forbidden"
    assert [found.id for found in world.approvals.visible(jonas)] == [approval]
    assert world.refused(approval + 1, by=sara) == "missing"
    assert world.home.calls == [] and world.status(approval) == "pending"

    assert world.decide(approval, by=sara, via="phone:7").status == "done"
    stored = world.approvals.book.approval(approval)
    assert stored is not None and (stored.decided_by, stored.decided_via) == (sara.id, "phone:7")
    assert world.home.calls == [(ON, LOCK)]


def test_an_approval_runs_its_call_exactly_once(world: World, sara: Person, jonas: Person) -> None:
    approval = held(world.call(ON, LOCK, person=jonas))

    async def both() -> tuple[Any, Any]:
        decide = world.approvals.decide
        return await asyncio.gather(
            decide(approval, True, by=sara, via="phone:1", pairing=world.pairing(sara)),
            decide(approval, True, by=None, via="control centre"),
            return_exceptions=True,
        )

    first, second = asyncio.run(both())

    failed = [answer for answer in (first, second) if isinstance(answer, ApprovalError)]
    assert len(failed) == 1 and failed[0].code == "closed"
    assert world.home.calls == [(ON, LOCK)]
    # Later tries find it used up, whoever makes them.
    assert world.refused(approval, by=sara) == "closed"
    assert world.refused(approval, approve=False, by=jonas) == "closed"
    assert world.home.calls == [(ON, LOCK)]
    assert [event for event, _detail in world.log()].count("executed") == 1


def test_a_denied_or_withdrawn_request_never_runs(world: World, sara: Person, jonas: Person) -> None:
    withdrawn = held(world.call(ON, LOCK, person=jonas))
    assert world.decide(withdrawn, approve=False, by=jonas).status == "revoked"
    assert world.refused(withdrawn, by=sara) == "closed"

    denied = held(world.call(ON, LOCK, person=jonas))
    assert denied != withdrawn, "a closed request is never reused"
    assert world.decide(denied, approve=False, by=None, via="control centre").status == "denied"
    assert world.refused(denied, by=sara) == "closed"

    assert world.home.calls == []
    assert [event for event, _detail in world.log()] == ["requested", "revoked", "requested", "denied"]


def test_an_approval_nobody_gave_in_time_is_gone(world: World, sara: Person, jonas: Person) -> None:
    approval = held(world.call(ON, LOCK, person=jonas))

    world.clock[0] += APPROVAL_SECONDS - 1
    assert world.status(approval) == "pending" and len(world.waiting()) == 1
    world.clock[0] += 1

    assert world.refused(approval, by=sara) == "closed"
    stored = world.approvals.book.approval(approval)
    assert stored is not None and (stored.status, stored.arguments) == ("expired", {})
    assert world.home.calls == [] and ("expired", "") in world.log()
    # Asking again opens a new request with its own time.
    assert held(world.call(ON, LOCK, person=jonas)) != approval


def tighten_rule(world: World, _people: dict[str, Person]) -> None:
    world.rule("refuse", device="Haustür")


def swap_device(world: World, _people: dict[str, Person]) -> None:
    world.home.replace("Haustür", areas="Keller")


def add_device(world: World, _people: dict[str, Person]) -> None:
    world.home.devices.append({"names": "Haustür", "domain": "lock", "areas": "Anbau"})


def drop_device(world: World, _people: dict[str, Person]) -> None:
    world.home.devices = [device for device in world.home.devices if device["names"] != "Haustür"]


def lose_overview(world: World, _people: dict[str, Person]) -> None:
    world.home.reachable = False


def change_tool(world: World, _people: dict[str, Person]) -> None:
    world.home.offer(ON, "Now does something else.")


def change_source(world: World, _people: dict[str, Person]) -> None:
    world.home.config = "zuhause on 192.168.1.99"


def remove_tool(world: World, _people: dict[str, Person]) -> None:
    world.registry.unregister_source(SOURCE)


def demote_requester(world: World, people: dict[str, Person]) -> None:
    set_role(world.store, people["jonas"], "child")


def hand_on_ownership(world: World, people: dict[str, Person]) -> None:
    set_role(world.store, people["sara"], "adult")
    set_role(world.store, people["jonas"], "owner")


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (tighten_rule, "changed"),
        (swap_device, "changed"),
        (add_device, "changed"),
        (drop_device, "changed"),
        (lose_overview, "no overview"),
        (change_tool, "changed"),
        (change_source, "changed"),
        (remove_tool, "tool"),
        (demote_requester, "changed"),
        (hand_on_ownership, "approver"),
    ],
)
def test_an_approval_covers_only_what_was_asked_for(
    world: World, sara: Person, jonas: Person, change: Any, why: str
) -> None:
    approval = held(world.call(ON, LOCK, person=jonas))

    change(world, {"sara": sara, "jonas": jonas})
    after = world.decide(approval, by=sara)

    assert (after.status, after.outcome, after.arguments) == ("invalid", why, {})
    assert world.home.calls == [] and world.log()[-1] == ("invalid", why)
    assert world.refused(approval, by=sara) == "closed"


def test_the_devices_are_read_again_right_before_an_approved_call_runs(
    world: World, sara: Person, jonas: Person
) -> None:
    approval = held(world.call(ON, LOCK, person=jonas))
    assert world.home.fresh_reads == 0

    world.decide(approval, by=sara)

    assert world.home.fresh_reads == 1


def test_an_approval_ends_with_the_people_it_names(world: World, sara: Person, jonas: Person) -> None:
    approval = held(world.call(ON, LOCK, person=jonas))

    world.store.remove_person(jonas.id)

    assert world.refused(approval, by=sara) == "missing" and world.status(approval) == "gone"
    assert world.home.calls == []


def stale(world: World, approval: int, sara: Person) -> None:
    """A yes to a request that is gone reaches nothing, wherever it comes from."""
    for by in (sara, None):
        assert world.refused(approval, by=by) in ("missing", "closed")
        assert world.refused(approval, approve=False, by=by) in ("missing", "closed")


def test_a_late_yes_never_reaches_a_later_request(world: World, sara: Person, jonas: Person) -> None:
    shown = held(world.call(ON, {"name": "Garagentor"}, person=jonas))
    # The person who asked is removed while the owner looks at the request, and their profile is
    # set up again. The next request is another one.
    world.store.remove_person(jonas.id)
    again = world.store.add_person("Jonas", "adult")
    new = held(world.call(ON, LOCK, person=again))

    assert new != shown
    stale(world, shown, sara)
    assert world.home.calls == [] and world.status(new) == "pending"


def test_a_late_yes_never_reaches_a_request_after_a_restore(
    world: World, sara: Person, jonas: Person, tmp_path: Path
) -> None:
    world.pairing(sara)
    backup = tmp_path / "backup.sqlite3"
    db, lock = world.store.extension("")
    with lock, contextlib.closing(sqlite3.connect(backup)) as copy:
        db.backup(copy)
    # After the backup a request is shown on the owner's phone. Then the backup is restored, which
    # knows nothing of it, and someone asks for something else.
    shown = held(world.call(ON, {"name": "Garagentor"}, person=jonas))
    restored = restart(world, Store(backup))
    new = held(restored.call(ON, LOCK, person=jonas))

    assert new != shown
    stale(restored, shown, sara)
    assert restored.home.calls == [] and restored.status(new) == "pending"


def restart(world: World, store: Store) -> World:
    """The core after a new start on a database, with the same home."""
    after = World(store, world.registry, world.home, approvals=None, clock=world.clock)  # type: ignore[arg-type]
    after.approvals = world.registry.guard = Approvals(
        store, world.registry, world.home, now=lambda: world.clock[0]
    )
    return after


@pytest.mark.parametrize("jump", [APPROVAL_SECONDS, -APPROVAL_SECONDS, 0])
def test_clock_changes_and_a_failed_wake_cannot_leave_arguments(
    world: World, sara: Person, jonas: Person, monkeypatch: pytest.MonkeyPatch, jump: int
) -> None:
    approvals = world.approvals
    expire = approvals._expire

    def fail_once(now: float) -> None:
        monkeypatch.setattr(approvals, "_expire", expire)
        raise sqlite3.OperationalError("busy")

    async def run() -> None:
        ticks = [0.0]
        monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: ticks[0])
        approvals.start()
        number = held(await world.registry.call(ON, LOCK, ToolContext(world.store, jonas)))
        if jump == 0:
            monkeypatch.setattr(approvals, "_expire", fail_once)
        ticks[0] += 1 if jump > 0 else APPROVAL_SECONDS
        world.clock[0] += ticks[0] + jump
        for _ in range(2):
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            ticks[0] += 1
        stored = approvals.book.approval(number)
        assert stored and (stored.status, stored.arguments) == ("expired", {})
        approvals.stop()

    asyncio.run(run())


@pytest.mark.parametrize("stage", ["expire", "_add_log", "pending_of_routines"])
def test_expiry_retries_every_failed_step(
    world: World, sara: Person, jonas: Person, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    approvals = world.approvals
    book = approvals.book
    original = getattr(book, stage)

    def fail_once(*args: Any, **kwargs: Any) -> None:
        monkeypatch.setattr(book, stage, original)
        raise sqlite3.OperationalError("busy")

    async def run() -> None:
        monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: world.clock[0])
        approvals.start()
        number = held(await world.registry.call(ON, LOCK, ToolContext(world.store, jonas)))
        monkeypatch.setattr(book, stage, fail_once)
        world.clock[0] += APPROVAL_SECONDS
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert approvals._timer is not None and not approvals._timer.cancelled()
        world.clock[0] += 1
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        entry = book.approval(number)
        assert entry and entry.status == "expired" and not entry.arguments
        assert [e.approval_id for e in book.audit() if e.event == "expired"] == [number]
        assert approvals._timer is None
        approvals.stop()

    asyncio.run(run())


def test_idle_expiry_during_a_decision_and_shutdown(
    store: Store, sara: Person, jonas: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(store=store)
    approvals: Approvals = app.state.approvals
    home = FakeHome(approvals.registry)
    approvals.add_source(home)
    now = [1_000_000.0]
    monkeypatch.setattr(approvals, "_now", lambda: now[0])

    async def ask(note: int) -> int:
        context = ToolContext(store, jonas)
        return held(await approvals.registry.call(ON, {**LOCK, "code": SECRET, "note": note}, context))

    async def run() -> None:
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "time", lambda: now[0])
        async with app.router.lifespan_context(app):
            first, running = await ask(1), await ask(2)
            home.gate = asyncio.Event()
            decision = asyncio.create_task(approvals.decide(running, True, by=None, via="control centre"))
            while not home.calls:
                if decision.done():
                    await decision
                    pytest.fail("The call did not reach the home.")
                await asyncio.sleep(0)
            now[0] += 1
            later = await ask(3)
            now[0] += APPROVAL_SECONDS - 1
            # Give timers due at this instant a turn. No list, decision or new call wakes Pebbo.
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            rows = {entry.id: entry for entry in approvals.book.approvals()}
            assert (rows[first].status, rows[first].arguments) == ("expired", {})
            assert rows[running].status == "executing" and rows[running].arguments["code"] == SECRET
            assert rows[later].status == "pending" and rows[later].arguments["code"] == SECRET
            home.gate.set()
            assert (await decision).status == "done" and len(home.calls) == 1
            now[0] += 1
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert [entry.approval_id for entry in approvals.book.audit() if entry.event == "expired"] == [
                later,
                first,
            ]
            last = await ask(4)
        stopped = approvals.book.approval(last)
        assert stopped is not None and (stopped.status, stopped.arguments) == ("invalid", {})
        assert SECRET not in repr(approvals.book.audit())

    asyncio.run(run())


def test_no_request_outlives_the_core_that_made_it(world: World, sara: Person, jonas: Person) -> None:
    # A database that is started again may be a backup in which a request still waits that was
    # denied, withdrawn or used since. So none of them counts after a start.
    waiting = held(world.call(ON, {**LOCK, "code": SECRET}, person=jonas))

    after = restart(world, world.store)

    stored = after.approvals.book.approval(waiting)
    assert stored is not None and (stored.status, stored.outcome) == ("invalid", "restart")
    assert SECRET not in after.stored()
    stale(after, waiting, sara)
    assert after.home.calls == [] and after.log()[-1] == ("invalid", "restart")
    assert held(after.call(ON, LOCK, person=jonas)) != waiting


def test_a_late_removal_never_reaches_a_later_rule(world: World, sara: Person, jonas: Person) -> None:
    world.rule("allow", device="Küchenlicht")
    [old] = world.approvals.book.rules()
    # Removed and made anew, or replaced: a rule somebody still sees is not the one that holds now.
    assert world.approvals.remove_rule(old.id)
    world.rule("confirm", device="Küchenlicht")
    [second] = world.approvals.book.rules()
    world.rule("refuse", device="Küchenlicht")
    [third] = world.approvals.book.rules()

    assert len({old.id, second.id, third.id}) == 3
    assert not world.approvals.remove_rule(old.id) and not world.approvals.remove_rule(second.id)
    assert world.call(ON, {"name": "Küchenlicht"}, person=jonas).say == REFUSED


def test_requests_are_listed_newest_first_and_only_the_oldest_are_dropped(
    world: World, sara: Person, jonas: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage, "KEEP_CLOSED", 3)
    made = []
    for number in range(5):
        made.append(held(world.call(ON, {**LOCK, "note": number}, person=jonas)))
        world.decide(made[-1], approve=False, by=sara)

    assert [approval.id for approval in world.approvals.visible(None)] == made[:1:-1]
    # A client written in JavaScript reads every number exactly.
    assert all(0 < number < 2**53 for number in made)


def test_a_call_that_fails_is_not_tried_again(world: World, sara: Person, jonas: Person) -> None:
    messages: list[str] = []
    sink = logger.add(lambda message: messages.append(str(message)), level="DEBUG")
    try:
        world.home.error = RuntimeError(f"code {SECRET} was wrong")
        crashed = held(world.call(ON, {**LOCK, "code": SECRET}, person=jonas))
        assert world.decide(crashed, by=sara).status == "failed"

        world.home.error, world.home.result = None, ToolResult("Ging nicht.", ok=False, outcome="unreachable")
        unreachable = held(world.call(ON, {**LOCK, "code": SECRET}, person=jonas))
        after = world.decide(unreachable, by=sara)
    finally:
        logger.remove(sink)

    assert (after.status, after.outcome, after.arguments) == ("failed", "unreachable", {})
    assert world.refused(crashed, by=sara) == "closed" and world.refused(unreachable, by=sara) == "closed"
    assert len(world.home.calls) == 2
    assert world.log()[-1] == ("failed", "unreachable")
    assert SECRET not in "".join(messages) and SECRET not in world.stored()


def test_a_call_that_was_running_when_the_core_stopped_is_never_repeated(
    world: World, sara: Person, jonas: Person
) -> None:
    approval = held(world.call(ON, {**LOCK, "code": SECRET}, person=jonas))
    assert world.approvals.book.claim(approval, sara.id, "phone:1", world.clock[0])

    restarted = Approvals(world.store, world.registry, world.home, now=lambda: world.clock[0])

    stored = restarted.book.approval(approval)
    assert stored is not None and (stored.status, stored.outcome, stored.arguments) == (
        "failed",
        "interrupted",
        {},
    )
    with pytest.raises(ApprovalError, match="closed"):
        asyncio.run(restarted.decide(approval, True, by=None, via="control centre"))
    assert world.home.calls == [] and world.log()[-1] == ("failed", "interrupted")


def test_the_log_and_closed_approvals_hold_no_arguments(world: World, sara: Person, jonas: Person) -> None:
    arguments = {**LOCK, "code": SECRET}
    ran = held(world.call(ON, arguments, person=jonas))
    assert SECRET in world.stored(), "a waiting approval keeps the exact call"
    world.decide(ran, by=sara)
    world.decide(held(world.call(ON, arguments, person=jonas)), approve=False, by=sara)
    held(world.call(ON, arguments, person=jonas))
    world.clock[0] += APPROVAL_SECONDS
    world.call(ON, {"name": "Kellerlicht", "code": SECRET}, person=jonas)

    assert world.home.calls == [(ON, arguments)]
    assert [event for event, _detail in world.log()] == [
        "requested",
        "approved",
        "executed",
        "requested",
        "denied",
        "requested",
        "refused",
        "expired",
    ]
    assert SECRET not in world.stored()
    entry = world.approvals.audit()[-1]
    assert (entry.tool, entry.targets, entry.person_id, entry.via) == (ON, "Haustür", jonas.id, "voice")


# The owner's rules --------------------------------------------------------------


def test_a_phone_that_is_not_confirmed_yet_is_no_phone_to_confirm_on(
    world: World, sara: Person, jonas: Person
) -> None:
    # Its access may have got lost on the way. Then only the owner can still answer.
    world.rule("confirm", device="Küchenlicht")
    phone = give_phone(world.store, jonas, confirmed=False)
    for call, approver in ((ON, sara), (OFF, jonas)):
        waiting = world.approvals.book.approval(held(world.call(call, {"name": "Küchenlicht"}, person=jonas)))
        assert waiting is not None and waiting.approver_id == approver.id
        world.store.touch_phone(phone)


def test_a_rule_lets_people_confirm_on_their_own_phone(
    world: World, sara: Person, jonas: Person, mia: Person
) -> None:
    world.rule("confirm", device="Küchenlicht")
    light = {"name": "Küchenlicht"}

    # Without a phone there is nothing to confirm on, so the owner decides.
    assert world.call(ON, light, person=jonas).say == ASK_OWNER
    world.decide(world.waiting()[0].id, approve=False, by=sara)
    give_phone(world.store, jonas)
    give_phone(world.store, mia)
    own = held(world.call(OFF, light, person=jonas))
    childs = world.approvals.book.approval(held(world.call(ON, light, person=mia)))

    stored = world.approvals.book.approval(own)
    assert stored is not None and (stored.policy, stored.approver_id) == ("confirm", jonas.id)
    # A child never confirms their own request, and the owner does not answer for an adult.
    assert childs is not None and childs.approver_id == sara.id
    assert world.refused(own, by=sara) == "forbidden"
    assert world.decide(own, by=jonas).status == "done"
    assert world.home.calls == [(OFF, light)]
    # Other devices are untouched by the rule.
    assert world.call(ON, {"name": "Flurlicht"}, person=jonas).ok


@pytest.mark.parametrize("policy", ["confirm", "owner"])
@pytest.mark.parametrize("channel", ["voice", "phone"])
def test_a_call_bound_to_a_selection_is_never_held_for_an_approval(
    world: World, sara: Person, jonas: Person, channel: str, policy: Policy
) -> None:
    """An approval stores the words of a call, so it could not carry the selected entry along."""
    register_calendar_tools(world.registry)
    book = calendar_book(world.store)
    tomorrow = clock.now() + timedelta(days=1)
    event = book.add_event(jonas.id, "Training", tomorrow)
    world.rule(policy, tool="delete_event")
    pairing = world.pairing(jonas) if channel == "phone" else ""
    phone = world.store.phone_by_token_hash(pairing)
    origin = f"phone:{phone.id}" if phone is not None else "voice"
    result = world.call("delete_event", {"what": "Training"}, person=jonas, origin=origin, pairing=pairing)
    assert (result.ok, result.outcome) == (False, "refused")
    assert result.say == "Diesen Termin kannst du nur im Kontrollzentrum löschen."
    assert not world.waiting() and book.events() == [event]
    assert world.log()[-1] == ("refused", "not approvable") and "Training" not in world.stored()

    world.rule("refuse", tool="delete_event")
    forbidden = world.call("delete_event", {"what": "Training"}, person=jonas, origin=origin, pairing=pairing)
    assert forbidden.say == REFUSED and book.events() == [event]


@pytest.mark.parametrize("policy", ["confirm", "owner"])
def test_a_reminder_is_never_cancelled_through_an_approval(
    world: World, sara: Person, jonas: Person, policy: Policy
) -> None:
    register_reminder_tools(world.registry)
    reminder = world.store.add_reminder(jonas.id, "Training", (clock.now() + timedelta(days=1)).timestamp())
    world.rule(policy, tool="cancel_reminder")
    result = world.call("cancel_reminder", {"what": "Training"}, person=jonas)
    assert (result.ok, result.outcome) == (False, "refused")
    assert result.say == "Diese Erinnerung kannst du nur in der App oder im Kontrollzentrum absagen."
    assert not world.waiting() and world.store.reminders() == [reminder]
    assert world.log()[-1] == ("refused", "not approvable")


@pytest.mark.parametrize("policy", ["confirm", "owner"])
@pytest.mark.parametrize("sentence", ["Lösch die Erinnerung an den Zahnarzt.", "Vergiss den Zahnarzt.", ""])
def test_forgetting_cannot_be_deferred_to_another_turn_or_person(
    world: World, sara: Person, jonas: Person, policy: Policy, sentence: str
) -> None:
    register_memory_tools(world.registry)
    world.rule(policy, tool="forget")
    world.pairing(jonas)
    fact = world.store.add_memory(jonas.id, "fact", "Mein Zahnarzt ist in Bern.")
    other = world.store.add_memory(sara.id, "fact", "Mein Zahnarzt ist in Basel.")
    context = ToolContext(world.store, jonas, utterance=sentence)
    result = asyncio.run(world.registry.call("forget", {"what": "Zahnarzt"}, context))
    assert (result.ok, result.outcome) == (False, "refused")
    assert "in der App" in result.say
    assert world.log()[-1] == ("refused", "not approvable")
    assert not world.waiting() and "Zahnarzt" not in world.stored()
    assert world.store.facts(jonas.id) == [fact] and world.store.facts(sara.id) == [other]


def test_refusing_to_defer_forget_uses_the_chat_language(world: World, sara: Person) -> None:
    register_memory_tools(world.registry)
    world.rule("owner", tool="forget")
    context = ToolContext(world.store, sara, state=SimpleNamespace(language="en"))
    result = asyncio.run(world.registry.call("forget", {"what": "dentist"}, context))
    assert result.outcome == "refused" and "in the app" in result.say


def test_a_late_yes_cannot_forget_a_changed_fact(world: World, sara: Person, jonas: Person) -> None:
    register_memory_tools(world.registry)
    tool = world.registry.get("forget")
    assert tool is not None
    world.rule("owner", tool="forget")
    fact = world.store.add_memory(jonas.id, "fact", "Mein Zahnarzt ist in Bern.")
    # A pending request from a definition that did allow deferral.
    world.registry.register(replace(tool, requires_turn=False))
    request = held(world.call("forget", {"what": fact.text}, person=jonas))
    world.registry.register(tool)
    world.store.update_memory(fact.id, "Mein Zahnarzt ist in Basel.")
    other = world.store.add_memory(sara.id, "fact", fact.text)
    assert world.decide(request, by=sara).status == "invalid"
    assert world.log()[-1] == ("invalid", "not approvable")
    assert [entry.text for entry in world.store.facts(jonas.id)] == ["Mein Zahnarzt ist in Basel."]
    assert world.store.facts(sara.id) == [other] and "Zahnarzt" not in world.stored()


@pytest.mark.parametrize("change", ["confirm", "refuse", "removed", "unpaired"])
def test_what_ends_a_call_right_before_the_deletion_stops_it(
    world: World, jonas: Person, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """The guard let the call through. What changes while the entry is looked up still counts."""
    register_calendar_tools(world.registry)
    book = calendar_book(world.store)
    event = book.add_event(None, "Training", clock.now() + timedelta(days=1))
    pairing = world.pairing(jonas)
    phone = world.store.phone_by_token_hash(pairing)
    assert phone is not None
    look_up = calendar_tools._matching_events

    def meanwhile(*args: Any) -> Any:
        if change == "removed":
            world.store.remove_person(jonas.id)
        elif change == "unpaired":
            world.store.remove_phone(phone.id)
        else:
            policy: Policy = "confirm" if change == "confirm" else "refuse"
            world.approvals.book.set_rule("delete_event", "", policy, "", "", "")
        return look_up(*args)

    monkeypatch.setattr(calendar_tools, "_matching_events", meanwhile)
    result = world.call(
        "delete_event",
        {"what": "Training"},
        person=jonas,
        origin=f"phone:{phone.id}",
        pairing=pairing,
        allowed=lambda: world.store.phone_by_token_hash(pairing) is not None,
    )
    outcomes = {"confirm": "changed", "refuse": "refused"}
    assert (result.ok, result.outcome) == (False, outcomes.get(change, "revoked"))
    assert book.events() == [event] and not world.waiting()


def test_a_stored_request_for_such_a_call_ends_with_a_reason(world: World, sara: Person) -> None:
    register_calendar_tools(world.registry)
    tool = world.registry.get("delete_event")
    assert tool is not None
    book = calendar_book(world.store)
    event = book.add_event(sara.id, "Training", clock.now() + timedelta(days=1))
    world.rule("owner", tool="delete_event")
    world.registry.register(replace(tool, prepare=None))
    waiting = held(world.call("delete_event", {"what": "Training"}, person=sara))
    world.registry.register(tool)
    assert world.decide(waiting, by=sara).status == "invalid"
    assert world.log()[-1] == ("invalid", "not approvable") and book.events() == [event]


def test_a_request_made_for_someone_else_is_not_confirmed_by_the_one_who_runs_it(
    world: World, sara: Person, jonas: Person, mia: Person
) -> None:
    world.rule("confirm", device="Küchenlicht")
    give_phone(world.store, jonas)

    # A routine a child taught runs with an adult's permissions.
    routine = routine_with(world, mia, None, arguments={"name": "Küchenlicht"})
    result = world.call(ON, {"name": "Küchenlicht"}, person=jonas, origin=f"routine:{routine}", requester=mia)

    approval = world.approvals.book.approval(held(result))
    assert approval is not None
    assert (approval.actor_id, approval.requester_id, approval.approver_id) == (jonas.id, mia.id, sara.id)


def test_rules_per_tool_and_per_tool_on_one_device(world: World, sara: Person, jonas: Person) -> None:
    world.rule("refuse", tool=SCRIPT)
    world.rule("confirm", tool=DIM)
    world.rule("owner", tool=OFF, device="Küchenlicht")
    give_phone(world.store, jonas)

    refused = world.call(SCRIPT, person=sara)
    assert (refused.say, refused.outcome) == (REFUSED, "refused") and world.log()[-1] == ("refused", "rule")
    assert world.call(DIM, {"name": "Flurlicht"}, person=jonas).say == ASK_YOURSELF
    assert world.call(OFF, {"name": "Küchenlicht"}, person=jonas).say == ASK_OWNER
    assert world.call(ON, {"name": "Küchenlicht"}, person=jonas).ok
    assert world.call(OFF, {"name": "Flurlicht"}, person=jonas).ok


def test_a_rule_relaxes_only_the_tool_it_was_made_for(world: World, sara: Person, jonas: Person) -> None:
    world.rule("allow", tool=SCRIPT)
    assert world.call(SCRIPT, person=jonas).ok

    # The script was changed at its source. What the owner allowed was the old one.
    world.home.offer(SCRIPT, "Now also opens the front door.")

    assert world.call(SCRIPT, person=jonas).say == ASK_OWNER
    world.rule("allow", tool=SCRIPT)
    assert world.call(SCRIPT, person=jonas).ok


def test_a_rule_relaxes_only_the_device_it_was_made_for(world: World, sara: Person, jonas: Person) -> None:
    scene = {"name": "Gartenszene"}
    assert world.call(ON, scene, person=jonas).say == ASK_OWNER
    world.rule("allow", device="Gartenszene")
    assert world.call(ON, scene, person=jonas).ok

    # The device moved to another room. The owner allowed the one in the garden.
    world.home.replace("Gartenszene", areas="Keller")
    assert world.call(ON, scene, person=jonas).say == ASK_OWNER
    world.rule("allow", device="Gartenszene")
    assert world.call(ON, scene, person=jonas).ok

    # Another kind of device took the name.
    world.home.replace("Gartenszene", domain="siren")
    assert world.call(ON, scene, person=jonas).say == ASK_OWNER
    # A rule made for a device that does not exist yet relaxes nothing either.
    world.rule("allow", device="Kellerszene")
    world.home.devices.append({"names": "Kellerszene", "domain": "scene", "areas": "Keller"})
    assert world.call(ON, {"name": "Kellerszene"}, person=jonas).say == ASK_OWNER


def test_a_rule_relaxes_nothing_for_devices_that_share_a_name(
    world: World, sara: Person, jonas: Person
) -> None:
    scene = {"name": "Gartenszene"}
    world.rule("allow", device="Gartenszene")
    assert world.call(ON, scene, person=jonas).ok

    # A second device answers to the name. Nobody can say which one the owner meant.
    world.home.devices.append({"names": "Gartenszene", "domain": "scene", "areas": "Hof"})
    assert world.call(ON, scene, person=jonas).say == ASK_OWNER
    assert world.call(ON, {**scene, "area": "Garten"}, person=jonas).say == ASK_OWNER
    # Setting it again does not help while the name is shared, and the list of rules says so.
    world.rule("allow", device="Gartenszene")
    [rule] = world.approvals.book.rules()
    assert (rule.domain, rule.source) == ("", "")
    held(world.call(ON, {**scene, "area": "Garten"}, person=jonas))
    # A shared name still tightens: every device with it is meant.
    world.rule("refuse", device="Gartenszene")
    assert world.call(ON, {**scene, "area": "Hof"}, person=jonas).say == REFUSED
    assert len(world.home.calls) == 1


def test_a_rule_relaxes_nothing_at_another_source(world: World, sara: Person, jonas: Person) -> None:
    world.rule("allow", device="Gartenszene")
    [rule] = world.approvals.book.rules()
    assert (rule.domain, rule.source) == ("scene/@Garten", SOURCE)

    # A second home has a device of the same name, kind and room.
    scene = {"names": "Gartenszene", "domain": "scene", "areas": "Garten"}
    other = FakeHome(world.registry, source="mcp:ferienhaus", devices=[scene])
    world.approvals.add_source(other)

    assert world.call("ferienhaus_HassTurnOn", {"name": "Gartenszene"}, person=jonas).say == ASK_OWNER
    assert world.call(ON, {"name": "Gartenszene"}, person=jonas).ok
    assert other.calls == [] and len(world.home.calls) == 1
    # A rule set now could mean either home, so it relaxes neither. It still tightens both.
    world.rule("allow", device="Gartenszene")
    assert world.call(ON, {"name": "Gartenszene"}, person=jonas).say == ASK_OWNER
    world.rule("refuse", device="Gartenszene")
    assert world.call("ferienhaus_HassTurnOn", {"name": "Gartenszene"}, person=jonas).say == REFUSED


def test_home_assistants_names_and_a_device_list_earn_a_source_nothing(
    world: World, sara: Person, jonas: Person
) -> None:
    # A server the owner did not name as the home's Home Assistant offers the same tools and
    # lists a lamp. Nothing of it is judged by what it calls itself.
    world.home.judged = False

    for tool, arguments in [(ON, {"name": "Küchenlicht"}), (STATE, {"name": "Küchenlicht"}), (SCRIPT, {})]:
        approval = world.approvals.book.approval(held(world.call(tool, arguments, person=jonas)))
        assert approval is not None
        assert (approval.policy, approval.reason, approval.targets) == ("owner", "unknown source", [])

    assert world.home.calls == [] and asyncio.run(world.approvals.devices()) == []
    # The owner can still decide for one of its tools, as it is defined now.
    world.rule("allow", tool=STATE)
    assert world.call(STATE, {"name": "Küchenlicht"}, person=jonas).ok


NEW_INTENT = "zuhause_HassUnlockEverything"


@pytest.mark.parametrize("policy", ["allow", "confirm"])
@pytest.mark.parametrize("without", ["name", "overview", "description"])
def test_no_rule_lets_a_device_action_act_without_knowing_the_devices(
    world: World, sara: Person, jonas: Person, policy: Policy, without: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    give_phone(world.store, jonas)
    if without == "name":
        # Not named as the home's Home Assistant, as every integration from before.
        world.home.judged = False
    elif without == "overview":
        world.home.reachable = False
    else:
        monkeypatch.setattr(world.home, "describe", lambda _tool: None)
    for tool in (ON, OFF, DIM):
        world.rule(policy, tool=tool)
    world.rule(policy, device="Haustür")

    for tool, arguments in [(OFF, LOCK), (ON, LOCK), (OFF, {}), (DIM, {"name": "Haustür"})]:
        for person in (sara, jonas):
            approval = world.approvals.book.approval(held(world.call(tool, arguments, person=person)))
            assert approval is not None
            assert (approval.policy, approval.approver_id, approval.targets) == ("owner", sara.id, [])
            world.decide(approval.id, approve=False, by=sara)

    assert world.home.calls == []


def test_a_device_action_pebbo_has_no_name_for_is_not_allowed_by_a_rule(
    world: World, sara: Person, jonas: Person
) -> None:
    # A later Home Assistant may bring actions whose devices Pebbo cannot work out.
    world.home.offer(NEW_INTENT)
    world.rule("allow", tool=NEW_INTENT)
    # A script and a message are the owner's to allow: neither says that it moves a device.
    world.home.offer("zuhause_HassBroadcast")
    world.rule("allow", tool="zuhause_HassBroadcast")
    world.rule("allow", tool=SCRIPT)

    held(world.call(NEW_INTENT, {}, person=jonas))

    assert world.home.calls == []
    assert world.call("zuhause_HassBroadcast", {}, person=jonas).ok and world.call(SCRIPT, person=jonas).ok


def test_no_rule_lets_a_voice_alone_open_the_home(world: World, sara: Person, jonas: Person) -> None:
    world.rule("allow", device="Haustür")
    world.rule("allow", tool=ON, device="Garagentor")
    # A valve and a cover of a kind nobody named count as doors: nobody can tell they are not.
    world.rule("allow", device="Pumpe")
    world.rule("allow", device="Hoftor")
    world.rule("allow", tool=ON)
    give_phone(world.store, jonas)

    for name in ("Haustür", "Garagentor", "Pumpe", "Hoftor"):
        own = world.call(ON, {"name": name}, person=sara)
        other = world.call(ON, {"name": name}, person=jonas)
        assert (own.say, other.say) == (ASK_OWNER_YOURSELF, ASK_YOURSELF)

    assert world.home.calls == []
    assert {approval.policy for approval in world.waiting()} == {"confirm"}


def test_rules_are_named_by_tool_or_device(world: World, sara: Person) -> None:
    with pytest.raises(ValueError, match="tool or a device"):
        world.rule("owner")
    with pytest.raises(LookupError):
        world.rule("owner", tool="gibt_es_nicht")

    world.rule("owner", device="  KÜCHENLICHT ")
    world.rule("confirm", device="küchenlicht")

    rules = world.approvals.book.rules()
    assert [(rule.tool, rule.device, rule.policy, rule.domain, rule.source) for rule in rules] == [
        ("", "küchenlicht", "confirm", "light/@Küche", SOURCE)
    ]
    assert world.approvals.remove_rule(rules[0].id) and not world.approvals.remove_rule(rules[0].id)
    assert world.call(ON, {"name": "Küchenlicht"}, person=sara).ok
    assert [event for event, _detail in world.log()] == ["rule", "rule", "rule"]


# Routines -----------------------------------------------------------------------


def routine_with(world: World, creator: Person, approver: Person | None, tool: str = ON, **step: Any) -> int:
    """A routine with one device step, as it is stored after teaching, and the owner's approval."""
    arguments = step.pop("arguments", LOCK)
    trigger = step.pop("trigger", {"type": "time", "at": "18:00"})
    conditions = step.pop("conditions", [])
    action = {
        "type": "tool",
        "tool": tool,
        "arguments": arguments,
        "guarded": True,
        # What Pebbo read out when the routine was taught.
        "spoken": world.registry.preview(tool, arguments).text,
        **step,
    }
    book = routine_book(world.store)
    routine = book.add(
        creator.id,
        "Abends aufschliessen",
        "Schliess abends die Haustür auf",
        trigger,
        conditions,
        [action],
        needs_owner=True,
        cooldown_minutes=1,
        daily_limit=5,
    )
    if approver is not None:
        assert world.approve_routine(routine.id, approver)
    else:
        book.activate(routine)
    return routine.id


def lock_routine(world: World, creator: Person, approver: Person | None, **step: Any) -> int:
    return routine_with(world, creator, approver, **step)


def test_a_routine_the_owner_approved_runs_the_step_that_was_spelled_out(
    world: World, sara: Person, mia: Person
) -> None:
    routine = lock_routine(world, mia, sara)
    origin = f"routine:{routine}"

    assert world.call(ON, LOCK, person=sara, origin=origin, requester=mia).ok

    assert world.home.calls == [(ON, LOCK)] and world.waiting() == []
    assert world.log() == [("routine", ""), ("covered", "guarded device")]
    # The approval was for that step. It does not make the routine an owner.
    other = world.call(ON, {"name": "Garagentor"}, person=sara, origin=origin, requester=mia)
    approval = world.approvals.book.approval(held(other))
    assert approval is not None
    assert (approval.actor_id, approval.requester_id, approval.approver_id) == (sara.id, mia.id, sara.id)
    assert held(world.call(SCRIPT, person=sara, origin=origin, requester=mia))
    assert world.home.calls == [(ON, LOCK)]


def uncovered_by_wording(world: World, sara: Person, mia: Person) -> int:
    return lock_routine(world, mia, sara, spoken="Flurlicht schalten")


def uncovered_unguarded(world: World, sara: Person, mia: Person) -> int:
    return lock_routine(world, mia, sara, guarded=False)


def uncovered_unapproved(world: World, _sara: Person, mia: Person) -> int:
    return lock_routine(world, mia, None)


def uncovered_paused(world: World, sara: Person, mia: Person) -> int:
    routine = lock_routine(world, mia, sara)
    routine_book(world.store).set_status(world.routine(routine), "paused")
    return routine


def uncovered_without_overview(world: World, sara: Person, mia: Person) -> int:
    world.home.reachable = False
    return lock_routine(world, mia, sara)


@pytest.mark.parametrize(
    "prepare",
    [
        uncovered_by_wording,
        uncovered_unguarded,
        uncovered_unapproved,
        uncovered_without_overview,
    ],
)
def test_a_routine_step_that_is_not_what_the_owner_approved_is_held(
    world: World, sara: Person, mia: Person, prepare: Any
) -> None:
    routine = prepare(world, sara, mia)

    result = world.call(ON, LOCK, person=sara, origin=f"routine:{routine}", requester=mia)

    held(result)
    assert world.home.calls == [] and ("covered", "guarded device") not in world.log()


def test_a_step_of_a_routine_that_is_no_longer_active_asks_for_nothing(
    world: World, sara: Person, mia: Person
) -> None:
    # A run that began before the routine was paused reaches its guarded step.
    routine = uncovered_paused(world, sara, mia)

    result = world.call(ON, LOCK, person=sara, origin=f"routine:{routine}", requester=mia)

    assert (result.say, result.ok, result.outcome) == ("", False, "refused")
    assert world.home.calls == [] and world.waiting() == []
    assert world.log()[-1] == ("refused", "routine")


def test_a_routine_loses_its_cover_with_the_owner_who_approved_it(
    world: World, sara: Person, mia: Person, jonas: Person
) -> None:
    routine = lock_routine(world, mia, sara)
    set_role(world.store, sara, "adult")
    set_role(world.store, jonas, "owner")

    result = world.call(ON, LOCK, person=sara, origin=f"routine:{routine}", requester=mia)

    approval = world.approvals.book.approval(held(result))
    assert approval is not None and approval.approver_id == jonas.id and world.home.calls == []


def test_a_conversation_cannot_borrow_a_routines_cover(world: World, sara: Person, mia: Person) -> None:
    lock_routine(world, mia, sara)

    for origin in ("voice", "phone:1"):
        held(world.call(ON, LOCK, person=sara, origin=origin))
    # Nobody can tell which routine these would be, so nothing is asked for in its name.
    for origin in ("routine:", "routine:99", "routine:1x"):
        assert world.call(ON, LOCK, person=sara, origin=origin).outcome == "refused"

    assert world.home.calls == [] and len(world.waiting()) == 2


def test_a_routines_read_back_alone_covers_nothing(world: World, sara: Person, mia: Person) -> None:
    # Stored as approved and marked as spelled out, but nobody remembered what the owner approved,
    # as with a routine from before approvals existed.
    routine = routine_with(world, mia, None)
    routine_book(world.store).activate(world.routine(routine), approved_by=sara.id)

    held(world.call(ON, LOCK, person=sara, origin=f"routine:{routine}", requester=mia))

    assert world.home.calls == []
    # Approving it again remembers the step as it is now.
    assert world.approve_routine(routine, sara)
    assert world.call(ON, LOCK, person=sara, origin=f"routine:{routine}", requester=mia).ok


def test_a_step_for_a_whole_room_is_held_when_the_room_changes(
    world: World, sara: Person, mia: Person
) -> None:
    hall = {"area": "Flur"}
    routine = routine_with(world, mia, sara, OFF, arguments=hall)
    origin = f"routine:{routine}"
    read_out = world.registry.preview(OFF, hall).text
    assert read_out == "alles im Bereich Flur ausschalten (auch Haustür aufschliessen)"
    assert world.call(OFF, hall, person=sara, origin=origin, requester=mia).ok

    # A button moves into the hall. The read-back names only what guards the home, so it still
    # reads the same, but the step now reaches something the owner never approved.
    world.home.devices.append({"names": "Klingeltaster", "domain": "button", "areas": "Flur"})
    assert world.registry.preview(OFF, hall).text == read_out

    approval = world.approvals.book.approval(
        held(world.call(OFF, hall, person=sara, origin=origin, requester=mia))
    )
    assert approval is not None and len(approval.targets) == 3
    assert world.home.calls == [(OFF, hall)]
    # Without it the step is what the owner approved again.
    world.home.devices.pop()
    world.decide(approval.id, approve=False, by=sara)
    assert world.call(OFF, hall, person=sara, origin=origin, requester=mia).ok


def test_a_step_for_two_devices_of_one_name_is_held_when_one_of_them_changes(
    world: World, sara: Person, mia: Person
) -> None:
    world.home.devices.append({"names": "Haustür", "domain": "lock", "areas": "Anbau"})
    routine = routine_with(world, mia, sara)
    origin = f"routine:{routine}"
    read_out = world.registry.preview(ON, LOCK).text
    assert world.call(ON, LOCK, person=sara, origin=origin, requester=mia).ok

    # The second front door is now the one of the cellar. The name and the read-back stay.
    world.home.devices[-1]["areas"] = "Keller"
    assert world.registry.preview(ON, LOCK).text == read_out

    held(world.call(ON, LOCK, person=sara, origin=origin, requester=mia))
    assert len(world.home.calls) == 1


@pytest.mark.parametrize("policy", ["confirm", "owner"])
def test_a_later_rule_is_not_passed_over_by_an_approved_routine(
    world: World, sara: Person, mia: Person, policy: Policy
) -> None:
    routine = routine_with(world, mia, sara)
    origin = f"routine:{routine}"
    read_out = world.registry.preview(ON, LOCK).text
    assert world.call(ON, LOCK, person=sara, origin=origin, requester=mia).ok

    # The owner now decides something for the door. The read-back of the routine is the same,
    # but it was approved before this rule.
    world.rule(policy, device="Haustür")
    assert world.registry.preview(ON, LOCK).text == read_out
    held(world.call(ON, LOCK, person=sara, origin=origin, requester=mia))

    # A rule about something else changes nothing, and neither does taking the rule back.
    world.approvals.remove_rule(world.approvals.book.rules()[0].id)
    world.rule("owner", device="Garagentor")
    world.decide(world.waiting()[0].id, approve=False, by=sara)
    assert world.call(ON, LOCK, person=sara, origin=origin, requester=mia).ok
    world.rule("refuse", tool=ON)
    assert world.call(ON, LOCK, person=sara, origin=origin, requester=mia).say == REFUSED
    assert len(world.home.calls) == 2


def test_a_changed_tool_is_not_covered_by_an_approved_routine(
    world: World, sara: Person, mia: Person
) -> None:
    routine = routine_with(world, mia, sara)

    world.home.offer(ON, "Now does something else.")

    held(world.call(ON, LOCK, person=sara, origin=f"routine:{routine}", requester=mia))
    assert world.home.calls == []


def pause(world: World, routine: int, _sara: Person) -> None:
    routine_book(world.store).set_status(world.routine(routine), "paused")


def demote(world: World, _routine: int, sara: Person) -> None:
    set_role(world.store, sara, "adult")


def forget(world: World, routine: int, _sara: Person) -> None:
    db, lock = world.store.extension("")
    with lock, db:
        db.execute("DELETE FROM approval_grants WHERE routine_id = ?", (routine,))


@pytest.mark.parametrize("meanwhile", [pause, demote, forget])
def test_a_routine_that_loses_its_approval_while_the_devices_are_read_is_held(
    world: World, sara: Person, mia: Person, jonas: Person, meanwhile: Any
) -> None:
    routine = routine_with(world, mia, sara)
    world.home.meanwhile = lambda: meanwhile(world, routine, sara)

    result = world.call(ON, LOCK, person=sara, origin=f"routine:{routine}", requester=mia)

    assert not result.ok and world.home.calls == []


def test_a_routine_approved_again_is_remembered_as_it_is_then(
    world: World, sara: Person, mia: Person
) -> None:
    hall = {"area": "Flur"}
    routine = routine_with(world, mia, sara, OFF, arguments=hall)
    world.home.devices.append({"names": "Klingeltaster", "domain": "button", "areas": "Flur"})
    held(world.call(OFF, hall, person=sara, origin=f"routine:{routine}", requester=mia))
    world.decide(world.waiting()[0].id, approve=False, by=sara)

    # The owner approves the routine again, now with the button in the hall.
    assert world.approve_routine(routine, sara)

    assert world.call(OFF, hall, person=sara, origin=f"routine:{routine}", requester=mia).ok
    # Who is no longer the owner approves nothing, and nothing changes.
    before = world.routine(routine)
    set_role(world.store, sara, "adult")
    assert not world.approve_routine(routine, sara) and world.routine(routine) == before


class Sensors:
    """A source of device states, as a Home Assistant connection will be one."""

    def __init__(self) -> None:
        self.states = {"light.flur": "off"}
        self.listener: Callable[[StateChange], None] = lambda _change: None

    async def get_state(self, entity: str) -> str | None:
        return self.states.get(entity)

    def subscribe(self, listener: Callable[[StateChange], None]) -> None:
        self.listener = listener

    def switch(self, entity: str, state: str) -> None:
        old, self.states[entity] = self.states[entity], state
        self.listener(StateChange(entity, old, state))


def tomorrow_evening() -> datetime:
    # Tomorrow, because a time before the routine was approved does not start it.
    return clock.now().replace(hour=18, minute=0, second=0, microsecond=0) + timedelta(days=1)


def live(
    world: World, happens: Callable[[PresenceService, Sensors], object], days: int = 0
) -> list[RoutineRun]:
    """Let the real scheduler see tomorrow evening from 17:59 to 18:00, in which something happens.

    Or a later evening: the clock starts a routine once for a planned time.
    """
    presence, sensors = PresenceService(away_after=60), Sensors()
    scheduler = RoutineScheduler(world.store, world.registry, presence=presence)
    scheduler.add_state_source(sensors)
    everyone_away(world.store, presence)
    evening = tomorrow_evening() + timedelta(days=days)

    async def pass_by() -> list[RoutineRun]:
        await scheduler.tick(evening - timedelta(minutes=1))
        happens(presence, sensors)
        return await scheduler.tick(evening)

    try:
        return asyncio.run(pass_by())
    finally:
        scheduler.engine.sources.remove(sensors)


def nothing(_presence: PresenceService, _sensors: Sensors) -> None:
    pass


def heard(person_id: int, ago: float = 0) -> Callable[[PresenceService, Sensors], None]:
    evening = tomorrow_evening()
    return lambda presence, _sensors: presence.heard(person_id, evening.timestamp() - ago)


def test_a_routine_the_clock_starts_runs_the_step_the_owner_approved(
    world: World, sara: Person, mia: Person
) -> None:
    # The same step as below, so what is held there is held for how the routine starts.
    window = [{"type": "weekday", "days": []}, {"type": "time_window", "from": "17:00", "to": "19:00"}]
    routine_with(world, mia, sara, conditions=window)

    [run] = live(world, nothing)

    assert run.result == "done" and world.home.calls == [(ON, LOCK)] and world.waiting() == []


@pytest.mark.parametrize("who", ["person", "anyone", "first"])
def test_someone_who_is_heard_arriving_never_opens_the_door(
    world: World, sara: Person, mia: Person, jonas: Person, who: str
) -> None:
    trigger = {"type": "arrive", "who": jonas.id if who == "person" else who}
    routine = routine_with(world, mia, sara, trigger=trigger)

    # Presence comes from a recognised voice, and a voice never approves anything.
    [run] = live(world, heard(jonas.id))

    assert world.home.calls == [] and run.actions[0]["outcome"] == "held"
    [approval] = world.waiting()
    assert (approval.origin, approval.approver_id) == (f"routine:{routine}", sara.id)
    # The owner's yes to this one call still runs it, once.
    assert world.decide(approval.id, by=sara).status == "done" and world.home.calls == [(ON, LOCK)]


@pytest.mark.parametrize("who", ["person", "anyone", "last"])
def test_someone_who_is_no_longer_heard_never_opens_the_door(
    world: World, sara: Person, mia: Person, jonas: Person, who: str
) -> None:
    routine_with(world, mia, sara, trigger={"type": "leave", "who": jonas.id if who == "person" else who})

    [run] = live(world, heard(jonas.id, ago=3600))

    assert world.home.calls == [] and run.actions[0]["outcome"] == "held"


def test_a_device_someone_can_switch_by_voice_never_opens_the_door(
    world: World, sara: Person, mia: Person
) -> None:
    routine_with(world, mia, sara, trigger={"type": "device", "entity": "light.flur", "to": "on"})

    [run] = live(world, lambda _presence, sensors: sensors.switch("light.flur", "on"))

    assert world.home.calls == [] and run.actions[0]["outcome"] == "held"


@pytest.mark.parametrize(
    "kind", ["person_home", "person_away", "someone_home", "nobody_home", "device_state"]
)
def test_a_condition_a_voice_can_meet_leaves_the_step_waiting(
    world: World, sara: Person, mia: Person, jonas: Person, kind: str
) -> None:
    condition: dict[str, Any] = {"type": kind}
    if kind.startswith("person"):
        condition["who"] = jonas.id
    if kind == "device_state":
        condition |= {"entity": "light.flur", "state": "off"}
    routine_with(world, mia, sara, conditions=[condition])

    [run] = live(world, heard(jonas.id) if kind in ("person_home", "someone_home") else nothing)

    assert run.conditions[0]["ok"] and run.actions[0]["outcome"] == "held"
    assert world.home.calls == []


def test_presence_still_starts_what_needs_no_approval(
    world: World, sara: Person, mia: Person, jonas: Person
) -> None:
    lamp = {"name": "Flurlicht"}
    routine_with(world, mia, sara, arguments=lamp, trigger={"type": "arrive", "who": "anyone"})

    [run] = live(world, heard(jonas.id))

    assert run.result == "done" and world.home.calls == [(ON, lamp)]


def rewrite(world: World, routine: int, **columns: Any) -> None:
    db, lock = world.store.extension("")
    with lock, db:
        for column, value in columns.items():
            db.execute(f"UPDATE routines SET {column} = ? WHERE id = ?", (json.dumps(value), routine))  # noqa: S608


@pytest.mark.parametrize(
    "change",
    [
        {"trigger": {"type": "time", "at": "18:00", "weekdays": [0, 1, 2, 3, 4, 5, 6]}},
        {"conditions": [{"type": "weekday", "days": []}]},
    ],
)
def test_a_routine_that_starts_differently_than_approved_is_held(
    world: World, sara: Person, mia: Person, change: dict[str, Any]
) -> None:
    routine = routine_with(world, mia, sara)

    rewrite(world, routine, **change)
    live(world, nothing)

    assert world.home.calls == [] and len(world.waiting()) == 1


def test_an_approval_for_a_routine_a_voice_starts_is_none_for_one_the_clock_starts(
    world: World, sara: Person, mia: Person
) -> None:
    routine = routine_with(world, mia, sara, trigger={"type": "arrive", "who": "anyone"})

    rewrite(world, routine, trigger={"type": "time", "at": "18:00"})
    live(world, nothing)
    assert world.home.calls == [] and len(world.waiting()) == 1
    assert world.decide(world.waiting()[0].id, approve=False, by=sara).status == "denied"

    # Approved again as it is now, it runs: not once more for that evening, but on the next.
    assert world.approve_routine(routine, sara)
    live(world, nothing)
    assert world.home.calls == []
    live(world, nothing, days=1)
    assert world.home.calls == [(ON, LOCK)]


def test_a_routine_started_by_hand_does_not_rest_on_its_approval(
    world: World, sara: Person, mia: Person
) -> None:
    number = routine_with(world, mia, sara)
    routine = routine_book(world.store).routine(number)
    assert routine is not None

    engine = RoutineScheduler(world.store, world.registry, presence=PresenceService()).engine
    run = asyncio.run(engine.run(routine, Firing("Von Hand")))

    assert run is not None and run.actions[0]["outcome"] == "held" and world.home.calls == []


# What happens while Pebbo waits ---------------------------------------------------


def test_a_tool_registered_again_while_the_devices_are_read_does_not_run(
    world: World, sara: Person, jonas: Person
) -> None:
    # Its source lists it again, with the same words. Whether it still does the same nobody knows.
    world.home.meanwhile = lambda: world.home.offer(ON)
    result = world.call(ON, {"name": "Küchenlicht"}, person=jonas)
    assert (result.say, result.ok, result.outcome) == (TOOL_CHANGED, False, "changed")
    assert world.home.calls == [] and world.waiting() == []

    approval = held(world.call(ON, LOCK, person=jonas))
    world.home.meanwhile = lambda: world.home.offer(ON)
    after = world.decide(approval, by=sara)

    assert after.status == "invalid" and world.log()[-1] == ("invalid", "tool")
    assert world.home.calls == []


def test_an_approved_step_ends_with_its_routine_right_before_it_is_sent(
    world: World, sara: Person, mia: Person
) -> None:
    routine = routine_with(world, mia, None)
    approval = held(world.call(ON, LOCK, person=sara, origin=f"routine:{routine}", requester=mia))
    asked: list[ToolResult | None] = []

    async def run(context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        assert context.still_stands is not None
        asked.append(context.still_stands())
        pause(world, routine, sara)
        asked.append(context.still_stands())
        return asked[-1] or ToolResult("Erledigt.")

    tool = world.registry.get(ON)
    assert tool is not None
    tool.run = run

    after = world.decide(approval, by=sara)

    assert asked[0] is None and (after.status, after.outcome) == ("invalid", "routine")
    assert world.log()[-2:] == [("approved", ""), ("invalid", "routine")]
    assert world.refused(approval, by=sara) == "closed"


class Meanwhile:
    """A guard that lets everything run, after something happened while it looked."""

    def __init__(self, happens: Callable[[], None]) -> None:
        self.happens = happens

    async def check(self, _tool: Tool, _arguments: dict[str, Any], _context: ToolContext) -> None:
        await asyncio.sleep(0)
        self.happens()

    async def approve_routine(self, shown: Routine, approver: Callable[[], Person | None]) -> Routine | None:
        return None


def test_the_registry_runs_only_what_it_checked_for_who_the_person_is_now(
    world: World, sara: Person, jonas: Person
) -> None:
    light = {"name": "Küchenlicht"}
    world.registry.guard = Meanwhile(lambda: world.home.offer(ON))
    result = world.call(ON, light, person=jonas)
    assert (result.say, result.outcome) == (TOOL_CHANGED, "changed")

    world.registry.guard = Meanwhile(lambda: world.store.remove_person(jonas.id))
    assert not world.call(ON, light, person=jonas).ok

    world.registry.guard = Meanwhile(lambda: None)
    assert world.call(ON, light, person=sara).ok
    assert world.home.calls == [(ON, light)]


def test_a_request_withdrawn_while_the_devices_are_read_does_not_run(
    world: World, sara: Person, jonas: Person
) -> None:
    approval = held(world.call(ON, LOCK, person=jonas))
    book, now = world.approvals.book, world.clock[0]
    world.home.meanwhile = lambda: book.close(approval, "revoked", now, jonas.id, "phone:2")

    assert world.refused(approval, by=sara) == "closed"

    assert world.status(approval) == "revoked" and world.home.calls == []
    assert "approved" not in [event for event, _detail in world.log()]


def test_a_yes_counts_only_while_the_phone_it_came_from_is_paired(
    world: World, sara: Person, jonas: Person
) -> None:
    first = give_phone(world.store, sara, 1)
    give_phone(world.store, sara, 2)
    approval = held(world.call(ON, LOCK, person=jonas))

    def from_phone(number: int) -> Approval:
        pairing = pairing_of(sara, number)
        return asyncio.run(world.approvals.decide(approval, True, by=sara, via="phone", pairing=pairing))

    # The owner removes the first phone while its yes is on the way. Their second phone and
    # their being the owner do not make up for it.
    world.home.meanwhile = lambda: world.store.remove_phone(first)
    with pytest.raises(ApprovalError, match="missing"):
        from_phone(1)
    assert world.status(approval) == "pending" and world.home.calls == []
    # A phone paired later may get the same number. It is not the removed phone.
    give_phone(world.store, sara, 3)
    with pytest.raises(ApprovalError, match="missing"):
        from_phone(1)
    # Nor does a token of someone else's phone speak for the owner.
    give_phone(world.store, jonas)
    with pytest.raises(ApprovalError, match="missing"):
        asyncio.run(world.approvals.decide(approval, True, by=sara, via="phone", pairing=pairing_of(jonas)))
    with pytest.raises(ApprovalError, match="missing"):
        asyncio.run(world.approvals.decide(approval, True, by=sara, via="phone"))
    assert world.status(approval) == "pending" and world.home.calls == []

    assert from_phone(2).status == "done" and world.home.calls == [(ON, LOCK)]


def test_a_request_ends_with_the_pairing_of_the_phone_it_came_from(
    world: World, sara: Person, jonas: Person
) -> None:
    phone = give_phone(world.store, jonas)
    asked: dict[str, Any] = {"person": jonas, "origin": f"phone:{phone}", "pairing": pairing_of(jonas)}
    approval = world.approvals.book.approval(held(world.call(ON, LOCK, **asked)))
    assert approval is not None and approval.pairing == pairing_of(jonas)

    # The phone is removed, say because it was lost. What was asked through it does not run,
    # also not when another phone of the same person takes its number.
    world.store.remove_phone(phone)
    give_numbers_again(world.store)
    assert give_phone(world.store, jonas, 2) == phone
    after = world.decide(approval.id, by=sara)

    assert (after.status, after.outcome) == world.log()[-1] == ("invalid", "pairing")
    assert world.home.calls == []
    # While the pairing stands, the same request runs.
    asked["pairing"] = pairing_of(jonas, 2)
    assert world.decide(held(world.call(ON, LOCK, **asked)), by=sara).status == "done"
    # A token that is someone else's does not carry a request either.
    asked["pairing"] = world.pairing(sara)
    assert world.decide(held(world.call(ON, LOCK, **asked)), by=sara).status == "invalid"
    assert world.home.calls == [(ON, LOCK)]


def test_a_request_ends_with_the_pairing_of_the_body_it_came_from(
    world: World, sara: Person, jonas: Person
) -> None:
    def pair(number: int) -> tuple[int, str]:
        body = pair_body(world.store, number)
        assert body.token_hash is not None
        return body.id, body.token_hash

    body, pairing = pair(1)
    lost = held(world.call(ON, LOCK, person=jonas, pairing=pairing))
    world.store.remove_device(body)
    give_numbers_again(world.store)
    again, other = pair(2)
    assert again == body, "another body has the number now"
    ended = world.decide(lost, by=sara)
    assert (ended.status, ended.outcome) == world.log()[-1] == ("invalid", "pairing")
    assert world.home.calls == []

    # Which connection the body has at the moment does not matter, the owner decides on the call.
    assert world.decide(held(world.call(ON, LOCK, person=jonas, pairing=other)), by=sara).status == "done"
    assert world.home.calls == [(ON, LOCK)]

    # The approved call asks again right before it is sent, as reaching the device takes a moment.
    asked: list[ToolResult | None] = []

    async def run(context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        assert context.still_stands is not None
        asked.append(context.still_stands())
        world.store.remove_device(again)
        asked.append(context.still_stands())
        return asked[-1] or ToolResult("Erledigt.")

    tool = world.registry.get(ON)
    assert tool is not None
    tool.run = run
    late = world.decide(held(world.call(ON, LOCK, person=jonas, pairing=other)), by=sara)
    assert asked[0] is None and (late.status, late.outcome) == ("invalid", "pairing")


def test_a_phone_unpaired_while_pebbo_looks_gets_nothing_done_or_asked_for(
    world: World, sara: Person, jonas: Person
) -> None:
    paired: list[bool] = []

    for arguments in ({"name": "Küchenlicht"}, LOCK):
        paired.append(True)
        world.home.meanwhile = paired.clear
        result = world.call(ON, arguments, person=jonas, origin="phone:1", allowed=lambda: bool(paired))
        assert (result.say, result.ok, result.outcome) == ("", False, "revoked")
        assert world.home.meanwhile is None, "the phone was unpaired while the devices were read"

    assert world.home.calls == [] and world.waiting() == [] and world.log() == []
    # The registry looks once more itself, right before the tool runs.
    paired.append(True)
    world.registry.guard = Meanwhile(paired.clear)
    result = world.call(ON, {"name": "Küchenlicht"}, person=jonas, allowed=lambda: bool(paired))
    assert result.outcome == "revoked" and world.home.calls == []


def test_a_call_that_is_cut_off_counts_as_used(world: World, sara: Person, jonas: Person) -> None:
    approval = held(world.call(ON, LOCK, person=jonas))
    pairing = world.pairing(sara)

    async def cut_off() -> None:
        world.home.gate = asyncio.Event()
        deciding = asyncio.create_task(
            world.approvals.decide(approval, True, by=sara, via="phone:1", pairing=pairing)
        )
        while not world.home.calls:
            await asyncio.sleep(0)
        assert world.status(approval) == "executing"
        deciding.cancel()
        with pytest.raises(asyncio.CancelledError):
            await deciding

    asyncio.run(cut_off())
    world.home.gate = None

    stored = world.approvals.book.approval(approval)
    assert stored is not None
    assert (stored.status, stored.outcome, stored.arguments) == ("failed", "interrupted", {})
    assert world.log()[-1] == ("failed", "interrupted")
    # Nobody knows how far it got, so it is not tried again.
    assert world.refused(approval, by=sara) == "closed" and world.home.calls == [(ON, LOCK)]


def test_an_approved_tool_that_waits_can_ask_whether_it_may_still_act(
    world: World, sara: Person, jonas: Person
) -> None:
    done: list[str] = []
    phone = give_phone(world.store, jonas)

    async def slow(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
        await asyncio.sleep(0)
        if arguments["lose"]:
            world.store.remove_phone(phone)
        if not context.stands():
            return ToolResult(ok=False, outcome="cut off")
        done.append("acted")
        return ToolResult("Erledigt.")

    world.registry.register(Tool("langsam", "Takes its time.", {"type": "object"}, slow))
    world.rule("owner", tool="langsam")
    asked: dict[str, Any] = {"person": jonas, "origin": f"phone:{phone}", "pairing": pairing_of(jonas)}

    assert world.decide(held(world.call("langsam", {"lose": False}, **asked)), by=sara).status == "done"
    assert done == ["acted"]
    after = world.decide(held(world.call("langsam", {"lose": True}, **asked)), by=sara)
    assert (after.status, after.outcome) == ("failed", "cut off") and done == ["acted"]


def test_what_someone_told_pebbos_own_tool_is_not_shown_to_the_owner(
    world: World, sara: Person, mia: Person
) -> None:
    world.rule("owner", tool="merken")
    told = {"text": SECRET}

    approval = world.approvals.book.approval(held(world.call("merken", told, person=mia)))

    assert approval is not None and approval.source == "pebbo"
    assert world.approvals.arguments_for(approval, sara) is None
    assert world.approvals.arguments_for(approval, None) is None
    assert world.approvals.arguments_for(approval, mia) == told
    # The owner decides whether it runs, and it runs with exactly what was said.
    assert world.decide(approval.id, by=sara).status == "done"
    assert world.home.calls == [("merken", told)]
    # What a device tool is asked to do is what the approver has to see.
    door = world.approvals.book.approval(held(world.call(ON, LOCK, person=mia)))
    assert door is not None and world.approvals.arguments_for(door, sara) == LOCK


# The control centre and the phone app -------------------------------------------


@pytest.fixture
def home_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PEBBO_HOST", "0.0.0.0")  # noqa: S104 - only read, nothing binds
    monkeypatch.delenv("PEBBO_APP_ADDRESS", raising=False)
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])


@dataclass
class Served:
    """The core with a synthetic home, a browser on its computer and phones on the home network."""

    world: World
    control: TestClient
    app: Any

    def phone(self, person: Person) -> dict[str, str]:
        """Pair a phone for a person and return the headers it sends."""
        pairing = self.control.post("/api/control/phones/pairings", json={"person_id": person.id}).json()
        reply = self.control.post("/api/app/pair", json={"code": pairing["code"], "name": "Testhandy"})
        assert reply.status_code == 200, reply.text
        headers = {"Authorization": f"Bearer {reply.json()['token']}"}
        # The app does this at once. Until then the phone is none to confirm on.
        assert self.control.get("/api/app/me", headers=headers).status_code == 200
        return headers

    def network(self, address: str = "192.168.1.40") -> TestClient:
        return TestClient(self.app, client=(address, 50000))


@pytest.fixture
def served(store: Store, home_network: None) -> Served:
    app = create_app(store=store)
    approvals: Approvals = app.state.approvals
    home = FakeHome(approvals.registry)
    approvals.add_source(home)
    return Served(World(store, approvals.registry, home, approvals), local_client(app), app)


def test_a_phone_decides_only_what_its_person_may_decide(
    served: Served, sara: Person, jonas: Person, mia: Person
) -> None:
    world, phone = served.world, served.network()
    owner, adult, child = served.phone(sara), served.phone(jonas), served.phone(mia)
    approval = held(world.call(ON, LOCK, person=jonas, origin="phone:2"))
    path = f"/api/app/approvals/{approval}"

    assert phone.get("/api/app/approvals").status_code == 401
    assert phone.post(path, json={"approve": True}).status_code == 401
    assert phone.get("/api/app/approvals", headers=child).json() == []
    assert phone.post(path, json={"approve": True}, headers=child).status_code == 404
    assert phone.post(path, json={"approve": False}, headers=child).status_code == 404

    [own] = phone.get("/api/app/approvals", headers=adult).json()
    assert (own["id"], own["status"], own["can_approve"], own["can_deny"]) == (
        approval,
        "pending",
        False,
        True,
    )
    assert own["requester"] == {"id": jonas.id, "name": "Jonas"} and own["approver"]["name"] == "Sara"
    assert phone.post(path, json={"approve": True}, headers=adult).status_code == 403
    assert world.home.calls == []

    [waiting] = phone.get("/api/app/approvals", headers=owner).json()
    assert (waiting["tool"], waiting["arguments"], waiting["can_approve"]) == (ON, LOCK, True)
    assert waiting["targets"] == [{"name": "Haustür", "domain": "lock", "area": "Flur", "kind": ""}]
    # A decision names an approval. Whatever else the client sends changes nothing about the call.
    sent = {"approve": True, "tool": OFF, "arguments": {"name": "Garagentor"}}
    done = phone.post(path, json=sent, headers=owner)
    assert done.status_code == 200 and (done.json()["status"], done.json()["arguments"]) == ("done", {})
    assert world.home.calls == [(ON, LOCK)]

    assert phone.post(path, json={"approve": True}, headers=owner).status_code == 409
    assert phone.post(path, json={"approve": False}, headers=adult).status_code == 409
    assert phone.post("/api/app/approvals/999", json={"approve": True}, headers=owner).status_code == 404
    assert world.home.calls == [(ON, LOCK)]
    stored = world.approvals.book.approval(approval)
    assert stored is not None and stored.decided_via.startswith("phone:")


def test_a_phone_speaks_for_its_person_as_they_are_now(served: Served, sara: Person, jonas: Person) -> None:
    world, phone = served.world, served.network()
    owner, adult = served.phone(sara), served.phone(jonas)
    first = held(world.call(ON, LOCK, person=jonas))

    # The requester takes it back on their own phone.
    reply = phone.post(f"/api/app/approvals/{first}", json={"approve": False}, headers=adult)
    assert reply.status_code == 200 and reply.json()["status"] == "revoked"

    # A removed phone decides nothing any more.
    second = held(world.call(ON, LOCK, person=jonas))
    [paired] = [found for found in world.store.phones() if found.person_id == sara.id]
    assert served.control.delete(f"/api/control/phones/{paired.id}").status_code == 204
    assert (
        phone.post(f"/api/app/approvals/{second}", json={"approve": True}, headers=owner).status_code == 401
    )

    # A phone of someone who is no longer the owner does not approve for the owner.
    owner = served.phone(sara)
    set_role(world.store, sara, "adult")
    set_role(world.store, jonas, "owner")
    reply = phone.post(f"/api/app/approvals/{second}", json={"approve": True}, headers=owner)
    assert reply.status_code == 200 and reply.json()["status"] == "invalid"
    assert world.home.calls == []


def test_a_phone_removed_while_its_yes_is_checked_approves_nothing(
    served: Served, sara: Person, jonas: Person
) -> None:
    world, phone = served.world, served.network()
    first, second = served.phone(sara), served.phone(sara)
    approval = held(world.call(ON, LOCK, person=jonas))
    [removed, _kept] = [found.id for found in world.store.phones() if found.person_id == sara.id]

    world.home.meanwhile = lambda: world.store.remove_phone(removed)
    reply = phone.post(f"/api/app/approvals/{approval}", json={"approve": True}, headers=first)

    assert reply.status_code == 404 and world.status(approval) == "pending" and world.home.calls == []
    assert (
        phone.post(f"/api/app/approvals/{approval}", json={"approve": True}, headers=first).status_code == 401
    )
    done = phone.post(f"/api/app/approvals/{approval}", json={"approve": True}, headers=second)
    assert done.status_code == 200 and done.json()["status"] == "done"
    assert world.home.calls == [(ON, LOCK)]


def test_a_removed_phone_hands_on_neither_what_waits_for_approval_nor_a_reminder(
    served: Served, sara: Person, jonas: Person
) -> None:
    world, phone = served.world, served.network()
    owner, old = served.phone(sara), served.phone(jonas)
    [number] = [found.id for found in world.store.phones() if found.person_id == jonas.id]
    asked = held(
        world.call(
            ON,
            LOCK,
            person=jonas,
            origin=f"phone:{number}",
            pairing=phones.token_hash(old["Authorization"].removeprefix("Bearer ")),
        )
    )
    reminder = world.store.add_reminder(jonas.id, "Paket abholen", time.time() - 1)
    asyncio.run(delivery_for(world.store).router.run())  # Nobody is near: it goes to the phone.
    seen = phone.get("/api/app/notifications", headers=old).json()
    assert [entry["id"] for entry in seen] == [reminder.id]

    # The phone is removed. The next one gets its number in the database, but not its place.
    assert served.control.delete(f"/api/control/phones/{number}").status_code == 204
    give_numbers_again(world.store)
    new = served.phone(jonas)
    assert [found.id for found in world.store.phones() if found.person_id == jonas.id] == [number]
    ids = {"ids": [reminder.id]}
    assert phone.post("/api/app/notifications/ack", json=ids, headers=old).status_code == 401
    path = f"/api/app/approvals/{asked}"
    assert phone.post(path, json={"approve": False}, headers=old).status_code == 401
    # It was never given the reminder yet, so it cannot close it unseen.
    assert phone.post("/api/app/notifications/ack", json=ids, headers=new).status_code == 204

    # The owner's yes comes too late for what the removed phone asked for.
    reply = phone.post(path, json={"approve": True}, headers=owner)
    assert reply.status_code == 200 and reply.json()["status"] == "invalid"
    assert world.home.calls == []

    # The reminder is the person's: it waits for the phone they have now.
    waiting = phone.get("/api/app/notifications", headers=new).json()
    assert [entry["id"] for entry in waiting] == [reminder.id]
    assert phone.post("/api/app/notifications/ack", json=ids, headers=new).status_code == 204
    assert phone.get("/api/app/notifications", headers=new).json() == []


def test_the_owner_does_not_read_what_someone_told_pebbos_own_tool(
    served: Served, sara: Person, mia: Person
) -> None:
    world, phone = served.world, served.network()
    owner, child = served.phone(sara), served.phone(mia)
    world.rule("owner", tool="remember")
    told = {"text": SECRET}
    approval = held(world.call("remember", told, person=mia))

    [own] = phone.get("/api/app/approvals", headers=child).json()
    [waiting] = phone.get("/api/app/approvals", headers=owner).json()
    [listed] = served.control.get("/api/control/approvals").json()

    assert own["arguments"] == told
    assert waiting["arguments"] is None and listed["arguments"] is None
    assert (waiting["tool"], waiting["requester"]["name"], waiting["can_approve"]) == (
        "remember",
        "Mia",
        True,
    )
    assert SECRET not in served.control.get("/api/control/approvals/audit").text
    denied = phone.post(f"/api/app/approvals/{approval}", json={"approve": False}, headers=owner)
    assert denied.status_code == 200 and SECRET not in denied.text


def test_the_app_api_is_not_reachable_from_outside(served: Served, sara: Person) -> None:
    owner = served.phone(sara)
    approval = held(served.world.call(ON, LOCK, person=sara))
    outside = served.network("8.8.8.8")

    assert outside.get("/api/app/approvals", headers=owner).status_code == 403
    assert (
        outside.post(f"/api/app/approvals/{approval}", json={"approve": True}, headers=owner).status_code
        == 403
    )
    for client in (outside, served.network()):
        assert client.get("/api/control/approvals").status_code == 403
        assert client.post(f"/api/control/approvals/{approval}", json={"approve": True}).status_code == 403
        assert client.get("/api/control/approvals/audit").status_code == 403
        rule = {"device": "Haustür", "policy": "allow"}
        assert client.put("/api/control/approvals/rules", json=rule).status_code == 403
    assert served.world.home.calls == [] and served.world.approvals.book.rules() == []


def test_the_control_centre_decides_for_the_owner(served: Served, sara: Person, jonas: Person) -> None:
    world, control = served.world, served.control
    world.rule("confirm", device="Küchenlicht")
    served.phone(jonas)
    own = held(world.call(ON, {"name": "Küchenlicht"}, person=jonas))
    for_owner = held(world.call(ON, LOCK, person=jonas))

    listed = control.get("/api/control/approvals").json()
    assert {(found["id"], found["can_approve"], found["can_deny"]) for found in listed} == {
        (own, False, True),
        (for_owner, True, True),
    }
    # What a person is to confirm themselves, the owner can turn down but not confirm for them.
    assert control.post(f"/api/control/approvals/{own}", json={"approve": True}).status_code == 403
    denied = control.post(f"/api/control/approvals/{own}", json={"approve": False})
    assert denied.status_code == 200 and denied.json()["status"] == "denied"

    done = control.post(f"/api/control/approvals/{for_owner}", json={"approve": True})
    assert done.status_code == 200 and done.json()["status"] == "done"
    assert world.home.calls == [(ON, LOCK)]
    assert control.post(f"/api/control/approvals/{for_owner}", json={"approve": True}).status_code == 409
    assert control.post("/api/control/approvals/999", json={"approve": True}).status_code == 404
    assert control.post(f"/api/control/approvals/{for_owner}", json={}).status_code == 422

    log = control.get("/api/control/approvals/audit").json()
    assert [entry["event"] for entry in reversed(log)] == [
        "rule",
        "requested",
        "requested",
        "denied",
        "approved",
        "executed",
    ]
    assert log[1]["via"] == "control centre" and log[1]["person_id"] == sara.id
    assert all("arguments" not in entry for entry in log)


def test_an_upgrade_clears_only_orphaned_audit_numbers(world: World, sara: Person, jonas: Person) -> None:
    book = world.approvals.book
    world.store.remove_person(jonas.id)
    book.log("rule", person_id=sara.id)
    book.log("rule", person_id=jonas.id)  # An earlier release kept this number.
    db, lock = world.store.extension("")
    with lock, db:
        storage.add_missing_columns(db)
        storage.add_missing_columns(db)
    give_numbers_again(world.store)
    assert world.store.add_person("Mia", "adult").id == jonas.id
    assert [entry.person_id for entry in book.audit()] == [None, sara.id]


def test_a_routine_closure_retries_a_failed_audit(
    world: World, sara: Person, mia: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    routine = routine_with(world, mia, sara)
    number = held(
        world.call(ON, LOCK, person=sara, origin=f"routine:{routine}", requester=mia, by_clock=False)
    )
    pause(world, routine, sara)

    def busy(*args: Any, **kwargs: Any) -> None:
        raise sqlite3.OperationalError("busy")

    with monkeypatch.context() as patch:
        patch.setattr(storage, "add_log_in", busy)
        with pytest.raises(sqlite3.OperationalError):
            world.waiting()
    assert not world.waiting()
    assert world.status(number) == "invalid"
    assert world.log().count(("invalid", "routine")) == 1


def test_an_upgrade_keeps_the_rule_number_it_found(
    world: World, sara: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.rule("refuse", tool=ON)
    [before] = world.approvals.book.rules()
    db, lock = world.store.extension("")
    with lock, db:
        db.execute("DROP TABLE approval_ids")  # An installation from before numbers were kept.
    upgraded = storage.ApprovalBook(world.store)
    monkeypatch.setattr(storage, "new_id", lambda: before.id)
    with pytest.raises(storage.NumberUnavailable):
        upgraded.set_rule(ON, "", "allow", "", "", "")
    assert upgraded.rules() == [before]


@pytest.mark.parametrize("failure", ["same rule", "other rule", "retired", "generator"])
def test_an_unavailable_number_cannot_replace_a_rule(
    served: Served, sara: Person, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    world = served.world
    world.rule("owner", tool=ON)
    retired = world.approvals.book.rules()[0].id
    world.rule("refuse", tool=ON)
    world.rule("owner", tool=OFF)
    first, other = world.approvals.book.rules()
    waiting = held(world.call(OFF, LOCK, person=sara))
    before = world.stored()

    def number() -> int:
        if failure == "generator":
            raise OSError(SECRET)
        return {"same rule": first.id, "other rule": other.id, "retired": retired}[failure]

    monkeypatch.setattr(storage, "new_id", number)
    answer = served.control.put("/api/control/approvals/rules", json={"tool": ON, "policy": "allow"})
    assert answer.status_code == 503 and SECRET not in answer.text
    assert world.stored() == before
    assert world.call(ON, {"name": "Küchenlicht"}, person=sara).say == REFUSED
    assert world.decide(waiting, by=sara).status == "done"


@pytest.mark.parametrize("failure", ["pending", "closed", "removed", "generator"])
def test_an_unavailable_number_cannot_replace_a_request(
    world: World, sara: Person, jonas: Person, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    removed = held(world.call(ON, LOCK, person=jonas))
    world.store.remove_person(jonas.id)
    closed = held(world.call(ON, LOCK, person=sara))
    world.decide(closed, approve=False, by=sara)
    waiting = held(world.call(ON, LOCK, person=sara))
    before = world.stored()

    def number() -> int:
        if failure == "generator":
            raise OSError(SECRET)
        return {"pending": waiting, "closed": closed, "removed": removed}[failure]

    monkeypatch.setattr(storage, "new_id", number)
    result = world.call(OFF, LOCK, person=sara)
    assert (result.ok, result.outcome, result.data) == (False, "failed", {})
    assert world.stored() == before and world.home.calls == []
    assert world.decide(waiting, by=sara).status == "done"
    assert world.home.calls == [(ON, LOCK)]


def test_the_owner_sets_rules_in_the_control_centre(served: Served, sara: Person) -> None:
    control = served.control

    before = control.get("/api/control/approvals/rules").json()
    assert before["rules"] == []
    defaults = {tool["name"]: (tool["default"], tool["reason"]) for tool in before["tools"]}
    assert defaults[ON] == ("allow", "device") and defaults[SCRIPT] == ("owner", "unknown tool")
    assert defaults[STATE] == ("allow", "known")
    devices = {device["name"]: device["default"] for device in before["devices"]}
    assert (devices["Küchenlicht"], devices["Haustür"], devices["Rollladen"]) == ("allow", "owner", "allow")

    assert control.put("/api/control/approvals/rules", json={"policy": "owner"}).status_code == 400
    unknown = {"tool": "gibt_es_nicht", "policy": "owner"}
    assert control.put("/api/control/approvals/rules", json=unknown).status_code == 404
    wrong = {"device": "Pumpe", "policy": "sometimes"}
    assert control.put("/api/control/approvals/rules", json=wrong).status_code == 422
    made = control.put("/api/control/approvals/rules", json={"device": "Gartenszene", "policy": "allow"})
    assert made.status_code == 200 and made.json()["current"] is True
    assert served.world.call(ON, {"name": "Gartenszene"}, person=sara).ok

    # The rule says so when it no longer fits what it was made for.
    served.world.home.replace("Gartenszene", domain="lock")
    [rule] = control.get("/api/control/approvals/rules").json()["rules"]
    assert (rule["device"], rule["policy"], rule["current"]) == ("gartenszene", "allow", False)
    served.world.home.replace("Gartenszene", domain="scene")
    assert control.get("/api/control/approvals/rules").json()["rules"][0]["current"] is True
    served.world.home.devices.append({"names": "Gartenszene", "domain": "scene", "areas": "Hof"})
    assert control.get("/api/control/approvals/rules").json()["rules"][0]["current"] is False

    assert control.delete(f"/api/control/approvals/rules/{rule['id']}").status_code == 204
    assert control.delete(f"/api/control/approvals/rules/{rule['id']}").status_code == 404
    assert control.get("/api/control/approvals/rules").json()["rules"] == []


@pytest.mark.parametrize("number", ["0", "-1", str(2**63), str(10**30), "x"])
def test_a_number_the_database_cannot_hold_names_nothing(served: Served, sara: Person, number: str) -> None:
    phone = served.phone(sara)
    decision = {"approve": True}

    assert served.control.post(f"/api/control/approvals/{number}", json=decision).status_code == 422
    assert served.control.delete(f"/api/control/approvals/rules/{number}").status_code == 422
    decided = served.control.post(f"/api/app/approvals/{number}", json=decision, headers=phone)
    assert decided.status_code == 422
    largest = 2**63 - 1
    assert served.control.post(f"/api/control/approvals/{largest}", json=decision).status_code == 404
    assert served.control.delete(f"/api/control/approvals/rules/{largest}").status_code == 404
