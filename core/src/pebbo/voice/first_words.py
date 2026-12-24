"""Start speaking an answer at its first clause instead of its first full sentence.

Speech is synthesised one sentence at a time, and a sentence is only complete once the
language model has written all of it. On the reference PC the model writes about twenty
tokens a second, so a long first sentence kept Pebbo silent for one to two seconds after the
model had started. The first clause of an answer ("Ich liebe es,") is therefore handed to
speech synthesis as soon as its comma, colon or dash is followed by the next word. The rest
of the sentence follows as usual, while the clause is already being spoken.

Only the first clause of an answer is split off, and only real words of the answer: nothing
is added, and nothing is spoken that the model did not write. The honesty filter still
judges the whole sentence (see ``pebbo.voice.honesty``).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from pipecat.utils.string import SENTENCE_ENDING_PUNCTUATION
from pipecat.utils.text.base_text_aggregator import Aggregation, TextType
from pipecat.utils.text.simple_text_aggregator import SimpleTextAggregator

# A clause ends at one of these, followed by a space and the next word.
_ATTACHED_MARKS = ",:"
_DASHES = "–—-"
# A shorter clause is too little to speak ahead: "Klar," would be followed by a pause.
_MIN_WORDS = 3
_MIN_CHARACTERS = 12
# A quotation or a note is never cut in two.
_UNSPLITTABLE = frozenset('"„“”«»()[]*')


def first_clause(text: str) -> str | None:
    """The first clause of ``text``, if ``text`` ends with the first letter of the word after it.

    ``text`` is what the model has written so far. The clause must be long enough to speak
    on its own and must not hold the end of a sentence, a quotation or a note.
    """
    if len(text) < 2 or not text[-1].isalnum():
        return None
    before = text[:-1]
    clause = before.rstrip()
    if clause == before or not clause:
        return None  # No space between the mark and the next word, as in "1,5".
    mark = clause[-1]
    if mark in _DASHES:
        if len(clause) < 2 or not clause[-2].isspace():
            return None  # A hyphen inside a word, not a dash between clauses.
    elif mark not in _ATTACHED_MARKS:
        return None
    words = clause[:-1].split()
    if len(words) < _MIN_WORDS or len(clause) < _MIN_CHARACTERS:
        return None
    if any(char in _UNSPLITTABLE or char in SENTENCE_ENDING_PUNCTUATION for char in clause):
        return None
    return clause.strip()


class FirstClauseAggregator(SimpleTextAggregator):
    """Pipecat's sentence aggregator, which also releases the first clause of each answer."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._first = True

    async def aggregate(self, text: str) -> AsyncIterator[Aggregation]:
        """Collect ``text`` and yield the first clause, then complete sentences."""
        if self._aggregation_type == TextType.TOKEN:
            async for aggregation in super().aggregate(text):
                yield aggregation
            return
        for char in text:
            self._text += char
            result = await self._check_sentence_with_lookahead(char)
            if result is None and self._first:
                clause = first_clause(self._text)
                if clause is not None:
                    result = Aggregation(text=clause, type=TextType.SENTENCE)
                    self._text = char
            if result is not None:
                self._first = False
                yield result

    async def flush(self) -> Aggregation | None:
        """The end of an answer: return what is left and start over."""
        remaining = await super().flush()
        self._first = True
        return remaining

    async def handle_interruption(self) -> None:
        await super().handle_interruption()
        self._first = True

    async def reset(self) -> None:
        await super().reset()
        self._first = True
