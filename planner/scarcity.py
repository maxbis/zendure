from __future__ import annotations

from collections import deque
from datetime import date, datetime, timedelta
import json
import math
import os
from pathlib import Path
from typing import Any, Sequence

from planner.models import BatteryState
from planner.rolling_optimizer import RollingInputSlot


MINIMUM_HISTORY_SAMPLES = 168
PRICE_DISTRIBUTION_TARGET_BINS = 24


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def build_scheduled_refill(plan: dict[str, Any], *, maximum_soc_percent: float) -> dict[str, Any] | None:
    """Summarize the refill achieved by a completed optimizer schedule."""
    starting_soc = _finite_number(plan.get("starting_soc_percent"))
    maximum_soc = _finite_number(maximum_soc_percent)
    decisions = plan.get("decisions")
    if starting_soc is None or maximum_soc is None or not isinstance(decisions, list) or not decisions:
        return None
    observed = [starting_soc]
    for decision in decisions:
        if not isinstance(decision, dict):
            return None
        start_soc = _finite_number(decision.get("start_soc_percent"))
        end_soc = _finite_number(decision.get("end_soc_percent"))
        if start_soc is None or end_soc is None:
            return None
        observed.extend((start_soc, end_soc))
    maximum_scheduled_soc = max(observed)
    if not 0.0 <= starting_soc <= 100.0 or not 0.0 <= maximum_scheduled_soc <= 100.0:
        return None
    gap = max(0.0, maximum_soc - starting_soc)
    gain = max(0.0, maximum_scheduled_soc - starting_soc)
    refill_percent = 100.0 if gap <= 1e-9 else min(100.0, gain / gap * 100.0)
    return {
        "starting_soc_percent": round(starting_soc, 6),
        "maximum_allowed_soc_percent": round(maximum_soc, 6),
        "maximum_scheduled_soc_percent": round(maximum_scheduled_soc, 6),
        "scheduled_gain_percent_points": round(gain, 6),
        "scheduled_refill_percent": round(refill_percent, 6),
        "calculated_at": plan.get("generated_at"),
        "horizon_end": plan.get("horizon_end"),
    }


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        name, value = line.split("=", 1)
        name, value = name.strip(), value.strip()
        if name and name not in os.environ:
            os.environ[name] = value.strip("'\"")


def weighted_percentile(rows: Sequence[tuple[float, float]], percentile: float) -> float:
    ordered = sorted((float(value), float(weight)) for value, weight in rows if weight > 0)
    if not ordered:
        raise ValueError("At least one weighted price is required")
    target = sum(weight for _value, weight in ordered) * max(0.0, min(100.0, percentile)) / 100.0
    cumulative = 0.0
    for value, weight in ordered:
        cumulative += weight
        if cumulative >= target:
            return value
    return ordered[-1][0]


def build_price_distribution(
    rows: Sequence[tuple[float, float]], *, target_bins: int = PRICE_DISTRIBUTION_TARGET_BINS
) -> dict[str, Any]:
    values = [(float(value), float(weight)) for value, weight in rows if weight > 0]
    if not values:
        return {"bin_width_eur_per_kwh": None, "sample_count": 0, "buckets": []}

    minimum = min(value for value, _weight in values)
    maximum = max(value for value, _weight in values)
    raw_width = max(0.001, (maximum - minimum) / max(1, target_bins))
    magnitude = 10.0 ** math.floor(math.log10(raw_width))
    normalized = raw_width / magnitude
    nice_factor = min((1.0, 2.0, 2.5, 5.0, 10.0), key=lambda candidate: abs(math.log(normalized / candidate)))
    width = nice_factor * magnitude
    lower = math.floor(minimum / width) * width
    upper = math.ceil(maximum / width) * width
    if upper <= lower:
        upper = lower + width
    bucket_count = max(1, int(round((upper - lower) / width)))
    buckets = [{"hour_count": 0, "weight": 0.0} for _index in range(bucket_count)]
    for value, weight in values:
        index = min(bucket_count - 1, max(0, int(math.floor((value - lower) / width))))
        buckets[index]["hour_count"] += 1
        buckets[index]["weight"] += weight

    total_count = len(values)
    total_weight = sum(weight for _value, weight in values)
    cumulative_weight = 0.0
    published = []
    for index, bucket in enumerate(buckets):
        cumulative_weight += bucket["weight"]
        published.append({
            "from_eur_per_kwh": round(lower + index * width, 6),
            "to_eur_per_kwh": round(lower + (index + 1) * width, 6),
            "hour_count": bucket["hour_count"],
            "raw_percent": round(bucket["hour_count"] / total_count * 100.0, 6),
            "weighted_percent": round(bucket["weight"] / total_weight * 100.0, 6),
            "cumulative_weighted_percent": round(cumulative_weight / total_weight * 100.0, 6),
        })
    return {
        "bin_width_eur_per_kwh": round(width, 6),
        "sample_count": total_count,
        "buckets": published,
    }


