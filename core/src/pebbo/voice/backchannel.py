"""Tell interruptions from backchannels while Pebbo is speaking or still acting.

People say "mhm", "ja" or "genau" while listening. Those must not stop Pebbo. A stop word
or real content must stop it at once. Pebbo's own voice leaking into the microphone must be
ignored as well. "Warte mal", "Moment" or "Wait" on its own stops Pebbo and lets the person go on,
without an answer.

Pebbo can have finished its answer while its tools still run or their confirmation is still to
come (decision 100). A "mhm" or "danke" then must not cancel what the person just asked for, so
until that is done it is told apart in the same way.
"""

from __future__ import annotations

import enum
import math
import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from loguru import logger
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InterimTranscriptionFrame,
    InterruptionFrame,
    TranscriptionFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.turns.user_start.base_user_turn_start_strategy import BaseUserTurnStartStrategy

from pebbo.voice.floor import Floor
from pebbo.voice.speaker_tap import JOIN_SECONDS
from pebbo.voice.speech_order import names_speech, speech_of
from pebbo.voice.wake import (
    SLEEP_WORDS,
    is_farewell,
    is_name,
    is_sleep_command,
    only_a_goodbye,
    without_thanks,
)

BACKCHANNELS = frozenset(
    {
        "mhm",
        "mh",
        "hm",
        "hmm",
        "mm",
        "aha",
        "ah",
        "oh",
        "ja",
        "jaja",
        "jo",
        "genau",
        "okay",
        "ok",
        "klar",
        "stimmt",
        "richtig",
        "achso",
        "ach",
        "so",
        "cool",
        "super",
        "gut",
        "nice",
        "wow",
        "echt",
        "krass",
        "voll",
        "jep",
        "yes",
        "yeah",
        "mhmh",
        "uh",
        "äh",
        "ähm",
        "hmhm",
        "na",
        "danke",
        "dankeschön",
        "dank",
        "vielen",
        "thanks",
        "thank",
    }
)
STOP_WORDS = frozenset(
    {"stopp", "stop", "halt", "warte", "moment", "ruhe", "still", "aufhören", "pause", "nein"}
)
# These stop Pebbo when nothing else is said: "Falsch!" is a stop, "Das ist nicht schlecht" is not.
# "No" as well: "There is no milk" is none.
LONE_STOP_WORDS = frozenset(
    {"nicht", "falsch", "abbrechen", "abbruch", "nee", "nö", "lass", "no", "nope", "nah", "cancel"}
)
# "Warte mal", "Moment bitte", "Hold on": Pebbo stops and listens. "Nein" is an answer, not a hold.
# "Second" only goes with one of them, because "the second one" is an answer.
_ENGLISH_HOLD_WORDS = frozenset({"wait", "hold", "hang"})
HOLD_WORDS = _ENGLISH_HOLD_WORDS | {"warte", "wart", "moment", "momentchen", "sekunde"}
_HOLD_FILLERS = frozenset(
    {"mal", "bitte", "kurz", "eine", "einen", "ganz", "doch", "noch", "pebbo"}
    | {"on", "a", "one", "just", "minute", "second", "sec", "please"}
)
_HOLD_MAX_WORDS = 4

# How many of the words must be Pebbo's own for a transcript to count as its echo.
_ECHO_SHARE = 0.7
# How long after a private announcement speech that begins can still be its echo. The core knows
# when it handed the audio over, not when it was heard: the PC app or the body buffers it, a
# wireless loudspeaker plays it later still, and the voice detection reports speech only after it
# has heard some of it.
_PRIVATE_FADES_SECONDS = 1.5
# A piece of the announcement that was understood shows that the microphone still heard it when
# that speech ended, so the time counts anew from there. It never counts beyond this long after
# the announcement: from then on whoever says one of its words is heard (decision 123).
PRIVATE_GONE_SECONDS = 3.0
# How many pieces of speech are remembered while their transcripts are still to come. A transcript
# settles its own piece and every one before it, so only a noise that nobody ever follows with a
# word adds to them. Speech recognition that is this far behind is of no use to anyone.
_PIECES_AT_MOST = 256
# Every word that can be a stop when it is heard together with a private announcement. The English
# ones to hold on are none: "Wait until Anna is home" is a sentence that asks for something.
_ANY_STOP = STOP_WORDS | SLEEP_WORDS | (HOLD_WORDS - _ENGLISH_HOLD_WORDS)

