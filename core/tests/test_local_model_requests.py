"""Requests to the language model go straight to it: no proxy, no redirect, no public address."""

from __future__ import annotations

import json
import socket
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from loguru import logger

from pebbo import netguard
from pebbo.__main__ import main
from pebbo.config import VoiceConfig
from pebbo.local_http import NotLocalError
from pebbo.models_router import ComputeDevice, ModelRouter, listed_models, model_available
from pebbo.setup.doctor import _model_state
from pebbo.setup.home import SetupError
from pebbo.setup.models import address, prepare_language_model
from pebbo.store import Store
from pebbo.voice.ollama_setup import create_model, llm_request, warm_up

BASE, MODEL = "synthetic-base", "synthetic-model"
SECRET = "synthetic-marker"  # noqa: S105 (a fake password)
# With characters that should be escaped, a password can look like a host, a port or a path.
WITH_CREDENTIALS = [
    f"user:{SECRET}@",
    f"{SECRET}@",
    f"user:12/{SECRET}@",
    f"user:{SECRET}/x@",
    f"user:a@{SECRET}@",
    f"user:12?{SECRET}@",
    f"user:12#{SECRET}@",
]


class Service:
    """A local HTTP service that records its requests."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []
        self.models: list[str] = [BASE]
        self.redirect_to = ""
        self.create_status = 200
        service = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                service.requests.append((self.command, self.path))
                status = 200
                if service.redirect_to:
                    status = 302
                elif self.path == "/api/create":
                    status = service.create_status
                    if status == 200:
                        service.models.append(body["model"])
                answer = json.dumps({"data": [{"id": name} for name in service.models]}).encode()
                self.send_response(status)
                if service.redirect_to:
                    self.send_header("Location", service.redirect_to + self.path)
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            do_GET = do_POST = do_CONNECT = answer

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_port
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)


@pytest.fixture
def start() -> Iterator[Callable[[], Service]]:
    services: list[Service] = []

    def new() -> Service:
        services.append(Service())
        return services[-1]

    yield new
    for service in services:
        service.close()


@pytest.fixture
def ollama(start: Callable[[], Service]) -> Service:
    return start()


@pytest.fixture(autouse=True)
def names(monkeypatch: pytest.MonkeyPatch) -> None:
    """``worker.test`` stands for a computer in the home network, ``cloud.test`` for a public one."""
    lookup = socket.getaddrinfo

    def fake(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host == "cloud.test":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 80))]
        return lookup("127.0.0.1" if host == "worker.test" else host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake)


def requests(base_url: str) -> list[Callable[[], object]]:
    """Every kind of request Pebbo sends to an Ollama."""
    return [
        lambda: warm_up(base_url, MODEL),
        lambda: llm_request(base_url, "/v1/chat/completions", {}, 5),
        lambda: listed_models(base_url),
    ]


@pytest.mark.parametrize("host", ["127.0.0.1", "worker.test"])
def test_no_request_goes_through_a_proxy(
    start: Callable[[], Service], monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    ollama, proxy = start(), start()
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.port}")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    base_url = f"http://{host}:{ollama.port}/v1"

    for request in requests(base_url):
        request()
    assert model_available(base_url, BASE)
    assert _model_state(base_url, BASE)[0] == "ok"
    if host == "127.0.0.1":
        create_model(base_url, MODEL, BASE)

    assert proxy.requests == []
    assert ("POST", "/api/generate") in ollama.requests


def test_redirects_are_not_followed(start: Callable[[], Service]) -> None:
    ollama, elsewhere = start(), start()
    ollama.redirect_to = f"http://127.0.0.1:{elsewhere.port}"
    base_url = f"http://127.0.0.1:{ollama.port}/v1"

    attempts = requests(base_url)
    attempts.append(lambda: create_model(base_url, MODEL, BASE))
    for request in attempts:
        with pytest.raises(OSError, match="302"):
            request()
    assert not model_available(base_url, BASE)
    assert _model_state(base_url, BASE)[0] == "unreachable"

    assert elsewhere.requests == []


def test_a_service_that_does_not_speak_http_counts_as_unreachable() -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:

        def greet() -> None:
            for _request in range(2):
                connection, _address = server.accept()
                with connection:
                    connection.recv(4096)
                    connection.sendall(b"SYNTHETIC 1.0 ready\r\n")

        thread = threading.Thread(target=greet, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.getsockname()[1]}/v1"
        assert not model_available(base_url, BASE)
        assert _model_state(base_url, BASE)[0] == "unreachable"
        thread.join(5)


def test_public_addresses_are_refused_even_if_the_guard_allows_them() -> None:
    netguard.allow(["cloud.test", "8.8.8.8"])
    try:
        for base_url in ("http://cloud.test/v1", "http://8.8.8.8/v1"):
            for request in requests(base_url):
                with pytest.raises(NotLocalError):
                    request()
            assert not model_available(base_url, BASE)
            assert _model_state(base_url, BASE)[0] == "not_local"
    finally:
        netguard.revoke(["cloud.test", "8.8.8.8"])


# Preparing the language model ---------------------------------------------


def config(base_url: str) -> VoiceConfig:
    return VoiceConfig(llm_base_url=base_url, llm_model=MODEL, llm_base_model=BASE)


def closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_the_model_is_created_once_and_never_replaced(ollama: Service, tmp_path: Path) -> None:
    settings = config(f"http://127.0.0.1:{ollama.port}/v1")

    assert prepare_language_model(settings, tmp_path / "none").startswith("Created")
    ollama.models.remove(BASE)
    assert prepare_language_model(settings, tmp_path / "none").startswith("Keep")

    assert [path for _method, path in ollama.requests].count("/api/create") == 1


def test_a_model_on_another_computer_is_not_created_here(ollama: Service, tmp_path: Path) -> None:
    message = prepare_language_model(config(f"http://worker.test:{ollama.port}/v1"), tmp_path / "none")
    assert "another computer" in message and ollama.requests == []

    database = tmp_path / "pebbo.sqlite3"
    store = Store(database)
    worker = f"http://127.0.0.1:{ollama.port}/v1"
    ModelRouter(store, ComputeDevice(0, "Here", "", "", 0)).add("Worker", worker, BASE)
    store.close()
    message = prepare_language_model(config(f"http://127.0.0.1:{closed_port()}/v1"), database)
    assert "Another compute device" in message
    assert ("POST", "/api/create") not in ollama.requests


def test_a_missing_ollama_or_base_model_is_explained(ollama: Service, tmp_path: Path) -> None:
    with pytest.raises(SetupError, match="No Ollama answers"):
        prepare_language_model(config(f"http://127.0.0.1:{closed_port()}/v1"), tmp_path / "none")

    settings = config(f"http://127.0.0.1:{ollama.port}/v1")
    ollama.create_status = 500
    with pytest.raises(SetupError, match="could not create"):
        prepare_language_model(settings, tmp_path / "none")
    ollama.models = []
    with pytest.raises(SetupError, match=f"ollama pull {BASE}"):
        prepare_language_model(settings, tmp_path / "none")


@pytest.fixture
def download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> Iterator[Callable[[str], tuple[int, str]]]:
    """``pebbo download-models`` with stand-ins for the downloads from the internet."""
    import os

    before = dict(os.environ)
    for name in [name for name in os.environ if name.startswith("PEBBO_")]:
        del os.environ[name]
    monkeypatch.setattr("pebbo.__main__._download_speech_models", lambda _config: None)
    monkeypatch.setattr("pebbo.runtime.download", lambda _url, target: target.write_bytes(b"synthetic"))
    (tmp_path / "instance" / "models").mkdir(parents=True)

    def run(base_url: str) -> tuple[int, str]:
        os.environ.update(PEBBO_LLM_BASE_URL=base_url, PEBBO_LLM_MODEL=MODEL, PEBBO_LLM_BASE_MODEL=BASE)
        code = main(["download-models", "--data-dir", str(tmp_path / "instance")])
        output = capfd.readouterr()
        return code, output.out + output.err

    yield run
    os.environ.clear()
    os.environ.update(before)
    netguard.uninstall()
    logger.remove()  # A command may have added this test's own standard error.


def test_the_speaker_model_is_kept_when_ollama_is_missing(
    download: Callable[[str], tuple[int, str]], ollama: Service, tmp_path: Path
) -> None:
    code, output = download(f"http://127.0.0.1:{closed_port()}/v1")

    assert code == 1 and "No Ollama answers" in output and "Traceback" not in output
    assert [path.read_bytes() for path in (tmp_path / "instance" / "models").iterdir()] == [b"synthetic"]

    code, output = download(f"http://127.0.0.1:{ollama.port}/v1")
    assert code == 0 and "Created the Ollama model" in output


def test_a_failed_download_has_no_traceback(
    download: Callable[[str], tuple[int, str]], ollama: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_url: str, _target: Path) -> None:
        raise OSError("synthetic private detail")

    monkeypatch.setattr("pebbo.runtime.download", fail)

    code, output = download(f"http://127.0.0.1:{ollama.port}/v1")

    assert code == 1 and "OSError" in output
    assert "Traceback" not in output and "private detail" not in output
    assert ollama.requests == []


# Credentials in the address -----------------------------------------------


@pytest.mark.parametrize("credentials", WITH_CREDENTIALS)
@pytest.mark.parametrize("host", ["127.0.0.1", "worker.test"])
def test_download_models_never_shows_credentials_in_the_address(
    download: Callable[[str], tuple[int, str]], ollama: Service, credentials: str, host: str
) -> None:
    code, output = download(f"http://{credentials}{host}:{ollama.port}/v1")

    assert code == 2 and "PEBBO_LLM_BASE_URL" in output
    assert SECRET not in output and "Traceback" not in output
    assert ollama.requests == []


@pytest.mark.parametrize("result", ["created", "kept", "elsewhere", "no_ollama", "no_base", "failed"])
def test_no_result_of_download_models_shows_credentials(
    download: Callable[[str], tuple[int, str]],
    ollama: Service,
    monkeypatch: pytest.MonkeyPatch,
    result: str,
) -> None:
    """Every message on its own, as if the check at the start had let the address through."""
    monkeypatch.setattr("pebbo.__main__._check_configuration", lambda: None)
    host, port = "127.0.0.1", ollama.port
    if result == "kept":
        ollama.models.append(MODEL)
    elif result == "elsewhere":
        host = "worker.test"
    elif result == "no_ollama":
        port = closed_port()
    elif result == "no_base":
        ollama.models = []
    elif result == "failed":
        ollama.create_status = 500
    code, output = download(f"http://{host}:{port}/v1")
    assert code == (1 if result in ("no_ollama", "no_base", "failed") else 0)

    for credentials in WITH_CREDENTIALS:
        _code, output = download(f"http://{credentials}{host}:{port}/v1")
        assert SECRET not in output and "Traceback" not in output
        assert "the configured address" in output


@pytest.mark.parametrize("credentials", WITH_CREDENTIALS)
def test_requests_refuse_credentials_without_repeating_them(ollama: Service, credentials: str) -> None:
    base_url = f"http://{credentials}127.0.0.1:{ollama.port}/v1"

    attempts = requests(base_url)
    attempts.append(lambda: create_model(base_url, MODEL, BASE))
    for request in attempts:
        with pytest.raises(ValueError, match="must not contain") as refused:
            request()
        assert SECRET not in str(refused.value)
    assert _model_state(base_url, BASE)[0] == "unreachable"
    assert ollama.requests == []


def test_addresses_in_messages() -> None:
    assert address("http://127.0.0.1:11434/v1?key=x") == "http://127.0.0.1:11434"
    assert address("https://[fd00::1]:8443/v1") == "https://[fd00::1]:8443"
    assert address("http://worker.test/v1") == "http://worker.test"
    for unusable in ("", "http://worker.test:port", "http://[bad", *WITH_CREDENTIALS):
        assert address(unusable) == "the configured address"
