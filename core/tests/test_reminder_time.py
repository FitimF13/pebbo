"""When a reminder is due: real elapsed time and one instant, also where the clocks change.

Every reminder is set through the tool registry, stored in a database on disk and carried by the
real delivery router. Time is a fake clock and the people are synthetic.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from test_delivery import Clock, Home
from test_tools import Runner

from pebbo import clock
from pebbo.delivery.book import DeliverySettings
from pebbo.store import Person
from pebbo.tools.registry import GUEST_UNKNOWN, ToolResult

ZURICH = "Europe/Zurich"
# Its clocks change by only half an hour.
LORD_HOWE = "Australia/Lord_Howe"
YEAR_MINUTES = 366 * 24 * 60
INVALID = "Die Erinnerung konnte ich nicht planen. "


class Household:
    """An instance on disk whose clock the test controls, and Sara, who talks to it."""

    def __init__(self, path: Path, patch: pytest.MonkeyPatch, start: str, zone: str = ZURICH) -> None:
        patch.setenv("PEBBO_TIMEZONE", zone)
        patch.setenv("PEBBO_QUIET_HOURS", "22:00-07:00")
        self.path = path / "pebbo.sqlite3"
        self.time = Clock(datetime.fromisoformat(start).timestamp())
        patch.setattr(clock, "now", lambda: datetime.fromtimestamp(self.time(), ZoneInfo(zone)))
        self.start()

    def start(self) -> None:
        self.home = Home(self.path, clock=self.time)
        self.runner = Runner(self.home.store)
        self.runner.state.person = self.home.sara

    def restart(self) -> None:
        self.home.store.close()
        self.start()

    def remind(self, text: str = "Tee", **arguments: Any) -> ToolResult:
        return self.runner.call("set_reminder", text=text, **arguments)

    def due(self) -> list[float]:
        return [reminder.due_at for reminder in self.home.store.reminders()]

    def at(self, moment: str) -> None:
        self.time.at = datetime.fromisoformat(moment).timestamp()


@pytest.mark.parametrize(
    ("zone", "start", "minutes", "due", "said"),
    [
        # The clocks go from 02:00 to 03:00.
        (ZURICH, "2027-03-28T01:55+01:00", 75, "2027-03-28T04:10+02:00", "heute um 04:10"),
        (ZURICH, "2027-03-28T01:55+01:00", 5, "2027-03-28T03:00+02:00", "heute um 03:00"),
        (ZURICH, "2027-03-27T23:30+01:00", 24 * 60, "2027-03-29T00:30+02:00", "übermorgen um 00:30"),
        # The hour from 02:00 to 03:00 happens twice.
        (
            ZURICH,
            "2027-10-31T01:55+02:00",
            75,
            "2027-10-31T02:10+01:00",
            "heute um 02:10 nach der Zeitumstellung",
        ),
        (
            ZURICH,
            "2027-10-31T02:10+02:00",
            5,
            "2027-10-31T02:15+02:00",
            "heute um 02:15 vor der Zeitumstellung",
        ),
        (
            ZURICH,
            "2027-10-31T02:50+02:00",
            30,
            "2027-10-31T02:20+01:00",
            "heute um 02:20 nach der Zeitumstellung",
        ),
        (
            ZURICH,
            "2027-10-31T02:10+01:00",
            5,
            "2027-10-31T02:15+01:00",
            "heute um 02:15 nach der Zeitumstellung",
        ),
        (ZURICH, "2027-10-31T00:30+02:00", 24 * 60, "2027-10-31T23:30+01:00", "heute um 23:30"),
        # Half an hour is left out, or happens twice.
        (LORD_HOWE, "2027-10-03T01:50+10:30", 20, "2027-10-03T02:40+11:00", "heute um 02:40"),
        (
            LORD_HOWE,
            "2027-04-04T01:50+11:00",
            20,
            "2027-04-04T01:40+10:30",
            "heute um 01:40 nach der Zeitumstellung",
        ),
        # Days without a change.
        (ZURICH, "2027-11-02T12:10+01:00", 5, "2027-11-02T12:15+01:00", "heute um 12:15"),
        (ZURICH, "2027-11-02T23:50+01:00", "20", "2027-11-03T00:10+01:00", "morgen um 00:10"),
        (ZURICH, "2027-11-02T12:10+01:00", 0.5, "2027-11-02T12:10:30+01:00", "heute um 12:10"),
    ],
)
def test_a_delay_is_real_time_and_is_delivered_once_after_a_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    zone: str,
    start: str,
    minutes: float | str,
    due: str,
    said: str,
) -> None:
    house = Household(tmp_path, monkeypatch, start, zone)
    delay = float(minutes) * 60

    planned = house.remind(in_minutes=minutes)

    assert planned.outcome == "planned" and planned.say == f"Ich erinnere dich {said}: Tee."
    assert planned.data["due"] == datetime.fromisoformat(due).isoformat()
    assert house.due() == [house.time() + delay] == [datetime.fromisoformat(due).timestamp()]
    house.restart()
    known = house.remind(in_minutes=minutes)
    assert known.outcome == "known" and known.say == f"Die Erinnerung habe ich schon: {said}."

    house.time.advance(delay - 1)
    assert house.home.run() == [] and house.home.outbox(house.home.sara) == []
    house.time.advance(1)
    assert [kind for kind, _ in house.home.run()] == ["queued"]
    for later in (0, 1800, 1800, 3600):  # Past the repeated hour as well.
        house.restart()
        house.time.advance(later)
        assert house.home.run() == []
    assert house.home.outbox(house.home.sara) == ["Tee"] and house.due() == []


def test_a_reminder_across_the_time_change_is_said_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    house = Household(tmp_path, monkeypatch, "2027-10-31T01:55+02:00")
    quiet = DeliverySettings(quiet_mode="off")
    house.home.delivery.book.save_settings(house.home.sara.id, quiet)
    assert house.remind(in_minutes=75).outcome == "planned"

    house.restart()
    house.at("2027-10-31T02:10+02:00")  # The same time on the clock, an hour early.
    house.home.hear(house.home.desk(), house.home.sara)
    assert house.home.run() == [] and house.home.said == []
    house.at("2027-10-31T02:10+01:00")
    house.home.hear(house.home.desk("kitchen"), house.home.sara)
    assert house.home.run() == [("spoken", None)]
    assert house.home.said == [("kitchen", "Sara, ich soll dich erinnern: Tee.")]

    house.restart()
    house.home.hear(house.home.desk(), house.home.sara)
    assert house.home.run() == [] and house.home.said == []


@pytest.mark.parametrize(
    ("zone", "start", "due", "reason"),
    [
        (ZURICH, "2027-03-27T12:00+01:00", "2027-03-28T02:00", "gibt es an diesem Tag nicht"),
        (ZURICH, "2027-03-27T12:00+01:00", "2027-03-28T02:59:59", "gibt es an diesem Tag nicht"),
        (ZURICH, "2027-10-30T12:00+02:00", "2027-10-31T02:00", "gibt es an diesem Tag zweimal"),
        (ZURICH, "2027-10-30T12:00+02:00", "2027-10-31T02:59:59", "gibt es an diesem Tag zweimal"),
        # Also when the first of the two is already over.
        (ZURICH, "2027-10-31T02:10+01:00", "2027-10-31T02:30", "gibt es an diesem Tag zweimal"),
        (LORD_HOWE, "2027-10-02T12:00+10:30", "2027-10-03T02:15", "gibt es an diesem Tag nicht"),
        (LORD_HOWE, "2027-04-03T12:00+11:00", "2027-04-04T01:45", "gibt es an diesem Tag zweimal"),
    ],
)
def test_a_local_time_that_names_no_single_instant_is_not_planned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, zone: str, start: str, due: str, reason: str
) -> None:
    house = Household(tmp_path, monkeypatch, start, zone)

    refused = house.remind(due=due)

    assert not refused.ok and refused.outcome == "invalid"
    assert refused.say.startswith(INVALID) and reason in refused.say
    assert due[11:16] not in refused.say
    assert "Nenn mir eine andere Uhrzeit" in refused.say
    assert house.due() == []


@pytest.mark.parametrize(
    ("due", "local", "said"),
    [
        ("2027-10-31T01:59", "2027-10-31T01:59+02:00", "morgen um 01:59"),
        ("2027-10-31T03:00", "2027-10-31T03:00+01:00", "morgen um 03:00"),
        ("2027-10-31T02:30+02:00", "2027-10-31T02:30+02:00", "morgen um 02:30 vor der Zeitumstellung"),
        ("2027-10-31T02:30+01:00", "2027-10-31T02:30+01:00", "morgen um 02:30 nach der Zeitumstellung"),
        ("2027-10-31T01:30Z", "2027-10-31T02:30+01:00", "morgen um 02:30 nach der Zeitumstellung"),
        ("2027-10-31T01:30:12Z", "2027-10-31T02:30:12+01:00", "morgen um 02:30 nach der Zeitumstellung"),
        ("2027-10-31T01:00:00Z", "2027-10-31T02:00+01:00", "morgen um 02:00 nach der Zeitumstellung"),
        ("2027-10-31T02:30+01", "2027-10-31T02:30+01:00", "morgen um 02:30 nach der Zeitumstellung"),
        ("20271031T071545+054515", "2027-10-31T02:30:30+01:00", "morgen um 02:30 nach der Zeitumstellung"),
        (
            "2027-10-31T07:15:15.25+05:45:15.25",
            "2027-10-31T02:30+01:00",
            "morgen um 02:30 nach der Zeitumstellung",
        ),
        (
            "2027-10-31T01:00:00+00:00:00.5",
            "2027-10-31T02:59:59.500000+02:00",
            "morgen um 02:59 vor der Zeitumstellung",
        ),
        (
            "2027-10-31T01:00:00-00:00:00.5",
            "2027-10-31T02:00:00.500000+01:00",
            "morgen um 02:00 nach der Zeitumstellung",
        ),
        (
            "2027-10-31T01:00:00+000000,0000010",
            "2027-10-31T02:59:59.999999+02:00",
            "morgen um 02:59 vor der Zeitumstellung",
        ),
        # Another offset names an instant too. It is shown and confirmed in the household's time.
        ("2027-10-31T07:15+05:45", "2027-10-31T02:30+01:00", "morgen um 02:30 nach der Zeitumstellung"),
        ("2027-10-30T23:30-04:00", "2027-10-31T04:30+01:00", "morgen um 04:30"),
    ],
)
def test_an_unambiguous_time_or_an_offset_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, due: str, local: str, said: str
) -> None:
    house = Household(tmp_path, monkeypatch, "2027-10-30T12:00+02:00")

    planned = house.remind(due=due)

    assert planned.say == f"Ich erinnere dich {said}: Tee."
    assert planned.data["due"] == datetime.fromisoformat(local).isoformat()
    house.restart()
    known = house.remind(due=due)
    assert known.outcome == "known" and known.say == f"Die Erinnerung habe ich schon: {said}."
    assert house.due() == [datetime.fromisoformat(local).timestamp()]


@pytest.mark.parametrize("offset", ["+01:60", "-0160", "+00:00:60", "+010060", "+01:00:60.7"])
def test_out_of_range_offset_components_are_refused_before_storing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offset: str
) -> None:
    house = Household(tmp_path, monkeypatch, "2027-10-30T12:00+02:00")

    refused = house.remind(due=f"2027-10-31T02:30{offset}")

    assert not refused.ok and refused.outcome == "invalid"
    assert "Zeitversatz" in refused.say and "Nenn mir eine andere Uhrzeit" in refused.say
    assert "02:30" not in refused.say and offset not in refused.say
    assert house.due() == []


@pytest.mark.parametrize("offset", ["+00:00:00.0000001", "-05:45:15.1234567"])
def test_offset_precision_beyond_microseconds_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offset: str
) -> None:
    house = Household(tmp_path, monkeypatch, "2027-10-30T12:00+02:00")

    refused = house.remind(due=f"2027-10-31T12:30:00{offset}")

    assert not refused.ok and refused.outcome == "invalid"
    assert "feiner als eine Mikrosekunde" in refused.say and offset not in refused.say
    assert house.due() == []


def test_both_occurrences_of_a_time_are_two_reminders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    house = Household(tmp_path, monkeypatch, "2027-10-31T01:30+02:00")
    first, second = "2027-10-31T02:30+02:00", "2027-10-31T02:30+01:00"

    assert [house.remind(due=due).outcome for due in (first, second)] == ["planned", "planned"]
    # The same instants, said as a delay.
    assert [house.remind(in_minutes=minutes).outcome for minutes in (60, 120)] == ["known", "known"]
    assert len(house.due()) == 2

    for due in (first, second):
        house.restart()
        house.at(due)
        assert len(house.home.run()) == 1
        assert house.home.run() == []
    assert house.home.outbox(house.home.sara) == ["Tee", "Tee"]


def test_reminders_on_either_side_of_the_clock_change_are_not_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    house = Household(tmp_path, monkeypatch, "2027-04-04T01:50+11:00", LORD_HOWE)
    first, second = "2027-04-04T01:57+11:00", "2027-04-04T01:32+10:30"

    # Five minutes apart, within the usual duplicate window.
    assert house.remind(due=first).outcome == "planned"
    assert house.remind(due=second).outcome == "planned"
    house.restart()
    known_first = house.remind(in_minutes=7)
    assert known_first.outcome == "known"
    assert known_first.say == "Die Erinnerung habe ich schon: heute um 01:57 vor der Zeitumstellung."
    known_second = house.remind(in_minutes=13)
    assert known_second.outcome == "known"
    assert known_second.say == "Die Erinnerung habe ich schon: heute um 01:32 nach der Zeitumstellung."
    assert house.due() == [datetime.fromisoformat(due).timestamp() for due in (first, second)]


@pytest.mark.parametrize(
    ("start", "due", "outcome"),
    [
        # An hour ago on the clock is not yet an hour ago, and the other way round.
        ("2027-10-31T02:10+01:00", "2027-10-31T02:15+02:00", "invalid"),
        ("2027-10-31T02:50+02:00", "2027-10-31T02:10+01:00", "planned"),
        # Now is over, the next second is not.
        ("2027-11-02T12:10+01:00", "2027-11-02T12:10", "invalid"),
        ("2027-11-02T12:10+01:00", "2027-11-02T12:10:01", "planned"),
        # 366 days of real time, which end an hour later on the clock.
        ("2027-03-28T01:30+01:00", "2028-03-28T02:30", "planned"),
        ("2027-03-28T01:30+01:00", "2028-03-28T02:30:01", "invalid"),
    ],
)
def test_the_accepted_range_is_measured_between_instants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: str, due: str, outcome: str
) -> None:
    house = Household(tmp_path, monkeypatch, start)
    assert house.remind(due=due).outcome == outcome
    assert len(house.due()) == (outcome == "planned")


@pytest.mark.parametrize("due", ["2027-11-03", "20271103", 20271103, "2027-W44-3", "2027W443"])
def test_a_date_without_a_clock_time_asks_for_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, due: str | int
) -> None:
    house = Household(tmp_path, monkeypatch, "2027-11-02T12:10+01:00")

    refused = house.remind(due=due)

    assert not refused.ok and refused.outcome == "invalid"
    assert "Nenn mir bitte die Uhrzeit" in refused.say
    assert str(due) not in refused.say and house.due() == []


@pytest.mark.parametrize("due", ["2027-11-03T00:00", "20271103T0000", "2027-11-03 00:00"])
def test_explicit_midnight_is_a_clock_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, due: str) -> None:
    house = Household(tmp_path, monkeypatch, "2027-11-02T12:10+01:00")

    planned = house.remind(due=due)

    assert planned.outcome == "planned" and planned.say == "Ich erinnere dich morgen um 00:00: Tee."
    assert house.due() == [datetime.fromisoformat("2027-11-03T00:00+01:00").timestamp()]


def test_the_longest_delay_is_accepted_and_nothing_beyond(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    house = Household(tmp_path, monkeypatch, "2027-03-28T01:30+01:00")
    for beyond in (
        YEAR_MINUTES + 0.01,
        YEAR_MINUTES + 0.000000001,
        "527040.00000000001",
        "5.2704000000000001e5",
        "1e1000000000",
    ):
        refused = house.remind(in_minutes=beyond)
        assert refused.outcome == "invalid" and "Jahr" in refused.say
        assert house.due() == []
    longest = house.remind(in_minutes=YEAR_MINUTES)
    assert longest.data["due"] == "2028-03-28T02:30:00+02:00"
    assert house.remind(in_minutes="5.270400e5").outcome == "known"
    assert house.remind(in_minutes="527039.99999999999").outcome == "known"
    assert house.due() == [house.time() + YEAR_MINUTES * 60]


NO_DELAY: list[Any] = [
    *(0, -5, 1e-12, True, False, 10**400, -(10**400), 1e308),
    *("nan", "inf", "-inf", "1e999", "viel", float("nan"), float("inf")),
    *([], [5], {}, {"minutes": 5}),
]
NO_MOMENT: list[Any] = [
    *("0001-01-01T00:00", "9999-12-31T23:59", "9999-12-31T23:59-23:59", "0001-01-01T00:00+23:59"),
    *("2027-02-30T10:00", "2027-11-02T25:00", "2027-11-02T10:00+24:00", "10000-01-01T00:00"),
    "2027-11-03T12:30+01:60\0",
    *("morgen", "", None, True, 10**400, 1825000000, [], {"at": "2027-11-03T10:00"}),
]


@pytest.mark.parametrize(
    "arguments",
    [{"in_minutes": value} for value in NO_DELAY] + [{"due": value} for value in NO_MOMENT] + [{}],
    ids=lambda arguments: repr(arguments)[:40],
)
def test_input_that_is_no_time_plans_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arguments: dict[str, Any]
) -> None:
    house = Household(tmp_path, monkeypatch, "2027-11-02T12:10+01:00")
    refused = house.remind(**arguments)
    assert not refused.ok and refused.outcome == "invalid" and refused.say.startswith(INVALID)
    assert house.due() == []


def test_guests_and_removed_people_plan_nothing_and_a_cancelled_reminder_stays_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    house = Household(tmp_path, monkeypatch, "2027-10-31T01:55+02:00")
    house.runner.state.person = None
    assert house.remind(in_minutes=75).say == GUEST_UNKNOWN
    house.runner.state.person = Person(99, "Kim", "adult", False, 0)
    assert house.remind(in_minutes=75).outcome == "denied"
    assert house.due() == []

    house.runner.state.person = house.home.sara
    assert house.remind(in_minutes=75).outcome == "planned"
    assert house.runner.call("cancel_reminder", what="Tee").outcome == "deleted"
    house.restart()
    house.at("2027-10-31T02:10+01:00")
    assert house.home.run() == [] and house.home.outbox(house.home.sara) == []


def test_time_passes_the_same_whatever_zone_a_moment_is_in() -> None:
    zurich = datetime(2027, 10, 31, 2, 10, tzinfo=ZoneInfo(ZURICH), fold=1)
    for start in (zurich, zurich.astimezone(UTC)):
        later = clock.after(start, timedelta(minutes=5))
        assert later.timestamp() - start.timestamp() == 300
        assert later.tzinfo is start.tzinfo


@pytest.mark.parametrize(
    "due",
    ["not at 19:30", "2027-11-02T19:30", "2027-11-02T12:20", "2027-11-03T12:25", "morgen", "15 minutes"],
)
def test_two_times_that_contradict_each_other_plan_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, due: str
) -> None:
    house = Household(tmp_path, monkeypatch, "2027-11-02T12:10+01:00")
    refused = house.remind(in_minutes=15, due=due)
    assert refused.outcome == "invalid" and "zwei verschiedene Zeiten" in refused.say
    assert house.due() == []
    # The same moment in both ways is no contradiction.
    assert house.remind(in_minutes=15, due="2027-11-02T12:25").outcome == "planned"
    assert house.due() == [house.time() + 15 * 60]


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize(
    ("minutes", "due", "matches"),
    [
        (15, "12:24", False),
        (1, "12:13", False),
        (15, "12:26", False),
        (15, "12:25", True),
        (15, "11:25Z", True),
        (15, "12:25:00", False),
        (15, "12:25:42", True),
        (15, "12:25:42.5", True),
        (15, "12:25:42.6", False),
    ],
)
def test_the_two_times_have_to_agree_to_the_precision_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str, minutes: int, due: str, matches: bool
) -> None:
    house = Household(tmp_path, monkeypatch, "2027-11-02T12:10:42.543+01:00")
    house.runner.state.language = language
    result = house.remind(in_minutes=minutes, due=f"2027-11-02T{due}")
    if matches:
        assert result.outcome == "planned" and house.due() == [house.time() + minutes * 60]
    else:
        assert result.outcome == "invalid" and house.due() == []
        assert ("zwei verschiedene Zeiten" if language == "de" else "two different times") in result.say


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize("second", ["00", "20"])
def test_a_short_delay_can_end_in_the_current_minute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str, second: str
) -> None:
    house = Household(tmp_path, monkeypatch, f"2027-11-02T12:10:{second}+01:00")
    house.runner.state.language = language
    due = "2027-11-02T12:10"
    assert house.remind(due=due).outcome == "invalid"
    assert house.remind(in_minutes=0.5, due=due + ":00").outcome == "invalid"
    assert house.due() == []
    assert house.remind(in_minutes=0.5, due=due).outcome == "planned"
    assert house.due() == [house.time() + 30]


def test_both_times_use_the_same_reading_of_the_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    house = Household(tmp_path, monkeypatch, "2027-11-02T12:10:59.900+01:00")
    start = clock.now()
    readings = iter([start])
    monkeypatch.setattr(clock, "now", lambda: next(readings, start + timedelta(seconds=1)))
    assert house.remind(in_minutes=1, due="2027-11-02T12:11").outcome == "planned"
    assert house.due() == [house.time() + 60]
