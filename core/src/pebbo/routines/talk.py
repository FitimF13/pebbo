"""What one conversation waits for an answer to, and the routine meant by "sie".

Pebbo asks whether to save or delete a routine, and whether to forget a fact unless the request itself names
it in full (decision 167). There is one open question at a time, and a new one takes its place.

A yes is only worth something as the answer to a question. Pebbo keeps the question it asked in
the conversation it asked it in, one voice conversation or the chat of one phone, and in memory
only. So a "ja" on another phone, by another person, after a restart, ten minutes later or after
talking about something else saves and deletes nothing. In the last case Pebbo asks once more, and
also when it was cut off, because then nobody knows what was heard. In a voice conversation a
question counts only once it was played to its end, so one that was never heard is never answered.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from pebbo.languages import DEFAULT, Phrase, within
from pebbo.voice.refusals import declines, declines_outright

if TYPE_CHECKING:
    from pebbo.store import Memory
    from pebbo.tools.registry import Consent, ToolContext
    from pebbo.voice.sentences import Sentence

# How long a question waits for its answer.
OPEN_SECONDS = 10 * 60
# What Pebbo says when an answer was no yes.
UNSURE = Phrase(
    "Ich bin nicht sicher, wer das gesagt hat, deshalb habe ich nichts geändert.",
    "I'm not sure who said that, so I changed nothing.",
)
NOT_CLEAR = Phrase("Das war für mich kein klares Ja.", "That wasn't a clear yes to me.")
ANSWER_NOT_CHECKED = Phrase(
    "Deine Antwort konnte ich gerade nicht prüfen, geändert ist nichts.",
    "I couldn't check your answer just now, so nothing has changed.",
)
READ_AGAIN = Phrase("Zur Sicherheit noch einmal:", "Once more to be safe:")
# What the action agent learns while a question is open.
_UNSURE_FORGET = Phrase(
    "Pebbo hat gerade gefragt, ob es einen gemerkten Eintrag vergessen soll. Stimmt der Gast zu, "
    "rufe forget mit 'zuletzt' auf, sonst nichts davon.",
    "Pebbo has just asked whether it should forget a remembered entry. If the guest agrees, "
    "call forget with 'last', otherwise nothing of the kind.",
)
_UNSURE_ROUTINE = Phrase(
    "Pebbo hat gerade gefragt, ob es eine Routine {doing} soll. Stimmt der Gast zu, rufe "
    "confirm_routine auf, sonst nichts davon.",
    "Pebbo has just asked whether it should {doing} a routine. If the guest agrees, call "
    "confirm_routine, otherwise nothing of the kind.",
)
_ASKED_FORGET = Phrase(
    "Pebbo hat gefragt, ob es den Eintrag «{text}» vergessen soll. Stimmt {name} zu, "
    "rufe forget mit genau diesem Text auf. Meint {name} einen anderen Eintrag, rufe forget mit "
    "dessen Text auf, sonst nichts davon.",
    "Pebbo has asked whether it should forget the entry «{text}». If {name} agrees, "
    "call forget with exactly this text. If {name} means another entry, call forget with "
    "the text of that one, otherwise nothing of the kind.",
)
_ASKED_DELETE = Phrase(
    "Pebbo hat gefragt, ob es die Routine «{routine}» löschen soll. Stimmt {name} zu, "
    "rufe confirm_routine auf, sonst nichts davon.",
    "Pebbo has asked whether it should delete the routine «{routine}». If {name} agrees, "
    "call confirm_routine, otherwise nothing of the kind.",
)
_ASKED_SAVE = Phrase(
    "Pebbo hat den Entwurf einer Routine vorgelesen und gefragt, ob es sie speichern soll. "
    "Sie ist noch nicht gespeichert: {text}\n"
    "- Stimmt {name} ohne Änderung zu: confirm_routine.\n"
    "- Will {name} etwas daran ändern: teach_routine mit der Änderung.\n"
    "- Will {name} sie nicht: discard_routine.\n"
    "- Will {name} sie ausprobieren: test_routine.\n"
    "- Fragt {name} nur etwas dazu oder spricht von etwas anderem: nichts davon. Geräte aus "
    "dem Entwurf schaltest du jetzt nicht.",
    "Pebbo has read out the draft of a routine and asked whether to save it. "
    "It is not saved yet: {text}\n"
    "- If {name} agrees without a change: confirm_routine.\n"
    "- If {name} wants to change something in it: teach_routine with the change.\n"
    "- If {name} does not want it: discard_routine.\n"
    "- If {name} wants to try it out: test_routine.\n"
    "- If {name} only asks something about it or talks about something else: none of these. You do not "
    "switch devices from the draft now.",
)


@dataclass
class OpenQuestion:
    """Pebbo asked whether to save a draft, to delete a routine or to forget a fact."""

    kind: Literal["save", "delete", "forget"]
    routine_id: int
    person_id: int
    name: str
    # The routine as it was read back.
    text: str
    # Which version of the routine that was. A yes or no is for this one only.
    version: str
    # Which routine it is, whatever changes about it, see RoutineTalk.last.
    uid: str
    asked_at: float = field(default_factory=time.time)
    # Whether Pebbo said that a yes is also the owner's approval. Only then it is one.
    approves: bool = False
    # Whether it was the last thing Pebbo asked, and in a voice conversation was heard. Only then
    # a yes counts without reading it again.
    direct: bool = True
    # The fact to forget, as it was when Pebbo named it. Then nothing above is about a routine.
    fact: Memory | None = None
    # The sentence Pebbo asked it for. Several are decided on at once, and each has only its own question.
    asked_for: Sentence | None = field(default=None, repr=False, compare=False)


def question_to_forget(fact: Memory, person_id: int) -> OpenQuestion:
    return OpenQuestion("forget", 0, person_id, "", fact.text, version="", uid="", fact=fact)


@dataclass
class Said:
    """What was said while Pebbo was still busy with an earlier sentence (decision 176)."""

    # The number of the cut it was, see ``RoutineTalk.cuts``.
    cut: int
    # Empty for a mere stop, which gets no turn of its own.
    text: str
    # Whether it holds a stop word.
    stop: bool
    # Who surely said it, 0 for a guest. ``None`` while nobody knows.
    speaker: int | None = None
    # Whether it is a whole turn. Until its turn is handled, the pieces of a sentence stand alone.
    turn: bool = False
    # Whether the voice was looked at. If ``speaker`` is ``None`` then, nobody will ever know.
    placed: bool = False
    # Words over a private announcement. Nobody knows what the person said and what Pebbo did.
    unclear: bool = False


# How long an effect waits to learn who said something: the pause after which a sentence counts as
# finished, and the identification of the voice.
SPEAKER_SECONDS = 5.0
# How much of it is kept. A decision takes seconds.
_KEPT = 20


@dataclass
class RoutineTalk:
    """Kept in the conversation state (``pebbo.voice.session.ConversationState``)."""

    question: OpenQuestion | None = None
    # The routine talked about last, for "probier sie jetzt" and "pausier sie", by its ``uid``. Its number
    # can be another routine's by now, and its version changes when it is approved elsewhere.
    last: str | None = None
    # Why the last routine the model filled in was refused, for its next attempt. One of Pebbo's own
    # fixed questions, never what someone said.
    refused: str = ""
    # Grows whenever Pebbo is cut off, so a yes still being thought about is no longer taken.
    cuts: int = 0
    # What was said with these cuts, oldest first, as far as Pebbo understood it.
    since: list[Said] = field(default_factory=list)
    _placed: asyncio.Event = field(default_factory=asyncio.Event, repr=False, compare=False)
    # A voice conversation: a question can be answered only after :meth:`heard`.
    aloud: bool = False
    # The question that is still to be spoken.
    unspoken: OpenQuestion | None = None
    # The conversation is over. What is still being thought about is neither done nor said.
    ended: bool = False

    def open(self, person_id: int | None) -> OpenQuestion | None:
        """The question this person still may answer, if any. A stale one is dropped."""
        question = self.question
        if question is not None and time.time() - question.asked_at > OPEN_SECONDS:
            question = self.question = None
        return question if question is not None and question.person_id == person_id else None

    def about_routine(self, person_id: int | None) -> OpenQuestion | None:
        """The question about a routine this person still may answer, if any."""
        question = self.open(person_id)
        return question if question is not None and question.kind != "forget" else None

    def to_forget(self, person_id: int | None) -> OpenQuestion | None:
        """The question about forgetting a fact this person still may answer, if any."""
        question = self.open(person_id)
        return question if question is not None and question.kind == "forget" else None

    def waits(self) -> OpenQuestion | None:
        """The question a yes would answer right now, whoever it was put to."""
        question = self.question
        if question is None or not question.direct or time.time() - question.asked_at > OPEN_SECONDS:
            return None
        return question

    def ask(self, question: OpenQuestion, sentence: Sentence | None = None) -> None:
        """Put this question, for ``sentence``. Nobody hears one for an older sentence than the open
        question is for, so that one stays."""
        newest = self.question.asked_for if self.question is not None else None
        if sentence is not None and newest is not None and newest.began > sentence.began:
            return
        question.asked_for = sentence
        self.question, self.last = question, question.uid or self.last
        if self.aloud:
            question.direct, self.unspoken = False, question

    def heard(self) -> None:
        """Pebbo has said everything it had to say. The question in it can now be answered."""
        if self.unspoken is not None and self.unspoken is self.question:
            self.unspoken.direct = True
        self.unspoken = None

    def no_longer_known(self, fact: Memory) -> None:
        """A fact was replaced or forgotten, so whether to forget it is no question any more."""
        if self.question is not None and self.question.fact == fact:
            self.question = self.unspoken = None

    def moved_on(self, before: OpenQuestion | None) -> None:
        """A turn ended. The question asked before it is no longer what a bare yes answers."""
        if before is not None and self.question is before:
            before.direct = False
            if self.unspoken is before:
                self.unspoken = None

    def cut_off(
        self,
        text: str = "",
        *,
        stop: bool = False,
        turn: bool = False,
        unclear: bool = False,
        answered: bool = False,
    ) -> Said | None:
        """Someone spoke, or the conversation ended, before Pebbo had finished thinking and speaking.

        ``text`` is what they said, if it is known, ``stop`` whether it holds a stop word and ``turn``
        whether it is all of their turn. It then takes the place of its pieces. ``unclear`` words are
        noted without their text. If the last turn is ``answered``, only an older request is still open,
        and what Pebbo asked since can be answered. Returns the entry, so that who said it can be
        filled in.
        """
        self.cuts += 1
        if not answered:
            self.unheard()
        if turn:
            stop = stop or any(said.stop for said in self.since if said.text and not said.turn)
            self.since = [said for said in self.since if said.turn or not said.text]
        if not text and not stop and not unclear:
            return None
        said = Said(self.cuts, text, stop, turn=turn, unclear=unclear)
        self.since = [*self.since, said][-_KEPT:]
        return said

    def said_by(self, said: Said, speaker: int | None) -> None:
        """The voice of a turn was looked at. ``None`` if it is nobody's for sure."""
        said.speaker, said.placed = speaker, True
        self._placed.set()

    async def speakers_known(self, after: int, waited: float = 0.0) -> float:
        """Wait until it is known who said what came after this cut, but only for a moment. Returns how
        long that took in all, with what the same decision has ``waited`` before.

        A transcript is there before the voice is looked at. After the end nobody does that any more.
        """
        began = time.monotonic()
        try:
            while not self.ended and any(
                said.text and not said.placed and said.cut > after for said in self.since
            ):
                self._placed.clear()
                left = SPEAKER_SECONDS - waited - (time.monotonic() - began)
                await asyncio.wait_for(self._placed.wait(), max(0.0, left))
        except TimeoutError:
            pass
        return waited + time.monotonic() - began

    def spoke_of_something_else(self, *, asked: bool) -> None:
        """Pebbo says something else, which a bare yes may now be about.

        ``asked`` if its question was played before that. Then the question stays unanswered, also if
        what someone said into it is understood only now. One still to be played can be answered later.
        """
        if self.question is not None:
            self.question.direct = False
        if asked:
            self.unspoken = None

    def unheard(self, sentence: Sentence | None = None) -> None:
        """What Pebbo was about to say was never spoken. A bare yes does not answer its question.

        With ``sentence`` that was only what it had to say about this one.
        """
        if self.question is not None:
            if sentence is not None and self.question.asked_for is not sentence:
                return
            self.question.direct = False
        self.unspoken = None

    def end(self) -> None:
        """The conversation is over, and with it everything Pebbo asked in it."""
        self.cut_off()
        self.question, self.ended = None, True
        self._placed.set()

    def unsure_block(self, language: str = DEFAULT) -> str:
        """What the action agent learns in a turn that is nobody's for sure: that a question
        waits for a yes. Neither whose it is nor what the routine or the fact says."""
        question = self.waits()
        if question is None:
            return ""
        if question.kind == "forget":
            return within(_UNSURE_FORGET, language)
        doing = Phrase("löschen", "delete") if question.kind == "delete" else Phrase("speichern", "save")
        return within(_UNSURE_ROUTINE.fill(doing=doing), language)

    def decision_block(self, name: str, person_id: int | None, language: str = DEFAULT) -> str:
        """What the action agent needs to know while Pebbo waits for an answer."""
        question = self.open(person_id)
        if question is None:
            return ""
        if question.kind == "forget":
            asked = _ASKED_FORGET
        else:
            asked = _ASKED_DELETE if question.kind == "delete" else _ASKED_SAVE
        return within(asked.fill(name=name, text=question.text, routine=question.name), language)


