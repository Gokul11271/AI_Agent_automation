from strategies.base_strategy import BaseStrategy

class SidewaysStrategy(BaseStrategy):
    def __init__(self):
        super().__init__("SidewaysStrategy")

    def analyze(self, market_state):
        # Enforce ADX trend filter (only trade sideways if ADX < 20)
        if market_state.adx >= 20:
            return None

        # Volatility compression & narrow spread checks
        if not getattr(market_state, 'is_consolidating', False):
            return None
            
        if market_state.spread >= 1.5 * market_state.atr:
            return None

        # BUY trigger: price at/below lower BB and RSI oversold (tighter confirmation)
        if market_state.current_price <= market_state.bb_lower and market_state.rsi < 25:
            return {
                "symbol": market_state.symbol,
                "action": "BUY",
                "volume": 0.1, # Will be resized dynamically by RiskAgent
                "price": market_state.current_price,
                "sl": market_state.current_price - max(0.0001, 1.5 * market_state.atr),
                "tp": market_state.current_price + max(0.0002, 3.0 * market_state.atr),
                "spread": market_state.spread,
                "atr": market_state.atr
            }
        
        # SELL trigger: price at/above upper BB and RSI overbought (tighter confirmation)
        elif market_state.current_price >= market_state.bb_upper and market_state.rsi > 75:
            return {
                "symbol": market_state.symbol,
                "action": "SELL",
                "volume": 0.1, # Will be resized dynamically by RiskAgent
                "price": market_state.current_price,
                "sl": market_state.current_price + max(0.0001, 1.5 * market_state.atr),
                "tp": market_state.current_price - max(0.0002, 3.0 * market_state.atr),
                "spread": market_state.spread,
                "atr": market_state.atr
            }
        return None
