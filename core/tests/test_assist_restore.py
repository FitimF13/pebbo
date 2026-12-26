"""A refused address of the home's Home Assistant stays refused through a restore.

An encrypted backup of a synthetic instance is restored, reviewed, released and started. The
servers are the counting stand-ins of ``test_assist_address``, so every request is seen.
"""

from __future__ import annotations

import json
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from clients import change_entry, change_shown, local_client
from test_assist_address import (
    ALL,
    ASSIST,
    OTHER_TOKEN,
    ROUTE,
    SPELLINGS,
    StandIn,
    elsewhere,
    home,
    stand_ins,
    wait_for_status,
)
from test_backup import clean_process, data_dir, database, items, password_file, target
from test_mcp import TOKEN
from test_restore import Cli, cli, into, message, release, reviewed, sql

from pebbo import restored
from pebbo.__main__ import main
from pebbo.app import create_app
from pebbo.setup import doctor, restore
from pebbo.setup.home import SetupError
from pebbo.setup.report import Report
from pebbo.store import McpServer, Store
from pebbo.tools.mcp import (
    EVERY_ENTITY,
    PART_BLOCKED,
    UNCLEAR,
    every_entity,
    held_anchor,
    home_anchor,
    is_home,
    refusal_of,
    refused_word,
    set_home,
)

# The fixtures of the tests this one builds on.
__all__ = ["clean_process", "cli", "data_dir", "database", "elsewhere", "home", "into", "password_file"]
__all__ += ["stand_ins", "target"]

LIGHT = "/proxy/licht/api/mcp/assist"
MUSIC = "/proxy/musik/mcp"
BACK = "/proxy/zurueck/mcp"
NO_CONTACT = "does not connect"


def lived_in(database: Path, home: StandIn, elsewhere: StandIn) -> dict[str, McpServer]:
    """An instance as it can be after an earlier version, some changes and some second thoughts."""
    with closing(Store(database)) as store:
        store.add_person("Sam", "owner")

        def named(name: str, path: str) -> McpServer:
            server = store.add_mcp_server(name, home.url(path), TOKEN)
            set_home(store, server, True)
            return server

        servers = {
            # The word was taken back at the address for every entity.
            "Altes Haus": named("Altes Haus", ALL),
            # Still named, with the address for every entity.
            "Benannt": named("Benannt", ALL),
            # Named there, then moved without a word for the new address.
            "Gewandert": named("Gewandert", ALL),
            # The word was taken back there, then it moved.
            "Zurück": named("Zurück", ALL),
            # A server of its own that nobody ever named.
            "Werkstatt": store.add_mcp_server("Werkstatt", elsewhere.url(ALL), OTHER_TOKEN),
            # The home's Home Assistant as it should be.
            "Licht": named("Licht", LIGHT),
            # Named at an ordinary address, then moved.
            "Umgezogen": named("Umgezogen", "/mcp"),
            # Named. The owner does not want that back.
            "Musik": named("Musik", MUSIC),
            # The word was taken back. The owner does not want the entry back.
            "Weg": named("Weg", ALL),
        }
        for name in ("Altes Haus", "Zurück", "Weg"):
            set_home(store, servers[name], False)
            assert not is_home(store, servers[name])
        change_entry(store, servers["Gewandert"].id, url=home.url(ASSIST))
        change_entry(store, servers["Zurück"].id, url=home.url(BACK))
        change_entry(store, servers["Umgezogen"].id, url=home.url("/other"))
    return servers


def words(database: Path) -> dict[int, str]:
    return dict(sql(database, "SELECT server_id, anchor FROM approval_homes"))


def started(database: Path) -> dict[str, tuple[str, str, bool]]:
    """Start the instance and wait until it has looked at every entry: state, message, named."""
    store = Store(database)
    with local_client(create_app(store=store)) as client:
        entries = wait_for_status(client)
        assert TOKEN not in json.dumps(entries) and OTHER_TOKEN not in json.dumps(entries)
    store.close()
    return {
        entry["name"]: (entry["status"]["state"], entry["status"]["message"], entry["home_assistant"])
        for entry in entries
    }


REFUSED = ("error", EVERY_ENTITY, False)
CONNECTED = ("connected", "", False)


