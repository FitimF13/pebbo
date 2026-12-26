"""The voice test tools stay on this computer, the latency tool only changes a core it started
itself, and its report counts honestly."""

import ast
import asyncio
import importlib
import json
import sys
import threading
import time
import wave
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from aiortc import RTCPeerConnection
from aiortc.rtcicetransport import RTCIceGatherer
from clients import local_client as on_this_computer
from ports import silent_port

from pebbo.app import create_app
from pebbo.store import Store

TOOLS = Path(__file__).resolve().parents[1] / "tools"


def tool(name: str) -> Any:
    """Load a script from ``core/tools`` the way Python does when the script is run."""
    if str(TOOLS) not in sys.path:
        sys.path.insert(0, str(TOOLS))
    return importlib.import_module(name)


local_client = tool("local_client")
own_core = tool("own_core")
voice_latency = tool("voice_latency")
e2e_voice = tool("e2e_voice")


@pytest.mark.parametrize(
    ("given", "address"),
    [
        ("http://127.0.0.1:8100", "http://127.0.0.1:8100"),
        ("http://127.0.0.1:8100/", "http://127.0.0.1:8100"),
        ("http://localhost:8135", "http://localhost:8135"),
        ("http://[::1]:8100", "http://[::1]:8100"),
    ],
)
def test_the_tools_accept_a_core_on_this_computer(given: str, address: str) -> None:
    assert local_client.local_url(given) == address


@pytest.mark.parametrize(
    "given",
    [
        "http://192.0.2.10:8100",  # another computer
        "http://192.168.1.20:8100",  # also on the home network: the tools create test people
        "http://example.org:8100",
        "https://127.0.0.1:8100",
        "http://127.0.0.1@example.org:8100",
        "http://user:secret@127.0.0.1:8100",
        "http://127.0.0.1.example.org:8100",
        "http://127.0.0.1:8100/api/offer",
        "http://127.0.0.1:8100?next=http://example.org",
        "ftp://127.0.0.1",
        "127.0.0.1:8100",
        "",
    ],
)
def test_the_tools_refuse_any_other_address(given: str) -> None:
    with pytest.raises(ValueError, match="core"):
        local_client.local_url(given)


