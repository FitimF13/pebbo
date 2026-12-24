"""Stand-ins for push providers. They contact nothing and exist for local tests only."""

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable

from pebbo.pushgateway.limits import GatewayLimits
from pebbo.pushgateway.providers import PROVIDERS, ProviderPush, ProviderResult, ProviderStatus
from pebbo.pushgateway.service import PushGateway


class FakeProvider:
    """A provider that answers what a test told it to, and accepts otherwise."""

    def __init__(self) -> None:
        # What the stand-in was asked to send, in order. Synthetic data only.
        self.received: list[ProviderPush] = []
        self._answers: deque[ProviderResult | Exception] = deque()
        # While set, ``send`` waits here, as a slow provider would.
        self.hold: asyncio.Event | None = None
        # Called at the start of every attempt.
        self.on_send: Callable[[], None] | None = None

    def __repr__(self) -> str:
        return f"FakeProvider(received={len(self.received)})"

    def answer(self, *answers: ProviderResult | ProviderStatus | Exception) -> None:
        """Queue the answers to the next calls. An exception is raised instead of returned."""
        for answer in answers:
            self._answers.append(ProviderResult(answer) if isinstance(answer, ProviderStatus) else answer)

    async def send(self, push: ProviderPush) -> ProviderResult:
        self.received.append(push)
        if self.on_send is not None:
            self.on_send()
        if self.hold is not None:
            await self.hold.wait()
        if not self._answers:
            return ProviderResult(ProviderStatus.ACCEPTED)
        answer = self._answers.popleft()
        if isinstance(answer, Exception):
            raise answer
        return answer


def local_test_gateway(
    limits: GatewayLimits | None = None,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> tuple[PushGateway, dict[str, FakeProvider]]:
    """A gateway whose providers are all stand-ins. It still has no grants: issue them explicitly."""
    fakes = {name: FakeProvider() for name in PROVIDERS}
    return PushGateway(limits, providers=fakes, clock=clock, sleep=sleep), fakes
