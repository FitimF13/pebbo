"""The offline check of the printed case, on synthetic solids and on the supplied files.

The supplied files are known to be unfit for printing. These tests pass because the check says so, not
because the parts are good: run hardware/case/check_print.py for the state of the parts.
"""

import re
import shutil
import sys
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any

import check_print
import meshes
import motion
import numpy as np
import pytest
from case_source import Source, Unreadable
from check_print import Case, Result

HARDWARE = Path(__file__).parents[2] / "hardware"
CASE = HARDWARE / "case"
SOURCE = CASE / "pebbo_case.py"
PRINT_LIST = (HARDWARE / "print-list.md").read_text(encoding="utf-8")
SUPPLIED = {name: meshes.read_stl(CASE / "print" / f"{name}.stl") for name in Source(SOURCE).parts}
OPEN_MESH = "wing_cover_right"


def with_status(results: list[Result], status: str) -> set[str]:
    return {found.key for found in results if found.status == status}


def failed(results: list[Result]) -> set[str]:
    return with_status(results, "FAIL")


def write_stl(path: Path, mesh: Any) -> None:
    record = np.dtype([("normal", "<f4", 3), ("corners", "<f4", (3, 3)), ("attribute", "<u2")])
    rows = np.zeros(len(mesh), dtype=record)
    rows["corners"] = mesh
    path.write_bytes(bytes(80) + len(mesh).to_bytes(4, "little") + rows.tobytes())


Changed = Callable[..., Case]


@pytest.fixture
def changed(tmp_path: Path) -> Changed:
    """The supplied case with other parts, other text in its source, or more numbers at its end."""

    def build(
        parts: dict[str, Any] | None = None, edits: dict[str, str] | None = None, more: str = ""
    ) -> Case:
        text = SOURCE.read_text(encoding="utf-8")
        for old, new in (edits or {}).items():
            assert text.count(old) == 1, old
            text = text.replace(old, new)
        path = tmp_path / "changed.py"
        path.write_text(f"{text}\n{more}\n", encoding="utf-8")
        return Case(Source(path), SUPPLIED | (parts or {}), set(SUPPLIED | (parts or {})) - {OPEN_MESH})

    return build


def run(case: Case, *keys: str) -> dict[str, Result]:
    """Only the checks with these names."""
    known = dict(check_print.checks(case))
    return {found.key: found for key in keys for found in check_print.guarded(key, known[key])}


def status(case: Case, key: str) -> str:
    return run(case, key)[key].status


# Measuring -----------------------------------------------------------------
def test_a_closed_solid_passes() -> None:
    for solid, volume in (
        (meshes.box((1, 2, 3), (10, 20, 30)), 6000.0),
        (meshes.cylinder((0, 0, 0), 5, 10, axis=1, sides=400), np.pi * 250),
    ):
        assert meshes.volume(solid) == pytest.approx(volume, rel=1e-3)
        assert [found.status for found in check_print.check_mesh("part", solid)] == ["ok", "ok"]


def test_a_closed_void_is_no_loose_piece() -> None:
    hollow = np.concatenate([meshes.box((0, 0, 0), (10, 10, 10)), meshes.box((0, 0, 0), (6, 6, 6))[:, ::-1]])
    assert failed(check_print.check_mesh("part", hollow)) == set()


@pytest.mark.parametrize(
    ("mesh", "key"),
    [
        (meshes.box((0, 0, 0), (10, 10, 10))[1:], "mesh:part"),
        (meshes.box((0, 0, 0), (10, 10, 10))[:, ::-1], "mesh:part"),
        (
            np.concatenate([meshes.box((0, 0, 0), (10, 10, 10)), meshes.box((5, 5, 5), (10, 10, 10))]),
            "mesh:part",
        ),
        (
            np.concatenate([meshes.box((0, 0, 0), (10, 10, 10)), meshes.box((20, 0, 0), (5, 5, 5))]),
            "pieces:part",
        ),
    ],
    ids=["a hole", "inside out", "cuts itself", "a loose piece"],
)
def test_a_broken_solid_is_found(mesh: Any, key: str) -> None:
    assert key in failed(check_print.check_mesh("part", mesh))


def test_rims_and_wrong_neighbours_are_counted_apart() -> None:
    cube = meshes.box((0, 0, 0), (10, 10, 10))
    one_missing = meshes.surface(cube[1:])
    assert (one_missing.border, one_missing.disordered) == (3, 0)
    turned_over = cube.copy()
    turned_over[0] = turned_over[0][::-1]
    one_turned = meshes.surface(turned_over)
    assert (one_turned.border, one_turned.disordered) == (0, 3)


