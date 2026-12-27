"""An answer from a service at home, and a download, end at a fixed size and time (decision 207).

Every service is a stand-in on 127.0.0.1 with synthetic content, over HTTP or with a certificate that
exists for one test. Times pass on a clock of the test or are cut short, so nobody waits for them.
"""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
import threading
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future
from http.client import HTTPSConnection
from pathlib import Path
from types import SimpleNamespace
from typing import Any, BinaryIO

import httpcore2
import httpx2
import pytest
from pipecat.frames.frames import (
    ErrorFrame,
    Frame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection
from raw_service import RawService, raw_service
from tls import Authority

from pebbo import local_http, netguard, runtime
from pebbo.chat import complete
from pebbo.instances.peers import http_transport
from pebbo.local_http import TooLongError, request
from pebbo.models_router import listed_models
from pebbo.setup import doctor
from pebbo.voice import local_llm
from pebbo.voice.local_llm import LocalOllamaLLMService, home_client
from pebbo.voice.ollama_setup import llm_request

LIMIT = 100_000
MODEL = "synthetic-model"


@pytest.fixture(scope="module")
def authority() -> Authority:
    return Authority()


@pytest.fixture(params=["http", "https"])
def service(
    request: pytest.FixtureRequest, authority: Authority, monkeypatch: pytest.MonkeyPatch
) -> Iterator[RawService]:
    """The same stand-in without and with TLS, whose certificate the clients trust."""
    trusted = authority.trusted()
    monkeypatch.setattr(ssl, "create_default_context", lambda *_args, **_options: trusted)
    monkeypatch.setattr(httpcore2, "default_ssl_context", lambda **_options: trusted)
    with raw_service(authority.server("127.0.0.1") if request.param == "https" else None) as stand_in:
        yield stand_in


def head(status: int, *headers: str) -> bytes:
    return "\r\n".join([f"HTTP/1.1 {status} Synthetic", *headers, "", ""]).encode()


def chunk(data: bytes) -> bytes:
    return f"{len(data):x}\r\n".encode() + data + b"\r\n"


def with_length(status: int, body: bytes) -> Iterable[bytes]:
    return [head(status, f"Content-Length: {len(body)}"), body]


def in_chunks(status: int, body: bytes) -> Iterable[bytes]:
    pieces = [body[start : start + 4096] for start in range(0, len(body), 4096)]
    return [head(status, "Transfer-Encoding: chunked"), *map(chunk, pieces), b"0\r\n\r\n"]


# One request --------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [200, 500])
@pytest.mark.parametrize("framed", [with_length, in_chunks])
def test_an_answer_may_reach_the_limit_and_not_pass_it(
    service: RawService, framed: Callable[[int, bytes], Iterable[bytes]], status: int
) -> None:
    body = b"x" * LIMIT
    service.answer = lambda: framed(status, body)
    assert request(service.url, timeout=10, limit=LIMIT) == (status, body)
    assert service.closed.wait(10)

    service.closed.clear()
    with pytest.raises(TooLongError):
        request(service.url, timeout=10, limit=LIMIT - 1)
    assert service.closed.wait(10)


def endless(start: bytes, piece: bytes) -> Iterator[bytes]:
    yield start
    while True:
        yield piece


@pytest.mark.parametrize("status", [200, 500])
@pytest.mark.parametrize(
    ("headers", "piece"),
    [
        (["Connection: close"], b"x" * 4096),
        (["Transfer-Encoding: chunked"], chunk(b"x" * 4096)),
        # Python's own client would read this one to its end, whatever amount it is asked for.
        (["Transfer-Encoding: chunked", "", "-1"], b"x" * 4096),
    ],
    ids=["no length", "chunks", "negative chunk"],
)
def test_an_answer_without_an_end_is_cut_off(
    service: RawService, status: int, headers: list[str], piece: bytes
) -> None:
    start = head(status, *headers) if "" not in headers else head(status, *headers)[:-2]
    service.answer = lambda: endless(start, piece)
    with pytest.raises(OSError):
        request(service.url, timeout=10, limit=LIMIT)
    assert service.closed.wait(10)


def test_an_announced_size_above_the_limit_is_not_even_read(service: RawService) -> None:
    service.answer = lambda: [head(200, f"Content-Length: {10**15}")]
    with pytest.raises(TooLongError):
        request(service.url, timeout=10, limit=LIMIT)
    assert service.closed.wait(10)


def test_half_an_answer_is_no_answer(service: RawService) -> None:
    service.answer = lambda: [head(200, "Content-Length: 10"), b"12345"]
    with pytest.raises(TimeoutError):  # The connection stays open and nothing comes any more.
        request(service.url, timeout=0.2, limit=LIMIT)
    assert service.closed.wait(10)

    service.hang_up = True
    with pytest.raises(OSError, match="valid HTTP"):
        request(service.url, timeout=10, limit=LIMIT)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The time as ``local_http`` sees it. Waiting for a connection still uses the real one."""
    now = [1000.0]
    monkeypatch.setattr(local_http, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


@pytest.mark.parametrize("where", ["headers", "body"])
def test_an_answer_that_drips_ends_after_twice_the_time(
    service: RawService, clock: list[float], where: str
) -> None:
    def drips() -> Iterator[bytes]:
        yield b"HTTP/1.1 200 Synthetic\r\n" if where == "headers" else head(200, "Connection: close")
        while True:
            clock[0] += 4  # Never as long as one wait may be.
            yield b"X-Drip: 1\r\n" if where == "headers" else b"x"

    service.answer = drips
    with pytest.raises(TimeoutError):
        request(service.url, timeout=10, limit=LIMIT)
    assert service.closed.wait(10)


def test_a_model_may_be_silent_as_long_as_before(service: RawService, clock: list[float]) -> None:
    def thinks() -> Iterator[bytes]:
        clock[0] += 9.9  # Loading the model, or a long thought.
        yield head(200, "Content-Length: 4")
        clock[0] += 9.9
        yield b"done"

    service.answer = thinks
    assert request(service.url, timeout=10, limit=LIMIT) == (200, b"done")


# Every caller -------------------------------------------------------------------------------------


def message(text: str) -> bytes:
    return json.dumps({"choices": [{"message": {"role": "assistant", "content": text}}]}).encode()


def many_models(count: int) -> bytes:
    entry = {"object": "model", "created": 1_700_000_000, "owned_by": "synthetic-owner"}
    return json.dumps(
        {"data": [{"id": f"synthetic-model-{n}:latest", **entry} for n in range(count)]}
    ).encode()


Caller = tuple[Callable[[str], object], bytes, bytes]
CALLERS: dict[str, Caller] = {
    # What it calls, a long answer that is real, and one that no service gives.
    "chat": (lambda url: complete(f"{url}/v1", MODEL, []), message("Wörter " * 60_000), message("x" * 2**22)),
    "decision": (
        lambda url: llm_request(url, "/v1/chat/completions", {}, 10),
        message("Wörter " * 60_000),
        message("x" * 2**22),
    ),
    "models": (lambda url: listed_models(f"{url}/v1", 10), many_models(10_000), many_models(50_000)),
    "instance": (
        lambda url: http_transport(f"{url}/api/peer/v2/pair", {}, ""),
        json.dumps(
            {"token": "t" * 43, "name": "ä" * 40, "status": "received", "delivery": "a" * 32}
        ).encode(),
        json.dumps({"token": "t" * 2**16}).encode(),
    ),
}


@pytest.mark.parametrize("name", CALLERS)
def test_every_caller_takes_a_long_answer_and_refuses_one_without_measure(name: str) -> None:
    send, long, too_long = CALLERS[name]
    with raw_service() as service:
        service.answer = lambda: with_length(200, long)
        assert send(service.url)
        for status in (200, 503):
            service.closed.clear()
            service.answer = lambda status=status: in_chunks(status, too_long)  # type: ignore[misc]
            with pytest.raises(TooLongError):
                send(service.url)
            assert service.closed.wait(10)


def test_doctor_reads_no_long_answer_of_another_program() -> None:
    with raw_service() as service:
        service.answer = lambda: endless(head(200, "Connection: close"), b"x" * 4096)
        server = SimpleNamespace(host="127.0.0.1", port=service.port)
        [found] = doctor._port(server, Path("instance"))  # type: ignore[arg-type]
        assert found.status == "error" and "Another program" in found.message
        assert service.closed.wait(10)


# The streamed answer of a conversation ------------------------------------------------------------


def event(word: str) -> bytes:
    choice = {"index": 0, "delta": {"role": "assistant", "content": word}, "finish_reason": None}
    data = {"id": "s", "object": "chat.completion.chunk", "created": 0, "model": MODEL, "choices": [choice]}
    return chunk(f"data: {json.dumps(data)}\n\n".encode())


STREAMED = head(200, "Content-Type: text/event-stream", "Transfer-Encoding: chunked")


async def read_all(url: str) -> int:
    async with home_client() as client, client.stream("POST", url, json={}) as response:
        return sum([len(part) async for part in response.aiter_bytes()])


@pytest.mark.parametrize("status", [200, 500])
def test_a_streamed_answer_ends_at_its_limit(
    service: RawService, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    monkeypatch.setattr(local_llm, "MOST_BYTES", LIMIT)
    service.answer = lambda: in_chunks(status, b"x" * LIMIT)
    assert asyncio.run(read_all(service.url)) == LIMIT

    service.closed.clear()
    service.answer = lambda: endless(head(status, "Transfer-Encoding: chunked"), chunk(b"x" * 4096))
    with pytest.raises(httpx2.RemoteProtocolError, match="too long"):
        asyncio.run(read_all(service.url))
    assert service.closed.wait(10)


@pytest.mark.parametrize("where", ["before the answer", "in the answer"])
def test_a_streamed_answer_ends_after_its_time(
    service: RawService, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    monkeypatch.setattr(local_llm, "MOST_SECONDS", 0.3)
    # Silence from here on. A single wait may still take ten minutes.
    service.answer = lambda: [] if where == "before the answer" else [STREAMED, event("Hallo")]
    with pytest.raises(httpx2.ReadTimeout, match="too long"):
        asyncio.run(read_all(service.url))
    assert service.closed.wait(10)


def test_a_compressed_answer_is_not_unpacked(service: RawService) -> None:
    service.answer = lambda: [head(200, "Content-Encoding: gzip", "Content-Length: 3"), b"abc"]
    with pytest.raises(httpx2.RemoteProtocolError, match="compressed"):
        asyncio.run(read_all(service.url))
    assert b"accept-encoding: identity\r\n" in service.requests[0].lower()
    assert service.closed.wait(10)


def test_an_interruption_closes_the_streamed_answer(
    service: RawService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As in a conversation: Pipecat cancels what is being answered, and the model can stop."""
    service.answer = lambda: endless(STREAMED, event("Hallo"))

    async def scene() -> None:
        llm = LocalOllamaLLMService(
            base_url=f"{service.url}/v1", settings=LocalOllamaLLMService.Settings(model=MODEL)
        )
        spoken = asyncio.Event()

        async def push(_text: str) -> None:
            spoken.set()

        monkeypatch.setattr(llm, "_push_llm_text", push)
        context = LLMContext()
        context.add_message({"role": "user", "content": "Hallo"})
        answering = asyncio.create_task(llm._process_context(context))
        try:
            async with asyncio.timeout(10):
                await spoken.wait()
                answering.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await answering
                # Closed by the interruption alone: the client itself is still open here.
                assert await asyncio.to_thread(service.closed.wait, 10)
        finally:
            answering.cancel()
            await llm._client.close()

    asyncio.run(scene())


def tool_call() -> bytes:
    call = {"index": 0, "id": "c", "type": "function", "function": {"name": "synthetic", "arguments": "{}"}}
    choice = {"index": 0, "delta": {"tool_calls": [call]}, "finish_reason": None}
    data = {"id": "s", "object": "chat.completion.chunk", "created": 0, "model": MODEL, "choices": [choice]}
    return chunk(f"data: {json.dumps(data)}\n\n".encode())


@pytest.mark.parametrize("cut_off", [False, True])
def test_an_answer_that_is_cut_off_is_no_complete_one(
    service: RawService, monkeypatch: pytest.MonkeyPatch, cut_off: bool
) -> None:
    """What was handed on stays. Pipecat reports an error and runs no tool the answer asked for."""
    if cut_off:
        monkeypatch.setattr(local_llm, "MOST_SECONDS", 2.0)
    end = [] if cut_off else [chunk(b"data: [DONE]\n\n"), b"0\r\n\r\n"]
    service.answer = lambda: [STREAMED, event("Hallo"), tool_call(), *end]
    passed: list[Frame] = []
    called: list[Any] = []

    async def scene() -> None:
        llm = LocalOllamaLLMService(
            base_url=f"{service.url}/v1", settings=LocalOllamaLLMService.Settings(model=MODEL)
        )

        async def push(frame: Frame, _direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
            passed.append(frame)

        async def run(calls: Any) -> None:
            called.extend(calls)

        monkeypatch.setattr(llm, "push_frame", push)
        monkeypatch.setattr(llm, "run_function_calls", run)
        context = LLMContext()
        context.add_message({"role": "user", "content": "Hallo"})
        try:
            await llm.process_frame(LLMContextFrame(context), FrameDirection.DOWNSTREAM)
        finally:
            await llm._client.close()

    asyncio.run(scene())
    kinds = (LLMFullResponseStartFrame, LLMTextFrame, ErrorFrame, LLMFullResponseEndFrame)
    seen = [type(frame) for frame in passed if isinstance(frame, kinds)]
    assert seen == [kind for kind in kinds if cut_off or kind is not ErrorFrame]
    assert [frame.text for frame in passed if isinstance(frame, LLMTextFrame)] == ["Hallo"]
    assert len(called) == (0 if cut_off else 1)


# Downloading the speaker model --------------------------------------------------------------------

FILE = b"synthetic model " * 1000


@pytest.fixture
def github(authority: Authority, monkeypatch: pytest.MonkeyPatch) -> Iterator[RawService]:
    """Stands in for the allowed hosts, whose names lead to it and nowhere else."""
    trusted, lookup = authority.trusted(), socket.getaddrinfo
    monkeypatch.setattr(ssl, "_create_default_https_context", lambda *_args, **_options: trusted)

    def names(host: Any, port: Any = None, *args: Any, **options: Any) -> Any:
        known = host in ("github.com", "files.githubusercontent.com")
        return lookup("127.0.0.1" if known else host, port, *args, **options)

    monkeypatch.setattr(socket, "getaddrinfo", names)
    with raw_service(authority.server("github.com", "files.githubusercontent.com")) as service:
        netguard.allow(runtime.SPEAKER_MODEL_HOSTS)
        yield service
        netguard.revoke(runtime.SPEAKER_MODEL_HOSTS)


def redirect(location: str) -> bytes:
    return head(302, f"Location: {location}", "Content-Length: 0")


def test_a_download_follows_a_redirect_to_an_allowed_https_address(
    github: RawService, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = [
        [redirect(f"https://files.githubusercontent.com:{github.port}/a/model.onnx?part=1&sig=a%2Fb")],
        with_length(200, FILE),
    ]
    github.answer = lambda: answers.pop(0)
    target = tmp_path / "models" / "model.onnx"
    with raw_service() as proxy:
        for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY"):
            monkeypatch.setenv(name, proxy.url)
        runtime.download(f"https://github.com:{github.port}/model.onnx", target)
        assert proxy.requests == []
    assert target.read_bytes() == FILE and list(target.parent.iterdir()) == [target]
    assert github.requests[1].startswith(b"GET /a/model.onnx?part=1&sig=a%2Fb HTTP/1.1\r\n")


@pytest.mark.parametrize(
    "location",
    [
        "http://github.com:{port}/model.onnx",
        "https://127.0.0.1:{port}/model.onnx",
        "https://github.com.example:{port}/model.onnx",
        "https://githubusercontent.com:{port}/model.onnx",
        "https://huggingface.co:{port}/model.onnx",
        "https://user:word@github.com:{port}/model.onnx",
        "file:///model.onnx",
    ],
)
def test_a_download_goes_nowhere_else(github: RawService, tmp_path: Path, location: str) -> None:
    github.answer = lambda: [redirect(location.format(port=github.port))]
    with pytest.raises(ValueError, match="only downloaded over HTTPS"):
        runtime.download(f"https://github.com:{github.port}/model.onnx", tmp_path / "model.onnx")
    assert len(github.requests) == 1 and list(tmp_path.iterdir()) == []


def test_a_download_does_not_run_in_circles(github: RawService, tmp_path: Path) -> None:
    github.answer = lambda: [redirect("/model.onnx")]
    with pytest.raises(OSError, match="too often"):
        runtime.download(f"https://github.com:{github.port}/model.onnx", tmp_path / "model.onnx")
    assert len(github.requests) == 6 and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (lambda: [head(200, f"Content-Length: {len(FILE) + 1}"), FILE], OSError),
        (lambda: [head(200, f"Content-Length: {len(FILE) + 1}"), FILE], TimeoutError),
        (lambda: endless(head(200, "Transfer-Encoding: chunked"), chunk(FILE)), TooLongError),
        (lambda: with_length(200, FILE * 100), TooLongError),
        (lambda: [head(200, "Connection: close"), FILE], OSError),
        (lambda: with_length(404, FILE), OSError),
    ],
    ids=["incomplete", "stuck", "endless", "too long", "no end named", "not found"],
)
def test_what_did_not_arrive_whole_leaves_nothing_behind(
    github: RawService,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: Callable[[], Iterable[bytes]],
    error: type[Exception],
) -> None:
    monkeypatch.setattr(runtime, "MOST_BYTES", LIMIT)
    if error is TimeoutError:
        monkeypatch.setattr(runtime, "MOST_SECONDS", 0.5)
    github.hang_up = error is OSError
    target = tmp_path / "model.onnx"
    target.write_bytes(b"an earlier file")
    github.answer = answer
    with pytest.raises(error):
        runtime.download(f"https://github.com:{github.port}/model.onnx", target)
    assert target.read_bytes() == b"an earlier file" and list(tmp_path.iterdir()) == [target]
    assert github.closed.wait(10)


def ended(work: Callable[[], None]) -> Exception | None:
    """How ``work`` ended. Fails if it still waits long after its time."""
    result: Future[Exception | None] = Future()

    def run() -> None:
        try:
            work()
        except Exception as error:
            result.set_result(error)
        else:
            result.set_result(None)

    threading.Thread(target=run, daemon=True).start()
    try:
        return result.result(15)
    except TimeoutError:
        pytest.fail("The download waits longer than its time.")


@pytest.mark.parametrize("redirected", [False, True], ids=["first host", "after a redirect"])
@pytest.mark.parametrize("stuck", ["look-up", "handshake"])
def test_the_time_for_a_download_covers_every_step(
    github: RawService, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stuck: str, redirected: bool
) -> None:
    monkeypatch.setattr(runtime, "MOST_SECONDS", 3.0 if redirected else 0.5)
    host = "files.githubusercontent.com" if redirected else "github.com"
    release, late, lookup = threading.Event(), threading.Event(), socket.getaddrinfo

    def names(name: Any, *args: Any, **options: Any) -> Any:
        if stuck == "look-up" and name == host:
            release.wait(60)
            try:
                return lookup(name, *args, **options)
            finally:
                late.set()
        return lookup(name, *args, **options)

    monkeypatch.setattr(socket, "getaddrinfo", names)
    # Takes a connection and never says a word, not even for TLS.
    with socket.create_server(("127.0.0.1", 0)) as silent:
        port = silent.getsockname()[1] if stuck == "handshake" else github.port
        address = f"https://{host}:{port}/model.onnx"
        github.answer = lambda: [redirect(address)]
        first = f"https://github.com:{github.port}/model.onnx" if redirected else address
        try:
            error = ended(lambda: runtime.download(first, tmp_path / "model.onnx"))
        finally:
            release.set()
    assert isinstance(error, TimeoutError) and list(tmp_path.iterdir()) == []
    if stuck == "look-up":
        assert late.wait(10)  # An answer that comes too late opens no connection any more.
    assert len(github.requests) == int(redirected)


def test_no_address_is_tried_after_the_time_for_a_download(
    github: RawService, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lookup, clock = socket.getaddrinfo, SimpleNamespace(now=0.0)
    monkeypatch.setattr("time.monotonic", lambda: clock.now)
    tried: list[float | None] = []

    def twice(name: Any, *args: Any, **options: Any) -> Any:
        clock.now += runtime.MOST_SECONDS - 60
        return lookup(name, *args, **options) * 2

    def refuse(self: socket.socket, _address: Any) -> None:
        tried.append(self.gettimeout())
        clock.now += self.gettimeout() or 0.0
        raise TimeoutError

    monkeypatch.setattr(socket, "getaddrinfo", twice)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    with pytest.raises(TimeoutError, match="takes too long"):
        runtime.download(f"https://github.com:{github.port}/model.onnx", tmp_path / "model.onnx")
    assert tried == [60.0] and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("left", [10.0, 0.0])
def test_a_request_for_a_download_has_only_the_time_the_handshake_left(
    github: RawService, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, left: float
) -> None:
    clock, connect, request = SimpleNamespace(now=0.0), HTTPSConnection.connect, HTTPSConnection.request
    monkeypatch.setattr("time.monotonic", lambda: clock.now)
    sent: list[float | None] = []

    def slow(self: HTTPSConnection) -> None:
        connect(self)
        clock.now += runtime.MOST_SECONDS - left

    def send(self: HTTPSConnection, *args: Any, **options: Any) -> None:
        sent.append(self.sock.gettimeout())
        request(self, *args, **options)

    monkeypatch.setattr(HTTPSConnection, "connect", slow)
    monkeypatch.setattr(HTTPSConnection, "request", send)
    github.answer = lambda: [head(200, f"Content-Length: {len(FILE)}") + FILE]
    target = tmp_path / "model.onnx"
    error = ended(lambda: runtime.download(f"https://github.com:{github.port}/model.onnx", target))
    assert (error is None, sent, target.exists()) == ((True, [left], True) if left else (False, [], False))


@pytest.mark.parametrize("second", ["arrives", "fails"])
def test_two_downloads_of_a_file_at_the_same_time_do_not_disturb_each_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second: str
) -> None:
    target, other = tmp_path / "model.onnx", FILE.upper()
    target.write_bytes(b"an earlier file")

    def receive(url: str, file: BinaryIO, _hosts: Any) -> None:
        if url.endswith("/second"):
            file.write(other)
            if second == "fails":
                raise ConnectionResetError("synthetic")
            return
        file.write(FILE[:100])
        file.flush()
        if second == "fails":
            with pytest.raises(ConnectionResetError, match="synthetic"):
                runtime.download("https://github.com/second", target)
        else:
            runtime.download("https://github.com/second", target)
        assert target.read_bytes() == (b"an earlier file" if second == "fails" else other)
        file.write(FILE[100:])

    monkeypatch.setattr(runtime, "_receive", receive)
    runtime.download("https://github.com/first", target)
    assert target.read_bytes() == FILE and list(tmp_path.iterdir()) == [target]
