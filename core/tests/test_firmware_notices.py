"""The licence notices of the body firmware. Checking a real build needs one, see its README."""

import copy
import json
import re
import shutil
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

FIRMWARE = Path(__file__).parents[2] / "hardware" / "firmware"
LOCK = (FIRMWARE / "xiaozhi" / "dependencies.lock").read_text(encoding="utf-8")


@pytest.fixture
def notices(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(FIRMWARE))
    monkeypatch.delitem(sys.modules, "notices", raising=False)
    import notices  # type: ignore[import-not-found]

    return notices  # type: ignore[no-any-return]


@pytest.fixture
def inventory(notices: ModuleType) -> dict[str, Any]:
    return copy.deepcopy(notices.load())


def linker_map(*items: str) -> str:
    """A map as the linker writes it, with each item at an address of its own."""
    lines = [
        f" .text  0x{0x42000000 + 64 * number:08x}  0x40 C:/w/{item}" for number, item in enumerate(items)
    ]
    return "\n".join(["Archive member included", "", "Linker script and memory map", "", *lines, ""])


def make_build(notices: ModuleType, inventory: dict[str, Any], folder: Path, *extra: str) -> Path:
    """A build folder that has exactly what the inventory names, and ``extra``."""
    claims = {claim for entry in inventory["image"] for claim in entry.get("objects", [])}
    items = [claim.replace("*", "x") if "(" in claim else f"{claim}(code.c.obj)" for claim in sorted(claims)]
    for name in notices.MAPS:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(linker_map(*items, *extra), encoding="utf-8")
    shutil.copy(FIRMWARE / "xiaozhi" / "dependencies.lock", folder)
    for name, text in inventory["texts"].items():
        for file in text.get("package_files", []):
            (folder / file).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(notices.text_path(name), folder / file)
    return folder


def test_the_notices_cover_the_pinned_sources(notices: ModuleType, inventory: dict[str, Any]) -> None:
    assert notices.check_inventory(inventory, LOCK) == []


def test_every_pinned_component_is_read_from_the_lock(notices: ModuleType) -> None:
    manifest = (FIRMWARE / "xiaozhi" / "idf_component.yml").read_text(encoding="utf-8")
    wanted = dict(re.findall(r"^  (\S+/\S+): ==(\S+)$", manifest, re.MULTILINE))
    assert notices.locked_components(LOCK) == wanted


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ("version: 9.5.0\n", "version: 9.5.1\n", "lvgl/lvgl: locked 9.5.1, in the inventory 9.5.0"),
        ("  78/uart-uhci:\n", "  78/other:\n", "78/other: locked 0.4.1, in the inventory None"),
    ],
)
def test_another_component_needs_a_new_check(
    notices: ModuleType, inventory: dict[str, Any], old: str, new: str, problem: str
) -> None:
    assert old in LOCK
    assert problem in notices.check_inventory(inventory, LOCK.replace(old, new))


