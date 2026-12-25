"""The languages Pebbo's speech can be set to, and what each one needs.

One core listens and speaks in one language, whatever a browser or a phone displays. Adding a
language here is not enough to talk in it: prompts, answers and tools are German for now.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SpeechLanguage:
    """A language for speech recognition and speech synthesis."""

    # The value of the ``language`` setting, and Whisper's and Pipecat's code for it.
    code: str
    name: str
    # The Pocket TTS model Pipecat loads for ``code``, named after its file in ``pocket_tts/config``.
    tts_model: str
    # Said once to nobody while Pebbo warms up.
    warm_up_word: str


DEFAULT = "de"
# Pocket TTS has this voice for each of its languages, so Pebbo sounds alike in all of them.
DEFAULT_VOICE = "vera"
LANGUAGES = {
    language.code: language
    for language in (
        SpeechLanguage("de", "German", "german", "Hallo."),
        SpeechLanguage("en", "English", "english", "Hello."),
    )
}
