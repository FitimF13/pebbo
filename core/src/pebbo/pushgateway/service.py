"""The gateway itself: who may send, how much, how often, and what the provider said.

Everything is checked here, in the service that sends, and again after every wait: a request
that waited for a free place or for a repeat is not sent when its grant was revoked or expired,
the gateway was paused or the notification's lifetime ran out in the meantime.

Log lines and results name an outcome from a fixed list, a provider's fixed name and a count.
They never contain a credential, a device's address, an instance, an entry id or ciphertext.
"""

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from pebbo.pushgateway import fields
from pebbo.pushgateway.grants import Grant, GrantStore
from pebbo.pushgateway.limits import GatewayLimits
from pebbo.pushgateway.providers import (
    PROVIDERS,
    ProviderPush,
    ProviderResult,
    ProviderStatus,
    PushProvider,
)

_log = logging.getLogger("pebbo.pushgateway")


class Outcome(StrEnum):
    """Every answer the gateway gives. Nothing else describes a request to the outside."""

    # The provider took the notification. It may still never arrive, and nobody has read it.
    ACCEPTED = "accepted"
    # This entry was already accepted or is being sent. The provider was not called again.
    DUPLICATE = "duplicate"
    # The provider was unreachable or throttled, also after the gateway's own repeats.
    RETRY = "retry"
    # The device is no longer registered. Its grant is revoked.
    GONE = "gone"
    # The provider will never take this notification.
    REJECTED = "rejected"
    # The notification's lifetime ended before it could be sent.
    EXPIRED = "expired"
    # No valid grant: missing, unknown, expired or revoked. The answer does not say which.
    UNAUTHORIZED = "unauthorized"
    # The grant is for another instance, provider or device.
    FORBIDDEN = "forbidden"
    INVALID = "invalid_request"
    TOO_LARGE = "too_large"
    # The client sent its body too slowly.
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    # Too many requests in work at once.
    BUSY = "busy"
    # The gateway is paused, or the provider is not switched on.
    DISABLED = "disabled"
    # The provider refused the gateway itself. Only the operator can fix this.
    PROVIDER_REFUSED = "provider_refused"
    INTERNAL_ERROR = "internal_error"


@dataclass(frozen=True)
class PushRequest:
    """One notification as a client sent it. Its text form shows no address and no content."""

    instance: str = field(repr=False)
    provider: str
    entry: str = field(repr=False)
    ttl: int
    target: str = field(repr=False)
    ciphertext: bytes = field(repr=False)
    collapse: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class SendResult:
    outcome: Outcome
    # Seconds after which trying again makes sense, where it does.
    retry_after: int | None = None
    # Calls to the provider for this request.
    attempts: int = 0


class Admission:
    """The place of one request of a grant. It must be released when the request is answered."""

    def __init__(self, grant: Grant, received_at: float, release: Callable[[Grant], None]) -> None:
        self.grant = grant
        self.received_at = received_at
        self._release: Callable[[Grant], None] | None = release

    def release(self) -> None:
        release, self._release = self._release, None
        if release is not None:
            release(self.grant)


