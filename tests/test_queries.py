"""The query kinds against the fake Home Assistant: shape, limits, image rules."""

import base64
import json

import pytest

from app.logic.queries import QueryError, fit, parse_query, sniff_image
from tests.support.fake_ha import FakeHA
from tests.support.stack import make_stack

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
GIF = b"GIF89a" + b"\x00" * 32
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 32
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
NOW = 1_790_000_000


@pytest.fixture()
async def stack(db, ha, token):
    stack = await make_stack()
    await stack.add_account("main", ha.url, token)
    await stack.host.until(lambda: len(stack.ctx.bus.topics("dash:accounts")) >= 2)
    yield stack
    await stack.stop()


async def ask(stack, kind, params):
    return await stack.host.query("main", kind, params)


# ── parameter checks (before anything connects) ──────────────────────────────

BAD = [
    ("nope", {}),
    (None, {}),
    ("history", {"entity_id": "sensor.p"}),
    ("history", {"entity_id": "sensor.p", "from": NOW, "to": NOW, "extra": 1}),
    ("history", {"entity_id": "sensor.p", "from": NOW, "to": NOW}),
    ("history", {"entity_id": "sensor.p", "from": NOW + 10, "to": NOW}),
    ("history", {"entity_id": "sensor.p", "from": NOW, "to": NOW + 7 * 86400 + 1}),
    ("history", {"entity_id": "sensor.p", "from": "0", "to": 10}),
    ("history", {"entity_id": "sensor.p", "from": True, "to": 10}),
    ("history", {"entity_id": "sensor.p", "from": -5, "to": 10}),
    ("history", {"entity_id": "sensor.p", "from": float("nan"), "to": 10}),
    ("history", {"entity_id": "Sensor P", "from": 0, "to": 10}),
    ("history", {"entity_id": "x" * 300 + ".y", "from": 0, "to": 10}),
    ("calendar", {"entity_id": "sensor.p", "from": 0, "to": 10}),
    ("calendar", {"entity_id": "calendar.c", "from": 0, "to": 62 * 86400 + 1}),
    ("todo", {"entity_id": "calendar.c"}),
    ("todo", {}),
    ("todo", {"entity_id": "todo.t", "extra": 1}),
    ("image", {"entity_id": "camera.door"}),
    ("image", {"entity_id": "image.qr", "url": "http://elsewhere.example/x"}),
    ("registries", {"x": 1}),
    ("states", {}),
    ("states", {"entity_ids": []}),
    ("states", {"entity_ids": ["light.a"], "extra": 1}),
    ("states", {"entity_ids": "light.a"}),
    ("states", {"entity_ids": ["light.a", "light.a"]}),
    ("states", {"entity_ids": ["Not An Entity"]}),
    ("states", {"entity_ids": [f"light.l{i}" for i in range(51)]}),
    ("states", {"entity_ids": [5]}),
]


@pytest.mark.parametrize(("kind", "params"), BAD)
async def test_bad_queries_are_refused_without_connecting(stack, ha, kind, params):
    reply = await ask(stack, kind, params)
    assert reply["ok"] is False and reply["error"]["code"] in {"bad_query", "bad_parameter", "bad_entity"}
    assert ha.connections_opened == 0 and ha.commands == []


def test_parse_query_accepts_the_edges():
    assert parse_query("history", {"entity_id": "sensor.p", "from": 0, "to": 7 * 86400}).end == 7 * 86400
    assert parse_query("calendar", {"entity_id": "calendar.c", "from": 5, "to": 5 + 62 * 86400})
    assert len(parse_query("states", {"entity_ids": [f"light.l{i}" for i in range(50)]}).entity_ids) == 50
    with pytest.raises(QueryError):
        parse_query("history", [])


async def test_params_must_be_an_object(stack, ha):
    reply = await stack.host.query("main", "history", [1, 2])  # type: ignore[arg-type]
    assert reply["error"]["code"] == "bad_parameter" and ha.connections_opened == 0


# ── history ──────────────────────────────────────────────────────────────────


async def test_history(stack, ha):
    ha.history["sensor.p"] = [
        {"s": "1", "lu": NOW + 0.0},
        {"s": "2", "lc": NOW + 60.0, "lu": NOW + 60.5},
        {"s": "3", "lu": NOW + 120.0},
        {"s": "junk"},  # no timestamp: dropped
        "not a row",
    ]
    reply = await ask(stack, "history", {"entity_id": "sensor.p", "from": NOW, "to": NOW + 3600})
    assert reply["ok"] is True
    assert reply["result"] == [{"s": "1", "lc": NOW}, {"s": "2", "lc": NOW + 60}, {"s": "3", "lc": NOW + 120}]
    command = next(c for c in ha.commands if c["type"] == "history/history_during_period")
    assert command["entity_ids"] == ["sensor.p"] and command["no_attributes"] is True
    assert command["start_time"].endswith("+00:00") and command["end_time"].endswith("+00:00")
    assert [c["type"] for c in ha.commands if c["type"] != "history/history_during_period"] == []


