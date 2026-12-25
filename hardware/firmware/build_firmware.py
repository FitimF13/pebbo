"""Build Pebbo's body firmware: xiaozhi-esp32 for the ESP32-S3-BOX-3 with Pebbo's board code.

Run inside an ESP-IDF 6.1 environment (for example the "ESP-IDF 6.1" PowerShell that the
ESP-IDF Installation Manager creates, or `. $IDF_PATH/export.sh`). That manager sends usage data
unless it is told not to, see docs/devices.md.

    python build_firmware.py --core http://192.168.1.50:8100
    python build_firmware.py --core ... --work <new folder> --from <work folder of an earlier build>

What it does:
1. Checks the address of the core, moves the result of an earlier build to out/earlier/ and
   checks that ESP-IDF is the pinned revision.
2. Fetches xiaozhi-esp32 at the pinned commit, applies xiaozhi/pebbo.patch and puts Pebbo's
   board code (pebbo-box-3/) in place of the BOX-3 board.
3. Builds it with the components of xiaozhi/idf_component.yml, whose checksums are pinned in
   xiaozhi/dependencies.lock. Before anything is compiled and again at the end, their files
   are compared with these checksums (component_files.py).
4. Checks the settings that took effect and every web address inside the program.
5. Adds Pebbo's faces and writes out/pebbo-box-3.bin and a record of the build next to it.
   Both are there only if everything above succeeded.

It never writes to a device. The network is needed only here, at build time: GitHub for the
firmware sources and the ESP component registry for the components. With --from both come from
an earlier build and nothing is contacted: the same commit, and components that pass the same
check. The firmware itself can reach only the core.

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
from pathlib import Path
from urllib.parse import urlsplit

import component_files
import face_assets

HERE = Path(__file__).resolve().parent
OVERLAY = HERE / "xiaozhi"
BOARD_CODE = HERE / "pebbo-box-3"

REPOSITORY = "https://github.com/78/xiaozhi-esp32.git"
COMMIT = "831ffd14188553cc887408b75396ae38618538e0"  # 2.6.0 and 13 commits, 2026-11-19
BOARD = "main/boards/espressif/esp32-s3-box-3"
IDF_COMMIT = "fff9895c82d744c7237be8847347bdd1b07c6643"  # ESP-IDF v6.1, 2026-08-25
COMPILER = "esp-15.2.0_20251204"

ASSETS_OFFSET = 0x800000  # the "assets" partition in partitions/v2/16m.csv, the last one
ASSETS_SIZE = 0x800000
# Nothing answers there. For a build without network, whatever would use it ends here.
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


def run(command: list[str], cwd: Path, env: dict[str, str] | None = None) -> None:
    print("$", " ".join(command), flush=True)
    subprocess.run(command, cwd=cwd, env=env, check=True)


def output(command: list[str], cwd: Path | None = None) -> str:
    return subprocess.run(command, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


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
    if output(["git", "rev-parse", "HEAD"], idf) != IDF_COMMIT:
        raise SystemExit(f"ESP-IDF must be v6.1 at commit {IDF_COMMIT}.")
    if output(["git", "status", "--porcelain", "--untracked-files=all"], idf):
        raise SystemExit("ESP-IDF has changed or additional files; build with an unchanged copy.")
    if COMPILER not in output(["xtensa-esp32s3-elf-gcc", "--version"]):
        raise SystemExit(f"The compiler must be {COMPILER}, as installed by ESP-IDF v6.1.")
    return idf


def checkout(work: Path, earlier: Path | None = None) -> Path:
    """xiaozhi-esp32 at exactly the pinned commit, with nothing left from an earlier build.

    With the sources of an ``earlier`` build it is taken from there, and git may use nothing else.
    """
    source = work / "xiaozhi"
    if not (source / ".git").exists():
        source.mkdir(parents=True, exist_ok=True)
        run(["git", "init", "--quiet"], source)
    # The same bytes on every system, and no scripts from outside.
    git = ["git", "-c", "core.autocrlf=false", "-c", f"core.hooksPath={os.devnull}"]
    origin = REPOSITORY if earlier is None else str(earlier)
    env = None if earlier is None else {**os.environ, "GIT_ALLOW_PROTOCOL": "file"}
    run([*git, "fetch", "--quiet", "--depth=1", origin, COMMIT], source, env)
    run([*git, "checkout", "--quiet", "--force", "--detach", COMMIT], source)
    run([*git, "clean", "-ffdxq"], source)
    if output(["git", "rev-parse", "HEAD"], source) != COMMIT:
        raise SystemExit("The firmware sources are not the pinned commit.")
    return source


def install_overlay(source: Path, ota_url: str) -> None:
    """Pebbo's changes: the patch, the components, the settings and the board code."""
    run(["git", "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn", str(OVERLAY / "pebbo.patch")], source)
    shutil.copy(OVERLAY / "idf_component.yml", source / "main" / "idf_component.yml")
    shutil.copy(OVERLAY / "dependencies.lock", source / "dependencies.lock")
    settings = (OVERLAY / "sdkconfig.pebbo").read_text(encoding="utf-8")
    (source / "sdkconfig.pebbo").write_text(
        f'{settings}CONFIG_OTA_URL="{ota_url}"\n', encoding="utf-8", newline="\n"
    )
    board = source / BOARD
    shutil.rmtree(board)
    shutil.copytree(BOARD_CODE, board)


