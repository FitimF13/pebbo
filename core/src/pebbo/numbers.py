"""How a number is written, for every comparison of what people said (decision 148)."""

from __future__ import annotations

import re

# A number with what belongs to it. A minus, a dash or a plus is part of a number only at its
# start, not after a word or another number ("A-5", "5-7"), and so is a point or a comma before its
# digits (".5"), unless it ends what stands before it. Nothing is converted, so a long number costs
# no more than reading it.
NUMBER = re.compile(r"(?:(?<!\w)[+\-−–])?(?:(?<![\w.,…])[.,])?\d+(?:[.,:/'’\-–−]\d+)*")
