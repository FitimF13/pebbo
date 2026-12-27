"""Tools from MCP servers, for example Home Assistant and, through it, Music Assistant.

The owner adds MCP servers in the control centre (name, URL, access token, permission).
Pebbo connects to each enabled server over Streamable HTTP, lists its tools and registers
each unambiguous one in the :class:`~pebbo.tools.registry.ToolRegistry` under the source
``mcp:<server name>``, with the server's name as a prefix. The
action agent then picks them by their descriptions like Pebbo's own tools, and the registry
checks the server's permission before a tool runs. No command words are involved.

Rules:

- A server must be on the home network (a private or loopback address) unless the owner
  explicitly allowed a public host for it. Only then is the host added to the runtime network
  guard (``pebbo.netguard``), and removed again when it is no longer needed. The name of any other
  server may only be looked up, for as long as its entry is switched on.
- The server the owner named as the home's Home Assistant is used only with the devices exposed
  to Assist. With the address that reaches every entity (:func:`every_entity`) Pebbo does not
  connect to it, lists no tools and lets no host through the network guard for it.
- A server that is down or misbehaves never breaks the conversation: listing and calling
  report a status or a short German sentence instead of raising.
- Credentials never leave over plain HTTP, whatever asks for it and wherever the server is
  (:func:`keeps_back`), and a request with credentials follows no redirect. What stands before
  the ``@`` or after a ``?`` or ``#`` in an address can be a key (:func:`hidden_part`): Pebbo
  connects to no such address and never shows that part. A public address is reached
  over HTTPS only. Over HTTPS every connection checks chain, validity and name with the
  certificates this computer already has (:func:`local_anchors`).
- Tokens and tool arguments are never logged at ``INFO``.
- In a conversation a tool runs only after the person's sentence was read a second time and
  asks for it (``Tool.consent``), unless the server marks the tool as read-only.
- What a call may do without an approval is decided by ``pebbo.approvals``, from the device
  overview of the server (:meth:`McpTools.overview`) and never from what the server says about
  its own tools.
- For a request to play something at the home's Home Assistant the devices are read once more in
  the session that sends it. The approvals judge it by that reading in the same last check as
  every call, so it reaches one available player or is not sent.

Pebbo opens a fresh MCP session for each call. On the home network this costs a few
milliseconds and avoids stale sessions after the server restarts.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import re
import socket
import sqlite3
import ssl
import sys
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field, replace
from typing import Any, Literal
from urllib.parse import unquote, urlsplit
from weakref import WeakValueDictionary

import httpcore2
import httpx2
from loguru import logger
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp.types import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    CallToolResult,
    Implementation,
    TextContent,
)
from mcp.types import Tool as McpTool

from pebbo import __version__, netguard
from pebbo.approvals.policy import OPENING, ToolInfo, away, definition, secured
from pebbo.approvals.storage import approval_book
from pebbo.languages import DEFAULT, Phrase, joined, within
from pebbo.mcp_names import slug as slug
from pebbo.mcp_names import tool_name as tool_name
from pebbo.store import McpServer, Store
from pebbo.tools.registry import (
    TOOL_CHANGED,
    ContextSource,
    Preview,
    Tool,
    ToolContext,
    ToolRegistry,
    ToolResult,
)

DONE = Phrase("Erledigt.", "Done.")
FAILED = Phrase("Das hat nicht geklappt.", "That didn't work.")
AMBIGUOUS_NAMES = (
    "Werkzeuge mit mehrdeutigen Namen wurden übersprungen. "
    "Gib Servern oder Werkzeugen am Anfang unterschiedliche Namen und verbinde sie erneut."
)
NOT_LOCAL = (
    "Diese Adresse liegt nicht im Heimnetz. Erlaube die öffentliche Adresse ausdrücklich, "
    "wenn du ihr vertraust."
)
# What a request carries could be read, and nothing shows who answers, so it needs HTTPS.
CLEARTEXT = (
    "Gesperrt: Pebbo sendet keine Zugangsdaten über http://. Richte auf dem Server HTTPS ein und trage "
    "seine https://-Adresse mit einem neuen Zugangstoken ein. Lösche danach den alten auf dem Server."
)
# For an address with a part that can be a key (:func:`hidden_part`), over HTTPS as well.
PART_BLOCKED = (
    "Gesperrt: Die Adresse enthält vor dem @ oder hinter ? oder # einen Teil, der ein Schlüssel sein kann. "
    "Pebbo sendet ihn nicht und zeigt ihn nicht an. Trage die https://-Adresse ohne diesen Teil ein und "
    "einen neuen Schlüssel als Zugangstoken. Lösche danach den alten auf dem Server."
)
PUBLIC_CLEARTEXT = "Gesperrt: Eine öffentliche Adresse erreicht Pebbo nur über https://."
BAD_URL = "Die Adresse muss mit http:// oder https:// beginnen."
UNCLEAR = (
    "Diese Adresse lässt sich nicht eindeutig lesen. Schreibe sie in der Form http://host:port/pfad: "
    "als Host einen Namen aus Buchstaben, Ziffern, Punkten, Bindestrichen und Unterstrichen oder "
    "eine IP-Adresse in üblicher Schreibweise, ohne Rückstrich."
)
NOT_FOUND = "Diese Adresse finde ich nicht."
UNREACHABLE = "Nicht erreichbar. Läuft der Server und stimmt die Adresse?"
TOKEN_REFUSED = "Der Server hat den Zugangstoken abgelehnt."  # noqa: S105 (a message)
# Added for a server that does not have to prove who it is, so Pebbo does not go back to it by itself.
BY_HAND = "Über http:// verbindet Pebbo nach einem Ausfall nicht von selbst: Wähle dann «Neu verbinden»."
UNTRUSTED = (
    "Das Zertifikat des Servers ist nicht gültig, nicht vertrauenswürdig oder gehört nicht zu dieser "
    "Adresse. Pebbo hat die Verbindung abgebrochen, bevor der Zugangstoken gesendet wurde."
)
REDIRECTED = (
    "Der Server leitet auf eine andere Adresse um, und Pebbo folgt dem nicht. Trage die Adresse ein, "
    "unter der er direkt antwortet."
)
TOKEN_LOCKED = "Der gespeicherte Zugangstoken ist nicht lesbar. «pebbo doctor» sagt, was fehlt."  # noqa: S105
DISABLED = "Ausgeschaltet."
# Said for a command that ended the connection, for example because the token was refused.
LOST = {
    "de": "{name} ist nicht mehr verbunden. Warum, steht im Kontrollzentrum.",
    "en": "{name} is no longer connected. The control centre says why.",
}
# Home Assistant's MCP server offers the devices exposed to Assist at ``ASSIST_PATH``. One level
# up it offers a set for administrators that reaches every entity.
ASSIST_PATH = "/api/mcp/assist"
EVERY_ENTITY_PATH = "/api/mcp"
EVERY_ENTITY = (
    f"Diese Adresse erreicht in Home Assistant alle Entitäten. Verwende die Adresse, die auf {ASSIST_PATH} "
    "endet: Sie enthält nur die Geräte, die für Assist freigegeben sind."
)

# Seconds to connect and list a server's tools.
LIST_TIMEOUT = 8.0
# Seconds until Pebbo tries a server again that it could not reach. Doubled each time, up to the most.
RETRY_SECONDS = 5.0
RETRY_MOST_SECONDS = 300.0
# Seconds a single tool call may take. Pebbo's answer waits for it, so keep it short.
CALL_TIMEOUT = 6.0
# A text result up to this length is spoken as it is, for example Home Assistant's "speech".
SHORT_TEXT = 160
# Tool descriptions are cut to this length, so many tools fit into the action agent's context.
MAX_DESCRIPTION = 400

# Home Assistant's tool with the state of all exposed devices. Pebbo puts a summary of it into
# its context instead of offering it as an action, because the answer is already being written
# while the action agent decides.
LIVE_CONTEXT_TOOL = "getlivecontext"
# Tools Pebbo does not offer because it covers them itself.
SKIPPED_TOOLS = frozenset({"getdatetime"})
# The device summary is refreshed at most this often and cut to this many characters.
LIVE_SECONDS = 30.0
LIVE_MAX_CHARS = 1200
# How long an answer waits for a stale device summary before it goes on without the new one.
LIVE_WAIT_SECONDS = 1.0

# For the model, after the sentence that a server is away.
AWAY_RULE = Phrase(
    "Geräte und Musik darüber kannst du jetzt nicht steuern, und wie sie stehen, weisst du nicht. Sag das "
    "ehrlich, wenn jemand danach fragt, und versprich nicht, es später zu tun.",
    "You can't control devices and music through it right now, and you don't know what state they are in. "
    "Say so honestly when someone asks about them, and don't promise to do it later.",
)

State = Literal["connected", "error", "disabled"]


class HostNotAllowed(Exception):
    """The server's address is not allowed. The message is German and meant for the owner."""


class TokenRefused(Exception):
    """The server answered 401 or 403."""


class Redirected(Exception):
    """The server answered a request that carried credentials with a redirect, which is never followed."""


class TokenLocked(Exception):
    """A token is stored for the server, but the instance's key does not open it."""


@dataclass
class ServerStatus:
    """How the connection to a server went the last time Pebbo tried."""

    state: State
    message: str = ""
    tools: list[str] = field(default_factory=list)
    live_context: bool = False
    checked_at: float | None = None
    # The server just did not answer (:func:`not_reached`). Nobody has to do anything about it.
    away: bool = False


