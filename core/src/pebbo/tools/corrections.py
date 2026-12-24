"""Telling a corrected fact from a repeated one (decision 148).

Two facts can be as alike as a repetition and still say something else: "Hat am 12. Mai Geburtstag"
and "Hat am 13. Mai Geburtstag", or "Drinks coffee with sugar" and "Drinks coffee without sugar".
How alike the texts are cannot tell that, so this looks at what differs between them instead. It
knows no words of any language and asks no model:

- Texts with the same words, numbers and signs in the same order are the same, however they are
  written.
- A different number is a different fact. Only numbers written in digits are seen. Their sign and
  what stands between their digits belong to them: "1.05" is not "1.5", "1/2" not "1,2", "-5" not "5".
- Different words or signs are a different fact only when the old fact was named, and named so that
  it holds what the new fact changes. A changed name, a typing error and another wording look alike
  otherwise.

When it is not clear which stored fact a correction is about, none is replaced. A number in a
writing that may or may not mean the same ("12.05." and "12.5.", "1.000" and "1000") counts as
different, so the newer text is kept rather than dropped.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import NamedTuple

from pebbo.store import Memory

# A number with what belongs to it, a run of letters, or any other single sign. A minus or plus is
# part of a number only at its start, not after a word or another number ("A-5", "Montag-5").
# "20mg" is a number and a word, like "20 mg".
_PART = re.compile(
    r"(?P<number>(?:(?<!\w)[+\-−])?\d+(?:[.,:/'’\-–−]\d+)*)|(?P<word>[^\W\d_]+)|(?P<sign>[^\w\s])"
)
_DIGITS = re.compile(r"(\d+)")
# Punctuation of a sentence. With dashes, brackets and quotation marks it is only writing.
_SENTENCE = frozenset(".,;:!?…'\"`´·¿¡")
_WRITING = frozenset({"Pd", "Ps", "Pe", "Pi", "Pf"})

# A word, a number or a sign of a text, and whether it is a number.
Part = tuple[bool, str]


class Settled(NamedTuple):
    """What a new fact is to the stored facts it is as alike to as a repetition."""

    # It says what is already stored. Nothing is to be stored or changed.
    duplicate: bool
    # The stored fact it corrects. ``None`` for a fact of its own, which replaces nothing.
    corrected: Memory | None


def _number(text: str) -> str:
    """A number as it is compared: only what cannot change its value is written one way.

    Zeros before the whole number go, those after a separator stay ("07:30" is "7:30", "1.05" is not
    "1.5"). A comma is a point, a colon before two digits too ("7:30" and "7.30" Uhr), and an
    apostrophe before three digits groups thousands. Nothing is converted, so a long number costs no
    more than reading it.
    """
    sign = "-" if text[0] in "-−" else "+" if text[0] == "+" else ""
    whole, *rest = _DIGITS.split(text.lstrip("+-−"))[1:]
    written = [sign, whole.lstrip("0") or "0"]
    for separator, digits in zip(rest[0::2], rest[1::2], strict=False):
        if separator in "'’":
            separator = "" if len(digits) == 3 else "'"
        elif separator == "," or (separator == ":" and len(digits) == 2):
            separator = "."
        elif separator in "–−":
            separator = "-"
        written += [separator, digits]
    return "".join(written)


def _parts(text: str) -> list[Part]:
    """The words, numbers and signs of a text in their order, without case and punctuation."""
    parts: list[Part] = []
    for match in _PART.finditer(text.casefold()):
        found = match.group()
        if match.lastgroup == "number":
            parts.append((True, _number(found)))
        elif match.lastgroup == "word":
            parts.append((False, found))
        elif found not in _SENTENCE and unicodedata.category(found) not in _WRITING:
            # "%", "+", "<" or "€" say something. They count like words.
            parts.append((False, found))
    return parts


def _numbers(parts: list[Part]) -> list[Part]:
    return [part for part in parts if part[0]]


def _words(parts: list[Part]) -> list[Part]:
    return [part for part in parts if not part[0]]


def same_text(first: str, second: str) -> bool:
    """Whether two texts have the same words, numbers and signs in the same order."""
    return _parts(first) == _parts(second)


def _names(old: list[Part], stored: list[Part], new: list[Part]) -> bool:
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


def settle(new: str, near: list[Memory], named: list[Memory] | None = None, old: str = "") -> Settled:
    """Decide what ``new`` is to ``near``, the person's stored facts that are as alike as a repetition.

    ``old`` is what the agent gave as the fact that no longer holds, and ``named`` the stored facts
    these words fit best: none, one, or several that fit equally well.
    """
    named = named or []
    target = _parts(named[0].text) if len(named) == 1 else None
    fact = _parts(new)
    # The same text stored twice is one fact. The newest stands for it.
    stored: list[tuple[Memory, list[Part]]] = []
    for memory in near:
        parts = _parts(memory.text)
        if all(parts != known for _, known in stored):
            stored.append((memory, parts))
    if any(parts == fact for _, parts in stored):
        return Settled(True, None)
    for memory, parts in stored:
        if parts == target and _names(_parts(old), parts, fact):
            return Settled(False, memory)
    numbers, words = _numbers(fact), _words(fact)
    moved = [
        (memory, parts) for memory, parts in stored if _words(parts) == words and _numbers(parts) != numbers
    ]
    # A reference that fits another fact, or two facts alike, leaves open what the number belongs to.
    if len(moved) == 1 and (not named or moved[0][1] == target):
        return Settled(False, moved[0][0])
    # Other words without a name for the old fact: taken for a repetition, as before.
    return Settled(any(_numbers(parts) == numbers for _, parts in stored), None)
