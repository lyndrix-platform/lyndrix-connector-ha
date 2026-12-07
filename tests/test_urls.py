"""The admin-entered address: validated hard, because the server fetches it."""

import pytest

from app.logic.accounts import AccountError, check_url
from app.model.urls import UrlError, normalize_base_url, websocket_url

GOOD = [
    ("http://homeassistant.example:8123", "http://homeassistant.example:8123"),
    ("https://homeassistant.example", "https://homeassistant.example"),
    ("  https://homeassistant.example:8123/  ", "https://homeassistant.example:8123"),
    ("https://ha.example/prefix/", "https://ha.example/prefix"),
    ("http://127.0.0.1:8123", "http://127.0.0.1:8123"),
    ("http://[::1]:8123", "http://[::1]:8123"),
    ("HTTPS://HA.EXAMPLE", "HTTPS://HA.EXAMPLE"),
]

BAD = [
    None,
    "",
    "   ",
    5,
    ["https://ha.example"],
    "homeassistant.example:8123",
    "ftp://ha.example",
    "ws://ha.example",
    "wss://ha.example",
    "file:///etc/passwd",
    "javascript:alert(1)",
    "gopher://ha.example",
    "https://",
    "https:///path",
    "https://user@ha.example",
    "https://user:pass@ha.example",
    "https://:pass@ha.example",
    "https://ha.example@evil.example",
    "https://ha.example#frag",
    "https://ha.example/#",
    "https://ha.example/x#frag",
    "https://ha.example?x=1",
    "https://ha.example/?",
    "https://ha.example:99999",
    "https://ha.example:0",
    "https://ha.example:abc",
    "https://ha .example",
    "https://ha.example/\nHost: evil",
    "https://ha.example/\x00",
    "https://" + "a" * 2100 + ".example",
]


@pytest.mark.parametrize(("raw", "expected"), GOOD)
def test_good_urls(raw, expected):
    assert normalize_base_url(raw) == expected


@pytest.mark.parametrize("raw", BAD)
def test_bad_urls(raw):
    with pytest.raises(UrlError):
        normalize_base_url(raw)


def test_the_account_layer_reports_the_field():
    with pytest.raises(AccountError) as info:
        check_url("https://u:p@ha.example")
    assert info.value.field == "url" and info.value.code == "invalid_url" and "p@" not in info.value.message
    assert "credentials" in info.value.message


def test_length_cap():
    assert normalize_base_url("https://" + "a" * 200 + ".example")
    with pytest.raises(UrlError, match="longer"):
        normalize_base_url("https://" + "a" * 2100)


@pytest.mark.parametrize(
    ("base", "expected"),
    [
        ("http://ha.example:8123", "ws://ha.example:8123/api/websocket"),
        ("https://ha.example", "wss://ha.example/api/websocket"),
        ("https://ha.example/prefix", "wss://ha.example/prefix/api/websocket"),
    ],
)
def test_websocket_url(base, expected):
    assert websocket_url(base) == expected
