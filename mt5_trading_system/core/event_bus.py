from enum import Enum, auto
from dataclasses import dataclass
from typing import Any

class EventType(Enum):
    MARKET_DATA = auto()
    FEATURES = auto()
    REGIME_CHANGE = auto()
    TRADE_INTENT = auto()
    ORDER_APPROVED = auto()
    ORDER_REJECTED = auto()
    ORDER_EXECUTED = auto()
    ORDER_FAILED = auto()
    ORDER_STATUS = auto()
    SYSTEM_START = auto()
    SYSTEM_STOP = auto()
    EMERGENCY_KILL = auto()

import time

@dataclass
class Event:
    type: EventType
    payload: Any
    timestamp: float = None

    def __post_init__(self):
        if self.timestamp is None:
            self.timestamp = time.time()
    
class EventBus:
    def __init__(self):
        self._subscribers = {event_type: [] for event_type in EventType}

    def subscribe(self, event_type: EventType, callback):
        if callback not in self._subscribers[event_type]:
            self._subscribers[event_type].append(callback)

    def publish(self, event: Event):
        for callback in self._subscribers[event.type]:
            callback(event)