def test_a_withdrawn_word_survives_restore_release_and_restart_without_a_contact(
    database: Path,
    data_dir: Path,
    target: Path,
    into: Path,
    cli: Cli,
    home: StandIn,
    elsewhere: StandIn,
    capsys: pytest.CaptureFixture[str],
) -> None:
    servers = lived_in(database, home, elsewhere)
    at_all = {name: held_anchor(servers[name]) for name in ("Altes Haus", "Gewandert", "Zurück", "Weg")}
    source = words(database)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    code, report = cli("restore", target, "--into", into)
    copy = into / "pebbo.sqlite3"

    # Two words do not come back: both were said for another address than the entry has now.
    assert code == 0 and "2 server(s)" in message(report, "homes")
    kept = {
        servers["Altes Haus"].id: at_all["Altes Haus"],
        servers["Benannt"].id: home_anchor(servers["Benannt"]),
        # No longer a word. What stays can only refuse, if the entry gets that address back.
        servers["Gewandert"].id: at_all["Gewandert"],
        servers["Zurück"].id: at_all["Zurück"],
        servers["Licht"].id: home_anchor(servers["Licht"]),
        servers["Musik"].id: home_anchor(servers["Musik"]),
        servers["Weg"].id: at_all["Weg"],
    }
    assert words(copy) == kept and words(database) == source

    # The review names as the home only what counts as one, and says what Pebbo will not ask.
    status, review = cli("review", "--data-dir", into)
    shown = items(review)
    assert status == 0 and TOKEN not in json.dumps(review)
    assert sorted(name for name in shown if name.startswith("home")) == ["home-6", "home-8"]
    for number, name in enumerate(servers, 1):
        refused = name in ("Altes Haus", "Benannt", "Weg")
        assert (NO_CONTACT in message(review, f"integration-{number}")) == refused, name

    # The code is made of the withdrawal too: without it the same code releases nothing.
    reviewed_code = reviewed(cli, into)
    [row] = sql(copy, "SELECT * FROM approval_homes WHERE server_id = ?", servers["Altes Haus"].id)
    sql(copy, "DELETE FROM approval_homes WHERE server_id = ?", servers["Altes Haus"].id)
    assert cli("release", "--data-dir", into, "--reviewed", reviewed_code)[0] == 1
    sql(copy, "INSERT INTO approval_homes VALUES (?, ?, ?)", *row)
    # A withdrawal is nothing to leave out, and a refused entry is not offered as a home.
    for name in ("home-1", "home-2", "home-9"):
        with pytest.raises(SetupError, match="Cannot leave out"):
            restore.release(into, reviewed_code, [name])
    assert words(copy) == kept

    # Held back, nothing is asked: not by doctor either.
    main(["doctor", "--json", "--data-dir", str(into)])
    assert "held back" in capsys.readouterr().out
    assert home.take() == [] and elsewhere.take() == []

    # The owner leaves out a home and a whole entry, as before.
    status, _report = release(cli, into, "--without", "home-8", "--without", "integration-9")
    assert status == 0
    for name in ("Musik", "Weg"):
        del kept[servers[name].id]
    assert words(copy) == kept
    assert home.take() == [] and elsewhere.take() == []

    # Started: the withdrawn and the wrongly named entry are not asked, everything else is.
    expected = {
        "Altes Haus": REFUSED,
        "Benannt": ("error", EVERY_ENTITY, True),
        "Gewandert": CONNECTED,
        "Zurück": CONNECTED,
        "Werkstatt": CONNECTED,
        "Licht": ("connected", "", True),
        "Umgezogen": CONNECTED,
        "Musik": CONNECTED,
    }
    assert started(copy) == expected
    asked = [ASSIST, BACK, LIGHT, "/other", MUSIC]
    assert sorted(home.take()) == sorted(path for one in asked for path in home.listed(one))
    assert elsewhere.take_bearers() == [OTHER_TOKEN] * elsewhere.listing

    # Doctor says so as well, and asks the same servers as the core.
    checked = doctor._servers(copy, Report("doctor", into))
    assert [item.status for item in checked] == ["error", "error", "ok", "ok", "ok", "ok", "ok", "ok"]
    assert all("every entity" in item.message for item in checked[:2])
    assert ALL not in home.take()
    assert elsewhere.take_bearers() == [OTHER_TOKEN] * elsewhere.listing

    # The earlier entries do not get their old address back, however it is written and whatever
    # is said about the token: the change is refused, nothing is stored and nothing is asked.
    store = Store(copy)
    client = local_client(create_app(store=store))
    # A page of the restored instance sends the mark it got from it.
    mark = {restored.HEADER: client.get(ROUTE).headers[restored.HEADER]}
    as_restored = sql(copy, "SELECT * FROM mcp_servers ORDER BY id")
    for name, written in (("Gewandert", ALL), ("Zurück", "/API/MCP")):
        for more in ({}, {"token": TOKEN}, {"token": ""}, {"token": TOKEN, "home_assistant": False}):
            change = {"url": home.url(written), **more}
            back = change_shown(client, f"{ROUTE}/{servers[name].id}", change, headers=mark)
            assert back.status_code == 400 and back.json()["detail"] == EVERY_ENTITY, change
            assert TOKEN not in back.text
    assert sql(copy, "SELECT * FROM mcp_servers ORDER BY id") == as_restored and words(copy) == kept
    assert home.take() == []
    # An ordinary address that comes back is asked, and the old word for it is gone.
    change = {"url": home.url("/mcp"), "token": TOKEN}
    usual = change_shown(client, f"{ROUTE}/{servers['Umgezogen'].id}", change, headers=mark).json()
    assert usual["status"]["state"] == "connected" and not usual["home_assistant"]
    store.close()
    assert home.take() == home.listed("/mcp")

    assert started(copy) == expected
    asked = [ASSIST, BACK, LIGHT, "/mcp", MUSIC]
    assert sorted(home.take()) == sorted(path for one in asked for path in home.listed(one))
    assert elsewhere.take_bearers() == [OTHER_TOKEN] * elsewhere.listing


