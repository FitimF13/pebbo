"""The rules of the body firmware's build script. Building itself needs ESP-IDF, see docs/devices.md."""

import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

FIRMWARE = Path(__file__).parents[2] / "hardware" / "firmware"


@pytest.fixture
def builder(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(FIRMWARE))
    monkeypatch.delitem(sys.modules, "build_firmware", raising=False)
    import build_firmware  # type: ignore[import-not-found]

    return build_firmware  # type: ignore[no-any-return]


@pytest.fixture
def packer(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(FIRMWARE))
    import face_assets  # type: ignore[import-not-found]

    return face_assets  # type: ignore[no-any-return]


AT_HOME = {
    "http://192.168.1.50:8100": "http://192.168.1.50:8100/xiaozhi/ota/",
    "192.168.1.50": "http://192.168.1.50:8100/xiaozhi/ota/",
    "http://10.0.0.7/": "http://10.0.0.7:8100/xiaozhi/ota/",
    "http://172.31.255.1:9000": "http://172.31.255.1:9000/xiaozhi/ota/",
    "http://127.0.0.1:8100": "http://127.0.0.1:8100/xiaozhi/ota/",
}
NOT_A_CORE = [
    "",
    "http://pebbo.local:8100",
    "http://example.com",
    "http://203.0.113.7:8100",
    "http://172.32.0.1:8100",
    "http://169.254.1.1:8100",
    "http://0.0.0.0:8100",
    "http://[fd00::1]:8100",
    "http://192.168.1.50:0",
    "http://192.168.1.50:99999",
    "http://192.168.1:8100",
    "http://192.168.001.50:8100",
    "https://192.168.1.50:8100",
    "ws://192.168.1.50:8100",
    "http://name:secret@192.168.1.50:8100",
    "http://192.168.1.50:8100/other/",
    "http://192.168.1.50:8100?to=example.com",
    "http://192.168.1.50:8100#part",
]


@pytest.mark.parametrize(("core", "expected"), AT_HOME.items())
def test_the_body_is_built_for_a_core_at_home(builder: ModuleType, core: str, expected: str) -> None:
    assert builder.ota_address(core) == expected


@pytest.mark.parametrize("core", NOT_A_CORE)
def test_the_body_is_never_built_for_another_server(builder: ModuleType, core: str) -> None:
    with pytest.raises(SystemExit):
        builder.ota_address(core)


def test_the_core_must_be_named(builder: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["build_firmware.py"])
    with pytest.raises(SystemExit) as stopped:
        builder.main()
    assert stopped.value.code == 2


def test_every_source_is_pinned(builder: ModuleType) -> None:
    for commit in (builder.COMMIT, builder.IDF_COMMIT):
        assert re.fullmatch(r"[0-9a-f]{40}", commit)
    manifest = (FIRMWARE / "xiaozhi" / "idf_component.yml").read_text(encoding="utf-8")
    versions = dict(re.findall(r'^  ([\w-]+/[\w-]+):\s*"?([^"\n#]+?)"?\s*$', manifest, re.MULTILINE))
    assert len(versions) >= 20
    lock = (FIRMWARE / "xiaozhi" / "dependencies.lock").read_text(encoding="utf-8")
    locked = {
        name: (digest, version)
        for name, digest, version in re.findall(
            r"^  ([\w-]+/[\w-]+):\n    component_hash: ([0-9a-f]{64})\n(?:    .*\n)*?    version: (\S+)$",
            lock,
            re.MULTILINE,
        )
    }
    # Everything that is downloaded is named with an exact version and has a checksum.
    assert {name: version.removeprefix("==") for name, version in versions.items()} == {
        name: version for name, (_, version) in locked.items()
    }


