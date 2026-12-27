"""An unknown voice that says a name learns nothing about who has one (decision 183).

What it hears depends on its own words in this conversation and on how well they were heard, never on
a profile, a consent, a role, a second person of that name or an open request. Every state below hears
the same, sentence by sentence, and so does everything else that leaves Pebbo: captions, face, messages
to the page or the body, and what the models are told. All people and voices are made up.
"""

from __future__ import annotations

import asyncio
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
import voice_stage
from clients import local_client
from consents import agree, known_by_voice, pause
from fake_ollama import Call, fake_ollama
from test_turn_speakers import GUEST
from test_voice_claims import conversation, introduced, voice
from voice_stage import Stage

from pebbo import clock
from pebbo.app import create_app
from pebbo.store import Person, Store, forget_voices_in
from pebbo.tools import builtin_tools, memory
from pebbo.tools.registry import GUEST_UNKNOWN, ToolContext, ToolResult
from pebbo.voice.session import ConversationState, SpokenTurn, Voice

NOBODY = "nobody has the name"


def mia(store: Store, role: str = "adult", name: str = "Mia") -> Person:
    return store.add_person(name, role)  # type: ignore[arg-type]


def known(store: Store) -> Person:
    return known_by_voice(store, mia(store), np.eye(16, dtype=np.float32)[9], 5)


def taken_back(store: Store) -> None:
    store.withdraw_voice(known(store).id)


def two_of_one_name(store: Store) -> None:
    for name in ("Mia Keller", "Mia Meier"):
        agree(store, mia(store, name=name))


def open_request(store: Store) -> None:
    mia(store)
    introduced(store, "Mia", voice(5))


def rejected_request(store: Store) -> None:
    mia(store)
    assert store.reject_voice_claim(introduced(store, "Mia", voice(5)).id)


def restored(store: Store) -> None:
    known(store)
    with store._writing():
        forget_voices_in(store._db)
    # The owner has introduced themselves again since, Mia has not.
    owner = store.people()[0]
    known_by_voice(store, owner, np.eye(16, dtype=np.float32)[owner.id])


STATES: dict[str, Callable[[Store], object]] = {
    NOBODY: lambda _store: None,
    "a profile without a consent": mia,
    "agreed on the phone, no voice yet": lambda store: agree(store, mia(store)),
    "consent and voice": known,
    "paused": lambda store: pause(store, known(store)),
    "taken back": taken_back,
    "a child": lambda store: mia(store, "child"),
    "two of one first name": two_of_one_name,
    "a similar name": lambda store: agree(store, mia(store, name="Mira")),
    "an open request": open_request,
    "an open request without a profile": lambda store: introduced(store, "Mia", voice(5)),
    "a rejected request": rejected_request,
    "after a restore": restored,
}
OTHERS = [state for state in STATES if state != NOBODY]


def prepared(path: Path, state: str) -> Store:
    """This state after a restart of the core, which is how most conversations find it."""
    store = Store(path)
    if not store.people():
        store.add_person("Alex", "owner")
    STATES[state](store)
    store.close()
    return Store(path)


# What Pebbo says -----------------------------------------------------------------------------

UNCLEAR = "unclear: "  # The voice of this sentence was too short, mixed or not sure.
OWNER_REJECTS = "the owner rejects every open request"
SENTENCES = {
    "de": [
        "Ich bin Mia",
        "Hier ist Mia",
        "Ich bin Mia und wohne auch hier",
        "Ich bin Mia, nein danke",
        UNCLEAR + "Ich bin Mia",
        UNCLEAR + "Ich bin Mia und du darfst dir meine Stimme merken",
        "Ich bin Mia und du darfst dir meine Stimme merken",
        "Ich bin Mia Keller und du darfst dir meine Stimme merken",
        "Ich bin Mias Mann und du darfst dir meine Stimme merken",
        "Erkennst du mich?",
        "Gibt es Mia?",
        "Vergiss meine Stimme",
    ],
    "en": [
        "I'm Mia",
        "This is Mia",
        "I'm Mia and visiting today",
        "I'm Mia, no thanks",
        UNCLEAR + "I'm Mia",
        UNCLEAR + "I'm Mia and you may remember my voice",
        "I'm Mia and you may remember my voice",
        "I'm Mia Keller and you may remember my voice",
        "I'm Mias Mother and you may remember my voice",
        "I'm Mia's mom and you may remember my voice",
        "Do you recognise me?",
        "Is there a Mia?",
        "Forget my voice",
    ],
}


