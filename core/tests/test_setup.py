"""``pebbo setup`` and the settings file, on fresh synthetic directories."""

from __future__ import annotations

import contextlib
import json
import os
import socket
import sys
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from loguru import logger

from pebbo import netguard, settings
from pebbo.__main__ import main
from pebbo.languages import LANGUAGES
from pebbo.setup import home
from pebbo.setup.home import HomeConnection, SetupError
from pebbo.setup.install import SetupOptions, run_setup
from pebbo.setup.report import Item, redact, shell_path
from pebbo.store import Store
from pebbo.tools.mcp import is_home, set_home

TOKEN = "synthetic-home-token"  # noqa: S105 (a fake token)
OTHER_TOKEN = "another-synthetic-token"  # noqa: S105 (a fake token)
HOME_URL = "https://127.0.0.1:8123"
ASSIST_URL = f"{HOME_URL}/api/mcp/assist"

Run = Callable[..., tuple[int, dict[str, Any]]]


@pytest.fixture(autouse=True)
def clean_process() -> Iterator[None]:
    """Commands change the environment and install the guard for their whole process."""
    before = dict(os.environ)
    for name in [name for name in os.environ if name.startswith("PEBBO_")]:
        del os.environ[name]
    yield
    os.environ.clear()
    os.environ.update(before)
    netguard.uninstall()
    logger.remove()  # A command may have added this test's own standard error.


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    return tmp_path / "Pebbo Büro"  # Spaces and umlauts are normal in Windows paths.


