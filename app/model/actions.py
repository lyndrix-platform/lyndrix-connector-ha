"""The positive list: which Home Assistant services a dashboard may trigger.

Derived from what the wall dashboard allows today (``app/model/catalog.py`` of
the Extended Dashboards plugin). A domain, action or parameter that is not
named here does not exist for this connector: there is no "call any service".
Every action maps to exactly one Home Assistant service of the entity's own
domain (``light.turn_on`` for the entity ``light.kitchen``), targeted at that
one entity.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .params import ParamSpec, integer, number, rgb, text

_ON_OFF: dict[str, dict[str, ParamSpec]] = {"turn_on": {}, "turn_off": {}, "toggle": {}}

# domain → action → parameter → spec. The action name is the service name.
ACTIONS: Mapping[str, Mapping[str, Mapping[str, ParamSpec]]] = {
    "light": {
        "turn_on": {
            "brightness_pct": integer(1, 100),
            "color_temp_kelvin": integer(1500, 9000),
            "rgb_color": rgb(),
            "transition": number(0, 10),
        },
        "turn_off": {"transition": number(0, 10)},
        "toggle": {},
    },
    "switch": _ON_OFF,
    "input_boolean": _ON_OFF,
    "fan": _ON_OFF,
    "cover": {
        "open_cover": {},
        "close_cover": {},
        "stop_cover": {},
        "set_cover_position": {"position": integer(0, 100, required=True)},
    },
    "input_select": {"select_option": {"option": text(1, 64, required=True)}},
    "select": {"select_option": {"option": text(1, 64, required=True)}},
    "climate": {"set_temperature": {"temperature": number(5, 30, required=True)}},
    "scene": {"turn_on": {}},
    "script": {"turn_on": {}},
    "media_player": {
        "media_play": {},
        "media_pause": {},
        "media_play_pause": {},
        "media_next_track": {},
        "media_previous_track": {},
        "media_stop": {},
        "turn_on": {},
        "turn_off": {},
        "volume_set": {"volume_level": number(0, 1, required=True)},
    },
    "vacuum": {"start": {}, "pause": {}, "stop": {}, "return_to_base": {}},
}

# Domains that are shown only (state, history, calendar, …), never switched.
DISPLAY_DOMAINS: frozenset[str] = frozenset(
    {
        "sensor",
        "binary_sensor",
        "weather",
        "person",
        "device_tracker",
        "alarm_control_panel",
        "calendar",
        "todo",
        "sun",
        "lock",
        "image",
    }
)

DOMAINS: tuple[str, ...] = tuple(sorted(frozenset(ACTIONS) | DISPLAY_DOMAINS))


def declared_actions() -> dict[str, dict[str, dict[str, dict[str, Any]]]]:
    """``hello.actions`` as JSON."""
    return {
        domain: {action: {name: spec.to_dict() for name, spec in params.items()} for action, params in actions.items()}
        for domain, actions in ACTIONS.items()
    }


def specs_for(domain: str, action: Any) -> Mapping[str, ParamSpec] | None:
    """The parameter specs of a declared action, or ``None`` when the action is not on the list."""
    if not isinstance(action, str):
        return None
    return ACTIONS.get(domain, {}).get(action)