def load_weighted_price_history(
    *, price_root: Path, through_date: date, days: int, half_life_days: float
) -> tuple[list[tuple[float, float]], dict[str, Any]]:
    start_date = through_date - timedelta(days=days - 1)
    rows: list[tuple[float, float]] = []
    dates_loaded: list[str] = []
    for offset in range(days):
        current = start_date + timedelta(days=offset)
        path = price_root / current.strftime("%Y%m") / f"price{current:%Y%m%d}.json"
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        day_values = []
        for raw in payload.values():
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                continue
            value = float(raw)
            if math.isfinite(value):
                day_values.append(value)
        if day_values:
            age_days = (through_date - current).days
            weight = 0.5 ** (age_days / half_life_days)
            rows.extend((value, weight) for value in day_values)
            dates_loaded.append(current.isoformat())
    return rows, {
        "source": "json_price_files",
        "from": start_date.isoformat(),
        "through": through_date.isoformat(),
        "dates_loaded": dates_loaded,
        "sample_count": len(rows),
        "half_life_days": half_life_days,
    }


def load_database_price_history(
    *, repo_root: Path, through_date: date, days: int, half_life_days: float
) -> tuple[list[tuple[float, float]], dict[str, Any]] | None:
    _load_env_file(repo_root / "daily_report" / ".env")
    try:
        import pymysql

        connection = pymysql.connect(
            host=os.getenv("MARIADB_HOST", "127.0.0.1"),
            port=int(os.getenv("MARIADB_PORT", "3306")),
            user=os.getenv("MARIADB_USER", "root"),
            password=os.getenv("MARIADB_PASSWORD", ""),
            database=os.getenv("MARIADB_DATABASE", "sqlite_replication"),
            connect_timeout=2,
            read_timeout=3,
            cursorclass=pymysql.cursors.DictCursor,
        )
    except Exception:
        return None
    start_date = through_date - timedelta(days=days - 1)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT local_date, consumer_eur_per_kwh FROM price_ticks "
                "WHERE local_date BETWEEN %s AND %s ORDER BY local_date, local_hour",
                (start_date.isoformat(), through_date.isoformat()),
            )
            records = cursor.fetchall()
    except Exception:
        return None
    finally:
        connection.close()
    rows: list[tuple[float, float]] = []
    dates_loaded: set[str] = set()
    for record in records:
        try:
            local_date = record["local_date"]
            current = local_date if isinstance(local_date, date) else date.fromisoformat(str(local_date))
            value = float(record["consumer_eur_per_kwh"])
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        weight = 0.5 ** ((through_date - current).days / half_life_days)
        rows.append((value, weight))
        dates_loaded.add(current.isoformat())
    return rows, {
        "source": "price_ticks",
        "from": start_date.isoformat(),
        "through": through_date.isoformat(),
        "dates_loaded": sorted(dates_loaded),
        "sample_count": len(rows),
        "half_life_days": half_life_days,
    }