_WORD = re.compile(r"[\wäöüß]+", re.IGNORECASE)


class Utterance(enum.Enum):
    """How a transcript heard while Pebbo speaks should be treated."""

    BACKCHANNEL = "backchannel"
    STOP = "stop"
    CONTENT = "content"
    ECHO = "echo"


class Overheard(enum.Enum):
    """What a transcript is that holds words of a private announcement."""

    # Nothing but the announcement.
    ECHO = "echo"
    # The person stopped Pebbo while the microphone also heard the announcement.
    STOP = "stop"
    # The announcement and something else. Nobody knows who said what.
    UNCLEAR = "unclear"


def words(text: str) -> list[str]:
    """Split a transcript into lower-case words."""
    return [word.lower() for word in _WORD.findall(text)]


# Words that say nothing about what a private announcement is about, and change nothing in it.
_COMMON = frozenset(
    words(
        "ich du er sie es wir ihr mich dich mir dir uns euch sich mein meine dein deine "
        "der die das den dem des ein eine einen einem einer und oder "
        "ist sind bin bist hat habe soll sollst "
        "in im an am auf aus bei mit nach um von vom zu zum zur für mal bitte"
    )
)


def is_hold_command(text: str) -> bool:
    """Whether a transcript only asks Pebbo to hold on, for example "Warte mal" or "Moment bitte"."""
    tokens = words(text)
    return (
        0 < len(tokens) <= _HOLD_MAX_WORDS
        and any(token in HOLD_WORDS for token in tokens)
        and all(token in HOLD_WORDS or token in _HOLD_FILLERS for token in tokens)
    )


def _besides_thanks(tokens: list[str]) -> list[str]:
    """What else someone says who thanks Pebbo, also by its name: "Thank you so much, Pebbo"."""
    said = " ".join(tokens)
    rest = without_thanks(said)
    return tokens if rest == said else [word for word in rest.split() if not is_name(word)]


def classify(text: str, recent_bot_words: set[str] | None = None) -> Utterance:
    """Classify a transcript that arrived while Pebbo was speaking.

    Args:
        text: The transcript.
        recent_bot_words: Words Pebbo spoke in the last seconds, to detect its own echo.
    """
    tokens = words(text)
    if not tokens:
        return Utterance.BACKCHANNEL
    if any(token in STOP_WORDS for token in tokens):
        return Utterance.STOP
    content = [token for token in tokens if token not in BACKCHANNELS]
    if not content or BACKCHANNELS.issuperset(_besides_thanks(tokens)):
        return Utterance.BACKCHANNEL
    if all(token in LONE_STOP_WORDS for token in content):
        return Utterance.STOP
    if recent_bot_words and len(content) >= 2:
        overlap = sum(token in recent_bot_words for token in content) / len(content)
        if overlap >= _ECHO_SHARE:
            return Utterance.ECHO
    if len(content) >= 2:
        return Utterance.CONTENT
    return Utterance.BACKCHANNEL


@dataclass(frozen=True)
class Told:
    """The words of a private announcement: all of them in order, and those only it can have
    brought into a transcript."""

    private: tuple[str, ...]
    telling: frozenset[str]

    def overheard(self, text: str) -> Overheard | None:
        """What a transcript of speech over the announcement is. None if it holds nothing of it."""
        said = [word for word in words(text) if word not in BACKCHANNELS]
        content = [word for word in said if word not in _ANY_STOP]
        if not content or is_hold_command(text):
            return None
        telling = not self.telling.isdisjoint(content)
        own = sum(word in self.private for word in content)
        if not telling and own / len(content) < _ECHO_SHARE:
            return None
        foreign = [word for word in content if word not in self.private and word not in _COMMON]
        stops = len(said) > len(content)
        # An announcement can hold a stop word itself. Then only its very wording is an echo.
        if not foreign and (not stops or (telling and self._quotes(said))):
            return Overheard.ECHO
        if stops or LONE_STOP_WORDS.issuperset(foreign):
            return Overheard.STOP
        return Overheard.UNCLEAR

    def _quotes(self, said: list[str]) -> bool:
        private = [word for word in self.private if word not in BACKCHANNELS]
        return any(private[at : at + len(said)] == said for at in range(len(private)))