@dataclass
class _Live:
    tool: str
    text: str = ""
    devices: list[dict[str, str]] = field(default_factory=list)
    # The devices of the last reading that worked, or ``None`` if the last one failed. Unlike
    # ``devices`` an old list is never kept here: what may run without an approval is decided from it.
    overview: list[dict[str, str]] | None = None
    fetched_at: float = -LIVE_SECONDS
    task: asyncio.Task[None] | None = None


def source_of(server: McpServer) -> str:
    return f"mcp:{server.name}"


def every_entity(url: str) -> bool:
    """Whether an address is Home Assistant's set that reaches every entity, however it is written.

    Only the path counts, read as a server or a proxy in front of it may read it: without query
    and fragment, with percent-encoded characters decoded, empty and dot segments resolved and
    upper and lower case alike. Every other path is the owner's own and is left alone.
    """
    try:
        path = unquote(urlsplit(url.strip()).path)
    except ValueError:
        return False
    segments: list[str] = []
    for segment in path.split("/"):
        if segment == "..":
            del segments[-1:]
        elif segment not in ("", "."):
            segments.append(segment.casefold())
    return segments == EVERY_ENTITY_PATH.strip("/").split("/")


# How to write an address that is clear, for the reports of setup and doctor.
CLEAR_FORM = (
    "http://host:port/path, with a host name of letters, digits, dots, hyphens and underscores or "
    "an IP address in its usual notation"
)
_HOST_LABEL = r"[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?"
_HOST_NAME = re.compile(rf"{_HOST_LABEL}(?:\.{_HOST_LABEL})*", re.IGNORECASE)
_USER = re.compile(r"[a-z0-9._~!$&'()*+,;=:%-]*", re.IGNORECASE)


def clear_address(url: str) -> bool:
    """Whether everyone who reads an address finds the same server in it.

    A browser, Python and the system do not read every address alike: a backslash, a host
    that is a number in an unusual notation, letters outside ASCII or an escaped character
    in the host, a dot at its end, an address in an IPv6 address, a zone or an empty port.
    Nor does everyone find the same one if an ``@`` follows a ``?`` or ``#`` without a path.
    What the owner sees in the control centre, what Pebbo compares and where a request goes
    could then be three different things. So the host is a name of letters, digits, hyphens,
    underscores and dots or an IP address as it is usually written, and the port a number.
    Nothing is looked up for this. The path is the owner's own, as before.
    """
    url = url.strip()
    if "\\" in url or " " in url or not url.isprintable():
        return False
    if re.match(r"[^:/?#]*://[^/?#]*[?#].*@", url):
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.netloc.isascii():
        return False
    user, _, where = parts.netloc.rpartition("@")
    if not _USER.fullmatch(user):
        return False
    if where.startswith("["):
        host, _, rest = where[1:].partition("]")
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            return False
        if "." in host or "%" in host:
            return False
    else:
        host, colon, number = where.partition(":")
        rest = colon + number
        if not _HOST_NAME.fullmatch(host):
            return False
        last = host.rsplit(".", 1)[-1].lower()
        if last.isdigit() or last.startswith("0x"):
            # A browser reads a host that ends in a number as an IPv4 address, in any notation.
            try:
                ipaddress.IPv4Address(host)
            except ValueError:
                return False
    return rest == "" or (rest[1:].isdigit() and bool(port))


def _login(url: str) -> str:
    """The user name and password in an address, everything before its ``@``, or "".

    An ``@`` in the path is the owner's own, as in ``https://host/@scope/mcp``. In an address that
    can be read as more than one server a password may be the reason, for example one with a ``/``.
    There everything up to the last ``@`` counts.
    """
    address = re.sub(r"^\s*[A-Za-z][A-Za-z0-9+.-]*://", "", url)
    if not clear_address(url):
        return address.rpartition("@")[0]
    return re.split(r"[/?#]", address, maxsplit=1)[0].rpartition("@")[0]


def hidden_part(url: str) -> bool:
    """Whether an address has a user name or password, or anything after its first ``?`` or ``#``.

    The only place that decides it. Some servers take their key there. What it is called is up to
    the server, so nothing tells a key from a harmless setting, and every such part is treated as
    one. Read from the text alone, so it also holds for an address nobody can read.
    """
    return _login(url) != "" or re.search(r"[?#][?#]*[^?#]", url.strip()) is not None


def shown_address(url: str) -> str:
    """An address as Pebbo shows it: a part that can be a key (:func:`hidden_part`) is left out."""
    if not hidden_part(url):
        return url
    login = _login(url)
    if re.search(r"[?#]", login):
        scheme, there, _rest = url.partition("://")  # Nobody can tell what is what.
        return f"{scheme}://…" if there and scheme.strip().isalpha() else "…"
    without = url.replace(f"{login}@", "…@", 1) if login else url
    return re.sub(r"([?#]).*", r"\1…", without, count=1, flags=re.DOTALL)


def home_anchor(server: McpServer) -> str:
    """What the owner's word "this is my Home Assistant" is tied to: this entry at this address.

    Another address, or a new entry that got the same number, is a server the owner did not name.
    """
    return json.dumps([server.id, server.url.rstrip("/"), server.created_at])


# In the approvals book in place of the owner's word: it was taken back, or no longer counts,
# for an entry at the address for every entity.
WITHDRAWN = "withdrawn:"


def held_anchor(server: McpServer) -> str:
    """What stays of the owner's word when it is taken back at the address for every entity.

    Nobody set such an entry up as a server of its own, so taking the word back does not turn it
    into one. It stays tied to this entry at this address like the word itself, and is never
    read as the word.
    """
    return f"{WITHDRAWN}{home_anchor(server)}"


def refusal_of(word: str, server: McpServer) -> str:
    """What stays in the approvals book of a word for a server that does not count, or no longer.

    Usually nothing. If it was said for this very entry at an address that reaches every entity,
    or is what was left of such a word, the refusal for that address stays (:func:`held_anchor`),
    also while the entry has another address. It can never allow anything: it only keeps Pebbo
    from asking the entry for every entity should it get that address back.
    """
    return f"{WITHDRAWN}{word.removeprefix(WITHDRAWN)}" if _refused_address(word, server) else ""


def _refused_address(word: str, server: McpServer) -> str:
    """The address for every entity that a word, or what is left of one, was said for this entry at."""
    try:
        number, url, created_at = json.loads(word.removeprefix(WITHDRAWN))
    except (ValueError, TypeError):
        return ""
    if not isinstance(url, str) or [number, created_at] != [server.id, server.created_at]:
        return ""
    return url if every_entity(url) else ""


def is_home(store: Store, server: McpServer) -> bool:
    """Whether the owner named this server as the home's Home Assistant, at the address it has now."""
    return approval_book(store).home(server.id) == home_anchor(server)


def refused_word(word: str, server: McpServer) -> bool:
    """Whether a server with this entry in the approvals book is one Pebbo does not connect to.

    It is the home's Home Assistant, or was until the owner took the word back, and has the
    address that reaches every entity. That address is the same one however it is written, so
    an entry that comes back to it in another spelling is refused as well. The same path on
    another host or port is a server the word was never said for.
    """
    if not every_entity(server.url):
        return False
    if word == home_anchor(server):
        return True
    earlier = _refused_address(word, server)
    return bool(earlier) and _host_of(earlier) == _host_of(server.url)


def word_after(word: str, before: McpServer, after: McpServer, home: bool | None) -> str:
    """What is in the approvals book for an entry once a change to it is stored.

    ``home`` is what the change says about the word: it is given, taken back, or not mentioned.
    A word is said for the entry as it is after the change. Without one, what is in the book
    stays only while the address stays. With another address the word is put down, so it is
    not there again when the earlier address comes back, and only the refusal of an address
    for every entity is left of it (:func:`refusal_of`).
    """
    if home:
        return home_anchor(after)
    if home is None and home_anchor(before) == home_anchor(after):
        return word
    return refusal_of(word, before)


def set_home(store: Store, server: McpServer, home: bool) -> bool:
    """Remember the owner's word for a server, or that it was taken back.

    ``False`` if the entry has another address by now or is gone. Then nothing changes.
    """
    return approval_book(store).change_home(
        server.id, server.url, lambda word: word_after(word, server, server, home)
    )


def forget_home(store: Store, server_id: int) -> None:
    """Leave nothing of the owner's word behind, for an entry that was removed."""
    approval_book(store).set_home(server_id, "")


