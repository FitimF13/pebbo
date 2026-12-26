"""The phone app's routes for a person's own voice: see it, agree, pause, resume and delete.

Every route acts for the person of the phone's token and for nobody else. The store checks the
pairing again in the same transaction as what it writes (``pebbo.voice_consent``).
"""

# No "from __future__ import annotations": FastAPI must see the local Session dependency type.
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from pebbo.control_api import VOICE_REFUSED
from pebbo.delivery import Delivery
from pebbo.voice_consent import AGREED_TO, Via, VoiceAnswer, VoiceStatus


class VoiceOut(BaseModel):
    status: VoiceStatus
    # How many samples the stored voice was made of. 0: none is stored.
    samples: int
    agreed_at: float | None
    agreed_via: Via | None
    paused_at: float | None
    # Whether this person can agree at all. Not for a child.
    can_agree: bool
    # Names what the person would agree to. The app shows its own words for it and sends it back.
    asks_for: str


class AgreeIn(BaseModel):
    agreed_to: str = Field(max_length=40)


def voice_routes(
    delivery: Delivery, session: Callable[..., Any], not_paired: Callable[[], HTTPException]
) -> APIRouter:
    """Routes below ``/api/app``. The parameters are those of ``pebbo.delivery.api.delivery_routes``."""
    router = APIRouter(prefix="/voice")
    store = delivery.store
    # The session has the paired phone, its person and the token's hash (pebbo.phones.AppSession).
    Session = Annotated[Any, Depends(session)]

    def view(person_id: int) -> VoiceOut:
        person = store.person(person_id)
        if person is None:
            raise not_paired()
        consent = person.voice_consent
        return VoiceOut(
            status=person.voice_status,
            samples=person.voice_samples,
            agreed_at=consent.agreed_at if consent else None,
            agreed_via=consent.via if consent else None,
            paused_at=consent.paused_at if consent else None,
            can_agree=person.role != "child",
            asks_for=AGREED_TO,
        )

    def decided(person_id: int, decide: Callable[[], VoiceAnswer]) -> VoiceOut:
        try:
            answer = decide()
        except LookupError as error:
            raise not_paired() from error
        if answer != "done":
            raise HTTPException(*VOICE_REFUSED[answer])
        # What Pebbo heard before says nothing about now.
        delivery.forget_voice(person_id)
        return view(person_id)

    @router.get("")
    def read(current: Session) -> VoiceOut:
        return view(current.person.id)

    @router.post("/agree")
    def agree(body: AgreeIn, current: Session) -> VoiceOut:
        me, phone, token = current.person.id, current.phone.id, current.token_hash
        return decided(me, lambda: store.agree_by_phone(me, phone, token, body.agreed_to))

    @router.post("/pause")
    def pause(current: Session) -> VoiceOut:
        me, pairing = current.person.id, (current.phone.id, current.token_hash)
        return decided(me, lambda: store.pause_voice(me, pairing))

    @router.post("/resume")
    def resume(current: Session) -> VoiceOut:
        me, pairing = current.person.id, (current.phone.id, current.token_hash)
        return decided(me, lambda: store.resume_voice(me, pairing))

    @router.delete("")
    def withdraw(current: Session) -> VoiceOut:
        """Take the consent back and delete the stored voice, with every open request about it."""
        me, pairing = current.person.id, (current.phone.id, current.token_hash)
        return decided(me, lambda: store.withdraw_voice(me, pairing))

    return router
