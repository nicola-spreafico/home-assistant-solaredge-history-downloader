"""Config flow for SolarEdge History Downloader."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import AbstractOAuth2FlowHandler

from .client import (
    SolarEdgeApiError,
    SolarEdgeAuthError,
    SolarEdgeClient,
    SolarEdgeSiteAccessError,
)
from .const import CONF_SITE_ID, DOMAIN, OAUTH2_SCOPE

_LOGGER = logging.getLogger(__name__)

SITE_SCHEMA = vol.Schema(
    {vol.Required(CONF_SITE_ID): vol.All(vol.Coerce(int), vol.Range(min=1))}
)


class SolarEdgeFlowHandler(AbstractOAuth2FlowHandler, domain=DOMAIN):
    """Authorize Home Assistant for one SolarEdge site."""

    DOMAIN = DOMAIN

    def __init__(self) -> None:
        super().__init__()
        self._oauth_data: dict[str, Any] = {}

    @property
    def logger(self) -> logging.Logger:
        """Return the logger used by the OAuth2 flow."""
        return _LOGGER

    @property
    def extra_authorize_data(self) -> dict[str, Any]:
        """Request read access to site-level data only."""
        return {"scope": OAUTH2_SCOPE}

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start a new authorization after SolarEdge rejected the old one."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask the user before opening the SolarEdge page."""
        if user_input is None:
            return self.async_show_form(step_id="reauth_confirm")
        return await self.async_step_user()

    async def async_oauth_create_entry(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Store the tokens, or ask which site they belong to."""
        self._oauth_data = data
        if self.source != SOURCE_REAUTH:
            return await self.async_step_site()

        entry = self._get_reauth_entry()
        _, error = await self._async_site_name(entry.data[CONF_SITE_ID])
        if error is not None:
            return self.async_abort(reason=error)
        return self.async_update_reload_and_abort(entry, data={**entry.data, **data})

    async def async_step_site(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the site ID.

        Home Assistant drops the site_id that SolarEdge adds to the callback, and
        the site list endpoint does not accept OAuth tokens.
        """
        errors: dict[str, str] = {}
        if user_input is not None:
            site_id: int = user_input[CONF_SITE_ID]
            name, error = await self._async_site_name(site_id)
            if error is None:
                await self.async_set_unique_id(str(site_id))
                self._abort_if_unique_id_configured(updates=self._oauth_data)
                return self.async_create_entry(
                    title=name, data={**self._oauth_data, CONF_SITE_ID: site_id}
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="site",
            data_schema=self.add_suggested_values_to_schema(SITE_SCHEMA, user_input),
            errors=errors,
        )

    async def _async_site_name(self, site_id: int) -> tuple[str, str | None]:
        """Check that the new token can read the site."""

        async def access_token(rejected_token: str | None = None) -> str:
            if rejected_token is not None:
                raise SolarEdgeAuthError("SolarEdge rejected a new access token")
            return self._oauth_data["token"]["access_token"]

        client = SolarEdgeClient(async_get_clientsession(self.hass), access_token)
        try:
            site = await client.get_site(site_id)
        except SolarEdgeSiteAccessError:
            return "", "site_not_accessible"
        except SolarEdgeAuthError:
            return "", "invalid_auth"
        except SolarEdgeApiError as err:
            _LOGGER.warning("Unable to read SolarEdge site %s: %s", site_id, err)
            return "", "cannot_connect"
        return str(site.get("name") or site_id), None
