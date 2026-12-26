"""``pebbo setup``: prepare an instance so ``pebbo serve`` can run it.

Everything is decided and checked before the first change, so a mistake in one argument leaves
the instance untouched. Setup only adds or updates: it never deletes data, and running it again
without arguments changes nothing. It contacts no host. Only ``--download-models`` and a managed
home stack may do that, and only when the owner asks for them.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from pebbo import restored, settings, vault
from pebbo.runtime import describe_hosts
from pebbo.setup import home
from pebbo.setup.home import HomeStack, SetupError
from pebbo.setup.report import Item, Report, command
from pebbo.store import Store

DATABASE = "pebbo.sqlite3"
# In these states setup saves a change of the settings, see _settings_step. An unreadable database
# always stops it. After a change that was cut off, it undoes that change first and then saves the
# settings of an instance that is held back, but not of another one. Nobody can tell in advance.
CHANGEABLE: tuple[restored.Standing, ...] = ("free", "held")


def once_changeable(advice: str, standing: restored.Standing) -> str:
    """Advice that names a change of the settings, with what has to come first in this state."""
    return advice if standing in CHANGEABLE else f"Once the database can be read: {advice}"


def replace_unusable(
    error: settings.SettingsError,
    data_dir: Path | None = None,
    standing: restored.Standing = "free",
    otherwise: str = "",
    asked: Mapping[str, settings.Action] | None = None,
    preview: bool = False,
) -> str:
    """How the owner corrects settings Pebbo cannot use: with setup, if it can do that, or ``otherwise``.

    The values themselves are not repeated. The commands name every setting that has to be in the same
    call and what a refused call ``asked`` for, so each of them works as it is. Without ``data_dir`` the
    settings are those of a backup. After a refused ``preview`` they only show a preview as well.
    """
    if not error.unusable:
        return error.instead or otherwise
    asked = asked or {}
    put = settings.correction(error.unusable, asked, "set")
    remove = settings.correction(error.unusable, asked, "unset")

    def line(call: Mapping[str, settings.Action]) -> str:
        options = (f"--set {name}=VALUE" if call[name] == "set" else f"--unset {name}" for name in call)
        words = " ".join(["setup", *options, *(["--dry-run"] if preview else [])])
        return f"pebbo {words} --data-dir DIRECTORY" if data_dir is None else command(words, data_dir)

    stored = list(put.values()).count("set")
    if put == remove:  # The call named everything, and something else was wrong with it.
        advice = f"Use {line(put)} instead."
    else:
        removed = ", ".join(name for name in remove if remove[name] != put[name])
        # The last word keeps the full stop away from the command, so it can be copied as it is.
        way_out = f"or remove {removed} with {line(remove)} instead."
        advice = f"Store {'a value' if stored == 1 else 'values'} Pebbo accepts with {line(put)} {way_out}"
    if stored:
        each = "VALUE with your value" if stored == 1 else "each VALUE with your value for that setting"
        advice += f" Replace {each}."
    if data_dir is None:
        advice += " DIRECTORY is the restored directory."
    return once_changeable(f"{advice} Or: {otherwise}" if otherwise else advice, standing)


def after_refusal(
    error: settings.SettingsError,
    data_dir: Path,
    changes: Iterable[str] = (),
    unset: Iterable[str] = (),
    preview: bool = False,
) -> str:
    """What to do after a command stopped at ``error``. The rest is what the call asked for.

    ``error`` leaves out what the refused call would have corrected, and nothing of that was stored. So
    the advice comes from the file as it still is: following it never leads to another refusal.
    """
    unusable = list(error.unusable)
    try:
        settings.load(data_dir)
    except settings.SettingsError as found:
        if not found.unusable:
            return found.instead or by_hand(data_dir)
        unusable += found.unusable
    whole = settings.SettingsError(error.problems, unusable)
    standing = restored.standing(data_dir / DATABASE)
    asked = settings.asked_for(changes, unset)
    return replace_unusable(whole, data_dir, standing, asked=asked, preview=preview)


def by_hand(data_dir: Path) -> str:
    return f"Correct {data_dir / settings.FILE_NAME}. An earlier version may be in the .bak file."


def prepare(data_dir: Path) -> str:
    """The advice to run setup where something is missing, after what setup would refuse to go on with."""
    call = command("setup", data_dir)
    try:
        settings.load(data_dir)
    except settings.SettingsError as error:
        return f"{replace_unusable(error, data_dir, otherwise=by_hand(data_dir))} Then run {call}"
    return call


@dataclass(frozen=True)
class SetupOptions:
    data_dir: Path
    changes: Mapping[str, str] = field(default_factory=dict)
    unset: tuple[str, ...] = ()
    home_assistant_url: str | None = None
    token_file: Path | None = None
    managed_home: bool = False
    download_models: bool = False
    dry_run: bool = False


@dataclass(frozen=True)
class _Step:
    id: str
    status: str
    message: str
    run: Callable[[], None] | None = None
    # Said only once the step is done, because owners act on it.
    notes: tuple[str, ...] = ()


def download_models(data_dir: Path) -> None:
    """Fetch the models in a process of its own, the only one whose guard lets model hosts through."""
    result = subprocess.run(  # noqa: S603 - fixed arguments
        [sys.executable, "-m", "pebbo", "download-models", "--data-dir", str(data_dir)],
        stdout=sys.stderr.fileno(),  # Standard output belongs to the report.
        check=False,
    )
    if result.returncode != 0:
        raise SetupError("The model download failed, see the messages above. Setup can be repeated safely.")


def run_setup(
    options: SetupOptions,
    environ: Mapping[str, str],
    stack: HomeStack | None = None,
    download: Callable[[Path], None] = download_models,
) -> Report:
    """Plan and, unless it is a dry run, apply the setup.

    Raises:
        SettingsError: The settings file or a requested change is not usable. Nothing changed.
        SetupError: Another argument is not usable. Nothing changed.
    """
    data_dir = options.data_dir
    report = Report("setup", data_dir, dry_run=options.dry_run)
    if restored.is_work_directory(data_dir):
        raise SetupError("This directory is for an unfinished restore. Choose a new directory.")
    if data_dir.exists() and not data_dir.is_dir():
        raise SetupError("The data directory path is a file.")
    # For a new instance commit to exclusive creation before checking the database. If a restore
    # wins the directory name later, setup stops at mkdir and never writes into the new arrival.
    directory = _directory_step(data_dir)
    standing = restored.standing(data_dir / DATABASE)
    if standing != "free" and (options.home_assistant_url or options.managed_home or options.download_models):
        raise SetupError(f"{restored.why_not(standing)} Until then setup only changes its settings.")
    # A stored value an earlier version accepted may be replaced or removed here, and only here,
    # and only the one this call names. Every other stored value still has to be usable.
    stored = settings.load(data_dir, replacing=[*options.changes, *options.unset])
    target = stored.changed(options.changes, options.unset)
    steps = [
        directory,
        _settings_step(stored, target, standing),
        _database_step(data_dir / DATABASE),
        *_home_steps(options, stack, report),
        _models_step(options, download),
    ]
    _apply(steps, report)
    report.notes += _credential_notes(data_dir)
    for name in settings.overrides(target.values, environ):
        report.notes.append(f"{name} is set in the environment and wins over the settings file.")
    if options.dry_run:
        report.next.append("Run the same command without --dry-run to apply it.")
    elif (standing := restored.standing(data_dir / DATABASE)) != "free":
        following = {"held": "backup review", "interrupted": "serve", "unreadable": "doctor"}
        report.next.append(command(following[standing], data_dir))
    else:
        report.next.append(command("doctor", data_dir))
        if report.ok:
            report.next.append(command("serve", data_dir))
    return report


def _apply(steps: list[_Step], report: Report) -> None:
    for step in steps:
        if step.run is None:
            if report.ok and not report.dry_run:
                report.notes += step.notes
            report.items.append(Item(step.id, step.status, step.message))
        elif report.dry_run:
            report.items.append(Item(step.id, "planned", step.message))
        elif not report.ok:
            report.items.append(Item(step.id, "skipped", "Not run because an earlier step failed."))
        else:
            try:
                step.run()
            except (SetupError, vault.VaultError) as error:
                report.items.append(Item(step.id, "failed", str(error)))
            except Exception as error:
                # Other messages may quote paths, addresses or data, so only name the kind.
                reason = getattr(error, "strerror", None) or type(error).__name__
                report.items.append(Item(step.id, "failed", f"This step failed: {reason}."))
            else:
                report.items.append(Item(step.id, step.status, step.message))
                report.notes += step.notes


def _credential_notes(data_dir: Path) -> list[str]:
    """Point to credentials an earlier version stored without encryption. Setup never converts them."""
    try:
        unencrypted = vault.inspect(data_dir / DATABASE).plain
    except sqlite3.Error:
        return []
    if not unencrypted:
        return []
    return [f"Stored credentials are not encrypted yet. Run: {command('secrets migrate', data_dir)}"]


def _directory_step(data_dir: Path) -> _Step:
    if data_dir.exists():
        return _Step("data_dir", "unchanged", f"Keep the data directory {data_dir}.")
    return _Step(
        "data_dir",
        "created",
        f"Create the data directory {data_dir}.",
        lambda: data_dir.mkdir(mode=0o700, parents=True),
    )


def _settings_step(
    stored: settings.SettingsFile, target: settings.SettingsFile, standing: restored.Standing
) -> _Step:
    def save() -> None:
        # Release holds this same write lock from its first read through its commit. Never queue a
        # change made against a held instance for application after the owner has released it.
        if standing == "free":
            target.save()
            return
        database = target.path.with_name(DATABASE)
        try:
            uri = f"{database.absolute().as_uri()}?mode=rw"
            with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                found = restored.found_in(db)
                if found is None or found.state != "review":
                    raise SetupError("The restore is unfinished or has been released. Run 'pebbo doctor'.")
                target.save()
        except sqlite3.Error:
            raise SetupError(
                "Cannot change settings during release or while the database is unavailable. "
                "Run 'pebbo doctor' first."
            ) from None

    names = [name for name in settings.SETTINGS if stored.values.get(name) != target.values.get(name)]
    # Also what Pebbo does not know, and a value it no longer accepts and therefore never read.
    left = target.document.get("settings", {})
    names += [name for name in stored.document.get("settings", {}) if name not in left and name not in names]
    if stored.exists and not names:
        return _Step("settings", "unchanged", f"Keep {settings.FILE_NAME}.")
    details = ", ".join(_describe(name, target.values) for name in names) or "defaults only"
    if stored.exists:
        message = f"Change {details}. The previous file stays as {settings.FILE_NAME}.bak."
        # Pebbo never read these values, and the copy is the only place that still has them.
        before = stored.document.get("settings", {})
        dropped = [name for name in names if name in before and name not in stored.values]
        dropped = [name for name in dropped if name in settings.SETTINGS]
        notes = (
            f"{settings.FILE_NAME}.bak still holds the earlier value of {', '.join(dropped)}, which Pebbo "
            "no longer accepts and does not read. Pebbo does not delete it. Delete that file yourself once "
            "you no longer need the value, for example if it contains a password.",
        )
        return _Step("settings", "changed", message, save, notes if dropped else ())
    return _Step("settings", "created", f"Create {settings.FILE_NAME}: {details}.", save)


def _describe(name: str, values: Mapping[str, str]) -> str:
    if name not in values:
        return f"{name} removed"
    return f"{name}=<hidden>" if settings.SETTINGS[name].private else f"{name}={values[name]}"


def _database_step(database: Path) -> _Step:
    if database.exists():
        return _Step("database", "unchanged", "Keep the database with its people and memories.")

    def create() -> None:
        Store(database).close()
        os.chmod(database, 0o600)

    return _Step("database", "created", "Create an empty local database.", create)


def _home_steps(options: SetupOptions, stack: HomeStack | None, report: Report) -> list[_Step]:
    if options.token_file is not None and options.home_assistant_url is None:
        raise SetupError("--home-assistant-token-file needs --home-assistant-url.")
    if options.managed_home and options.home_assistant_url is not None:
        raise SetupError("Choose either --managed-home or --home-assistant-url.")
    if not options.managed_home and options.home_assistant_url is None:
        return []
    database = options.data_dir / DATABASE
    try:
        servers = home.saved_servers(database)
    except sqlite3.Error:
        raise SetupError("The database cannot be read. Run pebbo doctor.") from None
    if options.managed_home:
        return _managed_steps(options, stack, report)
    url = home.assist_url(options.home_assistant_url or "")
    if options.dry_run:
        if not home.is_ip_address(url):
            report.notes.append("The preview does not look up the Home Assistant host name.")
    else:
        home.check_local(url)
    token = home.read_token(options.token_file) if options.token_file is not None else None
    notes = []
    if token:
        report.secrets.append(token)
        notes.append("The access token is in the local database. The token file is no longer needed.")
    status, message, change = home.connect(servers, url, token, home.saved_homes(database))
    if change is None:
        return [_Step("home_assistant", status, message, notes=tuple(notes))]
    notes.append("Restart Pebbo if it is running, so it connects again.")
    return [_Step("home_assistant", status, message, _in_store(database, change), tuple(notes))]


def _managed_steps(options: SetupOptions, stack: HomeStack | None, report: Report) -> list[_Step]:
    if stack is None:
        raise SetupError(
            "This version cannot install Home Assistant yet: Pebbo's own is in preparation. Connect an "
            "existing one with --home-assistant-url. / Pebbos eigenes Home Assistant ist in Vorbereitung. "
            "Verbinde ein vorhandenes mit --home-assistant-url."
        )
    database = options.data_dir / DATABASE
    url = home.assist_url(stack.url)
    home.check_encrypted(url)  # Before anything is installed that could not be connected.
    entry = home.existing_entry(home.saved_servers(database), url)
    if entry is not None and entry.url.rstrip("/") != url:
        raise SetupError(
            "Another Home Assistant is already connected. Remove it in the control centre before "
            "installing a managed one."
        )
    plan = stack.plan(options.data_dir)

    def install() -> None:
        connection = stack.install(options.data_dir)
        report.secrets.append(connection.token)
        if home.assist_url(connection.url) != url:
            raise SetupError("The managed home stack answered with an unexpected address.")
        home.check_local(url)
        _status, _message, change = home.connect(
            home.saved_servers(database), url, connection.token, home.saved_homes(database)
        )
        if change is not None:
            _in_store(database, change)()

    if not plan and entry is not None:
        return [_Step("managed_home", "unchanged", "Keep the managed Home Assistant.")]
    message = " ".join([*plan, f"Connect the managed Home Assistant at {url}."])
    return [_Step("managed_home", "changed" if entry else "created", message, install)]


def _in_store(database: Path, change: Callable[[Store], None]) -> Callable[[], None]:
    def run() -> None:
        store = Store(database)
        try:
            change(store)
        finally:
            store.close()

    return run


def _models_step(options: SetupOptions, download: Callable[[Path], None]) -> _Step:
    if not options.download_models:
        return _Step("models", "skipped", "Nothing is downloaded without --download-models.")
    return _Step(
        "models",
        "done",  # Only what is missing is fetched, and the download does not say whether that was anything.
        f"Download missing speech and speaker models. Hosts: {describe_hosts()}. Then create Pebbo's "
        "model in the Ollama on this computer, unless it exists or another computer runs it.",
        lambda: download(options.data_dir),
    )
