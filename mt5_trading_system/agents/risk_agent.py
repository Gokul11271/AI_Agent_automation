import logging
import math
import time

from agents.base_agent import BaseAgent
from core.event_bus import EventBus, Event, EventType
from core.recovery_manager import RecoveryManager
from core.state import StateStore, MarketRegime
from utils.symbols import classify_symbol, pick, usd_direction, METAL, ENERGY, INDEX, CRYPTO, FX_JPY

logger = logging.getLogger("mt5_agent_system.risk_agent")

# Offline/fallback contract specs per asset class (used only when the broker can't be asked).
_FALLBACK_SPECS = {
    "FX": dict(tick_size=0.00001, tick_value=1.0, contract_size=100000.0, point=0.00001, digits=5),
    FX_JPY: dict(tick_size=0.001, tick_value=0.67, contract_size=100000.0, point=0.001, digits=3),
    METAL: dict(tick_size=0.01, tick_value=1.0, contract_size=100.0, point=0.01, digits=2),
    ENERGY: dict(tick_size=0.01, tick_value=10.0, contract_size=1000.0, point=0.01, digits=2),
    INDEX: dict(tick_size=0.1, tick_value=0.1, contract_size=1.0, point=0.1, digits=1),
    CRYPTO: dict(tick_size=0.01, tick_value=0.01, contract_size=1.0, point=0.01, digits=2),
}
_DEFAULT_SPREAD_LIMITS = {"FX": 20, "FX_JPY": 25, "METAL": 40, "ENERGY": 50, "INDEX": 250, "CRYPTO": 5000}


