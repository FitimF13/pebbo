"""The bounds of the push gateway. Every one of them is finite."""

import math
from dataclasses import dataclass, fields

# Compact JSON with the three shortest ids, the longer provider name and no optional fields.
_ENVELOPE = (
    '{"v":1,"instance":"0000000000000000","provider":"android","target":"0000000000000000",'
    '"id":"0000000000000000","ciphertext":"","ttl":'
)


@dataclass(frozen=True)
class GatewayLimits:
    """How much the gateway accepts, remembers and waits. All times are seconds."""

    # A request body, as sent. Checked against Content-Length and again while reading.
    max_body_bytes: int = 8192
    # The ciphertext after base64 decoding. Providers take about 4 KiB per notification.
    max_ciphertext_bytes: int = 3072
    # How long a client may take to send its body.
    body_timeout: float = 5.0
    # The bearer credential, before anything is hashed.
    max_credential_chars: int = 128

    # Grants live in memory only and are short-lived.
    max_grants: int = 64
    max_grant_ttl: float = 3600.0

    # How long a notification may wait for its provider at most.
    max_ttl: int = 3600

    # Requests per grant in one window, whatever their outcome.
    rate_limit: int = 30
    rate_window: float = 60.0

    # Requests in work at once: per grant, in total, and how many may wait for a free place.
    max_in_flight_per_grant: int = 2
    max_in_flight: int = 8
    max_waiting: int = 16
    max_wait: float = 2.0

    # Calls to a provider for one request, the first one included, and the pauses between them.
    max_attempts: int = 3
    retry_delay: float = 0.5
    max_retry_delay: float = 4.0
    # One call to a provider.
    provider_timeout: float = 10.0
    # The largest hint a client gets for when to try again.
    max_retry_after: int = 300

    # Entry ids remembered to recognise a repeated request.
    max_remembered_entries: int = 4096

    def __post_init__(self) -> None:
        for spec in fields(self):
            value = getattr(self, spec.name)
            if spec.type is int and type(value) is not int:
                raise ValueError(f"The limit {spec.name} must be a whole number")
            try:
                valid = type(value) in (int, float) and math.isfinite(value) and value > 0
            except OverflowError:
                valid = False
            if not valid:
                raise ValueError(f"The limit {spec.name} must be positive and finite")
        if self.max_ttl > 3600 or self.max_grant_ttl > 3600:
            raise ValueError("A lifetime limit exceeds the gateway maximum")
        if self.max_body_bytes > 8192 or self.max_ciphertext_bytes > 3072:
            raise ValueError("A size limit exceeds the gateway maximum")
        # token_urlsafe(32) issues exactly 43 characters.
        if not 43 <= self.max_credential_chars <= 128:
            raise ValueError("The credential limit is out of range")
        encoded = (self.max_ciphertext_bytes + 2) // 3 * 4
        if len(_ENVELOPE) + len(str(self.max_ttl)) + 1 + encoded > self.max_body_bytes:
            raise ValueError("The ciphertext limit does not fit into the body limit")
        if self.retry_delay > self.max_retry_delay:
            raise ValueError("The first retry delay exceeds the delay limit")
        if self.max_in_flight_per_grant > self.max_in_flight + self.max_waiting:
            raise ValueError("The per-grant limit exceeds total capacity")