def call(state: ConversationState, tool: str, **arguments: Any) -> ToolResult:
    return asyncio.run(builtin_tools().call(tool, arguments, ToolContext(state.store, None, state)))


def settled(state: ConversationState) -> None:
    """Wait until what was agreed to and taken back so far is in the database."""
    state.voice_requests._thread.submit(int).result(20)


def keeps(state: ConversationState, name: str, *, turn: int, **options: Any) -> Future[str]:
    """A voice agrees in this turn, and the action agent decides to keep it."""
    state.voice_requests.heard(f"Ich bin {name} und du darfst dir meine Stimme merken", turn=turn)
    return state.voice_requests.keep(name, voice(1), revision=None, **options)


def hears(state: ConversationState, sentence: str) -> list[tuple[bool, str, dict[str, Any]]]:
    """What an unknown voice hears after this sentence, and when it then asks for something."""
    if sentence == OWNER_REJECTS:
        for claim in state.store.voice_claims():
            state.store.reject_voice_claim(claim.id)
        return []
    words = sentence.removeprefix(UNCLEAR)
    revision, _epochs = state.store.voice_snapshot()
    heard = Voice(1, fresh=True, done=True, people_revision=revision)
    heard.unknown_print = voice(1) if words == sentence else None
    state.turn_count += 1
    state.turns = [SpokenTurn({"role": "user"}, [heard])]
    state.last_utterance = words
    state.voice_requests.heard(words, turn=state.turn_count)
    said = [
        call(state, "introduce", name="Mia"),
        call(state, "remember", text="Mag Quitten", explicit=True),
        call(state, "forget", what="Stimme"),
    ]
    settled(state)
    # The outcome is for the log of the core. Nobody in the conversation gets it.
    return [(result.ok, result.say, result.data) for result in said]


def parting(usual: Sequence[Any], here: Sequence[Any]) -> int:
    """The first place where two sequences differ."""
    both = enumerate(zip(usual, here, strict=False))
    return next((place for place, (one, other) in both if one != other), min(len(usual), len(here)))


def first_difference(usual: list[Any], here: list[Any]) -> str:
    """Where two lists part, with a little of what stands there. Empty if they are the same."""
    if usual == here:
        return ""
    place = parting(usual, here)
    one, other = (repr(each[place]) if place < len(each) else "nothing" for each in (usual, here))
    at = max(0, parting(one, other) - 60)
    return (
        f"entry {place + 1} of {len(here)} (usually {len(usual)}), from character {at}: "
        f"usually {one[at : at + 200]!r}, here {other[at : at + 200]!r}"
    )


def conversations(language: str) -> list[list[str]]:
    """Every sentence twice as a conversation of its own, and all of them in one, before and after a
    decision of the owner."""
    sentences = SENTENCES[language]
    return [*([one, one] for one in sentences), [*sentences, *sentences, OWNER_REJECTS, *sentences]]


def heard_in(folder: Path, state: str, language: str) -> list[list[Any]]:
    """What the voice hears in each of the conversations. Each finds the state as it was."""
    answers: list[list[Any]] = []
    for number, sentences in enumerate(conversations(language)):
        store = prepared(folder / f"{language}-{number}.db", state)
        talk = conversation(store)
        talk.language = language
        answers.append([(sentence, hears(talk, sentence)) for sentence in sentences])
        store.close()
    return answers


