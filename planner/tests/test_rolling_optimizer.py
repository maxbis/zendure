from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from zoneinfo import ZoneInfo

from planner.clients import PricePayload, RuntimeReadings
from planner.models import BatteryState
from planner.rolling_optimizer import (
    RollingInputSlot,
    _adaptive_netzero_bidirectional_discharge_limit_w,
    _adaptive_netzero_minus_limit_w,
    _battery_wear_cost,
    _grid_arbitrage_margin_cost,
    _linear_netzero_minus_price_score,
    _scarcity_discharge_cost,
    _normalize_netzero_plus_charge_limit,
    build_rolling_boundaries,
    optimize_rolling_schedule,
)
from planner.shadow import append_json_line, build_shadow_slots, retained_energy_valuation, run_shadow_once, solar_forecast_updated_at, write_json_atomic
from planner.tests.support import build_test_settings


class RollingOptimizerTests(unittest.TestCase):
    def test_grid_arbitrage_margin_cost_excludes_solar_surplus(self) -> None:
        self.assertEqual(_grid_arbitrage_margin_cost(1000, 200, 0, 1.0, 0.02), 0.02)
        self.assertEqual(_grid_arbitrage_margin_cost(1000, 200, 1200, 1.0, 0.02), 0.0)
        self.assertEqual(_grid_arbitrage_margin_cost(1000, 200, 700, 1.0, 0.02), 0.01)
        self.assertEqual(_grid_arbitrage_margin_cost(-1000, 200, 0, 1.0, 0.02), 0.0)

    def test_battery_wear_cost_is_applied_to_discharge_only(self) -> None:
        self.assertEqual(_battery_wear_cost(1000, 1.0, 0.0005), 0.0)
        self.assertEqual(_battery_wear_cost(0, 1.0, 0.0005), 0.0)
        self.assertEqual(_battery_wear_cost(-1000, 1.0, 0.0005), 0.0005)

    def test_scarcity_discharge_cost_only_prices_energy_inside_applied_band(self) -> None:
        bands = [{"from_soc_percent": 15, "to_soc_percent": 26, "additional_scarcity_value_eur_per_kwh": 0.10, "applied": True}]
        self.assertAlmostEqual(
            _scarcity_discharge_cost(
                start_energy_wh=300.0,
                end_energy_wh=200.0,
                capacity_wh=1000.0,
                discharge_efficiency=1.0,
                bands=bands,
            ),
            0.006,
        )
        self.assertEqual(
            _scarcity_discharge_cost(
                start_energy_wh=400.0,
                end_energy_wh=300.0,
                capacity_wh=1000.0,
                discharge_efficiency=1.0,
                bands=bands,
            ),
            0.0,
        )

    def test_scarcity_cost_can_preserve_a_soft_reserve(self) -> None:
        tz = ZoneInfo("Europe/Amsterdam")
        now = datetime(2026, 9, 12, 10, 0, tzinfo=tz)
        slots = [
            RollingInputSlot(
                now,
                now + timedelta(hours=1),
                0.05,
                0.0,
                "official",
                100.0,
                0.0,
            ),
        ]
        battery_state = BatteryState(20.0, 1000.0, 100, 100, 0, 100)

        without_reserve_cost = optimize_rolling_schedule(
            now=now,
            battery_state=battery_state,
            slots=slots,
            round_trip_efficiency=1.0,
            power_step_w=100,
            soc_step_wh=10.0,
            terminal_value_factor=0.0,
        )
        with_reserve_cost = optimize_rolling_schedule(
            now=now,
            battery_state=battery_state,
            slots=slots,
            round_trip_efficiency=1.0,
            power_step_w=100,
            soc_step_wh=10.0,
            terminal_value_factor=0.0,
            scarcity={"algorithm_enabled": True, "calculation_available": True, "bands": [
                {"from_soc_percent": 0, "to_soc_percent": 26, "additional_scarcity_value_eur_per_kwh": 0.10, "applied": True}
            ]},
        )

        self.assertEqual(without_reserve_cost.decisions[0].battery_power_w, -100)
        self.assertEqual(with_reserve_cost.decisions[0].battery_power_w, 0)
        self.assertTrue(with_reserve_cost.scarcity["algorithm_enabled"])

    def test_rolling_horizon_extends_to_midnight_after_minimum_duration(self) -> None:
        tz = ZoneInfo("Europe/Amsterdam")
        now = datetime(2026, 9, 12, 17, 55, tzinfo=tz)

        boundaries = build_rolling_boundaries(now, 24, extend_to_midnight=True)

        self.assertEqual(boundaries[0][0], now)
        self.assertEqual(boundaries[-1][1], datetime(2026, 9, 14, 0, 0, tzinfo=tz))
        self.assertGreater((boundaries[-1][1] - now).total_seconds(), 24 * 3600)

    def test_midnight_start_keeps_exact_24_hour_horizon(self) -> None:
        tz = ZoneInfo("Europe/Amsterdam")
        now = datetime(2026, 9, 12, 0, 0, tzinfo=tz)

        boundaries = build_rolling_boundaries(now, 24, extend_to_midnight=True)

        self.assertEqual(boundaries[-1][1], datetime(2026, 9, 13, 0, 0, tzinfo=tz))

    def test_global_plan_charges_before_profitable_export(self) -> None:
        tz = ZoneInfo("Europe/Amsterdam")
        now = datetime(2026, 9, 12, 10, 0, tzinfo=tz)
        slots = [
            RollingInputSlot(now, now + timedelta(hours=1), 0.05, 0.01, "official", 0.0, 0.0),
            RollingInputSlot(
                now + timedelta(hours=1),
                now + timedelta(hours=2),
                0.45,
                0.40,
                "official",
                0.0,
                0.0,
            ),
        ]
        plan = optimize_rolling_schedule(
            now=now,
            battery_state=BatteryState(15.0, 5760.0, 1200, 1800, 15, 91),
            slots=slots,
            round_trip_efficiency=0.85,
            power_step_w=100,
            soc_step_wh=50.0,
            terminal_value_factor=0.0,
        )
        self.assertGreater(plan.decisions[0].battery_power_w, 0)
        self.assertLess(plan.decisions[1].battery_power_w, 0)
        self.assertEqual(plan.decisions[0].schedule_value, plan.decisions[0].battery_power_w)

    def test_discharge_wear_cost_can_make_marginal_arbitrage_unprofitable(self) -> None:
        tz = ZoneInfo("Europe/Amsterdam")
        now = datetime(2026, 9, 12, 10, 0, tzinfo=tz)
        slots = [
            RollingInputSlot(now, now + timedelta(hours=1), 0.10, 0.10, "official", 0.0, 0.0),
            RollingInputSlot(
                now + timedelta(hours=1),
                now + timedelta(hours=2),
                0.1004,
                0.1004,
                "official",
                0.0,
                0.0,
            ),
        ]
        battery_state = BatteryState(0.0, 1000.0, 1000, 1000, 0, 100)

        without_wear = optimize_rolling_schedule(
            now=now,
            battery_state=battery_state,
            slots=slots,
            round_trip_efficiency=1.0,
            power_step_w=1000,
            soc_step_wh=1000.0,
            terminal_value_factor=0.0,
        )
        with_wear = optimize_rolling_schedule(
            now=now,
            battery_state=battery_state,
            slots=slots,
            round_trip_efficiency=1.0,
            power_step_w=1000,
            soc_step_wh=1000.0,
            terminal_value_factor=0.0,
            battery_wear_cost_eur_per_kwh_discharged=0.0005,
        )

        self.assertEqual([decision.battery_power_w for decision in without_wear.decisions], [1000, -1000])
        self.assertEqual([decision.battery_power_w for decision in with_wear.decisions], [0, 0])
        self.assertEqual(with_wear.expected_energy_cost_eur, 0.0)
        self.assertEqual(with_wear.expected_battery_wear_cost_eur, 0.0)
        self.assertEqual(with_wear.battery_wear_cost_eur_per_kwh_discharged, 0.0005)

    def test_minimum_grid_margin_can_make_marginal_arbitrage_unprofitable(self) -> None:
        tz = ZoneInfo("Europe/Amsterdam")
        now = datetime(2026, 9, 12, 10, 0, tzinfo=tz)
        slots = [
            RollingInputSlot(now, now + timedelta(hours=1), 0.10, 0.10, "official", 0.0, 0.0),
            RollingInputSlot(
                now + timedelta(hours=1),
                now + timedelta(hours=2),
                0.115,
                0.115,
                "official",
                1000.0,
                0.0,
            ),
        ]
        battery_state = BatteryState(0.0, 1000.0, 1000, 1000, 0, 100)

        without_margin = optimize_rolling_schedule(
            now=now,
            battery_state=battery_state,
            slots=slots,
            round_trip_efficiency=1.0,
            power_step_w=1000,
            soc_step_wh=1000.0,
            terminal_value_factor=0.0,
        )
        with_margin = optimize_rolling_schedule(
            now=now,
            battery_state=battery_state,
            slots=slots,
            round_trip_efficiency=1.0,
            power_step_w=1000,
            soc_step_wh=1000.0,
            terminal_value_factor=0.0,
            minimum_grid_arbitrage_margin_eur_per_kwh_charged=0.02,
        )

        self.assertEqual(
            [decision.battery_power_w for decision in without_margin.decisions],
            [1000, -1000],
        )
        self.assertEqual(
            [decision.battery_power_w for decision in with_margin.decisions],
            [0, 0],
        )
        self.assertEqual(with_margin.expected_grid_arbitrage_margin_cost_eur, 0.0)
        self.assertEqual(
            with_margin.minimum_grid_arbitrage_margin_eur_per_kwh_charged,
            0.02,
        )

    def test_netzero_minus_price_score_is_linear_above_the_median(self) -> None:
        score = _linear_netzero_minus_price_score(0.35, [0.25, 0.25, 0.35, 0.45])

        self.assertAlmostEqual(score, 1.0 / 3.0)

    def test_netzero_minus_price_score_is_zero_at_or_below_the_median(self) -> None:
        self.assertEqual(_linear_netzero_minus_price_score(0.25, [0.20, 0.25, 0.30]), 0.0)
        self.assertEqual(_linear_netzero_minus_price_score(0.25, [0.25, 0.25]), 0.0)
        self.assertEqual(_linear_netzero_minus_price_score(-0.05, [-0.10, -0.05, -0.01]), 0.0)

    def test_netzero_minus_repeated_highest_price_gets_full_score(self) -> None:
        self.assertEqual(_linear_netzero_minus_price_score(0.45, [0.45, 0.45, 0.20]), 1.0)

    def test_netzero_minus_highest_price_gets_full_feasible_range(self) -> None:
        limit = _adaptive_netzero_minus_limit_w(
            modeled_discharge_w=200,
            current_import_price=0.45,
            remaining_import_prices=[0.45, 0.25, 0.20],
            start_energy_wh=4000.0,
            min_energy_wh=1000.0,
            discharge_efficiency=0.9,
            duration_hours=1.0,
            max_discharge_power_w=1800,
            power_step_w=100,
        )

        self.assertEqual(limit, 1800)

    def test_netzero_minus_limit_interpolates_linearly(self) -> None:
        limit = _adaptive_netzero_minus_limit_w(
            modeled_discharge_w=200,
            current_import_price=0.35,
            remaining_import_prices=[0.25, 0.25, 0.35, 0.45],
            start_energy_wh=4000.0,
            min_energy_wh=1000.0,
            discharge_efficiency=0.9,
            duration_hours=1.0,
            max_discharge_power_w=1800,
            power_step_w=100,
        )

        self.assertEqual(limit, 700)

    def test_netzero_minus_headroom_respects_available_energy(self) -> None:
        limit = _adaptive_netzero_minus_limit_w(
            modeled_discharge_w=200,
            current_import_price=0.45,
            remaining_import_prices=[0.45, 0.25, 0.20],
            start_energy_wh=1500.0,
            min_energy_wh=1000.0,
            discharge_efficiency=0.9,
            duration_hours=1.0,
            max_discharge_power_w=1800,
            power_step_w=100,
        )

        self.assertEqual(limit, 400)

    def test_selected_household_discharge_emits_price_adaptive_netzero_minus(self) -> None:
        tz = ZoneInfo("Europe/Amsterdam")
        now = datetime(2026, 9, 12, 10, 0, tzinfo=tz)
        slots = [
            RollingInputSlot(now, now + timedelta(hours=1), 0.45, 0.0, "official", 200.0, 0.0),
            RollingInputSlot(
                now + timedelta(hours=1),
                now + timedelta(hours=2),
                0.20,
                0.0,
                "official",
                0.0,
                0.0,
            ),
        ]
        plan = optimize_rolling_schedule(
            now=now,
            battery_state=BatteryState(50.0, 5760.0, 1200, 1800, 15, 91),
            slots=slots,
            round_trip_efficiency=0.85,
            power_step_w=100,
            soc_step_wh=50.0,
            terminal_value_factor=1.0,
        )

        decision = plan.decisions[0]
        self.assertEqual(decision.battery_power_w, -200)
        self.assertEqual(decision.schedule_value, "netzero-")
        self.assertEqual(decision.min_power, -1800)
        self.assertEqual(decision.max_power, 0)
        self.assertEqual(decision.min_power % 100, 0)
        self.assertEqual(
            decision.reason,
            "offset actual household import with price-based adaptive headroom",
        )

    def test_bidirectional_headroom_starts_at_half_price_score(self) -> None:
        common = {
            "remaining_import_prices": [0.20, 0.30, 0.40],
            "start_energy_wh": 4000.0,
            "min_energy_wh": 1000.0,
            "discharge_efficiency": 0.9,
            "duration_hours": 1.0,
            "max_discharge_power_w": 1800,
            "power_step_w": 100,
        }

        below_threshold = _adaptive_netzero_bidirectional_discharge_limit_w(
            current_import_price=0.34,
            **common,
        )
        at_threshold = _adaptive_netzero_bidirectional_discharge_limit_w(
            current_import_price=0.35,
            **common,
        )

        self.assertEqual(below_threshold, 0)
        self.assertEqual(at_threshold, 900)

    def test_zero_minimum_netzero_plus_uses_full_configured_charge_range(self) -> None:
        schedule_value, min_power, max_power = _normalize_netzero_plus_charge_limit(
            schedule_value="netzero+",
            min_power=0,
            max_power=200,
            max_charge_power_w=1200,
            power_step_w=100,
        )

        self.assertEqual(schedule_value, "netzero+")
        self.assertEqual(min_power, 0)
        self.assertEqual(max_power, 1200)

    def test_netzero_plus_normalization_does_not_change_other_commands(self) -> None:
        command = _normalize_netzero_plus_charge_limit(
            schedule_value="netzero",
            min_power=-600,
            max_power=200,
            max_charge_power_w=1200,
            power_step_w=100,
        )

        self.assertEqual(command, ("netzero", -600, 200))

    def test_high_price_zero_minimum_netzero_plus_becomes_bidirectional(self) -> None:
        tz = ZoneInfo("Europe/Amsterdam")
        now = datetime(2026, 9, 12, 12, 0, tzinfo=tz)
        slots = [
            RollingInputSlot(now, now + timedelta(hours=1), 0.45, -0.10, "official", 100.0, 1300.0),
            RollingInputSlot(
                now + timedelta(hours=1),
                now + timedelta(hours=2),
                0.20,
                0.0,
                "official",
                0.0,
                0.0,
            ),
        ]
        plan = optimize_rolling_schedule(
            now=now,
            battery_state=BatteryState(70.0, 5760.0, 1200, 1800, 15, 91),
            slots=slots,
            round_trip_efficiency=0.85,
            power_step_w=100,
            soc_step_wh=50.0,
            terminal_value_factor=1.0,
        )

        decision = plan.decisions[0]
        self.assertGreaterEqual(decision.battery_power_w, 0)
        self.assertEqual(decision.schedule_value, "netzero")
        self.assertEqual(decision.min_power, -1800)
        self.assertEqual(decision.max_power, 1200)
        self.assertEqual(
            decision.reason,
            "absorb actual solar surplus and offset high-value household import",
        )

    def test_lower_price_zero_minimum_netzero_plus_remains_charge_only(self) -> None:
        tz = ZoneInfo("Europe/Amsterdam")
        now = datetime(2026, 9, 12, 12, 0, tzinfo=tz)
        slots = [
            RollingInputSlot(now, now + timedelta(hours=1), 0.30, -0.10, "official", 100.0, 1300.0),
            RollingInputSlot(
                now + timedelta(hours=1),
                now + timedelta(hours=2),
                0.60,
                0.0,
                "official",
                0.0,
                0.0,
            ),
        ]
        plan = optimize_rolling_schedule(
            now=now,
            battery_state=BatteryState(70.0, 5760.0, 1200, 1800, 15, 91),
            slots=slots,
            round_trip_efficiency=0.85,
            power_step_w=100,
            soc_step_wh=50.0,
            terminal_value_factor=1.0,
        )

        decision = plan.decisions[0]
        self.assertEqual(decision.schedule_value, "netzero+")
        self.assertEqual(decision.min_power, 0)
        self.assertEqual(decision.max_power, 1200)

    def test_expected_solar_charge_uses_bounded_netzero_plus(self) -> None:
        tz = ZoneInfo("Europe/Amsterdam")
        now = datetime(2026, 9, 12, 12, 0, tzinfo=tz)
        slot = RollingInputSlot(
            now,
            now + timedelta(hours=1),
            0.30,
            -0.10,
            "official",
            100.0,
            1300.0,
        )
        plan = optimize_rolling_schedule(
            now=now,
            battery_state=BatteryState(70.0, 5760.0, 1200, 1800, 15, 91),
            slots=[slot],
            round_trip_efficiency=0.85,
            power_step_w=100,
            soc_step_wh=50.0,
            terminal_value_factor=1.0,
        )

        decision = plan.decisions[0]
        self.assertGreater(decision.battery_power_w, 0)
        self.assertEqual(decision.schedule_value, "netzero+")
        self.assertEqual(decision.min_power, 0)
        self.assertEqual(decision.max_power, 1200)

    def test_daylight_idle_uses_opportunistic_netzero_plus(self) -> None:
        tz = ZoneInfo("Europe/Amsterdam")
        now = datetime(2026, 9, 13, 13, 0, tzinfo=tz)
        slot = RollingInputSlot(
            now,
            now + timedelta(hours=1),
            0.35,
            0.10,
            "official",
            220.0,
            110.0,
        )

        plan = optimize_rolling_schedule(
            now=now,
            battery_state=BatteryState(15.0, 5760.0, 1200, 1800, 15, 91),
            slots=[slot],
            round_trip_efficiency=0.85,
            power_step_w=100,
            soc_step_wh=50.0,
            terminal_value_factor=1.0,
        )

        decision = plan.decisions[0]
        self.assertEqual(decision.battery_power_w, 0)
        self.assertEqual(decision.schedule_value, "netzero+")
        self.assertEqual(decision.min_power, 0)
        self.assertEqual(decision.max_power, 1200)
        self.assertEqual(decision.reason, "opportunistically absorb actual solar surplus")

    def test_small_solar_surplus_below_power_step_is_modeled_by_netzero_plus(self) -> None:
        tz = ZoneInfo("Europe/Amsterdam")
        now = datetime(2026, 9, 13, 16, 0, tzinfo=tz)
        slot = RollingInputSlot(
            now,
            now + timedelta(hours=1),
            0.40,
            0.05,
            "official",
            220.0,
            260.0,
        )

        plan = optimize_rolling_schedule(
            now=now,
            battery_state=BatteryState(50.0, 5760.0, 1200, 1800, 15, 91),
            slots=[slot],
            round_trip_efficiency=0.85,
            power_step_w=100,
            soc_step_wh=50.0,
            terminal_value_factor=1.0,
        )

        decision = plan.decisions[0]
        self.assertEqual(decision.battery_power_w, 40)
        self.assertEqual(decision.schedule_value, "netzero+")
        self.assertEqual(decision.max_power, 1200)

    def test_expensive_export_keeps_daylight_idle_fixed_at_zero(self) -> None:
        tz = ZoneInfo("Europe/Amsterdam")
        now = datetime(2026, 9, 13, 13, 0, tzinfo=tz)
        slot = RollingInputSlot(
            now,
            now + timedelta(hours=1),
            0.20,
            0.30,
            "official",
            220.0,
            110.0,
        )

        plan = optimize_rolling_schedule(
            now=now,
            battery_state=BatteryState(15.0, 5760.0, 1200, 1800, 15, 91),
            slots=[slot],
            round_trip_efficiency=0.85,
            power_step_w=100,
            soc_step_wh=50.0,
            terminal_value_factor=1.0,
        )

        decision = plan.decisions[0]
        self.assertEqual(decision.battery_power_w, 0)
        self.assertEqual(decision.schedule_value, 0)

    def test_unknown_tomorrow_prices_repeat_today_by_hour(self) -> None:
        with TemporaryDirectory() as temp_dir:
            settings = build_test_settings(Path(temp_dir))
            tz = ZoneInfo(settings.timezone)
            now = datetime(2026, 9, 12, 23, 30, tzinfo=tz)
            imports = [0.10 + hour / 100.0 for hour in range(24)]
            exports = [0.01 + hour / 100.0 for hour in range(24)]
            prices = PricePayload(
                today_date="20260912",
                tomorrow_date=None,
                import_today=imports,
                import_tomorrow=[None] * 24,
                export_today=exports,
                export_tomorrow=[None] * 24,
            )
            slots = build_shadow_slots(
                now=now,
                settings=settings,
                prices=prices,
                shortwave_payload={"hourly": {"time": [], "shortwave_radiation": []}},
                horizon_hours=2,
                extend_to_midnight=False,
            )
            tomorrow_midnight = next(slot for slot in slots if slot.start.hour == 0)
            self.assertEqual(tomorrow_midnight.price_source, "repeat_today")
            self.assertAlmostEqual(tomorrow_midnight.import_price_eur_per_kwh, imports[0])

    def test_shadow_slots_use_selected_household_profile(self) -> None:
        with TemporaryDirectory() as temp_dir:
            settings = build_test_settings(Path(temp_dir))
            timezone = ZoneInfo(settings.timezone)
            now = datetime(2026, 9, 12, 10, 0, tzinfo=timezone)
            prices = PricePayload(
                today_date="20260912",
                tomorrow_date=None,
                import_today=[0.20] * 24,
                import_tomorrow=[None] * 24,
                export_today=[0.05] * 24,
                export_tomorrow=[None] * 24,
            )
            selected_usage = [float(100 + hour) for hour in range(24)]

            slots = build_shadow_slots(
                now=now,
                settings=settings,
                prices=prices,
                shortwave_payload={"hourly": {"time": [], "shortwave_radiation": []}},
                horizon_hours=1,
                extend_to_midnight=False,
                household_usage_w_by_hour=selected_usage,
            )

            self.assertEqual(len(slots), 1)
            self.assertEqual(slots[0].load_w, 110.0)

    def test_shadow_run_logs_selected_household_profile_and_values(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            settings = build_test_settings(root)
            settings.household_usage_profile_path.parent.mkdir(parents=True, exist_ok=True)
            settings.household_usage_profile_path.write_text(
                json.dumps({
                    "schema_version": 1,
                    "timezone": settings.timezone,
                    "generated_at": "2026-09-12T02:00:00+02:00",
                    "source_end_date": "2026-09-11",
                    "method": "p60",
                    "hours": {
                        f"{hour:02d}": {"value_w": 100 + hour}
                        for hour in range(24)
                    },
                }),
                encoding="utf-8",
            )
            now = datetime(2026, 9, 12, 10, 0, tzinfo=ZoneInfo(settings.timezone))
            for offset in range(1, 8):
                day = now.date() - timedelta(days=offset)
                price_path = root / "main" / "data" / "price" / day.strftime("%Y%m") / f"price{day:%Y%m%d}.json"
                price_path.parent.mkdir(parents=True, exist_ok=True)
                price_path.write_text(
                    json.dumps({f"{hour:02d}": 0.20 for hour in range(24)}),
                    encoding="utf-8",
                )
            prices = PricePayload(
                today_date="20260912",
                tomorrow_date=None,
                import_today=[0.20] * 24,
                import_tomorrow=[None] * 24,
                export_today=[0.05] * 24,
                export_tomorrow=[None] * 24,
            )
            readings = RuntimeReadings(
                battery_state=BatteryState(50.0, 5760.0, 1200, 1600, 15, 96),
                observed_at_timestamp=None,
                p1_timestamp=None,
                zendure_timestamp=None,
                grid_power_w=None,
                battery_power_w=None,
                solar_power_w=None,
                household_power_w=None,
                net_household_power_w=None,
            )
            output_path = root / "optimizer.log"
            latest_path = root / "latest.json"

            with patch.dict(
                "os.environ",
                {
                    "PLANNER_HORIZON_HOURS": "1",
                    "PLANNER_EXTEND_HORIZON_TO_MIDNIGHT": "false",
                },
            ), patch("planner.shadow.fetch_price_payload", return_value=prices), patch(
                "planner.shadow.fetch_runtime_readings", return_value=readings
            ), patch(
                "planner.shadow.fetch_shortwave_payload",
                return_value={"hourly": {"time": [], "shortwave_radiation": []}},
            ), patch("planner.shadow.update_runtime_log"):
                payload = run_shadow_once(
                    settings,
                    now=now,
                    output_path=output_path,
                    latest_path=latest_path,
                    runtime_output_path=root / "runtime.log",
                )

            self.assertEqual(payload["inputs"]["household_forecast_source"], "historical_p60")
            self.assertEqual(
                payload["inputs"]["household_forecast_w_by_hour"],
                [float(100 + hour) for hour in range(24)],
            )
            logged = json.loads(output_path.read_text(encoding="utf-8").strip())
            published = json.loads(latest_path.read_text(encoding="utf-8"))
            self.assertEqual(logged["inputs"], payload["inputs"])
            self.assertEqual(published["inputs"], payload["inputs"])
            self.assertEqual(
                published["plan"]["scarcity"]["refill_activation"]["source"],
                "forecast_refill_capability",
            )
            self.assertAlmostEqual(
                published["plan"]["scarcity"]["refill_activation"]["percent"],
                published["plan"]["scarcity"]["refill"]["expected_refill_percent"],
                places=6,
            )
            self.assertEqual(published["plan"]["scarcity"]["refill_activation"]["percent"], 0.0)
            self.assertEqual(
                published["plan"]["scarcity"]["refill"]["grid_refill_method"],
                "profit_qualified_future_value",
            )
            self.assertIn("scheduled_refill", published["plan"]["scarcity"])
            previous_scheduled = published["plan"]["scarcity"]["scheduled_refill"]
            previous_scheduled["maximum_scheduled_soc_percent"] = previous_scheduled["starting_soc_percent"]
            previous_scheduled["scheduled_gain_percent_points"] = 0.0
            previous_scheduled["scheduled_refill_percent"] = 0.0
            latest_path.write_text(json.dumps(published), encoding="utf-8")

            with patch.dict(
                "os.environ",
                {
                    "PLANNER_HORIZON_HOURS": "1",
                    "PLANNER_EXTEND_HORIZON_TO_MIDNIGHT": "false",
                },
            ), patch("planner.shadow.fetch_price_payload", return_value=prices), patch(
                "planner.shadow.fetch_runtime_readings", return_value=readings
            ), patch(
                "planner.shadow.fetch_shortwave_payload",
                return_value={"hourly": {"time": [], "shortwave_radiation": []}},
            ), patch("planner.shadow.update_runtime_log"):
                run_shadow_once(
                    settings,
                    now=now + timedelta(minutes=5),
                    output_path=output_path,
                    latest_path=latest_path,
                    runtime_output_path=root / "runtime.log",
                )

            second_published = json.loads(latest_path.read_text(encoding="utf-8"))
            self.assertEqual(
                second_published["plan"]["scarcity"]["refill_activation"]["source"],
                "forecast_refill_capability",
            )
            self.assertAlmostEqual(
                second_published["plan"]["scarcity"]["refill_activation"]["percent"],
                second_published["plan"]["scarcity"]["refill"]["expected_refill_percent"],
                places=6,
            )
            self.assertEqual(second_published["plan"]["scarcity"]["refill_activation"]["percent"], 0.0)

    def test_json_lines_log_appends_complete_records(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "shadow.log"
            append_json_line(path, {"sequence": 1})
            append_json_line(path, {"sequence": 2})
            records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(records, [{"sequence": 1}, {"sequence": 2}])

    def test_latest_schedule_is_replaced_atomically(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "latest.json"
            write_json_atomic(path, {"sequence": 1})
            write_json_atomic(path, {"sequence": 2})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"sequence": 2})
            self.assertEqual(list(path.parent.glob("*.tmp")), [])

    def test_solar_forecast_cache_timestamp_is_recorded_in_local_timezone(self) -> None:
        timezone = ZoneInfo("Europe/Amsterdam")

        updated_at = solar_forecast_updated_at({"cachedAt": 1789236000}, timezone)

        self.assertEqual(updated_at, "2026-09-12T20:00:00+02:00")

    def test_missing_solar_forecast_cache_timestamp_remains_unknown(self) -> None:
        self.assertIsNone(solar_forecast_updated_at({}, ZoneInfo("Europe/Amsterdam")))

    def test_retained_energy_valuation_uses_latest_24_official_prices(self) -> None:
        prices = PricePayload(
            today_date="20260912",
            tomorrow_date="20260913",
            import_today=[0.10] * 24,
            import_tomorrow=[0.30] * 24,
            export_today=[0.0] * 24,
            export_tomorrow=[0.0] * 24,
        )

        valuation = retained_energy_valuation(prices)

        self.assertEqual(valuation["retained_energy_valuation_price_eur_per_kwh"], 0.30)
        self.assertEqual(valuation["retained_energy_valuation_hour_count"], 24)
        self.assertEqual(valuation["retained_energy_valuation_dates"], ["20260913"])

    def test_retained_energy_valuation_requires_24_prices_and_never_goes_negative(self) -> None:
        incomplete = PricePayload("20260912", None, [0.20] * 23 + [None], [], [], [])
        negative = PricePayload("20260912", None, [-0.10] * 24, [], [], [])

        self.assertIsNone(retained_energy_valuation(incomplete)["retained_energy_valuation_price_eur_per_kwh"])
        self.assertEqual(retained_energy_valuation(negative)["retained_energy_valuation_price_eur_per_kwh"], 0.0)


if __name__ == "__main__":
    unittest.main()
