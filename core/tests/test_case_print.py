"""The offline check of the printed case, on synthetic solids and on the supplied files.

The supplied files are known to be unfit for printing. These tests pass because the check says so, not
because the parts are good: run hardware/case/check_print.py for the state of the parts.
"""

import re
import shutil
import sys
from collections.abc import Callable
from functools import partial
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
from check_print import Case, Result, Seat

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


def test_a_shared_corner_does_not_join_two_pieces() -> None:
    cube = meshes.box((0, 0, 0), (10, 10, 10))
    touching = np.concatenate([cube, cube + 10])
    assert "pieces:part" in failed(check_print.check_mesh("part", touching))
    assert len(meshes.surface(touching).pieces) == 2
    assert meshes.volume(meshes.surface(touching).body) == pytest.approx(1000)


def test_a_file_of_collapsed_triangles_has_no_inside(tmp_path: Path) -> None:
    path = tmp_path / "part.stl"
    write_stl(path, np.zeros((4, 3, 3)))
    mesh = meshes.read_stl(path)
    assert [r.status for r in check_print.check_mesh("part", mesh)] == ["FAIL", "open"]
    assert not meshes.surface(mesh).closed
    cube = meshes.box((0, 0, 0), (10, 10, 10))
    assert not failed(check_print.check_mesh("part", np.concatenate([mesh, cube])))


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


def in_a_slot(tongue: Any, walls: tuple[int, ...] = (-1, 1)) -> str:
    """A tongue in a slot of 10 mm, which should have 0.3 mm on each side."""
    slot = np.concatenate([meshes.box((side * 10, 0, 0), (10, 20, 20)) for side in walls])
    check = partial(check_print.check_fit, "gap", [Seat(tongue)], slot, (0,), 0.3, "test")
    (found,) = check_print.guarded("gap", check)
    return found.status


@pytest.mark.parametrize(
    ("thickness", "good"), [(9.4, True), (9.2, False), (9.7, False), (8.0, False), (5.0, False)]
)
def test_a_joint_may_be_neither_tight_nor_loose(thickness: float, good: bool) -> None:
    assert in_a_slot(meshes.box((0, 0, 0), (thickness, 10, 10))) == ("ok" if good else "FAIL")


def test_each_side_of_a_joint_counts_by_itself() -> None:
    for sign in (-1, 1):  # 0.3 mm on one side, 0.6 mm or no wall at all on the other
        assert in_a_slot(meshes.box((sign * 0.15, 0, 0), (9.1, 10, 10))) == "FAIL"
        assert in_a_slot(meshes.box((0, 0, 0), (9.4, 10, 10)), (sign,)) == "FAIL"


def test_a_single_point_is_no_seat() -> None:
    loose = meshes.box((0, 0, 0), (9.0, 10, 10))
    spikes = [meshes.box((side * 4.6, 0, 0), (0.2, 0.6, 0.6)) for side in (-1, 1)]
    assert in_a_slot(np.concatenate([loose, *spikes])) == "FAIL"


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


def test_mixed_assignments_take_effect_in_source_order(changed: Changed) -> None:
    start = "SOUND_W, SOUND_D, SOUND_BACK = "
    case = changed(edits={start: "SOUND_D: float = 8\nEARLY = SOUND_D\n" + start})
    assert case.source["SOUND_D"] == 10
    assert case.source["EARLY"] == 8
    assert status(case, "open:sound") == "ok"
    later = changed(more="ORIGINAL = SOUND_D\nSOUND_D = 8")
    assert later.source["ORIGINAL"] == 10
    assert later.source["SOUND_D"] == 8
    assert status(later, "open:sound") == "FAIL"


def test_unsupported_assignments_leave_the_passage_open(changed: Changed) -> None:
    for assignment in (
        "SOUND_D, OTHER = (10,)",
        "SOUND_D, *REST = (10, 20)",
        "SOUND_D += 2",
        "if some_condition(): SOUND_D = 8",
        "def SOUND_D(): return 10",
    ):
        assert status(changed(more=assignment), "open:sound") == "open"


def test_a_later_function_cannot_supply_an_earlier_measurement(tmp_path: Path) -> None:
    path = tmp_path / "order.py"
    path.write_text("EARLY = measure()\ndef measure(): return 10\n", encoding="utf-8")
    with pytest.raises(Unreadable):
        Source(path).number("EARLY")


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


def inlay(case: Case, side: str, slot: int, shift: float = 0.0) -> Any:
    """What the source draws for one of the two slots of a wing: 0.3 mm smaller all around, 2 mm deep."""
    x, z, length, width, angle = ((18.0, 7.0, 15.0, 3.6, -8.0), (16.0, -2.8, 10.0, 3.2, 10.0))[slot]
    radius, straight = width * 0.625 - 0.3, (length - width) * 0.625
    turn = np.radians(np.arange(0, 360, 7.5) + 3.75)
    rim = np.stack([radius * np.cos(turn), np.zeros(48), radius * np.sin(turn)], axis=1)
    rim[:, 0] += np.sign(rim[:, 0]) * straight
    rim = rim @ meshes.rotation(1, angle).T + np.array([x * 1.625 + shift, -4.45, z * 1.625])
    front, back = rim - np.array([0, 1, 0]), rim + np.array([0, 1, 0])
    triangles = [(front, np.roll(front, -1, 0), np.roll(back, -1, 0)), (front, np.roll(back, -1, 0), back)]
    triangles += [(front.mean(0) + 0 * front, np.roll(front, -1, 0), front)]
    triangles += [(back.mean(0) + 0 * back, back, np.roll(back, -1, 0))]
    mesh = np.concatenate([np.stack(corners, axis=1) for corners in triangles])
    mesh = meshes.turned(mesh if meshes.volume(mesh) > 0 else mesh[:, ::-1], case.wing_frame)
    mesh = mesh + case.wing_frame @ case.wing_root
    return meshes.mirrored_x(mesh) if side == "left" else mesh


