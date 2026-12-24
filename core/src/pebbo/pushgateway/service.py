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
from typing import Literal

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
    # The provider accepted this entry under this grant within its original lifetime.
    DUPLICATE = "duplicate"
    # A call for this entry is still open. Its outcome is unknown.
    PENDING = "pending"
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


BodyError = Literal[Outcome.INVALID, Outcome.TOO_LARGE, Outcome.TIMEOUT]
BodyReader = Callable[[], Awaitable[PushRequest | BodyError]]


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
        self._slots = asyncio.Semaphore(self.limits.max_in_flight)
        self._waiting = 0
        # Only completed attempts can be forgotten by time alone.
        self._pending: set[bytes] = set()
        self._accepted: dict[bytes, float] = {}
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

    async def submit(self, credential: str, request: PushRequest | BodyReader) -> SendResult:
        """Reserve one place for the entire request, including reading a streamed body."""
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            # Deliver a pending cancellation before a reader can catch it. The count
            # alone can also reflect a cancellation the caller has already handled.
            await asyncio.sleep(0)
        if len(credential) > self.limits.max_credential_chars:
            return self._refuse(Outcome.UNAUTHORIZED)
        grant = self.grants.lookup(credential)
        if grant is None:
            return self._refuse(Outcome.UNAUTHORIZED)
        now = self._clock()
        wait = self._count(grant, now)
        if wait is not None:
            return self._refuse(Outcome.RATE_LIMITED, wait)
        if self._paused or grant.provider not in self._providers:
            return self._refuse(Outcome.DISABLED)
        if grant.state.in_flight >= self.limits.max_in_flight_per_grant:
            return self._refuse(Outcome.BUSY, 1)
        # The actual TTL of a streamed request is known only after the body arrives.
        ttl = request.ttl if isinstance(request, PushRequest) else self.limits.max_ttl
        if not fields.is_count(ttl, self.limits.max_ttl):
            return self._refuse(Outcome.INVALID)
        queued = self._slots.locked()
        if queued and self._waiting >= self.limits.max_waiting:
            return self._refuse(Outcome.BUSY, 1)
        acquired = False
        grant.state.in_flight += 1
        try:
            if queued:
                end, on_timeout = self._first_deadline(grant, now + ttl, self.limits.max_wait, Outcome.BUSY)
                self._waiting += 1
                try:
                    async with asyncio.timeout(end - self._clock()):
                        await self._slots.acquire()
                        acquired = True
                except TimeoutError:
                    pass
                finally:
                    self._waiting -= 1
                if grant.state.revoked:
                    return self._refuse(Outcome.UNAUTHORIZED)
                # A waiter can resume before the event loop runs its overdue timeout callback.
                if not acquired or self._clock() >= end:
                    return self._refuse(on_timeout, 1 if on_timeout is Outcome.BUSY else None)
            else:
                await self._slots.acquire()
                acquired = True
            if not isinstance(request, PushRequest):
                body = await self._read_body(grant, request, now + ttl)
                if isinstance(body, Outcome):
                    return self._refuse(body)
                request = body
            if not self._well_formed(request):
                return self._refuse(Outcome.INVALID)
            return await self._deliver(grant, request, now + request.ttl)
        finally:
            if acquired:
                self._slots.release()
            grant.state.in_flight -= 1

    def _first_deadline(
        self, grant: Grant, deadline: float, timeout: float, outcome: Outcome
    ) -> tuple[float, Outcome]:
        """Choose the result before waiting. Cleanup may run past several deadlines."""
        return min(
            (grant.expires_at, Outcome.UNAUTHORIZED),
            (deadline, Outcome.EXPIRED),
            (self._clock() + timeout, outcome),
            key=lambda pair: pair[0],
        )

    async def _read_body(self, grant: Grant, read: BodyReader, deadline: float) -> PushRequest | Outcome:
        """Only the service can issue a send result. Readers supply a request or a read error."""
        stopped = self._stopped(grant, deadline)
        if stopped is not None:
            return stopped
        end, on_timeout = self._first_deadline(grant, deadline, self.limits.body_timeout, Outcome.TIMEOUT)
        timer = asyncio.timeout(end - self._clock())
        task = asyncio.current_task()
        previous = task.cancelling() if task is not None else 0

        def check_cancellation() -> None:
            # asyncio.timeout removes its own cancellation on exit. A reader's cleanup
            # can mask an additional cancellation by raising or even returning a request.
            if task is not None and task.cancelling() > previous:
                raise asyncio.CancelledError from None

        try:
            async with timer:
                body = await read()
        except Exception:
            check_cancellation()
            if not timer.expired():
                raise
            return on_timeout
        check_cancellation()
        # The event loop's timer can fire before the injected clock advances.
        if timer.expired() or self._clock() >= end:
            return on_timeout
        stopped = self._stopped(grant, deadline)
        if stopped is not None:
            return stopped
        if isinstance(body, PushRequest) or body is Outcome.TOO_LARGE or body is Outcome.TIMEOUT:
            return body
        return Outcome.INVALID

    def _count(self, grant: Grant, now: float) -> int | None:
        """Count a request of a grant. Returns the seconds to wait when its window is full."""
        usage = grant.state
        if now >= usage.window_end:
            usage.window_end = now + self.limits.rate_window
            usage.requests = 0
        if usage.requests >= self.limits.rate_limit:
            return self._hint(usage.window_end - now)
        usage.requests += 1
        return None

    async def _deliver(self, grant: Grant, request: PushRequest, deadline: float) -> SendResult:
        """Check again after reading, before disclosing even a previous acceptance."""
        stopped = self._stopped(grant, deadline)
        if stopped is not None:
            return self._refuse(stopped)
        if not self.grants.allows(
            grant, instance=request.instance, provider=request.provider, target=request.target
        ):
            return self._refuse(Outcome.FORBIDDEN)
        now = self._clock()
        self._accepted = {key: until for key, until in self._accepted.items() if now < until}
        entry = self.grants.fingerprint("entry", grant.grant_id, request.entry)
        if entry in self._pending:
            return self._refuse(Outcome.PENDING, 1)
        if entry in self._accepted:
            return self._refuse(Outcome.DUPLICATE)
        if len(self._pending) + len(self._accepted) >= self.limits.max_remembered_entries:
            return self._refuse(Outcome.BUSY, 1)
        self._pending.add(entry)
        try:
            result = await self._attempts(grant, request, deadline)
        finally:
            self._pending.remove(entry)
        if result.outcome is Outcome.ACCEPTED and self._clock() < deadline:
            self._accepted[entry] = deadline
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

    def _stopped(self, grant: Grant, deadline: float) -> Outcome | None:
        """Why a request must not be sent now, asked again after every wait."""
        if not self.grants.valid(grant):
            return Outcome.UNAUTHORIZED
        if self._paused or grant.provider not in self._providers:
            return Outcome.DISABLED
        if self._clock() >= deadline:
            return Outcome.EXPIRED
        return None

    async def _attempts(self, grant: Grant, request: PushRequest, deadline: float) -> SendResult:
        attempts = 0
        delay = self.limits.retry_delay
        while True:
            stopped = self._stopped(grant, deadline)
            if stopped is not None:
                return SendResult(stopped, attempts=attempts)
            remaining = deadline - self._clock()
            if remaining <= 0:
                return SendResult(Outcome.EXPIRED, attempts=attempts)
            attempts += 1
            answer = await self._call(request, remaining)
            self._last_answer[request.provider] = answer.status
            # A call already made cannot be recalled, but its result is grant-scoped.
            if not self.grants.valid(grant):
                return SendResult(Outcome.UNAUTHORIZED, attempts=attempts)
            if answer.status is ProviderStatus.ACCEPTED:
                return SendResult(Outcome.ACCEPTED, attempts=attempts)
            if answer.status is ProviderStatus.REJECTED:
                return SendResult(Outcome.REJECTED, attempts=attempts)
            if answer.status is ProviderStatus.REFUSED:
                return SendResult(Outcome.PROVIDER_REFUSED, attempts=attempts)
            if answer.status is ProviderStatus.GONE:
                self.grants.revoke(grant.grant_id)
                return SendResult(Outcome.GONE, attempts=attempts)
            if self._paused or request.provider not in self._providers:
                return SendResult(Outcome.DISABLED, attempts=attempts)
            # Unreachable or throttled: repeat a few times, but never past the notification's
            # lifetime and never for longer than the gateway is willing to hold a request.
            wait = max(delay, _seconds(answer.retry_after))
            if (
                attempts >= self.limits.max_attempts
                or wait > self.limits.max_retry_delay
                or self._clock() + wait >= min(deadline, grant.expires_at)
            ):
                return SendResult(Outcome.RETRY, self._hint(wait), attempts)
            await self._sleep(wait)
            delay = min(delay * 2, self.limits.max_retry_delay)

    async def _call(self, request: PushRequest, remaining: float) -> ProviderResult:
        """One attempt. Whatever goes wrong inside the provider counts as unavailable."""
        push = ProviderPush(
            target=request.target,
            ciphertext=request.ciphertext,
            ttl=max(1, math.floor(remaining)),
            collapse=request.collapse,
        )
        try:
            async with asyncio.timeout(min(remaining, self.limits.provider_timeout)):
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
    # Python integers are finite but need not fit in a float. Compare them directly.
    if value < 0 or (isinstance(value, float) and not math.isfinite(value)):
        return 0.0
    return value
