"""Control centre API for integrations: MCP servers such as Home Assistant.

Served under ``/api/control/integrations`` and, like the rest of the control centre, only
on this computer (see ``pebbo.access``). The access token is write-only: the API accepts
it but never returns it, only whether one is stored. An address is returned without a part
that can be a key (``shown_address``).
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from pebbo.approvals.storage import approval_book, change_home
from pebbo.store import AddressChanged, IntegrationPermission, McpServer, Store
from pebbo.tools.mcp import (
    EVERY_ENTITY,
    UNCLEAR,
    McpTools,
    ServerStatus,
    allowed_host,
    assist_on_the_same_server,
    beyond_assist,
    clear_address,
    corrected,
    every_entity,
    forget_home,
    hidden_part,
    is_home,
    keeps_back,
    public_host,
    refused_word,
    same_host,
    shown_address,
    slug,
    used_before,
    word_after,
)
from pebbo.vault import NOT_STORED, VaultError

_URL = r"^https?://\S+$"
TOKEN_STAYS = (
    "Der gespeicherte Zugangstoken gilt nur für die bisherige Adresse. "  # noqa: S105 (a message)
    "Gib den Zugangstoken für die neue Adresse neu ein."
)


CLEARTEXT_NOT_STORED = (
    "Zugangsdaten gehen nie über http://, darum wurde nichts gespeichert. Richte auf dem Server "
    "HTTPS ein und verwende seine https://-Adresse mit einem neuen Zugangstoken."
)
PART_NOT_STORED = (
    "In einer Adresse steht vor dem @ und hinter ? oder # oft ein Schlüssel, darum wurde nichts gespeichert. "
    "Lass diesen Teil weg und trage einen Schlüssel als Zugangstoken ein."
)
TOKEN_NOT_NEW = (
    "Das ist der bisherige Zugangstoken. Erstelle auf dem Server einen neuen für die https://-Adresse "  # noqa: S105
    "und lösche dort den alten."
)

MOVED = (
    "Die Adresse dieser Integration ist nicht mehr die, die diese Seite zeigt. Es wurde nichts "
    "geändert. Lade die Seite neu, prüfe die Adresse und mach die Eingabe noch einmal."
)


class IntegrationStatusOut(BaseModel):
    state: str
    message: str
    tools: list[str]
    live_context: bool
    checked_at: float | None


class IntegrationOut(BaseModel):
    id: int
    name: str
    url: str
    permission: IntegrationPermission
    enabled: bool
    allow_public: bool
    # Whether the owner named this server as the home's Home Assistant. Only then are its device
    # tools judged by the devices they reach; otherwise each call waits for an approval.
    home_assistant: bool
    has_token: bool
    # The public host the network guard lets through for this server, if the owner allowed one.
    public_host: str | None
    # The host a public address is allowed for as stored, also while nothing is let through:
    # the entry is switched off or one Pebbo does not connect to. In the spelling a browser shows.
    allowed_host: str | None
    status: IntegrationStatusOut


class IntegrationIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    url: str = Field(min_length=8, max_length=300, pattern=_URL)
    token: str = Field(default="", max_length=2000)
    permission: IntegrationPermission = "household"
    enabled: bool = True
    allow_public: bool = False
    home_assistant: bool = False


class IntegrationPatch(BaseModel):
    # The address the owner saw when they decided, as ``url`` of the entry says it. Every change
    # needs it, a page from before this rule sends none.
    shown: str | None = Field(default=None, max_length=2000)
    name: str | None = Field(default=None, min_length=1, max_length=40)
    url: str | None = Field(default=None, min_length=8, max_length=300, pattern=_URL)
    # None keeps the stored token, an empty string removes it.
    token: str | None = Field(default=None, max_length=2000)
    permission: IntegrationPermission | None = None
    enabled: bool | None = None
    allow_public: bool | None = None
    home_assistant: bool | None = None


class IntegrationRemoval(BaseModel):
    shown: str | None = Field(default=None, max_length=2000)


def _status(status: ServerStatus) -> IntegrationStatusOut:
    return IntegrationStatusOut(
        state=status.state,
        message=status.message,
        tools=status.tools,
        live_context=status.live_context,
        checked_at=status.checked_at,
    )


def integrations_router(store: Store, integrations: McpTools) -> APIRouter:
    router = APIRouter(prefix="/api/control/integrations")

    def out(server: McpServer) -> IntegrationOut:
        return IntegrationOut(
            id=server.id,
            name=server.name,
            url=shown_address(server.url),
            permission=server.permission,
            enabled=server.enabled,
            allow_public=server.allow_public,
            home_assistant=is_home(store, server),
            has_token=bool(server.token) or server.locked,
            public_host=None if beyond_assist(store, server) else public_host(server),
            allowed_host=allowed_host(server),
            status=_status(integrations.status(server.id)),
        )

    def require(server_id: int) -> McpServer:
        server = store.mcp_server(server_id)
        if server is None:
            raise HTTPException(404, "Diese Integration gibt es nicht.")
        return server

    def check_name(name: str, server_id: int | None = None) -> None:
        taken = any(slug(other.name) == slug(name) and other.id != server_id for other in store.mcp_servers())
        if taken:
            raise HTTPException(400, "Eine Integration mit diesem Namen gibt es schon.")

    def check_new(url: str) -> None:
        """Refuse an address nobody stores. First whether it holds a key, before anything else is said."""
        if hidden_part(url):
            raise HTTPException(400, PART_NOT_STORED)
        if not clear_address(url):
            raise HTTPException(400, UNCLEAR)

    def after(body: IntegrationPatch, server: McpServer) -> McpServer:
        """The entry at the address it has once the change is stored."""
        return replace(server, url=body.url.strip()) if body.url is not None else server

    def check_address(body: IntegrationPatch, server: McpServer) -> None:
        """Refuse the address that reaches every entity for the home's Home Assistant.

        Checked before anything is stored and before the server is contacted, so no token is
        saved for such an address. Both count: the entry as it is, and as it would be with
        this change. An entry stored like this by an earlier version stays, and the owner can
        still correct its address, take the word back, switch it off, rename it, change who
        may use it and remove it. Whatever would use it is refused: such an address, the word,
        a new token and switching it on. Taking the word back does not make it a server of its
        own, and neither does correcting the address and going back. Only an entry that is not
        refused can be moved to such an address, and one that is named only together with
        taking the word back.
        """
        changed = after(body, server)
        word = word_after(approval_book(store).home(server.id), server, changed, body.home_assistant)
        uses = body.url is not None or body.home_assistant or body.enabled or (body.token or "").strip()
        if uses and every_entity(changed.url):
            keeps_word = body.home_assistant is None and is_home(store, server)
            if beyond_assist(store, server) or keeps_word or refused_word(word, changed):
                raise HTTPException(400, EVERY_ENTITY)

    def public_after(body: IntegrationPatch, server: McpServer) -> bool | None:
        """What the change means for a public address the owner allowed.

        It was allowed for one host. A change to another host that does not say so again takes
        it back, whatever else the request says, so the network guard never opens for a host
        nobody allowed. The way back to the first host does not bring it back either. An
        address from earlier that can be read as more than one server names no host for which
        anything was allowed: a browser shows another one there than Pebbo reads, so what was
        allowed ends with that address too.
        """
        if body.allow_public is not None or body.url is None or body.url.strip() == server.url:
            return body.allow_public
        return None if clear_address(server.url) and same_host(server.url, body.url) else False

    def check_token(body: IntegrationPatch, server: McpServer) -> None:
        """Refuse to send a stored token to another address than the one it was stored for.

        A request that changes the address says what happens to the token: a new one, or an
        empty one to remove it. Without that the stored token, also one that cannot be read
        right now, stays with exactly the address it has. The one exception is the correction
        Pebbo asks for itself: an entry it refuses because of the address for every entity
        moves to the address for Assist on the same server.
        """
        if body.url is None or body.token is not None or not (server.token or server.locked):
            return
        url = body.url.strip()
        if url == server.url:
            return
        if beyond_assist(store, server) and assist_on_the_same_server(server.url, url):
            return
        raise HTTPException(400, TOKEN_STAYS)

    def check_encrypted(body: IntegrationPatch, server: McpServer) -> None:
        """Refuse an address or a token to which Pebbo would send nothing (:func:`keeps_back`).

        Pebbo does not connect to such an entry (:func:`blocked`). One from an earlier version
        stays as it is, and what sends nothing can still be changed: its name, who may use it,
        the switch and removing the token. It moves to HTTPS with a token of its own.
        """
        if body.url is None and not (body.token or "").strip():
            return
        url = body.url if body.url is not None else server.url
        given = body.token.strip() if body.token is not None else None
        if keeps_back(url, bool(given) if given is not None else bool(server.token) or server.locked):
            raise HTTPException(400, PART_NOT_STORED if hidden_part(url) else CLEARTEXT_NOT_STORED)
        if given and used_before(server, given):
            raise HTTPException(400, TOKEN_NOT_NEW)

    @router.get("")
    def list_integrations() -> list[IntegrationOut]:
        return [out(server) for server in store.mcp_servers()]

    @router.post("", status_code=201)
    async def add_integration(body: IntegrationIn) -> IntegrationOut:
        check_new(body.url)
        if body.home_assistant and every_entity(body.url):
            raise HTTPException(400, EVERY_ENTITY)
        if keeps_back(body.url, bool(body.token.strip())):
            raise HTTPException(400, CLEARTEXT_NOT_STORED)
        check_name(body.name)
        approval_book(store)  # Its tables are there before the write that uses them.
        try:
            server = store.add_mcp_server(
                body.name,
                body.url,
                body.token.strip(),
                body.permission,
                enabled=body.enabled,
                allow_public=body.allow_public,
                with_it=lambda db, new: change_home(
                    db, new.id, lambda word: word_after(word, new, new, body.home_assistant)
                ),
            )
        except sqlite3.IntegrityError as error:
            raise HTTPException(400, "Eine Integration mit diesem Namen gibt es schon.") from error
        except VaultError as error:
            raise HTTPException(409, NOT_STORED) from error
        await integrations.refresh_server(server.id)
        return out(require(server.id))

    @router.patch("/{server_id}")
    async def update_integration(server_id: int, body: IntegrationPatch) -> IntegrationOut:
        server = require(server_id)
        # What the owner did not see of an address cannot have changed: no new one has such a part.
        if body.shown != shown_address(server.url):
            raise HTTPException(409, MOVED)
        if hidden_part(server.url) and body.url == shown_address(server.url):
            body = body.model_copy(update={"url": None})  # The page's own text, not a new address.
        if body.url is not None and body.url.strip() != server.url:
            check_new(body.url)  # An address stored earlier stays for correction.
        check_address(body, server)
        check_token(body, server)
        check_encrypted(body, server)
        if body.name is not None:
            check_name(body.name, server_id)
        try:
            store.update_mcp_server(
                server_id,
                name=body.name,
                url=body.url,
                token=body.token.strip() if body.token is not None else None,
                permission=body.permission,
                enabled=body.enabled,
                allow_public=public_after(body, server),
                same_server=body.url is not None and corrected(server.url, body.url),
                shown=server.url,
                had_token=bool(server.token or server.locked),
                with_it=lambda db: change_home(
                    db,
                    server_id,
                    lambda word: word_after(word, server, after(body, server), body.home_assistant),
                ),
            )
        except AddressChanged as error:
            raise HTTPException(409, MOVED) from error
        except sqlite3.IntegrityError as error:
            raise HTTPException(400, "Eine Integration mit diesem Namen gibt es schon.") from error
        except VaultError as error:
            raise HTTPException(409, NOT_STORED) from error
        await integrations.refresh_server(server_id)
        return out(require(server_id))

    @router.post("/{server_id}/refresh")
    async def refresh_integration(server_id: int) -> IntegrationOut:
        require(server_id)
        await integrations.refresh_server(server_id)
        return out(require(server_id))

    @router.delete("/{server_id}", status_code=204)
    async def remove_integration(server_id: int, body: IntegrationRemoval | None = None) -> None:
        # On the loop that tries to connect again, so its next attempt can be ended.
        server = require(server_id)
        if body is None or body.shown != shown_address(server.url):
            raise HTTPException(409, MOVED)
        try:
            removed = store.remove_mcp_server(server_id, shown=server.url)
        except AddressChanged as error:
            raise HTTPException(409, MOVED) from error
        if not removed:
            raise HTTPException(404, "Diese Integration gibt es nicht.")
        forget_home(store, server_id)
        integrations.forget(server_id)

    return router
