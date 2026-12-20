import datetime as dt
import os
import tempfile
import time
import unittest

from agents.risk_agent import RiskAgent
from core.control import TradingControl, RUNNING, PAUSED, STOPPED
from core.event_bus import EventBus, Event, EventType
from core.market_hours import MarketHours
from core.state import StateStore
from tests.helpers import temp_db

UTC = dt.timezone.utc


class TestMarketHours(unittest.TestCase):
    def setUp(self):
        self.mh = MarketHours()

    def test_weekday_open(self):
        self.assertTrue(self.mh.entries_allowed(now=dt.datetime(2026, 12, 2, 12, 0, tzinfo=UTC)))   # Wed

    def test_friday_cutoff_and_flatten(self):
        fri_19 = dt.datetime(2026, 12, 4, 19, 59, tzinfo=UTC)
        fri_21 = dt.datetime(2026, 12, 4, 21, 0, tzinfo=UTC)
        self.assertTrue(self.mh.entries_allowed(now=fri_19))
        self.assertFalse(self.mh.entries_allowed(now=fri_21))
        self.assertTrue(self.mh.should_flatten(now=fri_21))

    def test_weekend_closed_and_monday_reopens(self):
        self.assertFalse(self.mh.entries_allowed(now=dt.datetime(2026, 12, 5, 12, 0, tzinfo=UTC)))  # Sat
        self.assertTrue(self.mh.is_weekend(now=dt.datetime(2026, 12, 6, 12, 0, tzinfo=UTC)))        # Sun
        self.assertFalse(self.mh.entries_allowed(now=dt.datetime(2026, 12, 7, 0, 0, tzinfo=UTC)))   # Mon 00:00
        self.assertTrue(self.mh.entries_allowed(now=dt.datetime(2026, 12, 7, 0, 10, tzinfo=UTC)))   # Mon 00:10

    def test_crypto_weekend_opt_in(self):
        mh = MarketHours({"trade_weekends": ["CRYPTO"]})
        sat = dt.datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
        self.assertTrue(mh.entries_allowed("BTCUSD_", now=sat))
        self.assertFalse(mh.entries_allowed("EURUSD_", now=sat))


class TestTradingControl(unittest.TestCase):
    def test_state_persists_across_restart(self):
        path = os.path.join(tempfile.mkdtemp(), "control.json")
        c = TradingControl(["ACTIVE", "LAZY"], path=path)
        c.set_state("LAZY", PAUSED)
        c2 = TradingControl(["ACTIVE", "LAZY"], path=path)
        self.assertEqual(c2.get_state("LAZY"), PAUSED)
        self.assertEqual(c2.get_state("ACTIVE"), RUNNING)

    def test_paused_agent_intents_are_rejected_by_risk(self):
        bus, state = EventBus(), StateStore(db_path=temp_db())
        control = TradingControl(["ACTIVE", "LAZY"], path=None)
        control.set_state("ACTIVE", STOPPED)
        ra = RiskAgent(bus, {}, state, control=control, db_path=state.db_path)
        ra.start()
        rejects, approvals = [], []
        bus.subscribe(EventType.ORDER_REJECTED, lambda e: rejects.append(e.payload["reason"]))
        bus.subscribe(EventType.ORDER_APPROVED, lambda e: approvals.append(e))
        ra.evaluate_intent(Event(EventType.TRADE_INTENT, {
            "agent": "ACTIVE", "symbol": "EURUSD_", "action": "BUY", "price": 1.1, "sl": 1.09, "tp": 1.12,
            "price_time": time.time()}))
        self.assertEqual(approvals, [])
        self.assertIn("Agent ACTIVE is STOPPED", rejects[0])


class TestDailyRollover(unittest.TestCase):
    def test_new_utc_day_resets_lockout_and_counters(self):
        s = StateStore(db_path=temp_db())
        s.balance = 99000.0
        s.current_day = "2026-12-02"
        s.daily_pnl, s.daily_loss_lockout, s.trades_today = -3100.0, True, {"LAZY": 1}
        self.assertTrue(s.rollover_if_new_day(now=dt.datetime(2026, 12, 3, 0, 0, 5, tzinfo=UTC)))
        self.assertEqual((s.daily_pnl, s.daily_loss_lockout, s.trades_today), (0.0, False, {}))
        self.assertEqual(s.daily_start_balance, 99000.0)
        self.assertFalse(s.rollover_if_new_day(now=dt.datetime(2026, 12, 3, 9, 0, tzinfo=UTC)))

    def test_day_start_never_set_from_placeholder_balance(self):
        s = StateStore(db_path=temp_db())
        s.recover_state(mt5_client=None)
        self.assertEqual(s.daily_start_balance, 0.0)
        s.balance = 98765.0
        s.ensure_day_start()
        self.assertEqual(s.daily_start_balance, 98765.0)


if __name__ == "__main__":
    unittest.main()
