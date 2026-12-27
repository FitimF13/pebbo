"""``pebbo doctor``: find out why an instance does not run, and what to do about it.

The doctor changes nothing. It contacts only what this instance already uses: Pebbo itself and
Ollama at their configured addresses, and the MCP servers the owner added. A server with an
allowed public address is reported but not contacted, and neither is a compute device whose
stored address Pebbo no longer accepts. In a restored instance that the owner has not released yet
it contacts nothing, because its addresses are not reviewed. The same goes for a database that
cannot be read, because it can be the one of such an instance.

It never checks a default in place of what was configured. While the settings file or a ``PEBBO_*``
variable is not usable, the doctor cannot tell which addresses, models and files this instance
uses. It then reports that, contacts and probes nothing and calls nothing fine that it did not
look at. That is stricter than ``pebbo serve`` and ``download-models``, which check only a few
variables before they start (``_check_configuration`` in :mod:`pebbo.__main__`). What becomes of
another variable after that is not something the doctor can tell.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from importlib import metadata
from pathlib import Path
from urllib.parse import urlsplit

from pebbo import netguard, restored, settings, speech_sources, vault
from pebbo.access import REFUSAL
from pebbo.config import ServerConfig, VoiceConfig
from pebbo.languages import DEFAULT
from pebbo.local_http import SHORT_ANSWER, NotLocalError, request
from pebbo.models_router import has_model, listed_models
from pebbo.setup import credentials, home, models, speech
from pebbo.setup.home import HomeStack
from pebbo.setup.install import (
    CHANGEABLE,
    DATABASE,
    by_hand,
    once_changeable,
    prepare,
    replace_unusable,
)
from pebbo.setup.report import Item, Report, command, shell_path
from pebbo.store import McpServer

# Ministral 3 8B and Whisper large-v3-turbo together need a card sold as 8 GB (decision 33).
GPU_MEMORY_MIB = 7500
_TIMEOUT = 3.0
# A check runs for a released instance whose whole configuration can be read. Only the two groups
# below also run otherwise, so a new check stays away from an instance that is held back, and from
# defaults nobody configured, until someone puts it into a group. A test names every check.
#
# These read the instance's own files, contact nothing and report on no value of the configuration.
_OWN_FILES = ("settings", "data_dir", "database", "credentials")
# These only say what the configuration means and how to change it. They look at no path, advise
# nothing a held instance refuses, and need settings that can be used, because a default is not the
# owner's choice. While the database cannot be read, setup may refuse a change, so they do not run.
_FROM_CONFIGURATION = ("language",)


def run_doctor(
    data_dir: Path,
    environ: Mapping[str, str],
    invalid: Sequence[str] = (),
    stack: HomeStack | None = None,
) -> Report:
    """Check the instance. ``environ`` already contains the stored settings.

    Args:
        data_dir: The instance's data directory.
        environ: The environment the configuration was read from.
        invalid: Problems with ``PEBBO_*`` variables that the caller found and set aside.
        stack: The managed home stack, if this version has one.
    """
    report = Report("doctor", data_dir)
    if restored.is_work_directory(data_dir):
        message = "This is the temporary directory of an unfinished restore."
        fix = "Keep it private. If the command stopped, restore again into a new directory."
        report.items.append(Item("restore", "error", message, fix))
        return report
    # Restore can only publish at a missing name. Check the database only in a directory that
    # already exists, and never look again under a missing name, even for optional checks.
    if not data_dir.exists():
        fix = command("setup", data_dir)
        report.items += [
            Item("data_dir", "error", f"{data_dir} does not exist.", fix),
            Item("database", "error", "There is no database yet.", fix),
        ]
        return report
    database = data_dir / DATABASE
    standing = restored.standing(database)
    settled = not invalid and _readable(data_dir)
    if standing != "free":
        report.items.append(_not_free(standing, database, data_dir))
    for name, check in _checks(data_dir, environ, invalid, stack, report):
        if not _runs(name, standing, settled):
            # Held back, a download and the control centre are refused, and paths and addresses were
            # written for the earlier computer. Without usable settings, the defaults are not what
            # this instance was set up with: checking them would ask addresses nobody configured and
            # report on a port, a language and a model Pebbo may not use.
            continue
        try:
            report.items += check()
        except Exception as error:
            # The message could quote data, so only name the kind of error.
            report.items.append(Item(name, "error", f"This check failed: {type(error).__name__}."))
    if standing == "free" and not settled:
        message = (
            "Models, services, the port and the web app were not checked and nothing was contacted: "
            "the settings or variables above decide which addresses and files this instance uses."
        )
        fix = f"Correct what is reported above, then repeat {command('doctor', data_dir)}"
        report.items.append(Item("not_checked", "error", message, fix))
    if report.ok:
        report.next.append(command("serve", data_dir))
    return report


def _runs(name: str, standing: restored.Standing, settled: bool) -> bool:
    """Whether this check may run for an instance in this state."""
    if name in _OWN_FILES:
        return True
    if name in _FROM_CONFIGURATION:
        return settled and standing in CHANGEABLE
    return standing == "free" and settled


def _checks(
    data_dir: Path,
    environ: Mapping[str, str],
    invalid: Sequence[str],
    stack: HomeStack | None,
    report: Report,
) -> list[tuple[str, Callable[[], list[Item]]]]:
    """Every check of the doctor, in the order of the report. None of them has run yet."""
    voice, server = VoiceConfig(), ServerConfig()
    database = data_dir / DATABASE
    checks: list[tuple[str, Callable[[], list[Item]]]] = [
        ("settings", lambda: _settings(data_dir, environ, invalid)),
        ("data_dir", lambda: _data_dir(data_dir)),
        ("database", lambda: _database(database, data_dir)),
        ("credentials", lambda: credentials.check(database, data_dir)),
        ("language", lambda: _language(voice, data_dir)),
        ("graphics_card", lambda: _graphics_card(voice, data_dir)),
        ("speech_models", lambda: _speech_models(voice, data_dir)),
        ("speaker_model", lambda: _speaker_model(voice, data_dir)),
        ("language_model", lambda: _language_model(voice, database, data_dir)),
        ("compute_devices", lambda: _compute_devices(database)),
        ("port", lambda: _port(server, data_dir)),
        ("web_app", lambda: _web_app(server)),
        ("home_assistant", lambda: _servers(database, report)),
    ]
    if stack is not None:
        checks.append(("managed_home", lambda: stack.check(data_dir)))
    return checks


def _not_free(standing: restored.Standing, database: Path, data_dir: Path) -> Item:
    """Why models, services, the port and the web app are not checked, and what to do first."""
    later = "Models, services and the web app are checked after that."
    if standing == "held":
        message = "This instance was restored from a backup and is held back until you release it."
        return Item("restore", "error", f"{message} {later}", command("backup review", data_dir))
    unknown = "so nobody can tell whether this instance was restored from a backup and is still held back."
    if standing == "interrupted":
        message = f"An earlier change to the database was cut off, {unknown} {later}"
        fix = (
            f"{command('serve', data_dir)} undoes the unfinished change first, and does not start an "
            f"instance that is held back. Until then keep {database.name} and {database.name}-journal "
            "together."
        )
        return Item("restore", "error", message, fix)
    message = f"The database cannot be read, {unknown} {later}"
    fix = f"Follow the fix for the database in this report, then repeat {command('doctor', data_dir)}"
    return Item("restore", "error", message, fix)


def _readable(data_dir: Path) -> bool:
    """Whether every stored setting can be used, so that the configuration is the instance's own."""
    try:
        settings.load(data_dir)
    except settings.SettingsError:
        return False
    return True


