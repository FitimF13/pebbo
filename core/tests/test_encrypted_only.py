"""Credentials never leave over plain HTTP: not for an entry from earlier, on no way, to no server.

The earlier entries are written straight into the database, as an earlier version left them.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from contextlib import closing, suppress
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import test_held_steps
import test_mcp
from clients import change_entry, change_shown, local_client
from mcp_server import https_url, mcp_url, trusted
from test_approvals import pairing_of
from test_assist_address import elsewhere, home, stand_ins, wait_for_status
from test_backup import clean_process, data_dir, database, items, password_file, target
from test_held_steps import House as WholeHouse
from test_held_steps import running
from test_held_steps import stand_in as whole_home
from test_last_check import LAMP, TURN_ON, House, Watched, approved_routine, house
from test_mcp import TOKEN, fake_home_assistant
from test_restore import Cli, cli, into, message, release

from pebbo.__main__ import main
from pebbo.app import create_app
from pebbo.approvals.policy import definition
from pebbo.approvals.service import ApprovalError, Approvals
from pebbo.approvals.storage import approval_book
from pebbo.integrations_api import CLEARTEXT_NOT_STORED, PART_NOT_STORED, TOKEN_NOT_NEW, TOKEN_STAYS
from pebbo.routines.engine import Firing, RoutineEngine
from pebbo.routines.storage import Routine, routine_book
from pebbo.setup import doctor
from pebbo.store import McpServer, Store
from pebbo.tools import mcp
from pebbo.tools.mcp import CLEARTEXT, PART_BLOCKED, PUBLIC_CLEARTEXT, McpTools, in_clear, is_home, set_home
from pebbo.tools.registry import ToolContext, ToolRegistry

__all__ = ["clean_process", "cli", "data_dir", "database", "elsewhere", "home", "house", "into"]
__all__ += ["password_file", "running", "stand_ins", "target", "whole_home"]

ROUTE = "/api/control/integrations"
NEW_TOKEN = "synthetic-new-token"  # noqa: S105 (a fake token for the fake server)
OLD = "http://192.168.1.20:8123/api/mcp/assist"


@pytest.mark.parametrize(
    ("url", "token", "refused"),
    [
        ("http://192.168.1.20/mcp", True, True),
        ("HTTP://127.0.0.1/mcp", True, True),
        ("http://[::1]:8123/mcp", True, True),
        ("http://alex:synthetic@127.0.0.1/mcp", False, True),
        ("http://alex@localhost/mcp", False, True),
        ("http://127.0.0.1/mcp", False, False),
        ("https://192.168.1.20/mcp", True, False),
        ("https://alex:synthetic@home.example/mcp", True, False),
    ],
)
def test_only_https_carries_credentials(url: str, token: bool, refused: bool) -> None:
    assert in_clear(url, token) is refused


# An entry from an earlier version ----------------------------------------------


def refusal(house: House) -> tuple[str, str]:
    return "error", PART_BLOCKED if "@" in house.stored().url else CLEARTEXT


def start(house: House) -> None:
    app = create_app(store=house.store)
    with local_client(app) as client:
        [entry] = wait_for_status(client)
    assert (entry["status"]["state"], entry["status"]["message"]) == refusal(house)


def connect_again(house: House) -> None:
    client = local_client(create_app(store=house.store))
    entry = client.post(f"{ROUTE}/{house.server.id}/refresh").json()
    assert (entry["status"]["state"], entry["status"]["message"]) == refusal(house)
    assert entry["url"] == house.stored().url.replace("alex:synthetic@", "…@")
    assert TOKEN not in json.dumps(entry)


def check_with_doctor(house: House) -> None:
    item = asyncio.run(doctor._server(house.stored()))
    assert item.status == "error" and "is blocked" in item.message and "https://" in item.fix
    assert TOKEN not in item.message + item.fix


def read_the_devices(house: House) -> None:
    source = "mcp:Home Assistant"
    assert asyncio.run(house.integrations.overview(source, fresh=True)) is None


def answer_someone(house: House) -> None:
    house.integrations._live[house.server.id].fetched_at = -mcp.LIVE_SECONDS
    assert asyncio.run(house.integrations.live_context(house.server.id)) == ""


def command(house: House) -> None:
    assert not house.ask().ok


def approve(house: House) -> None:
    [waiting] = [one for one in house.approvals.visible(None) if one.status == "pending"]
    assert house.approve(waiting.id).status != "done"


def run_the_routine(house: House) -> None:
    [routine] = routine_book(house.store).routines()
    engine = RoutineEngine(house.store, house.registry)
    run = asyncio.run(engine.run(routine, Firing("18:00", by_clock=True)))
    assert run is not None and run.result == "failed"


WAYS = [start, connect_again, check_with_doctor, read_the_devices, answer_someone, command]
WAYS += [approve, run_the_routine]


@pytest.mark.parametrize("credentials", ["token", "password in the address"])
@pytest.mark.parametrize("way", WAYS)
def test_nothing_reaches_the_server_of_an_earlier_entry(
    house: House, way: Callable[[House], None], credentials: str
) -> None:
    """Its tools are even listed, so each way is tried as far as it goes. The entry stays as it is."""
    if way is approve:
        house.held()
    elif way is run_the_routine:
        approved_routine(house)
    if credentials == "token":
        change_entry(house.store, house.server.id, token=TOKEN)
    else:
        url = house.server.url.replace("http://", "http://alex:synthetic@")
        with house.store._db as db:  # As it was stored earlier: changing it now would move the entry.
            db.execute("UPDATE mcp_servers SET url = ? WHERE id = ?", (url, house.server.id))
    before, house.watched.requests = house.stored(), 0

    way(house)

    assert house.watched.requests == 0
    assert house.stored() == before


def test_the_last_look_is_at_the_request_itself(house: House, monkeypatch: pytest.MonkeyPatch) -> None:
    """Also if whoever opens the session missed that it would carry credentials."""
    change_entry(house.store, house.server.id, token=TOKEN)
    house.watched.requests = 0
    monkeypatch.setattr(mcp, "blocked", lambda _server: False)

    status = asyncio.run(house.integrations.refresh_server(house.server.id))

    assert (status.state, status.message, house.watched.requests) == ("error", CLEARTEXT, 0)


def test_without_credentials_http_stays_possible_at_home(house: House) -> None:
    assert house.server.url.startswith("http://") and house.ask().ok


def test_a_public_address_never_gets_plain_text(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(":memory:")
    integrations = McpTools(store, ToolRegistry())
    server = store.add_mcp_server("Cloud", "http://8.8.8.8/mcp", "", allow_public=True)

    status = asyncio.run(integrations.refresh_server(server.id))

    assert (status.state, status.message) == ("error", PUBLIC_CLEARTEXT)
    assert integrations.public_hosts() == set()
    assert "over https:// only" in asyncio.run(doctor._server(server)).message


# Storing and moving --------------------------------------------------------------


@pytest.fixture
def earlier() -> tuple[Store, McpServer]:
    store = Store(":memory:")
    server = store.add_mcp_server("Home Assistant", OLD, TOKEN, "owner")
    set_home(store, server, True)
    return store, server


def test_the_control_centre_stores_no_credentials_for_http(earlier: tuple[Store, McpServer]) -> None:
    store, server = earlier
    client = local_client(create_app(store=store))
    for new in (
        {"name": "Neu", "url": "http://127.0.0.1:9/mcp", "token": NEW_TOKEN},
        {"name": "Neu", "url": "http://alex:synthetic@127.0.0.1:9/mcp"},
    ):
        reply = client.post(ROUTE, json=new)
        why = PART_NOT_STORED if "@" in str(new["url"]) else CLEARTEXT_NOT_STORED
        assert (reply.status_code, reply.json()["detail"]) == (400, why)
    path = f"{ROUTE}/{server.id}"
    for change in (
        {"token": NEW_TOKEN},
        {"url": "http://192.168.1.21:8123/api/mcp/assist", "token": NEW_TOKEN},
        {"url": OLD, "enabled": True},
        {"url": "http://alex:synthetic@192.168.1.20:8123/api/mcp/assist", "token": ""},
    ):
        reply = change_shown(client, path, change)
        why = PART_NOT_STORED if "@" in str(change.get("url")) else CLEARTEXT_NOT_STORED
        assert (reply.status_code, reply.json()["detail"]) == (400, why), change
    assert store.mcp_servers() == [server] and is_home(store, server)

    # What sends nothing stays the owner's to change.
    assert change_shown(client, path, {"name": "Altes Haus", "enabled": False}).is_success
    [kept] = store.mcp_servers()
    assert (kept.name, kept.url, kept.token) == ("Altes Haus", OLD, TOKEN)
    assert change_shown(client, path, {"token": ""}).is_success


def test_the_correction_to_assist_keeps_no_token_over_http() -> None:
    store = Store(":memory:")
    every, assist = OLD.removesuffix("/assist"), OLD
    server = store.add_mcp_server("Home Assistant", every, TOKEN)
    set_home(store, server, True)
    client = local_client(create_app(store=store))
    path = f"{ROUTE}/{server.id}"
    reply = change_shown(client, path, {"url": assist})
    assert (reply.status_code, reply.json()["detail"]) == (400, CLEARTEXT_NOT_STORED)
    # HTTPS is another address, so not even the correction takes the token along.
    reply = change_shown(client, path, {"url": assist.replace("http://", "https://")})
    assert (reply.status_code, reply.json()["detail"]) == (400, TOKEN_STAYS)
    assert store.mcp_servers() == [server]


def test_an_earlier_entry_moves_to_https_only_with_a_new_token(house: House) -> None:
    """Neither the old token nor what the owner had decided for the old address goes along."""
    house.rule("allow")
    change_entry(house.store, house.server.id, token=TOKEN)
    house.watched.requests = 0
    app = create_app(store=house.store)
    client = local_client(app)
    path = f"{ROUTE}/{house.server.id}"
    received: list[str] = []
    new_home = fake_home_assistant().streamable_http_app(stateless_http=True, json_response=True)

    async def noted(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            received.append(dict(scope["headers"]).get(b"authorization", b"").decode())
        await new_home(scope, receive, send)

    with https_url(noted) as url:
        before = house.stored()
        reply = change_shown(client, path, {"url": url})
        assert (reply.status_code, reply.json()["detail"]) == (400, TOKEN_STAYS)
        reply = change_shown(client, path, {"url": url, "token": TOKEN})
        assert (reply.status_code, reply.json()["detail"]) == (400, TOKEN_NOT_NEW)
        assert house.stored() == before and received == []

        moved = change_shown(client, path, {"url": url, "token": NEW_TOKEN}).json()
        assert moved["status"]["state"] == "connected" and not moved["home_assistant"]
        assert set(received) == {f"Bearer {NEW_TOKEN}"}

        # The rule was made for the old address. It allows nothing here, not even when named again.
        assert change_shown(client, path, {"home_assistant": True}).json()["home_assistant"]
        listed = {tool["name"]: tool for tool in client.get("/api/control/approvals/rules").json()["tools"]}
        assert TURN_ON in listed
        [rule] = app.state.approvals.book.rules()
        found = app.state.approvals.registry.get(TURN_ON)
        assert rule.definition != definition(found, app.state.approvals._info(found))
    assert house.watched.requests == 0


@pytest.mark.parametrize("change", ["address", "removed and entered again", "renamed", "Assist's address"])
def test_what_was_allowed_for_a_device_holds_only_for_its_home(change: str) -> None:
    """A rule for a device names no tool, so nothing in it shows that another server answers now."""
    before, after = "https://home.test/api/mcp/assist", "https://new-home.test/api/mcp/assist"
    if change == "Assist's address":
        before = before.removesuffix("/assist")
    store = Store(":memory:")
    server = store.add_mcp_server("Home Assistant", before, TOKEN)
    book = approval_book(store)
    lamp = book.set_rule("", "stehlampe", "allow", "light|wohnzimmer", "", "mcp:Home Assistant")
    lock = book.set_rule("", "haustür", "confirm", "lock|flur", "", "mcp:Home Assistant")
    apart = book.set_rule("", "werkbank", "allow", "switch|werkstatt", "", "mcp:Werkstatt")

    if change == "address":
        change_entry(store, server.id, url=after, token=NEW_TOKEN)
    elif change == "Assist's address":
        store.update_mcp_server(
            server.id, url=f"{before}/assist", same_server=True, shown=before, had_token=True
        )
    elif change == "renamed":
        change_entry(store, server.id, name="Altes Haus")
        store.add_mcp_server("Home Assistant", after, NEW_TOKEN)
    else:
        assert store.remove_mcp_server(server.id)
        store.add_mcp_server("Home Assistant", after, NEW_TOKEN)

    if change == "Assist's address":
        assert book.rules() == [lamp, lock, apart]
    else:
        # They stay in the list and can still make something stricter, but relax nothing.
        assert book.rules() == [replace(lamp, source=""), replace(lock, source=""), apart]


def test_a_rule_stored_while_the_address_changes_relaxes_nothing(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    devices = house.approvals.devices
    sources: list[str] = []

    async def read_before_the_change() -> list[dict[str, str]]:
        found = await devices()
        if sources:  # The second time.
            change_entry(house.store, house.server.id, url="https://new-home.test/api/mcp/assist")
        return found

    monkeypatch.setattr(house.approvals, "devices", read_before_the_change)
    for _ in range(2):
        sources.append(asyncio.run(house.approvals.set_rule("", "Stehlampe", "allow")).source)
    assert sources == ["mcp:Home Assistant", ""]


def test_a_lock_and_a_siren_need_the_owner_again_at_the_new_address(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    more = """
- names: Haustür
  domain: lock
  state: 'locked'
  areas: Flur
