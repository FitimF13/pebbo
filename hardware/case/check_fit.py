"""Check that the bought parts fit the printed parts without collisions.

Places simple stand-ins for the BOX-3 main unit, the BRACKET and the LED ring and reports how much of each
overlaps a printed part. It ends with 0 only if every body is a valid solid, every pair could be measured
and shares (close to) nothing. Anything else is printed and ends with 1.
It builds all parts anew with the CAD library. check_print.py checks the supplied STL files without it.

Run it in the CAD environment from ../README.md.
"""

from __future__ import annotations

import math
import sys
from itertools import combinations, product
from typing import Any

import maker
import pebbo_case as case
from build123d import Align, Box, Cylinder, Pos

STAND_INS = {
    "BOX-3 main unit": Pos(0, case.box_y(), case.BOX_Z) * Box(case.BOX_W, case.BOX_D, case.BOX_H),
    "BOX-3 bracket": Pos(0, case.box_y(), case.Z_HEAD - case.BRACKET_DROP - case.BRACKET_H / 2)
    * Box(case.BRACKET_W, case.BRACKET_D, case.BRACKET_H),
    "LED ring": Pos(0, 0, case.BASE_H - case.LED_RING_T)
    * (
        Cylinder(case.LED_RING_OD / 2, case.LED_RING_T, align=(Align.CENTER, Align.CENTER, Align.MIN))
        - Cylinder(case.LED_RING_ID / 2, case.LED_RING_T, align=(Align.CENTER, Align.CENTER, Align.MIN))
    ),
}
ALLOWED = 1.0  # mm3, rounding of the CAD library where faces touch


class NotChecked(Exception):
    """The library gave no result that can be trusted. That is never the same as no collision."""


def check_solid(body: Any) -> None:
    """An empty or broken body shares nothing with anything, so it must not get as far as that."""
    if body is None or body.is_null:  # asked first, because an empty shape counts as valid
        raise NotChecked("the body is empty")
    if not body.is_valid:
        raise NotChecked("the body is not valid")
    size = float(body.volume)
    if not math.isfinite(size) or size <= ALLOWED:
        raise NotChecked(f"the body has a volume of {size:.1f} mm3")


def result_volume(shape: Any) -> float:
    """The volume of the result of a cut or an intersection, which may be empty.

    In build123d 0.13.0, intersect() is documented to return None if there is no intersection, and ``&``
    turns that into an empty Compound for a Part. A ValueError means that something could not be worked
    out, so the callers do not take it for an empty result.
    """
    if shape is None or shape.is_null:
        return 0.0
    if not shape.is_valid:
        raise NotChecked("the result is not a valid shape")
    size = float(shape.volume)
    if not math.isfinite(size) or size < -ALLOWED:
        raise NotChecked(f"the result has a volume of {size:.1f} mm3")
    return max(size, 0.0)


def overlap_volume(a: Any, b: Any) -> float:
    try:
        return result_volume(a & b)
    except ValueError as error:
        raise NotChecked(f"the library stopped: {error}") from error


def outside_volume(box: Any) -> float:
    """How much of the BOX-3 is not inside the outline of head and torso."""
    try:
        shell = case.head_outer().fuse(Pos(0, 0, case.Z_TORSO) * case.torso_solid())
        check_solid(shell)
        return result_volume(box - shell)
    except ValueError as error:
        raise NotChecked(f"the library stopped: {error}") from error


def main() -> int:
    parts = {name: make() for name, make in case.PARTS.items()}
    if not parts:
        print("NOT CHECKED: the source has no parts")
        return 1
    failed, worst = False, 0.0
    wrong_box = maker.box_problem(case.BOX_W, case.BOX_D, case.BOX_H)
    if wrong_box:
        failed = True
        print(f"NOT CHECKED BOX-3 main unit: {wrong_box}")
    wrong = maker.bracket_problem(case.BRACKET_W, case.BRACKET_D, case.BRACKET_H)
    sink = case.Z_HEAD - case.BRACKET_DROP - (case.BOX_Z - case.BOX_H / 2)
    if not maker.seat_fits(case.BOX_SINK, sink):
        wrong = wrong or f"the BOX-3 must sit about {maker.BOX_IN_BRACKET} mm inside the bracket"
    if hasattr(case, "BRACKET_SCREW_OFFSET"):
        wrong = wrong or "the shelf with vertical screws cannot mount the bracket"
    if wrong:  # the pairs below are still measured, but they say nothing about the real bracket
        failed = True
        print(f"NOT CHECKED BOX-3 bracket: {wrong}")
    usable = {}
    for name, body in (STAND_INS | parts).items():
        try:
            check_solid(body)
            usable[name] = body
        except NotChecked as reason:
            failed = True
            print(f"NOT CHECKED {name}: {reason}")
    for first, second in [*product(STAND_INS, parts), *combinations(parts, 2)]:
        if first not in usable or second not in usable:
            continue  # reported above
        try:
            overlap = overlap_volume(usable[first], usable[second])
        except NotChecked as reason:
            failed = True
            print(f"NOT CHECKED {first} with {second}: {reason}")
            continue
        worst = max(worst, overlap)
        if overlap > ALLOWED:
            failed = True
            print(f"COLLISION {first} with {second}: {overlap:.1f} mm3")
    try:
        outside = outside_volume(STAND_INS["BOX-3 main unit"])
        failed = failed or outside > ALLOWED
        print(f"BOX-3 outside the case: {outside:.1f} mm3")
    except NotChecked as reason:
        failed = True
        print(f"NOT CHECKED BOX-3 outside the case: {reason}")
    print(f"largest overlap measured {worst:.2f} mm3")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
