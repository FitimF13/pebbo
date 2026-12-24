"""The home stack: a Home Assistant with Music Assistant that Pebbo installs and runs.

Both run in containers on the owner's computer, pinned to audited versions, reachable only
from that computer and without a route to the internet. See ``docs/home-stack.md``.

``pebbo setup`` and ``pebbo doctor`` use :class:`HomeStack` through ``url``, ``plan``,
``install`` and ``check``. Until they do, ``python -m pebbo.homestack`` offers the same steps.
"""

from pebbo.homestack.images import HOME_ASSISTANT, IMAGES, MUSIC_ASSISTANT, PinnedImage
from pebbo.homestack.layout import Settings, stack_directory
from pebbo.homestack.stack import Check, Connection, HomeStack, HomeStackError

__all__ = [
    "HOME_ASSISTANT",
    "IMAGES",
    "MUSIC_ASSISTANT",
    "Check",
    "Connection",
    "HomeStack",
    "HomeStackError",
    "PinnedImage",
    "Settings",
    "stack_directory",
]
