"""The types of the phone app against what the core really answers.

The apps read the core's answers through the types in ``packages/contracts/src``. TypeScript cannot
know whether those are true, so this reads the types and holds real answers of the app routes against
them. Everything is synthetic.
"""

from __future__ import annotations

import asyncio
import re
from datetime import date
from pathlib import Path
from typing import Any, get_args

import pytest
from clients import local_client
from fastapi.testclient import TestClient

from pebbo import phones
from pebbo.app import create_app
from pebbo.approvals.policy import ToolInfo
from pebbo.approvals.service import Approvals
from pebbo.approvals.storage import Status
from pebbo.delivery.book import QuietMode
from pebbo.delivery.whereabouts import Place, SignalSource
from pebbo.lists import KINDS, EntryKind, entry_book
from pebbo.routines.storage import RunResult, routine_book
from pebbo.store import Person, Store
from pebbo.tools.registry import Tool, ToolContext, ToolResult

CONTRACTS = Path(__file__).parents[2] / "packages" / "contracts" / "src"
UNLOCK, SCRIPT = "zuhause_HassTurnOff", "zuhause_script_gute_nacht"
DOOR = {"name": "Haustür"}


class Contract:
    """The interfaces and type aliases of one file, as far as this file's small grammar reaches."""

    def __init__(self, file: str) -> None:
        text = (CONTRACTS / file).read_text(encoding="utf-8")
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
        self.interfaces = {
            name: self._fields(body)
            for name, body in re.findall(
                r"^export interface (\w+) \{\n(.*?)^\}", text, re.DOTALL | re.MULTILINE
            )
        }
        self.aliases = dict(re.findall(r"^export type (\w+) =\s*(.*?);", text, re.DOTALL | re.MULTILINE))

    @staticmethod
    def _fields(body: str) -> dict[str, str]:
        found = [line.strip().removesuffix(";").split(": ", 1) for line in body.splitlines() if line.strip()]
        # Even a field optional for older cores must be present in this core's answers.
        return {name.removesuffix("?"): kind for name, kind in found}

    def literals(self, alias: str) -> set[str]:
        return set(re.findall(r"'([^']*)'", self.aliases[alias]))

    def check(self, value: Any, kind: str, where: str) -> None:
        """Fail unless a JSON value is what the type says, with exactly its fields."""
        assert self._problem(value, kind.strip(), where) == ""

    def _problem(self, value: Any, kind: str, where: str) -> str:
        if kind.endswith("[]"):
            inner = kind[:-2].strip("()")
            if not isinstance(value, list):
                return f"{where} is no list"
            found = (self._problem(item, inner, f"{where}[{at}]") for at, item in enumerate(value))
            return next((problem for problem in found if problem), "")
        if kind.startswith("{"):
            parts = kind.strip("{} ").split("; ")
            return self._object(value, dict(part.split(": ", 1) for part in parts), where)
        if " | " in kind:
            options = [option.strip() for option in kind.split(" | ") if option.strip()]
            problems = [self._problem(value, option, where) for option in options]
            return "" if "" in problems else problems[0]
        if kind in self.aliases:
            return self._problem(value, self.aliases[kind], where)
        if kind in self.interfaces:
            return self._object(value, self.interfaces[kind], where)
        number = isinstance(value, int | float) and not isinstance(value, bool)
        fits = {
            "string": isinstance(value, str),
            "number": number,
            "boolean": isinstance(value, bool),
            "null": value is None,
            "Record<string, unknown>": isinstance(value, dict),
        }
        if kind not in fits and not kind.startswith("'"):
            raise AssertionError(f"{where}: this test does not know the type {kind}")
        return "" if fits.get(kind, value == kind.strip("'")) else f"{where} is {value!r}, not {kind}"

    def _object(self, value: Any, fields: dict[str, str], where: str) -> str:
        if not isinstance(value, dict) or set(value) != set(fields):
            return (
                f"{where} has {sorted(value) if isinstance(value, dict) else value!r}, not {sorted(fields)}"
            )
        found = (self._problem(value[name], kind, f"{where}.{name}") for name, kind in fields.items())
        return next((problem for problem in found if problem), "")


APPROVALS, DELIVERY, ROUTINES = Contract("approvals.ts"), Contract("delivery.ts"), Contract("routines.ts")
LISTS = Contract("lists.ts")