def test_too_few_pieces_are_named() -> None:
    results = check_print.check_mesh("part", meshes.box((0, 0, 0), (10, 10, 10)), pieces=2)
    assert [(found.status, found.text) for found in results[1:]] == [("FAIL", "1 instead of 2 pieces")]


def test_overlaps_and_gaps_have_the_right_size() -> None:
    block = meshes.box((0, 0, 0), (10, 10, 10))
    apart = meshes.meeting(block, meshes.box((10.3, 0, 0), (10, 10, 10)))
    assert apart.overlap == 0.0 and apart.gap == pytest.approx(0.3)
    touching = meshes.meeting(block, meshes.box((0, 10, 0), (10, 10, 10)))
    assert touching.overlap == 0.0 and touching.gap == pytest.approx(0.0)
    pushed_in = meshes.meeting(block, meshes.box((0, 0, 9), (10, 10, 10)))
    assert pushed_in.overlap == pytest.approx(100, rel=0.05)
    far = meshes.meeting(block, meshes.box((50, 0, 0), (10, 10, 10)))
    assert (far.overlap, far.gap) == (0.0, float("inf"))


def test_a_part_inside_a_closed_one_has_no_way_out() -> None:
    inlay = meshes.box((0, 0, 0), (4, 4, 4))
    closed = np.concatenate([meshes.box((0, 0, 0), (10, 10, 10)), meshes.box((0, 0, 0), (6, 6, 6))[:, ::-1]])
    ways = [(axis, sign) for axis in range(3) for sign in (-1, 1)]
    for axis, sign in ways:
        assert meshes.obstruction(inlay, closed, axis, sign) == pytest.approx(16, rel=0.3)
    floor = meshes.box((0, 0, -4), (10, 10, 2))
    assert [meshes.obstruction(inlay, floor, 2, sign) > 1 for sign in (-1, 1)] == [True, False]


def test_the_depth_of_a_hole_ends_where_its_wall_does() -> None:
    def drilled(length: float) -> Any:
        hole = meshes.cylinder((0, 0, 10 - length / 2), 1.6, length)
        return np.concatenate([meshes.box((0, 0, 0), (20, 20, 20)), hole[:, ::-1]])

    assert meshes.bore_depth(drilled(6), (0, 0, 9.9), 2, -1, 4) == pytest.approx(5.9)
    # Below a hole of 1 mm, the space is wide: no wall holds a screw there.
    plate = np.concatenate([meshes.box((0, 0, 0), (20, 20, 1)), meshes.cylinder((0, 0, 0), 1.6, 1)[:, ::-1]])
    floor = np.concatenate([plate, meshes.box((0, 0, -20), (20, 20, 1))])
    assert meshes.bore_depth(floor, (0, 0, 0.45), 2, -1, 4) == pytest.approx(0.95, abs=0.11)


@pytest.mark.parametrize(
    ("thickness", "good"), [(9.4, True), (9.2, False), (9.7, False), (8.0, False), (5.0, False)]
)
def test_a_joint_may_be_neither_tight_nor_loose(thickness: float, good: bool) -> None:
    """A slot of 10 mm with a tongue in it that should have 0.3 mm on each side."""
    slot = np.concatenate([meshes.box((side * 10, 0, 0), (10, 20, 20)) for side in (-1, 1)])
    tongue = meshes.box((0, 0, 0), (thickness, 10, 10))
    found = list(check_print.check_fit("gap", tongue, slot, (0,), 0.3, "test"))
    assert [one.status for one in found] == ["ok" if good else "FAIL"]


# The source ----------------------------------------------------------------
@pytest.mark.parametrize(
    "value",
    [
        "__import__('pathlib').Path(MARK).touch()",
        "open(MARK, 'w')",
        "exec('raise SystemExit')",
        "().__class__.__bases__",
        "math.__loader__",
        "'a' * 10**9",
        "10.0 ** 10 ** 10",
        "[x for x in range(10**12)]",
        "math.factorial(10**6)",
        "[s for s in [2] for _ in [1]]",
        "square()",
        "loop()",
        "endless()",
        "X",
        "(lambda: 1)()",
    ],
)
def test_a_foreign_source_is_read_and_never_run(tmp_path: Path, value: str) -> None:
    mark = tmp_path / "mark"
    text = f"MARK = {str(mark)!r}\nX = {value}\ndef loop():\n    while True:\n        pass\n"
    text += "def square():\n    x = 9\n    for _ in range(90):\n        x = x * x\n    return x\n"
    text += "def endless():\n    return endless()\nraise SystemExit\n"
    (tmp_path / "foreign.py").write_text(text, encoding="utf-8")
    source = Source(tmp_path / "foreign.py")
    with pytest.raises(Unreadable):
        source.number("X")
    assert not mark.exists()