@pytest.fixture
def setup(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> Run:
    def run(*arguments: str) -> tuple[int, dict[str, Any]]:
        code = main(["setup", "--json", "--data-dir", str(data_dir), *arguments])
        captured = capsys.readouterr()
        assert TOKEN not in captured.out + captured.err
        return code, json.loads(captured.out)

    return run


@pytest.fixture
def token_file(tmp_path: Path) -> Path:
    path = tmp_path / "token.txt"
    path.write_text(f"{TOKEN}\r\n", encoding="utf-8-sig")  # As Windows PowerShell writes it.
    return path


def statuses(report: dict[str, Any]) -> dict[str, str]:
    return {item["id"]: item["status"] for item in report["items"]}


def snapshot(directory: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in directory.iterdir() if path.is_file()}


# Fresh directory and repetition -------------------------------------------


def test_fresh_setup_creates_a_local_only_instance(setup: Run, data_dir: Path) -> None:
    code, report = setup()

    assert code == 0 and report["ok"]
    assert statuses(report) == {
        "data_dir": "created",
        "settings": "created",
        "database": "created",
        "models": "skipped",
    }
    assert json.loads((data_dir / "settings.json").read_text("utf-8")) == {"version": 1, "settings": {}}
    assert Store(data_dir / "pebbo.sqlite3").mcp_servers() == []
    assert "--data-dir" in report["next"][0]


def test_preview_changes_nothing(setup: Run, data_dir: Path) -> None:
    code, report = setup("--dry-run", "--set", "port=8123", "--download-models")

    assert code == 0 and report["dry_run"]
    assert set(statuses(report).values()) == {"planned"}
    assert "port=8123" in report["items"][1]["message"]
    assert not data_dir.exists()


def test_second_run_changes_nothing(setup: Run, data_dir: Path, token_file: Path) -> None:
    arguments = (
        "--set",
        "port=8123",
        "--home-assistant-url",
        HOME_URL,
        "--home-assistant-token-file",
        str(token_file),
    )
    setup(*arguments)
    before = snapshot(data_dir)

    for repeated in ((), arguments):
        code, report = setup(*repeated)
        assert code == 0
        assert set(statuses(report).values()) == {"unchanged", "skipped"}
        assert snapshot(data_dir) == before


def test_owner_customisations_survive(setup: Run, data_dir: Path) -> None:
    setup()
    path = data_dir / "settings.json"
    custom = {
        "version": 1,
        "comment": "kept",
        "settings": {"port": 8200, "tts_voice": "alba", "from_the_future": [1]},
    }
    path.write_text(json.dumps(custom), encoding="utf-8")
    store = Store(data_dir / "pebbo.sqlite3")
    store.add_person("Sara", "owner")
    store.close()

    code, report = setup("--set", "instance_name=Büro", "--set", "port=8200", "--unset", "tts_voice")

    assert code == 0 and statuses(report)["settings"] == "changed"
    changed = json.loads(path.read_text("utf-8"))
    assert changed == {
        "version": 1,
        "comment": "kept",
        "settings": {"port": 8200, "from_the_future": [1], "instance_name": "Büro"},
    }
    assert json.loads((data_dir / "settings.json.bak").read_text("utf-8")) == custom
    assert [person.name for person in Store(data_dir / "pebbo.sqlite3").people()] == ["Sara"]


def test_setup_waits_for_a_program_that_reads_the_settings(tmp_path: Path) -> None:
    """Windows replaces no file that another program has open, such as a virus scanner."""
    file = settings.load(tmp_path).changed({"port": "8300"})
    file.save()
    with ThreadPoolExecutor() as pool:
        with file.path.open(encoding="utf-8"):
            saved = pool.submit(file.changed({"port": "8301"}).save)
            time.sleep(0.5)
        saved.result(timeout=30)
    assert settings.load(tmp_path).values == {"port": "8301"}


@pytest.mark.parametrize("refusals", [2, None])
def test_a_settings_file_is_replaced_later_or_stays_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refusals: int | None
) -> None:
    """The same on every system: a refusal that passes, and one that does not."""
    monkeypatch.setattr("pebbo.files.WAITS", True)
    file = settings.load(tmp_path).changed({"port": "8300"})
    file.save()
    replace = os.replace
    refused: list[str] = []

    def busy(source: str, target: Path) -> None:
        if refusals is None or len(refused) < refusals:
            refused.append(source)
            raise PermissionError
        replace(source, target)

    monkeypatch.setattr(os, "replace", busy)
    if refusals is None:
        monkeypatch.setattr("pebbo.files.WAITS", False)
    changed = file.changed({"port": "8301"})
    with contextlib.nullcontext() if refusals else pytest.raises(PermissionError):
        changed.save()
    assert settings.load(tmp_path).values == {"port": "8301" if refusals else "8300"}
    assert sorted(path.name for path in tmp_path.iterdir()) == ["settings.json", "settings.json.bak"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_new_files_are_private(setup: Run, data_dir: Path) -> None:
    setup()

    assert data_dir.stat().st_mode & 0o077 == 0
    for name in ("settings.json", "pebbo.sqlite3"):
        assert (data_dir / name).stat().st_mode & 0o077 == 0


# Rejected input -----------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        "port=99999",
        "port",
        "nonsense=1",
        "data_dir=/elsewhere",
        "host=8.8.8.8",
        "timezone=Mars/Base",
        "quiet_hours=late",
        "latitude=47.3",
        "llm_base_url=https://8.8.8.8/v1",
        "llm_base_url=http://user:hunter2@127.0.0.1:11434/v1",
        "whisper_model=https://models.example/x",
        "web_dist=relative/path",
        "require_wake_phrase=maybe",
        "tts_pitch=nan",
    ],
)
def test_unusable_settings_are_refused_before_any_change(setup: Run, data_dir: Path, change: str) -> None:
    code, report = setup("--set", change)

    assert code == 2 and not report["ok"] and report["errors"]
    assert not data_dir.exists()
    # Errors get shared, so they never repeat the rejected value.
    assert "hunter2" not in json.dumps(report)


@pytest.mark.parametrize(
    "content",
    [
        "{",
        "[]",
        '{"settings": []}',
        '{"version": 2}',
        # A value that is not accepted stops setup unless this very setting is replaced or removed,
        # see the next test. Naming one setting never repairs another.
        '{"settings": {"timezone": "x"}}',
        '{"settings": {"port": "x", "timezone": "x"}}',
        '{"settings": {"port": []}}',
    ],
)
def test_a_damaged_settings_file_is_kept(setup: Run, data_dir: Path, content: str) -> None:
    data_dir.mkdir()
    (data_dir / "settings.json").write_text(content, encoding="utf-8")

    code, report = setup("--set", "port=8123")

    assert code == 2 and report["errors"]
    assert snapshot(data_dir) == {"settings.json": content.encode()}


