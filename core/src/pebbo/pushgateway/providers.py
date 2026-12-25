"""The one interface between the gateway and a push provider.

The gateway knows providers by a fixed name and never by an address: a request cannot name a
host or a URL. Only stand-ins implement this interface so far (``pebbo.pushgateway.fakes``).
An adapter for a real provider follows separately and brings its own, documented host.
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

# The delivery paths a request can name. Nothing else is accepted.
PROVIDERS: tuple[str, ...] = ("apns", "android")


class ProviderStatus(StrEnum):
    """What a provider answered to one call."""

    # The provider took the notification. This says nothing about delivery or reading.
    ACCEPTED = "accepted"
    # The provider will never take this notification, for example because of its size.
    REJECTED = "rejected"
    # The device is no longer registered with the provider.
    GONE = "gone"
    # The provider asks to slow down.
    THROTTLED = "throttled"
    # The provider did not answer, or failed.
    UNAVAILABLE = "unavailable"
    # The provider refused the gateway itself, for example its own credentials.
    REFUSED = "refused"


@dataclass(frozen=True)
class ProviderResult:
    status: ProviderStatus
    # Seconds the provider asked to wait, if it said so.
    retry_after: float | None = None


@dataclass(frozen=True)
class ProviderPush:
    """One notification for a provider. Its text form shows neither the address nor the content."""

    target: str = field(repr=False)
    ciphertext: bytes = field(repr=False)
    # Seconds the notification is still worth delivering.
    ttl: int
    # Notifications with the same key replace each other on the device.
    collapse: str | None = field(default=None, repr=False)


class PushProvider(Protocol):
    """A delivery path. ``send`` makes exactly one attempt; the gateway decides about repeats."""

    async def send(self, push: ProviderPush) -> ProviderResult: ...