def test_another_firmware_commit_or_font_needs_a_new_check(
    notices: ModuleType, inventory: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(notices.build_firmware, "COMMIT", "0" * 40)
    monkeypatch.setattr(notices.build_firmware, "FONT", "cbin/font_new_20_4.bin")
    problems = notices.check_inventory(inventory, LOCK)
    assert len(problems) == 2
    assert problems[0].startswith("xiaozhi-esp32 is now 000")
    assert problems[1] == "No entry for the font in the assets: font_new_20_4.bin"


def test_missing_changed_and_unused_texts_are_found(
    notices: ModuleType, inventory: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shutil.copytree(FIRMWARE / "notices", tmp_path / "notices")
    monkeypatch.setattr(notices, "NOTICES", tmp_path / "notices")
    texts = tmp_path / "notices" / "texts"
    assert notices.check_inventory(inventory, LOCK) == []
    (texts / "noto-emoji.txt").unlink()
    (texts / "lvgl.txt").write_text("Permission is hereby granted, free of charge", encoding="utf-8")
    (texts / "stray.txt").write_text("stray", encoding="utf-8")
    assert set(notices.check_inventory(inventory, LOCK)) == {
        "Missing text: noto-emoji.txt",
        "Noto Emoji: no text of OFL-1.1",
        "Text differs from the checked one: lvgl.txt",
        "Text without an entry: stray.txt",
    }


def test_line_endings_of_the_checkout_do_not_matter(notices: ModuleType) -> None:
    assert notices.digest(b"a\r\nb\r\n") == notices.digest(b"a\nb\n") != notices.digest(b"a\nb")


@pytest.mark.parametrize("licence", ["GPL-3.0-or-later", "MIT AND GPL-2.0-only", "CC-BY-NC-4.0"])
def test_other_licences_are_refused(notices: ModuleType, inventory: dict[str, Any], licence: str) -> None:
    inventory["image"][2]["licence"] = licence
    problems = notices.check_inventory(inventory, LOCK)
    assert problems == [f"xiaozhi-esp32: not an accepted licence: {licence.split(' AND ')[-1]}"]


def test_only_objects_with_bytes_in_the_image_count(notices: ModuleType) -> None:
    text = """Archive member included
 .text 0x42000000 0x10 before/libmap.a(header.c.obj)
Linker script and memory map

 .text  0x42000020  0x40 C:/some where/libone.a(kept.c.obj)
 .rodata.a_long_section_name
                0x3c000020  0x8 esp-idf/two/libtwo.a(wrapped.S.obj)
 .text  0x00000000  0x40 esp-idf/libthree.a(discarded.c.obj)
 .text  0x42000060  0x0 esp-idf/libfour.a(empty.c.obj)
 .debug_info  0x00000100  0x40 esp-idf/libfive.a(debug.c.obj)
 .text  0x42000080  0x4 /opt/gcc/crtbegin.o
 *fill*  0x42000090  0x4
                0x42000094  _end = ABSOLUTE (.)
"""
    assert notices.linked_objects(text) == {"libone.a(kept.c.obj)", "libtwo.a(wrapped.S.obj)", "crtbegin.o"}
    with pytest.raises(ValueError, match="Not a linker map"):
        notices.linked_objects("something else")


def test_a_build_with_exactly_the_listed_parts_passes(
    notices: ModuleType, inventory: dict[str, Any], tmp_path: Path
) -> None:
    assert notices.check_build(inventory, make_build(notices, inventory, tmp_path)) == []


@pytest.mark.parametrize(
    "item",
    [
        "libunknown.a(code.c.obj)",
        "crtbegin.o",
        # The library has an entry, but content needs its own.
        "lib78__xiaozhi-fonts.a(font_noto_sans_basic_30_4.c.obj)",
        "liblvgl__lvgl.a(lv_font_unscii_8.c.obj)",
        "libmain.a(smile.png.S.obj)",
        "libmain.a(page.html.S.obj)",
    ],
)
def test_a_part_without_an_entry_is_found(
    notices: ModuleType, inventory: dict[str, Any], tmp_path: Path, item: str
) -> None:
    build = make_build(notices, inventory, tmp_path, item)
    assert notices.check_build(inventory, build) == [f"In the image without an entry: {item}"]


def test_a_listed_part_that_is_gone_is_found(
    notices: ModuleType, inventory: dict[str, Any], tmp_path: Path
) -> None:
    build = make_build(notices, inventory, tmp_path)
    inventory["image"][0]["objects"].append("libgone.a")
    problems = notices.check_build(inventory, build)
    assert problems == [f"{inventory['image'][0]['name']}: libgone.a is not in the image"]


def test_other_components_and_licence_files_in_the_build_are_found(
    notices: ModuleType, inventory: dict[str, Any], tmp_path: Path
) -> None:
    build = make_build(notices, inventory, tmp_path)
    (build / "dependencies.lock").write_text("other", encoding="utf-8")
    (build / "managed_components/lvgl__lvgl/LICENCE.txt").write_text("other", encoding="utf-8")
    assert notices.check_build(inventory, build) == [
        "The build used other components than dependencies.lock",
        "managed_components/lvgl__lvgl/LICENCE.txt is not the text in lvgl.txt",
    ]


def test_a_folder_without_a_finished_build_does_not_pass(
    notices: ModuleType, inventory: dict[str, Any], tmp_path: Path
) -> None:
    assert notices.check_build(inventory, tmp_path) == [
        "No finished build in the given folder: build/xiaozhi.map is missing"
    ]


def test_the_written_notices_have_every_entry_text_and_open_point(
    notices: ModuleType,
    inventory: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = tmp_path / "NOTICES.txt"
    monkeypatch.setattr(sys, "argv", ["notices.py", "--write", str(target)])
    monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
    notices.main()
    written = target.read_text(encoding="utf-8")
    for entry in inventory["image"]:
        assert entry["name"] in written
        for name in entry["texts"]:
            assert notices.text_path(name).read_text(encoding="utf-8").strip() in written
    said = capsys.readouterr().out
    for gap in inventory["gaps"]:
        assert gap["missing"] in written
        assert gap["missing"] in said
    assert "no clearance to pass an image on" in said


def test_nothing_is_written_while_something_is_missing(
    notices: ModuleType, inventory: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "NOTICES.txt"
    inventory["pins"]["compiler"] = "another"
    monkeypatch.setattr(notices, "load", lambda: inventory)
    monkeypatch.setattr(sys, "argv", ["notices.py", "--write", str(target)])
    with pytest.raises(SystemExit, match="compiler is now"):
        notices.main()
    assert not target.exists()


def test_the_inventory_names_no_local_path() -> None:
    text = (FIRMWARE / "notices" / "inventory.json").read_text(encoding="utf-8")
    assert not re.search(r"[A-Za-z]:[\\/](?!/)|/Users/|/home/", text)
    assert json.loads(text)["gaps"]