async def test_history_is_capped(stack, ha):
    ha.history["sensor.p"] = [{"s": str(i), "lu": NOW + i} for i in range(6000)]
    reply = await ask(stack, "history", {"entity_id": "sensor.p", "from": NOW, "to": NOW + 7000})
    assert len(reply["result"]) == 5000
    assert len(json.dumps(reply["result"])) < 512 * 1024


# ── calendar and todo ────────────────────────────────────────────────────────


async def test_calendar(stack, ha):
    ha.calendar_events["calendar.family"] = [
        {
            "start": "2026-12-24T18:00:00+01:00",
            "end": "2026-12-24T22:00:00+01:00",
            "summary": "Dinner",
            "location": "Home",
        },
        {"start": "2026-12-25", "end": "2026-12-26", "summary": "Holiday"},
        {"start": "2026-12-23T08:00:00+00:00", "summary": "x" * 500},
        {"summary": "no start"},
        "junk",
    ]
    reply = await ask(stack, "calendar", {"entity_id": "calendar.family", "from": NOW, "to": NOW + 86400 * 30})
    events = reply["result"]
    assert [e["summary"][:7] for e in events] == ["xxxxxxx", "Dinner", "Holiday"]
    assert events[0]["end"] == events[0]["start"] and len(events[0]["summary"]) == 200
    dinner = events[1]
    assert dinner["all_day"] is False and dinner["location"] == "Home" and dinner["end"] - dinner["start"] == 4 * 3600
    holiday = events[2]
    assert holiday["all_day"] is True and (holiday["start_date"], holiday["end_date"]) == ("2026-12-25", "2026-12-26")
    call = next(c for c in ha.commands if c["type"] == "call_service")
    assert (call["domain"], call["service"], call["return_response"]) == ("calendar", "get_events", True)
    assert call["target"] == {"entity_id": "calendar.family"}
    assert set(call["service_data"]) == {"start_date_time", "end_date_time"}


async def test_todo(stack, ha):
    ha.todo_items["todo.shopping"] = [
        {"summary": "Milk", "uid": "u1", "status": "needs_action", "due": "2026-12-08"},
        {"summary": "Bread", "uid": "u2", "status": "completed", "description": "d" * 900},
        {"summary": "", "uid": "u3"},
        {"uid": "u4"},
    ]
    reply = await ask(stack, "todo", {"entity_id": "todo.shopping"})
    assert reply["result"] == [
        {"summary": "Milk", "uid": "u1", "status": "needs_action", "due": "2026-12-08"},
        {"summary": "Bread", "uid": "u2", "status": "completed", "description": "d" * 500},
    ]
    call = next(c for c in ha.commands if c["type"] == "call_service")
    assert (call["domain"], call["service"]) == ("todo", "get_items")
    assert call["service_data"] == {"status": ["needs_action", "completed"]}


async def test_read_only_services_are_not_reachable_as_actions(stack, ha):
    reply = await stack.host.call("main", "calendar.family", "get_events", {})
    assert reply["error"]["code"] == "action_not_declared"
    reply = await stack.host.call("main", "todo.shopping", "get_items", {})
    assert reply["error"]["code"] == "action_not_declared"


# ── image ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("body", "served_as", "expected"),
    [
        (PNG, "image/png", "image/png"),
        (JPEG, "image/jpeg", "image/jpeg"),
        (GIF, "image/gif", "image/gif"),
        (WEBP, "image/webp", "image/webp"),
        (PNG, "application/octet-stream", "image/png"),  # judged by the bytes, not the header
        (PNG, "image/svg+xml", "image/png"),
    ],
)
async def test_allowed_images(stack, ha, body, served_as, expected):
    ha.images["image.qr"] = (body, served_as)
    reply = await ask(stack, "image", {"entity_id": "image.qr"})
    assert reply["ok"] is True
    assert reply["result"] == {"content_type": expected, "data": base64.b64encode(body).decode()}
    assert set(reply["result"]) == {"content_type", "data"}