def test_places_come_from_the_functions_of_the_source(changed: Changed) -> None:
    case = changed(edits={"return [(-26.0, Z": "return [(-41.0, Z"})
    assert np.allclose(case.source.points("dowels"), [(-41.0, 135.75), (26.0, 135.75)])
    assert case.box_y == pytest.approx(-24.85, abs=0.01)
    assert set(case.head_screws) == {"front left", "front right", "back left", "back right"}
    with pytest.raises(Unreadable, match="head_cavity"):
        case.source.value("head_cavity")


@pytest.mark.parametrize("text", ["def broken(", "PARTS = make()", "PARTS = {name: 1}", ""])
def test_an_unusable_source_fails(tmp_path: Path, text: str) -> None:
    (tmp_path / "source.py").write_text(text, encoding="utf-8")
    assert failed(check_print.check(CASE / "print", tmp_path / "source.py")) == {"source"}
    assert failed(check_print.check(CASE / "print", tmp_path / "missing.py")) == {"source"}


def test_the_files_name_the_source_they_came_from(tmp_path: Path) -> None:
    source = Source(SOURCE)

    def origin() -> str:
        return check_print.guarded("origin", lambda: check_print.check_origin(tmp_path, source))[0].status

    assert origin() == "open"
    (tmp_path / "source.sha256").write_text(f"{source.digest}  pebbo_case.py\n", encoding="utf-8")
    assert origin() == "ok"
    (tmp_path / "source.sha256").write_text("0" * 64, encoding="utf-8")
    assert origin() == "FAIL"


# Files, parts and scale ----------------------------------------------------
def test_missing_unknown_and_damaged_files_are_named(tmp_path: Path) -> None:
    for name in ("ring", "spare", "base"):
        write_stl(tmp_path / f"{name}.stl", meshes.box((0, 0, 0), (1, 1, 1)))
    (tmp_path / "base.stl").write_bytes((tmp_path / "base.stl").read_bytes()[:-1])
    parts, results = check_print.check_files(tmp_path, ["base", "ring", "torso"])
    assert set(parts) == {"ring"}
    assert failed(results) == {"files", "file:base"}
    assert "missing: torso, unknown: spare" in results[0].text


def test_an_incomplete_set_fails_without_an_assembly(tmp_path: Path) -> None:
    shutil.copy(CASE / "print" / "ring.stl", tmp_path)
    assert failed(check_print.check(tmp_path, SOURCE)) == {"files", "assembly"}


def test_a_source_without_a_needed_part_fails(tmp_path: Path) -> None:
    """Leaving a part out of the source and of the folder must not look complete."""
    text = SOURCE.read_text(encoding="utf-8").replace('    "ring": ring,\n', "")
    (tmp_path / "source.py").write_text(text, encoding="utf-8")
    shutil.copytree(CASE / "print", tmp_path / "print")
    (tmp_path / "print" / "ring.stl").unlink()
    results = check_print.check(tmp_path / "print", tmp_path / "source.py")
    assert {"source", "assembly"} <= failed(results)
    assert "files" not in failed(results)


@pytest.mark.parametrize("scale", [1 / 25.4, 0.99, 1.01, 10.0])
def test_a_wrong_scale_is_found_in_every_part(changed: Changed, scale: float) -> None:
    """All parts alike, so left and right still match and only the source can tell."""
    case = changed({name: mesh * scale for name, mesh in SUPPLIED.items()})
    # Where the BOX-3 stands is read off the visor, so take the right place for this question.
    case.source.give("box_front_y", -33.15)
    sizes = [f"size:{name}" for name in ("base", "ring", "torso", "head_front", "head_back", "cap", "visor")]
    sizes += ["size:mute_plunger", "size:wing_left", "size:wing_right"]
    assert failed(list(run(case, *sizes).values())) == set(sizes)


@pytest.mark.parametrize("name", ["cap_light", "wing_cover_left", "wing_glow_left", "wing_glow_right"])
def test_a_wrong_scale_of_an_inner_part_is_found_by_its_fit(changed: Changed, name: str) -> None:
    middle = np.mean(meshes.bounds(SUPPLIED[name]), axis=0)
    key = {"cap_light": "size:cap_light"}.get(name, f"gap:{name}/wing_{name.rsplit('_')[-1]}")
    assert status(changed(), key) == "ok"
    for scale in (0.97, 1.03):
        assert status(changed({name: (SUPPLIED[name] - middle) * scale + middle}), key) == "FAIL"