@dataclass
class _Piece:
    """A stretch of speech whose transcript is still to come."""

    # The number of the frame that reported its start.
    start: int
    # The private announcement it may hold an echo of.
    told: Told | None


class SpokenTextMemory:
    """Remembers what Pebbo said recently, to recognise its own voice as echo."""

    def __init__(self, window_seconds: float = 8.0) -> None:
        self._window = window_seconds
        self._entries: deque[tuple[float, str]] = deque()
        # The words of the last private announcement, in order, and those only it can have brought
        # into a transcript.
        self._private: list[str] = []
        self._telling: set[str] = set()
        # Until when speech that begins may be its echo, and the latest that can ever be.
        self._private_until = self._private_gone = 0.0
        # Whether speech that may hold its echo is still to be understood. Whoever sorts the
        # transcripts says so, and the words are kept for it.
        self.private_awaited = False

    def add(self, text: str) -> None:
        now = time.monotonic()
        self._entries.append((now, text))
        self._forget(now)

    def add_private(self, text: str) -> None:
        """Pebbo begins to say something for one person, until :meth:`private_over`."""
        self.add(text)
        if not self.private and not self.private_awaited:
            self._private, self._telling = [], set()
        # Another announcement can still be playing at another body, or have just ended, or what
        # was said over it is not understood yet.
        self._private = self._private + words(text)
        self._private_until = self._private_gone = math.inf
        # What comes before the colon ("Sara, ich soll dich erinnern:") is the same every time.
        opening, _, told = text.partition(": ")
        self._telling |= set(words(told or opening)) - _COMMON

    def private_over(self, ended: float | None = None) -> None:
        """The private announcement was played or stopped, now or at the time ``ended``."""
        ended = time.monotonic() if ended is None else ended
        self._private_until = min(self._private_until, ended + _PRIVATE_FADES_SECONDS)
        self._private_gone = min(self._private_gone, ended + PRIVATE_GONE_SECONDS)

    def private_heard(self, at: float) -> None:
        """Speech that ended at the time ``at`` held a piece of the announcement. More can follow."""
        if self._private and self._private_until != math.inf:
            until = min(at + _PRIVATE_FADES_SECONDS, self._private_gone)
            self._private_until = max(self._private_until, until)

    def private_since(self, began: float) -> bool:
        """Whether a private announcement was played at any time since ``began``, or just before."""
        return bool(self._private) and began < self._private_until

    @property
    def private(self) -> bool:
        """Whether a private announcement is being played, or was a moment ago."""
        return self.private_since(time.monotonic())

    def forget_private(self) -> None:
        """Nothing that is still to be understood can be the echo of a private announcement."""
        if not self.private and not self.private_awaited:
            self._private, self._telling = [], set()

    def told(self) -> Told:
        """The words of the private announcement, for speech that may be its echo."""
        return Told(tuple(self._private), frozenset(self._telling))

    def overheard(self, text: str) -> Overheard | None:
        """What a transcript of speech over a private announcement is. None if it holds nothing of it."""
        return self.told().overheard(text)

    def recent_words(self) -> set[str]:
        self._forget(time.monotonic())
        return {word for _, text in self._entries for word in words(text)}

    def _forget(self, now: float) -> None:
        while self._entries and now - self._entries[0][0] > self._window:
            self._entries.popleft()


