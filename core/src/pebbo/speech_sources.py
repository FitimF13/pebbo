"""What the setting of a Whisper model or a voice may name, judged by its text alone.

Nothing here looks at a disk or asks a server, so a value can be refused before anyone follows it.
A value that starts like a network path would otherwise make the operating system look for another
computer as soon as a program asks whether the file is there.
"""

from __future__ import annotations

import re

HUB = "https://huggingface.co/"
REPOSITORY_FORM = f"{HUB}<owner>/<name>"

_PART = r"\w(?:[\w.-]*\w)?"


def _names_a_repository(text: str) -> bool:
    """Whether ``text`` is ``owner/name`` as Hugging Face accepts it."""
    return (
        re.fullmatch(f"{_PART}/{_PART}", text, re.ASCII) is not None
        and ".." not in text
        and "--" not in text
        and not text.endswith(".git")
        and len(text) <= 96
    )


def network_path(value: str) -> bool:
    """Whether the value starts as a path to another computer does, with either kind of slash.

    That also covers the long forms of Windows that start with ``\\\\?\\`` or ``\\??\\``, with or without
    a drive.
    A drive letter that stands for a network share looks like any other drive and cannot be told
    from its text.
    """
    return re.match(r"\s*[\\/](?:[\\/]|\?\?[\\/])", value) is not None


def repository(value: str) -> str | None:
    """The repository that an address in the form of :data:`REPOSITORY_FORM` names, as ``owner/name``.

    Only this form asks for a download from a repository. It names the server, so nobody has to
    guess whether a folder was meant.
    """
    name = value.removeprefix(HUB)
    return name if value.startswith(HUB) and _names_a_repository(name) else None


def could_be_repository(value: str) -> bool:
    """Whether a value without a server reads like ``owner/name``. It reads like a folder just as well."""
    return _names_a_repository(value)


def unusable_whisper(value: str) -> bool:
    """Whether the text alone rules a Whisper model out: a network path, or an address in another form."""
    return repository(value) is None and (network_path(value) or "://" in value)


def unusable_voice(value: str) -> bool:
    """Whether the text alone rules a voice out: a network path or any address."""
    return network_path(value) or "://" in value
