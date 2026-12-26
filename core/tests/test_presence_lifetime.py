"""Where Pebbo believes someone is ends with the voice it recognised (decisions 108 and 160).

The database gives the number of a removed person to the next one. Neither their presence nor
the right to hear something private may go along, also when nobody told the delivery service
yet. All people and voices are synthetic, and the models are stand-ins.
"""

import asyncio
import threading
from datetime import timedelta

import pytest
from number_reuse import give_numbers_again
from test_delivery import GUEST, MINUTE, UNSURE, Home, Phones, Stage, rounds, scene, settings, until
from test_routines import active_routine
from withdrawals import WAYS, end

from pebbo import clock
from pebbo.presence import PresenceEvent, presence_for
from pebbo.routines.engine import RoutineScheduler
from pebbo.store import Person
from pebbo.tools import builtin_tools

__all__ = ["settings"]  # A fixture.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")


@pytest.mark.parametrize("how", WAYS)
def test_whoever_has_the_number_afterwards_is_not_near(how: str) -> None:
    home = Home()
    desk = home.desk()
    home.hear(desk, home.alex)
    assert home.place(home.alex) == "near"

    now = end(home.store, home.alex, how)
    assert home.place(home.alex) == "unknown" and home.delivery.signals(home.alex.id) == []
    if now is None:
        return
    home.remind(now)
    assert home.run() == [("queued", "unknown")] and home.said == []
    if how == "voice off":
        return
    # A voice that is recognised now counts again. But the one from before was another voice,
    # whatever its number, and may still be in the room.
    home.clock.advance(MINUTE)
    home.enrol(now)
    home.hear(desk, now)
    assert home.place(now) == "home"
    home.remind(now, "Privates")
    assert ("queued", "others_present") in home.run() and home.said == []

    home.clock.advance(home.delivery.whereabouts.near_after - MINUTE + 1)
    home.hear(desk, now)
    assert home.place(now) == "near"
    home.run()
    assert any("Privates" in text for _, text in home.said)


@pytest.mark.parametrize("how", WAYS)
def test_an_identification_from_before_does_not_make_anyone_near(how: str) -> None:
    home = Home()
    desk, kitchen = home.desk("desk"), home.desk("kitchen")
    home.hear(kitchen, home.sara)
    assert home.place(home.sara) == "near"

    async def play() -> None:
        home.voices.hold = threading.Event()
        await desk.begin()
        await desk.sound(home.alex)
        await desk.end(wait=False)
        await asyncio.sleep(0.05)
        end(home.store, home.alex, how)
        home.voices.hold.set()
        await desk.identified()

    scene(play)
    assert home.place(home.alex) == "unknown" and home.delivery.signals(home.alex.id) == []
    assert not presence_for(home.store).near_people() - {home.sara.id}
    # Nobody knows any more whose voice it was, so it silences Pebbo like a guest's.
    home.remind(home.sara)
    assert home.run() == [("queued", "others_present")] and home.said == []


@pytest.mark.parametrize("told", [True, False], ids=["told", "found-out"])
def test_the_voice_of_someone_who_was_removed_keeps_pebbo_silent_towards_the_next_one(told: bool) -> None:
    home = Home()
    api = Phones(home)
    desk, kitchen = home.desk("desk"), home.desk("kitchen")
    home.hear(kitchen, home.alex)
    if told:
        assert api.control.delete(f"/api/control/people/{home.alex.id}").status_code == 204
    else:
        home.store.remove_person(home.alex.id)
    give_numbers_again(home.store)
    mia = home.store.add_person("Mia", "adult")
    assert mia.id == home.alex.id
    home.enrol(mia)
    home.hear(desk, mia)
    home.remind(mia, "Geschenk")
    assert home.run() == [("queued", "others_present")] and home.said == []

    # Counted from when Alex was heard, not from the change.
    home.clock.advance(home.delivery.whereabouts.near_after + 1)
    home.hear(desk, mia)
    assert home.run() == [("spoken", None)]
    assert len(home.said) == 1 and "Mia" in home.said[0][1] and "Geschenk" in home.said[0][1]


@pytest.mark.parametrize("told", [True, False], ids=["told", "found-out"])
def test_the_voice_of_someone_who_was_removed_still_keeps_pebbo_silent_towards_others(told: bool) -> None:
    home = Home()
    api = Phones(home)
    desk, kitchen = home.desk("desk"), home.desk("kitchen")
    home.hear(kitchen, home.alex)
    if told:
        assert api.control.delete(f"/api/control/people/{home.alex.id}").status_code == 204
    else:
        home.store.remove_person(home.alex.id)
    home.hear(desk, home.sara)
    home.remind(home.sara)
    assert home.run() == [("queued", "others_present")] and home.said == []

    home.clock.advance(10 * MINUTE + 1)
    home.hear(desk, home.sara)
    assert home.place(home.sara) == "near"


