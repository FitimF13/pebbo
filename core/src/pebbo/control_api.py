"""HTTP API of the web control centre: people, voices, memories and reminders.

The core listens only on the local machine in phase 2, so the API needs no sign-in yet.
Pairing and sign-in for other devices follow in phase 4.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, model_validator

from pebbo import clock, voice_consent
from pebbo.delivery import delivery_for
from pebbo.people.speaker import merged
from pebbo.store import ClaimAnswer, Device, Memory, MemoryChanged, Person, Reminder, Role, Store, VoiceClaim
from pebbo.voice.summary import edit_fact


class PersonOut(BaseModel):
    id: int
    name: str
    role: Role
    voice_enabled: bool
    voice_samples: int
    # Why it is not recognised, if it is not: "paused" by the person, "ask" if a stored voice waits
    # for the person's consent, else "off".
    voice_status: voice_consent.VoiceStatus
    # When and how the person agreed, while that stands.
    voice_agreed_at: float | None
    voice_agreed_via: voice_consent.Via | None


class PersonIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    role: Role


class PersonPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    # Off takes the consent back and deletes the voice, for everyone. On is the owner agreeing for
    # their own voice, and nobody else's.
    voice_enabled: bool | None = None
    # What the owner read and agrees to, as on the phone. Needed to turn it on.
    agreed_to: str | None = Field(default=None, max_length=40)
    # Only for the owner's own voice.
    voice_paused: bool | None = None

    @model_validator(mode="after")
    def one_decision(self) -> PersonPatch:
        """Off deletes the voice and a pause keeps it, so nothing happens before it is clear which."""
        if self.voice_enabled is False and self.voice_paused is not None:
            raise ValueError("Switching the voice off and pausing it are two different decisions.")
        return self


class MemoryOut(BaseModel):
    id: int
    # Names exactly what is shown here. A change has to send it back.
    version: str
    person_id: int | None
    kind: Literal["fact", "preference", "summary"]
    text: str
    # Where the memory comes from: "said" (asked to remember), "learned" (in passing),
    # "quoted" (conversation summary in the person's words), "withdrawn" (such a summary from before
    # the person asked to forget something or a fact was corrected) or "summary" (written by the
    # model in older versions), both no longer used in answers, or "control centre" (added there).
    source: str
    created_at: float


class MemoryIn(BaseModel):
    person_id: int | None
    text: str = Field(min_length=1, max_length=500)


class MemoryPatch(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    # The version of the entry that was shown.
    version: str = Field(max_length=100)


class ReminderOut(BaseModel):
    id: int
    person_id: int
    text: str
    due_at: float
    due_text: str


class VoiceClaimOut(BaseModel):
    id: int
    claimed_name: str
    person_id: int | None
    created_at: float
    # From an earlier version: it links nobody and can only be rejected.
    outdated: bool
    # Whether the sentence of this request held the permission. Without it an earlier consent counts.
    agreed: bool
    # The people it can be confirmed for right now.
    candidates: list[int]


class ConfirmClaim(BaseModel):
    person_id: int


class DeviceOut(BaseModel):
    id: int
    name: str
    board: str
    status: Literal["pending", "paired"]
    online: bool
    last_seen_at: float | None
    # The name of the paired body whose place a waiting one would take.
    replaces: str | None = None
    # The names of further entries of that body, which go. Only an earlier version made such entries.
    drops: list[str] = []


class PairDevice(BaseModel):
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")


class DevicePatch(BaseModel):
    name: str = Field(min_length=1, max_length=40)


def _person(person: Person) -> PersonOut:
    return PersonOut(
        id=person.id,
        name=person.name,
        role=person.role,
        voice_enabled=person.voice_enabled,
        voice_samples=person.voice_samples,
        voice_status=person.voice_status,
        voice_agreed_at=person.voice_consent.agreed_at if person.voice_consent else None,
        voice_agreed_via=person.voice_consent.via if person.voice_consent else None,
    )


def _memory(memory: Memory) -> MemoryOut:
    return MemoryOut(
        id=memory.id,
        version=memory.version,
        person_id=memory.person_id,
        kind=memory.kind,
        text=memory.text,
        source=memory.source,
        created_at=memory.created_at,
    )


def change_shown_fact(
    store: Store, memory: Memory | None, change: MemoryPatch, *, origin: str = "", pairing: str = ""
) -> None:
    """Change a fact only while it is as it was shown, for the control centre and the phone alike.

    Raises ``LookupError`` if the phone's pairing ended.
    """
    if memory is None:
        raise HTTPException(404, "Diesen Eintrag gibt es nicht mehr.")
    if memory.kind == "summary":
        # It holds the person's own words.
        raise HTTPException(422, "Eine Gesprächszusammenfassung lässt sich nicht ändern.")
    if not change.text.strip():
        raise HTTPException(422, "Der Eintrag ist leer.")
    try:
        if memory.version != change.version:
            raise MemoryChanged
        edit_fact(store, memory, change.text, origin=origin, pairing=pairing)
    except MemoryChanged as error:
        raise HTTPException(
            409, "Dieser Eintrag wurde inzwischen geändert. Es ist nichts passiert."
        ) from error


def _reminder(reminder: Reminder) -> ReminderOut:
    due = datetime.fromtimestamp(reminder.due_at, clock.timezone())
    return ReminderOut(
        id=reminder.id,
        person_id=reminder.person_id,
        text=reminder.text,
        due_at=reminder.due_at,
        due_text=clock.spoken_datetime(due),
    )


def _claim(store: Store, claim: VoiceClaim) -> VoiceClaimOut:
    return VoiceClaimOut(
        id=claim.id,
        claimed_name=claim.claimed_name,
        person_id=claim.person_id,
        created_at=claim.created_at,
        outdated=claim.outdated,
        agreed=claim.agreed_to == voice_consent.AGREED_TO,
        candidates=store.claim_candidates(claim),
    )


# Why a voice was not linked. The control centre translates these (``apps/web/src/i18n/core.ts``).
_CLAIM_REFUSED: dict[ClaimAnswer, tuple[int, str]] = {
    "no_person": (404, "Diese Person gibt es nicht."),
    "gone": (404, "Diese Anfrage gibt es nicht mehr."),
    "other_person": (409, "Diese Anfrage gilt für eine andere Person."),
    "outdated": (
        409,
        "Diese Anfrage ist zu alt. Lehne sie ab. Die Person stellt sich danach einfach noch einmal vor.",
    ),
    "child": (409, "Stimmen von Kindern werden nicht gespeichert."),
    "not_agreed": (
        409,
        "Diese Person hat der Stimmerkennung nicht zugestimmt. Das kann nur sie selbst, im Gespräch oder an "
        "ihrem gekoppelten Handy.",
    ),
}

# Why a decision about a voice was refused, here and in the phone app.
VOICE_REFUSED: dict[voice_consent.VoiceAnswer, tuple[int, str]] = {
    "no_person": (404, "Diese Person gibt es nicht."),
    "child": (409, "Stimmen von Kindern werden nicht gespeichert."),
    "not_theirs": (
        403,
        "Nur die Person selbst kann der Stimmerkennung zustimmen, im Gespräch oder an ihrem "
        "gekoppelten Handy.",
    ),
    "other_text": (409, "Wozu du zustimmst, hat sich geändert. Lies es noch einmal."),
    "not_agreed": (409, "Dafür fehlt die Zustimmung zur Stimmerkennung."),
}


def _device(store: Store, device: Device) -> DeviceOut:
    from pebbo.devices.gateway import is_online

    return DeviceOut(
        id=device.id,
        name=device.name,
        board=device.board,
        status="paired",
        online=is_online(store, device),
        last_seen_at=device.last_seen_at,
    )


def control_router(store: Store, on_person_removed: Callable[[], None] | None = None) -> APIRouter:
    """The control centre's API. ``on_person_removed`` runs after a person and their data are gone."""
    router = APIRouter(prefix="/api/control")

    def require_person(person_id: int) -> Person:
        person = store.person(person_id)
        if person is None:
            raise HTTPException(404, "Diese Person gibt es nicht.")
        return person

    @router.get("/people")
    def people() -> list[PersonOut]:
        return [_person(person) for person in store.people()]

    def check_name(name: str, person_id: int | None = None) -> None:
        # Names match voices, introductions and handoffs, so they must differ beyond case.
        if not name.strip():
            raise HTTPException(400, "Gib einen Namen ein.")
        if any(p.name.casefold() == name.strip().casefold() and p.id != person_id for p in store.people()):
            raise HTTPException(400, f"Es gibt schon jemanden namens {name.strip()}.")

    @router.post("/people", status_code=201)
    def add_person(body: PersonIn) -> PersonOut:
        people = store.people()
        if not people and body.role != "owner":
            raise HTTPException(400, "Die erste Person ist der Besitzer.")
        if body.role == "owner" and any(p.role == "owner" for p in people):
            raise HTTPException(400, "Es gibt schon einen Besitzer.")
        check_name(body.name)
        try:
            return _person(store.add_person(body.name, body.role))
        except ValueError as error:
            raise HTTPException(400, str(error)) from error

    @router.patch("/people/{person_id}")
    def update_person(person_id: int, body: PersonPatch) -> PersonOut:
        require_person(person_id)
        if body.name is not None:
            check_name(body.name, person_id)
        answers: list[voice_consent.VoiceAnswer] = []
        if body.voice_enabled is False:
            store.withdraw_voice(person_id)
        elif body.voice_enabled:
            answers.append(store.agree_as_owner(person_id, body.agreed_to or ""))
        if body.voice_paused is not None:
            answers.append((store.pause_voice if body.voice_paused else store.resume_voice)(person_id))
        for answer in answers:
            if answer != "done":
                raise HTTPException(*VOICE_REFUSED[answer])
        store.update_person(person_id, name=body.name)
        if body.voice_enabled is not None or body.voice_paused is not None:
            # What Pebbo heard before the switch says nothing about now.
            delivery_for(store).forget_voice(person_id)
        return _person(require_person(person_id))

    @router.delete("/people/{person_id}", status_code=204)
    def remove_person(person_id: int) -> None:
        if require_person(person_id).role == "owner":
            raise HTTPException(400, "Der Besitzer kann nicht entfernt werden.")
        store.remove_person(person_id)
        # A later person may get the same number and must not inherit where this one was.
        delivery_for(store).forget_person(person_id)
        if on_person_removed is not None:
            on_person_removed()

    @router.delete("/people/{person_id}/voice", status_code=204)
    def reset_voice(person_id: int) -> None:
        require_person(person_id)
        store.reset_voice(person_id)
        # The voice Pebbo took for this person may have been someone else's.
        delivery_for(store).forget_voice(person_id)

    @router.get("/voice-claims")
    def voice_claims() -> list[VoiceClaimOut]:
        return [_claim(store, claim) for claim in store.voice_claims()]

    @router.post("/voice-claims/{claim_id}/confirm", status_code=204)
    def confirm_claim(claim_id: int, body: ConfirmClaim) -> None:
        # The store decides by what it holds at that moment, not by what the page showed.
        answer = store.confirm_voice_claim(claim_id, body.person_id, merged)
        if answer != "linked":
            raise HTTPException(*_CLAIM_REFUSED[answer])

    @router.delete("/voice-claims/{claim_id}", status_code=204)
    def reject_claim(claim_id: int) -> None:
        if not store.reject_voice_claim(claim_id):
            raise HTTPException(404, "Diese Anfrage gibt es nicht mehr.")

    @router.get("/memories")
    def memories() -> list[MemoryOut]:
        return [_memory(memory) for memory in store.all_memories()]

    @router.post("/memories", status_code=201)
    def add_memory(body: MemoryIn) -> MemoryOut:
        if body.person_id is not None:
            require_person(body.person_id)
        return _memory(store.add_memory(body.person_id, "fact", body.text, source="control centre"))

    @router.patch("/memories/{memory_id}", status_code=204)
    def update_memory(memory_id: int, body: MemoryPatch) -> None:
        change_shown_fact(store, store.memory_by_id(memory_id), body)

    @router.delete("/memories/{memory_id}", status_code=204)
    def delete_memory(memory_id: int) -> None:
        memory = store.memory_by_id(memory_id)
        if memory is not None and memory.person_id is not None and memory.kind != "summary":
            store.withdraw_summaries(memory.person_id)  # A quote could still hold the deleted fact.
        if not store.delete_memory(memory_id):
            raise HTTPException(404, "Diesen Eintrag gibt es nicht mehr.")

    @router.get("/reminders")
    def reminders() -> list[ReminderOut]:
        return [_reminder(reminder) for reminder in store.reminders()]

    @router.delete("/reminders/{reminder_id}", status_code=204)
    def cancel_reminder(reminder_id: int) -> None:
        if not store.cancel_reminder(reminder_id):
            raise HTTPException(404, "Diese Erinnerung ist nicht mehr offen.")

    @router.get("/devices")
    def devices() -> list[DeviceOut]:
        paired = [_device(store, device) for device in store.devices()]
        # Nothing can be done with a waiting body but enter its code, so its number names no device.
        waiting = []
        for body in store.waiting_bodies():
            names = [earlier.name for earlier in store.replaced_by(body)]
            waiting.append(
                DeviceOut(
                    id=-body.id,
                    name="Pebbo",
                    board=body.board,
                    status="pending",
                    online=False,
                    last_seen_at=None,
                    replaces=names[0] if names else None,
                    drops=names[1:],
                )
            )
        return paired + waiting

    @router.post("/devices/pair")
    async def pair_device(body: PairDevice) -> DeviceOut:
        from pebbo.devices.gateway import pair

        # Runs in the event loop, as the requests of the bodies do.
        device = pair(store, body.code)
        if device is None:
            raise HTTPException(404, "Kein Gerät zeigt diesen Code. Prüfe ihn oder starte das Gerät neu.")
        return _device(store, device)

    @router.patch("/devices/{device_id}")
    def rename_device(device_id: int, body: DevicePatch) -> DeviceOut:
        if store.device_by_id(device_id) is None:
            raise HTTPException(404, "Dieses Gerät gibt es nicht.")
        store.rename_device(device_id, body.name)
        device = store.device_by_id(device_id)
        if device is None:
            raise HTTPException(404, "Dieses Gerät gibt es nicht.")
        return _device(store, device)

    @router.delete("/devices/{device_id}", status_code=204)
    async def remove_device(device_id: int) -> None:
        from pebbo.devices.gateway import end_unpaired

        # Runs in the event loop of the conversations, so nothing of theirs comes in between.
        if not store.remove_device(device_id):
            raise HTTPException(404, "Dieses Gerät gibt es nicht.")
        end_unpaired(store)

    return router
