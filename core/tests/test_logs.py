"""Errors attached to log lines show their type and place in the code, not what they carried."""

import asyncio
import io
import logging
import sys
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import anyio
import pytest
from loguru import logger
from mcp import ClientSession
from mcp.shared.message import SessionMessage
from mcp.types import JSONRPCNotification

from pebbo import logs
from pebbo.logs import configure_logging, describe_error, keep_out_of_logs

# Synthetic stand-ins for something a person said and for a credential.
SPOKEN = "synthetic-sentence-4f1c"
CREDENTIAL = "synthetic-credential-9b2e"


def fail(spoken: str, token: str) -> None:
    credential = f"Bearer {token}"
    raise ValueError(f"cannot read {spoken} with {len(credential)} characters")


@pytest.fixture
def lines() -> Iterator[list[str]]:
    """The lines a test logs. Afterwards the logs of the test run are as before."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    collected: list[str] = []
    yield collected
    logger.remove()
    logger.add(sys.stderr)
    root.handlers[:] = handlers
    root.setLevel(level)


def test_a_logged_error_shows_its_type_and_place_but_no_content(lines: list[str]) -> None:
    configure_logging("INFO", sink=lines.append)

    try:
        fail(SPOKEN, CREDENTIAL)
    except ValueError:
        logger.exception("Reading failed")

    text = "".join(lines)
    assert "Reading failed" in text and "builtins.ValueError" in text
    assert "test_logs.py" in text and "in fail" in text
    assert SPOKEN not in text and CREDENTIAL not in text


def test_causes_and_grouped_errors_are_reduced_as_well() -> None:
    try:
        try:
            fail(SPOKEN, CREDENTIAL)
        except ValueError as error:
            raise ExceptionGroup(f"group {SPOKEN}", [KeyError(CREDENTIAL), error]) from OSError(CREDENTIAL)
    except ExceptionGroup as group:
        text = describe_error(group)

    assert "builtins.ExceptionGroup" in text and "builtins.KeyError" in text and "builtins.ValueError" in text
    assert "Caused by:\nbuiltins.OSError" in text and "in fail" in text
    assert SPOKEN not in text and CREDENTIAL not in text
    assert describe_error(None) == ""


def test_errors_of_the_server_and_other_libraries_take_the_same_path(lines: list[str]) -> None:
    # A server that was configured with a log of its own, as uvicorn does by default.
    own = io.StringIO()
    server = logging.getLogger("uvicorn")
    server.addHandler(logging.StreamHandler(own))
    server.propagate = False

    configure_logging("INFO", sink=lines.append)

    try:
        fail(SPOKEN, CREDENTIAL)
    except ValueError as error:
        logging.getLogger("uvicorn.error").error("Exception in ASGI application\n", exc_info=error)
    logging.getLogger("library").warning("Odd {braces} and %s", "<tags>")
    logging.getLogger("library").info("Too quiet to log")

    text = "".join(lines)
    assert "uvicorn.error" in text and "Exception in ASGI application" in text
    assert "builtins.ValueError" in text and "in fail" in text
    assert "Odd {braces} and <tags>" in text and "Too quiet" not in text
    assert own.getvalue() == ""
    assert SPOKEN not in text and CREDENTIAL not in text


def test_debug_adds_the_message_of_an_error_but_never_variables(lines: list[str]) -> None:
    configure_logging("DEBUG", sink=lines.append)

    try:
        fail(SPOKEN, CREDENTIAL)
    except ValueError:
        logger.exception("Reading failed")

    text = "".join(lines)
    assert f"ValueError: cannot read {SPOKEN}" in text
    assert CREDENTIAL not in text


@pytest.mark.parametrize("level", ["INFO", "DEBUG"])
def test_an_error_of_the_integration_library_shows_its_type_and_place_at_every_level(
    lines: list[str], level: str
) -> None:
    configure_logging(level, sink=lines.append)

    # Its errors quote what a server answered, which can be a device's state or a call's arguments.
    try:
        fail(SPOKEN, CREDENTIAL)
    except ValueError as error:
        logging.getLogger("mcp.client.streamable_http").error("Error parsing JSON response", exc_info=error)

    text = "".join(lines)
    assert "mcp.client.streamable_http" in text and "Error parsing JSON response" in text
    assert "builtins.ValueError" in text and "in fail" in text
    assert SPOKEN not in text and CREDENTIAL not in text


@pytest.mark.parametrize("level", ["INFO", "DEBUG"])
def test_what_an_integration_sends_unasked_stays_out_of_the_logs(lines: list[str], level: str) -> None:
    """The library's session logs what it cannot read, and not under the name of the library."""
    configure_logging(level, sink=lines.append)

    async def play() -> None:
        server, incoming = anyio.create_memory_object_stream[SessionMessage | Exception](1)
        outgoing, answers = anyio.create_memory_object_stream[SessionMessage](1)
        async with server, incoming, outgoing, answers, ClientSession(incoming, outgoing):
            # Without a level, so the library refuses it.
            message = JSONRPCNotification(
                jsonrpc="2.0", method="notifications/message", params={"data": SPOKEN}
            )
            await server.send(SessionMessage(message))
            async with asyncio.timeout(10):
                while "Failed to validate notification" not in "".join(lines):
                    await asyncio.sleep(0.01)

    asyncio.run(play())

    text = "".join(lines)
    assert "ValidationError" in text and "parse_server_notification" in text
    assert "synthetic" not in text  # Not even a part of it: the library shortens long values.


