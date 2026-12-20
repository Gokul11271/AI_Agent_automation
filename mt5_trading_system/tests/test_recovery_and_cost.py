import os
import sys
import unittest
import tempfile
import sqlite3

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.recovery_manager import RecoveryManager
from core.event_bus import EventBus, Event, EventType
from core.state import StateStore, MarketRegime, MarketState
from agents.risk_agent import RiskAgent


class TestRecoveryManager(unittest.TestCase):
    def setUp(self):
        self.temp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.temp_db.close()
        self.db_path = self.temp_db.name

    def tearDown(self):
        if os.path.exists(self.db_path):
            try:
                os.unlink(self.db_path)
            except Exception:
                pass

    def test_baseline_persistence(self):
        # 1. First initialization sets the baseline to 100,000.00
        rm1 = RecoveryManager(initial_balance=100_000.0, db_path=self.db_path)
        self.assertEqual(rm1.baseline, 100_000.0)

        # 2. Subsequent restart with a different initial_balance does NOT overwrite persisted baseline
        rm2 = RecoveryManager(initial_balance=99_983.65, db_path=self.db_path)
        self.assertEqual(rm2.baseline, 100_000.0)

    def test_recovery_target_calculation(self):
        rm = RecoveryManager(initial_balance=100_000.0, db_path=self.db_path)
        # Exact numbers from the user report:
        target = rm.recovery_target(99_983.65)
        self.assertAlmostEqual(target, 16.35, places=2)

        progress = rm.recovery_progress_pct(99_983.65)
        self.assertAlmostEqual(progress, 99.98365, places=4)

        # When balance is in profit, recovery target is 0
        self.assertEqual(rm.recovery_target(100_050.0), 0.0)
        self.assertEqual(rm.recovery_progress_pct(100_050.0), 100.0)

    def test_broker_commission_and_cost_estimation(self):
        # Round-trip commission is ~32.20/lot (~$5.15 on 0.16 lot, ~$10.63 on 0.33 lot)
        rm = RecoveryManager(initial_balance=100_000.0, db_path=self.db_path, commission_per_lot=32.20)
        
        # 0.16 lot cost
        cost_016 = rm.estimate_round_trip_cost(
            volume_lots=0.16,
            spread_price=0.0001,
            sl_distance_price=0.0010,
            tick_value_per_lot=1.0,
            tick_size=0.00001
        )
        # Commission is 0.16 * 32.20 = 5.152
        self.assertGreater(cost_016, 5.15)

        # 0.33 lot cost
        cost_033 = rm.estimate_round_trip_cost(
            volume_lots=0.33,
            spread_price=0.0001,
            sl_distance_price=0.0010,
            tick_value_per_lot=1.0,
            tick_size=0.00001
        )
        # Commission is 0.33 * 32.20 = 10.626
        self.assertGreater(cost_033, 10.62)

    def test_reject_when_cost_exceeds_gross_tp(self):
        rm = RecoveryManager(initial_balance=100_000.0, db_path=self.db_path, commission_per_lot=32.20)
        
        # Scenario matching user's Trade 3/4: 0.33 lots, TP profit was only $5.61, but comm was ~$10.62
        approved, reason, metrics = rm.approve_trade_cost(
            symbol="EURUSD.r",
            volume_lots=0.33,
            gross_profit_at_tp=5.61,
            gross_loss_at_sl=10.0,
            spread_price=0.0001,
            sl_distance_price=0.0010,
            tick_value_per_lot=1.0,
            tick_size=0.00001,
            win_probability=0.50
        )
        self.assertFalse(approved)
        self.assertIn("CostFilter REJECT", reason)
        self.assertIn("round-trip cost", reason)

    def test_approve_high_expectancy_trade(self):
        rm = RecoveryManager(initial_balance=100_000.0, db_path=self.db_path, commission_per_lot=32.20)
        
        # High expectancy: gross TP = $50.0, SL loss = $25.0, volume = 0.16 lot (cost ~$8.0)
        approved, reason, metrics = rm.approve_trade_cost(
            symbol="EURUSD.r",
            volume_lots=0.16,
            gross_profit_at_tp=50.0,
            gross_loss_at_sl=25.0,
            spread_price=0.0001,
            sl_distance_price=0.0015,
            tick_value_per_lot=1.0,
            tick_size=0.00001,
            win_probability=0.55
        )
        self.assertTrue(approved)
        self.assertIn("CostFilter OK", reason)
        self.assertGreater(metrics["net_rr"], 1.0)
        self.assertGreater(metrics["expected_net"], 0.0)


