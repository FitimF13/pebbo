"""Configuration from environment variables with local defaults.

The ``pebbo`` commands first turn the instance's settings file into these variables, see
:mod:`pebbo.settings`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from pebbo import speech_sources
from pebbo.languages import DEFAULT, DEFAULT_VOICE, LANGUAGES, SpeechLanguage


def _env(name: str, default: str) -> str:
    return os.environ.get(f"PEBBO_{name}", default)


def _language() -> str:
    code = _env("LANGUAGE", DEFAULT).lower()
    if code not in LANGUAGES:
        raise ValueError(f"PEBBO_LANGUAGE must be one of {', '.join(LANGUAGES)}.")
    return code


def _whisper(name: str, default: str) -> str:
    """A Whisper model. A network path or a foreign address is refused before anyone follows it."""
    value = _env(name, default)
    if speech_sources.unusable_whisper(value):
        raise ValueError(f"PEBBO_{name} must not be a network path or an address of another server.")
    return value


def _voice() -> str:
    value = _env("TTS_VOICE", DEFAULT_VOICE)
    if speech_sources.unusable_voice(value):
        raise ValueError("PEBBO_TTS_VOICE must not be a network path or an address.")
    return value


def _web_dist() -> str | None:
    """The PC app to serve: the configured one, else the one built in this checkout, if any."""
    configured = os.environ.get("PEBBO_WEB_DIST")
    if configured is not None:
        return configured or None  # An empty value switches the PC app off.
    built = Path(__file__).resolve().parents[3] / "apps" / "web" / "dist"
    return str(built) if (built / "index.html").is_file() else None


@dataclass(frozen=True)
class VoiceConfig:
    """Settings for the voice pipeline."""

    # What Pebbo hears and speaks. The display language of a browser or phone does not change it.
    language: str = field(default_factory=_language)
    whisper_model: str = field(default_factory=lambda: _whisper("WHISPER_MODEL", "large-v3-turbo"))
    whisper_device: str = field(default_factory=lambda: _env("WHISPER_DEVICE", "auto"))
    whisper_compute_type: str = field(default_factory=lambda: _env("WHISPER_COMPUTE_TYPE", "int8_float16"))
    # Used instead when there is no NVIDIA GPU, for example on an always-on mini PC.
    whisper_cpu_model: str = field(default_factory=lambda: _whisper("WHISPER_CPU_MODEL", "small"))
    tts_voice: str = field(default_factory=_voice)
    # Raises pitch and tempo of the voice by this factor, for example 1.1 for a cuter sound.
    tts_pitch: float = field(default_factory=lambda: float(_env("TTS_PITCH", "1.0")))
    llm_base_url: str = field(default_factory=lambda: _env("LLM_BASE_URL", "http://127.0.0.1:11434/v1"))
    # Ollama model that "pebbo download-models" derives from llm_base_model with a small context.
    llm_base_model: str = field(default_factory=lambda: _env("LLM_BASE_MODEL", "ministral-3:8b"))
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", "pebbo-ministral"))
    # Model that decides after each sentence what to remember or plan. Empty means llm_model.
    decision_model: str = field(default_factory=lambda: _env("DECISION_MODEL", ""))
    conversation_timeout: float = field(default_factory=lambda: float(_env("CONVERSATION_TIMEOUT", "20")))
    # Speak the first clause of an answer before its sentence is complete (pebbo.voice.first_words).
    speak_first_clause: bool = field(default_factory=lambda: _env("SPEAK_FIRST_CLAUSE", "1") == "1")
    # Keep the GPU at speed while someone speaks to Pebbo in a conversation (pebbo.voice.models).
    keep_gpu_awake: bool = field(default_factory=lambda: _env("KEEP_GPU_AWAKE", "0") == "1")
    require_wake_phrase: bool = field(default_factory=lambda: _env("REQUIRE_WAKE_PHRASE", "1") == "1")

    @property
    def speech_language(self) -> SpeechLanguage:
        return LANGUAGES[self.language]


@dataclass(frozen=True)
class ServerConfig:
    """Settings for the HTTP server."""

    host: str = field(default_factory=lambda: _env("HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(_env("PORT", "8100")))
    web_dist: str | None = field(default_factory=_web_dist)
    # This instance's name, for example "Zuhause" or "Büro", shown to the other instance.
    instance_name: str = field(default_factory=lambda: _env("INSTANCE_NAME", "Zuhause"))
    # The address other instances use to reach this one. Empty: http://<host>:<port>.
    public_url: str = field(default_factory=lambda: _env("PUBLIC_URL", ""))

    def own_address(self) -> str:
        if self.public_url:
            return self.public_url
        host = self.host
        if host.strip("[]") in ("0.0.0.0", "::"):  # noqa: S104 - comparing, not binding
            # Listening on all interfaces: tell the other instance an address it can reach.
            from pebbo.phones import local_addresses

            host = next(iter(local_addresses()), host)
        return f"http://{host}:{self.port}"
