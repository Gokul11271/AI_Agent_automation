import logging
import time
from agents.base_agent import BaseAgent
from core.event_bus import EventBus, Event, EventType
from core.state import StateStore, MarketRegime

logger = logging.getLogger("mt5_agent_system.risk_agent")

class RiskAgent(BaseAgent):
    def __init__(self, event_bus: EventBus, risk_config: dict, state_store: StateStore):
        super().__init__("RiskAgent", event_bus)
        self.risk_config = risk_config
        self.state_store = state_store
        
        # Track cooldown event timestamps by symbol
        self.last_loss_time = {}
        self.last_vol_spike_time = {}
        self.last_regime_change_time = {}
        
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

    def evaluate_intent(self, event: Event):
        if not self.is_running: return
        self.record_heartbeat()
        intent = event.payload
        symbol = intent.get('symbol')
        spread = intent.get('spread', 0.0)
        atr = intent.get('atr', 0.0)
        
        # Use current candle timestamp for cooldown check if available, otherwise real time
        current_time = float(intent.get('price_time', time.time()))
        
        is_approved = True
        reason = ""
        
        # 1. Check Cooldowns (automated trades only; manual operator trades bypass cooldown)
        is_manual = intent.get('is_manual', False)
        if not is_manual:
            # 1a. Loss Cooldown (5 minutes / 300 seconds)
            if symbol in self.last_loss_time:
                time_since_loss = current_time - self.last_loss_time[symbol]
                if time_since_loss < 300:
                    is_approved = False
                    reason = f"Loss cooldown active ({300 - time_since_loss:.1f}s remaining)"
                    
            # 1b. Volatility Spike Cooldown (5 minutes / 300 seconds)
            if is_approved and symbol in self.last_vol_spike_time:
                time_since_spike = current_time - self.last_vol_spike_time[symbol]
                if time_since_spike < 300:
                    is_approved = False
                    reason = f"Volatility spike cooldown active ({300 - time_since_spike:.1f}s remaining)"
                    
            # 1c. Regime Change Cooldown (3 minutes / 180 seconds)
            if is_approved and symbol in self.last_regime_change_time:
                time_since_shift = current_time - self.last_regime_change_time[symbol]
                if time_since_shift < 180:
                    is_approved = False
                    reason = f"Regime change cooldown active ({180 - time_since_shift:.1f}s remaining)"

        # 2. Check Max Daily Loss
        if is_approved:
            max_daily_loss = self.risk_config.get('max_daily_loss_pct', 3.0)
            if self.state_store.daily_pnl <= -max_daily_loss:
                is_approved = False
                reason = f"Max Daily Loss reached ({self.state_store.daily_pnl:.2f}% <= -{max_daily_loss:.2f}%)"
            
        # 3. Check Consecutive Losses
        if is_approved:
            max_consecutive_losses = self.risk_config.get('max_consecutive_losses', 3)
            if self.state_store.consecutive_losses >= max_consecutive_losses:
                is_approved = False
                reason = f"Consecutive losses limit reached ({self.state_store.consecutive_losses} >= {max_consecutive_losses})"
            
        # 4. Check Spread Filter (convert to points)
        if is_approved:
            point = 0.01 if "JPY" in symbol or "XAU" in symbol or "GOLD" in symbol else 0.00001
            spread_points = spread / point if point > 0 else spread
            max_spread_limit = self.risk_config.get('max_spread_points', 20)
            if spread_points > max_spread_limit:
                is_approved = False
                reason = f"Spread too wide ({spread_points:.1f} points > {max_spread_limit} limit)"

        # 5. Position Sizing Engine
        if is_approved:
            balance = getattr(self.state_store, 'balance', 10000.0)
            risk_pct = self.risk_config.get('risk_per_trade_pct', 1.0) / 100.0
            sl = intent.get('sl')
            price = intent.get('price')
            
            sl_distance = abs(price - sl) if sl else 0.0
            if sl_distance > 0:
                contract_size = 100.0 if "XAU" in symbol or "GOLD" in symbol else 100000.0
                raw_lot = (balance * risk_pct) / (sl_distance * contract_size)
                
                # Volatility lot-size halving
                atr_threshold = self.risk_config.get('atr_threshold', 0.0015 if contract_size == 100000.0 else 2.5)
                if atr > atr_threshold:
                    raw_lot *= 0.5
                    logger.info(f"[{symbol}] Volatility filter active. Lot size halved.")
                
                intent['volume'] = max(0.01, min(5.0, round(raw_lot, 2)))
                logger.info(f"[{symbol}] Dynamic Position Sized: {intent['volume']} lots | SL Dist: {sl_distance:.5f} | Balance: {balance:.2f}")
            else:
                intent['volume'] = 0.01 # Minimum lot size safety
            
            if self.risk_config.get('micro_lot_mode', False):
                intent['volume'] = 0.01
                logger.info(f"[{symbol}] Micro Lot Mode active. Sized strictly to 0.01 lots.")

        # 6. Global Portfolio Exposure Limits & USD Correlation Checks
        if is_approved:
            balance = getattr(self.state_store, 'balance', 10000.0)
            total_portfolio_risk_pct = 0.0
            
            # Calculate currently active open position risk
            for cid, pos in list(self.state_store.open_positions.items()):
                pos_symbol = pos.get('symbol')
                pos_volume = pos.get('volume', 0.0)
                pos_price = pos.get('price', 0.0)
                pos_sl = pos.get('sl', 0.0)
                
                pos_sl_distance = abs(pos_price - pos_sl)
                if pos_sl_distance > 0:
                    pos_contract_size = 100.0 if "XAU" in pos_symbol or "GOLD" in pos_symbol else 100000.0
                    pos_risk = pos_sl_distance * pos_contract_size * pos_volume
                    total_portfolio_risk_pct += (pos_risk / balance) * 100.0

            # Calculate risk of the current trade intent
            new_sl = intent.get('sl')
            new_price = intent.get('price')
            new_volume = intent.get('volume', 0.01)
            new_sl_distance = abs(new_price - new_sl) if new_sl else 0.0
            new_risk_pct = 0.0
            
            if new_sl_distance > 0:
                new_contract_size = 100.0 if "XAU" in symbol or "GOLD" in symbol else 100000.0
                new_risk = new_sl_distance * new_contract_size * new_volume
                new_risk_pct = (new_risk / balance) * 100.0
                
            max_portfolio_risk_pct = self.risk_config.get('max_portfolio_risk_pct', 5.0)
            
            if total_portfolio_risk_pct + new_risk_pct > max_portfolio_risk_pct:
                remaining_risk_pct = max_portfolio_risk_pct - total_portfolio_risk_pct
                if remaining_risk_pct <= 0.2:
                    is_approved = False
                    reason = f"Max global portfolio risk reached ({total_portfolio_risk_pct:.2f}% / {max_portfolio_risk_pct:.2f}%)"
                else:
                    reduction_ratio = remaining_risk_pct / new_risk_pct
                    resized_volume = max(0.01, round(new_volume * reduction_ratio, 2))
                    logger.info(f"[{symbol}] Portfolio Risk: Downsizing volume from {new_volume} to {resized_volume} to comply with {max_portfolio_risk_pct}% global limit.")
                    intent['volume'] = resized_volume

            # USD correlation check (max 2 positions in the same direction for USD-counter pairs)
            if is_approved:
                intent_direction = "SHORT" if intent.get('action') == "SELL" else "LONG"
                is_usd_counter = any(x in symbol.upper() for x in ["EURUSD", "GBPUSD", "XAUUSD"])
                
                if is_usd_counter:
                    same_direction_usd_pairs = 0
                    for cid, pos in list(self.state_store.open_positions.items()):
                        pos_symbol = pos.get('symbol')
                        pos_action = pos.get('action')
                        
                        pos_is_usd_counter = any(x in pos_symbol.upper() for x in ["EURUSD", "GBPUSD", "XAUUSD"])
                        pos_direction = "SHORT" if pos_action == "SELL" else "LONG"
                        
                        if pos_is_usd_counter and pos_direction == intent_direction:
                            same_direction_usd_pairs += 1
                            
                    if same_direction_usd_pairs >= 2:
                        is_approved = False
                        reason = f"Correlated risk limit reached: {same_direction_usd_pairs} active USD-counter positions in direction {intent_direction}"

        if is_approved:
            logger.info(f"Trade Intent APPROVED: {intent}")
            self.bus.publish(Event(EventType.ORDER_APPROVED, intent))
        else:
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
        
        state = self.state_store.get_market_state(symbol)
        timestamp = float(state.timestamp) if state else time.time()
        
        self.last_regime_change_time[symbol] = timestamp
        
        if regime in [MarketRegime.VOLATILE, MarketRegime.NEWS]:
            self.last_vol_spike_time[symbol] = timestamp
            logger.info(f"[{symbol}] Volatility spike regime detected ({regime.name}). Vol cooldown active.")