@pytest.mark.parametrize("name", ["cap_light", "wing_cover_left", "wing_glow_left", "wing_glow_right"])
def test_a_wrong_scale_of_an_inner_part_is_found_by_its_fit(changed: Changed, name: str) -> None:
    part, side = SUPPLIED[name], name.rsplit("_")[-1]
    if name.startswith("wing_glow"):  # the supplied ones are wrong, see the next test
        part = np.concatenate([inlay(changed(), side, slot) for slot in (0, 1)])
    middle = np.mean(meshes.bounds(part), axis=0)
    key = {"cap_light": "size:cap_light"}.get(name, f"gap:{name}/wing_{side}")
    assert status(changed({name: part}), key) == "ok"
    for scale in (0.97, 1.03):
        assert status(changed({name: (part - middle) * scale + middle}), key) == "FAIL"


@pytest.mark.parametrize("side", ["left", "right"])
def test_every_slot_of_a_wing_needs_its_own_inlay(changed: Changed, side: str) -> None:
    """The supplied files have two pieces for one slot, so counting pieces is not enough."""
    name, case = f"wing_glow_{side}", changed()
    key = f"gap:{name}/wing_{side}"
    assert check_print.check_mesh(name, SUPPLIED[name], 2)[1].status == "ok"
    assert "no inlay of its own" in run(case, key)[key].text
    upper = inlay(case, side, 0)
    for shift, expected in ((0.0, "ok"), (0.2, "FAIL")):  # the upper one is right in both cases
        parts = {name: np.concatenate([upper, inlay(case, side, 1, shift)])}
        assert status(changed(parts), key) == expected


def test_a_part_that_is_not_closed_is_open_and_not_ok(changed: Changed) -> None:
    keys = ["gap:wing_cover_right/wing_right", "path:wing_cover_right/wing_right", "print:wing_cover_right"]
    assert with_status(list(run(changed(), *keys).values()), "open") == set(keys)
    repaired = {OPEN_MESH: meshes.mirrored_x(SUPPLIED["wing_cover_left"])}
    case = changed(repaired)
    case.closed.add(OPEN_MESH)
    assert [status(case, key) for key in keys] == ["ok", "FAIL", "ok"]


# Changed parameters --------------------------------------------------------
@pytest.mark.parametrize(
    ("name", "parameter", "value", "shift"),
    [
        ("wing_left", "WING_ROOT_Y", 6.0, (0, 2, 0)),
        ("wing_right", "WING_ROOT_Y", 6.0, (0, 2, 0)),
        ("head_back", "HEAD_TOP_INSET", 2.5, (0, 0, -2)),
    ],
)
def test_size_tracks_the_source_and_the_file(
    changed: Changed, name: str, parameter: str, value: float, shift: tuple[int, int, int]
) -> None:
    key = f"size:{name}"
    more = f"{parameter} = {value}"
    moved = SUPPLIED[name].copy()
    if name == "head_back":
        bottom = moved[:, :, 2].min()
        moved[:, :, 2] += shift[2] * (moved[:, :, 2] - bottom) / (moved[:, :, 2].max() - bottom)
    else:
        moved += np.array(shift)
    assert status(changed(more=more), key) == "FAIL"
    assert status(changed({name: moved}, more=more), key) == "ok"
    assert status(changed({name: moved}), key) == "FAIL"
    assert status(changed(edits={f"{parameter} = ": "OMITTED = "}), key) == "open"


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
    """Whatever the stand-in for the bracket is worth, see the tests of the maker's numbers."""
    keys = ("hole:head screws", "hole:head inserts", "tool:back left head screw")
    case = changed()
    case.bracket_problem = ""
    assert with_status(list(run(case, *keys).values()), "ok") == set(keys)
    moved = changed(edits={"(-28.0, split + 8.0)": "(-38.0, split + 4.0)"})
    assert failed(list(run(moved, *keys).values())) == set(keys)


@pytest.mark.parametrize(("depth", "side", "expected"), [(4, 0, "FAIL"), (3.1, 2.8, "FAIL"), (4, 3.2, "ok")])
def test_driver_reaches_the_measured_seat(changed: Changed, depth: float, side: float, expected: str) -> None:
    case = changed()
    case.bracket_problem = ""
    x, y = case.head_screws["back left"]
    obstruction = meshes.box((x + side, y, case.source["Z_HEAD"] - depth), (0.2, 1, 0.02))
    case.parts["torso"] = np.concatenate([SUPPLIED["torso"], obstruction])
    assert status(case, "tool:back left head screw") == expected


def test_driver_without_a_seat_cannot_pass(changed: Changed) -> None:
    case = changed({"torso": meshes.box((0, 0, 0), (1, 1, 1))})
    case.bracket_problem = ""
    assert status(case, "tool:back left head screw") == "open"
    assert status(case, "hole:head screws") == "FAIL"
    assert status(case, "screw:head") == "FAIL"


