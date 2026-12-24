"""One core hears and speaks the language its owner chose, with models that are really there.

No test loads a model. The model cache holds empty stand-ins, and every connection outside this
computer is refused.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from huggingface_hub import constants
from huggingface_hub.errors import LocalEntryNotFoundError
from loguru import logger
from model_cache import add, add_tts_model, add_voice, add_whisper, fake_model_cache, voice_revision
from pipecat.services.pocket_tts.tts import language_to_pocket_tts_language
from pipecat.transcriptions.language import Language
from pocket_tts.utils.utils import _ORIGINS_OF_PREDEFINED_VOICES, download_if_necessary, get_predefined_voice

from pebbo import netguard
from pebbo.__main__ import main
from pebbo.config import VoiceConfig
from pebbo.languages import DEFAULT_VOICE, LANGUAGES, SpeechLanguage
from pebbo.setup import doctor, speech
from pebbo.setup.report import Item
from pebbo.store import Store
from pebbo.tools.registry import ToolRegistry
from pebbo.voice import models
from pebbo.voice.honesty import HonestSpeech
from pebbo.voice.pipeline import VoiceServices

GERMAN, ENGLISH = LANGUAGES["de"], LANGUAGES["en"]
BOTH = pytest.mark.parametrize("language", [GERMAN, ENGLISH], ids=["de", "en"])
CPU = ("small", "cpu", "int8")


@pytest.fixture(autouse=True)
def clean_process(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Commands change the environment and install the guard for their whole process."""
    before = dict(os.environ)
    for name in [name for name in os.environ if name.startswith("PEBBO_")]:
        del os.environ[name]
    os.environ["PEBBO_WHISPER_DEVICE"] = "cpu"
    monkeypatch.setattr(constants, "HF_HUB_OFFLINE", True)
    yield
    os.environ.clear()
    os.environ.update(before)
    netguard.uninstall()
    logger.remove()


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "cache"
    monkeypatch.setattr(constants, "HF_HUB_CACHE", str(path))
    return path


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    return tmp_path / "instance"


Pebbo = Callable[..., tuple[int, dict[str, Any]]]


