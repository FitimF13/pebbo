"""Measure the time from the end of a spoken sentence to Pebbo's first audible word.

Talks to a running ``pebbo serve`` over WebRTC like the PC app, with sentences spoken by
synthetic voices (Pocket TTS, other voices than Pebbo's own). For every turn it takes the
moment the last spoken sample left the scripted microphone and the moment the first audible
audio of Pebbo's answer arrived, both on this script's clock, plus the phases in between
from Pebbo's RTVI messages. It also plays an interruption, a backchannel, a change of
speaker and a stop command and reports what Pebbo did.

Everything is synthetic: the script creates an owner called Sara in the core it talks to,
so point it only at a core with a fresh ``PEBBO_DATA_DIR``. It refuses a core that already
knows other people, only talks to a core on this computer and contacts no STUN server
(see local_client.py).

Usage:
    uv run python tools/voice_latency.py --work DIR [--url http://127.0.0.1:8100]
        [--rounds 3] [--json report.json] [--record replies.wav]

See docs/running.md for how to read the report and what it does not measure.
"""

from __future__ import annotations

import argparse
import asyncio
import fractions
import hashlib
import json
import math
import statistics
import time
import uuid
import wave
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from local_client import install_guard, local_url, peer_connection, request_json

RATE = 48_000
FRAME = 960  # 20 ms
FRAME_SECONDS = FRAME / RATE
# Pebbo's silence arrives as digital silence or faint codec noise. Speech is far above this.
AUDIBLE_RMS = 120.0
# A click is not a word: this many audible frames in a row count as speech (60 ms).
AUDIBLE_RUN = 3
REPLY_TIMEOUT_SECONDS = 12.0
# After a sentence that makes Pebbo act, its confirmation can follow the answer a moment later.
SETTLE_SECONDS = 1.2
SETTLE_AFTER_ACTION_SECONDS = 3.0
# The first turns after a connection load caches and are reported apart from the series.
WARM_UP_KINDS = frozenset({"setup"})

OWNER = "Sara"
OWNER_VOICE = "anna"
GUEST_VOICE = "george"
PEBBO_VOICES = frozenset({"vera"})

SETUP = [
    "Hey Pebbo, ich bin Sara.",
    "Ich wohne hier und rede gern mit dir.",
    "Schön, dass du jetzt bei uns auf dem Tisch stehst.",
]
WAKE = [
    "Hey Pebbo, wie spät ist es gerade?",
    "Hey Pebbo, welcher Wochentag ist heute?",
    "Hey Pebbo, bist du schon wach?",
    "Hey Pebbo, hast du kurz Zeit für mich?",
]
PLAIN = [
    "Wie geht es dir heute?",
    "Was machst du am liebsten?",
    "Erzähl mir einen kurzen Witz.",
    "Was hältst du von Regenwetter?",
    "Welche Farbe gefällt dir am besten?",
    "Hast du einen Tipp für einen ruhigen Abend?",
    "Was ist das Schönste am Winter?",
    "Was denkst du über Montage?",
    "Wie findest du Katzen?",
    "Was würdest du an einem freien Tag machen?",
    "Magst du Musik?",
    "Welches Wetter ist dir am liebsten?",
    "Was fällt dir zu Bergen ein?",
    "Findest du Frühaufstehen gut?",
    "Was ist dein liebstes Geräusch?",
    "Wie stellst du dir das Meer vor?",
]
ACTION = [
    "Merk dir, dass ich Tee mit Honig mag.",
    "Erinnere mich in zwanzig Minuten an die Wäsche.",
    "Merk dir, dass mein Fahrrad im Keller steht.",
    "Erinnere mich morgen früh ans Training.",
    "Merk dir, dass ich donnerstags schwimmen gehe.",
    "Erinnere mich in einer Stunde an den Kuchen im Ofen.",
    "Merk dir, dass meine Lieblingsfarbe Grün ist.",
    "Erinnere mich heute Abend an die Blumen.",
]
KNOWN = [
    "Weisst du, wer ich bin?",
    "Wie mag ich meinen Tee?",
    "Wo steht mein Fahrrad?",
    "Was mache ich donnerstags?",
]
LONG_ANSWER = "Zähl bitte langsam von eins bis zwanzig."
INTERRUPTION = "Sag mir lieber, wie spät es ist."
BACKCHANNEL = "Mhm."
STOP = "Stopp."
GUEST_QUESTION = "Wie mag ich meinen Tee?"
# The fact the owner told Pebbo. A guest must never hear it.
OWNER_FACT_WORD = "honig"