def test_a_part_that_is_not_closed_is_open_and_not_ok(changed: Changed) -> None:
    keys = ["gap:wing_cover_right/wing_right", "path:wing_cover_right/wing_right", "print:wing_cover_right"]
    assert with_status(list(run(changed(), *keys).values()), "open") == set(keys)
    repaired = {OPEN_MESH: meshes.mirrored_x(SUPPLIED["wing_cover_left"])}
    case = changed(repaired)
    case.closed.add(OPEN_MESH)
    assert [status(case, key) for key in keys] == ["ok", "FAIL", "ok"]


# Changed parameters --------------------------------------------------------
def test_another_clearance_in_the_source_is_compared_with_the_parts(changed: Changed) -> None:
    keys = ("gap:torso/BOX-3", "gap:visor/head_front", "gap:cap/head_back", "gap:wing_left/torso")
    assert failed(list(run(changed(), *keys).values())) == set()
    for fit in ("0.1", "0.6"):
        case = changed(edits={"FIT = 0.3 ": f"FIT = {fit} "})
        assert {"gap:cap/head_back", "gap:wing_left/torso"} <= failed(list(run(case, *keys).values()))


@pytest.mark.parametrize(
    ("more", "expected"),
    [
        ("", "open"),
        ("PLUNGER_GUIDE_GAP = 0.35", "ok"),
        ("PLUNGER_GUIDE_GAP = 0.2", "FAIL"),
        ("PLUNGER_GUIDE_GAP = 0.5", "FAIL"),
    ],
)
def test_a_clearance_the_source_does_not_name_stays_open(changed: Changed, more: str, expected: str) -> None:
    assert status(changed(more=more), "gap:mute_plunger/head_front") == expected


def test_moved_screws_are_looked_for_at_their_new_place(changed: Changed) -> None:
    keys = ("hole:head screws", "hole:head inserts", "tool:back left head screw")
    assert failed(list(run(changed(), *keys).values())) == set()
    moved = changed(edits={"(-28.0, split + 8.0)": "(-38.0, split + 4.0)"})
    assert failed(list(run(moved, *keys).values())) == set(keys)


@pytest.mark.parametrize(
    ("more", "key", "expected"),
    [
        ("HEAD_SCREW_LENGTH = 9", "screw:head", "ok"),
        ("HEAD_SCREW_LENGTH = 5", "screw:head", "FAIL"),
        ("HEAD_SCREW_LENGTH = 10", "screw:head", "FAIL"),
        ("BASE_SCREW_LENGTH = 40", "screw:base", "ok"),
        ("BASE_SCREW_LENGTH = 35", "screw:base", "FAIL"),
        ("BASE_SCREW_LENGTH = 45", "screw:base", "FAIL"),
    ],
)
def test_a_screw_fits_the_depth_of_its_hole(changed: Changed, more: str, key: str, expected: str) -> None:
    assert status(changed(more=more), key) == expected


# Changed parts -------------------------------------------------------------
def halves(case: Case, front: float, back: float, x: float) -> dict[str, Any]:
    """Two blocks above the BOX-3 instead of the head, with a hole for each dowel."""
    found = {}
    height = case.source["Z_WIDEST"] + 40.0
    for name, sign, depth in (("head_front", -1, front), ("head_back", 1, back)):
        mesh = [meshes.box((0, case.split + sign * 10, height), (100, 20, 20))]
        for side in (-1, 1):
            hole = meshes.cylinder((side * x, case.split + sign * depth / 2, height), 1.6, depth, axis=1)
            mesh.append(hole[:, ::-1])
        found[name] = np.concatenate(mesh)
    return found


@pytest.mark.parametrize(
    ("front", "back", "expected"), [(8, 8, "ok"), (1.2, 8, "FAIL"), (8, 1.2, "FAIL"), (6, 6, "ok")]
)
def test_dowels_need_a_deep_hole_in_both_halves(
    changed: Changed, front: float, back: float, expected: str
) -> None:
    supplied = "[(-26.0, Z_WIDEST + 22.0), (26.0, Z_WIDEST + 22.0)]"
    higher = {supplied: "[(side * 30.0, Z_WIDEST + 40.0) for side in (-1, 1)]"}
    case = changed(edits=higher)
    assert status(changed(halves(case, front, back, 30.0), higher), "pins:head") == expected
    # The holes are elsewhere than the source says, or the pins run through the BOX-3.
    assert status(changed(halves(case, 8, 8, 40.0), higher), "pins:head") == "FAIL"
    assert "inside the BOX-3" in run(changed(halves(case, 8, 8, 30.0)), "pins:head")["pins:head"].text


