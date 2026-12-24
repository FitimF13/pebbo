"""Control centre API for integrations: MCP servers such as Home Assistant.

Served under ``/api/control/integrations`` and, like the rest of the control centre, only
on this computer (see ``pebbo.access``). The access token is write-only: the API accepts
it but never returns it, only whether one is stored.
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from pebbo.approvals.storage import approval_book
from pebbo.store import IntegrationPermission, McpServer, Store
from pebbo.tools.mcp import (
    EVERY_ENTITY,
    McpTools,
    ServerStatus,
    beyond_assist,
    every_entity,
    home_anchor,
    is_home,
    public_host,
    set_home,
    slug,
)
from pebbo.vault import NOT_STORED, VaultError

_URL = r"^https?://\S+$"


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
    name: str | None = Field(default=None, min_length=1, max_length=40)
    url: str | None = Field(default=None, min_length=8, max_length=300, pattern=_URL)
    # None keeps the stored token, an empty string removes it.
    token: str | None = Field(default=None, max_length=2000)
    permission: IntegrationPermission | None = None
    enabled: bool | None = None
    allow_public: bool | None = None
    home_assistant: bool | None = None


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
            url=server.url,
            permission=server.permission,
            enabled=server.enabled,
            allow_public=server.allow_public,
            home_assistant=is_home(store, server),
            has_token=bool(server.token) or server.locked,
            public_host=None if beyond_assist(store, server) else public_host(server),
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

    def named_after(server: McpServer, body: IntegrationPatch) -> McpServer | None:
        """The entry as a change would leave it, if it would then be the home's Home Assistant."""
        after = replace(server, url=body.url.strip()) if body.url is not None else server
        if body.home_assistant is None:
            # The owner's word stays with an entry only at the address it was given for.
            named = approval_book(store).home(server.id) == home_anchor(after)
        else:
            named = body.home_assistant
        return after if named else None

    def check_address(body: IntegrationPatch, server: McpServer) -> None:
        """Refuse the address that reaches every entity for the home's Home Assistant.

        Checked before anything is stored and before the server is contacted, so no token is
        saved for such an address. An entry stored like this by an earlier version stays, and
        the owner can still correct its address, withdraw the word, switch it off, change who
        may use it and remove it. Whatever would use it is refused: an address, the word, a new
        token and switching it on.
        """
        after = named_after(server, body)
        uses = body.url is not None or body.home_assistant or body.enabled or (body.token or "").strip()
        if after is not None and uses and every_entity(after.url):
            raise HTTPException(400, EVERY_ENTITY)

    @router.get("")
    def list_integrations() -> list[IntegrationOut]:
        return [out(server) for server in store.mcp_servers()]

    @router.post("", status_code=201)
    async def add_integration(body: IntegrationIn) -> IntegrationOut:
        if body.home_assistant and every_entity(body.url):
            raise HTTPException(400, EVERY_ENTITY)
        check_name(body.name)
        try:
            server = store.add_mcp_server(
                body.name,
                body.url,
                body.token.strip(),
                body.permission,
                enabled=body.enabled,
                allow_public=body.allow_public,
            )
        except sqlite3.IntegrityError as error:
            raise HTTPException(400, "Eine Integration mit diesem Namen gibt es schon.") from error
        except VaultError as error:
            raise HTTPException(409, NOT_STORED) from error
        set_home(store, server, body.home_assistant)
        await integrations.refresh_server(server.id)
        return out(require(server.id))

    @router.patch("/{server_id}")
    async def update_integration(server_id: int, body: IntegrationPatch) -> IntegrationOut:
        check_address(body, require(server_id))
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
                allow_public=body.allow_public,
            )
        except sqlite3.IntegrityError as error:
            raise HTTPException(400, "Eine Integration mit diesem Namen gibt es schon.") from error
        except VaultError as error:
            raise HTTPException(409, NOT_STORED) from error
        if body.home_assistant is not None:
            # Said for the entry as it is after this change. A new address without this word is
            # a server the owner has not named, so the old word does not carry over.
            set_home(store, require(server_id), body.home_assistant)
        await integrations.refresh_server(server_id)
        return out(require(server_id))

    @router.post("/{server_id}/refresh")
    async def refresh_integration(server_id: int) -> IntegrationOut:
        require(server_id)
        await integrations.refresh_server(server_id)
        return out(require(server_id))

    @router.delete("/{server_id}", status_code=204)
    def remove_integration(server_id: int) -> None:
        server = store.mcp_server(server_id)
        if server is None or not store.remove_mcp_server(server_id):
            raise HTTPException(404, "Diese Integration gibt es nicht.")
        set_home(store, server, False)
        integrations.forget(server_id)

    return router
