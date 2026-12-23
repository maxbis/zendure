#!/usr/bin/env python
"""Cross-language tests for the read-only shared system configuration loaders."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path
from typing import Optional

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
SYSTEM_CONFIG_FILE = REPO_ROOT / "common" / "config" / "system.json"
SYSTEM_SCHEMA_FILE = REPO_ROOT / "common" / "config" / "system.schema.json"
PHP_LOADER_FILE = REPO_ROOT / "common" / "php" / "system_config.php"
PYTHON_LOADER_DIR = REPO_ROOT / "common" / "python"

sys.path.insert(0, str(PYTHON_LOADER_DIR))

from system_config import SystemConfigError, load_system_config  # noqa: E402


EXPECTED_CONFIG = {
    "schemaVersion": 1,
    "battery": {
        "capacityWh": 5760,
        "minChargePercent": 15,
        "maxChargePercent": 91,
        "efficiency": 0.9,
        "roundTripEfficiency": 0.85,
        "wearCostEurPerKwhDischarged": 0.0005,
        "minimumGridArbitrageMarginEurPerKwhCharged": 0.02,
        "dynamicReserve": {
            "enabled": True,
            "priceHistoryDays": 21,
            "priceHistoryHalfLifeDays": 7.0,
            "referencePriceCapEurPerKwh": 0.8,
            "bands": [
                {"fromSocPercent": 15, "toSocPercent": 25, "pricePercentile": 95.0, "activateWhenExpectedRefillBelowPercent": 100.0},
                {"fromSocPercent": 25, "toSocPercent": 40, "pricePercentile": 85.0, "activateWhenExpectedRefillBelowPercent": 60.0},
                {"fromSocPercent": 40, "toSocPercent": 50, "pricePercentile": 75.0, "activateWhenExpectedRefillBelowPercent": 25.0},
            ],
        },
        "maxChargePowerW": 1200,
        "maxDischargePowerW": 2000,
    },
    "forecast": {
        "solarSafetyPercent": 90,
        "householdUsageProfilePath": "planner/data/household_usage_profile.json",
        "defaultHouseholdUsageWByHour": [
            115, 100, 90, 90, 90, 90, 90, 110,
            170, 170, 200, 170, 190, 220, 240, 220,
            170, 250, 280, 210, 210, 110, 130, 130,
        ],
    },
    "schedule": {
        "minPowerW": -1800,
        "maxPowerW": 1200,
        "powerStepW": 100,
        "activeHourDeadbandW": 0,
    },
    "installation": {
        "name": "Amsterdam",
        "latitude": 52.3676,
        "longitude": 4.9041,
        "timezone": "Europe/Amsterdam",
    },
    "priceConversion": {
        "supplierMarkupEurPerKwh": 0.0219,
        "sellingMarkupEurPerKwh": 0.0,
        "energyTaxEurPerKwh": 0.0898,
        "vatMultiplier": 1.21,
        "consumerPrecision": 4,
        "spotPrecision": 6,
    },
}

SOURCE_CONFIG = copy.deepcopy(EXPECTED_CONFIG)
SOURCE_CONFIG["forecast"]["defaultHouseholdUsageWByHour"] = {
    f"{hour:02d}:00": usage_w
    for hour, usage_w in enumerate(EXPECTED_CONFIG["forecast"]["defaultHouseholdUsageWByHour"])
}


def _run_php_loader(path: Optional[Path] = None) -> subprocess.CompletedProcess[str]:
    load_expression = "loadSystemConfig()" if path is None else "loadSystemConfig($argv[1])"
    php_code = (
        f'require {json.dumps(str(PHP_LOADER_FILE))};'
        "try {"
        f"$config={load_expression};"
        "echo json_encode($config, JSON_UNESCAPED_SLASHES|JSON_PRESERVE_ZERO_FRACTION);"
        "} catch (Throwable $error) {"
        "fwrite(STDERR, $error->getMessage());"
        "exit(1);"
        "}"
    )
    command = ["php", "-r", php_code]
    if path is not None:
        command.append(str(path))
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
    )


def _write_config(path: Path, payload: object) -> Path:
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def _assert_both_reject(path: Path, expected_message: str) -> None:
    with pytest.raises(SystemConfigError, match=expected_message):
        load_system_config(path)

    php_result = _run_php_loader(path)
    assert php_result.returncode == 1
    assert expected_message.replace("\\", "") in php_result.stderr


def test_default_python_loader_returns_approved_configuration():
    assert load_system_config() == EXPECTED_CONFIG


def test_source_configuration_uses_explicit_local_hour_keys():
    assert json.loads(SYSTEM_CONFIG_FILE.read_text(encoding="utf-8")) == SOURCE_CONFIG


def test_default_php_loader_returns_approved_configuration():
    php_result = _run_php_loader()

    assert php_result.returncode == 0, php_result.stderr
    assert json.loads(php_result.stdout) == EXPECTED_CONFIG


def test_php_and_python_loaders_return_identical_configuration():
    python_config = load_system_config(SYSTEM_CONFIG_FILE)
    php_result = _run_php_loader(SYSTEM_CONFIG_FILE)

    assert php_result.returncode == 0, php_result.stderr
    assert json.loads(php_result.stdout) == python_config == EXPECTED_CONFIG


def test_missing_selling_markup_defaults_to_zero(tmp_path: Path):
    payload = copy.deepcopy(SOURCE_CONFIG)
    payload["priceConversion"].pop("sellingMarkupEurPerKwh")
    path = _write_config(tmp_path / "system.json", payload)
    assert load_system_config(path) == EXPECTED_CONFIG
    assert json.loads(_run_php_loader(path).stdout) == EXPECTED_CONFIG


def test_missing_solar_safety_percent_defaults_to_one_hundred(tmp_path: Path):
    payload = copy.deepcopy(SOURCE_CONFIG)
    payload["forecast"].pop("solarSafetyPercent")
    path = _write_config(tmp_path / "system.json", payload)

    python_config = load_system_config(path)
    php_result = _run_php_loader(path)

    assert php_result.returncode == 0, php_result.stderr
    assert python_config["forecast"]["solarSafetyPercent"] == 100
    assert json.loads(php_result.stdout)["forecast"]["solarSafetyPercent"] == 100


def test_dynamic_reserve_master_switch_can_be_disabled(tmp_path: Path):
    payload = copy.deepcopy(SOURCE_CONFIG)
    payload["battery"]["dynamicReserve"]["enabled"] = False
    path = _write_config(tmp_path / "system.json", payload)

    python_config = load_system_config(path)
    php_result = _run_php_loader(path)

    assert php_result.returncode == 0, php_result.stderr
    assert python_config["battery"]["dynamicReserve"]["enabled"] is False
    assert json.loads(php_result.stdout) == python_config


def test_legacy_cheap_grid_percentile_is_accepted_but_omitted(tmp_path: Path):
    payload = copy.deepcopy(SOURCE_CONFIG)
    payload["battery"]["dynamicReserve"]["cheapGridChargePercentile"] = 25
    path = _write_config(tmp_path / "system.json", payload)

    python_config = load_system_config(path)
    php_result = _run_php_loader(path)

    assert php_result.returncode == 0, php_result.stderr
    assert "cheapGridChargePercentile" not in python_config["battery"]["dynamicReserve"]
    assert json.loads(php_result.stdout) == python_config


def test_minimum_grid_arbitrage_margin_is_optional(tmp_path: Path):
    payload = copy.deepcopy(SOURCE_CONFIG)
    payload["battery"].pop("minimumGridArbitrageMarginEurPerKwhCharged")
    path = _write_config(tmp_path / "system.json", payload)

    python_config = load_system_config(path)
    php_result = _run_php_loader(path)

    assert php_result.returncode == 0, php_result.stderr
    assert "minimumGridArbitrageMarginEurPerKwhCharged" not in python_config["battery"]
    assert json.loads(php_result.stdout) == python_config


def test_schema_contract_matches_loader_sections():
    schema = json.loads(SYSTEM_SCHEMA_FILE.read_text(encoding="utf-8"))

    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(EXPECTED_CONFIG)
    for section in ("battery", "forecast", "schedule", "installation", "priceConversion"):
        section_schema = schema["properties"][section]
        assert section_schema["additionalProperties"] is False
        expected_required = set(EXPECTED_CONFIG[section])
        if section == "battery":
            expected_required.remove("roundTripEfficiency")
            expected_required.remove("wearCostEurPerKwhDischarged")
            expected_required.remove("minimumGridArbitrageMarginEurPerKwhCharged")
            assert "roundTripEfficiency" in section_schema["properties"]
            assert "wearCostEurPerKwhDischarged" in section_schema["properties"]
            assert "minimumGridArbitrageMarginEurPerKwhCharged" in section_schema["properties"]
            assert "dynamicReserve" in section_schema["properties"]
        if section == "priceConversion":
            expected_required.remove("sellingMarkupEurPerKwh")
            assert section_schema["properties"]["sellingMarkupEurPerKwh"]["default"] == 0
        if section == "schedule":
            expected_required.remove("activeHourDeadbandW")
            assert "activeHourDeadbandW" in section_schema["properties"]
        if section == "forecast":
            expected_required.remove("solarSafetyPercent")
            assert section_schema["properties"]["solarSafetyPercent"]["default"] == 100
        assert set(section_schema["required"]) == expected_required

    usage_schema = schema["properties"]["forecast"]["properties"]["defaultHouseholdUsageWByHour"]
    assert usage_schema["type"] == "object"
    assert usage_schema["minProperties"] == usage_schema["maxProperties"] == 24
    assert usage_schema["propertyNames"]["enum"] == [f"{hour:02d}:00" for hour in range(24)]


@pytest.mark.parametrize(
    ("mutate", "expected_message"),
    [
        (lambda value: value.pop("battery"), r"Invalid properties at \$ \(missing: battery\)\."),
        (lambda value: value.update({"unexpected": True}), r"Invalid properties at \$ \(unknown: unexpected\)\."),
        (lambda value: value["battery"].pop("capacityWh"), r"Invalid properties at \$\.battery \(missing: capacityWh\)\."),
        (lambda value: value["battery"].update({"unexpected": True}), r"Invalid properties at \$\.battery \(unknown: unexpected\)\."),
        (lambda value: value.update({"schemaVersion": 2}), r"\$\.schemaVersion must be at most 1\."),
        (lambda value: value["battery"].update({"capacityWh": 0}), r"\$\.battery\.capacityWh must be at least 1\."),
        (lambda value: value["battery"].update({"minChargePercent": True}), r"\$\.battery\.minChargePercent must be an integer\."),
        (lambda value: value["battery"].update({"minChargePercent": 91}), r"must be lower than"),
        (lambda value: value["battery"].update({"efficiency": 0}), r"efficiency must be greater than 0\."),
        (lambda value: value["battery"].update({"efficiency": 1.01}), r"efficiency must be at most 1\."),
        (lambda value: value["battery"].update({"roundTripEfficiency": 0}), r"roundTripEfficiency must be greater than 0\."),
        (lambda value: value["battery"].update({"roundTripEfficiency": 1.01}), r"roundTripEfficiency must be at most 1\."),
        (lambda value: value["battery"].update({"wearCostEurPerKwhDischarged": -0.01}), r"wearCostEurPerKwhDischarged must be at least 0\."),
        (lambda value: value["battery"].update({"minimumGridArbitrageMarginEurPerKwhCharged": -0.01}), r"minimumGridArbitrageMarginEurPerKwhCharged must be at least 0\."),
        (lambda value: value["battery"]["dynamicReserve"].update({"enabled": 1}), r"dynamicReserve\.enabled must be a boolean\."),
        (lambda value: value["battery"]["dynamicReserve"]["bands"][0].update({"fromSocPercent": 16}), r"fromSocPercent must equal \$\.battery\.minChargePercent\."),
        (lambda value: value["battery"].update({"maxChargePowerW": 0}), r"maxChargePowerW must be at least 1\."),
        (lambda value: value["forecast"]["defaultHouseholdUsageWByHour"].pop("04:00"), r"Invalid properties at \$\.forecast\.defaultHouseholdUsageWByHour \(missing: 04:00\)\."),
        (lambda value: value["forecast"].update({"solarSafetyPercent": 101}), r"solarSafetyPercent must be at most 100\."),
        (lambda value: value["forecast"].update({"householdUsageProfilePath": " "}), r"householdUsageProfilePath must be a non-blank string\."),
        (lambda value: value["forecast"]["defaultHouseholdUsageWByHour"].update({"24:00": 100}), r"Invalid properties at \$\.forecast\.defaultHouseholdUsageWByHour \(unknown: 24:00\)\."),
        (lambda value: value["forecast"]["defaultHouseholdUsageWByHour"].__setitem__("04:00", -1), r"defaultHouseholdUsageWByHour\.04:00 must be at least 0\."),
        (lambda value: value["schedule"].update({"minPowerW": 1}), r"minPowerW must be at most 0\."),
        (lambda value: value["schedule"].update({"maxPowerW": 0, "minPowerW": 0}), r"minPowerW must be lower than"),
        (lambda value: value["schedule"].update({"powerStepW": 0}), r"powerStepW must be at least 1\."),
        (lambda value: value["installation"].update({"latitude": 91}), r"\$\.installation\.latitude must be at most 90\."),
        (lambda value: value["installation"].update({"timezone": "Not/AZone"}), r"not a recognized IANA timezone"),
        (lambda value: value["priceConversion"].update({"sellingMarkupEurPerKwh": -0.01}), r"sellingMarkupEurPerKwh must be at least 0\."),
        (lambda value: value["priceConversion"].update({"supplierMarkupEurPerKwh": -0.01}), r"supplierMarkupEurPerKwh must be at least 0\."),
        (lambda value: value["priceConversion"].update({"vatMultiplier": 0}), r"vatMultiplier must be greater than 0\."),
        (lambda value: value["priceConversion"].update({"spotPrecision": 13}), r"spotPrecision must be at most 12\."),
    ],
)
def test_php_and_python_reject_invalid_contracts(tmp_path: Path, mutate, expected_message: str):
    payload = copy.deepcopy(SOURCE_CONFIG)
    mutate(payload)
    path = _write_config(tmp_path / "system.json", payload)
    _assert_both_reject(path, expected_message)


def test_php_and_python_reject_invalid_json(tmp_path: Path):
    path = tmp_path / "system.json"
    path.write_text('{"schemaVersion":', encoding="utf-8")

    with pytest.raises(SystemConfigError, match="Invalid JSON"):
        load_system_config(path)
    php_result = _run_php_loader(path)
    assert php_result.returncode == 1
    assert "Invalid JSON" in php_result.stderr


def test_php_and_python_reject_non_object_root(tmp_path: Path):
    path = _write_config(tmp_path / "system.json", [])
    _assert_both_reject(path, r"Expected an object at \$\.")


def test_php_and_python_reject_missing_file(tmp_path: Path):
    path = tmp_path / "missing.json"

    with pytest.raises(SystemConfigError, match="file not found"):
        load_system_config(path)
    php_result = _run_php_loader(path)
    assert php_result.returncode == 1
    assert "file not found" in php_result.stderr
