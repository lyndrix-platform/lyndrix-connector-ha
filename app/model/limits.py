"""Every bound the connector enforces, in one place.

The numbers mirror the host's connector contract (``docs/connector-contract.md``
of the Extended Dashboards plugin): what exceeds a limit there is dropped, so
this connector never sends it in the first place.
"""

from __future__ import annotations

import re

CONNECTOR_NAME = "ha"
PLUGIN_ID = "lyndrix.connector.ha"
HOST_PLUGIN_ID = "lyndrix.plugin.extended_dashboards"

# ── Identifiers ──────────────────────────────────────────────────────────────

ENTITY_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z0-9_]+$")
MAX_ENTITY_ID = 255
ACCOUNT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
RESERVED_ACCOUNT_IDS = frozenset({"me", "default"})
MAX_LABEL = 80
MAX_GROUPS = 64
MAX_GROUP_NAME = 128

# ── Account fields ───────────────────────────────────────────────────────────

MAX_URL = 2048
MAX_TOKEN = 4096

# ── State ────────────────────────────────────────────────────────────────────

MAX_STATE_STRING = 255
MAX_ATTRIBUTES = 64
MAX_ATTRIBUTE_KEY = 64
MAX_ATTRIBUTE_NESTING = 5  # containers deep, counting the attribute object itself
MAX_ATTRIBUTE_NODES = 512
MAX_ATTRIBUTE_CHARS = 16_384
MAX_ENTITIES_PER_ACCOUNT = 2000
BATCH_INTERVAL_SECONDS = 0.1

# ── Calls and queries ────────────────────────────────────────────────────────

CONNECT_BUDGET_SECONDS = 15.0
COMMAND_TIMEOUT_SECONDS = 10.0
CONNECTION_LINGER_SECONDS = 60.0
MAX_CONNECTIONS = 20
AUTH_RETRY_HOLD_SECONDS = 60.0  # after a rejected token: no new attempt before this passed

MAX_ERROR_TEXT = 200
MAX_RESULT_CHARS = 512 * 1024
MAX_RESULT_NODES = 20_000
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_HTTP_BODY_BYTES = MAX_IMAGE_BYTES + 1
MAX_HISTORY_SPAN_SECONDS = 7 * 86_400
MAX_CALENDAR_SPAN_SECONDS = 62 * 86_400
MAX_STATES_PER_QUERY = 50
MAX_STATES_RESULT_CHARS = 64 * 1024
MAX_HISTORY_POINTS = 5000
MAX_CALENDAR_EVENTS = 500
MAX_TODO_ITEMS = 200
MAX_REGISTRY_ENTITIES = 1500
MAX_REGISTRY_DEVICES = 1000
MAX_REGISTRY_AREAS = 200

# A websocket message from Home Assistant larger than this is refused.
MAX_WS_MESSAGE_BYTES = 8 * 1024 * 1024


def valid_entity_id(value: object) -> bool:
    return isinstance(value, str) and len(value) <= MAX_ENTITY_ID and ENTITY_RE.fullmatch(value) is not None
