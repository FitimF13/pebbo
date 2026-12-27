"""Tools Pebbo can use, each with the permission it needs.

Pebbo has no list of command words. After each sentence the action agent (see
``pebbo.voice.actions``) reads the conversation and picks tools from this registry by their
name, description and parameters. Adding a capability means registering a tool, never
teaching new phrases. The registry, not the model, checks who may use a tool.

Every tool returns a :class:`ToolResult`. Its ``say`` is a short factual sentence spoken
after Pebbo's answer, so Pebbo never has to claim an action itself.

Tools that act on the home or cancel an appointment set ``consent``: before one runs in a
conversation, the person's sentence is read a second time to check that they want exactly this
now. A question about a lamp is no wish to switch it, whatever the action agent picked. If in
doubt, nothing happens.
Such a tool is also not started once the person has spoken again or the conversation has ended
since their sentence. If someone is speaking when it is about to start, Pebbo first waits for what
they say and then checks everything again. What was already sent to a device stays done.

Whatever the models make of it, a sentence that only says no starts nothing (``pebbo.voice.refusals``).

Setting a reminder, remembering and forgetting are ``revocable`` instead: what was said since the
sentence is read, and only words that take the request back stop them (decision 176).

The registry is where a call is carried out, so the checks sit here: it reads the person again,
checks the tool's permission and asks its :class:`Guard` whether the call needs an approval
first (see ``pebbo.approvals``). Voice, text chat and routines all run their tools through it.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from itertools import chain, count
from typing import TYPE_CHECKING, Any, Literal, Protocol

from loguru import logger

from pebbo.languages import DEFAULT, Phrase, in_language, within
from pebbo.store import Person, Store
from pebbo.voice.refusals import declines
from pebbo.voice.sentences import Sentence

if TYPE_CHECKING:
    from pebbo.calendars.storage import CalendarView
    from pebbo.lists import EntryView
    from pebbo.routines.storage import Routine
    from pebbo.routines.talk import Said
    from pebbo.store import Memory, PendingReminders
    from pebbo.voice.session import SpokenTurn

# everyone: also guests. household: recognised household members. owner: only the owner.
Permission = Literal["everyone", "household", "owner"]

# The same for every voice Pebbo does not recognise, whether it has introduced itself or not. What became
# of that is for the control centre to say, because it would tell a stranger who has a profile.
GUEST_UNKNOWN = Phrase(
    "Dafür muss ich deine Stimme erkennen. Hast du dich schon vorgestellt, steht im Kontrollzentrum, wie es "
    "weitergeht. Sonst sag mir zuerst, wie du heisst.",
    "I need to recognise your voice for that. If you have already introduced yourself, the control centre "
    "shows what happens next. Otherwise tell me your name first.",
)
OWNER_ONLY = Phrase("Das darf bei mir nur der Besitzer.", "Only the owner may do that here.")
TOOL_CHANGED = Phrase(
    "Das hat sich gerade geändert. Sag es bitte noch einmal.", "That has just changed. Please say it again."
)
VOICE_UNSURE = Phrase(
    "Ich war mir gerade nicht sicher, wer das gesagt hat. Sag es mir bitte noch einmal in einem ganzen Satz.",
    "I wasn't sure just now who said that. Please tell me again in a whole sentence.",
)
NOT_WANTED = Phrase(
    "Getan habe ich nichts, weil ich nicht sicher war, ob du das jetzt möchtest.",
    "I did nothing, because I wasn't sure whether you want that now.",
)
NOT_CHECKED = Phrase(
    "Getan habe ich nichts, weil ich gerade nicht prüfen konnte, ob du das möchtest. Versuch es bitte noch "
    "einmal.",
    "I did nothing, because I couldn't check just now whether you want that. Please try again.",
)
NOT_HEARD = Phrase(
    "Getan habe ich nichts, weil ich dich gerade nicht verstanden habe. Sag es mir bitte noch einmal.",
    "I did nothing, because I didn't understand you just now. Please tell me again.",
)
NOT_DONE = Phrase("Das hat leider nicht geklappt.", "Sorry, that didn't work.")
ONLY_IN_CONTROL_CENTRE = Phrase("Das geht nur im Kontrollzentrum.", "That only works in the control centre.")
_CANNOT_YET = Phrase("Das kann ich noch nicht: {name}.", "I can't do that yet: {name}.")
_UNKNOWN = Phrase("unbekannt", "unknown")
_DETAIL_MISSING = Phrase(
    "Dafür fehlt mir noch eine Angabe: {missing}.", "I still need a detail for that: {missing}."
)
_USE_TOOL = Phrase("das Werkzeug «{what}» benutzen{details}", "use the tool «{what}»{details}")
# The outcome of a tool that was not started because the person spoke again or left.
CUT_OFF = "cut off"
# The outcome of a tool that was not started because whoever asked lost the right to.
REVOKED = "revoked"
# How often a call may start over because someone began to speak while it was being checked.
_ATTEMPTS = 3
# Numbers the moments at which a sentence was taken up or a fact was changed, in the order they
# happened.
_MOMENTS = count(1)

# What a person's sentence means for something Pebbo is about to do. Only "given" lets it happen.
# question: they want to know something. change: they want it differently. refused: they do not
# want it. unclear: anything else. failed: the model gave no usable answer, which says nothing about
# the person.
Consent = Literal["given", "question", "change", "refused", "unclear", "failed"]
# Reads the person's last sentence again for an action, described in its language. Never raises.
ConsentCheck = Callable[[str], Awaitable[Consent]]
# The same for what the person said after that sentence, which comes second.
SecondThoughts = Callable[[str, str], Awaitable[Consent]]


class Listening(Protocol):
    """Whether someone said something Pebbo has not understood yet (``pebbo.voice.floor.Floor``)."""

    @property
    def open(self) -> bool: ...

    @property
    def lost(self) -> int:
        """How often speech was never understood so far."""

    async def understood(self, since: int | None = None) -> bool:
        """Wait for it. False if that took too long, or if speech was lost after ``since``.
        Returns at once when there is nothing."""


@dataclass(frozen=True)
class MemoryChange:
    """What a memory tool stored or removed in a conversation, and for which sentence.

    The decisions on two sentences run side by side. A fact from the first may only be stored
    after the decision on the second was begun, which then finds facts it was not shown. This
    record tells the conversation's own changes from everything else that can happen meanwhile.
    """

    # When it happened, and when the sentence that asked for it was taken up (see ``_MOMENTS``).
    at: int
    asked: int
    # The voice it was done for. The number alone may be another person's by now.
    person_id: int
    epoch: int
    stored: Memory | None = None
    removed: Memory | None = None
    # Whether the call gave the text of an old fact and ``removed`` went for that: the fact itself,
    # or what the conversation had put in its place. Otherwise Pebbo chose it by how alike it is.
    named: bool = False


@dataclass
class ToolContext:
    """Who a tool runs for, and the conversation it runs in."""

    store: Store
    person: Person | None
    # The conversation state (pebbo.voice.session.ConversationState), if any.
    state: Any = None
    # Set in a conversation. A routine runs without it: the person agreed when they saved it.
    consent: ConsentCheck | None = None
    # Set in a conversation as well: reads what was said since for a tool that is ``revocable``.
    second_thoughts: SecondThoughts | None = None
    # What was said since the sentence and does not take back the call that runs now, and whether
    # Pebbo stopped waiting for words it never understood.
    settled_words: str = field(default="", repr=False)
    words_given_up: bool = False
    # Pebbo assumes a known person is speaking, but did not surely hear their voice in this
    # turn. ``person`` is then ``None``: nothing is done for them or read about them.
    unsure: bool = False
    # Asked right before a tool runs, see :meth:`stands`. ``False`` once whoever asked lost the
    # right to, for example a phone or body that was unpaired, a body's connection that a newer one
    # replaced, or a person who was removed or whose voice was deleted, while the model decided.
    # Then nothing runs.
    allowed: Callable[[], bool] | None = None
    # Whether someone is speaking right now, in a voice conversation.
    floor: Listening | None = None
    # Pebbo waited for someone's words, and the devices may have changed meanwhile. The approvals
    # then read them once instead of relying on a recent reading, and clear this.
    look_again: bool = False
    # Set while a tool runs, by the registry or by the approvals for a call that was approved:
    # whether the call may still be sent, checked as right before the run and without waiting. For
    # a tool that takes a moment before it sends. A result it returns is handed back as it is.
    still_stands: Callable[[], ToolResult | None] | None = None
    # Set by the guard when it lets a call run: why it would not any more, or ``None`` if it still
    # would, judged by ``devices``. Waits for nothing. A call it refuses is logged each time, so ask
    # no further once it gave a reason.
    still_free: Callable[[], ToolResult | None] | None = None
    # The devices the approvals judge the call by. They set them. A tool that reads the devices again
    # before it sends replaces them, and the checks above then judge by the new ones.
    devices: list[dict[str, str]] | None = None
    # Set by the guard while a device action still waits for its reading: the connection that will send
    # it reads the devices and hands them over, or ``None`` if that failed. A result stops the call.
    # The function clears this field first, so anything else than ``None`` here means "not read yet".
    check_devices: Callable[[list[dict[str, str]] | None], ToolResult | None] | None = None
    # Where the call comes from: "voice", "phone:<id>" or "routine:<id>". Only the code that
    # carries the call out sets it, never a model or a client. It names the channel in approvals
    # and their log. For a routine it also says which routine's approval the call may rest on,
    # which the approvals service then checks step by step against what the owner approved.
    origin: str = ""
    # Who asked for the call when that is not the person whose permissions it uses, for example
    # the person who taught a routine that runs with the owner's approval.
    requester: Person | None = None
    # Whether a routine was started by the clock alone. Only the scheduler sets it. Without it, for
    # example after somebody was heard arriving, no approval of a routine covers its calls.
    by_clock: bool = False
    # The version of the routine that runs. Its number alone could be another routine's by now.
    routine_version: str = ""
    # For a step that reached a protected device when the owner reviewed it: the call must still match.
    reviewed_step: str = ""
    # For a routine: the recognised voices that let it run, see ``pebbo.approvals.storage.Voices``.
    # What it asks an approval for ends with them.
    voices: list[dict[int, int]] = field(default_factory=list)
    # The hash of the token of the phone or body the call comes from, if it comes from one. An
    # approval asked for through it is void once that pairing ends.
    pairing: str = ""
    # Only for selecting an appointment. Never sent to a model or stored in the conversation.
    calendar: CalendarView | None = field(default=None, repr=False, kw_only=True)
    # The same for selecting a reminder.
    reminders: PendingReminders | None = field(default=None, repr=False, kw_only=True)
    # And for selecting an entry of the person's lists.
    entries: EntryView | None = field(default=None, repr=False, kw_only=True)
    # The sentence the tool was chosen for, and its turn (pebbo.voice.session.SpokenTurn) in a spoken
    # conversation. Like ``talk`` they are kept from the start of the turn: deciding takes a moment, and
    # by then someone else may have spoken or the conversation may be over. Tools never read the last
    # sentence from ``state``.
    utterance: str = field(default=None)  # type: ignore[assignment]
    # What Pebbo said just before this turn, from this speaker's own conversation.
    previous_reply: str = field(default="", kw_only=True)
    turn: SpokenTurn | None = None
    # Its place among the sentences of the conversation, with what was stored because of each
    # (pebbo.voice.sentences.Sentence).
    sentence: Sentence = field(default=None)  # type: ignore[assignment]
    # What the conversation is saying about routines (pebbo.routines.talk). Kept from the start of the
    # turn: it may end while a tool still runs, and its question must not reach the next conversation.
    talk: Any = field(init=False)
    # How often Pebbo had been cut off in this conversation when the turn began (``talk.cuts``).
    # Left out, it is taken when the context is made.
    cuts: int | None = None
    # How often speech had never been understood when the turn began (``floor.lost``), likewise.
    lost: int | None = None
    # For a timer that is stopped by a stop word: the number of the newest timer that ran when the
    # word was heard (``LocalTimers.newest``). A timer started since is not meant. Only the
    # conversation sets it, never a model or a client.
    timers_until: int | None = None
    # The fingerprint of the unknown voice that spoke this turn, if it was surely a single one. Kept
    # from the start of the turn, because someone else may speak while a tool is decided on.
    voice: Any = field(init=False, default=None)
    people_revision: int | None = field(init=False, default=None)
    voice_epoch: int | None = field(init=False)
    # The language of Pebbo's own sentences: that of the conversation, or of the core without one.
    language: str = field(init=False, default="de")
    # What a correction or "forget the last one" referred to before the model started thinking.
    # Read in the same moment the context is made, with nothing waited for in between.
    facts_at_decision: list[Memory] | None = field(init=False, default=None, repr=False)
    # The last fact stored before the sentence, as it read when the person asked. It may have been
    # edited in the control centre since it was stored.
    last_created: Memory | None = field(init=False, default=None, repr=False)
    # The texts of the facts this decision remembers. Whoever runs all its calls sets them before the
    # first one, so no call replaces what a later one remembers, unless it names it. ``remember``
    # adds its own.
    remembers: list[str] = field(init=False, default_factory=list, repr=False)
    # How many seconds this decision has waited so far to learn who spoke, for all its calls together.
    waited: float = field(init=False, default=0.0)
    # Whether the rest of the turn was given up, see :meth:`not_heard`.
    turn_given_up: bool = field(init=False, default=False)
    # The question the sentence can answer, as it was when the sentence was taken up. Someone else who
    # speaks since then does not change that.
    answers: Any = field(init=False, default=None, repr=False)
    _conversation: int = field(init=False)
    # When the sentence was taken up (see ``_MOMENTS``).
    _taken_up: int = field(init=False)
    # What the memory tools did in the conversation of the sentence, oldest first.
    _changes: list[MemoryChange] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._taken_up = next(_MOMENTS)
        if self.lost is None and self.floor is not None:
            self.lost = self.floor.lost
        self.talk = getattr(self.state, "routines", None)
        self.language = getattr(self.state, "language", self.store.language)
        if self.utterance is None:
            self.utterance = str(getattr(self.state, "last_utterance", "") or "")
        if self.turn is None:
            self.turn = self._newest_turn()
        # From this very turn: by now someone else may have spoken.
        if self.turn is not None:
            self.voice, self.people_revision = self.turn.introduction()
        # Refreshing the role must never refresh the voice that authorised a request.
        self.voice_epoch = self.person.voice_epoch if self.origin == "voice" and self.person else None
        self._conversation = getattr(self.state, "conversation", 0)
        if self.sentence is None:
            # Called without a turn of a conversation, so there is nothing to decide any more.
            log = getattr(self.state, "sentences", None)
            person_id = self.person.id if self.person is not None else None
            self.sentence = Sentence(self.utterance, person_id, self.unsure, [] if log is None else log)
            self.sentence.settle()
        # The list of this conversation. The next one gets its own (ConversationState.reset).
        changes = getattr(self.state, "memory_changes", None)
        self._changes = [] if changes is None else changes
        if self.person is not None:
            last, _certain = self.sentence.last_memory(self.person.id)
            current = self.store.memory_by_id(last.id) if last is not None else None
            if last is not None and current is not None and last.same_entry(current):
                self.last_created = current
        if self.cuts is None:
            self.cuts = self._cuts_now()
        self.answers = self.talk.waits() if self.talk is not None else None

    def same_conversation(self) -> bool:
        """Whether the conversation the tool was asked for in still goes on. What the state
        holds belongs to the next one otherwise."""
        return self.state is not None and getattr(self.state, "conversation", 0) == self._conversation

    def _newest_turn(self) -> SpokenTurn | None:
        turns = getattr(self.state, "turns", None)
        return turns[-1] if turns else None

    def same_turn(self) -> bool:
        """Whether nobody has said anything new since the tool was asked for."""
        return (
            self.same_conversation()
            and self._newest_turn() is self.turn
            and self.state.newest_speech == self.state.turn_speech
        )

    def note_change(
        self,
        *,
        stored: Memory | None = None,
        removed: Sequence[Memory] = (),
        named: bool = False,
    ) -> None:
        """A memory tool just changed the speaker's facts for this sentence.

        ``removed`` is every entry that went, for ``stored`` or because it was to be forgotten. For
        ``named`` see :class:`MemoryChange`.
        """
        if self.person is None:
            return
        if stored is not None:
            self.sentence.note(stored)
        entries: list[Memory | None] = [*removed] or [None]
        for old in entries:
            change = MemoryChange(
                next(_MOMENTS), self._taken_up, self.person.id, self.person.voice_epoch, stored, old, named
            )
            self._changes.append(change)
            if old is not None and self.talk is not None:
                self.talk.no_longer_known(old)

    def _own_changes(self) -> list[MemoryChange]:
        """What the memory tools did since this sentence was taken up that it may build on.

        Only what was done for the same voice in the same conversation, for this sentence or for
        one taken up before it. A fact stored for a later sentence, by anyone else or in the
        control centre is not what this sentence was about. A decision that outlasts its
        conversation still goes by that conversation, never by the next one.
        """
        return [
            change
            for change in self._changes
            if self._taken_up < change.at and change.asked <= self._taken_up and self._same_voice(change)
        ]

    def replaced(self) -> tuple[list[Memory], list[Memory]]:
        """The speaker's facts that this conversation put another one in the place of: those that this
        very decision replaced, and those of the sentences before it."""
        here: list[Memory] = []
        before: list[Memory] = []
        for change in self._changes:
            if change.stored is None or change.removed is None or not self._same_voice(change):
                continue
            if change.asked == self._taken_up:
                here.append(change.removed)
            elif change.asked < self._taken_up:
                before.append(change.removed)
        return here, before

    def guessed(self) -> list[Memory]:
        """The speaker's facts that this conversation or one of the last ones replaced although nobody
        named them."""
        earlier: list[list[MemoryChange]] = getattr(self.state, "earlier_changes", [])
        return [
            change.removed
            for change in chain(*earlier, self._changes)
            if change.removed is not None
            and change.stored is not None
            and not change.named
            and self._same_voice(change)
        ]

    def _same_voice(self, change: MemoryChange) -> bool:
        person = self.person
        return person is not None and (change.person_id, change.epoch) == (person.id, person.voice_epoch)

    def facts_in_view(self) -> tuple[list[Memory], list[Memory]] | None:
        """The facts this decision may take for known, newest first, and those the conversation
        itself removed since. ``None`` without a decision, such as in a routine.

        The first are what the model was shown, followed up by :meth:`_own_changes`. Whatever
        else differs from what is stored now was changed by someone else.
        """
        if self.facts_at_decision is None:
            return None
        known, gone = list(self.facts_at_decision), []
        for change in self._own_changes():
            if change.removed is not None:
                known = [memory for memory in known if memory != change.removed]
                gone.append(change.removed)
            if change.stored is not None and change.stored not in known:
                known.insert(0, change.stored)
        return known, gone

    def succession(self, removed: Memory) -> list[MemoryChange]:
        """What the conversation did with a fact it removed, step by step: each change removed what
        the one before had stored. The last ``stored`` is what stands in its place now, or ``None``
        if the conversation forgot it without storing another fact for it."""
        steps: list[MemoryChange] = []
        current: Memory | None = removed
        for change in self._own_changes():
            if current is not None and change.removed == current:
                steps.append(change)
                current = change.stored
        return steps

    def last_stored(self) -> tuple[Memory | None, bool]:
        """The fact "the last one" means, and whether that is certain: the last one the speaker had
        Pebbo store before this sentence, in the order things were said (pebbo.voice.sentences).

        It is not certain while a sentence before it is still being decided on. An older fact is
        never meant then.
        """
        if self.person is None:
            return None, True
        last, certain = self.sentence.last_memory(self.person.id)
        if last is not None and self.last_created is not None and last.same_entry(self.last_created):
            last = self.last_created
        return last, certain

    def stands(self) -> bool:
        """Whether whoever asked still may. Ask again after every wait, right before acting."""
        return self.allowed is None or self.allowed()

    def refresh_person(self) -> bool:
        """Read the current role before checking the right to act.

        Reading afterwards could pick up someone else who just got the same number.
        """
        person = self.store.person(self.person.id) if self.person is not None else None
        if not self.stands():
            return False
        self.person = person
        return True

    def _cuts_now(self) -> int:
        return int(getattr(self.talk, "cuts", 0))

    def cut_off(self) -> bool:
        """Whether someone spoke again, the conversation ended or the turn was given up since it began."""
        return self.turn_given_up or self._cuts_now() != self.cuts

    def said_since(self) -> tuple[list[Said], str]:
        """What the person said after the sentence while Pebbo was still busy with it, and its words.

        Also what may be theirs. What someone else surely said takes back nothing of theirs."""
        person_id = self.person.id if self.person is not None else None
        since: list[Said] = getattr(self.talk, "since", [])
        mine = [said for said in since if said.cut > (self.cuts or 0) and said.speaker in (None, person_id)]
        # Together, because "Moment ... doch nicht" can be two turns.
        return mine, " ".join(said.text for said in mine if said.text)

    def only_others_spoke(self) -> bool:
        """Whether nobody spoke since the sentence but other people who were surely recognised, and the
        conversation still goes on. A guest may be two voices at once, the person's among them, and a cut
        without words after it may have been anyone."""
        if not self.cut_off():
            return True
        if self.turn_given_up or getattr(self.talk, "ended", False):
            return False
        nobody = (None, 0, self.person.id if self.person is not None else None)
        said = [said for said in getattr(self.talk, "since", []) if said.cut > (self.cuts or 0)]
        return bool(said) and said[-1].cut == self._cuts_now() and all(s.speaker not in nobody for s in said)

    def words_are_new(self, *, careful: bool) -> bool:
        """Whether something was said, or is being said, that a revocable call was not checked for.

        ``careful`` if words that nobody understood count as well."""
        if self.floor is not None and self.floor.open and not self.words_given_up:
            return True
        if careful and self.floor is not None and self.floor.lost != self.lost:
            return True  # It may have been a no, whatever was understood after it.
        said, words = self.said_since()
        return words != self.settled_words or any(
            (s.stop and not s.text) or (careful and s.unclear) for s in said
        )

    def stopped(self) -> ToolResult | None:
        """The result if whoever asked lost the right to, or spoke again or left, else ``None``."""
        if not self.stands():
            return ToolResult(ok=False, outcome=REVOKED)
        return ToolResult(ok=False, outcome=CUT_OFF) if self.cut_off() else None

    def interrupted(self) -> ToolResult | None:
        """Why something the person agreed to must not be sent or saved at this very moment, or
        ``None``. Waits for nothing, so what was checked before still holds afterwards.

        :data:`LISTEN_FIRST` means that someone is speaking, who may be saying stop, or that what
        was said since the turn began was never understood. Whoever gets it does nothing and hands
        it back. The registry starts over once the words are understood, or gives the turn up.
        """
        if (stopped := self.stopped()) is not None:
            return stopped
        if self.floor is not None and (self.floor.open or self.floor.lost != self.lost):
            return LISTEN_FIRST
        return None

    async def halted(self) -> ToolResult | None:
        """Like :meth:`interrupted`, but hears out whoever is speaking first.

        Nobody knows whether they said stop before their words are understood. If they never are,
        nothing is done. Returns without waiting when nobody is speaking.
        """
        if self.floor is not None and self.stopped() is None:
            self.look_again = self.look_again or self.floor.open
            if not await self.floor.understood(self.lost):
                return self.stopped() or self.not_heard()
        stopped = self.interrupted()
        return self.not_heard() if stopped is LISTEN_FIRST else stopped

    async def spoken_into(self) -> ToolResult | None:
        """Like :meth:`halted`, for a yes that others cannot take back (decision 176): why it does not
        count any more, or ``None`` if :meth:`only_others_spoke`. Waits a moment to learn who it was."""
        for _attempt in range(_ATTEMPTS):
            understood = self.floor is None or await self.floor.understood(self.lost)
            if self.talk is not None:
                self.waited = await self.talk.speakers_known(self.cuts or 0, self.waited)
            if not self.stands() or not self.only_others_spoke():
                return ToolResult(ok=False, outcome=CUT_OFF)
            if not understood:
                break
            if self.floor is None or not (self.floor.open or self.floor.lost != self.lost):
                return None
        return self.not_heard()

    def not_heard(self) -> ToolResult:
        """Give the turn up: nothing else it wanted is started either. Other turns go on."""
        self.turn_given_up = True
        if self.talk is not None:
            self.talk.unheard(self.sentence)
        return ToolResult(NOT_HEARD, ok=False, outcome="not heard")


@dataclass
class ToolResult:
    """What a tool did. ``say`` is spoken to the person, an empty ``say`` stays quiet."""

    say: str = ""
    ok: bool = True
    # A short machine-readable outcome, for example "stored", "deleted" or "denied".
    outcome: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    # What later prompts hold in place of ``say``, if that names something only this tool may read out.
    kept_as: str = ""

    def within(self, language: str) -> ToolResult:
        """The same result with its sentence in ``language``. It stays itself if it has only one."""
        if not isinstance(self.say, Phrase) and not isinstance(self.kept_as, Phrase):
            return self
        return replace(self, say=within(self.say, language), kept_as=within(self.kept_as, language))


# Not done yet: someone began to speak in the last moment. Never leaves the registry.
LISTEN_FIRST = ToolResult(ok=False, outcome="listen first")


@dataclass(frozen=True)
class Preview:
    """What a call would do, worked out from the call itself and never from the model's words."""

    # A phrase. German ends in an infinitive, for example "Küchenlicht (Küche) einschalten", and
    # English begins with one: "turn on Küchenlicht (Küche)".
    text: str = ""
    # Why the call cannot work, as a sentence, for example because of an unknown device.
    problem: str = ""
    # Whether a routine with this call needs the owner, for example because it opens a lock.
    needs_owner: bool = False
    binding: str = ""


