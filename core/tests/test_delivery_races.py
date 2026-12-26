"""Changes of speaker, pairing and reminder while work for the old one is still pending."""

import asyncio
import threading
import time
from collections.abc import Collection
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from test_delivery import (
    CHUNK_SECONDS,
    Home,
    Phones,
    Stage,
    replace_alex,
    rounds,
    scene,
    settings,
)

from pebbo import store
from pebbo.delivery import OpenDelivery, OutboxEvent
from pebbo.people.speaker import SAMPLE_RATE, Identification

__all__ = ["settings"]  # The delivery tests' clock and local network.

pytestmark = pytest.mark.usefixtures("only_stand_in_models")


@pytest.mark.parametrize("late", [False, True], ids=["stopped before", "stopped while the new one waits"])
def test_an_identical_replacement_owns_its_own_audio_and_receipt(
    monkeypatch: pytest.MonkeyPatch, late: bool
) -> None:
    home = Home()
    api = Phones(home)
    _, alex = api.pair(home.alex)
    frozen = SimpleNamespace(time=home.clock, monotonic=time.monotonic)
    with monkeypatch.context() as patch:
        patch.setattr(store, "time", frozen)
        old = home.remind(home.alex)
    assert home.run() == [("queued", "unknown")]
    assert [item["id"] for item in api.notifications(alex)] == [old.id]
    (previous,) = home.delivery.book.open()

    async def play() -> None:
        async with Stage(home) as stage:
            await stage.hears(home.alex)
            speaker = stage.loudspeaker
            speaker.pause_after = CHUNK_SECONDS
            router = home.delivery.router
            removed, stopped = stage.announcements.removed, asyncio.Event()

            def noted(*stages: Any, again: bool = False) -> None:
                removed(*stages, again=again)
                if stages == ("synthesis",):  # Said by the gate, the last one that the stop reaches.
                    stopped.set()

            monkeypatch.setattr(stage.announcements, "removed", noted)
            assert await router.run() == []
            await asyncio.wait_for(speaker.handoff.wait(), 10)
            try:
                # The router has not been told. Even the time of creation can repeat.
                kim = replace_alex(home, None)
                with monkeypatch.context() as patch:
                    patch.setattr(store, "time", frozen)
                    new = home.remind(kim)
                assert new == old
                _, phone = api.pair(kim)
                home.clock.advance(home.delivery.whereabouts.near_after + 1)
                await stage.hears(kim)
                await asyncio.wait_for(stopped.wait(), 10)
                if late:
                    synthesise = stage.announcements.synthesise

                    def overtaken(number: int) -> bool:
                        # What the gate does when the stop arrives only now.
                        monkeypatch.setattr(stage.announcements, "synthesise", synthesise)
                        stage.announcements.interrupted()
                        stage.announcements.removed("synthesis", again=True)
                        return synthesise(number)

                    monkeypatch.setattr(stage.announcements, "synthesise", overtaken)
                assert await router.run() == []
                router.closed([previous])
                assert api.acknowledge(alex, [old.id]) == 401
                assert api.notifications(phone) == []
            finally:
                speaker.reading.set()
            if late:
                # Not a word was said, so it waits on the right phone and may still be said once.
                assert await rounds(home, 1) == [("queued", "withdrawn")]
                assert speaker.heard(2) == 0 and api.acknowledge(alex, [old.id]) == 401
                assert [(n["id"], n["spoken"]) for n in api.notifications(phone)] == [(new.id, False)]
            assert await rounds(home, 1) == [("spoken", None)]
            assert speaker.heard(1) == CHUNK_SECONDS
            # After the near window the new reminder uses the late wording, a 600 ms tone.
            assert stage.voice.texts[-1].startswith("Kim, du hattest")
            assert speaker.heard(2) == 0.6
            (current,) = home.delivery.book.open()
            assert current.played_at == home.clock() and (current.queued_at is not None) == late
            home.clock.advance(180)
            if not late:
                assert await rounds(home, 1) == [("queued", "unacknowledged")]
            assert [(n["id"], n["spoken"]) for n in api.notifications(phone)] == [(new.id, True)]
            assert await home.round() == []

    scene(play)


@pytest.mark.parametrize("change", ["both", "reset", "replaced"])
def test_two_phones_acknowledge_while_the_profile_changes(
    change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = Home()
    api = Phones(home)
    phones = [api.pair(home.alex, name)[1] for name in ("Desk", "Pocket")]
    old = home.remind(home.alex)
    home.run()
    for headers in phones:
        assert [n["id"] for n in api.notifications(headers)] == [old.id]
    events: list[OutboxEvent] = []
    home.delivery.router.subscribe(events.append)
    book = home.delivery.book
    acknowledge = book.acknowledge_served
    ready = threading.Barrier(3, timeout=10)
    release = threading.Event()

    def pending(token: str, ids: Collection[int]) -> list[OpenDelivery]:
        ready.wait()
        assert release.wait(10)
        return acknowledge(token, ids)

    monkeypatch.setattr(book, "acknowledge_served", pending)

    async def play() -> None:
        tasks = [asyncio.create_task(asyncio.to_thread(api.acknowledge, p, [old.id])) for p in phones]
        try:
            await asyncio.to_thread(ready.wait)
            if change == "reset":
                home.store.reset_voice(home.alex.id)
            if change == "replaced":
                kim = replace_alex(home, None)
                new = home.remind(kim, "Paket")
                assert new.id == old.id
                await home.round()
                _, phone = api.pair(kim)
                assert [n["id"] for n in api.notifications(phone)] == [new.id]
        finally:
            release.set()
        result = await asyncio.gather(*tasks)
        if change == "replaced":
            assert result == [401, 401] and home.outbox(kim) == ["Paket"]
            assert [event.kind for event in events] == ["queued"]
        else:
            # Voice consent does not revoke a phone pairing.
            assert result == [204, 204] and home.outbox(home.alex) == []
            assert [event.kind for event in events] == ["closed"]

    scene(play)


def test_a_second_speaker_overtakes_a_pending_check_without_extra_comparisons(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = Home()
    desk = home.desk()
    identify = home.voices.identify
    checks: list[int] = []
    waiting, release = threading.Event(), threading.Event()

    def counted(samples: np.ndarray) -> Identification | None:
        checks.append(len(samples))
        if len(checks) == 1:
            waiting.set()
            assert release.wait(10)
        return identify(samples)

    monkeypatch.setattr(home.voices, "identify", counted)
    monkeypatch.setattr(desk.tap, "_clock", home.clock)

    async def play() -> None:
        await desk.begin()
        await desk.sound(home.sara, 3)
        await desk.end(wait=False)
        try:
            assert await asyncio.to_thread(waiting.wait, 10)
            await desk.say(home.alex, 2)
            home.remind(home.alex)
            assert await home.round() == [("queued", "others_present")]
        finally:
            release.set()
        await desk.state.settled(timeout=10)
        assert not home.delivery.whereabouts._open
        home.remind(home.sara, "Paket")
        assert await home.round() == [("queued", "others_present")]
        assert home.said == []
        assert home.outbox(home.sara) == ["Paket"] and home.outbox(home.alex) == ["Tee"]
        assert checks == [3 * SAMPLE_RATE, 5 * SAMPLE_RATE, 2 * SAMPLE_RATE]

    scene(play)