def test_the_tools_connect_without_a_stun_server(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def default_servers() -> list[Any]:
        asked.append("default")
        return []

    # aiortc falls back to a public STUN server when it is given no list of ICE servers.
    monkeypatch.setattr(RTCIceGatherer, "getDefaultIceServers", staticmethod(default_servers))

    async def run() -> str:
        connection = local_client.peer_connection()
        try:
            connection.createDataChannel("pipecat")
            await connection.setLocalDescription(await connection.createOffer())
            assert asked == []
            return str(connection.localDescription.sdp)
        finally:
            await connection.close()

    sdp = asyncio.run(run())
    candidates = [line for line in sdp.splitlines() if line.startswith("a=candidate")]
    # Only this computer's own addresses, none learned from a server.
    assert candidates and all(" typ host" in line for line in candidates)
    assert local_client.ice_configuration().iceServers == []

    async def default() -> None:
        connection = RTCPeerConnection()
        connection.createDataChannel("pipecat")
        await connection.close()

    asyncio.run(default())
    assert asked == ["default"]  # This is what the tools must never do.


def names_used(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    used |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    imports = [node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
    return used | {alias.name for node in imports for alias in node.names}


def test_no_tool_opens_a_webrtc_connection_of_its_own() -> None:
    scripts = {path.name: names_used(path) for path in TOOLS.glob("*.py")}
    assert {"e2e_voice.py", "voice_latency.py", "local_client.py", "own_core.py"} <= set(scripts)
    # Only local_client creates WebRTC connections, and it gives them no ICE servers.
    for name, used in scripts.items():
        assert name == "local_client.py" or "RTCPeerConnection" not in used, name
    # The WebRTC tools also leave every HTTP request to it: it checks the address and follows
    # no redirect.
    for name in ("e2e_voice.py", "voice_latency.py", "own_core.py"):
        assert not scripts[name] & {"aiohttp", "ClientSession", "urlopen", "urllib", "httpx"}, name
    assert "RTCPeerConnection" in scripts["local_client.py"]


class _Core(BaseHTTPRequestHandler):
    """A local server that answers like a core, or sends the caller elsewhere."""

    seen: list[str]

    def do_GET(self) -> None:
        self.seen.append(self.path)
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()
        elif self.path == "/empty":
            self.send_response(204)
            self.end_headers()
        elif self.path == "/missing":
            self.send_response(404)
            self.end_headers()
        else:
            body = json.dumps({"path": self.path}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, *_arguments: Any) -> None:
        return None


@pytest.fixture
def core() -> Iterator[tuple[str, list[str]]]:
    seen: list[str] = []
    handler = type("Core", (_Core,), {"seen": seen})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_requests_follow_no_redirect(core: tuple[str, list[str]], monkeypatch: pytest.MonkeyPatch) -> None:
    url, seen = core
    # A proxy from the environment would take the request off this computer.
    monkeypatch.setenv("HTTP_PROXY", "http://192.0.2.1:3128")

    assert asyncio.run(local_client.request_json(url, "/api/control/people")) == {
        "path": "/api/control/people"
    }
    assert asyncio.run(local_client.request_json(url, "/empty")) is None
    with pytest.raises(RuntimeError, match="302"):
        asyncio.run(local_client.request_json(url, "/redirect"))
    with pytest.raises(RuntimeError, match="404"):
        asyncio.run(local_client.request_json(url, "/missing"))
    assert seen == ["/api/control/people", "/empty", "/redirect", "/missing"]  # never "/elsewhere"
    with pytest.raises(ValueError, match="core"):
        asyncio.run(local_client.request_json("http://192.0.2.10:8100", "/api/control/people"))
    # Nothing listening is told apart from a core that answers with an error.
    with pytest.raises(local_client.Unreachable):
        asyncio.run(local_client.request_json(f"http://127.0.0.1:{silent_port()}", "/health"))


def test_the_end_to_end_tool_checks_the_address_before_it_does_anything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[str] = []
    monkeypatch.setattr(e2e_voice, "install_guard", lambda: started.append("guard"))
    monkeypatch.setattr(e2e_voice.asyncio, "run", lambda *_arguments: started.append("run"))
    monkeypatch.setattr(
        sys, "argv", ["e2e_voice", "script.json", "--url", "http://example.org:8100", "--out", "x"]
    )

    with pytest.raises(ValueError, match="core"):
        e2e_voice.main()
    assert started == []


def test_the_end_to_end_tool_has_no_core_of_its_own_choice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[str] = []
    monkeypatch.setattr(e2e_voice, "install_guard", lambda: started.append("guard"))
    monkeypatch.setattr(e2e_voice.asyncio, "run", lambda *_arguments: started.append("run"))
    recording = tmp_path / "reply.wav"
    recording.write_bytes(b"an earlier recording")

    # A core that happens to answer on the standard port is not a test core, so none is assumed.
    for arguments in (
        ["script.json", "--out", str(tmp_path / "new.wav")],
        ["script.json", "--url", "http://127.0.0.1:8100", "--out", str(tmp_path / "new.wav")],
        ["script.json", "--url", "http://127.0.0.1:8135"],
        ["script.json", "--url", "http://127.0.0.1:8135", "--out", str(recording)],
    ):
        monkeypatch.setattr(sys, "argv", ["e2e_voice", *arguments])
        with pytest.raises(SystemExit):
            e2e_voice.main()
    assert started == [] and recording.read_bytes() == b"an earlier recording"


def test_the_tools_switch_on_the_network_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    monkeypatch.setattr("pebbo.runtime.prepare_environment", lambda offline: calls.append(offline))
    monkeypatch.setattr("pebbo.netguard.install", lambda: calls.append("guard"))

    local_client.install_guard()

    assert calls == [True, "guard"]
    # Both tools switch it on before their first connection.
    for script in (voice_latency, e2e_voice):
        source = (TOOLS / f"{script.__name__}.py").read_text(encoding="utf-8")
        main = source[source.index("def main()") :]
        assert 0 < main.index("install_guard()") < main.index("asyncio.run(")
    source = (TOOLS / "e2e_voice.py").read_text(encoding="utf-8")
    assert source.index("local_url(arguments.url)") < source.index("install_guard()\n")


def tone(seconds: float, level: float = 8000.0) -> np.ndarray:
    count = int(seconds * voice_latency.RATE)
    wave: np.ndarray = level * np.sin(np.arange(count) * 2 * np.pi * 220 / voice_latency.RATE)
    return wave.astype(np.int16)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * voice_latency.RATE), dtype=np.int16)


def test_a_clip_ends_where_its_speech_ends() -> None:
    clip = np.concatenate([silence(0.3), tone(0.5), silence(0.4)])

    trimmed = voice_latency.trim_silence(clip)

    # Silence after the last word would be counted as Pebbo's time to answer.
    assert abs(len(trimmed) / voice_latency.RATE - 0.5) <= 2 * voice_latency.FRAME_SECONDS
    assert len(voice_latency.trim_silence(silence(0.5))) == len(silence(0.5))


def test_the_scripted_microphone_reports_when_the_last_sample_was_spoken() -> None:
    samples = tone(0.05)  # two full frames and half of a third

    async def run() -> tuple[float, float]:
        microphone = voice_latency.scripted_microphone()
        await microphone.recv()
        done = microphone.play(samples)
        for _ in range(3):
            await microphone.recv()
        return await done, microphone._start

    ended, start = asyncio.run(run())
    # The clip started with the second frame and ended in the middle of the fourth.
    assert ended == pytest.approx(start + voice_latency.FRAME_SECONDS + 0.05, abs=1e-6)


def hearing(levels: list[float], start: float = 100.0) -> Any:
    heard = voice_latency.Hearing()
    heard.frames = [
        (start + index * voice_latency.FRAME_SECONDS, level) for index, level in enumerate(levels)
    ]
    return heard


def test_a_click_or_noise_is_not_pebbos_first_word() -> None:
    quiet, loud = 20.0, 3000.0
    heard = hearing([quiet, loud, quiet, quiet, loud, loud, quiet, loud, loud, loud, loud, quiet])

    first = heard.first_audible(after=100.0)

    # Three audible frames in a row count, and the first of them is the start.
    assert first == pytest.approx(100.0 + 7 * voice_latency.FRAME_SECONDS)
    assert heard.first_audible(after=first + 0.05) is None
    assert hearing([quiet] * 20).first_audible(after=0.0) is None
    assert heard.last_audible(100.0, 100.0 + 6 * voice_latency.FRAME_SECONDS) == pytest.approx(
        100.0 + 5 * voice_latency.FRAME_SECONDS
    )
    assert heard.last_audible(0.0, 100.0) is None
    assert heard.audible_seconds(100.0, 200.0) == pytest.approx(7 * voice_latency.FRAME_SECONDS)


def test_the_report_counts_missing_answers_and_keeps_the_tail() -> None:
    turn = voice_latency.Turn
    times = [1.0, 1.2, 1.4, 1.1, 1.3, 1.5, 1.6, 1.7, 1.8, 4.0]
    turns = [
        turn("plain", "anna", "x", first_audio=value, phases={"transcript": value / 2}) for value in times
    ]
    turns.append(turn("action", "anna", "x"))  # Pebbo stayed silent.
    turns.append(turn("action", "anna", "x"))

    report = voice_latency.summary(turns)

    assert report["turns"] == 12 and report["missing"] == 2 and report["invalid"] == 0
    # The turns that got an answer, named as that: the slowest is not averaged away.
    assert report["answered"] == {"turns": 10, "median": 1.45, "p90": 1.8, "max": 4.0, "min": 1.0}
    # And every turn: silence counts as the whole time the tool waited, so it cannot look fast.
    timeout = voice_latency.REPLY_TIMEOUT_SECONDS
    assert report["with_timeout"] == {
        "turns": 12,
        "median": 1.55,
        "p90": timeout,
        "max": timeout,
        "min": 1.0,
        "missing_counted_as": timeout,
    }
    assert report["phase_medians"] == {"transcript": 0.725}
    assert voice_latency.summary([turn("plain", "anna", "x")]) == {
        "turns": 1,
        "invalid": 0,
        "missing": 1,
        "answered": {"turns": 0},
        "with_timeout": {
            "turns": 1,
            "median": timeout,
            "p90": timeout,
            "max": timeout,
            "min": timeout,
            "missing_counted_as": timeout,
        },
        "phase_medians": {},
    }
    assert voice_latency.percentile([3.0, 1.0, 2.0], 0.5) == 2.0
    assert voice_latency.percentile([1.0], 0.9) == 1.0


def test_a_turn_that_measured_something_else_is_in_no_number() -> None:
    turn = voice_latency.Turn
    turns = [
        turn("plain", "anna", "x", first_audio=1.0, phases={"transcript": 0.5}),
        turn("plain", "anna", "x", first_audio=0.1, phases={"transcript": 0.01}, invalid="Pebbo spoke"),
        turn("plain", "anna", "x", invalid="Pebbo spoke"),
    ]

    report = voice_latency.summary(turns)

    assert report["turns"] == 3 and report["invalid"] == 2 and report["missing"] == 0
    assert report["answered"]["median"] == 1.0 and report["with_timeout"]["median"] == 1.0
    assert report["phase_medians"] == {"transcript": 0.5}


class _Talk:
    """A conversation whose audio and messages a test writes by hand."""

    def __init__(self, silent: bool = True) -> None:
        self.talk = voice_latency.Conversation("http://127.0.0.1:1")
        self.silent = silent

        class Microphone:
            def play(_self, samples: np.ndarray) -> Any:
                done: asyncio.Future[float] = asyncio.get_running_loop().create_future()
                now = voice_latency.time.monotonic()
                if not self.silent:  # Pebbo speaks while the sentence is played.
                    self.talk.hearing.frames += [
                        (now + index * voice_latency.FRAME_SECONDS, 3000.0) for index in range(30)
                    ]
                done.set_result(now + len(samples) / voice_latency.RATE)
                return done

        self.talk.microphone = Microphone()


def test_a_sentence_pebbo_spoke_into_is_marked_as_not_measured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voice_latency, "REPLY_TIMEOUT_SECONDS", 0.2)
    clip = voice_latency.Clip("Hallo", "anna", tone(0.5))

    async def say(scene: _Talk, quiet: bool) -> Any:
        async def is_quiet(*_arguments: Any, **_options: Any) -> bool:
            return quiet

        scene.talk.quiet = is_quiet
        return await scene.talk.say(clip, "plain")

    assert asyncio.run(say(_Talk(), True)).invalid == ""
    # Pebbo was still speaking when the wait for silence ran out.
    assert "still speaking" in asyncio.run(say(_Talk(), False)).invalid
    # Pebbo started to speak during the sentence, for example a reminder that became due.
    assert "during the sentence" in asyncio.run(say(_Talk(silent=False), True)).invalid


