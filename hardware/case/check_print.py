"""Check print files offline: meshes, size, fits, and whether the case can be assembled.

With the core environment already installed:

    cd core
    uv run --offline --no-sync python ../hardware/case/check_print.py [--print FOLDER] [--source FILE]

It reads the STL files of a folder and the numbers of the source they were made from, by default print/
and pebbo_case.py next to this file. It needs only numpy, which the core already installs, no CAD program
and no network. It writes nothing, and it does not run the source, see case_source.py.

    ok      measured and within its limits
    FAIL    measured and wrong, or something that must be there is missing
    open    could not be checked, with the reason; this is not a pass
    note    a measured value that has no limit

It ends with 0 only if everything is ok, with 1 if something failed, and with 3 if nothing failed but
something is open.

All of this is about the digital model. The sizes of the bought parts are the numbers from the source,
not measurements, and how a printer, a filament or a glued joint behaves is not covered. See
print-list.md for what each finding means and what has to be measured on the real parts, and for what a
source has to offer so that everything can be checked.
"""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from functools import cached_property, partial
from itertools import combinations
from pathlib import Path

import maker
import motion
import numpy as np
from case_source import Source, Unreadable
from meshes import (
    Mesh,
    Rays,
    X,
    Y,
    Z,
    all_rays,
    blocked_places,
    blocked_rays,
    bore_depth,
    bounds,
    box,
    crossings,
    cylinder,
    folded_rays,
    free_span,
    hits,
    material_ends,
    meeting,
    mirrored_x,
    obstruction,
    ray_places,
    read_stl,
    rotation,
    shared_length,
    sides,
    surface,
    turned,
)

HERE = Path(__file__).resolve().parent
BED = 180.0  # mm, the smallest printer in the shopping list
SIZE_TOLERANCE = 0.35  # mm; curved outlines and the triangles of the export differ a little from the numbers
GAP_TOLERANCE = 0.08  # mm; both parts of a pair are approximated by triangles
OVERLAP_ALLOWED = 0.1  # mm3
SEAT_AREA = 1.0  # mm2 on each side of a joint that have to be as close as planned
APART = 6.0  # mm; screws, dowels or inlays closer together than this are one and the same place
COARSE = 0.5  # mm between the rays that look at whole parts
PLACES = (2, 50)  # how many places a way in the source may have
FARTHEST = 1000.0  # mm; a place beyond this is an error in the source
HOLD_AREA = 10.0  # mm2 on each side that have to stand close to the BOX-3 to hold it in the head
# One inlay for each slot of a wing. All other parts are one piece, and no source can change that.
PIECES = {"wing_glow_left": 2, "wing_glow_right": 2}
BUTTON_ROOM = 1.0  # mm that must stay free beside BOOT and RESET
M3_RADIUS = 1.5  # mm, nominal shank
SIDES = ("left", "right")
# What the case cannot do without. The cap may be split: every other part named cap_... belongs to it.
REQUIRED: tuple[str, ...] = (
    "base",
    "ring",
    "torso",
    "head_front",
    "head_back",
    "visor",
    "cap",
    "cap_light",
    "mute_plunger",
)
REQUIRED += tuple(f"{kind}_{side}" for kind in ("wing", "wing_cover", "wing_glow") for side in SIDES)
# Sizes of bought parts from the shopping list and Espressif's drawings. A source that names them wins.
BOUGHT = {
    "BASE_SCREW_LENGTH": 40.0,
    "HEAD_SCREW_LENGTH": 8.0,
    "DOWEL_D": 3.0,
    "DOWEL_LENGTH": 12.0,
    "MIC_D": 1.8,
}


@dataclass(frozen=True)
class Result:
    status: str  # "ok", "FAIL", "open" or "note", see above
    key: str
    text: str


class NotCheckable(Exception):
    """Something this check builds on is damaged or not given."""


class MissingSeat(NotCheckable):
    """A closed plate lacks the required seat. The screw fails and tool access remains unknown."""