class PushGateway:
    """A gateway without providers sends nothing: every delivery path is switched on explicitly."""

    def __init__(
        self,
        limits: GatewayLimits | None = None,
        *,
        providers: Mapping[str, PushProvider] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.limits = limits or GatewayLimits()
        self._providers: dict[str, PushProvider] = dict(providers or {})
        if not set(self._providers) <= set(PROVIDERS):
            raise ValueError("Unknown provider")
        self._clock = clock
        self._sleep = sleep
        self.grants = GrantStore(self.limits, clock)
        self._paused = False
        # Per grant: when its current window began and how many requests it has seen.
        self._windows: dict[str, tuple[float, int]] = {}
        self._in_flight_by_grant: dict[str, int] = {}
        self._slots = asyncio.Semaphore(self.limits.max_in_flight)
        self._waiting = 0
        # Hashed entry ids that are being sent or were accepted, with the end of their lifetime.
        self._entries: dict[bytes, float] = {}
        self._last_answer: dict[str, ProviderStatus] = {}

    def __repr__(self) -> str:
        return f"PushGateway(providers={sorted(self._providers)}, paused={self._paused})"

    # Control

    def pause(self) -> None:
        """Stop sending. Requests that are waiting are refused before their next attempt."""
        self._paused = True

    def resume(self) -> None:
        self._paused = False

    def disable(self, provider: str) -> None:
        """Switch a delivery path off. It stays off until a new gateway is built with it."""
        self._providers.pop(provider, None)
        self._last_answer.pop(provider, None)

    def health(self) -> dict[str, object]:
        """A coarse state for monitoring. It calls no provider and counts no households."""
        states = {name: self._provider_state(name) for name in PROVIDERS}
        if self._paused:
            status = "paused"
        elif not self._providers:
            status = "disabled"
        elif any(state in ("failing", "throttled") for state in states.values()):
            status = "degraded"
        else:
            status = "ok"
        return {"status": status, "providers": states}

    def _provider_state(self, name: str) -> str:
        if name not in self._providers:
            return "disabled"
        last = self._last_answer.get(name)
        if last in (ProviderStatus.UNAVAILABLE, ProviderStatus.REFUSED):
            return "failing"
        if last is ProviderStatus.THROTTLED:
            return "throttled"
        return "ready"

    # Requests

    async def submit(self, credential: str, request: PushRequest) -> SendResult:
        """Check and send one notification, for callers inside the process."""
        admission = self.admit(credential)
        if isinstance(admission, SendResult):
            return admission
        try:
            return await self.deliver(admission, request)
        finally:
            admission.release()

    def admit(self, credential: str) -> Admission | SendResult:
        """Check the credential and the grant's limits, before anything of the request is read."""
        if len(credential) > self.limits.max_credential_chars:
            return self._refuse(Outcome.UNAUTHORIZED)
        grant = self.grants.lookup(credential)
        if grant is None:
            return self._refuse(Outcome.UNAUTHORIZED)
        now = self._clock()
        wait = self._count(grant.grant_id, now)
        if wait is not None:
            return self._refuse(Outcome.RATE_LIMITED, wait)
        if self._paused:
            return self._refuse(Outcome.DISABLED)
        in_flight = self._in_flight_by_grant.get(grant.grant_id, 0)
        if in_flight >= self.limits.max_in_flight_per_grant:
            return self._refuse(Outcome.BUSY, 1)
        self._in_flight_by_grant[grant.grant_id] = in_flight + 1
        return Admission(grant, now, self._released)

    def _released(self, grant: Grant) -> None:
        left = self._in_flight_by_grant.get(grant.grant_id, 0) - 1
        if left > 0:
            self._in_flight_by_grant[grant.grant_id] = left
        else:
            self._in_flight_by_grant.pop(grant.grant_id, None)

    def _count(self, grant_id: str, now: float) -> int | None:
        """Count a request of a grant. Returns the seconds to wait when its window is full."""
        window = self.limits.rate_window
        if len(self._windows) > self.limits.max_grants:
            self._windows = {key: seen for key, seen in self._windows.items() if now < seen[0] + window}
        start, seen = self._windows.get(grant_id, (now, 0))
        if now >= start + window:
            start, seen = now, 0
        if seen >= self.limits.rate_limit:
            return self._hint(start + window - now)
        self._windows[grant_id] = (start, seen + 1)
        return None

    async def deliver(self, admission: Admission, request: PushRequest) -> SendResult:
        """Send an admitted request. The lifetime of the notification counts from its admission."""
        grant = admission.grant
        if not self._well_formed(request):
            return self._refuse(Outcome.INVALID)
        if not self.grants.allows(
            grant, instance=request.instance, provider=request.provider, target=request.target
        ):
            return self._refuse(Outcome.FORBIDDEN)
        if self._paused or request.provider not in self._providers:
            return self._refuse(Outcome.DISABLED)
        deadline = admission.received_at + request.ttl
        now = self._clock()
        self._entries = {key: until for key, until in self._entries.items() if now < until}
        entry = self.grants.fingerprint("entry", grant.grant_id, request.entry)
        if entry in self._entries:
            return self._refuse(Outcome.DUPLICATE)
        if len(self._entries) >= self.limits.max_remembered_entries:
            return self._refuse(Outcome.BUSY, 1)
        self._entries[entry] = deadline
        accepted = False
        try:
            result = await self._in_turn(grant, request, deadline)
            accepted = result.outcome is Outcome.ACCEPTED
        finally:
            # Only an accepted entry stays known. Anything else may be sent again.
            if not accepted:
                self._entries.pop(entry, None)
        _log.info(
            "push outcome=%s provider=%s attempts=%d", result.outcome.value, request.provider, result.attempts
        )
        return result

    def _well_formed(self, request: PushRequest) -> bool:
        return (
            fields.is_id(request.instance)
            and request.provider in PROVIDERS
            and fields.is_id(request.entry)
            and fields.is_target(request.target)
            and fields.is_count(request.ttl, self.limits.max_ttl)
            and isinstance(request.ciphertext, bytes)
            and 0 < len(request.ciphertext) <= self.limits.max_ciphertext_bytes
            and (request.collapse is None or fields.is_collapse(request.collapse))
        )

    async def _in_turn(self, grant: Grant, request: PushRequest, deadline: float) -> SendResult:
        """Wait for one of the places in work, for a bounded time and in a bounded queue."""
        if self._slots.locked():
            if self._waiting >= self.limits.max_waiting:
                return SendResult(Outcome.BUSY, 1)
            wait = min(self.limits.max_wait, deadline - self._clock())
            if wait <= 0:
                return SendResult(Outcome.EXPIRED)
            self._waiting += 1
            try:
                await asyncio.wait_for(self._slots.acquire(), wait)
            except TimeoutError:
                return SendResult(Outcome.BUSY, 1)
            finally:
                self._waiting -= 1
        else:
            await self._slots.acquire()
        try:
            return await self._attempts(grant, request, deadline)
        finally:
            self._slots.release()

    def _stopped(self, grant: Grant, request: PushRequest, deadline: float) -> Outcome | None:
        """Why a request must not be sent now, asked again after every wait."""
        if not self.grants.valid(grant):
            return Outcome.UNAUTHORIZED
        if self._paused or request.provider not in self._providers:
            return Outcome.DISABLED
        if self._clock() >= deadline:
            return Outcome.EXPIRED
        return None

    async def _attempts(self, grant: Grant, request: PushRequest, deadline: float) -> SendResult:
        attempts = 0
        delay = self.limits.retry_delay
        while True:
            stopped = self._stopped(grant, request, deadline)
            if stopped is not None:
                return SendResult(stopped, attempts=attempts)
            attempts += 1
            answer = await self._call(request, deadline)
            self._last_answer[request.provider] = answer.status
            if answer.status is ProviderStatus.ACCEPTED:
                return SendResult(Outcome.ACCEPTED, attempts=attempts)
            if answer.status is ProviderStatus.REJECTED:
                return SendResult(Outcome.REJECTED, attempts=attempts)
            if answer.status is ProviderStatus.REFUSED:
                return SendResult(Outcome.PROVIDER_REFUSED, attempts=attempts)
            if answer.status is ProviderStatus.GONE:
                self.grants.revoke(grant.grant_id)
                return SendResult(Outcome.GONE, attempts=attempts)
            # Unreachable or throttled: repeat a few times, but never past the notification's
            # lifetime and never for longer than the gateway is willing to hold a request.
            wait = max(delay, _seconds(answer.retry_after))
            if (
                attempts >= self.limits.max_attempts
                or wait > self.limits.max_retry_delay
                or self._clock() + wait >= deadline
            ):
                return SendResult(Outcome.RETRY, self._hint(wait), attempts)
            await self._sleep(wait)
            delay = min(delay * 2, self.limits.max_retry_delay)

    async def _call(self, request: PushRequest, deadline: float) -> ProviderResult:
        """One attempt. Whatever goes wrong inside the provider counts as unavailable."""
        push = ProviderPush(
            target=request.target,
            ciphertext=request.ciphertext,
            ttl=max(1, math.floor(deadline - self._clock())),
            collapse=request.collapse,
        )
        try:
            async with asyncio.timeout(self.limits.provider_timeout):
                answer = await self._providers[request.provider].send(push)
        except Exception as error:
            # The error's text may contain the address or the content, so only its type is kept.
            _log.warning("push provider=%s failed type=%s", request.provider, type(error).__name__)
            return ProviderResult(ProviderStatus.UNAVAILABLE)
        if not isinstance(answer, ProviderResult) or not isinstance(answer.status, ProviderStatus):
            return ProviderResult(ProviderStatus.UNAVAILABLE)
        return answer

    def _refuse(self, outcome: Outcome, retry_after: int | None = None) -> SendResult:
        _log.info("push outcome=%s", outcome.value)
        return SendResult(outcome, retry_after)

    def _hint(self, seconds: float) -> int:
        return max(1, min(self.limits.max_retry_after, math.ceil(seconds)))


def _seconds(value: float | None) -> float:
    """A provider's wish to wait, as a finite time that is not negative."""
    if value is None or isinstance(value, bool) or not isinstance(value, int | float):
        return 0.0
    if not math.isfinite(value) or value < 0:
        return 0.0
    return float(value)
