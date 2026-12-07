"""What this connector sends, read by the host's own parsers (from the checkout ``EDASH_HOST_PATH`` points at)."""

import base64
import json

import pytest

from app.logic.connector import hello_payload
from app.model.states import clean_attributes, to_wire
from tests.support import host_suite
from tests.support.stack import make_stack

pytestmark = pytest.mark.skipif(host_suite.host_path() is None, reason=host_suite.skip_reason())


@pytest.fixture()
def host():
    _conformance, _bus, protocol = host_suite.load()
    return protocol


def test_the_hello_is_valid_for_the_host(host):
    hello = host.parse_hello(json.loads(json.dumps(hello_payload())))
    assert hello.connector == "ha" and hello.account_schema.personal is False and hello.account_schema.test is True
    assert hello.ignored_capabilities == (), "every capability is one the host knows"
    assert hello.capabilities == {"state", "actions", "history", "calendar", "todo", "image", "registries"}
    assert [f.key for f in hello.account_schema.fields] == ["url", "token", "verify_tls"]
    assert {f.key: f.type for f in hello.account_schema.fields} == {
        "url": "url",
        "token": "secret",
        "verify_tls": "bool",
    }
    assert set(hello.actions) <= hello.domains


async def test_accounts_states_and_replies_are_valid_for_the_host(db, ha, token, host):
    stack = await make_stack()
    await stack.add_account("main", ha.url, token, groups=["family"], default=True)
    await stack.add_account("shed", ha.url, token)
    await stack.host.until(lambda: len(stack.ctx.bus.topics("dash:accounts")[-1]["accounts"]) == 2)
    accounts = host.parse_accounts(stack.ctx.bus.topics("dash:accounts")[-1], personal_allowed=False)
    assert [(a.id, a.scope, a.default, a.groups) for a in accounts.accounts] == [
        ("main", "shared", True, frozenset({"family"})),
        ("shed", "shared", False, frozenset()),
    ]
    ha.add("light.k", "on", brightness=3, friendly_name="K", entity_picture="/api/x?token=zzz", options=["a"] * 10)
    stack.host.want("main", ["light.k"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    batch = host.parse_state_batch(stack.host.full_states("main")[0])
    assert batch.full is True and "entity_picture" not in batch.changes["light.k"]["a"]
    ha.set_state("light.k", "off")
    await stack.host.until(lambda: stack.host.states("main")[-1]["full"] is False)
    host.parse_state_batch(stack.host.states("main")[-1])
    reply = await stack.host.call("main", "light.k", "turn_on", {"brightness_pct": 5})
    assert host.parse_reply(reply).ok is True
    reply = await stack.host.call("main", "light.k", "reload")
    parsed = host.parse_reply(reply)
    assert parsed.ok is False and parsed.error_code == "action_not_declared"
    reply = await stack.host.query("main", "states", {"entity_ids": ["light.k", "light.unknown"]})
    assert set(host.parse_states_result(host.parse_reply(reply).result, frozenset({"light.k", "light.unknown"}))) == {
        "light.k"
    }
    await stack.stop()


def test_a_hostile_attribute_blob_is_accepted_by_the_hosts_parser(host):
    attrs = {f"key{i}": {"v": ["x" * (i + 1)] * 5, "n": {"deep": [1, 2, {"z": i}]}} for i in range(500)}
    attrs.update({"huge": "x" * 50_000, "list": list(range(2000)), "deep": {"a": {"b": {"c": {"d": {"e": {"f": 1}}}}}}})
    wire = to_wire({"s": "on", "a": attrs, "lc": 1.0, "lu": 2.0})
    parsed = host.parse_entity_state(json.loads(json.dumps(wire)))
    assert parsed["a"] == wire["a"] and wire["a"]
    # the budget is used well: the hostile blob left something behind, but not the over-sized parts
    assert "huge" not in wire["a"] and "list" not in wire["a"] and "deep" not in wire["a"]
    assert clean_attributes(attrs) == wire["a"]


def _check_query_result(kind, result):
    import importlib

    calls = importlib.import_module(f"{host_suite._ALIAS}.logic.connectors.calls")
    return calls.check_query_result(kind, result)


@pytest.mark.parametrize("size", [8, 1000, 2 * 1024 * 1024])
async def test_images_pass_the_hosts_result_check(db, ha, token, host, size):
    stack = await make_stack()
    await stack.add_account("main", ha.url, token)
    ha.images["image.qr"] = (b"\x89PNG\r\n\x1a\n" + b"\x00" * (size - 8), "image/png")
    reply = await stack.host.query("main", "image", {"entity_id": "image.qr"})
    assert reply["ok"] and base64.b64decode(reply["result"]["data"], validate=True)
    assert _check_query_result("image", reply["result"])["content_type"] == "image/png"
    await stack.stop()


async def test_every_query_kind_passes_the_hosts_result_check(db, ha, token, host):
    stack = await make_stack()
    await stack.add_account("main", ha.url, token)
    ha.history["sensor.p"] = [{"s": "1", "lu": 1000.0}]
    ha.calendar_events["calendar.c"] = [{"start": "2026-12-24", "end": "2026-12-25", "summary": "x"}]
    ha.todo_items["todo.t"] = [{"summary": "Milk", "uid": "u1", "status": "needs_action"}]
    ha.registries["area"] = [{"area_id": "a", "name": "A"}]
    queries = {
        "history": {"entity_id": "sensor.p", "from": 0, "to": 3600},
        "calendar": {"entity_id": "calendar.c", "from": 0, "to": 86400},
        "todo": {"entity_id": "todo.t"},
        "registries": {},
    }
    for kind, params in queries.items():
        reply = await stack.host.query("main", kind, params)
        assert reply["ok"], reply
        assert _check_query_result(kind, host.parse_reply(reply).result) is not None
    await stack.stop()
