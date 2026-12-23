# Shared system configuration

## Purpose

`system.json` is the canonical, non-secret source for system properties that must agree across the old interface, new interface, shared PHP calculations and Raspberry Pi automation.

Phase 3 introduced the file and schema. Phase 4 added independently tested PHP and Python readers. Both GUIs consume shared values through the PHP reader, and Raspberry Pi automation consumes its battery limits, power caps and installation timezone through the Python reader.

## Location

- Configuration: [`common/config/system.json`](../../../common/config/system.json)
- JSON Schema: [`common/config/system.schema.json`](../../../common/config/system.schema.json)
- Direct Apache access restriction: [`common/config/.htaccess`](../../../common/config/.htaccess)
- PHP loader: [`common/php/system_config.php`](../../../common/php/system_config.php)
- Python loader: [`common/python/system_config.py`](../../../common/python/system_config.py)
- Cross-language tests: [`tools/tests/test_system_config_loaders.py`](../../../tools/tests/test_system_config_loaders.py)
- Phase 1 baseline: [`configuration-baseline.md`](../../configuration-baseline.md)
- Phase 2 decisions: [`configuration-target-values.md`](../../configuration-target-values.md)

The file is inside the synchronized project so the web host and Raspberry Pi read the same relative project resource.

## Inputs and outputs

### Configuration input

The configuration contains:

- Contract version: 1.
- Nominal battery capacity: 5760 Wh.
- Minimum state of charge: 15%.
- Maximum state of charge: 91%.
- Battery forecast efficiency: 0.9.
- Battery round-trip efficiency for rolling optimization: 0.85.
- Discharge-side battery wear cost for rolling optimization: 0.0005 EUR/kWh (0.05 euro-cent/kWh).
- Minimum grid-arbitrage margin for rolling optimization: 0.02 EUR per AC-side kWh charged from the grid (2 euro cents/kWh).
- Low-SoC discharge threshold for rolling optimization: 26%.
- Virtual low-SoC discharge cost: 10 euro cents per AC-side kWh discharged below 26%.
- Maximum charge command magnitude: 1200 W.
- Maximum discharge command magnitude: 2000 W.
- Solar forecast safety percentage for battery estimates: 90%.
- Generated household-usage profile path: `planner/data/household_usage_profile.json`.
- Default 24-hour household-usage forecast used when the generated profile is unavailable or invalid.
- Schedule range: -1800 through 1200 W.
- Schedule power step: 100 W.
- Active-hour optimizer deadband: 0 W (disabled).
- Installation: Amsterdam.
- Latitude: 52.3676.
- Longitude: 4.9041.
- Timezone: `Europe/Amsterdam`.
- Supplier markup: 0.0219 EUR/kWh.
- Energy tax: 0.0898 EUR/kWh.
- VAT multiplier: 1.21.
- Consumer precision: 4 decimal places.
- Spot precision: 6 decimal places.

### Loader output

The PHP `loadSystemConfig()` function and Python `load_system_config()` function return the same validated, normalized configuration structure. Both accept an optional file path for tests and otherwise locate `common/config/system.json` relative to their own source file.

The base loaders do not cache the result. Both GUIs and their migrated PHP backend services use the PHP loader; request-level helpers may retain the validated array for the duration of one PHP request. Automation loads the Python result once when each controller or timezone-dependent utility process starts.

## Contract

### Root object

Required properties:

- `schemaVersion`
- `battery`
- `forecast`
- `schedule`
- `installation`
- `priceConversion`

Unknown root properties are rejected by the schema.

### Battery

Required properties:

- `capacityWh`: positive integer.
- `minChargePercent`: integer from 0 through 99.
- `maxChargePercent`: integer from 1 through 100.
- `efficiency`: number greater than 0 and no greater than 1.
- `roundTripEfficiency`: optional number greater than 0 and no greater than 1. It is used by the rolling optimizer and remains separate from the legacy one-way forecast efficiency.
- `wearCostEurPerKwhDischarged`: optional non-negative number in EUR per AC-side kWh discharged. It affects only the rolling optimizer objective and is excluded from daily cash P&L.
- `minimumGridArbitrageMarginEurPerKwhCharged`: optional non-negative number in EUR per AC-side kWh that battery charging adds to grid import. The current value is `0.02`. It is a virtual optimizer hurdle, not a cash charge. Forecast solar-surplus charging is excluded, and omitting the property preserves the previous behavior with an effective value of zero.
- `dynamicReserve`: required refill-aware scarcity configuration. `enabled` is the master switch. Its history settings define weighted consumer-price percentiles used to value protected energy, and its contiguous `bands` define the SoC range, price percentile, and expected-refill activation boundary for each virtual scarcity cost. The schema-version-1 `cheapGridChargePercentile` property remains accepted for deployment compatibility but no longer affects refill; grid opportunities are profit-qualified from forecast prices and the battery economics above.

