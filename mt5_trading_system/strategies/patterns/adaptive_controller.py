import logging
import time
from strategies.base_strategy import BaseStrategy
from strategies.patterns.range_grid import RangeGridPattern
from strategies.patterns.trend_grid import TrendGridPattern
from strategies.patterns.volatility_defensive import VolatilityDefensivePattern
from core.state import MarketRegime

logger = logging.getLogger("mt5_agent_system.patterns.adaptive_controller")

class AdaptivePatternController(BaseStrategy):
    """
    Master Adaptive Multi-Pattern Controller.
    Dynamically orchestrates:
      - Pattern 1: RANGE (Dual-Side Grid for ADX < 20 / Sideways)
      - Pattern 2: TREND (One-Way Grid for ADX > 25 / Strong Momentum)
      - Pattern 3: VOLATILITY (Wide-Gap Defensive Grid for ATR Spikes)

    Crucial Rules:
      1. Never Orphan Old Orders: Flushes un-triggered pendings when switching patterns.
      2. Unified Position Management: Tracks aggregate basket PnL (total_profit) and locks in profits.
    """
    def __init__(self, mt5_client=None, event_bus=None, magic_number=123456):
        super().__init__("AdaptivePatternController")
        self.mt5_client = mt5_client
        self.event_bus = event_bus
        self.magic_number = magic_number

        # Pattern Modules
        self.patterns = {
            "RANGE": RangeGridPattern(default_gap=2.0, profit_target=5.0),
            "TREND": TrendGridPattern(default_gap=3.0, profit_target=10.0),
            "VOLATILITY": VolatilityDefensivePattern(wide_gap=6.0, profit_target=15.0),
        }

        self.current_pattern = {} # symbol -> "RANGE" | "TREND" | "VOLATILITY"
        self.last_basket_close_time = {}

    def get_active_pattern_name(self, symbol: str) -> str:
        return self.current_pattern.get(symbol, "RANGE")

    def _determine_target_pattern(self, market_state) -> str:
        regime = market_state.regime

        if regime in (MarketRegime.VOLATILE, MarketRegime.NEWS):
            return "VOLATILITY"
        elif regime in (MarketRegime.UPTREND, MarketRegime.DOWNTREND):
            return "TREND"
        else:
            return "RANGE"

    def _on_pattern_transition(self, symbol: str, from_pattern: str | None, to_pattern: str):
        """
        Transition Guardrail:
        Cancels un-triggered pending orders from the old pattern to ensure no orphaned orders.
        """
        logger.info(f"[PATTERN SWITCH] [{symbol}] PATTERN TRANSITION: {from_pattern or 'INITIAL'} -> {to_pattern}")
        
        if self.mt5_client:
            try:
                cancelled = self.mt5_client.cancel_all_pending(symbol=symbol, magic=self.magic_number)
                if cancelled:
                    logger.info(f"[{symbol}] Cleaned up {len(cancelled)} orphaned pending orders upon transition to {to_pattern}.")
            except Exception as e:
                logger.error(f"[{symbol}] Error cancelling pending orders on transition: {e}")

    def _manage_unified_basket(self, symbol: str, profit_target: float, max_loss_target: float = 200.0):
        """
        Unified Position Management:
        Evaluates overall aggregate floating PnL (total_profit) across all open positions.
        - If aggregate profit >= target, closes all positions and secures profits.
        - If aggregate loss <= -max_loss_target, closes all positions to enforce hard basket downside stop.
        """
        if not self.mt5_client:
            return

        try:
            current_profit = self.mt5_client.total_profit(symbol=symbol, magic=self.magic_number)
            hit_target = current_profit >= profit_target
            hit_stop = current_profit <= -abs(max_loss_target)
            
            if hit_target or hit_stop:
                now = time.time()
                last_close = self.last_basket_close_time.get(symbol, 0)
                if now - last_close > 5.0: # 5 second debounce
                    reason_str = "PROFIT TARGET HIT" if hit_target else "HARD DOWNSIDE STOP HIT"
                    logger.info(f"[BASKET EXIT] [{symbol}] {reason_str}: ${current_profit:.2f} (Target: +${profit_target:.2f}, MaxLoss: -${abs(max_loss_target):.2f})! Closing positions...")
                    closed = self.mt5_client.close_all_positions(symbol=symbol, magic=self.magic_number)
                    self.last_basket_close_time[symbol] = now
                    logger.info(f"[{symbol}] Basket closed: {len(closed)} positions liquidated.")
        except Exception as e:
            logger.error(f"[{symbol}] Error in unified basket management: {e}")

    def analyze(self, market_state) -> dict | None:
        symbol = market_state.symbol
        target_pattern = self._determine_target_pattern(market_state)
        current = self.current_pattern.get(symbol)

        # Check for Pattern Switch
        if current != target_pattern:
            self._on_pattern_transition(symbol, current, target_pattern)
            self.current_pattern[symbol] = target_pattern

        active_module = self.patterns.get(target_pattern)
        if not active_module:
            return None

        # 1. Run Unified Position Management (Aggregate Profit Target / Break-Even Check)
        self._manage_unified_basket(symbol, active_module.profit_target)

        # 2. Route Execution to the active pattern module
        intent = active_module.analyze(market_state)
        if intent:
            intent["adaptive_pattern"] = target_pattern
            intent["symbol"] = symbol
            intent["price_time"] = market_state.timestamp

        return intent
