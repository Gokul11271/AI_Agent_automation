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
            mt5.symbol_select(symbol, True)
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
            mt5.symbol_select(symbol, True)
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

    def get_symbol_info(self, symbol):
        if not self.mock_mode and MT5_AVAILABLE:
            mt5.symbol_select(symbol, True)
            return mt5.symbol_info(symbol)
        return None

    def get_filling_mode(self, symbol):
        if not self.mock_mode and MT5_AVAILABLE:
            info = mt5.symbol_info(symbol)
            if info:
                # MT5 filling modes bitmask: 1 = FOK, 2 = IOC
                if info.filling_mode & 1:
                    return mt5.ORDER_FILLING_FOK
                elif info.filling_mode & 2:
                    return mt5.ORDER_FILLING_IOC
                else:
                    return mt5.ORDER_FILLING_RETURN
        return 0

    def get_account_info(self):
        if not self.mock_mode and MT5_AVAILABLE:
            acc = mt5.account_info()
            if acc:
                return acc._asdict()
        return {"balance": 10000.0, "equity": 10000.0, "profit": 0.0, "currency": "USD", "trade_mode": 0}

    def get_positions(self, symbol=None, magic=None):
        if not self.mock_mode and MT5_AVAILABLE:
            if symbol:
                pos = mt5.positions_get(symbol=symbol)
            else:
                pos = mt5.positions_get()
            if pos is not None:
                results = [p._asdict() for p in pos]
                if magic is not None:
                    results = [p for p in results if p.get('magic') == magic]
                return results
        return []

    def order_send(self, request):
        if not self.mock_mode and MT5_AVAILABLE:
            result = mt5.order_send(request)
            if result is None:
                logger.error(f"MT5 order_send returned None. Last error: {mt5.last_error()}")
            return result
        return None

    def order_check(self, request):
        if not self.mock_mode and MT5_AVAILABLE:
            return mt5.order_check(request)
        return None

    def close_position(self, ticket, deviation=10):
        if not self.mock_mode and MT5_AVAILABLE:
            positions = mt5.positions_get(ticket=ticket)
            if not positions or len(positions) == 0:
                logger.warning(f"Position {ticket} not found to close.")
                return None
            pos = positions[0]
            symbol = pos.symbol
            volume = pos.volume
            pos_type = pos.type
            close_type = mt5.ORDER_TYPE_SELL if pos_type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY
            
            mt5.symbol_select(symbol, True)
            tick = mt5.symbol_info_tick(symbol)
            if not tick:
                return None
            price = tick.bid if close_type == mt5.ORDER_TYPE_SELL else tick.ask
            filling_mode = self.get_filling_mode(symbol)
            
            req = {
                "action": mt5.TRADE_ACTION_DEAL,
                "position": ticket,
                "symbol": symbol,
                "volume": volume,
                "type": close_type,
                "price": price,
                "deviation": deviation,
                "magic": pos.magic,
                "comment": f"CLOSE_{ticket}",
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": filling_mode
            }
            return mt5.order_send(req)
        return None

    def get_orders(self, symbol=None, magic=None):
        if not self.mock_mode and MT5_AVAILABLE:
            orders = mt5.orders_get(symbol=symbol) if symbol else mt5.orders_get()
            if orders is not None:
                results = [o._asdict() for o in orders]
                if magic is not None:
                    results = [o for o in results if o.get('magic') == magic]
                return results
        return []

    def cancel_all_pending(self, symbol=None, magic=None):
        """Cancels all active pending orders for a given symbol and/or magic number to prevent orphaned orders."""
        cancelled = []
        if not self.mock_mode and MT5_AVAILABLE:
            orders = mt5.orders_get(symbol=symbol) if symbol else mt5.orders_get()
            if orders:
                for o in orders:
                    if magic is not None and o.magic != magic:
                        continue
                    res = mt5.order_send({
                        "action": mt5.TRADE_ACTION_REMOVE,
                        "order": o.ticket
                    })
                    if res and res.retcode == mt5.TRADE_RETCODE_DONE:
                        cancelled.append(o.ticket)
                        logger.info(f"Cancelled un-triggered pending order #{o.ticket} on {o.symbol} (Magic {o.magic})")
        return cancelled

    def close_all_positions(self, symbol=None, magic=None, deviation=10):
        """Closes all active positions matching symbol and/or magic number (e.g. on aggregate basket profit)."""
        closed = []
        if not self.mock_mode and MT5_AVAILABLE:
            positions = mt5.positions_get(symbol=symbol) if symbol else mt5.positions_get()
            if positions:
                for p in positions:
                    if magic is not None and p.magic != magic:
                        continue
                    res = self.close_position(p.ticket, deviation=deviation)
                    if res and res.retcode == mt5.TRADE_RETCODE_DONE:
                        closed.append(p.ticket)
                        logger.info(f"Closed position #{p.ticket} on {p.symbol} (Magic {p.magic}) at price {res.price}")
        return closed

    def total_profit(self, symbol=None, magic=None, include_commission=True, commission_per_lot_rt=32.20):
        """
        Returns the aggregate floating PnL for open positions.
        When include_commission=True (default), deducts estimated round-trip broker commission
        ($32.20/lot round-trip) so the return value is true NET floating profit.
        """
        gross_profit = 0.0
        swap = 0.0
        total_volume = 0.0
        if not self.mock_mode and MT5_AVAILABLE:
            positions = mt5.positions_get(symbol=symbol) if symbol else mt5.positions_get()
            if positions:
                for p in positions:
                    if magic is not None and p.magic != magic:
                        continue
                    gross_profit += p.profit
                    swap += p.swap
                    total_volume += p.volume
        
        commission_drag = (total_volume * commission_per_lot_rt) if include_commission else 0.0
        net_profit = gross_profit + swap - commission_drag
        return round(net_profit, 2)

    def get_basket_details(self, symbol=None, magic=None, commission_per_lot_rt=32.20):
        """
        Returns detailed basket metrics for open positions:
          - count: number of open positions
          - total_volume: sum of open lots
          - gross_profit: gross floating price PnL
          - swap: accumulated swap
          - estimated_commission: total round-trip commission for all positions
          - net_profit: gross_profit + swap - estimated_commission
          - positions: list of raw position dicts
        """
        positions_list = []
        gross_profit = 0.0
        swap = 0.0
        total_volume = 0.0
        
        if not self.mock_mode and MT5_AVAILABLE:
            positions = mt5.positions_get(symbol=symbol) if symbol else mt5.positions_get()
            if positions:
                for p in positions:
                    if magic is not None and p.magic != magic:
                        continue
                    positions_list.append(p._asdict())
                    gross_profit += p.profit
                    swap += p.swap
                    total_volume += p.volume
                    
        commission_drag = round(total_volume * commission_per_lot_rt, 2)
        net_profit = round(gross_profit + swap - commission_drag, 2)
        
        return {
            "count": len(positions_list),
            "total_volume": round(total_volume, 2),
            "gross_profit": round(gross_profit, 2),
            "swap": round(swap, 2),
            "estimated_commission": commission_drag,
            "net_profit": net_profit,
            "positions": positions_list
        }


