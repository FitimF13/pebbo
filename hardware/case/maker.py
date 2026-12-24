"""Sizes of the BOX-3 and its BRACKET as Espressif gives them, to hold against the numbers in a case source.

They are kept apart from pebbo_case.py on purpose: a source with a wrong idea of a bought part must not be
its own proof. All of this comes from drawings and models of espressif/esp-box at commit
aae1b7a6d193d968cf53e42f291a60c4ca1c622c. Nothing was measured on a real part.
"""

from __future__ import annotations

TOLERANCE = 0.3  # mm; most numbers below are read from a model, not from a dimension
BOX = (66.0, 16.6, 61.0)  # nominal width, depth and height of the main unit, see hardware/README.md

# Dimensioned on hardware/ESP32-S3-BOX-3-BRACKET_template.PDF, for an upright wall. Two M3 screws go
# through it level, with nuts and washers. The board with USB-C and PMOD reaches through the opening.
BRACKET_HOLE, BRACKET_HOLES_APART = 3.3, 60.0
BRACKET_OPENING = (66.0, 10.0)  # wide and high, with round ends
BRACKET_OPENING_BELOW = 9.0  # from the middle of the holes down to the middle of the opening

# Read from the STEP models in hardware/esp32_s3_box_3_shell, where they carry no dimension.
BRACKET = (70.5, 18.8, 22.5)  # wide, deep, high as mounted, without its board, sockets and plugs
BRACKET_HOLES_BELOW_TOP = 5.5
BOX_IN_BRACKET = 15.1  # how deep the BOX-3 goes in, about
MUTE_BUTTON = (6.0, 4.7)  # wide and deep, level with the top of the BOX-3, about
MUTE_BUTTON_FORWARD = 2.5  # its middle lies this far in front of the middle of the BOX-3, about
SIDE_BUTTONS = {"BOOT": 17.6, "RESET": 42.6}  # below the top, on the left as seen from the front


def box_problem(width: float, depth: float, height: float) -> str:
    """Compare nominal dimensions, without the allowance for measurements from STEP."""
    if (width, depth, height) == BOX:
        return ""
    wanted = "{} mm wide, {} deep and {} high".format(*BOX)
    return f"the source has a BOX-3 {width:g} mm wide, {depth:g} deep and {height:g} high, the maker {wanted}"


def bracket_problem(width: float, depth: float, height: float) -> str:
    """What is wrong with a stand-in for the bracket, or nothing."""
    if all(abs(a - b) <= TOLERANCE for a, b in zip((width, depth, height), BRACKET, strict=True)):
        return ""
    wanted = "{} mm wide, {} deep and {} high".format(*BRACKET)
    return (
        f"the source has a bracket {width:g} mm wide, {depth:g} deep and {height:g} high, the maker {wanted}"
    )


def seat_fits(declared: float, actual: float) -> bool:
    """Check both the stated depth and the positions used to place the two stand-ins."""
    return all(abs(depth - BOX_IN_BRACKET) <= TOLERANCE for depth in (declared, actual))
