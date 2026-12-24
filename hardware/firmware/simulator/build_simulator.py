"""Build the body simulator: Pebbo's real firmware code for this computer, without a device.

It compiles the sources that build_firmware.py has prepared, so what runs here is the code of
the image: the application, its protocol, audio path, HTTP and WebSocket clients, Pebbo's board
and the network guard. Only ESP-IDF, the chip's own libraries and the hardware are fakes
(sim_idf.h and the files next to it).

    python build_firmware.py --core http://127.0.0.1:8100          (once, for the sources)
    python simulator/build_simulator.py --cxx "g++"

It needs a C++23 compiler and was built with "zig c++" on Windows so far. The result is
simulator/build/simulator, which the tests start: see docs/development.md.
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from build_firmware import BOARD_CODE, COMMIT, OVERLAY  # noqa: E402

PATCH = OVERLAY / "pebbo.patch"
LANGUAGE = "de-DE"

# The firmware's own code that runs unchanged.
FIRMWARE = """
    application.cc device_state_machine.cc mcp_server.cc ota.cc settings.cc
    audio/audio_codec.cc audio/audio_debugger.cc audio/audio_service.cc audio/demuxer/ogg_demuxer.cc
    audio/engines/afe_audio_engine.cc audio/wake_words/wake_word_audio_cache.cc
    boards/common/backlight.cc boards/common/board.cc boards/common/button.cc boards/common/wifi_board.cc
    display/display.cc display/text_glyph.cc led/circular_strip.cc notify/notify_player.cc
    protocols/protocol.cc protocols/text_glyph_payload.cc protocols/websocket_protocol.cc
""".split()
NETWORK = ("http_client.cc", "network_error.cc", "web_socket.cc")
INCLUDES = """
    . audio audio/demuxer audio/engines audio/wake_words boards boards/common display display/lvgl_display led notify protocols
""".split()

# Headers of ESP-IDF and of components for the chip. Each one leads to sim_idf.h.
FAKE_HEADERS = """
    button_adc.h button_gpio.h button_types.h driver/gpio.h driver/i2c_master.h driver/i2s_common.h
    driver/i2s_std.h driver/ledc.h driver/spi_common.h esp_ae_rate_cvt.h esp_afe_sr_models.h esp_app_desc.h
    esp_app_format.h esp_attr.h esp_audio_enc.h esp_audio_types.h esp_chip_info.h esp_efuse.h
    esp_efuse_table.h esp_err.h esp_event.h esp_flash.h esp_heap_caps.h esp_idf_version.h esp_lcd_ili9341.h
    esp_lcd_panel_vendor.h esp_log.h esp_mac.h esp_opus_dec.h esp_opus_enc.h esp_ota_ops.h esp_partition.h
    esp_pm.h esp_pthread.h esp_random.h esp_system.h esp_timer.h esp_vadn_models.h freertos/FreeRTOS.h
    freertos/event_groups.h freertos/queue.h freertos/task.h iot_button.h led_strip.h lvgl.h
    material_symbols.h mbedtls/base64.h model_path.h nvs.h nvs_flash.h ota_url.h sdkconfig.h ssid_manager.h wifi_manager.h
    wifi_station.h
""".split()
if os.name == "nt":
    FAKE_HEADERS += ["arpa/inet.h", "netdb.h", "netinet/in.h", "sys/socket.h"]
FAKE_PARTS = {
    "display/lcd_display.h": "sim_display.h",
    "codecs/box_audio_codec.h": "sim_codec.h",
    "wake_words/custom_wake_word.h": "sim_wake_word.h",
}


def check_source(source: Path) -> None:
    """The firmware sources must be the pinned commit with today's patch, not those of an old build."""
    git = ["git", "-c", "core.autocrlf=false", "-C", str(source)]
    head = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True)
    if head.returncode or head.stdout.strip() != COMMIT:
        raise SystemExit(f"The sources in {source} are not the pinned commit {COMMIT}.")
    # Taking the patch away again is only possible where exactly this patch was applied.
    patch = ["apply", "--check", "--reverse", "--whitespace=nowarn", str(PATCH)]
    if subprocess.run([*git, *patch], capture_output=True).returncode:
        raise SystemExit(f"{source} does not have the current pebbo.patch. Run build_firmware.py again.")


