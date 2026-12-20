import datetime
import logging
import threading
import time

from agents.base_agent import BaseAgent
from core.event_bus import EventBus, Event, EventType
from utils.mt5_client import TIMEFRAMES

logger = logging.getLogger("mt5_agent_system.data_agent")


def detect_session(timestamp: float) -> str:
    """Forex session by UTC hour."""
    hour = datetime.datetime.fromtimestamp(timestamp, tz=datetime.timezone.utc).hour
    if 8 <= hour < 13:
        return "LONDON"
    if 13 <= hour < 17:
        return "LONDON_NY_OVERLAP"
    if 17 <= hour < 21:
        return "NEW_YORK"
    if hour >= 21:
        return "SYDNEY"
    return "TOKYO"


def _field(rate, name, default=0.0):
    """Read a field from a numpy rates record (live) or a dict (mock)."""
    try:
        return float(rate[name])
    except (KeyError, ValueError, IndexError):
        return default


class DataAgent(BaseAgent):
    """
    Polls ticks + recent candles for every symbol and publishes MARKET_DATA.
    The whole pipeline (features -> regime -> traders -> risk -> execution) runs synchronously
    inside this publish, so one loop iteration processes every symbol once.
    """

    def __init__(self, event_bus: EventBus, mt5_client, symbols: list, timeframe_str="M5", interval=1.0,
                 market_hours=None, bars=300):
        super().__init__("DataAgent", event_bus)
        self.mt5 = mt5_client
        self.symbols = symbols
        self.timeframe_str = timeframe_str
        self.interval = interval
        self.market_hours = market_hours
        self.bars = bars
        self.thread = None
        self._was_ready = None

    def start(self):
        self.is_running = True
        self.thread = threading.Thread(target=self._fetch_loop, daemon=True, name="data-agent")
        self.thread.start()
        logger.info(f"DataAgent started: {len(self.symbols)} symbols on {self.timeframe_str}.")

    def stop(self):
        self.is_running = False
        if self.thread:
            self.thread.join(timeout=3.0)
        logger.info("DataAgent stopped.")

    def _sleep(self, seconds):
        end = time.time() + seconds
        while self.is_running and time.time() < end:
            self.record_heartbeat()
            time.sleep(min(1.0, max(0.0, end - time.time())))

    def _fetch_loop(self):
        timeframe = TIMEFRAMES.get(self.timeframe_str, TIMEFRAMES["M5"])
        while self.is_running:
            self.record_heartbeat()
            ready = self.mt5.is_ready()
            if ready != self._was_ready:
                logger.log(logging.INFO if ready else logging.CRITICAL,
                           "Market data streaming." if ready else "MT5 not connected - market data paused.")
                self._was_ready = ready
            if not ready:
                self._sleep(5.0)
                continue
            if self.market_hours is not None and self.market_hours.is_weekend():
                self._sleep(self.market_hours.weekend_poll_seconds)
                continue

            for symbol in self.symbols:
                if not self.is_running:
                    break
                try:
                    self._publish_symbol(symbol, timeframe)
                except Exception as e:
                    logger.error(f"DataAgent error for {symbol}: {e}", exc_info=True)
                self.record_heartbeat()
            time.sleep(self.interval)

    def _publish_symbol(self, symbol, timeframe):
        tick = self.mt5.get_tick(symbol)
        rates = self.mt5.copy_rates(symbol, timeframe, 0, self.bars)
        if tick is None or rates is None or len(rates) == 0:
            return
        bid, ask = float(tick.bid), float(tick.ask)
        last = float(getattr(tick, "last", 0.0) or 0.0) or (bid + ask) / 2.0
        now = time.time()
        candles = [{
            "time": int(r["time"]), "open": float(r["open"]), "high": float(r["high"]),
            "low": float(r["low"]), "close": float(r["close"]),
            "volume": _field(r, "tick_volume"),
        } for r in rates]
        self.bus.publish(Event(EventType.MARKET_DATA, {
            "type": "MARKET_DATA", "symbol": symbol, "bid": bid, "ask": ask, "spread": ask - bid,
            "last_price": last, "tick_time": now, "ohlc": candles, "session": detect_session(now),
        }))
