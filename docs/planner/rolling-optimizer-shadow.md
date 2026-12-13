# Rolling optimizer shadow mode

## Purpose

The rolling optimizer calculates a cost-minimizing battery schedule from now
through the first local midnight after a minimum 24-hour horizon. The resulting
horizon is between 24 and 48 hours. Every calculation remains available for
comparison, while an authenticated switch determines whether the battery schedule
API serves rules or the latest validated optimizer plan.

## Location

- Optimizer: [`../../planner/rolling_optimizer.py`](../../planner/rolling_optimizer.py)
- Scarcity calculation: [`../../planner/scarcity.py`](../../planner/scarcity.py)
- Scarcity algorithm guide: [`scarcity-bands.md`](scarcity-bands.md)
- Log-only runner: [`../../planner/shadow.py`](../../planner/shadow.py)
- Settings bridge: [`../../planner/config.py`](../../planner/config.py)
- Tests: [`../../planner/tests/test_rolling_optimizer.py`](../../planner/tests/test_rolling_optimizer.py)
- Default output: `planner/data/optimizer_schedule.log`
- Authenticated viewer: [`../../app/optimizer.php`](../../app/optimizer.php)
- Viewer API: [`../../app/api/optimizer_log.php`](../../app/api/optimizer_log.php)
- Mode API: [`../../app/api/optimizer_mode.php`](../../app/api/optimizer_mode.php)
- Scarcity API: [`../../app/api/optimizer_scarcity.php`](../../app/api/optimizer_scarcity.php)
- Schedule selector: [`../../app/includes/optimizer_schedule.php`](../../app/includes/optimizer_schedule.php)
- Cron template: [`../../planner/optimizer.cron.example`](../../planner/optimizer.cron.example)

## Inputs and outputs

The optimizer reads:

- Live battery state of charge from the existing automation status endpoint.
- Consumer prices from the existing price endpoint.
- A retained-energy valuation price calculated from the latest 24 official hourly consumer prices. This value is stored for comparison reporting; it is not the terminal price used by the optimizer objective.
- A terminal price calculated as the average consumer price across the optimization horizon. The optimizer uses this value when comparing remaining battery energy at the end of the horizon.
- Spot sale prices derived with the shared price-conversion settings.
- Expected solar production derived from the existing shortwave forecast.
- The solar endpoint's `cachedAt` value, stored as `inputs.solar_forecast_updated_at` in the installation timezone.
- The generated P60 household-usage profile at the path from shared configuration when it is valid and sourced through yesterday; otherwise the shared preset 24-hour profile.
- Battery capacity, state-of-charge boundaries, schedule power limits and power step from shared configuration.
- `schedule.activeHourDeadbandW`, currently 0 W. Zero disables stabilization. A positive multiple of the configured power step can retain the already-active hour's previous command when a recalculation proposes only a smaller modeled-power change.
- `battery.roundTripEfficiency`, currently 0.85. The legacy one-way `battery.efficiency` remains unchanged.
- `battery.wearCostEurPerKwhDischarged`, currently 0.0005 EUR/kWh (0.05 euro-cent/kWh). The optimizer charges this cost only to AC-side battery discharge; charging has no wear charge.
- `battery.minimumGridArbitrageMarginEurPerKwhCharged`, currently 0.02 EUR/kWh (2 euro cents/kWh). The optimizer applies this virtual profit hurdle only to the part of battery charging that increases grid import. Solar-surplus charging receives no hurdle.
- `battery.dynamicReserve`. The planner values bands from weighted historical price percentiles and activates them from current forecast refill capability calculated before optimization. `dynamicReserve.enabled` controls whether active bands affect optimization. The selected schedule's normalized refill remains diagnostic only.

Scarcity history uses `price_ticks` first and local JSON price files as fallback, and includes completed local days only. When fewer than 168 valid hourly prices are available, the calculation reports `insufficient_price_history` and applies no scarcity cost. Forecast refill capability is capped at the energy required to reach `maxChargePercent`, avoids double-counting solar and grid charging power, and activates bands before the optimizer runs.

