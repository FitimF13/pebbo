"""The connections of paired bodies: whom they belong to, what ends them and what they may use.

Most tests play the network side of the WebSocket themselves, so that they decide when a body
takes a message, answers or stays silent. The core's gateway, its sessions, the pipeline's
transport and Opus are real. Bodies, tokens and sound are synthetic.
"""

import asyncio
import contextlib
import json
import socket
import sqlite3
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import httpx
import numpy as np
import pytest
import uvicorn
import websockets
from bodies import pair_body, token_of
from clients import LOCAL_ADDRESS, LOCAL_URL, local_client
from consents import agree, known_by_voice
from fastapi import FastAPI, WebSocket
from loguru import logger
from number_reuse import give_numbers_again
from pipecat.audio.vad.vad_analyzer import VADAnalyzer
from pipecat.frames.frames import (
    Frame,
    InputAudioRawFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMMessagesAppendFrame,
    LLMTextFrame,
    OutputAudioRawFrame,
    TTSAudioRawFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.settings import TTSSettings
from pipecat.services.tts_service import TTSService
from pipecat.workers.runner import WorkerRunner
from test_players import LIST, PLAY
from test_players import Home as Players
from voice_stage import Clock

from pebbo import clock
from pebbo.access import SERVER_OPTIONS
from pebbo.app import create_app
from pebbo.config import VoiceConfig
from pebbo.delivery import Allowed, Announcer, Assessment, Said, delivery_for
from pebbo.delivery.book import DeliverySettings
from pebbo.devices import gateway, sessions
from pebbo.devices.opus import OpusDecoder, OpusEncoder
from pebbo.people.speaker import SpeakerRecognizer
from pebbo.presence import presence_for
from pebbo.reminders import ReminderScheduler
from pebbo.routines.engine import RoutineScheduler
from pebbo.routines.storage import routine_book
from pebbo.routines.tools import register_routine_tools
from pebbo.store import Device, Person, Store
from pebbo.timers import LocalTimers
from pebbo.tools.memory import register_memory_tools
from pebbo.tools.registry import Tool, ToolContext, ToolRegistry, ToolResult
from pebbo.tools.timers import register_timer_tools
from pebbo.voice import assistant, pipeline, timer_stop
from pebbo.voice.announce import AnnouncementEndFrame, AnnouncementStartFrame
from pebbo.voice.floor import Floor
from pebbo.voice.session import ConversationState, SpokenTurn
from pebbo.voice.session import Voice as HeardVoice
from pebbo.voice.timer_stop import TimerStop

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

HELLO = json.dumps({"type": "hello", "version": 1, "transport": "websocket"})
QUIET, LOUD = 0, 9000


def packets(seconds: float, level: int = LOUD) -> list[bytes]:
    """Sound as a body sends it: a tone in packets of 60 ms."""
    moments = np.arange(round(seconds * gateway.INPUT_RATE)) / gateway.INPUT_RATE
    tone = (np.sin(moments * 2 * np.pi * 440) * level).astype(np.int16)
    return OpusEncoder(gateway.INPUT_RATE).encode(tone.tobytes())


def unreadable(*_arguments: object) -> Any:
    """Stands in for a method of the database that cannot be asked right now."""
    raise sqlite3.OperationalError("synthetic")


async def until(done: Callable[[], bool], seconds: float = 10.0) -> None:
    async with asyncio.timeout(seconds):
        while not done():
            await asyncio.sleep(0.005)


class Ears(FrameProcessor):
    """Stands where speech recognition would be, and only measures what arrives."""

    def __init__(self) -> None:
        super().__init__()
        self.samples = 0
        self.loudest = 0
        # Cleared while speech recognition is busy with something.
        self.free = asyncio.Event()
        self.free.set()

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, InputAudioRawFrame):
            await self.free.wait()
            sound = np.frombuffer(frame.audio, dtype=np.int16)
            self.samples += len(sound)
            self.loudest = max(self.loudest, int(np.abs(sound.astype(np.int32)).max()))
            return
        await self.push_frame(frame, direction)


class Conversation:
    """Takes the place of the voice pipeline between the real input and output of a body."""

    def __init__(self, transport: gateway.BodyTransport, options: dict[str, Any]) -> None:
        self.transport = transport
        self.events: Callable[[dict[str, str]], Awaitable[None]] = options["events"]
        self.ears = Ears()
        self.woken = 0
        self.stopped = 0
        self.over = False
        self.worker = PipelineWorker(
            Pipeline([transport.input(), self.ears, transport.output()]), params=PipelineParams()
        )

        async def wake() -> None:
            self.woken += 1

        def stop() -> None:
            self.stopped += 1

        options["on_wake_handler"](wake)
        options["on_abort_handler"](stop)

    async def say(self, seconds: float = 0.3) -> None:
        samples = np.full(round(seconds * gateway.OUTPUT_RATE), LOUD, dtype=np.int16)
        await self.worker.queue_frames(
            [OutputAudioRawFrame(audio=samples.tobytes(), sample_rate=gateway.OUTPUT_RATE, num_channels=1)]
        )


class Core:
    """One instance: its database and the conversations with its bodies."""

    def __init__(self, path: Path | str = ":memory:") -> None:
        self.store = Store(path)
        self.sessions = sessions.sessions_for(self.store)
        self.conversations: list[Conversation] = []
        self.lines: list[Line] = []
        # Set to keep every conversation from stopping when its connection ends.
        self.stuck: asyncio.Event | None = None
        # The voice services, for a conversation that is the real one.
        self.voice: Any = None

    async def converse(self, transport: Any, **options: Any) -> None:
        conversation = Conversation(transport, options)
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(conversation.worker)

        @transport.event_handler("on_client_connected")  # type: ignore[untyped-decorator]
        async def connected(_transport: object, _client: object) -> None:
            self.conversations.append(conversation)

        @transport.event_handler("on_client_disconnected")  # type: ignore[untyped-decorator]
        async def disconnected(_transport: object, _client: object) -> None:
            await runner.cancel()

        try:
            await runner.run()
            if self.stuck is not None:
                await self.stuck.wait()
        finally:
            conversation.over = True

    def pair(self, number: int = 1, client: str = "") -> Device:
        """Body ``number`` shows a code and the owner enters it."""
        return pair_body(self.store, number, client)

    def line(self, device: Device, **headers: str) -> "Line":
        line = Line(self, device, headers)
        self.lines.append(line)
        return line

    async def talk(self, device: Device) -> tuple["Line", Conversation]:
        """A body connects, says hello and is in a conversation."""
        before = len(self.conversations)
        line = self.line(device)
        line.say(HELLO)
        await until(lambda: len(self.conversations) > before)
        return line, self.conversations[-1]

    @contextlib.asynccontextmanager
    async def control_centre(self) -> AsyncIterator[httpx.AsyncClient]:
        """The owner's browser, in the event loop of the conversations as in the real core."""
        network = httpx.ASGITransport(create_app(store=self.store), client=LOCAL_ADDRESS)
        async with httpx.AsyncClient(transport=network, base_url=LOCAL_URL) as client:
            yield client

    async def remove(self, device: Device) -> None:
        async with self.control_centre() as client:
            assert (await client.delete(f"/api/control/devices/{device.id}")).status_code == 204


class Line:
    """The body's end of one WebSocket, as the server hands it to the application."""

    def __init__(self, core: Core, device: Device, headers: dict[str, str]) -> None:
        headers = {
            "authorization": f"Bearer {token_of(device)}",
            "device-id": device.device_id,
            "client-id": device.client_id,
        } | {name.replace("_", "-"): value for name, value in headers.items()}
        self.accepted = False
        self.code: int | None = None
        self.sent: list[str | bytes] = []
        self._inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._inbox.put_nowait({"type": "websocket.connect"})
        # Cleared while the body takes nothing. Then a message waits as in a full network buffer.
        self.taking = asyncio.Event()
        self.taking.set()
        scope = {
            "type": "websocket",
            "path": "/xiaozhi/v1/",
            "headers": [(name.encode(), value.encode()) for name, value in headers.items()],
        }
        websocket = WebSocket(scope, self._inbox.get, self._send)
        self.served = asyncio.create_task(gateway.serve_body(websocket, core.store, _voice(core)))

    async def _send(self, message: Any) -> None:
        await self.taking.wait()
        if message["type"] == "websocket.accept":
            self.accepted = True
        elif message["type"] == "websocket.close":
            self.code = message["code"]
            self.hang_up()
        else:
            data = message.get("bytes")
            self.sent.append(message["text"] if data is None else data)

    def say(self, *messages: str | bytes) -> None:
        for message in messages:
            kind = "bytes" if isinstance(message, bytes) else "text"
            self._inbox.put_nowait({"type": "websocket.receive", kind: message})

    def hang_up(self) -> None:
        self._inbox.put_nowait({"type": "websocket.disconnect", "code": 1005})

    @property
    def waiting(self) -> int:
        return self._inbox.qsize()

    @property
    def sound(self) -> list[bytes]:
        return [message for message in self.sent if isinstance(message, bytes)]

    @property
    def messages(self) -> list[dict[str, Any]]:
        return [json.loads(message) for message in self.sent if isinstance(message, str)]

    async def end(self) -> int | None:
        """Wait until the core is done with this connection. Returns its close code."""
        await asyncio.wait_for(asyncio.shield(self.served), 10)
        # Refused before the handshake, which a body takes for a missing pairing.
        assert self.accepted or self.code in (None, sessions.NOT_PAIRED)
        return self.code


def _voice(core: Any) -> Any:
    if core.voice is not None:
        return core.voice
    return SimpleNamespace(store=core.store, converse=core.converse)


async def _converse(transport: Any, voice: Any, **options: Any) -> None:
    await voice.converse(transport, **options)