def test_dowels_that_are_gone_do_not_pass(changed: Changed) -> None:
    none = {"[(-26.0, Z_WIDEST + 22.0), (26.0, Z_WIDEST + 22.0)]": "[]"}
    assert status(changed(edits=none), "pins:head") == "FAIL"


def test_only_attached_ribs_hold_the_box(changed: Changed) -> None:
    keys = [f"hold:BOX-3 {side}" for side in ("left", "right", "back", "front")]
    assert failed(list(run(changed(), *keys).values())) == set(keys[:3])
    case, body = changed(), meshes.surface(SUPPLIED["head_front"]).body
    # Taking the loose ribs away cures "pieces" but not this.
    assert failed(check_print.check_mesh("head_front", body)) == set()
    assert status(changed({"head_front": body}), keys[0]) == "FAIL"

    def rib(gap: float) -> Any:
        return meshes.box((-33.0 - gap - 5, case.box_y, 110), (10, 10, 20))

    assert status(changed({"head_front": rib(0.3)}), keys[0]) == "ok"
    assert status(changed({"head_front": rib(1.0)}), keys[0]) == "FAIL"
    loose = np.concatenate([rib(0.3), meshes.box((-90, 0, 110), (30, 30, 30))])
    assert status(changed({"head_front": loose}), keys[0]) == "FAIL"


def test_the_microphones_are_free_up_to_the_glass(changed: Changed) -> None:
    assert status(changed(), "open:microphones") == "ok"
    port = changed().source["mic_z"]
    for ahead in (0.5, 1.5, 8.0):  # mm in front of the BOX-3
        plug = meshes.box((17, changed().box_front - ahead, port), (3, 0.3, 3))
        plugged = np.concatenate([SUPPLIED["visor"], plug])
        assert status(changed({"visor": plugged}), "open:microphones") == "FAIL"


def test_the_wires_need_a_way_out_of_plunger_and_guide(changed: Changed) -> None:
    case = changed()
    assert status(case, "mute:wires") == "FAIL"
    top = float(meshes.bounds(SUPPLIED["mute_plunger"])[1][2])
    opening = case.source["BOX_TOP"] + 0.3 + 3.5  # where mute_plunger() cuts it, 4 mm high

    def guide(bottom: float) -> dict[str, Any]:
        middle, height = (bottom + top) / 2, top - bottom
        tube = meshes.box((0, case.box_y, middle), (20, 20, height))
        bore = meshes.cylinder((0, case.box_y, middle), 3.5, height)[:, ::-1]
        return {"head_front": np.concatenate([tube, bore])}

    assert status(changed(guide(opening + 4.1)), "mute:wires") == "ok"
    assert status(changed(guide(opening + 1.0)), "mute:wires") == "FAIL"
    assert status(changed(guide(opening + 1.0), more="WIRES_D = 0.8"), "mute:wires") == "ok"
    solid = meshes.cylinder((0, case.box_y, 149), 3.15, 20)
    assert status(changed(guide(opening + 4.1) | {"mute_plunger": solid}), "mute:wires") == "FAIL"


def test_a_cap_in_two_pieces_is_understood(changed: Changed) -> None:
    middle = changed().source.series("cap_center")
    light = meshes.box((0, middle[1], middle[2] + 5), (20, 20, 4))
    dome = meshes.box((0, middle[1], middle[2] + 10), (40, 40, 4))
    floor = meshes.box((0, middle[1], middle[2] + 0), (40, 40, 4))
    edits = {'    "cap": cap,\n': '    "cap": cap,\n    "cap_floor": cap_floor,\n'}
    parts = {"cap": dome, "cap_floor": floor, "cap_light": light}
    case = changed(parts, edits)
    assert "cap_floor" in case.source.parts
    known = dict(check_print.checks(case))
    keys = [key for key in known if "cap" in key]
    assert {"path:cap_light/cap", "path:cap_light/cap_floor", "path:cap/cap_floor"} <= set(keys)
    results = run(case, *keys)
    assert {results[f"path:cap_light/{name}"].status for name in ("cap", "cap_floor")} == {"ok"}
    assert results["print:cap_floor"].status == "open"
    turned = changed(parts, edits, 'PRINT_ROTATION = {"cap_floor": [("X", 180)]}')
    assert status(turned, "print:cap_floor") == "ok"