def _settings(data_dir: Path, environ: Mapping[str, str], invalid: Sequence[str]) -> list[Item]:
    items = [
        Item("environment", "error", problem, "Correct or remove this environment variable.")
        for problem in invalid
    ]
    standing = restored.standing(data_dir / DATABASE)
    try:
        stored = settings.load(data_dir)
    except settings.SettingsError as error:
        fix = replace_unusable(error, data_dir, standing, by_hand(data_dir))
        return [*items, *(Item("settings", "error", problem, fix) for problem in error.problems)]
    if not stored.exists:
        fix = once_changeable(command("setup", data_dir), standing)
        return [*items, Item("settings", "warning", "Pebbo is not set up here. Defaults apply.", fix)]
    if stored.unknown:
        message = f"Ignored unknown settings: {', '.join(stored.unknown)}."
        items.append(Item("settings", "warning", message, "Check the spelling or update Pebbo."))
    else:
        items.append(Item("settings", "ok", f"{settings.FILE_NAME} is valid."))
    if names := settings.overrides(stored.values, environ):
        message = f"The environment replaces stored settings: {', '.join(names)}."
        items.append(Item("environment", "warning", message, "Unset them to use the settings file."))
    return items


def _data_dir(data_dir: Path) -> list[Item]:
    if not data_dir.is_dir() or not os.access(data_dir, os.R_OK | os.W_OK | os.X_OK):
        fix = "Give your user write access or choose another directory with --data-dir."
        return [Item("data_dir", "error", f"{data_dir} is not a writable directory.", fix)]
    return [Item("data_dir", "ok", f"{data_dir} is writable.")]


