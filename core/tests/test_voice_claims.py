"""Open requests to link a voice end with the consent they were made under (decision 129).

A voice that is reset, switched off or removed with its profile takes every request with it that
could be confirmed for that person, and nothing brings one back: no page that still shows it, no
late confirmation, no number the database gave away again, no switching on again and no restart.
All people are made up, every voice is a vector of made-up numbers, and each database is created
by its test.
"""

import asyncio
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest
import withdrawals
from clients import local_client
from consents import agree, known_by_voice
from fastapi.testclient import TestClient
from number_reuse import give_numbers_again
from withdrawals import end

from pebbo.app import create_app
from pebbo.people.speaker import merged, normalise
from pebbo.store import EARLIER_CLAIMS, Store, VoiceClaim
from pebbo.tools import builtin_tools
from pebbo.tools.registry import GUEST_UNCONFIRMED, GUEST_UNKNOWN, ToolContext, ToolResult
from pebbo.voice.session import ConversationState, SpokenTurn, Voice
from pebbo.voice_consent import AGREED_TO

# Switching voice recognition off and right back on ends the consent as well.
WAYS = [*withdrawals.WAYS, "off and on"]
CLAIMS = "/api/control/voice-claims"
PEOPLE = "/api/control/people"

# The tables of an earlier version that this file uses. It did not know consents (decision 183).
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


def introduced(store: Store, name: str, vector: np.ndarray) -> VoiceClaim:
    """A voice says its name and agrees that Pebbo may remember it, in the same sentence."""
    return store.add_voice_claim(name, vector, agreed_to=AGREED_TO)


def confirm(store: Store, claim_id: int, person_id: int) -> str:
    return store.confirm_voice_claim(claim_id, person_id, merged)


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
def test_a_withdrawn_voice_takes_every_request_along_that_could_be_hers(store: Store, how: str) -> None:
    alex = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    hers = introduced(store, "Sara", voice(1))
    his = introduced(store, "Alex", voice(2))
    # Nobody is called Kim, so the control centre lets someone choose the profile, also Sara's.
    nobodys = introduced(store, "Kim", voice(3))
    assert hers.person_id == sara.id and nobodys.person_id is None

    now = end(store, sara, how)

    assert open_names(store) == ["Alex"]
    # A page that still shows the requests, or a confirmation that arrives late, names a number.
    for claim in (hers, nobodys):
        for person in (sara, alex):
            gone = "no_person" if now is None and person is sara else "gone"
            assert confirm(store, claim.id, person.id) == gone
    assert samples(store, sara.id) == samples(store, alex.id) == 0
    # A request in someone else's name is untouched. It can never become hers.
    assert confirm(store, his.id, sara.id) == ("no_person" if now is None else "other_person")
    assert confirm(store, his.id, alex.id) == "linked" and samples(store, alex.id) == 1


@pytest.mark.parametrize("how", WAYS)
def test_a_new_introduction_enrols_again(store: Store, how: str) -> None:
    store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    known_by_voice(store, sara, voice(1), 12)
    introduced(store, "Sara", voice(1))

    now = end(store, sara, how)
    if now is None:
        now = store.add_person("Sara", "adult")

    fresh = introduced(store, now.name, voice(4))
    assert fresh.person_id == now.id
    assert confirm(store, fresh.id, now.id) == "linked"
    # One sample, of the new introduction alone: nothing of the earlier voice came back.
    stored, count = store.voiceprints()[now.id]
    assert count == 1 and np.allclose(stored, voice(4))
    assert store.voice_claims() == []


# What a confirmation needs ----------------------------------------------------


