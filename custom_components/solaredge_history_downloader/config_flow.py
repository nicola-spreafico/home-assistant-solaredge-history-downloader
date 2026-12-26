"""Config flow for SolarEdge History Downloader."""

from __future__ import annotations

import logging
import secrets
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import AbstractOAuth2FlowHandler
from yarl import URL

from .client import (
    SolarEdgeApiError,
    SolarEdgeAuthError,
    SolarEdgeClient,
    SolarEdgeSiteAccessError,
)
from .const import (
    CONF_SITE_ID,
    DOMAIN,
    OAUTH2_AUTHORIZE_URL,
    OAUTH2_REDIRECT_URL,
)

_LOGGER = logging.getLogger(__name__)

CONF_CALLBACK_URL = "callback_url"
AUTH_SCHEMA = vol.Schema({vol.Required(CONF_CALLBACK_URL): str})


class CallbackError(ValueError):
    """The pasted address is not the result of this authorization."""


def parse_callback(address: str, external_id: str) -> tuple[str, int]:
    """Return the authorization code and site ID from the final address."""
    try:
        query = URL(address.strip()).query
        code = query["code"]
        site_id = int(query["site_id"])
    except (KeyError, ValueError) as err:
        raise CallbackError("invalid_callback") from err
    if not code or site_id < 1:
        raise CallbackError("invalid_callback")
    if not secrets.compare_digest(
        query.get("external_id", "").encode(), external_id.encode()
    ):
        raise CallbackError("wrong_callback")
    return code, site_id


class SolarEdgeFlowHandler(AbstractOAuth2FlowHandler, domain=DOMAIN):
    """Authorize Home Assistant for one SolarEdge site."""

    DOMAIN = DOMAIN

    def __init__(self) -> None:
        super().__init__()
        self._oauth_data: dict[str, Any] = {}
        self._external_id = secrets.token_urlsafe(24)
        self._site_id = 0

    @property
    def logger(self) -> logging.Logger:
        """Return the logger used by the OAuth2 flow."""
        return _LOGGER

    async def async_step_auth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Send the user to SolarEdge and ask for the address they land on.

        SolarEdge drops the OAuth state parameter, which both My Home Assistant
        and the Home Assistant callback require, so the flow cannot resume by
        itself. SolarEdge does return external_id, which serves the same purpose.
        """
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                code, self._site_id = parse_callback(
                    user_input[CONF_CALLBACK_URL], self._external_id
                )
            except CallbackError as err:
                errors[CONF_CALLBACK_URL] = str(err)
            else:
                self.external_data = {
                    "code": code,
                    "state": {"redirect_uri": OAUTH2_REDIRECT_URL},
                }
                return await self.async_step_creation()
        return self.async_show_form(
            step_id="auth",
            data_schema=AUTH_SCHEMA,
            errors=errors,
            description_placeholders={
                "authorize_url": str(
                    URL(OAUTH2_AUTHORIZE_URL).with_query(
                        client_id=self.flow_impl.client_id,
                        external_id=self._external_id,
                    )
                )
            },
        )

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
        """Check that the tokens can read the authorized site and store them."""
        self._oauth_data = data
        entry = self._get_reauth_entry() if self.source == SOURCE_REAUTH else None
        if entry is not None and entry.data[CONF_SITE_ID] != self._site_id:
            return self.async_abort(reason="wrong_site")
        name, error = await self._async_site_name(self._site_id)
        if error is not None:
            return self.async_abort(reason=error)
        if entry is not None:
            return self.async_update_reload_and_abort(
                entry, data={**entry.data, **data}
            )
        await self.async_set_unique_id(str(self._site_id))
        self._abort_if_unique_id_configured(updates=data)
        return self.async_create_entry(
            title=name, data={**data, CONF_SITE_ID: self._site_id}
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
