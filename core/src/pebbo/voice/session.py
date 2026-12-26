"""State of one conversation: who is speaking and what was created in it."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from itertools import combinations
from typing import TYPE_CHECKING, Any

import numpy as np
from loguru import logger

from pebbo import voice_consent
from pebbo.delivery import delivery_for
from pebbo.people.speaker import (
    LEARN_THRESHOLD,
    MATCH_THRESHOLD,
    OTHER_VOICE_THRESHOLD,
    SAMPLE_RATE,
    YOUNG_VOICEPRINT,
    Identification,
    SpeakerRecognizer,
    normalise,
)
from pebbo.presence import presence_for
from pebbo.routines.talk import RoutineTalk
from pebbo.store import Person, Store, VoiceClaim
from pebbo.timers import LocalTimers
from pebbo.voice.sentences import Sentence, carried_over
from pebbo.voice.untold import untold_for
from pebbo.voice.wake import only_a_call, words_of

if TYPE_CHECKING:
    from pebbo.tools.registry import MemoryChange

# An uncertain short turn does not turn a recognised person into a guest.
_SECONDS_TO_LOSE_IDENTITY = 3.0
# "Hey Pebbo" before a pause may stay unrecognised if it is not longer than this. An estimate,
# not measured. Its transcript must also hold nothing but the call.
_CALL_SECONDS = 1.0
# Stretches of speech remembered for one turn. While Pebbo sleeps there can be many.
_MAX_VOICES = 50
# Of how many conversations before this one Pebbo still knows which facts it replaced.
_EARLIER = 10


def _unclear(result: Identification, seconds: float) -> bool:
    """No match, but too short and too close to a known voice to be someone else for sure."""
    return (
        result.person_id is None
        and result.score >= OTHER_VOICE_THRESHOLD
        and seconds < _SECONDS_TO_LOSE_IDENTITY
    )


class VoiceRequests:
    """What unknown voices of one conversation agreed to, kept and taken back in the order of the turns.

    One thread does it beside the conversation, and always with the same steps in the database. So
    nobody can tell from the time of an answer whether there was something to keep or to delete.
    """

    def __init__(self, store: Store) -> None:
        self._store = store
        self._thread = ThreadPoolExecutor(1, thread_name_prefix="voice-requests")
        # Only changed in the thread: the latest request for each name, and what a no right after a
        # turn ends, with that turn.
        self._made: dict[str, VoiceClaim] = {}
        self._newest: tuple[set[int], int] | None = None
        # How often somebody said no, and how many of these the thread has dealt with.
        self._refusals = self._settled = 0

    def keep(
        self,
        name: str,
        voice: np.ndarray,
        *,
        revision: int | None,
        turn: int,
        stands: Callable[[], bool] = lambda: True,
    ) -> Future[str]:
        """Keep the voice of a turn that agreed, until someone confirms whose it is, or keep nothing.

        ``stands`` says whether the body it was heard at is still paired and connected. Returns how the
        log calls the outcome. Nobody in the conversation may learn it.
        """
        kept = self._thread.submit(self._keep, name, voice, revision, turn, stands)
        self._store.finish_before_end(kept)
        return kept

    def _keep(
        self, name: str, voice: np.ndarray, revision: int | None, turn: int, stands: Callable[[], bool]
    ) -> str:
        before = {claim.id for claim in self._made.values()}
        try:
            if not stands():
                self._newest = before, turn  # As below.
                return "refused"
            claim = self._store.add_voice_claim(
                name, voice, revision=revision, agreed_to=voice_consent.AGREED_TO, earlier=self._made
            )
            if claim.id not in before and not stands():  # Removed while this waited for the database.
                self._newest = before, turn
                self._store.withdraw_voice_claims({claim.id})
                return "refused"
        except LookupError:
            logger.info("Introduction heard, but no voice is kept for this name")
            return "refused"
        except sqlite3.Error as error:
            # Which open request this sentence repeats is unknown, so a no right after it means each.
            self._newest = before, turn
            logger.error("A voice request could not be stored: {}", type(error).__name__)
            return "failed"
        # Also for a request that was open already: a no right after this sentence takes it back.
        self._newest = {claim.id}, turn
        # A no that was said meanwhile comes right after this and decides. A later one finds it above.
        if self._refusals == self._settled:
            self._store.show_voice_claim(claim.id)
        logger.info("Voice claim {} is open", claim.id)
        return "pending" if claim.id in before else "claimed"

    def take_back(self, said: str, *, turn: int) -> Future[None] | None:
        """End the voice requests of this conversation if someone Pebbo does not know says no to them.

        Right after a request any no ends that one. Which unknown voice it was does not matter: a
        request that is gone can be made again.
        """
        newest = voice_consent.takes_back(said, right_after=True)
        every = voice_consent.takes_back(said, right_after=False)
        if not newest and not every:
            return None
        self._refusals += 1
        # From this moment nobody can confirm them any more. A repeated sentence may still wait for its
        # place, and then only the thread knows which request this no means. Until then all are hidden.
        self._store.hide_voice_claims([claim.id for claim in list(self._made.values())])
        self._store.end_voice_claims(self._meant(turn, newest, every))
        taken_back = self._thread.submit(self._take_back, turn, newest, every)
        self._store.finish_before_end(taken_back)
        return taken_back

    def _meant(self, turn: int, newest: bool, every: bool) -> set[int]:
        meant = {claim.id for claim in list(self._made.values())} if every else set()
        if newest and (latest := self._newest) is not None and turn == latest[1] + 1:
            meant |= latest[0]
        return meant

    def _take_back(self, turn: int, newest: bool, every: bool) -> None:
        try:
            self._store.withdraw_voice_claims(self._meant(turn, newest, every))
        except sqlite3.Error as error:
            # They stay ended, and the next write deletes them.
            logger.error("Voice requests could not be deleted yet: {}", type(error).__name__)
        self._settled += 1
        if self._refusals == self._settled:
            for claim in self._made.values():  # Those it did not mean.
                self._store.show_voice_claim(claim.id)


@dataclass(eq=False)
class Voice:
    """What speaker identification found for one stretch of speech."""

    order: int
    # Whether the audio holds all of the speech since the last turn and nothing from before it,
    # which may be someone else's.
    fresh: bool
    # Whether a long silence lies before this stretch of speech.
    after_silence: bool = False
    # Whether this stretch of speech is all there and lies in one turn. Not if its start was cut
    # off, if a turn was handled while it was spoken, or if its audio never arrived. What was
    # not heard may have been someone else, so such a stretch never shows who spoke.
    whole: bool = True
    # Whether the identification has finished. Until then nothing is known about the voice.
    done: bool = False
    # What this stretch of speech sounded like on its own, without the stretches before it, if
    # it was long enough to tell: the person it matched, or clearly nobody Pebbo knows.
    own_person_id: int | None = None
    own_guest: bool = False
    # The fingerprint of this stretch on its own, if it matched nobody Pebbo knows.
    unknown_print: np.ndarray | None = None
    # A name is unknown until transcription. Keep no names with the audio.
    people_revision: int | None = None
    # How long this stretch of speech was, without the silence before it.
    seconds: float = 0.0
    # Whether this stretch became words: ``None`` until its transcript is in, ``True`` also if
    # that is not sure. ``said`` are its words, if they surely belong to this stretch.
    worded: bool | None = None
    said: str | None = None
    # Only a mark that words from before the last conversation ended may still arrive.
    leftover: bool = False

    def other_than(self, person_id: int) -> bool:
        """Whether this stretch of speech on its own was clearly not the person's voice."""
        return self.own_guest or self.own_person_id not in (None, person_id)

    @property
    def known(self) -> bool:
        """Whether the stretch was heard completely and its identification has finished."""
        return self.done and self.whole


