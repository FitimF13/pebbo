"""HTTP routes for approvals: the control centre on this computer and the paired phones.

The control centre answers only on this computer and acts for the owner (see ``pebbo.access``).
A phone acts for the person it was paired for: its token is looked up on every request, and
the service reads that person and their role again before a decision counts. Neither route
takes a tool or arguments from the client. A decision names an approval, and what runs is what
the core stored when the request was made.
"""

# No "from __future__ import annotations": FastAPI must see the local dependency type.
from collections.abc import Callable
from dataclasses import replace
from typing import Annotated, Any, Literal, Protocol

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from pebbo.approvals.policy import made_for, names
from pebbo.approvals.service import ApprovalError, Approvals
from pebbo.approvals.storage import Approval, NumberUnavailable, Policy, Rule, Status
from pebbo.phones import RowId
from pebbo.store import Person, Phone, Store

_ERRORS = {
    "missing": (404, "Diese Freigabe gibt es nicht."),
    "forbidden": (403, "Diese Freigabe kannst du nicht erteilen."),
    "closed": (409, "Diese Freigabe ist nicht mehr offen."),
}


class PersonRef(BaseModel):
    id: int
    # Empty if the person was removed in the meantime.
    name: str


class TargetOut(BaseModel):
    name: str
    domain: str
    area: str
    kind: str


Dispatch = Literal["not_sent", "rejected", "completed", "unknown"]


def _dispatch(approval: Approval) -> Dispatch | None:
    """Only an explicit result can settle a failed call, including on earlier cores."""
    if approval.status in ("pending", "executing"):
        return None
    if approval.status == "done":
        return "completed"
    if approval.status != "failed" or approval.outcome == "not_sent":
        return "not_sent"
    return "rejected" if approval.outcome == "rejected" else "unknown"


class ApprovalOut(BaseModel):
    id: int
    tool: str
    source: str
    # The exact arguments the call will run with. Empty once the approval is closed. ``None``
    # when they are not this person's to read: what someone told one of Pebbo's own tools.
    arguments: dict[str, Any] | None
    targets: list[TargetOut]
    policy: Literal["confirm", "owner"]
    reason: str
    origin: str
    actor: PersonRef
    requester: PersonRef
    approver: PersonRef
    status: Status
    dispatch: Dispatch | None
    outcome: str
    created_at: float
    expires_at: float
    decided_at: float | None
    # What the person asking may do with it right now.
    can_approve: bool
    can_deny: bool


class DecisionIn(BaseModel):
    approve: bool


class AuditOut(BaseModel):
    id: int
    at: float
    event: str
    approval_id: int | None
    tool: str
    targets: str
    person_id: int | None
    via: str
    detail: str


class RuleIn(BaseModel):
    # A tool's name in the registry and a device's name. One of them may be empty.
    tool: str = Field(default="", max_length=64)
    device: str = Field(default="", max_length=120)
    policy: Policy


class RuleOut(BaseModel):
    id: int
    tool: str
    device: str
    policy: Policy
    # False when the tool or the device is not, or no longer, the one thing the rule was made
    # for: the tool changed, the device is of another kind, in another room or of another
    # source, or several devices share the name. Such a rule still makes things stricter, but
    # relaxes nothing until the owner sets it again.
    current: bool
    updated_at: float


class ToolPolicyOut(BaseModel):
    name: str
    source: str
    # What the tool needs without a rule, and why. "device": the devices it reaches decide.
    default: Policy
    reason: str


class DevicePolicyOut(BaseModel):
    name: str
    domain: str
    area: str
    kind: str
    source: str
    default: Policy


class RulesOut(BaseModel):
    rules: list[RuleOut]
    tools: list[ToolPolicyOut]
    devices: list[DevicePolicyOut]


class Caller(Protocol):
    """Who a request of the app comes from (``pebbo.phones.AppSession``)."""

    @property
    def phone(self) -> Phone: ...

    @property
    def person(self) -> Person: ...

    @property
    def token_hash(self) -> str: ...


def _error(error: ApprovalError) -> HTTPException:
    status, message = _ERRORS.get(error.code, (400, "Das geht gerade nicht."))
    return HTTPException(status, message)


def _out(store: Store, approvals: Approvals, approval: Approval, viewer: Person | None) -> ApprovalOut:
    # The stored request is void, but a backup can predate its execution. Older clients
    # promise nothing ran for every invalid request, even when dispatch is unknown.
    if approval.status == "invalid" and approval.outcome == "restart":
        approval = replace(approval, status="failed")

    def ref(person_id: int) -> PersonRef:
        person = store.person(person_id)
        return PersonRef(id=person_id, name=person.name if person else "")

    return ApprovalOut(
        id=approval.id,
        tool=approval.tool,
        source=approval.source,
        arguments=approvals.arguments_for(approval, viewer),
        targets=[TargetOut(**target) for target in approval.targets],
        policy="confirm" if approval.policy == "confirm" else "owner",
        reason=approval.reason,
        origin=approval.origin,
        actor=ref(approval.actor_id),
        requester=ref(approval.requester_id),
        approver=ref(approval.approver_id),
        status=approval.status,
        dispatch=_dispatch(approval),
        outcome=approval.outcome,
        created_at=approval.created_at,
        expires_at=approval.expires_at,
        decided_at=approval.decided_at,
        can_approve=viewer is not None and approvals.may_approve(approval, viewer),
        can_deny=viewer is not None and approvals.may_deny(approval, viewer),
    )


