"""Parameter specs for declared actions, and the second check of a call.

The host declares nothing for us and checks every call before it reaches the
connector; the connector checks again against its *own* declaration. A call is
rebuilt from the validated values — nothing from the request body is passed
through to Home Assistant.

The vocabulary is the contract's: ``int``, ``float``, ``bool``, ``string``,
``enum``, ``rgb``. Numbers always have bounds.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


class ParamError(ValueError):
    """A call's parameters do not match the declaration."""


@dataclass(frozen=True)
class ParamSpec:
    type: str
    required: bool = False
    min: float | None = None
    max: float | None = None
    min_length: int = 0
    max_length: int = 0
    options: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """The spec as ``dash:hello`` carries it."""
        out: dict[str, Any] = {"type": self.type, "required": self.required}
        if self.type in ("int", "float"):
            out.update(min=_plain(self.min), max=_plain(self.max))
        elif self.type == "string":
            out.update(min_length=self.min_length, max_length=self.max_length)
        elif self.type == "enum":
            out["options"] = list(self.options)
        return out


def _plain(value: float | None) -> int | float | None:
    """``1.0`` → ``1``: whole bounds read better on the wire."""
    if value is not None and float(value).is_integer():
        return int(value)
    return value


def integer(low: int, high: int, *, required: bool = False) -> ParamSpec:
    return ParamSpec("int", required, min=float(low), max=float(high))


def number(low: float, high: float, *, required: bool = False) -> ParamSpec:
    return ParamSpec("float", required, min=float(low), max=float(high))


def text(min_length: int, max_length: int, *, required: bool = False) -> ParamSpec:
    return ParamSpec("string", required, min_length=min_length, max_length=max_length)


def rgb(*, required: bool = False) -> ParamSpec:
    return ParamSpec("rgb", required)


def _is_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def validate_call(specs: Mapping[str, ParamSpec], data: Any) -> dict[str, Any]:
    """Check call data against one action's specs; return a fresh dict built
    only from validated values. Raises ``ParamError``."""
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ParamError("parameters must be an object")
    unknown = [key for key in data if key not in specs]
    if unknown:
        shown = ", ".join(sorted(str(key)[:40] for key in unknown)[:5])
        raise ParamError(f"unknown parameter(s): {shown}")
    clean: dict[str, Any] = {}
    for name, spec in specs.items():
        if name in data:
            clean[name] = _coerce(name, spec, data[name])
        elif spec.required:
            raise ParamError(f"parameter '{name}' is required")
    return clean


def _coerce(name: str, spec: ParamSpec, value: Any) -> Any:
    if spec.type == "bool":
        if not isinstance(value, bool):
            raise ParamError(f"parameter '{name}' must be true or false")
        return value
    if spec.type == "string":
        if not isinstance(value, str) or not spec.min_length <= len(value) <= spec.max_length:
            raise ParamError(f"parameter '{name}' must be text of {spec.min_length}-{spec.max_length} characters")
        if _has_control_chars(value):
            raise ParamError(f"parameter '{name}' contains control characters")
        return value
    if spec.type == "enum":
        if not isinstance(value, str) or value not in spec.options:
            raise ParamError(f"parameter '{name}' must be one of the declared options")
        return value
    if spec.type == "rgb":
        if (
            not isinstance(value, list)
            or len(value) != 3
            or any(isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 255 for v in value)
        ):
            raise ParamError(f"parameter '{name}' must be three integers 0-255")
        return [int(v) for v in value]
    if not _is_number(value):
        raise ParamError(f"parameter '{name}' must be a number")
    assert spec.min is not None and spec.max is not None
    result: int | float
    if spec.type == "int":
        if isinstance(value, float) and not value.is_integer():
            raise ParamError(f"parameter '{name}' must be a whole number")
        result = int(value)
    else:
        result = float(value)
    if not spec.min <= result <= spec.max:
        raise ParamError(f"parameter '{name}' must be between {spec.min:g} and {spec.max:g}")
    return result