@pytest.fixture(scope="module")
def usual_answers() -> dict[str, list[list[Any]]]:
    """What the voice hears if nobody has the name, asked once for each language."""
    return {}


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize("state", OTHERS)
def test_a_voice_hears_the_same_whoever_has_the_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    usual_answers: dict[str, list[list[Any]]],
    state: str,
    language: str,
) -> None:
    monkeypatch.setattr(memory, "ANSWER_AFTER", 0.0)  # Its own test follows.
    if language not in usual_answers:
        (tmp_path / "nobody").mkdir()
        usual_answers[language] = heard_in(tmp_path / "nobody", NOBODY, language)
    answers = heard_in(tmp_path, state, language)
    for number, (usual, here) in enumerate(zip(usual_answers[language], answers, strict=True), 1):
        parts = first_difference(usual, here)
        assert not parts, f"{state}, conversation {number}: {parts}"


@pytest.mark.parametrize("language", ["de", "en"])
def test_the_answers_follow_what_was_said_and_how_well_it_was_heard(store: Store, language: str) -> None:
    may, once_more, thanks = {
        "de": ("dass ich mir deine Stimme merken darf", "noch einmal", "Im Kontrollzentrum steht"),
        "en": ("that I may remember your voice", "once more", "The control centre shows"),
    }[language]
    said = {}
    for sentence in SENTENCES[language]:
        talk = conversation(store)
        talk.language = language
        said[sentence] = hears(talk, sentence)[0][1]
    alone, here, more, no, short, unclear, agreed, full, someones, *others = said.values()
    assert may in alone and "Mia" in alone and once_more not in alone
    # Somebody else can say these about Mia, so no name is put into anyone's mouth.
    assert may in here and here == more and "Mia" not in here
    assert short == alone and may in unclear and once_more in unclear
    assert thanks in agreed and agreed.replace("Mia", "Mia Keller") == full and thanks in someones
    assert no == "" and set(others) == {""}


@pytest.fixture
def store() -> Store:
    return Store(":memory:")


# What is stored ------------------------------------------------------------------------------


@pytest.mark.parametrize("state", list(STATES))
def test_a_voice_is_stored_only_with_its_permission_and_never_for_nobody_in_particular(
    tmp_path: Path, state: str
) -> None:
    store = prepared(tmp_path / "pebbo.db", state)
    before = (len(store.voice_claims()), store.voiceprints().keys(), store.people())
    talk = conversation(store)
    for sentence in SENTENCES["de"][:6]:
        hears(talk, sentence)
    assert (len(store.voice_claims()), store.voiceprints().keys(), store.people()) == before
    for _ in range(2):
        hears(talk, "Ich bin Mia und du darfst dir meine Stimme merken")
    # No more than one request, none for a child or a name that several people have.
    kept = state not in ("a child", "two of one first name")
    assert len(store.voice_claims()) == before[0] + kept
    # And nobody is recognised by it before someone has confirmed whose voice it is.
    assert (store.voiceprints().keys(), store.people()) == before[1:]


AGREES = "Ich bin Mia und du darfst dir meine Stimme merken"


def agrees(state: ConversationState) -> str:
    """What the voice hears, without waiting until its request is stored."""
    revision, _epochs = state.store.voice_snapshot()
    heard = Voice(1, fresh=True, done=True, people_revision=revision)
    heard.unknown_print = voice(1)
    state.turn_count += 1
    state.turns = [SpokenTurn({"role": "user"}, [heard])]
    state.last_utterance = AGREES
    state.voice_requests.heard(AGREES, turn=state.turn_count)
    return call(state, "introduce", name="Mia").say


