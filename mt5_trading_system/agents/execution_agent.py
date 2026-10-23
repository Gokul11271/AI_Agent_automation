import logging
import time
import uuid
import threading
from agents.base_agent import BaseAgent
from core.event_bus import EventBus, Event, EventType

logger = logging.getLogger("mt5_agent_system.execution_agent")

try:
    import MetaTrader5 as mt5
    MT5_AVAILABLE = True
except ImportError:
    MT5_AVAILABLE = False

# MT5 retcode for market closed
_RETCODE_MARKET_CLOSED = 10018
_MARKET_CLOSED_COOLDOWN_SEC = 300  # 5 minutes

class ExecutionAgent(BaseAgent):
    def __init__(self, event_bus: EventBus, mt5_client, state_store, magic_number=123456, deviation=10):
        super().__init__("ExecutionAgent", event_bus)
        self.mt5 = mt5_client
        self.state_store = state_store
        self.magic_number = magic_number
        self.deviation = deviation
        self.thread = None
        # Per-symbol market-closed backoff: symbol -> epoch time when cooldown expires
        self._market_closed_until: dict = {}
        
        self.bus.subscribe(EventType.ORDER_APPROVED, self.execute_order)

    def start(self):
        self.is_running = True
        logger.info("ExecutionAgent starting background resync thread...")
        self.thread = threading.Thread(target=self._resync_loop, daemon=True)
        self.thread.start()
        logger.info("ExecutionAgent started.")

    def stop(self):
        self.is_running = False
        if self.thread:
            self.thread.join(timeout=2.0)
        logger.info("ExecutionAgent stopped.")

    def execute_order(self, event: Event):
        if not self.is_running: return
        self.record_heartbeat()
        intent = event.payload
        
        symbol = intent.get('symbol')
        action = intent.get('action')
        volume = intent.get('volume', 0.01)
        price = intent.get('price')
        sl = intent.get('sl')
        tp = intent.get('tp')
        
        # Generate client order ID if not already present
        client_order_id = intent.get('client_order_id', str(uuid.uuid4())[:8])
        intent['client_order_id'] = client_order_id

        # 1. Transition: PENDING
        logger.info(f"[{symbol}] Order INTENT approved. Status: PENDING execution. ClientID: {client_order_id}")
        self.bus.publish(Event(EventType.ORDER_STATUS, {
            "client_order_id": client_order_id,
            "symbol": symbol,
            "action": action,
            "volume": volume,
            "price": price,
            "sl": sl,
            "tp": tp,
            "status": "PENDING",
            "timestamp": time.time()
        }))

        # Live Execution or Mock Execution
        if getattr(self.mt5, 'mock_mode', True) or not MT5_AVAILABLE:
            # Simulate latency (100ms)
            time.sleep(0.100)
            
            # 2. Transition: FILLED
            logger.info(f"[{symbol}] Mock order filled at {price:.5f}. ClientID: {client_order_id}")
            
            self.bus.publish(Event(EventType.ORDER_STATUS, {
                "client_order_id": client_order_id,
                "symbol": symbol,
                "action": action,
                "volume": volume,
                "price": price,
                "sl": sl,
                "tp": tp,
                "status": "FILLED",
                "timestamp": time.time()
            }))
            
            # Populate StateStore open positions
            self.state_store.open_positions[client_order_id] = {
                "client_order_id": client_order_id,
                "ticket": None,
                "symbol": symbol,
                "action": action,
                "volume": volume,
                "price": price,
                "sl": sl,
                "tp": tp,
                "status": "OPEN",
                "timestamp": time.time(),
                "pnl": 0.0
            }
            
            self.bus.publish(Event(EventType.ORDER_EXECUTED, {
                "client_order_id": client_order_id,
                "symbol": symbol,
                "action": action,
                "volume": volume,
                "price": price,
                "sl": sl,
                "tp": tp,
                "status": "OPEN",
                "timestamp": time.time()
            }))
        else:
            # Live MT5 Broker Execution
            try:
                # --- Pre-flight: Market Closed Cooldown Check ---
                now = time.time()
                closed_until = self._market_closed_until.get(symbol, 0)
                if now < closed_until:
                    remaining = int(closed_until - now)
                    logger.debug(
                        f"[{symbol}] Skipping order — market closed cooldown active "
                        f"({remaining}s remaining). Order dropped silently."
                    )
                    return

                symbol_info = self.mt5.get_symbol_info(symbol)
                if not symbol_info:
                    logger.error(f"[{symbol}] Failed to get symbol info for live execution.")
                    self.bus.publish(Event(EventType.ORDER_STATUS, {
                        "client_order_id": client_order_id,
                        "symbol": symbol,
                        "status": "REJECTED",
                        "reason": "Symbol not found in MT5",
                        "timestamp": time.time()
                    }))
                    return

                # --- Pre-flight: Check symbol trade mode (4 = full access, 2 = close-only, 0 = disabled) ---
                trade_mode = getattr(symbol_info, 'trade_mode', -1)
                if trade_mode not in (4, 2):  # 4=SYMBOL_TRADE_MODE_FULL, 2=SYMBOL_TRADE_MODE_CLOSEONLY
                    logger.warning(
                        f"[{symbol}] Market is NOT tradeable right now "
                        f"(trade_mode={trade_mode}). Setting {_MARKET_CLOSED_COOLDOWN_SEC}s cooldown."
                    )
                    self._market_closed_until[symbol] = now + _MARKET_CLOSED_COOLDOWN_SEC
                    return

                digits = symbol_info.digits
                vol_step = symbol_info.volume_step or 0.01
                vol_min = symbol_info.volume_min or 0.01
                vol_max = symbol_info.volume_max or 100.0

                # Ensure volume adheres to broker step limits
                adj_volume = round(round(float(volume) / vol_step) * vol_step, 2)
                adj_volume = max(vol_min, min(vol_max, adj_volume))

                tick = self.mt5.get_tick(symbol)
                if not tick:
                    logger.error(f"[{symbol}] Failed to fetch live tick for order placement.")
                    self.bus.publish(Event(EventType.ORDER_STATUS, {
                        "client_order_id": client_order_id,
                        "symbol": symbol,
                        "status": "REJECTED",
                        "reason": "Live tick unavailable",
                        "timestamp": time.time()
                    }))
                    return

                order_type = mt5.ORDER_TYPE_BUY if action == 'BUY' else mt5.ORDER_TYPE_SELL
                exec_price = float(tick.ask) if action == 'BUY' else float(tick.bid)
                exec_price = round(exec_price, digits)
                sl_price = round(float(sl), digits) if sl else 0.0
                tp_price = round(float(tp), digits) if tp else 0.0
                filling_mode = self.mt5.get_filling_mode(symbol)

                request = {
                    "action": mt5.TRADE_ACTION_DEAL,
                    "symbol": symbol,
                    "volume": float(adj_volume),
                    "type": order_type,
                    "price": exec_price,
                    "sl": sl_price,
                    "tp": tp_price,
                    "deviation": int(self.deviation),
                    "magic": int(self.magic_number),
                    "comment": f"AGT_{client_order_id}",
                    "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": filling_mode
                }

                logger.info(f"[{symbol}] Sending LIVE MT5 Deal Request: {request}")
                result = self.mt5.order_send(request)

                if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                    actual_price = result.price if result.price > 0 else exec_price
                    ticket = result.order or result.deal
                    logger.info(f"[{symbol}] LIVE MT5 ORDER FILLED! Ticket: {ticket} | Deal: {result.deal} | Price: {actual_price} | ClientID: {client_order_id}")
                    
                    self.bus.publish(Event(EventType.ORDER_STATUS, {
                        "client_order_id": client_order_id,
                        "ticket": ticket,
                        "deal": result.deal,
                        "symbol": symbol,
                        "action": action,
                        "volume": adj_volume,
                        "price": actual_price,
                        "sl": sl_price,
                        "tp": tp_price,
                        "status": "FILLED",
                        "timestamp": time.time()
                    }))

                    self.state_store.open_positions[client_order_id] = {
                        "client_order_id": client_order_id,
                        "ticket": ticket,
                        "deal": result.deal,
                        "symbol": symbol,
                        "action": action,
                        "volume": adj_volume,
                        "price": actual_price,
                        "sl": sl_price,
                        "tp": tp_price,
                        "status": "OPEN",
                        "timestamp": time.time(),
                        "pnl": 0.0
                    }

                    self.bus.publish(Event(EventType.ORDER_EXECUTED, {
                        "client_order_id": client_order_id,
                        "ticket": ticket,
                        "symbol": symbol,
                        "action": action,
                        "volume": adj_volume,
                        "price": actual_price,
                        "sl": sl_price,
                        "tp": tp_price,
                        "status": "OPEN",
                        "timestamp": time.time()
                    }))
                else:
                    err_msg = result.comment if result else f"MT5 error {mt5.last_error()}"
                    retcode = result.retcode if result else -1

                    if retcode == _RETCODE_MARKET_CLOSED:
                        # Suppress repeated logspam — set a backoff and warn once
                        self._market_closed_until[symbol] = time.time() + _MARKET_CLOSED_COOLDOWN_SEC
                        logger.warning(
                            f"[{symbol}] Market closed (Retcode 10018). "
                            f"Suppressing further orders for {_MARKET_CLOSED_COOLDOWN_SEC}s "
                            f"(until ~{time.strftime('%H:%M:%S', time.localtime(self._market_closed_until[symbol]))}). "
                            f"No positions opened."
                        )
                    else:
                        logger.error(f"[{symbol}] LIVE MT5 ORDER REJECTED! Retcode: {retcode} | Message: {err_msg}")
                        self.bus.publish(Event(EventType.ORDER_STATUS, {
                            "client_order_id": client_order_id,
                            "symbol": symbol,
                            "status": "REJECTED",
                            "reason": f"MT5 Retcode {retcode}: {err_msg}",
                            "timestamp": time.time()
                        }))
                        self.bus.publish(Event(EventType.ORDER_FAILED, {
                            "client_order_id": client_order_id,
                            "symbol": symbol,
                            "retcode": retcode,
                            "comment": err_msg
                        }))
            except Exception as e:
                logger.error(f"[{symbol}] Unexpected exception in live order execution: {e}", exc_info=True)
                self.bus.publish(Event(EventType.ORDER_STATUS, {
                    "client_order_id": client_order_id,
                    "symbol": symbol,
                    "status": "REJECTED",
                    "reason": str(e),
                    "timestamp": time.time()
                }))

    def _resync_loop(self):
        while self.is_running:
            self.record_heartbeat()
            try:
                if getattr(self.mt5, 'mock_mode', True) or not MT5_AVAILABLE:
                    # In Mock Mode, simulate tick updates on the open positions and close if SL/TP hit
                    to_remove = []
                    for cid, pos in list(self.state_store.open_positions.items()):
                        symbol = pos['symbol']
                        state = self.state_store.get_market_state(symbol)
                        if not state:
                            continue
                            
                        current_price = state.current_price
                        action = pos['action']
                        sl = pos['sl']
                        tp = pos['tp']
                        
                        contract_size = 100000.0
                        if "XAU" in symbol:
                            contract_size = 100.0
                        elif "NAS" in symbol:
                            contract_size = 10.0
                            
                        point_val = contract_size * pos['volume']
                        
                        if action == 'BUY':
                            pnl = (current_price - pos['price']) * point_val
                            hit_sl = current_price <= sl if sl else False
                            hit_tp = current_price >= tp if tp else False
                        else:
                            pnl = (pos['price'] - current_price) * point_val
                            hit_sl = current_price >= sl if sl else False
                            hit_tp = current_price <= tp if tp else False
                            
                        pos['pnl'] = pnl
                        
                        if hit_sl or hit_tp:
                            reason = "SL" if hit_sl else "TP"
                            logger.info(f"[{symbol}] Position {cid} closed by {reason} at {current_price:.5f}. PnL: ${pnl:.2f}")
                            
                            self.bus.publish(Event(EventType.ORDER_STATUS, {
                                "client_order_id": cid,
                                "symbol": symbol,
                                "action": action,
                                "volume": pos['volume'],
                                "price": current_price,
                                "sl": sl,
                                "tp": tp,
                                "status": "CLOSED",
                                "pnl": pnl,
                                "timestamp": time.time()
                            }))
                            to_remove.append(cid)
                            
                    for cid in to_remove:
                        if cid in self.state_store.open_positions:
                            del self.state_store.open_positions[cid]
                else:
                    # Live Broker Mode: Sync active positions from MT5
                    active_positions = self.mt5.get_positions()
                    mt5_ticket_map = {p['ticket']: p for p in active_positions}
                    
                    # Update real-time account balance & equity
                    acc = self.mt5.get_account_info()
                    if acc and 'balance' in acc:
                        self.state_store.balance = float(acc['balance'])
                    
                    to_remove = []
                    for cid, pos in list(self.state_store.open_positions.items()):
                        ticket = pos.get('ticket')
                        if ticket and ticket in mt5_ticket_map:
                            mt5_pos = mt5_ticket_map[ticket]
                            vol = float(mt5_pos.get('volume', 0.0))
                            # Net floating pnl = gross profit + swap - round-trip commission
                            comm_est = vol * 32.20
                            pos['pnl'] = round(float(mt5_pos.get('profit', 0.0)) + float(mt5_pos.get('swap', 0.0)) - comm_est, 2)
                        elif ticket:
                            # Position was closed in MT5 (hit SL, TP, or closed by broker)
                            if not hasattr(self, '_processed_closed_tickets'):
                                self._processed_closed_tickets = set()

                            deals = mt5.history_deals_get(position=ticket)
                            pnl = pos.get('pnl', 0.0)
                            close_price = pos.get('price', 0.0)
                            if deals:
                                # Sum all deals (entry + exit) to ensure all commissions and swaps are fully captured
                                pnl = round(sum(d.profit + d.swap + d.commission for d in deals), 2)
                                out_deals = [d for d in deals if d.entry == mt5.DEAL_ENTRY_OUT]
                                close_price = out_deals[-1].price if out_deals else deals[-1].price
                            
                            logger.info(f"[{pos['symbol']}] Live MT5 Position {ticket} CLOSED. Final Net PnL: ${pnl:.2f} at {close_price}")
                            
                            self.bus.publish(Event(EventType.ORDER_STATUS, {
                                "client_order_id": cid,
                                "ticket": ticket,
                                "symbol": pos['symbol'],
                                "action": pos['action'],
                                "volume": pos['volume'],
                                "price": close_price,
                                "sl": pos.get('sl'),
                                "tp": pos.get('tp'),
                                "status": "CLOSED",
                                "pnl": pnl,
                                "timestamp": time.time()
                            }))
                            
                            # Update system stats idempotently
                            if ticket not in self._processed_closed_tickets:
                                self._processed_closed_tickets.add(ticket)
                                self.state_store.daily_pnl += pnl
                                if pnl < 0:
                                    self.state_store.consecutive_losses += 1
                                else:
                                    self.state_store.consecutive_losses = 0
                                
                                # Check if daily loss limit was reached
                                max_daily_loss = float(getattr(self.state_store, 'daily_start_balance', self.state_store.balance) or 10000.0) * 0.03
                                if self.state_store.daily_pnl <= -max_daily_loss:
                                    self.state_store.daily_loss_lockout = True
                                    self.state_store.persist_daily_state()
                                    
                            to_remove.append(cid)
                            
                    for cid in to_remove:
                        if cid in self.state_store.open_positions:
                            del self.state_store.open_positions[cid]
            except Exception as e:
                logger.error(f"Error in ExecutionAgent resync: {e}")
            time.sleep(1.0)

