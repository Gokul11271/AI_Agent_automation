import logging
from strategies.base_strategy import BaseStrategy
from strategies.patterns.gaps import grid_gap
from utils.symbols import classify_symbol

logger = logging.getLogger("mt5_agent_system.patterns.range_grid")

class RangeGridPattern(BaseStrategy):
    """
    Pattern 1: Dual-Side Grid for Range / Low-Volatility regimes (ADX < 20).
    Derived from 'Dual Trigger Grid Strategy.py' and 'patten1.py' in python-Automation-Stock.
    Harvests profits from price oscillations inside a horizontal channel.
    """
    def __init__(self, name="RangeGridPattern", default_gap=2.0, profit_target=12.0):
        super().__init__(name)
        self.default_gap = default_gap
        self.profit_target = profit_target
        self.last_grid_time = {}

    def _get_symbol_gap(self, symbol: str, atr: float) -> float:
        return grid_gap("RANGE", symbol, atr)

    def analyze(self, market_state, existing_positions=None) -> dict | None:
        symbol = market_state.symbol
        price = market_state.current_price
        atr = market_state.atr if market_state.atr > 0 else 0.0010
        adx = market_state.adx

        # Priority 1: Strict Trend Filter
        # Enforce range condition: ADX must be <= 22 (strictly avoiding trending momentum).
        # Do NOT blindly allow is_consolidating to override ADX > 22 (flag/pause inside trend).
        if adx > 22.0:
            return None

        # Check EMA trend alignment - reject range trades if 50 & 200 EMA show clear slope separation
        ema20 = getattr(market_state, 'ema_20', price)
        ema50 = getattr(market_state, 'ema_50', price)
        ema200 = getattr(market_state, 'ema_200', price)
        if ema50 > 0 and ema200 > 0:
            ema_spread_pct = abs(ema50 - ema200) / price
            max_ema_spread = 0.0020 if classify_symbol(symbol) == "METAL" else 0.0015
            if ema_spread_pct > max_ema_spread and not getattr(market_state, 'is_consolidating', False):
                return None

        gap = self._get_symbol_gap(symbol, atr)

        # Priority 1 & Defect 3: Live Position Spacing Check (Never rely on stale in-memory grid_levels)
        if existing_positions:
            for pos in existing_positions:
                pos_price = float(pos.get('price_open') or pos.get('price') or 0.0)
                if pos_price > 0 and abs(price - pos_price) < 0.75 * gap:
                    return None # Too close to an active open position

        # Alternating side selection based on Bollinger Band position and RSI oscillator
        bb_middle = getattr(market_state, 'bb_middle', price)
        rsi = getattr(market_state, 'rsi', 50.0)

        # Anti-falling-knife & anti-rocket momentum protection
        is_falling_knife = (price < ema20 < ema50) and rsi > 32.0
        is_rising_rocket = (price > ema20 > ema50) and rsi < 68.0

        # Disciplined entry: BUY only in lower channel with oversold RSI; SELL only in upper channel with overbought RSI
        if price <= bb_middle and rsi < 48.0 and not is_falling_knife:
            action = "BUY"
            sl = price - max(0.0001, 1.5 * gap)
            tp = price + max(0.0002, 2.5 * gap) # 1.67:1 Reward-to-Risk ratio
        elif price >= bb_middle and rsi > 52.0 and not is_rising_rocket:
            action = "SELL"
            sl = price + max(0.0001, 1.5 * gap)
            tp = price - max(0.0002, 2.5 * gap) # 1.67:1 Reward-to-Risk ratio
        else:
            return None # Neutral zone or adverse directional momentum; wait

        logger.info(f"[{symbol}] RANGE GRID TRIGGER: {action} @ {price:.5f} (Gap: {gap:.4f}, ATR: {atr:.5f}, ADX: {adx:.1f}, RSI: {rsi:.1f})")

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
