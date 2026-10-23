import logging
import time
from strategies.base_strategy import BaseStrategy
from strategies.patterns.range_grid import RangeGridPattern
from strategies.patterns.trend_grid import TrendGridPattern
from strategies.patterns.volatility_defensive import VolatilityDefensivePattern
from core.state import MarketRegime

logger = logging.getLogger("mt5_agent_system.patterns.adaptive_controller")

class AdaptivePatternController(BaseStrategy):
    """
    Master Adaptive Multi-Pattern Controller.
    Dynamically orchestrates:
      - Pattern 1: RANGE (Dual-Side Grid for ADX <= 22 / Sideways)
      - Pattern 2: TREND (One-Way Grid for ADX > 22 / Strong Momentum)
      - Pattern 3: VOLATILITY (Wide-Gap Defensive Grid for ATR Spikes)

    Core Guardrails:
      1. Never Orphan Old Orders: Flushes un-triggered pendings when switching patterns.
      2. Commission-Aware Unified Basket Management:
         - Computes true NET floating PnL (profit + swap - round-trip commissions).
         - Net Profit Target: exits only when net profit clears transaction costs.
         - Net Break-Even Protection: raises stop to Net BE (+profit lock) once net threshold reached.
         - Dynamic Basket Stop: replaces fixed $200 stop with calibrated risk limit.
      3. Exposure & Adverse Pressure Controls:
         - Enforces hard limit on open basket positions (max_basket_positions).
         - Freezes grid expansion when basket is under adverse pressure.
         - Synchronizes grid spacing with live MT5 positions to eliminate stale state.
    """
    def __init__(self, mt5_client=None, event_bus=None, magic_number=123456, risk_config=None, settings=None):
        super().__init__("AdaptivePatternController")
        self.mt5_client = mt5_client
        self.event_bus = event_bus
        self.magic_number = magic_number
        self.risk_config = risk_config or {}
        self.settings = settings or {}

        # Config extraction
        pat_settings = self.settings.get("adaptive_patterns", {})
        range_cfg = pat_settings.get("range", {})
        trend_cfg = pat_settings.get("trend", {})
        vol_cfg = pat_settings.get("volatility", {})

        # Pattern Modules with NET profit targets after commissions
        self.patterns = {
            "RANGE": RangeGridPattern(
                default_gap=float(range_cfg.get("default_gap", 2.0)),
                profit_target=float(range_cfg.get("profit_target", 12.0))
            ),
            "TREND": TrendGridPattern(
                default_gap=float(trend_cfg.get("default_gap", 3.0)),
                profit_target=float(trend_cfg.get("profit_target", 20.0))
            ),
            "VOLATILITY": VolatilityDefensivePattern(
                wide_gap=float(vol_cfg.get("wide_gap", 6.0)),
                profit_target=float(vol_cfg.get("profit_target", 25.0))
            ),
        }

        self.current_pattern = {} # symbol -> "RANGE" | "TREND" | "VOLATILITY"
        self.last_basket_close_time = {}

        # Risk parameters
        self.commission_per_lot_rt = float(self.risk_config.get("commission_per_lot_rt", 32.20))
        self.max_basket_positions = int(self.risk_config.get("max_basket_positions", 2))
        self.max_adverse_drawdown = float(self.risk_config.get("max_adverse_basket_drawdown", 15.0))
        self.max_basket_downside_dollars = float(self.risk_config.get("max_basket_downside_risk_dollars", 60.0))
        self.max_basket_risk_pct = float(self.risk_config.get("max_basket_risk_pct", 0.5))

        # Protective Exits: Break-Even & Trailing Stop
        self.be_trigger_dollars = float(self.risk_config.get("basket_break_even_trigger_dollars", 8.0))
        self.be_lock_dollars = float(self.risk_config.get("basket_break_even_lock_dollars", 1.0))
        self.basket_peak_net = {}    # symbol -> peak net profit observed for current basket
        self.basket_be_active = {}   # symbol -> bool (True when BE has been triggered)

    def get_active_pattern_name(self, symbol: str) -> str:
        return self.current_pattern.get(symbol, "RANGE")

    def _determine_target_pattern(self, market_state) -> str:
        regime = market_state.regime

        if regime in (MarketRegime.VOLATILE, MarketRegime.NEWS):
            return "VOLATILITY"
        elif regime in (MarketRegime.UPTREND, MarketRegime.DOWNTREND):
            return "TREND"
        else:
            return "RANGE"

    def _on_pattern_transition(self, symbol: str, from_pattern: str | None, to_pattern: str):
        """
        Transition Guardrail:
        Cancels un-triggered pending orders from the old pattern to ensure no orphaned orders.
        """
        logger.info(f"[PATTERN SWITCH] [{symbol}] PATTERN TRANSITION: {from_pattern or 'INITIAL'} -> {to_pattern}")
        
        if self.mt5_client:
            try:
                cancelled = self.mt5_client.cancel_all_pending(symbol=symbol, magic=self.magic_number)
                if cancelled:
                    logger.info(f"[{symbol}] Cleaned up {len(cancelled)} orphaned pending orders upon transition to {to_pattern}.")
            except Exception as e:
                logger.error(f"[{symbol}] Error cancelling pending orders on transition: {e}")

    def _manage_unified_basket(self, symbol: str, profit_target: float):
        """
        Unified Position Management with Net Accounting & Protective Exits:
        1. Calculates true NET floating PnL (gross price PnL + swap - round-trip commissions).
        2. Net Profit Target: closes basket when true net profit >= profit_target.
        3. Dynamic Downside Stop: Percentage-based / calibrated dollar stop (e.g. $60 max loss vs $200).
        4. Net Break-Even Protection: Once basket net profit reaches be_trigger_dollars,
           raises stop to secure net break-even (+be_lock_dollars net gain).
        """
        if not self.mt5_client:
            return

        try:
            basket = self.mt5_client.get_basket_details(
                symbol=symbol,
                magic=self.magic_number,
                commission_per_lot_rt=self.commission_per_lot_rt
            )
            count = basket["count"]
            if count == 0:
                self.basket_peak_net[symbol] = 0.0
                self.basket_be_active[symbol] = False
                return

            net_pnl = basket["net_profit"]
            gross_pnl = basket["gross_profit"]
            total_vol = basket["total_volume"]

            # Track peak net profit
            current_peak = max(self.basket_peak_net.get(symbol, 0.0), net_pnl)
            self.basket_peak_net[symbol] = current_peak

            # Check for Break-Even activation
            if current_peak >= self.be_trigger_dollars:
                if not self.basket_be_active.get(symbol, False):
                    self.basket_be_active[symbol] = True
                    logger.info(
                        f"[BREAK-EVEN ARMED] [{symbol}] Peak Net PnL reached ${current_peak:.2f} "
                        f"(>= ${self.be_trigger_dollars:.2f} trigger). Stop raised to Net BE (+${self.be_lock_dollars:.2f})."
                    )

            # Determine dynamic downside stop (equity percentage capped by dollar ceiling)
            acc = self.mt5_client.get_account_info()
            equity = float(acc.get("equity", 10000.0)) if acc else 10000.0
            pct_stop = equity * (self.max_basket_risk_pct / 100.0)
            max_loss_target = min(self.max_basket_downside_dollars, pct_stop) if pct_stop > 0 else self.max_basket_downside_dollars

            # Exit Conditions
            hit_target = net_pnl >= profit_target
            hit_be_stop = self.basket_be_active.get(symbol, False) and (net_pnl <= self.be_lock_dollars)
            hit_hard_stop = (not self.basket_be_active.get(symbol, False)) and (net_pnl <= -abs(max_loss_target))

            if hit_target or hit_be_stop or hit_hard_stop:
                now = time.time()
                last_close = self.last_basket_close_time.get(symbol, 0)
                if now - last_close > 3.0: # 3 second debounce
                    if hit_target:
                        reason_str = f"NET PROFIT TARGET HIT (+${net_pnl:.2f} >= +${profit_target:.2f})"
                    elif hit_be_stop:
                        reason_str = f"NET BREAK-EVEN STOP HIT (+${net_pnl:.2f} <= +${self.be_lock_dollars:.2f} locked, Peak: +${current_peak:.2f})"
                    else:
                        reason_str = f"DYNAMIC DOWNSIDE STOP HIT (-${abs(net_pnl):.2f} <= -${abs(max_loss_target):.2f})"

                    logger.info(
                        f"[BASKET EXIT] [{symbol}] {reason_str} | Gross: ${gross_pnl:.2f}, "
                        f"Comm: -${basket['estimated_commission']:.2f}, Lots: {total_vol:.2f}, Positions: {count}"
                    )
                    closed = self.mt5_client.close_all_positions(symbol=symbol, magic=self.magic_number)
                    self.last_basket_close_time[symbol] = now
                    self.basket_peak_net[symbol] = 0.0
                    self.basket_be_active[symbol] = False
                    logger.info(f"[{symbol}] Basket closed: {len(closed)} positions liquidated.")
        except Exception as e:
            logger.error(f"[{symbol}] Error in unified basket management: {e}")

    def analyze(self, market_state) -> dict | None:
        symbol = market_state.symbol
        target_pattern = self._determine_target_pattern(market_state)
        current = self.current_pattern.get(symbol)

        # Check for Pattern Switch
        if current != target_pattern:
            self._on_pattern_transition(symbol, current, target_pattern)
            self.current_pattern[symbol] = target_pattern

        active_module = self.patterns.get(target_pattern)
        if not active_module:
            return None

        # 1. Run Unified Position Management (Aggregate Net Profit Target / Break-Even / Dynamic Stop)
        self._manage_unified_basket(symbol, active_module.profit_target)

        # 2. Check Basket Exposure & Pressure Guardrails before allowing new entries
        if self.mt5_client:
            basket = self.mt5_client.get_basket_details(
                symbol=symbol,
                magic=self.magic_number,
                commission_per_lot_rt=self.commission_per_lot_rt
            )
            # Priority 1a: Hard limit on open positions per symbol
            if basket["count"] >= self.max_basket_positions:
                return None

            # Priority 1b: Adverse basket pressure filter
            if basket["count"] > 0 and basket["net_profit"] <= -abs(self.max_adverse_drawdown):
                logger.info(
                    f"[{symbol}] Basket under adverse pressure (Net PnL: ${basket['net_profit']:.2f} "
                    f"<= -${abs(self.max_adverse_drawdown):.2f}). Grid expansion frozen."
                )
                return None

            existing_positions = basket["positions"]
        else:
            existing_positions = []

        # 3. Route Execution to the active pattern module, passing live positions to avoid stale grid state
        intent = active_module.analyze(market_state, existing_positions=existing_positions)
        if intent:
            intent["adaptive_pattern"] = target_pattern
            intent["symbol"] = symbol
            intent["price_time"] = market_state.timestamp

        return intent