class BackchannelAwareTurnStartStrategy(BaseUserTurnStartStrategy):
    """Start a user turn from transcripts, ignoring backchannels and echo while Pebbo is busy.

    Pebbo counts as busy while it speaks and while it prepares a reply, which ends when it
    starts speaking or after ``reply_wait_seconds``. It also is while the last turn's tools
    still run or their confirmation was not spoken yet (``Floor.owes``). A plain "ja" outside
    that window is a real answer, for example to a question Pebbo asked.

    The strategy is the first to see speech and to know what was said, so it keeps the
    :class:`Floor` up to date.

    A person's turn can have several parts, each with its own transcript. Once it holds something
    they said, a short word or echo after it no longer clears it: what was said before belongs to
    it, also while the turn before is still being worked on. "Stopp" and "Warte mal" still do.

    A single other word such as "Morgen", said while Pebbo is busy, starts no turn and does not cut
    Pebbo off. Its text is dropped: it may be someone else's, or about something Pebbo had not asked
    yet. But it may also change what comes next ("Morgen ... mach das Küchenlicht an"). So the turn
    after it is marked as missing a word (``Floor.word_missing``), and nothing is done for it. The mark
    ends with a stop, or with a silence after which speech is a new utterance (``JOIN_SECONDS``).

    Speech stops a private announcement at once (``pebbo.voice.announce``), so Pebbo is often not
    busy any more when the transcript comes. What was said while it was played is therefore sorted
    first (:meth:`overheard`). Text that holds something of the announcement never becomes part of the
    conversation. If it holds nothing else it is Pebbo's echo and changes nothing. With a stop word
    that is not the announcement's own, it stops Pebbo. Anything else is unclear: Pebbo gives up what
    it was doing, and does nothing for the next turn either, because a part of it may be missing.
    A transcript that names its speech (``pebbo.voice.speech_order``) is compared with what was said
    during that very speech, however late it comes and whoever has spoken since.

    ``ends_speech`` is for a conversation without the wake phrase:
    the wake strategy, which otherwise interrupts Pebbo on "Stopp", is not there. In such a
    conversation ``on_stop`` is told the sentence that stopped Pebbo, after it stopped.

    ``on_words`` runs for every transcript with its text, and ``on_dropped`` when its words are
    ignored. Both get whether it is of the latest speech, or someone has spoken again since.
    """

    def __init__(
        self,
        *,
        spoken: SpokenTextMemory,
        reply_wait_seconds: float = 8.0,
        floor: Floor | None = None,
        ends_speech: bool = False,
        on_stop: Callable[[str], object] = lambda _text: None,
        on_words: Callable[[str, bool], None] | None = None,
        on_dropped: Callable[[bool], None] | None = None,
        **kwargs: object,
    ) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self._spoken = spoken
        self._floor = floor or Floor()
        self._ends_speech = ends_speech
        self._on_stop = on_stop
        self._reply_wait = reply_wait_seconds
        self._bot_speaking = False
        self._awaiting_reply_until = 0.0
        self._on_words = on_words
        self._on_dropped = on_dropped
        self._latest = False
        # Whether a turn is open, and whether something the person said in it is kept.
        self._turn_open = self._turn_has_words = False
        # Whether a single word was dropped that may belong to what is said next, whether someone
        # is speaking, and when the last speech began and ended.
        self._word_dropped = self._speaking = False
        self._speech_began = self._speech_ended = 0.0
        # The speech whose transcripts are still to come, oldest first, and the announcements the
        # transcript that is handled now may hold an echo of, by the speech it is of.
        self._pieces: deque[_Piece] = deque(maxlen=_PIECES_AT_MOST)
        self._told: list[Told] = []

    @property
    def _over_private(self) -> bool:
        """Whether speech that is not understood yet began or went on during a private announcement."""
        return self._spoken.private_awaited

    @_over_private.setter
    def _over_private(self, over: bool) -> None:
        # The memory keeps the announcement's words as long as such speech is to be understood.
        self._spoken.private_awaited = over

    @property
    def busy(self) -> bool:
        return (
            self._bot_speaking
            or time.monotonic() < self._awaiting_reply_until
            or self._floor.owes()
            or self._floor.late
        )

    async def handle_user_turn_started(self) -> None:
        self._bot_speaking, self._turn_open = False, True
        self._floor.word_missing, self._word_dropped = self._word_dropped, False

    async def handle_user_turn_stopped(self) -> None:
        self._turn_open = self._turn_has_words = False
        self._awaiting_reply_until = time.monotonic() + self._reply_wait

    async def process_frame(self, frame: Frame) -> None:
        if isinstance(frame, BotStartedSpeakingFrame):
            self._bot_speaking, self._awaiting_reply_until = True, 0.0
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self._bot_speaking = False
        elif isinstance(frame, VADUserStartedSpeakingFrame):
            self._speech_began = time.monotonic()
            if self._speech_began - self._speech_ended > JOIN_SECONDS:
                self._word_dropped = self._over_private = False
            self._over_private = self._over_private or self._spoken.private
            self._spoken.forget_private()
            self._pieces.append(_Piece(frame.id, self._spoken.told() if self._spoken.private else None))
            self._speaking = True
            self._floor.speech_started()
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self._speaking = False
            self._speech_ended = time.monotonic()
            # An announcement can also have begun while the person was already speaking.
            if self._spoken.private_since(self._speech_began):
                self._over_private = True
                if self._pieces:
                    self._pieces[-1].told = self._spoken.told()
            self._floor.speech_stopped()
        elif isinstance(frame, TranscriptionFrame) and not isinstance(frame, InterimTranscriptionFrame):
            # Speech recognition marks the transcript of the newest speech, and the mark was checked
            # against the newest start (``pebbo.voice.speech_order``). Both learn of a new piece a
            # moment after this strategy does, so words that cross its beginning can still carry it.
            self._latest = frame.finalized and not self._speaking
            self.expect(frame)
            try:
                if self._on_words is not None:
                    self._on_words(frame.text, self._latest)
                await self._handle_transcription(frame.text)
            finally:
                # Only now: whoever waits for these words goes on as soon as they are understood.
                self._floor.transcribed(last=self._latest)
                if self._latest:
                    self._over_private = False

    def expect(self, frame: TranscriptionFrame) -> None:
        """This transcript is handled next, here and by the strategies before this one.

        If it names its speech, that speech is compared with the announcement it was heard over,
        also after a silence that ended the comparison for everything said since.
        """
        self._told = []
        if not names_speech(frame):
            return
        speech, pieces = speech_of(frame), self._pieces
        # Voice detection reports a start in two frames: first the one that comes here, then the
        # one speech recognition gets. So the speech is the last one that began by that number.
        # Transcripts come in the order of the speech: what is before it never gets one any more.
        while speech is not None and len(pieces) > 1 and pieces[1].start <= speech:
            pieces.popleft()
        known = speech is not None and bool(pieces) and pieces[0].start <= speech
        # If nobody knows which speech it is, it may be any that is still open.
        candidates = [pieces[0]] if known else pieces
        self._told = [piece.told for piece in candidates if piece.told is not None]

    def overheard(self, text: str) -> Overheard | None:
        """What a transcript is that holds words of the private announcement someone spoke over."""
        heard = self._spoken.overheard(text) if self._over_private else None
        for told in self._told:
            heard = heard or told.overheard(text)
        return heard

    def changes_nothing(self, text: str) -> bool:
        """Whether a transcript that comes while Pebbo is busy is neither a stop nor a sentence, but
        a "mhm", a "danke", another single word or an echo (decision 100)."""
        overheard = self.overheard(text)
        if overheard is not None:
            return overheard is Overheard.ECHO
        if is_sleep_command(text) or is_hold_command(text):
            return False
        return classify(text, self._spoken.recent_words()) in (Utterance.BACKCHANNEL, Utterance.ECHO)

    def second_goodbye(self, text: str) -> bool:
        """Whether someone says goodbye in a single word that is not Pebbo's own: "Bye" after "Goodbye!".

        The very word Pebbo has just said can be its echo and is none (decision 161)."""
        spoken = self._spoken.recent_words()
        if self.overheard(text) is not None or classify(text, spoken) is not Utterance.BACKCHANNEL:
            return False
        own = {word for word in words(text) if word not in BACKCHANNELS and word not in spoken}
        return bool(own) and is_farewell(text)

    def last_words(self, text: str) -> None:
        """This transcript ends the conversation, or is a second goodbye. It is sorted only after that. What
        it takes back was asked for before, so the floor learns of it now."""
        overheard = self.overheard(text)
        if self.changes_nothing(text) and not self.second_goodbye(text):
            return
        goodbye = is_farewell(text) and only_a_goodbye(text)
        if overheard is not None or is_sleep_command(text) or is_hold_command(text) or goodbye:
            self._floor.cut(stop=overheard is not Overheard.UNCLEAR)
        else:
            stop = classify(text, self._spoken.recent_words()) is Utterance.STOP
            self._floor.cut(stop=stop, text=text)

    async def _drop(self) -> None:
        await self.trigger_reset_aggregation()
        if self._on_dropped is not None:
            self._on_dropped(self._latest)

    async def _handle_transcription(self, text: str) -> None:
        overheard = self.overheard(text)
        if overheard is not None:
            # The microphone still heard the announcement when this speech ended.
            self._spoken.private_heard(self._speech_ended)
            await self._drop_overheard(overheard)
            return
        if is_sleep_command(text):
            self._floor.cut(stop=True)
            if self._ends_speech:
                await self.broadcast_frame(InterruptionFrame)
            await self._start_afresh()  # PebboWakeStrategy ends the conversation.
            if self._ends_speech:
                self._on_stop(text)
            return
        if is_hold_command(text):
            # Pebbo stops talking or thinking and listens. Answering "Ich warte" would be odd.
            logger.debug("Hold on: Pebbo stops and listens")
            self._floor.cut(stop=True)
            await self.broadcast_frame(InterruptionFrame)
            await self._start_afresh()
            return
        if not self.busy:
            if words(text):
                # Pebbo owes no answer, but it may still decide about an older request.
                self._floor.cut(stop=False, text=text)
                await self._keep_words()
            return
        spoken = self._spoken.recent_words()
        kind = classify(text, spoken)
        logger.debug("Heard while busy: {}", kind.value)
        if kind in (Utterance.STOP, Utterance.CONTENT):
            self._floor.cut(stop=kind is Utterance.STOP, text=text)
            await self._keep_words()
        elif not self._turn_has_words:
            # "Thank you", "Danke, Pebbo" and "Ciao" are no beginning of a request, unlike a single "später".
            harmless = BACKCHANNELS.union(spoken)
            unfinished = kind is Utterance.BACKCHANNEL and not self.second_goodbye(text)
            if unfinished and not harmless.issuperset(_besides_thanks(words(text))):
                self._word_dropped = True
            await self._drop()

    async def _drop_overheard(self, overheard: Overheard) -> None:
        """Drop a transcript with words of a private announcement, and do what else it asks for."""
        logger.debug("Heard over a private announcement: {}", overheard.value)
        if overheard is Overheard.ECHO:
            # Whatever else the turn held goes with it, so what follows may lack its beginning.
            self._word_dropped = self._word_dropped or self._turn_has_words
            self._turn_has_words = False
            await self._drop()
            return
        self._floor.cut(stop=overheard is Overheard.STOP)
        await self.broadcast_frame(InterruptionFrame)
        await self._start_afresh()
        self._word_dropped = overheard is Overheard.UNCLEAR

    async def _keep_words(self) -> None:
        """Start a turn with what was said, or go on with the one that is open."""
        await self.report_user_turn_started()
        self._turn_has_words = self._turn_open
        if self._turn_open and self._word_dropped:
            # Dropped after a stop had emptied the turn that is still open.
            self._floor.word_missing, self._word_dropped = True, False

    async def _start_afresh(self) -> None:
        """The person wants Pebbo to stop, so nothing said before belongs to what comes next."""
        self._turn_has_words = self._word_dropped = False
        if self._turn_open:
            self._floor.word_missing = False
        await self._drop()
