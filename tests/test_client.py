"""Tests for the SolarEdge Monitoring API V2 client."""

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from aiohttp import ClientConnectionError

from custom_components.solaredge_history_downloader.client import (
    SolarEdgeApiError,
    SolarEdgeAuthError,
    SolarEdgeClient,
    SolarEdgeConnectionError,
    SolarEdgeCreditLimitError,
    SolarEdgeSiteAccessError,
)


class FakeResponse:
    """The part of an aiohttp response the client reads."""

    def __init__(self, status=200, body=None, headers=None) -> None:
        self.status = status
        self.headers = headers or {}
        self._body = json.dumps({} if body is None else body)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def text(self) -> str:
        return self._body


class FakeSession:
    """Return scripted responses and record the requests."""

    def __init__(self, *responses) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def make_client(*responses):
    session = FakeSession(*responses)
    sleeps: list[float] = []
    rejected: list[str | None] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    async def access_token(rejected_token: str | None = None) -> str:
        rejected.append(rejected_token)
        return "new" if rejected_token else "old"

    client = SolarEdgeClient(session, access_token, sleep=sleep)
    return client, session, sleeps, rejected


async def test_energy_request_format() -> None:
    client, session, _, _ = make_client(FakeResponse(body={"values": []}))
    rome = ZoneInfo("Europe/Rome")

    await client.get_energy(
        7, datetime(2026, 1, 1, tzinfo=rome), datetime(2026, 7, 1, tzinfo=rome), "MONTH"
    )

    url, kwargs = session.calls[0]
    assert url == "https://monitoringapi.solaredge.com/v2/sites/7/energy"
    assert kwargs["params"] == {
        "from": "2026-01-01T00:00:00+01:00",
        "to": "2026-07-01T00:00:00+02:00",
        "resolution": "MONTH",
        "unit": "WH",
    }
    assert kwargs["headers"] == {"Authorization": "Bearer old"}
    assert client.requests == 1


async def test_rejected_token_is_renewed_once() -> None:
    client, session, _, rejected = make_client(FakeResponse(401), FakeResponse())
    await client.get_site(7)
    assert rejected == [None, "old"]
    assert session.calls[1][1]["headers"] == {"Authorization": "Bearer new"}

    client, *_ = make_client(FakeResponse(401), FakeResponse(401))
    with pytest.raises(SolarEdgeAuthError):
        await client.get_site(7)


async def test_rate_limit_waits_and_retries() -> None:
    client, _, sleeps, _ = make_client(
        FakeResponse(
            429, headers={"retry-after": "17", "x-ratelimit-remaining-minute": "0"}
        ),
        FakeResponse(),
    )
    await client.get_site(7)
    assert sleeps == [17]
    assert client.requests == 1


async def test_last_call_of_the_minute_delays_the_next_one() -> None:
    client, _, sleeps, _ = make_client(
        FakeResponse(headers={"x-ratelimit-remaining-minute": "0"}), FakeResponse()
    )
    await client.get_site(7)
    assert sleeps == []
    await client.get_site(7)
    assert len(sleeps) == 1
    assert 1 <= sleeps[0] <= 61


async def test_credit_limit_is_not_retried() -> None:
    client, session, sleeps, _ = make_client(
        FakeResponse(429, headers={"x-ratelimit-remaining-minute": "5"})
    )
    with pytest.raises(SolarEdgeCreditLimitError):
        await client.get_site(7)
    assert len(session.calls) == 1
    assert sleeps == []


async def test_transient_failures_are_retried_then_reported() -> None:
    client, _, sleeps, _ = make_client(
        ClientConnectionError(), FakeResponse(503), FakeResponse()
    )
    await client.get_site(7)
    assert sleeps == [2, 4]

    client, session, _, _ = make_client(*[TimeoutError() for _ in range(4)])
    with pytest.raises(SolarEdgeConnectionError):
        await client.get_site(7)
    assert len(session.calls) == 4


@pytest.mark.parametrize("status", [403, 404])
async def test_inaccessible_site(status: int) -> None:
    client, *_ = make_client(FakeResponse(status, {"detail": "No access"}))
    with pytest.raises(SolarEdgeSiteAccessError, match="No access"):
        await client.get_site(7)


async def test_bad_request_reports_the_problem_detail() -> None:
    client, *_ = make_client(FakeResponse(400, {"detail": "Range too long"}))
    with pytest.raises(SolarEdgeApiError, match="400: Range too long"):
        await client.get_site(7)
