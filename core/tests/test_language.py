"""One core hears and speaks the language its owner chose, with models that are really there.

No test loads a model. The model cache holds empty stand-ins, and every connection outside this
computer is refused.
"""

from __future__ import annotations

import builtins
import io
import json
import os
import re
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from faster_whisper import utils as utils_of_whisper
from faster_whisper.feature_extractor import FeatureExtractor
from huggingface_hub.errors import LocalEntryNotFoundError
from loguru import logger
from model_cache import (
    WHISPER_FILES,
    WITHOUT_CLONING,
    add,
    add_tts_model,
    add_voice,
    add_whisper,
    fake_model_cache,
    isolate_doctor,
    voice_revision,
)
from pipecat.services.pocket_tts.tts import language_to_pocket_tts_language
from pipecat.transcriptions.language import Language
from pocket_tts import TTSModel
from pocket_tts.models import tts_model
from pocket_tts.utils import utils
from pocket_tts.utils.utils import _ORIGINS_OF_PREDEFINED_VOICES, download_if_necessary, get_predefined_voice

from pebbo import archive, netguard, speech_sources
from pebbo.__main__ import main
from pebbo.config import VoiceConfig
from pebbo.languages import DEFAULT_VOICE, LANGUAGES, SpeechLanguage
from pebbo.setup import backup, doctor, speech
from pebbo.setup.report import Item
from pebbo.store import Store
from pebbo.tools.registry import ToolRegistry
from pebbo.voice import models, tts_files
from pebbo.voice.honesty import HonestSpeech
from pebbo.voice.pipeline import VoiceServices

GERMAN, ENGLISH = LANGUAGES["de"], LANGUAGES["en"]
BOTH = pytest.mark.parametrize("language", [GERMAN, ENGLISH], ids=["de", "en"])
CPU = ("small", "cpu", "int8")
TURBO_FILES = (*WHISPER_FILES, "preprocessor_config.json")


@pytest.fixture(autouse=True)
def clean_process() -> Iterator[None]:
    """Commands change the environment and install the guard for their whole process."""
    before = dict(os.environ)
    for name in [name for name in os.environ if name.startswith("PEBBO_")]:
        del os.environ[name]
    os.environ["PEBBO_WHISPER_DEVICE"] = "cpu"
    yield
    os.environ.clear()
    os.environ.update(before)
    netguard.uninstall()
    logger.remove()