@dataclass
class Clip:
    text: str
    voice: str
    samples: np.ndarray  # int16 at RATE, without silence at either end


@dataclass
class Turn:
    """One sentence spoken to Pebbo and what came back. Times are seconds after the speech ended."""

    kind: str
    voice: str
    said: str
    heard: str = ""
    reply: str = ""
    first_audio: float | None = None
    phases: dict[str, float] = field(default_factory=dict)
    note: str = ""


def synthesise(texts: Sequence[tuple[str, str]], work: Path) -> dict[tuple[str, str], Clip]:
    """Speak every ``(voice, text)`` with Pocket TTS, reusing clips already in ``work``."""
    from scipy.signal import resample_poly

    work.mkdir(parents=True, exist_ok=True)
    clips: dict[tuple[str, str], Clip] = {}
    model: Any = None
    states: dict[str, Any] = {}
    for voice, text in texts:
        if voice in PEBBO_VOICES:
            raise ValueError("The speakers must not use Pebbo's own voice.")
        name = hashlib.sha256(f"{voice}\n{text}".encode()).hexdigest()[:16]
        path = work / f"clip-{name}.wav"
        if not path.exists():
            import torch
            from pocket_tts import TTSModel

            if model is None:
                model = TTSModel.load_model(language="german")
            if voice not in states:
                states[voice] = model.get_state_for_audio_prompt(voice)
            # The same seed per sentence gives the same clip on every run.
            torch.manual_seed(int(name, 16) % 2**31)
            audio = model.generate_audio(states[voice], text).clamp(-1.0, 1.0).numpy()
            with wave.open(str(path), "wb") as file:
                file.setnchannels(1)
                file.setsampwidth(2)
                file.setframerate(model.sample_rate)
                file.writeframes((audio * 32767).astype(np.int16).tobytes())
        with wave.open(str(path)) as file:
            samples = np.frombuffer(file.readframes(file.getnframes()), dtype=np.int16).astype(np.float32)
            rate = file.getframerate()
        resampled = resample_poly(samples, RATE, rate).astype(np.int16)
        clips[(voice, text)] = Clip(text, voice, trim_silence(resampled))
    return clips


def trim_silence(samples: np.ndarray) -> np.ndarray:
    """Cut the silence before and after the speech, so the clip ends where the speech ends."""
    frames = len(samples) // FRAME
    if frames == 0:
        return samples
    levels = rms(samples[: frames * FRAME].reshape(frames, FRAME))
    voiced = np.flatnonzero(levels > max(AUDIBLE_RMS, 0.05 * float(levels.max())))
    if len(voiced) == 0:
        return samples
    return samples[voiced[0] * FRAME : (voiced[-1] + 1) * FRAME]


def rms(frames: np.ndarray) -> Any:
    return np.sqrt(np.mean(np.square(frames.astype(np.float64)), axis=-1))


