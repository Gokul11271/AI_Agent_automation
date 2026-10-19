import logging
from strategies.base_strategy import BaseStrategy

logger = logging.getLogger("mt5_agent_system.patterns.volatility_defensive")

class VolatilityDefensivePattern(BaseStrategy):
    """
    Pattern 3: Defensive Safe Grid for High Volatility & News Spikes (ATR >= 1.5x average).
    Derived from 'volumn_inner-outer.py' and '2.0 volumn inner-outer.py' in python-Automation-Stock.
    Expands grid spacing and caps lot sizes to protect margin against sudden slippage and wicks.
    """
    def __init__(self, name="VolatilityDefensivePattern", wide_gap=6.0, profit_target=15.0):
        super().__init__(name)
        self.wide_gap = wide_gap
        self.profit_target = profit_target
        self.grid_levels = {}

    def _get_symbol_gap(self, symbol: str, atr: float) -> float:
        if "XAU" in symbol or "GOLD" in symbol:
            return max(5.0, min(12.0, self.wide_gap if self.wide_gap else 6.0))
        elif "NAS" in symbol or "US100" in symbol:
            return max(30.0, 3.5 * atr if atr > 0 else 40.0)
        else: # FX pairs
            return max(0.0035, 2.5 * atr if atr > 0 else 0.0040)

    def analyze(self, market_state) -> dict | None:
        symbol = market_state.symbol
        price = market_state.current_price
        atr = market_state.atr if market_state.atr > 0 else 0.0010
        spread = market_state.spread

        gap = self._get_symbol_gap(symbol, atr)

        if symbol not in self.grid_levels:
            self.grid_levels[symbol] = []

        self.grid_levels[symbol] = [p for p in self.grid_levels[symbol] if abs(price - p) < 8.0 * gap]

        for existing_price in self.grid_levels[symbol]:
            if abs(price - existing_price) < 0.85 * gap:
                return None # Strictly enforce wide spacing

        # Enter in mean-reversion mode towards middle Bollinger Band only when price is extended
        bb_upper = getattr(market_state, 'bb_upper', price + gap)
        bb_lower = getattr(market_state, 'bb_lower', price - gap)

        if price <= bb_lower:
            action = "BUY"
            sl = price - max(0.0001, 3.0 * gap)
            tp = price + max(0.0002, 2.0 * gap)
        elif price >= bb_upper:
            action = "SELL"
            sl = price + max(0.0001, 3.0 * gap)
            tp = price - max(0.0002, 2.0 * gap)
        else:
            return None # Wait for outer extreme touches in high-volatility

        self.grid_levels[symbol].append(price)
        logger.info(f"[{symbol}] [HIGH VOL] DEFENSIVE ENTRY: {action} @ {price:.5f} | Wide Gap: {gap:.4f} | ATR: {atr:.5f}")

        return {
            "symbol": symbol,
            "action": action,
            "volume": 0.01, # Strict safety micro-lot
            "price": price,
            "sl": sl,
            "tp": tp,
            "spread": spread,
            "atr": atr,
            "pattern": "VOLATILITY_DEFENSIVE",
            "gap": gap,
            "profit_target": self.profit_target
        }
