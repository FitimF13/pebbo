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
# A header that no package has, and an object to put its code into.
HEADER = "esp-idf/components/new/include/new.h"
ITEM = "libmain.a(application.cc.obj)"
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


def add_header(notices: Path, header: str, lines: list[str]) -> None:
    """One more header with code in the image, with what it states itself."""
    with (notices / "header-code.txt").open("a", encoding="utf-8", newline="\n") as listed:
        listed.write("\n".join([header, *(f"\t{line}" for line in lines), f"\tcode\t{ITEM}\t8", ""]))


def runtime_entry(inventory: dict[str, Any]) -> dict[str, Any]:
    entry: dict[str, Any] = next(entry for entry in inventory["image"] if "GPL" in entry["licence"])
    return entry


def test_the_inventory_fits_the_pinned_sources(notices: ModuleType, inventory: dict[str, Any]) -> None:
    assert notices.check_inventory(inventory, LOCK) == []


def test_every_file_of_the_board_code_is_listed_as_pebbos(inventory: dict[str, Any]) -> None:
    """Otherwise it would count as code of xiaozhi-esp32, whose entry stands for the whole library."""
    entry = next(entry for entry in inventory["image"] if entry["name"] == "Pebbo's board code")
    files = {f"libmain.a({file.name}.obj)" for file in (FIRMWARE / "pebbo-box-3").glob("*.cc")}
    assert set(entry["objects"]) == files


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
    wanted = "objects, assets or headers" if field == "objects" else field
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


@pytest.mark.parametrize("gaps", [None, {}, "none", [{}], [{"about": "Fonts", "missing": ""}]])
def test_a_missing_or_silent_list_of_open_points_is_an_error(
    notices: ModuleType, inventory: dict[str, Any], gaps: Any
) -> None:
    said = ["The open points are missing, or one says nothing"]
    inventory["gaps"] = gaps
    assert notices.check_inventory(inventory, LOCK) == said
    del inventory["gaps"]
    assert notices.check_inventory(inventory, LOCK) == said


def test_todays_open_points_cannot_be_left_out(notices: ModuleType, inventory: dict[str, Any]) -> None:
    named = {point for entry in inventory["image"] for point in entry.get("open", [])}
    inventory["gaps"] = []
    problems = notices.check_inventory(inventory, LOCK)
    assert {f"An open point is missing: {point}" for point in named} <= set(problems)
    # Leaving them out of the entries as well does not help: the findings, the choice, the texts
    # without a source and the evidence still need them.
    for entry in inventory["image"]:
        entry.pop("open", None)
    said = "\n".join(notices.check_inventory(inventory, LOCK))
    for reason in (
        f"does not name its open point: {notices.RUNTIME_GAP}",
        f"does not name its open point: {notices.BOOST_GAP}",
        f"An open point is missing: {notices.RUNTIME_GAP}",
        "offers a choice of licences that no entry names as open",
        "Not compared with a local source, and not an open point: opus.txt",
        "espressif/esp_audio_codec: something is open in the evidence, but no open point is named",
    ):
        assert reason in said


def settled(notices: ModuleType, inventory: dict[str, Any], folder: Path) -> None:
    """Turn the inventory and its lists into those of an image without findings and open points."""
    gone = [entry for entry in inventory["image"] if entry.get("status") == "finding"]
    inventory["image"] = [entry for entry in inventory["image"] if entry not in gone]
    dropped = {
        header
        for header, found in notices.checked_headers().items()
        if any("GPL-" in licence for licence in found.licences)
        or any(notices.covers(entry, header) for entry in gone)
    }
    kept: list[str] = []
    header = ""
    for line in (folder / "header-code.txt").read_text(encoding="utf-8").split("\n"):
        header = header if line.startswith("\t") else line
        kept += [] if header in dropped else [line]
    (folder / "header-code.txt").write_text("\n".join(kept), encoding="utf-8")
    objects = notices.checked_objects() - notices.RUNTIME_OBJECTS
    (folder / "objects.txt").write_text("\n".join(sorted(objects)) + "\n", encoding="utf-8")
    code = notices.checked_headers()
    possible = {claim for item in objects for claim in notices.claim_for(item)}
    for entry in inventory["image"]:
        entry["open"] = []
        entry["objects"] = [claim for claim in entry.get("objects", []) if claim in possible]
        entry["evidence"] = notices.OPEN.sub("settled", entry["evidence"])
        claims = [
            claim
            for claim in entry.get("headers", [])
            if any(notices.covers({"headers": [claim]}, header) for header in code)
        ]
        entry["headers"] = claims
        used = {
            item for header, found in code.items() if notices.covers(entry, header) for item in found.objects
        }
        entry["header_objects"] = sorted(
            item for item in used if not notices.claim_for(item) & set(entry.get("objects", []))
        )
    inventory["image"] = [
        entry
        for entry in inventory["image"]
        if entry.get("objects") or entry.get("assets") or entry.get("headers")
    ]
    inventory["gaps"] = []
    used_texts = {name for entry in inventory["image"] for name in entry["texts"]}
    for name in inventory["texts"].keys() - used_texts:
        del inventory["texts"][name]
        (folder / "texts" / name).unlink()
    for text in inventory["texts"].values():
        text.setdefault("compared", {"a local file": "read"})


