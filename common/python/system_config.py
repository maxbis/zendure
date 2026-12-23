"""Strict loader for the shared Zendure system configuration."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Optional, Union
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


DEFAULT_SYSTEM_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "system.json"


class SystemConfigError(ValueError):
    """Raised when the shared system configuration is missing or invalid."""


def load_system_config(config_path: Optional[Union[Path, str]] = None) -> dict[str, Any]:
    """Load, validate and normalize the shared system configuration."""

    return validate_system_config(_load_decoded_config(config_path))


def load_automation_system_config(
    config_path: Optional[Union[Path, str]] = None,
) -> dict[str, Any]:
    """Load only the shared settings consumed by the Pi automation process."""

    return validate_automation_system_config(_load_decoded_config(config_path))


def _load_decoded_config(
    config_path: Optional[Union[Path, str]] = None,
) -> dict[str, Any]:
    """Read and decode a shared system configuration without choosing a profile."""

    path = Path(config_path) if config_path is not None else DEFAULT_SYSTEM_CONFIG_PATH
    if not path.is_file():
        raise SystemConfigError(f"System configuration file not found: {path}")

    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as error:
        raise SystemConfigError(f"Unable to read system configuration file: {path}") from error

    try:
        decoded = json.loads(raw)
    except json.JSONDecodeError as error:
        raise SystemConfigError(
            f"Invalid JSON in system configuration file {path}: "
            f"line {error.lineno} column {error.colno}"
        ) from error

    if not isinstance(decoded, dict):
        raise SystemConfigError("Expected an object at $.")
    return decoded


def validate_automation_system_config(config: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize the subset required by the Pi automation process."""

    schema_version = _require_integer(
        _require_key(config, "schemaVersion", "$"), "$.schemaVersion", 1, 1
    )
    battery = _require_object(_require_key(config, "battery", "$"), "$.battery")
    installation = _require_object(
        _require_key(config, "installation", "$"), "$.installation"
    )

    min_charge_percent = _require_integer(
        _require_key(battery, "minChargePercent", "$.battery"),
        "$.battery.minChargePercent",
        0,
        99,
    )
    max_charge_percent = _require_integer(
        _require_key(battery, "maxChargePercent", "$.battery"),
        "$.battery.maxChargePercent",
        1,
        100,
    )
    if min_charge_percent >= max_charge_percent:
        raise SystemConfigError(
            "$.battery.minChargePercent must be lower than $.battery.maxChargePercent."
        )

    max_charge_power_w = _require_integer(
        _require_key(battery, "maxChargePowerW", "$.battery"),
        "$.battery.maxChargePowerW",
        1,
    )
    max_discharge_power_w = _require_integer(
        _require_key(battery, "maxDischargePowerW", "$.battery"),
        "$.battery.maxDischargePowerW",
        1,
    )
    timezone = _require_non_blank_string(
        _require_key(installation, "timezone", "$.installation"),
        "$.installation.timezone",
    )
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise SystemConfigError(
            "$.installation.timezone is not a recognized IANA timezone."
        ) from error

    return {
        "schemaVersion": schema_version,
        "battery": {
            "minChargePercent": min_charge_percent,
            "maxChargePercent": max_charge_percent,
            "maxChargePowerW": max_charge_power_w,
            "maxDischargePowerW": max_discharge_power_w,
        },
        "installation": {"timezone": timezone},
    }


