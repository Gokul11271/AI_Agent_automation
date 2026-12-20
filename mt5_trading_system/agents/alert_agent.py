import json
import logging
import queue
import threading
import urllib.parse
import urllib.request

from agents.base_agent import BaseAgent
from core.event_bus import EventBus, Event, EventType

logger = logging.getLogger("mt5_agent_system.alert_agent")


class AlertAgent(BaseAgent):
    """
    Sends Telegram / Discord notifications from a background thread so a slow webhook can
    never stall trading. Notifies on: start/stop, emergency kill, broker order failures,
    fills, closes (with P&L and reason), MT5 disconnect/reconnect and agent run-state changes.
    """

    def __init__(self, event_bus: EventBus, credentials_config: dict):
        super().__init__("AlertAgent", event_bus)
        self.config = credentials_config or {}
        self._queue = queue.Queue(maxsize=500)
        self._worker = None
        self.bus.subscribe(EventType.EMERGENCY_KILL, lambda e: self.notify(f"EMERGENCY SHUTDOWN: {e.payload}", "CRITICAL"))
        self.bus.subscribe(EventType.ORDER_FAILED, lambda e: self.notify(f"Broker rejected order: {e.payload}", "WARNING"))
        self.bus.subscribe(EventType.ORDER_STATUS, self._on_order_status)
        self.bus.subscribe(EventType.SYSTEM_STOP, lambda e: self.notify("Trading platform stopped.", "INFO"))
        self.bus.subscribe(EventType.MARKET_DATA, lambda e: self.record_heartbeat())

    @property
    def enabled(self) -> bool:
        return bool((self.config.get("telegram_bot_token") and self.config.get("telegram_chat_id"))
                    or self.config.get("discord_webhook_url"))

    def start(self):
        self.is_running = True
        self._worker = threading.Thread(target=self._drain, daemon=True, name="alerts")
        self._worker.start()
        logger.info(f"AlertAgent started ({'enabled' if self.enabled else 'no channels configured'}).")
        self.notify("Trading platform started.", "INFO")

    def stop(self):
        self.is_running = False
        logger.info("AlertAgent stopped.")

    # ---------------------------------------------------------------- public hooks
    def notify(self, message: str, severity: str = "INFO"):
        self.record_heartbeat()
        log = logger.critical if severity == "CRITICAL" else logger.warning if severity == "WARNING" else logger.info
        log(f"[ALERT] {message}")
        if not self.enabled:
            return
        prefix = {"CRITICAL": "🚨 [CRITICAL] ", "WARNING": "⚠️ [WARNING] "}.get(severity, "ℹ️ ")
        try:
            self._queue.put_nowait(prefix + message)
        except queue.Full:
            logger.error("Alert queue full; dropping notification.")

    def on_connection_change(self, connected: bool):
        self.notify("MT5 reconnected - trading resumed." if connected
                    else "MT5 DISCONNECTED - no new orders until it reconnects.",
                    "INFO" if connected else "CRITICAL")

    def on_control_change(self, agent, old, new):
        self.notify(f"Agent {agent}: {old} -> {new}", "WARNING" if new != "RUNNING" else "INFO")

    # ---------------------------------------------------------------- internals
    def _on_order_status(self, event: Event):
        p = event.payload
        if not isinstance(p, dict):
            return
        status = p.get("status")
        if status == "FILLED":
            self.notify(f"[{p.get('agent')}] OPEN {p.get('action')} {p.get('volume')} {p.get('symbol')} @ {p.get('price')} "
                        f"SL {p.get('sl')} TP {p.get('tp')}")
        elif status == "CLOSED":
            self.notify(f"[{p.get('agent')}] CLOSED {p.get('symbol')} ({p.get('close_reason')}) "
                        f"P&L ${float(p.get('pnl', 0.0)):+.2f}")

    def _drain(self):
        while True:
            msg = self._queue.get()
            try:
                self._send(msg)
            except Exception as e:
                logger.error(f"Alert dispatch failed: {e}")

    def _send(self, text: str):
        token, chat = self.config.get("telegram_bot_token"), self.config.get("telegram_chat_id")
        if token and chat:
            data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode("utf-8")
            req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data, method="POST")
            with urllib.request.urlopen(req, timeout=10) as r:
                r.read()
        hook = self.config.get("discord_webhook_url")
        if hook:
            req = urllib.request.Request(hook, data=json.dumps({"content": text}).encode("utf-8"), method="POST",
                                         headers={"Content-Type": "application/json", "User-Agent": "MT5TradingSystem/1.0"})
            with urllib.request.urlopen(req, timeout=10) as r:
                r.read()
