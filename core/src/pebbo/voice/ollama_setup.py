"""Prepare the local Ollama model Pebbo talks to."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from pebbo.local_http import MODEL_ANSWER, fetch, server_url

CONTEXT_LENGTH = 4096


def _api(base_url: str, path: str, body: dict[str, Any], timeout: float) -> bytes:
    server = server_url(base_url)
    if urlsplit(server).hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("Pebbo only prepares models on a local Ollama server.")
    return fetch(f"{server}{path}", body, timeout=timeout, limit=MODEL_ANSWER)


def llm_request(
    base_url: str,
    path: str,
    body: dict[str, Any],
    timeout: float,
    *,
    allowed: Callable[[], bool] | None = None,
) -> bytes:
    """A request to the Ollama server of a compute device, on this computer or the home network.

    Unlike model preparation, conversations, decisions and routine drafts also run on other
    computers the owner listed (see ``pebbo.models_router``). Public addresses, proxies and
    redirects are refused (see ``pebbo.local_http``).
    """
    url = f"{server_url(base_url)}{path}"
    return fetch(url, body, timeout=timeout, limit=MODEL_ANSWER, allowed=allowed)


def create_model(base_url: str, model: str, base_model: str) -> None:
    """Derive Pebbo's model from an installed base model with a small context window.

    A small context keeps the model and Whisper together in 8 GB of GPU memory.
    """
    _api(
        base_url,
        "/api/create",
        {"model": model, "from": base_model, "parameters": {"num_ctx": CONTEXT_LENGTH}, "stream": False},
        timeout=600,
    )


def warm_up(base_url: str, model: str) -> None:
    """Load the model into memory and keep it there, so the first answer is fast."""
    llm_request(base_url, "/api/generate", {"model": model, "keep_alive": -1, "stream": False}, timeout=300)
