"""Connection behaviour against the fake Home Assistant: login, demand, linger, reconnect, entity filter, batching."""

import asyncio
import itertools
from dataclasses import replace

import pytest

from tests.conftest import TOKEN
from tests.support.fake_ha import FakeHA
from tests.support.stack import FAST, make_stack


@pytest.fixture()
async def stack(db, ha, token):
    stack = await make_stack()
    await stack.add_account("main", ha.url, token)
    await stack.host.until(lambda: len(stack.ctx.bus.topics("dash:accounts")) >= 2)
    yield stack
    await stack.stop()


def phases(stack, account="main"):
    return stack.ctx.bus.phases(account)


async def test_no_connection_without_demand(stack, ha):
    await asyncio.sleep(0.2)
    assert ha.connections_opened == 0 and phases(stack) == []


async def test_login_and_first_full_state(stack, ha):
    ha.add("light.k", "on", brightness=180)
    ha.add("sensor.p", "412", unit_of_measurement="W")
    stack.host.want("main", ["light.k", "sensor.p"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    assert phases(stack) == ["connecting", "connected"]
    full = stack.host.full_states("main")[0]
    assert set(full["changes"]) == {"light.k", "sensor.p"}
    assert full["changes"]["light.k"]["s"] == "on" and full["changes"]["light.k"]["a"] == {"brightness": 180}
    assert set(full["changes"]["light.k"]) == {"s", "a", "lc", "lu"}
    assert ha.auth_attempts == 1


async def test_a_rejected_token_is_reported_once_and_not_retried(stack, ha):
    await stack.service.accounts.put("main", {"token": "wrong-token-dummy"})
    stack.ctx.bus.history.clear()
    stack.host.want("main", ["light.k"])
    await stack.host.until(lambda: "auth_failed" in phases(stack))
    status = next(p for p in stack.ctx.bus.topics("dash:status") if p["phase"] == "auth_failed")
    assert status["error"] == "Token abgelehnt" and "wrong-token" not in str(status)
    attempts = ha.auth_attempts
    assert attempts == 1
    # within the hold: repeated wants and calls neither retry nor re-report
    for _ in range(5):
        stack.host.want("main", ["light.k", "light.l"])
        reply = await stack.host.call("main", "light.k", "turn_on")
        assert reply["error"]["code"] == "not_connected"
    await asyncio.sleep(0.2)
    assert ha.auth_attempts == attempts, "no retry storm"
    assert phases(stack).count("auth_failed") == 1


async def test_after_the_hold_one_new_attempt_is_made(stack, ha):
    await stack.service.accounts.put("main", {"token": "wrong-token-dummy"})
    reply = await stack.host.call("main", "light.k", "turn_on")
    assert reply["error"]["code"] == "not_connected" and ha.auth_attempts == 1
    await asyncio.sleep(FAST.auth_hold + 0.1)
    reply = await stack.host.call("main", "light.k", "turn_on")
    assert reply["error"]["code"] == "not_connected"
    assert ha.auth_attempts == 2
    assert phases(stack).count("auth_failed") == 2, "a repeated report restarts the host's hold"


async def test_new_credentials_report_idle_and_work_at_once(stack, ha, token):
    await stack.service.accounts.put("main", {"token": "wrong-token-dummy"})
    assert (await stack.host.call("main", "light.k", "turn_on"))["ok"] is False
    assert phases(stack)[-1] == "auth_failed"
    await stack.service.accounts.put("main", {"token": token})
    await stack.host.until(lambda: phases(stack)[-1] == "idle")
    ha.add("light.k", "off")
    reply = await stack.host.call("main", "light.k", "turn_on")
    assert reply["ok"] is True, "the hold does not apply to new credentials"


async def test_no_token_stored_is_reported_as_rejected_credentials(stack, ha):
    await stack.service.accounts.put("main", {"token": None})
    reply = await stack.host.call("main", "light.k", "turn_on")
    assert reply["error"]["code"] == "not_connected"
    status = [p for p in stack.ctx.bus.topics("dash:status") if p["phase"] == "auth_failed"]
    assert status and status[-1]["error"] == "Kein Token hinterlegt"
    assert ha.connections_opened == 0


async def test_an_unreachable_server_answers_not_connected_and_reports_error(db, ha, token):
    stack = await make_stack(tuning=replace(FAST, connect_budget=1.0))
    await stack.add_account("main", ha.url, token)
    await ha.stop()
    reply = await stack.host.call("main", "light.k", "turn_on")
    assert reply["error"]["code"] == "not_connected"
    assert phases(stack)[-1] == "error"
    status = [p for p in stack.ctx.bus.topics("dash:status") if p["phase"] == "error"][-1]
    assert status["error"] == "Home Assistant nicht erreichbar" and "127.0.0.1" not in str(status)
    await stack.stop()


async def test_a_slow_login_hits_the_connect_budget(db, ha, token):
    ha.silent = True  # accepts the socket, never greets
    stack = await make_stack(tuning=replace(FAST, connect_budget=0.3, open_timeout=5.0))
    await stack.add_account("main", ha.url, token)
    started = asyncio.get_running_loop().time()
    reply = await stack.host.call("main", "light.k", "turn_on")
    assert reply["error"]["code"] == "not_connected"
    assert asyncio.get_running_loop().time() - started < 2.0
    await stack.stop()


async def test_one_connection_per_account_for_concurrent_requests(stack, ha):
    for i in range(5):
        ha.add(f"light.l{i}", "off")
    replies = await asyncio.gather(*(stack.host.call("main", f"light.l{i}", "turn_on") for i in range(5)))
    assert all(r["ok"] for r in replies)
    stack.host.want("main", ["light.l0"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    assert ha.connections_opened == 1 and len(ha.conns) == 1


async def test_a_call_alone_sends_no_state_and_a_later_want_sends_full(stack, ha):
    ha.add("light.k", "off")
    assert (await stack.host.call("main", "light.k", "turn_on"))["ok"]
    await asyncio.sleep(0.1)
    assert stack.host.states("main") == [], "a connection held for a call gets no dash:state"
    stack.host.want("main", ["light.k"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    assert stack.host.full_states("main")[0]["changes"]["light.k"]["s"] == "on"
    assert ha.connections_opened == 1


async def test_changes_follow_as_diffs_and_removals_as_null(stack, ha):
    ha.add("light.k", "off", brightness=1, color="red")
    stack.host.want("main", ["light.k"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    ha.set_state("light.k", "on", brightness=200)
    await stack.host.until(lambda: any(not p["full"] for p in stack.host.states("main")))
    diff = [p for p in stack.host.states("main") if not p["full"]][-1]["changes"]["light.k"]
    assert diff["s"] == "on" and diff["a"] == {"brightness": 200, "color": "red"}
    ha.remove_attribute("light.k", "color")
    await stack.host.until(
        lambda: "color" not in stack.host.states("main")[-1]["changes"].get("light.k", {"a": {"color": 1}})["a"]
    )
    ha.remove_entity("light.k")
    await stack.host.until(lambda: stack.host.states("main")[-1]["changes"] == {"light.k": None})
    ha.set_state("light.k", "on")  # it comes back
    await stack.host.until(lambda: stack.host.states("main")[-1]["changes"].get("light.k"))


async def test_unavailable_passes_through(stack, ha):
    ha.add("sensor.p", "5")
    stack.host.want("main", ["sensor.p"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    ha.set_state("sensor.p", "unavailable")
    await stack.host.until(
        lambda: stack.host.states("main")[-1]["changes"].get("sensor.p", {}).get("s") == "unavailable"
    )


async def test_home_assistant_is_subscribed_with_exactly_the_wanted_entities(stack, ha):
    for name in ("a", "b", "c"):
        ha.add(f"light.{name}", "off")
    stack.host.want("main", ["light.a", "light.b"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    assert ha.subscriptions() == [{"light.a", "light.b"}]
    subscribe = [c for c in ha.commands if c["type"] == "subscribe_entities"]
    assert subscribe[0]["entity_ids"] == ["light.a", "light.b"], "a filter, never the whole instance"
    stack.host.want("main", ["light.a", "light.b", "light.c"])
    await stack.host.until(lambda: ha.subscriptions() == [{"light.a", "light.b", "light.c"}])
    stack.host.want("main", ["light.c"])
    await stack.host.until(lambda: ha.subscriptions() == [{"light.c"}])
    assert len(ha.subscriptions()) == 1, "the superseded subscription is cancelled"


async def test_states_for_unwanted_entities_never_reach_the_bus_even_if_home_assistant_sends_them(stack, ha):
    ha.ignore_filter = True  # a Home Assistant that does not honour the filter, and pushes everything
    ha.add("light.wanted", "off")
    ha.add("light.secret", "on", friendly_name="not for you")
    stack.host.want("main", ["light.wanted"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    ha.set_state("light.secret", "off")
    ha.set_state("light.new_unwanted", "on")
    ha.set_state("light.wanted", "on")
    await stack.host.until(lambda: stack.host.states("main")[-1]["changes"].get("light.wanted"))
    seen = {e for p in stack.host.states("main") for e in p["changes"]}
    assert seen == {"light.wanted"}
    assert "not for you" not in str(stack.ctx.bus.history)


async def test_adding_entities_to_the_want_sends_only_the_new_ones(stack, ha):
    ha.add("light.a", "off")
    ha.add("light.b", "on")
    stack.host.want("main", ["light.a"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    stack.host.want("main", ["light.a", "light.b"])
    await stack.host.until(lambda: any(not p["full"] for p in stack.host.states("main")))
    added = next(p for p in stack.host.states("main") if not p["full"])
    assert set(added["changes"]) == {"light.b"}
    assert len(stack.host.full_states("main")) == 1


async def test_nothing_is_sent_for_an_empty_want(stack, ha):
    ha.add("light.a", "off")
    stack.host.want("main", ["light.a"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    stack.host.want("main", [])
    await asyncio.sleep(0.05)
    count = len(stack.host.states("main"))
    ha.set_state("light.a", "on")
    await asyncio.sleep(0.15)
    assert len(stack.host.states("main")) == count


async def test_linger_counts_from_the_later_of_empty_want_and_last_call(stack, ha):
    ha.add("light.a", "off")
    stack.host.want("main", ["light.a"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    stack.host.want("main", [])
    await asyncio.sleep(FAST.linger * 0.6)
    assert (await stack.host.call("main", "light.a", "toggle"))["ok"]  # a call during the linger
    await asyncio.sleep(FAST.linger * 0.6)
    assert phases(stack)[-1] == "connected", "the call restarted the linger"
    await stack.host.until(lambda: phases(stack)[-1] == "idle", timeout=2)
    assert ha.conns == [] or len(ha.conns) == 0


async def test_a_new_want_cancels_the_linger(stack, ha):
    ha.add("light.a", "off")
    stack.host.want("main", ["light.a"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    stack.host.want("main", [])
    await asyncio.sleep(FAST.linger * 0.5)
    stack.host.want("main", ["light.a"])
    await stack.host.until(lambda: len(stack.host.full_states("main")) == 2, timeout=2)
    await asyncio.sleep(FAST.linger)
    assert phases(stack)[-1] == "connected" and ha.connections_opened == 1


async def test_a_dropped_connection_reconnects_and_sends_full_again(stack, ha):
    ha.add("light.a", "off")
    stack.host.want("main", ["light.a"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    await ha.drop_all()
    ha.set_state("light.a", "on")  # changes while we were away
    await stack.host.until(lambda: len(stack.host.full_states("main")) == 2, timeout=3)
    assert stack.host.full_states("main")[1]["changes"]["light.a"]["s"] == "on"
    assert "error" in phases(stack) and phases(stack)[-1] == "connected"
    assert ha.connections_opened == 2
    assert ha.subscriptions() == [{"light.a"}]


async def test_reconnect_backs_off_instead_of_hammering(db, ha, token):
    stack = await make_stack(tuning=replace(FAST, backoff_start=0.1, backoff_max=0.4, open_timeout=0.5))
    await stack.add_account("main", ha.url, token)
    ha.add("light.a", "off")
    stack.host.want("main", ["light.a"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    ha.greeting = None  # from now on every login attempt fails (no greeting)
    await ha.drop_all()
    before = ha.connections_opened
    await asyncio.sleep(2.0)
    attempts = ha.connections_opened - before
    assert 3 <= attempts <= 12, attempts  # delays 0.1 → 0.2 → 0.4 (+ jitter), not a tight loop
    ha.greeting = {"type": "auth_required"}
    await stack.host.until(lambda: len(stack.host.full_states("main")) == 2, timeout=3)
    await stack.stop()


async def test_the_connection_cap(db, ha, token):
    stack = await make_stack(tuning=replace(FAST, max_connections=2))
    for name in ("a", "b", "c"):
        await stack.add_account(name, ha.url, token)
    ha.add("light.x", "off")
    for name in ("a", "b"):
        stack.host.want(name, ["light.x"])
    await stack.host.until(lambda: stack.host.full_states("a") and stack.host.full_states("b"))
    reply = await stack.host.call("c", "light.x", "turn_on")
    assert reply["error"]["code"] == "not_connected"
    status = [p for p in stack.ctx.bus.topics("dash:status") if p["account"] == "c"][-1]
    assert status["phase"] == "error" and status["error"] == "Zu viele Verbindungen"
    assert ha.calls == []
    stack.host.want("a", [])
    await stack.host.until(lambda: stack.ctx.bus.phases("a")[-1] == "idle")
    assert (await stack.host.call("c", "light.x", "turn_on"))["ok"], "a freed slot is usable"
    await stack.stop()


async def test_state_messages_are_batched_at_most_every_100_ms(db, ha, token):
    stack = await make_stack(tuning=replace(FAST, batch_interval=0.1))
    await stack.add_account("main", ha.url, token)
    ha.add("sensor.p", "0")
    stack.host.want("main", ["sensor.p"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    loop = asyncio.get_running_loop()
    stamps = []
    stack.ctx.bus.subscribers.setdefault("dash:state", []).append(lambda p: stamps.append(loop.time()))
    start = loop.time()
    for i in range(1, 41):
        ha.set_state("sensor.p", str(i))
        await asyncio.sleep(0.01)
    await stack.host.until(lambda: stack.host.states("main")[-1]["changes"].get("sensor.p", {}).get("s") == "40")
    duration = loop.time() - start
    assert len(stamps) <= duration / 0.1 + 2, (len(stamps), duration)
    assert all(b - a >= 0.08 for a, b in itertools.pairwise(stamps))
    await stack.stop()


async def test_the_default_token_constant_matches_the_fake():
    assert FakeHA(tokens={TOKEN}).tokens == {TOKEN}


async def test_an_unreadable_secret_store_is_not_a_rejected_token(stack, ha, token):
    """Vault away (boot, seal): the account has a token but the store answers nothing. Retried, no auth_failed hold."""
    ha.add("light.a", "off")
    stack.ctx.secret_store_down = True
    stack.host.want("main", ["light.a"])
    await stack.host.until(lambda: phases(stack)[-1:] == ["error"])
    status = [p for p in stack.ctx.bus.topics("dash:status") if p["phase"] == "error"][-1]
    assert status["error"] == "Zugangsdaten nicht lesbar"
    assert "auth_failed" not in phases(stack) and ha.connections_opened == 0
    reply = await stack.host.call("main", "light.a", "turn_on")
    assert reply["error"]["code"] == "not_connected"
    stack.ctx.secret_store_down = False
    await stack.host.until(lambda: stack.host.full_states("main"), timeout=4)
    assert phases(stack)[-1] == "connected"
