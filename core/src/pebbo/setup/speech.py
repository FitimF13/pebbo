"""Whether the configured speech models fit the language and are on this computer.

Only reads files: the installed Pocket TTS package, without importing it, because that would load
PyTorch, and the local model cache. It never loads a model and never contacts a server.
"""

from __future__ import annotations

import re
from importlib import util
from pathlib import Path
from typing import NamedTuple

from pebbo import speech_sources
from pebbo.languages import DEFAULT_VOICE, SpeechLanguage

WHOLE_MODEL = "the whole model"

_ELSEWHERE = (
    "The Whisper model is a network path or an address. Pebbo reads a model only from this computer, or "
    f"downloads it from {speech_sources.REPOSITORY_FORM}."
)
_UNCLEAR = (
    "The Whisper model is written as owner/name. That can be a folder or a repository, and there is no "
    "such folder on this computer, so Pebbo asks nobody for it. For the repository, write "
    f"{speech_sources.REPOSITORY_FORM}. For a folder, write its full path."
)
VOICE_ELSEWHERE = "tts_voice is a network path or an address. Pebbo reads a voice only from this computer."
_UNKNOWN = (
    "The Whisper model is neither a model that can be downloaded by its name nor a folder on this computer."
)


class WhisperSource(NamedTuple):
    """Where a Whisper model comes from, and what is wrong if Pebbo does not ask for it."""

    # "name" of the library, "repository" by its address, "folder" on this computer, "unclear" for
    # owner/name without such a folder, or "unusable".
    kind: str
    # What the library knows it by: its name, the repository as owner/name, or the folder.
    model: str
    problem: str = ""


def whisper_source(value: str) -> WhisperSource:
    """Tell a folder of the owner's from a model to download, without asking another computer.

    The text decides first. Only a value that can be a path on this computer is looked up, and a
    folder that is there always wins, as it does in faster-whisper.
    """
    from faster_whisper.utils import _MODELS

    if named := speech_sources.repository(value):
        return WhisperSource("repository", named)
    if speech_sources.unusable_whisper(value):
        return WhisperSource("unusable", value, _ELSEWHERE)
    if Path(value).is_dir():
        return WhisperSource("folder", value)
    if value in _MODELS:
        return WhisperSource("name", value)
    if speech_sources.could_be_repository(value):
        return WhisperSource("unclear", value, _UNCLEAR)
    return WhisperSource("unusable", value, _UNKNOWN)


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


def is_recording(voice: str) -> bool:
    """Whether the voice is an audio file. Only that needs the model with voice cloning."""
    return voice not in catalogue() and not voice.endswith(".safetensors")


def tts_model_downloaded(language: SpeechLanguage, voice: str) -> bool:
    """Whether the variant that Pebbo loads for this voice is there. The other one does not count."""
    weights = "weights_path" if is_recording(voice) else "weights_path_without_voice_cloning"
    return _model_file_cached(language, weights) and _model_file_cached(language, "tokenizer_path")


def voice_downloaded(language: SpeechLanguage, voice: str) -> bool:
    """Whether the voice is there for this language. A file of the owner's is always there."""
    if voice not in catalogue():
        return not speech_sources.unusable_voice(voice) and Path(voice).is_file()
    # The version the package loads. One from another version does not help it.
    address = r'"hf://([^/\s]+/[^/\s]+)/(\S+)@(\w+)"'
    match = re.search(f"return f{address}", _package_file("utils", "utils.py"))
    if match is None:
        return False
    return _cached(match[1], match[2].format(language=language.tts_model, name=voice), match[3])


def missing_whisper_files(name: str) -> list[str]:
    """What faster-whisper needs of this model and does not find here. All of it if it is not there.

    ``name`` is the setting: a model's name, a repository or a folder.
    """
    from faster_whisper.utils import _MODELS, download_model
    from huggingface_hub.errors import IncompleteSnapshotError, LocalEntryNotFoundError

    source = whisper_source(name)
    if source.kind == "unusable":
        return [WHOLE_MODEL]
    own, model, incomplete = source.kind == "folder", source.model, False
    try:
        folder = Path(model) if own else Path(download_model(model, local_files_only=True))
    except IncompleteSnapshotError as error:
        folder, incomplete = Path(error.snapshot_path), True
    except (LocalEntryNotFoundError, ValueError):  # Missing, or no such model.
        return [WHOLE_MODEL]
    missing = [file for file in ("model.bin", "config.json") if not (folder / file).is_file()]
    if not any((folder / f"vocabulary.{kind}").is_file() for kind in ("json", "txt")):
        missing.append("vocabulary.json or vocabulary.txt")
    # For a model without a tokenizer of its own, faster-whisper takes the one of Whisper tiny.
    tiny = "openai/whisper-tiny" + (".en" if model.endswith(".en") else "")
    if not (folder / "tokenizer.json").is_file() and not _cached(tiny, "tokenizer.json", "main"):
        missing.append("tokenizer.json")
    # Large v3 and turbo hear in 128 frequency bands. Without this file the library computes 80, and
    # every transcription fails. Loading the model checks it for a model whose name does not tell.
    known_as = Path(model).name if own else _MODELS.get(model, model)
    if re.search("large-v3|turbo", known_as) and not (folder / "preprocessor_config.json").is_file():
        missing.append("preprocessor_config.json")
    return missing or (["a file"] if incomplete else [])


def multilingual_setting(speech: tuple[str, str, str]) -> str:
    """A setting that replaces the Whisper model this computer uses by one for every language."""
    return "whisper_cpu_model=small" if speech[1] == "cpu" else "whisper_model=large-v3-turbo"


def mismatch(
    language: SpeechLanguage, speech: tuple[str, str, str], voice: str, *, download: bool = False
) -> tuple[str, str] | None:
    """A model or voice that no download makes usable: what is wrong, and a setting that works.

    ``speech`` is the Whisper model, device and precision for this computer. Before a ``download``
    a model written as owner/name is always refused. Otherwise a complete copy in the model cache
    still counts, because loading it asks nobody.
    """
    source = whisper_source(speech[0])
    if source.kind == "unusable" or (
        source.kind == "unclear" and (download or missing_whisper_files(speech[0]))
    ):
        return source.problem, multilingual_setting(speech)
    if source.model.endswith(".en") and language.code != "en":
        message = f"The Whisper model only understands English, but the language is {language.name}."
        return message, multilingual_setting(speech)
    if voice in catalogue():
        return None
    instead = f"tts_voice={DEFAULT_VOICE}"
    if speech_sources.unusable_voice(voice):
        return VOICE_ELSEWHERE, instead
    if not Path(voice).is_file():
        return "tts_voice is neither a voice of Pocket TTS nor a file on this computer.", instead
    if is_recording(voice) and not _model_file_cached(language, "weights_path"):
        message = (
            f"tts_voice is a recording. That needs the {language.name} Pocket TTS model with voice "
            "cloning, which is not on this computer and which Pebbo does not download."
        )
        return message, instead
    return None
