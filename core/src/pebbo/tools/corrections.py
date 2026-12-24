"""Comparing the texts of two facts, to tell a corrected fact from a repeated one (decision 148).

Two facts can be as alike as a repetition and still say something else: "Hat am 12. Mai Geburtstag"
and "Hat am 13. Mai Geburtstag", or an address with a point and the same address with a hyphen. How
alike the texts are cannot tell that, so three plain comparisons stand beside it. They know no words
of any language and ask no model:

- Two texts are the same only when they differ in nothing but upper and lower case, the width of
  their spaces and a full stop at the end. Any other character may carry meaning.
- A number is what is written: its digits with a sign, a point or a comma before them and what
  stands between them. "1.05" is not "1.5", ".5" not "5", "-5" not "5", "0815" not "815" and
  "5'200" not "5200". Whether two writings mean the same amount, time or date depends on the
  language and on what is counted, so it is never assumed. Only numbers written in digits are seen.
- Two texts differ in their numbers alone when they are the same once every number is taken out.

What follows from these comparisons is decided where facts are stored, in ``pebbo.tools.memory``.
"""

from __future__ import annotations

import re

# A number with what belongs to it. A minus, a dash or a plus is part of a number only at its
# start, not after a word or another number ("A-5", "5-7"), and so is a point or a comma before its
# digits (".5"), unless it ends what stands before it. Nothing is converted, so a long number costs
# no more than reading it.
_NUMBER = re.compile(r"(?:(?<!\w)[+\-−–])?(?:(?<![\w.,…])[.,])?\d+(?:[.,:/'’\-–−]\d+)*")


def _plain(text: str) -> str:
    """A text without what never changes what it says: case, the width of spaces, a last full stop."""
    return " ".join(text.casefold().split()).removesuffix(".").rstrip()


def same_text(first: str, second: str) -> bool:
    """Whether two texts are the same but for case, the width of spaces and a full stop at the end."""
    return _plain(first) == _plain(second)


def same_numbers(first: str, second: str) -> bool:
    """Whether two texts hold the same numbers, written the same way, in the same order."""
    return _NUMBER.findall(_plain(first)) == _NUMBER.findall(_plain(second))


def only_numbers_differ(first: str, second: str) -> bool:
    """Whether two texts are the same in everything but their numbers, and differ in those."""
    return not same_numbers(first, second) and _NUMBER.sub("0", _plain(first)) == _NUMBER.sub(
        "0", _plain(second)
    )
