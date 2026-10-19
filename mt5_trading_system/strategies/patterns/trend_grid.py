import logging
from strategies.base_strategy import BaseStrategy

logger = logging.getLogger("mt5_agent_system.patterns.trend_grid")

class TrendGridPattern(BaseStrategy):
    """
    Pattern 2: One-Way Momentum Grid for Trending markets (ADX > 25, EMA Slope Alignment).
    Derived from 'Big_Fish Net 3.py' and 'patten 2 start from patten 1 sell price.py'.
    Exclusively places orders aligned with directional momentum to avoid counter-trend drawdown.
    """
    def __init__(self, name="TrendGridPattern", default_gap=3.0, profit_target=10.0):
        super().__init__(name)
        self.default_gap = default_gap
        self.profit_target = profit_target
        self.grid_levels = {} # symbol -> list of prices

    def _get_symbol_gap(self, symbol: str, atr: float) -> float:
        if "XAU" in symbol or "GOLD" in symbol:
            return max(2.5, min(5.0, self.default_gap if self.default_gap else 3.0))
        elif "NAS" in symbol or "US100" in symbol:
            return max(15.0, 2.5 * atr if atr > 0 else 20.0)
        else: # FX pairs
            return max(0.0020, 1.8 * atr if atr > 0 else 0.0025)

    def analyze(self, market_state) -> dict | None:
        symbol = market_state.symbol
        price = market_state.current_price
        atr = market_state.atr if market_state.atr > 0 else 0.0010
        adx = market_state.adx
        ema50 = getattr(market_state, 'ema_50', price)
        ema200 = getattr(market_state, 'ema_200', price)
        ema20 = getattr(market_state, 'ema_20', price)

        # Enforce strong trend condition: ADX > 20
        if adx < 20:
            return None

        # Determine Trend Direction
        is_bull = (ema50 > ema200) or (price > ema20 and ema20 > ema50)
        is_bear = (ema50 < ema200) or (price < ema20 and ema20 < ema50)

        if not is_bull and not is_bear:
            return None

        gap = self._get_symbol_gap(symbol, atr)

        if symbol not in self.grid_levels:
            self.grid_levels[symbol] = []

        self.grid_levels[symbol] = [p for p in self.grid_levels[symbol] if abs(price - p) < 6.0 * gap]

        for existing_price in self.grid_levels[symbol]:
            if abs(price - existing_price) < 0.7 * gap:
                return None # Level already active

        action = "BUY" if is_bull else "SELL"

        # Directional entry with trailing spacing
        if action == "BUY":
            sl = price - max(0.0001, 2.0 * gap)
            tp = price + max(0.0002, 3.5 * gap)
        else:
            sl = price + max(0.0001, 2.0 * gap)
            tp = price - max(0.0002, 3.5 * gap)

        self.grid_levels[symbol].append(price)
        logger.info(f"[{symbol}] ONE-WAY TREND GRID: {action} @ {price:.5f} | Gap: {gap:.4f} | ADX: {adx:.1f}")

        return {
            "symbol": symbol,
            "action": action,
            "volume": 0.01,
            "price": price,
            "sl": sl,
            "tp": tp,
            "spread": market_state.spread,
            "atr": atr,
            "pattern": "TREND_GRID",
            "gap": gap,
            "direction": "BULL" if is_bull else "BEAR",
            "profit_target": self.profit_target
        }