@pytest.fixture
def pebbo(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> Pebbo:
    """Runs a command as a process of its own would, and returns its exit code and report."""

    def run(*arguments: str) -> tuple[int, dict[str, Any]]:
        before = dict(os.environ)
        code = main([*arguments, "--json", "--data-dir", str(data_dir)])
        os.environ.clear()
        os.environ.update(before)
        return code, json.loads(capsys.readouterr().out)

    return run


def speech_check() -> Item:
    [item] = doctor._speech_models(VoiceConfig(), Path("synthetic"))
    return item


# The choice ---------------------------------------------------------------


def test_german_and_the_usual_voice_need_no_setting() -> None:
    config = VoiceConfig()
    assert (config.language, config.speech_language, config.tts_voice) == ("de", GERMAN, "vera")


def test_the_owner_chooses_a_language_and_can_go_back(pebbo: Pebbo, data_dir: Path) -> None:
    def stored() -> dict[str, str]:
        settings: dict[str, str] = json.loads((data_dir / "settings.json").read_text("utf-8"))["settings"]
        return settings

    assert pebbo("setup", "--set", "language=EN", "--set", "tts_voice=alba")[0] == 0
    assert stored() == {"language": "en", "tts_voice": "alba"}
    assert pebbo("setup", "--set", "language=de")[0] == 0
    assert stored() == {"language": "de", "tts_voice": "alba"}  # The chosen voice stays.
    assert pebbo("setup", "--unset", "language")[0] == 0
    assert stored() == {"tts_voice": "alba"}


@pytest.mark.parametrize("value", ["fr", "en-US", "de-CH", "english", ""])
def test_another_language_is_refused(pebbo: Pebbo, data_dir: Path, value: str) -> None:
    code, report = pebbo("setup", "--set", f"language={value}")
    assert code == 2 and report["errors"] == ["language must be one of de, en."]
    assert not data_dir.exists()

    os.environ["PEBBO_LANGUAGE"] = value
    code, report = pebbo("doctor")
    [item] = [item for item in report["items"] if item["id"] == "environment"]
    assert code == 1 and item["message"] == "PEBBO_LANGUAGE must be one of de, en."
    with pytest.raises(ValueError, match="must be one of de, en"):
        VoiceConfig()


def test_a_variable_works_in_any_case() -> None:
    os.environ["PEBBO_LANGUAGE"] = "EN"
    assert VoiceConfig().speech_language is ENGLISH


# The libraries ------------------------------------------------------------


@BOTH
def test_the_table_names_what_the_installed_libraries_use(language: SpeechLanguage) -> None:
    assert language_to_pocket_tts_language(Language(language.code)) == language.tts_model
    assert speech.catalogue() == set(_ORIGINS_OF_PREDEFINED_VOICES)
    assert DEFAULT_VOICE in speech.catalogue()
    assert get_predefined_voice(language.tts_model, "vera").endswith(
        f"/languages/{language.tts_model}/embeddings/vera.safetensors@{voice_revision()}"
    )


@BOTH
def test_the_library_finds_the_voice_the_doctor_found_and_downloads_none(
    cache: Path, language: SpeechLanguage
) -> None:
    address = get_predefined_voice(language.tts_model, "vera")
    assert not speech.voice_downloaded(language, "vera")
    with pytest.raises(LocalEntryNotFoundError):
        download_if_necessary(address)

    add_voice(cache, language.tts_model)

    assert speech.voice_downloaded(language, "vera")
    assert download_if_necessary(address).read_bytes() == b"synthetic"


# The model cache ----------------------------------------------------------


@BOTH
def test_an_empty_cache(cache: Path, language: SpeechLanguage) -> None:
    os.environ["PEBBO_LANGUAGE"] = language.code

    item = speech_check()

    assert item.status == "error" and "--download-models" in item.fix
    name = language.name
    assert item.message == (
        f"Not downloaded yet: Whisper small, the {name} Pocket TTS model, the voice vera for {name}."
    )
    assert not cache.exists()


@BOTH
def test_a_partial_cache_names_only_what_is_missing(cache: Path, language: SpeechLanguage) -> None:
    os.environ["PEBBO_LANGUAGE"] = language.code
    model, name = language.tts_model, language.name

    add_whisper(cache, "model.bin", "config.json")  # Its tokenizer did not arrive.
    add_tts_model(cache, model, "weights_path_without_voice_cloning")  # Neither did this one's.
    add_voice(cache, model, revision="b" * 40)  # From another version of the package.
    assert "Whisper small, the" in speech_check().message
    add_whisper(cache, "tokenizer.json")
    assert speech_check().message == (
        f"Not downloaded yet: the {name} Pocket TTS model, the voice vera for {name}."
    )
    add_tts_model(cache, model, "tokenizer_path")
    assert speech_check().message == f"Not downloaded yet: the voice vera for {name}."
    add_voice(cache, model)
    assert speech_check().status == "ok"
    os.environ["PEBBO_TTS_VOICE"] = "alba"  # Another voice is another file.
    assert speech_check().message == f"Not downloaded yet: the voice alba for {name}."


@pytest.mark.parametrize(("first", "second"), [(GERMAN, ENGLISH), (ENGLISH, GERMAN)], ids=["de-en", "en-de"])
def test_switching_the_language_of_an_installation(
    pebbo: Pebbo, cache: Path, first: SpeechLanguage, second: SpeechLanguage
) -> None:
    def check(language: SpeechLanguage) -> dict[str, str]:
        assert pebbo("setup", "--set", f"language={language.code}")[0] == 0
        items = {item["id"]: item for item in pebbo("doctor")[1]["items"]}
        # The language is a choice, so it is no error. That Pebbo answers in German is said.
        assert items["language"]["status"] == ("ok" if language is GERMAN else "warning")
        found: dict[str, str] = items["speech_models"]
        return found

    fake_model_cache(cache, first.tts_model)
    assert check(first)["status"] == "ok"
    missing = check(second)
    assert missing["status"] == "error"
    assert "Whisper" not in missing["message"] and second.name in missing["message"]
    assert first.name not in missing["message"]
    fake_model_cache(cache, second.tts_model)
    assert check(second)["status"] == "ok"
    assert check(first)["status"] == "ok"  # Both stay, so going back downloads nothing.


def test_a_whisper_model_without_its_own_tokenizer(cache: Path, tmp_path: Path) -> None:
    model = tmp_path / "own-whisper"
    model.mkdir()
    (model / "model.bin").write_bytes(b"synthetic")
    assert not doctor.whisper_downloaded(str(model))
    # The library then takes this one, from the cache.
    add(cache, "openai/whisper-tiny", "c" * 40, "tokenizer.json")
    assert doctor.whisper_downloaded(str(model))


# A model or voice that does not fit ---------------------------------------


def test_an_english_only_whisper_model_fits_english_only() -> None:
    for whisper in (("small.en", "cpu", "int8"), ("Systran/faster-whisper-small.en", "cuda", "int8_float16")):
        problem = speech.mismatch(GERMAN, whisper, "vera")
        assert problem is not None and "only understands English" in problem[0]
        assert problem[1].startswith("whisper_cpu_model=" if whisper[1] == "cpu" else "whisper_model=")
        assert speech.mismatch(ENGLISH, whisper, "vera") is None


@BOTH
def test_voices_that_fit_and_voices_that_do_not(
    cache: Path, tmp_path: Path, language: SpeechLanguage
) -> None:
    def problem(voice: str) -> str:
        found = speech.mismatch(language, CPU, voice)
        return "" if found is None else found[0]

    assert problem("vera") == problem("alba") == ""
    for unknown in ("Vera", "hunter2", str(tmp_path / "gone.safetensors")):
        assert "neither a voice" in problem(unknown) and unknown not in problem(unknown)

    state = tmp_path / "own.safetensors"
    state.write_bytes(b"synthetic")
    assert problem(str(state)) == ""

    recording = tmp_path / "own.wav"
    recording.write_bytes(b"synthetic")
    fake_model_cache(cache, language.tts_model)
    assert "voice cloning" in problem(str(recording))  # What Pebbo downloads cannot use a recording.
    other = ENGLISH if language is GERMAN else GERMAN
    add_tts_model(cache, other.tts_model, "weights_path")
    assert "voice cloning" in problem(str(recording))
    add_tts_model(cache, language.tts_model, "weights_path")
    assert problem(str(recording)) == ""


def test_the_doctor_says_what_it_cannot_check(cache: Path, tmp_path: Path) -> None:
    os.environ["PEBBO_LANGUAGE"] = "en"
    os.environ["PEBBO_TTS_VOICE"] = str(tmp_path / "own.safetensors")
    fake_model_cache(cache, "english")
    assert speech_check().status == "error" and "tts_voice=vera" in speech_check().fix
    (tmp_path / "own.safetensors").write_bytes(b"synthetic")
    assert speech_check().status == "ok" and "cannot be checked" in speech_check().message


# Download -----------------------------------------------------------------


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """What the commands load and serve. No language model is asked."""
    calls: list[Any] = []
    monkeypatch.setattr("pebbo.voice.ollama_setup.warm_up", lambda *_arguments: None)
    monkeypatch.setattr("pebbo.voice.actions.warm_up", lambda *_arguments: None)
    monkeypatch.setattr("pebbo.voice.assistant.warm_up", lambda *_arguments: None)
    monkeypatch.setattr("pebbo.models_router.ModelRouter.refresh", lambda _router: None)
    monkeypatch.setattr("uvicorn.run", lambda *_arguments, **_options: calls.append("served"))
    return calls


@pytest.fixture
def loaded(served: list[Any], monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The same with stand-ins for loading and downloading the speech models."""
    monkeypatch.setattr(models, "preload", lambda *arguments: served.append(("load", *arguments)))
    monkeypatch.setattr(models, "warm_up", lambda *arguments: served.append(("warm up", *arguments)))
    monkeypatch.setattr("pebbo.runtime.download", lambda _url, target: target.write_bytes(b"synthetic"))
    monkeypatch.setattr("pebbo.setup.models.prepare_language_model", lambda *_arguments: "Kept.")
    return served


@BOTH
def test_the_download_fetches_the_chosen_language(
    data_dir: Path, loaded: list[Any], capsys: pytest.CaptureFixture[str], language: SpeechLanguage
) -> None:
    (data_dir / "models").mkdir(parents=True)
    os.environ.update(PEBBO_LANGUAGE=language.code, PEBBO_TTS_VOICE="alba")

    assert main(["download-models", "--data-dir", str(data_dir)]) == 0

    assert loaded == [("load", CPU, language, "alba")]
    assert f"the {language.name} Pocket TTS model" in capsys.readouterr().out


@pytest.mark.parametrize(
    "choice",
    [{"TTS_VOICE": "hunter2"}, {"WHISPER_CPU_MODEL": "small.en"}, {"LANGUAGE": "hunter2"}],
    ids=["voice", "whisper", "language"],
)
def test_nothing_is_downloaded_for_a_choice_that_cannot_work(
    data_dir: Path, loaded: list[Any], capsys: pytest.CaptureFixture[str], choice: dict[str, str]
) -> None:
    os.environ.update({f"PEBBO_{name}": value for name, value in choice.items()})

    assert main(["download-models", "--data-dir", str(data_dir)]) == 2

    output = capsys.readouterr()
    assert loaded == [] and output.err and "hunter2" not in output.out + output.err
    assert not data_dir.exists()


# Start and conversation ---------------------------------------------------


@BOTH
def test_the_start_loads_and_warms_up_the_chosen_language(
    pebbo: Pebbo,
    data_dir: Path,
    loaded: list[Any],
    capsys: pytest.CaptureFixture[str],
    language: SpeechLanguage,
) -> None:
    assert pebbo("setup", "--set", f"language={language.code}")[0] == 0

    assert main(["serve", "--data-dir", str(data_dir)]) == 0

    assert loaded == [("load", CPU, language, "vera"), ("warm up", CPU, language, "vera"), "served"]
    assert ("still answers in German" in capsys.readouterr().err) == (language is ENGLISH)


class _Models:
    """Stands in for Whisper and Pocket TTS, and notes what it was asked to load and say."""

    sample_rate = 24_000

    def __init__(self, monkeypatch: pytest.MonkeyPatch, languages: tuple[str, ...] = ("de", "en")) -> None:
        self.supported_languages = languages
        self.calls: list[Any] = []
        self.voices = {"vera"}
        monkeypatch.setattr(models, "whisper_model", lambda *_arguments: self)
        monkeypatch.setattr(models, "_pocket_tts_model", self._tts)

    def _tts(self, language: str, _quantize: bool, _temp: float | None) -> _Models:
        self.calls.append(("model", language))
        return self

    def transcribe(self, _audio: np.ndarray, language: str) -> tuple[Any, None]:
        self.calls.append(("heard", language))
        return iter([SimpleNamespace(text="synthetic")]), None

    def get_state_for_audio_prompt(self, voice: str) -> str:
        if voice not in self.voices:
            raise LocalEntryNotFoundError("synthetic")
        self.calls.append(("voice", voice))
        return voice

    def generate_audio_stream(self, _state: str, text: str, **_options: Any) -> Any:
        self.calls.append(("said", text))
        yield np.zeros(4, dtype=np.float32)


@BOTH
def test_loading_and_warming_up_use_one_language(
    monkeypatch: pytest.MonkeyPatch, language: SpeechLanguage
) -> None:
    fake = _Models(monkeypatch)
    models.preload(CPU, language, "vera")
    assert fake.calls == [("model", language.tts_model), ("voice", "vera")]
    fake.calls.clear()
    models.warm_up(CPU, language, "vera")
    word = "Hallo." if language is GERMAN else "Hello."
    assert fake.calls == [
        ("heard", language.code),
        ("model", language.tts_model),
        ("voice", "vera"),
        ("said", word),
    ]


@BOTH
def test_a_conversation_uses_the_loaded_language(
    monkeypatch: pytest.MonkeyPatch, language: SpeechLanguage
) -> None:
    os.environ["PEBBO_LANGUAGE"] = language.code
    fake = _Models(monkeypatch)
    services = VoiceServices(VoiceConfig(), Store(":memory:"), None, registry=ToolRegistry())  # type: ignore[arg-type]

    stt = services.stt()
    stt._load()
    assert stt._transcribe_plain(b"\0\0") == "synthetic"
    tts = services.tts(HonestSpeech())

    assert fake.calls == [("heard", language.code), ("model", language.tts_model), ("voice", "vera")]
    assert tts.text_aggregation_language == language.code  # Where sentences end.


def test_the_start_stops_when_the_model_does_not_know_the_language(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, served: list[Any], capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _Models(monkeypatch, languages=("en",))

    assert main(["serve", "--data-dir", str(data_dir)]) == 1

    errors = capsys.readouterr().err
    assert "does not understand German" in errors and "pebbo doctor" in errors
    assert fake.calls == served == []


def test_the_start_stops_when_only_the_voice_is_missing(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, served: list[Any], capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _Models(monkeypatch)
    fake.voices = set()
    os.environ["PEBBO_LANGUAGE"] = "en"

    assert main(["serve", "--data-dir", str(data_dir)]) == 1

    assert "pebbo doctor" in capsys.readouterr().err
    assert fake.calls == [("model", "english")] and served == []
