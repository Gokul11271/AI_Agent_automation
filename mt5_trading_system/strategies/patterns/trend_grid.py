import logging
from strategies.base_strategy import BaseStrategy

logger = logging.getLogger("mt5_agent_system.patterns.trend_grid")

class TrendGridPattern(BaseStrategy):
    """
    Pattern 2: One-Way Momentum Grid for Trending markets (ADX > 25, EMA Slope Alignment).
    Derived from 'Big_Fish Net 3.py' and 'patten 2 start from patten 1 sell price.py'.
    Exclusively places orders aligned with directional momentum to avoid counter-trend drawdown.
    """
    def __init__(self, name="TrendGridPattern", default_gap=3.0, profit_target=20.0):
        super().__init__(name)
        self.default_gap = default_gap
        self.profit_target = profit_target

    def _get_symbol_gap(self, symbol: str, atr: float) -> float:
        if "XAU" in symbol or "GOLD" in symbol:
            return max(2.5, min(5.0, self.default_gap if self.default_gap else 3.0))
        elif "XAG" in symbol or "SILVER" in symbol:
            return max(0.25, min(0.80, 2.0 * atr if atr > 0 else 0.40))
        elif "BTC" in symbol:
            return max(250.0, 2.0 * atr if atr > 0 else 400.0)
        elif "XTI" in symbol or "OIL" in symbol:
            return max(0.80, 2.0 * atr if atr > 0 else 1.20)
        elif "JPY" in symbol:
            return max(0.20, 1.8 * atr if atr > 0 else 0.28)
        elif "NAS" in symbol or "US100" in symbol:
            return max(15.0, 2.5 * atr if atr > 0 else 20.0)
        else: # FX pairs
            return max(0.0020, 1.8 * atr if atr > 0 else 0.0025)

    def analyze(self, market_state, existing_positions=None) -> dict | None:
        symbol = market_state.symbol
        price = market_state.current_price
        atr = market_state.atr if market_state.atr > 0 else 0.0010
        adx = market_state.adx
        ema50 = getattr(market_state, 'ema_50', price)
        ema200 = getattr(market_state, 'ema_200', price)
        ema20 = getattr(market_state, 'ema_20', price)

        # Enforce strong trend condition: ADX > 22
        if adx < 22:
            return None

        # Determine Trend Direction
        is_bull = (ema50 > ema200) and (price > ema20)
        is_bear = (ema50 < ema200) and (price < ema20)

        if not is_bull and not is_bear:
            return None

        gap = self._get_symbol_gap(symbol, atr)

        # Priority 1 & Defect 3: Live Position Spacing Check
        if existing_positions:
            for pos in existing_positions:
                pos_price = float(pos.get('price_open') or pos.get('price') or 0.0)
                if pos_price > 0 and abs(price - pos_price) < 0.8 * gap:
                    return None # Level already active

        action = "BUY" if is_bull else "SELL"

        # Directional entry with trailing spacing (1.75:1 RR)
        if action == "BUY":
            sl = price - max(0.0001, 2.0 * gap)
            tp = price + max(0.0002, 3.5 * gap)
        else:
            sl = price + max(0.0001, 2.0 * gap)
            tp = price - max(0.0002, 3.5 * gap)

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
