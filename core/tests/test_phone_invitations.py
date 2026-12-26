"""Pairing codes: how long one lasts, why it ended, and a pairing that breaks off halfway."""

import time
from collections.abc import Callable
from email.utils import formatdate
from pathlib import Path
from typing import Any

import pytest
from clients import local_client
from fastapi.testclient import TestClient
from number_reuse import give_numbers_again

from pebbo import phones
from pebbo import store as store_module
from pebbo.app import create_app
from pebbo.store import Store

LIFE = 600


class Clock:
    """The computer's clock, which someone can set, and the time that really passes."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._set = self._passed = 0.0
        wall, steady = time.time, time.monotonic
        monkeypatch.setattr(time, "time", lambda: wall() + self._passed + self._set)
        # Missing before codes had a steady end, so the same tests show what was wrong then.
        monkeypatch.setattr(store_module, "steady", lambda: steady() + self._passed, raising=False)

    def passes(self, seconds: float) -> None:
        self._passed += seconds

    def is_set(self, seconds: float) -> None:
        self._set += seconds


class Home:
    """A synthetic household whose core can be restarted."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.start()
        self.alex = self.store.add_person("Alex", "owner").id
        self.sara = self.store.add_person("Sara", "adult").id

    def start(self) -> None:
        self.store = Store(self.path)
        self.client: TestClient = local_client(create_app(store=self.store))

    def restart(self) -> None:
        self.store.close()
        self.start()

    def invite(self, person_id: int) -> dict[str, Any]:
        reply = self.client.post("/api/control/phones/pairings", json={"person_id": person_id})
        assert reply.status_code == 201, reply.text
        created: dict[str, Any] = reply.json()
        return created

    def pair(self, code: str) -> Any:
        return self.client.post("/api/app/pair", json={"code": code, "name": "Testhandy"})

    def cancel(self, pairing_id: int) -> int:
        return self.client.delete(f"/api/control/phones/pairings/{pairing_id}").status_code

    def listed(self) -> dict[str, Any]:
        body: dict[str, Any] = self.client.get("/api/control/phones").json()
        return body

    def open(self) -> list[int]:
        return [pairing["id"] for pairing in self.listed()["pairings"]]

    def reason(self, pairing_id: int) -> str | None:
        ended = {item["id"]: item["reason"] for item in self.listed()["ended"]}
        return ended.get(pairing_id)

    def me(self, token: str) -> int:
        return self.client.get("/api/app/me", headers={"Authorization": f"Bearer {token}"}).status_code


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    return Clock(monkeypatch)


@pytest.fixture
def home(tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> Home:
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])
    return Home(tmp_path / "pebbo.sqlite3")


def wrong_codes(code: str) -> list[str]:
    return [f"{(int(code) + n) % 1_000_000:06d}" for n in range(1, phones.MAX_FAILED_ATTEMPTS + 1)]


def test_the_core_says_how_long_a_code_is_still_valid(home: Home, clock: Clock) -> None:
    created = home.invite(home.sara)
    assert LIFE - 5 <= created["seconds_left"] <= LIFE

    clock.passes(60)
    [listed] = home.listed()["pairings"]
    assert listed["id"] == created["id"] and LIFE - 65 <= listed["seconds_left"] <= LIFE - 60

    clock.is_set(-3600)  # Set back, which gives a code no more time.
    [listed] = home.listed()["pairings"]
    assert LIFE - 65 <= listed["seconds_left"] <= LIFE - 60


@pytest.mark.parametrize("looked", [True, False], ids=["seen as expired", "nobody looked"])
def test_setting_the_clock_back_does_not_revive_an_expired_code(
    home: Home, clock: Clock, looked: bool
) -> None:
    invitation = home.invite(home.sara)
    clock.passes(LIFE + 1)
    if looked:
        assert home.open() == []
    clock.is_set(-3600)

    assert home.open() == []
    assert home.pair(invitation["code"]).status_code == 404
    assert home.reason(invitation["id"]) == "expired"
    assert home.store.phones() == []