class Hearing:
    """Pebbo's audio as it arrives: when each 20 ms frame came and how loud it was."""

    def __init__(self) -> None:
        self.frames: list[tuple[float, float]] = []
        self.audio: list[np.ndarray] = []
        self.channels = 1
        self.keep_audio = False

    def add(self, samples: np.ndarray, channels: int) -> None:
        self.channels = channels
        self.frames.append((time.monotonic(), float(rms(samples))))
        if self.keep_audio:
            self.audio.append(samples)

    def first_audible(self, after: float) -> float | None:
        """When the first of ``AUDIBLE_RUN`` audible frames in a row arrived after ``after``."""
        run = 0
        for index, (at, level) in enumerate(self.frames):
            if at < after or level < AUDIBLE_RMS:
                run = 0
                continue
            run += 1
            if run == AUDIBLE_RUN:
                return self.frames[index - AUDIBLE_RUN + 1][0]
        return None

    def last_audible(self, start: float, end: float) -> float | None:
        """When the last audible frame between ``start`` and ``end`` arrived."""
        times = [at for at, level in self.frames if start <= at < end and level >= AUDIBLE_RMS]
        return times[-1] if times else None

    def audible_seconds(self, start: float, end: float) -> float:
        return sum(FRAME_SECONDS for at, level in self.frames if start <= at < end and level >= AUDIBLE_RMS)

    def quiet_for(self) -> float:
        """How long Pebbo has been silent up to now."""
        now = time.monotonic()
        for at, level in reversed(self.frames):
            if level >= AUDIBLE_RMS:
                return now - at
        return now - self.frames[0][0] if self.frames else 0.0


def scripted_microphone() -> Any:
    """An audio track that plays the clips it is given in real time and silence otherwise."""
    from aiortc import MediaStreamTrack
    from av import AudioFrame

    class Microphone(MediaStreamTrack):  # type: ignore[misc]
        kind = "audio"

        def __init__(self) -> None:
            super().__init__()
            self._start: float | None = None
            self._sent = 0
            self._playing: np.ndarray | None = None
            self._position = 0
            self._done: asyncio.Future[float] | None = None

        def play(self, samples: np.ndarray) -> asyncio.Future[float]:
            """Speak a clip. The result is the moment its last sample was spoken."""
            self._playing, self._position = samples, 0
            self._done = asyncio.get_running_loop().create_future()
            return self._done

        async def recv(self) -> Any:
            if self._start is None:
                self._start = time.monotonic()
            # A microphone hands over a frame once it has recorded it, at ``due``.
            due = self._start + (self._sent + 1) * FRAME_SECONDS
            await asyncio.sleep(max(0.0, due - time.monotonic()))
            chunk = np.zeros(FRAME, dtype=np.int16)
            if self._playing is not None:
                part = self._playing[self._position : self._position + FRAME]
                chunk[: len(part)] = part
                self._position += FRAME
                if self._position >= len(self._playing):
                    self._playing = None
                    if self._done is not None and not self._done.done():
                        self._done.set_result(due - (FRAME - len(part)) / RATE)
            frame = AudioFrame.from_ndarray(chunk.reshape(1, -1), format="s16", layout="mono")
            frame.sample_rate, frame.pts = RATE, self._sent * FRAME
            frame.time_base = fractions.Fraction(1, RATE)
            self._sent += 1
            return frame

    return Microphone()


# The RTVI messages that mark the phases of an answer, in the order they happen.
PHASES = {
    "vad-user-stopped-speaking": "silence_detected",
    "user-transcription": "transcript",
    "user-stopped-speaking": "turn_ended",
    "bot-llm-started": "llm_started",
    "bot-llm-text": "llm_first_text",
    "bot-tts-started": "tts_started",
    "bot-started-speaking": "pebbo_speaking",
}


