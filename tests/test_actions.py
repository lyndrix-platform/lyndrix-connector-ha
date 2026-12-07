"""The positive list: every declared action maps to one expected Home Assistant service call; everything else is
refused before it reaches Home Assistant — and before the account connects."""

import asyncio

import pytest

from app.logic.connector import hello_payload
from app.model.actions import ACTIONS, DISPLAY_DOMAINS, DOMAINS, declared_actions
from tests.support.stack import make_stack

# (entity, action, data sent, service_data expected at Home Assistant)
VALID = [
    ("light.k", "turn_on", {}, {}),
    ("light.k", "turn_on", {"brightness_pct": 40, "color_temp_kelvin": 2700, "transition": 1.5}, None),
    ("light.k", "turn_on", {"rgb_color": [255, 0, 10]}, None),
    ("light.k", "turn_off", {"transition": 2}, None),
    ("light.k", "toggle", {}, {}),
    ("switch.s", "turn_on", {}, {}),
    ("switch.s", "turn_off", {}, {}),
    ("switch.s", "toggle", {}, {}),
    ("input_boolean.b", "turn_on", {}, {}),
    ("fan.f", "toggle", {}, {}),
    ("cover.c", "open_cover", {}, {}),
    ("cover.c", "close_cover", {}, {}),
    ("cover.c", "stop_cover", {}, {}),
    ("cover.c", "set_cover_position", {"position": 0}, None),
    ("cover.c", "set_cover_position", {"position": 100.0}, {"position": 100}),
    ("input_select.i", "select_option", {"option": "Eco"}, None),
    ("select.s", "select_option", {"option": "a" * 64}, None),
    ("climate.c", "set_temperature", {"temperature": 21.5}, None),
    ("climate.c", "set_temperature", {"temperature": 5}, {"temperature": 5.0}),
    ("scene.sc", "turn_on", {}, {}),
    ("script.sr", "turn_on", {}, {}),
    ("media_player.m", "media_play", {}, {}),
    ("media_player.m", "media_pause", {}, {}),
    ("media_player.m", "media_play_pause", {}, {}),
    ("media_player.m", "media_next_track", {}, {}),
    ("media_player.m", "media_previous_track", {}, {}),
    ("media_player.m", "media_stop", {}, {}),
    ("media_player.m", "turn_on", {}, {}),
    ("media_player.m", "turn_off", {}, {}),
    ("media_player.m", "volume_set", {"volume_level": 0.3}, None),
    ("vacuum.v", "start", {}, {}),
    ("vacuum.v", "pause", {}, {}),
    ("vacuum.v", "stop", {}, {}),
    ("vacuum.v", "return_to_base", {}, {}),
]

# Refused: (entity, action, data)
REFUSED = [
    ("light.k", "turn_on", {"brightness_pct": 0}),
    ("light.k", "turn_on", {"brightness_pct": 101}),
    ("light.k", "turn_on", {"brightness_pct": 50.5}),
    ("light.k", "turn_on", {"brightness_pct": True}),
    ("light.k", "turn_on", {"brightness_pct": "50"}),
    ("light.k", "turn_on", {"brightness_pct": float("nan")}),
    ("light.k", "turn_on", {"color_temp_kelvin": 100}),
    ("light.k", "turn_on", {"rgb_color": [256, 0, 0]}),
    ("light.k", "turn_on", {"rgb_color": [1, 2]}),
    ("light.k", "turn_on", {"rgb_color": [True, 0, 0]}),
    ("light.k", "turn_on", {"transition": 11}),
    ("light.k", "turn_on", {"effect": "colorloop"}),  # a real HA parameter, but not on the list
    ("light.k", "turn_off", {"brightness_pct": 5}),
    ("light.k", "toggle", {"x": 1}),
    ("light.k", "turn_on", [1, 2]),
    ("cover.c", "set_cover_position", {}),
    ("cover.c", "set_cover_position", {"position": 101}),
    ("cover.c", "set_cover_position", {"position": -1}),
    ("input_select.i", "select_option", {}),
    ("input_select.i", "select_option", {"option": ""}),
    ("input_select.i", "select_option", {"option": "a" * 65}),
    ("input_select.i", "select_option", {"option": "line\nbreak"}),
    ("input_select.i", "select_option", {"option": 5}),
    ("climate.c", "set_temperature", {"temperature": 4.9}),
    ("climate.c", "set_temperature", {"temperature": 30.1}),
    ("climate.c", "set_temperature", {"temperature": float("inf")}),
    ("climate.c", "set_temperature", {"temperature": 20, "hvac_mode": "heat"}),
    ("climate.c", "set_hvac_mode", {"hvac_mode": "off"}),
    ("media_player.m", "volume_set", {"volume_level": 1.1}),
    ("media_player.m", "play_media", {"media_content_id": "x", "media_content_type": "music"}),
    # services that exist in Home Assistant but are not on the list
    ("light.k", "reload", {}),
    ("switch.s", "reload", {}),
    ("script.sr", "toggle", {}),
    ("script.sr", "reload", {}),
    ("scene.sc", "reload", {}),
    ("lock.front", "unlock", {}),
    ("lock.front", "lock", {}),
    ("alarm_control_panel.a", "alarm_disarm", {"code": "1234"}),
    ("sensor.power", "turn_off", {}),
    ("homeassistant.restart", "turn_on", {}),
    ("homeassistant.x", "restart", {}),
    ("automation.a", "trigger", {}),
    ("shell_command.x", "run", {}),
    ("light.k", "../homeassistant/restart", {}),
    ("light.k", "TURN_ON", {}),
    ("light.k", "", {}),
    ("light.k", None, {}),
    ("light.k", 5, {}),
    ("light.k", ["turn_on"], {}),
    # entity ids that are not entity ids
    ("Light.K", "turn_on", {}),
    ("light", "turn_on", {}),
    ("light.", "turn_on", {}),
    ("light.k/../x", "turn_on", {}),
    ("light.k\n", "turn_on", {}),
    ("light.k.l", "turn_on", {}),
    ("", "turn_on", {}),
    (None, "turn_on", {}),
    ("l" * 300 + ".k", "turn_on", {}),
]


