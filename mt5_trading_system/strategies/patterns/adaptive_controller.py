import logging
import time

from core.event_bus import EventType
from core.state import MarketRegime
from strategies.base_strategy import BaseStrategy
from strategies.patterns.range_grid import RangeGridPattern
from strategies.patterns.trend_grid import TrendGridPattern
from strategies.patterns.volatility_defensive import VolatilityDefensivePattern

logger = logging.getLogger("mt5_agent_system.patterns.adaptive_controller")


class AdaptivePatternController(BaseStrategy):
    """
    Entry engine of the ACTIVE agent. Picks a pattern from the current regime:
        SIDEWAYS             -> RANGE      (two-sided mean reversion inside the channel)
        UPTREND / DOWNTREND  -> TREND      (one-way, with the trend only)
        VOLATILE             -> VOLATILITY (wide spacing, fade only band extremes)
    (NEWS is frozen upstream by the trader router.)

    Exits are NOT handled here: every position carries a broker SL/TP and is managed by
    traders.exit_manager.ExitManager (profit lock, break-even, fast cut). That keeps the
    reward-to-risk the RiskAgent approved identical to what actually happens.

    Entry guardrails:
      * pending orders from the previous pattern are cancelled on a switch
      * max `max_positions_per_symbol` open positions per symbol
      * never add to a symbol whose existing position is losing (no averaging down)
      * re-entry cooldown after a losing close on that symbol
    """

    def __init__(self, mt5_client=None, event_bus=None, magic_number=123456, risk_config=None, settings=None,
                 state_store=None, max_positions_per_symbol=2, clock=time.time):
        super().__init__("AdaptivePatternController")
        self.mt5_client = mt5_client
        self.state_store = state_store
        self.magic_number = magic_number
        self.risk_config = risk_config or {}
        self.settings = settings or {}
        self.max_positions_per_symbol = int(max_positions_per_symbol)
        self.clock = clock

        pat = self.settings.get("adaptive_patterns", {})
        self.patterns = {
            "RANGE": RangeGridPattern(default_gap=float(pat.get("range", {}).get("default_gap", 2.0))),
            "TREND": TrendGridPattern(default_gap=float(pat.get("trend", {}).get("default_gap", 3.0))),
            "VOLATILITY": VolatilityDefensivePattern(wide_gap=float(pat.get("volatility", {}).get("wide_gap", 6.0))),
        }
        self.current_pattern = {}       # symbol -> pattern name
        self.cooldown_until = {}        # symbol -> epoch seconds
        self.loss_cooldown_sec = float(self.risk_config.get("cooldown_minutes_after_loss", 15)) * 60.0

        if event_bus:
            event_bus.subscribe(EventType.ORDER_STATUS, self._handle_order_status)

    # backwards-compatible name used by older tests/tools
    @property
    def basket_cooldown_until(self):
        return self.cooldown_until

    def _handle_order_status(self, event):
        p = event.payload
        if not isinstance(p, dict) or p.get("status") != "CLOSED":
            return
        if p.get("agent") not in (None, "ACTIVE"):
            return
        symbol, pnl = p.get("symbol"), float(p.get("pnl", 0.0))
        if symbol and pnl < 0:
            self.cooldown_until[symbol] = self.clock() + self.loss_cooldown_sec
            logger.warning(f"[{symbol}] ACTIVE loss ${pnl:.2f}: re-entry paused for {self.loss_cooldown_sec / 60:.0f}m.")

    def get_active_pattern_name(self, symbol: str) -> str:
        return self.current_pattern.get(symbol, "RANGE")

    @staticmethod
    def _determine_target_pattern(market_state) -> str:
        if market_state.regime in (MarketRegime.VOLATILE, MarketRegime.NEWS):
            return "VOLATILITY"
        if market_state.regime in (MarketRegime.UPTREND, MarketRegime.DOWNTREND):
            return "TREND"
        return "RANGE"

    def _on_pattern_transition(self, symbol, from_pattern, to_pattern):
        logger.info(f"[PATTERN SWITCH] [{symbol}] {from_pattern or 'INITIAL'} -> {to_pattern}")
        if self.mt5_client:
            try:
                self.mt5_client.cancel_all_pending(symbol=symbol, magic=self.magic_number)
            except Exception as e:
                logger.error(f"[{symbol}] Error cancelling pending orders on transition: {e}")

    def _my_positions(self, symbol):
        if self.state_store is None:
            return []
        return [p for p in self.state_store.positions_snapshot()
                if p.get("symbol") == symbol and p.get("magic") == self.magic_number]

    def analyze(self, market_state, existing_positions=None):
        symbol = market_state.symbol
        target = self._determine_target_pattern(market_state)
        if self.current_pattern.get(symbol) != target:
            self._on_pattern_transition(symbol, self.current_pattern.get(symbol), target)
            self.current_pattern[symbol] = target

        if self.clock() < self.cooldown_until.get(symbol, 0):
            return None

        positions = existing_positions if existing_positions is not None else self._my_positions(symbol)
        if len(positions) >= self.max_positions_per_symbol:
            return None
        if any(float(p.get("pnl", 0.0)) < 0 for p in positions):
            return None  # never average down

        intent = self.patterns[target].analyze(market_state, existing_positions=positions)
        if not intent:
            return None
        intent.update({"adaptive_pattern": target, "symbol": symbol, "price_time": market_state.timestamp,
                       "regime": market_state.regime.name})
        return intent