def test_a_damaged_port_is_replaced_only_by_a_call_that_names_the_port(setup: Run, data_dir: Path) -> None:
    content = '{"settings": {"port": "x", "host": "127.0.0.1"}}'
    data_dir.mkdir()
    (data_dir / "settings.json").write_text(content, encoding="utf-8")

    # Neither a call without a change nor one for another setting touches the port.
    for others in ([], ["--set", "host=localhost"], ["--unset", "host"], ["--set", "timezone=Europe/Zurich"]):
        code, report = setup(*others)
        assert code == 2 and "port must be" in " ".join(report["errors"])
        assert snapshot(data_dir) == {"settings.json": content.encode()}

    code, report = setup("--set", "port=8123")

    assert code == 0 and statuses(report)["settings"] == "changed"
    assert settings.load(data_dir).values == {"port": "8123", "host": "127.0.0.1"}
    assert (data_dir / "settings.json.bak").read_bytes() == content.encode()


def test_data_directory_that_is_a_file(setup: Run, data_dir: Path) -> None:
    data_dir.write_text("occupied")

    assert setup()[0] == 2
    assert data_dir.read_text() == "occupied"


def test_text_errors_go_to_standard_error(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["setup", "--data-dir", str(data_dir), "--set", "port=x"]) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "pebbo setup: port must be a whole number from 1 to 65535.\n"


def test_unset_accepts_every_spelling_and_refuses_typos(setup: Run, data_dir: Path) -> None:
    setup("--set", "port=8123", "--set", "tts_voice=alba")
    path = data_dir / "settings.json"

    assert setup("--unset", "PEBBO_PORT", "--unset", " TTS_Voice ")[0] == 0
    assert json.loads(path.read_text("utf-8"))["settings"] == {}

    before = snapshot(data_dir)
    for arguments in (("--unset", "prot"), ("--set", "port=8123", "--unset", "Port")):
        code, report = setup(*arguments)
        assert code == 2 and report["errors"]
        assert snapshot(data_dir) == before


def test_an_unexpected_problem_has_no_traceback(setup: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args: Any) -> None:
        raise RuntimeError(f"detail {TOKEN}")

    monkeypatch.setattr("pebbo.setup.install.run_setup", fail)

    code, report = setup()

    assert code == 1 and report["errors"] == ["Unexpected problem (RuntimeError)."]


# Models -------------------------------------------------------------------


def test_the_report_names_every_download_host(data_dir: Path) -> None:
    from pebbo.runtime import MODEL_HOSTS, SPEAKER_MODEL_HOSTS

    options = SetupOptions(data_dir, download_models=True, dry_run=True)
    text = run_setup(options, {}).as_text()
    documentation = Path(__file__).parents[2] / "docs"

    for host in (*MODEL_HOSTS, *SPEAKER_MODEL_HOSTS):
        shown = f"*{host}" if host.startswith(".") else host
        assert shown in text
        for page in ("owner-agent.md", "running.md"):
            assert f"`{shown}`" in (documentation / page).read_text("utf-8")


def test_models_are_downloaded_only_on_request(data_dir: Path) -> None:
    downloads: list[Path] = []
    run_setup(SetupOptions(data_dir), {}, download=downloads.append)
    assert downloads == []

    report = run_setup(SetupOptions(data_dir, download_models=True), {}, download=downloads.append)

    assert downloads == [data_dir] and report.ok

    assert report.items[-1].status == "done"  # Not "changed": perhaps nothing was missing.


@pytest.mark.parametrize(
    "arguments",
    [
        ["setup", "--download"],
        ["setup", "--down"],
        ["setup", "--managed"],
        ["setup", "--dry"],
        ["setup", "--home-assistant-token", TOKEN],
        ["setup", f"--home-assistant-token={TOKEN}"],
        ["setup", TOKEN],
        ["setup", f"--json={TOKEN}"],
        ["doctor", "--js"],
        ["serve", "--data", TOKEN],
        ["download-models", "--data", TOKEN],
        [TOKEN],
    ],
)
def test_only_complete_options_are_accepted(
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
) -> None:
    def never(*_arguments: Any) -> None:
        raise AssertionError("nothing may run")

    for command in ("_setup", "_doctor", "_serve", "_download_models"):
        monkeypatch.setattr(f"pebbo.__main__.{command}", never)
    os.environ["PEBBO_DATA_DIR"] = str(data_dir)

    with pytest.raises(SystemExit) as stopped:
        main(arguments)

    captured = capsys.readouterr()
    assert stopped.value.code == 2 and "usage: pebbo" in captured.err
    assert TOKEN not in captured.out + captured.err
    if arguments[-1].startswith("--") and "=" not in arguments[-1]:
        assert f"unrecognized arguments {arguments[-1]}" in captured.err
    assert not data_dir.exists()


