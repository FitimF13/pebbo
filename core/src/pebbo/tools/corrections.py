"""Telling a corrected fact from a repeated one (decision 148).

Two facts can be as alike as a repetition and still say something else: "Hat am 12. Mai Geburtstag"
and "Hat am 13. Mai Geburtstag", or "Drinks coffee with sugar" and "Drinks coffee without sugar".
How alike the texts are cannot tell that, so this looks at what differs between them instead. It
knows no words of any language and asks no model:

- Texts with the same words, numbers and signs in the same order are the same, however their
  sentences are written.
- A number is what is written: its digits with its sign and what stands between them. "1.05" is
  not "1.5", "1/2" not "1,2", "-5" not "5", "0815" not "815", "1,250" not "1.250" and "7:30" not
  "7.30". Whether two writings mean the same amount, time or date depends on the language and on
  what is counted, so it is never assumed. Only numbers written in digits are seen.
- A different number is a different fact.
- Different words or signs are a different fact only when the call says that something changed, by
  giving words for the old fact. A changed name, a typing error and another wording look alike
  otherwise.

A fact is replaced only when it is clear which one: the fact the call names, or the single fact that
differs in its numbers alone. Otherwise the new fact is stored beside the others and none is
touched. A changed value is never dropped as already known.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import NamedTuple

from pebbo.store import Memory

# A number with what belongs to it, a run of letters, or any other single sign. A minus, a dash or a
# plus is part of a number only at its start, not after a word or another number ("A-5", "5-7").
# "20mg" is a number and a word, like "20 mg".
_PART = re.compile(
    r"(?P<number>(?:(?<!\w)[+\-−–])?\d+(?:[.,:/'’\-–−]\d+)*)|(?P<word>[^\W\d_]+)|(?P<sign>[^\w\s])"
)
# Apostrophes that group thousands, as in "5'200" or "1'250'000". Nothing else is written that way.
_THOUSANDS = re.compile(r"\d{1,3}(?:['’]\d{3})+(?!['’\d])")
# Punctuation of a sentence. With dashes, brackets and quotation marks it is only writing.
_SENTENCE = frozenset(".,;:!?…'\"`´·¿¡")
_WRITING = frozenset({"Pd", "Ps", "Pe", "Pi", "Pf"})

# A word, a number or a sign of a text, and whether it is a number.
Part = tuple[bool, str]


class Settled(NamedTuple):
    """What a new fact is to the stored facts it is as alike to as a repetition."""

    # It is stored in these very words already. Nothing is to be stored.
    duplicate: bool
    # The stored fact that no longer holds and goes. ``None`` when no fact is replaced.
    corrected: Memory | None
    # Something changed, but not clearly one stored fact. The new fact is kept beside the others.
    unclear: bool = False


def _number(text: str) -> str:
    """A number as it is compared: as it is written.

    A minus is a minus whichever dash stands for it, and an apostrophe that groups thousands says
    nothing. Zeros, commas, points and colons stay: "0815" is no "815", "1,250" is a thousand and
    more in English and one and a quarter in German, and "1:10" may be a ratio. Nothing is
    converted, so a long number costs no more than reading it.
    """
    sign = "-" if text[0] in "-−–" else "+" if text[0] == "+" else ""
    digits = text[1:] if text[0] in "+-−–" else text
    grouped = _THOUSANDS.match(digits)
    if grouped:
        digits = grouped.group().replace("'", "").replace("’", "") + digits[grouped.end() :]
    return sign + digits.replace("’", "'").replace("–", "-").replace("−", "-")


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
    fact itself names it. A fact that shares nothing with the new one is not what it corrects.
    """
    gone, added, given = Counter(stored) - Counter(new), Counter(new) - Counter(stored), Counter(old)
    if not gone and not added:
        return old == stored != new
    return bool(Counter(stored) & Counter(new)) and not gone - given and not added & given


def settle(new: str, near: list[Memory], named: list[Memory] | None = None, old: str = "") -> Settled:
    """Decide what ``new`` is to ``near``, the person's stored facts that are as alike as a repetition.

    ``old`` is what the agent gave as the fact that no longer holds, and ``named`` the stored facts
    these words fit best: none, one, or several that fit equally well. A named fact need not be
    among ``near``.
    """
    fact = _parts(new)
    # The same text stored twice is one fact. The newest stands for it.
    stored: list[tuple[Memory, list[Part]]] = []
    for memory in near:
        parts = _parts(memory.text)
        if all(parts != known for _, known in stored):
            stored.append((memory, parts))
    target = named[0] if named and len(named) == 1 else None
    meant = _parts(target.text) if target is not None else None
    # The call names one fact and says in its words what the new fact changes about it.
    corrected = target if meant is not None and _names(_parts(old), meant, fact) else None
    if any(parts == fact for _, parts in stored):
        # Stored already. A fact that is named as no longer true goes all the same.
        return Settled(True, corrected)
    if corrected is not None:
        return Settled(False, corrected)
    numbers, words = _numbers(fact), _words(fact)
    moved = [
        (memory, parts) for memory, parts in stored if _words(parts) == words and _numbers(parts) != numbers
    ]
    # Words for the old fact that fit another fact, or two facts alike, leave open whose number changed.
    if len(moved) == 1 and (not named or moved[0][1] == meant):
        return Settled(False, moved[0][0])
    if moved or old.strip():
        # A number changed, or the call says that something did. It is not known, whatever else is.
        return Settled(False, None, unclear=True)
    # Other words and nothing that says they are a change: taken for a repetition, as before.
    return Settled(any(_numbers(parts) == numbers for _, parts in stored), None)