def validate_system_config(config: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize an already decoded system configuration."""

    _assert_exact_keys(
        config,
        {"schemaVersion", "battery", "forecast", "schedule", "installation", "priceConversion"},
        "$",
    )

    schema_version = _require_integer(config["schemaVersion"], "$.schemaVersion", 1, 1)
    battery = _require_object(config["battery"], "$.battery")
    forecast = _require_object(config["forecast"], "$.forecast")
    schedule = _require_object(config["schedule"], "$.schedule")
    installation = _require_object(config["installation"], "$.installation")
    price_conversion = _require_object(config["priceConversion"], "$.priceConversion")

    battery_keys = {
        "capacityWh",
        "minChargePercent",
        "maxChargePercent",
        "efficiency",
        "maxChargePowerW",
        "maxDischargePowerW",
    }
    if "roundTripEfficiency" in battery:
        battery_keys.add("roundTripEfficiency")
    if "wearCostEurPerKwhDischarged" in battery:
        battery_keys.add("wearCostEurPerKwhDischarged")
    if "minimumGridArbitrageMarginEurPerKwhCharged" in battery:
        battery_keys.add("minimumGridArbitrageMarginEurPerKwhCharged")
    battery_keys.add("dynamicReserve")
    _assert_exact_keys(battery, battery_keys, "$.battery")
    capacity_wh = _require_integer(battery["capacityWh"], "$.battery.capacityWh", 1)
    min_charge_percent = _require_integer(
        battery["minChargePercent"], "$.battery.minChargePercent", 0, 99
    )
    max_charge_percent = _require_integer(
        battery["maxChargePercent"], "$.battery.maxChargePercent", 1, 100
    )
    if min_charge_percent >= max_charge_percent:
        raise SystemConfigError(
            "$.battery.minChargePercent must be lower than $.battery.maxChargePercent."
        )
    efficiency = _require_number(battery["efficiency"], "$.battery.efficiency", 0.0, 1.0, exclusive_minimum=True)
    round_trip_efficiency = None
    if "roundTripEfficiency" in battery:
        round_trip_efficiency = _require_number(
            battery["roundTripEfficiency"],
            "$.battery.roundTripEfficiency",
            0.0,
            1.0,
            exclusive_minimum=True,
        )
    wear_cost_eur_per_kwh_discharged = None
    if "wearCostEurPerKwhDischarged" in battery:
        wear_cost_eur_per_kwh_discharged = _require_number(
            battery["wearCostEurPerKwhDischarged"],
            "$.battery.wearCostEurPerKwhDischarged",
            0.0,
        )
    minimum_grid_arbitrage_margin_eur_per_kwh_charged = None
    if "minimumGridArbitrageMarginEurPerKwhCharged" in battery:
        minimum_grid_arbitrage_margin_eur_per_kwh_charged = _require_number(
            battery["minimumGridArbitrageMarginEurPerKwhCharged"],
            "$.battery.minimumGridArbitrageMarginEurPerKwhCharged",
            0.0,
        )
    dynamic_reserve = _validate_dynamic_reserve(
        battery["dynamicReserve"], min_charge_percent, max_charge_percent
    )
    max_charge_power_w = _require_integer(
        battery["maxChargePowerW"], "$.battery.maxChargePowerW", 1
    )
    max_discharge_power_w = _require_integer(
        battery["maxDischargePowerW"], "$.battery.maxDischargePowerW", 1
    )

    forecast_keys = {"householdUsageProfilePath", "defaultHouseholdUsageWByHour"}
    if "solarSafetyPercent" in forecast:
        forecast_keys.add("solarSafetyPercent")
    _assert_exact_keys(forecast, forecast_keys, "$.forecast")
    solar_safety_percent = _require_integer(
        forecast.get("solarSafetyPercent", 100),
        "$.forecast.solarSafetyPercent",
        0,
        100,
    )
    household_usage_profile_path = _require_non_blank_string(
        forecast["householdUsageProfilePath"],
        "$.forecast.householdUsageProfilePath",
    )
    default_household_usage = _require_object(
        forecast["defaultHouseholdUsageWByHour"],
        "$.forecast.defaultHouseholdUsageWByHour",
    )
    household_usage_hours = {f"{hour:02d}:00" for hour in range(24)}
    _assert_exact_keys(
        default_household_usage,
        household_usage_hours,
        "$.forecast.defaultHouseholdUsageWByHour",
    )
    default_household_usage_w_by_hour = [
        _require_integer(
            default_household_usage[f"{hour:02d}:00"],
            f"$.forecast.defaultHouseholdUsageWByHour.{hour:02d}:00",
            0,
        )
        for hour in range(24)
    ]

    schedule_keys = {"minPowerW", "maxPowerW", "powerStepW"}
    if "activeHourDeadbandW" in schedule:
        schedule_keys.add("activeHourDeadbandW")
    _assert_exact_keys(schedule, schedule_keys, "$.schedule")
    min_power_w = _require_integer(schedule["minPowerW"], "$.schedule.minPowerW", -(2**63), 0)
    max_power_w = _require_integer(schedule["maxPowerW"], "$.schedule.maxPowerW", 0)
    power_step_w = _require_integer(schedule["powerStepW"], "$.schedule.powerStepW", 1)
    active_hour_deadband_w = _require_integer(
        schedule.get("activeHourDeadbandW", 0),
        "$.schedule.activeHourDeadbandW",
        0,
    )
    if min_power_w >= max_power_w:
        raise SystemConfigError("$.schedule.minPowerW must be lower than $.schedule.maxPowerW.")

    _assert_exact_keys(
        installation,
        {"name", "latitude", "longitude", "timezone"},
        "$.installation",
    )
    name = _require_non_blank_string(installation["name"], "$.installation.name")
    latitude = _require_number(installation["latitude"], "$.installation.latitude", -90.0, 90.0)
    longitude = _require_number(
        installation["longitude"], "$.installation.longitude", -180.0, 180.0
    )
    timezone = _require_non_blank_string(installation["timezone"], "$.installation.timezone")
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise SystemConfigError("$.installation.timezone is not a recognized IANA timezone.") from error

    price_conversion = {"sellingMarkupEurPerKwh": 0.0, **price_conversion}
    _assert_exact_keys(
        price_conversion,
        {
            "supplierMarkupEurPerKwh",
            "sellingMarkupEurPerKwh",
            "energyTaxEurPerKwh",
            "vatMultiplier",
            "consumerPrecision",
            "spotPrecision",
        },
        "$.priceConversion",
    )
    supplier_markup = _require_number(
        price_conversion["supplierMarkupEurPerKwh"],
        "$.priceConversion.supplierMarkupEurPerKwh",
        0.0,
    )
    selling_markup = _require_number(
        price_conversion["sellingMarkupEurPerKwh"],
        "$.priceConversion.sellingMarkupEurPerKwh",
        0.0,
    )
    energy_tax = _require_number(
        price_conversion["energyTaxEurPerKwh"],
        "$.priceConversion.energyTaxEurPerKwh",
        0.0,
    )
    vat_multiplier = _require_number(
        price_conversion["vatMultiplier"],
        "$.priceConversion.vatMultiplier",
        0.0,
        exclusive_minimum=True,
    )
    consumer_precision = _require_integer(
        price_conversion["consumerPrecision"],
        "$.priceConversion.consumerPrecision",
        0,
        12,
    )
    spot_precision = _require_integer(
        price_conversion["spotPrecision"],
        "$.priceConversion.spotPrecision",
        0,
        12,
    )

    normalized_battery = {
        "capacityWh": capacity_wh,
        "minChargePercent": min_charge_percent,
        "maxChargePercent": max_charge_percent,
        "efficiency": efficiency,
        "maxChargePowerW": max_charge_power_w,
        "maxDischargePowerW": max_discharge_power_w,
    }
    if round_trip_efficiency is not None:
        normalized_battery["roundTripEfficiency"] = round_trip_efficiency
    if wear_cost_eur_per_kwh_discharged is not None:
        normalized_battery["wearCostEurPerKwhDischarged"] = wear_cost_eur_per_kwh_discharged
    if minimum_grid_arbitrage_margin_eur_per_kwh_charged is not None:
        normalized_battery["minimumGridArbitrageMarginEurPerKwhCharged"] = (
            minimum_grid_arbitrage_margin_eur_per_kwh_charged
        )
    normalized_battery["dynamicReserve"] = dynamic_reserve

    return {
        "schemaVersion": schema_version,
        "battery": normalized_battery,
        "forecast": {
            "solarSafetyPercent": solar_safety_percent,
            "householdUsageProfilePath": household_usage_profile_path,
            "defaultHouseholdUsageWByHour": default_household_usage_w_by_hour,
        },
        "schedule": {
            "minPowerW": min_power_w,
            "maxPowerW": max_power_w,
            "powerStepW": power_step_w,
            "activeHourDeadbandW": active_hour_deadband_w,
        },
        "installation": {
            "name": name,
            "latitude": latitude,
            "longitude": longitude,
            "timezone": timezone,
        },
        "priceConversion": {
            "supplierMarkupEurPerKwh": supplier_markup,
            "sellingMarkupEurPerKwh": selling_markup,
            "energyTaxEurPerKwh": energy_tax,
            "vatMultiplier": vat_multiplier,
            "consumerPrecision": consumer_precision,
            "spotPrecision": spot_precision,
        },
    }


def _validate_dynamic_reserve(value: Any, min_soc: int, max_soc: int) -> dict[str, Any]:
    reserve = _require_object(value, "$.battery.dynamicReserve")
    reserve_keys = {
        "enabled", "priceHistoryDays", "priceHistoryHalfLifeDays",
        "referencePriceCapEurPerKwh", "bands",
    }
    if "cheapGridChargePercentile" in reserve:
        reserve_keys.add("cheapGridChargePercentile")
    _assert_exact_keys(reserve, reserve_keys, "$.battery.dynamicReserve")
    enabled = reserve["enabled"]
    if not isinstance(enabled, bool):
        raise SystemConfigError("$.battery.dynamicReserve.enabled must be a boolean.")
    if "cheapGridChargePercentile" in reserve:
        _require_number(
            reserve["cheapGridChargePercentile"],
            "$.battery.dynamicReserve.cheapGridChargePercentile",
            0.0,
            100.0,
        )
    bands_raw = reserve["bands"]
    if not isinstance(bands_raw, list) or not bands_raw:
        raise SystemConfigError("$.battery.dynamicReserve.bands must be a non-empty array.")
    bands = []
    previous_to = None
    previous_percentile = None
    previous_refill = None
    for index, raw_band in enumerate(bands_raw):
        path = f"$.battery.dynamicReserve.bands[{index}]"
        band = _require_object(raw_band, path)
        _assert_exact_keys(band, {"fromSocPercent", "toSocPercent", "pricePercentile", "activateWhenExpectedRefillBelowPercent"}, path)
        from_soc = _require_integer(band["fromSocPercent"], path + ".fromSocPercent", min_soc, max_soc)
        to_soc = _require_integer(band["toSocPercent"], path + ".toSocPercent", min_soc, max_soc)
        percentile = _require_number(band["pricePercentile"], path + ".pricePercentile", 0.0, 100.0)
        refill = _require_number(band["activateWhenExpectedRefillBelowPercent"], path + ".activateWhenExpectedRefillBelowPercent", 0.0, 100.0)
        if from_soc >= to_soc:
            raise SystemConfigError(path + ".fromSocPercent must be lower than toSocPercent.")
        if index == 0 and from_soc != min_soc:
            raise SystemConfigError(path + ".fromSocPercent must equal $.battery.minChargePercent.")
        if previous_to is not None and from_soc != previous_to:
            raise SystemConfigError(path + ".fromSocPercent must equal the previous band toSocPercent.")
        if previous_percentile is not None and percentile >= previous_percentile:
            raise SystemConfigError(path + ".pricePercentile must be lower than the deeper band percentile.")
        if previous_refill is not None and refill >= previous_refill:
            raise SystemConfigError(path + ".activateWhenExpectedRefillBelowPercent must be lower than the deeper band boundary.")
        bands.append({"fromSocPercent": from_soc, "toSocPercent": to_soc, "pricePercentile": percentile, "activateWhenExpectedRefillBelowPercent": refill})
        previous_to, previous_percentile, previous_refill = to_soc, percentile, refill
    return {
        "enabled": enabled,
        "priceHistoryDays": _require_integer(reserve["priceHistoryDays"], "$.battery.dynamicReserve.priceHistoryDays", 1),
        "priceHistoryHalfLifeDays": _require_number(reserve["priceHistoryHalfLifeDays"], "$.battery.dynamicReserve.priceHistoryHalfLifeDays", 0.0, exclusive_minimum=True),
        "referencePriceCapEurPerKwh": _require_number(reserve["referencePriceCapEurPerKwh"], "$.battery.dynamicReserve.referencePriceCapEurPerKwh", 0.0),
        "bands": bands,
    }


def _require_object(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SystemConfigError(f"Expected an object at {path}.")
    return value


def _require_key(value: dict[str, Any], key: str, path: str) -> Any:
    if key not in value:
        raise SystemConfigError(f"Invalid properties at {path} (missing: {key}).")
    return value[key]


def _assert_exact_keys(value: dict[str, Any], expected: set[str], path: str) -> None:
    actual = set(value)
    missing = sorted(expected - actual)
    unknown = sorted(actual - expected)
    if not missing and not unknown:
        return

    details = []
    if missing:
        details.append(f"missing: {', '.join(missing)}")
    if unknown:
        details.append(f"unknown: {', '.join(unknown)}")
    raise SystemConfigError(f"Invalid properties at {path} ({'; '.join(details)}).")


def _require_integer(value: Any, path: str, minimum: int, maximum: Optional[int] = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SystemConfigError(f"{path} must be an integer.")
    if value < minimum:
        raise SystemConfigError(f"{path} must be at least {minimum}.")
    if maximum is not None and value > maximum:
        raise SystemConfigError(f"{path} must be at most {maximum}.")
    return value


def _require_number(
    value: Any,
    path: str,
    minimum: float,
    maximum: Optional[float] = None,
    *,
    exclusive_minimum: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SystemConfigError(f"{path} must be a number.")

    number = float(value)
    if not math.isfinite(number):
        raise SystemConfigError(f"{path} must be a finite number.")
    if (exclusive_minimum and number <= minimum) or (not exclusive_minimum and number < minimum):
        comparison = "greater than" if exclusive_minimum else "at least"
        raise SystemConfigError(f"{path} must be {comparison} {_format_number(minimum)}.")
    if maximum is not None and number > maximum:
        raise SystemConfigError(f"{path} must be at most {_format_number(maximum)}.")
    return number


def _require_non_blank_string(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SystemConfigError(f"{path} must be a non-blank string.")
    return value


def _format_number(value: float) -> str:
    return f"{value:.12f}".rstrip("0").rstrip(".")