def test_a_failed_download_fails_setup_but_keeps_the_rest(data_dir: Path) -> None:
    def fail(_data_dir: Path) -> None:
        raise OSError(f"secret detail {TOKEN}")

    report = run_setup(SetupOptions(data_dir, download_models=True), {}, download=fail)

    assert not report.ok and report.items[-1].status == "failed"
    assert TOKEN not in report.as_json()
    assert (data_dir / "settings.json").exists()
    assert run_setup(SetupOptions(data_dir), {}).ok


# Existing Home Assistant --------------------------------------------------


def test_existing_home_assistant_is_connected(setup: Run, data_dir: Path, token_file: Path) -> None:
    code, report = setup("--home-assistant-url", HOME_URL, "--home-assistant-token-file", str(token_file))

    assert code == 0 and statuses(report)["home_assistant"] == "created"
    store = Store(data_dir / "pebbo.sqlite3")
    [server] = store.mcp_servers()
    assert (server.name, server.url, server.token) == ("Home Assistant", ASSIST_URL, TOKEN)
    assert server.permission == "household" and not server.allow_public
    assert is_home(store, server)
    store.close()
    assert TOKEN not in (data_dir / "settings.json").read_text("utf-8")


@pytest.mark.parametrize("as_json", [True, False])
def test_the_token_file_is_called_unneeded_only_after_storing_the_token(
    data_dir: Path,
    token_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    as_json: bool,
) -> None:
    hint = "no longer needed"

    def run(*extra: str) -> tuple[int, str]:
        arguments = ["--home-assistant-url", HOME_URL, "--home-assistant-token-file", str(token_file)]
        arguments += ["--json"] if as_json else []
        code = main(["setup", "--data-dir", str(data_dir), *arguments, *extra])
        output = capsys.readouterr()
        assert TOKEN not in output.out + output.err
        return code, output.out

    code, output = run("--dry-run")
    assert code == 0 and hint not in output and "in the local database" not in output

    def fail(*_args: Any, **_options: Any) -> None:
        raise OSError(f"disk full {TOKEN}")

    with monkeypatch.context() as broken:
        broken.setattr(Store, "add_mcp_server", fail)
        code, output = run()
    assert code == 1 and hint not in output and "in the local database" not in output

    for _repeated in range(2):  # Stored now, then found to be stored already.
        code, output = run()
        assert code == 0 and hint in output


def test_the_preview_looks_up_no_host_name(
    setup: Run, data_dir: Path, token_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lookups: list[Any] = []

    def lookup(host: Any, *_args: Any, **_options: Any) -> Any:
        lookups.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 8123))]

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    arguments = ("--home-assistant-url", "https://home.test:8123", "--home-assistant-token-file")

    code, report = setup(*arguments, str(token_file), "--dry-run")
    assert code == 0 and lookups == []
    assert any("does not look up" in note for note in report["notes"])

    code, report = setup(*arguments, str(token_file))
    assert code == 2 and lookups == ["home.test"]
    assert not data_dir.exists()


def test_an_entry_from_the_control_centre_keeps_its_choices(
    setup: Run, data_dir: Path, token_file: Path
) -> None:
    setup()
    store = Store(data_dir / "pebbo.sqlite3")
    store.add_mcp_server("Haus", ASSIST_URL, OTHER_TOKEN, "owner", enabled=False)
    store.close()

    code, report = setup("--home-assistant-url", HOME_URL, "--home-assistant-token-file", str(token_file))

    assert code == 0 and statuses(report)["home_assistant"] == "changed"
    [server] = Store(data_dir / "pebbo.sqlite3").mcp_servers()
    assert (server.name, server.permission, server.enabled) == ("Haus", "owner", False)
    assert server.token == TOKEN


