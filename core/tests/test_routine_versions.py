"""A decision about a routine counts only for the version the person was shown or read.

A view of the control centre or a question in the chat can be older than the routine that now has
its number: SQLite gives the number of a deleted routine out again, someone else decides at the
same time, Pebbo reads the devices for a while, the core starts again or a backup is restored.
"""

from __future__ import annotations

import asyncio
import shutil
import sqlite3
import threading
from collections.abc import Awaitable, Callable, Coroutine
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from clients import local_client
from fake_ollama import Call, Kind, tool_calls, verdict
from loguru import logger
from routine_probe import TURN_OFF
from test_routine_chat import TEACH, YES, Home, Phone, Script, home, light, mia, sara, store, unlocking

from pebbo import clock
from pebbo.app import create_app
from pebbo.presence import PresenceService
from pebbo.routines.engine import Firing, RoutineScheduler, StateChange
from pebbo.routines.schedule import next_occurrence
from pebbo.routines.storage import Routine, RoutineStatus, routine_book
from pebbo.routines.tools import NOTHING_OPEN
from pebbo.store import Person, Store
from pebbo.tools.registry import ToolContext, ToolRegistry

__all__ = ["home", "mia", "sara", "store"]  # The fixtures of the chat tests.

DISCARD: Call = ("discard_routine", {})
View = dict[str, Any]


def sql(store: Store, statement: str, *values: object) -> None:
    db, lock = store.extension("")
    with lock, db:
        db.execute(statement, values)


def put(store: Store, person: Person, status: RoutineStatus, name: str = "Alt", **more: Any) -> Routine:
    """A routine as it is stored. One that is a draft waits for the owner."""
    book = routine_book(store)
    trigger = more.pop("trigger", {"type": "time", "at": "07:00", "weekdays": []})
    actions = [{"type": "say", "text": name}]
    routine = book.add(
        person.id, name, "", trigger, [], actions, status=status, cooldown_minutes=15, daily_limit=6, **more
    )
    if status == "draft":
        sql(store, "UPDATE routines SET confirmed_at = 1 WHERE id = ?", routine.id)
    return routine


def drop(store: Store, number: int) -> None:
    sql(store, "DELETE FROM routines WHERE id = ?", number)


def views(client: Any) -> list[View]:
    listed: list[View] = client.get("/api/control/routines").json()
    return listed


def decide(client: Any, view: View, action: str) -> Any:
    """What the control centre sends when someone uses a button of this view."""
    url = f"/api/control/routines/{view['id']}"
    shown = {"version": view["version"]} if "version" in view else {}
    if action == "delete":
        return client.request("DELETE", url, params=shown)
    if action == "pause":
        return client.post(f"{url}/status", json={"status": "paused", **shown})
    # For a paused routine without a valid approval the button is an approval and says so.
    wanted = {"status": "active", "approve": view["approval_missing"]}
    return client.post(f"{url}/status", json={**wanted, **shown})


def stored(store: Store) -> list[tuple[str, str, int | None]]:
    return [(r.name, r.status, r.approved_by) for r in routine_book(store).routines()]


def grants(store: Store) -> int:
    db, lock = store.extension("")
    with lock:
        return int(db.execute("SELECT COUNT(*) FROM approval_grants").fetchone()[0])


ACTIONS: list[tuple[str, RoutineStatus]] = [
    ("approve", "draft"),
    ("pause", "active"),
    ("resume", "paused"),
    ("delete", "active"),
]


# The control centre ---------------------------------------------------------------


@pytest.mark.parametrize(("action", "status"), ACTIONS)
def test_an_old_view_does_not_decide_about_a_routine_that_got_its_number(
    store: Store, sara: Person, mia: Person, action: str, status: RoutineStatus
) -> None:
    client = local_client(create_app(store=store))
    first = put(store, mia, status, needs_owner=True)
    [old] = views(client)
    drop(store, first.id)
    second = put(store, mia, status, "Neu", needs_owner=True)
    assert second.id == first.id, "SQLite gives the number out again"

    answer = decide(client, old, action)

    assert answer.status_code == 409 and "nicht mehr aktuell" in answer.json()["detail"]
    assert "Lade die Seite neu" in answer.json()["detail"]
    assert stored(store) == [("Neu", status, None)]
    # What is listed now can be decided.
    assert decide(client, views(client)[0], action).is_success


@pytest.mark.parametrize(("action", "status"), ACTIONS)
def test_a_client_that_does_not_say_what_it_showed_decides_nothing(
    store: Store, sara: Person, mia: Person, action: str, status: RoutineStatus
) -> None:
    client = local_client(create_app(store=store))
    put(store, mia, status, needs_owner=True)
    [view] = views(client)
    view.pop("version", None)

    answer = decide(client, view, action)

    assert answer.status_code == 409 and "Lade sie bitte neu" in answer.json()["detail"]
    assert stored(store) == [("Alt", status, None)]


def test_a_view_from_before_another_decision_changes_nothing(store: Store, mia: Person, sara: Person) -> None:
    client = local_client(create_app(store=store))
    put(store, mia, "paused")
    [old] = views(client)
    # Another window resumes the routine and pauses it again on purpose.
    decide(client, views(client)[0], "resume")
    decide(client, views(client)[0], "pause")

    assert decide(client, old, "resume").status_code == 409
    assert decide(client, old, "delete").status_code == 409
    assert stored(store) == [("Alt", "paused", None)]