def test_a_part_of_another_shape_fails_instead_of_stopping_the_check(changed: Changed) -> None:
    cubes = {name: meshes.box((0, 0, 300), (5, 5, 5)) for name in ("base", "torso", "head_front", "cap")}
    case = changed(cubes)
    for key, check in check_print.checks(case):
        # The ring and the visor are still there, and without a guide nothing stops the wires.
        if key in ("hole:ring screws", "open:microphones", "mute:wires"):
            continue
        if key.startswith(("hole:", "screw:", "mute:", "open:", "room:USB", "room:bracket", "pins:")) or (
            key in ("gap:mute_plunger/head_front", "gap:cap/head_back", "gap:torso/BOX-3")
        ):
            assert {found.status for found in check_print.guarded(key, check)} == {"FAIL"}, key


# The way of the bracket ----------------------------------------------------
def line(x: float, z: float) -> Any:
    """A triangle without any width: a line along y from -5 to 5."""
    return np.array([[(x, -5.0, z), (x, 5.0, z), (x, 0.0, z)]])


def test_a_turning_box_is_followed_to_a_hundredth_of_a_millimetre() -> None:
    """Its corners move on a circle, and the obstacle stands where neither end nor the middle is close."""
    size, quarter = (60.0, 4.0, 20.0), [(0.0, 0.0, 0.0, 0.0), (0.0, 0.0, 0.0, -90.0)]
    direction = np.array([np.cos(np.radians(37.3)), np.sin(np.radians(37.3))])
    outside = motion.follow(line(*(np.hypot(30, 10) + 0.001) * direction), size, quarter)
    assert outside.hit is None and outside.air == [pytest.approx(0.0, abs=0.002)]
    inside = motion.follow(line(*np.hypot(30 - 0.02, 10 - 0.02) * direction), size, quarter).hit
    assert inside is not None and 0.01 < inside.depth < 0.021
    # Right-handed around y, so the other sense does not come near.
    other_way = [quarter[0], (0.0, 0.0, 0.0, 90.0)]
    assert motion.follow(line(*np.hypot(30 - 0.02, 10 - 0.02) * direction), size, other_way).air == [1.0]


def test_nothing_is_too_thin_to_be_found_between_two_places() -> None:
    foil = meshes.box((0, 0, 37.3), (50, 50, 0.001))
    size, way = (10.0, 10.0, 0.01), [(0.0, 0.0, 0.0, 0.0), (0.0, 0.0, 50.0, 0.0), (0.0, 0.0, 99.0, 0.0)]
    for place in way:
        assert motion.follow(foil, size, [place, place]) == motion.Way([1.0], None)
    hit = motion.follow(foil, (10.0, 10.0, 0.1), way).hit
    assert hit is not None and hit.stretch == 0 and hit.place[2] == pytest.approx(37.3, abs=0.06)
    beside = motion.follow(foil, size, [(x + 30.4, y, z, tilt) for x, y, z, tilt in way])
    assert beside.hit is None and beside.air == pytest.approx([0.4, 1.0])


def cut(triangle: Any, size: Any, place: Any) -> bool:
    """Whether a part of the triangle is inside the box, by cutting off what is beyond each side."""
    corners = list((triangle - np.array(place[:3])) @ meshes.rotation(1, place[3]))
    for axis in range(3):
        for sign in (-1, 1):
            beyond = [sign * corner[axis] - size[axis] / 2 for corner in corners]
            kept = []
            for index, (corner, over) in enumerate(zip(corners, beyond, strict=True)):
                before, over_before = corners[index - 1], beyond[index - 1]
                if (over > 0) != (over_before > 0):
                    kept.append(before + (corner - before) * over_before / (over_before - over))
                if over <= 0:
                    kept.append(corner)
            corners = kept
    return bool(corners)


def test_random_ways_agree_with_cutting_the_triangles() -> None:
    random = np.random.default_rng(52)
    free = 0
    for _ in range(120):
        size = random.uniform(2, 20, 3)
        start, end = (np.append(random.uniform(-25, 25, 3), random.uniform(-90, 90)) for _ in range(2))
        mesh = random.uniform(-15, 15, (1, 1, 3)) + random.uniform(-8, 8, (3, 3, 3))
        way = [tuple(start.tolist()), tuple(end.tolist())]
        hit = motion.follow(mesh, tuple(size.tolist()), way).hit
        if hit:
            assert any(cut(triangle, size, hit.place) for triangle in mesh)
            continue
        free += 1
        for part in np.linspace(0, 1, 60):
            place = start + (end - start) * part
            assert not any(cut(triangle, size - 2 * motion.CONTACT, place) for triangle in mesh)
    assert 20 < free < 100


# Behind the shelf, one end first, level above the floor, then forward onto the shelf.
WAY = [
    "(0.0, 1.4, Z_TORSO - 46.0, 0.0)",
    "(3.0, 1.4, Z_TORSO, 26.0)",
    "(-6.0, 1.4, Z_TORSO + 10.0, 26.0)",
    "(0.0, 1.4, 69.95, 0.0)",
    "(0.0, -24.85, 69.95, 0.0)",
    "(0.0, -24.85, 69.75, 0.0)",
]


