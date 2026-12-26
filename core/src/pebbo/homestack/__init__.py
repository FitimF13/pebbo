"""The home stack: a Home Assistant with Music Assistant that Pebbo installs and runs.

Both run in containers on the owner's computer, pinned to audited versions, reachable only
from that computer and without a route to the internet. See ``docs/home-stack.md``.

It is not released (decision 202): :class:`HomeStack` reads, stops and archives one that was
installed earlier, and refuses to download, install or start anything. ``pebbo setup`` and
``pebbo doctor`` do not use it yet.
"""

from pebbo.homestack.images import HOME_ASSISTANT, IMAGES, MUSIC_ASSISTANT, PinnedImage
from pebbo.homestack.layout import Settings, stack_directory
from pebbo.homestack.stack import Check, Connection, HomeStack, HomeStackError, NotReleased

__all__ = [
    "HOME_ASSISTANT",
    "IMAGES",
    "MUSIC_ASSISTANT",
    "Check",
    "Connection",
    "HomeStack",
    "HomeStackError",
    "NotReleased",
    "PinnedImage",
    "Settings",
    "stack_directory",
]