def write_if_new(path: Path, text: str) -> None:
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def sounds(source: Path) -> str:
    """The firmware's own sounds, under the names the ESP-IDF build gives them."""
    assets = source / "main" / "assets"
    files = {path.stem: path for path in (assets / "locales" / "en-US").glob("*.ogg")}
    files |= {path.stem: path for path in (assets / "common").glob("*.ogg")}
    files |= {path.stem: path for path in (assets / "locales" / LANGUAGE).glob("*.ogg")}
    lines = [".section .rodata" if os.name != "nt" else ".section .rdata"]
    for name, path in sorted(files.items()):
        lines += [f".global _binary_{name}_ogg_start", f".global _binary_{name}_ogg_end"]
        lines += [
            f"_binary_{name}_ogg_start:",
            f'.incbin "{path.as_posix()}"',
            f"_binary_{name}_ogg_end:",
            ".byte 0",
        ]
    if os.name != "nt":
        lines.append('.section .note.GNU-stack,"",@progbits')
    return "\n".join(lines) + "\n"


def build(source: Path, out: Path, compiler: list[str], jobs: int) -> Path:
    main = source / "main"
    components = source / "managed_components"
    network = components / "78__esp-ml307"
    json_library = components / "espressif__cjson" / "cJSON"
    if not (main / "application.cc").exists() or not network.exists():
        raise SystemExit(f"No prepared firmware sources in {source}. Run build_firmware.py first.")
    check_source(source)

    fakes = out / "include"
    for name in FAKE_HEADERS:
        write_if_new(fakes / name, '#include "sim_idf.h"\n')
    for name, part in FAKE_PARTS.items():
        write_if_new(fakes / name, f'#include "{part}"\n')
    write_if_new(out / "sounds.S", sounds(source))
    language = main / "assets" / "lang_config.h"
    subprocess.run(
        [
            sys.executable,
            "-I",
            str(source / "scripts" / "gen_lang.py"),
            "--language",
            LANGUAGE,
            "--output",
            language,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )

    flags = ["-O1", "-g0", "-w", '-DBOARD_TYPE="esp-box-3"', '-DBOARD_NAME="pebbo-box-3"']
    flags += ['-DBOARD_MANUFACTURER="espressif"', f"-I{HERE}", f"-I{fakes}", f"-I{BOARD_CODE}"]
    flags += [f"-I{main / name}" for name in INCLUDES]
    flags += [f"-I{network / 'include'}", f"-I{json_library}"]
    program = ["-std=gnu++23", "-include", "sim_idf.h"]
    units: list[tuple[Path, list[str]]] = [(main / name, program) for name in FIRMWARE]
    units += [(network / "src" / name, program) for name in NETWORK]
    units += [(path, program) for path in sorted(BOARD_CODE.glob("*.cc"))]
    units += [
        (HERE / "sim.cc", program),
        (HERE / "sim_idf.cc", program),
        (HERE / "sim_host.cc", ["-std=gnu++23"]),
    ]
    units += [(json_library / "cJSON.c", ["-x", "c"]), (out / "sounds.S", [])]

    objects = out / "objects"
    objects.mkdir(parents=True, exist_ok=True)
    shared = [Path(__file__), *HERE.glob("*.h"), *BOARD_CODE.glob("*.h")]
    newest_shared = max(path.stat().st_mtime for path in shared)

    def compile_unit(unit: tuple[Path, list[str]]) -> tuple[Path, str]:
        path, options = unit
        result = objects / (path.name + ".o")
        if result.exists() and result.stat().st_mtime > max(newest_shared, path.stat().st_mtime):
            return result, ""
        command = [*compiler, *flags, *options, "-c", str(path), "-o", str(result)]
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
        return result, done.stderr if done.returncode else ""

    with ThreadPoolExecutor(jobs) as pool:
        results = list(pool.map(compile_unit, units))
    errors = [text for _, text in results if text]
    if errors:
        raise SystemExit("\n".join(errors))

    program_file = out / ("simulator.exe" if os.name == "nt" else "simulator")
    libraries = ["-lws2_32"] if os.name == "nt" else ["-ldl", "-pthread"]
    subprocess.run(
        [*compiler, *(str(path) for path, _ in results), *libraries, "-o", str(program_file)], check=True
    )
    return program_file


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--source", type=Path, default=HERE.parent / "build" / "xiaozhi", help="prepared sources"
    )
    parser.add_argument("--out", type=Path, default=HERE / "build", help="where the simulator is built")
    parser.add_argument(
        "--cxx", default=os.environ.get("CXX", "c++"), help="C++23 compiler, for example 'zig c++'"
    )
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    options = parser.parse_args()
    print(build(options.source.resolve(), options.out.resolve(), shlex.split(options.cxx), options.jobs))


if __name__ == "__main__":
    main()
