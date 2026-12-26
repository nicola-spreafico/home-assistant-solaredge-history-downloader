"""Implementation of the SolarEdge history update action."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from typing import Any

import voluptuous as vol
from homeassistant.components.recorder import get_instance
from homeassistant.components.sensor import ATTR_STATE_CLASS
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    ATTR_UNIT_OF_MEASUREMENT,
)
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .client import (
    SolarEdgeApiError,
    SolarEdgeAuthError,
    SolarEdgeClient,
    SolarEdgeCreditLimitError,
    SolarEdgeSiteAccessError,
)
from .const import (
    CONF_CONFIRM_REPLACEMENT,
    CONF_GRANULARITY,
    CONF_SITE_ID,
    CONF_START_DATE,
    CONF_TARGET_ENTITY,
    CONF_TARGET_TYPE,
    CONFIRM_REPLACEMENT,
    DATA_LOCKS,
    DOMAIN,
    TARGET_TYPE_METER,
    TARGET_TYPE_SENSOR,
)
from .history import (
    DownloadGranularity,
    MeterCycle,
    reconstruct_history,
    standard_statistic_rows,
    validate_granularity_for_meter,
)
from .meter import SERVICE_CALIBRATE, TargetMeter, resolve_target_meter
from .recorder import async_replace_history
from .solaredge_api import (
    DownloadResult,
    HourlyHistoryError,
    SolarEdgeDataError,
    SolarEdgeHistoryDownloader,
)

_LOGGER = logging.getLogger(__name__)

# Field of the utility meter "calibrate" action. Defined here because Home
# Assistant removed the constant from utility_meter.const.
ATTR_VALUE = "value"

SERVICE_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_SITE_ID): vol.All(vol.Coerce(int), vol.Range(min=1)),
        vol.Required(CONF_TARGET_ENTITY): cv.entity_id,
        vol.Required(CONF_TARGET_TYPE): vol.In([TARGET_TYPE_METER, TARGET_TYPE_SENSOR]),
        vol.Required(CONF_GRANULARITY): vol.In(
            [granularity.value for granularity in DownloadGranularity]
        ),
        vol.Required(CONF_CONFIRM_REPLACEMENT): vol.In([CONFIRM_REPLACEMENT]),
    }
)

INSPECT_SERVICE_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_SITE_ID): vol.All(vol.Coerce(int), vol.Range(min=1)),
        vol.Required(CONF_START_DATE): cv.date,
        vol.Required(CONF_GRANULARITY): vol.In(
            [granularity.value for granularity in DownloadGranularity]
        ),
    }
)


async def async_update_history(
    hass: HomeAssistant, call: ServiceCall
) -> ServiceResponse:
    """Download and atomically replace one utility meter's recorder history."""
    entry = _resolve_entry(hass, call)
    entity_id: str = call.data[CONF_TARGET_ENTITY]
    lock = _target_lock(hass, entity_id)
    if lock.locked():
        raise ServiceValidationError(
            f"A history update is already running for {entity_id}"
        )

    async with lock:
        target = resolve_target_meter(
            hass,
            entity_id,
            declared_meter=call.data[CONF_TARGET_TYPE] == TARGET_TYPE_METER,
        )
        write_states = _validate_recorder_target(hass, target)
        granularity = DownloadGranularity(call.data[CONF_GRANULARITY])
        try:
            validate_granularity_for_meter(granularity, target.cycle, target.offset)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        download = await _async_download(
            hass,
            entry,
            granularity,
            # Daily values can only fill whole days of the meter cycle.
            allow_daily_fallback=(
                target.cycle is not MeterCycle.HOURLY
                and not target.offset % timedelta(days=1)
            ),
        )
        try:
            points = reconstruct_history(
                download.intervals,
                target.cycle,
                dt_util.get_default_time_zone(),
                target.unit,
                target.offset,
            )
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        state = hass.states.get(entity_id)
        if state is None:
            raise ServiceValidationError(
                f"Entity {entity_id} disappeared before history replacement"
            )

        try:
            replacement = await async_replace_history(
                hass,
                entity_id=entity_id,
                name=target.name,
                unit=target.unit,
                attributes=_recorded_attributes(dict(state.attributes)),
                points=points if write_states else [],
                stat_rows=standard_statistic_rows(points),
                last_reset=_last_reset(state.attributes),
                continue_live_statistics=write_states,
            )
        except Exception as err:
            raise HomeAssistantError(
                "Recorder history replacement failed; the database transaction "
                "was rolled back"
            ) from err
        calibrated_value: str | None = None
        if target.calibrate_domain is not None:
            calibrated_value = format(points[-1].state, "f")
            await hass.services.async_call(
                target.calibrate_domain,
                SERVICE_CALIBRATE,
                {
                    ATTR_ENTITY_ID: entity_id,
                    ATTR_VALUE: calibrated_value,
                },
                blocking=True,
            )

    return {
        "status": "success",
        "target_entity": entity_id,
        "target_type": call.data[CONF_TARGET_TYPE],
        "site_id": download.site.site_id,
        "site_name": download.site.name,
        "site_timezone": str(download.site.timezone),
        "granularity": granularity.value,
        "source_start": download.site.start.isoformat(),
        "source_end": download.site.end.isoformat(),
        "hourly_start": _isoformat(download.hourly_start),
        "api_requests": download.requests,
        "downloaded_points": len(download.intervals),
        "deleted_states": replacement.deleted_states,
        "deleted_short_term_statistics": (replacement.deleted_short_term_statistics),
        "deleted_long_term_statistics": replacement.deleted_long_term_statistics,
        "imported_states": replacement.imported_states,
        "imported_long_term_statistics": (replacement.imported_long_term_statistics),
        "imported_short_term_statistics": (replacement.imported_short_term_statistics),
        "calibrated_value": calibrated_value,
    }