def test_a_code_that_expired_by_a_clock_set_forward_stays_expired(home: Home, clock: Clock) -> None:
    invitation = home.invite(home.sara)
    clock.is_set(3600)
    assert home.open() == []
    clock.is_set(-3600)

    assert home.open() == []
    assert home.pair(invitation["code"]).status_code == 404
    assert home.reason(invitation["id"]) == "expired"


@pytest.mark.parametrize("off", [0, LIFE + 1], ids=["a short restart", "off until it expired"])
@pytest.mark.parametrize("change", [-3600, 0, 3600], ids=["back", "unchanged", "forward"])
def test_no_code_outlives_a_restart(home: Home, clock: Clock, off: int, change: int) -> None:
    # A core that was off cannot tell how long, if the clock was set meanwhile.
    invitation = home.invite(home.sara)
    home.store.close()
    clock.passes(off)
    clock.is_set(change)
    home.start()

    assert home.pair(invitation["code"]).status_code == 404
    assert home.open() == []
    assert home.reason(invitation["id"]) in ("restarted", "expired")
    assert home.pair(home.invite(home.sara)["code"]).status_code == 200


def use(home: Home, invitation: dict[str, Any]) -> None:
    assert home.me(home.pair(invitation["code"]).json()["token"]) == 200


def replace(home: Home, invitation: dict[str, Any]) -> None:
    home.cancel(home.invite(invitation["person_id"])["id"])


def lock(home: Home, invitation: dict[str, Any]) -> None:
    for guess in wrong_codes(invitation["code"]):
        assert home.pair(guess).status_code == 404


def withdraw(home: Home, invitation: dict[str, Any]) -> None:
    assert home.cancel(invitation["id"]) == 204


ENDINGS = {"used": use, "replaced": replace, "locked": lock, "cancelled": withdraw}


@pytest.mark.parametrize(("reason", "end"), ENDINGS.items(), ids=list(ENDINGS))
def test_an_ended_code_stays_ended_and_the_control_centre_knows_why(
    home: Home, clock: Clock, reason: str, end: Callable[[Home, dict[str, Any]], None]
) -> None:
    invitation = home.invite(home.sara)
    end(home, invitation)
    paired = len(home.store.phones())

    for change in (0, 0, -7200, 14400):  # Asked again, as after a refresh, and with the clock set.
        clock.is_set(change)
        assert home.reason(invitation["id"]) == reason
        assert home.pair(invitation["code"]).status_code == 404
        assert home.cancel(invitation["id"]) == 404
    home.restart()
    clock.is_set(-7200)
    assert home.pair(invitation["code"]).status_code == 404
    assert home.open() == [] and len(home.store.phones()) == paired


def test_too_many_wrong_codes_end_every_open_code(home: Home) -> None:
    first, second = home.invite(home.alex), home.invite(home.sara)
    lock(home, first)
    assert {home.reason(first["id"]), home.reason(second["id"])} == {"locked"}
    assert home.pair(second["code"]).status_code == 404


def test_a_phone_hears_the_same_whatever_became_of_a_code(home: Home, clock: Clock) -> None:
    # Anyone on the Wi-Fi can ask. They must not learn whether a code ever existed.
    answers = {}
    for reason, end in ENDINGS.items():
        invitation = home.invite(home.sara)
        end(home, invitation)
        answers[reason] = home.pair(invitation["code"])
    expired = home.invite(home.sara)
    clock.passes(LIFE + 1)
    answers["expired"] = home.pair(expired["code"])
    answers["never given out"] = home.pair(wrong_codes(expired["code"])[0])

    assert {(reply.status_code, reply.text) for reply in answers.values()} == {
        (404, answers["never given out"].text)
    }


def test_a_page_that_still_shows_an_old_code_does_not_mistake_a_new_one_for_it(home: Home) -> None:
    old = home.invite(home.sara)
    use(home, old)
    new = home.invite(home.alex)

    assert new["id"] != old["id"] and home.open() == [new["id"]]
    assert home.cancel(old["id"]) == 404  # "Cancel" on the old page.
    assert home.open() == [new["id"]]
    assert home.pair(new["code"]).status_code == 200