@pytest.fixture(autouse=True)
def _own_data(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PEBBO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(gateway, "_STOP_SECONDS", 5.0)


@pytest.fixture
def scene(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Runs a scene with cores of its own, and checks that it leaves no session behind."""
    monkeypatch.setattr(pipeline, "run_conversation", _converse)

    def run(play: Callable[..., Awaitable[None]], cores: int = 1) -> None:
        async def main() -> None:
            made = [Core() for _ in range(cores)]
            try:
                await play(*made)
            finally:  # Also after a failure, because a cancelled pipeline would never stop.
                for core in made:
                    if core.stuck is not None:
                        core.stuck.set()
                    for talk in core.conversations:
                        talk.ears.free.set()
                    for line in core.lines:
                        line.taking.set()
                        line.hang_up()
                        await line.end()
            for core in made:
                await until(lambda core=core: not core.sessions._busy)  # type: ignore[misc]
                assert not core.sessions._greeting and not core.sessions._talking
                core.store.close()

        asyncio.run(main())

    return run


# Whom a connection belongs to -------------------------------------------------


def test_two_bodies_of_one_instance_share_nothing(scene: Callable[..., None]) -> None:
    async def play(core: Core) -> None:
        one, two = core.pair(1), core.pair(2)
        first, first_talk = await core.talk(one)
        second, second_talk = await core.talk(two)
        assert first.messages[0]["session_id"] != second.messages[0]["session_id"]

        first.say(*packets(0.6), json.dumps({"type": "listen", "state": "detect"}), '{"type": "abort"}')
        await until(lambda: first_talk.ears.loudest > LOUD / 2 and first_talk.stopped == 1)
        await first_talk.say()
        await first_talk.events({"emotion": "surprised"})
        await until(lambda: len(first.sound) >= 4)
        assert first_talk.woken == 1
        assert (second_talk.ears.samples, second_talk.woken, second_talk.stopped) == (0, 0, 0)
        assert not second.sound and len(second.messages) == 1

        await core.remove(one)
        assert await first.end() == sessions.NOT_PAIRED
        second.say(*packets(0.3))
        await second_talk.say()
        await until(lambda: second_talk.ears.samples > 0 and len(second.sound) >= 4)
        assert gateway.is_online(core.store, two)

    scene(play)


def test_the_same_number_in_two_instances_is_two_bodies(scene: Callable[..., None]) -> None:
    async def play(home: Core, office: Core) -> None:
        at_home, at_work = home.pair(), office.pair()
        assert at_home.id == at_work.id and at_home.device_id == at_work.device_id
        line, _ = await home.talk(at_home)
        assert gateway.is_online(home.store, at_home) and not gateway.is_online(office.store, at_work)
        other, talk = await office.talk(at_work)
        assert not line.served.done()

        await home.remove(at_home)
        assert await line.end() == sessions.NOT_PAIRED
        assert gateway.is_online(office.store, at_work)
        await talk.say()
        await until(lambda: len(other.sound) >= 4)

        # The token of one instance opens nothing in the other one.
        stranger = office.line(at_home)
        assert await stranger.end() == sessions.NOT_PAIRED
        assert not stranger.accepted and not stranger.sent

    scene(play, cores=2)


@pytest.mark.parametrize(
    "headers",
    [{"authorization": "Bearer x"}, {"authorization": ""}, {"device_id": "02:00"}, {"client_id": "other"}],
)
def test_a_connection_must_show_the_whole_pairing(
    scene: Callable[..., None], headers: dict[str, str]
) -> None:
    async def play(core: Core) -> None:
        device = core.pair()
        line, _ = await core.talk(device)
        stranger = core.line(device, **headers)
        stranger.say(HELLO)
        assert await stranger.end() == sessions.NOT_PAIRED
        assert not stranger.accepted
        assert not line.served.done()  # It does not disturb the real body either.

    scene(play)


# Revocation -------------------------------------------------------------------


def test_nothing_leaves_after_a_body_was_removed(scene: Callable[..., None]) -> None:
    async def play(core: Core) -> None:
        device = core.pair()
        line, talk = await core.talk(device)
        await talk.say(5)
        await until(lambda: len(line.sound) >= 2)
        # The body takes nothing at the moment, so the next packet waits at the last step.
        line.taking.clear()
        await until(lambda: talk.transport._client._session._sending.locked())
        waiting = asyncio.create_task(talk.transport.send_json({"type": "llm", "emotion": "happy"}))
        await asyncio.sleep(0)

        sent = list(line.sent)
        async with asyncio.timeout(1):  # Nobody waits for a body that does not answer.
            await core.remove(device)
        line.taking.set()
        assert await waiting is False
        assert await talk.transport.send_json({"type": "tts", "state": "start"}) is False
        frame = OutputAudioRawFrame(audio=b"\0\0" * 960, sample_rate=gateway.OUTPUT_RATE, num_channels=1)
        assert await talk.transport.output().write_audio_frame(frame) is False
        assert await line.end() == sessions.NOT_PAIRED
        assert line.sent == sent
        assert talk.over

    scene(play)


def test_sound_that_a_removed_body_did_not_take_was_not_played(scene: Callable[..., None]) -> None:
    async def play(core: Core) -> None:
        device = core.pair()
        line, talk = await core.talk(device)
        output = talk.transport.output()
        frame = OutputAudioRawFrame(audio=b"\0\0" * 1440, sample_rate=gateway.OUTPUT_RATE, num_channels=1)
        assert await output.write_audio_frame(frame) is True
        line.taking.clear()
        writing = asyncio.create_task(output.write_audio_frame(frame))
        await until(lambda: talk.transport._client._session._sending.locked())
        await core.remove(device)
        assert await writing is False
        line.taking.set()
        assert await line.end() == sessions.NOT_PAIRED
        assert len(line.sound) == 1

    scene(play)


def test_withdrawal_in_the_last_socket_write_stops_before_the_reply(
    scene: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def play(core: Core) -> None:
        line, talk = await core.talk(core.pair())
        person = agree(core.store, core.store.add_person("Sara", "owner"))
        core.store.add_reminder(person.id, "Tee", time.time() - 1)
        book = delivery_for(core.store).book
        book.save_settings(person.id, DeliverySettings(quiet_mode="off"))
        book.take_due(time.time())
        (entry,) = book.open()
        permit = book.permit(entry, time.time, lambda: True)
        write = WebSocket.send_bytes

        async def writing(socket: WebSocket, data: bytes) -> None:
            if not line.sound:
                core.store.reset_voice(person.id)
            await write(socket, data)

        monkeypatch.setattr(WebSocket, "send_bytes", writing)
        monkeypatch.setattr(gateway, "_SPEECH_END_SECONDS", 60)
        before = len(line.sent)
        await talk.worker.queue_frames([AnnouncementStartFrame(1, permit=permit)])
        await talk.say(0.06)
        await talk.worker.queue_frames([AnnouncementEndFrame(1)])
        await talk.say(0.12)
        await until(lambda: len(line.sound) == 3)
        assert [
            "packet" if isinstance(item, bytes) else json.loads(item)["state"] for item in line.sent[before:]
        ] == ["start", "packet", "stop", "start", "packet", "packet"]

    scene(play)


def test_every_message_asks_whether_the_pairing_still_stands(scene: Callable[..., None]) -> None:
    async def play(core: Core) -> None:
        device = core.pair()
        line, talk = await core.talk(device)
        # Only the database knows, as if nobody had told the session.
        assert core.store.remove_device(device.id)
        assert await talk.transport.send_json({"type": "tts", "state": "start"}) is False
        assert await line.end() == sessions.NOT_PAIRED
        assert len(line.sent) == 1

    scene(play)


def test_nothing_is_heard_after_a_body_was_removed(scene: Callable[..., None]) -> None:
    async def play(core: Core) -> None:
        device = core.pair()
        line, talk = await core.talk(device)
        line.say(*packets(0.6))
        await until(lambda: talk.ears.samples > 0 and not line.waiting)
        await asyncio.sleep(0.05)  # The core waits for the next message again.
        assert core.store.remove_device(device.id)
        heard = talk.ears.samples
        line.say('{"type": "abort"}', '{"type": "listen", "state": "detect"}', *packets(0.6))
        assert await line.end() == sessions.NOT_PAIRED
        assert (talk.stopped, talk.woken) == (0, 0)
        # What the pipeline had taken before may still pass through it.
        assert talk.ears.samples - heard < gateway.INPUT_RATE * 0.2

    scene(play)


def test_a_body_that_is_removed_while_it_connects_never_gets_in(scene: Callable[..., None]) -> None:
    async def play(core: Core) -> None:
        device = core.pair()
        line = core.line(device)
        await until(lambda: line.accepted)
        await core.remove(device)
        line.say(HELLO)
        assert await line.end() == sessions.NOT_PAIRED
        assert not line.sent and not core.conversations

        # Also while the core's hello is on its way.
        device = core.pair()
        line = core.line(device)
        await until(lambda: line.accepted)
        line.taking.clear()
        line.say(HELLO)
        await until(lambda: bool(core.sessions._busy))
        await core.remove(device)
        line.taking.set()
        assert await line.end() == sessions.NOT_PAIRED
        assert not line.sent and not core.conversations

    scene(play)


def test_removing_a_body_ends_the_conversation_and_the_next_connection(scene: Callable[..., None]) -> None:
    """One connection talks, and the body's next one has not said hello yet. Both are open."""

    async def play(core: Core) -> None:
        device, other = core.pair(1), core.pair(2)
        talking, talk = await core.talk(device)
        neighbour, _ = await core.talk(other)
        greeting = core.line(device)
        await until(lambda: greeting.accepted)
        await talk.say(5)
        await until(lambda: len(talking.sound) >= 2)
        assert not talking.served.done() and not greeting.served.done()

        await core.remove(device)
        sent, heard = list(talking.sent), talk.ears.samples
        # Whatever comes from either now, and whatever was still to be sent, goes nowhere.
        greeting.say(HELLO, *packets(0.3))
        talking.say(*packets(0.6), '{"type": "abort"}')
        assert await talk.transport.send_json({"type": "tts", "state": "start"}) is False
        await talk.events({"emotion": "happy"})
        assert (await talking.end(), await greeting.end()) == (sessions.NOT_PAIRED, sessions.NOT_PAIRED)
        assert talking.sent == sent and not greeting.sent
        assert (talk.ears.samples, talk.stopped) == (heard, 0)
        assert len(core.conversations) == 2 and not neighbour.served.done()

    scene(play)


def test_removing_a_body_while_one_connection_takes_over_from_another(
    scene: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The newer one has said hello and waits for the older conversation to stop."""
    monkeypatch.setattr(sessions, "HANDOVER_SECONDS", 60.0)

    async def play(core: Core) -> None:
        core.stuck = asyncio.Event()
        device = core.pair()
        old, old_talk = await core.talk(device)
        new = core.line(device)
        new.say(HELLO)
        await until(lambda: old.code is not None)
        assert old.code == sessions.REPLACED and not new.served.done()

        await core.remove(device)
        # It does not wait for the older conversation any more, which still has not stopped.
        async with asyncio.timeout(sessions.HANDOVER_SECONDS / 2):
            assert await new.end() == sessions.NOT_PAIRED
        assert not old_talk.over
        assert await old_talk.transport.send_json({"type": "llm"}) is False
        assert not new.sent and len(old.sent) == 1 and len(core.conversations) == 1
        core.stuck.set()
        assert await old.end() == sessions.REPLACED

    scene(play)


def test_a_new_pairing_with_the_same_number_inherits_nothing(scene: Callable[..., None]) -> None:
    async def play(core: Core) -> None:
        core.stuck = asyncio.Event()
        old = core.pair(1)
        line, _ = await core.talk(old)
        await core.remove(old)
        give_numbers_again(core.store)
        new = core.pair(2)
        assert new.id == old.id
        assert not gateway.is_online(core.store, new)
        await until(lambda: line.code == sessions.NOT_PAIRED)

        # The new body connects while the old conversation still stops, and outlives its end.
        core.sessions.end_unpaired()
        connected = asyncio.create_task(core.talk(new))
        await until(lambda: new.id in core.sessions._talking)
        core.stuck.set()
        fresh, talk = await connected
        await line.end()
        assert gateway.is_online(core.store, new) and not gateway.is_online(core.store, old)
        await talk.say()
        await until(lambda: len(fresh.sound) >= 4)

    scene(play)


def test_a_body_does_not_wait_for_the_conversation_of_another_one_that_had_its_number(
    scene: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sessions, "HANDOVER_SECONDS", 60.0)

    async def play(core: Core) -> None:
        core.stuck = asyncio.Event()
        old = core.pair(1)
        await core.talk(old)
        await core.remove(old)
        give_numbers_again(core.store)
        new = core.pair(2)
        assert new.id == old.id
        await core.talk(new)
        assert len(core.sessions._busy) == 2 and gateway.is_online(core.store, new)

    scene(play)


def test_the_end_of_an_old_connection_does_not_touch_the_next_body(scene: Callable[..., None]) -> None:
    async def play(core: Core) -> None:
        old = core.pair(1)
        line, _ = await core.talk(old)
        assert core.store.remove_device(old.id)
        give_numbers_again(core.store)
        new = core.pair(2)
        assert new.id == old.id
        core.sessions.end_unpaired()
        await line.end()
        stored = core.store.device_by_id(new.id)
        assert stored is not None and stored.last_seen_at is None

    scene(play)


def test_the_same_body_paired_again_starts_afresh(scene: Callable[..., None]) -> None:
    async def play(core: Core) -> None:
        old = core.pair()
        line, _ = await core.talk(old)
        await core.remove(old)
        give_numbers_again(core.store)
        new = core.pair()
        assert (new.id, new.device_id) == (old.id, old.device_id) and new.token_hash != old.token_hash
        stale = core.line(old)
        assert await stale.end() == sessions.NOT_PAIRED and not stale.accepted
        _, talk = await core.talk(new)
        await line.end()
        assert not talk.over and gateway.is_online(core.store, new)

    scene(play)


def test_a_pairing_that_cannot_be_checked_ends_the_session(
    scene: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def play(core: Core) -> None:
        line, talk = await core.talk(core.pair())
        with monkeypatch.context() as patch:
            patch.setattr(core.store, "is_paired", unreadable)
            assert await talk.transport.send_json({"type": "llm"}) is False
            assert await line.end() == sessions.FAILED
        assert len(line.sent) == 1

    scene(play)


# Reconnecting -----------------------------------------------------------------


def test_the_newest_connection_of_a_body_wins(
    scene: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sessions, "CLOSE_SECONDS", 60.0)

    async def play(core: Core) -> None:
        device = core.pair()
        old, old_talk = await core.talk(device)
        # The Wi-Fi was gone: the core still holds the old connection, and nobody reads there.
        old.taking.clear()
        async with asyncio.timeout(sessions.CLOSE_SECONDS / 2):  # It does not wait for the old end.
            new, new_talk = await core.talk(device)
        assert old_talk.over  # One conversation at a time.
        assert await old_talk.transport.send_json({"type": "llm"}) is False
        old.taking.set()
        assert await old.end() == sessions.REPLACED
        assert len(old.sent) == 1

        # The late end of the old one leaves the new one alone.
        assert gateway.is_online(core.store, device)
        new.say(*packets(0.3))
        await new_talk.say()
        await until(lambda: new_talk.ears.samples > 0 and len(new.sound) >= 4)

    scene(play)


def test_an_older_attempt_that_speaks_up_late_does_not_replace_a_newer_one(
    scene: Callable[..., None],
) -> None:
    async def play(core: Core) -> None:
        device = core.pair()
        late = core.line(device)
        await until(lambda: late.accepted)
        line, _ = await core.talk(device)
        late.say(HELLO)
        assert await late.end() == sessions.REPLACED
        assert not late.sent
        assert not line.served.done() and gateway.is_online(core.store, device)

    scene(play)


def test_a_connection_that_is_replaced_before_it_was_accepted_learns_why(scene: Callable[..., None]) -> None:
    async def play(core: Core) -> None:
        device = core.pair()
        early = core.line(device)
        early.taking.clear()  # The answer to its handshake waits.
        await until(lambda: device.id in core.sessions._greeting)
        assert not early.accepted
        line, _ = await core.talk(device)
        early.taking.set()
        assert await early.end() == sessions.REPLACED
        assert early.accepted and not early.sent
        assert not line.served.done()

    scene(play)


def test_many_connections_at_once_leave_one(scene: Callable[..., None]) -> None:
    async def play(core: Core) -> None:
        device = core.pair()
        lines = [core.line(device) for _ in range(10)]
        for line in lines:
            line.say(HELLO)
        await until(lambda: sum(line.served.done() for line in lines) == 9 and len(core.conversations) == 1)
        assert not lines[-1].served.done()
        assert {line.code for line in lines[:-1]} == {sessions.REPLACED}
        assert len(core.sessions._busy) == 1

    scene(play)


def test_a_conversation_that_does_not_stop_holds_the_body_up_only_briefly(
    scene: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sessions, "HANDOVER_SECONDS", 0.2)

    async def play(core: Core) -> None:
        core.stuck = asyncio.Event()
        device = core.pair()
        old, _ = await core.talk(device)
        old.hang_up()
        new, _ = await core.talk(device)
        assert not old.served.done() and not new.served.done()
        assert len(core.sessions._busy) == 2  # The old one still counts.

    scene(play)


def test_a_restart_keeps_pairings_and_no_sessions(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(pipeline, "run_conversation", _converse)

    async def play() -> None:
        path = tmp_path / "synthetic.db"
        core = Core(path)
        kept, removed = core.pair(1), core.pair(2)
        line, _ = await core.talk(kept)
        line.hang_up()
        await line.end()
        assert core.store.remove_device(removed.id)
        core.store.close()

        again = Core(path)
        assert not gateway.is_online(again.store, kept)
        refused = again.line(removed)
        assert await refused.end() == sessions.NOT_PAIRED
        line, _ = await again.talk(kept)
        assert gateway.is_online(again.store, kept)
        # The core stops: the database is closed while the connection still ends.
        again.store.close()
        line.hang_up()
        await line.end()

    asyncio.run(play())


# Limits -----------------------------------------------------------------------


def test_only_so_many_conversations_run_at_once(
    scene: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sessions, "MAX_CONVERSATIONS", 1)

    async def play(core: Core, other: Core) -> None:
        one, two = core.pair(1), core.pair(2)
        line, _ = await core.talk(one)
        refused = core.line(two)
        refused.say(HELLO)
        assert await refused.end() == sessions.BUSY
        assert refused.accepted and not refused.sent
        await other.talk(other.pair())  # Another instance has its own limit.

        line.hang_up()
        await line.end()
        await core.talk(two)

    scene(play, cores=2)


def test_a_body_must_say_hello_in_time(scene: Callable[..., None], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gateway, "_HELLO_TIMEOUT_SECONDS", 0.05)

    async def play(core: Core) -> None:
        line = core.line(core.pair())
        assert await line.end() == sessions.NOT_ALLOWED
        assert not line.sent and not core.conversations

    scene(play)


@pytest.mark.parametrize(
    ("message", "code"),
    [
        (b"\0" * 20, sessions.NOT_ALLOWED),
        ("", sessions.NOT_ALLOWED),
        ("[]", sessions.NOT_ALLOWED),
        ('{"type": "listen"}', sessions.NOT_ALLOWED),
        ("[" * 10_000, sessions.NOT_ALLOWED),
        (" " * (sessions.MAX_TEXT_CHARACTERS + 1), sessions.TOO_BIG),
    ],
)
def test_anything_else_than_a_hello_ends_the_connection(
    scene: Callable[..., None], message: str | bytes, code: int
) -> None:
    async def play(core: Core) -> None:
        line = core.line(core.pair())
        line.say(message)
        assert await line.end() == code
        assert not line.sent and not core.conversations

    scene(play)


@pytest.mark.parametrize(
    "message", [b"\0" * (sessions.MAX_AUDIO_BYTES + 1), "x" * (sessions.MAX_TEXT_CHARACTERS + 1)]
)
def test_a_message_that_is_too_big_ends_the_session(scene: Callable[..., None], message: str | bytes) -> None:
    async def play(core: Core) -> None:
        line, talk = await core.talk(core.pair())
        line.say(message)
        assert await line.end() == sessions.TOO_BIG
        assert talk.over

    scene(play)


def test_broken_messages_are_skipped(scene: Callable[..., None]) -> None:
    async def play(core: Core) -> None:
        line, talk = await core.talk(core.pair())
        line.say(b"", b"\0", b"\xff" * 400, "", "{", "[]", "null", '{"type": 1}', "[" * 10_000)
        line.say(*packets(0.6))
        await until(lambda: talk.ears.loudest > LOUD / 2)
        assert not line.served.done()

    scene(play)


def test_sound_that_nobody_works_through_does_not_pile_up(
    scene: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gateway, "MAX_BACKLOG_SECONDS", 3.0)

    async def play(core: Core) -> None:
        line, talk = await core.talk(core.pair())
        # Much more than the limit is fine as long as the conversation keeps up.
        second = packets(1, QUIET)
        for number in range(1, 9):
            line.say(*second)
            await until(lambda number=number: talk.ears.samples > (number * 0.96 - 0.1) * 16_000)  # type: ignore[misc]
        assert not line.served.done()

        talk.ears.free.clear()
        for _ in range(6):
            line.say(*second)
        await until(lambda: line.code == sessions.NOT_ALLOWED)
        talk.ears.free.set()
        await line.end()

    scene(play)


def test_a_body_that_takes_nothing_is_given_up(
    scene: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sessions, "SEND_SECONDS", 0.1)
    monkeypatch.setattr(sessions, "CLOSE_SECONDS", 0.1)

    async def play(core: Core) -> None:
        device = core.pair()
        line, talk = await core.talk(device)
        line.taking.clear()
        await talk.say()
        # It never takes the closing message either, and still everything is released.
        await line.end()
        assert talk.over and line.code is None
        assert len(line.sent) == 1
        assert not gateway.is_online(core.store, device)

    scene(play)


def test_a_conversation_that_fails_frees_its_place(
    scene: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def play(core: Core) -> None:
        device = core.pair()

        async def fails(_transport: Any, _voice: Any, **_options: Any) -> None:
            raise RuntimeError("synthetic")

        with monkeypatch.context() as patch:
            patch.setattr(pipeline, "run_conversation", fails)
            line = core.line(device)
            line.say(HELLO)
            assert await line.end() == sessions.FAILED
        assert not core.sessions._busy
        await core.talk(device)

    scene(play)


@pytest.mark.parametrize("voiceless", [False, True])
def test_a_body_whose_pairing_cannot_be_looked_up_is_not_refused(
    scene: Callable[..., None], monkeypatch: pytest.MonkeyPatch, voiceless: bool
) -> None:
    """A refused handshake would tell it that its pairing is gone."""

    async def play(core: Core) -> None:
        device = core.pair()
        with monkeypatch.context() as patch:
            patch.setattr(core.store, "device_by_token", unreadable)
            if voiceless:
                patch.setitem(globals(), "_voice", lambda _core: None)
            line = core.line(device)
            line.say(HELLO)
            assert await line.end() == sessions.FAILED
        assert line.accepted and not line.sent and not core.conversations
        assert not core.sessions._greeting
        await core.talk(device)

    scene(play)


def test_a_core_that_cannot_note_the_connection_says_that_it_failed(
    scene: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def play(core: Core) -> None:
        device = core.pair()
        with monkeypatch.context() as patch:
            patch.setattr(core.store, "touch_device", unreadable)
            line = core.line(device)
            line.say(HELLO)
            with pytest.raises(sqlite3.OperationalError):
                await line.end()
        assert line.code == sessions.FAILED and not core.conversations
        assert not core.sessions._busy and not core.sessions._talking
        core.lines.clear()
        await core.talk(device)

    scene(play)


def test_a_connection_the_server_cancels_is_released(scene: Callable[..., None]) -> None:
    async def play(core: Core) -> None:
        line, talk = await core.talk(core.pair())
        line.served.cancel()
        await asyncio.wait({line.served}, timeout=10)
        assert line.served.cancelled() and talk.over
        assert not core.sessions._busy and not core.sessions._talking
        core.lines.clear()

    scene(play)


@pytest.mark.parametrize("client", ["", "client-after-erasing"])
def test_pairing_a_body_again_ends_its_earlier_connection(scene: Callable[..., None], client: str) -> None:
    async def play(core: Core) -> None:
        old, other = core.pair(1), core.pair(2)
        line, talk = await core.talk(old)
        neighbour, _ = await core.talk(other)
        core.store.request_pairing(old.device_id, client or old.client_id, "box", "999999", 1e12, "0" * 64)
        core.sessions.end_unpaired()
        assert core.sessions.online(old) and not line.served.done()  # Asking alone ends nothing.
        new = core.pair(1, client)
        assert new.id == old.id and new.token_hash != old.token_hash
        assert await line.end() == sessions.NOT_PAIRED and talk.over
        assert await core.line(old).end() == sessions.NOT_PAIRED
        assert not neighbour.served.done()
        await core.talk(new)

    scene(play)


def test_what_a_body_says_at_its_start_is_limited() -> None:
    store = Store(":memory:")
    client = local_client(create_app(store=store))
    body = {"Device-Id": "02:00:00:00:00:01", "Client-Id": "client-1", "Pairing-Secret": "5a" * 32}
    assert client.post("/xiaozhi/ota/", content=b" " * 40_000, headers=body).status_code == 413
    for name in ("Device-Id", "Client-Id"):
        assert client.post("/xiaozhi/ota/", headers={**body, name: "a" * 65}).status_code == 400
    assert not store.waiting_bodies()
    for content in (b"", b"[]", b"\xff", b"[" * 10_000, b'{"application": 1, "board": []}'):
        assert "activation" in client.post("/xiaozhi/ota/", content=content, headers=body).json()
    client.post("/xiaozhi/ota/", json={"board": {"name": "b" * 5000}}, headers={**body, "Client-Id": "c"})
    assert max(len(each.board) for each in store.waiting_bodies()) == 64


def test_a_start_that_is_never_finished_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gateway, "_BOOT_SECONDS", 0.05)

    async def play() -> None:
        core = Core()

        async def endless() -> AsyncIterator[bytes]:
            yield b"{"
            await asyncio.sleep(5)

        network = httpx.ASGITransport(create_app(store=core.store), client=LOCAL_ADDRESS)
        async with httpx.AsyncClient(transport=network, base_url=LOCAL_URL) as client:
            headers = {"Device-Id": "02:00:00:00:00:01", "Client-Id": "client-1", "Pairing-Secret": "5a" * 32}
            async with asyncio.timeout(3):
                reply = await client.post("/xiaozhi/ota/", content=endless(), headers=headers)
        assert reply.status_code == 408
        assert not core.store.waiting_bodies()

    asyncio.run(play())


# The real conversation ----------------------------------------------------------


class Voice(TTSService):
    """Stands in for the voice model: two seconds of a tone for every text."""

    def __init__(self) -> None:
        super().__init__(
            push_start_frame=True,
            push_stop_frames=True,
            sample_rate=gateway.OUTPUT_RATE,
            settings=TTSSettings(model=None, voice="synthetic", language=None),
        )

    async def run_tts(self, text: str, context_id: str) -> Any:
        for _ in range(20):
            yield TTSAudioRawFrame(
                np.full(2400, LOUD, dtype=np.int16).tobytes(), gateway.OUTPUT_RATE, 1, context_id=context_id
            )


class NoVoiceActivity(VADAnalyzer):
    def num_frames_required(self) -> int:
        return 512

    def voice_confidence(self, buffer: bytes) -> float:
        return 0.0


class Passing(FrameProcessor):
    """Stands in for a model that has nothing to say."""

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)


class Listening(Passing):
    """Stands in for speech recognition: a test says what was understood."""

    async def understood(self, text: str) -> None:
        sentence = {"role": "user", "content": text}
        await self.push_frame(LLMMessagesAppendFrame([sentence], run_llm=True))  # type: ignore[list-item]


class Answering(Passing):
    """Stands in for the language model. It notes what it was given and says ``home.reply``."""

    def __init__(self, home: "Home") -> None:
        super().__init__()
        self._home = home

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        if isinstance(frame, LLMContextFrame):
            await FrameProcessor.process_frame(self, frame, direction)
            self._home.asked.append(str(frame.context.get_messages()))
            await self._home.pause("answer")
            await self.push_frame(LLMFullResponseStartFrame())
            if self._home.reply:
                await self.push_frame(LLMTextFrame(self._home.reply))
            await self.push_frame(LLMFullResponseEndFrame())
            return
        await super().process_frame(frame, direction)


class Registry(ToolRegistry):
    """The real one, which also keeps what became of each call."""

    def __init__(self) -> None:
        super().__init__()
        self.outcomes: list[str] = []

    async def call(self, name: str, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        result = await super().call(name, arguments, context)
        self.outcomes.append(result.outcome)
        return result


class Home(Core):
    """An instance with the real conversation, the real tools and one light.

    Whoever speaks wants the light switched. ``wait_at`` names the moment on the way there at
    which the instance waits until the test sets ``go``.
    """

    # Those of the running test.
    made: ClassVar[list["Home"]] = []

    def __init__(self, wait_at: str = "", tool: str = "switch_light") -> None:
        super().__init__()
        Home.made.append(self)
        self.model = f"synthetic-{len(Home.made)}"
        self.wait_at, self.tool = wait_at, tool
        self.arguments: dict[str, Any] = {}
        # What reached the models: the sentences to decide about, and the contexts to answer.
        self.decided = 0
        self.asked: list[str] = []
        self.reply = ""
        # Called when a sentence is decided about, in the thread of the decision.
        self.deciding: Callable[[], None] = lambda: None
        # The decision and the second look run in threads.
        self.reached, self.go = threading.Event(), threading.Event()
        self.switched = 0
        self.pairings: list[str] = []
        self.ears: list[Listening] = []
        self.registry = Registry()
        self.registry.guard = self
        register_timer_tools(self.registry)
        register_memory_tools(self.registry)
        if tool and self.registry.get(tool) is None:
            self.registry.register(
                Tool(tool, "Switches the light.", {"type": "object"}, self.switch, "everyone", consent=True)
            )
        self.scheduler = ReminderScheduler(self.store)
        self.voice = SimpleNamespace(
            config=VoiceConfig(require_wake_phrase=False),
            store=self.store,
            scheduler=self.scheduler,
            recognizer=None,
            router=None,
            registry=self.registry,
            device=lambda: SimpleNamespace(id=1, name="synthetic", base_url="local", model=self.model),
            stt=self.listen,
            llm=lambda _device, _outside: Answering(self),
            tts=lambda _honest, _announcements: Voice(),
        )

    def listen(self) -> Listening:
        self.ears.append(Listening())
        return self.ears[-1]

    def hold(self, moment: str) -> None:
        if moment == self.wait_at:
            self.reached.set()
            assert self.go.wait(20)

    async def pause(self, moment: str) -> None:
        if moment == self.wait_at:
            self.reached.set()
            await until(self.go.is_set, 20)

    async def check(self, _tool: Tool, _arguments: dict[str, Any], _context: ToolContext) -> None:
        """The guard: reading the devices takes a moment. It has nothing against the call."""
        await self.pause("guard")

    async def approve_routine(self, _shown: Any, _approver: Any) -> None:
        raise AssertionError("not used")

    async def switch(self, context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        # As an integration does it: connecting takes a moment, then it asks once more.
        await self.pause("connecting")
        assert context.still_stands is not None
        if (stopped := context.still_stands()) is not None:
            return stopped
        self.switched += 1
        self.pairings.append(context.pairing)
        await self.pause("switched")
        return ToolResult("Das Licht ist an.", outcome="done")

    async def meet(self, device: Device, bodies: int = 1) -> Line:
        """A body connects and is in the real conversation, as one of ``bodies``."""
        before, router = len(self.ears), delivery_for(self.store).router
        line = self.line(device)
        line.say(HELLO)
        await until(lambda: len(self.ears) > before and len(router._speakers) == bodies)
        return line

    async def ask(self, text: str = "Mach das Licht an.") -> None:
        await self.ears[-1].understood(text)


@pytest.fixture
def homes(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., Home]]:
    """Instances with the whole ``run_conversation`` and stand-ins only for the models."""
    monkeypatch.setenv("PEBBO_QUIET_HOURS", "12:00-12:00")  # None, also when the test runs at night.
    monkeypatch.setattr(pipeline, "SileroVADAnalyzer", lambda **_options: NoVoiceActivity())
    monkeypatch.setattr(pipeline, "LocalSmartTurnAnalyzerV3", lambda: None)
    monkeypatch.setattr(pipeline, "TranscriptTurnStopStrategy", lambda **_options: _silent_strategy())
    made: dict[str, Home] = {}

    def decide(_url: str, model: str, *_rest: Any, **_options: Any) -> list[tuple[str, dict[str, Any]]]:
        home = made[model]
        home.decided += 1
        home.deciding()
        home.hold("decision")
        return [(home.tool, home.arguments)] if home.tool else []

    def agree(_url: str, model: str, *_rest: Any, **_options: Any) -> str:
        made[model].hold("second look")
        return "given"

    monkeypatch.setattr(assistant, "choose_actions", decide)
    monkeypatch.setattr(assistant, "check_consent", agree)

    def make(wait_at: str = "", tool: str = "switch_light") -> Home:
        home = Home(wait_at, tool)
        made[home.model] = home
        return home

    yield make
    for home in made.values():
        home.go.set()
    Home.made.clear()


def finish(play: Callable[[], Awaitable[None]]) -> None:
    """Run a test with real conversations. One that failed hangs up, so that they stop."""

    async def main() -> None:
        try:
            await play()
        except BaseException:
            for home in Home.made:
                home.go.set()
                for line in home.lines:
                    line.taking.set()
                    line.hang_up()
                    with contextlib.suppress(Exception):
                        await line.end()
            raise

    asyncio.run(main())


async def leave(home: Home) -> None:
    """End what a test left open, and check that nothing is left behind."""
    home.go.set()
    for line in home.lines:
        line.taking.set()
        line.hang_up()
        await line.end()
    await until(lambda: not home.sessions._busy)
    assert not home.scheduler._speakers and not delivery_for(home.store).router._speakers
    home.store.close()


async def noted_actions(home: Home) -> list[str]:
    """Let the instance go on. Returns what it logs until the sentence is dealt with."""
    notes: list[str] = []
    sink = logger.add(lambda message: notes.append(message.record["message"]), level="INFO")
    try:
        home.go.set()
        await until(lambda: any(note.startswith("Actions:") for note in notes))
    finally:
        logger.remove(sink)
    return notes


async def end(home: Home, device: Device, line: Line, ending: str, bodies: int = 1) -> Line | None:
    """End the session of ``line``. Returns the body's newer connection, if it has one."""
    newer = None
    if ending == "removed":
        await home.remove(device)
    elif ending == "replaced":
        newer = await home.meet(device, bodies)
    elif ending == "hung up":
        line.hang_up()
        await until(lambda: not home.sessions.online(device))
    elif ending == "noticed by nobody":
        assert home.store.remove_device(device.id)
    elif ending == "unreadable":
        home.store.is_paired = unreadable  # type: ignore[assignment, method-assign]
    return newer


MOMENTS = ["decision", "second look", "guard", "connecting"]


@pytest.mark.parametrize("moment", MOMENTS)
@pytest.mark.parametrize("ending", ["removed", "replaced", "noticed by nobody", "unreadable"])
def test_nothing_is_done_for_a_session_that_ended(
    homes: Callable[..., Home], moment: str, ending: str
) -> None:
    async def play() -> None:
        home = homes(moment)
        device = home.pair()
        line = await home.meet(device)
        await home.ask()
        await until(home.reached.is_set)

        newer = await end(home, device, line, ending)
        sent = list(line.sent)
        assert not home.registry.outcomes
        home.go.set()
        await until(lambda: bool(home.registry.outcomes))

        assert home.registry.outcomes == ["revoked"] and home.switched == 0
        code = {"replaced": sessions.REPLACED, "unreadable": sessions.FAILED}.get(ending, sessions.NOT_PAIRED)
        assert await line.end() == code
        await asyncio.sleep(0.05)
        assert line.sent == sent
        if newer is not None:
            # The body hears nothing of it in its new connection either, and can ask again.
            assert not newer.sound
            await home.ask()
            await until(lambda: len(newer.sound) > 4)
            assert home.registry.outcomes == ["revoked", "done"] and home.switched == 1
        await leave(home)

    finish(play)


@pytest.mark.parametrize("moment", MOMENTS)
def test_what_was_asked_for_is_done_and_said_while_the_session_stands(
    homes: Callable[..., Home], moment: str
) -> None:
    async def play() -> None:
        home, other = homes(moment), homes(moment)
        device, elsewhere = home.pair(), other.pair()
        assert device.id == elsewhere.id
        line, gone = await home.meet(device), await other.meet(elsewhere)
        for each in (home, other):
            await each.ask()
            await until(each.reached.is_set)
        # The same number in another instance is another body.
        await other.remove(elsewhere)
        home.go.set()
        other.go.set()
        await until(lambda: len(line.sound) > 4 and bool(other.registry.outcomes))
        assert (home.registry.outcomes, home.switched) == (["done"], 1)
        assert home.pairings == [device.token_hash]
        assert (other.registry.outcomes, other.switched) == (["revoked"], 0)
        assert not gone.sound
        assert home.asked and "Mach das Licht an." in home.asked[0]
        await leave(home)
        await leave(other)

    finish(play)


@pytest.mark.parametrize("tool", ["switch_light", "confirm_routine"])
@pytest.mark.parametrize("ending", ["removed", "replaced"])
def test_what_was_done_already_stays_noted_as_done_and_is_not_said(
    homes: Callable[..., Home], tool: str, ending: str
) -> None:
    async def play() -> None:
        home = homes("switched", tool)
        device = home.pair()
        line = await home.meet(device)
        await home.ask()
        await until(home.reached.is_set)
        newer = await home.meet(device) if ending == "replaced" else None
        if newer is None:
            await home.remove(device)
        assert await line.end() in (sessions.NOT_PAIRED, sessions.REPLACED)
        sent = list(line.sent)

        assert f"Actions: {tool} (done)" in await noted_actions(home)
        assert home.registry.outcomes == ["done"] and home.switched == 1
        await asyncio.sleep(0.05)
        assert line.sent == sent and (newer is None or not newer.sound)
        await leave(home)

    finish(play)


def test_a_sentence_from_before_the_removal_is_not_taken_up_after_it(homes: Callable[..., Home]) -> None:
    async def play() -> None:
        home = homes()
        device = home.pair()
        line = await home.meet(device)
        assert home.store.remove_device(device.id)  # Nobody told the session.
        await home.ask()
        assert await line.end() == sessions.NOT_PAIRED
        await asyncio.sleep(0.05)
        # Neither model gets the sentence, and so none of what Pebbo knows either.
        assert not home.asked and home.decided == 0
        assert not home.registry.outcomes and home.switched == 0
        await leave(home)

    finish(play)


@pytest.mark.parametrize("moment", ["after the hello", "while it is set up", "before the answer", "never"])
def test_a_body_that_is_removed_before_the_first_answer_hears_none(
    homes: Callable[..., Home], monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    async def play() -> None:
        home = homes("answer", tool="")
        home.reply = "Guten Morgen."
        device = home.pair()

        def removing(step: Callable[..., Any]) -> Callable[..., Any]:
            def first(*arguments: Any) -> Any:
                home.store.remove_device(device.id)
                return step(*arguments)

            return first

        if moment == "after the hello":
            monkeypatch.setattr(home.store, "touch_device", removing(home.store.touch_device))
        elif moment == "while it is set up":
            home.voice.stt = removing(home.voice.stt)
        if moment in ("before the answer", "never"):
            line = await home.meet(device)
            await home.ask()
            await until(home.reached.is_set)
            assert not line.sound
            if moment == "before the answer":
                await home.remove(device)
            home.go.set()
        else:
            line = home.line(device)
            line.say(HELLO)

        if moment == "never":
            await until(lambda: len(line.sound) > 4)
        else:
            assert await line.end() == sessions.NOT_PAIRED
            await asyncio.sleep(0.05)
            assert line.messages[0]["type"] == "hello" and not line.sound
            assert len(home.ears) == (0 if moment == "after the hello" else 1)
            assert len(home.asked) == (1 if moment == "before the answer" else 0)
        await leave(home)

    finish(play)


# Timers of a connection (decision 146) -------------------------------------------


class Clocks:
    """The timers of each conversation, by a clock a test can move on, and what they said."""

    def __init__(self) -> None:
        # The clock of the pause after a stop word. It runs until a test stops it.
        self.pause = Clock()
        self.passed = 0.0
        self.timers: list[LocalTimers] = []
        self.stops: list[TimerStop] = []
        self.floors: list[Floor] = []
        self.told: list[list[tuple[str, Said]]] = []

    def made(self, announce: Announcer, **options: Any) -> LocalTimers:
        told: list[tuple[str, Said]] = []

        async def noted(text: str, allowed: Allowed) -> Said:
            said = await announce(text, allowed)
            told.append((text, said))
            return said

        self.told.append(told)
        self.timers.append(LocalTimers(noted, **options, now=lambda: time.monotonic() + self.passed))
        return self.timers[-1]

    def stop(self, *arguments: Any, **options: Any) -> TimerStop:
        self.floors.append(options["floor"])
        self.stops.append(TimerStop(*arguments, **options))
        return self.stops[-1]

    def hears(self, text: str) -> bool:
        """A stop word is understood in the first conversation. Whether it also meant a timer."""
        meant = self.stops[0].heard(text)
        self.floors[0].transcribed(last=True)
        return meant

    def lengths(self, number: int) -> list[int]:
        return [seconds for seconds, _left in self.timers[number].status()]


@pytest.fixture
def clocks(monkeypatch: pytest.MonkeyPatch) -> Clocks:
    made = Clocks()
    monkeypatch.setattr(pipeline, "LocalTimers", made.made)
    monkeypatch.setattr(pipeline, "TimerStop", made.stop)
    made.pause.rules(monkeypatch)
    return made


FIVE_MINUTES = {"minutes": 5}


async def set_a_timer(home: Home, line: Line, clocks: Clocks) -> None:
    """Ask for five minutes at the body that connected last, and hear Pebbo out."""
    home.arguments = FIVE_MINUTES
    await home.ask()
    await until(lambda: clocks.lengths(-1) == [300])
    await until(lambda: {"type": "tts", "state": "stop"} in line.messages)


@pytest.mark.parametrize("ending", ["removed", "replaced", "hung up"])
def test_a_running_timer_ends_with_its_connection_and_leaves_the_others_alone(
    homes: Callable[..., Home], clocks: Clocks, ending: str
) -> None:
    async def play() -> None:
        home = homes(tool="start_timer")
        device, other = home.pair(1), home.pair(2)
        line = await home.meet(device)
        await set_a_timer(home, line, clocks)
        neighbour = await home.meet(other, 2)
        await set_a_timer(home, neighbour, clocks)

        newer = await end(home, device, line, ending, 2)
        await line.end()
        await until(lambda: clocks.timers[0].closed)
        sent, heard = list(line.sent), len(neighbour.sound)
        clocks.passed = 300
        # The other body says the end of its own timer, once.
        await until(lambda: bool(clocks.told[1]))
        assert [said for _text, said in clocks.told[1]] == ["played"] and len(neighbour.sound) > heard
        assert clocks.told[0] == [] and clocks.lengths(0) == [] and line.sent == sent
        if newer is not None:
            # The next connection of the body knows of no timer and says nothing about one.
            assert not clocks.timers[2].running and clocks.told[2] == [] and not newer.sound
        await leave(home)

    finish(play)


@pytest.mark.parametrize("ending", ["removed", "replaced"])
def test_the_end_of_a_timer_that_is_being_said_stops_with_the_connection(
    homes: Callable[..., Home], clocks: Clocks, ending: str
) -> None:
    async def play() -> None:
        home = homes(tool="start_timer")
        device = home.pair()
        line = await home.meet(device)
        await set_a_timer(home, line, clocks)
        heard = len(line.sound)
        clocks.passed = 300
        await until(lambda: len(line.sound) > heard + 3)

        newer = await end(home, device, line, ending)
        sent = list(line.sent)
        await line.end()
        await until(lambda: clocks.timers[0].closed)
        await asyncio.sleep(0.6)  # Longer than the timers rest between two looks at the clock.
        assert line.sent == sent and "played" not in [said for _text, said in clocks.told[0]]
        assert newer is None or (not newer.sound and clocks.told[1] == [])
        await leave(home)

    finish(play)


@pytest.mark.parametrize("ending", ["removed", "replaced", "noticed by nobody"])
def test_a_timer_asked_for_before_the_end_of_the_session_is_not_started(
    homes: Callable[..., Home], clocks: Clocks, ending: str
) -> None:
    async def play() -> None:
        home = homes("decision", "start_timer")
        home.arguments = FIVE_MINUTES
        device = home.pair()
        line = await home.meet(device)
        await home.ask()
        await until(home.reached.is_set)
        newer = await end(home, device, line, ending)
        home.go.set()
        await until(lambda: bool(home.registry.outcomes))
        assert home.registry.outcomes == ["revoked"]
        assert [timers.newest for timers in clocks.timers] == [0] * len(clocks.timers)
        await line.end()
        assert not line.sound and (newer is None or not newer.sound)
        await leave(home)

    finish(play)


@pytest.mark.parametrize("ending", ["removed", "replaced", "noticed by nobody", "never"])
def test_a_stop_word_for_a_timer_does_nothing_once_the_session_ended(
    homes: Callable[..., Home], clocks: Clocks, ending: str
) -> None:
    async def play() -> None:
        home = homes(tool="start_timer")
        device = home.pair()
        line = await home.meet(device)
        await set_a_timer(home, line, clocks)
        # Pebbo waits whether the person goes on, and the session ends in that pause.
        clocks.pause.stop()
        assert clocks.hears("Stopp den Timer")
        await asyncio.sleep(0)  # The wait has begun.
        newer = await end(home, device, line, ending)
        if ending in ("removed", "replaced"):
            await line.end()  # The conversation has stopped, and with it the wait.
        assert home.registry.outcomes == ["started"]
        sent = list(line.sent)
        await clocks.pause.advance(timer_stop.GO_ON_SECONDS)
        await asyncio.wait_for(clocks.stops[0].settled(), 10)
        if ending == "never":
            assert home.registry.outcomes == ["started", "cancelled"] and clocks.lengths(0) == []
            assert [said for _text, said in clocks.told[0]][-1] == "played"
        else:
            assert await line.end() == (sessions.REPLACED if ending == "replaced" else sessions.NOT_PAIRED)
            asked = ["revoked"] if ending == "noticed by nobody" else []
            assert home.registry.outcomes == ["started", *asked]
            assert clocks.told[0] == [] and line.sent == sent
            assert newer is None or (not newer.sound and clocks.told[1] == [])
        await leave(home)

    finish(play)


# What a session asks for beyond a light ------------------------------------------


def hear(monkeypatch: pytest.MonkeyPatch, home: Home, person: Person | None) -> None:
    """Every sentence at the bodies is surely spoken by ``person``, or by a voice nobody knows."""

    class Heard(ConversationState):
        def begin_turn(self, message: dict[str, Any]) -> SpokenTurn:
            turn = super().begin_turn(message)
            if not turn.voices:
                heard = HeardVoice(1, fresh=True, done=True)
                if person is not None:
                    self.person, heard.own_person_id = person, person.id
                else:
                    heard.unknown_print = np.ones(8, dtype=np.float32)
                    heard.people_revision = self.store.voice_snapshot()[0]
                turn.voices.append(heard)
            return turn

    monkeypatch.setattr(pipeline, "ConversationState", Heard)


ENDINGS = ["removed", "replaced", "hung up", "noticed by nobody", "never"]


@pytest.mark.parametrize("moment", ["decision", "guard"])
@pytest.mark.parametrize("ending", ENDINGS)
@pytest.mark.parametrize("asked", ["a corrected fact", "an introduction"])
def test_what_is_kept_about_people_changes_only_while_the_session_stands(
    homes: Callable[..., Home], monkeypatch: pytest.MonkeyPatch, asked: str, ending: str, moment: str
) -> None:
    async def play() -> None:
        corrects = asked == "a corrected fact"
        home = homes(moment, "remember" if corrects else "introduce")
        store, device = home.store, home.pair()
        sara = store.add_person("Sara", "adult")
        store.add_memory(sara.id, "fact", "Mag Quittentee mit Honig")
        hear(monkeypatch, home, sara if corrects else None)
        if corrects:
            home.arguments = {
                "text": "Mag Quittentee ohne Honig",
                "replaces": "Mag Quittentee mit Honig",
                "explicit": True,
            }
        else:
            home.arguments = {"name": "Tom"}
        line = await home.meet(device)
        await home.ask(
            "Ich mag Quittentee ohne Honig."
            if corrects
            else "Ich bin Tom, du darfst dir meine Stimme merken."
        )
        await until(home.reached.is_set)
        await end(home, device, line, ending)
        home.go.set()
        await until(lambda: bool(home.registry.outcomes))

        facts = [memory.text for memory in store.facts(sara.id)]
        if ending == "never":
            assert home.registry.outcomes == ["stored" if corrects else "claimed"]
            assert facts == [f"Mag Quittentee {'ohne' if corrects else 'mit'} Honig"]
            assert len(store.voice_claims()) == (0 if corrects else 1)
        else:
            assert home.registry.outcomes == ["revoked"]
            assert facts == ["Mag Quittentee mit Honig"] and not store.voice_claims()
        await leave(home)

    finish(play)


@pytest.mark.parametrize("ending", ENDINGS)
def test_a_routine_needs_the_session_for_its_yes_and_no_session_to_run(
    homes: Callable[..., Home], monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    async def play() -> None:
        home = homes(tool="switch_light")
        register_routine_tools(home.registry)
        device = home.pair()
        sara = home.store.add_person("Sara", "adult")
        hear(monkeypatch, home, sara)
        book, routines = routine_book(home.store), RoutineScheduler(home.store, home.registry)
        line = await home.meet(device)
        home.tool = "teach_routine"
        home.arguments = {
            "name": "Morgenlicht",
            "trigger": {"type": "time", "at": "06:30"},
            "actions": [{"type": "tool", "tool": "switch_light", "arguments": {}, "spoken": "Licht an"}],
        }
        await home.ask("Mach jeden Morgen um halb sieben das Licht an.")
        await until(lambda: [routine.status for routine in book.routines()] == ["draft"])
        # Pebbo reads it out and asks. A yes counts once that was heard.
        await until(lambda: {"type": "tts", "state": "stop"} in line.messages)

        home.tool, home.arguments, home.wait_at = "confirm_routine", {}, "decision"
        await home.ask("Ja, speichere sie.")
        await until(home.reached.is_set)
        [speaker] = home.scheduler._speakers
        await end(home, device, line, ending)
        outcome = {"never": "active", "noticed by nobody": "revoked"}.get(ending, "cut off")
        if outcome == "cut off":
            # The session ends at once, its conversation a moment later. Until then the yes would be
            # refused as revoked, as when nobody notices the end.
            await until(lambda: speaker not in home.scheduler._speakers)
        assert f"Actions: confirm_routine ({outcome})" in await noted_actions(home)
        [routine] = book.routines()
        assert routine.status == ("active" if ending == "never" else "draft")

        # Its time comes when the body it was taught at is gone.
        home.store.remove_device(device.id)
        assert await line.end() is not None or ending == "hung up"
        morning = clock.now().replace(hour=6, minute=30, second=0, microsecond=0) + timedelta(days=1)
        await routines.tick(morning - timedelta(minutes=1))
        runs = await routines.tick(morning)
        assert [run.result for run in runs] == (["done"] if ending == "never" else [])
        assert home.switched == (1 if ending == "never" else 0)
        await leave(home)

    finish(play)


# What a conversation says about people -------------------------------------------------


class Comparing(SpeakerRecognizer):
    """The real one with a stand-in for the voice model, to which everyone sounds like Sara.

    The instance waits at the moment "comparing", in the thread of the comparison.
    """

    def __init__(self, home: Home) -> None:
        self._store, self._home = home.store, home
        self.compared = 0

    def embed(self, samples: np.ndarray) -> np.ndarray:
        self.compared += 1
        self._home.hold("comparing")
        return SARAS_VOICE


SARAS_VOICE: np.ndarray = np.eye(8, dtype=np.float32)[0]


class Known:
    """Sara, whose voice an instance knows, and all it can note about her when she speaks."""

    def __init__(self, home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home, self.store = home, home.store
        person = self.store.add_person("Sara", "adult")
        known_by_voice(self.store, person, SARAS_VOICE)
        self.voice = home.voice.recognizer = Comparing(home)
        self.routines = RoutineScheduler(self.store, home.registry)
        routine_book(self.store).add(
            person.id,
            "Ankunft",
            "",
            {"type": "arrive", "who": "anyone"},
            [],
            [{"type": "tool", "tool": "switch_light", "arguments": {}}],
            cooldown_minutes=0,
            daily_limit=5,
            status="active",
        )
        self.id = person.id
        # The state of each conversation, oldest first.
        self.states: list[ConversationState] = []

        def state(*arguments: Any, **options: Any) -> ConversationState:
            self.states.append(ConversationState(*arguments, **options))
            return self.states[-1]

        monkeypatch.setattr(pipeline, "ConversationState", state)

    def speaks(self) -> None:
        """She said something for three seconds, in the first conversation."""
        state = self.states[0]
        state.identify_in_background(np.ones(3 * 16_000, dtype=np.float32), ticket=state.speech_began())

    async def noted(self) -> tuple[str, str, int, int]:
        """Where she is, whether she is there, from how many samples her voice is known, and how
        many routines started because she came."""
        await self.states[0].settled(10)
        person = self.store.person(self.id)
        assert person is not None
        place = delivery_for(self.store).whereabouts.assess(self.id, epoch=person.voice_epoch).place
        samples = self.store.voiceprints()[self.id][1]
        return place, presence_for(self.store).status(self.id), samples, len(await self.routines.tick())


NOTHING_NOTED = ("unknown", "unknown", 1, 0)
ALL_NOTED = ("near", "near", 2, 1)


@pytest.mark.parametrize("goodbye", [False, True])
@pytest.mark.parametrize("ending", [*ENDINGS, "hung up and removed"])
def test_a_voice_that_is_still_compared_when_the_session_ends(
    homes: Callable[..., Home], monkeypatch: pytest.MonkeyPatch, ending: str, goodbye: bool
) -> None:
    async def play() -> None:
        home = homes("comparing")
        sara, device = Known(home, monkeypatch), home.pair()
        line = await home.meet(device)
        if goodbye:
            sara.states[0].part_early()
        sara.speaks()
        await until(home.reached.is_set)
        await end(home, device, line, "hung up" if ending == "hung up and removed" else ending)
        if ending not in ("never", "noticed by nobody"):
            await line.end()
        if ending == "hung up and removed":
            await home.remove(device)
        home.go.set()
        noted = await sara.noted()
        if ending == "never":
            assert noted == ALL_NOTED
        elif ending == "hung up":
            # She had finished her sentence. It counts as it does at the PC app: after a goodbye it
            # belongs to the next conversation, before one only to where she is.
            assert noted == (ALL_NOTED if goodbye else ("near", "unknown", 1, 0))
        else:
            assert noted == NOTHING_NOTED
        await leave(home)

    finish(play)


@pytest.mark.parametrize("goodbye", [False, True])
@pytest.mark.parametrize("ending", ["removed", "replaced", "hung up", "noticed by nobody"])
def test_a_voice_that_is_heard_out_only_after_the_end_says_nothing(
    homes: Callable[..., Home], monkeypatch: pytest.MonkeyPatch, ending: str, goodbye: bool
) -> None:
    async def play() -> None:
        home = homes()
        sara, device = Known(home, monkeypatch), home.pair()
        line = await home.meet(device)
        if goodbye:
            sara.states[0].part_early()
        await end(home, device, line, ending)
        if ending != "noticed by nobody":
            await line.end()
        sara.speaks()
        assert await sara.noted() == NOTHING_NOTED and sara.voice.compared == 0
        await leave(home)

    finish(play)


def quoted(home: Home, person: Person) -> str:
    """What the instance keeps about the conversations of ``person``."""
    return " ".join(memory.text for memory in home.store.memories(person.id) if memory.kind == "summary")


@pytest.mark.parametrize("ending", ["removed", "replaced", "hung up", "noticed by nobody"])
def test_a_conversation_is_summarised_unless_its_body_was_removed(
    homes: Callable[..., Home], monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    async def play() -> None:
        home = homes(tool="")
        device, sara = home.pair(), home.store.add_person("Sara", "adult")
        hear(monkeypatch, home, sara)
        line = await home.meet(device)
        await home.ask("Morgen besuche ich meine Tante in Bern.")
        await until(lambda: bool(home.asked))
        await end(home, device, line, ending)
        line.hang_up()
        await line.end()
        await until(lambda: len(home.sessions._busy) == (1 if ending == "replaced" else 0))
        assert ("Tante in Bern" in quoted(home, sara)) is (ending in ("replaced", "hung up"))
        await leave(home)

    finish(play)


@pytest.mark.parametrize("noticed", ["by the sentence", "by the conversation"])
@pytest.mark.parametrize("waits_for", ["the voice", "the devices"])
@pytest.mark.parametrize("code", [sessions.REPLACED, sessions.NORMAL])
def test_a_sentence_that_is_dropped_with_the_session_is_not_in_the_summary(
    homes: Callable[..., Home], monkeypatch: pytest.MonkeyPatch, code: int, waits_for: str, noticed: str
) -> None:
    """Whether the sentence or the end of the conversation is first to notice."""

    async def play() -> None:
        home = homes("a wait", tool="")
        device, sara = home.pair(), home.store.add_person("Sara", "adult")
        hear(monkeypatch, home, sara)
        line = await home.meet(device)
        await home.ask("Morgen besuche ich meine Tante in Bern.")
        await until(lambda: bool(home.asked))

        async def wait(*_arguments: Any) -> list[str]:
            if noticed == "by the sentence":
                home.sessions._talking[device.id].end(code)
                home.reached.set()
            else:
                await home.pause("a wait")
            return []

        if waits_for == "the voice":
            monkeypatch.setattr(ConversationState, "settled", wait)
        else:
            monkeypatch.setattr(assistant.ActionAgent, "source_context", wait)
        await home.ask("Übermorgen fahre ich mit dem Zug nach Chur.")
        await until(home.reached.is_set)
        if noticed == "by the conversation":
            home.sessions._talking[device.id].end(code)
        await line.end()
        assert len(home.asked) == 1
        kept = quoted(home, sara)
        assert "Tante in Bern" in kept and "Chur" not in kept
        await leave(home)

    finish(play)


def players_of(home: Home, monkeypatch: pytest.MonkeyPatch) -> Players:
    """A stand-in for the home's Home Assistant with its players, and the real approvals.

    ``home`` can wait while the session that would send the request is being opened, and at the one
    reading of the players in it, right before the request is sent.
    """
    players = Players(home.store)

    def deciding() -> None:
        # What the models get to see of the devices was read before.
        patience = time.monotonic() + 10
        while not home.asked and time.monotonic() < patience:
            time.sleep(0.005)
        players.before_connects = [lambda: home.pause("connecting")]
        players.before_reads = [lambda: home.pause("reading")]

    home.deciding = deciding
    call = players.registry.call

    async def noted(name: str, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        result = await call(name, arguments, context)
        home.registry.outcomes.append(result.outcome)
        return result

    monkeypatch.setattr(players.registry, "call", noted)
    home.voice.registry = players.registry
    home.tool, home.arguments = f"home_{PLAY}", {"name": "Desk Speaker", "search_query": LIST}
    return players


async def end_before_sending(home: Home, players: Players, device: Device, line: Line, ending: str) -> None:
    """End the session while the request waits, and show that it did end before anything was sent."""
    session = home.sessions._talking[device.id]
    await end(home, device, line, ending)
    assert home.store.is_paired(device) is (ending not in ("removed", "noticed by nobody"))
    # Nobody has noticed yet that the pairing is gone. Only the last look before sending can.
    assert session.ended is (ending not in ("noticed by nobody", "never"))
    assert not home.registry.outcomes and not players.sent


@pytest.mark.parametrize("moment", ["decision", "connecting", "reading"])
@pytest.mark.parametrize("ending", ENDINGS)
def test_nothing_plays_for_a_session_that_ended_while_the_player_is_looked_up(
    homes: Callable[..., Home], monkeypatch: pytest.MonkeyPatch, ending: str, moment: str
) -> None:
    home = homes(moment)
    players = players_of(home, monkeypatch)

    async def play() -> None:
        device = home.pair()
        hear(monkeypatch, home, home.store.add_person("Sara", "adult"))
        line = await home.meet(device)
        await home.ask("Spiel meine Liste am Schreibtisch.")
        await until(home.reached.is_set)
        await end_before_sending(home, players, device, line, ending)
        home.go.set()
        await until(lambda: bool(home.registry.outcomes))
        assert home.registry.outcomes == (["done"] if ending == "never" else ["revoked"])
        assert len(players.sent) == (1 if ending == "never" else 0)
        await leave(home)

    finish(play)


@pytest.mark.parametrize("moment", ["connecting", "reading"])
@pytest.mark.parametrize("ending", ENDINGS)
def test_no_approval_to_play_is_made_for_a_session_that_ended(
    homes: Callable[..., Home], monkeypatch: pytest.MonkeyPatch, ending: str, moment: str
) -> None:
    home = homes(moment)
    players = players_of(home, monkeypatch)
    asyncio.run(players.approvals.set_rule("", "Desk Speaker", "owner"))

    async def play() -> None:
        device = home.pair()
        hear(monkeypatch, home, home.store.add_person("Sara", "owner"))
        line = await home.meet(device)
        await home.ask("Spiel meine Liste am Schreibtisch.")
        await until(home.reached.is_set)
        await end_before_sending(home, players, device, line, ending)
        home.go.set()
        await until(lambda: bool(home.registry.outcomes))
        assert home.registry.outcomes == (["held"] if ending == "never" else ["revoked"])
        assert len(players.approvals.visible(None)) == (1 if ending == "never" else 0)
        assert not players.sent
        await leave(home)

    finish(play)


@pytest.mark.parametrize(
    "ending", ["removed", "removed while connecting", "removed while reading", "replaced", "hung up", "never"]
)
def test_an_approval_to_play_ends_with_the_body_and_outlasts_a_reconnect(
    homes: Callable[..., Home], monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    home = homes()
    players = players_of(home, monkeypatch)
    asyncio.run(players.approvals.set_rule("", "Desk Speaker", "owner"))

    async def play() -> None:
        device = home.pair()
        hear(monkeypatch, home, home.store.add_person("Sara", "owner"))
        line = await home.meet(device)
        await home.ask("Spiel meine Liste am Schreibtisch.")
        await until(lambda: home.registry.outcomes == ["held"])
        removed: list[bool] = []
        if ending in ("removed while connecting", "removed while reading"):

            def remove() -> None:
                assert not players.sent
                removed.append(home.store.remove_device(device.id))

            moments = players.before_connects if ending.endswith("connecting") else players.before_reads
            moments.append(remove)
        elif ending == "removed":
            # What the control centre does. Another one in this test would count as a restart of the
            # core, which ends every open approval.
            assert home.store.remove_device(device.id)
            gateway.end_unpaired(home.store)
            assert await line.end() == sessions.NOT_PAIRED
        elif ending != "never":
            await end(home, device, line, ending)
            await line.end()
        [waiting] = players.approvals.visible(None)
        decided = await players.approvals.decide(waiting.id, True, by=None, via="control centre")
        assert removed == ([True] if "while" in ending else [])
        assert players.before_connects == players.before_reads == []
        stands = not ending.startswith("removed")
        # The app says why from the outcome.
        assert (decided.status, decided.outcome) == (("done", "done") if stands else ("invalid", "pairing"))
        assert ("pairing" in [entry.detail for entry in players.approvals.audit()]) is not stands
        assert len(players.sent) == (1 if stands else 0)
        await leave(home)

    finish(play)


def test_a_private_reminder_stops_with_the_pairing_and_does_not_count_as_played(
    homes: Callable[..., Home], monkeypatch: pytest.MonkeyPatch
) -> None:
    transports: list[gateway.BodyTransport] = []

    class Transport(gateway.BodyTransport):
        def __init__(self, *args: Any) -> None:
            super().__init__(*args)
            transports.append(self)

    monkeypatch.setattr(gateway, "BodyTransport", Transport)

    async def play() -> None:
        home = homes()
        device = home.pair()
        line = await home.meet(device)
        router = delivery_for(home.store).router
        # Sound passes through every part of the conversation, and the core notices.
        line.say(*packets(3, QUIET))
        await until(lambda: transports[0]._input.heard >= 2)

        ((source, announce),) = router._speakers.items()
        assert source is not None
        sound = len(line.sound)
        said = asyncio.ensure_future(announce("Sara, synthetic reminder.", lambda: True))
        await until(lambda: len(line.sound) > sound + 5)
        await home.remove(device)
        sent = list(line.sent)
        assert await asyncio.wait_for(said, 10) == "lost"
        assert await line.end() == sessions.NOT_PAIRED
        assert line.sent == sent
        await leave(home)

    finish(play)


@pytest.mark.parametrize("sent", [0, 1])
@pytest.mark.parametrize("in_socket", [False, True])
def test_a_private_packet_waiting_for_the_socket_checks_the_voice_again(
    homes: Callable[..., Home], monkeypatch: pytest.MonkeyPatch, sent: int, in_socket: bool
) -> None:
    waiting, release = asyncio.Event(), asyncio.Event()
    send = sessions.BodySession.send

    async def delayed(self: sessions.BodySession, data: str | bytes, **kwargs: Any) -> bool:
        if not in_socket and isinstance(data, bytes) and line is not None and len(line.sound) == sent:
            waiting.set()
            await release.wait()
        return await send(self, data, **kwargs)

    monkeypatch.setattr(sessions.BodySession, "send", delayed)
    write = WebSocket.send_bytes

    async def writing(socket: WebSocket, data: bytes) -> None:
        if in_socket and line is not None and len(line.sound) == sent:
            waiting.set()
            await release.wait()
        await write(socket, data)

    monkeypatch.setattr(WebSocket, "send_bytes", writing)

    line: Line | None = None

    async def play() -> None:
        nonlocal line
        home = homes()
        sara = agree(home.store, home.store.add_person("Sara", "owner"))
        line = await home.meet(home.pair())
        delivery = delivery_for(home.store)
        ((source, _),) = delivery.router._speakers.items()
        ticket = delivery.whereabouts.voice_started(source)
        delivery.whereabouts.voice_recognised(ticket, sara.id)
        home.store.add_reminder(sara.id, "synthetic", time.time() - 1)
        assert await delivery.router.run() == []
        await asyncio.wait_for(waiting.wait(), 10)
        home.store.reset_voice(sara.id)
        release.set()
        await asyncio.wait_for(delivery.router.settled(), 10)
        await until(lambda: {"type": "tts", "state": "stop"} in line.messages)
        # Only a packet that already reached send_bytes can still leave.
        assert len(line.sound) == sent + int(in_socket)
        # Decode at Opus's native rate so a resampler holds back no samples.
        decoder = OpusDecoder(48_000)
        assert [len(decoder.decode(packet)) // 2 for packet in line.sound] == [2880] * len(line.sound)
        assert [step.kind for step in await delivery.router.run()] == ["queued"]
        (entry,) = delivery.book.outbox(sara.id)
        assert entry.played_at is None and (entry.spoken_at is None) == (not line.sound)
        await leave(home)

    finish(play)


def test_a_private_reminder_the_body_took_whole_counts_as_spoken(homes: Callable[..., Home]) -> None:
    async def play() -> None:
        home = homes()
        sara = agree(home.store, home.store.add_person("Sara", "owner"))
        line = await home.meet(home.pair())
        delivery = delivery_for(home.store)
        ((source, _),) = delivery.router._speakers.items()
        ticket = delivery.whereabouts.voice_started(source)
        delivery.whereabouts.voice_recognised(ticket, sara.id)
        home.store.add_reminder(sara.id, "synthetic", time.time() - 1)
        assert await delivery.router.run() == []
        await asyncio.wait_for(delivery.router.settled(), 15)
        assert [step.kind for step in await delivery.router.run()] == ["spoken"]
        (entry,) = delivery.book.open()
        assert entry.played_at is not None and entry.queued_at is None
        assert line.sound
        await leave(home)

    finish(play)


@pytest.mark.parametrize("ending", ["removed", "pipeline"])
def test_a_reminder_cut_off_by_the_end_of_a_session_goes_to_the_phone_once(
    homes: Callable[..., Home], monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """Also when the pipeline ends by itself, so that nobody sees the body disconnect."""
    workers: list[PipelineWorker] = []

    class Worker(PipelineWorker):
        def __init__(self, *args: Any, **options: Any) -> None:
            super().__init__(*args, **options)
            workers.append(self)

    monkeypatch.setattr(pipeline, "PipelineWorker", Worker)
    finished: list[object] = []
    end = assistant.PersonalContext.end_conversation

    def counted(self: Any, context: Any) -> None:
        finished.append(self)
        end(self, context)

    monkeypatch.setattr(assistant.PersonalContext, "end_conversation", counted)

    async def play() -> None:
        home = homes()
        store, device = home.store, home.pair()
        sara = store.add_person("Sara", "owner")
        line = await home.meet(device)
        router = delivery_for(store).router
        ((source, _),) = router._speakers.items()
        # As if Pebbo had just recognised her at this body, and nobody else.
        monkeypatch.setattr(router, "_assess", lambda _person, _now: Assessment("near", source))
        reminder = store.add_reminder(sara.id, "synthetic", time.time() - 1)
        await router.run()
        await until(lambda: len(line.sound) > 5)
        if ending == "removed":
            await home.remove(device)
        else:
            await workers[0].cancel()
        await line.end()
        assert not router._speakers and not home.scheduler._speakers
        steps = [*await router.run(), *await router.run()]
        assert [(step.kind, step.reminder_id, step.reason) for step in steps] == [
            ("queued", reminder.id, "speech_failed")
        ]
        assert len(finished) == 1
        await leave(home)
        assert len(finished) == 1

    finish(play)


def test_a_body_that_leaves_while_it_is_greeted_is_not_kept(
    homes: Callable[..., Home], monkeypatch: pytest.MonkeyPatch
) -> None:
    real, end = pipeline.run_conversation, assistant.PersonalContext.end_conversation
    over = asyncio.Event()
    greeted: list[bool] = []

    async def slow(_data: dict[str, str]) -> None:
        greeted.append(over.is_set())
        await over.wait()
        greeted.append(over.is_set())

    async def greeting(transport: Any, voice: Any, **options: Any) -> None:
        await real(transport, voice, **{**options, "events": slow})

    def ended(self: Any, context: Any) -> None:
        end(self, context)
        over.set()

    monkeypatch.setattr(pipeline, "run_conversation", greeting)
    monkeypatch.setattr(assistant.PersonalContext, "end_conversation", ended)

    async def play() -> None:
        home = homes()
        device = home.pair()
        line = home.line(device)
        line.say(HELLO)
        await until(lambda: greeted == [False])
        await home.remove(device)
        # The greeting goes on only after the conversation has let go of everything.
        await until(lambda: greeted == [False, True])
        assert await line.end() == sessions.NOT_PAIRED
        await leave(home)

    finish(play)


def _silent_strategy() -> Any:
    from pipecat.turns.user_stop import SpeechTimeoutUserTurnStopStrategy

    return SpeechTimeoutUserTurnStopStrategy()


# Over a real connection ---------------------------------------------------------


@contextlib.asynccontextmanager
async def served(app: FastAPI) -> AsyncIterator[int]:
    """The core behind its real server. Gives the port on 127.0.0.1."""
    with socket.socket() as listening:
        listening.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, **SERVER_OPTIONS))
        serving = asyncio.create_task(server.serve([listening]))
        try:
            await until(lambda: server.started)
            yield listening.getsockname()[1]
        finally:
            server.should_exit = True
            await serving


def dial(port: int, device: Device, token: str | None = None) -> Any:
    """The WebSocket of a body, with its own token or another one."""
    headers = {"Authorization": f"Bearer {token or token_of(device)}", "Device-Id": device.device_id}
    return websockets.connect(f"ws://127.0.0.1:{port}/xiaozhi/v1/", additional_headers=headers, proxy=None)


def browser(port: int) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False)


def test_removing_a_body_over_a_real_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "run_conversation", _converse)

    async def play() -> None:
        core = Core()
        serve = gateway.serve_body

        async def body(websocket: WebSocket, store: Store, _none: None) -> None:
            await serve(websocket, store, _voice(core))

        monkeypatch.setattr(gateway, "serve_body", body)
        device, other = core.pair(1), core.pair(2)
        async with served(create_app(store=core.store)) as port:
            async with dial(port, device) as wire, dial(port, other) as big, browser(port) as owner:
                for one in (wire, big):
                    await one.send(HELLO)
                    assert json.loads(await one.recv())["type"] == "hello"
                await until(lambda: len(core.conversations) == 2)
                states = {
                    item["id"]: item["online"] for item in (await owner.get("/api/control/devices")).json()
                }
                assert states == {device.id: True, other.id: True}
                for packet in packets(0.6):
                    await wire.send(packet)
                await until(lambda: any(talk.ears.loudest > LOUD / 2 for talk in core.conversations))

                assert (await owner.delete(f"/api/control/devices/{device.id}")).status_code == 204
                with pytest.raises(websockets.ConnectionClosed) as closed:
                    while True:
                        await asyncio.wait_for(wire.recv(), 5)
                assert closed.value.rcvd is not None and closed.value.rcvd.code == sessions.NOT_PAIRED
                with pytest.raises(websockets.InvalidStatus) as refused:
                    await dial(port, device)
                assert refused.value.response.status_code == 403

                await big.send(b"\0" * (SERVER_OPTIONS["ws_max_size"] + 1))
                with pytest.raises(websockets.ConnectionClosed) as closed:
                    await asyncio.wait_for(big.recv(), 5)
                assert closed.value.rcvd is not None and closed.value.rcvd.code == sessions.TOO_BIG
            await until(lambda: not core.sessions._busy)
        core.store.close()

    asyncio.run(play())


def test_a_core_without_voice_asks_a_paired_body_to_come_back_later() -> None:
    async def play() -> None:
        core = Core()
        paired, removed = core.pair(1), core.pair(2)
        assert core.store.remove_device(removed.id)
        async with served(create_app(store=core.store)) as port:
            for _again in range(2):
                async with dial(port, paired) as wire:  # The handshake succeeds.
                    with pytest.raises(websockets.ConnectionClosed) as closed:
                        await asyncio.wait_for(wire.recv(), 5)
                assert closed.value.rcvd is not None and closed.value.rcvd.code == sessions.BUSY
            for device, token in (
                (paired, "synthetic"),
                (removed, token_of(paired)),
                (removed, token_of(removed)),
            ):
                with pytest.raises(websockets.InvalidStatus) as refused:
                    await dial(port, device, token)
                assert refused.value.response.status_code == 403
            ours = core.sessions
            assert not ours._busy and not ours._greeting and not ours._talking
        core.store.close()

    asyncio.run(play())


def test_the_app_hands_the_session_down_to_the_tools(homes: Callable[..., Home]) -> None:
    """The route, the voice services and the control centre as the core itself puts them together."""

    async def play() -> None:
        home = homes("decision")
        async with served(create_app(voice=home.voice)) as port:
            device = home.pair()
            async with dial(port, device) as wire, browser(port) as owner:
                await wire.send(HELLO)
                await until(lambda: bool(home.scheduler._speakers))
                await home.ask()
                await until(home.reached.is_set)
                assert (await owner.delete(f"/api/control/devices/{device.id}")).status_code == 204
                with pytest.raises(websockets.ConnectionClosed) as closed:
                    while True:
                        assert isinstance(await asyncio.wait_for(wire.recv(), 5), str)  # No sound.
                assert closed.value.rcvd is not None and closed.value.rcvd.code == sessions.NOT_PAIRED
                home.go.set()
                await until(lambda: bool(home.registry.outcomes))
                assert home.registry.outcomes == ["revoked"] and home.switched == 0
        await leave(home)

    finish(play)


def test_an_empty_packet_does_not_end_the_decoder() -> None:
    decoder = OpusDecoder(gateway.INPUT_RATE)
    good = packets(0.12)
    assert decoder.decode(good[0]) and decoder.decode(b"") == b""
    assert decoder.decode(good[1])
