"""State of one conversation: who is speaking and what was created in it."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from loguru import logger

from pebbo.delivery import delivery_for
from pebbo.people.speaker import (
    LEARN_THRESHOLD,
    MATCH_THRESHOLD,
    OTHER_VOICE_THRESHOLD,
    SAMPLE_RATE,
    YOUNG_VOICEPRINT,
    Identification,
    SpeakerRecognizer,
    merged,
)
from pebbo.presence import presence_for
from pebbo.routines.talk import RoutineTalk
from pebbo.store import Person, Store
from pebbo.voice.sentences import Sentence, carried_over

# An uncertain short turn does not turn a recognised person into a guest.
_SECONDS_TO_LOSE_IDENTITY = 3.0
# Stretches of speech remembered for one turn. While Pebbo sleeps there can be many.
_MAX_VOICES = 50


def _unclear(result: Identification, seconds: float) -> bool:
    """No match, but too short and too close to a known voice to be someone else for sure."""
    return (
        result.person_id is None
        and result.score >= OTHER_VOICE_THRESHOLD
        and seconds < _SECONDS_TO_LOSE_IDENTITY
    )


@dataclass(eq=False)
class Voice:
    """What speaker identification found for one stretch of speech."""

    order: int
    # Whether the audio holds all of the speech since the last turn and nothing from before it,
    # which may be someone else's.
    fresh: bool
    # Whether the audio also holds the stretches of speech heard just before this one.
    joined: bool = False
    # Whether this stretch of speech is all there and lies in one turn. Not if its start was cut
    # off, if a turn was handled while it was spoken, or if its audio never arrived. What was
    # not heard may have been someone else, so such a stretch never shows who spoke.
    whole: bool = True
    # Whether the identification has finished. Until then nothing is known about the voice.
    done: bool = False
    too_short: bool = False
    # No match, but too short and too close to a known voice to be someone else for sure.
    unclear: bool = False
    # The person the voice itself matched, never one carried over from the turn before. ``None``
    # for a guest, an unclear voice and while the identification is still running.
    person_id: int | None = None
    # What this stretch of speech sounded like on its own, without the stretches before it, if
    # it was long enough to tell: the person it matched, or clearly nobody Pebbo knows.
    own_person_id: int | None = None
    own_guest: bool = False

    def other_than(self, person_id: int) -> bool:
        """Whether this stretch of speech on its own was clearly not the person's voice."""
        return self.own_guest or self.own_person_id not in (None, person_id)

    @property
    def known(self) -> bool:
        """Whether the stretch was heard completely and its identification has finished."""
        return self.done and self.whole


@dataclass(eq=False)
class SpokenTurn:
    """A turn Pebbo handled, with the voices heard since the turn before."""

    message: dict[str, Any]
    voices: list[Voice]
    # Whether the forget tool ran for this turn: nothing said until then may be quoted.
    forgets: bool = False
    # Facts that were corrected in this turn, each as it was before and as it is now. What was said
    # about them until then is not quoted.
    corrected: list[tuple[str, str]] = field(default_factory=list)
    # Whom the turn was from when Pebbo handled it, see :meth:`settle`.
    settled: bool = False
    acts_for: int | None = None
    surely_from: int | None = None
    # Its place in the order of what was said, from the moment it is handled.
    sentence: Sentence | None = None

    def spoken_by(self, person_id: int) -> bool:
        """Whether the person's own voice, and no other, was recognised in this turn.

        For the answer Pebbo may guess: it waits only briefly for the identification and
        keeps the person through a short unclear turn. This decides what is kept as the
        person's words, so an open, unclear or mixed identification counts as no.
        """
        return (
            bool(self.voices)
            and all(voice.known and voice.fresh for voice in self.voices)
            and all(voice.too_short or voice.person_id == person_id for voice in self.voices)
            and not self.voices[-1].too_short
            and not any(voice.other_than(person_id) for voice in self.voices)
        )

    def confirms(self, person_id: int) -> bool:
        """Whether the speech of this turn was recognised as the person's own voice.

        This decides what Pebbo does for the person and what of theirs the language model gets
        to see (decision 151). The last stretch of speech must have matched them on its own, or
        the speech of the turn identified together, with no audio from an earlier turn in it.
        A short start that is unclear on its own, such as "Hey Pebbo" before a pause, is fine.
        A stretch that on its own is clearly someone else's is not, and neither is one that is
        still being identified or was not heard completely: what is not known yet, or never
        will be, may be someone else. Speech from before a longer silence is not part of the
        turn: unlike a quote (:meth:`spoken_by`), a request should not fail because the
        television ran a minute ago.
        """
        start = len(self.voices) - 1
        while start > 0 and self.voices[start].joined:
            start -= 1
        speech = self.voices[max(start, 0) :]
        if not speech or not all(voice.known for voice in speech):
            return False
        if any(voice.other_than(person_id) for voice in speech):
            return False
        return speech[-1].own_person_id == person_id or (
            speech[-1].person_id == person_id
            and all(voice.fresh for voice in speech)
            and all(voice.too_short or voice.unclear or voice.person_id == person_id for voice in speech)
        )

    def settle(self, person_id: int | None) -> None:
        """Decide once whom the turn is from, with what is known about its voices right now.

        Pebbo answers and acts on a turn when it handles it. An identification that finishes
        later says something about the audio, but the turn was already handled without it, so
        it never lets Pebbo act for the person after the fact. They are asked to say it again.
        """
        if self.settled:
            return
        self.settled = True
        if person_id is not None and self.confirms(person_id):
            self.acts_for = person_id
            self.surely_from = person_id if self.spoken_by(person_id) else None


