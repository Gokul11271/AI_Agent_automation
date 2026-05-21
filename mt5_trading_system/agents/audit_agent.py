import logging
import time
from agents.base_agent import BaseAgent
from core.event_bus import EventBus, Event, EventType
from utils.db_logger import DBLogger

logger = logging.getLogger("mt5_agent_system.audit_agent")

class AuditAgent(BaseAgent):
    def __init__(self, event_bus: EventBus, db_path="data/trading_system.db", pg_config=None):
        super().__init__("AuditAgent", event_bus)
        self.db_logger = DBLogger(db_path, pg_config=pg_config)
        self.order_id_map = {}
        
        # Listen to everything for logging/DB insertion
        for event_type in EventType:
            self.bus.subscribe(event_type, self.process_and_log_event)

    def start(self):
        self.is_running = True
        logger.info("AuditAgent started.")

    def stop(self):
        self.is_running = False
        logger.info("AuditAgent stopped.")

    def process_and_log_event(self, event: Event):
        if not self.is_running: return
        self.record_heartbeat()
        
        # Filter out noisy events like MARKET_DATA from console debug logs
        if event.type not in [EventType.MARKET_DATA]:
            logger.debug(f"[AUDIT] Event: {event.type.name} | Payload: {event.payload}")

        try:
            if event.type == EventType.FEATURES:
                p = event.payload
                self.db_logger.log_features(
                    timestamp=p['tick_time'],
                    symbol=p['symbol'],
                    ema20=p['ema20'],
                    ema50=p['ema50'],
                    ema200=p['ema200'],
                    atr=p['atr'],
                    rsi=p['rsi'],
                    adx=p['adx'],
                    macd=p['macd'],
                    spread=p['spread'],
                    is_consolidating=p['is_consolidating']
                )
            elif event.type == EventType.REGIME_CHANGE:
                p = event.payload
                self.db_logger.log_regime(
                    timestamp=time.time(),
                    symbol=p['symbol'],
                    regime=p['regime'].name
                )
            elif event.type == EventType.ORDER_EXECUTED:
                p = event.payload
                if isinstance(p, dict):
                    self.db_logger.log_trade(
                        symbol=p.get('symbol'),
                        action=p.get('action'),
                        volume=p.get('volume'),
                        price=p.get('price'),
                        sl=p.get('sl'),
                        tp=p.get('tp'),
                        pnl=p.get('pnl', 0.0),
                        status=p.get('status', 'CLOSED'),
                        timestamp=p.get('timestamp', time.time())
                    )
            elif event.type == EventType.ORDER_REJECTED:
                p = event.payload
                reason = p.get('reason', 'Unknown reason')
                intent = p.get('intent', {})
                symbol = intent.get('symbol', 'Unknown') if isinstance(intent, dict) else 'Unknown'
                self.db_logger.log_error(
                    component="RiskAgent",
                    message=f"Order rejected for {symbol}: {reason}"
                )
            elif event.type == EventType.ORDER_FAILED:
                p = event.payload
                self.db_logger.log_error(
                    component="ExecutionAgent",
                    message=f"Order execution failed: {p}"
                )
            elif event.type == EventType.ORDER_STATUS:
                p = event.payload
                cid = p.get('client_order_id')
                status = p.get('status')
                symbol = p.get('symbol')
                action = p.get('action')
                if status == 'PENDING':
                    db_id = self.db_logger.log_trade(
                        symbol=symbol,
                        action=action,
                        volume=p.get('volume'),
                        price=p.get('price'),
                        sl=p.get('sl'),
                        tp=p.get('tp'),
                        pnl=0.0,
                        status='PENDING',
                        timestamp=p.get('timestamp', time.time())
                    )
                    if db_id is not None:
                        self.order_id_map[cid] = db_id
                elif status == 'FILLED':
                    db_id = self.order_id_map.get(cid)
                    if db_id is not None:
                        self.db_logger.update_trade_status_by_id(db_id, 'OPEN')
                elif status == 'PARTIAL':
                    db_id = self.order_id_map.get(cid)
                    filled_volume = p.get('volume', 0.0)
                    if db_id is not None:
                        self.db_logger.reconcile_partial_fill_by_id(db_id, filled_volume)
                elif status == 'CANCELLED':
                    db_id = self.order_id_map.get(cid)
                    if db_id is not None:
                        # Check current trade status from DB before marking CANCELLED
                        curr_status = None
                        try:
                            with self.db_logger.get_connection() as conn:
                                cursor = conn.cursor()
                                cursor.execute("SELECT status FROM trades WHERE id = ?", (db_id,))
                                row = cursor.fetchone()
                                if row:
                                    curr_status = row[0]
                        except Exception as db_err:
                            logger.error(f"Error checking status for cancel: {db_err}")
                        
                        if curr_status != 'OPEN':
                            self.db_logger.update_trade_status_by_id(db_id, 'CANCELLED')
                            self.order_id_map.pop(cid, None)
                elif status == 'CLOSED':
                    db_id = self.order_id_map.get(cid)
                    pnl = p.get('pnl', 0.0)
                    if db_id is not None:
                        self.db_logger.update_trade_status_by_id(db_id, 'CLOSED', pnl=pnl)
                        self.order_id_map.pop(cid, None)
                elif status == 'REJECTED':
                    db_id = self.order_id_map.get(cid)
                    if db_id is not None:
                        self.db_logger.update_trade_status_by_id(db_id, 'REJECTED')
                        self.order_id_map.pop(cid, None)
        except Exception as e:
            logger.error(f"Error in process_and_log_event: {e}")