def test_an_image_without_open_points_and_findings_could_be_released(
    notices: ModuleType, inventory: dict[str, Any], own_notices: Path
) -> None:
    settled(notices, inventory, own_notices)
    assert notices.check_inventory(inventory, LOCK) == []
    assert notices.release_blocks(inventory, True) == []
    assert notices.release_blocks(inventory, False) == ["No build was compared: use --build"]
    assert notices.open_points(inventory).startswith("No point is open. This is neither a proof")
    # One point that an entry names is enough to stop it again.
    inventory["image"][0]["open"] = ["Fonts"]
    assert notices.check_inventory(inventory, LOCK) == ["An open point is missing: Fonts"]
    inventory["gaps"] = [{"about": "Fonts", "missing": "Their version.", "who": ["the maker"]}]
    assert notices.check_inventory(inventory, LOCK) == []
    assert notices.release_blocks(inventory, True) == ["Open point: Fonts"]


def test_evidence_that_calls_something_open_needs_an_open_point(
    notices: ModuleType, inventory: dict[str, Any]
) -> None:
    entry = next(entry for entry in inventory["image"] if entry["name"] == "LVGL")
    entry["evidence"] += " Its version is open."
    assert notices.check_inventory(inventory, LOCK) == [
        "LVGL: something is open in the evidence, but no open point is named"
    ]
    entry["evidence"] = "LICENCE.txt of the package, which calls itself open source."
    assert notices.check_inventory(inventory, LOCK) == []


def test_every_open_point_is_named_by_an_entry(notices: ModuleType, inventory: dict[str, Any]) -> None:
    named = {point for entry in inventory["image"] for point in entry.get("open", [])}
    assert named == {gap["about"] for gap in inventory["gaps"]}
    inventory["gaps"] = [gap for gap in inventory["gaps"] if gap["about"] != "Header files"]
    assert notices.check_inventory(inventory, LOCK) == ["An open point is missing: Header files"]


def test_third_party_code_in_the_audio_and_picture_libraries_is_open(inventory: dict[str, Any]) -> None:
    about = "Compiled audio and picture libraries"
    names = {entry["name"] for entry in inventory["image"] if about in entry.get("open", [])}
    packages = ("esp_audio_codec", "esp_audio_effects", "esp_image_effects", "esp_new_jpeg")
    assert names == {f"espressif/{name}" for name in packages}
    gap = next(gap for gap in inventory["gaps"] if gap["about"] == about)
    assert "belong to which codec" in gap["missing"]


@pytest.mark.parametrize(
    ("expression", "choices"),
    [
        ("MIT", [{"MIT"}]),
        ("(MIT)", [{"MIT"}]),
        ("MIT OR Zlib AND BSD-3-Clause", [{"MIT"}, {"Zlib", "BSD-3-Clause"}]),
        ("MIT AND (Zlib OR GPL-2.0-only)", [{"MIT", "Zlib"}, {"MIT", "GPL-2.0-only"}]),
        ("GPL-3.0-or-later WITH GCC-exception-3.1", [{"GPL-3.0-or-later WITH GCC-exception-3.1"}]),
    ],
)
def test_a_licence_expression_leaves_these_choices(
    notices: ModuleType, expression: str, choices: list[set[str]]
) -> None:
    assert notices.offers(expression) == choices
    # Each choice is enough, but only as a whole.
    for choice in choices:
        assert notices.licence_covered(expression, choice)
        assert not notices.licence_covered(expression, {"Apache-2.0", *list(choice)[1:]})


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        *((name, True) for name in ("GPL", "GPLv2", "gpl-2.0-only", "GNU GPL v3", "LGPLv2.1+", "AGPL-3.0")),
        *((name, True) for name in ("LicenseRef-GPL", "GNU Lesser General Public License")),
        *((name, False) for name in ("MIT", "MPL-2.0", "Apache-2.0", "no terms", "-", "generated")),
    ],
)
def test_the_gpl_is_known_in_every_spelling(notices: ModuleType, name: str, expected: bool) -> None:
    assert notices.is_gpl(name) == expected


@pytest.mark.parametrize(
    "expression", ["", "MIT Zlib", "MIT AND", "OR MIT", "(MIT", "MIT)", "()", "MIT, Zlib"]
)
def test_what_is_no_licence_expression_is_never_covered(notices: ModuleType, expression: str) -> None:
    with pytest.raises(ValueError, match="Not a licence expression"):
        notices.offers(expression)
    assert not notices.licence_covered(expression, {"MIT", "Zlib", ""})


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


