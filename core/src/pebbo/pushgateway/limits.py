"""The bounds of the push gateway. Every one of them is finite."""

from dataclasses import dataclass


@dataclass(frozen=True)
class GatewayLimits:
    """How much the gateway accepts, remembers and waits. All times are seconds."""

    # A request body, as sent. Checked against Content-Length and again while reading.
    max_body_bytes: int = 8192
    # The ciphertext after base64 decoding. Providers take about 4 KiB per notification.
    max_ciphertext_bytes: int = 3072
    # How long a client may take to send its body.
    body_timeout: float = 5.0
    # The Authorization header, before anything is hashed.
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
        for name, value in vars(self).items():
            if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
                raise ValueError(f"The limit {name} must be a positive number")
        if self.max_ciphertext_bytes * 4 // 3 + 4 > self.max_body_bytes:
            raise ValueError("The ciphertext limit does not fit into the body limit")
