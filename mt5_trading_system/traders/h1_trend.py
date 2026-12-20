"""H1 trend direction for exit decisions (slower and less noisy than the M5 regime)."""
from utils.indicators import to_frame, add_indicators


class H1Trend:
    """
    trend(symbol) -> "UP" | "DOWN" | None, from CLOSED H1 bars:
      UP   = EMA50 > EMA200 and close > EMA50
      DOWN = EMA50 < EMA200 and close < EMA50
    `provider(symbol)` returns H1 candles incl. the forming bar (LazyTrader.h1_provider is cached hourly).
    """

    def __init__(self, provider):
        self.provider = provider
        self._cache = {}   # symbol -> (last closed bar time, trend)

    def __call__(self, symbol):
        bars = self.provider(symbol)
        if not bars or len(bars) < 210:
            return None
        closed = bars[:-1]
        key = closed[-1]["time"]
        hit = self._cache.get(symbol)
        if hit and hit[0] == key:
            return hit[1]
        last = add_indicators(to_frame(closed[-260:])).iloc[-1]
        trend = None
        if last["ema50"] > last["ema200"] and last["close"] > last["ema50"]:
            trend = "UP"
        elif last["ema50"] < last["ema200"] and last["close"] < last["ema50"]:
            trend = "DOWN"
        self._cache[symbol] = (key, trend)
        return trend
