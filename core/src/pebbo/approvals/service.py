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
step and the stored call runs once, at that moment.

A routine the owner approved carries that approval for exactly the actions Pebbo spelled out
to the owner, as long as they still do what was read out then. Anything else a routine calls
is held like any other call, so approving a routine never hands out the owner's rights.

The log keeps who asked, who decided and what happened, with the tool and the names of the
devices. It never holds arguments, and an approval's own arguments are removed when it closes.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from loguru import logger

from pebbo.approvals.policy import (
    DEVICE_INTENTS,
    ToolInfo,
    ToolSource,
    Verdict,
    as_target,
    classify,
    definition,
    device_default,
    kind,
    tool_default,
)
from pebbo.approvals.storage import Approval, ApprovalBook, AuditEntry, Policy, Rule, Status, approval_book
from pebbo.routines.storage import routine_book
from pebbo.store import Person, Store
from pebbo.tools.registry import Tool, ToolContext, ToolRegistry, ToolResult, passive

# How long an approval can be given. After that the request is gone and must be made again.
APPROVAL_SECONDS = 5 * 60
# Requests of one person that may wait at the same time.
MAX_OPEN = 5
# Roles that may confirm their own request on their own phone when a rule asks for "confirm".
CONFIRMING_ROLES = ("owner", "adult")

