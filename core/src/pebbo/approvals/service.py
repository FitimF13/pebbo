"""One-time approvals for sensitive calls, checked where the call is carried out.

The tool registry asks this service right before a tool runs (``ToolRegistry.guard``), whoever
asked for it: a voice, the text chat or a routine. A call that needs an approval does not run.
It is stored with everything it is bound to, and the person meant to approve it decides in the
phone app or the control centre. A voice never approves anything, not even the owner's.

An approval is bound to the exact tool and arguments, the devices they reach, the person whose
permissions the call uses, the person who asked, the person meant to approve, the roles of all
three, where the request came from, the tool's definition and the settings of its source. When
the approver says yes, all of that is worked out again from the current state. If anything
differs, the approval is invalid and nothing runs. Otherwise the approval is used up in one
step and the stored call runs once, at that moment. A tool that has to connect first asks again
right before it sends, also whether the time of the request is over. A call that is stopped there
was not carried out, and its approval is used up all the same.

When the owner approves a routine, Pebbo remembers each step it spelled out together with the
devices the step reaches, what they need and the rules that apply at that moment. A run is
covered only while all of that is unchanged. A new device in the room, a changed rule or a
changed tool means the step is held again, like anything else a routine calls. Only a run that
the clock alone starts is covered: presence comes from recognised voices and a device may be
switched by one, and a voice never approves anything. Approving a routine never hands out the
owner's rights.

A step of a routine that is held belongs to the run that asked for it. Its request names the
version of the routine that ran, and counts only while the routine with that number is active in
exactly that version: not after it was paused, resumed, approved again, changed, deleted or
replaced by one that got its number. That is checked when the request is made and, with
everything else an approval is bound to, when a decision arrives and right before the call is sent.

A request that a voice caused, by asking aloud or by its presence letting a routine run, ends with
that voice: in the database step that deletes it, or at the last check if it was approved already.
If any of several voices was enough, it ends with the last of them.

An open request ends when the core stops, so a restored backup never brings one back.

The log keeps who asked, who decided and what happened, with the tool and the names of the
devices. It never holds arguments, and an approval's own arguments are removed when it closes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, Literal

from loguru import logger

from pebbo.approvals.policy import (
    DEVICE_INTENTS,
    PLAYER_PROBLEMS,
    ToolInfo,
    ToolSource,
    Verdict,
    applying,
    as_target,
    away,
    by_device,
    classify,
    definition,
    device_default,
    made_for,
    names,
    reached,
    secured,
    tool_default,
    unchecked_selectors,
)
from pebbo.approvals.storage import (
    Approval,
    ApprovalBook,
    AuditEntry,
    NumberUnavailable,
    Policy,
    Rule,
    Status,
    Voices,
    approval_book,
    voices_stand,
)
from pebbo.languages import Phrase, joined, within
from pebbo.routines.model import CLOCK_CONDITIONS, CLOCK_TRIGGERS, describe_action, keep_spoken
from pebbo.routines.storage import Routine, routine_book
from pebbo.store import Person, Store
from pebbo.tools.registry import (
    NOT_DONE,
    REVOKED,
    TOOL_CHANGED,
    Tool,
    ToolContext,
    ToolRegistry,
    ToolResult,
    passive,
)

# How long an approval can be given. After that the request is gone and must be made again.
APPROVAL_SECONDS = 5 * 60
# Requests of one person that may wait at the same time.
MAX_OPEN = 5
# Roles that may confirm their own request on their own phone when a rule asks for "confirm".
CONFIRMING_ROLES = ("owner", "adult")

ASK_YOURSELF = Phrase(
    "Das mache ich erst, wenn du es in der App freigibst.",
    "I'll only do that once you approve it in the app.",
)
ASK_OWNER_YOURSELF = Phrase(
    "Das mache ich erst, wenn du es in der App oder im Kontrollzentrum freigibst.",
    "I'll only do that once you approve it in the app or in the control centre.",
)
ASK_OWNER = Phrase(
    "Das mache ich erst, wenn der Besitzer es freigibt.", "I'll only do that once the owner approves it."
)
STILL_WAITING = Phrase("Die Freigabe dafür ist noch offen.", "The approval for that is still open.")
REFUSED = Phrase("Das darf ich nicht.", "I'm not allowed to do that.")
OTHER_TOOL = Phrase(
    "Dahinter steht nicht mehr das Werkzeug von damals. Leg die Routine neu an.",
    "This no longer means the tool it did back then. Create the routine again.",
)
GUEST = Phrase(
    "Das geht nur mit einer Freigabe, und dafür muss ich dich kennen.",
    "That only works with an approval, and for that I have to know you.",
)
NO_APPROVER = Phrase(
    "Das braucht eine Freigabe, und gerade kann sie niemand geben.",
    "That needs an approval, and nobody can give one right now.",
)
NO_OVERVIEW = Phrase("Ich kann die Geräte gerade nicht lesen.", "I can't read the devices right now.")
NOT_ASKED = Phrase("Ich konnte keine Freigabe anfragen.", "I couldn't ask for an approval.")
# The reason in the log for a tool whose selection an approval cannot store (``Tool.prepare``).
NOT_APPROVABLE = "not approvable"
TOO_MANY = Phrase(
    "Es warten schon zu viele Freigaben von dir. Entscheide zuerst die offenen.",
    "Too many of your approvals are already waiting. Decide the open ones first.",
)


class ApprovalError(Exception):
    """A decision that cannot be taken. ``code`` is ``missing``, ``forbidden`` or ``closed``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class _Binding:
    """Everything an approval is bound to, worked out from the current state."""

    verdict: Verdict
    actor: Person
    requester: Person
    approver: Person | None
    digest: str


Review = Literal["required", "unavailable"]
Overviews = dict[str, list[dict[str, str]] | None]


@dataclass(frozen=True)
class RoutinePreview:
    steps: list[dict[str, Any]]
    preview: str | None


@dataclass(frozen=True)
class _Decision:
    routine: Routine
    owner: Person
    grants: set[str]
    rules: list[Rule]
    review: RoutinePreview


