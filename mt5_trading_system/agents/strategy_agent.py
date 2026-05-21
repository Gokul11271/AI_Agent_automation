import logging
from agents.base_agent import BaseAgent
from core.event_bus import EventBus, Event, EventType
from core.state import StateStore, MarketRegime

logger = logging.getLogger("mt5_agent_system.strategy_agent")

class StrategyAgent(BaseAgent):
    def __init__(self, event_bus: EventBus, state_store: StateStore, strategies: dict):
        super().__init__("StrategyAgent", event_bus)
        self.state_store = state_store
        self.strategies = strategies # Mapping of MarketRegime -> Strategy instances
        self.active_strategies = {} # symbol -> Strategy instances
        
        self.bus.subscribe(EventType.REGIME_CHANGE, self.handle_regime_change)
        self.bus.subscribe(EventType.MARKET_DATA, self.process_market_data)

    def start(self):
        self.is_running = True
        logger.info("StrategyAgent started.")

    def stop(self):
        self.is_running = False
        logger.info("StrategyAgent stopped.")

    def handle_regime_change(self, event: Event):
        regime = event.payload['regime']
        symbol = event.payload['symbol']
        
        if regime in self.strategies:
            self.active_strategies[symbol] = self.strategies[regime]
            logger.info(f"[{symbol}] Switching to Strategy: {self.active_strategies[symbol].name}")
        else:
            self.active_strategies[symbol] = None
            if regime == MarketRegime.NEWS:
                logger.info(f"[{symbol}] News Freeze active. All trading strategies disabled.")
            else:
                logger.warning(f"[{symbol}] No strategy mapped for regime {regime}")

    def process_market_data(self, event: Event):
        if not self.is_running: return
        self.record_heartbeat()
        
        symbol = event.payload['symbol']
        active_strategy = self.active_strategies.get(symbol)
        if not active_strategy: return
        
        state = self.state_store.get_market_state(symbol)
        if not state: return
        
        intent = active_strategy.analyze(state)
        if intent:
            if 'symbol' not in intent:
                intent['symbol'] = symbol
            intent['price_time'] = state.timestamp
            self.bus.publish(Event(EventType.TRADE_INTENT, intent))