class Letters:
    """Stands in for the tokenizer of the voice model: every letter is one token."""

    class Tokens(list[int]):
        def tolist(self) -> list[int]:
            return list(self)

    def __init__(self) -> None:
        self.sp = self

    def __call__(self, text: str) -> "Letters":
        encoded = Letters()
        encoded.tokens = [Letters.Tokens(map(ord, text))]
        return encoded

    tokens: list[Tokens]

    def decode(self, tokens: list[int]) -> str:
        return "".join(map(chr, tokens))


@pytest.mark.parametrize("level", ["INFO", "TRACE"])
def test_a_warning_about_a_long_text_keeps_its_numbers_but_no_piece_of_the_text(
    level: str, lines: list[str]
) -> None:
    from pocket_tts.models.tts_model import split_into_best_sentences

    configure_logging(level, sink=lines.append)
    words = "Zebrafink Quittenmus Wolkenkuckuck Bernsteinzimmer Kieselalge Trommelwirbel"
    # The library's own code: it finds no place to split the text and warns with its beginning.
    split_into_best_sentences(Letters(), f"Alex, ich soll dich erinnern: {words}", 50, False, False)

    text = "".join(lines)
    assert "WARNING" in text and f"Chunk has {len(words) + 1} tokens (max 50)" in text
    assert not [word for word in words.split() if word[:5] in text]


@pytest.mark.parametrize("level", ["INFO", "TRACE"])
@pytest.mark.parametrize("name", ["pocket_tts.models.tts_model", "pipecat.services.pocket_tts.tts"])
def test_an_error_of_speech_synthesis_shows_its_type_and_place_at_every_level(
    name: str, level: str, lines: list[str]
) -> None:
    configure_logging(level, sink=lines.append)
    try:
        fail(SPOKEN, CREDENTIAL)
    except ValueError as error:
        if name.startswith("pocket_tts"):
            logging.getLogger(name).error(f"Error in autoregressive generation: {error}")
            logging.getLogger(name).exception("Failed on %s", SPOKEN[:9])
        else:
            # The name of a line is the module it is written in, so write it in such a module.
            code = "logger.opt(exception=error).error(f'{0} exception: {error}')"
            exec(code, {"__name__": name, "logger": logger, "error": error})  # noqa: S102

    text = "".join(lines)
    assert "Speech synthesis failed" in text and "ValueError" in text and "in fail" in text
    assert SPOKEN not in text and SPOKEN[:9] not in text


def test_a_private_text_in_an_attached_error_is_hidden_when_details_are_logged(lines: list[str]) -> None:
    configure_logging("DEBUG", sink=lines.append)
    keep_out_of_logs(SPOKEN)
    try:
        fail(SPOKEN, CREDENTIAL)
    except ValueError:
        logger.exception("Reading failed")
    text = "".join(lines)
    assert "Reading failed" in text and "builtins.ValueError" in text and "in fail" in text
    assert SPOKEN not in text


class Timers:
    """Stands in for ``threading.Timer``: the test moves the time on."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 1000.0
        self.waiting: list[tuple[float, Callable[[], None]]] = []
        self.daemon = False
        monkeypatch.setattr("pebbo.logs.time.monotonic", lambda: self.now)
        monkeypatch.setattr("pebbo.logs.threading.Timer", self._set)
        monkeypatch.setattr(logs, "_private", {})
        monkeypatch.setattr(logs, "_cleaner", None)

    def _set(self, seconds: float, action: Callable[[], None]) -> Any:
        def start() -> None:
            self.waiting.append((self.now + seconds, action))

        self.timer = SimpleNamespace(start=start, daemon=False)
        return self.timer

    def advance(self, seconds: float) -> None:
        self.now += seconds
        due = [each for each in self.waiting if each[0] <= self.now]
        self.waiting = [each for each in self.waiting if each not in due]
        for _when, action in due:
            action()


def test_private_texts_leave_memory_on_time_without_another_line(
    lines: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_logging("TRACE", sink=lines.append)
    timers = Timers(monkeypatch)
    keep_out_of_logs(SPOKEN)
    timers.advance(60)
    keep_out_of_logs("Zimtstern")
    # One timer for both, and it does not keep the core from ending.
    assert len(timers.waiting) == 1 and timers.timer.daemon

    timers.advance(14 * 60)
    assert set(logs._private) == {SPOKEN, "Zimtstern"}  # Kept out for the whole time.
    timers.advance(1)
    assert set(logs._private) == {"Zimtstern"} and len(timers.waiting) == 1
    timers.advance(60)
    assert logs._private == {} and timers.waiting == [] and lines == []

    # The next one is cleaned up again, and one that is named again keeps its new time.
    keep_out_of_logs(SPOKEN)
    timers.advance(10 * 60)
    keep_out_of_logs(SPOKEN)
    timers.advance(10 * 60)
    logger.info("Still {}", SPOKEN)
    assert SPOKEN in logs._private and SPOKEN not in "".join(lines) and "[private]" in "".join(lines)
    timers.advance(5 * 60 + 2)
    assert logs._private == {} and timers.waiting == []


def test_a_private_text_leaves_memory_with_the_first_line_after_its_time(
    lines: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_logging("INFO", sink=lines.append)
    now = [1000.0]
    monkeypatch.setattr("pebbo.logs.time.monotonic", lambda: now[0])
    keep_out_of_logs(SPOKEN)
    now[0] += 15 * 60
    logger.info("Still {}", SPOKEN)
    assert SPOKEN in logs._private and SPOKEN not in "".join(lines)
    now[0] += 1
    logger.info("Something else")
    assert SPOKEN not in logs._private
