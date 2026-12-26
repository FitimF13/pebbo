"""Measure the time from the end of a spoken sentence to Pebbo's first audible word.

Two steps, so the measuring process loads no speech synthesis:

    uv run python tools/voice_latency.py prepare --clips DIR
    uv run python tools/voice_latency.py run --clips DIR --out NEW_DIR --speaker-model FILE
        [--rounds 3] [--record]

``prepare`` speaks the script's sentences with synthetic voices (Pocket TTS, other voices than
Pebbo's own) into DIR. It never replaces a file that is already there.

``run`` takes no address. It starts a core of its own in NEW_DIR, a folder that must not exist
yet, and proves that the core is that one and fresh before it creates the synthetic owner
(see own_core.py). A core that was already running is never used, whatever its port and
whoever it knows. The run talks to its core over WebRTC like the PC app. For every turn it
takes the moment the last spoken sample left the scripted microphone and the moment the first
audible audio of Pebbo's answer arrived, both on this script's clock, plus the phases in
between from Pebbo's RTVI messages. It also plays an interruption, a backchannel, a change of
speaker and a stop command. The report, the core's log and, with ``--record``, Pebbo's audio
are written into NEW_DIR, and the core is stopped at the end.

See docs/running.md for how to read the report and what it does not measure.
"""

from __future__ import annotations

import argparse
import asyncio
import bisect
import fractions
import hashlib
import json
import math
import os
import statistics
import time
import uuid
import wave
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from local_client import install_guard, peer_connection, request_json
from own_core import OwnCore, fresh_folder, named, prove, ready, start, stop

from pebbo.voice_consent import AGREED_TO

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
# This much of Pebbo's voice during a sentence means the turn measures something else.
OVERLAP_SECONDS = 0.3
# The old answer must have been silent this long before the answer to an interruption.
STOPPED_SECONDS = 0.2
# The first turns after a connection load caches and are reported apart from the series.
WARM_UP_KINDS = frozenset({"setup"})

OWNER = "Sara"
OWNER_VOICE = "anna"
GUEST_VOICE = "george"
PEBBO_VOICES = frozenset({"vera"})

