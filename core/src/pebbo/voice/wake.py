"""Detect "Hey Pebbo" in transcripts.

Speech recognition spells the made-up name in many ways ("Pebo", "Bebo", "Pecco") and often
drops the "Hey". Pebbo therefore wakes up when its name, compared phonetically, is among the
first words of a transcript.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from difflib import SequenceMatcher

from loguru import logger
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InterruptionFrame,
    TranscriptionFrame,
)
from pipecat.turns.types import ProcessFrameResult
from pipecat.turns.user_start.wake_phrase_user_turn_start_strategy import (
    WakePhraseUserTurnStartStrategy,
    _WakeState,
)

NAME = "pebbo"
KNOWN_SPELLINGS = frozenset(
    {
        "pebbo",
        "pebo",
        "peppo",
        "pepo",
        "bebo",
        "bebbo",
        "pebbu",
        "pebble",
        "pebbles",
        "peco",
        "people",
        "peppel",
        "beppo",
    }
)
GREETINGS = frozenset({"hey", "hei", "hi", "hallo", "he", "ey", "hoi", "ok", "okay"})
# Biases Whisper towards the name. It can make Whisper hear "Bebbo" in a lone "mhm", which
# is why a name on its own never wakes Pebbo (see addresses_pebbo).
RECOGNITION_HOTWORDS = "Pebbo"

_SIMILARITY = 0.72
_SEARCH_WORDS = 3
# Speech recognition sometimes splits the name into two short words, such as "Pei Bo".
_SPLIT_PART = 4
_WORD = re.compile(r"[a-zäöüß]+")
_PHONETIC = (
    ("ph", "f"),
    ("ck", "k"),
    ("b", "p"),
    ("d", "t"),
    ("g", "k"),
    ("c", "k"),
    ("q", "k"),
    ("u", "o"),
    ("ä", "e"),
    ("y", "i"),
)


def phonetic(word: str) -> str:
    """Reduce a word to a rough sound representation, for example "Pecco" to "peko"."""
    word = word.lower()
    for source, target in _PHONETIC:
        word = word.replace(source, target)
    return re.sub(r"(.)\1+", r"\1", word)


def is_name(word: str) -> bool:
    """Return whether a single word sounds like "Pebbo"."""
    word = word.lower()
    if word in KNOWN_SPELLINGS:
        return True
    return SequenceMatcher(None, phonetic(word), phonetic(NAME)).ratio() >= _SIMILARITY


_FUSED_GREETINGS = ("hei", "hai", "ei", "ai", "he", "hi")


def greeting_with_name(token: str) -> bool:
    """Return whether one word is a greeting and the name run together, such as "Eipepo"."""
    return any(
        token.startswith(greeting) and len(token) - len(greeting) >= 3 and is_name(token[len(greeting) :])
        for greeting in _FUSED_GREETINGS
    )


def addresses_pebbo(text: str) -> bool:
    """Return whether a transcript starts by addressing Pebbo.

    The name must come with a greeting ("Hey Pebbo") or be followed by at least two more
    words ("Pebbo, wie spät ist es?"). A lone name is ignored, because speech recognition
    sometimes hears it in short sounds such as "mhm".
    """
    tokens = _WORD.findall(text.lower())
    for index, token in enumerate(tokens[: _SEARCH_WORDS + 1]):
        if index == 0 and greeting_with_name(token):
            return True
        length = _name_length(tokens, index)
        if not length:
            continue
        greeted = any(word in GREETINGS for word in tokens[:index])
        followed = len(tokens) - index - length >= 2
        return greeted or followed
    return False


def words_of(text: str) -> str:
    """The words of a text in small letters, without punctuation and digits."""
    return " ".join(_WORD.findall(text.lower()))


def only_a_call(text: str) -> bool:
    """Return whether a transcript is a greeting, Pebbo's name or both, and nothing else.

    "Okay" is not taken for a greeting here, because on its own it is a yes. Digits and letters
    of other scripts are words as well, although Pebbo does not look for its name in them.
    """
    if any(character.isalnum() for character in _WORD.sub("", text.lower())):
        return False
    tokens = _WORD.findall(text.lower())
    if not tokens:
        return False
    index = 1 if tokens[0] in GREETINGS - {"ok", "okay"} else 0
    if index < len(tokens):
        index += 1 if greeting_with_name(tokens[index]) else _name_length(tokens, index)
    return index == len(tokens)


def _name_length(tokens: list[str], index: int) -> int:
    """How many words at ``index`` form the name: 1, 2 for a split name such as "Pei Bo", or 0."""
    token = tokens[index]
    if token in GREETINGS:
        return 0
    if is_name(token):
        return 1
    following = tokens[index + 1] if index + 1 < len(tokens) else ""
    if (
        following
        and len(token) <= _SPLIT_PART
        and len(following) <= _SPLIT_PART
        and is_name(token + following)
    ):
        return 2
    return 0


FAREWELLS = (
    "tschüss",
    "tschüs",
    "tschau",
    "ciao",
    "bye",
    "ade",
    "adieu",
    "gute nacht",
    "bis später",
    "bis bald",
    "bis morgen",
    "schlaf gut",
    "auf wiedersehen",
    "machs gut",
    "mach s gut",
    "servus",
)
SLEEP_WORDS = frozenset(
    {"stopp", "stop", "halt", "ruhe", "schluss", "aufhören", "schlafen", "still", "pause"}
)
_SLEEP_COMMAND_MAX_WORDS = 5
_FAREWELL_REPLY_SECONDS = 10.0


def is_farewell(text: str) -> bool:
    """Return whether a transcript says goodbye, for example "Okay, tschüss Pebbo"."""
    lowered = " ".join(_WORD.findall(text.lower()))
    return any(re.search(rf"\b{re.escape(farewell)}\b", lowered) for farewell in FAREWELLS)


def is_sleep_command(text: str) -> bool:
    """Return whether a short transcript tells Pebbo to stop, for example "Halt, stopp bitte"."""
    tokens = _WORD.findall(text.lower())
    return 0 < len(tokens) <= _SLEEP_COMMAND_MAX_WORDS and any(token in SLEEP_WORDS for token in tokens)


def is_fragment(text: str) -> bool:
    """Return whether a transcript is only a short start of an utterance, such as "Hey"."""
    return len(_WORD.findall(text.lower())) <= 3


class PebboWakeStrategy(WakePhraseUserTurnStartStrategy):
    """Pipecat's wake phrase strategy with phonetic matching of Pebbo's name.

    A short pause after "Hey Pebbo," splits speech into two transcripts. A short fragment is
    therefore kept for a few seconds and checked together with the next transcript.

    While awake, "Stopp" or "Ruhe" ends the conversation at once without an answer, and a
    goodbye ends it after Pebbo has said goodbye.

    ``owes`` tells whether Pebbo still does what the sentence with the goodbye asked for ("Stell einen
    Timer, tschüss") or has not said so yet. Then the conversation ends right after that (decision
    161). ``on_goodbye`` runs when Pebbo has said goodbye and that is still to come: whoever speaks
    from then on speaks in the next conversation. Of what is said meanwhile, a transcript that
    ``changes_nothing`` (a "danke", an echo) is ignored, and everything else ends the conversation at
    once. What the tools then still do about the sentence before is theirs to decide. A new call
    begins the next conversation in the same moment, for which ``on_new_call`` ends the one before
    without waiting.

    ``own_voice`` tells whether a transcript is only Pebbo's own voice, whose words count for
    nothing of this. ``on_stop`` is told the sentence that ended the conversation, after it
    ended. Nothing said to a sleeping Pebbo gets there. A stop word said to a sleeping Pebbo goes
    to ``on_stop_again``: it has nothing to stop and wakes nothing, but whoever still waits whether
    the sentence that ended the conversation goes on learns that it was said once more.

    ``on_dropped`` runs when speech is ignored because Pebbo sleeps, with whether its transcript
    is of the latest speech.
    """

    def __init__(
        self,
        *,
        timeout: float,
        fragment_seconds: float = 4.0,
        own_voice: Callable[[str], bool] = lambda _text: False,
        on_stop: Callable[[str], object] = lambda _text: None,
        on_stop_again: Callable[[str], object] = lambda _text: None,
        on_dropped: Callable[[bool], None] | None = None,
        owes: Callable[[], bool] = lambda: False,
        changes_nothing: Callable[[str], bool] = lambda _text: False,
        on_goodbye: Callable[[], None] = lambda: None,
        on_new_call: Callable[[], None] = lambda: None,
    ) -> None:
        super().__init__(phrases=["hey pebbo"], timeout=timeout)
        self._own_voice = own_voice
        self._on_stop, self._on_stop_again = on_stop, on_stop_again
        self._on_dropped = on_dropped
        self._owes, self._changes_nothing = owes, changes_nothing
        self._on_goodbye, self._on_new_call = on_goodbye, on_new_call
        self._fragment = ""
        self._fragment_at = 0.0
        self._fragment_seconds = fragment_seconds
        # A goodbye is heard first, then Pebbo answers it, then the conversation ends, once Pebbo
        # owes nothing more.
        self._farewell: str | None = None  # None, "heard", "replying" or "answered"
        self._farewell_at = 0.0

    async def process_frame(self, frame: Frame) -> ProcessFrameResult | None:
        if self._farewell == "answered":
            self._after_the_goodbye(frame)
        if self.state == _WakeState.AWAKE:
            said = frame.text if isinstance(frame, TranscriptionFrame) else ""
            if self._own_voice(said):
                said = ""
            if is_sleep_command(said):
                logger.info("Sleep command heard")
                await self.broadcast_frame(InterruptionFrame)
                await self.trigger_reset_aggregation()
                self.go_to_sleep()
                self._on_stop(said)
                return None
            if is_farewell(said) and self._farewell != "answered":
                self._farewell, self._farewell_at = "heard", time.monotonic()
            elif isinstance(frame, BotStartedSpeakingFrame) and self._farewell == "heard":
                self._farewell = "replying"
            elif isinstance(frame, BotStoppedSpeakingFrame) and self._farewell == "replying":
                if self._owes():
                    self._farewell, self._farewell_at = "answered", time.monotonic()
                    self._on_goodbye()
                else:
                    self.go_to_sleep()
                return None
            elif self._farewell == "heard" and time.monotonic() - self._farewell_at > _FAREWELL_REPLY_SECONDS:
                self.go_to_sleep()  # No goodbye came, end the conversation anyway.
                return None
        elif isinstance(frame, TranscriptionFrame) and is_sleep_command(frame.text):
            self._on_stop_again(frame.text)
        result = await super().process_frame(frame)
        if isinstance(frame, TranscriptionFrame) and self.asleep and self._on_dropped is not None:
            self._on_dropped(frame.finalized)
        return result

    def _after_the_goodbye(self, frame: Frame) -> None:
        """Pebbo has said goodbye and still does what was asked for. End the conversation if it is time."""
        waits = self._owes() and time.monotonic() - self._farewell_at <= _FAREWELL_REPLY_SECONDS
        if not isinstance(frame, TranscriptionFrame):
            if not waits:
                self.go_to_sleep()
        elif is_sleep_command(frame.text):
            return  # It ends every conversation by itself.
        elif self._calls(frame.text):
            self._begin_anew()
        elif not waits or not self._changes_nothing(frame.text):
            self.go_to_sleep()

    def _begin_anew(self) -> None:
        """Someone calls Pebbo, which only finished what the goodbye's sentence asked for."""
        logger.debug("A new call after the goodbye")
        self._farewell, self._fragment = None, ""
        self._on_new_call()

    @property
    def leaving(self) -> bool:
        """Whether the conversation ends with what Pebbo still says and does."""
        return self._farewell is not None

    @property
    def asleep(self) -> bool:
        return self.state != _WakeState.AWAKE

    def wake_up(self) -> None:
        """Wake Pebbo without the phrase, for example when a body's own wake word fired."""
        if self._farewell == "answered":
            self._begin_anew()
        elif self.state != _WakeState.AWAKE:
            self._fragment = ""
            self._transition_to_awake("hey pebbo")

    def go_to_sleep(self) -> None:
        """End the conversation until the next wake phrase."""
        self._farewell = None
        if self.state == _WakeState.AWAKE:
            self._transition_to_idle()

    def _check_wake_phrase(self, text: str) -> bool:
        if not self._calls(text):
            return False
        logger.debug("Wake phrase detected")
        self._transition_to_awake("hey pebbo")
        return True

    def _calls(self, text: str) -> bool:
        """Whether someone calls Pebbo with ``text``, alone or together with the fragment before it."""
        if self._own_voice(text):
            return False
        now = time.monotonic()
        recent = self._fragment if now - self._fragment_at <= self._fragment_seconds else ""
        candidate = f"{recent} {text}".strip()
        if addresses_pebbo(candidate):
            self._fragment = ""
            return True
        self._fragment, self._fragment_at = (text, now) if is_fragment(text) else ("", 0.0)
        return False
