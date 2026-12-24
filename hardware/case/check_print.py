"""Check the supplied print files offline: meshes, size, fits, and whether the case can be assembled.

    cd core && uv run python ../hardware/case/check_print.py

It reads print/*.stl and the numbers in pebbo_case.py. It needs only numpy, which the core already
installs, no CAD program and no network. It writes nothing, and ends with 1 if something is wrong.

All of this is about the digital model. The sizes of the bought parts are the numbers from the source,
not measurements, and how a printer, a filament or a glued joint behaves is not covered. See
print-list.md for what each finding means and what has to be measured on the real parts.
"""

from __future__ import annotations

import argparse
import ast
import math
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path

import numpy as np
from meshes import (
    Mesh,
    X,
    Y,
    Z,
    bounds,
    box,
    crossings,
    cylinder,
    folded_rays,
    free_span,
    hits,
    meeting,
    mirrored_x,
    obstruction,
    read_stl,
    rotation,
    surface,
    turned,
)

HERE = Path(__file__).parent
BED = 180.0  # mm, the smallest printer in the shopping list
SIZE_TOLERANCE = 0.35  # mm; curved outlines and the triangles of the export differ a little from the numbers
GAP_TOLERANCE = 0.08  # mm; both parts of a pair are approximated by triangles
OVERLAP_ALLOWED = 0.1  # mm3
SOLIDS = {"wing_glow_left": 2, "wing_glow_right": 2}  # one inlay for each slot, all others are one piece


@dataclass(frozen=True)
class Result:
    status: str  # "ok", "FAIL" or "note" for a measured value without a limit
    key: str
    text: str


def result(good: bool, key: str, text: str) -> Result:
    return Result("ok" if good else "FAIL", key, text)


class Source:
    """The numbers in pebbo_case.py, read without running the CAD library it imports."""

    def __init__(self, path: Path) -> None:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        self.numbers: dict[str, object] = {"math": math}
        self.parts: list[str] = []
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            if ast.unparse(node.targets[0]) == "PARTS" and isinstance(node.value, ast.Dict):
                self.parts = [str(ast.literal_eval(key)) for key in node.value.keys if key is not None]
                continue
            try:  # our own source file, nothing from outside
                exec(compile(ast.Module([node], []), path.name, "exec"), self.numbers)  # noqa: S102
            except NameError:
                continue  # uses the CAD library or a path

    def __getitem__(self, name: str) -> float:
        value = self.numbers.get(name)
        if not isinstance(value, int | float):
            raise ValueError(f"{name} is no number in the source")
        return float(value)

    def series(self, name: str) -> list[float]:
        value = self.numbers.get(name)
        if not isinstance(value, tuple):
            raise ValueError(f"{name} is no series of numbers in the source")
        return [float(number) for number in value]

    def radius(self, name: str) -> float:
        """The largest radius of an outline of (radius, height) points."""
        value = self.numbers.get(name)
        if not isinstance(value, list):
            raise ValueError(f"{name} is no outline in the source")
        return max(float(radius) for radius, _ in value)


class Case:
    """The parts in their place, with stand-ins for the bought parts."""

    def __init__(self, source: Source, parts: dict[str, Mesh]) -> None:
        self.source, self.parts = source, parts
        low, high = bounds(parts["mute_plunger"])
        s = source
        self.box_y = float(low[Y] + high[Y]) / 2  # the plunger stands on the middle of the BOX-3
        self.box_back = self.box_y + s["BOX_D"] / 2
        self.split = self.box_back + 1.5
        self.box3 = box((0, self.box_y, s["BOX_Z"]), (s["BOX_W"], s["BOX_D"], s["BOX_H"]))
        self.bracket_top = s["Z_HEAD"] - s["BRACKET_DROP"]
        self.bracket = box(
            (0, self.box_y, self.bracket_top - s["BRACKET_H"] / 2),
            (s["BRACKET_W"], s["BRACKET_D"], s["BRACKET_H"]),
        )
        ring_middle = s["BASE_H"] - s["LED_RING_T"] / 2
        outside = cylinder((0, 0, ring_middle), s["LED_RING_OD"] / 2, s["LED_RING_T"])
        inside = cylinder((0, 0, ring_middle), s["LED_RING_ID"] / 2, s["LED_RING_T"])
        self.led_ring = np.concatenate([outside, inside[:, ::-1]])  # turned inside out, it is a hole
        self.bolts = [
            (s["SCREW_R"] * math.cos(math.radians(a)), s["SCREW_R"] * math.sin(math.radians(a)))
            for a in s.series("SCREW_ANGLES")
        ]
        # The same places as torso_head_screws() and dowels() in pebbo_case.py.
        self.head_screws = [(side * 37.8, self.box_y + 6.0) for side in (-1, 1)]
        self.head_screws += [(side * 28.0, self.split + 8.0) for side in (-1, 1)]
        self.dowels = [(side * 26.0, s["Z_WIDEST"] + 22.0) for side in (-1, 1)]

    def in_wing(self, mesh: Mesh, side: str) -> Mesh:
        """Turned so that the wing lies straight: x outwards, y to its back, z up."""
        straight = mirrored_x(mesh) if side == "left" else mesh
        s = self.source
        placed = rotation(Z, s["WING_SWEEP"]) @ rotation(Y, -s["WING_TILT"])
        return turned(straight, placed.T)


