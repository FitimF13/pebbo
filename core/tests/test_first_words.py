"""Pebbo starts to speak at the first clause of its answer, and is ready before the first sentence."""

import asyncio
import json
from typing import Any

import numpy as np
import pytest
from pipecat.frames.frames import Frame, VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.whisper.stt import WhisperSTTService
from pipecat.utils.asyncio.task_manager import TaskManager

from pebbo.config import VoiceConfig
from pebbo.languages import LANGUAGES
from pebbo.store import Store
from pebbo.tools.registry import ToolRegistry
from pebbo.voice import actions, assistant, models
from pebbo.voice.first_words import FirstClauseAggregator, first_clause
from pebbo.voice.honesty import HonestSpeech
from pebbo.voice.persona import SYSTEM_PROMPT
from pebbo.voice.pipeline import VoiceServices
from pebbo.voice.session import ConversationState


@pytest.mark.parametrize(
    ("written", "clause"),
    [
        ("Ich liebe es, w", "Ich liebe es,"),
        ("Das ist ganz einfach: d", "Das ist ganz einfach:"),
        ("Das ist eine gute Frage – i", "Das ist eine gute Frage –"),
        ("Das kostet etwa 1,5 Franken, g", "Das kostet etwa 1,5 Franken,"),
    ],
)
def test_the_first_clause_ends_where_the_next_word_begins(written: str, clause: str) -> None:
    assert first_clause(written) == clause


@pytest.mark.parametrize(
    "written",
    [
        "Ich liebe es,",  # The model may still go on with a digit or a quotation mark.
        "Ich liebe es, ",
        "Klar, d",  # Too short to speak ahead: a pause would follow.
        "Ja, gern, d",
        "Das kostet etwa 1,5",  # A decimal comma is no end of a clause.
        "Ein Mensch-Maschine-D",  # Neither is a hyphen inside a word.
        'Er sagte "Ich komme, w',  # A quotation is not cut in two.
        "Das ist (wie gesagt, n",
        "Gut. Und dann, w",  # Only within one sentence.
        "Ich liebe es w",
    ],
)
def test_other_text_is_no_first_clause(written: str) -> None:
    assert first_clause(written) is None


def spoken(aggregator: FirstClauseAggregator, answer: str, step: int = 3) -> list[str]:
    """What the aggregator hands to speech synthesis while the model writes ``answer``."""

    async def run() -> list[str]:
        parts: list[str] = []
        for start in range(0, len(answer), step):
            async for aggregation in aggregator.aggregate(answer[start : start + step]):
                parts.append(aggregation.text)
        rest = await aggregator.flush()
        return [*parts, rest.text] if rest is not None else parts

    return asyncio.run(run())


def test_only_the_first_clause_of_an_answer_is_spoken_ahead() -> None:
    aggregator = FirstClauseAggregator(language="de")

    answer = "Ich liebe es, wenn es draussen regnet. Dann ist es, finde ich, gemütlich."
    assert spoken(aggregator, answer) == [
        "Ich liebe es,",
        "wenn es draussen regnet.",
        "Dann ist es, finde ich, gemütlich.",
    ]
    # Nothing is added and nothing is lost, whatever size the model's pieces have.
    for step in (1, 2, 7, 50):
        assert " ".join(spoken(aggregator, answer, step)) == answer
    # The next answer starts with its first clause again.
    assert spoken(aggregator, "Das ist ganz einfach: du fragst mich.")[0] == "Das ist ganz einfach:"
    # A short first sentence is spoken as before, and no later clause is split off.
    assert spoken(aggregator, "Gern! Das mache ich doch gern, wenn du magst.") == [
        "Gern!",
        "Das mache ich doch gern, wenn du magst.",
    ]


def test_an_interrupted_answer_does_not_keep_the_next_one_from_starting_early() -> None:
    aggregator = FirstClauseAggregator(language="de")

    async def run() -> list[str]:
        parts = [a.text async for a in aggregator.aggregate("Ich liebe es, wenn es draussen")]
        await aggregator.handle_interruption()
        parts += [a.text async for a in aggregator.aggregate("Es ist kurz nach eins, g")]
        return parts

    assert asyncio.run(run()) == ["Ich liebe es,", "Es ist kurz nach eins,"]