The runner appends one self-contained JSON object per calculation. A record contains
the inputs that define the run, expected financial result, starting and ending state
of charge, and a decision for each segment in the rolling horizon.

Every successful record includes `household_forecast_source`, the actual 24 values used, the configured profile path, profile generation and source dates when available, and `household_forecast_fallback_reason`. Selection is all-or-nothing: one invalid or missing hour causes the complete configured preset to be used.

The runner also atomically replaces `planner/data/optimizer_schedule_latest.json`.
This separate file is the only optimizer artifact eligible for schedule execution;
the historical JSON-lines log is never used to control the battery.

The authenticated browser viewer reads recent plan records and compares the selected
plan with the schedule resolved from rules and manual entries. Its active-schedule
control can switch between Rules and Optimizer after confirmation. Direct web access to the raw log is denied by
`planner/data/.htaccess` when Apache directory overrides are enabled.

The four headline cards focus on operational decisions:

- The active Rules, Optimizer or Rules fallback schedule and the latest relevant calculation time.
- The selected forecast horizon and whether its prices are official or provisional.
- The Rules and Optimizer final SoC on the same forecast horizon.
- The adjusted Optimizer value difference versus Rules across the complete forecast, with its cash and retained-energy components shown separately.

Energy cost, the terminal-value objective, efficiency and the number of changed
schedule segments remain available under Technical optimizer details instead of
being presented as primary outcomes.

Directly below the active-schedule switch, the Optimizer status panel reports the
last successful calculation timestamp and the solar forecast update timestamp from
the newest successful record. It deliberately does not translate either timestamp
into a freshness rating. Records created before this field was introduced display
the solar update time as unknown until the next successful calculation.

For every selected prediction, the viewer also estimates cash P&L per calendar day for:

- The current resolved schedule.
- The optimizer schedule.
- The difference, where a positive difference favors the optimizer.

Both estimates use the prediction's prices, solar, household load, starting SoC,
battery limits and round-trip efficiency. P&L is sale income minus purchase cost.
Battery wear and terminal battery value are deliberately excluded from daily P&L; each result therefore
also shows ending SoC so retained energy remains visible.

After the individual calendar-day cards, the viewer shows a matching Complete
forecast card. It totals Rules and Optimizer cash P&L across the whole rolling
horizon, shows their difference, and uses the final calendar day's ending SoC as
the final SoC for each plan. It then converts the final SoC difference into stored
energy, applies the square root of round-trip efficiency as discharge efficiency,
and values the deliverable energy difference at the stored 24-hour average consumer
price. Cash P&L, retained-energy value and their adjusted total remain visibly
separate because retained energy is a virtual value rather than realized cash.

Above the detailed hourly table, the viewer shows two read-only schedule graphs:

- Rules uses the schedule currently resolved from rules and exact manual overrides.
- Optimizer uses the decisions from the selected optimizer calculation.

Both graphs use the selected optimizer calculation's price and forecast assumptions,
share the same price scale, and keep their horizontal scroll positions synchronized.
They reproduce the Graphite timeline language locally within the optimizer viewer;
the live new-GUI price-plan component is not changed or instantiated a second time.
The hourly table remains available below the graphs for detailed inspection.

## Flow and behavior