# Files and meshes ----------------------------------------------------------
def check_files(folder: Path, names: list[str]) -> tuple[dict[str, Mesh], list[Result]]:
    present = {path.stem for path in folder.glob("*.stl")}
    parts, results = {}, []
    for name in sorted(present & set(names)):
        try:
            parts[name] = read_stl(folder / f"{name}.stl")
        except ValueError as error:
            results.append(result(False, f"file:{name}", str(error)))
    missing, extra = sorted(set(names) - present), sorted(present - set(names))
    text = f"{len(parts)} of {len(names)} parts of pebbo_case.py readable"
    text += f", missing: {', '.join(missing)}" if missing else ""
    text += f", unknown: {', '.join(extra)}" if extra else ""
    results.insert(0, result(not missing and not extra, "files", text))
    return parts, results


def check_mesh(name: str, mesh: Mesh, step: float = 0.5) -> list[Result]:
    """Closed, facing outwards, not cutting itself, and in one piece."""
    found = surface(mesh)
    folded = folded_rays(mesh, step)
    good = found.closed and folded == 0 and min(found.volumes) > 0
    total = sum(found.volumes) / 1000
    text = f"{len(mesh)} triangles, {found.open_edges} open edges, {folded} rays with a wrong inside"
    text += f", {found.collapsed} collapsed triangles" if found.collapsed else ""
    results = [result(good, f"mesh:{name}", f"{text}, {total:.2f} cm3")]
    pieces = SOLIDS.get(name, 1)
    if found.closed and len(found.shells) != pieces:
        places = [
            f"{piece:.0f} mm3 at x {low[X]:.1f}..{high[X]:.1f}, y {low[Y]:.1f}..{high[Y]:.1f}, "
            f"z {low[Z]:.1f}..{high[Z]:.1f}"
            for (low, high), piece in (
                (bounds(shell), size)
                for shell, size in zip(found.shells[pieces:], found.volumes[pieces:], strict=True)
            )
        ]
        text = f"{len(found.shells) - pieces} pieces hang loose in the air: {'; '.join(places)}"
        results.append(result(False, f"loose:{name}", text))
    return results


def expected_sizes(s: Source) -> dict[str, tuple[float | None, float | None, float | None, float | None]]:
    """Width, depth and height, and the height of the lowest point, from the numbers in the source."""
    base = 2 * s.radius("BASE_OUTLINE")
    torso = 2 * s.radius("TORSO_OUTLINE")
    head, fit = s["Z_HEAD_TOP"] - 0.5 - s["Z_HEAD"], s["FIT"]
    cap_x, cap_y, cap_z = s.series("CAP_RADII")
    cap_middle = s["Z_HEAD_TOP"] + 0.35 * cap_z - 5.0
    plunger = s["BOX_TOP"] + fit
    return {
        "base": (base, base, s["BASE_H"], 0.0),
        "ring": (2 * s["RING_R"], 2 * s["RING_R"], s["RING_T"], s["Z_RING"]),
        "torso": (torso, torso, s["TORSO_H"], s["Z_TORSO"]),
        "head_front": (2 * s["HEAD_A"], None, None, s["Z_HEAD"]),
        "head_back": (2 * s["HEAD_A"], None, head, s["Z_HEAD"]),
        "visor": (s["VISOR_W"] - 2 * fit, None, s["BOX_TOP"] - s["Z_HEAD"] - 10 - 2 * fit, None),
        "cap": (2 * cap_x, 2 * cap_y, None, cap_middle - 7.0),
        "cap_light": (2 * (cap_x - 2.2 - fit), None, None, cap_middle + 1.0 + fit),
        "mute_plunger": (10.0, 10.0, cap_middle - 0.5 - plunger, plunger),
    }


