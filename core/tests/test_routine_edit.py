"""Changing a routine in the control centre, for exactly the version that was shown (decision 181)."""

import asyncio
from typing import Any

import pytest
from test_routine_chat import Home, home, mia, sara, store
from test_routine_versions import FOUR, approved_unlock, grants, put, sql, views

from pebbo.store import Person
from pebbo.tools.registry import Tool, ToolContext, ToolResult

__all__ = ["home", "mia", "sara", "store"]  # The fixtures of the chat tests.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")


def edit(home: Home, view: dict[str, Any], **changes: Any) -> Any:
    url = f"/api/control/routines/{view['id']}"
    return home.client.patch(url, json={"version": view["version"], **changes})


def test_everything_that_can_be_changed_is_stored_and_read_back(home: Home, sara: Person) -> None:
    routine = put(home.store, sara, "active", trigger=FOUR)
    [view] = views(home.client)

    answer = edit(
        home,
        view,
        name=" Tee  kochen ",
        at="17:30",
        weekdays=[4, 0],
        cooldown_minutes=60,
        texts=[{"step": 0, "text": " Tee ist fertig "}],
    )

    assert answer.status_code == 200
    shown = answer.json()
    assert (shown["name"], shown["status"]) == ("Tee kochen", "active") and shown["version"] != view[
        "version"
    ]
    assert shown["description"] == (
        "Am Montag und Freitag um 17:30 sage ich «Tee ist fertig». "
        "Zwischen zwei Läufen vergehen mindestens 60 Minuten."
    )
    changed = home.only()
    assert (changed.id, changed.uid, changed.created_at) == (routine.id, routine.uid, routine.created_at)
    assert changed.trigger == {"type": "time", "at": "17:30", "weekdays": [0, 4]}


def test_the_new_time_starts_it_and_the_old_one_does_not(home: Home, sara: Person) -> None:
    put(home.store, sara, "active", trigger=FOUR)
    assert edit(home, views(home.client)[0], at="17:30").is_success

    home.at("16:00")
    assert home.spoken == []
    home.at("17:30")
    assert home.spoken == ["Alt"]


@pytest.mark.parametrize("other", ["edited", "paused", "replaced", "no version"])
def test_an_edit_reaches_only_the_version_it_was_made_for(home: Home, sara: Person, other: str) -> None:
    put(home.store, sara, "active", trigger=FOUR)
    [view] = views(home.client)
    if other == "edited":
        assert edit(home, view, name="Zuerst").is_success
    elif other == "paused":
        assert home.book.set_status(home.only(), "paused")
    elif other == "replaced":
        assert home.book.delete(home.only())
        put(home.store, sara, "active", trigger=FOUR)
    else:
        view["version"] = ""
    before = home.only()

    assert edit(home, view, name="Danach", at="18:00").status_code == 409
    assert home.only() == before


def test_only_one_of_two_edits_at_the_same_moment_counts(home: Home, sara: Person) -> None:
    routine = put(home.store, sara, "active", trigger=FOUR)
    parts = (routine.trigger, routine.conditions, routine.actions, 5)
    assert home.book.edit(routine, "Eins", *parts)
    assert home.book.edit(routine, "Zwei", *parts) is None and home.only().name == "Eins"


@pytest.mark.parametrize(
    ("change", "keeps"),
    [
        ({"name": "Tür"}, True),
        ({"cooldown_minutes": 30}, True),
        # Nothing about it is different.
        ({"at": "16:00", "texts": [{"step": 0, "text": "Offen"}]}, True),
        ({"at": "16:10"}, False),
        ({"weekdays": [0]}, False),
        ({"texts": [{"step": 0, "text": "Auf"}]}, False),
    ],
)
@pytest.mark.parametrize("status", ["active", "paused"])
def test_a_new_start_or_step_ends_the_approval(
    home: Home, sara: Person, change: dict[str, Any], keeps: bool, status: str
) -> None:
    routine = asyncio.run(approved_unlock(home, sara, "Alt", {"type": "say", "text": "Offen"}))
    if status == "paused":
        assert home.book.set_status(routine, "paused")

    shown = edit(home, views(home.client)[0], **change).json()

    if keeps:
        assert shown["status"] == status and home.only().approved_by == sara.id
        home.at("16:00")
        assert home.switched == ([("Haustür", "unlocked")] if status == "active" else [])
        return
    assert (shown["status"], shown["waiting_for_owner"], home.only().approved_by) == ("draft", True, None)
    for moment in ("16:00", "16:10"):
        for day in range(1, 8):
            home.at(moment, day)
    assert not home.switched and home.spoken == []
    assert [found for found in home.approvals.visible(None) if found.status == "pending"] == []
    # The owner approves it as it is now.
    assert home.approve().is_success and grants(home.store) == 1
    for moment in ("16:00", "16:10"):
        for day in range(8, 15):
            home.at(moment, day)
    assert home.switched