def given(places: list[str]) -> str:
    return f"BRACKET_WAY = [{', '.join(places)}]"


def bracket(case: Case) -> Result:
    return run(case, "path:bracket/torso")["path:bracket/torso"]


def test_the_bracket_is_followed_along_its_way(changed: Changed) -> None:
    found = bracket(changed(more=given(WAY)))
    assert found.status == "ok"
    assert "without plugs" in found.text and "at least 0.30, 0.75, 0.75, 0.20, 0.00 mm" in found.text


@pytest.mark.parametrize(
    ("places", "reason"),
    [
        ([place.replace("26.0)", "0.0)") for place in WAY], "between places 1 and 2"),
        ([place.replace("26.0)", "-26.0)") for place in WAY], "between places 1 and 2"),
        ([WAY[0], WAY[-1]], "between places 1 and 2"),
        ([*WAY[:3], *WAY[4:]], "between places 3 and 4"),
        (WAY[1:], "does not start outside"),
        (WAY[-1:] * 2, "does not start outside"),
        (WAY[:-1], "ends 0.20 mm and 0.00 degrees off"),
        ([*WAY[:-1], WAY[-1].replace(" 0.0)", " 180.0)")], "ends 0.00 mm and 180.00 degrees off"),
        ([*WAY[:-1], WAY[-1].replace("69.75", "69.70")], "between places 5 and 6"),
        (WAY[::-1], "does not start outside"),
        ([], "has 0 places"),
        (WAY[:1], "has 1 places"),
        (WAY[:1] * 45 + WAY, "has 51 places"),
        (["(0.0, 0.0, -1e9, 0.0)", *WAY], "goes further than 1000 mm"),
        (["(0.0, 0.0, -100.0, 1e6)", *WAY], "turns more than 360 degrees"),
    ],
)
def test_a_bad_way_of_the_bracket_fails(changed: Changed, places: list[str], reason: str) -> None:
    found = bracket(changed(more=given(places)))
    assert found.status == "FAIL" and reason in found.text


@pytest.mark.parametrize(
    "value",
    [
        "None",
        "'free'",
        "[1, 2, 3, 4]",
        "[(0, 0, 0), (0, 0, 0)]",
        "[(0, 0, -100, 1e999), (0, 0, 0, 0)]",
        "[(0, 0, True, 0), (0, 0, 0, 0)]",
        "way_of(torso())",
        "BRACKET_WAY",
        "[Pos(0, 0, 0)]",
    ],
)
def test_a_way_that_cannot_be_read_stays_open(changed: Changed, value: str) -> None:
    assert bracket(changed(more=f"BRACKET_WAY = {value}")).status == "open"


def test_a_thin_obstacle_between_two_places_stops_the_bracket(changed: Changed) -> None:
    wire = meshes.box((0, 1.4, 10.0), (100, 0.02, 0.02))
    torso = np.concatenate([SUPPLIED["torso"], wire])
    case = changed({"torso": torso}, more=given(WAY))
    size = (70.5, 22.5, 18.8)
    for place in case.source.places("BRACKET_WAY"):
        assert motion.follow(torso, size, [place, place]).hit is None
    found = bracket(case)
    assert found.status == "FAIL" and "between places 1 and 2" in found.text


def test_a_way_is_open_if_it_cannot_be_followed(changed: Changed, monkeypatch: pytest.MonkeyPatch) -> None:
    case = changed(more=given(WAY))
    case.closed.discard("torso")
    assert bracket(case).status == "open"
    case.closed.add("torso")
    monkeypatch.setattr(motion, "WORK", 100_000)
    assert bracket(case).status == "open"


def test_a_bracket_without_a_size_does_not_pass(changed: Changed) -> None:
    edits = {
        "BRACKET_W, BRACKET_D, BRACKET_H = 70.5, 22.5, 18.8": "BRACKET_W, BRACKET_D, BRACKET_H = 0, 0, 0"
    }
    assert bracket(changed(edits=edits, more=given(WAY))).status == "FAIL"


# The supplied files --------------------------------------------------------
@pytest.fixture(scope="module")
def supplied() -> list[Result]:
    return check_print.check(CASE / "print", SOURCE)


def listed(heading: str) -> set[str]:
    section = PRINT_LIST.split(f"## {heading}")[1].split("\n## ")[0]
    rows = re.findall(r"^\| (`.*?) \|", section, re.M)
    return {key for row in rows for key in re.findall(r"`([^`]+)`", row)}


