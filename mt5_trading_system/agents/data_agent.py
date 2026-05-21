import time
import logging
import threading
import datetime
from agents.base_agent import BaseAgent
from core.event_bus import EventBus, Event, EventType

logger = logging.getLogger("mt5_agent_system.data_agent")

try:
    # pyrefly: ignore [missing-import]
    import MetaTrader5 as mt5
    TIMEFRAME_MAP = {
        "M1": mt5.TIMEFRAME_M1,
        "M5": mt5.TIMEFRAME_M5,
        "M15": mt5.TIMEFRAME_M15,
        "M30": mt5.TIMEFRAME_M30,
        "H1": mt5.TIMEFRAME_H1,
        "H4": mt5.TIMEFRAME_H4,
        "D1": mt5.TIMEFRAME_D1,
    }
except ImportError:
    TIMEFRAME_MAP = {
        "M1": 1,
        "M5": 5,
        "M15": 15,
        "M30": 30,
        "H1": 16385,
        "H4": 16388,
        "D1": 16408,
    }

def detect_session(timestamp: float) -> str:
    # Detect Forex market session based on UTC hour
    dt = datetime.datetime.fromtimestamp(timestamp, tz=datetime.timezone.utc)
    hour = dt.hour
    if 8 <= hour < 13:
        return "LONDON"
    elif 13 <= hour < 17:
        return "LONDON_NY_OVERLAP"
    elif 17 <= hour < 21:
        return "NEW_YORK"
    elif 21 <= hour or hour < 0:
        return "SYDNEY"
    elif 0 <= hour < 8:
        return "TOKYO"
    else:
        return "TOKYO"

class DataAgent(BaseAgent):
    def __init__(self, event_bus: EventBus, mt5_client, symbols: list, timeframe_str="M1", interval=1.0):
        super().__init__("DataAgent", event_bus)
        self.mt5 = mt5_client
        self.symbols = symbols
        self.timeframe_str = timeframe_str
        self.interval = interval
        self.thread = None

    def start(self):
        self.is_running = True
        logger.info("DataAgent starting background thread...")
        self.thread = threading.Thread(target=self._fetch_loop, daemon=True)
        self.thread.start()
        logger.info("DataAgent started.")
        
    def stop(self):
        self.is_running = False
        if self.thread:
            self.thread.join(timeout=2.0)
        logger.info("DataAgent stopped.")

    def _fetch_loop(self):
        timeframe = TIMEFRAME_MAP.get(self.timeframe_str, 1)
        while self.is_running:
            self.record_heartbeat()
            for symbol in self.symbols:
                try:
                    tick = self.mt5.get_tick(symbol)
                    rates = self.mt5.copy_rates(symbol, timeframe, 0, 500)
                    
                    if tick is not None and rates is not None and len(rates) > 0:
                        if hasattr(tick, 'bid'):
                            bid = float(tick.bid)
                            ask = float(tick.ask)
                            last_price = float(tick.last) if float(tick.last) != 0.0 else (bid + ask) / 2.0
                            tick_time = float(tick.time)
                        else:
                            bid = float(tick.get('bid', 0.0))
                            ask = float(tick.get('ask', 0.0))
                            last_price = float(tick.get('last', (bid + ask) / 2.0))
                            tick_time = float(tick.get('time', time.time()))
                        
                        spread = ask - bid
                        
                        candles = []
                        for rate in rates:
                            if isinstance(rate, dict):
                                candles.append({
                                    "time": int(rate.get('time')),
                                    "open": float(rate.get('open')),
                                    "high": float(rate.get('high')),
                                    "low": float(rate.get('low')),
                                    "close": float(rate.get('close')),
                                    "volume": float(rate.get('tick_volume', rate.get('volume', 0.0)))
                                })
                            else:
                                candles.append({
                                    "time": int(rate['time']),
                                    "open": float(rate['open']),
                                    "high": float(rate['high']),
                                    "low": float(rate['low']),
                                    "close": float(rate['close']),
                                    "volume": float(rate['tick_volume'])
                                })
                        
                        session = detect_session(tick_time)
                        
                        event_data = {
                            "type": "MARKET_DATA",
                            "symbol": symbol,
                            "bid": bid,
                            "ask": ask,
                            "spread": spread,
                            "last_price": last_price,
                            "tick_time": tick_time,
                            "ohlc": candles,
                            "session": session
                        }
                        self.bus.publish(Event(EventType.MARKET_DATA, event_data))
                except Exception as e:
                    logger.error(f"Error in DataAgent fetch loop for {symbol}: {e}")
            
            time.sleep(self.interval)

