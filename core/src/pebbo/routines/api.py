"""Control centre API for routines: list, pause and resume, approve, test, delete, run log.

Like the rest of the control centre it answers only on this computer (see ``pebbo.access``)
and acts for the owner, so approving a routine here is the owner's approval.

A page can show a routine that was changed, deleted or replaced since. So every decision names the
``version`` it was made for, as the list gave it out. If that is no longer the routine as it would
be listed now, the answer is 409 and nothing happens. The same goes for a page that sends none.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from pebbo.routines.engine import RoutineScheduler
from pebbo.routines.storage import Routine, RoutineRun
from pebbo.routines.tools import approve, dry_run, routine_text, shown_version
from pebbo.store import Person, Store

GONE = "Diese Routine gibt es nicht mehr."
OUTDATED = "Diese Ansicht der Routine ist nicht mehr aktuell. Lies sie noch einmal und entscheide dann."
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


class RoutineStatusIn(BaseModel):
    status: Literal["active", "paused"]
    version: str = ""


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


def routines_router(store: Store, scheduler: RoutineScheduler) -> APIRouter:
    router = APIRouter(prefix="/api/control")
    book = scheduler.book

    def read_out(routine: Routine) -> str:
        # Described for the person who taught it, as they would hear it.
        return routine_text(routine, store, store.person(routine.person_id))

    def out(routine: Routine) -> RoutineOut:
        description = read_out(routine)
        return RoutineOut(
            id=routine.id,
            version=shown_version(routine, description),
            person_id=routine.person_id,
            name=routine.name,
            text=routine.text,
            description=description,
            status=routine.status,
            waiting_for_owner=routine.waiting_for_owner,
            needs_owner=routine.needs_owner,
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

    def current_owner() -> Person | None:
        return next((person for person in store.people() if person.role == "owner"), None)

    @router.get("/routines")
    def routines() -> list[RoutineOut]:
        return [out(routine) for routine in book.routines()]

    @router.post("/routines/{routine_id}/status")
    async def set_status(routine_id: int, body: RoutineStatusIn) -> RoutineOut:
        routine = shown(routine_id, body.version)
        if body.status == "active":
            if routine.status == "draft" and not routine.waiting_for_owner:
                raise HTTPException(400, "Diese Routine hat die Person noch nicht bestätigt.")
            owner = current_owner()
            if routine.needs_owner and owner is None:
                raise HTTPException(409, "Diese Routine kann nur ein Besitzer freigeben, und es gibt keinen.")

            def approver() -> Person | None:
                # Reading the devices took a moment. The page must still show what there is.
                shown(routine_id, body.version)
                now = current_owner()
                return now if now is not None and owner is not None and now.id == owner.id else None

            if routine.needs_owner:
                changed = await approve(scheduler.engine.registry, book, routine, approver)
            else:
                changed = book.activate(routine)
        else:
            if routine.status == "draft":
                raise HTTPException(400, "Ein Entwurf kann nicht pausiert werden.")
            changed = book.set_status(routine, "paused")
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
        return RoutineTestOut(say=say, run=_run(run))

    @router.get("/routine-runs")
    def runs(routine_id: int | None = None, limit: int = 50) -> list[RoutineRunOut]:
        return [_run(run) for run in book.runs(routine_id, limit=max(1, min(limit, 200)))]

    return router