def test_a_change_between_restore_and_release_does_not_free_an_earlier_address(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, home: StandIn, elsewhere: StandIn
) -> None:
    servers = lived_in(database, home, elsewhere)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    assert cli("restore", target, "--into", into)[0] == 0
    copy = into / "pebbo.sqlite3"
    old, named = servers["Altes Haus"], servers["Benannt"]

    # Someone moves both entries in the held copy. The review that was read is no longer valid.
    code = reviewed(cli, into)
    for server in (old, named):
        sql(copy, "UPDATE mcp_servers SET url = ? WHERE id = ?", home.url(ASSIST), server.id)
    assert cli("release", "--data-dir", into, "--reviewed", code)[0] == 1
    status, review = cli("review", "--data-dir", into)
    assert status == 0 and "home-2" not in items(review)
    assert NO_CONTACT not in message(review, "integration-1") + message(review, "integration-2")
    assert release(cli, into)[0] == 0
    assert words(copy)[old.id] == held_anchor(old) and words(copy)[named.id] == held_anchor(named)

    # The old address comes back, written as before or in another way. Neither entry is asked
    # there or counts as the home.
    for server, written in ((old, ALL), (named, "//api/mcp")):
        sql(copy, "UPDATE mcp_servers SET url = ? WHERE id = ?", home.url(written), server.id)
    states = started(copy)
    assert states["Altes Haus"] == states["Benannt"] == REFUSED
    assert not [path for path in home.take() if every_entity(home.url(path))]


@pytest.mark.parametrize(
    "word",
    [
        "",
        "of a server that was removed",
        "withdrawn:",
        "withdrawn:of a server that was removed",
        "[]",
        "7",
        '{"url": "http://192.168.1.20:8123/api/mcp"}',
        '[7, "http://192.168.1.20:8123/api/mcp/assist", 1.5]',  # Not the address for every entity.
        '[8, "http://192.168.1.20:8123/api/mcp", 1.5]',  # Another entry.
        '[7, "http://192.168.1.20:8123/api/mcp", 2.5]',  # A later entry with the same number.
        "[7, 8123, 1.5]",
        '[7, "http://192.168.1.20:8123/api/mcp", 1.5, "more"]',
    ],
)
def test_only_an_entrys_own_word_for_every_entity_leaves_a_refusal(word: str) -> None:
    base = "http://192.168.1.20:8123/api/mcp"
    server = McpServer(7, "Haus", f"{base}/assist", "", "household", True, False, 1.5)
    earlier = McpServer(7, "Haus", base, "", "household", True, False, 1.5)
    assert refusal_of(word, server) == "" == refusal_of(f"withdrawn:{word}", server)
    # Its own word for that address, and what was left of it, both leave exactly the refusal.
    for own in (home_anchor(earlier), held_anchor(earlier)):
        assert refusal_of(own, server) == refusal_of(own, earlier) == held_anchor(earlier)