def _database(database: Path, data_dir: Path) -> list[Item]:
    if not database.exists():
        return [Item("database", "error", "There is no database yet.", prepare(data_dir))]
    try:
        with closing(home.read_only(database)) as connection:
            healthy = connection.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            owner = (
                home.has_table(connection, "people")
                and connection.execute("SELECT 1 FROM people WHERE role = 'owner'").fetchone()
            )
    except sqlite3.OperationalError as error:
        if vault.was_interrupted(error):  # Not damaged: starting Pebbo is all it needs.
            return [Item("database", "warning", *credentials.interrupted(database))]
        fix = "Close other programs that use the database and check its file permissions."
        return [Item("database", "error", "The database cannot be opened.", fix)]
    except sqlite3.DatabaseError:
        healthy, owner = False, None
    if not healthy:
        fix = (
            "Restore an encrypted backup into a new directory with uv run pebbo backup restore, see "
            "docs/backup.md. To use a copy of the database instead, "
            f"{credentials.going_back(database)} Keep the damaged files."
        )
        return [Item("database", "error", "The database is damaged.", fix)]
    items = [Item("database", "ok", "The database is healthy.")]
    if sys.platform != "win32" and database.stat().st_mode & 0o077:
        fix = f"chmod 600 {shell_path(database)}"
        items.append(Item("database_access", "warning", "Other users can access the database.", fix))
    if owner:
        items.append(Item("owner", "ok", "This Pebbo has an owner."))
    else:
        fix = "Start Pebbo and enter your first name in the control centre."
        if restored.standing(database) != "free":  # The start is refused until then.
            fix = f"Once this instance is released: {fix}"
        items.append(Item("owner", "warning", "This Pebbo has no owner yet.", fix))
    return items


def _language(voice: VoiceConfig, data_dir: Path) -> list[Item]:
    language = voice.speech_language
    if language.code == DEFAULT:
        return [Item("language", "ok", f"Pebbo listens and speaks in {language.name}.")]
    message = f"Pebbo listens and speaks in {language.name}, which was not tested with real models yet."
    fix = f"If conversations go wrong, go back with {command(f'setup --set language={DEFAULT}', data_dir)}"
    return [Item("language", "warning", message, fix)]


def _graphics_card(voice: VoiceConfig, data_dir: Path) -> list[Item]:
    from pebbo.hardware import has_cuda

    if voice.whisper_device == "cpu":
        return [Item("graphics_card", "skipped", "Speech recognition is set to the CPU.")]
    name, memory = _nvidia_card()
    usable = has_cuda()
    if voice.whisper_device == "cuda" and not usable:
        fix = f"Update the NVIDIA driver or run {command('setup --set whisper_device=auto', data_dir)}"
        message = "Speech recognition is set to an NVIDIA graphics card, but none is usable."
        return [Item("graphics_card", "error", message, fix)]
    if not name and not usable:
        fix = "See the hardware section of docs/owner-agent.md. A second computer can run the language model."
        message = "No NVIDIA graphics card found. Pebbo uses a small speech model on the CPU."
        return [Item("graphics_card", "warning", message, fix)]
    if not usable:
        message = f"{name} is not usable, so Pebbo uses a small speech model on the CPU."
        return [Item("graphics_card", "warning", message, "Update the NVIDIA driver.")]
    if sys.platform != "darwin" and not _installed("nvidia-cublas-cu12", "nvidia-cudnn-cu12"):
        message = f"{name or 'The graphics card'} is there, but its libraries are not installed."
        return [Item("graphics_card", "error", message, "uv sync --extra gpu")]
    if memory and memory < GPU_MEMORY_MIB:
        fix = "Use a smaller language model or run it on a second computer, see docs/compute.md."
        return [Item("graphics_card", "warning", f"{name} has only {memory} MiB of memory.", fix)]
    details = f"{name} with {memory} MiB" if name else "An NVIDIA graphics card"
    return [Item("graphics_card", "ok", f"{details} is ready.")]


