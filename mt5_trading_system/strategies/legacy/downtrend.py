from strategies.base_strategy import BaseStrategy

class DowntrendStrategy(BaseStrategy):
    def __init__(self):
        super().__init__("DowntrendStrategy")

    def analyze(self, market_state):
        # 1. Trend Validation
        if market_state.ema_50 >= market_state.ema_200:
            return None

        # 2. Check Pullback to EMA 20
        price = market_state.current_price
        ema20 = market_state.ema_20
        atr = market_state.atr
        
        in_pullback_zone = (price >= ema20 - 0.3 * atr) and (price <= ema20 + 1.0 * atr)
        if not in_pullback_zone:
            return None

        # 3. Bearish Candle Confirmation (Latest candle is red)
        if not market_state.ohlc or len(market_state.ohlc) < 1:
            return None
            
        latest_candle = market_state.ohlc[-1]
        is_bearish = latest_candle['close'] < latest_candle['open']
        if not is_bearish:
            return None

        # Return Sell intent with dynamic ATR exits
        return {
            "symbol": market_state.symbol,
            "action": "SELL",
            "volume": 0.1,
            "price": price,
            "sl": price + max(0.0001, 1.5 * atr),
            "tp": price - max(0.0002, 3.0 * atr),
            "spread": market_state.spread,
            "atr": atr
        }
