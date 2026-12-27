"""Command line entry point: ``pebbo setup``, ``doctor``, ``secrets``, ``backup``, ``serve`` and
``download-models``.

Exit codes: 0 when everything worked, 1 when a check or step failed, 2 when the arguments or the
settings are not usable and nothing was done. The doctor reports unusable settings as a failed check.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import sqlite3
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

if TYPE_CHECKING:
    from pebbo.config import VoiceConfig


def _serve() -> int:
    from pebbo.runtime import prepare_environment

    prepare_environment(offline=True)

    from pebbo import netguard, vault

    netguard.install()

    from loguru import logger

    import pebbo.voice.quiet_onnx  # noqa: F401 - before anything that loads Pipecat, see there
    from pebbo import serving
    from pebbo.access import SERVER_OPTIONS
    from pebbo.app import create_app
    from pebbo.config import ServerConfig, VoiceConfig
    from pebbo.languages import DEFAULT
    from pebbo.logs import configure_logging
    from pebbo.models_router import ComputeDevice, ModelRouter
    from pebbo.people.speaker import MODEL_FILE, SpeakerRecognizer
    from pebbo.reminders import ReminderScheduler
    from pebbo.restored import NotReleased
    from pebbo.setup.report import redact
    from pebbo.store import Store, default_data_dir
    from pebbo.voice import actions, assistant, models
    from pebbo.voice.models import UnusableSpeechModelError, preload
    from pebbo.voice.ollama_setup import warm_up
    from pebbo.voice.pipeline import VoiceServices

    # One sink for every log. It never adds the values of variables to a traceback, such as
    # addresses and tokens, and reduces attached errors to their type and place (pebbo.logs).
    configure_logging(os.environ.get("PEBBO_LOG_LEVEL", "INFO"), sys.stderr)

    voice_config, server_config = VoiceConfig(), ServerConfig()
    data_dir = default_data_dir()
    try:
        store = Store(data_dir / "pebbo.sqlite3")
    except NotReleased as error:
        logger.error("{}", error)
        return 1
    except (OSError, sqlite3.Error) as error:
        logger.error("Pebbo cannot open its database ({}). Run 'pebbo doctor'.", type(error).__name__)
        return 1
    with contextlib.suppress(sqlite3.Error):
        protection = vault.inspect(data_dir / "pebbo.sqlite3")
        if not protection.usable:
            logger.error("Stored credentials cannot be read, so what needs them is off. Run 'pebbo doctor'.")
        elif protection.plain:
            logger.warning("Stored credentials are not encrypted yet. Run 'pebbo secrets migrate'.")
    speaker_model = data_dir / "models" / MODEL_FILE
    recognizer = SpeakerRecognizer(store, speaker_model) if speaker_model.exists() else None
    if recognizer is None:
        logger.warning("Voice recognition is off: run 'pebbo download-models' to get the speaker model.")
    default = ComputeDevice(0, "Dieser Rechner", voice_config.llm_base_url, voice_config.llm_model, 0)
    router = ModelRouter(store, default)
    router.refresh()
    services = VoiceServices(voice_config, store, ReminderScheduler(store), recognizer, router=router)
    logger.info("Data is stored in {}", data_dir)
    language = voice_config.speech_language
    if language.code != DEFAULT:
        logger.warning("Pebbo speaks {}, which was not tested with real models yet.", language.name)
    logger.info("Loading speech models and the language model")
    try:
        preload(services.speech, language, voice_config.tts_voice)
        device = router.current()
        warm_up(device.base_url, device.model)
    except UnusableSpeechModelError as error:
        logger.error("{}", error)
        store.close()
        return 1
    except Exception as error:
        logger.debug("Loading the models failed\n{}", redact(traceback.format_exc()))
        logger.error("Pebbo cannot load its models ({}). Run 'pebbo doctor'.", type(error).__name__)
        store.close()
        return 1
    logger.info("Warming up, so the first answer is as fast as the next")
    try:
        models.warm_up(services.speech, language, voice_config.tts_voice)
        # The same model decides and answers on another compute device (see run_conversation).
        decider = (voice_config.decision_model if device.id == 0 else "") or device.model
        actions.warm_up(device.base_url, decider, services.registry.schemas(language.code), language.code)
        assistant.warm_up(device.base_url, device.model, language.code)
    except Exception as error:  # Pebbo still works, only its first answers are slow.
        logger.warning("Could not warm up: {}", type(error).__name__)
    logger.info("Pebbo is ready on http://{}:{}", server_config.host, server_config.port)
    serving.run(
        create_app(services, server_config.web_dist),
        host=server_config.host,
        port=server_config.port,
        **SERVER_OPTIONS,
    )
    return 0


def _download_models() -> int:
    from pebbo.runtime import MODEL_HOSTS, SPEAKER_MODEL_HOSTS, download, prepare_environment

    prepare_environment(offline=False)

    from pebbo import netguard

    netguard.install(MODEL_HOSTS)

    from pebbo.config import VoiceConfig
    from pebbo.people.speaker import MODEL_FILE, MODEL_URL
    from pebbo.setup.home import SetupError
    from pebbo.setup.models import prepare_language_model
    from pebbo.setup.report import redact
    from pebbo.store import default_data_dir

    config, data_dir = VoiceConfig(), default_data_dir()
    _check_speech_choice(config)

    from pebbo.voice.models import UnusableSpeechModelError

    try:
        _download_speech_models(config)
        target = data_dir / "models" / MODEL_FILE
        if not target.exists():
            print("Downloading the speaker recognition model (CAM++, Apache-2.0) from GitHub ...")
            netguard.allow(SPEAKER_MODEL_HOSTS)
            download(MODEL_URL, target)
    except UnusableSpeechModelError as error:
        print(error)
        return 1
    except Exception as error:
        # The message could quote paths or addresses, so only name the kind of error.
        print(
            f"A model download failed ({type(error).__name__}). Check the internet connection, the", end=" "
        )
        print("free disk space and the model names, then repeat this command.")
        return 1
    try:
        print(redact(prepare_language_model(config, data_dir / "pebbo.sqlite3")))
    except SetupError as error:
        print(redact(str(error)))
        return 1
    print("Done. Pebbo now loads these models offline.")
    return 0


def _speech(config: VoiceConfig) -> tuple[str, str, str]:
    from pebbo.hardware import speech_model

    return speech_model(
        config.whisper_model, config.whisper_device, config.whisper_compute_type, config.whisper_cpu_model
    )


def _check_speech_choice(config: VoiceConfig) -> None:
    """Refuse a model or voice that does not fit the language before anything is downloaded."""
    from pebbo.setup.home import SetupError
    from pebbo.setup.speech import mismatch

    if problem := mismatch(config.speech_language, _speech(config), config.tts_voice, download=True):
        message, setting = problem
        raise SetupError(f"{message} Nothing was downloaded. Choose another one, for example {setting}.")


def _download_speech_models(config: VoiceConfig) -> None:
    from pebbo.setup.report import redact
    from pebbo.voice.models import preload

    speech, language = _speech(config), config.speech_language
    whisper = redact(speech[0])
    print(f"Downloading Whisper '{whisper}' and the {language.name} Pocket TTS model from Hugging Face ...")
    preload(speech, language, config.tts_voice)


def _setup(arguments: argparse.Namespace, data_dir: Path) -> int:
    _local_only()
    from pebbo.settings import parse_changes
    from pebbo.setup.home import managed_home_stack
    from pebbo.setup.install import SetupOptions, run_setup

    options = SetupOptions(
        data_dir=data_dir,
        changes=parse_changes(arguments.set),
        unset=tuple(arguments.unset),
        home_assistant_url=arguments.home_assistant_url,
        token_file=arguments.home_assistant_token_file,
        managed_home=arguments.managed_home,
        download_models=arguments.download_models,
        dry_run=arguments.dry_run,
    )
    report = run_setup(options, os.environ, managed_home_stack())
    print(report.as_json() if arguments.json else report.as_text())
    return 0 if report.ok else 1


def _doctor(arguments: argparse.Namespace, data_dir: Path) -> int:
    _local_only()
    from pebbo import restored, settings
    from pebbo.setup.doctor import run_doctor
    from pebbo.setup.home import managed_home_stack

    invalid = settings.invalid_variables(os.environ)
    for variable in invalid:  # Reported, and set aside so the configuration can be read at all.
        del os.environ[variable]
    if not restored.is_work_directory(data_dir):
        # The doctor reports unusable settings. It then checks nothing that depends on a setting,
        # so the defaults that are left here stand in for nothing the owner configured.
        with contextlib.suppress(settings.SettingsError):
            settings.apply(settings.load(data_dir).values, os.environ)
    report = run_doctor(data_dir, os.environ, list(invalid.values()), managed_home_stack())
    print(report.as_json() if arguments.json else report.as_text())
    return 0 if report.ok else 1


def _secrets(arguments: argparse.Namespace, data_dir: Path) -> int:
    _local_only()
    from pebbo.setup.credentials import run

    report = run(arguments.action, data_dir, dry_run=arguments.dry_run)
    print(report.as_json() if arguments.json else report.as_text())
    return 0 if report.ok else 1


def _backup(arguments: argparse.Namespace, data_dir: Path) -> int:
    _local_only()
    from pebbo.setup import backup, restore

    action, file = arguments.action, arguments.file
    _check_backup_arguments(arguments)
    if action == "create":
        report = backup.create(data_dir, file, os.environ, arguments.password_file, dry_run=arguments.dry_run)
    elif action == "verify":
        report = backup.verify(data_dir, file, arguments.password_file)
    elif action == "restore":
        report = restore.restore(file, arguments.into, arguments.password_file, dry_run=arguments.dry_run)
    elif action == "review":
        if not (backup.at_terminal(sys.stdin) and backup.at_terminal(sys.stdout)):
            from pebbo.setup.home import SetupError

            raise SetupError(
                "This review is private. The owner must run it in their own terminal without redirection. "
                "Do not send the report or the release code to a chat or an agent."
            )
        report = restore.review(data_dir, os.environ)
    else:
        report = restore.release(data_dir, arguments.reviewed, arguments.without)
    print(report.as_json() if arguments.json else report.as_text())
    return 0 if report.ok else 1


def _check_backup_arguments(arguments: argparse.Namespace) -> None:
    """Refuse an option that the action would ignore, and name the one it needs."""
    from pebbo.setup.home import SetupError

    action = arguments.action
    on_file = action in ("create", "verify", "restore")
    if on_file and arguments.file is None:
        raise SetupError(f"{action} needs the backup file.")
    if not on_file and arguments.file is not None:
        raise SetupError(f"{action} takes no file. Name the restored directory with --data-dir.")
    if action == "restore" and (arguments.into is None or arguments.data_dir is not None):
        raise SetupError("restore needs --into with a new directory, and never writes to --data-dir.")
    if action == "release" and arguments.reviewed is None:
        raise SetupError("release needs --reviewed with the code that 'pebbo backup review' shows.")
    if action != "restore" and arguments.into is not None:
        raise SetupError("--into belongs to restore.")
    if action != "release" and (arguments.reviewed is not None or arguments.without):
        raise SetupError("--reviewed and --without belong to release.")
    if not on_file and (arguments.password_file is not None or arguments.dry_run):
        raise SetupError(f"{action} takes neither --password-file nor --dry-run.")


def _check_configuration() -> None:
    """Refuse values that would only show up as a traceback while Pebbo starts.

    That includes a language model address with credentials, which could end up in messages.
    """
    from pebbo import settings
    from pebbo.config import ServerConfig, VoiceConfig

    invalid = settings.invalid_variables(os.environ)
    refused = [invalid[name] for name in ("PEBBO_LLM_BASE_URL", "PEBBO_LOG_LEVEL") if name in invalid]
    if refused:
        raise settings.SettingsError(refused)
    if "PEBBO_LOG_LEVEL" in os.environ:  # Any case is accepted, the logging library wants upper case.
        os.environ["PEBBO_LOG_LEVEL"] = os.environ["PEBBO_LOG_LEVEL"].upper()
    try:
        VoiceConfig()
        server = ServerConfig()
    except ValueError:
        problems = list(invalid.values()) or ["A PEBBO_ variable has an unusable value."]
        raise settings.SettingsError(problems) from None
    if server.web_dist and not Path(server.web_dist).is_dir():
        raise settings.SettingsError(["web_dist is not a directory. Correct or remove it."])


def _local_only() -> None:
    """No telemetry, no downloads and no connection outside the home network."""
    from pebbo.runtime import prepare_environment

    prepare_environment(offline=True)

    from loguru import logger

    from pebbo import netguard

    logger.remove()  # The report says what matters.
    netguard.install()


class _Parser(argparse.ArgumentParser):
    """Accepts only options written in full and never repeats what was typed.

    An abbreviation such as ``--download`` must not start a download, and a token given to an
    option that does not exist must not end up in a log. Subcommands use this class as well.
    """

    def __init__(self, **options: Any) -> None:
        super().__init__(**{"allow_abbrev": False, **options})

    def error(self, message: str) -> NoReturn:
        kind = re.match(r".*?(unrecognized arguments|ignored explicit argument|invalid [\w ]+)", message)
        if kind:
            names = re.findall(r"(?<!\S)--[a-z][a-z-]*", message[kind.end() :])
            message = " ".join([kind[0], *names])
        super().error(message)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="pebbo", description="Pebbo core service")
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("setup", help="Prepare this computer. Safe to repeat, downloads nothing")
    setup.add_argument("--dry-run", action="store_true", help="Show what would change and stop")
    setup.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", help="Store a setting")
    setup.add_argument("--unset", action="append", default=[], metavar="NAME", help="Remove a setting")
    setup.add_argument("--home-assistant-url", metavar="URL", help="Connect an existing Home Assistant")
    setup.add_argument(
        "--home-assistant-token-file", type=Path, metavar="FILE", help="File with its long-lived access token"
    )
    setup.add_argument(
        "--managed-home", action="store_true", help="Install Home Assistant (not available in this version)"
    )
    setup.add_argument(
        "--download-models", action="store_true", help="Also download the speech models (needs internet)"
    )
    doctor = commands.add_parser("doctor", help="Check this computer and explain what is missing")
    secrets = commands.add_parser("secrets", help="Encrypt stored credentials or change their key")
    secrets.add_argument(
        "action",
        choices=("migrate", "rotate"),
        help="migrate: back up, then encrypt credentials stored by an earlier version. rotate: use a new key",
    )
    secrets.add_argument("--dry-run", action="store_true", help="Show what would change and stop")
    backup = commands.add_parser("backup", help="Make, check or restore an encrypted backup")
    backup.add_argument(
        "action",
        choices=("create", "verify", "restore", "review", "release"),
        help="create: write a new backup file. verify: check a backup file and change nothing. "
        "restore: put a backup into a new directory. review: show what to look at in a restored "
        "instance. release: let it be used after the review",
    )
    backup.add_argument(
        "file", type=Path, nargs="?", metavar="FILE", help="The backup file (create, verify, restore)"
    )
    backup.add_argument("--into", type=Path, metavar="DIR", help="New directory for restore")
    backup.add_argument("--reviewed", metavar="CODE", help="The code that review shows, for release")
    backup.add_argument(
        "--without", action="append", default=[], metavar="ENTRY", help="Entry of the review to leave out"
    )
    backup.add_argument(
        "--password-file", type=Path, metavar="FILE", help="File with the password, instead of typing it"
    )
    backup.add_argument(
        "--dry-run", action="store_true", help="Show what create or restore would do and stop"
    )
    serve = commands.add_parser("serve", help="Run the core with the voice pipeline")
    download = commands.add_parser("download-models", help="Download speech models once (needs internet)")
    for command in (setup, doctor, secrets, backup):
        command.add_argument("--json", action="store_true", help="Print the result as JSON")
    for command in (setup, doctor, secrets, backup, serve, download):
        command.add_argument("--data-dir", type=Path, metavar="DIR", help="Data directory of this instance")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):
        # A Windows console may not know every character of an instance name.
        sys.stdout.reconfigure(errors="backslashreplace")
    arguments = _parser().parse_args(argv)
    from pebbo import restored, settings
    from pebbo.setup.home import SetupError
    from pebbo.setup.install import DATABASE, after_refusal
    from pebbo.setup.report import redact
    from pebbo.store import default_data_dir

    data_dir = (arguments.data_dir or default_data_dir()).expanduser().resolve()
    try:
        if arguments.command == "setup":
            return _setup(arguments, data_dir)
        if arguments.command == "doctor":
            return _doctor(arguments, data_dir)
        if arguments.command == "secrets":
            return _secrets(arguments, data_dir)
        if arguments.command == "backup":
            return _backup(arguments, data_dir)
        database = data_dir / DATABASE
        new_place = not data_dir.exists()
        standing = restored.standing(database)
        # Even checking web_dist can reach another computer. Recover before loading any old settings.
        if arguments.command == "serve" and standing in ("interrupted", "unreadable"):
            if standing == "interrupted":
                standing = restored.standing(database, recover=True)
            if standing != "free":
                print(f"pebbo serve: {restored.why_not(standing)}", file=sys.stderr)
                return 1
        if standing != "free":
            raise SetupError(restored.why_not(standing))
        # Read before this directory becomes the usual one, so what a refusal advises still names it.
        stored = settings.load(data_dir).values if not new_place else {}
        os.environ["PEBBO_DATA_DIR"] = str(data_dir)
        if new_place:
            taken = "The data directory appeared during startup. Run 'pebbo doctor' first."
            if data_dir.exists():
                raise SetupError(taken)
        else:
            settings.apply(stored, os.environ)
        _check_configuration()
        if new_place:
            # A restore cannot replace a directory. Claim the name before any download or startup
            # work, even when the first operation (such as fetching speech models) uses only a cache.
            try:
                data_dir.mkdir(mode=0o700, parents=True)
            except FileExistsError:
                raise SetupError(taken) from None
            except OSError:
                raise SetupError(
                    "Cannot create the data directory. Check its parent and permissions."
                ) from None
        return _serve() if arguments.command == "serve" else _download_models()
    except (settings.SettingsError, SetupError) as error:
        problems, code = list(getattr(error, "problems", [str(error)])), 2
        if isinstance(error, settings.SettingsError):
            call = getattr(arguments, "set", ()), getattr(arguments, "unset", ())
            preview = bool(getattr(arguments, "dry_run", False))
            advice = after_refusal(error, data_dir, *call, preview=preview)
            if advice not in str(error):  # Some problems already say it, and there may be none.
                problems.append(advice)
    except Exception as error:
        if arguments.command not in ("setup", "doctor", "secrets", "backup"):
            raise
        # The message could quote paths or data, so only name the kind of error.
        problems, code = [f"Unexpected problem ({type(error).__name__})."], 1
    problems = [redact(problem) for problem in problems]
    if getattr(arguments, "json", False):
        print(json.dumps({"command": arguments.command, "ok": False, "errors": problems}, indent=2))
    else:
        for problem in problems:
            print(f"pebbo {arguments.command}: {problem}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
