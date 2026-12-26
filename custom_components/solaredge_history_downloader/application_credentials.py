"""OAuth2 application credentials for the SolarEdge Monitoring API V2."""

from __future__ import annotations

import logging
from typing import Any

from aiohttp import ClientTimeout
from homeassistant.components.application_credentials import (
    AuthImplementation,
    AuthorizationServer,
    ClientCredential,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    DEVELOPER_CONSOLE_URL,
    OAUTH2_AUTHORIZE_URL,
    OAUTH2_REDIRECT_URL,
    OAUTH2_TOKEN_URL,
)

_LOGGER = logging.getLogger(__name__)
_TOKEN_TIMEOUT = ClientTimeout(total=30)


class SolarEdgeOAuth2Implementation(AuthImplementation):
    """OAuth2 implementation for SolarEdge's JSON token endpoint."""

    async def _token_request(self, data: dict[str, Any]) -> dict[str, Any]:
        """Request tokens with a JSON body; SolarEdge does not document forms."""
        session = async_get_clientsession(self.hass)
        async with session.post(
            self.token_url,
            json={
                **data,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            },
            timeout=_TOKEN_TIMEOUT,
        ) as response:
            if response.status >= 400:
                _LOGGER.debug(
                    "SolarEdge token request failed (%s): %s",
                    response.status,
                    (await response.text())[:200],
                )
            response.raise_for_status()
            return await response.json(content_type=None)


async def async_get_auth_implementation(
    hass: HomeAssistant, auth_domain: str, credential: ClientCredential
) -> config_entry_oauth2_flow.AbstractOAuth2Implementation:
    """Return the SolarEdge OAuth2 implementation."""
    return SolarEdgeOAuth2Implementation(
        hass,
        auth_domain,
        credential,
        AuthorizationServer(
            authorize_url=OAUTH2_AUTHORIZE_URL, token_url=OAUTH2_TOKEN_URL
        ),
    )


async def async_get_description_placeholders(hass: HomeAssistant) -> dict[str, str]:
    """Return placeholders for the credentials dialog."""
    return {
        "console_url": DEVELOPER_CONSOLE_URL,
        "origin_url": "https://my.home-assistant.io",
        "redirect_url": OAUTH2_REDIRECT_URL,
    }
