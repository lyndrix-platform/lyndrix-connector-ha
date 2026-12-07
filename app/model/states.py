"""Home Assistant state objects → the contract's ``{s, a, lc}``.

Attributes are passed through (the host filters per card) but within the
contract's budget, and never anything that can carry a credential. What does
not fit is *left out* — never cut in half — because the host rejects a state
that exceeds a limit as a whole.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from . import limits

# Attributes that can carry a URL with a token or a credential; never forwarded.
FORBIDDEN_ATTRIBUTES: frozenset[str] = frozenset(
    {"entity_picture", "entity_picture_local", "access_token", "token", "stream_source", "frontend_stream_type"}
)


class _Budget:
    __slots__ = ("chars", "nodes")

    def __init__(self) -> None:
        self.nodes = limits.MAX_ATTRIBUTE_NODES - 1  # the attribute object itself
        self.chars = limits.MAX_ATTRIBUTE_CHARS


def _clean(value: Any, level: int) -> tuple[Any, int, int] | None:
    """A JSON-safe copy of ``value`` with its (nodes, chars) cost, or ``None`` when it cannot be sent."""
    if value is None or isinstance(value, bool):
        return value, 1, 0
    if isinstance(value, int):
        return value, 1, 0
    if isinstance(value, float):
        return (value, 1, 0) if math.isfinite(value) else None
    if isinstance(value, str):
        return value, 1, len(value)
    if level > limits.MAX_ATTRIBUTE_NESTING:
        return None
    nodes, chars = 1, 0
    if isinstance(value, (list, tuple)):
        items: list[Any] = []
        for item in value:
            cleaned = _clean(item, level + 1)
            if cleaned is None:
                return None
            items.append(cleaned[0])
            nodes += cleaned[1]
            chars += cleaned[2]
        return items, nodes, chars
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                return None
            cleaned = _clean(item, level + 1)
            if cleaned is None:
                return None
            out[key] = cleaned[0]
            nodes += cleaned[1]
            chars += cleaned[2] + len(key)
        return out, nodes, chars
    return None


def clean_attributes(raw: Any) -> dict[str, Any]:
    """The attributes that may leave: JSON only, within the contract's key,
    depth, node and character budget; oversized or odd values are dropped."""
    if not isinstance(raw, Mapping):
        return {}
    budget = _Budget()
    out: dict[str, Any] = {}
    for key, value in raw.items():
        if len(out) >= limits.MAX_ATTRIBUTES:
            break
        if not isinstance(key, str) or not 1 <= len(key) <= limits.MAX_ATTRIBUTE_KEY or key in FORBIDDEN_ATTRIBUTES:
            continue
        cleaned = _clean(value, 2)
        if cleaned is None:
            continue
        copy, nodes, chars = cleaned
        chars += len(key)
        if nodes > budget.nodes or chars > budget.chars:
            continue
        budget.nodes -= nodes
        budget.chars -= chars
        out[key] = copy
    return out


def epoch(value: Any) -> float | None:
    """Epoch seconds from HA's float timestamps or an ISO 8601 string; ``None`` when it is neither."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) and value >= 0 else None
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return None
        stamp = parsed.timestamp()
        return stamp if stamp >= 0 else None
    return None


def state_string(value: Any) -> str:
    text = "unknown" if value is None else str(value)
    return text[: limits.MAX_STATE_STRING]


def to_wire(entry: Mapping[str, Any]) -> dict[str, Any]:
    """One cached entity (``s``, ``a``, ``lc``, ``lu`` as Home Assistant sent them) in the contract's shape."""
    lu = epoch(entry.get("lu"))
    lc = epoch(entry.get("lc"))
    wire: dict[str, Any] = {
        "s": state_string(entry.get("s")),
        "a": clean_attributes(entry.get("a")),
        "lc": lc if lc is not None else (lu if lu is not None else 0),
    }
    if lu is not None:
        wire["lu"] = lu
    return wire


def apply_diff(entry: dict[str, Any], plus: Mapping[str, Any] | None, minus: Mapping[str, Any] | None) -> None:
    """Apply a ``subscribe_entities`` diff (``{"+": …, "-": …}``) to a cached entity in place."""
    plus = plus or {}
    if "s" in plus:
        entry["s"] = plus["s"]
    attrs = dict(entry.get("a") or {})
    if isinstance(plus.get("a"), Mapping):
        attrs.update(plus["a"])
    removed = (minus or {}).get("a")
    if isinstance(removed, (list, tuple)):
        for key in removed:
            attrs.pop(key, None)
    entry["a"] = attrs
    for key in ("lc", "lu"):
        if key in plus:
            entry[key] = plus[key]