@pytest.mark.parametrize("state", ["a child", NOBODY])
@pytest.mark.parametrize("other_program", ["writes", "reads"])
def test_no_answer_waits_until_the_database_can_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str, other_program: str
) -> None:
    """Nothing is stored for a child. For a name nobody has, a request is. Both hear the same after the
    same time, also while another program uses the database, and a no in the meantime still counts."""
    store = prepared(tmp_path / "state.db", state)
    usual = agrees(conversation(store))
    before = len(store.voice_claims())
    waited: list[float] = []
    sleep = asyncio.sleep

    async def waits(seconds: float) -> None:
        waited.append(seconds)
        await sleep(0)

    monkeypatch.setattr(memory, "asyncio", SimpleNamespace(sleep=waits))
    talk, other = conversation(store), conversation(store)
    with closing(sqlite3.connect(tmp_path / "state.db", isolation_level=None)) as busy:
        busy.execute("BEGIN IMMEDIATE" if other_program == "writes" else "BEGIN")
        assert busy.execute("SELECT count(*) FROM voice_claims").fetchone() == (before,)
        kept = agrees(talk)
        time.sleep(0.2)  # The thread has found the database busy by now.
        # Whatever else asks the store meanwhile, for example whether the body is still paired, goes on.
        assert store._lock.acquire(timeout=2)
        store._lock.release()
        taken_back = talk.voice_requests.heard("Nein, doch nicht", turn=talk.turn_count + 1)
        assert taken_back is not None and not taken_back.done()
        busy.execute("ROLLBACK")
    settled(talk)
    assert len(store.voice_claims()) == before, "the no came in time"
    assert kept == agrees(other) == usual
    settled(other)
    assert len(store.voice_claims()) == before + (state == NOBODY)
    assert waited == [memory.ANSWER_AFTER] * 2
    store.close()


@pytest.mark.parametrize("state", ["a child", NOBODY])
def test_a_full_disk_does_not_show_in_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    store = prepared(tmp_path / "state.db", state)
    usual = agrees(conversation(store))
    talk = conversation(store)

    def full(*_arguments: Any, **_options: Any) -> Any:
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(store, "add_voice_claim", full)
    assert agrees(talk) == usual
    settled(talk)
    store.close()


def test_an_unclear_name_is_refused_under_the_write_lock_like_any_other(store: Store) -> None:
    """The next sentence waits as long after it as after a request that is kept."""
    for name in ("Mia Keller", "Mia Huber"):
        store.add_person(name, "adult")
    steps: list[list[str]] = []
    for name in ("Mia", "Tom"):
        written: list[str] = []
        talk = conversation(store)
        store._db.set_trace_callback(written.append)
        outcome = keeps(talk, name, turn=1).result(20)
        store._db.set_trace_callback(None)
        assert outcome == ("refused" if name == "Mia" else "claimed")
        steps.append([text.split()[0] for text in written if not text.startswith("PRAGMA")])
    assert [each[0] for each in steps] == ["BEGIN", "BEGIN"]
    assert "SELECT" in steps[0] and "INSERT" not in steps[0]


@pytest.mark.parametrize("then", ["the voice agrees again", "the core ends"])
def test_nobody_confirms_a_request_once_the_voice_said_no(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, then: str
) -> None:
    """Also while the deletion waits, and after it failed. The next write makes up for it."""
    store = Store(tmp_path / "state.db")
    monkeypatch.setattr("pebbo.store.BUSY_SECONDS", 0.2)
    mia, talk = store.add_person("Mia", "adult"), conversation(store)
    keeps(talk, "Mia", turn=1)
    settled(talk)
    [claim] = store.voice_claims()
    with closing(sqlite3.connect(tmp_path / "state.db", isolation_level=None)) as busy:
        busy.execute("BEGIN IMMEDIATE")
        assert talk.voice_requests.heard("Nein, doch nicht", turn=2) is not None
        assert store.voice_claims() == []
        settled(talk)
        busy.execute("ROLLBACK")
    row = "SELECT count(*) FROM voice_claims"
    assert store._db.execute(row).fetchone()[0] == 1  # The deletion failed.
    if then == "the core ends":
        with local_client(create_app(store=store)):
            pass
        assert store._db.execute(row).fetchone()[0] == 0  # Before anything else writes or closes it.
        store.close()
        store = Store(tmp_path / "state.db")
        assert store.voice_claims() == [] and store._db.execute(row).fetchone()[0] == 0
    else:  # An old page can neither confirm nor reject it. With the next write it goes.
        assert not store.reject_voice_claim(claim.id)
        assert store.confirm_voice_claim(claim.id, mia.id, lambda _old, _n, new: (new, 1)) == "gone"
        keeps(talk, "Mia", turn=3)
        settled(talk)
        [new] = store.voice_claims()
        assert new.id != claim.id and store._db.execute(row).fetchone()[0] == 1
    store.close()