def check_sizes(s: Source, parts: dict[str, Mesh]) -> Iterator[Result]:
    for name, expected in expected_sizes(s).items():
        if name not in parts:
            continue
        low, high = bounds(parts[name])
        real = (*(high - low), low[Z])
        pairs = [(is_, want) for is_, want in zip(real, expected, strict=True) if want is not None]
        off = max(abs(is_ - want) for is_, want in pairs)
        text = " x ".join(f"{value:.1f}" for value in real[:3])
        yield result(off <= SIZE_TOLERANCE, f"size:{name}", f"{text} mm, at most {off:.2f} off the source")
    for name in ("wing", "wing_cover", "wing_glow"):
        left, right = parts.get(f"{name}_left"), parts.get(f"{name}_right")
        if left is None or right is None:
            continue
        ends = np.array(bounds(mirrored_x(left))) - np.array(bounds(right))
        size = np.ptp(np.array(bounds(left)), axis=0)
        text = " x ".join(f"{value:.1f}" for value in size)
        off = float(np.abs(ends).max())
        yield result(off <= SIZE_TOLERANCE, f"size:{name}", f"{text} mm, left and right differ by {off:.2f}")


# Fits ----------------------------------------------------------------------
def check_overlaps(case: Case, closed: set[str]) -> Iterator[Result]:
    """No two solids may share space, bought parts included."""
    solids = {name: mesh for name, mesh in case.parts.items() if name in closed}
    solids |= {"BOX-3": case.box3, "bracket": case.bracket, "LED ring": case.led_ring}
    checked, wrong = 0, 0
    for (first, a), (second, b) in combinations(solids.items(), 2):
        if {first, second} == {"BOX-3", "bracket"}:
            continue  # the BOX-3 sits in the bracket's pocket, which the stand-in does not have
        shared = meeting(a, b, step=0.5, reach=0.0).overlap
        if shared > 0:  # a few rays through a thin sliver say little about its volume
            shared = meeting(a, b, step=0.2, reach=0.0).overlap
        checked += 1
        if shared > OVERLAP_ALLOWED:
            wrong += 1
            yield result(False, f"overlap:{first}/{second}", f"they share {shared:.1f} mm3")
    left_out = sorted(set(case.parts) - closed)
    text = f"{checked} pairs of parts, {wrong} share space"
    text += f"; not checked, because the mesh is open: {', '.join(left_out)}" if left_out else ""
    yield result(wrong == 0, "overlaps", text)


def check_gaps(case: Case, closed: set[str]) -> Iterator[Result]:
    """Clearances where parts slide or are glued, against the numbers in the source."""
    s, parts = case.source, case.parts
    fit = s["FIT"]
    pairs = [
        ("mute_plunger", "head_front", 0.35, "the plunger slides in its guide"),
        ("cap", "mute_plunger", 0.15, "glued"),
        ("cap", "head_back", 0.15, "the cap's pins slide in the head"),
        ("visor", "head_front", fit, "glued"),
        ("cap_light", "cap", fit, "glued"),
    ]
    for a, b, wanted, use in pairs:
        if {a, b} <= closed:
            yield gap_result(f"{a}/{b}", parts[a], parts[b], wanted, use)
    for part in ("head_front", "head_back", "visor", "torso"):
        if part in closed:
            yield gap_result(f"{part}/BOX-3", parts[part], case.box3, fit, "room around the BOX-3")
    for side in ("left", "right"):
        for a, b in ((f"wing_{side}", "torso"), (f"wing_cover_{side}", f"wing_{side}")):
            if {a, b} <= closed:
                first, second = case.in_wing(parts[a], side), case.in_wing(parts[b], side)
                yield gap_result(f"{a}/{b}", first, second, fit, "glued")


