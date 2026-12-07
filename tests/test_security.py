"""Security rules, each with the test that proves it: the token's path, redirects, the table, the logs."""

import json
import logging

import httpx
import pytest
from sqlalchemy import inspect, text

from app.api.router import PERM_MANAGE
from app.logic.accounts import secret_key
from tests.conftest import identity
from tests.support.api_app import build_app
from tests.support.fake_ha import FakeHA
from tests.support.stack import make_stack

GOOD = "good-token-dummy-aaaa"
BAD = "bad-token-dummy-bbbb"


def everything_visible(stack, responses):
    """All the places a token could leak to, as one string: bus payloads, API bodies."""
    return json.dumps(stack.ctx.bus.history, default=str) + "\n".join(responses)


async def test_the_token_never_leaves_the_secret_store_path(db, ha, caplog):
    caplog.set_level(logging.DEBUG)
    ha.tokens = {GOOD}
    stack = await make_stack()
    app = build_app(stack.service.accounts, identity(PERM_MANAGE, username="admin"))
    responses: list[str] = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:

        async def put(path, **payload):
            r = await api.put(path, json=payload)
            responses.append(r.text)

        await put("/accounts/good", label="Good", url=ha.url, token=GOOD)
        await put("/accounts/bad", label="Bad", url=ha.url, token=BAD)
        await put("/accounts/none", label="None", url=ha.url, token=GOOD)
        await put("/accounts/none", token=None)
        for path, payload in (("/accounts/test", {"id": "good"}), ("/accounts/test", {"id": "bad"})):
            responses.append((await api.post(path, json=payload)).text)
        responses.append((await api.get("/accounts")).text)

    ha.add("light.k", "off")
    ha.add("sensor.p", "1")
    ha.images["image.qr"] = (b"\x89PNG\r\n\x1a\n" + b"x" * 40, "image/png")
    for account in ("good", "bad", "none"):
        stack.host.want(account, ["light.k"])
        await stack.host.call(account, "light.k", "turn_on")
        await stack.host.query(account, "states", {"entity_ids": ["light.k"]})
        await stack.host.query(account, "image", {"entity_id": "image.qr"})
        await stack.host.query(account, "history", {"entity_id": "sensor.p", "from": 1, "to": 100})
    await stack.host.until(lambda: stack.host.full_states("good"))
    await ha.drop_all()
    await stack.host.until(lambda: len(stack.host.full_states("good")) >= 2, timeout=4)
    stack.host.discover()
    await stack.stop()

    # 1. the bus
    visible = everything_visible(stack, responses)
    for secret in (GOOD, BAD):
        assert secret not in visible
    # 2. the logs: message, arguments, tracebacks
    log_text = "\n".join(
        f"{r.getMessage()} {r.exc_text or ''} {r.args!r} {r.__dict__.get('exc_info')!r}" for r in caplog.records
    )
    assert caplog.records, "the run did log something"
    for secret in (GOOD, BAD):
        assert secret not in log_text
    # 3. the table
    with db.engine.connect() as connection:
        dump = json.dumps(
            [list(row) for row in connection.execute(text("SELECT * FROM ha_connector_accounts"))], default=str
        )
        columns = {c["name"] for c in inspect(db.engine).get_columns("ha_connector_accounts")}
    assert GOOD not in dump and BAD not in dump
    assert "token" not in columns and "secret" not in columns and "has_token" in columns
    # 4. the secret store is the one place it lives
    assert stack.ctx.secrets[secret_key("good")] == GOOD and stack.ctx.secrets[secret_key("bad")] == BAD
    assert stack.ctx.secrets[secret_key("none")] == ""
    # 5. and Home Assistant itself was the only peer to receive it
    assert ha.auth_attempts >= 3


async def test_a_redirect_never_carries_the_token_elsewhere(db, ha, token):
    elsewhere = FakeHA({token})
    await elsewhere.start()
    ha.redirect_to = elsewhere.url
    elsewhere.add("binary_sensor.window", "on")
    elsewhere.images["image.qr"] = (b"\x89PNG\r\n\x1a\n" + b"x" * 40, "image/png")
    stack = await make_stack()
    await stack.add_account("main", ha.url, token)
    for kind, params in (("states", {"entity_ids": ["binary_sensor.window"]}), ("image", {"entity_id": "image.qr"})):
        reply = await stack.host.query("main", kind, params)
        if kind == "states":
            assert reply["ok"] is False and reply["error"]["code"] == "query_failed"
        else:
            assert reply["ok"] is False
    assert elsewhere.http_requests == [], "the redirect was not followed, so the token went nowhere else"
    assert [p for p, _a in ha.http_requests] == ["/api/states/binary_sensor.window", "/api/image_proxy/image.qr"]
    await stack.stop()
    await elsewhere.stop()


async def test_ssl_verification_is_on_unless_the_account_says_otherwise(db, ha, token):
    stack = await make_stack()
    view = await stack.add_account("main", ha.url, token)
    assert view["verify_tls"] is True
    view = await stack.add_account("lax", ha.url, token, verify_tls=False)
    assert view["verify_tls"] is False
    await stack.stop()


async def test_ensure_tables_is_idempotent_and_runs_under_the_bootstrap_lock(db):
    from app.model import database

    db.locks.clear()
    database.ensure_tables()
    database.ensure_tables()
    assert db.locks == ["lyndrix_bootstrap", "lyndrix_bootstrap"]
    assert "ha_connector_accounts" in inspect(db.engine).get_table_names()


async def test_ensure_tables_survives_a_lost_race(db, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from app.model import database
    from app.model.models import _Base

    real = _Base.metadata.create_all
    calls = {"n": 0}

    def racing(engine, checkfirst=True):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("CREATE TABLE", {}, Exception("(1050, \"Table 'x' already exists\")"))
        return real(engine, checkfirst=checkfirst)

    monkeypatch.setattr(_Base.metadata, "create_all", racing)
    database.ensure_tables()
    assert calls["n"] == 2


@pytest.mark.parametrize("code", [1020, 1205, 1213])
def test_retryable_write_errors(code):
    from sqlalchemy.exc import OperationalError

    from app.model.database import is_retryable, retry_write

    attempts = []

    def write():
        attempts.append(1)
        if len(attempts) < 3:
            raise OperationalError("UPDATE", {}, Exception(code, "boom"))
        return "done"

    assert is_retryable(OperationalError("x", {}, Exception(code, "boom")))
    assert retry_write(write, pause=0) == "done" and len(attempts) == 3


async def test_the_websocket_library_does_not_log_frames(db, ha, token, caplog):
    """websockets logs sent frames at DEBUG, one of them carries the token: the connector pins its logger."""
    caplog.set_level(logging.DEBUG)
    stack = await make_stack()
    await stack.add_account("main", ha.url, token)
    ha.add("light.k", "off")
    assert (await stack.host.call("main", "light.k", "turn_on"))["ok"]
    await stack.stop()
    assert not [r for r in caplog.records if r.name.startswith("websockets")]
    assert token not in caplog.text
