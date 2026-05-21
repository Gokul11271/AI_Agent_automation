from enum import Enum
from dataclasses import dataclass
from typing import Optional

class MarketRegime(Enum):
    SIDEWAYS = 1
    UPTREND = 2
    DOWNTREND = 3
    VOLATILE = 4
    NEWS = 5

@dataclass
class MarketState:
    symbol: str
    regime: MarketRegime
    current_price: float
    spread: float
    atr: float
    adx: float
    ema_20: float
    ema_50: float
    ema_200: float
    rsi: float
    macd: float
    macd_signal: float
    macd_hist: float
    bb_upper: float
    bb_middle: float
    bb_lower: float
    is_consolidating: bool
    session: str
    current_volatility: float
    timestamp: float
    ohlc: list

class StateStore:
    def __init__(self):
        self.market_states = {} # symbol -> MarketState
        self.open_positions = {}
        self.daily_pnl = 0.0
        self.consecutive_losses = 0
        self.balance = 10000.0
        self.active_regime = MarketRegime.SIDEWAYS

    def update_market_state(self, symbol: str, state: MarketState):
        self.market_states[symbol] = state
        self.active_regime = state.regime
        
    def get_market_state(self, symbol: str) -> Optional[MarketState]:
        return self.market_states.get(symbol)

    def recover_state(self, db_path="data/trading_system.db"):
        import sqlite3
        import os
        import datetime
        if not os.path.exists(db_path):
            return
        try:
            conn = sqlite3.connect(db_path)
            cursor = conn.cursor()
            
            # 1. Recover open positions
            cursor.execute("SELECT id, symbol, action, volume, price, sl, tp, pnl, status FROM trades WHERE status IN ('OPEN', 'FILLED')")
            rows = cursor.fetchall()
            for r in rows:
                trade_id, symbol, action, volume, price, sl, tp, pnl, status = r
                self.open_positions[trade_id] = {
                    "id": trade_id,
                    "symbol": symbol,
                    "action": action,
                    "volume": volume,
                    "price": price,
                    "sl": sl,
                    "tp": tp,
                    "pnl": pnl,
                    "status": status
                }
            
            # 2. Count consecutive losses
            cursor.execute("SELECT pnl FROM trades WHERE status = 'CLOSED' ORDER BY id DESC LIMIT 5")
            recent_pnls = cursor.fetchall()
            losses = 0
            for (p_val,) in recent_pnls:
                if p_val is not None and p_val < 0:
                    losses += 1
                elif p_val is not None and p_val >= 0:
                    break
            self.consecutive_losses = losses
            
            # 3. Sum daily PnL
            sod = int(datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
            cursor.execute("SELECT SUM(pnl) FROM trades WHERE timestamp >= ?", (sod,))
            val = cursor.fetchone()[0]
            self.daily_pnl = float(val) if val is not None else 0.0
            
            # 4. Set balance
            cursor.execute("SELECT SUM(pnl) FROM trades WHERE status = 'CLOSED'")
            total_closed_pnl = cursor.fetchone()[0]
            if total_closed_pnl is not None:
                self.balance = 10000.0 + float(total_closed_pnl)
            
            conn.close()
        except Exception:
            pass

