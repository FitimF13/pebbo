"""Runtime logs whose attached errors do not repeat what Pebbo handles.

The message of an error often repeats the value that caused it: a name, a sentence, a code or
a token. An error attached to a log line (``logger.exception``, or ``exc_info`` in the standard
logging of uvicorn and other libraries) therefore shows only its type and where in the code it
happened, and the values of variables are never added to a traceback. For troubleshooting,
``PEBBO_LOG_LEVEL=DEBUG`` adds the messages of such errors, like it adds transcripts
(decision 106).

The text of a log line is not changed, with one exception. An error that a library or a
module writes into its message still appears in full, for example when the application fails
to start.

The exception are texts that are for one person only, such as a due reminder Pebbo is about
to say. Whoever hands such a text to a library names it with :func:`keep_out_of_logs`, and
for a while no log line of this process shows it, at any level, whoever writes the line.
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


# How long a private text is kept out of the logs. It is held in memory only for that long.
_PRIVATE_SECONDS = 15 * 60.0
_HIDDEN = "[private]"
_private: dict[str, float] = {}
_private_lock = threading.Lock()
_patched = False


def keep_out_of_logs(text: str) -> None:
    """From now on and for a while, no log line of this process shows this text.

    For texts meant for one person that pass through code which logs what it works on, such
    as speech synthesis. Lines are matched by the text itself, so a text that a library
    changed before logging it has to be named again in its changed form.
    """
    global _patched
    text = text.strip()
    if not text:
        return
    now = time.monotonic()
    with _private_lock:
        for known in [known for known, until in _private.items() if until < now]:
            del _private[known]
        _private[text] = now + _PRIVATE_SECONDS
        if not _patched:
            from loguru import logger

            # Applied to every line before any sink sees it, also sinks added later.
            logger.configure(patcher=_hide_private)
            _patched = True


def _hide_private(record: loguru.Record) -> None:
    if not _private:
        return
    now = time.monotonic()
    with _private_lock:
        texts = [text for text, until in _private.items() if until >= now]
    message = record["message"]
    # Longest first, so that a text that contains another one is hidden as a whole.
    for text in sorted(texts, key=len, reverse=True):
        if text in message:
            message = message.replace(text, _HIDDEN)
    record["message"] = message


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
        error = record.exc_info[1] if record.exc_info else None
        logger.patch(place).opt(exception=error).log(level, "{}", record.getMessage())


def configure_logging(level: str | int = "INFO", sink: Any = None) -> None:
    """Send every log of this process through one sink that reduces attached errors.

    An attached error is reduced to its type and place in the code. The text of the lines is
    passed on unchanged.

    Args:
        level: The lowest level to log. ``DEBUG`` and ``TRACE`` also show the messages of
            attached errors.
        sink: Where the lines go. By default the standard error stream.
    """
    from loguru import logger

    detailed = str(level).upper() in _DETAILED_LEVELS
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