ToolRun = Callable[[ToolContext, dict[str, Any]], Awaitable[ToolResult]]
# Returns lines for Pebbo's per-turn context, for example the state of the lights.
ContextRun = Callable[[ToolContext], Awaitable[str]]


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    run: ToolRun
    permission: Permission = "household"
    # Where the tool comes from: "pebbo" or "mcp:<server>".
    source: str = "pebbo"
    # Whether the person's sentence is read a second time before the tool runs.
    consent: bool = False
    # Whether the person can take the request back until it takes effect, by saying so. Other words
    # do not stop it, unlike a tool with ``consent``. "careful" is for what cannot be undone: in
    # doubt nothing happens. "undoable" happens in doubt, because a dropped reminder nobody hears
    # about does more harm than one that can be cancelled.
    revocable: Literal["", "undoable", "careful"] = ""
    preview: Callable[[dict[str, Any]], Preview] | None = None
    # What the tool says to a voice that is nobody's for sure, in place of the general sentence.
    # It gets no person and must neither read nor change anything of one.
    unsure: Callable[[ToolContext], ToolResult] | None = None
    # Bind a selection before consent or the guard can wait. Retries keep that same choice. An
    # approval stores the words of a call and not the selection, so it cannot cover such a tool.
    prepare: Callable[[ToolContext], None] | None = None
    # What Pebbo says instead of asking for an approval, if a rule wants one for such a tool.
    not_approvable: str = ONLY_IN_CONTROL_CENTRE
    # Whether a "No, thanks" can be what the tool is for, such as dropping the draft of a routine. No
    # other tool runs for a sentence that only says no, even if the action agent chose it.
    takes_a_no: bool = False
    # The original sentence is part of the authority to act and cannot be replayed later.
    requires_turn: bool = False

    # For a routine, the exact remote operation behind the public name.
    binding: str = ""

    @property
    def can_defer(self) -> bool:
        return self.prepare is None and not self.requires_turn

    def schema(self, language: str = DEFAULT) -> dict[str, Any]:
        """The tool in the OpenAI function format that Ollama understands."""
        function = {"name": self.name, "description": self.description, "parameters": self.parameters}
        return {"type": "function", "function": in_language(function, language)}