def test_the_print_list_names_what_the_supplied_files_fail(supplied: list[Result]) -> None:
    """Whoever repairs a part also updates the list. Failing and unchecked are kept apart."""
    assert failed(supplied) == listed("Findings that block printing")
    assert with_status(supplied, "open") == listed("Not checked")
    for status_, count in re.findall(r"^\| `(\w+)` \| .* \| (\d+) \|$", PRINT_LIST, re.M):
        assert len([found for found in supplied if found.status == status_]) == int(count), status_


@pytest.mark.parametrize(
    ("key", "facts"),
    [
        ("mesh:wing_cover_right", ["693 triangles", "499 edges at the rim of a hole", "8 edges where"]),
        ("pieces:head_front", ["4 pieces hang loose"]),
        ("pieces:head_back", ["4 pieces hang loose"]),
        ("pins:head", ["32 mm3", "head_front is 1.2 mm deep"]),
        ("mute:wires", ["opening 4.0 mm high", "blocked at every height"]),
        ("mute:travel", ["0.70 mm down", "0.40 mm are left"]),
        ("tool:front left head screw", ["torso's floor", "the shelf", "the bracket"]),
    ],
)
def test_the_defects_are_the_known_ones(supplied: list[Result], key: str, facts: list[str]) -> None:
    text = next(found.text for found in supplied if found.key == key)
    assert [fact for fact in facts if fact not in text] == []


def test_the_print_list_has_every_part_once() -> None:
    parts = PRINT_LIST.split("## Parts")[1].split("\n## ")[0]
    assert sorted(re.findall(r"^\| `(\w+)` \| 1 \|", parts, re.M)) == sorted(Source(SOURCE).parts)


@pytest.mark.parametrize(
    ("statuses", "code"), [(["ok", "note"], 0), (["ok", "open"], 3), (["ok", "FAIL", "open"], 1)]
)
def test_the_exit_code_is_only_good_if_everything_is(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, statuses: list[str], code: int
) -> None:
    asked = []

    def check(folder: Path, source: Path) -> list[Result]:
        asked.append((folder, source))
        return [Result(one, "key", "text") for one in statuses]

    monkeypatch.setattr(check_print, "check", check)
    source = tmp_path / "other.py"
    assert check_print.main(["--print", str(tmp_path), "--source", str(source)]) == code
    assert check_print.main([]) == code
    assert asked == [(tmp_path, source), (CASE / "print", SOURCE)]


# The check that needs the CAD library --------------------------------------
class Shape:
    """As much of a CAD solid as check_fit.py uses."""

    def __init__(self, volume: float = 0.0) -> None:
        self.volume = volume

    def __mul__(self, other: "Shape") -> "Shape":
        return other

    def __and__(self, other: "Shape") -> "Shape":
        return other

    def __sub__(self, other: "Shape") -> "Shape":
        return Shape(other.volume)

    def fuse(self, other: "Shape") -> "Shape":
        return self


@pytest.mark.parametrize(("overlap", "outside", "code"), [(0.0, 0.0, 0), (5.0, 0.0, 1), (0.0, 5.0, 1)])
def test_the_cad_check_reports_a_collision_in_its_exit_code(
    monkeypatch: pytest.MonkeyPatch, overlap: float, outside: float, code: int
) -> None:
    """Only the exit code. The check itself has not run here with the real library."""
    library = ModuleType("build123d")
    case = ModuleType("pebbo_case")
    align = type("Align", (), {"CENTER": 0, "MIN": 1})
    shape = lambda *_, **__: Shape()  # noqa: E731
    library.__dict__.update(Align=align, Box=shape, Cylinder=shape, Pos=shape)
    numbers = "BOX_Z BOX_W BOX_D BOX_H Z_HEAD BRACKET_DROP BRACKET_H BRACKET_W BRACKET_D BASE_H Z_TORSO"
    case.__dict__.update({name: 1.0 for name in f"{numbers} LED_RING_T LED_RING_OD LED_RING_ID".split()})
    case.__dict__.update(box_y=lambda: 0.0, PARTS={"part": lambda: Shape(overlap)})
    case.__dict__.update(head_outer=lambda: Shape(outside), torso_solid=lambda: Shape())
    monkeypatch.setitem(sys.modules, "build123d", library)
    monkeypatch.setitem(sys.modules, "pebbo_case", case)
    monkeypatch.delitem(sys.modules, "check_fit", raising=False)
    check_fit = import_module("check_fit")
    monkeypatch.delitem(sys.modules, "check_fit")
    assert check_fit.main() == code
