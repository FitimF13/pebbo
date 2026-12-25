"""Build Pebbo's body firmware: xiaozhi-esp32 for the ESP32-S3-BOX-3 with Pebbo's board code.

Run inside an ESP-IDF 6.1 environment (for example the "ESP-IDF 6.1" PowerShell that the
ESP-IDF Installation Manager creates, or `. $IDF_PATH/export.sh`). That manager sends usage data
unless it is told not to, see docs/devices.md.

    python fetch_firmware.py
    python build_firmware.py --core http://192.168.1.50:8100

The first command is needed once. It loads xiaozhi-esp32 and the components and checks them. The
build takes them from there, or with --from from another such folder or an earlier build. Every
build needs a new folder: name one with --work, or delete the last one first.

What it does:
1. Checks the address of the core, moves the result of an earlier build to out/earlier/ and
   checks that ESP-IDF is the pinned revision.
2. Compares the files of all components with the checksums in xiaozhi/dependencies.lock
   (component_files.py). Before that it starts nothing, and no script of a component runs.
3. Copies xiaozhi-esp32 at the pinned commit and the components into its work folder, applies
   xiaozhi/pebbo.patch and puts Pebbo's board code (pebbo-box-3/) in place of the BOX-3 board.
4. Builds it. The copied components are compared again before ESP-IDF starts, after it has
   configured the build and at the end.
5. Checks the settings that took effect and every web address inside the program.
6. Adds Pebbo's faces and writes out/pebbo-box-3.bin and a record of the build next to it.
   Both are there only if everything above succeeded.

It never writes to a device, needs no network and is set up to use none. The firmware itself can reach only the core.

With a core on 127.0.0.1 the build is for checking only: such a body can reach nothing at all,
and the image is named pebbo-box-3-check.bin so that nobody flashes it by mistake.
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import component_files
import face_assets

HERE = Path(__file__).resolve().parent
OVERLAY = HERE / "xiaozhi"
BOARD_CODE = HERE / "pebbo-box-3"

COMMIT = "831ffd14188553cc887408b75396ae38618538e0"  # 2.6.0 and 13 commits, 2026-11-19
BOARD = "main/boards/espressif/esp32-s3-box-3"
IDF_COMMIT = "fff9895c82d744c7237be8847347bdd1b07c6643"  # ESP-IDF v6.1, 2026-08-25
INHERITED = set(
    """
    PATH PATHEXT SYSTEMROOT SYSTEMDRIVE WINDIR COMSPEC TEMP TMP TMPDIR HOME USERPROFILE HOMEDRIVE HOMEPATH APPDATA
    LOCALAPPDATA PROGRAMDATA PROGRAMFILES PROGRAMFILES(X86) COMMONPROGRAMFILES OS NUMBER_OF_PROCESSORS
    PROCESSOR_ARCHITECTURE LANG LC_ALL LC_CTYPE
    IDF_PATH IDF_TOOLS_PATH IDF_PYTHON_ENV_PATH ESP_IDF_VERSION ESP_ROM_ELF_DIR
    """.split()
)
COMPILER = "esp-15.2.0_20251204"

ASSETS_OFFSET = 0x800000  # the "assets" partition in partitions/v2/16m.csv, the last one
ASSETS_SIZE = 0x800000
# Nothing answers there. Whatever would use the network while building ends here.
NOWHERE = "http://127.0.0.1:9"
FONT = "managed_components/78__xiaozhi-fonts/cbin/font_noto_sans_common_20_4.bin"

HOME_NETWORKS = tuple(
    ipaddress.ip_network(network) for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")
)
# Servers that the program may name although it never connects to them.
HARMLESS_ADDRESSES = {
    "http://192.168.4.1": "the body's own Wi-Fi setup page",
    "http://www.w3.org": "the name of the SVG format in the setup page",
}
WEB_ADDRESS = re.compile(rb"\b(?:https?|wss?|mqtts?|ftp)://[^\s\"'<>\\)\x00-\x1f\x7f-\xff]*")


def run(command: list[str], cwd: Path, env: dict[str, str]) -> None:
    print("$", " ".join(command), flush=True)
    subprocess.run(command, cwd=cwd, env=env, check=True)


def output(command: list[str], cwd: Path, env: dict[str, str]) -> str:
    return subprocess.run(command, cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


def own_environment() -> dict[str, str]:
    """What the build inherits: only what the system and the tools of ESP-IDF need to be found.

    ESP-IDF, CMake, the compiler, Python and git read many more variables. Some name code to run
    (IDF_EXTRA_ACTIONS_PATH, PYTHONPATH, KCONFIG_FUNCTIONS) or settings to use (SDKCONFIG_DEFAULTS,
    EXTRA_CFLAGS), so everything that is not in the list stays out.
    """
    return {name: value for name, value in os.environ.items() if name.upper() in INHERITED}


# -- the address of the core -------------------------------------------------------------


def ota_address(core: str) -> str:
    """The address the body asks for its settings, or an error if it is not a core at home.

    Only the numeric IPv4 address of a private network is accepted, over plain HTTP. A name
    would make the body ask a name server, and the firmware refuses everything else anyway
    (pebbo-box-3/core_address.cc has the same rules).
    """
    parts = urlsplit(core if "://" in core else f"http://{core}")
    try:
        address = ipaddress.IPv4Address(parts.hostname or "")
        port = 8100 if parts.port is None else parts.port
    except ValueError:
        raise SystemExit(f"Not the numeric address of a core: {core}. Example: http://192.168.1.50:8100") from None
    if parts.scheme != "http" or parts.username is not None or parts.password is not None:
        raise SystemExit(f"The core is reached over plain http without a login: {core}")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise SystemExit(f"Only the address and port of the core, nothing after them: {core}")
    if not port or not any(address in network for network in HOME_NETWORKS):
        raise SystemExit(f"Not an address on the home network: {core}")
    return f"http://{address}:{port}/xiaozhi/ota/"


# -- sources and tools -------------------------------------------------------------------


def check_idf() -> Path:
    """ESP-IDF must be the pinned revision, and its compiler the pinned one.

    Changed and additional files stop the build, except those that ESP-IDF's own .gitignore names.
    """
    if not os.environ.get("IDF_PATH"):
        raise SystemExit("Run this inside an ESP-IDF 6.1 environment (IDF_PATH is not set).")
    idf = Path(os.environ["IDF_PATH"])
    env = own_environment()
    if output(["git", "rev-parse", "HEAD"], idf, env) != IDF_COMMIT:
        raise SystemExit(f"ESP-IDF must be v6.1 at commit {IDF_COMMIT}.")
    if output(["git", "status", "--porcelain", "--untracked-files=all"], idf, env):
        raise SystemExit("ESP-IDF has changed or additional files; build with an unchanged copy.")
    if COMPILER not in output(["xtensa-esp32s3-elf-gcc", "--version"], idf, env):
        raise SystemExit(f"The compiler must be {COMPILER}, as installed by ESP-IDF v6.1.")
    return idf


def check_sources(folder: Path) -> None:
    """The folder has the components of the lock, file by file. Nothing is started for this.

    Its xiaozhi-esp32 needs no check: git takes only the pinned commit from it.
    """
    if not (folder / "xiaozhi" / "managed_components").is_dir():
        script = HERE / "fetch_firmware.py"
        raise SystemExit(f'No firmware sources in {folder}. Fetch them once with: python "{script}" "{folder}"')
    component_files.check(folder / "xiaozhi" / "managed_components", OVERLAY)


def check_work(work: Path, sources: Path) -> None:
    """The build replaces and deletes nothing that is there, so it starts only in an empty place."""
    there = work.resolve()
    for other in (sources, (sources / "xiaozhi").resolve()):
        if there == other or there in other.parents or other in there.parents:
            raise SystemExit("--work must name another folder than --from, and neither may be inside the other.")
    empty = not os.path.lexists(work) or (work.is_dir() and not any(work.iterdir()))
    if not empty or component_files.is_link(work):
        raise SystemExit(f"{work} is not empty or a link. Name a new folder with --work, or delete this one first.")


def checkout(work: Path, origin: str, env: dict[str, str], run_fetch: Callable[..., None] | None = None) -> Path:
    """xiaozhi-esp32 at exactly the pinned commit, in a new folder."""
    source = work / "xiaozhi"
    source.mkdir(parents=True)
    # The same bytes on every system, and no scripts and no redirects from outside.
    git = ["git", "-c", "core.autocrlf=false", "-c", f"core.hooksPath={os.devnull}", "-c", "http.followRedirects=false"]
    run(["git", "init", "--quiet", "--template="], source, env)
    (run_fetch or run)([*git, "fetch", "--quiet", "--depth=1", origin, COMMIT], source, env)
    run([*git, "checkout", "--quiet", "--detach", COMMIT], source, env)
    if output(["git", "rev-parse", "HEAD"], source, env) != COMMIT:
        raise SystemExit("The firmware sources are not the pinned commit.")
    return source


def install_overlay(source: Path, ota_url: str) -> None:
    """Pebbo's changes: the patch, the components, the settings and the board code."""
    patch = ["git", "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn", str(OVERLAY / "pebbo.patch")]
    run(patch, source, own_environment())
    shutil.copy(OVERLAY / "idf_component.yml", source / "main" / "idf_component.yml")
    shutil.copy(OVERLAY / "dependencies.lock", source / "dependencies.lock")
    settings = (OVERLAY / "sdkconfig.pebbo").read_text(encoding="utf-8")
    (source / "sdkconfig.pebbo").write_text(
        f'{settings}CONFIG_OTA_URL="{ota_url}"\n', encoding="utf-8", newline="\n"
    )
    board = source / BOARD
    shutil.rmtree(board)
    shutil.copytree(BOARD_CODE, board)


