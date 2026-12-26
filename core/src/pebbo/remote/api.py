"""Control centre API for the relay: its address, its switch, and a first identity for this instance."""

from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from pebbo import identity
from pebbo.remote.link import RelayLink, State
from pebbo.remote.storage import RelayChanged
from pebbo.store import Store
from pebbo.vault import NOT_STORED, VaultError

NO_IDENTITY = "Lege zuerst die Identität an. Ohne sie kann kein Handy prüfen, ob es mit deinem Pebbo spricht."
NOT_REPLACED = "Dieser Pebbo hat schon eine Identität. Hier wird sie nie ersetzt."
NOT_CREATED = "Die Identität konnte nicht angelegt werden. Versuche es noch einmal."
LEFT_BEHIND = (
    "Die Identität ist angelegt, aber nicht alles wurde aufgeräumt. Prüfe sie, bevor du ein Handy koppelst."
)

CHANGED = "Das Relay wurde inzwischen geändert. Sieh es dir noch einmal an."

# "unusable": its directory or the database is not as it has to be, so nobody looked at it.
IdentityState = Literal["ready", "missing", "damaged", "unusable"]


class RelayOut(BaseModel):
    enabled: bool
    # Empty if there is none.
    address: str
    state: State
    # The line for the operator of the relay. It lets nobody sign in.
    admission: str
    identity: IdentityState


class RelayIn(BaseModel):
    # The address the owner sees while changing it, empty for none.
    shown: str = Field(max_length=300)
    address: str = Field(max_length=300)
    enabled: bool


def identity_state(store: Store) -> IdentityState:
    if store.path is None:
        return "missing"
    try:
        identity.load(store.path)
    except identity.IdentityMissing:
        return "missing"
    except identity.IdentityDamaged:
        return "damaged"
    except identity.IdentityError:
        return "unusable"
    return "ready"


def create_missing_identity(store: Store) -> None:
    """Give an instance without an identity its first one, by the usual request and its confirmation.

    An identity that is there, also a damaged one, stays: the request says what it would replace, and
    the confirmation holds only for exactly that.
    """
    if store.path is None or identity_state(store) != "missing":
        raise HTTPException(409, NOT_REPLACED)
    try:
        change = identity.request_change(store.path)
        if change.replaces != "none":
            raise HTTPException(409, NOT_REPLACED)
        identity.confirm_change(store.path, change.code)
    except identity.ChangeInPlace as error:
        raise HTTPException(409, LEFT_BEHIND) from error
    except identity.IdentityError as error:
        raise HTTPException(409, NOT_CREATED) from error


def relay_control_router(store: Store, link: RelayLink) -> APIRouter:
    router = APIRouter(prefix="/api/control/relay")

    def out() -> RelayOut:
        setting = link.book.setting()
        return RelayOut(
            enabled=setting is not None and setting.enabled,
            address=setting.address if setting else "",
            state=link.state,
            admission=setting.admission if setting else "",
            identity=identity_state(store),
        )

    @router.get("")
    def read() -> RelayOut:
        return out()

    @router.put("")
    async def change(body: RelayIn) -> RelayOut:
        if body.enabled and await asyncio.to_thread(identity_state, store) != "ready":
            raise HTTPException(409, NO_IDENTITY)
        try:
            await asyncio.to_thread(link.book.save, body.address, body.enabled, shown=body.shown)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        except RelayChanged as error:
            raise HTTPException(409, CHANGED) from error
        except VaultError as error:
            raise HTTPException(409, NOT_STORED) from error
        await link.apply()
        return await asyncio.to_thread(out)

    @router.post("/identity", status_code=201)
    def create_identity() -> RelayOut:
        create_missing_identity(store)
        return out()

    return router