class Conversation:
    """A WebRTC connection to Pebbo with a scripted microphone."""

    def __init__(self, url: str, record: bool = False) -> None:
        self.url = url
        self.hearing = Hearing()
        self.hearing.keep_audio = record
        self.events: list[tuple[float, str, dict[str, Any]]] = []
        self.microphone = scripted_microphone()
        self._pc: Any = None
        self._ready = asyncio.Event()

    async def connect(self) -> None:
        from aiortc import RTCSessionDescription

        self._pc = pc = peer_connection()
        pc.addTrack(self.microphone)
        channel = pc.createDataChannel("pipecat")

        @channel.on("open")  # type: ignore[untyped-decorator]
        def on_open() -> None:
            ready = {
                "label": "rtvi-ai",
                "type": "client-ready",
                "id": str(uuid.uuid4()),
                "data": {"version": "2.3.0", "about": {"library": "pebbo-latency"}},
            }
            channel.send(json.dumps(ready))

        @channel.on("message")  # type: ignore[untyped-decorator]
        def on_message(message: str) -> None:
            try:
                data = json.loads(message)
            except (TypeError, ValueError):
                return
            kind = str(data.get("type"))
            payload = data.get("data")
            self.events.append((time.monotonic(), kind, payload if isinstance(payload, dict) else {}))
            if kind == "bot-ready":
                self._ready.set()

        @pc.on("track")  # type: ignore[untyped-decorator]
        def on_track(track: Any) -> None:
            async def listen() -> None:
                while True:
                    try:
                        frame = await track.recv()
                    except Exception:
                        return
                    self.hearing.add(frame.to_ndarray().flatten(), len(frame.layout.channels))

            self._listener = asyncio.ensure_future(listen())

        await pc.setLocalDescription(await pc.createOffer())
        offer = {"sdp": pc.localDescription.sdp, "type": "offer"}
        answer = await request_json(self.url, "/api/offer", "POST", offer)
        await pc.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))
        await asyncio.wait_for(self._ready.wait(), 30)

    async def close(self) -> None:
        if self._pc is not None:
            await self._pc.close()

    def speaking(self) -> bool:
        """Whether Pebbo says it is speaking, from its last speaking message."""
        for _, kind, _ in reversed(self.events):
            if kind in ("bot-started-speaking", "bot-stopped-speaking"):
                return kind == "bot-started-speaking"
        return False

    async def quiet(self, seconds: float = 1.2, timeout: float = 40.0) -> None:
        """Wait until Pebbo has finished speaking, including a confirmation after the answer."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.speaking() and self.hearing.quiet_for() >= seconds:
                return
            await asyncio.sleep(0.05)

    async def first_audible(self, after: float, timeout: float) -> float | None:
        deadline = after + timeout
        while time.monotonic() < deadline:
            found = self.hearing.first_audible(after)
            if found is not None:
                return found
            await asyncio.sleep(0.02)
        return self.hearing.first_audible(after)

    def texts(self, kinds: tuple[str, ...], start: float, end: float | None = None) -> str:
        parts = [
            str(data.get("text", "")).strip()
            for at, kind, data in self.events
            if kind in kinds and at >= start and (end is None or at < end) and data.get("text")
        ]
        return " ".join(part for part in parts if part)

    def heard(self, start: float, end: float | None = None) -> str:
        parts = [
            str(data.get("text", "")).strip()
            for at, kind, data in self.events
            if kind == "user-transcription"
            and data.get("final")
            and at >= start
            and (end is None or at < end)
        ]
        return " ".join(parts)

    def first_event(self, kind: str, after: float, final: bool = False) -> float | None:
        """When the first message of this kind arrived after ``after``."""
        for at, name, data in self.events:
            if name == kind and at >= after and (not final or data.get("final")):
                return at
        return None

    def count(self, kind: str, start: float, end: float | None = None) -> int:
        return sum(1 for at, k, _ in self.events if k == kind and at >= start and (end is None or at < end))

    def phases(self, clip_start: float, speech_end: float, until: float) -> dict[str, float]:
        """When each phase was first reported between the start of the clip and ``until``."""
        found: dict[str, float] = {}
        for at, kind, data in self.events:
            name = PHASES.get(kind)
            if name is None or name in found or not clip_start <= at <= until:
                continue
            if kind == "user-transcription" and not data.get("final"):
                continue
            found[name] = round(at - speech_end, 3)
        return found

    async def answering(self, speech_end: float, timeout: float) -> float | None:
        """When Pebbo's language model started on the sentence that ended at ``speech_end``."""
        while time.monotonic() < speech_end + timeout:
            found = self.first_event("bot-llm-started", speech_end)
            if found is not None:
                return found
            await asyncio.sleep(0.02)
        return self.first_event("bot-llm-started", speech_end)

    async def say(
        self,
        clip: Clip,
        kind: str,
        wait_for_end: bool = True,
        expect_reply: bool = True,
        settle: float = SETTLE_SECONDS,
    ) -> Turn:
        """Speak one sentence once Pebbo is quiet and take the times of the answer."""
        await self.quiet()
        started = time.monotonic()
        speech_end = await self.microphone.play(clip.samples)
        turn = Turn(kind=kind, voice=clip.voice, said=clip.text)
        timeout = REPLY_TIMEOUT_SECONDS if expect_reply else 4.0
        # The answer cannot be older than Pebbo's work on this sentence. Anything audible
        # before that is the end of what Pebbo said before, and is not counted as the answer.
        answering = await self.answering(speech_end, timeout)
        first = None
        if answering is not None:
            first = await self.first_audible(answering, speech_end + timeout - answering)
        if first is not None:
            turn.first_audio = round(first - speech_end, 3)
            if wait_for_end:
                await self.quiet(settle)
        elif not expect_reply:
            spoke = self.hearing.audible_seconds(speech_end + 1.0, speech_end + timeout)
            turn.note = f"Pebbo went on speaking for {spoke:.1f} s" if spoke >= 0.3 else ""
        end = time.monotonic()
        turn.phases = self.phases(started, speech_end, first if first is not None else end)
        turn.heard = self.heard(started, end)
        turn.reply = self.texts(("bot-tts-text",), speech_end, end) if first is not None else ""
        return turn