def gap_result(names: str, a: Mesh, b: Mesh, wanted: float, use: str) -> Result:
    found = meeting(a, b, step=0.25, reach=1.0)
    text = f"{found.gap:.2f} mm, source {wanted:.2f} ({use})"
    return result(found.gap >= wanted - GAP_TOLERANCE, f"gap:{names}", text)


def check_holes(case: Case) -> Iterator[Result]:
    """Width of the holes for screws and inserts, across x and y or along the hole's own plane."""
    s, parts = case.source, case.parts
    clear, insert = s["CLEAR_M3"], s["INSERT_M3"]
    holes = [("base screws", "base", x, y, 20.0, clear) for x, y in case.bolts]
    holes += [("ring screws", "ring", x, y, s["Z_RING"] + 2, clear) for x, y in case.bolts]
    holes += [("torso inserts", "torso", x, y, s["Z_TORSO"] + 2, insert) for x, y in case.bolts]
    holes += [("head screws", "torso", x, y, s["Z_HEAD"] - 1.5, clear) for x, y in case.head_screws]
    for x, y in case.head_screws:
        half = "head_front" if y < case.split else "head_back"
        holes.append(("head inserts", half, x, y, s["Z_HEAD"] + 4, insert))
    shelf = case.bracket_top - s["BRACKET_H"] - 1.5
    for side in (-1, 1):
        for offset in (-1, 1):
            x, y = side * s["BRACKET_SCREW_X"], case.box_y + offset * s["BRACKET_SCREW_OFFSET"]
            holes.append(("bracket inserts", "torso", x, y, shelf, insert))
    widths: dict[str, list[float]] = {}
    wanted = {}
    for name, part, x, y, z, width in holes:
        for axis in (X, Y):
            low, high = free_span(parts[part], (x, y, z), axis)
            widths.setdefault(name, []).append(high - low)
        wanted[name] = width
    for name, values in widths.items():
        good = max(abs(value - wanted[name]) for value in values) <= GAP_TOLERANCE
        text = (
            f"{len(values) // 2} holes, {min(values):.2f} to {max(values):.2f} mm, source {wanted[name]:.1f}"
        )
        yield result(good, f"hole:{name}", text)


def check_screws(case: Case) -> Iterator[Result]:
    """Length of thread that a screw of the shopping list has in its insert."""
    parts, s = case.parts, case.source
    x, y = case.bolts[0]
    seat = min(depth for depth in hits(parts["base"], (x + 2.3, y, 0), Z) if depth > 1.0)
    floor = hits(parts["torso"], (x + 2.6, y, 0), Z)[:2]
    grip = seat + 40.0 - floor[0]
    text = f"M3x40 has {grip:.1f} mm in an insert hole {floor[1] - floor[0]:.1f} mm deep"
    yield result(3.0 <= grip <= floor[1] - floor[0], "screw:base", text)
    x, y = case.head_screws[2]
    plate = hits(parts["torso"], (x + 2.3, y, 0), Z)[-2:]
    boss = hits(parts["head_back"], (x + 2.6, y, 0), Z)[:2]
    grip = 8.0 - (plate[1] - plate[0])
    text = f"M3x8 has {grip:.1f} mm in a boss {boss[1] - boss[0]:.1f} mm high"
    yield result(3.0 <= grip <= boss[1] - boss[0], "screw:head", text)
    shelf = hits(parts["torso"], (s["BRACKET_SCREW_X"] - 4, case.box_y, 0), Z)[:2]
    yield Result(
        "note", "screw:bracket", f"the shelf is {shelf[1] - shelf[0]:.1f} mm thick, so is its insert"
    )