class TestRiskAgentCostFilter(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp.close()
        self.db_path = tmp.name
        self.event_bus = EventBus()
        self.state_store = StateStore(db_path=self.db_path)
        self.state_store.balance = 99_983.65
        self.state_store.daily_start_balance = 100_000.0

        self.risk_config = {
            "max_risk_per_trade_pct": 1.0,
            "max_daily_loss_pct": 3.0,
            "max_exposure_per_symbol_lots": 1.0,
            "max_order_volume": 0.50,
            "min_reward_to_risk_ratio": 1.2,
            "max_spread_points": 50,
            "max_consecutive_losses": 3,
            "max_portfolio_risk_pct": 5.0,
            "commission_per_lot_rt": 32.20,
            "min_rr_after_cost": 1.0,
            "assumed_win_probability": 0.50,
            "cooldown_minutes_after_loss": 5,
        }
        self.risk_agent = RiskAgent(self.event_bus, self.risk_config, self.state_store, db_path=self.db_path)
        self.risk_agent.start()

    def test_risk_agent_blocks_trade_eaten_by_costs(self):
        rejections = []
        approvals = []
        self.event_bus.subscribe(EventType.ORDER_REJECTED, lambda e: rejections.append(e.payload))
        self.event_bus.subscribe(EventType.ORDER_APPROVED, lambda e: approvals.append(e.payload))

        # Intent with valid RR (5 pips TP / 3 pips SL = 1.67 >= 1.20),
        # but 0.33 lots creates $10.63 commission + $9.90 spread cost = $20.53 round-trip cost.
        # Gross TP is only 5 pips * $10/lot * 0.33 = $16.50, so cost eats the entire TP profit!
        intent = {
            "symbol": "EURUSD.r",
            "action": "BUY",
            "volume": 0.33,
            "price": 1.10000,
            "sl": 1.09970,  # 3 pips SL (RR = 5/3 = 1.67 > 1.20)
            "tp": 1.10050,  # 5 pips TP
            "spread": 0.00030, # 3 pips spread
            "atr": 0.00080
        }
        self.risk_agent.evaluate_intent(Event(EventType.TRADE_INTENT, intent))

        self.assertEqual(len(approvals), 0)
        self.assertEqual(len(rejections), 1)
        self.assertIn("CostFilter REJECT", rejections[0]["reason"])

    def test_risk_agent_loss_cooldown_from_order_status(self):
        # Fire ORDER_STATUS with CLOSED status and negative pnl
        closed_event = Event(EventType.ORDER_STATUS, {
            "symbol": "XAGUSD_",
            "status": "CLOSED",
            "pnl": -80.00,
            "timestamp": 1000.0
        })
        self.risk_agent.handle_order_status(closed_event)

        self.assertEqual(self.risk_agent.symbol_consecutive_losses.get("XAGUSD_"), 1)
        self.assertEqual(self.risk_agent.last_loss_time.get("XAGUSD_"), 1000.0)

        # Immediate new intent at t = 1010 (within 15m cooldown) should be REJECTED
        rejections = []
        self.event_bus.subscribe(EventType.ORDER_REJECTED, lambda e: rejections.append(e.payload))
        
        intent = {
            "symbol": "XAGUSD_",
            "action": "BUY",
            "volume": 0.10,
            "price": 30.000,
            "sl": 29.500,
            "tp": 31.000,
            "spread": 0.02,
            "atr": 0.30,
            "price_time": 1010.0
        }
        self.risk_agent.evaluate_intent(Event(EventType.TRADE_INTENT, intent))
        self.assertTrue(any("Loss cooldown active" in r.get("reason", "") for r in rejections))

    def test_risk_agent_per_symbol_consecutive_losses(self):
        # 2 consecutive losses on XAGUSD_
        for _ in range(2):
            self.risk_agent.handle_order_status(Event(EventType.ORDER_STATUS, {
                "symbol": "XAGUSD_",
                "status": "CLOSED",
                "pnl": -50.00,
                "timestamp": 1000.0
            }))

        self.assertEqual(self.risk_agent.symbol_consecutive_losses.get("XAGUSD_"), 2)

        # Trade intent at t = 2000 (after cooldown expired) should still be rejected by per-symbol consecutive losses!
        rejections = []
        self.event_bus.subscribe(EventType.ORDER_REJECTED, lambda e: rejections.append(e.payload))
        
        intent = {
            "symbol": "XAGUSD_",
            "action": "BUY",
            "volume": 0.10,
            "price": 30.000,
            "sl": 29.500,
            "tp": 31.000,
            "spread": 0.02,
            "atr": 0.30,
            "price_time": 1400.0  # Single loss cooldown (300s) expired, but consecutive loss cooldown (1800s) active!
        }
        self.risk_agent.evaluate_intent(Event(EventType.TRADE_INTENT, intent))
        self.assertTrue(any("Per-symbol consecutive losses limit reached" in r.get("reason", "") for r in rejections))


if __name__ == "__main__":
    unittest.main()

