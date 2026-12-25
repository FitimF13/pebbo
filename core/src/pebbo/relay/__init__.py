"""Standalone relay: passes sealed frames between a Pebbo and its phones (docs/relay.md).

A service of its own that runs on another computer than the core. It imports the standard library,
Starlette and itself, and only ``__main__`` serves it. It imports nothing else from ``pebbo``, and
nothing in the core imports it. It keeps everything in memory, writes no file, connects to nobody,
and cannot read what it passes on.
"""

from pebbo.relay.limits import RelayLimits
from pebbo.relay.service import Closed, Relay, relay_app

__all__ = ["Closed", "Relay", "RelayLimits", "relay_app"]