async def async_inspect_history(
    hass: HomeAssistant, call: ServiceCall
) -> ServiceResponse:
    """Download history for inspection without modifying recorder data."""
    entry = _resolve_entry(hass, call)
    granularity = DownloadGranularity(call.data[CONF_GRANULARITY])
    requested_start: date = call.data[CONF_START_DATE]
    download = await _async_download(
        hass, entry, granularity, start_date=requested_start
    )
    timezone = download.site.timezone
    last_instant = download.intervals[-1].end - timedelta(microseconds=1)
    return {
        "status": "success",
        "site_id": download.site.site_id,
        "site_name": download.site.name,
        "site_timezone": str(download.site.timezone),
        "granularity": granularity.value,
        "requested_start": requested_start.isoformat(),
        "data_period_start": download.site.start.isoformat(),
        "data_period_end": download.site.end.isoformat(),
        "source_start": download.intervals[0]
        .start.astimezone(timezone)
        .date()
        .isoformat(),
        "source_end": last_instant.astimezone(timezone).date().isoformat(),
        "hourly_start": _isoformat(download.hourly_start),
        "api_requests": download.requests,
        "downloaded_points": len(download.intervals),
    }


def _resolve_entry(hass: HomeAssistant, call: ServiceCall) -> ConfigEntry:
    """Return the authorized site selected by the action."""
    entries = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.state is ConfigEntryState.LOADED
    ]
    site_id = call.data.get(CONF_SITE_ID)
    if site_id is not None:
        entries = [entry for entry in entries if entry.data[CONF_SITE_ID] == site_id]
        if not entries:
            raise ServiceValidationError(
                f"SolarEdge site {site_id} is not configured or not loaded; add it "
                "under Settings > Devices & services"
            )
    if not entries:
        raise ServiceValidationError(
            "No SolarEdge site is configured and loaded; add the integration under "
            "Settings > Devices & services"
        )
    if len(entries) > 1:
        raise ServiceValidationError(
            "Several SolarEdge sites are configured; specify site_id"
        )
    return entries[0]


async def _async_download(
    hass: HomeAssistant,
    entry: ConfigEntry,
    granularity: DownloadGranularity,
    *,
    start_date: date | None = None,
    allow_daily_fallback: bool = True,
) -> DownloadResult:
    client = SolarEdgeClient(async_get_clientsession(hass), entry.runtime_data)
    try:
        return await SolarEdgeHistoryDownloader(
            client, entry.data[CONF_SITE_ID]
        ).async_download(
            granularity,
            start_date=start_date,
            allow_daily_fallback=allow_daily_fallback,
        )
    except SolarEdgeAuthError as err:
        entry.async_start_reauth(hass)
        raise HomeAssistantError(
            f"{err}; authorize the site again under Settings > Devices & services"
        ) from err
    except (
        HourlyHistoryError,
        SolarEdgeCreditLimitError,
        SolarEdgeSiteAccessError,
    ) as err:
        raise ServiceValidationError(str(err)) from err
    except (SolarEdgeApiError, SolarEdgeDataError) as err:
        raise HomeAssistantError(str(err)) from err
    except Exception as err:
        _LOGGER.error("Unexpected SolarEdge download failure (%s)", type(err).__name__)
        raise HomeAssistantError("Unexpected SolarEdge download failure") from err


def _isoformat(value: date | None) -> str | None:
    return None if value is None else value.isoformat()


def _validate_recorder_target(hass: HomeAssistant, target: TargetMeter) -> bool:
    """Check recorder readiness; return whether raw states should be written.

    Recorder-excluded targets (for example meters that keep only long-term
    statistics) get statistics replaced without importing raw states.
    """
    recorder = get_instance(hass)
    if not recorder.is_running or not recorder.async_db_ready.done():
        raise ServiceValidationError("Home Assistant recorder is not ready")
    return recorder.entity_filter is None or recorder.entity_filter(target.entity_id)


def _last_reset(attributes: Mapping[str, Any]) -> datetime | None:
    """Read the target's last_reset so the seed row matches live compilation."""
    last_reset = attributes.get("last_reset")
    if isinstance(last_reset, datetime):
        return last_reset
    if isinstance(last_reset, str):
        return dt_util.parse_datetime(last_reset)
    return None


def _recorded_attributes(attributes: dict[str, Any]) -> dict[str, Any]:
    retained = {
        ATTR_DEVICE_CLASS,
        ATTR_FRIENDLY_NAME,
        ATTR_STATE_CLASS,
        ATTR_UNIT_OF_MEASUREMENT,
    }
    return {key: value for key, value in attributes.items() if key in retained}


def _target_lock(hass: HomeAssistant, entity_id: str) -> asyncio.Lock:
    domain_data = hass.data.setdefault(DOMAIN, {})
    locks: dict[str, asyncio.Lock] = domain_data.setdefault(DATA_LOCKS, {})
    return locks.setdefault(entity_id, asyncio.Lock())
