"""The language model of a voice conversation, reached like every other service at home.

Pipecat's Ollama service streams the answer through the OpenAI client. With its own HTTP client
it would use proxies from the environment, follow redirects and connect to whatever the host
name resolves to at that moment. Here it gets a client that does none of that, with the rules of
``pebbo.local_http``: every address of the host must be at home, and the connection goes to
exactly the addresses that were checked. An answer also ends at a fixed size and time (decision 207).
When the conversation is interrupted or ends, Pipecat closes the answer, and with it the connection.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, cast

import httpx2
from openai import AsyncOpenAI
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.ollama.llm import OLLamaLLMService

from pebbo.local_http import local_addresses, server_url
from pebbo.providers.service import AT_HOME, Outside

# Like the client Pipecat would create: connections stay open, so an answer starts quickly.
_LIMITS = httpx2.Limits(max_connections=1000, max_keepalive_connections=100, keepalive_expiry=None)
_TIMEOUT = httpx2.Timeout(600.0, connect=5.0)
# One answer. Ollama streams about 250 bytes for a token, so this is room for more than 60,000 tokens,
# hours of speech. Pebbo asks for 160.
MOST_BYTES = 16 * 1024 * 1024
# From the request to the last word. The model may be silent for ten minutes, as before, for example
# while it is loaded. The rest is enough for 4096 tokens, the whole context of Pebbo's model, at two
# a second.
MOST_SECONDS = 3600.0


class _Answer(httpx2.AsyncByteStream):
    """The bytes of an answer as they arrive, until there are too many or it takes too long."""

    def __init__(self, stream: httpx2.AsyncByteStream, until: float) -> None:
        self._stream, self._until = stream, until

    async def __aiter__(self) -> AsyncIterator[bytes]:
        parts, received = aiter(self._stream), 0
        while True:
            try:
                async with asyncio.timeout_at(self._until):
                    part = await anext(parts, None)
            except TimeoutError:
                await self.aclose()
                raise httpx2.ReadTimeout("The answer of the model takes too long.") from None
            if part is None:
                return
            received += len(part)
            if received > MOST_BYTES:
                await self.aclose()
                raise httpx2.RemoteProtocolError("The answer of the model is too long.")
            yield part

    async def aclose(self) -> None:
        await self._stream.aclose()


class HomeTransport(httpx2.AsyncBaseTransport):
    """Sends each request straight to an address at home that was checked for this request."""

    def __init__(self) -> None:
        # No proxy is given and none is read from the environment.
        self._direct = httpx2.AsyncHTTPTransport(trust_env=False, limits=_LIMITS)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        url = request.url
        if url.userinfo:
            raise ValueError("The address must not contain a user name or password.")
        # The lookup can take a moment with .local names, so it does not block the conversation.
        addresses = await asyncio.to_thread(local_addresses, f"{url.scheme}://{url.netloc.decode('ascii')}")
        until = asyncio.get_running_loop().time() + MOST_SECONDS
        failure: Exception = httpx2.ConnectError("There is no address to connect to.", request=request)
        for _family, address in addresses:
            checked = str(address[0])
            # The Host header keeps the name. Only the connection is told the checked address.
            request.url = url.copy_with(host=checked)
            if url.scheme == "https" and checked != url.host:
                request.extensions = {**request.extensions, "sni_hostname": url.host}
            try:
                async with asyncio.timeout_at(until):
                    response = await self._direct.handle_async_request(request)
            except TimeoutError:
                raise httpx2.ReadTimeout("The model takes too long.", request=request) from None
            except (httpx2.ConnectError, httpx2.ConnectTimeout) as error:
                failure = error  # Nothing was sent yet, so the next address may answer.
            else:
                response.stream = answer = _Answer(cast(httpx2.AsyncByteStream, response.stream), until)
                if response.headers.get("content-encoding", "identity") != "identity":
                    # Unpacked, a small answer could become one of any size.
                    await answer.aclose()
                    raise httpx2.RemoteProtocolError("The answer of the model is compressed.")
                return response
            finally:
                request.url = url
        raise failure

    async def aclose(self) -> None:
        await self._direct.aclose()


def home_client() -> httpx2.AsyncClient:
    """An HTTP client for streamed requests to a service at home: no proxy, no redirect."""
    return httpx2.AsyncClient(
        transport=HomeTransport(),
        trust_env=False,
        follow_redirects=False,
        timeout=_TIMEOUT,
        headers={"Accept-Encoding": "identity"},
    )


class LocalOllamaLLMService(OLLamaLLMService):
    """Pipecat's Ollama service with Pebbo's HTTP client instead of the OpenAI client's own.

    ``outside`` is asked before the model gets the context, and its answer, if there is one, is said
    instead (see ``pebbo.providers``). Otherwise its note, if there is one, is said after the model's.
    """

    def __init__(
        self,
        *,
        base_url: str,
        outside: Callable[[LLMContext], Awaitable[Outside]] | None = None,
        **kwargs: Any,
    ) -> None:
        server_url(base_url)  # Refuses credentials before a library can repeat them in a log.
        super().__init__(base_url=base_url, **kwargs)
        self._outside = outside

    async def _process_context(self, context: LLMContext) -> None:
        asked = await self._outside(context) if self._outside is not None else AT_HOME
        if asked.answer:
            await self._push_llm_text(asked.answer)
            return
        await super()._process_context(context)
        if asked.note:
            await self._push_llm_text(f" {asked.note}")

    # Pipecat's Ollama service declares it this way, its base class with more named arguments.
    def create_client(self, base_url: Any = None, **kwargs: Any) -> AsyncOpenAI:  # type: ignore[override]
        return AsyncOpenAI(
            api_key=kwargs.get("api_key"),
            base_url=base_url,
            default_headers=kwargs.get("default_headers"),
            http_client=home_client(),
        )
