"""A stand-in for Ollama on 127.0.0.1, so tests run Pebbo's real requests and parsing without a model."""

from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Literal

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
class Visit:
    """How far one connection to the stand-in got, in seconds since it was accepted."""

    accepted: float = field(default_factory=time.monotonic)
    read: float | None = None
    answered: float | None = None

    def __str__(self) -> str:
        steps = [("read", self.read), ("answered", self.answered)]
        return ", ".join(f"{step} {'not yet' if at is None else f'after {at:.2f} s'}" for step, at in steps)


@dataclass
class FakeOllama:
    url: str
    brain: Brain
    requests: list[tuple[Kind, dict[str, Any]]] = field(default_factory=list)
    visits: list[Visit] = field(default_factory=list)

    def asked(self, kind: Kind) -> list[dict[str, Any]]:
        """The requests of one kind, oldest first."""
        return [body for sent, body in self.requests if sent == kind]

    def slow_visits(self) -> str:
        """For a failed test: was a request that got no answer in time stuck here, or did it never arrive?"""
        slow = [
            f"connection {number}: {visit}"
            for number, visit in enumerate(self.visits, start=1)
            if visit.answered is None or visit.answered > 1
        ]
        return "\n".join([f"The stand-in for the model accepted {len(self.visits)} connections.", *slow])


@contextmanager
def fake_ollama(brain: Brain) -> Iterator[FakeOllama]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            visit = arrived[self.client_address]
            visit.read = time.monotonic() - visit.accepted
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
            visit.answered = time.monotonic() - visit.accepted

        def log_message(self, *_args: Any) -> None:
            pass

    class Server(ThreadingHTTPServer):
        def process_request(self, request: Any, client_address: Any) -> None:
            # Noted before the connection gets its thread, which may start late.
            arrived[client_address] = Visit()
            ollama.visits.append(arrived[client_address])
            super().process_request(request, client_address)

    arrived: dict[Any, Visit] = {}
    server = Server(("127.0.0.1", 0), Handler)
    ollama = FakeOllama(f"http://127.0.0.1:{server.server_port}", brain)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        yield ollama
    except BaseException as error:
        error.add_note(ollama.slow_visits())
        raise
    else:
        # A fixture does not learn here that its test failed. pytest shows this output if it did.
        print(ollama.slow_visits(), file=sys.stderr)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
