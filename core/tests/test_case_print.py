"""The offline check of the printed case, on synthetic solids and on the supplied files."""

import re
import shutil
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
import pytest

HARDWARE = Path(__file__).parents[2] / "hardware"
CASE = HARDWARE / "case"
sys.path.insert(0, str(CASE))

import check_print  # type: ignore[import-not-found]  # noqa: E402
import meshes  # type: ignore[import-not-found]  # noqa: E402

SOURCE = check_print.Source(CASE / "pebbo_case.py")


def failed(results: list[Any]) -> set[str]:
    return {found.key for found in results if found.status == "FAIL"}


def write_stl(path: Path, mesh: Any) -> None:
    record = np.dtype([("normal", "<f4", 3), ("corners", "<f4", (3, 3)), ("attribute", "<u2")])
    rows = np.zeros(len(mesh), dtype=record)
    rows["corners"] = mesh
    path.write_bytes(bytes(80) + len(mesh).to_bytes(4, "little") + rows.tobytes())


def test_a_closed_solid_passes() -> None:
    for solid, volume in (
        (meshes.box((1, 2, 3), (10, 20, 30)), 6000.0),
        (meshes.cylinder((0, 0, 0), 5, 10, axis=1, sides=400), np.pi * 250),
    ):
        assert meshes.volume(solid) == pytest.approx(volume, rel=1e-3)
        assert failed(check_print.check_mesh("cube", solid)) == set()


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
            "loose:part",
        ),
    ],
    ids=["a hole", "inside out", "cuts itself", "a loose piece"],
)
def test_a_broken_solid_is_found(mesh: Any, key: str) -> None:
    assert key in failed(check_print.check_mesh("part", mesh))


def test_overlaps_and_gaps_have_the_right_size() -> None:
    block = meshes.box((0, 0, 0), (10, 10, 10))
    apart = meshes.meeting(block, meshes.box((10.3, 0, 0), (10, 10, 10)))
    assert (apart.overlap, apart.gap) == (0.0, pytest.approx(0.3))
    touching = meshes.meeting(block, meshes.box((0, 10, 0), (10, 10, 10)))
    assert (touching.overlap, touching.gap) == (0.0, pytest.approx(0.0))
    pushed_in = meshes.meeting(block, meshes.box((0, 0, 9), (10, 10, 10)))
    assert pushed_in.overlap == pytest.approx(100, rel=0.05)
    far = meshes.meeting(block, meshes.box((50, 0, 0), (10, 10, 10)))
    assert (far.overlap, far.gap) == (0.0, float("inf"))

    bore = np.concatenate([meshes.box((0, 0, 0), (20, 20, 10)), meshes.cylinder((0, 0, 0), 3.5, 10)[:, ::-1]])
    pin = meshes.cylinder((0, 0, 0), 3.15, 20)
    assert meshes.meeting(pin, bore, step=0.1).gap == pytest.approx(0.35, abs=0.02)


def test_a_part_inside_a_closed_one_has_no_way_out() -> None:
    inlay = meshes.box((0, 0, 0), (4, 4, 4))
    closed = np.concatenate([meshes.box((0, 0, 0), (10, 10, 10)), meshes.box((0, 0, 0), (6, 6, 6))[:, ::-1]])
    ways = [(axis, sign) for axis in range(3) for sign in (-1, 1)]
    assert all(meshes.obstruction(inlay, closed, *way) == pytest.approx(16, rel=0.3) for way in ways)
    floor = meshes.box((0, 0, -4), (10, 10, 2))
    assert [meshes.obstruction(inlay, floor, 2, sign) > 1 for sign in (-1, 1)] == [True, False]


def test_missing_unknown_and_damaged_files_are_named(tmp_path: Path) -> None:
    write_stl(tmp_path / "ring.stl", meshes.box((0, 0, 0), (1, 1, 1)))
    write_stl(tmp_path / "spare.stl", meshes.box((0, 0, 0), (1, 1, 1)))
    write_stl(tmp_path / "base.stl", meshes.box((0, 0, 0), (1, 1, 1)))
    (tmp_path / "base.stl").write_bytes((tmp_path / "base.stl").read_bytes()[:-1])
    parts, results = check_print.check_files(tmp_path, ["base", "ring", "torso"])
    assert set(parts) == {"ring"}
    assert failed(results) == {"files", "file:base"}
    assert "missing: torso, unknown: spare" in results[0].text


@pytest.mark.parametrize("scale", [1 / 25.4, 0.99, 1.01, 10.0])
def test_a_wrong_scale_is_found(scale: float) -> None:
    ring = meshes.read_stl(CASE / "print" / "ring.stl")
    assert failed(list(check_print.check_sizes(SOURCE, {"ring": ring}))) == set()
    assert failed(list(check_print.check_sizes(SOURCE, {"ring": ring * scale}))) == {"size:ring"}


def test_an_incomplete_set_fails_without_an_assembly(tmp_path: Path) -> None:
    shutil.copy(CASE / "print" / "ring.stl", tmp_path)
    assert failed(check_print.check(tmp_path, CASE / "pebbo_case.py")) == {"files", "assembly"}


def test_the_print_list_names_exactly_what_the_supplied_files_fail() -> None:
    """The files are known to be unfit for printing. Whoever repairs one also updates the list."""
    text = (HARDWARE / "print-list.md").read_text(encoding="utf-8")
    findings = text.split("## Findings that block printing")[1].split("\n## ")[0]
    listed = {
        key for row in re.findall(r"^\| (`.*?) \|", findings, re.M) for key in re.findall(r"`([^`]+)`", row)
    }
    assert failed(check_print.check(CASE / "print", CASE / "pebbo_case.py")) == listed


def test_the_print_list_has_every_part_once() -> None:
    text = (HARDWARE / "print-list.md").read_text(encoding="utf-8")
    parts = text.split("## Parts")[1].split("\n## ")[0]
    assert sorted(re.findall(r"^\| `(\w+)` \| 1 \|", parts, re.M)) == sorted(SOURCE.parts)
    assert len(SOURCE.parts) == 15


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
    import check_fit  # type: ignore[import-not-found]

    monkeypatch.delitem(sys.modules, "check_fit")
    assert check_fit.main() == code
