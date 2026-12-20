import time
import unittest

from core.event_bus import EventBus, EventType
from core.supervisor import SupervisorAgent


class Dummy:
    def __init__(self, name, lag):
        self.name, self.last_heartbeat = name, time.time() - lag

    def start(self):
        pass

    def stop(self):
        pass


class TestWatchdog(unittest.TestCase):
    def run_once(self, agents):
        bus = EventBus()
        kills = []
        bus.subscribe(EventType.EMERGENCY_KILL, lambda e: kills.append(e.payload))
        sup = SupervisorAgent(bus, db_path="nonexistent.db")
        for a in agents:
            sup.register_agent(a)
        sup.is_running = True
        orig_sleep = time.sleep
        calls = {"n": 0}

        def fake_sleep(_):
            calls["n"] += 1
            if calls["n"] > 2:
                sup.is_running = False
        time.sleep = fake_sleep
        try:
            sup._watchdog_loop()
        finally:
            time.sleep = orig_sleep
        return kills

    def test_idle_event_agents_do_not_trigger_kill(self):
        # weekend / disconnect: no market data, FeatureAgent idle for 10 minutes, DataAgent alive
        kills = self.run_once([Dummy("DataAgent", 1), Dummy("FeatureAgent", 600), Dummy("RiskAgent", 600),
                               Dummy("ExecutionAgent", 1)])
        self.assertEqual(kills, [])

    def test_frozen_data_thread_triggers_kill(self):
        kills = self.run_once([Dummy("DataAgent", 300), Dummy("ExecutionAgent", 1)])
        self.assertTrue(kills and "DataAgent" in kills[0])


if __name__ == "__main__":
    unittest.main()
