"""OAuth2 token handling for a configured SolarEdge site."""

from __future__ import annotations

from http import HTTPStatus

from aiohttp import ClientError, ClientResponseError
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.config_entry_oauth2_flow import OAuth2Session

from .client import SolarEdgeAuthError, SolarEdgeConnectionError


class ConfigEntryTokenProvider:
    """Provide valid access tokens and store every renewed token pair."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, session: OAuth2Session
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._session = session

    async def __call__(self, rejected_token: str | None = None) -> str:
        """Return a valid access token."""
        token = self._entry.data["token"]
        # Expire only the rejected token: another request may have renewed it.
        if rejected_token is not None and token["access_token"] == rejected_token:
            self._hass.config_entries.async_update_entry(
                self._entry,
                data={**self._entry.data, "token": {**token, "expires_at": 0}},
            )
        try:
            await self._session.async_ensure_token_valid()
        except ClientResponseError as err:
            if err.status in {
                HTTPStatus.BAD_REQUEST,
                HTTPStatus.UNAUTHORIZED,
                HTTPStatus.FORBIDDEN,
            }:
                raise SolarEdgeAuthError(
                    "SolarEdge authorization expired or was revoked"
                ) from err
            raise SolarEdgeConnectionError(
                "SolarEdge could not renew the authorization"
            ) from err
        except (TimeoutError, ClientError) as err:
            raise SolarEdgeConnectionError("Unable to reach the SolarEdge API") from err
        return self._entry.data["token"]["access_token"]