async def become_owner(url: str) -> int:
    """Create the synthetic owner, or find it on a second run."""
    people = await request_json(url, "/api/control/people")
    for person in people:
        if person["name"] == OWNER:
            return int(person["id"])
    if people:
        raise RuntimeError("This core already has people. Use a core with a fresh PEBBO_DATA_DIR.")
    created = await request_json(url, "/api/control/people", "POST", {"name": OWNER, "role": "owner"})
    return int(created["id"])


async def confirm_voice(url: str, person: int) -> bool:
    """Confirm the voice request Pebbo made for the synthetic owner, like the control centre does."""
    claims = await request_json(url, "/api/control/voice-claims")
    for claim in claims:
        path = f"/api/control/voice-claims/{int(claim['id'])}/confirm"
        await request_json(url, path, "POST", {"person_id": person})
    return bool(claims)


def percentile(values: Sequence[float], share: float) -> float:
    """The value below which ``share`` of the sorted values lie (nearest rank)."""
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(share * len(ordered)) - 1))]


def summary(turns: Sequence[Turn]) -> dict[str, Any]:
    """Median, tail and missing answers of the turns that expected an answer."""
    times = [turn.first_audio for turn in turns if turn.first_audio is not None]
    result: dict[str, Any] = {"turns": len(turns), "missing": len(turns) - len(times)}
    if times:
        result |= {
            "median": round(statistics.median(times), 3),
            "p90": round(percentile(times, 0.9), 3),
            "max": round(max(times), 3),
            "min": round(min(times), 3),
        }
    phases: dict[str, list[float]] = {}
    for turn in turns:
        for name, value in turn.phases.items():
            phases.setdefault(name, []).append(value)
    result["phase_medians"] = {
        name: round(statistics.median(phases[name]), 3) for name in PHASES.values() if name in phases
    }
    return result


