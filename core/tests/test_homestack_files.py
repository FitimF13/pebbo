"""The home stack's files: pinned images, the compose project and the scripts in its containers."""

import asyncio
import io
import json
import re
import tarfile
from pathlib import Path
from typing import Any

import pytest

from pebbo.homestack import images, layout
from pebbo.homestack.container import forward, netcheck, snapshot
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
    assert services()[GATEWAY]["ports"] == ["127.0.0.1:8123:8123", "127.0.0.1:8095:8095"]
    assert layout.compose(Settings(port=18123))["services"][GATEWAY]["ports"][0] == "127.0.0.1:18123:8123"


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
    [{"port": 80}, {"port": 8095}, {"port": 70000}, {"timezone": "Europe/Zurich; x"}, {"project": "Home"}],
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
    for name in (*layout.DIRECTORIES, layout.SECRETS):
        assert (directory / name).is_dir()
    assert b"\r" not in (directory / "compose.yaml").read_bytes()
    assert layout.write(directory, Settings(), "20270101T000001Z") == []
    assert list((directory / layout.REPLACED).iterdir()) == []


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


def test_a_home_assistant_that_ran_is_never_seeded_again(tmp_path: Path) -> None:
    directory = tmp_path / "home-stack"
    layout.write(directory, Settings(), "20270101T000000Z")
    (directory / "homeassistant" / ".HA_VERSION").write_text("2026.12.2", encoding="utf-8")
    (directory / "homeassistant" / "scenes.yaml").unlink()
    (directory / "homeassistant" / ".storage" / "onboarding").unlink()
    assert layout.write(directory, Settings(), "20270101T000001Z") == []
    assert not (directory / "homeassistant" / "scenes.yaml").exists()


# --- the gateway's forwarder ---


async def _echo_upper() -> tuple[asyncio.Server, int]:
    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write((await reader.read()).upper())
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def _through(port: int, data: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(data)
        writer.write_eof()
        return await asyncio.wait_for(reader.read(), 10)
    except ConnectionError:
        # Closed before it read what was sent, which the other end reports as a reset.
        return b""
    finally:
        writer.close()


def test_the_forwarder_relays_both_directions_and_the_end_of_the_stream() -> None:
    async def scenario() -> tuple[bytes, bytes]:
        target, target_port = await _echo_upper()
        (listener,) = await forward.serve([forward.Route(0, "127.0.0.1", target_port)], "127.0.0.1")
        port = listener.sockets[0].getsockname()[1]
        try:
            small = await _through(port, b"hello")
            large = await _through(port, b"x" * 300_000)
        finally:
            listener.close()
            target.close()
        return small, large

    small, large = asyncio.run(scenario())
    assert small == b"HELLO"
    assert large == b"X" * 300_000


def test_the_forwarder_closes_a_connection_it_cannot_pass_on() -> None:
    async def scenario() -> tuple[bytes, bool, bool]:
        target, target_port = await _echo_upper()
        target.close()
        await target.wait_closed()
        (listener,) = await forward.serve([forward.Route(0, "127.0.0.1", target_port)], "127.0.0.1")
        port = listener.sockets[0].getsockname()[1]
        try:
            answer = await _through(port, b"hello")
            return (
                answer,
                await forward.probe([("127.0.0.1", port)]),
                await forward.probe([("127.0.0.1", port), ("127.0.0.1", target_port)]),
            )
        finally:
            listener.close()

    assert asyncio.run(scenario()) == (b"", True, False)


def test_the_forwarder_reads_its_command_line(capsys: pytest.CaptureFixture[str]) -> None:
    assert forward.parse_route("8123=sandbox:8123") == forward.Route(8123, "sandbox", 8123)
    assert forward.parse_target("127.0.0.1:8095") == ("127.0.0.1", 8095)
    for wrong in (["8123"], ["0=sandbox:8123"], ["8123=sandbox"], ["8123=:8123"], [], ["--probe"]):
        assert forward.main(wrong) == 2
    assert "forward.py:" in capsys.readouterr().err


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


# --- snapshots ---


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
    assert snapshot.main(["create", "first"], tmp_path) == 1
    assert "no data" in json.loads(capsys.readouterr().out)["error"]
    _stack(tmp_path)
    assert snapshot.main(["create", "first"], tmp_path) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["snapshot"] == "first" and created["bytes"] > 0
    assert snapshot.main(["list"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out) == {"snapshots": ["first"]}
    assert snapshot.main(["restore", "first", "--stamp", "20270102T000000Z"], tmp_path) == 0
    assert json.loads(capsys.readouterr().out) == {
        "restored": ["homeassistant", "music-assistant"],
        "stamp": "20270102T000000Z",
    }
    assert snapshot.main(["restore", "missing"], tmp_path) == 1
    assert "no snapshot named missing" in json.loads(capsys.readouterr().out)["error"]