def test_setup_names_an_entry_the_owner_had_not_named(setup: Run, data_dir: Path, token_file: Path) -> None:
    """An entry from before, or from the control centre without the switch, is named once."""
    setup()
    store = Store(data_dir / "pebbo.sqlite3")
    server = store.add_mcp_server("Haus", ASSIST_URL, TOKEN)
    assert not is_home(store, server)
    store.close()
    arguments = ("--home-assistant-url", HOME_URL, "--home-assistant-token-file", str(token_file))

    code, preview = setup("--dry-run", *arguments)
    assert code == 0 and statuses(preview)["home_assistant"] == "planned"
    store = Store(data_dir / "pebbo.sqlite3")
    assert not is_home(store, server)
    store.close()

    code, report = setup(*arguments)
    assert code == 0 and statuses(report)["home_assistant"] == "changed"
    store = Store(data_dir / "pebbo.sqlite3")
    assert is_home(store, server)
    store.close()
    assert statuses(setup(*arguments)[1])["home_assistant"] == "unchanged"


@pytest.mark.parametrize("locked", [False, True], ids=["readable", "without the key"])
@pytest.mark.parametrize("path", ["/b/api/mcp/assist", "/a/api/mcp/assist?home=b", "/a/api/mcp"])
def test_setup_takes_no_token_along_to_another_address_on_the_same_host(path: str, locked: bool) -> None:
    """Behind one proxy, another path can be another server. The key of a token can come back."""
    store = Store(":memory:")
    server = store.add_mcp_server("Home Assistant", "https://proxy.test/a/api/mcp/assist", TOKEN)
    entry = replace(server, token="", locked=True) if locked else server
    with pytest.raises(home.SetupError, match="needs its own"):
        home.connect([entry], f"https://proxy.test{path}", None)
    assert store.mcp_servers() == [server]


def test_setup_corrects_an_entry_stored_with_the_address_for_every_entity(setup: Run, data_dir: Path) -> None:
    """An earlier version accepted /api/mcp for the home's Home Assistant in the control centre."""
    setup()
    store = Store(data_dir / "pebbo.sqlite3")
    server = store.add_mcp_server("Home Assistant", f"{HOME_URL}/api/mcp", TOKEN, "owner")
    set_home(store, server, True)
    store.close()

    code, _report = setup("--home-assistant-url", f"{HOME_URL}/api/mcp/")
    assert code == 2
    store = Store(data_dir / "pebbo.sqlite3")
    assert store.mcp_servers() == [server] and is_home(store, server)
    store.close()

    # The same Home Assistant, so its token stays, and whoever runs setup names the new address.
    code, report = setup("--home-assistant-url", HOME_URL)
    assert code == 0 and statuses(report)["home_assistant"] == "changed"
    store = Store(data_dir / "pebbo.sqlite3")
    [moved] = store.mcp_servers()
    assert (moved.url, moved.token, moved.permission) == (ASSIST_URL, TOKEN, "owner")
    assert is_home(store, moved)
    store.close()


def test_a_stored_token_never_goes_to_another_host(setup: Run, data_dir: Path, token_file: Path) -> None:
    setup("--home-assistant-url", HOME_URL, "--home-assistant-token-file", str(token_file))

    code, _report = setup("--home-assistant-url", "https://127.0.0.2:8123")

    assert code == 2
    [server] = Store(data_dir / "pebbo.sqlite3").mcp_servers()
    assert server.url == ASSIST_URL


@pytest.mark.parametrize(
    ("url", "content"),
    [
        (HOME_URL, None),
        (HOME_URL, ""),
        (HOME_URL, "two tokens"),
        ("ftp://127.0.0.1", TOKEN),
        ("https://8.8.8.8:8123", TOKEN),
        (f"https://user:{TOKEN}@127.0.0.1:8123", TOKEN),
        (f"{HOME_URL}/api/mcp", TOKEN),
    ],
)
def test_unusable_home_assistant_input_changes_nothing(
    setup: Run, data_dir: Path, tmp_path: Path, url: str, content: str | None
) -> None:
    arguments = ["--home-assistant-url", url]
    if content is not None:
        path = tmp_path / "token"
        path.write_text(content)
        arguments += ["--home-assistant-token-file", str(path)]

    code, report = setup(*arguments)

    assert code == 2 and report["errors"]
    assert not data_dir.exists()