def test_a_claim_cannot_pass_in_two_halves() -> None:
    speech = HonestSpeech()

    # The first clause is harmless on its own and already spoken. The rest makes it a claim.
    assert speech.speak("Das habe ich mir,") != ""
    assert speech.speak("wie du wolltest, gemerkt.") == ""
    # A clause that claims an action is dropped, and the rest of its sentence with it.
    speech.allow_claims(False)
    assert speech.speak("Ich hab's mir gemerkt,") == ""
    assert speech.speak("dass du Tee magst.") == ""
    # The sentence after it is judged on its own again.
    assert speech.speak("Magst du ihn mit Honig?") != ""


def test_a_clause_of_an_interrupted_answer_does_not_count_for_the_next() -> None:
    speech = HonestSpeech()

    assert speech.speak("Ich hab's mir gemerkt,") == ""
    speech.allow_claims(False)  # A new turn begins.
    assert speech.speak("Es ist kurz nach eins.") == "Es ist kurz nach eins."
    # What the system speaks itself passes at any time and does not end a sentence in between.
    speech.allow("Hab ich mir gemerkt: Mag Tee.")
    assert speech.speak("Das ist ja schön,") != ""
    assert speech.speak("Hab ich mir gemerkt: Mag Tee.") != ""
    assert speech.speak("das habe ich mir gemerkt.") == ""


def test_judging_a_whole_sentence_does_not_disturb_the_speech_in_pieces() -> None:
    speech = HonestSpeech()

    # The filter for closing pleasantries judges whole sentences of the same answer while
    # speech synthesis gets them clause by clause. The two must not mix.
    assert speech.speak("Das habe ich mir,") != ""
    assert speech.filter("Das habe ich mir, wie du wolltest, gemerkt.") == ""
    assert speech.filter("Magst du ihn mit Honig?") != ""
    assert speech.speak("wie du wolltest, gemerkt.") == ""
    # A whole sentence that ends in a colon starts no clause either.
    assert speech.filter("Ich sag dir was:") != ""
    assert speech.filter("Ich hab es mir gemerkt.") == ""
    assert speech.speak("Es ist kurz nach eins.") != ""


class _SpeechModel:
    """Stands in for Whisper and Pocket TTS, and notes what it was asked to do."""

    sample_rate = 24_000

    def __init__(self) -> None:
        self.calls: list[Any] = []

    def transcribe(self, audio: np.ndarray, language: str) -> tuple[Any, None]:
        def segments() -> Any:
            self.calls.append(("transcribed", len(audio), language))
            yield from ()

        return segments(), None

    def get_state_for_audio_prompt(self, voice: str) -> str:
        return voice

    def generate_audio_stream(self, state: str, text: str, **_options: Any) -> Any:
        self.calls.append(("spoke", state, text))
        yield np.zeros(4, dtype=np.float32)


def test_the_first_clause_is_on_unless_the_owner_turns_it_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "_pocket_tts_model", lambda *_arguments: _SpeechModel())

    def services() -> VoiceServices:
        config = VoiceConfig(whisper_device="cpu")
        return VoiceServices(config, Store(":memory:"), None, registry=ToolRegistry())  # type: ignore[arg-type]

    monkeypatch.delenv("PEBBO_SPEAK_FIRST_CLAUSE", raising=False)
    tts = services().tts(HonestSpeech())
    assert isinstance(tts._text_aggregator, FirstClauseAggregator)
    assert tts._text_aggregator.language == tts.text_aggregation_language
    monkeypatch.setenv("PEBBO_SPEAK_FIRST_CLAUSE", "0")
    assert not isinstance(services().tts(HonestSpeech())._text_aggregator, FirstClauseAggregator)


class _Encoder:
    """Stands in for Whisper on a GPU: it counts the passes that keep the GPU awake."""

    def __init__(self) -> None:
        self.model = self
        self.n_mels = 128
        self.passes: list[tuple[int, ...]] = []

    def encode(self, features: np.ndarray) -> None:
        assert not features.any()  # Silence only, never what someone said.
        self.passes.append(features.shape)