def test_the_build_uses_only_the_public_registry(
    builder: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IDF_COMPONENT_REGISTRY_URL", "https://registry.example.com/")
    monkeypatch.setenv("IDF_COMPONENT_API_TOKEN", "synthetic")
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    env = builder.build_environment(Path("work"))
    assert env["IDF_COMPONENT_REGISTRY_URL"] == "https://components.espressif.com/"
    assert "IDF_COMPONENT_API_TOKEN" not in env
    assert "MSYSTEM" not in env
    assert env["IDF_COMPONENT_STRICT_CHECKSUM"] == "1"


def test_a_setting_without_effect_stops_the_build(builder: ModuleType) -> None:
    wanted = "# comment\nCONFIG_A=y\nCONFIG_B=n\nCONFIG_C=n\nCONFIG_D=y\n"
    actual = "CONFIG_A=y\nCONFIG_C=y\n# CONFIG_D is not set\n"
    assert builder.ineffective_settings(wanted, actual) == ["CONFIG_C=n", "CONFIG_D=y"]


def test_foreign_addresses_in_the_program_are_found(builder: ModuleType) -> None:
    core = "http://192.168.1.50:8100/xiaozhi/ota/"
    harmless = f"\0{core}\0http://192.168.4.1\0http://www.w3.org/2000/svg\0https://\0".encode()
    assert builder.unexpected_addresses(harmless, core) == []
    foreign = (
        harmless
        + b"https://api.example.com/ota/\0mqtts://broker.example.com\0http://192.168.4.1.example.com\0"
    )
    assert builder.unexpected_addresses(foreign, core) == [
        "http://192.168.4.1.example.com",
        "https://api.example.com/ota/",
        "mqtts://broker.example.com",
    ]


def test_the_faces_go_behind_the_program(builder: ModuleType) -> None:
    image = builder.with_faces(b"program", b"faces")
    assert image[: len(b"program")] == b"program"
    assert image[builder.ASSETS_OFFSET :] == b"faces"
    assert set(image[len(b"program") : builder.ASSETS_OFFSET]) == {0xFF}
    with pytest.raises(SystemExit):
        builder.with_faces(b"x" * (builder.ASSETS_OFFSET + 1), b"faces")
    with pytest.raises(SystemExit):
        builder.with_faces(b"program", b"x" * (builder.ASSETS_SIZE + 1))


def test_faces_are_packed_as_the_firmware_reads_them(packer: ModuleType, tmp_path: Path) -> None:
    font = tmp_path / "font.bin"
    font.write_bytes(b"synthetic font")
    packed = packer.build(FIRMWARE / "faces" / "png", font)
    count, checksum, length = struct.unpack_from("<III", packed)
    body = packed[12:]
    assert length == len(body)
    assert checksum == sum(body) & 0xFFFF
    files = {}
    for entry in range(count):
        name, size, offset, width, height = struct.unpack_from("<32sIIHH", body, entry * 44)
        start = count * 44 + offset
        assert body[start : start + 2] == b"ZZ"
        files[name.rstrip(b"\0").decode()] = (body[start + 2 : start + 2 + size], width, height)
    assert files["font.bin"] == (b"synthetic font", 0, 0)
    index = json.loads(files["index.json"][0])
    faces = {face["name"]: face["file"] for face in index["emoji_collection"]}
    # Every face the core can ask for is there.
    from pebbo.devices.gateway import FACES

    assert set(FACES.values()) <= set(faces)
    for file in faces.values():
        content, width, height = files[file]
        assert content == (FIRMWARE / "faces" / "png" / file).read_bytes()
        assert width > 0
        assert height > 0


def test_a_broken_face_or_a_long_name_is_refused(packer: ModuleType) -> None:
    with pytest.raises(ValueError, match="Not a PNG"):
        packer.pack({"face.png": b"no image"})
    with pytest.raises(ValueError, match="too long"):
        packer.pack({"x" * 40: b""})


def test_the_firmware_accepts_the_same_addresses(builder: ModuleType, tmp_path: Path) -> None:
    """core_address.cc decides on the device what ota_address decides at build time."""
    compiler = os.environ.get("PEBBO_CXX") or shutil.which("c++") or shutil.which("g++")
    if compiler is None:
        pytest.skip("needs a C++20 compiler (or PEBBO_CXX)")
    program = tmp_path / ("addresses.exe" if os.name == "nt" else "addresses")
    source = tmp_path / "addresses.cc"
    source.write_text(
        '#include "core_address.h"\n#include <iostream>\n'
        "int main() { std::string line; while (std::getline(std::cin, line)) {"
        " auto core = ParseCoreAddress(line);"
        ' std::cout << (core ? core->host + ":" + std::to_string(core->port) : "refused") << "\\n"; } }\n',
        encoding="utf-8",
    )
    board = FIRMWARE / "pebbo-box-3"
    command = [*compiler.split(), "-std=c++20", f"-I{board}", str(source), str(board / "core_address.cc")]
    subprocess.run([*command, "-o", str(program)], check=True, timeout=300)  # noqa: S603
    good = {url: url.removeprefix("http://").removesuffix("/xiaozhi/ota/") for url in AT_HOME.values()}
    good["http://192.168.1.50/xiaozhi/ota/"] = "192.168.1.50:80"
    bad = [
        *NOT_A_CORE,
        *(f"{core}/xiaozhi/ota/" for core in NOT_A_CORE if core),
        "https://192.168.1.50:8100/xiaozhi/ota/",
        "http://192.168.1.50:8100/xiaozhi/ota",
        "http://192.168.1.50:8100/xiaozhi/ota/?a=b",
        "http://192.168.1.50:8100@example.com/xiaozhi/ota/",
        "http://192.168.1.50.example.com/xiaozhi/ota/",
        "http://192.168.1.50:/xiaozhi/ota/",
        "http://192.168.1.50:08100/xiaozhi/ota/",
        "http://192.168.1.+5:8100/xiaozhi/ota/",
        "http://192.168.1.50.1:8100/xiaozhi/ota/",
        "http:///xiaozhi/ota/",
    ]
    answers = subprocess.run(  # noqa: S603
        [str(program)],
        input="\n".join([*good, *bad]) + "\n",
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.splitlines()
    assert answers == [*good.values(), *("refused" for _ in bad)]