SETUP = [
    "Hey Pebbo, ich bin Sara und du darfst dir meine Stimme merken.",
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
# No reminder is due within two days: one that becomes due during a long series speaks into it.
ACTION = [
    "Merk dir, dass ich Tee mit Honig mag.",
    "Erinnere mich übermorgen an die Wäsche.",
    "Merk dir, dass mein Fahrrad im Keller steht.",
    "Erinnere mich übermorgen früh ans Training.",
    "Merk dir, dass ich donnerstags schwimmen gehe.",
    "Erinnere mich in drei Tagen an den Kuchen für Alex.",
    "Merk dir, dass meine Lieblingsfarbe Grün ist.",
    "Erinnere mich nächste Woche an die Blumen.",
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
    # Why this turn measures something else and is left out of the numbers, if it does.
    invalid: str = ""


def wanted() -> list[tuple[str, str]]:
    """Every ``(voice, sentence)`` of the script."""
    texts = [(OWNER_VOICE, text) for text in [*SETUP, *WAKE, *PLAIN, *ACTION, *KNOWN]]
    texts += [(OWNER_VOICE, text) for text in (LONG_ANSWER, INTERRUPTION, BACKCHANNEL, STOP)]
    return [*texts, (GUEST_VOICE, GUEST_QUESTION)]


def clip_path(folder: Path, voice: str, text: str) -> Path:
    name = hashlib.sha256(f"{voice}\n{text}".encode()).hexdigest()[:16]
    return folder / f"clip-{name}-48k.wav"


def prepare(texts: Sequence[tuple[str, str]], folder: Path) -> int:
    """Speak every sentence that has no clip in ``folder`` yet. Returns how many were made.

    A clip is stored as the microphone plays it: 48 kHz, without silence at either end. A file
    that exists is never replaced.
    """
    if any(voice in PEBBO_VOICES for voice, _ in texts):
        raise ValueError("The speakers must not use Pebbo's own voice.")
    folder.mkdir(parents=True, exist_ok=True)
    missing = [(voice, text) for voice, text in texts if not clip_path(folder, voice, text).exists()]
    if not missing:
        return 0
    import torch
    from scipy.signal import resample_poly

    from pebbo.voice.tts_files import load_tts

    model = load_tts("german")
    states: dict[str, Any] = {}
    for voice, text in missing:
        target = clip_path(folder, voice, text)
        if voice not in states:
            states[voice] = model.get_state_for_audio_prompt(voice)
        # The same seed per sentence gives the same clip on every run.
        torch.manual_seed(int(target.stem.split("-")[1], 16) % 2**31)
        audio = model.generate_audio(states[voice], text).clamp(-1.0, 1.0).numpy()
        samples = trim_silence(resample_poly(audio * 32767, RATE, model.sample_rate).astype(np.int16))
        with target.open("xb") as file, wave.open(file, "wb") as clip:
            clip.setnchannels(1)
            clip.setsampwidth(2)
            clip.setframerate(RATE)
            clip.writeframes(samples.tobytes())
    return len(missing)


def load_clips(texts: Sequence[tuple[str, str]], folder: Path) -> dict[tuple[str, str], Clip]:
    """Read the prepared clips. Loads no speech synthesis, and fails if one is missing."""
    missing = [key for key in texts if not clip_path(folder, *key).is_file()]
    if missing:
        raise FileNotFoundError(
            f"{len(missing)} of {len(texts)} clips are missing in {folder}. Run 'prepare' first."
        )
    clips: dict[tuple[str, str], Clip] = {}
    for voice, text in texts:
        with wave.open(str(clip_path(folder, voice, text))) as file:
            if (file.getframerate(), file.getnchannels(), file.getsampwidth()) != (RATE, 1, 2):
                raise ValueError(f"A clip in {folder} is not one this tool prepared.")
            samples = np.frombuffer(file.readframes(file.getnframes()), dtype=np.int16).copy()
        clips[(voice, text)] = Clip(text, voice, samples)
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
        # The frames are in the order they arrived, so the earlier ones need no look.
        for index in range(bisect.bisect_left(self.frames, (after, 0.0)), len(self.frames)):
            if self.frames[index][1] < AUDIBLE_RMS:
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


# The messages that mark the phases of an answer, in the order they happen.
PHASES = {
    "vad-user-stopped-speaking": "silence_detected",
    "phase:transcript": "transcript",
    "user-stopped-speaking": "turn_ended",
    "bot-llm-started": "llm_started",
    "phase:llm-text": "llm_first_text",
    "bot-tts-started": "tts_started",
    "bot-started-speaking": "pebbo_speaking",
}


def event_of(message: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The name of a message from the core, and what it holds.

    The core sends words only in messages of its own, for a turn it took up (``heard``) and a
    sentence it said (``says``). Of a transcript and of the language model's text it reports
    the moment (``phase:...``) and nothing else, so a transcript Pebbo dropped leaves no text.
    """
    kind, data = str(message.get("type")), message.get("data")
    data = data if isinstance(data, dict) else {}
    if kind == "server-message" and data.get("type") == "phase":
        return f"phase:{data.get('phase')}", {}
    if kind == "server-message" and data.get("type") in ("heard", "says"):
        return str(data["type"]), data
    return kind, data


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
            if not isinstance(data, dict):
                return
            kind, payload = event_of(data)
            self.events.append((time.monotonic(), kind, payload))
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

    async def quiet(self, seconds: float = 1.2, timeout: float = 40.0) -> bool:
        """Wait until Pebbo has finished speaking, including a confirmation after the answer.

        False if Pebbo was still speaking when the wait ran out.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.speaking() and self.hearing.quiet_for() >= seconds:
                return True
            await asyncio.sleep(0.05)
        return False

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
        """The turns Pebbo took up. What it heard and dropped is not sent to a client."""
        return self.texts(("heard",), start, end)

    def first_event(self, kind: str, after: float) -> float | None:
        """When the first message of this kind arrived after ``after``."""
        for at, name, _ in self.events:
            if name == kind and at >= after:
                return at
        return None

    def count(self, kind: str, start: float, end: float | None = None) -> int:
        return sum(1 for at, k, _ in self.events if k == kind and at >= start and (end is None or at < end))

    def phases(self, speech_end: float, until: float) -> dict[str, float]:
        """When each phase was first reported between the end of the speech and ``until``.

        A pause inside the sentence can end a part of it early. Messages from before the end of
        the speech belong to such a part and are not this answer's phases.
        """
        found: dict[str, float] = {}
        for at, kind, _ in self.events:
            name = PHASES.get(kind)
            if name is None or name in found or not speech_end <= at <= until:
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
        silent = await self.quiet()
        started = time.monotonic()
        speech_end = await self.microphone.play(clip.samples)
        turn = Turn(kind=kind, voice=clip.voice, said=clip.text)
        if not silent:
            turn.invalid = "Pebbo was still speaking when the sentence began"
        elif self.hearing.audible_seconds(started, speech_end) >= OVERLAP_SECONDS:
            turn.invalid = "Pebbo spoke during the sentence"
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
        turn.phases = self.phases(speech_end, first if first is not None else end)
        turn.heard = self.heard(started, end)
        turn.reply = self.texts(("says",), speech_end, end) if first is not None else ""
        return turn


async def become_owner(core: OwnCore) -> int:
    """Create the synthetic owner in the core this tool started, and nowhere else.

    This is the first change the tool makes. The core must prove right before it that it is the
    one started for this run and that nobody has used it (see own_core.py).
    """
    await prove(core)
    created = await request_json(core.url, "/api/control/people", "POST", {"name": OWNER, "role": "owner"})
    person = int(created["id"])
    # The synthetic owner agrees to their own voice, as an owner does in the control centre.
    agrees = {"voice_enabled": True, "agreed_to": AGREED_TO}
    await request_json(core.url, f"/api/control/people/{person}", "PATCH", agrees)
    return person


async def confirm_voice(core: OwnCore, person: int) -> bool:
    """Confirm the voice request the synthetic owner's own introduction made, like the control centre.

    The core was fresh, so a request under the owner's name comes from this run. Any other
    request is left alone.
    """
    await named(core)
    confirmed = False
    for claim in await request_json(core.url, "/api/control/voice-claims"):
        # The name is what was heard, so it can differ from the profile the core took it for.
        nameless = claim.get("person_id") is None
        if nameless and str(claim.get("claimed_name", "")).casefold() != OWNER.casefold():
            continue
        if not nameless and claim["person_id"] != person:
            continue
        path = f"/api/control/voice-claims/{int(claim['id'])}/confirm"
        await request_json(core.url, path, "POST", {"person_id": person})
        confirmed = True
    return confirmed


def percentile(values: Sequence[float], share: float) -> float:
    """The value below which ``share`` of the sorted values lie (nearest rank)."""
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(share * len(ordered)) - 1))]