def test_removing_a_person_ends_their_code(home: Home) -> None:
    invitation = home.invite(home.sara)
    assert home.client.delete(f"/api/control/people/{home.sara}").status_code == 204
    give_numbers_again(home.store)
    assert home.store.add_person("Tom", "adult").id == home.sara
    assert home.open() == [] and home.pair(invitation["code"]).status_code == 404


def test_trying_a_code_that_is_over_again_does_not_end_the_codes_of_others(home: Home) -> None:
    # After a lost answer, someone taps "Pair" again and again with the code that is used up.
    used, other = home.invite(home.sara), home.invite(home.alex)
    use(home, used)
    for _ in range(2 * phones.MAX_FAILED_ATTEMPTS):
        assert home.pair(used["code"]).status_code == 404
    assert home.open() == [other["id"]]
    assert home.pair(other["code"]).status_code == 200


def test_the_control_centre_hears_only_of_recent_ends(home: Home, clock: Clock) -> None:
    invitation = home.invite(home.sara)
    assert home.cancel(invitation["id"]) == 204
    clock.is_set(24 * 3600)
    assert home.reason(invitation["id"]) == "cancelled"
    clock.passes(LIFE + 1)
    assert home.listed()["ended"] == []


def test_the_end_of_a_code_does_not_pass_to_the_next_person_with_that_number(home: Home) -> None:
    home.cancel(home.invite(home.sara)["id"])
    home.client.delete(f"/api/control/people/{home.sara}")
    give_numbers_again(home.store)
    assert home.store.add_person("Tom", "adult").id == home.sara
    assert home.listed()["ended"] == []


@pytest.mark.parametrize("end", [lock, withdraw], ids=["locked", "cancelled"])
def test_an_end_is_no_news_once_there_is_a_newer_code(
    home: Home, end: Callable[[Home, dict[str, Any]], None]
) -> None:
    old = home.invite(home.alex)
    end(home, old)
    assert home.reason(old["id"]) is not None
    new = home.invite(home.alex)
    assert home.listed()["ended"] == []  # "Create a new one" would stand above the new code.

    use(home, new)
    assert [(ended["id"], ended["reason"]) for ended in home.listed()["ended"]] == [(new["id"], "used")]


def test_a_code_that_was_replaced_is_still_named(home: Home) -> None:
    # A page that shows it has to say that there is a newer one.
    old = home.invite(home.sara)
    new = home.invite(home.sara)
    assert home.reason(old["id"]) == "replaced" and home.open() == [new["id"]]


# A pairing that breaks off --------------------------------------------------


@pytest.mark.parametrize("phones_clock", [-86_400, 0, 86_400], ids=["behind", "the same", "ahead"])
@pytest.mark.parametrize("arrived", [False, True], ids=["never arrived", "only its answer was lost"])
def test_a_code_that_runs_out_while_the_phone_has_no_connection_is_over(
    home: Home, clock: Clock, arrived: bool, phones_clock: int
) -> None:
    """The other half of "a code that ran out while the connection was gone" in App.pairing.test.tsx."""
    invitation = home.invite(home.sara)
    if arrived:
        home.pair(invitation["code"])
    clock.passes(LIFE + 1)

    # Back in the Wi-Fi, the phone tries the code again. What it thinks the time is decides nothing.
    date = formatdate(time.time() + phones_clock, usegmt=True)
    request = {"code": invitation["code"], "name": "Testhandy"}
    again = home.client.post("/api/app/pair", json=request, headers={"Date": date})
    assert again.status_code == 404 and home.store.phones() == []
    assert home.reason(invitation["id"]) == ("unfinished" if arrived else "expired")

    # A new code pairs it, whatever its clock says.
    request["code"] = home.invite(home.sara)["code"]
    paired = home.client.post("/api/app/pair", json=request, headers={"Date": date})
    assert paired.status_code == 200 and home.me(paired.json()["token"]) == 200