def distinct(places: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
    """The places without those that repeat an earlier one, exactly or nearly."""
    found: list[tuple[float, float]] = []
    for place in places:
        if all(math.dist(place, other) >= APART for other in found):
            found.append(place)
    return found


def result(good: bool, key: str, text: str) -> Result:
    return Result("ok" if good else "FAIL", key, text)


def guarded(key: str, check: Callable[[], Iterable[Result]]) -> list[Result]:
    """Run one check. Whatever stops it becomes a result, so that it never counts as passed."""
    results: list[Result] = []
    try:
        for found in check():
            results.append(found)
    except (NotCheckable, Unreadable) as error:
        results.append(Result("open", key, f"not checked: {error}"))
    except (ArithmeticError, LookupError, TypeError, ValueError) as error:
        results.append(
            result(False, key, f"the expected shape is not there ({type(error).__name__}: {error})")
        )
    return results


class Case:
    """The parts in their place, with stand-ins for the bought parts."""

    def __init__(
        self, source: Source, parts: dict[str, Mesh], closed: set[str], rays: dict[str, Rays] | None = None
    ) -> None:
        self.source, self.parts, self.closed = source, parts, closed
        self.rays = dict(rays or {})  # through whole parts, COARSE apart
        s = source
        # Where the BOX-3 stands comes out of the CAD library, so it is read off the visor, which ends
        # FIT in front of it. place:BOX-3 compares that with the plunger.
        self.box_front = float(bounds(parts["visor"])[1][Y]) + s["FIT"]
        s.give("box_front_y", self.box_front)
        self.box_y = self.box_front + s["BOX_D"] / 2
        self.box_back = self.box_front + s["BOX_D"]
        self.box_problem = maker.box_problem(s["BOX_W"], s["BOX_D"], s["BOX_H"])
        self._box3 = box((0, self.box_y, s["BOX_Z"]), (s["BOX_W"], s["BOX_D"], s["BOX_H"]))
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

    def require_box(self) -> None:
        if self.box_problem:
            raise NotCheckable(self.box_problem)

    @property
    def box3(self) -> Mesh:
        self.require_box()
        return self._box3

    @cached_property
    def bracket_problem(self) -> str:
        """Check all three prerequisites before relying on the bracket in any other measurement."""
        for key, check in BRACKET_CHECKS.items():
            for found in guarded(key, partial(check, self)):
                if found.status != "ok":
                    return found.text
        return ""

    @property
    def cap_pieces(self) -> list[str]:
        return [
            name for name in self.parts if name == "cap" or (name.startswith("cap_") and name != "cap_light")
        ]

    @property
    def split(self) -> float:
        return self.source["head_split_y"]

    @property
    def head_screws(self) -> dict[str, tuple[float, float]]:
        """The screws from the torso into the head by their place, such as "front left"."""
        named: dict[str, tuple[float, float]] = {}
        for x, y in self.source.points("torso_head_screws"):
            name = f"{'front' if y < self.split else 'back'} {'left' if x < 0 else 'right'}"
            named[name if name not in named else f"{name} {len(named) + 1}"] = (x, y)
        if not named:
            raise ValueError("the source has no screws between torso and head")
        return named

    def bought(self, name: str) -> float:
        return self.source[name] if self.source.has(name) else BOUGHT[name]

    def solid(self, name: str) -> Mesh:
        """A part, or the whole cap. Only closed meshes have an inside to measure."""
        names = self.cap_pieces if name == "cap" else [name]
        broken = [one for one in names if one not in self.closed]
        if broken:
            raise NotCheckable(f"the mesh of {', '.join(broken)} is not closed")
        return np.concatenate([self.parts[one] for one in names])

    def in_wing(self, mesh: Mesh, side: str) -> Mesh:
        """Turned so that the wing lies straight: x outwards, y to its back, z up."""
        return turned(mirrored_x(mesh) if side == "left" else mesh, self.wing_frame.T)

    @property
    def wing_frame(self) -> Mesh:
        return np.asarray(rotation(Z, self.source["WING_SWEEP"]) @ rotation(Y, -self.source["WING_TILT"]))

    @property
    def wing_root(self) -> Mesh:
        """The middle of the wing's root, turned like in_wing."""
        radius, height = self.source.series("wing_root", 2)
        root = [radius, self.source["WING_ROOT_Y"], self.source["Z_TORSO"] + height]
        return np.asarray(np.array(root) @ self.wing_frame)


# Files and meshes ----------------------------------------------------------
def check_origin(folder: Path, source: Source) -> Iterator[Result]:
    """Whether the files were exported from this very source. Their shape alone cannot show that."""
    note = folder / "source.sha256"
    if not note.is_file():
        raise NotCheckable(f"no {note.name} next to the files says which source they were exported from")
    known = note.read_text(encoding="utf-8").split()[:1] == [source.digest]
    text = "exported from this source" if known else f"exported from another state of {source.name}"
    yield result(known, "origin", text)


def check_files(folder: Path, names: list[str]) -> tuple[dict[str, Mesh], list[Result]]:
    present = {path.stem for path in folder.glob("*.stl")}
    parts, results = {}, []
    for name in sorted(present & set(names)):
        try:
            parts[name] = read_stl(folder / f"{name}.stl")
        except (OSError, ValueError) as error:
            results.append(result(False, f"file:{name}", str(error)))
    missing, extra = sorted(set(names) - present), sorted(present - set(names))
    text = f"{len(parts)} of the {len(names)} parts in the source readable"
    text += f", missing: {', '.join(missing)}" if missing else ""
    text += f", unknown: {', '.join(extra)}" if extra else ""
    results.insert(0, result(not missing and not extra, "files", text))
    return parts, results


def check_mesh(name: str, mesh: Mesh, pieces: int = 1, rays: Rays | None = None) -> list[Result]:
    """Closed, facing outwards, not cutting itself, and in as many pieces as it should be."""
    found = surface(mesh)
    folded = folded_rays(rays or all_rays(mesh, COARSE))
    good = found.closed and folded == 0
    text = f"{len(mesh)} triangles, "
    if good:
        text += f"closed, {sum(found.volumes) / 1000:.2f} cm3"
    else:
        text += f"{found.border} edges at the rim of a hole, {found.disordered} edges where triangles do not "
        text += f"fit together, {folded} rays with a wrong inside; its volume means nothing"
        if not found.volumes or sum(found.volumes) <= 0 or 0 in found.volumes:
            text += ", no usable solid volume"
    text += f", {found.collapsed} collapsed triangles" if found.collapsed else ""
    results = [result(good, f"mesh:{name}", text)]
    if not good:
        return [*results, Result("open", f"pieces:{name}", "not checked: the mesh is not closed")]
    loose = found.pieces[pieces:]
    if len(found.pieces) < pieces:
        text = f"{len(found.pieces)} instead of {pieces} pieces"
    else:
        text = f"{len(found.pieces)} as expected"
    if loose:
        places = []
        for shell, size in loose:
            low, high = bounds(shell)
            spans = [f"{axis} {low[i]:.1f}..{high[i]:.1f}" for i, axis in enumerate("xyz")]
            places.append(f"{size:.0f} mm3 at {', '.join(spans)}")
        text = f"{len(loose)} pieces hang loose in the air: {'; '.join(places)}"
    return [*results, result(len(found.pieces) == pieces, f"pieces:{name}", text)]


def check_place(case: Case) -> Iterator[Result]:
    """The visor and the plunger must agree on where the BOX-3 stands."""
    case.require_box()
    low, high = bounds(case.parts["mute_plunger"])
    x, y = case.source.series("mute_xy", 2)
    off = max(abs(float(low[X] + high[X]) / 2 - x), abs(float(low[Y] + high[Y]) / 2 - y))
    text = f"front at y = {case.box_front:.2f} by the visor, the plunger is {off:.2f} mm off its button"
    yield result(off <= GAP_TOLERANCE, "place:BOX-3", text)


# One row for each measure: what, measured, wanted from the source.
Measures = list[tuple[str, float, float]]


def measures(case: Case, name: str) -> Measures:
    """Sizes and places of a part against the source. The place in space shows a wrong scale as well."""
    s, fit = case.source, case.source["FIT"]
    mesh = np.concatenate([case.parts[one] for one in case.cap_pieces]) if name == "cap" else case.parts[name]
    low, high = (corner.tolist() for corner in bounds(mesh))
    width, depth, height = (high[axis] - low[axis] for axis in (X, Y, Z))
    if name in ("base", "ring", "torso"):
        outline = max(r for r, _ in s.points(f"{name.upper()}_OUTLINE")) if name != "ring" else s["RING_R"]
        tall, floor = {
            "base": (s["BASE_H"], 0.0),
            "ring": (s["RING_T"], s["Z_RING"]),
            "torso": (s["TORSO_H"], s["Z_TORSO"]),
        }[name]
        return [
            ("width", width, 2 * outline),
            ("depth", depth, 2 * outline),
            ("height", height, tall),
            ("bottom", low[Z], floor),
        ]
    if name in ("head_front", "head_back"):
        found = [("width", width, 2 * s["HEAD_A"]), ("bottom", low[Z], s["Z_HEAD"])]
        if name == "head_back":
            found.append(("top", high[Z], s["Z_HEAD_TOP"] - s["HEAD_TOP_INSET"]))
        return found
    if name == "visor":
        bottom, top = s.series("visor_front", 2)
        return [("width", width, s["VISOR_W"] - 2 * fit), ("height", height, top - bottom - 2 * fit)]
    if name == "mute_plunger":
        return [("bottom", low[Z], s["BOX_TOP"] + fit)]
    radii, middle = s.series("CAP_RADII", 3), s.series("cap_center", 3)
    if name == "cap":
        found = [("width", width, 2 * radii[X]), ("depth", depth, 2 * radii[Y])]
        return [*found, ("top", high[Z], middle[Z] + radii[Z])]
    if name == "cap_light":  # it fills the hollow of the cap, measured just above its own floor
        level = (middle[X], middle[Y], low[Z] + 0.3)
        inner, own = free_span(case.solid("cap"), level, X), hits(mesh, level, X)
        return [("width", own[-1] - own[0], inner[1] - inner[0] - 2 * fit)]
    raise ValueError(f"nothing is known about the size of {name}")


def check_size(case: Case, name: str) -> Iterator[Result]:
    found = measures(case, name)
    what, off = max(((what, abs(is_ - want)) for what, is_, want in found), key=lambda pair: pair[1])
    text = f"{', '.join(what for what, _, _ in found)} at most {off:.2f} mm off the source ({what})"
    yield result(off <= SIZE_TOLERANCE, f"size:{name}", text)


def check_wing_size(case: Case, side: str) -> Iterator[Result]:
    """Each wing by itself against the outline in the source, measured from its root."""
    s = case.source
    low, high = (corner - case.wing_root for corner in bounds(case.in_wing(case.parts[f"wing_{side}"], side)))
    size, half = s["WING_SIZE"], s["WING_T"] / 2
    outline = s.points("WING_OUTLINE")
    # The smooth curve goes a little beyond its points: the measured top may be up to 1 mm higher.
    top = float(high[Z]) - max(z for _, z in outline) * size
    found = [
        abs(float(high[X]) - max(x for x, _ in outline) * size),
        abs(float(low[Z]) - min(z for _, z in outline) * size),
        abs(float(low[Y]) + half),
        abs(float(high[Y]) - half),
        max(-top, top - 1.0, 0.0),
    ]
    text = f"tip, edges and thickness at most {max(found):.2f} mm off the source"
    yield result(max(found) <= SIZE_TOLERANCE, f"size:wing_{side}", text)


def check_mirror(case: Case, kind: str) -> Iterator[Result]:
    ends = np.array(bounds(mirrored_x(case.parts[f"{kind}_left"])))
    off = float(np.abs(ends - np.array(bounds(case.parts[f"{kind}_right"]))).max())
    text = f"left and right end at the same places within {off:.2f} mm; says nothing about their scale"
    yield result(off <= GAP_TOLERANCE, f"mirror:{kind}", text)


# Fits ----------------------------------------------------------------------
def check_overlaps(case: Case) -> Iterator[Result]:
    """No two solids may share space, bought parts included."""
    solids = {name: mesh for name, mesh in case.parts.items() if name in case.closed}
    solids |= {"bracket": case.bracket, "LED ring": case.led_ring}
    if case.box_problem:
        yield Result("open", "overlap:BOX-3", f"not checked: {case.box_problem}")
    else:
        solids["BOX-3"] = case.box3
    if case.bracket_problem:
        del solids["bracket"]
        yield Result("open", "overlap:bracket", f"not checked: {case.bracket_problem}")
    checked, wrong = 0, 0
    for (first, a), (second, b) in combinations(solids.items(), 2):
        if {first, second} == {"BOX-3", "bracket"}:
            continue  # the BOX-3 sits in the bracket's pocket, which the stand-in does not have
        checked += 1
        (a_low, a_high), (b_low, b_high) = bounds(a), bounds(b)
        if (a_low >= b_high).any() or (b_low >= a_high).any():
            continue
        for one, mesh in ((first, a), (second, b)):
            if one not in case.rays:
                case.rays[one] = all_rays(mesh, COARSE)
        shared = shared_length(case.rays[first], case.rays[second]) * COARSE**2
        if shared > 0:  # a few rays through a thin sliver say little about its volume
            shared = meeting(a, b, step=0.2, reach=0.0).overlap
        if shared > OVERLAP_ALLOWED:
            wrong += 1
            yield result(False, f"overlap:{first}/{second}", f"they share {shared:.1f} mm3")
    text = f"{checked} pairs of closed parts, {wrong} over {OVERLAP_ALLOWED} mm3 on the sampled rays"
    yield result(wrong == 0, "overlaps", text)
    for name in sorted(set(case.parts) - case.closed):
        yield Result("open", f"overlap:{name}", "not checked: its mesh is not closed")


@dataclass(frozen=True)
class Seat:
    """One place where a part sits in another one."""

    mesh: Mesh
    name: str = ""
    within: tuple[Mesh, Mesh] | None = None


def check_fit(
    key: str, seats: list[Seat], b: Mesh, axes: tuple[int, ...], wanted: float | None, use: str
) -> Iterator[Result]:
    """A sliding or glued joint, on both sides of each axis across it and for each seat by itself.

    The narrowest place of each side may be neither tighter nor looser than the source says, and it must
    not be a mere point. How the gap widens elsewhere on that side is not judged.
    """
    good, texts = bool(seats), []
    for seat in seats:
        measured = []
        for axis in axes:
            for sign, free in zip("-+", sides(seat.mesh, b, axis, 0.25, 1.0, seat.within), strict=True):
                gap = float(free.min(initial=math.inf))
                area = float((free <= (gap if wanted is None else wanted) + GAP_TOLERANCE).sum()) * 0.25**2
                fits = gap > GAP_TOLERANCE if wanted is None else abs(gap - wanted) <= GAP_TOLERANCE
                good = good and math.isfinite(gap) and fits and area >= SEAT_AREA
                small = f" on only {area:.1f} mm2" if fits and area < SEAT_AREA else ""
                name = f"{sign}{'xyz'[axis]}"
                measured.append(f"{name} {gap:.2f}{small}" if math.isfinite(gap) else f"{name} nothing")
        texts.append(f"{seat.name}: {', '.join(measured)} mm" if seat.name else f"{', '.join(measured)} mm")
    text = "; ".join(texts)
    if wanted is None:
        if good:
            raise NotCheckable(f"{text}, but the source does not name the clearance ({use})")
        yield result(False, key, f"{text}: they touch or do not face each other on every side ({use})")
        return
    yield result(good, key, f"{text}, source {wanted:.2f} ({use})")


def inlays(mesh: Mesh) -> list[Seat]:
    """Each piece of a wing's inlays, in the frame of the wing. Every slot needs one of its own."""
    seats, centres = [], []
    for piece, _ in surface(mesh).pieces:
        low, high = bounds(piece)
        x, _, z = ((low + high) / 2).tolist()
        seats.append(Seat(piece, f"piece at x {x:.0f}, z {z:.0f}"))
        centres.append((x, z))
    if len(seats) != 2:
        raise ValueError(f"{len(seats)} instead of 2 inlays, one for each slot")
    if len(distinct(centres)) < len(centres):
        places = len(distinct(centres))
        raise ValueError(f"the {len(centres)} pieces share {places} place, so a slot has no inlay of its own")
    return seats


def fits(case: Case) -> Iterator[tuple[str, Callable[[], Iterable[Result]]]]:
    s = case.source

    def fit(a: str, b: str, axes: tuple[int, ...], gap: str, use: str, side: str = "") -> None:
        key = f"gap:{a}/{b}"

        def check() -> Iterator[Result]:
            first = case.solid(a)
            second = case.box3 if b == "BOX-3" else case.solid(b)
            if side:
                first, second = case.in_wing(first, side), case.in_wing(second, side)
            seats = inlays(first) if a.startswith("wing_glow") else [Seat(first)]
            # Some sources have it only as a difference of two radii inside their functions.
            yield from check_fit(key, seats, second, axes, s[gap] if s.has(gap) else None, f"{gap}, {use}")

        waiting.append((key, check))

    waiting: list[tuple[str, Callable[[], Iterable[Result]]]] = []
    fit("mute_plunger", "head_front", (X, Y), "PLUNGER_GUIDE_GAP", "the plunger slides in its guide")
    fit("cap", "mute_plunger", (X, Y), "PLUNGER_CAP_GAP", "glued")
    fit("visor", "head_front", (X, Z), "FIT", "glued")
    fit("cap_light", "cap", (Z,), "FIT", "glued")
    fit("torso", "BOX-3", (X, Y), "FIT", "the torso guides the BOX-3")
    for side in SIDES:
        fit(f"wing_{side}", "torso", (Y, Z), "FIT", "peg in its socket, glued", side)
        fit(f"wing_cover_{side}", f"wing_{side}", (X, Z), "FIT", "glued", side)
        fit(f"wing_glow_{side}", f"wing_{side}", (X, Z), "FIT", "glued", side)
    yield from waiting

    def pins() -> Iterator[Result]:
        gap = s["CAP_PIN_GAP"] if s.has("CAP_PIN_GAP") else s["FIT"] / 2  # as in cap() of the source
        far, cap = np.full(3, math.inf), case.solid("cap")
        middle = np.array([0.0, math.inf, math.inf])
        seats = [Seat(cap, "left pin", (-far, middle)), Seat(cap, "right pin", (-middle, far))]
        use = "the cap's pins slide in the head"
        yield from check_fit("gap:cap/head_back", seats, case.solid("head_back"), (X, Y), gap, use)

    yield "gap:cap/head_back", pins

    def seam(piece: str) -> Iterator[Result]:
        broken = [one for one in (piece, "cap") if one not in case.closed]
        if broken:
            raise NotCheckable(f"the mesh of {', '.join(broken)} is not closed")
        seats = [Seat(case.parts[piece])]
        yield from check_fit(f"gap:{piece}/cap", seats, case.parts["cap"], (X, Y), s["FIT"], "glued")

    for piece in case.cap_pieces:
        if piece != "cap":
            yield f"gap:{piece}/cap", partial(seam, piece)
    for name in ("head_front", "head_back", "visor"):
        yield f"room:{name}/BOX-3", partial(check_room, case, name)
    yield "room:mute_plunger/BOX-3", partial(check_plunger_room, case)


def check_room(case: Case, name: str) -> Iterator[Result]:
    """No printed part may come closer to the BOX-3 than planned. How far away it may be: check_hold."""
    found = meeting(case.solid(name), case.box3, step=0.25, reach=1.0)
    gap, fit = found.gap, case.source["FIT"]
    if found.overlap > 0:
        yield result(False, f"room:{name}/BOX-3", f"{found.overlap:.3f} mm3 overlap on the 0.25 mm grid")
        return
    if not math.isfinite(gap) and fit > 1:
        raise NotCheckable("the required gap exceeds the 1 mm search range")
    near = f"{gap:.2f} mm" if math.isfinite(gap) else "nothing within 1 mm"
    yield result(
        gap >= fit - GAP_TOLERANCE, f"room:{name}/BOX-3", f"{near}, at least {fit:.2f} by the source"
    )


def check_plunger_room(case: Case) -> Iterator[Result]:
    """At rest the plunger hangs above the BOX-3. Lying on it, it could press the button all the time."""
    wanted = case.source["FIT"]
    plunger = case.solid("mute_plunger")
    below, _ = sides(plunger, case.box3, Z, step=0.25, reach=1.0)
    gap = float(below.min(initial=math.inf))
    area = float((below <= wanted + GAP_TOLERANCE).sum()) * 0.25**2
    near = f"{gap:.2f} mm" if math.isfinite(gap) else "nothing within 1 mm"
    text = f"{near} above it on {area:.0f} mm2, source {wanted:.2f} give or take {GAP_TOLERANCE}"
    # A corner touching the top between rays also rules out a freely hanging tip.
    # STL stores single precision. A flush bottom can round up to the next representable coordinate.
    top = bounds(case.box3)[1][Z]
    clear = bounds(plunger)[0][Z] > max(top, float(np.float32(top)))
    good = clear and wanted > 0 and gap > 0 and abs(gap - wanted) <= GAP_TOLERANCE and area >= SEAT_AREA
    yield result(good, "room:mute_plunger/BOX-3", text)


# The maker's numbers --------------------------------------------------------
def check_bracket_size(case: Case) -> Iterator[Result]:
    s = case.source
    wrong = maker.bracket_problem(s["BRACKET_W"], s["BRACKET_D"], s["BRACKET_H"])
    text = wrong or "the stand-in is as wide, deep and high as the maker's, without board and plugs"
    yield result(not wrong, "maker:bracket size", text)


def check_bracket_depth(case: Case) -> Iterator[Result]:
    sink = case.source["BOX_SINK"]
    actual = float(case.bracket_top - bounds(case.box3)[0][Z])
    text = f"BOX-3 depth {sink:.1f} mm declared, {actual:.1f} placed, about {maker.BOX_IN_BRACKET} expected"
    yield result(maker.seat_fits(sink, actual), "maker:BOX-3 in bracket", text)


def through_wall(mesh: Mesh, front: float, back: float, z: float) -> bool:
    """Test the template in the middle and the usable passages through the whole thickness."""
    half = maker.BRACKET_HOLES_APART / 2
    width, height = maker.BRACKET_OPENING
    lower = z - maker.BRACKET_OPENING_BELOW
    y = (front + back) / 2
    centres = [(-half, y, z), (half, y, z), (0.0, y, lower)]
    hole = (maker.BRACKET_HOLE, maker.BRACKET_HOLE)
    for at, spans in zip(centres, (hole, hole, (width, height)), strict=True):
        for axis, size in zip((X, Z), spans, strict=True):
            low, high = free_span(mesh, at, axis)
            if max(abs(low - at[axis] + size / 2), abs(high - at[axis] - size / 2)) > maker.TOLERANCE:
                return False

    window = (
        np.array([-width / 2, front, lower - height / 2]),
        np.array([width / 2, back, z + maker.BRACKET_HOLE / 2]),
    )
    x, up = blocked_places(mesh, Y, 0.1, window).T
    # Both M3 shanks, and the slot with two semicircles at the ends.
    holes = np.hypot(np.abs(x) - half, up - z)
    slot = np.hypot(np.maximum(np.abs(x) - (width - height) / 2, 0), up - lower)
    return not np.any((holes < M3_RADIUS) | (slot < height / 2 - maker.TOLERANCE))


def check_bracket_wall(case: Case) -> Iterator[Result]:
    """Find a common wall immediately behind the bracket, on both sides and above the slot."""
    key, half = "maker:bracket wall", maker.BRACKET_HOLES_APART / 2
    case.require_box()
    rear = float(bounds(case.bracket)[1][Y])
    z = case.bracket_top - maker.BRACKET_HOLES_BELOW_TOP
    for name in ("torso", "head_front", "head_back"):
        mesh = case.solid(name)
        spans = []
        for x in (-half, 0.0, half):
            depths = hits(mesh, (x, rear, z + maker.BRACKET_HOLE / 2 + 0.6), Y)
            for front, back in zip(depths[::2], depths[1::2], strict=True):
                if abs(front - rear) <= maker.TOLERANCE:
                    spans.append((front, back))
                    break
        if len(spans) != 3:
            continue
        front, back = min(a for a, _ in spans), max(b for _, b in spans)
        if max(a for a, _ in spans) >= min(b for _, b in spans):
            continue
        if through_wall(mesh, front, back, z):
            text = f"both M3 paths and the board opening through {name} at y {front:.2f}..{back:.2f}"
            yield result(True, key, text)
            return
    text = f"no upright wall behind the bracket with two through holes {2 * half:.0f} mm apart "
    yield result(False, key, text + "and a clear opening for the board below them")


BRACKET_CHECKS = {
    "maker:bracket size": check_bracket_size,
    "maker:BOX-3 in bracket": check_bracket_depth,
    "maker:bracket wall": check_bracket_wall,
}


def check_button(case: Case) -> Iterator[Result]:
    """The tip of the plunger must stand on the mute button only, not on the housing around it."""
    case.require_box()
    mesh = case.solid("mute_plunger")
    corners = mesh.reshape(-1, 3)
    bottom = corners[:, Z].min()
    tip = corners[corners[:, Z] < bottom + 0.05]
    wide, deep = maker.MUTE_BUTTON
    middle = case.box_y - maker.MUTE_BUTTON_FORWARD
    beside = float(np.abs(tip[:, X]).max()) - wide / 2
    front = middle - deep / 2 - float(tip[:, Y].min())
    behind = float(tip[:, Y].max()) - middle - deep / 2
    outside = np.hypot(corners[:, X] - tip[:, X].mean(), corners[:, Y] - tip[:, Y].mean())
    reach = np.hypot(tip[:, X] - tip[:, X].mean(), tip[:, Y] - tip[:, Y].mean()).max()
    collar = corners[outside > reach + 0.1][:, Z].min(initial=math.inf) - bottom
    over = max(beside, front, behind)
    text = (
        f"the tip reaches {max(over, 0):.1f} mm beyond the button and gets wider {collar:.1f} mm above it; "
    )
    yield result(over <= 0.1, "maker:mute button", text + "how far the button must go down is not known")


def check_side_buttons(case: Case) -> Iterator[Result]:
    """Nothing may lean on BOOT or RESET. Where they lie in the depth is not known, so all of it counts."""
    near = []
    low, high = bounds(case.box3)
    for name, below in maker.SIDE_BUTTONS.items():
        height = high[Z] - below
        if not low[Z] < height - 2 < height + 2 < high[Z] or high[Y] - low[Y] < 0.1:
            raise NotCheckable(f"no usable BOX-3 face at {name}")
        within = (np.array([low[X] - BUTTON_ROOM, low[Y], height - 2]), np.array([0, high[Y], height + 2]))
        for part in ("head_front", "head_back", "torso"):
            _, ends = material_ends(case.solid(part), X, 0.1, within)
            if len(ends):
                gap = low[X] - ends.max()
                where = f"{-gap:.2f} mm inside the BOX-3 at" if gap < 0 else f"{gap:.2f} mm from"
                near.append(f"{part} is {where} {name}")
    text = "; ".join(near) if near else f"no material within {BUTTON_ROOM:.0f} mm of BOOT or RESET"
    text += " on the 0.1 mm grid"
    yield result(not near, "maker:side buttons", text)


def on_bracket(case: Case, check: Callable[[], Iterable[Result]]) -> Iterator[Result]:
    """What was measured against a bracket that does not exist like that proves nothing."""
    for found in check():
        shelf = found.key in {"hole:bracket inserts", "screw:bracket", "tool:bracket screws"}
        if (case.bracket_problem or shelf) and found.status in ("ok", "note"):
            reason = case.bracket_problem or "the shelf uses vertical screws"
            text = f"only measured with a wrong stand-in for the bracket ({reason}): {found.text}"
            found = Result("open", found.key, text)
        yield found


def check_hold(case: Case, side: str) -> Iterator[Result]:
    """Something firmly attached must stand close to each side of the BOX-3 inside the head."""
    s = case.source
    axis, sign = {"left": (X, -1), "right": (X, 1), "front": (Y, -1), "back": (Y, 1)}[side]
    low, high = (corner.copy() for corner in bounds(case.box3))
    face = float(high[axis] if sign > 0 else low[axis])
    low[Z] = s["Z_HEAD"] + s["WALL"] + 3.0  # above the floor of the head, which only surrounds its foot
    limit, step, area = s["FIT"] + 0.1, 0.5, 0.0
    for name in ("head_front", "head_back", "visor"):
        case.solid(name)
        body = surface(case.parts[name]).body  # pieces that hang loose hold nothing
        found = crossings(body, axis, step, (low, high))
        away = sign * (found.depth - face)
        area += len(np.unique(found.ray[(away > -0.01) & (away <= limit)])) * step**2
    text = f"{area:.0f} mm2 of the head stand within {limit:.1f} mm of it"
    yield result(area >= HOLD_AREA, f"hold:BOX-3 {side}", text)


def round_path_blocked(
    mesh: Mesh, axis: int, centre: tuple[float, float], start: float, end: float, radius: float
) -> bool:
    """Check the whole axial interval on a grid across the specified disk, without a volume allowance."""
    if not 0 < radius <= BED or end <= start:
        raise ValueError("invalid passage")
    if radius < 0.05:
        raise NotCheckable("diameter below 0.1 mm is too small for the passage grid")
    window = (
        np.insert(np.array(centre) - radius, axis, start),
        np.insert(np.array(centre) + radius, axis, end),
    )
    places = blocked_places(mesh, axis, min(0.05, radius / 10), window)
    return bool(np.any(np.hypot(*(places - centre).T) < radius))


def require_shank(mesh: Mesh, x: float, y: float, start: float, end: float) -> None:
    """A hole with the right width in one section may still be blind or have a skin across it."""
    if round_path_blocked(mesh, Z, (x, y), start, end, M3_RADIUS):
        raise ValueError(f"blocked M3 path at x {x:.1f}, y {y:.1f} between z {start:.2f} and {end:.2f}")


def check_holes(case: Case, name: str) -> Iterator[Result]:
    """Width of the holes for screws and inserts, across x and y, at the places the source names."""
    s = case.source
    clear, insert = s["CLEAR_M3"], s["INSERT_M3"]
    holes: list[tuple[str, float, float, float]] = []
    wanted = clear if name.endswith("screws") else insert
    if name in ("base screws", "ring screws", "torso inserts"):
        part = name.split()[0]
        level = {"base": s["BASE_H"] / 2, "ring": s["Z_RING"] + 2, "torso": s["Z_TORSO"] + 2}[part]
        holes = [(part, x, y, level) for x, y in case.bolts]
    elif name == "head screws":
        torso = case.solid("torso")
        for x, y in case.head_screws.values():
            try:
                seat, top = head_seat(case, x, y)
            except MissingSeat as error:
                yield result(False, "hole:head screws", str(error))
                return
            require_shank(torso, x, y, seat, top)
            holes.append(("torso", x, y, (seat + top) / 2))
    elif name == "head inserts":
        for x, y in case.head_screws.values():
            holes.append(("head_front" if y < case.split else "head_back", x, y, s["Z_HEAD"] + 4))
    else:
        shelf = case.bracket_top - s["BRACKET_H"] - 1.0
        for side in (-1, 1):
            for offset in (-1, 1):
                x, y = side * s["BRACKET_SCREW_X"], case.box_y + offset * s["BRACKET_SCREW_OFFSET"]
                holes.append(("torso", x, y, shelf))
    widths = []
    for part, x, y, z in holes:
        mesh = case.solid(part)
        if name in ("base screws", "ring screws"):
            low_z, high_z = (float(corner[Z]) for corner in bounds(mesh))
            require_shank(mesh, x, y, low_z, high_z)
        for axis in (X, Y):
            low, high = free_span(mesh, (x, y, z), axis)
            widths.append(high - low)
    good = bool(widths) and max(abs(width - wanted) for width in widths) <= GAP_TOLERANCE
    text = f"{len(holes)} holes, {min(widths):.2f} to {max(widths):.2f} mm, source {wanted:.1f}"
    yield result(good, f"hole:{name}", text)


HOLES = ("base screws", "ring screws", "torso inserts", "head screws", "head inserts", "bracket inserts")


def check_base_screws(case: Case) -> Iterator[Result]:
    """Length of thread that the screws from below have in the torso."""
    places = distinct(case.bolts)
    angles = sorted(math.degrees(math.atan2(y, x)) for x, y in places)
    widest = max(
        (after - angle for angle, after in zip(angles, [*angles[1:], angles[0] + 360], strict=True)),
        default=360,
    )
    if len(places) < 3 or widest >= 180:
        text = f"{len(places)} different places with up to {widest:.0f} degrees between them, "
        yield result(False, "screw:base", text + "but it takes three that surround the middle")
        return
    s, length = case.source, case.bought("BASE_SCREW_LENGTH")
    grips, depths = [], []
    for x, y in case.bolts:
        beside = x + s["CLEAR_M3"] / 2 + 0.6  # on the ring the head of the screw rests on
        seat = min(depth for depth in hits(case.solid("base"), (beside, y, 0), Z) if depth > 1.0)
        grips.append(seat + length - s["Z_TORSO"])
        require_shank(case.solid("torso"), x, y, seat, seat + length)
        start = (x, y, s["Z_TORSO"] + 0.05)
        depths.append(bore_depth(case.solid("torso"), start, Z, 1, s["INSERT_M3"] + 0.5) + 0.05)
    text = f"M3x{length:.0f} reaches {min(grips):.1f} mm into insert holes {min(depths):.1f} mm deep"
    yield result(min(grips) >= 3.0 and max(grips) <= min(depths), "screw:base", text)


def head_seat(case: Case, x: float, y: float) -> tuple[float, float]:
    """Lower and upper faces of the top plate immediately inboard of the hole."""
    s = case.source
    beside = x - math.copysign(s["CLEAR_M3"] / 2 + 0.6, x)
    plate = hits(case.solid("torso"), (beside, y, 0), Z)
    if len(plate) < 2 or len(plate) % 2 or abs(plate[-1] - s["Z_HEAD"]) > GAP_TOLERANCE:
        raise MissingSeat(f"no measurable screw seat at x {x:.1f}, y {y:.1f}")
    return plate[-2], plate[-1]


def check_head_screws(case: Case) -> Iterator[Result]:
    """The same for each screw from the torso into the head. Each half needs one on the left and right."""
    problems = []
    for part, back in (("head_front", False), ("head_back", True)):
        places = distinct((x, y) for x, y in case.head_screws.values() if (y >= case.split) == back)
        if len(places) < 2 or not min(x for x, _ in places) < 0 < max(x for x, _ in places):
            problems.append(f"{part} has screws at {len(places)} different places")
    if problems:
        text = f"{', '.join(problems)}, but it takes one on the left and one on the right"
        yield result(False, "screw:head", text)
        return
    s, length = case.source, case.bought("HEAD_SCREW_LENGTH")
    grips, depths = [], []
    for x, y in case.head_screws.values():
        try:
            seat, top = head_seat(case, x, y)
        except MissingSeat as error:
            yield result(False, "screw:head", str(error))
            return
        grips.append(length - (top - seat))
        half = case.solid("head_front" if y < case.split else "head_back")
        for mesh in (case.solid("torso"), half):
            require_shank(mesh, x, y, seat, seat + length)
        start = (x, y, top + 0.05)
        depths.append(bore_depth(half, start, Z, 1, s["INSERT_M3"] + 0.5) + 0.05)
    text = f"M3x{length:.0f} reaches {min(grips):.1f} to {max(grips):.1f} mm into insert holes "
    text += f"{min(depths):.1f} to {max(depths):.1f} mm deep"
    good = all(3.0 <= grip <= depth for grip, depth in zip(grips, depths, strict=True))
    yield result(good, "screw:head", text)


def check_shelf(case: Case) -> Iterator[Result]:
    s = case.source
    under = (s["BRACKET_SCREW_X"] - 4, case.box_y, 0.0)
    top = case.bracket_top - s["BRACKET_H"]
    shelf = [depth for depth in hits(case.solid("torso"), under, Z) if depth < top + 0.1]
    if abs(shelf[-1] - top) > GAP_TOLERANCE:
        raise ValueError("nothing is right below the bracket")
    text = f"the shelf is {shelf[-1] - shelf[-2]:.1f} mm thick, so an insert may be no longer"
    yield Result("note", "screw:bracket", text)


# Assembly ------------------------------------------------------------------
UPWARDS, DOWNWARDS, FRONTWARDS, BACKWARDS = (Z, 1), (Z, -1), (Y, -1), (Y, 1)
OUTWARDS = (X, 1)  # only in the frame of a wing
ANY_WAY = [(axis, sign) for axis in (X, Y, Z) for sign in (-1, 1)]


def paths(case: Case) -> Iterator[tuple[str, Callable[[], Iterable[Result]]]]:
    """Each part must leave its place in a straight line, which is how it gets there. Only the bracket may
    come along another way, see check_bracket_path.

    The order is the one in the README: the head goes on before the wings, whose way out is therefore
    checked against the head, and not the other way round.
    """
    table: list[tuple[str, str, list[tuple[int, int]], str, str]] = [
        ("ring", "base", [UPWARDS], "from above", ""),
        ("torso", "ring", [UPWARDS], "from above", ""),
        ("BOX-3", "torso", [UPWARDS], "from above", ""),
        ("head_front", "BOX-3", [UPWARDS], "from above", ""),
        ("head_back", "BOX-3", [BACKWARDS], "from behind", ""),
        ("head_back", "head_front", [BACKWARDS], "from behind", ""),
        ("visor", "head_front", [FRONTWARDS], "from the front", ""),
        ("mute_plunger", "head_front", [DOWNWARDS], "from inside", ""),
    ]
    for piece in case.cap_pieces:
        table += [(piece, half, [UPWARDS], "from above", "") for half in ("head_front", "head_back")]
        table.append(("cap_light", piece, ANY_WAY, "from any side", ""))
    table += [(a, b, ANY_WAY, "from any side", "") for a, b in combinations(case.cap_pieces, 2)]
    for side in SIDES:
        for fixed in ("torso", "head_front", "head_back"):
            table.append((f"wing_{side}", fixed, [OUTWARDS], "from outside", side))
        for kind in ("wing_glow", "wing_cover"):
            table.append((f"{kind}_{side}", f"wing_{side}", [BACKWARDS], "from behind", side))
    for row in table:
        yield f"path:{row[0]}/{row[1]}", partial(check_path, case, *row)
    yield "path:bracket/torso", partial(on_bracket, case, partial(check_bracket_path, case))


def check_path(
    case: Case, name: str, fixed: str, ways: list[tuple[int, int]], how: str, side: str
) -> Iterator[Result]:
    # One piece of a split cap counts alone, so it does not go through case.solid("cap").
    broken = [one for one in (name, fixed) if one != "BOX-3" and one not in case.closed]
    if broken:
        raise NotCheckable(f"the mesh of {', '.join(broken)} is not closed")
    a, b = (case.box3 if one == "BOX-3" else case.parts[one] for one in (name, fixed))
    if side:
        a, b = case.in_wing(a, side), case.in_wing(b, side)
    in_the_way = min(obstruction(a, b, axis, sign, step=0.4) for axis, sign in ways)
    text = f"{how}: {in_the_way:.2f} mm2 of {fixed} in the way on the 0.4 mm grid, limit below 1 mm2"
    yield result(in_the_way < 1, f"path:{name}/{fixed}", text)


def check_bracket_path(case: Case) -> Iterator[Result]:
    """Along the way in the source if it gives one. Otherwise only straight ways are tried."""
    torso = case.solid("torso")
    if case.source.has("BRACKET_WAY"):
        yield check_bracket_way(case, torso)
        return
    above, below = (obstruction(case.bracket, torso, Z, sign) for sign in (1, -1))
    if min(above, below) >= 1:
        text = (
            f"straight from above {above:.0f} mm2 of the torso are in the way, from below {below:.0f} mm2, "
        )
        raise NotCheckable(text + "and the source gives no other way as BRACKET_WAY")
    text = f"least obstruction from above or below {min(above, below):.2f} mm2 on the 0.5 mm grid"
    yield result(True, "path:bracket/torso", text)


def check_bracket_way(case: Case, torso: Mesh) -> Result:
    """The whole way of the bracket from outside to its place, against the mesh of the torso."""
    s, key = case.source, "path:bracket/torso"
    size = (s["BRACKET_W"], s["BRACKET_D"], s["BRACKET_H"])
    if min(size) < 1:
        raise ValueError(f"a bracket of {' x '.join(f'{one:g}' for one in size)} mm")
    way = s.places("BRACKET_WAY")
    if not PLACES[0] <= len(way) <= PLACES[1]:
        return result(False, key, f"BRACKET_WAY has {len(way)} places instead of {PLACES[0]} to {PLACES[1]}")
    if any(max(map(abs, place[:3])) > FARTHEST or abs(place[3]) > 360 for place in way):
        text = f"BRACKET_WAY goes further than {FARTHEST:.0f} mm or turns more than 360 degrees"
        return result(False, key, text)
    around, (low, high) = motion.half_extent(size, way[0][3]), bounds(torso)
    first = np.array(way[0][:3])
    if max((low - first - around).max(), (first - around - high).max()) < 0:
        return result(False, key, "BRACKET_WAY does not start outside the torso")
    mounted = (0.0, case.box_y, case.bracket_top - size[Z] / 2, 0.0)
    off = max(abs(a - b) for a, b in zip(way[-1][:3], mounted[:3], strict=True))
    if off > GAP_TOLERANCE or abs(way[-1][3]) > 0.01:
        text = f"BRACKET_WAY ends {off:.2f} mm and {abs(way[-1][3]):.2f} degrees off the bracket's place"
        return result(False, key, text)
    try:  # the last bit, from the end in the source to the place all other checks use, counts as well
        found = motion.follow(torso, size, [*way, mounted])
    except motion.TooMuchWork as error:
        raise NotCheckable("BRACKET_WAY takes too long to follow") from error
    what = f"a plain box of {' x '.join(f'{one:g}' for one in size)} mm without plugs"
    if found.hit:
        x, y, z, tilt = found.hit.place
        start, last = found.hit.stretch + 1, len(way)
        between = f"places {start} and {start + 1}" if start < last else f"place {last} and the mounted one"
        text = f"{what} hits the torso between {between} of "
        text += (
            f"BRACKET_WAY, {found.hit.depth:.2f} mm deep at ({x:.1f}, {y:.1f}, {z:.1f}), {tilt:.1f} degrees"
        )
        return result(False, key, text)
    room = ", ".join(f"{math.floor(air * 100) / 100:.2f}" for air in found.air[: len(way) - 1])
    text = (
        f"{what} gets in along BRACKET_WAY, with at least {room} mm of room on its {len(way) - 1} stretches "
    )
    return result(True, key, text + f"(counted up to {motion.PLENTY:.0f} mm, the last one ends on the shelf)")


def check_driver(case: Case, name: str) -> Iterator[Result]:
    """Room for a straight 6 mm screwdriver from below to a screw between torso and head."""
    s, torso = case.source, case.solid("torso")
    x, y = case.head_screws[name]
    top, _ = head_seat(case, x, y)
    bottom = min(float(bounds(part)[0][Z]) for part in (torso, case.bracket, case.box3))
    floor = s["Z_TORSO"] + 8  # splits the report only
    sections = [
        ("the torso's floor", torso, bottom, floor),
        ("the shelf or other parts inside the torso", torso, floor, top),
        ("the bracket", case.bracket, bottom, top),
        ("the BOX-3", case.box3, bottom, top),
    ]
    blocking = [
        what for what, mesh, low, high in sections if round_path_blocked(mesh, Z, (x, y), low, high, 3.0)
    ]
    text = f"6 mm shaft up to the seat at z {top:.2f}, 0.05 mm grid: "
    text += f"blocked by {', '.join(blocking)}" if blocking else "no obstruction found"
    yield result(not blocking, f"tool:{name} head screw", text)


def check_bracket_driver(case: Case) -> Iterator[Result]:
    s = case.source
    low, high = case.bracket_top + 1, s["Z_HEAD"] + 5
    blocked = 0.0
    for x in (-s["BRACKET_SCREW_X"], s["BRACKET_SCREW_X"]):
        for offset in (-s["BRACKET_SCREW_OFFSET"], s["BRACKET_SCREW_OFFSET"]):
            driver = cylinder((x, case.box_y + offset, (low + high) / 2), 2.0, high - low)
            blocked = max(blocked, meeting(driver, case.solid("torso"), step=0.25, reach=0.0).overlap)
    text = f"{blocked:.0f} mm3 of the torso in the way of a 4 mm screwdriver from above"
    yield result(blocked < 1, "tool:bracket screws", text)


def check_pins(case: Case) -> Iterator[Result]:
    """Each dowel needs a hole for half its length in both halves of the head, and room beside the BOX-3."""
    thick, length = case.bought("DOWEL_D"), case.bought("DOWEL_LENGTH")
    places = case.source.points("dowels")
    if len(distinct(places)) < 2:
        raise ValueError("the source has fewer than two dowels at different places")
    split, problems, depths = case.split, [], []
    for x, z in places:
        pin = cylinder((x, split, z), thick / 2, length, axis=Y)
        shared = meeting(pin, case.box3, step=0.1, reach=0.0).overlap
        if shared >= 1:
            problems.append(f"{shared:.0f} mm3 of the one at x {x:.0f} are inside the BOX-3")
        for half, sign in (("head_front", -1), ("head_back", 1)):
            mesh, start = case.solid(half), (x, split + sign * 0.05, z)
            narrow = max(high - low for low, high in (free_span(mesh, start, axis) for axis in (X, Z)))
            inside = np.isfinite(narrow) and narrow >= thick
            depths.append(bore_depth(mesh, start, Y, sign, thick + 0.6) + 0.05 if inside else 0.0)
            body = surface(mesh).body
            held = max(high - low for low, high in (free_span(body, start, axis) for axis in (X, Z)))
            if inside and held > narrow + 0.1:  # the hole is gone with the pieces that hang loose
                problems.append(f"its hole at x {x:.0f} is in a loose piece of {half}")
            if depths[-1] < length / 2 - GAP_TOLERANCE:
                problems.append(f"its hole in {half} is {depths[-1]:.1f} mm deep at x {x:.0f}")
                continue
            shared = meeting(pin, mesh, step=0.1, reach=0.0).overlap
            if shared > OVERLAP_ALLOWED:  # the hole is wide and deep enough, but beside the dowel
                problems.append(f"{shared:.1f} mm3 of the one at x {x:.0f} are inside the wall of {half}")
    text = f"{len(places)} pins of {thick:.0f} x {length:.0f} mm need {length / 2:.0f} mm in each half: "
    text += "; ".join(problems) if problems else f"holes are at least {min(depths):.1f} mm deep"
    yield result(not problems, "pins:head", text)


def check_travel(case: Case) -> Iterator[Result]:
    """How far the cap can be pressed. Whether that is enough depends on the real button."""
    rest = float(bounds(case.parts["mute_plunger"])[0][Z] - bounds(case.box3)[1][Z])
    travel = min(drop(case.solid("cap"), case.solid(half)) for half in ("head_front", "head_back"))
    text = f"the cap moves {travel:.2f} mm down until it touches the head, the plunger starts {rest:.2f} mm "
    text += f"above the BOX-3: {travel - rest:.2f} mm are left to press a button that is level with the top"
    yield Result("note" if travel > rest else "FAIL", "mute:travel", text)


def check_wires(case: Case, step: float = 0.1) -> Iterator[Result]:
    """The wires of the cap's light come down inside the plunger and need a way out at its side."""
    plunger = case.solid("mute_plunger")
    x, y = case.source.series("mute_xy", 2)
    low, high = (float(corner[Z]) for corner in bounds(plunger))
    best: tuple[int, int, list[float]] = (Y, 1, [])
    for axis in (X, Y):
        for sign in (-1, 1):
            run: list[float] = []
            for height in np.arange(low + step, high - 0.2, step):
                middle = (x, y)[axis]
                way = [d for d in hits(plunger, (x, y, float(height)), axis) if sign * (d - middle) > 0]
                run = [*run, float(height)] if not way else []
                if len(run) > len(best[2]):
                    best = (axis, sign, run)
    axis, sign, run = best
    if not run:
        raise ValueError("the plunger has no opening at its side")
    above = (x, y, run[-1] + 0.5)
    spans = [free_span(plunger, above, across) for across in (X, Y)]
    bore = min(right - left for left, right in spans)
    if not math.isfinite(bore) or bore <= 0:
        raise NotCheckable("cannot measure the wire bore above the opening")
    specified = case.source.has("WIRES_D")
    wire = case.source["WIRES_D"] if specified else bore
    if not 0 < wire <= bore:
        raise ValueError(f"bundle diameter {wire:g} mm must be positive and fit a {bore:.3f} mm bore")
    radius = max(abs(depth - (x, y)[axis]) for depth in hits(plunger, above, axis))
    reach = radius + wire
    others = [case.solid(name) for name in ("head_front", "head_back", "cap")]
    start = (x, y)[axis]
    first, last = sorted((start, start + sign * reach))
    free = False
    for height in run:
        across = ((y, x)[axis], height)
        if any(round_path_blocked(part, axis, across, first, last, wire / 2) for part in (plunger, *others)):
            continue
        if not any(
            round_path_blocked(part, Z, (x, y), height, high, wire / 2) for part in (plunger, *others)
        ):
            free = True
            break
    size = run[-1] - run[0] + step
    text = f"longest sampled opening {size:.1f} mm high at the {'+' if sign > 0 else '-'}{'xyz'[axis]} side, "
    text += f"{wire:.3f} mm {'bundle' if specified else 'bore gauge'}, {reach:.2f} mm side path: "
    text += "both straight legs clear on the grid" if free else "blocked at every sampled height"
    yield result(free, "mute:wires", text + ", bend and further routing untested")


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


def check_microphones(case: Case) -> Iterator[Result]:
    """The straight way from in front of the head up to the glass of the BOX-3."""
    s, width = case.source, case.bought("MIC_D")
    port = float(bounds(case.box3)[1][Z]) - s["MIC_FROM_TOP"]
    far = float(min(bounds(case.parts[part])[0][Y] for part in ("visor", "head_front"))) - 5
    near = case.box_front
    blocked, margin = [], math.inf
    for x in (-s["MIC_X"], s["MIC_X"]):
        for part in ("visor", "head_front"):
            if round_path_blocked(case.solid(part), Y, (x, port), far, near, width / 2):
                blocked.append(f"{part} at x {x:.1f}")
        for axis in (X, Z):
            at = (x, case.box_front - s["FIT"] - 0.1, port)
            low, high = free_span(case.solid("visor"), at, axis)
            margin = min(margin, at[axis] - low - width / 2, high - at[axis] - width / 2)
    text = f"blocked by {', '.join(blocked)}" if blocked else "no obstruction found on the 0.05 mm grid"
    yield result(not blocked and margin > 0, "open:microphones", f"{text}, {margin:.1f} mm visor margin")


def check_sound(case: Case, step: float = 0.25) -> Iterator[Result]:
    """The opening from the head into the torso must not be smaller than the grille it leads to."""
    case.require_box()
    s = case.source
    width, depth, back = s["SOUND_W"], s["SOUND_D"], s["SOUND_BACK"]
    if not (0 < width <= s["BOX_W"] <= FARTHEST and 0 < depth / 2 < back < FARTHEST):
        raise ValueError("invalid dimensions of the sound opening")
    if min(s["TORSO_PLATE"], s["WALL"]) <= 0:
        raise ValueError("invalid thickness at the opening")
    grille = grille_area(case)
    middle = case.box_back + back
    cover = box((0, middle, 0), (width, depth, 1))
    window = bounds(cover)
    window[0][Z], window[1][Z] = s["Z_HEAD"] - s["TORSO_PLATE"], s["Z_HEAD"] + s["WALL"]
    # Free rays outside the body are not a passage. Locate the rim on both sides of the joint.
    for part, dz in (("torso", -s["TORSO_PLATE"] / 2), ("head_back", s["WALL"] / 2)):
        # A thinner plate in the source must never shorten the path through the exported rim.
        for side in (-1, 1):
            rim = (side * (width / 2 + 0.6), middle + depth / 3, 0.0)
            faces = hits(case.solid(part), rim, Z)
            if len(faces) < 2 or len(faces) % 2:
                raise ValueError(f"no measurable thickness at the sound opening in {part}")
            if part == "torso":
                window[0][Z] = min(window[0][Z], faces[-2])
            else:
                window[1][Z] = max(window[1][Z], faces[1])
        for axis in (X, Y):
            # The head screw bosses project into the middle of the slot. Look near its back edge
            # for the full width. Their material still counts against the clear area below.
            at = (0.0, middle + (depth / 3 if axis == X else 0), s["Z_HEAD"] + dz)
            span = free_span(case.solid(part), at, axis)
            errors = [abs(end - corner[axis]) for end, corner in zip(span, window, strict=True)]
            if max(errors) > SIZE_TOLERANCE:
                raise ValueError(f"no matching rim of the sound opening in {part} along {'xy'[axis]}")
    taken = [blocked_rays(case.solid(name), Z, step, window) for name in ("torso", "head_front", "head_back")]
    open_ = np.setdiff1d(crossings(cover, Z, step, window).ray, np.concatenate(taken))
    places = ray_places(open_, step)
    for screw in case.head_screws.values():  # their holes are closed by the screws
        places = places[np.hypot(*(places - np.array(screw)).T) > s["CLEAR_M3"] / 2 + 0.5]
    area = len(places) * step**2
    text = f"{area:.0f} mm2 lead from the head into the torso, {grille:.0f} mm2 of the grille are open"
    yield result(area >= grille > 0, "open:sound", text)


def grille_area(case: Case, step: float = 0.1) -> float:
    s = case.source
    half_width, half_height, _ = s.series("GRILLE", 3)
    middle = s["Z_TORSO"] + s["TORSO_H"] * s["GRILLE_HEIGHT"]
    window = (
        np.array([-half_width - 2, -math.inf, middle - half_height - 2]),
        np.array([half_width + 2, math.inf, middle + half_height + 2]),
    )
    found = crossings(case.solid("torso"), Y, step, window)
    # Only the wall counts, not the shelf of the bracket behind it, which is 3 mm wider than the bracket.
    wall = np.unique(found.ray[found.depth < case.box_y - s["BRACKET_D"] / 2 - 3.2])
    cover = box((0, 0, middle), (2 * half_width + 9, 1, 2 * half_height + 9))
    x, z = ray_places(np.setdiff1d(crossings(cover, Y, step, window).ray, wall), step).T
    inside = (x / (half_width + 1.2)) ** 2 + ((z - middle) / (half_height + 1.2)) ** 2 <= 1
    beside = float((~inside).sum()) * step**2
    if beside > 1.0:  # then a part of it is not counted, and too small a grille passes too easily
        raise ValueError(f"{beside:.0f} mm2 of the grille are open beside its place in the source")
    return float(inside.sum()) * step**2


def check_breakout(case: Case) -> Iterator[Result]:
    """The slot for the USB-C breakout at the back of the base, found by looking through it."""
    base = case.solid("base")
    edge = float(bounds(base)[1][Y])
    heights = [
        z for z in np.arange(1.0, case.source["BASE_H"] - 1, 0.5) if hits(base, (0, 0, z), Y)[-1] < edge - 9
    ]
    if not heights:
        raise ValueError("no slot at the back of the base")
    z = float(heights[len(heights) // 2])
    column = hits(base, (0, 0, z), Y)[-1]
    low, high = free_span(base, (0, edge - 2, z), X)
    bottom, top = free_span(base, (0, edge - 2, z), Z)
    if not all(math.isfinite(wall) for wall in (low, high, bottom, top)):
        raise ValueError("the slot at the back of the base has no edge")
    walls = [depth for depth in hits(base, (high + 1.5, 0, z), Y) if depth > 0]
    text = f"slot {high - low:.1f} x {top - bottom:.1f} mm, {walls[-2] - column:.1f} mm from the wall to the "
    yield Result("note", "room:USB-C breakout", text + "screw column right behind it")


def check_bracket_room(case: Case) -> Iterator[Result]:
    s, torso = case.source, case.solid("torso")
    middle = case.bracket_top - s["BRACKET_H"] / 2
    left, right = free_span(torso, (0, case.box_y, middle), X)
    ahead, behind = free_span(torso, (0, case.box_y, middle), Y)
    if not all(math.isfinite(wall) for wall in (left, right, ahead, behind)):
        raise ValueError("the torso does not surround the bracket")
    beside = (right - left - s["BRACKET_W"]) / 2
    text = f"{beside:.1f} mm on each side, {case.box_y - s['BRACKET_D'] / 2 - ahead:.1f} mm in front and "
    text += f"{behind - case.box_y - s['BRACKET_D'] / 2:.1f} mm behind it for plugs and wires"
    yield Result("note", "room:bracket", text)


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


def lying(case: Case, name: str) -> Mesh:
    """The part as it lies on the bed. PRINT_ROTATION in the source wins over the table above."""
    kind, _, side = name.rpartition("_") if name.endswith(SIDES) else (name, "", "")
    if case.source.has("PRINT_ROTATION"):
        table = case.source.value("PRINT_ROTATION")
        if isinstance(table, dict) and name in table:
            mesh = case.parts[name]
            for axis, degrees in table[name]:
                mesh = turned(mesh, rotation("XYZ".index(axis), float(degrees)))
            return mesh
    if kind not in ORIENTATION:
        raise NotCheckable("neither this check nor PRINT_ROTATION in the source says how it lies on the bed")
    return turned(case.in_wing(case.parts[name], side) if side else case.parts[name], ORIENTATION[kind])


def on_bed(mesh: Mesh) -> OnBed:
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


def check_orientation(case: Case, name: str) -> Iterator[Result]:
    found = on_bed(lying(case, name))
    text = (
        " x ".join(f"{value:.0f}" for value in found.size)
        + f" mm on a bed of {BED:.0f} mm, {found.contact:.0f} mm2 touch it, "
    )
    text += f"{found.ceilings:.0f} mm2 of level and {found.steep:.0f} mm2 of steep ceilings"
    if name not in case.closed:
        raise NotCheckable(f"{text}; but the mesh is not closed, so surfaces are missing")
    yield result(max(found.size) <= BED, f"print:{name}", text)


def checks(case: Case) -> Iterator[tuple[str, Callable[[], Iterable[Result]]]]:
    """All checks of the assembly, each one on its own."""
    if case.box_problem:
        yield "maker:BOX-3 size", lambda: [result(False, "maker:BOX-3 size", case.box_problem)]
    for key, check in BRACKET_CHECKS.items():
        yield key, partial(check, case)
    yield "maker:mute button", partial(check_button, case)
    yield "maker:side buttons", partial(check_side_buttons, case)
    yield "place:BOX-3", partial(check_place, case)
    for name in REQUIRED:
        if not name.startswith("wing"):
            yield f"size:{name}", partial(check_size, case, name)
    for side in SIDES:
        yield f"size:wing_{side}", partial(check_wing_size, case, side)
    for kind in ("wing", "wing_cover", "wing_glow"):
        yield f"mirror:{kind}", partial(check_mirror, case, kind)
    yield "overlaps", partial(check_overlaps, case)
    yield from fits(case)
    for side in ("left", "right", "front", "back"):
        yield f"hold:BOX-3 {side}", partial(check_hold, case, side)
    for name in HOLES:
        one = partial(check_holes, case, name)
        yield f"hole:{name}", partial(on_bracket, case, one) if name == "bracket inserts" else one
    yield "screw:base", partial(check_base_screws, case)
    yield "screw:head", partial(check_head_screws, case)
    yield "screw:bracket", partial(on_bracket, case, partial(check_shelf, case))
    try:
        screws = list(case.head_screws)
    except ValueError:
        screws = []  # hole:head screws and screw:head report it
    for name in screws:
        yield f"tool:{name} head screw", partial(on_bracket, case, partial(check_driver, case, name))
    yield "tool:bracket screws", partial(on_bracket, case, partial(check_bracket_driver, case))
    yield "pins:head", partial(check_pins, case)
    yield "mute:travel", partial(check_travel, case)
    yield "mute:wires", partial(check_wires, case)
    yield "open:microphones", partial(check_microphones, case)
    yield "open:sound", partial(check_sound, case)
    text = "not checked: whether the sound gets from the speaker to the opening behind the BOX-3"
    yield "path:speaker/torso", lambda: [Result("open", "path:speaker/torso", text)]
    yield "room:USB-C breakout", partial(check_breakout, case)
    yield "room:bracket", partial(on_bracket, case, partial(check_bracket_room, case))
    yield from paths(case)
    for name in case.parts:
        yield f"print:{name}", partial(check_orientation, case, name)


def check_pieces(source: Source, names: list[str]) -> Iterator[Result]:
    """The source may say how many pieces a part has, but not decide what the case needs."""
    table = source.value("PART_PIECES")
    if not isinstance(table, dict):
        raise Unreadable(f"PART_PIECES in {source.name} is no table")
    wrong = [
        f"{name} {table[name]} instead of {PIECES.get(name, 1)}"
        for name in names
        if name in table and table[name] != PIECES.get(name, 1)
    ]
    text = (
        f"other numbers of pieces than the case needs: {', '.join(wrong)}" if wrong else "as the case needs"
    )
    yield result(not wrong, "source:PART_PIECES", text)


def check(folder: Path, source_file: Path) -> list[Result]:
    try:
        source = Source(source_file)
        names = source.parts
    except (OSError, UnicodeError, Unreadable) as error:
        return [result(False, "source", str(error))]
    absent = sorted(set(REQUIRED) - set(names))
    text = f"{source.name} lists {len(names)} parts"
    text += f", without {', '.join(absent)}" if absent else ", all that the case needs"
    results = [result(not absent, "source", text)]
    if source.has("PART_PIECES"):
        results += guarded("source:PART_PIECES", partial(check_pieces, source, names))
    results += guarded("origin", partial(check_origin, folder, source))
    parts, files = check_files(folder, names)
    results += files
    closed, rays = set(), {}
    for name, mesh in parts.items():
        rays[name] = all_rays(mesh, COARSE)
        about = check_mesh(name, mesh, PIECES.get(name, 1), rays[name])
        results += about
        if about[0].status == "ok":
            closed.add(name)
    if set(parts) != set(names) or absent:
        return [*results, result(False, "assembly", "not checked, because parts are missing")]
    try:
        case = Case(source, parts, closed, rays)
    except ValueError as error:
        return [*results, result(False, "assembly", f"not checked: {error}")]
    for key, one in checks(case):
        results += guarded(key, one)
    return results


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the print files of the case offline.")
    parser.add_argument(
        "--print", dest="folder", type=Path, default=HERE / "print", help="folder with the files"
    )
    parser.add_argument(
        "--source", type=Path, default=HERE / "pebbo_case.py", help="the source of these files; it is not run"
    )
    options = parser.parse_args(arguments)
    results = check(options.folder, options.source)
    for found in results:
        print(f"{found.status:4}  {found.key:34} {found.text}")
    count = {
        status: sum(found.status == status for found in results) for status in ("ok", "FAIL", "open", "note")
    }
    print(
        f"{len(results)} results: {count['ok']} ok, {count['FAIL']} failed, {count['open']} open, "
        f"which means not checked, {count['note']} notes. Digital model only, no printed part was measured."
    )
    return 1 if count["FAIL"] else 3 if count["open"] else 0


if __name__ == "__main__":
    sys.exit(main())
