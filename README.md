# SolarEdge History Downloader

[![Marketplace Custom](https://img.shields.io/badge/Marketplace-Custom-41BDF5.svg)](https://www.home-assistant.io/integrations/marketplace/)
[![Validate](https://github.com/nicola-spreafico/home-assistant-solaredge-history-downloader/actions/workflows/validate.yml/badge.svg)](https://github.com/nicola-spreafico/home-assistant-solaredge-history-downloader/actions/workflows/validate.yml)
[![HACS Validation](https://github.com/nicola-spreafico/home-assistant-solaredge-history-downloader/actions/workflows/hacs.yml/badge.svg)](https://github.com/nicola-spreafico/home-assistant-solaredge-history-downloader/actions/workflows/hacs.yml)
[![GitHub Release](https://img.shields.io/github/v/release/nicola-spreafico/home-assistant-solaredge-history-downloader?include_prereleases)](https://github.com/nicola-spreafico/home-assistant-solaredge-history-downloader/releases)
[![GitHub Last Commit](https://img.shields.io/github/last-commit/nicola-spreafico/home-assistant-solaredge-history-downloader)](https://github.com/nicola-spreafico/home-assistant-solaredge-history-downloader/commits)
[![GitHub Issues](https://img.shields.io/github/issues/nicola-spreafico/home-assistant-solaredge-history-downloader)](https://github.com/nicola-spreafico/home-assistant-solaredge-history-downloader/issues)
[![License: GPL-3.0](https://img.shields.io/github/license/nicola-spreafico/home-assistant-solaredge-history-downloader)](LICENSE)
[![Buy Me a Pizza](https://img.shields.io/badge/Buy%20me%20a%20pizza-%F0%9F%8D%95-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/mf3ebnouct)

<p align="center">
  <img src="custom_components/solaredge_history_downloader/brand/icon.png" alt="SolarEdge History Downloader">
</p>

**Rebuild the history of an existing Home Assistant `utility_meter` from the production data SolarEdge already has: it downloads years of energy readings from the Monitoring API and writes them back into the meter — after validation, in a single guarded transaction.**

## Why this integration exists

> *"Do you have a SolarEdge installation that has been producing energy for
> years, but you configured the Home Assistant `utility_meter` only recently?
> Your energy dashboard then starts from zero and has no historical
> production."*

> *"Does your utility meter contain gaps, incorrect values, or a broken history
> after a configuration change? Do you want to rebuild it from the production
> data that SolarEdge still has available?"*

SolarEdge History Downloader was created for these cases. It downloads
historical production data from the SolarEdge Monitoring API and can rebuild an
existing Home Assistant `utility_meter` from that data. It does not create a
new sensor and it does not replace the SolarEdge integration.

## Safety first

`update_history` permanently rewrites recorder data. Use it as a maintenance
tool, not as a routine automation.

Before every replacement:

1. Create and verify a full Home Assistant backup.
2. Test the process with a non-critical utility meter first.
3. Confirm the SolarEdge site, target entity, granularity, and expected period.
4. Run `inspect_history` before `update_history` when you are unsure what data
   SolarEdge can provide.

The integration validates the target, credentials, site, meter settings, and
complete downloaded dataset before deleting anything. Raw states and recorder
statistics are replaced in one database transaction. If that transaction
fails, it is rolled back. The destructive action also requires the exact
confirmation value `REPLACE`.

Both actions can be run by Home Assistant administrators only. The integration
reads SolarEdge data with an OAuth authorization that Home Assistant stores; no
key or token is ever part of an action call, a response, or a trace.

## Requirements

- Home Assistant 2025.12.0 or newer.
- The Marketplace (built into Home Assistant 2026.11 and newer), HACS on older
  versions, or a manual installation of the custom component.
- Recorder enabled. If the target sensor is excluded by the recorder filter,
  raw states are skipped and only long-term statistics are replaced.
- A target energy sensor (Wh, kWh, or MWh). Utility meters are recognized
  generically — the standard `utility_meter` integration and any custom
  integration whose sensor extends it (exposing the same cycle, tariff, and
  cron attributes) — and their history is reconstructed per reset cycle. Any
  other sensor is accepted with `target_type: sensor` and receives a
  cumulative lifetime total.
- A SolarEdge account that **owns** the site. SolarEdge lets only the site owner
  authorize an application; if your account is not the owner, ask your installer
  to set you as the site owner.
- A free SolarEdge developer account.

The integration has no additional Python dependencies.

Tariff meters and custom cron reset schedules are not supported because their
period boundaries cannot be reconstructed reliably from SolarEdge production
points alone.

## Installation

### Marketplace (Home Assistant 2026.11 or newer)

[![Open in the Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=nicola-spreafico&repository=home-assistant-solaredge-history-downloader&category=integration)

The Marketplace is built into Home Assistant and replaces HACS. Use the button
above, or:

1. Open **Settings > Marketplace** and select **Add from link**.
2. Enter `nicola-spreafico/home-assistant-solaredge-history-downloader` and
   select **Add**. Connect your GitHub account if the Marketplace asks for it.
3. Open **SolarEdge History Downloader** in the list and select **Install**.
4. Restart Home Assistant if a repair asks for it.

### HACS (Home Assistant 2026.10 or older)

Use [Install SolarEdge History Downloader with HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=nicola-spreafico&repository=home-assistant-solaredge-history-downloader&category=integration), or:

1. Open HACS.
2. Add this repository as a custom repository, with the **Integration** type.
3. Install **SolarEdge History Downloader**.
4. Restart Home Assistant.

### Manual installation

Copy `custom_components/solaredge_history_downloader` into the Home Assistant
`custom_components` directory, then restart Home Assistant.

### Connect your SolarEdge site

SolarEdge shut down the Monitoring API V1 and its API keys in November 2026. The
integration uses the V2 API, where the site owner authorizes an application.

1. Sign in to the [SolarEdge developer console](https://developer.solaredge.com)
   with your SolarEdge account and complete the developer profile. The Free tier
   is enough.
2. Create an application:

   | Setting | Value |
   | --- | --- |
   | Service | Monitoring API |
   | Access type | **Site Access** |
   | Origin URL | `https://my.home-assistant.io` |
   | Redirect URI | `https://my.home-assistant.io/redirect/oauth` |
   | Returned URL | Leave empty |
   | Scope | `SITE_DATA` |

3. Copy the client ID and the client secret. The secret is shown only once.
4. In Home Assistant, open **Settings > Devices & services > Add integration** and
   select **SolarEdge History Downloader**.
5. Enter the client ID and the client secret.
6. Follow the link to SolarEdge, sign in as the site owner, and approve the
   access. You land on a My Home Assistant page that says *This link has invalid
   parameters*. This is expected: SolarEdge does not return a parameter that page
   needs.
7. Copy the full address of that page, paste it into the Home Assistant dialog,
   and submit it right away. The code in the address works only once; do not share
   it.

If SolarEdge shows *Configuration Error 400.2* instead of the sign-in page, it does
not recognize the client ID. Either the ID was mistyped, or the application was
deleted and created again: the new one has a different client ID and secret. In
**Settings > Devices & services**, open the three-dot menu, select **Application
credentials**, and delete the old entry. Then add the integration again with the
current values.

The site is read from the address. One authorization covers one site: add the
integration again for each other site.

SolarEdge cancels an authorization that is not renewed for 14 days, so the
integration renews it once a day. If Home Assistant stays off for longer, it asks
you to authorize the site again.

The actions are available under **Developer tools > Actions**.

### Upgrade from 1.x

Version 1.x no longer works because SolarEdge shut down the API it used.

1. Remove the `solaredge_history_downloader:` block from `configuration.yaml` and
   its key from `secrets.yaml`.
2. Update the integration, restart Home Assistant, and connect your site as
   described above.
3. Remove `api_key` from your action calls. `site_id` is now optional when only
   one site is configured.

## How to use it

There are two actions. Start with Action 1 when you need to understand what
SolarEdge can provide; use Action 2 only after reviewing the result and
creating a backup.

## Action 1: inspect the available history

### What it does

`solaredge_history_downloader.inspect_history` downloads SolarEdge data from a
requested start date and reports the data period and points that were actually
returned. It is completely read-only: it does not change utility-meter
states, recorder history, or recorder statistics.

This is the recommended first step when you need to answer questions such as:

- When does SolarEdge's data period really begin for this site?
- Does SolarEdge have data for the date I want to restore?
- How many points will be downloaded at the selected granularity?

### How to use it

Open **Developer tools > Actions**, select
`solaredge_history_downloader.inspect_history`, fill in the fields, and run
the action. The equivalent YAML is:

```yaml
action: solaredge_history_downloader.inspect_history
data:
  start_date: "2021-01-01"
  granularity: monthly
```

### Parameters

| Parameter | Required | What it does |
| --- | --- | --- |
| `site_id` | No | Selects the configured SolarEdge site. Required only when several sites are configured. |
| `start_date` | Yes | Earliest date to request. A date before the site's first data is moved to that first date. |
| `granularity` | Yes | Selects `hourly`, `daily`, `monthly`, `annual`, or `lifetime` aggregation. |

### Successful output

The action returns a response like this:

```yaml
status: success
site_id: 123456
site_name: Home
site_timezone: Europe/Rome
granularity: monthly
requested_start: "2021-01-01"
data_period_start: "2025-01-07"
data_period_end: "2026-07-14"
source_start: "2025-01-01"
source_end: "2026-07-14"
hourly_start: null
api_requests: 3
downloaded_points: 19
```

`data_period_start` and `data_period_end` describe the period reported by the
SolarEdge site metadata. `source_start` and `source_end` describe the points
that were actually returned after the requested date and aggregation were
applied. `hourly_start` is the first day with hourly values in an `hourly`
download.

## Action 2: rebuild utility-meter history

### What it does

`solaredge_history_downloader.update_history` downloads and validates the
SolarEdge production history, reconstructs the selected utility-meter cycle,
and permanently replaces the target entity's:

- raw state history;
- short-term statistics;
- long-term statistics.

After the database replacement, the integration calibrates the live utility
meter to the latest reconstructed cycle value. This lets the meter continue
from the repaired history instead of jumping back to an unrelated value.

### How to use it

1. Run `inspect_history` and review the returned period and point count.
2. Create and verify a full Home Assistant backup.
3. Open **Developer tools > Actions**.
4. Select `solaredge_history_downloader.update_history`.
5. Fill in the parameters, type `REPLACE` in the confirmation field, and run
   the action manually.

Equivalent YAML:

```yaml
action: solaredge_history_downloader.update_history
data:
  target_entity: sensor.my_solaredge_utility_meter
  target_type: meter
  granularity: monthly
  confirm_replacement: REPLACE
```

### Parameters

| Parameter | Required | What it does |
| --- | --- | --- |
| `site_id` | No | Selects the configured SolarEdge site. Required only when several sites are configured. |
| `target_entity` | Yes | Selects the energy sensor whose history will be replaced. |
| `target_type` | Yes | Declares the target as `meter` or `sensor`. A `meter` (from any integration) is reconstructed per reset cycle and calibrated afterwards; a `sensor` gets a cumulative lifetime total. The action is blocked when the declaration does not match the loaded entity. |
| `granularity` | Yes | Selects `hourly`, `daily`, `monthly`, `annual`, or `lifetime` source aggregation. |
| `confirm_replacement` | Yes | Must be exactly `REPLACE`; prevents accidental destructive calls. |

### Successful output

The action returns a response like this:

```yaml
status: success
target_entity: sensor.solar_production_monthly
site_id: 123456
site_name: Home
site_timezone: Europe/Rome
granularity: daily
source_start: "2021-05-12"
source_end: "2025-12-31"
hourly_start: null
api_requests: 65
downloaded_points: 1695
deleted_states: 2500
deleted_short_term_statistics: 1800
deleted_long_term_statistics: 1600
imported_states: 1695
imported_long_term_statistics: 1695
calibrated_value: "284.42"
```

The counts describe the recorder rows removed and inserted by the replacement.
Short-term statistics are removed but are not fabricated from hourly-or-coarser
source data; Home Assistant resumes creating current short-term statistics
normally after the action.

## Supported granularity and meter rules

| Value | Result |
| --- | --- |
| `hourly` | One point per available hour of the last year, one point per day before that |
| `daily` | One point per available day |
| `monthly` | One point per calendar month |
| `annual` | One point per calendar year |
| `lifetime` | One point for the complete site period |

The requested source must be at least as fine as the target meter cycle. For
example, hourly data can rebuild a monthly meter, while annual data cannot
truthfully rebuild a monthly meter and is rejected. Hourly is the finest
resolution exposed by this integration, so a quarter-hourly utility meter
cannot be reconstructed.

SolarEdge provides hourly data for the last year only. For older dates an
`hourly` download uses daily values, so the older history is kept. Daily values
cannot rebuild an hourly meter, or a meter whose offset is not a whole number of
days: for those targets the action stops before changing anything if the site
history is older than one year.

Offsets are supported only when source bucket boundaries can represent them
without splitting SolarEdge values. Monthly, annual, and lifetime operations
therefore require a zero meter offset.

## Possible errors

The integration validates inputs before touching recorder data. Common errors
include:

| Error | Meaning |
| --- | --- |
| `No SolarEdge site is configured and loaded` | Add the integration, or check its status, under **Settings > Devices & services**. |
| `SolarEdge site ... is not configured or not loaded` | The `site_id` does not match a configured site. |
| `Several SolarEdge sites are configured; specify site_id` | Add `site_id` to the action. |
| `SolarEdge authorization expired or was revoked` | Authorize the site again from the notification in **Devices & services**. |
| `The SolarEdge site does not exist or is not covered by this authorization` | The site ID is incorrect, or another site was authorized. |
| `SolarEdge monthly credit limit reached` | The monthly allowance of your developer account is used up. Wait for the next billing cycle. |
| `SolarEdge API request limit reached; retry later` | SolarEdge kept refusing calls after several waits. |
| `SolarEdge provides hourly data for the last year only...` | The target needs hourly values for a period SolarEdge no longer serves hourly. Use a coarser meter. |
| `Unauthorized` | The user running the action is not an administrator. |
| `Unable to reach the SolarEdge API` | Home Assistant could not connect to SolarEdge. |
| `SolarEdge returned no production values...` | The selected site/date range returned no usable data. |
| `Home Assistant recorder is not ready` | Wait until Recorder has finished starting. |
| `Entity ... is excluded from recorder` | Add the target entity to the Recorder include filter. |
| `A history update is already running...` | Another replacement for the same meter is still running. |
| `Recorder history replacement failed; the database transaction was rolled back` | The database replacement failed; the transaction was rolled back. |
| `Granularity or offset validation errors` | The selected source resolution cannot reconstruct the target meter safely. |

If live calibration fails after a successful database replacement, the action
reports the calibration error while the historical transaction remains
completed. In that case, rerun the standard `utility_meter.calibrate` action
with the latest reconstructed value, or restore the backup.

## SolarEdge API limits

The Free tier of a SolarEdge developer account includes 2,000 credits per month
and 10 calls per minute. One successful call uses one credit. SolarEdge also
limits the period of a single call, so the number of calls depends on the
granularity:

| Granularity | Calls |
| --- | --- |
| `hourly` | About 365 for the last year, plus the daily calls for older dates |
| `daily` | About 14 per year of history |
| `monthly` | 1 every 2 years of history |
| `annual`, `lifetime` | 1 |

Every action uses two more calls to read the site and its data period. The
response reports the total as `api_requests`.

Downloads are sequential and wait when the per-minute limit is reached. On the
Free tier a full year of hourly data takes about 40 minutes. The action keeps
running if you close the browser, but its response is then lost.

## How the replacement works

For `update_history`, the integration:

1. Validates the target utility meter, Recorder, cycle, offset, and unit.
2. Validates the authorization and the site through SolarEdge site details.
3. Reads the site's actual data period and timezone.
4. Downloads all requested points and chunks requests where required.
5. Converts units, sorts points, removes duplicates, and validates the data.
6. Reconstructs utility-meter states and monotonic long-term statistics.
7. Replaces raw states and recorder statistics atomically. Recorder-excluded
   targets get no raw states: stale states are deleted and only statistics
   rows are written.
8. Calibrates the live sensor to the latest reconstructed value when its
   integration provides a `calibrate` action; otherwise this step is skipped
   and `calibrated_value` is null in the response.

