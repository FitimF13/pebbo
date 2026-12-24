"""The shape of the routing metadata. Every value is opaque, short and from a small alphabet."""

import re

# A random id of the sending instance, and of one notification of it.
_ID = re.compile(r"[A-Za-z0-9_-]{16,64}")
# The device's address at its provider, as the provider issued it. Never a URL.
_TARGET = re.compile(r"[A-Za-z0-9_:.-]{16,512}")
_COLLAPSE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def is_id(value: object) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def is_target(value: object) -> bool:
    return isinstance(value, str) and _TARGET.fullmatch(value) is not None


def is_collapse(value: object) -> bool:
    return isinstance(value, str) and _COLLAPSE.fullmatch(value) is not None


def is_count(value: object, most: int) -> bool:
    """A whole number from 1 to ``most``. ``True`` is not a number here."""
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= most
