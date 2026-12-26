"""Tests for the address pasted at the end of the SolarEdge authorization."""

import pytest

from custom_components.solaredge_history_downloader.config_flow import (
    CallbackError,
    parse_callback,
)

BASE = "https://my.home-assistant.io/redirect/oauth"


def test_callback_is_parsed() -> None:
    address = f" {BASE}/?site_id=42&code=a%2Bb&external_id=mine\n"
    assert parse_callback(address, "mine") == ("a+b", 42)


@pytest.mark.parametrize(
    ("query", "error"),
    [
        ("", "invalid_callback"),
        ("?code=abc&external_id=mine", "invalid_callback"),
        ("?site_id=42&external_id=mine", "invalid_callback"),
        ("?site_id=x&code=abc&external_id=mine", "invalid_callback"),
        ("?site_id=42&code=&external_id=mine", "invalid_callback"),
        ("?site_id=42&code=abc", "wrong_callback"),
        ("?site_id=42&code=abc&external_id=other", "wrong_callback"),
    ],
)
def test_other_addresses_are_refused(query: str, error: str) -> None:
    with pytest.raises(CallbackError, match=error):
        parse_callback(BASE + query, "mine")
