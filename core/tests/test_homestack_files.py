"""The home stack's files: pinned images, the compose project and the scripts in its containers."""

import errno
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tarfile
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from folders import move_folder

from pebbo.homestack import docker as engine
from pebbo.homestack import helper, images, layout
from pebbo.homestack.container import gateway, netcheck, snapshot
from pebbo.homestack.layout import (
    GATEWAY,
    HOME_ASSISTANT,
    MUSIC_ASSISTANT,
    SANDBOX,
    SNAPSHOT,
    Settings,
)

REPOSITORY = Path(__file__).resolve().parents[2]
DEPLOYED = REPOSITORY / "deploy" / "home-stack"


def services() -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = layout.compose(Settings())["services"]
    return found


# --- pinned images ---


def test_images_are_pinned_by_digest_and_old_enough() -> None:
    assert images.too_new() == []
    for image in images.IMAGES:
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", image.digest)
        assert image.reference == f"{image.repository}:{image.version}@{image.digest}"
        assert image.repository.split("/")[0] == images.REGISTRY_HOSTS[0]
        assert image.licence == "Apache-2.0"
        assert image.age_days >= images.MINIMUM_AGE_DAYS


def test_only_the_two_audited_images_are_used() -> None:
    used = {service["image"] for service in services().values()}
    assert used == {image.reference for image in images.IMAGES}
    # Pebbo's own scripts run in the Home Assistant image, so no third image needs an audit.
    for name in (SANDBOX, GATEWAY, SNAPSHOT):
        assert services()[name]["image"] == images.HOME_ASSISTANT.reference


# --- the compose project ---


def test_starting_the_stack_never_downloads_or_builds() -> None:
    for service in services().values():
        assert service["pull_policy"] == "never"
        assert "build" not in service


def test_only_the_gateway_publishes_ports_and_only_on_loopback() -> None:
    for name, service in services().items():
        if name != GATEWAY:
            assert "ports" not in service
    assert services()[GATEWAY]["ports"] == [
        "127.0.0.1:8123:8123",
        "127.0.0.1:8095:8095",
        "127.0.0.1:8124:8124",
    ]
    moved = layout.compose(Settings(port=18123, page_port=18124))["services"][GATEWAY]
    assert moved["ports"][::2] == ["127.0.0.1:18123:8123", "127.0.0.1:18124:8124"]
    # The policies name the ports a browser uses, not the ones inside the container.
    assert moved["command"][1::2] == ["8124:18124", "8123:18123=sandbox:8123", "8095=sandbox:8095"]


def test_the_gateway_understands_its_command_and_finds_its_files() -> None:
    page, home, music = services()[GATEWAY]["command"][1::2]
    assert gateway.parse_listener(page) == (8124, 8124)
    assert gateway.parse_service("x", home) == (8123, gateway.Service("x", 8123, "sandbox", 8123))
    assert gateway.parse_service("x", music) == (8095, gateway.Service("x", 8095, "sandbox", 8095))
    served = {"guard.js", *(name for name, _ in gateway.PAGE_FILES.values())}
    assert served == set(layout.BROWSER_FILES) == {path.name for path in gateway.FILES.iterdir()}
    assert "./tools/browser:/opt/pebbo/browser:ro" in services()[GATEWAY]["volumes"]


def test_the_services_share_a_network_without_a_way_out() -> None:
    project = layout.compose(Settings())
    assert project["networks"] == {"sealed": {"internal": True}, "edge": {}}
    assert services()[SANDBOX]["networks"] == ["sealed"]
    assert services()[SANDBOX]["dns"] == ["127.0.0.1"]
    for name in (HOME_ASSISTANT, MUSIC_ASSISTANT):
        service = services()[name]
        assert service["network_mode"] == "service:sandbox"
        assert "networks" not in service
        # Neither starts before the sandbox proved that it is sealed.
        assert service["depends_on"] == {SANDBOX: {"condition": "service_healthy"}}
    assert services()[SANDBOX]["healthcheck"]["test"][-1] == "/opt/pebbo/netcheck.py"
    # One slow answer on a busy computer is not yet an open network.
    assert services()[SANDBOX]["healthcheck"]["retries"] == 3
    assert services()[SANDBOX]["healthcheck"]["timeout"] == "10s"
    assert services()[SNAPSHOT]["network_mode"] == "none"
    # The gateway is the only container that also sits on a network with a way out.
    assert [name for name, service in services().items() if "edge" in service.get("networks", [])] == [
        GATEWAY
    ]


def test_every_container_runs_with_the_least_it_needs() -> None:
    allowed = {
        SANDBOX: [],
        GATEWAY: [],
        HOME_ASSISTANT: ["CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"],
        MUSIC_ASSISTANT: ["CHOWN", "DAC_OVERRIDE", "FOWNER"],
        SNAPSHOT: ["DAC_OVERRIDE"],
    }
    for name, service in services().items():
        assert service["cap_drop"] == ["ALL"]
        assert service.get("cap_add", []) == allowed[name]
        assert service["security_opt"] == ["no-new-privileges:true"]
        assert service["logging"]["options"] == {"max-size": "10m", "max-file": "3"}
        for forbidden in ("privileged", "devices", "pid", "ipc", "extra_hosts", "env_file"):
            assert forbidden not in service
        assert service.get("network_mode") != "host"
    for name in (SANDBOX, GATEWAY):
        assert services()[name]["user"] == "65534:65534"
        assert services()[name]["read_only"] is True
    rendered = layout.to_yaml(layout.compose(Settings()))
    assert "docker.sock" not in rendered
    assert "${" not in rendered  # nothing is resolved from the environment at start


