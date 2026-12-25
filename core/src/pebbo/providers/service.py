"""The one switch in front of the language model: does this question stay at home?

:meth:`Providers.ask` is called for an answer to a recognised person, before the model at home gets
the question. It answers only if everything holds: the person agreed to a provider that is on, their
limit of the day is not reached, and the question is a hard one with nothing private in it. In every
other case, and whenever anything goes wrong, it says nothing and the model at home answers.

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
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from datetime import time as day_time

from loguru import logger

from pebbo import clock, netguard
from pebbo.instances.peers import SCHEMA as HANDOFFS
from pebbo.providers import wire
from pebbo.providers.privacy import Judgement, judge, wording
from pebbo.providers.storage import FAILED, Consent, Outcome, Provider, ProviderBook
from pebbo.store import Person, Store

# The model at home still has to answer after this, while the person waits.
TIMEOUT_SECONDS = 12.0
# Said after the answer from home when a provider was asked and did not do its part.
NOT_ANSWERED = "Der Anbieter ausser Haus hat nicht geantwortet, das ist meine eigene Antwort."


@dataclass(frozen=True)
class Outside:
    """What came of asking. Without an ``answer`` the model at home answers, with ``note`` after it."""

    answer: str = ""
    note: str = ""


AT_HOME = Outside()


@dataclass(frozen=True)
class Preview:
    """What a question would look like on its way out. Nothing was sent to make it."""

    judgement: Judgement
    url: str
    # The content of the request, exactly as it would be sent.
    content: str
    # Stands for what was shown. A consent names it, so nobody agrees to something else.
    seen: str


def seen(provider: Provider) -> str:
    """Changes with everything about a request that the question itself does not decide."""
    shown = [provider.id, provider.url, wire.content(provider, "").decode("utf-8")]
    return hashlib.sha256(json.dumps(shown).encode("utf-8")).hexdigest()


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
        # Only read here, to know what is written in the handoffs.
        self._handoffs = store.extension(HANDOFFS)
        self._resolve = resolve
        self._tls = tls
        self._timeout = timeout
        # Guards the calls under way and the hosts let through for them. Taken before the store's lock.
        self._lock = threading.Lock()
        self._calls: dict[_Asked, None] = {}
        self._hosts: set[str] = set()

    # Asking ------------------------------------------------------------------

    async def ask(
        self,
        person: Person | None,
        text: str,
        *,
        known: Iterable[str] = (),
        allowed: Callable[[], bool] = lambda: True,
    ) -> Outside:
        """Ask a provider, if this question of this person may leave the home.

        ``person`` is who surely asked, None for a guest or an unclear voice. ``known`` is what the
        integrations said about the home for this turn. ``allowed`` is asked in other threads, right
        before anything is sent and before an answer is used.
        """
        if person is None:
            return AT_HOME
        try:
            asked = self._begin(person.id, text, known, allowed)
        except Exception as error:  # Whatever goes wrong, the question stays at home.
            logger.warning("Could not check whether a question may leave: {}", type(error).__name__)
            return AT_HOME
        if asked is None:
            return AT_HOME
        try:
            return await self._ask(asked)
        except Exception as error:
            logger.warning("Asking the provider failed: {}", type(error).__name__)
            return AT_HOME

    def judge(self, text: str, known: Iterable[str] = ()) -> Judgement:
        """What kind of question this is, with everything Pebbo keeps about the household."""
        from pebbo.calendars.storage import calendar_book
        from pebbo.routines.storage import routine_book

        entries = [memory.text for memory in self.store.all_memories()]
        entries += [reminder.text for reminder in self.store.reminders(pending_only=False)]
        entries += [event.title for event in calendar_book(self.store).events()]
        entries += [source.name for source in calendar_book(self.store).sources()]
        entries += [
            part for routine in routine_book(self.store).routines() for part in (routine.name, routine.text)
        ]
        entries += [device.name for device in self.store.devices()]
        names = [person.name for person in self.store.people()]
        db, lock = self._handoffs
        with lock:
            for name, content in db.execute("SELECT person_name, content FROM handoffs").fetchall():
                names.append(name)
                entries.append(content)
        return judge(text, names, [*entries, *known])

    def _begin(
        self, person_id: int, text: str, known: Iterable[str], allowed: Callable[[], bool]
    ) -> _Asked | None:
        """Check everything and note the request. None if the question stays at home."""
        consent = next((c for c in self.book.consents(person_id) if c.key and self.book.stands(c.mark)), None)
        if consent is None or self.judge(text, known).kind != "hard":
            return None
        with self._lock:
            # Under the lock a withdrawal takes as well, so it either comes first or finds the call.
            number = self.book.begin(consent, start_of_day())
            if number is None:
                return None

            def may_go() -> bool:
                return allowed() and self.book.stands(consent.mark)

            asked = _Asked(consent, number, wire.Call(consent.provider, consent.key, wording(text), may_go))
            self._calls[asked] = None
            self._hosts.add(consent.provider.host)
            netguard.allow((consent.provider.host,))
        return asked

    async def _ask(self, asked: _Asked) -> Outside:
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
            asyncio.to_thread(lambda: call.send(self._resolve, self._tls(), self._timeout))
        )
        # Its result may come when nobody waits any more. An error is not worth a word then.
        work.add_done_callback(lambda done: done.cancelled() or done.exception())
        try:
            if call.stopped:  # Before there was anyone to tell.
                stop()
            await asyncio.wait({work, stopped}, timeout=self._timeout, return_when=asyncio.FIRST_COMPLETED)
            if call.stopped or not call.allowed():
                outcome = "stopped"
            elif not work.done():
                outcome = "timeout"
            else:
                answer, outcome, status = _result(work)
        finally:
            # Also when the person interrupts and this is cancelled.
            stop()
            self._end(asked, time.monotonic() - started, outcome, status)
        if outcome == "answered":
            return Outside(answer=answer)
        return Outside(note=NOT_ANSWERED) if outcome in FAILED else AT_HOME

    def _end(self, asked: _Asked, seconds: float, outcome: Outcome, status: int | None) -> None:
        asked.call.stop()
        with self._lock:
            self._calls.pop(asked, None)
            if not self._calls:
                hosts, self._hosts = self._hosts - self._hosts_of_others(), set()
                if hosts:
                    netguard.revoke(hosts)
        self.book.finish(asked.number, seconds, outcome, status)
        logger.info("Asked the provider at {}: {} after {:.1f} s", asked.call.provider.host, outcome, seconds)

    def _hosts_of_others(self) -> set[str]:
        """Hosts the owner allowed for a calendar or an integration, which stay allowed."""
        from pebbo.calendars.storage import calendar_book
        from pebbo.calendars.sync import allowed_hosts
        from pebbo.tools.mcp import beyond_assist, public_host

        servers = {
            host
            for server in self.store.mcp_servers()
            if (host := public_host(server)) and not beyond_assist(self.store, server)
        }
        return servers | allowed_hosts(calendar_book(self.store))

    # Changing ----------------------------------------------------------------

    def preview(self, provider: Provider, text: str) -> Preview:
        """What would leave the home for this question. Contacts nobody."""
        return Preview(
            judgement=self.judge(text),
            url=provider.url,
            content=wire.content(provider, wording(text)).decode("utf-8"),
            seen=seen(provider),
        )

    def agree(self, provider: Provider, person_id: int, key: str, daily_limit: int) -> None:
        """Store a person's consent, see :meth:`ProviderBook.agree`. Ends what runs under an earlier one."""
        with self._lock:
            self.book.agree(provider, person_id, key, daily_limit)
        self.stop_ended()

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
            ended = [asked for asked in self._calls if not self.book.stands(asked.consent.mark)]
        for asked in ended:
            asked.stop()


@dataclass(eq=False)
class _Asked:
    """A question on its way out."""

    consent: Consent
    number: int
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
