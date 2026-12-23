from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from planner.clients import fetch_price_payload
from planner.config import _load_price_conversion
from planner.tests.support import build_test_settings


class ExportPriceTests(unittest.TestCase):
    def test_selling_markup_only_reduces_exports_on_both_days(self):
        conversion = _load_price_conversion({
            "vatMultiplier": 1.2,
            "supplierMarkupEurPerKwh": 0.02,
            "energyTaxEurPerKwh": 0.08,
            "sellingMarkupEurPerKwh": 0.015,
        })
        payload = {"today": {"00": 0.24}, "tomorrow": {"00": 0.132}}
        with TemporaryDirectory() as directory, patch("planner.clients.fetch_json", return_value=payload):
            settings = replace(build_test_settings(Path(directory)), price_conversion=conversion)
            prices = fetch_price_payload(settings)
        self.assertEqual(prices.import_today[0], 0.24)
        self.assertEqual(prices.import_tomorrow[0], 0.132)
        self.assertAlmostEqual(prices.export_today[0], 0.085)
        self.assertAlmostEqual(prices.export_tomorrow[0], -0.005)
        self.assertIsNone(prices.export_today[1])
