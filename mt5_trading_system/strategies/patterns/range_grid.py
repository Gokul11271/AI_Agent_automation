import logging
from strategies.base_strategy import BaseStrategy

logger = logging.getLogger("mt5_agent_system.patterns.range_grid")

class RangeGridPattern(BaseStrategy):
    """
    Pattern 1: Dual-Side Grid for Range / Low-Volatility regimes (ADX < 20).
    Derived from 'Dual Trigger Grid Strategy.py' and 'patten1.py' in python-Automation-Stock.
    Harvests profits from price oscillations inside a horizontal channel.
    """
    def __init__(self, name="RangeGridPattern", default_gap=1.5, profit_target=5.0):
        super().__init__(name)
        self.default_gap = default_gap
        self.profit_target = profit_target
        self.last_grid_time = {}
        self.grid_levels = {} # symbol -> list of placed price levels

    def _get_symbol_gap(self, symbol: str, atr: float) -> float:
        """Determines the appropriate grid spacing based on instrument and volatility."""
        if "XAU" in symbol or "GOLD" in symbol:
            return max(1.0, min(3.0, self.default_gap if self.default_gap else 1.5))
        elif "NAS" in symbol or "US100" in symbol:
            return max(5.0, 1.5 * atr if atr > 0 else 10.0)
        else: # FX pairs (EURUSD, GBPUSD)
            return max(0.0010, 1.0 * atr if atr > 0 else 0.0015)

    def analyze(self, market_state) -> dict | None:
        symbol = market_state.symbol
        price = market_state.current_price
        atr = market_state.atr if market_state.atr > 0 else 0.0010
        adx = market_state.adx

        # Enforce range condition: ADX < 25 (optimally < 20) or consolidating
        if adx > 25 and not getattr(market_state, 'is_consolidating', False):
            return None

        gap = self._get_symbol_gap(symbol, atr)

        # Level exists check: avoid clustering orders within 0.5 * gap of existing positions
        if symbol not in self.grid_levels:
            self.grid_levels[symbol] = []

        # Keep grid levels list reasonable
        self.grid_levels[symbol] = [p for p in self.grid_levels[symbol] if abs(price - p) < 5.0 * gap]

        for existing_price in self.grid_levels[symbol]:
            if abs(price - existing_price) < 0.6 * gap:
                return None # Too close to existing grid tier

        # Alternating side selection based on Bollinger Band position or oscillator
        bb_middle = getattr(market_state, 'bb_middle', price)
        rsi = getattr(market_state, 'rsi', 50.0)

        # If price is in lower half of range / oversold, initiate BUY; if upper half, initiate SELL
        if price <= bb_middle or rsi < 50.0:
            action = "BUY"
            sl = price - max(0.0001, 1.5 * gap)
            tp = price + max(0.0002, 2.25 * gap) # Minimum 1.5:1 R:R ratio
        else:
            action = "SELL"
            sl = price + max(0.0001, 1.5 * gap)
            tp = price - max(0.0002, 2.25 * gap) # Minimum 1.5:1 R:R ratio

        self.grid_levels[symbol].append(price)
        logger.info(f"[{symbol}] RANGE GRID TRIGGER: {action} @ {price:.5f} (Gap: {gap:.4f}, ATR: {atr:.5f}, ADX: {adx:.1f})")

        return {
            "symbol": symbol,
            "action": action,
            "volume": 0.01,
            "price": price,
            "sl": sl,
            "tp": tp,
            "spread": market_state.spread,
            "atr": atr,
            "pattern": "RANGE_GRID",
            "gap": gap,
            "profit_target": self.profit_target
        }