class Approvals:
    """Holds sensitive calls until the right person approves exactly that call, once."""

    def __init__(
        self,
        store: Store,
        registry: ToolRegistry,
        source: ToolSource | None = None,
        *,
        now: Callable[[], float] = time.time,
        lifetime: float = APPROVAL_SECONDS,
    ) -> None:
        self.store = store
        self.registry = registry
        self.book: ApprovalBook = approval_book(store)
        self._sources: list[ToolSource] = [source] if source is not None else []
        self._now = now
        self._lifetime = lifetime
        self._loop: asyncio.AbstractEventLoop | None = None
        self._timer: asyncio.TimerHandle | None = None
        # Each request ends at its displayed time or after its original duration, whichever
        # comes first. Remember only numbers and deadlines, never arguments.
        self._deadlines: dict[int, tuple[float, float]] = {}
        self._end_open()

    def _end_open(self) -> None:
        for approval in self.book.end_open(self._now()):
            # Either the core stopped while this call ran and nobody knows whether it took effect,
            # or it was still waiting, perhaps in a backup older than its decision.
            self._log(approval.status, approval, detail=approval.outcome)

    def start(self) -> None:
        """Keep one alarm for the earliest waiting request, even on an otherwise idle core."""
        self._loop = asyncio.get_running_loop()
        self._schedule()

    def stop(self) -> None:
        self._loop = None
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._end_open()
        self._deadlines.clear()

    def _ticks(self) -> float:
        return self._loop.time() if self._loop is not None else time.monotonic()

    def _schedule(self, *, retry: bool = False) -> None:
        if self._loop is None:
            return
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if retry:
            self._timer = self._loop.call_later(1, self._wake, True)
            return
        deadlines = self._deadlines.copy()
        if deadlines:
            now, ticks = self._now(), self._ticks()
            delay = min(min(wall - now, end - ticks) for wall, end in deadlines.values())
            # The loop clock cannot signal a jump of the system clock. Compare the clocks
            # once a second only while waiting, without opening the database until due.
            self._timer = self._loop.call_later(min(1, max(0, delay)), self._wake)

    def _wake(self, retrying: bool = False) -> None:
        self._timer = None
        retry = True
        try:
            now, ticks = self._now(), self._ticks()
            if retrying or any(now >= wall or ticks >= end for wall, end in self._deadlines.copy().values()):
                self._expire(now)
            retry = False
        except sqlite3.Error:
            logger.warning("Could not expire approvals, retrying")
        finally:
            self._schedule(retry=retry)

    def add_source(self, source: ToolSource) -> None:
        """Use another source of tools that knows its tools and devices."""
        self._sources.append(source)

    # The guard ------------------------------------------------------------

    async def check(self, tool: Tool, arguments: dict[str, Any], context: ToolContext) -> ToolResult | None:
        """Let a harmless call run, refuse a forbidden one and hold a sensitive one for approval."""
        fresh, context.look_again = context.look_again, False
        context.still_free = None
        context.check_devices = None
        info = self._info(tool)
        # Whether a player is available changes at any time, so an earlier reading does not count.
        fresh = fresh or bool(context.reviewed_step) or (info is not None and info.plays_at_home)
        if info is not None and info.reads_before_send and by_device(info):
            # A current list is enough for an ordinary lamp. When we need a reading, finish
            # the guard in the sending session. No second connection or second reading.
            cached = info.cached
            if cached is None or fresh:

                def check_devices(devices: list[dict[str, str]] | None) -> ToolResult | None:
                    context.check_devices = None
                    if self._info(tool) != info:
                        return ToolResult(TOOL_CHANGED, ok=False, outcome="changed")
                    # Music goes to one player. If another one is meant now, whoever asked did not mean it.
                    if cached is not None and info.plays_at_home and devices is not None:
                        before = self._verdict(tool, arguments, cached)
                        after = self._verdict(tool, arguments, devices)
                        if (
                            before.targets
                            and after.targets
                            and before.targets != after.targets
                            and after.policy != "refuse"
                        ):
                            return ToolResult(TOOL_CHANGED, ok=False, outcome="changed")
                    return self._check(tool, arguments, context, devices)

                context.check_devices = check_devices
                return None
            return self._check(tool, arguments, context, cached, cached=True)
        devices = await self._devices(tool, fresh=fresh)
        return self._check(tool, arguments, context, devices)

    def _check(
        self,
        tool: Tool,
        arguments: dict[str, Any],
        context: ToolContext,
        devices: list[dict[str, str]] | None,
        *,
        cached: bool = False,
    ) -> ToolResult | None:
        context.devices = devices
        if self.registry.stopping:
            # Nothing begins any more, so nobody is asked for a yes either.
            return ToolResult(NOT_DONE, ok=False, outcome="failed")
        # Reading the devices took a moment. Nothing is awaited from here until the call runs or
        # is held, so the tool, the people and their roles are judged as they are now.
        if self.registry.get(tool.name) is not tool:
            return ToolResult(TOOL_CHANGED, ok=False, outcome="changed")
        if tool.consent and (interrupted := context.interrupted()) is not None:
            # The person spoke again while the devices were read. Nothing is asked for in their name.
            return interrupted
        if not context.stands():
            # The phone or body the request came from was unpaired in the meantime.
            return ToolResult(ok=False, outcome=REVOKED)
        actor = context.person = self._person(context.person)
        requester = self._person(context.requester) if context.requester is not None else actor
        denied = self.registry.denial(tool, context)
        if denied is not None:
            return ToolResult(ok=False, outcome="denied") if passive(arguments) else denied
        verdict = self._verdict(tool, arguments, devices)
        # Without an approval of its own a call runs because of the rules or a routine's approval.
        # Both can end while the tool still connects.
        context.still_free = lambda: self._ended(tool, arguments, verdict.targets, context)
        if verdict.policy == "allow":
            if not self._still_allowed(tool, arguments, verdict, context):
                return ToolResult(TOOL_CHANGED, ok=False, outcome="changed")
            return None
        if (approver := self._routine_covers(tool, arguments, verdict, context)) is not None:
            if cached:
                # The routine's approval only covers the devices as they are at dispatch.
                def refresh(devices: list[dict[str, str]] | None) -> ToolResult | None:
                    context.check_devices = None
                    context.devices = devices
                    if devices is None:
                        return ToolResult(NO_OVERVIEW, ok=False, outcome="no overview")
                    return None

                context.check_devices = refresh
            self.book.log(
                "covered",
                tool=tool.name,
                targets=_names(verdict.targets),
                person_id=approver.id,
                via=context.origin,
                detail=verdict.reason,
                now=self._now(),
            )
            return None
        if passive(arguments):
            # Something the agent chose on its own is not worth a request or a refusal.
            return ToolResult(ok=False, outcome="denied")
        if verdict.policy == "refuse":
            return self._refuse(tool, verdict, requester, context.origin, context.language)
        if not tool.can_defer:
            # Nobody could approve what was selected, so nothing is asked for that cannot happen.
            person_id = requester.id if requester else None
            self._refused(tool, verdict, person_id, context.origin, NOT_APPROVABLE)
            return ToolResult(tool.not_approvable, ok=False, outcome="refused")
        if actor is None or requester is None:
            self._refused(tool, verdict, None, context.origin, "guest")
            return ToolResult(GUEST, ok=False, outcome="refused")
        version = context.routine_version if _of_routine(context.origin) else ""
        # Whose voice is behind it: the person's who asked aloud, or those that let a routine run.
        voices = context.voices if context.voice_epoch is None else [{actor.id: context.voice_epoch}]
        if not self._routine_stands(context.origin, version):
            # The run belongs to a routine that was paused, changed, deleted or replaced since it
            # started. Nobody could say yes to a request in its name, so none is made.
            self._refused(tool, verdict, requester.id, context.origin, "routine")
            return ToolResult(ok=False, outcome="refused")
        binding = self._bind(
            tool, arguments, verdict, actor, requester, context.origin, context.pairing, version, voices
        )
        if binding.approver is None:
            self._refused(tool, verdict, requester.id, context.origin, "no approver")
            return ToolResult(NO_APPROVER, ok=False, outcome="refused")
        now = self._now()
        self._expire(now)
        end = self._ticks() + self._lifetime
        try:
            approval, new = self.book.add(
                tool=tool.name,
                source=tool.source,
                arguments=arguments,
                targets=verdict.targets,
                policy=verdict.policy,
                reason=verdict.reason,
                origin=context.origin,
                pairing=context.pairing,
                routine=version,
                voices=voices,
                actor_id=actor.id,
                requester_id=requester.id,
                approver_id=binding.approver.id,
                digest=binding.digest,
                now=now,
                expires_at=now + self._lifetime,
                max_open=MAX_OPEN,
            )
        except NumberUnavailable:
            return ToolResult(NOT_ASKED, ok=False, outcome="failed")
        except LookupError:
            return ToolResult(ok=False, outcome=REVOKED)
        if approval is None:
            self._refused(tool, verdict, requester.id, context.origin, "too many")
            return ToolResult(TOO_MANY, ok=False, outcome="refused")
        # Without a list of devices each device action needs the owner. Say why there is none.
        gone = self._away(tool, verdict, context.language)
        if not new:
            say = joined(" ", [gone, STILL_WAITING]) if gone else STILL_WAITING
            return ToolResult(say, ok=False, outcome="held", data={"approval_id": approval.id})
        self._deadlines[approval.id] = (approval.expires_at, end)
        if self._loop is not None:
            if self._loop is asyncio.get_running_loop():
                self._schedule()
            else:
                self._loop.call_soon_threadsafe(self._schedule)
        self._log("requested", approval, person_id=requester.id, via=context.origin, detail=verdict.reason)
        logger.info("Approval {} requested for {}", approval.id, tool.name)
        if binding.approver.id != requester.id:
            say = ASK_OWNER
        else:
            say = ASK_OWNER_YOURSELF if requester.role == "owner" else ASK_YOURSELF
        return ToolResult(
            joined(" ", [gone, say]) if gone else say,
            ok=False,
            outcome="held",
            data={"approval_id": approval.id},
        )

    def _away(self, tool: Tool, verdict: Verdict, language: str, *, nothing_done: bool = False) -> str:
        """That the source of a tool cannot be reached, if that is why its devices are unknown."""
        info = self._info(tool) if verdict.reason in ("no overview", "no player overview") else None
        return away(info.away, language, nothing_done=nothing_done) if info is not None and info.away else ""

    def _ended(
        self, tool: Tool, arguments: dict[str, Any], targets: list[dict[str, str]], context: ToolContext
    ) -> ToolResult | None:
        """Why a call that was let through may not run any more without an approval of its own.

        ``None`` if it still may. That needs the same devices as before, by ``context.devices``.
        """
        verdict = self._verdict(tool, arguments, context.devices)
        if verdict.policy == "refuse":
            who = context.requester or context.person
            return self._refuse(tool, verdict, who, context.origin, context.language)
        free = (
            self._still_allowed(tool, arguments, verdict, context)
            if verdict.policy == "allow"
            else self._routine_covers(tool, arguments, verdict, context) is not None
        )
        if free and verdict.targets == targets:
            return None
        return ToolResult(TOOL_CHANGED, ok=False, outcome="changed")

    def _still_allowed(
        self, tool: Tool, arguments: dict[str, Any], verdict: Verdict, context: ToolContext
    ) -> bool:
        """A reviewed lock that became a lamp must not slip through as a harmless call."""
        if not context.reviewed_step:
            return True
        routine, owner = self._approved_routine(int(context.origin.partition(":")[2]))
        return (
            routine is not None
            and owner is not None
            and routine.version == context.routine_version
            and context.reviewed_step == self._step(routine, tool, arguments, verdict, context.devices)
        )

    def _routine_covers(
        self, tool: Tool, arguments: dict[str, Any], verdict: Verdict, context: ToolContext
    ) -> Person | None:
        """The owner who approved exactly this call as a step of the routine it comes from, if any.

        The routine must still be the version that runs, active and approved by someone who is
        the owner now, and the step must be what was remembered at that approval
        (:meth:`approve_routine`): the same tool as it is defined now, the same arguments, exactly
        the same devices of a current overview, the same need and the same rules. A script, a tool
        Pebbo cannot look into and a call without an overview are never covered. Neither is a run
        that something else than the clock started, or that a presence or device condition let
        through.
        """
        kind, _, number = context.origin.partition(":")
        if kind != "routine" or not number.isdigit() or not context.by_clock or not verdict.targets:
            return None
        if verdict.policy == "refuse":
            return None
        routine, approver = self._approved_routine(int(number))
        if routine is None or approver is None or not _only_by_clock(routine):
            return None
        if routine.version != context.routine_version:
            # The run belongs to a routine that was changed or replaced since it started. What the
            # owner approved with the one that has this number now is not for this run.
            return None
        granted = self.book.granted(routine.id, approver.id)
        if self._step(routine, tool, arguments, verdict, context.devices) in granted:
            return approver
        # An earlier grant used the same settings but did not yet include the original MCP
        # name. Only try that fingerprint for the exact operation identified at migration.
        if (
            granted
            and tool.binding
            and any(
                action.get("tool") == tool.name
                and action.get("binding") == tool.binding
                and action.get("arguments", {}) == arguments
                for action in routine.actions
            )
        ):
            info = self._info(tool)
            if info and info.previous_config:
                previous = replace(info, config=info.previous_config)
                step = self._step(routine, tool, arguments, verdict, context.devices, previous=previous)
                if step in granted:
                    return approver
        return None

    def _approved_routine(self, routine_id: int) -> tuple[Routine | None, Person | None]:
        """An active routine that needs the owner, with the person who approved it if still the owner."""
        routine = routine_book(self.store).routine(routine_id)
        if routine is None or routine.status != "active" or not routine.needs_owner:
            return None, None
        approver = self.store.person(routine.approved_by) if routine.approved_by is not None else None
        return routine, approver if approver is not None and approver.role == "owner" else None

    def _step(
        self,
        routine: Routine,
        tool: Tool,
        arguments: dict[str, Any],
        verdict: Verdict,
        devices: list[dict[str, str]] | None,
        rules: list[Rule] | None = None,
        previous: ToolInfo | None = None,
    ) -> str:
        """A fingerprint of one step of a routine as the owner approves it."""
        rules = applying(tool.name, verdict.targets, self.book.rules() if rules is None else rules)
        bound = {
            "routine": [routine.id, routine.created_at, routine.approved_by],
            "starts": [routine.trigger, routine.conditions],
            "tool": tool.name,
            "source": tool.source,
            "definition": definition(tool, previous or self._info(tool)),
            "arguments": arguments,
            "targets": verdict.targets,
            "policy": verdict.policy,
            # Verify an older grant with the rule fingerprints that were in force at that time.
            "rules": [
                [
                    r.tool,
                    r.device,
                    r.policy,
                    r.domain,
                    (r.previous_definition or r.definition) if previous else r.definition,
                    r.source,
                ]
                for r in rules
            ],
        }
        if routine.reviewed:
            bound["rule_ids"] = [r.id for r in rules]
            info = self._info(tool)
            if info is not None and by_device(info) and devices is not None:
                bound["targets"] = reached(info.intent, arguments, devices, reviewed=True)
        text = json.dumps(bound, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(text.encode()).hexdigest()

    async def _routine_tools(self, routine: Routine) -> tuple[dict[str, Tool], Overviews]:
        overviews: Overviews = {}
        tools = {}
        for action in routine.actions:
            if action["type"] != "tool":
                continue
            tool = self.registry.get(action["tool"])
            if tool is not None:
                tools[tool.name] = tool
                if tool.source not in overviews:
                    overviews[tool.source] = await self._devices(tool, fresh=True)
        return tools, overviews

    def routine_review(
        self, routine: Routine, readings: tuple[dict[str, Tool], Overviews] | None = None
    ) -> Review | None:
        """Listings only consult the cache. A decision supplies its own fresh readings."""
        if routine.reviewed and routine.status != "active":
            return "required"
        if not routine.unmarked:
            return None
        result: Review | None = None
        for action in routine.actions:
            if action["type"] != "tool" or "guarded" in action:
                continue
            tool = self.registry.get(action["tool"])
            if tool is None or (readings is not None and readings[0].get(tool.name) is not tool):
                result = "unavailable"
                continue
            known = self._known(tool)
            if known is None or known[1].intent not in DEVICE_INTENTS:
                continue
            source, info = known
            if not info.judged:
                result = "unavailable"
                continue
            devices = source.cached_overview(tool.name) if readings is None else readings[1][tool.source]
            if devices is None:
                result = "unavailable"
                continue
            arguments = action.get("arguments", {})
            targets = reached(info.intent, arguments, devices)
            # Only steps whose read-back needs the owner can be renewed, also if it names a lock
            # beside the devices they reach: a run stops at the same read-back. The registry
            # holds other protected calls individually each time the routine runs.
            if targets and self.registry.preview(tool.name, arguments).needs_owner:
                return "required"
            if not targets:
                result = "unavailable"
        return result

    async def preview_routine(
        self, shown: Routine, approver: Callable[[], Person | None], version: str
    ) -> RoutinePreview:
        """Resolve the very same steps as a yes, without changing anything."""
        decision = await self._resolve_routine(shown, approver, version)
        return decision.review if decision and decision.review.preview != "" else RoutinePreview([], None)

    async def approve_routine(
        self, shown: Routine, approver: Callable[[], Person | None], *, preview: str = "", version: str = ""
    ) -> Routine | None:
        """Activate a routine the owner approves and remember what they approved with it.

        ``shown`` is the version the owner saw or was read. ``approver`` is asked after the
        devices were read, which takes a moment. It says who approves, if everything the yes
        rests on still holds. Otherwise, or if the routine is another version by then, nothing
        changes and the result is ``None``. The routine becomes active and what the owner
        approved is replaced in one step.

        Only the steps Pebbo spelled out itself are remembered, each with the devices it reaches
        in a device list read now. A step whose read-back no longer fits, a script, a step
        without a device list and every step of a routine that not only the clock starts are left
        out, so they are held when the routine runs.
        """
        if preview and not version:
            return None
        decision = await self._resolve_routine(shown, approver, version)
        if decision is None or preview != decision.review.preview:
            return None
        return self.book.approve_routine(
            decision.routine,
            decision.grants,
            decision.owner.id,
            self._now(),
            checked=(decision.owner.voice_epoch, decision.rules) if preview else None,
        )

    async def _resolve_routine(
        self, shown: Routine, approver: Callable[[], Person | None], version: str
    ) -> _Decision | None:
        tools, overviews = await self._routine_tools(shown)
        # Nothing is awaited from here on: the approver and the tools are read again, and the
        # routine is only changed if it still is the version that was shown.
        owner = approver()
        if owner is None or owner.role != "owner":
            return None
        state = self.routine_review(shown, (tools, overviews))
        reviewing = shown.reviewed or state == "required"
        actions = [
            dict(action, reviewed_step="") if reviewing and action["type"] == "tool" else action
            for action in shown.actions
        ]
        routine = replace(shown, status="active", approved_by=owner.id, actions=actions)
        rules, language = self.book.rules(), self.store.language
        details: list[dict[str, Any]] = []
        steps: set[str] = set()
        for action in routine.actions:
            if action["type"] != "tool":
                if reviewing:
                    details.append(
                        {"text": within(describe_action(action, True), language), "tool": "", "targets": []}
                    )
                continue
            tool = self.registry.get(action["tool"])
            if tool is None or tools.get(tool.name) is not tool:
                if reviewing:
                    details.append(
                        {
                            "text": within(describe_action(action, True), language),
                            "tool": action["tool"],
                            "targets": [],
                            "blocked": True,
                        }
                    )
                continue
            arguments = action.get("arguments", {})
            plan = self.registry.preview(tool.name, arguments)
            devices = overviews[tool.source]
            info = self._info(tool)
            verdict = classify(tool, info, arguments, devices, rules)
            held = verdict.policy in ("confirm", "owner") and bool(verdict.targets)
            can_cover = held and _only_by_clock(routine) and bool(plan.text) and not plan.problem
            if reviewing:
                targets = verdict.targets
                device = by_device(info)
                # A timer, for instance, has no device and needs no device grant. Show its
                # actual arguments even when a new routine could no longer be taught this step.
                text = plan.text or describe_action(
                    {"type": "tool", "tool": tool.name, "arguments": arguments}, True
                )
                if plan.problem:
                    text = text + ". " + plan.problem
                # The owner sees the tool and its devices now, so their yes also settles which
                # server an older step means. A step already bound to another operation stays blocked.
                other = action.setdefault("binding", tool.binding) != tool.binding
                if other:
                    text = text + ". " + OTHER_TOOL
                blocked = other or verdict.policy == "refuse" or (not device and verdict.policy != "allow")
                unchecked: list[str] = []
                if device:
                    blocked |= not targets or bool(plan.problem)
                if device and info is not None and plan.needs_owner and any(secured(t) for t in targets):
                    unchecked = unchecked_selectors(info.intent, arguments)
                    blocked |= (
                        not plan.text
                        or bool(unchecked)
                        or not any(arguments.get(key) for key in ("name", "area", "domain"))
                        or (bool(arguments.get("name")) and len(targets) != 1)
                        or any(not target["name"] or not target["domain"] for target in targets)
                        or len({tuple(sorted(t.items())) for t in targets}) != len(targets)
                    )
                details.append(
                    {
                        "text": within(text, language),
                        "tool": tool.name,
                        "targets": targets,
                        "blocked": blocked,
                        "asks_each_time": not blocked and held and not (plan.needs_owner and can_cover),
                        "unchecked_selectors": unchecked,
                    }
                )
                if blocked:
                    continue
                if plan.text:
                    keep_spoken(action, plan.text)
                action.update(spoken=action.get("spoken", ""), guarded=plan.needs_owner)
                # A step the owner saw reach a lock stays bound to it, also one that asks each time.
                # Any other step follows the usual checks when it runs: a new lamp in the room or a
                # changed description must not stop it. If it reaches a lock by then, the run stops.
                if plan.needs_owner or any(secured(target) for target in targets):
                    step = self._step(routine, tool, arguments, verdict, devices, rules)
                    action["reviewed_step"] = step
            if can_cover and action.get("guarded") is True and action.get("spoken") == plan.text:
                steps.add(
                    action.get("reviewed_step")
                    or self._step(routine, tool, arguments, verdict, devices, rules)
                )
        token: str | None = ""
        if reviewing:
            # The stored random version never leaves the core. The page version also binds
            # names in the description, and the epoch distinguishes a reused owner number.
            bound = [shown.version, version, owner.id, owner.voice_epoch, actions, details]
            token = hashlib.sha256(json.dumps(bound, sort_keys=True).encode()).hexdigest()
            if any(step.get("blocked") for step in details):
                token = None
        return _Decision(routine, owner, steps, rules, RoutinePreview(details, token))

    # Decisions ------------------------------------------------------------

    async def decide(
        self, approval_id: int, approve: bool, *, by: Person | None, via: str, pairing: str = ""
    ) -> Approval:
        """Approve and run, deny or withdraw a waiting approval.

        ``by`` is the person of the paired phone the decision comes from and ``pairing`` the hash
        of that phone's token. Without a person it is the control centre on this computer, which
        acts for the owner. Raises :class:`ApprovalError`.
        """
        now = self._now()
        self._expire(now)
        approval = self.book.approval(approval_id)
        decider = self._decider(by, pairing)
        if approval is None or decider is None or not self.sees(approval, decider):
            raise ApprovalError("missing")
        if approval.status != "pending":
            raise ApprovalError("closed")
        if not approve:
            if not self.may_deny(approval, decider):
                raise ApprovalError("forbidden")
            # The person who asked takes the request back, anyone else turns it down.
            withdrawn = decider.id == approval.requester_id and decider.id != approval.approver_id
            status: Status = "revoked" if withdrawn else "denied"
            if not self.book.close(approval.id, status, now, decider.id, via):
                raise ApprovalError("closed")
            self._log(status, approval, person_id=decider.id, via=via)
            return self._closed(approval.id)
        if not self.may_approve(approval, decider):
            raise ApprovalError("forbidden")
        listed = self.registry.get(approval.tool)
        info = self._info(listed) if listed is not None else None
        pending = info is not None and info.reads_before_send and by_device(info)
        devices = await self._devices(listed, fresh=True) if listed is not None and not pending else None
        # For a source that reads in the sending session, check the stored binding first.
        # Its targets and policy must still match the final reading before sending.
        decider = self._decider(by, pairing)
        if decider is None:
            # The phone was removed in the meantime. Its yes does not count, and the request
            # stays open for a decision that does.
            raise ApprovalError("missing")
        tool = self.registry.get(approval.tool)
        actor, requester = self.store.person(approval.actor_id), self.store.person(approval.requester_id)
        problem = self._changed(approval, tool, listed, devices, decider, actor, requester, pending=pending)
        if problem or tool is None or actor is None or requester is None:
            if not self.book.close(approval.id, "invalid", self._now(), decider.id, via, problem):
                raise ApprovalError("closed")
            self._log("invalid", approval, person_id=decider.id, via=via, detail=problem)
            return self._closed(approval.id)
        deadline = self._deadlines.get(approval.id)
        if deadline is not None and self._ticks() >= deadline[1]:
            self._expire(self._now())
            raise ApprovalError("closed")
        if not self.book.claim(approval.id, decider.id, via, self._now()):
            # Someone else decided in the same moment, or the time just ran out.
            raise ApprovalError("closed")
        self._log("approved", approval, person_id=decider.id, via=via)
        logger.info("Approval {} given, running {}", approval.id, tool.name)

        def ended(context: ToolContext) -> str:
            """Why the approved call must not be sent any more, or "". Waits for nothing."""
            running = self.book.approval(approval.id)
            if running is None:
                # It went with one of its people, whose number may be someone else's by now.
                return "person"
            if running.status != "executing":
                return "restart"
            if self._now() >= approval.expires_at or (deadline is not None and self._ticks() >= deadline[1]):
                # The yes came in time, but the call has to leave in time as well.
                return "expired"
            decider = self._decider(by, pairing)
            if decider is None:
                return "approver"
            actor, requester = self.store.person(approval.actor_id), self.store.person(approval.requester_id)
            current = self.registry.get(approval.tool)
            return self._changed(
                approval,
                current,
                tool,
                context.devices,
                decider,
                actor,
                requester,
                pending=context.check_devices is not None,
            )

        await self._run(tool, approval, actor, requester, devices, ended, pending=pending)
        return self._closed(approval.id)

    def _changed(
        self,
        approval: Approval,
        tool: Tool | None,
        listed: Tool | None,
        devices: list[dict[str, str]] | None,
        decider: Person,
        actor: Person | None,
        requester: Person | None,
        *,
        pending: bool = False,
    ) -> str:
        """Why an approval no longer covers what would run now, as a code, or "" if it still does.

        ``listed`` is the tool as it was when the devices were read. If its source registered it
        again since, the devices may belong to another state of the source.
        """
        if self.registry.stopping:
            return "restart"
        if tool is None or tool is not listed:
            return "tool"
        if not tool.can_defer:
            return NOT_APPROVABLE
        if actor is None or requester is None:
            return "person"
        if not self._pairing_stands(approval, requester):
            return "pairing"
        if not voices_stand(approval.voices, self.store.voice_epoch):
            # The voice that asked, or all that let the routine run, were deleted since.
            return "voice"
        if not self._routine_stands(approval.origin, approval.routine):
            # Asked for by a run of a routine: that routine must still be active as it ran.
            return "routine"
        if pending:
            # Check the existing binding before claiming and while fetching the inventory.
            # Only the reading in the sending session can clear the device check.
            verdict = Verdict(approval.policy, approval.reason, approval.targets)
        elif devices is None and by_device(self._info(tool)):
            return "no overview"
        else:
            verdict = self._verdict(tool, approval.arguments, devices)
        if verdict.policy != approval.policy:
            # Someone else may be meant to approve now, but only because the call needs something else.
            return "changed"
        binding = self._bind(
            tool,
            approval.arguments,
            verdict,
            actor,
            requester,
            approval.origin,
            approval.pairing,
            approval.routine,
            approval.voices,
        )
        if binding.approver is None or binding.approver.id != decider.id:
            return "approver"
        if binding.digest != approval.digest:
            return "changed"
        if self.registry.denial(tool, ToolContext(self.store, actor)) is not None:
            return "permission"
        return ""

    def _pairing_stands(self, approval: Approval, requester: Person) -> bool:
        """Whether the phone or body the approval was asked for through is still paired.

        It is found by the hash of its token, never by its number, which a later one may get. A
        phone must also still be the same person's. A body is nobody's: it only has to be paired,
        and may have connected again since.
        """
        if not approval.pairing:
            return True
        if approval.origin == "voice":
            return self.store.is_paired_by_hash(approval.pairing)
        phone = self.store.phone_by_token_hash(approval.pairing)
        return phone is not None and phone.person_id == requester.id

    async def _run(
        self,
        tool: Tool,
        approval: Approval,
        actor: Person,
        requester: Person,
        devices: list[dict[str, str]] | None,
        problem: Callable[[ToolContext], str],
        *,
        pending: bool,
    ) -> None:
        """Run the approved call once. A failure is final: the approval is used up either way.

        A tool that connects first checks again with its final device list. A stop before
        dispatch invalidates the approval. After dispatch the action may have taken effect.
        """
        stopped, reason = ToolResult(ok=False, outcome=REVOKED), ""

        def still_stands() -> ToolResult | None:
            nonlocal reason
            reason = problem(context)
            return stopped if reason else None

        def read(devices: list[dict[str, str]] | None) -> None:
            context.devices = devices
            context.check_devices = None

        context = ToolContext(
            self.store,
            actor,
            origin=f"approval:{approval.id}",
            requester=requester,
            allowed=lambda: not problem(context),
            devices=devices,
            check_devices=read if pending else None,
        )
        context.still_stands = still_stands
        try:
            result = await tool.run(context, dict(approval.arguments))
        except asyncio.CancelledError:
            # The call was cut off. Whether it took effect is unknown, so it counts as used.
            self.book.finish(approval.id, "failed", "interrupted")
            self._log("failed", approval, person_id=actor.id, detail="interrupted")
            raise
        except Exception as error:
            # No traceback and no message: either could repeat the arguments.
            logger.warning("Approved call {} failed: {}", approval.id, type(error).__name__)
            result = ToolResult(ok=False, outcome="failed")
        if not result.ok and result.outcome == "changed":
            # The tool itself found something changed right before it sent anything.
            stopped, reason = result, "changed"
        if result is stopped:
            self.book.finish(approval.id, "invalid", reason)
            self._log("invalid", approval, person_id=approval.approver_id, detail=reason)
            logger.info("Approval {} ended before {} was sent", approval.id, tool.name)
            return
        outcome = result.outcome or ("done" if result.ok else "failed")
        self.book.finish(approval.id, "done" if result.ok else "failed", outcome)
        self._log("executed" if result.ok else "failed", approval, person_id=actor.id, detail=outcome)

    def _closed(self, approval_id: int) -> Approval:
        approval = self.book.approval(approval_id)
        if approval is None:
            raise ApprovalError("missing")
        return approval

    # Who may see and decide -----------------------------------------------

    def _decider(self, by: Person | None, pairing: str) -> Person | None:
        """Who decides, read again from the database. The control centre acts for the owner.

        A phone counts only while its own pairing exists and belongs to this person. It is found
        by the hash of its token, which no later pairing can have. A number could be given out
        again, and another phone of the person proves nothing about this one.
        """
        if by is None:
            return next((person for person in self.store.people() if person.role == "owner"), None)
        phone = self.store.phone_by_token_hash(pairing)
        return self.store.person(by.id) if phone is not None and phone.person_id == by.id else None

    @staticmethod
    def arguments_for(approval: Approval, person: Person | None) -> dict[str, Any] | None:
        """The arguments this person may read, or ``None``.

        What a person told one of Pebbo's own tools, such as the text of a reminder, is theirs.
        A rule that makes such a tool wait for the owner lets the owner decide whether it runs,
        not read what it was given.
        """
        own = person is not None and person.id == approval.requester_id
        return approval.arguments if approval.source != "pebbo" or own else None

    @staticmethod
    def sees(approval: Approval, person: Person) -> bool:
        """The owner sees every approval, everyone else those they asked for or are to decide."""
        return person.role == "owner" or person.id in (approval.requester_id, approval.approver_id)

    @staticmethod
    def may_approve(approval: Approval, person: Person) -> bool:
        """Only the person the approval was meant for. Their role is checked again when it is used."""
        return approval.status == "pending" and person.id == approval.approver_id

    def may_deny(self, approval: Approval, person: Person) -> bool:
        return approval.status == "pending" and self.sees(approval, person)

    def visible(self, person: Person | None, *, recent_seconds: float = 24 * 3600) -> list[Approval]:
        """The waiting approvals and those closed lately that this person may see.

        ``None`` is the control centre, which sees all of them.
        """
        now = self._now()
        self._expire(now)
        found = self.book.approvals(since=now - recent_seconds)
        if person is None:
            return found
        current = self.store.person(person.id)
        return [approval for approval in found if current is not None and self.sees(approval, current)]

    def audit(self, limit: int = 100) -> list[AuditEntry]:
        self._expire(self._now())
        return self.book.audit(limit)

    # Rules ----------------------------------------------------------------

    async def set_rule(self, tool: str, device: str, policy: Policy) -> Rule:
        """Store what the owner decided for a tool, a device or a tool on one device.

        The rule remembers what it was made for, as it is now: the definition of the tool, and
        the device if exactly one device of one source has this name. It can always make things
        stricter, but relaxes only that. A name that several devices share, or that no device
        has yet, gives a rule that only tightens.
        """
        tool, device = tool.strip(), " ".join(device.split()).casefold()
        if not tool and not device:
            raise ValueError("A rule needs a tool or a device.")
        found = self.registry.get(tool) if tool else None
        if tool and found is None:
            raise LookupError(tool)
        servers = self.book.servers()
        meant = [target for target in await self.devices() if device and device in names(target)]
        if found is not None:
            meant = [target for target in meant if target["source"] == found.source]
        only = meant[0] if len(meant) == 1 else None
        current = definition(found, self._info(found)) if found is not None else ""
        source = only["source"] if only is not None else found.source if found is not None else ""
        domain = made_for(only) if only else ""
        rule = self.book.set_rule(tool, device, policy, domain, current, source, servers)
        self.book.log("rule", tool=tool, targets=device, detail=policy, now=self._now())
        return rule

    def remove_rule(self, rule_id: int) -> bool:
        rule = self.book.remove_rule(rule_id)
        if rule is not None:
            self.book.log("rule", tool=rule.tool, targets=rule.device, detail="removed", now=self._now())
        return rule is not None

    async def devices(self) -> list[dict[str, str]]:
        """Every device in the current overviews, each with its source and what it needs by default.

        Only sources whose tools are judged by their devices are listed.
        """
        found: list[dict[str, str]] = []
        listed: set[str] = set()
        for tool in sorted(self.registry.tools(), key=lambda tool: tool.source):
            known = self._known(tool)
            if known is None or not known[1].judged or tool.source in listed:
                continue
            listed.add(tool.source)
            for device in await known[0].overview(tool.source) or []:
                target = as_target(device)
                found.append({**target, "source": tool.source, "default": device_default(target)[0]})
        return found

    def tools(self) -> list[tuple[Tool, Policy, str, str]]:
        """Every tool with what it needs without a rule, why, and its current definition."""
        listed = []
        for tool in self.registry.tools():
            info = self._info(tool)
            # A device action is decided by the devices it reaches.
            needs: tuple[Policy, str] = ("allow", "device") if by_device(info) else tool_default(tool, info)
            listed.append((tool, needs[0], needs[1], definition(tool, info)))
        return listed

    # Working out what a call is bound to -----------------------------------

    def _known(self, tool: Tool) -> tuple[ToolSource, ToolInfo] | None:
        """The source that knows this tool, with what it knows about it."""
        for source in self._sources:
            info = source.describe(tool.name)
            if info is not None:
                return source, info
        return None

    def _info(self, tool: Tool) -> ToolInfo | None:
        known = self._known(tool)
        return known[1] if known is not None else None

    async def _devices(self, tool: Tool, *, fresh: bool = False) -> list[dict[str, str]] | None:
        known = self._known(tool)
        if known is None or not known[1].judged:
            return None
        return await known[0].overview(tool.source, fresh=fresh)

    def _verdict(
        self, tool: Tool, arguments: dict[str, Any], devices: list[dict[str, str]] | None
    ) -> Verdict:
        return classify(tool, self._info(tool), arguments, devices, self.book.rules())

    def _person(self, person: Person | None) -> Person | None:
        return self.store.person(person.id) if person is not None else None

    def _routine_stands(self, origin: str, version: str) -> bool:
        """Whether a request from ``origin`` still has behind it what asked for it.

        Always, unless a routine asked. Then the routine with that number must be active and be
        the version whose run asked. Its number alone could be another routine's by now, and the
        same routine can have been paused, resumed, approved again or changed since. Without a
        version nobody can tell, which counts as no.
        """
        if not _of_routine(origin):
            return True
        number = origin.partition(":")[2]
        if not version or not number.isdigit():
            return False
        routine = routine_book(self.store).routine(int(number))
        return routine is not None and routine.status == "active" and routine.version == version

    def _approver(self, policy: Policy, actor: Person, requester: Person) -> Person | None:
        """Who is meant to approve: the person who asked, if a rule allows that, otherwise the owner.

        A person confirms their own request only when it runs with their own permissions, their
        role allows it and they have a phone to confirm on, one that has used its access. The owner
        can use the control centre.
        """
        own = policy == "confirm" and requester.id == actor.id and requester.role in CONFIRMING_ROLES
        if own and (
            requester.role == "owner"
            or any(p.person_id == requester.id and p.last_seen_at is not None for p in self.store.phones())
        ):
            return requester
        return next((person for person in self.store.people() if person.role == "owner"), None)

    def _bind(
        self,
        tool: Tool,
        arguments: dict[str, Any],
        verdict: Verdict,
        actor: Person,
        requester: Person,
        origin: str,
        pairing: str,
        routine: str,
        voices: Voices,
    ) -> _Binding:
        approver = self._approver(verdict.policy, actor, requester)
        bound: dict[str, Any] = {
            "tool": tool.name,
            "source": tool.source,
            "definition": definition(tool, self._info(tool)),
            "arguments": arguments,
            "targets": verdict.targets,
            "policy": verdict.policy,
            "origin": origin,
            "pairing": pairing,
            "actor": [actor.id, actor.role],
            "requester": [requester.id, requester.role],
            "approver": [approver.id, approver.role] if approver is not None else None,
        }
        if routine:
            bound["routine"] = routine
        if voices:
            bound["voices"] = [sorted(group.items()) for group in voices]
        text = json.dumps(bound, sort_keys=True, ensure_ascii=False, default=str)
        return _Binding(verdict, actor, requester, approver, hashlib.sha256(text.encode()).hexdigest())

    # Log ------------------------------------------------------------------

    def _expire(self, now: float) -> None:
        """Close what nobody can approve any more: requests whose time is up, and those of a
        routine that is no longer active as it ran."""
        ticks = self._ticks()
        due = {key for key, (wall, end) in self._deadlines.copy().items() if wall <= now or end <= ticks}
        self.book.expire(now, due)
        for approval in self.book.pending_of_routines():
            if not self._routine_stands(approval.origin, approval.routine):
                self.book.end_with_routine(approval, now)
                self._deadlines.pop(approval.id, None)
        # Leave the alarm armed until every part of the sweep has succeeded.
        for key in due:
            self._deadlines.pop(key, None)

    def _refuse(
        self, tool: Tool, verdict: Verdict, person: Person | None, origin: str, language: str = "de"
    ) -> ToolResult:
        """Log a call that is refused and answer it. A call a rule forbids always gets the same answer."""
        self._refused(tool, verdict, person.id if person is not None else None, origin, verdict.reason)
        say = self._away(tool, verdict, language, nothing_done=True)
        say = say or PLAYER_PROBLEMS.get(verdict.reason, REFUSED)
        return ToolResult(say, ok=False, outcome="refused")

    def _refused(self, tool: Tool, verdict: Verdict, person_id: int | None, origin: str, detail: str) -> None:
        self.book.log(
            "refused",
            tool=tool.name,
            targets=_names(verdict.targets),
            person_id=person_id,
            via=origin,
            detail=detail,
            now=self._now(),
        )

    def _log(
        self, event: str, approval: Approval, *, person_id: int | None = None, via: str = "", detail: str = ""
    ) -> None:
        if event != "requested":
            self._deadlines.pop(approval.id, None)
        self.book.log(
            event,
            approval_id=approval.id,
            tool=approval.tool,
            targets=_names(approval.targets),
            person_id=person_id,
            via=via,
            detail=detail,
            now=self._now(),
        )


def _of_routine(origin: str) -> bool:
    """Whether a call comes from a routine, going by where the code that carried it out says."""
    return origin.partition(":")[0] == "routine"


def _only_by_clock(routine: Routine) -> bool:
    """Whether the clock alone decides that a routine runs. Every other kind counts as a voice."""
    return routine.trigger.get("type") in CLOCK_TRIGGERS and all(
        condition.get("type") in CLOCK_CONDITIONS for condition in routine.conditions
    )


def _names(targets: list[dict[str, str]]) -> str:
    return "; ".join(target["name"] for target in targets)
