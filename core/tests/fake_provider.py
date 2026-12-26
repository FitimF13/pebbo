"""A stand-in for a provider outside the home: an https service on 127.0.0.1 with its own certificate.

Pebbo is told the name ``HOST``. The stand-in for the look-up of names leads it to this service, as
the real one would lead to the internet. Every other name fails, so nothing else can be reached.
"""

from __future__ import annotations

import datetime
import ipaddress
import json
import socket
import ssl
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from pebbo.local_http import Address

HOST = "provider.example"
OTHER_HOST = "second.example"
ADDRESS = f"https://{HOST}/v1"
MODEL = "synthetic-large"
KEY = "synthetic-key-of-alex"


@lru_cache(maxsize=1)
def certificate() -> tuple[bytes, bytes]:
    """A self-signed certificate for ``HOST`` and its key, made for this run of the tests."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
    now = datetime.datetime.now(datetime.UTC)
    signed = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(HOST), x509.DNSName(OTHER_HOST)]), critical=False
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    secret = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return signed.public_bytes(serialization.Encoding.PEM), secret


def trusting() -> ssl.SSLContext:
    """What Pebbo uses to check certificates, trusting only the stand-in's."""
    return ssl.create_default_context(cadata=certificate()[0].decode())


@dataclass
class Received:
    path: str
    headers: dict[str, str]
    content: bytes

    @property
    def body(self) -> dict[str, Any]:
        body = json.loads(self.content)
        assert isinstance(body, dict)
        return body


def says(text: str, **choice: Any) -> dict[str, Any]:
    return {
        "choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop", **choice}]
    }


@dataclass
class FakeProvider:
    port: int
    reply: Any = field(default_factory=lambda: says("Wegen der Streuung."))
    status: int = 200
    location: str = ""
    # Called when a request has arrived, before it is answered.
    before: Callable[[], object] = lambda: None
    # Called for every look-up of a name.
    looking_up: Callable[[], object] = lambda: None
    requests: list[Received] = field(default_factory=list)
    connections: int = 0
    looked_up: list[str] = field(default_factory=list)

    def resolve(self, host: str, port: int) -> list[Address]:
        self.looked_up.append(host)
        self.looking_up()
        if (host, port) != (HOST, 443):
            raise OSError("No such host in this test")
        return [(socket.AF_INET, ("127.0.0.1", self.port))]


@contextmanager
def fake_provider() -> Iterator[FakeProvider]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            content = self.rfile.read(int(self.headers["Content-Length"]))
            provider.requests.append(Received(self.path, dict(self.headers.items()), content))
            provider.before()
            reply = provider.reply
            payload = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
            self.send_response(provider.status)
            if provider.location:
                self.send_header("Location", provider.location)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST

        def log_message(self, *_args: Any) -> None:
            pass

    class Server(ThreadingHTTPServer):
        def get_request(self) -> tuple[socket.socket, Any]:
            provider.connections += 1
            return super().get_request()

        def handle_error(self, *_args: Any) -> None:
            pass  # Pebbo hangs up on purpose when a request is stopped.

    server = Server(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with TemporaryDirectory() as folder:
        for name, content in zip(("cert", "key"), certificate(), strict=True):
            Path(folder, name).write_bytes(content)
        context.load_cert_chain(Path(folder, "cert"), Path(folder, "key"))
    server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    provider = FakeProvider(server.server_port)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    assert ipaddress.ip_address(str(server.server_address[0])).is_loopback
    try:
        yield provider
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
