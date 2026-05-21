from abc import ABC, abstractmethod
from typing import Optional

class BaseStrategy(ABC):
    def __init__(self, name: str):
        self.name = name

    @abstractmethod
    def analyze(self, market_state) -> Optional[dict]:
        """
        Analyzes the current market state and returns a Trade Intent 
        dictionary if trading conditions are met. Otherwise returns None.
        """
        pass
