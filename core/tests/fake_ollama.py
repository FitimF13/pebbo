"""A stand-in for Ollama on 127.0.0.1, so tests run Pebbo's real requests and parsing without a model."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Literal

import pytest

from pebbo.voice import assistant

# What Pebbo asks the model for: which tools to use, whether a person really wants something, a
# routine in Pebbo's format, or an answer.
Kind = Literal["decide", "consent", "structure", "answer"]
Call = tuple[str, dict[str, Any]]


def kind_of(body: dict[str, Any]) -> Kind:
    if "response_format" in body:
        return "consent"
    names = [tool["function"]["name"] for tool in body.get("tools", [])]
    if "nothing" in names:
        return "decide"
    return "structure" if names else "answer"


def tool_calls(*calls: Call) -> dict[str, Any]:
    """The message of a model that calls tools, with the arguments as JSON text like Ollama's."""
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
            for name, arguments in calls
        ],
    }


def words(text: str) -> dict[str, Any]:
    return {"role": "assistant", "content": text}


def verdict(meaning: str, wanted: bool | None = None) -> dict[str, Any]:
    """The answer to the second look. By default ``wanted`` agrees with ``meaning``."""
    agrees = meaning in ("bitte", "zustimmung") if wanted is None else wanted
    return words(json.dumps({"meaning": meaning, "wanted": agrees}))


# Gives the message for a request. An exception becomes a server error.
Brain = Callable[[Kind, dict[str, Any]], dict[str, Any]]


@dataclass
class FakeOllama:
    url: str
    brain: Brain
    requests: list[tuple[Kind, dict[str, Any]]] = field(default_factory=list)

    def asked(self, kind: Kind) -> list[dict[str, Any]]:
        """The requests of one kind, oldest first."""
        return [body for sent, body in self.requests if sent == kind]


@contextmanager
def _time_for_the_stand_in() -> Iterator[None]:
    """The limits for a real model run in real time, and a busy computer can stand still that long.

    A test about a model that is too late sets its own limit within :func:`fake_ollama`, and takes it
    back there.
    """
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(assistant, "_DECISION_TIMEOUT_SECONDS", 60.0)
        patch.setattr(assistant, "_CONSENT_TIMEOUT_SECONDS", 60.0)
        yield


@contextmanager
def fake_ollama(brain: Brain) -> Iterator[FakeOllama]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            kind = kind_of(body)
            ollama.requests.append((kind, body))
            try:
                payload, status = json.dumps({"choices": [{"message": ollama.brain(kind, body)}]}), 200
            except Exception as error:
                payload, status = json.dumps({"error": str(error)}), 500
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload.encode())))
            self.end_headers()
            self.wfile.write(payload.encode())

        def log_message(self, *_args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    ollama = FakeOllama(f"http://127.0.0.1:{server.server_port}", brain)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        with _time_for_the_stand_in():
            yield ollama
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