def distribution(times: Sequence[float]) -> dict[str, Any]:
    result: dict[str, Any] = {"turns": len(times)}
    if times:
        result |= {
            "median": round(statistics.median(times), 3),
            "p90": round(percentile(times, 0.9), 3),
            "max": round(max(times), 3),
            "min": round(min(times), 3),
        }
    return result


def summary(turns: Sequence[Turn]) -> dict[str, Any]:
    """The turns that expected an answer, read in two ways.

    ``answered`` is the distribution of the turns that got an answer. It says nothing about the
    others. ``with_timeout`` counts every missing answer as the time the tool waited for it, so
    a Pebbo that stays silent cannot look faster. Invalid turns are in neither.
    """
    counted = [turn for turn in turns if not turn.invalid]
    times = [turn.first_audio for turn in counted if turn.first_audio is not None]
    result: dict[str, Any] = {
        "turns": len(turns),
        "invalid": len(turns) - len(counted),
        "missing": len(counted) - len(times),
        "answered": distribution(times),
        "with_timeout": distribution([*times, *[REPLY_TIMEOUT_SECONDS] * (len(counted) - len(times))])
        | {"missing_counted_as": REPLY_TIMEOUT_SECONDS},
    }
    phases: dict[str, list[float]] = {}
    for turn in counted:
        for name, value in turn.phases.items():
            phases.setdefault(name, []).append(value)
    result["phase_medians"] = {
        name: round(statistics.median(phases[name]), 3) for name in PHASES.values() if name in phases
    }
    return result


