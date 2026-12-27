"""Runtime logs whose attached errors do not repeat what Pebbo handles.

The message of an error often repeats the value that caused it: a name, a sentence, a code or
a token. An error attached to a log line (``logger.exception``, or ``exc_info`` in the standard
logging of uvicorn and other libraries) therefore shows only its type and where in the code it
happened, and the values of variables are never added to a traceback. For troubleshooting,
``PEBBO_LOG_LEVEL=DEBUG`` adds the messages of such errors, like it adds transcripts
(decision 106).

The text of a log line is not changed, with these exceptions. An error that a library or a
module writes into its message otherwise appears in full, for example when the application
fails to start.

- Texts that are for one person only, such as a due reminder Pebbo is about to say. Whoever
  hands such a text to a library names it with :func:`keep_out_of_logs`, and for a while no
  log line of this process shows the whole of it, at any level, whoever writes the line.
- Speech synthesis. It also writes parts of the text it works on, and errors that may quote
  it, and a part cannot be recognised by the whole. So its warnings keep their numbers but no
  piece of text, and its errors show their type and place in the code only, at every level.
- Integrations. The MCP client library attaches errors that quote what a server answered, which
  can be the state of a device or what a tool call was given. Its errors show their type and
  place in the code only, at every level. Pebbo's own lines about a tool call name the server
  and the tool, never the arguments or the answer (``pebbo.tools.mcp``).
"""

from __future__ import annotations

import logging
import sys
import textwrap
import threading
import time
import traceback
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import loguru

_LINE = (
    "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | <level>{level: <8}</level> | "
    "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>"
)
# Levels at which the owner asked for details to find a fault.
_DETAILED_LEVELS = ("TRACE", "DEBUG")


# How long a private text is kept out of the logs. Then it leaves memory as well, a second later at
# most, also if nothing is logged any more.
_PRIVATE_SECONDS = 15 * 60.0
_HIDDEN = "[private]"
_private: dict[str, float] = {}
_private_lock = threading.Lock()
# Runs while a private text is known, and only one at a time.
_cleaner: threading.Timer | None = None
_patched = False

# The modules that turn text into speech, by the names their log lines carry.
_POCKET_TTS = "pocket_tts"
_SPEECH = (_POCKET_TTS, "pipecat.services.pocket_tts", "pipecat.services.tts_service")
# The client library that talks to integrations, likewise. Its session logs as "client".
_INTEGRATIONS = ("mcp", "client")


def keep_out_of_logs(text: str) -> None:
    """From now on and for a while, no log line of this process shows this text.

    For texts meant for one person that pass through code which logs what it works on, such
    as speech synthesis. Lines are matched by the text itself, so a text that a library
    changed before logging it has to be named again in its changed form.
    """
    text = text.strip()
    if not text:
        return
    _guard_lines()
    now = time.monotonic()
    with _private_lock:
        _forget_expired(now)
        _private[text] = now + _PRIVATE_SECONDS
        _clean_later(now)


def _guard_lines() -> None:
    """Look at every line before any sink sees it, also sinks that are added later."""
    global _patched
    with _private_lock:
        if _patched:
            return
        from loguru import logger

        logger.configure(patcher=_hide_private)
        _patched = True


def _forget_expired(now: float) -> None:
    for known in [known for known, until in _private.items() if until < now]:
        del _private[known]


def _clean_later(now: float) -> None:
    """Look again right after the next text expires. Called with the lock held."""
    global _cleaner
    if _private and _cleaner is None:
        _cleaner = threading.Timer(min(_private.values()) - now + 1.0, _clean)
        _cleaner.daemon = True  # It never keeps the core from ending.
        _cleaner.start()


def _clean() -> None:
    global _cleaner
    with _private_lock:
        now = time.monotonic()
        _forget_expired(now)
        _cleaner = None
        _clean_later(now)


def _hide_private(record: loguru.Record) -> None:
    error = sys.exc_info()[1]
    if isinstance(error, Exception) and _is_speech(record["name"]):
        record["message"] = _speech_error(error)
        record["exception"] = None
    if not _private:
        return
    with _private_lock:
        _forget_expired(time.monotonic())
        # Longest first, so that a text that contains another one is hidden as a whole.
        texts = sorted(_private, key=len, reverse=True)
    message = record["message"]
    for text in texts:
        message = message.replace(text, _HIDDEN)
    attached = record["exception"]
    if attached is not None and attached.value is not None:
        written = "".join(traceback.format_exception(attached.value))
        if any(text in written for text in texts):
            message += "\n" + describe_error(attached.value)
            record["exception"] = None
    record["message"] = message