def test_an_edit_during_a_run_ends_it(home: Home, sara: Person) -> None:
    # A run waits for a tool, but not for words that are being said.
    slow_step: dict[str, Any] = {"type": "tool", "tool": "slow", "arguments": {}}
    steps = [slow_step, {"type": "say", "text": "Zwei"}]
    home.book.add(sara.id, "Alt", "", FOUR, [], steps, status="active", cooldown_minutes=0, daily_limit=5)
    [view] = views(home.client)

    async def slow(_context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        answer = await asyncio.to_thread(edit, home, view, name="Neu")
        return ToolResult(str(answer.status_code))

    home.registry.register(Tool("slow", "Dauert.", {"type": "object"}, slow))
    home.at("16:00")
    [run] = home.book.runs()
    assert home.only().name == "Neu" and home.spoken == []
    assert (run.actions[0]["ok"], run.actions[1]["outcome"]) == (True, "stopped")


@pytest.mark.parametrize(
    ("trigger", "conditions", "days", "now"),
    [
        (FOUR, [], [5, 6], ({**FOUR, "weekdays": [5, 6]}, [])),
        ({**FOUR, "weekdays": [1]}, [], list(range(7)), (FOUR, [])),
        # Where a condition names the days they stay there.
        (FOUR, [{"type": "weekday", "days": [1]}], [2], (FOUR, [{"type": "weekday", "days": [2]}])),
        (FOUR, [{"type": "weekday", "days": [1]}], list(range(7)), (FOUR, [])),
        (
            {**FOUR, "weekdays": [1, 2]},
            [{"type": "quiet_hours"}, {"type": "weekday", "days": [1]}],
            [3],
            (FOUR, [{"type": "quiet_hours"}, {"type": "weekday", "days": [3]}]),
        ),
        (
            {"type": "arrive", "who": "anyone"},
            [],
            [0],
            ({"type": "arrive", "who": "anyone"}, [{"type": "weekday", "days": [0]}]),
        ),
    ],
)
def test_the_days_are_changed_where_the_routine_has_them(
    home: Home,
    sara: Person,
    trigger: dict[str, Any],
    conditions: list[dict[str, Any]],
    days: list[int],
    now: tuple[dict[str, Any], list[dict[str, Any]]],
) -> None:
    home.book.add(
        sara.id,
        "Alt",
        "",
        trigger,
        conditions,
        [{"type": "say", "text": "Alt"}],
        status="active",
        cooldown_minutes=0,
        daily_limit=5,
    )
    assert edit(home, views(home.client)[0], weekdays=days).is_success
    assert (home.only().trigger, home.only().conditions) == now


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"name": "  "}, 400),
        ({"at": "25:00"}, 422),
        ({"at": "morgen"}, 422),
        ({"weekdays": []}, 422),
        ({"weekdays": [7]}, 422),
        ({"cooldown_minutes": -1}, 422),
        ({"cooldown_minutes": 10081}, 422),
        ({"texts": [{"step": 1, "text": "Neu"}]}, 400),
        ({"texts": [{"step": 2, "text": "Neu"}]}, 400),
        ({"texts": [{"step": 0, "text": " "}]}, 400),
        ({"actions": []}, 422),
        ({"daily_limit": 100}, 422),
    ],
)
def test_what_cannot_be_changed_here_changes_nothing(
    home: Home, sara: Person, change: dict[str, Any], status: int
) -> None:
    asyncio.run(approved_unlock(home, sara, "Alt", {"type": "say", "text": "Offen"}))
    before = home.only()
    # One wrong value also keeps the right ones from being stored.
    assert edit(home, views(home.client)[0], **{"name": "Neu", **change}).status_code == status
    assert home.only() == before


def test_a_routine_that_is_not_started_by_a_time_gets_none(home: Home, sara: Person) -> None:
    put(home.store, sara, "active", trigger={"type": "arrive", "who": "anyone"})
    assert edit(home, views(home.client)[0], at="17:00").status_code == 400
    assert home.only().trigger == {"type": "arrive", "who": "anyone"}


def test_a_draft_nobody_said_yes_to_is_changed_only_in_its_conversation(home: Home, sara: Person) -> None:
    put(home.store, sara, "draft")
    sql(home.store, "UPDATE routines SET confirmed_at = NULL")
    assert edit(home, views(home.client)[0], name="Neu").status_code == 400
    assert home.only().name == "Alt"


def test_an_edited_reminder_is_planned_with_the_new_words(home: Home, sara: Person) -> None:
    home.book.add(
        sara.id,
        "Alt",
        "",
        FOUR,
        [],
        [{"type": "remind", "text": "Post", "in_minutes": 5}],
        status="active",
        cooldown_minutes=0,
        daily_limit=5,
    )
    assert edit(home, views(home.client)[0], texts=[{"step": 0, "text": "Paket"}]).is_success
    assert home.only().actions == [{"type": "remind", "text": "Paket", "in_minutes": 5}]
    home.at("16:00")
    [reminder] = home.store.reminders(sara.id)
    assert reminder.text == "Paket"
