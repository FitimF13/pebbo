"""The bounds of the relay. Times are seconds, sizes bytes."""

import math
from dataclasses import dataclass, fields

# The largest frames of the protocol between phone and core (docs/relay.md).
PHONE_FRAME_BYTES = 65_536
CORE_FRAME_BYTES = 1_048_576


@dataclass(frozen=True)
class RelayLimits:
    # Connections that have not said yet who they are: in total, per address, and for how long.
    # They have places of their own, so strangers never take one from a phone or a core.
    max_visitors: int = 256
    max_visitors_per_address: int = 8
    join_timeout: float = 5.0
    # The first message of a connection, and any later text of a core.
    max_text_chars: int = 4096

    # Phones of one instance, and connections of one phone. Every phone has its own places, and
    # the newest connection of a phone ends its oldest.
    max_phones: int = 32
    max_channels_per_phone: int = 2
    # Connections of one phone in one window.
    joins: int = 20
    join_window: float = 60.0

    # How long a phone waits for its core to come for it.
    core_timeout: float = 10.0
    # A session takes requests for 600 seconds, and answers may follow for a while.
    max_channel_seconds: float = 900.0
    # How long a side may take to accept one frame.
    send_timeout: float = 20.0

    # What one phone may send and receive per second, and at once after a pause. Faster is not
    # refused but slowed down, so nothing piles up here.
    up_rate: int = 256 * 1024
    up_burst: int = 1024 * 1024
    down_rate: int = 1024 * 1024
    down_burst: int = 4 * 1024 * 1024
    # Counted for every frame on top of its size, so that tiny ones are not free.
    frame_cost: int = 1024

    def __post_init__(self) -> None:
        for spec in fields(self):
            value = getattr(self, spec.name)
            if spec.type is int and type(value) is not int:
                raise ValueError(f"The limit {spec.name} must be a whole number")
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"The limit {spec.name} must be positive and finite")
        # Otherwise the largest frame would never fit.
        if self.up_burst < PHONE_FRAME_BYTES + self.frame_cost:
            raise ValueError("The limit up_burst is smaller than a frame")
        if self.down_burst < CORE_FRAME_BYTES + self.frame_cost:
            raise ValueError("The limit down_burst is smaller than a frame")
