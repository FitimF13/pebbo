"""Loads Pocket TTS without its voice cloning variant.

Left alone, the library always asks for the weights with voice cloning first, from a repository
whose files are given out only to people who accept its terms, and takes the open ones when that
fails. Pebbo speaks with voices that need no cloning, so here the first request is refused before
it leaves the library, which then goes on with the open weights as it does without access.
"""

from __future__ import annotations

from contextvars import ContextVar
from pathlib import Path
from typing import Any

from huggingface_hub import hf_hub_download
from pocket_tts import TTSModel
from pocket_tts.models import tts_model
from pocket_tts.utils import utils

from pebbo import speech_sources

OPEN = "hf://kyutai/pocket-tts-without-voice-cloning/"
CLONING = "hf://kyutai/pocket-tts/"

_cloning: ContextVar[bool] = ContextVar("cloning", default=False)


class RefusedFileError(OSError):
    """Pebbo does not fetch this file. The library treats it like one it has no access to."""


def _fetch(address: str) -> Path:
    if speech_sources.network_path(address):
        raise RefusedFileError("Pebbo reads speech files only from this computer.")
    if "://" not in address or address.startswith(OPEN):
        return Path(utils.download_if_necessary(address))
    if not (_cloning.get() and address.startswith(CLONING)):
        raise RefusedFileError("Pebbo uses only the open files of Pocket TTS.")
    file, _, revision = address.removeprefix(CLONING).partition("@")
    # Also during a download: only a copy the owner fetched is used, and nobody is asked for one.
    return Path(hf_hub_download("kyutai/pocket-tts", file, revision=revision, local_files_only=True))


tts_model.download_if_necessary = _fetch


def load_tts(language: str, *, cloning: bool = False, **options: Any) -> Any:
    """Load the Pocket TTS model of a language.

    ``cloning`` takes the variant with voice cloning if it is on this computer. Only a voice that
    is a recording needs it.
    """
    token = _cloning.set(cloning)
    try:
        return TTSModel.load_model(language=language, **options)
    finally:
        _cloning.reset(token)