def _server_of(url: str) -> tuple[str, str | None, str | None, str | None, int | None] | None:
    """Where a request to an address goes and as whom: everything but the path."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port or {"http": 80, "https": 443}.get(parts.scheme)
    except ValueError:
        return None
    return parts.scheme, parts.username, parts.password, parts.hostname, port


def host_name(host: str) -> str:
    """One spelling for a host, the one a browser shows: the only place that decides it.

    Lower case, without brackets and without a dot at the end, and an IPv6 address in its
    short form, so ``2001:DB8:0:0:0:0:0:1`` and ``2001:db8::1`` are one host. The short form
    is written here and not left to the Python version: the groups in hexadecimal without
    leading zeros, and the first longest run of two or more zero groups as ``::``. An address
    with a zone stays as written. Nothing is looked up.
    """
    host = host.lower().removeprefix("[").removesuffix("]").rstrip(".")
    if ":" not in host or "%" in host:
        return host
    try:
        number = int(ipaddress.IPv6Address(host))
    except ValueError:
        return host
    groups = [number >> shift & 0xFFFF for shift in range(112, -1, -16)]
    start, length, at = 0, 0, 0
    while at < len(groups):
        end = at
        while end < len(groups) and groups[end] == 0:
            end += 1
        if end - at > length:
            start, length = at, end - at
        at = max(end, at + 1)
    words = [format(group, "x") for group in groups]
    if length < 2:
        return ":".join(words)
    return f"{':'.join(words[:start])}::{':'.join(words[start + length :])}"


def same_host(before: str, after: str) -> bool:
    """Whether two addresses have the same host, which is what the network guard lets through.

    Compared in one spelling (:func:`host_name`). Nothing is looked up, so a name and the IP
    address behind it are two hosts.
    """
    try:
        hosts = [host_name(urlsplit(url.strip()).hostname or "") for url in (before, after)]
    except ValueError:
        return False
    return hosts[0] != "" and hosts[0] == hosts[1]


def _host_of(url: str) -> tuple[str | None, int | None] | None:
    """The host and the port a request to an address goes to, in one spelling (:func:`host_name`)."""
    server = _server_of(url)
    if server is None:
        return None
    host, port = server[3:]
    return host_name(host) if host else host, port


def assist_on_the_same_server(before: str, after: str) -> bool:
    """Whether ``after`` is the address for Assist on exactly the server of ``before``.

    The same scheme, host, port and user, the path ``ASSIST_PATH`` as it is written there, and
    neither query nor fragment. Never from an address that can hold a key (:func:`hidden_part`):
    nothing of such an entry goes on to the next address.
    """
    if hidden_part(before):
        return False
    server = _server_of(before)
    if server is None or server != _server_of(after):
        return False
    parts = urlsplit(after.strip())
    return parts.path == ASSIST_PATH and not parts.query and not parts.fragment


def corrected(before: str, after: str) -> bool:
    """Whether a change only corrects the address for every entity to the one for Assist beside it."""
    return every_entity(before) and assist_on_the_same_server(before, after)


def beyond_assist(store: Store, server: McpServer) -> bool:
    """Whether the home's Home Assistant is entered with the address that reaches every entity.

    Pebbo judges the calls of the home's Home Assistant by the devices exposed to Assist, so it
    does not connect to such an entry, also not after the owner took the word back
    (:func:`held_anchor`). A server the owner never named is left alone, whatever its path:
    each of its calls waits for an approval.
    """
    return refused_word(approval_book(store).home(server.id), server)


def encrypted(url: str) -> bool:
    """Whether the server at this address has to prove who it is before anything is sent."""
    return url.strip().lower().startswith("https://")


def in_clear(url: str, token: bool) -> bool:
    """Whether credentials would go to this address without HTTPS. The only place that decides it.

    Credentials are an access token and a user name or password in the address. Where the
    server is makes no difference: over plain HTTP nothing shows that the right one answers,
    neither on the home network nor on this computer.
    """
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False  # Pebbo connects to no address that cannot be read (:func:`clear_address`).
    return parts.scheme != "https" and (token or "@" in parts.netloc)


def keeps_back(url: str, token: bool) -> bool:
    """Whether Pebbo sends nothing to an address, so that no credentials leave the wrong way.

    They would go without HTTPS (:func:`in_clear`), or the address has a part that can be a key
    (:func:`hidden_part`), whatever its scheme. Everything that stores or uses an address asks this.
    """
    return hidden_part(url) or in_clear(url, token)


def has_credentials(server: McpServer) -> bool:
    """Whether a request to the server carries credentials, also ones that cannot be read right now."""
    return bool(server.token) or server.locked or "@" in urlsplit(server.url.strip()).netloc


def blocked(server: McpServer) -> bool:
    """Whether Pebbo does not connect to a stored entry, to protect its credentials (:func:`keeps_back`).

    Such an entry comes from an earlier version. It stays as it is until the owner changes it.
    """
    return keeps_back(server.url, bool(server.token) or server.locked)


def used_before(server: McpServer, token: str) -> bool:
    """Whether a token is one a blocked entry had already, in its field or in its address."""
    earlier = [_login(server.url), *re.split(r"[?#]", server.url, maxsplit=1)[1:]]
    known = [text for part in earlier for text in (part, unquote(part))]
    return blocked(server) and (token == server.token or any(token in text for text in known))


def blocked_for(store: Store, actions: list[dict[str, Any]]) -> list[str]:
    """The names of the blocked entries a routine's steps need. Until they move, those steps do nothing."""
    needed = store.servers_of(actions)
    return [server.name for server in store.mcp_servers() if server.id in needed and blocked(server)]


def parameters(schema: dict[str, Any] | None) -> dict[str, Any]:
    """The server's JSON schema as function parameters, always an object."""
    result = {key: value for key, value in (schema or {}).items() if key != "$schema"}
    result.setdefault("type", "object")
    result.setdefault("properties", {})
    return result


def _text(result: CallToolResult) -> str:
    return "\n".join(block.text for block in result.content if isinstance(block, TextContent)).strip()


def _payload(result: CallToolResult, text: str) -> Any:
    """The JSON in the text result, else the structured result, else ``None`` for plain text."""
    if text[:1] in "{[":
        try:
            return json.loads(text)
        except ValueError:
            return None
    if not text and isinstance(result.structured_content, dict):
        return result.structured_content
    return None


def _speech(payload: dict[str, Any]) -> str:
    """The "speech" of a Home Assistant intent response, if any."""
    speech = payload.get("speech")
    if isinstance(speech, dict):
        plain = speech.get("plain")
        if isinstance(plain, dict) and isinstance(plain.get("speech"), str):
            return str(plain["speech"]).strip()
    return ""


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= SHORT_TEXT else ""


def spoken_result(result: CallToolResult) -> ToolResult:
    """Turn a tool result into the short sentence Pebbo says after its answer."""
    text = _text(result)
    if result.is_error:
        return ToolResult(FAILED, ok=False, outcome="failed")
    payload = _payload(result, text)
    if isinstance(payload, dict):
        raw = payload.get("data")
        data: dict[str, Any] = raw if isinstance(raw, dict) else {}
        failed = payload.get("response_type") == "error" or payload.get("success") is False
        if failed or (data.get("failed") and not data.get("success")):
            return ToolResult(FAILED, ok=False, outcome="failed")
        speech = _short(_speech(payload))
        if speech:
            return ToolResult(speech, outcome="done")
        if payload.get("response_type") == "query_answer":
            # Pebbo answers questions about devices from its context, not with "Erledigt.".
            return ToolResult(outcome="answered")
        return ToolResult(DONE, outcome="done")
    if payload is None and _short(text):
        return ToolResult(_short(text), outcome="done")
    return ToolResult(DONE, outcome="done")


_STATES = {
    "on": Phrase("an", "on"),
    "off": Phrase("aus", "off"),
    "playing": Phrase("spielt", "playing"),
    "paused": Phrase("pausiert", "paused"),
    "idle": Phrase("bereit", "ready"),
    "standby": Phrase("Standby", "standby"),
    "open": Phrase("offen", "open"),
    "closed": Phrase("geschlossen", "closed"),
    "opening": Phrase("öffnet", "opening"),
    "closing": Phrase("schliesst", "closing"),
    "locked": Phrase("abgeschlossen", "locked"),
    "unlocked": Phrase("aufgeschlossen", "unlocked"),
    "home": Phrase("zu Hause", "at home"),
    "not_home": Phrase("weg", "away"),
    "unavailable": Phrase("nicht erreichbar", "unavailable"),
    "unknown": Phrase("unbekannt", "unknown"),
}
_AREA = Phrase("- Bereich {room}:", "- Area {room}:")
_LIVE = Phrase(
    "Geräte im Haus gerade jetzt, laut {server}. Fragen nach Geräten beantwortest du nur damit:",
    "Devices in the house right now, according to {server}. Answer questions about devices only with this:",
)
_ATTRIBUTES = ("current_temperature", "temperature", "media_title", "media_artist", "volume_level")