# Assembly ------------------------------------------------------------------
def check_paths(case: Case, closed: set[str]) -> Iterator[Result]:
    """Each part must leave its place in a straight line, which is how it gets there."""
    parts = case.parts
    moves: list[tuple[str, Mesh, str, Mesh, list[tuple[int, int]], str]] = []

    def move(name: str, fixed: str, ways: list[tuple[int, int]], how: str) -> None:
        if {name, fixed} <= closed:
            moves.append((name, parts[name], fixed, parts[fixed], ways, how))

    up, down, front, back = (Z, 1), (Z, -1), (Y, -1), (Y, 1)
    move("ring", "base", [up], "from above")
    move("torso", "ring", [up], "from above")
    moves.append(("BOX-3", case.box3, "torso", parts["torso"], [up], "from above"))
    if "head_front" in closed:
        moves.append(("head_front", parts["head_front"], "BOX-3", case.box3, [up], "from above"))
    if "head_back" in closed:
        moves.append(("head_back", parts["head_back"], "BOX-3", case.box3, [back], "from behind"))
    move("head_back", "head_front", [back], "from behind")
    move("visor", "head_front", [front], "from the front")
    move("mute_plunger", "head_front", [down], "from inside")
    move("cap", "head_front", [up], "from above")
    move("cap", "head_back", [up], "from above")
    every = [(axis, sign) for axis in (X, Y, Z) for sign in (-1, 1)]
    move("cap_light", "cap", every, "from any side")
    for side in ("left", "right"):
        for name, fixed, way, how in (
            (f"wing_{side}", "torso", (X, 1), "from outside"),
            (f"wing_glow_{side}", f"wing_{side}", (Y, 1), "from behind"),
            (f"wing_cover_{side}", f"wing_{side}", (Y, 1), "from behind"),
        ):
            if {name, fixed} <= closed:
                a, b = case.in_wing(parts[name], side), case.in_wing(parts[fixed], side)
                moves.append((name, a, fixed, b, [way], how))
    for name, moving, fixed, still, ways, how in moves:
        in_the_way = min(obstruction(moving, still, axis, sign) for axis, sign in ways)
        text = f"{how}: " + ("free" if in_the_way < 1 else f"{in_the_way:.0f} mm2 of {fixed} in the way")
        yield result(in_the_way < 1, f"path:{name}/{fixed}", text)


def check_tools(case: Case) -> Iterator[Result]:
    """Room for a 6 mm screwdriver from below to the four screws between torso and head."""
    s, torso = case.source, case.parts["torso"]
    low, high = s["Z_TORSO"] - 5, s["Z_HEAD"] - 6.2
    for (x, y), name in zip(
        case.head_screws, ("front left", "front right", "back left", "back right"), strict=True
    ):
        driver = cylinder((x, y, (low + high) / 2), 3.0, high - low)
        shared = [meeting(driver, other, step=0.25, reach=0.0).overlap for other in (torso, case.bracket)]
        text = (
            "free from below"
            if max(shared) < 1
            else (
                f"blocked by {shared[0]:.0f} mm3 of the torso's shelf and {shared[1]:.0f} mm3 of the bracket"
            )
        )
        yield result(max(shared) < 1, f"tool:{name} head screw", text)
    x, y = s["BRACKET_SCREW_X"], case.box_y + s["BRACKET_SCREW_OFFSET"]
    low, high = case.bracket_top + 1, s["Z_HEAD"] + 5
    driver = cylinder((x, y, (low + high) / 2), 2.0, high - low)
    blocked = meeting(driver, torso, step=0.25, reach=0.0).overlap
    text = f"{blocked:.0f} mm3 of the torso in the way of a 4 mm screwdriver from above"
    yield result(blocked < 1, "tool:bracket screws", text)


def check_pins(case: Case) -> Iterator[Result]:
    """The two 12 mm pins that should hold the halves of the head together."""
    pins = [cylinder((x, case.split, z), 1.5, 12.0, axis=Y) for x, z in case.dowels]
    shared = max(meeting(pin, case.box3, step=0.1, reach=0.0).overlap for pin in pins)
    x, z = case.dowels[1]
    boss = hits(case.parts["head_front"], (x + 2.6, 0, z), Y)
    depth = boss[-1] - boss[-2] if len(boss) > 1 else 0.0
    text = f"{shared:.0f} mm3 of each pin inside the BOX-3, its hole in the front half is {depth:.1f} mm deep"
    yield result(shared < 1, "pins:head", text)