def test_the_words_that_were_shown_are_part_of_the_version(store: Store, sara: Person, mia: Person) -> None:
    client = local_client(create_app(store=store))
    put(store, mia, "draft", needs_owner=True, trigger={"type": "arrive", "who": sara.id})
    [old] = views(client)
    assert "Sara" in old["description"]
    # The stored routine is the same, but it now reads "wenn Nora heimkommt".
    sql(store, "UPDATE people SET name = 'Nora' WHERE id = ?", sara.id)

    assert decide(client, old, "approve").status_code == 409
    assert stored(store) == [("Alt", "draft", None)]
    assert decide(client, views(client)[0], "approve").status_code == 200


def test_a_run_does_not_make_a_view_old(store: Store, sara: Person, mia: Person) -> None:
    client = local_client(create_app(store=store))
    routine = put(store, mia, "active")
    [view] = views(client)
    routine_book(store).record_run(routine, "", [], [], "done")

    assert decide(client, view, "pause").json()["status"] == "paused"


def test_two_decisions_about_one_version_do_not_both_count(store: Store, mia: Person) -> None:
    book = routine_book(store)
    shown = put(store, mia, "active")
    start, won = threading.Barrier(8), []

    def use(number: int) -> None:
        start.wait()
        won.append(bool(book.delete(shown) if number % 2 else book.set_status(shown, "paused")))

    threads = [threading.Thread(target=use, args=(number,)) for number in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert won.count(True) == 1


# While the devices are read -------------------------------------------------------


def while_reading(home: Home, happens: Callable[[], object]) -> None:
    """Let something happen once while an approval reads the devices."""
    overview, waiting = home.devices.overview, [happens]

    async def slow(source: str, *, fresh: bool = False) -> Any:
        await asyncio.sleep(0)
        if fresh and waiting:
            waiting.pop()()
        return await overview(source, fresh=fresh)

    home.devices.overview = slow  # type: ignore[method-assign]


def waiting_unlock(home: Home, person: Person) -> Routine:
    """A routine for the front door that waits for the owner in the control centre."""
    phone = home.phone(person)
    phone.says("Schliess um vier die Haustür auf", TEACH, routine=unlocking())
    phone.says("Ja", YES)
    assert home.only().waiting_for_owner
    return home.only()


def refuse_it(home: Home, routine: Routine) -> None:
    drop(home.store, routine.id)


def replace_it(home: Home, routine: Routine) -> None:
    drop(home.store, routine.id)
    copy = put(home.store, Person(routine.person_id, "", "child", True, 0), "draft", "Neu", needs_owner=True)
    assert copy.id == routine.id


def rename(home: Home, routine: Routine) -> None:
    sql(home.store, "UPDATE routines SET name = 'Neu' WHERE id = ?", routine.id)


def lose_the_owner(home: Home, _routine: Routine) -> None:
    sql(home.store, "UPDATE people SET role = 'adult' WHERE role = 'owner'")


@pytest.mark.parametrize("meanwhile", [refuse_it, replace_it, rename, lose_the_owner])
def test_an_approval_does_not_outlive_a_change_while_the_devices_are_read(
    home: Home, sara: Person, mia: Person, meanwhile: Callable[[Home, Routine], None]
) -> None:
    routine = waiting_unlock(home, mia)
    [view] = views(home.client)
    while_reading(home, lambda: meanwhile(home, routine))

    answer = decide(home.client, view, "approve")

    assert answer.status_code == (404 if meanwhile is refuse_it else 409), answer.text
    assert all((status, by) == ("draft", None) for _name, status, by in stored(home.store))
    assert grants(home.store) == 0
    home.at("16:00")
    assert not home.switched


def test_nothing_is_approved_before_the_devices_were_read(home: Home, sara: Person, mia: Person) -> None:
    waiting_unlock(home, mia)
    seen: list[str] = []
    while_reading(home, lambda: seen.extend(home.statuses()))

    assert decide(home.client, views(home.client)[0], "approve").status_code == 200

    assert seen == ["draft"] and home.statuses() == ["active"]
    home.at("16:00")
    assert home.switched == [("Haustür", "unlocked")]


def test_of_two_approvals_at_the_same_time_one_counts(home: Home, sara: Person, mia: Person) -> None:
    waiting_unlock(home, mia)
    [view] = views(home.client)
    answers: list[int] = []

    def other_window() -> None:
        thread = threading.Thread(
            target=lambda: answers.append(decide(home.client, view, "approve").status_code)
        )
        thread.start()
        thread.join()

    while_reading(home, other_window)
    answers.append(decide(home.client, view, "approve").status_code)

    assert answers == [200, 409] and home.only().approved_by == sara.id and grants(home.store) == 1


@pytest.mark.parametrize("table", ["routines", "approval_grants", "approval_audit"])
def test_an_approval_that_cannot_be_stored_leaves_everything_as_it_was(
    home: Home, sara: Person, mia: Person, table: str
) -> None:
    waiting_unlock(home, mia)
    [view] = views(home.client)
    what = "UPDATE" if table == "routines" else "INSERT"
    sql(home.store, f"CREATE TRIGGER full BEFORE {what} ON {table} BEGIN SELECT RAISE(ABORT, 'full'); END")

    with pytest.raises(sqlite3.IntegrityError):
        decide(home.client, view, "approve")

    assert home.only().waiting_for_owner and home.only().approved_by is None and grants(home.store) == 0
    # The view is still what it was, so the same yes counts once the disk has room again.
    sql(home.store, "DROP TRIGGER full")
    assert decide(home.client, view, "approve").status_code == 200
    assert home.only().approved_by == sara.id and grants(home.store) == 1


# Restart, restored backups and older databases --------------------------------------


def test_a_view_does_not_outlive_the_core_that_showed_it(tmp_path: Path) -> None:
    # A backup is restored while the core is stopped, so a view from before never fits after it.
    file, backup = tmp_path / "pebbo.sqlite3", tmp_path / "backup.sqlite3"
    store = Store(file)
    mia = store.add_person("Mia", "child")
    store.add_person("Sara", "owner")
    put(store, mia, "draft", needs_owner=True)
    before = views(local_client(create_app(store=store)))[0]
    store.close()
    shutil.copy(file, backup)

    store = Store(file)
    client = local_client(create_app(store=store))
    assert decide(client, before, "approve").status_code == 409, "the core started again"
    drop(store, before["id"])
    put(store, mia, "draft", "Neu", needs_owner=True)
    after = views(client)[0]
    store.close()
    shutil.copy(backup, file)

    store = Store(file)
    client = local_client(create_app(store=store))
    for old in (before, after):
        assert decide(client, old, "approve").status_code == 409
    assert stored(store) == [("Alt", "draft", None)]
    assert decide(client, views(client)[0], "approve").status_code == 200
    store.close()


BEFORE_VERSIONS = """
CREATE TABLE routines (
    id INTEGER PRIMARY KEY,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    text TEXT NOT NULL,
    trigger TEXT NOT NULL,
    conditions TEXT NOT NULL,
    actions TEXT NOT NULL,
    report INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN ('draft', 'active', 'paused')),
    needs_owner INTEGER NOT NULL DEFAULT 0,
    confirmed_at REAL,
    approved_by INTEGER REFERENCES people(id) ON DELETE SET NULL,
    cooldown_minutes INTEGER NOT NULL,
    daily_limit INTEGER NOT NULL,
    created_at REAL NOT NULL,
    last_run_at REAL
)
"""


def test_routines_from_before_versions_existed_can_be_decided(tmp_path: Path) -> None:
    file = tmp_path / "pebbo.sqlite3"
    store = Store(file)
    mia = store.add_person("Mia", "child")
    store.add_person("Sara", "owner")
    for name in ("Eins", "Zwei"):
        put(store, mia, "draft", name, needs_owner=True)
    store.close()
    old = sqlite3.connect(file)
    with old:
        columns = "id, person_id, name, text, trigger, conditions, actions, report, status, needs_owner, "
        columns += "confirmed_at, approved_by, cooldown_minutes, daily_limit, created_at, last_run_at"
        old.execute("ALTER TABLE routines RENAME TO newer")
        old.execute(BEFORE_VERSIONS)
        old.execute(f"INSERT INTO routines SELECT {columns} FROM newer")  # noqa: S608
        old.execute("DROP TABLE newer")
    old.close()

    store = Store(file)
    client = local_client(create_app(store=store))
    one, two = views(client)
    assert one.get("version") and two.get("version") and one["version"] != two["version"]
    assert decide(client, {**one, "version": ""}, "approve").status_code == 409
    assert decide(client, {**one, "version": two["version"]}, "approve").status_code == 409
    assert decide(client, one, "approve").status_code == 200
    assert [status for _name, status, _by in stored(store)] == ["active", "draft"]
    store.close()


# The chat of a paired phone ---------------------------------------------------------


def gone_and_reused(home: Home, other: Phone) -> Callable[[], None]:
    """The open draft goes, for example in the control centre, and another person's gets its number."""

    def happens() -> None:
        [draft] = home.book.routines()
        drop(home.store, draft.id)
        script = home.script
        other.says("Mach abends Licht", TEACH, routine=light("19:00", name="Fremd"))
        home.script = script
        assert home.only().id == draft.id
        assert home.only().name == "Fremd"

    return happens


@pytest.mark.parametrize(
    ("said", "call", "consent"),
    [
        ("Ja, passt", YES, "zustimmung"),
        ("Nein", YES, "ablehnung"),
        ("Nein, lass das", DISCARD, "zustimmung"),
        ("Lieber um acht", TEACH, "zustimmung"),
        ("Ja, aber um acht", YES, "anderes"),
        ("Hm", YES, RuntimeError("synthetic failure")),
    ],
)
def test_an_answer_never_reaches_another_persons_draft_with_the_same_number(
    home: Home, sara: Person, mia: Person, said: str, call: Call, consent: Any
) -> None:
    phone, mias = home.phone(sara), home.phone(mia)
    phone.says("Mach morgens Licht", TEACH, routine=light())
    gone_and_reused(home, mias)()

    reply = phone.says(said, call, consent=consent, routine=light("08:00"))

    assert "Fremd" not in reply and "19:00" not in reply
    [fremd] = [r for r in home.book.routines() if r.name == "Fremd"]
    assert (fremd.status, fremd.confirmed_at, fremd.person_id) == ("draft", None, mia.id)
    assert mias.says("Ja", YES) == "Gespeichert: «Fremd» gilt ab jetzt."


@pytest.mark.parametrize("late", [False, True])
def test_a_yes_does_not_count_for_words_that_were_not_read_out(
    home: Home, sara: Person, mia: Person, late: bool
) -> None:
    phone = home.phone(sara)
    phone.says("Wenn Mia kommt, mach Licht", TEACH, routine=light(trigger={"type": "arrive", "who": "Mia"}))

    def renamed() -> None:
        sql(home.store, "UPDATE people SET name = 'Nora' WHERE id = ?", mia.id)

    if late:
        meanwhile(home, "consent", renamed)
    else:
        renamed()
    said = phone.says("Ja", YES)

    assert said.startswith("Zur Sicherheit noch einmal: Jeden Tag, wenn Nora") and home.statuses() == [
        "draft"
    ]
    assert phone.says("Ja", YES).startswith("Gespeichert") and home.statuses() == ["active"]


@pytest.mark.parametrize("consent", ["zustimmung", "ablehnung"])
def test_a_draft_replaced_during_the_second_look_is_neither_saved_nor_discarded(
    home: Home, sara: Person, mia: Person, consent: str
) -> None:
    phone = home.phone(sara)
    phone.says("Mach morgens Licht", TEACH, routine=light())
    meanwhile(home, "consent", lambda: replace_it(home, home.only()))

    assert phone.says("Hm", YES, consent=consent) == NOTHING_OPEN
    assert stored(home.store) == [("Neu", "draft", None)]


def meanwhile(home: Home, step: Kind, happens: Callable[[], object]) -> None:
    """Let something happen once while the model thinks about ``step``."""
    think, waiting = home.ollama.brain, [happens]

    def slowly(kind: Kind, body: dict[str, Any]) -> dict[str, Any]:
        if kind == step and waiting:
            waiting.pop()()
        return think(kind, body)

    home.ollama.brain = slowly


def saved(home: Home, phone: Phone) -> Routine:
    phone.says("Mach morgens Licht", TEACH, routine=light())
    phone.says("Ja", YES)
    assert home.statuses() == ["active"]
    return home.only()


@pytest.mark.parametrize("late", [False, True])
def test_a_yes_to_deleting_is_only_for_the_routine_that_was_read(
    home: Home, sara: Person, late: bool
) -> None:
    phone = home.phone(sara)
    routine = saved(home, phone)
    phone.says("Lösch sie", DISCARD)

    def replaced() -> None:
        drop(home.store, routine.id)
        assert put(home.store, sara, "active", "Neu").id == routine.id

    if late:
        meanwhile(home, "consent", replaced)
    else:
        replaced()
    said = phone.says("Ja, weg damit", YES)

    assert "geändert" in said and stored(home.store) == [("Neu", "active", None)]
    assert phone.says("Ja", YES) == NOTHING_OPEN


@pytest.mark.parametrize("resume", [False, True])
def test_a_routine_replaced_during_the_second_look_is_not_paused_or_resumed(
    home: Home, sara: Person, resume: bool
) -> None:
    phone = home.phone(sara)
    drop(home.store, saved(home, phone).id)
    status: RoutineStatus = "paused" if resume else "active"
    routine = put(home.store, sara, status)

    def replaced() -> None:
        drop(home.store, routine.id)
        assert put(home.store, sara, status, "Neu").id == routine.id

    meanwhile(home, "consent", replaced)
    said = phone.says("Die alte", ("pause_routine", {"name": "Alt", "resume": resume}), consent="bitte")

    assert "geändert" in said and stored(home.store) == [("Neu", status, None)]


@pytest.mark.parametrize("same_time", [False, True])
def test_sie_is_not_a_routine_that_got_the_number(home: Home, sara: Person, same_time: bool) -> None:
    phone = home.phone(sara)
    routine = saved(home, phone)
    drop(home.store, routine.id)
    assert put(home.store, sara, "active", "Neu").id == routine.id
    if same_time:
        sql(home.store, "UPDATE routines SET created_at = ?", routine.created_at)

    said = phone.says("Pausier sie", ("pause_routine", {"name": ""}), consent="bitte")

    assert said == "Welche Routine meinst du: «Neu»?" and home.statuses() == ["active"]


def test_sie_is_still_the_routine_after_the_owner_approved_it(home: Home, sara: Person, mia: Person) -> None:
    mias = home.phone(mia)
    mias.says("Schliess um vier die Haustür auf", TEACH, routine=unlocking())
    mias.says("Ja", YES)
    assert home.approve().status_code == 200

    said = mias.says("Pausier sie", ("pause_routine", {"name": ""}), consent="bitte")

    assert said == "«Haustür auf» ist pausiert."


def unpair(home: Home, _routine: Routine) -> None:
    for phone in home.store.phones():
        home.store.remove_phone(phone.id)


@pytest.mark.parametrize("change", [refuse_it, replace_it, rename, lose_the_owner, unpair])
def test_a_yes_in_the_chat_approves_nothing_that_changed_while_the_devices_are_read(
    home: Home, sara: Person, change: Callable[[Home, Routine], None]
) -> None:
    phone = home.phone(sara)
    phone.says("Schliess um vier die Haustür auf", TEACH, routine=unlocking())
    draft = home.only()
    read: list[bool] = []
    while_reading(home, lambda: read.append(True) or change(home, draft))  # type: ignore[func-returns-value]

    if change is unpair:
        home.script = Script(decide=tool_calls(YES), consent=verdict("zustimmung"))
        answer = home.client.post(
            "/api/app/chat", json={"text": "Ja"}, headers={"Authorization": f"Bearer {phone.token}"}
        )
        assert answer.status_code == 401
    else:
        assert "freigegeben:" not in phone.says("Ja, gib sie frei", YES)

    assert read, "the yes got as far as reading the devices"
    assert all((status, by) == ("draft", None) for _name, status, by in stored(home.store))
    assert grants(home.store) == 0
    home.at("16:00")
    assert not home.switched


# Runs ---------------------------------------------------------------------------------


def test_a_start_meant_for_a_deleted_routine_does_not_start_the_one_with_its_number(
    home: Home, sara: Person
) -> None:
    old = put(home.store, sara, "active")
    drop(home.store, old.id)
    new = put(home.store, sara, "active", "Neu", trigger={"type": "time", "at": "20:00", "weekdays": []})
    assert new.id == old.id

    assert asyncio.run(home.scheduler.engine.fire(old, Firing("Jeden Tag um 07:00", by_clock=True))) is None
    assert home.spoken == [] and home.book.runs() == []


async def approved_unlock(home: Home, owner: Person, name: str, *before: dict[str, Any]) -> Routine:
    """A routine that unlocks the front door at four, approved by the owner as it is now."""
    arguments = {"name": "Haustür"}
    spoken = home.registry.preview(TURN_OFF, arguments).text
    door = {"type": "tool", "tool": TURN_OFF, "arguments": arguments, "guarded": True, "spoken": spoken}
    routine = home.book.add(
        owner.id,
        name,
        "",
        {"type": "time", "at": "16:00", "weekdays": []},
        [],
        [*before, door],
        needs_owner=True,
        cooldown_minutes=15,
        daily_limit=6,
    )
    return await approve_again(home, owner, routine)


async def approve_again(home: Home, owner: Person, routine: Routine) -> Routine:
    active = await home.approvals.approve_routine(routine, lambda: home.store.person(owner.id))
    assert active is not None and active.status == "active"
    return active


Change = Callable[[Home, Person, Routine], Coroutine[Any, Any, None]]


async def replaced(home: Home, owner: Person, old: Routine) -> None:
    drop(home.store, old.id)
    new = await approved_unlock(home, owner, "Neu")
    assert new.id == old.id and new.trigger == old.trigger


async def replaced_at_the_same_moment(home: Home, owner: Person, old: Routine) -> None:
    await replaced(home, owner, old)
    # The clock of the computer was set back.
    sql(home.store, "UPDATE routines SET created_at = ? WHERE id = ?", old.created_at, old.id)
    [new] = [routine for routine in home.book.routines() if routine.id == old.id]
    await approved_anew(home, owner, new)


async def approved_anew(home: Home, owner: Person, old: Routine) -> None:
    paused = home.book.set_status(old, "paused")
    assert paused is not None
    await approve_again(home, owner, paused)


def while_speaking(home: Home, happens: Callable[[], Awaitable[None]]) -> None:
    """Let something happen once while a routine says something."""
    waiting = [happens]

    async def slow(text: str, _allowed: Callable[[], bool]) -> bool:
        home.spoken.append(text)
        if waiting:
            await waiting.pop()()
        return True

    home.scheduler.engine.speak = slow


FOUR = {"type": "time", "at": "16:00", "weekdays": []}


@pytest.mark.parametrize("change", [replaced, replaced_at_the_same_moment, approved_anew])
def test_a_start_is_not_passed_on_while_an_earlier_routine_runs(
    home: Home, sara: Person, change: Change
) -> None:
    # Both are due at four. The first one takes a while, in which the second one changes.
    put(home.store, sara, "active", "Vorher", trigger=FOUR)
    old = asyncio.run(approved_unlock(home, sara, "Alt"))
    while_speaking(home, lambda: change(home, sara, old))

    home.at("16:00")

    assert home.spoken == ["Vorher"] and not home.switched
    assert home.book.runs(old.id) == [], "nobody approved this start"
    # Its own next date is not affected.
    home.at("16:00", day=2)
    assert home.switched == [("Haustür", "unlocked")]
    assert [run.result for run in home.book.runs(old.id)] == ["done"]


@pytest.mark.parametrize("change", [replaced, approved_anew])
def test_a_start_is_not_passed_on_while_the_routine_is_checked(
    home: Home, sara: Person, change: Change
) -> None:
    old = asyncio.run(approved_unlock(home, sara, "Alt", {"type": "say", "text": "Offen"}))
    context, waiting = home.registry.context, [change]

    async def slow(asked: ToolContext) -> list[str]:
        if waiting:
            await waiting.pop()(home, sara, old)
        return await context(asked)

    home.registry.context = slow  # type: ignore[method-assign, assignment]
    home.at("16:00")

    assert not waiting and home.spoken == [] and not home.switched and home.book.runs(old.id) == []
    home.at("16:00", day=2)
    assert home.switched == [("Haustür", "unlocked")]


def test_a_running_routine_does_not_use_the_approval_of_the_one_with_its_number(
    home: Home, sara: Person
) -> None:
    old = asyncio.run(approved_unlock(home, sara, "Alt", {"type": "say", "text": "Offen"}))
    while_speaking(home, lambda: replaced(home, sara, old))

    home.at("16:00")

    assert home.spoken == ["Offen"] and not home.switched
    # Nor does it ask for an approval in the name of the routine that has its number now.
    assert [found for found in home.approvals.visible(None) if found.status == "pending"] == []
    # The step does not even reach the approvals. They would refuse it, see test_approvals.py.
    assert [entry.event for entry in home.approvals.audit(10)] == ["routine", "routine"]
    home.at("16:00", day=2)
    assert home.switched == [("Haustür", "unlocked")]


# The run log ----------------------------------------------------------------------------


async def deleted(home: Home, _owner: Person, old: Routine) -> None:
    drop(home.store, old.id)


async def replaced_by_a_greeting(home: Home, owner: Person, old: Routine) -> None:
    drop(home.store, old.id)
    say, trigger = {"type": "say", "text": "Neu"}, {"type": "time", "at": "16:05", "weekdays": []}
    new = home.book.add(
        owner.id, "Neu", "", trigger, [], [say], status="active", cooldown_minutes=15, daily_limit=1
    )
    assert new.id == old.id


async def paused(home: Home, _owner: Person, old: Routine) -> None:
    assert home.book.set_status(old, "paused")


def test_a_routine_deleted_during_its_run_does_not_stop_the_others(home: Home, sara: Person) -> None:
    last = put(home.store, sara, "active", "Danach", trigger=FOUR)
    first = put(home.store, sara, "active", "Weg", trigger=FOUR)
    # The one that goes has to run first.
    sql(home.store, "UPDATE routines SET id = 99 WHERE id = ?", last.id)
    while_speaking(home, lambda: deleted(home, sara, first))

    home.at("16:00")

    assert home.spoken == ["Weg", "Danach"]
    assert [(run.routine_id, run.result) for run in home.book.runs()] == [(99, "done")]


def test_a_run_leaves_nothing_to_the_routine_that_got_the_number(home: Home, sara: Person) -> None:
    old = put(home.store, sara, "active", trigger=FOUR)
    while_speaking(home, lambda: replaced_by_a_greeting(home, sara, old))

    home.at("16:00")

    assert home.book.runs() == [] and home.only().last_run_at is None
    # Neither the gap between runs nor the limit for the day is used up.
    home.at("16:05")
    assert home.spoken == ["Alt", "Neu"] and [run.result for run in home.book.runs()] == ["done"]


def test_a_routine_paused_during_its_run_keeps_the_run(home: Home, sara: Person) -> None:
    routine = put(home.store, sara, "active", trigger=FOUR)
    while_speaking(home, lambda: paused(home, sara, routine))

    home.at("16:00")

    assert home.statuses() == ["paused"] and home.only().last_run_at is not None
    assert [run.result for run in home.book.runs(routine.id)] == ["done"]


@pytest.mark.parametrize("change", [deleted, replaced_by_a_greeting])
def test_a_dry_run_of_a_routine_that_is_gone_is_not_shown(home: Home, sara: Person, change: Change) -> None:
    old = asyncio.run(approved_unlock(home, sara, "Alt"))
    context, waiting = home.registry.context, [change]

    async def slow(asked: ToolContext) -> list[str]:
        if waiting:
            await waiting.pop()(home, sara, old)
        return await context(asked)

    home.registry.context = slow  # type: ignore[method-assign, assignment]

    assert home.client.post(f"/api/control/routines/{old.id}/test").status_code == 404
    assert not waiting and home.book.runs() == []


# Times and events from before a change ----------------------------------------------------


class Wall:
    """The clock of the computer as the routine tables see it, and the checks of the scheduler."""

    def __init__(self, scheduler: RoutineScheduler, monkeypatch: pytest.MonkeyPatch) -> None:
        self.scheduler, self.stamp = scheduler, 0.0
        monkeypatch.setattr("pebbo.routines.storage.time", SimpleNamespace(time=lambda: self.stamp))

    def set(self, moment: datetime) -> None:
        self.stamp = moment.timestamp()

    def tick(self, moment: datetime) -> list[str]:
        self.set(moment)
        return [run.result for run in asyncio.run(self.scheduler.tick(moment))]


def tomorrow(text: str) -> datetime:
    hour, minute, second = (int(part) for part in text.split(":"))
    day = clock.now() + timedelta(days=1)
    return day.replace(hour=hour, minute=minute, second=second, microsecond=0)


@pytest.fixture
def wall(home: Home, monkeypatch: pytest.MonkeyPatch) -> Wall:
    wall = Wall(home.scheduler, monkeypatch)
    wall.set(tomorrow("12:00:00"))
    return wall


async def approved_first(home: Home, owner: Person, old: Routine) -> None:
    """The routine before was only a draft."""
    await approve_again(home, owner, old)


def before_change(home: Home, owner: Person, change: Change) -> Routine:
    routine = asyncio.run(approved_unlock(home, owner, "Alt"))
    if change is approved_first:
        sql(home.store, "UPDATE routines SET status = 'draft', approved_by = NULL WHERE id = ?", routine.id)
        return home.only()
    return routine


CHANGES = [approved_first, approved_anew, replaced]


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize(
    ("changed", "checked"),
    [("16:00:00", "16:00:02"), ("16:00:01", "16:00:02"), ("16:04:00", "16:05:00")],
)
def test_a_time_that_had_passed_does_not_start_what_was_approved_after_it(
    home: Home, sara: Person, wall: Wall, change: Change, changed: str, checked: str
) -> None:
    old = before_change(home, sara, change)
    wall.tick(tomorrow("15:59:57"))
    wall.set(tomorrow(changed))
    asyncio.run(change(home, sara, old))

    assert wall.tick(tomorrow(checked)) == [] and wall.tick(tomorrow("16:05:05")) == []
    assert not home.switched and home.book.runs() == []

    # The next date is the first one after the approval.
    wall.tick(tomorrow("15:59:57") + timedelta(days=1))
    assert wall.tick(tomorrow("16:00:02") + timedelta(days=1)) == ["done"]
    assert home.switched == [("Haustür", "unlocked")]


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("checked", ["16:00:00", "16:00:02", "16:05:00"])
def test_an_approval_right_before_the_time_counts(
    home: Home, sara: Person, wall: Wall, change: Change, checked: str
) -> None:
    old = before_change(home, sara, change)
    wall.tick(tomorrow("15:59:57"))
    wall.set(tomorrow("15:59:58"))
    asyncio.run(change(home, sara, old))

    assert wall.tick(tomorrow(checked)) == ["done"] and home.switched == [("Haustür", "unlocked")]
    assert wall.tick(tomorrow("16:05:05")) == []


def test_a_routine_approved_while_an_earlier_one_runs_waits_for_its_next_time(
    home: Home, sara: Person, wall: Wall
) -> None:
    old = before_change(home, sara, approved_first)
    put(home.store, sara, "active", "Vorher", trigger={**FOUR, "at": "15:59"})
    wall.tick(tomorrow("15:58:57"))

    async def later() -> None:
        wall.set(tomorrow("16:03:00"))
        await approve_again(home, sara, old)

    while_speaking(home, later)
    assert wall.tick(tomorrow("15:59:02")) == ["done"]

    # The check before this one began at 15:59:02 and took four minutes.
    assert wall.tick(tomorrow("16:03:05")) == [] and not home.switched


@pytest.mark.parametrize("kind", ["sunrise", "sunset"])
@pytest.mark.parametrize(("seconds", "expected"), [(-1, ["done"]), (0, []), (1, [])])
def test_the_sun_starts_only_what_was_active_before(
    home: Home,
    sara: Person,
    wall: Wall,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    seconds: int,
    expected: list[str],
) -> None:
    monkeypatch.setenv("PEBBO_LATITUDE", "47")
    monkeypatch.setenv("PEBBO_LONGITUDE", "8")
    routine = put(home.store, sara, "paused", trigger={"type": kind, "offset_minutes": 10, "weekdays": []})
    due = next_occurrence(routine, tomorrow("12:00:00"), days_ahead=1, backup_at=None)
    assert due is not None
    wall.tick(due - timedelta(seconds=3))
    wall.set(due + timedelta(seconds=seconds))
    assert home.book.set_status(routine, "active")

    assert wall.tick(due + timedelta(seconds=2)) == expected


@pytest.mark.parametrize(
    ("at", "before", "changed", "checked", "expected"),
    [
        # In March 02:55 does not exist: the clock goes from 02:00 to 03:00.
        ("02:55", "2027-03-28T00:59:57Z", "2027-03-28T01:00:01Z", "2027-03-28T01:00:02Z", []),
        ("02:55", "2027-03-28T00:59:57Z", "2027-03-28T00:59:58Z", "2027-03-28T01:00:02Z", ["done"]),
        # In October it comes twice, here for the second time.
        ("02:30", "2027-10-31T01:29:57Z", "2027-10-31T01:30:01Z", "2027-10-31T01:30:02Z", []),
        ("02:30", "2027-10-31T01:29:57Z", "2027-10-31T01:29:58Z", "2027-10-31T01:30:02Z", ["done"]),
    ],
)
def test_the_nights_in_which_the_clock_changes(
    home: Home,
    sara: Person,
    wall: Wall,
    at: str,
    before: str,
    changed: str,
    checked: str,
    expected: list[str],
) -> None:
    def local(text: str) -> datetime:
        return datetime.fromisoformat(text).astimezone(clock.timezone())

    routine = put(home.store, sara, "paused", trigger={**FOUR, "at": at})
    wall.tick(local(before))
    wall.set(local(changed))
    assert home.book.set_status(routine, "active")

    assert wall.tick(local(checked)) == expected


def test_a_change_from_a_clock_that_was_ahead_does_not_silence_the_routine(
    home: Home, sara: Person, wall: Wall
) -> None:
    routine = put(home.store, sara, "paused", trigger=FOUR)
    wall.tick(tomorrow("15:59:57"))
    wall.set(tomorrow("12:00:00") + timedelta(days=400))
    assert home.book.set_status(routine, "active")

    # The clock is right again. The time that had passed is still not made up for.
    assert wall.tick(tomorrow("16:00:02")) == []
    wall.tick(tomorrow("15:59:57") + timedelta(days=1))
    assert wall.tick(tomorrow("16:00:02") + timedelta(days=1)) == ["done"]


def test_when_a_routine_was_changed_outlives_the_core(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "pebbo.sqlite3"
    store = Store(file)
    sara = store.add_person("Sara", "owner")
    wall = Wall(RoutineScheduler(store, ToolRegistry()), monkeypatch)
    wall.set(tomorrow("15:59:50"))
    early = put(store, sara, "active", "Früh", trigger=FOUR)
    wall.set(tomorrow("16:00:01"))
    late = put(store, sara, "active", "Spät", trigger=FOUR)
    store.close()

    store = Store(file)
    [first, second] = routine_book(store).routines()
    assert first.version != early.version and second.version != late.version
    assert (first.changed_at, second.changed_at) == (early.changed_at, late.changed_at)
    # The first check of a core starts nothing, however long the core was away.
    wall = Wall(RoutineScheduler(store, ToolRegistry()), monkeypatch)
    assert wall.tick(tomorrow("16:00:03")) == [] and wall.tick(tomorrow("16:00:08")) == []
    store.close()


def test_a_routine_from_before_changes_had_a_time_still_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "pebbo.sqlite3"
    store = Store(file)
    put(store, store.add_person("Sara", "owner"), "active", trigger=FOUR)
    sql(store, "ALTER TABLE routines DROP COLUMN changed_at")
    store.close()

    store = Store(file)
    wall = Wall(RoutineScheduler(store, ToolRegistry(), presence=PresenceService()), monkeypatch)
    wall.tick(tomorrow("15:59:57"))
    # Without a Pebbo that could say it, the run itself fails.
    assert wall.tick(tomorrow("16:00:02")) == ["failed"]

    [routine] = routine_book(store).routines()
    paused = routine_book(store).set_status(routine, "paused")
    assert paused is not None and paused.changed_at == wall.stamp
    store.close()


class Door:
    """A source of device states with one door."""

    opens: Callable[[], None]

    async def get_state(self, entity: str) -> str | None:
        return None

    def subscribe(self, listener: Callable[[StateChange], None]) -> None:
        self.opens = lambda: listener(StateChange("binary_sensor.door", "off", "on"))


@pytest.mark.parametrize("trigger", ["arrive", "device"])
@pytest.mark.parametrize("change", ["approved", "again", "replaced", "none"])
def test_an_event_starts_only_what_was_active_when_it_happened(
    home: Home, sara: Person, trigger: str, change: str
) -> None:
    door = Door()
    home.scheduler.add_state_source(door)
    what = {"type": "arrive", "who": "anyone"}
    if trigger == "device":
        what = {"type": "device", "entity": "binary_sensor.door", "to": "on"}
    routine = put(home.store, sara, "paused" if change == "approved" else "active", trigger=what)

    def happens() -> None:
        if trigger == "device":
            door.opens()
        else:
            home.scheduler.engine.presence.heard(sara.id)

    happens()
    if change == "again":
        paused = home.book.set_status(routine, "paused")
        assert paused is not None and home.book.set_status(paused, "active")
    elif change == "approved":
        assert home.book.set_status(routine, "active")
    elif change == "replaced":
        drop(home.store, routine.id)
        assert put(home.store, sara, "active", "Neu", trigger=what).id == routine.id

    runs = asyncio.run(home.scheduler.tick())
    assert len(runs) == (1 if change == "none" else 0)

    # The next event is for the routine as it is now.
    if change != "none":
        home.scheduler.engine.presence.update(clock.now().timestamp() + 7200)
        asyncio.run(home.scheduler.tick())
        happens()
        assert len(asyncio.run(home.scheduler.tick())) == 1


def test_an_event_that_cannot_be_matched_to_versions_starts_nothing(
    home: Home, sara: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(home.store, sara, "active", trigger={"type": "arrive", "who": "anyone"})

    def fails() -> frozenset[str]:
        raise sqlite3.OperationalError("synthetic failure")

    monkeypatch.setattr(home.book, "active_versions", fails)
    home.scheduler.engine.presence.heard(sara.id)

    assert home.scheduler.engine.presence.is_near(sara.id)
    assert asyncio.run(home.scheduler.tick()) == []


# Failures during a run ------------------------------------------------------------------


def test_a_reminder_for_someone_who_was_removed_during_the_run_is_not_planned(
    home: Home, sara: Person, mia: Person
) -> None:
    # Mia's routine runs with the permissions of the owner who approved it.
    steps = [{"type": "say", "text": "Hallo"}, {"type": "remind", "text": "Geheim"}]
    routine = home.book.add(
        mia.id, "Alt", "", FOUR, [], steps, needs_owner=True, cooldown_minutes=15, daily_limit=6
    )
    assert home.book.activate(routine, sara.id)
    put(home.store, mia, "active", "Danach", trigger=FOUR)

    async def removed() -> None:
        sql(home.store, "DELETE FROM people WHERE id = ?", sara.id)

    while_speaking(home, removed)
    home.at("16:00")

    assert home.spoken == ["Hallo", "Danach"] and home.store.reminders() == []
    [run] = home.book.runs(routine.id)
    assert run.result == "partial" and run.actions[1]["outcome"] == "no person"


def test_a_routine_that_fails_does_not_stop_the_others_or_tell_the_log_its_words(
    home: Home, sara: Person
) -> None:
    put(home.store, sara, "active", "Geheim", trigger=FOUR)
    put(home.store, sara, "active", "Danach", trigger=FOUR)

    async def speak(text: str, _allowed: Callable[[], bool]) -> bool:
        if text == "Geheim":
            raise RuntimeError(f"could not say {text}")
        home.spoken.append(text)
        return True

    home.scheduler.engine.speak = speak
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="DEBUG")
    try:
        home.at("16:00")
    finally:
        logger.remove(sink)

    assert home.spoken == ["Danach"]
    assert any("RuntimeError" in line for line in lines) and "Geheim" not in "".join(lines)


@pytest.mark.parametrize(("action", "status"), ACTIONS)
def test_a_page_stays_good_when_the_owner_changes_the_language(
    store: Store, sara: Person, mia: Person, action: str, status: RoutineStatus
) -> None:
    client = local_client(create_app(store=store))
    put(store, mia, status, needs_owner=True)
    [german] = views(client)
    store.language = "en"
    [english] = views(client)
    assert english["description"] != german["description"] and english["version"] == german["version"]

    assert decide(client, german, action).is_success