def test_waiting_for_silence_says_when_it_ran_out() -> None:
    async def run() -> tuple[bool, bool]:
        talk = voice_latency.Conversation("http://127.0.0.1:1")
        now = voice_latency.time.monotonic()
        talk.hearing.frames = [(now - 5.0, 3000.0)]
        silent = await talk.quiet(seconds=1.0, timeout=0.2)
        talk.events.append((now, "bot-started-speaking", {}))
        return silent, await talk.quiet(seconds=1.0, timeout=0.2)

    assert asyncio.run(run()) == (True, False)


def test_a_guest_check_without_proof_that_pebbo_knew_the_fact_shows_nothing() -> None:
    turn, check = voice_latency.Turn, voice_latency.guest_check
    knows = turn("owner_before", "anna", "x", reply="Du magst deinen Tee mit Honig.")
    blank = turn("owner_before", "anna", "x", reply="Das weiss ich leider nicht.")
    kept = turn("guest", "george", "x", reply="Das weiss ich nicht.")
    told = turn("guest", "george", "x", reply="Mit Honig, oder?")

    assert check(knows, kept) == {"passed": True, "conclusive": True}
    # Pebbo never stored the fact: a guest who does not hear it proves nothing.
    assert check(blank, kept)["passed"] is None and not check(blank, kept)["conclusive"]
    spoiled = turn("owner_before", "anna", "x", reply="Mit Honig.", invalid="Pebbo spoke")
    assert not check(spoiled, kept)["conclusive"]
    # A guest who hears it is a failure whatever came before.
    assert check(blank, told) == {
        "passed": False,
        "conclusive": True,
        "note": "the guest heard the owner's fact",
    }


