"""Errors attached to log lines show their type and place in the code, not what they carried."""

import io
import logging
import sys
from collections.abc import Iterator

import pytest
from loguru import logger

from pebbo.logs import configure_logging, describe_error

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
