"""One account's connection on this instance.

A ``Link`` owns at most one websocket session to Home Assistant and decides
when it exists:

* **Demand** is a non-empty want (``set_wanted``) or a running call/query
  (``acquire``/``release``). Without demand the session lingers
  ``tuning.linger`` seconds after the *later* of "want went empty" and "last
  call finished", then closes (phase ``idle``).
* While wanted the link keeps the session alive: it reconnects with exponential
  backoff and jitter and sends ``full`` state again after every reconnect. A
  link that is only there for a call tries once.
* A rejected token (``auth_failed``) is never retried by the link itself. The
  next attempt needs fresh demand *after* ``tuning.auth_hold`` seconds, or new
  credentials — repeated bad logins get an address banned by Home Assistant.

State: Home Assistant is subscribed with ``subscribe_entities`` filtered to the
wanted entities (the filter is on Home Assistant's side; events for anything
else are dropped here as well). Home Assistant's diffs are applied to a cache,
turned into the contract's ``{s, a, lc}`` and handed to the connector's batch.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from ..model import limits, states
from . import ha_client
from .ha_client import AuthRejected, HAError, HASession
from .repository import AccountRecord

# What users see in the status line. Short, no addresses, no upstream text.
TEXT_AUTH = "Token abgelehnt"
TEXT_NO_TOKEN = "Kein Token hinterlegt"  # noqa: S105 - a status text, not a password
TEXT_UNREACHABLE = "Home Assistant nicht erreichbar"
TEXT_NOT_HA = "Adresse antwortet nicht wie Home Assistant"
TEXT_CAP = "Zu viele Verbindungen"
TEXT_SECRET = "Zugangsdaten nicht lesbar"  # noqa: S105 - a status text
TEXT_LOST = "Verbindung getrennt"
TEXT_FAILED = "Verbindung fehlgeschlagen"

_ERROR_TEXT = {
    "auth_failed": TEXT_AUTH,
    "unreachable": TEXT_UNREACHABLE,
    "not_home_assistant": TEXT_NOT_HA,
}


@dataclass(frozen=True)
class Tuning:
    """Timings and caps. Tests shorten them."""

    linger: float = limits.CONNECTION_LINGER_SECONDS
    max_connections: int = limits.MAX_CONNECTIONS
    connect_budget: float = limits.CONNECT_BUDGET_SECONDS
    open_timeout: float = 10.0
    batch_interval: float = limits.BATCH_INTERVAL_SECONDS
    backoff_start: float = 1.0
    backoff_max: float = 60.0
    auth_hold: float = limits.AUTH_RETRY_HOLD_SECONDS


class LinkHost(Protocol):
    tuning: Tuning

    def status(self, account: str, phase: str, error: str | None = None, *, force: bool = False) -> None: ...

    def queue_state(self, account: str, changes: dict[str, dict[str, Any] | None], *, full: bool) -> None: ...

    def connection_count(self, exclude: str) -> int: ...

    async def token(self, account: str) -> str | None: ...

    def log_warning(self, message: str) -> None: ...


class Link:
    def __init__(self, host: LinkHost, record: AccountRecord) -> None:
        self._host = host
        self.record = record
        self.account = record.id
        self.phase = "idle"
        self.error: str | None = None
        self.wanted: frozenset[str] = frozenset()
        self.session: HASession | None = None
        self._token: str | None = None
        self._busy = 0
        self._runner: asyncio.Task[None] | None = None
        self._connecting = False
        self._signal = asyncio.Event()
        self._idle: asyncio.TimerHandle | None = None
        self._auth_failed_at: float | None = None
        self._closed = False
        # State
        self._cache: dict[str, dict[str, Any]] = {}
        self._sent: dict[str, dict[str, Any]] = {}
        self._need_full = False
        self._sub_id: int | None = None
        self._sub_for: frozenset[str] = frozenset()
        self._latest: object | None = None
        self._sync_task: asyncio.Task[None] | None = None
        self._sync_lock = asyncio.Lock()

    # ── Status ───────────────────────────────────────────────────────────────

    def _set_phase(self, phase: str, error: str | None = None, *, force: bool = False) -> None:
        changed = phase != self.phase or error != self.error
        self.phase, self.error = phase, error
        if changed or force:
            self._host.status(self.account, phase, error, force=force)
        self._signal.set()

    @property
    def holds_connection(self) -> bool:
        return self.session is not None or self._connecting

    @property
    def demanded(self) -> bool:
        return bool(self.wanted) or self._busy > 0

    def _auth_hold_active(self) -> bool:
        return (
            self.phase == "auth_failed"
            and self._auth_failed_at is not None
            and time.monotonic() - self._auth_failed_at < self._host.tuning.auth_hold
        )

    # ── Demand ───────────────────────────────────────────────────────────────

    def set_wanted(self, entities: frozenset[str]) -> None:
        """The complete set this instance needs for the account (empty = no demand from the stream)."""
        if self._closed:
            return
        previous = self.wanted
        self.wanted = entities
        for gone in previous - entities:
            self._cache.pop(gone, None)
            self._sent.pop(gone, None)
        if not entities:
            self._need_full = False
            self._kick_sync()
            self._cancel_idle()  # the linger counts from the later of "want empty" and "last call done"
            self._schedule_idle()
            return
        self._cancel_idle()
        if not previous:
            self._need_full = True  # nothing was forwarded so far: the next state is a full one
        if self._auth_hold_active():
            return  # a rejected token: not before the hold has passed
        if self.session is not None and self.session.is_open:
            if previous != entities:
                self._kick_sync()
        else:
            self._ensure_runner()

    async def acquire(self) -> bool:
        """A call or query begins: demand of its own. ``True`` when the account is connected (within the
        connect budget), ``False`` → the caller answers ``not_connected``."""
        self._cancel_idle()
        self._busy += 1
        try:
            if await self._connected_within(self._host.tuning.connect_budget):
                return True
        except BaseException:
            self.release()
            raise
        self.release()
        return False

    def release(self) -> None:
        self._busy = max(0, self._busy - 1)
        if self._busy == 0:
            self._schedule_idle()

    async def _connected_within(self, budget: float) -> bool:
        if self.session is not None and self.session.is_open:
            return True
        if self._auth_hold_active():
            return False
        self._ensure_runner()
        deadline = time.monotonic() + budget
        while True:
            if self.session is not None and self.session.is_open:
                return True
            if self._runner is None or self._runner.done() or self._auth_hold_active():
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            self._signal.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._signal.wait(), remaining)

    # ── Idle ─────────────────────────────────────────────────────────────────

    def _cancel_idle(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None

    def _schedule_idle(self) -> None:
        if self._closed or self.demanded or self._idle is not None:
            return
        if self.session is None and not self._connecting and self._runner is None:
            return
        self._idle = asyncio.get_running_loop().call_later(self._host.tuning.linger, self._on_idle)

    def _on_idle(self) -> None:
        self._idle = None
        if self.demanded or self._closed:
            return
        asyncio.get_running_loop().create_task(self._disconnect("idle"), name="ha_connector:idle")

    # ── Connecting ───────────────────────────────────────────────────────────

    def _ensure_runner(self) -> None:
        if self._closed or (self._runner is not None and not self._runner.done()):
            return
        self._runner = asyncio.get_running_loop().create_task(self._run(), name=f"ha_connector:link:{self.account}")

    async def _run(self) -> None:
        tuning = self._host.tuning
        delay = tuning.backoff_start
        try:
            while not self._closed and self.demanded:
                if self.session is None or not self.session.is_open:
                    outcome = await self._connect_once()
                    if outcome != "ok":
                        # A rejected token and a full cap are not retried; a call alone tries once.
                        if outcome != "retry" or not self.wanted:
                            return
                        await asyncio.sleep(delay * (0.5 + random.random() / 2))
                        delay = min(delay * 2, tuning.backoff_max)
                        continue
                    delay = tuning.backoff_start
                session = self.session
                assert session is not None
                await session.closed
                if self.session is session:
                    self._on_session_lost()
                    if self.demanded:
                        await asyncio.sleep(tuning.backoff_start * (0.5 + random.random() / 2))
        finally:
            self._runner = None
            if not self._closed and self.session is None and not self.demanded and self.phase != "idle":
                self._set_phase("idle")
            self._signal.set()

    async def _connect_once(self) -> str:
        """One attempt. ``ok`` | ``retry`` | ``stop`` (not worth retrying: rejected token, cap, no token)."""
        host = self._host
        if host.connection_count(self.account) >= host.tuning.max_connections:
            self._set_phase("error", TEXT_CAP)
            return "stop"
        self._connecting = True
        try:
            if self.phase != "error":
                self._set_phase("connecting")
            token = await host.token(self.account)
            if token is None:
                if self.record.has_token:
                    # The account says a token is stored but the store gave none: Vault is away (boot, seal), not a
                    # rejected login. A temporary state that must not start the 60 s hold; try again.
                    self._set_phase("error", TEXT_SECRET)
                    return "retry"
                self._reject(TEXT_NO_TOKEN)
                return "stop"
            try:
                session = await ha_client.open_session(
                    self.record.base_url,
                    token,
                    verify_tls=self.record.verify_tls,
                    timeout=host.tuning.open_timeout,
                )
            except AuthRejected:
                self._reject(TEXT_AUTH)
                return "stop"
            except HAError as exc:
                self._set_phase("error", _ERROR_TEXT.get(exc.code, TEXT_FAILED))
                return "retry"
            except Exception:
                self._set_phase("error", TEXT_FAILED)
                return "retry"
            if self._closed:
                await session.close()
                return "stop"
            self._token = token
            self.session = session
            self._auth_failed_at = None
            self._set_phase("connected")
            if self.wanted:
                self._need_full = True
                self._kick_sync()
            else:
                self._schedule_idle()
            return "ok"
        finally:
            self._connecting = False

    def _reject(self, text: str) -> None:
        self._auth_failed_at = time.monotonic()
        self._set_phase("auth_failed", text, force=True)  # a repeated report restarts the host's hold

    def _on_session_lost(self) -> None:
        self.session = None
        self._token = None
        self._reset_state()
        if self.demanded:
            self._set_phase("error", TEXT_LOST)
        else:
            self._set_phase("idle")

    def _reset_state(self) -> None:
        self._cache.clear()
        self._sent.clear()
        self._sub_id = None
        self._sub_for = frozenset()
        self._latest = None
        self._need_full = bool(self.wanted)

    async def _disconnect(self, why: str) -> None:
        if why == "idle" and self.demanded:
            return  # demand came back between the timer and this task
        session, self.session = self.session, None
        self._token = None
        self._reset_state()
        self._need_full = False
        if session is not None:
            await session.close()
        if why == "idle" and not self.demanded:
            self._set_phase("idle")

    async def reset(self) -> None:
        """New credentials or address: drop the connection and forget a rejected token. Reconnects at once
        when the stream still wants the account."""
        self._cancel_idle()
        self._auth_failed_at = None
        runner = self._runner
        await self._disconnect("reset")
        if runner is not None and not runner.done():
            runner.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await runner
        self._set_phase("idle", force=True)
        if self.wanted:
            self._need_full = True
            self._ensure_runner()

    async def close(self) -> None:
        """The account is gone (or the connector stops): end everything quietly."""
        self._closed = True
        self._cancel_idle()
        runner = self._runner
        if runner is not None and not runner.done():
            runner.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await runner
        sync = self._sync_task
        if sync is not None and not sync.done():
            sync.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await sync
        session, self.session = self.session, None
        self._token = None
        if session is not None:
            await session.close()

    # ── Requests ─────────────────────────────────────────────────────────────

    @property
    def token(self) -> str | None:
        """The token of the live session, for the REST reads of a query. Never logged, never sent anywhere else."""
        return self._token

    # ── Subscription and state ───────────────────────────────────────────────

    def _kick_sync(self) -> None:
        if self._sync_task is None or self._sync_task.done():
            self._sync_task = asyncio.get_running_loop().create_task(self._sync(), name="ha_connector:subscribe")

    async def _sync(self) -> None:
        async with self._sync_lock:
            while True:
                session = self.session
                if session is None or not session.is_open:
                    return
                target = self.wanted
                if target == self._sub_for and (self._sub_id is not None or not target):
                    return
                old = self._sub_id
                try:
                    if target:
                        token = object()
                        self._latest = token
                        self._sub_id = await session.subscribe_entities(
                            sorted(target), lambda event, token=token: self._on_event(event, token)
                        )
                        self._sub_for = target
                    else:
                        self._sub_id, self._sub_for, self._latest = None, frozenset(), None
                    if old is not None:
                        await session.unsubscribe(old)
                except ha_client.ConnectionLost:
                    return  # the runner reconnects and subscribes again
                except HAError:
                    self._host.log_warning(f"subscribing to the entities of account '{self.account}' failed")
                    return

    def _on_event(self, event: Mapping[str, Any], token: object) -> None:
        if self._closed:
            return
        wanted = self.wanted
        changed: set[str] = set()
        removed: set[str] = set()
        initial = event.get("a")
        if isinstance(initial, Mapping):
            for entity_id, raw in initial.items():
                if entity_id in wanted and isinstance(raw, Mapping):
                    self._cache[entity_id] = {
                        "s": raw.get("s"),
                        "a": dict(raw["a"]) if isinstance(raw.get("a"), Mapping) else {},
                        "lc": raw.get("lc"),
                        "lu": raw.get("lu"),
                    }
                    changed.add(entity_id)
        diffs = event.get("c")
        if isinstance(diffs, Mapping):
            for entity_id, diff in diffs.items():
                if entity_id not in wanted or not isinstance(diff, Mapping):
                    continue
                entry = self._cache.setdefault(entity_id, {"s": None, "a": {}, "lc": None, "lu": None})
                states.apply_diff(
                    entry,
                    diff["+"] if isinstance(diff.get("+"), Mapping) else None,
                    diff["-"] if isinstance(diff.get("-"), Mapping) else None,
                )
                changed.add(entity_id)
        gone = event.get("r")
        if isinstance(gone, list):
            for entity_id in gone:
                if entity_id in wanted and entity_id in self._cache:
                    del self._cache[entity_id]
                    removed.add(entity_id)
        is_initial = isinstance(initial, Mapping) and event.get("c") is None and event.get("r") is None
        if self._need_full and token is self._latest and is_initial:
            self._need_full = False
            wire = {e: states.to_wire(self._cache[e]) for e in sorted(wanted) if e in self._cache}
            self._sent = dict(wire)
            self._host.queue_state(self.account, wire, full=True)
            return
        delta: dict[str, dict[str, Any] | None] = {}
        for entity_id in sorted(changed - removed):
            wire_state = states.to_wire(self._cache[entity_id])
            if self._sent.get(entity_id) != wire_state:
                self._sent[entity_id] = wire_state
                delta[entity_id] = wire_state
        for entity_id in sorted(removed):
            if self._sent.pop(entity_id, None) is not None:
                delta[entity_id] = None
        if delta and not self._need_full:
            self._host.queue_state(self.account, delta, full=False)
