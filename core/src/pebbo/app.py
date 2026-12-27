"""HTTP application of the Pebbo core."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from loguru import logger
from starlette.types import ASGIApp

from pebbo import __version__

if TYPE_CHECKING:
    from pebbo.approvals.service import Approvals
    from pebbo.calendars.sync import CalendarSync
    from pebbo.chat import TextChat
    from pebbo.instances.peers import Peers
    from pebbo.routines.engine import RoutineScheduler
    from pebbo.store import Store
    from pebbo.tools.registry import ToolRegistry
    from pebbo.voice.pipeline import VoiceServices


def create_app(
    voice: "VoiceServices | None" = None,
    web_dist: str | None = None,
    store: "Store | None" = None,
    peers: "Peers | None" = None,
    chat: "TextChat | None" = None,
) -> FastAPI:
    """Create the core application.

    Args:
        voice: Loaded voice services. Without them, no conversations are served.
        web_dist: Directory of the built PC app and control centre to serve at ``/``.
        store: The instance database. With it, the control centre API and the phone app API
            are served.
        peers: The paired other instances. By default they come from the database.
        chat: The text chat for phones. By default it uses the voice services' model.

    The interactive API docs are disabled because they load assets from a public CDN,
    which would break the local-first rule.
    """

    store = store or (voice.store if voice is not None else None)
    registry = voice.registry if voice is not None else _registry() if store is not None else None
    routines, calendars = _planning(store, voice, registry)
    delivery = None
    if store is not None:
        from pebbo.delivery import delivery_for

        delivery = delivery_for(store)
    relay = None
    if store is not None:
        from pebbo.remote.link import RelayLink

        relay = RelayLink(store)
    integrations = None
    approvals = None
    if store is not None and registry is not None:
        from pebbo.approvals.service import Approvals
        from pebbo.tools.mcp import McpTools

        integrations = McpTools(store, registry)
        # Voice, text chat and routines all run their tools through this registry, so a sensitive
        # call is held for approval whoever asks for it.
        approvals = registry.guard = Approvals(store, registry, integrations)

    stopping: asyncio.Task[None] | None = None
    # Everything that asks this flag before it begins something by itself.
    beginners = [
        registry,
        calendars,
        delivery.router if delivery is not None else None,
        voice.router if voice is not None else None,
    ]

    def set_stopping(value: bool) -> None:
        for beginner in beginners:
            if beginner is not None:
                beginner.stopping = value

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        nonlocal stopping
        stopping = None
        set_stopping(False)
        if delivery is not None:
            # Due reminders reach the phone outbox also when no voice pipeline is loaded.
            delivery.router.start()
        if voice is not None:
            voice.scheduler.start()
            if voice.router is not None:
                await voice.router.start()
        if routines is not None and calendars is not None:
            routines.start()
            calendars.start()
        # Connect to the MCP servers in the background, so a slow one never delays the start.
        if integrations is not None:
            integrations.start()
        if approvals is not None:
            approvals.start()
        try:
            if relay is not None:
                await relay.start()  # Connects only if the owner switched it on.
            yield
        finally:
            try:
                await stop_planned()
                # Here and not above: a relay that no longer answers takes seconds, and until then
                # neither planned work nor an open page may wait for it.
                if relay is not None:
                    await relay.stop()
            finally:
                if approvals is not None:
                    approvals.stop()
                if store is not None:
                    await asyncio.to_thread(store.finish_withdrawals)

    def begin_nothing() -> None:
        """From now on no tool, reminder, routine, end of a timer or planned check begins. The signal
        handler calls this too (pebbo.serving), so it does nothing else."""
        set_stopping(True)

    async def stop_planned() -> None:
        """End what Pebbo does by itself. The server calls this as it begins to wait for open pages
        (pebbo.serving). Every later call waits for the first one."""
        nonlocal stopping
        begin_nothing()
        if stopping is None:
            logger.info("Pebbo stops. Nothing begins any more.")
            stopping = asyncio.create_task(end_planned())
        await asyncio.shield(stopping)

    async def end_planned() -> None:
        if integrations is not None:
            integrations.stop()
        ends = []
        if routines is not None and calendars is not None:
            ends += [routines.stop(), calendars.stop()]
        if voice is not None:
            ends.append(voice.scheduler.stop())
            if voice.router is not None:
                ends.append(voice.router.stop())
        if delivery is not None:
            ends.append(delivery.router.stop())
        # All at once, so that none goes on while another one takes long to end.
        for error in await asyncio.gather(*ends, return_exceptions=True):
            if isinstance(error, Exception):
                logger.error("Something Pebbo had planned did not end: {}", type(error).__name__)

    async def no_conversations() -> None:
        pass

    app = FastAPI(
        title="Pebbo core",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.begin_nothing = begin_nothing
    app.state.stop_planned = stop_planned
    app.state.end_conversations = no_conversations  # Replaced where there is a voice.

    from pebbo.access import LocalAccess
    from pebbo.restored import SamePage

    if store is not None:
        app.add_middleware(SamePage, mark=store.restored_mark)
    app.add_middleware(LocalAccess)  # Added last, so it looks at a request first.

    _keep_values_out_of_errors(app)

    @app.get("/health")
    def health() -> dict[str, str]:
        # The page names the language Pebbo speaks and marks its words with it.
        spoken = {"language": store.language} if store is not None else {}
        return {"status": "ok", "version": __version__, **spoken}

    # Integrations with device states (StateSource) attach to app.state.routines.
    app.state.routines = routines
    # Tool sources that know their own tools and devices attach to app.state.approvals.
    app.state.approvals = approvals
    if (
        store is not None
        and relay is not None
        and integrations is not None
        and approvals is not None
        and routines is not None
        and calendars is not None
    ):
        from pebbo.approvals.api import approval_control_router
        from pebbo.calendars.api import calendar_router
        from pebbo.chat import TextChat, current_model
        from pebbo.config import ServerConfig
        from pebbo.control_api import control_router
        from pebbo.devices.gateway import device_router
        from pebbo.instances.api import instance_control_router, peer_router, register_handoff_tool
        from pebbo.instances.peers import Peers
        from pebbo.integrations_api import integrations_router
        from pebbo.phones import app_router, phone_control_router
        from pebbo.providers.api import provider_router
        from pebbo.providers.service import providers_for
        from pebbo.remote.api import relay_control_router
        from pebbo.routines.api import routines_router

        if chat is None:
            chat = TextChat(store, current_model(voice), registry=registry, language=store.language)
        providers = providers_for(store)
        providers.home = integrations
        text_chat = chat

        def person_removed() -> None:
            # Their phones are gone with them, and so is what they wrote or were asking a provider.
            text_chat.drop_unpaired()
            providers.stop_ended()
            # So are their calendars, whose hosts nobody may reach or look up any more.
            calendars.refresh_guard()

        app.include_router(control_router(store, on_person_removed=person_removed))
        app.include_router(provider_router(providers))
        app.include_router(device_router(store, voice))
        app.include_router(integrations_router(store, integrations))
        app.include_router(routines_router(store, routines, approvals))
        app.include_router(calendar_router(store, calendars))
        app.include_router(approval_control_router(store, approvals))
        if peers is None:
            config = ServerConfig()
            peers = Peers(store, config.instance_name, config.own_address())
        app.include_router(peer_router(peers))
        app.include_router(instance_control_router(peers))
        app.include_router(phone_control_router(store, chat))
        app.include_router(relay_control_router(store, relay))
        app.include_router(app_router(store, chat, approvals, relay.book))
        relay.serve(_phone_api(store, chat, approvals))
        if voice is not None:
            register_handoff_tool(voice.registry, peers)
            if voice.router is not None:
                from pebbo.compute_api import compute_router

                app.include_router(compute_router(voice.router))
    if voice is not None:
        _add_voice_routes(app, voice)
    if web_dist:
        app.mount("/", StaticFiles(directory=Path(web_dist), html=True), name="web")
    return app


def _keep_values_out_of_errors(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def invalid(_request: Request, error: RequestValidationError) -> JSONResponse:
        # Say what is wrong and where, but do not repeat the submitted value: it can be a
        # code, a token or something a person wrote.
        details = [{"type": item["type"], "loc": item["loc"], "msg": item["msg"]} for item in error.errors()]
        return JSONResponse({"detail": details}, status_code=422)


def _phone_api(store: "Store", chat: "TextChat", approvals: "Approvals") -> ASGIApp:
    """The phone API alone, for phones away from home (``pebbo.remote.gate``). It has no other routes."""
    from pebbo.phones import app_router

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    _keep_values_out_of_errors(app)
    app.include_router(app_router(store, chat, approvals))
    return app


def _registry() -> "ToolRegistry":
    """The tools of a core without voice services. Everything shares them, as with voice: the chat
    teaches routines against the same tools the scheduler later runs them with."""
    from pebbo.chat import current_model
    from pebbo.routines.structure import llm_structurer
    from pebbo.tools import builtin_tools

    model = current_model(None)
    return builtin_tools(llm_structurer(lambda: (model().base_url, model().model)))


def _planning(
    store: "Store | None", voice: "VoiceServices | None", registry: "ToolRegistry | None"
) -> "tuple[RoutineScheduler | None, CalendarSync | None]":
    """The routine scheduler and the calendar sync. They need no language model."""
    if store is None or registry is None:
        return None, None
    from pebbo.calendars.sync import CalendarSync
    from pebbo.routines.engine import RoutineScheduler

    speak = voice.scheduler.announce if voice is not None else None
    return RoutineScheduler(store, registry, speak), CalendarSync(store)


def _add_voice_routes(app: FastAPI, voice: "VoiceServices") -> None:
    from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
    from pipecat.transports.smallwebrtc.request_handler import (
        SmallWebRTCPatchRequest,
        SmallWebRTCRequest,
        SmallWebRTCRequestHandler,
    )

    from pebbo.voice.pipeline import run_conversation, webrtc_transport
    from pebbo.voice.webrtc import keep_connections_sound

    keep_connections_sound()
    # No ICE servers: the browser and the core talk directly on the local network, and
    # aiortc would otherwise fall back to a public STUN server.
    handler = SmallWebRTCRequestHandler(ice_servers=[])
    app.state.end_conversations = handler.close

    @app.post("/api/offer")
    async def offer(request: SmallWebRTCRequest, background_tasks: BackgroundTasks) -> dict[str, Any] | None:
        async def on_connection(connection: SmallWebRTCConnection) -> None:
            background_tasks.add_task(run_conversation, webrtc_transport(connection), voice)

        return await handler.handle_web_request(request=request, webrtc_connection_callback=on_connection)

    @app.patch("/api/offer")
    async def ice_candidate(request: SmallWebRTCPatchRequest) -> dict[str, str]:
        await handler.handle_patch_request(request)
        return {"status": "success"}