def _maximum_flow(capacities: list[list[float]], source: int, sink: int) -> float:
    """Return maximum flow for a small float-capacity graph."""
    residual = [row[:] for row in capacities]
    total = 0.0
    while True:
        parent = [-1] * len(residual)
        parent[source] = source
        queue = deque([source])
        while queue and parent[sink] < 0:
            current = queue.popleft()
            for target, capacity in enumerate(residual[current]):
                if parent[target] < 0 and capacity > 1e-9:
                    parent[target] = current
                    queue.append(target)
                    if target == sink:
                        break
        if parent[sink] < 0:
            return total
        path_capacity = math.inf
        current = sink
        while current != source:
            previous = parent[current]
            path_capacity = min(path_capacity, residual[previous][current])
            current = previous
        current = sink
        while current != source:
            previous = parent[current]
            residual[previous][current] -= path_capacity
            residual[current][previous] += path_capacity
            current = previous
        total += path_capacity


def _profit_qualified_grid_refill(
    battery_state: BatteryState,
    slots: Sequence[RollingInputSlot],
    *,
    charge_efficiency: float,
    discharge_efficiency: float,
    minimum_margin_eur_per_kwh_charged: float,
    wear_cost_eur_per_kwh_discharged: float,
) -> dict[str, float | int]:
    """Match grid-charge capacity to later profitable self-use or export capacity."""
    charge_opportunities: list[tuple[int, float, float]] = []
    value_opportunities: list[tuple[int, float, float]] = []
    max_charge_w = max(0.0, float(battery_state.max_charge_power_w))
    max_discharge_w = max(0.0, float(battery_state.max_discharge_power_w))
    for index, slot in enumerate(slots):
        duration = slot.duration_hours
        if duration <= 0:
            continue
        solar_input_w = min(max_charge_w, max(0.0, slot.pv_w - slot.load_w))
        grid_input_w = max(0.0, max_charge_w - solar_input_w)
        grid_internal_wh = grid_input_w * duration * charge_efficiency
        if grid_internal_wh > 1e-9:
            charge_opportunities.append((index, float(slot.import_price_eur_per_kwh), grid_internal_wh))

        self_use_w = min(max_discharge_w, max(0.0, slot.load_w - slot.pv_w))
        self_use_internal_wh = self_use_w * duration / discharge_efficiency
        if self_use_internal_wh > 1e-9:
            value_opportunities.append((index, float(slot.import_price_eur_per_kwh), self_use_internal_wh))
        export_w = max(0.0, max_discharge_w - self_use_w)
        export_internal_wh = export_w * duration / discharge_efficiency
        if export_internal_wh > 1e-9:
            value_opportunities.append((index, float(slot.export_price_eur_per_kwh), export_internal_wh))

    source = 0
    charge_offset = 1
    value_offset = charge_offset + len(charge_opportunities)
    sink = value_offset + len(value_opportunities)
    capacities = [[0.0] * (sink + 1) for _node in range(sink + 1)]
    qualified_charge_slots: set[int] = set()
    qualified_value_slots: set[int] = set()
    rte = charge_efficiency * discharge_efficiency
    minimum_margin = max(0.0, float(minimum_margin_eur_per_kwh_charged))
    wear_cost = max(0.0, float(wear_cost_eur_per_kwh_discharged))

    for charge_number, (charge_index, import_price, supply_wh) in enumerate(charge_opportunities):
        charge_node = charge_offset + charge_number
        capacities[source][charge_node] = supply_wh
        for value_number, (value_index, future_value, demand_wh) in enumerate(value_opportunities):
            if value_index <= charge_index:
                continue
            net_value_per_charged_kwh = (
                rte * future_value
                - import_price
                - minimum_margin
                - rte * wear_cost
            )
            if net_value_per_charged_kwh <= 1e-12:
                continue
            value_node = value_offset + value_number
            capacities[charge_node][value_node] = min(supply_wh, demand_wh)
            qualified_charge_slots.add(charge_index)
            qualified_value_slots.add(value_index)

    for value_number, (_value_index, _future_value, demand_wh) in enumerate(value_opportunities):
        capacities[value_offset + value_number][sink] = demand_wh

    return {
        "matched_internal_wh": _maximum_flow(capacities, source, sink),
        "profit_qualified_grid_charge_slot_count": len(qualified_charge_slots),
        "profit_qualified_future_value_slot_count": len(qualified_value_slots),
    }


