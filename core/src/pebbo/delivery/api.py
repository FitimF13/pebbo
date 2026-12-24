"""The phone app's routes for delivery: a person's own settings, presence and urgency.

Every route acts for the person of the phone's token and for nobody else. There is no
route in the control centre that changes them, because the control centre has no sign-in:
whoever sits at the computer must not redirect someone else's reminders.

The outbox itself is served by ``GET /api/app/notifications`` in ``pebbo.phones``.
"""

# No "from __future__ import annotations": FastAPI must see the local Session dependency type.
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi import Path as PathParam
from pydantic import BaseModel, Field, model_validator

from pebbo import clock
from pebbo.delivery import Delivery
from pebbo.delivery.book import (
    MAX_ESCALATE_SECONDS,
    MIN_ESCALATE_SECONDS,
    DeliverySettings,
    NotPaired,
    OpenDelivery,
    QuietMode,
)
from pebbo.delivery.whereabouts import Place, SignalSource

# The away switch turns itself off after at most this long, if a time is given.
MAX_AWAY_MINUTES = 14 * 24 * 60
_CLOCK = r"^([01]\d|2[0-3]):[0-5]\d$"


# A reminder's number, as far as the database can hold one. Anything else names nothing.
ReminderNumber = Annotated[int, Field(ge=1, le=2**63 - 1)]


class OutboxItemOut(BaseModel):
    """A due reminder in the person's phone outbox."""

    id: int
    kind: Literal["reminder"]
    text: str
    due_at: float
    due_text: str
    urgent: bool
    # Whether Pebbo said it out loud to the end. False also when it was cut off or failed.
    spoken: bool
    queued_at: float


def outbox_item(delivery: OpenDelivery) -> OutboxItemOut:
    due = datetime.fromtimestamp(delivery.due_at, clock.timezone())
    return OutboxItemOut(
        id=delivery.reminder_id,
        kind="reminder",
        text=delivery.text,
        due_at=delivery.due_at,
        due_text=clock.spoken_datetime(due),
        urgent=delivery.urgent,
        spoken=delivery.played_at is not None,
        queued_at=delivery.queued_at or delivery.due_at,
    )


class QuietIn(BaseModel):
    # household: the instance's quiet hours. own: ``start`` to ``end``. off: none.
    mode: QuietMode
    start: str | None = Field(default=None, pattern=_CLOCK)
    end: str | None = Field(default=None, pattern=_CLOCK)

    @model_validator(mode="after")
    def own_hours_are_complete(self) -> "QuietIn":
        if self.mode == "own" and (self.start is None or self.end is None):
            raise ValueError("Own quiet hours need a start and an end.")
        return self


class SettingsIn(BaseModel):
    """Only the given fields change."""

    speak: bool | None = None
    quiet: QuietIn | None = None
    escalate_seconds: int | None = Field(default=None, ge=MIN_ESCALATE_SECONDS, le=MAX_ESCALATE_SECONDS)


class AwayIn(BaseModel):
    away: bool
    # After how many minutes the switch turns itself off. Without it, it stays on.
    minutes: int | None = Field(default=None, ge=1, le=MAX_AWAY_MINUTES)


class UrgentIn(BaseModel):
    urgent: bool


class QuietOut(BaseModel):
    mode: QuietMode
    # The hours that apply right now as "HH:MM", ``None`` when there are none.
    start: str | None
    end: str | None


class SettingsOut(BaseModel):
    speak: bool
    quiet: QuietOut
    escalate_seconds: int
    away: bool
    away_until: float | None


class SignalOut(BaseModel):
    source: SignalSource
    minutes_ago: int


class PresenceOut(BaseModel):
    place: Place
    signals: list[SignalOut]


class DeliveryOut(BaseModel):
    settings: SettingsOut
    presence: PresenceOut
    # The person's open reminders that are marked urgent.
    urgent_reminders: list[int]


class UrgentOut(BaseModel):
    id: int
    urgent: bool


def _settings(settings: DeliverySettings, now: float) -> SettingsOut:
    window = settings.quiet_window()
    away = settings.away_at(now)
    return SettingsOut(
        speak=settings.speak,
        quiet=QuietOut(
            mode=settings.quiet_mode,
            start=window[0].strftime("%H:%M") if window else None,
            end=window[1].strftime("%H:%M") if window else None,
        ),
        escalate_seconds=settings.escalate_seconds,
        away=away,
        away_until=settings.away_until if away else None,
    )


def delivery_routes(
    delivery: Delivery, session: Callable[..., Any], not_paired: Callable[[], HTTPException]
) -> APIRouter:
    """Routes below ``/api/app``.

    ``session`` is the dependency that checks the phone's token, and ``not_paired`` the
    answer for a token that stopped being valid. A change is written for the person of the
    pairing in the same transaction that checks the pairing still stands.
    """
    router = APIRouter()
    store, book = delivery.store, delivery.book
    # The session has the paired phone, its person and the token's hash (pebbo.phones.AppSession).
    Session = Annotated[Any, Depends(session)]

    def view(person_id: int) -> DeliveryOut:
        now = delivery.now()
        open_reminders = [reminder.id for reminder in store.reminders(person_id)]
        return DeliveryOut(
            settings=_settings(book.settings(person_id), now),
            presence=PresenceOut(
                place=delivery.assess(person_id, now).place,
                signals=[
                    SignalOut(source=signal.source, minutes_ago=int(signal.seconds_ago // 60))
                    for signal in delivery.signals(person_id, now)
                ],
            ),
            urgent_reminders=sorted(book.urgent(open_reminders)),
        )

    def changed(token_hash: str, change: Callable[[DeliverySettings], DeliverySettings]) -> DeliveryOut:
        try:
            return view(book.change_settings(token_hash, change))
        except NotPaired as error:
            raise not_paired() from error

    @router.get("/delivery")
    def read(current: Session) -> DeliveryOut:
        return view(current.person.id)

    @router.put("/delivery/settings")
    def change(body: SettingsIn, current: Session) -> DeliveryOut:
        quiet = body.quiet

        def apply(settings: DeliverySettings) -> DeliverySettings:
            return replace(
                settings,
                speak=settings.speak if body.speak is None else body.speak,
                quiet_mode=settings.quiet_mode if quiet is None else quiet.mode,
                quiet_start=settings.quiet_start if quiet is None else quiet.start,
                quiet_end=settings.quiet_end if quiet is None else quiet.end,
                escalate_seconds=(
                    settings.escalate_seconds if body.escalate_seconds is None else body.escalate_seconds
                ),
            )

        return changed(current.token_hash, apply)

    @router.put("/delivery/away")
    def away(body: AwayIn, current: Session) -> DeliveryOut:
        until = delivery.now() + body.minutes * 60 if body.away and body.minutes is not None else None
        return changed(
            current.token_hash, lambda settings: replace(settings, away=body.away, away_until=until)
        )

    @router.put("/reminders/{reminder_id}/urgent")
    def mark_urgent(
        reminder_id: Annotated[int, PathParam(ge=1, le=2**63 - 1)], body: UrgentIn, current: Session
    ) -> UrgentOut:
        try:
            marked = book.set_urgent(reminder_id, body.urgent, token_hash=current.token_hash)
        except NotPaired as error:
            raise not_paired() from error
        if not marked:
            raise HTTPException(404, "Diese Erinnerung gibt es nicht oder sie ist nicht mehr offen.")
        return UrgentOut(id=reminder_id, urgent=body.urgent)

    return router
