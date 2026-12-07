"""Home Assistant transport: the websocket session and the few REST reads.

Two small layers, both without any knowledge of accounts or the bus:

* ``open_session`` connects, authenticates once and hands back an ``HASession``
  that runs commands and entity subscriptions on that one socket.
* ``rest_get`` reads one REST resource (a single state, an image) without
  following redirects — a redirect would carry the token to another host.

Errors are *coarse* on purpose (``HAError.code``): what Home Assistant said in
its error text never travels further than the log's class name, because it
ends up in front of users otherwise.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import inspect
import json
import logging
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import InvalidHandshake, InvalidURI, WebSocketException

from ..model import limits
from ..model.urls import websocket_url

# websockets logs every frame it sends at DEBUG - including our ``auth`` frame, i.e. the access token (long
# frames are shortened in the middle, which still shows the start and the end of it). The socket gets this
# logger instead of the library's default, pinned to WARNING no matter how the core configures logging.
_WS_LOG = logging.getLogger("Plugin:ConnectorHA:WebSocket")
_WS_LOG.setLevel(logging.WARNING)


class HAError(Exception):
    """Base of everything a Home Assistant exchange can raise. ``code`` is coarse and safe to show."""

    code = "error"


class AuthRejected(HAError):
    code = "auth_failed"


class NotHomeAssistant(HAError):
    code = "not_home_assistant"


class Unreachable(HAError):
    code = "unreachable"


class ConnectionLost(HAError):
    code = "connection_lost"


class CommandFailed(HAError):
    """Home Assistant answered a command with ``success: false``. ``code`` is one of a few coarse values."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class CommandTimeout(HAError):
    code = "timeout"


# Home Assistant's own error codes → the coarse ones we pass on.
_COARSE = {
    "unauthorized": "forbidden",
    "not_found": "not_found",
    "service_not_found": "action_unavailable",
    "invalid_format": "bad_parameter",
    "template_error": "call_failed",
    "unknown_command": "unsupported",
}


def _tls_context(url: str, verify_tls: bool) -> ssl.SSLContext | None:
    if not url.startswith("wss://"):
        return None
    context = ssl.create_default_context()
    if not verify_tls:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


# websockets >= 15 picks up proxy settings from the environment unless told not to; older ones have no such option.
_NO_PROXY: dict[str, Any] = {"proxy": None} if "proxy" in inspect.signature(connect).parameters else {}

EventHandler = Callable[[dict[str, Any]], None]


class HASession:
    """One authenticated socket. Created by ``open_session``."""

    def __init__(self, ws: ClientConnection) -> None:
        self._ws = ws
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._handlers: dict[int, EventHandler] = {}
        self._reader: asyncio.Task[None] | None = None
        self.closed: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    def start(self) -> None:
        self._reader = asyncio.get_running_loop().create_task(self._read(), name="ha_connector:reader")

    @property
    def is_open(self) -> bool:
        return not self.closed.done()

    async def _read(self) -> None:
        try:
            async for raw in self._ws:
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(message, dict):
                    self._dispatch(message)
        except (WebSocketException, OSError):
            pass
        finally:
            pending, self._pending = self._pending, {}
            for future in pending.values():
                if not future.done():
                    future.set_exception(ConnectionLost("connection to Home Assistant lost"))
            self._handlers.clear()
            if not self.closed.done():
                self.closed.set_result(None)

    def _dispatch(self, message: dict[str, Any]) -> None:
        kind, command_id = message.get("type"), message.get("id")
        if not isinstance(command_id, int):
            return
        if kind == "event":
            handler = self._handlers.get(command_id)
            event = message.get("event")
            if handler is not None and isinstance(event, dict):
                handler(event)
        elif kind in ("result", "pong"):
            future = self._pending.pop(command_id, None)
            if future is None or future.done():
                return
            if kind == "pong" or message.get("success"):
                future.set_result(message.get("result"))
            else:
                error = message.get("error")
                raw_code = error.get("code") if isinstance(error, dict) else None
                future.set_exception(CommandFailed(_COARSE.get(raw_code, "call_failed")))

    async def _run(self, payload: dict[str, Any], timeout: float, handler: EventHandler | None) -> tuple[int, Any]:
        """Send a command and wait for its result. A ``handler`` receives events with the command's id from the
        moment the command is sent: the first event can follow the result without us getting a turn in between."""
        if not self.is_open:
            raise ConnectionLost("connection to Home Assistant lost")
        self._next_id += 1
        command_id = self._next_id
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[command_id] = future
        if handler is not None:
            self._handlers[command_id] = handler
        try:
            await self._ws.send(json.dumps({"id": command_id, **payload}))
            return command_id, await asyncio.wait_for(future, timeout)
        except TimeoutError:
            self._handlers.pop(command_id, None)
            raise CommandTimeout("Home Assistant did not answer in time") from None
        except WebSocketException:
            self._handlers.pop(command_id, None)
            raise ConnectionLost("connection to Home Assistant lost") from None
        except BaseException:
            self._handlers.pop(command_id, None)
            raise
        finally:
            self._pending.pop(command_id, None)

    async def command(self, payload: dict[str, Any], timeout: float = limits.COMMAND_TIMEOUT_SECONDS) -> Any:
        return (await self._run(payload, timeout, None))[1]

    async def subscribe_entities(self, entity_ids: list[str], handler: EventHandler) -> int:
        """Subscribe to exactly these entities (Home Assistant filters on its side). Returns the subscription id."""
        payload = {"type": "subscribe_entities", "entity_ids": entity_ids}
        return (await self._run(payload, limits.COMMAND_TIMEOUT_SECONDS, handler))[0]

    async def unsubscribe(self, subscription_id: int) -> None:
        self._handlers.pop(subscription_id, None)
        with contextlib.suppress(HAError):
            await self.command({"type": "unsubscribe_events", "subscription": subscription_id}, timeout=5.0)

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self._ws.close()
        reader = self._reader
        if reader is not None:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await reader
        if not self.closed.done():
            self.closed.set_result(None)


