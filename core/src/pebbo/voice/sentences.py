"""The sentences of a conversation in the order they were said, with what was stored because of each.

The action agent decides about each sentence on its own, and a later decision may be in before an earlier
one. So "Vergiss das wieder" cannot go by what was stored last. It goes by what was said before it
(decision 111). Nothing here waits: if an earlier sentence is still open, the answer is that it is not
clear what is meant.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import count

from pebbo.store import Memory
from pebbo.voice.forgetting import Request, content_words, says_only_that, subject_words

# How many sentences of a conversation are kept. Whoever says "das" means something said just before.
_KEPT = 50
_ticks = count(1)
_PART_END = re.compile(r"(?<=[.!?])\s+")


@dataclass(eq=False)
class Sentence:
    """One sentence, whom it is from, and the memories it led to."""

    text: str = ""
    # The person it is surely from, ``None`` for a guest and for a voice that is nobody's for sure.
    person_id: int | None = None
    # A known person may have said it, but their voice was not surely recognised.
    unsure: bool = False
    # The sentences of the conversation it belongs to, oldest first.
    log: list[Sentence] = field(default_factory=list, repr=False)
    # The facts it stored, or named although Pebbo knew them. As they were then: the database gives the
    # number of a deleted memory away again.
    memories: list[Memory] = field(default_factory=list)
    began: int = field(default_factory=lambda: next(_ticks))
    # When it was clear what is stored because of it, ``None`` until then.
    settled: int | None = None
    # The decision failed or something it should store was not stored, so nobody knows what is missing.
    failed: bool = False
    # Its conversation is over.
    over: bool = False
    # The person's quotes when that conversation ended, if it was still open then. What is decided
    # about it later leaves the quotes of the next conversations alone.
    quotes: list[Memory] | None = None

    def settle(self, *, failed: bool = False) -> None:
        """Nothing more is stored because of this sentence."""
        if self.settled is None:
            self.settled, self.failed = next(_ticks), failed

    def note(self, memory: Memory) -> None:
        self.memories.append(memory)
        if not any(sentence is self for sentence in self.log):
            self.log.append(self)  # A tool that was called without a conversation turn.

    def _before(self) -> list[Sentence]:
        return [sentence for sentence in self.log if sentence.began < self.began]

    def last_memory(self, person_id: int) -> tuple[Memory | None, bool]:
        """What the person had Pebbo remember last before this sentence, and whether that is certain.

        It is not if an earlier sentence is still open or failed, or if someone else spoke since.
        """
        for sentence in reversed(self._before()):
            if sentence.over and sentence.person_id != person_id:
                continue
            if (
                sentence.over
                or sentence.person_id != person_id
                or sentence.settled is None
                or sentence.failed
            ):
                return None, False
            if sentence.memories:
                return sentence.memories[-1], True
        return None, True

    def right_after_storing(self) -> bool:
        """Whether nothing else was said since the words that had Pebbo store the last memory.

        Not even "Okay": it may answer something Pebbo offered meanwhile, and "das" is that then. A turn can
        go on after the fact as well ("Ich mag Kaffee. Wie wird das Wetter?"), so its last part has to say
        nothing that the memory does not. "Merk dir das bitte" says nothing of its own.
        """
        before = self._before()
        if not before or not before[-1].memories:
            return False
        *earlier, last = _PART_END.split(before[-1].text.strip())
        fact = content_words(before[-1].memories[-1].text)
        return not earlier or (
            not last.endswith("?") and (says_only_that(last) or subject_words(last) <= fact)
        )

    def may_mean_newer(self, person_id: int, target: Memory, request: Request) -> bool:
        """Whether this sentence may be about something that the action agent could not see yet.

        Only asked if the sentence itself leads to ``target``. The agent chooses from the facts stored
        when it was asked. If an earlier sentence was still open then, that one may store what is meant,
        and ``target`` is only the closest older fact. A sentence that failed stores nothing any more,
        so it does not stand in the way of a fact that is named, unless its words fit better.
        """
        before = self._before()
        for sentence in before:
            if sentence.person_id != person_id and not sentence.unsure:
                continue
            stored = sentence.memories
            seen = sentence.settled is not None and sentence.settled < self.began
            if target in stored:
                continue
            if sentence.settled is not None and (seen or not stored):
                if sentence.failed and self._lost_fits_better(sentence, person_id, target, request):
                    return True
                continue
            named = [sentence.text, *(memory.text for memory in stored)]
            if not request.covers(target.text) or any(request.covers(text) for text in named):
                return True
        return False

    def _lost_fits_better(self, failed: Sentence, person_id: int, target: Memory, request: Request) -> bool:
        """Whether this sentence may name what ``failed`` could not store rather than ``target``.

        Until something else was stored for the person.
        """
        return request.names_rather(failed.text, target.text) and not any(
            later.memories
            for later in self._before()
            if later.began > failed.began and later.person_id == person_id
        )


def begin(log: list[Sentence], text: str, person_id: int | None, *, unsure: bool = False) -> Sentence:
    """Add a sentence to the conversation, in the order they are said."""
    sentence = Sentence(text, person_id, unsure, log)
    log.append(sentence)
    del log[:-_KEPT]
    return sentence


def carried_over(log: list[Sentence]) -> list[Sentence]:
    """The log for the next conversation: what is still open, so it is not overlooked. Only once."""
    still_open = [sentence for sentence in log if sentence.settled is None and not sentence.over]
    for sentence in log:
        sentence.over = True
    return still_open