HEADER_NOTICES = (
    (
        "lwIP",
        "lwip-headers.txt",
        ("Dominik Spies", "Jasper Verschueren", "Joel Cunningham", "Dirk Ziegelmeier"),
    ),
    ("lwIP", "lwip-headers.txt", ("Marc Boucher", "Global Election Systems")),
    ("ESP-IDF", "esp-idf-headers.txt", ("Francesco Giancane", "BSD-2-Clause-FreeBSD AND Apache-2.0")),
    (
        "wpa_supplicant",
        "wpa-supplicant-headers.txt",
        ("2011-2012, Qualcomm Atheros", "2017, Qualcomm Atheros"),
    ),
    ("LVGL", "lvgl-headers.txt", ("2024 EDGEMTech Ltd.",)),
)
NEW_HOLDER_HEADERS = (
    "esp-idf/components/lwip/lwip/src/include/lwip/acd.h",
    "esp-idf/components/lwip/lwip/src/include/lwip/prot/acd.h",
    "esp-idf/components/lwip/lwip/src/include/lwip/autoip.h",
    "esp-idf/components/lwip/lwip/src/include/lwip/if_api.h",
    "esp-idf/components/lwip/lwip/src/include/lwip/priv/sockets_priv.h",
    "esp-idf/components/lwip/lwip/src/include/lwip/prot/ieee.h",
    "esp-idf/components/lwip/lwip/src/include/lwip/prot/iana.h",
    "esp-idf/components/lwip/lwip/src/include/netif/ppp/ppp_impl.h",
    "esp-idf/components/lwip/port/include/netinet/tcp.h",
    "esp-idf/components/esp_libc/platform_include/endian.h",
    "esp-idf/components/wpa_supplicant/src/common/wnm_sta.h",
    "esp-idf/components/wpa_supplicant/src/common/dpp.h",
    "xiaozhi-esp32/managed_components/lvgl__lvgl/src/indev/lv_indev_gesture.h",
)


@pytest.mark.parametrize(("name", "text", "words"), HEADER_NOTICES)
def test_the_notices_of_the_headers_belong_to_the_entry_of_their_package(
    notices: ModuleType, inventory: dict[str, Any], name: str, text: str, words: tuple[str, ...]
) -> None:
    entry = next(entry for entry in inventory["image"] if entry["name"] == name)
    content = notices.text_path(text).read_text(encoding="utf-8")
    assert text in entry["texts"]
    assert inventory["texts"][text]["compared"]
    for word in words:
        assert word in content
    assert notices.check_inventory(inventory, LOCK) == []
    entry["texts"].remove(text)
    assert f"Text without an entry: {text}" in notices.check_inventory(inventory, LOCK)


def test_the_header_whose_notice_names_no_licence_is_checked_in_a_build(
    notices: ModuleType, inventory: dict[str, Any], build: Path
) -> None:
    header = "managed_components/lvgl__lvgl/src/indev/lv_indev_gesture.h"
    assert notices.check_build(inventory, build) == []
    (build / header).write_text("another holder", encoding="utf-8")
    assert notices.check_build(inventory, build) == [f"Missing or not the checked file: {header}"]


def test_the_headers_with_instructions_in_the_image_are_listed_and_counted(
    notices: ModuleType, inventory: dict[str, Any]
) -> None:
    code = notices.checked_headers()
    assert list(code) == sorted(code)
    assert {path.split("/")[0] for path in code} == {"compiler", "esp-idf", "xiaozhi-esp32"}
    read = {
        line.split("\t")[0]
        for line in (FIRMWARE / "notices" / "headers.txt").read_text(encoding="utf-8").splitlines()
        if not line.startswith("#")
    }
    assert len(read) == 1830
    assert set(code) <= read
    assert set(NEW_HOLDER_HEADERS) <= read
    gap = next(gap for gap in inventory["gaps"] if gap["about"] == "Header files")
    size = sum(sum(header.objects.values()) for header in code.values())
    objects = {item for header in code.values() for item in header.objects}
    assert (
        f"{len(code)} of the 1830 headers as the origin of instructions in the image, "
        f"{size} bytes in {len(objects)} objects" in gap["known"]
    )
    own = [header for path, header in code.items() if "/include/c++/" in path]
    assert f"{len(own)} of them are the compiler's own C++ headers" in gap["known"]
    assert all(notices.RUNTIME_LICENCE in header.licences for header in own)
    # Not one of the headers whose holders were new is among them, and the point says what that does not show.
    assert not set(code) & set(NEW_HOLDER_HEADERS)
    assert len(NEW_HOLDER_HEADERS) == 13
    rest = next(gap for gap in inventory["gaps"] if "Notices of headers without code" in gap["about"])
    assert rest["who"] == ["this project"]
    assert "line tables do not show constants, macros and data layouts" in rest["missing"]
    # What no text has is listed, and it is only from headers without code in the image.
    lines = (FIRMWARE / "notices" / "header-notices.txt").read_text(encoding="utf-8").splitlines()
    unknown = [line for line in lines if re.match(r"\d+\t-\t", line)]
    users = {line[1:] for line in lines if line.startswith("\t")}
    assert (
        f"5 paragraphs and {len(unknown) - 5} copyright lines are in no text, from {len(users)} headers"
        in (rest["missing"])
    )
    assert users <= read - set(code)


