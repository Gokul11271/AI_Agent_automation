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
    def __init__(self, event_bus: EventBus):
        self.bus = event_bus
        self.agents = []
        self.is_running = False
        self.lags = []
        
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
        logger.info("Supervisor stopping all agents...")
        self.is_running = False
        self.bus.publish(Event(EventType.SYSTEM_STOP, None))
        for agent in self.agents:
            agent.stop()

    def _watchdog_loop(self):
        time.sleep(5.0) # Grace period at start
        while self.is_running:
            try:
                now = time.time()
                data_agent = next((a for a in self.agents if a.name == "DataAgent"), None)
                data_agent_healthy = False
                
                if data_agent:
                    data_lag = now - data_agent.last_heartbeat
                    if data_lag < 10.0:
                        data_agent_healthy = True
                    else:
                        logger.warning(f"[WATCHDOG] DataAgent heartbeat lag: {data_lag:.1f}s")
                
                for agent in self.agents:
                    if agent.name == "DataAgent":
                        continue
                    lag = now - agent.last_heartbeat
                    if lag > 20.0:
                        if data_agent_healthy:
                            logger.critical(f"[WATCHDOG] Agent {agent.name} is frozen/stuck! Lag: {lag:.1f}s. Triggering Emergency Kill...")
                            self.bus.publish(Event(EventType.EMERGENCY_KILL, f"Stuck agent: {agent.name}"))
                        else:
                            logger.warning(f"[WATCHDOG] Agent {agent.name} heartbeat lag: {lag:.1f}s (DataAgent also stagnant).")
                
                # Log RAM growth, SQLite growth and Event Lag metrics
                db_path = "data/trading_system.db"
                db_size_kb = os.path.getsize(db_path) / 1024.0 if os.path.exists(db_path) else 0.0
                
                ram_mb = 0.0
                if PSUTIL_AVAILABLE:
                    try:
                        process = psutil.Process(os.getpid())
                        ram_mb = process.memory_info().rss / (1024.0 * 1024.0)
                    except Exception:
                        pass
                
                avg_lag = sum(self.lags) / len(self.lags) if self.lags else 0.0
                max_lag = max(self.lags) if self.lags else 0.0
                
                logger.info(f"[HEALTH MONITOR] RAM: {ram_mb:.1f}MB | DB Size: {db_size_kb:.1f}KB | Event Lag Avg: {avg_lag*1000.0:.2f}ms | Max: {max_lag*1000.0:.2f}ms")
            except Exception as e:
                logger.error(f"Error in Supervisor watchdog loop: {e}")
            time.sleep(5.0)

    def handle_kill_switch(self, event: Event):
        logger.critical(f"EMERGENCY KILL SWITCH ACTIVATED! Reason: {event.payload}")
        self.stop_all()
