import logging
import time
import uuid
import threading
from agents.base_agent import BaseAgent
from core.event_bus import EventBus, Event, EventType

logger = logging.getLogger("mt5_agent_system.execution_agent")

class ExecutionAgent(BaseAgent):
    def __init__(self, event_bus: EventBus, mt5_client, state_store):
        super().__init__("ExecutionAgent", event_bus)
        self.mt5 = mt5_client
        self.state_store = state_store
        self.thread = None
        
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
        volume = intent.get('volume')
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
        if getattr(self.mt5, 'mock_mode', True):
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
            # Real MT5 Terminal Order Placement goes here
            # Since MT5 requires specific structure:
            # result = self.mt5.order_send(...)
            # ...
            pass

    def _resync_loop(self):
        while self.is_running:
            self.record_heartbeat()
            try:
                # Sync logic:
                # Check active positions in self.state_store.open_positions
                # In Mock Mode, we simulate tick updates on the open positions and close them if they hit SL/TP
                if getattr(self.mt5, 'mock_mode', True):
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
                        
                        # Calculate floating PnL
                        # FX contract sizing = 100k
                        contract_size = 100000.0
                        if "XAU" in symbol:
                            contract_size = 100.0
                        elif "NAS" in symbol:
                            contract_size = 10.0
                            
                        point_val = contract_size * pos['volume']
                        
                        if action == 'BUY':
                            pnl = (current_price - pos['price']) * point_val
                            hit_sl = current_price <= sl
                            hit_tp = current_price >= tp
                        else:
                            pnl = (pos['price'] - current_price) * point_val
                            hit_sl = current_price >= sl
                            hit_tp = current_price <= tp
                            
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
                    # In real broker mode, query active positions from MT5
                    # Compare with self.state_store.open_positions and synchronize
                    pass
            except Exception as e:
                logger.error(f"Error in ExecutionAgent resync: {e}")
            time.sleep(1.0)