def test_an_open_torso_fails_but_cannot_prove_a_bad_screw(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = shutil.copytree(CASE / "print", tmp_path / "print")
    torso = SUPPLIED["torso"]
    # Remove a triangle at the bottom, far from the head screw seats.
    floor = torso[:, :, 2].max(axis=1).argmin()
    write_stl(folder / "torso.stl", np.delete(torso, floor, axis=0))
    assert check_print.main(["--print", str(folder)]) == 1
    output = capsys.readouterr().out
    assert re.search(r"^FAIL +mesh:torso ", output, re.M)
    for key in ("hole:head screws", "tool:back left head screw", "screw:base", "screw:head"):
        assert re.search(rf"^open +{key} +not checked: the mesh of torso is not closed", output, re.M), key


@pytest.mark.parametrize("reinforced", [False, True], ids=["wrong thickness", "narrow reinforcement"])
def test_the_shank_starts_where_the_driver_stops(changed: Changed, reinforced: bool) -> None:
    case = changed(more="" if reinforced else "TORSO_PLATE = 2")
    case.bracket_problem = ""  # isolate the driver and screw from the known bracket error
    x, y = case.head_screws["back left"]
    top = case.source["Z_HEAD"]
    torso = SUPPLIED["torso"].astype(np.float64)
    if reinforced:
        z = torso[:, :, 2]
        z[np.isclose(z, top - 3)] = top - 3.4
        centre = (x, y, top - 3.2)
        obstacle = np.concatenate(
            [meshes.cylinder(centre, 1.69, 0.4), meshes.cylinder(centre, 1.0, 0.4)[:, ::-1]]
        )
    else:
        obstacle = meshes.box((x, y, top - 2.5), (1, 1, 0.01))
    case.parts["torso"] = torso
    assert check_print.head_seat(case, x, y)[0] == pytest.approx(top - (3.4 if reinforced else 3))
    keys = ("hole:head screws", "screw:head")
    assert [status(case, key) for key in keys] == ["ok", "ok"]
    case.parts["torso"] = np.concatenate([torso, obstacle])
    assert status(case, "tool:back left head screw") == "ok"
    assert [status(case, key) for key in keys] == ["FAIL", "FAIL"]


@pytest.mark.parametrize(
    ("key", "part", "level", "offset"),
    [
        ("hole:base screws", "base", "BASE_H", -0.1),
        ("hole:ring screws", "ring", "Z_RING", 0.2),
        ("hole:head screws", "torso", "Z_HEAD", -0.2),
        ("screw:head", "head_front", "Z_HEAD", 0.02),
        ("screw:base", "torso", "Z_TORSO", 0.02),
        ("screw:base", "torso", "Z_TORSO", -0.02),
        ("screw:head", "head_front", "Z_HEAD", -0.02),
    ],
)
def test_a_thin_skin_stops_a_screw(changed: Changed, key: str, part: str, level: str, offset: float) -> None:
    case = changed()
    assert status(case, key) == "ok"
    x, y = case.head_screws["front left"] if "head" in key else case.bolts[0]
    skin = meshes.box((x + 0.9, y, case.source[level] + offset), (0.5, 1.0, 0.01))
    case.parts[part] = np.concatenate([SUPPLIED[part], skin])
    assert status(case, key) == "FAIL"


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


SCREWS = "(-37.8, box_y() + 6.0), (37.8, box_y() + 6.0), (-28.0, split + 8.0), (28.0, split + 8.0)"


@pytest.mark.parametrize(
    ("screws", "half"),
    [
        ("(-28.0, split + 8.0), (28.0, split + 8.0)", "head_front"),
        ("(-37.8, box_y() + 6.0), (37.8, box_y() + 6.0)", "head_back"),
        (SCREWS.replace("(37.8", "(-37.8"), "head_front"),
        (SCREWS.replace("(28.0", "(-28.0"), "head_back"),
        (SCREWS.replace("(28.0", "(-27.5"), "head_back"),
        (SCREWS.replace("(28.0", "(-18.0"), "head_back"),
    ],
    ids=[
        "none in front",
        "none behind",
        "one twice in front",
        "one twice behind",
        "nearly twice",
        "one side",
    ],
)
def test_each_half_of_the_head_needs_two_screws(changed: Changed, screws: str, half: str) -> None:
    assert status(changed(), "screw:head") == "ok"
    found = run(changed(edits={SCREWS: screws}), "screw:head")["screw:head"]
    assert found.status == "FAIL" and f"{half} has screws at" in found.text


@pytest.mark.parametrize(
    "angles",
    ["(90.0,)", "(90.0, 210.0)", "(90.0, 90.0, 90.0)", "(90.0, 450.0, 210.0)", "(90.0, 100.0, 110.0)"],
)
def test_the_base_needs_three_screws_around_the_middle(changed: Changed, angles: str) -> None:
    case = changed(edits={"SCREW_ANGLES = (90.0, 210.0, 330.0)": f"SCREW_ANGLES = {angles}"})
    found = run(case, "screw:base")["screw:base"]
    assert found.status == "FAIL" and "it takes three" in found.text


# Changed parts -------------------------------------------------------------
def with_pin(x: float, width: float, end: float) -> Any:
    """The supplied cap with one of its two pins made thinner or shorter."""
    cap = SUPPLIED["cap"].copy()
    beside = np.hypot(cap[..., 0] - x, cap[..., 1] + 2.85) < 1.7
    cap[..., 0] = np.where(beside, x + (cap[..., 0] - x) * width, cap[..., 0])
    cap[..., 1] = np.where(beside, -2.85 + (cap[..., 1] + 2.85) * width, cap[..., 1])
    cap[..., 2] = np.where(beside, np.maximum(cap[..., 2], end), cap[..., 2])
    return cap


@pytest.mark.parametrize("x", [-12.0, 12.0])
def test_each_pin_of_the_cap_is_measured(changed: Changed, x: float) -> None:
    key = "gap:cap/head_back"
    assert status(changed({"cap": with_pin(x, 1.0, 0.0)}), key) == "ok"
    assert status(changed({"cap": with_pin(x, 0.8, 0.0)}), key) == "FAIL"  # too thin
    gone = run(changed({"cap": with_pin(x, 1.0, 160.0)}), key)[key]
    assert gone.status == "FAIL" and "nothing" in gone.text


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
    beside = run(changed(halves(case, front, back, 30.3), higher), "pins:head")["pins:head"]
    assert beside.status == "FAIL" and ("inside the wall" in beside.text or expected == "FAIL")
    # The holes are elsewhere than the source says, or the pins run through the BOX-3.
    assert status(changed(halves(case, 8, 8, 40.0), higher), "pins:head") == "FAIL"
    assert "inside the BOX-3" in run(changed(halves(case, 8, 8, 30.0)), "pins:head")["pins:head"].text


def test_dowels_that_are_gone_do_not_pass(changed: Changed) -> None:
    for given_ in ("[]", "[(26.0, 130.0)]", "[(26.0, 130.0), (26.0, 130.0)]"):
        case = changed(edits={"[(-26.0, Z_WIDEST + 22.0), (26.0, Z_WIDEST + 22.0)]": given_})
        found = run(case, "pins:head")["pins:head"]
        assert found.status == "FAIL" and "fewer than two dowels" in found.text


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


def test_a_penetrating_rib_is_not_room_around_the_box(changed: Changed) -> None:
    case = changed()
    rib = meshes.box((-34, case.box_y, 110), (3, 5, 5))
    case.parts["head_front"] = rib
    assert status(case, "room:head_front/BOX-3") == "FAIL"
    case.parts["head_front"] = rib - np.array([1, 0, 0])
    assert status(case, "room:head_front/BOX-3") == "ok"


def test_a_local_overlap_cannot_hide_behind_a_good_gap() -> None:
    tongue = meshes.box((0, 0, 0), (9.4, 10, 10))
    assert in_a_slot(tongue) == "ok"
    rib = meshes.box((5.3, 0, 0), (1, 1, 1))
    assert in_a_slot(np.concatenate([tongue, rib])) == "FAIL"


def test_the_microphones_are_free_up_to_the_glass(changed: Changed) -> None:
    assert status(changed(), "open:microphones") == "ok"
    port = changed().source["mic_z"]
    for ahead in (0.5, 1.5, 8.0):  # mm in front of the BOX-3
        plug = meshes.box((17, changed().box_front - ahead, port), (3, 0.3, 3))
        plugged = np.concatenate([SUPPLIED["visor"], plug])
        assert status(changed({"visor": plugged}), "open:microphones") == "FAIL"
    skin = meshes.box((17, changed().box_front - 1, port), (3, 0.01, 3))
    closed = np.concatenate([SUPPLIED["visor"], skin])
    assert status(changed({"visor": closed}), "open:microphones") == "FAIL"
    case = changed()
    near_glass = meshes.box((-17, case.box_front - 0.01, port), (1, 0.005, 1))
    case.parts["head_front"] = np.concatenate([SUPPLIED["head_front"], near_glass])
    assert status(case, "open:microphones") == "FAIL"


def test_the_grille_is_measured_where_the_source_puts_it(changed: Changed) -> None:
    supplied = check_print.grille_area(changed())
    height = "GRILLE_HEIGHT = 0.47"
    for up in (-3.0, 3.0):
        torso = SUPPLIED["torso"] + np.array([0, 0, up])
        moved = {height: f"GRILLE_HEIGHT = 0.47 + {up} / TORSO_H"}
        assert check_print.grille_area(changed({"torso": torso}, moved)) == pytest.approx(supplied, rel=0.01)
        # Moved only in the file or only in the source, a part of it would not be counted.
        for case in (changed({"torso": torso}), changed(edits=moved)):
            found = run(case, "open:sound")["open:sound"]
            assert found.status == "FAIL" and "beside its place" in found.text
    assert status(changed(edits={height: ""}), "open:sound") == "open"


@pytest.mark.parametrize(
    ("part", "offset", "skin"),
    [("torso", -0.5, 0.4), ("torso", -2.9, 0.02), ("head_back", 2.3, 0.02)],
)
def test_sound_needs_a_clear_way_through_both_plates(
    changed: Changed, part: str, offset: float, skin: float
) -> None:
    case = changed()
    z = case.source["Z_HEAD"] + offset
    film = meshes.box((0, case.box_back + 9, z), (50, 10, skin))
    result = run(case, "open:sound")["open:sound"]
    assert result.status == "ok", result.text
    case.parts[part] = np.concatenate([SUPPLIED[part], film])
    assert status(case, "open:sound") == "FAIL"


def test_empty_air_outside_the_joint_is_no_sound_opening(changed: Changed) -> None:
    assert status(changed(more="SOUND_BACK = 200"), "open:sound") == "FAIL"
    assert status(changed(more="SOUND_D = 80\nSOUND_BACK = 45"), "open:sound") == "FAIL"
    assert status(changed(edits={"TORSO_PLATE = ": "NO_THICKNESS = "}), "open:sound") == "open"


@pytest.mark.parametrize(
    ("more", "part", "dz"), [("TORSO_PLATE = 2", "torso", -2.5), ("WALL = 2", "head_back", 2.3)]
)
def test_a_thinner_declared_plate_cannot_hide_a_sound_barrier(
    changed: Changed, more: str, part: str, dz: float
) -> None:
    case = changed(more=more)
    assert status(case, "open:sound") == "ok"
    film = meshes.box((0, case.box_back + 9, case.source["Z_HEAD"] + dz), (50, 10, 0.01))
    case.parts[part] = np.concatenate([SUPPLIED[part], film])
    assert status(case, "open:sound") == "FAIL"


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
    assert status(changed(guide(opening + 4.1), more="WIRES_D = 3.5"), "mute:wires") == "FAIL"
    assert status(changed(guide(opening + 1.0)), "mute:wires") == "FAIL"
    assert status(changed(guide(opening + 1.0), more="WIRES_D = 0.8"), "mute:wires") == "ok"
    # A 2 mm bundle fits the vertical bore, but misses this side exit even though 90% would fit.
    assert status(changed(guide(opening + 1.9), more="WIRES_D = 2.0"), "mute:wires") == "FAIL"
    solid = meshes.cylinder((0, case.box_y, 149), 3.15, 20)
    assert status(changed(guide(opening + 4.1) | {"mute_plunger": solid}), "mute:wires") == "FAIL"


@pytest.mark.parametrize("wire", ["0", "-1", "3.5"])
def test_invalid_wire_or_too_wide_for_the_bore_fails(changed: Changed, wire: str) -> None:
    clear = meshes.box((0, 200, 0), (5, 5, 5))
    case = changed({"head_front": clear}, more=f"WIRES_D = {wire}")
    assert status(case, "mute:wires") == "FAIL"


def test_wire_must_pass_the_bore_as_well_as_the_side_opening(changed: Changed) -> None:
    clear = meshes.box((0, 200, 0), (5, 5, 5))
    case = changed({"head_front": clear}, more="WIRES_D = 2")
    assert status(case, "mute:wires") == "ok"
    top = meshes.bounds(SUPPLIED["mute_plunger"])[1][2]
    skin = meshes.box((0, case.box_y, top - 2), (3, 3, 0.01))
    case.parts["mute_plunger"] = np.concatenate([SUPPLIED["mute_plunger"], skin])
    assert status(case, "mute:wires") == "FAIL"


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


def test_the_seam_of_a_cap_in_two_pieces_is_measured(changed: Changed) -> None:
    edits = {'    "cap": cap,\n': '    "cap": cap,\n    "cap_floor": cap_floor,\n'}
    rim = [meshes.box((0, 0, 170), (40, 40, 6)), meshes.box((0, 0, 170), (20.6, 20.6, 6))[:, ::-1]]
    for shift, expected in ((0.0, "ok"), (0.2, "FAIL")):
        floor = meshes.box((0, shift, 169), (20, 20, 6))
        case = changed({"cap": np.concatenate(rim), "cap_floor": floor}, edits)
        assert status(case, "gap:cap_floor/cap") == expected
    case.closed.discard("cap_floor")
    assert status(case, "gap:cap_floor/cap") == "open"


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


# What the case needs, whatever its source says ------------------------------
def test_a_source_cannot_change_how_many_pieces_the_case_needs(changed: Changed, tmp_path: Path) -> None:
    folder = tmp_path / "print"
    folder.mkdir()
    write_stl(folder / "wing_glow_left.stl", inlay(changed(), "left", 0))
    shutil.copy(CASE / "print" / "head_front.stl", folder)

    def check(more: str) -> set[str]:
        changed(more=more)  # writes the source
        return failed(check_print.check(folder, tmp_path / "changed.py"))

    pieces = {"pieces:wing_glow_left", "pieces:head_front"}
    assert pieces <= check("") and pieces <= check('PART_PIECES = {"cap_floor": 1}')
    lenient = check('PART_PIECES = {"wing_glow_left": 1, "head_front": 5}')
    assert pieces | {"source:PART_PIECES"} <= lenient
    right = check('PART_PIECES = {"wing_glow_left": 2, "wing_glow_right": 2}')
    assert "source:PART_PIECES" not in right


def test_one_inlay_is_not_enough_for_a_wing(changed: Changed) -> None:
    one = changed({"wing_glow_left": inlay(changed(), "left", 0)})
    assert status(one, "gap:wing_glow_left/wing_left") == "FAIL"


@pytest.mark.parametrize(
    ("up", "expected"),
    [(0.0, "ok"), (0.05, "ok"), (-0.3, "FAIL"), (-0.4, "FAIL"), (0.15, "FAIL"), (2.0, "FAIL")],
)
def test_the_plunger_hangs_above_the_box(changed: Changed, up: float, expected: str) -> None:
    moved = SUPPLIED["mute_plunger"] + np.array([0, 0, up])
    assert status(changed({"mute_plunger": moved}), "room:mute_plunger/BOX-3") == expected


# The maker's numbers --------------------------------------------------------
@pytest.mark.parametrize(("gap", "expected"), [(0.0, "FAIL"), (0.05, "ok"), (-0.01, "FAIL")])
def test_even_a_small_fit_needs_air_under_the_plunger(changed: Changed, gap: float, expected: str) -> None:
    case = changed(more="FIT = 0.05")
    top = meshes.bounds(case.box3)[1][2]
    case.parts["mute_plunger"] = meshes.box((0, case.box_y, top + gap + 1), (2, 2, 2))
    assert status(case, "room:mute_plunger/BOX-3") == expected


def test_rounding_to_stl_precision_does_not_create_air(changed: Changed, tmp_path: Path) -> None:
    case = changed(more="FIT = 0.05\nBOX_Z = 109.6")
    top = meshes.bounds(case.box3)[1][2]
    path = tmp_path / "flush.stl"
    write_stl(path, meshes.box((0, case.box_y, top + 1), (2, 2, 2)))
    case.parts["mute_plunger"] = meshes.read_stl(path)
    assert status(case, "room:mute_plunger/BOX-3") == "FAIL"


UPRIGHT = {
    "BRACKET_W, BRACKET_D, BRACKET_H = 70.5, 22.5, 18.8": "BRACKET_W, BRACKET_D, BRACKET_H = 70.5, 18.8, 22.5"
}


def test_what_builds_on_a_wrong_bracket_is_no_pass(changed: Changed) -> None:
    keys = ["path:bracket/torso", "tool:back left head screw", "hole:bracket inserts", "tool:bracket screws"]
    keys += ["screw:bracket", "room:bracket"]
    results = run(changed(more=given(WAY)), *keys)
    assert with_status(list(results.values()), "open") == set(keys)
    assert all("wrong stand-in" in found.text for found in results.values())
    assert status(changed(), "maker:bracket size") == "FAIL"
    assert status(changed(edits=UPRIGHT), "maker:bracket size") == "ok"
    assert status(changed(edits={"BOX_SINK = 1.8": "BOX_SINK = 15.1"}), "maker:BOX-3 in bracket") == "ok"


@pytest.mark.parametrize(("mounted", "sink"), [(False, 1.8), (False, 15.1), (True, 1.8), (True, 15.1)])
def test_size_alone_cannot_validate_the_mount(changed: Changed, mounted: bool, sink: float) -> None:
    parts = {"torso": wall() - np.array([0, 1.85, 0])} if mounted else {}
    case = changed(parts, UPRIGHT | {"BOX_SINK = 1.8": f"BOX_SINK = {sink}"})
    assert status(case, "maker:bracket size") == "ok"
    assert status(case, "maker:bracket wall") == ("ok" if mounted else "FAIL")
    assert status(case, "maker:BOX-3 in bracket") == ("ok" if sink == 15.1 else "FAIL")
    assert status(case, "path:bracket/torso") == ("ok" if mounted and sink == 15.1 else "open")
    assert status(case, "tool:bracket screws") == "open"  # still a vertical tool for the old shelf


def test_the_box_must_actually_sit_at_the_declared_depth(changed: Changed) -> None:
    case = changed(edits=UPRIGHT, more="BOX_SINK = 15.1")  # too late to change BOX_Z
    assert status(case, "maker:BOX-3 in bracket") == "FAIL"


def wall(
    axis: int = 1,
    up: float = 0.0,
    apart: float = 60.0,
    below: float = 9.0,
    bore: float = 4,
    opening: float = 4,
) -> Any:
    """A wall with the maker's template, its holes 5.5 mm below the top of the stand-in."""
    y, z = -11.6, 79.15 - 5.5 + up  # front flush with the rear of the supplied stand-in
    solid = [meshes.box((0, y, z - 5), (90, 4, 40))]
    for side in (-1, 1):
        length = bore if axis == 1 else 40
        at = (side * apart / 2, y, z if axis == 1 else z - 5)
        solid.append(meshes.cylinder(at, 1.65, length, axis=axis)[:, ::-1])
    return np.concatenate([*solid, meshes.box((0, y, z - below), (66, opening, 10))[:, ::-1]])


@pytest.mark.parametrize(
    "torso",
    [
        wall(bore=3),
        wall(opening=3.99),
        np.concatenate([wall(), meshes.box((-30.8, -9.8, 73.65), (0.5, 0.01, 1))]),
        np.concatenate([wall(), meshes.box((30, -13.5, 73.65), (2, 0.01, 2))]),
        np.concatenate([wall(), meshes.box((14, -11.1, 65), (5, 0.01, 2))]),
        wall() + np.array([0, 16.6, 0]),
    ],
    ids=["blind holes", "blind cutout", "left edge", "right entry", "board blocked", "too far back"],
)
def test_the_template_must_go_through_the_whole_wall(changed: Changed, torso: Any) -> None:
    assert status(changed({"torso": torso}), "maker:bracket wall") == "FAIL"


@pytest.mark.parametrize(
    ("torso", "expected"),
    [
        (wall(), "ok"),
        (wall(up=3.0), "FAIL"),
        (wall(apart=56.0), "FAIL"),
        (wall(below=12.0), "FAIL"),
        (wall(axis=2), "FAIL"),
    ],
    ids=["as the template", "off the stand-in", "holes too close", "opening too low", "upright holes"],
)
def test_the_bracket_needs_the_wall_of_the_maker(changed: Changed, torso: Any, expected: str) -> None:
    assert status(changed({"torso": torso}), "maker:bracket wall") == expected


def test_the_plunger_has_to_meet_the_button_only(changed: Changed) -> None:
    middle = changed().box_y
    for forward, radius, expected in ((2.5, 2.2, "ok"), (0.0, 2.2, "FAIL"), (2.5, 3.15, "FAIL")):
        plunger = meshes.cylinder((0, middle - forward, 149), radius, 20)
        assert status(changed({"mute_plunger": plunger}), "maker:mute button") == expected


def test_nothing_leans_on_boot_and_reset(changed: Changed) -> None:
    top, middle = changed().source["BOX_TOP"], changed().box_y
    for below, gap, expected in (
        (30.0, 0.3, "ok"),
        (17.6, 0.3, "FAIL"),
        (42.6, 0.3, "FAIL"),
        (17.6, -0.3, "FAIL"),
        (42.6, -0.3, "FAIL"),
        (42.6, 0.0, "FAIL"),
        (17.6, 1.0, "ok"),
        (17.6, 1.5, "ok"),
    ):
        rib = meshes.box((-33.0 - gap - 2.5, middle, top - below), (5, 10, 4))
        clear = meshes.box((0, 200, 0), (5, 5, 5))
        case = changed({"head_front": rib, "head_back": clear, "torso": clear})
        assert status(case, "maker:side buttons") == expected


@pytest.mark.parametrize("below", [17.6, 42.6])
def test_a_narrower_box_cannot_hide_a_rib_at_a_button(changed: Changed, below: float) -> None:
    case = changed(more="BOX_W = 64")
    clear = meshes.box((0, 200, 0), (5, 5, 5))
    rib = meshes.box((-35.8, case.box_y, case.source["BOX_TOP"] - below), (5, 10, 4))
    case.parts.update(torso=clear, head_back=clear, head_front=rib)
    assert status(case, "maker:side buttons") == "open"


@pytest.mark.parametrize("more", ["BOX_W = 65.9", "BOX_H = 62", "BOX_D = 16"])
def test_an_incorrect_box_invalidates_measurements_against_it(changed: Changed, more: str) -> None:
    case = changed(more=more)
    for key in (
        "maker:side buttons",
        "maker:mute button",
        "mute:travel",
        "open:microphones",
        "place:BOX-3",
        "hold:BOX-3 left",
        "gap:torso/BOX-3",
        "maker:BOX-3 in bracket",
    ):
        assert status(case, key) == "open", key
    assert status(case, "maker:BOX-3 size") == "FAIL"
    assert status(case, "hole:base screws") == "ok"


@pytest.mark.parametrize("below", [17.6, 42.6])
def test_covered_button_is_not_an_air_gap(changed: Changed, below: float) -> None:
    case = changed()
    height = case.source["BOX_TOP"] - below
    # The obstacle encloses the entire required air gap. Neither of its x faces is in it.
    clear = meshes.box((0, 200, 0), (5, 5, 5))
    case.parts.update(
        torso=clear, head_back=clear, head_front=meshes.box((-33, case.box_y, height), (5, 8, 4))
    )
    found = run(case, "maker:side buttons")["maker:side buttons"]
    assert found.status == "FAIL" and "inside" in found.text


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
    """Follows the stand-in, as if it were the maker's bracket."""
    case.bracket_problem = ""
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
def test_documented_mesh_commands_cannot_sync_or_download() -> None:
    for file in (HARDWARE / "README.md", HARDWARE / "print-list.md", CASE / "check_print.py"):
        text = file.read_text(encoding="utf-8")
        assert "uv run --offline --no-sync python ../hardware/case/check_print.py" in text
        assert "uv run python ../hardware/case/check_print.py" not in text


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
        ("pins:head", ["32 mm3", "head_front is 1.2 mm deep", "in a loose piece of head_front"]),
        ("mute:wires", ["opening 4.0 mm high", "blocked at every sampled height"]),
        ("open:sound", ["493 mm2", "403 mm2"]),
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
class Body:
    """As much of a CAD solid as check_fit.py uses. ``shared`` and ``left`` are what the library returns
    if another body is intersected with this one, or this one is taken away from another body."""

    def __init__(self, volume: float = 1000.0, valid: bool = True, null: bool = False) -> None:
        self.volume, self.is_valid, self.is_null = volume, valid, null
        self.shared: Any = None
        self.left: Any = None

    def __mul__(self, other: "Body") -> "Body":
        return other

    def __and__(self, other: "Body") -> Any:
        return given_back(other.shared)

    def __sub__(self, other: "Body") -> Any:
        return given_back(other.left) if other.left is not None else self

    def fuse(self, other: "Body") -> "Body":
        return self


EMPTY = Body(0.0, null=True)  # what the library calls valid as well


def given_back(result: Any) -> Any:
    if isinstance(result, Exception):
        raise result
    return result


CadCheck = Callable[..., tuple[int, str]]


@pytest.fixture
def cad_check(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> CadCheck:
    """check_fit.py with a stand-in for the CAD library, which has not run here."""

    def start(
        parts: dict[str, Any],
        left: Any = EMPTY,
        shell: Any = None,
        depth: float = 18.8,
        width: float = 66.0,
        sink: float = 15.1,
        shelf: bool = False,
    ) -> tuple[int, str]:
        library, case = ModuleType("build123d"), ModuleType("pebbo_case")
        align = type("Align", (), {"CENTER": 0, "MIN": 1})
        shape = lambda *_, **__: Body()  # noqa: E731
        library.__dict__.update(Align=align, Box=shape, Cylinder=shape, Pos=shape)
        numbers = "BOX_Z BOX_W BOX_D BOX_H Z_HEAD BRACKET_DROP BRACKET_H BRACKET_W BRACKET_D BASE_H Z_TORSO"
        case.__dict__.update({name: 1.0 for name in f"{numbers} LED_RING_T LED_RING_OD LED_RING_ID".split()})
        makers = {name: partial(given_back, part) for name, part in parts.items()}
        shell = shell or Body()
        shell.left = left
        case.__dict__.update(BRACKET_W=70.5, BRACKET_D=depth, BRACKET_H=22.5 + 18.8 - depth)
        case.__dict__.update(BOX_W=width, BOX_H=61.0, BOX_D=16.6, BOX_SINK=sink, BOX_Z=30.5 - sink)
        if shelf:
            case.__dict__["BRACKET_SCREW_OFFSET"] = 6.5
        case.__dict__.update(box_y=lambda: 0.0, PARTS=makers, head_outer=lambda: shell, torso_solid=Body)
        monkeypatch.setitem(sys.modules, "build123d", library)
        monkeypatch.setitem(sys.modules, "pebbo_case", case)
        monkeypatch.delitem(sys.modules, "check_fit", raising=False)
        check_fit = import_module("check_fit")
        monkeypatch.delitem(sys.modules, "check_fit")
        code = check_fit.main()
        return code, capsys.readouterr().out

    return start


def sharing(result: Any) -> Body:
    body = Body()
    body.shared = result
    return body


@pytest.mark.parametrize("nothing", [None, EMPTY, Body(0.0), Body(0.4), Body(-0.4)])
def test_the_cad_check_passes_if_nothing_is_shared(cad_check: CadCheck, nothing: Any) -> None:
    """None is what the library documents for no intersection, an empty body is what a Part makes of it."""
    code, text = cad_check({"ring": sharing(nothing), "base": sharing(nothing)}, left=nothing or EMPTY)
    assert (code, "NOT CHECKED" in text, "COLLISION" in text) == (0, False, False)


UNUSABLE = [
    ValueError("null shape"),
    Body(float("nan")),
    Body(float("inf")),
    Body(float("-inf")),
    Body(-5.0),
    Body(0.0, valid=False),
]
REASONS = ["not worked out", "nan", "inf", "-inf", "negative", "invalid"]


@pytest.mark.parametrize("result", UNUSABLE, ids=REASONS)
def test_the_cad_check_fails_without_a_usable_result(cad_check: CadCheck, result: Any) -> None:
    code, text = cad_check({"ring": Body(), "base": sharing(result)})
    assert code == 1
    assert "NOT CHECKED LED ring with base" in text and "NOT CHECKED ring with base" in text
    code, text = cad_check({"ring": Body()}, left=result)
    assert code == 1 and "NOT CHECKED BOX-3 outside the case" in text


@pytest.mark.parametrize(
    "body",
    [None, EMPTY, Body(valid=False), Body(float("nan")), Body(float("inf")), Body(0.0), Body(-1000.0)],
    ids=["None", "empty", "invalid", "nan", "inf", "no volume", "inside out"],
)
def test_the_cad_check_fails_for_an_unusable_body(cad_check: CadCheck, body: Any) -> None:
    """An empty part would share nothing with anything."""
    code, text = cad_check({"ring": Body(), "base": body})
    assert code == 1 and "NOT CHECKED base: " in text and "with base" not in text
    if body is not None:
        code, text = cad_check({"ring": Body()}, shell=body)
        assert code == 1 and "NOT CHECKED BOX-3 outside the case" in text


def test_the_cad_check_rejects_a_narrow_box(cad_check: CadCheck) -> None:
    code, text = cad_check({"ring": Body()}, width=64)
    assert code == 1 and "NOT CHECKED BOX-3 main unit" in text


def test_the_cad_check_fails_with_a_bracket_that_lies_down(cad_check: CadCheck) -> None:
    code, text = cad_check({"ring": Body()}, depth=22.5)
    assert code == 1 and "NOT CHECKED BOX-3 bracket: " in text


def test_the_cad_check_rejects_the_old_shelf_and_shallow_seat_even_with_correct_size(
    cad_check: CadCheck,
) -> None:
    for result in (cad_check({"ring": Body()}, sink=1.8), cad_check({"ring": Body()}, shelf=True)):
        assert result[0] == 1 and "NOT CHECKED BOX-3 bracket: " in result[1]


def test_the_cad_check_fails_without_parts(cad_check: CadCheck) -> None:
    assert cad_check({})[0] == 1


def test_the_cad_check_reports_a_collision_in_its_exit_code(cad_check: CadCheck) -> None:
    code, text = cad_check({"ring": Body(), "base": sharing(Body(5.0))})
    assert code == 1 and "COLLISION ring with base: 5.0 mm3" in text
    code, text = cad_check({"ring": Body()}, left=Body(5.0))
    assert code == 1 and "BOX-3 outside the case: 5.0 mm3" in text