- names: Sirene
  domain: siren
  state: 'off'
  areas: Flur"""
    monkeypatch.setattr(test_mcp, "LIVE", test_mcp.LIVE.rstrip() + more + "\n")
    asyncio.run(house.integrations.overview("mcp:Home Assistant", fresh=True))
    asyncio.run(house.approvals.set_rule("", "Haustür", "confirm"))
    asyncio.run(house.approvals.set_rule("", "Sirene", "allow"))

    def needs(registry: ToolRegistry, approvals: Approvals, device: str) -> str:
        pairing = pairing_of(house.jonas)
        context = ToolContext(
            house.store, house.jonas, origin=f"phone:{house.phones['Jonas']}", pairing=pairing
        )
        result = asyncio.run(registry.call(TURN_ON, {"name": device}, context))
        if result.outcome != "held":
            return "nothing" if result.ok else result.outcome
        found = approvals.book.approval(int(result.data["approval_id"]))
        return found.policy if found is not None else "gone"

    assert [needs(house.registry, house.approvals, name) for name in ("Haustür", "Sirene")] == [
        "confirm",
        "nothing",
    ]
    app = create_app(store=house.store)
    client, path = local_client(app), f"{ROUTE}/{house.server.id}"
    new_home = fake_home_assistant()
    with https_url(new_home.streamable_http_app(stateless_http=True, json_response=True)) as url:
        assert change_shown(client, path, {"url": url, "token": NEW_TOKEN}).is_success
        # Not even naming it as the home's again brings the rules back.
        assert change_shown(client, path, {"home_assistant": True}).json()["home_assistant"]
        approvals = app.state.approvals
        for name in ("Haustür", "Sirene"):
            assert needs(approvals.registry, approvals, name) == "owner"
        shown = client.get("/api/control/approvals/rules").json()["rules"]
        assert len(shown) == 2 and not any(rule["current"] for rule in shown)
        assert new_home.calls == []  # type: ignore[attr-defined]


def lamp_routine(house: House) -> Routine:
    """A routine for a lamp, which needed no approval with the home's Home Assistant."""
    spoken = house.registry.preview(TURN_ON, LAMP).text
    step = {"type": "tool", "tool": TURN_ON, "arguments": LAMP, "guarded": False, "spoken": spoken}
    trigger = {"type": "time", "at": "18:00"}
    book = routine_book(house.store)
    return book.add(
        house.jonas.id, "Leselicht", "Mach die Stehlampe an", trigger, [], [step],
        cooldown_minutes=0, daily_limit=50, status="active",
    )  # fmt: skip


