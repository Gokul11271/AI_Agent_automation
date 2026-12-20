import time
import logging
import threading
import os
try:
    import psutil
    PSUTIL_AVAILABLE = True
except ImportError:
    PSUTIL_AVAILABLE = False

from core.event_bus import EventBus, Event, EventType

logger = logging.getLogger("mt5_agent_system.supervisor")

class SupervisorAgent:
    def __init__(self, event_bus: EventBus, db_path: str = "data/trading_system.db"):
        self.bus = event_bus
        self.db_path = db_path
        self.agents = []
        self.is_running = False
        self.lags = []
        self.killed = False
        
        self.bus.subscribe(EventType.EMERGENCY_KILL, self.handle_kill_switch)
        self.bus.subscribe(EventType.FEATURES, self.track_event_lag)
        self.bus.subscribe(EventType.REGIME_CHANGE, self.track_event_lag)
        self.bus.subscribe(EventType.ORDER_STATUS, self.track_event_lag)

    def track_event_lag(self, event: Event):
        lag = time.time() - event.timestamp
        self.lags.append(lag)
        if len(self.lags) > 100:
            self.lags.pop(0)

    def register_agent(self, agent):
        self.agents.append(agent)

    def start_all(self):
        logger.info("Supervisor starting all agents...")
        self.is_running = True
        self.bus.publish(Event(EventType.SYSTEM_START, None))
        for agent in self.agents:
            agent.start()
            
        self.watchdog_thread = threading.Thread(target=self._watchdog_loop, daemon=True)
        self.watchdog_thread.start()
        logger.info("Supervisor Watchdog thread started.")

    def stop_all(self):
        if getattr(self, "_stopped", False):
            return
        self._stopped = True
        logger.info("Supervisor stopping all agents...")
        self.is_running = False
        self.bus.publish(Event(EventType.SYSTEM_STOP, None))
        for agent in self.agents:
            agent.stop()

    # Only agents that run their own thread can freeze on their own. Event-driven agents
    # (features, regime, strategy, risk, audit, alerts) run on the DataAgent's thread and are
    # idle whenever no market data flows (disconnect, weekend) - that is not a fault.
    STUCK_AFTER_SEC = {"DataAgent": 120.0, "ExecutionAgent": 90.0}
    SLEEP_GAP_SEC = 30.0          # watchdog loop gap that means the PC was asleep / suspended
    HEALTH_LOG_EVERY_SEC = 60.0

    def _watchdog_loop(self):
        time.sleep(5.0)  # grace period at start
        last_loop = time.time()
        last_health_log = 0.0
        while self.is_running:
            try:
                now = time.time()
                gap = now - last_loop
                last_loop = now
                if gap > self.SLEEP_GAP_SEC:
                    # The whole process was paused (laptop sleep / lid closed). Give threads time to resume.
                    logger.warning(f"[WATCHDOG] Process was suspended for {gap:.0f}s (PC sleep?). "
                                   f"Resuming checks after a grace period.")
                    time.sleep(self.STUCK_AFTER_SEC["ExecutionAgent"] / 3)
                    last_loop = time.time()
                    continue

                for agent in self.agents:
                    limit = self.STUCK_AFTER_SEC.get(agent.name)
                    if limit is None:
                        continue
                    lag = now - agent.last_heartbeat
                    if lag > limit:
                        logger.critical(f"[WATCHDOG] {agent.name} thread frozen for {lag:.0f}s. "
                                        f"Emergency stop (the runner restarts the bot).")
                        self.killed = True
                        self.bus.publish(Event(EventType.EMERGENCY_KILL, f"{agent.name} frozen {lag:.0f}s"))
                        return

                if now - last_health_log >= self.HEALTH_LOG_EVERY_SEC:
                    last_health_log = now
                    db_kb = os.path.getsize(self.db_path) / 1024.0 if os.path.exists(self.db_path) else 0.0
                    ram_mb = 0.0
                    if PSUTIL_AVAILABLE:
                        try:
                            ram_mb = psutil.Process(os.getpid()).memory_info().rss / (1024.0 * 1024.0)
                        except Exception:
                            pass
                    avg = sum(self.lags) / len(self.lags) if self.lags else 0.0
                    mx = max(self.lags) if self.lags else 0.0
                    logger.info(f"[HEALTH MONITOR] RAM: {ram_mb:.1f}MB | DB Size: {db_kb:.1f}KB | "
                                f"Event Lag Avg: {avg * 1000:.2f}ms | Max: {mx * 1000:.2f}ms")
            except Exception as e:
                logger.error(f"Error in Supervisor watchdog loop: {e}")
            time.sleep(5.0)

    def handle_kill_switch(self, event: Event):
        logger.critical(f"EMERGENCY KILL SWITCH ACTIVATED! Reason: {event.payload}")
        self.stop_all()
