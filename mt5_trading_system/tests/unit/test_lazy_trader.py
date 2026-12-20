import datetime as dt
import unittest

import numpy as np

from core.state import StateStore, MarketRegime
from traders.lazy_trader import LazyTrader
from tests.helpers import temp_db, make_state

UTC = dt.timezone.utc
NOON_WED = dt.datetime(2026, 12, 2, 12, 0, tzinfo=UTC).timestamp()
CFG = {"magic": 124456, "risk_per_trade_pct": 0.5, "min_reward_to_risk": 2.0, "max_trades_per_day": 1,
       "window_start_utc": "10:00", "window_end_utc": "17:00", "sessions": ["LONDON", "LONDON_NY_OVERLAP"],
       "min_score": 60, "h1_adx_min": 25, "pullback_lookback_h1": 3, "max_spread_ratio": 1.2,
       "sl_atr_min": 1.0, "tp_r_multiple": 2.0, "no_trade_regimes": ["NEWS", "VOLATILE"]}


def h1_uptrend_with_pullback(n=260, step=0.0006, pull=3, pull_depth=0.0050, seed=3, sign=1):
    rng = np.random.default_rng(seed)
    out, p, t0 = [], 1.05, 1_700_000_000
    for i in range(n):
        drift = step if i < n - pull - 1 else -pull_depth / pull
        o, c = p, p + sign * drift + rng.normal(0, 0.0002)
        out.append({"time": t0 + i * 3600, "open": o, "close": c, "high": max(o, c) + 0.0003, "low": min(o, c) - 0.0003})
        p = c
    out.append({"time": t0 + n * 3600, "open": p, "close": p, "high": p, "low": p})  # forming bar
    return out


def m5_resume_up(end_price, bar_time, n=150):
    out, p = [], end_price + 0.0001 * n * 0.03
    t0 = bar_time - (n + 1) * 300
    for i in range(n - 2):
        o, c = p, p - 0.00003
        out.append({"time": t0 + i * 300, "open": o, "close": c, "high": o + 0.00005, "low": c - 0.00005})
        p = c
    o, c = p, p - 0.00002                                   # last dip bar (RSI below 50)
    out.append({"time": t0 + (n - 2) * 300, "open": o, "close": c, "high": o + 0.00003, "low": c - 0.00003})
    p = c
    o, c = p, p + 0.0012                                    # strong confirmation bar
    out.append({"time": t0 + (n - 1) * 300, "open": o, "close": c, "high": c + 0.00002, "low": o - 0.00002})
    out.append({"time": bar_time, "open": c, "close": c, "high": c, "low": c})   # forming bar
    return out


class TestLazyTrader(unittest.TestCase):
    def setUp(self):
        self.state = StateStore(db_path=temp_db())
        self.h1 = h1_uptrend_with_pullback()
        self.clock = [NOON_WED]
        self.lazy = LazyTrader(CFG, self.state, h1_provider=lambda s: self.h1, clock=lambda: self.clock[0])

    def market(self, symbol="EURUSD_", regime=MarketRegime.UPTREND, bar=None):
        bar = bar or int(self.clock[0] // 300) * 300
        price = self.h1[-2]["close"]
        m5 = m5_resume_up(price, bar)
        st = make_state(symbol, m5[-1]["close"], regime=regime, spread=0.00008, ohlc=m5, timestamp=self.clock[0])
        self.state.update_market_state(symbol, st)
        return st

    def test_takes_scored_setup_with_2r_target_and_stop_beyond_swing(self):
        st = self.market()
        intent = self.lazy.analyze(st)
        self.assertIsNotNone(intent, self.lazy.last_scan)
        self.assertEqual(intent["agent"], "LAZY")
        self.assertEqual(intent["magic"], 124456)
        self.assertEqual(intent["action"], "BUY")
        sl_d, tp_d = intent["price"] - intent["sl"], intent["tp"] - intent["price"]
        self.assertAlmostEqual(tp_d / sl_d, 2.0, places=6)
        swing_low = min(b["low"] for b in self.h1[-4:-1])
        self.assertLess(intent["sl"], swing_low)
        self.assertGreaterEqual(intent["score"], CFG["min_score"])

    def test_only_one_trade_per_day(self):
        self.state.trades_today["LAZY"] = 1
        self.assertIsNone(self.lazy.analyze(self.market()))
        self.assertIn("done for today", self.lazy.last_scan["status"])

    def test_sleeps_outside_window(self):
        self.clock[0] = dt.datetime(2026, 12, 2, 8, 0, tzinfo=UTC).timestamp()
        self.assertIsNone(self.lazy.analyze(self.market()))
        self.assertIn("outside window", self.lazy.last_scan["status"])

    def test_no_new_trade_while_holding_one(self):
        self.state.open_positions[7] = {"ticket": 7, "agent": "LAZY", "symbol": "EURUSD_", "pnl": 0.0}
        self.assertIsNone(self.lazy.analyze(self.market()))

    def test_frozen_regime_is_skipped(self):
        self.assertIsNone(self.lazy.analyze(self.market(regime=MarketRegime.VOLATILE)))

    def test_emits_once_per_bar(self):
        st = self.market()
        self.assertIsNotNone(self.lazy.analyze(st))
        self.assertIsNone(self.lazy.analyze(st))

    def test_no_trend_no_trade(self):
        flat = h1_uptrend_with_pullback(step=0.0, pull_depth=0.0)
        self.lazy.h1_provider = lambda s: flat
        res = self.lazy.evaluate(self.market().symbol)
        self.assertFalse(res["ok"])


if __name__ == "__main__":
    unittest.main()