def _is_speech(name: str | None) -> bool:
    return _written_by(name, _SPEECH)


def _written_by(name: str | None, modules: tuple[str, ...]) -> bool:
    return name is not None and any(name == part or name.startswith(part + ".") for part in modules)


def _speech_error(error: BaseException) -> str:
    return f"Speech synthesis failed\n{describe_error(error)}"


def _library_message(record: logging.LogRecord) -> str:
    """The message of a library's log record, without the text speech synthesis worked on."""
    if not (record.name == _POCKET_TTS or record.name.startswith(_POCKET_TTS + ".")):
        return record.getMessage()
    error = record.exc_info[1] if record.exc_info else sys.exc_info()[1]
    if isinstance(error, Exception):
        return _speech_error(error)
    if not record.args or not isinstance(record.args, tuple):
        return str(record.msg)
    # What it was told to fill in is a number, or it may be a piece of the text.
    return str(record.msg) % tuple(
        value if isinstance(value, (int, float)) else _HIDDEN for value in record.args
    )


def describe_error(error: BaseException | None) -> str:
    """The type of an error and the code it passed through, without its message or any value."""
    lines: list[str] = []
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if lines:
            lines.append("Caused by:")
        frames = traceback.StackSummary.extract(traceback.walk_tb(error.__traceback__), lookup_lines=False)
        lines += [f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}' for frame in frames]
        lines.append(f"{type(error).__module__}.{type(error).__qualname__}")
        if isinstance(error, BaseExceptionGroup):
            lines += [textwrap.indent(describe_error(part), "  | ") for part in error.exceptions]
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return "\n".join(lines)


def _line(record: loguru.Record) -> str:
    """The format of a log line, with an error reduced to its type and place in the code."""
    if record["exception"] is None:
        return _LINE + "\n"
    record["extra"]["error"] = describe_error(record["exception"].value)
    return _LINE + "\n{extra[error]}\n"


class _ToLoguru(logging.Handler):
    """Passes the logs of uvicorn and other libraries on to Pebbo's own log."""

    def emit(self, record: logging.LogRecord) -> None:
        from loguru import logger

        def place(entry: loguru.Record) -> None:
            entry["name"], entry["function"], entry["line"] = record.name, record.funcName, record.lineno

        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno
        message = _library_message(record)
        error = record.exc_info[1] if record.exc_info else None
        if _is_speech(record.name):
            error = None  # Its type and place are part of the message.
        elif error is not None and _written_by(record.name, _INTEGRATIONS):
            # Its message can quote a device or a tool call, so it is left out at every level.
            message, error = f"{message}\n{describe_error(error)}", None
        logger.patch(place).opt(exception=error).log(level, "{}", message)


def configure_logging(level: str | int = "INFO", sink: Any = None) -> None:
    """Send every log of this process through one sink that reduces attached errors.

    An attached error is reduced to its type and place in the code. The text of the lines is
    passed on unchanged, except for what this module keeps out of every log.

    Args:
        level: The lowest level to log. ``DEBUG`` and ``TRACE`` also show the messages of
            attached errors.
        sink: Where the lines go. By default the standard error stream.
    """
    from loguru import logger

    detailed = str(level).upper() in _DETAILED_LEVELS
    _guard_lines()
    logger.remove()
    logger.add(
        sys.stderr if sink is None else sink,
        level=level,
        # As plain text, loguru appends the whole error with its message.
        format=_LINE if detailed else _line,
        # Never the values of variables next to a traceback, and no frames above the handler.
        diagnose=False,
        backtrace=False,
    )
    logging.basicConfig(handlers=[_ToLoguru()], level=logging.WARNING, force=True)
    # A library that was given a handler of its own would write past this sink.
    for name in list(logging.root.manager.loggerDict):
        library = logging.getLogger(name)
        library.handlers.clear()
        library.propagate = True
