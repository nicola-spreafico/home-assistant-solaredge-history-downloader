"""Tests for action permissions and OAuth token handling."""

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import ClientConnectionError, ClientResponseError
from homeassistant.core import Context, HomeAssistant, SupportsResponse
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers.config_entry_oauth2_flow import OAuth2Session

import custom_components.solaredge_history_downloader as integration
from custom_components.solaredge_history_downloader.client import (
    SolarEdgeAuthError,
    SolarEdgeConnectionError,
)
from custom_components.solaredge_history_downloader.const import DOMAIN
from custom_components.solaredge_history_downloader.session import (
    ConfigEntryTokenProvider,
)

ACTIONS = {
    "inspect_history": {"start_date": "2026-01-01", "granularity": "monthly"},
    "update_history": {
        "target_entity": "sensor.solar",
        "target_type": "meter",
        "granularity": "monthly",
        "confirm_replacement": "REPLACE",
    },
}


@pytest.fixture
async def hass(tmp_path):
    instance = HomeAssistant(str(tmp_path))
    users = {
        "admin": SimpleNamespace(is_admin=True),
        "user": SimpleNamespace(is_admin=False),
    }

    async def async_get_user(user_id: str):
        return users.get(user_id)

    instance.auth = SimpleNamespace(async_get_user=async_get_user)
    yield instance
    await instance.async_stop(force=True)


@pytest.mark.parametrize("action", ACTIONS)
async def test_actions_require_an_administrator(hass, monkeypatch, action) -> None:
    async def handler(*_):
        return {"status": "success"}

    monkeypatch.setattr(integration, f"async_{action}", handler)
    assert await integration.async_setup(hass, {})

    async def call(user_id: str):
        return await hass.services.async_call(
            DOMAIN,
            action,
            ACTIONS[action],
            blocking=True,
            return_response=True,
            context=Context(user_id=user_id),
        )

    with pytest.raises(Unauthorized):
        await call("user")
    assert await call("admin") == {"status": "success"}


async def test_response_support_is_kept(hass) -> None:
    await integration.async_setup(hass, {})
    supports = hass.services.supports_response
    assert supports(DOMAIN, "update_history") is SupportsResponse.OPTIONAL
    assert supports(DOMAIN, "inspect_history") is SupportsResponse.ONLY


class FakeImplementation:
    """Rotate the token pair like SolarEdge does."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.used: list[str] = []

    async def async_refresh_token(self, token: dict) -> dict:
        self.used.append(token["refresh_token"])
        if self.error:
            raise self.error
        number = len(self.used)
        return {
            "access_token": f"access-{number}",
            "refresh_token": f"refresh-{number}",
            "expires_at": time.time() + 7200,
        }


def make_provider(implementation, expires_in: float):
    entry = SimpleNamespace(
        data={
            "token": {
                "access_token": "access-0",
                "refresh_token": "refresh-0",
                "expires_at": time.time() + expires_in,
            }
        }
    )

    def update_entry(target, *, data):
        target.data = data

    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_update_entry=update_entry)
    )
    session = OAuth2Session(hass, entry, implementation)
    return ConfigEntryTokenProvider(hass, entry, session)


async def test_rotated_refresh_tokens_are_stored() -> None:
    implementation = FakeImplementation()
    provider = make_provider(implementation, expires_in=7200)

    assert await provider() == "access-0"
    assert await provider("access-0") == "access-1"
    # A late rejection of the old token must not renew the new one.
    assert await provider("access-0") == "access-1"
    assert await provider("access-1") == "access-2"
    assert implementation.used == ["refresh-0", "refresh-1"]


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ClientResponseError(None, (), status=400), SolarEdgeAuthError),
        (ClientResponseError(None, (), status=503), SolarEdgeConnectionError),
        (ClientConnectionError(), SolarEdgeConnectionError),
    ],
)
async def test_failed_renewal(error, expected) -> None:
    provider = make_provider(FakeImplementation(error), expires_in=-1)
    with pytest.raises(expected):
        await provider()


def test_translations_match_strings() -> None:
    root = Path(integration.__file__).parent
    assert json.loads((root / "strings.json").read_text()) == json.loads(
        (root / "translations" / "en.json").read_text()
    )