@pytest.mark.parametrize(
    ("body", "served_as"),
    [
        (SVG, "image/svg+xml"),
        (SVG, "image/png"),  # lying about the type does not help
        (b"<html></html>", "text/html"),
        (b"<?xml version='1.0'?><svg/>", "image/png"),
        (b"%PDF-1.4", "application/pdf"),
        (b"BM" + b"\x00" * 20, "image/bmp"),
        (b"RIFF\x00\x00\x00\x00WAVEfmt ", "image/webp"),
        (b"\x00" * 20, "image/png"),
    ],
)
async def test_other_types_are_refused(stack, ha, body, served_as):
    ha.images["image.qr"] = (body, served_as)
    reply = await ask(stack, "image", {"entity_id": "image.qr"})
    assert reply["ok"] is False and reply["error"]["code"] == "image_type_not_allowed"


async def test_image_size_limit(stack, ha):
    limit = 2 * 1024 * 1024
    ha.images["image.qr"] = (PNG + b"\x00" * (limit - len(PNG)), "image/png")
    reply = await ask(stack, "image", {"entity_id": "image.qr"})
    assert reply["ok"] is True and len(base64.b64decode(reply["result"]["data"])) == limit
    ha.images["image.qr"] = (PNG + b"\x00" * (limit - len(PNG) + 1), "image/png")
    reply = await ask(stack, "image", {"entity_id": "image.qr"})
    assert reply["ok"] is False and reply["error"]["code"] == "image_too_large"
    ha.images["image.qr"] = (PNG + b"\x00" * (10 * limit), "image/png")
    reply = await ask(stack, "image", {"entity_id": "image.qr"})
    assert reply["error"]["code"] == "image_too_large"


async def test_a_missing_picture(stack, ha):
    reply = await ask(stack, "image", {"entity_id": "image.nothing"})
    assert reply["error"]["code"] == "not_found"


def test_sniffing():
    assert sniff_image(PNG) == "image/png" and sniff_image(SVG) is None and sniff_image(b"") is None


# ── registries ───────────────────────────────────────────────────────────────


async def test_registries(stack, ha):
    ha.registries["area"] = [{"area_id": "living", "name": "Living room", "picture": "secret.jpg"}]
    ha.registries["device"] = [
        {"id": "d1", "name": "Lamp", "name_by_user": "Reading lamp", "area_id": "living", "identifiers": [["x", "y"]]}
    ]
    ha.registries["entity"] = [
        {
            "entity_id": "light.lamp",
            "name": None,
            "original_name": "Lamp",
            "area_id": None,
            "device_id": "d1",
            "platform": "hue",
        },
        {"entity_id": "light.off", "disabled_by": "user", "platform": "hue"},
        {"entity_id": "BAD ID", "platform": "x"},
    ]
    reply = await ask(stack, "registries", {})
    assert reply["ok"] is True
    assert reply["result"] == {
        "areas": [{"id": "living", "name": "Living room"}],
        "devices": [{"id": "d1", "name": "Reading lamp", "area_id": "living"}],
        "entities": [
            {"entity_id": "light.lamp", "name": "Lamp", "area_id": None, "device_id": "d1", "platform": "hue"}
        ],
        "truncated": False,
    }


async def test_registries_need_an_admin_user_in_home_assistant(stack, ha):
    ha.registry_forbidden = True
    reply = await ask(stack, "registries", {})
    assert reply["ok"] is False and reply["error"]["code"] == "forbidden"
    assert "error text" not in str(reply)


async def test_registries_are_trimmed_to_the_budget(stack, ha):
    ha.registries["entity"] = [
        {
            "entity_id": f"sensor.s{i}",
            "name": "n" * 120,
            "device_id": "d" * 100,
            "area_id": "a" * 100,
            "platform": "p" * 60,
        }
        for i in range(2500)
    ]
    reply = await ask(stack, "registries", {})
    assert reply["ok"] is True
    assert reply["result"]["truncated"] is True
    assert len(json.dumps(reply["result"])) <= 512 * 1024
    assert len(reply["result"]["entities"]) <= 1500


def test_fit_trims_lists_by_dropping_the_tail():
    rows = [{"v": "x" * 1000} for _ in range(2000)]
    out = fit("history", rows)
    assert len(json.dumps(out)) <= 512 * 1024 and out == [{"v": "x" * 1000}] * len(out)
    many = [{"a": 1, "b": 2, "c": 3, "d": 4}] * 6000
    assert len(fit("history", many)) < 6000  # 30 000 values > 20 000


# ── states ───────────────────────────────────────────────────────────────────


