"""The voice test tools stay on this computer, and the latency report counts honestly."""

import ast
import asyncio
import importlib
import json
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from aiortc import RTCPeerConnection
from aiortc.rtcicetransport import RTCIceGatherer

TOOLS = Path(__file__).resolve().parents[1] / "tools"


def tool(name: str) -> Any:
    """Load a script from ``core/tools`` the way Python does when the script is run."""
    if str(TOOLS) not in sys.path:
        sys.path.insert(0, str(TOOLS))
    return importlib.import_module(name)


local_client = tool("local_client")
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
    assert {"e2e_voice.py", "voice_latency.py", "local_client.py"} <= set(scripts)
    # Only local_client creates WebRTC connections, and it gives them no ICE servers.
    for name, used in scripts.items():
        assert name == "local_client.py" or "RTCPeerConnection" not in used, name
    # The WebRTC tools also leave every HTTP request to it: it checks the address and follows
    # no redirect.
    for name in ("e2e_voice.py", "voice_latency.py"):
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


@pytest.mark.parametrize(
    ("module", "arguments"),
    [
        ("voice_latency", ["--work", "clips", "--url", "http://192.0.2.10:8100"]),
        ("e2e_voice", ["script.json", "--url", "http://example.org:8100"]),
    ],
)
def test_the_tools_check_the_address_before_they_do_anything(
    module: str, arguments: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[str] = []
    script = tool(module)
    monkeypatch.setattr(script, "install_guard", lambda: started.append("guard"))
    monkeypatch.setattr(script.asyncio, "run", lambda *_arguments: started.append("run"))
    monkeypatch.setattr(sys, "argv", [module, *arguments])

    with pytest.raises(ValueError, match="core"):
        script.main()
    assert started == []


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
        assert 0 < main.index("local_url(") < main.index("install_guard()") < main.index("asyncio.run(")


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

    report = voice_latency.summary(turns)

    # A missing answer is not left out of the count, and the slowest turn is not averaged away.
    assert report["turns"] == 11 and report["missing"] == 1
    assert report["median"] == 1.45 and report["p90"] == 1.8 and report["max"] == 4.0 and report["min"] == 1.0
    assert report["phase_medians"] == {"transcript": 0.725}
    assert voice_latency.summary([turn("plain", "anna", "x")]) == {
        "turns": 1,
        "missing": 1,
        "phase_medians": {},
    }
    assert voice_latency.percentile([3.0, 1.0, 2.0], 0.5) == 2.0
    assert voice_latency.percentile([1.0], 0.9) == 1.0


def test_phases_are_taken_from_the_first_message_of_each_kind() -> None:
    talk = voice_latency.Conversation("http://127.0.0.1:8100")
    talk.events = [
        (9.0, "bot-llm-started", {}),  # the answer before
        (10.2, "user-transcription", {"text": "Wie", "final": False}),
        (11.4, "user-transcription", {"text": "Wie geht es dir?", "final": True}),
        (11.5, "user-stopped-speaking", {}),
        (11.6, "bot-llm-started", {}),
        (12.0, "bot-llm-text", {"text": "Gut"}),
        (12.1, "bot-llm-text", {"text": ", danke"}),
        (12.6, "bot-started-speaking", {}),
        (14.0, "bot-tts-text", {"text": "Gut, danke!"}),
        (20.0, "bot-llm-started", {}),  # the answer after
    ]

    phases = talk.phases(clip_start=10.0, speech_end=11.0, until=12.8)

    assert phases == {
        "transcript": 0.4,
        "turn_ended": 0.5,
        "llm_started": 0.6,
        "llm_first_text": 1.0,
        "pebbo_speaking": 1.6,
    }
    assert talk.heard(10.0, 13.0) == "Wie geht es dir?"
    assert talk.first_event("bot-llm-started", 11.4) == 11.6 and talk.speaking()
    assert talk.texts(("bot-tts-text",), 11.0) == "Gut, danke!"


def test_the_speakers_never_use_pebbos_own_voice(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="voice"):
        voice_latency.synthesise([("vera", "Hallo Pebbo.")], tmp_path)
    assert list(tmp_path.iterdir()) == []
    assert not {voice_latency.OWNER_VOICE, voice_latency.GUEST_VOICE} & voice_latency.PEBBO_VOICES
    assert voice_latency.OWNER_VOICE != voice_latency.GUEST_VOICE


def test_the_latency_tool_only_uses_a_core_without_people(monkeypatch: pytest.MonkeyPatch) -> None:
    people: list[dict[str, Any]] = []
    calls: list[tuple[str, str]] = []

    async def request(_url: str, path: str, method: str = "GET", body: Any = None) -> Any:
        calls.append((method, path))
        if method == "POST":
            people.append({"id": 7, **body})
            return people[-1]
        return list(people)

    monkeypatch.setattr(voice_latency, "request_json", request)
    url = "http://127.0.0.1:8100"

    # A fresh core gets the synthetic owner, and a second run finds her again.
    assert asyncio.run(voice_latency.become_owner(url)) == 7
    assert people == [{"id": 7, "name": "Sara", "role": "owner"}]
    assert asyncio.run(voice_latency.become_owner(url)) == 7 and len(people) == 1
    # A core that knows anyone else is somebody's real Pebbo: nothing is created there.
    people[:] = [{"id": 1, "name": "Alex", "role": "owner"}]
    calls.clear()
    with pytest.raises(RuntimeError, match="fresh"):
        asyncio.run(voice_latency.become_owner(url))
    assert calls == [("GET", "/api/control/people")]
