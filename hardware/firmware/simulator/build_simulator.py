"""Build the body simulator: Pebbo's real firmware code for this computer, without a device.

It compiles the sources that build_firmware.py has prepared, so what runs here is the code of
the image: the application, its protocol, audio path, HTTP and WebSocket clients, Pebbo's board
and the network guard. These are fakes (sim_idf.h and the files next to it):

- ESP-IDF, the chip's own libraries and the hardware, with display/lcd_display.cc and the
  wake word of the chip, wake_words/custom_wake_word.h (switched off in Pebbo's firmware);
- the firmware's Assets (packed faces and font) and SystemInfo (memory, MAC address);
- the TCP connection below the network guard, EspTcp: HostTcp opens a loopback socket instead;
- the settings of the build (sdkconfig): the few that matter are set by hand in sim_idf.h, with
  a message style that needs no LVGL.

    python build_firmware.py --core http://127.0.0.1:8100          (once, for the sources)
    python simulator/build_simulator.py --cxx "g++"

The build stops if the sources are not those of build_firmware.py: another commit, a missing or
older patch, changed or additional files, other components. It does not look at the folders that
git ignores, except for the two components it compiles, nor at what build_firmware.py puts there
besides the patch: sdkconfig.pebbo and main/idf_component.yml, which it does not use, and the
folder of the board, whose code it takes from this repository.

It needs a C++23 compiler and was built with "zig c++" on Windows so far. The result is
simulator/build/simulator, which the tests start: see docs/development.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import component_files  # noqa: E402
from build_firmware import BOARD, BOARD_CODE, COMMIT, OVERLAY, own_environment  # noqa: E402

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
# The components with code that the simulator compiles.
COMPONENTS = ("78/esp-ml307", "espressif/cjson")
# What the last build wrote into its folder, with checksums.
WRITTEN = ".pebbo-simulator-files.json"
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


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def check_source(source: Path) -> None:
    """The firmware sources must be the pinned commit with today's patch, and nothing else."""
    git = ["git", "-c", "core.autocrlf=false", "-c", "core.fsmonitor=false", "-C", str(source)]
    head = subprocess.run([*git, "rev-parse", "--show-prefix", "HEAD"], capture_output=True, text=True, env=own_environment())
    if head.returncode or head.stdout.splitlines() != ["", COMMIT]:  # No prefix: a repository of its own.
        raise SystemExit(f"The sources in {source} are not the pinned commit {COMMIT}.")

    # The commit with the patch, put together in an index of its own. The sources stay untouched.
    with tempfile.TemporaryDirectory() as folder:
        objects = subprocess.run(
            [*git, "rev-parse", "--git-path", "objects"],
            capture_output=True,
            text=True,
            check=True,
            env=own_environment(),
        ).stdout.strip()
        (Path(folder) / "objects").mkdir()
        env = own_environment() | {
            "GIT_INDEX_FILE": str(Path(folder) / "index"),
            "GIT_OBJECT_DIRECTORY": str(Path(folder) / "objects"),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str((source / objects).resolve()),
        }
        subprocess.run([*git, "read-tree", "HEAD"], check=True, env=env)
        patch = [*git, "apply", "--cached", "--whitespace=nowarn", str(PATCH)]
        if subprocess.run(patch, capture_output=True, env=env).returncode:
            raise SystemExit(f"pebbo.patch does not fit the pinned commit in {source}.")
        status = [*git, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all"]
        listed = subprocess.run(status, capture_output=True, check=True, env=env).stdout.decode()
    # The second letter compares the files with that index.
    changed = {entry[3:] for entry in listed.split("\0") if entry and entry[1] != " "}
    # What install_overlay() of build_firmware.py puts there. The board code is compiled from
    # this repository.
    allowed = {"main/idf_component.yml", "sdkconfig.pebbo"}
    if other := sorted(name for name in changed - allowed if not name.startswith(f"{BOARD}/")):
        raise SystemExit(
            f"{source} is not the pinned commit with the current pebbo.patch. Run build_firmware.py again. "
            f"Different: {', '.join(other[:5])}"
        )
    check_components(source)


def check_components(source: Path) -> None:
    """The two components that the simulator compiles must be those of dependencies.lock."""
    lock = (OVERLAY / "dependencies.lock").read_text(encoding="utf-8")
    copied = source / "dependencies.lock"
    if not copied.is_file() or copied.read_text(encoding="utf-8") != lock:
        raise SystemExit(f"{copied} is not the dependencies.lock of this repository.")
    component_files.check(source / "managed_components", OVERLAY, only=COMPONENTS)


def check_own(out: Path) -> dict[str, str]:
    """What the last build wrote into the folder. Anything else in it, or a link, stops the build.

    Only what is really there is returned: a name that is just in the list may lead elsewhere.
    """

    def foreign(path: Path) -> SystemExit:
        return SystemExit(
            f"{path} was not written by the last build here, or is a link. "
            "Name a new folder with --out, or delete this one first."
        )

    if not os.path.lexists(out):
        return {}
    own: dict[str, str] = {}
    found: dict[str, str] = {}
    listed = out / WRITTEN
    if os.path.lexists(listed):
        try:
            if component_files.is_link(listed) or listed.stat().st_nlink > 1:
                raise foreign(listed)
            own = json.loads(listed.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            raise foreign(listed) from None
        if not isinstance(own, dict) or not all(isinstance(value, str) for value in own.values()):
            raise foreign(listed)
    waiting = [out]
    while waiting:
        path = waiting.pop()
        name = path.relative_to(out).as_posix()
        try:
            if component_files.is_link(path):
                raise foreign(path)
            if stat.S_ISDIR(path.lstat().st_mode):
                waiting += [path / each for each in os.listdir(path)]
            elif path != listed:
                state = path.lstat()
                # Reading something that is no file, such as a pipe, might never end.
                if name not in own or not stat.S_ISREG(state.st_mode) or state.st_nlink > 1:
                    raise foreign(path)
                found[name] = digest(path.read_bytes())
                if found[name] != own[name]:
                    raise foreign(path)
        except OSError:  # Also a name that Windows lists but does not find.
            raise foreign(path) from None
    if not out.is_dir():
        raise foreign(out)
    return found


def language_header(source: Path) -> str:
    """The firmware's texts and sounds of the language, made by its own script from a copy."""
    assets = source / "main" / "assets"
    with tempfile.TemporaryDirectory() as folder:
        made = Path(folder) / "assets" / "lang_config.h"
        shutil.copytree(assets, made.parent, ignore=shutil.ignore_patterns(made.name))
        script = [sys.executable, "-I", str(source / "scripts" / "gen_lang.py")]
        subprocess.run([*script, "--language", LANGUAGE, "--output", made], check=True, stdout=subprocess.DEVNULL)
        text = made.read_text(encoding="utf-8")
    there = assets / made.name  # From the firmware build, which makes it too. The compiler finds it first.
    if there.exists() and there.read_text(encoding="utf-8") != text:
        raise SystemExit(f"{there} is not the one for {LANGUAGE}. Run build_firmware.py again.")
    return text


def write_if_new(out: Path, name: str, text: str, own: dict[str, str]) -> None:
    path = out / name
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    own[name] = digest(text.encode())


def sounds(source: Path) -> str:
    """The firmware's own sounds, under the names the ESP-IDF build gives them."""
    assets = source / "main" / "assets"
    files = {path.stem: path for path in (assets / "locales" / "en-US").glob("*.ogg")}
    files |= {path.stem: path for path in (assets / "common").glob("*.ogg")}
    files |= {path.stem: path for path in (assets / "locales" / LANGUAGE).glob("*.ogg")}
    lines = [".section .rodata" if os.name != "nt" else ".section .rdata"]
    for name, path in sorted(files.items()):
        # So that another sound also means another text, which is what decides about compiling.
        lines.append(f"/* {digest(path.read_bytes())} */")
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


def used_files(rules: str) -> list[str]:
    """The files in the rule that a compiler writes with -MMD, in the syntax of make."""
    _, _, names = rules.replace("\\\r\n", " ").replace("\\\n", " ").partition(": ")
    found = []
    for name in re.findall(r"(?:\\ |\S)+", names):
        # A backslash in front of a space also doubles those before it.
        name = re.sub(r"(\\*)\\ ", lambda match: "\\" * (len(match[1]) // 2) + " ", name)
        found.append(name.replace("\\#", "#").replace("$$", "$"))
    return found


def fingerprint(command: list[str], compiler_state: str, files: list[str]) -> str | None:
    """Of everything that an object is made from, or None if a file cannot be read."""
    try:
        contents = {file: digest(Path(file).read_bytes()) for file in files}
    except OSError:
        return None
    return digest(json.dumps([compiler_state, command, contents], sort_keys=True).encode())


def compile_unit(command: list[str], compiler_state: str, path: Path, result: Path) -> str:
    """Compile one file unless its object is still that of the same command, compiler and files.

    Returns what the compiler said if it failed."""
    rules, stamp = result.with_suffix(".d"), result.with_suffix(".stamp")
    command = [*command, "-MMD", "-MF", str(rules), "-c", str(path), "-o", str(result)]
    if result.exists() and stamp.exists():
        files, made = json.loads(stamp.read_text(encoding="utf-8"))
        if made is not None and made == fingerprint(command, compiler_state, files):
            return ""
    for old in (result, rules, stamp):
        old.unlink(missing_ok=True)
    done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if done.returncode:
        return done.stderr or f"The compiler failed for {path}."
    files = sorted({str(path), *used_files(rules.read_text(encoding="utf-8"))})
    stamp.write_text(json.dumps([files, fingerprint(command, compiler_state, files)]), encoding="utf-8")
    return ""


def compiler_command(text: str) -> list[str]:
    """The command from --cxx or CXX, for example 'zig c++' or a path with spaces in quotes."""
    if os.name == "nt":  # There a backslash is part of a path.
        command = [part.strip('"') for part in re.findall(r'(?:"[^"]*"|\S)+', text)]
    else:
        command = shlex.split(text)
    if not command or shutil.which(command[0]) is None:
        raise SystemExit(f"No C++23 compiler: {text or 'nothing'} was not found. Name one with --cxx.")
    return command


def build(source: Path, out: Path, compiler: list[str], jobs: int) -> Path:
    if not (source / "main" / "application.cc").exists() or not (source / "managed_components").exists():
        raise SystemExit(f"No prepared firmware sources in {source}. Run build_firmware.py first.")
    check_source(source)
    if source.resolve() in (out.resolve(), *out.resolve().parents):
        raise SystemExit("--out must not be inside --source.")
    own = check_own(out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        return build_own(source, out, own, compiler, jobs)
    finally:
        (out / WRITTEN).write_text(json.dumps(own, indent=1), encoding="utf-8")


def build_own(source: Path, out: Path, own: dict[str, str], compiler: list[str], jobs: int) -> Path:
    """Build in a folder in which everything is from this script, and note in ``own`` what it writes."""
    main = source / "main"
    components = source / "managed_components"
    network = components / "78__esp-ml307"
    json_library = components / "espressif__cjson" / "cJSON"
    fakes = out / "include"
    parts = dict.fromkeys(FAKE_HEADERS, "sim_idf.h") | FAKE_PARTS
    texts = {f"include/{name}": f'#include "{part}"\n' for name, part in parts.items()}
    texts |= {"sounds.S": sounds(source), "include/assets/lang_config.h": language_header(source)}
    # One that is no longer a fake must not hide the real one.
    for old in [name for name in own if name.startswith("include/") and name not in texts]:
        (out / old).unlink(missing_ok=True)
        del own[old]
    for name, text in texts.items():
        write_if_new(out, name, text, own)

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
    version = subprocess.run([*compiler, "--version"], capture_output=True, text=True)
    if version.returncode:
        raise SystemExit(f"{' '.join(compiler)} --version failed: {version.stderr.strip()}")

    # A new header may hide another that an object was made from, so their names count as well.
    folders = [HERE, fakes, BOARD_CODE, main, network / "include", json_library]
    headers = sorted(str(path) for folder in folders for path in folder.rglob("*.h*"))
    compiler_state = json.dumps([version.stdout, headers])

    def compile_one(unit: tuple[Path, list[str]]) -> tuple[Path, str]:
        path, options = unit
        result = objects / (path.name + ".o")
        try:
            return result, compile_unit([*compiler, *flags, *options], compiler_state, path, result)
        finally:
            for made in (result, result.with_suffix(".d"), result.with_suffix(".stamp")):
                if made.exists():
                    own[made.relative_to(out).as_posix()] = digest(made.read_bytes())

    with ThreadPoolExecutor(jobs) as pool:
        results = list(pool.map(compile_one, units))
    errors = [text for _, text in results if text]
    if errors:
        raise SystemExit("\n".join(errors))

    program_file = out / ("simulator.exe" if os.name == "nt" else "simulator")
    libraries = ["-lws2_32"] if os.name == "nt" else ["-ldl", "-pthread"]
    # Linkers leave more files next to the program. They are not needed, so they stay elsewhere.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        linked = Path(folder) / program_file.name
        subprocess.run([*compiler, *(str(path) for path, _ in results), *libraries, "-o", str(linked)], check=True)
        if program_file.name not in own and os.path.lexists(program_file):
            raise SystemExit(f"{program_file} appeared during the build. Move it away and build again.")
        shutil.copy(linked, program_file)
        own[program_file.name] = digest(linked.read_bytes())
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
    compiler = compiler_command(options.cxx)
    print(build(options.source.resolve(), Path(os.path.abspath(options.out)), compiler, options.jobs))


if __name__ == "__main__":
    main()
