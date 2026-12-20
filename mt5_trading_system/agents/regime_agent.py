import logging
from agents.base_agent import BaseAgent
from core.event_bus import EventBus, Event, EventType
from core.state import StateStore, MarketRegime, MarketState

logger = logging.getLogger("mt5_agent_system.regime_agent")

class RegimeAgent(BaseAgent):
    def __init__(self, event_bus: EventBus, state_store: StateStore):
        super().__init__("RegimeAgent", event_bus)
        self.state_store = state_store
        self.bus.subscribe(EventType.FEATURES, self.process_features)
        self.atr_history = {}
        self.raw_regime_history = {}

    def start(self):
        self.is_running = True
        logger.info("RegimeAgent started.")

    def stop(self):
        self.is_running = False
        logger.info("RegimeAgent stopped.")

    def process_features(self, event: Event):
        if not self.is_running: return
        self.record_heartbeat()
        payload = event.payload
        symbol = payload['symbol']
        
        spread = payload['spread']
        spread_expansion = payload['spread_expansion']
        atr = payload['atr']
        adx = payload['adx']
        ema50 = payload['ema50']
        ema200 = payload['ema200']
        last_price = payload['last_price']
        timestamp = payload['tick_time']
        session = payload['session']

        # Track ATR history for spike detection
        if symbol not in self.atr_history:
            self.atr_history[symbol] = []
        self.atr_history[symbol].append(atr)
        if len(self.atr_history[symbol]) > 50:
            self.atr_history[symbol].pop(0)
            
        avg_atr = sum(self.atr_history[symbol]) / len(self.atr_history[symbol])
        atr_spike = atr > avg_atr * 1.5 if len(self.atr_history[symbol]) >= 10 else False

        # Get previous state and regime
        prev_state = self.state_store.get_market_state(symbol)
        prev_regime = prev_state.regime if prev_state else None

        # Precedence of raw regime detection
        if spread_expansion > 3.0:
            raw_regime = MarketRegime.NEWS
        elif atr_spike:
            raw_regime = MarketRegime.VOLATILE
        elif ema50 > ema200 and adx > 25:
            raw_regime = MarketRegime.UPTREND
        elif ema50 < ema200 and adx > 25:
            raw_regime = MarketRegime.DOWNTREND
        elif adx < 20:
            raw_regime = MarketRegime.SIDEWAYS
        else:
            raw_regime = prev_regime if prev_regime else MarketRegime.SIDEWAYS

        # Buffer raw classifications to enforce stability
        if symbol not in self.raw_regime_history:
            self.raw_regime_history[symbol] = []
            
        self.raw_regime_history[symbol].append(raw_regime)
        if len(self.raw_regime_history[symbol]) > 5:
            self.raw_regime_history[symbol].pop(0)

        # Shift active regime only if classification is stable for 5 counts
        if len(self.raw_regime_history[symbol]) >= 5 and len(set(self.raw_regime_history[symbol])) == 1:
            detected_regime = raw_regime
        else:
            detected_regime = prev_regime if prev_regime else raw_regime

        # Update State
        new_state = MarketState(
            symbol=symbol,
            regime=detected_regime,
            current_price=last_price,
            spread=spread,
            atr=atr,
            adx=adx,
            ema_20=payload['ema20'],
            ema_50=ema50,
            ema_200=ema200,
            rsi=payload['rsi'],
            macd=payload['macd'],
            macd_signal=payload['macd_signal'],
            macd_hist=payload['macd_hist'],
            bb_upper=payload['bb_upper'],
            bb_middle=payload['bb_middle'],
            bb_lower=payload['bb_lower'],
            is_consolidating=payload['is_consolidating'],
            session=session,
            current_volatility=atr,
            timestamp=timestamp,
            ohlc=payload['ohlc'],
            spread_median=payload.get('spread_median', 0.0)
        )
        self.state_store.update_market_state(symbol, new_state)

        # Publish change if necessary
        if prev_regime != detected_regime:
            logger.info(f"[{symbol}] Regime changed from {prev_regime} to {detected_regime}")
            self.bus.publish(Event(EventType.REGIME_CHANGE, {"symbol": symbol, "regime": detected_regime, "old_regime": prev_regime}))