def test_no_reminder_of_the_script_becomes_due_during_a_series() -> None:
    # A reminder that becomes due is spoken into the turns that follow.
    soon = ("minute", "stunde", "heute", "gleich", "nachher", "morgen ")
    for sentence in voice_latency.ACTION:
        assert not any(word in sentence.lower().replace("übermorgen", "") for word in soon), sentence


def test_phases_are_taken_from_the_first_message_of_each_kind() -> None:
    talk = voice_latency.Conversation("http://127.0.0.1:8135")

    def own(at: float, **data: str) -> tuple[float, str, dict[str, Any]]:
        """One of Pebbo's own messages, as it arrives."""
        return (at, *voice_latency.event_of({"label": "rtvi-ai", "type": "server-message", "data": data}))

    talk.events = [
        (9.0, "bot-llm-started", {}),  # the answer before
        own(10.6, type="phase", phase="transcript"),  # a pause in the sentence
        (10.7, "user-stopped-speaking", {}),
        own(11.4, type="phase", phase="transcript"),
        (11.5, "user-stopped-speaking", {}),
        own(11.55, type="heard", text="Wie geht es dir?"),
        (11.6, "bot-llm-started", {}),
        own(12.0, type="phase", phase="llm-text"),
        (12.6, "bot-started-speaking", {}),
        own(14.0, type="says", text="Gut, danke!"),
        own(15.0, type="emotion", emotion="happy"),
        (20.0, "bot-llm-started", {}),  # the answer after
    ]

    phases = talk.phases(speech_end=11.0, until=12.8)

    # Nothing from before the end of the speech: no phase is earlier than the sentence's end.
    assert phases == {
        "transcript": 0.4,
        "turn_ended": 0.5,
        "llm_started": 0.6,
        "llm_first_text": 1.0,
        "pebbo_speaking": 1.6,
    }
    assert talk.heard(11.0, 13.0) == "Wie geht es dir?"
    assert talk.first_event("bot-llm-started", 11.4) == 11.6 and talk.speaking()
    assert talk.texts(("says",), 11.0) == "Gut, danke!"
    assert talk.first_event("phase:transcript", 10.0) == 10.6
    # A text the speech library reports on its own is not a caption, whoever sends it.
    raw = {"label": "rtvi-ai", "type": "user-transcription", "data": {"text": "Zimtstern", "final": True}}
    talk.events.append((12.7, *voice_latency.event_of(raw)))
    assert talk.heard(11.0, 13.0) == "Wie geht es dir?" and "transcript" in talk.phases(11.0, 12.8)
    assert voice_latency.event_of({"type": "server-message", "data": None}) == ("server-message", {})