def _nvidia_card() -> tuple[str, int]:
    """Name and memory in MiB of the first card, from the driver's own tool."""
    tool = shutil.which("nvidia-smi")
    if tool is None:
        return "", 0
    try:
        output = subprocess.run(  # noqa: S603 - fixed arguments
            [tool, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout
        name, _, memory = output.splitlines()[0].rpartition(",")
        return name.strip(), int(memory)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return "", 0


def _installed(*packages: str) -> bool:
    try:
        for package in packages:
            metadata.version(package)
    except metadata.PackageNotFoundError:
        return False
    return True


def _speech_models(voice: VoiceConfig, data_dir: Path) -> list[Item]:
    from pebbo.hardware import speech_model

    whisper = speech_model(
        voice.whisper_model, voice.whisper_device, voice.whisper_compute_type, voice.whisper_cpu_model
    )
    language, chosen = voice.speech_language, voice.tts_voice
    if problem := speech.mismatch(language, whisper, chosen):
        message, setting = problem
        return [Item("speech_models", "error", message, command(f"setup --set {setting}", data_dir))]
    source = speech.whisper_source(whisper[0])
    files, own_folder = speech.missing_whisper_files(whisper[0]), source.kind == "folder"
    if files and own_folder:
        message = f"The folder of the Whisper model is incomplete. Missing: {', '.join(files)}."
        other = command(f"setup --set {speech.multilingual_setting(whisper)}", data_dir)
        return [Item("speech_models", "error", message, f"Add what is missing, or run {other}")]
    missing = []
    if files:
        part = "" if files == [speech.WHOLE_MODEL] else f" (incomplete, without {', '.join(files)})"
        missing.append(f"Whisper {whisper[0]}{part}")
    if not speech.tts_model_downloaded(language, chosen):
        missing.append(f"the {language.name} Pocket TTS model")
    if not speech.voice_downloaded(language, chosen):
        missing.append(f"the voice {chosen} for {language.name}")
    if missing:
        message = f"Not downloaded yet: {', '.join(missing)}."
        return [Item("speech_models", "error", message, _download(voice, data_dir))]
    message = f"The {language.name} speech models are on this computer."
    if chosen.endswith(".safetensors"):
        message += f" Whether the voice file was made for {language.name} cannot be checked."
    if own_folder:
        message += f" Whether your own Whisper model understands {language.name} shows when Pebbo starts."
    if source.kind == "unclear":
        message += (
            " The Whisper model is written as owner/name, so Pebbo uses its copy on this computer and "
            f"never asks for a newer one. To allow that, write {speech_sources.REPOSITORY_FORM}."
        )
    return [Item("speech_models", "ok", message)]


def _before_download(voice: VoiceConfig, data_dir: Path) -> str:
    """What has to happen before the download can work, as the start of a fix. Mostly nothing.

    The download refuses a Whisper model written as owner/name, also one that is complete on this
    computer. Advice to download would then lead nowhere, so the way out of that comes first.
    """
    from pebbo.hardware import speech_model

    whisper = speech_model(
        voice.whisper_model, voice.whisper_device, voice.whisper_compute_type, voice.whisper_cpu_model
    )
    if speech.whisper_source(whisper[0]).kind != "unclear":
        return ""
    usual = speech.multilingual_setting(whisper)
    named = command(f"setup --set {usual.partition('=')[0]}={speech_sources.REPOSITORY_FORM}", data_dir)
    return (
        "The download refuses a Whisper model written as owner/name. First name its repository with "
        f"{named} or take the usual model with {command(f'setup --set {usual}', data_dir)}. Then: "
    )


def _download(voice: VoiceConfig, data_dir: Path) -> str:
    return _before_download(voice, data_dir) + command("setup --download-models", data_dir)


def _speaker_model(voice: VoiceConfig, data_dir: Path) -> list[Item]:
    from pebbo.people.speaker import MODEL_FILE

    if (data_dir / "models" / MODEL_FILE).is_file():
        return [Item("speaker_model", "ok", "The speaker recognition model is on this computer.")]
    message = "Without the speaker recognition model, everyone is a guest."
    return [Item("speaker_model", "warning", message, _download(voice, data_dir))]


def _model_state(base_url: str, model: str) -> tuple[str, set[str]]:
    """``ok``, ``no_model``, ``not_local`` or ``unreachable``, and the installed models."""
    try:
        installed = listed_models(base_url, _TIMEOUT)
    except NotLocalError:
        return "not_local", set()
    except (OSError, ValueError):
        return "unreachable", set()
    return ("ok" if has_model(installed, model) else "no_model"), installed


def _language_model(voice: VoiceConfig, database: Path, data_dir: Path) -> list[Item]:
    where, model, base = models.address(voice.llm_base_url), voice.llm_model, voice.llm_base_model
    state, installed = _model_state(voice.llm_base_url, model)
    if state == "ok":
        return [Item("language_model", "ok", f"{model} is available at {where}.")]
    here = models.on_this_computer(voice.llm_base_url)
    if state == "not_local":
        message = "The language model address is not on the home network."
        fix = command("setup --set llm_base_url=http://127.0.0.1:11434/v1", data_dir)
    elif state == "no_model":
        message = f"Ollama at {where} answers but does not have {model}."
        create = command("setup --download-models", data_dir)
        if not here:
            fix = f"Create {model} on that computer or choose one it has, see docs/compute.md."
        elif has_model(installed, base):
            fix = _download(voice, data_dir)
        else:
            fix = f"{_before_download(voice, data_dir)}ollama pull {base}, then {create}"
    else:
        message = f"No Ollama answers at {where}."
        fix = (
            "Install Ollama from https://ollama.com or start it, then run doctor again."
            if here
            else "Start Ollama on that computer and let it answer on the home network, see docs/compute.md."
        )
    others = models.compute_devices(database)
    if any(_model_state(url, name)[0] == "ok" for url, name in others):
        return [Item("language_model", "warning", f"{message} Another compute device answers.", fix)]
    return [Item("language_model", "error", message, fix)]


def _compute_devices(database: Path) -> list[Item]:
    """Stored compute devices Pebbo does not use until the owner entered their address again."""
    message = "The stored address of this compute device is no longer accepted, so Pebbo does not use it."
    fix = (
        "Open the control centre on this computer, section Rechner (Computers), and enter the "
        "address again or remove the entry, see docs/compute.md."
    )
    # The owner chose the name, so the report uses the number.
    return [
        Item(f"compute_device_{number}", "warning", message, fix)
        for number in models.waiting_devices(database)
    ]


# Under these hosts a core answers the control centre and the PC app, which have no sign-in and
# so are only for this computer (pebbo.access). The second entry is where a browser opens them.
_OPENS_AT = {
    "127.0.0.1": "127.0.0.1",
    "localhost": "localhost",
    "::1": "[::1]",
    "0.0.0.0": "127.0.0.1",  # noqa: S104 - comparing, not binding
    "::": "[::1]",
}


def _port(server: ServerConfig, data_dir: Path) -> list[Item]:
    """Whether the core can listen or is running, and whether its control centre can be opened.

    These are two findings. A core that listens only on one address of the home network runs and
    serves bodies and phones, but nobody can open the control centre or the PC app.
    """
    host = server.host.strip("[]")
    opens_at = _OPENS_AT.get(host)
    reach = "from the home network" if host not in ("127.0.0.1", "localhost", "::1") else "on this computer"
    problem = _bind_problem(host, server.port)
    if problem == errno.EADDRNOTAVAIL:
        fix = command("setup --set host=127.0.0.1", data_dir)
        return [Item("port", "error", "The host setting is not an address of this computer.", fix)]
    if problem is None:
        port = Item("port", "ok", f"Port {server.port} is free. Pebbo will answer {reach}.")
        return [port, _control_centre(opens_at, server.port, data_dir)]
    # Only the configured address is asked: the one a browser opens, or the chosen network address.
    target = opens_at or (f"[{host}]" if ":" in host else host)
    try:
        url = f"http://{target}:{server.port}/health"
        found = _answer(*request(url, timeout=_TIMEOUT, limit=SHORT_ANSWER))
    except (OSError, ValueError):
        found = None
    if found is None:
        fix = f"Stop the other program or run {command('setup --set port=8101', data_dir)}"
        message = f"Another program uses port {server.port}, or the system reserves it."
        return [Item("port", "error", message, fix)]
    port = Item("port", "ok", f"Pebbo is running on port {server.port}.")
    return [port, _control_centre(opens_at, server.port, data_dir, refused=found == "refused")]


def _control_centre(opens_at: str | None, port: int, data_dir: Path, *, refused: bool = False) -> Item:
    """Where the control centre and the PC app open, or why they cannot and what to do."""
    if opens_at is not None and not refused:
        message = (
            f"The control centre and the PC app are opened at http://{opens_at}:{port}, on this computer."
        )
        return Item("control_centre", "ok", message)
    if opens_at is not None:
        # The core runs where a browser would open it and still refuses this computer.
        message = "Pebbo refuses requests from this computer, so the control centre cannot be opened."
        fix = "Run Pebbo without a proxy or port forwarding in front of it, see docs/running.md."
        return Item("control_centre", "error", message, fix)
    message = (
        "Pebbo listens only on the address in the host setting. The control centre and the PC app "
        "have no sign-in and answer only at 127.0.0.1 or localhost on this computer, so they cannot "
        "be opened."
    )
    fix = (
        f"{command('setup --set host=127.0.0.1', data_dir)} and restart Pebbo, then open "
        f"http://127.0.0.1:{port}. If phones, bodies or another instance must reach Pebbo, use "
        "host=0.0.0.0 instead, see docs/running.md."
    )
    return Item("control_centre", "error", message, fix)


def _answer(status: int, answer: bytes) -> str | None:
    """What a Pebbo core said to a request for ``/health``: ``open``, ``refused``, or nothing if
    the answer is not a core's."""
    if status == 403:
        # A core that listens on a network address sees doctor's request come from that address
        # and refuses it, like every request to the control centre from the home network.
        return "refused" if answer == REFUSAL else None
    health = json.loads(answer) if status == 200 else None
    if isinstance(health, dict) and health.get("status") == "ok" and "version" in health:
        return "open"
    return None


def _bind_problem(host: str, port: int) -> int | None:
    """Why Pebbo could not listen there, as an errno. Nothing listens, so no firewall asks."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        if sys.platform == "win32":
            # Without this, Windows lets two programs share a port on different addresses.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            # A port that Pebbo itself just left counts as free, as it does for the real server.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError as error:
            unavailable = {errno.EADDRNOTAVAIL, getattr(errno, "WSAEADDRNOTAVAIL", errno.EADDRNOTAVAIL)}
            return errno.EADDRNOTAVAIL if error.errno in unavailable else errno.EADDRINUSE
    return None


def _web_app(server: ServerConfig) -> list[Item]:
    if server.web_dist and (Path(server.web_dist) / "index.html").is_file():
        return [Item("web_app", "ok", "The PC app and control centre are built.")]
    if server.web_dist:
        return [Item("web_app", "error", "web_dist has no index.html.", "Correct or remove web_dist.")]
    fix = "In the repository root: pnpm install, then pnpm --filter @pebbo/web build"
    return [Item("web_app", "warning", "The PC app and control centre are not built.", fix)]


def _servers(database: Path, report: Report) -> list[Item]:
    try:
        servers = home.saved_servers(database)
    except sqlite3.Error:
        return [Item("home_assistant", "skipped", "The database cannot be read.")]
    if not servers:
        return [Item("home_assistant", "skipped", "No smart home is connected. This is optional.")]
    report.secrets += [server.token for server in servers]
    try:
        homes = home.saved_homes(database)
    except sqlite3.Error:
        return [Item("home_assistant", "skipped", "The database cannot be read.")]
    from pebbo.tools.mcp import only_while

    items = []
    for server in servers:

        def stored(server: McpServer = server) -> bool:
            return server in home.saved_servers(database)

        with only_while(stored):  # The owner may change an entry while doctor waits for another one.
            items.append(asyncio.run(_server(server, homes.get(server.id, ""))))
    return items


async def _server(server: McpServer, word: str = "") -> Item:
    """Check one integration. ``word`` is what the approvals book holds for it, if anything."""
    from pebbo.tools import mcp

    # The owner chose the name, so the report uses the number the core logs as well.
    name = f"integration_{server.id}"
    if not server.enabled:
        return Item(name, "skipped", "This integration is switched off.")
    if mcp.hidden_part(server.url):
        return Item(
            name,
            "error",
            "This integration is blocked: its stored address has a part before the @ or after ? or # that "
            "can be a key. Pebbo sends nothing there and does not show that part.",
            "In the control centre, enter its https:// address without that part and a new key as the "
            "access token, then delete the old key on the server. See docs/smart-home.md.",
        )
    if mcp.refused_word(word, server):
        # The core does not connect to it either, so doctor does not.
        return Item(
            name,
            "error",
            f"This integration is or was named as the home's Home Assistant but uses "
            f"{mcp.EVERY_ENTITY_PATH}, which reaches every entity. Pebbo does not connect to it.",
            f"In the control centre, change its address to end in {mcp.ASSIST_PATH}, the devices "
            "exposed to Assist, and name it as the home's Home Assistant again.",
        )
    if not mcp.clear_address(server.url):
        # The core does not connect to it either, and nothing is looked up for it.
        return Item(
            name,
            "error",
            "This integration's address can be read as more than one server. Pebbo does not connect to it.",
            f"In the control centre, write it as {mcp.CLEAR_FORM}.",
        )
    where = models.address(server.url)
    if mcp.blocked(server):
        # Nothing is asked either: without the token the answer would say little.
        return Item(
            name,
            "error",
            f"{where} is blocked: Pebbo sends no credentials over http://, on no way and to no server.",
            "Set up HTTPS on that server, enter its https:// address with a new access token in the "
            "control centre, then delete the old token on the server. See docs/smart-home.md.",
        )
    if server.allow_public and urlsplit(server.url).scheme == "https":
        return Item(name, "skipped", "Its public address is allowed, so doctor does not contact it.")
    names = [mcp.home_name(server) or ""]
    netguard.allow_names(names)  # The servers are checked one after the other.
    try:
        async with asyncio.timeout(mcp.LIST_TIMEOUT), mcp.open_session(server) as client:
            tools = (await client.list_tools()).tools  # The first page is enough.
    except Exception as error:
        if mcp.changed_meanwhile(error):
            return Item(name, "skipped", "This integration changed while doctor ran. Run doctor again.")
        message, fix = {
            mcp.TOKEN_REFUSED: (
                f"{where} refused the access token.",
                "Create a new long-lived token and store it, see docs/smart-home.md.",
            ),
            mcp.UNTRUSTED: (
                f"{where} does not prove with its certificate that it is the server at this address. "
                "The access token was not sent.",
                "Use the name the certificate is made for, renew it, or let this computer trust the "
                "authority that issued it, see docs/smart-home.md.",
            ),
            mcp.REDIRECTED: (
                f"{where} redirects to another address, which Pebbo does not follow.",
                "Enter the address at which it answers directly.",
            ),
            mcp.PUBLIC_CLEARTEXT: (
                "This integration's address is public, and Pebbo reaches those over https:// only.",
                "Use its https:// or its local address.",
            ),
            mcp.NOT_LOCAL: (
                "This integration's address is not on the home network.",
                "Use its local address.",
            ),
            mcp.NOT_FOUND: ("This integration's host name cannot be found.", "Use its IP address."),
            mcp.BAD_URL: ("This integration's address is not valid.", "Correct it in the control centre."),
            mcp.TOKEN_LOCKED: (
                "This integration's stored access token cannot be read.",
                "See the credentials check in this report.",
            ),
        }.get(
            mcp.describe(error),
            (
                f"{where} does not answer as an MCP server.",
                "Start Home Assistant and add its Model Context Protocol Server integration.",
            ),
        )
        return Item(name, "error", message, fix)
    finally:
        netguard.revoke_names(names)
    if not tools:
        fix = "Expose devices to Assist in Home Assistant, see docs/smart-home.md."
        return Item(name, "warning", f"{where} is connected but offers no tools.", fix)
    return Item(name, "ok", f"{where} is connected and offers {len(tools)} tools.")
