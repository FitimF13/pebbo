"""The rules of the body firmware's build script. Building itself needs ESP-IDF, see docs/devices.md."""

import json
import os
import re
import shutil
import struct
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

FIRMWARE = Path(__file__).parents[2] / "hardware" / "firmware"
BOARD = FIRMWARE / "pebbo-box-3"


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
    builder: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("IDF_COMPONENT_REGISTRY_URL", "https://registry.example.com/")
    monkeypatch.setenv("IDF_COMPONENT_API_TOKEN", "synthetic")
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    env = builder.build_environment(tmp_path, tmp_path / "storage")
    assert env["IDF_COMPONENT_REGISTRY_URL"] == "https://components.espressif.com/"
    assert "IDF_COMPONENT_API_TOKEN" not in env
    assert "MSYSTEM" not in env
    assert env["IDF_COMPONENT_STRICT_CHECKSUM"] == "1"


def test_a_failed_build_leaves_no_image_that_looks_new(
    builder: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "pebbo-box-3.bin").write_bytes(b"flashed last month")
    (out / "pebbo-box-3.json").write_text("{}", encoding="utf-8")
    (out / "pebbo-box-3-check.bin").write_bytes(b"another image")

    def fail() -> Path:
        raise SystemExit("synthetic")

    monkeypatch.setattr(builder, "HERE", tmp_path)
    monkeypatch.setattr(builder, "check_sources", lambda _folder: None)
    monkeypatch.setattr(builder, "check_idf", fail)
    monkeypatch.setattr(sys, "argv", ["build_firmware.py", "--core", "192.168.1.50"])
    with pytest.raises(SystemExit, match="synthetic"):
        builder.main()
    # It is moved, not deleted, and the other kind of image is not touched.
    assert sorted(path.name for path in out.iterdir()) == ["earlier", "pebbo-box-3-check.bin"]
    [earlier] = (out / "earlier").iterdir()
    assert (earlier / "pebbo-box-3.bin").read_bytes() == b"flashed last month"
    assert (earlier / "pebbo-box-3.json").exists()

    # A second image of the same second gets a folder of its own.
    os.utime(earlier / "pebbo-box-3.bin", (1_800_000_000, 1_800_000_000))
    for content in (b"one", b"two"):
        (out / "pebbo-box-3.bin").write_bytes(content)
        os.utime(out / "pebbo-box-3.bin", (1_800_000_000, 1_800_000_000))
        builder.set_aside(out, "pebbo-box-3")
    kept = {path.read_bytes() for path in (out / "earlier").glob("*/pebbo-box-3.bin")}
    assert kept == {b"flashed last month", b"one", b"two"}


def test_the_patch_leaves_no_way_to_choose_another_core() -> None:
    """The firmware's own check for settings and its setup page. What it replaces is pinned."""
    patch = (FIRMWARE / "xiaozhi" / "pebbo.patch").read_text(encoding="utf-8")
    files = {part.split(" b/", 1)[0]: part for part in patch.split("diff --git a/")[1:]}
    ota = files["main/ota.cc"]
    assert '-    std::string url = settings.GetString("ota_url");' in ota
    # Every line it adds: the address, and asking for the result of pairing without a challenge.
    assert re.findall(r"^\+    (?!//)(.*)$", ota, re.MULTILINE) == [
        "return CONFIG_OTA_URL;",
        "if (!has_activation_code_ && !has_activation_challenge_) {",
    ]
    assert "+    config.show_ota_config = false;" in files["main/boards/common/wifi_board.cc"]
    # The core hears "Hey Pebbo": the body has no wake word of its own.
    settings = (FIRMWARE / "xiaozhi" / "sdkconfig.pebbo").read_text(encoding="utf-8")
    assert "CONFIG_WAKE_WORD_DISABLED=y" in settings.splitlines()
    # What the board erases at start is written to the flash, not only forgotten until a restart.
    assert files["main/settings.cc"].count("+        dirty_ = true;") == 2
    socket = files["main/protocols/websocket_protocol.cc"]
    assert '-    std::string url = settings.GetString("url");' in socket
    assert "+    std::string url = CONFIG_OTA_URL;" in socket


def test_only_a_refused_conversation_counts_as_a_refusal(
    body: Callable[..., Callable[..., list[str]]],
) -> None:
    """The body asks to be paired again after some of these, so nothing else may count."""
    run = body(f"http://{CORE}/xiaozhi/ota/")
    asked = ["GET 101", "GET 403", "GET 500", "GET 503", "GET 404", "GET nothing", "POST 403", "GET 401"]
    answers = [line for line in run(*(f"ask {each}" for each in asked)) if line != OPENS]
    assert answers == [f"refusals {count}" for count in (0, 1, 1, 1, 1, 1, 1, 2)]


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