def test_a_request_in_a_persons_name_is_only_theirs(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    hers = introduced(store, "Sara", voice(1))

    assert confirm(store, hers.id, alex.id) == "other_person"
    assert samples(store, alex.id) == 0 and open_names(store) == ["Sara"]
    assert confirm(store, hers.id, sara.id) == "linked"


def test_a_request_made_before_the_profile_is_assigned_to_it(store: Store) -> None:
    store.add_person("Alex", "owner")
    early = introduced(store, "Kim", voice(3))
    kim = store.add_person("Kim", "adult")

    assert confirm(store, early.id, kim.id) == "linked" and samples(store, kim.id) == 1


def test_a_second_introduction_strengthens_the_voice(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    again = introduced(store, "Alex", voice(2))
    known_by_voice(store, alex, voice(2), 3)

    assert confirm(store, again.id, alex.id) == "linked" and samples(store, alex.id) == 4


def test_missing_people_and_requests_change_nothing(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    claim = introduced(store, "Alex", voice(2))

    assert confirm(store, claim.id, 99) == "no_person"
    assert confirm(store, claim.id + 1, alex.id) == "gone"
    assert open_names(store) == ["Alex"] and samples(store, alex.id) == 0


def test_a_decided_number_never_names_another_request(store: Store) -> None:
    alex = store.add_person("Alex", "owner")
    numbers = set()
    for _ in range(20):
        claim = introduced(store, "Alex", voice(2))
        assert EARLIER_CLAIMS <= claim.id < 2**53, "JavaScript reads it exactly"
        numbers.add(claim.id)
        # Decided: the highest number is free again, which the database would hand out next.
        assert store.reject_voice_claim(claim.id)
    assert len(numbers) == 20
    for number in numbers:
        assert confirm(store, number, alex.id) == "gone"


def test_requests_are_listed_in_the_order_they_were_made(store: Store) -> None:
    made = {"Kim": 30.0, "Lea": 10.0, "Noah": 20.0}
    database, lock = store.extension("")
    for name, moment in made.items():
        claim = introduced(store, name, voice(3))
        with lock, database:
            database.execute("UPDATE voice_claims SET created_at = ? WHERE id = ?", (moment, claim.id))

    assert [claim.claimed_name for claim in store.voice_claims()] == ["Lea", "Noah", "Kim"]


# Errors and decisions at the same moment ----------------------------------------


def test_a_confirmation_that_fails_leaves_everything_as_it_was(store: Store) -> None:
    sara = store.add_person("Sara", "owner")
    known_by_voice(store, sara, voice(1), 2)
    claim = introduced(store, "Sara", voice(4))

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
        number = introduced(store, "Sara", voice(1)).id

        answers = at_once(*[lambda number=number: confirm(store, number, sara.id)] * 2)

        assert sorted(map(str, answers)) == ["gone", "linked"] and samples(store, sara.id) == 1


@pytest.mark.parametrize("how", ["voice reset", "voice off", "removed"])
def test_a_withdrawal_at_the_same_moment_always_wins(store: Store, how: str) -> None:
    store.add_person("Alex", "owner")
    for round_ in range(20):
        sara = store.add_person("Sara", "adult")
        number = introduced(store, "Sara", voice(1)).id
        decisions = [
            lambda number=number, sara=sara: confirm(store, number, sara.id),
            lambda sara=sara: end(store, sara, how),
        ]

        # The threads start in both orders. Which one gets the lock first is up to the system.
        answers = at_once(*(decisions if round_ % 2 else reversed(decisions)))

        # Before or after, never in between: either way no voice is left, and no request.
        assert {"linked", "gone", "no_person"} & set(answers)
        assert samples(store, sara.id) == 0 and store.voice_claims() == []
        if store.person(sara.id) is not None:
            store.remove_person(sara.id)


def test_a_withdrawal_waits_for_a_confirmation_that_has_begun(store: Store) -> None:
    sara = store.add_person("Sara", "owner")
    claim = introduced(store, "Sara", voice(1))
    begun = threading.Event()
    waited: list[bool] = []

    def withdraw() -> None:
        begun.set()
        store.reset_voice(sara.id)

    reset = threading.Thread(target=withdraw)

    def slow(*parts: object) -> tuple[np.ndarray, int]:
        # The consent was read and counted. A reset that comes now must not slip in before
        # the voice is stored, or the voice would be stored after it.
        reset.start()
        assert begun.wait(10), "otherwise it would only be a thread that has not started yet"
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
    claim = introduced(store, "Sara", voice(1))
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
        now = store.person(sara.id)
        assert now is not None and (now.voice_enabled, now.voice_samples) == (True, 1)
    finally:
        store.close()


# Restarts and earlier databases ---------------------------------------------------


@pytest.mark.parametrize("how", WAYS)
def test_a_restart_brings_nothing_back(tmp_path: Path, how: str) -> None:
    path = tmp_path / "pebbo.sqlite3"
    store = Store(path)
    store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    hers = introduced(store, "Sara", voice(1))
    earlier = introduced(store, "Kim", voice(3))
    now = end(store, sara, how)
    store.close()

    store = Store(path)
    try:
        assert store.voice_claims() == []
        if now is None:
            give_numbers_again(store)
            now = store.add_person("Sara", "adult")
            assert now.id == sara.id
        agree(store, now)
        for claim in (hers, earlier):
            assert confirm(store, claim.id, now.id) == "gone"
        assert samples(store, now.id) == 0
        # A request that no withdrawal reached survives the restart, and so does this rule.
        open_one = introduced(store, "Lea", voice(5))
        store.close()
        store = Store(path)
        assert store.voice_claims() == [open_one]
        store.reset_voice(now.id)
        assert confirm(store, open_one.id, now.id) == "gone"
        fresh = introduced(store, now.name, voice(4))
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
        # Opening deletes nothing: people, the stored voice and the requests are all still there. Nobody
        # is recognised, because no consent was recorded (test_voice_consent.py).
        assert [(p.name, p.voice_enabled, p.voice_samples) for p in store.people()] == [
            ("Alex", False, 7),
            ("Sara", False, 0),
            ("Noah", False, 0),
        ]
        assert [(c.id, c.claimed_name, c.person_id) for c in store.voice_claims()] == [
            (1, "Sara", 2),
            (2, "Kim", None),
            (3, "Noah", 3),
        ]

        # Whether Sara's voice was reset or switched off after her request was made is not
        # recorded, so the request counts for nobody, whoever is chosen.
        assert confirm(store, 1, 2) == "outdated"
        assert confirm(store, 2, 2) == "outdated" and confirm(store, 2, 1) == "outdated"
        assert confirm(store, 3, 3) == "outdated"
        noah = store.person(3)
        assert noah is not None
        agree(store, noah)
        assert confirm(store, 3, 3) == "outdated"
        assert samples(store, 2) == 0 and samples(store, 3) == 0 and samples(store, 1) == 7
        assert len(store.voice_claims()) == 3, "they stay until someone rejects them"

        # They can be rejected, they end with a withdrawal like any other, and a new introduction
        # works.
        assert store.reject_voice_claim(1)
        store.reset_voice(2)
        assert [c.id for c in store.voice_claims()] == [3]
        fresh = introduced(store, "Sara", voice(4))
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


# The control centre's API -----------------------------------------------------------


def household(store: Store) -> tuple[TestClient, dict[str, int]]:
    client = local_client(create_app(store=store))
    numbers = {}
    for name, role in (("Alex", "owner"), ("Sara", "adult")):
        numbers[name] = client.post(PEOPLE, json={"name": name, "role": role}).json()["id"]
    return client, numbers


def end_in_control_centre(client: TestClient, store: Store, person_id: int, how: str) -> None:
    if how == "voice reset":
        assert client.delete(f"{PEOPLE}/{person_id}/voice").status_code == 204
    elif how in ("voice off", "off and on"):
        assert client.patch(f"{PEOPLE}/{person_id}", json={"voice_enabled": False}).status_code == 200
        if how == "off and on":
            # Only Sara herself can agree again.
            agrees = {"voice_enabled": True, "agreed_to": AGREED_TO}
            assert client.patch(f"{PEOPLE}/{person_id}", json=agrees).status_code == 403
            sara = store.person(person_id)
            assert sara is not None
            agree(store, sara)
    elif how == "voice paused":
        # Only Sara herself can pause, so the page of the owner does not do it.
        sara = store.person(person_id)
        assert sara is not None
        end(store, sara, how)
    else:
        assert client.delete(f"{PEOPLE}/{person_id}").status_code == 204
        if how == "replaced":
            give_numbers_again(store)
            mia = client.post(PEOPLE, json={"name": "Mia", "role": "adult"}).json()
            assert mia["id"] == person_id, "the database gives the number away again"


def voice_samples(client: TestClient) -> dict[str, int]:
    return {person["name"]: person["voice_samples"] for person in client.get(PEOPLE).json()}


@pytest.mark.parametrize("how", WAYS)
def test_a_page_that_still_shows_a_request_cannot_confirm_it(store: Store, how: str) -> None:
    client, numbers = household(store)
    sara = numbers["Sara"]
    introduced(store, "Sara", voice(1))
    introduced(store, "Kim", voice(3))
    # What the page loaded before the voice was withdrawn in another window.
    shown = {claim["claimed_name"]: claim for claim in client.get(CLAIMS).json()}
    assert shown["Sara"]["person_id"] == sara and shown["Kim"]["person_id"] is None

    end_in_control_centre(client, store, sara, how)

    late = client.post(f"{CLAIMS}/{shown['Sara']['id']}/confirm", json={"person_id": sara})
    chosen = client.post(f"{CLAIMS}/{shown['Kim']['id']}/confirm", json={"person_id": sara})
    if how == "removed":
        assert late.status_code == 404 and late.json()["detail"] == "Diese Person gibt es nicht."
        assert chosen.status_code == 404
    else:
        for answer in (late, chosen):
            assert answer.status_code == 404
            assert answer.json()["detail"] == "Diese Anfrage gibt es nicht mehr."
    assert client.get(CLAIMS).json() == []
    assert set(voice_samples(client).values()) == {0}, "nobody got a voice"

    # A new introduction is a new request, and it works.
    if how == "removed":
        sara = client.post(PEOPLE, json={"name": "Sara", "role": "adult"}).json()["id"]
    name = "Mia" if how == "replaced" else "Sara"
    fresh = introduced(store, name, voice(4))
    assert client.post(f"{CLAIMS}/{fresh.id}/confirm", json={"person_id": sara}).status_code == 204
    assert voice_samples(client) == {"Alex": 0, name: 1}


def test_the_api_refuses_a_request_of_an_earlier_version(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    earlier_database(path)
    store = Store(path)
    try:
        client = local_client(create_app(store=store))
        introduced(store, "Alex", voice(2))
        # The page is told, so it does not offer what the store would refuse.
        listed = {claim["id"]: claim["outdated"] for claim in client.get(CLAIMS).json()}
        assert [listed.pop(number) for number in (1, 2, 3)] == [True] * 3
        assert list(listed.values()) == [False]
        answer = client.post(f"{CLAIMS}/1/confirm", json={"person_id": 2})
        assert answer.status_code == 409
        assert answer.json()["detail"] == (
            "Diese Anfrage ist zu alt. Lehne sie ab. Die Person stellt sich danach einfach noch einmal vor."
        )
        assert voice_samples(client) == {"Alex": 7, "Sara": 0, "Noah": 0}
        assert client.delete(f"{CLAIMS}/1").status_code == 204
    finally:
        store.close()


def test_the_api_names_why_a_confirmation_is_refused(store: Store) -> None:
    client, numbers = household(store)
    hers = introduced(store, "Sara", voice(1))

    def refused(claim_id: int, person_id: int) -> tuple[int, str]:
        answer = client.post(f"{CLAIMS}/{claim_id}/confirm", json={"person_id": person_id})
        return answer.status_code, answer.json()["detail"]

    assert refused(hers.id, 99) == (404, "Diese Person gibt es nicht.")
    assert refused(hers.id + 1, numbers["Sara"]) == (404, "Diese Anfrage gibt es nicht mehr.")
    assert refused(hers.id, numbers["Alex"]) == (409, "Diese Anfrage gilt für eine andere Person.")
    # Kim agreed to have Kim's voice remembered. That is no consent of Sara's.
    kims = introduced(store, "Kim", voice(3))
    assert refused(kims.id, numbers["Sara"]) == (
        409,
        "Diese Person hat der Stimmerkennung nicht zugestimmt. Das kann nur sie selbst, im Gespräch oder an "
        "ihrem gekoppelten Handy.",
    )
    assert voice_samples(client) == {"Alex": 0, "Sara": 0}
    for claim in (kims, hers):
        assert client.delete(f"{CLAIMS}/{claim.id}").status_code == 204
        assert client.delete(f"{CLAIMS}/{claim.id}").status_code == 404
    assert client.get(CLAIMS).json() == []


def test_a_restarted_core_refuses_what_was_withdrawn_before(tmp_path: Path) -> None:
    path = tmp_path / "pebbo.sqlite3"
    store = Store(path)
    client, numbers = household(store)
    hers = introduced(store, "Sara", voice(1))
    earlier = introduced(store, "Kim", voice(3))
    end_in_control_centre(client, store, numbers["Sara"], "off and on")
    client.close()
    store.close()

    store = Store(path)
    try:
        client = local_client(create_app(store=store))
        target = {"person_id": numbers["Sara"]}
        assert client.post(f"{CLAIMS}/{hers.id}/confirm", json=target).status_code == 404
        assert client.post(f"{CLAIMS}/{earlier.id}/confirm", json=target).status_code == 404
        assert voice_samples(client) == {"Alex": 0, "Sara": 0}
    finally:
        store.close()


# In a conversation ------------------------------------------------------------------


def conversation(store: Store) -> ConversationState:
    return ConversationState(store, recognizer=None)


def introduce(state: ConversationState, name: str, seed: int = 1) -> ToolResult:
    """A voice nobody knows says its name in a whole sentence."""
    revision, _epochs = state.store.voice_snapshot()
    heard = Voice(1, fresh=True, done=True, unknown_print=voice(seed), people_revision=revision)
    state.turns = [SpokenTurn({"role": "user"}, [heard])]
    state.last_utterance = f"Hey Pebbo, ich bin {name} und du darfst dir meine Stimme merken."
    context = ToolContext(state.store, None, state)
    return asyncio.run(builtin_tools().call("introduce", {"name": name}, context))


def refused_as_guest(state: ConversationState) -> str:
    """What Pebbo says when the voice asks for something only people it knows can have."""
    context = ToolContext(state.store, None, state)
    asked = {"text": "Mag Quitten", "explicit": True}
    return asyncio.run(builtin_tools().call("remember", asked, context)).say


def newest(store: Store) -> int:
    [only] = store.voice_claims()
    return only.id


def reject(store: Store, number: int) -> None:
    client = local_client(create_app(store=store))
    assert client.delete(f"{CLAIMS}/{number}").status_code == 204


@pytest.mark.parametrize("how", WAYS)
def test_after_a_withdrawal_the_same_conversation_can_introduce_again(store: Store, how: str) -> None:
    store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    state = conversation(store)
    assert introduce(state, "Sara").outcome == "claimed"
    assert introduce(state, "Sara").outcome == "pending", "one request is enough"
    assert refused_as_guest(state) == GUEST_UNCONFIRMED
    first = newest(store)

    end(store, sara, how)

    # Nothing waits for a confirmation any more, so Pebbo does not say so.
    assert refused_as_guest(state) == GUEST_UNKNOWN
    assert introduce(state, "Sara").outcome == "claimed"
    (second,) = store.voice_claims()
    assert second.id != first and refused_as_guest(state) == GUEST_UNCONFIRMED


def test_two_people_of_one_name_have_a_request_each(store: Store) -> None:
    store.add_person("Alex", "owner")
    here, there = conversation(store), conversation(store)
    assert introduce(here, "Kim", 1).outcome == "claimed"
    first = newest(store)
    assert introduce(there, "Kim", 3).outcome == "claimed"
    second = next(claim.id for claim in store.voice_claims() if claim.id != first)

    # The first request is decided. The other Kim's, which is still open, says nothing about it.
    kim = store.add_person("Kim", "adult")
    assert confirm(store, first, kim.id) == "linked"
    assert refused_as_guest(here) == GUEST_UNKNOWN and refused_as_guest(there) == GUEST_UNCONFIRMED
    assert introduce(here, "Kim", 1).outcome == "claimed"
    assert introduce(there, "Kim", 3).outcome == "pending"

    # Neither does a rejection of the other one's request.
    reject(store, second)
    assert introduce(here, "Kim", 1).outcome == "pending"
    assert introduce(there, "Kim", 3).outcome == "refused"


@pytest.mark.parametrize("name", ["Sara", "Kim"])
def test_a_rejected_request_does_not_come_back_in_the_same_conversation(store: Store, name: str) -> None:
    store.add_person("Alex", "owner")
    store.add_person("Sara", "adult")
    state = conversation(store)
    assert introduce(state, name).outcome == "claimed"

    reject(store, newest(store))

    for _ in range(2):
        again = introduce(state, name)
        assert again.outcome == "refused" and "abgelehnt" in again.say
    assert store.voice_claims() == [] and refused_as_guest(state) == GUEST_UNKNOWN
    # The next conversation starts afresh, and so does another one that runs meanwhile.
    assert introduce(conversation(store), name).outcome == "claimed"
    state.reset()
    assert introduce(state, name).outcome == "claimed"


@pytest.mark.parametrize("how", WAYS)
def test_a_withdrawal_ends_the_rejection_of_the_same_person_only(store: Store, how: str) -> None:
    store.add_person("Alex", "owner")
    sara = store.add_person("Sara", "adult")
    state = conversation(store)
    for name in ("Sara", "Kim"):
        introduce(state, name)
        reject(store, newest(store))

    end(store, sara, how)

    assert introduce(state, "Sara").outcome == "claimed"
    assert introduce(state, "Kim").outcome == "refused"