@pytest.mark.parametrize("restart", [False, True], ids=["running", "restarted"])
@pytest.mark.parametrize("change", [-3600, 0, 3600], ids=["back", "unchanged", "forward"])
def test_a_phone_that_never_got_its_access_does_not_stay_paired(
    home: Home, clock: Clock, restart: bool, change: int
) -> None:
    invitation = home.invite(home.sara)
    token = home.pair(invitation["code"]).json()["token"]  # The answer is lost on its way.
    assert home.reason(invitation["id"]) == "used"
    clock.is_set(change)
    clock.passes(store_module.CONFIRM_SECONDS + 1 if not restart else 0)
    if restart:
        home.restart()

    assert home.me(token) == 401
    assert home.listed()["phones"] == [] and home.store.phones() == []
    assert home.pair(invitation["code"]).status_code == 404
    # A restarted core has forgotten the code, but not that a phone of this person is gone.
    assert [(end["person_id"], end["reason"]) for end in home.listed()["ended"]] == [
        (home.sara, "unfinished")
    ]


@pytest.mark.parametrize("restart", [False, True], ids=["running", "restarted"])
@pytest.mark.parametrize("second", ["confirmed", "open"])
def test_a_lost_pairing_is_no_news_once_the_person_has_a_newer_code(
    home: Home, clock: Clock, second: str, restart: bool
) -> None:
    lost = home.pair(home.invite(home.sara)["code"]).json()["token"]  # The answer is lost on its way.
    newer = home.invite(home.sara)
    if second == "confirmed":
        use(home, newer)
    if restart:
        home.restart()
    else:
        clock.passes(store_module.CONFIRM_SECONDS + 1)

    assert home.me(lost) == 401
    assert len(home.listed()["phones"]) == (second == "confirmed")
    assert "unfinished" not in [ended["reason"] for ended in home.listed()["ended"]]


def test_a_lost_pairing_stays_old_when_nobody_looked_for_long(home: Home, clock: Clock) -> None:
    home.pair(home.invite(home.sara)["code"])
    newer = home.invite(home.sara)
    use(home, newer)
    clock.passes(LIFE + 1)  # The end of the newer code is not named any more, but it is known.
    assert home.listed()["ended"] == [] and len(home.listed()["phones"]) == 1


def test_only_the_latest_of_several_lost_pairings_is_named_after_a_restart(home: Home) -> None:
    for _ in range(2):
        home.pair(home.invite(home.sara)["code"])
    home.restart()
    assert home.listed()["phones"] == []
    assert [ended["reason"] for ended in home.listed()["ended"]] == ["unfinished"]


def test_the_first_request_with_its_access_completes_a_pairing(home: Home, clock: Clock) -> None:
    invitation = home.invite(home.sara)
    token = home.pair(invitation["code"]).json()["token"]
    assert home.listed()["phones"][0]["last_seen_at"] is None  # Not confirmed yet.

    clock.passes(store_module.CONFIRM_SECONDS - 10)
    assert home.me(token) == 200 and home.reason(invitation["id"]) == "used"
    clock.passes(30 * 24 * 3600)
    assert home.me(token) == 200
    home.restart()
    clock.is_set(-3600)
    assert home.me(token) == 200 and len(home.listed()["phones"]) == 1


def test_other_codes_do_not_touch_a_pairing_that_waits_for_its_phone(home: Home) -> None:
    token = home.pair(home.invite(home.sara)["code"]).json()["token"]
    lock(home, home.invite(home.sara))
    assert home.me(token) == 200


def test_a_pairing_that_ends_while_it_is_confirmed_is_not_reported_as_complete(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = home.pair(home.invite(home.sara)["code"]).json()["token"]
    find = home.store.phone_by_token_hash

    def found_and_removed(token_hash: str) -> Any:
        phone = find(token_hash)
        if phone is not None:
            home.store.remove_phone(phone.id)
        return phone

    monkeypatch.setattr(home.store, "phone_by_token_hash", found_and_removed)
    assert home.me(token) == 401
