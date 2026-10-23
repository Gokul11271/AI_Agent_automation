import logging
import math
import time
from agents.base_agent import BaseAgent
from core.event_bus import EventBus, Event, EventType
from core.state import StateStore, MarketRegime
from core.recovery_manager import RecoveryManager

logger = logging.getLogger("mt5_agent_system.risk_agent")

try:
    import MetaTrader5 as mt5
    MT5_AVAILABLE = True
except ImportError:
    MT5_AVAILABLE = False

class RiskAgent(BaseAgent):
    def __init__(self, event_bus: EventBus, risk_config: dict, state_store: StateStore, mt5_client=None):
        super().__init__("RiskAgent", event_bus)
        self.risk_config = risk_config
        self.state_store = state_store
        self.mt5_client = mt5_client

        # Track cooldown event timestamps by symbol
        self.last_loss_time = {}
        self.last_vol_spike_time = {}
        self.last_regime_change_time = {}
        # Per-symbol signal-reject cooldown: prevents identical setups from
        # flooding logs every tick when CostFilter / RR always fails (e.g. market closed gaps)
        self._last_signal_reject: dict = {}   # symbol -> (epoch_time, reason_key)
        self._signal_reject_cooldown = float(risk_config.get('signal_reject_cooldown_sec', 60.0))

        # Commission-aware recovery manager
        # Uses the live account balance as the baseline on first run,
        # then reads the persisted value from SQLite on subsequent starts.
        initial_bal = getattr(state_store, 'balance', 100_000.0) or 100_000.0
        commission_per_lot = float(risk_config.get('commission_per_lot_rt', 32.0))
        min_rr_after_cost  = float(risk_config.get('min_rr_after_cost', 1.0))
        self.recovery_mgr = RecoveryManager(
            initial_balance=initial_bal,
            commission_per_lot=commission_per_lot,
            min_rr_after_cost=min_rr_after_cost,
        )

        self.bus.subscribe(EventType.TRADE_INTENT, self.evaluate_intent)
        self.bus.subscribe(EventType.ORDER_EXECUTED, self.handle_order_executed)
        self.bus.subscribe(EventType.REGIME_CHANGE, self.handle_regime_change)
        self.bus.subscribe(EventType.MARKET_DATA, lambda e: self.record_heartbeat())

    def start(self):
        self.is_running = True
        logger.info("RiskAgent started.")

    def stop(self):
        self.is_running = False
        logger.info("RiskAgent stopped.")

    def _get_broker_symbol_specs(self, symbol: str) -> dict | None:
        """
        Retrieves live broker symbol properties (tick size, tick value, contract size, volume limits/steps).
        Returns None or fallback if unavailable.
        """
        if self.mt5_client and not getattr(self.mt5_client, 'mock_mode', True) and MT5_AVAILABLE:
            try:
                info = self.mt5_client.get_symbol_info(symbol)
                if info is not None:
                    return {
                        "tick_size": float(info.trade_tick_size) if info.trade_tick_size > 0 else 0.00001,
                        "tick_value": float(info.trade_tick_value) if info.trade_tick_value > 0 else 1.0,
                        "contract_size": float(info.trade_contract_size) if info.trade_contract_size > 0 else 100000.0,
                        "volume_min": float(info.volume_min) if info.volume_min > 0 else 0.01,
                        "volume_max": float(info.volume_max) if info.volume_max > 0 else 100.0,
                        "volume_step": float(info.volume_step) if info.volume_step > 0 else 0.01,
                        "point": float(info.point) if info.point > 0 else 0.00001,
                        "digits": int(info.digits) if info.digits > 0 else 5
                    }
            except Exception as e:
                logger.warning(f"[{symbol}] Failed to query live symbol specs: {e}")

        # Deterministic simulation/fallback specs for backtesting and offline testing
        if "XAU" in symbol or "GOLD" in symbol:
            return {
                "tick_size": 0.01,
                "tick_value": 1.0, # 1 lot = 100 oz -> $1.00 per $0.01 move
                "contract_size": 100.0,
                "volume_min": 0.01,
                "volume_max": 50.0,
                "volume_step": 0.01,
                "point": 0.01,
                "digits": 2
            }
        elif "NAS" in symbol or "US30" in symbol or "SPX" in symbol:
            return {
                "tick_size": 0.1,
                "tick_value": 0.1, # 1 lot -> $1.00 per 1.0 point
                "contract_size": 10.0,
                "volume_min": 0.01,
                "volume_max": 100.0,
                "volume_step": 0.01,
                "point": 1.0,
                "digits": 1
            }
        else: # Standard FX pair (EURUSD, GBPUSD)
            return {
                "tick_size": 0.00001,
                "tick_value": 1.0, # $1.00 per pip per lot
                "contract_size": 100000.0,
                "volume_min": 0.01,
                "volume_max": 100.0,
                "volume_step": 0.01,
                "point": 0.00001,
                "digits": 5
            }

    def _calc_loss_amount(self, symbol: str, action: str, volume: float, open_price: float, sl_price: float, specs: dict) -> float:
        """
        Calculates expected monetary loss at stop loss using mt5.order_calc_profit when live,
        falling back to broker-specified tick value arithmetic.
        """
        sl_distance = abs(open_price - sl_price)
        if sl_distance <= 0 or volume <= 0:
            return 0.0

        if self.mt5_client and not getattr(self.mt5_client, 'mock_mode', True) and MT5_AVAILABLE:
            try:
                order_type = mt5.ORDER_TYPE_BUY if action == "BUY" else mt5.ORDER_TYPE_SELL
                profit = mt5.order_calc_profit(order_type, symbol, volume, open_price, sl_price)
                if profit is not None and not math.isnan(profit):
                    return abs(float(profit))
            except Exception:
                pass

        # Robust formula: (sl_distance / tick_size) * tick_value * volume
        tick_size = specs.get('tick_size', 0.00001)
        tick_value = specs.get('tick_value', 1.0)
        ticks = sl_distance / tick_size if tick_size > 0 else sl_distance
        return ticks * tick_value * volume

    def evaluate_intent(self, event: Event):
        if not self.is_running: return
        self.record_heartbeat()
        intent = event.payload
        symbol = intent.get('symbol')
        action = intent.get('action')
        price = intent.get('price')
        sl = intent.get('sl')
        tp = intent.get('tp')
        spread = intent.get('spread', 0.0)
        atr = intent.get('atr', 0.0)
        
        current_time = float(intent.get('price_time', time.time()))
        is_manual = intent.get('is_manual', False)
        
        is_approved = True
        reason = ""

        # --- CHECK 1: Trade-Intent Structure & Price Validity ---
        if not symbol or action not in ("BUY", "SELL"):
            is_approved = False
            reason = f"Invalid order parameters (symbol={symbol}, action={action})"

        if is_approved:
            for val_name, val in [("price", price), ("sl", sl), ("tp", tp)]:
                if val is None or not isinstance(val, (int, float)) or math.isnan(val) or math.isinf(val) or val <= 0:
                    is_approved = False
                    reason = f"Invalid {val_name} price value: {val}"
                    break

        if is_approved:
            if action == "BUY":
                if not (sl < price < tp):
                    is_approved = False
                    reason = f"Invalid BUY price hierarchy: SL ({sl}) must be < entry ({price}) < TP ({tp})"
            elif action == "SELL":
                if not (tp < price < sl):
                    is_approved = False
                    reason = f"Invalid SELL price hierarchy: TP ({tp}) must be < entry ({price}) < SL ({sl})"

        if is_approved:
            sl_distance = abs(price - sl)
            tp_distance = abs(price - tp)
            if sl_distance <= 0:
                is_approved = False
                reason = "Stop loss distance must be strictly greater than 0"

        # --- CHECK 2: Minimum Reward-to-Risk Ratio ---
        if is_approved:
            min_rr = float(self.risk_config.get('min_reward_to_risk_ratio', 1.2))
            rr_ratio = tp_distance / sl_distance if sl_distance > 0 else 0.0
            if rr_ratio < min_rr:
                is_approved = False
                reason = f"Reward-to-risk ratio {rr_ratio:.2f} is below minimum required {min_rr:.2f}"

        # --- CHECK 3: Cooldowns (automated trades only) ---
        if is_approved and not is_manual:
            if symbol in self.last_loss_time:
                time_since_loss = current_time - self.last_loss_time[symbol]
                cooldown_sec = float(self.risk_config.get('cooldown_minutes_after_loss', 5)) * 60.0
                if time_since_loss < cooldown_sec:
                    is_approved = False
                    reason = f"Loss cooldown active ({cooldown_sec - time_since_loss:.1f}s remaining)"

            if is_approved and symbol in self.last_vol_spike_time:
                time_since_spike = current_time - self.last_vol_spike_time[symbol]
                if time_since_spike < 300:
                    is_approved = False
                    reason = f"Volatility spike cooldown active ({300 - time_since_spike:.1f}s remaining)"

            if is_approved and symbol in self.last_regime_change_time:
                time_since_shift = current_time - self.last_regime_change_time[symbol]
                if time_since_shift < 180:
                    is_approved = False
                    reason = f"Regime change cooldown active ({180 - time_since_shift:.1f}s remaining)"

        # --- CHECK 4: Daily Loss Limit (Realized + Floating against Baseline) ---
        if is_approved:
            if getattr(self.state_store, 'daily_loss_lockout', False):
                is_approved = False
                reason = "Daily loss lockout active. Trading halted for the day."
            else:
                max_daily_loss_pct = float(self.risk_config.get('max_daily_loss_pct', 3.0))
                include_floating = self.risk_config.get('include_floating_in_daily_loss', True)
                daily_loss_pct = self.state_store.get_daily_loss_pct(include_floating=include_floating)
                
                if daily_loss_pct >= max_daily_loss_pct:
                    is_approved = False
                    self.state_store.daily_loss_lockout = True
                    self.state_store.persist_daily_state()
                    reason = f"Max Daily Loss reached ({daily_loss_pct:.2f}% >= {max_daily_loss_pct:.2f}% limit)"

        # --- CHECK 5: Consecutive Losses ---
        if is_approved:
            max_consecutive_losses = self.risk_config.get('max_consecutive_losses', 3)
            if self.state_store.consecutive_losses >= max_consecutive_losses:
                is_approved = False
                reason = f"Consecutive losses limit reached ({self.state_store.consecutive_losses} >= {max_consecutive_losses})"

        # --- CHECK 6: Spread Filter ---
        if is_approved:
            specs = self._get_broker_symbol_specs(symbol)
            if not specs:
                is_approved = False
                reason = f"Broker specs unavailable for {symbol}"
            else:
                point = specs.get('point', 0.00001) if specs.get('point', 0) > 0 else 0.00001
                if "NAS" in symbol or "US" in symbol or "SPX" in symbol or "UK" in symbol:
                    max_spread_limit = self.risk_config.get('max_index_spread_points', 250)
                elif "JPY" in symbol or "XAU" in symbol or "GOLD" in symbol:
                    max_spread_limit = self.risk_config.get('max_gold_spread_points', 40)
                else:
                    max_spread_limit = self.risk_config.get('max_spread_points', 30)

                spread_points = spread / point if point > 0 else spread
                if spread_points > max_spread_limit:
                    is_approved = False
                    reason = f"Spread too wide ({spread_points:.1f} points > {max_spread_limit} limit)"

        # --- CHECK 7: Broker-Aware Dynamic Position Sizing ---
        if is_approved:
            specs = self._get_broker_symbol_specs(symbol)
            baseline = self.state_store.daily_start_balance if self.state_store.daily_start_balance > 0 else self.state_store.balance
            risk_pct = float(self.risk_config.get('max_risk_per_trade_pct', 1.0)) / 100.0
            target_dollar_risk = baseline * risk_pct

            # Determine lot size needed for target_dollar_risk at this SL
            loss_for_one_lot = self._calc_loss_amount(symbol, action, 1.0, price, sl, specs)
            if loss_for_one_lot <= 0:
                is_approved = False
                reason = "Cannot compute monetary loss for sizing"
            else:
                raw_volume = target_dollar_risk / loss_for_one_lot
                
                # Volatility reduction
                atr_threshold = self.risk_config.get('atr_threshold', 0.0015 if specs['contract_size'] >= 100000.0 else 2.5)
                if atr > atr_threshold:
                    raw_volume *= 0.5
                    logger.info(f"[{symbol}] Volatility filter active. Lot size halved.")

                # Round DOWN strictly to broker's volume_step
                step = specs.get('volume_step', 0.01)
                min_vol = specs.get('volume_min', 0.01)
                max_vol = specs.get('volume_max', 100.0)
                config_max_order_vol = float(self.risk_config.get('max_order_volume', 1.0))

                stepped_volume = math.floor(raw_volume / step) * step
                stepped_volume = round(stepped_volume, 4)

                if stepped_volume < min_vol:
                    is_approved = False
                    reason = f"Calculated volume {stepped_volume} below broker minimum {min_vol}"
                else:
                    capped_volume = min(stepped_volume, max_vol, config_max_order_vol)
                    intent['volume'] = capped_volume
                    logger.info(f"[{symbol}] Broker-aware Sized: {capped_volume} lots (Target Risk: ${target_dollar_risk:.2f}, Est Loss: ${self._calc_loss_amount(symbol, action, capped_volume, price, sl, specs):.2f})")

        # --- CHECK 8: Per-Symbol Exposure Cap & Global Portfolio Cap ---
        if is_approved:
            specs = self._get_broker_symbol_specs(symbol)
            new_volume = intent['volume']
            
            # 8a. Per-symbol lot exposure limit
            max_symbol_lots = float(self.risk_config.get('max_exposure_per_symbol_lots', 1.0))
            current_symbol_lots = sum(
                float(p.get('volume', 0.0)) for p in self.state_store.open_positions.values()
                if p.get('symbol') == symbol
            )
            if current_symbol_lots + new_volume > max_symbol_lots:
                is_approved = False
                reason = f"Symbol exposure limit exceeded ({current_symbol_lots + new_volume:.2f} > {max_symbol_lots:.2f} lots)"

            # 8b. Portfolio risk percentage limit
            if is_approved:
                baseline = self.state_store.daily_start_balance if self.state_store.daily_start_balance > 0 else self.state_store.balance
                total_portfolio_risk_dollars = 0.0
                
                for cid, pos in list(self.state_store.open_positions.items()):
                    p_sym = pos.get('symbol')
                    p_vol = float(pos.get('volume', 0.0))
                    p_price = float(pos.get('price', 0.0))
                    p_sl = float(pos.get('sl', 0.0)) if pos.get('sl') else None
                    if p_sl and p_price:
                        p_specs = self._get_broker_symbol_specs(p_sym)
                        total_portfolio_risk_dollars += self._calc_loss_amount(p_sym, pos.get('action', 'BUY'), p_vol, p_price, p_sl, p_specs)

                new_trade_risk_dollars = self._calc_loss_amount(symbol, action, new_volume, price, sl, specs)
                max_port_risk_pct = float(self.risk_config.get('max_portfolio_risk_pct', 5.0))
                max_port_risk_dollars = baseline * (max_port_risk_pct / 100.0)

                if total_portfolio_risk_dollars + new_trade_risk_dollars > max_port_risk_dollars:
                    remaining_risk_dollars = max_port_risk_dollars - total_portfolio_risk_dollars
                    if remaining_risk_dollars <= 0:
                        is_approved = False
                        reason = f"Max global portfolio risk reached (${total_portfolio_risk_dollars:.2f} / ${max_port_risk_dollars:.2f})"
                    else:
                        loss_for_one_lot = self._calc_loss_amount(symbol, action, 1.0, price, sl, specs)
                        resized_raw = remaining_risk_dollars / loss_for_one_lot if loss_for_one_lot > 0 else 0
                        step = specs.get('volume_step', 0.01)
                        min_vol = specs.get('volume_min', 0.01)
                        resized_volume = math.floor(resized_raw / step) * step
                        resized_volume = round(resized_volume, 4)
                        
                        if resized_volume >= min_vol:
                            logger.info(f"[{symbol}] Downsizing volume from {new_volume} to {resized_volume} to comply with portfolio limit.")
                            intent['volume'] = resized_volume
                        else:
                            is_approved = False
                            reason = f"Max global portfolio risk reached (${total_portfolio_risk_dollars:.2f} / ${max_port_risk_dollars:.2f})"

            # 8c. Correlated USD Exposure (max 2 positions in same direction)
            if is_approved:
                intent_direction = "SHORT" if action == "SELL" else "LONG"
                is_usd_counter = any(x in symbol.upper() for x in ["EURUSD", "GBPUSD", "XAUUSD"])
                if is_usd_counter:
                    same_direction_usd_pairs = 0
                    for pos in self.state_store.open_positions.values():
                        pos_symbol = pos.get('symbol', '')
                        pos_action = pos.get('action')
                        pos_direction = "SHORT" if pos_action == "SELL" else "LONG"
                        if any(x in pos_symbol.upper() for x in ["EURUSD", "GBPUSD", "XAUUSD"]) and pos_direction == intent_direction:
                            same_direction_usd_pairs += 1
                    if same_direction_usd_pairs >= 2:
                        is_approved = False
                        reason = f"Correlated risk limit reached: {same_direction_usd_pairs} active USD-counter positions in direction {intent_direction}"

        # --- CHECK 9: Cost-Aware Filter (commission + spread + slippage vs TP profit) ---
        if is_approved:
            specs = self._get_broker_symbol_specs(symbol)
            final_volume = intent.get('volume', 0.0)
            tick_size       = specs.get('tick_size', 0.00001)
            tick_value      = specs.get('tick_value', 1.0)  # per 1.0 lot
            sl_distance     = abs(price - sl)
            tp_distance     = abs(price - tp)

            # Compute gross monetary profit at TP and loss at SL using broker calc
            gross_tp = self._calc_loss_amount(symbol, action, final_volume, price, tp, specs)
            gross_sl = self._calc_loss_amount(symbol, action, final_volume, price, sl, specs)

            cost_approved, cost_reason, cost_metrics = self.recovery_mgr.approve_trade_cost(
                symbol=symbol,
                volume_lots=final_volume,
                gross_profit_at_tp=gross_tp,
                gross_loss_at_sl=gross_sl,
                spread_price=spread,
                sl_distance_price=sl_distance,
                tick_value_per_lot=tick_value,
                tick_size=tick_size,
                win_probability=float(self.risk_config.get('assumed_win_probability', 0.50)),
            )
            if not cost_approved:
                is_approved = False
                reason = cost_reason
            else:
                recovery_gap = self.recovery_mgr.recovery_target(self.state_store.balance)
                logger.info(
                    f"{cost_reason} | Recovery gap: ${recovery_gap:.2f} | "
                    f"net_RR={cost_metrics.get('net_rr', 0):.2f} "
                    f"E[net]=${cost_metrics.get('expected_net', 0):.2f} "
                    f"est_cost=${cost_metrics.get('estimated_cost', 0):.2f}"
                )

        # --- FINAL PUBLISH ---
        if is_approved:
            # Clear any stale reject cooldown when a signal finally passes
            self._last_signal_reject.pop(symbol, None)
            logger.info(f"Trade Intent APPROVED: {intent}")
            self.bus.publish(Event(EventType.ORDER_APPROVED, intent))
        else:
            now = time.time()
            # Determine a short stable key for the rejection reason (first ~40 chars)
            reason_key = reason[:40]
            last_reject_time, last_reason_key = self._last_signal_reject.get(symbol, (0, ""))

            if reason_key == last_reason_key and (now - last_reject_time) < self._signal_reject_cooldown:
                # Same rejection cause, same symbol, within cooldown — suppress logspam
                logger.debug(
                    f"[{symbol}] Suppressing duplicate rejection ({reason_key!r}) "
                    f"— {int(self._signal_reject_cooldown - (now - last_reject_time))}s remaining in cooldown."
                )
            else:
                # New rejection cause or cooldown expired — log and record
                self._last_signal_reject[symbol] = (now, reason_key)
                logger.warning(f"Trade Intent REJECTED: {reason} | Intent: {intent}")
                self.bus.publish(Event(EventType.ORDER_REJECTED, {"intent": intent, "reason": reason}))


    def handle_order_executed(self, event: Event):
        p = event.payload
        if isinstance(p, dict) and p.get('pnl', 0.0) < 0:
            symbol = p.get('symbol')
            self.last_loss_time[symbol] = float(p.get('timestamp', time.time()))
            logger.info(f"[{symbol}] Recorded loss in RiskAgent. Loss cooldown active.")

    def handle_regime_change(self, event: Event):
        symbol = event.payload.get('symbol')
        regime = event.payload.get('regime')
        old_regime = event.payload.get('old_regime')
        
        state = self.state_store.get_market_state(symbol)
        timestamp = float(state.timestamp) if state else time.time()
        
        if old_regime is not None:
            self.last_regime_change_time[symbol] = timestamp
            logger.info(f"[{symbol}] Regime changed from {old_regime} to {regime}. 180s cooldown active.")
        
        if regime in [MarketRegime.VOLATILE, MarketRegime.NEWS]:
            self.last_vol_spike_time[symbol] = timestamp
            logger.info(f"[{symbol}] Volatility spike regime detected ({regime.name}). Vol cooldown active.")
