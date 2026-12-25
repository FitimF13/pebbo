"""The instance's settings file, ``settings.json`` in its data directory.

``pebbo setup`` writes it and every ``pebbo`` command reads it. A setting ``port`` stands for
the environment variable ``PEBBO_PORT``; a variable that is set wins over the file. The file
never holds credentials: access tokens live in the instance database.

Error messages name the setting and what it must look like, never the rejected value, because
owners share them when they ask for help.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import tempfile
import time
from collections.abc import Callable, Collection, Iterable, Mapping, MutableMapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pebbo import speech_sources
from pebbo.languages import LANGUAGES
from pebbo.netguard import is_home_address, is_local_address

FILE_NAME = "settings.json"
VERSION = 1
# How long a change waits for a program that has the settings file open.
REPLACE_SECONDS = 5.0


class SettingsError(ValueError):
    """The settings cannot be used. ``problems`` are safe to show and to share.

    ``unusable`` names the stored settings whose value is not accepted, by an earlier version's
    rules perhaps, or lacks its other half. ``pebbo setup`` can replace or remove exactly those.
    It is empty if something else is wrong with the file as well: setup then refuses every change.
    ``instead`` is what to do if the file is not wrong at all, so that nobody corrects it.
    """

    def __init__(self, problems: Iterable[str], unusable: Iterable[str] = (), instead: str = "") -> None:
        self.problems = list(problems)
        self.unusable = list(unusable)
        self.instead = instead
        super().__init__(" ".join(self.problems))


def local_url(value: str) -> str:
    """An http(s) address without credentials. As an IP address it must be one at home."""
    if "@" in value or "?" in value or "#" in value:  # Also when a password breaks the address.
        raise ValueError("must not contain a user name, password, query or fragment")
    try:
        parts = urlsplit(value)
        host, _port = parts.hostname or "", parts.port
    except ValueError:
        raise ValueError("must be a valid http:// or https:// address") from None
    if parts.scheme not in ("http", "https") or not host or re.search(r"\s", value):
        raise ValueError("must be a valid http:// or https:// address")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass  # A host name. Whoever sends a request there checks what it resolves to.
    else:
        if not is_home_address(host):
            raise ValueError("must be an address on this computer or the home network")
    return value.rstrip("/")


def _llm_url(value: str) -> str:
    url = local_url(value)
    return url if urlsplit(url).path else f"{url}/v1"


def _host(value: str) -> str:
    if value != "localhost" and not is_local_address(value.strip("[]")):
        raise ValueError("must be localhost, 0.0.0.0 or a local IP address of this computer")
    return value


def _number(low: float, high: float, *, whole: bool = False) -> Callable[[str], str]:
    def check(value: str) -> str:
        message = f"must be a {'whole ' if whole else ''}number from {low:g} to {high:g}"
        try:
            number = int(value) if whole else float(value)
        except ValueError:
            raise ValueError(message) from None
        if not low <= number <= high:
            raise ValueError(message)
        return value.strip()

    return check


def _one_of(*allowed: str) -> Callable[[str], str]:
    def check(value: str) -> str:
        for option in allowed:
            if value.lower() == option.lower():
                return option
        raise ValueError(f"must be one of {', '.join(allowed)}")

    return check


def _switch(value: str) -> str:
    states = {"1": "1", "true": "1", "0": "0", "false": "0"}
    if value.lower() not in states:
        raise ValueError("must be 1 or 0")
    return states[value.lower()]


def _name(value: str) -> str:
    if not 1 <= len(value.strip()) <= 40 or not value.isprintable():
        raise ValueError("must have 1 to 40 printable characters")
    return value.strip()


def _model(value: str) -> str:
    # An address here would make a library fetch it. Models come from the local cache only.
    if not value.strip() or "://" in value or not value.isprintable():
        raise ValueError("must be the name or local path of a model, not an address")
    return value.strip()


def _whisper(value: str) -> str:
    # Whether a folder is there is looked up later, and never for a path to another computer.
    if not value.strip() or not value.isprintable() or speech_sources.unusable_whisper(value):
        raise ValueError(
            "must be the name of a Whisper model, a folder on this computer or "
            f"{speech_sources.REPOSITORY_FORM}, not a network path or another address"
        )
    return value.strip()


def _voice(value: str) -> str:
    if not value.strip() or not value.isprintable() or speech_sources.unusable_voice(value):
        raise ValueError(
            "must be a voice of Pocket TTS or a file on this computer, not a network path or an address"
        )
    return value.strip()


def _directory(value: str) -> str:
    if not Path(value).is_absolute():
        raise ValueError("must be an absolute path")
    return value


def _timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (KeyError, OSError, ValueError):  # ZoneInfoNotFoundError is a KeyError.
        raise ValueError("must be a time zone such as Europe/Zurich") from None
    return value


def _hours(value: str) -> str:
    time = r"([01]?\d|2[0-3]):[0-5]\d"
    if not re.fullmatch(f"{time}-{time}", value):
        raise ValueError("must look like 22:00-07:00")
    return value


@dataclass(frozen=True)
class Setting:
    """A setting owners can store. ``check`` returns the normalised value or raises ``ValueError``."""

    name: str
    check: Callable[[str], str]
    private: bool = False
    # Whether an empty variable means "not set" to the code that reads it.
    empty: bool = False

    @property
    def variable(self) -> str:
        return f"PEBBO_{self.name.upper()}"


SETTINGS = {
    setting.name: setting
    for setting in (
        Setting("host", _host),
        Setting("port", _number(1, 65535, whole=True)),
        Setting("app_address", local_url, empty=True),
        Setting("public_url", local_url, empty=True),
        Setting("web_dist", _directory, empty=True),
        Setting("instance_name", _name),
        Setting("timezone", _timezone),
        Setting("quiet_hours", _hours, empty=True),
        Setting("presence_away_minutes", _number(1, 1440)),
        Setting("latitude", _number(-90, 90), private=True, empty=True),
        Setting("longitude", _number(-180, 180), private=True, empty=True),
        Setting("llm_base_url", _llm_url),
        Setting("llm_model", _model),
        Setting("llm_base_model", _model),
        Setting("decision_model", _model, empty=True),
        Setting("language", _one_of(*LANGUAGES)),
        Setting("whisper_model", _whisper),
        Setting("whisper_cpu_model", _whisper),
        Setting("whisper_device", _one_of("auto", "cuda", "cpu")),
        Setting("whisper_compute_type", _model),
        Setting("tts_voice", _voice),
        Setting("tts_pitch", _number(0.5, 2)),
        Setting("conversation_timeout", _number(1, 600)),
        Setting("require_wake_phrase", _switch),
        Setting("speak_first_clause", _switch),
        Setting("keep_gpu_awake", _switch),
        Setting("log_level", _one_of("TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL")),
    )
}


# The only settings that are valid together or not at all. Every other one is checked by itself.
PAIR = ("latitude", "longitude")


Action = Literal["set", "unset"]


def asked_for(changes: Iterable[str], unset: Iterable[str]) -> dict[str, Action]:
    """What the ``--set`` and ``--unset`` arguments of a call do to the settings Pebbo knows."""
    asked: dict[str, Action] = {_normalised(name): "unset" for name in unset}
    asked |= {_normalised(pair.partition("=")[0]): "set" for pair in changes}
    return {name: action for name, action in asked.items() if name in SETTINGS}


def correction(unusable: Collection[str], asked: Mapping[str, Action], action: Action) -> dict[str, Action]:
    """The whole call that corrects ``unusable`` with ``action`` and still does what was ``asked``.

    It names both halves of the pair or none. Storing both always leaves a pair and removing both
    leaves none, while naming one can leave half a pair.
    """
    call = {**dict.fromkeys(unusable, action), **asked}
    if halves := [asked[name] for name in PAIR if name in asked]:
        agreed = len(halves) == len(PAIR) and len(set(halves)) == 1
        wanted: Action = "set" if "set" in halves else "unset"
        call |= dict.fromkeys(PAIR, wanted if agreed or not set(PAIR) & set(unusable) else action)
    elif set(PAIR) & set(unusable):
        call |= dict.fromkeys(PAIR, action)
    return {name: call[name] for name in SETTINGS if name in call}


def _normalised(name: str) -> str:
    """Accept a setting by its own name and by its variable, in any case."""
    return name.strip().lower().removeprefix("pebbo_")


def parse_changes(pairs: Iterable[str]) -> dict[str, str]:
    """Read ``name=value`` arguments."""
    changes: dict[str, str] = {}
    problems: list[str] = []
    for pair in pairs:
        name, separator, value = pair.partition("=")
        name = _normalised(name)
        if not separator:
            problems.append("A setting must look like name=value.")
        elif name == "data_dir":
            problems.append("data_dir cannot be stored. Use --data-dir or PEBBO_DATA_DIR.")
        elif name not in SETTINGS:
            problems.append(f"Unknown setting. Known settings: {', '.join(SETTINGS)}.")
        else:
            try:
                changes[name] = SETTINGS[name].check(value.strip())
            except ValueError as error:
                problems.append(f"{name} {error}.")
    if problems:
        raise SettingsError(problems)
    return changes


@dataclass(frozen=True)
class SettingsFile:
    """The settings as stored. ``document`` keeps everything, also entries Pebbo does not know."""

    path: Path
    exists: bool = False
    document: dict[str, Any] = field(default_factory=dict)
    values: dict[str, str] = field(default_factory=dict)
    unknown: list[str] = field(default_factory=list)

    def changed(self, changes: Mapping[str, str], unset: Iterable[str] = ()) -> SettingsFile:
        """This file with some settings changed or removed. Everything else stays as it is."""
        stored = dict(self.document.get("settings", {}))
        for given in unset:
            # An entry Pebbo does not know can be removed by its exact name.
            name = given if given in stored else _normalised(given)
            if name not in stored and name not in SETTINGS:
                known = ", ".join(SETTINGS)
                raise SettingsError([f"Unknown setting to remove. Known settings: {known}."])
            if name in changes:
                raise SettingsError([f"{name} cannot be set and removed at the same time."])
            stored.pop(name, None)
        # Keep the owner's own notation of a value that does not change.
        stored.update({name: value for name, value in changes.items() if self.values.get(name) != value})
        return _parsed(self.path, {**self.document, "version": VERSION, "settings": stored}, self.exists)

    def save(self) -> None:
        """Write the file in one step. The previous version stays as ``settings.json.bak``."""
        if self.path.exists():
            shutil.copy2(self.path, self.path.with_name(f"{FILE_NAME}.bak"))
        # mkstemp makes the file readable for its owner only.
        handle, temporary = tempfile.mkstemp(prefix=".settings-", dir=self.path.parent)
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
                file.write(json.dumps(self.document, indent=2, ensure_ascii=False) + "\n")
            _replace(temporary, self.path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise


def _replace(source: str, target: Path) -> None:
    """Windows replaces no file that another program, such as a virus scanner, has open.

    That mostly lasts for a moment. One that is still refused at the end raises.
    """
    until = time.monotonic() + REPLACE_SECONDS
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if time.monotonic() >= until:
                raise
        time.sleep(0.1)


def load(data_dir: Path, replacing: Iterable[str] = ()) -> SettingsFile:
    """Read and check the settings file. A missing file is an empty one.

    ``replacing`` names settings the caller is about to replace or remove. A stored text or
    number of theirs that is not accepted does not stop the file from being read: it is left out
    of ``values``, so nothing uses it, and stays in ``document`` until the change is made. The
    same goes for a latitude or longitude that is stored without the other one. Whatever the
    change results in is checked completely, in :meth:`SettingsFile.changed`.
    """
    path = data_dir / FILE_NAME
    try:
        content = path.read_bytes()
    except FileNotFoundError:
        return SettingsFile(path)
    except OSError as error:
        raise unreadable(path, error) from None
    return parse(path, content, replacing)


def unreadable(path: Path, error: OSError) -> SettingsError:
    problem = f"{FILE_NAME} cannot be read ({type(error).__name__})."
    return SettingsError([problem], instead=f"Let your user read {path}.")


def parse(path: Path, content: bytes, replacing: Iterable[str] = ()) -> SettingsFile:
    """Check the content of a settings file that is, or will be, at ``path``."""
    try:
        # utf-8-sig: Windows editors may add a byte order mark.
        document = json.loads(content.decode("utf-8-sig"))
    except json.JSONDecodeError as error:
        raise SettingsError([f"{FILE_NAME} is not valid JSON (line {error.lineno})."]) from None
    except UnicodeDecodeError:
        raise SettingsError([f"{FILE_NAME} is not UTF-8 text."]) from None
    return _parsed(
        path, document, True, {name for given in replacing for name in (given, _normalised(given))}
    )


def _parsed(path: Path, document: Any, exists: bool, replacing: Collection[str] = ()) -> SettingsFile:
    stored = document.get("settings", {}) if isinstance(document, dict) else None
    if not isinstance(stored, dict):
        raise SettingsError([f"{FILE_NAME} must be a JSON object with an object named settings."])
    version = document.get("version", VERSION)
    if not isinstance(version, int):
        raise SettingsError([f"The version in {FILE_NAME} must be a whole number."])
    if version > VERSION:
        update = "Update Pebbo first."
        raise SettingsError([f"{FILE_NAME} was written by a newer Pebbo. {update}"], instead=update)
    values: dict[str, str] = {}
    problems: list[str] = []
    unusable: list[str] = []
    by_hand = False
    for name, setting in SETTINGS.items():
        if name not in stored:
            continue
        raw = stored[name]
        if not isinstance(raw, str | int | float):
            # No version stored this, so the file was changed by hand and is corrected by hand.
            problems.append(f"{name} must be a text or a number.")
            by_hand = True
            continue
        try:
            values[name] = setting.check(str(raw))
        except ValueError as error:
            if name not in replacing:
                problems.append(f"{name} {error}.")
                unusable.append(name)
    # Whether both are stored, not whether both are accepted: an unusable half has its own problem
    # above. While the owner replaces or removes one of them, only the result has to be a pair.
    if sum(name in stored for name in PAIR) == 1 and not any(name in replacing for name in PAIR):
        problems.append(f"{' and '.join(PAIR)} must be set together.")
        # The half that is there cannot be used alone. Setup completes or removes it like the others,
        # unless it was written by hand as something no version stored.
        unusable += [name for name in PAIR if name in values and name not in unusable]
    if problems:
        raise SettingsError(problems, () if by_hand else unusable)
    return SettingsFile(path, exists, document, values, [name for name in stored if name not in SETTINGS])


def apply(values: Mapping[str, str], environ: MutableMapping[str, str]) -> None:
    """Make stored settings visible to the code that reads ``PEBBO_*``. Set variables win."""
    for name, value in values.items():
        environ.setdefault(SETTINGS[name].variable, value)


def overrides(values: Mapping[str, str], environ: Mapping[str, str]) -> list[str]:
    """Variables in the environment that replace a different stored value."""
    return [
        SETTINGS[name].variable
        for name, value in values.items()
        if environ.get(SETTINGS[name].variable, value) != value
    ]


def invalid_variables(environ: Mapping[str, str]) -> dict[str, str]:
    """``PEBBO_*`` variables with an unusable value, with what they must look like."""
    problems: dict[str, str] = {}
    for setting in SETTINGS.values():
        value = environ.get(setting.variable)
        if value is None or (setting.empty and not value) or setting.name == "web_dist":
            continue  # As a variable, web_dist may be a relative path.
        try:
            setting.check(value)
        except ValueError as error:
            problems[setting.variable] = f"{setting.variable} {error}."
    return problems