def test_the_runtime_finding_names_compiled_objects_and_header_code_apart(
    notices: ModuleType, inventory: dict[str, Any]
) -> None:
    entry = runtime_entry(inventory)
    code = notices.checked_headers()
    compiled_here = {
        item for path, header in code.items() if "/include/c++/" in path for item in header.objects
    }
    assert set(entry["header_objects"]) == compiled_here
    assert len(compiled_here) == 52
    assert not compiled_here & notices.RUNTIME_OBJECTS
    assert "32 objects of libstdc++ and libgcc" in entry["evidence"]
    assert "54 headers of libstdc++, all with that notice, in 52 objects" in entry["evidence"]
    entry["header_objects"].remove("libmain.a(application.cc.obj)")
    entry["header_objects"].append("liblog.a(log.c.obj)")
    assert notices.check_inventory(inventory, LOCK) == [
        f"{entry['name']}: header code in libmain.a(application.cc.obj) is not named",
        f"{entry['name']}: no header code of it in liblog.a(log.c.obj)",
    ]


def test_every_line_of_the_header_code_needs_an_entry(notices: ModuleType, inventory: dict[str, Any]) -> None:
    """Without the entries' claims, each of the 221 headers is a problem, and each with all its objects."""
    code = notices.checked_headers()
    objects = notices.checked_objects()
    for entry in inventory["image"]:
        entry.pop("headers", None)
        entry.pop("header_objects", None)
    assert notices.check_headers(inventory, {}, objects) == [
        f"No entry for the header {path}, with code in {', '.join(sorted(header.objects))}"
        for path, header in code.items()
    ]


@pytest.mark.parametrize("lines", [[], ["licence\tMIT"]])
def test_a_header_of_an_unknown_package_is_found(
    notices: ModuleType, inventory: dict[str, Any], own_notices: Path, lines: list[str]
) -> None:
    add_header(own_notices, HEADER, lines)
    assert notices.check_inventory(inventory, LOCK) == [
        f"No entry for the header {HEADER}, with code in {ITEM}"
    ]


@pytest.mark.parametrize(
    ("lines", "problem"),
    [
        (["licence\tApache-2.0", "copyright\tCopyright 2015-2020 Espressif Systems (Shanghai) CO LTD"], None),
        (["licence\tApache-2.0 OR MIT"], None),
        (
            ["licence\tApache-2.0 OR GPL-2.0-or-later"],
            "offers a choice of licences that no entry names as open",
        ),
        (
            ["licence\tApache-2.0 AND (Apache-2.0 OR GPL-2.0-only)"],
            "offers a choice of licences that no entry names as open",
        ),
        (["licence\tApache-2.0 OR GPLv2"], "offers a choice of licences that no entry names as open"),
        (["licence\tApache-2.0 OR lgpl-2.1-only"], "offers a choice of licences that no entry names as open"),
        ([], None),
        (["licence\tMIT"], "no entry for its licence: MIT"),
        (["licence\tApache-2.0 AND MIT"], "no entry for its licence: Apache-2.0 AND MIT"),
        (["licence\tApache-2.0", "licence\tGPL"], "no entry for its licence: GPL"),
        (["licence\tnot recognised"], "no entry for its licence: not recognised"),
        (
            ["licence\tApache-2.0", "copyright\tCopyright (c) 2020 Example Ltd"],
            "not in the texts of its entries: Copyright (c) 2020 Example Ltd",
        ),
    ],
)
def test_a_header_of_a_known_package_needs_its_licence_and_holder_there(
    notices: ModuleType,
    inventory: dict[str, Any],
    own_notices: Path,
    lines: list[str],
    problem: str | None,
) -> None:
    add_header(own_notices, HEADER, lines)
    entry = next(entry for entry in inventory["image"] if entry["name"] == "ESP-IDF")
    entry["headers"].append("esp-idf/components/new/")
    entry["header_objects"] = sorted({*entry["header_objects"], ITEM})
    expected = [f"{HEADER}: {problem}"] if problem else []
    assert notices.check_inventory(inventory, LOCK) == expected