def check_mute(case: Case) -> Iterator[Result]:
    """How far the cap can be pressed, and where the wires of its light leave the plunger."""
    s, parts = case.source, case.parts
    rest = float(bounds(parts["mute_plunger"])[0][Z]) - s["BOX_TOP"]
    travel = min(drop(parts["cap"], parts[half]) for half in ("head_front", "head_back"))
    text = f"the cap moves {travel:.2f} mm down until it touches the head, the plunger starts {rest:.2f} mm "
    text += f"above the BOX-3: {travel - rest:.2f} mm are left to press a button that is level with the top"
    yield Result("note", "mute:travel", text)
    bottom = s["BOX_TOP"] + s["FIT"]
    covered = []
    for height in np.arange(bottom + 3.7, bottom + 7.4, 0.2):  # the opening at the side of the plunger
        ahead = [depth for depth in hits(parts["head_front"], (0, 0, height), Y) if depth > case.box_y]
        covered.append(bool(ahead) and ahead[0] - case.box_y < 4.0)
    text = f"{sum(covered)} of {len(covered)} heights of the wire opening face the wall of the guide"
    yield result(not all(covered), "mute:wires", text)


def drop(upper: Mesh, lower: Mesh, step: float = 0.4) -> float:
    """How far ``upper`` can move straight down before it touches ``lower``."""
    above, below = crossings(upper, Z, step), crossings(lower, Z, step)
    rays, first = np.unique(above.ray, return_index=True)
    last = len(below.ray) - 1 - np.unique(below.ray[::-1], return_index=True)[1]
    tops = below.ray[last]
    common = np.intersect1d(rays, tops)
    lift = (
        above.depth[first[np.searchsorted(rays, common)]] - below.depth[last[np.searchsorted(tops, common)]]
    )
    return float(lift[lift > 0].min())


def check_openings(case: Case) -> Iterator[Result]:
    """Straight ways for the microphones and the sound, and room for the connectors."""
    s, parts = case.source, case.parts
    port = s["BOX_TOP"] - s["MIC_FROM_TOP"]
    blocked = 0.0
    for side in (-1, 1):
        way = cylinder((side * s["MIC_X"], case.box_y - 40, port), 0.9, 60.0, axis=Y)
        for part in ("visor", "head_front"):
            blocked = max(blocked, meeting(way, parts[part], step=0.1, reach=0.0).overlap)
    yield result(
        blocked < OVERLAP_ALLOWED, "open:microphones", f"{blocked:.1f} mm3 in front of the two ports"
    )
    way = box((0, case.box_back + 9, s["Z_HEAD"]), (50.0, 10.0, 8.0))
    taken = [
        meeting(way, parts[part], step=0.25, reach=0.0).overlap / 4000 for part in ("torso", "head_back")
    ]
    text = f"{100 * (1 - max(taken)):.0f} % of the 50 x 10 mm opening from the head to the torso is free"
    yield result(max(taken) < 0.05, "open:speaker", text)
    yield Result("note", "open:grille", f"{grille_area(case):.0f} mm2 of the torso's front are open")
    x, z = 0.0, 12.0
    walls = hits(parts["base"], (8.0, 0, z), Y)
    inner = walls[-2]
    column = max(depth for depth in hits(parts["base"], (x, 0, z), Y) if depth < inner)
    low, high = free_span(parts["base"], (x, inner + 1, z), X)
    bottom, top = free_span(parts["base"], (x, inner + 1, z), Z)
    text = f"slot {high - low:.1f} x {top - bottom:.1f} mm, {inner - column:.1f} mm between the wall and the "
    yield Result("note", "room:USB-C breakout", text + "screw column right behind it")
    middle = case.bracket_top - s["BRACKET_H"] / 2
    left, right = free_span(parts["torso"], (0, case.box_y, middle), X)
    ahead, behind = free_span(parts["torso"], (0, case.box_y, middle), Y)
    beside = (right - left - s["BRACKET_W"]) / 2
    text = f"{beside:.1f} mm on each side, {case.box_y - s['BRACKET_D'] / 2 - ahead:.1f} mm in front and "
    text += f"{behind - case.box_y - s['BRACKET_D'] / 2:.1f} mm behind it for plugs and wires"
    yield Result("note", "room:bracket", text)