def passive(arguments: dict[str, Any]) -> bool:
    """Whether the agent chose this action on its own rather than because the person asked."""
    return arguments.get("explicit") is False


@dataclass
class ContextSource:
    """Something a tool source adds to Pebbo's context before each answer, never for guests."""

    source: str
    run: ContextRun
    permission: Permission = "household"


class Guard(Protocol):
    """Decides right before a call runs whether it may run now (see ``pebbo.approvals``)."""

    async def check(self, tool: Tool, arguments: dict[str, Any], context: ToolContext) -> ToolResult | None:
        """``None`` lets the call run. A result is returned instead of running it."""

    async def approve_routine(self, shown: Routine, approver: Callable[[], Person | None]) -> Routine | None:
        """Activate the version of a routine the owner approves, together with what that covers.

        ``approver`` is asked last, when nothing is waited for any more: who approves, or ``None``
        if the yes no longer counts. Returns the active routine, or ``None`` if nothing changed.
        """


class ToolRegistry:
    """The tools available to the action agent."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self._contexts: dict[str, ContextSource] = {}
        self.guard: Guard | None = None
        # Set while Pebbo stops. An open conversation still ends in peace, but no tool begins any more.
        self.stopping = False

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def register_new(self, tool: Tool) -> bool:
        """Register an externally supplied tool only if its name is still free."""
        return self._tools.setdefault(tool.name, tool) is tool

    def unregister_source(self, source: str) -> None:
        self._tools = {name: tool for name, tool in self._tools.items() if tool.source != source}
        self._contexts.pop(source, None)

    def add_context(self, context: ContextSource) -> None:
        self._contexts[context.source] = context

    async def context(self, context: ToolContext) -> list[str]:
        """What the context sources add for this person. Guests get nothing. Never raises."""
        person = context.person
        if person is None:
            return []
        texts = []
        for source in list(self._contexts.values()):
            if source.permission == "owner" and person.role != "owner":
                continue
            try:
                text = await source.run(context)
            except Exception:
                logger.exception("Context from {} failed", source.source)
                continue
            if text:
                texts.append(text)
        return texts

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def selects(self, name: str) -> bool:
        """Whether the tool picks the entry it changes, such as the reminder to cancel."""
        tool = self.get(name)
        return tool is not None and tool.prepare is not None

    def tools(self) -> list[Tool]:
        return list(self._tools.values())

    def schemas(self, language: str = DEFAULT) -> list[dict[str, Any]]:
        return [tool.schema(language) for tool in self._tools.values()]

    def denial(self, tool: Tool, context: ToolContext) -> ToolResult | None:
        """Why the person may not use the tool, or ``None`` if they may."""
        person = context.person
        if tool.permission == "everyone":
            return None
        if person is None:
            if context.unsure:
                if tool.unsure is not None:
                    return tool.unsure(context)
                return ToolResult(VOICE_UNSURE, ok=False, outcome="denied")
            return ToolResult(GUEST_UNKNOWN, ok=False, outcome="denied")
        if tool.permission == "owner" and person.role != "owner":
            return ToolResult(OWNER_ONLY, ok=False, outcome="denied")
        return None

    def preview(self, name: str, arguments: dict[str, Any]) -> Preview:
        """What a call would do and whether it can work, as far as the tool can tell."""
        tool = self._tools.get(name)
        if tool is None:
            return Preview(problem=_CANNOT_YET.fill(name=name or _UNKNOWN))
        required = tool.parameters.get("required") or []
        missing = [str(key) for key in required if arguments.get(key) in (None, "", [], {})]
        if missing:
            return Preview(problem=_DETAIL_MISSING.fill(missing=", ".join(missing)))
        plan = tool.preview(arguments) if tool.preview is not None else Preview()
        return replace(plan, binding=tool.binding) if tool.binding else plan

    async def _without_consent(
        self, tool: Tool, arguments: dict[str, Any], context: ToolContext
    ) -> ToolResult | None:
        """The result of not running a tool because the person did not ask for it, else ``None``.

        The person also does not want it any more if they spoke again, said stop or left since.
        :meth:`_carry_out` checks that once more right before the tool runs.
        """
        if not tool.consent or context.consent is None:
            return None
        if (stopped := context.stopped()) is not None:
            return stopped
        consent = await context.consent(self._plan(tool, arguments, context))
        if (stopped := context.stopped()) is not None:
            return stopped
        if consent == "given":
            return None
        if consent == "failed":
            return ToolResult(NOT_CHECKED, ok=False, outcome="unchecked")
        # A question gets its answer from the conversation model, so there is nothing to add.
        return ToolResult("" if consent == "question" else NOT_WANTED, ok=False, outcome="unwanted")

    def _plan(self, tool: Tool, arguments: dict[str, Any], context: ToolContext) -> str:
        """The call in the language of the conversation, for the second look."""
        plan = self.preview(tool.name, arguments).text
        if plan:
            return within(plan, context.language)
        details = "".join(f", {key}: {value}" for key, value in arguments.items())
        what = within(tool.description, context.language).split(". ", 1)[0]
        return within(_USE_TOOL.fill(what=what, details=details), context.language)

    async def _taken_back(
        self, tool: Tool, arguments: dict[str, Any], context: ToolContext
    ) -> ToolResult | None:
        """The result of not running a revocable tool because the person took the request back since
        their sentence, else ``None`` (decision 176).

        Hears out whoever is speaking and waits a moment to learn who it was. The end of the
        conversation takes nothing back. Asks no model unless something was said. :meth:`_withdrawn`
        checks right before the tool runs that nothing was said after this.

        In doubt, a ``careful`` tool is not run and any other one is. ``unsure`` in the result says
        that the words may be someone else's, so the person has to hear that nothing was done.
        """
        if not tool.revocable or context.second_thoughts is None:
            return None
        careful = tool.revocable == "careful"
        if context.floor is not None and careful and not await context.floor.understood(context.lost):
            return context.not_heard()
        if context.floor is not None and not careful and not context.words_given_up:
            # What was lost before does not matter here, but whoever is speaking now may take it back.
            context.words_given_up = not await context.floor.understood()
        if context.talk is not None:
            context.waited = await context.talk.speakers_known(context.cuts or 0, context.waited)
        said, words = context.said_since()
        dropped = ToolResult(ok=False, outcome="unwanted" if passive(arguments) else CUT_OFF)
        if any(s.stop and not s.text for s in said):
            return dropped
        if careful and any(s.unclear for s in said):
            return context.not_heard()
        if any(s.text and s.speaker is None for s in said) and not passive(arguments):
            dropped.data["unsure"] = True
        if words != context.settled_words:
            meant = await context.second_thoughts(self._plan(tool, arguments, context), words)
            doubtful = meant == "failed" and (careful or any(s.stop for s in said))
            if doubtful:
                dropped.data["unchecked"] = True
            if meant in ("refused", "change") or doubtful or any(declines(s.text) for s in said if s.text):
                return dropped
        context.settled_words = words
        return None

    async def _carry_out(self, tool: Tool, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        """Ask the guard and run the tool, or :data:`LISTEN_FIRST` if someone began to speak before
        anything was sent. The guard judges the devices as they are now, so after waiting for
        what was said it is asked again.
        """
        # Last of all, so a request for approval is only made for what the person asked for.
        held = await self.guard.check(tool, arguments, context) if self.guard is not None else None
        if held is not None:
            return held
        # The checks took a moment.
        context.still_stands = lambda: self._withdrawn(tool, arguments, context)
        withdrawn = context.still_stands()
        return withdrawn if withdrawn is not None else await tool.run(context, arguments)

    def _withdrawn(self, tool: Tool, arguments: dict[str, Any], context: ToolContext) -> ToolResult | None:
        """Why a call that was checked may not be sent any more, or ``None``. Waits for nothing.

        What is sent must be what was checked, for who the person is now: a source may have
        registered the tool again, with another meaning.
        """
        if self.stopping:
            return ToolResult(NOT_DONE, ok=False, outcome="failed")
        if self._tools.get(tool.name) is not tool:
            return ToolResult(TOOL_CHANGED, ok=False, outcome="changed")
        if not context.refresh_person():
            return ToolResult(ok=False, outcome=REVOKED)
        denied = self.denial(tool, context)
        if denied is not None:
            return ToolResult(ok=False, outcome="denied") if passive(arguments) else denied
        if context.still_free is not None and (ended := context.still_free()) is not None:
            # A rule, the source's settings or a device changed, or the approval of the routine ended.
            return ended
        if tool.revocable and context.second_thoughts is not None:
            careful = tool.revocable == "careful"
            if context.words_are_new(careful=careful):
                return LISTEN_FIRST
        return context.interrupted() if tool.consent else None

    async def call(self, name: str, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        """Run a tool after checking that the context still stands, the permission, in a
        conversation the consent, and the guard. Never raises.

        A tool that needs consent is not started once the person spoke again, said stop or left.
        A call that is already on its way cannot be taken back. While Pebbo stops, none begins.

        What it says is in the language of the context. Every sentence of a tool passes here.
        """
        return (await self._call(name, arguments, context)).within(context.language)

    async def _call(self, name: str, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        tool = self._tools.get(name)
        if tool is None:
            return ToolResult(ok=False, outcome="unknown")
        if not context.refresh_person():
            return ToolResult(ok=False, outcome=REVOKED)
        denied = self.denial(tool, context)
        if denied is not None:
            # Something the agent chose on its own is not worth a refusal.
            return ToolResult(ok=False, outcome="denied") if passive(arguments) else denied
        if context.consent is not None and not tool.takes_a_no and declines(context.utterance):
            # Only what would have been asked about is worth a sentence.
            return ToolResult(NOT_WANTED if tool.consent else "", ok=False, outcome="unwanted")
        try:
            if tool.prepare is not None:
                tool.prepare(context)
            unwanted = await self._without_consent(tool, arguments, context)
            if unwanted is not None:
                return unwanted
            context.settled_words, context.words_given_up = "", False
            for _attempt in range(_ATTEMPTS):
                if (taken_back := await self._taken_back(tool, arguments, context)) is not None:
                    return taken_back
                if tool.consent and (halted := await context.halted()) is not None:
                    return halted
                if self.stopping:
                    return ToolResult(NOT_DONE, ok=False, outcome="failed")
                result = await self._carry_out(tool, arguments, context)
                if result is not LISTEN_FIRST:
                    return result
            return context.not_heard()
        except Exception as error:
            logger.exception("Tool {} failed", name)
            return ToolResult(NOT_DONE, ok=False, outcome="failed", data={"error": str(error)})


def speaker(context: ToolContext) -> Person:
    """The person a household tool runs for. The registry already refused guests."""
    if context.person is None:
        raise PermissionError("This tool needs a recognised person.")
    return context.person


def flag(arguments: dict[str, Any], key: str) -> bool:
    """A yes or no argument. Models sometimes send "true" as text."""
    value = arguments.get(key)
    return value is True or (isinstance(value, str) and value.strip().lower() in ("true", "ja", "yes", "1"))


def text_argument(arguments: dict[str, Any], key: str) -> str:
    """A text argument as a clean string. Models sometimes send numbers or lists."""
    value = arguments.get(key, "")
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return " ".join(str(item) for item in value).strip()
    return json.dumps(value, ensure_ascii=False) if value not in (None, "") else ""