See [Scarcity bands](../planner/scarcity-bands.md) for the full calculation, configuration example, API contract, and operating procedure.
- `maxChargePowerW`: positive integer command magnitude.
- `maxDischargePowerW`: positive integer command magnitude.

The portable JSON Schema validates each range independently. Both strict loaders additionally enforce `minChargePercent < maxChargePercent`, require the first scarcity band to begin at `minChargePercent`, and reject gaps, overlaps, reversed ranges, or non-decreasing scarcity thresholds.

The power-cap properties are automation inputs. Outgoing battery commands are clamped to these shared positive magnitudes.

### Forecast

Required properties:

- `householdUsageProfilePath`: non-empty repository-relative path to the generated household-usage profile JSON. The planner additionally requires the resolved path to remain inside the repository.
- `defaultHouseholdUsageWByHour`: exactly 24 non-negative integer watt values, keyed by local whole-hour start (`00:00` through `23:00`). The shared loaders normalize this object to the indexed runtime list used by the planners.

Optional properties:

- `solarSafetyPercent`: integer from 0 through 100. Both loaders supply `100` when it is omitted, preserving the unadjusted PV forecast. The current installation uses `90`.

The rolling optimizer uses the generated profile when it is valid and sourced through yesterday. Otherwise it uses `defaultHouseholdUsageWByHour`. The selected source and values are recorded in each optimizer output. The server-side PHP battery forecast uses fresh optimizer load predictions when available and retains the configured values as its independent fallback. The browser renders the returned result without applying its own forecast adjustment.

### Schedule

Required properties:

- `minPowerW`: integer no greater than zero.
- `maxPowerW`: non-negative integer.
- `powerStepW`: positive integer.

Optional properties:

- `activeHourDeadbandW`: non-negative integer number of watts. Zero disables active-hour stabilization. A positive value allows the optimizer publisher to retain the current hour's previously published command when the newly modeled power difference is smaller than this value. Future hours are not stabilized.

Both loaders additionally require `minPowerW < maxPowerW`. The planner additionally requires `activeHourDeadbandW` to be a multiple of `powerStepW`. The schedule range describes planning and editing; it remains distinct from the smaller battery command caps.

### Installation

Required properties:

- `name`: non-empty string.
- `latitude`: number from -90 through 90.
- `longitude`: number from -180 through 180.
- `timezone`: non-empty IANA timezone string.

The schema verifies that timezone is non-empty. The PHP loader checks `DateTimeZone::listIdentifiers()`, and the Python loader checks `zoneinfo.ZoneInfo`.

### Price conversion

Required properties:

- `supplierMarkupEurPerKwh`: non-negative number.
- `energyTaxEurPerKwh`: non-negative number.
- `vatMultiplier`: positive number.
- `consumerPrecision`: integer from 0 through 12.
- `spotPrecision`: integer from 0 through 12.

The optional `priceConversion.sellingMarkupEurPerKwh` is a non-negative fee in €/kWh. It defaults to zero. The planner and reports subtract it from the spot price, even when the result is negative. For example, a fee of 0.015 reduces a spot price of 0.10 to an export price of 0.085 €/kWh. Changes apply when calculations run. Stored battery P&L retains the original values until recalculated.

Unknown properties are rejected inside every section.

## Flow and behaviour

Current flow after the GUI and automation integrations:

1. `system.json` records the approved shared battery, forecast, schedule, installation and price-conversion values.
2. `system.schema.json` defines its structural contract.
3. The new GUI loads shared system values through the common PHP loader.
4. The old GUI loads shared battery, installation-timezone and price-conversion values through the same PHP loader.
5. The old GUI continues loading web-only settings from `main/config/config.json`.
6. Automation loads device, meter, loop and control-tuning settings from `automate/config/config.jsonc`.
7. Automation loads the battery minimum, battery maximum, charge cap, discharge cap and installation timezone from `system.json` through the strict Python loader.
8. Schedule solar resolution, PHP price conversion, energy history, the old energy graph and old-GUI shortwave defaults use shared values through the PHP loader.
9. Both GUIs and the PHP target-battery planner use the shared efficiency, fallback forecast profile, schedule range and schedule power step. The rolling optimizer additionally resolves the configured generated household profile and uses the active-hour deadband when publishing an executable plan.
10. Web-only routing and display policies remain in `main/config/config.json`. Shared battery, installation and price-conversion fields have been removed from that file.
11. Automation-local operational and connection settings remain in `automate/config/config.jsonc`. The migrated battery keys have been removed from that local file.
12. Parity, GUI and automation integration tests verify the ownership boundary and strict failure behavior.

Run the shared-loader and automation integration tests with:

```sh
pytest -q tools/tests/test_system_config_loaders.py tools/tests/automate/test_shared_system_config.py
```

## Security boundary

The shared system file contains no credentials, tokens, device identifiers or private endpoint addresses.

The `.htaccess` file denies direct HTTP access when Apache permits directory overrides. Filesystem access by PHP, Python and synchronization remains unaffected.

