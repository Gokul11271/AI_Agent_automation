"""
MetaTrader 5 connection wrapper.

Modes (chosen ONCE at startup, never switched at runtime):
  * live  - talks to the real MT5 terminal. If the terminal disconnects the client
            reports `connected = False`: no ticks, no rates, no orders. It NEVER falls
            back to fake prices (that fallback produced phantom +/-$4k trades).
  * mock  - an in-process simulated broker (random-walk prices per symbol, positions,
            SL/TP hits, deal history). Used for offline development and tests only.

Both modes expose the same API, so agents run identical code paths in each.
"""
import logging
import math
import threading
import time
from types import SimpleNamespace

import numpy as np

from utils.symbols import classify_symbol, base_symbol, FX, FX_JPY, METAL, ENERGY, INDEX, CRYPTO

logger = logging.getLogger("mt5_agent_system.mt5_client")

try:
    # pyrefly: ignore [missing-import]
    import MetaTrader5 as mt5
    MT5_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on host
    mt5 = None
    MT5_AVAILABLE = False


def _const(name, fallback):
    return getattr(mt5, name, fallback) if MT5_AVAILABLE else fallback


# MT5 constants (real values, so mock mode works without the package installed)
C = SimpleNamespace(
    ORDER_TYPE_BUY=_const("ORDER_TYPE_BUY", 0),
    ORDER_TYPE_SELL=_const("ORDER_TYPE_SELL", 1),
    TRADE_ACTION_DEAL=_const("TRADE_ACTION_DEAL", 1),
    TRADE_ACTION_SLTP=_const("TRADE_ACTION_SLTP", 6),
    TRADE_ACTION_REMOVE=_const("TRADE_ACTION_REMOVE", 8),
    ORDER_TIME_GTC=_const("ORDER_TIME_GTC", 0),
    ORDER_FILLING_FOK=_const("ORDER_FILLING_FOK", 0),
    ORDER_FILLING_IOC=_const("ORDER_FILLING_IOC", 1),
    ORDER_FILLING_RETURN=_const("ORDER_FILLING_RETURN", 2),
    TRADE_RETCODE_DONE=_const("TRADE_RETCODE_DONE", 10009),
    TRADE_RETCODE_MARKET_CLOSED=_const("TRADE_RETCODE_MARKET_CLOSED", 10018),
    DEAL_ENTRY_IN=_const("DEAL_ENTRY_IN", 0),
    DEAL_ENTRY_OUT=_const("DEAL_ENTRY_OUT", 1),
    TIMEFRAME_M1=_const("TIMEFRAME_M1", 1),
    TIMEFRAME_M5=_const("TIMEFRAME_M5", 5),
    TIMEFRAME_M15=_const("TIMEFRAME_M15", 15),
    TIMEFRAME_M30=_const("TIMEFRAME_M30", 30),
    TIMEFRAME_H1=_const("TIMEFRAME_H1", 16385),
    TIMEFRAME_H4=_const("TIMEFRAME_H4", 16388),
    TIMEFRAME_D1=_const("TIMEFRAME_D1", 16408),
)

TIMEFRAMES = {
    "M1": C.TIMEFRAME_M1, "M5": C.TIMEFRAME_M5, "M15": C.TIMEFRAME_M15, "M30": C.TIMEFRAME_M30,
    "H1": C.TIMEFRAME_H1, "H4": C.TIMEFRAME_H4, "D1": C.TIMEFRAME_D1,
}
TIMEFRAME_SECONDS = {
    C.TIMEFRAME_M1: 60, C.TIMEFRAME_M5: 300, C.TIMEFRAME_M15: 900, C.TIMEFRAME_M30: 1800,
    C.TIMEFRAME_H1: 3600, C.TIMEFRAME_H4: 14400, C.TIMEFRAME_D1: 86400,
}