1. Read current prices, solar forecast and battery state.
2. Validate and select the generated P60 household profile or the configured preset fallback.
3. Establish a minimum 24-hour horizon and extend its end through the following local midnight.
4. Split that horizon at clock-hour boundaries, retaining a partial first hour when needed.
5. Use official prices where available. For an unpublished future hour, use today's price at the same clock hour and mark it `repeat_today`.
6. Calculate the reporting valuation rate from the latest 24 official consumer-price hours; provisional repeated prices are excluded and a negative average is floored at zero. Separately, calculate the optimizer's terminal price from the average consumer price across all horizon slots.
7. Evaluate feasible charge, idle and discharge powers in the configured power steps.
8. During solar-capable hours, also evaluate an opportunistic `netzero+` action when the future value of stored solar, after round-trip losses, exceeds the current export price. This action models the forecast surplus and keeps the configured charge-power cap at runtime so unexpected surplus can also be absorbed.
9. Calculate forecast refill capability from current SoC, forecast solar surplus, and grid-charge capacity matched to later profitable household-use or export value. Qualification applies chronology, round-trip efficiency, battery wear, the minimum grid-arbitrage margin, charge/discharge power, and future value volume. Activate bands with the inclusive configured boundaries, then keep those bands fixed while adding their virtual cost to candidate discharge through each applied SoC band.
10. Select the full-horizon path with the lowest expected purchase cost minus sale income, plus battery-wear, incremental grid-charge margin, and low-SoC virtual costs, minus remaining-energy value. For a charging candidate, incremental grid charging is the increase from the slot's import without battery charging to its import with battery charging. This makes the hurdle zero while charging only from forecast solar surplus and proportional to grid energy during mixed solar/grid charging.
11. Translate each decision into the existing schedule vocabulary: bidirectional `netzero`, `netzero+`, `netzero-`, zero or a fixed signed power.
12. When a discharge only offsets forecast household import, emit `netzero-` and calculate a linear price-dependent runtime range. Prices at or below the median of the remaining horizon retain the modeled discharge as the limit. Prices between the median and maximum interpolate toward the maximum feasible discharge. The maximum remaining price receives the complete feasible range.
13. Limit adaptive `netzero-` headroom by configured discharge power, energy available above minimum SoC and the remaining slot duration, then round the limit down to the configured power step. Keep the modeled discharge—not the adaptive limit—in the expected P&L and SoC path.
14. Normalize every selected zero-minimum `netzero+` command to the complete configured charge-only range. Keep the modeled battery power unchanged for expected P&L and SoC, but set the runtime range from zero through the configured maximum charging power.
15. After normalizing `netzero+`, calculate the same linear price score. Keep `netzero+` below a score of 0.50. At a score of 0.50 or higher, emit bidirectional `netzero`, retain the normalized positive charging limit and set its negative discharge limit to the price score multiplied by the maximum feasible discharge.
16. Limit bidirectional discharge by configured discharge power, energy available above minimum SoC and the remaining slot duration, then round the limit down to the configured power step. Keep the original modeled NZ+ action in the expected P&L and SoC path.
17. Append the raw optimizer plan to the comparison log under a file lock.
18. Before executable publication, apply the configured active-hour deadband. Within the same local clock hour, retain the previously published active command when its modeled power differs from the new proposal by less than the deadband and the retained command remains SoC-safe. Recalculate the published trajectory after retaining a command. Do not stabilize future hours.
19. Calculate maximum scheduled SoC and normalized scheduled refill from the final executable trajectory, then atomically publish that value as a diagnostic outcome.
20. When optimizer mode is selected, validate freshness, continuity, horizon coverage, supported modes and configured power limits before serving it.
21. Preserve exact dated manual schedule entries over optimizer entries.
22. During the dual-testing period, when validation fails or the plan becomes older than 10 hours, serve rules automatically.

Run once:

```sh
python3 -m planner.shadow --once
```

Recalculate every five minutes:

```sh
python3 -m planner.shadow --interval-seconds 300
```

For cron, copy the command in `planner/optimizer.cron.example`, replace the checkout
path, and install it for the production web-app user. The runner uses a non-blocking
process lock so two optimizer calculations cannot overlap.

Open the comparison viewer:

```text
http://localhost/zendure/app/optimizer.php
```

## Edge cases and failure modes

