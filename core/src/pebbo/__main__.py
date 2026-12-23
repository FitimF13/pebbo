"""Command line entry point: ``pebbo setup``, ``doctor``, ``serve`` and ``download-models``.

Exit codes: 0 when everything worked, 1 when a check or step failed, 2 when the arguments or the
settings are not usable and nothing was done. The doctor reports unusable settings as a failed check.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pebbo.config import VoiceConfig


def _serve() -> int:
    from pebbo.runtime import prepare_environment

    prepare_environment(offline=True)

    from pebbo import netguard

    netguard.install()

    import uvicorn
    from loguru import logger

    from pebbo.app import create_app
    from pebbo.config import ServerConfig, VoiceConfig
    from pebbo.models_router import ComputeDevice, ModelRouter
    from pebbo.people.speaker import MODEL_FILE, SpeakerRecognizer
    from pebbo.reminders import ReminderScheduler
    from pebbo.runtime import disable_onnxruntime_telemetry
    from pebbo.store import Store, default_data_dir
    from pebbo.voice.models import preload
    from pebbo.voice.ollama_setup import warm_up
    from pebbo.voice.pipeline import VoiceServices

    disable_onnxruntime_telemetry()
    logger.remove()
    logger.add(sys.stderr, level=os.environ.get("PEBBO_LOG_LEVEL", "INFO"))

    voice_config, server_config = VoiceConfig(), ServerConfig()
    data_dir = default_data_dir()
    try:
        store = Store(data_dir / "pebbo.sqlite3")
    except (OSError, sqlite3.Error) as error:
        logger.error("Pebbo cannot open its database ({}). Run 'pebbo doctor'.", type(error).__name__)
        return 1
    speaker_model = data_dir / "models" / MODEL_FILE
    recognizer = SpeakerRecognizer(store, speaker_model) if speaker_model.exists() else None
    if recognizer is None:
        logger.warning("Voice recognition is off: run 'pebbo download-models' to get the speaker model.")
    default = ComputeDevice(0, "Dieser Rechner", voice_config.llm_base_url, voice_config.llm_model, 0)
    router = ModelRouter(store, default)
    router.refresh()
    services = VoiceServices(voice_config, store, ReminderScheduler(store), recognizer, router=router)
    logger.info("Data is stored in {}", data_dir)
    logger.info("Loading speech models and the language model")
    try:
        preload(*services.speech, "german")
        device = router.current()
        warm_up(device.base_url, device.model)
    except Exception as error:
        logger.opt(exception=True).debug("Loading the models failed")
        logger.error("Pebbo cannot load its models ({}). Run 'pebbo doctor'.", type(error).__name__)
        store.close()
        return 1
    logger.info("Pebbo is ready on http://{}:{}", server_config.host, server_config.port)
    uvicorn.run(
        create_app(services, server_config.web_dist),
        host=server_config.host,
        port=server_config.port,
        log_level="warning",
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
    from pebbo.store import default_data_dir

    config, data_dir = VoiceConfig(), default_data_dir()
    try:
        _download_speech_models(config)
        target = data_dir / "models" / MODEL_FILE
        if not target.exists():
            print("Downloading the speaker recognition model (CAM++, Apache-2.0) from GitHub ...")
            netguard.allow(SPEAKER_MODEL_HOSTS)
            download(MODEL_URL, target)
    except Exception as error:
        # The message could quote paths or addresses, so only name the kind of error.
        print(
            f"A model download failed ({type(error).__name__}). Check the internet connection, the", end=" "
        )
        print("free disk space and the model names, then repeat this command.")
        return 1
    try:
        print(prepare_language_model(config, data_dir / "pebbo.sqlite3"))
    except SetupError as error:
        print(error)
        return 1
    print("Done. Pebbo now loads these models offline.")
    return 0


def _download_speech_models(config: VoiceConfig) -> None:
    from pebbo.voice.models import preload, speech_model

    speech = speech_model(
        config.whisper_model, config.whisper_device, config.whisper_compute_type, config.whisper_cpu_model
    )
    print(f"Downloading Whisper '{speech[0]}' and the German Pocket TTS model from Hugging Face ...")
    preload(*speech, "german")

    from pocket_tts import TTSModel

    TTSModel.load_model(language="german").get_state_for_audio_prompt(config.tts_voice)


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
    from pebbo import settings
    from pebbo.setup.doctor import run_doctor
    from pebbo.setup.home import managed_home_stack

    invalid = settings.invalid_variables(os.environ)
    for variable in invalid:  # Reported, and set aside so the other checks can still run.
        del os.environ[variable]
    with contextlib.suppress(settings.SettingsError):  # The doctor reports it and uses the defaults.
        settings.apply(settings.load(data_dir).values, os.environ)
    report = run_doctor(data_dir, os.environ, list(invalid.values()), managed_home_stack())
    print(report.as_json() if arguments.json else report.as_text())
    return 0 if report.ok else 1


def _check_configuration() -> None:
    """Refuse values that would only show up as a traceback while Pebbo starts."""
    from pebbo import settings
    from pebbo.config import ServerConfig, VoiceConfig

    try:
        VoiceConfig()
        server = ServerConfig()
    except ValueError:
        problems = settings.invalid_variables(os.environ).values()
        raise settings.SettingsError(problems or ["A PEBBO_ variable has an unusable value."]) from None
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


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pebbo", description="Pebbo core service")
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
    serve = commands.add_parser("serve", help="Run the core with the voice pipeline")
    download = commands.add_parser("download-models", help="Download speech models once (needs internet)")
    for command in (setup, doctor):
        command.add_argument("--json", action="store_true", help="Print the result as JSON")
    for command in (setup, doctor, serve, download):
        command.add_argument("--data-dir", type=Path, metavar="DIR", help="Data directory of this instance")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):
        # A Windows console may not know every character of an instance name.
        sys.stdout.reconfigure(errors="backslashreplace")
    arguments = _parser().parse_args(argv)
    from pebbo import settings
    from pebbo.setup.home import SetupError
    from pebbo.setup.report import redact
    from pebbo.store import default_data_dir

    data_dir = (arguments.data_dir or default_data_dir()).expanduser().resolve()
    try:
        if arguments.command == "setup":
            return _setup(arguments, data_dir)
        if arguments.command == "doctor":
            return _doctor(arguments, data_dir)
        os.environ["PEBBO_DATA_DIR"] = str(data_dir)
        settings.apply(settings.load(data_dir).values, os.environ)
        _check_configuration()
        return _serve() if arguments.command == "serve" else _download_models()
    except (settings.SettingsError, SetupError) as error:
        problems, code = getattr(error, "problems", [str(error)]), 2
    except Exception as error:
        if arguments.command not in ("setup", "doctor"):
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
