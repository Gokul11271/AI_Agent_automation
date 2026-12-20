import logging

from agents.base_agent import BaseAgent
from core.event_bus import EventBus, Event, EventType

logger = logging.getLogger("mt5_agent_system.strategy_agent")


class StrategyAgent(BaseAgent):
    """
    Routes every market-state update to each trading agent (ACTIVE, LAZY) and publishes
    their trade intents. A trader is only asked when:
      * its run-state is RUNNING (web panel Start/Pause/Stop), and
      * the market is open for new entries (24/5 schedule).
    Subscribed after FeatureAgent/RegimeAgent, so the StateStore is already updated
    for this tick when it runs.
    """

    def __init__(self, event_bus: EventBus, state_store, traders: list, control=None, market_hours=None):
        super().__init__("StrategyAgent", event_bus)
        self.state_store = state_store
        self.traders = traders
        self.control = control
        self.market_hours = market_hours
        self.bus.subscribe(EventType.MARKET_DATA, self.process_market_data)

    def start(self):
        self.is_running = True
        logger.info(f"StrategyAgent started with traders: {[t.name for t in self.traders]}")

    def stop(self):
        self.is_running = False
        logger.info("StrategyAgent stopped.")

    def process_market_data(self, event: Event):
        if not self.is_running:
            return
        self.record_heartbeat()
        symbol = event.payload["symbol"]
        state = self.state_store.get_market_state(symbol)
        if state is None:
            return
        if self.market_hours and not self.market_hours.entries_allowed(symbol):
            return
        for trader in self.traders:
            if self.control and not self.control.is_running(trader.name):
                continue
            try:
                intent = trader.analyze(state)
            except Exception as e:
                logger.error(f"[{symbol}] {trader.name} analyze failed: {e}", exc_info=True)
                continue
            if intent:
                intent.setdefault("symbol", symbol)
                intent.setdefault("price_time", state.timestamp)
                self.bus.publish(Event(EventType.TRADE_INTENT, intent))
