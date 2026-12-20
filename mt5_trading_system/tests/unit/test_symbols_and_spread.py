import time
import unittest

import yaml

from core.event_bus import EventBus, Event, EventType
from core.state import StateStore
from agents.risk_agent import RiskAgent
from utils.symbols import classify_symbol, base_symbol, usd_direction, pick
from tests.helpers import temp_db


class TestClassifySymbol(unittest.TestCase):
    def test_every_configured_symbol_is_classified(self):
        with open("config/settings.yaml", encoding="utf-8") as f:
            symbols = yaml.safe_load(f)["symbols"]
        for s in symbols:
            self.assertNotEqual(classify_symbol(s), "UNKNOWN", s)

    def test_usd_pairs_are_not_indices(self):
        # The old check `"US" in symbol` treated all of these as indices.
        for s in ("EURUSD_", "GBPUSD_", "AUDUSD_", "NZDUSD_", "USDCAD_", "USDCHF_"):
            self.assertEqual(classify_symbol(s), "FX", s)
        self.assertEqual(classify_symbol("USDJPY_"), "FX_JPY")
        self.assertEqual(classify_symbol("XAUUSD_"), "METAL")
        self.assertEqual(classify_symbol("BTCUSD_"), "CRYPTO")
        self.assertEqual(classify_symbol("NAS100"), "INDEX")
        self.assertEqual(classify_symbol("US30"), "INDEX")
        self.assertEqual(classify_symbol("XTI_"), "ENERGY")

    def test_broker_suffixes(self):
        for s in ("EURUSD_", "EURUSD.r", "EURUSDm", "EURUSD.pro", "EURUSD-ECN"):
            self.assertEqual(base_symbol(s), "EURUSD", s)

    def test_usd_direction(self):
        self.assertEqual(usd_direction("EURUSD_", "BUY"), -1)   # long EUR = short USD
        self.assertEqual(usd_direction("USDJPY_", "BUY"), 1)
        self.assertEqual(usd_direction("XAUUSD_", "SELL"), 1)
        self.assertEqual(usd_direction("EURGBP_", "BUY"), 0)

    def test_pick_falls_back_from_jpy_to_fx(self):
        self.assertEqual(pick("USDJPY_", {"FX": 20}), 20)


class TestSpreadLimitPerClass(unittest.TestCase):
    def setUp(self):
        self.bus = EventBus()
        self.state = StateStore(db_path=temp_db())
        self.state.balance = self.state.daily_start_balance = 100000.0
        cfg = {"spread_limits_points": {"FX": 20, "INDEX": 250}, "max_order_volume": 1.0,
               "max_exposure_per_symbol_lots": 5.0, "commission_per_lot_rt": 0.0, "min_rr_after_cost": 0.0,
               "assumed_win_probability": 0.6}
        self.ra = RiskAgent(self.bus, cfg, self.state, db_path=self.state.db_path)
        self.ra.start()
        self.rejects = []
        self.bus.subscribe(EventType.ORDER_REJECTED, lambda e: self.rejects.append(e.payload["reason"]))

    def test_eurusd_uses_fx_limit_not_index_limit(self):
        # 3 pip spread = 30 points: above the FX limit (20), far below the index limit (250)
        self.ra.evaluate_intent(Event(EventType.TRADE_INTENT, {
            "symbol": "EURUSD_", "action": "BUY", "price": 1.1000, "sl": 1.0980, "tp": 1.1040,
            "spread": 0.00030, "price_time": time.time(), "min_rr": 1.5, "risk_pct": 0.25}))
        self.assertTrue(any("Spread too wide" in r and "FX" in r for r in self.rejects), self.rejects)

    def test_index_spread_allowed_under_index_limit(self):
        approvals = []
        self.bus.subscribe(EventType.ORDER_APPROVED, lambda e: approvals.append(e.payload))
        self.ra.evaluate_intent(Event(EventType.TRADE_INTENT, {
            "symbol": "NAS100", "action": "BUY", "price": 18000.0, "sl": 17950.0, "tp": 18100.0,
            "spread": 2.0, "price_time": time.time(), "min_rr": 1.5, "risk_pct": 0.25}))
        self.assertFalse(any("Spread" in r for r in self.rejects), self.rejects)


if __name__ == "__main__":
    unittest.main()
