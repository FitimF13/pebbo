"""``pebbo doctor`` against synthetic instances and fake local services on 127.0.0.1."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from loguru import logger
from mcp.server.mcpserver import MCPServer
from mcp_server import https_url
from model_cache import fake_model_cache, isolate_models
from ports import silent_port
from starlette.types import ASGIApp, Receive, Scope, Send

from pebbo import netguard
from pebbo.__main__ import main
from pebbo.config import ServerConfig
from pebbo.models_router import ComputeDevice, ModelRouter
from pebbo.people.speaker import MODEL_FILE
from pebbo.setup import doctor, speech
from pebbo.setup.doctor import run_doctor
from pebbo.setup.report import Item
from pebbo.store import McpServer, Store

TOKEN = "synthetic-home-token"  # noqa: S105 (a fake token)
MODEL = "synthetic-model"

Run = Callable[..., tuple[int, dict[str, dict[str, str]]]]


@contextmanager
def http_service(answers: dict[str, Any]) -> Iterator[str]:
    """A local service with fixed JSON answers. Unknown paths answer 404."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            known = self.path in answers
            body = json.dumps(answers.get(self.path, {})).encode()
            self.send_response(200 if known else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


@pytest.fixture(scope="module")
def core_port() -> Iterator[int]:
    """If the port is taken, doctor requests /health. Keep that listener ours throughout."""
    with http_service({"/health": {"status": "ok", "version": "0"}}) as url:
        yield int(url.rsplit(":", 1)[1])


@pytest.fixture(scope="module")
def ollama() -> Iterator[str]:
    with http_service({"/v1/models": {"data": [{"id": f"{MODEL}:latest"}]}}) as url:
        yield f"{url}/v1"


@pytest.fixture(scope="module")
def home_assistant() -> Iterator[str]:
    """A fake MCP server that wants the synthetic token."""
    mcp = MCPServer("Fake Home Assistant")

    @mcp.tool(name="HassTurnOn", description="Turns on a device.")
    def turn_on(name: str) -> str:
        return name

    inner: ASGIApp = mcp.streamable_http_app(stateless_http=True, json_response=True)

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            sent = dict(scope["headers"]).get(b"authorization")
            if sent != f"Bearer {TOKEN}".encode():
                await send({"type": "http.response.start", "status": 401, "headers": []})
                await send({"type": "http.response.body", "body": b""})
                return
        await inner(scope, receive, send)

    with https_url(app) as url:
        yield url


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


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    return tmp_path / "Pebbo Büro"


@pytest.fixture
def ready(
    data_dir: Path,
    tmp_path: Path,
    core_port: int,
    ollama: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Run:
    """An instance without problems. Returns the doctor's exit code and its items by id."""
    monkeypatch.setattr(speech, "missing_whisper_files", lambda _name: [])
    monkeypatch.setattr(speech, "tts_model_downloaded", lambda _language, _voice: True)
    monkeypatch.setattr(speech, "voice_downloaded", lambda _language, _voice: True)
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("synthetic")
    values = {
        "port": str(core_port),
        "llm_base_url": ollama,
        "llm_model": MODEL,
        "whisper_device": "cpu",
        "web_dist": str(web),
    }
    arguments = [part for name, value in values.items() for part in ("--set", f"{name}={value}")]
    assert main(["setup", "--data-dir", str(data_dir), *arguments]) == 0
    (data_dir / "models").mkdir()
    (data_dir / "models" / MODEL_FILE).write_bytes(b"synthetic")
    store = Store(data_dir / "pebbo.sqlite3")
    store.add_person("Sara", "owner")
    store.close()
    capsys.readouterr()

    def run(*changes: str) -> tuple[int, dict[str, dict[str, str]]]:
        if changes:
            assert main(["setup", "--data-dir", str(data_dir), *changes]) == 0
            capsys.readouterr()
        before = dict(os.environ)
        code = main(["doctor", "--json", "--data-dir", str(data_dir)])
        os.environ.clear()  # A real doctor process ends here, with the settings it applied.
        os.environ.update(before)
        captured = capsys.readouterr()
        assert TOKEN not in captured.out + captured.err and "Sara" not in captured.out
        report = json.loads(captured.out)
        assert report["ok"] == (code == 0)
        assert all(item["fix"] for item in report["items"] if item["status"] in ("warning", "error"))
        return code, {item["id"]: item for item in report["items"]}

    return run


def test_a_complete_instance_has_no_problems(ready: Run, data_dir: Path) -> None:
    before = {path: path.stat().st_mtime_ns for path in data_dir.rglob("*")}

    code, items = ready()

    assert code == 0
    assert {item["status"] for item in items.values()} == {"ok", "skipped"}
    assert {path: path.stat().st_mtime_ns for path in data_dir.rglob("*")} == before


def use_stand_ins_without_settings(core_port: int) -> None:
    """Missing or unreadable settings would send doctor to this computer's default ports."""
    os.environ.update(
        PEBBO_PORT=str(core_port),
        PEBBO_WHISPER_DEVICE="cpu",
        PEBBO_LLM_BASE_URL=f"http://127.0.0.1:{silent_port()}/v1",
    )


def test_a_directory_without_setup(
    data_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    core_port: int,
) -> None:
    isolate_models(monkeypatch, tmp_path)
    use_stand_ins_without_settings(core_port)

    assert main(["doctor", "--data-dir", str(data_dir)]) == 1

    text = capsys.readouterr().out
    assert "[error] data_dir" in text and "[error] database" in text
    assert "Fix: uv run pebbo setup" in text
    assert not data_dir.exists()


def test_missing_language_model_and_ollama(ready: Run, ollama: str) -> None:
    code, items = ready("--set", "llm_model=not-there")
    assert code == 1 and "ollama pull" in items["language_model"]["fix"]

    with http_service({"/v1/models": {"data": [{"id": "ministral-3:8b"}]}}) as url:
        code, items = ready("--set", f"llm_base_url={url}/v1")
    # The base model is there, so only Pebbo's own model has to be created.
    assert code == 1 and items["language_model"]["fix"].startswith("uv run pebbo setup --download-models")

    code, items = ready("--set", f"llm_base_url=http://127.0.0.1:{silent_port()}/v1")
    assert code == 1 and "No Ollama answers" in items["language_model"]["message"]


def test_hints_for_a_language_model_on_another_computer(
    ready: Run, ollama: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    lookup = socket.getaddrinfo

    def local_names(host: Any, *args: Any, **kwargs: Any) -> Any:
        return lookup("127.0.0.1" if host == "worker.test" else host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", local_names)
    worker = ollama.replace("127.0.0.1", "worker.test")

    assert ready("--set", f"llm_base_url={worker}")[0] == 0
    for change in ("llm_model=not-there", f"llm_base_url=http://worker.test:{silent_port()}/v1"):
        code, items = ready("--set", change)
        fix = items["language_model"]["fix"]
        assert code == 1 and "that computer" in fix and "--download-models" not in fix


def test_another_compute_device_keeps_pebbo_running(ready: Run, data_dir: Path, ollama: str) -> None:
    store = Store(data_dir / "pebbo.sqlite3")
    ModelRouter(store, ComputeDevice(0, "Here", "", "", 0)).add("Worker", ollama, MODEL)
    store.close()

    code, items = ready("--set", f"llm_base_url=http://127.0.0.1:{silent_port()}/v1")

    assert code == 0 and items["language_model"]["status"] == "warning"


def test_a_public_model_address_is_not_contacted(ready: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    lookup = socket.getaddrinfo

    def public(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host == "models.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 80))]
        return lookup(host, *args, **kwargs)

    netguard.install()
    monkeypatch.setattr(socket, "getaddrinfo", public)

    code, items = ready("--set", "llm_base_url=http://models.example/v1")

    assert code == 1 and "not on the home network" in items["language_model"]["message"]


def test_free_port(tmp_path: Path) -> None:
    # Let the operating system choose the port at the actual bind, without releasing it first.
    port, control_centre = doctor._port(ServerConfig(host="127.0.0.1", port=0), tmp_path)
    assert port.id == "port" and port.status == "ok" and "is free" in port.message
    # On this address the control centre can be opened as well, which is a finding of its own.
    assert control_centre.id == "control_centre" and control_centre.status == "ok"


def test_port_in_use(ready: Run) -> None:
    with http_service({"/health": {"status": "ok", "version": "0"}}) as pebbo:
        code, items = ready("--set", f"port={pebbo.rsplit(':', 1)[1]}")
        assert code == 0 and "is running" in items["port"]["message"]
    with http_service({}) as other:
        code, items = ready("--set", f"port={other.rsplit(':', 1)[1]}")
        assert code == 1 and "Another program" in items["port"]["message"]
    code, items = ready("--set", "host=192.0.2.1")  # A documentation address, never this computer.
    assert code == 1 and "not an address of this computer" in items["port"]["message"]


def test_missing_models_and_web_app(ready: Run, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(speech, "missing_whisper_files", lambda _name: [speech.WHOLE_MODEL])
    (data_dir / "models" / MODEL_FILE).unlink()
    os.environ["PEBBO_WEB_DIST"] = ""

    code, items = ready()

    assert code == 1
    assert "--download-models" in items["speech_models"]["fix"]
    assert items["speaker_model"]["status"] == items["web_app"]["status"] == "warning"


def test_a_relative_web_app_variable_still_works(
    ready: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    os.environ["PEBBO_WEB_DIST"] = "web"

    code, items = ready()

    assert code == 0 and items["web_app"]["status"] == "ok"


def test_invalid_variables_and_overrides(ready: Run) -> None:
    os.environ["PEBBO_PORT"] = "hunter2"
    code, items = ready()
    assert code == 1 and "PEBBO_PORT" in items["environment"]["message"]
    assert "hunter2" not in json.dumps(items)

    os.environ["PEBBO_PORT"] = ""
    assert ready()[0] == 1

    os.environ["PEBBO_LLM_BASE_URL"] = "http://user:hunter2@127.0.0.1:9/v1"
    code, items = ready()
    assert code == 1 and "PEBBO_LLM_BASE_URL" in items["environment"]["message"]
    assert "hunter2" not in json.dumps(items)
    del os.environ["PEBBO_LLM_BASE_URL"]

    os.environ["PEBBO_LLM_MODEL"] = MODEL
    os.environ["PEBBO_LOG_LEVEL"] = "debug"
    with http_service({"/health": {"status": "ok", "version": "0"}}) as pebbo:
        os.environ["PEBBO_PORT"] = pebbo.rsplit(":", 1)[1]
        code, items = ready()
    assert code == 0 and items["environment"]["message"].endswith("PEBBO_PORT.")


@pytest.mark.parametrize("name", ["settings.json", "pebbo.sqlite3"])
def test_damaged_files_are_reported_and_kept(ready: Run, data_dir: Path, name: str, core_port: int) -> None:
    (data_dir / name).write_bytes(b"{ damaged " * 200)
    use_stand_ins_without_settings(core_port)

    code, items = ready()

    assert code == 1 and items["settings" if name.endswith("json") else "database"]["status"] == "error"
    assert (data_dir / name).read_bytes() == b"{ damaged " * 200


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_a_readable_database_is_a_warning_with_a_working_fix(ready: Run, data_dir: Path) -> None:
    (data_dir / "pebbo.sqlite3").chmod(0o644)

    code, items = ready()

    assert code == 0 and items["database_access"]["status"] == "warning"
    subprocess.run(["/bin/sh", "-c", items["database_access"]["fix"]], check=True)  # noqa: S603
    assert "database_access" not in ready()[1]


def add_server(
    data_dir: Path, name: str, url: str, token: str, *, enabled: bool = True, allow_public: bool = False
) -> None:
    store = Store(data_dir / "pebbo.sqlite3")
    store.add_mcp_server(name, url, token, enabled=enabled, allow_public=allow_public)
    store.close()


def test_home_assistant_connection(ready: Run, data_dir: Path, home_assistant: str) -> None:
    add_server(data_dir, "Good", home_assistant, TOKEN)
    add_server(data_dir, "Off", home_assistant, TOKEN, enabled=False)
    add_server(data_dir, "Public", "https://mcp.example/mcp", TOKEN, allow_public=True)
    code, items = ready()
    assert code == 0 and "offers 1 tools" in items["integration_1"]["message"]
    assert items["integration_2"]["status"] == items["integration_3"]["status"] == "skipped"

    add_server(data_dir, "Refused", home_assistant, "wrong")
    add_server(data_dir, "Gone", f"https://127.0.0.1:{silent_port()}/mcp", TOKEN)
    code, items = ready()
    assert code == 1
    assert "refused the access token" in items["integration_4"]["message"]
    assert "does not answer" in items["integration_5"]["message"]


@pytest.mark.parametrize("change", ["off", "token", "removed"])
def test_an_integration_changed_while_doctor_waits_for_another_gets_no_request(
    ready: Run, data_dir: Path, home_assistant: str, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    add_server(data_dir, "First", home_assistant, TOKEN)
    add_server(data_dir, "Second", home_assistant, "earlier")  # The server would refuse this one.
    check = doctor._server

    async def checked(server: McpServer, word: str = "") -> Item:
        item = await check(server, word)
        if server.name == "First":
            store = Store(data_dir / "pebbo.sqlite3")
            second = store.mcp_servers()[1]
            if change == "removed":
                store.remove_mcp_server(second.id)
            elif change == "off":
                store.update_mcp_server(second.id, shown=second.url, enabled=False)
            else:
                store.update_mcp_server(second.id, shown=second.url, token=TOKEN)
            store.close()
        return item

    monkeypatch.setattr(doctor, "_server", checked)
    code, items = ready()
    assert code == 0 and items["integration_1"]["status"] == "ok"
    assert items["integration_2"]["status"] == "skipped"
    assert "changed while doctor ran" in items["integration_2"]["message"]


def test_stored_credentials_are_checked(ready: Run, data_dir: Path, home_assistant: str) -> None:
    code, items = ready()
    assert code == 0 and items["credentials"]["message"] == "No credentials are stored."

    add_server(data_dir, "Good", home_assistant, TOKEN)
    code, items = ready()
    assert code == 0 and items["credentials"]["status"] == "ok"
    assert "offers 1 tools" in items["integration_1"]["message"]

    (data_dir / "keys").rename(data_dir / "keys set aside")
    code, items = ready()
    assert code == 1 and items["credentials"]["status"] == "error"
    assert "the key is missing" in items["credentials"]["message"]
    assert "access token cannot be read" in items["integration_1"]["message"]
    assert not (data_dir / "keys").exists()  # The doctor creates nothing.


def test_managed_home_checks_are_included(ready: Run, data_dir: Path) -> None:
    class Stack:
        url = "http://127.0.0.1:8123"

        def plan(self, data_dir: Path) -> list[str]:
            raise NotImplementedError

        install: Any = plan

        def check(self, data_dir: Path) -> list[Item]:
            raise RuntimeError(f"detail {TOKEN}")

    ready()
    report = run_doctor(data_dir, os.environ, stack=Stack())

    [item] = [item for item in report.items if item.id == "managed_home"]
    assert item.status == "error" and "RuntimeError" in item.message and TOKEN not in report.as_json()


def test_graphics_card(monkeypatch: pytest.MonkeyPatch) -> None:
    from pebbo.config import VoiceConfig

    def check(card: tuple[str, int], cuda: bool, libraries: bool = True, device: str = "auto") -> str:
        monkeypatch.setattr(doctor, "_nvidia_card", lambda: card)
        monkeypatch.setattr(doctor, "_installed", lambda *_packages: libraries)
        monkeypatch.setattr("pebbo.hardware.has_cuda", lambda: cuda)
        return doctor._graphics_card(VoiceConfig(whisper_device=device), Path("synthetic"))[0].status

    assert check(("", 0), cuda=False) == "warning"
    # Pebbo still runs on the CPU then, unless the owner insists on the card.
    assert check(("Synthetic RTX", 8188), cuda=False) == "warning"
    assert check(("Synthetic RTX", 8188), cuda=False, device="cuda") == "error"
    assert check(("", 0), cuda=False, device="cuda") == "error"
    assert check(("Synthetic RTX", 8188), cuda=True, libraries=False) == "error"
    assert check(("Synthetic RTX", 4096), cuda=True) == "warning"
    assert check(("Synthetic RTX", 8188), cuda=True) == "ok"


def test_setup_and_doctor_as_real_programs(tmp_path: Path, ollama: str, core_port: int) -> None:
    """A fresh computer in separate processes: missing models first, then a complete instance.

    The processes install the test guard before they start Pebbo.
    """
    guarded = (
        "import sys, pytest_socket; pytest_socket.socket_allow_hosts(['127.0.0.1', '::1']); "
        "import conftest; from pebbo.__main__ import main; sys.exit(main())"
    )
    data_dir, cache = tmp_path / "instance", tmp_path / "cache"
    environment = {name: value for name, value in os.environ.items() if not name.startswith("PEBBO_")}
    environment |= {"HF_HUB_CACHE": str(cache), "HTTP_PROXY": "http://127.0.0.1:9", "PYTHONUTF8": "1"}
    environment["PYTHONPATH"] = str(Path(__file__).parent)

    def pebbo(*arguments: str) -> tuple[int, dict[str, Any]]:
        result = subprocess.run(  # noqa: S603 - fixed arguments
            [sys.executable, "-c", guarded, *arguments, "--json", "--data-dir", str(data_dir)],
            capture_output=True,
            text=True,
            env=environment,
            cwd=tmp_path,
            timeout=120,
            check=False,
        )
        assert result.stderr == ""
        return result.returncode, json.loads(result.stdout)

    values = (f"port={core_port}", f"llm_base_url={ollama}", f"llm_model={MODEL}", "whisper_device=cpu")
    assert pebbo("setup", *(part for value in values for part in ("--set", value)))[0] == 0
    code, report = pebbo("doctor")
    assert code == 1
    assert [item["id"] for item in report["items"] if item["status"] == "error"] == ["speech_models"]

    fake_model_cache(cache, "german")

    code, report = pebbo("doctor")
    assert code == 0, report
    assert report["next"][0].startswith("uv run pebbo serve")
