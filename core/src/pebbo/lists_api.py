"""A person's lists, tasks and plans in the phone app: see, tick off, change and remove them (decision 182).

A phone acts for its person and only reaches their entries. Somebody else's entry gets the same answer
as one that does not exist. Every change names the ``version`` it was made for, and counts only while
the entry still reads like that and this pairing still stands. Over the relay the same rules hold,
because the same routes answer there (``pebbo.remote.gate``).
"""

# No "from __future__ import annotations": FastAPI must see the local dependency type.
from collections.abc import Callable
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StringConstraints

from pebbo.lists import MAX_TEXT, EntryChanged, EntryKind, ListEntry, entry_book
from pebbo.phones import AppSession, RowId
from pebbo.store import Store

GONE = "Diesen Eintrag gibt es nicht mehr."
OUTDATED = "Dieser Eintrag hat sich inzwischen geändert. Getan habe ich nichts."


class ListEntryOut(BaseModel):
    id: int
    # Names exactly what is shown here. A change has to send it back.
    version: str
    kind: EntryKind
    # The list or plan it stands on, or "".
    list: str
    text: str
    due: date | None
    done: bool
    # Where it was asked for: "voice" or "app".
    source: str
    created_at: float


class EntrySeen(BaseModel):
    version: str = Field(max_length=100)


class EntryChange(EntrySeen):
    """What is left out stays. ``due`` as null takes the day away."""

    text: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TEXT)] | None
    ) = None
    due: date | None = None
    done: bool | None = None


def _out(entry: ListEntry) -> ListEntryOut:
    return ListEntryOut(
        id=entry.id,
        version=entry.version,
        kind=entry.kind,
        list=entry.list_name,
        text=entry.text,
        due=entry.due_on,
        done=entry.done,
        source=entry.source,
        created_at=entry.created_at,
    )


def add_app_routes(
    router: APIRouter, session: Callable[..., Any], store: Store, not_paired: Callable[[], HTTPException]
) -> None:
    Session = Annotated[AppSession, Depends(session)]
    book = entry_book(store)

    def shown(entry_id: int, version: str, current: AppSession) -> ListEntry:
        entry = book.entry(current.person.id, entry_id)
        if entry is None:
            raise HTTPException(404, GONE)
        if entry.version != version:
            raise HTTPException(409, OUTDATED)
        return entry

    def carry_out[T](change: Callable[[str, str], T], current: AppSession) -> T:
        try:
            return change(f"phone:{current.phone.id}", current.token_hash)
        except EntryChanged as error:
            raise HTTPException(409, OUTDATED) from error
        except LookupError as error:
            raise not_paired() from error

    @router.get("/lists")
    def listed(current: Session) -> list[ListEntryOut]:
        return [_out(entry) for entry in book.entries(current.person.id)]

    @router.put("/lists/{entry_id}")
    def change_entry(entry_id: RowId, body: EntryChange, current: Session) -> ListEntryOut:
        entry = shown(entry_id, body.version, current)
        due: date | Literal["keep"] | None = body.due if "due" in body.model_fields_set else "keep"
        changed = carry_out(
            lambda origin, pairing: book.change(
                current.person,
                entry,
                text=body.text,
                due_on=due,
                done=body.done,
                origin=origin,
                pairing=pairing,
            ),
            current,
        )
        return _out(changed)

    @router.delete("/lists/{entry_id}", status_code=204)
    def remove_entry(entry_id: RowId, body: EntrySeen, current: Session) -> None:
        entry = shown(entry_id, body.version, current)
        carry_out(
            lambda origin, pairing: book.remove(current.person, entry, origin=origin, pairing=pairing),
            current,
        )
