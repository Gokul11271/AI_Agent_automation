import logging
import time
import numpy as np

logger = logging.getLogger("mt5_agent_system.mt5_client")

try:
    # pyrefly: ignore [missing-import]
    import MetaTrader5 as mt5
    MT5_AVAILABLE = True
except ImportError:
    MT5_AVAILABLE = False

class MT5Client:
    _instance = None

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            cls._instance = super(MT5Client, cls).__new__(cls, *args, **kwargs)
        return cls._instance

    def __init__(self):
        if not hasattr(self, '_initialized'):
            self.mock_mode = True
            self._mock_price = 1.1000
            self._mock_candles = []
            self._initialized = True
            
            import threading
            self._reconnect_thread = threading.Thread(target=self._reconnect_loop, daemon=True)
            self._reconnect_thread.start()

    def _reconnect_loop(self):
        while True:
            if self.mock_mode and MT5_AVAILABLE:
                try:
                    if mt5.initialize():
                        self.mock_mode = False
                        logger.info("MT5 connection established! Switched from MOCK to LIVE broker mode.")
                except Exception:
                    pass
            elif not self.mock_mode and MT5_AVAILABLE:
                try:
                    terminal_info = mt5.terminal_info()
                    if terminal_info is None:
                        logger.warning("MT5 terminal disconnected. Switching to MOCK fallback mode and attempting reconnection...")
                        self.mock_mode = True
                        mt5.shutdown()
                except Exception as e:
                    logger.warning(f"MT5 terminal status check failed: {e}. Switching to MOCK fallback.")
                    self.mock_mode = True
            time.sleep(10.0)

    def initialize(self):
        if not MT5_AVAILABLE:
            logger.warning("MetaTrader5 python package not available. Running in MOCK mode.")
            self.mock_mode = True
            return True
            
        try:
            if mt5.initialize():
                self.mock_mode = False
                logger.info(f"MT5 initialized successfully. Version: {mt5.version()}")
                return True
            else:
                logger.warning(f"MT5 terminal initialization failed: {mt5.last_error()}. Running in MOCK mode.")
        except Exception as e:
            logger.warning(f"Failed to initialize MT5 module: {e}. Running in MOCK mode.")
            
        self.mock_mode = True
        return True
        
    def shutdown(self):
        if not self.mock_mode and MT5_AVAILABLE:
            mt5.shutdown()
            logger.info("MT5 shutdown.")
        else:
            logger.info("Mock MT5 shutdown.")

    def get_tick(self, symbol):
        if not self.mock_mode and MT5_AVAILABLE:
            tick = mt5.symbol_info_tick(symbol)
            if tick is None:
                logger.error(f"Failed to get tick for {symbol}")
                return None
            return tick
        else:
            # Generate mock tick
            change = np.random.normal(0, 0.00005)
            # Add some drift to create trends/regimes periodically
            hour = (int(time.time()) // 3600) % 24
            if 8 <= hour < 14:
                # London hours - uptrend drift
                change += 0.00002
            elif 14 <= hour < 18:
                # NY overlap - downtrend drift
                change -= 0.00002
                
            self._mock_price += change
            spread = 0.0001
            
            # Simulate volatile spread expansion occasionally
            if int(time.time()) % 120 < 15:
                spread = 0.00035
            
            class MockTick:
                def __init__(self, bid, ask, last, time):
                    self.bid = bid
                    self.ask = ask
                    self.last = last
                    self.time = time
            return MockTick(
                bid=self._mock_price - spread/2.0,
                ask=self._mock_price + spread/2.0,
                last=self._mock_price,
                time=time.time()
            )

    def copy_rates(self, symbol, timeframe, start_pos, count):
        if not self.mock_mode and MT5_AVAILABLE:
            rates = mt5.copy_rates_from_pos(symbol, timeframe, start_pos, count)
            if rates is None or len(rates) == 0:
                logger.error(f"Failed to copy rates for {symbol}, error code = {mt5.last_error()}")
                return None
            return rates
        else:
            # Generate mock rates
            current_time_bucket = int(time.time() // 60) * 60
            if not self._mock_candles or len(self._mock_candles) < count:
                self._mock_candles = []
                price = 1.1000
                start_time = current_time_bucket - count * 60
                for i in range(count):
                    change = np.random.normal(0, 0.0001)
                    open_p = price
                    close_p = price + change
                    high_p = max(open_p, close_p) + abs(np.random.normal(0.0001, 0.00005))
                    low_p = min(open_p, close_p) - abs(np.random.normal(0.0001, 0.00005))
                    self._mock_candles.append({
                        "time": start_time + i * 60,
                        "open": open_p,
                        "high": high_p,
                        "low": low_p,
                        "close": close_p,
                        "tick_volume": 50.0
                    })
                    price = close_p
            else:
                # Update last candle or push new one
                last_candle = self._mock_candles[-1]
                if current_time_bucket > last_candle['time']:
                    # Push new candle
                    price = last_candle['close']
                    change = np.random.normal(0, 0.0001)
                    open_p = price
                    close_p = price + change
                    high_p = max(open_p, close_p) + abs(np.random.normal(0.0001, 0.00005))
                    low_p = min(open_p, close_p) - abs(np.random.normal(0.0001, 0.00005))
                    self._mock_candles.pop(0)
                    self._mock_candles.append({
                        "time": current_time_bucket,
                        "open": open_p,
                        "high": high_p,
                        "low": low_p,
                        "close": close_p,
                        "tick_volume": 50.0
                    })
                else:
                    # Update active candle
                    last_candle['close'] = self._mock_price
                    last_candle['high'] = max(last_candle['high'], self._mock_price)
                    last_candle['low'] = min(last_candle['low'], self._mock_price)
                    last_candle['tick_volume'] += 1.0
            
            return self._mock_candles