def _value(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        text = text[1:-1]
    return text


def _devices(text: str) -> list[dict[str, str]]:
    """Parse the YAML list in Home Assistant's live context without a YAML library."""
    devices: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    # The value being read and how far its key is indented. Deeper lines after it go on with it: Home
    # Assistant wraps long ones, such as a device's many names.
    name, value, depth = "", "", 0
    for line in text.splitlines():
        stripped = line.strip()
        indent = len(line) - len(line.lstrip())
        if current is not None and value and stripped and indent > depth:
            value = f"{value} {stripped}"
            current[name] = _value(value)
            continue
        if line.startswith("- "):
            current = {}
            devices.append(current)
            stripped = line[2:].strip()
        elif current is None or not line.startswith(" "):
            continue
        key, separator, rest = stripped.partition(":")
        name, value, depth = key.strip(), rest.strip(), max(indent, 2)
        if separator and value:
            current[name] = _value(value)
    return [device for device in devices if device.get("names")]


def _live_text(raw: str) -> str:
    """The text of a live context result, which Home Assistant wraps in JSON."""
    try:
        payload = json.loads(raw)
    except ValueError:
        return raw
    result = payload.get("result") if isinstance(payload, dict) else None
    return result if isinstance(result, str) else raw


def live_devices(raw: str) -> list[dict[str, str]]:
    """The devices in a live context result, each with its names, domain, state and areas."""
    return _devices(_live_text(raw))


def readable_devices(raw: str) -> list[dict[str, str]] | None:
    """Like :func:`live_devices`, but ``None`` if the result is not clearly a list, such as an error.

    An empty list has to be there as one ("[]").
    """
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = None
    if isinstance(payload, dict) and payload.get("success") is False:
        return None
    text = _live_text(raw)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    empty = lines[-1:] == ["[]"] and len(lines) <= 2  # At most the heading comes before it.
    return _devices(text) or ([] if empty else None)


NO_DEVICES = Phrase(
    "Welche Geräte es im Haus gibt, sehe ich gerade nicht. Darum kann ich nicht sagen, was die Routine "
    "schalten würde. Versuch es bitte später noch einmal.",
    "I can't see right now which devices there are in the house. So I can't say what the routine "
    "would switch. Please try again later.",
)
# Home Assistant's intents that can reach any device, with what they do to a usual device, to a
# lock and to something that opens. Turning a lock "off" unlocks it.
_ADJUST = Phrase("einstellen", "adjust")
_DEVICE_INTENTS = {
    "hassturnon": (
        Phrase("einschalten", "turn on"),
        Phrase("abschliessen", "lock"),
        Phrase("öffnen", "open"),
    ),
    "hassturnoff": (
        Phrase("ausschalten", "turn off"),
        Phrase("aufschliessen", "unlock"),
        Phrase("schliessen", "close"),
    ),
    "hasssetposition": (_ADJUST, _ADJUST, Phrase("verstellen", "move")),
    "hasslightset": (_ADJUST, _ADJUST, _ADJUST),
}
_GROUPS = {
    "light": Phrase("alle Lichter", "all lights"),
    "switch": Phrase("alle Schalter", "all switches"),
    "fan": Phrase("alle Ventilatoren", "all fans"),
    "media_player": Phrase("alle Lautsprecher", "all speakers"),
    "cover": Phrase("alle Storen und Tore", "all blinds and gates"),
    "lock": Phrase("alle Schlösser", "all locks"),
}
_EVERY_OF_TYPE = Phrase("alle Geräte vom Typ {domain}", "all devices of the type {domain}")
_DOING = Phrase("{what} {verb}", "{verb} {what}")
_AND = Phrase(" und ", " and ")
_OPENING = OPENING
# Intents that leave every other kind of device in a room alone.
_ONLY = {"hasssetposition": _OPENING, "hasslightset": frozenset({"light"})}


def _parts(value: Any) -> list[str]:
    """The text values of an argument or attribute, which may be a list or separated by commas."""
    items = value if isinstance(value, list) else str("" if value is None else value).split(",")
    return [str(item).strip() for item in items if str(item).strip()]


def _verb(verbs: tuple[Phrase, Phrase, Phrase], domains: set[str]) -> Phrase:
    """What an intent does to devices of these domains."""
    if domains == {"lock"}:
        return verbs[1]
    return verbs[2] if domains and domains <= _OPENING else verbs[0]


def _guards_the_home(device: dict[str, str]) -> bool:
    """The same devices that never act without an approval (``pebbo.approvals.policy.secured``)."""
    return secured({"domain": device.get("domain", ""), "kind": device.get("device_class", "")})


def device_preview(intent: str, arguments: dict[str, Any], devices: list[dict[str, str]]) -> Preview:
    """What a Home Assistant intent would do, from its arguments and the devices of the home.

    Unknown devices and rooms are a problem, because Home Assistant would refuse them each time
    the routine runs. Locks, alarms and doors need the owner, also when they are only in the room.
    Then each of them is named with what happens to it, because switching a room off unlocks its
    door. Without a device list Pebbo cannot tell, which is a problem as well.
    """
    verbs = _DEVICE_INTENTS.get(intent)
    if verbs is None:
        return Preview()
    name, area = " ".join(_parts(arguments.get("name"))), " ".join(_parts(arguments.get("area")))
    domains = _parts(arguments.get("domain"))

    def listed(value: str, device: dict[str, str], key: str) -> bool:
        return not value or value.casefold() in [part.casefold() for part in _parts(device.get(key))]

    targets = [
        device
        for device in devices
        if listed(name, device, "names")
        and listed(area, device, "areas")
        and (not domains or device.get("domain") in domains)
        and (intent not in _ONLY or device.get("domain") in _ONLY[intent])
    ]
    if devices and not targets:
        missing = Phrase("Das Gerät «{name}»", "the device «{name}»").fill(name=name)
        where = Phrase("im Bereich «{area}»", "in the area «{area}»").fill(area=area)
        nowhere = Phrase("{what} finde ich {where} nicht.", "I can't find {what} {where}.")
        return Preview(
            problem=nowhere.fill(
                what=missing if name else Phrase("Ein passendes Gerät", "a matching device"),
                where=where if area else Phrase("im Haus", "in the house"),
            )
        )
    guarded = [device for device in targets if _guards_the_home(device)]
    verb = _verb(verbs, {device.get("domain", "") for device in targets})
    if name:
        what = f"{name} ({area})" if area else name
    else:
        kinds = [_GROUPS.get(domain) or _EVERY_OF_TYPE.fill(domain=domain) for domain in domains]
        what = joined(_AND, kinds or [Phrase("alles", "everything")])
        if area:
            what += Phrase(" im Bereich {area}", " in the area {area}").fill(area=area)
    rest = {key: value for key, value in arguments.items() if key not in ("name", "area", "domain")}
    details: list[str] = [f"{key}: {', '.join(_parts(value))}" for key, value in rest.items()]
    if guarded and not (name and len(targets) == 1):
        effects = [
            _DOING.fill(
                what=(_parts(device.get("names")) or [Phrase("ein Gerät", "a device")])[0],
                verb=_verb(verbs, {device.get("domain", "")}),
            )
            for device in guarded
        ]
        also = Phrase("auch ", "also ") if len(guarded) < len(targets) else ""
        details.append(also + joined(_AND, effects))
    text = _DOING.fill(what=what, verb=verb)
    if details:
        text += " (" + joined("; ", details) + ")"
    return Preview(text, "" if devices else NO_DEVICES, needs_owner=bool(guarded) or not devices)


def live_summary(server_name: str, raw: str, language: str = DEFAULT) -> str:
    """A compact summary of a live context result for Pebbo's context, at most ``LIVE_MAX_CHARS``."""
    text = _live_text(raw)
    # Devices are grouped by room. With "Stehlampe (Wohnzimmer)" the action agent copied the
    # room into the device name, which Home Assistant does not find.
    rooms: dict[str, list[str]] = {}
    for device in _devices(text):
        state = device.get("state", "")
        state = within(_STATES.get(state, state), language)
        if unit := device.get("unit_of_measurement"):
            state = f"{state} {unit}"
        extras = [f"{key} {device[key]}" for key in _ATTRIBUTES if device.get(key)]
        line = f"{device['names']}: {state}"
        rooms.setdefault(device.get("areas", ""), []).append(
            f"{line}, {', '.join(extras)}" if extras else line
        )
    lines = [f"- {line}" for line in rooms.pop("", [])]
    for room, devices in rooms.items():
        lines += [within(_AREA, language).format(room=room), *(f"  - {line}" for line in devices)]
    if not lines:
        lines = [line for line in (part.strip() for part in text.splitlines()) if line][1:]
    summary = within(_LIVE.fill(server=server_name), language)
    for line in lines:
        if len(summary) + len(line) + 1 > LIVE_MAX_CHARS - 4:
            return f"{summary}\n- …"
        summary = f"{summary}\n{line}"
    return summary if lines else ""


async def _look_up(host: str, port: int) -> list[Any]:
    """What the system finds for a name. Nobody can interrupt a resolver that does not answer, so its
    thread is one that neither a cancelled attempt nor the end of Pebbo waits for."""
    loop = asyncio.get_running_loop()
    found: asyncio.Future[list[Any]] = loop.create_future()

    def answer(infos: list[Any], error: Exception | None) -> None:
        if found.done():
            return
        if error is None:
            found.set_result(infos)
        else:
            found.set_exception(error)

    def ask() -> None:
        infos: list[Any] = []
        problem: Exception | None = None
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except Exception as error:
            problem = error
        with suppress(RuntimeError):  # Pebbo has ended meanwhile.
            loop.call_soon_threadsafe(answer, infos, problem)

    threading.Thread(target=copy_context().run, args=(ask,), name="look-up", daemon=True).start()
    return await found


async def check_address(server: McpServer) -> list[str]:
    """Refuse servers outside the home network unless the owner allowed a public host.

    Returns the addresses that were checked, none for an allowed public host.
    """
    try:
        parts = urlsplit(server.url)
    except ValueError:
        raise HostNotAllowed(UNCLEAR) from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise HostNotAllowed(BAD_URL)
    if not clear_address(server.url):
        # Also for an address stored earlier: nothing is looked up or asked for it.
        raise HostNotAllowed(UNCLEAR)
    if server.allow_public and parts.scheme == "https":
        return []
    try:
        infos = await _look_up(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
    except OSError as error:
        raise HostNotAllowed(NOT_FOUND) from error
    if not infos or any(not netguard.is_local_address(str(info[4][0])) for info in infos):
        raise HostNotAllowed(PUBLIC_CLEARTEXT if server.allow_public else NOT_LOCAL)
    # Over IPv4 first: a server at home that does not listen on IPv6 takes seconds to refuse it.
    return list(
        dict.fromkeys(_address(info[4]) for info in sorted(infos, key=lambda info: ":" in info[4][0]))
    )


def _address(found: Any) -> str:
    """The address of a lookup as text, with the network interface that one of IPv6 may need."""
    host = str(found[0])
    zone = found[3] if len(found) > 3 else 0
    return f"{host}%{zone}" if zone and "%" not in host else host


# How long an attempt at one address has before the next one begins beside it, in seconds.
_NEXT_ADDRESS_AFTER = 0.25


class _AtHome(httpcore2.AnyIOBackend):
    """Connects to the addresses that were checked. A second lookup could find another one.

    Only the connection is made here. The certificate still has to prove the name, and the request goes
    out once, on the connection that stood first. An allowed public host comes without addresses and is
    looked up as usual.
    """

    def __init__(self, host: str, addresses: list[str]) -> None:
        self._host = host
        self._addresses = addresses
        self._opened: list[httpcore2.AsyncNetworkStream] = []

    async def close(self) -> None:
        """Close what is still open: nobody else does for a connection that never got through TLS."""
        opened, self._opened = self._opened, []
        for stream in opened:
            with suppress(Exception):
                await stream.aclose()

    async def connect_tcp(
        self, host: str, port: int, timeout: float | None = None, *arguments: Any, **options: Any
    ) -> httpcore2.AsyncNetworkStream:
        if self._addresses and host != self._host:
            raise HostNotAllowed(NOT_LOCAL)

        async def attempt(number: int, address: str) -> httpcore2.AsyncNetworkStream:
            waited = number * _NEXT_ADDRESS_AFTER
            left = None if timeout is None else max(timeout - waited, _NEXT_ADDRESS_AFTER)
            return await super(_AtHome, self).connect_tcp(address, port, left, *arguments, **options)

        ahead = list(enumerate(self._addresses or [host]))
        attempts: set[asyncio.Task[httpcore2.AsyncNetworkStream]] = set()
        chosen: httpcore2.AsyncNetworkStream | None = None
        problem: BaseException = httpcore2.ConnectError("There is no address to connect to.")
        started: list[asyncio.Task[httpcore2.AsyncNetworkStream]] = []

        async def end_others(kept: httpcore2.AsyncNetworkStream | None) -> None:
            for task in started:
                task.cancel()
            for ended in await asyncio.gather(*started, return_exceptions=True):
                if isinstance(ended, httpcore2.AsyncNetworkStream) and ended is not kept:
                    await ended.aclose()

        try:
            while chosen is None and (ahead or attempts):
                if ahead:
                    started.append(asyncio.create_task(attempt(*ahead.pop(0))))
                    attempts.add(started[-1])
                wait = _NEXT_ADDRESS_AFTER if ahead else None
                done, attempts = await asyncio.wait(
                    attempts, timeout=wait, return_when=asyncio.FIRST_COMPLETED
                )
                for task in done:
                    error = task.exception()
                    if error is not None:
                        problem = error
                    elif chosen is None:
                        chosen = task.result()
            await end_others(chosen)
        except BaseException:
            # Nobody takes the chosen one over any more. This goes on if the caller is cancelled again.
            await asyncio.shield(asyncio.ensure_future(end_others(None)))
            raise
        if chosen is None:
            raise problem
        self._opened.append(chosen)
        return chosen


class _Transport(httpx2.AsyncHTTPTransport):
    """The usual transport without a proxy, bound to the checked addresses if there are any."""

    def __init__(self, server: McpServer, addresses: list[str], anchors: ssl.SSLContext) -> None:
        super().__init__(verify=anchors, trust_env=False)
        self._at_home = _AtHome(httpx2.URL(server.url).raw_host.decode("ascii"), addresses)
        self._pool = httpcore2.AsyncConnectionPool(
            ssl_context=anchors, max_connections=100, keepalive_expiry=5, network_backend=self._at_home
        )

    async def __aexit__(self, *ended: Any) -> None:
        try:
            await super().__aexit__(*ended)
        finally:
            await asyncio.shield(asyncio.ensure_future(self._at_home.close()))


def public_host(server: McpServer) -> str | None:
    """The host the network guard lets through for this server, if the owner allowed it."""
    if not (server.enabled and server.allow_public and clear_address(server.url)) or blocked(server):
        return None
    parts = urlsplit(server.url.strip())
    return parts.hostname.lower() if parts.hostname and parts.scheme == "https" else None


def home_name(server: McpServer) -> str | None:
    """The host the network guard lets be looked up for this server. That opens no address."""
    if not (server.enabled and clear_address(server.url)) or blocked(server) or public_host(server):
        return None
    return urlsplit(server.url.strip()).hostname


def allowed_host(server: McpServer) -> str | None:
    """The host the owner allowed a public address for, as stored with this server.

    Other than :func:`public_host` this does not say that anything is let through right now:
    it holds as well while the server is switched off or one Pebbo does not connect to, so a
    page can show what is stored and what stays for another path or port on this host. An
    address that can be read as more than one server names no host anything was allowed for.
    """
    if not (server.allow_public and clear_address(server.url)):
        return None
    return host_name(urlsplit(server.url.strip()).hostname or "") or None


def wanted_public_hosts(store: Store) -> set[str]:
    """Every public host the network guard lets through because the owner allowed it for a server."""
    return {
        host
        for server in store.mcp_servers()
        if (host := public_host(server)) and not beyond_assist(store, server)
    }


def wanted_home_names(store: Store) -> set[str]:
    """Every name the network guard lets be looked up for a server at home."""
    return {
        name
        for server in store.mcp_servers()
        if (name := home_name(server)) and not beyond_assist(store, server)
    }


# Asked before a tool call leaves in the session that is being opened, see ``McpTools.call``.
_MAY_SEND: ContextVar[Callable[[bool], bool] | None] = ContextVar("may_send", default=None)


# Whether the entry a session is opened for is still stored as it was read, see ``McpTools._open``.
_STILL_STORED: ContextVar[Callable[[], bool] | None] = ContextVar("still_stored", default=None)


@contextmanager
def only_while(stored: Callable[[], bool]) -> Iterator[None]:
    """Let sessions opened inside send only while ``stored`` says that their entry is unchanged."""
    before = _STILL_STORED.set(stored)
    try:
        yield
    finally:
        _STILL_STORED.reset(before)


class EntryChanged(Exception):
    """The owner changed or removed the entry while Pebbo connected. The next attempt reads it again."""


# The moments of a request right before its head and its content go out.
_BEFORE_SENDING = ("send_request_headers.started", "send_request_body.started")


def _may_call_a_tool(request: httpx2.Request) -> bool:
    """Whether a request carries a tool call, or may carry one because its content is not understood.

    Not for a request that follows a redirect. Its content is not loaded, but it takes over the
    extensions of the first one, so a tool call keeps its last check at the next address. Any other
    message must not get one: the client still sends some after a call was carried out, and stopping
    them would drop its result.
    """
    if request.method != "POST":
        return False
    try:
        return bool(json.loads(request.content).get("method") == "tools/call")
    except httpx2.RequestNotRead:
        return False
    except (ValueError, AttributeError):
        return True


def local_anchors() -> ssl.SSLContext:
    """What a server's certificate is checked with: OpenSSL and the authorities this computer trusts.

    The usual client would ask Windows or macOS to check the chain, and they may fetch missing
    certificates from the internet themselves, past the network guard. Here the certificates
    are only read, from the Windows certificate store or from OpenSSL's folder. Read again for
    every session, which takes a moment, so an authority the owner adds or removes counts at once.
    """
    if sys.platform in ("win32", "darwin"):
        return ssl.create_default_context()
    return httpx2.create_ssl_context(trust_env=False)  # On Linux OpenSSL as well, with the system's folders.


@asynccontextmanager
async def open_session(server: McpServer) -> AsyncIterator[Client]:
    """An MCP session with the server, after checking its address.

    The client hands a tool call over only once the server has answered its last message, and may
    have to connect again for it. So the last check sits below it: when the connection stands,
    right before the first byte of the call and once more before its content, also after a
    redirect. Stopping the next send cannot tell us what an earlier address did with the call.

    This is the one place credentials leave from, for every way that leads here. They never do
    over plain HTTP or as a part of the address: an entry that would is refused before its host
    is even looked up, and each request is looked at once more right before it goes. With
    credentials no redirect is followed, not even one to the same host. After a refusal nothing
    more is sent, also not the goodbye of the MCP client.
    """
    if blocked(server):
        raise HostNotAllowed(PART_BLOCKED if hidden_part(server.url) else CLEARTEXT)
    if server.locked:
        raise TokenLocked  # Never connect without the token the owner stored.
    may_send, still_stored = _MAY_SEND.get(), _STILL_STORED.get()
    # The MCP client turns most errors into a generic one, so remember here why nothing more is sent.
    refused: list[Exception] = []

    def check_entry() -> None:
        if still_stored is not None and not still_stored():
            refused.append(EntryChanged())
            raise refused[-1]

    check_entry()
    addresses = await check_address(server)
    headers = {"Authorization": f"Bearer {server.token}"} if server.token else {}
    credentials = has_credentials(server)

    async def note_refusal(response: httpx2.Response) -> None:
        # The MCP client ignores this for its goodbye: a server that only refuses to end a session has
        # answered everything else, and the next message finds out whether the token still counts.
        if response.status_code in (401, 403):
            refused.append(TokenRefused(response.status_code))
            raise refused[-1]
        elif credentials and 300 <= response.status_code < 400:
            refused.append(Redirected(response.status_code))
            raise refused[-1]  # The MCP client would follow it on the same host.

    async def before_any(event: str, _info: dict[str, Any]) -> None:
        # Finding the server and checking its certificate took a moment, in which the owner may have
        # changed the entry. This also holds after a call, for whatever the client sends then.
        if event.endswith(_BEFORE_SENDING):
            check_entry()

    async def before_a_call(event: str, _info: dict[str, Any]) -> None:
        if not event.endswith(_BEFORE_SENDING):
            return
        check_entry()
        body = event.endswith("send_request_body.started")
        if may_send is not None and not may_send(body):
            raise PermissionError("The call is no longer authorised.")

    async def watch(request: httpx2.Request) -> None:
        if refused:
            raise refused[0]
        if request.url.scheme != "https" and ("authorization" in request.headers or request.url.userinfo):
            raise HostNotAllowed(CLEARTEXT)
        # A request that follows a redirect brings the check of the first one.
        request.extensions.setdefault("trace", before_a_call if _may_call_a_tool(request) else before_any)

    # An entry over plain HTTP trusts no certificate: it does not turn into an HTTPS one on the way.
    anchors = (
        await asyncio.to_thread(local_anchors)
        if encrypted(server.url)
        else ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    )
    # trust_env=False: no proxy from the environment ever sees the token.
    http = httpx2.AsyncClient(
        transport=_Transport(server, addresses, anchors),
        headers=headers,
        timeout=httpx2.Timeout(LIST_TIMEOUT, read=CALL_TIMEOUT),
        trust_env=False,
        event_hooks={"request": [watch], "response": [note_refusal]},
    )
    try:
        async with (
            http,
            Client(
                streamable_http_client(server.url, http_client=http),
                mode="legacy",
                client_info=Implementation(name="pebbo", version=__version__),
                read_timeout_seconds=CALL_TIMEOUT,
                cache=None,
            ) as client,
        ):
            yield client
    except Exception as error:
        if refused:
            raise refused[0] from error
        raise


def _causes(error: BaseException) -> list[BaseException]:
    found: list[BaseException] = []
    todo = [error]
    while todo and len(found) < 50:
        current = todo.pop()
        found.append(current)
        if isinstance(current, BaseExceptionGroup):
            todo.extend(current.exceptions)
        todo.extend(cause for cause in (current.__cause__, current.__context__) if cause is not None)
    return found


def describe(error: BaseException) -> str:
    """A short German reason for the owner. Never contains the token."""
    for cause in _causes(error):
        if isinstance(cause, HostNotAllowed):
            return str(cause)
        if isinstance(cause, TokenLocked):
            return TOKEN_LOCKED
        if isinstance(cause, Redirected):
            return REDIRECTED
        if isinstance(cause, ssl.SSLCertVerificationError):
            return UNTRUSTED
        if isinstance(cause, TokenRefused) or (
            isinstance(cause, httpx2.HTTPStatusError) and cause.response.status_code in (401, 403)
        ):
            return TOKEN_REFUSED
    return UNREACHABLE


def not_reached(error: BaseException) -> bool:
    """Whether a server just did not answer, for example because it is off or still starting.

    Anything else needs the owner: a refused token, a certificate that proves nothing, a redirect
    or an address Pebbo does not connect to. Trying that again would not help and could hand the
    token or a command to the wrong server.
    """
    return describe(error) in (UNREACHABLE, NOT_FOUND)


def changed_meanwhile(error: BaseException) -> bool:
    """Whether nothing more was sent because the entry changed, see :func:`only_while`."""
    return any(isinstance(cause, EntryChanged) for cause in _causes(error))


def answered(error: BaseException) -> bool:
    """Whether a server turned down one request, which shows that it is there.

    A refused token is no such answer, also if the server explains it in the same form.
    """
    return not_reached(error) and any(
        isinstance(cause, MCPError) and cause.code in (INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS)
        for cause in _causes(error)
    )


class McpTools:
    """Keeps the tools of all configured MCP servers in the registry."""

    def __init__(
        self,
        store: Store,
        registry: ToolRegistry,
        session: Callable[[McpServer], Any] = open_session,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store = store
        self._registry = registry
        self._session = session
        self._sleep = sleep
        # Between start() and stop(): the first connections, and one task per server that is tried again.
        self._running = False
        self._tasks: set[asyncio.Task[None]] = set()
        self._retries: dict[int, asyncio.Task[None]] = {}
        # What was known of a server when a call got no answer. Its tools stay, and so does this.
        self._before: dict[int, ServerStatus] = {}
        self._status: dict[int, ServerStatus] = {}
        self._attempted: dict[int, float] = {}
        self._refreshing_all = 0
        self._guard_lock = threading.Lock()
        # A contended lock belongs to its event loop. Keep it only while a refresh holds or awaits it.
        self._refresh_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()
        self._sources: dict[int, str] = {}
        self._live: dict[int, _Live] = {}
        # The servers that offer an intent for devices, whether or not they list any.
        self._switching: set[int] = set()
        # Each registered tool with its server, intent and exact original name.
        self._names: dict[str, tuple[int, str, str]] = {}
        self._public_hosts: set[str] = set()

    def status(self, server_id: int) -> ServerStatus:
        return self._status.get(server_id, ServerStatus("error", "Noch nicht verbunden."))

    def start(self) -> None:
        """Connect to every server in the background, and again to those that cannot be reached."""
        self._running = True
        self._background(self.refresh())

    def stop(self) -> None:
        """End every attempt, also one that is under way, and begin no other. Waits for none of them."""
        self._running = False
        for task in self._tasks:
            task.cancel()
        self._retries.clear()

    def _background(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _stop_retrying(self, server_id: int) -> None:
        task = self._retries.pop(server_id, None)
        if task is not None:
            task.cancel()

    def _comes_back(self, server_id: int) -> bool:
        """Whether Pebbo connects again by itself: to a server that is away and has to prove who it is."""
        server = self._store.mcp_server(server_id)
        if server is None or not server.enabled or self._registry.stopping:
            return False
        return self.status(server_id).away and encrypted(server.url)

    def _retry_later(self, server_id: int) -> None:
        task = self._retries.get(server_id)
        if self._running and (task is None or task.done()) and self._comes_back(server_id):
            self._retries[server_id] = self._background(self._retry(server_id))

    async def _retry(self, server_id: int) -> None:
        """Try a server again, soon at first and then less often, until it answers or refuses.

        Only the connection is tried. What someone asked for in the meantime was answered then
        and is not kept anywhere. The entry is read again for each attempt.
        """
        delay = RETRY_SECONDS
        while True:
            await self._sleep(delay)
            delay = min(delay * 2, RETRY_MOST_SECONDS)
            lock = self._refresh_locks.setdefault(server_id, asyncio.Lock())
            async with lock:
                if not self._comes_back(server_id):
                    return
                await self._refresh_server(server_id, again=True)
                self._bind_previous()
                if not self._comes_back(server_id):
                    return

    async def refresh(self) -> None:
        """Reconnect to every configured server, for example at startup. Never raises."""
        known = {server.id for server in self._store.mcp_servers()}
        for server_id in set(self._sources) - known:
            self.forget(server_id)
        self._attempted.clear()
        self._refreshing_all += 1
        try:
            for server_id in sorted(known):
                await self.refresh_server(server_id)
        finally:
            self._refreshing_all -= 1
        self._bind_previous()

    def _bind_previous(self) -> None:
        """Never treat a server still waiting for its turn as an unreachable one."""
        if self._refreshing_all or not self._names:
            return
        book = approval_book(self._store)
        definitions = {}
        try:
            for name in {rule.tool for rule in book.rules() if rule.tool}:
                tool, info = self._registry.get(name), self.describe(name)
                if tool and info:
                    previous = replace(info, config=info.previous_config)
                    definitions[name] = (definition(tool, previous), definition(tool, info))
            book.bind_previous_tools(self._attempted, set(self._names), definitions)
        except sqlite3.Error as error:
            # Another command holds the database. Until the next listing older steps stay blocked.
            logger.warning("Older routines were not matched to their tools: {}", type(error).__name__)

    def forget(self, server_id: int) -> None:
        """Remove a server's tools, for example after the owner deleted it."""
        self._stop_retrying(server_id)
        self._drop(server_id)
        self._attempted.pop(server_id, None)
        self._status.pop(server_id, None)
        self.refresh_guard()

    async def refresh_server(self, server_id: int) -> ServerStatus:
        """List the server's tools again and register them. Never raises."""
        # Withdrawal must take effect even if a previous listing has not come back yet.
        self.refresh_guard()
        self._stop_retrying(server_id)
        lock = self._refresh_locks.setdefault(server_id, asyncio.Lock())
        async with lock:
            self._attempted.pop(server_id, None)
            status = await self._refresh_server(server_id)
            self._bind_previous()
            self._stop_retrying(server_id)  # One that began while this waited for its turn.
            self._retry_later(server_id)
            return status

    async def _refresh_server(self, server_id: int, *, again: bool = False) -> ServerStatus:
        """``again`` is an attempt nobody asked for: the tools stay until there are newer ones."""
        if self._registry.stopping:
            return self.status(server_id)  # Pebbo ends. No connection begins any more.
        if not again:
            self._drop(server_id)
        self.refresh_guard()
        server = self._store.mcp_server(server_id)
        if server is None:
            self._status.pop(server_id, None)
            return ServerStatus("disabled", DISABLED)
        if not server.enabled:
            status = ServerStatus("disabled", DISABLED, checked_at=time.time())
            self._status[server_id] = status
            return status
        try:
            async with asyncio.timeout(LIST_TIMEOUT):
                async with self._open(server) as client:
                    tools = await self._list(client)
            self._drop(server_id)
            status = self._register(server, tools)
        except Exception as error:
            missed, known = self.status(server_id).away, self._before.get(server_id)
            status = self._failed(server, error)
            if status.away and again and known is not None:
                status = replace(status, tools=known.tools, live_context=known.live_context)
            else:
                self._drop(server_id)
                self._tell_away(server, status)
            if not (missed and status.away):  # Once, and not for every attempt.
                logger.warning("MCP server {} is not available: {}", server.id, type(error).__name__)
        else:
            logger.info("MCP server {} offers {} tools", server.id, len(status.tools))
        # Cancellation never reaches here. A failed attempt, unlike a pending one, counts.
        self._attempted[server_id] = server.created_at
        self._status[server_id] = status
        return status

    @staticmethod
    def _failed(server: McpServer, error: Exception) -> ServerStatus:
        gone, message = not_reached(error), describe(error)
        if gone and not encrypted(server.url):
            message = f"{message} {BY_HAND}"
        return ServerStatus("error", message, checked_at=time.time(), away=gone)

    def _tell_away(self, server: McpServer, status: ServerStatus) -> None:
        """While a server is away and none of its tools are known, let answers say so."""
        if not status.away:
            return
        self._sources[server.id] = source_of(server)

        async def run(_context: ToolContext) -> str:
            return self._says_away(server.id)

        self._registry.add_context(ContextSource(source_of(server), run, permission=server.permission))

    def _note_answer(self, server_id: int) -> None:
        """A call was answered, so a server that was away is back."""
        known = self._before.pop(server_id, None)
        if known is not None:
            self._stop_retrying(server_id)
            self._status[server_id] = replace(known, checked_at=time.time())
            logger.info("MCP server {} answers again", server_id)

    def _note_failure(self, server: McpServer, error: Exception) -> None:
        """Show at once what a failed call says about the connection.

        A server that refused the call for good loses its tools, so nothing more is sent to it
        until the owner changes the entry or connects again. One that did not answer keeps
        them: a single timeout says little, each command finds out for itself, and over HTTPS
        the next attempt in the background soon tells which it was.
        """
        if server.id not in self._sources or self._store.mcp_server(server.id) != server:
            return  # Being listed again, or changed or removed since the call began.
        if answered(error):
            return
        known, status = self.status(server.id), self._failed(server, error)
        if status.away:
            if known.state == "connected":
                self._before[server.id] = known
                logger.warning("MCP server {} does not answer: {}", server.id, type(error).__name__)
            status = replace(status, tools=known.tools, live_context=known.live_context)
        else:
            self._stop_retrying(server.id)
            self._drop(server.id)
            logger.warning("MCP server {} is no longer connected: {}", server.id, type(error).__name__)
        self._status[server.id] = status
        self._retry_later(server.id)

    @asynccontextmanager
    async def _open(self, server: McpServer) -> AsyncIterator[Client]:
        """A session with the server, unless its address is one Pebbo does not connect to."""
        if self._registry.stopping:
            raise ConnectionError("Pebbo ends. No connection begins any more.")
        if hidden_part(server.url):
            raise HostNotAllowed(PART_BLOCKED)  # First, because the old key has to be deleted too.
        if beyond_assist(self._store, server):
            raise HostNotAllowed(EVERY_ENTITY)
        if not clear_address(server.url):
            raise HostNotAllowed(UNCLEAR)
        with only_while(lambda: self._store.mcp_server(server.id) == server):
            async with self._session(server) as client:
                yield client

    @staticmethod
    async def _list(client: Client, *, needed: set[str] | None = None) -> list[McpTool]:
        tools: list[McpTool] = []
        cursor: str | None = None
        for _page in range(20):
            page = await client.list_tools(cursor=cursor)
            tools += page.tools
            cursor = page.next_cursor
            if not cursor or (needed and needed.issubset(tool.name for tool in tools)):
                break
        return tools

    def _register(self, server: McpServer, tools: list[McpTool]) -> ServerStatus:
        source = source_of(server)
        self._sources[server.id] = source
        names: list[str] = []
        live: str | None = None
        offered: dict[str, tuple[McpTool, str] | None] = {}
        for tool in tools:
            # Home Assistant prefixes tools with their set, for example "homeassistant__GetLiveContext".
            key = tool.name.rsplit("__", 1)[-1].lower()
            if key == LIVE_CONTEXT_TOOL:
                live = tool.name
                continue
            if key in SKIPPED_TOOLS:
                continue
            if key in _DEVICE_INTENTS:
                self._switching.add(server.id)
            name = tool_name(server.name, tool.name)
            # Neither tool in an ambiguous listing should win by coming first.
            offered[name] = None if name in offered else (tool, key)

        # Bind a routine to the exact remote operation, not just its shortened label.
        # Editing the entry does not replace it. Approval requests also check the full config.
        bindings = {
            name: hashlib.sha256(
                json.dumps([server.id, server.created_at, candidate[0].name]).encode()
            ).hexdigest()
            for name, candidate in offered.items()
            if candidate is not None and self._registry.get(name) is None
        }
        owned = self._store.claim_tool_names(server, bindings, set(offered))
        for name, candidate in offered.items():
            if candidate is None or name not in bindings or name not in owned:
                continue
            tool, key = candidate
            description = " ".join((tool.description or tool.title or tool.name).split())[:MAX_DESCRIPTION]
            only_reads = tool.annotations is not None and tool.annotations.read_only_hint is True
            registered = self._registry.register_new(
                Tool(
                    name=name,
                    description=f"{server.name}: {description}",
                    parameters=parameters(tool.input_schema),
                    run=self._runner(server.id, tool.name, acts=not only_reads),
                    permission=server.permission,
                    source=source,
                    binding=bindings[name],
                    consent=not only_reads,
                    preview=self._previewer(server.id, key),
                )
            )
            if registered:
                names.append(name)
                self._names[name] = (server.id, key, tool.name)
        if live is not None:
            self._live[server.id] = _Live(live)
            self._registry.add_context(
                ContextSource(source, self._context_runner(server.id), permission=server.permission)
            )
        warning = AMBIGUOUS_NAMES if len(names) < len(offered) else ""
        return ServerStatus("connected", warning, names, live is not None, time.time())

    def _drop(self, server_id: int) -> None:
        source = self._sources.pop(server_id, None)
        if source is not None:
            self._registry.unregister_source(source)
        self._live.pop(server_id, None)
        self._before.pop(server_id, None)
        self._switching.discard(server_id)
        self._names = {name: known for name, known in self._names.items() if known[0] != server_id}

    def refresh_guard(self) -> None:
        """Let exactly the hosts the owner entered through the network guard, public ones if allowed."""
        with self._guard_lock:
            wanted = wanted_public_hosts(self._store)
            added = wanted - self._public_hosts
            self._store.public_hosts.update("integrations", wanted)
            self._store.home_names.update("integrations", wanted_home_names(self._store))
            if added:
                logger.info("Network guard allows the public integration hosts {}", sorted(added))
            self._public_hosts = wanted

    def public_hosts(self) -> set[str]:
        return set(self._public_hosts)

    async def call(
        self,
        server_id: int,
        name: str,
        arguments: dict[str, Any],
        withdrawn: Callable[[], ToolResult | None] | None = None,
        judge_by: Callable[[list[dict[str, str]] | None], ToolResult | None] | None = None,
        sending: Callable[[], None] | None = None,
    ) -> CallToolResult | ToolResult:
        """Call a tool on a server. Raises if the server is gone or does not answer.

        Connecting takes a moment. ``withdrawn`` is asked after that and once more right before the
        call is sent (see :func:`open_session`). If it returns a result, the server gets no call and
        that is the result. With ``judge_by`` the devices are read first in the same session and
        handed to it, so ``withdrawn`` can judge the call by them, or by ``None`` if that failed. A
        result it returns stops the call as well. The call then has the whole ``CALL_TIMEOUT`` for
        itself. ``sending`` is told when the first part of the call itself goes out: from then on
        nobody can say that nothing happened.
        """
        stopped: ToolResult | None = None
        sent = False

        def may_send(body: bool = False) -> bool:
            nonlocal stopped, sent
            stopped = withdrawn() if withdrawn is not None else None
            # Headers alone cannot trigger the action. Once its body starts, even a write
            # failure cannot prove the home did nothing. A device lookup is not the action.
            if stopped is None and body and not reading:
                sent = True
                if sending is not None:
                    sending()
            return stopped is None

        server = self._store.mcp_server(server_id)
        if server is None or not server.enabled:
            raise LookupError("The integration is no longer enabled.")
        reading = False
        # The session's own tasks send the call. They see what was set before it was opened.
        opened = _MAY_SEND.set(may_send)
        try:
            async with asyncio.timeout(CALL_TIMEOUT) as limit, self._open(server) as client:
                if judge_by is not None:
                    reading = True
                    devices = await self._read_devices(server_id, client, name)
                    reading = False
                    stopped = judge_by(devices)
                else:
                    # Else the client lists the tools after the call, to check its result. If the entry
                    # changed by then, that request is stopped and the result is lost.
                    self._must_offer(await self._list(client, needed={name}), name)
                # A slow list must not cut off the action, which may then have arrived all the same.
                limit.reschedule(asyncio.get_running_loop().time() + CALL_TIMEOUT)
                if stopped is None and may_send():
                    result: CallToolResult = await client.call_tool(name, arguments)
                    self._note_answer(server_id)
                    return result
        except Exception as error:
            if stopped is None and changed_meanwhile(error) and may_send():
                # The last check knows no better reason: only the token is another one. An address
                # that sent the action on had it already, so then nobody knows what it did.
                stopped = (
                    ToolResult(FAILED, ok=False, outcome="effect unknown")
                    if sent
                    else ToolResult(TOOL_CHANGED, ok=False, outcome="changed")
                )
            if stopped is None:
                self._note_failure(server, error)
            if judge_by is not None and reading and stopped is None and not_reached(error):
                # The devices could not be read, so the call itself was not sent. The last check says why.
                stopped = judge_by(None)
                if stopped is None:
                    may_send()
            if stopped is None:
                raise
        finally:
            _MAY_SEND.reset(opened)
        assert stopped is not None  # noqa: S101 - otherwise the call was made or raised
        return stopped

    @staticmethod
    def _must_offer(tools: list[McpTool], name: str) -> None:
        """Refuse a call of a tool that the server does not list any more, as the server would."""
        if all(tool.name != name for tool in tools):
            raise MCPError(INVALID_PARAMS, "The server does not offer this tool any more.")

    async def _read_devices(self, server_id: int, client: Client, action: str) -> list[dict[str, str]] | None:
        """The devices as the server lists them now, or ``None`` if it does not."""
        live = self._live.get(server_id)
        # Even a failed or changed reading supersedes a cached list for the next call.
        if live is not None:
            live.fetched_at = -LIVE_SECONDS
        # The SDK otherwise lists tools while validating the first successful result,
        # between GetLiveContext and the action. Load both schemas before that last reading.
        needed = {live.tool, action} if live is not None else {action}
        tools = await self._list(client, needed=needed)
        self._must_offer(tools, action)
        if live is None or not needed.issubset(tool.name for tool in tools):
            return None
        result: CallToolResult = await client.call_tool(live.tool, {})
        return None if result.is_error else readable_devices(_text(result))

    def _runner(
        self, server_id: int, name: str, *, acts: bool = True
    ) -> Callable[[ToolContext, dict[str, Any]], Awaitable[ToolResult]]:
        async def run(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
            dispatched = False

            def sending() -> None:
                nonlocal dispatched
                dispatched = True

            # Only that a call starts. What it is given is the person's, also when the owner asked
            # for details: it can be a code, a name or what someone said.
            logger.debug("MCP server {} tool {} is called", server_id, name)
            try:
                # Set by the registry, and by the approvals for a call that was approved.
                withdrawn = context.still_stands or (context.interrupted if acts else None)
                result = await self.call(
                    server_id, name, arguments, withdrawn, context.check_devices, sending
                )
            except Exception as error:
                # No traceback: it could carry the arguments or the request headers.
                logger.warning("MCP tool {} on server {} failed: {}", name, server_id, type(error).__name__)
                if context.origin.startswith("approval:"):
                    return ToolResult(FAILED, ok=False, outcome="unknown" if dispatched else "not_sent")
                if not not_reached(error):
                    server = self._store.mcp_server(server_id)
                    lost = LOST.get(context.language, LOST["de"])
                    say = lost.format(name=server.name) if server is not None else FAILED
                    return ToolResult(say, ok=False, outcome="failed")
                if context.check_devices is not None and not dispatched:
                    # Even the connection failed. Apply the same policy as for a missing list.
                    stopped = context.check_devices(None)
                    if stopped is not None:
                        return stopped
                server = self._store.mcp_server(server_id)
                if not dispatched and server is not None and self.status(server_id).away:
                    say = away(server.name, context.language, nothing_done=True)
                    return ToolResult(say, ok=False, outcome="failed")
                return ToolResult(FAILED, ok=False, outcome="failed")
            if isinstance(result, ToolResult):
                if dispatched:
                    # A redirect was stopped, but the first address already had the action. Outside an
                    # approval "unknown" means that there is no such tool, so that nothing was done.
                    approved = context.origin.startswith("approval:")
                    return ToolResult(FAILED, ok=False, outcome="unknown" if approved else "effect unknown")
                return result
            live = self._live.get(server_id)
            if live is not None:
                live.fetched_at = -LIVE_SECONDS  # The devices just changed.
            answer = spoken_result(result)
            if not answer.ok and context.origin.startswith("approval:"):
                answer.outcome = "rejected"
            return answer

        return run

    def _previewer(self, server_id: int, intent: str) -> Callable[[dict[str, Any]], Preview]:
        def preview(arguments: dict[str, Any]) -> Preview:
            live = self._live.get(server_id)
            # Only a server with device states speaks Home Assistant's intents.
            return device_preview(intent, arguments, live.devices) if live is not None else Preview()

        return preview

    def _context_runner(self, server_id: int) -> Callable[[ToolContext], Awaitable[str]]:
        async def run(_context: ToolContext) -> str:
            return await self.live_context(server_id)

        return run

    async def live_context(self, server_id: int) -> str:
        """The device summary of a server, refreshed at most every ``LIVE_SECONDS``. Never raises."""
        live = self._live.get(server_id)
        if live is None:
            return ""
        if time.monotonic() - live.fetched_at < LIVE_SECONDS:
            return live.text or self._says_away(server_id)
        if live.task is None or live.task.done():
            live.task = asyncio.create_task(self._fetch_live(server_id, live))
        await asyncio.wait({live.task}, timeout=LIVE_WAIT_SECONDS)
        return live.text or self._says_away(server_id)

    def _says_away(self, server_id: int) -> str:
        """What the model hears instead of the devices while their server is away, otherwise nothing."""
        server = self._store.mcp_server(server_id)
        if server is None or not self.status(server_id).away:
            return ""
        language = self._store.language
        return f"{away(server.name, language)} {within(AWAY_RULE, language)}"

    def cached_overview(self, tool: str) -> list[dict[str, str]] | None:
        """For routine notices only. Share a background refresh with the live context."""
        known = self._names.get(tool)
        if known is None:
            return None
        server_id = known[0]
        live = self._live.get(server_id)
        if live is None:
            return None
        devices = live.overview if live.overview is not None else live.devices or None
        if time.monotonic() - live.fetched_at >= LIVE_SECONDS and (live.task is None or live.task.done()):
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return devices
            live.task = loop.create_task(self._fetch_live(server_id, live))
        return devices

    async def _fetch_live(self, server_id: int, live: _Live) -> None:
        server = self._store.mcp_server(server_id)
        text, devices, overview = "", live.devices, None
        try:
            if server is not None:
                result = await self.call(server_id, live.tool, {})
                raw = "" if isinstance(result, ToolResult) or result.is_error else _text(result)
                text = live_summary(server.name, raw, self._store.language) if raw else ""
                devices = live_devices(raw) or devices
                # Only a reading that worked counts as an overview, also when it lists no device.
                overview = readable_devices(raw)
        except Exception as error:
            if not self.status(server_id).away:  # That it is away was logged when it happened.
                logger.warning(
                    "Device states of MCP server {} unavailable: {}", server_id, type(error).__name__
                )
        live.text, live.devices, live.overview, live.fetched_at = text, devices, overview, time.monotonic()

    def describe(self, tool: str) -> ToolInfo | None:
        """What Pebbo knows about one of the registered tools, for ``pebbo.approvals``."""
        known = self._names.get(tool)
        server = self._store.mcp_server(known[0]) if known is not None else None
        if known is None or server is None or not server.enabled:
            return None
        # The settings a call runs with. The token is left out: it must not end up in a fingerprint.
        config = json.dumps(
            [
                server.id,
                server.created_at,
                server.name,
                server.url,
                server.permission,
                server.allow_public,
                known[2],
            ]
        )
        # Offering Home Assistant's tool names and a device list does not make a server one. Its
        # tools are judged by them only if the owner said that this is the home's Home Assistant.
        home = is_home(self._store, server)
        previous = json.dumps([server.id, server.name, server.url, server.permission, server.allow_public])
        live = self._live.get(server.id) if home and not every_entity(server.url) else None
        cached = live.overview if live and time.monotonic() - live.fetched_at < LIVE_SECONDS else None
        return ToolInfo(
            intent=known[1],
            config=config,
            judged=live is not None,
            home=home,
            reads_before_send=True,
            cached=cached,
            previous_config=previous,
            away=server.name if self.status(server.id).away else "",
        )

    async def overview(self, source: str, *, fresh: bool = False) -> list[dict[str, str]] | None:
        """The devices of a tool source, or ``None`` without a current overview. Never raises.

        A reading is good for ``LIVE_SECONDS`` and is dropped after every device action. With
        ``fresh`` the devices are read again now: right before an approved call runs, and after
        Pebbo had waited for someone's words.
        """
        server_id = next((key for key, value in self._sources.items() if value == source), None)
        live = self._live.get(server_id) if server_id is not None else None
        server = self._store.mcp_server(server_id) if server_id is not None else None
        if server_id is None or live is None or server is None or not is_home(self._store, server):
            return None
        if every_entity(server.url):
            return None  # No reading of an earlier address counts for a call.
        if fresh and live.task is not None and not live.task.done():
            await asyncio.wait({live.task}, timeout=CALL_TIMEOUT + 1)
        if fresh or time.monotonic() - live.fetched_at >= LIVE_SECONDS:
            if live.task is None or live.task.done():
                live.task = asyncio.create_task(self._fetch_live(server_id, live))
            await asyncio.wait({live.task}, timeout=CALL_TIMEOUT + 1)
            if not live.task.done():
                return None
        return live.overview if time.monotonic() - live.fetched_at < LIVE_SECONDS else None

    async def everything_at_home(self) -> list[str] | None:
        """The names of all integrations, devices and rooms, whoever may see them. Never raises.

        Not for a model, but to check that a question names none of them (``pebbo.providers``). ``None``
        if a list is missing or not current: an integration that is switched on is not connected, it
        switches devices without listing any, or no readable list of them came within the last
        ``LIVE_SECONDS``.
        """
        servers = [server for server in self._store.mcp_servers() if server.enabled]
        found = await asyncio.gather(*(self._everything_on(server) for server in servers))
        lists = [names for names in found if names is not None]
        return [name for names in lists for name in names] if len(lists) == len(servers) else None

    async def _everything_on(self, server: McpServer) -> list[str] | None:
        live = self._live.get(server.id)
        if self.status(server.id).state != "connected":
            return None
        if live is None:
            # An integration without devices, such as a list of recipes. The home itself has some, and so
            # has whatever switches them.
            has_some = is_home(self._store, server) or server.id in self._switching
            return None if has_some else [server.name]
        if live.task is not None and not live.task.done():
            await asyncio.wait({live.task}, timeout=CALL_TIMEOUT + 1)
        if time.monotonic() - live.fetched_at >= LIVE_SECONDS:
            if live.task is None or live.task.done():
                live.task = asyncio.create_task(self._fetch_live(server.id, live))
            await asyncio.wait({live.task}, timeout=CALL_TIMEOUT + 1)
        devices = live.overview
        if devices is None or time.monotonic() - live.fetched_at >= LIVE_SECONDS:
            return None
        return [server.name, *(device.get(key, "") for device in devices for key in ("names", "areas"))]