class RiskAgent(BaseAgent):
    """
    Gatekeeper between trade intents and the broker. Checks, in order:
      0. agent run-state (panel) and market hours
      1. intent sanity (prices, SL/entry/TP ordering)
      2. reward-to-risk >= the agent's min_rr
      3. cooldowns (loss, volatility spike, regime change)
      4. daily loss limit (realized + floating)
      5. consecutive-loss circuit breakers (per symbol and portfolio)
      6. spread (limit per asset class)
      7. position size from the agent's risk % and the SL distance
      8. per-symbol exposure, portfolio risk and USD-direction correlation
      9. costs (commission + spread + slippage) vs expected value
    """

    def __init__(self, event_bus: EventBus, risk_config: dict, state_store: StateStore, mt5_client=None,
                 control=None, market_hours=None, db_path=None):
        super().__init__("RiskAgent", event_bus)
        self.risk_config = risk_config or {}
        self.state_store = state_store
        self.mt5_client = mt5_client
        self.control = control
        self.market_hours = market_hours

        self.last_loss_time = {}
        self.last_vol_spike_time = {}
        self.last_regime_change_time = {}
        self.symbol_consecutive_losses = {}
        self._last_signal_reject = {}
        self._signal_reject_cooldown = float(self.risk_config.get("signal_reject_cooldown_sec", 60.0))

        self.recovery_mgr = RecoveryManager(
            initial_balance=getattr(state_store, "balance", 100_000.0) or 100_000.0,
            db_path=db_path or getattr(state_store, "db_path", "data/trading_system.db"),
            commission_per_lot=float(self.risk_config.get("commission_per_lot_rt", 32.0)),
            min_rr_after_cost=float(self.risk_config.get("min_rr_after_cost", 1.0)),
            slippage_pct_of_sl=float(self.risk_config.get("slippage_pct_of_sl", 0.05)),
        )

        self.bus.subscribe(EventType.TRADE_INTENT, self.evaluate_intent)
        self.bus.subscribe(EventType.ORDER_STATUS, self.handle_order_status)
        self.bus.subscribe(EventType.REGIME_CHANGE, self.handle_regime_change)
        self.bus.subscribe(EventType.MARKET_DATA, lambda e: self.record_heartbeat())

    def start(self):
        self.is_running = True
        logger.info("RiskAgent started.")

    def stop(self):
        self.is_running = False
        logger.info("RiskAgent stopped.")

    def reset_counters(self):
        """Circuit-breaker reset from the panel: clears this agent's loss streaks and loss cooldowns."""
        self.symbol_consecutive_losses.clear()
        self.last_loss_time.clear()

    # ------------------------------------------------------------------ broker helpers
    def _is_live(self):
        return bool(self.mt5_client) and not getattr(self.mt5_client, "mock_mode", True)

    def _get_broker_symbol_specs(self, symbol: str) -> dict:
        info = None
        if self.mt5_client is not None:
            try:
                info = self.mt5_client.get_symbol_info(symbol)
            except Exception as e:
                logger.warning(f"[{symbol}] symbol info query failed: {e}")
        cls = classify_symbol(symbol)
        fb = _FALLBACK_SPECS.get(cls, _FALLBACK_SPECS["FX"])
        if info is None or not hasattr(info, "trade_tick_size"):
            return dict(fb, volume_min=0.01, volume_max=50.0, volume_step=0.01)

        def pos(v, d):
            try:
                return float(v) if float(v) > 0 else d
            except (TypeError, ValueError):
                return d
        return {
            "tick_size": pos(info.trade_tick_size, fb["tick_size"]),
            "tick_value": pos(info.trade_tick_value, fb["tick_value"]),
            "contract_size": pos(info.trade_contract_size, fb["contract_size"]),
            "volume_min": pos(info.volume_min, 0.01),
            "volume_max": pos(info.volume_max, 50.0),
            "volume_step": pos(info.volume_step, 0.01),
            "point": pos(info.point, fb["point"]),
            "digits": int(pos(info.digits, fb["digits"])),
        }

    def _calc_loss_amount(self, symbol, action, volume, open_price, sl_price, specs) -> float:
        """Money lost if price goes from open to SL with `volume` lots."""
        if abs(open_price - sl_price) <= 0 or volume <= 0:
            return 0.0
        if self.mt5_client is not None:
            try:
                v = self.mt5_client.calc_profit(action, symbol, volume, open_price, sl_price)
                if v is not None and not math.isnan(v) and v != 0:
                    return abs(float(v))
            except Exception:
                pass
        ticks = abs(open_price - sl_price) / specs["tick_size"]
        return ticks * specs["tick_value"] * volume

    # ------------------------------------------------------------------ main gate
    def evaluate_intent(self, event: Event):
        if not self.is_running:
            return
        self.record_heartbeat()
        intent = event.payload
        try:
            approved, reason = self._evaluate(intent)
        except Exception as e:
            logger.error(f"Risk evaluation crashed for {intent.get('symbol')}: {e}", exc_info=True)
            approved, reason = False, f"Risk evaluation error: {e}"
        if approved:
            self._last_signal_reject.pop((intent.get("agent"), intent.get("symbol")), None)
            logger.info(f"[{intent.get('symbol')}] [{intent.get('agent')}] APPROVED {intent.get('action')} "
                        f"{intent.get('volume')} lots (SL {intent.get('sl'):.5f} TP {intent.get('tp'):.5f})")
            self.bus.publish(Event(EventType.ORDER_APPROVED, intent))
        else:
            self._publish_reject(intent, reason)

    def _publish_reject(self, intent, reason):
        key = (intent.get("agent"), intent.get("symbol"))
        now = time.time()
        last_t, last_reason = self._last_signal_reject.get(key, (0, ""))
        if reason[:40] == last_reason and now - last_t < self._signal_reject_cooldown:
            logger.debug(f"[{key}] duplicate rejection suppressed: {reason}")
            return
        self._last_signal_reject[key] = (now, reason[:40])
        logger.warning(f"[{intent.get('symbol')}] [{intent.get('agent')}] REJECTED: {reason}")
        self.bus.publish(Event(EventType.ORDER_REJECTED, {"intent": intent, "reason": reason}))

    def _evaluate(self, intent) -> tuple[bool, str]:
        cfg = self.risk_config
        symbol, action = intent.get("symbol"), intent.get("action")
        price, sl, tp = intent.get("price"), intent.get("sl"), intent.get("tp")
        spread = float(intent.get("spread", 0.0) or 0.0)
        agent = intent.get("agent", "ACTIVE")
        now = time.time() if self._is_live() else float(intent.get("price_time", time.time()))

        # 0. run-state & market hours
        if self.control is not None and not self.control.is_running(agent):
            return False, f"Agent {agent} is {self.control.get_state(agent)}"
        if self.market_hours is not None and not self.market_hours.entries_allowed(symbol):
            return False, "Market closed for new entries (24/5 schedule)"

        # 1. sanity
        if not symbol or action not in ("BUY", "SELL"):
            return False, f"Invalid order parameters (symbol={symbol}, action={action})"
        for name, v in (("price", price), ("sl", sl), ("tp", tp)):
            if v is None or not isinstance(v, (int, float)) or math.isnan(v) or math.isinf(v) or v <= 0:
                return False, f"Invalid {name} price value: {v}"
        if action == "BUY" and not (sl < price < tp):
            return False, f"Invalid BUY price hierarchy: SL ({sl}) must be < entry ({price}) < TP ({tp})"
        if action == "SELL" and not (tp < price < sl):
            return False, f"Invalid SELL price hierarchy: TP ({tp}) must be < entry ({price}) < SL ({sl})"
        sl_dist, tp_dist = abs(price - sl), abs(price - tp)

        # 2. reward-to-risk
        min_rr = float(intent.get("min_rr", cfg.get("min_reward_to_risk_ratio", 1.5)))
        rr = tp_dist / sl_dist
        if rr < min_rr - 1e-9:
            return False, f"Reward-to-risk ratio {rr:.2f} is below minimum required {min_rr:.2f}"

        # 3. cooldowns
        loss_cd = float(cfg.get("cooldown_minutes_after_loss", 15)) * 60.0
        if symbol in self.last_loss_time and now - self.last_loss_time[symbol] < loss_cd:
            return False, f"Loss cooldown active ({loss_cd - (now - self.last_loss_time[symbol]):.0f}s remaining)"
        if symbol in self.last_vol_spike_time and now - self.last_vol_spike_time[symbol] < 300:
            return False, f"Volatility spike cooldown active ({300 - (now - self.last_vol_spike_time[symbol]):.0f}s remaining)"
        if symbol in self.last_regime_change_time and now - self.last_regime_change_time[symbol] < 180:
            return False, f"Regime change cooldown active ({180 - (now - self.last_regime_change_time[symbol]):.0f}s remaining)"

        # 4. daily loss
        if self.state_store.daily_loss_lockout:
            return False, "Daily loss lockout active. Trading halted until next UTC day."
        max_daily = float(cfg.get("max_daily_loss_pct", 3.0))
        daily = self.state_store.get_daily_loss_pct(include_floating=cfg.get("include_floating_in_daily_loss", True))
        if daily >= max_daily:
            self.state_store.daily_loss_lockout = True
            self.state_store.persist_daily_state()
            return False, f"Max Daily Loss reached ({daily:.2f}% >= {max_daily:.2f}% limit)"

        # 5. loss streaks
        streak_cd = float(cfg.get("consecutive_loss_cooldown_min", 30.0)) * 60.0
        max_sym = int(cfg.get("max_symbol_consecutive_losses", 2))
        if self.symbol_consecutive_losses.get(symbol, 0) >= max_sym:
            last = self.last_loss_time.get(symbol, 0)
            if last and now - last < streak_cd:
                return False, (f"Per-symbol consecutive losses limit reached for {symbol} "
                               f"({self.symbol_consecutive_losses[symbol]} >= {max_sym}, "
                               f"{int(streak_cd - (now - last))}s cooldown remaining)")
            self.symbol_consecutive_losses[symbol] = 0
        max_port = int(cfg.get("max_consecutive_losses", 3))
        if self.state_store.consecutive_losses >= max_port:
            last = max(self.last_loss_time.values()) if self.last_loss_time else 0
            if last and now - last < streak_cd:
                return False, (f"Consecutive losses limit reached ({self.state_store.consecutive_losses} >= {max_port}, "
                               f"{int(streak_cd - (now - last))}s cooldown remaining)")
            self.state_store.consecutive_losses = 0

        # 6. spread
        specs = self._get_broker_symbol_specs(symbol)
        limits = dict(_DEFAULT_SPREAD_LIMITS)
        # legacy flat keys (older configs) still apply when the per-class table is absent
        for key, classes in (("max_spread_points", ("FX", "FX_JPY", "ENERGY")),
                             ("max_gold_spread_points", ("METAL",)), ("max_index_spread_points", ("INDEX",))):
            if key in cfg:
                limits.update({c: cfg[key] for c in classes})
        limits.update(cfg.get("spread_limits_points", {}) or {})
        limit = float(pick(symbol, limits, 30))
        spread_pts = spread / specs["point"]
        if spread_pts > limit:
            return False, f"Spread too wide ({spread_pts:.1f} points > {limit:.0f} limit for {classify_symbol(symbol)})"

        # 7. sizing
        baseline = self.state_store.daily_start_balance or self.state_store.balance
        risk_pct = float(intent.get("risk_pct", cfg.get("max_risk_per_trade_pct", 0.25)))
        target_risk = baseline * risk_pct / 100.0
        loss_1lot = self._calc_loss_amount(symbol, action, 1.0, price, sl, specs)
        if loss_1lot <= 0:
            return False, "Cannot compute monetary loss for sizing"
        step = specs["volume_step"]
        volume = round(math.floor((target_risk / loss_1lot) / step + 1e-9) * step, 4)
        if volume < specs["volume_min"]:
            return False, (f"Calculated volume {volume} below broker minimum {specs['volume_min']} "
                           f"(risk ${target_risk:.2f} vs ${loss_1lot:.2f}/lot at SL)")
        volume = min(volume, specs["volume_max"], float(cfg.get("max_order_volume", 1.0)))

        # 8. exposure
        positions = self.state_store.positions_snapshot()
        max_sym_lots = float(cfg.get("max_exposure_per_symbol_lots", 1.0))
        sym_lots = sum(float(p.get("volume", 0.0)) for p in positions if p.get("symbol") == symbol)
        if sym_lots + volume > max_sym_lots + 1e-9:
            return False, f"Symbol exposure limit exceeded ({sym_lots + volume:.2f} > {max_sym_lots:.2f} lots)"

        open_risk = 0.0
        for p in positions:
            if p.get("sl") and p.get("price"):
                p_specs = self._get_broker_symbol_specs(p["symbol"])
                open_risk += self._calc_loss_amount(p["symbol"], p.get("action", "BUY"), float(p["volume"]),
                                                    float(p["price"]), float(p["sl"]), p_specs)
        max_port_risk = baseline * float(cfg.get("max_portfolio_risk_pct", 5.0)) / 100.0
        new_risk = self._calc_loss_amount(symbol, action, volume, price, sl, specs)
        if open_risk + new_risk > max_port_risk:
            room = max_port_risk - open_risk
            volume = round(math.floor((room / loss_1lot) / step + 1e-9) * step, 4) if room > 0 else 0.0
            if volume < specs["volume_min"]:
                return False, f"Max global portfolio risk reached (${open_risk:.2f} / ${max_port_risk:.2f})"
            logger.info(f"[{symbol}] Downsized to {volume} lots to respect portfolio risk cap.")

        usd = usd_direction(symbol, action)
        if usd:
            same = sum(1 for p in positions if usd_direction(p.get("symbol", ""), p.get("action", "")) == usd)
            max_same = int(cfg.get("max_same_usd_direction", 2))
            if same >= max_same:
                return False, (f"Correlated risk limit reached: {same} open positions already "
                               f"{'long' if usd > 0 else 'short'} USD")

        # 9. costs
        gross_tp = self._calc_loss_amount(symbol, action, volume, price, tp, specs)
        gross_sl = self._calc_loss_amount(symbol, action, volume, price, sl, specs)
        ok, why, metrics = self.recovery_mgr.approve_trade_cost(
            symbol=symbol, volume_lots=volume, gross_profit_at_tp=gross_tp, gross_loss_at_sl=gross_sl,
            spread_price=spread, sl_distance_price=sl_dist, tick_value_per_lot=specs["tick_value"],
            tick_size=specs["tick_size"], win_probability=float(cfg.get("assumed_win_probability", 0.45)))
        if not ok:
            return False, why

        intent["volume"] = volume
        intent["risk_money"] = round(gross_sl, 2)
        intent["cost_metrics"] = metrics
        return True, why

    # ------------------------------------------------------------------ feedback
    def handle_order_status(self, event: Event):
        p = event.payload
        if not isinstance(p, dict) or p.get("status") != "CLOSED" or not p.get("symbol"):
            return
        symbol, pnl = p["symbol"], float(p.get("pnl", 0.0))
        if pnl < 0:
            self.last_loss_time[symbol] = float(p.get("timestamp", time.time()))
            self.symbol_consecutive_losses[symbol] = self.symbol_consecutive_losses.get(symbol, 0) + 1
            logger.warning(f"[{symbol}] Loss ${pnl:.2f} ({p.get('close_reason')}). "
                           f"Symbol loss streak: {self.symbol_consecutive_losses[symbol]}")
        else:
            self.symbol_consecutive_losses[symbol] = 0

    def handle_regime_change(self, event: Event):
        symbol, regime = event.payload.get("symbol"), event.payload.get("regime")
        state = self.state_store.get_market_state(symbol)
        ts = float(state.timestamp) if state else time.time()
        if event.payload.get("old_regime") is not None:
            self.last_regime_change_time[symbol] = ts
        if regime in (MarketRegime.VOLATILE, MarketRegime.NEWS):
            self.last_vol_spike_time[symbol] = ts