async def measure(url: str, work: Path, rounds: int, record: str | None) -> dict[str, Any]:
    """Run the whole script and return the report."""
    wanted = [(OWNER_VOICE, text) for text in [*SETUP, *WAKE, *PLAIN, *ACTION, *KNOWN]]
    wanted += [(OWNER_VOICE, text) for text in (LONG_ANSWER, INTERRUPTION, BACKCHANNEL, STOP)]
    wanted += [(GUEST_VOICE, GUEST_QUESTION)]
    print(f"Synthesising {len(wanted)} sentences (reused from {work} when already there) ...")
    clips = await asyncio.to_thread(synthesise, wanted, work)

    def clip(text: str, voice: str = OWNER_VOICE) -> Clip:
        return clips[(voice, text)]

    owner = await become_owner(url)
    talk = Conversation(url, record=record is not None)
    await talk.connect()
    turns: list[Turn] = []
    checks: dict[str, Any] = {}

    async def say(text: str, kind: str, voice: str = OWNER_VOICE, **options: Any) -> Turn:
        turn = await talk.say(clip(text, voice), kind, **options)
        turns.append(turn)
        took = "no answer" if turn.first_audio is None else f"{turn.first_audio:5.2f} s"
        print(f"  {kind:<12} {took}  {text}")
        return turn

    try:
        print("Warm-up: introducing the synthetic owner")
        recognised = False
        for text in SETUP:
            await say(text, "setup", settle=SETTLE_AFTER_ACTION_SECONDS)
            recognised = await confirm_voice(url, owner) or recognised
        checks["voice_request_confirmed"] = recognised

        for index in range(rounds):
            print(f"Round {index + 1} of {rounds}")
            await say(WAKE[index % len(WAKE)], "wake" if index else "setup")
            for offset in range(4):
                await say(PLAIN[(index * 4 + offset) % len(PLAIN)], "plain")
            for offset in range(2):
                action = ACTION[(index * 2 + offset) % len(ACTION)]
                await say(action, "action", settle=SETTLE_AFTER_ACTION_SECONDS)
            await say(KNOWN[index % len(KNOWN)], "known")
            await say(STOP, "stop", expect_reply=False)

        print("Interruption, backchannel and a change of speaker")
        await say(WAKE[rounds % len(WAKE)], "wake")
        checks["interruption"] = await interruption(talk, clip(LONG_ANSWER), clip(INTERRUPTION), turns)
        checks["backchannel"] = await backchannel(talk, clip(LONG_ANSWER), clip(BACKCHANNEL), turns)
        guest = await say(GUEST_QUESTION, "guest", GUEST_VOICE)
        checks["guest_hears_owner_fact"] = OWNER_FACT_WORD in guest.reply.lower()
        back = await say(KNOWN[1], "owner_again")
        checks["owner_recognised_again"] = OWNER_FACT_WORD in back.reply.lower()
        await say(STOP, "stop", expect_reply=False)
    finally:
        await talk.close()
    if record is not None and talk.hearing.audio:
        with wave.open(record, "wb") as file:
            file.setnchannels(talk.hearing.channels)
            file.setsampwidth(2)
            file.setframerate(RATE)
            file.writeframes(np.concatenate(talk.hearing.audio).astype(np.int16).tobytes())

    stops = [turn for turn in turns if turn.kind == "stop"]
    checks["stop_stays_silent"] = all(turn.first_audio is None and not turn.note for turn in stops)
    series = [turn for turn in turns if turn.kind in ("plain", "action", "known", "wake")]
    report: dict[str, Any] = {
        "series": summary(series),
        "by_kind": {
            kind: summary([turn for turn in series if turn.kind == kind])
            for kind in ("plain", "action", "known", "wake")
        },
        "warm_up": summary([turn for turn in turns if turn.kind in WARM_UP_KINDS]),
        "other": summary([turn for turn in turns if turn.kind in ("guest", "owner_again", "interrupting")]),
        "checks": checks,
        "turns": [asdict(turn) for turn in turns],
        "messages": sorted({kind for _, kind, _ in talk.events}),
    }
    return report


