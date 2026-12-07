"""The bus side: the ``dash:*`` contract of Extended Dashboards, spoken for Home Assistant.

Reads like a real connector does:

* ``hello`` on start and on every ``dash:discover`` (always the same content: a
  different ``hello`` without a ``bye`` in between would lock the name), then
  ``accounts``; ``bye`` on stop.
* One ``Link`` per account (``link.py``) holds the connection. A ``dash:want``
  with entities, a ``dash:call`` and a ``dash:query`` are demand; the link
  connects, lingers and reconnects by its own rules.
* ``dash:state`` batches go out at most every ``batch_interval`` seconds, one
  message per account, only for wanted entities, and never for an account whose
  want is empty.
* Calls and queries are checked again *before* anything connects: account known,
  entity id well-formed, action on the positive list, parameters valid.
  Nothing from a request is passed to Home Assistant except through those
  validated values.

Accounts live in the shared database; a change is announced on the local bus
(``dash:accounts``) and to the other instances (``dash:accounts_changed`` with
``cluster=True``), which re-read.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from core.api import get_logger

from ..model import limits
from ..model.actions import DOMAINS, declared_actions, specs_for
from ..model.params import ParamError, validate_call
from ..version import VERSION
from . import ha_client, queries
from .accounts import AccountService
from .ha_client import HAError
from .link import Link, Tuning
from .repository import AccountRecord

log = get_logger("Plugin:ConnectorHA")

# Topics (the connector's side of the contract).
DISCOVER = "dash:discover"
WANT = "dash:want"
CALL = "dash:call"
QUERY = "dash:query"
HELLO = "dash:hello"
ACCOUNTS = "dash:accounts"
BYE = "dash:bye"
STATUS = "dash:status"
STATE = "dash:state"
CALL_RESULT = "dash:call_result"
QUERY_RESULT = "dash:query_result"
ACCOUNTS_CHANGED = "dash:accounts_changed"

SUBSCRIBES = (DISCOVER, WANT, CALL, QUERY, ACCOUNTS_CHANGED)
EMITS = (HELLO, ACCOUNTS, BYE, STATUS, STATE, CALL_RESULT, QUERY_RESULT, ACCOUNTS_CHANGED)

CAPABILITIES = ["state", "actions", "history", "calendar", "todo", "image", "registries"]
I18N_NAMESPACE = "connector_ha"

ACCOUNT_SCHEMA: dict[str, Any] = {
    "fields": [
        {
            "key": "url",
            "label": "Home Assistant address",
            "label_key": "fields.url.label",
            "type": "url",
            "required": True,
            "help": "Base address, e.g. https://homeassistant.example:8123",
            "help_key": "fields.url.help",
        },
        {
            "key": "token",
            "label": "Long-lived access token",
            "label_key": "fields.token.label",
            "type": "secret",
            "required": True,
            "help": "Created in the profile of a dedicated Home Assistant user. Stored in Vault, never shown again.",
            "help_key": "fields.token.help",
        },
        {
            "key": "verify_tls",
            "label": "Verify the TLS certificate",
            "label_key": "fields.verify_tls.label",
            "type": "bool",
            "required": False,
            "help": "Turn off only for a self-signed certificate on a trusted network.",
            "help_key": "fields.verify_tls.help",
        },
    ],
    # The personal-account model is not released yet: shared accounts only.
    "personal": False,
    "test": True,
}


def hello_payload() -> dict[str, Any]:
    return {
        "connector": limits.CONNECTOR_NAME,
        "name": "Home Assistant",
        "version": VERSION,
        "i18n_namespace": I18N_NAMESPACE,
        "domains": list(DOMAINS),
        "capabilities": list(CAPABILITIES),
        "actions": declared_actions(),
        "account_schema": ACCOUNT_SCHEMA,
    }


class HAConnector:
    def __init__(self, ctx: Any, accounts: AccountService, tuning: Tuning | None = None) -> None:
        self._ctx = ctx
        self._accounts = accounts
        self.tuning = tuning or Tuning()
        self._records: dict[str, AccountRecord] = {}
        self._links: dict[str, Link] = {}
        self._subscribed = False
        self._running = False
        self._ready: asyncio.Task[None] | None = None
        self._reload_lock = asyncio.Lock()
        # Batching of dash:state
        self._pending: dict[str, dict[str, dict[str, Any] | None]] = {}
        self._pending_full: set[str] = set()
        self._flush_handle: asyncio.TimerHandle | None = None
        accounts.on_change(self._on_local_change)

    # ── Lifecycle ────────────────────────────────────────────────────────────

    @property
    def running(self) -> bool:
        return self._running

    def start(self) -> None:
        if not self._subscribed:
            for topic, handler in (
                (DISCOVER, self._on_discover),
                (WANT, self._on_want),
                (CALL, self._on_call),
                (QUERY, self._on_query),
                (ACCOUNTS_CHANGED, self._on_accounts_changed),
            ):
                self._ctx.subscribe(topic)(handler)
            self._subscribed = True
        self._running = True
        self._ctx.emit(HELLO, hello_payload())
        self._ready = asyncio.get_running_loop().create_task(self._announce(), name="ha_connector:announce")

    async def stop(self) -> None:
        """Say goodbye, close every connection."""
        self._running = False
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None
        self._ctx.emit(BYE, {"connector": limits.CONNECTOR_NAME})
        ready, self._ready = self._ready, None
        if ready is not None and not ready.done():
            ready.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await ready
        links, self._links = list(self._links.values()), {}
        for link in links:
            await link.close()
        self._pending.clear()
        self._pending_full.clear()

    async def _announce(self) -> None:
        """The accounts after the hello. They come from the database; while it is not there, the list is empty
        (a valid list: no account to use) and is sent again as soon as it can be read."""
        await self.reload(announce=True, first=True)

    async def _on_discover(self, _payload: Any = None) -> None:
        if not self._running:
            return
        ready = self._ready
        if ready is not None and not ready.done():
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.shield(ready)
        self._ctx.emit(HELLO, hello_payload())
        self._emit_accounts()

    # ── Accounts ─────────────────────────────────────────────────────────────

    async def reload(self, *, announce: bool = True, first: bool = False) -> None:
        """Read the accounts from the shared database and bring the links in line. A failed read keeps the
        known list (a hiccup must not drop every account), except at start, where the list is empty."""
        async with self._reload_lock:
            try:
                records = await self._accounts.records()
            except Exception as exc:
                if first:
                    # Expected on the very first start: the table is created on db:connected, which may
                    # come a moment later. The empty list goes out now, the real one after ``init_db``.
                    log.info(f"accounts not readable yet ({type(exc).__name__}) - announcing none for now")
                    self._emit_accounts()
                else:
                    log.warning(f"reading the accounts failed ({type(exc).__name__})")
                return
            fresh = {record.id: record for record in records}
            for gone in [a for a in self._links if a not in fresh]:
                link = self._links.pop(gone)
                self._drop_pending(gone)
                await link.close()
            for account_id, record in fresh.items():
                previous = self._records.get(account_id)
                link = self._links.get(account_id)
                if link is not None:
                    changed = link.record.cred_rev != record.cred_rev
                    link.record = record
                    if changed:
                        await link.reset()  # reports phase idle: a rejected token is forgotten
                elif previous is not None and previous.cred_rev != record.cred_rev:
                    self.status(account_id, "idle")
            self._records = fresh
            if announce:
                self._emit_accounts()

    def _emit_accounts(self) -> None:
        accounts = [
            {
                "id": record.id,
                "label": record.label,
                "scope": "shared",
                "groups": list(record.groups),
                "default": record.default,
            }
            for record in sorted(self._records.values(), key=lambda r: r.id)
        ]
        self._ctx.emit(ACCOUNTS, {"connector": limits.CONNECTOR_NAME, "accounts": accounts})

    async def _on_local_change(self, _ids: set[str]) -> None:
        """An admin changed an account here: re-read, announce, tell the other instances."""
        if self._running:
            await self.reload(announce=True)
        self._ctx.emit(ACCOUNTS_CHANGED, {"connector": limits.CONNECTOR_NAME}, cluster=True)

    async def _on_accounts_changed(self, payload: Any) -> None:
        # Without _origin it is our own announcement - already applied.
        if not self._running or not isinstance(payload, dict) or not payload.get("_origin"):
            return
        if payload.get("connector") != limits.CONNECTOR_NAME:
            return
        await self.reload(announce=True)

    # ── Links ────────────────────────────────────────────────────────────────

    def _link(self, account_id: str) -> Link | None:
        record = self._records.get(account_id)
        if record is None:
            return None
        link = self._links.get(account_id)
        if link is None:
            link = self._links[account_id] = Link(self, record)
        return link

    # LinkHost ---------------------------------------------------------------

    def status(self, account: str, phase: str, error: str | None = None, *, force: bool = False) -> None:
        payload: dict[str, Any] = {"connector": limits.CONNECTOR_NAME, "account": account, "phase": phase}
        if error:
            payload["error"] = error[: limits.MAX_ERROR_TEXT]
        self._ctx.emit(STATUS, payload)

    def connection_count(self, exclude: str) -> int:
        return sum(1 for link in self._links.values() if link.account != exclude and link.holds_connection)

    async def token(self, account: str) -> str | None:
        return await self._accounts.token(account)

    def log_warning(self, message: str) -> None:
        log.warning(message)

    # ── Want ─────────────────────────────────────────────────────────────────

    async def _on_want(self, payload: Any) -> None:
        if not self._running or not isinstance(payload, dict) or payload.get("connector") != limits.CONNECTOR_NAME:
            return
        entities = payload.get("entities")
        link = self._link(payload.get("account")) if isinstance(payload.get("account"), str) else None
        if link is None or not isinstance(entities, list):
            return
        wanted = frozenset(e for e in entities if limits.valid_entity_id(e))
        if len(wanted) > limits.MAX_ENTITIES_PER_ACCOUNT:
            return
        link.set_wanted(wanted)

    # ── State batches ────────────────────────────────────────────────────────

    def queue_state(self, account: str, changes: dict[str, dict[str, Any] | None], *, full: bool) -> None:
        if not self._running:
            return
        if full:
            self._pending[account] = {}
            self._pending_full.add(account)
        pending = self._pending.setdefault(account, {})
        pending.update(changes)
        if self._flush_handle is None:
            self._flush_handle = asyncio.get_running_loop().call_later(self.tuning.batch_interval, self.flush)

    def _drop_pending(self, account: str) -> None:
        self._pending.pop(account, None)
        self._pending_full.discard(account)

    def flush(self) -> None:
        """Send what is pending, one ``dash:state`` per account. Only wanted entities, only for connected accounts."""
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None
        pending, self._pending = self._pending, {}
        full, self._pending_full = self._pending_full, set()
        for account, changes in sorted(pending.items()):
            link = self._links.get(account)
            if link is None or link.session is None or not link.wanted:
                continue
            changes = {e: s for e, s in changes.items() if e in link.wanted}
            if changes or account in full:
                self._ctx.emit(
                    STATE,
                    {
                        "connector": limits.CONNECTOR_NAME,
                        "account": account,
                        "full": account in full,
                        "changes": changes,
                    },
                )

    # ── Requests ─────────────────────────────────────────────────────────────

    def _reply(self, topic: str, request_id: str, result: Any = None, error: tuple[str, str] | None = None) -> None:
        if error is None:
            self._ctx.emit(topic, {"request_id": request_id, "ok": True, "result": result})
        else:
            code, message = error
            self._ctx.emit(
                topic,
                {
                    "request_id": request_id,
                    "ok": False,
                    "error": {"code": code, "message": message[: limits.MAX_ERROR_TEXT]},
                },
            )

    def _request_id(self, payload: Any) -> str | None:
        if not self._running or not isinstance(payload, dict) or payload.get("connector") != limits.CONNECTOR_NAME:
            return None
        request_id = payload.get("request_id")
        return request_id if isinstance(request_id, str) and 0 < len(request_id) <= 64 else None

    async def _on_call(self, payload: Any) -> None:
        request_id = self._request_id(payload)
        if request_id is None:
            return
        try:
            await self._call(request_id, payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # a request must always be answered
            log.error(f"a call failed unexpectedly ({type(exc).__name__})", exc_info=True)
            self._reply(CALL_RESULT, request_id, error=("internal_error", "the call failed"))

    async def _call(self, request_id: str, payload: dict[str, Any]) -> None:
        # Every check first - nothing connects for a request that is refused.
        link = self._link(payload.get("account")) if isinstance(payload.get("account"), str) else None
        if link is None:
            return self._reply(CALL_RESULT, request_id, error=("unknown_account", "no such account"))
        entity_id = payload.get("entity_id")
        if not limits.valid_entity_id(entity_id):
            return self._reply(CALL_RESULT, request_id, error=("bad_entity", "entity id is malformed"))
        domain = entity_id.split(".", 1)[0]
        specs = specs_for(domain, payload.get("action"))
        if specs is None:
            return self._reply(CALL_RESULT, request_id, error=("action_not_declared", "action not declared"))
        try:
            data = validate_call(specs, payload.get("data"))
        except ParamError as exc:
            return self._reply(CALL_RESULT, request_id, error=("bad_parameter", str(exc)))
        service = payload["action"]
        if not await link.acquire():
            return self._reply(CALL_RESULT, request_id, error=("not_connected", "account could not be connected"))
        try:
            session = link.session
            if session is None:
                return self._reply(CALL_RESULT, request_id, error=("not_connected", "account could not be connected"))
            await session.command(
                {
                    "type": "call_service",
                    "domain": domain,
                    "service": service,
                    "service_data": data,
                    "target": {"entity_id": entity_id},
                }
            )
            self._reply(CALL_RESULT, request_id)
        except HAError as exc:
            self._reply(CALL_RESULT, request_id, error=_call_error(exc))
        finally:
            link.release()

    async def _on_query(self, payload: Any) -> None:
        request_id = self._request_id(payload)
        if request_id is None:
            return
        try:
            await self._query(request_id, payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.error(f"a query failed unexpectedly ({type(exc).__name__})", exc_info=True)
            self._reply(QUERY_RESULT, request_id, error=("internal_error", "the query failed"))

    async def _query(self, request_id: str, payload: dict[str, Any]) -> None:
        link = self._link(payload.get("account")) if isinstance(payload.get("account"), str) else None
        if link is None:
            return self._reply(QUERY_RESULT, request_id, error=("unknown_account", "no such account"))
        try:
            query = queries.parse_query(payload.get("kind"), payload.get("params"))
        except queries.QueryError as exc:
            return self._reply(QUERY_RESULT, request_id, error=(exc.code, exc.message))
        if not await link.acquire():
            return self._reply(QUERY_RESULT, request_id, error=("not_connected", "account could not be connected"))
        try:
            session, token = link.session, link.token
            if session is None or token is None:
                return self._reply(QUERY_RESULT, request_id, error=("not_connected", "account could not be connected"))
            result = await queries.run_query(session, link.record.base_url, token, link.record.verify_tls, query)
            self._reply(QUERY_RESULT, request_id, queries.fit(query.kind, result))
        except queries.QueryError as exc:
            self._reply(QUERY_RESULT, request_id, error=(exc.code, exc.message))
        finally:
            link.release()

    # ── Health ───────────────────────────────────────────────────────────────

    def health_details(self) -> dict[str, Any]:
        """Cheap, no I/O: what this instance holds right now."""
        phases = [link.phase for link in self._links.values()]
        return {
            "accounts": len(self._records),
            "connections": sum(1 for link in self._links.values() if link.session is not None),
            "auth_failed": phases.count("auth_failed"),
        }


def _call_error(exc: HAError) -> tuple[str, str]:
    if isinstance(exc, (ha_client.ConnectionLost, ha_client.Unreachable)):
        return "not_connected", "the connection to Home Assistant was lost"
    if isinstance(exc, ha_client.CommandTimeout):
        return "timeout", "Home Assistant did not answer in time"
    if isinstance(exc, ha_client.CommandFailed) and exc.code in ("forbidden", "action_unavailable", "bad_parameter"):
        return exc.code, "Home Assistant refused the call"
    return "call_failed", "Home Assistant could not run the call"
