"""The ``dash:query`` kinds: ``history``, ``calendar``, ``todo``, ``image``, ``registries``, ``states``.

Every kind is its own fixed Home Assistant request with parameters checked
here (``parse_query``, before the account connects). There is no way to pass an
arbitrary command, service or URL through: the entity id is checked against the
entity-id pattern *and* the domain the kind needs, and everything that goes to
Home Assistant is built from those validated values.

Replies are shaped for the host's limits (20 000 values, 512 KiB, ``states``
64 KiB, images 2 MiB): lists are capped, strings clipped, an image is checked
by its first bytes — never by what Home Assistant says its type is — and SVG
(or anything that is not PNG, JPEG, GIF or WebP) is refused.
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from ..model import limits
from ..model.actions import DOMAINS
from ..model.states import epoch, state_string
from . import ha_client
from .ha_client import HAError, HASession


class QueryError(Exception):
    """A query is refused or failed. ``code`` matches ``^[a-z0-9_]{1,40}$``, ``message`` is short and safe."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ParsedQuery:
    kind: str
    entity_id: str | None = None
    entity_ids: tuple[str, ...] = ()
    start: float = 0.0
    end: float = 0.0


KINDS = frozenset({"history", "calendar", "todo", "image", "registries", "states"})


def _number(params: dict[str, Any], key: str) -> float:
    value = params.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise QueryError("bad_parameter", f"{key} must be epoch seconds")
    return float(value)


def _entity(params: dict[str, Any], domain: str | None) -> str:
    entity_id = params.get("entity_id")
    if not limits.valid_entity_id(entity_id):
        raise QueryError("bad_entity", "entity id is malformed")
    assert isinstance(entity_id, str)
    if domain is not None and not entity_id.startswith(domain + "."):
        raise QueryError("bad_entity", f"this query needs a {domain} entity")
    return entity_id


def _exactly(params: dict[str, Any], keys: set[str]) -> None:
    if set(params) != keys:
        raise QueryError("bad_parameter", f"this query takes exactly: {', '.join(sorted(keys)) or 'no parameters'}")


def parse_query(kind: Any, params: Any) -> ParsedQuery:
    """The connector's own check of a query (the host checked first). Raises ``QueryError``."""
    if kind not in KINDS:
        raise QueryError("bad_query", "unknown query kind")
    if not isinstance(params, dict):
        raise QueryError("bad_parameter", "params must be an object")
    if kind == "registries":
        _exactly(params, set())
        return ParsedQuery(kind)
    if kind == "states":
        _exactly(params, {"entity_ids"})
        ids = params["entity_ids"]
        if not isinstance(ids, list) or not 0 < len(ids) <= limits.MAX_STATES_PER_QUERY:
            raise QueryError("bad_parameter", f"states takes 1-{limits.MAX_STATES_PER_QUERY} entity ids")
        if not all(limits.valid_entity_id(item) for item in ids):
            raise QueryError("bad_entity", "entity id is malformed")
        if len(set(ids)) != len(ids):
            raise QueryError("bad_parameter", "states takes every entity id once")
        return ParsedQuery(kind, entity_ids=tuple(ids))
    if kind in ("todo", "image"):
        _exactly(params, {"entity_id"})
        return ParsedQuery(kind, entity_id=_entity(params, kind))
    _exactly(params, {"entity_id", "from", "to"})
    entity_id = _entity(params, "calendar" if kind == "calendar" else None)
    start, end = _number(params, "from"), _number(params, "to")
    span = limits.MAX_CALENDAR_SPAN_SECONDS if kind == "calendar" else limits.MAX_HISTORY_SPAN_SECONDS
    if not start < end <= start + span:
        raise QueryError("bad_parameter", f"from must be before to, at most {span // 86_400} days apart")
    return ParsedQuery(kind, entity_id=entity_id, start=start, end=end)


