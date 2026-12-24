"""Open requests to link a voice end with the consent they were made under (decision 129).

A voice that is reset, switched off or removed with its profile takes every request for that
person with it, and nothing brings one back: no page that still shows it, no late confirmation,
no number the database gave away again, no switching on again and no restart. All people are
made up, every voice is a vector of made-up numbers, and each database is created by its test.
"""

import asyncio
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest
from clients import local_client
from fastapi.testclient import TestClient

import pebbo.store
from pebbo.app import create_app
from pebbo.people.speaker import merged, normalise
from pebbo.store import Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.registry import ToolContext, ToolResult
from pebbo.voice.session import ConversationState

# How a person's consent to their stored voice can end. "replaced" removes the profile and gives
# its number to someone new, "off and on" switches voice recognition back on right away.
WAYS = ["voice reset", "voice off", "off and on", "removed", "replaced"]
CLAIMS = "/api/control/voice-claims"
PEOPLE = "/api/control/people"

# The schema of an instance from before withdrawals were counted, reduced to the tables used here.
EARLIER_SCHEMA = """
CREATE TABLE people (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('owner', 'adult', 'child', 'colleague')),
    voice_enabled INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL
);
CREATE TABLE voiceprints (
    person_id INTEGER PRIMARY KEY REFERENCES people(id) ON DELETE CASCADE,
    embedding BLOB NOT NULL,
    samples INTEGER NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE voice_claims (
    id INTEGER PRIMARY KEY,
    claimed_name TEXT NOT NULL,
    person_id INTEGER REFERENCES people(id) ON DELETE CASCADE,
    embedding BLOB NOT NULL,
    created_at REAL NOT NULL
);
"""


@pytest.fixture(autouse=True)
def own_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing here may find the data directory of a real instance."""
    monkeypatch.setenv("PEBBO_DATA_DIR", str(tmp_path / "instance"))


@pytest.fixture
def store() -> Store:
    return Store(":memory:")


def voice(seed: int) -> np.ndarray:
    """A made-up voice: random numbers, the same for the same seed."""
    return normalise(np.random.default_rng(seed).standard_normal(8).astype(np.float32))


def end(store: Store, person: Person, how: str) -> Person | None:
    """End the consent to a person's voice. Returns who has their number afterwards."""
    if how == "voice reset":
        store.reset_voice(person.id)
    elif how in ("voice off", "off and on"):
        store.update_person(person.id, voice_enabled=False)
        if how == "off and on":
            store.update_person(person.id, voice_enabled=True)
    else:
        store.remove_person(person.id)
        if how == "replaced":
            mia = store.add_person("Mia", "adult")
            assert mia.id == person.id, "the database gives the number away again"
    return store.person(person.id)


def confirm(store: Store, claim_id: int, person_id: int) -> str:
    return store.confirm_voice_claim(claim_id, person_id, merged)


def refusal(now: Person | None, how: str, otherwise: str) -> str:
    """Why a confirmation for the number is refused after its voice ended in this way."""
    if now is None:
        return "no_person"
    return "voice_off" if how == "voice off" else otherwise


def samples(store: Store, person_id: int) -> int:
    """How many voice samples the database holds for this number, also while recognition is off."""
    database, lock = store.extension("")
    with lock:
        row = database.execute("SELECT samples FROM voiceprints WHERE person_id = ?", (person_id,)).fetchone()
    return int(row["samples"]) if row else 0