def approval_control_router(store: Store, approvals: Approvals) -> APIRouter:
    """Approvals, rules and the log for the control centre, which acts for the owner."""
    router = APIRouter(prefix="/api/control/approvals")

    def owner() -> Person | None:
        return next((person for person in store.people() if person.role == "owner"), None)

    @router.get("")
    def listed() -> list[ApprovalOut]:
        viewer = owner()
        return [_out(store, approvals, approval, viewer) for approval in approvals.visible(None)]

    @router.get("/audit")
    def audit(limit: int = 100) -> list[AuditOut]:
        entries = approvals.audit(max(1, min(limit, 500)))
        return [
            AuditOut(
                id=entry.id,
                at=entry.at,
                event=entry.event,
                approval_id=entry.approval_id,
                tool=entry.tool,
                targets=entry.targets,
                person_id=entry.person_id,
                via=entry.via,
                detail=entry.detail,
            )
            for entry in entries
        ]

    def rule_out(rule: Rule, definitions: dict[str, str], devices: list[dict[str, str]]) -> RuleOut:
        tool_fits = not rule.tool or definitions.get(rule.tool) == rule.definition
        meant = [device for device in devices if rule.device in names(device)]
        device_fits = not rule.device or (
            len([device for device in meant if device["source"] == rule.source]) == 1
            and all(made_for(device) == rule.domain for device in meant if device["source"] == rule.source)
        )
        return RuleOut(
            id=rule.id,
            tool=rule.tool,
            device=rule.device,
            policy=rule.policy,
            current=tool_fits and device_fits,
            updated_at=rule.updated_at,
        )

    @router.get("/rules")
    async def rules() -> RulesOut:
        tools, devices = approvals.tools(), await approvals.devices()
        definitions = {tool.name: definition for tool, _default, _reason, definition in tools}
        return RulesOut(
            rules=[rule_out(rule, definitions, devices) for rule in approvals.book.rules()],
            tools=[
                ToolPolicyOut(name=tool.name, source=tool.source, default=default, reason=reason)
                for tool, default, reason, _definition in tools
            ],
            devices=[DevicePolicyOut(**device) for device in devices],  # type: ignore[arg-type]
        )

    @router.put("/rules")
    async def set_rule(body: RuleIn) -> RuleOut:
        try:
            rule = await approvals.set_rule(body.tool, body.device, body.policy)
        except NumberUnavailable as error:
            raise HTTPException(503, "Die Regel konnte nicht gespeichert werden.") from error
        except LookupError as error:
            raise HTTPException(404, "Dieses Werkzeug gibt es nicht.") from error
        except ValueError as error:
            raise HTTPException(400, "Eine Regel braucht ein Werkzeug oder ein Gerät.") from error
        tools, devices = approvals.tools(), await approvals.devices()
        return rule_out(rule, {tool.name: definition for tool, _d, _r, definition in tools}, devices)

    @router.delete("/rules/{rule_id}", status_code=204)
    def remove_rule(rule_id: RowId) -> None:
        if not approvals.remove_rule(rule_id):
            raise HTTPException(404, "Diese Regel gibt es nicht.")

    @router.post("/{approval_id}")
    async def decide(approval_id: RowId, body: DecisionIn) -> ApprovalOut:
        try:
            approval = await approvals.decide(approval_id, body.approve, by=None, via="control centre")
        except ApprovalError as error:
            raise _error(error) from error
        return _out(store, approvals, approval, owner())

    return router


def add_app_routes(
    router: APIRouter, session: Callable[..., Any], store: Store, approvals: Approvals
) -> None:
    """The approvals of the phone's person: those they asked for and those they are to decide."""
    Session = Annotated[Caller, Depends(session)]

    @router.get("/approvals")
    def listed(current: Session) -> list[ApprovalOut]:
        return [
            _out(store, approvals, approval, current.person) for approval in approvals.visible(current.person)
        ]

    @router.post("/approvals/{approval_id}")
    async def decide(approval_id: RowId, body: DecisionIn, current: Session) -> ApprovalOut:
        try:
            approval = await approvals.decide(
                approval_id,
                body.approve,
                by=current.person,
                via=f"phone:{current.phone.id}",
                pairing=current.token_hash,
            )
        except ApprovalError as error:
            raise _error(error) from error
        return _out(store, approvals, approval, store.person(current.person.id))
