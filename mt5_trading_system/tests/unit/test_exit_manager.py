import unittest
from types import SimpleNamespace

from core.state import StateStore, MarketRegime
from traders.exit_manager import ExitManager, lock_level, progress_of, DEFAULT_EXIT
from tests.helpers import temp_db, make_state


class FakeMT5:
    def __init__(self):
        self.modified = []

    def calc_profit(self, action, symbol, volume, a, b):
        return (b - a if action == "BUY" else a - b) * 100000 * volume

    def get_symbol_info(self, s):
        return SimpleNamespace(digits=5, point=0.00001, trade_stops_level=0)

    def modify_sl_tp(self, ticket, sl, tp):
        self.modified.append((ticket, sl, tp))
        return SimpleNamespace(retcode=10009)


class FakeExec:
    def __init__(self):
        self.closed = []

    def close_position(self, ticket, reason):
        self.closed.append((ticket, reason))
        return True


class FakeHours:
    def __init__(self, flatten=False):
        self.flatten = flatten

    def should_flatten(self, now=None):
        return self.flatten


def pos(price_current, action="BUY", agent="ACTIVE", entry=1.1000, sl=1.0980, tp=1.1040, ticket=1):
    return {"ticket": ticket, "symbol": "EURUSD_", "action": action, "volume": 0.10, "price": entry,
            "price_current": price_current, "sl": sl, "tp": tp, "initial_sl": sl, "agent": agent, "pnl": 0.0}


class TestLockMaths(unittest.TestCase):
    cfg = dict(DEFAULT_EXIT)

    def test_not_armed_below_half_way(self):
        self.assertIsNone(lock_level(0.49, self.cfg))

    def test_floor_is_30_percent(self):
        self.assertAlmostEqual(lock_level(0.50, self.cfg), 0.30)
        self.assertAlmostEqual(lock_level(0.65, self.cfg), 0.30)

    def test_trails_40_percent_behind_peak(self):
        self.assertAlmostEqual(lock_level(0.90, self.cfg), 0.50)

    def test_progress_sign_for_sell(self):
        p = pos(1.0980, action="SELL", sl=1.1020, tp=1.0960)
        self.assertAlmostEqual(progress_of(p, 1.0980), 0.5)


class TestExitManager(unittest.TestCase):
    def setUp(self):
        self.state = StateStore(db_path=temp_db())
        self.mt5, self.exe = FakeMT5(), FakeExec()
        cfgs = {"ACTIVE": {"flatten_before_weekend": True, "exit": {"fast_cut": True, "regime_flip": "m5", "fast_cut_bars": 2}},
                "LAZY": {"exit": {"fast_cut": False}}}
        self.em = ExitManager(self.state, self.mt5, self.exe, cfgs, FakeHours())

    def run_prices(self, prices, **kw):
        for px in prices:
            self.state.open_positions = {1: pos(px, **kw)}
            self.em.manage()

    def test_profit_lock_closes_after_giving_back_to_30_percent(self):
        # entry 1.1000, TP 1.1040: 0.0028 = 70% of target, then back to 1.1012 = 30%
        self.run_prices([1.1010, 1.1028, 1.1020, 1.1012])
        self.assertEqual(len(self.exe.closed), 1)
        self.assertIn("PROFIT_LOCK", self.exe.closed[0][1])

    def test_no_close_while_still_above_lock(self):
        self.run_prices([1.1028, 1.1020])   # peak 70% -> lock 30%; now 50%
        self.assertEqual(self.exe.closed, [])

    def test_broker_sl_ratcheted_to_lock(self):
        self.run_prices([1.1028])           # peak 70% -> lock 30% -> SL 1.1012
        self.assertTrue(self.mt5.modified)
        self.assertAlmostEqual(self.mt5.modified[-1][1], 1.1012, places=5)

    def test_regime_flip_cuts_losing_active_trade(self):
        self.state.update_market_state("EURUSD_", make_state("EURUSD_", 1.0995, regime=MarketRegime.DOWNTREND))
        self.run_prices([1.0995])
        self.assertTrue(self.exe.closed and "REGIME_FLIP" in self.exe.closed[0][1])

    def test_h1_regime_flip_uses_h1_trend(self):
        self.em.cfg["ACTIVE"]["regime_flip"] = "h1"
        self.em.h1_trend = lambda s: "DOWN"
        self.state.update_market_state("EURUSD_", make_state("EURUSD_", 1.0995, regime=MarketRegime.SIDEWAYS))
        self.run_prices([1.0995])
        self.assertTrue(self.exe.closed and "REGIME_FLIP H1" in self.exe.closed[0][1])

    def test_regime_flip_off_keeps_trade(self):
        self.em.cfg["ACTIVE"]["regime_flip"] = "off"
        self.em.cfg["ACTIVE"]["fast_cut"] = False
        self.state.update_market_state("EURUSD_", make_state("EURUSD_", 1.0995, regime=MarketRegime.DOWNTREND))
        self.run_prices([1.0995])
        self.assertEqual(self.exe.closed, [])

    def test_lazy_has_no_fast_cut(self):
        self.state.update_market_state("EURUSD_", make_state("EURUSD_", 1.0995, regime=MarketRegime.DOWNTREND))
        self.run_prices([1.0995], agent="LAZY")
        self.assertEqual(self.exe.closed, [])

    def test_sustained_adverse_momentum_fast_cut(self):
        for i, bar in enumerate((100, 400, 700)):
            self.state.update_market_state("EURUSD_", make_state(
                "EURUSD_", 1.0988, regime=MarketRegime.SIDEWAYS, macd_hist=-0.0001,
                ohlc=[{"time": bar, "open": 1, "high": 1, "low": 1, "close": 1}]))
            self.run_prices([1.0988])       # 60% of the way to SL, momentum against
        self.assertTrue(self.exe.closed and "FAST_CUT" in self.exe.closed[0][1])

    def test_weekend_flatten_only_for_agents_that_ask(self):
        self.em.market_hours = FakeHours(flatten=True)
        self.state.open_positions = {1: pos(1.1005, agent="ACTIVE", ticket=1), 2: pos(1.1005, agent="LAZY", ticket=2)}
        self.em.manage()
        self.assertEqual(self.exe.closed, [(1, "WEEKEND_FLATTEN")])


if __name__ == "__main__":
    unittest.main()