@pytest.mark.parametrize("named", [False, True], ids=["not named", "named as Home Assistant"])
@pytest.mark.parametrize("taught", [lamp_routine, approved_routine])
@pytest.mark.parametrize("earlier", ["token", "part after ?"])
def test_an_earlier_routine_waits_for_the_owner_at_the_new_address(
    house: House, taught: Callable[[House], Routine], named: bool, earlier: str
) -> None:
    """Neither the clock, a hand, an earlier approval nor a restart sends anything there before."""
    store, book = house.store, routine_book(house.store)
    set_home(store, house.stored(), True)
    app = create_app(store=store)
    client, path = local_client(app), f"{ROUTE}/{house.server.id}"
    assert client.post(f"{path}/refresh").json()["status"]["state"] == "connected"
    approvals = app.state.approvals
    here = replace(house, registry=approvals.registry, approvals=approvals)
    waiting = here.held() if taught is approved_routine else None
    if waiting is None:
        here.rule("allow")
    routine, paused = taught(here), taught(here)
    assert book.set_status(paused, "paused")
    say = {"type": "say", "text": "Guten Abend"}
    other = {"type": "tool", "tool": "werkstatt_licht", "arguments": {}, "binding": "another server"}
    trigger = {"type": "time", "at": "19:00"}
    limits: Any = {"cooldown_minutes": 0, "daily_limit": 9, "status": "active"}
    apart = [book.add(here.jonas.id, "Gruss", "", trigger, [], [step], **limits) for step in (say, other)]
    if earlier == "token":
        change_entry(store, house.server.id, token=TOKEN)
    else:
        with store._db as db:  # As it was stored earlier: changing it now would move the entry.
            db.execute("UPDATE mcp_servers SET url = url || '?token=synthetic-key'")

    def shown(number: int) -> Any:
        [found] = [one for one in client.get("/api/control/routines").json() if one["id"] == number]
        return found

    # While the entry is blocked the routine says so and stays as it is.
    assert (shown(routine.id)["blocked"], shown(routine.id)["status"]) == (["Home Assistant"], "active")
    assert book.routine(routine.id) == routine and shown(apart[0].id)["blocked"] == []
    resting = shown(paused.id)
    assert (resting["status"], resting["approval_missing"]) == ("paused", False)

    by_clock, by_hand = Firing("18:00", by_clock=True), Firing("von Hand")
    arrived = Watched(fake_home_assistant().streamable_http_app(stateless_http=True, json_response=True))

    def try_all(registry: ToolRegistry) -> None:
        engine = RoutineEngine(store, registry)
        for firing in (by_clock, by_hand):
            stored = book.routine(routine.id)
            assert stored is not None
            for version in (routine, stored):  # As the clock may still hold it, and as it is now.
                asyncio.run(engine.fire(version, firing))
                asyncio.run(engine.run(version, firing))

    with https_url(arrived) as url:
        given = {"url": url, "token": NEW_TOKEN, "home_assistant": named}
        moved = change_shown(client, path, given).json()
        assert (moved["status"]["state"], moved["home_assistant"]) == ("connected", named)
        assert approvals.registry.get(TURN_ON) is not None  # The tool has the same name there.
        assert [book.routine(one.id) for one in apart] == apart

        try_all(approvals.registry)
        if waiting is not None:
            with suppress(ApprovalError):
                asyncio.run(approvals.decide(waiting, True, by=None, via="control centre"))
            before = approvals.book.approval(waiting)
            assert before is not None and before.status not in ("pending", "done")
        restarted = create_app(store=store)
        with local_client(restarted) as after_restart:
            [entry] = wait_for_status(after_restart)
            assert entry["status"]["state"] == "connected"
            try_all(restarted.state.approvals.registry)
        assert arrived.sent == []
        # The control centre says so at the routine. What has nothing to do with the server stays.
        entry = shown(routine.id)
        assert entry["blocked"] == []
        assert (entry["status"], entry["waiting_for_owner"], entry["needs_owner"]) == ("draft", True, True)
        at_rest = shown(paused.id)
        assert (at_rest["status"], at_rest["needs_owner"], at_rest["approval_missing"]) == (
            "paused",
            True,
            True,
        )
        assert not entry["approval_missing"]
        assert [shown(one.id)["status"] for one in apart] == ["active", "active"]
        assert not any(shown(one.id)["approval_missing"] for one in apart)
        # A page from before the move still says "resume". Its click is no approval, also when an
        # older program in the browser has loaded the list again since.
        path_of_paused = f"/api/control/routines/{paused.id}/status"
        for version, asked in ((resting, {"approve": True}), (resting, {}), (at_rest, {})):
            resume = {"status": "active", "version": version["version"], **asked}
            late = client.post(path_of_paused, json=resume)
            assert late.status_code == 409 and shown(paused.id) == at_rest

        if named:
            body = {"status": "active", "version": entry["version"]}
            allowed = client.post(f"/api/control/routines/{routine.id}/status", json=body).json()
            assert (allowed["status"], allowed["waiting_for_owner"]) == ("active", False)
            assert arrived.sent == []  # Nothing from before is caught up.
            stored = book.routine(routine.id)
            assert stored is not None
            asyncio.run(RoutineEngine(store, approvals.registry).run(stored, by_clock))
            assert arrived.sent == ["HassTurnOn"]
            body = {"status": "active", "version": at_rest["version"], "approve": True}
            allowed = client.post(path_of_paused, json=body).json()
            assert (allowed["status"], allowed["approval_missing"]) == ("active", False)
            assert arrived.sent == ["HassTurnOn"]  # The yes itself does nothing.
            stored_too = book.routine(paused.id)
            assert stored_too is not None
            asyncio.run(RoutineEngine(store, approvals.registry).run(stored_too, by_clock))
            assert arrived.sent == ["HassTurnOn"] * 2

            # From one https:// address to another it is the same: the active routine waits again.
            routine = stored
            next_one = Watched(
                fake_home_assistant().streamable_http_app(stateless_http=True, json_response=True)
            )
            with https_url(next_one) as other_url:
                again = change_shown(client, path, {**given, "url": other_url}).json()
                assert (again["status"]["state"], again["home_assistant"]) == ("connected", True)
                try_all(approvals.registry)
                assert next_one.sent == [] and arrived.sent == ["HassTurnOn"] * 2
                assert shown(routine.id)["waiting_for_owner"]


