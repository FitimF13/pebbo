"""The relay as its operator starts it, with a certificate, on this computer's loopback address."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import os
import socket
import ssl
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from relay_home import Household, run, running, until
from relay_phone import SyntheticPhone
from websockets.asyncio.client import connect

from pebbo.app import create_app
from pebbo.phones import token_hash
from pebbo.remote.link import RelayLink
from pebbo.remote.storage import RelayBook


def certificate(directory: Path, address: str) -> tuple[Path, Path]:
    """A made-up certificate for one address, which vouches for itself, and its key."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Test relay")])
    now = datetime.now(UTC)
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(address))]), False)
        .sign(key, hashes.SHA256())
    )
    files = directory / "relay.pem", directory / "relay.key"
    files[0].write_bytes(made.public_bytes(serialization.Encoding.PEM))
    files[1].write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return files


@contextlib.asynccontextmanager
async def program(directory: Path, address: str) -> AsyncIterator[tuple[Household, str, Path]]:
    """``python -m pebbo.relay`` with a certificate for ``address``, and a household admitted there."""
    home = Household(directory)
    home.give_identity()
    pem, key = certificate(directory, address)
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    book = RelayBook(home.store)
    book.save(f"wss://127.0.0.1:{port}", True, shown="")
    setting = book.setting()
    assert setting is not None
    environ = {name: value for name, value in os.environ.items() if not name.startswith("PEBBO_")} | {
        "PEBBO_RELAY_INSTANCES": setting.admission,
        "PEBBO_RELAY_PORT": str(port),
        "PEBBO_RELAY_CERTIFICATE": str(pem),
        "PEBBO_RELAY_KEY": str(key),
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "pebbo.relay"],
        env=environ,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:

        def listening() -> bool:
            assert process.poll() is None, "The relay ended"
            with socket.socket() as probe:
                probe.settimeout(0.2)
                return probe.connect_ex(("127.0.0.1", port)) == 0

        await until(listening, 25)
        yield home, setting.address, pem
    finally:
        process.terminate()
        await asyncio.to_thread(process.wait, 10)


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(RelayLink.__init__, "__kwdefaults__", {"delays": (0.05, 0.2)})


async def state(home: Household, wanted: str) -> None:
    async with running(create_app(store=home.store)) as client, asyncio.timeout(15):
        while (await client.get("/api/control/relay")).json()["state"] != wanted:
            await asyncio.sleep(0.05)


def test_a_phone_reaches_its_pebbo_over_tls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def test() -> None:
        async with program(tmp_path, "127.0.0.1") as (home, address, pem):
            monkeypatch.setenv("SSL_CERT_FILE", str(pem))
            _, token = home.phone()
            found = RelayBook(home.store).access(token_hash(token))
            assert found is not None
            join = json.dumps({"v": 1, "route": found.route, "access": found.access})
            trusted = ssl.create_default_context(cafile=str(pem))
            async with running(create_app(store=home.store)):
                async with asyncio.timeout(15):
                    while True:  # Until the core has named its phone.
                        async with connect(f"{address}/v1/phone", ssl=trusted, proxy=None) as phone:
                            await phone.send(join)
                            with contextlib.suppress(Exception):
                                assert json.loads(await phone.recv()) == {"v": 1, "ready": True}
                                known = SyntheticPhone(home.fingerprint)
                                await phone.send(known.hello)
                                known.accept(bytes(await phone.recv()))  # type: ignore[arg-type]
                                await phone.send(known.open(token, found.access))
                                assert known.read(bytes(await phone.recv()))["type"] == "opened"  # type: ignore[arg-type]
                                await phone.send(known.request("GET", "/api/app/me"))
                                answer = known.read(bytes(await phone.recv()))  # type: ignore[arg-type]
                                assert answer["status"] == 200 and "Alex" in answer["body"]
                                return
                        await asyncio.sleep(0.1)

    run(test, 60)


def test_a_certificate_nobody_vouches_for_is_refused(tmp_path: Path) -> None:
    async def test() -> None:
        async with program(tmp_path, "127.0.0.1") as (home, _address, _pem):
            await state(home, "unreachable")

    run(test, 60)


def test_a_certificate_for_another_address_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def test() -> None:
        async with program(tmp_path, "127.0.0.2") as (home, _address, pem):
            monkeypatch.setenv("SSL_CERT_FILE", str(pem))
            await state(home, "unreachable")

    run(test, 60)
