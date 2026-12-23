"""``pebbo serve`` hands the access options and the protected log to the real start, without models."""

import logging
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from clients import local_client
from fastapi.testclient import TestClient
from loguru import logger

from pebbo import __main__ as command
from pebbo import netguard, runtime
from pebbo import store as storage
from pebbo.access import SERVER_OPTIONS
from pebbo.models_router import ModelRouter
from pebbo.voice import models, ollama_setup

# A synthetic stand-in for something an error could carry.
MARKER = "synthetic-content-5a8e"


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[list[tuple[Any, dict[str, Any]]]]:
    """What ``pebbo serve`` hands to uvicorn. Fakes stand in for the models and the server."""
    calls: list[tuple[Any, dict[str, Any]]] = []
    opened: list[storage.Store] = []

    class RecordedStore(storage.Store):
        def __init__(self, *arguments: Any, **options: Any) -> None:
            super().__init__(*arguments, **options)
            opened.append(self)

    settings = {"DATA_DIR": str(tmp_path), "WEB_DIST": "", "WHISPER_DEVICE": "cpu", "LOG_LEVEL": "INFO"}
    for name, value in {**settings, "HOST": "127.0.0.1", "PORT": "8100"}.items():
        monkeypatch.setenv(f"PEBBO_{name}", value)
    monkeypatch.setattr(storage, "Store", RecordedStore)
    monkeypatch.setattr(runtime, "prepare_environment", lambda *, offline=True: None)
    monkeypatch.setattr(models, "preload", lambda *_arguments: None)
    monkeypatch.setattr(ollama_setup, "warm_up", lambda *_arguments: None)
    monkeypatch.setattr(ModelRouter, "refresh", lambda _router: None)
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: calls.append((app, options)))
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield calls
    netguard.uninstall()
    logger.remove()
    logger.add(sys.stderr)
    root.handlers[:] = handlers
    root.setLevel(level)
    for store in opened:
        store.close()


def test_serve_starts_the_app_with_the_access_options_and_the_protected_log(
    served: list[tuple[Any, dict[str, Any]]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert command._serve() == 0

    ((app, options),) = served
    assert options == {"host": "127.0.0.1", "port": 8100, **SERVER_OPTIONS}
    # The served application is the one with the access rules.
    assert local_client(app).get("/health").status_code == 200
    assert local_client(app).get("/health", headers={"x-forwarded-for": "127.0.0.1"}).status_code == 403
    assert TestClient(app).get("/health").status_code == 403

    try:
        raise ValueError(f"cannot read {MARKER}")
    except ValueError as error:
        logger.exception("Reading failed")
        logging.getLogger("uvicorn.error").error("Exception in ASGI application\n", exc_info=error)
    logged = capsys.readouterr().err
    # One sink only, and it reduces attached errors, also those of the server.
    assert logged.count("Reading failed") == 1 and logged.count("Exception in ASGI application") == 1
    assert logged.count("builtins.ValueError") == 2 and MARKER not in logged
