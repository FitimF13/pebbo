"""The gateway as an ASGI application.

It has two paths: ``POST /v1/send`` and ``GET /v1/health``. This module opens no listener and
nothing starts one. A request is authenticated from its header before its body is read, the
body is cut off at the limit while it arrives, and no answer repeats anything a client sent.
"""

import asyncio
import base64
import binascii
import json
import logging
from typing import Any

from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from pebbo.pushgateway import fields
from pebbo.pushgateway.limits import GatewayLimits
from pebbo.pushgateway.providers import PROVIDERS
from pebbo.pushgateway.service import Outcome, PushGateway, PushRequest, SendResult

_log = logging.getLogger("pebbo.pushgateway")

_STATUS: dict[Outcome, int] = {
    Outcome.ACCEPTED: 200,
    Outcome.DUPLICATE: 200,
    Outcome.RETRY: 503,
    Outcome.GONE: 410,
    Outcome.REJECTED: 422,
    Outcome.EXPIRED: 410,
    Outcome.UNAUTHORIZED: 401,
    Outcome.FORBIDDEN: 403,
    Outcome.INVALID: 400,
    Outcome.TOO_LARGE: 413,
    Outcome.TIMEOUT: 408,
    Outcome.RATE_LIMITED: 429,
    Outcome.BUSY: 503,
    Outcome.DISABLED: 503,
    Outcome.PROVIDER_REFUSED: 502,
    Outcome.INTERNAL_ERROR: 500,
}

_REQUIRED = frozenset({"v", "instance", "provider", "target", "id", "ciphertext", "ttl"})
_OPTIONAL = frozenset({"collapse"})


def gateway_app(gateway: PushGateway) -> Starlette:
    """The ASGI application of one gateway. Serving it is up to whoever builds it."""

    async def send(request: Request) -> Response:
        try:
            return _answer(await _send(gateway, request))
        except Exception as error:
            _log.error("push gateway failed type=%s", type(error).__name__)
            return _answer(SendResult(Outcome.INTERNAL_ERROR))

    async def health(request: Request) -> Response:
        return JSONResponse(gateway.health(), headers={"Cache-Control": "no-store"})

    app = Starlette(
        routes=[
            Route("/v1/send", send, methods=["POST"]),
            Route("/v1/health", health, methods=["GET"]),
        ]
    )
    app.router.redirect_slashes = False
    return app


def _answer(result: SendResult) -> Response:
    body: dict[str, object] = {"outcome": result.outcome.value}
    headers = {"Cache-Control": "no-store"}
    if result.retry_after is not None:
        body["retry_after"] = result.retry_after
        headers["Retry-After"] = str(result.retry_after)
    if result.outcome is Outcome.UNAUTHORIZED:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(body, status_code=_STATUS[result.outcome], headers=headers)


async def _send(gateway: PushGateway, request: Request) -> SendResult:
    limits = gateway.limits
    credential = _bearer(request, limits)
    if credential is None:
        return SendResult(Outcome.UNAUTHORIZED)
    admission = gateway.admit(credential)
    if isinstance(admission, SendResult):
        return admission
    try:
        refused = _refused_before_reading(request, limits)
        if refused is not None:
            return SendResult(refused)
        body = await _read(request, limits)
        if isinstance(body, Outcome):
            return SendResult(body)
        push = _parse(body, limits)
        if push is None:
            return SendResult(Outcome.INVALID)
        return await gateway.deliver(admission, push)
    finally:
        admission.release()


def _bearer(request: Request, limits: GatewayLimits) -> str | None:
    values = request.headers.getlist("authorization")
    if len(values) != 1:
        return None
    scheme, _, credential = values[0].partition(" ")
    if scheme.lower() != "bearer" or not credential or len(credential) > limits.max_credential_chars:
        return None
    return credential


def _refused_before_reading(request: Request, limits: GatewayLimits) -> Outcome | None:
    """What the headers alone rule out, so that such a body is never read."""
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "application/json":
        return Outcome.INVALID
    declared = request.headers.getlist("content-length")
    if len(declared) > 1:
        return Outcome.INVALID
    if declared:
        length = declared[0]
        if not (length.isascii() and length.isdigit()) or len(length) > 12:
            return Outcome.INVALID
        if int(length) > limits.max_body_bytes:
            return Outcome.TOO_LARGE
    return None


async def _read(request: Request, limits: GatewayLimits) -> bytes | Outcome:
    """Read the body piece by piece and stop at the first one that exceeds the limit."""
    body = bytearray()
    try:
        async with asyncio.timeout(limits.body_timeout):
            async for chunk in request.stream():
                if len(body) + len(chunk) > limits.max_body_bytes:
                    return Outcome.TOO_LARGE
                body += chunk
    except TimeoutError:
        return Outcome.TIMEOUT
    except ClientDisconnect:
        return Outcome.INVALID
    return bytes(body)


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("A key appears twice")
    return result


def _no_number(text: str) -> Any:
    raise ValueError("Only whole numbers are allowed")


def _parse(body: bytes, limits: GatewayLimits) -> PushRequest | None:
    """The request in a body, or nothing. The reason is not reported: it could repeat the input."""
    try:
        data = json.loads(
            body.decode("utf-8"), object_pairs_hook=_unique, parse_float=_no_number, parse_constant=_no_number
        )
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or not _REQUIRED <= data.keys() <= _REQUIRED | _OPTIONAL:
        return None
    if type(data["v"]) is not int or data["v"] != 1:
        return None
    collapse = data.get("collapse")
    if not (
        fields.is_id(data["instance"])
        and data["provider"] in PROVIDERS
        and fields.is_target(data["target"])
        and fields.is_id(data["id"])
        and fields.is_count(data["ttl"], limits.max_ttl)
        and (collapse is None or fields.is_collapse(collapse))
    ):
        return None
    ciphertext = _ciphertext(data["ciphertext"], limits)
    if ciphertext is None:
        return None
    return PushRequest(
        instance=data["instance"],
        provider=data["provider"],
        entry=data["id"],
        ttl=data["ttl"],
        target=data["target"],
        ciphertext=ciphertext,
        collapse=collapse,
    )


def _ciphertext(value: object, limits: GatewayLimits) -> bytes | None:
    """Decode the base64 text of the ciphertext. Its content is never looked at."""
    if not isinstance(value, str) or not value.isascii():
        return None
    if not 0 < len(value) <= (limits.max_ciphertext_bytes + 2) // 3 * 4:
        return None
    try:
        decoded = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return None
    if not 0 < len(decoded) <= limits.max_ciphertext_bytes:
        return None
    return decoded
