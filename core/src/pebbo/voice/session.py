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

# An uncertain short turn does not turn a recognised person into a guest.
_SECONDS_TO_LOSE_IDENTITY = 3.0
# Stretches of speech remembered for one turn. While Pebbo sleeps there can be many.
_MAX_VOICES = 50


@dataclass(eq=False)
class Voice:
    """What speaker identification found for one stretch of speech."""

    order: int
    # Whether the audio holds nothing from before the last turn, which may be someone else's.
    fresh: bool
    too_short: bool = False
    # The person the voice itself matched, never one carried over from the turn before. ``None``
    # for a guest, an unclear voice and while the identification is still running.
    person_id: int | None = None


@dataclass(eq=False)
class SpokenTurn:
    """A turn Pebbo handled, with the voices heard since the turn before."""

    message: dict[str, Any]
    voices: list[Voice]
    # Whether the forget tool ran for this turn.
    forgets: bool = False

    def spoken_by(self, person_id: int) -> bool:
        """Whether the person's own voice, and no other, was recognised in this turn.

        For the answer Pebbo may guess: it waits only briefly for the identification and
        keeps the person through a short unclear turn. This decides what is kept as the
        person's words, so an open, unclear or mixed identification counts as no.
        """
        return (
            bool(self.voices)
            and all(voice.fresh for voice in self.voices)
            and all(voice.too_short or voice.person_id == person_id for voice in self.voices)
            and not self.voices[-1].too_short
        )


@dataclass
class ConversationState:
    """Tracks the current speaker and the memories created during the conversation."""

    store: Store
    recognizer: SpeakerRecognizer | None
    person: Person | None = None
    score: float = 0.0
    # Running mean of the unknown voice, kept so that "Ich bin Sara" can be confirmed later.
    unknown_embedding: np.ndarray | None = None
    unknown_samples: int = 0
    created_memories: list[int] = field(default_factory=list)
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
        return bool(self.turns) and self.turns[-1].spoken_by(person_id)

    def begin_turn(self, message: dict[str, Any]) -> None:
        """Tie the voices heard since the last turn to this one."""
        if self.turns and self.turns[-1].message is message:
            return
        self.turns.append(SpokenTurn(message, self._voices))
        self._voices = []
        self.turn_count += 1

    def note_forget(self) -> None:
        """The person asked to forget something: nothing said until now may be quoted."""
        if self.turns:
            self.turns[-1].forgets = True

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
            marked.append(copy)
        return marked

    def speech_started(self) -> int:
        """Someone began to speak. Until it is known who, Pebbo says nothing private anywhere.

        Returns a ticket for :meth:`identify_in_background` or :meth:`speech_dropped`.
        """
        return delivery_for(self.store).whereabouts.voice_started(self.voice_source)

    def speech_dropped(self, ticket: int) -> None:
        """Nobody will learn whose speech it was: the conversation ended or the audio is gone."""
        delivery_for(self.store).whereabouts.voice_unclear(ticket)

    def identify_in_background(
        self,
        samples: np.ndarray,
        *,
        fresh: bool = True,
        ticket: int | None = None,
        stretch: np.ndarray | None = None,
        whole: bool = True,
    ) -> None:
        """Identify the speaker of an utterance without blocking the audio pipeline.

        ``fresh`` is false when the samples also hold speech from before the last turn.
        ``ticket`` is what :meth:`speech_started` returned for the newest stretch of speech.
        ``stretch`` is that stretch alone, when the samples are not exactly it: they hold
        earlier stretches too, or miss its beginning. ``whole`` is false when some of the
        stretch was dropped, so that it proves nothing about who spoke.
        """
        heard = delivery_for(self.store).whereabouts
        if ticket is not None:
            heard.voice_ended(ticket)
        if self.recognizer is None:
            if ticket is not None:
                heard.voice_unclear(ticket)
            return
        self._heard += 1
        voice = Voice(self._heard, fresh)
        self._voices.append(voice)
        if len(self._voices) > _MAX_VOICES:
            # Which voices were left out is no longer known, so this turn is nobody's for sure.
            del self._voices[0]
            self._voices[0].fresh = False
        self._pending = asyncio.create_task(self._identify(samples, voice, ticket, stretch, whole))

    async def settled(self, timeout: float = 0.6) -> None:
        """Wait briefly for a running identification, so the answer uses the right person."""
        if self._pending and not self._pending.done():
            try:
                await asyncio.wait_for(asyncio.shield(self._pending), timeout)
            except TimeoutError:
                logger.debug("Speaker identification is still running")

    def _report(self, ticket: int | None, result: Identification | None, clean: bool) -> None:
        """Tell the delivery service whose voice a stretch of speech was, judged on its own.

        Only a match counts for a person. A guest, a voice too short or too uncertain to
        tell and a failed identification all mean that someone else may be listening.
        """
        if ticket is None:
            return
        heard = delivery_for(self.store).whereabouts
        if result is not None and result.person_id is not None:
            heard.voice_recognised(ticket, result.person_id, clean=clean)
        else:
            heard.voice_unclear(ticket)

    async def _identify(
        self,
        samples: np.ndarray,
        voice: Voice,
        ticket: int | None = None,
        stretch: np.ndarray | None = None,
        whole: bool = True,
    ) -> None:
        recognizer = self.recognizer
        if recognizer is None:
            return
        seconds = len(samples) / SAMPLE_RATE

        def identify() -> tuple[Identification | None, Identification | None]:
            # Several stretches are identified together for the conversation, because short
            # ones give weak fingerprints. Together they can still sound like the person who
            # spoke first while a guest spoke last, so the newest counts on its own as well.
            result = recognizer.identify(samples)
            return result, result if stretch is None else recognizer.identify(stretch)

        try:
            result, own = await asyncio.to_thread(identify)
        except BaseException:
            self._report(ticket, None, clean=False)
            raise
        self._report(ticket, own, clean=whole)
        voice.too_short = result is None
        voice.person_id = result.person_id if result is not None else None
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
            uncertain = result.score >= OTHER_VOICE_THRESHOLD
            if self.person is not None and uncertain and seconds < _SECONDS_TO_LOSE_IDENTITY:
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
        self.created_memories.clear()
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
        self.turn_count += 1
        # An identification still running belongs to the conversation that ended.
        self._applied = self._heard
