"""What one conversation is saying about routines: the open question and the routine meant by "sie".

A yes is only worth something as the answer to a question. Pebbo keeps the question it asked in
the conversation it asked it in, one voice conversation or the chat of one phone, and in memory
only. So a "ja" on another phone, by another person, after a restart, ten minutes later or after
talking about something else saves nothing. In the last case Pebbo reads the routine again, and
also when it was cut off, because then nobody knows what was heard. In a voice conversation a
question counts only once it was played to its end, so one that was never heard is never answered.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Literal

# How long a question about a routine waits for its answer.
OPEN_SECONDS = 10 * 60


@dataclass
class OpenQuestion:
    """Pebbo asked whether to save a draft or to delete a routine."""

    kind: Literal["save", "delete"]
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

    def ask(self, question: OpenQuestion) -> None:
        self.question, self.last = question, question.uid
        if self.aloud:
            question.direct, self.unspoken = False, question

    def heard(self) -> None:
        """Pebbo has said everything it had to say. The question in it can now be answered."""
        if self.unspoken is not None and self.unspoken is self.question:
            self.unspoken.direct = True
        self.unspoken = None

    def moved_on(self, before: OpenQuestion | None) -> None:
        """A turn ended. The question asked before it is no longer what a bare yes answers."""
        if before is not None and self.question is before:
            before.direct = False
            if self.unspoken is before:
                self.unspoken = None

    def cut_off(self) -> None:
        """Someone spoke, or the conversation ended, before Pebbo had finished thinking and speaking."""
        self.cuts += 1
        self.unheard()

    def spoke_of_something_else(self, *, asked: bool) -> None:
        """Pebbo says something else, which a bare yes may now be about.

        ``asked`` if its question was played before that. Then the question stays unanswered, also if
        what someone said into it is understood only now. One still to be played can be answered later.
        """
        if self.question is not None:
            self.question.direct = False
        if asked:
            self.unspoken = None

    def unheard(self) -> None:
        """What Pebbo was about to say was never spoken. A bare yes does not answer its question."""
        if self.question is not None:
            self.question.direct = False
        self.unspoken = None

    def end(self) -> None:
        """The conversation is over, and with it everything Pebbo asked in it."""
        self.cut_off()
        self.question, self.ended = None, True

    def unsure_block(self) -> str:
        """What the action agent learns in a turn that is nobody's for sure: that a question
        waits for a yes. Neither whose it is nor what the routine does."""
        question = self.question
        if question is None or not question.direct or time.time() - question.asked_at > OPEN_SECONDS:
            return ""
        doing = "löschen" if question.kind == "delete" else "speichern"
        return (
            f"Pebbo hat gerade gefragt, ob es eine Routine {doing} soll. Stimmt der Gast zu, rufe "
            "confirm_routine auf, sonst nichts davon."
        )

    def decision_block(self, name: str, person_id: int | None) -> str:
        """What the action agent needs to know while Pebbo waits for an answer."""
        question = self.open(person_id)
        if question is None:
            return ""
        if question.kind == "delete":
            return (
                f"Pebbo hat gefragt, ob es die Routine «{question.name}» löschen soll. Stimmt {name} zu, "
                "rufe confirm_routine auf, sonst nichts davon."
            )
        return "\n".join(
            [
                "Pebbo hat den Entwurf einer Routine vorgelesen und gefragt, ob es sie speichern soll. "
                f"Sie ist noch nicht gespeichert: {question.text}",
                f"- Stimmt {name} ohne Änderung zu: confirm_routine.",
                f"- Will {name} etwas daran ändern: teach_routine mit der Änderung.",
                f"- Will {name} sie nicht: discard_routine.",
                f"- Will {name} sie ausprobieren: test_routine.",
                f"- Fragt {name} nur etwas dazu oder spricht von etwas anderem: nichts davon. Geräte aus "
                "dem Entwurf schaltest du jetzt nicht.",
            ]
        )