def _predicted_refill(
    battery_state: BatteryState,
    slots: Sequence[RollingInputSlot],
    *,
    charge_efficiency: float,
    discharge_efficiency: float,
    minimum_margin_eur_per_kwh_charged: float,
    wear_cost_eur_per_kwh_discharged: float,
) -> dict[str, Any]:
    capacity_wh = float(battery_state.usable_capacity_wh)
    current_wh = capacity_wh * battery_state.soc_percent / 100.0
    target_wh = capacity_wh * battery_state.max_charge_level_percent / 100.0
    required_wh = max(0.0, target_wh - current_wh)
    solar_potential_wh = 0.0
    for slot in slots:
        duration = slot.duration_hours
        if duration <= 0:
            continue
        max_input_w = float(battery_state.max_charge_power_w)
        solar_input_w = min(max_input_w, max(0.0, slot.pv_w - slot.load_w))
        solar_potential_wh += solar_input_w * duration * charge_efficiency
    solar_internal_wh = min(required_wh, solar_potential_wh)
    grid_match = _profit_qualified_grid_refill(
        battery_state,
        slots,
        charge_efficiency=charge_efficiency,
        discharge_efficiency=discharge_efficiency,
        minimum_margin_eur_per_kwh_charged=minimum_margin_eur_per_kwh_charged,
        wear_cost_eur_per_kwh_discharged=wear_cost_eur_per_kwh_discharged,
    )
    grid_internal_wh = min(
        max(0.0, required_wh - solar_internal_wh),
        float(grid_match["matched_internal_wh"]),
    )
    total_wh = solar_internal_wh + grid_internal_wh
    factor = 1.0 if required_wh <= 1e-9 else min(1.0, total_wh / required_wh)
    return {
        "energy_required_kwh": required_wh / 1000.0,
        "predicted_solar_refill_kwh": solar_internal_wh / 1000.0,
        "predicted_profit_qualified_grid_refill_kwh": grid_internal_wh / 1000.0,
        "predicted_total_refill_kwh": total_wh / 1000.0,
        "expected_refill_factor": factor,
        "expected_refill_percent": factor * 100.0,
        "grid_refill_method": "profit_qualified_future_value",
        "profit_qualified_grid_charge_slot_count": grid_match["profit_qualified_grid_charge_slot_count"],
        "profit_qualified_future_value_slot_count": grid_match["profit_qualified_future_value_slot_count"],
        "round_trip_efficiency": charge_efficiency * discharge_efficiency,
        "minimum_grid_arbitrage_margin_eur_per_kwh_charged": max(
            0.0, float(minimum_margin_eur_per_kwh_charged)
        ),
        "battery_wear_cost_eur_per_kwh_discharged": max(
            0.0, float(wear_cost_eur_per_kwh_discharged)
        ),
    }


