"""Running routines: triggers, conditions, actions, cooldowns and the run log.

The engine needs no language model. Triggers are checked by :class:`RoutineScheduler`,
which runs in the core next to the reminder scheduler. Device states come from
:class:`StateSource` objects, for example a Home Assistant connector, which call
:meth:`RoutineScheduler.add_state_source` once they are connected.
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol, cast

from loguru import logger

from pebbo import clock
from pebbo.languages import Phrase, capitalised, joined, within
from pebbo.presence import PresenceEvent, PresenceService, presence_for
from pebbo.reminders import NotHeardError
from pebbo.routines.model import Names, describe_action, describe_condition, describe_trigger
from pebbo.routines.schedule import occurrence
from pebbo.routines.storage import (
    INTERRUPTED,
    SAYING,
    Routine,
    RoutineBook,
    RoutineRun,
    RunResult,
    result_of,
    routine_book,
)
from pebbo.store import Person, Store
from pebbo.tools.registry import ToolContext, ToolRegistry

# Says a text in every connected conversation and returns whether it was heard in one. NotHeardError if it
# was said, but nobody can have heard all of it.
Speak = Callable[[str, Callable[[], bool]], Awaitable[bool]]
# A draft nobody said yes to is removed after this long. Its question is stale much earlier.
DRAFT_SECONDS = 60 * 60
NOT_APPROVED = Phrase("der Besitzer die Routine freigegeben hat", "the owner has approved the routine")
CHANGED = Phrase(
    "die Geräte dieselben sind wie beim Beibringen", "the devices are the same as when it was taught"
)
SERVER_NEWER = Phrase(
    "Der Server ist neuer als die Routine. Prüfe das Gerät und den Schritt.",
    "The server is newer than the routine. Check the device and the step.",
)
SERVER_UNCLEAR = Phrase(
    "Der Server ist nicht eindeutig. Verbinde die passenden Server erneut, um ihre "
    "Werkzeuge zu prüfen. Bleibt der Name mehrdeutig, gib den Servern unterschiedliche Namen.",
    "It is not clear which server is meant. Connect the matching servers again to check their "
    "tools. If the name stays ambiguous, give the servers different names.",
)


@dataclass(frozen=True)
class StateChange:
    """A device changed its state, for example ``light.wohnzimmer`` from ``off`` to ``on``."""

    entity: str
    old: str | None
    new: str | None


class StateSource(Protocol):
    """Where device states come from, for example Home Assistant.

    ``get_state`` returns ``None`` for an entity the source does not know. The source calls
    every subscribed listener when a state changes; listeners may be called from any thread.
    """

    async def get_state(self, entity: str) -> str | None: ...

    def subscribe(self, listener: Callable[[StateChange], None]) -> None: ...


_SERVICE = "state sources"
_sources_lock = threading.Lock()


def state_sources(store: Store) -> list[StateSource]:
    """The device state sources of the Pebbo instance that owns this database.

    Shared by the scheduler and the teaching tools, so a dry run sees the same states.
    """
    with _sources_lock:
        return cast(list[StateSource], store.services.setdefault(_SERVICE, []))


def approved(store: Store, routine: Routine) -> bool:
    """Whether a routine that needs the owner has the approval of someone who still is the owner."""
    if not routine.needs_owner:
        return True
    approver = store.person(routine.approved_by) if routine.approved_by is not None else None
    return approver is not None and approver.role == "owner"


@dataclass(frozen=True)
class Firing:
    """What made a routine start."""

    text: str
    person_id: int | None = None
    # Whether the clock alone started it: a time, sunrise or sunset. An owner's approval of a
    # routine covers only such runs, see ``Approvals._routine_covers``.
    by_clock: bool = False
    # Whose voice made it start, see ``ToolContext.voices``.
    voices: list[dict[int, int]] = field(default_factory=list)


@dataclass
class _Outcome:
    conditions: list[dict[str, Any]] = field(default_factory=list)
    # The voices that let the routine run: the one that started it, and those of each condition.
    voices: list[dict[int, int]] = field(default_factory=list)
    actions: list[dict[str, Any]] = field(default_factory=list)
    # Once it was logged. Words may still be being said then.
    run: RoutineRun | None = None


class RoutineEngine:
    """Checks the conditions of a routine and carries out its actions."""

    def __init__(
        self,
        store: Store,
        registry: ToolRegistry,
        speak: Speak | None = None,
        presence: PresenceService | None = None,
        sources: Sequence[StateSource] | None = None,
    ) -> None:
        self.store = store
        self.book: RoutineBook = routine_book(store)
        self.registry = registry
        self.speak = speak
        self.presence = presence or presence_for(store)
        self.sources: list[StateSource] = state_sources(store) if sources is None else list(sources)
        # What is being said. Nobody waits for it.
        self._saying: set[asyncio.Task[None]] = set()

    async def stop(self) -> None:
        """Nothing more is said, and the run log says so."""
        saying = list(self._saying)
        for task in saying:
            task.cancel()
        await asyncio.gather(*saying, return_exceptions=True)

    async def device_state(self, entity: str) -> str | None:
        for source in self.sources:
            try:
                state = await source.get_state(entity)
            except Exception:
                logger.exception("Could not read the state of {}", entity)
                continue
            if state is not None:
                return state
        return None

    async def check(self, condition: dict[str, Any], moment: datetime) -> bool:
        kind = condition["type"]
        if kind == "weekday":
            return not condition.get("days") or moment.weekday() in condition["days"]
        if kind == "time_window":
            start = datetime.strptime(condition["from"], "%H:%M").time()
            end = datetime.strptime(condition["to"], "%H:%M").time()
            return clock.in_window(moment, start, end)
        if kind == "quiet_hours":
            return clock.in_quiet_hours(moment)
        if kind == "outside_quiet_hours":
            return not clock.in_quiet_hours(moment)
        if kind == "person_home":
            return self.presence.is_near(int(condition["who"]))
        if kind == "person_away":
            return self.presence.status(int(condition["who"])) == "away"
        if kind == "nobody_home":
            people = [person.id for person in self.store.people()]
            away = all(self.presence.status(person_id) == "away" for person_id in people)
            return away and not self.presence.near_people()
        if kind == "nobody_else_home":
            near = self.presence.near_people()
            others = [person.id for person in self.store.people() if person.id not in near]
            return len(near) <= 1 and all(self.presence.status(other) == "away" for other in others)
        if kind == "someone_home":
            return bool(self.presence.near_people())
        if kind == "device_state":
            state = await self.device_state(condition["entity"])
            return state is not None and state.lower() == str(condition["state"]).lower()
        return False

    def _not_known(self, condition: dict[str, Any], names: Names) -> str:
        """Whose unknown presence keeps a condition from being met, for the run log, or "".

        Unknown is neither at home nor away: after a start, or without a voice Pebbo can recognise.
        """
        if names.lost(condition.get("who")):
            return ""
        # How many people may be near without deciding the condition by that.
        near = {"someone_home": 0, "nobody_home": 0, "nobody_else_home": 1}
        if condition["type"] in ("person_home", "person_away"):
            people = [int(condition["who"])]
        elif len(self.presence.near_people()) <= near.get(condition["type"], -1):
            people = [person.id for person in self.store.people()]
        else:
            return ""
        unknown = [names.subject(who) for who in people if self.presence.status(who) == "unknown"]
        at_home = Phrase("ob {name} da {verb}", "whether {name} {verb} at home")
        verbs = {True: Phrase("bist", "are"), False: Phrase("ist", "is")}
        whether = [at_home.fill(name=name, verb=verbs[addressed]) for name, addressed in unknown]
        if not whether:
            return ""
        not_known = Phrase(" ({whether}, weiss ich gerade nicht)", " (I don't know right now {whether})")
        return not_known.fill(whether=joined(", ", whether))

    def _heard(self, condition: dict[str, Any]) -> dict[int, int] | None:
        """The voices that each fulfil a condition about people at home on their own, with their
        epochs, or ``None`` for any other condition.

        Ask before checking the condition. Whoever is heard in between is then not among them, and
        without any voice the condition counts as one whose voices are gone.
        """
        if condition["type"] == "someone_home":
            return self.presence.near_voices()
        if condition["type"] == "person_home":
            near, who = self.presence.near_voices(), int(condition["who"])
            return {who: near[who]} if who in near else {}
        return None

    def runner(self, routine: Routine) -> Person | None:
        """Whose permissions the actions use: the approving owner, otherwise the person who taught it."""
        if routine.approved_by is not None:
            approver = self.store.person(routine.approved_by)
            if approver is not None and approver.role == "owner":
                return approver
        return self.store.person(routine.person_id)

    async def fire(
        self, routine: Routine, firing: Firing, moment: datetime | None = None
    ) -> RoutineRun | None:
        """Run a routine because its trigger fired, respecting its cooldown and daily limit.

        ``routine`` is the version whose trigger fired. Returns ``None`` if it was changed, deleted
        or replaced since: a start is never passed on, also not to a routine with the same number
        and time or to one that was approved again.
        """
        moment = moment or clock.now()
        stamp = moment.timestamp()
        # Read it again: an earlier event in the same check may just have run it, and someone may
        # have changed it while an earlier routine ran.
        current = self._unchanged(routine)
        if current is None or current.status != "active":
            return None
        routine, started_by = current, within(firing.text, self.store.language)
        acted = self.book.acted(routine.id, stamp)
        if acted and stamp - max(acted) < routine.cooldown_minutes * 60:
            return self.book.record_run(routine, started_by, [], [], "cooldown", started_at=stamp)
        midnight = moment.replace(hour=0, minute=0, second=0, microsecond=0)
        if sum(at >= midnight.timestamp() for at in acted) >= routine.daily_limit:
            return self.book.record_run(routine, started_by, [], [], "limit", started_at=stamp)
        return await self.run(routine, firing, moment)

    def _unchanged(self, routine: Routine) -> Routine | None:
        """The routine as it is stored now, if it still is this version."""
        current = self.book.routine(routine.id)
        return current if current is not None and current.version == routine.version else None

    async def run(
        self, routine: Routine, firing: Firing, moment: datetime | None = None, *, dry_run: bool = False
    ) -> RoutineRun | None:
        """Check the conditions and act, or with ``dry_run`` only show what would happen.

        Returns ``None`` if the routine was changed, deleted or replaced during the checks. Then
        it does nothing. Also if it was deleted or replaced while it acted: its run is then not
        logged, and neither is it for the routine that has its number now.
        """
        moment = moment or clock.now()
        # What the log says is stored, so it stays in the language it was written in.
        language, trigger = self.store.language, within(firing.text, self.store.language)
        outcome = _Outcome(voices=list(firing.voices))
        met = True
        conditions = routine.conditions
        # Whoever left was the last one only if nobody else may still be there. Whoever came was the
        # first one only if nobody else may have been there.
        if alone := {"last": "nobody_home", "first": "nobody_else_home"}.get(str(routine.trigger.get("who"))):
            conditions = [*conditions, {"type": alone}]
        for condition in conditions:
            heard = self._heard(condition)
            if heard is not None:
                outcome.voices.append(heard)
            ok = await self.check(condition, moment)
            # Read after the check: the number may just have become someone else's.
            lost = self.book.lost_people(routine)
            names = Names(self.store, self.store.person(routine.person_id), lost)
            ok = ok and condition.get("who") not in lost
            text = describe_condition(condition, names) + ("" if ok else self._not_known(condition, names))
            outcome.conditions.append({"text": within(text, language), "ok": ok})
            met = met and ok
        # A draft has no permission yet, so its dry run shows what it would do with one.
        saved = not dry_run or routine.status != "draft"
        missing = await self._missing_permission(routine) if met and saved else ""
        if missing:
            outcome.conditions.append({"text": within(missing, language), "ok": False})
            met = False
        # The people first, the routine after them. It goes with the person who taught it and loses its
        # approval with the owner who gave it. If both still stand, nobody else has their number.
        person, teacher = self.runner(routine), self.store.person(routine.person_id)
        current = self._unchanged(routine)
        result: RunResult
        if dry_run:
            outcome.actions = [
                {"text": within(describe_action(action, True), language), "ok": True, "outcome": "would"}
                for action in routine.actions
            ]
            result = "test"
        elif current is None or (met and current.approved_by != routine.approved_by):
            # Checking devices took a moment. From here until the first action is called nothing is
            # awaited. The action itself may wait, for example a tool call for the approvals: they
            # compare the version again for a step that rests on the owner's approval.
            return None
        elif not met:
            result = "skipped"
        else:
            try:
                await self._act(routine, person, teacher, firing, moment, outcome)
            except BaseException:
                # A step raised an error, or the core stops in the middle of it. Whether that step
                # took effect is not known. The log says so and keeps what ran before it, so the
                # cooldown and the daily limit count this run. The error goes on to the caller.
                if len(outcome.actions) < len(routine.actions):
                    step = describe_action(routine.actions[len(outcome.actions)], True)
                    outcome.actions.append(
                        {"text": within(step, language), "ok": False, "outcome": INTERRUPTED}
                    )
                with contextlib.suppress(sqlite3.Error):
                    outcome.run = self.book.record_run(
                        routine,
                        trigger,
                        outcome.conditions,
                        outcome.actions,
                        result_of(outcome.actions),
                        started_at=moment.timestamp(),
                    )
                raise
            result = result_of(outcome.actions)
        run = outcome.run = self.book.record_run(
            routine,
            trigger,
            outcome.conditions,
            outcome.actions,
            result,
            started_at=moment.timestamp(),
            dry_run=dry_run,
        )
        if not dry_run:
            logger.info("Routine {} ran: {}", routine.id, result)
        return run

    async def _missing_permission(self, routine: Routine) -> str:
        """What a routine lacks to act now, or "". Both can change after it was saved."""
        calls = [action for action in routine.actions if action["type"] == "tool"]
        if calls:
            # Brings the device lists of the integrations up to date.
            await self.registry.context(ToolContext(self.store, self.runner(routine)))
        for call in calls:
            if problem := self._binding_problem(routine, call):
                return problem
            plan = self.registry.preview(call["tool"], call.get("arguments", {}))
            # A lamp's name may now belong to a lock, or a lock may have moved into the room. Nobody
            # agreed to that, also not the owner who approved the routine as it was.
            same = not plan.problem and call.get("guarded") and call.get("spoken") == plan.text
            if plan.needs_owner and not same:
                return CHANGED
        # The person who approved it may no longer be the owner, or may be gone, which leaves the
        # version of the routine as it was. Their number may be someone else's.
        return "" if approved(self.store, self._unchanged(routine) or routine) else NOT_APPROVED

    def _binding_problem(self, routine: Routine, action: dict[str, Any]) -> str:
        name = action["tool"]
        tool = self.registry.get(name)
        if tool is None:
            return ""  # The registry reports an unavailable tool as usual.
        saved = action.get("binding")
        if "binding" not in action and tool.binding:
            # A listing can bind this step after the scheduler read it, without a new version.
            current = self._unchanged(routine)
            if current:
                saved = next((a.get("binding") for a in current.actions if a.get("tool") == name), None)
            if not saved:
                if self.store.tool_newer_than(name, routine.created_at):
                    return SERVER_NEWER
                return SERVER_UNCLEAR
        return CHANGED if (saved or "") != tool.binding else ""

    def _still_here(self, *people: Person | None) -> bool:
        """Whether these are still the same people, not someone who got a number that became free.

        Deleting a voice counts like removing its person: both change the same counter.
        """
        for person in people:
            now = self.store.person(person.id) if person is not None else None
            if now is None or person is None or now.voice_epoch != person.voice_epoch:
                return False
        return True

    async def _act(
        self,
        routine: Routine,
        person: Person | None,
        teacher: Person | None,
        firing: Firing,
        moment: datetime,
        outcome: _Outcome,
    ) -> None:
        """Carry out the actions for ``person``, whose permissions they use, as ``teacher`` taught them.

        Each may take a while. If one of the two was removed meanwhile, nothing more is done, said
        or planned: the words are theirs, and their number may already be someone else's. The same
        holds once the routine was paused, changed, deleted or replaced.
        """

        def ended() -> str:
            """Why nothing more may be done, as the outcome of a step, or "". Waits for nothing."""
            if self.registry.stopping:
                return "stopped"  # Pebbo ends. A step that was already sent keeps its own result.
            if not self._still_here(person, teacher):
                return "no person"
            current = self._unchanged(routine)
            return "" if current is not None and current.status == "active" else "stopped"

        def allowed() -> bool:
            return not ended()

        reports: list[str] = []
        for action in routine.actions:
            entry: dict[str, Any] = {"text": within(describe_action(action, True), self.store.language)}
            kind = action["type"]
            if person is None or (why := ended()):
                entry.update(ok=False, outcome="no person" if person is None else why)
            elif kind == "say":
                entry.update(ok=False, outcome=SAYING)
                self._begin_to_say(action["text"], moment, ended, entry, outcome)
            elif kind == "remind":
                due = moment.timestamp() + int(action.get("in_minutes", 0)) * 60
                try:
                    self.store.add_reminder(person.id, action["text"], due, epoch=person.voice_epoch)
                    entry.update(ok=True, outcome="planned")
                except (LookupError, sqlite3.IntegrityError):
                    # The person was removed in this very moment.
                    entry.update(ok=False, outcome="no person")
            elif problem := self._binding_problem(routine, action):
                # A previous step may have waited while an integration was refreshed.
                if problem == CHANGED:
                    entry.update(ok=False, outcome="changed")
                else:
                    entry.update(ok=False, outcome="unknown", text=within(problem, self.store.language))
            else:
                # The call uses the runner's permissions, but it stays the request of the person who
                # taught the routine. A call that needs an approval is held like any other. It ends
                # with either of them, also while the tool still connects.
                context = ToolContext(
                    self.store,
                    person,
                    None,
                    origin=f"routine:{routine.id}",
                    requester=teacher,
                    allowed=allowed,
                    by_clock=firing.by_clock,
                    routine_version=routine.version,
                    reviewed_step=action.get("reviewed_step", ""),
                    voices=outcome.voices,
                )
                result = await self.registry.call(action["tool"], dict(action.get("arguments", {})), context)
                how = "no person" if result.outcome == "revoked" else result.outcome
                entry.update(ok=result.ok, outcome=how or ("done" if result.ok else "failed"))
                if result.say:
                    entry["say"] = result.say
                    if result.ok:
                        reports.append(result.say)
            if entry["outcome"] == "no person":
                # The step ended while it waited, perhaps only because its routine did.
                entry["outcome"] = ended() or "no person"
            outcome.actions.append(entry)
        if routine.report and reports and allowed():
            self._begin_to_say(" ".join(reports), moment, ended, {}, outcome)

    def _begin_to_say(
        self,
        text: str,
        moment: datetime,
        ended: Callable[[], str],
        entry: dict[str, Any],
        outcome: _Outcome,
    ) -> None:
        """Begin to say something now. Neither the next action nor the scheduler waits for its end: what
        became of it is noted in ``entry``, and in the log if the run is there by then."""

        async def say() -> None:
            said: dict[str, Any] = {"ok": False, "outcome": INTERRUPTED}
            try:
                said = await self._say(text, moment, ended)
            except Exception as error:
                # Only the kind of error: its text can contain what the routine says.
                logger.error("Words of a routine could not be said: {}", type(error).__name__)
            finally:
                entry.update(said)
                if outcome.run is not None:
                    try:
                        self.book.fill_in(outcome.run)
                    except sqlite3.Error as error:
                        logger.error("A run could not be completed: {}", type(error).__name__)

        task = asyncio.Task(say(), loop=asyncio.get_running_loop(), eager_start=True)
        if not task.done():
            self._saying.add(task)
            task.add_done_callback(self._saying.discard)

    async def _say(self, text: str, moment: datetime, ended: Callable[[], str]) -> dict[str, Any]:
        if clock.in_quiet_hours(moment):
            return {"ok": True, "outcome": "quiet hours"}
        if self.speak is None:
            return {"ok": False, "outcome": "no Pebbo connected"}
        try:
            heard = await self.speak(text, lambda: not ended())
        except NotHeardError:
            return {"ok": False, "outcome": "not heard"}
        if heard:
            return {"ok": True, "outcome": "spoken"}
        return {"ok": False, "outcome": ended() or "no Pebbo connected"}


class RoutineScheduler:
    """Watches the triggers of all active routines and runs them.

    Every few seconds it checks time and sun triggers, the presence service's arrivals and
    departures, and the device changes reported by state sources.
    """

    def __init__(
        self,
        store: Store,
        registry: ToolRegistry,
        speak: Speak | None = None,
        presence: PresenceService | None = None,
        interval: float = 5.0,
    ) -> None:
        self.engine = RoutineEngine(store, registry, speak, presence)
        self._interval = interval
        # Each event with the versions of the routines that were active when it happened.
        self._events: deque[tuple[PresenceEvent | StateChange, frozenset[str]]] = deque(maxlen=200)
        self._events_lock = threading.Lock()
        self._last_tick: datetime | None = None
        # From where the next check looks again, after a start could not be reserved.
        self._look_again: datetime | None = None
        self._task: asyncio.Task[None] | None = None
        self.engine.presence.subscribe(self._queue)

    @property
    def book(self) -> RoutineBook:
        return self.engine.book

    def add_state_source(self, source: StateSource) -> None:
        """Use a source of device states for device triggers and conditions."""
        self.engine.sources.append(source)
        source.subscribe(self._queue)

    def _queue(self, event: PresenceEvent | StateChange) -> None:
        """Keep an event for the next check, for the routines that are active now.

        One that is changed, approved or resumed before that check does not get it.
        """
        try:
            versions = self.book.active_versions()
        except sqlite3.Error as error:
            # Whoever reports the event, such as a conversation, must not fail because of this.
            logger.error("An event for routines was dropped: {}", type(error).__name__)
            return
        with self._events_lock:
            self._events.append((event, versions))

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self.engine.presence.unsubscribe(self._queue)
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        await self.engine.stop()

    async def tick(self, now: datetime | None = None) -> list[RoutineRun]:
        """Check all triggers once. Returns the runs it caused."""
        now = now or clock.now()
        self.engine.presence.update(now.timestamp())
        with self._events_lock:
            events = list(self._events)
            self._events.clear()
        self.book.expire_drafts(time.time() - DRAFT_SECONDS)
        self.book.follow_clock(now.timestamp())
        active = self.book.routines(status="active")
        runs: list[RoutineRun | None] = []
        for event, versions in events:
            for routine in active:
                firing = self._matches(routine, event) if routine.version in versions else None
                if firing is not None and not self.engine.registry.stopping:
                    runs.append(await self._fire(routine, firing, now))
        previous, self._last_tick = self._last_tick, now
        if previous is not None:
            # Looking at an earlier time again starts nothing twice: what started is reserved.
            # Compared as instants: when the clock went back, the later one shows the earlier time.
            since = min(previous, self._look_again or previous, key=datetime.timestamp)
            failed = False
            for routine in active:
                try:
                    if self.engine.registry.stopping:
                        break
                    due = occurrence(routine, now, previous=since, backup_at=self.book.backup_at)
                    # Reserved before the routine can do anything. Whatever becomes of this start, no
                    # later or overlapping check and no restart gives the same planned time another.
                    reserved = due is not None and self.book.reserve(routine, due.start)
                except Exception as error:
                    # For example the database was locked for too long. Without a reservation
                    # the routine does not start. The others still do, and the next checks look
                    # at this time again for as long as a missed time is made up for.
                    logger.error("Routine {} could not be reserved: {}", routine.id, type(error).__name__)
                    failed = True
                    continue
                if reserved:
                    text = describe_trigger(routine.trigger, Names(self.engine.store, None))[0]
                    firing = Firing(capitalised(text), by_clock=True)
                    runs.append(await self._fire(routine, firing, now))
            self._look_again = since if failed else None
        return [run for run in runs if run is not None]

    async def _fire(self, routine: Routine, firing: Firing, now: datetime) -> RoutineRun | None:
        """Start a routine. One that fails unexpectedly does not keep the others from running."""
        try:
            return await self.engine.fire(routine, firing, now)
        except Exception as error:
            # Only the kind of error: its text can contain what the routine says or does.
            logger.error("Routine {} failed: {}", routine.id, type(error).__name__)
            return None

    def _matches(self, routine: Routine, event: PresenceEvent | StateChange) -> Firing | None:
        trigger = routine.trigger
        if isinstance(event, StateChange):
            if trigger["type"] != "device" or trigger["entity"] != event.entity or event.old == event.new:
                return None
            wanted = trigger.get("to")
            if wanted and (event.new or "").lower() != str(wanted).lower():
                return None
            return Firing(f"{event.entity}: {event.old} → {event.new}")
        # Whoever has the number of a removed person now neither came nor went.
        if trigger["type"] != event.kind or not self.engine.presence.stands(event):
            return None
        who = trigger["who"]
        near = self.engine.presence.near_people()
        if who == "last" and near:
            return None
        if who == "first" and near != {event.person_id}:
            return None
        if isinstance(who, int) and (who != event.person_id or who in self.book.lost_people(routine)):
            return None
        person = self.engine.store.person(event.person_id)
        name = person.name if person else Phrase("Jemand", "Somebody")
        came = Phrase("{name} kommt", "{name} comes home")
        text = came if event.kind == "arrive" else Phrase("{name} geht", "{name} leaves")
        return Firing(text.fill(name=name), event.person_id, voices=[{event.person_id: event.epoch}])

    async def _run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                logger.exception("Routine check failed")
            await asyncio.sleep(self._interval)
