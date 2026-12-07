"""Home Assistant state objects → ``{s, a, lc}`` within the contract's budget."""

import json

import pytest

from app.model import limits
from app.model.states import FORBIDDEN_ATTRIBUTES, apply_diff, clean_attributes, epoch, to_wire


def _nodes(value):
    if isinstance(value, dict):
        return 1 + sum(_nodes(v) for v in value.values())
    if isinstance(value, list):
        return 1 + sum(_nodes(v) for v in value)
    return 1


def _chars(value):
    if isinstance(value, dict):
        return sum(len(k) + _chars(v) for k, v in value.items())
    if isinstance(value, list):
        return sum(_chars(v) for v in value)
    return len(value) if isinstance(value, str) else 0


def _depth(value):
    if isinstance(value, dict):
        return 1 + max((_depth(v) for v in value.values()), default=0)
    if isinstance(value, list):
        return 1 + max((_depth(v) for v in value), default=0)
    return 0


def _within_budget(attrs):
    return (
        len(attrs) <= limits.MAX_ATTRIBUTES
        and all(1 <= len(k) <= limits.MAX_ATTRIBUTE_KEY for k in attrs)
        and _nodes(attrs) <= limits.MAX_ATTRIBUTE_NODES
        and _chars(attrs) <= limits.MAX_ATTRIBUTE_CHARS
        and _depth(attrs) <= limits.MAX_ATTRIBUTE_NESTING
    )


def test_a_state_in_the_contracts_shape():
    wire = to_wire(
        {"s": "on", "a": {"brightness": 180, "friendly_name": "Küche"}, "lc": 1765000000.5, "lu": 1765000100.0}
    )
    assert wire == {
        "s": "on",
        "a": {"brightness": 180, "friendly_name": "Küche"},
        "lc": 1765000000.5,
        "lu": 1765000100.0,
    }


@pytest.mark.parametrize("state", ["unavailable", "unknown"])
def test_unavailable_and_unknown_pass_through_unchanged(state):
    assert to_wire({"s": state, "a": {}, "lc": 1.0})["s"] == state


def test_missing_timestamps_and_a_missing_state():
    assert to_wire({"s": None, "a": None, "lc": None, "lu": 5.0}) == {"s": "unknown", "a": {}, "lc": 5.0, "lu": 5.0}
    assert to_wire({"s": "x", "a": {}, "lc": None, "lu": None})["lc"] == 0


def test_timestamps_are_epoch_seconds_from_floats_or_iso():
    assert epoch(5) == 5.0 and epoch(5.5) == 5.5
    assert epoch("2026-12-07T10:00:00+00:00") == epoch("2026-12-07T11:00:00+01:00")
    assert epoch("2026-12-07T10:00:00Z") is not None
    for bad in (None, True, -1, float("nan"), "yesterday", "2026-12-07T10:00:00", []):
        assert epoch(bad) is None


def test_the_state_string_is_capped():
    assert len(to_wire({"s": "x" * 1000, "a": {}, "lc": 1})["s"]) == limits.MAX_STATE_STRING


def test_credential_carrying_attributes_never_leave():
    attrs = {name: "https://ha.example/x?token=secret" for name in FORBIDDEN_ATTRIBUTES}
    attrs["brightness"] = 5
    assert clean_attributes(attrs) == {"brightness": 5}


def test_only_json_survives():
    class Odd:
        pass

    attrs = {
        "ok": {"a": [1, 2.5, "x", None, True]},
        "set": {1, 2},
        "bytes": b"x",
        "object": Odd(),
        "nan": float("nan"),
        "inf": float("inf"),
        "intkey": {1: "x"},
        "nested_bad": [1, Odd()],
        "tuple": (1, 2),
    }
    assert clean_attributes(attrs) == {"ok": {"a": [1, 2.5, "x", None, True]}, "tuple": [1, 2]}
    json.dumps(clean_attributes(attrs), allow_nan=False)


def test_attribute_budget_keys_and_key_length():
    many = {f"k{i}": i for i in range(200)}
    out = clean_attributes(many)
    assert len(out) == limits.MAX_ATTRIBUTES and list(out) == list(many)[: limits.MAX_ATTRIBUTES]
    assert clean_attributes({"x" * 65: 1, "": 2, "fine": 3}) == {"fine": 3}


def test_attribute_budget_chars_and_nodes_leave_out_instead_of_cutting():
    out = clean_attributes({"small": "a", "huge": "x" * 20_000, "also_small": "b"})
    assert out == {"small": "a", "also_small": "b"}
    big_list = list(range(600))
    out = clean_attributes({"list": big_list, "tiny": 1})
    assert out == {"tiny": 1}
    # a string just under the budget still fits, the next key is what overflows
    out = clean_attributes({"a": "x" * 16_000, "b": "y" * 500})
    assert "a" in out and "b" not in out and _within_budget(out)


def test_attribute_nesting_limit():
    five = {"d": {"l2": {"l3": {"l4": {"l5": 1}}}}}  # five containers deep, counting the attribute object itself
    assert clean_attributes(five) == five and _within_budget(five)
    six = {"d": {"l2": {"l3": {"l4": {"l5": {"l6": 1}}}}}}
    assert clean_attributes(six) == {}
    assert clean_attributes({"fine": 1, "d": six["d"]}) == {"fine": 1}


def test_a_hostile_attribute_blob_always_fits():
    attrs = {f"key{i}": {"v": ["x" * (i + 1)] * 5, "n": {"deep": [1, 2, {"z": i}]}} for i in range(500)}
    out = clean_attributes(attrs)
    assert out and _within_budget(out)


def test_apply_diff_matches_home_assistants_compressed_form():
    entry = {"s": "off", "a": {"brightness": 1, "color": "red"}, "lc": 1.0, "lu": 1.0}
    apply_diff(entry, {"s": "on", "a": {"brightness": 9}, "lc": 2.0, "lu": 2.0}, {"a": ["color"]})
    assert entry == {"s": "on", "a": {"brightness": 9}, "lc": 2.0, "lu": 2.0}
    apply_diff(entry, {"lu": 3.0}, None)
    assert entry["lu"] == 3.0 and entry["lc"] == 2.0 and entry["s"] == "on"