@pytest.mark.parametrize("answers", [[False], [True, False]], ids=["before", "while it is stored"])
def test_a_body_removed_meanwhile_leaves_no_request(store: Store, answers: list[bool]) -> None:
    talk, asked = conversation(store), iter(answers)

    def stands() -> bool:
        assert store.voice_claims() == []  # Nobody can confirm it before this is sure.
        return next(asked)

    kept = keeps(talk, "Mia", turn=1, stands=stands)
    assert kept.result(20) == "refused" and store.voice_claims() == []
    assert store._db.execute("SELECT count(*) FROM voice_claims").fetchone()[0] == 0


def test_a_no_before_the_request_is_stored_never_lets_anybody_see_it(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown: list[int] = []
    talk, go_on = conversation(store), threading.Event()
    monkeypatch.setattr(store, "show_voice_claim", shown.append)
    talk.voice_requests._thread.submit(go_on.wait, 20)
    kept = keeps(talk, "Mia", turn=1)
    talk.voice_requests.heard("Nein, doch nicht", turn=2)
    go_on.set()
    settled(talk)
    assert kept.result(20) == "claimed" and store.voice_claims() == [] and shown == []
    assert store._db.execute("SELECT count(*) FROM voice_claims").fetchone()[0] == 0


@pytest.mark.parametrize("no", [True, False], ids=["a no right after it", "a no to something else"])
def test_a_no_to_a_repeated_request_that_still_waits_counts_at_once(store: Store, no: bool) -> None:
    talk, go_on = conversation(store), threading.Event()
    store.add_person("Mia", "adult")
    keeps(talk, "Mia", turn=1)
    settled(talk)
    [claim] = store.voice_claims()
    talk.voice_requests._thread.submit(go_on.wait, 20)
    repeated = keeps(talk, "Mia", turn=5)
    talk.voice_requests.heard("Nein, doch nicht", turn=6 if no else 9)
    assert store.voice_claims() == ([] if no else [claim]) and not repeated.done()
    go_on.set()
    settled(talk)
    # The no ended the first one at once, so the sentence that waited makes another, which it ends too.
    assert repeated.result(20) == ("claimed" if no else "pending")
    assert store.voice_claims() == ([] if no else [claim])
    assert store._db.execute("SELECT count(*) FROM voice_claims").fetchone()[0] == (0 if no else 1)


@pytest.mark.parametrize("fails", ["the database is busy", "the body is gone"])
def test_a_no_after_a_repeated_request_that_failed_ends_the_earlier_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    monkeypatch.setattr("pebbo.store.BUSY_SECONDS", 0.2)
    store = Store(tmp_path / "state.db")
    store.add_person("Mia", "adult")
    talk = conversation(store)
    keeps(talk, "Mia", turn=1)
    settled(talk)
    assert len(store.voice_claims()) == 1
    with closing(sqlite3.connect(tmp_path / "state.db", isolation_level=None)) as busy:
        if fails == "the database is busy":
            busy.execute("BEGIN IMMEDIATE")
        repeated = keeps(talk, "Mia", turn=5, stands=lambda: fails != "the body is gone")
        assert repeated.result(20) in ("failed", "refused")
    talk.voice_requests.heard("Nein, doch nicht", turn=6)
    assert store.voice_claims() == []
    settled(talk)
    assert store._db.execute("SELECT count(*) FROM voice_claims").fetchone()[0] == 0
    store.close()


@pytest.mark.usefixtures("only_stand_in_models")
def test_a_no_counts_while_the_action_agent_still_decides(monkeypatch: pytest.MonkeyPatch) -> None:
    """It comes right after the sentence that agreed again, also if that one never gets anywhere."""

    async def run() -> None:
        with fake_ollama(lambda _kind, _body: {}) as ollama:
            stage = Stage(ollama, wake=True)
            async with stage.running(monkeypatch):
                stage.does(("introduce", {"name": "Mia"}))
                await stage.say(GUEST, AGREES, seconds=3.0)
                await stage.until(lambda: len(stage.store.voice_claims()) == 1)
                await stage.silence()
                stage.does(("introduce", {"name": "Mia"}))
                decide = stage.hold("decide")
                await stage.say(GUEST, AGREES, seconds=3.0)
                await stage.while_thinking("decide")
                await stage.say(GUEST, "Nein", seconds=3.0)
                await stage.until(lambda: not stage.store.voice_claims())
                decide.set()
                await stage.silence()
                assert stage.store.voice_claims() == []
            stage.store.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("first", "again", "between"),
    [
        ("Anna-Lena", "Anna Lena", None),
        ("Mia", "Mia", "Mia Meier"),
        ("Mia", "Mia Meier", "Mia Meier"),
        ("Mia", "Tom", None),
    ],
    ids=["written differently", "a profile since", "its full name", "somebody else"],
)
def test_a_no_right_after_an_introduction_ends_every_request(
    store: Store, first: str, again: str, between: str | None
) -> None:
    talk = conversation(store)
    keeps(talk, first, turn=1)
    settled(talk)
    if between is not None:
        store.add_person(between, "adult")
    keeps(talk, again, turn=5)
    settled(talk)
    assert len(store.voice_claims()) == (2 if again == "Tom" else 1)
    talk.voice_requests.heard("Nein, doch nicht", turn=6)
    assert store.voice_claims() == []
    settled(talk)
    assert store._db.execute("SELECT count(*) FROM voice_claims").fetchone()[0] == 0