def grille_area(case: Case, step: float = 0.1) -> float:
    s, torso = case.source, case.parts["torso"]
    half_width, half_height, _ = s.series("GRILLE")
    middle = s["Z_TORSO"] + s["TORSO_H"] * 0.47
    front = torso[torso[:, :, Y].min(axis=1) < -40]  # the wall, not the bracket's shelf behind it
    window = (
        np.array([-half_width - 2, -math.inf, middle - half_height - 2]),
        np.array([half_width + 2, math.inf, middle + half_height + 2]),
    )
    seen = len(np.unique(crossings(front, Y, step, window).ray)) * step**2
    return float((2 * half_width + 4) * (2 * half_height + 4) - seen)


# Printing ------------------------------------------------------------------
UP = np.eye(3)
FRONT_UP, FRONT_DOWN = rotation(X, -90), rotation(X, 90)  # which way the face of Pebbo looks on the bed
ORIENTATION = {
    "base": UP,
    "ring": UP,
    "torso": UP,
    "head_front": FRONT_UP,
    "head_back": FRONT_DOWN,
    "visor": FRONT_UP,
    "cap": UP,
    "cap_light": UP,
    "mute_plunger": UP,
    "wing": FRONT_DOWN,
    "wing_cover": FRONT_UP,
    "wing_glow": FRONT_UP,
}


@dataclass(frozen=True)
class OnBed:
    size: tuple[float, float, float]
    contact: float  # mm2 on the bed
    ceilings: float  # mm2 facing down, less than about 11 degrees from level, not on the bed
    steep: float  # mm2 facing down, less than 45 degrees from level, not on the bed


def on_bed(case: Case, name: str) -> OnBed:
    kind, _, side = name.rpartition("_") if name.endswith(("left", "right")) else (name, "", "")
    mesh = case.in_wing(case.parts[name], side) if side else case.parts[name]
    mesh = turned(mesh, ORIENTATION[kind])
    low, high = bounds(mesh)
    normal = np.cross(mesh[:, 1] - mesh[:, 0], mesh[:, 2] - mesh[:, 0])
    area = np.linalg.norm(normal, axis=1) / 2
    slope = normal[:, Z] / np.maximum(2 * area, 1e-12)
    bed = mesh[:, :, Z].max(axis=1) < low[Z] + 0.05
    size = high - low
    return OnBed(
        (float(size[0]), float(size[1]), float(size[2])),
        float(area[bed].sum()),
        float(area[~bed & (slope < -0.98)].sum()),
        float(area[~bed & (slope < -math.sqrt(0.5))].sum()),
    )


def check_orientation(case: Case) -> Iterator[Result]:
    for name in case.parts:
        lying = on_bed(case, name)
        text = (
            " x ".join(f"{value:.0f}" for value in lying.size) + f" mm, {lying.contact:.0f} mm2 on the bed, "
        )
        text += f"{lying.ceilings:.0f} mm2 of level and {lying.steep:.0f} mm2 of steep ceilings"
        yield result(max(lying.size) <= BED, f"print:{name}", text)


def check(folder: Path, source_file: Path) -> list[Result]:
    source = Source(source_file)
    parts, results = check_files(folder, source.parts)
    closed = set()
    for name, mesh in parts.items():
        about = check_mesh(name, mesh)
        results += about
        if about[0].status == "ok":
            closed.add(name)
    results += check_sizes(source, parts)
    if set(parts) != set(source.parts):
        results.append(result(False, "assembly", "not checked, because parts are missing"))
        return results
    case = Case(source, parts)
    results += check_overlaps(case, closed)
    results += check_gaps(case, closed)
    for checks in (check_holes, check_screws, check_tools, check_pins, check_mute, check_openings):
        results += checks(case)
    results += check_paths(case, closed)
    results += check_orientation(case)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Check the supplied print files offline.")
    parser.add_argument(
        "--print", dest="folder", type=Path, default=HERE / "print", help="folder with the STL files"
    )
    folder = parser.parse_args().folder
    results = check(folder, HERE / "pebbo_case.py")
    for found in results:
        print(f"{found.status:4}  {found.key:34} {found.text}")
    wrong = sum(found.status == "FAIL" for found in results)
    print(f"{len(results)} checks, {wrong} failed. Digital model only, nothing was printed or measured.")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
