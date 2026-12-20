import logging
import time

from agents.base_agent import BaseAgent
from core.event_bus import EventBus, Event, EventType
from utils.db_logger import DBLogger

logger = logging.getLogger("mt5_agent_system.audit_agent")


def _guard(fn):
    """Skip when stopped, heartbeat, and never let a DB error break the event bus."""
    def wrapper(self, event: Event):
        if not self.is_running:
            return
        self.record_heartbeat()
        try:
            fn(self, event)
        except Exception as e:
            logger.error(f"Audit {fn.__name__} failed: {e}")
    return wrapper


class AuditAgent(BaseAgent):
    """
    Persists the trade lifecycle and diagnostics. Exactly ONE trades row per order,
    keyed by client_order_id (stored in the DB, so it survives restarts):

        ORDER_STATUS PENDING  -> insert row
        ORDER_STATUS FILLED   -> row OPEN (+ticket, fill price)
        ORDER_STATUS REJECTED -> row REJECTED (+reason)
        ORDER_STATUS CLOSED   -> row CLOSED (+pnl, close price, close reason)
    """

    FEATURE_LOG_INTERVAL_SEC = 60.0

    def __init__(self, event_bus: EventBus, db_path="data/trading_system.db", pg_config=None, db_logger=None):
        super().__init__("AuditAgent", event_bus)
        self.db_logger = db_logger or DBLogger(db_path, pg_config=pg_config)
        self._last_feature_log = {}
        self.bus.subscribe(EventType.MARKET_DATA, lambda e: self.record_heartbeat())
        self.bus.subscribe(EventType.FEATURES, self._on_features)
        self.bus.subscribe(EventType.REGIME_CHANGE, self._on_regime)
        self.bus.subscribe(EventType.ORDER_STATUS, self._on_order_status)
        self.bus.subscribe(EventType.ORDER_REJECTED, self._on_risk_reject)
        self.bus.subscribe(EventType.ORDER_FAILED, self._on_order_failed)

    def start(self):
        self.is_running = True
        logger.info("AuditAgent started.")

    def stop(self):
        self.is_running = False
        logger.info("AuditAgent stopped.")

    @_guard
    def _on_features(self, event: Event):
        p = event.payload
        now = time.time()
        if now - self._last_feature_log.get(p["symbol"], 0.0) < self.FEATURE_LOG_INTERVAL_SEC:
            return
        self._last_feature_log[p["symbol"]] = now
        self.db_logger.log_features(
            timestamp=p["tick_time"], symbol=p["symbol"], ema20=p["ema20"], ema50=p["ema50"],
            ema200=p["ema200"], atr=p["atr"], rsi=p["rsi"], adx=p["adx"], macd=p["macd"],
            spread=p["spread"], is_consolidating=p["is_consolidating"])

    @_guard
    def _on_regime(self, event: Event):
        p = event.payload
        self.db_logger.log_regime(timestamp=time.time(), symbol=p["symbol"], regime=p["regime"].name)

    @_guard
    def _on_risk_reject(self, event: Event):
        p = event.payload
        intent = p.get("intent", {}) if isinstance(p, dict) else {}
        self.db_logger.log_error(
            component=f"RiskAgent/{intent.get('agent', '?')}",
            message=f"Order rejected for {intent.get('symbol', '?')}: {p.get('reason', 'Unknown reason')}")

    @_guard
    def _on_order_failed(self, event: Event):
        self.db_logger.log_error(component="ExecutionAgent", message=f"Order execution failed: {event.payload}")

    @_guard
    def _on_order_status(self, event: Event):
        p = event.payload
        if not isinstance(p, dict):
            return
        status = p.get("status")
        coid = p.get("client_order_id")
        if status == "PENDING":
            self.db_logger.log_trade(
                symbol=p.get("symbol"), action=p.get("action"), volume=p.get("volume"), price=p.get("price"),
                sl=p.get("sl"), tp=p.get("tp"), pnl=0.0, status="PENDING",
                timestamp=p.get("timestamp", time.time()), mode=p.get("agent", "ACTIVE"),
                client_order_id=coid, agent=p.get("agent"))
        elif status == "FILLED":
            self.db_logger.mark_filled(coid, p.get("ticket"), p.get("price"), p.get("volume"), p.get("sl"), p.get("tp"))
        elif status == "REJECTED":
            self.db_logger.mark_rejected(coid, p.get("reason", ""))
        elif status == "CLOSED":
            self.db_logger.mark_closed(
                pnl=p.get("pnl", 0.0), close_price=p.get("price"), close_reason=p.get("close_reason"),
                client_order_id=coid, ticket=p.get("ticket"), close_time=p.get("timestamp"))