def talk_of(context: ToolContext) -> RoutineTalk:
    """What this conversation waits for. Without a conversation nothing is kept."""
    return context.talk if isinstance(context.talk, RoutineTalk) else RoutineTalk()


async def agreed(
    context: ToolContext, action: str, *, others_may_speak: bool = False, to_forget: bool = False
) -> Consent | Literal["unsure", "cut off", "not heard"]:
    """The second look at the person's sentence. Without one, nothing counts as agreed.

    A sentence that only says no is never a yes, whatever the second look made of it (decision 192). With
    ``to_forget`` the action is to forget something, so "Don't remember that" is no such no.

    Even a clear yes does not count if nobody knows for sure who said it, or if someone spoke
    again while Pebbo was still thinking. Someone who is speaking right now is heard out first.
    Afterwards ``context.person`` is up to date, because
    their role may have changed since they were asked.

    With ``others_may_speak``, what someone else who is surely recognised says meanwhile leaves the yes
    alone (:meth:`pebbo.tools.registry.ToolContext.spoken_into`).
    """
    if context.consent is None or context.person is None:
        return "unclear"
    talk, person_id = talk_of(context), context.person.id
    cuts = talk.cuts
    consent = await context.consent(within(action, context.language))
    if consent == "given" and declines(context.utterance, to_forget=to_forget):
        consent = "refused" if declines_outright(context.utterance) else "unclear"
    if not context.stands() or (talk.cuts != cuts and not others_may_speak):
        return "cut off"
    if consent != "given" and not others_may_speak:
        return consent
    halted = await (context.spoken_into() if others_may_speak else context.halted())
    if halted is not None:
        return "not heard" if halted.say else "cut off"
    if consent != "given":
        return consent
    person = context.store.person(person_id)
    if person is None:
        return "cut off"
    turn = context.turn if others_may_speak else None
    if context.state is None or not context.state.surely(person_id, turn):
        return "unsure"
    context.person = person
    return "given"