- When an upstream source cannot be read, then an error record is appended and the last executable plan is not replaced.
- When the configured household-profile file is missing, unreadable, malformed, stale, has a timezone mismatch or lacks any valid hour, then optimization continues with the complete configured preset and records the fallback reason.
- When tomorrow's prices become available, then the next run automatically replaces repeated-today assumptions with official prices.
- When a `netzero-` slot's consumer price is at or below the median remaining price, then its runtime discharge limit remains equal to the modeled discharge.
- When a `netzero-` slot has the maximum remaining consumer price, then its runtime discharge limit expands to the maximum power supported by the battery and energy available above minimum SoC.
- When all remaining consumer prices are equal or the current consumer price is non-positive, then price-dependent `netzero-` headroom is disabled.
- When actual household import remains below an adaptive `netzero-` limit, then runtime follows the meter and does not intentionally export battery energy.
- When any selected `netzero+` command has a zero minimum, then its runtime charging maximum is normalized to the configured maximum charging power while its modeled power remains unchanged.
- When a zero-minimum `netzero+` slot has a linear remaining-price score below 0.50, then it remains charge-only.
- When a zero-minimum `netzero+` slot has a score of at least 0.50 and usable battery energy is available, then it becomes bounded bidirectional `netzero` while retaining its original charging limit.
- When bidirectional `netzero` is selected, then its discharge limit scales linearly with the price score and remains constrained by discharge power, energy above minimum SoC and slot duration.
- When the minimum horizon already ends exactly at midnight, then no additional day is added.
- When `PLANNER_EXTEND_HORIZON_TO_MIDNIGHT=false`, then the optimizer uses the exact configured horizon instead.
- When `schedule.activeHourDeadbandW` is zero, then active-hour stabilization is disabled.
- When a recalculation occurs in a new local clock hour, then the new hour starts with the newly optimized command rather than retaining the previous hour's command.
- When the previous active command could violate the current SoC limits or make the recalculated trajectory infeasible, then safety overrides the deadband and the new proposal is published.
- When the modeled power difference is equal to or greater than the deadband, then the new proposal is published.
- When forecast refill capability cannot be calculated because scarcity inputs are unavailable, then no scarcity bands or scarcity costs are applied and the main optimizer can still produce a schedule.
- When `minimumGridArbitrageMarginEurPerKwhCharged` is omitted or zero, then the optimizer retains the previous grid-arbitrage behavior.
- When charging fits entirely within forecast solar surplus, then the grid-arbitrage margin cost is zero. When charging exceeds forecast solar surplus, then only the incremental grid-import portion receives the configured margin cost.
- When the current executable plan is published, then its highest scheduled SoC and normalized refill are stored as diagnostics only.
- When the current schedule uses an NZ mode, then the viewer estimates its power from the same forecast solar and household load. Actual P&L can differ because runtime meter readings differ.
- When a current schedule action cannot be modeled, then the viewer treats it as idle and shows a warning for that day.
- When an older optimizer calculation is selected, then its graph is compared with the rules currently resolved, not with a historical rules snapshot.
- When a record predates retained-energy valuation or fewer than 24 official consumer-price hours are available, then the viewer keeps showing cash P&L and marks retained-energy and adjusted values as unavailable.
- When the 24-hour average consumer price is negative, then the retained-energy valuation rate is zero because stored energy can remain unused without battery-wear cost in the current model.
- When two processes append simultaneously, then a file lock prevents interleaved log records.
- When a malformed or non-plan line occurs, then the viewer skips it instead of failing the whole log.
- When the optimizer cannot find a feasible state path, then the run is logged as an error.
- When Rules is selected, then calculations and logging continue but the resolved schedule endpoint serves the existing rule result.
- When Optimizer is selected, then activation first runs a new calculation and refuses the switch unless the published plan passes validation.
- When the selected optimizer plan becomes missing, malformed, more than 10 hours old, discontinuous, outside the current horizon or outside configured power limits, then the resolved schedule endpoint falls back to rules.
- When an exact dated manual entry applies to an hour, then it retains priority over the optimizer for that hour.
- When a mode changes, then the authenticated API records the event in `planner/data/optimizer_mode_audit.log` and the viewer asks the automation controller to refresh. If that refresh request fails, the controller still obtains the change during its normal polling cycle.
- The historical comparison log is advisory only and is never read by the schedule endpoint.
- Starting the repeating runner after a restart still requires process supervision on the target host.

## Related files

- [`../common/config/system-configuration.md`](../common/config/system-configuration.md): shared configuration contract.
- [`../../planner/README.md`](../../planner/README.md): planner commands and environment overrides.
- [`../data/schedule-agent-api-contract.md`](../data/schedule-agent-api-contract.md): existing schedule compatibility format.