def test_the_choice_between_licences_stays_open(notices: ModuleType, inventory: dict[str, Any]) -> None:
    gap = next(gap for gap in inventory["gaps"] if gap["about"] == notices.CHOICE_GAP)
    assert gap["who"] == ["the owner"]
    offers = [
        path
        for path, header in notices.checked_headers().items()
        if any("GPL-2.0" in licence for licence in header.licences)
    ]
    assert {path.split("/")[-1] for path in offers} >= {"list.h", "os.h", "wpabuf.h"}
    for entry in inventory["image"]:
        entry["open"] = [point for point in entry.get("open", []) if point != notices.CHOICE_GAP]
    # The evidence for Mbed TLS calls the choice open as well.
    assert notices.check_inventory(inventory, LOCK) == [
        "Mbed TLS and TF-PSA-Crypto: something is open in the evidence, but no open point is named",
        *(f"{path}: offers a choice of licences that no entry names as open" for path in offers),
    ]


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        ("esp-idf/new.h\tnot recognised\t1", "esp-idf/new.h: terms that are not recognised"),
        ("esp-idf/new.h\tno terms\t1", "esp-idf/new.h: has no terms, and no record of where they are"),
        ("esp-idf/new.h\tGPL-2.0-only\t1", "esp-idf/new.h: only under the GPL: GPL-2.0-only"),
        ("esp-idf/new.h\tGPLv2\t1", "esp-idf/new.h: only under the GPL: GPLv2"),
        ("esp-idf/new.h\tgpl-2.0-only\t1", "esp-idf/new.h: only under the GPL: gpl-2.0-only"),
        ("esp-idf/new.h\tGNU GPL v3\t1", "esp-idf/new.h: only under the GPL: GNU GPL v3"),
        ("esp-idf/new.h\tLGPLv2.1+\t1", "esp-idf/new.h: only under the GPL: LGPLv2.1+"),
        (
            "esp-idf/new.h\tGPL-3.0-or-later WITH GCC-exception-3.1\t1",
            "esp-idf/new.h: only under the GPL: GPL-3.0-or-later WITH GCC-exception-3.1",
        ),
        ("esp-idf/new.h\tMIT; LGPL\t1", "esp-idf/new.h: only under the GPL: LGPL"),
        (
            "esp-idf/new.h\tMIT AND (GPL-2.0-only OR GPL-3.0-only)\t1",
            "esp-idf/new.h: only under the GPL: MIT AND (GPL-2.0-only OR GPL-3.0-only)",
        ),
        (
            "esp-idf/new.h\tGPL-3.0-only WITH GCC-exception-3.1\t1",
            "esp-idf/new.h: only under the GPL: GPL-3.0-only WITH GCC-exception-3.1",
        ),
        ("esp-idf/new.h\tno terms", "headers.txt: A line is not understood, or there is none"),
    ],
)
def test_a_header_whose_terms_are_not_known_is_found(
    notices: ModuleType, inventory: dict[str, Any], own_notices: Path, line: str, problem: str
) -> None:
    with (own_notices / "headers.txt").open("a", encoding="utf-8", newline="\n") as listed:
        listed.write(f"{line}\n")
    assert notices.check_inventory(inventory, LOCK) == [problem]


def test_headers_without_terms_say_where_theirs_are(notices: ModuleType, inventory: dict[str, Any]) -> None:
    recorded = inventory["headers_without_terms"]
    assert len(recorded) == 20
    recorded["esp-idf/other.h"] = recorded.pop("compiler/picolibc/include/alloca.h")
    assert notices.check_inventory(inventory, LOCK) == [
        "compiler/picolibc/include/alloca.h: has no terms, and no record of where they are",
        "esp-idf/other.h: has terms or was not read",
    ]


def test_picolibcs_own_names_for_licences_are_only_covered_by_its_text(notices: ModuleType) -> None:
    assert notices.licence_covered("LicenseRef-Picolibc-Other-1", {"LicenseRef-Picolibc"})
    assert not notices.licence_covered("LicenseRef-Picolibc-Other-1", {"BSD-3-Clause", "MIT"})
    assert not notices.licence_covered("no terms", {"BSD-3-Clause", "MIT"})


def test_evidence_does_not_say_more_than_was_read(inventory: dict[str, Any]) -> None:
    evidence = {entry["name"]: entry["evidence"] for entry in inventory["image"]}
    assert "only Opus" not in evidence["espressif/esp_audio_codec"]
    assert "Only the encoder" not in evidence["espressif/esp_new_jpeg"]
    assert "The other five objects have no line table" in evidence["Picolibc"]
    gap = next(gap for gap in inventory["gaps"] if gap["about"] == "Picolibc")
    assert "are concluded from their names" in gap["missing"]


