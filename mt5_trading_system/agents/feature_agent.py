import logging
import pandas as pd
import numpy as np
from agents.base_agent import BaseAgent
from core.event_bus import EventBus, Event, EventType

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
        if not self.is_running: return
        self.record_heartbeat()
        payload = event.payload
        symbol = payload['symbol']
        candles = payload['ohlc']
        
        if not candles or len(candles) < 5:
            logger.warning(f"Not enough candles ({len(candles) if candles else 0}) to calculate features for {symbol}.")
            return

        try:
            df = pd.DataFrame(candles)
            close = df['close']
            high = df['high']
            low = df['low']
            
            # Trend EMAs
            df['ema20'] = close.ewm(span=20, adjust=False).mean()
            df['ema50'] = close.ewm(span=50, adjust=False).mean()
            if len(df) >= 200:
                df['ema200'] = close.ewm(span=200, adjust=False).mean()
            else:
                df['ema200'] = close # Fallback
            
            # ATR (14)
            close_prev = close.shift(1)
            tr = pd.concat([
                high - low,
                (high - close_prev).abs(),
                (low - close_prev).abs()
            ], axis=1).max(axis=1)
            atr_window = min(14, len(df))
            df['atr'] = tr.rolling(window=atr_window).mean().bfill().fillna(0.0)
            df['candle_range'] = high - low
            
            # Spread Expansion
            current_spread = float(payload['spread'])
            if symbol not in self.spread_history:
                self.spread_history[symbol] = []
            self.spread_history[symbol].append(current_spread)
            if len(self.spread_history[symbol]) > 100:
                self.spread_history[symbol].pop(0)
                
            normal_spread = np.median(self.spread_history[symbol])
            spread_expansion = current_spread / normal_spread if normal_spread > 0 else 1.0
            
            # RSI (14)
            delta = close.diff()
            gain = delta.clip(lower=0)
            loss = -delta.clip(upper=0)
            rsi_window = min(14, len(df) - 1) if len(df) > 1 else 1
            avg_gain = gain.ewm(com=rsi_window-1, adjust=False).mean() if rsi_window > 0 else gain
            avg_loss = loss.ewm(com=rsi_window-1, adjust=False).mean() if rsi_window > 0 else loss
            rs = avg_gain / avg_loss.replace(0, 1e-9)
            df['rsi'] = 100 - (100 / (1 + rs))
            df['rsi'] = df['rsi'].fillna(50.0)
            
            # MACD (12, 26, 9)
            ema12 = close.ewm(span=12, adjust=False).mean()
            ema26 = close.ewm(span=26, adjust=False).mean()
            df['macd'] = ema12 - ema26
            df['macd_signal'] = df['macd'].ewm(span=9, adjust=False).mean()
            df['macd_hist'] = df['macd'] - df['macd_signal']
            
            # ADX (14)
            plus_dm = high.diff()
            minus_dm = low.diff()
            plus_dm = np.where((plus_dm > minus_dm) & (plus_dm > 0), plus_dm, 0.0)
            minus_dm = np.where((minus_dm > plus_dm) & (minus_dm > 0), minus_dm, 0.0)
            
            adx_window = min(14, len(df) - 1) if len(df) > 1 else 1
            tr_smooth = tr.ewm(com=adx_window-1, adjust=False).mean()
            plus_dm_smooth = pd.Series(plus_dm).ewm(com=adx_window-1, adjust=False).mean()
            minus_dm_smooth = pd.Series(minus_dm).ewm(com=adx_window-1, adjust=False).mean()
            
            plus_di = 100 * (plus_dm_smooth / tr_smooth.replace(0, 1e-9))
            minus_di = 100 * (minus_dm_smooth / tr_smooth.replace(0, 1e-9))
            
            dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, 1e-9)
            df['adx'] = dx.ewm(com=adx_window-1, adjust=False).mean().fillna(0.0)
            
            # Bollinger Bands (20, 2)
            bb_window = min(20, len(df))
            df['bb_middle'] = close.rolling(window=bb_window).mean()
            df['bb_std'] = close.rolling(window=bb_window).std().fillna(0.0)
            df['bb_upper'] = df['bb_middle'] + 2 * df['bb_std']
            df['bb_lower'] = df['bb_middle'] - 2 * df['bb_std']
            
            # BB Squeeze / Consolidation detection
            bb_width = (df['bb_upper'] - df['bb_lower']) / df['bb_middle'].replace(0, 1e-9)
            df['bb_width'] = bb_width
            mean_window = min(50, len(df))
            df['bb_width_mean'] = bb_width.rolling(window=mean_window).mean().bfill().fillna(0.0)
            df['is_consolidating'] = bb_width < df['bb_width_mean'] * 0.85
            
            last_row = df.iloc[-1]
            
            features_payload = {
                "type": "FEATURES",
                "symbol": symbol,
                "bid": float(payload['bid']),
                "ask": float(payload['ask']),
                "spread": current_spread,
                "last_price": float(payload['last_price']),
                "tick_time": float(payload['tick_time']),
                "session": payload['session'],
                "ema20": float(last_row['ema20']),
                "ema50": float(last_row['ema50']),
                "ema200": float(last_row['ema200']),
                "atr": float(last_row['atr']),
                "rsi": float(last_row['rsi']),
                "adx": float(last_row['adx']),
                "macd": float(last_row['macd']),
                "macd_signal": float(last_row['macd_signal']),
                "macd_hist": float(last_row['macd_hist']),
                "bb_upper": float(last_row['bb_upper']) if not pd.isna(last_row['bb_upper']) else float(payload['last_price']),
                "bb_middle": float(last_row['bb_middle']) if not pd.isna(last_row['bb_middle']) else float(payload['last_price']),
                "bb_lower": float(last_row['bb_lower']) if not pd.isna(last_row['bb_lower']) else float(payload['last_price']),
                "candle_range": float(last_row['candle_range']),
                "spread_expansion": float(spread_expansion),
                "is_consolidating": bool(last_row['is_consolidating']),
                "ohlc": candles
            }
            self.bus.publish(Event(EventType.FEATURES, features_payload))
            
        except Exception as e:
            logger.error(f"Error calculating features for {symbol}: {e}", exc_info=True)

