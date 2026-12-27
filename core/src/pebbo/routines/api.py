"""Control centre API for routines: list, change, pause and resume, approve, test, delete, run log.

Like the rest of the control centre it answers only on this computer (see ``pebbo.access``)
and acts for the owner, so approving a routine here is the owner's approval.

A page can show a routine that was changed, deleted or replaced since. So every decision names the
``version`` it was made for, as the list gave it out. If that is no longer the routine as it would
be listed now, the answer is 409 and nothing happens. The same goes for a page that sends none.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from pebbo.approvals.service import Approvals, RoutinePreview
from pebbo.languages import within
from pebbo.routines.engine import RoutineScheduler, approved
from pebbo.routines.model import RoutineError, on_days, with_text
from pebbo.routines.storage import Routine, RoutineRun
from pebbo.routines.tools import dry_run, routine_text, shown_version
from pebbo.store import Person, Store
from pebbo.tools.mcp import blocked_for

GONE = "Diese Routine gibt es nicht mehr."
# The routine changed, or the page is an old one. The core cannot tell which, so this claims neither.
OUTDATED = (
    "Diese Ansicht der Routine ist nicht mehr aktuell. Lade die Seite neu, lies die Routine noch einmal "
    "und entscheide dann."
)
NOT_CONFIRMED = "Diese Routine hat die Person noch nicht bestätigt."
OLD_PAGE = "Diese Seite ist älter als der Kern. Lade sie bitte neu."


class RoutineOut(BaseModel):
    id: int
    # Names exactly what is shown here. A decision has to send it back.
    version: str
    person_id: int
    name: str
    text: str
    description: str
    status: Literal["draft", "active", "paused"]
    waiting_for_owner: bool
    needs_owner: bool
    # A paused one whose approval is missing or lapsed, so letting it run again here approves it anew.
    approval_missing: bool
    needs_review: bool
    review_unavailable: bool
    # The integrations it needs that are blocked. It stays as it is, but those steps do nothing.
    blocked: list[str]
    trigger: dict[str, Any]
    conditions: list[dict[str, Any]]
    actions: list[dict[str, Any]]
    report: bool
    cooldown_minutes: int
    daily_limit: int
    created_at: float
    last_run_at: float | None


class RoutineRunOut(BaseModel):
    id: int
    routine_id: int
    started_at: float
    trigger: str
    conditions: list[dict[str, Any]]
    actions: list[dict[str, Any]]
    result: str
    dry_run: bool


class RoutineView(BaseModel):
    version: str = ""


class RoutineStatusIn(RoutineView):
    status: Literal["active", "paused"]
    preview: str = ""
    # The page asked for the approval. An older page says "resume" and does not send this.
    approve: bool = False


class StepText(BaseModel):
    step: int
    text: str = Field(max_length=500)


class RoutineEdit(RoutineView):
    """What is left out stays as it is. Devices are changed only by teaching the routine again."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, max_length=200)
    at: str | None = Field(None, pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    # Monday is 0. All seven are every day.
    weekdays: list[Annotated[int, Field(ge=0, le=6)]] | None = Field(None, min_length=1, max_length=7)
    cooldown_minutes: int | None = Field(None, ge=0, le=7 * 24 * 60)
    texts: list[StepText] = Field([], max_length=10)


class RoutineTestOut(BaseModel):
    say: str
    run: RoutineRunOut


def _run(run: RoutineRun) -> RoutineRunOut:
    return RoutineRunOut(
        id=run.id,
        routine_id=run.routine_id,
        started_at=run.started_at,
        trigger=run.trigger,
        conditions=run.conditions,
        actions=run.actions,
        result=run.result,
        dry_run=run.dry_run,
    )


def routines_router(store: Store, scheduler: RoutineScheduler, approvals: Approvals) -> APIRouter:
    router = APIRouter(prefix="/api/control")
    book = scheduler.book

    def read_out(routine: Routine) -> str:
        # Described for the person who taught it, as they would hear it.
        return routine_text(routine, store, store.person(routine.person_id))

    def out(routine: Routine) -> RoutineOut:
        saved = routine.status != "draft" or routine.waiting_for_owner
        review = approvals.routine_review(routine) if saved else None
        description = read_out(routine)
        return RoutineOut(
            id=routine.id,
            version=shown_version(routine, description),
            person_id=routine.person_id,
            name=routine.name,
            text=routine.text,
            description=within(description, store.language),
            status=routine.status,
            waiting_for_owner=routine.waiting_for_owner,
            needs_owner=routine.needs_owner,
            approval_missing=needs_approval(routine),
            needs_review=review == "required",
            review_unavailable=review == "unavailable",
            blocked=blocked_for(store, routine.actions),
            trigger=routine.trigger,
            conditions=routine.conditions,
            actions=routine.actions,
            report=routine.report,
            cooldown_minutes=routine.cooldown_minutes,
            daily_limit=routine.daily_limit,
            created_at=routine.created_at,
            last_run_at=routine.last_run_at,
        )

    def require(routine_id: int) -> Routine:
        routine = book.routine(routine_id)
        if routine is None:
            raise HTTPException(404, GONE)
        return routine

    def shown(routine_id: int, version: str) -> Routine:
        """The routine, if it is still what the page showed when someone decided."""
        routine = require(routine_id)
        if not version:
            raise HTTPException(409, OLD_PAGE)
        if version != shown_version(routine, read_out(routine)):
            raise HTTPException(409, OUTDATED)
        return routine

    def needs_approval(routine: Routine) -> bool:
        """Whether a paused one runs again only with a new approval."""
        return routine.status == "paused" and not approved(store, routine)

    def current_owner() -> Person | None:
        return next((person for person in store.people() if person.role == "owner"), None)

    def approver_for(routine_id: int, version: str) -> Callable[[], Person | None]:
        owner = current_owner()
        if owner is None:
            raise HTTPException(409, "Diese Routine kann nur ein Besitzer freigeben, und es gibt keinen.")

        def approver() -> Person | None:
            # Reading the devices took a moment. The page and the owner must still match.
            shown(routine_id, version)
            now = current_owner()
            return now if now == owner else None

        return approver

    @router.get("/routines")
    async def routines() -> list[RoutineOut]:
        return [out(routine) for routine in book.routines()]

    @router.post("/routines/{routine_id}/preview")
    async def preview(routine_id: int, body: RoutineView) -> RoutinePreview:
        routine = shown(routine_id, body.version)
        if (routine.status == "draft" and not routine.waiting_for_owner) or not (
            routine.unmarked or (routine.reviewed and routine.status != "active")
        ):
            raise HTTPException(409, OUTDATED)

        return await approvals.preview_routine(routine, approver_for(routine_id, body.version), body.version)

    @router.post("/routines/{routine_id}/status")
    async def set_status(routine_id: int, body: RoutineStatusIn) -> RoutineOut:
        routine = shown(routine_id, body.version)
        if body.status == "active":
            if routine.status == "draft" and not routine.waiting_for_owner:
                raise HTTPException(400, NOT_CONFIRMED)
            if needs_approval(routine) and not (body.approve or body.preview):
                raise HTTPException(409, OUTDATED)
            if routine.needs_owner or body.preview:
                changed = await approvals.approve_routine(
                    routine,
                    approver_for(routine_id, body.version),
                    preview=body.preview,
                    version=body.version,
                )
            else:
                if approvals.routine_review(routine) == "required":
                    raise HTTPException(409, OUTDATED)
                changed = book.activate(routine)
        else:
            if routine.status == "draft":
                raise HTTPException(400, "Ein Entwurf kann nicht pausiert werden.")
            changed = book.set_status(routine, "paused")
        if changed is None:
            raise HTTPException(409, OUTDATED)
        return out(changed)

    @router.patch("/routines/{routine_id}")
    def edit(routine_id: int, body: RoutineEdit) -> RoutineOut:
        routine = shown(routine_id, body.version)
        if routine.status == "draft" and not routine.waiting_for_owner:
            raise HTTPException(400, NOT_CONFIRMED)
        name = routine.name if body.name is None else " ".join(body.name.split())
        if not name:
            raise HTTPException(400, "Die Routine braucht einen Namen.")
        trigger, conditions, actions = routine.trigger, routine.conditions, routine.actions
        if body.at is not None:
            if trigger["type"] != "time":
                raise HTTPException(400, "Diese Routine startet nicht zu einer Uhrzeit.")
            trigger = {**trigger, "at": body.at}
        if body.weekdays is not None:
            trigger, conditions = on_days(trigger, conditions, body.weekdays)
        try:
            for change in body.texts:
                actions = with_text(actions, change.step, change.text)
        except RoutineError as error:
            raise HTTPException(400, f"{error}") from error
        cooldown = routine.cooldown_minutes if body.cooldown_minutes is None else body.cooldown_minutes
        changed = book.edit(routine, name, trigger, conditions, actions, cooldown)
        if changed is None:
            raise HTTPException(409, OUTDATED)
        return out(changed)

    @router.delete("/routines/{routine_id}", status_code=204)
    def delete(routine_id: int, version: str = "") -> None:
        if not book.delete(shown(routine_id, version)):
            raise HTTPException(409, OUTDATED)

    @router.post("/routines/{routine_id}/test")
    async def test(routine_id: int) -> RoutineTestOut:
        routine = require(routine_id)
        tried = await dry_run(scheduler.engine, routine)
        if tried is None:
            raise HTTPException(404, GONE)
        say, run = tried
        return RoutineTestOut(say=within(say, store.language), run=_run(run))

    @router.get("/routine-runs")
    def runs(routine_id: int | None = None, limit: int = 50) -> list[RoutineRunOut]:
        return [_run(run) for run in book.runs(routine_id, limit=max(1, min(limit, 200)))]

    return router
