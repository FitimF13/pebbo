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
    lines = [f" .text  0x{0x42000000 + 64 * at:08x}  0x40 C:/w/{item}" for at, item in enumerate(items)]
    return "\n".join(["Archive member", "", "Linker script and memory map", "", *lines, "OUTPUT(x.elf)", ""])


@pytest.fixture
def build(notices: ModuleType, inventory: dict[str, Any], tmp_path: Path) -> Path:
    """A build folder with exactly the object files and package files of the checked image."""
    folder = tmp_path / "xiaozhi"
    for name in notices.MAPS:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(linker_map(*sorted(notices.checked_objects())), encoding="utf-8")
    shutil.copy(FIRMWARE / "xiaozhi" / "dependencies.lock", folder)
    for name, text in inventory["texts"].items():
        for file in text.get("package_files", []):
            (folder / file).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(notices.text_path(name), folder / file)
    # The real fonts, sounds and pages are not in the repository.
    for file in inventory["content_files"]:
        (folder / file).parent.mkdir(parents=True, exist_ok=True)
        (folder / file).write_bytes(file.encode())
        inventory["content_files"][file] = notices.digest(file.encode())
    return folder


@pytest.fixture
def own_notices(notices: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the notices that a test may change."""
    folder = tmp_path / "notices"
    shutil.copytree(FIRMWARE / "notices", folder)
    monkeypatch.setattr(notices, "NOTICES", folder)
    return folder


def runtime_entry(inventory: dict[str, Any]) -> dict[str, Any]:
    entry: dict[str, Any] = next(entry for entry in inventory["image"] if "GPL" in entry["licence"])
    return entry


def test_the_inventory_fits_the_pinned_sources(notices: ModuleType, inventory: dict[str, Any]) -> None:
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
    assert problems[0].startswith("xiaozhi-esp32 is now 000")
    assert problems[1:] == [
        "No entry for font_new_20_4.bin in the assets",
        "font_noto_sans_common_20_4.bin is not in the assets",
    ]


def test_missing_changed_and_unused_texts_are_found(
    notices: ModuleType, inventory: dict[str, Any], own_notices: Path
) -> None:
    texts = own_notices / "texts"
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


@pytest.mark.parametrize("licence", ["GPL-3.0-or-later", "MIT AND GPL-2.0-only", "CC-BY-NC-4.0", " "])
def test_other_licences_are_refused(notices: ModuleType, inventory: dict[str, Any], licence: str) -> None:
    inventory["image"][2]["licence"] = licence
    problems = notices.check_inventory(inventory, LOCK)
    assert problems == [f"xiaozhi-esp32: not an accepted licence: {licence.split(' AND ')[-1]}"]


def test_the_runtime_objects_are_only_a_finding(notices: ModuleType, inventory: dict[str, Any]) -> None:
    entry = runtime_entry(inventory)
    assert entry["status"] == "finding"
    assert entry["licence"] not in notices.WORDING
    assert set(entry["objects"]) == notices.RUNTIME_OBJECTS
    assert len(notices.RUNTIME_OBJECTS) == 32
    del entry["status"]
    assert notices.check_inventory(inventory, LOCK) == [
        f"{entry['name']}: {notices.RUNTIME_LICENCE} is not accepted, only recorded once as a finding"
    ]


@pytest.mark.parametrize("change", ["another object", "whole library", "one less", "an asset"])
def test_no_other_object_passes_as_a_runtime_object(
    notices: ModuleType, inventory: dict[str, Any], change: str
) -> None:
    entry = runtime_entry(inventory)
    if change == "another object":
        entry["objects"].append("libmain.a(main.cc.obj)")
    elif change == "whole library":
        entry["objects"] = ["libstdc++.a", "libgcc.a"]
    elif change == "one less":
        entry["objects"].remove("libgcc.a(_sqrtf.o)")
    else:
        entry["assets"] = ["index.json"]
    problem = f"{entry['name']}: other objects than the runtime objects of the checked image"
    assert problem in notices.check_inventory(inventory, LOCK)


@pytest.mark.parametrize("licence", ["{}", "MIT AND {}"])
def test_no_second_entry_may_name_the_runtime_exception(
    notices: ModuleType, inventory: dict[str, Any], licence: str
) -> None:
    second = {
        **runtime_entry(inventory),
        "name": "Second",
        "licence": licence.format(notices.RUNTIME_LICENCE),
    }
    inventory["image"].append(second)
    problems = notices.check_inventory(inventory, LOCK)
    assert any(problem.startswith("Second: ") and "not a" in problem for problem in problems)


@pytest.mark.parametrize("item", ["libstdc++.a(regex.o)", "libgcc.a(_divdi3.o)", "crtbegin.o"])
def test_another_runtime_object_is_found_even_if_somebody_lists_it(
    notices: ModuleType, inventory: dict[str, Any], build: Path, own_notices: Path, item: str
) -> None:
    (build / notices.MAPS[1]).write_text(linker_map(item), encoding="utf-8")
    assert notices.check_build(inventory, build) == [f"Not in the checked image: {item}"]
    with (own_notices / "objects.txt").open("a", encoding="utf-8") as objects:
        objects.write(f"{item}\n")
    # Neither the list alone nor a general claim of the library is enough.
    inventory["image"][2]["objects"] += [item.split("(")[0]] if "(" in item else []
    assert f"No entry for {item}" in notices.check_inventory(inventory, LOCK)


@pytest.mark.parametrize("field", ["name", "licence", "source", "evidence", "texts", "objects"])
@pytest.mark.parametrize("missing", [True, False])
def test_an_empty_entry_is_a_problem(
    notices: ModuleType, inventory: dict[str, Any], field: str, missing: bool
) -> None:
    number = next(at for at, entry in enumerate(inventory["image"]) if entry["name"] == "Noto Emoji")
    entry = inventory["image"][number]
    if missing:
        del entry[field]
    else:
        entry[field] = type(entry[field])()
    title = f"Entry {number + 1}" if field == "name" else "Noto Emoji"
    wanted = "objects or assets" if field == "objects" else field
    assert f"{title}: without {wanted}" in notices.check_inventory(inventory, LOCK)


def test_an_empty_inventory_or_object_list_does_not_pass(
    notices: ModuleType, inventory: dict[str, Any], build: Path, own_notices: Path
) -> None:
    (own_notices / "objects.txt").write_text("", encoding="utf-8")
    assert any(
        "is not in the checked image" in problem for problem in notices.check_inventory(inventory, LOCK)
    )
    assert len(notices.check_build(inventory, build)) > 1000
    inventory["image"] = [{}]
    assert any(problem.startswith("Entry 1: without") for problem in notices.check_inventory(inventory, LOCK))


@pytest.mark.parametrize("gaps", [[], [{}], [{"about": "Fonts", "missing": ""}]])
def test_open_points_cannot_be_left_out(
    notices: ModuleType, inventory: dict[str, Any], gaps: list[dict[str, str]]
) -> None:
    inventory["gaps"] = gaps
    assert notices.check_inventory(inventory, LOCK) == ["The open points are missing or empty"]


def test_the_flash_source_has_its_evidence_and_cannot_drop_out(
    notices: ModuleType, inventory: dict[str, Any], own_notices: Path
) -> None:
    item = "libspi_flash.a(spi_flash_hpm_enable.c.obj)"
    entry = next(entry for entry in inventory["image"] if entry["name"] == "ESP-IDF")
    assert "libspi_flash.a" in entry["objects"]
    assert "spi_flash_hpm_enable.c, git blob 6b303b0d01473b8627f77abee2c830fd7e152df2" in entry["evidence"]
    assert item in notices.checked_objects()
    entry["objects"].remove("libspi_flash.a")
    assert any(item in problem for problem in notices.check_inventory(inventory, LOCK))


def test_holders_named_only_in_headers_stay_open_until_their_notice_is_here(
    inventory: dict[str, Any],
) -> None:
    gap = next(gap for gap in inventory["gaps"] if gap["about"] == "Header files")
    texts = "\n".join(
        path.read_text(encoding="utf-8") for path in (FIRMWARE / "notices" / "texts").glob("*.txt")
    )
    for holder in (
        "Dominik Spies",
        "Jasper Verschueren",
        "Joel Cunningham",
        "Dirk Ziegelmeier",
        "Marc Boucher",
        "Global Election Systems",
        "Francesco Giancane",
        "Qualcomm Atheros",
        "EDGEMTech",
    ):
        assert (holder in gap["missing"]) != (holder in texts), holder


def test_only_objects_with_bytes_in_the_image_count(notices: ModuleType) -> None:
    text = """Archive member included
 .text 0x42000000 0x10 before/libmap.a(header.c.obj)
Linker script and memory map

LOAD C:/opt/crtn.o
 .text  0x42000020  0x40 C:/some where/libone.a(kept.c.obj)
 .rodata.a_long_section_name
                0x3c000020  0x8 esp-idf\\two\\libtwo.a(wrapped.S.obj)
 *fill*  0x3c000028  0x0~
 .text._ZNSt9exceptionD2Ev
                0x4200000c  0x5 no-rtti/libsix.a(after_a_gap.o)
 *fill*  0x3c000030  0x3~
 .text  0x42000050  0x4 esp-idf/libseven.a(after_another.c.obj)
 .text  0x00000000  0x40 esp-idf/libthree.a(discarded.c.obj)
 .text  0x42000060  0x0 esp-idf/libfour.a(empty.c.obj)
 .debug_info  0x00000100  0x40 esp-idf/libfive.a(debug.c.obj)
 .debug_line_str
                0x00000200  0x40 esp-idf/libfive.a(debug.c.obj)
 .text  0x42000080  0x4 /opt/gcc/crtbegin.o
 .rodata  0x42000090  0x4 assets/unknown.ttf
                0x42000094  _end = ABSOLUTE (.)
OUTPUT(x.elf elf32-xtensa-le)
 .text 0x42000000 0x10 after/libreference.a(table.c.obj)
""".replace("~", " ")  # the linker ends these lines with a space
    assert notices.linked_objects(text) == {
        "libone.a(kept.c.obj)",
        "libtwo.a(wrapped.S.obj)",
        "libsix.a(after_a_gap.o)",
        "libseven.a(after_another.c.obj)",
        "crtbegin.o",
        "unknown.ttf",
    }


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "Not a complete linker map"),
        ("something else", "Not a complete linker map"),
        (linker_map("liba.a(b.o)").partition("OUTPUT(")[0], "Not a complete linker map"),
        (linker_map("liba.a(b.o)").replace("Linker script", "Script"), "Not a complete linker map"),
        (linker_map(), "names no object file"),
        (linker_map("liba.a(b.o)").replace("  0x40 ", "  64 "), "not understood"),
    ],
)
def test_an_incomplete_map_is_an_error(
    notices: ModuleType, inventory: dict[str, Any], build: Path, text: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        notices.linked_objects(text)
    for name in notices.MAPS:
        original = (build / name).read_text(encoding="utf-8")
        (build / name).write_text(text, encoding="utf-8")
        problems = notices.check_build(inventory, build)
        assert len(problems) == 1
        assert problems[0].startswith(f"{name}: ")
        (build / name).write_text(original, encoding="utf-8")


def test_a_build_like_the_checked_image_has_no_difference(
    notices: ModuleType, inventory: dict[str, Any], build: Path
) -> None:
    assert notices.check_build(inventory, build) == []


@pytest.mark.parametrize(
    "item",
    [
        "libunknown.a(code.c.obj)",
        # A known library is not enough, whether the name shows a font or not.
        "lib78__xiaozhi-fonts.a(font_noto_sans_basic_30_4.c.obj)",
        "liblvgl__lvgl.a(lv_font_unscii_8.c.obj)",
        "libmain.a(my_glyphs.c.obj)",
        "libmain.a(smile.png.S.obj)",
        "unknown.ttf",
    ],
)
def test_an_unknown_file_in_the_build_is_found(
    notices: ModuleType, inventory: dict[str, Any], build: Path, item: str
) -> None:
    (build / notices.MAPS[1]).write_text(linker_map(item), encoding="utf-8")
    assert notices.check_build(inventory, build) == [f"Not in the checked image: {item}"]


@pytest.mark.parametrize("item", ["liblvgl__lvgl.a(lv_font_unscii_8.c.obj)", "libmain.a(page.html.S.obj)"])
def test_listed_content_still_needs_an_entry_of_its_own(
    notices: ModuleType, inventory: dict[str, Any], own_notices: Path, item: str
) -> None:
    with (own_notices / "objects.txt").open("a", encoding="utf-8") as objects:
        objects.write(f"{item}\n")
    assert notices.check_inventory(inventory, LOCK) == [f"No entry for {item}"]


def test_a_part_that_is_gone_is_found(notices: ModuleType, inventory: dict[str, Any], build: Path) -> None:
    gone = "libgcc.a(_sqrtf.o)"
    for name in notices.MAPS:
        (build / name).write_text(linker_map(*notices.checked_objects() - {gone}), encoding="utf-8")
    assert notices.check_build(inventory, build) == [f"Missing from this build: {gone}"]


def test_other_components_fonts_and_licence_files_in_the_build_are_found(
    notices: ModuleType, inventory: dict[str, Any], build: Path
) -> None:
    font = "managed_components/78__xiaozhi-fonts/src/font_noto_emoji_30_4.c"
    sound = "main/assets/common/popup.ogg"
    licence = "managed_components/lvgl__lvgl/LICENCE.txt"
    (build / "dependencies.lock").write_text("other", encoding="utf-8")
    (build / font).write_text("another font", encoding="utf-8")
    (build / sound).unlink()
    (build / licence).write_text("other", encoding="utf-8")
    assert set(notices.check_build(inventory, build)) == {
        "The build does not have the components of dependencies.lock",
        *(f"Missing or not the checked file: {file}" for file in (font, sound, licence)),
    }


@pytest.mark.parametrize("number", [0, 1])
def test_a_folder_without_a_finished_build_does_not_pass(
    notices: ModuleType, inventory: dict[str, Any], build: Path, number: int
) -> None:
    (build / notices.MAPS[number]).unlink()
    assert notices.check_build(inventory, build) == [
        f"No finished build in the given folder: {notices.MAPS[number]} is missing"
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
    for limit in notices.LIMITS:
        assert limit in written
        assert limit in said
    assert notices.NO_CLEARANCE in written
    assert notices.NO_CLEARANCE in said
    assert "No build was compared" in said
    assert notices.RUNTIME_LICENCE in said
    assert "Found, but not accepted by the project: 32 runtime objects" in said
    assert "Status: found in the image, not accepted by the project" in written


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