@pytest.mark.parametrize("how", WAYS)
def test_a_reminder_that_waits_is_not_said_once_the_voice_it_relies_on_is_gone(how: str) -> None:
    home = Home()
    desk = home.desk()
    home.hear(desk, home.alex)
    home.remind(home.alex, "Privates von Alex")

    async def play() -> list[tuple[str, str | None]]:
        await desk.pebbo_speaks(True)  # An answer is still playing.
        assert await home.round() == []
        end(home.store, home.alex, how)
        await desk.pebbo_speaks(False)
        return await home.round()

    # The reminder of a removed person is gone. Otherwise it goes to the phone.
    kept = how not in ("replaced", "removed")
    assert scene(play) == ([("queued", "withdrawn")] if kept else [])
    assert home.said == []
    assert home.outbox(home.alex) == (["Privates von Alex"] if kept else [])


def test_a_voice_that_is_deleted_during_synthesis_keeps_a_real_pipeline_silent() -> None:
    home = Home()

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.alex)
            home.remind(home.alex)
            stage.voice.wait = asyncio.Event()
            assert await home.delivery.router.run() == []
            await until(lambda: len(stage.voice.texts) == 1)
            home.store.reset_voice(home.alex.id)
            stage.voice.wait.set()
            assert await rounds(home, 1) == [("queued", "withdrawn")]
            # What comes after it is heard, so the reminder would have been by now as well.
            await stage.answer("Gern.")
            await until(lambda: stage.loudspeaker.heard(2) > 0)
            assert stage.loudspeaker.heard(1) == 0 and stage.played == []

    scene(play)


@pytest.mark.parametrize(("other", "seconds"), [(GUEST, 2.0), (GUEST, 0.4), (UNSURE, 2.0)])
@pytest.mark.parametrize("answers", [True, False], ids=["pebbo-speaks-between", "in-one-go"])
def test_another_voice_between_two_sentences_keeps_a_real_pipeline_silent(
    other: int, seconds: float, answers: bool
) -> None:
    home = Home()

    async def play() -> None:
        async with Stage(home) as stage:
            # Together all of this sounds like Sara, who spoke first.
            await stage.hears(home.sara, 4.0)
            await stage.hears(other, seconds)
            if answers:
                await stage.answer("Gern.")
                await until(lambda: stage.loudspeaker.heard(1) > 0.5)
            await stage.hears(home.sara, 4.0)
            assert stage.state.person is not None and stage.state.person.id == home.sara.id
            turn = stage.state.begin_turn({"role": "user", "content": "Danke dir"})
            assert not turn.confirms(home.sara.id)
            home.remind(home.sara)
            assert await rounds(home, 1) == [("queued", "others_present")]
            assert not any("erinnern" in text for text in stage.voice.texts) and stage.played == []

    scene(play)


# The presence routines use ---------------------------------------------------


@pytest.mark.parametrize("how", WAYS)
def test_presence_for_routines_ends_with_the_voice(how: str) -> None:
    home = Home()
    presence = presence_for(home.store)
    events: list[PresenceEvent] = []
    presence.subscribe(events.append)
    home.hear(home.desk(), home.alex)
    assert presence.is_near(home.alex.id) and len(events) == 1

    now = end(home.store, home.alex, how)
    assert presence.status(home.alex.id) == "unknown"
    assert presence.near_people() == set() and presence.last_heard(home.alex.id) is None
    # What was recognised before does not count any more, and nobody leaves.
    presence.heard(home.alex.id, epoch=home.alex.voice_epoch)
    assert presence.update(clock.now().timestamp() + 86400) == [] and len(events) == 1
    if how == "replaced":
        assert now is not None
        home.enrol(now)
        home.hear(home.desk(), home.alex.id)
        assert [event.kind for event in events] == ["arrive", "arrive"]


@pytest.mark.parametrize("replaced", [True, False])
def test_an_arrival_nobody_looked_at_yet_is_not_the_next_persons(replaced: bool) -> None:
    home = Home()
    routine = RoutineScheduler(home.store, builtin_tools())
    active_routine(home.store, home.sara, trigger={"type": "arrive", "who": home.alex.id})
    home.hear(home.desk(), home.alex)
    if replaced:
        end(home.store, home.alex, "replaced")
    runs = asyncio.run(routine.tick(clock.now() + timedelta(seconds=1)))
    assert len(runs) == (0 if replaced else 1)


def test_only_the_persons_own_number_is_forgotten() -> None:
    home = Home()
    presence = presence_for(home.store)
    people: list[Person] = [home.sara, home.alex]
    for person in people:
        presence.heard(person.id)
    end(home.store, home.alex, "replaced")
    assert presence.near_people() == {home.sara.id}
