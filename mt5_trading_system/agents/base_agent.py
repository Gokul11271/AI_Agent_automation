import time
from abc import ABC, abstractmethod
from core.event_bus import EventBus

class BaseAgent(ABC):
    def __init__(self, name: str, event_bus: EventBus):
        self.name = name
        self.bus = event_bus
        self.is_running = False
        self.last_heartbeat = time.time()

    def record_heartbeat(self):
        self.last_heartbeat = time.time()

    @abstractmethod
    def start(self):
        pass

    @abstractmethod
    def stop(self):
        pass
