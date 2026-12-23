#!/usr/bin/env python3
"""
Compute one-day hourly battery/grid metrics from the live MariaDB status_updates replica.

Default source:
  - host: 127.0.0.1
  - port: 3306
  - user: root
  - password: ""
  - database: sqlite_replication

Default report:
  - date: today in Europe/Amsterdam
  - output: JSON to stdout
  - optional save to file

Metrics per hour:
  - charged_wh
  - discharged_wh
  - battery_pct_start / battery_pct_end / battery_pct_delta
  - grid_from_wh
  - grid_to_wh
  - price_eur_per_kwh
  - grid_from_cost / grid_to_cost / net_cost

Interpolation:
  - linear interpolation between nearest surrounding readings
  - exact boundary readings win
  - one-sided carry is allowed only within a bounded fallback window
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

import pymysql

_COMMON_PYTHON_DIR = Path(__file__).resolve().parents[2] / "common" / "python"
if str(_COMMON_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(_COMMON_PYTHON_DIR))

from system_config import load_system_config  # noqa: E402


DEFAULT_HOST = os.getenv("MARIADB_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.getenv("MARIADB_PORT", "3306"))
DEFAULT_USER = os.getenv("MARIADB_USER", "root")
DEFAULT_PASSWORD = os.getenv("MARIADB_PASSWORD", "")
DEFAULT_DATABASE = os.getenv("MARIADB_DATABASE", "sqlite_replication")
DEFAULT_TABLE = "status_updates"
DEFAULT_PRICE_TABLE = "price_ticks"
DEFAULT_PRODUCTION_DATABASE = os.getenv("ENPHASE_HISTORY_DATABASE", "enphase_history")
DEFAULT_PRODUCTION_TABLE = os.getenv("ENPHASE_PRODUCTION_TABLE", "production_hourly")
DEFAULT_PRODUCTION_SYSTEM_ID = int(os.getenv("ENPHASE_SYSTEM_ID", "5053376"))
DEFAULT_PRODUCTION_SOURCE = os.getenv("ENPHASE_PRODUCTION_SOURCE", "production_micro")
DEFAULT_TIMEZONE = "Europe/Amsterdam"
EVENT_TYPE_CHANGE = "change"
BOUNDARY_FALLBACK_MAX_SECONDS = 3600
COUNTER_DELTA_EPSILON_WH = 1e-9
BATTERY_PNL_METHOD_VERSION = 3

# This file lives in daily_report/tools/; canonical paths for data and repo assets.
DAILY_REPORT_TOOLS_DIR = Path(__file__).resolve().parent
DAILY_REPORT_ROOT = DAILY_REPORT_TOOLS_DIR.parent
REPO_ROOT = DAILY_REPORT_ROOT.parent
DEFAULT_PRICE_ROOT = REPO_ROOT / "main" / "data" / "price"
DEFAULT_OPTIMIZER_SCHEDULE_LOG = Path(
    os.getenv("PLANNER_SHADOW_LOG_PATH", str(REPO_ROOT / "planner" / "data" / "optimizer_schedule.log"))
)


@dataclass(frozen=True)
class StatusRow:
    id: int
    event_type: str
    old_value: Any
    new_value: Any
    p1_total_power: int | None
    electric_level: int | None
    timestamp: int
    total_act_x100: int | None
    total_act_ret_x100: int | None


@dataclass(frozen=True)
class NumericSample:
    ts: int
    value: float


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build one-day hourly grid/battery metrics from sqlite_replication.status_updates."
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Target date in YYYY-MM-DD. Default: today in Europe/Amsterdam.",
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"MariaDB host (default: {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"MariaDB port (default: {DEFAULT_PORT})")
    parser.add_argument("--user", default=DEFAULT_USER, help=f"MariaDB user (default: {DEFAULT_USER})")
    parser.add_argument(
        "--password",
        default=DEFAULT_PASSWORD,
        help="MariaDB password (default: empty string or MARIADB_PASSWORD env value).",
    )
    parser.add_argument(
        "--database",
        default=DEFAULT_DATABASE,
        help=f"MariaDB database (default: {DEFAULT_DATABASE})",
    )
    parser.add_argument(
        "--table",
        default=DEFAULT_TABLE,
        help=f"Source table (default: {DEFAULT_TABLE})",
    )
    parser.add_argument(
        "--price-table",
        default=DEFAULT_PRICE_TABLE,
        help=f"Price tick table (default: {DEFAULT_PRICE_TABLE})",
    )
    parser.add_argument("--production-database", default=DEFAULT_PRODUCTION_DATABASE)
    parser.add_argument("--production-table", default=DEFAULT_PRODUCTION_TABLE)
    parser.add_argument("--production-system-id", type=int, default=DEFAULT_PRODUCTION_SYSTEM_ID)
    parser.add_argument("--production-source", default=DEFAULT_PRODUCTION_SOURCE)
    parser.add_argument(
        "--optimizer-schedule-log",
        default=str(DEFAULT_OPTIMIZER_SCHEDULE_LOG),
        help="Append-only optimizer plan journal used for schedule-assisted discharge valuation.",
    )
    parser.add_argument(
        "--timezone",
        default=DEFAULT_TIMEZONE,
        help=f"IANA timezone (default: {DEFAULT_TIMEZONE})",
    )
    parser.add_argument(
        "--fallback-seconds",
        type=int,
        default=BOUNDARY_FALLBACK_MAX_SECONDS,
        help=f"Maximum one-sided boundary carry in seconds (default: {BOUNDARY_FALLBACK_MAX_SECONDS})",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional output JSON file path. Parent directories are created automatically.",
    )
    return parser.parse_args()


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def load_schedule_map_for_day(
    log_path: str | Path,
    *,
    target_day_start: datetime,
    analysis_end_ts: int,
) -> dict[str, dict[str, Any]]:
    """Select the last recorded plan decision covering each local hour."""
    path = Path(log_path)
    if not path.is_file():
        return {}

    day_end = target_day_start + timedelta(days=1)
    selected: dict[str, dict[str, Any]] = {}
    earliest_relevant = target_day_start - timedelta(days=2)

    def reverse_lines() -> Iterable[str]:
        try:
            handle = path.open("rb")
        except OSError:
            return
        with handle:
            handle.seek(0, os.SEEK_END)
            position = handle.tell()
            remainder = b""
            while position > 0:
                read_size = min(64 * 1024, position)
                position -= read_size
                handle.seek(position)
                block = handle.read(read_size) + remainder
                parts = block.split(b"\n")
                remainder = parts[0]
                for raw_line in reversed(parts[1:]):
                    if raw_line:
                        yield raw_line.decode("utf-8", errors="replace")
            if remainder:
                yield remainder.decode("utf-8", errors="replace")

    for line in reverse_lines():
        try:
            payload = json.loads(line)
        except (TypeError, json.JSONDecodeError):
            continue
        plan = payload.get("plan") if isinstance(payload, dict) else None
        decisions = plan.get("decisions") if isinstance(plan, dict) else None
        try:
            generated = datetime.fromisoformat(str(plan.get("generated_at")))
        except (AttributeError, TypeError, ValueError):
            continue
        if generated < earliest_relevant:
            break
        if generated.tzinfo is None or generated.timestamp() > analysis_end_ts:
            continue
        if not isinstance(decisions, list):
            continue
        for decision in decisions:
            if not isinstance(decision, dict):
                continue
            try:
                start = datetime.fromisoformat(str(decision.get("start")))
                end = datetime.fromisoformat(str(decision.get("end")))
            except (TypeError, ValueError):
                continue
            if start.tzinfo is None or end.tzinfo is None or end <= target_day_start or start >= day_end:
                continue
            hour = max(start, target_day_start).astimezone(target_day_start.tzinfo).hour
            key = f"{hour:02d}"
            if key in selected:
                continue
            schedule_value = decision.get("schedule_value")
            if isinstance(schedule_value, bool) or not isinstance(schedule_value, (str, int, float)):
                schedule_value = None
            load_w = _parse_numeric_value(decision.get("load_w"))
            selected[key] = {
                "schedule_value": schedule_value,
                "load_w": max(0.0, load_w) if load_w is not None else None,
                "generated_at": generated.isoformat(),
                "generated_at_ts": generated.timestamp(),
            }
    return selected


def _round_or_none(value: float | None, digits: int = 2) -> float | None:
    if value is None:
        return None
    return round(value, digits)


def build_saved_report_path(
    target_day_start: datetime,
    *,
    data_root: Path | None = None,
) -> Path:
    base_root = data_root or (DAILY_REPORT_ROOT / "data")
    yyyymm = target_day_start.strftime("%Y%m")
    yyyymmdd = target_day_start.strftime("%Y%m%d")
    return base_root / yyyymm / f"daily_report_{yyyymmdd}.json"


def save_report_json(report: dict[str, Any], output_path: str | Path) -> Path:
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, default=_json_default), encoding="utf-8")
    return output


def _parse_numeric_value(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        return float(value)
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="ignore")
    if isinstance(value, str):
        raw = value.strip()
        if raw == "":
            return None
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            parsed = raw
        if isinstance(parsed, bool):
            return None
        if isinstance(parsed, (int, float)):
            return float(parsed)
        if isinstance(parsed, str):
            try:
                return float(parsed.strip())
            except (TypeError, ValueError):
                return None
    return None


def _dt_to_ts(dt: datetime) -> int:
    return int(dt.timestamp())


def _build_target_day(date_arg: str | None, tz: ZoneInfo) -> datetime:
    if date_arg:
        try:
            return datetime.strptime(date_arg, "%Y-%m-%d").replace(tzinfo=tz)
        except ValueError as exc:
            raise ValueError(f"Invalid --date '{date_arg}', expected YYYY-MM-DD") from exc
    now = datetime.now(tz)
    return datetime(now.year, now.month, now.day, tzinfo=tz)


def _quote_identifier(identifier: str) -> str:
    return "`" + identifier.replace("`", "``") + "`"


def _build_price_file_path(target_day_start: datetime, price_root: Path = DEFAULT_PRICE_ROOT) -> Path:
    yyyymm = target_day_start.strftime("%Y%m")
    yyyymmdd = target_day_start.strftime("%Y%m%d")
    return price_root / yyyymm / f"price{yyyymmdd}.json"


def load_price_map_for_day(
    target_day_start: datetime,
    *,
    price_root: Path = DEFAULT_PRICE_ROOT,
) -> tuple[dict[str, float | None] | None, Path, bool]:
    price_path = _build_price_file_path(target_day_start, price_root=price_root)
    if not price_path.exists():
        return None, price_path, False

    try:
        payload = json.loads(price_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {f"{hour:02d}": None for hour in range(24)}, price_path, True

    if not isinstance(payload, dict):
        return {f"{hour:02d}": None for hour in range(24)}, price_path, True

    prices_by_hour: dict[str, float | None] = {}
    for hour in range(24):
        hour_key = f"{hour:02d}"
        prices_by_hour[hour_key] = _parse_numeric_value(payload.get(hour_key))
    return prices_by_hour, price_path, True


def _price_rows_to_hour_map(rows: Iterable[dict[str, Any]]) -> tuple[dict[str, float | None], int]:
    prices_by_hour: dict[str, float | None] = {f"{hour:02d}": None for hour in range(24)}
    loaded = 0
    for row in rows:
        hour = row.get("local_hour")
        price = _parse_numeric_value(row.get("consumer_eur_per_kwh"))
        if price is None:
            continue
        try:
            hour_int = int(hour)
        except (TypeError, ValueError):
            continue
        if hour_int < 0 or hour_int > 23:
            continue
        hour_key = f"{hour_int:02d}"
        if prices_by_hour[hour_key] is None:
            loaded += 1
        prices_by_hour[hour_key] = price
    return prices_by_hour, loaded


def load_price_map_for_day_from_db(
    *,
    host: str,
    port: int,
    user: str,
    password: str,
    database: str,
    table: str,
    target_day_start: datetime,
) -> tuple[dict[str, float | None] | None, dict[str, float | None] | None, bool, int]:
    quoted_table = _quote_identifier(table)
    local_date = target_day_start.strftime("%Y-%m-%d")
    sql = (
        f"SELECT local_hour, consumer_eur_per_kwh, spot_eur_per_kwh "
        f"FROM {quoted_table} "
        f"WHERE local_date = %s "
        f"ORDER BY local_hour ASC"
    )

    connection = pymysql.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        database=database,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql, (local_date,))
            rows = cursor.fetchall()
    finally:
        connection.close()

    consumer_prices, loaded = _price_rows_to_hour_map(rows)
    spot_prices: dict[str, float | None] = {f"{hour:02d}": None for hour in range(24)}
    for row in rows:
        try:
            hour = int(row.get("local_hour"))
        except (TypeError, ValueError):
            continue
        if 0 <= hour <= 23:
            spot_prices[f"{hour:02d}"] = _parse_numeric_value(row.get("spot_eur_per_kwh"))
    return (
        consumer_prices if loaded > 0 else None,
        spot_prices if loaded > 0 else None,
        loaded > 0,
        loaded,
    )


def load_production_map_for_day_from_db(
    *,
    host: str,
    port: int,
    user: str,
    password: str,
    database: str,
    table: str,
    system_id: int,
    source: str,
    target_day_start: datetime,
) -> dict[str, float]:
    qualified_table = f"{_quote_identifier(database)}.{_quote_identifier(table)}"
    sql = (
        f"SELECT local_hour, energy_wh FROM {qualified_table} "
        "WHERE local_date = %s AND system_id = %s AND source = %s "
        "ORDER BY local_hour ASC"
    )
    connection = pymysql.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        database=database,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql, (target_day_start.strftime("%Y-%m-%d"), system_id, source))
            rows = cursor.fetchall()
    finally:
        connection.close()

    production: dict[str, float] = {}
    for row in rows:
        try:
            hour = int(row.get("local_hour"))
        except (TypeError, ValueError):
            continue
        energy_wh = _parse_numeric_value(row.get("energy_wh"))
        if 0 <= hour <= 23 and energy_wh is not None:
            production[f"{hour:02d}"] = energy_wh
    return production


def fetch_status_rows(
    *,
    host: str,
    port: int,
    user: str,
    password: str,
    database: str,
    table: str,
    start_ts: int,
    end_ts: int,
) -> list[StatusRow]:
    quoted_table = _quote_identifier(table)
    main_sql = (
        f"SELECT id, type, old_value, new_value, p1_total_power, electric_level, timestamp, "
        f"total_act_x100, total_act_ret_x100 "
        f"FROM {quoted_table} "
        f"WHERE timestamp >= %s AND timestamp <= %s "
        f"ORDER BY timestamp ASC, id ASC"
    )
    prev_sql = (
        f"SELECT id, type, old_value, new_value, p1_total_power, electric_level, timestamp, "
        f"total_act_x100, total_act_ret_x100 "
        f"FROM {quoted_table} "
        f"WHERE timestamp < %s "
        f"ORDER BY timestamp DESC, id DESC "
        f"LIMIT 1"
    )
    prev_change_sql = (
        f"SELECT id, type, old_value, new_value, p1_total_power, electric_level, timestamp, "
        f"total_act_x100, total_act_ret_x100 "
        f"FROM {quoted_table} "
        f"WHERE timestamp < %s AND type = %s "
        f"ORDER BY timestamp DESC, id DESC "
        f"LIMIT 1"
    )
    next_sql = (
        f"SELECT id, type, old_value, new_value, p1_total_power, electric_level, timestamp, "
        f"total_act_x100, total_act_ret_x100 "
        f"FROM {quoted_table} "
        f"WHERE timestamp > %s "
        f"ORDER BY timestamp ASC, id ASC "
        f"LIMIT 1"
    )

    connection = pymysql.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        database=database,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,
    )
    try:
        rows: list[StatusRow] = []
        with connection.cursor() as cursor:
            cursor.execute(prev_sql, (start_ts,))
            prev_row = cursor.fetchone()
            if prev_row is not None:
                rows.append(_row_from_db(prev_row))

            cursor.execute(prev_change_sql, (start_ts, EVENT_TYPE_CHANGE))
            prev_change_row = cursor.fetchone()
            if prev_change_row is not None:
                rows.append(_row_from_db(prev_change_row))

            cursor.execute(main_sql, (start_ts, end_ts))
            rows.extend(_row_from_db(row) for row in cursor.fetchall())

            cursor.execute(next_sql, (end_ts,))
            next_row = cursor.fetchone()
            if next_row is not None:
                rows.append(_row_from_db(next_row))
    finally:
        connection.close()

    rows.sort(key=lambda row: (row.timestamp, row.id))
    deduped: list[StatusRow] = []
    seen: set[tuple[int, int]] = set()
    for row in rows:
        key = (row.timestamp, row.id)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    return deduped


def _row_from_db(row: dict[str, Any]) -> StatusRow:
    return StatusRow(
        id=int(row["id"]),
        event_type=str(row["type"]),
        old_value=row.get("old_value"),
        new_value=row.get("new_value"),
        p1_total_power=int(row["p1_total_power"]) if row.get("p1_total_power") is not None else None,
        electric_level=int(row["electric_level"]) if row.get("electric_level") is not None else None,
        timestamp=int(row["timestamp"]),
        total_act_x100=int(row["total_act_x100"]) if row.get("total_act_x100") is not None else None,
        total_act_ret_x100=int(row["total_act_ret_x100"]) if row.get("total_act_ret_x100") is not None else None,
    )


def _build_samples(rows: Iterable[StatusRow], attr: str) -> list[NumericSample]:
    latest_by_ts: dict[int, float] = {}
    for row in rows:
        raw_value = getattr(row, attr)
        value = _parse_numeric_value(raw_value)
        if value is None:
            continue
        latest_by_ts[row.timestamp] = value
    return [NumericSample(ts=ts, value=latest_by_ts[ts]) for ts in sorted(latest_by_ts)]


def _normalize_monotonic_counter_samples(samples: list[NumericSample]) -> list[NumericSample]:
    normalized: list[NumericSample] = []
    offset = 0.0
    last_value: float | None = None

    for sample in samples:
        adjusted_value = sample.value + offset
        if last_value is not None and adjusted_value < last_value:
            offset += last_value - adjusted_value
            adjusted_value = sample.value + offset
        normalized.append(NumericSample(ts=sample.ts, value=adjusted_value))
        last_value = adjusted_value

    return normalized


def _find_before_after(samples: list[NumericSample], target_ts: int) -> tuple[NumericSample | None, NumericSample | None]:
    before: NumericSample | None = None
    after: NumericSample | None = None
    for sample in samples:
        if sample.ts <= target_ts:
            before = sample
            continue
        after = sample
        break
    return before, after


def _samples_in_window(
    samples: list[NumericSample],
    start_ts: int,
    end_ts: int,
) -> list[NumericSample]:
    return [sample for sample in samples if start_ts <= sample.ts <= end_ts]


def interpolate_boundary_value(
    samples: list[NumericSample],
    target_ts: int,
    fallback_seconds: int = BOUNDARY_FALLBACK_MAX_SECONDS,
) -> float | None:
    if not samples:
        return None

    before, after = _find_before_after(samples, target_ts)
    if before is not None and before.ts == target_ts:
        return before.value
    if after is not None and after.ts == target_ts:
        return after.value

    if before is not None and after is not None:
        span = after.ts - before.ts
        if span <= 0:
            return after.value
        ratio = (target_ts - before.ts) / span
        return before.value + ((after.value - before.value) * ratio)

    if before is not None and (target_ts - before.ts) <= fallback_seconds:
        return before.value
    if after is not None and (after.ts - target_ts) <= fallback_seconds:
        return after.value
    return None


def _change_points(rows: Iterable[StatusRow], analysis_end_ts: int) -> list[tuple[int, float]]:
    points: list[tuple[int, float]] = []
    for row in rows:
        if row.event_type != EVENT_TYPE_CHANGE or row.timestamp > analysis_end_ts:
            continue
        power = _parse_numeric_value(row.new_value)
        if power is None:
            continue
        points.append((row.timestamp, power))
    points.sort(key=lambda item: item[0])
    return points


def _integrate_power_window(
    points: list[tuple[int, float]],
    start_ts: int,
    end_ts: int,
) -> tuple[float, float]:
    if end_ts <= start_ts or not points:
        return 0.0, 0.0

    charged_wh = 0.0
    discharged_wh = 0.0
    for idx, (point_ts, power) in enumerate(points):
        segment_start = point_ts
        segment_end = points[idx + 1][0] if idx < len(points) - 1 else end_ts
        if segment_end <= start_ts or segment_start >= end_ts:
            continue
        overlap_start = max(start_ts, segment_start)
        overlap_end = min(end_ts, segment_end)
        if overlap_end <= overlap_start:
            continue
        wh = abs(power) * ((overlap_end - overlap_start) / 3600.0)
        if power > 0:
            charged_wh += wh
        elif power < 0:
            discharged_wh += wh
    return charged_wh, discharged_wh


def _compute_counter_delta_wh(start_value: float | None, end_value: float | None) -> float | None:
    if start_value is None or end_value is None:
        return None

    delta_wh = (end_value - start_value) / 100.0
    if delta_wh < 0.0 and abs(delta_wh) <= COUNTER_DELTA_EPSILON_WH:
        return 0.0
    if delta_wh < 0.0:
        return 0.0
    return delta_wh


def _power_at(points: list[tuple[int, float]], target_ts: int) -> float | None:
    power: float | None = None
    for point_ts, point_power in points:
        if point_ts > target_ts:
            break
        power = point_power
    return power


def _round_wh(value: float) -> int:
    return int(Decimal(str(max(0.0, value))).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _round_split(total_exact: float, primary_exact: float) -> tuple[int, int]:
    total = _round_wh(total_exact)
    primary = max(0, min(total, _round_wh(primary_exact)))
    return primary, total - primary


def _round_milli_eur(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def build_battery_flow_pnl_window(
    *,
    power_points: list[tuple[int, float]],
    grid_from_samples: list[NumericSample],
    grid_to_samples: list[NumericSample],
    start_ts: int,
    end_ts: int,
    consumer_eur_per_kwh: float | None,
    spot_eur_per_kwh: float | None,
    selling_markup_eur_per_kwh: float = 0.0,
    schedule_value: object = None,
    expected_household_wh: float | None = None,
    measured_grid_export_wh: float | None = None,
    expected_charged_wh: float | None = None,
    expected_discharged_wh: float | None = None,
    fallback_seconds: int = BOUNDARY_FALLBACK_MAX_SECONDS,
) -> dict[str, Any]:
    empty = {
        "battery_charge_grid_wh": None,
        "battery_charge_surplus_wh": None,
        "battery_discharge_home_wh": None,
        "battery_discharge_export_wh": None,
        "battery_charge_cost_milli_eur": None,
        "battery_home_savings_milli_eur": None,
        "battery_export_revenue_milli_eur": None,
        "battery_flow_pnl_milli_eur": None,
        "battery_pnl_status": "not_calculated",
        "battery_pnl_method_version": None,
        "battery_pnl_estimation_basis": None,
        "battery_pnl_confidence": None,
    }
    if end_ts <= start_ts:
        return empty

    if _power_at(power_points, start_ts) is None:
        return {
            **empty,
            "battery_pnl_status": "missing_boundary_sample",
            "battery_pnl_method_version": BATTERY_PNL_METHOD_VERSION,
        }

    breakpoints = {start_ts, end_ts}
    breakpoints.update(ts for ts, _power in power_points if start_ts < ts < end_ts)
    breakpoints.update(sample.ts for sample in grid_from_samples if start_ts < sample.ts < end_ts)
    breakpoints.update(sample.ts for sample in grid_to_samples if start_ts < sample.ts < end_ts)
    ordered = sorted(breakpoints)

    charged_exact = 0.0
    discharged_exact = 0.0
    charge_grid_exact = 0.0
    missing_grid_counters = False

    for index in range(len(ordered) - 1):
        segment_start = ordered[index]
        segment_end = ordered[index + 1]
        if segment_end <= segment_start:
            continue
        power = _power_at(power_points, segment_start)
        if power is None or power == 0:
            continue

        energy_wh = abs(power) * ((segment_end - segment_start) / 3600.0)
        if power > 0:
            charged_exact += energy_wh
            counter_start = interpolate_boundary_value(
                grid_from_samples, segment_start, fallback_seconds=fallback_seconds
            )
            counter_end = interpolate_boundary_value(
                grid_from_samples, segment_end, fallback_seconds=fallback_seconds
            )
            import_wh = _compute_counter_delta_wh(counter_start, counter_end)
            if import_wh is None:
                missing_grid_counters = True
            else:
                charge_grid_exact += min(energy_wh, import_wh)
        else:
            discharged_exact += energy_wh

    if missing_grid_counters:
        return {
            **empty,
            "battery_pnl_status": "missing_grid_counters",
            "battery_pnl_method_version": BATTERY_PNL_METHOD_VERSION,
        }

    if (
        (expected_charged_wh is not None and abs(charged_exact - expected_charged_wh) > 1.0)
        or (expected_discharged_wh is not None and abs(discharged_exact - expected_discharged_wh) > 1.0)
    ):
        return {
            **empty,
            "battery_pnl_status": "energy_total_mismatch",
            "battery_pnl_method_version": BATTERY_PNL_METHOD_VERSION,
        }

    charged_total = expected_charged_wh if expected_charged_wh is not None else charged_exact
    discharged_total = expected_discharged_wh if expected_discharged_wh is not None else discharged_exact
    charge_grid_wh, charge_surplus_wh = _round_split(charged_total, charge_grid_exact)
    discharged_total_wh = _round_wh(discharged_total)
    estimation_basis = None
    confidence = None
    if discharged_total_wh <= 0:
        discharge_home_wh = 0
        discharge_export_wh = 0
    elif schedule_value is None:
        return {
            **empty,
            "battery_charge_grid_wh": charge_grid_wh,
            "battery_charge_surplus_wh": charge_surplus_wh,
            "battery_pnl_status": "missing_schedule",
            "battery_pnl_method_version": BATTERY_PNL_METHOD_VERSION,
        }
    elif isinstance(schedule_value, (int, float)) and not isinstance(schedule_value, bool) and schedule_value < 0:
        if expected_household_wh is None:
            return {
                **empty,
                "battery_charge_grid_wh": charge_grid_wh,
                "battery_charge_surplus_wh": charge_surplus_wh,
                "battery_pnl_status": "missing_schedule",
                "battery_pnl_method_version": BATTERY_PNL_METHOD_VERSION,
            }
        expected_home_wh = min(discharged_total_wh, _round_wh(max(0.0, expected_household_wh)))
        discharge_export_wh = discharged_total_wh - expected_home_wh
        if measured_grid_export_wh is not None:
            discharge_export_wh = min(discharge_export_wh, _round_wh(max(0.0, measured_grid_export_wh)))
            confidence = "high"
        else:
            confidence = "medium"
        discharge_home_wh = discharged_total_wh - discharge_export_wh
        estimation_basis = "schedule_fixed_discharge"
    else:
        discharge_home_wh = discharged_total_wh
        discharge_export_wh = 0
        estimation_basis = "schedule_self_consumption"
        confidence = "high"

    if (charge_grid_wh > 0 or discharge_home_wh > 0) and consumer_eur_per_kwh is None:
        status = "missing_consumer_price"
    elif (charge_surplus_wh > 0 or discharge_export_wh > 0) and spot_eur_per_kwh is None:
        status = "missing_spot_price"
    else:
        status = "complete"

    result = {
        **empty,
        "battery_charge_grid_wh": charge_grid_wh,
        "battery_charge_surplus_wh": charge_surplus_wh,
        "battery_discharge_home_wh": discharge_home_wh,
        "battery_discharge_export_wh": discharge_export_wh,
        "battery_pnl_status": status,
        "battery_pnl_method_version": BATTERY_PNL_METHOD_VERSION,
        "battery_pnl_estimation_basis": estimation_basis,
        "battery_pnl_confidence": confidence,
    }
    if status != "complete":
        return result

    consumer = Decimal(str(consumer_eur_per_kwh or 0.0))
    # Storing surplus forgoes the same net revenue as selling it.
    export_price = Decimal(str(spot_eur_per_kwh or 0.0)) - Decimal(str(selling_markup_eur_per_kwh))
    charge_cost = _round_milli_eur(
        (Decimal(charge_grid_wh) * consumer) + (Decimal(charge_surplus_wh) * export_price)
    )
    home_savings = _round_milli_eur(Decimal(discharge_home_wh) * consumer)
    export_revenue = _round_milli_eur(Decimal(discharge_export_wh) * export_price)
    result.update(
        {
            "battery_charge_cost_milli_eur": charge_cost,
            "battery_home_savings_milli_eur": home_savings,
            "battery_export_revenue_milli_eur": export_revenue,
            "battery_flow_pnl_milli_eur": home_savings + export_revenue - charge_cost,
        }
    )
    return result


def build_daily_report(
    rows: list[StatusRow],
    *,
    target_day_start: datetime,
    analysis_end_ts: int,
    tz: ZoneInfo,
    fallback_seconds: int = BOUNDARY_FALLBACK_MAX_SECONDS,
    prices_by_hour: dict[str, float | None] | None = None,
    spot_prices_by_hour: dict[str, float | None] | None = None,
    production_by_hour: dict[str, float] | None = None,
    schedule_by_hour: dict[str, dict[str, Any]] | None = None,
    price_file_path: Path | None = None,
    price_file_found: bool | None = None,
    price_source: str | None = None,
) -> dict[str, Any]:
    selling_markup = load_system_config()["priceConversion"]["sellingMarkupEurPerKwh"]
    day_start_ts = _dt_to_ts(target_day_start)
    day_end_ts = _dt_to_ts(target_day_start + timedelta(days=1))
    effective_end_ts = max(day_start_ts, min(day_end_ts, analysis_end_ts))
    is_partial_day = effective_end_ts < day_end_ts

    battery_samples = _build_samples(rows, "electric_level")
    grid_from_samples = _normalize_monotonic_counter_samples(_build_samples(rows, "total_act_x100"))
    grid_to_samples = _normalize_monotonic_counter_samples(_build_samples(rows, "total_act_ret_x100"))
    power_points = _change_points(rows, effective_end_ts)

    hours: list[dict[str, Any]] = []
    total_charged = 0.0
    total_discharged = 0.0
    total_grid_from = 0.0
    total_grid_to = 0.0
    total_grid_from_cost = 0.0
    total_grid_to_cost = 0.0
    total_net_cost = 0.0
    total_savings = 0.0
    total_charge_cost = 0.0
    pnl_total_keys = (
        "battery_charge_grid_wh",
        "battery_charge_surplus_wh",
        "battery_discharge_home_wh",
        "battery_discharge_export_wh",
        "battery_charge_cost_milli_eur",
        "battery_home_savings_milli_eur",
        "battery_export_revenue_milli_eur",
        "battery_flow_pnl_milli_eur",
    )
    pnl_totals = {key: 0 for key in pnl_total_keys}
    pnl_all_complete = True
    pnl_elapsed_hours = 0

    if price_file_found is None:
        price_file_found = prices_by_hour is not None
    price_hours_available = 0
    if prices_by_hour is not None:
        price_hours_available = sum(1 for value in prices_by_hour.values() if value is not None)

    for hour in range(24):
        hour_key = f"{hour:02d}"
        bucket_start_ts = day_start_ts + (hour * 3600)
        nominal_end_ts = bucket_start_ts + 3600
        effective_bucket_end_ts = min(nominal_end_ts, effective_end_ts)
        is_elapsed = bucket_start_ts < effective_end_ts
        is_partial_hour = is_elapsed and effective_bucket_end_ts < nominal_end_ts

        charged_wh = 0.0
        discharged_wh = 0.0
        battery_start = None
        battery_end = None
        battery_delta = None
        grid_from_wh = None
        grid_to_wh = None
        price_eur_per_kwh = prices_by_hour.get(hour_key) if prices_by_hour is not None else None
        spot_eur_per_kwh = spot_prices_by_hour.get(hour_key) if spot_prices_by_hour is not None else None
        grid_from_cost = None
        grid_to_cost = None
        net_cost = None
        savings_eur = None
        charge_cost_eur = None

        if is_elapsed:
            pnl_elapsed_hours += 1
            charged_wh, discharged_wh = _integrate_power_window(
                power_points,
                bucket_start_ts,
                effective_bucket_end_ts,
            )
            battery_start = interpolate_boundary_value(
                battery_samples, bucket_start_ts, fallback_seconds=fallback_seconds
            )
            battery_end = interpolate_boundary_value(
                battery_samples, effective_bucket_end_ts, fallback_seconds=fallback_seconds
            )
            hourly_battery_samples = _samples_in_window(
                battery_samples,
                bucket_start_ts,
                effective_bucket_end_ts,
            )
            if battery_start is None and hourly_battery_samples:
                battery_start = hourly_battery_samples[0].value
            if battery_end is None and hourly_battery_samples:
                battery_end = hourly_battery_samples[-1].value
            if battery_start is not None and battery_end is not None:
                battery_delta = battery_end - battery_start

            grid_from_start = interpolate_boundary_value(
                grid_from_samples, bucket_start_ts, fallback_seconds=fallback_seconds
            )
            grid_from_end = interpolate_boundary_value(
                grid_from_samples, effective_bucket_end_ts, fallback_seconds=fallback_seconds
            )
            grid_from_wh = _compute_counter_delta_wh(grid_from_start, grid_from_end)

            grid_to_start = interpolate_boundary_value(
                grid_to_samples, bucket_start_ts, fallback_seconds=fallback_seconds
            )
            grid_to_end = interpolate_boundary_value(
                grid_to_samples, effective_bucket_end_ts, fallback_seconds=fallback_seconds
            )
            grid_to_wh = _compute_counter_delta_wh(grid_to_start, grid_to_end)

            total_charged += charged_wh
            total_discharged += discharged_wh
            if grid_from_wh is not None:
                total_grid_from += grid_from_wh
            if grid_to_wh is not None:
                total_grid_to += grid_to_wh

            if price_eur_per_kwh is not None:
                savings_eur = (discharged_wh / 1000.0) * price_eur_per_kwh
                charge_cost_eur = (charged_wh / 1000.0) * price_eur_per_kwh
                total_savings += savings_eur
                total_charge_cost += charge_cost_eur
                if grid_from_wh is not None:
                    grid_from_cost = (grid_from_wh / 1000.0) * price_eur_per_kwh
                    total_grid_from_cost += grid_from_cost
                if grid_to_wh is not None:
                    grid_to_cost = -1.0 * ((grid_to_wh / 1000.0) * price_eur_per_kwh)
                    total_grid_to_cost += grid_to_cost
                if grid_from_cost is not None or grid_to_cost is not None:
                    net_cost = (grid_from_cost or 0.0) + (grid_to_cost or 0.0)
                    total_net_cost += net_cost

            pnl_values = build_battery_flow_pnl_window(
                power_points=power_points,
                grid_from_samples=grid_from_samples,
                grid_to_samples=grid_to_samples,
                start_ts=bucket_start_ts,
                end_ts=effective_bucket_end_ts,
                consumer_eur_per_kwh=price_eur_per_kwh,
                spot_eur_per_kwh=spot_eur_per_kwh,
                selling_markup_eur_per_kwh=selling_markup,
                schedule_value=(schedule_by_hour or {}).get(hour_key, {}).get("schedule_value"),
                expected_household_wh=(
                    (schedule_by_hour or {}).get(hour_key, {}).get("load_w")
                    * ((effective_bucket_end_ts - bucket_start_ts) / 3600.0)
                    if (schedule_by_hour or {}).get(hour_key, {}).get("load_w") is not None
                    else None
                ),
                measured_grid_export_wh=grid_to_wh,
                expected_charged_wh=round(charged_wh, 2),
                expected_discharged_wh=round(discharged_wh, 2),
                fallback_seconds=fallback_seconds,
            )
            if pnl_values["battery_pnl_status"] == "complete":
                for key in pnl_total_keys:
                    pnl_totals[key] += int(pnl_values[key] or 0)
            else:
                pnl_all_complete = False
        else:
            pnl_values = {
                "battery_charge_grid_wh": None,
                "battery_charge_surplus_wh": None,
                "battery_discharge_home_wh": None,
                "battery_discharge_export_wh": None,
                "battery_charge_cost_milli_eur": None,
                "battery_home_savings_milli_eur": None,
                "battery_export_revenue_milli_eur": None,
                "battery_flow_pnl_milli_eur": None,
                "battery_pnl_status": "not_calculated",
                "battery_pnl_method_version": None,
                "battery_pnl_estimation_basis": None,
                "battery_pnl_confidence": None,
            }

        hours.append(
            {
                "hour": hour_key,
                "charged_wh": round(charged_wh, 2),
                "discharged_wh": round(discharged_wh, 2),
                "battery_pct_start": _round_or_none(battery_start),
                "battery_pct_end": _round_or_none(battery_end),
                "battery_pct_delta": _round_or_none(battery_delta),
                "grid_from_wh": _round_or_none(grid_from_wh),
                "grid_to_wh": _round_or_none(grid_to_wh),
                "price_eur_per_kwh": _round_or_none(price_eur_per_kwh, digits=4),
                "spot_eur_per_kwh": _round_or_none(spot_eur_per_kwh, digits=6),
                **pnl_values,
                "grid_from_cost": _round_or_none(grid_from_cost, digits=4),
                "grid_to_cost": _round_or_none(grid_to_cost, digits=4),
                "net_cost": _round_or_none(net_cost, digits=4),
                "savings_eur": _round_or_none(savings_eur, digits=4),
                "charge_cost_eur": _round_or_none(charge_cost_eur, digits=4),
                "is_partial_hour": is_partial_hour,
            }
        )

    day_battery_start = interpolate_boundary_value(
        battery_samples, day_start_ts, fallback_seconds=fallback_seconds
    )
    day_battery_end = interpolate_boundary_value(
        battery_samples, effective_end_ts, fallback_seconds=fallback_seconds
    )
    day_battery_samples = _samples_in_window(
        battery_samples,
        day_start_ts,
        effective_end_ts,
    )
    if day_battery_start is None and day_battery_samples:
        day_battery_start = day_battery_samples[0].value
    if day_battery_end is None and day_battery_samples:
        day_battery_end = day_battery_samples[-1].value
    day_battery_delta = None
    if day_battery_start is not None and day_battery_end is not None:
        day_battery_delta = day_battery_end - day_battery_start

    return {
        "date": target_day_start.strftime("%Y-%m-%d"),
        "timezone": tz.key,
        "day_start_ts": day_start_ts,
        "day_end_ts": day_end_ts,
        "analysis_end_ts": effective_end_ts,
        "is_partial_day": is_partial_day,
        "price_file_found": price_file_found,
        "price_file_path": str(price_file_path) if price_file_path is not None else None,
        "price_source": price_source,
        "price_hours_available": price_hours_available,
        "hours": hours,
        "totals": {
            "charged_wh": round(total_charged, 2),
            "discharged_wh": round(total_discharged, 2),
            "battery_pct_delta_total": _round_or_none(day_battery_delta),
            "grid_from_wh": round(total_grid_from, 2),
            "grid_to_wh": round(total_grid_to, 2),
            "grid_from_cost": _round_or_none(total_grid_from_cost, digits=4) if price_file_found else None,
            "grid_to_cost": _round_or_none(total_grid_to_cost, digits=4) if price_file_found else None,
            "net_cost": _round_or_none(total_net_cost, digits=4) if price_file_found else None,
            "savings_eur": _round_or_none(total_savings, digits=4) if price_file_found else None,
            "charge_cost_eur": _round_or_none(total_charge_cost, digits=4) if price_file_found else None,
            **(
                {key: value for key, value in pnl_totals.items()}
                if pnl_all_complete and pnl_elapsed_hours > 0
                else {key: None for key in pnl_total_keys}
            ),
            "battery_pnl_status": (
                "complete" if pnl_all_complete and pnl_elapsed_hours > 0
                else ("not_calculated" if pnl_elapsed_hours == 0 else "incomplete")
            ),
            "battery_pnl_method_version": BATTERY_PNL_METHOD_VERSION if pnl_elapsed_hours > 0 else None,
        },
    }


def main() -> int:
    args = parse_args()
    tz = ZoneInfo(args.timezone)
    target_day_start = _build_target_day(args.date, tz)
    day_start_ts = _dt_to_ts(target_day_start)
    day_end_ts = _dt_to_ts(target_day_start + timedelta(days=1))
    now_ts = int(time.time())
    analysis_end_ts = min(day_end_ts, now_ts)
    fetch_end_ts = max(analysis_end_ts, day_start_ts)

    try:
        prices_by_hour, spot_prices_by_hour, price_file_found, _price_rows_loaded = load_price_map_for_day_from_db(
            host=args.host,
            port=args.port,
            user=args.user,
            password=args.password,
            database=args.database,
            table=args.price_table,
            target_day_start=target_day_start,
        )
        production_by_hour = load_production_map_for_day_from_db(
            host=args.host,
            port=args.port,
            user=args.user,
            password=args.password,
            database=args.production_database,
            table=args.production_table,
            system_id=args.production_system_id,
            source=args.production_source,
            target_day_start=target_day_start,
        )
        rows = fetch_status_rows(
            host=args.host,
            port=args.port,
            user=args.user,
            password=args.password,
            database=args.database,
            table=args.table,
            start_ts=day_start_ts,
            end_ts=fetch_end_ts,
        )
        report = build_daily_report(
            rows,
            target_day_start=target_day_start,
            analysis_end_ts=analysis_end_ts,
            tz=tz,
            fallback_seconds=args.fallback_seconds,
            prices_by_hour=prices_by_hour,
            spot_prices_by_hour=spot_prices_by_hour,
            production_by_hour=production_by_hour,
            schedule_by_hour=load_schedule_map_for_day(
                args.optimizer_schedule_log,
                target_day_start=target_day_start,
                analysis_end_ts=analysis_end_ts,
            ),
            price_file_path=None,
            price_file_found=price_file_found,
            price_source="db:price_ticks",
        )
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.output:
        save_report_json(report, args.output)

    print(json.dumps(report, indent=2, default=_json_default))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