# Managed home stack -------------------------------------------------------


class FakeStack:
    """Stands in for the managed Home Assistant of a later version."""

    url = HOME_URL

    def __init__(self) -> None:
        self.installed = False
        self.broken = False

    def plan(self, data_dir: Path) -> list[str]:
        return [] if self.installed else ["Start a synthetic Home Assistant."]

    def install(self, data_dir: Path) -> HomeConnection:
        if self.broken:
            raise SetupError("The synthetic stack is not ready.")
        self.installed = True
        return HomeConnection(self.url, TOKEN)

    def check(self, data_dir: Path) -> list[Item]:
        return [Item("managed_home", "ok", "Running.")] if self.installed else []


def test_managed_home_is_refused_while_there_is_none(setup: Run, data_dir: Path) -> None:
    code, report = setup("--managed-home")

    assert code == 2 and "--home-assistant-url" in report["errors"][0]
    assert not data_dir.exists()


def test_managed_home_extension_point(data_dir: Path) -> None:
    stack = FakeStack()
    options = SetupOptions(data_dir, managed_home=True)

    preview = run_setup(SetupOptions(data_dir, managed_home=True, dry_run=True), {}, stack)
    assert not stack.installed and "synthetic Home Assistant" in preview.as_text()

    stack.broken = True
    assert not run_setup(options, {}, stack).ok
    stack.broken = False
    assert run_setup(options, {}, stack).ok
    [server] = home.saved_servers(data_dir / "pebbo.sqlite3")
    assert (server.url, server.token) == (ASSIST_URL, TOKEN)

    again = run_setup(options, {}, stack)
    assert {item.status for item in again.items} == {"unchanged", "skipped"}


def test_managed_home_does_not_replace_an_existing_one(data_dir: Path) -> None:
    run_setup(SetupOptions(data_dir), {})
    store = Store(data_dir / "pebbo.sqlite3")
    store.add_mcp_server("Home Assistant", "https://192.168.1.20:8123/api/mcp/assist", OTHER_TOKEN)
    store.close()
    stack = FakeStack()

    with pytest.raises(SetupError, match="already connected"):
        run_setup(SetupOptions(data_dir, managed_home=True), {}, stack)
    assert not stack.installed