def test_the_gpu_is_kept_awake_while_someone_speaks_in_a_conversation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(models, "_pocket_tts_model", lambda *_arguments: _SpeechModel())
    monkeypatch.setattr(models, "_AWAKE_PAUSE_SECONDS", 0.02)
    encoder = _Encoder()
    monkeypatch.setattr(models, "whisper_model", lambda *_arguments: encoder)
    asleep = [True]

    def services(device: str) -> VoiceServices:
        config = VoiceConfig(whisper_device=device)
        return VoiceServices(config, Store(":memory:"), None, registry=ToolRegistry())  # type: ignore[arg-type]

    async def speak(stt: models.SharedWhisperSTTService, seconds: float) -> int:
        async def push(_frame: Frame, _direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
            return None

        stt.push_frame = push  # type: ignore[method-assign,assignment]
        stt._task_manager = TaskManager(loop=asyncio.get_running_loop())
        stt.asleep = lambda: asleep[0]
        before = len(encoder.passes)
        await stt._keep_awake(True)
        await asyncio.sleep(seconds)
        await stt._keep_awake(False)
        await asyncio.sleep(0.1)  # A pass that was under way still finishes.
        during = len(encoder.passes) - before
        await asyncio.sleep(0.1)
        assert len(encoder.passes) - before == during  # No new pass after the person stopped.
        return during

    # Off unless the owner turns it on: its gain is not yet shown in a complete series.
    monkeypatch.delenv("PEBBO_KEEP_GPU_AWAKE", raising=False)
    assert not services("cuda").stt().keep_gpu_awake
    monkeypatch.setenv("PEBBO_KEEP_GPU_AWAKE", "1")
    on_gpu = services("cuda").stt()
    assert on_gpu.keep_gpu_awake
    # While Pebbo sleeps, talk in the room costs nothing extra.
    assert asyncio.run(speak(on_gpu, 0.1)) == 0
    asleep[0] = False
    assert asyncio.run(speak(on_gpu, 0.2)) >= 2
    assert set(encoder.passes) == {(128, 3000)}  # A whole window: a shorter pass does not wake the GPU.
    # Without a GPU there is nothing to keep awake, and the owner can turn it off again.
    on_cpu = services("cpu").stt()
    assert not on_cpu.keep_gpu_awake and asyncio.run(speak(on_cpu, 0.1)) == 0
    monkeypatch.setenv("PEBBO_KEEP_GPU_AWAKE", "0")
    assert not services("cuda").stt().keep_gpu_awake

    # The voice activity frames start and stop it, before the sentence is transcribed.
    order: list[Any] = []

    async def keep_awake(speaking: bool) -> None:
        order.append(speaking)

    async def transcribe(_self: Any, frame: Frame, _direction: FrameDirection) -> None:
        order.append(type(frame).__name__)

    monkeypatch.setattr(WhisperSTTService, "process_frame", transcribe, raising=False)

    async def frames() -> None:
        on_gpu._keep_awake = keep_awake  # type: ignore[method-assign]
        for frame in (VADUserStartedSpeakingFrame(), VADUserStoppedSpeakingFrame()):
            await on_gpu.process_frame(frame, FrameDirection.DOWNSTREAM)

    asyncio.run(frames())
    assert order == [True, "VADUserStartedSpeakingFrame", False, "VADUserStoppedSpeakingFrame"]


def test_speech_models_run_once_before_the_first_sentence(monkeypatch: pytest.MonkeyPatch) -> None:
    model = _SpeechModel()
    monkeypatch.setattr(models, "whisper_model", lambda *_arguments: model)
    monkeypatch.setattr(models, "_pocket_tts_model", lambda *_arguments: model)

    models.warm_up(("small", "cpu", "int8"), LANGUAGES["de"], "vera")

    # One second of silence and one word: nothing anyone said.
    assert model.calls == [("transcribed", 16_000, "de"), ("spoke", "vera", "Hallo.")]


def test_the_language_model_reads_its_fixed_prompts_before_the_first_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[tuple[str, dict[str, Any], float]] = []

    def request(base_url: str, _path: str, body: dict[str, Any], timeout: float, **_options: Any) -> bytes:
        requests.append((base_url, body, timeout))
        return json.dumps({"choices": [{"message": {"content": ""}}]}).encode()

    monkeypatch.setattr(actions, "llm_request", request)
    monkeypatch.setattr(assistant, "llm_request", request)
    registry = ToolRegistry()

    actions.warm_up("http://127.0.0.1:11434", "decider", registry.schemas())
    assistant.warm_up("http://127.0.0.1:11434", "talker")

    (_, decision, decision_timeout), (_, answer, _) = requests
    assert decision["model"] == "decider" and decision_timeout > assistant._DECISION_TIMEOUT_SECONDS
    assert answer["model"] == "talker" and answer["max_tokens"] == 1
    # The warm-up prompt begins exactly like the prompt of a real answer, so the model server
    # reuses it from its cache. It holds no person and nothing anyone said.
    state = ConversationState(Store(":memory:"), recognizer=None)
    real = f"{SYSTEM_PROMPT}\n\n{assistant.context_message(state)}"
    warm = answer["messages"][0]["content"]
    assert real.startswith(warm) and warm.startswith(SYSTEM_PROMPT)
    assert [message["content"] for message in answer["messages"][1:]] == ["Hallo"]
