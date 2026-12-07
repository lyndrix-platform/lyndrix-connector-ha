"""``POST /accounts/test``: one login with a short timeout, a coarse answer, never the upstream body."""

import json

import httpx
import pytest

from app.api.router import PERM_MANAGE
from tests.conftest import identity
from tests.support.api_app import build_app
from tests.support.fake_ha import FakeHA
from tests.support.stack import make_stack

SECRET = "probe-token-dummy"


@pytest.fixture()
async def api(db):
    stack = await make_stack()
    app = build_app(stack.service.accounts, identity(PERM_MANAGE, username="admin"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        client.stack = stack  # type: ignore[attr-defined]
        yield client
    await stack.stop()


async def test_ok(api, ha, token):
    r = await api.post("/accounts/test", json={"url": ha.url, "token": token})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert ha.auth_attempts == 1 and ha.commands == [], "one login, nothing else"


async def test_auth_failed(api, ha):
    r = await api.post("/accounts/test", json={"url": ha.url, "token": "wrong-token-dummy"})
    assert r.json() == {"ok": False, "error": "auth_failed"}
    assert ha.auth_attempts == 1 and "wrong-token-dummy" not in r.text


async def test_unreachable(api, ha, token):
    url = ha.url
    await ha.stop()
    r = await api.post("/accounts/test", json={"url": url, "token": token})
    assert r.json() == {"ok": False, "error": "unreachable"}


async def test_unreachable_on_a_silent_server_within_the_timeout(api, ha, token, monkeypatch):
    from app.logic import ha_client

    real = ha_client.probe

    async def quick(url, tok, **kw):
        return await real(url, tok, **{**kw, "timeout": 0.3})

    monkeypatch.setattr(ha_client, "probe", quick)
    ha.silent = True
    r = await api.post("/accounts/test", json={"url": ha.url, "token": token})
    assert r.json()["ok"] is False and r.json()["error"] in {"unreachable", "not_home_assistant"}


@pytest.mark.parametrize(
    "greeting",
    [
        {"type": "hello", "message": "SECRET UPSTREAM TEXT"},
        {"type": "auth_required_but_not", "x": "SECRET UPSTREAM TEXT"},
        {"unexpected": "SECRET UPSTREAM TEXT"},
    ],
)
async def test_not_home_assistant(api, ha, token, greeting):
    ha.greeting = greeting
    r = await api.post("/accounts/test", json={"url": ha.url, "token": token})
    assert r.json() == {"ok": False, "error": "not_home_assistant"}
    assert "SECRET" not in r.text


async def test_a_plain_web_server_is_not_home_assistant(api, token):
    import asyncio

    async def serve(reader, writer):
        await reader.read(1024)
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Length: 24\r\nContent-Type: text/plain\r\n\r\nUPSTREAM BODY NOT TO SEE"
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        r = await api.post("/accounts/test", json={"url": f"http://127.0.0.1:{port}", "token": token})
    finally:
        server.close()
    assert r.json() == {"ok": False, "error": "not_home_assistant"} and "UPSTREAM" not in r.text


async def test_missing_secret_fields_come_from_the_stored_account(api, ha, token):
    await api.put("/accounts/house", json={"label": "House", "url": ha.url, "token": token})
    assert (await api.post("/accounts/test", json={"id": "house"})).json() == {"ok": True}
    # a changed address is probed with the stored token, nothing is saved
    other = FakeHA({token})
    await other.start()
    try:
        r = await api.post("/accounts/test", json={"id": "house", "url": other.url})
        assert r.json() == {"ok": True} and other.auth_attempts == 1
    finally:
        await other.stop()
    stored = (await api.get("/accounts")).json()["accounts"][0]
    assert stored["url"] == ha.url
    # a wrong token typed into the form overrides the stored one for the probe only
    r = await api.post("/accounts/test", json={"id": "house", "token": "typed-wrong-dummy"})
    assert r.json() == {"ok": False, "error": "auth_failed"}
    assert api.stack.ctx.secrets["ha_account_token.house"] == token


@pytest.mark.parametrize(
    ("payload", "status", "code", "field"),
    [
        ({"token": SECRET}, 422, "required", "url"),
        ({"url": "https://ha.example"}, 422, "required", "token"),
        ({"url": "https://u:p@ha.example", "token": SECRET}, 422, "invalid_url", "url"),
        ({"url": "https://ha.example", "token": SECRET, "x": 1}, 422, "unknown_field", "x"),
        ({"id": "ghost"}, 404, "unknown_account", "id"),
        ({"id": "house", "url": "https://ha.example"}, 422, "required", "token"),
    ],
)
async def test_errors(api, payload, status, code, field):
    await api.put("/accounts/house", json={"label": "H", "url": "https://ha.example", "token": SECRET})
    api.stack.ctx.secrets["ha_account_token.house"] = ""
    r = await api.post("/accounts/test", json=payload)
    assert r.status_code == status and r.json()["error"]["code"] == code and r.json()["error"]["field"] == field
    assert SECRET not in json.dumps(r.json())
