"""Routines in the phone app: list them, pause and resume them, delete them, see the last run.

A phone acts for its person and may do what they may do in the chat (``pebbo.routines.tools``):
people manage their own routines, the owner all of them. Teaching, changing and approving are not
here: that takes a conversation or the control centre.

Every decision names the ``version`` it was made for, as in the control centre, and the statement
that carries it out expects that version, this pairing and the person's role as they were checked.
"""

# No "from __future__ import annotations": FastAPI must see the local dependency type.
from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from pebbo.languages import within
from pebbo.phones import AppSession, RowId
from pebbo.routines.storage import PairedPerson, Routine, RoutineRun, RunResult, routine_book
from pebbo.routines.tools import Resume, may_resume, routine_text, saved_routines, shown_version
from pebbo.store import Person, Store
from pebbo.tools.mcp import blocked_for

GONE = "Diese Routine gibt es nicht mehr."
OUTDATED = "Diese Routine hat sich inzwischen geändert. Getan habe ich nichts."
NOT_YET = "Diese Routine wartet noch auf die Freigabe im Kontrollzentrum."
REFUSED: dict[Resume, str] = {
    "approval": "Diese Routine muss zuerst der Besitzer im Kontrollzentrum freigeben.",
    "owner": "Diese Routine darf nur der Besitzer wieder laufen lassen.",
}


class RoutinePersonOut(BaseModel):
    id: int
    name: str


class LastRunOut(BaseModel):
    started_at: float
    result: RunResult


class AppRoutineOut(BaseModel):
    id: int
    # Names exactly what is shown here. A decision has to send it back.
    version: str
    name: str
    description: str
    # Who taught it. The owner also sees the routines of others.
    person: RoutinePersonOut
    # waiting: the person said yes, the owner has not approved it yet.
    status: Literal["active", "paused", "waiting"]
    # A step needs an integration that is blocked, so it does nothing until the owner moves that.
    blocked: bool
    # Whether this person can let it run, or what that takes.
    resume: Resume
    last_run: LastRunOut | None


class StatusIn(BaseModel):
    status: Literal["active", "paused"]
    version: str = Field(max_length=100)


def _last_run(run: RoutineRun | None) -> LastRunOut | None:
    return LastRunOut(started_at=run.started_at, result=run.result) if run is not None else None


def add_app_routes(
    router: APIRouter,
    session: Callable[..., Any],
    store: Store,
    guard: object,
    not_paired: Callable[[], HTTPException],
) -> None:
    Session = Annotated[AppSession, Depends(session)]
    book = routine_book(store)

    def read_out(routine: Routine, viewer: Person) -> str:
        return routine_text(routine, store, viewer)

    def out(routine: Routine, viewer: Person) -> AppRoutineOut:
        text = read_out(routine, viewer)
        person = store.person(routine.person_id)
        return AppRoutineOut(
            id=routine.id,
            version=shown_version(routine, text),
            name=routine.name,
            description=within(text, store.language),
            person=RoutinePersonOut(id=routine.person_id, name=person.name if person is not None else ""),
            status="waiting" if routine.status == "draft" else routine.status,
            blocked=bool(blocked_for(store, routine.actions)),
            resume=may_resume(store, guard, routine, viewer, by_phone=True),
            last_run=_last_run(book.last_run(routine)),
        )

    def shown(routine_id: int, version: str, viewer: Person) -> Routine:
        """The routine, if this person may manage it and it still is what the phone showed."""
        routine = next((r for r in saved_routines(book, viewer) if r.id == routine_id), None)
        if routine is None:
            raise HTTPException(404, GONE)
        if version != shown_version(routine, read_out(routine, viewer)):
            raise HTTPException(409, OUTDATED)
        return routine

    def refused(current: AppSession) -> HTTPException:
        """Nothing was changed: the routine, the pairing or the person's role is another one by now."""
        return HTTPException(409, OUTDATED) if store.phone_by_token_hash(current.token_hash) else not_paired()

    def by(current: AppSession) -> PairedPerson:
        return PairedPerson(current.token_hash, current.person.role)

    @router.get("/routines")
    def listed(current: Session) -> list[AppRoutineOut]:
        return [out(routine, current.person) for routine in saved_routines(book, current.person)]

    @router.post("/routines/{routine_id}/status")
    def set_status(routine_id: RowId, body: StatusIn, current: Session) -> AppRoutineOut:
        routine = shown(routine_id, body.version, current.person)
        if routine.status == "draft":
            raise HTTPException(403, NOT_YET)
        if body.status == "active":
            answer = may_resume(store, guard, routine, current.person, by_phone=True)
            if answer != "allowed":
                raise HTTPException(403, REFUSED[answer])
        changed = book.set_status(routine, body.status, by(current))
        if changed is None:
            raise refused(current)
        return out(changed, current.person)

    @router.delete("/routines/{routine_id}", status_code=204)
    def delete(routine_id: RowId, current: Session, version: str = "") -> None:
        if not book.delete(shown(routine_id, version, current.person), by(current)):
            raise refused(current)