def _clip(value: Any, length: int) -> str:
    return "" if value is None else str(value)[:length]


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def _failure(exc: HAError) -> QueryError:
    if isinstance(exc, (ha_client.ConnectionLost, ha_client.Unreachable)):
        return QueryError("not_connected", "the connection to Home Assistant was lost")
    if isinstance(exc, ha_client.CommandTimeout):
        return QueryError("timeout", "Home Assistant did not answer in time")
    return QueryError(
        exc.code if exc.code.replace("_", "").isalnum() else "query_failed", "Home Assistant refused the request"
    )


async def run_query(session: HASession, base_url: str, token: str, verify_tls: bool, query: ParsedQuery) -> Any:
    """Answer one parsed query on a connected session. Raises ``QueryError``."""
    try:
        if query.kind == "history":
            return await _history(session, query)
        if query.kind == "calendar":
            return await _calendar(session, query)
        if query.kind == "todo":
            return await _todo(session, query)
        if query.kind == "registries":
            return await _registries(session)
        if query.kind == "image":
            return await _image(base_url, token, verify_tls, query)
        return await _states(base_url, token, verify_tls, query)
    except HAError as exc:
        raise _failure(exc) from None


# ── history ──────────────────────────────────────────────────────────────────


async def _history(session: HASession, query: ParsedQuery) -> list[dict[str, Any]]:
    assert query.entity_id is not None
    result = await session.command(
        {
            "type": "history/history_during_period",
            "start_time": _iso(query.start),
            "end_time": _iso(query.end),
            "entity_ids": [query.entity_id],
            "include_start_time_state": True,
            "significant_changes_only": False,
            "minimal_response": True,
            "no_attributes": True,
        }
    )
    rows = result.get(query.entity_id) if isinstance(result, dict) else None
    points: list[dict[str, Any]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        # Home Assistant's compressed rows: s = state, lc = last changed, lu = last updated.
        stamp = epoch(row.get("lc")) if row.get("lc") is not None else epoch(row.get("lu"))
        if stamp is None:
            continue
        points.append({"s": state_string(row.get("s")), "lc": stamp})
        if len(points) >= limits.MAX_HISTORY_POINTS:
            break
    return points


# ── calendar and todo (read-only services that return a response) ─────────────


async def _service_response(session: HASession, domain: str, service: str, data: dict[str, Any], entity_id: str) -> Any:
    result = await session.command(
        {
            "type": "call_service",
            "domain": domain,
            "service": service,
            "service_data": data,
            "target": {"entity_id": entity_id},
            "return_response": True,
        }
    )
    response = result.get("response") if isinstance(result, dict) else None
    entry = response.get(entity_id) if isinstance(response, dict) else None
    return entry if isinstance(entry, dict) else {}


def _day_start(value: str) -> float | None:
    try:
        return datetime.fromisoformat(value).replace(tzinfo=UTC).timestamp()
    except ValueError:
        return None


def _when(raw: Any) -> tuple[float | None, bool, str | None]:
    """(epoch seconds, all_day, date text) of a calendar start/end. All-day events carry a plain date."""
    if not isinstance(raw, str) or not raw:
        return None, False, None
    if "T" not in raw:
        return _day_start(raw), True, raw[:10]
    return epoch(raw), False, None


async def _calendar(session: HASession, query: ParsedQuery) -> list[dict[str, Any]]:
    assert query.entity_id is not None
    entry = await _service_response(
        session,
        "calendar",
        "get_events",
        {"start_date_time": _iso(query.start), "end_date_time": _iso(query.end)},
        query.entity_id,
    )
    events: list[dict[str, Any]] = []
    for raw in entry.get("events") or []:
        if not isinstance(raw, dict):
            continue
        start, all_day, start_date = _when(raw.get("start"))
        end, _end_all_day, end_date = _when(raw.get("end"))
        if start is None:
            continue
        item: dict[str, Any] = {
            "summary": _clip(raw.get("summary"), 200),
            "start": start,
            "end": end if end is not None else start,
            "all_day": all_day,
        }
        if all_day:
            item["start_date"], item["end_date"] = start_date, end_date or start_date
        if raw.get("location"):
            item["location"] = _clip(raw["location"], 200)
        events.append(item)
    events.sort(key=lambda item: (item["start"], item["summary"]))
    return events[: limits.MAX_CALENDAR_EVENTS]


async def _todo(session: HASession, query: ParsedQuery) -> list[dict[str, Any]]:
    assert query.entity_id is not None
    entry = await _service_response(
        session, "todo", "get_items", {"status": ["needs_action", "completed"]}, query.entity_id
    )
    items: list[dict[str, Any]] = []
    for raw in entry.get("items") or []:
        if not isinstance(raw, dict) or not raw.get("summary"):
            continue
        item: dict[str, Any] = {
            "summary": _clip(raw["summary"], 200),
            "uid": _clip(raw.get("uid"), 100),
            "status": "completed" if raw.get("status") == "completed" else "needs_action",
        }
        if raw.get("due"):
            item["due"] = _clip(raw["due"], 40)
        if raw.get("description"):
            item["description"] = _clip(raw["description"], 500)
        items.append(item)
    # Open items first: a long list of finished ones must not push the ones still to do out of the cap.
    items.sort(key=lambda item: item["status"] == "completed")
    return items[: limits.MAX_TODO_ITEMS]


# ── registries ───────────────────────────────────────────────────────────────


def _list(value: Any, cap: int) -> tuple[list[dict[str, Any]], bool]:
    rows = [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []
    return rows[:cap], len(rows) > cap


async def _registries(session: HASession) -> dict[str, Any]:
    areas, areas_cut = _list(await session.command({"type": "config/area_registry/list"}), limits.MAX_REGISTRY_AREAS)
    devices, devices_cut = _list(
        await session.command({"type": "config/device_registry/list"}), limits.MAX_REGISTRY_DEVICES
    )
    # Disabled entities and domains no dashboard card can show are dropped *before* the cap: on a real instance
    # they are a large share of the registry and would otherwise push usable entities out of it.
    raw_entities = await session.command({"type": "config/entity_registry/list"})
    usable = [
        e
        for e in (raw_entities if isinstance(raw_entities, list) else [])
        if isinstance(e, dict)
        and limits.valid_entity_id(e.get("entity_id"))
        and e["entity_id"].split(".", 1)[0] in DOMAINS
        and not e.get("disabled_by")
    ]
    entities, entities_cut = _list(usable, limits.MAX_REGISTRY_ENTITIES)
    return {
        "areas": [{"id": _clip(a.get("area_id"), 100), "name": _clip(a.get("name"), 120)} for a in areas],
        "devices": [
            {
                "id": _clip(d.get("id"), 100),
                "name": _clip(d.get("name_by_user") or d.get("name"), 120),
                "area_id": d.get("area_id") if isinstance(d.get("area_id"), str) else None,
            }
            for d in devices
        ],
        "entities": [
            {
                "entity_id": _clip(e.get("entity_id"), limits.MAX_ENTITY_ID),
                "name": _clip(e.get("name") or e.get("original_name"), 120),
                "area_id": e.get("area_id") if isinstance(e.get("area_id"), str) else None,
                "device_id": e.get("device_id") if isinstance(e.get("device_id"), str) else None,
                "platform": _clip(e.get("platform"), 60),
            }
            for e in entities
        ],
        "truncated": areas_cut or devices_cut or entities_cut,
    }


# ── image ────────────────────────────────────────────────────────────────────

_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def sniff_image(body: bytes) -> str | None:
    """The content type by the first bytes: PNG, JPEG, GIF or WebP, nothing else (SVG is text and never matches)."""
    for signature, content_type in _SIGNATURES:
        if body.startswith(signature):
            return content_type
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "image/webp"
    return None


async def _image(base_url: str, token: str, verify_tls: bool, query: ParsedQuery) -> dict[str, str]:
    assert query.entity_id is not None
    reply = await ha_client.rest_get(
        base_url,
        ha_client.image_path(query.entity_id),
        token,
        verify_tls=verify_tls,
        max_bytes=limits.MAX_IMAGE_BYTES + 1,
    )
    if reply.status == 404:
        raise QueryError("not_found", "no such picture")
    if reply.status != 200 or not reply.body:
        raise QueryError("image_unavailable", "the picture could not be loaded")
    if len(reply.body) > limits.MAX_IMAGE_BYTES:
        raise QueryError("image_too_large", "the picture is larger than 2 MiB")
    content_type = sniff_image(reply.body)
    if content_type is None:
        raise QueryError("image_type_not_allowed", "only PNG, JPEG, GIF and WebP pictures are passed on")
    return {"content_type": content_type, "data": base64.b64encode(reply.body).decode("ascii")}


# ── states ───────────────────────────────────────────────────────────────────


async def _one_state(base_url: str, token: str, verify_tls: bool, entity_id: str) -> tuple[str, dict[str, Any] | None]:
    reply = await ha_client.rest_get(
        base_url, ha_client.state_path(entity_id), token, verify_tls=verify_tls, max_bytes=256 * 1024
    )
    if reply.status == 404:
        return entity_id, None  # unknown to Home Assistant: left out, the host reads that as "unknown"
    if reply.status != 200:
        raise QueryError("query_failed", "Home Assistant refused the request")
    try:
        data = json.loads(reply.body)
    except ValueError:
        raise QueryError("query_failed", "unexpected answer from Home Assistant") from None
    if not isinstance(data, dict):
        raise QueryError("query_failed", "unexpected answer from Home Assistant")
    entry: dict[str, Any] = {"s": state_string(data.get("state"))}
    stamp = epoch(data.get("last_changed"))
    if stamp is not None:
        entry["lc"] = stamp
    return entity_id, entry


async def _states(base_url: str, token: str, verify_tls: bool, query: ParsedQuery) -> dict[str, Any]:
    """``{states: {entity_id: {s, lc?}}}`` for exactly the requested ids: no attributes, nothing else."""
    results = await asyncio.gather(*(_one_state(base_url, token, verify_tls, e) for e in query.entity_ids))
    return {"states": {entity_id: entry for entity_id, entry in results if entry is not None}}


# ── Reply size ───────────────────────────────────────────────────────────────


def fit(kind: str, result: Any) -> Any:
    """Make a result fit the host's budget for its kind by dropping the tail of the longest list —
    never by cutting a value in half. Images are checked on their own."""
    if kind == "image":
        return result
    budget = limits.MAX_STATES_RESULT_CHARS if kind == "states" else limits.MAX_RESULT_CHARS
    while _size(result) > budget or _nodes(result) > limits.MAX_RESULT_NODES:
        if isinstance(result, list):
            if not result:
                break
            del result[_keep(len(result), result, kind) :]
        elif isinstance(result, dict):
            longest = max((v for v in result.values() if isinstance(v, list)), key=len, default=None)
            if not longest:
                break
            del longest[_keep(len(longest), result, kind) :]
            if "truncated" in result:
                result["truncated"] = True
        else:
            break
    return result


def _keep(length: int, result: Any, kind: str) -> int:
    """How many rows of the longest list stay: in proportion to how far over budget the whole result is (with a
    margin), at least one row fewer than before. Halving would throw away half of a result that is 5 % too big."""
    budget = limits.MAX_STATES_RESULT_CHARS if kind == "states" else limits.MAX_RESULT_CHARS
    over = max(_size(result) / budget, _nodes(result) / limits.MAX_RESULT_NODES, 1.0)
    return min(length - 1, int(length / over * 0.95))


def _size(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False))


def _nodes(value: Any) -> int:
    if isinstance(value, dict):
        return 1 + sum(_nodes(v) for v in value.values())
    if isinstance(value, list):
        return 1 + sum(_nodes(v) for v in value)
    return 1