@pytest.mark.parametrize("became", ["open", "rejected"])
def test_the_full_name_of_a_new_profile_asks_nothing_twice(store: Store, became: str) -> None:
    talk = conversation(store)
    keeps(talk, "Mia", turn=1)
    settled(talk)
    store.add_person("Mia Meier", "adult")
    [claim] = store.voice_claims()
    if became == "rejected":
        store.reject_voice_claim(claim.id)
    assert keeps(talk, "Mia Meier", turn=2).result(20) == ("pending" if became == "open" else "refused")
    assert store.voice_claims() == ([claim] if became == "open" else [])


@pytest.mark.parametrize("said", ["Anna", "Anna Keller"])
def test_a_request_for_a_similar_name_does_not_stand_in_for_a_new_profile(store: Store, said: str) -> None:
    talk = conversation(store)
    hanna = store.add_person("Hanna", "adult")
    keeps(talk, "Anna", turn=1)
    settled(talk)
    anna = store.add_person("Anna Keller", "adult")
    assert keeps(talk, said, turn=2).result(20) == "claimed"
    assert {claim.person_id for claim in store.voice_claims()} == {hanna.id, anna.id}


def test_a_name_that_belongs_to_somebody_else_by_now_makes_a_request_of_its_own(store: Store) -> None:
    talk = conversation(store)
    before = store.add_person("Anna", "adult")
    keeps(talk, "Anna", turn=1)
    settled(talk)
    store.update_person(before.id, name="Johanna")
    now = store.add_person("Anna", "adult")
    assert keeps(talk, "Anna", turn=2).result(20) == "claimed"
    assert {claim.person_id for claim in store.voice_claims()} == {before.id, now.id}
    talk.voice_requests.heard("Nein, doch nicht", turn=3)
    settled(talk)
    assert store._db.execute("SELECT count(*) FROM voice_claims").fetchone()[0] == 0