# --- Mock broker instrument table: (start price, digits, tick_size, tick_value, contract, typical spread)
_MOCK_SPECS = {
    "EURUSD": (1.0850, 5, 0.00001, 1.0, 100000.0, 0.00008),
    "GBPUSD": (1.2700, 5, 0.00001, 1.0, 100000.0, 0.00010),
    "AUDUSD": (0.6550, 5, 0.00001, 1.0, 100000.0, 0.00009),
    "NZDUSD": (0.6000, 5, 0.00001, 1.0, 100000.0, 0.00012),
    "USDCAD": (1.3700, 5, 0.00001, 0.73, 100000.0, 0.00012),
    "USDCHF": (0.8800, 5, 0.00001, 1.13, 100000.0, 0.00012),
    "EURGBP": (0.8550, 5, 0.00001, 1.27, 100000.0, 0.00010),
    "USDJPY": (150.00, 3, 0.001, 0.67, 100000.0, 0.012),
    "EURJPY": (162.00, 3, 0.001, 0.67, 100000.0, 0.018),
    "GBPJPY": (190.00, 3, 0.001, 0.67, 100000.0, 0.025),
    "XAUUSD": (2600.0, 2, 0.01, 1.0, 100.0, 0.20),
    "XAGUSD": (30.000, 3, 0.001, 5.0, 5000.0, 0.025),
    "XTI": (75.00, 2, 0.01, 10.0, 1000.0, 0.03),
    "BTCUSD": (60000.0, 2, 0.01, 0.01, 1.0, 15.0),
    "NAS100": (18000.0, 1, 0.1, 0.1, 1.0, 1.5),
}
_MOCK_DEFAULT_BY_CLASS = {
    FX: (1.1000, 5, 0.00001, 1.0, 100000.0, 0.00010),
    FX_JPY: (150.00, 3, 0.001, 0.67, 100000.0, 0.015),
    METAL: (2600.0, 2, 0.01, 1.0, 100.0, 0.20),
    ENERGY: (75.00, 2, 0.01, 10.0, 1000.0, 0.03),
    INDEX: (18000.0, 1, 0.1, 0.1, 1.0, 1.5),
    CRYPTO: (60000.0, 2, 0.01, 0.01, 1.0, 15.0),
}