@pytest.fixture
def compile_board(tmp_path: Path) -> Callable[..., Path]:
    """Builds code of the board for this computer."""
    compiler = os.environ.get("PEBBO_CXX") or shutil.which("c++") or shutil.which("g++")
    if compiler is None:
        pytest.skip("needs a C++23 compiler (or PEBBO_CXX)")

    def build(*sources: Path, options: tuple[str, ...] = ()) -> Path:
        program = tmp_path / ("program.exe" if os.name == "nt" else "program")
        command = [*compiler.split(), "-std=c++23", f"-I{BOARD}", *options, *map(str, sources)]
        subprocess.run([*command, "-o", str(program)], check=True, timeout=300)  # noqa: S603
        return program

    return build


def ask(program: Path, lines: list[str]) -> list[str]:
    return subprocess.run(  # noqa: S603
        [str(program)], input="\n".join(lines) + "\n", capture_output=True, text=True, check=True, timeout=60
    ).stdout.splitlines()


def test_the_firmware_accepts_the_same_addresses(compile_board: Callable[..., Path], tmp_path: Path) -> None:
    """core_address.cc decides on the device what ota_address decides at build time."""
    source = tmp_path / "addresses.cc"
    source.write_text(
        '#include "core_address.h"\n#include <iostream>\n'
        "int main() { std::string line; while (std::getline(std::cin, line)) {"
        " auto core = ParseCoreAddress(line); if (!core) core = ParseCoreSocket(line);"
        ' std::cout << (core ? core->host + ":" + std::to_string(core->port) : "refused") << "\\n"; } }\n',
        encoding="utf-8",
    )
    program = compile_board(source, BOARD / "core_address.cc")
    good = {url: url.removeprefix("http://").removesuffix("/xiaozhi/ota/") for url in AT_HOME.values()}
    good["http://192.168.1.50/xiaozhi/ota/"] = "192.168.1.50:80"
    good["ws://192.168.1.50:8100/xiaozhi/v1/"] = "192.168.1.50:8100"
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
        "wss://192.168.1.50:8100/xiaozhi/v1/",
        "ws://203.0.113.7:8100/xiaozhi/v1/",
        "ws://192.168.1.50:8100/xiaozhi/ota/",
        "http://192.168.1.50:8100/xiaozhi/v1/",
    ]
    assert ask(program, [*good, *bad]) == [*good.values(), *("refused" for _ in bad)]


@pytest.fixture
def body(compile_board: Callable[..., Path], tmp_path: Path) -> Callable[..., Callable[..., list[str]]]:
    """The real network guard of a body, built for this core, with fakes below it."""

    def build(core: str) -> Callable[..., list[str]]:
        headers = "esp_log esp_network esp_random http_client network_interface sdkconfig settings"
        for header in headers.split():
            (tmp_path / f"{header}.h").write_text('#include "fakes.h"\n', encoding="utf-8")
        (tmp_path / "core.h").write_text(f'#define CONFIG_OTA_URL "{core}"\n', encoding="utf-8")
        tests = FIRMWARE / "tests"
        program = compile_board(
            tests / "network_guard.cc",
            BOARD / "core_only_network.cc",
            BOARD / "core_address.cc",
            options=(f"-I{tmp_path}", f"-I{tests}", "-include", str(tmp_path / "core.h")),
        )
        return lambda *commands: ask(program, list(commands))

    return build


CORE = "192.168.1.50:8100"
OPENS = f"opens {CORE}"


def test_only_the_core_of_the_build_is_reached(body: Callable[..., Callable[..., list[str]]]) -> None:
    run = body(f"http://{CORE}/xiaozhi/ota/")
    reached = [
        f"http POST http://{CORE}/xiaozhi/ota/",
        f"http POST http://{CORE}/xiaozhi/ota/activate",
        f"websocket ws://{CORE}/xiaozhi/v1/",
        "tcp 192.168.1.50 8100",
    ]
    refused = [
        f"http GET http://{CORE}/xiaozhi/ota/",
        f"http POST http://{CORE}/firmware.bin",
        "http POST http://192.168.1.60:8100/xiaozhi/ota/",
        "http POST https://example.com/xiaozhi/ota/",
        "websocket ws://192.168.1.60:8100/xiaozhi/v1/",
        "websocket ws://192.168.1.50/xiaozhi/v1/",
        "tcp 192.168.1.50 80",
        "tcp example.com 8100",
        "tls 192.168.1.50 8100",
        "udp 192.168.1.50 8100",
        "mqtt 192.168.1.50 8100",
    ]
    assert run(*reached) == [OPENS] * len(reached)
    assert run(*refused) == ["refused"] * len(refused)

    # Whatever the settings say, also when the setup page saved it a moment ago.
    for other in (
        "http://192.168.1.60:8100/xiaozhi/ota/",
        "http://pebbo.example.com/xiaozhi/ota",
        "nonsense",
    ):
        answers = run(
            "start",
            f"save wifi ota_url {other}",
            "save websocket url ws://192.168.1.60:8100/xiaozhi/v1/",
            "core",
            f"http POST {other}",
            "http POST http://192.168.1.60:8100/xiaozhi/ota/",
            "websocket ws://192.168.1.60:8100/xiaozhi/v1/",
            "tcp 192.168.1.60 8100",
            *reached,
        )
        expected = ["done"] * 3 + [f"http://{CORE}/xiaozhi/ota/"] + ["refused"] * 4 + [OPENS] * len(reached)
        assert answers == expected


