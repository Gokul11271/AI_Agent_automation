import os
import sys
import unittest
import time
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from core.event_bus import EventBus, Event, EventType
from core.state import StateStore, MarketRegime, MarketState
from agents.risk_agent import RiskAgent
from strategies.patterns.adaptive_controller import AdaptivePatternController
from strategies.patterns.range_grid import RangeGridPattern


def make_market_state(symbol="XAUUSD_", price=4050.0, ema_20=4048.0, ema_50=4052.0, ema_200=4055.0,
                      rsi=42.0, bb_mid=4050.0, bb_up=4055.0, bb_low=4045.0, regime=MarketRegime.SIDEWAYS):
    return MarketState(
        symbol=symbol,
        regime=regime,
        current_price=price,
        spread=0.20,
        atr=2.0,
        adx=18.0,
        ema_20=ema_20,
        ema_50=ema_50,
        ema_200=ema_200,
        rsi=rsi,
        macd=0.0,
        macd_signal=0.0,
        macd_hist=0.0,
        bb_upper=bb_up,
        bb_middle=bb_mid,
        bb_lower=bb_low,
        is_consolidating=False,
        session="LONDON",
        current_volatility=2.0,
        timestamp=time.time(),
        ohlc=[]
    )


class TestRiskAndPatternFixes(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.bus = EventBus()
        self.db_path = tempfile.NamedTemporaryFile(suffix=".db", delete=False).name
        self.state_store = StateStore(db_path=self.db_path)

    def test_range_grid_falling_knife_rejection(self):
        rg = RangeGridPattern(default_gap=2.0)
        # Price is falling through lower half: price (4045) < ema20 (4048) < ema50 (4052)
        ms = make_market_state(
            symbol="XAUUSD_",
            price=4045.0,
            ema_20=4048.0,
            ema_50=4052.0,
            ema_200=4055.0,
            rsi=42.0,
            bb_mid=4050.0
        )
        intent = rg.analyze(ms)
        # Should be rejected because price < ema20 < ema50 (falling knife)
        self.assertIsNone(intent, "RangeGridPattern must not buy into a falling knife")

    def test_adaptive_controller_loss_cooldown_on_order_status(self):
        mock_mt5 = MagicMock()
        mock_mt5.get_positions.return_value = []
        mock_mt5.get_basket_details.return_value = {"count": 0, "net_profit": 0.0, "gross_profit": 0.0, "total_volume": 0.0, "positions": []}
        
        risk_cfg = {"cooldown_minutes_after_loss": 15, "basket_break_even_trigger_dollars": 14.0, "basket_break_even_lock_dollars": 5.0}
        ctrl = AdaptivePatternController(mt5_client=mock_mt5, event_bus=self.bus, risk_config=risk_cfg)

        # Initially, cooldown is 0
        self.assertFalse(time.time() < ctrl.basket_cooldown_until.get("XAUUSD_", 0))

        # Position closed with a loss
        self.bus.publish(Event(EventType.ORDER_STATUS, {
            "symbol": "XAUUSD_",
            "status": "CLOSED",
            "pnl": -33.50,
            "timestamp": time.time()
        }))

        # Cooldown must be active for ~900s
        cooldown_until = ctrl.basket_cooldown_until.get("XAUUSD_", 0)
        self.assertGreater(cooldown_until, time.time() + 800)

        # MarketState analyze should return None during cooldown
        ms = make_market_state(symbol="XAUUSD_", price=4050.0, ema_20=4051.0, ema_50=4050.0, ema_200=4049.0, rsi=40.0)
        res = ctrl.analyze(ms)
        self.assertIsNone(res, "AdaptivePatternController must reject trading while basket_cooldown_until is active")

    def test_risk_agent_live_cooldown_with_broker_offset(self):
        # In live trading, price_time might be 25,000s in the future (broker server time),
        # but RiskAgent must use time.time() so cooldown is NOT bypassed!
        mock_mt5 = MagicMock()
        mock_mt5.mock_mode = False # LIVE BROKER SIMULATION
        
        risk_cfg = {
            "cooldown_minutes_after_loss": 15,
            "max_risk_per_trade_pct": 0.15,
            "max_order_volume": 0.10,
            "min_reward_to_risk_ratio": 1.2
        }
        ra = RiskAgent(event_bus=self.bus, risk_config=risk_cfg, state_store=self.state_store, mt5_client=mock_mt5,
                       db_path=self.db_path)
        ra.start()

        # Simulate position closed with loss at wall-clock now
        now = time.time()
        ra.handle_order_status(Event(EventType.ORDER_STATUS, {
            "symbol": "XAUUSD_",
            "status": "CLOSED",
            "pnl": -33.50,
            "timestamp": now
        }))

        rejections = []
        self.bus.subscribe(EventType.ORDER_REJECTED, lambda e: rejections.append(e.payload))

        # Intent arrives 5 seconds later, but with a broker timestamp that is 25,000s in the future
        intent = {
            "symbol": "XAUUSD_",
            "action": "BUY",
            "price": 4050.0,
            "sl": 4047.0,
            "tp": 4055.0,
            "spread": 0.20,
            "atr": 2.0,
            "price_time": now + 25200.0 # Broker server time offset!
        }
        ra.evaluate_intent(Event(EventType.TRADE_INTENT, intent))

        self.assertTrue(any("Loss cooldown active" in r.get("reason", "") for r in rejections),
                        "RiskAgent must NOT be bypassed by broker server timezone offset")


if __name__ == "__main__":
    unittest.main()