def test_what_is_left_refuses_that_address_however_it_is_written_and_nothing_else() -> None:
    base = "http://192.168.1.20:8123"
    earlier = McpServer(7, "Haus", f"{base}{ALL}", "", "household", True, False, 1.5)
    for own in (home_anchor(earlier), held_anchor(earlier)):
        for path in (ALL, *SPELLINGS, f"{ALL}?set=all"):
            assert refused_word(own, replace(earlier, url=f"{base}{path}")), path
        # Another address of the entry, and the same path on a server the word was not said for.
        for url in (
            f"{base}{ASSIST}",
            f"{base}/mcp",
            f"http://192.168.1.21:8123{ALL}",
            f"http://192.168.1.20:8124{ALL}",
        ):
            assert not refused_word(own, replace(earlier, url=url)), url
    # A word for another address of the entry, or for another entry, refuses nothing.
    usual = replace(earlier, url=f"{base}/mcp")
    later = replace(earlier, created_at=2.5)
    for other in (home_anchor(usual), home_anchor(replace(earlier, id=8)), held_anchor(later), ""):
        assert not refused_word(other, earlier), other


def reviews(report: dict[str, Any]) -> list[str]:
    return [item["message"] for item in report["items"]]


def test_a_refused_entry_is_never_shown_as_the_home(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, home: StandIn
) -> None:
    with closing(Store(database)) as store:
        store.add_person("Sam", "owner")
        for name in ("Benannt", "Altes Haus"):
            set_home(store, store.add_mcp_server(name, home.url(ALL), TOKEN), True)
        set_home(store, store.mcp_servers()[1], False)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    assert cli("restore", target, "--into", into)[0] == 0

    status, review = cli("review", "--data-dir", into)
    assert status == 0 and items(review)["home"] == "ok"
    assert not [text for text in reviews(review) if "counts as the home's Home Assistant" in text]
    assert "every device action needs the owner" in message(review, "home")
    assert NO_CONTACT in message(review, "integration-1") and NO_CONTACT in message(review, "integration-2")
    assert release(cli, into)[0] == 0
    states = started(into / "pebbo.sqlite3")
    assert states == {"Benannt": ("error", EVERY_ENTITY, True), "Altes Haus": REFUSED}
    assert home.take() == []


def test_the_review_says_that_an_unclear_address_is_not_connected(
    database: Path, data_dir: Path, target: Path, into: Path, cli: Cli, home: StandIn
) -> None:
    # Addresses a browser, Python and the system read differently, stored by an earlier version.
    hidden = "https://192.88.99.1\\@192.0.0.9/api/mcp/assist"
    with closing(Store(database)) as store:
        store.add_person("Sam", "owner")
        store.add_mcp_server("Alt", hidden, TOKEN, allow_public=True)
        store.add_mcp_server("Zahl", "http://0x7f.1/mcp", TOKEN)
        store.add_mcp_server("Licht", home.url(LIGHT), TOKEN)
    assert cli("create", target, "--data-dir", data_dir)[0] == 0
    assert cli("restore", target, "--into", into)[0] == 0

    status, review = cli("review", "--data-dir", into)
    assert status == 0 and TOKEN not in json.dumps(review)
    # What stands before the @ can be a password, so the owner has to replace it as well.
    for name, why in (("integration-1", "before the @"), ("integration-2", "more than one server")):
        assert NO_CONTACT in message(review, name) and why in message(review, name)
    assert NO_CONTACT not in message(review, "integration-3")
    # The address with a part that can be a secret is shown no more than before.
    assert "192.88.99.1" not in json.dumps(review) and "192.0.0.9" not in json.dumps(review)

    assert release(cli, into)[0] == 0
    states = started(into / "pebbo.sqlite3")
    assert states == {
        "Alt": ("error", PART_BLOCKED, False),
        "Zahl": ("error", UNCLEAR, False),
        "Licht": CONNECTED,
    }
    assert home.take() == home.listed(LIGHT)
