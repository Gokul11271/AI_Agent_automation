import unittest
from unittest.mock import MagicMock
from core.state import MarketState, MarketRegime
from strategies.patterns.adaptive_controller import AdaptivePatternController
from strategies.patterns.range_grid import RangeGridPattern
from strategies.patterns.trend_grid import TrendGridPattern
from strategies.patterns.volatility_defensive import VolatilityDefensivePattern

class TestAdaptiveBasketAndGrid(unittest.TestCase):
    def setUp(self):
        self.mock_mt5 = MagicMock()
        self.mock_mt5.mock_mode = True
        self.risk_config = {
            "max_basket_positions": 2,
            "max_adverse_basket_drawdown": 15.0,
            "max_basket_downside_risk_dollars": 60.0,
            "max_basket_risk_pct": 0.5,
            "basket_break_even_trigger_dollars": 8.0,
            "basket_break_even_lock_dollars": 1.0,
            "commission_per_lot_rt": 32.20
        }
        self.settings = {
            "adaptive_patterns": {
                "range": {"default_gap": 2.0, "profit_target": 12.0},
                "trend": {"default_gap": 3.0, "profit_target": 20.0},
                "volatility": {"wide_gap": 6.0, "profit_target": 25.0}
            }
        }
        self.controller = AdaptivePatternController(
            mt5_client=self.mock_mt5,
            event_bus=None,
            magic_number=123456,
            risk_config=self.risk_config,
            settings=self.settings
        )

    def test_range_grid_trend_filter_rejects_high_adx(self):
        pattern = RangeGridPattern(default_gap=2.0, profit_target=12.0)
        # ADX > 22 should be strictly rejected even if is_consolidating is True
        state = MarketState(
            symbol="XAUUSD_",
            regime=MarketRegime.SIDEWAYS,
            current_price=2000.0,
            spread=0.20,
            atr=2.0,
            adx=28.5, # Strong trend
            ema_20=2000.0,
            ema_50=2000.0,
            ema_200=2000.0,
            rsi=40.0,
            macd=0.0, macd_signal=0.0, macd_hist=0.0,
            bb_upper=2005.0, bb_middle=2000.0, bb_lower=1995.0,
            is_consolidating=True, # Attempting to override
            session="LONDON",
            current_volatility=0.001,
            timestamp=1000.0,
            ohlc=[]
        )
        intent = pattern.analyze(state)
        self.assertIsNone(intent, "Range grid must reject setups when ADX > 22 even if consolidating")

    def test_range_grid_live_position_spacing(self):
        pattern = RangeGridPattern(default_gap=2.0, profit_target=12.0)
        state = MarketState(
            symbol="XAUUSD_",
            regime=MarketRegime.SIDEWAYS,
            current_price=2000.0,
            spread=0.20,
            atr=2.0,
            adx=15.0, # Range conditions
            ema_20=2000.0, ema_50=2000.0, ema_200=2000.0,
            rsi=40.0, # Oversold
            macd=0.0, macd_signal=0.0, macd_hist=0.0,
            bb_upper=2005.0, bb_middle=2002.0, bb_lower=1995.0,
            is_consolidating=False,
            session="LONDON",
            current_volatility=0.001,
            timestamp=1000.0,
            ohlc=[]
        )
        # Position already open at 2000.5 (within 0.75 * gap = 1.5)
        existing = [{"price_open": 2000.5, "volume": 0.01}]
        intent = pattern.analyze(state, existing_positions=existing)
        self.assertIsNone(intent, "Should reject new entry when too close to existing open position")

    def test_controller_caps_max_basket_positions(self):
        self.mock_mt5.get_basket_details.return_value = {
            "count": 2, # Max reached
            "total_volume": 0.32,
            "gross_profit": 5.0,
            "swap": 0.0,
            "estimated_commission": 10.30,
            "net_profit": -5.30,
            "positions": [{"price_open": 2000.0}, {"price_open": 2004.0}]
        }
        state = MarketState(
            symbol="XAUUSD_",
            regime=MarketRegime.SIDEWAYS,
            current_price=2010.0,
            spread=0.20, atr=2.0, adx=15.0,
            ema_20=2010.0, ema_50=2010.0, ema_200=2010.0,
            rsi=40.0,
            macd=0.0, macd_signal=0.0, macd_hist=0.0,
            bb_upper=2015.0, bb_middle=2012.0, bb_lower=2005.0,
            is_consolidating=False, session="LONDON",
            current_volatility=0.001, timestamp=1000.0, ohlc=[]
        )
        intent = self.controller.analyze(state)
        self.assertIsNone(intent, "Controller must block new trade when max_basket_positions is reached")

    def test_controller_freezes_grid_when_basket_under_pressure(self):
        self.mock_mt5.get_basket_details.return_value = {
            "count": 1,
            "total_volume": 0.16,
            "gross_profit": -12.0,
            "swap": 0.0,
            "estimated_commission": 5.15,
            "net_profit": -17.15, # Beyond -$15 max adverse threshold
            "positions": [{"price_open": 2000.0}]
        }
        state = MarketState(
            symbol="XAUUSD_",
            regime=MarketRegime.SIDEWAYS,
            current_price=2010.0,
            spread=0.20, atr=2.0, adx=15.0,
            ema_20=2010.0, ema_50=2010.0, ema_200=2010.0,
            rsi=40.0,
            macd=0.0, macd_signal=0.0, macd_hist=0.0,
            bb_upper=2015.0, bb_middle=2012.0, bb_lower=2005.0,
            is_consolidating=False, session="LONDON",
            current_volatility=0.001, timestamp=1000.0, ohlc=[]
        )
        intent = self.controller.analyze(state)
        self.assertIsNone(intent, "Controller must freeze grid expansion when basket is under adverse pressure")

    def test_controller_break_even_lock_exit(self):
        self.mock_mt5.get_account_info.return_value = {"equity": 100000.0}
        self.mock_mt5.close_all_positions.return_value = [101]

        # Step 1: Net PnL reaches $10.00 (triggers break-even arming >= $8.00)
        self.mock_mt5.get_basket_details.return_value = {
            "count": 1, "total_volume": 0.16, "gross_profit": 15.15,
            "swap": 0.0, "estimated_commission": 5.15, "net_profit": 10.0,
            "positions": [{"price_open": 2000.0}]
        }
        self.controller._manage_unified_basket("XAUUSD_", profit_target=12.0)
        self.assertTrue(self.controller.basket_be_active.get("XAUUSD_"), "Break-even must be armed when peak >= $8")

        # Step 2: Price retraces, net profit drops to $0.80 (<= $1.00 locked)
        self.mock_mt5.get_basket_details.return_value = {
            "count": 1, "total_volume": 0.16, "gross_profit": 5.95,
            "swap": 0.0, "estimated_commission": 5.15, "net_profit": 0.80,
            "positions": [{"price_open": 2000.0}]
        }
        self.controller._manage_unified_basket("XAUUSD_", profit_target=12.0)
        self.mock_mt5.close_all_positions.assert_called_with(symbol="XAUUSD_", magic=123456)

    def test_mt5_client_net_profit_calculation(self):
        from utils.mt5_client import MT5Client
        client = MT5Client()
        client.mock_mode = False

        # Mock mt5.positions_get
        from collections import namedtuple
        MockPos = namedtuple('MockPos', ['symbol', 'magic', 'profit', 'swap', 'volume'])
        mock_positions = [
            MockPos(symbol="XAUUSD_", magic=123456, profit=10.0, swap=-0.50, volume=0.16),
            MockPos(symbol="XAUUSD_", magic=123456, profit=5.0, swap=0.0, volume=0.16)
        ]
        # Total volume = 0.32 lots
        # Total gross profit + swap = 15.0 - 0.50 = 14.50
        # Expected round-trip commission = 0.32 * 32.20 = 10.30
        # Net profit = 14.50 - 10.30 = 4.20
        with unittest.mock.patch('utils.mt5_client.MT5_AVAILABLE', True), \
             unittest.mock.patch('utils.mt5_client.mt5.positions_get', return_value=mock_positions):
            net = client.total_profit(symbol="XAUUSD_", magic=123456, include_commission=True, commission_per_lot_rt=32.20)
            self.assertEqual(net, 4.20)

            details = client.get_basket_details(symbol="XAUUSD_", magic=123456, commission_per_lot_rt=32.20)
            self.assertEqual(details["count"], 2)
            self.assertEqual(details["total_volume"], 0.32)
            self.assertEqual(details["gross_profit"], 15.0)
            self.assertEqual(details["swap"], -0.50)
            self.assertEqual(details["estimated_commission"], 10.30)
            self.assertEqual(details["net_profit"], 4.20)

if __name__ == '__main__':
    unittest.main()