def build_scarcity_context(
    *,
    now: datetime,
    battery_state: BatteryState,
    slots: list[RollingInputSlot],
    round_trip_efficiency: float,
    normal_terminal_price: float | None,
    config: dict[str, Any],
    price_root: Path,
    battery_wear_cost_eur_per_kwh_discharged: float = 0.0,
    minimum_grid_arbitrage_margin_eur_per_kwh_charged: float = 0.0,
) -> dict[str, Any]:
    enabled = bool(config.get("enabled", False))
    through_date = now.date() - timedelta(days=1)
    days = int(config["priceHistoryDays"])
    half_life_days = float(config["priceHistoryHalfLifeDays"])
    repo_root = price_root.parents[2]
    database_history = (
        load_database_price_history(
            repo_root=repo_root, through_date=through_date, days=days, half_life_days=half_life_days
        )
        if (repo_root / "common" / "config").is_dir()
        else None
    )
    if database_history is not None and len(database_history[0]) >= MINIMUM_HISTORY_SAMPLES:
        rows, history = database_history
    else:
        rows, history = load_weighted_price_history(
            price_root=price_root,
            through_date=through_date,
            days=days,
            half_life_days=half_life_days,
        )
    base = {
        "algorithm_enabled": enabled,
        "calculation_available": False,
        "unavailable_reason": None,
        "calculated_at": now.isoformat(),
        "normal_terminal_price_eur_per_kwh": normal_terminal_price,
        "price_history": history,
        "refill": None,
        "refill_activation": {
            "percent": None,
            "source": "forecast_refill_capability",
            "reason": "calculation_unavailable",
            "calculated_at": now.isoformat(),
            "horizon_start": slots[0].start.isoformat(),
            "horizon_end": slots[-1].end.isoformat(),
        },
        "scheduled_refill": None,
        "bands": [],
    }
    if normal_terminal_price is None:
        base["unavailable_reason"] = "terminal_price_unavailable"
        return base
    if len(rows) < MINIMUM_HISTORY_SAMPLES:
        base["unavailable_reason"] = "insufficient_price_history"
        return base
    percentile_curve = [
        {
            "percentile": float(percentile),
            "price_eur_per_kwh": weighted_percentile(rows, float(percentile)),
        }
        for percentile in range(0, 101, 5)
    ]
    price_distribution = build_price_distribution(rows)
    charge_efficiency = math.sqrt(max(0.01, min(1.0, round_trip_efficiency)))
    refill = _predicted_refill(
        battery_state,
        slots,
        charge_efficiency=charge_efficiency,
        discharge_efficiency=charge_efficiency,
        minimum_margin_eur_per_kwh_charged=minimum_grid_arbitrage_margin_eur_per_kwh_charged,
        wear_cost_eur_per_kwh_discharged=battery_wear_cost_eur_per_kwh_discharged,
    )
    refill_activation = {
        "percent": round(float(refill["expected_refill_percent"]), 6),
        "source": "forecast_refill_capability",
        "reason": None,
        "calculated_at": now.isoformat(),
        "horizon_start": slots[0].start.isoformat(),
        "horizon_end": slots[-1].end.isoformat(),
    }
    cap = float(config["referencePriceCapEurPerKwh"])
    bands = []
    for configured in config["bands"]:
        reference = min(cap, weighted_percentile(rows, float(configured["pricePercentile"])))
        additional = max(0.0, reference - normal_terminal_price)
        active = float(refill_activation["percent"]) <= float(configured["activateWhenExpectedRefillBelowPercent"])
        bands.append({
            "from_soc_percent": int(configured["fromSocPercent"]),
            "to_soc_percent": int(configured["toSocPercent"]),
            "price_percentile": float(configured["pricePercentile"]),
            "reference_price_eur_per_kwh": reference,
            "additional_scarcity_value_eur_per_kwh": additional,
            "activate_when_expected_refill_below_percent": float(configured["activateWhenExpectedRefillBelowPercent"]),
            "active": active,
            "applied": enabled and active,
        })
    base.update({
        "calculation_available": True,
        "price_percentile_curve": percentile_curve,
        "price_distribution": price_distribution,
        "refill": {**refill, "horizon_start": slots[0].start.isoformat(), "horizon_end": slots[-1].end.isoformat()},
        "refill_activation": refill_activation,
        "bands": bands,
    })
    return base
