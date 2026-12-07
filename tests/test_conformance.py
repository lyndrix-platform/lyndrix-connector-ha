"""The host's conformance suite, run against this connector with the fake Home Assistant behind it.

Needs a checkout of the host plugin: ``EDASH_HOST_PATH=/path/to/lyndrix-plugin-extended-dashboards``.
"""

from dataclasses import replace

import pytest

from tests.support import host_suite
from tests.support.ctx import FakeCtx
from tests.support.stack import FAST, make_stack

pytestmark = pytest.mark.skipif(host_suite.host_path() is None, reason=host_suite.skip_reason())

ENTITIES = ["light.kitchen_test", "sensor.power_test"]
CAP = 2


async def _run(db, ha, token, **conformance):
    conformance_mod, bus_mod, _protocol = host_suite.load()
    ha.add("light.kitchen_test", "off", brightness=0)
    ha.add("sensor.power_test", "412", unit_of_measurement="W")
    bus = bus_mod.MemoryBus()
    ctx = FakeCtx(name="connector", bus=bus.context("connector"))
    # the connector talks through the host's MemoryBus context; secrets/settings come from the stand-in
    ctx.subscribe, ctx.emit = bus.context("connector").subscribe, bus.context("connector").emit
    stack = await make_stack(ctx=ctx, start=False, tuning=replace(FAST, linger=0.3, max_connections=CAP))
    stack.service.db_ready = True
    for index in range(CAP + 1):
        await stack.add_account(f"acc{index}", ha.url, token)
    stack.connector.start()
    report = await conformance_mod.ConnectorConformance(
        bus,
        "ha",
        entities=ENTITIES,
        stop=stack.connector.stop,
        remove_entity=lambda _account, entity: ha.remove_entity(entity),
        **conformance,
    ).run()
    return report, bus


async def test_conformance_suite_passes(db, ha, token):
    report, bus = await _run(db, ha, token, linger=0.3, connection_cap=CAP)
    report.assert_ok()
    assert not bus.errors, bus.errors
    skipped = {c.name for c in report.checks if c.passed is None}
    # Personal accounts do not exist here, so exactly these are skipped.
    assert skipped == {
        "call: foreign personal account refused",
        "query: foreign personal account refused",
        "states: foreign personal account refused",
    }, skipped
    assert len(report.checks) >= 20