def test_the_image_for_checking_reaches_no_one_at_home(body: Callable[..., Callable[..., list[str]]]) -> None:
    run = body("http://127.0.0.1:8100/xiaozhi/ota/")
    answers = run(
        f"save wifi ota_url http://{CORE}/xiaozhi/ota/",
        f"save websocket url ws://{CORE}/xiaozhi/v1/",
        f"http POST http://{CORE}/xiaozhi/ota/",
        f"websocket ws://{CORE}/xiaozhi/v1/",
        "start",
        "saved websocket url",
        "tcp 192.168.1.50 8100",
    )
    assert answers == ["done", "done", "refused", "refused", "done", "[]", "refused"]


def test_a_pairing_has_a_secret_of_its_own(body: Callable[..., Callable[..., list[str]]]) -> None:
    """The board code adds it to what the firmware asks the core, and hides nothing from the firmware."""
    run = body(f"http://{CORE}/xiaozhi/ota/")

    def asked(secret: str, reads: str, token: str = "") -> list[str]:
        return [OPENS, f"secret {secret}", f"token [{token}]", f"reads {reads}"]

    first, second = "01" * 32, "02" * 32
    assert run(
        "settings code {code}",
        "saved pebbo pairing",
        "activate - {}",
        "settings code {code}",
        "settings token {token}",
        "saved pebbo pairing",
        "save websocket token synthetic",
        "settings none {address}",
        "saved pebbo pairing",
    ) == [
        *asked(first, "{code}"),
        f"[{first}]",
        *asked(first, "{}"),
        *asked(first, "{code}"),
        *asked(first, "{token}"),
        "[]",  # Over with the token, so the next pairing gets another one.
        "done",
        *asked(second, "{address}", "Bearer synthetic"),
        "[]",
    ]
    # A restart between the code and the token keeps it.
    assert run(f"save pebbo pairing {second}", "settings code {code}", "saved pebbo pairing") == [
        "done",
        *asked(second, "{code}"),
        f"[{second}]",
    ]


def test_a_core_that_asks_for_no_secret_cannot_pair_a_body(
    body: Callable[..., Callable[..., list[str]]],
) -> None:
    """It gives codes and tokens without the header. A body that has its token goes on with it."""
    run = body(f"http://{CORE}/xiaozhi/ota/")
    offers = '{"token":"synthetic"}'
    answers = run(
        f"settings - {offers}",
        "activate - {}",
        "save websocket token synthetic",
        f"settings - {offers}",
        'settings - {"token":"another"}',
        'settings - {"code":"123456"}',
        'settings code {"code":"123456"}',
        "activate - {}",
    )
    reads = [line.removeprefix("reads ") for line in answers if line.startswith("reads ")]
    refusal = json.loads(reads[0])
    assert list(refusal) == ["activation"] and refusal["activation"]["code"] == ""
    assert "Core ist zu alt" in refusal["activation"]["message"]
    assert reads[1:] == [offers, reads[0], reads[0], '{"code":"123456"}', "{}"]
    assert answers.count("refused") == 1  # Nothing to ask for until the core is newer.


def test_a_start_keeps_the_pairing_with_this_core_only(
    body: Callable[..., Callable[..., list[str]]],
) -> None:
    run = body(f"http://{CORE}/xiaozhi/ota/")
    servers = {
        f"ws://{CORE}/xiaozhi/v1/": True,
        "ws://192.168.1.60:8100/xiaozhi/v1/": False,
        "ws://192.168.1.50:8000/xiaozhi/v1/": False,
        "wss://api.example.com/xiaozhi/v1/": False,
        "": False,
    }
    for server, kept in servers.items():
        answers = run(
            "save wifi ota_url http://192.168.1.60:8100/xiaozhi/ota/",
            "save wifi ssid synthetic",
            f"save websocket url {server}",
            "save websocket token synthetic-token",
            "save mqtt endpoint broker.example.com",
            "save assets download_url http://203.0.113.7/assets.bin",
            "save board uuid synthetic-uuid",
            "start",
            *(f"saved {name}" for name in ("wifi ota_url", "mqtt endpoint", "assets download_url")),
            *(f"saved {name}" for name in ("websocket url", "websocket token", "wifi ssid", "board uuid")),
        )
        pairing = [f"[{server}]", "[synthetic-token]"] if kept else ["[]", "[]"]
        assert answers == ["done"] * 8 + ["[]"] * 3 + pairing + ["[synthetic]", "[synthetic-uuid]"], server
