"""SolarEdge History Downloader integration."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.config_entry_oauth2_flow import (
    OAuth2Session,
    async_get_config_entry_implementation,
)
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.typing import ConfigType

from .client import SolarEdgeAuthError, SolarEdgeConnectionError
from .const import DOMAIN, SERVICE_INSPECT_HISTORY, SERVICE_UPDATE_HISTORY
from .service import (
    INSPECT_SERVICE_SCHEMA,
    SERVICE_SCHEMA,
    async_inspect_history,
    async_update_history,
)
from .session import ConfigEntryTokenProvider

_LOGGER = logging.getLogger(__name__)

# SolarEdge drops an authorization that is not renewed for 14 days, and this
# integration can stay unused for months between two maintenance actions.
_TOKEN_RENEWAL_INTERVAL = timedelta(days=1)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type SolarEdgeConfigEntry = ConfigEntry[ConfigEntryTokenProvider]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the administrator-only actions."""

    async def async_handle_update_history(call: ServiceCall) -> ServiceResponse:
        return await async_update_history(hass, call)

    async def async_handle_inspect_history(call: ServiceCall) -> ServiceResponse:
        return await async_inspect_history(hass, call)

    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_UPDATE_HISTORY,
        async_handle_update_history,
        schema=SERVICE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_INSPECT_HISTORY,
        async_handle_inspect_history,
        schema=INSPECT_SERVICE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SolarEdgeConfigEntry) -> bool:
    """Set up one authorized SolarEdge site."""
    try:
        implementation = await async_get_config_entry_implementation(hass, entry)
    except (HomeAssistantError, ValueError) as err:
        raise ConfigEntryNotReady(
            "SolarEdge application credentials are not available"
        ) from err

    access_token = ConfigEntryTokenProvider(
        hass, entry, OAuth2Session(hass, entry, implementation)
    )
    try:
        await access_token()
    except SolarEdgeAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except SolarEdgeConnectionError as err:
        raise ConfigEntryNotReady(str(err)) from err
    entry.runtime_data = access_token

    async def async_renew_token(_: datetime) -> None:
        try:
            await access_token()
        except SolarEdgeAuthError:
            entry.async_start_reauth(hass)
        except SolarEdgeConnectionError as err:
            _LOGGER.warning("%s; retrying in one day", err)

    entry.async_on_unload(
        async_track_time_interval(hass, async_renew_token, _TOKEN_RENEWAL_INTERVAL)
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SolarEdgeConfigEntry) -> bool:
    """Unload a SolarEdge site."""
    return True