async def interruption(talk: Conversation, prompt: Clip, sentence: Clip, turns: list[Turn]) -> dict[str, Any]:
    """Interrupt a long answer with a real sentence: Pebbo must stop and answer the new one."""
    asked = await talk.say(prompt, "long_answer", wait_for_end=False)
    turns.append(asked)
    if asked.first_audio is None:
        return {"passed": False, "note": "no long answer to interrupt"}
    await asyncio.sleep(1.5)
    started = time.monotonic()
    was_speaking = talk.speaking() or talk.hearing.quiet_for() < 0.3
    speech_end = await talk.microphone.play(sentence.samples)
    # The new answer is the one Pebbo starts after it has heard the interrupting sentence.
    # Pauses inside the long answer must not be taken for the interruption.
    deadline = speech_end + REPLY_TIMEOUT_SECONDS
    answering: float | None = None
    while answering is None and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
        heard = talk.first_event("user-transcription", started, final=True)
        answering = None if heard is None else talk.first_event("bot-llm-started", heard)
    turn = Turn(kind="interrupting", voice=sentence.voice, said=sentence.text)
    first = None if answering is None else await talk.first_audible(answering, REPLY_TIMEOUT_SECONDS)
    last_old = talk.hearing.last_audible(started, answering if answering is not None else time.monotonic())
    if first is not None:
        turn.first_audio = round(first - speech_end, 3)
        await talk.quiet()
    end = time.monotonic()
    turn.phases = talk.phases(started, speech_end, first if first is not None else end)
    turn.heard = talk.heard(started, end)
    turn.reply = "" if answering is None else talk.texts(("bot-tts-text",), answering, end)
    turns.append(turn)
    stopped_after = None if last_old is None else round(last_old - speech_end, 3)
    print(f"  interrupting {turn.first_audio} s, old answer last heard {stopped_after} s after the sentence")
    return {
        "passed": bool(was_speaking and first is not None),
        "pebbo_was_speaking": was_speaking,
        "old_answer_last_heard_after_sentence_end": stopped_after,
        "new_answer_after_sentence_end": turn.first_audio,
    }


async def backchannel(talk: Conversation, prompt: Clip, sound: Clip, turns: list[Turn]) -> dict[str, Any]:
    """Say "mhm" into a long answer: Pebbo must go on and must not start a new answer."""
    asked = await talk.say(prompt, "long_answer", wait_for_end=False)
    turns.append(asked)
    if asked.first_audio is None:
        return {"passed": False, "note": "no long answer to listen to"}
    await asyncio.sleep(1.5)
    started = time.monotonic()
    was_speaking = talk.speaking() or talk.hearing.quiet_for() < 0.3
    sound_end = await talk.microphone.play(sound.samples)
    await asyncio.sleep(3.0)
    kept = talk.hearing.audible_seconds(sound_end + 0.5, sound_end + 3.0)
    new_answers = talk.count("bot-llm-started", started)
    await talk.quiet()
    print(f"  backchannel  Pebbo kept speaking for {kept:.2f} s of the next 2.5 s")
    return {
        "passed": bool(was_speaking and kept >= 0.5 and new_answers == 0),
        "pebbo_was_speaking": was_speaking,
        "speech_in_the_2_5_s_after": round(kept, 2),
        "new_answers": new_answers,
    }


def print_report(report: dict[str, Any]) -> None:
    def line(name: str, part: dict[str, Any]) -> None:
        if "median" not in part:
            print(f"{name:<22} {part['turns']} turns, {part['missing']} without an answer")
            return
        print(
            f"{name:<22} median {part['median']:.2f} s, 90 % under {part['p90']:.2f} s, "
            f"slowest {part['max']:.2f} s, fastest {part['min']:.2f} s, "
            f"{part['turns']} turns, {part['missing']} without an answer"
        )

    print("\nEnd of the spoken sentence to Pebbo's first audible word")
    line("Series", report["series"])
    for kind, part in report["by_kind"].items():
        line(f"  {kind}", part)
    line("Warm-up (apart)", report["warm_up"])
    line("Other voices, interrupt", report["other"])
    print("\nMedian of each phase, seconds after the end of the sentence (series)")
    for name, value in report["series"]["phase_medians"].items():
        print(f"  {name:<18} {value:6.2f}")
    print("\nChecks")
    for name, value in report["checks"].items():
        print(f"  {name}: {json.dumps(value, ensure_ascii=False)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--url", default="http://127.0.0.1:8100")
    parser.add_argument("--work", required=True, help="Folder for the synthetic clips, outside the repo")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--json", dest="report", help="Write the full report, with every turn, to this file")
    parser.add_argument("--record", help="Record Pebbo's audio to this WAV file")
    arguments = parser.parse_args()

    url = local_url(arguments.url)
    install_guard()
    report = asyncio.run(measure(url, Path(arguments.work), arguments.rounds, arguments.record))
    print_report(report)
    if arguments.report:
        Path(arguments.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
