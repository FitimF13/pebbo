"""Preparing the managed Home Assistant for Pebbo over its own local API.

Everything here talks to Home Assistant on this computer's loopback address, the way its own
web page does: create the first account, fetch an access token for Pebbo and switch on the MCP
server. No request uses a proxy or follows a redirect: whatever answers on the port, a token
or password is only ever sent to that loopback address. None of them is ever logged.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import socket
import struct
import urllib.parse
from typing import Any

from pebbo import local_http
from pebbo.homestack.layout import LOOPBACK

_WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_MAX_MESSAGE = 1 << 20
# Ten years. The owner can revoke the token in Home Assistant at any time.
TOKEN_LIFESPAN_DAYS = 3650


class HomeAssistantError(Exception):
    """Home Assistant did not do what was asked. The message is safe to show."""


class _WebSocket:
    """Just enough of RFC 6455 to send Home Assistant a few commands."""

    def __init__(self, port: int, path: str, timeout: float) -> None:
        self._socket = socket.create_connection((LOOPBACK, port), timeout)
        self._reader = self._socket.makefile("rb")
        key = base64.b64encode(os.urandom(16)).decode()
        self._socket.sendall(
            f"GET {path} HTTP/1.1\r\nHost: {LOOPBACK}:{port}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode()
        )
        status = self._reader.readline()
        headers: dict[str, str] = {}
        while (line := self._reader.readline().strip()) and len(headers) < 100:
            name, _, value = line.decode("latin-1").partition(":")
            headers[name.strip().lower()] = value.strip()
        digest = hashlib.sha1((key + _WEBSOCKET_GUID).encode(), usedforsecurity=False).digest()
        accepted = headers.get("sec-websocket-accept") == base64.b64encode(digest).decode()
        if b" 101 " not in status or not accepted:
            self.close()
            raise HomeAssistantError("Home Assistant refused the connection for commands.")

    def close(self) -> None:
        self._reader.close()
        self._socket.close()

    def _frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        size = len(payload)
        if size < 126:
            header = struct.pack("!BB", 0x80 | opcode, 0x80 | size)
        elif size < 1 << 16:
            header = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, size)
        else:
            header = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, size)
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        self._socket.sendall(header + mask + masked)

    def _exactly(self, count: int) -> bytes:
        data = self._reader.read(count)
        if len(data) != count:
            raise HomeAssistantError("Home Assistant closed the connection for commands.")
        return data

    def send(self, message: dict[str, Any]) -> None:
        self._frame(0x1, json.dumps(message).encode())

    def receive(self) -> dict[str, Any]:
        """The next message, answering pings on the way."""
        text = b""
        while True:
            first, second = self._exactly(2)
            size = second & 0x7F
            if size == 126:
                (size,) = struct.unpack("!H", self._exactly(2))
            elif size == 127:
                (size,) = struct.unpack("!Q", self._exactly(8))
            if size + len(text) > _MAX_MESSAGE:
                raise HomeAssistantError("Home Assistant sent an oversized message.")
            payload = self._exactly(size)
            if second & 0x80:
                mask, payload = payload[:4], payload[4:]  # A server must not mask, but be exact.
                payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
            opcode = first & 0x0F
            if opcode == 0x9:
                self._frame(0xA, payload)
            elif opcode == 0x8:
                raise HomeAssistantError("Home Assistant closed the connection for commands.")
            elif opcode in (0x0, 0x1):
                text += payload
                if first & 0x80:
                    break
        loaded = json.loads(text)
        if not isinstance(loaded, dict):
            raise HomeAssistantError("Home Assistant sent an unexpected message.")
        return loaded


def responds(port: int, path: str, timeout: float = 5.0) -> bool:
    """Whether a service on this computer's loopback address answers a page with 200.

    A redirect is not followed and counts as no answer.
    """
    try:
        status, _ = local_http.request(f"http://{LOOPBACK}:{port}{path}", timeout=timeout, limit=_MAX_MESSAGE)
    except (OSError, ValueError):
        return False
    return status == 200


class Client:
    """Home Assistant's local API on one loopback port."""

    def __init__(self, port: int, timeout: float = 20.0) -> None:
        self.port = port
        self.url = f"http://{LOOPBACK}:{port}"
        self._timeout = timeout

    @property
    def _client_id(self) -> str:
        return self.url + "/"

    def _call(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        form: dict[str, str] | None = None,
        token: str | None = None,
    ) -> tuple[int, Any]:
        """Send one request. Returns the status and the decoded JSON, if there is any.

        The address is always ``http://127.0.0.1:<port>``. No proxy is used, and a redirect is
        an answer like any other: it is never followed, so nothing sent here, a token least of
        all, can reach another target.
        """
        if (method == "GET") != (body is None and form is None):
            raise ValueError("A GET has no body, and a POST needs one.")
        headers = {"Accept": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        try:
            if form is not None:
                status, raw = self._post_form(path, form, headers)
            else:
                status, raw = local_http.request(
                    self.url + path, body, timeout=self._timeout, limit=_MAX_MESSAGE, headers=headers
                )
        except (OSError, ValueError, http.client.HTTPException):
            raise HomeAssistantError("Home Assistant does not answer on this computer.") from None
        try:
            return status, json.loads(raw) if raw else None
        except ValueError:
            return status, None

    def _post_form(self, path: str, form: dict[str, str], headers: dict[str, str]) -> tuple[int, bytes]:
        """POST a form, which Home Assistant's token endpoint insists on.

        ``pebbo.local_http`` sends JSON only. This follows the same rules with a plain
        connection to the loopback address: no proxy, and no redirect is followed.
        """
        connection = http.client.HTTPConnection(LOOPBACK, self.port, timeout=self._timeout)
        try:
            sent = {**headers, "Content-Type": "application/x-www-form-urlencoded"}
            connection.request("POST", path, urllib.parse.urlencode(form).encode(), sent)
            response = connection.getresponse()
            return response.status, response.read(_MAX_MESSAGE)
        finally:
            connection.close()

    def ready(self) -> bool:
        """Whether the web page is served, which needs no sign-in."""
        return responds(self.port, "/manifest.json", self._timeout)

    def onboarding(self) -> dict[str, bool] | None:
        """Which first-run steps are done, or ``None`` once all of them are."""
        status, steps = self._call("GET", "/api/onboarding")
        if status in (401, 404):
            return None
        if status != 200 or not isinstance(steps, list):
            raise HomeAssistantError("Home Assistant did not report its first-run state.")
        done = {str(step.get("step")): bool(step.get("done")) for step in steps if isinstance(step, dict)}
        return None if all(done.values()) else done

    def create_owner(self, name: str, username: str, password: str, language: str) -> str:
        """Create the first account. Returns a code to exchange for tokens."""
        account = {"name": name, "username": username, "password": password, "language": language}
        status, answer = self._call(
            "POST", "/api/onboarding/users", body={**account, "client_id": self._client_id}
        )
        if status != 200 or not isinstance(answer, dict) or not answer.get("auth_code"):
            raise HomeAssistantError("Home Assistant did not create the owner account.")
        return str(answer["auth_code"])

    def sign_in(self, username: str, password: str) -> str | None:
        """Sign in with a password. Returns a code, or ``None`` if the password is not accepted."""
        start = {
            "client_id": self._client_id,
            "handler": ["homeassistant", None],
            "redirect_uri": self._client_id,
        }
        status, flow = self._call("POST", "/auth/login_flow", body=start)
        if status != 200 or not isinstance(flow, dict) or not flow.get("flow_id"):
            raise HomeAssistantError("Home Assistant did not offer a sign-in.")
        credentials = {"client_id": self._client_id, "username": username, "password": password}
        _, result = self._call("POST", f"/auth/login_flow/{flow['flow_id']}", body=credentials)
        if isinstance(result, dict) and result.get("type") == "create_entry" and result.get("result"):
            return str(result["result"])
        return None

    def tokens(self, code: str) -> tuple[str, str]:
        """Exchange a code for a short-lived access token and its refresh token."""
        form = {"grant_type": "authorization_code", "code": code, "client_id": self._client_id}
        status, answer = self._call("POST", "/auth/token", form=form)
        if status != 200 or not isinstance(answer, dict):
            raise HomeAssistantError("Home Assistant did not accept the sign-in.")
        access, refresh = answer.get("access_token"), answer.get("refresh_token")
        if not access or not refresh:
            raise HomeAssistantError("Home Assistant did not accept the sign-in.")
        return str(access), str(refresh)

    def revoke(self, refresh_token: str) -> None:
        """End the short session used during setup."""
        self._call("POST", "/auth/revoke", form={"token": refresh_token})

    def finish_onboarding(self, access_token: str) -> None:
        """Complete the last first-run step, so the owner lands on the sign-in page."""
        body = {"client_id": self._client_id, "redirect_uri": self._client_id}
        status, _ = self._call("POST", "/api/onboarding/integration", body=body, token=access_token)
        if status not in (200, 403):  # 403: done already
            raise HomeAssistantError("Home Assistant did not finish its first-run setup.")

    def _commands(self, access_token: str, *commands: dict[str, Any]) -> list[dict[str, Any]]:
        """Run commands that Home Assistant only offers on its WebSocket."""
        try:
            connection = _WebSocket(self.port, "/api/websocket", self._timeout)
        except OSError:
            raise HomeAssistantError("Home Assistant does not answer on this computer.") from None
        try:
            if connection.receive().get("type") != "auth_required":
                raise HomeAssistantError("Home Assistant sent an unexpected message.")
            connection.send({"type": "auth", "access_token": access_token})
            if connection.receive().get("type") != "auth_ok":
                raise HomeAssistantError("Home Assistant did not accept the sign-in.")
            results = []
            for number, command in enumerate(commands, start=1):
                connection.send({**command, "id": number})
                while (answer := connection.receive()).get("id") != number:
                    pass
                results.append(answer)
            return results
        except (OSError, ValueError):
            raise HomeAssistantError("Home Assistant closed the connection for commands.") from None
        finally:
            connection.close()

    def long_lived_tokens(self, access_token: str) -> list[tuple[str, str]]:
        """The account's long-lived access tokens, each as its id and its name."""
        (answer,) = self._commands(access_token, {"type": "auth/refresh_tokens"})
        listed = answer.get("result")
        if not answer.get("success") or not isinstance(listed, list):
            raise HomeAssistantError("Home Assistant did not list its access tokens.")
        return [
            (str(token.get("id")), str(token.get("client_name")))
            for token in listed
            if isinstance(token, dict) and token.get("type") == "long_lived_access_token"
        ]

    def delete_token(self, access_token: str, token_id: str) -> None:
        """Revoke one access token of the account by its id."""
        command = {"type": "auth/delete_refresh_token", "refresh_token_id": token_id}
        (answer,) = self._commands(access_token, command)
        if not answer.get("success"):
            raise HomeAssistantError("Home Assistant did not revoke Pebbo's earlier access token.")

    def long_lived_token(self, access_token: str, name: str) -> str:
        """Create a long-lived access token. Home Assistant refuses a name the account has already."""
        command = {"type": "auth/long_lived_access_token", "client_name": name}
        (answer,) = self._commands(access_token, {**command, "lifespan": TOKEN_LIFESPAN_DAYS})
        token = answer.get("result")
        if not answer.get("success") or not isinstance(token, str) or not token:
            raise HomeAssistantError("Home Assistant did not create an access token.")
        return token

    def set_region(self, access_token: str, timezone: str, language: str) -> bool:
        """Set the time zone and language. Returns whether Home Assistant took them."""
        command = {"type": "config/core/update", "time_zone": timezone, "language": language}
        try:
            (answer,) = self._commands(access_token, command)
        except HomeAssistantError:
            return False
        return bool(answer.get("success"))

    def token_valid(self, token: str) -> bool:
        return self._call("GET", "/api/", token=token)[0] == 200

    def configuration(self, token: str) -> dict[str, Any]:
        """Home Assistant's own summary: version, time zone and loaded integrations."""
        status, answer = self._call("GET", "/api/config", token=token)
        return answer if status == 200 and isinstance(answer, dict) else {}

    def enable_mcp(self, token: str) -> None:
        """Add Home Assistant's MCP server, unless it is there already."""
        start = {"handler": "mcp_server", "show_advanced_options": False}
        status, flow = self._call("POST", "/api/config/config_entries/flow", body=start, token=token)
        if status == 200 and isinstance(flow, dict) and flow.get("type") == "form":
            path = f"/api/config/config_entries/flow/{flow.get('flow_id')}"
            status, flow = self._call("POST", path, body={}, token=token)
        if status != 200 or not isinstance(flow, dict):
            raise HomeAssistantError("Home Assistant did not add its MCP server.")
        added = flow.get("type") == "create_entry"
        present = flow.get("type") == "abort" and flow.get("reason") == "single_instance_allowed"
        if not added and not present:
            raise HomeAssistantError("Home Assistant did not add its MCP server.")