class _MockBroker:
    """Minimal in-process broker used only in mock mode."""

    def __init__(self, commission_per_lot_rt=32.20, seed=None):
        self.rng = np.random.default_rng(seed)
        self.commission_per_lot_rt = commission_per_lot_rt
        self.prices = {}       # symbol -> mid price
        self.candles = {}      # (symbol, tf) -> list[dict]
        self.positions = {}    # ticket -> dict
        self.deals = {}        # position ticket -> list[SimpleNamespace]
        self.balance = 100000.0
        self._next_ticket = 1000

    def spec(self, symbol):
        base = base_symbol(symbol)
        s = _MOCK_SPECS.get(base) or _MOCK_DEFAULT_BY_CLASS.get(classify_symbol(symbol), _MOCK_DEFAULT_BY_CLASS[FX])
        price, digits, tick_size, tick_value, contract, spread = s
        return dict(price=price, digits=digits, tick_size=tick_size, tick_value=tick_value,
                    contract=contract, spread=spread)

    def symbol_info(self, symbol):
        s = self.spec(symbol)
        return SimpleNamespace(
            name=symbol, digits=s["digits"], point=s["tick_size"], trade_tick_size=s["tick_size"],
            trade_tick_value=s["tick_value"], trade_contract_size=s["contract"],
            volume_min=0.01, volume_max=50.0, volume_step=0.01, trade_mode=4,
            trade_stops_level=0, filling_mode=1, spread=int(round(s["spread"] / s["tick_size"])),
        )

    def _step(self, symbol):
        s = self.spec(symbol)
        p = self.prices.get(symbol, s["price"])
        vol = p * 0.00015  # ~1.5bp per poll
        p = max(p + self.rng.normal(0.0, vol), s["tick_size"] * 10)
        self.prices[symbol] = p
        return p

    def tick(self, symbol):
        s = self.spec(symbol)
        mid = self._step(symbol)
        half = s["spread"] / 2.0
        t = SimpleNamespace(bid=round(mid - half, s["digits"]), ask=round(mid + half, s["digits"]),
                            last=0.0, time=int(time.time()))
        self._check_stops(symbol, t)
        return t

    def rates(self, symbol, timeframe, count):
        tf_sec = TIMEFRAME_SECONDS.get(timeframe, 60)
        key = (symbol, timeframe)
        now_bucket = int(time.time() // tf_sec) * tf_sec
        price = self.prices.get(symbol) or self.spec(symbol)["price"]
        bars = self.candles.get(key)
        if not bars or len(bars) < count:
            bars = []
            vol = price * 0.0008 * math.sqrt(tf_sec / 300.0)
            path = np.cumsum(self.rng.normal(0.0, vol, count))
            path = path - path[-1] + price  # random walk that ends at the current price
            for i in range(count):
                o = path[i - 1] if i > 0 else path[i]
                c = path[i]
                wick = abs(self.rng.normal(0.0, vol * 0.5))
                bars.append({"time": now_bucket - (count - 1 - i) * tf_sec, "open": o, "close": c,
                             "high": max(o, c) + wick, "low": min(o, c) - wick, "tick_volume": 100.0})
            self.candles[key] = bars
        last = bars[-1]
        if now_bucket > last["time"]:
            bars.pop(0)
            bars.append({"time": now_bucket, "open": last["close"], "close": price,
                         "high": max(last["close"], price), "low": min(last["close"], price), "tick_volume": 1.0})
        else:
            last["close"] = price
            last["high"] = max(last["high"], price)
            last["low"] = min(last["low"], price)
            last["tick_volume"] += 1.0
        return [dict(b) for b in bars[-count:]]

    def _profit(self, symbol, ptype, volume, open_price, price):
        s = self.spec(symbol)
        diff = (price - open_price) if ptype == C.ORDER_TYPE_BUY else (open_price - price)
        return diff / s["tick_size"] * s["tick_value"] * volume

    def _check_stops(self, symbol, t):
        for ticket, p in list(self.positions.items()):
            if p["symbol"] != symbol:
                continue
            px = t.bid if p["type"] == C.ORDER_TYPE_BUY else t.ask
            p["price_current"] = px
            p["profit"] = round(self._profit(symbol, p["type"], p["volume"], p["price_open"], px), 2)
            buy = p["type"] == C.ORDER_TYPE_BUY
            hit_sl = p["sl"] and ((px <= p["sl"]) if buy else (px >= p["sl"]))
            hit_tp = p["tp"] and ((px >= p["tp"]) if buy else (px <= p["tp"]))
            if hit_sl or hit_tp:
                self._close(ticket, p["sl"] if hit_sl else p["tp"], "sl" if hit_sl else "tp")

    def _close(self, ticket, price, comment="close"):
        p = self.positions.pop(ticket, None)
        if not p:
            return None
        profit = round(self._profit(p["symbol"], p["type"], p["volume"], p["price_open"], price), 2)
        half_comm = -round(self.commission_per_lot_rt * p["volume"] / 2.0, 2)
        self._next_ticket += 1
        self.deals.setdefault(ticket, []).append(SimpleNamespace(
            ticket=self._next_ticket, position_id=ticket, entry=C.DEAL_ENTRY_OUT, price=price,
            profit=profit, swap=0.0, commission=half_comm, volume=p["volume"], time=int(time.time()),
            magic=p["magic"], symbol=p["symbol"], comment=comment))
        self.balance += profit + half_comm
        return SimpleNamespace(retcode=C.TRADE_RETCODE_DONE, price=price, order=self._next_ticket,
                               deal=self._next_ticket, comment=comment, volume=p["volume"])

    def order_send(self, req):
        action = req.get("action")
        if action == C.TRADE_ACTION_SLTP:
            p = self.positions.get(req.get("position"))
            if not p:
                return SimpleNamespace(retcode=10013, comment="position not found", price=0.0, order=0, deal=0)
            p["sl"], p["tp"] = req.get("sl", p["sl"]), req.get("tp", p["tp"])
            return SimpleNamespace(retcode=C.TRADE_RETCODE_DONE, comment="sltp", price=0.0, order=0, deal=0)
        if action != C.TRADE_ACTION_DEAL:
            return SimpleNamespace(retcode=C.TRADE_RETCODE_DONE, comment="noop", price=0.0, order=0, deal=0)
        if req.get("position"):
            return self._close(req["position"], req["price"], req.get("comment", "close"))
        self._next_ticket += 1
        ticket = self._next_ticket
        half_comm = -round(self.commission_per_lot_rt * req["volume"] / 2.0, 2)
        self.positions[ticket] = {
            "ticket": ticket, "symbol": req["symbol"], "type": req["type"], "volume": req["volume"],
            "price_open": req["price"], "price_current": req["price"], "sl": req.get("sl", 0.0),
            "tp": req.get("tp", 0.0), "profit": 0.0, "swap": 0.0, "magic": req.get("magic", 0),
            "comment": req.get("comment", ""), "time": int(time.time()),
        }
        self.deals[ticket] = [SimpleNamespace(
            ticket=ticket, position_id=ticket, entry=C.DEAL_ENTRY_IN, price=req["price"], profit=0.0,
            swap=0.0, commission=half_comm, volume=req["volume"], time=int(time.time()),
            magic=req.get("magic", 0), symbol=req["symbol"], comment=req.get("comment", ""))]
        self.balance += half_comm
        return SimpleNamespace(retcode=C.TRADE_RETCODE_DONE, price=req["price"], order=ticket, deal=ticket,
                               comment="filled", volume=req["volume"])

    def account(self):
        floating = sum(p["profit"] for p in self.positions.values())
        return {"login": 0, "name": "MOCK", "server": "mock", "currency": "USD", "trade_mode": 0,
                "balance": round(self.balance, 2), "equity": round(self.balance + floating, 2),
                "profit": round(floating, 2)}


class MT5Client:
    _instance = None

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            cls._instance = super(MT5Client, cls).__new__(cls)
        return cls._instance

    def __init__(self):
        if getattr(self, "_initialized", False):
            return
        self._initialized = True
        self.mode = None            # "live" | "mock" (set by initialize)
        self.mock_mode = True       # kept for backwards compatibility: True only in mock mode
        self.connected = False
        self._lock = threading.RLock()
        self._mock = None
        self._reconnect_thread = None
        self._listeners = []        # callables(connected: bool)

    # ------------------------------------------------------------------ lifecycle
    def initialize(self, mode="live", commission_per_lot_rt=32.20):
        """Choose the mode once. Returns True if usable right now."""
        self.mode = mode
        if mode == "mock":
            self.mock_mode = True
            self._mock = _MockBroker(commission_per_lot_rt=commission_per_lot_rt)
            self.connected = True
            logger.warning("MT5Client running in MOCK mode (simulated broker, no real orders).")
            return True

        self.mock_mode = False
        if not MT5_AVAILABLE:
            logger.critical("MetaTrader5 package not installed - LIVE mode cannot trade. Install it or run --mode mock.")
            self.connected = False
            return False
        self._try_connect()
        if self._reconnect_thread is None:
            self._reconnect_thread = threading.Thread(target=self._reconnect_loop, daemon=True, name="mt5-reconnect")
            self._reconnect_thread.start()
        return self.connected

    def on_connection_change(self, callback):
        self._listeners.append(callback)

    def _set_connected(self, value: bool):
        if value == self.connected:
            return
        self.connected = value
        for cb in list(self._listeners):
            try:
                cb(value)
            except Exception as e:  # pragma: no cover
                logger.error(f"connection listener failed: {e}")

    def _try_connect(self):
        try:
            with self._lock:
                ok = mt5.initialize()
            if ok:
                logger.info(f"MT5 connected. Terminal build: {mt5.version()}")
                self._set_connected(True)
            else:
                logger.error(f"MT5 initialize failed: {mt5.last_error()}. Trading suspended until reconnect.")
                self._set_connected(False)
        except Exception as e:
            logger.error(f"MT5 initialize raised: {e}. Trading suspended until reconnect.")
            self._set_connected(False)

    @staticmethod
    def terminal_running() -> bool:
        """Is a MetaTrader 5 terminal process open? (None-safe: True if it can't be checked.)"""
        try:
            import psutil
        except ImportError:
            return True
        for p in psutil.process_iter(["name"]):
            try:
                if (p.info["name"] or "").lower() == "terminal64.exe":
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return False

    def _reconnect_loop(self):
        waiting_logged = False
        while True:
            time.sleep(10.0)
            if self.mode != "live":
                return
            if not self.connected:
                # mt5.initialize() LAUNCHES the terminal if it is closed. Never do that behind the
                # user's back: if they closed MT5, wait until they open it again.
                if not self.terminal_running():
                    if not waiting_logged:
                        logger.warning("MT5 terminal is closed. Not reopening it - start MetaTrader 5 "
                                       "yourself to resume trading.")
                        waiting_logged = True
                    continue
                waiting_logged = False
                self._try_connect()
                continue
            try:
                with self._lock:
                    term = mt5.terminal_info()
                    acc = mt5.account_info()
                healthy = term is not None and acc is not None and getattr(term, "connected", True)
            except Exception as e:
                logger.warning(f"MT5 health check raised: {e}")
                healthy = False
            if not healthy:
                logger.critical("MT5 terminal DISCONNECTED. No new orders; positions stay tracked; reconnecting...")
                self._set_connected(False)
                try:
                    with self._lock:
                        mt5.shutdown()
                except Exception:
                    pass

    def shutdown(self):
        if self.mode == "live" and MT5_AVAILABLE:
            try:
                with self._lock:
                    mt5.shutdown()
            except Exception:
                pass
        logger.info(f"MT5Client shutdown ({self.mode}).")

    def _live(self) -> bool:
        return self.mode == "live" and self.connected and MT5_AVAILABLE

    def is_ready(self) -> bool:
        """True when market data and orders are available (live+connected, or mock)."""
        return self._live() or (self.mode == "mock" and self._mock is not None)

    # ------------------------------------------------------------------ market data
    def get_tick(self, symbol):
        if self.mode == "mock":
            return self._mock.tick(symbol)
        if not self._live():
            return None
        with self._lock:
            mt5.symbol_select(symbol, True)
            tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            logger.error(f"Failed to get tick for {symbol}")
        return tick

    def copy_rates(self, symbol, timeframe, start_pos, count):
        if self.mode == "mock":
            return self._mock.rates(symbol, timeframe, count)
        if not self._live():
            return None
        with self._lock:
            mt5.symbol_select(symbol, True)
            rates = mt5.copy_rates_from_pos(symbol, timeframe, start_pos, count)
        if rates is None or len(rates) == 0:
            logger.error(f"Failed to copy rates for {symbol}, error = {mt5.last_error()}")
            return None
        return rates

    def copy_rates_range(self, symbol, timeframe, date_from, date_to):
        """Historical bars between two datetimes (live only; used by the replay backtester)."""
        if not self._live():
            return None
        with self._lock:
            mt5.symbol_select(symbol, True)
            return mt5.copy_rates_range(symbol, timeframe, date_from, date_to)

    def get_symbol_info(self, symbol):
        if self.mode == "mock":
            return self._mock.symbol_info(symbol)
        if not self._live():
            return None
        with self._lock:
            mt5.symbol_select(symbol, True)
            return mt5.symbol_info(symbol)

    def get_filling_mode(self, symbol):
        if not self._live():
            return C.ORDER_FILLING_FOK
        with self._lock:
            info = mt5.symbol_info(symbol)
        if info:
            # filling_mode bitmask: 1 = FOK allowed, 2 = IOC allowed
            if info.filling_mode & 1:
                return C.ORDER_FILLING_FOK
            if info.filling_mode & 2:
                return C.ORDER_FILLING_IOC
            return C.ORDER_FILLING_RETURN
        return C.ORDER_FILLING_FOK

    def calc_profit(self, action, symbol, volume, price_open, price_close):
        """Money P&L of moving price_open -> price_close for `volume` lots (account currency)."""
        order_type = C.ORDER_TYPE_BUY if action == "BUY" else C.ORDER_TYPE_SELL
        if self._live():
            try:
                with self._lock:
                    v = mt5.order_calc_profit(order_type, symbol, volume, price_open, price_close)
                if v is not None and not math.isnan(v):
                    return float(v)
            except Exception:
                pass
            return None
        if self.mode == "mock":
            return self._mock._profit(symbol, order_type, volume, price_open, price_close)
        return None

    # ------------------------------------------------------------------ account / positions
    def get_account_info(self):
        if self.mode == "mock":
            return self._mock.account()
        if not self._live():
            return None
        with self._lock:
            acc = mt5.account_info()
        return acc._asdict() if acc else None

    def get_positions(self, symbol=None, magic=None):
        """List of position dicts, or None if the broker can't be queried (disconnected)."""
        if self.mode == "mock":
            results = [dict(p) for p in self._mock.positions.values()]
        elif self._live():
            with self._lock:
                pos = mt5.positions_get(symbol=symbol) if symbol else mt5.positions_get()
            if pos is None:
                return None
            results = [p._asdict() for p in pos]
        else:
            return None
        if symbol:
            results = [p for p in results if p.get("symbol") == symbol]
        if magic is not None:
            results = [p for p in results if p.get("magic") == magic]
        return results

    def get_position_deals(self, ticket):
        """All deals (entry + exit) belonging to a position ticket, or None if unavailable."""
        if self.mode == "mock":
            return list(self._mock.deals.get(ticket, []))
        if not self._live():
            return None
        with self._lock:
            deals = mt5.history_deals_get(position=ticket)
        return list(deals) if deals is not None else None

    # ------------------------------------------------------------------ trading
    def order_check(self, request):
        if self._live():
            with self._lock:
                return mt5.order_check(request)
        return None

    def order_send(self, request):
        if self.mode == "mock":
            return self._mock.order_send(request)
        if not self._live():
            logger.error("order_send refused: MT5 not connected.")
            return None
        with self._lock:
            result = mt5.order_send(request)
        if result is None:
            logger.error(f"MT5 order_send returned None. Last error: {mt5.last_error()}")
        return result

    def last_error(self):
        return mt5.last_error() if self._live() else None

    def close_position(self, ticket, deviation=10, comment=None):
        positions = self.get_positions()
        if positions is None:
            return None
        pos = next((p for p in positions if p.get("ticket") == ticket), None)
        if not pos:
            logger.warning(f"Position {ticket} not found to close.")
            return None
        symbol = pos["symbol"]
        close_type = C.ORDER_TYPE_SELL if pos["type"] == C.ORDER_TYPE_BUY else C.ORDER_TYPE_BUY
        tick = self.get_tick(symbol)
        if not tick:
            return None
        price = tick.bid if close_type == C.ORDER_TYPE_SELL else tick.ask
        req = {
            "action": C.TRADE_ACTION_DEAL, "position": ticket, "symbol": symbol, "volume": pos["volume"],
            "type": close_type, "price": price, "deviation": deviation, "magic": pos.get("magic", 0),
            "comment": (comment or f"CLOSE_{ticket}")[:31], "type_time": C.ORDER_TIME_GTC,
            "type_filling": self.get_filling_mode(symbol),
        }
        return self.order_send(req)

    def modify_sl_tp(self, ticket, sl, tp):
        """Move a position's broker-side SL/TP (TRADE_ACTION_SLTP)."""
        positions = self.get_positions()
        if positions is None:
            return None
        pos = next((p for p in positions if p.get("ticket") == ticket), None)
        if not pos:
            return None
        req = {"action": C.TRADE_ACTION_SLTP, "position": ticket, "symbol": pos["symbol"],
               "sl": float(sl or 0.0), "tp": float(tp or 0.0), "magic": pos.get("magic", 0)}
        return self.order_send(req)

    def get_orders(self, symbol=None, magic=None):
        if not self._live():
            return []
        with self._lock:
            orders = mt5.orders_get(symbol=symbol) if symbol else mt5.orders_get()
        results = [o._asdict() for o in orders] if orders else []
        if magic is not None:
            results = [o for o in results if o.get("magic") == magic]
        return results

    def cancel_all_pending(self, symbol=None, magic=None):
        """Cancels pending orders for a symbol/magic so nothing is orphaned on a pattern switch."""
        cancelled = []
        for o in self.get_orders(symbol=symbol, magic=magic):
            res = self.order_send({"action": C.TRADE_ACTION_REMOVE, "order": o["ticket"]})
            if res and res.retcode == C.TRADE_RETCODE_DONE:
                cancelled.append(o["ticket"])
                logger.info(f"Cancelled pending order #{o['ticket']} on {o['symbol']} (magic {o['magic']})")
        return cancelled

    def close_all_positions(self, symbol=None, magic=None, deviation=10, comment=None):
        closed = []
        for p in self.get_positions(symbol=symbol, magic=magic) or []:
            res = self.close_position(p["ticket"], deviation=deviation, comment=comment)
            if res and res.retcode == C.TRADE_RETCODE_DONE:
                closed.append(p["ticket"])
                logger.info(f"Closed position #{p['ticket']} on {p['symbol']} (magic {p.get('magic')}) at {res.price}")
        return closed

    def get_basket_details(self, symbol=None, magic=None, commission_per_lot_rt=32.20):
        """Aggregate metrics for open positions (gross, swap, estimated round-trip commission, net)."""
        positions = self.get_positions(symbol=symbol, magic=magic) or []
        gross = sum(float(p.get("profit", 0.0)) for p in positions)
        swap = sum(float(p.get("swap", 0.0)) for p in positions)
        vol = sum(float(p.get("volume", 0.0)) for p in positions)
        comm = round(vol * commission_per_lot_rt, 2)
        return {
            "count": len(positions), "total_volume": round(vol, 2), "gross_profit": round(gross, 2),
            "swap": round(swap, 2), "estimated_commission": comm,
            "net_profit": round(gross + swap - comm, 2), "positions": positions,
        }