def at_once(*decisions: Callable[[], object]) -> list[object]:
    """Run the decisions at the same moment, each in a thread of its own. Returns what they answered."""
    start = threading.Barrier(len(decisions))
    answers: list[object] = [None] * len(decisions)

    def run(place: int) -> None:
        start.wait()
        answers[place] = decisions[place]()

    threads = [threading.Thread(target=run, args=(place,)) for place in range(len(decisions))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert not any(thread.is_alive() for thread in threads)
    return answers


def open_names(store: Store) -> list[str]:
    return sorted(claim.claimed_name for claim in store.voice_claims())


# Withdrawing ------------------------------------------------------------------


@pytest.mark.parametrize("how", WAYS)
def test_a_withdrawn_voice_takes_its_open_requests_along(store: Store, how: str) -> None:
    alex = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    hers = store.add_voice_claim("Sara", voice(1))
    his = store.add_voice_claim("Alex", voice(2))
    nobodys = store.add_voice_claim("Kim", voice(3))
    assert hers.person_id == sara.id and nobodys.person_id is None

    now = end(store, sara, how)

    assert open_names(store) == ["Alex", "Kim"], "only her own request is gone"
    # A page that still shows the request, or a confirmation that arrives late, names its number.
    assert confirm(store, hers.id, sara.id) == refusal(now, how, "gone")
    assert samples(store, sara.id) == 0
    # The others are untouched: a request counts for the person it was made for.
    assert confirm(store, his.id, alex.id) == "linked" and samples(store, alex.id) == 1
    assert open_names(store) == ["Kim"]


@pytest.mark.parametrize("how", WAYS)
def test_an_earlier_request_never_reaches_the_number_whoever_is_chosen(store: Store, how: str) -> None:
    alex = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    # Nobody is called Kim, so the control centre lets someone choose the profile.
    earlier = store.add_voice_claim("Kim", voice(3))

    now = end(store, sara, how)

    # Choosing the profile on purpose does not help, and neither does who has the number now.
    assert confirm(store, earlier.id, sara.id) == refusal(now, how, "outdated")
    assert samples(store, sara.id) == 0 and open_names(store) == ["Kim"], "nothing changed"
    # For a profile whose consent never ended in between, the request still counts.
    assert confirm(store, earlier.id, alex.id) == "linked" and samples(store, alex.id) == 1


@pytest.mark.parametrize("how", WAYS)
def test_a_new_introduction_enrols_again(store: Store, how: str) -> None:
    store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    store.save_voiceprint(sara.id, voice(1), 12)
    store.add_voice_claim("Sara", voice(1))

    now = end(store, sara, how)
    if how == "voice off":
        store.update_person(sara.id, voice_enabled=True)
    if now is None:
        now = store.add_person("Sara", "adult")

    fresh = store.add_voice_claim(now.name, voice(4))
    assert fresh.person_id == now.id
    assert confirm(store, fresh.id, now.id) == "linked"
    # One sample, of the new introduction alone: nothing of the earlier voice came back.
    stored, count = store.voiceprints()[now.id]
    assert count == 1 and np.allclose(stored, voice(4))
    assert store.voice_claims() == []


def test_a_request_under_a_name_that_means_the_person_goes_too(store: Store) -> None:
    store.add_person("Alex", "owner")
    # Both introduced themselves before anyone of that name existed, so the requests name nobody.
    store.add_voice_claim("Sarah", voice(1))
    store.add_voice_claim("Kim", voice(3))
    sara = store.add_person("Sara", "adult")
    assert [claim.person_id for claim in store.voice_claims()] == [None, None]

    store.reset_voice(sara.id)

    # "Sarah" would be linked to Sara if it were said now, so it was most likely her voice.
    assert open_names(store) == ["Kim"]


def test_one_persons_withdrawal_leaves_the_others_alone(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    his = store.add_voice_claim("Alex", voice(2))

    store.reset_voice(sara.id)
    store.update_person(sara.id, voice_enabled=False)

    assert confirm(store, his.id, alex.id) == "linked"


# What a confirmation needs ----------------------------------------------------


def test_a_request_in_a_persons_name_is_only_theirs(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    hers = store.add_voice_claim("Sara", voice(1))

    assert confirm(store, hers.id, alex.id) == "other_person"
    assert samples(store, alex.id) == 0 and open_names(store) == ["Sara"]
    assert confirm(store, hers.id, sara.id) == "linked"


def test_what_was_meant_to_work_still_works(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    # Someone introduces themselves before the owner has added them, and is added afterwards.
    early = store.add_voice_claim("Kim", voice(3))
    kim = store.add_person("Kim", "adult")
    assert confirm(store, early.id, kim.id) == "linked" and samples(store, kim.id) == 1

    # Someone whose voice recognition is off introduces themselves and switches it on to confirm.
    sara = store.add_person("Sara", "adult")
    store.update_person(sara.id, voice_enabled=False)
    while_off = store.add_voice_claim("Sara", voice(1))
    assert confirm(store, while_off.id, sara.id) == "voice_off"
    assert samples(store, sara.id) == 0 and open_names(store) == ["Sara"]
    store.update_person(sara.id, voice_enabled=True)
    assert confirm(store, while_off.id, sara.id) == "linked" and samples(store, sara.id) == 1

    # A second introduction strengthens the voice that is already there.
    again = store.add_voice_claim("Alex", voice(2))
    store.save_voiceprint(alex.id, voice(2), 3)
    assert confirm(store, again.id, alex.id) == "linked" and samples(store, alex.id) == 4


def test_missing_people_and_requests_change_nothing(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    claim = store.add_voice_claim("Alex", voice(2))

    assert confirm(store, claim.id, 99) == "no_person"
    assert confirm(store, claim.id + 1, alex.id) == "gone"
    assert open_names(store) == ["Alex"] and samples(store, alex.id) == 0


def test_a_decided_number_never_names_another_request(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    alex = store.add_person("Alex", "owner")
    numbers = set()
    for _ in range(20):
        claim = store.add_voice_claim("Alex", voice(2))
        assert 1 <= claim.id < 2**53, "JavaScript reads it exactly"
        numbers.add(claim.id)
        # Decided: the highest number is free again, which the database would hand out next.
        assert store.take_voice_claim(claim.id) is not None
    assert len(numbers) == 20
    for number in numbers:
        assert confirm(store, number, alex.id) == "gone"

    # A number that is drawn twice by chance is not used twice either.
    open_claim = store.add_voice_claim("Alex", voice(2))
    drawn = iter([open_claim.id, open_claim.id, 77])
    monkeypatch.setattr(pebbo.store, "_claim_number", lambda: next(drawn))
    assert store.add_voice_claim("Kim", voice(3)).id == 77
    assert open_names(store) == ["Alex", "Kim"]


def test_requests_are_listed_in_the_order_they_were_made(store: Store) -> None:
    made = {"Kim": 30.0, "Lea": 10.0, "Noah": 20.0}
    database, lock = store.extension("")
    for name, moment in made.items():
        claim = store.add_voice_claim(name, voice(3))
        with lock, database:
            database.execute("UPDATE voice_claims SET created_at = ? WHERE id = ?", (moment, claim.id))

    assert [claim.claimed_name for claim in store.voice_claims()] == ["Lea", "Noah", "Kim"]


# Errors and decisions at the same moment ----------------------------------------


def test_a_confirmation_that_fails_leaves_everything_as_it_was(store: Store) -> None:
    sara = store.add_person("Sara", "owner")
    store.save_voiceprint(sara.id, voice(1), 2)
    claim = store.add_voice_claim("Sara", voice(4))

    def broken(*_: object) -> tuple[np.ndarray, int]:
        raise RuntimeError("no voice could be made of this")

    with pytest.raises(RuntimeError):
        store.confirm_voice_claim(claim.id, sara.id, broken)

    stored, count = store.voiceprints()[sara.id]
    assert count == 2 and np.allclose(stored, voice(1)) and open_names(store) == ["Sara"]
    # The database is not left in the middle of a change: the next decision goes through.
    assert confirm(store, claim.id, sara.id) == "linked" and samples(store, sara.id) == 3


def test_two_confirmations_at_once_link_the_voice_once(store: Store) -> None:
    sara = store.add_person("Sara", "owner")
    for _ in range(20):
        store.reset_voice(sara.id)
        number = store.add_voice_claim("Sara", voice(1)).id

        answers = at_once(*[lambda number=number: confirm(store, number, sara.id)] * 2)

        assert sorted(map(str, answers)) == ["gone", "linked"] and samples(store, sara.id) == 1


@pytest.mark.parametrize("how", ["voice reset", "voice off", "removed"])
def test_a_withdrawal_at_the_same_moment_always_wins(store: Store, how: str) -> None:
    store.add_person("Alex", "owner")
    for round_ in range(20):
        sara = store.add_person("Sara", "adult")
        number = store.add_voice_claim("Sara", voice(1)).id
        decisions = [
            lambda number=number, sara=sara: confirm(store, number, sara.id),
            lambda sara=sara: end(store, sara, how),
        ]

        # Half of the rounds start the withdrawal first, so both orders are tried.
        answers = at_once(*(decisions if round_ % 2 else reversed(decisions)))

        # Before or after, never in between: either way no voice is left, and no request.
        assert {"linked", "gone", "voice_off", "no_person"} & set(answers)
        assert samples(store, sara.id) == 0 and store.voice_claims() == []
        if store.person(sara.id) is not None:
            store.remove_person(sara.id)


def test_a_withdrawal_waits_for_a_confirmation_that_has_begun(store: Store) -> None:
    sara = store.add_person("Sara", "owner")
    claim = store.add_voice_claim("Sara", voice(1))
    reset = threading.Thread(target=store.reset_voice, args=(sara.id,))
    waited: list[bool] = []

    def slow(*parts: object) -> tuple[np.ndarray, int]:
        # The consent was read and counted. A reset that comes now must not slip in before
        # the voice is stored, or the voice would be stored after it.
        reset.start()
        reset.join(0.3)
        waited.append(reset.is_alive())
        return merged(*parts)  # type: ignore[arg-type]

    assert store.confirm_voice_claim(claim.id, sara.id, slow) == "linked"
    reset.join(10)

    assert waited == [True] and not reset.is_alive()
    assert samples(store, sara.id) == 0, "the reset came after it and took the voice"


def test_another_process_cannot_change_the_consent_during_a_confirmation(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    store = Store(path)
    sara = store.add_person("Sara", "owner")
    claim = store.add_voice_claim("Sara", voice(1))
    refused: list[str] = []

    def meanwhile(*parts: object) -> tuple[np.ndarray, int]:
        other = sqlite3.connect(str(path), timeout=0)
        try:
            other.execute("UPDATE people SET voice_enabled = 0 WHERE id = ?", (sara.id,))
        except sqlite3.OperationalError as error:
            refused.append(str(error))
        finally:
            other.close()
        return merged(*parts)  # type: ignore[arg-type]

    try:
        assert store.confirm_voice_claim(claim.id, sara.id, meanwhile) == "linked"
        assert refused == ["database is locked"]
        assert store.person(sara.id) == Person(sara.id, "Sara", "owner", True, 1)
    finally:
        store.close()


# Restarts and earlier databases ---------------------------------------------------


@pytest.mark.parametrize("how", WAYS)
def test_a_restart_brings_nothing_back(tmp_path: Path, how: str) -> None:
    path = tmp_path / "pebbo.sqlite3"
    store = Store(path)
    store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    hers = store.add_voice_claim("Sara", voice(1))
    earlier = store.add_voice_claim("Kim", voice(3))
    now = end(store, sara, how)
    store.close()

    store = Store(path)
    try:
        assert open_names(store) == ["Kim"]
        assert confirm(store, hers.id, sara.id) == refusal(now, how, "gone")
        assert confirm(store, earlier.id, sara.id) == refusal(now, how, "outdated")
        assert samples(store, sara.id) == 0
        # What is counted survives the restart too: the next withdrawal is later than everything.
        if now is None:
            now = store.add_person("Sara", "adult")
        store.update_person(now.id, voice_enabled=True)
        between = store.add_voice_claim("Lea", voice(5))
        store.reset_voice(now.id)
        assert confirm(store, between.id, now.id) == "outdated"
        fresh = store.add_voice_claim(now.name, voice(4))
        assert confirm(store, fresh.id, now.id) == "linked" and samples(store, now.id) == 1
    finally:
        store.close()


def earlier_database(path: Path) -> None:
    """An instance as an earlier version left it: two people, one stored voice, three requests."""
    database = sqlite3.connect(str(path))
    database.executescript(EARLIER_SCHEMA)
    database.executemany(
        "INSERT INTO people (id, name, role, voice_enabled, created_at) VALUES (?, ?, ?, ?, 0)",
        [(1, "Alex", "owner", 1), (2, "Sara", "adult", 1), (3, "Noah", "adult", 0)],
    )
    database.execute(
        "INSERT INTO voiceprints (person_id, embedding, samples, updated_at) VALUES (1, ?, 7, 0)",
        (voice(2).tobytes(),),
    )
    database.executemany(
        "INSERT INTO voice_claims (id, claimed_name, person_id, embedding, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        [
            (1, "Sara", 2, voice(1).tobytes(), 1.0),
            (2, "Kim", None, voice(3).tobytes(), 2.0),
            (3, "Noah", 3, voice(6).tobytes(), 3.0),
        ],
    )
    database.commit()
    database.close()


def test_requests_of_an_earlier_version_are_kept_but_link_nobody(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    earlier_database(path)

    store = Store(path)
    try:
        # Opening changes no row: people, the stored voice and the requests are all still there.
        assert [(p.name, p.voice_enabled, p.voice_samples) for p in store.people()] == [
            ("Alex", True, 7),
            ("Sara", True, 0),
            ("Noah", False, 0),
        ]
        assert np.allclose(store.voiceprints()[1][0], voice(2))
        assert [(c.id, c.claimed_name, c.person_id) for c in store.voice_claims()] == [
            (1, "Sara", 2),
            (2, "Kim", None),
            (3, "Noah", 3),
        ]

        # Whether Sara's voice was reset or switched off after her request was made is not
        # recorded, so the request counts for nobody, whoever is chosen.
        assert confirm(store, 1, 2) == "outdated"
        assert confirm(store, 2, 2) == "outdated" and confirm(store, 2, 1) == "outdated"
        assert confirm(store, 3, 3) == "voice_off"
        store.update_person(3, voice_enabled=True)
        assert confirm(store, 3, 3) == "outdated"
        assert samples(store, 2) == 0 and samples(store, 3) == 0 and samples(store, 1) == 7
        assert len(store.voice_claims()) == 3, "they stay until someone rejects them"

        # They can be rejected, they end with the person's consent like any other, and a new
        # introduction works.
        assert store.take_voice_claim(2) is not None
        store.reset_voice(2)
        assert [c.id for c in store.voice_claims()] == [3]
        fresh = store.add_voice_claim("Sara", voice(4))
        assert confirm(store, fresh.id, 2) == "linked" and samples(store, 2) == 1
    finally:
        store.close()

    # Opening it again finds the database as the first opening left it.
    store = Store(path)
    try:
        assert [c.id for c in store.voice_claims()] == [3] and confirm(store, 3, 3) == "outdated"
        assert samples(store, 2) == 1 and samples(store, 1) == 7
    finally:
        store.close()


def test_a_request_written_without_the_count_links_nobody(tmp_path: Path) -> None:
    """An earlier version that runs on the database for a while writes requests as it always did."""
    path = tmp_path / "pebbo.sqlite3"
    store = Store(path)
    sara = store.add_person("Sara", "owner")
    store.close()
    database = sqlite3.connect(str(path))
    database.execute(
        "INSERT INTO voice_claims (claimed_name, person_id, embedding, created_at) "
        "VALUES ('Sara', ?, ?, 1.0)",
        (sara.id, voice(1).tobytes()),
    )
    database.commit()
    database.close()

    store = Store(path)
    try:
        (claim,) = store.voice_claims()
        assert confirm(store, claim.id, sara.id) == "outdated" and samples(store, sara.id) == 0
    finally:
        store.close()


# The control centre's API -----------------------------------------------------------


def household(store: Store) -> tuple[TestClient, dict[str, int]]:
    client = local_client(create_app(store=store))
    numbers = {}
    for name, role in (("Alex", "owner"), ("Sara", "adult")):
        numbers[name] = client.post(PEOPLE, json={"name": name, "role": role}).json()["id"]
    return client, numbers


def end_in_control_centre(client: TestClient, person_id: int, how: str) -> None:
    if how == "voice reset":
        assert client.delete(f"{PEOPLE}/{person_id}/voice").status_code == 204
    elif how in ("voice off", "off and on"):
        assert client.patch(f"{PEOPLE}/{person_id}", json={"voice_enabled": False}).status_code == 200
        if how == "off and on":
            assert client.patch(f"{PEOPLE}/{person_id}", json={"voice_enabled": True}).status_code == 200
    else:
        assert client.delete(f"{PEOPLE}/{person_id}").status_code == 204
        if how == "replaced":
            mia = client.post(PEOPLE, json={"name": "Mia", "role": "adult"}).json()
            assert mia["id"] == person_id, "the database gives the number away again"


def voice_samples(client: TestClient) -> dict[str, int]:
    return {person["name"]: person["voice_samples"] for person in client.get(PEOPLE).json()}


@pytest.mark.parametrize("how", WAYS)
def test_a_page_that_still_shows_a_request_cannot_confirm_it(store: Store, how: str) -> None:
    client, numbers = household(store)
    sara = numbers["Sara"]
    store.add_voice_claim("Sara", voice(1))
    store.add_voice_claim("Kim", voice(3))
    # What the page loaded before the voice was withdrawn in another window.
    shown = {claim["claimed_name"]: claim for claim in client.get(CLAIMS).json()}
    assert shown["Sara"]["person_id"] == sara and shown["Kim"]["person_id"] is None

    end_in_control_centre(client, sara, how)

    late = client.post(f"{CLAIMS}/{shown['Sara']['id']}/confirm", json={"person_id": sara})
    chosen = client.post(f"{CLAIMS}/{shown['Kim']['id']}/confirm", json={"person_id": sara})
    if how == "removed":
        assert late.status_code == 404 and late.json()["detail"] == "Diese Person gibt es nicht."
        assert chosen.status_code == 404
    elif how == "voice off":
        assert late.status_code == 400 and chosen.status_code == 400
    else:
        assert late.status_code == 404 and late.json()["detail"] == "Diese Anfrage gibt es nicht mehr."
        assert chosen.status_code == 409 and "noch einmal vor" in chosen.json()["detail"]
    assert [claim["claimed_name"] for claim in client.get(CLAIMS).json()] == ["Kim"]
    assert set(voice_samples(client).values()) == {0}, "nobody got a voice"

    # A new introduction is a new request, and it works.
    if how == "voice off":
        client.patch(f"{PEOPLE}/{sara}", json={"voice_enabled": True})
    if how == "removed":
        sara = client.post(PEOPLE, json={"name": "Sara", "role": "adult"}).json()["id"]
    name = "Mia" if how == "replaced" else "Sara"
    fresh = store.add_voice_claim(name, voice(4))
    assert client.post(f"{CLAIMS}/{fresh.id}/confirm", json={"person_id": sara}).status_code == 204
    assert voice_samples(client) == {"Alex": 0, name: 1}


def test_the_api_names_why_a_confirmation_is_refused(store: Store) -> None:
    client, numbers = household(store)
    hers = store.add_voice_claim("Sara", voice(1))

    def refused(claim_id: int, person_id: int) -> tuple[int, str]:
        answer = client.post(f"{CLAIMS}/{claim_id}/confirm", json={"person_id": person_id})
        return answer.status_code, answer.json()["detail"]

    assert refused(hers.id, 99) == (404, "Diese Person gibt es nicht.")
    assert refused(hers.id + 1, numbers["Sara"]) == (404, "Diese Anfrage gibt es nicht mehr.")
    assert refused(hers.id, numbers["Alex"]) == (409, "Diese Anfrage gilt für eine andere Person.")
    client.patch(f"{PEOPLE}/{numbers['Sara']}", json={"voice_enabled": False})
    # Switching off withdrew the request, so a new one stands for the introduction made since.
    while_off = store.add_voice_claim("Sara", voice(1))
    assert refused(while_off.id, numbers["Sara"]) == (
        400,
        "Stimmerkennung ist für diese Person ausgeschaltet.",
    )
    assert voice_samples(client) == {"Alex": 0, "Sara": 0}
    assert client.delete(f"{CLAIMS}/{while_off.id}").status_code == 204
    assert client.delete(f"{CLAIMS}/{while_off.id}").status_code == 404
    assert client.get(CLAIMS).json() == []


def test_a_restarted_core_refuses_what_was_withdrawn_before(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    store = Store(path)
    client, numbers = household(store)
    hers = store.add_voice_claim("Sara", voice(1))
    earlier = store.add_voice_claim("Kim", voice(3))
    end_in_control_centre(client, numbers["Sara"], "off and on")
    client.close()
    store.close()

    store = Store(path)
    try:
        client = local_client(create_app(store=store))
        target = {"person_id": numbers["Sara"]}
        assert client.post(f"{CLAIMS}/{hers.id}/confirm", json=target).status_code == 404
        assert client.post(f"{CLAIMS}/{earlier.id}/confirm", json=target).status_code == 409
        assert voice_samples(client) == {"Alex": 0, "Sara": 0}
    finally:
        store.close()


# In a conversation ------------------------------------------------------------------


def introduce(store: Store, state: ConversationState, name: str) -> ToolResult:
    state.last_utterance = f"Hey Pebbo, ich bin {name}."
    return asyncio.run(builtin_tools().call("introduce", {"name": name}, ToolContext(store, None, state)))


def test_the_same_conversation_can_introduce_the_person_again(store: Store) -> None:
    sara = store.add_person("Sara", "owner")
    state = ConversationState(store, recognizer=None)
    state.unknown_embedding = voice(1)

    assert introduce(store, state, "Sara").outcome == "claimed"
    assert introduce(store, state, "Sara").outcome == "pending", "one request is enough"
    (first,) = store.voice_claims()

    store.reset_voice(sara.id)
    # The request is gone with the reset. Saying the name again must not be swallowed as pending.
    assert introduce(store, state, "Sara").outcome == "claimed"
    (second,) = store.voice_claims()
    assert second.id != first.id and confirm(store, second.id, sara.id) == "linked"
