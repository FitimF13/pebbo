"""Pebbo's language model during ``pebbo download-models``.

Pebbo derives its model from one the owner pulled into the Ollama on this computer. It never
replaces a model that exists, and it needs no Ollama here when another computer does the thinking.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from pebbo.config import VoiceConfig
from pebbo.models_router import has_model, listed_models, model_available
from pebbo.setup import home
from pebbo.setup.home import SetupError

LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


def address(url: str) -> str:
    """Scheme, host and port of an address, for messages. Never shows credentials."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        host, port = None, None
    if not host or "@" in url:  # An unescaped password can look like a host, a port or a path.
        return "the configured address"
    shown = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{shown}" + (f":{port}" if port is not None else "")


def on_this_computer(base_url: str) -> bool:
    return urlsplit(base_url).hostname in LOOPBACK


def compute_devices(database: Path) -> list[tuple[str, str]]:
    """Address and model of the other computers the owner added. Does not change the database."""
    if not database.exists():
        return []
    try:
        with closing(home.read_only(database)) as connection:
            if not home.has_table(connection, "compute_devices"):
                return []
            rows = connection.execute("SELECT base_url, model FROM compute_devices ORDER BY position, id")
            return [(row["base_url"], row["model"]) for row in rows]
    except sqlite3.Error:  # Reported by the doctor's database check.
        return []


def prepare_language_model(config: VoiceConfig, database: Path) -> str:
    """Create Pebbo's model if it is missing. Returns what happened, or raises ``SetupError``."""
    from pebbo.voice.ollama_setup import create_model

    where, model, base = address(config.llm_base_url), config.llm_model, config.llm_base_model
    if not on_this_computer(config.llm_base_url):
        return (
            f"The language model runs on another computer ({where}), so nothing is created here. "
            f"{model} must exist there."
        )
    try:
        installed = listed_models(config.llm_base_url)
    except (OSError, ValueError):
        if any(model_available(url, name) for url, name in compute_devices(database)):
            return "No Ollama answers on this computer. Another compute device runs the language model."
        raise SetupError(
            f"No Ollama answers at {where}. Start Ollama and repeat this command. The speech models "
            "are already downloaded."
        ) from None
    if has_model(installed, model):
        return f"Keep the existing Ollama model {model}."
    if not has_model(installed, base):
        raise SetupError(
            f"Ollama does not have the base model yet. Run: ollama pull {base}, then repeat this command."
        )
    try:
        create_model(config.llm_base_url, model, base)
    except (OSError, ValueError):
        raise SetupError(f"Ollama at {where} could not create {model}. See Ollama's own log.") from None
    return f"Created the Ollama model {model} from {base}."