def confirmed(person: Person | None, turn: SpokenTurn | None) -> Person | None:
    """The person a spoken turn may act for and read about, ``None`` if the turn is not surely theirs.

    ``person`` is who Pebbo assumes is speaking, which it keeps through a short unclear turn
    and while an identification is still running. The first call settles the turn.
    """
    if turn is None:
        return None
    turn.settle(person.id if person is not None else None)
    return person if person is not None and turn.acts_for == person.id else None


@dataclass
class ConversationState:
    """Tracks the current speaker and what was said and stored during the conversation."""

    store: Store
    recognizer: SpeakerRecognizer | None
    person: Person | None = None
    score: float = 0.0
    # Running mean of the unknown voice, kept so that "Ich bin Sara" can be confirmed later.
    unknown_embedding: np.ndarray | None = None
    unknown_samples: int = 0
    # What was said, in this order, with the memories stored because of it.
    sentences: list[Sentence] = field(default_factory=list)
    people_in_conversation: set[int] = field(default_factory=set)
    claimed_names: set[str] = field(default_factory=set)
    # A name heard before the voice was long enough to fingerprint, claimed on the next turn.
    pending_name: str | None = None
    # What the speaker said last, so tools can check what was really said.
    last_utterance: str = ""
    # The recognised person whose turns are in the language model's context. When someone else
    # speaks, those turns are removed so they never reach a guest or another person.
    history_owner: int | None = None
    # Whether the context holds a guest's turns, which are dropped when a person speaks.
    history_guest: bool = False
    # The question about a routine Pebbo asked in this conversation. Never shared with another one.
    routines: RoutineTalk = field(default_factory=RoutineTalk)
    # A chat on the paired phone of ``person``. Its token says who writes, a voice only suggests it.
    by_phone: bool = False
    # The phone of this chat was removed. A message still being thought about does nothing more.
    ended: bool = False
    # The turns in the language model's context, each with the voices heard in it.
    turns: list[SpokenTurn] = field(default_factory=list)
    # Grows with every turn and conversation, so audio can be told apart by the turn it is from.
    turn_count: int = 0
    # What this conversation's voices are reported with, so Pebbo says a private reminder only
    # in the conversation in which it recognised the person (pebbo.delivery).
    voice_source: object = field(default_factory=object, repr=False, compare=False)
    _voices: list[Voice] = field(default_factory=list)
    _heard: int = 0
    _applied: int = 0
    _pending: asyncio.Task[None] | None = None
    _identifying: set[asyncio.Task[None]] = field(default_factory=set)
    # Whether someone is speaking right now, as far as the speaker tap knows.
    _speaking: bool = False

    @property
    def is_guest(self) -> bool:
        return self.person is None

    def history_person(self) -> Person | None:
        """The person the conversation in the context belongs to, ``None`` if only guests spoke."""
        return self.store.person(self.history_owner) if self.history_owner is not None else None

    def surely(self, person_id: int) -> bool:
        """Whether the last message is certainly from this person, not just carried over to them."""
        if self.by_phone:
            return self.person is not None and self.person.id == person_id and not self.ended
        if not self.turns:
            return False
        turn = self.turns[-1]
        # Once the turn was handled, a voice identified later no longer makes it the person's.
        return turn.surely_from == person_id if turn.settled else turn.spoken_by(person_id)

    def speech_began(self) -> int:
        """Someone started to speak. Until their audio is in, nobody knows who it is.

        Until then Pebbo also says nothing private anywhere (``pebbo.delivery``). Returns a
        ticket for :meth:`identify_in_background` or :meth:`speech_dropped`.
        """
        self._speaking = True
        return delivery_for(self.store).whereabouts.voice_started(self.voice_source)

    def begin_turn(self, message: dict[str, Any]) -> SpokenTurn:
        """Tie the voices heard since the last turn to this one."""
        if not (self.turns and self.turns[-1].message is message):
            voices, self._voices = self._voices, []
            if self._speaking:
                # The turn arrives while its speech is still being heard. That audio is not
                # part of what was identified, so the turn is nobody's for sure.
                voices.append(Voice(self._heard, fresh=False, whole=False, done=True, too_short=True))
            self.turns.append(SpokenTurn(message, voices))
            self.turn_count += 1
        return self.turns[-1]

    def with_speakers(self, messages: Sequence[dict[str, Any]], person_id: int) -> list[dict[str, Any]]:
        """Copies of context messages. User turns say whether the person surely spoke them."""
        turns = {id(turn.message): turn for turn in self.turns}
        marked = []
        for message in messages:
            copy = dict(message)
            if message.get("role") == "user":
                turn = turns.get(id(message))
                copy["confirmed"] = turn is not None and turn.spoken_by(person_id)
                copy["forgets"] = turn is not None and turn.forgets
                copy["corrected"] = list(turn.corrected) if turn is not None else []
            marked.append(copy)
        return marked

    def speech_dropped(self, ticket: int) -> None:
        """Nobody will learn whose speech it was: the conversation ended in the middle of it."""
        delivery_for(self.store).whereabouts.voice_unclear(ticket)

    def identify_in_background(
        self,
        samples: np.ndarray,
        *,
        fresh: bool = True,
        alone: np.ndarray | None = None,
        whole: bool = True,
        ticket: int | None = None,
    ) -> None:
        """Identify the speaker of an utterance without blocking the audio pipeline.

        ``fresh`` is false when the samples also hold speech from before the last turn, or
        not all of the speech since. When they also hold the stretches of speech heard just
        before, ``alone`` is the newest stretch without them. It is identified on its own as
        well, so that a second voice does not pass as the first. ``whole`` is false when the
        newest stretch was not heard completely or lies in more than one turn. ``ticket`` is
        what :meth:`speech_began` returned for the newest stretch.
        """
        self._speaking = False
        heard = delivery_for(self.store).whereabouts
        if ticket is not None:
            heard.voice_ended(ticket)
        if self.recognizer is None:
            if ticket is not None:
                heard.voice_unclear(ticket)
            return
        self._heard += 1
        voice = Voice(self._heard, fresh and whole, joined=alone is not None, whole=whole)
        self._voices.append(voice)
        if len(self._voices) > _MAX_VOICES:
            # Which voices were left out is no longer known, so this turn is nobody's for sure.
            del self._voices[0]
            self._voices[0].fresh = self._voices[0].whole = False
        task = self._pending = asyncio.create_task(self._identify(samples, voice, alone, ticket))
        self._identifying.add(task)
        task.add_done_callback(self._identifying.discard)

    async def settled(self, timeout: float = 0.6) -> None:
        """Wait briefly for the running identifications, so the turn is handled for the right person.

        Whatever is still running after that is too late for this turn (see ``SpokenTurn.settle``).
        """
        running = [task for task in self._identifying if not task.done()]
        if not running:
            return
        # Only the wait ends after the timeout. The identifications themselves go on.
        _done, late = await asyncio.wait(running, timeout=timeout)
        if late:
            logger.debug("Speaker identification is still running")

    def _report(self, ticket: int | None, own: Identification | None, whole: bool) -> None:
        """Tell the delivery service whose voice a stretch of speech was, judged on its own.

        Only a match counts for a person. A guest, a voice too short or too uncertain to
        tell and a failed identification all mean that someone else may be listening.
        """
        if ticket is None:
            return
        heard = delivery_for(self.store).whereabouts
        if own is not None and own.person_id is not None:
            heard.voice_recognised(ticket, own.person_id, clean=whole)
        else:
            heard.voice_unclear(ticket)

    async def _identify(
        self,
        samples: np.ndarray,
        voice: Voice,
        alone: np.ndarray | None = None,
        ticket: int | None = None,
    ) -> None:
        recognizer = self.recognizer
        if recognizer is None:
            return
        seconds = len(samples) / SAMPLE_RATE

        def identify() -> tuple[Identification | None, Identification | None]:
            # Speech of which no audio arrived is too short to say anything about.
            result = recognizer.identify(samples) if len(samples) else None
            if alone is None:
                return result, result
            # The only check besides the joint one: the newest stretch on its own.
            return result, recognizer.identify(alone) if len(alone) else None

        try:
            result, own = await asyncio.to_thread(identify)
        except BaseException:
            self._report(ticket, None, voice.whole)
            raise
        finally:
            # Also after a failure: an open identification would otherwise look like a running one.
            voice.done = True
        # Whether Pebbo may say something private depends on the newest stretch alone.
        self._report(ticket, own, voice.whole)
        voice.too_short = result is None
        voice.person_id = result.person_id if result is not None else None
        voice.unclear = result is not None and _unclear(result, seconds)
        if own is not None:
            voice.own_person_id = own.person_id
            voice.own_guest = own.person_id is None and not _unclear(
                own, seconds if alone is None else len(alone) / SAMPLE_RATE
            )
        if voice.order <= self._applied:
            logger.debug("A late speaker identification is ignored, someone spoke since")
            return
        if result is None:
            logger.info("Speaker: {:.1f} s of speech is too short to identify", seconds)
            return
        self._applied = voice.order
        self.apply(result, seconds)
        who = f"person {self.person.id}" if self.person else "guest"
        logger.info("Speaker: {} (similarity {:.2f}, {:.1f} s)", who, result.score, seconds)

    def apply(self, result: Identification, seconds: float = _SECONDS_TO_LOSE_IDENTITY) -> None:
        """Update who is speaking. A short uncertain turn keeps the previous speaker."""
        if result.person_id is None:
            if self.person is not None and _unclear(result, seconds):
                return
            self.person, self.score = None, result.score
            self.unknown_embedding, self.unknown_samples = merged(
                self.unknown_embedding, self.unknown_samples, result.embedding
            )
            return
        self.person, self.score = self.store.person(result.person_id), result.score
        self.unknown_embedding, self.unknown_samples = None, 0
        if self.person:
            self.people_in_conversation.add(self.person.id)
            presence_for(self.store).heard(self.person.id)
            # A new fingerprint from one short sentence is weak, so it also learns from
            # matching turns until it has a few samples.
            young = self.person.voice_samples < YOUNG_VOICEPRINT
            threshold = MATCH_THRESHOLD if young else LEARN_THRESHOLD
            if result.score >= threshold and self.recognizer is not None:
                self.recognizer.learn(self.person.id, result.embedding)

    def reset(self) -> None:
        """Start a fresh conversation. Who is speaking is decided again from the next utterance."""
        self.person, self.score = None, 0.0
        self.unknown_embedding, self.unknown_samples = None, 0
        self.sentences = carried_over(self.sentences)
        self.people_in_conversation.clear()
        self.claimed_names.clear()
        self.pending_name = None
        self.last_utterance = ""
        self.history_owner = None
        self.history_guest = False
        self.routines.end()
        self.routines = RoutineTalk()
        self.turns.clear()
        self._voices = []
        self._speaking = False
        self.turn_count += 1
        # An identification still running belongs to the conversation that ended.
        self._applied = self._heard
