"""The languages Pebbo's speech can be set to, and how its own sentences exist in both.

One core listens and speaks in one language, whatever a browser or a phone displays. Every sentence
of Pebbo's own is a :class:`Phrase`, which holds the German and the English wording side by side. It
is turned into the language of the core where it leaves for a person or a model (:func:`within`).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, SupportsIndex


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


class Phrase(str):
    """A sentence of Pebbo's, or a part of one, in both languages.

    It is the German text, with the English one beside it, so whoever knows nothing of languages goes
    on with German. An f-string or ``str.join`` keeps only the German text: put phrases together with
    :meth:`fill`, ``+`` or :func:`joined`. Names and what people said go in as they are.
    """

    __slots__ = ("en",)
    en: str

    def __new__(cls, de: str, en: str) -> Phrase:
        phrase = super().__new__(cls, de)
        phrase.en = en
        return phrase

    def __getnewargs__(self) -> tuple[str, str]:  # type: ignore[override]
        return str(self), self.en

    def fill(self, **values: object) -> Phrase:
        """Put values into the ``{places}`` of both wordings, a phrase as its own wording in each."""
        english = {name: within(value, "en") for name, value in values.items()}
        return Phrase(self.format(**values), self.en.format(**english))

    def __add__(self, other: str) -> Phrase:
        return Phrase(str(self) + str(other), self.en + within(other, "en"))

    def __radd__(self, other: str) -> Phrase:
        return Phrase(str(other) + str(self), within(other, "en") + self.en)

    def strip(self, chars: str | None = None) -> Phrase:
        return Phrase(str(self).strip(chars), self.en.strip(chars))

    def __getitem__(self, key: SupportsIndex | slice) -> str:
        return str(self)[key]


def within[Value](text: Value, language: str) -> Value | str:
    """The wording of a phrase in ``language``. Anything else, such as a name, stays as it is."""
    if not isinstance(text, Phrase):
        return text
    return text.en if language == "en" else str(text)


def joined(separator: str, parts: Sequence[str]) -> Phrase:
    """Phrases and other texts as one phrase, like ``str.join``."""
    english = [within(part, "en") for part in parts]
    return Phrase(str(separator).join(parts), within(separator, "en").join(english))


def listed(parts: Sequence[str], last: str = Phrase("und", "and")) -> Phrase:
    """Parts as one list, for example "A, B und C"."""
    if len(parts) < 2:
        return joined("", parts)
    return joined(", ", parts[:-1]) + " " + last + " " + parts[-1]


def capitalised(text: str) -> Phrase:
    """The text with a capital first letter, for the beginning of a sentence."""
    english = within(text, "en")
    return Phrase(text[:1].upper() + text[1:], english[:1].upper() + english[1:])


def reason(error: Exception) -> str:
    """The text of an error raised with one, as a phrase if it is one. ``str(error)`` is German."""
    return error.args[0] if error.args and isinstance(error.args[0], str) else str(error)


def in_language(value: Any, language: str) -> Any:
    """The same for every text in a structure, such as the parameters of a tool."""
    if isinstance(value, dict):
        return {key: in_language(item, language) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [in_language(item, language) for item in value]
    return within(value, language)