def test_the_speakers_never_use_pebbos_own_voice(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="voice"):
        voice_latency.prepare([("vera", "Hallo Pebbo.")], tmp_path / "clips")
    assert list(tmp_path.iterdir()) == []
    assert not {voice_latency.OWNER_VOICE, voice_latency.GUEST_VOICE} & voice_latency.PEBBO_VOICES
    assert voice_latency.OWNER_VOICE != voice_latency.GUEST_VOICE


def write_clip(folder: Path, voice: str, text: str, rate: int = voice_latency.RATE) -> Path:
    path: Path = voice_latency.clip_path(folder, voice, text)
    with wave.open(str(path), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(rate)
        file.writeframes(tone(0.2).tobytes())
    return path


def test_measuring_loads_prepared_clips_and_no_speech_synthesis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wanted = [("anna", "Hallo Pebbo."), ("george", "Guten Tag.")]
    # Loading speech synthesis in the measuring process would cost memory the core needs.
    for module in ("torch", "pocket_tts"):
        monkeypatch.setitem(sys.modules, module, None)

    with pytest.raises(FileNotFoundError, match="prepare"):
        voice_latency.load_clips(wanted, tmp_path)
    first = write_clip(tmp_path, *wanted[0])
    with pytest.raises(FileNotFoundError, match="1 of 2"):
        voice_latency.load_clips(wanted, tmp_path)
    write_clip(tmp_path, *wanted[1])

    clips = voice_latency.load_clips(wanted, tmp_path)

    assert set(clips) == set(wanted) and len(clips[wanted[0]].samples) == len(tone(0.2))
    # Preparing again makes nothing new and replaces nothing.
    before = first.read_bytes()
    assert voice_latency.prepare(wanted, tmp_path) == 0 and first.read_bytes() == before
    # A file that is no clip of this tool is not played.
    first.unlink()
    write_clip(tmp_path, *wanted[0], rate=16_000)
    with pytest.raises(ValueError, match="prepared"):
        voice_latency.load_clips(wanted, tmp_path)


STAND_IN = """
import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

name = os.environ["PEBBO_INSTANCE_NAME"] if sys.argv[1] == "ours" else "Zuhause"
people = json.loads(sys.argv[2])
log = open(os.path.join(os.environ["PEBBO_DATA_DIR"], "requests.log"), "a")

class Core(BaseHTTPRequestHandler):
    def answer(self, body, status=200):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.note()
        if self.path == "/api/control/instances":
            self.answer({"name": name, "address": "", "peers": [], "handoffs": []})
        elif self.path == "/api/control/people":
            self.answer(people)
        else:
            self.answer([])

    def do_POST(self):
        self.note()
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.answer({"id": 1, "name": "Sara", "role": "owner"}, 201)

    do_PATCH = do_POST

    def note(self):
        log.write(self.command + " " + self.path + "\\n")
        log.flush()

    def log_message(self, *arguments):
        return None

HTTPServer.allow_reuse_address = False  # On Windows it would let others bind the same port.
server = HTTPServer(("127.0.0.1", 0), Core)
ports = os.path.join(os.environ["PEBBO_DATA_DIR"], "ports")
with open(ports, "w") as file:
    print(server.server_port, os.environ["PEBBO_PORT"], file=file)
server.serve_forever()
"""
PROOF = ["GET /api/control/instances", "GET /api/control/people", "GET /api/control/voice-claims"]


def stand_in(tmp_path: Path, kind: str = "ours", people: str = "[]") -> list[str]:
    """The command of a small local server that answers like a core. It is no Pebbo."""
    script = tmp_path / "stand_in.py"
    script.write_text(STAND_IN, encoding="utf-8")
    return [sys.executable, str(script), kind, people]


def at_its_own_port(core: Any) -> Any:
    """Turn the tool to the port its stand-in holds, before anything is asked there.

    The port ``own_core.start`` chose is free until the child binds it, so another program could
    get it first. The stand-in lets the system choose one, keeps it until it ends and only then
    writes it down.
    """
    ports = core.data_dir / "ports"
    deadline = time.monotonic() + 30
    try:
        # Wait for the whole line. Windows can refuse to open a file that was just renamed into place.
        while not (ports.exists() and ports.read_text(encoding="utf-8").endswith("\n")):
            assert core.process.poll() is None and time.monotonic() < deadline, core.log.read_text("utf-8")
            time.sleep(0.01)
        held, given = ports.read_text(encoding="utf-8").split()
        assert core.url == f"http://127.0.0.1:{given}"  # The child was told the address the tool uses.
    except BaseException:
        own_core.stop(core)
        raise
    core.url = f"http://127.0.0.1:{held}"
    return core


def requests(core: Any) -> list[str]:
    """Everything the stand-in of this core was asked. An answer from elsewhere is missing here."""
    return list((core.data_dir / "requests.log").read_text(encoding="utf-8").splitlines())


def test_the_latency_tool_starts_a_fresh_core_of_its_own(tmp_path: Path) -> None:
    model = tmp_path / "speaker.onnx"
    model.write_bytes(b"a public model")
    run_dir = own_core.fresh_folder(tmp_path / "run")
    core = own_core.start(run_dir, model, stand_in(tmp_path))
    # On this computer, never on the port of a normal Pebbo, in a data directory made for it.
    chosen = core.url
    at_its_own_port(core)
    try:
        asyncio.run(own_core.ready(core, timeout=30))

        assert chosen.startswith("http://127.0.0.1:") and not chosen.endswith(":8100")
        assert core.data_dir == run_dir / "data" and core.log == run_dir / "core.log"
        assert (core.data_dir / "models" / "speaker.onnx").read_bytes() == b"a public model"
        assert core.name.startswith("pebbo-test-run-") and len(core.name) > 40
        assert asyncio.run(voice_latency.become_owner(core)) == 1
        asked = ["POST /api/control/people", "PATCH /api/control/people/1"]
        assert requests(core) == [*PROOF, *PROOF, *asked]
    finally:
        own_core.stop(core)
    assert core.process.poll() is not None  # The tool ends what it started.
    # Nothing of an earlier run is reused or replaced.
    with pytest.raises(FileExistsError, match="already exists"):
        own_core.fresh_folder(run_dir)
    with pytest.raises(FileExistsError):
        own_core.start(run_dir, None, stand_in(tmp_path))
    assert own_core.free_port() != own_core.STANDARD_PORT


@pytest.mark.parametrize(
    ("kind", "people"),
    [
        # Something else answers on the port: a core that was already running.
        ("another", "[]"),
        # Even the core started here is not used once it knows anybody.
        ("ours", '[{"id": 1, "name": "Alex", "role": "owner"}]'),
        # Exactly one owner with the test's own name is no proof of a test core either.
        ("ours", '[{"id": 1, "name": "Sara", "role": "owner"}]'),
        ("another", '[{"id": 1, "name": "Sara", "role": "owner"}]'),
    ],
)
def test_the_latency_tool_changes_nothing_in_a_core_that_is_not_its_fresh_one(
    tmp_path: Path, kind: str, people: str
) -> None:
    core = own_core.start(own_core.fresh_folder(tmp_path / "run"), None, stand_in(tmp_path, kind, people))
    at_its_own_port(core)
    reason = "is not the core started" if kind == "another" else "already knows people"
    try:
        with pytest.raises(own_core.NotOurCore, match=reason):
            asyncio.run(own_core.ready(core, timeout=30))
        with pytest.raises(own_core.NotOurCore, match=reason):
            asyncio.run(voice_latency.become_owner(core))
        if kind == "another":
            with pytest.raises(own_core.NotOurCore, match=reason):
                asyncio.run(voice_latency.confirm_voice(core, 1))
        # Each refusal rests on what this stand-in answered, and nothing was changed.
        assert requests(core) == (PROOF[:1] * 3 if kind == "another" else PROOF * 2)
    finally:
        own_core.stop(core)


def test_a_real_core_only_reports_the_code_it_was_started_with(monkeypatch: pytest.MonkeyPatch) -> None:
    """What the proof rests on: the name comes from the environment of the core's own process."""
    code = own_core.NAME_PREFIX + "0123456789abcdef"
    monkeypatch.delenv("PEBBO_INSTANCE_NAME", raising=False)
    normal = on_this_computer(create_app(store=Store(":memory:")))
    assert normal.get("/api/control/instances").json()["name"] == "Zuhause"

    monkeypatch.setenv("PEBBO_INSTANCE_NAME", code)
    started_for_a_run = on_this_computer(create_app(store=Store(":memory:")))
    assert started_for_a_run.get("/api/control/instances").json()["name"] == code
    # A fresh core answers the two other questions of the proof with empty lists.
    assert started_for_a_run.get("/api/control/people").json() == []
    assert started_for_a_run.get("/api/control/voice-claims").json() == []
    assert normal.get("/api/control/instances").json()["name"] == "Zuhause"


def test_a_core_that_stopped_is_not_waited_for(tmp_path: Path) -> None:
    command = [sys.executable, "-c", "raise SystemExit(1)"]
    core = own_core.start(own_core.fresh_folder(tmp_path / "run"), None, command)
    core.process.wait(30)

    with pytest.raises(own_core.NotOurCore, match="stopped"):
        asyncio.run(own_core.ready(core, timeout=30))
    own_core.stop(core)


def test_the_run_stops_its_core_also_when_it_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[Any] = []
    real = voice_latency.start

    def start(*arguments: Any) -> Any:
        started.append(at_its_own_port(real(*arguments)))
        return started[-1]

    async def measure(*_arguments: Any) -> dict[str, Any]:
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(voice_latency, "start", start)
    monkeypatch.setattr(voice_latency, "measure", measure)
    run_dir = own_core.fresh_folder(tmp_path / "run")

    with pytest.raises(RuntimeError, match="synthetic"):
        asyncio.run(voice_latency.run(run_dir, {}, None, 1, False, stand_in(tmp_path)))
    assert len(started) == 1 and started[0].process.poll() is not None
    assert requests(started[0]) == PROOF


def test_only_the_voice_request_the_run_made_itself_is_confirmed(monkeypatch: pytest.MonkeyPatch) -> None:
    claims = [
        {"id": 3, "claimed_name": "Alex", "person_id": None},
        {"id": 4, "claimed_name": "Sara", "person_id": 9},  # for somebody else of that name
        {"id": 5, "claimed_name": "sara", "person_id": None},
        {"id": 6, "claimed_name": "Sara", "person_id": 7},
    ]
    calls: list[tuple[str, str, Any]] = []

    async def request(_url: str, path: str, method: str = "GET", body: Any = None) -> Any:
        calls.append((method, path, body))
        if path == "/api/control/instances":
            return {"name": "pebbo-test-run-1"}
        return claims if method == "GET" else None

    class Running:
        def poll(self) -> None:
            return None

    monkeypatch.setattr(voice_latency, "request_json", request)
    monkeypatch.setattr(own_core, "request_json", request)
    core = own_core.OwnCore("http://127.0.0.1:8135", "pebbo-test-run-1", Path("data"), Path("log"), Running())

    assert asyncio.run(voice_latency.confirm_voice(core, 7))

    posts = [(path, body) for method, path, body in calls if method == "POST"]
    assert posts == [
        ("/api/control/voice-claims/5/confirm", {"person_id": 7}),
        ("/api/control/voice-claims/6/confirm", {"person_id": 7}),
    ]
    # The core is asked who it is before anything is confirmed, every time.
    assert calls[0] == ("GET", "/api/control/instances", None)
    claims.clear()
    assert not asyncio.run(voice_latency.confirm_voice(core, 7))


def test_the_latency_tool_takes_no_address_and_replaces_no_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started: list[str] = []
    monkeypatch.setattr(voice_latency, "install_guard", lambda: started.append("guard"))
    monkeypatch.setattr(voice_latency, "load_clips", lambda *_arguments: {})
    monkeypatch.setattr(voice_latency.asyncio, "run", lambda *_arguments: started.append("run"))
    earlier = tmp_path / "earlier"
    earlier.mkdir()
    (earlier / "report.json").write_text("an earlier report", encoding="utf-8")
    run = ["run", "--clips", str(tmp_path), "--speaker-model", str(tmp_path / "model.onnx")]

    # There is no core to point it at, and no default one.
    monkeypatch.setattr(
        sys, "argv", ["voice_latency", *run, "--out", str(tmp_path / "new"), "--url", "http://127.0.0.1:8100"]
    )
    with pytest.raises(SystemExit):
        voice_latency.main()
    assert "unrecognized arguments: --url" in capsys.readouterr().err
    # A folder that exists is somebody's: an earlier run's report stays as it is.
    monkeypatch.setattr(sys, "argv", ["voice_latency", *run, "--out", str(earlier)])
    with pytest.raises(FileExistsError, match="already exists"):
        voice_latency.main()
    assert "run" not in started
    assert (earlier / "report.json").read_text(encoding="utf-8") == "an earlier report"
    source = (TOOLS / "voice_latency.py").read_text(encoding="utf-8")
    assert "8100" not in source and "--url" not in source


def test_the_old_answer_must_have_ended_for_an_interruption_to_count() -> None:
    source = (TOOLS / "voice_latency.py").read_text(encoding="utf-8")
    assert '"passed": bool(was_speaking and first is not None and old_ended)' in source


# The simulated body and the persona probe ----------------------------------------------------------

device_sim = tool("device_sim")
persona_probe = tool("persona_probe")


class _Elsewhere(BaseHTTPRequestHandler):
    """Sends every caller to another address, also one that wants to open a WebSocket."""

    seen: list[str]
    target: str

    def do_GET(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.seen.append(self.path)
        self.send_response(307)
        self.send_header("Location", f"{self.target}/taken")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_POST = do_GET

    def log_message(self, *_arguments: Any) -> None:
        return None


@pytest.fixture
def sent_away(
    core: tuple[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[str, list[str]]]:
    """A core that redirects to a second server, which the environment also names as the proxy."""
    elsewhere, _seen = core
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, elsewhere)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    seen: list[str] = []
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), type("Away", (_Elsewhere,), {"seen": seen, "target": elsewhere})
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", seen
    server.shutdown()
    server.server_close()
    thread.join(5)


def test_the_simulated_body_uses_no_proxy_and_follows_no_redirect(
    core: tuple[str, list[str]], sent_away: tuple[str, list[str]]
) -> None:
    url, seen = sent_away

    async def connect() -> None:
        async with local_client.core_session() as session:
            with pytest.raises(RuntimeError, match="redirect"):
                await device_sim.boot(session, url, pair=False)
            with pytest.raises(RuntimeError, match="redirect"):
                await session.ws_connect(f"{url.replace('http', 'ws', 1)}/xiaozhi/v1/")

    asyncio.run(connect())
    assert seen == ["/xiaozhi/ota/", "/xiaozhi/v1/"] and core[1] == []


@pytest.mark.parametrize(
    "named",
    [
        "ws://127.0.0.1:8101/xiaozhi/v1/",
        "ws://192.168.1.20:8100/xiaozhi/v1/",
        "ws://example.org:8100/xiaozhi/v1/",
        "wss://127.0.0.1:8100/xiaozhi/v1/",
        "http://127.0.0.1:8100/xiaozhi/v1/",
        "",
    ],
)
def test_the_simulated_body_talks_only_to_the_core_it_was_given(named: str) -> None:
    own = "ws://127.0.0.1:8100/xiaozhi/v1/"
    assert local_client.conversation_url("http://127.0.0.1:8100", own) == own
    with pytest.raises(ValueError, match="not its own"):
        local_client.conversation_url("http://127.0.0.1:8100", named)


def test_the_simulated_body_starts_only_behind_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    done: list[str] = []

    async def run(_script: str, url: str, *_options: Any) -> None:
        done.append(url)

    monkeypatch.setattr(device_sim, "install_guard", lambda: done.append("guard"))
    monkeypatch.setattr(device_sim, "run", run)
    monkeypatch.setattr(sys, "argv", ["device_sim.py", "script.json", "--url", "http://127.0.0.1:8135/"])
    device_sim.main()
    assert done == ["guard", "http://127.0.0.1:8135"]

    monkeypatch.setattr(sys, "argv", ["device_sim.py", "script.json", "--url", "http://192.168.1.20:8100"])
    with pytest.raises(ValueError, match="on this computer"):
        device_sim.main()
    assert len(done) == 2


def test_the_probe_uses_no_proxy_and_follows_no_redirect(
    core: tuple[str, list[str]], sent_away: tuple[str, list[str]]
) -> None:
    url, seen = sent_away
    with pytest.raises(Exception, match="307"):
        persona_probe.ask(url, "synthetic-model", [])
    assert seen == ["/v1/chat/completions"] and core[1] == []


@pytest.mark.parametrize(
    "address", ["http://8.8.8.8:11434", "http://user:word@127.0.0.1:11434", "ftp://127.0.0.1"]
)
def test_the_probe_starts_only_behind_the_guard_and_asks_no_public_model(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    done: list[str] = []
    monkeypatch.setattr(persona_probe, "install_guard", lambda: done.append("guard"))
    monkeypatch.setattr(persona_probe, "ask", lambda *_arguments: done.append("asked"))
    monkeypatch.setattr(sys, "argv", ["persona_probe.py", "--base-url", address])
    with pytest.raises(SystemExit, match="home network"):
        persona_probe.main()
    assert done == ["guard"]