class Home:
    """The home's Home Assistant with one door, which only writes down what it was asked to do."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.ok = True
        self.gate: asyncio.Event | None = None

    def tool(self, name: str) -> Tool:
        async def run(_context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
            self.calls.append((name, arguments))
            if self.gate is not None:
                await self.gate.wait()
            return ToolResult(ok=self.ok, outcome="" if self.ok else "failed")

        return Tool(name, "Acts on the home.", {"type": "object"}, run, "household", "mcp:zuhause")

    def describe(self, tool: str) -> ToolInfo | None:
        known = tool.startswith("zuhause_")
        return ToolInfo(tool.removeprefix("zuhause_").lower(), "made up", True) if known else None

    def cached_overview(self, _tool: str) -> list[dict[str, str]]:
        return [{"names": "Haustür", "domain": "lock", "areas": "Flur"}]

    async def overview(self, _source: str, *, fresh: bool = False) -> list[dict[str, str]]:
        return self.cached_overview("")


class App:
    """A core with a synthetic home, and the phones of the people in it."""

    def __init__(self, store: Store) -> None:
        app = create_app(store=store)
        self.approvals: Approvals = app.state.approvals
        self.home = Home()
        for name in (UNLOCK, SCRIPT):
            self.approvals.registry.register(self.home.tool(name))
        self.approvals.add_source(self.home)
        self.store = store
        self.control = local_client(app)
        self.network = TestClient(app, client=("192.168.1.40", 50000))

    def phone(self, person: Person) -> dict[str, str]:
        pairing = self.control.post("/api/control/phones/pairings", json={"person_id": person.id}).json()
        reply = self.network.post("/api/app/pair", json={"code": pairing["code"], "name": "Testhandy"}).json()
        headers = {"Authorization": f"Bearer {reply['token']}"}
        # The app does this at once. Until then the phone is none to confirm on.
        assert self.network.get("/api/app/me", headers=headers).status_code == 200
        return headers

    def ask(self, person: Person, tool: str = UNLOCK, arguments: dict[str, Any] | None = None) -> int:
        """Ask for a call that is held, and return the number of its request."""
        context = ToolContext(self.store, person, origin="voice")
        call = self.approvals.registry.call(tool, DOOR if arguments is None else arguments, context)
        result = asyncio.run(call)
        assert result.outcome == "held", result
        return int(result.data["approval_id"])


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "pebbo.sqlite3")


@pytest.fixture(autouse=True)
def home_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])


@pytest.fixture
def app(store: Store) -> App:
    return App(store)


def listed(app: App, phone: dict[str, str]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = app.network.get("/api/app/approvals", headers=phone).json()
    APPROVALS.check(entries, "AppApproval[]", "approvals")
    return entries


def decide(app: App, phone: dict[str, str], number: int, approve: bool) -> dict[str, Any]:
    reply = app.network.post(f"/api/app/approvals/{number}", json={"approve": approve}, headers=phone)
    assert reply.status_code == 200, reply.text
    answer: dict[str, Any] = reply.json()
    APPROVALS.check(answer, "AppApproval", "decision")
    return answer


def test_the_app_knows_every_status_a_request_can_have() -> None:
    assert APPROVALS.literals("ApprovalStatus") == set(get_args(Status))


def test_waiting_and_closed_requests_are_what_the_app_expects(app: App) -> None:
    sara, jonas = app.store.add_person("Sara", "owner"), app.store.add_person("Jonas", "adult")
    owner, adult = app.phone(sara), app.phone(jonas)
    first, second = app.ask(jonas), app.ask(jonas, SCRIPT, {"laut": True})

    # Waiting: the newest first, whatever the numbers are.
    entries = listed(app, owner)
    assert [(entry["id"], entry["status"], entry["can_approve"], entry["can_deny"]) for entry in entries] == [
        (second, "pending", True, True),
        (first, "pending", True, True),
    ]
    assert [entry["arguments"] for entry in entries] == [{"laut": True}, DOOR]
    # Only a device action names what it reaches. The app's plain words for an action rest on that.
    assert [[target["name"] for target in entry["targets"]] for entry in entries] == [[], ["Haustür"]]
    assert [(entry["can_approve"], entry["can_deny"]) for entry in listed(app, adult)] == [(False, True)] * 2

    assert decide(app, owner, first, True)["status"] == "done"
    assert decide(app, adult, second, False)["status"] == "revoked"
    third = app.ask(jonas)
    assert decide(app, owner, third, False)["status"] == "denied"
    app.home.ok = False
    fourth = app.ask(sara)
    assert decide(app, owner, fourth, True)["status"] == "failed"
    waiting = app.ask(jonas)
    closed = listed(app, owner)
    assert [entry["id"] for entry in closed] == [waiting, fourth, third, second, first]
    assert all(entry["arguments"] == {} for entry in closed[1:])


def test_a_refused_decision_has_the_status_the_app_reads(app: App) -> None:
    sara, jonas = app.store.add_person("Sara", "owner"), app.store.add_person("Jonas", "adult")
    mia = app.store.add_person("Mia", "child")
    owner, adult, child = app.phone(sara), app.phone(jonas), app.phone(mia)
    number = app.ask(jonas)

    def status(phone: dict[str, str]) -> int:
        reply = app.network.post(f"/api/app/approvals/{number}", json={"approve": True}, headers=phone)
        return int(reply.status_code)

    assert (status(child), status(adult)) == (404, 403)
    assert (status(owner), status(owner)) == (200, 409)
    app.network.delete("/api/app/me", headers=owner)
    assert status(owner) == 401
    assert len(app.home.calls) == 1


def test_the_arguments_remain_visible_while_the_target_is_slow(app: App) -> None:
    sara = app.store.add_person("Sara", "owner")
    phone = app.phone(sara)
    number = app.ask(sara)

    async def run() -> None:
        app.home.gate = asyncio.Event()
        decision = asyncio.create_task(app.approvals.decide(number, True, by=None, via="control centre"))
        while not app.home.calls and not decision.done():
            await asyncio.sleep(0)
        [mobile] = listed(app, phone)
        [control] = app.control.get("/api/control/approvals").json()
        app.home.gate.set()
        assert (await decision).status == "done"
        for entry in (mobile, control):
            assert (entry["status"], entry["arguments"]) == ("executing", DOOR)

    asyncio.run(run())
    assert listed(app, phone)[0]["arguments"] == {}
    assert app.control.get("/api/control/approvals").json()[0]["arguments"] == {}


def test_a_restart_ends_what_waited_and_says_so(store: Store) -> None:
    sara = store.add_person("Sara", "owner")
    before = App(store)
    phone = before.phone(sara)
    number = before.ask(sara)

    [entry] = listed(App(store), phone)

    # An older phone only knows the status. It promises nothing ran for every invalid request.
    assert (entry["id"], entry["status"], entry["outcome"]) == (number, "failed", "restart")
    assert entry["dispatch"] == "unknown"


def test_what_someone_told_a_tool_of_pebbos_own_is_null_for_the_owner(app: App) -> None:
    sara, mia = app.store.add_person("Sara", "owner"), app.store.add_person("Mia", "child")
    asyncio.run(app.approvals.set_rule("remember", "", "owner"))
    app.ask(mia, "remember", {"text": "Mag Tee"})

    assert [entry["arguments"] for entry in listed(app, app.phone(sara))] == [None]
    assert [entry["arguments"] for entry in listed(app, app.phone(mia))] == [{"text": "Mag Tee"}]


# The control centre reads the same types ------------------------------------------------


def shown(app: App) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = app.control.get("/api/control/approvals").json()
    APPROVALS.check(entries, "AppApproval[]", "approvals")
    return entries


def answered(app: App, number: int, approve: bool) -> tuple[str, str]:
    """Decide in the control centre. The status and the outcome of the request afterwards."""
    reply = app.control.post(f"/api/control/approvals/{number}", json={"approve": approve})
    assert reply.status_code == 200, reply.text
    APPROVALS.check(reply.json(), "AppApproval", "decision")
    return reply.json()["status"], reply.json()["outcome"]


def test_the_control_centre_gets_the_same_types_and_decides_as_the_owner(app: App) -> None:
    jonas = app.store.add_person("Jonas", "adult")
    app.store.add_person("Sara", "owner")
    first, second = app.ask(jonas), app.ask(jonas, SCRIPT, {"laut": True})

    entries = shown(app)
    assert [(entry["id"], entry["can_approve"], entry["can_deny"]) for entry in entries] == [
        (second, True, True),
        (first, True, True),
    ]
    assert [entry["arguments"] for entry in entries] == [{"laut": True}, DOOR]

    assert answered(app, first, True) == ("done", "done")
    assert answered(app, second, False) == ("denied", "")
    app.home.ok = False
    assert answered(app, app.ask(jonas), True) == ("failed", "failed")
    changed = app.ask(jonas)
    asyncio.run(app.approvals.set_rule("", "Haustür", "confirm"))
    assert answered(app, changed, True) == ("invalid", "changed")
    asked = app.ask(jonas)
    app.store.reset_voice(jonas.id)

    ends = {entry["id"]: (entry["status"], entry["outcome"]) for entry in shown(app)}
    assert (ends[changed], ends[asked]) == (("invalid", "changed"), ("invalid", "voice"))
    assert all(entry["arguments"] == {} and not entry["can_deny"] for entry in shown(app))
    assert len(app.home.calls) == 2


def test_the_control_centre_shows_what_only_someone_else_may_approve(app: App) -> None:
    app.store.add_person("Sara", "owner")
    jonas = app.store.add_person("Jonas", "adult")
    app.phone(jonas)
    asyncio.run(app.approvals.set_rule("remember", "", "confirm"))
    number = app.ask(jonas, "remember", {"text": "Mag Tee"})

    [entry] = shown(app)

    # What someone told one of Pebbo's own tools is withheld, not empty.
    assert (entry["source"], entry["arguments"]) == ("pebbo", None)
    assert (entry["can_approve"], entry["can_deny"]) == (False, True)
    yes = app.control.post(f"/api/control/approvals/{number}", json={"approve": True})
    assert yes.status_code == 403
    assert answered(app, number, False) == ("denied", "")


def test_a_refusal_in_the_control_centre_has_the_status_the_page_reads(app: App) -> None:
    app.store.add_person("Sara", "owner")
    jonas = app.store.add_person("Jonas", "adult")
    closed, gone = app.ask(jonas), app.ask(jonas, SCRIPT, {})
    assert answered(app, closed, False)[0] == "denied"

    def refusal(number: int) -> tuple[int, str]:
        reply = app.control.post(f"/api/control/approvals/{number}", json={"approve": True})
        return reply.status_code, reply.json()["detail"]

    assert refusal(closed)[0] == 409
    # A request goes with a person it names. The answer is the same as for one that never was.
    assert app.control.delete(f"/api/control/people/{jonas.id}").is_success
    assert refusal(gone) == refusal(1)
    assert refusal(gone)[0] == 404
    assert shown(app) == [] and app.home.calls == []


def test_the_delivery_settings_are_what_the_app_expects(app: App) -> None:
    phone = app.phone(app.store.add_person("Sara", "owner"))
    own = {"mode": "own", "start": "21:30", "end": "06:45"}
    answers = [app.network.get("/api/app/delivery", headers=phone)]
    answers += [
        app.network.put(f"/api/app/delivery/{route}", json=change, headers=phone)
        for route, change in (
            ("settings", {"speak": False}),
            ("settings", {"quiet": own}),
            ("settings", {"escalate_seconds": 600}),
            ("away", {"away": True, "minutes": 480}),
            ("away", {"away": True}),
            ("away", {"away": False}),
            ("settings", {"quiet": {"mode": "off"}}),
        )
    ]

    for answer in answers:
        assert answer.status_code == 200, answer.text
        DELIVERY.check(answer.json(), "DeliveryView", "delivery")
    assert answers[2].json()["settings"]["quiet"] == own
    assert answers[-1].json()["settings"] == {
        "speak": False,
        "quiet": {"mode": "off", "start": None, "end": None},
        "escalate_seconds": 600,
        "away": False,
        "away_until": None,
    }
    assert DELIVERY.literals("QuietMode") == set(get_args(QuietMode))
    assert DELIVERY.literals("Place") == set(get_args(Place))
    assert DELIVERY.literals("PresenceSource") == set(get_args(SignalSource))


def test_the_routines_are_what_the_app_expects(app: App) -> None:
    sara = app.store.add_person("Sara", "owner")
    phone, book = app.phone(sara), routine_book(app.store)
    trigger, say = {"type": "time", "at": "07:00", "weekdays": []}, [{"type": "say", "text": "Hoi"}]
    for status in ("active", "paused"):
        routine = book.add(
            sara.id, "Hoi", "", trigger, [], say, cooldown_minutes=15, daily_limit=6, status=status
        )
    book.record_run(routine, "07:00", [], [], "done", started_at=1000.0)

    entries = app.network.get("/api/app/routines", headers=phone).json()
    ROUTINES.check(entries, "AppRoutine[]", "routines")
    assert [entry["last_run"] is None for entry in entries] == [True, False]

    change = {"status": "active", "version": entries[1]["version"]}
    ROUTINES.check(change, "RoutineStatusChange", "change")
    reply = app.network.post(f"/api/app/routines/{routine.id}/status", json=change, headers=phone)
    ROUTINES.check(reply.json(), "AppRoutine", "decision")
    assert ROUTINES.literals("RoutineResult") == set(get_args(RunResult))


def test_the_lists_are_what_the_app_expects(app: App) -> None:
    sara = app.store.add_person("Sara", "adult")
    phone, book = app.phone(sara), entry_book(app.store)
    noted: list[tuple[EntryKind, date | None]] = [("list", None), ("task", date(2027, 1, 15))]
    for kind, due in noted:
        book.add(sara, kind, "", [f"Milch {kind}"], due, source="voice", origin="", pairing="")

    entries = app.network.get("/api/app/lists", headers=phone).json()
    LISTS.check(entries, "AppListEntry[]", "lists")
    assert [entry["due"] for entry in entries] == [None, "2027-01-15"]

    change = {"version": entries[0]["version"], "text": "Brot", "due": None, "done": True}
    LISTS.check(change, "ListEntryChange", "change")
    reply = app.network.put(f"/api/app/lists/{entries[0]['id']}", json=change, headers=phone)
    LISTS.check(reply.json(), "AppListEntry", "changed")
    assert LISTS.literals("ListEntryKind") == set(KINDS)
