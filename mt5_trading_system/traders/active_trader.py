from strategies.patterns.adaptive_controller import AdaptivePatternController
from traders.base import Trader


class ActiveTrader(Trader):
    """
    Continuously adapts to the market: the AdaptivePatternController switches between the
    RANGE / TREND / VOLATILITY patterns as the regime changes (sideways / up / down / volatile).
    """
    name = "ACTIVE"

    def __init__(self, cfg, state_store, mt5_client=None, event_bus=None, risk_config=None, settings=None,
                 clock=None):
        super().__init__(cfg, state_store)
        self.max_concurrent = int(self.cfg.get("max_concurrent_positions", 3))
        self.controller = AdaptivePatternController(
            mt5_client=mt5_client, event_bus=event_bus, magic_number=self.magic, risk_config=risk_config,
            settings=settings, state_store=state_store,
            max_positions_per_symbol=int(self.cfg.get("max_positions_per_symbol", 2)),
            **({"clock": clock} if clock else {}))

    def analyze(self, market_state):
        if self.can_trade(market_state):
            return None
        if len(self.open_positions()) >= self.max_concurrent:
            return None
        intent = self.controller.analyze(market_state, existing_positions=self.open_positions(market_state.symbol))
        return self.tag(intent) if intent else None
