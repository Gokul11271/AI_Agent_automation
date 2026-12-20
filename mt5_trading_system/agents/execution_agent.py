import logging
import threading
import time
import uuid

from agents.base_agent import BaseAgent
from core.event_bus import EventBus, Event, EventType
from core.state import position_from_broker
from utils.mt5_client import C

logger = logging.getLogger("mt5_agent_system.execution_agent")

MARKET_CLOSED_COOLDOWN_SEC = 300


class ExecutionAgent(BaseAgent):
    """
    Sends approved orders to the broker and keeps StateStore.open_positions in sync with it.

    Every order gets exactly one terminal ORDER_STATUS after PENDING: FILLED or REJECTED.
    Every filled position later gets exactly one CLOSED (with net P&L from the broker's
    deal history and a close_reason).

    The same code runs in live and mock mode - MT5Client provides the broker.
    When MT5 is disconnected, new orders are rejected and the sync loop pauses; nothing
    is closed or invented.
    """

    def __init__(self, event_bus: EventBus, mt5_client, state_store, magic_to_agent: dict | None = None,
                 deviation=10, exit_manager=None, sync_interval=1.0, clock=time.time):
        super().__init__("ExecutionAgent", event_bus)
        self.mt5 = mt5_client
        self.state_store = state_store
        self.magic_to_agent = magic_to_agent or {}
        self.deviation = deviation
        self.exit_manager = exit_manager
        self.sync_interval = sync_interval
        self.clock = clock
        self.thread = None
        self._market_closed_until = {}
        self._closed_tickets = set()
        self.bus.subscribe(EventType.ORDER_APPROVED, self.execute_order)

    def start(self):
        self.is_running = True
        self.thread = threading.Thread(target=self._sync_loop, daemon=True, name="execution-sync")
        self.thread.start()
        logger.info("ExecutionAgent started.")

    def stop(self):
        self.is_running = False
        if self.thread:
            self.thread.join(timeout=3.0)
        logger.info("ExecutionAgent stopped.")

    # ------------------------------------------------------------------ order placement
    def _status(self, intent, status, **extra):
        payload = {
            "client_order_id": intent["client_order_id"], "symbol": intent.get("symbol"),
            "action": intent.get("action"), "volume": intent.get("volume"), "price": intent.get("price"),
            "sl": intent.get("sl"), "tp": intent.get("tp"), "agent": intent.get("agent"),
            "status": status, "timestamp": self.clock(),
        }
        payload.update(extra)
        self.bus.publish(Event(EventType.ORDER_STATUS, payload))

    def _reject(self, intent, reason, retcode=None, log_level=logging.WARNING):
        logger.log(log_level, f"[{intent.get('symbol')}] [{intent.get('agent')}] Order REJECTED: {reason}")
        self._status(intent, "REJECTED", reason=reason)
        if retcode is not None:
            self.bus.publish(Event(EventType.ORDER_FAILED, {
                "client_order_id": intent["client_order_id"], "symbol": intent.get("symbol"),
                "agent": intent.get("agent"), "retcode": retcode, "comment": reason}))

    def execute_order(self, event: Event):
        if not self.is_running:
            return
        self.record_heartbeat()
        intent = event.payload
        intent.setdefault("client_order_id", uuid.uuid4().hex[:10])
        symbol, action = intent.get("symbol"), intent.get("action")
        agent = intent.get("agent", "ACTIVE")
        magic = int(intent.get("magic", 0))

        self._status(intent, "PENDING")
        try:
            if not self.mt5.is_ready():
                return self._reject(intent, "MT5 disconnected - no orders until reconnect")

            now = self.clock()
            if now < self._market_closed_until.get(symbol, 0):
                return self._reject(intent, "Market closed cooldown active", log_level=logging.DEBUG)

            info = self.mt5.get_symbol_info(symbol)
            if not info:
                return self._reject(intent, "Symbol not found in MT5")
            if getattr(info, "trade_mode", 4) != 4:  # 4 = SYMBOL_TRADE_MODE_FULL
                self._market_closed_until[symbol] = now + MARKET_CLOSED_COOLDOWN_SEC
                return self._reject(intent, f"Symbol not open for new trades (trade_mode={info.trade_mode})")

            tick = self.mt5.get_tick(symbol)
            if not tick:
                return self._reject(intent, "Live tick unavailable")

            digits = int(info.digits)
            step = float(info.volume_step or 0.01)
            volume = max(float(info.volume_min or 0.01),
                         min(float(info.volume_max or 100.0), round(round(float(intent["volume"]) / step) * step, 2)))
            bid, ask = float(tick.bid), float(tick.ask)
            price = ask if action == "BUY" else bid

            # Keep the SL/TP *distances* the strategy chose, re-anchored on the real fill side,
            # and respect the broker's minimum stop distance.
            sl_dist = abs(float(intent["price"]) - float(intent["sl"]))
            tp_dist = abs(float(intent["price"]) - float(intent["tp"]))
            point = float(getattr(info, "point", 0.00001) or 0.00001)
            min_dist = max(float(getattr(info, "trade_stops_level", 0) or 0) * point, ask - bid, 5 * point)
            sl_dist, tp_dist = max(sl_dist, min_dist), max(tp_dist, min_dist)
            if action == "BUY":
                sl, tp = round(price - sl_dist, digits), round(price + tp_dist, digits)
            else:
                sl, tp = round(price + sl_dist, digits), round(price - tp_dist, digits)

            request = {
                "action": C.TRADE_ACTION_DEAL, "symbol": symbol, "volume": volume,
                "type": C.ORDER_TYPE_BUY if action == "BUY" else C.ORDER_TYPE_SELL,
                "price": round(price, digits), "sl": sl, "tp": tp, "deviation": int(self.deviation),
                "magic": magic, "comment": f"{agent[:3]}_{intent['client_order_id']}"[:31],
                "type_time": C.ORDER_TIME_GTC, "type_filling": self.mt5.get_filling_mode(symbol),
            }

            check = self.mt5.order_check(request)
            if check is not None and getattr(check, "retcode", 0) != 0:
                comment = getattr(check, "comment", "preflight rejected")
                if check.retcode == C.TRADE_RETCODE_MARKET_CLOSED or "market closed" in str(comment).lower():
                    self._market_closed_until[symbol] = now + MARKET_CLOSED_COOLDOWN_SEC
                return self._reject(intent, f"Preflight check failed: {comment} (retcode={check.retcode})")

            logger.info(f"[{symbol}] [{agent}] Sending {action} {volume} @ {price} SL {sl} TP {tp}")
            result = self.mt5.order_send(request)
            if not result or result.retcode != C.TRADE_RETCODE_DONE:
                retcode = result.retcode if result else -1
                comment = result.comment if result else f"order_send returned None ({self.mt5.last_error()})"
                if retcode == C.TRADE_RETCODE_MARKET_CLOSED:
                    self._market_closed_until[symbol] = self.clock() + MARKET_CLOSED_COOLDOWN_SEC
                    return self._reject(intent, "Market closed (retcode 10018)")
                return self._reject(intent, f"MT5 retcode {retcode}: {comment}", retcode=retcode)

            ticket = int(result.order or result.deal)
            fill = float(result.price) if result.price else price
            logger.info(f"[{symbol}] [{agent}] FILLED ticket {ticket} {action} {volume} @ {fill}")
            with self.state_store.lock:
                self.state_store.open_positions[ticket] = {
                    "ticket": ticket, "client_order_id": intent["client_order_id"], "symbol": symbol,
                    "action": action, "volume": volume, "price": fill, "price_current": fill,
                    "sl": sl, "tp": tp, "initial_sl": sl, "pnl": 0.0, "magic": magic, "agent": agent,
                    "regime_at_entry": intent.get("regime"), "pattern": intent.get("pattern"),
                    "opened_at": self.clock(), "status": "OPEN",
                }
            self.state_store.record_trade_opened(agent)
            self._status(intent, "FILLED", ticket=ticket, price=fill, volume=volume, sl=sl, tp=tp)
            self.bus.publish(Event(EventType.ORDER_EXECUTED, {
                "client_order_id": intent["client_order_id"], "ticket": ticket, "symbol": symbol,
                "action": action, "volume": volume, "price": fill, "sl": sl, "tp": tp, "agent": agent,
                "status": "OPEN", "timestamp": self.clock()}))
        except Exception as e:
            logger.error(f"[{symbol}] Unexpected exception placing order: {e}", exc_info=True)
            self._reject(intent, f"Exception: {e}")

    # ------------------------------------------------------------------ closing (used by ExitManager / panel)
    def close_position(self, ticket: int, reason: str) -> bool:
        with self.state_store.lock:
            pos = self.state_store.open_positions.get(ticket)
            if pos is not None:
                pos["close_reason"] = reason
        res = self.mt5.close_position(ticket, deviation=self.deviation, comment=reason)
        ok = bool(res and res.retcode == C.TRADE_RETCODE_DONE)
        if ok:
            logger.info(f"Closed ticket {ticket} ({reason}).")
            self._sync_once()  # publish CLOSED immediately
        else:
            logger.error(f"Failed to close ticket {ticket} ({reason}): {getattr(res, 'comment', res)}")
        return ok

    def close_agent_positions(self, agent: str, reason: str) -> int:
        tickets = [p["ticket"] for p in self.state_store.positions_snapshot() if p.get("agent") == agent]
        return sum(1 for t in tickets if self.close_position(t, reason))

    def close_all(self, reason: str) -> int:
        tickets = [p["ticket"] for p in self.state_store.positions_snapshot()]
        return sum(1 for t in tickets if self.close_position(t, reason))

    # ------------------------------------------------------------------ broker sync
    def _sync_loop(self):
        while self.is_running:
            self.record_heartbeat()
            try:
                self.state_store.rollover_if_new_day()
                if self._sync_once() and self.exit_manager is not None:
                    self.exit_manager.manage()
            except Exception as e:
                logger.error(f"Execution sync error: {e}", exc_info=True)
            time.sleep(self.sync_interval)

    def _sync_once(self) -> bool:
        """Refresh balance/positions from the broker. Returns False if the broker can't be queried."""
        if not self.mt5.is_ready():
            return False
        positions = self.mt5.get_positions()
        if positions is None:
            return False
        acc = self.mt5.get_account_info()
        if acc:
            self.state_store.balance = float(acc.get("balance", self.state_store.balance))
            self.state_store.equity = float(acc.get("equity", self.state_store.equity))
            self.state_store.ensure_day_start()

        broker = {p["ticket"]: p for p in positions
                  if not self.magic_to_agent or p.get("magic") in self.magic_to_agent}
        closed = []
        with self.state_store.lock:
            for ticket, pos in self.state_store.open_positions.items():
                bp = broker.get(ticket)
                if bp is not None:
                    pos["profit"], pos["swap"] = float(bp.get("profit", 0.0)), float(bp.get("swap", 0.0))
                    pos["pnl"] = pos["profit"] + pos["swap"]
                    pos["price_current"] = float(bp.get("price_current", pos["price"]) or pos["price"])
                    pos["sl"], pos["tp"] = float(bp.get("sl") or 0.0), float(bp.get("tp") or 0.0)
                else:
                    closed.append(ticket)
            # adopt our positions the bot doesn't know about yet (e.g. filled during a reconnect)
            for ticket, bp in broker.items():
                if ticket not in self.state_store.open_positions and ticket not in self._closed_tickets:
                    self.state_store.open_positions[ticket] = position_from_broker(bp, self.magic_to_agent)
                    logger.warning(f"Adopted untracked broker position {ticket} ({bp.get('symbol')}).")

        for ticket in closed:
            self._finalise_close(ticket)
        return True

    def _finalise_close(self, ticket):
        with self.state_store.lock:
            pos = self.state_store.open_positions.pop(ticket, None)
        if pos is None or ticket in self._closed_tickets:
            return
        self._closed_tickets.add(ticket)

        pnl, close_price = pos.get("pnl", 0.0), pos.get("price_current", pos.get("price"))
        deals = self.mt5.get_position_deals(ticket)
        if deals:
            pnl = round(sum(float(d.profit) + float(d.swap) + float(d.commission) for d in deals), 2)
            outs = [d for d in deals if d.entry == C.DEAL_ENTRY_OUT]
            if outs:
                close_price = float(outs[-1].price)

        reason = pos.get("close_reason") or self._infer_reason(pos, close_price)
        logger.info(f"[{pos['symbol']}] [{pos.get('agent')}] Position {ticket} CLOSED ({reason}). "
                    f"Net P&L ${pnl:.2f} @ {close_price}")
        self.state_store.record_closed_trade(pos["symbol"], pnl)
        self.bus.publish(Event(EventType.ORDER_STATUS, {
            "client_order_id": pos.get("client_order_id"), "ticket": ticket, "symbol": pos["symbol"],
            "action": pos["action"], "volume": pos["volume"], "price": close_price, "sl": pos.get("sl"),
            "tp": pos.get("tp"), "agent": pos.get("agent"), "status": "CLOSED", "pnl": pnl,
            "close_reason": reason, "timestamp": self.clock()}))

    @staticmethod
    def _infer_reason(pos, close_price):
        if not close_price:
            return "BROKER"
        sl, tp = pos.get("sl") or 0.0, pos.get("tp") or 0.0
        tol = max(abs(pos["price"]) * 0.0002, 1e-9)
        if tp and abs(close_price - tp) <= tol:
            return "TAKE_PROFIT"
        if sl and abs(close_price - sl) <= tol:
            entry = pos["price"]
            in_profit = (sl > entry) if pos["action"] == "BUY" else (sl < entry)
            if not in_profit:
                return "STOP_LOSS"
            locked = pos.get("locked_progress")
            return f"PROFIT_LOCK_STOP {locked:.0%}" if locked and locked >= 0.25 else "BREAKEVEN_STOP"
        return "BROKER"