def test_an_image_cannot_be_released_while_anything_forbids_it(
    notices: ModuleType,
    inventory: dict[str, Any],
    build: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "NOTICES.txt"
    monkeypatch.setattr(notices, "load", lambda: inventory)
    monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
    arguments = ["notices.py", "--build", str(build), "--release", "--write", str(target)]
    monkeypatch.setattr(sys, "argv", arguments)
    with pytest.raises(SystemExit) as stopped:
        notices.main()
    # A text as the code of SystemExit is printed as an error, and the program ends with 1.
    said = str(stopped.value.code)
    for gap in inventory["gaps"]:
        assert f"Open point: {gap['about']}" in said
    assert "Not accepted by the project: Boost smart pointers in libstdc++ (BSL-1.0)" in said
    assert not target.exists()
    # Findings, and a missing build, are reasons of their own.
    assert len(notices.release_blocks({**inventory, "gaps": []}, True)) == 2
    accepted: dict[str, Any] = {"image": [], "gaps": []}
    assert notices.release_blocks(accepted, False) == ["No build was compared: use --build"]
    assert notices.release_blocks(accepted, True) == []


def test_a_new_object_with_known_header_code_is_found(
    notices: ModuleType, inventory: dict[str, Any], own_notices: Path
) -> None:
    listed = own_notices / "header-code.txt"
    header = "compiler/xtensa-esp-elf/include/c++/15.2.0/bits/std_function.h"
    item = "liblog.a(log.c.obj)"
    assert (
        item
        not in listed.read_text(encoding="utf-8").partition(f"\n{header}\n")[2].partition("\ncompiler/")[0]
    )
    text = listed.read_text(encoding="utf-8")
    first = text.index("\tcode\t", text.index(f"\n{header}\n"))
    listed.write_text(f"{text[:first]}\tcode\t{item}\t4\n{text[first:]}", encoding="utf-8")
    problems = notices.check_inventory(inventory, LOCK)
    assert f"{runtime_entry(inventory)['name']}: header code in {item} is not named" in problems


@pytest.mark.parametrize("name", ["FreeRTOS kernel", "wpa_supplicant", "TLSF allocator in ESP-IDF"])
def test_the_copyright_lines_of_header_code_must_be_in_the_texts(
    notices: ModuleType, inventory: dict[str, Any], name: str
) -> None:
    """The text that was added for the headers of each of these packages cannot go again."""
    entry = next(entry for entry in inventory["image"] if entry["name"] == name)
    entry["texts"] = [text for text in entry["texts"] if not text.endswith("-headers.txt")]
    problems = notices.check_inventory(inventory, LOCK)
    assert any("not in the texts of its entries: " in problem for problem in problems)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "# only a comment\n",
        "a.h\n",
        "\tcode\tliba.a(b.o)\t4\n",
        "a.h\n\tcode\tliba.a(b.o)\n",
        "a.h\n\tcode\tliba.a(b.o)\t0\n",
        "a.h\n\tcode\tliba.a(b.o)\t4\n\tcode\tliba.a(b.o)\t4\n",
        "a.h\n\tcode\tliba.a(b.o)\t4\na.h\n\tcode\tliba.a(c.o)\t4\n",
        "a.h\n\tnote\tsomething\n\tcode\tliba.a(b.o)\t4\n",
        "a.h\nb.h\n\tcode\tliba.a(b.o)\t4\n",
        None,
    ],
)
def test_a_damaged_list_of_header_code_does_not_pass(
    notices: ModuleType, inventory: dict[str, Any], own_notices: Path, text: str | None
) -> None:
    if text is None:
        (own_notices / "header-code.txt").unlink()
    else:
        (own_notices / "header-code.txt").write_text(text, encoding="utf-8")
    problems = notices.check_inventory(inventory, LOCK)
    assert len(problems) == 1
    assert problems[0].startswith("header-code.txt: ")


def test_claims_without_header_code_are_found(notices: ModuleType, inventory: dict[str, Any]) -> None:
    entry = next(entry for entry in inventory["image"] if entry["name"] == "LVGL")
    entry["headers"].append("xiaozhi-esp32/managed_components/other/")
    entry["header_objects"].append(entry["header_objects"][0])
    assert notices.check_inventory(inventory, LOCK) == [
        "LVGL: no header in xiaozhi-esp32/managed_components/other/ has code in the checked image",
        "LVGL: an object is named twice for its header code",
    ]


