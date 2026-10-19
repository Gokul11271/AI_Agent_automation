import logging
import urllib.request
import urllib.parse
import json
import time
from agents.base_agent import BaseAgent
from core.event_bus import EventBus, Event, EventType

logger = logging.getLogger("mt5_agent_system.alert_agent")

class AlertAgent(BaseAgent):
    def __init__(self, event_bus: EventBus, credentials_config: dict):
        super().__init__("AlertAgent", event_bus)
        self.config = credentials_config
        
        # Subscribe to channels
        self.bus.subscribe(EventType.EMERGENCY_KILL, self.handle_emergency_kill)
        self.bus.subscribe(EventType.ORDER_FAILED, self.handle_order_failed)
        self.bus.subscribe(EventType.ORDER_REJECTED, self.handle_order_rejected)
        self.bus.subscribe(EventType.ORDER_STATUS, self.handle_order_status)
        self.bus.subscribe(EventType.SYSTEM_START, self.handle_system_start)
        self.bus.subscribe(EventType.SYSTEM_STOP, self.handle_system_stop)
        self.bus.subscribe(EventType.MARKET_DATA, lambda e: self.record_heartbeat())

    def start(self):
        self.is_running = True
        logger.info("AlertAgent started.")
        self.send_notification("🚀 MT5 Trading Platform initialized and running.", severity="INFO")

    def stop(self):
        self.is_running = False
        logger.info("AlertAgent stopped.")
        
    def send_notification(self, message: str, severity: str = "INFO"):
        self.record_heartbeat()
        prefix = "🚨 [CRITICAL] " if severity == "CRITICAL" else "⚠️ [WARNING] " if severity == "WARNING" else "ℹ️ [INFO] "
        full_message = f"{prefix}{message}"
        
        # 1. Dispatch Telegram Alert if configured
        tg_token = self.config.get('telegram_bot_token')
        tg_chat_id = self.config.get('telegram_chat_id')
        if tg_token and tg_chat_id:
            try:
                url = f"https://api.telegram.org/bot{tg_token}/sendMessage"
                data = urllib.parse.urlencode({"chat_id": tg_chat_id, "text": full_message}).encode("utf-8")
                req = urllib.request.Request(url, data=data, method="POST")
                with urllib.request.urlopen(req, timeout=5) as response:
                    response.read()
                logger.debug("Telegram alert sent successfully.")
            except Exception as e:
                logger.error(f"Failed to dispatch Telegram alert: {e}")

        # 2. Dispatch Discord Webhook if configured
        discord_url = self.config.get('discord_webhook_url')
        if discord_url:
            try:
                headers = {"Content-Type": "application/json", "User-Agent": "MT5TradingSystem/1.0"}
                payload = json.dumps({"content": full_message}).encode("utf-8")
                req = urllib.request.Request(discord_url, data=payload, headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=5) as response:
                    response.read()
                logger.debug("Discord alert sent successfully.")
            except Exception as e:
                logger.error(f"Failed to dispatch Discord alert: {e}")

    def handle_emergency_kill(self, event: Event):
        self.send_notification(f"SYSTEM EMERGENCY SHUTDOWN TRIGGERED! Reason: {event.payload}", severity="CRITICAL")

    def handle_order_failed(self, event: Event):
        self.send_notification(f"Order Execution Failed! Details: {event.payload}", severity="WARNING")

    def handle_order_rejected(self, event: Event):
        reason = event.payload.get('reason', 'Unknown')
        intent = event.payload.get('intent', {})
        self.send_notification(f"Order intent rejected by Risk Engine: {reason} | Symbol: {intent.get('symbol')} | Action: {intent.get('action')}", severity="WARNING")

    def handle_order_status(self, event: Event):
        p = event.payload
        status = p.get('status')
        symbol = p.get('symbol')
        action = p.get('action')
        volume = p.get('volume')
        price = p.get('price')
        
        # Only notify critical order lifecycle states (FILLED, PARTIAL, CLOSED) to avoid notification spam
        if status in ['FILLED', 'PARTIAL', 'CLOSED']:
            msg = f"Order update: {status} | {action} {volume} lots of {symbol} at {price:.5f}"
            if status == 'CLOSED':
                msg += f" | PnL: ${p.get('pnl', 0.0):.2f}"
            self.send_notification(msg, severity="INFO")

    def handle_system_start(self, event: Event):
        # Handled in start() initialization
        pass

    def handle_system_stop(self, event: Event):
        self.send_notification("🛑 MT5 Trading Platform stopped.", severity="INFO")