ASK_YOURSELF = "Das mache ich erst, wenn du es in der App freigibst."
ASK_OWNER_YOURSELF = "Das mache ich erst, wenn du es in der App oder im Kontrollzentrum freigibst."
ASK_OWNER = "Das mache ich erst, wenn der Besitzer es freigibt."
STILL_WAITING = "Die Freigabe dafür ist noch offen."
REFUSED = "Das darf ich nicht."
UNKNOWN_DEVICE = "Dieses Gerät finde ich nicht."
GUEST = "Das geht nur mit einer Freigabe, und dafür muss ich dich kennen."
NO_APPROVER = "Das braucht eine Freigabe, und gerade kann sie niemand geben."
TOO_MANY = "Es warten schon zu viele Freigaben von dir. Entscheide zuerst die offenen."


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
        for approval in self.book.interrupted():
            # The core stopped while this call ran. Whether it took effect is unknown, so it is
            # never repeated.
            self._log("failed", approval, detail="interrupted")

    def add_source(self, source: ToolSource) -> None:
        """Use another source of tools that knows its tools and devices."""
        self._sources.append(source)

    # The guard ------------------------------------------------------------

    async def check(self, tool: Tool, arguments: dict[str, Any], context: ToolContext) -> ToolResult | None:
        """Let a harmless call run, refuse a forbidden one and hold a sensitive one for approval."""
        devices = await self._devices(tool)
        # Reading the devices took a moment: the people are read only now, so their roles are current.
        actor = context.person = self._person(context.person)
        requester = self._person(context.requester) if context.requester is not None else actor
        denied = self.registry.denial(tool, context)
        if denied is not None:
            return ToolResult(ok=False, outcome="denied") if passive(arguments) else denied
        verdict = self._verdict(tool, arguments, devices)
        if verdict.policy == "allow":
            return None
        if verdict.policy != "refuse" and self._routine_covers(tool, arguments, verdict, context.origin):
            return None
        if passive(arguments):
            # Something the agent chose on its own is not worth a request or a refusal.
            return ToolResult(ok=False, outcome="denied")
        person_id = requester.id if requester else None
        if verdict.policy == "refuse":
            self._refused(tool, verdict, person_id, context.origin, verdict.reason)
            say = UNKNOWN_DEVICE if verdict.reason == "unknown target" else REFUSED
            return ToolResult(say, ok=False, outcome="refused")
        if actor is None or requester is None:
            self._refused(tool, verdict, None, context.origin, "guest")
            return ToolResult(GUEST, ok=False, outcome="refused")
        binding = self._bind(tool, arguments, verdict, actor, requester, context.origin)
        if binding.approver is None:
            self._refused(tool, verdict, requester.id, context.origin, "no approver")
            return ToolResult(NO_APPROVER, ok=False, outcome="refused")
        now = self._now()
        self._expire(now)
        approval, new = self.book.add(
            tool=tool.name,
            source=tool.source,
            arguments=arguments,
            targets=verdict.targets,
            policy=verdict.policy,
            reason=verdict.reason,
            origin=context.origin,
            actor_id=actor.id,
            requester_id=requester.id,
            approver_id=binding.approver.id,
            digest=binding.digest,
            now=now,
            expires_at=now + self._lifetime,
            max_open=MAX_OPEN,
        )
        if approval is None:
            self._refused(tool, verdict, requester.id, context.origin, "too many")
            return ToolResult(TOO_MANY, ok=False, outcome="refused")
        if not new:
            return ToolResult(STILL_WAITING, ok=False, outcome="held", data={"approval_id": approval.id})
        self._log("requested", approval, person_id=requester.id, via=context.origin, detail=verdict.reason)
        logger.info("Approval {} requested for {}", approval.id, tool.name)
        if binding.approver.id != requester.id:
            say = ASK_OWNER
        else:
            say = ASK_OWNER_YOURSELF if requester.role == "owner" else ASK_YOURSELF
        return ToolResult(say, ok=False, outcome="held", data={"approval_id": approval.id})

    def _routine_covers(self, tool: Tool, arguments: dict[str, Any], verdict: Verdict, origin: str) -> bool:
        """Whether the owner already approved exactly this call as an action of a routine.

        The routine must still be active and approved by someone who is the owner now. The call
        must be one of its stored actions, one that Pebbo itself spelled out when the owner
        approved, and it must still do the same to the same devices of a current overview. A
        script, a tool Pebbo cannot look into and a call without an overview are never covered.
        """
        kind, _, number = origin.partition(":")
        if kind != "routine" or not number.isdigit() or not verdict.targets:
            return False
        routine = routine_book(self.store).routine(int(number))
        if routine is None or routine.status != "active" or not routine.needs_owner:
            return False
        approver = self.store.person(routine.approved_by) if routine.approved_by is not None else None
        if approver is None or approver.role != "owner":
            return False
        plan = self.registry.preview(tool.name, arguments)
        covered = (
            bool(plan.text)
            and not plan.problem
            and any(
                action.get("type") == "tool"
                and action.get("tool") == tool.name
                and action.get("arguments", {}) == arguments
                and action.get("guarded") is True
                and action.get("spoken") == plan.text
                for action in routine.actions
            )
        )
        if covered:
            self.book.log(
                "covered",
                tool=tool.name,
                targets=_names(verdict.targets),
                person_id=approver.id,
                via=origin,
                detail=verdict.reason,
                now=self._now(),
            )
        return covered

    # Decisions ------------------------------------------------------------

    async def decide(self, approval_id: int, approve: bool, *, by: Person | None, via: str) -> Approval:
        """Approve and run, deny or withdraw a waiting approval.

        ``by`` is the person of the paired phone the decision comes from. ``None`` is the control
        centre on this computer, which acts for the owner. Raises :class:`ApprovalError`.
        """
        now = self._now()
        self._expire(now)
        approval = self.book.approval(approval_id)
        decider = self._decider(by)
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
        tool = self.registry.get(approval.tool)
        devices = await self._devices(tool, fresh=True) if tool is not None else None
        # Nothing is awaited from here until the approval is used up, so what is checked now is
        # what holds when the call starts: the people and their roles, the rules, the tool and
        # its source, and the devices just read.
        decider = self._decider(by)
        actor, requester = self.store.person(approval.actor_id), self.store.person(approval.requester_id)
        problem = self._changed(approval, tool, devices, decider, actor, requester)
        if problem or tool is None or decider is None or actor is None or requester is None:
            decided_by = decider.id if decider is not None else None
            if not self.book.close(approval.id, "invalid", self._now(), decided_by, via):
                raise ApprovalError("closed")
            self._log("invalid", approval, person_id=decided_by, via=via, detail=problem)
            return self._closed(approval.id)
        if not self.book.claim(approval.id, decider.id, via, self._now()):
            # Someone else decided in the same moment, or the time just ran out.
            raise ApprovalError("closed")
        self._log("approved", approval, person_id=decider.id, via=via)
        logger.info("Approval {} given, running {}", approval.id, tool.name)
        await self._run(tool, approval, actor, requester)
        return self._closed(approval.id)

    def _changed(
        self,
        approval: Approval,
        tool: Tool | None,
        devices: list[dict[str, str]] | None,
        decider: Person | None,
        actor: Person | None,
        requester: Person | None,
    ) -> str:
        """Why an approval no longer covers what would run now, as a code, or "" if it still does."""
        if tool is None:
            return "tool"
        if decider is None or actor is None or requester is None:
            return "person"
        verdict = self._verdict(tool, approval.arguments, devices)
        binding = self._bind(tool, approval.arguments, verdict, actor, requester, approval.origin)
        if binding.approver is None or binding.approver.id != decider.id:
            return "approver"
        if verdict.policy != approval.policy or binding.digest != approval.digest:
            return "changed"
        if self.registry.denial(tool, ToolContext(self.store, actor)) is not None:
            return "permission"
        return ""

    async def _run(self, tool: Tool, approval: Approval, actor: Person, requester: Person) -> None:
        """Run the approved call once. A failure is final: the approval is used up either way."""
        context = ToolContext(self.store, actor, origin=f"approval:{approval.id}", requester=requester)
        try:
            result = await tool.run(context, dict(approval.arguments))
        except Exception as error:
            # No traceback and no message: either could repeat the arguments.
            logger.warning("Approved call {} failed: {}", approval.id, type(error).__name__)
            result = ToolResult(ok=False, outcome="failed")
        outcome = result.outcome or ("done" if result.ok else "failed")
        self.book.finish(approval.id, "done" if result.ok else "failed", outcome)
        self._log("executed" if result.ok else "failed", approval, person_id=actor.id, detail=outcome)

    def _closed(self, approval_id: int) -> Approval:
        approval = self.book.approval(approval_id)
        if approval is None:
            raise ApprovalError("missing")
        return approval

    # Who may see and decide -----------------------------------------------

    def _decider(self, by: Person | None) -> Person | None:
        """Who decides, read again from the database. The control centre acts for the owner."""
        if by is not None:
            return self.store.person(by.id)
        return next((person for person in self.store.people() if person.role == "owner"), None)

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

        The rule remembers the definition of the tool and the kind of the device as they are now.
        It can always make things stricter, but relaxes only what it was made for.
        """
        tool, device = tool.strip(), " ".join(device.split()).casefold()
        if not tool and not device:
            raise ValueError("A rule needs a tool or a device.")
        found = self.registry.get(tool) if tool else None
        if tool and found is None:
            raise LookupError(tool)
        made_for = ""
        if device:
            for target in await self.devices():
                names = [part.strip().casefold() for part in target["name"].split(",")]
                if device in names:
                    made_for = kind(target["domain"], target["kind"])
                    break
        current = definition(found, self._info(found)) if found is not None else ""
        rule = self.book.set_rule(tool, device, policy, made_for, current)
        self.book.log("rule", tool=tool, targets=device, detail=policy, now=self._now())
        return rule

    def remove_rule(self, rule_id: int) -> bool:
        rule = self.book.remove_rule(rule_id)
        if rule is not None:
            self.book.log("rule", tool=rule.tool, targets=rule.device, detail="removed", now=self._now())
        return rule is not None

    async def devices(self) -> list[dict[str, str]]:
        """Every device in the current overviews, each with its source and what it needs by default."""
        found: list[dict[str, str]] = []
        for source in sorted({tool.source for tool in self.registry.tools()}):
            for known in self._sources:
                for device in await known.overview(source) or []:
                    target = as_target(device)
                    found.append({**target, "source": source, "default": device_default(target)[0]})
        return found

    def tools(self) -> list[tuple[Tool, Policy, str, str]]:
        """Every tool with what it needs without a rule, why, and its current definition."""
        listed = []
        for tool in self.registry.tools():
            info = self._info(tool)
            by_device = info is not None and info.overview and info.intent in DEVICE_INTENTS
            # A device action is decided by the devices it reaches.
            needs: tuple[Policy, str] = ("allow", "device") if by_device else tool_default(tool, info)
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
        if known is None or not known[1].overview:
            return None
        return await known[0].overview(tool.source, fresh=fresh)

    def _verdict(
        self, tool: Tool, arguments: dict[str, Any], devices: list[dict[str, str]] | None
    ) -> Verdict:
        return classify(tool, self._info(tool), arguments, devices, self.book.rules())

    def _person(self, person: Person | None) -> Person | None:
        return self.store.person(person.id) if person is not None else None

    def _approver(self, policy: Policy, actor: Person, requester: Person) -> Person | None:
        """Who is meant to approve: the person who asked, if a rule allows that, otherwise the owner.

        A person confirms their own request only when it runs with their own permissions, their
        role allows it and they have a phone to confirm on. The owner can use the control centre.
        """
        own = policy == "confirm" and requester.id == actor.id and requester.role in CONFIRMING_ROLES
        if own and (
            requester.role == "owner" or any(p.person_id == requester.id for p in self.store.phones())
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
    ) -> _Binding:
        approver = self._approver(verdict.policy, actor, requester)
        bound = {
            "tool": tool.name,
            "source": tool.source,
            "definition": definition(tool, self._info(tool)),
            "arguments": arguments,
            "targets": verdict.targets,
            "policy": verdict.policy,
            "origin": origin,
            "actor": [actor.id, actor.role],
            "requester": [requester.id, requester.role],
            "approver": [approver.id, approver.role] if approver is not None else None,
        }
        text = json.dumps(bound, sort_keys=True, ensure_ascii=False, default=str)
        return _Binding(verdict, actor, requester, approver, hashlib.sha256(text.encode()).hexdigest())

    # Log ------------------------------------------------------------------

    def _expire(self, now: float) -> None:
        for approval in self.book.expire(now):
            self._log("expired", approval)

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


def _names(targets: list[dict[str, str]]) -> str:
    return "; ".join(target["name"] for target in targets)