@pytest.mark.parametrize("change", ["status", "another header", "an object", "open", "a second"])
def test_boost_is_only_a_finding_for_two_headers(
    notices: ModuleType, inventory: dict[str, Any], change: str
) -> None:
    entry = next(entry for entry in inventory["image"] if entry["licence"] == notices.BOOST_LICENCE)
    name = entry["name"]
    assert notices.BOOST_LICENCE not in notices.WORDING
    expected = f"{name}: other files than the two headers of the checked image"
    if change == "status":
        del entry["status"]
        expected = f"{name}: BSL-1.0 is not accepted, only recorded once as a finding"
    elif change == "another header":
        entry["headers"].append("compiler/xtensa-esp-elf/include/c++/15.2.0/bits/std_function.h")
    elif change == "an object":
        entry["objects"] = ["libmain.a"]
    elif change == "open":
        entry["open"] = []
        expected = f"{name}: does not name its open point: {notices.BOOST_GAP}"
    else:
        inventory["image"].append({**entry, "name": "Second"})
        expected = "Second: BSL-1.0 is not accepted, only recorded once as a finding"
    assert expected in notices.check_inventory(inventory, LOCK)


@pytest.mark.parametrize(
    "guess",
    [
        "Probably from Feather.",
        "The names point to WebRTC.",
        "It could be version 1.4.",
        "Assumed to be Opus.",
    ],
)
def test_evidence_has_no_guess(notices: ModuleType, inventory: dict[str, Any], guess: str) -> None:
    entry = next(entry for entry in inventory["image"] if entry["name"] == "Noto Emoji")
    entry["evidence"] += f" {guess}"
    problems = notices.check_inventory(inventory, LOCK)
    assert len(problems) == 1
    assert problems[0].startswith("Noto Emoji: a guess in the evidence: ")


def test_what_is_only_concluded_is_an_open_point(notices: ModuleType, inventory: dict[str, Any]) -> None:
    entries = {entry["name"]: entry for entry in inventory["image"]}
    for name in (
        "Noto Sans",
        "Noto Emoji",
        "Material Symbols Outlined",
        "Feather icons in the Wi-Fi setup page",
        "MQTT message code in espressif/mqtt",
        "WebRTC audio processing in esp-sr",
        "Opus in esp_audio_codec",
        "FreeBSD net80211 in the Wi-Fi library",
        "Picolibc",
    ):
        assert entries[name]["open"], name
    point = entries["Feather icons in the Wi-Fi setup page"]["open"][0]
    inventory["gaps"] = [gap for gap in inventory["gaps"] if gap["about"] != point]
    assert notices.check_inventory(inventory, LOCK) == [f"An open point is missing: {point}"]


def test_a_text_is_compared_with_a_local_source_or_open(
    notices: ModuleType, inventory: dict[str, Any]
) -> None:
    del inventory["texts"]["lwip.txt"]["compared"]
    gap = next(gap for gap in inventory["gaps"] if gap["about"] == notices.TEXTS_GAP)
    assert len(gap["texts"]) == 12
    assert all(name in gap["missing"] for name in gap["texts"])
    gap["texts"].remove("opus.txt")
    gap["texts"].append("lvgl.txt")
    assert notices.check_inventory(inventory, LOCK) == [
        "Not compared with a local source, and not an open point: lwip.txt",
        "Not compared with a local source, and not an open point: opus.txt",
        "Compared or unknown, but still an open point: lvgl.txt",
    ]


def test_the_text_of_picolibc_is_the_one_of_the_compiler_package(
    notices: ModuleType, inventory: dict[str, Any]
) -> None:
    compiler = notices.build_firmware.COMPILER
    entry = next(entry for entry in inventory["image"] if entry["name"] == "Picolibc")
    text = inventory["texts"]["picolibc.txt"]
    assert entry["texts"] == ["picolibc.txt"]
    assert f"/releases/download/{compiler}/" in entry["source"]
    assert f"share/licenses/picolibc/COPYING.picolibc in the compiler package {compiler}" in text["source"]
    assert "tools/tools.json of the pinned ESP-IDF" in text["source"]
    assert text["sha256"] == "1e427387b690483dad761268beb0f09a824ecba6132c4dfee78d1fb21a6e75b5"
    content = notices.text_path("picolibc.txt").read_text(encoding="utf-8")
    assert len(re.findall(r"^Files:", content, re.MULTILINE)) == 400
    # The only file under the general entry stays an open point, and it is not listed by name.
    gap = next(gap for gap in inventory["gaps"] if gap["about"] == "Picolibc")
    assert "newlib/libm/machine/xtensa/sf_sqrt.c" in gap["missing"]
    assert "newlib/libm/machine/xtensa/sf_sqrt.c" not in content
    assert gap["who"] == ["a download after an audit"]