def _words_left_over(voices: Iterable[Voice]) -> bool:
    """Whether words from before the last conversation ended may belong to these voices."""
    return any(voice.leftover and voice.worded is not False for voice in voices)


@dataclass(eq=False)
class SpokenTurn:
    """A turn Pebbo handled, with the voices heard since the turn before."""

    message: dict[str, Any]
    voices: list[Voice]
    # Voices of the turn before whose words may have come too late for it, and be in this one.
    late: list[Voice] = field(default_factory=list)
    # Whether the forget tool ran for this turn: nothing said until then may be quoted.
    forgets: bool = False
    # Facts that were corrected in this turn, each as it was before and as it is now. What was said
    # about them until then is not quoted.
    corrected: list[tuple[str, str]] = field(default_factory=list)
    # Whom the turn was from when Pebbo handled it, see :meth:`settle`.
    settled: bool = False
    # Whether it held words from before the last conversation ended when Pebbo handled it. Then it
    # counts for nothing that is kept about anyone, also if it asks to forget something.
    leftovers: bool = False
    # Whether a known person may have spoken it although nobody was surely recognised. Then it is
    # nobody's, and Pebbo asks to hear it again instead of taking the speaker for a guest.
    doubtful: bool = False
    # Whether nothing shows that a guest spoke it either: its speech was too short or too unclear to
    # tell, or some of it was not heard whole.
    unclear: bool = False
    acts_for: int | None = None
    surely_from: int | None = None
    # Its place in the order of what was said, from the moment it is handled.
    sentence: Sentence | None = None
    # Whether it was given up because the client's session had ended. Then it is never quoted.
    dropped: bool = False

    def spoken_by(self, person_id: int) -> bool:
        """Whether the person's own voice, and no other, was recognised in this turn.

        For the answer Pebbo may guess: it waits only briefly for the identification and
        keeps the person through a short unclear turn. This decides what is kept as the
        person's words, so an open, unclear or mixed identification counts as no.
        """
        return all(voice.fresh for voice in self.voices) and self._recognised(self.voices, person_id)

    def confirms(self, person_id: int) -> bool:
        """Whether the speech of this turn was recognised as the person's own voice.

        This decides what Pebbo does for the person and what of theirs the language model gets
        to see (decisions 151 and 160). Sounds from before a long silence do not count if they
        surely left no words in the turn: unlike a quote (:meth:`spoken_by`), a request should
        not fail because music played a minute ago. That Pebbo began to speak in between, or
        that much time passed, does not matter: Pipecat may still have the same turn open.
        """
        speech: list[Voice] = []
        long_ago = False
        for voice in reversed(self.voices):
            if not long_ago or self._may_hold(voice):
                speech.insert(0, voice)
            long_ago = long_ago or voice.after_silence
        return self._recognised(speech, person_id)

    def _may_hold(self, voice: Voice) -> bool:
        """Whether words of this stretch of speech may be in the turn."""
        if voice.worded is False:
            return False
        said = words_of(voice.said or "")
        return not said or f" {said} " in f" {words_of(str(self.message.get('content')))} "

    def _may_be_a_known_persons(self) -> bool:
        """Whether a voice whose words may be in this turn matched a person on its own, or is still
        spoken or being recognised."""
        return any(
            (not voice.done or voice.own_person_id is not None) and self._may_hold(voice)
            for voice in (*self.late, *self.voices)
        )

    def holds_leftovers(self) -> bool:
        """Whether words from before the last conversation ended may be in this turn."""
        return any(voice.leftover and self._may_hold(voice) for voice in (*self.late, *self.voices))

    def follows_leftovers(self) -> bool:
        """Whether words from before the last conversation ended may have come before this turn."""
        return _words_left_over((*self.late, *self.voices))

    def _recognised(self, speech: list[Voice], person_id: int) -> bool:
        """Whether each stretch of speech matched the person on its own.

        Together with a longer sentence of theirs, a few words of someone else still sound like
        the person. So what several stretches sound like together is no evidence, and neither
        is a stretch that is too short or unclear, still being identified or not heard
        completely. The one exception is the call before a pause: a moment of unclear speech at
        the start is fine if its own transcript is nothing but "Hey Pebbo", which asks for nothing.
        """
        if not all(voice.known for voice in (*self.late, *speech)):
            return False
        own = [voice.own_person_id == person_id for voice in speech]
        if True not in own or any(voice.own_person_id != person_id for voice in self.late):
            return False
        first = own.index(True)
        call = speech[:first]
        if not all(own[first:]) or any(voice.other_than(person_id) for voice in call):
            return False
        return not call or (
            sum(voice.seconds for voice in call) <= _CALL_SECONDS
            and all(voice.said is not None and only_a_call(voice.said) for voice in call)
        )

    def by_guests(self) -> bool:
        """Whether nobody Pebbo knows can have said any of it: each stretch that may have become words
        was clearly someone else on its own."""
        speech = [voice for voice in (*self.late, *self.voices) if voice.worded is not False]
        return bool(speech) and all(voice.known and voice.own_guest for voice in speech)

    def unknown_voice(self) -> np.ndarray | None:
        """The fingerprint of the one unknown voice that spoke this turn, ``None`` if unsure.

        It is stored under the name said in the turn. So every stretch of speech needs a
        fingerprint, and they must sound alike: a mix of two voices, or the voice of someone
        who spoke before, would later take the wrong person for the one with that name.
        """
        speech = [*self.late, *self.voices]
        prints = [voice.unknown_print for voice in speech if voice.known and voice.unknown_print is not None]
        if not prints or len(prints) < len(speech):
            return None
        # A mix can sound like both speakers even when they sound nothing like one another.
        vectors = [normalise(each) for each in prints]
        if not all(float(a @ b) >= MATCH_THRESHOLD for a, b in combinations(vectors, 2)):
            return None
        return normalise(np.sum(vectors, axis=0))

    def introduction(self) -> tuple[np.ndarray | None, int | None]:
        """One unknown voice and the same people throughout every stretch of its introduction."""
        revisions = {voice.people_revision for voice in (*self.late, *self.voices)}
        if len(revisions) == 1 and None not in revisions:
            return self.unknown_voice(), revisions.pop()
        return None, None

    def settle(self, person_id: int | None) -> None:
        """Decide once whom the turn is from, with what is known about its voices right now.

        Pebbo answers and acts on a turn when it handles it. An identification that finishes
        later says something about the audio, but the turn was already handled without it, so
        it never lets Pebbo act for the person after the fact. They are asked to say it again.
        """
        if self.settled:
            return
        self.settled, self.leftovers = True, self.holds_leftovers()
        self.doubtful = self.leftovers or self._may_be_a_known_persons()
        heard = [voice for voice in (*self.late, *self.voices) if self._may_hold(voice)]
        guest = any(voice.own_guest for voice in heard)
        self.unclear = not all(voice.known for voice in heard) or (bool(heard) and not guest)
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
    # What was said, in this order, with the memories stored because of it.
    sentences: list[Sentence] = field(default_factory=list)
    # What the memory tools stored and removed in this conversation, oldest first.
    memory_changes: list[MemoryChange] = field(default_factory=list)
    # The same of the last conversations, so an old fact that is said again there takes nothing away.
    earlier_changes: list[list[MemoryChange]] = field(default_factory=list)
    people_in_conversation: set[int] = field(default_factory=set)
    # What unknown voices of this conversation asked to be remembered as.
    voice_requests: VoiceRequests = field(init=False)
    # What the speaker said last, so tools can check what was really said.
    last_utterance: str = ""
    # The recognised person whose turns are in the language model's context. When someone else
    # speaks, those turns are removed so they never reach a guest or another person.
    history_owner: int | None = None
    # Whether the context holds a guest's turns, which are dropped when a person speaks.
    history_guest: bool = False
    # The question about a routine Pebbo asked in this conversation. Never shared with another one.
    routines: RoutineTalk = field(default_factory=RoutineTalk)
    # What Pebbo hears and speaks (``pebbo.languages``). Most of its sentences are German for now.
    language: str = "de"
    # A chat on the paired phone of ``person``. Its token says who writes, a voice only suggests it.
    by_phone: bool = False
    # The phone of this chat was removed. A message still being thought about does nothing more.
    ended: bool = False
    # The turns in the language model's context, each with the voices heard in it.
    turns: list[SpokenTurn] = field(default_factory=list)
    # Grows with every turn and conversation, so audio can be told apart by the turn it is from.
    turn_count: int = 0
    # Grows when a conversation ends, so what is still running for it leaves the next one alone.
    conversation: int = 0
    # What this conversation's voices are reported with, so Pebbo says a private reminder only
    # in the conversation in which it recognised the person (pebbo.delivery).
    voice_source: object = field(default_factory=object, repr=False, compare=False)
    # The short timers of the PC app or body this conversation runs on (pebbo.timers). They
    # outlast the conversation and end with the connection. A phone's chat has none.
    timers: LocalTimers | None = field(default=None, repr=False, compare=False)
    # Whether speech that ends now, and speech that was heard out before, may still say who is
    # there (``run_conversation``). ``None``, as for the PC app: always. The first also decides
    # whether a question may still go to a provider (``pebbo.providers.voice``).
    allowed: Callable[[], bool] | None = field(default=None, repr=False, compare=False)
    heard_out: Callable[[], bool] | None = field(default=None, repr=False, compare=False)
    _voices: list[Voice] = field(default_factory=list)
    _heard: int = 0
    _applied: int = 0
    _pending: asyncio.Task[None] | None = None
    _identifying: set[asyncio.Task[None]] = field(default_factory=set)
    # The frame with which the newest speech began. A transcript says which speech it is of
    # (``pebbo.voice.speech_order``).
    newest_speech: int | None = None
    # The same marker when the turn began, before waiting for identification or a decision.
    turn_speech: int | None = None
    # Whether someone is speaking right now, as far as the speaker tap knows.
    _speaking: bool = False
    # A number may change hands even before the audio reaches the recognizer.
    _at_start: tuple[int, dict[int, int]] | None = None
    # Whether someone has spoken since the newest words that were transcribed, and whose words
    # may therefore still have been on their way when the last turn began.
    _behind: bool = False
    _late: list[Voice] = field(default_factory=list)
    # Whether words arrived that may be of more than one stretch of speech, so that the next
    # ones may be of an earlier stretch as well.
    _mixed_up: bool = False
    # Whether this conversation has parted with its voices before its end, see :meth:`part_early`.
    _parted: bool = False
    # The voice epoch (see ``Person``) under which each person was recognised in this conversation.
    _epochs: dict[int, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.voice_requests = VoiceRequests(self.store)

    @property
    def is_guest(self) -> bool:
        return self.person is None

    def history_person(self) -> Person | None:
        """Who spoke the words in the context, while that same voice still exists."""
        if self.history_owner is None:
            return None
        person = self.store.person(self.history_owner)
        if person is None or self._epochs.get(person.id) != person.voice_epoch:
            return None
        return person

    def still(self, person: Person) -> Person | None:
        """The person as they are now, ``None`` once what they were recognised by is gone.

        In a spoken conversation that is their stored voice, which ends when they are removed. A
        chat belongs to a pairing, which the chat checks itself.
        """
        now = self.store.person(person.id)
        return now if now is not None and (self.by_phone or now.voice_epoch == person.voice_epoch) else None

    def drop_ended(self) -> set[tuple[int, int]]:
        """Let go of everyone who was removed or whose voice was deleted since they were recognised.

        Their number may belong to someone else by now. Nothing they said, asked for or were
        asked counts any more, for nobody. Returns the numbers and voice epochs that are valid.
        """
        people = {person.id: person for person in self.store.people()}
        if self.person is not None:
            self._epochs.setdefault(self.person.id, self.person.voice_epoch)
        ended = {
            person_id
            for person_id, epoch in self._epochs.items()
            if person_id not in people or people[person_id].voice_epoch != epoch
        }
        if ended:
            logger.info("Someone in this conversation was removed or their voice deleted")
            self._let_go(ended)
        if self.person is not None:
            self.person = people[self.person.id]
        valid = {(person.id, person.voice_epoch) for person in people.values()}
        untold_for(self.store).keep_only(valid)
        for changes in self.earlier_changes:
            changes[:] = [change for change in changes if (change.person_id, change.epoch) in valid]
        return valid

    def _let_go(self, ended: set[int]) -> None:
        for person_id in ended:
            del self._epochs[person_id]
        self.people_in_conversation -= ended
        for voice in (*self._voices, *self._late, *(voice for turn in self.turns for voice in turn.voices)):
            if voice.own_person_id in ended:
                voice.own_person_id, voice.whole = None, False
        for turn in self.turns:
            turn.acts_for = None if turn.acts_for in ended else turn.acts_for
            turn.surely_from = None if turn.surely_from in ended else turn.surely_from
        question = self.routines.question
        speaking = {self.history_owner, self.person.id if self.person is not None else None}
        if ended & (speaking | {question.person_id if question is not None else None}):
            # Also what is still being thought about for them, see RoutineTalk.
            self.routines.end()
            self.routines = RoutineTalk()
        if self.person is not None and self.person.id in ended:
            self.person, self.score = None, 0.0
        if self.history_owner in ended:
            self.history_owner = None
        # Their sentences stay as nobody's, so that "das" does not skip them and mean something older.
        for sentence in self.sentences:
            if sentence.person_id in ended:
                sentence.person_id = None
        # Numbers of deleted facts come back as well.
        # In place, because the decisions under way hold this list.
        self.memory_changes[:] = [c for c in self.memory_changes if c.person_id not in ended]

    def may_have_asked(self, turn: SpokenTurn) -> list[Person]:
        """Everyone a turn that is nobody's for sure may be from: whoever was recognised in it, whom
        the conversation belongs to and whom Pebbo assumes to be speaking."""
        ids = {voice.own_person_id for voice in (*turn.late, *turn.voices)}
        ids |= {self.history_owner, self.person.id if self.person is not None else None}
        people = [self.store.person(person_id) for person_id in ids if person_id is not None]
        return [p for p in people if p is not None and self._epochs.get(p.id) == p.voice_epoch]

    def surely(self, person_id: int, turn: SpokenTurn | None = None) -> bool:
        """Whether the last message, or that of ``turn``, is certainly from this person, not just carried
        over to them."""
        if self.by_phone:
            return self.person is not None and self.person.id == person_id and not self.ended
        if turn is None and not self.turns:
            return False
        turn = turn or self.turns[-1]
        # Once the turn was handled, a voice identified later no longer makes it the person's.
        return turn.surely_from == person_id if turn.settled else turn.spoken_by(person_id)

    def speech_began(self) -> int:
        """Someone started to speak. Until their audio is in, nobody knows who it is.

        Until then Pebbo also says nothing private anywhere (``pebbo.delivery``). Returns a
        ticket for :meth:`identify_in_background` or :meth:`speech_dropped`.
        """
        self._speaking = self._behind = True
        if self.recognizer is not None:
            self._at_start = self.store.voice_snapshot()
        return delivery_for(self.store).whereabouts.voice_started(self.voice_source)

    def words_arrived(self, text: str, latest: bool) -> None:
        """Speech was transcribed. ``latest`` is false if someone has spoken again since then.

        Stretches of speech are transcribed one after the other, each into one text or none. So
        a latest text is of the newest stretch, and those before it without a text have none.
        Another text is of an earlier stretch. Which one is only sure if there is just one.
        """
        self._behind = self._speaking or not latest
        heard = [*self._late, *self._voices]
        waiting = [voice for voice in heard if voice.worded is None]
        if latest:
            for voice in waiting:
                voice.worded = False
            if heard:
                newest = heard[-1]
                newest.said = text if newest in waiting else None
                newest.worded = True
            self._mixed_up = False
            return
        if waiting and waiting[-1] is heard[-1] and not self._speaking:
            waiting.pop()  # The newest stretch is the one that began after these words.
        for voice in waiting:
            voice.worded = True
        if len(waiting) == 1 and not self._mixed_up:
            waiting[0].said = text
        else:
            self._mixed_up = True

    def words_from_unknown_speech(self) -> None:
        """Words arrive that cannot be tied to any speech, so the turn they are in is nobody's."""
        self._voices.insert(0, Voice(self._heard, fresh=False, whole=False, done=True, worded=True))

    def surely_speaking(self) -> int | None:
        """Who spoke since the last turn, 0 for a guest. ``None`` unless every stretch of speech that may
        have become words was recognised as the same one's by now."""
        speech = [voice for voice in (*self._late, *self._voices) if voice.worded is not False]
        speakers = {0 if voice.own_guest else voice.own_person_id for voice in speech}
        return speakers.pop() if len(speakers) == 1 and all(voice.known for voice in speech) else None

    def words_dropped(self, latest: bool) -> None:
        """The words transcribed until now, such as a "mhm" while Pebbo speaks, are in no turn.

        So it does not matter who said them. Unless someone has spoken again: whose words were
        dropped is not known then, and all voices stay.
        """
        if latest:
            self._voices, self._late = [], []

    def begin_turn(self, message: dict[str, Any]) -> SpokenTurn:
        """Tie the voices heard since the last turn to this one."""
        if not (self.turns and self.turns[-1].message is message):
            voices, self._voices = self._voices, []
            if self._speaking:
                # The turn arrives while its speech is still being heard. That audio is not
                # part of what was identified, so the turn is nobody's for sure.
                voices.append(Voice(self._heard, fresh=False, whole=False, worded=True))
            self.turns.append(SpokenTurn(message, voices, late=self._late))
            self.turn_speech = self.newest_speech
            self._late = [*self._late, *voices] if self._behind else []
            self.turn_count += 1
        return self.turns[-1]

    def with_speakers(self, messages: Sequence[dict[str, Any]], person_id: int) -> list[dict[str, Any]]:
        """Copies of context messages. User turns say whether the person surely spoke them.

        Words from before the last conversation ended are left out. They are someone else's, so a
        correction or a request to forget in them is not about what this person said.
        """
        turns = {id(turn.message): turn for turn in self.turns}
        given = {id(message) for message in messages}
        later = [turn for turn in self.turns if id(turn.message) not in given]
        # Whether a sentence without a turn of its own may be such words. Its voice is with the next turn.
        old = _words_left_over((*self._late, *self._voices)) or any(t.follows_leftovers() for t in later)
        marked = []
        for message in reversed(messages):
            copy = dict(message)
            if message.get("role") == "user":
                turn = turns.get(id(message))
                if turn is not None:
                    old = turn.follows_leftovers()
                if turn.leftovers if turn is not None else old:
                    continue
                copy["confirmed"] = turn is not None and not turn.dropped and turn.spoken_by(person_id)
                copy["forgets"] = turn is not None and turn.forgets
                copy["corrected"] = list(turn.corrected) if turn is not None else []
            marked.append(copy)
        return marked[::-1]

    def drop_turn(self, message: dict[str, Any]) -> None:
        """The client's session ended before this turn was handled."""
        for turn in self.turns:
            if turn.message is message:
                turn.dropped = True

    def speech_dropped(self, ticket: int) -> None:
        """Nobody will learn whose speech it was: the conversation ended in the middle of it."""
        self._at_start = None
        delivery_for(self.store).whereabouts.voice_unclear(ticket)

    def identify_in_background(
        self,
        samples: np.ndarray,
        *,
        fresh: bool = True,
        alone: np.ndarray | None = None,
        whole: bool = True,
        seconds: float | None = None,
        after_silence: bool = False,
        ticket: int | None = None,
    ) -> None:
        """Identify the speaker of an utterance without blocking the audio pipeline.

        ``fresh`` is false when the samples also hold speech from before the last turn, or
        not all of the speech since. When they also hold the stretches of speech heard just
        before, ``alone`` is the newest stretch without them. It is identified on its own as
        well, so that a second voice does not pass as the first. ``whole`` is false when the
        newest stretch was not heard completely or lies in more than one turn. ``seconds`` is
        how long it was, if its audio also holds the silence before it, and ``after_silence``
        whether a long silence lies before it. ``ticket`` is what :meth:`speech_began` returned
        for the newest stretch.
        """
        self._speaking = False
        heard = delivery_for(self.store).whereabouts
        if ticket is not None:
            heard.voice_ended(ticket)
        if self.recognizer is None or (self.allowed is not None and not self.allowed()):
            if ticket is not None:
                heard.voice_unclear(ticket)
            return
        self._heard += 1
        if seconds is None:
            seconds = len(samples if alone is None else alone) / SAMPLE_RATE
        voice = Voice(self._heard, fresh and whole, after_silence=after_silence, whole=whole, seconds=seconds)
        self._voices.append(voice)
        if len(self._voices) > _MAX_VOICES:
            # The oldest two count as one that nobody can be recognised by. If either may have
            # words in the turn, the turn is nobody's for sure.
            oldest, following = self._voices.pop(0), self._voices[0]
            following.fresh = following.whole = False
            following.said = None
            following.leftover = following.leftover or oldest.leftover
            either = {oldest.worded, following.worded}
            following.worded = True if True in either else None if None in either else False
            self._mixed_up = self._mixed_up or None in either
        # Audio supplied all at once, without a speech start, takes its snapshot here.
        voice.people_revision, before = self._at_start or self.store.voice_snapshot()
        self._at_start = None
        task = self._pending = asyncio.create_task(self._identify(samples, voice, before, alone, ticket))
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

    def _report(
        self, ticket: int | None, own: Identification | None, *, whole: bool = False, epoch: int = 0
    ) -> None:
        """Tell the delivery service whose voice a stretch of speech was, judged on its own.

        Only a match counts for a person, and only while the voice it matched is stored
        (``epoch``). A guest, a voice too short or too uncertain to tell and a failed
        identification all mean that someone else may be listening.
        """
        if ticket is None:
            return
        heard = delivery_for(self.store).whereabouts
        if own is not None and own.person_id is not None:
            heard.voice_recognised(ticket, own.person_id, clean=whole, epoch=epoch)
        else:
            heard.voice_unclear(ticket)

    async def _identify(
        self,
        samples: np.ndarray,
        voice: Voice,
        before: dict[int, int],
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
            self._report(ticket, None)
            raise
        finally:
            # Also after a failure: an open identification would otherwise look like a running one.
            voice.done = True
        if self.heard_out is not None and not self.heard_out():
            # The client was removed or replaced meanwhile. Nothing it heard is noted about anyone.
            voice.whole = False
            self._report(ticket, None)
            return
        valid = self.drop_ended()
        matched = {r.person_id for r in (result, own) if r is not None and r.person_id is not None}
        if any((person_id, before.get(person_id)) not in valid for person_id in matched):
            # It matched a voice that was deleted meanwhile. The number may be someone else's now.
            voice.whole = False
            self._report(ticket, None)
            return
        self._epochs.update((person_id, before[person_id]) for person_id in matched)
        # Whether Pebbo may say something private depends on the newest stretch alone.
        epoch = before.get(own.person_id, 0) if own is not None and own.person_id is not None else 0
        self._report(ticket, own, whole=voice.whole, epoch=epoch)
        if own is not None:
            voice.own_person_id = own.person_id
            voice.own_guest = own.person_id is None and not _unclear(
                own, seconds if alone is None else len(alone) / SAMPLE_RATE
            )
            # A long uncertain stretch can end the previous identity, but cannot establish a new one.
            if voice.own_guest and own.score < OTHER_VOICE_THRESHOLD:
                voice.unknown_print = own.embedding
        if voice.order <= self._applied:
            if own is not None and self.person is None and self._speaks_last(voice):
                self.apply(own)  # What came after it only sounded like a guest together with more.
            else:
                logger.debug("A late speaker identification is ignored, someone spoke since")
            return
        # The audio before may be Pebbo's echo or someone else's, also if its words were dropped. It
        # helps to guess who is speaking only while the newest stretch does not say so on its own.
        guess = own if own is not None and own.person_id is not None else result
        if guess is None:
            logger.info("Speaker: {:.1f} s of speech is too short to identify", seconds)
            return
        self._applied = voice.order
        if guess.person_id is None and not voice.own_guest and any(map(self._speaks_last, self._in_turn())):
            # A short "bitte" after a clear request. Together with an echo before it they sound like a
            # guest, but whoever was just recognised is still the best guess (decision 177).
            logger.info("Speaker: still person {}", self.person.id if self.person else "unknown")
            return
        self.apply(guess, seconds)
        if own is not None and voice.whole:
            self._learn(own)
        who = f"person {self.person.id}" if self.person else "guest"
        logger.info("Speaker: {} (similarity {:.2f}, {:.1f} s)", who, guess.score, seconds)

    def _in_turn(self) -> list[Voice]:
        """The voices since the last turn that was handled, also while Pebbo waits for them."""
        waiting = self.turns[-1].voices if self.turns and not self.turns[-1].settled else []
        return [*waiting, *self._voices]

    def _speaks_last(self, voice: Voice) -> bool:
        """Whether this stretch matched a person on its own, and none after it in the turn says
        anything about who spoke."""
        heard = self._in_turn()
        if voice.own_person_id is None or voice not in heard:
            return False
        after = heard[heard.index(voice) + 1 :]
        return not any(other.own_guest or other.own_person_id is not None for other in after)

    def apply(self, result: Identification, seconds: float = _SECONDS_TO_LOSE_IDENTITY) -> None:
        """Update who is speaking. A short uncertain turn keeps the previous speaker."""
        if result.person_id is None:
            if self.person is not None and _unclear(result, seconds):
                return
            self.person, self.score = None, result.score
            return
        self.person, self.score = self.store.person(result.person_id), result.score
        if self.person:
            epoch = self._epochs.get(self.person.id, self.person.voice_epoch)
            if self.person.voice_epoch != epoch:
                self.person, self.score = None, 0.0
                return
            self.people_in_conversation.add(self.person.id)
            presence_for(self.store).heard(self.person.id, epoch=epoch)

    def _learn(self, own: Identification) -> None:
        """Strengthen the person's fingerprint with one complete stretch of speech.

        ``own`` is what that stretch sounded like alone. Audio of several stretches may hold a
        few words of someone else, which must not become part of the person's fingerprint.
        """
        if self.recognizer is None or self.person is None or own.person_id != self.person.id:
            return
        # A new fingerprint from one short sentence is weak, so it also learns from
        # matching speech until it has a few samples.
        young = self.person.voice_samples < YOUNG_VOICEPRINT
        if own.score >= (MATCH_THRESHOLD if young else LEARN_THRESHOLD):
            self.recognizer.learn(self.person, own.embedding)

    def part_early(self) -> None:
        """Pebbo has said goodbye, and the conversation ends once it has done what was asked for.

        Whoever speaks from now on speaks in the next conversation, whenever this one ends. So
        the voices are parted here, as at every end, and :meth:`reset` keeps those heard since.
        """
        self._part_with_voices()
        self._parted = True

    def _part_with_voices(self) -> None:
        """Who is speaking is decided again from the next utterance."""
        self.person, self.score = None, 0.0
        self._leave_a_mark()
        self.turn_count += 1
        # An identification still running belongs to the conversation that ends.
        self._applied = self._heard

    def reset(self) -> None:
        """Start a fresh conversation, with nobody but who was heard since a goodbye."""
        if not self._parted:
            self._part_with_voices()
        self._parted = False
        since = {voice.own_person_id for voice in self._voices}
        if self.person is not None:
            since.add(self.person.id)
        self.people_in_conversation &= since
        self.sentences = carried_over(self.sentences)
        # Whose sentences are still open: deleting their voice from now on also ends those.
        kept = since | {sentence.person_id for sentence in self.sentences}
        self._epochs = {person_id: epoch for person_id, epoch in self._epochs.items() if person_id in kept}
        self.earlier_changes = [*self.earlier_changes, self.memory_changes][-_EARLIER:]
        # A new list: the decisions still under way keep the one of their own conversation.
        self.memory_changes = []
        self.voice_requests = VoiceRequests(self.store)
        self.last_utterance = ""
        self.history_owner = None
        self.history_guest = False
        self.routines.end()
        self.routines = RoutineTalk()
        self.turns.clear()
        self.conversation += 1

    def _leave_a_mark(self) -> None:
        """Let go of the voices heard until now, but not of the fact that their words may still come.

        Speech recognition and Pipecat's open turn know nothing of the end of a conversation.
        Words that are still on their way, or not in a handled turn yet, reach the next one. All
        that stays is one voice without a person or a fingerprint, so the turn with those words
        is nobody's. It goes with that turn, or with the next words Pebbo ignores.
        """
        open_words = {voice.worded for voice in (*self._late, *self._voices)} - {False}
        if self._speaking:
            open_words.add(None)
        self._voices, self._late = [], []
        if open_words:
            # A later final transcript can rule out a sound without words. It cannot undo
            # words already in the aggregator, even if both shared this marker.
            worded = True if True in open_words else None
            self._voices = [
                Voice(self._heard, fresh=False, whole=False, done=True, worded=worded, leftover=True)
            ]
            self._mixed_up = self._mixed_up or None in open_words
