"""Whether the configured speech models fit the language and are on this computer.

Only reads files: the installed Pocket TTS package, without importing it, because that would load
PyTorch, and the local model cache. It never loads a model and never contacts a server.
"""

from __future__ import annotations

import re
from importlib import util
from pathlib import Path

from pebbo.languages import DEFAULT_VOICE, SpeechLanguage


def _package_file(*parts: str) -> str:
    package = util.find_spec("pocket_tts")
    if package is None or package.origin is None:
        raise ModuleNotFoundError("pocket_tts")
    return Path(package.origin).parent.joinpath(*parts).read_text(encoding="utf-8")


def catalogue() -> frozenset[str]:
    """The voices Pocket TTS knows by name. Each has one file per language."""
    return frozenset(re.findall(r'^\s+"(\w+)": "hf://', _package_file("utils", "utils.py"), re.MULTILINE))


def _cached(repository: str, file: str, revision: str) -> bool:
    from huggingface_hub import try_to_load_from_cache

    return isinstance(try_to_load_from_cache(repository, file, revision=revision), str)


def _model_file_cached(language: SpeechLanguage, key: str) -> bool:
    """Whether the file that the language's model names under ``key`` is there, in the pinned version."""
    config = _package_file("config", f"{language.tts_model}.yaml")
    match = re.search(rf"^\s*{key}: hf://([^/\s]+/[^/\s]+)/(\S+)@(\w+)\s*$", config, re.MULTILINE)
    return match is not None and _cached(match[1], match[2], match[3])


def tts_model_downloaded(language: SpeechLanguage) -> bool:
    weights = _model_file_cached(language, "weights_path") or _model_file_cached(
        language, "weights_path_without_voice_cloning"
    )
    return weights and _model_file_cached(language, "tokenizer_path")


def voice_downloaded(language: SpeechLanguage, voice: str) -> bool:
    """Whether the voice is there for this language. A file of the owner's is always there."""
    if voice not in catalogue():
        return Path(voice).is_file()
    # The version the package loads. One from another version does not help it.
    address = r'"hf://([^/\s]+/[^/\s]+)/(\S+)@(\w+)"'
    match = re.search(f"return f{address}", _package_file("utils", "utils.py"))
    if match is None:
        return False
    return _cached(match[1], match[2].format(language=language.tts_model, name=voice), match[3])


def mismatch(language: SpeechLanguage, speech: tuple[str, str, str], voice: str) -> tuple[str, str] | None:
    """A model or voice that no download makes usable: what is wrong, and a setting that works.

    ``speech`` is the Whisper model, device and precision for this computer.
    """
    if speech[0].endswith(".en") and language.code != "en":
        message = f"The Whisper model only understands English, but the language is {language.name}."
        return message, "whisper_cpu_model=small" if speech[1] == "cpu" else "whisper_model=large-v3-turbo"
    if voice in catalogue():
        return None
    instead = f"tts_voice={DEFAULT_VOICE}"
    if not Path(voice).is_file():
        return "tts_voice is neither a voice of Pocket TTS nor a file on this computer.", instead
    if not voice.endswith(".safetensors") and not _model_file_cached(language, "weights_path"):
        message = (
            f"tts_voice is a recording. That needs the {language.name} Pocket TTS model with voice "
            "cloning, which is not on this computer and which Pebbo does not download."
        )
        return message, instead
    return None
