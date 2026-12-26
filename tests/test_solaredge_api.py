"""Tests for the SolarEdge Monitoring API V2 downloader."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from homeassistant.util import dt as dt_util

from custom_components.solaredge_history_downloader import solaredge_api
from custom_components.solaredge_history_downloader.history import (
    DownloadGranularity,
    MeterCycle,
    reconstruct_history,
)
from custom_components.solaredge_history_downloader.solaredge_api import (
    HourlyHistoryError,
    SolarEdgeDataError,
    SolarEdgeHistoryDownloader,
)

ROME = ZoneInfo("Europe/Rome")
LIMITS = {
    "HOUR": timedelta(hours=24),
    "DAY": timedelta(days=28),
    "MONTH": timedelta(days=3 * 365),
}


class FakeClient:
    """Serve 100 Wh per bucket and enforce the documented request limits."""

    def __init__(self, now: datetime, first: str, **overrides) -> None:
        self.now = now
        self.first = datetime.fromisoformat(first)
        self.timezone = "Europe/Rome"
        self.unit = "WH"
        self.value = 100
        self.has_data = True
        self.extra_values: list[dict] = []
        self.requests = 0
        self.calls: list[tuple[str, datetime, datetime]] = []
        for key, value in overrides.items():
            setattr(self, key, value)

    async def get_site(self, site_id: int) -> dict:
        self.requests += 1
        return {
            "siteId": site_id,
            "name": "Home",
            "location": {"timezone": self.timezone},
        }

    async def get_energy(self, site_id, start, end, resolution) -> dict:
        self.requests += 1
        assert start < end <= self.now
        if resolution == "TOTAL":
            return {
                "period": {
                    "from": self.first.isoformat(),
                    "to": self.now.astimezone(ROME).isoformat(),
                },
                "resolution": "TOTAL",
                "unit": "WH",
                "values": [
                    {
                        "timestamp": self.first.isoformat(),
                        "value": 1 if self.has_data else None,
                    }
                ],
            }

        self.calls.append((resolution, start, end))
        elapsed = end.astimezone(UTC) - start.astimezone(UTC)
        if resolution in LIMITS:
            assert elapsed <= LIMITS[resolution]
        if resolution == "HOUR":
            assert self.now - start.astimezone(UTC) < timedelta(days=365)

        values = []
        cursor = start.astimezone(UTC)
        while cursor < end:
            local = cursor.astimezone(ROME)
            values.append({"timestamp": local.isoformat(), "value": self.value})
            midnight = local.replace(hour=0, minute=0)
            if resolution == "HOUR":
                cursor += timedelta(hours=1)
            elif resolution == "DAY":
                cursor = (midnight + timedelta(days=1)).astimezone(UTC)
            elif resolution == "MONTH":
                month = (midnight.replace(day=1) + timedelta(days=32)).replace(day=1)
                cursor = month.astimezone(UTC)
            else:
                cursor = midnight.replace(
                    year=local.year + 1, month=1, day=1
                ).astimezone(UTC)
        return {
            "period": {},
            "resolution": resolution,
            "unit": self.unit,
            "values": values + self.extra_values,
        }


@pytest.fixture
def now(monkeypatch) -> datetime:
    value = datetime(2026, 12, 26, 15, 30, tzinfo=UTC)
    monkeypatch.setattr(dt_util, "utcnow", lambda: value)
    return value


async def download(client, granularity, **kwargs):
    return await SolarEdgeHistoryDownloader(client, 7).async_download(
        granularity, **kwargs
    )


async def test_monthly_download_is_split_and_aligned(now) -> None:
    client = FakeClient(now, "2021-05-12T10:00:00+02:00")
    result = await download(client, DownloadGranularity.MONTHLY)

    assert [call[1].isoformat() for call in client.calls] == [
        "2021-05-01T00:00:00+02:00",
        "2023-05-01T00:00:00+02:00",
        "2025-05-01T00:00:00+02:00",
    ]
    assert len(result.intervals) == 68
    assert result.intervals[-1].end == now
    assert result.site.start == date(2021, 5, 12)
    assert result.requests == 5


async def test_daily_download_covers_every_day_once(now) -> None:
    client = FakeClient(now, "2025-01-07T00:00:00+01:00")
    result = await download(client, DownloadGranularity.DAILY)

    days = [point.start.astimezone(ROME).date() for point in result.intervals]
    assert days == [date(2025, 1, 7) + timedelta(days=i) for i in range(719)]


async def test_hourly_download_uses_daily_values_beyond_one_year(now) -> None:
    client = FakeClient(now, "2025-06-01T00:00:00+02:00")
    result = await download(client, DownloadGranularity.HOURLY)

    assert result.hourly_start == date(2025, 12, 28)
    lengths = [point.end - point.start for point in result.intervals]
    assert lengths[:210] == [
        # 26 October 2025 lasts 25 hours in Rome.
        timedelta(hours=25 if day == 147 else 24)
        for day in range(210)
    ]
    assert set(lengths[210:-1]) == {timedelta(hours=1)}
    for previous, current in zip(result.intervals, result.intervals[1:], strict=False):
        assert previous.end == current.start
    assert result.intervals[-1].end == now

    points = reconstruct_history(result.intervals, MeterCycle.DAILY, ROME, "Wh")
    october_25h_day = [
        point
        for point in points
        if point.start.astimezone(ROME).date() == date(2026, 10, 25)
    ]
    assert len(october_25h_day) == 25
    assert october_25h_day[-1].state == Decimal(2500)


async def test_hourly_download_without_fallback_is_refused_early(now) -> None:
    client = FakeClient(now, "2025-06-01T00:00:00+02:00")
    with pytest.raises(HourlyHistoryError, match="last year only"):
        await download(client, DownloadGranularity.HOURLY, allow_daily_fallback=False)
    assert client.calls == []

    recent = FakeClient(now, "2026-12-20T00:00:00+01:00")
    result = await download(
        recent, DownloadGranularity.HOURLY, allow_daily_fallback=False
    )
    assert result.hourly_start == date(2026, 12, 20)


@pytest.mark.parametrize(
    ("granularity", "points"),
    [(DownloadGranularity.ANNUAL, 3), (DownloadGranularity.LIFETIME, 1)],
)
async def test_yearly_values(now, granularity, points) -> None:
    client = FakeClient(now, "2024-03-01T00:00:00+01:00")
    result = await download(client, granularity)
    assert [call[0] for call in client.calls] == ["YEAR"]
    assert len(result.intervals) == points
    assert sum(point.watt_hours for point in result.intervals) == 300


async def test_start_date_is_limited_to_the_data_period(now) -> None:
    client = FakeClient(now, "2026-11-10T00:00:00+01:00")
    early = await download(
        client, DownloadGranularity.DAILY, start_date=date(2010, 1, 1)
    )
    assert early.intervals[0].start.astimezone(ROME).date() == date(2026, 11, 10)
    with pytest.raises(SolarEdgeDataError, match="after the SolarEdge data period"):
        await download(client, DownloadGranularity.DAILY, start_date=date(2027, 1, 1))


async def test_kwh_values_are_converted(now) -> None:
    client = FakeClient(now, "2026-12-01T00:00:00+01:00", unit="KWH", value=1.25)
    result = await download(client, DownloadGranularity.MONTHLY)
    assert [point.watt_hours for point in result.intervals] == [Decimal("1250.00")]


async def test_null_values_are_skipped(now) -> None:
    client = FakeClient(now, "2026-12-01T00:00:00+01:00", value=None)
    with pytest.raises(SolarEdgeDataError, match="no production values"):
        await download(client, DownloadGranularity.DAILY)


async def test_site_without_data(now) -> None:
    client = FakeClient(now, "2026-12-01T00:00:00+01:00", has_data=False)
    with pytest.raises(SolarEdgeDataError, match="no production data"):
        await download(client, DownloadGranularity.DAILY)


async def test_conflicting_values_are_rejected(now) -> None:
    client = FakeClient(
        now,
        "2026-12-01T00:00:00+01:00",
        extra_values=[{"timestamp": "2026-12-02T00:00:00+01:00", "value": 5}],
    )
    with pytest.raises(SolarEdgeDataError, match="conflicting"):
        await download(client, DownloadGranularity.DAILY)


@pytest.mark.parametrize("name", ["Mars/Olympus", "../etc/passwd", "/etc"])
async def test_unknown_timezone(now, name) -> None:
    client = FakeClient(now, "2026-12-01T00:00:00+01:00", timezone=name)
    with pytest.raises(SolarEdgeDataError, match="unknown timezone"):
        await download(client, DownloadGranularity.DAILY)


async def test_timezone_is_resolved_with_the_async_helper(now, monkeypatch) -> None:
    async def no_time_zone(_: str) -> None:
        return None

    monkeypatch.setattr(
        solaredge_api.dt_util, "async_get_time_zone", no_time_zone, raising=True
    )
    client = FakeClient(now, "2026-12-01T00:00:00+01:00")
    with pytest.raises(SolarEdgeDataError, match="unknown timezone"):
        await download(client, DownloadGranularity.DAILY)
