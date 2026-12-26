"""Paired phones: pairing with a code, the phone's token and the app API.

1. The owner creates a pairing for a person in the control centre. The core shows a
   six-digit code and a QR code with its address on the home network and the code.
2. The phone sends the code once to ``POST /api/app/pair`` and gets its own token, bound to
   that person. Only a hash of the token is stored.
   The first request with this token completes the pairing. Without one, it ends by itself.
3. Every other ``/api/app/`` route needs ``Authorization: Bearer <token>``. The token is
   checked on every request, so removing a phone in the control centre takes effect at once.

The app API answers from the home network (see ``pebbo.access``), the control centre routes
only on this computer. Details: docs/phone.md.
"""

# No "from __future__ import annotations": FastAPI must see the local Session dependency type.
import ipaddress
import math
import os
import secrets
import socket
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Request
from loguru import logger
from pydantic import BaseModel, Field, StringConstraints

from pebbo import __version__, identity
from pebbo.chat import ChatUnavailable, TextChat
from pebbo.chat import NotPaired as ChatNotPaired
from pebbo.config import ServerConfig
from pebbo.control_api import (
    MemoryOut,
    MemoryPatch,
    ReminderOut,
    _memory,
    _reminder,
    change_shown_fact,
)
from pebbo.delivery import NotPaired, delivery_for
from pebbo.delivery.api import OutboxItemOut, ReminderNumber, delivery_routes, outbox_item
from pebbo.sent_messages import OtherWords, OutcomeUnknown, sent_messages_for
from pebbo.store import PairingEnd, Person, Phone, PhonePairing, Role, Store, hash_of_token
from pebbo.voice_api import voice_routes

if TYPE_CHECKING:
    from pebbo.approvals.service import Approvals
    from pebbo.remote.storage import RelayBook

PAIRING_SECONDS = 10 * 60
# Wrong codes in a row after which every open pairing ends.
MAX_FAILED_ATTEMPTS = 5
# How often the last-seen time of a phone is written at most.
_TOUCH_SECONDS = 30.0
NOT_PAIRED = "Dieses Handy ist nicht mehr gekoppelt."
# The app has texts of its own for these, in both languages.
OUTCOME_UNKNOWN = "Ob das schon geschehen ist, weiss ich nicht. Schau nach und schreib es neu, wenn es fehlt."
OTHER_WORDS = "Diese Kennung gehört zu einer anderen Nachricht."


def token_hash(secret: str) -> str:
    """Tokens and codes are stored only as hashes. Tokens are random, so a fast hash is enough."""
    return hash_of_token(secret)