@pytest.fixture(autouse=True)
def cache(clean_process: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty model cache. No test here sees the models or services of this computer."""

    def nobody(*_arguments: Any) -> set[str]:
        raise ConnectionRefusedError("No language model in these tests")

    monkeypatch.setattr(doctor, "listed_models", nobody)
    return isolate_doctor(monkeypatch, tmp_path)


@pytest.fixture(autouse=True)
def no_network_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """No test here reaches another computer through a path, whatever the code under test does.

    An attempt to look at a path that starts like a network path ends here, is answered as if
    nothing were there, and fails the test. The rule is written out again and does not use the
    code under test: a mistake there must not open the way.

    Only the long form of this test's own folder is let through. Hugging Face's library writes a
    path that way on Windows once it has 256 characters, which a deep temporary folder reaches.
    """
    seen: list[str] = []
    own_folder = f"\\\\?\\{tmp_path}{os.sep}"

    def elsewhere(path: str) -> bool:
        if path.startswith(own_folder) and ".." not in path:
            return False
        return re.match(r"\s*[\\/]([\\/]|\?\?[\\/])", path) is not None

    def guard(original: Callable[..., Any], *, missing: Any) -> Callable[..., Any]:
        def look(path: Any = "", *arguments: Any, **options: Any) -> Any:
            if isinstance(path, str | os.PathLike) and elsewhere(str(path)):
                seen.append(str(path))
                if isinstance(missing, Exception):
                    raise missing
                return missing
            return original(path, *arguments, **options)

        return look

    gone = FileNotFoundError("No test looks at another computer.")
    for module, name in ((os, "stat"), (os, "lstat"), (os, "open"), (os, "listdir"), (os, "scandir")):
        monkeypatch.setattr(module, name, guard(getattr(module, name), missing=gone))
    for module, name in ((io, "open"), (builtins, "open")):
        monkeypatch.setattr(module, name, guard(getattr(module, name), missing=gone))
    for name in ("isdir", "isfile", "exists"):
        monkeypatch.setattr(os.path, name, guard(getattr(os.path, name), missing=False))
    yield seen
    assert seen == [], "The code looked for a file on another computer."


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    return tmp_path / "instance"


Pebbo = Callable[..., tuple[int, Any]]


@pytest.fixture
def pebbo(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> Pebbo:
    """Runs a command as a process of its own would, and returns its exit code and report."""

    def run(*arguments: str | Path, at: Path | None = data_dir) -> tuple[int, Any]:
        before = dict(os.environ)
        where = [] if at is None else ["--data-dir", str(at)]
        # Serving and downloading print what they do. Every other command reports as JSON.
        plain = arguments[0] in ("serve", "download-models")
        code = main([*map(str, arguments), *([] if plain else ["--json"]), *where])
        os.environ.clear()
        os.environ.update(before)
        printed = capsys.readouterr()
        return code, printed.out + printed.err if plain else json.loads(printed.out)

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


@pytest.mark.parametrize(
    "value", ["fr", "en-US", "de-CH", "english", ""], ids=["fr", "en-US", "de-CH", "english", "empty"]
)
def test_another_language_is_refused(pebbo: Pebbo, data_dir: Path, value: str) -> None:
    code, report = pebbo("setup", "--set", f"language={value}")
    assert code == 2 and report["errors"] == ["language must be one of de, en."]
    assert not data_dir.exists()

    assert pebbo("setup")[0] == 0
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

    add_whisper(cache, "model.bin", "config.json", "vocabulary.txt")  # Its tokenizer did not arrive.
    add_tts_model(cache, model, "weights_path_without_voice_cloning")  # Neither did this one's.
    add_voice(cache, model, revision="b" * 40)  # From another version of the package.
    assert "Whisper small (incomplete, without tokenizer.json), the" in speech_check().message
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
        # The language is a choice, so it is no error. That English was not tested yet is said.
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


@pytest.mark.parametrize(
    ("model", "repository", "files"),
    [
        ("small", "Systran/faster-whisper-small", WHISPER_FILES),
        ("large-v3-turbo", "mobiuslabsgmbh/faster-whisper-large-v3-turbo", TURBO_FILES),
        ("large", "Systran/faster-whisper-large-v3", TURBO_FILES),
    ],
)
def test_every_file_whisper_needs_is_looked_for(
    cache: Path, model: str, repository: str, files: tuple[str, ...]
) -> None:
    os.environ["PEBBO_WHISPER_CPU_MODEL"] = model
    fake_model_cache(cache, "german")
    folder = cache / f"models--{repository.replace('/', '--')}" / "snapshots" / ("a" * 40)
    add_whisper(cache, *files, repository=repository)
    assert speech.missing_whisper_files(model) == [] and speech_check().status == "ok"

    for file in files:
        (folder / file).unlink()
        item = speech_check()
        assert item.status == "error" and "--download-models" in item.fix
        assert f"Whisper {model} (incomplete, without " in item.message and file in item.message
        add_whisper(cache, file, repository=repository)


def test_a_whisper_folder_of_the_owner(cache: Path, tmp_path: Path) -> None:
    fake_model_cache(cache, "german")
    folder = tmp_path / "large-v3-turbo" / "own-whisper"  # Only its own name says what it is.
    folder.mkdir(parents=True)
    os.environ["PEBBO_WHISPER_CPU_MODEL"] = str(folder)
    for file in ("model.bin", "config.json", "vocabulary.json"):
        (folder / file).write_bytes(b"synthetic")

    item = speech_check()
    assert item.status == "error" and item.message.endswith("Missing: tokenizer.json.")
    # No download fills a folder of the owner's.
    assert "--download-models" not in item.fix and "whisper_cpu_model=small" in item.fix

    # The library takes this one instead, from the cache.
    add(cache, "openai/whisper-tiny", "c" * 40, "tokenizer.json")
    assert speech_check().status == "ok" and "shows when Pebbo starts" in speech_check().message


# A model or voice that does not fit ---------------------------------------


def test_an_english_only_whisper_model_fits_english_only() -> None:
    for whisper in (
        ("small.en", "cpu", "int8"),
        ("https://huggingface.co/Systran/faster-whisper-small.en", "cuda", "int8_float16"),
    ):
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


# Voice cloning -------------------------------------------------------------


@pytest.fixture
def requests(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Every file the real Pocket TTS asks Hugging Face's library for. Contents are left out."""
    asked: list[tuple[str, str]] = []

    def hub(repo_id: str, filename: str, **options: Any) -> str:
        asked.append((repo_id, filename))
        if options.get("local_files_only"):
            asked[-1] = (f"{repo_id} (local only)", filename)
        return "synthetic"

    monkeypatch.setattr(utils, "hf_hub_download", hub)
    monkeypatch.setattr(tts_files, "hf_hub_download", hub)
    tokenizer = SimpleNamespace(vocab_size=lambda: 4000)
    monkeypatch.setattr("sentencepiece.SentencePieceProcessor", lambda _path: tokenizer)
    monkeypatch.setattr(tts_model.safetensors.torch, "load_file", lambda _path: {})
    monkeypatch.setattr(TTSModel, "load_state_dict", lambda *_arguments, **_options: None)
    monkeypatch.setattr(tts_model, "_import_model_state", lambda *_arguments: {})
    models._pocket_tts_model.cache_clear()
    monkeypatch.setattr(models, "_cloning", False)
    monkeypatch.setattr(models, "whisper_model", lambda *_arguments: _Whisper())
    return asked


@BOTH
def test_a_named_voice_never_asks_for_the_cloning_variant(
    cache: Path, requests: list[tuple[str, str]], language: SpeechLanguage
) -> None:
    folder = f"languages/{language.tts_model}"
    # Even when it is in the cache, as another program may have left it.
    add_tts_model(cache, language.tts_model, "weights_path")

    models.preload(CPU, language, "vera")

    assert requests == [
        (WITHOUT_CLONING, f"{folder}/tokenizer.model"),
        (WITHOUT_CLONING, f"{folder}/model.safetensors"),
        (WITHOUT_CLONING, f"{folder}/embeddings/vera.safetensors"),
    ]
    # A conversation, as Pipecat starts it, uses that same model.
    model = models._CachedPocketTTSModel.load_model(language=language.tts_model)
    assert not model.has_voice_cloning and len(requests) == 3
    models._pocket_tts_model.cache_clear()


@BOTH
def test_a_recording_uses_only_a_cloning_model_that_is_there(
    requests: list[tuple[str, str]], language: SpeechLanguage, tmp_path: Path
) -> None:
    model = tts_files.load_tts(language.tts_model, cloning=True)

    weights = f"languages/{language.tts_model}/model.safetensors"
    assert model.has_voice_cloning and requests[1:] == [("kyutai/pocket-tts (local only)", weights)]


def test_no_other_place_is_asked_for_speech_files(requests: list[tuple[str, str]], tmp_path: Path) -> None:
    for address in ("hf://kyutai/pocket-tts/x.wav@1", "hf://kyutai/tts-voices/x.wav", "https://192.0.2.1/x"):
        with pytest.raises(tts_files.RefusedFileError):
            tts_model.download_if_necessary(address)
    assert tts_model.download_if_necessary(str(tmp_path / "own.safetensors")) == tmp_path / "own.safetensors"
    assert requests == []


@BOTH
def test_the_doctor_does_not_count_a_cloning_model_for_a_named_voice(
    cache: Path, language: SpeechLanguage
) -> None:
    os.environ["PEBBO_LANGUAGE"] = language.code
    add_whisper(cache, *WHISPER_FILES)
    add_tts_model(cache, language.tts_model, "weights_path", "tokenizer_path")
    add_voice(cache, language.tts_model)
    assert speech_check().message == f"Not downloaded yet: the {language.name} Pocket TTS model."
    add_tts_model(cache, language.tts_model, "weights_path_without_voice_cloning")
    assert speech_check().status == "ok"


# Download -----------------------------------------------------------------


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """What the commands load and serve. No language model is asked."""
    calls: list[Any] = []
    monkeypatch.setattr("pebbo.voice.ollama_setup.warm_up", lambda *_arguments: None)
    monkeypatch.setattr("pebbo.voice.actions.warm_up", lambda *_arguments: None)
    monkeypatch.setattr("pebbo.voice.assistant.warm_up", lambda *_arguments: None)
    monkeypatch.setattr("pebbo.models_router.ModelRouter.refresh", lambda _router: None)
    monkeypatch.setattr("pebbo.serving.run", lambda *_arguments, **_options: calls.append("served"))
    return calls


@pytest.fixture
def loaded(served: list[Any], monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The same with stand-ins for loading and downloading the speech models."""
    monkeypatch.setattr(models, "preload", lambda *arguments: served.append(("load", *arguments)))
    monkeypatch.setattr(models, "warm_up", lambda *arguments: served.append(("warm up", *arguments)))

    def download(_url: str, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)  # As the real one does.
        target.write_bytes(b"synthetic")

    monkeypatch.setattr("pebbo.runtime.download", download)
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
    assert not list(data_dir.glob("*"))  # At most the place is taken, as before every download.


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
    untested = "Pebbo speaks English, which was not tested with real models yet"
    assert (untested in capsys.readouterr().err) == (language is ENGLISH)


class _Whisper:
    """What Pebbo looks at in a Whisper model before it is used."""

    def __init__(self, languages: tuple[str, ...] = ("de", "en"), computed: int = 128) -> None:
        self.supported_languages = languages
        self.model = SimpleNamespace(n_mels=128)
        self.feature_extractor = FeatureExtractor(feature_size=computed)


class _Models(_Whisper):
    """Stands in for Whisper and Pocket TTS, and notes what it was asked to load and say."""

    sample_rate = 24_000

    def __init__(self, monkeypatch: pytest.MonkeyPatch, **whisper: Any) -> None:
        super().__init__(**whisper)
        self.calls: list[Any] = []
        self.voices = {"vera"}
        monkeypatch.setattr(models, "whisper_model", lambda *_arguments: self)
        monkeypatch.setattr(models, "_pocket_tts_model", self._tts)

    def _tts(self, language: str, *variant: Any) -> _Models:
        assert variant == (False, None, False)  # Another one would be a second model in memory.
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


@pytest.mark.parametrize("command", ["serve", "download-models"])
@pytest.mark.parametrize(
    ("whisper", "expected"),
    [
        ({"languages": ("en",)}, ("does not understand German", "whisper_cpu_model=small")),
        ({"computed": 80}, ("preprocessor_config.json", "--download-models")),
    ],
    ids=["english only", "without its preprocessor file"],
)
def test_a_whisper_model_that_cannot_work_is_named(
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    served: list[Any],
    capsys: pytest.CaptureFixture[str],
    command: str,
    whisper: dict[str, Any],
    expected: tuple[str, str],
) -> None:
    """Its name does not tell, as with a folder of the owner's, so only loading it shows."""
    fake = _Models(monkeypatch, **whisper)

    assert main([command, "--data-dir", str(data_dir)]) == 1

    output = capsys.readouterr()
    text = output.out + output.err
    assert all(part in text for part in expected)
    # Neither the connection nor the doctor, which cannot see it, would help.
    assert "internet" not in text and "doctor" not in text
    assert fake.calls == served == []


# Backup and restore -------------------------------------------------------


def by_id(report: dict[str, Any]) -> dict[str, dict[str, str]]:
    return {item["id"]: item for item in report["items"]}


@pytest.fixture
def restored_copy(
    pebbo: Pebbo, data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Path]:
    """Back up a synthetic instance with these settings and restore it. It waits for its review."""
    monkeypatch.setattr(archive, "MEMORY_KIB", 64)  # The cost of a password guess is tested elsewhere.
    monkeypatch.setattr(backup, "at_terminal", lambda _stream: True)
    password = tmp_path / "password.txt"
    password.write_text("synthetic password for a test\n", encoding="utf-8")

    def make(**chosen: str) -> Path:
        changes = [part for name, value in chosen.items() for part in ("--set", f"{name}={value}")]
        assert pebbo("setup", *changes)[0] == 0
        store = Store(data_dir / "pebbo.sqlite3")
        store.add_person("Sara", "owner")
        store.close()
        file, into = tmp_path / "pebbo.backup", tmp_path / "restored"
        assert pebbo("backup", "create", file, "--password-file", password)[0] == 0
        assert pebbo("backup", "restore", file, "--into", into, "--password-file", password, at=None)[0] == 0
        return into

    return make


def released(pebbo: Pebbo, into: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Review and release as the owner does. Returns both reports."""
    code, review = pebbo("backup", "review", at=into)
    assert code == 0, review
    reviewed = review["next"][0].split("--reviewed ")[1].split()[0]
    code, release = pebbo("backup", "release", "--reviewed", reviewed, at=into)
    assert code == 0, release
    return review, release


def no_real_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever gets past the stand-ins and asks for a real model fails the test."""

    def asked(*_arguments: Any, **_options: Any) -> None:
        raise AssertionError("A real model was asked for.")

    for name in ("whisper_model", "_pocket_tts_model", "load_tts"):
        monkeypatch.setattr(models, name, asked)
    monkeypatch.setattr(tts_files, "hf_hub_download", asked)
    monkeypatch.setattr(utils, "hf_hub_download", asked)
    monkeypatch.setattr("pebbo.local_http.request", asked)
    # The speaker model of these tests is a few synthetic bytes. Nothing reads them as a model.
    monkeypatch.setattr("pebbo.people.speaker.SpeakerRecognizer", lambda _store, _model: object())


def test_language_and_voice_come_back_with_a_restore_and_wait_for_the_release(
    pebbo: Pebbo,
    restored_copy: Callable[..., Path],
    cache: Path,
    loaded: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    no_real_model(monkeypatch)
    into = restored_copy(language="en", tts_voice="alba")
    chosen = {"language": "en", "tts_voice": "alba"}
    assert json.loads((into / "settings.json").read_text("utf-8"))["settings"] == chosen

    # Held back: the language is named, but no model is looked for, loaded or advised.
    code, report = pebbo("doctor", at=into)
    found = by_id(report)
    assert code == 1 and report["items"][0]["id"] == "restore"
    assert "backup review" in found["restore"]["fix"] and found["language"]["status"] == "warning"
    assert not {"speech_models", "speaker_model", "language_model", "graphics_card"} & set(found)
    assert "download" not in json.dumps(report)
    for refused in ("download-models", "serve"):
        code, printed = pebbo(refused, at=into)
        assert code == 2 and "backup review" in printed and "download" not in printed.split(": ", 1)[1]
    code, report = pebbo("setup", "--download-models", at=into)
    assert code == 2 and "backup review" in report["errors"][0] and "download" not in report["errors"][0]
    assert loaded == [] and not cache.exists()

    # The owner sees the choice. A voice that Pocket TTS brings is no file of the earlier computer.
    review, release = released(pebbo, into)
    assert not [name for name in by_id(review) if name.startswith("setting-")]
    assert "language=en, tts_voice=alba" in by_id(review)["settings"]["message"]
    assert "before you download models" not in " ".join(release["notes"])

    # On this computer the English models are still missing, and only the download fetches them.
    found = by_id(pebbo("doctor", at=into)[1])
    assert found["speech_models"]["message"] == (
        "Not downloaded yet: Whisper small, the English Pocket TTS model, the voice alba for English."
    )
    assert "--download-models" in found["speech_models"]["fix"] and loaded == []
    assert pebbo("download-models", at=into)[0] == 0
    assert loaded == [("load", CPU, ENGLISH, "alba")]

    # Every start loads the restored choice.
    fake_model_cache(cache, "english")
    add_voice(cache, "english", "alba")
    assert by_id(pebbo("doctor", at=into)[1])["speech_models"]["status"] == "ok"
    for _start in range(2):
        loaded.clear()
        assert pebbo("serve", at=into)[0] == 0
        assert loaded == [("load", CPU, ENGLISH, "alba"), ("warm up", CPU, ENGLISH, "alba"), "served"]
    assert json.loads((into / "settings.json").read_text("utf-8"))["settings"] == chosen


@pytest.mark.parametrize(
    "voice",
    [
        "Vera",
        "myvoice",
        "voice.safetensors",
        "/home/synthetic/voice.wav",
        r"C:\Users\Synthetic\voice.safetensors",
    ],
    ids=["other case", "unknown name", "file name", "posix path", "windows path"],
)
def test_a_voice_file_of_the_earlier_computer_is_named_and_starts_no_download(
    pebbo: Pebbo,
    restored_copy: Callable[..., Path],
    cache: Path,
    loaded: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    voice: str,
) -> None:
    no_real_model(monkeypatch)
    into = restored_copy(language="en", tts_voice=voice)

    review, release = released(pebbo, into)
    entry = by_id(review)["setting-tts_voice"]
    assert entry["status"] == "warning" and "file of the earlier computer" in entry["message"]
    assert "setup --unset tts_voice" in entry["fix"] and "language=en" in by_id(review)["settings"]["message"]
    assert "Look at tts_voice before you download models" in " ".join(release["notes"])

    # Afterwards nothing sends the owner to a download that cannot bring this file.
    speech_models = by_id(pebbo("doctor", at=into)[1])["speech_models"]
    assert speech_models["status"] == "error" and "nor a file on this computer" in speech_models["message"]
    assert "--set tts_voice=vera" in speech_models["fix"] and "download" not in speech_models["fix"]
    code, printed = pebbo("download-models", at=into)
    assert code == 2 and "Nothing was downloaded" in printed and "tts_voice=vera" in printed
    assert loaded == [] and not cache.exists()

    # The default voice instead, in the restored language.
    assert pebbo("setup", "--unset", "tts_voice", at=into)[0] == 0
    assert pebbo("download-models", at=into)[0] == 0
    assert loaded == [("load", CPU, ENGLISH, "vera")]


def test_every_voice_of_pocket_tts_is_a_name_in_the_review(
    pebbo: Pebbo, restored_copy: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    into = restored_copy(language="en")
    for voice in sorted(speech.catalogue()):
        content: dict[str, Any] = {"version": 1, "settings": {"language": "en", "tts_voice": voice}}
        (into / "settings.json").write_text(json.dumps(content), encoding="utf-8")
        found = by_id(pebbo("backup", "review", at=into)[1])
        assert "setting-tts_voice" not in found and f"tts_voice={voice}" in found["settings"]["message"]

    # If the installed Pocket TTS cannot be read, the text of the value decides, as for a model.
    monkeypatch.setattr(speech, "_package_file", lambda *_parts: (_ for _ in ()).throw(OSError()))
    assert "setting-tts_voice" not in by_id(pebbo("backup", "review", at=into)[1])
    content["settings"]["tts_voice"] = "/home/synthetic/voice.wav"
    (into / "settings.json").write_text(json.dumps(content), encoding="utf-8")
    assert "not a plain name" in by_id(pebbo("backup", "review", at=into)[1])["setting-tts_voice"]["message"]


@pytest.mark.parametrize("how", ["damaged", "cut off"])
def test_an_instance_that_cannot_be_read_gets_no_models_and_no_advice_to_download(
    pebbo: Pebbo, data_dir: Path, cache: Path, loaded: list[Any], how: str
) -> None:
    assert pebbo("setup", "--set", "language=en")[0] == 0
    database = data_dir / "pebbo.sqlite3"
    if how == "damaged":
        database.write_bytes(b"damaged " * 200)
    else:
        # As a killed process leaves it: SQLite cannot read the database without undoing the change.
        Path(f"{database}-journal").write_bytes(b"\xd9\xd5\x05\xf9\x20\xa1\x63\xd7" + b"\0" * 504)
        database.write_bytes(database.read_bytes()[:1024])

    code, report = pebbo("doctor")
    found = by_id(report)
    assert code == 1 and found["restore"]["status"] == "error"
    assert not {"speech_models", "speaker_model", "language_model"} & set(found)
    assert "download" not in json.dumps(report)
    for command, refusal in (("download-models", 2), ("serve", 1)):
        code, printed = pebbo(command)
        assert code == refusal and "backup review" not in printed
        assert "download" not in printed.split(": ", 1)[1]
    assert loaded == [] and not cache.exists()


def test_a_whisper_folder_of_the_earlier_computer_is_not_asked_of_the_internet(
    data_dir: Path, tmp_path: Path, loaded: list[Any], capsys: pytest.CaptureFixture[str]
) -> None:
    for gone in ("/home/synthetic/whisper", r"C:\Synthetic\whisper", str(tmp_path / "gone"), "whisper-gone"):
        os.environ["PEBBO_WHISPER_CPU_MODEL"] = gone
        item = speech_check()
        assert item.status == "error" and "nor a folder on this computer" in item.message
        assert "--set whisper_cpu_model=small" in item.fix and "download" not in item.fix
        assert gone not in item.message
        assert main(["download-models", "--data-dir", str(data_dir)]) == 2
        assert "Nothing was downloaded" in capsys.readouterr().err and loaded == []
    # What the library can fetch stays possible: its own names, and a repository by its address.
    for known in ("small", "large-v3-turbo", "https://huggingface.co/Systran/faster-whisper-small"):
        assert speech.mismatch(GERMAN, (known, "cpu", "int8"), "vera") is None


def test_the_start_stops_when_only_the_voice_is_missing(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, served: list[Any], capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _Models(monkeypatch)
    fake.voices = set()
    os.environ["PEBBO_LANGUAGE"] = "en"

    assert main(["serve", "--data-dir", str(data_dir)]) == 1

    assert "pebbo doctor" in capsys.readouterr().err
    assert fake.calls == [("model", "english")] and served == []


# Where a model comes from ---------------------------------------------------

HUB, FORM = speech_sources.HUB, speech_sources.REPOSITORY_FORM
# Paths to another computer, as Windows and others write them. No test looks at one.
NETWORK = [
    "//synthetic.invalid/share/whisper",
    r"\\synthetic.invalid\share\whisper",
    r"\/synthetic.invalid/share/whisper",
    r"\\?\UNC\synthetic.invalid\share\whisper",
    r"\\?\C:\synthetic\whisper",
    r"\??\UNC\synthetic.invalid\share\whisper",
    r"\??\C:\synthetic\whisper",
    "/??/UNC/synthetic.invalid/share/whisper",
    "//synthetic.invalid",
    "  //synthetic.invalid/share",
]
ADDRESSES = ["https://synthetic.invalid/a/b", "file://synthetic.invalid/a/b", "hf://synthetic/model"]


@pytest.fixture
def followed(no_network_path: list[str]) -> list[str]:
    """Every network path that anything tried to look at."""
    return no_network_path


def test_the_text_alone_tells_a_network_path_and_a_repository() -> None:
    for value in NETWORK:
        assert speech_sources.network_path(value), value
        assert speech_sources.unusable_whisper(value) and speech_sources.unusable_voice(value)
    for value in ADDRESSES:
        assert speech_sources.unusable_whisper(value) and speech_sources.unusable_voice(value)
    on_this_computer = [
        "small",
        "/home/synthetic/whisper",
        r"C:\Synthetic\whisper",
        "C:/synthetic/whisper",
        "./whisper",
        "../whisper",
        "models/whisper",
        r"models\whisper",
        "~/whisper",
    ]
    for value in on_this_computer:
        assert not speech_sources.unusable_whisper(value) and not speech_sources.unusable_voice(value), value

    assert speech_sources.repository(f"{HUB}Systran/faster-whisper-small") == "Systran/faster-whisper-small"
    assert not speech_sources.unusable_whisper(f"{HUB}Systran/faster-whisper-small")
    assert speech_sources.unusable_voice(f"{HUB}Systran/faster-whisper-small")
    no_repository = [
        "Systran/faster-whisper-small",
        f"{HUB}synthetic",
        f"{HUB}synthetic/voice..small",
        f"{HUB}synthetic/a--b",
        f"{HUB}synthetic/model.git",
        f"{HUB}synthetic/model/tree/main",
        f"{HUB}synthetic/model/",
        f"{HUB}../model",
        f"{HUB}./model",
        f"{HUB}-synthetic/model",
        f"{HUB}synthetic/model?x=1",
        f"{HUB}synthetic/{'x' * 96}",
        "http://huggingface.co/synthetic/model",
        "https://HuggingFace.co/synthetic/model",
        "https://huggingface.co.synthetic.invalid/a/b",
        "https://huggingface.co@synthetic.invalid/a/b",
    ]
    for value in no_repository:
        assert speech_sources.repository(value) is None, value
        assert speech_sources.unusable_whisper(value) == ("://" in value)

    for value in ("models/whisper", "Systran/faster-whisper-small", "a_b/c.d-e"):
        assert speech_sources.could_be_repository(value)
    not_even_alike = [
        "./whisper",
        "../whisper",
        "synthetic/voice..small",
        "synthetic/.model",
        "a/b/c",
        "small",
        "/a/b",
        "~/whisper",
        r"models\whisper",
        "C:/whisper",
        "modèles/whisper",
    ]
    for value in not_even_alike:
        assert not speech_sources.could_be_repository(value), value


@pytest.fixture(params=[PureWindowsPath, PurePosixPath], ids=["windows", "posix"])
def disk(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A disk that exists only here, with one folder and one voice file. Returns what was looked at."""
    looked: list[str] = []

    def is_dir(path: Any) -> bool:
        looked.append(str(path))
        return bool(path.name == "on-disk")

    def is_file(path: Any) -> bool:
        looked.append(str(path))
        return bool(path.name == "known.safetensors")

    simulated = type("Simulated", (request.param,), {"is_dir": is_dir, "is_file": is_file})
    monkeypatch.setattr(speech, "Path", simulated)
    monkeypatch.setattr(speech, "catalogue", lambda: frozenset({"vera", "alba"}))
    return looked


SOURCES = [
    ("small", "name"),
    ("large-v3-turbo", "name"),
    (f"{HUB}synthetic/whisper-small", "repository"),
    ("C:/synthetic/on-disk", "folder"),
    ("/home/synthetic/on-disk", "folder"),
    ("./on-disk", "folder"),
    ("../on-disk", "folder"),
    ("models/on-disk", "folder"),
    ("on-disk", "folder"),
    ("models/whisper", "unclear"),
    ("Systran/faster-whisper-small", "unclear"),
    ("./missing", "unusable"),
    ("../missing", "unusable"),
    ("models/../missing", "unusable"),
    ("synthetic/voice..small", "unusable"),
    ("C:/synthetic/missing", "unusable"),
    ("/home/synthetic/missing", "unusable"),
    ("whisper-gone", "unusable"),
    ("a/b/c", "unusable"),
    *[(value, "unusable") for value in NETWORK + ADDRESSES],
]


def test_a_folder_a_name_and_a_repository_are_told_apart(disk: list[str]) -> None:
    for value, kind in SOURCES:
        disk.clear()
        source = speech.whisper_source(value)
        assert source.kind == kind, value
        assert (source.problem == "") == (kind in ("name", "repository", "folder")), value
        if "://" in value or value in NETWORK:
            assert disk == [], value  # The text decided. Nothing was looked up.
    assert speech.whisper_source(f"{HUB}synthetic/whisper-small").model == "synthetic/whisper-small"


def test_only_a_clear_source_passes_the_check_before_a_download(disk: list[str]) -> None:
    for value, kind in SOURCES:
        disk.clear()
        for download in (False, True):
            problem = speech.mismatch(ENGLISH, (value, "cpu", "int8"), "vera", download=download)
            assert (problem is None) == (kind in ("name", "repository", "folder")), value
            if problem is not None:
                assert value.strip() not in problem[0] and problem[1] == "whisper_cpu_model=small"
                assert (FORM in problem[0] and "full path" in problem[0]) == (kind == "unclear"), value
        assert not [path for path in disk if speech_sources.network_path(path)], value


def test_a_voice_on_another_computer_is_refused_before_it_is_looked_for(disk: list[str]) -> None:
    assert speech.mismatch(GERMAN, CPU, "C:/synthetic/known.safetensors") is None
    assert speech.voice_downloaded(GERMAN, "C:/synthetic/known.safetensors")
    disk.clear()
    for voice in [f"{place}/known.safetensors" for place in NETWORK[:3]] + NETWORK + ADDRESSES:
        problem = speech.mismatch(GERMAN, CPU, voice)
        assert problem is not None and "network path or an address" in problem[0], voice
        assert voice.strip() not in problem[0] and problem[1] == "tts_voice=vera"
        assert not speech.voice_downloaded(GERMAN, voice)
    assert disk == ["small"] * len(disk)  # Only the Whisper model, by its name.


def test_setup_stores_no_source_on_another_computer(
    pebbo: Pebbo, data_dir: Path, followed: list[str]
) -> None:
    refused = {
        "whisper_model": [*NETWORK, *ADDRESSES, f"{HUB}synthetic/model/tree/main"],
        "whisper_cpu_model": [NETWORK[0], ADDRESSES[0], f"{HUB}synthetic/voice..small"],
        "tts_voice": [*NETWORK, *ADDRESSES, f"{HUB}synthetic/model", f"{NETWORK[0]}/known.safetensors"],
    }
    for name, values in refused.items():
        for value in values:
            code, report = pebbo("setup", "--set", f"{name}={value}")
            assert code == 2 and report["errors"][0].startswith(f"{name} must be"), value
            assert "synthetic" not in json.dumps(report["errors"])
    assert not data_dir.exists() and followed == []

    kept = {"whisper_model": f"{HUB}synthetic/whisper-small", "whisper_cpu_model": "models/whisper"}
    assert pebbo("setup", *[part for pair in kept.items() for part in ("--set", "=".join(pair))])[0] == 0
    assert json.loads((data_dir / "settings.json").read_text("utf-8"))["settings"] == kept


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("WHISPER_CPU_MODEL", NETWORK[0]),
        ("WHISPER_MODEL", NETWORK[1]),
        ("WHISPER_CPU_MODEL", ADDRESSES[0]),
        ("TTS_VOICE", f"{NETWORK[0]}/known.safetensors"),
        ("TTS_VOICE", NETWORK[4]),
        ("TTS_VOICE", "https://synthetic.invalid/voice.wav"),
    ],
    ids=[
        "cpu model share",
        "model share",
        "model address",
        "voice share",
        "voice long form",
        "voice address",
    ],
)
def test_a_variable_with_a_source_elsewhere_stops_before_anything_is_loaded(
    pebbo: Pebbo, loaded: list[Any], followed: list[str], variable: str, value: str
) -> None:
    assert pebbo("setup")[0] == 0
    os.environ[f"PEBBO_{variable}"] = value

    for command in ("download-models", "serve"):
        code, printed = pebbo(command)
        assert code == 2 and f"PEBBO_{variable} must be" in printed and "synthetic" not in printed
    code, report = pebbo("doctor")
    assert code == 1 and f"PEBBO_{variable} must be" in json.dumps(report)
    assert "synthetic.invalid" not in json.dumps(report)
    assert loaded == [] and followed == []
    # Whoever builds the configuration without the commands is stopped as well.
    with pytest.raises(ValueError, match=f"PEBBO_{variable}"):
        VoiceConfig()


def test_the_download_refuses_owner_and_name_and_takes_the_address(
    pebbo: Pebbo, cache: Path, loaded: list[Any], followed: list[str]
) -> None:
    assert pebbo("setup", "--set", "whisper_cpu_model=models/whisper")[0] == 0
    for _copy in ("missing", "complete"):
        code, printed = pebbo("download-models")
        assert code == 2 and "Nothing was downloaded" in printed and FORM in printed
        assert "models/whisper" not in printed and "whisper_cpu_model=small" in printed
        # Not with a complete copy either: the download would ask for a newer one.
        add_whisper(cache, *WHISPER_FILES, repository="models/whisper")
    assert loaded == []

    assert pebbo("setup", "--set", f"whisper_cpu_model={HUB}models/whisper")[0] == 0
    code, printed = pebbo("download-models")
    assert code == 0 and loaded == [("load", (f"{HUB}models/whisper", "cpu", "int8"), GERMAN, "vera")]
    assert followed == []


@pytest.fixture
def library(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Any]]:
    """What faster-whisper is asked to fetch and to load. It does neither."""
    asked: list[Any] = []

    def download_model(model: str, **options: Any) -> str:
        asked.append(("fetch", model, options))
        return f"copy of {model}"

    monkeypatch.setattr(models, "download_model", download_model)
    monkeypatch.setattr(models, "FastWhisperModel", lambda place, **_options: asked.append(("load", place)))
    models.whisper_model.cache_clear()
    yield asked
    models.whisper_model.cache_clear()


def test_loading_never_guesses_where_a_model_comes_from(
    library: list[Any], followed: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "models" / "on-disk").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)

    def asked(name: str) -> list[Any]:
        library.clear()
        models.whisper_model(name, "cpu", "int8")
        return list(library)

    assert asked("small") == [("load", "small")]
    assert asked("models/on-disk") == [("load", "models/on-disk")]
    assert asked("./models/on-disk") == [("load", "./models/on-disk")]
    # Only the address may ask the server, and only while downloads are on.
    repository = "synthetic/whisper-small"
    assert asked(f"{HUB}{repository}") == [("fetch", repository, {}), ("load", f"copy of {repository}")]
    # Without it the copy on this computer is used, whatever is switched on.
    local = {"local_files_only": True}
    assert asked("models/whisper") == [("fetch", "models/whisper", local), ("load", "copy of models/whisper")]

    gone = ["./missing", "../missing", "synthetic/voice..small", str(tmp_path / "gone"), "whisper-gone"]
    for name in [*gone, *NETWORK, *ADDRESSES]:
        library.clear()
        with pytest.raises(models.UnusableSpeechModelError, match="pebbo doctor") as refused:
            models.whisper_model(name, "cpu", "int8")
        assert library == [] and name.strip() not in str(refused.value)
    assert followed == []


def test_owner_and_name_stays_on_this_computer_while_downloads_are_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked: list[tuple[str, bool]] = []

    def snapshot_download(repository: str, **options: Any) -> str:
        asked.append((repository, options["local_files_only"]))
        return str(tmp_path)

    monkeypatch.setattr(utils_of_whisper.huggingface_hub, "snapshot_download", snapshot_download)
    monkeypatch.setattr(models, "FastWhisperModel", lambda place, **_options: place)
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")
    models.whisper_model.cache_clear()
    monkeypatch.chdir(tmp_path)

    assert models.whisper_model("models/whisper", "cpu", "int8") == str(tmp_path)
    assert models.whisper_model(f"{HUB}synthetic/whisper-small", "cpu", "int8") == str(tmp_path)
    assert asked == [("models/whisper", True), ("synthetic/whisper-small", False)]
    models.whisper_model.cache_clear()


def test_a_voice_elsewhere_is_refused_before_any_model_is_loaded(
    monkeypatch: pytest.MonkeyPatch, followed: list[str]
) -> None:
    fake = _Models(monkeypatch)
    for voice in [f"{NETWORK[0]}/known.safetensors", f"{NETWORK[1]}\\voice.wav", *NETWORK, *ADDRESSES]:
        with pytest.raises(models.UnusableSpeechModelError, match="pebbo doctor") as refused:
            models.preload(CPU, GERMAN, voice)
        assert voice.strip() not in str(refused.value)
    assert fake.calls == []
    # Below Pocket TTS as well, whoever asks.
    monkeypatch.setattr(utils, "download_if_necessary", lambda address: pytest.fail(address))
    for address in NETWORK:
        with pytest.raises(tts_files.RefusedFileError):
            tts_model.download_if_necessary(address)
    assert followed == []


def test_the_doctor_advises_a_download_only_for_a_clear_source(
    cache: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, followed: list[str]
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    fake_model_cache(cache, "german")

    def check(model: str) -> Item:
        os.environ["PEBBO_WHISPER_CPU_MODEL"] = model
        return speech_check()

    for model in ("models/whisper", "./whisper", "../whisper", "synthetic/voice..small"):
        item = check(model)
        assert item.status == "error" and "download" not in item.fix, model
        assert "--set whisper_cpu_model=small" in item.fix and model not in item.message
        assert (FORM in item.message) == (model == "models/whisper")

    # A complete copy keeps working without the internet, and the doctor says that it stays as it is.
    add_whisper(cache, *WHISPER_FILES, repository="models/whisper")
    item = check("models/whisper")
    assert item.status == "ok" and "never asks for a newer one" in item.message and FORM in item.message

    # A folder that is there is a folder, however it is written.
    for model in ("models/local", "./local", "../local"):
        (work / model).mkdir(parents=True)
        for file in WHISPER_FILES:
            (work / model / file).write_bytes(b"synthetic")
        item = check(model)
        assert item.status == "ok" and "shows when Pebbo starts" in item.message, model
        assert "never asks" not in item.message

    # The address names a repository, and only that is offered for download.
    item = check(f"{HUB}synthetic/whisper-small")
    assert item.message == f"Not downloaded yet: Whisper {HUB}synthetic/whisper-small."
    assert "--download-models" in item.fix
    add_whisper(cache, *WHISPER_FILES, repository="synthetic/whisper-small")
    item = check(f"{HUB}synthetic/whisper-small")
    assert item.status == "ok" and "never asks" not in item.message
    assert followed == []


def test_the_doctor_names_the_way_out_before_a_download_that_would_be_refused(
    pebbo: Pebbo, cache: Path, loaded: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A complete copy written as owner/name works, but the download refuses it for every other model."""
    assert pebbo("setup", "--set", "whisper_cpu_model=Systran/faster-whisper-small")[0] == 0
    fake_model_cache(cache, "german")
    monkeypatch.setattr(doctor, "_model_state", lambda *_arguments: ("no_model", set()))
    assert by_id(pebbo("doctor")[1])["speech_models"]["status"] == "ok"

    assert pebbo("setup", "--set", "language=en")[0] == 0
    found = by_id(pebbo("doctor")[1])
    missing = "Not downloaded yet: the English Pocket TTS model, the voice vera for English."
    assert found["speech_models"]["message"] == missing
    download = "uv run pebbo setup --download-models"
    for name in ("speech_models", "speaker_model", "language_model"):
        fix = found[name]["fix"]
        assert "--set whisper_cpu_model=" in fix and download in fix, name
        assert fix.index("--set whisper_cpu_model=") < fix.index(download), name
        assert FORM in fix and "whisper_cpu_model=small" in fix and "Systran" not in fix, name
    # Taken at its word before the way out, the download refuses, as the doctor said it would.
    code, printed = pebbo("download-models")
    assert code == 2 and "Nothing was downloaded" in printed and loaded == []

    # Either way out leads to the download without a detour.
    for way_out in ("small", f"{HUB}Systran/faster-whisper-small"):
        loaded.clear()
        assert pebbo("setup", "--set", f"whisper_cpu_model={way_out}")[0] == 0
        found = by_id(pebbo("doctor")[1])
        assert download in found["speech_models"]["fix"]
        for name in ("speech_models", "speaker_model", "language_model"):
            assert "--set" not in found[name]["fix"], name  # The speaker model came with the first download.
        assert pebbo("download-models")[0] == 0
        assert loaded == [("load", (way_out, "cpu", "int8"), ENGLISH, "vera")]


def test_a_restored_network_path_is_replaced_with_setup_or_by_hand(tmp_path: Path) -> None:
    stored = json.dumps({"version": 1, "settings": {"tts_voice": f"{NETWORK[0]}/voice.safetensors"}})
    contents = archive.Contents(b"", None, stored.encode(), "0", 0.0, 0, 0)

    item = backup.describe(contents, tmp_path)[-1]

    # Setup replaces or removes a value it does not accept when the call names that setting.
    assert item.status == "warning" and "tts_voice must be" in item.message
    assert "pebbo setup --set tts_voice=VALUE --data-dir DIRECTORY" in item.fix
    assert "pebbo setup --unset tts_voice --data-dir DIRECTORY" in item.fix
    assert "DIRECTORY is the restored directory" in item.fix
    assert "by hand" in item.fix and "settings.json" in item.fix
    assert "synthetic.invalid" not in item.message + item.fix


def test_settings_that_setup_cannot_read_are_corrected_by_hand(tmp_path: Path) -> None:
    # No version stored a list, so setup has nothing to replace: it refuses the file as it is.
    stored = json.dumps({"version": 1, "settings": {"tts_voice": [f"{NETWORK[0]}/voice.safetensors"]}})
    contents = archive.Contents(b"", None, stored.encode(), "0", 0.0, 0, 0)

    item = backup.describe(contents, tmp_path)[-1]

    assert item.status == "warning" and "tts_voice must be" in item.message
    assert "by hand" in item.fix and "settings.json" in item.fix and "pebbo setup" not in item.fix
    assert "synthetic.invalid" not in item.message + item.fix


def test_a_restored_owner_and_name_is_never_asked_of_the_internet(
    pebbo: Pebbo,
    restored_copy: Callable[..., Path],
    cache: Path,
    loaded: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    followed: list[str],
) -> None:
    no_real_model(monkeypatch)
    into = restored_copy(language="en", whisper_cpu_model="models/whisper")

    review, release = released(pebbo, into)
    entry = by_id(review)["setting-whisper_cpu_model"]
    assert entry["status"] == "warning" and "never downloads it under this name" in entry["message"]
    assert "Look at whisper_cpu_model before you download models" in " ".join(release["notes"])

    item = by_id(pebbo("doctor", at=into)[1])["speech_models"]
    assert item["status"] == "error" and FORM in item["message"] and "download" not in item["fix"]
    code, printed = pebbo("download-models", at=into)
    assert code == 2 and "Nothing was downloaded" in printed and "models/whisper" not in printed
    assert loaded == [] and not cache.exists()

    # Only the owner's own word for the repository makes it one.
    assert pebbo("setup", "--set", f"whisper_cpu_model={HUB}models/whisper", at=into)[0] == 0
    assert pebbo("download-models", at=into)[0] == 0
    assert loaded == [("load", (f"{HUB}models/whisper", "cpu", "int8"), ENGLISH, "vera")]
    assert followed == []


def test_a_restored_repository_is_shown_and_a_network_path_stops_the_review(
    pebbo: Pebbo, restored_copy: Callable[..., Path], followed: list[str]
) -> None:
    into = restored_copy(whisper_cpu_model=f"{HUB}synthetic/whisper-small")

    code, review = pebbo("backup", "review", at=into)
    entry = by_id(review)["setting-whisper_cpu_model"]
    assert code == 0 and entry["status"] == "warning"
    assert "names a repository on huggingface.co" in entry["message"] and "--unset" in entry["fix"]

    # Written by hand or by an earlier Pebbo: the instance stays held until the setting is corrected.
    for name, value in (("tts_voice", f"{NETWORK[0]}/voice.safetensors"), ("whisper_model", NETWORK[1])):
        content = {"version": 1, "settings": {name: value}}
        (into / "settings.json").write_text(json.dumps(content), encoding="utf-8")
        code, review = pebbo("backup", "review", at=into)
        assert code == 1 and f"{name} must be" in json.dumps(review)
        assert "synthetic.invalid" not in json.dumps(review)
        code, report = pebbo("doctor", at=into)
        assert code == 1 and "speech_models" not in by_id(report) and "download" not in json.dumps(report)
    assert followed == []