When the deployment uses Nginx or ignores `.htaccess`, then equivalent web-server configuration is still required before sensitive settings are ever added. Secrets must remain outside this file regardless of web-server protection.

## Edge cases and failure modes

- When `schemaVersion` is not 1, then a conforming future loader must reject the file.
- When a required property is absent, then schema validation fails.
- When an unknown property is present, then schema validation fails rather than silently ignoring a likely typo.
- When minimum is equal to or greater than maximum, then schema ranges alone may pass, but both loaders reject it.
- When the schedule minimum is equal to or greater than its maximum, then both loaders reject it.
- When `activeHourDeadbandW` is negative, then both loaders reject it.
- When `activeHourDeadbandW` is not a multiple of `powerStepW`, then the shared loaders accept the structurally valid configuration but the rolling planner rejects it during settings initialization.
- When the household-usage profile does not contain exactly 24 non-negative integer values, then both loaders reject it.
- When `householdUsageProfilePath` is blank, then both shared loaders reject the configuration.
- When the configured profile path resolves outside the repository, then planner settings initialization rejects it.
- When the generated profile file is missing, invalid or stale, then optimizer execution continues with the configured 24-hour fallback and records the reason.
- When either efficiency value is zero, negative or greater than one, then both loaders reject it.
- When the timezone is non-empty but invalid, then schema validation may pass, but both loaders reject it.
- When the synchronized file is stale on one host, then valid JSON does not prove both hosts use the same version.
- When direct web access is not blocked by the active web server, then the current non-secret file could be downloadable; secrets must never be added.
- Automation now uses the shared 91% maximum instead of its former local 93% value. This is an intentional controller behavior change.
- Automation uses the shared 1200 W charge and 2000 W discharge command caps. The optimizer applies the narrower -1800 through 1200 W schedule limits requested for planning.
- When shared configuration is changed in `system.json`, then both GUIs pick up the new values through the PHP loader on their next request. Automation must be restarted to load the change.
- The old configuration editor only edits web-only keys in `main/config/config.json`. Persistent editing of shared settings through either GUI remains deferred.
- The automation API exposes the effective minimum and maximum through GET endpoints. POST requests to those endpoints return HTTP 405 so an in-memory override cannot conflict with the authoritative file.

## Phase 3 acceptance criteria

- Both JSON files parse successfully.
- The instance matches the structural schema.
- The schema rejects missing required properties, unknown properties and out-of-range primitive values.
- The approved Phase 2 values appear exactly once in the canonical instance.
- No PHP or Python runtime consumer references `common/config/system.json` yet.
- Existing interfaces and automation retain their current configuration sources.
- Direct Apache access to the new directory is denied without blocking filesystem reads.

## Phase 4 acceptance criteria

- PHP and Python locate the canonical file relative to their own source directories.
- Both return the approved configuration with matching keys and values.
- Both reject missing files and invalid JSON.
- Both reject missing and unknown properties.
- Both reject unsupported schema versions and invalid primitive ranges.
- Both reject minimum state of charge greater than or equal to maximum.
- Both reject an unrecognized timezone.
- Neither silently applies a fallback value.
- Both GUIs use the PHP loader.

## Automation migration acceptance criteria

- Automation resolves the common Python loader without relying on its working directory.
- Battery minimum, maximum and command caps come only from `system.json`.
- Schedule dates, status timestamps and hourly energy grouping use `installation.timezone`.
- Migrated keys are absent from `automate/config/config.jsonc`.
- Invalid shared configuration prevents controller startup instead of applying fallback safety values.
- Startup logging identifies both the automation-local and shared configuration files.
- Charge-limit GET endpoints report that their values are read-only and shared.
- Charge-limit POST endpoints cannot create a temporary override.
- Existing dynamic runtime controls such as `NETZERO_TARGET_W` remain unchanged.

## Related files

- [`main/includes/config_loader.php`](../../../main/includes/config_loader.php): old-GUI loader for remaining web-specific settings.
- [`automate/config_loader.py`](../../../automate/config_loader.py): automation JSONC loader and bridge to the strict common Python loader.
- [`main/config/config.json`](../../../main/config/config.json): web-only configuration source for routes, proxies and old-GUI display policies.
- `automate/config/config.jsonc`: deployment-local automation source for device, meter and operational settings; it is intentionally excluded from Git because it can contain installation-specific values.
- [`main/includes/price_conversion.php`](../../../main/includes/price_conversion.php): common-backed PHP price-conversion consumer.
- [`app/index.php`](../../../app/index.php): current new-interface configuration injection.
- [`common/php/system_config.php`](../../../common/php/system_config.php): strict PHP reader.
- [`common/python/system_config.py`](../../../common/python/system_config.py): strict Python reader.
- [`app/shared-system-configuration.md`](../../app/shared-system-configuration.md): new-GUI integration and ownership boundary.
- [`main/shared-system-configuration.md`](../../main/shared-system-configuration.md): old-GUI integration and ownership boundary.