def _new_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def _private(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.is_private and not (ip.is_loopback or ip.is_link_local or ip.is_unspecified)


def _preference(address: str) -> tuple[int, str]:
    # Home routers mostly use 192.168.x.x. 172.16/12 is often a virtual network of Docker or WSL.
    order = ("192.168.", "10.", "172.")
    return next((i for i, prefix in enumerate(order) if address.startswith(prefix)), len(order)), address


def local_addresses() -> list[str]:
    """This computer's IPv4 addresses on the home network, most likely first. Sends nothing."""
    found: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(str(info[4][0]))
    except OSError:
        pass
    try:
        # Connecting a UDP socket only picks the outgoing interface, no packet is sent.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.254.254.254", 9))
            found.add(str(probe.getsockname()[0]))
    except OSError:
        pass
    return sorted((address for address in found if _private(address)), key=_preference)


def app_addresses(config: ServerConfig) -> tuple[list[str], bool]:
    """The addresses a phone can use to reach the core, and whether the core listens on the network."""
    configured = os.environ.get("PEBBO_APP_ADDRESS", "").strip().rstrip("/")
    if configured:
        return [configured], True
    host = config.host.strip("[]")
    reachable = host in ("0.0.0.0", "::") or _private(host)  # noqa: S104 - comparing, not binding
    hosts = [host] if _private(host) else local_addresses()
    return [f"http://{address}:{config.port}" for address in hosts], reachable


# Control centre -----------------------------------------------------------


# A number the database can hold. Anything else names nothing, and must not reach the database.
_MAX_ID = 2**63 - 1
RowId = Annotated[int, Path(ge=1, le=_MAX_ID)]


class PairingIn(BaseModel):
    person_id: int = Field(ge=1, le=_MAX_ID)


class PairingOut(BaseModel):
    id: int
    person_id: int
    # Measured by the core, so the page does not need a clock (decision 163).
    seconds_left: int


class EndedPairingOut(BaseModel):
    id: int
    person_id: int
    reason: PairingEnd


class NewPairingOut(PairingOut):
    code: str
    # Where the phone reaches this core, most likely first. The QR code uses one of them.
    addresses: list[str]
    # False when the core only listens on this computer, so phones cannot reach it.
    reachable: bool
    # By what the phone recognises this instance away from home. Without one it can only be used at home.
    identity: str | None


class PhoneOut(BaseModel):
    id: int
    person_id: int
    name: str
    created_at: float
    last_seen_at: float | None


class PhonesOut(BaseModel):
    phones: list[PhoneOut]
    pairings: list[PairingOut]
    # Those that ended in the last minutes, the latest one last. A phone never learns the reason.
    ended: list[EndedPairingOut]


def _phone(phone: Phone) -> PhoneOut:
    return PhoneOut(
        id=phone.id,
        person_id=phone.person_id,
        name=phone.name,
        created_at=phone.created_at,
        last_seen_at=phone.last_seen_at,
    )


def _pairing(pairing: PhonePairing) -> PairingOut:
    return PairingOut(
        id=pairing.id, person_id=pairing.person_id, seconds_left=max(0, math.ceil(pairing.seconds_left))
    )


def _identity(store: Store) -> str | None:
    if store.path is None:
        return None
    try:
        return identity.load(store.path).fingerprint
    except identity.IdentityError:
        return None  # The control centre says what is wrong with it (pebbo.remote.api).


def phone_control_router(store: Store, chat: TextChat | None = None) -> APIRouter:
    """Pairing and removing phones, for the control centre on this computer."""
    router = APIRouter(prefix="/api/control/phones")

    @router.get("")
    def phones() -> PhonesOut:
        # The reasons last, so that whatever these two just ended is among them.
        return PhonesOut(
            phones=[_phone(phone) for phone in store.phones()],
            pairings=[_pairing(pairing) for pairing in store.phone_pairings()],
            ended=[
                EndedPairingOut(id=ended.id, person_id=ended.person_id, reason=ended.reason)
                for ended in store.ended_phone_pairings()
            ],
        )

    @router.post("/pairings", status_code=201)
    def create_pairing(body: PairingIn) -> NewPairingOut:
        if store.person(body.person_id) is None:
            raise HTTPException(404, "Diese Person gibt es nicht.")
        taken = store.open_code_hashes()
        code = _new_code()
        while token_hash(code) in taken:
            code = _new_code()
        pairing = store.create_phone_pairing(body.person_id, token_hash(code), time.time() + PAIRING_SECONDS)
        addresses, reachable = app_addresses(ServerConfig())
        return NewPairingOut(
            **_pairing(pairing).model_dump(),
            code=code,
            addresses=addresses,
            reachable=reachable,
            identity=_identity(store),
        )

    @router.delete("/pairings/{pairing_id}", status_code=204)
    def cancel_pairing(pairing_id: RowId) -> None:
        if not store.cancel_phone_pairing(pairing_id):
            raise HTTPException(404, "Diese Kopplung ist nicht mehr offen.")

    @router.delete("/{phone_id}", status_code=204)
    def remove_phone(phone_id: RowId) -> None:
        if not store.remove_phone(phone_id):
            raise HTTPException(404, "Dieses Handy gibt es nicht.")
        if chat is not None:
            chat.forget(phone_id)
        logger.info("Phone {} removed", phone_id)

    return router


# App API --------------------------------------------------------------------


@dataclass(frozen=True)
class AppSession:
    """Who a request of the app comes from."""

    phone: Phone
    person: Person
    # The hash of the token the request came with. It names this pairing and no later one.
    token_hash: str = field(repr=False)


class PairIn(BaseModel):
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")
    name: str = Field(default="Handy", max_length=40)


class PersonInfo(BaseModel):
    id: int
    name: str
    role: Role


class PhoneInfo(BaseModel):
    id: int
    name: str


class PairOut(BaseModel):
    token: str
    phone: PhoneInfo
    person: PersonInfo


class MeOut(BaseModel):
    person: PersonInfo
    phone: PhoneInfo
    version: str
    # What the owner called this Pebbo, so a phone with several can tell them apart.
    instance: str
    # How many chat messages with an id this phone has sent. An earlier core does not know the ids.
    chat_count: int


class RelayAccessOut(BaseModel):
    """How the phone finds this Pebbo away from home (docs/relay.md)."""

    address: str
    route: str
    access: str


class ChatIn(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    # Made up at random by the app, and the same when the message is sent again (decision 200).
    message_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]{16,64}$")
    # The ``chat_count`` the phone knew before the first attempt, if it does not know what became of it.
    repeated_after: int | None = Field(default=None, ge=0, le=2**53)


class ChatOut(BaseModel):
    answer: str
    emotion: str
    actions: list[str]
    # As in ``MeOut``, with this message.
    chat_count: int


class AcknowledgeIn(BaseModel):
    # The entries the person saw. A phone can only acknowledge what it was given.
    ids: list[ReminderNumber] = Field(max_length=500)


def _person_info(person: Person) -> PersonInfo:
    return PersonInfo(id=person.id, name=person.name, role=person.role)


def _bearer(value: str) -> str:
    scheme, _, token = value.partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def app_router(
    store: Store,
    chat: TextChat | None = None,
    approvals: "Approvals | None" = None,
    relay: "RelayBook | None" = None,
) -> APIRouter:
    """The API of the phone app. Everything except pairing acts for the phone's person only."""
    router = APIRouter(prefix="/api/app")
    reach = delivery_for(store)
    sent = sent_messages_for(store)

    def not_paired() -> HTTPException:
        return HTTPException(401, NOT_PAIRED, headers={"WWW-Authenticate": "Bearer"})

    def session(request: Request, authorization: Annotated[str, Header()] = "") -> AppSession:
        token = _bearer(authorization)
        hashed = token_hash(token) if token else ""
        phone = store.phone_by_token_hash(hashed)
        person = store.person(phone.person_id) if phone is not None else None
        if phone is None or person is None:
            raise not_paired()
        now = time.time()
        due = phone.last_seen_at is None or now - phone.last_seen_at > _TOUCH_SECONDS
        # The first request completes a new pairing, unless it ended in this very moment.
        if due and not store.touch_phone(phone.id, now):
            raise not_paired()
        # A request with a valid token is a sign of where the phone is (pebbo.delivery).
        reach.app_seen(phone, request)
        return AppSession(phone, person, hashed)

    Session = Annotated[AppSession, Depends(session)]

    @router.post("/pair")
    def pair(body: PairIn) -> PairOut:
        token = secrets.token_urlsafe(32)
        phone = store.redeem_phone_pairing(
            token_hash(body.code), body.name, token_hash(token), MAX_FAILED_ATTEMPTS
        )
        person = store.person(phone.person_id) if phone is not None else None
        if phone is None or person is None:
            # The same answer whatever became of the code. Anyone on the home network can ask here,
            # and must not be told whether a code exists or existed. How long the answer takes is
            # not evened out: a wrong code is only written down while another one is open.
            raise HTTPException(
                404, "Dieser Code stimmt nicht oder gilt nicht mehr. Erstelle im Kontrollzentrum einen neuen."
            )
        logger.info("Phone {} paired", phone.id)
        return PairOut(
            token=token, phone=PhoneInfo(id=phone.id, name=phone.name), person=_person_info(person)
        )

    @router.get("/me")
    def me(current: Session) -> MeOut:
        return MeOut(
            person=_person_info(current.person),
            phone=PhoneInfo(id=current.phone.id, name=current.phone.name),
            version=__version__,
            instance=ServerConfig().instance_name,
            chat_count=sent.count(current.phone.id),
        )

    @router.delete("/me", status_code=204)
    def unpair(current: Session) -> None:
        store.remove_phone(current.phone.id)
        if chat is not None:
            chat.forget(current.phone.id)
        logger.info("Phone {} unpaired itself", current.phone.id)

    @router.get("/relay")
    def relay_access(current: Session) -> RelayAccessOut | None:
        """What this phone needs away from home, or null while the owner has no relay switched on."""
        found = relay.access(current.token_hash) if relay is not None else None
        return (
            RelayAccessOut(address=found.address, route=found.route, access=found.access) if found else None
        )

    @router.get("/reminders")
    def reminders(current: Session) -> list[ReminderOut]:
        return [_reminder(reminder) for reminder in store.reminders(current.person.id)]

    @router.delete("/reminders/{reminder_id}", status_code=204)
    def cancel_reminder(reminder_id: RowId, current: Session) -> None:
        reminder = store.reminder_by_id(reminder_id)
        if reminder is None or reminder.person_id != current.person.id:
            raise HTTPException(404, "Diese Erinnerung gibt es nicht.")
        if not store.cancel_reminder(reminder_id):
            raise HTTPException(404, "Diese Erinnerung ist nicht mehr offen.")

    @router.get("/memories")
    def memories(current: Session) -> list[MemoryOut]:
        return [_memory(memory) for memory in store.memories(current.person.id, limit=1000)]

    @router.put("/memories/{memory_id}", status_code=204)
    def change_memory(memory_id: RowId, body: MemoryPatch, current: Session) -> None:
        memory = store.memory_by_id(memory_id)
        own = memory if memory is not None and memory.person_id == current.person.id else None
        try:
            change_shown_fact(
                store, own, body, origin=f"phone:{current.phone.id}", pairing=current.token_hash
            )
        except LookupError as error:
            raise not_paired() from error

    @router.delete("/memories/{memory_id}", status_code=204)
    def delete_memory(memory_id: RowId, current: Session) -> None:
        memory = store.memory_by_id(memory_id)
        if memory is None or memory.person_id != current.person.id:
            raise HTTPException(404, "Diesen Eintrag gibt es nicht.")
        if memory.kind != "summary":
            store.withdraw_summaries(current.person.id)  # A quote could still hold the deleted fact.
        store.delete_memory(memory_id)

    @router.post("/chat")
    async def chat_message(body: ChatIn, current: Session) -> ChatOut:
        if chat is None:
            raise HTTPException(503, "Der Chat ist auf diesem Pebbo nicht eingerichtet.")
        try:
            reply = await chat.answer(
                current.phone.id,
                current.person,
                body.text,
                current.token_hash,
                body.message_id,
                body.repeated_after,
            )
        except OutcomeUnknown as error:
            raise HTTPException(409, OUTCOME_UNKNOWN) from error
        except OtherWords as error:
            raise HTTPException(422, OTHER_WORDS) from error
        except ChatNotPaired as error:
            raise not_paired() from error
        except ChatUnavailable as error:
            raise HTTPException(503, "Pebbo kann gerade nicht nachdenken. Läuft Ollama?") from error
        return ChatOut(
            answer=reply.answer,
            emotion=reply.emotion,
            actions=reply.actions,
            chat_count=sent.count(current.phone.id),
        )

    @router.get("/notifications")
    def notifications(current: Session) -> list[OutboxItemOut]:
        """The person's phone outbox: due reminders that nobody acknowledged yet."""
        try:
            return [outbox_item(item) for item in reach.serve(current.token_hash)]
        except NotPaired as error:
            raise not_paired() from error

    @router.post("/notifications/ack", status_code=204)
    def acknowledge(body: AcknowledgeIn, current: Session) -> None:
        """Close the entries the person saw. Entries this phone was not given stay open."""
        try:
            reach.acknowledge(current.token_hash, body.ids)
        except NotPaired as error:
            raise not_paired() from error

    router.include_router(voice_routes(reach, session, not_paired))
    router.include_router(delivery_routes(reach, session, not_paired))
    from pebbo.lists_api import add_app_routes as add_list_routes
    from pebbo.routines.app_api import add_app_routes as add_routine_routes

    add_routine_routes(router, session, store, approvals, not_paired)
    add_list_routes(router, session, store, not_paired)
    if approvals is not None:
        from pebbo.approvals.api import add_app_routes

        add_app_routes(router, session, store, approvals)
    return router