def test_every_runtime_object_names_its_files_and_how_far_their_notice_was_read(
    notices: ModuleType, inventory: dict[str, Any]
) -> None:
    entry = runtime_entry(inventory)
    assert set(entry["files"]) == notices.RUNTIME_OBJECTS
    states = [state for files in entry["files"].values() for state in files.values()]
    assert len({file for files in entry["files"].values() for file in files}) == 48
    assert entry["files"]["libstdc++.a(tree.o)"] == {"libstdc++-v3/src/c++98/tree.cc": "read in GCC 15.2.0"}
    assert entry["files"]["libgcc.a(_sqrtf.o)"] == {"libgcc/config/xtensa/ieee754-sf.S": "not read"}
    assert entry["files"]["libstdc++.a(eh_term_handler.o)"] == {}
    assert set(states) == set(notices.RUNTIME_NOTICE)
    # Sources that the compiler package does not contain were not read, and nothing says otherwise.
    for files in entry["files"].values():
        for file, state in files.items():
            if file.endswith((".cc", ".S")) and "tree.cc" not in file:
                assert state == "not read", file
    gap = next(gap for gap in inventory["gaps"] if gap["about"] == notices.RUNTIME_GAP)
    assert set(gap["who"]) == set(notices.WHO) - {"this project"}
    assert "30 runtime sources" in gap["missing"]
    assert "eligible compilation processes" in gap["missing"]
    assert "The project rule against bundled GPL code is unchanged." in gap["missing"]


@pytest.mark.parametrize("change", ["no record", "one object less", "another object", "a state of its own"])
def test_the_record_of_the_runtime_files_cannot_be_thinned_out(
    notices: ModuleType, inventory: dict[str, Any], change: str
) -> None:
    entry = runtime_entry(inventory)
    expected = f"{entry['name']}: the source files are not recorded for exactly the runtime objects"
    if change == "no record":
        del entry["files"]
    elif change == "one object less":
        del entry["files"]["libstdc++.a(tree.o)"]
    elif change == "another object":
        entry["files"]["libstdc++.a(regex.o)"] = {}
    else:
        entry["files"]["libgcc.a(_sqrtf.o)"]["libgcc/config/xtensa/ieee754-sf.S"] = "surely fine"
        expected = f"{entry['name']}: a source file without a known state of its notice"
    assert notices.check_inventory(inventory, LOCK) == [expected]


def test_the_runtime_exception_stays_an_open_point_even_if_every_notice_were_read(
    notices: ModuleType, inventory: dict[str, Any]
) -> None:
    entry = runtime_entry(inventory)
    for files in entry["files"].values():
        for file in files:
            files[file] = "read in GCC 15.2.0"
    assert notices.check_inventory(inventory, LOCK) == []
    inventory["gaps"] = [gap for gap in inventory["gaps"] if gap["about"] != notices.RUNTIME_GAP]
    assert notices.check_inventory(inventory, LOCK) == ["An open point is missing: GCC runtime objects"]


@pytest.mark.parametrize("who", [None, [], "the maker", ["somebody"], ["the maker", "a guess"]])
def test_an_open_point_names_who_can_settle_it(
    notices: ModuleType, inventory: dict[str, Any], who: Any
) -> None:
    assert all(gap["who"] and set(gap["who"]) <= set(notices.WHO) for gap in inventory["gaps"])
    gap = inventory["gaps"][0]
    if who is None:
        del gap["who"]
    else:
        gap["who"] = who
    assert notices.check_inventory(inventory, LOCK) == [
        f"Open point without somebody who can settle it: {gap['about']}"
    ]


def test_what_compiled_libraries_say_about_themselves_is_kept_apart_from_what_is_open(
    inventory: dict[str, Any],
) -> None:
    gaps = {gap["about"]: gap for gap in inventory["gaps"]}
    for about in (
        "Compiled libraries of esp-sr",
        "Opus in esp_audio_codec",
        "FreeBSD code in the Wi-Fi library",
    ):
        assert gaps[about]["who"] == ["the maker"]
        assert "mark of GCC" in gaps[about]["known"]
    assert "Names are no proof of origin" in gaps["Compiled libraries of esp-sr"]["missing"]
    assert "speex_resampler_" in gaps["Compiled libraries of esp-sr"]["known"]
    assert "libopus unknown-fixed" in gaps["Opus in esp_audio_codec"]["missing"]
    assert "Which files and versions of FreeBSD" in gaps["FreeBSD code in the Wi-Fi library"]["missing"]
    # No entry claims the names that only look like another project's.
    claimed = json.dumps(inventory["image"])
    assert "athena" not in claimed
    assert "Speex" not in claimed and "speex" not in claimed


def test_passing_an_image_on_stays_blocked_while_points_are_open(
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
    blocked = f"{len(inventory['gaps'])} points are open. No image may be passed on while one of them is."
    assert len(inventory["gaps"]) == 18
    for said in (target.read_text(encoding="utf-8"), capsys.readouterr().out):
        assert blocked in said
        for gap in inventory["gaps"]:
            assert f"- {gap['about']}: {gap['missing']} Can be settled by: {', '.join(gap['who'])}." in said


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
    assert f"Header code under {notices.RUNTIME_LICENCE} is in 52 more objects." in said
    assert (
        "Header code: instructions from 54 of its headers are in 52 objects compiled in the build" in written
    )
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
