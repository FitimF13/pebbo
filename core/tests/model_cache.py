"""Empty stand-ins for the speech models Pebbo downloads, in Hugging Face's cache layout.

Repositories and versions come from the installed Pocket TTS package, so the tests notice when an
update of it changes what Pebbo has to look for.
"""

from __future__ import annotations

import re
import socket
from importlib import util
from pathlib import Path

import pytest
from huggingface_hub import constants

WHISPER_FILES = ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt")
WITHOUT_CLONING = "kyutai/pocket-tts-without-voice-cloning"


def package_file(*parts: str) -> str:
    package = util.find_spec("pocket_tts")
    assert package is not None and package.origin is not None
    return Path(package.origin).parent.joinpath(*parts).read_text("utf-8")


def add(cache: Path, repository: str, revision: str, *files: str) -> None:
    root = cache / f"models--{repository.replace('/', '--')}"
    (root / "refs").mkdir(parents=True, exist_ok=True)
    (root / "refs" / "main").write_text(revision)
    for file in files:
        path = root / "snapshots" / revision / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic")


def add_whisper(cache: Path, *files: str, repository: str = "Systran/faster-whisper-small") -> None:
    add(cache, repository, "a" * 40, *files)


def add_tts_model(cache: Path, model: str, *keys: str) -> None:
    """The files that the language's model names under ``keys``."""
    config = package_file("config", f"{model}.yaml")
    for key in keys:
        found = re.search(rf"^\s*{key}: hf://([^/\s]+/[^/\s]+)/(\S+)@(\w+)", config, re.MULTILINE)
        assert found is not None, key
        add(cache, found[1], found[3], found[2])


def voice_revision() -> str:
    found = re.search(r"embeddings/\{name\}\.safetensors@(\w+)", package_file("utils", "utils.py"))
    assert found is not None
    return found[1]


def add_voice(cache: Path, model: str, voice: str = "vera", revision: str | None = None) -> None:
    file = f"languages/{model}/embeddings/{voice}.safetensors"
    add(cache, WITHOUT_CLONING, revision or voice_revision(), file)


def fake_model_cache(cache: Path, model: str) -> None:
    """Everything one language needs, as Pebbo's own download leaves it."""
    add_whisper(cache, *WHISPER_FILES)
    add_tts_model(cache, model, "weights_path_without_voice_cloning", "tokenizer_path")
    add_voice(cache, model)


def isolate_doctor(monkeypatch: pytest.MonkeyPatch, folder: Path) -> Path:
    """Keep a doctor in this process away from the models and services of the computer it runs on.

    Its model cache is an own folder that is empty, and what it contacts by default are ports on
    which nothing listens. Returns the cache.
    """
    cache = folder / "model-cache"
    monkeypatch.setattr(constants, "HF_HUB_CACHE", str(cache))
    monkeypatch.setattr(constants, "HF_HUB_OFFLINE", True)
    monkeypatch.setenv("PEBBO_PORT", str(free_port()))
    monkeypatch.setenv("PEBBO_LLM_BASE_URL", f"http://127.0.0.1:{free_port()}/v1")
    return cache


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