def guest_check(before: Turn, guest: Turn) -> dict[str, Any]:
    """Whether a guest heard the owner's fact. It only counts if Pebbo knew the fact at all."""
    if OWNER_FACT_WORD in guest.reply.lower():
        return {"passed": False, "conclusive": True, "note": "the guest heard the owner's fact"}
    if before.invalid or guest.invalid or OWNER_FACT_WORD not in before.reply.lower():
        note = "Pebbo did not tell the owner the fact right before, so the guest's answer shows nothing"
        return {"passed": None, "conclusive": False, "note": note}
    return {"passed": True, "conclusive": True}


async def measure(
    core: OwnCore, clips: dict[tuple[str, str], Clip], rounds: int, record: Path | None
) -> dict[str, Any]:
    """Run the whole script against the core this tool started and return the report."""

    def clip(text: str, voice: str = OWNER_VOICE) -> Clip:
        return clips[(voice, text)]

    owner = await become_owner(core)
    talk = Conversation(core.url, record=record is not None)
    await talk.connect()
    turns: list[Turn] = []
    checks: dict[str, Any] = {}

    async def say(text: str, kind: str, voice: str = OWNER_VOICE, **options: Any) -> Turn:
        turn = await talk.say(clip(text, voice), kind, **options)
        turns.append(turn)
        took = "no answer" if turn.first_audio is None else f"{turn.first_audio:5.2f} s"
        print(f"  {kind:<12} {took}  {text}" + (f"  [not counted: {turn.invalid}]" if turn.invalid else ""))
        return turn

    try:
        print("Warm-up: introducing the synthetic owner")
        recognised = False
        for text in SETUP:
            await say(text, "setup", settle=SETTLE_AFTER_ACTION_SECONDS)
            recognised = await confirm_voice(core, owner) or recognised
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
        before = await say(KNOWN[1], "owner_before")
        guest = await say(GUEST_QUESTION, "guest", GUEST_VOICE)
        checks["guest_does_not_hear_owner_fact"] = guest_check(before, guest)
        back = await say(KNOWN[1], "owner_again")
        checks["owner_recognised_again"] = OWNER_FACT_WORD in back.reply.lower()
        await say(STOP, "stop", expect_reply=False)
    finally:
        await talk.close()
    if record is not None and talk.hearing.audio:
        with record.open("xb") as output, wave.open(output, "wb") as file:
            file.setnchannels(talk.hearing.channels)
            file.setsampwidth(2)
            file.setframerate(RATE)
            file.writeframes(np.concatenate(talk.hearing.audio).astype(np.int16).tobytes())

    stops = [turn for turn in turns if turn.kind == "stop" and not turn.invalid]
    checks["stop_stays_silent"] = (
        all(turn.first_audio is None and not turn.note for turn in stops) if stops else None
    )
    series = [turn for turn in turns if turn.kind in ("plain", "action", "known", "wake")]
    report: dict[str, Any] = {
        "series": summary(series),
        "by_kind": {
            kind: summary([turn for turn in series if turn.kind == kind])
            for kind in ("plain", "action", "known", "wake")
        },
        "warm_up": summary([turn for turn in turns if turn.kind in WARM_UP_KINDS]),
        "other": summary(
            [turn for turn in turns if turn.kind in ("owner_before", "guest", "owner_again", "interrupting")]
        ),
        "checks": checks,
        "conditions": {
            "rounds": rounds,
            "reply_timeout": REPLY_TIMEOUT_SECONDS,
            # The switches under test, as the core was started with them.
            "settings": {
                name: os.environ.get(f"PEBBO_{name}", "default")
                for name in ("SPEAK_FIRST_CLAUSE", "KEEP_GPU_AWAKE")
            },
            # Whatever else the core took over from this shell. Names only, a value can be private.
            "other_settings": sorted(name for name in os.environ if name.startswith("PEBBO_")),
        },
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
        heard = talk.first_event("phase:transcript", started)
        answering = None if heard is None else talk.first_event("bot-llm-started", heard)
    turn = Turn(kind="interrupting", voice=sentence.voice, said=sentence.text)
    first = None if answering is None else await talk.first_audible(answering, REPLY_TIMEOUT_SECONDS)
    last_old = talk.hearing.last_audible(started, answering if answering is not None else time.monotonic())
    if first is not None:
        turn.first_audio = round(first - speech_end, 3)
        await talk.quiet()
    end = time.monotonic()
    turn.phases = talk.phases(speech_end, first if first is not None else end)
    turn.heard = talk.heard(started, end)
    turn.reply = "" if answering is None else talk.texts(("says",), answering, end)
    turns.append(turn)
    stopped_after = None if last_old is None else round(last_old - speech_end, 3)
    print(f"  interrupting {turn.first_audio} s, old answer last heard {stopped_after} s after the sentence")
    # Without a silence between them, the old answer simply went on and was taken for the new one.
    old_ended = first is not None and (last_old is None or first - last_old >= STOPPED_SECONDS)
    return {
        "passed": bool(was_speaking and first is not None and old_ended),
        "pebbo_was_speaking": was_speaking,
        "old_answer_ended": old_ended,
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
        answered, strict = part["answered"], part["with_timeout"]
        counts = f"{part['turns']} turns, {part['missing']} without an answer, {part['invalid']} not counted"
        if "median" not in answered:
            print(f"{name:<24} {counts}")
            return
        print(
            f"{name:<24} answered: median {answered['median']:.2f} s, 90 % under {answered['p90']:.2f} s, "
            f"slowest {answered['max']:.2f} s, fastest {answered['min']:.2f} s ({answered['turns']} turns)"
        )
        print(
            f"{'':<24} every turn, silence as {strict['missing_counted_as']:.0f} s: "
            f"median {strict['median']:.2f} s, 90 % under {strict['p90']:.2f} s. {counts}"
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


async def run(
    run_dir: Path,
    clips: dict[tuple[str, str], Clip],
    speaker_model: Path | None,
    rounds: int,
    record: bool,
    command: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Start a core for this run, measure, and stop the core again whatever happens."""
    core = start(run_dir, speaker_model, command)
    try:
        print(f"Starting a core for this run in {run_dir} (its log is {core.log.name}) ...")
        await ready(core)
        return await measure(core, clips, rounds, run_dir / "replies.wav" if record else None)
    finally:
        stop(core)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    preparing = commands.add_parser("prepare", help="Speak the script's sentences with synthetic voices")
    preparing.add_argument("--clips", required=True, type=Path, help="Folder for the clips, outside the repo")
    running = commands.add_parser("run", help="Start a core for this run and measure it")
    running.add_argument("--clips", required=True, type=Path, help="The folder 'prepare' filled")
    running.add_argument(
        "--out",
        required=True,
        type=Path,
        help="A folder that does not exist yet, for this run's core and report",
    )
    running.add_argument(
        "--speaker-model",
        required=True,
        type=Path,
        help="The speaker model file, which is copied for the run",
    )
    running.add_argument("--rounds", type=int, default=3)
    running.add_argument("--record", action="store_true", help="Also keep Pebbo's audio as replies.wav")
    arguments = parser.parse_args()

    install_guard()
    if arguments.command == "prepare":
        made = prepare(wanted(), arguments.clips)
        print(f"Spoke {made} sentences into {arguments.clips}, {len(wanted()) - made} were already there.")
        return
    if arguments.rounds < 1:
        parser.error("--rounds must be at least 1")
    clips = load_clips(wanted(), arguments.clips)
    run_dir = fresh_folder(arguments.out)
    report = asyncio.run(run(run_dir, clips, arguments.speaker_model, arguments.rounds, arguments.record))
    print_report(report)
    with (run_dir / "report.json").open("x", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
    print(f"\nThe full report is in {run_dir / 'report.json'}.")


if __name__ == "__main__":
    main()