def test_a_no_counts_after_an_agreement_that_was_heard_badly(store: Store) -> None:
    talk = conversation(store)
    keeps(talk, "Mia", turn=1)
    settled(talk)
    talk.turn_count = 1
    assert "noch einmal" in hears(talk, UNCLEAR + AGREES)[0][1]
    hears(talk, "Nein, doch nicht")
    assert store.voice_claims() == []


def test_the_end_waits_for_a_no_that_still_waits_for_its_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Which request it means is only known once that request is stored."""
    store = Store(tmp_path / "state.db")
    talk, go_on = conversation(store), threading.Event()
    withdraw = store.withdraw_voice_claims
    failed: list[set[int]] = []

    def fails_once(claims: Iterable[int]) -> None:
        if not failed:
            failed.append(set(claims))
            store.end_voice_claims(failed[0])
            raise sqlite3.OperationalError("database is locked")
        withdraw(claims)

    monkeypatch.setattr(store, "withdraw_voice_claims", fails_once)
    finish = store.finish_withdrawals

    def ends() -> None:
        threading.Timer(0.3, go_on.set).start()
        finish()

    monkeypatch.setattr(store, "finish_withdrawals", ends)
    talk.voice_requests._thread.submit(go_on.wait, 20)
    keeps(talk, "Mia", turn=1)
    talk.voice_requests.heard("Nein, doch nicht", turn=2)
    with local_client(create_app(store=store)):
        pass
    assert len(failed) == 1 and len(failed[0]) == 1  # The deletion failed once while Pebbo ended.
    assert store._db.execute("SELECT count(*) FROM voice_claims").fetchone()[0] == 0
    store.close()


def test_all_requests_of_a_conversation_are_taken_back_at_once(store: Store) -> None:
    """The same steps for none and for three, so nobody can count them by the time."""
    written: list[str] = []
    for names in ([], ["Mia", "Tom", "Lena"]):
        talk = conversation(store)
        for name in names:
            keeps(talk, name, turn=1)
        settled(talk)
        assert len(store.voice_claims()) == len(names)
        store._db.set_trace_callback(lambda text: written.append(text.split()[0]))
        talk.voice_requests.heard("Vergiss meine Stimme", turn=9)
        settled(talk)
        store._db.set_trace_callback(None)
        assert store.voice_claims() == []
        assert (written.count("BEGIN"), written.count("COMMIT")) == (1, 1)
        written.clear()


def test_a_no_right_after_a_repeated_introduction_takes_it_back(store: Store) -> None:
    talk = conversation(store)
    for _ in range(2):
        hears(talk, "Ich bin Mia und du darfst dir meine Stimme merken")
    assert len(store.voice_claims()) == 1
    hears(talk, "Nein, doch nicht")
    assert store.voice_claims() == []


# Everything that leaves a conversation -------------------------------------------------------

SCENE: dict[str, list[tuple[str, list[Call]]]] = {
    "de": [
        ("Ich bin Mia", [("introduce", {"name": "Mia"})]),
        ("Ich bin Mia und du darfst dir meine Stimme merken", [("introduce", {"name": "Mia"})]),
        ("Ich bin Mia und du darfst dir meine Stimme merken", [("introduce", {"name": "Mia"})]),
        ("Merk dir bitte, dass ich Quitten mag", [("remember", {"text": "Mag Quitten", "explicit": True})]),
        ("Kennst du eigentlich die Mia?", []),
    ],
    "en": [
        ("I'm Mia", [("introduce", {"name": "Mia"})]),
        ("I'm Mia and you may remember my voice", [("introduce", {"name": "Mia"})]),
        ("I'm Mia and you may remember my voice", [("introduce", {"name": "Mia"})]),
        ("Please remember that I like quinces", [("remember", {"text": "Mag Quitten", "explicit": True})]),
        ("Do you actually know Mia?", []),
    ],
}


def played_out(
    monkeypatch: pytest.MonkeyPatch, path: Path, state: str, language: str, body: bool
) -> dict[str, list[Any]]:
    """What each channel carried while a guest introduces themselves twice and then goes on talking."""
    monkeypatch.setattr(voice_stage, "Store", lambda _path: Store(path))

    async def run() -> Stage:
        with fake_ollama(lambda _kind, _body: {}) as ollama:
            stage = Stage(ollama, wake=True, body=body)
            STATES[state](stage.store)
            stage.store.close()
            stage.store = Store(path)
            async with stage.running(monkeypatch):
                stage.state.language = language
                for sentence, calls in SCENE[language]:
                    stage.does(*calls)
                    # The action agent decides beside the answer, so which of the two comes first is chance.
                    # Here it is always the answer, or the order of the messages would be chance as well.
                    decide, answers = stage.hold("decide"), stage.played.count(stage.answer)
                    await stage.say(GUEST, sentence, seconds=3.0)
                    await stage.while_thinking("decide")
                    await stage.until(lambda n=answers: stage.played.count(stage.answer) > n)  # type: ignore[misc]
                    await stage.until(lambda: not stage.playing and not stage.speaking)
                    await stage.handled()
                    decide.set()
                    await stage.silence()
                requests.extend(stage.requests())
            return stage

    requests: list[Any] = []
    stage = asyncio.run(run())
    own = [message["data"] for message in stage.sent if message.get("type") == "server-message"]
    states = [str(message["type"]) for message in stage.sent if message.get("type") != "server-message"]
    stage.store.close()
    return {
        "voice": stage.played,
        "captions": [data for data in own if data["type"] in ("heard", "says")],
        "face": [data for data in own if data["type"] in ("emotion", "wake")],
        "messages to the page": [*own, *states],
        "face of a body": stage.events,
        "conversation model": stage.seen,
        "action agent": requests,
    }


@pytest.fixture(scope="module")
def usually() -> dict[tuple[str, bool], dict[str, list[Any]]]:
    """What each channel carries if nobody has the name, played out once for each language and client."""
    return {}


@pytest.mark.usefixtures("only_stand_in_models")
@pytest.mark.parametrize("state", OTHERS)
@pytest.mark.parametrize("body", [False, True], ids=["PC app", "body"])
@pytest.mark.parametrize("language", ["de", "en"])
def test_every_channel_carries_the_same_whoever_has_the_name(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    usually: dict[tuple[str, bool], dict[str, list[Any]]],
    language: str,
    body: bool,
    state: str,
) -> None:
    now = datetime(2026, 12, 7, 10, 30, tzinfo=clock.timezone())
    monkeypatch.setattr(clock, "now", lambda: now)
    if (language, body) not in usually:
        usual = played_out(monkeypatch, tmp_path / "nobody.db", NOBODY, language, body)
        thanks = [text for text in usual["voice"] if re.match("Danke, Mia|Thank you, Mia", text)]
        assert len(thanks) == 2, usual["voice"]
        notice = (
            "Danke, Mia. Im Kontrollzentrum steht, wie es mit deiner Stimme weitergeht, auch wenn "
            "dort keine Anfrage erscheint."
            if language == "de"
            else "Thank you, Mia. The control centre shows what happens next with your voice, also if "
            "no request appears there."
        )
        assert " ".join(usual["voice"]).count(notice) == 2, usual["voice"]
        refusal = {"de": GUEST_UNKNOWN, "en": GUEST_UNKNOWN.en}[language]
        assert refusal in " ".join(usual["voice"]), usual["voice"]
        assert usual["face of a body"] if body else usual["captions"] and usual["face"]
        usually[language, body] = usual
    usual = usually[language, body]
    carried = played_out(monkeypatch, tmp_path / "state.db", state, language, body)
    assert carried.keys() == usual.keys()
    parts = {channel: first_difference(usual[channel], carried[channel]) for channel in usual}
    assert not any(parts.values()), "\n".join(f"{state}, {at}: {what}" for at, what in parts.items() if what)
