"""The one switch in front of the language model: does this question stay at home?

:meth:`Providers.ask` is called for an answer to a recognised person, before the model at home gets
the question. It answers only if everything holds: the person agreed to a provider that is on, their
limit of the day is not reached, they ask for a provider in this very sentence, and nothing private is
in it. Whoever turned on the second switch does not have to ask for it when the question is a hard one.
In every other case, and whenever anything goes wrong, the model at home answers.

Choosing tools, memory, reminders, summaries, voices and devices never come here. The runtime network
guard lets a provider's host through only while a question is on its way to it.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import ssl
import threading
import time
import weakref
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from datetime import time as day_time
from typing import Protocol

from loguru import logger

from pebbo import clock, netguard
from pebbo.providers import wire
from pebbo.providers.foreign import usable
from pebbo.providers.privacy import Judgement, asked_outside, judge, wording
from pebbo.providers.storage import FAILED, Consent, Outcome, Provider, ProviderBook
from pebbo.store import Person, Store

# The model at home still has to answer after this, while the person waits.
TIMEOUT_SECONDS = 12.0
# Said after the answer from home when a provider was asked and did not do its part.
NOT_ANSWERED = "Der Anbieter ausser Haus hat keine brauchbare Antwort gegeben, das ist meine eigene."
# Said after the answer from home when the person asked for a provider and nothing was sent.
STAYED = "Diese Frage habe ich zu Hause behalten."


@dataclass(frozen=True)
class Outside:
    """What came of asking. Without an ``answer`` the model at home answers, with ``note`` after it."""

    answer: str = ""
    note: str = ""


AT_HOME = Outside()


class HomeDevices(Protocol):
    """Knows the home, such as :class:`pebbo.tools.mcp.McpTools`."""

    async def everything_at_home(self) -> list[str] | None:
        """The names of all devices, rooms and integrations, or None without a current list."""


@dataclass(frozen=True)
class Preview:
    """What a question would look like on its way out. Nothing was sent to make it."""

    judgement: Judgement
    # Whether it would go if the person asks for a provider in the sentence, and without that if they
    # turned on the second switch.
    on_request: bool
    by_itself: bool
    url: str
    # The content of the request, exactly as it would be sent.
    content: str
    # Stands for what was shown. A consent names it, so nobody agrees to something else.
    seen: str


def seen(provider: Provider) -> str:
    """Changes with everything about a request that the question itself does not decide."""
    shown = [provider.id, provider.url, wire.content(provider, "").decode("utf-8")]
    return hashlib.sha256(json.dumps(shown).encode("utf-8")).hexdigest()


def may_go(judgement: Judgement, *, on_request: bool) -> bool:
    """Whether a question may leave: a hard one, or on request anything not private with a meaning."""
    if on_request:
        return judgement.kind != "private" and judgement.reason != "vague"
    return judgement.kind == "hard"


def start_of_day() -> float:
    return datetime.combine(clock.now().date(), day_time(), clock.timezone()).timestamp()


class Providers:
    """The providers of one instance. Everything that asks one or changes a consent goes through here."""

    def __init__(
        self,
        store: Store,
        *,
        resolve: wire.Resolve = wire.public_addresses,
        tls: Callable[[], ssl.SSLContext] = ssl.create_default_context,
        timeout: float = TIMEOUT_SECONDS,
    ) -> None:
        self.store = store
        self.book = ProviderBook(store)
        # Where the names of the home's devices come from.
        self.home: HomeDevices | None = None
        self._resolve = resolve
        self._tls = tls
        self._timeout = timeout
        # Guards the calls under way and the hosts let through for them. Taken before the store's lock.
        self._lock = threading.Lock()
        self._calls: dict[_Asked, None] = {}
        self._hosts: set[str] = set()

    # Asking ------------------------------------------------------------------

    async def ask(
        self, person: Person | None, text: str, *, allowed: Callable[[], bool] = lambda: True
    ) -> Outside:
        """Ask a provider, if this question of this person may leave the home.

        ``person`` is who surely asked, None for a guest or an unclear voice. ``allowed`` is asked in
        other threads, right before anything is sent and before an answer is used.
        """
        if person is None:
            return AT_HOME
        # Only for someone who agreed: nobody else hears a word about providers.
        stays = AT_HOME
        # The person waits for all of it, also for the list of the devices.
        until = time.monotonic() + self._timeout
        try:
            question = asked_outside(text)
            consent = self._consent(person.id, by_itself=question is None)
            if consent is None:
                return AT_HOME
            if question is not None:
                stays = Outside(note=STAYED)
            judgement = await asyncio.wait_for(self.judge(text), self._timeout)
            seconds = until - time.monotonic()
            if seconds <= 0 or not may_go(judgement, on_request=question is not None):
                return stays
            asked = self._begin(consent, question or wording(text), question is None, allowed)
        except Exception as error:  # Whatever goes wrong, the question stays at home.
            logger.warning("Could not check whether a question may leave: {}", type(error).__name__)
            return stays
        if asked is None:
            return stays
        try:
            return await self._ask(asked, seconds)
        except Exception as error:
            logger.warning("Asking the provider failed: {}", type(error).__name__)
            return AT_HOME

    async def judge(self, text: str) -> Judgement:
        """What kind of question this is, with everything Pebbo keeps about the household and the home."""
        judgement = self._judge(text, ())
        if judgement.kind == "private":
            return judgement  # Without waiting for the devices.
        devices = await self._devices()
        return Judgement("private", "devices") if devices is None else self._judge(text, devices)

    async def _devices(self) -> list[str] | None:
        """All devices of the home, also those this person may not see. None if they are not known."""
        if self.home is not None:
            return await self.home.everything_at_home()
        return None if any(server.enabled for server in self.store.mcp_servers()) else []

    def _judge(self, text: str, devices: Sequence[str]) -> Judgement:
        from pebbo.calendars.storage import calendar_book
        from pebbo.instances.peers import known_by_handoffs
        from pebbo.models_router import computer_names
        from pebbo.routines.storage import routine_book

        store = self.store
        names = [person.name for person in store.people()]
        names += [claim.claimed_name for claim in store.voice_claims()]
        entries = [memory.text for memory in store.all_memories()]
        entries += [reminder.text for reminder in store.reminders(pending_only=False)]
        entries += [event.title for event in calendar_book(store).events()]
        entries += [source.name for source in calendar_book(store).sources()]
        entries += [
            part for routine in routine_book(store).routines() for part in (routine.name, routine.text)
        ]
        entries += [device.name for device in store.devices()]
        entries += [phone.name for phone in store.phones()]
        entries += [server.name for server in store.mcp_servers()]
        entries += computer_names(store)
        people, texts = known_by_handoffs(store)
        return judge(text, [*names, *people], [*entries, *texts, *devices])

    def _consent(self, person_id: int, *, by_itself: bool) -> Consent | None:
        """The person's first consent that holds for a question they asked to send, or for any."""
        consents = self.book.consents(person_id)
        return next((c for c in consents if c.key and self.book.stands(c.mark, by_itself)), None)

    def _begin(
        self, consent: Consent, question: str, by_itself: bool, allowed: Callable[[], bool]
    ) -> _Asked | None:
        """Note the request. None if the consent has ended or the limit of the day is reached."""
        with self._lock:
            # Under the lock a withdrawal takes as well, so it either comes first or finds the call.
            number = self.book.begin(consent, start_of_day(), by_itself)
            if number is None:
                return None

            def still_holds() -> bool:
                return allowed() and self.book.stands(consent.mark, by_itself)

            asked = _Asked(
                consent, number, by_itself, wire.Call(consent.provider, consent.key, question, still_holds)
            )
            self._calls[asked] = None
            self._hosts.add(consent.provider.host)
            netguard.allow((consent.provider.host,))
        return asked

    async def _ask(self, asked: _Asked, seconds: float) -> Outside:
        call, started = asked.call, time.monotonic()
        loop = asyncio.get_running_loop()
        stopped = loop.create_future()

        def stop() -> None:
            if not stopped.done():
                stopped.set_result(None)

        asked.on_stop = lambda: loop.call_soon_threadsafe(stop)
        outcome: Outcome = "stopped"
        status: int | None = None
        answer = ""
        work = asyncio.ensure_future(
            asyncio.to_thread(lambda: call.send(self._resolve, self._tls(), seconds))
        )
        # Its result may come when nobody waits any more. An error is not worth a word then.
        work.add_done_callback(lambda done: done.cancelled() or done.exception())
        try:
            if call.stopped:  # Before there was anyone to tell.
                stop()
            await asyncio.wait({work, stopped}, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
            if call.stopped or not call.allowed():
                outcome = "stopped"
            elif not work.done():
                outcome = "timeout"
            else:
                answer, outcome, status = _result(work)
                if outcome == "answered" and not (answer := usable(answer)):
                    outcome = "empty"
        finally:
            # Also when the person interrupts and this is cancelled.
            stop()
            self._end(asked, time.monotonic() - started, outcome, status)
        if outcome == "answered":
            return Outside(answer=answer)
        return Outside(note=NOT_ANSWERED) if outcome in FAILED else AT_HOME

    def _end(self, asked: _Asked, seconds: float, outcome: Outcome, status: int | None) -> None:
        asked.call.stop()
        try:
            with self._lock:
                self._calls.pop(asked, None)
                if not self._calls:
                    hosts, self._hosts = self._hosts - self._hosts_of_others(), set()
                    if hosts:
                        netguard.revoke(hosts)
        finally:
            self.book.finish(asked.number, seconds, outcome, status)
        logger.info("Asked the provider at {}: {} after {:.1f} s", asked.call.provider.host, outcome, seconds)

    def _hosts_of_others(self) -> set[str]:
        """Hosts the owner allowed for a calendar or an integration, which stay allowed.

        Empty if that cannot be found out. Then the host is closed for them as well, until they are
        changed or Pebbo starts again.
        """
        from pebbo.calendars.storage import calendar_book
        from pebbo.calendars.sync import allowed_hosts
        from pebbo.tools.mcp import wanted_public_hosts

        try:
            return wanted_public_hosts(self.store) | allowed_hosts(calendar_book(self.store))
        except Exception as error:
            logger.warning("Could not read who else needs the host: {}", type(error).__name__)
            return set()

    # Changing ----------------------------------------------------------------

    async def preview(self, provider: Provider, text: str) -> Preview:
        """What would leave the home for this question. Contacts no provider."""
        question = asked_outside(text) or wording(text)
        judgement = await self.judge(text)
        on_request = may_go(judgement, on_request=True)
        by_itself = may_go(judgement, on_request=False)
        if on_request and not (asked_outside(text) or asked_outside(f"Frag draussen, {question}")):
            on_request, judgement = False, Judgement(judgement.kind, "form")
        return Preview(
            judgement=judgement,
            on_request=on_request,
            by_itself=by_itself,
            url=provider.url,
            content=wire.content(provider, question).decode("utf-8"),
            seen=seen(provider),
        )

    def agree(
        self, provider: Provider, person_id: int, key: str, daily_limit: int, by_itself: bool = False
    ) -> None:
        """Store a person's consent, see :meth:`ProviderBook.agree`. Ends what runs under an earlier one."""
        with self._lock:
            self.book.agree(provider, person_id, key, daily_limit, by_itself)
        self.stop_ended()

    def let_go_by_itself(self, provider_id: int, person_id: int, by_itself: bool) -> bool:
        """Turn the second switch of a consent on or off. Off cuts off a question that went by itself."""
        with self._lock:
            found = self.book.let_go_by_itself(provider_id, person_id, by_itself)
        self.stop_ended()
        return found

    def withdraw(self, provider_id: int, person_id: int) -> bool:
        """Take a consent back and delete its key. A question under way is cut off."""
        with self._lock:
            found = self.book.withdraw(provider_id, person_id)
        self.stop_ended()
        return found

    def switch(self, provider_id: int, enabled: bool) -> None:
        with self._lock:
            self.book.switch(provider_id, enabled)
        self.stop_ended()

    def remove(self, provider_id: int) -> bool:
        with self._lock:
            found = self.book.remove(provider_id)
        self.stop_ended()
        return found

    def stop_ended(self) -> None:
        """Cut off every question whose consent does not hold any more, for example with its person."""
        with self._lock:
            ended = [
                asked for asked in self._calls if not self.book.stands(asked.consent.mark, asked.by_itself)
            ]
        for asked in ended:
            asked.stop()


@dataclass(eq=False)
class _Asked:
    """A question on its way out."""

    consent: Consent
    number: int
    # Nobody asked for a provider in that sentence.
    by_itself: bool
    call: wire.Call
    on_stop: Callable[[], object] = lambda: None

    def stop(self) -> None:
        self.call.stop()
        with contextlib.suppress(RuntimeError):  # The event loop is closed, so nobody waits.
            self.on_stop()


def _result(work: asyncio.Future[str]) -> tuple[str, Outcome, int | None]:
    error = work.exception()
    if error is None:
        return work.result(), "answered", None
    if isinstance(error, PermissionError) and not error.errno:
        return "", "stopped", None
    if isinstance(error, wire.BadStatus):
        return "", "error", error.status
    if isinstance(error, wire.Declined):
        return "", "refused", None
    if isinstance(error, wire.Empty):
        return "", "empty", None
    return "", "timeout" if isinstance(error, TimeoutError) else "error", None


_instances: weakref.WeakKeyDictionary[Store, Providers] = weakref.WeakKeyDictionary()
_instances_lock = threading.Lock()


def providers_for(store: Store) -> Providers:
    """The providers of the instance that owns this database, shared by everyone who asks."""
    with _instances_lock:
        providers = _instances.get(store)
        if providers is None:
            providers = _instances[store] = Providers(store)
        return providers


def use_providers(store: Store, providers: Providers) -> Providers:
    """Make ``providers`` the ones of this database, for example with a stand-in for the network."""
    with _instances_lock:
        _instances[store] = providers
    return providers
