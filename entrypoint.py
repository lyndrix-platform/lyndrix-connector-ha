"""lyndrix-connector-ha — Home Assistant connector for Extended Dashboards.

A connector plugin: it talks to the Extended Dashboards host only over the
event bus (``dash:*`` topics, see the host's ``docs/connector-contract.md``) and
has no UI of its own — the host renders the account form from ``account_schema``
and talks to this plugin's ``/accounts`` routes.

Architecture
------------
  app/model/limits.py      — every bound of the contract in one place
  app/model/params.py      — action parameter specs and the second check of a call
  app/model/actions.py     — the positive list: domains, actions, parameters
  app/model/states.py      — Home Assistant state → {s, a, lc}, attribute budget
  app/model/urls.py        — validation of the admin-entered address
  app/model/models.py      — the accounts table (metadata only; no token)
  app/model/database.py    — DDL under the core's bootstrap lock, sessions
  app/logic/repository.py  — synchronous account storage
  app/logic/accounts.py    — account rules, secret store, probe
  app/logic/ha_client.py   — websocket session, REST reads (no redirects)
  app/logic/link.py        — one account's connection: demand, linger, reconnect, state
  app/logic/queries.py     — history, calendar, todo, image, registries, states
  app/logic/connector.py   — the bus side
  app/api/router.py        — /accounts routes

Bus (in process only, never relayed except ``dash:accounts_changed``)
---------------------------------------------------------------------
  dash:discover/want/call/query ← host;  dash:hello/accounts/bye/status/state/
  call_result/query_result → host.  ``dash:accounts_changed`` goes to the other
  core instances (``cluster=True``): they re-read the accounts from the shared
  database.

Cluster
-------
``placement="any"``: every instance runs the connector and holds its own
connections, only for accounts it has demand for. Accounts are in the shared
database, the tokens in the core's secret store (Vault). Bootstrap DDL runs
under the core bootstrap lock.
"""

import time

from core.api import ModuleManifest, PluginHealthStatus, db_instance

from .app.api.router import build_router
from .app.logic.connector import EMITS, I18N_NAMESPACE, SUBSCRIBES
from .app.logic.service import ConnectorService

PLUGIN_ID = "lyndrix.connector.ha"
HOST_PLUGIN_ID = "lyndrix.plugin.extended_dashboards"

manifest = ModuleManifest(
    # id and version stay string literals: the core's installer reads both
    # statically from this file (identity check, recorded version).
    id="lyndrix.connector.ha",
    name="Home Assistant Connector",
    version="0.1.0",
    description=(
        "Delivers Home Assistant states to Extended Dashboards and runs a fixed list of actions there. "
        "Accounts (address and long-lived token) are managed from the dashboards' account page."
    ),
    author="Lyndrix",
    icon="home",
    type="PLUGIN",
    kind="connector",
    tags=["home-assistant", "dashboard"],
    min_core_version="1.13.0",
    # The host declares the contract; without it this plugin loads and stays idle.
    dependencies=[{"id": HOST_PLUGIN_ID, "version_constraint": ">=0.1.0"}],
    # Needs an account (address + token) before it does anything.
    auto_enable_on_install=False,
    repo_url="https://github.com/lyndrix-platform/lyndrix-connector-ha",
    placement="any",
    i18n_namespace=I18N_NAMESPACE,
    settings_schema=[
        {
            "key": "max_connections",
            "label": "Connections per instance",
            "kind": "int",
            "default": "20",
            "category": "Limits",
            "description": "How many Home Assistant connections one core instance holds at the same time (1-200).",
        },
        {
            "key": "linger_seconds",
            "label": "Keep a connection after the last use (seconds)",
            "kind": "int",
            "default": "60",
            "category": "Limits",
            "description": "How long an account stays connected after no dashboard needs it any more (5-3600).",
        },
    ],
    permissions={
        "subscribe": ["db:connected", "vault:ready_for_data", "plugin:settings_changed", *SUBSCRIBES],
        "emit": list(EMITS),
    },
    custom_permissions=[
        {
            "id": "accounts.manage",
            "label": "Manage Home Assistant accounts",
            "description": "Create, change, test and delete the shared Home Assistant accounts.",
            "icon": "key",
        },
    ],
    roles=[
        {
            "id": "admin",
            "label": "Home Assistant Connector Administrator",
            "permissions": [f"plugin:{PLUGIN_ID}:accounts.manage"],
            "auto_map_groups": ["INT_ADMIN"],
            "description": "Manage the shared Home Assistant accounts.",
        },
    ],
)

# One per plugin load.
_service: ConnectorService | None = None


# ── Health ────────────────────────────────────────────────────────────────────


async def health(ctx) -> PluginHealthStatus:
    """Cheap: no database query, no network. An instance without demand holds no connection, which is healthy."""
    start = time.perf_counter()
    service = _service
    if service is None:
        return PluginHealthStatus(status="unknown", details={"reason": "not_set_up"})
    if not db_instance.is_connected:
        return PluginHealthStatus(status="error", details={"reason": "db_unavailable"})
    if not service.db_ready:
        return PluginHealthStatus(status="error", details={"reason": "table_not_initialized"})
    details = service.connector.health_details()
    status = "ok"
    if details["auth_failed"]:
        status, details["reason"] = "degraded", "account_token_rejected"
    return PluginHealthStatus(status=status, details=details, latency_ms=round((time.perf_counter() - start) * 1000, 1))


# ── Setup ─────────────────────────────────────────────────────────────────────


def setup(ctx):
    global _service
    ctx.log.info("Home Assistant connector: setup started")
    _service = service = ConnectorService(ctx)
    ctx.register_routes(build_router(service.accounts))

    async def _start():
        service.connector.start()
        await service.apply_settings()

    ctx.create_task(_start(), name="connector_ha:start")

    async def _init(reason):
        await service.init_db(reason)

    if db_instance.is_connected:
        ctx.create_task(_init("DB already connected"), name="connector_ha:db_init")

    @ctx.subscribe("db:connected")
    async def _on_db_connected(payload):
        await _init("db:connected")

    @ctx.subscribe("vault:ready_for_data")
    async def _on_vault_ready(payload):
        await service.apply_settings()

    @ctx.subscribe("plugin:settings_changed")
    async def _on_settings_changed(payload):
        if isinstance(payload, dict) and payload.get("plugin_id") == PLUGIN_ID:
            await service.apply_settings()

    ctx.log.info("Home Assistant connector: setup complete")


async def teardown(ctx):
    global _service
    service, _service = _service, None
    if service is not None:
        await service.connector.stop()