async def test_states_reply_has_exactly_s_and_lc_for_the_requested_ids(stack, ha):
    ha.add("binary_sensor.window", "off", device_class="window", friendly_name="Window")
    ha.add("binary_sensor.door", "unavailable")
    ha.add("binary_sensor.other", "on")
    reply = await ask(
        stack, "states", {"entity_ids": ["binary_sensor.window", "binary_sensor.door", "binary_sensor.unknown"]}
    )
    assert reply["ok"] is True
    states = reply["result"]["states"]
    assert set(states) == {
        "binary_sensor.window",
        "binary_sensor.door",
    }, "unknown is left out, unrequested never appears"
    assert set(states["binary_sensor.window"]) == {"s", "lc"} and states["binary_sensor.window"]["s"] == "off"
    assert states["binary_sensor.door"]["s"] == "unavailable"
    assert isinstance(states["binary_sensor.window"]["lc"], float)
    assert "Window" not in str(reply)
    assert stack.host.states("main") == [], "states produces no dash:state"
    assert not any(c["type"] == "subscribe_entities" for c in ha.commands)


async def test_states_works_without_a_want_and_connects_on_demand(stack, ha):
    ha.add("binary_sensor.window", "on")
    assert ha.connections_opened == 0
    reply = await ask(stack, "states", {"entity_ids": ["binary_sensor.window"]})
    assert reply["ok"] and stack.ctx.bus.phases("main") == ["connecting", "connected"]


async def test_states_reports_a_refusal_by_home_assistant_coarsely(stack, ha):
    ha.add("binary_sensor.window", "on")
    stack.host.want("main", ["binary_sensor.window"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    ha.tokens = {"another-dummy-token"}  # REST now answers 401 although the websocket login worked a moment ago
    reply = await ask(stack, "states", {"entity_ids": ["binary_sensor.window"]})
    assert reply["ok"] is False and reply["error"]["code"] == "query_failed"


async def test_two_requests_in_parallel_share_the_connection(stack, ha):
    ha.add("sensor.a", "1")
    ha.add("sensor.b", "2")
    replies = [
        await stack.host.query("main", "states", {"entity_ids": ["sensor.a"]}),
        await stack.host.query("main", "history", {"entity_id": "sensor.b", "from": NOW, "to": NOW + 10}),
    ]
    assert all(r["ok"] for r in replies) and ha.connections_opened == 1


def test_the_fake_is_a_real_class():
    assert FakeHA().tokens


# ── findings of the live run against a real instance (shapes only; all offline here) ──


async def test_registries_drop_disabled_and_undisplayable_entities_before_the_cap(stack, ha):
    """A real registry is mostly entities no card can show (update, number, button …) or that are disabled; the cap
    must apply to what is left."""
    ha.registries["entity"] = (
        [{"entity_id": f"update.u{i}", "platform": "x"} for i in range(2000)]
        + [{"entity_id": f"light.off{i}", "disabled_by": "integration", "platform": "x"} for i in range(2000)]
        + [{"entity_id": f"light.l{i}", "platform": "x"} for i in range(40)]
    )
    reply = await ask(stack, "registries", {})
    assert reply["ok"] is True and reply["result"]["truncated"] is False
    assert [e["entity_id"] for e in reply["result"]["entities"]] == [f"light.l{i}" for i in range(40)]


async def test_a_registry_slightly_over_budget_keeps_most_of_its_entities(stack, ha):
    ha.registries["entity"] = [
        {"entity_id": f"sensor.s{i}", "name": "n" * 100, "device_id": "d" * 32, "area_id": "a" * 20, "platform": "p"}
        for i in range(2900)
    ]
    reply = await ask(stack, "registries", {})
    assert reply["ok"] is True and reply["result"]["truncated"] is True
    assert len(reply["result"]["entities"]) > 1800, "trimmed in proportion, not halved"
    assert len(json.dumps(reply["result"])) <= 512 * 1024


def test_fit_keeps_most_of_a_list_that_is_a_little_too_long():
    rows = [{"v": "x" * 100} for _ in range(5000)]  # about 540 kB against a 512 KiB budget
    assert len(fit("history", rows)) > 4000


async def test_todo_lists_open_items_first_and_cuts_finished_ones(stack, ha):
    ha.todo_items["todo.shopping"] = [
        {"summary": f"done {i}", "uid": f"d{i}", "status": "completed"} for i in range(250)
    ]
    ha.todo_items["todo.shopping"] += [
        {"summary": f"open {i}", "uid": f"o{i}", "status": "needs_action"} for i in range(5)
    ]
    reply = await ask(stack, "todo", {"entity_id": "todo.shopping"})
    items = reply["result"]
    assert len(items) == 200
    assert [i["uid"] for i in items[:5]] == [f"o{i}" for i in range(5)]
    assert {i["status"] for i in items[5:]} == {"completed"}
