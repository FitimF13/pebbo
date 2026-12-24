"""Telling a corrected fact from a repeated one (decision 148).

Two facts can be as alike as a repetition and still say something else: "Hat am 12. Mai Geburtstag"
and "Hat am 13. Mai Geburtstag", or "Drinks coffee with sugar" and "Drinks coffee without sugar".
How alike the texts are cannot tell that, so this looks at what differs between them instead. It
knows no words of any language and asks no model:

- Texts with the same words and numbers in the same order are the same, however they are written.
- A different number is a different fact. Only numbers written in digits are seen.
- Different words are a different fact only when the old fact was named, and named so that it holds
  what the new fact changes. A changed name, a typing error and another wording look alike otherwise.

When it is not clear which stored fact a correction is about, none is replaced.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import NamedTuple

from pebbo.store import Memory

# A run of digits or a run of letters. "20mg" is a number and a word, like "20 mg".
_PART = re.compile(r"\d+|[^\W\d_]+")
# An apostrophe that groups thousands, as in "5'200".
_THOUSANDS = re.compile(r"(?<=\d)['’](?=\d{3}(?!\d))")


class Settled(NamedTuple):
    """What a new fact is to the stored facts it is as alike to as a repetition."""

    # It says what is already stored. Nothing is to be stored or changed.
    duplicate: bool
    # The stored fact it corrects. ``None`` for a fact of its own, which replaces nothing.
    corrected: Memory | None


def _parts(text: str) -> list[str]:
    """The words and numbers of a text in their order, without case, punctuation or leading zeros."""
    parts = _PART.findall(_THOUSANDS.sub("", text).casefold())
    return [str(int(part)) if part[0].isdecimal() else part for part in parts]


def _numbers(parts: list[str]) -> list[str]:
    return [part for part in parts if part[0].isdecimal()]


def _words(parts: list[str]) -> list[str]:
    return [part for part in parts if not part[0].isdecimal()]


def same_text(first: str, second: str) -> bool:
    """Whether two texts have the same words and numbers in the same order."""
    return _parts(first) == _parts(second)


def _names(old: list[str], stored: list[str], new: list[str]) -> bool:
    """Whether the words given for the old fact mean ``stored`` and not ``new``.

    They must hold everything that only the stored fact has and nothing that only the new one has:
    "coffee with sugar" names "Drinks coffee with sugar" against "Drinks coffee without sugar",
    "Drinks coffee" does not. Where the two differ in the order of their words alone, only the stored
    fact itself names it.
    """
    gone, added, given = Counter(stored) - Counter(new), Counter(new) - Counter(stored), Counter(old)
    if not gone and not added:
        return old == stored
    return not gone - given and not added & given


def settle(new: str, near: list[Memory], named: Memory | None = None, old: str = "") -> Settled:
    """Decide what ``new`` is to ``near``, the person's stored facts that are as alike as a repetition.

    ``old`` is what the agent gave as the fact that no longer holds, and ``named`` the stored fact
    these words fit best, if it is one alone.
    """
    fact = _parts(new)
    stored = [(memory, _parts(memory.text)) for memory in near]
    if any(parts == fact for _, parts in stored):
        return Settled(True, None)
    if any(memory == named and _names(_parts(old), parts, fact) for memory, parts in stored):
        return Settled(False, named)
    numbers, words = _numbers(fact), _words(fact)
    moved = [memory for memory, parts in stored if _words(parts) == words and _numbers(parts) != numbers]
    if len(moved) == 1:
        return Settled(False, moved[0])
    # Other words without a name for the old fact: taken for a repetition, as before.
    return Settled(any(_numbers(parts) == numbers for _, parts in stored), None)