async def open_session(base_url: str, token: str, *, verify_tls: bool = True, timeout: float = 10.0) -> HASession:
    """Connect and authenticate. Raises ``Unreachable``, ``NotHomeAssistant`` or ``AuthRejected``."""
    url = websocket_url(base_url)
    try:
        ws = await connect(
            url,
            ssl=_tls_context(url, verify_tls),
            max_size=limits.MAX_WS_MESSAGE_BYTES,
            open_timeout=timeout,
            close_timeout=3,
            ping_interval=20,
            ping_timeout=20,
            logger=_WS_LOG,
            **_NO_PROXY,
        )
    except (InvalidURI, OSError, TimeoutError):
        raise Unreachable("Home Assistant is not reachable") from None
    except InvalidHandshake:
        raise NotHomeAssistant("the address does not answer like Home Assistant") from None
    except WebSocketException:
        raise Unreachable("Home Assistant is not reachable") from None
    try:
        greeting = _json(await asyncio.wait_for(ws.recv(), timeout))
        if greeting.get("type") != "auth_required":
            raise NotHomeAssistant("unexpected greeting")
        await ws.send(json.dumps({"type": "auth", "access_token": token}))
        answer = _json(await asyncio.wait_for(ws.recv(), timeout))
        if answer.get("type") == "auth_invalid":
            raise AuthRejected("the access token was rejected")
        if answer.get("type") != "auth_ok":
            raise NotHomeAssistant("unexpected answer to the login")
    except HAError:
        await _quiet_close(ws)
        raise
    except (TimeoutError, WebSocketException, OSError):
        await _quiet_close(ws)
        raise NotHomeAssistant("no usable login exchange") from None
    session = HASession(ws)
    session.start()
    return session


def _json(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        raise NotHomeAssistant("answer is not JSON") from None
    if not isinstance(value, dict):
        raise NotHomeAssistant("answer is not an object")
    return value


async def _quiet_close(ws: ClientConnection) -> None:
    with contextlib.suppress(Exception):
        await ws.close()


async def probe(base_url: str, token: str, *, verify_tls: bool = True, timeout: float = 5.0) -> str | None:
    """Connect and log in once. ``None`` = fine, else ``auth_failed``, ``unreachable`` or ``not_home_assistant``."""
    try:
        session = await asyncio.wait_for(
            open_session(base_url, token, verify_tls=verify_tls, timeout=timeout), timeout * 2
        )
    except HAError as exc:
        return exc.code
    except TimeoutError:
        return "unreachable"
    await session.close()
    return None


# ── REST ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class RestReply:
    status: int
    content_type: str
    body: bytes


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would send the Authorization header to wherever it points. Never follow one."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _rest_get(url: str, token: str, verify_tls: bool, timeout: float, max_bytes: int) -> RestReply:
    context = ssl.create_default_context()
    if not verify_tls:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    opener = urllib.request.build_opener(
        _NoRedirect, urllib.request.HTTPSHandler(context=context), urllib.request.ProxyHandler({})
    )
    request = urllib.request.Request(  # noqa: S310 - the scheme is validated when the account is saved
        url, headers={"Authorization": f"Bearer {token}", "Accept": "*/*"}, method="GET"
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read(max_bytes)
            return RestReply(response.status, response.headers.get("Content-Type", ""), body)
    except urllib.error.HTTPError as exc:
        return RestReply(exc.code, "", b"")
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError):
        # HTTPException: something answered that does not speak HTTP (or cut the answer short).
        raise Unreachable("Home Assistant is not reachable") from None


async def rest_get(
    base_url: str,
    path: str,
    token: str,
    *,
    verify_tls: bool = True,
    timeout: float = limits.COMMAND_TIMEOUT_SECONDS,
    max_bytes: int = limits.MAX_HTTP_BODY_BYTES,
) -> RestReply:
    """GET ``base_url + path`` in a worker thread. ``path`` must already be a safe, quoted path."""
    return await asyncio.to_thread(_rest_get, base_url + path, token, verify_tls, timeout, max_bytes)


def state_path(entity_id: str) -> str:
    return "/api/states/" + quote(entity_id, safe="")


def image_path(entity_id: str) -> str:
    return "/api/image_proxy/" + quote(entity_id, safe="")
