"""SolarEdge Monitoring API V2 history downloader."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from homeassistant.util import dt as dt_util

from .history import DownloadGranularity, EnergyInterval, aggregate_intervals

_ALL_TIME_START = datetime(2000, 1, 1, tzinfo=UTC)

# SolarEdge serves hourly data for the last year only and rejects a request that
# starts earlier. The two spare days cover long downloads and leap years.
_HOURLY_HISTORY_DAYS = 363

# Documented request limits are 24 hours, 1 month and 3 years. The day and month
# windows stay below them because a daylight saving change inside a window makes
# it one hour longer than the same calendar period.
_DAY_WINDOW_DAYS = 27
_MONTH_WINDOW_YEARS = 2


class SolarEdgeDataError(ValueError):
    """Raised when SolarEdge returns an incomplete or inconsistent payload."""


class HourlyHistoryError(SolarEdgeDataError):
    """Raised when hourly data does not cover the requested period."""


class MonitoringClient(Protocol):
    """Subset of the API client used by the downloader."""

    requests: int

    async def get_site(self, site_id: int) -> dict[str, Any]: ...

    async def get_energy(
        self, site_id: int, start: datetime, end: datetime, resolution: str
    ) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class SiteDataPeriod:
    """Validated SolarEdge site metadata used for a download."""

    site_id: int
    name: str
    timezone: ZoneInfo
    start: date
    end: date


@dataclass(frozen=True, slots=True)
class DownloadResult:
    """Complete in-memory SolarEdge history ready for reconstruction."""

    site: SiteDataPeriod
    intervals: list[EnergyInterval]
    requests: int
    hourly_start: date | None = None


@dataclass(frozen=True, slots=True)
class _Window:
    """One energy request."""

    resolution: str
    start: datetime
    end: datetime


class SolarEdgeHistoryDownloader:
    """Validate a site and download all requested production history."""

    def __init__(self, client: MonitoringClient, site_id: int) -> None:
        self._client = client
        self._site_id = site_id

    async def async_download(
        self,
        granularity: DownloadGranularity,
        *,
        start_date: date | None = None,
        allow_daily_fallback: bool = True,
    ) -> DownloadResult:
        """Download the site history from the requested or first available date.

        Hourly downloads use daily values for the part SolarEdge no longer serves
        hourly. Callers that cannot use daily values must disable the fallback.
        """
        now = dt_util.utcnow().replace(microsecond=0)
        details = await self._client.get_site(self._site_id)
        timezone = await _async_site_timezone(details)
        period = await self._client.get_energy(
            self._site_id, _ALL_TIME_START, now, "TOTAL"
        )
        site = _parse_site(self._site_id, details, period, timezone)

        first_day = max(start_date or site.start, site.start)
        if first_day > site.end:
            raise SolarEdgeDataError(
                "Requested start date is after the SolarEdge data period end"
            )
        end = min(_midnight(site.end + timedelta(days=1), timezone), now)

        hourly_start: date | None = None
        if granularity is DownloadGranularity.HOURLY:
            hourly_start = max(
                first_day,
                now.astimezone(timezone).date() - timedelta(days=_HOURLY_HISTORY_DAYS),
            )
            if hourly_start > first_day and not allow_daily_fallback:
                raise HourlyHistoryError(
                    "SolarEdge provides hourly data for the last year only, but the "
                    f"site history starts on {first_day.isoformat()}; this target "
                    "cannot be rebuilt from daily values and its older history "
                    "would be lost"
                )

        values: dict[datetime, tuple[str, Decimal]] = {}
        for window in _windows(granularity, first_day, hourly_start, end, timezone):
            response = await self._client.get_energy(
                self._site_id,
                window.start.astimezone(timezone),
                window.end.astimezone(timezone),
                window.resolution,
            )
            for timestamp, watt_hours in _parse_energy_values(response, window):
                start = _bucket_start(timestamp, window.resolution, timezone)
                # A bucket on the closing edge belongs to the next window.
                if not window.start <= start < window.end:
                    continue
                value = (window.resolution, watt_hours)
                if values.setdefault(start, value) != value:
                    raise SolarEdgeDataError(
                        "SolarEdge returned conflicting values for "
                        f"{start.astimezone(timezone).isoformat()}"
                    )

        if not values:
            raise SolarEdgeDataError(
                "SolarEdge returned no production values for the site data period"
            )

        source_intervals = [
            EnergyInterval(
                start=start,
                end=min(_bucket_end(start, resolution, timezone), end),
                watt_hours=watt_hours,
            )
            for start, (resolution, watt_hours) in sorted(values.items())
        ]
        return DownloadResult(
            site=site,
            intervals=aggregate_intervals(source_intervals, granularity, timezone),
            requests=self._client.requests,
            hourly_start=hourly_start,
        )


async def _async_site_timezone(details: dict[str, Any]) -> ZoneInfo:
    """Resolve the site timezone without blocking the event loop."""
    location = details.get("location")
    name = location.get("timezone") if isinstance(location, dict) else None
    if not isinstance(name, str) or not name:
        raise SolarEdgeDataError("SolarEdge site timezone is missing")
    try:
        timezone = await dt_util.async_get_time_zone(name)
    except (OSError, ValueError):
        # Malformed names raise instead of returning None.
        timezone = None
    if timezone is None:
        raise SolarEdgeDataError(f"SolarEdge returned an unknown timezone: {name}")
    return timezone


def _parse_site(
    site_id: int,
    details: dict[str, Any],
    total: dict[str, Any],
    timezone: ZoneInfo,
) -> SiteDataPeriod:
    returned_id = details.get("siteId")
    if returned_id is not None and str(returned_id) != str(site_id):
        raise SolarEdgeDataError(
            f"SolarEdge returned site {returned_id!r} instead of {site_id}"
        )

    # Without data, SolarEdge repeats the requested range as the data period.
    values = total.get("values")
    if (
        not isinstance(values, list)
        or not values
        or not isinstance(values[0], dict)
        or values[0].get("value") is None
    ):
        raise SolarEdgeDataError("SolarEdge has no production data for this site yet")
    period = total.get("period")
    if not isinstance(period, dict):
        raise SolarEdgeDataError("SolarEdge site data period is missing")
    start = _parse_timestamp(period.get("from")).astimezone(timezone).date()
    end = _parse_timestamp(period.get("to")).astimezone(timezone).date()
    if end < start:
        raise SolarEdgeDataError("SolarEdge site data period ends before it starts")

    return SiteDataPeriod(
        site_id=site_id,
        name=str(details.get("name") or site_id),
        timezone=timezone,
        start=start,
        end=end,
    )


def _windows(
    granularity: DownloadGranularity,
    first_day: date,
    hourly_start: date | None,
    end: datetime,
    timezone: ZoneInfo,
) -> Iterator[_Window]:
    """Split a download into requests, always starting on a bucket boundary."""
    if granularity is DownloadGranularity.HOURLY:
        assert hourly_start is not None
        hourly_from = _midnight(hourly_start, timezone)
        yield from _day_windows(first_day, min(hourly_from, end), timezone)
        while hourly_from < end:
            window_end = min(hourly_from + timedelta(hours=24), end)
            yield _Window("HOUR", hourly_from, window_end)
            hourly_from = window_end
    elif granularity is DownloadGranularity.DAILY:
        yield from _day_windows(first_day, end, timezone)
    elif granularity is DownloadGranularity.MONTHLY:
        month = first_day.replace(day=1)
        while (start := _midnight(month, timezone)) < end:
            month = month.replace(year=month.year + _MONTH_WINDOW_YEARS)
            yield _Window("MONTH", start, min(_midnight(month, timezone), end))
    else:
        yield _Window("YEAR", _midnight(date(first_day.year, 1, 1), timezone), end)


def _day_windows(day: date, end: datetime, timezone: ZoneInfo) -> Iterator[_Window]:
    while (start := _midnight(day, timezone)) < end:
        day += timedelta(days=_DAY_WINDOW_DAYS)
        yield _Window("DAY", start, min(_midnight(day, timezone), end))


def _parse_energy_values(
    payload: dict[str, Any], window: _Window
) -> list[tuple[datetime, Decimal]]:
    values = payload.get("values")
    if not isinstance(values, list):
        raise SolarEdgeDataError("SolarEdge energy values are missing")
    if (resolution := payload.get("resolution")) != window.resolution:
        raise SolarEdgeDataError(
            f"SolarEdge returned {resolution!r} data instead of {window.resolution}"
        )
    multiplier = _watt_hour_multiplier(payload.get("unit"))
    result: list[tuple[datetime, Decimal]] = []

    for item in values:
        if not isinstance(item, dict) or item.get("value") is None:
            continue
        timestamp = _parse_timestamp(item.get("timestamp"))
        try:
            value = Decimal(str(item["value"])) * multiplier
        except InvalidOperation as err:
            raise SolarEdgeDataError(
                f"Invalid SolarEdge energy value: {item['value']!r}"
            ) from err
        if not value.is_finite() or value < 0:
            raise SolarEdgeDataError(
                f"Invalid SolarEdge energy value: {item['value']!r}"
            )
        result.append((timestamp, value))
    return result


def _parse_timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise SolarEdgeDataError(f"Invalid SolarEdge timestamp: {value!r}")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as err:
        raise SolarEdgeDataError(f"Invalid SolarEdge timestamp: {value!r}") from err
    if parsed.tzinfo is None:
        raise SolarEdgeDataError(f"SolarEdge timestamp has no UTC offset: {value!r}")
    return parsed.astimezone(UTC)


def _watt_hour_multiplier(unit: Any) -> Decimal:
    multipliers = {
        "WH": Decimal(1),
        "KWH": Decimal(1000),
        "MWH": Decimal(1_000_000),
    }
    try:
        return multipliers[unit]
    except (KeyError, TypeError) as err:
        raise SolarEdgeDataError(
            f"Unsupported SolarEdge energy unit: {unit!r}"
        ) from err


# Bucket boundaries are returned in UTC: Python compares two datetimes of the same
# zone by wall clock, which merges the hour repeated when daylight saving ends.


def _midnight(day: date, timezone: ZoneInfo) -> datetime:
    return datetime.combine(day, time.min, timezone).astimezone(UTC)


def _bucket_start(timestamp: datetime, resolution: str, timezone: ZoneInfo) -> datetime:
    local = timestamp.astimezone(timezone)
    if resolution == "HOUR":
        return timestamp - timedelta(
            minutes=local.minute, seconds=local.second, microseconds=local.microsecond
        )
    if resolution == "DAY":
        return _midnight(local.date(), timezone)
    if resolution == "MONTH":
        return _midnight(local.date().replace(day=1), timezone)
    return _midnight(date(local.year, 1, 1), timezone)


def _bucket_end(start: datetime, resolution: str, timezone: ZoneInfo) -> datetime:
    if resolution == "HOUR":
        return start + timedelta(hours=1)
    day = start.astimezone(timezone).date()
    if resolution == "DAY":
        return _midnight(day + timedelta(days=1), timezone)
    if resolution == "MONTH":
        return _midnight((day + timedelta(days=31)).replace(day=1), timezone)
    return _midnight(date(day.year + 1, 1, 1), timezone)