def take_components(earlier: Path, source: Path, storage: Path) -> None:
    """Use the components of an earlier build. The copies are checked as after a download.

    ``storage`` gets what the component manager asks its server for: the versions, and the
    list of the files of each component.
    """
    managed = source / "managed_components"
    shutil.copytree(earlier / "managed_components", managed)
    component_files.check(managed, OVERLAY)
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


def build_environment(work: Path, storage: Path | None = None) -> dict[str, str]:
    """The environment of the build: the public registry, own caches, nothing personal.

    With a local ``storage`` the component manager asks that one, and nothing is contacted.
    """
    env = {name: value for name, value in os.environ.items() if not name.startswith("IDF_COMPONENT_")}
    env.pop("MSYSTEM", None)  # idf.py does nothing in Git Bash, and reports success
    if storage is not None:
        env = {name: value for name, value in env.items() if not name.upper().endswith("_PROXY")}
        env |= {"HTTP_PROXY": NOWHERE, "HTTPS_PROXY": NOWHERE, "ALL_PROXY": NOWHERE, "NO_PROXY": ""}
        env |= {"GIT_ALLOW_PROTOCOL": "file", "IDF_COMPONENT_LOCAL_STORAGE_URL": storage.as_uri()}
    return env | {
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
    """Put the components in place, and stop if they or the settings are not those of Pebbo."""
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
    """The component manager kept to the lock. What it put in place is checked by component_files."""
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
    parser.add_argument("--work", type=Path, default=HERE / "build", help="where the firmware sources go")
    parser.add_argument(
        "--from",
        dest="earlier",
        type=Path,
        help="work folder of an earlier build: take the sources and components from there, without network",
    )
    parser.add_argument("--jobs", type=int, default=max(1, min(6, (os.cpu_count() or 2) // 2)))
    arguments = parser.parse_args()

    ota_url = ota_address(arguments.core)
    work = arguments.work.resolve()
    earlier = arguments.earlier.resolve() / "xiaozhi" if arguments.earlier else None
    if earlier and (earlier.parent == work or not (earlier / "managed_components").is_dir()):
        raise SystemExit("--from needs the work folder of an earlier build, and --work another one.")
    checking = ipaddress.ip_address(urlsplit(ota_url).hostname or "").is_loopback
    name = "pebbo-box-3-check" if checking else "pebbo-box-3"
    out = HERE / "out"
    out.mkdir(exist_ok=True)
    set_aside(out, name)
    idf = check_idf()
    source = checkout(work, earlier)
    install_overlay(source, ota_url)
    storage = None
    if earlier:
        storage = work / "component-storage"
        take_components(earlier, source, storage)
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