def test_a_routine_stays_when_its_server_stays(house: House) -> None:
    """Another name, a new token, or the address for Assist on the same server is no other server."""
    routine, store = lamp_routine(house), house.store
    every = house.server.url.removesuffix("/mcp") + "/api/mcp"
    change_entry(store, house.server.id, name="Haus", token=NEW_TOKEN, url=house.server.url)
    assert routine_book(store).routine(routine.id) == routine
    change_entry(store, house.server.id, url=every)
    waits = routine_book(store).routine(routine.id)
    assert waits is not None and waits.waiting_for_owner
    active = routine_book(store).activate(waits, house.sara.id)
    change_entry(store, house.server.id, url=f"{every}/assist", same_server=True)
    assert active is not None and routine_book(store).routine(routine.id) == active


def test_setup_stores_no_token_for_http(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder, token_file = tmp_path / "data", tmp_path / "token"
    token_file.write_text(NEW_TOKEN)

    def setup(*arguments: str) -> tuple[int, str]:
        code = main(["setup", "--data-dir", str(folder), *arguments])
        printed = capsys.readouterr()
        assert TOKEN not in printed.out + printed.err and NEW_TOKEN not in printed.out + printed.err
        return code, printed.out + printed.err

    given = ("--home-assistant-token-file", str(token_file))
    for more in ((), ("--dry-run",)):
        code, printed = setup("--home-assistant-url", OLD, *given, *more)
        assert code == 2 and "no credentials over http://" in printed
    assert not folder.exists()

    assert setup()[0] == 0
    with closing(Store(folder / "pebbo.sqlite3")) as store:
        server = store.add_mcp_server("Home Assistant", OLD, TOKEN)
        set_home(store, server, True)
    # Another run of setup leaves the earlier entry alone and says that it is blocked.
    code, printed = setup("--home-assistant-url", OLD)
    assert code == 0 and "blocked" in printed
    for arguments in (
        ("--home-assistant-url", OLD, *given),
        ("--home-assistant-url", OLD.replace("20", "21"), *given),
        ("--home-assistant-url", OLD.replace("http:", "https:")),
    ):
        assert setup(*arguments)[0] == 2
    same = tmp_path / "same"
    same.write_text(TOKEN)
    https = OLD.replace("http:", "https:")
    code, printed = setup("--home-assistant-url", https, "--home-assistant-token-file", str(same))
    assert code == 2 and "Create a new one" in printed
    with closing(Store(folder / "pebbo.sqlite3")) as store:
        assert store.mcp_servers() == [server]

    assert setup("--home-assistant-url", https, *given)[0] == 0
    with closing(Store(folder / "pebbo.sqlite3")) as store:
        [moved] = store.mcp_servers()
        assert (moved.url, moved.token) == (https, NEW_TOKEN)


def test_a_restored_earlier_entry_stays_blocked(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli
) -> None:
    app = fake_home_assistant().streamable_http_app(stateless_http=True, json_response=True)
    received: list[str] = []

    async def noted(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            received.append(scope["path"])
        await app(scope, receive, send)

    with mcp_url(noted) as url:
        with closing(Store(database)) as store:
            store.add_person("Sam", "owner")
            server = store.add_mcp_server("Home Assistant", url, TOKEN)
            set_home(store, server, True)
        assert cli("create", target, "--data-dir", data_dir)[0] == 0
        assert cli("restore", target, "--into", into)[0] == 0
        status, review = cli("review", "--data-dir", into)
        assert status == 0 and "integration-1" in items(review)
        assert "credentials would go over http://" in message(review, "integration-1")
        assert release(cli, into)[0] == 0
        for _start in range(2):
            with closing(Store(into / "pebbo.sqlite3")) as restored:
                assert restored.mcp_servers() == [server]
                with local_client(create_app(store=restored)) as client:
                    [entry] = wait_for_status(client)
                assert (entry["status"]["state"], entry["status"]["message"]) == ("error", CLEARTEXT)
    assert received == []


# The whole way over HTTPS -----------------------------------------------------------


def test_the_owner_goes_the_whole_way_over_https(
    tmp_path: Path, whole_home: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Setup, start, state, command, approval, routine, a restart and doctor with one stand-in."""
    from pebbo import phones

    monkeypatch.setenv("PEBBO_HOST", "0.0.0.0")  # noqa: S104 - only read, nothing binds
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])
    # Setup gives the entry another name than those tests do.
    monkeypatch.setattr(test_held_steps, "LOCK_UP", "home_assistant_HassTurnOn")
    folder, token_file = tmp_path / "data", tmp_path / "token"
    token_file.write_text(TOKEN)
    assert whole_home.url.startswith("https://")
    given = ["--home-assistant-url", whole_home.url, "--home-assistant-token-file", str(token_file)]
    with trusted():
        assert main(["setup", "--data-dir", str(folder), *given]) == 0
        with closing(Store(folder / "pebbo.sqlite3")) as store:
            sara, mia = store.add_person("Sara", "owner"), store.add_person("Mia", "child")
            for _start in range(2):  # The certificate is checked again after a restart.
                with local_client(create_app(store=store)) as client:
                    [entry] = wait_for_status(client)
                    assert entry["status"]["state"] == "connected" and entry["home_assistant"]
            whole = WholeHouse(store, whole_home, monkeypatch)
            whole.connect()
            whole.pair(sara)
            # A command for the front door waits for the owner and then works once.
            whole.teach(mia, sara)
            request = whole.held()
            assert whole_home.locked == []
            assert whole.decide(request, "phone").is_success
            assert whole_home.locked == ["Haustür"]
        capsys.readouterr()
        main(["doctor", "--json", "--data-dir", str(folder)])
        found = {item["id"]: item for item in json.loads(capsys.readouterr().out)["items"]}
        assert found["integration_1"]["status"] == "ok", found["integration_1"]
