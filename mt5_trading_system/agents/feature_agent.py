import logging

import numpy as np
import pandas as pd

from agents.base_agent import BaseAgent
from core.event_bus import EventBus, Event, EventType
from utils.indicators import to_frame, add_indicators

logger = logging.getLogger("mt5_agent_system.feature_agent")


class FeatureAgent(BaseAgent):
    def __init__(self, event_bus: EventBus):
        super().__init__("FeatureAgent", event_bus)
        self.bus.subscribe(EventType.MARKET_DATA, self.calculate_features)
        self.spread_history = {}

    def start(self):
        self.is_running = True
        logger.info("FeatureAgent started.")

    def stop(self):
        self.is_running = False
        logger.info("FeatureAgent stopped.")

    def calculate_features(self, event: Event):
        if not self.is_running:
            return
        self.record_heartbeat()
        payload = event.payload
        symbol = payload["symbol"]
        candles = payload["ohlc"]
        if not candles or len(candles) < 5:
            logger.warning(f"Not enough candles ({len(candles) if candles else 0}) for {symbol}.")
            return
        try:
            df = add_indicators(to_frame(candles))

            spread = float(payload["spread"])
            hist = self.spread_history.setdefault(symbol, [])
            hist.append(spread)
            if len(hist) > 300:
                hist.pop(0)
            median_spread = float(np.median(hist))
            spread_expansion = spread / median_spread if median_spread > 0 else 1.0

            last = df.iloc[-1]
            price = float(payload["last_price"])

            def val(col, fallback):
                v = last[col]
                return float(v) if not pd.isna(v) else fallback

            self.bus.publish(Event(EventType.FEATURES, {
                "type": "FEATURES", "symbol": symbol,
                "bid": float(payload["bid"]), "ask": float(payload["ask"]), "spread": spread,
                "spread_median": median_spread, "spread_expansion": float(spread_expansion),
                "last_price": price, "tick_time": float(payload["tick_time"]), "session": payload["session"],
                "ema20": val("ema20", price), "ema50": val("ema50", price), "ema200": val("ema200", price),
                "atr": val("atr", 0.0), "rsi": val("rsi", 50.0), "adx": val("adx", 0.0),
                "macd": val("macd", 0.0), "macd_signal": val("macd_signal", 0.0), "macd_hist": val("macd_hist", 0.0),
                "bb_upper": val("bb_upper", price), "bb_middle": val("bb_middle", price), "bb_lower": val("bb_lower", price),
                "candle_range": val("candle_range", 0.0), "is_consolidating": bool(last["is_consolidating"]),
                "ohlc": candles,
            }))
        except Exception as e:
            logger.error(f"Error calculating features for {symbol}: {e}", exc_info=True)
