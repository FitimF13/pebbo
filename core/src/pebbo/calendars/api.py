"""Control centre API for the calendar: appointments and read-only ICS subscriptions."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from pebbo import clock
from pebbo.calendars.storage import CalendarSource, Occurrence, calendar_book
from pebbo.calendars.sync import CalendarAddressError, CalendarSync, check_address
from pebbo.calendars.times import appointment_times
from pebbo.store import Store
from pebbo.vault import NOT_STORED, VaultError


class OccurrenceOut(BaseModel):
    event_id: int
    version: str
    person_id: int | None
    source_id: int | None
    title: str
    start: float
    end: float | None
    all_day: bool
    recurring: bool
    # Only when the start occurs twice in the household's time zone.
    start_offset: str | None


class ZoneOut(BaseModel):
    time_zone: str


class EventIn(BaseModel):
    person_id: int | None
    title: str = Field(min_length=1, max_length=200)
    # Local date (YYYY-MM-DD) for a whole day, or local date and time (YYYY-MM-DDTHH:MM).
    start: str = Field(min_length=10, max_length=32)
    end: str | None = Field(default=None, max_length=32)


class SourceOut(BaseModel):
    id: int
    person_id: int | None
    name: str
    # The full address is not returned: private calendar links contain a secret.
    host: str
    external: bool
    allow_external: bool
    last_synced_at: float | None
    last_error: str | None


class SourceIn(BaseModel):
    person_id: int | None
    name: str = Field(default="", max_length=60)
    url: str = Field(min_length=8, max_length=2000)


class SourcePatch(BaseModel):
    allow_external: bool


class SyncOut(BaseModel):
    events: int


def _occurrence(occurrence: Occurrence) -> OccurrenceOut:
    offset = None
    if not occurrence.all_day and clock.is_repeated_time(occurrence.start):
        compact = occurrence.start.strftime("%z")
        offset = f"{compact[:3]}:{compact[3:]}"
    return OccurrenceOut(
        event_id=occurrence.event.id,
        version=occurrence.event.version if occurrence.event.source_id is None else "",
        person_id=occurrence.event.person_id,
        source_id=occurrence.event.source_id,
        title=occurrence.title,
        start=occurrence.start.timestamp(),
        end=occurrence.end.timestamp() if occurrence.end else None,
        all_day=occurrence.all_day,
        recurring=bool(occurrence.event.rrule),
        start_offset=offset,
    )


def _source(source: CalendarSource) -> SourceOut:
    return SourceOut(
        id=source.id,
        person_id=source.person_id,
        name=source.name,
        host=source.host,
        external=source.external,
        allow_external=source.allow_external,
        last_synced_at=source.last_synced_at,
        last_error=source.last_error,
    )


def calendar_router(store: Store, sync: CalendarSync) -> APIRouter:
    router = APIRouter(prefix="/api/control/calendar")
    book = calendar_book(store)

    def require_person(person_id: int | None) -> None:
        if person_id is not None and store.person(person_id) is None:
            raise HTTPException(404, "Diese Person gibt es nicht.")

    def require_source(source_id: int) -> CalendarSource:
        source = book.source(source_id)
        if source is None:
            raise HTTPException(404, "Diesen Kalender gibt es nicht mehr.")
        return source

    @router.get("/zone")
    def zone() -> ZoneOut:
        """The household's time zone, in which every appointment is entered and shown."""
        return ZoneOut(time_zone=clock.timezone().key)

    @router.get("/events")
    def events(days: int = 14, day: date | None = None) -> list[OccurrenceOut]:
        if day in (date.min, date.max):
            raise HTTPException(400, "Dieses Datum kann ich nicht anzeigen.")
        try:
            start = datetime.combine(day or clock.now().date(), time(), clock.timezone())
            end = start + timedelta(days=1 if day else max(1, min(days, 366)))
            return [_occurrence(o) for o in book.occurrences(start, end)]
        except OverflowError as error:
            # Next to the first and last day there is, times in UTC leave the calendar.
            raise HTTPException(400, "Dieses Datum kann ich nicht anzeigen.") from error

    @router.post("/events", status_code=201)
    def add_event(body: EventIn) -> OccurrenceOut:
        require_person(body.person_id)
        try:
            start, end, all_day = appointment_times(body.start, body.end, clock.timezone())
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        event = book.add_event(body.person_id, body.title, start, end, all_day=all_day)
        return _occurrence(Occurrence(event, start, end))

    @router.delete("/events/{event_id}", status_code=204)
    def delete_event(event_id: int, version: str = "", entire_series: bool = False) -> None:
        event = book.event(event_id)
        if event is None:
            raise HTTPException(404, "Diesen Termin gibt es nicht mehr.")
        if event.source_id is not None:
            raise HTTPException(400, "Termine aus einem abonnierten Kalender sind nur lesbar.")
        if event.rrule and not entire_series:
            raise HTTPException(400, "Bitte bestätige das Löschen der ganzen Serie.")
        # A page that names no version may be late, and its number belongs to another entry by now.
        if not book.delete_event(event_id, version=version):
            raise HTTPException(409, "Dieser Termin hat sich geändert. Bitte prüfe ihn noch einmal.")

    @router.get("/sources")
    def sources() -> list[SourceOut]:
        return [_source(source) for source in book.sources()]

    @router.post("/sources", status_code=201)
    def add_source(body: SourceIn) -> SourceOut:
        require_person(body.person_id)
        try:
            url, host, external = check_address(body.url)
        except CalendarAddressError as error:
            raise HTTPException(400, str(error)) from error
        try:
            return _source(book.add_source(body.person_id, body.name, url, host, external=external))
        except VaultError as error:
            raise HTTPException(409, NOT_STORED) from error

    @router.patch("/sources/{source_id}")
    def update_source(source_id: int, body: SourcePatch) -> SourceOut:
        require_source(source_id)
        book.allow_external(source_id, body.allow_external)
        sync.refresh_guard()
        return _source(require_source(source_id))

    @router.post("/sources/{source_id}/sync")
    async def sync_source(source_id: int) -> SyncOut:
        source = require_source(source_id)
        if source.external and not source.allow_external:
            raise HTTPException(
                400, f"Der Host {source.host} liegt ausserhalb des Heimnetzes und ist nicht freigegeben."
            )
        try:
            return SyncOut(events=await sync.sync(source_id))
        except Exception as error:
            raise HTTPException(502, "Der Kalender konnte nicht gelesen werden.") from error

    @router.delete("/sources/{source_id}", status_code=204)
    def delete_source(source_id: int) -> None:
        if not book.delete_source(source_id):
            raise HTTPException(404, "Diesen Kalender gibt es nicht mehr.")
        sync.refresh_guard()

    return router