def test_declaration_matches_the_table_and_the_domain_list():
    declared = declared_actions()
    assert set(declared) == set(ACTIONS)
    assert set(declared) <= set(DOMAINS)
    assert set(DOMAINS) == set(ACTIONS) | DISPLAY_DOMAINS
    assert hello_payload()["actions"] == declared
    # only the contract's vocabulary, numbers always bounded
    for actions in declared.values():
        for params in actions.values():
            for spec in params.values():
                assert spec["type"] in {"int", "float", "string", "rgb"}
                if spec["type"] in ("int", "float"):
                    assert isinstance(spec["min"], (int, float)) and isinstance(spec["max"], (int, float))
                if spec["type"] == "string":
                    assert 1 <= spec["max_length"] <= 1024


def test_the_list_is_what_the_wall_dashboard_allows_today():
    assert {d: sorted(a) for d, a in ACTIONS.items()} == {
        "light": ["toggle", "turn_off", "turn_on"],
        "switch": ["toggle", "turn_off", "turn_on"],
        "input_boolean": ["toggle", "turn_off", "turn_on"],
        "fan": ["toggle", "turn_off", "turn_on"],
        "cover": ["close_cover", "open_cover", "set_cover_position", "stop_cover"],
        "input_select": ["select_option"],
        "select": ["select_option"],
        "climate": ["set_temperature"],
        "scene": ["turn_on"],
        "script": ["turn_on"],
        "media_player": [
            "media_next_track",
            "media_pause",
            "media_play",
            "media_play_pause",
            "media_previous_track",
            "media_stop",
            "turn_off",
            "turn_on",
            "volume_set",
        ],
        "vacuum": ["pause", "return_to_base", "start", "stop"],
    }


@pytest.fixture()
async def stack(db, ha, token):
    stack = await make_stack()
    await stack.add_account("main", ha.url, token)
    await stack.host.until(lambda: len(stack.ctx.bus.topics("dash:accounts")) >= 2)
    yield stack
    await stack.stop()


@pytest.mark.parametrize(("entity", "action", "data", "expected"), VALID)
async def test_each_action_is_one_service_call(stack, ha, entity, action, data, expected):
    ha.add(entity, "off")
    reply = await stack.host.call("main", entity, action, data)
    assert reply["ok"] is True, reply
    assert len(ha.calls) == 1
    call = ha.calls[0]
    domain = entity.split(".")[0]
    assert (call["domain"], call["service"]) == (domain, action)
    assert call["target"] == {"entity_id": entity}
    assert call["service_data"] == (data if expected is None else expected)
    assert "return_response" not in call


@pytest.mark.parametrize(("entity", "action", "data"), REFUSED)
async def test_everything_else_is_refused_before_it_reaches_home_assistant(stack, ha, entity, action, data):
    reply = await stack.host.call("main", entity, action, data)
    assert reply["ok"] is False
    assert reply["error"]["code"] in {"bad_entity", "action_not_declared", "bad_parameter"}
    assert ha.calls == [] and ha.commands == []
    assert ha.connections_opened == 0, "a refused call must not even connect the account"
    assert "connecting" not in stack.ctx.bus.phases("main")


async def test_an_unknown_account_is_refused_without_connecting(stack, ha):
    reply = await stack.host.call("nope", "light.k", "turn_on")
    assert reply["error"]["code"] == "unknown_account"
    assert ha.connections_opened == 0


async def test_requests_for_other_connectors_are_ignored(stack, ha):
    stack.ctx.bus.emit(
        "dash:call",
        {"connector": "other", "account": "main", "request_id": "r1", "entity_id": "light.k", "action": "turn_on"},
    )
    await stack.host.until(lambda: True)
    await asyncio.sleep(0.05)
    assert not stack.ctx.bus.topics("dash:call_result")


async def test_home_assistant_errors_are_coarse(stack, ha):
    ha.add("light.k", "off")
    ha.fail_calls = "service_not_found"
    reply = await stack.host.call("main", "light.k", "turn_on")
    assert reply == {
        "request_id": reply["request_id"],
        "ok": False,
        "error": {"code": "action_unavailable", "message": "Home Assistant refused the call"},
    }
    ha.fail_calls = "something_weird"
    reply = await stack.host.call("main", "light.k", "turn_on")
    assert reply["error"]["code"] == "call_failed"
    assert "error text" not in str(reply), "what Home Assistant says never travels on"