def test_no_container_takes_a_proxy_from_docker() -> None:
    # Docker's client adds the proxy settings of its own configuration to a container, unless
    # the service names the variable itself. Every service names all of them, empty.
    names = {"HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "FTP_PROXY", "ALL_PROXY"}
    assert set(layout.PROXY_VARIABLES) == names
    for name, service in services().items():
        environment = service["environment"]
        for variable in names | {variable.lower() for variable in names}:
            assert environment[variable] == "", (name, variable)
    assert services()[HOME_ASSISTANT]["environment"]["TZ"] == "Europe/Zurich"
    # The two services ask themselves whether they answer, and never through a proxy.
    for name in (HOME_ASSISTANT, MUSIC_ASSISTANT):
        script = services()[name]["healthcheck"]["test"][-1]
        assert "ProxyHandler({})" in script and "http://127.0.0.1:" in script
        compile(script, name, "exec")


def test_only_the_stack_directory_is_mounted() -> None:
    mounts = [mount for service in services().values() for mount in service.get("volumes", [])]
    assert mounts
    assert all(mount.startswith("./") for mount in mounts)
    assert "volumes" not in layout.compose(Settings())  # no named volume that a cleanup could drop


def test_yaml_is_what_a_yaml_reader_makes_of_it() -> None:
    yaml = pytest.importorskip("yaml")
    for settings in (Settings(), Settings(port=18123, timezone="Etc/GMT+1", project="pebbo-test")):
        assert yaml.safe_load(layout.to_yaml(layout.compose(settings))) == layout.compose(settings)
    tricky = {"a": ["no", "8123:8123", 'say "hi"', "back\\slash", "", True, 3], "b": {}, "c": [], "d": [[1]]}
    assert yaml.safe_load(layout.to_yaml(tricky)) == tricky


def test_yaml_refuses_what_it_cannot_write_exactly() -> None:
    with pytest.raises(TypeError):
        layout.to_yaml({"key with space": 1})
    with pytest.raises(TypeError):
        layout.to_yaml({"value": 1.5})


@pytest.mark.parametrize(
    "values",
    [
        {"port": 80},
        {"port": 8095},
        {"port": 8124},
        {"page_port": 8095},
        {"page_port": 80},
        {"timezone": "Europe/Zurich; x"},
        {"project": "Home"},
    ],
)
def test_settings_refuse_unusable_values(values: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        Settings(**values)


# --- the seeded Home Assistant configuration ---


def test_home_assistant_starts_without_the_parts_that_call_out() -> None:
    seeded = layout.seeded_files()
    configuration = seeded["homeassistant/configuration.yaml"]
    entries = set(re.findall(r"^([a-z0-9_]+):", configuration, re.MULTILINE))
    assert not entries & {"default_config", "cloud", "my", "homeassistant_alerts", "zeroconf", "ssdp"}
    assert not entries & {"go2rtc", "mobile_app", "dhcp", "usb", "bluetooth", "weather", "met"}
    assert {"frontend", "conversation", "assist_pipeline"} <= entries
    onboarding = json.loads(seeded["homeassistant/.storage/onboarding"])
    # The location step would add a weather service, a radio directory and a cloud voice;
    # the analytics step would ask to send statistics.
    assert onboarding["data"]["done"] == ["core_config", "analytics"]
    assert onboarding["key"] == "onboarding"


# --- the copy in deploy/home-stack ---


def test_the_repository_copy_is_the_rendering_of_the_defaults() -> None:
    expected = {**layout.managed_files(Settings()), **layout.seeded_files()}
    for name, text in expected.items():
        assert (DEPLOYED / name).read_bytes().decode("utf-8") == text, name
    found = {path.relative_to(DEPLOYED).as_posix() for path in DEPLOYED.rglob("*") if path.is_file()}
    assert found == {*expected, "README.md"}


def test_render_writes_a_new_stack_and_refuses_one_in_use(tmp_path: Path) -> None:
    written = layout.render(tmp_path, Settings())
    assert set(written) == {**layout.managed_files(Settings()), **layout.seeded_files()}.keys()
    assert layout.pending(tmp_path, Settings()) == ([], [])
    (tmp_path / "homeassistant" / ".HA_VERSION").write_text("2026.12.2", encoding="utf-8")
    with pytest.raises(ValueError):
        layout.render(tmp_path, Settings())


# --- writing the stack directory ---


def test_write_creates_the_stack_and_is_repeatable(tmp_path: Path) -> None:
    directory = tmp_path / "home-stack"
    changed = layout.write(directory, Settings(), "20270101T000000Z")
    assert "compose.yaml" in changed and "homeassistant/.storage/onboarding" in changed
    assert layout.PRIVATE_DIRECTORIES == ("secrets", "backups", "replaced")
    for name in (*layout.DIRECTORIES, *layout.PRIVATE_DIRECTORIES):
        assert (directory / name).is_dir()
    assert b"\r" not in (directory / "compose.yaml").read_bytes()
    assert layout.write(directory, Settings(), "20270101T000001Z") == []
    assert list((directory / layout.REPLACED).iterdir()) == []


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX access rights")
def test_write_keeps_the_stack_to_its_owner_and_closes_it_again(tmp_path: Path) -> None:
    directory = tmp_path / "home-stack"
    for folder in (directory, directory / "backups"):
        folder.mkdir()
        folder.chmod(0o755)
    assert layout.open_to_others(directory) == ["the folder itself", "backups"]

    layout.write(directory, Settings(), "20270101T000000Z")

    for private in (directory, *(directory / name for name in layout.PRIVATE_DIRECTORIES)):
        assert private.stat().st_mode & 0o777 == 0o700, private
    assert layout.open_to_others(directory) == []
    # What the containers' unprivileged user reads stays readable: Docker mounts each file by itself.
    assert (directory / "tools" / "netcheck.py").stat().st_mode & 0o044 == 0o044
    (directory / "replaced").chmod(0o750)
    assert layout.open_to_others(directory) == ["replaced"]
    assert layout.open_to_others(tmp_path / "missing") == []


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX access rights")
@pytest.mark.parametrize("umask", [0o077, 0o027])
def test_a_strict_umask_closes_nothing_the_gateway_has_to_read(tmp_path: Path, umask: int) -> None:
    directory = tmp_path / "home-stack"
    previous = os.umask(umask)
    try:
        layout.write(directory, Settings(), "20270101T000000Z")
        page = directory / layout.PAGE_DIRECTORY
        page.chmod(0o700)
        layout.write(directory, Settings(), "20270101T000001Z")  # Also when no file changes.
    finally:
        os.umask(previous)

    def mode(path: Path) -> int:
        return path.stat().st_mode & 0o777

    assert mode(page) == 0o755
    assert {path.name: mode(path) for path in page.iterdir()} == dict.fromkeys(layout.BROWSER_FILES, 0o644)
    # Nothing else is opened for it.
    for private in (directory, *(directory / name for name in layout.PRIVATE_DIRECTORIES)):
        assert mode(private) == 0o700, private
    for name in layout.DIRECTORIES:
        assert mode(directory / name) == 0o777 & ~umask, name


def test_write_keeps_what_the_owner_changed_and_what_it_replaces(tmp_path: Path) -> None:
    directory = tmp_path / "home-stack"
    layout.write(directory, Settings(), "20270101T000000Z")
    configuration = directory / "homeassistant" / "configuration.yaml"
    configuration.write_text("frontend:\nlight: !include lights.yaml\n", encoding="utf-8")
    (directory / "compose.yaml").write_text("services: {}\n", encoding="utf-8")

    assert layout.pending(directory, Settings()) == (["compose.yaml"], [])
    assert layout.write(directory, Settings(), "20270101T000001Z") == ["compose.yaml"]

    assert configuration.read_text(encoding="utf-8").startswith("frontend:\nlight:")
    kept = directory / "replaced" / "20270101T000001Z" / "compose.yaml"
    assert kept.read_text(encoding="utf-8") == "services: {}\n"
    assert (directory / "compose.yaml").read_text(encoding="utf-8") == layout.managed_files(Settings())[
        "compose.yaml"
    ]


def _changed_stack(directory: Path) -> dict[str, bytes]:
    """A stack whose managed files all differ from this version, and what is in it."""
    layout.write(directory, Settings(), "20270101T000000Z")
    for name in layout.managed_files(Settings()):
        (directory / name).write_text(f"# an earlier {name}\n", encoding="utf-8")
    return _files(directory)


@pytest.mark.parametrize("failing", ["tools/gateway.py", "tools/snapshot.py", "compose.yaml"])
def test_a_write_that_cannot_complete_a_new_file_changes_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    directory = tmp_path / "home-stack"
    before = _changed_stack(directory)
    real = Path.write_bytes

    def write_bytes(path: Path, data: Any) -> int:
        if path.name == Path(failing).name + ".partial":
            real(path, data[: len(data) // 2])  # the disk is full half way through
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(path, data)

    monkeypatch.setattr(Path, "write_bytes", write_bytes)
    with pytest.raises(OSError, match="No space left"):
        layout.write(directory, Settings(), "20270101T000001Z")
    monkeypatch.setattr(Path, "write_bytes", real)

    # Every file is there as it was, nothing half written is left, and nothing was moved away.
    assert _files(directory) == before
    assert layout.write(directory, Settings(), "20270101T000002Z") == list(layout.managed_files(Settings()))
    assert layout.pending(directory, Settings()) == ([], [])


def test_a_file_in_use_is_never_missing_while_it_is_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "home-stack"
    before = _changed_stack(directory)
    managed = layout.managed_files(Settings())
    real, swaps = os.replace, [0]

    def replace(source: Any, target: Any) -> None:
        # At every swap all files exist, each one complete: as it was or as it will be.
        for name, text in managed.items():
            assert (directory / name).read_bytes() in (before[name], text.encode()), name
        assert Path(source).read_bytes() == managed[Path(target).relative_to(directory).as_posix()].encode()
        # The scripts are in place before the compose file that names them.
        assert Path(target).name != "compose.yaml" or swaps[0] == len(managed) - 1
        swaps[0] += 1
        if swaps[0] == 3:
            raise PermissionError("synthetic")
        real(source, target)

    monkeypatch.setattr("pebbo.files.WAITS", False)  # A refusal that lasts.
    monkeypatch.setattr(os, "replace", replace)
    with pytest.raises(PermissionError):
        layout.write(directory, Settings(), "20270101T000001Z")
    monkeypatch.setattr(os, "replace", real)

    # Two files are new, two are as they were, and the earlier version of each new one is kept.
    after = _files(directory)
    new = [name for name, text in managed.items() if after[name] == text.encode()]
    assert len(new) == 2 and "compose.yaml" not in new
    for name in managed:
        assert after[name] == (managed[name].encode() if name in new else before[name])
    kept = _files(directory / "replaced" / "20270101T000001Z")
    assert {name: kept[name] for name in new} == {name: before[name] for name in new}
    assert not [name for name in after if name.endswith(".partial")]

    assert sorted(layout.write(directory, Settings(), "20270101T000002Z")) == sorted(set(managed) - set(new))
    assert layout.pending(directory, Settings()) == ([], [])


def test_a_home_assistant_that_ran_is_never_seeded_again(tmp_path: Path) -> None:
    directory = tmp_path / "home-stack"
    layout.write(directory, Settings(), "20270101T000000Z")
    (directory / "homeassistant" / ".HA_VERSION").write_text("2026.12.2", encoding="utf-8")
    (directory / "homeassistant" / "scenes.yaml").unlink()
    (directory / "homeassistant" / ".storage" / "onboarding").unlink()
    assert layout.write(directory, Settings(), "20270101T000001Z") == []
    assert not (directory / "homeassistant" / "scenes.yaml").exists()


# --- the sandbox's isolation probe ---

DOCKER_RESOLVER = "nameserver 127.0.0.11\noptions ndots:0\n\n# ExtServers: [127.0.0.1]\n"


def test_a_network_without_routes_and_forwarders_is_sealed() -> None:
    result = netcheck.report(DOCKER_RESOLVER, route=lambda address: False)
    assert result["sealed"] is True
    assert result["problems"] == []
    assert set(result["routes"]) == set(netcheck.PROBES)
    assert result["forwarders"] == ["127.0.0.1"]


@pytest.mark.parametrize(
    ("resolv_conf", "routed", "expected"),
    [
        (DOCKER_RESOLVER, "203.0.113.1", "There is a route to 203.0.113.1."),
        (DOCKER_RESOLVER, "2001:db8::1", "There is a route to 2001:db8::1."),
        ("nameserver 192.0.2.53\n", "", "Names are resolved by 192.0.2.53 instead of Docker's own resolver."),
        (
            "nameserver 127.0.0.11\n# ExtServers: [host(192.0.2.53)]\n",
            "",
            "Unknown names are passed on to host(192.0.2.53).",
        ),
        (
            "nameserver 127.0.0.11\n# ExtServers: [192.0.2.53]\n",
            "",
            "Unknown names are passed on to 192.0.2.53.",
        ),
        ("", "", "No resolver is configured, so Docker's own resolver is not in use."),
    ],
)
def test_the_probe_names_what_is_not_sealed(resolv_conf: str, routed: str, expected: str) -> None:
    result = netcheck.report(resolv_conf, route=lambda address: address == routed)
    assert result["sealed"] is False
    assert expected in result["problems"]


def test_the_probe_asks_the_kernel_without_sending() -> None:
    # Only loopback can be asked here: the test guard refuses every other address.
    assert netcheck.has_route("127.0.0.1") is True
    assert all(not address.startswith("127.") for address in netcheck.PROBES)


def test_the_probe_exits_with_its_verdict(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    resolv_conf = tmp_path / "resolv.conf"
    resolv_conf.write_text(DOCKER_RESOLVER, encoding="utf-8")
    assert netcheck.main([], resolv_conf, lambda address: False) == 0
    assert json.loads(capsys.readouterr().out)["sealed"] is True
    assert netcheck.main(["--hold"], resolv_conf, lambda address: True) == 1  # never holds unsealed
    assert json.loads(capsys.readouterr().out)["sealed"] is False
    assert netcheck.main([], tmp_path / "missing", lambda address: False) == 1


def test_the_probe_keeps_checking_while_it_holds_the_network(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    resolv_conf = tmp_path / "resolv.conf"
    resolv_conf.write_text(DOCKER_RESOLVER, encoding="utf-8")
    waits: list[float] = []
    routed: list[str] = []

    def wait(seconds: float) -> bool:
        waits.append(seconds)
        if len(waits) == 3:
            routed.append("203.0.113.1")  # the network gets a way out while it is held
        return False

    # It ends by itself, with an error, at the first check after the seal is lost.
    assert netcheck.main(["--hold"], resolv_conf, lambda address: address in routed, wait) == 1
    assert waits == [netcheck.HOLD_INTERVAL] * 3 and 0 < netcheck.HOLD_INTERVAL <= 10
    first, last = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert first["sealed"] is True
    assert last["sealed"] is False and last["problems"] == ["There is a route to 203.0.113.1."]

    # A resolver that changes under it counts as well.
    def rewrite(seconds: float) -> bool:
        resolv_conf.write_text("nameserver 192.0.2.53\n", encoding="utf-8")
        return False

    assert netcheck.main(["--hold"], resolv_conf, lambda address: False, rewrite) == 1
    assert "192.0.2.53" in capsys.readouterr().out

    # While it stays sealed it holds, checking each time, until it is told to end.
    resolv_conf.write_text(DOCKER_RESOLVER, encoding="utf-8")
    asked: list[str] = []

    def route(address: str) -> bool:
        asked.append(address)
        return False

    rounds = iter([False] * 20 + [True])
    assert netcheck.main(["--hold"], resolv_conf, route, lambda seconds: next(rounds)) == 0
    assert len(asked) == 21 * len(netcheck.PROBES)
    assert len(capsys.readouterr().out.splitlines()) == 1


# --- snapshots ---


def permit(root: Path) -> list[str]:
    """What the snapshot tool needs on its command line before it touches the data."""
    return ["--permit", helper.issue(root, "synthetic", "", "")]


def _stack(root: Path) -> None:
    (root / "homeassistant" / ".storage").mkdir(parents=True)
    (root / "homeassistant" / "configuration.yaml").write_text("frontend:\n", encoding="utf-8")
    (root / "homeassistant" / ".storage" / "core.config").write_text("{}", encoding="utf-8")
    (root / "music-assistant" / ".cache").mkdir(parents=True)
    (root / "music-assistant" / "settings.json").write_text("{}", encoding="utf-8")
    (root / "music-assistant" / ".cache" / "cover.bin").write_bytes(b"\0" * 64)
    (root / "secrets").mkdir()
    (root / "secrets" / "home-assistant-token").write_text("synthetic", encoding="utf-8")


def test_a_snapshot_holds_the_data_but_no_cache_and_no_secrets(tmp_path: Path) -> None:
    _stack(tmp_path)
    target = snapshot.create(tmp_path, "20270101T000000Z-manual")
    assert target == tmp_path / "backups" / "20270101T000000Z-manual.tar.gz"
    with tarfile.open(target) as archive:
        members = set(archive.getnames())
    assert "homeassistant/.storage/core.config" in members
    assert "music-assistant/settings.json" in members
    assert not any(".cache" in member or "secrets" in member for member in members)
    assert snapshot.names(tmp_path) == ["20270101T000000Z-manual"]
    with pytest.raises(snapshot.SnapshotError, match="exists already"):
        snapshot.create(tmp_path, "20270101T000000Z-manual")
    assert not list((tmp_path / "backups").glob("*.partial"))


@pytest.mark.parametrize("absent", [*snapshot.DATA_DIRECTORIES, None])
def test_no_snapshot_of_an_incomplete_or_unfinished_pair(tmp_path: Path, absent: str | None) -> None:
    _stack(tmp_path)
    if absent:
        move_folder(tmp_path / absent, tmp_path / "held")
    else:
        (tmp_path / ".restore-interrupted").mkdir()
    before = _files(tmp_path)
    with pytest.raises(snapshot.SnapshotError):
        snapshot.create(tmp_path, "mixed")
    assert snapshot.names(tmp_path) == [] and _files(tmp_path) == before


@pytest.mark.parametrize("contents", ["homeassistant", "music-assistant", "files"])
def test_only_a_pair_of_folders_can_replace_the_data(tmp_path: Path, contents: str) -> None:
    _stack(tmp_path)
    marker = tmp_path / ".restore-interrupted"
    marker.mkdir()
    (marker / "waiting").write_bytes(b"keep")
    (tmp_path / "backups").mkdir()
    with tarfile.open(snapshot.archive_path(tmp_path, "old"), "w:gz") as archive:
        if contents == "files":
            for directory in snapshot.DATA_DIRECTORIES:
                archive.addfile(tarfile.TarInfo(directory))
        else:
            archive.add(tmp_path / contents, arcname=contents)
    before = _files(tmp_path)
    with pytest.raises(snapshot.SnapshotError) as raised:
        snapshot.restore(tmp_path, "old", "attempt")
    assert raised.value.intact and _files(tmp_path) == before
    assert not (tmp_path / "replaced").exists() and not (tmp_path / ".restore-attempt").exists()


def test_a_restore_moves_the_current_data_aside_instead_of_deleting_it(tmp_path: Path) -> None:
    _stack(tmp_path)
    snapshot.create(tmp_path, "before")
    configuration = tmp_path / "homeassistant" / "configuration.yaml"
    configuration.write_text("broken: [\n", encoding="utf-8")
    (tmp_path / "homeassistant" / "added-later.yaml").write_text("x: 1\n", encoding="utf-8")

    assert snapshot.restore(tmp_path, "before", "20270102T000000Z") == ["homeassistant", "music-assistant"]

    assert configuration.read_text(encoding="utf-8") == "frontend:\n"
    assert not (tmp_path / "homeassistant" / "added-later.yaml").exists()
    kept = tmp_path / "replaced" / "20270102T000000Z"
    assert (kept / "homeassistant" / "configuration.yaml").read_text(encoding="utf-8") == "broken: [\n"
    assert (kept / "homeassistant" / "added-later.yaml").is_file()
    assert (kept / "music-assistant" / ".cache" / "cover.bin").is_file()
    assert not list(tmp_path.glob(".restore-*"))
    assert (tmp_path / "backups" / "before.tar.gz").is_file()
    with pytest.raises(snapshot.SnapshotError, match="time stamp exists already"):
        snapshot.restore(tmp_path, "before", "20270102T000000Z")


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX access rights")
def test_snapshots_and_what_a_restore_keeps_are_for_their_owner_only(tmp_path: Path) -> None:
    _stack(tmp_path)
    previous = os.umask(0o022)
    try:
        target = snapshot.create(tmp_path, "before")
        snapshot.restore(tmp_path, "before", "20270102T000000Z")
    finally:
        os.umask(previous)
    assert target.stat().st_mode & 0o777 == 0o600
    for folder in ("backups", "replaced", "replaced/20270102T000000Z"):
        assert (tmp_path / folder).stat().st_mode & 0o777 == 0o700, folder


def test_a_snapshot_that_ends_early_is_refused_and_leaves_nothing_behind(tmp_path: Path) -> None:
    _stack(tmp_path)
    (tmp_path / "homeassistant" / "large.bin").write_bytes(os.urandom(200_000))
    target = snapshot.create(tmp_path, "cut")
    target.write_bytes(target.read_bytes()[: target.stat().st_size // 2])
    before = _files(tmp_path)

    with pytest.raises(snapshot.SnapshotError, match="cannot be read"):
        snapshot.restore(tmp_path, "cut", "20270102T000000Z")

    assert _files(tmp_path) == before
    assert not list(tmp_path.glob(".restore-*")) and not (tmp_path / "replaced").exists()


def _files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()
    }


def _data(root: Path) -> dict[str, bytes]:
    """The files in the two data folders, which a restore replaces."""
    return {name: data for name, data in _files(root).items() if name.startswith(snapshot.DATA_DIRECTORIES)}


FOR_GOOD = float("inf")


def _refused_moves(monkeypatch: pytest.MonkeyPatch, refused: dict[int, float]) -> list[float]:
    """Refuse chosen moves of a restore, counted from 1, as Windows does while a file is in use.

    Each is refused for that many seconds from its first attempt. They pass on a clock of the
    test's own. The result lists how long the tool waited each time.
    """
    real, waits = os.replace, list[float]()
    moves: dict[tuple[Any, Any], tuple[int, float]] = {}

    def replace(source: Any, target: Any) -> None:
        number, since = moves.setdefault((source, target), (len(moves) + 1, sum(waits)))
        if sum(waits) - since < refused.get(number, 0):
            raise PermissionError("synthetic")
        move_folder(source, target, real)

    monkeypatch.setattr(os, "replace", replace)
    clock = SimpleNamespace(
        monotonic=lambda: sum(waits), sleep=waits.append, strftime=time.strftime, gmtime=time.gmtime
    )
    monkeypatch.setattr(snapshot, "time", clock)
    return waits


@pytest.mark.parametrize("unconfirmed", ["staging", "installed"])
def test_a_restore_requires_both_folders_before_each_handover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unconfirmed: str
) -> None:
    _changed_after_snapshot(tmp_path)
    earlier = tmp_path / ".restore-earlier"
    earlier.mkdir()
    (earlier / "waiting").write_bytes(b"keep")
    staging = tmp_path / ".restore-attempt"
    previous = tmp_path / "replaced" / "attempt"
    folder = (staging if unconfirmed == "staging" else tmp_path) / "music-assistant"
    before, data = _files(tmp_path), _data(tmp_path)
    lstat = Path.lstat

    def cannot_confirm(path: Path) -> os.stat_result:
        if path == folder:
            raise PermissionError("synthetic")
        return lstat(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", cannot_confirm)
        with pytest.raises(snapshot.SnapshotError) as raised:
            snapshot.restore(tmp_path, "before", "attempt")
    if unconfirmed == "staging":
        assert raised.value.intact and not previous.exists() and not staging.exists()
        assert _files(tmp_path) == before
    else:
        assert not raised.value.intact and staging.is_dir()
        assert (earlier / "waiting").read_bytes() == b"keep"
        assert _data(previous) == data
        assert snapshot.names(tmp_path) == ["before"]


def test_a_restore_keeps_its_marker_if_it_cannot_retire_an_earlier_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _changed_after_snapshot(tmp_path)
    marker = tmp_path / ".restore-earlier"
    marker.mkdir()
    (marker / "waiting").write_bytes(b"keep")
    _refused_moves(monkeypatch, {5: FOR_GOOD})
    with pytest.raises(snapshot.SnapshotError) as raised:
        snapshot.restore(tmp_path, "before", "attempt")
    assert not raised.value.intact and (tmp_path / ".restore-attempt").is_dir()
    assert (marker / "waiting").read_bytes() == b"keep"
    previous = tmp_path / "replaced" / "attempt" / "homeassistant" / "configuration.yaml"
    assert previous.read_bytes().splitlines() == [b"later: 1"]
    assert snapshot.names(tmp_path) == ["before"]


def _changed_after_snapshot(root: Path) -> None:
    _stack(root)
    snapshot.create(root, "before")
    (root / "homeassistant" / "configuration.yaml").write_text("later: 1\n", encoding="utf-8")


# Both folders are moved aside (1, 2), then the unpacked ones are put in place (3, 4).
@pytest.mark.parametrize("move", [1, 2, 3, 4])
def test_a_restore_waits_while_another_program_reads_the_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, move: int
) -> None:
    _changed_after_snapshot(tmp_path)
    current = _data(tmp_path)

    waits = _refused_moves(monkeypatch, {move: 3})
    assert snapshot.restore(tmp_path, "before", "20270102T000000Z") == list(snapshot.DATA_DIRECTORIES)

    assert 3 <= sum(waits) < 3.2
    assert _data(tmp_path) == {
        "homeassistant/configuration.yaml": current["homeassistant/configuration.yaml"].replace(
            b"later: 1", b"frontend:"
        ),
        "homeassistant/.storage/core.config": b"{}",
        "music-assistant/settings.json": b"{}",
    }
    assert _files(tmp_path / "replaced" / "20270102T000000Z") == current
    assert not list(tmp_path.glob(".restore-*"))


def test_a_restore_waits_for_a_file_that_is_really_open(tmp_path: Path) -> None:
    """Only Windows refuses to move the folder then. Elsewhere the restore just goes through."""
    _changed_after_snapshot(tmp_path)
    configuration = tmp_path / "homeassistant" / "configuration.yaml"

    reader = configuration.open("rb")
    closing = threading.Timer(0.5, reader.close)
    closing.start()
    try:
        snapshot.restore(tmp_path, "before", "20270102T000000Z")
    finally:
        closing.join()

    assert configuration.read_text(encoding="utf-8") == "frontend:\n"
    kept = tmp_path / "replaced" / "20270102T000000Z" / "homeassistant" / "configuration.yaml"
    assert kept.read_text(encoding="utf-8") == "later: 1\n"


@pytest.mark.parametrize("move", [1, 2, 3, 4])
def test_a_folder_that_stays_in_use_ends_the_restore_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, move: int
) -> None:
    _changed_after_snapshot(tmp_path)
    before = _files(tmp_path)

    waits = _refused_moves(monkeypatch, {move: FOR_GOOD})
    with pytest.raises(snapshot.SnapshotError) as raised:
        snapshot.restore(tmp_path, "before", "20270102T000000Z")

    assert raised.value.intact and str(raised.value) == (
        "The snapshot could not be put in place (PermissionError). The data is as it was."
    )
    assert _files(tmp_path) == before
    assert snapshot.MOVE_SECONDS <= sum(waits) < snapshot.MOVE_SECONDS + 0.2
    assert not list(tmp_path.glob(".restore-*")) and list((tmp_path / "replaced").iterdir()) == []


# Undone in reverse: the first unpacked folder goes back (5), then the owner's two (6, 7).
@pytest.mark.parametrize("undo", [5, 6, 7])
def test_undoing_a_restore_waits_for_a_file_in_use_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, undo: int
) -> None:
    _changed_after_snapshot(tmp_path)
    before = _files(tmp_path)

    waits = _refused_moves(monkeypatch, {4: FOR_GOOD, undo: 3})
    with pytest.raises(snapshot.SnapshotError, match="The data is as it was") as raised:
        snapshot.restore(tmp_path, "before", "20270102T000000Z")

    assert raised.value.intact and _files(tmp_path) == before
    assert sum(waits) >= snapshot.MOVE_SECONDS + 3
    assert not list(tmp_path.glob(".restore-*"))


def test_an_unpacked_copy_that_cannot_be_deleted_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _changed_after_snapshot(tmp_path)
    data = _data(tmp_path)
    _refused_moves(monkeypatch, {4: FOR_GOOD})
    monkeypatch.setattr(shutil, "rmtree", lambda *_arguments, **_options: None)

    with pytest.raises(snapshot.SnapshotError) as raised:
        snapshot.restore(tmp_path, "before", "20270102T000000Z")

    assert raised.value.intact and _data(tmp_path) == data
    assert str(raised.value).endswith(
        "The data is as it was. The unpacked copy in .restore-20270102T000000Z could not be deleted."
    )


def test_a_restore_that_cannot_be_undone_says_where_the_data_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stack(tmp_path)
    snapshot.create(tmp_path, "before")
    (tmp_path / "homeassistant" / "configuration.yaml").write_text("later: 1\n", encoding="utf-8")
    before = {name: data for name, data in _files(tmp_path).items() if not name.startswith("backups/")}

    _refused_moves(monkeypatch, {4: FOR_GOOD, 5: FOR_GOOD})
    with pytest.raises(snapshot.SnapshotError, match=r"replaced/20270102T000000Z and \.restore-20270102T"):
        snapshot.restore(tmp_path, "before", "20270102T000000Z")

    # Nothing was deleted: every file of before is in the folder of what was replaced.
    kept = _files(tmp_path / "replaced" / "20270102T000000Z")
    assert {name: data for name, data in before.items() if not name.startswith("secrets/")} == kept


def test_the_snapshot_tool_says_whether_the_data_is_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _stack(tmp_path)
    assert snapshot.main(["create", "before", *permit(tmp_path)], tmp_path) == 0
    capsys.readouterr()

    def restore(stamp: str, refused: dict[int, float]) -> dict[str, Any]:
        _refused_moves(monkeypatch, refused)
        assert snapshot.main(["restore", "before", *permit(tmp_path), "--stamp", stamp], tmp_path) == 1
        monkeypatch.undo()
        printed: dict[str, Any] = json.loads(capsys.readouterr().out)
        return printed

    assert restore("20270102T000000Z", {4: FOR_GOOD}) == {
        "error": "The snapshot could not be put in place (PermissionError). The data is as it was.",
        "intact": True,
    }
    assert not list(tmp_path.glob(".restore-*"))

    # Neither put in place nor put back: the tool says so, and its folder stays as the sign of it.
    printed = restore("20270102T000001Z", {4: FOR_GOOD, 5: FOR_GOOD})
    assert printed["intact"] is False and ".restore-20270102T000001Z" in printed["error"]
    assert (tmp_path / ".restore-20270102T000001Z").is_dir()

    assert snapshot.main(["restore", "missing", *permit(tmp_path)], tmp_path) == 1
    assert json.loads(capsys.readouterr().out)["intact"] is True

    # A failure nobody foresaw: making a snapshot only reads, a restore may have moved data.
    def broken(*arguments: Any) -> Any:
        raise OSError("synthetic")

    monkeypatch.setattr(snapshot, "create", broken)
    monkeypatch.setattr(snapshot, "restore", broken)
    assert snapshot.main(["create", "second", *permit(tmp_path)], tmp_path) == 1
    assert json.loads(capsys.readouterr().out) == {"error": "OSError", "intact": True}
    assert snapshot.main(["restore", "before", *permit(tmp_path)], tmp_path) == 1
    assert json.loads(capsys.readouterr().out) == {"error": "OSError", "intact": False}
    monkeypatch.undo()

    # A restore that finishes keeps what the unfinished one left, out of the way.
    assert snapshot.restore(tmp_path, "before", "20270102T000002Z") == ["homeassistant", "music-assistant"]
    assert not list(tmp_path.glob(".restore-*"))
    assert (tmp_path / "replaced" / "20270102T000002Z" / "restore-20270102T000001Z").is_dir()
    assert (tmp_path / "homeassistant" / "configuration.yaml").read_text(encoding="utf-8") == "frontend:\n"
    assert (tmp_path / "music-assistant" / "settings.json").is_file()


def _archive(target: Path, member: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(target, "w:gz") as archive:
        data = b"synthetic"
        entry = tarfile.TarInfo(member)
        entry.size = len(data)
        archive.addfile(entry, io.BytesIO(data))


@pytest.mark.parametrize(
    "member", ["secrets/home-assistant-token", "../outside", "homeassistant/../../outside"]
)
def test_a_restore_refuses_an_archive_that_reaches_outside_the_data(tmp_path: Path, member: str) -> None:
    _stack(tmp_path)
    _archive(tmp_path / "backups" / "foreign.tar.gz", member)
    with pytest.raises(snapshot.SnapshotError, match="not a snapshot"):
        snapshot.restore(tmp_path, "foreign", "20270102T000000Z")
    assert (tmp_path / "homeassistant" / "configuration.yaml").read_text(encoding="utf-8") == "frontend:\n"
    assert not (tmp_path / "replaced").exists()
    assert not (tmp_path.parent / "outside").exists()


@pytest.mark.parametrize("name", ["../x", "a/b", "", ".hidden", "x" * 90, "a..b"])
def test_snapshot_names_cannot_leave_the_backup_folder(tmp_path: Path, name: str) -> None:
    _stack(tmp_path)
    with pytest.raises(snapshot.SnapshotError):
        snapshot.create(tmp_path, name)


def test_the_snapshot_tool_reports_in_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert snapshot.main(["create", "first", *permit(tmp_path)], tmp_path) == 1
    assert "no data" in json.loads(capsys.readouterr().out)["error"]
    _stack(tmp_path)
    assert snapshot.main(["create", "first", *permit(tmp_path)], tmp_path) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["snapshot"] == "first" and created["bytes"] > 0
    assert snapshot.main(["list"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out) == {"snapshots": ["first"]}
    assert (
        snapshot.main(["restore", "first", *permit(tmp_path), "--stamp", "20270102T000000Z"], tmp_path) == 0
    )
    assert json.loads(capsys.readouterr().out) == {
        "restored": ["homeassistant", "music-assistant"],
        "stamp": "20270102T000000Z",
    }
    assert snapshot.main(["restore", "missing", *permit(tmp_path)], tmp_path) == 1
    assert "no snapshot named missing" in json.loads(capsys.readouterr().out)["error"]


# --- only this computer's own Docker ---

SOCKET = "unix:///var/run/docker.sock"
PIPE = "npipe:////./pipe/docker_engine"


def _docker_settings(home: Path, current: object = None, contexts: dict[str, object] | None = None) -> Path:
    """The files a Docker client keeps: its configuration and its named contexts."""
    folder = home / ".docker"
    folder.mkdir(parents=True, exist_ok=True)
    if current is not None:
        (folder / "config.json").write_text(json.dumps({"currentContext": current}), encoding="utf-8")
    for name, host in (contexts or {}).items():
        meta = folder / "contexts" / "meta" / hashlib.sha256(name.encode()).hexdigest()
        meta.mkdir(parents=True)
        described = {"Name": name, "Metadata": {}, "Endpoints": {"docker": {"Host": host}}}
        (meta / "meta.json").write_text(json.dumps(described), encoding="utf-8")
    return folder


def test_without_a_setting_docker_is_the_default_engine_of_this_computer(tmp_path: Path) -> None:
    assert engine.local_endpoint({}, tmp_path, windows=False) == SOCKET
    assert engine.local_endpoint({}, tmp_path, windows=True) == PIPE
    empty = {"DOCKER_HOST": "  ", "DOCKER_CONTEXT": "default"}
    assert engine.local_endpoint(empty, tmp_path, windows=False) == SOCKET
    _docker_settings(tmp_path, current="default")
    assert engine.local_endpoint({}, tmp_path, windows=True) == PIPE
    (tmp_path / ".docker" / "config.json").write_text("{}", encoding="utf-8")
    assert engine.local_endpoint({}, tmp_path, windows=True) == PIPE


@pytest.mark.parametrize(
    ("host", "windows"),
    [
        ("unix:///run/user/1000/docker.sock", False),
        ("unix:///home/synthetic/.docker/desktop/docker.sock", False),
        ("npipe:////./pipe/docker_engine", True),
        ("npipe:////./pipe/dockerDesktopLinuxEngine", True),
    ],
)
def test_a_local_socket_or_pipe_is_used_wherever_it_is_set(tmp_path: Path, host: str, windows: bool) -> None:
    assert engine.local_endpoint({"DOCKER_HOST": f" {host} "}, tmp_path, windows=windows) == host
    _docker_settings(
        tmp_path, current="desktop", contexts={"desktop": host, "other": "tcp://192.0.2.10:2376"}
    )
    assert engine.local_endpoint({}, tmp_path, windows=windows) == host
    assert engine.local_endpoint({"DOCKER_CONTEXT": "desktop"}, tmp_path, windows=windows) == host
    elsewhere = _docker_settings(tmp_path / "elsewhere", current="rootless", contexts={"rootless": host})
    assert engine.local_endpoint({"DOCKER_CONFIG": str(elsewhere)}, tmp_path / "unused", windows) == host


@pytest.mark.parametrize(
    ("host", "windows"),
    [
        ("tcp://192.0.2.10:2376", False),
        ("tcp://192.0.2.10:2376", True),
        ("tcp://127.0.0.1:2375", False),  # may be a tunnel to another computer
        ("tcp://localhost:2375", True),
        ("ssh://synthetic@192.0.2.10", False),
        ("https://docker.example:2376", False),
        ("192.0.2.10:2375", False),
        ("fd://", False),
        ("npipe:////192.0.2.10/pipe/docker_engine", True),  # a pipe on another computer
        ("npipe:////fileserver/pipe/docker_engine", True),
        ("npipe:////./pipe/docker_engine/../../../192.0.2.10/pipe/docker_engine", True),
        ("npipe:////./pipe/", True),
        ("npipe://./pipe/docker_engine", True),
        ("npipe:////./pipe/docker_engine", False),
        ("unix:///var/run/docker.sock", True),
        ("unix://docker.sock", False),
        ("unix://", False),
        ("unix:///var/run/docker.sock tcp://192.0.2.10:2376", False),
    ],
)
def test_an_engine_that_is_not_a_local_socket_or_pipe_is_refused(
    tmp_path: Path, host: str, windows: bool
) -> None:
    _docker_settings(tmp_path, current="work", contexts={"work": host, "local": SOCKET})
    settings: list[dict[str, str]] = [{"DOCKER_HOST": host}, {"DOCKER_CONTEXT": "work"}, {}]
    for environment in settings:
        with pytest.raises(engine.NotLocal, match="not on this computer") as raised:
            engine.local_endpoint(environment, tmp_path, windows=windows)
        # Safe to show: neither the address nor the name of the context is repeated.
        assert host not in str(raised.value) and "work" not in str(raised.value)


def test_the_setting_that_docker_itself_would_follow_decides(tmp_path: Path) -> None:
    remote = "tcp://192.0.2.10:2376"
    _docker_settings(tmp_path, current="work", contexts={"work": remote, "local": SOCKET})

    assert engine.local_endpoint({"DOCKER_CONTEXT": "local"}, tmp_path, windows=False) == SOCKET
    both = {"DOCKER_HOST": "unix:///run/docker.sock", "DOCKER_CONTEXT": "work"}
    assert engine.local_endpoint(both, tmp_path, windows=False) == "unix:///run/docker.sock"
    with pytest.raises(engine.NotLocal):
        engine.local_endpoint({"DOCKER_HOST": remote, "DOCKER_CONTEXT": "local"}, tmp_path, windows=False)


@pytest.mark.parametrize("damage", ["no such context", "no address", "not JSON", "configuration not JSON"])
def test_settings_that_cannot_be_read_are_never_replaced_by_a_guess(tmp_path: Path, damage: str) -> None:
    folder = _docker_settings(tmp_path, current="work", contexts={"work": SOCKET})
    meta = folder / "contexts" / "meta" / hashlib.sha256(b"work").hexdigest() / "meta.json"
    if damage == "no such context":
        meta.unlink()
    elif damage == "no address":
        meta.write_text(
            json.dumps({"Name": "work", "Endpoints": {"docker": {"Host": None}}}), encoding="utf-8"
        )
    elif damage == "not JSON":
        meta.write_text("{", encoding="utf-8")
    else:
        (folder / "config.json").write_text("{", encoding="utf-8")

    with pytest.raises(engine.NotLocal, match="cannot be read, so its engine is unknown"):
        engine.local_endpoint({}, tmp_path, windows=False)


def test_every_docker_command_names_its_engine(tmp_path: Path) -> None:
    seen: list[tuple[list[str], Path | None]] = []

    def runner(
        arguments: Sequence[str], cwd: Path | None, timeout: float, keep: int | None = None
    ) -> engine.Completed:
        seen.append((list(arguments), cwd))
        return engine.Completed(0, "")

    docker = engine.Docker(tmp_path, "pebbo-home", SOCKET, runner)
    docker.client_problem()
    docker.engine_problem()
    docker.has_image("synthetic")
    docker.pull("synthetic")
    docker.inspect("container", "synthetic")
    docker.up()
    docker.tool(SNAPSHOT, "list")
    docker.compose("start")
    docker.services()
    docker.exec("synthetic", "true")
    docker.stop(["synthetic"])
    docker.stop(["one", "two"], 30)
    docker.lacks_image("synthetic")

    assert len(seen) == 13
    for line, _ in seen:
        assert line[:3] == ["docker", "--host", SOCKET]
        assert line.count("--host") == 1 and "--context" not in line
    project = ["compose", "--project-name", "pebbo-home", "--file", "compose.yaml", "--ansi", "never"]
    assert [line[3:10] == project and cwd == tmp_path for line, cwd in seen[5:8]] == [True] * 3
    assert [line[3:] for line, _ in seen[8:12]] == [
        ["ps", "--all", "--quiet", "--no-trunc", "--filter", "label=com.docker.compose.project=pebbo-home"],
        ["exec", "synthetic", "true"],
        ["stop", "synthetic"],
        ["stop", "-t", "30", "one", "two"],
    ]


@pytest.mark.parametrize("later", ["", "replacement"])
def test_an_engine_whose_identity_is_lost_gets_no_further_command(tmp_path: Path, later: str) -> None:
    seen: list[list[str]] = []
    pauses: list[float] = []
    reported = ["original"]

    def runner(
        arguments: Sequence[str], cwd: Path | None, timeout: float, keep: int | None = None
    ) -> engine.Completed:
        seen.append(list(arguments[3:]))
        if arguments[3] == "info":
            return engine.Completed(0 if reported[0] else 1, reported[0] + "\n")
        return engine.Completed(0, "")

    docker = engine.Docker(tmp_path, "pebbo-home", SOCKET, runner, sleep=pauses.append)
    assert docker.identify() == "original" and pauses == []
    reported[0] = later
    kind = engine.WrongEngine if later else engine.Unidentified

    with pytest.raises(engine.WrongEngine) as lost:
        docker.stop(["synthetic"])

    # The stop was not sent. An unreadable ID was asked for again, another one was not.
    looks = 1 if later else 1 + engine.IDENTITY_RETRIES
    assert type(lost.value) is kind and "may have taken effect" not in str(lost.value)
    assert seen[1:] == [["info", "--format", "{{.ID}}"]] * looks
    assert pauses == [engine.IDENTITY_PAUSE] * (looks - 1)
    assert "replacement" not in str(lost.value)

    # Nothing more goes to this engine, even if it answers as the original one again.
    reported[0] = "original"
    asked = len(seen)
    for again in (docker.identify, docker.services, docker.up, docker.engine_problem):
        with pytest.raises(engine.WrongEngine) as refused:
            again()
        assert type(refused.value) is kind
    with pytest.raises(engine.WrongEngine):
        docker.stop(["synthetic"])
    assert len(seen) == asked


def _described(folder: Path, name: str, **changed: Any) -> dict[str, Any]:
    labels = {
        "com.docker.compose.project": "pebbo-home",
        "com.docker.compose.service": name,
        "com.docker.compose.project.working_dir": str(folder),
        "com.docker.compose.oneoff": "True" if name == SNAPSHOT else "False",
    }
    state = {"Status": "running", "Health": {"Status": "healthy"}}
    return {"Id": f"id-{name}", "State": state, "Config": {"Labels": labels}} | changed


def _asked(folder: Path, *answers: tuple[engine.Completed, engine.Completed]) -> engine.Docker:
    """A Docker that answers each round of the two questions for the stack's containers."""
    rounds = iter(answers)
    current: list[tuple[engine.Completed, engine.Completed]] = []

    def runner(
        arguments: Sequence[str], cwd: Path | None, timeout: float, keep: int | None = None
    ) -> engine.Completed:
        if arguments[3] == "ps":
            current[:] = [next(rounds)]
            return current[0][0]
        return current[0][1]

    return engine.Docker(folder, "pebbo-home", SOCKET, runner)


def test_the_containers_are_read_with_their_marks_and_states(tmp_path: Path) -> None:
    documents = [
        _described(tmp_path, SANDBOX),
        _described(tmp_path / "." / "..", HOME_ASSISTANT, State={"Status": "paused"}),
        _described(tmp_path, SNAPSHOT, State={"Status": "exited", "Health": {"Status": "none"}}),
    ]
    folder = tmp_path / ".." / tmp_path.name  # another way to write the same folder
    documents[1] = _described(folder, HOME_ASSISTANT, State={"Status": "paused"})
    listed = engine.Completed(0, "id-1\nid-2\nid-3\n")
    found = _asked(tmp_path, (listed, engine.Completed(0, json.dumps(documents)))).services()
    assert found == [
        engine.Service(SANDBOX, f"id-{SANDBOX}", "running", "healthy"),
        engine.Service(HOME_ASSISTANT, f"id-{HOME_ASSISTANT}", "paused", ""),
        engine.Service(SNAPSHOT, f"id-{SNAPSHOT}", "exited", "", one_off=True),
    ]
    assert [service.ended for service in found] == [False, False, True]
    assert "Labels" not in repr(found)
    states = ["created", "exited", "dead", "running", "paused", "restarting", "removing", "", "later"]
    ended = [engine.Service("synthetic", "id", state, "").ended for state in states]
    assert ended == [True] * 3 + [False] * 6


def test_an_incomplete_answer_about_the_containers_is_unknown_and_not_empty(tmp_path: Path) -> None:
    listed, failed = engine.Completed(0, "id-1\nid-2\n"), engine.Completed(1, "", "synthetic")
    one = engine.Completed(0, json.dumps([_described(tmp_path, SANDBOX)]))
    both = engine.Completed(0, json.dumps([_described(tmp_path, SANDBOX), _described(tmp_path, GATEWAY)]))

    for answer in (failed, one, engine.Completed(0, "[{"), engine.Completed(1, both.output)):
        with pytest.raises(engine.StateUnknown, match="They may be running"):
            _asked(tmp_path, *[(listed, answer)] * 3).services()
        # One that disappeared between the two questions: asked again.
        assert len(_asked(tmp_path, (listed, answer), (listed, both)).services()) == 2
    with pytest.raises(engine.StateUnknown):
        _asked(tmp_path, *[(failed, failed)] * 3).services()
    assert _asked(tmp_path, (engine.Completed(0, ""), failed)).services() == []

    changes: list[dict[str, Any]] = [{"State": {}}, {"Id": ""}, {"Config": {"Labels": {}}}, {"Config": None}]
    for changed in changes:
        odd = engine.Completed(0, json.dumps([_described(tmp_path, SANDBOX, **changed)]))
        with pytest.raises(engine.StateUnknown):
            _asked(tmp_path, (engine.Completed(0, "id-1\n"), odd)).services()
    foreign = engine.Completed(0, json.dumps([_described(tmp_path / "elsewhere", SANDBOX)]))
    with pytest.raises(engine.Foreign, match="Pebbo does not touch them") as raised:
        _asked(tmp_path, (engine.Completed(0, "id-1\n"), foreign)).services()
    assert "elsewhere" not in str(raised.value)


def test_a_command_inherits_no_setting_for_another_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOCKER_HOST", "tcp://192.0.2.10:2376")
    monkeypatch.setenv("DOCKER_CONTEXT", "work")
    monkeypatch.setenv("DOCKER_TLS_VERIFY", "1")
    monkeypatch.setenv("DOCKER_CERT_PATH", "synthetic")
    monkeypatch.setenv("PEBBO_SYNTHETIC", "kept")
    names = ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH", "DOCKER_CLI_HINTS")
    script = f"import os; print([os.environ.get(name) for name in {(*names, 'PEBBO_SYNTHETIC')!r}])"

    done = engine.run([sys.executable, "-c", script], None, 60)

    assert done.ok and done.output.strip() == "[None, None, None, None, 'false', 'kept']"
    assert engine.run(["pebbo-synthetic-program-that-does-not-exist"], None, 5).code == 127


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        (engine.Completed(1, "", "Cannot connect"), "Docker is not running."),
        (engine.Completed(1, "", "permission denied while"), "This account may not use Docker"),
        (engine.Completed(1, "", "something else"), "Docker does not answer on this computer."),
        (engine.Completed(124, "", "timed out"), "Docker does not answer on this computer."),
        (engine.Completed(0, "\n"), "The version of the Docker engine cannot be read."),
        (engine.Completed(0, "27.5.1\n"), "Docker Engine 27.5.1 is older than 28.3.3."),
        (engine.Completed(0, "28.3.2\n"), "Docker Engine 28.3.2 is older than 28.3.3."),
        (engine.Completed(0, "28.3.3\n"), None),
        (engine.Completed(0, "v29.1.0-rc.2\n"), None),
    ],
)
def test_the_engine_must_keep_local_ports_local(
    tmp_path: Path, answer: engine.Completed, problem: str | None
) -> None:
    docker = engine.Docker(tmp_path, "pebbo-home", SOCKET, lambda arguments, cwd, timeout, keep=None: answer)
    found = docker.engine_problem()
    assert found == problem or (found is not None and problem is not None and found.startswith(problem))