def take_components(checked: Path, source: Path, storage: Path) -> None:
    """Copy the components. ``configure`` checks the copies before anything uses them.

    ``storage`` gets what the component manager asks its server for: the versions, and the
    list of the files of each component.
    """
    managed = source / "managed_components"
    shutil.copytree(checked / "managed_components", managed)
    lock = (OVERLAY / "dependencies.lock").read_text(encoding="utf-8")
    for name, locked in component_files.read_lock(lock).items():
        namespace, short = name.split("/")
        listed = storage / "lists" / f"{component_files.folder_name(name)}.json"
        listed.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(managed / component_files.folder_name(name) / component_files.LIST, listed)
        version = {
            "version": locked.version,
            "component_hash": locked.checksum,
            "checksums": f"lists/{listed.name}",
            "url": "not-here",  # The files are in place, so there is no archive to load.
            "dependencies": [],
            "docs": {},
            "examples": [],
            "license": None,
            "targets": None,
        }
        entry = storage / "components" / namespace / f"{short}.json"
        entry.parent.mkdir(parents=True, exist_ok=True)
        content = {"namespace": namespace, "name": short, "versions": [version]}
        entry.write_text(json.dumps(content), encoding="utf-8")


def build_environment(work: Path, storage: Path) -> dict[str, str]:
    """The environment of the build: own caches, nothing personal, no way to the network.

    The component manager asks the local ``storage``. The registry stays named, because the
    lock names it too.
    """
    return own_environment() | {
        "HTTP_PROXY": NOWHERE,
        "HTTPS_PROXY": NOWHERE,
        "ALL_PROXY": NOWHERE,
        "NO_PROXY": "",
        "GIT_ALLOW_PROTOCOL": "file",
        "IDF_COMPONENT_LOCAL_STORAGE_URL": storage.as_uri(),
        "IDF_COMPONENT_REGISTRY_URL": "https://components.espressif.com/",
        "IDF_COMPONENT_STORAGE_URL": "https://components-file.espressif.com/",
        "IDF_COMPONENT_CACHE_PATH": str(work / "component-cache"),
        "IDF_COMPONENT_STRICT_CHECKSUM": "1",
        "IDF_COMPONENT_CHECK_NEW_VERSION": "0",
        "IDF_CCACHE_ENABLE": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def idf_py(idf: Path) -> list[str]:
    return [sys.executable, str(idf / "tools" / "idf.py")]


def configure(source: Path, idf: Path, env: dict[str, str]) -> None:
    """Configure the build, and stop if the components or the settings are not those of Pebbo.

    CMake runs scripts of the components, so they are checked before it starts. Afterwards they
    are checked again, because the component manager could have replaced them.
    """
    component_files.check(source / "managed_components", OVERLAY)
    run(
        [
            *idf_py(idf),
            "-DIDF_TARGET=esp32s3",
            "-DSDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.pebbo",
            "-DBOARD_NAME=pebbo-box-3",
            # Compiler options in files: on one line they are too long for Windows.
            "-DCMAKE_NINJA_FORCE_RESPONSE_FILE=1",
            "reconfigure",
        ],
        source,
        env,
    )
    check_lock(source)
    component_files.check(source / "managed_components", OVERLAY)
    check_settings(source)


def compile_firmware(source: Path, idf: Path, env: dict[str, str], jobs: int) -> None:
    configure(source, idf, env)
    run(["ninja", "-C", "build", "-j", str(jobs), "all"], source, env)
    run([*idf_py(idf), "merge-bin"], source, env)
    # A step in between may have run the component manager again.
    component_files.check(source / "managed_components", OVERLAY)


# -- checks of the result ----------------------------------------------------------------


def check_lock(source: Path) -> None:
    """The component manager kept to the lock. The files themselves are checked by component_files."""
    built = (source / "dependencies.lock").read_text(encoding="utf-8")
    if built != (OVERLAY / "dependencies.lock").read_text(encoding="utf-8"):
        raise SystemExit(f"The components differ from dependencies.lock; compare {source / 'dependencies.lock'}.")


def ineffective_settings(wanted: str, sdkconfig: str) -> list[str]:
    """The lines of ``wanted`` that did not take effect. ``=n`` also holds for an unknown name."""
    active = {line for line in sdkconfig.splitlines() if line.startswith("CONFIG_")}
    names = {line.split("=", 1)[0] for line in active}
    missing = []
    for line in wanted.splitlines():
        if line.startswith("CONFIG_"):
            name, value = line.split("=", 1)
            if (name in names) if value == "n" else (line not in active):
                missing.append(line)
    return missing


def check_settings(source: Path) -> None:
    missing = ineffective_settings(
        (source / "sdkconfig.pebbo").read_text(encoding="utf-8"), (source / "sdkconfig").read_text(encoding="utf-8")
    )
    if missing:
        raise SystemExit("Settings without effect: " + ", ".join(missing))


def unexpected_addresses(program: bytes, ota_url: str) -> list[str]:
    """Web addresses inside the program that are neither the core's nor known to be harmless."""
    found = {match.group().decode("ascii") for match in WEB_ADDRESS.finditer(program)}
    allowed = (ota_url, *HARMLESS_ADDRESSES)
    return sorted(
        address
        for address in found
        if urlsplit(address).netloc and not any(address == known or address.startswith(f"{known}/") for known in allowed)
    )


def with_faces(image: bytes, assets: bytes) -> bytes:
    """The flash image with Pebbo's assets in the last partition."""
    if len(image) > ASSETS_OFFSET:
        raise SystemExit("The program reaches into the assets partition.")
    if len(assets) > ASSETS_SIZE:
        raise SystemExit("The faces and the font do not fit into the assets partition.")
    return image.ljust(ASSETS_OFFSET, b"\xff") + assets


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def set_aside(out: Path, name: str) -> None:
    """Move an earlier result away, so that a build that fails leaves no image that looks new.

    Nothing is deleted: the image may be the one on a body.
    """
    old = [path for path in (out / f"{name}.bin", out / f"{name}.json") if path.exists()]
    if not old:
        return
    built = time.strftime("%Y%m%d-%H%M%S", time.localtime(old[0].stat().st_mtime))
    folder = out / "earlier" / built
    number = 1
    while folder.exists():
        number += 1
        folder = out / "earlier" / f"{built}-{number}"
    folder.mkdir(parents=True)
    for path in old:
        path.rename(folder / path.name)
    print(f"The earlier {name} is now in {folder}")


def save(path: Path, content: bytes) -> None:
    """Write a result in one step, so that half of it never looks complete."""
    partial = path.with_name(f"{path.name}.partial")
    partial.write_bytes(content)
    partial.replace(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--core", required=True, help="address of the Pebbo core on the home network")
    parser.add_argument("--work", type=Path, default=HERE / "build", help="where to build: a new or empty folder")
    parser.add_argument(
        "--from",
        dest="sources",
        type=Path,
        default=HERE / "sources",
        help="folder of fetch_firmware.py, or work folder of an earlier build, with the sources and components",
    )
    parser.add_argument("--jobs", type=int, default=max(1, min(6, (os.cpu_count() or 2) // 2)))
    arguments = parser.parse_args()

    ota_url = ota_address(arguments.core)
    work = Path(os.path.abspath(arguments.work))  # Links in it are looked at, not followed.
    sources = arguments.sources.resolve()
    check_work(work, sources)
    checking = ipaddress.ip_address(urlsplit(ota_url).hostname or "").is_loopback
    name = "pebbo-box-3-check" if checking else "pebbo-box-3"
    out = HERE / "out"
    out.mkdir(exist_ok=True)
    set_aside(out, name)
    check_sources(sources)
    idf = check_idf()
    source = checkout(work, str(sources / "xiaozhi"), {**own_environment(), "GIT_ALLOW_PROTOCOL": "file"})
    install_overlay(source, ota_url)
    storage = work / "component-storage"
    take_components(sources / "xiaozhi", source, storage)
    compile_firmware(source, idf, build_environment(work, storage), arguments.jobs)

    program = (source / "build" / "xiaozhi.bin").read_bytes()
    if addresses := unexpected_addresses(program, ota_url):
        raise SystemExit("Unexpected web addresses in the firmware: " + ", ".join(addresses))
    assets = face_assets.build(HERE / "faces" / "png", source / FONT)
    image = with_faces((source / "build" / "merged-binary.bin").read_bytes(), assets)

    record = {
        "core": ota_url,
        "xiaozhi-esp32": COMMIT,
        "esp-idf": IDF_COMMIT,
        "compiler": COMPILER,
        "components": sha256((OVERLAY / "dependencies.lock").read_bytes()),
        "program": {"bytes": len(program), "sha256": sha256(program)},
        "assets": {"bytes": len(assets), "sha256": sha256(assets)},
        "image": {"bytes": len(image), "sha256": sha256(image)},
    }
    save(out / f"{name}.bin", image)
    save(out / f"{name}.json", (json.dumps(record, indent=2) + "\n").encode())
    print(json.dumps(record, indent=2))
    print(f"Firmware for {ota_url}: {out / f'{name}.bin'}")
    if checking:
        print("This image is for checking the build only. A body with it cannot reach a core.")


if __name__ == "__main__":
    main()
