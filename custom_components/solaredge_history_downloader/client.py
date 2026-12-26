"""Async client for the SolarEdge Monitoring API V2."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Any, Protocol

from aiohttp import ClientError, ClientSession, ClientTimeout

from .const import API_BASE_URL

_TIMEOUT = ClientTimeout(total=60)
_MAX_TRANSIENT_RETRIES = 3
_MAX_RATE_LIMIT_RETRIES = 5
_MAX_RATE_LIMIT_WAIT_SECONDS = 120


class SolarEdgeApiError(Exception):
    """SolarEdge answered with an error or an unreadable response."""


class SolarEdgeConnectionError(SolarEdgeApiError):
    """SolarEdge could not be reached or is temporarily failing."""


class SolarEdgeAuthError(SolarEdgeApiError):
    """The OAuth authorization is no longer valid."""


class SolarEdgeSiteAccessError(SolarEdgeApiError):
    """The authorization does not cover the requested site."""


class SolarEdgeCreditLimitError(SolarEdgeApiError):
    """The monthly credit allowance is exhausted."""


class AccessTokenProvider(Protocol):
    """Return an access token, replacing one that SolarEdge has rejected."""

    async def __call__(self, rejected_token: str | None = None) -> str: ...


class SolarEdgeClient:
    """Sequential API client that respects the per-minute call limit."""

    def __init__(
        self,
        session: ClientSession,
        access_token: AccessTokenProvider,
        *,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self._session = session
        self._access_token = access_token
        self._sleep = sleep
        self._minute_exhausted = False
        self.requests = 0

    async def get_site(self, site_id: int) -> dict[str, Any]:
        """Return the site metadata."""
        return await self._get(f"/sites/{site_id}")

    async def get_energy(
        self, site_id: int, start: datetime, end: datetime, resolution: str
    ) -> dict[str, Any]:
        """Return the production energy measured between two instants."""
        return await self._get(
            f"/sites/{site_id}/energy",
            {
                "from": start.isoformat(timespec="seconds"),
                "to": end.isoformat(timespec="seconds"),
                "resolution": resolution,
                "unit": "WH",
            },
        )

    async def _get(
        self, path: str, params: Mapping[str, str] | None = None
    ) -> dict[str, Any]:
        transient_failures = 0
        rate_limit_waits = 0
        rejected_token: str | None = None

        while True:
            if self._minute_exhausted:
                self._minute_exhausted = False
                await self._sleep(_seconds_to_next_minute())
            token = await self._access_token(rejected_token)
            try:
                async with self._session.get(
                    f"{API_BASE_URL}{path}",
                    params=params,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=_TIMEOUT,
                ) as response:
                    status = response.status
                    headers = response.headers
                    body = await response.text()
            except (TimeoutError, ClientError) as err:
                transient_failures += 1
                if transient_failures > _MAX_TRANSIENT_RETRIES:
                    raise SolarEdgeConnectionError(
                        "Unable to reach the SolarEdge API"
                    ) from err
                await self._sleep(2**transient_failures)
                continue

            remaining = _int_header(headers, "x-ratelimit-remaining-minute")
            if status == 200:
                self._minute_exhausted = remaining is not None and remaining <= 0
                self.requests += 1
                return _json_object(body)

            detail = _error_detail(body)
            if status == 401:
                # A token can be revoked before it expires: renew it once.
                if rejected_token is not None:
                    raise SolarEdgeAuthError("SolarEdge rejected the authorization")
                rejected_token = token
                continue
            if status == 429:
                retry_after = _int_header(headers, "retry-after")
                # Both limits answer 429, but only the per-minute one is worth
                # waiting for; the monthly one lasts until the next billing cycle.
                if retry_after is None and remaining != 0:
                    raise SolarEdgeCreditLimitError(
                        "SolarEdge monthly credit limit reached; retry after the "
                        "next billing cycle starts"
                    )
                rate_limit_waits += 1
                if rate_limit_waits > _MAX_RATE_LIMIT_RETRIES:
                    raise SolarEdgeApiError(
                        "SolarEdge API request limit reached; retry later"
                    )
                wait = _seconds_to_next_minute() if retry_after is None else retry_after
                await self._sleep(min(max(wait, 1), _MAX_RATE_LIMIT_WAIT_SECONDS))
                continue
            if status in {403, 404}:
                raise SolarEdgeSiteAccessError(
                    "The SolarEdge site does not exist or is not covered by this "
                    f"authorization{detail}"
                )
            if status >= 500:
                transient_failures += 1
                if transient_failures > _MAX_TRANSIENT_RETRIES:
                    raise SolarEdgeConnectionError(
                        f"SolarEdge API returned HTTP status {status}{detail}"
                    )
                await self._sleep(2**transient_failures)
                continue
            raise SolarEdgeApiError(
                f"SolarEdge API returned HTTP status {status}{detail}"
            )


def _seconds_to_next_minute() -> float:
    return 61 - time.time() % 60


def _int_header(headers: Mapping[str, str], name: str) -> int | None:
    try:
        return int(headers[name])
    except (KeyError, ValueError):
        return None


def _json_object(body: str) -> dict[str, Any]:
    try:
        payload = json.loads(body)
    except ValueError as err:
        raise SolarEdgeApiError("SolarEdge returned an unreadable response") from err
    if not isinstance(payload, dict):
        raise SolarEdgeApiError("SolarEdge returned an unexpected response")
    return payload


def _error_detail(body: str) -> str:
    """Return the readable part of a problem or gateway error, if any."""
    try:
        payload = json.loads(body)
    except ValueError:
        return ""
    if not isinstance(payload, dict):
        return ""
    for key in ("detail", "title", "message", "error_description"):
        if isinstance(value := payload.get(key), str) and value:
            return f": {value[:300]}"
    return ""
