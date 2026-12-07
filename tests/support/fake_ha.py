"""A fake Home Assistant on ``127.0.0.1`` (random port): websocket and HTTP on one port.

Speaks the parts of the real protocol the connector uses: the auth handshake
(``auth_required`` / ``auth`` / ``auth_ok`` or ``auth_invalid``),
``subscribe_entities`` with an entity filter (initial ``a`` event, then ``c``
diffs, ``a`` additions and ``r`` removals), ``unsubscribe_events``,
``call_service`` (with ``return_response`` for ``calendar.get_events`` and
``todo.get_items``), ``history/history_during_period``, the three registry
lists, and the REST reads ``/api/states/<id>`` and ``/api/image_proxy/<id>``.

It records what it received (``calls``, ``commands``, ``http_requests``,
``auth_attempts``) so a test can assert on it, and it can misbehave on purpose
(``greeting``, ``ignore_filter``, ``redirect_to``, ``fail_calls``, ``drop_all``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any

from websockets.asyncio.server import ServerConnection, serve
from websockets.datastructures import Headers
from websockets.http11 import Request, Response

# The server side of the websocket logs received frames - the token among them. Not the thing under test.
_QUIET = logging.getLogger("fake_ha")
_QUIET.setLevel(logging.WARNING)


def now() -> float:
    return round(time.time(), 3)


@dataclass
class _Sub:
    conn: _Conn
    sub_id: int
    entity_ids: set[str] | None


@dataclass
class _Conn:
    ws: ServerConnection
    subs: dict[int, _Sub] = field(default_factory=dict)


class FakeHA:
    def __init__(self, tokens: set[str] | None = None) -> None:
        self.tokens = set(tokens or {"test-token-dummy"})
        self.states: dict[str, dict[str, Any]] = {}
        self.conns: list[_Conn] = []
        self.calls: list[dict[str, Any]] = []
        self.commands: list[dict[str, Any]] = []
        self.http_requests: list[tuple[str, str | None]] = []
        self.auth_attempts = 0
        self.connections_opened = 0
        # misbehaviour switches
        self.greeting: dict[str, Any] | None = {"type": "auth_required", "ha_version": "2099.1.0"}
        self.ignore_filter = False
        self.fail_calls: str | None = None
        self.redirect_to: str | None = None
        self.silent = False  # accept the websocket, never greet
        # canned data
        self.images: dict[str, tuple[bytes, str]] = {}
        self.calendar_events: dict[str, list[dict[str, Any]]] = {}
        self.todo_items: dict[str, list[dict[str, Any]]] = {}
        self.history: dict[str, list[dict[str, Any]]] = {}
        self.registries: dict[str, list[dict[str, Any]]] = {"area": [], "device": [], "entity": []}
        self.registry_forbidden = False
        self.port = 0
        self._server: Any = None

    # ── Lifecycle ────────────────────────────────────────────────────────────

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self) -> None:
        self._server = await serve(
            self._handle, "127.0.0.1", 0, process_request=self._http, max_size=8 * 2**20, logger=_QUIET
        )
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close(close_connections=True)
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None

    async def drop_all(self) -> None:
        """Cut every websocket (an abrupt loss, no close frame)."""
        for conn in list(self.conns):
            transport = getattr(conn.ws, "transport", None)
            if transport is not None:
                transport.abort()
        await asyncio.sleep(0.05)

    # ── State ────────────────────────────────────────────────────────────────

    def add(self, entity_id: str, state: str, **attributes: Any) -> None:
        stamp = now()
        self.states[entity_id] = {"s": state, "a": dict(attributes), "lc": stamp, "lu": stamp}

    def _subscribers(self, entity_id: str) -> list[_Sub]:
        return [
            sub
            for conn in self.conns
            for sub in conn.subs.values()
            if self.ignore_filter or sub.entity_ids is None or entity_id in sub.entity_ids
        ]

    def _wire(self, entity_id: str) -> dict[str, Any]:
        state = self.states[entity_id]
        return {"s": state["s"], "a": dict(state["a"]), "lc": state["lc"], "lu": state["lu"]}

    def _push(self, subs: list[_Sub], event: dict[str, Any]) -> None:
        for sub in subs:
            asyncio.get_running_loop().create_task(
                self._send(sub.conn.ws, {"id": sub.sub_id, "type": "event", "event": event})
            )

    @staticmethod
    async def _send(ws: ServerConnection, message: dict[str, Any]) -> None:
        with contextlib.suppress(Exception):
            await ws.send(json.dumps(message))

    def set_state(self, entity_id: str, state: str | None = None, **attributes: Any) -> None:
        """Change an entity and push the diff to the subscribers (or an addition when it is new)."""
        if entity_id not in self.states:
            self.add(entity_id, state or "unknown", **attributes)
            self._push(self._subscribers(entity_id), {"a": {entity_id: self._wire(entity_id)}})
            return
        entry = self.states[entity_id]
        plus: dict[str, Any] = {}
        stamp = now()
        if state is not None and state != entry["s"]:
            entry["s"] = state
            entry["lc"] = stamp
            plus["s"] = state
            plus["lc"] = stamp
        changed = {k: v for k, v in attributes.items() if entry["a"].get(k, object()) != v}
        entry["a"].update(attributes)
        if changed:
            plus["a"] = changed
        if not plus:
            return
        entry["lu"] = plus["lu"] = stamp
        self._push(self._subscribers(entity_id), {"c": {entity_id: {"+": plus}}})

    def remove_attribute(self, entity_id: str, name: str) -> None:
        entry = self.states[entity_id]
        entry["a"].pop(name, None)
        entry["lu"] = now()
        self._push(
            self._subscribers(entity_id),
            {"c": {entity_id: {"+": {"lu": entry["lu"]}, "-": {"a": [name]}}}},
        )

    def remove_entity(self, entity_id: str) -> None:
        if self.states.pop(entity_id, None) is not None:
            self._push(self._subscribers(entity_id), {"r": [entity_id]})

    def subscriptions(self) -> list[set[str] | None]:
        return [sub.entity_ids for conn in self.conns for sub in conn.subs.values()]

    # ── HTTP ─────────────────────────────────────────────────────────────────

    def _http(self, connection: ServerConnection, request: Request) -> Response | None:
        if request.path == "/api/websocket":
            return None  # the handshake proceeds
        auth = request.headers.get("Authorization")
        self.http_requests.append((request.path, auth))
        if self.redirect_to and request.path.startswith("/api/"):
            headers = Headers([("Location", self.redirect_to + request.path), ("Content-Length", "0")])
            return Response(302, "Found", headers, b"")
        token = auth[len("Bearer ") :] if auth and auth.startswith("Bearer ") else None
        if token not in self.tokens:
            return connection.respond(HTTPStatus.UNAUTHORIZED, "401: Unauthorized\n")
        if request.path.startswith("/api/states/"):
            entity_id = request.path[len("/api/states/") :]
            state = self.states.get(entity_id)
            if state is None:
                return connection.respond(HTTPStatus.NOT_FOUND, "Entity not found.\n")
            body = json.dumps(
                {
                    "entity_id": entity_id,
                    "state": state["s"],
                    "attributes": state["a"],
                    "last_changed": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(state["lc"])),
                    "last_updated": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(state["lu"])),
                }
            ).encode()
            return self._reply(200, "application/json", body)
        if request.path.startswith("/api/image_proxy/"):
            image = self.images.get(request.path[len("/api/image_proxy/") :])
            if image is None:
                return connection.respond(HTTPStatus.NOT_FOUND, "not found\n")
            return self._reply(200, image[1], image[0])
        return connection.respond(HTTPStatus.NOT_FOUND, "not found\n")

    @staticmethod
    def _reply(status: int, content_type: str, body: bytes) -> Response:
        headers = Headers([("Content-Type", content_type), ("Content-Length", str(len(body)))])
        return Response(status, "OK", headers, body)

    # ── Websocket ────────────────────────────────────────────────────────────

    async def _handle(self, ws: ServerConnection) -> None:
        conn = _Conn(ws)
        self.connections_opened += 1
        self.conns.append(conn)
        try:
            if self.silent:
                await ws.wait_closed()
                return
            if self.greeting is not None:
                await ws.send(json.dumps(self.greeting))
            if self.greeting is None or self.greeting.get("type") != "auth_required":
                return
            auth = json.loads(await ws.recv())
            self.auth_attempts += 1
            if auth.get("type") != "auth" or auth.get("access_token") not in self.tokens:
                await ws.send(json.dumps({"type": "auth_invalid", "message": "Invalid access token or password"}))
                return
            await ws.send(json.dumps({"type": "auth_ok", "ha_version": "2099.1.0"}))
            async for raw in ws:
                await self._command(conn, json.loads(raw))
        except Exception:  # noqa: S110 - a dropped client ends its handler, nothing else
            pass
        finally:
            with contextlib.suppress(ValueError):
                self.conns.remove(conn)

    async def _command(self, conn: _Conn, message: dict[str, Any]) -> None:
        self.commands.append(message)
        command_id, kind = message["id"], message["type"]

        async def result(value: Any = None) -> None:
            await self._send(conn.ws, {"id": command_id, "type": "result", "success": True, "result": value})

        async def error(code: str, text: str = "an error text that must never be passed on") -> None:
            await self._send(
                conn.ws,
                {"id": command_id, "type": "result", "success": False, "error": {"code": code, "message": text}},
            )

        if kind == "subscribe_entities":
            wanted = message.get("entity_ids")
            sub = _Sub(conn, command_id, None if wanted is None else set(wanted))
            conn.subs[command_id] = sub
            await result()
            ids = [e for e in self.states if self.ignore_filter or sub.entity_ids is None or e in sub.entity_ids]
            await self._send(
                conn.ws, {"id": command_id, "type": "event", "event": {"a": {e: self._wire(e) for e in ids}}}
            )
        elif kind == "unsubscribe_events":
            conn.subs.pop(message["subscription"], None)
            await result()
        elif kind == "call_service":
            await self._call_service(message, result, error)
        elif kind == "history/history_during_period":
            await result({e: self.history.get(e, []) for e in message["entity_ids"]})
        elif kind.startswith("config/") and kind.endswith("_registry/list"):
            if self.registry_forbidden:
                await error("unauthorized")
            else:
                await result(self.registries[kind.split("/")[1].removesuffix("_registry")])
        elif kind == "ping":
            await self._send(conn.ws, {"id": command_id, "type": "pong"})
        else:
            await error("unknown_command")

    async def _call_service(self, message: dict[str, Any], result: Any, error: Any) -> None:
        domain, service = message["domain"], message["service"]
        entity_id = (message.get("target") or {}).get("entity_id")
        if message.get("return_response"):
            if (domain, service) == ("calendar", "get_events"):
                await result({"response": {entity_id: {"events": self.calendar_events.get(entity_id, [])}}})
            elif (domain, service) == ("todo", "get_items"):
                await result({"response": {entity_id: {"items": self.todo_items.get(entity_id, [])}}})
            else:
                await error("service_not_found")
            return
        self.calls.append(message)
        if self.fail_calls:
            await error(self.fail_calls)
            return
        state = self.states.get(entity_id)
        if state is not None and domain in ("light", "switch", "input_boolean", "fan"):
            if service == "turn_on":
                self.set_state(entity_id, "on", **(message.get("service_data") or {}))
            elif service == "turn_off":
                self.set_state(entity_id, "off")
            elif service == "toggle":
                self.set_state(entity_id, "off" if state["s"] == "on" else "on")
        await result({"context": {"id": "ctx-dummy"}})
