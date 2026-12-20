import unittest

from core.state import StateStore, MarketRegime
from strategies.patterns.adaptive_controller import AdaptivePatternController
from strategies.patterns.gaps import grid_gap
from strategies.patterns.range_grid import RangeGridPattern
from traders.active_trader import ActiveTrader
from tests.helpers import temp_db, make_state


class TestRangeGrid(unittest.TestCase):
    def test_rejects_high_adx_even_if_consolidating(self):
        st = make_state("XAUUSD_", 2000.0, adx=28.5, is_consolidating=True)
        self.assertIsNone(RangeGridPattern().analyze(st))

    def test_live_position_spacing(self):
        st = make_state("XAUUSD_", 2000.0, adx=15.0, rsi=40.0, bb_mid=2002.0)
        self.assertIsNone(RangeGridPattern().analyze(st, existing_positions=[{"price": 2000.5}]))

    def test_reward_to_risk_at_least_1_5(self):
        st = make_state("XAUUSD_", 2000.0, adx=15.0, rsi=40.0, bb_mid=2002.0)
        it = RangeGridPattern().analyze(st)
        self.assertIsNotNone(it)
        self.assertGreaterEqual(abs(it["tp"] - it["price"]) / abs(it["price"] - it["sl"]), 1.5)


class TestGaps(unittest.TestCase):
    def test_gap_respects_floor_and_cap(self):
        self.assertAlmostEqual(grid_gap("RANGE", "EURUSD_", 0.0001), 0.0012)
        self.assertAlmostEqual(grid_gap("RANGE", "XAUUSD_", 10.0), 3.5)
        self.assertLess(grid_gap("RANGE", "XAGUSD_", 0.2), 1.0)  # silver is not treated like gold


class TestController(unittest.TestCase):
    def setUp(self):
        self.state = StateStore(db_path=temp_db())
        self.ctrl = AdaptivePatternController(magic_number=123456, state_store=self.state, max_positions_per_symbol=2)
        self.st = make_state("XAUUSD_", 2010.0, adx=15.0, rsi=40.0, bb_mid=2012.0)

    def test_caps_positions_per_symbol(self):
        existing = [{"price": 2000.0, "pnl": 5.0}, {"price": 2004.0, "pnl": 3.0}]
        self.assertIsNone(self.ctrl.analyze(self.st, existing_positions=existing))

    def test_never_averages_down(self):
        self.assertIsNone(self.ctrl.analyze(self.st, existing_positions=[{"price": 2020.0, "pnl": -12.0}]))

    def test_pattern_follows_regime(self):
        self.ctrl.analyze(make_state("EURUSD_", 1.1, regime=MarketRegime.UPTREND, adx=30))
        self.assertEqual(self.ctrl.get_active_pattern_name("EURUSD_"), "TREND")
        self.ctrl.analyze(make_state("EURUSD_", 1.1, regime=MarketRegime.VOLATILE))
        self.assertEqual(self.ctrl.get_active_pattern_name("EURUSD_"), "VOLATILITY")


class TestActiveTrader(unittest.TestCase):
    def test_news_regime_frozen_and_intent_tagged(self):
        state = StateStore(db_path=temp_db())
        t = ActiveTrader({"magic": 123456, "risk_per_trade_pct": 0.25, "min_reward_to_risk": 1.5,
                          "no_trade_regimes": ["NEWS"]}, state)
        self.assertIsNone(t.analyze(make_state("XAUUSD_", 2010.0, regime=MarketRegime.NEWS, adx=15, rsi=40, bb_mid=2012)))
        it = t.analyze(make_state("XAUUSD_", 2010.0, adx=15.0, rsi=40.0, bb_mid=2012.0))
        self.assertIsNotNone(it)
        self.assertEqual((it["agent"], it["magic"], it["risk_pct"], it["min_rr"]), ("ACTIVE", 123456, 0.25, 1.5))


if __name__ == "__main__":
    unittest.main()
