"""Addresses an earlier version stored: checked again before every use, and corrected by the owner.

Every service here is a stand-in on 127.0.0.1 with a port of its own, every instance a synthetic
one in a fresh directory, and the core is the real application behind its access rules.
"""

from __future__ import annotations

import builtins
import contextlib
import errno
import io
import json
import os
import socket
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import uvicorn
from clients import local_client
from fastapi import FastAPI
from fastapi.testclient import TestClient
from loguru import logger
from ports import silent_port

from pebbo import netguard, settings
from pebbo.__main__ import main
from pebbo.access import SERVER_OPTIONS, LocalAccess
from pebbo.app import create_app
from pebbo.compute_api import compute_router
from pebbo.config import VoiceConfig
from pebbo.models_router import ComputeDevice, ModelRouter
from pebbo.setup import doctor, speech
from pebbo.setup.home import SetupError
from pebbo.setup.models import prepare_language_model
from pebbo.setup.report import command, redact
from pebbo.store import Store

MODEL = "synthetic-model"
# Every address of a computer at once. Only ever compared or stored here, never listened on.
EVERYWHERE = "0.0.0.0"  # noqa: S104
SECRET = "synthetic-marker"  # noqa: S105 (a fake password)


class Worker:
    """Stands in for the Ollama of a compute device and records every request it gets."""

    def __init__(self) -> None:
        self.requests: list[str] = []
        worker = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                worker.requests.append(self.path)
                body = json.dumps({"data": [{"id": MODEL}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_port
        self.url = f"http://127.0.0.1:{self.port}/v1"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)


@pytest.fixture
def worker() -> Iterator[Worker]:
    service = Worker()
    yield service
    service.close()


@pytest.fixture
def lookups(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The host names someone asked the name service for. ``worker.test`` is the stand-in."""
    asked: list[str] = []
    lookup = socket.getaddrinfo

    def record(host: Any, *arguments: Any, **options: Any) -> Any:
        if host == "worker.test":
            asked.append(host)
            host = "127.0.0.1"
        return lookup(host, *arguments, **options)

    monkeypatch.setattr(socket, "getaddrinfo", record)
    return asked


@pytest.fixture
def log() -> Iterator[io.StringIO]:
    lines = io.StringIO()
    sink = logger.add(lines, level="DEBUG")
    yield lines
    with contextlib.suppress(ValueError):  # A command removes every sink for its own report.
        logger.remove(sink)


@pytest.fixture(autouse=True)
def clean_process() -> Iterator[None]:
    """Commands change the environment and install the guard for their whole process."""
    before = dict(os.environ)
    for name in [name for name in os.environ if name.startswith("PEBBO_")]:
        del os.environ[name]
    yield
    os.environ.clear()
    os.environ.update(before)
    netguard.uninstall()
    logger.remove()  # A command may have added this test's own standard error.


def this_computer() -> ComputeDevice:
    return ComputeDevice(0, "Dieser Rechner", f"http://127.0.0.1:{silent_port()}/v1", MODEL, 0)


def store_as_before(store: Store, address: str, name: str = "Worker") -> int:
    """Store a compute device the way an earlier version did, without today's check of the address."""
    with store._lock, store._db:
        cursor = store._db.execute(
            "INSERT INTO compute_devices (name, base_url, model, position, created_at) "
            "VALUES (?, ?, ?, 1, 0)",
            (name, address, MODEL),
        )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def stored_address(store: Store, device_id: int) -> str:
    with store._lock:
        row = store._db.execute("SELECT base_url FROM compute_devices WHERE id = ?", (device_id,)).fetchone()
    return str(row["base_url"])


# What an earlier version accepted and Pebbo no longer uses. {port} is the stand-in's port.
NO_LONGER_ACCEPTED = [
    f"http://user:{SECRET}@127.0.0.1:{{port}}/v1",
    f"http://{SECRET}@127.0.0.1:{{port}}/v1",
    f"http://127.0.0.1:{{port}}/v1?key={SECRET}",
    f"http://127.0.0.1:{{port}}/v1#{SECRET}",
    "http://worker.test:{port}/v1",
    "http://0.0.0.0:{port}/v1",
    "http://224.0.0.251:{port}/v1",
    "http://127.0.0.1:{port}/v1 ",
    "",
]


def control_centre(router: ModelRouter) -> FastAPI:
    """The compute API behind the access rules of the real core."""
    app = FastAPI()
    app.add_middleware(LocalAccess)
    app.include_router(compute_router(router))
    return app


# Stored compute devices -------------------------------------------------------


@pytest.mark.parametrize("address", NO_LONGER_ACCEPTED)
def test_a_stored_address_that_is_no_longer_accepted_is_not_used_contacted_or_shown(
    address: str, worker: Worker, lookups: list[str], log: io.StringIO
) -> None:
    store = Store(":memory:")
    router = ModelRouter(store, this_computer())
    address = address.format(port=worker.port)
    device_id = store_as_before(store, address)

    router.refresh()
    router.refresh()
    listed = local_client(control_centre(router)).get("/api/control/compute")
    checked = local_client(control_centre(router)).post("/api/control/compute/check")

    assert worker.requests == [] and lookups == []
    [_this, device] = router.devices()
    assert device.id == device_id and device.needs_address and device.base_url == ""
    assert router.reachable(device) is False and router.current().id == 0
    for answer in (listed, checked):
        assert answer.status_code == 200
        entry = answer.json()[1]
        assert entry["needs_address"] is True and entry["base_url"] == "" and entry["active"] is False
        assert entry["reachable"] is False and entry["removable"] is True
        assert SECRET not in answer.text and "worker.test" not in answer.text
    assert SECRET not in log.getvalue() and "worker.test" not in log.getvalue()
    assert log.getvalue().count("entered again") == 1  # Said once, not every 20 seconds.
    # Nothing was changed for the owner: the entry is still as it was stored.
    assert stored_address(store, device_id) == address


def test_stored_addresses_that_are_still_accepted_keep_working(worker: Worker, lookups: list[str]) -> None:
    store = Store(":memory:")
    router = ModelRouter(store, this_computer())
    blocked = store_as_before(store, f"http://user:{SECRET}@127.0.0.1:{worker.port}/v1", "Alt")
    kept = store_as_before(store, worker.url, "Gaming-PC")
    added = router.add("Laptop", f"http://localhost:{worker.port}/v1", MODEL)

    router.refresh()

    devices = {device.id: device for device in router.devices()}
    assert devices[kept].base_url == worker.url and not devices[kept].needs_address
    assert router.reachable(devices[kept]) is True and router.reachable(added) is True
    assert router.current().id == kept
    assert router.reachable(devices[blocked]) is False
    assert worker.requests == ["/v1/models", "/v1/models"]


def test_the_owner_enters_the_address_again_in_the_control_centre(worker: Worker, log: io.StringIO) -> None:
    store = Store(":memory:")
    router = ModelRouter(store, this_computer())
    before = f"http://user:{SECRET}@127.0.0.1:{worker.port}/v1"
    device_id = store_as_before(store, before)
    client = local_client(control_centre(router))
    router.refresh()

    # What is entered must be an address Pebbo accepts today. Nothing of it is repeated.
    for refused in (before, f"http://127.0.0.1:{worker.port}/v1?key={SECRET}", "http://8.8.8.8:11434/v1"):
        answer = client.put(f"/api/control/compute/{device_id}/address", json={"base_url": refused})
        assert answer.status_code == 400 and SECRET not in answer.text and "8.8.8.8" not in answer.text
    assert stored_address(store, device_id) == before and worker.requests == []
    assert router.devices()[1].needs_address

    answer = client.put(f"/api/control/compute/{device_id}/address", json={"base_url": f" {worker.url}/ "})

    assert answer.status_code == 200
    assert answer.json()["needs_address"] is False and answer.json()["base_url"] == worker.url
    assert answer.json()["reachable"] is True and answer.json()["active"] is True
    assert stored_address(store, device_id) == worker.url
    assert router.current().id == device_id and worker.requests == ["/v1/models"]
    assert SECRET not in log.getvalue()

    # This computer's address is a setting, and a device that is gone has none.
    for missing in (0, device_id + 1):
        gone = client.put(f"/api/control/compute/{missing}/address", json={"base_url": worker.url})
        assert gone.status_code == 404
    # A blocked device can also simply be removed.
    other = store_as_before(store, f"http://{SECRET}@127.0.0.1:{worker.port}/v1", "Alt")
    assert client.delete(f"/api/control/compute/{other}").status_code == 204
    assert [device.id for device in router.devices()] == [0, device_id]


@pytest.mark.parametrize("change", ["enter", "remove"])
def test_the_address_from_before_is_gone_from_the_database_file(
    change: str, worker: Worker, tmp_path: Path
) -> None:
    database = tmp_path / "pebbo.sqlite3"
    store = Store(database)
    router = ModelRouter(store, this_computer())
    device_id = store_as_before(store, f"http://user:{SECRET}@127.0.0.1:{worker.port}/v1")
    store.close()
    assert SECRET.encode() in database.read_bytes()

    store = Store(database)
    router = ModelRouter(store, this_computer())
    if change == "enter":
        assert router.set_address(device_id, worker.url) is not None
    else:
        assert router.remove(device_id)
    store.close()

    for file in tmp_path.rglob("*"):
        assert not file.is_file() or SECRET.encode() not in file.read_bytes(), file.name


def test_only_this_computer_enters_an_address_again(worker: Worker) -> None:
    store = Store(":memory:")
    router = ModelRouter(store, this_computer())
    before = f"http://user:{SECRET}@127.0.0.1:{worker.port}/v1"
    device_id = store_as_before(store, before)
    app = control_centre(router)
    path = f"/api/control/compute/{device_id}/address"

    from_the_network = TestClient(app, base_url="http://192.168.1.20:8100", client=("192.168.1.20", 50000))
    another_site = TestClient(
        app,
        base_url="http://127.0.0.1:8100",
        client=("127.0.0.1", 50000),
        headers={"Origin": "http://site.test"},
    )
    through_a_proxy = TestClient(
        app,
        base_url="http://127.0.0.1:8100",
        client=("127.0.0.1", 50000),
        headers={"X-Forwarded-For": "127.0.0.1"},
    )

    for client in (from_the_network, another_site, through_a_proxy):
        assert client.put(path, json={"base_url": worker.url}).status_code == 403
        assert client.get("/api/control/compute").status_code == 403
    assert stored_address(store, device_id) == before and router.devices()[1].needs_address
    assert worker.requests == []


def test_a_check_only_counts_for_the_address_it_was_made_for(worker: Worker) -> None:
    store = Store(":memory:")
    router = ModelRouter(store, this_computer())
    device = router.add("Worker", worker.url, MODEL)
    router.refresh()
    assert router.current().id == device.id

    moved = router.set_address(device.id, f"http://127.0.0.1:{silent_port()}/v1")

    # Until the new address answered, Pebbo does not send a conversation there.
    assert moved is not None and router.reachable(moved) is None and router.current().id == 0
    router.refresh()
    assert router.reachable(moved) is False and router.current().id == 0


# Diagnostics and the model download ------------------------------------------


@pytest.fixture
def instance(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Path:
    """A synthetic instance whose own language model does not answer.

    Its port and the one of its language model are held without listening until the test ends, so
    nothing else on this computer can appear there. The doctor finds the port taken and unanswered.
    """
    data_dir = tmp_path / "Pebbo Büro"
    values = (f"llm_base_url=http://127.0.0.1:{silent_port()}/v1", f"llm_model={MODEL}", "whisper_device=cpu")
    arguments = [part for value in values for part in ("--set", value)]
    assert main(["setup", "--data-dir", str(data_dir), "--set", f"port={silent_port()}", *arguments]) == 0
    capsys.readouterr()
    return data_dir


# Paths that belong to another computer. They are text in these tests, and nothing looks at them.
ELSEWHERE = "synthetic.invalid"
NETWORK_MODEL = f"//{ELSEWHERE}/share/whisper"
NETWORK_VOICE = rf"\\{ELSEWHERE}\share\voice.safetensors"
# Part of a path that stands for a folder of the computer a backup came from.
EARLIER = "synthetic-earlier-computer"


@pytest.fixture
def looked_at(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Every look at a path of another computer, answered here as if nothing were there.

    That is a path with ``ELSEWHERE`` in it, which nothing may ever follow, and one with
    ``EARLIER`` in it, which a test may allow once the instance is released. Only the names these
    tests made up count, so no path of the computer the tests run on is taken for one.
    """
    seen: list[str] = []

    def guard(original: Callable[..., Any], missing: Any) -> Callable[..., Any]:
        def look(path: Any = "", *arguments: Any, **options: Any) -> Any:
            text = str(path) if isinstance(path, str | os.PathLike) else ""
            if ELSEWHERE in text or EARLIER in text:
                seen.append(text)
                if isinstance(missing, Exception):
                    raise missing
                return missing
            return original(path, *arguments, **options)

        return look

    gone = FileNotFoundError("No test looks at another computer.")
    for module in (io, builtins):
        monkeypatch.setattr(module, "open", guard(module.open, gone))
    for name in ("stat", "lstat", "open", "listdir", "scandir"):
        monkeypatch.setattr(os, name, guard(getattr(os, name), gone))
    for name in ("isdir", "isfile", "exists"):
        monkeypatch.setattr(os.path, name, guard(getattr(os.path, name), False))
    yield seen
    assert not [path for path in seen if EARLIER not in path], "The code followed a network path."


@pytest.fixture
def probes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Everything the doctor would ask, look for or start, recorded instead of done.

    In place before the doctor runs, so a test with it reaches no service, port, cache, graphics
    card or helper program of this computer, whatever the configuration says.
    """
    made: list[tuple[Any, ...]] = []

    def record(kind: str, answer: Any, take: int = 1) -> Callable[..., Any]:
        def probe(*arguments: Any, **_options: Any) -> Any:
            made.append((kind, *arguments[:take]))
            return answer

        return probe

    def named(value: str) -> speech.WhisperSource:
        return speech.WhisperSource("name", value)

    monkeypatch.setattr(doctor, "listed_models", record("models", {MODEL}))
    monkeypatch.setattr(doctor, "_bind_problem", record("bind", None, take=2))
    monkeypatch.setattr(doctor, "request", record("request", (200, b"{}")))
    monkeypatch.setattr(doctor, "_nvidia_card", record("graphics_card", ("", 0), take=0))
    monkeypatch.setattr("pebbo.hardware.has_cuda", record("graphics_card", False, take=0))
    # Where a speech model or a voice is, is a look at a path or at the model cache.
    monkeypatch.setattr(speech, "whisper_source", lambda value: record("speech_model", named(value))(value))
    monkeypatch.setattr(speech, "missing_whisper_files", record("speech_model", []))
    monkeypatch.setattr(speech, "mismatch", record("speech_model", None, take=0))
    monkeypatch.setattr(speech, "tts_model_downloaded", record("voice", True, take=0))
    monkeypatch.setattr(speech, "voice_downloaded", record("voice", True, take=0))
    monkeypatch.setattr(doctor, "_speaker_model", record("speaker_model", [], take=0))
    monkeypatch.setattr(doctor, "_servers", record("servers", [], take=0))
    monkeypatch.setattr(doctor, "_web_app", lambda server: record("web_app", [])(server.web_dist))
    monkeypatch.setattr("pebbo.setup.home.managed_home_stack", lambda: None)
    return made


def run_doctor(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> tuple[int, dict[str, dict[str, str]], str]:
    """The doctor's exit code, its items by id and everything it printed."""
    before = dict(os.environ)
    code = main(["doctor", "--json", "--data-dir", str(data_dir)])
    os.environ.clear()  # A real doctor process ends here, with the settings it applied.
    os.environ.update(before)
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert all(item["fix"] for item in report["items"] if item["status"] in ("warning", "error"))
    return code, {item["id"]: item for item in report["items"]}, captured.out + captured.err


def test_doctor_does_not_contact_a_stored_address_that_is_no_longer_accepted(
    instance: Path, worker: Worker, lookups: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    store = Store(instance / "pebbo.sqlite3")
    ModelRouter(store, this_computer())
    first = store_as_before(store, f"http://user:{SECRET}@127.0.0.1:{worker.port}/v1")
    second = store_as_before(store, f"http://worker.test:{worker.port}/v1")
    store.close()
    before = {path: path.stat().st_mtime_ns for path in instance.rglob("*")}

    code, items, printed = run_doctor(instance, capsys)

    assert code == 1 and items["language_model"]["status"] == "error"
    assert "Another compute device" not in items["language_model"]["message"]
    for device_id in (first, second):
        item = items[f"compute_device_{device_id}"]
        assert item["status"] == "warning" and "control centre" in item["fix"]
    assert worker.requests == [] and lookups == []
    assert SECRET not in printed and "worker.test" not in printed
    assert {path: path.stat().st_mtime_ns for path in instance.rglob("*")} == before

    # A device with an address Pebbo accepts is asked as before, and is no finding of its own.
    store = Store(instance / "pebbo.sqlite3")
    kept = ModelRouter(store, this_computer()).add("Gaming-PC", worker.url, MODEL)
    store.close()
    code, items, _printed = run_doctor(instance, capsys)
    assert items["language_model"]["status"] == "warning" and f"compute_device_{kept.id}" not in items
    assert worker.requests == ["/v1/models"]


def test_the_model_download_does_not_ask_a_stored_address_that_is_no_longer_accepted(
    tmp_path: Path, worker: Worker, lookups: list[str]
) -> None:
    database = tmp_path / "pebbo.sqlite3"
    store = Store(database)
    ModelRouter(store, this_computer())
    store_as_before(store, f"http://127.0.0.1:{worker.port}/v1?key={SECRET}")
    store_as_before(store, f"http://worker.test:{worker.port}/v1")
    store.close()
    config = VoiceConfig(llm_base_url=f"http://127.0.0.1:{silent_port()}/v1", llm_model=MODEL)

    with pytest.raises(SetupError, match="No Ollama answers") as refused:
        prepare_language_model(config, database)

    assert worker.requests == [] and lookups == [] and SECRET not in str(refused.value)


# Settings an earlier version stored ------------------------------------------


def write_settings(data_dir: Path, **values: str) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / settings.FILE_NAME
    path.write_text(json.dumps({"version": 1, "settings": values, "note": "kept"}), encoding="utf-8")
    return path


def setup(data_dir: Path, capsys: pytest.CaptureFixture[str], *arguments: str) -> tuple[int, str]:
    code = main(["setup", "--json", "--data-dir", str(data_dir), *arguments])
    captured = capsys.readouterr()
    return code, captured.out + captured.err


# An address every version before the narrower rule accepted for the language model.
BEFORE = f"http://{EVERYWHERE}:11434/v1"


def test_a_stored_setting_that_is_no_longer_accepted_stops_serve_the_download_and_setup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_settings(tmp_path, llm_base_url=BEFORE, port="8123")
    content = path.read_bytes()

    for arguments in (["serve"], ["download-models"], ["setup"], ["setup", "--set", "port=8124"]):
        assert main([*arguments, "--data-dir", str(tmp_path)]) == 2
        printed = capsys.readouterr()
        assert "llm_base_url" in printed.out + printed.err and EVERYWHERE not in printed.out + printed.err
        assert "--unset llm_base_url --data-dir" in printed.out + printed.err
    assert path.read_bytes() == content and not (tmp_path / "pebbo.sqlite3").exists()


def test_the_owner_replaces_a_stored_setting_that_is_no_longer_accepted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], probes: list[tuple[Any, ...]]
) -> None:
    path = write_settings(tmp_path, llm_base_url=BEFORE, port="8123", future="kept")
    content = path.read_bytes()

    # The doctor names the setting and the command, changes nothing and asks nothing in its place.
    code, items, printed = run_doctor(tmp_path, capsys)
    assert code == 1 and items["settings"]["status"] == "error" and EVERYWHERE not in printed
    assert "setup --set llm_base_url=VALUE" in items["settings"]["fix"] and path.read_bytes() == content
    assert probes == [] and items["not_checked"]["status"] == "error"

    # A new value that is not accepted either changes nothing.
    code, printed = setup(tmp_path, capsys, "--set", f"llm_base_url=http://user:{SECRET}@127.0.0.1:11434/v1")
    assert code == 2 and SECRET not in printed and path.read_bytes() == content

    code, printed = setup(tmp_path, capsys, "--dry-run", "--set", "llm_base_url=http://127.0.0.1:11434")
    assert code == 0 and EVERYWHERE not in printed and path.read_bytes() == content

    code, printed = setup(tmp_path, capsys, "--set", "llm_base_url=http://127.0.0.1:11434")
    assert code == 0 and EVERYWHERE not in printed
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["settings"] == {
        "llm_base_url": "http://127.0.0.1:11434/v1",
        "port": "8123",
        "future": "kept",
    }
    assert document["note"] == "kept"
    assert (tmp_path / f"{settings.FILE_NAME}.bak").read_bytes() == content
    assert settings.load(tmp_path).values["llm_base_url"] == "http://127.0.0.1:11434/v1"


def test_a_settings_file_changed_by_hand_is_not_repaired_by_setup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / settings.FILE_NAME
    path.write_text('{"settings": {"llm_base_url": ["http://127.0.0.1:11434/v1"]}}', encoding="utf-8")
    content = path.read_bytes()

    code, _printed = setup(tmp_path, capsys, "--set", "llm_base_url=http://127.0.0.1:11434/v1")

    assert code == 2 and path.read_bytes() == content


def test_the_owner_removes_a_stored_setting_that_is_no_longer_accepted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_settings(tmp_path, llm_base_url=BEFORE, app_address="http://224.0.0.251:8100", port="8123")
    content = path.read_bytes()

    # Naming one of two is not enough: the other one would still be used as it is.
    code, _printed = setup(tmp_path, capsys, "--unset", "llm_base_url")
    assert code == 2 and path.read_bytes() == content

    code, printed = setup(tmp_path, capsys, "--unset", "llm_base_url", "--unset", "PEBBO_APP_ADDRESS")
    assert code == 0 and EVERYWHERE not in printed and "224.0.0.251" not in printed
    assert json.loads(path.read_text(encoding="utf-8"))["settings"] == {"port": "8123"}
    assert settings.load(tmp_path).values == {"port": "8123"}


# A core on a chosen network address ------------------------------------------


class SyntheticCore:
    """Stands in for the network between the doctor and a core of this instance.

    The application and its access rules are the real ones. A request from this computer to one
    of its own addresses arrives from that address, as it does on a real network interface.
    """

    def __init__(self, listens_on: str | None, port: int) -> None:
        self.listens_on = listens_on  # None: no core is running.
        self.port = port
        self.asked: list[str] = []
        self._app = create_app()

    def bind_problem(self, host: str, port: int) -> int | None:
        running = self.listens_on is not None and port == self.port
        return errno.EADDRINUSE if running else None

    def request(
        self, url: str, body: Any = None, *, timeout: float, limit: int, headers: Any = None
    ) -> tuple[int, bytes]:
        self.asked.append(url)
        parts = urlsplit(url)
        host = parts.hostname or ""
        source = "127.0.0.1" if host == "localhost" else host
        everywhere = {EVERYWHERE: ("127.0.0.1",), "::": ("::1",)}
        if self.listens_on is None or parts.port != self.port:
            raise ConnectionRefusedError(errno.ECONNREFUSED, "Nothing listens there")
        if host not in everywhere.get(self.listens_on, (self.listens_on,)):
            raise ConnectionRefusedError(errno.ECONNREFUSED, "Nothing listens there")
        answer = TestClient(self._app, base_url=f"http://{parts.netloc}", client=(source, 50000)).get(
            parts.path
        )
        return answer.status_code, answer.content


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> Callable[[str | None, int], SyntheticCore]:
    def connect(listens_on: str | None, port: int) -> SyntheticCore:
        core = SyntheticCore(listens_on, port)
        monkeypatch.setattr(doctor, "_bind_problem", core.bind_problem)
        monkeypatch.setattr(doctor, "request", core.request)
        return core

    return connect


def port_of(data_dir: Path) -> int:
    return int(settings.load(data_dir).values["port"])


@pytest.mark.parametrize("host", ["192.168.1.20", "fd00::20", "127.0.0.2"])
def test_doctor_tells_a_running_core_from_a_control_centre_that_can_be_opened(
    host: str,
    instance: Path,
    network: Callable[[str | None, int], SyntheticCore],
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert setup(instance, capsys, "--set", f"host={host}")[0] == 0
    port = port_of(instance)
    address = f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"
    back = redact(command("setup --set host=127.0.0.1", instance))

    # Before the start: the port is free, but nobody could open the control centre.
    core = network(None, port)
    code, items, _printed = run_doctor(instance, capsys)
    assert code == 1 and items["port"]["status"] == "ok" and "free" in items["port"]["message"]
    assert items["control_centre"]["status"] == "error" and back in items["control_centre"]["fix"]
    assert core.asked == []

    # Running: the core answers at the chosen address and refuses the control centre there.
    core = network(host, port)
    code, items, _printed = run_doctor(instance, capsys)
    assert code == 1 and items["port"]["status"] == "ok" and "is running" in items["port"]["message"]
    assert items["control_centre"]["status"] == "error" and back in items["control_centre"]["fix"]
    assert EVERYWHERE in items["control_centre"]["fix"]
    # Only the chosen address was asked, and only for the core's health.
    assert core.asked == [f"{address}/health"]

    # The instruction, carried out: the same command, then a restart.
    assert setup(instance, capsys, "--set", "host=127.0.0.1")[0] == 0
    core = network("127.0.0.1", port)
    _code, items, _printed = run_doctor(instance, capsys)
    assert items["port"]["status"] == "ok" and "is running" in items["port"]["message"]
    assert items["control_centre"]["status"] == "ok"
    assert f"http://127.0.0.1:{port}" in items["control_centre"]["message"]
    assert core.asked == [f"http://127.0.0.1:{port}/health"]


@pytest.mark.parametrize(
    ("host", "opened_at"),
    [(EVERYWHERE, "127.0.0.1"), ("::", "[::1]"), ("localhost", "localhost"), ("::1", "[::1]")],
)
def test_doctor_names_where_the_control_centre_opens(
    host: str,
    opened_at: str,
    instance: Path,
    network: Callable[[str | None, int], SyntheticCore],
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert setup(instance, capsys, "--set", f"host={host}")[0] == 0
    port = port_of(instance)

    for running in (None, host):
        core = network(running, port)
        _code, items, _printed = run_doctor(instance, capsys)
        assert items["port"]["status"] == "ok"
        assert items["control_centre"]["status"] == "ok"
        assert f"http://{opened_at}:{port}" in items["control_centre"]["message"]
        assert core.asked == ([f"http://{opened_at}:{port}/health"] if running else [])


def test_doctor_finds_the_real_core_of_a_synthetic_instance(
    instance: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The core gets a socket the test already owns, so the port is never free in between.
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = int(listener.getsockname()[1])
        assert setup(instance, capsys, "--set", f"port={port}")[0] == 0
        server = uvicorn.Server(uvicorn.Config(create_app(), **SERVER_OPTIONS))
        thread = threading.Thread(target=server.run, args=([listener],), daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.05)
            assert server.started

            _code, items, _printed = run_doctor(instance, capsys)
        finally:
            server.should_exit = True
            thread.join(10)
            assert not thread.is_alive()

    assert items["port"]["status"] == "ok" and "is running" in items["port"]["message"]
    assert items["control_centre"]["status"] == "ok"
    assert f"http://127.0.0.1:{port}" in items["control_centre"]["message"]


def test_another_program_on_the_port_is_no_control_centre(
    instance: Path, worker: Worker, capsys: pytest.CaptureFixture[str]
) -> None:
    assert setup(instance, capsys, "--set", f"port={worker.port}")[0] == 0

    code, items, _printed = run_doctor(instance, capsys)

    assert code == 1 and items["port"]["status"] == "error" and "control_centre" not in items