# Use by serve -------------------------------------------------------------


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Runs ``pebbo serve`` without models: records what it would load and serve."""
    calls: dict[str, Any] = {}
    monkeypatch.setattr("pebbo.voice.models.preload", lambda *model: calls.update(speech=model))
    monkeypatch.setattr("pebbo.voice.ollama_setup.warm_up", lambda *model: calls.update(llm=model))
    monkeypatch.setattr("pebbo.serving.run", lambda app, **options: calls.update(app=app, **options))
    return calls


def test_serve_uses_the_setup(setup: Run, data_dir: Path, tmp_path: Path, served: dict[str, Any]) -> None:
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<title>Synthetic</title>")
    changes = {
        "port": "8123",
        "web_dist": str(web),
        "llm_base_url": "http://127.0.0.1:9",
        "llm_model": "synthetic-model",
        "whisper_device": "cpu",
        "whisper_cpu_model": "tiny",
        "timezone": "Europe/Berlin",
    }
    setup(*(argument for name, value in changes.items() for argument in ("--set", f"{name}={value}")))
    os.environ["PEBBO_TIMEZONE"] = "Europe/Vienna"

    assert main(["serve", "--data-dir", str(data_dir)]) == 0

    assert (served["host"], served["port"]) == ("127.0.0.1", 8123)
    assert served["llm"] == ("http://127.0.0.1:9/v1", "synthetic-model")
    assert served["speech"] == (("tiny", "cpu", "int8"), LANGUAGES["de"], "vera")
    assert os.environ["PEBBO_TIMEZONE"] == "Europe/Vienna"  # A set variable wins.
    client = TestClient(served["app"], base_url="http://127.0.0.1:8123", client=("127.0.0.1", 50000))
    assert "Synthetic" in client.get("/").text
    assert client.get("/health").json()["status"] == "ok"


def test_serve_points_to_the_doctor_when_models_are_missing(
    setup: Run,
    data_dir: Path,
    served: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def missing(*_model: Any) -> None:
        raise OSError(f"no file for {TOKEN}")

    setup("--set", "whisper_device=cpu")
    monkeypatch.setattr("pebbo.voice.models.preload", missing)

    assert main(["serve", "--data-dir", str(data_dir)]) == 1

    errors = capsys.readouterr().err
    assert "pebbo doctor" in errors and "Traceback" not in errors and TOKEN not in errors
    assert "app" not in served


def test_the_debug_log_of_a_failed_start_shows_no_credentials(
    data_dir: Path,
    served: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail(*_model: str) -> None:
        address = f"http://user:1/{TOKEN}@127.0.0.1:9/v1"
        raise OSError(f"no answer from {address}")

    monkeypatch.setattr("pebbo.voice.ollama_setup.warm_up", fail)
    os.environ["PEBBO_LOG_LEVEL"] = "debug"  # Any case works, as the doctor says.

    assert main(["serve", "--data-dir", str(data_dir)]) == 1

    errors = capsys.readouterr().err
    assert "Traceback" in errors and "no answer from http://<hidden>@127.0.0.1:9/v1" in errors
    assert TOKEN not in errors


def test_serve_refuses_a_damaged_settings_file(data_dir: Path, served: dict[str, Any]) -> None:
    data_dir.mkdir()
    (data_dir / "settings.json").write_text("{")

    assert main(["serve", "--data-dir", str(data_dir)]) == 2
    assert served == {}


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("PORT", "hunter2"),
        ("PORT", ""),
        ("TTS_PITCH", ""),
        ("WEB_DIST", "/hunter2/none"),
        ("LOG_LEVEL", "hunter2"),
        ("LANGUAGE", "hunter2"),
        ("LANGUAGE", "en-US"),
        ("LANGUAGE", ""),
        ("LLM_BASE_URL", "http://user:hunter2@127.0.0.1:9/v1"),
        ("LLM_BASE_URL", "http://user:1/hunter2@127.0.0.1:9/v1"),
    ],
)
def test_serve_refuses_unusable_variables(
    data_dir: Path, served: dict[str, Any], capsys: pytest.CaptureFixture[str], name: str, value: str
) -> None:
    os.environ[f"PEBBO_{name}"] = value

    assert main(["serve", "--data-dir", str(data_dir)]) == 2

    errors = capsys.readouterr().err
    assert name.lower() in errors.lower() and "hunter2" not in errors
    assert served == {}


def test_serve_with_a_damaged_database(
    data_dir: Path, served: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir.mkdir()
    (data_dir / "pebbo.sqlite3").write_bytes(b"damaged " * 200)

    assert main(["serve", "--data-dir", str(data_dir)]) == 1
    assert "pebbo doctor" in capsys.readouterr().err
    assert served == {}


# Settings and reports -----------------------------------------------------


def test_every_documented_setting_is_known() -> None:
    documented = (Path(__file__).parents[2] / "docs" / "running.md").read_text("utf-8")
    for setting in settings.SETTINGS.values():
        assert f"`{setting.variable}`" in documented, setting.variable


def test_private_values_and_the_home_directory_are_hidden(data_dir: Path) -> None:
    options = SetupOptions(data_dir, changes={"latitude": "12.345", "longitude": "54.321"}, dry_run=True)
    assert "12.345" not in run_setup(options, {}).as_json()
    assert redact(f"{Path.home() / 'Pebbo'} http://u:p@h/") == f"~{os.sep}Pebbo http://<hidden>@h/"
    assert redact("http://u:p/a@b@h/ and http://h/") == "http://<hidden>@h/ and http://h/"


def test_paths_in_commands_work_after_redaction(monkeypatch: pytest.MonkeyPatch) -> None:
    inside = Path.home() / "my pebbo" / "pebbo.sqlite3"
    monkeypatch.setattr(sys, "platform", "win32")
    assert redact(shell_path(inside)) == f'"~{os.sep}my pebbo{os.sep}pebbo.sqlite3"'
    monkeypatch.setattr(sys, "platform", "linux")
    # In a POSIX shell a quoted ~ stays a plain character, so it is outside the quotes.
    assert redact(shell_path(inside)) == "~/'my pebbo/pebbo.sqlite3'"
